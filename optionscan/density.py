"""Terminal distribution of the index at expiry, read out of the option chain.

Delta is not a probability and the chain's own prices contain the whole
distribution, so the distribution is extracted directly rather than guessed:

    Breeden-Litzenberger (1978):  q(K) = (1 / DF) * d2C/dK2

The density that comes out of this is the RISK-NEUTRAL one. Under it every
fairly priced structure has an expected value of exactly zero, so ranking by
expected value under the risk-neutral measure is meaningless by construction
(test_zero_ev_under_risk_neutral proves this holds in the code). Any real edge
in short premium comes from the variance risk premium: implied vol prints above
the volatility that subsequently gets realised. `to_real_world` applies that
haircut, and it is the single assumption the whole ranking rests on.
"""
import numpy as np

from . import bs


class Density:
    def __init__(self, s_grid, q, forward, df_factor, T, label):
        self.s = s_grid
        self.q = q
        self.forward = forward
        self.df = df_factor
        self.T = T
        self.label = label
        self.ds = float(s_grid[1] - s_grid[0])

    def expect(self, payoff):
        return float(np.sum(payoff * self.q) * self.ds)

    def prob(self, mask):
        return float(np.sum(self.q[mask]) * self.ds)

    def _cum(self):
        """Cumulative mass and first moment of the grid, built once.

        Every integral the scan needs -- expected intrinsic value of a leg,
        probability over an interval -- is a difference of two entries in these,
        so a candidate costs a couple of array lookups instead of a pass over
        the grid. Same rectangle rule as expect() and prob(), so the numbers
        agree with them.
        """
        if getattr(self, "_cm", None) is None:
            w = self.q * self.ds
            self._cm = np.concatenate(([0.0], np.cumsum(w)))
            self._cs = np.concatenate(([0.0], np.cumsum(self.s * w)))
        return self._cm, self._cs

    def intrinsic_mean(self, right, K):
        """E[max(S-K,0)] for CE, E[max(K-S,0)] for PE. K may be an array."""
        cm, cs = self._cum()
        if right == "CE":
            p = np.searchsorted(self.s, K, side="right")
            return (cs[-1] - cs[p]) - K * (cm[-1] - cm[p])
        p = np.searchsorted(self.s, K, side="left")
        return K * cm[p] - cs[p]

    def quantile(self, p):
        # s and q never change after construction, so the CDF is built once.
        # It was being rebuilt per call, and a scan calls this twice per
        # candidate: 4001-point cumsum, ~200,000 times.
        if getattr(self, "_cdf", None) is None:
            c = np.cumsum(self.q) * self.ds
            self._cdf = c / c[-1]
        return float(np.interp(p, self._cdf, self.s))


def _call_curve(total_var, forward, df_factor, T, s_grid):
    k = np.log(s_grid / forward)
    sigma = np.sqrt(total_var(k) / T)
    return bs.price(forward, s_grid, sigma, T, df_factor, "CE")


def _bounds(total_var, T, n_sigma):
    """Grid half-widths, sized from the vol at each wing rather than at the money.

    Index skew makes the put wing run far above the ATM vol -- 28% against 13%
    is ordinary on NIFTY. Sizing the grid off the ATM vol therefore truncates
    real left-tail mass, and renormalising the remainder then redistributes it,
    which silently under-prices every low strike. The boundary vol is found by
    a short fixed-point iteration: widen, re-read the vol at the new edge,
    widen again. Each side is sized independently, so resolution is not wasted
    making the call wing symmetric with the put wing.
    """
    lo_w = hi_w = n_sigma * float(np.sqrt(total_var(0.0) / T)) * np.sqrt(T)
    for _ in range(6):
        lo_v = float(np.sqrt(total_var(-lo_w) / T))
        hi_v = float(np.sqrt(total_var(hi_w) / T))
        new_lo = n_sigma * lo_v * np.sqrt(T)
        new_hi = n_sigma * hi_v * np.sqrt(T)
        if abs(new_lo - lo_w) < 1e-6 and abs(new_hi - hi_w) < 1e-6:
            break
        lo_w, hi_w = max(lo_w, new_lo), max(hi_w, new_hi)
    # A steep wing makes that run away: one stock at Rs 1,639 got a grid reaching
    # Rs 43 lakh, with every real price inside two of its cells. Stop where options
    # are worth nothing at all, and never go past a seventh or seven times the price.
    lo_w, hi_w = min(lo_w, 2.0), min(hi_w, 2.0)
    k = np.linspace(0.0, 1.0, 400)[1:]
    lo_w = _worthless_from(lo_w * k, -lo_w * k, "PE", total_var, T)
    hi_w = _worthless_from(hi_w * k, hi_w * k, "CE", total_var, T)
    return lo_w, hi_w


def _worthless_from(width, k, right, total_var, T):
    value = bs.price(1.0, np.exp(k), np.sqrt(total_var(k) / T), T, 1.0, right)
    dead = np.flatnonzero(value < 1e-13)
    return float(width[dead[0]] if dead.size else width[-1])


def build(total_var, forward, df_factor, T, n_sigma, n_points, label="risk_neutral"):
    atm_vol = float(np.sqrt(total_var(0.0) / T))
    lo_w, hi_w = _bounds(total_var, T, n_sigma)
    lo, hi = forward * np.exp(-lo_w), forward * np.exp(hi_w)
    # At least 80 cells to one standard deviation: near expiry the far wings are
    # hundreds of them away, and a fixed count left NIFTY with cells 43 points wide.
    cells = min((hi - lo) / (forward * atm_vol * np.sqrt(T)) * 80, 60_000)
    s_grid = np.linspace(lo, hi, max(int(n_points), int(cells) + 1))
    calls = _call_curve(total_var, forward, df_factor, T, s_grid)

    h = s_grid[1] - s_grid[0]
    q = np.zeros_like(s_grid)
    q[1:-1] = (calls[2:] - 2 * calls[1:-1] + calls[:-2]) / (h * h) / df_factor
    # Negative density means the fitted smile breaches the butterfly no-arbitrage
    # condition at that strike. Clipping is the standard repair; the amount
    # clipped is reported so a badly fitted chain cannot pass silently.
    neg = float(-np.sum(np.minimum(q, 0.0)) * h)
    q = np.maximum(q, 0.0)
    mass = float(np.sum(q) * h)
    if mass <= 0:
        raise ValueError("degenerate density; smile fit failed")
    q /= mass

    # The forward is known exactly from the parity regression, and it must be
    # the mean of this density. The fit leaves a sub-point discrepancy, and that
    # discrepancy lands in full on deep in-the-money legs, whose delta is 1 and
    # whose value is therefore just (mean - strike). Translating the grid by the
    # error enforces the known constraint while preserving the shape of the
    # distribution; at a fraction of an index point the distortion is nil.
    raw_mean = float(np.sum(s_grid * q) * h)
    drift_fix = forward - raw_mean
    s_grid = s_grid + drift_fix

    d = Density(s_grid, q, forward, df_factor, T, label)
    d.diagnostics = {
        "mass_before_norm": mass,
        "negative_mass_clipped": neg,
        # Mean must equal the forward: the discounted index is a martingale under
        # the risk-neutral measure. A large error means the fit is broken.
        "martingale_error_pts": float(np.sum(s_grid * q) * h - forward),
        "mean_drift_corrected_pts": float(drift_fix),
        "grid_lo": float(lo), "grid_hi": float(hi),
        # Mass sitting at the very edge of the grid means the grid is too narrow
        # and the tail is being clipped rather than resolved.
        "edge_mass_frac": float((q[:3].sum() + q[-3:].sum()) * h),
    }
    return d


def to_real_world(total_var, vrp):
    """Shrink implied vol by the variance risk premium, keeping the skew shape.

    sigma_rw(k) = sigma_rn(k) * (1 - vrp)  =>  w_rw(k) = w_rn(k) * (1 - vrp)^2

    The forward is left alone, so no equity drift is credited to bullish
    structures. That is deliberately conservative: drift over a weekly or
    monthly horizon is tiny next to vol, and assuming it would flatter every
    long-delta trade in the ranking.
    """
    if not 0.0 <= vrp < 1.0:
        raise ValueError("vrp must be in [0, 1)")
    scale = (1.0 - vrp) ** 2
    return lambda k: total_var(k) * scale
