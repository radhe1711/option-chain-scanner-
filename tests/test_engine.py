"""Proof that the engine does what it claims. Every number the scanner prints
depends on one of these invariants holding."""
import numpy as np
import pandas as pd
import pytest
import yaml

from optionscan import bs, chain, cli, costs, density, payoff, structures, synthetic

T_ = synthetic.TRUTH
CFG = yaml.safe_load(open("config.yaml"))


@pytest.fixture(scope="module")
def calibrated():
    oc, spot = synthetic.build()
    df, fwd, dfac, tv, diag = cli.calibrate(CFG, oc, spot, T_["T"])
    return df, fwd, dfac, tv, diag


# --- pricing -------------------------------------------------------------

def test_put_call_parity():
    F, K, s, T, d = 25000.0, 24500.0, 0.14, 0.08, 0.995
    c = float(bs.price(F, K, s, T, d, "CE"))
    p = float(bs.price(F, K, s, T, d, "PE"))
    assert abs(c - p - d * (F - K)) < 1e-9


def test_iv_inversion_roundtrip():
    F, T, d = 25000.0, 0.08, 0.995
    for K in (23000.0, 25000.0, 27000.0):
        for sig in (0.08, 0.14, 0.30):
            for right in ("CE", "PE"):
                px = float(bs.price(F, K, sig, T, d, right))
                assert abs(bs.implied_vol(px, F, K, T, d, right) - sig) < 1e-6


def test_iv_rejects_arbitrage_violating_quote():
    # A call quoted below intrinsic has no implied vol, and must not be invented.
    assert np.isnan(bs.implied_vol(1.0, 25000.0, 20000.0, 0.08, 0.995, "CE"))


# --- calibration ---------------------------------------------------------

def test_forward_and_discount_recovered(calibrated):
    _, fwd, dfac, _, diag = calibrated
    assert abs(fwd - T_["forward"]) < 1.0            # within 1 index point
    assert abs(dfac - T_["df"]) < 5e-4
    assert diag["parity_resid"] < 0.5


def test_smile_recovered_across_quoted_strikes(calibrated):
    _, fwd, _, tv, diag = calibrated
    lo, hi = diag["k_range"]
    k = np.linspace(lo, hi, 60)
    miss = np.abs(np.sqrt(tv(k) / T_["T"]) - synthetic.true_vol(k))
    sd = diag["atm_vol"] * np.sqrt(T_["T"])
    assert np.max(miss[np.abs(k) < 1.5 * sd]) < 0.001   # < 0.1 vol pts where the odds are
    assert np.max(miss) < 0.0055     # the last quote's own spread is worth 0.52 vol pts


def quotes(z, vol, T, spread):
    """Quotes at z standard deviations from a forward of 25,000, with no noise."""
    k = z * 0.11 * np.sqrt(T)
    return pd.DataFrame({"strike": 25000 * np.exp(k), "iv": vol,
                         "iv_uncertainty": np.full(len(z), spread)})


def test_far_away_strikes_do_not_bend_the_curve_at_the_money():
    """Live NIFTY on 22 Dec 2026: strikes 21 standard deviations out were quoted, and
    left in they made the curve miss the at-the-money options by 6 points."""
    z = np.linspace(-21, 14, 141)
    vol = 0.11 + 0.012 * (np.sqrt(1 + z ** 2) - 1) + 0.02 * np.maximum(np.abs(z) - 5, 0)
    tv, diag = chain.fit_smile(quotes(z, vol, 0.02, 0.0004), 25000.0, 0.02, 6)
    assert abs(diag["atm_vol"] - 0.11) < 0.0025
    assert diag["k_range"][0] > -5 * 0.11 * np.sqrt(0.02)


def test_a_steep_smile_never_gives_zero_volatility():
    """Live APLAPOLLO on 22 Dec 2026: 19% at the money, 102% far out, and the curve
    dipped to zero in between, so no trade was ever found."""
    z = np.concatenate([np.linspace(-6, 2, 14), np.linspace(2.5, 14, 24)])
    vol = 0.18 + 0.065 * np.abs(z)
    tv, diag = chain.fit_smile(quotes(z, vol, 0.02, 0.004), 25000.0, 0.02, 6)
    assert 0.15 < diag["atm_vol"] < 0.27


def test_own_iv_agrees_with_broker_iv(calibrated):
    # Guards against a units mix-up (percent vs decimal) in the Dhan feed.
    assert calibrated[4]["iv_vs_broker_max_abs"] < 0.01


# --- density -------------------------------------------------------------

def test_density_is_a_probability_distribution(calibrated):
    _, fwd, dfac, tv, _ = calibrated
    d = density.build(tv, fwd, dfac, T_["T"], CFG["model"]["grid_sigma"], CFG["model"]["grid_points"])
    assert abs(np.sum(d.q) * d.ds - 1.0) < 1e-9
    assert d.diagnostics["negative_mass_clipped"] < 1e-3


def test_density_mean_equals_forward(calibrated):
    """The forward is the risk-neutral mean of the index at expiry, and it is
    enforced exactly. Deep in-the-money legs have delta 1, so their value is
    just (mean - strike): any mean error passes straight into their price."""
    _, fwd, dfac, tv, _ = calibrated
    d = density.build(tv, fwd, dfac, T_["T"], CFG["model"]["grid_sigma"], CFG["model"]["grid_points"])
    assert abs(d.diagnostics["martingale_error_pts"]) < 1e-6
    assert abs(d.diagnostics["mean_drift_corrected_pts"]) < 5.0   # a fit needing more is broken


def test_grid_covers_the_whole_distribution(calibrated):
    """Regression test. The grid used to be sized off the ATM vol, but index
    skew puts the put wing near 28% against an ATM 13%, so +/- 8 ATM sigma was
    under 4 wing sigma and the left tail was being clipped and renormalised
    away. That under-priced every low strike by double digit points."""
    _, fwd, dfac, tv, _ = calibrated
    d = density.build(tv, fwd, dfac, T_["T"], CFG["model"]["grid_sigma"], CFG["model"]["grid_points"])
    assert d.diagnostics["edge_mass_frac"] < 1e-10


def test_density_reprices_the_smile(calibrated):
    """The density is extracted from the fitted call curve, so integrating a
    payoff against it must give back the price it came from. This is the
    invariant that localises a fault to the density rather than the payoff."""
    _, fwd, dfac, tv, diag = calibrated
    d = density.build(tv, fwd, dfac, T_["T"], CFG["model"]["grid_sigma"], CFG["model"]["grid_points"])
    worst = 0.0
    for K in sorted(diag["modelled"]):
        sigma = float(np.sqrt(tv(np.log(K / fwd)) / T_["T"]))
        for right in ("CE", "PE"):
            px = float(bs.price(fwd, K, sigma, T_["T"], dfac, right))
            if px < 0.5:
                continue
            got = dfac * d.expect(payoff.intrinsic(right, K, d.s))
            worst = max(worst, abs(got - px))
    assert worst < 0.5, f"density misprices the smile by {worst:.3f} index points"


def test_density_matches_monte_carlo_on_flat_smile():
    F, T, dfac, sig = 25000.0, 0.08, 0.995, 0.14
    tv = lambda k: np.full_like(np.asarray(k, float), sig * sig * T)
    d = density.build(tv, F, dfac, T, 8.0, 6001)
    rng = np.random.default_rng(7)
    z = rng.standard_normal(4_000_000)
    st = F * np.exp(-0.5 * sig * sig * T + sig * np.sqrt(T) * z)
    for K in (23500.0, 25000.0, 26500.0):
        assert abs(d.prob(d.s > K) - float((st > K).mean())) < 2e-3


def test_real_world_narrows_the_distribution(calibrated):
    _, fwd, dfac, tv, _ = calibrated
    rn = density.build(tv, fwd, dfac, T_["T"], 8.0, 4001)
    rw = density.build(density.to_real_world(tv, 0.12), fwd, dfac, T_["T"], 8.0, 4001)
    assert rw.quantile(0.95) - rw.quantile(0.05) < rn.quantile(0.95) - rn.quantile(0.05)


# --- hedging constraint --------------------------------------------------

def test_naked_short_legs_are_rejected():
    assert not payoff.is_defined_risk([{"right": "PE", "qty": -1, "strike": 24000.0}])
    assert not payoff.is_defined_risk([{"right": "CE", "qty": -1, "strike": 26000.0}])
    # Short strangle: unhedged on both sides, which is the trade a POP rank loves.
    assert not payoff.is_defined_risk([{"right": "PE", "qty": -1, "strike": 24000.0},
                                      {"right": "CE", "qty": -1, "strike": 26000.0}])


def test_spreads_and_condors_are_accepted():
    assert payoff.is_defined_risk([{"right": "PE", "qty": -1, "strike": 24500.0},
                                   {"right": "PE", "qty": 1, "strike": 24000.0}])
    assert payoff.is_defined_risk([{"right": "CE", "qty": -1, "strike": 25000.0},
                                   {"right": "CE", "qty": 2, "strike": 25500.0}])


def test_every_generated_candidate_is_hedged():
    oc, spot = synthetic.build()
    df, fwd, dfac, tv, diag = cli.calibrate(CFG, oc, spot, T_["T"])
    n = 0
    for direction in ("bullish", "bearish", "neutral"):
        for action in ("buy", "sell"):
            for _, legs in structures.generate(CFG, df, fwd, diag["atm_vol"], T_["T"], direction, action, diag["modelled"]):
                assert payoff.is_defined_risk(legs)
                n += 1
    assert n > 500, f"generator produced only {n} candidates"


# --- payoff and costs ----------------------------------------------------

def test_vertical_spread_payoff_matches_closed_form():
    lot, zero = 75, {k: 0.0 for k in CFG["costs"]}
    legs = [{"right": "PE", "qty": -1, "strike": 25000.0, "fill": 180.0},
            {"right": "PE", "qty": 1, "strike": 24900.0, "fill": 130.0}]
    s = np.linspace(24000.0, 26000.0, 2001)
    pnl, _, _ = payoff.curve(legs, s, lot, zero, 1.0)   # DF=1 isolates the payoff shape
    credit = (180.0 - 130.0) * lot
    assert abs(pnl.max() - credit) < 1e-6
    assert abs(pnl.min() - (credit - 100.0 * lot)) < 1e-6
    assert abs(payoff.breakevens(s, pnl)[0] - (25000.0 - 50.0)) < 1.0


def test_entry_stt_matches_hand_calculation():
    c = dict(CFG["costs"])
    legs = [{"right": "PE", "qty": -1, "strike": 25000.0, "fill": 200.0}]
    _, b = costs.entry_costs(legs, 75, c)
    assert abs(b["stt"] - 0.0015 * 200.0 * 75) < 1e-9          # 0.15% of sell premium
    assert abs(b["stamp"]) < 1e-12                              # none on a sale


def test_exercise_stt_only_hits_long_itm_legs():
    c = dict(CFG["costs"])
    s = np.array([20000.0, 25000.0])
    long_put = [{"right": "PE", "qty": 1, "strike": 24900.0, "fill": 130.0}]
    short_put = [{"right": "PE", "qty": -1, "strike": 24900.0, "fill": 130.0}]
    e_long = costs.exercise_stt(long_put, s, 75, c)
    assert abs(e_long[0] - 0.0015 * 4900.0 * 75) < 1e-9
    assert e_long[1] == 0.0
    assert np.all(costs.exercise_stt(short_put, s, 75, c) == 0.0)


# --- the one that matters ------------------------------------------------

def test_entry_cashflow_is_carried_to_expiry():
    """Regression test. Premium changes hands today, the payoff lands at expiry,
    and adding them on different dates left a bias of (1/DF - 1) times premium.
    That bias scales with premium size, so it does not cancel in a ranking."""
    lot, zero = 75, {k: 0.0 for k in CFG["costs"]}
    legs = [{"right": "PE", "qty": -1, "strike": 25000.0, "fill": 200.0}]
    s = np.array([25000.0])
    near, _, _ = payoff.curve(legs, s, lot, zero, 1.0)
    far, _, _ = payoff.curve(legs, s, lot, zero, 0.99)
    assert far[0] > near[0]
    assert abs(far[0] - 200.0 * lot / 0.99) < 1e-9


def test_zero_ev_exact_lognormal():
    """The engine in isolation, with no fitting involved. Flat smile, so the
    density is exactly lognormal and every price is exact; any expected value
    away from zero is pure machinery error."""
    F, T, dfac, sig = 25000.0, 30 / 365, 0.9947, 0.135
    tv = lambda k: np.full_like(np.asarray(k, float), sig * sig * T)
    d = density.build(tv, F, dfac, T, 8.0, 4001)
    px = lambda K, r: float(bs.price(F, K, sig, T, dfac, r))
    worst = 0.0
    for width in (100.0, 300.0, 500.0):
        for a in (24200.0, 24700.0, 25000.0, 25300.0, 25800.0):
            for legs in (
                [{"right": "PE", "qty": -1, "strike": a, "fill": px(a, "PE")},
                 {"right": "PE", "qty": 1, "strike": a - width, "fill": px(a - width, "PE")}],
                [{"right": "CE", "qty": 1, "strike": a, "fill": px(a, "CE")},
                 {"right": "PE", "qty": 1, "strike": a, "fill": px(a, "PE")}],
            ):
                m = payoff.evaluate(legs, d, 75, {k: 0.0 for k in CFG["costs"]}, {"multiplier": 1.0})
                if m["margin"] < CFG["scan"]["min_margin"]:
                    continue
                worst = max(worst, abs(m["ev"]) / m["margin"])
    assert worst < 1e-4, f"engine error {worst:.5%} of margin on exactly priced options"


def test_zero_ev_under_risk_neutral(calibrated):
    """With mid fills, no charges and the risk-neutral density, EVERY structure
    must come out at an expected value of ~0.

    This is the central claim of the design. It proves the payoff engine and the
    extracted density are mutually consistent, and it proves that ranking by
    probability of profit is empty: under fair pricing a 90% POP trade and a 30%
    POP trade have identical expected value. The only thing that moves expected
    value off zero is the variance risk premium applied by to_real_world.
    """
    df, fwd, dfac, tv, diag = calibrated
    cfg = yaml.safe_load(open("config.yaml"))
    cfg["fills"]["model"] = "mid"
    cfg["costs"] = {k: 0.0 for k in cfg["costs"]}
    cfg["scan"]["min_pop"] = 0.0
    cfg["scan"]["min_credit_to_width"] = -1e9
    d = density.build(tv, fwd, dfac, T_["T"], cfg["model"]["grid_sigma"], cfg["model"]["grid_points"])

    worst, checked = 0.0, 0
    for direction in ("bullish", "bearish", "neutral"):
        for action in ("buy", "sell"):
            for _, legs in structures.generate(cfg, df, fwd, diag["atm_vol"], T_["T"], direction, action, diag["modelled"]):
                m = payoff.evaluate(legs, d, cfg["market"]["lot_size"], cfg["costs"], cfg["margin"])
                if m["margin"] < cfg["scan"]["min_margin"]:
                    continue
                worst = max(worst, abs(m["ev"]) / m["margin"])
                checked += 1
    assert checked > 500
    # Measured worst case is 0.37% of margin against a real-world edge of about
    # 2.2%, so noise is about a sixth of signal. The threshold is set just
    # above the measurement so that any regression in the calibration trips it.
    assert worst < 0.01, f"risk-neutral EV reached {worst:.3%} of margin on {checked} structures"


def test_edge_comes_from_vrp_not_from_the_engine(calibrated):
    """Same chain, same structures. Only the measure changes."""
    df, fwd, dfac, tv, diag = calibrated
    cfg = yaml.safe_load(open("config.yaml"))
    oc, spot = synthetic.build()
    rn, *_ = cli.run(cfg, "neutral", "sell", oc, spot, T_["T"], "risk_neutral", 0.0)
    rw, *_ = cli.run(cfg, "neutral", "sell", oc, spot, T_["T"], "real_world", 0.12)
    assert max(r["ev_per_margin"] for r in rn) < 0.01
    assert max(r["ev_per_margin"] for r in rw) > 0.015


# --- web app -------------------------------------------------------------

def test_webapp_scan_returns_ranked_rows():
    """The UI calls the same cli.run as the command line, so it cannot drift
    away from the tested engine. This checks the HTTP layer around it."""
    from optionscan import app as webapp
    client = webapp.app.test_client()
    assert b"Structure Scanner" in client.get("/").data
    r = client.post("/api/scan", json={"direction": "neutral", "action": "sell",
                                       "synthetic": True, "top_n": 5})
    assert r.status_code == 200, r.data[:400]
    d = r.get_json()
    assert 0 < len(d["rows"]) <= 5
    assert len(d["grid"]) == len(d["density"]) == len(d["rows"][0]["pnl"])
    # Ranked by whichever key the scan actually used, not by a hardcoded default:
    # scan.sort in config.yaml chooses between pop and ev, and the API reports
    # the choice back in meta.sort.
    key = "pop" if d["meta"]["sort"] == "pop" else "ev_per_margin"
    assert d["rows"][0][key] >= d["rows"][-1][key]
    for row in d["rows"]:
        net_ce = sum(l["qty"] for l in row["legs"] if l["right"] == "CE")
        net_pe = sum(l["qty"] for l in row["legs"] if l["right"] == "PE")
        assert net_ce >= 0 and net_pe >= 0, "web layer surfaced an unhedged structure"


def test_webapp_reports_errors_instead_of_crashing():
    from optionscan import app as webapp
    r = webapp.app.test_client().post("/api/scan", json={"direction": "sideways",
                                                         "action": "sell", "synthetic": True})
    assert r.status_code == 400 and "error" in r.get_json()


@pytest.mark.parametrize("field,value,msg", [
    ("vrp", "abc", "number"),
    ("vrp", 1.5, "between"),
    ("min_pop", "high", "number"),
])
def test_webapp_refuses_non_numeric_scan_fields(field, value, msg):
    """Every numeric field in the request body is cast at the boundary, so bad
    input comes back as a message rather than as a 500 from inside the scan."""
    from optionscan import app as webapp
    body = {"direction": "neutral", "action": "sell", "synthetic": True, field: value}
    r = webapp.app.test_client().post("/api/scan", json=body)
    assert r.status_code == 400, r.data[:200]
    assert msg in r.get_json()["error"]


def test_webapp_null_vrp_falls_back_to_the_config_value():
    """Regression test. The validated vrp was a different expression from the
    one the scan ran, so "vrp": null passed the check as 0.0 and then reached
    float(None) inside the scan, which the user saw as a TypeError."""
    from optionscan import app as webapp
    r = webapp.app.test_client().post("/api/scan", json={
        "direction": "neutral", "action": "sell", "synthetic": True,
        "top_n": 2, "vrp": None})
    assert r.status_code == 200, r.data[:200]
    assert r.get_json()["meta"]["vrp"] == CFG["model"]["vrp"]


# --- the fast path agrees with the slow one ------------------------------

def test_screen_matches_evaluate_on_every_template(calibrated):
    """The scan filters on `payoff.screen`, which never builds a payoff curve.

    It has to give the same answers as `payoff.evaluate`, which does, or the
    ranking would be filtering on different numbers from the ones it prints.
    Every template is sampled, under a target band so the range fields are
    covered too.
    """
    df, fwd, dfac, tv, diag = calibrated
    dens = density.build(density.to_real_world(tv, CFG["model"]["vrp"]), fwd, dfac,
                         T_["T"], CFG["model"]["grid_sigma"], CFG["model"]["grid_points"])
    lot = CFG["market"]["lot_size"]
    target = (dens.quantile(0.10), dens.quantile(0.90))
    rng = np.random.default_rng(0)
    seen = set()
    for blk in structures.blocks(CFG, df, fwd, diag["atm_vol"], T_["T"], None, None,
                                 diag["modelled"], strike_window=target):
        m = payoff.screen(blk, dens, lot, CFG["costs"], CFG["margin"], target=target)
        n = blk["strike"].shape[0]
        seen.add(blk["name"])
        for i in rng.choice(n, size=min(15, n), replace=False):
            legs = [{"right": sp["right"], "qty": int(sp["qty"]),
                     "strike": float(k), "fill": float(f)}
                    for sp, k, f in zip(blk["legs"], blk["strike"][i], blk["fill"][i])]
            e = payoff.evaluate(legs, dens, lot, CFG["costs"], CFG["margin"],
                                target=target, tails=False)
            for key in ("pop", "ev", "max_profit", "max_loss", "margin", "net_cashflow",
                        "credit_to_width", "entry_costs", "min_pnl_in_range"):
                a, b = float(e[key]), float(m[key][i])
                if np.isnan(a) and np.isnan(b):
                    continue
                assert a == pytest.approx(b, rel=1e-9, abs=1e-9), f"{blk['name']} {key}"
            assert e["covers_range"] == bool(m["covers_range"][i])
            assert e["p_in_range"] == pytest.approx(m["p_in_range"], rel=1e-12)
    assert seen == set(CFG["structures"]), "a template was never enumerated"


def test_screen_only_offers_strikes_the_chain_quotes(calibrated):
    """Strike lookup is an array search now, not a dict hit, so an off-grid
    strike must still be rejected rather than snapped to its neighbour."""
    df, fwd, dfac, tv, diag = calibrated
    quoted = set(df.strike.astype(float))
    for blk in structures.blocks(CFG, df, fwd, diag["atm_vol"], T_["T"], None, None,
                                 diag["modelled"]):
        assert set(blk["strike"].ravel().tolist()) <= quoted, blk["name"]
        assert np.isfinite(blk["fill"]).all() and (blk["fill"] > 0).all(), blk["name"]


def test_pop_tie_is_broken_by_edge_not_by_rounding():
    """Two structures with the same probability of profit must be ordered by
    expected value per rupee of margin. POP comes out of a numerical integral,
    so structures that are genuinely tied can differ in the last bit of a float
    -- or by a cell of density out in the 1e-10 tail. Either is enough to put
    the weaker structure first unless the key absorbs it."""
    key = cli.SORTS["pop"]
    better = {"pop": 0.93, "ev_per_margin": 0.0027}
    worse = {"pop": 0.93 + 4e-16, "ev_per_margin": 0.0011}
    assert key(better) > key(worse)
    # A real difference in probability still wins, as it should.
    assert key({"pop": 0.94, "ev_per_margin": 0.0}) > key(better)


def test_a_second_scanner_does_not_hide_behind_an_older_one(monkeypatch, capsys):
    """Reported: a new version was opened while the first one was still running,
    and the browser kept showing the first one."""
    import socket
    from optionscan import app as webapp
    monkeypatch.setattr(webapp.settings, "load_env", lambda: None)
    ran = {}
    monkeypatch.setattr(webapp.app, "run", lambda **k: ran.update(k))
    with socket.socket() as old:
        old.bind(("127.0.0.1", 0))
        old.listen()
        port = old.getsockname()[1]
        webapp.main(["--port", str(port)])
    assert ran["port"] > port
    out = capsys.readouterr().out
    assert f"http://127.0.0.1:{ran['port']}" in out and "older scanner window" in out


def test_the_page_says_which_version_it_is():
    from optionscan import __version__
    from optionscan import app as webapp
    page = webapp.app.test_client().get("/").data.decode("utf-8")
    assert "__VERSION__" not in page and f">{__version__}</span>" in page


@pytest.mark.parametrize("renderer,uses_browser", [("edgechromium", False), ("mshtml", True)])
def test_the_app_window_shows_a_live_page(monkeypatch, renderer, uses_browser):
    """In its own window, or in the browser on a PC that cannot draw it there."""
    import sys
    import types
    import requests
    from optionscan import app as webapp
    seen = {}

    def start(func, debug):
        seen["page"] = requests.get(seen["url"], timeout=5).text
        func()

    monkeypatch.setitem(sys.modules, "webview", types.SimpleNamespace(
        settings={}, renderer=renderer, start=start,
        create_window=lambda title, url, **k: seen.update(url=url) or types.SimpleNamespace(
            load_html=lambda h: seen.update(note=h))))
    monkeypatch.setattr(webapp.webbrowser, "open", lambda u: seen.update(browser=u))
    monkeypatch.setattr(webapp.settings, "load_env", lambda: None)
    webapp.main(["--window"])
    assert "Where do you expect" in seen["page"]
    assert (seen.get("browser") == seen["url"]) is uses_browser
    with pytest.raises(requests.ConnectionError):          # closing it stops the server's loop
        requests.get(seen["url"], timeout=1)


# --- prices that cannot be right ------------------------------------------
# Reported: with the market closed, a put butterfly was offered at 100% POP on
# Rs 2,469 of margin. Dhan wanted Rs 2,29,400 for it.

def test_margin_matches_the_brokers_figure_for_the_reported_trade():
    got = payoff.margin_required(np.array([[26700.0, 26850.0, 26950.0]]),
                                 np.array([[1100.08, 1287.22, 1353.05]]),
                                 np.array([1.0, -2.0, 1.0]), ["PE"] * 3, 65, 25562.55, 0.02)
    assert got[0] == pytest.approx(229400.34, rel=0.01)
    # An option that is only bought blocks its premium and nothing else.
    got = payoff.margin_required(np.array([[25000.0]]), np.array([[100.0]]), np.array([1.0]),
                                 ["CE"], 65, 25000.0, 0.02)
    assert got[0] == 6500.0


def test_backspread_margin_follows_the_span_scenarios():
    """Dhan's own SPAN for two NIFTY 12 Jan backspreads on 22 Dec 2026: Rs 6,171 and Rs 4,730.
    The worst payoff at expiry, used before, says Rs 26,000 for both."""
    oc, spot = synthetic.build()
    df, fwd, dfac, tv, _ = cli.calibrate(CFG, oc, spot, T_["T"])
    strikes = np.sort(df.strike.to_numpy(float))
    atm = float(np.sqrt(tv(0.0) / T_["T"]))
    span = payoff.span_values(strikes, fwd, spot, tv, T_["T"], dfac, atm, CFG["margin"])

    def margin(legs, **kw):
        K, qty, rights = zip(*legs)
        return payoff.margin_required(np.array([K], float), np.zeros((1, len(K))), np.array(qty, float),
                                      rights, 65, fwd, 0.0, **kw)[0]
    a = strikes[np.argmin(abs(strikes - fwd))]
    spread = [(a, -1, "PE"), (a - 200, 1, "PE")]
    back = [(a, -1, "CE"), (a + 400, 2, "CE")]
    assert margin(spread, span=span) == pytest.approx(margin(spread), rel=0.05)      # the full width
    assert margin(back) == 26000.0
    assert 0 < margin(back, span=span) < 0.6 * 26000.0
    # A bare short option blocks about the 9.3% scan range, not an unlimited loss.
    assert margin([(a, -1, "CE")], span=span) == pytest.approx(0.093 * spot * 65, rel=0.35)


def test_a_stale_quote_cannot_produce_a_trade_that_never_loses():
    t = dict(T_, forward=25600.0, T=7.3 / 365)
    cfg = yaml.safe_load(open("config.yaml"))
    cfg["fills"]["model"] = "mid"

    def scan(oc, spot):
        rows, _, _, diag, _ = cli.run(cfg, None, None, oc, spot, t["T"], "real_world", 0.12,
                                      target=(25000, 29000))
        return rows, diag["impossible"]

    oc, spot = synthetic.build(t, n_sigma=9)
    clean, none = scan(oc, spot)
    assert clean and none == 0, "a healthy chain lost trades to the filter"
    for side in ("top_bid_price", "top_ask_price"):          # one leftover price, 31 points high
        oc["26850.000000"]["pe"][side] += 31.36
    rows, dropped = scan(oc, spot)
    assert dropped > 0
    assert all(r["max_loss"] < 0 for r in rows)
    assert all(26850.0 not in [l["strike"] for l in r["legs"] if l["qty"] < 0] for r in rows)


@pytest.mark.parametrize("when,is_open", [
    ("2026-12-22 08:14", False), ("2026-12-22 09:15", True), ("2026-12-22 15:30", True),
    ("2026-12-22 15:31", False), ("2026-12-26 11:00", False),
    ("2026-12-24 11:00", True), ("2026-12-25 11:00", False), ("2027-10-29 11:00", False),
])
def test_market_hours(when, is_open):
    import datetime as dt
    from optionscan import momentum
    assert momentum.market_open(dt.datetime.fromisoformat(when)) is is_open


def test_every_listed_holiday_is_a_weekday():
    import datetime as dt
    from optionscan import momentum
    assert all(dt.date.fromisoformat(d).weekday() < 5 for d in momentum.HOLIDAYS)


# --- found by scanning every asset on NSE's closing prices, 21 Dec 2026 ----

def noisy_chain(t, seed, stale=0.03):
    """A chain whose quotes sit half a spread off, with a few left over from earlier."""
    rng = np.random.default_rng(seed)
    oc, spot = synthetic.build(t)
    for row in oc.values():
        for leg in row.values():
            m = leg["last_price"]
            if m <= 0:
                continue
            half = max(0.05, 0.004 * m)
            m += rng.normal(0, half) + (m * rng.normal(0, 0.05) if rng.random() < stale else 0)
            leg["top_bid_price"] = max(round(m - half, 2), 0.0)
            leg["top_ask_price"] = round(m + half, 2)
    return oc, spot


def test_noise_in_the_quotes_does_not_become_spikes_in_the_odds():
    """The curve went through every quote, so ordinary noise misplaced up to 46% of
    the distribution. Half the summed difference is the most any probability is out by."""
    T, F = T_["T"], T_["forward"]
    grid = np.linspace(0.8 * F, 1.2 * F, 4000)

    def odds(oc, spot):
        _, fwd, dfac, tv, _ = cli.calibrate(CFG, oc, spot, T)
        d = density.build(tv, fwd, dfac, T, 8.0, 4001)
        assert d.diagnostics["negative_mass_clipped"] < 1e-3
        return np.interp(grid, d.s, d.q)

    true = odds(*synthetic.build())
    wrong = [0.5 * np.abs(odds(*noisy_chain(T_, s)) - true).sum() * (grid[1] - grid[0])
             for s in range(6)]
    assert np.mean(wrong) < 0.04 and max(wrong) < 0.10, wrong


@pytest.mark.parametrize("slope", [0.0, 0.1, 0.35, 1.5])
def test_a_steep_wing_cannot_stretch_the_grid_past_all_use(slope):
    """One stock at Rs 1,639 was given a grid out to Rs 43 lakh in 1,092-rupee cells."""
    T, F, vol = 34 / 365, 2000.0, 0.43
    d = density.build(lambda k: vol ** 2 * T + slope * np.abs(k), F, 1.0, T, 8.0, 4001)
    sd = F * vol * np.sqrt(T)
    assert d.s[-1] < 8 * F and d.ds < sd / 50
    assert d.expect(d.s) == pytest.approx(F, rel=1e-6)


def test_max_loss_counts_a_strike_the_index_will_probably_never_reach():
    """A backspread far below the market claimed it could not lose."""
    T = T_["T"]
    d = density.build(lambda k: np.full_like(np.asarray(k, float), 0.12 ** 2 * T), 25000.0, 1.0, T, 8.0, 4001)
    legs = [{"right": "PE", "qty": -1, "strike": 21000.0, "fill": 9.0},
            {"right": "PE", "qty": 2, "strike": 20000.0, "fill": 2.0}]
    m = payoff.evaluate(legs, d, 65, CFG["costs"], CFG["margin"], tails=False)
    assert m["max_loss"] < -60000, "the loss at 20,000 is written into the trade"


def test_one_stale_pair_does_not_move_the_forward():
    oc, spot = synthetic.build()
    good = cli.calibrate(CFG, oc, spot, T_["T"])[1]
    for side in ("top_bid_price", "top_ask_price"):
        oc["25300.000000"]["ce"][side] += 60.0
    _, fwd, dfac, _, _ = cli.calibrate(CFG, oc, spot, T_["T"])
    assert fwd == pytest.approx(good, abs=1.0)
    assert np.exp(-0.15 * T_["T"]) <= dfac <= 1.0


@pytest.mark.parametrize("body", [None, [], "x", 5, {"direction": "bullish", "action": "sell", "sort": []}])
def test_any_failure_reaches_the_page_as_a_readable_message(body):
    from optionscan import app as webapp
    r = webapp.app.test_client().post("/api/scan", json=body)
    assert r.status_code >= 400 and r.get_json()["error"]


def test_sixty_is_not_sixty_percent():
    from optionscan import app as webapp
    r = webapp.app.test_client().post("/api/scan", json={
        "direction": "neutral", "action": "sell", "synthetic": True, "min_pop": 60})
    assert r.status_code == 400 and "enter 0.6" in r.get_json()["error"]
