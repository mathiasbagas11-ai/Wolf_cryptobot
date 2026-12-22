"""Binance Public Data (``data.binance.vision``) monthly archive loader.

Fetches key-less monthly ZIP archives of historical klines (``um`` perpetuals
or ``spot``) and UM perpetual funding rates so offline research tests like
``/carrytest binance`` can evaluate multi-year history instead of stopping at
OKX's ~93-day public API window.

Uses only the Python standard library plus ``requests`` (no pandas/numpy).
Zero effect on the live bot or v2.
"""

from __future__ import annotations

import csv
import io
import logging
import math
import threading
import zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional, Sequence

import requests

from wolf.models import Candle

log = logging.getLogger("wolf.binance_archive")

BASE_URL = "https://data.binance.vision/data"
DEFAULT_UM_SYMBOLS: tuple[str, ...] = (
    "BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT",
    "DOGEUSDT", "ADAUSDT", "AVAXUSDT", "LINKUSDT", "LTCUSDT",
    "DOTUSDT", "NEARUSDT", "ATOMUSDT", "UNIUSDT", "AAVEUSDT",
    "APTUSDT", "ARBUSDT", "OPUSDT", "SUIUSDT", "INJUSDT",
)
DEFAULT_MONTHS = 24
_HEADERS = {"User-Agent": "wolf/1.0"}


def _norm_ts_ms(raw: int) -> int:
    """Normalize epoch timestamps from seconds, ms, or microseconds to ms.

    Binance Vision switched spot kline archives to microsecond timestamps
    (16 digits) starting in January 2025.
    """
    if raw >= 10**14:
        return raw // 1000
    if 0 < raw < 10**10:
        return raw * 1000
    return raw


def recent_completed_months(
    n_months: int,
    now: Optional[datetime] = None,
) -> list[tuple[int, int]]:
    """Return ``[(YYYY, MM), ...]`` for the last ``n_months`` completed UTC months.

    Strictly prior to ``now``'s calendar month so partial in-progress monthly
    archives are never requested. Returned in chronological order.
    """
    count = max(0, int(n_months))
    if count == 0:
        return []
    ref = now or datetime.now(timezone.utc)
    if ref.tzinfo is None:
        ref = ref.replace(tzinfo=timezone.utc)
    year, month = ref.year, ref.month
    months: list[tuple[int, int]] = []
    for _ in range(count):
        month -= 1
        if month == 0:
            month = 12
            year -= 1
        months.append((year, month))
    months.reverse()
    return months


def klines_monthly_url(
    symbol: str,
    interval: str,
    year: int,
    month: int,
    market: str = "um",
    base_url: str = BASE_URL,
) -> str:
    """Build the Binance Vision monthly klines ZIP URL."""
    sym = symbol.strip().upper()
    root = base_url.rstrip("/")
    mkt = market.strip().lower()
    if mkt == "um":
        prefix = f"{root}/futures/um/monthly/klines"
    elif mkt == "spot":
        prefix = f"{root}/spot/monthly/klines"
    else:
        raise ValueError(f"Unsupported Binance archive market: {market!r}")
    return f"{prefix}/{sym}/{interval}/{sym}-{interval}-{year:04d}-{month:02d}.zip"


def funding_monthly_url(
    symbol: str,
    year: int,
    month: int,
    base_url: str = BASE_URL,
) -> str:
    """Build the Binance Vision monthly UM funding-rate ZIP URL."""
    sym = symbol.strip().upper()
    root = base_url.rstrip("/")
    return f"{root}/futures/um/monthly/fundingRate/{sym}/{sym}-fundingRate-{year:04d}-{month:02d}.zip"


def extract_first_csv(zip_bytes: bytes) -> str:
    """Safely extract and decode the first ``.csv`` entry from ZIP bytes."""
    if not zip_bytes:
        raise ValueError("empty ZIP payload")
    try:
        with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
            names = [n for n in zf.namelist() if n.lower().endswith(".csv") and not n.endswith("/")]
            if not names:
                raise ValueError("ZIP archive contains no CSV file")
            return zf.read(names[0]).decode("utf-8", errors="replace")
    except zipfile.BadZipFile as exc:
        raise ValueError(f"invalid ZIP archive: {exc}") from exc


def parse_klines_csv(text: str) -> list[Candle]:
    """Parse Binance Vision klines CSV text into ascending, deduped ``Candle``s."""
    if not text:
        return []
    by_time: dict[int, Candle] = {}
    reader = csv.reader(io.StringIO(text))
    for row in reader:
        if len(row) < 5:
            continue
        first = row[0].strip()
        if not first or not first.lstrip("-").isdigit():
            continue  # header or malformed row
        try:
            open_ms = _norm_ts_ms(int(first))
            o = float(row[1])
            h = float(row[2])
            l = float(row[3])
            c = float(row[4])
            vol = float(row[5]) if len(row) > 5 and row[5].strip() else 0.0
            trades = int(float(row[8])) if len(row) > 8 and row[8].strip() else 0
            taker_buy = float(row[9]) if len(row) > 9 and row[9].strip() else 0.0
        except (TypeError, ValueError):
            continue
        if not all(math.isfinite(x) for x in (o, h, l, c, vol, taker_buy)):
            continue
        if open_ms < 0 or c <= 0:
            continue
        by_time[open_ms] = Candle(
            time=open_ms,
            open=o,
            high=h,
            low=l,
            close=c,
            volume=vol,
            trades=trades,
            taker_buy_volume=taker_buy,
        )
    return [by_time[t] for t in sorted(by_time)]


def parse_funding_csv(text: str) -> list[tuple[int, float]]:
    """Parse Binance Vision fundingRate CSV into ascending ``(ts_ms, rate)`` rows."""
    if not text:
        return []
    by_time: dict[int, float] = {}
    reader = csv.reader(io.StringIO(text))
    for row in reader:
        if len(row) < 3:
            continue
        first = row[0].strip()
        if not first or not first.lstrip("-").isdigit():
            continue  # header row (calc_time,funding_interval_hours,last_funding_rate)
        try:
            ts_ms = _norm_ts_ms(int(first))
            rate = float(row[2])
        except (TypeError, ValueError):
            continue
        if ts_ms < 0 or not math.isfinite(rate):
            continue
        by_time[ts_ms] = rate
    return sorted(by_time.items(), key=lambda pair: pair[0])


def to_carry_inst_id(symbol: str) -> str:
    """Map canonical ``BTCUSDT`` to carrytest's ``BTC-USDT-SWAP`` key."""
    s = symbol.strip().upper().replace("/", "")
    if s.endswith("-USDT-SWAP"):
        return s
    if s.endswith("USDT"):
        return f"{s[:-4]}-USDT-SWAP"
    return f"{s}-USDT-SWAP"


class BinanceArchiveClient:
    """Fetches and optionally disk-caches monthly Binance Vision CSV archives."""

    def __init__(
        self,
        *,
        base_url: str = BASE_URL,
        timeout: float = 15.0,
        session: Optional[requests.Session] = None,
        cache_dir: Optional[Path] = None,
        max_workers: int = 8,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._timeout = float(timeout)
        self._session = session
        self._cache_dir = Path(cache_dir) if cache_dir is not None else None
        self._max_workers = max(1, int(max_workers))
        self._tls = threading.local()

    def _get_session(self, session: Optional[requests.Session] = None) -> requests.Session:
        if session is not None:
            return session
        if self._session is not None:
            return self._session
        sess = getattr(self._tls, "session", None)
        if sess is None:
            sess = requests.Session()
            self._tls.session = sess
        return sess

    def _cache_path(self, url: str) -> Optional[Path]:
        if self._cache_dir is None:
            return None
        name = url.rsplit("/", 1)[-1]
        if name.lower().endswith(".zip"):
            name = name[:-4] + ".csv"
        elif not name.lower().endswith(".csv"):
            name = name + ".csv"
        return self._cache_dir / name

    def _fetch_csv(
        self,
        url: str,
        session: Optional[requests.Session] = None,
    ) -> tuple[Optional[str], bool]:
        """Return ``(csv_text, blocked)`` for one monthly ZIP archive URL."""
        cpath = self._cache_path(url)
        if cpath is not None and cpath.exists():
            try:
                return cpath.read_text(encoding="utf-8"), False
            except OSError:
                log.debug("Binance archive cache read failed for %s", cpath, exc_info=True)

        sess = self._get_session(session)
        try:
            resp = sess.get(url, timeout=self._timeout, headers=_HEADERS)
        except requests.RequestException as exc:
            log.debug("Binance archive fetch error for %s: %s", url, exc)
            return None, False

        if resp.status_code == 404:
            return None, False  # coin not listed yet in this month
        if resp.status_code in (403, 429, 451):
            return None, True
        if resp.status_code != 200:
            log.debug("Binance archive HTTP %s for %s", resp.status_code, url)
            return None, False

        try:
            text = extract_first_csv(resp.content)
        except ValueError as exc:
            log.debug("Binance archive ZIP error for %s: %s", url, exc)
            return None, False

        if cpath is not None:
            try:
                cpath.parent.mkdir(parents=True, exist_ok=True)
                tmp = cpath.with_suffix(f".{threading.get_ident()}.tmp")
                tmp.write_text(text, encoding="utf-8")
                tmp.replace(cpath)
            except OSError:
                log.debug("Binance archive cache write failed for %s", cpath, exc_info=True)
        return text, False

    def fetch_klines(
        self,
        symbol: str,
        interval: str = "1d",
        months: int = DEFAULT_MONTHS,
        *,
        market: str = "um",
        now: Optional[datetime] = None,
    ) -> tuple[list[Candle], bool]:
        """Download and merge monthly klines across the last ``months`` completed months."""
        by_time: dict[int, Candle] = {}
        blocked = False
        for year, month in recent_completed_months(months, now=now):
            url = klines_monthly_url(
                symbol, interval, year, month, market=market, base_url=self._base_url
            )
            text, blk = self._fetch_csv(url)
            if blk:
                blocked = True
                break
            if not text:
                continue
            for candle in parse_klines_csv(text):
                by_time[candle.time] = candle
        return [by_time[t] for t in sorted(by_time)], blocked

    def fetch_funding(
        self,
        symbol: str,
        months: int = DEFAULT_MONTHS,
        *,
        now: Optional[datetime] = None,
    ) -> tuple[list[tuple[int, float]], bool]:
        """Download and merge monthly UM funding rates across completed months."""
        by_time: dict[int, float] = {}
        blocked = False
        for year, month in recent_completed_months(months, now=now):
            url = funding_monthly_url(symbol, year, month, base_url=self._base_url)
            text, blk = self._fetch_csv(url)
            if blk:
                blocked = True
                break
            if not text:
                continue
            for ts_ms, rate in parse_funding_csv(text):
                by_time[ts_ms] = rate
        return sorted(by_time.items(), key=lambda pair: pair[0]), blocked

    def _fetch_one_carry_symbol(
        self,
        symbol: str,
        months: int,
        now: Optional[datetime],
    ) -> tuple[str, list[tuple[int, float]], list[tuple[int, float]], bool]:
        candles, c_blk = self.fetch_klines(
            symbol, "1d", months=months, market="um", now=now
        )
        if c_blk:
            return symbol, [], [], True
        funding, f_blk = self.fetch_funding(symbol, months=months, now=now)
        if f_blk:
            return symbol, [], [], True
        closes = [(c.time, c.close) for c in candles if c.close > 0]
        return symbol, closes, funding, False

    def fetch_carry_dataset(
        self,
        symbols: Sequence[str] = DEFAULT_UM_SYMBOLS,
        months: int = DEFAULT_MONTHS,
        *,
        now: Optional[datetime] = None,
    ) -> dict:
        """Build a ``carrytest``-compatible dataset from Binance UM monthly archives."""
        sym_list = [s.strip().upper() for s in symbols if s and s.strip()]
        coins: dict[str, dict[str, list[tuple[int, float]]]] = {}
        rate_limited = False

        if self._session is not None or self._max_workers <= 1 or len(sym_list) <= 1:
            for sym in sym_list:
                _, closes, funding, blk = self._fetch_one_carry_symbol(sym, months, now)
                if blk:
                    rate_limited = True
                    break
                if len(closes) >= 30 and len(funding) >= 30:
                    coins[to_carry_inst_id(sym)] = {"candles": closes, "funding": funding}
        else:
            with ThreadPoolExecutor(max_workers=min(self._max_workers, len(sym_list))) as pool:
                futures = [
                    pool.submit(self._fetch_one_carry_symbol, sym, months, now)
                    for sym in sym_list
                ]
                for fut in futures:
                    sym, closes, funding, blk = fut.result()
                    if blk:
                        rate_limited = True
                    if len(closes) >= 30 and len(funding) >= 30:
                        coins[to_carry_inst_id(sym)] = {"candles": closes, "funding": funding}

        return {
            "meta": {
                "venue": "binance-archive",
                "months": int(months),
                "universe_count": len(sym_list),
                "fetched_coins": len(coins),
                "rate_limited": rate_limited,
                "requested_days": int(months) * 30,
                "fetched_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            },
            "coins": coins,
        }
