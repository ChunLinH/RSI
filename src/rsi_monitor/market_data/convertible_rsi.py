from collections import deque
from collections.abc import Callable, Collection, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from math import isfinite
from threading import Lock
from typing import Literal
from zoneinfo import ZoneInfo

from rsi_monitor.indicators.rsi import RsiCalculator
from rsi_monitor.market_data.base import MarketDataError, MarketQuote
from rsi_monitor.market_data.fund_quotes import fetch_fund_rows
from rsi_monitor.market_data.t0_funds import fetch_t0_fund_symbols
from rsi_monitor.market_data.tencent_china import TencentChinaMarketDataProvider


_TIMEZONE = ZoneInfo("Asia/Shanghai")
_HISTORY_WORKERS = 6
_MAX_PENDING_HISTORY = 24
_HISTORY_SIZE = 200
_MINUTE = timedelta(minutes=1)
_HISTORY_RETRY = timedelta(seconds=15)
_RSI = RsiCalculator(6)
MIN_T0_MARKET_CAP = 2_000_000_000
MIN_T0_AMPLITUDE = 5.0


@dataclass(frozen=True)
class ConvertibleRsiEntry:
    symbol: str
    name: str
    rsi: float
    timestamp: datetime
    market_cap: float
    amplitude: float


@dataclass(frozen=True)
class ConvertibleRsiSnapshot:
    entry: ConvertibleRsiEntry | None
    status: Literal["loading", "ready", "stale", "closed"]
    timestamp: datetime | None = None
    scanned_count: int = 0
    total_count: int = 0


@dataclass(frozen=True)
class _Quote:
    symbol: str
    name: str
    price: float
    timestamp: datetime
    market_cap: float
    amplitude: float


@dataclass
class _Minutes:
    completed: deque[float]
    live: _Quote

    def update(self, quote: _Quote) -> bool:
        if quote.timestamp < self.live.timestamp:
            return True
        distance = _active_end(quote.timestamp) - _active_end(self.live.timestamp)
        if distance > _MINUTE:
            return False
        if distance == _MINUTE:
            self.completed.append(self.live.price)
        self.live = quote
        return True


def _minute_start(timestamp: datetime) -> datetime:
    return timestamp.replace(second=0, microsecond=0)


def _active_end(timestamp: datetime) -> datetime:
    minute = _minute_start(timestamp)
    # Tencent labels one-minute candles by the ending minute.
    if minute.time() in {time(11, 30), time(15)}:
        return minute
    return minute + _MINUTE


def _market_open(now: datetime) -> bool:
    minute = _minute_start(now).time()
    return now.weekday() < 5 and (
        time(9, 30) <= minute <= time(11, 30) or time(13) <= minute <= time(15)
    )


def _number(value: object) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return 0.0
    return number if isfinite(number) else 0.0


def _fresh_quotes(rows: list[dict], now: datetime, funds: frozenset[str]) -> list[_Quote]:
    quotes = []
    for row in rows:
        market_code = row["symbol"]
        if market_code not in funds or row.get("quotedate") != now.date().isoformat():
            continue
        name = str(row.get("name") or "").strip()
        price = _number(row.get("trade"))
        if not name or price <= 0 or _number(row.get("amount")) <= 0:
            continue
        try:
            quote_time = time.fromisoformat(row["ticktime"])
        except (KeyError, TypeError, ValueError):
            continue
        timestamp = datetime.combine(now.date(), quote_time, _TIMEZONE)
        if -3 <= (now - timestamp).total_seconds() <= 20 and _market_open(timestamp):
            quotes.append(_Quote(
                market_code[2:], name, price, timestamp,
                _number(row.get("market_cap")), _number(row.get("amplitude")),
            ))
    return quotes


def _seed_minutes(quotes: Sequence[MarketQuote], current: _Quote) -> _Minutes | None:
    active_end = _active_end(current.timestamp)
    closes = {
        bar.timestamp: bar.price
        for bar in quotes
        if not bar.is_stale and bar.timestamp < active_end and isfinite(bar.price) and bar.price > 0
    }
    times = sorted(closes)
    if len(times) < _RSI.period:
        return None
    latest = times[-1]
    recent = active_end - latest <= 2 * _MINUTE
    if active_end.time() == time(9, 31):
        recent |= latest.date() < active_end.date() and latest.time() >= time(14, 59)
    elif active_end.time() == time(13, 1):
        recent |= latest.date() == active_end.date() and latest.time() >= time(11, 29)
    if not recent:
        return None
    return _Minutes(deque((closes[key] for key in times), maxlen=_HISTORY_SIZE - 1), current)


class T0RsiScanner:
    """Rank volatile, non-bond Shanghai/Shenzhen same-day-tradable funds."""

    def __init__(
        self,
        timeout_seconds: float = 3.0,
        *,
        fetch_fund_symbols: Callable[[float], frozenset[str]] = fetch_t0_fund_symbols,
        fetch_funds: Callable[[Collection[str], float], list[dict]] = fetch_fund_rows,
        fetch_history: Callable[[str], Sequence[MarketQuote]] | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(_TIMEZONE),
    ) -> None:
        self._timeout_seconds = timeout_seconds
        self._fetch_fund_symbols = fetch_fund_symbols
        self._fetch_funds = fetch_funds
        self._fund_symbols: frozenset[str] = frozenset()
        self._fund_list_date: date | None = None
        self._fetch_history = fetch_history or self._load_history
        self._clock = clock
        self._pool = ThreadPoolExecutor(max_workers=_HISTORY_WORKERS)
        self._pool_lock = Lock()
        self._closed = False
        self._series: dict[str, _Minutes] = {}
        self._pending: dict[str, Future[Sequence[MarketQuote]]] = {}
        self._retry_at: dict[str, datetime] = {}
        self._insufficient_history: set[str] = set()
        self._last_ready: datetime | None = None

    def fetch(self) -> ConvertibleRsiSnapshot:
        now = self._clock()
        if self._closed or not _market_open(now):
            return ConvertibleRsiSnapshot(None, "closed")
        try:
            if self._fund_list_date != now.date():
                self._fund_symbols = self._fetch_fund_symbols(self._timeout_seconds)
                if not self._fund_symbols:
                    raise MarketDataError("未取得 T+0 基金名单")
                self._fund_list_date = now.date()
            fund_rows = self._fetch_funds(self._fund_symbols, self._timeout_seconds)
            now = self._clock()
            fresh = _fresh_quotes(fund_rows, now, self._fund_symbols)
        except (MarketDataError, OSError, ValueError):
            return ConvertibleRsiSnapshot(None, "stale", self._last_ready)
        if not fresh:
            return ConvertibleRsiSnapshot(None, "stale", self._last_ready)

        quotes = [
            quote for quote in fresh
            if quote.market_cap > MIN_T0_MARKET_CAP and quote.amplitude > MIN_T0_AMPLITUDE
        ]
        by_symbol = {quote.symbol: quote for quote in quotes}
        self._collect_history(by_symbol, now)
        missing = []
        blocking = 0
        scanned = 0
        candidates = []
        for quote in quotes:
            minute = self._series.get(quote.symbol)
            if minute is None or not minute.update(quote):
                missing.append(quote.symbol)
                blocking += quote.symbol not in self._insufficient_history
                continue
            rsi = _RSI.calculate([*minute.completed, minute.live.price])
            if rsi is None:
                missing.append(quote.symbol)
                blocking += 1
                continue
            scanned += 1
            if rsi < 10:
                candidates.append(ConvertibleRsiEntry(
                    quote.symbol, minute.live.name, rsi, minute.live.timestamp,
                    quote.market_cap, quote.amplitude,
                ))

        timestamp = max(quote.timestamp for quote in fresh)
        if missing:
            self._queue_history(missing, now)
        if blocking:
            return ConvertibleRsiSnapshot(None, "loading", timestamp, scanned, len(quotes))
        entry = min(candidates, key=lambda value: (value.rsi, value.symbol), default=None)
        self._last_ready = timestamp
        return ConvertibleRsiSnapshot(entry, "ready", timestamp, scanned, len(quotes))

    def close(self) -> None:
        with self._pool_lock:
            self._closed = True
            self._pool.shutdown(wait=False, cancel_futures=True)

    def _load_history(self, symbol: str) -> Sequence[MarketQuote]:
        provider = TencentChinaMarketDataProvider(symbol, self._timeout_seconds, 1, 0, interval="1min")
        return provider.fetch_recent_quotes(_HISTORY_SIZE)

    def _collect_history(self, quotes: dict[str, _Quote], now: datetime) -> None:
        for symbol, future in tuple(self._pending.items()):
            if not future.done():
                continue
            del self._pending[symbol]
            quote = quotes.get(symbol)
            if quote is None or future.cancelled():
                continue
            try:
                history = future.result()
                seed = _seed_minutes(history, quote)
                if seed is None and len(history) < _RSI.period + 1 and not any(item.is_stale for item in history):
                    self._insufficient_history.add(symbol)
            except (MarketDataError, OSError, ValueError):
                seed = None
            if seed is None:
                self._retry_at[symbol] = now + _HISTORY_RETRY
            else:
                self._series[symbol] = seed
                self._retry_at.pop(symbol, None)
                self._insufficient_history.discard(symbol)

    def _queue_history(self, symbols: list[str], now: datetime) -> None:
        with self._pool_lock:
            if self._closed:
                return
            for symbol in symbols:
                if len(self._pending) >= _MAX_PENDING_HISTORY:
                    break
                if symbol not in self._pending and self._retry_at.get(symbol, now) <= now:
                    self._pending[symbol] = self._pool.submit(self._fetch_history, symbol)
