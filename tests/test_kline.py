"""腾讯 K 线报文解析测试。

报文取自 2026-12-08 实测（sz000858 五粮液），全部离线。
"""

from __future__ import annotations

import pytest

from for_a.sources.tencent_kline import (
    TencentKlineSource,
    parse_kline_payload,
    parse_kline_rows,
)

# 实测报文：qfqday 字段顺序为
# 日期, 开盘, 收盘, 最高, 最低, 成交量(手), {}, 换手率%, 成交额(万)
KLINE_PAYLOAD = {
    "code": 0,
    "msg": "",
    "data": {
        "sz000858": {
            "qfqday": [
                [
                    "2026-12-04", "73.85", "74.46", "74.96", "73.40",
                    "43000.00", {}, "0.35", "316800.00", "",
                ],
                [
                    "2026-12-07", "74.45", "76.84", "76.89", "74.30",
                    "52000.00", {}, "0.42", "390000.00", "",
                ],
                [
                    "2026-12-08", "77.00", "76.59", "77.30", "75.91",
                    "40335.00", {}, "0.32", "611400.00", "",
                ],
            ],
            "qt": {"sz000858": ["1", "五 粮 液", "000858", "76.59"]},
            "prec": "74.46",
        }
    },
}


def test_parse_kline_payload_字段映射():
    bars = parse_kline_payload("sz000858", KLINE_PAYLOAD)
    assert len(bars) == 3

    first = bars[0]
    assert first.code == "000858.SZ"
    assert first.date == "2026-12-04"
    assert first.open == 73.85
    assert first.close == 74.46
    assert first.high == 74.96
    assert first.low == 73.40


def test_parse_kline_payload_单位换算():
    """成交量从手换算成股，成交额从万元换算成元。"""
    bars = parse_kline_payload("sz000858", KLINE_PAYLOAD)
    first = bars[0]
    assert first.volume == 43000.00 * 100
    assert first.amount == 316800.00 * 10_000


def test_parse_kline_payload_按日期升序():
    """返回结果必须按日期升序，策略算均线依赖这个顺序。"""
    payload = {
        "data": {
            "sz000858": {
                "day": [
                    [
                        "2026-12-08", "77.00", "76.59", "77.30", "75.91",
                        "40335.00", {}, "0.32", "611400.00", "",
                    ],
                    [
                        "2026-12-04", "73.85", "74.46", "74.96", "73.40",
                        "43000.00", {}, "0.35", "316800.00", "",
                    ],
                ]
            }
        }
    }
    bars = parse_kline_payload("sz000858", payload)
    assert [b.date for b in bars] == ["2026-12-04", "2026-12-08"]


def test_parse_kline_payload_兼容不复权day键():
    """不复权时序列在 day 键下，也要能解析。"""
    payload = {
        "data": {
            "sz000858": {
                "day": [
                    [
                        "2026-12-08", "77.00", "76.59", "77.30", "75.91",
                        "40335.00", {}, "0.32", "611400.00", "",
                    ],
                ]
            }
        }
    }
    bars = parse_kline_payload("sz000858", payload)
    assert len(bars) == 1
    assert bars[0].close == 76.59


def test_parse_kline_payload_空数据返回空列表():
    assert parse_kline_payload("sz000858", {}) == []
    assert parse_kline_payload("sz000858", {"data": {}}) == []
    assert parse_kline_payload("sz000858", {"data": {"sz000858": {}}}) == []
    assert parse_kline_payload("sh600519", KLINE_PAYLOAD) == []


def test_parse_kline_payload_复权口径按实际响应的键标注():
    """回归测试：请求 hfq 却拿到 qfq 数据时，口径不能被错标成 hfq。"""
    payload = {
        "data": {
            "sz000858": {
                "qfqday": [
                    [
                        "2026-12-08", "77.00", "76.59", "77.30", "75.91",
                        "40335.00", {}, "0.32", "611400.00", "",
                    ],
                ]
            }
        }
    }
    bars = parse_kline_payload("sz000858", payload, adjust="hfq")
    assert bars[0].adjust == "qfq"


def test_parse_kline_payload_不复权时标注为none():
    payload = {
        "data": {
            "sz000858": {
                "day": [
                    [
                        "2026-12-08", "77.00", "76.59", "77.30", "75.91",
                        "40335.00", {}, "0.32", "611400.00", "",
                    ],
                ]
            }
        }
    }
    bars = parse_kline_payload("sz000858", payload, adjust="none")
    assert bars[0].adjust == "none"


def test_parse_kline_rows_跳过坏行():
    """长度不足、日期非法或价格无效的行要被跳过，不能污染整个序列。"""
    rows = [
        [
            "2026-12-08", "77.00", "76.59", "77.30", "75.91",
            "40335.00", {}, "0.32", "611400.00", "",
        ],
        ["2026-12-09"],                        # 长度不足
        ["not-a-date", "1", "2", "3", "4", "5", {}, "1", "1", ""],  # 日期非法
        ["2026-12-10", "0", "0", "0", "0", "0", {}, "0", "0", ""],  # 价格无效
    ]
    bars = parse_kline_rows("sz000858", rows)
    assert len(bars) == 1
    assert bars[0].date == "2026-12-08"


def test_parse_kline_rows_日期必须严格匹配格式():
    """10 个字符但不是合法日期的行也要被拒掉。"""
    rows = [["2026-12-0x", "1", "2", "3", "4", "5", {}, "1", "1", ""]]
    assert parse_kline_rows("sz000858", rows) == []


def test_source_拒绝未知复权口径():
    class _FakeClient:
        pass

    with pytest.raises(ValueError):
        TencentKlineSource(_FakeClient(), adjust="unknown")


def test_source_标记今日未收盘的bar():
    """回归测试：今日的日线是盘中实时数据，不能当成结算价。"""
    payload = {
        "data": {
            "sz000858": {
                "qfqday": [
                    [
                        "2026-12-08", "77.00", "76.59", "77.30", "75.91",
                        "365937.00", {}, "0.94", "280236.68", "",
                    ],
                    [
                        "2026-12-09", "76.57", "76.73", "77.09", "76.52",
                        "23946.00", {}, "0.06", "18380.00", "",
                    ],
                ],
                # qt 时间戳 20261209093606 -> 今日未收盘
                "qt": {"sz000858": ["1", "五 粮 液", "000858", "76.73", "76.59",
                                    "76.57", "23946.00"] + ["0"] * 23 + ["20261209093606"]},
            }
        }
    }

    class _FakeClient:
        def get_json(self, *args, **kwargs):
            return payload

    source = TencentKlineSource(_FakeClient(), drop_unclosed=False)
    bars = source.fetch("000858.SZ")
    assert len(bars) == 2
    assert bars[-1].date == "2026-12-09"
    assert bars[-1].is_closed is False
    assert bars[0].is_closed is True


def test_source_默认丢弃未收盘的bar():
    """默认不把盘中 bar 交给策略。"""
    payload = {
        "data": {
            "sz000858": {
                "qfqday": [
                    [
                        "2026-12-08", "77.00", "76.59", "77.30", "75.91",
                        "365937.00", {}, "0.94", "280236.68", "",
                    ],
                    [
                        "2026-12-09", "76.57", "76.73", "77.09", "76.52",
                        "23946.00", {}, "0.06", "18380.00", "",
                    ],
                ],
                "qt": {"sz000858": ["1", "五 粮 液", "000858", "76.73", "76.59",
                                    "76.57", "23946.00"] + ["0"] * 23 + ["20261209093606"]},
            }
        }
    }

    class _FakeClient:
        def get_json(self, *args, **kwargs):
            return payload

    source = TencentKlineSource(_FakeClient())
    bars = source.fetch("000858.SZ")
    assert len(bars) == 1
    assert bars[-1].date == "2026-12-08"


def test_source_拉取失败返回空列表不抛异常():
    """单个代码取数失败不应中断整轮拉取。"""

    class _BoomClient:
        def get_json(self, *args, **kwargs):
            raise RuntimeError("网络炸了")

    source = TencentKlineSource(_BoomClient())
    assert source.fetch("000858.SZ") == []
