from bisect import bisect_right
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, replace
from datetime import date, datetime
import json
from itertools import accumulate
from math import isfinite
from pathlib import Path
from threading import Lock
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

from rsi_monitor.market_data.base import MarketDataError
from rsi_monitor.market_data.limit_counts import fetch_limit_counts, fetch_market_overview
from rsi_monitor.market_data.market_average import fetch_market_average
from rsi_monitor.market_data.tencent_china import (
    TencentChinaMarketDataProvider,
    fetch_exchange_turnover,
)


@dataclass(frozen=True)
class MarketBreadth:
    name: str
    up_count: int | None
    down_count: int | None
    flat_count: int | None
    change_percent: float | None
    timestamp: datetime | None = None
    turnover_amount: float | None = None
    previous_same_time_amount: float | None = None
    limit_up_count: int | None = None
    limit_down_count: int | None = None
    limit_timestamp: datetime | None = None
    limit_error: str | None = None
    average_change_percent: float | None = None
    average_stock_count: int | None = None
    average_timestamp: datetime | None = None
    average_error: str | None = None
    turnover_timestamp: datetime | None = None
    quote_error: str | None = None
    quote_source: str = "东方财富"


class EastmoneyMarketBreadthProvider:
    """获取沪深京涨跌家数，以及可精确同比的沪深成交额。"""

    _URL = (
        "https://push2.eastmoney.com/api/qt/ulist.np/get?"
        "fltt=2&invt=2&fields=f6,f12,f14,f3,f104,f105,f106,f124&"
        "secids=47.800000,47.800004"
    )
    _FALLBACK_URL = _URL.replace("push2.eastmoney.com", "push2delay.eastmoney.com")
    _MIRROR_URL = _URL.replace("push2.eastmoney.com", "82.push2.eastmoney.com")
    _INDICATOR_INTERVAL_SECONDS = 15.0
    _SESSION_MINUTES = (
        *range(9 * 60 + 30, 11 * 60 + 31),
        *range(13 * 60, 15 * 60 + 1),
    )

    def __init__(
        self,
        timeout_seconds: float,
        max_retries: int,
        retry_delay_seconds: float,
        cache_directory: Path | None = None,
    ) -> None:
        self._timeout_seconds = timeout_seconds
        self._max_retries = max_retries
        self._retry_delay_seconds = retry_delay_seconds
        self._timezone = ZoneInfo("Asia/Shanghai")
        comparison_timeout = min(timeout_seconds, 3.0)
        self._exchange_index_providers = tuple(
            TencentChinaMarketDataProvider(
                symbol,
                comparison_timeout,
                1,
                0,
            )
            for symbol in ("000001", "399001")
        )
        self._comparison_cache_date: date | None = None
        self._comparison_cache_amounts: tuple[float, ...] = ()
        self._breadth_cache_path = (
            None
            if cache_directory is None
            else cache_directory / "market_breadth.json"
        )
        self._last_breadth = self._load_cached_breadth()
        self._indicator_lock = Lock()
        self._indicator_executor: ThreadPoolExecutor | None = None
        self._indicator_future: Future[MarketBreadth] | None = None
        self._next_indicator_update = 0.0
        self._closed = False

    def fetch_all_a(self) -> MarketBreadth:
        breadth = self._fetch_quote(self._max_retries)
        if breadth.quote_error:
            return breadth
        return self._remember_breadth(self._fetch_indicators(breadth, self._last_breadth))

    def fetch_live(self) -> MarketBreadth:
        """Return the core quote without waiting for the supplemental feeds."""
        quote = self._fetch_quote(1)
        if quote.quote_error:
            return quote
        with self._indicator_lock:
            indicators = None
            if self._indicator_future is not None and self._indicator_future.done():
                future, self._indicator_future = self._indicator_future, None
                if not future.cancelled() and future.exception() is None:
                    indicators = future.result()

            breadth = self._merge_indicators(quote, self._last_breadth, indicators)
            now = time.monotonic()
            if not self._closed and self._indicator_future is None and now >= self._next_indicator_update:
                if self._indicator_executor is None:
                    self._indicator_executor = ThreadPoolExecutor(max_workers=1)
                self._indicator_future = self._indicator_executor.submit(
                    self._fetch_indicators, quote, breadth
                )
                self._next_indicator_update = now + self._INDICATOR_INTERVAL_SECONDS
        return self._remember_breadth(breadth)

    def close(self) -> None:
        with self._indicator_lock:
            self._closed = True
            executor, self._indicator_executor = self._indicator_executor, None
        if executor is not None:
            executor.shutdown(wait=False, cancel_futures=True)

    def _fetch_quote(self, max_attempts: int) -> MarketBreadth:
        last_error: Exception | None = None
        for attempt in range(1, max_attempts + 1):
            try:
                return self._fetch_all_a_once()
            except (
                HTTPError,
                URLError,
                OSError,
                TimeoutError,
                UnicodeDecodeError,
                json.JSONDecodeError,
                MarketDataError,
            ) as error:
                last_error = error
                if attempt < max_attempts:
                    time.sleep(self._retry_delay_seconds)
        if self._last_breadth is not None:
            error = f"市场行情更新失败：{last_error}"
            return replace(self._last_breadth, quote_error=error, limit_error=error, average_error=error)
        raise MarketDataError(f"获取全 A 涨跌家数失败：{last_error}") from last_error

    def _remember_breadth(self, breadth: MarketBreadth) -> MarketBreadth:
        if breadth != self._last_breadth:
            self._last_breadth = breadth
            self._save_cached_breadth(breadth)
        return breadth

    def _fetch_indicators(self, quote: MarketBreadth, previous: MarketBreadth | None) -> MarketBreadth:
        if quote.limit_timestamp is None:
            quote = self._with_limit_counts(quote, previous)
        return self._with_market_average(quote, previous)

    @staticmethod
    def _merge_indicators(
        quote: MarketBreadth, previous: MarketBreadth | None, updated: MarketBreadth | None,
    ) -> MarketBreadth:
        if quote.timestamp is None:
            return quote
        session = quote.timestamp.date()
        same_session = [
            snapshot for snapshot in (updated, previous)
            if snapshot is not None and snapshot.timestamp is not None
            and snapshot.timestamp.date() == session
        ]
        average = same_session[0] if same_session else quote
        limits = max(
            (snapshot for snapshot in (quote, *same_session)
             if snapshot.limit_timestamp is not None and snapshot.limit_timestamp.date() == session),
            key=lambda snapshot: snapshot.limit_timestamp,
            default=quote,
        )
        limit_error = limits.limit_error if limits.limit_timestamp is not None else average.limit_error
        return replace(
            quote,
            limit_up_count=limits.limit_up_count,
            limit_down_count=limits.limit_down_count,
            limit_timestamp=limits.limit_timestamp,
            limit_error=limit_error,
            average_change_percent=average.average_change_percent,
            average_stock_count=average.average_stock_count,
            average_timestamp=average.average_timestamp,
            average_error=average.average_error,
        )

    def _load_cached_breadth(self) -> MarketBreadth | None:
        if self._breadth_cache_path is None or not self._breadth_cache_path.exists():
            return None
        try:
            payload = json.loads(self._breadth_cache_path.read_text(encoding="utf-8"))
            timestamp = payload.get("timestamp")
            limit_timestamp = payload.get("limit_timestamp")
            average_timestamp = payload.get("average_timestamp")
            turnover_timestamp = payload.get("turnover_timestamp")
            return MarketBreadth(
                name=str(payload.get("name") or "沪深京全A"),
                up_count=self._optional_int(payload.get("up_count")),
                down_count=self._optional_int(payload.get("down_count")),
                flat_count=self._optional_int(payload.get("flat_count")),
                change_percent=self._optional_float(payload.get("change_percent")),
                timestamp=(
                    None if timestamp is None else datetime.fromisoformat(str(timestamp))
                ),
                turnover_amount=self._optional_float(payload.get("turnover_amount")),
                previous_same_time_amount=self._optional_float(
                    payload.get("previous_same_time_amount")
                ),
                limit_up_count=self._optional_int(payload.get("limit_up_count")),
                limit_down_count=self._optional_int(payload.get("limit_down_count")),
                limit_timestamp=None if limit_timestamp is None else datetime.fromisoformat(str(limit_timestamp)),
                limit_error="缓存数据，等待更新" if limit_timestamp is not None else None,
                # Older caches only have the index change; never label it as an average.
                average_change_percent=self._optional_float(payload.get("average_change_percent")),
                average_stock_count=self._optional_int(payload.get("average_stock_count")),
                average_timestamp=None if average_timestamp is None else datetime.fromisoformat(str(average_timestamp)),
                average_error="缓存数据，等待更新" if average_timestamp is not None else None,
                turnover_timestamp=(None if turnover_timestamp is None
                                    else datetime.fromisoformat(str(turnover_timestamp))),
                quote_error="缓存数据，等待更新",
                quote_source=str(payload.get("quote_source") or "东方财富"),
            )
        except (AttributeError, OSError, TypeError, ValueError, json.JSONDecodeError):
            return None

    def _save_cached_breadth(self, breadth: MarketBreadth) -> None:
        if self._breadth_cache_path is None:
            return
        payload = {
            "name": breadth.name,
            "up_count": breadth.up_count,
            "down_count": breadth.down_count,
            "flat_count": breadth.flat_count,
            "change_percent": breadth.change_percent,
            "average_change_percent": breadth.average_change_percent,
            "average_stock_count": breadth.average_stock_count,
            "average_timestamp": None if breadth.average_timestamp is None else breadth.average_timestamp.isoformat(),
            "timestamp": None if breadth.timestamp is None else breadth.timestamp.isoformat(),
            "turnover_amount": breadth.turnover_amount,
            "turnover_timestamp": None if breadth.turnover_timestamp is None else breadth.turnover_timestamp.isoformat(),
            "quote_source": breadth.quote_source,
            "previous_same_time_amount": breadth.previous_same_time_amount,
            "limit_up_count": breadth.limit_up_count,
            "limit_down_count": breadth.limit_down_count,
            "limit_timestamp": None if breadth.limit_timestamp is None else breadth.limit_timestamp.isoformat(),
        }
        try:
            self._breadth_cache_path.parent.mkdir(parents=True, exist_ok=True)
            temporary_path = self._breadth_cache_path.with_suffix(".tmp")
            temporary_path.write_text(
                json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
                encoding="utf-8",
            )
            temporary_path.replace(self._breadth_cache_path)
        except OSError:
            return

    def _with_limit_counts(
        self, breadth: MarketBreadth, previous: MarketBreadth | None,
    ) -> MarketBreadth:
        try:
            limits = fetch_limit_counts(self._timeout_seconds, breadth.timestamp)
            return replace(breadth, limit_up_count=limits.up_count,
                           limit_down_count=limits.down_count, limit_timestamp=limits.timestamp)
        except (HTTPError, URLError, OSError, TimeoutError, UnicodeDecodeError,
                json.JSONDecodeError, MarketDataError) as error:
            return replace(breadth,
                           limit_up_count=None if previous is None else previous.limit_up_count,
                           limit_down_count=None if previous is None else previous.limit_down_count,
                           limit_timestamp=None if previous is None else previous.limit_timestamp,
                           limit_error=f"涨跌停更新失败：{error}")

    def _with_market_average(
        self, breadth: MarketBreadth, previous: MarketBreadth | None,
    ) -> MarketBreadth:
        try:
            average = fetch_market_average(self._timeout_seconds, breadth.timestamp)
            return replace(breadth, average_change_percent=average.change_percent,
                           average_stock_count=average.stock_count, average_timestamp=average.timestamp)
        except (HTTPError, URLError, OSError, TimeoutError, UnicodeDecodeError,
                json.JSONDecodeError, MarketDataError) as error:
            if (previous is not None and (previous.average_timestamp is None or breadth.timestamp is None
                    or previous.average_timestamp.date() != breadth.timestamp.date())):
                previous = None
            return replace(breadth,
                           average_change_percent=None if previous is None else previous.average_change_percent,
                           average_stock_count=None if previous is None else previous.average_stock_count,
                           average_timestamp=None if previous is None else previous.average_timestamp,
                           average_error=f"平均涨跌幅更新失败：{error}")

    def _fetch_all_a_once(self) -> MarketBreadth:
        last_error: Exception | None = None
        for url, description in (
            (self._URL, "全 A 涨跌家数"),
            (self._FALLBACK_URL, "全 A 涨跌家数备用"),
            (self._MIRROR_URL, "全 A 涨跌家数镜像"),
        ):
            try:
                payload = self._request_json(url, description)
                if payload.get("rc") != 0:
                    raise MarketDataError(
                        str(payload.get("rt") or "全 A 涨跌家数接口返回错误")
                    )
                breadth = self._parse_breadth_payload(payload)
                self._validate_quote_times(breadth, self._now())
                break
            except (
                HTTPError,
                URLError,
                OSError,
                TimeoutError,
                UnicodeDecodeError,
                json.JSONDecodeError,
                MarketDataError,
            ) as error:
                last_error = error
        else:
            try:
                breadth = self._fetch_backup_quote()
                self._validate_quote_times(breadth, self._now())
            except (OSError, UnicodeDecodeError, json.JSONDecodeError, MarketDataError) as error:
                raise MarketDataError(f"东方财富：{last_error}；备用行情：{error}") from error
        return replace(breadth, previous_same_time_amount=(
            self._fetch_previous_same_time_amount(breadth.turnover_timestamp)
        ))

    def _fetch_backup_quote(self) -> MarketBreadth:
        amount, timestamp = fetch_exchange_turnover(self._timeout_seconds)
        overview = fetch_market_overview(self._timeout_seconds, timestamp)
        return MarketBreadth(
            name="沪深京全A",
            up_count=overview.rise_count,
            down_count=overview.fall_count,
            flat_count=overview.flat_count,
            change_percent=None,
            timestamp=overview.limits.timestamp,
            turnover_amount=amount,
            turnover_timestamp=timestamp,
            limit_up_count=overview.limits.up_count,
            limit_down_count=overview.limits.down_count,
            limit_timestamp=overview.limits.timestamp,
            quote_source="财联社（涨跌家数）、腾讯行情（沪深成交额）",
        )

    def _parse_breadth_payload(self, payload: dict) -> MarketBreadth:
        try:
            items = {
                str(item["f12"]): item
                for item in payload["data"]["diff"]
            }
            breadth_item = items["800004"]
            turnover_item = items["800000"]
            timestamp = self._timestamp_from_epoch(breadth_item.get("f124"))
            turnover_amount = self._optional_float(turnover_item.get("f6"))
            return MarketBreadth(
                name="沪深京全A",
                up_count=int(breadth_item["f104"]),
                down_count=int(breadth_item["f105"]),
                flat_count=int(breadth_item["f106"]),
                change_percent=self._optional_float(breadth_item.get("f3")),
                timestamp=timestamp,
                turnover_amount=turnover_amount,
                turnover_timestamp=self._timestamp_from_epoch(turnover_item.get("f124")),
            )
        except (KeyError, IndexError, TypeError, ValueError) as error:
            raise MarketDataError("全 A 涨跌家数格式无效") from error

    def _now(self) -> datetime:
        return datetime.now(self._timezone)

    def _validate_quote_times(self, breadth: MarketBreadth, now: datetime) -> None:
        minute = (now.hour, now.minute)
        trading = now.weekday() < 5 and ((9, 30) <= minute < (11, 30) or (13, 0) <= minute < (15, 0))
        previous = self._last_breadth
        if previous is not None and previous.quote_source != breadth.quote_source:
            previous = None  # CLS timestamps represent the end of the current minute.
        for timestamp, last_timestamp, label in (
            (breadth.timestamp, previous.timestamp if previous else None, "涨跌家数"),
            (breadth.turnover_timestamp, previous.turnover_timestamp if previous else None, "成交额"),
        ):
            if timestamp is None:
                raise MarketDataError(f"{label}缺少行情时间")
            age = (now - timestamp).total_seconds()
            if age < -60 or (last_timestamp is not None and timestamp < last_timestamp):
                raise MarketDataError(f"{label}行情时间异常")
            if trading and age > 60:
                raise MarketDataError(f"{label}行情已超过1分钟未更新")

    def _fetch_previous_same_time_amount(
        self, current_timestamp: datetime | None
    ) -> float | None:
        if current_timestamp is None:
            return None
        current_minute = current_timestamp.hour * 60 + current_timestamp.minute
        minute_count = bisect_right(self._SESSION_MINUTES, current_minute)
        if minute_count == 0:
            return None
        current_date = current_timestamp.date()
        if current_date != self._comparison_cache_date:
            amounts = self._fetch_previous_session_amounts(current_date)
            if not amounts:
                return None
            self._comparison_cache_amounts = amounts
            self._comparison_cache_date = current_date
        return self._comparison_cache_amounts[minute_count - 1]

    def _fetch_previous_session_amounts(self, current_date: date) -> tuple[float, ...]:
        totals = [0.0] * len(self._SESSION_MINUTES)
        common_previous_date = None
        try:
            for provider in self._exchange_index_providers:
                series = provider.fetch_chart_series("five_day", 2_000)
                dates = {bar.timestamp.date() for bar in series.bars}
                previous_date = max(
                    (day for day in dates if day < current_date), default=None
                )
                if current_date not in dates or previous_date is None:
                    return ()
                if common_previous_date is not None and previous_date != common_previous_date:
                    return ()
                common_previous_date = previous_date
                previous_bars = [
                    bar
                    for bar in series.bars
                    if bar.timestamp.date() == previous_date
                ]
                minutes = tuple(
                    bar.timestamp.hour * 60 + bar.timestamp.minute
                    for bar in previous_bars
                )
                if minutes != self._SESSION_MINUTES:
                    return ()
                for index, bar in enumerate(previous_bars):
                    amount = bar.amount
                    if amount is None or not isfinite(amount) or amount < 0:
                        return ()
                    totals[index] += amount
        except (HTTPError, URLError, OSError, TimeoutError, MarketDataError):
            return ()
        return tuple(accumulate(totals))

    def _request_json(self, url: str, description: str) -> dict:
        request = Request(
            url,
            headers={
                "User-Agent": "Mozilla/5.0",
                "Referer": "https://quote.eastmoney.com/",
            },
        )
        with urlopen(request, timeout=min(self._timeout_seconds, 3.0)) as response:
            if not 200 <= response.status < 300:
                raise MarketDataError(f"{description}接口 HTTP 状态码：{response.status}")
            return json.loads(response.read().decode("utf-8"))

    def _timestamp_from_epoch(self, value: object) -> datetime | None:
        try:
            timestamp = int(value)
        except (TypeError, ValueError):
            return None
        if timestamp <= 0:
            return None
        return datetime.fromtimestamp(timestamp, self._timezone)

    @staticmethod
    def _optional_float(value: object) -> float | None:
        try:
            result = float(value)
            return result if isfinite(result) else None
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _optional_int(value: object) -> int | None:
        try:
            return int(value)
        except (TypeError, ValueError):
            return None
