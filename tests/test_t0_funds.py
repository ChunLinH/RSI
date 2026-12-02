import pytest

from rsi_monitor.market_data import t0_funds
from rsi_monitor.market_data.base import MarketDataError


def _shanghai_payload():
    return {
        "sqlId": "FUND_LIST",
        "pageHelp": {"pageNo": 1, "pageCount": 1, "total": 2},
        "result": [
            {"fundCode": "518880", "subClass": "06", "secNameFull": "黄金ETF华安"},
            {"fundCode": "501018", "subClass": "11", "secNameFull": "南方原油LOF"},
        ],
    }


def _shenzhen_payload(page, codes, *, date="2026-12-01"):
    return [
        {
            "metadata": {"tabkey": "tab1", "name": "基金列表"},
            "data": [{"sys_key": "159919"}],
        },
        {
            "metadata": {
                "tabkey": "tab3", "name": "日内回转交易基金列表",
                "pageno": page, "pagecount": 2, "recordcount": 3,
                "subname": date,
            },
            "data": [
                {"sys_key": f"<a href='/trade?code={code}'><u>{code}</u></a>", "tzlb": "其它基金"}
                for code in codes
            ],
        },
    ]


def test_uses_both_official_round_trip_lists_and_all_pages(monkeypatch):
    def request(url, params, referer, timeout):
        assert timeout == 5
        if url == t0_funds._SSE_URL:
            assert params["sqlId"] == "FUND_LIST"
            assert params["swingTrade"] == "是"
            return _shanghai_payload()
        assert params["CATALOGID"] == "1000_lf"
        assert params["TABKEY"] == "tab3"
        page = params["tab3PAGENO"]
        return _shenzhen_payload(page, ["159941", "159920"] if page == 1 else ["160416"])

    monkeypatch.setattr(t0_funds, "_request", request)
    assert t0_funds.fetch_t0_fund_symbols(5) == {
        "sh518880", "sh501018", "sz159941", "sz159920", "sz160416",
    }


def test_shanghai_excludes_bond_etf_and_lof_and_unclassified_funds(monkeypatch):
    payload = _shanghai_payload()
    payload["result"].extend([
        {"fundCode": "511010", "subClass": "02", "secNameFull": "国债ETF国泰"},
        {"fundCode": "551800", "subClass": "32", "secNameFull": "科创债ETF国泰"},
        {"fundCode": "511360", "subClass": "37", "secNameFull": "短融ETF海富通"},
        {"fundCode": "501300", "subClass": "11", "secNameFull": "美元债LOF"},
        {"fundCode": "513100", "subClass": "33", "secNameFull": "纳指ETF国泰"},
        {"fundCode": "501999"},
    ])
    payload["pageHelp"]["total"] = len(payload["result"])
    monkeypatch.setattr(t0_funds, "_request", lambda *args: payload)
    assert t0_funds._shanghai(3) == {"sh518880", "sh501018", "sh513100"}


def test_shenzhen_excludes_bond_type_even_without_bond_in_name(monkeypatch):
    def request(url, params, referer, timeout):
        page = params["tab3PAGENO"]
        payload = _shenzhen_payload(
            page, ["159941", "159110"] if page == 1 else ["160416"],
        )
        if page == 1:
            payload[1]["data"][1].update(tzlb="债券基金", jjjcurl="<a><u>测试ETF</u></a>")
        else:
            payload[1]["data"][0].pop("tzlb")
        return payload

    monkeypatch.setattr(t0_funds, "_request", request)
    assert t0_funds._shenzhen(3) == {"sz159941"}


@pytest.mark.parametrize("duplicate", [False, True])
def test_rejects_incomplete_shanghai_membership(monkeypatch, duplicate):
    payload = _shanghai_payload()
    if duplicate:
        payload["result"][1] = payload["result"][0]
    else:
        payload["result"].pop()
    monkeypatch.setattr(t0_funds, "_request", lambda *args: payload)
    with pytest.raises(ValueError, match="不完整或代码重复"):
        t0_funds._shanghai(3)


def test_rejects_shenzhen_membership_change_during_pagination(monkeypatch):
    def request(url, params, referer, timeout):
        page = params["tab3PAGENO"]
        return _shenzhen_payload(
            page, ["159941", "159920"] if page == 1 else ["160416"],
            date=f"2026-12-0{page}",
        )

    monkeypatch.setattr(t0_funds, "_request", request)
    with pytest.raises(ValueError, match="分页期间发生变化"):
        t0_funds._shenzhen(3)


def test_wraps_transport_failure(monkeypatch):
    def unavailable(*args):
        raise TimeoutError()

    monkeypatch.setattr(t0_funds, "_request", unavailable)
    with pytest.raises(MarketDataError, match="获取沪深当日回转基金名单失败"):
        t0_funds.fetch_t0_fund_symbols(3)
