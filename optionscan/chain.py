"""Turn a raw Dhan option chain into a calibrated model of the expiry.

Nothing here is hardcoded to a strike grid or a vol level: the forward, the
discount factor and the smile are all estimated from the quotes themselves.
"""
import numpy as np
import pandas as pd
from scipy.interpolate import make_smoothing_spline

from . import bs, density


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


def forward_and_discount(df, atm_window, T):
    """Put-call parity regression: C - P = DF*F - DF*K.

    Slope gives the discount factor, intercept over slope gives the forward.
    This is why no risk-free rate has to be assumed anywhere in the model.
    """
    spot = df.attrs["spot"]
    both = df.dropna(subset=["ce_mid", "pe_mid"]).copy()
    # The window is widened until it holds enough strikes, because a fixed
    # fraction of spot is a different number of STRIKES on every instrument:
    # 3% of NIFTY at 25,000 is fifteen 50-point strikes, but 3% of a 320-rupee
    # stock on a 5-rupee grid is two, and the regression then has nothing to
    # fit. Parity holds exactly at every strike, so widening costs no accuracy;
    # the window exists only to stay where both sides are quoted.
    used, d = atm_window, both.iloc[:0]
    for w in (atm_window, atm_window * 2, atm_window * 4, atm_window * 8):
        used = w
        d = both[(both.strike > spot * (1 - w)) & (both.strike < spot * (1 + w))]
        if len(d) >= 6:
            break
    if len(d) < 4:
        raise ValueError(
            f"only {len(d)} strikes near the current price have both a buyer and a seller. "
            "Either the market is closed or this expiry is too thinly traded: try a nearer "
            "one, or scan again after 9:15")
    y = (d.ce_mid - d.pe_mid).to_numpy()
    k = d.strike.to_numpy()
    # A few strikes cannot pin an interest rate, so the slope is held between 0% and
    # 15% a year, and the forward is the median over strikes: one stale quote then
    # moves neither.
    df_factor = float(np.clip(-np.polyfit(k, y, 1)[0], np.exp(-0.15 * T), 1.0))
    forward = float(np.median(k + y / df_factor))
    if not 0.8 * spot < forward < 1.25 * spot:
        raise ValueError("calls and puts disagree about the price; the quotes are not usable")
    # The typical strike, not the worst: one dead quote is not a bad chain.
    resid = float(np.median(np.abs(y - df_factor * (forward - k))))
    return forward, df_factor, {"parity_resid": resid, "strikes_used": len(d),
                               "atm_window_used": used}


def strike_ivs(df, forward, df_factor, T, max_iv_uncertainty,
               max_iv_uncertainty_rel=None):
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
    # The cut is expressed relative to the instrument's own volatility when
    # max_iv_uncertainty_rel is given. An absolute 0.25 vol points is a sensible
    # bar at NIFTY's 13% and an impossible one for a stock at 32%, where the same
    # quote quality pins vol less tightly in absolute terms -- so a fixed cut
    # empties the smile fit and the scan dies on "N usable IVs, need 8". The
    # provisional ATM vol is the median of the raw inversions, which is robust to
    # the wing quotes this filter exists to remove.
    cut = max_iv_uncertainty
    if max_iv_uncertainty_rel:
        atm_guess = float(s.iv.median()) if len(s) else 0.0
        cut = max(cut, max_iv_uncertainty_rel * atm_guess)
    s = s[s.iv_uncertainty <= cut]
    both = s.dropna(subset=["iv_broker"])
    diag = {"iv_strikes": len(s), "iv_strikes_dropped_noisy": n_raw - len(s),
            "iv_uncertainty_cut": cut,
            "iv_vs_broker_max_abs": float((both.iv - both.iv_broker).abs().max()) if len(both) else float("nan")}
    return s, diag


# Smoothing strengths tried, weakest first. Unit-free: log-moneyness is measured in
# standard deviations to expiry and variance as a multiple of its median.
SMOOTHING = 10.0 ** np.arange(-8, 6, 0.5)


def _smoothed(k, w, sd, w0, noise, strength):
    """Total variance as a function of log-moneyness, at one smoothing strength."""
    spline = make_smoothing_spline(k / sd, w / w0, w=noise ** -2, lam=strength)
    slope = spline.derivative()
    lo_k, hi_k = k[0], k[-1]
    lo_w, hi_w = float(spline(lo_k / sd)) * w0, float(spline(hi_k / sd)) * w0
    # Beyond the fitted strikes total variance is continued LINEARLY in k, using
    # the fitted slope at each edge. Holding it flat instead leaves a kink in the
    # call curve, and a kink makes the second derivative negative there, so the
    # density picks up spurious negative mass and the mean drifts off the
    # forward. Lee's moment formula caps the wing slope at 2, so it is clamped
    # to [0, 2] to stay inside the no-arbitrage bound.
    up = float(np.clip(slope(hi_k / sd) * w0 / sd, 0.0, 2.0))
    down = float(np.clip(-slope(lo_k / sd) * w0 / sd, 0.0, 2.0))

    def total_var(kq):
        kq = np.asarray(kq, float)
        inner = spline(np.clip(kq, lo_k, hi_k) / sd) * w0
        out = np.where(kq > hi_k, hi_w + up * (kq - hi_k),
                       np.where(kq < lo_k, lo_w + down * (lo_k - kq), inner))
        return np.maximum(out, 1e-10)

    return total_var, (down, up)


def fit_smile(ivs, forward, T, min_strikes):
    """Smooth curve of total implied variance against log-moneyness.

    Total variance w = sigma^2 * T is the right thing to fit: it is what the
    pricing formula actually consumes. The density is its SECOND derivative, so a
    curve drawn exactly through every quote turns half a tick of noise into a spike
    of probability: on simulated chains it misplaced 17% of the distribution, and
    46% at worst. This one is as smooth as the quotes allow, in two steps:

      * the strongest smoothing that still passes within the quotes' own
        uncertainty: half the strikes near the money within one half-spread, and
        four in five of all within two. Not all of them, so that one stale quote
        cannot decide it;
      * then stronger until no strike is given a negative probability.

    The same chains then misplace 0.4%, and 1.7% at worst.

    Only strikes within 4 standard deviations are used. NIFTY quotes options 21 of
    them away a week before expiry, at a few paise, and left in they pulled the whole
    curve: on live prices it missed the at-the-money options by 6 points.
    """
    s = ivs.sort_values("strike").drop_duplicates("strike")
    if len(s) < min_strikes:
        raise ValueError(
            f"only {len(s)} strikes have prices good enough to work out the odds, and "
            f"{min_strikes} are needed. This expiry is too thinly traded right now: try a "
            "nearer one, or scan again when the market is busier")
    k, iv = np.log(s.strike.to_numpy() / forward), s.iv.to_numpy()
    nearest = np.argsort(np.abs(k))
    sd = float(np.median(iv[nearest[:5]]) * np.sqrt(T))
    use = np.sort(nearest[:max(min_strikes, int((np.abs(k) <= 4.0 * sd).sum()))])
    k, iv = k[use], iv[use]
    w = iv ** 2 * T
    w0 = float(np.median(w))
    noise = np.maximum(2.0 * s.iv_uncertainty.to_numpy()[use] / iv, 0.002)   # of variance

    core = np.abs(k) <= 2.5 * sd
    core = core if core.sum() >= 4 else np.ones(len(k), bool)
    fits = [_smoothed(k, w, sd, w0, noise, strength) for strength in SMOOTHING]
    miss = [np.abs((f(k) / w - 1.0) / noise) for f, _ in fits]
    first = max((i for i, m in enumerate(miss)
                 if np.median(m[core]) <= 1.0 and np.percentile(m, 80) <= 2.0), default=0)
    atm = fits[first][0](0.0)
    for total_var, slopes in fits[first:]:
        # Prices this inconsistent have no clean curve near them. Keep the one that
        # matches the prices: what is still negative is reported as a rough chain.
        if abs(total_var(0.0) / atm - 1.0) > 0.1:
            total_var, slopes = fits[first]
            break
        d = density.build(total_var, forward, 1.0, T, 8.0, 2001).diagnostics
        if d["negative_mass_clipped"] <= 1e-3:
            break
    return total_var, {"k_range": (float(k[0]), float(k[-1])),
                       "wing_slopes": slopes,
                       "atm_vol": float(np.sqrt(total_var(0.0) / T))}
