"""Enumerate candidate positions from the live chain and the config templates."""
import numpy as np

from .payoff import is_defined_risk


_CODE = {}


def _eval(expr, scope):
    # config.yaml is user-owned and sits at the same trust level as the code,
    # so a builtins-free eval is the whole expression parser. The expressions
    # are a fixed handful, so they are compiled once rather than re-parsed on
    # every one of several hundred thousand substitutions.
    code = _CODE.get(expr)
    if code is None:
        code = _CODE[expr] = compile(expr, "<config.yaml>", "eval")
    # The scope holds whole columns of anchor and width values, so one eval
    # settles the expression for every candidate of a template at once.
    return eval(code, {"__builtins__": {}}, scope)


def widths(scan, forward, atm_vol, T, step):
    """The width ladder to search, in index points.

    A fixed ladder in points cannot serve two instruments at once: 100 points
    is two strikes on NIFTY and ten on a 300-rupee stock, and on NIFTY itself
    it is a wide spread at 11% vol and a narrow one at 27%. So widths are
    given in units of the one-sigma move to expiry and snapped onto the
    strike grid, which makes the same config work for every underlying and
    widen or tighten with volatility.

    `scan.widths`, if set, overrides this with absolute points, so a
    config.yaml written before this existed still behaves as it did.
    """
    fixed = scan.get("widths")
    if fixed:
        return sorted({float(w) for w in fixed if float(w) > 0})
    sigma_move = forward * atm_vol * np.sqrt(T)
    out = set()
    for f in scan.get("width_sigmas") or [0.25, 0.5, 1.0, 1.5, 2.0]:
        w = round(sigma_move * float(f) / step) * step
        if w >= step:
            out.add(float(w))
    return sorted(out) or [float(step)]


def tradeable(df, right, liq):
    """Mask of rows where this right is actually tradeable, not just quoted."""
    tag = "ce" if right == "CE" else "pe"
    bid, ask, mid = df[f"{tag}_bid"], df[f"{tag}_ask"], df[f"{tag}_mid"]
    spread = df[f"{tag}_spread"]
    ok = (
        mid.notna() & (bid > 0) & (ask > 0)
        & (df[f"{tag}_oi"].fillna(0) >= liq["min_oi"])
        & (df[f"{tag}_vol"].fillna(0) >= liq["min_volume"])
        & ((spread / mid <= liq["max_spread_pct"]) | (spread <= liq["max_abs_spread"]))
    )
    return ok.to_numpy()


def blocks(cfg, df, forward, atm_vol, T, direction, action, modelled=None,
           strike_window=None):
    """Every hedged, tradeable candidate, one block per template.

    A block is {"name", "legs", "strike", "fill"} where legs are the template's
    rights and quantities and strike/fill are (candidates, legs) arrays. All the
    candidates of one template share their rights and quantities, so the whole
    product of anchors and widths is built, filtered and priced as arrays rather
    than as a Python loop over several hundred thousand tuples.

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
    d = df.sort_values("strike").reset_index(drop=True)
    all_k = d.strike.to_numpy(float)
    ladder = np.asarray(widths(scan, forward, atm_vol, T,
                               float(cfg["market"]["strike_step"])), float)
    band = scan["band_sigma"] * atm_vol * np.sqrt(T)
    lo, hi = forward * np.exp(-band), forward * np.exp(band)
    if strike_window is not None:
        lo, hi = min(lo, strike_window[0]), max(hi, strike_window[1])
    anchors = all_k[(all_k >= lo) & (all_k <= hi)]

    # Price and tradeability per (right, side), looked up by strike position.
    # Buying lifts the ask and selling hits the bid, so the side a leg trades on
    # is fixed by the sign of its quantity.
    px, ok = {}, {}
    for right in ("CE", "PE"):
        tag = "ce" if right == "CE" else "pe"
        mid = d[f"{tag}_mid"].to_numpy(float)
        live = tradeable(d, right, liq) & np.isfinite(mid)
        if modelled is not None:
            live &= np.isin(all_k, np.fromiter(modelled, float, len(modelled)))
        for sign in (1, -1):
            p = mid if cfg["fills"]["model"] == "mid" else \
                d[f"{tag}_{'ask' if sign > 0 else 'bid'}"].to_numpy(float)
            px[right, sign] = p
            ok[right, sign] = live & np.isfinite(p) & (p > 0)

    for name, tpl in cfg["structures"].items():
        if direction is not None and tpl["direction"] != direction:
            continue
        if action is not None and tpl["action"] != action:
            continue
        # Bounded loss is decided by the template's quantities, not by which
        # strikes it lands on, so it is settled once instead of per candidate.
        if not is_defined_risk(tpl["legs"]):
            continue
        a_names, w_names = tpl.get("anchors", []), tpl.get("widths", [])
        axes = [anchors] * len(a_names) + [ladder] * len(w_names)
        if not axes or not all(len(x) for x in axes):
            continue
        grid = np.meshgrid(*axes, indexing="ij")
        scope = {n: g.ravel() for n, g in zip(list(a_names) + list(w_names), grid)}
        keep = np.ones(grid[0].size, bool)
        for c in tpl.get("constraints", []):
            keep &= np.asarray(_eval(c, scope), bool)
        ks, pos = [], []
        sides = [1 if spec["qty"] > 0 else -1 for spec in tpl["legs"]]
        for spec, side in zip(tpl["legs"], sides):
            k = np.asarray(_eval(spec["strike"], scope), float)
            # Clip only to keep the lookup in bounds; the equality test below is
            # what rejects a strike the chain does not quote.
            i = np.clip(np.searchsorted(all_k, k), 0, all_k.size - 1)
            keep &= (all_k[i] == k) & ok[spec["right"], side][i]
            ks.append(k)
            pos.append(i)
        sel = np.flatnonzero(keep)
        if not sel.size:
            continue
        strike = np.stack([k[sel] for k in ks], 1)
        fill = np.stack([px[spec["right"], side][i[sel]]
                         for spec, side, i in zip(tpl["legs"], sides, pos)], 1)
        # Two parameter sets can land on the same strikes, and the same position
        # must not be offered twice. Legs are deduplicated on their strike
        # positions packed into one integer, which sorts far cheaper than the
        # strike rows themselves.
        if all_k.size ** len(pos) < 2 ** 63:
            key = np.zeros(sel.size, np.int64)
            for i in pos:
                key = key * all_k.size + i[sel]
            _, first = np.unique(key, return_index=True)
        else:                                 # too many legs to pack; sort the rows
            _, first = np.unique(strike, axis=0, return_index=True)
        if first.size != sel.size:
            first.sort()                      # keep the enumeration order
            strike, fill = strike[first], fill[first]
        yield {"name": name, "legs": tpl["legs"], "strike": strike, "fill": fill}


def generate(cfg, df, forward, atm_vol, T, direction, action, modelled=None,
             strike_window=None):
    """Yield (name, legs) for every candidate `blocks` found, one leg-list each."""
    for b in blocks(cfg, df, forward, atm_vol, T, direction, action, modelled,
                    strike_window):
        for k_row, f_row in zip(b["strike"], b["fill"]):
            yield b["name"], [{"right": spec["right"], "qty": int(spec["qty"]),
                               "strike": float(k), "fill": float(f)}
                              for spec, k, f in zip(b["legs"], k_row, f_row)]
