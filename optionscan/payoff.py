"""Expiry payoff of a multi-leg position, and the metrics the ranking uses."""
import numpy as np

from . import bs, costs


def intrinsic(right, strike, s):
    return np.maximum(s - strike, 0.0) if right == "CE" else np.maximum(strike - s, 0.0)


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


def span_values(strikes, forward, spot, total_var, T, df, atm_vol, cfg):
    """Every option's value in NSE's 16 SPAN scenarios, a row per strike.

    One day ahead, with the price moved by thirds of the scan range and volatility
    up or down at each, plus twice the range with 35% of the change counted. NSE sets
    the ranges: 6 daily sigmas x sqrt(2) and a quarter of volatility, or its minimum
    if that is more.
    """
    iv = np.sqrt(total_var(np.log(strikes / forward)) / T)[:, None]
    K = strikes[:, None]
    move = spot * max(cfg.get("price_scan", 0.093), 6 * np.sqrt(2) * atm_vol / np.sqrt(252))
    shift = max(cfg.get("vol_scan", 0.04), atm_vol / 4)
    F = forward + move * np.r_[np.repeat(np.arange(-3, 4) / 3, 2), -2, 2]
    vol = np.maximum(iv + shift * np.r_[np.tile([-1, 1], 7), 0, 0], 0.01)
    out = {"strikes": strikes}
    for right in ("CE", "PE"):
        v = bs.price(F, K, vol, max(T - 1 / 365, 1e-6), df, right)
        v[:, -2:] = 0.35 * v[:, -2:] + 0.65 * bs.price(forward, K, iv, T, df, right)
        out[right] = v
    return out


def margin_required(K, P, qty, rights, lot, spot, exposure, span=None):
    """What the broker blocks per candidate, in the three parts NSE charges.

    The premium of the bought legs, which is paid up front and not offset by what
    the sold legs bring in; the exposure margin on every short lot, which a hedge
    does not reduce; and SPAN, the least the legs are worth in any scenario of `span`
    (from span_values). Without `span` it is the least they can pay at expiry: the
    same for spreads, condors and butterflies, far too much for backspreads, whose
    worst case needs the price to sit on one strike on the last day.

    On 88 trades Dhan priced on 22 Dec 2026 the typical miss was 0.4% on those and
    2.6% on backspreads (worst 23%, on a 260-rupee stock; it was 33% on average before).

    shortcut: the delivery margin on a stock's in-the-money bought legs in its last
    four trading days is left out (2% of contract value on the first of them); ask
    Dhan's margincalculator/multi if an exact figure is ever needed.
    """
    if span is None:
        worst = _pnl_at(K, K, lot * qty, rights, np.zeros(len(K))).min(1)
    else:
        worst = lot * sum(q * span[right][np.searchsorted(span["strikes"], K[:, j])]
                          for j, (q, right) in enumerate(zip(qty, rights))).min(1)
    return (lot * (P * np.maximum(qty, 0)).sum(1)
            + exposure * spot * lot * np.maximum(-qty, 0).sum()
            - np.minimum(worst, 0.0))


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
    # The strikes count however unlikely they are: that loss is written into the trade.
    corners = curve(legs, np.array([lg["strike"] for lg in legs], float), lot, cost_cfg, dens.df)[0]
    max_loss = float(min(pnl[win].min(), corners.min()))
    max_profit = float(pnl[win].max())
    col = lambda key: np.array([[lg[key] for lg in legs]], float)
    margin = float(margin_required(col("strike"), col("fill"), col("qty")[0],
                                   [lg["right"] for lg in legs], lot, dens.forward,
                                   margin_cfg.get("exposure", 0.02), margin_cfg.get("span"))[0])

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
    span = credit - max_loss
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
        "breakevens": breakevens(dens.s[win], pnl[win]) if tails else [],
        "pnl_curve": pnl,
    }


def _pnl_at(x, K, coef, rights, carried):
    """Net P&L at settlement prices `x`, shape (candidates, points)."""
    y = np.repeat(carried[:, None], x.shape[1], axis=1)
    for j, right in enumerate(rights):
        d = x - K[:, j:j + 1]
        if right == "PE":
            np.negative(d, out=d)
        np.maximum(d, 0.0, out=d)
        y += coef[j] * d
    return y


def _extreme_points(p, grid, lo, hi):
    """Grid indices that can hold the extremes of a piecewise-linear payoff.

    `p` holds, per candidate, the grid index where each kink starts. Inside one
    linear piece the extremes of a straight line over a set of points are its two
    end points, so the min and max over the whole window are among the grid
    points bracketing a kink, plus the window's own ends -- a dozen points
    instead of four thousand.
    """
    return grid[np.concatenate([np.clip(p, lo, hi), np.clip(p - 1, lo, hi)], axis=1)]


def screen(block, dens, lot, cost_cfg, margin_cfg, target=None, level=None, fair=None):
    """Ranking metrics for one template's candidates, as arrays.

    Same numbers as `evaluate`, computed without ever building a payoff curve.
    The payoff is piecewise linear in the settlement price with a kink only at
    the structure's own strikes, so the integrals come out of the density's
    cumulative moments and the extremes out of the few grid points that bracket
    each kink. The probability of profit is read off the exact break-even
    points rather than by counting grid cells.

    `evaluate` is still what produces the curve, CVaR and break-evens for the
    handful of rows actually shown; this is the filter the whole search runs
    through.

    `fair` is the chain's own risk-neutral density. Under it a trade is worth its
    costs and half-spreads less than nothing, so one that comes out ahead contains
    a price that cannot be right: `free_money` marks it.
    """
    legs, K, P = block["legs"], block["strike"], block["fill"]
    qty = np.array([lg["qty"] for lg in legs], float)
    rights = [lg["right"] for lg in legs]
    n, L = K.shape
    s, cm = dens.s, dens._cum()[0]

    # One coefficient per leg folds the payoff and the exercise STT on a long
    # leg together: both are proportional to the same intrinsic value.
    coef = lot * qty * np.where(qty > 0, 1.0 - cost_cfg["stt_exercise_intrinsic"], 1.0)

    buy = qty > 0
    turn = P * lot * np.abs(qty)
    exch_sebi = (cost_cfg["exchange_txn"] + cost_cfg["sebi_turnover"]) * turn.sum(1)
    brok = cost_cfg["brokerage_per_order"] * L
    entry = (cost_cfg["stt_sell_premium"] * turn[:, ~buy].sum(1)
             + cost_cfg["stamp_duty_buy"] * turn[:, buy].sum(1)
             + exch_sebi + brok
             + cost_cfg["gst"] * (brok + exch_sebi))
    credit = -(P * (qty * lot)).sum(1)
    carried = (credit - entry) / dens.df

    def mean(d):
        return carried * d._cum()[0][-1] + sum(
            coef[j] * d.intrinsic_mean(right, K[:, j]) for j, right in enumerate(rights))
    ev = mean(dens)

    # Kinks, in order, with the grid's own ends as the outer bounds.
    X = np.empty((n, L + 2))
    X[:, 0] = s[0]
    X[:, 1:L + 1] = np.sort(np.clip(K, s[0], s[-1]), axis=1)
    X[:, L + 1] = s[-1]
    Y = _pnl_at(X, K, coef, rights, carried)
    p = np.searchsorted(s, X, side="left")
    p[:, L + 1] = s.size                     # the last piece owns the last point

    # Probability of profit: each piece is a straight line, so its profitable
    # part runs from a break-even point to the piece's end. The pieces partition
    # the grid, so their masses just add.
    pop = np.zeros(n)
    for i in range(L + 1):
        y0, y1, lo, hi = Y[:, i], Y[:, i + 1], p[:, i], p[:, i + 1]
        pos0, pos1 = y0 > 0, y1 > 0
        den = y1 - y0
        root = X[:, i] - y0 * (X[:, i + 1] - X[:, i]) / np.where(den == 0.0, 1.0, den)
        a = np.where(pos1 & ~pos0, np.searchsorted(s, root, side="right"), lo)
        b = np.where(pos0 & ~pos1, np.searchsorted(s, root, side="left"), hi)
        a = np.where(~pos0 & ~pos1, b, a)                        # nothing profitable here
        pop += cm[np.clip(b, lo, hi)] - cm[np.clip(a, lo, hi)]

    # Worst and best case are read over a 1-in-10,000 range rather than over the
    # whole grid, for the reason given in `evaluate`.
    wlo = int(np.searchsorted(s, dens.quantile(1e-4), "left"))
    whi = int(np.searchsorted(s, dens.quantile(1.0 - 1e-4), "right")) - 1
    Yw = _pnl_at(_extreme_points(p, s, wlo, whi), K, coef, rights, carried)
    max_loss = np.minimum(Yw.min(1), _pnl_at(K, K, coef, rights, carried).min(1))
    max_profit = Yw.max(1)
    margin = margin_required(K, P, qty, rights, lot, dens.forward,
                             margin_cfg.get("exposure", 0.02), margin_cfg.get("span"))
    span = credit - max_loss

    with np.errstate(divide="ignore", invalid="ignore"):
        out = {
            "pop": pop, "ev": ev, "max_profit": max_profit, "max_loss": max_loss,
            "margin": margin, "net_cashflow": credit, "entry_costs": entry,
            "ev_per_margin": np.where(margin > 0, ev / margin, np.nan),
            "credit_to_width": np.where(span > 0, credit / span, np.nan),
        }
    if fair is not None:
        out["free_money"] = mean(fair) > 0
    if level is not None:
        out["pnl_at_level"] = _pnl_at(np.full((n, 1), float(level)), K, coef, rights, carried)[:, 0]
    if target is not None:
        t_lo, t_hi = float(target[0]), float(target[1])
        blo = int(np.searchsorted(s, t_lo, "left"))
        bhi = int(np.searchsorted(s, t_hi, "right")) - 1
        # A band narrower than the grid step selects nothing; fall back to the
        # nearest grid point, as `evaluate` does.
        if bhi < blo:
            blo = bhi = int(np.argmin(np.abs(s - 0.5 * (t_lo + t_hi))))
        worst = _pnl_at(_extreme_points(p, s, blo, bhi), K, coef, rights, carried).min(1)
        out["p_in_range"] = float(cm[bhi + 1] - cm[blo])
        out["min_pnl_in_range"] = worst
        out["covers_range"] = worst > 0
    return out
