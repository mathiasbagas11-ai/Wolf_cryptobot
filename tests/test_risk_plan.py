"""Tests for the trade-plan / position-sizing engine and the /calc command."""

from __future__ import annotations

from types import SimpleNamespace

from wolf.config import RiskSettings
from wolf.notify.commands import CommandRouter
from wolf.risk_plan import build_plan


def test_fixed_fractional_sizing():
    # entry 100, sl 98 -> 2% stop. $1000 @ 2% risk -> risk $20, notional $1000.
    p = build_plan(100, 98, is_long=True, balance=1000, risk_pct=2.0, max_leverage=10)
    assert p.risk_amount == 20.0
    assert p.notional == 1000.0
    assert p.stop_dist_pct == 2.0


def test_leverage_capped_and_liquidation_safe():
    p = build_plan(100, 98, is_long=True, balance=1000, risk_pct=2.0, max_leverage=10)
    assert p.leverage == 10                  # capped at the configured max
    assert p.margin == 100.0                 # notional / leverage
    assert abs(p.liq_price - 90.5) < 1e-6    # 100 * (1 - (1/10 - 0.005))
    assert p.liq_safe                        # 9.5% liq dist > 2x the 2% stop


def test_wide_stop_lowers_leverage():
    # 20% stop at 2x buffer -> safe leverage must drop to 2.
    p = build_plan(100, 80, is_long=True, balance=1000, risk_pct=2.0, max_leverage=10, buffer=2.0)
    assert p.leverage == 2
    assert p.liq_safe
    assert p.notional == 100.0  # 20 / 0.20


def test_default_three_x_liquidation_buffer_cuts_leverage_before_stop():
    # 20% stop at default 3x buffer: denom = 0.605 -> max leverage 1x.
    p = build_plan(100, 80, is_long=True, balance=1000, risk_pct=2.0, max_leverage=10)
    assert p.leverage == 1
    assert p.liq_safe
    # 3% stop at default 3x buffer: denom = 0.095 -> 10x max.
    p3 = build_plan(100, 97, is_long=True, balance=1000, risk_pct=1.0, max_leverage=10)
    assert p3.leverage == 10
    assert p3.liq_safe


def test_fee_inclusive_sizing_caps_stop_plus_fee_loss_at_risk_amount():
    p = build_plan(
        100, 99, is_long=True, balance=1000, risk_pct=1.0,
        max_leverage=10, round_trip_bps=20.0,
    )
    # risk = $10, stop = 1%, cost = 0.2% -> notional = $10 / 0.012 = $833.33
    assert abs(p.notional - 833.33) < 0.02
    assert abs(p.notional * (0.01 + 0.002) - 10.0) < 0.01
    assert abs(p.fee_pct_of_risk - 16.7) < 0.2
    assert not p.fee_warning


def test_fee_warning_flags_when_fees_exceed_twenty_percent_of_risk():
    p = build_plan(
        100, 99.5, is_long=True, balance=1000, risk_pct=1.0,
        max_leverage=10, round_trip_bps=20.0,
    )
    # stop = 0.5%, cost = 0.2% -> fee share = 0.2 / 0.7 = 28.6%
    assert p.fee_pct_of_risk > 20.0
    assert p.fee_warning


def test_breakeven_win_rate_matches_cost_adjusted_formula():
    # 1% win / 1% loss / 0.10% cost (10bps) -> (1 + 0.1) / 2 = 55.0%
    p1 = build_plan(100, 99, is_long=True, balance=1000, risk_pct=1.0, round_trip_bps=10.0, tp=101)
    assert p1.breakeven_wr_pct == 55.0
    # 2% win / 1% loss / 0.10% cost (10bps) -> (1 + 0.1) / 3 = 36.7%
    p2 = build_plan(100, 99, is_long=True, balance=1000, risk_pct=1.0, round_trip_bps=10.0, tp=102)
    assert p2.breakeven_wr_pct == 36.7


def test_extreme_stop_flagged_unsafe():
    # 70% stop can't be made liquidation-safe even at 1x -> flagged.
    p = build_plan(100, 30, is_long=True, balance=1000, risk_pct=2.0, max_leverage=10)
    assert p.leverage == 1
    assert not p.liq_safe


def test_short_liquidation_above_entry():
    p = build_plan(100, 102, is_long=False, balance=1000, risk_pct=2.0, max_leverage=10)
    assert p.liq_price > 100
    assert abs(p.liq_price - 109.5) < 1e-6


def test_build_plan_rejects_bad_inputs():
    assert build_plan(0, 98, True, 1000, 2.0) is None
    assert build_plan(100, 100, True, 1000, 2.0) is None  # zero stop distance
    assert build_plan(100, 98, True, 0, 2.0) is None


# ── /calc command ────────────────────────────────────────────────────────────
def _calc_app(candidate, round_trip_cost_bps=None):
    analyze = SimpleNamespace(latest_setup=lambda sym: candidate)
    account = SimpleNamespace(balance=1000.0)
    ns = dict(risk=RiskSettings(), paper_risk_pct=2.0)
    if round_trip_cost_bps is not None:
        ns["round_trip_cost_bps"] = round_trip_cost_bps
    settings = SimpleNamespace(**ns)
    return SimpleNamespace(analyze=analyze, account=account, settings=settings)


def test_calc_with_setup():
    cand = SimpleNamespace(entry_price=100, sl=98, tp=106, direction="LONG", strategy="SWING")
    out = CommandRouter(_calc_app(cand)).handle("/calc BTC 500")
    assert "TRADE PLAN" in out and "Leverage" in out
    assert "BTCUSDT LONG" in out
    assert "BE WR" in out


def test_calc_shows_fee_share_and_warning_when_cost_bps_set():
    cand = SimpleNamespace(entry_price=100, sl=99.5, tp=101, direction="LONG", strategy="SCALP")
    out = CommandRouter(_calc_app(cand, round_trip_cost_bps=20.0)).handle("/calc BTC 500")
    assert "Biaya 20bps" in out and "fee >20% risk" in out and "BE WR" in out


def test_calc_no_setup():
    out = CommandRouter(_calc_app(None)).handle("/calc ETH 500")
    assert "No active setup" in out


def test_calc_usage_without_args():
    out = CommandRouter(_calc_app(None)).handle("/calc")
    assert "Usage" in out
