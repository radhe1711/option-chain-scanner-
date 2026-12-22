"""Instrument resolution, the width ladder, and scanning at stock scale.

The lot size is the dangerous number here. It does not break a scan when it is
wrong, it silently scales every rupee of expected value, margin, loss and
charges by the ratio of the error, so it is asserted to reach the output.
"""
import copy
import math

import pytest
import yaml

from optionscan import app, cli, instruments, payoff, structures, synthetic

CFG = yaml.safe_load(open("config.yaml"))
T_ = synthetic.TRUTH["T"]

HEAD = ("SEM_EXM_EXCH_ID,SEM_SEGMENT,SEM_SMST_SECURITY_ID,SEM_INSTRUMENT_NAME,"
        "SEM_EXPIRY_CODE,SEM_TRADING_SYMBOL,SEM_LOT_UNITS,SEM_CUSTOM_SYMBOL,"
        "SEM_EXPIRY_DATE,SEM_STRIKE_PRICE,SEM_OPTION_TYPE,SEM_TICK_SIZE,"
        "SEM_EXPIRY_FLAG,SEM_EXCH_INSTRUMENT_TYPE,SEM_SERIES,SM_SYMBOL_NAME")


def master(rows):
    return HEAD + "\n" + "\n".join(rows) + "\n"


def opt(exch, instr, sym, lot, expiry, strike):
    return (f"{exch},D,999,{instr},0,{sym}-Feb2027-{strike}-CE,{lot},x,"
            f"{expiry},{strike},CE,0.05,M,OP,,")


# --- parsing the master ---------------------------------------------------

def test_each_expiry_keeps_its_own_lot_size(monkeypatch):
    """December 2026: SENSEX was 20 a lot until year end and 25 from January. Using the
    last one in the file made every rupee figure 25% too big, and BHEL's half its size."""
    t = instruments.parse(master([
        "BSE,I,51,INDEX,0,SENSEX,1,x,,0,,0.05,,ID,,SENSEX",
        *(opt("BSE", "OPTIDX", "SENSEX", lot, f"{day} 15:30:00", k)
          for day, lot in (("2026-12-24", 20), ("2026-12-31", 20), ("2027-01-07", 25))
          for k in (80000, 80100))]))
    monkeypatch.setattr(instruments, "load", lambda: t)
    for inst in (t["SENSEX"], instruments.resolve("SENSEX", CFG)):   # listed, and from config
        lots = [instruments.lot_size(inst, e) for e in (
            "2026-12-24", "2026-12-31", "2027-01-07", "2027-01-14")]
        assert lots == [20, 20, 25, 25]
    monkeypatch.setattr(instruments, "load", dict)                   # no internet
    assert instruments.lot_size(instruments.resolve("NIFTY", CFG), "2026-12-29") == 65


def test_a_scan_uses_the_lot_of_the_expiry_it_was_asked_for(monkeypatch):
    monkeypatch.setattr(instruments, "load", lambda: {"SENSEX": {"lots": {"2099-12-24": 20,
                                                                          "2100-01-07": 25}}})
    monkeypatch.setattr(app.outlook, "context", lambda inst: {})
    monkeypatch.setattr(app.cli, "year_fraction", lambda e: T_)
    monkeypatch.setattr(app.cli, "fetch_chain", lambda inst, e: (*synthetic.build(), e))
    for expiry, lot in (("2099-12-24", 20), ("2100-01-07", 25)):
        d = app.app.test_client().post("/api/scan", json={
            "instrument": "SENSEX", "expiry": expiry, "direction": "neutral",
            "action": "sell"}).get_json()
        assert d["meta"]["lot_size"] == lot
        short = next(r for r in d["rows"] if r["name"] == "iron_condor")
        K = [g["strike"] for g in short["legs"]]
        credit = -sum(g["qty"] * g["fill"] for g in short["legs"])
        worst = lot * (max(K[1] - K[0], K[3] - K[2]) - credit)
        assert -short["max_loss"] == pytest.approx(worst, rel=0.05)      # and charges


def test_prefers_nse_over_bse_for_the_same_name():
    """The same symbol has DIFFERENT security ids per exchange and BSE rows come
    first in the real file. Keying by name alone returned BSE's id for every
    F&O stock, which is a different instrument."""
    rows = [
        "BSE,E,500325,EQUITY,0,RELIANCE,1,x,,0,,0.05,,ES,EQ,RELIANCE",
        "NSE,E,2885,EQUITY,0,RELIANCE,1,x,,0,,0.05,,ES,EQ,RELIANCE",
        opt("BSE", "OPTSTK", "RELIANCE", 500, "2027-02-23", 1400),
        opt("BSE", "OPTSTK", "RELIANCE", 500, "2027-02-23", 1410),
        opt("NSE", "OPTSTK", "RELIANCE", 500, "2027-02-23", 1400),
        opt("NSE", "OPTSTK", "RELIANCE", 500, "2027-02-23", 1410),
    ]
    t = instruments.parse(master(rows))
    assert t["RELIANCE"]["exchange"] == "NSE"
    assert t["RELIANCE"]["scrip"] == 2885


def test_a_bond_with_the_same_name_is_not_taken_for_the_share():
    t = instruments.parse(master([
        "NSE,E,25510,EQUITY,0,MOTHERSON,1,x,,,,5,NA,DEB,D1,SAMVARDHANA MOTHERSON INT",
        "NSE,E,4204,EQUITY,0,MOTHERSON,1,x,,,,1,NA,ES,EQ,SAMVRDHNA MTHRSN INTL LTD",
        "NSE,E,25511,EQUITY,0,MOTHERSON,1,x,,,,5,NA,DEB,D2,SAMVARDHANA MOTHERSON INT",
        opt("NSE", "OPTSTK", "MOTHERSON", 6150, "2027-02-23", 120),
        opt("NSE", "OPTSTK", "MOTHERSON", 6150, "2027-02-23", 122.5)]))
    assert t["MOTHERSON"]["scrip"] == 4204


def test_bse_only_names_still_resolve():
    rows = ["BSE,I,51,INDEX,0,SENSEX,1,x,,0,,0.05,,ID,,SENSEX",
            opt("BSE", "OPTIDX", "SENSEX", 25, "2027-02-23", 80000),
            opt("BSE", "OPTIDX", "SENSEX", 25, "2027-02-23", 80100)]
    t = instruments.parse(master(rows))
    assert t["SENSEX"]["exchange"] == "BSE" and t["SENSEX"]["scrip"] == 51


def test_lot_size_and_strike_step_come_from_the_master():
    rows = ["NSE,I,13,INDEX,0,NIFTY,1,x,,0,,0.05,,ID,,NIFTY"]
    rows += [opt("NSE", "OPTIDX", "NIFTY", 65, "2027-01-28", k)
             for k in range(25000, 25301, 50)]
    # A far expiry on a coarser grid must not widen the step.
    rows += [opt("NSE", "OPTIDX", "NIFTY", 65, "2027-06-24", k)
             for k in range(25000, 26001, 500)]
    t = instruments.parse(master(rows))
    assert t["NIFTY"] == {"name": "NIFTY", "kind": "index", "exchange": "NSE",
                          "scrip": 13, "lot_size": 65, "strike_step": 50.0,
                          "lots": {"2027-01-28": 65, "2027-06-24": 65}}


def test_rows_without_an_underlying_id_are_dropped():
    t = instruments.parse(master([opt("NSE", "OPTSTK", "GHOST", 100, "2027-02-23", 100),
                                  opt("NSE", "OPTSTK", "GHOST", 100, "2027-02-23", 110)]))
    assert "GHOST" not in t


# --- resolving ------------------------------------------------------------

def test_config_wins_over_the_master():
    inst = instruments.resolve("NIFTY", CFG, table={"NIFTY": {
        "kind": "index", "scrip": 999, "lot_size": 1, "strike_step": 1}})
    assert inst["scrip"] == 13 and inst["lot_size"] == 65


def test_index_and_stock_each_get_the_segment_dhan_expects():
    assert instruments.resolve("NIFTY", CFG)["segment"] == "IDX_I"
    inst = instruments.resolve("ACME", CFG, table={"ACME": {
        "kind": "stock", "scrip": 1, "lot_size": 10, "strike_step": 5}})
    assert inst["segment"] == "NSE_FNO"


def test_unknown_instrument_says_what_to_do():
    known = {"RELIANCE": {"kind": "stock"}}
    with pytest.raises(RuntimeError, match="not an index or stock"):
        instruments.resolve("NOSUCH", CFG, table=known)
    with pytest.raises(RuntimeError, match="internet connection"):
        instruments.resolve("RELIANCE", CFG, table={})


def test_default_instrument_is_nifty():
    assert instruments.resolve(None, CFG)["name"] == "NIFTY"
    assert instruments.resolve("  nifty  ", CFG)["name"] == "NIFTY"   # case, spaces


def test_search_matches_by_prefix_then_by_substring():
    """search() also sees every stock in the master, not only config's indices,
    so it is asserted on membership rather than on position."""
    cfg = {"instruments": {"NIFTY": {}, "BANKNIFTY": {}, "FINNIFTY": {}},
           "market": {}}
    assert "BANKNIFTY" in instruments.search("BANKN", cfg, limit=50)
    # No name starts with "INNIFT", so the substring fallback has to fire.
    assert "FINNIFTY" in instruments.search("INNIFT", cfg, limit=50)
    assert instruments.search("ZZZZNOPE", cfg) == []


# --- the width ladder -----------------------------------------------------

def test_widths_scale_with_volatility_and_snap_to_the_grid():
    scan = {"width_sigmas": [0.1, 0.2, 0.3, 0.5, 0.75, 1.0]}
    calm = structures.widths(scan, 25000, 0.135, T_, 50)
    spiked = structures.widths(scan, 25000, 0.27, T_, 50)
    assert calm == [100.0, 200.0, 300.0, 500.0, 750.0, 950.0]   # the old ladder, extended
    assert all(w % 50 == 0 for w in calm + spiked)
    assert spiked[-1] > calm[-1] * 1.9                           # doubles with vol


def test_widths_work_at_stock_scale():
    scan = {"width_sigmas": [0.1, 0.2, 0.3, 0.5, 0.75, 1.0]}
    w = structures.widths(scan, 1400, 0.25, T_, 10)
    assert w[0] >= 10 and w[-1] <= 200 and all(x % 10 == 0 for x in w)


def test_absolute_widths_override_and_keep_an_old_config_working():
    assert structures.widths({"widths": [100, 200]}, 25000, 0.135, T_, 50) == [100.0, 200.0]


def test_a_ladder_is_never_empty():
    """Sub-one-strike widths would otherwise produce no candidates at all."""
    assert structures.widths({"width_sigmas": [0.001]}, 100, 0.01, T_, 50) == [50.0]


# --- the new shapes -------------------------------------------------------

def test_new_templates_are_defined_risk():
    for name in ("broken_wing_put_butterfly", "broken_wing_call_butterfly"):
        tpl = CFG["structures"][name]
        legs = [{"right": l["right"], "qty": l["qty"], "strike": 0.0} for l in tpl["legs"]]
        assert payoff.is_defined_risk(legs), name


def test_the_search_got_wider_not_different():
    """Every candidate must still be hedged, whatever was added."""
    oc, spot = synthetic.build()
    cfg = copy.deepcopy(CFG)
    df, fwd, dfac, tv, diag = cli.calibrate(cfg, oc, spot, T_)
    cfg["market"]["strike_step"] = 50
    names, n = set(), 0
    for d in ("bullish", "bearish", "neutral"):
        for a in ("buy", "sell"):
            for name, legs in structures.generate(cfg, df, fwd, diag["atm_vol"], T_,
                                                  d, a, diag["modelled"]):
                assert payoff.is_defined_risk(legs), name
                names.add(name); n += 1
    assert n > 52_389, f"search did not widen: {n}"
    assert {"broken_wing_put_butterfly", "broken_wing_call_butterfly"} <= names


# --- scanning a stock -----------------------------------------------------

def stock_chain(forward, sigma, step):
    return synthetic.build(dict(synthetic.TRUTH, forward=forward, sigma_atm=sigma,
                                step=step, skew=-0.30, curv=1.2))


@pytest.mark.parametrize("forward,sigma,step,lot", [
    (1400.0, 0.25, 10.0, 500),       # a large-cap
    (320.0, 0.32, 5.0, 3000),        # a small one, where a 3% ATM window is 2 strikes
])
def test_a_stock_chain_scans_end_to_end(forward, sigma, step, lot):
    cfg = copy.deepcopy(CFG)
    cfg["market"]["lot_size"], cfg["market"]["strike_step"] = lot, step
    cfg["liquidity"] = {"min_oi": 100, "min_volume": 10,
                        "max_spread_pct": 0.25, "max_abs_spread": 5.0}
    oc, spot = stock_chain(forward, sigma, step)
    rows, fwd, atm, diag, dens = cli.run(cfg, "neutral", "sell", oc, spot, T_,
                                         "real_world", 0.12, sort="ev")
    assert rows, "no structure survived on a stock chain"
    assert diag["strike_step"] == step
    assert abs(fwd / forward - 1) < 0.01
    for r in rows:
        assert payoff.is_defined_risk(r["legs"])
        assert all(l["strike"] % step == 0 for l in r["legs"])


def test_lot_size_scales_every_rupee_figure():
    """The reason the lot comes from the master and not from a constant."""
    oc, spot = synthetic.build()
    out = {}
    for lot in (65, 130):
        cfg = copy.deepcopy(CFG)
        cfg["market"]["lot_size"], cfg["market"]["strike_step"] = lot, 50
        rows, *_ = cli.run(cfg, "neutral", "sell", oc, spot, T_, "real_world", 0.12,
                           sort="ev")
        out[lot] = rows[0]
    a, b = out[65], out[130]
    assert a["name"] == b["name"] and a["legs"] == b["legs"]      # same trade
    assert b["margin"] == pytest.approx(2 * a["margin"])
    # Not exactly 2x: brokerage is per order, so a bigger lot carries
    # proportionally less of it and the loss is slightly better than double.
    assert 2 * a["max_loss"] < b["max_loss"] == pytest.approx(2 * a["max_loss"], rel=0.01)
    assert b["ev"] == pytest.approx(2 * a["ev"], rel=0.05)
    # A probability does not scale; the same per-order brokerage moves the break-even a hair.
    assert b["pop"] == pytest.approx(a["pop"], abs=2e-3)


# --- scale-free calibration ----------------------------------------------

def test_atm_window_widens_until_the_parity_fit_has_strikes():
    """A fixed 3% of spot is 15 strikes on NIFTY and 2 on a 320-rupee stock."""
    oc, spot = stock_chain(320.0, 0.32, 5.0)
    cfg = copy.deepcopy(CFG)
    df, fwd, dfac, tv, diag = cli.calibrate(cfg, oc, spot, T_)
    assert diag["atm_window_used"] > cfg["model"]["atm_window"]
    assert diag["strikes_used"] >= 4


def test_iv_precision_cut_is_relative_to_the_instrument():
    oc, spot = stock_chain(320.0, 0.32, 5.0)
    cfg = copy.deepcopy(CFG)
    df, fwd, dfac, tv, diag = cli.calibrate(cfg, oc, spot, T_)
    assert diag["iv_uncertainty_cut"] > cfg["model"]["max_iv_uncertainty"]
    assert diag["iv_strikes"] >= cfg["model"]["min_smile_strikes"]


# --- the web layer --------------------------------------------------------

def test_api_lists_instruments_and_scans_one():
    from optionscan import app as webapp
    c = webapp.app.test_client()
    d = c.get("/api/instruments").get_json()
    assert d["default"] == "NIFTY"
    assert set(d["indices"]) >= {"NIFTY", "BANKNIFTY", "SENSEX"}

    r = c.post("/api/scan", json={"direction": "neutral", "action": "sell",
                                  "synthetic": True, "top_n": 2, "instrument": "BANKNIFTY"})
    assert r.status_code == 200, r.data[:300]
    m = r.get_json()["meta"]
    assert m["instrument"] == "BANKNIFTY" and m["lot_size"] == 30


def test_api_refuses_an_unknown_instrument_with_a_usable_message(monkeypatch):
    monkeypatch.setattr(instruments, "load", lambda: {"ACME": {}})
    from optionscan import app as webapp
    r = webapp.app.test_client().post("/api/scan", json={
        "direction": "neutral", "action": "sell", "synthetic": True,
        "instrument": "NOT_A_SYMBOL"})
    assert r.status_code == 400
    assert "not an index or stock" in r.get_json()["error"]
