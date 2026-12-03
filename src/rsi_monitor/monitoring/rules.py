from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import time, timedelta
from math import isfinite
from statistics import fmean, pstdev

from rsi_monitor.indicators.nine_turn import calculate_nine_turn_series
from rsi_monitor.indicators.series import (
    _ema,
    calculate_kdj_series,
    calculate_macd_series,
    calculate_rsi_series,
)
from rsi_monitor.market_data.base import MarketBar, MarketQuote


@dataclass(frozen=True)
class FieldSpec:
    key: str
    label: str
    unit: str = ""
    minimum: float | None = None
    maximum: float | None = None


@dataclass(frozen=True)
class EventSpec:
    key: str
    label: str
    description: str = ""


BAR_PERIODS = ("1m", "5m", "15m", "30m", "60m", "day", "week", "month")
QUOTE_PERIOD = ("quote",)
OBV_WINDOW = 120
OPERATORS = {
    "gt": "高于",
    "lt": "低于",
    "cross_up": "上穿数值",
    "cross_down": "下穿数值",
    "enter": "进入区间",
    "leave": "离开区间",
}


@dataclass(frozen=True)
class IndicatorSpec:
    category: str
    label: str
    fields: tuple[FieldSpec, ...]
    events: tuple[EventSpec, ...] = ()
    periods: tuple[str, ...] = BAR_PERIODS


def _percent(key: str, label: str) -> FieldSpec:
    return FieldSpec(key, label, "%")


def _price(key: str, label: str) -> FieldSpec:
    return FieldSpec(key, label, "元", 0)


def _oscillator(key: str, label: str) -> FieldSpec:
    return FieldSpec(key, label, "", 0, 100)


def _pair(up: str, down: str) -> tuple[EventSpec, EventSpec]:
    return EventSpec("cross_up", up), EventSpec("cross_down", down)


CATALOG: dict[str, IndicatorSpec] = {
    "rsi": IndicatorSpec("动量", "RSI(6)", (_oscillator("rsi", "RSI(6)"),)),
    "kdj": IndicatorSpec(
        "动量", "KDJ", (_oscillator("k", "K"), _oscillator("d", "D"), FieldSpec("j", "J")),
        _pair("金叉（K 上穿 D）", "死叉（K 下穿 D）"),
    ),
    "wr": IndicatorSpec("动量", "WR", (_oscillator("wr", "WR"),)),
    "cci": IndicatorSpec("动量", "CCI", (FieldSpec("cci", "CCI"),)),
    "roc": IndicatorSpec("动量", "ROC", (_percent("roc", "ROC"),)),
    "mtm": IndicatorSpec("动量", "MTM", (FieldSpec("mtm", "MTM", "元"),)),
    "macd": IndicatorSpec(
        "趋势", "MACD", (FieldSpec("dif", "DIF"), FieldSpec("dea", "DEA"), FieldSpec("hist", "MACD 柱")),
        (
            EventSpec("hist_up", "MACD 柱上穿零轴", "金叉 · DIF 上穿 DEA"),
            EventSpec("hist_down", "MACD 柱下穿零轴", "死叉 · DIF 下穿 DEA"),
            EventSpec("dif_up", "DIF 上穿零轴", "DIF 由负转正"),
            EventSpec("dif_down", "DIF 下穿零轴", "DIF 由正转负"),
        ),
    ),
    "ma": IndicatorSpec(
        "趋势", "MA 均线",
        tuple(_price(f"ma{n}", f"MA{n}") for n in (5, 10, 20, 60))
        + (_percent("bias5", "相对 MA5 乖离"), _percent("bias10", "相对 MA10 乖离")),
        (
            EventSpec("ma5_up", "价格上穿 MA5"), EventSpec("ma5_down", "价格下穿 MA5"),
            EventSpec("ma10_up", "价格上穿 MA10"), EventSpec("ma10_down", "价格下穿 MA10"),
            EventSpec("cross_up", "MA5 / MA10 金叉"), EventSpec("cross_down", "MA5 / MA10 死叉"),
        ), ("day",),
    ),
    "ema": IndicatorSpec(
        "趋势", "EMA 指数均线",
        tuple(_price(f"ema{n}", f"EMA{n}") for n in (5, 10, 20, 60)),
        _pair("EMA5 / EMA10 金叉", "EMA5 / EMA10 死叉"),
    ),
    "dmi": IndicatorSpec(
        "趋势", "DMI", (_oscillator("plus", "+DI"), _oscillator("minus", "−DI"), _oscillator("adx", "ADX")),
        _pair("金叉（+DI 上穿 −DI）", "死叉（+DI 下穿 −DI）"),
    ),
    "bias": IndicatorSpec("趋势", "BIAS 乖离率", tuple(_percent(f"bias{n}", f"BIAS{n}") for n in (6, 12, 24))),
    "sar": IndicatorSpec("趋势", "SAR", (_price("sar", "SAR"),), _pair("价格上穿 SAR", "价格下穿 SAR")),
    "boll": IndicatorSpec(
        "波动", "BOLL 布林带",
        (_price("upper", "上轨"), _price("middle", "中轨"), FieldSpec("lower", "下轨", "元"), _percent("width", "带宽")),
        _pair("价格上穿上轨", "价格下穿下轨"),
    ),
    "atr": IndicatorSpec(
        "波动", "ATR", (_price("atr", "ATR"), FieldSpec("atr_percent", "ATR%", "%", 0)),
    ),
    "range": IndicatorSpec(
        "波动", "区间高低", (_price("highest", "前 20 根高点"), _price("lowest", "前 20 根低点")),
        (EventSpec("high", "创 20 根新高"), EventSpec("low", "创 20 根新低")),
    ),
    "volume": IndicatorSpec(
        "量价", "成交量", (FieldSpec("volume", "成交量", "手", 0),), periods=(*BAR_PERIODS, "quote"),
    ),
    "amount": IndicatorSpec(
        "量价", "成交额", (FieldSpec("amount", "成交额", "万元", 0),),
        periods=("day", "week", "month", "quote"),
    ),
    "volume_ratio": IndicatorSpec(
        "量价", "量比", (FieldSpec("ratio", "量比", "倍", 0),), periods=QUOTE_PERIOD,
    ),
    "turnover": IndicatorSpec(
        "量价", "换手率", (FieldSpec("turnover", "换手率", "%", 0),),
        periods=("day", "week", "month", "quote"),
    ),
    "vwap": IndicatorSpec(
        "量价", "分时均价（VWAP）", (_price("vwap", "分时均价"), _percent("bias", "价格偏离均价")),
        _pair("价格上穿分时均价", "价格下穿分时均价"), QUOTE_PERIOD,
    ),
    "obv": IndicatorSpec("量价", "OBV", (FieldSpec("obv", f"OBV（近 {OBV_WINDOW} 根）", "手"),)),
    "mfi": IndicatorSpec("量价", "MFI", (_oscillator("mfi", "MFI"),)),
    "price": IndicatorSpec("行情与事件", "现价", (_price("price", "现价"),), periods=QUOTE_PERIOD),
    "change": IndicatorSpec("行情与事件", "当日涨跌幅", (_percent("change", "当日涨跌幅"),), periods=QUOTE_PERIOD),
    "speed_3m": IndicatorSpec("行情与事件", "3 分钟涨速", (_percent("speed", "3 分钟涨速"),), periods=QUOTE_PERIOD),
    "amplitude": IndicatorSpec(
        "行情与事件", "日内振幅", (FieldSpec("amplitude", "日内振幅", "%", 0),), periods=QUOTE_PERIOD,
    ),
    "market_cap": IndicatorSpec(
        "行情与事件", "总市值", (FieldSpec("cap", "总市值", "亿元", 0),), periods=QUOTE_PERIOD,
    ),
    "pe": IndicatorSpec("行情与事件", "市盈率（PE）", (FieldSpec("pe", "市盈率", "倍"),), periods=QUOTE_PERIOD),
    "pb": IndicatorSpec("行情与事件", "市净率（PB）", (FieldSpec("pb", "市净率", "倍"),), periods=QUOTE_PERIOD),
    "nine_turn": IndicatorSpec(
        "行情与事件", "九转信号",
        (FieldSpec("up_count", "上涨计数", "", 0, 9), FieldSpec("down_count", "下跌计数", "", 0, 9)),
        (EventSpec("up_complete", "上涨九转完成"), EventSpec("down_complete", "下跌九转完成")),
    ),
    "limit": IndicatorSpec(
        "行情与事件", "涨停 / 跌停", (),
        (EventSpec("up", "触及涨停"), EventSpec("down", "触及跌停")), QUOTE_PERIOD,
    ),
}


@dataclass(frozen=True)
class RuleCondition:
    field: str
    operator: str
    values: tuple[float, ...] = ()


@dataclass(frozen=True)
class WatchRule:
    id: str
    indicator: str
    period: str
    timing: str
    conditions: tuple[RuleCondition, ...]
    enabled: bool = True
    combination: str = "any"


def validate_rule(rule: WatchRule) -> None:
    spec = CATALOG.get(rule.indicator)
    if not rule.id or spec is None or rule.period not in spec.periods:
        raise ValueError("请选择有效的指标和周期")
    if rule.timing not in ("live", "close") or (rule.period == "quote" and rule.timing != "live"):
        raise ValueError("请选择有效的确认时机")
    if rule.combination not in ("any", "all") or not rule.conditions:
        raise ValueError("请添加至少一个提醒条件")
    fields = {field.key: field for field in spec.fields}
    events = {event.key for event in spec.events}
    for condition in rule.conditions:
        if condition.field == "event":
            if condition.operator not in events or condition.values:
                raise ValueError("请选用该指标支持的常用信号")
            continue
        field = fields.get(condition.field)
        if field is None or condition.operator not in OPERATORS:
            raise ValueError("请选择有效的字段和比较方式")
        interval = condition.operator in ("enter", "leave")
        values = condition.values
        if len(values) != (2 if interval else 1):
            raise ValueError("请填写完整的阈值")
        for value in values:
            if type(value) not in (float, int) or not isfinite(value):
                raise ValueError("请输入有效阈值")
            if field.minimum is not None and value < field.minimum:
                raise ValueError(f"{field.label} 不可低于 {field.minimum:g}")
            if field.maximum is not None and value > field.maximum:
                raise ValueError(f"{field.label} 不可高于 {field.maximum:g}")
        if interval and values[0] >= values[1]:
            raise ValueError("区间上限需大于下限")


def rule_to_dict(rule: WatchRule) -> dict:
    return {
        "id": rule.id, "indicator": rule.indicator, "period": rule.period,
        "timing": rule.timing, "enabled": rule.enabled, "combination": rule.combination,
        "conditions": [
            {"field": condition.field, "operator": condition.operator, "values": list(condition.values)}
            for condition in rule.conditions
        ],
    }


def rule_from_dict(data: Mapping) -> WatchRule:
    try:
        rule = WatchRule(
            id=data["id"], indicator=data["indicator"], period=data["period"], timing=data["timing"],
            conditions=tuple(
                RuleCondition(condition["field"], condition["operator"], tuple(condition.get("values", ())))
                for condition in data["conditions"]
            ),
            enabled=data.get("enabled", True), combination=data.get("combination", "any"),
        )
        if not isinstance(rule.id, str) or type(rule.enabled) is not bool:
            raise ValueError("盯盘规则格式无效")
        validate_rule(rule)
    except (TypeError, KeyError, AttributeError, OverflowError) as error:
        raise ValueError("盯盘规则格式无效") from error
    return rule


def _describe_condition(spec: IndicatorSpec, condition: RuleCondition) -> str:
    if condition.field == "event":
        return next(event.label for event in spec.events if event.key == condition.operator)
    field = next(field for field in spec.fields if field.key == condition.field)
    values = "–".join(f"{value:.12g}" for value in condition.values)
    return f"{field.label} {OPERATORS[condition.operator]} {values}{field.unit}"


def describe_rule(rule: WatchRule) -> str:
    spec = CATALOG[rule.indicator]
    joiner = " 且 " if rule.combination == "all" else " 或 "
    return joiner.join(_describe_condition(spec, condition) for condition in rule.conditions)


@dataclass(frozen=True)
class RuleMatch:
    description: str


@dataclass(frozen=True)
class RuleState:
    observations: tuple[float | bool | None, ...]


def _ratio(value: float, base: float) -> float | None:
    return (value / base - 1) * 100 if base > 0 else None


def _moving_averages(values: Sequence[float], spans: Sequence[int], prefix: str) -> dict[str, float]:
    return {f"{prefix}{span}": fmean(values[-span:]) for span in spans if len(values) >= span}


def _wilder(values: Sequence[float], length: int) -> list[float]:
    if len(values) < length:
        return []
    smoothed = [fmean(values[:length])]
    for value in values[length:]:
        smoothed.append((smoothed[-1] * (length - 1) + value) / length)
    return smoothed


def _movement(bars: Sequence[MarketBar]) -> tuple[list[float], list[float], list[float]]:
    ranges, positive, negative = [], [], []
    for previous, current in zip(bars, bars[1:]):
        ranges.append(max(current.high - current.low, abs(current.high - previous.close), abs(current.low - previous.close)))
        up, down = current.high - previous.high, previous.low - current.low
        positive.append(up if up > 0 and up > down else 0.0)
        negative.append(down if down > 0 and down > up else 0.0)
    return ranges, positive, negative


def _sar(bars: Sequence[MarketBar]) -> float | None:
    if len(bars) < 3:
        return None
    up = bars[1].close >= bars[0].close
    lows = [bars[0].low, bars[1].low]
    highs = [bars[0].high, bars[1].high]
    value, extreme = (min(lows), max(highs)) if up else (max(highs), min(lows))
    acceleration = 0.02
    for index, bar in enumerate(bars[2:], 2):
        older, newer = bars[index - 2:index]
        candidate = value + acceleration * (extreme - value)
        value = min(candidate, older.low, newer.low) if up else max(candidate, older.high, newer.high)
        if (up and bar.low < value) or (not up and bar.high > value):
            up = not up
            value, extreme = extreme, bar.high if up else bar.low
            acceleration = 0.02
        elif (up and bar.high > extreme) or (not up and bar.low < extreme):
            extreme = bar.high if up else bar.low
            acceleration = min(acceleration + 0.02, 0.2)
    return value


def _speed(quote: MarketQuote, bars: Sequence[MarketBar]) -> float | None:
    target = quote.timestamp - timedelta(minutes=3)
    session_open, session_close = (
        (time(9, 30), time(11, 30)) if quote.timestamp.hour < 12 else (time(13), time(15))
    )
    if target.date() != quote.timestamp.date() or not session_open <= target.time() <= quote.timestamp.time() <= session_close:
        return None
    for bar in reversed(bars):
        if bar.timestamp > target:
            continue
        if target - bar.timestamp <= timedelta(minutes=1) and bar.timestamp.time() >= session_open:
            return _ratio(quote.price, bar.close)
        break
    return None


def _quote_values(
    key: str, bars: Sequence[MarketBar], quote: MarketQuote | None,
) -> tuple[dict[str, float | None], dict[str, float | bool | None]]:
    if quote is None or quote.is_stale:
        return {}, {}
    fields = {
        "volume": ("volume", quote.cumulative_volume),
        "amount": ("amount", None if quote.cumulative_amount is None else quote.cumulative_amount / 10_000),
        "volume_ratio": ("ratio", quote.volume_ratio),
        "turnover": ("turnover", quote.turnover_rate),
        "price": ("price", quote.price),
        "change": ("change", quote.change_percent),
        "amplitude": ("amplitude", quote.amplitude),
        "market_cap": ("cap", quote.total_market_cap),
        "pe": ("pe", quote.pe_ratio),
        "pb": ("pb", quote.pb_ratio),
    }
    if key in fields:
        field, value = fields[key]
        return {field: value}, {}
    if key == "vwap" and quote.average_price and quote.average_price > 0:
        diff = quote.price - quote.average_price
        return {"vwap": quote.average_price, "bias": _ratio(quote.price, quote.average_price)}, {
            "cross_up": diff, "cross_down": diff,
        }
    if key == "speed_3m":
        return {"speed": _speed(quote, bars)}, {}
    if key == "limit":
        up = quote.price >= quote.upper_limit if quote.upper_limit and quote.upper_limit > 0 else None
        down = quote.price <= quote.lower_limit if quote.lower_limit and quote.lower_limit > 0 else None
        return {}, {"up": up, "down": down}
    return {}, {}


def _bar_values(
    key: str, bars: Sequence[MarketBar],
) -> tuple[dict[str, float | None], dict[str, float | bool | None]]:
    if not bars:
        return {}, {}
    current = bars[-1]
    if key == "volume":
        return {"volume": current.volume}, {}
    if key == "amount":
        return {"amount": None if current.amount is None else current.amount / 10_000}, {}
    if key == "turnover":
        return {"turnover": current.turnover_rate}, {}
    closes = [bar.close for bar in bars]
    if not all(isfinite(value) and value > 0 for value in closes):
        return {}, {}
    if key == "rsi":
        return {"rsi": calculate_rsi_series(closes)[-1]}, {}
    if key == "macd" and len(closes) >= 35:
        dif, dea, hist = (series[-1] for series in calculate_macd_series(closes))
        return {"dif": dif, "dea": dea, "hist": hist}, {
            "hist_up": hist, "hist_down": hist, "dif_up": dif, "dif_down": dif,
        }
    if key == "kdj" and len(closes) >= 9:
        values = calculate_kdj_series([bar.high for bar in bars], [bar.low for bar in bars], closes)
        k, d, j = (series[-1] for series in values)
        return {"k": k, "d": d, "j": j}, {"cross_up": k - d, "cross_down": k - d}
    if key in ("ma", "bias"):
        values = _moving_averages(closes, (5, 10, 20, 60) if key == "ma" else (6, 12, 24), "ma")
        if key == "bias":
            return {f"bias{name[2:]}": _ratio(current.close, value) for name, value in values.items()}, {}
        ma5, ma10 = values.get("ma5"), values.get("ma10")
        ma5_diff = None if ma5 is None else current.close - ma5
        ma10_diff = None if ma10 is None else current.close - ma10
        cross = None if ma5 is None or ma10 is None else ma5 - ma10
        return {**values, "bias5": _ratio(current.close, ma5) if ma5 else None,
                "bias10": _ratio(current.close, ma10) if ma10 else None}, {
            "ma5_up": ma5_diff, "ma5_down": ma5_diff, "ma10_up": ma10_diff, "ma10_down": ma10_diff,
            "cross_up": cross, "cross_down": cross,
        }
    if key == "ema":
        values = {f"ema{span}": _ema(closes, span)[-1] for span in (5, 10, 20, 60) if len(closes) >= span}
        diff = values["ema5"] - values["ema10"] if "ema10" in values else None
        return values, {"cross_up": diff, "cross_down": diff}
    if key in ("atr", "dmi") and len(closes) >= 15:
        ranges, positives, negatives = _movement(bars)
        atr = _wilder(ranges, 14)
        if key == "atr":
            return {"atr": atr[-1], "atr_percent": atr[-1] / current.close * 100}, {}
        plus = [p / tr * 100 if tr else 0.0 for p, tr in zip(_wilder(positives, 14), atr)]
        minus = [m / tr * 100 if tr else 0.0 for m, tr in zip(_wilder(negatives, 14), atr)]
        adx = _wilder([abs(p - m) / (p + m) * 100 if p + m else 0.0 for p, m in zip(plus, minus)], 14)
        diff = plus[-1] - minus[-1]
        return {"plus": plus[-1], "minus": minus[-1], "adx": adx[-1] if adx else None}, {
            "cross_up": diff, "cross_down": diff,
        }
    if key == "sar":
        sar = _sar(bars)
        diff = None if sar is None else current.close - sar
        return {"sar": sar}, {"cross_up": diff, "cross_down": diff}
    if key == "boll" and len(closes) >= 20:
        window = closes[-20:]
        middle, width = fmean(window), 2 * pstdev(window)
        upper, lower = middle + width, middle - width
        return {"upper": upper, "middle": middle, "lower": lower, "width": width * 200 / middle}, {
            "cross_up": current.close - upper, "cross_down": current.close - lower,
        }
    if key == "range" and len(closes) >= 21:
        prior = bars[-21:-1]
        highest, lowest = max(bar.high for bar in prior), min(bar.low for bar in prior)
        return {"highest": highest, "lowest": lowest}, {"high": current.high > highest, "low": current.low < lowest}
    if key == "wr" and len(closes) >= 14:
        highest, lowest = max(bar.high for bar in bars[-14:]), min(bar.low for bar in bars[-14:])
        return {"wr": (highest - current.close) / (highest - lowest) * 100 if highest > lowest else 50.0}, {}
    if key == "cci" and len(closes) >= 14:
        typical = [(bar.high + bar.low + bar.close) / 3 for bar in bars[-14:]]
        mean = fmean(typical)
        deviation = fmean(abs(value - mean) for value in typical)
        return {"cci": (typical[-1] - mean) / (0.015 * deviation) if deviation else 0.0}, {}
    if key == "roc" and len(closes) >= 13:
        return {"roc": _ratio(current.close, closes[-13])}, {}
    if key == "mtm" and len(closes) >= 11:
        return {"mtm": current.close - closes[-11]}, {}
    if key == "obv" and len(closes) >= 2:
        window = bars[-OBV_WINDOW:]
        return {"obv": sum(
            ((bar.close > previous.close) - (bar.close < previous.close)) * bar.volume
            for previous, bar in zip(window, window[1:])
        )}, {}
    if key == "mfi" and len(closes) >= 15:
        typical = [(bar.high + bar.low + bar.close) / 3 for bar in bars[-15:]]
        positive = negative = 0.0
        for previous, value, bar in zip(typical, typical[1:], bars[-14:]):
            flow = value * bar.volume
            if value > previous:
                positive += flow
            elif value < previous:
                negative += flow
        total = positive + negative
        return {"mfi": positive / total * 100 if total else 50.0}, {}
    if key == "nine_turn" and len(closes) >= 5:
        count = calculate_nine_turn_series(closes)[-1] or 0
        return {"up_count": max(count, 0), "down_count": max(-count, 0)}, {
            "up_complete": count == 9, "down_complete": count == -9,
        }
    return {}, {}


def _cross(value: float, pivot: float, previous: float | bool | None, direction: int) -> tuple[bool, bool, int]:
    sign = (value > pivot) - (value < pivot)
    triggered = previous == -direction and sign == direction
    # Touching the pivot preserves the last known side.
    return triggered, triggered, sign or int(previous or 0)


def _compare(
    condition: RuleCondition, value: float | bool, previous: float | bool | None,
) -> tuple[bool, bool, float | bool]:
    operator = condition.operator
    if condition.field == "event":
        if type(value) is bool:
            return value, value and previous is False, value
        return _cross(value, 0, previous, 1 if operator.endswith("_up") else -1)
    lower = condition.values[0]
    if operator in ("cross_up", "cross_down"):
        return _cross(value, lower, previous, 1 if operator == "cross_up" else -1)
    if operator == "gt":
        active = value > lower
    elif operator == "lt":
        active = value < lower
    else:
        inside = lower <= value <= condition.values[1]
        active = inside if operator == "enter" else not inside
    return active, active and previous is False, active


def evaluate_rule(
    rule: WatchRule,
    bars: Sequence[MarketBar],
    quote: MarketQuote | None,
    previous: RuleState | None,
) -> tuple[RuleMatch | None, RuleState]:
    values, events = (
        _quote_values(rule.indicator, bars, quote) if rule.period == "quote" else _bar_values(rule.indicator, bars)
    )
    old_values = previous.observations if previous else (None,) * len(rule.conditions)
    current: list[float | bool | None] = []
    active_conditions = []
    triggered = []
    for condition, old in zip(rule.conditions, old_values, strict=True):
        value = events.get(condition.operator) if condition.field == "event" else values.get(condition.field)
        if value is None or not isfinite(value):
            current.append(None)
            continue
        active, transition, observation = _compare(condition, value, old)
        current.append(observation)
        if active:
            active_conditions.append(condition)
        if transition:
            triggered.append(condition)
    match = None
    if triggered and (rule.combination == "any" or len(active_conditions) == len(rule.conditions)):
        spec = CATALOG[rule.indicator]
        selected = active_conditions if rule.combination == "all" else triggered
        joiner = " 且 " if rule.combination == "all" else "、"
        match = RuleMatch(joiner.join(_describe_condition(spec, condition) for condition in selected))
    return match, RuleState(tuple(current))

