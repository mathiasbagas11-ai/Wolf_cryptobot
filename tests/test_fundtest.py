"""Tests for /fundtest: offline walk-forward delta-neutral funding farming."""

from __future__ import annotations

import copy
import math
import random
from types import SimpleNamespace

from wolf import fundtest
from wolf.config import Settings
from wolf.notify.commands import CommandRouter

END_MS = 1_765_000_000_000 // fundtest.HOUR_MS * fundtest.HOUR_MS
HOUR = fundtest.HOUR_MS
TOTAL_HOURS = 95 * 24
START_MS = END_MS - TOTAL_HOURS * HOUR


def _hourly_rows(rates, start_ms=START_MS):
    return [(start_ms + i * HOUR, r) for i, r in enumerate(rates)]


def _correlated_null_data(seed: int, n_coins: int = 15, phi: float = 0.85):
    """Build correlated AR(1) funding series with zero coin-level persistence."""
    rng = random.Random(seed)
    common = [0.0]
    for _ in range(TOTAL_HOURS - 1):
        common.append(phi * common[-1] + rng.gauss(0.0, 0.00004))

    coins = {}
    for idx in range(n_coins):
        coin = f"C{idx}"
        hl_state = 0.0
        by_state = 0.0
        hl_rates = []
        by_rates = []
        for h in range(TOTAL_HOURS):
            hl_state = phi * hl_state + rng.gauss(0.0, 0.00006)
            by_state = phi * by_state + rng.gauss(0.0, 0.00006)
            hl_r = common[h] + hl_state
            by_r = common[h] + by_state
            hl_rates.append((START_MS + h * HOUR, hl_r))
            if h % 8 == 0:
                by_rates.append((START_MS + h * HOUR, by_r * 8))
        coins[coin] = {"hl": hl_rates, "hedges": {"bybit": by_rates}}
    return {
        "coins": coins,
        "end_ms": END_MS,
        "meta": {"top_n": n_coins, "days": 92, "universe_count": n_coins, "fetched_coins": n_coins},
    }


def _persistent_data():
    """Create coins where PERSIST pays steadily on HL long vs Bybit short."""
    coins = {}
    for idx in range(10):
        coin = f"P{idx}"
        if idx < 3:
            # Long HL receives 0.0004/hr every hour (negative rate = longs paid).
            hl = _hourly_rows([-0.0004] * TOTAL_HOURS)
            bybit = [(START_MS + h * HOUR, 0.0) for h in range(0, TOTAL_HOURS, 8)]
        else:
            hl = _hourly_rows([0.0] * TOTAL_HOURS)
            bybit = [(START_MS + h * HOUR, 0.0) for h in range(0, TOTAL_HOURS, 8)]
        coins[coin] = {"hl": hl, "hedges": {"bybit": bybit}}
    return {
        "coins": coins,
        "end_ms": END_MS,
        "meta": {"top_n": 10, "days": 92, "universe_count": 10, "fetched_coins": 10},
    }


def test_hedged_funding_math_matches_the_worked_init_example():
    t0 = START_MS
    hl = [(t0 + HOUR, -0.17139)]
    bybit = [(t0 + HOUR, -0.02406)]
    res_long = fundtest.window_funding(hl, bybit, side=1, start_ms=t0, end_ms=t0 + 2 * HOUR, fee_bps=20.0)
    assert math.isclose(res_long["gross"], 0.14733, abs_tol=1e-9)
    assert math.isclose(res_long["net"], 0.14533, abs_tol=1e-9)
    assert res_long["paid_frac"] == 1.0

    # Mirror: SHORT HL / LONG hedge flips the sign of gross and paid_frac.
    res_short = fundtest.window_funding(
        [(t0 + HOUR, 0.05)], [(t0 + HOUR, 0.01)], side=-1,
        start_ms=t0, end_ms=t0 + 2 * HOUR, fee_bps=20.0,
    )
    assert math.isclose(res_short["gross"], 0.04, abs_tol=1e-9)
    assert math.isclose(res_short["net"], 0.038, abs_tol=1e-9)
    assert res_short["paid_frac"] == 1.0


def test_hedge_symbol_maps_k_prefixed_hyperliquid_coins_per_venue():
    assert fundtest.hedge_symbol("kPEPE", "binance") == "1000PEPEUSDT"
    assert fundtest.hedge_symbol("kPEPE", "bybit") == "1000PEPEUSDT"
    assert fundtest.hedge_symbol("kPEPE", "okx") == "PEPE-USDT-SWAP"
    assert fundtest.hedge_symbol("BTC", "binance") == "BTCUSDT"
    assert fundtest.hedge_symbol("BTC", "bybit") == "BTCUSDT"
    assert fundtest.hedge_symbol("BTC", "okx") == "BTC-USDT-SWAP"


def test_walk_forward_folds_never_overlap_and_keep_a_one_day_gap():
    folds = fundtest.build_folds(END_MS, fold_count=5)
    assert len(folds) == 5
    assert fundtest.GAP_HOURS == 24
    for f in folds:
        assert f["train_end"] - f["train_start"] == fundtest.TRAIN_HOURS * HOUR
        assert f["test_start"] - f["train_end"] == fundtest.GAP_HOURS * HOUR
        assert f["test_end"] - f["test_start"] == fundtest.TEST_HOURS * HOUR
    for prev, cur in zip(folds, folds[1:]):
        assert prev["test_end"] == cur["test_start"]


def test_common_venue_premium_moves_the_coherent_baseline_too():
    # Every coin shares the exact same HL-vs-Bybit funding premium across all 5
    # folds, so there is zero coin-selection edge. Flipping each fold coherently
    # matches the rule's sign on all 5 folds with p=1/32 (3.125% > 2.5%), so
    # baseline p97.5 ties the rule's mean net and it cannot falsely PASS.
    coins = {}
    for idx in range(10):
        hl = _hourly_rows([-0.0003] * TOTAL_HOURS)
        bybit = [(START_MS + h * HOUR, 0.0) for h in range(0, TOTAL_HOURS, 8)]
        coins[f"V{idx}"] = {"hl": hl, "hedges": {"bybit": bybit}}
    rep = fundtest.evaluate(
        {"coins": coins, "end_ms": END_MS, "meta": {}},
        draws=400, seed=42,
    )
    s = rep["steady"]
    assert s["mean_fold_net_pct"] > 0
    assert math.isclose(s["baseline_p975_pct"], s["mean_fold_net_pct"], abs_tol=1e-9)
    assert s["beats_pct"] < fundtest.PASS_LINE
    assert s["verdict"] != "PASS"


def test_train_selection_never_peeks_at_the_test_window():
    folds = fundtest.build_folds(END_MS, fold_count=5)
    last = folds[-1]
    data = _persistent_data()
    # Add an alternate venue on P0 that looks worse in train but far better in test.
    okx_rows = []
    for h in range(0, TOTAL_HOURS, 8):
        t = START_MS + h * HOUR
        rate = -0.01 if last["train_start"] <= t < last["train_end"] else 0.05
        okx_rows.append((t, rate))
    data["coins"]["P0"]["hedges"]["okx"] = okx_rows

    mutated = copy.deepcopy(data)
    for coin in mutated["coins"]:
        mutated["coins"][coin]["hl"] = [
            (t, 0.02 if last["test_start"] <= t < last["test_end"] else r)
            for t, r in mutated["coins"][coin]["hl"]
        ]

    base_rep = fundtest.evaluate(data, draws=20, seed=1)
    mut_rep = fundtest.evaluate(mutated, draws=20, seed=1)

    base_picks = [(p["coin"], p["side"], p["venue"]) for p in base_rep["steady"]["folds"][-1]["positions"]]
    mut_picks = [(p["coin"], p["side"], p["venue"]) for p in mut_rep["steady"]["folds"][-1]["positions"]]
    assert base_picks == mut_picks
    p0_venue = [v for c, _, v in base_picks if c == "P0"]
    assert p0_venue == ["bybit"]


def test_steady_rule_rejects_one_day_spike_that_peak_rule_chases():
    folds = fundtest.build_folds(END_MS, fold_count=5)
    target = folds[2]
    hl_spike = []
    for h in range(TOTAL_HOURS):
        t = START_MS + h * HOUR
        # Paid only for 24h out of 360h (~6.7%), huge spike so train_net is strongly positive.
        if target["train_start"] <= t < target["train_start"] + 24 * HOUR:
            hl_spike.append((t, -0.005))
        else:
            hl_spike.append((t, 0.00001))
    coins = {
        "SPIKE": {
            "hl": hl_spike,
            "hedges": {"bybit": [(START_MS + h * HOUR, 0.0) for h in range(0, TOTAL_HOURS, 8)]},
        },
        "FLAT": {
            "hl": _hourly_rows([0.0] * TOTAL_HOURS),
            "hedges": {"bybit": [(START_MS + h * HOUR, 0.0) for h in range(0, TOTAL_HOURS, 8)]},
        },
    }
    rep = fundtest.evaluate({"coins": coins, "end_ms": END_MS, "meta": {}}, draws=20, seed=1)
    s_coins = [p["coin"] for p in rep["steady"]["folds"][2]["positions"]]
    p_coins = [p["coin"] for p in rep["peak"]["folds"][2]["positions"]]
    assert "SPIKE" not in s_coins
    assert "SPIKE" in p_coins


def test_zero_edge_correlated_funding_does_not_falsely_pass():
    rep = fundtest.evaluate(_correlated_null_data(seed=7), draws=100, seed=7)
    assert rep["steady"]["verdict"] != "PASS"
    assert rep["peak"]["verdict"] != "PASS"


def test_persistent_funding_edge_clears_the_bar_and_beats_random():
    rep = fundtest.evaluate(_persistent_data(), draws=200, seed=42)
    assert rep["steady"]["verdict"] == "PASS"
    assert rep["steady"]["mean_fold_net_pct"] > 0
    assert rep["steady"]["beats_pct"] >= fundtest.PASS_LINE


def test_render_names_both_rules_stress_fees_and_offline_caveat():
    text = fundtest.render(fundtest.evaluate(_persistent_data(), draws=50, seed=42))
    assert "FUND-TEST" in text
    assert "S steady" in text and "P peak" in text
    assert "stress 40bps" in text
    assert "ignores basis drift" in text and "Offline only" in text


def test_fundtest_is_reachable_as_a_telegram_command(monkeypatch):
    monkeypatch.setattr(fundtest, "backtest", lambda: {"meta": {}, "error": "stub"})
    app = SimpleNamespace(settings=Settings(), client=None, analyze=None)
    router = CommandRouter(app)
    assert router.handle("/fundtest").startswith("<pre>FUND-TEST")
