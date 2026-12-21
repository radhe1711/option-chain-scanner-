"""Enumerate candidate positions from the live chain and the config templates."""
import itertools

import numpy as np

from .payoff import fill_price, is_defined_risk


def _eval(expr, scope):
    # config.yaml is user-owned and sits at the same trust level as the code,
    # so a builtins-free eval is the whole expression parser.
    return float(eval(expr, {"__builtins__": {}}, dict(scope)))


def tradeable(df, right, liq):
    """Strikes where this right is actually tradeable, not just quoted."""
    tag = "ce" if right == "CE" else "pe"
    bid, ask, mid = df[f"{tag}_bid"], df[f"{tag}_ask"], df[f"{tag}_mid"]
    spread = df[f"{tag}_spread"]
    ok = (
        mid.notna() & (bid > 0) & (ask > 0)
        & (df[f"{tag}_oi"].fillna(0) >= liq["min_oi"])
        & (df[f"{tag}_vol"].fillna(0) >= liq["min_volume"])
        & ((spread / mid <= liq["max_spread_pct"]) | (spread <= liq["max_abs_spread"]))
    )
    return set(df.loc[ok, "strike"].astype(float))


def generate(cfg, df, forward, atm_vol, T, direction, action, modelled=None,
             strike_window=None):
    """Yield (name, legs) for every candidate that is hedged and tradeable.

    `modelled` is the set of strikes the smile fit actually covers. A strike
    whose quote was too noisy to enter the fit is also too noisy to trade on:
    its fill would come from a live quote while its probability came from an
    extrapolated curve, and the two need not agree. Restricting the tradeable
    set to modelled strikes is what keeps expected value self-consistent.

    `direction` or `action` of None means do not filter templates on that field,
    which is what range mode uses: a target band is not a direction, so every
    template is enumerated and the range-coverage test decides what survives.

    `strike_window` widens or narrows the anchor search beyond `band_sigma`.
    Range mode passes the user's band, because a band sitting outside
    +/- band_sigma of the forward cannot be covered by any anchor inside it.
    """
    scan, liq = cfg["scan"], cfg["liquidity"]
    band = cfg["scan"]["band_sigma"] * atm_vol * np.sqrt(T)
    lo, hi = forward * np.exp(-band), forward * np.exp(band)
    if strike_window is not None:
        lo, hi = min(lo, strike_window[0]), max(hi, strike_window[1])
    anchors_pool = sorted(float(s) for s in df.strike if lo <= s <= hi)
    ok_strikes = {r: tradeable(df, r, liq) for r in ("CE", "PE")}
    if modelled is not None:
        ok_strikes = {r: v & set(modelled) for r, v in ok_strikes.items()}
    rows = {float(r.strike): r for _, r in df.iterrows()}
    seen = set()

    for name, tpl in cfg["structures"].items():
        if direction is not None and tpl["direction"] != direction:
            continue
        if action is not None and tpl["action"] != action:
            continue
        a_names, w_names = tpl.get("anchors", []), tpl.get("widths", [])
        for a_vals in itertools.product(anchors_pool, repeat=len(a_names)):
            for w_vals in itertools.product(scan["widths"], repeat=len(w_names)):
                scope = dict(zip(a_names, a_vals)) | dict(zip(w_names, w_vals))
                if any(not _eval(c, scope) for c in tpl.get("constraints", [])):
                    continue
                legs, bad = [], False
                for spec in tpl["legs"]:
                    k = _eval(spec["strike"], scope)
                    if k not in ok_strikes[spec["right"]]:
                        bad = True
                        break
                    px = fill_price(rows[k], spec["right"], spec["qty"], cfg["fills"]["model"])
                    if not np.isfinite(px) or px <= 0:
                        bad = True
                        break
                    legs.append({"right": spec["right"], "qty": int(spec["qty"]),
                                 "strike": k, "fill": px})
                if bad or not is_defined_risk(legs):
                    continue
                key = (name, tuple(sorted((l["right"], l["qty"], l["strike"]) for l in legs)))
                if key in seen:
                    continue
                seen.add(key)
                yield name, legs
