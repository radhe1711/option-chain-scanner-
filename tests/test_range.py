"""Range mode: a target band instead of a direction, ranked by POP."""
import pathlib

import pytest
import yaml

from optionscan import cli, settings, synthetic

CFG = yaml.safe_load((pathlib.Path(__file__).resolve().parents[1] / "config.yaml")
                     .read_text(encoding="utf-8"))
BAND = (24800.0, 25200.0)


@pytest.fixture(scope="module")
def chain():
    oc, spot = synthetic.build()
    return oc, spot, synthetic.TRUTH["T"]


@pytest.fixture(scope="module")
def ranked(chain):
    oc, spot, T = chain
    rows, *_ = cli.run(CFG, None, None, oc, spot, T, "real_world", CFG["model"]["vrp"],
                       target=BAND, sort="pop")
    return rows


@pytest.mark.parametrize("text,want", [
    ("24800-25400", (24800.0, 25400.0)),
    ("25400-24800", (24800.0, 25400.0)),      # reversed bounds are accepted
    ("24800:25400", (24800.0, 25400.0)),
    (" 24800 - 25400 ", (24800.0, 25400.0)),
    ("24800..25400", (24800.0, 25400.0)),
])
def test_parse_range(text, want):
    assert cli.parse_range(text) == want


@pytest.mark.parametrize("bad", ["", "24800", "abc-def", "24800-24800"])
def test_parse_range_rejects(bad):
    with pytest.raises(ValueError):
        cli.parse_range(bad)


def test_range_mode_returns_candidates(ranked):
    assert ranked, "no structure survived the range filters on the synthetic chain"


def test_every_row_is_profitable_across_the_whole_band(ranked):
    """The point of range mode: not one rupee of loss anywhere inside the band."""
    for r in ranked:
        assert r["covers_range"], r["name"]
        assert r["min_pnl_in_range"] > 0, (r["name"], r["min_pnl_in_range"])


def test_every_row_is_a_net_credit(ranked):
    # A range view is a time-decay trade. Without this, POP ranking returns deep
    # in-the-money debit spreads whose payoff inside the band is nearly fixed.
    for r in ranked:
        assert r["net_cashflow"] > 0, (r["name"], r["net_cashflow"])


def test_no_negative_expected_value_survives(ranked):
    """scan.min_ev is what stops a POP rank handing back a losing trade."""
    for r in ranked:
        assert r["ev"] >= CFG["scan"]["min_ev"], (r["name"], r["ev"])


def test_pop_ranking_is_descending(ranked):
    """Descending at the precision the ranking uses. Below that, POP is the
    output of a numerical integral and structures tied there are ordered by
    expected value per rupee of margin instead -- see cli.SORTS."""
    pops = [round(r["pop"], 9) for r in ranked]
    assert pops == sorted(pops, reverse=True)
    evm = [r["ev_per_margin"] for r in ranked]
    for i in range(len(pops) - 1):
        if pops[i] == pops[i + 1]:
            assert evm[i] >= evm[i + 1], (ranked[i]["name"], pops[i])


def test_band_probability_is_the_same_for_every_row(ranked):
    """p_in_range is a property of the chain, not of the structure."""
    assert len({round(r["p_in_range"], 12) for r in ranked}) == 1


def test_pop_sort_costs_reward_against_ev_sort(chain):
    """The documented trade-off, asserted rather than argued.

    Ranking a range by probability of profit buys that probability with reward.
    This pins the direction of the effect: the EV-ranked pick earns strictly
    more per rupee of margin, and strictly more inside the band the user asked
    for, than the POP-ranked pick on the same chain.
    """
    oc, spot, T = chain
    kw = dict(target=BAND)
    by_pop, *_ = cli.run(CFG, None, None, oc, spot, T, "real_world",
                         CFG["model"]["vrp"], sort="pop", **kw)
    by_ev, *_ = cli.run(CFG, None, None, oc, spot, T, "real_world",
                        CFG["model"]["vrp"], sort="ev", **kw)
    assert by_pop and by_ev
    assert by_pop[0]["pop"] > by_ev[0]["pop"]
    assert by_ev[0]["ev_per_margin"] > by_pop[0]["ev_per_margin"]
    assert by_ev[0]["min_pnl_in_range"] > by_pop[0]["min_pnl_in_range"]


def test_range_mode_searches_every_template(chain):
    """No direction filter in range mode: templates of all three views are tried."""
    oc, spot, T = chain
    from optionscan import structures
    df, forward, dff, tv, diag = cli.calibrate(CFG, oc, spot, T)
    names = {n for n, _ in structures.generate(
        CFG, df, forward, diag["atm_vol"], T, None, None, diag["modelled"],
        strike_window=BAND)}
    directions = {CFG["structures"][n]["direction"] for n in names}
    assert directions == {"bullish", "bearish", "neutral"}, directions


def test_config_is_found_from_any_directory(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert settings.config_path().is_file()
