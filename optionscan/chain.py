"""Turn a raw Dhan option chain into a calibrated model of the expiry.

Nothing here is hardcoded to a strike grid or a vol level: the forward, the
discount factor and the smile are all estimated from the quotes themselves.
"""
import numpy as np
import pandas as pd
from scipy.interpolate import PchipInterpolator

from . import bs


def normalise(raw_oc, spot):
    """Dhan `data.oc` dict -> tidy frame, one row per strike."""
    rows = []
    for strike, side in raw_oc.items():
        row = {"strike": float(strike)}
        for tag in ("ce", "pe"):
            leg = side.get(tag) or {}
            g = leg.get("greeks") or {}
            row.update({
                f"{tag}_ltp": leg.get("last_price"),
                f"{tag}_bid": leg.get("top_bid_price"),
                f"{tag}_ask": leg.get("top_ask_price"),
                f"{tag}_iv_broker": leg.get("implied_volatility"),
                f"{tag}_oi": leg.get("oi"),
                f"{tag}_vol": leg.get("volume"),
                f"{tag}_delta_broker": g.get("delta"),
            })
        rows.append(row)
    df = pd.DataFrame(rows).sort_values("strike").reset_index(drop=True)
    for c in df.columns:
        df[c] = pd.to_numeric(df[c], errors="coerce")
    for tag in ("ce", "pe"):
        b, a = df[f"{tag}_bid"], df[f"{tag}_ask"]
        valid = (b > 0) & (a > 0) & (a >= b)
        df[f"{tag}_mid"] = np.where(valid, (b + a) / 2.0, np.nan)
        df[f"{tag}_spread"] = np.where(valid, a - b, np.nan)
    df.attrs["spot"] = spot
    return df


def forward_and_discount(df, atm_window):
    """Put-call parity regression: C - P = DF*F - DF*K.

    Slope gives the discount factor, intercept over slope gives the forward.
    This is why no risk-free rate has to be assumed anywhere in the model.
    """
    spot = df.attrs["spot"]
    d = df.dropna(subset=["ce_mid", "pe_mid"]).copy()
    d = d[(d.strike > spot * (1 - atm_window)) & (d.strike < spot * (1 + atm_window))]
    if len(d) < 4:
        raise ValueError(f"only {len(d)} two-sided strikes near spot; chain too thin to calibrate")
    y = (d.ce_mid - d.pe_mid).to_numpy()
    k = d.strike.to_numpy()
    slope, intercept = np.polyfit(k, y, 1)
    if slope >= 0:
        raise ValueError("parity regression slope is not negative; quotes are inconsistent")
    df_factor = float(-slope)
    forward = float(intercept / df_factor)
    resid = float(np.max(np.abs(y - (slope * k + intercept))))
    return forward, df_factor, {"parity_max_resid": resid, "strikes_used": len(d)}


def strike_ivs(df, forward, df_factor, T, max_iv_uncertainty):
    """One IV per strike, taken from the out-of-the-money side, then filtered by
    how precisely the quote actually pins the volatility down.

    OTM options carry the liquidity, so their quotes are the ones worth trusting.
    But vega collapses towards zero in the far wings, and IV uncertainty is

        d(sigma) ~ (half the bid-ask spread) / vega

    so a wing option worth two points can have a bid-ask that is worth several
    volatility points. Feeding those into an INTERPOLATING spline injects that
    noise straight into the density, and the resulting expected-value error is
    the same size as the edge being measured. Strikes whose quote cannot fix the
    vol to within `max_iv_uncertainty` are therefore dropped from the fit; the
    linear wing extrapolation covers the range they would have spanned.

    The broker's own IV is inverted alongside purely as a cross-check.
    """
    out = []
    for _, r in df.iterrows():
        K = r.strike
        right = "CE" if K >= forward else "PE"
        mid = r.ce_mid if right == "CE" else r.pe_mid
        spread = r.ce_spread if right == "CE" else r.pe_spread
        iv = bs.implied_vol(mid, forward, K, T, df_factor, right)
        vega = float(bs.greeks(forward, K, iv, T, df_factor, right)["vega"]) if np.isfinite(iv) else np.nan
        unc = (spread / 2.0) / vega if np.isfinite(vega) and vega > 0 else np.inf
        broker = r.ce_iv_broker if right == "CE" else r.pe_iv_broker
        broker = broker / 100.0 if broker is not None and np.isfinite(broker) and broker > 2 else broker
        out.append({"strike": K, "right": right, "mid": mid, "iv": iv, "iv_broker": broker,
                    "spread": spread, "vega": vega, "iv_uncertainty": unc,
                    "oi": r.ce_oi if right == "CE" else r.pe_oi,
                    "vol": r.ce_vol if right == "CE" else r.pe_vol})
    s = pd.DataFrame(out).dropna(subset=["iv"])
    n_raw = len(s)
    s = s[s.iv_uncertainty <= max_iv_uncertainty]
    both = s.dropna(subset=["iv_broker"])
    diag = {"iv_strikes": len(s), "iv_strikes_dropped_noisy": n_raw - len(s),
            "iv_vs_broker_max_abs": float((both.iv - both.iv_broker).abs().max()) if len(both) else float("nan")}
    return s, diag


def fit_smile(ivs, forward, T, min_strikes):
    """Monotone cubic fit of total implied variance against log-moneyness.

    Total variance w = sigma^2 * T is the right thing to interpolate: it is
    what the pricing formula actually consumes, and interpolating it keeps the
    fit free of the spurious kinks you get from splining sigma directly.
    Outside the quoted range w is held flat, which caps the modelled tail.
    """
    s = ivs.sort_values("strike")
    if len(s) < min_strikes:
        raise ValueError(f"{len(s)} usable IVs, need {min_strikes}")
    k = np.log(s.strike.to_numpy() / forward)
    w = (s.iv.to_numpy() ** 2) * T
    keep = np.r_[True, np.diff(k) > 1e-12]
    k, w = k[keep], w[keep]
    spline = PchipInterpolator(k, w, extrapolate=False)
    lo_k, hi_k, lo_w, hi_w = k[0], k[-1], w[0], w[-1]
    # Beyond the quoted strikes total variance is continued LINEARLY in k, using
    # the fitted slope at each edge. Holding it flat instead leaves a kink in the
    # call curve, and a kink makes the second derivative negative there, so the
    # density picks up spurious negative mass and the mean drifts off the
    # forward. Lee's moment formula caps the wing slope at 2, so it is clamped
    # to [0, 2] to stay inside the no-arbitrage bound.
    deriv = spline.derivative()
    slope_hi = float(np.clip(deriv(hi_k), 0.0, 2.0))
    slope_lo = float(np.clip(-deriv(lo_k), 0.0, 2.0))

    def total_var(kq):
        kq = np.asarray(kq, float)
        inner = spline(np.clip(kq, lo_k, hi_k))
        out = np.where(kq > hi_k, hi_w + slope_hi * (kq - hi_k),
                       np.where(kq < lo_k, lo_w + slope_lo * (lo_k - kq), inner))
        return np.maximum(out, 1e-10)

    return total_var, {"k_range": (float(lo_k), float(hi_k)),
                       "wing_slopes": (slope_lo, slope_hi),
                       "atm_vol": float(np.sqrt(total_var(0.0) / T))}
