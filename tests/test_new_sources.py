"""新增模块的单元测试：批量行情解析、选股搜索、存储层自选股。"""

from __future__ import annotations

from for_a.models import normalize_code
from for_a.sources.eastmoney_batch import parse_batch_item
from for_a.sources.search import _decode_escapes, SearchSource
from for_a.storage import Storage


class TestBatchItem:
    def test_parses_core_fields(self) -> None:
        quote = parse_batch_item(
            {
                "f2": 1471.86,
                "f3": -0.47,
                "f4": -7.0,
                "f5": 25168,
                "f6": 3.7e9,
                "f8": 0.21,
                "f12": "600519",
                "f13": 1,
                "f14": "贵州茅台",
                "f15": 1480.0,
                "f16": 1460.0,
                "f17": 1475.0,
                "f18": 1478.86,
                "f20": 1.86e12,
                "f21": 1.86e12,
                "f23": 7.5,
                "f62": -2.5e8,
                "f100": "白酒Ⅱ",
                "f102": "贵州板块",
                "f103": "酿酒概念,西部大开发",
                "f124": 1796009309,
            }
        )
        assert quote is not None
        assert quote.code == "600519.SH"
        assert quote.name == "贵州茅台"
        assert quote.price == 1471.86
        assert quote.change_pct == -0.47
        # 成交量单位是手，换算成股
        assert quote.volume == 25168 * 100
        assert quote.industry == "白酒Ⅱ"
        assert quote.region == "贵州板块"
        assert quote.concepts == ["酿酒概念", "西部大开发"]
        assert quote.main_net_inflow == -2.5e8
        assert quote.quote_time is not None

    def test_skips_item_without_code(self) -> None:
        assert parse_batch_item({"f2": 1.0}) is None

    def test_skips_unknown_market(self) -> None:
        assert parse_batch_item({"f12": "600519", "f13": 9}) is None

    def test_tolerates_dash_values(self) -> None:
        quote = parse_batch_item(
            {"f12": "600519", "f13": 1, "f14": "贵州茅台", "f2": "-", "f62": "-"}
        )
        assert quote is not None
        assert quote.price == 0.0
        assert quote.main_net_inflow == 0.0


class TestSearch:
    def test_decodes_unicode_escapes(self) -> None:
        assert _decode_escapes(r"\u8d35\u5dde\u8305\u53f0") == "贵州茅台"

    def test_parses_tencent_payload(self) -> None:
        source = SearchSource.__new__(SearchSource)
        payload = (
            r'v_hint="sh~600519~\u8d35\u5dde\u8305\u53f0~gzmt~GP-A'
            r'^hk~02318~\u4e2d\u56fd\u5e73\u5b89~zgpa~GP"'
        )
        hits = source._parse_tencent(payload)
        assert len(hits) == 1
        assert hits[0].code == "600519.SH"
        assert hits[0].name == "贵州茅台"

    def test_parses_sina_payload(self) -> None:
        source = SearchSource.__new__(SearchSource)
        payload = (
            'var suggestvalue="sh600519,11,600519,sh600519,贵州茅台,,贵州茅台,99,1";'
        )
        hits = source._parse_sina(payload)
        assert len(hits) == 1
        assert hits[0].code == "600519.SH"
        assert hits[0].name == "贵州茅台"


class TestWatchlistStorage:
    def test_add_and_list(self, tmp_path) -> None:
        with Storage(str(tmp_path / "t.db")) as storage:
            assert storage.watchlist_codes() == []
            assert storage.add_to_watchlist("600519.SH", "贵州茅台") is True
            assert storage.add_to_watchlist("300750.SZ") is True
            assert storage.watchlist_codes() == ["600519.SH", "300750.SZ"]

    def test_add_duplicate_is_noop(self, tmp_path) -> None:
        with Storage(str(tmp_path / "t.db")) as storage:
            storage.add_to_watchlist("600519.SH")
            assert storage.add_to_watchlist("600519.SH") is False
            assert storage.watchlist_codes() == ["600519.SH"]

    def test_remove(self, tmp_path) -> None:
        with Storage(str(tmp_path / "t.db")) as storage:
            storage.add_to_watchlist("600519.SH")
            assert storage.remove_from_watchlist("600519.SH") is True
            assert storage.remove_from_watchlist("600519.SH") is False
            assert storage.watchlist_codes() == []

    def test_profile_cache_roundtrip(self, tmp_path) -> None:
        with Storage(str(tmp_path / "t.db")) as storage:
            assert storage.load_profile("600519.SH") is None
            storage.save_profile("600519.SH", '{"name":"贵州茅台"}')
            assert storage.load_profile("600519.SH") == '{"name":"贵州茅台"}'
            # 过期后不再命中
            assert storage.load_profile("600519.SH", max_age_seconds=-1) is None


class TestNormalize:
    def test_pads_leading_zeros(self) -> None:
        assert normalize_code("000001") == "000001.SZ"

    def test_accepts_prefixed(self) -> None:
        assert normalize_code("sh600519") == "600519.SH"
        assert normalize_code("600519.sh") == "600519.SH"
