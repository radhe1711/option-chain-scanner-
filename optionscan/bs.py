"""Black-76: options on the forward. Correct model for index options, which are
priced off the futures, not spot. Avoids needing a dividend assumption."""
import numpy as np
from scipy.optimize import brentq

SQRT2PI = np.sqrt(2.0 * np.pi)


def _ncdf(x):
    # erf-based normal CDF. Vectorised, no scipy.stats call overhead per strike.
    from scipy.special import ndtr
    return ndtr(x)


def _npdf(x):
    return np.exp(-0.5 * np.asarray(x, dtype=float) ** 2) / SQRT2PI


def _d1_d2(F, K, sigma, T):
    F, K, sigma = np.asarray(F, float), np.asarray(K, float), np.asarray(sigma, float)
    v = sigma * np.sqrt(T)
    with np.errstate(divide="ignore", invalid="ignore"):
        d1 = (np.log(F / K) + 0.5 * v * v) / v
    return d1, d1 - v


def price(F, K, sigma, T, df, right):
    """Undiscounted Black value times the discount factor `df`.

    df is taken from the chain itself (put-call parity regression), never assumed.
    """
    K = np.asarray(K, float)
    intrinsic = np.maximum(F - K, 0.0) if right == "CE" else np.maximum(K - F, 0.0)
    if T <= 0:
        return df * intrinsic
    d1, d2 = _d1_d2(F, K, sigma, T)
    if right == "CE":
        val = F * _ncdf(d1) - K * _ncdf(d2)
    else:
        val = K * _ncdf(-d2) - F * _ncdf(-d1)
    val = np.where(np.asarray(sigma, float) <= 0, intrinsic, val)
    return df * val


def greeks(F, K, sigma, T, df, right):
    """Greeks with respect to the forward. Delta/gamma are per 1 point of F,
    vega per 1.00 of vol (divide by 100 for per vol point), theta per year."""
    d1, d2 = _d1_d2(F, K, sigma, T)
    pdf = _npdf(d1)
    sqrtT = np.sqrt(T)
    delta = df * (_ncdf(d1) if right == "CE" else -_ncdf(-d1))
    gamma = df * pdf / (F * sigma * sqrtT)
    vega = df * F * pdf * sqrtT
    # theta = -dV/dT. Carry term + time-decay term, see docs/MATHS.md derivation.
    carry = -np.log(df) / T * price(F, K, sigma, T, df, right)
    theta = carry - df * F * pdf * sigma / (2.0 * sqrtT)
    return {"delta": delta, "gamma": gamma, "vega": vega, "theta": theta}


def implied_vol(target, F, K, T, df, right, lo=1e-4, hi=5.0):
    """Invert Black-76 for one option. Returns nan when the quote sits outside
    the no-arbitrage band, which is the honest answer for a stale or crossed quote."""
    if not np.isfinite(target) or target <= 0 or T <= 0:
        return np.nan
    intrinsic = df * (max(F - K, 0.0) if right == "CE" else max(K - F, 0.0))
    upper = df * (F if right == "CE" else K)
    if target <= intrinsic + 1e-12 or target >= upper:
        return np.nan

    def f(s):
        return float(price(F, K, s, T, df, right)) - target

    try:
        return brentq(f, lo, hi, xtol=1e-8, maxiter=200)
    except ValueError:
        return np.nan
