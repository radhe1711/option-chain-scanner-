"""The chance of reaching a level, and the target built around it. No network."""
import copy
import datetime as dt
import json

import numpy as np
import pytest
import requests
import yaml

from optionscan import cli, density, dhan, momentum, outlook, synthetic
from optionscan import app as webapp

CFG = yaml.safe_load(open("config.yaml"))
T = synthetic.TRUTH["T"]
CHAIN, SPOT = synthetic.build()


def scan(level=None, ctx=None, direction="bullish", action="sell", cfg=CFG, **k):
    rows, _, _, diag, _ = cli.run(copy.deepcopy(cfg), direction, action, CHAIN, SPOT,
                                  T, "real_world", 0.12, level=level, context=ctx, **k)
    return rows, diag["outlook"]


def trending(up):
    """300 sessions of price history drifting one way."""
    c = 100 * np.exp(np.cumsum(np.random.default_rng(1).normal(up, 0.008, 300)))
    return np.array([c, c * 1.004, c * 0.996])


def test_touch_formula_agrees_with_simulated_paths():
    s, mu, m, n = 0.04, 0.01, 0.03, 1500
    steps = np.random.default_rng(0).normal(mu / n, s / np.sqrt(n), (6000, n))
    paths = np.cumsum(steps, axis=1)
    finish, touch = (paths[:, -1] >= m).mean(), (paths.max(1) >= m).mean()
    assert outlook.touch_ratio(m, mu, s) == pytest.approx(touch / finish, rel=0.05)
    assert outlook.touch_ratio(m, 0.0, s) == pytest.approx(2.0)      # reflection principle


def test_a_further_level_is_less_likely_and_touching_beats_finishing():
    seen = [scan(lv)[1] for lv in (25100, 25600, 26200)]
    assert [o["finish"] for o in seen] == sorted((o["finish"] for o in seen), reverse=True)
    for o in seen:
        assert 0 < o["finish"] < o["touch"] <= 1
    down = scan(24400, direction="bearish")[1]
    assert 0 < down["finish"] < down["touch"] < 1


def test_without_the_config_block_the_answer_is_the_chains_own():
    bare = {k: v for k, v in CFG.items() if k != "outlook"}
    o = scan(25600, {"own": trending(0.002)}, cfg=bare)[1]
    assert o["finish"] == pytest.approx(o["chain_finish"])


def test_every_parameter_moves_the_target_by_what_it_says():
    ctx = {"own": trending(0.001), "rates": trending(0.002) / 25,
           "news": [{"title": "t", "date": "2026-12-20", "link": "https://x", "score": 1}] * 20,
           "positions": {"as_of": "2026-12-21", "since": "2026-12-14", "total": 1000,
                         "net": {"FII": 0, "DII": 0}, "change": {"FII": 80, "DII": 10}}}
    o = scan(25600, ctx)[1]
    pts = {w["key"]: w["points"] for w in o["why"]}
    assert pts["news"] > 0 and pts["fii_dii"] > 0 and pts["crude"] is None
    assert pts["rates"] < 0, "rising rates are bad for stocks"
    moved = sum(v for v in pts.values() if v is not None)
    assert o["target"] - SPOT == pytest.approx(moved, abs=2), "the reasons must add up"
    # The evidence allows these parameters a nudge, never the wheel.
    assert abs(moved - pts["drift"] - pts["chain"]) < 0.10 * momentum.horizon_sigma(0.135, 0.12, T) * SPOT
    json.dumps(o)                                  # no numpy types reach the page


def test_suggestions_make_money_at_the_target_and_follow_it():
    cfg = copy.deepcopy(CFG)
    cfg["scan"]["min_pop"] = cfg["scan"]["min_pop_at_target"]
    near, far = (scan(lv, cfg=cfg, sort="target")[0] for lv in (25200, 25600))
    for rows in (near, far):
        assert rows and all(r["pnl_at_level"] > 0 for r in rows)
        best = [r["pnl_at_level"] / r["margin"] for r in rows]
        assert best == sorted(best, reverse=True)
    assert near[0]["legs"] != far[0]["legs"], "the target changed nothing"


@pytest.mark.parametrize("direction,level", [("bullish", 24000), ("bearish", 26000)])
def test_a_target_on_the_wrong_side_is_refused_in_words(direction, level):
    r = webapp.app.test_client().post("/api/scan", json={
        "direction": direction, "action": "sell", "synthetic": True, "target": level})
    assert r.status_code == 400
    assert r.get_json()["error"].startswith(f"your view is {direction}")


@pytest.mark.parametrize("bad", ["abc", "-5", "nan", "inf", 0])
def test_a_target_that_is_not_a_price_is_refused(bad):
    r = webapp.app.test_client().post("/api/scan", json={
        "direction": "bullish", "action": "sell", "synthetic": True, "target": bad})
    assert r.status_code == 400 and "target" in r.get_json()["error"]


def test_dead_sources_cost_their_parameter_and_not_the_scan(monkeypatch):
    def down(*a, **k):
        raise requests.ConnectionError("offline")
    monkeypatch.setattr(outlook.requests, "get", down)
    monkeypatch.setattr(outlook, "_CACHE", {})
    ctx = outlook.context({"name": "RELIANCE"})
    assert set(ctx.values()) == {None}
    o = scan(25600, ctx, kind="stock")[1]
    assert o["finish"] > 0 and o["headlines"] == []


def test_positions_walk_back_over_a_holiday(monkeypatch):
    head = '"as on"\nClient Type,Long,Short\n'
    files = {dt.date(2026, 12, 18): "FII,10,40\nDII,30,5\nTOTAL,100,100\n",
             dt.date(2026, 12, 11): "FII,20,30\nDII,30,10\nTOTAL,90,90\n"}

    class Today(dt.date):
        @classmethod
        def today(cls):
            return cls(2026, 12, 20)               # a Sunday

    def get(url, **k):
        for d, body in files.items():
            if f"{d:%d%m%Y}" in url:
                return type("R", (), {"text": head + body})()
        raise requests.HTTPError("404")
    monkeypatch.setattr(outlook.dt, "date", Today)
    monkeypatch.setattr(outlook, "_get", get)
    p = outlook.positions()
    assert (p["as_of"], p["since"]) == ("2026-12-18", "2026-12-11")
    assert p["change"] == {"FII": -20, "DII": 5}


@pytest.mark.parametrize("title,score", [      # real headlines, December 2026
    ("Sensex crashes 923 points, Nifty below 25,700 as financials, IT stocks drag", -1),
    ("Jefferies sees Indian equities outperforming EM peers in 2027", 1),
    ("GIFT Nifty rises on reports of a breakthrough in India-US trade deal negotiations", 1),
    ("Nikkei 225 and Kospi Rise After Wall Street Rally; Sensex, Nifty Fall", -1),
    ("US Fed Rate Hiked By 25 Bps", -1),
    ("Crude oil jumps above $90", -1),
    ("Inflation eases to 4%", 1),
    ("No More RBI Rate Hikes This Financial Year?", 0),
    ("Nifty 50 index funds: how much of the gap is the expense ratio", 0),
])
def test_headlines_are_read_the_right_way_round(title, score):
    assert outlook.headline_score(title) == score


def test_india_vix_endpoint(monkeypatch):
    sent = []
    monkeypatch.setattr(dhan, "credentials", lambda: ("tok", "1"))
    monkeypatch.setattr(dhan, "_post", lambda path, token, cid, payload: sent.append((path, payload)) or {
        "IDX_I": {"13": {"last_price": 25465.2}, "21": {"last_price": 13.38}}})
    c = webapp.app.test_client()
    d = c.get("/api/vix").get_json()
    assert (d["vix"], d["nifty"]) == (13.38, 25465.2)
    assert sent == [("/marketfeed/ltp", {"IDX_I": [13, 21]})]
    monkeypatch.setattr(dhan, "_post", lambda *a: {})       # an empty answer is not a price
    assert c.get("/api/vix").status_code == 400
