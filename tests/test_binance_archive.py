"""Tests for Binance Public Data archive loader and /carrytest binance."""

from __future__ import annotations

import io
import math
import random
import zipfile
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from wolf import carrytest as ct
from wolf import jev
from wolf.config import Settings
from wolf.exchange import binance_archive as ba
from wolf.notify.commands import CommandRouter


def _make_zip(csv_name: str, text: str) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(csv_name, text.encode("utf-8"))
    return buf.getvalue()


class _FakeResp:
    def __init__(self, status_code: int, content: bytes = b""):
        self.status_code = status_code
        self.content = content


class _MapSession:
    def __init__(self, url_map: dict[str, _FakeResp]):
        self._url_map = url_map
        self.calls: list[str] = []

    def get(self, url, timeout=None, headers=None):
        self.calls.append(url)
        return self._url_map.get(url, _FakeResp(404))


def test_completed_months_excludes_in_progress_month():
    now = datetime(2026, 12, 22, 10, 0, tzinfo=timezone.utc)
    months = ba.recent_completed_months(3, now=now)
    assert months == [(2026, 9), (2026, 10), (2026, 11)]

    jan = datetime(2026, 1, 5, tzinfo=timezone.utc)
    assert ba.recent_completed_months(2, now=jan) == [(2025, 11), (2025, 12)]
    assert ba.recent_completed_months(0, now=now) == []


def test_monthly_urls_for_um_spot_and_funding():
    assert ba.klines_monthly_url("btcusdt", "1d", 2025, 4, market="um") == (
        "https://data.binance.vision/data/futures/um/monthly/klines/BTCUSDT/1d/BTCUSDT-1d-2025-04.zip"
    )
    assert ba.klines_monthly_url("ETHUSDT", "4h", 2025, 1, market="spot") == (
        "https://data.binance.vision/data/spot/monthly/klines/ETHUSDT/4h/ETHUSDT-4h-2025-01.zip"
    )
    assert ba.funding_monthly_url("SOLUSDT", 2025, 12) == (
        "https://data.binance.vision/data/futures/um/monthly/fundingRate/SOLUSDT/SOLUSDT-fundingRate-2025-12.zip"
    )
    with pytest.raises(ValueError):
        ba.klines_monthly_url("BTCUSDT", "1d", 2025, 1, market="options")


def test_timestamp_normalization_handles_s_ms_and_microseconds():
    assert ba._norm_ts_ms(1_700_000_000) == 1_700_000_000_000
    assert ba._norm_ts_ms(1_700_000_000_000) == 1_700_000_000_000
    assert ba._norm_ts_ms(1_735_689_600_000_000) == 1_735_689_600_000


def test_csv_parsers_handle_headers_bad_rows_microseconds_and_dedupe():
    kcsv = "\n".join([
        "open_time,open,high,low,close,volume,close_time,quote_volume,count,taker_buy_volume,taker_buy_quote_volume,ignore",
        "1735689600000000,100,105,99,102,50,1,2,10,25,0,0",
        "1735776000000,102,108,101,106,60,1,2,12,30,0,0",
        "1735689600000,100,105,99,103,55,1,2,11,26,0,0",  # duplicate ts overwrites
        "bad,row,data,here,now",
    ])
    candles = ba.parse_klines_csv(kcsv)
    assert len(candles) == 2
    assert candles[0].time == 1_735_689_600_000
    assert candles[0].close == 103.0
    assert candles[1].time == 1_735_776_000_000
    assert candles[1].trades == 12

    fcsv = "\n".join([
        "calc_time,funding_interval_hours,last_funding_rate",
        "1735689600000,8,0.0001",
        "1735718400000,8,-0.0002",
        "1735689600000,8,0.0003",  # duplicate ts overwrites
        "1735747200000,8,nan",
    ])
    funding = ba.parse_funding_csv(fcsv)
    assert funding == [(1_735_689_600_000, 0.0003), (1_735_718_400_000, -0.0002)]


def test_extract_first_csv_rejects_empty_and_bad_zip():
    with pytest.raises(ValueError):
        ba.extract_first_csv(b"")
    with pytest.raises(ValueError):
        ba.extract_first_csv(b"not a zip file")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("README.txt", b"no csv here")
    with pytest.raises(ValueError):
        ba.extract_first_csv(buf.getvalue())


def test_archive_client_handles_404_429_and_disk_cache(tmp_path):
    now = datetime(2026, 3, 10, tzinfo=timezone.utc)
    url_jan = ba.klines_monthly_url("BTCUSDT", "1d", 2026, 1)
    url_feb = ba.klines_monthly_url("BTCUSDT", "1d", 2026, 2)
    z_feb = _make_zip(
        "BTCUSDT-1d-2026-02.csv",
        "1770000000000,10,12,9,11,100,0,0,5,50,0,0\n",
    )
    sess = _MapSession({url_jan: _FakeResp(404), url_feb: _FakeResp(200, z_feb)})
    client = ba.BinanceArchiveClient(session=sess, cache_dir=tmp_path)

    bars, blk = client.fetch_klines("BTCUSDT", "1d", months=2, now=now)
    assert not blk
    assert len(bars) == 1 and bars[0].close == 11.0
    assert len(sess.calls) == 2

    # Second fetch reads February directly from disk cache.
    sess2 = _MapSession({url_jan: _FakeResp(404)})
    client2 = ba.BinanceArchiveClient(session=sess2, cache_dir=tmp_path)
    bars2, blk2 = client2.fetch_klines("BTCUSDT", "1d", months=2, now=now)
    assert not blk2 and len(bars2) == 1
    assert url_feb not in sess2.calls

    # 429 marks blocked=True cleanly.
    sess_rl = _MapSession({url_jan: _FakeResp(429)})
    client_rl = ba.BinanceArchiveClient(session=sess_rl)
    rows_rl, blk_rl = client_rl.fetch_klines("BTCUSDT", "1d", months=2, now=now)
    assert rows_rl == [] and blk_rl is True


def test_archive_dataset_flows_into_carrytest_evaluate_and_render(tmp_path):
    now = datetime(2026, 3, 1, tzinfo=timezone.utc)
    months = ba.recent_completed_months(4, now=now)
    symbols = ("BTCUSDT",) + tuple(f"ALT{i}USDT" for i in range(1, 14))
    rng = random.Random(17)
    url_map: dict[str, _FakeResp] = {}

    for idx, sym in enumerate(symbols):
        px = 100.0
        coin_mean = 0.0014 * (2.0 * idx / max(len(symbols) - 1, 1) - 1.0)
        for m_idx, (yr, mo) in enumerate(months):
            # Simulate a late-listed coin missing the first month via 404.
            if sym == "ALT13USDT" and m_idx == 0:
                continue
            k_lines = []
            f_lines = ["calc_time,funding_interval_hours,last_funding_rate"]
            base_dt = datetime(yr, mo, 1, tzinfo=timezone.utc)
            base_ms = int(base_dt.timestamp() * 1000)
            for d in range(28):
                px *= max(1.0 + rng.gauss(0.0, 0.012), 0.2)
                ts = base_ms + d * ct.DAY_MS
                k_lines.append(f"{ts},{px:.4f},{px*1.01:.4f},{px*0.99:.4f},{px:.4f},1000,0,0,50,500,0,0")
                for h in (0, 8, 16):
                    rate = coin_mean + rng.gauss(0.0, 0.0001)
                    f_lines.append(f"{ts + h * 3_600_000},8,{rate:.6f}")
            url_map[ba.klines_monthly_url(sym, "1d", yr, mo)] = _FakeResp(
                200, _make_zip(f"{sym}-1d-{yr}-{mo:02d}.csv", "\n".join(k_lines))
            )
            url_map[ba.funding_monthly_url(sym, yr, mo)] = _FakeResp(
                200, _make_zip(f"{sym}-fundingRate-{yr}-{mo:02d}.csv", "\n".join(f_lines))
            )

    sess = _MapSession(url_map)
    client = ba.BinanceArchiveClient(session=sess, cache_dir=tmp_path)
    dataset = client.fetch_carry_dataset(symbols=symbols, months=4, now=now)
    assert dataset["meta"]["venue"] == "binance-archive"
    assert dataset["meta"]["fetched_coins"] == len(symbols)
    assert "BTC-USDT-SWAP" in dataset["coins"]

    rep = ct.evaluate(dataset, draws=40, seed=42, n_trials=36)
    assert rep["error"] == ""
    assert rep["verdict"] == "ALIVE"
    assert rep["dsr"]["valid"] is True
    assert rep["dsr"]["n_trials"] == 36

    card = ct.render(rep)
    assert "Binance Archive" in card
    assert "dsr      DSR " in card
    assert "N=36 trials" in card
    assert "survivorship" in card


def test_carrytest_binance_command_routing_and_clamping(monkeypatch):
    seen: list[dict] = []

    def _fake_backtest(**kw):
        seen.append(kw)
        return {
            "meta": {"venue": "binance-archive", "universe_count": 20, "rate_limited": False},
            "fee_bps": 20.0,
            "stress_fee_bps": 40.0,
            "pass_line": 97.5,
            "draws": 50,
            "coins_tested": 20,
            "verdict": "DEAD",
            "fail_reasons": ["net -1.00% <= 0"],
            "main": {
                "start_date": "2024-01-01",
                "end_date": "2025-12-31",
                "days": 730,
                "active_days": 100,
                "total_net_pct": -1.0,
                "apr_pct": -0.5,
                "sharpe": -0.2,
                "max_dd_pct": 5.0,
                "realized_beta": 0.01,
                "funding_pnl_pct": 1.0,
                "price_pnl_pct": -1.0,
                "fee_cost_pct": 1.0,
                "funding_share": 0.5,
                "first_half_pct": -0.5,
                "second_half_pct": -0.5,
                "dial_triggers": 3,
                "avg_turnover": 0.2,
                "worst_30d_pct": -3.0,
                "worst_months": [("2025-01", -1.0)],
            },
            "stress_2x": {"total_net_pct": -2.0},
            "drop_top3": {"dropped": ["A", "B", "C"], "total_net_pct": -1.5},
            "baseline": {"median_pct": 0.0, "p975_pct": 5.0, "beats_pct": 40.0},
            "dsr": {
                "valid": True,
                "n_trials": 36,
                "sr0_annual": 1.8,
                "t_stat": -0.3,
                "dsr": 0.01,
            },
            "kill_board": {
                "min_funding_share_30d_pct": 40,
                "max_abs_beta_3d": 0.20,
                "max_dd_pct": 7.5,
                "spread_below_cost_days": 14,
            },
            "error": "",
        }

    monkeypatch.setattr(ct, "backtest", _fake_backtest)
    monkeypatch.setattr(
        jev,
        "evaluate_carry",
        lambda r, c, **kw: {
            "model": "jev-test",
            "usage": {},
            "checks": [],
            "choice": {"jev": "DEAD", "confidence": 0.9, "wolf": "DEAD"},
            "agreed": 6,
            "disagreed": 0,
            "uncertain": 0,
        },
    )

    router = CommandRouter(SimpleNamespace(settings=Settings(typesafe_api_key="k", state_dir="/tmp/wolf_test")))

    out1 = router.handle("/carrytest binance")
    assert "Binance Archive" in out1 and "dsr" in out1
    assert seen[-1]["source"] == "binance" and seen[-1]["months"] == 24

    router.handle("/carrytest binance 36")
    assert seen[-1]["months"] == 36

    router.handle("/carrytest binance 999")
    assert seen[-1]["months"] == 60

    out_jev = router.handle("/carrytest binance 12 jev")
    assert seen[-1]["months"] == 12
    assert "JEV CARRY AUDIT" in out_jev

    assert "Pakai:" in router.handle("/carrytest binance bogus")
