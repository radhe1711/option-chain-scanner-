"""One-shot scanner: give it a direction and buy/sell, get ranked hedged structures."""
import argparse
import datetime as dt
import sys

import numpy as np
import yaml

from . import (chain, density, dhan, instruments, momentum, outlook, payoff, settings,
               structures, synthetic)


def year_fraction(expiry, now=None):
    """Calendar-time to the 15:30 IST expiry settlement."""
    now = now or dt.datetime.now()
    exp = dt.datetime.strptime(expiry, "%Y-%m-%d").replace(hour=15, minute=30)
    return max((exp - now).total_seconds() / (365.0 * 24 * 3600), 1.0 / (365 * 24))


_SEGMENT = {}            # symbol -> the segment Dhan accepted, for this process


def fetch_chain(cfg, inst, expiry=None):
    """(oc, spot, expiry) for one instrument, settling a stock's segment once.

    Dhan documents UnderlyingSeg=IDX_I for indices but not the stock
    equivalent, so market.stock_segments lists the candidates and the first
    that returns an expiry list is remembered. The memo is per process: a
    one-shot CLI run pays one extra call, the long-running UI pays it once.
    """
    tried = []
    for seg in ([_SEGMENT[inst["name"]]] if inst["name"] in _SEGMENT else
                ([inst["segment"]] if inst["kind"] == "index"
                 else list(dict.fromkeys([inst["segment"]]
                           + list(cfg["market"].get("stock_segments") or []))))):
        try:
            exps = dhan.expiry_list(inst["scrip"], seg)
        except Exception as e:
            tried.append(f"{seg}: {type(e).__name__}: {e}")
            continue
        _SEGMENT[inst["name"]] = seg
        exp = expiry or exps[0]
        oc, spot = dhan.option_chain(inst["scrip"], seg, exp)
        return oc, spot, exp
    raise RuntimeError(
        f"could not read an option chain for {inst['name']} (scrip {inst['scrip']}). "
        "Tried these underlying segments:\n  " + "\n  ".join(tried)
        + "\nIf one of them is right for stocks, put it first in "
          "market.stock_segments in config.yaml.")


def calibrate(cfg, oc, spot, T):
    df = chain.normalise(oc, spot)
    forward, df_factor, parity = chain.forward_and_discount(df, cfg["model"]["atm_window"], T)
    ivs, iv_diag = chain.strike_ivs(df, forward, df_factor, T,
                                   cfg["model"]["max_iv_uncertainty"],
                                   cfg["model"].get("max_iv_uncertainty_rel"))
    total_var, smile = chain.fit_smile(ivs, forward, T, cfg["model"]["min_smile_strikes"])
    modelled = set(ivs.strike.astype(float))
    return df, forward, df_factor, total_var, {**parity, **iv_diag, **smile, "modelled": modelled}


SORTS = {
    # Equal probability is broken by expected value per rupee of margin, so a
    # tie between two structures with the same POP does not resolve arbitrarily.
    # POP is rounded first, at a precision far below anything the output shows:
    # it comes out of a numerical integral, so two structures that are genuinely
    # tied can still differ in the last bit of a float, and leaving that in the
    # key hands the top spot to rounding error instead of to the better edge.
    "pop": lambda r: (round(r["pop"], 9), r["ev_per_margin"]),
    "ev": lambda r: (r["ev_per_margin"],),
    # What the position makes per rupee blocked if the user's level is right.
    "target": lambda r: (r["pnl_at_level"] / r["margin"],),
}


def parse_range(text, spot=None):
    """'24800-25400' or '24800:25400' -> (24800.0, 25400.0), lower bound first."""
    for sep in ("-", ":", ".."):
        if sep in text.replace(" ", ""):
            a, _, b = text.replace(" ", "").partition(sep)
            try:
                lo, hi = float(a), float(b)
            except ValueError:
                break
            if lo == hi:
                raise ValueError("range bounds are equal; give a band, not a point")
            return (min(lo, hi), max(lo, hi))
    raise ValueError(f"could not read a range from {text!r}; use LOW-HIGH, e.g. 24800-25400")


def run(cfg, direction, action, oc, spot, T, measure, vrp, target=None, sort=None,
        level=None, context=None, kind="index"):
    """Rank structures. `target` is an (lo, hi) index band instead of a direction.

    In range mode no template is filtered by direction or buy/sell: a band is
    not a direction, so everything is enumerated and the range-coverage test is
    what selects. Structures that do not stay profitable across the whole band
    are dropped when `scan.require_range_cover` is set, because a structure that
    loses inside the user's own view is not an answer to it, whatever its POP.

    `level` is where the user expects the index at expiry. Only structures that
    make money there are kept. `context` is outlook.context(): news, flows and
    price history, or None to judge from the chain alone.
    """
    if level is not None and ((direction == "bullish" and level <= spot)
                              or (direction == "bearish" and level >= spot)):
        raise ValueError(f"your view is {direction} but {level:,.0f} is "
                         f"{'below' if level < spot else 'above' if level > spot else 'at'} "
                         f"the current {spot:,.0f}; change the level or the direction")
    df, forward, df_factor, tv_rn, diag = calibrate(cfg, oc, spot, T)
    atm_vol = diag["atm_vol"]
    # The grid the chain is actually quoted on beats any stored value for it.
    step = instruments._modal_gap(df.strike.tolist())
    if step:
        cfg["market"]["strike_step"] = step
    diag["strike_step"] = cfg["market"]["strike_step"]
    tv = density.to_real_world(tv_rn, vrp) if measure == "real_world" else tv_rn
    dens = density.build(tv, forward, df_factor, T, cfg["model"]["grid_sigma"],
                         cfg["model"]["grid_points"], measure)
    diag.update(dens.diagnostics)
    diag["mass_outside_quoted_strikes"] = (
        dens.prob(dens.s < df.strike.min()) + dens.prob(dens.s > df.strike.max()))

    lot, scan = cfg["market"]["lot_size"], cfg["scan"]

    # The largest move, as opposed to the settling level the density gives.
    # Defaults are inline because a config.yaml written by an older version of
    # this program is still a valid one to run with.
    mcfg = cfg.get("momentum") or {}
    mins = momentum.minutes_left()
    # Outside market hours nothing is left of today, and a table of zeros reads
    # as a broken scan rather than as "the session is over". Roll to the next
    # full session and say which one is being shown.
    next_session = mins <= 0
    if next_session:
        mins = momentum.SESSION_MINUTES
    s_session = momentum.session_sigma(
        atm_vol, vrp if measure == "real_world" else 0.0,
        mcfg.get("gap_share", 0.70), mins,
        trading_days=mcfg.get("trading_days", 252))
    s_expiry = momentum.horizon_sigma(
        atm_vol, vrp if measure == "real_world" else 0.0, T)
    diag["momentum"] = {
        "minutes_left": mins, "next_session": next_session,
        "sigma_session": s_session, "sigma_expiry": s_expiry,
        "session": momentum.levels(spot, s_session),
        "expiry": momentum.levels(spot, s_expiry),
        "session_range_pts": float(spot * (np.exp(momentum.mean_range(s_session) / 2)
                                           - np.exp(-momentum.mean_range(s_session) / 2))),
    }

    # "auto" asks the fitted chain for the band instead of the user. It has to
    # wait until the density exists, and it is read off the SETTLING
    # distribution rather than the intraday maximum: range mode keeps
    # structures profitable at expiry, which is where they are held to.
    if target == "auto":
        a = float(scan.get("auto_range_prob", 0.80))
        target = (dens.quantile((1 - a) / 2), dens.quantile((1 + a) / 2))
        diag["auto_range_prob"] = a
    if target is not None:
        direction = action = None
    sort = sort or scan.get("sort", "pop")
    if sort not in SORTS:
        raise ValueError(f"sort must be one of {', '.join(SORTS)}")
    if sort == "target" and level is None:
        raise ValueError("ranking by target needs the level you expect at expiry")
    # Always the real-world distribution: risk_neutral is a diagnostic, not a forecast.
    grid = forward, df_factor, T, cfg["model"]["grid_sigma"], cfg["model"]["grid_points"]
    rw, fair = ((dens, density.build(tv_rn, *grid)) if measure == "real_world"
                else (density.build(density.to_real_world(tv_rn, vrp), *grid), None))
    margin_cfg = cfg["margin"]
    if kind == "stock":
        margin_cfg = {**margin_cfg, "exposure": margin_cfg.get("exposure_stock", 0.035)}
    diag["market_open"], diag["impossible"] = momentum.market_open(), 0
    diag["outlook"] = outlook.estimate(rw, df, spot, T, momentum.horizon_sigma(atm_vol, vrp, T),
                                       cfg, level, context, kind)
    rows = []
    keys = ("pop", "ev", "ev_per_margin", "max_profit", "max_loss", "margin",
            "net_cashflow", "credit_to_width", "entry_costs")
    if target is not None:
        keys += ("min_pnl_in_range",)
    if level is not None:
        keys += ("pnl_at_level",)
    for blk in structures.blocks(cfg, df, forward, atm_vol, T, direction, action,
                                 diag["modelled"],
                                 strike_window=target or (level and (level, level))):
        m = payoff.screen(blk, dens, lot, cfg["costs"], margin_cfg, target=target,
                          level=level, fair=fair)
        keep = (m["margin"] >= scan["min_margin"]) & (m["pop"] >= scan["min_pop"])
        keep &= ~((m["net_cashflow"] > 0)
                  & (m["credit_to_width"] < scan["min_credit_to_width"]))
        # Ranking by POP alone selects whichever structure has the widest profit
        # zone, and the widest zone is bought by giving up reward. On a fairly
        # priced chain that trade has an expected value at or below zero, so the
        # POP rank hands back a position that loses money on average and merely
        # loses it rarely. This floor is what keeps a POP ranking honest; it is
        # not a view, it is the no-free-lunch condition.
        #
        # It is applied under the real-world measure only. Under the risk-neutral
        # measure EV is zero for every fairly priced structure BY CONSTRUCTION,
        # so the floor would empty the list rather than filter it, and would
        # destroy the one diagnostic that proves the engine adds no phantom edge.
        if measure == "real_world":
            keep &= m["ev"] >= scan.get("min_ev", 0.0)
        if target is not None:
            # A range view is a time-decay trade, so the position must be a net
            # credit. Without this, ranking a range by POP returns a deep
            # in-the-money DEBIT spread: its payoff inside the band is nearly
            # fixed, so it "covers" the band and scores a high POP while making
            # a few hundred rupees against tens of thousands of margin and a
            # NEGATIVE expected value. min_credit_to_width cannot catch it,
            # because that filter only looks at positions taken for a credit.
            if scan.get("require_credit_in_range", True):
                keep &= m["net_cashflow"] > 0
            if scan.get("require_range_cover", True):
                keep &= m["covers_range"]
        if level is not None:
            keep &= m["pnl_at_level"] > 0
        if fair is not None:
            diag["impossible"] += int((keep & m["free_money"]).sum())
            keep &= ~m["free_money"]
        specs, strike, fill = blk["legs"], blk["strike"], blk["fill"]
        for i in np.flatnonzero(keep):
            row = {k: float(m[k][i]) for k in keys}
            row["name"] = blk["name"]
            row["legs"] = [{"right": sp["right"], "qty": int(sp["qty"]),
                            "strike": float(k), "fill": float(f)}
                           for sp, k, f in zip(specs, strike[i], fill[i])]
            if target is not None:
                row["p_in_range"] = m["p_in_range"]
                row["covers_range"] = bool(m["covers_range"][i])
            rows.append(row)
    rows.sort(key=SORTS[sort], reverse=True)
    # The curve, CVaR, break-evens, cost split and greeks are reported, never
    # filtered on, so they are built only for the rows that will be shown.
    for m in rows[: int(scan.get("top_n", 10))]:
        m.update(payoff.evaluate(m["legs"], dens, lot, cfg["costs"], margin_cfg,
                                 target=target, tails=True))
        m["greeks"] = payoff.net_greeks(m["legs"], forward, tv, T, df_factor, lot)
    diag["sort"] = sort
    diag["target"] = target
    return rows, forward, atm_vol, diag, dens


def fmt_legs(legs):
    return "  ".join(f"{'+' if l['qty'] > 0 else ''}{l['qty']}x{int(l['strike'])}{l['right']}@{l['fill']:.2f}"
                     for l in sorted(legs, key=lambda x: x["strike"]))


def main(argv=None):
    p = argparse.ArgumentParser(description="Rank hedged NIFTY option structures by expected value.")
    p.add_argument("--direction", choices=["bullish", "bearish", "neutral"],
                   help="your view; use this with --action, or use --range instead")
    p.add_argument("--action", choices=["buy", "sell"])
    p.add_argument("--range", dest="rng", metavar="LOW-HIGH",
                   help="target band instead of a direction, e.g. 24800-25400, or "
                        "'auto' to take the band from the fitted chain itself. "
                        "Every template is searched and only structures profitable "
                        "across the whole band are kept.")
    p.add_argument("--target", type=float, metavar="LEVEL",
                   help="with --direction: where you expect the index at expiry. Prints the "
                        "chance of it and ranks by what each structure makes there.")
    p.add_argument("--sort", choices=list(SORTS),
                   help="rank by probability of profit (default), by EV per rupee of margin, "
                        "or by payoff at --target (the default when one is given)")
    p.add_argument("--instrument", "-i", metavar="NAME",
                   help="NIFTY, BANKNIFTY, SENSEX, RELIANCE, ... Indices in "
                        "config.yaml need no download; any of the 218 F&O stocks "
                        "is resolved by name from Dhan's instrument master. "
                        "Defaults to market.instrument.")
    p.add_argument("--expiry", help="YYYY-MM-DD; defaults to the nearest Dhan expiry")
    p.add_argument("--config", help="path to config.yaml; found automatically if omitted")
    p.add_argument("--measure", choices=["real_world", "risk_neutral"])
    p.add_argument("--vrp", type=float)
    p.add_argument("--top", type=int)
    p.add_argument("--synthetic", action="store_true", help="dry run on a generated chain")
    p.add_argument("--plot", metavar="PNG", help="write the payoff chart of the top pick")
    a = p.parse_args(argv)
    if a.rng:
        if a.direction or a.action or a.target:
            p.error("--range replaces --direction/--action/--target; give one or the other")
        target = "auto" if a.rng.strip().lower() == "auto" else parse_range(a.rng)
    else:
        if not (a.direction and a.action):
            p.error("give --direction with --action, or --range LOW-HIGH")
        target = None

    settings.load_env()
    cfg = yaml.safe_load(settings.config_path(a.config).read_text(encoding="utf-8"))
    measure = a.measure or cfg["model"]["measure"]
    vrp = cfg["model"]["vrp"] if a.vrp is None else a.vrp
    # --top asks for more rows than config does, and the reported-only fields are
    # built for top_n rows, so the request has to reach the scan itself.
    top = cfg["scan"]["top_n"] = a.top or cfg["scan"]["top_n"]

    inst = instruments.resolve(a.instrument, cfg)
    # The lot size decides every rupee in the output, so it comes from the
    # instrument, never from a constant that was right for a different one.
    cfg["market"]["lot_size"] = inst["lot_size"]
    cfg["market"]["strike_step"] = inst["strike_step"]
    sort = a.sort or ("target" if a.target else None)
    if sort == "target":
        cfg["scan"]["min_pop"] = cfg["scan"].get("min_pop_at_target", cfg["scan"]["min_pop"])
    if a.synthetic:
        oc, spot = synthetic.build()
        T, expiry, context = synthetic.TRUTH["T"], "synthetic", None
    else:
        pending = outlook.POOL.submit(outlook.context, inst)
        oc, spot, expiry = fetch_chain(cfg, inst, a.expiry)
        T, context = year_fraction(expiry), pending.result()

    rows, forward, atm_vol, diag, dens = run(cfg, a.direction, a.action, oc, spot, T, measure,
                                             vrp, target=target, level=a.target, context=context,
                                             sort=sort,
                                             kind=inst["kind"])

    print(f"\n{inst['name']} ({inst['kind']}, lot {inst['lot_size']}, "
          f"strike step {diag['strike_step']:g})  expiry {expiry}   spot {spot:.2f}   "
          f"forward {forward:.2f}   ATM IV {atm_vol*100:.2f}%   T {T*365:.2f}d")
    target = diag["target"]          # "auto" is resolved to real bounds inside run
    view = f"range {target[0]:,.0f}-{target[1]:,.0f}" if target else f"{a.direction} {a.action}"
    if target and a.rng.strip().lower() == "auto":
        view += f" (auto, {diag['auto_range_prob']:.0%} of the chain's distribution)"
    print(f"view {view}   measure {measure}" + (f"   vrp {vrp:.0%}" if measure == 'real_world' else "")
          + f"   ranked by {diag['sort']}")
    if target:
        p_in = dens.prob((dens.s >= target[0]) & (dens.s <= target[1]))
        print(f"the chain itself puts {p_in:.1%} probability on NIFTY settling inside that band")
    print(f"calibration: parity resid {diag['parity_max_resid']:.3f} pts   "
          f"martingale err {diag['martingale_error_pts']:+.4f} pts   "
          f"smile strikes {diag['iv_strikes']} (+{diag['iv_strikes_dropped_noisy']} dropped noisy)   "
          f"broker-vs-own IV max {diag['iv_vs_broker_max_abs']*100:.2f} vol pts   "
          f"clipped neg mass {diag['negative_mass_clipped']:.2e}   "
          f"mass beyond quoted strikes {diag['mass_outside_quoted_strikes']:.2%}")

    if not (a.synthetic or diag["market_open"]):
        print("\nTHE MARKET IS CLOSED. These are leftover prices; scan again after 9:15 to trade.")
    if diag["impossible"]:
        print(f"{diag['impossible']:,} trades left out: a price in them cannot be right, "
              "they would make money for free.")

    mo = diag["momentum"]
    when = "next session" if mo["next_session"] else "rest of today"
    print(f"\nlargest move, not final level  ({mo['minutes_left']:.0f} min of {when}, "
          f"session sigma {mo['sigma_session']*100:.2f}%, to expiry {mo['sigma_expiry']*100:.2f}%)")
    print(f"{'':>9} {when:^29} {'to expiry':^29}")
    print(f"{'chance':>9} {'up':>9} {'level':>9} {'down':>9} {'up':>9} {'level':>9} {'down':>9}")
    for (lab, u1, ul1, d1, _), (_, u2, ul2, d2, _) in zip(mo["session"], mo["expiry"]):
        print(f"{lab:>9} {u1:>+9,.0f} {ul1:>9,.0f} {-d1:>+9,.0f}"
              f" {u2:>+9,.0f} {ul2:>9,.0f} {-d2:>+9,.0f}")
    print(f"mean high-low for the {when}: {mo['session_range_pts']:,.0f} pts")

    ol = diag["outlook"]
    print(f"\nscanner's own target for expiry: {ol['target']:,.0f}   "
          f"(8 times in 10 between {ol['low']:,.0f} and {ol['high']:,.0f})")
    if a.target:
        print(f"chance of finishing at or beyond {a.target:,.0f}: {ol['finish']:.0%}   "
              f"of touching it before expiry: {ol['touch']:.0%}")
    for w in ol["why"]:
        effect = "n/a" if w["points"] is None else f"{w['points']:+,.0f} pts"
        print(f"  {effect:>10}  {w['label']}: {w['reading']}")
    print("An estimate, not advice. It is wrong often; size the trade for the max loss.")

    if measure == "risk_neutral":
        print("\nNOTE: under the risk-neutral measure every fairly priced structure has EV ~ 0.\n"
              "      This mode is a diagnostic. Do not trade the ranking it produces.")
    if not rows:
        if target:
            print("\nNo structure stays profitable across that whole band. Narrow the range,\n"
                  "lower min_pop / min_credit_to_width in config.yaml, or set\n"
                  "scan.require_range_cover: false to rank by POP without the coverage test.\n")
        else:
            print("\nNothing passed the filters. Loosen min_pop or min_credit_to_width in config.yaml.\n")
        return 1

    hdr = f"{'#':>2} {'structure':<18} {'POP':>6} {'EV':>9} {'EV/marg':>8} {'maxP':>8} {'maxL':>9} {'CVaR5':>9} {'margin':>9} {'delta':>7} {'theta/d':>8}"
    print("\n" + hdr + "\n" + "-" * len(hdr))
    for i, r in enumerate(rows[:top], 1):
        g = r["greeks"]
        print(f"{i:>2} {r['name']:<18} {r['pop']:>6.1%} {r['ev']:>9,.0f} {r['ev_per_margin']:>8.2%} "
              f"{r['max_profit']:>8,.0f} {r['max_loss']:>9,.0f} {r['cvar5']:>9,.0f} {r['margin']:>9,.0f} "
              f"{g['delta']:>7.1f} {g['theta']:>8,.0f}")
        print(f"   {fmt_legs(r['legs'])}")
        print(f"   breakevens {', '.join(f'{b:,.0f}' for b in r['breakevens']) or 'none'}"
              f"   entry costs {r['entry_costs']:,.0f} (STT {r['cost_breakdown']['stt']:,.0f})")
        if a.target:
            print(f"   at {a.target:,.0f}: {r['pnl_at_level']:+,.0f}")
        if target:
            print(f"   inside the band: worst P&L {r['min_pnl_in_range']:,.0f}, "
                  f"band probability {r['p_in_range']:.1%}")

    if a.plot:
        _plot(rows[0], dens, a.plot, cfg)
        print(f"\npayoff chart -> {a.plot}")
    print()
    return 0


def _plot(row, dens, path, cfg):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    fig, (ax, ax2) = plt.subplots(2, 1, figsize=(10, 7), sharex=True,
                                  gridspec_kw={"height_ratios": [2, 1]})
    s, pnl = dens.s, row["pnl_curve"]
    ax.plot(s, pnl, lw=1.8, color="#1b5e20")
    ax.fill_between(s, 0, pnl, where=pnl >= 0, color="#1b5e20", alpha=0.18)
    ax.fill_between(s, 0, pnl, where=pnl < 0, color="#b71c1c", alpha=0.18)
    ax.axhline(0, color="k", lw=0.8)
    ax.axvline(dens.forward, color="#555", ls="--", lw=0.9, label=f"forward {dens.forward:,.0f}")
    for b in row["breakevens"]:
        ax.axvline(b, color="#ef6c00", ls=":", lw=1.0)
    ax.set_title(f"{row['name']}  |  POP {row['pop']:.1%}  EV {row['ev']:,.0f}  "
                 f"max loss {row['max_loss']:,.0f}  ({dens.label})")
    ax.set_ylabel("net P&L, rupees")
    ax.legend(loc="best", fontsize=8)
    ax.grid(alpha=0.25)
    ax2.plot(s, dens.q, lw=1.2, color="#283593")
    ax2.fill_between(s, 0, dens.q, color="#283593", alpha=0.15)
    ax2.set_ylabel("density")
    ax2.set_xlabel("NIFTY at expiry")
    ax2.grid(alpha=0.25)
    lo, hi = dens.quantile(0.001), dens.quantile(0.999)
    ax2.set_xlim(lo, hi)
    fig.tight_layout()
    fig.savefig(path, dpi=130)


if __name__ == "__main__":
    # The engine raises RuntimeError for anything the user can act on (missing
    # credentials, a Dhan error, a rate limit). Turn it into an exit message
    # here rather than in the library: app.py needs to catch it and answer the
    # request, and a SystemExit raised in a Flask worker kills the connection
    # without a reply, because except Exception does not see BaseException.
    try:
        sys.exit(main())
    except RuntimeError as e:
        sys.exit(str(e))
