"""Expiry payoff of a multi-leg position, and the metrics the ranking uses."""
import numpy as np

from . import bs, costs


def intrinsic(right, strike, s):
    return np.maximum(s - strike, 0.0) if right == "CE" else np.maximum(strike - s, 0.0)


def fill_price(row, right, qty, model):
    """Realistic entry price. Buying lifts the ask, selling hits the bid."""
    tag = "ce" if right == "CE" else "pe"
    bid, ask, mid = row[f"{tag}_bid"], row[f"{tag}_ask"], row[f"{tag}_mid"]
    if not np.isfinite(mid):
        return np.nan
    if model == "mid":
        return float(mid)
    return float(ask if qty > 0 else bid)


def net_cashflow(legs, lot):
    """Positive for a net credit, negative for a net debit."""
    return float(-sum(lg["qty"] * lg["fill"] * lot for lg in legs))


def curve(legs, s_grid, lot, cost_cfg, df_factor):
    """Net rupee P&L per lot-set across settlement prices, all charges included.

    Stated in EXPIRY-DATE rupees. The premium and the charges change hands
    today, the payoff lands at expiry, and the two cannot be added until they
    sit on the same date, so the entry cashflow is carried forward by dividing
    by the discount factor. Skipping this leaves a bias of (1/DF - 1) times the
    premium -- about 0.5% of premium on a monthly expiry. That bias is
    proportional to premium size, so it does not cancel in a ranking: it
    silently rewards whichever structure trades the most premium. The
    zero-expected-value test under the risk-neutral measure is what exposes it.
    """
    gross = np.zeros_like(s_grid, dtype=float)
    for lg in legs:
        gross += lg["qty"] * intrinsic(lg["right"], lg["strike"], s_grid) * lot
    entry, breakdown = costs.entry_costs(legs, lot, cost_cfg)
    carried = (net_cashflow(legs, lot) - entry) / df_factor
    pnl = gross + carried - costs.exercise_stt(legs, s_grid, lot, cost_cfg)
    return pnl, entry, breakdown


def breakevens(s_grid, pnl):
    sign = np.sign(pnl)
    idx = np.where(np.diff(sign) != 0)[0]
    out = []
    for i in idx:
        x0, x1, y0, y1 = s_grid[i], s_grid[i + 1], pnl[i], pnl[i + 1]
        out.append(float(x0 - y0 * (x1 - x0) / (y1 - y0)) if y1 != y0 else float(x0))
    return out


def is_defined_risk(legs):
    """Formal bounded-loss test, not a whitelist of strategy names.

    Payoff slope far above every strike is the net call quantity; far below, the
    net put quantity. Both must be non-negative or the loss runs away in that
    direction. This is the constraint that keeps every suggestion hedged.
    """
    net_ce = sum(lg["qty"] for lg in legs if lg["right"] == "CE")
    net_pe = sum(lg["qty"] for lg in legs if lg["right"] == "PE")
    return net_ce >= 0 and net_pe >= 0


def net_greeks(legs, forward, total_var, T, df_factor, lot):
    agg = {"delta": 0.0, "gamma": 0.0, "vega": 0.0, "theta": 0.0}
    for lg in legs:
        k = np.log(lg["strike"] / forward)
        sigma = float(np.sqrt(total_var(k) / T))
        g = bs.greeks(forward, lg["strike"], sigma, T, df_factor, lg["right"])
        for key in agg:
            agg[key] += float(g[key]) * lg["qty"] * lot
    agg["vega"] /= 100.0      # per vol point
    agg["theta"] /= 365.0     # per calendar day
    return agg


def evaluate(legs, dens, lot, cost_cfg, margin_cfg, target=None, tails=True):
    """Metrics for one structure. `target` is an optional (lo, hi) index band.

    When given, three extra fields are reported: the probability the index
    settles inside the band, the WORST P&L anywhere inside it, and whether the
    whole band is profitable. The worst-inside-band figure is the one that
    matters for a range view: a structure can carry a high overall probability
    of profit and still lose across part of the band the user named, because
    POP is measured against the whole distribution, not against their view.
    """
    pnl, entry, breakdown = curve(legs, dens.s, lot, cost_cfg, dens.df)

    # Worst and best case are read over a 1-in-10,000 range rather than over the
    # whole grid. The grid deliberately runs out to where the density is 1e-28,
    # and exercise STT on a deep in-the-money long wing keeps growing with the
    # move, so the raw minimum is taken at an index level that cannot occur and
    # would overstate both the loss and the margin blocked against it.
    lo, hi = dens.quantile(1e-4), dens.quantile(1.0 - 1e-4)
    win = (dens.s >= lo) & (dens.s <= hi)
    max_loss = float(pnl[win].min())
    max_profit = float(pnl[win].max())
    margin = abs(max_loss) * margin_cfg["multiplier"]

    # CVaR and the breakeven points are reported, never filtered on, so they
    # are skipped while ranking and filled in afterwards for the handful of
    # rows actually shown. The argsort alone was a third of a scan: it ran on
    # every one of ~100,000 candidates to serve the ten that get printed.
    cvar5 = float("nan")
    if tails:
        order = np.argsort(pnl)
        w = dens.q[order] * dens.ds
        cum = np.cumsum(w)
        tail = cum <= 0.05
        if not tail.any():
            tail[0] = True
        cvar5 = float(np.sum(pnl[order][tail] * w[tail]) / np.sum(w[tail]))

    credit = net_cashflow(legs, lot)
    span = credit + abs(max_loss)
    ev = dens.expect(pnl)
    extra = {}
    if target is not None:
        t_lo, t_hi = float(target[0]), float(target[1])
        inside = (dens.s >= t_lo) & (dens.s <= t_hi)
        # A band narrower than the grid step selects nothing; fall back to the
        # nearest grid point so a tight range is still scored rather than
        # silently treated as always-profitable.
        if not inside.any():
            inside = np.zeros_like(dens.s, dtype=bool)
            inside[int(np.argmin(np.abs(dens.s - 0.5 * (t_lo + t_hi))))] = True
        worst = float(pnl[inside].min())
        extra = {
            "p_in_range": dens.prob(inside),
            "min_pnl_in_range": worst,
            "covers_range": bool(worst > 0),
        }
    return {
        **extra,
        "pop": dens.prob(pnl > 0),
        "ev": ev,
        "ev_per_margin": ev / margin if margin > 0 else float("nan"),
        "max_profit": max_profit,
        "max_loss": max_loss,
        "margin": margin,
        "net_cashflow": credit,
        "credit_to_width": credit / span if span > 0 else float("nan"),
        "cvar5": cvar5,
        "entry_costs": entry,
        "cost_breakdown": breakdown,
        "breakevens": breakevens(dens.s, pnl) if tails else [],
        "pnl_curve": pnl,
    }
