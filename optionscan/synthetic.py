"""A chain built from a known smile, in Dhan's exact response shape.

Used by --synthetic for dry runs and by the test suite. Because the true
forward, discount factor and smile are known, every calibration step can be
checked against ground truth instead of being eyeballed.
"""
import numpy as np

from . import bs

TRUTH = {"forward": 25000.0, "df": 0.9947, "T": 30.0 / 365.0,
         "sigma_atm": 0.135, "skew": -0.55, "curv": 1.8, "step": 50.0}


def true_vol(k, t=TRUTH):
    """Downward-sloping smile in log-moneyness: puts bid up, as in a real index."""
    return np.maximum(t["sigma_atm"] + t["skew"] * k + t["curv"] * k * k, 0.03)


def build(t=TRUTH, n_sigma=4.0, spread_bps=50.0, seed=0):
    rng = np.random.default_rng(seed)
    F, T, df, step = t["forward"], t["T"], t["df"], t["step"]
    half = n_sigma * t["sigma_atm"] * np.sqrt(T) * F
    strikes = np.arange(round((F - half) / step) * step, F + half + step, step)
    oc = {}
    for K in strikes:
        k = np.log(K / F)
        sig = float(true_vol(k, t))
        row = {}
        for right, tag in (("CE", "ce"), ("PE", "pe")):
            mid = float(bs.price(F, K, sig, T, df, right))
            if mid < 0.05:
                row[tag] = {"last_price": 0.0, "top_bid_price": 0.0, "top_ask_price": 0.0,
                            "implied_volatility": 0.0, "oi": 0, "volume": 0, "greeks": {}}
                continue
            # Realistic NIFTY index-option book: roughly 0.5% of premium at the
            # money, tightening to a few ticks in the wings. Absolute spreads
            # shrink with premium even though the percentage spread widens.
            hs = max(0.025, mid * spread_bps / 1e4 + 0.05)
            g = bs.greeks(F, K, sig, T, df, right)
            row[tag] = {
                "last_price": round(mid, 2),
                "top_bid_price": round(mid - hs, 2),
                "top_ask_price": round(mid + hs, 2),
                "implied_volatility": round(sig * 100.0, 2),
                "oi": int(max(0, 60000 * np.exp(-(k / 0.05) ** 2) + rng.integers(0, 4000))),
                "volume": int(max(0, 30000 * np.exp(-(k / 0.05) ** 2) + rng.integers(0, 2000))),
                "greeks": {"delta": round(float(g["delta"]), 4)},
            }
        oc[f"{K:.6f}"] = row
    return oc, F * df / df  # spot reported by the broker; forward differs by carry
