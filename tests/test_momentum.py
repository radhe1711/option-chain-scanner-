"""Largest-move statistics, checked against closed form and against simulation.

The closed forms come from the reflection principle for driftless Brownian
motion. They are cheap to get subtly wrong -- the mean maximum is 0.798 sigma
while the 95th percentile of that same maximum is 1.96 sigma, and swapping a
one-sided tail for a two-sided one moves every number here -- so each is pinned
against both an independent constant and a simulated path.
"""
import datetime as dt
import math

import numpy as np
import pytest
import yaml

from optionscan import cli, momentum, synthetic

CFG = yaml.safe_load(open("config.yaml"))
T_ = synthetic.TRUTH


# --- closed forms --------------------------------------------------------

def test_constants_match_theory():
    assert momentum.max_move(1.0) == pytest.approx(math.sqrt(2 / math.pi), abs=1e-12)
    assert momentum.mean_range(1.0) == pytest.approx(math.sqrt(8 / math.pi), abs=1e-12)
    # 95% of the maximum is the 97.5% point of the normal, not the 95% point:
    # the reflection principle doubles the tail.
    assert momentum.max_move(1.0, 0.95) == pytest.approx(1.959963985, abs=1e-6)
    assert momentum.max_move(1.0, 0.50) == pytest.approx(0.674489750, abs=1e-6)


def test_touch_probability_inverts_the_percentile():
    """P(touch the p-th percentile maximum) must be exactly 1 - p."""
    for p in (0.50, 0.68, 0.80, 0.95, 0.99):
        m = momentum.max_move(2.5, p)
        assert momentum.touch_prob(2.5, m) == pytest.approx(1 - p, abs=1e-9)


def test_mean_max_is_below_one_sigma():
    """The trap this module exists to avoid: a 1 sigma 'expected move' is a
    close-to-close number, and the typical largest excursion is smaller."""
    assert momentum.max_move(1.0) < 1.0
    assert momentum.mean_range(1.0) == pytest.approx(2 * momentum.max_move(1.0))


def test_degenerate_inputs_are_zero_not_nan():
    assert momentum.max_move(0.0, 0.95) == 0.0
    assert momentum.touch_prob(0.0, 100.0) == 0.0
    assert momentum.touch_prob(1.0, 0.0) == 0.0


@pytest.mark.parametrize("kw", [
    {"vrp": 1.0}, {"vrp": -0.1}, {"gap_share": 0.0}, {"gap_share": 1.5},
])
def test_bad_parameters_are_refused(kw):
    args = {"atm_vol": 0.135, "vrp": 0.12, "gap_share": 0.7, "mins_left": 375.0}
    args.update(kw)
    with pytest.raises(ValueError):
        momentum.session_sigma(**args)


# --- against simulation --------------------------------------------------

def test_simulation_agrees_with_the_closed_forms():
    """Independent check: walk the paths and measure the maximum directly.

    Discrete monitoring cannot see the maximum between two steps, so it is
    biased low by the Broadie-Glasserman-Kou amount, beta*sigma*sqrt(dt) with
    beta = -zeta(1/2)/sqrt(2*pi). Correcting for it rather than widening the
    tolerance is what makes this a test of the formula and not of the step size.
    """
    n, paths, beta = 2000, 40000, 0.5825971579
    rng = np.random.default_rng(7)
    steps = rng.standard_normal((paths, n)) * math.sqrt(1.0 / n)
    walk = np.cumsum(steps, axis=1)
    hi = np.maximum(walk.max(axis=1), 0.0) + beta * math.sqrt(1.0 / n)
    lo = np.minimum(walk.min(axis=1), 0.0) - beta * math.sqrt(1.0 / n)

    assert hi.mean() == pytest.approx(momentum.max_move(1.0), rel=0.02)
    assert (hi - lo).mean() == pytest.approx(momentum.mean_range(1.0), rel=0.02)
    for p in (0.50, 0.80, 0.95):
        assert np.quantile(hi, p) == pytest.approx(momentum.max_move(1.0, p), rel=0.03)
    # And the probability statement itself, measured by counting paths.
    m = momentum.max_move(1.0, 0.90)
    assert (hi >= m).mean() == pytest.approx(0.10, abs=0.01)


# --- sigma plumbing ------------------------------------------------------

def test_session_sigma_scales_with_time_left():
    a = dict(atm_vol=0.135, vrp=0.0, gap_share=1.0)
    full = momentum.session_sigma(mins_left=375.0, **a)
    half = momentum.session_sigma(mins_left=187.5, **a)
    assert half == pytest.approx(full / math.sqrt(2), rel=1e-12)
    assert momentum.session_sigma(mins_left=0.0, **a) == 0.0


def test_session_sigma_applies_gap_and_vrp_once_each():
    base = momentum.session_sigma(0.135, 0.0, 1.0, 375.0)
    assert base == pytest.approx(0.135 / math.sqrt(252), rel=1e-12)   # rule of 16
    assert momentum.session_sigma(0.135, 0.0, 0.49, 375.0) == pytest.approx(0.7 * base, rel=1e-12)
    assert momentum.session_sigma(0.135, 0.25, 1.0, 375.0) == pytest.approx(0.75 * base, rel=1e-12)


def test_horizon_sigma_matches_the_density_haircut():
    """density.to_real_world scales total variance by (1-vrp)^2, so volatility
    scales by (1-vrp). If these drifted apart, the touch probabilities would
    contradict the probabilities of profit computed from the same chain."""
    assert momentum.horizon_sigma(0.20, 0.12, 0.25) == pytest.approx(
        0.20 * 0.88 * 0.5, rel=1e-12)


@pytest.mark.parametrize("hhmm,want", [
    ((8, 0), 375.0),        # before the open: the whole session is ahead
    ((9, 15), 375.0),
    ((12, 0), 210.0),
    ((15, 30), 0.0),
    ((17, 0), 0.0),         # after the close: nothing left, never negative
])
def test_minutes_left(hhmm, want):
    now = dt.datetime(2026, 12, 21, hhmm[0], hhmm[1])
    assert momentum.minutes_left(now) == pytest.approx(want)


def test_no_minutes_are_left_on_a_day_without_trading():
    for day in ((2026, 12, 25), (2026, 12, 26)):           # Christmas, a Saturday
        assert momentum.minutes_left(dt.datetime(*day, 11, 0)) == 0


def test_a_scan_after_the_close_rolls_to_the_next_session(monkeypatch):
    """Zero minutes left is honest but a table of zeros reads as a broken scan."""
    monkeypatch.setattr(momentum, "minutes_left", lambda *a, **k: 0.0)
    oc, spot = synthetic.build()
    rows, fwd, atm_vol, diag, dens = cli.run(
        CFG, "neutral", "sell", oc, spot, T_["T"], "real_world", CFG["model"]["vrp"])
    mo = diag["momentum"]
    assert mo["next_session"] is True
    assert mo["minutes_left"] == momentum.SESSION_MINUTES
    assert mo["sigma_session"] > 0


def test_levels_are_asymmetric_in_points_and_bracket_spot():
    """A log move of m is spot*(e^m - 1) up and spot*(1 - e^-m) down. Using one
    figure for both would misplace the lower level, which is the one a put
    spread sits on."""
    rows = momentum.levels(25000.0, 0.02)
    for lab, up_pts, up_lvl, dn_pts, dn_lvl in rows:
        assert up_pts > dn_pts > 0            # up leg is the larger in points
        assert up_lvl > 25000.0 > dn_lvl
        assert up_lvl - 25000.0 == pytest.approx(up_pts, rel=1e-12)
        assert 25000.0 - dn_lvl == pytest.approx(dn_pts, rel=1e-12)
    assert [r[0] for r in rows] == ["average", "50%", "80%", "95%"]
    assert all(np.isfinite(float(x)) for r in rows for x in r[1:])


# --- wired into the scan -------------------------------------------------

def test_scan_reports_momentum_without_being_asked(monkeypatch):
    # Pinned: this asserted sigma_session > 0 against the real clock and so
    # failed outside market hours, when zero minutes genuinely remain.
    monkeypatch.setattr(momentum, "minutes_left", lambda *a, **k: 200.0)
    oc, spot = synthetic.build()
    rows, fwd, atm_vol, diag, dens = cli.run(
        CFG, "neutral", "sell", oc, spot, T_["T"], "real_world", CFG["model"]["vrp"])
    mo = diag["momentum"]
    assert 0 < mo["sigma_session"] < mo["sigma_expiry"]   # a day is less than a month
    assert len(mo["session"]) == len(mo["expiry"]) == 4
    assert mo["session_range_pts"] > 0
    assert mo["next_session"] is False


def test_auto_range_comes_from_the_density():
    """--range auto must hand back a band the fitted chain really does assign
    the requested probability to, or the headline number is decoration."""
    oc, spot = synthetic.build()
    rows, fwd, atm_vol, diag, dens = cli.run(
        CFG, None, None, oc, spot, T_["T"], "real_world", CFG["model"]["vrp"],
        target="auto", sort="pop")
    lo, hi = diag["target"]
    want = CFG["scan"]["auto_range_prob"]
    assert lo < fwd < hi
    assert dens.prob((dens.s >= lo) & (dens.s <= hi)) == pytest.approx(want, abs=0.01)
    assert rows, "no structure covered the chain's own band"
    for r in rows:                       # range-mode guarantees still hold
        assert r["covers_range"] and r["min_pnl_in_range"] > 0 and r["net_cashflow"] > 0


def test_webapp_accepts_auto_range(monkeypatch):
    monkeypatch.setattr(momentum, "minutes_left", lambda *a, **k: 200.0)
    from optionscan import app as webapp
    r = webapp.app.test_client().post("/api/scan", json={
        "mode": "range", "range": "auto", "synthetic": True, "top_n": 2})
    assert r.status_code == 200, r.data[:300]
    m = r.get_json()["meta"]
    assert m["range"] and m["range"][0] < m["range"][1]
    assert m["p_range"] == pytest.approx(m["auto_range_prob"], abs=0.01)
    assert m["momentum"]["sigma_session"] > 0
