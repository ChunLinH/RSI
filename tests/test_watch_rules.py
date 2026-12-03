from dataclasses import replace
from datetime import datetime, timedelta

import pytest

from rsi_monitor.market_data.base import MarketBar, MarketQuote
from rsi_monitor.monitoring.rules import (
    CATALOG,
    RuleCondition,
    WatchRule,
    _bar_values,
    evaluate_rule,
    rule_from_dict,
    rule_to_dict,
    validate_rule,
)


NOW = datetime(2026, 12, 3, 10, 15)


def _quote(price: float, **fields) -> MarketQuote:
    return MarketQuote("600519", price, NOW, **fields)


def _bars(closes) -> tuple[MarketBar, ...]:
    return tuple(
        MarketBar(NOW + timedelta(minutes=index), close, close + 0.15, close - 0.15, close, 100 + index, 30_000, 0.2)
        for index, close in enumerate(closes)
    )


def test_macd_zero_cross_ignores_touch_and_fires_once(monkeypatch) -> None:
    observations = iter((0.3, 0.0, 0.1, -0.2, 0.0, 0.3, 0.5))
    monkeypatch.setattr(
        "rsi_monitor.monitoring.rules.calculate_macd_series",
        lambda closes: ((0.5,), (0.3,), (next(observations),)),
    )
    rule = WatchRule("macd1", "macd", "5m", "live", (RuleCondition("event", "hist_up"),))
    bars = _bars([10.0] * 35)
    state = None
    matches = []
    for _ in range(7):
        match, state = evaluate_rule(rule, bars, None, state)
        matches.append(match.description if match else None)
    assert matches == [None, None, None, None, None, "MACD 柱上穿零轴", None]


def test_numeric_or_signals_each_threshold_and_resets_after_missing() -> None:
    rule = WatchRule(
        "price1", "price", "quote", "live",
        (RuleCondition("price", "lt", (9.0,)), RuleCondition("price", "gt", (11.0,))),
    )
    state = None
    matches = []
    for price in (10.0, 8.9, 8.0, 11.1, 12.0, 10.0, 8.9, None, 8.0):
        quote = _quote(price) if price is not None else None
        match, state = evaluate_rule(rule, (), quote, state)
        matches.append(match.description if match else None)
    assert matches == [
        None, "现价 低于 9元", None, "现价 高于 11元", None,
        None, "现价 低于 9元", None, None,
    ]


def test_combination_requires_threshold_and_cross_on_same_observation() -> None:
    rule = WatchRule(
        "vwap1", "vwap", "quote", "live",
        (RuleCondition("event", "cross_up"), RuleCondition("vwap", "gt", (10.0,))),
        combination="all",
    )
    state = None
    matches = []
    for price, vwap in ((8, 9), (10, 9), (10, 11), (11, 11), (12, 11), (13, 11)):
        match, state = evaluate_rule(rule, (), _quote(price, average_price=vwap), state)
        matches.append(bool(match))
    assert matches == [False, False, False, False, True, False]


def test_rule_roundtrips_and_rejects_invalid_fields() -> None:
    rule = WatchRule(
        "rsi1", "rsi", "day", "close",
        (RuleCondition("rsi", "enter", (10.25, 40.0)),),
    )
    assert rule_from_dict(rule_to_dict(rule)) == rule
    for condition in (
        RuleCondition("rsi", "gt", (101,)),
        RuleCondition("rsi", "lt", (float("nan"),)),
        RuleCondition("rsi", "enter", (50, 50)),
        RuleCondition("event", "hist_up"),
        RuleCondition("missing", "gt", (5,)),
    ):
        with pytest.raises(ValueError):
            validate_rule(replace(rule, conditions=(condition,)))


def test_catalog_exposes_computable_fields_and_events() -> None:
    bars = _bars([10 + index / 200 + (index % 7) / 9 for index in range(120)])
    assert len(CATALOG) == 31
    for key, spec in CATALOG.items():
        if spec.periods == ("quote",):
            continue
        fields, events = _bar_values(key, bars)
        assert set(fields) == {field.key for field in spec.fields}
        assert set(events) == {event.key for event in spec.events}
        assert all(value is not None for value in fields.values())


def test_three_minute_speed_uses_same_session_quotes() -> None:
    rule = WatchRule("speed", "speed_3m", "quote", "live", (RuleCondition("speed", "gt", (1,)),))
    reference = MarketBar(NOW - timedelta(minutes=3), 10, 10, 10, 10, 100)
    _, state = evaluate_rule(rule, (reference,), _quote(10), None)
    match, _ = evaluate_rule(rule, (reference,), _quote(10.2), state)
    assert match is not None
    stale = replace(reference, timestamp=NOW - timedelta(days=1, minutes=3))
    match, _ = evaluate_rule(rule, (stale,), _quote(10.2), state)
    assert match is None

