"""板块数据采集器：东方财富板块行情 + 同花顺板块资金流。

本模块含两个采集器：

* :class:`EastmoneySectorSource` —— 东财板块列表、成分股财务、板块指数日K；
* :class:`TongHuaShunSectorSource` —— 同花顺行业板块汇总表（含资金净流入）。

**最关键的一点：字段语义按「接口」区分，不能全局套用。**

实测 ``/api/qt/clist/get`` 的两种用法里，同一个 ``f`` 编号含义完全不同：

* **板块列表**（``fs=m:90+t:2`` / ``t:3``）里 ``f104``/``f105`` 是**上涨家数/下跌家数**；
* **成分股**（``fs=b:BK1036``）里 ``f12``=代码 ``f14``=名称 ``f2``=最新价 ``f3``=涨跌幅%
  ``f9``=市盈率(动) ``f20``=总市值 ``f21``=流通市值 ``f23``=市净率 ``f37``=净资产收益率(%)
  ``f40``=营业收入 ``f41``=营收同比(%) ``f45``=归母净利润 ``f46``=净利同比(%)
  ``f49``=**销售毛利率(%)** ``f57``=**资产负债率(%)**。

注意 ``f48`` **不是**毛利率（它是每股未分配利润，元/股），``f46`` **不是**净利率
（它是净利同比%）。毛利率取 ``f49``；净利率由 ``f45 / f40`` 自行计算 —— 因为接口
本身不直接给净利率。以上语义已逐个用东财 F10 财报接口交叉核验。

**聚合 PE / PB 用「总市值合计 ÷ 净利润合计」**，而不是成分股 PE 的算术平均：
一只亏损股会把算术平均拉成负数，而市值加权口径（等价于组合整体 PE）才有意义。
PB 同理用「总市值合计 ÷ 净资产合计」，净资产由 ``PB × 总市值`` 反推。

东财的 ``push2.eastmoney.com`` 在部分环境被拦，``push2test.eastmoney.com`` 可用，
所以主机名做成配置项（``ctx.host("push2", ...)``），由调用方决定用哪个。
"""

from __future__ import annotations

import html as html_lib
import logging
import re
from datetime import datetime
from typing import Dict, List, Optional, Tuple

from ..models import TIER_PROXY, Observation
from ..taxonomy import SEMI_BOARD_CODES
from .base import CollectContext, CollectResult, SemiSource

logger = logging.getLogger(__name__)

REFERER = "https://quote.eastmoney.com/"

#: 行业板块全量（``t:2``）与概念板块全量（``t:3``）。
BOARD_FILTERS = ("m:90+t:2", "m:90+t:3")

#: 主板块：半导体。板块估值/财务指标与指数都挂在它下面。
MAIN_BOARD = "BK1036"

#: 板块代码 -> 该板块财务指标要写入的指标前缀。
#: taxonomy 里只定义了 ``sector.semi.*`` / ``sector.equipment.*`` /
#: ``sector.material.*`` / ``sector.package.*``，所以只有这几个板块能落成观测值，
#: 其余板块的明细一律放进 ``result.records``（不新增 taxonomy 指标码）。
BOARD_INDICATOR_PREFIX: Dict[str, str] = {
    "BK1036": "sector.semi",
    "BK1326": "sector.equipment",
    "BK1325": "sector.material",
    "BK1101": "sector.package",
}

#: 各板块的前缀下用哪些指标码。taxonomy 里 equipment/material/package
#: 只定义了 ``revenue_yoy``，不定义 pe/pb/毛利率，所以只映射存在的那些。
_PREFIX_INDICATORS: Dict[str, Tuple[str, ...]] = {
    "sector.semi": (
        "sector.semi.pe_ttm",
        "sector.semi.pb_mrq",
        "sector.semi.gross_margin",
        "sector.semi.revenue_yoy",
        "sector.semi.index",
    ),
    "sector.equipment": ("sector.equipment.revenue_yoy",),
    "sector.material": ("sector.material.revenue_yoy",),
    "sector.package": ("sector.package.revenue_yoy",),
}

#: 板块列表接口的字段。
_BOARD_FIELDS = "f12,f14,f3,f20,f104,f105,f128,f140"
#: 成分股接口的字段（**与板块列表不是一套语义**）。
_CONSTITUENT_FIELDS = (
    "f12,f14,f2,f3,f9,f20,f21,f23,f37,f38,f40,f41,f45,f46,f49,f57,f100,f102,f103"
)
#: 板块指数日K 的字段。
_KLINE_FIELDS1 = "f1,f2,f3"
_KLINE_FIELDS2 = "f51,f52,f53,f54,f55,f56,f57,f58"

#: 同花顺行业板块汇总表里与半导体相关的板块名（精确名或含这些词的）。
THS_SEMI_BOARDS = (
    "半导体",
    "半导体设备",
    "半导体材料",
    "存储芯片",
    "先进封装",
    "光刻胶",
    "AI芯片",
    "光刻机",
    "第三代半导体",
    "汽车芯片",
    "MCU芯片",
    "芯片",
)
#: 同花顺汇总表的主板块名 —— 资金净流入指标挂在它下面。
THS_MAIN_BOARD = "半导体"

_TAG_RE = re.compile(r"<[^>]+>")
_TABLE_RE = re.compile(r"<table[^>]*>(.*?)</table>", re.S | re.I)
_ROW_RE = re.compile(r"<tr[^>]*>(.*?)</tr>", re.S | re.I)
_CELL_RE = re.compile(r"<t[dh][^>]*>(.*?)</t[dh]>", re.S | re.I)


def _clean(text: str) -> str:
    """去标签、解 HTML 实体、压空白。"""
    return re.sub(r"\s+", " ", html_lib.unescape(_TAG_RE.sub(" ", text))).strip()


def _parse_html_tables(html: str) -> List[List[List[str]]]:
    """把 HTML 里的表格拆成 ``[[单元格, ...], ...]`` 的列表。

    同花顺的汇总表没有 ``<thead>``，表头就是第一行 ``<tr>``，
    所以这里统一按行拆，不区分表头与表体 —— 定位列靠表头文字。
    """
    tables: List[List[List[str]]] = []
    for raw in _TABLE_RE.findall(html):
        rows: List[List[str]] = []
        for tr in _ROW_RE.findall(raw):
            cells = [_clean(cell) for cell in _CELL_RE.findall(tr)]
            if cells:
                rows.append(cells)
        if rows:
            tables.append(rows)
    return tables


def _to_float(text: str) -> Optional[float]:
    """把单元格文本转成数值。带 ``%`` / ``,`` 都能处理。"""
    if text is None:
        return None
    cleaned = str(text).replace(",", "").replace("%", "").strip()
    if not cleaned or cleaned in {"-", "--", "N/A", "—", "–"}:
        return None
    try:
        return float(cleaned)
    except ValueError:
        return None


def _find_column(headers: List[str], candidates: Tuple[str, ...]) -> int:
    """按候选词定位列号；找不到返回 -1。"""
    for name in candidates:
        for index, header in enumerate(headers):
            if name in header:
                return index
    return -1


class EastmoneySectorSource(SemiSource):
    """东方财富板块：成分股聚合估值/财务 + 板块指数日K。"""

    name = "eastmoney_sector"
    tier = TIER_PROXY

    def collect(self, ctx: CollectContext) -> CollectResult:
        result = CollectResult(source_name=self.name, tier=self.tier)
        try:
            return self._collect(ctx, result)
        except Exception as exc:  # noqa: BLE001 —— 单源失败必须被隔离
            logger.warning("东财板块采集失败: %s", exc)
            result.ok = False
            result.error = f"东财板块采集异常: {exc}"
            return result

    # ------------------------------------------------------------ 内部工具

    def _clist(self, ctx: CollectContext, host: str, fs: str, fields: str) -> List[dict]:
        """调用东财板块/成分股列表接口。"""
        url = f"https://{host}/api/qt/clist/get"
        params = {
            "pn": "1",
            "pz": "600",
            "po": "1",
            "np": "1",
            "fltt": "2",
            "invt": "2",
            "fid": "f3",
            "fs": fs,
            "fields": fields,
        }
        payload = ctx.http.get_json(url, params=params, headers={"Referer": REFERER})
        data = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(data, dict):
            return []
        diff = data.get("diff")
        return diff if isinstance(diff, list) else []

    def _board_index_kline(
        self, ctx: CollectContext, host: str, board_code: str
    ) -> List[List[str]]:
        """取板块指数日K。

        返回的每条记录是 ``日期,开,收,高,低,成交量,成交额,涨跌幅%``，
        共 8 个字段（对应 ``fields2=f51..f58``）：**收盘价在索引 2**。
        """
        url = f"https://{host}/api/qt/stock/kline/get"
        params = {
            "secid": f"90.{board_code}",
            "fields1": _KLINE_FIELDS1,
            "fields2": _KLINE_FIELDS2,
            "klt": "101",
            "fqt": "1",
            "beg": "20250101",
            "end": "20500101",
        }
        payload = ctx.http.get_json(url, params=params, headers={"Referer": REFERER})
        data = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(data, dict):
            return []
        klines = data.get("klines")
        return klines if isinstance(klines, list) else []

    # ------------------------------------------------------------ 采集主体

    def _collect(self, ctx: CollectContext, result: CollectResult) -> CollectResult:
        host = ctx.host("push2", "push2test.eastmoney.com")
        retrieved = ctx.now or datetime.now()

        # 1) 板块列表：行业 + 概念两块都要，概念板块里有 BK1101/BK0917 等
        boards: Dict[str, dict] = {}
        for fs in BOARD_FILTERS:
            try:
                rows = self._clist(ctx, host, fs, _BOARD_FIELDS)
            except Exception as exc:  # noqa: BLE001 —— 单次失败不影响其它调用
                logger.warning("东财板块列表抓取失败 %s: %s", fs, exc)
                continue
            ctx.capture(f"eastmoney_boards_{fs.replace(':', '_')}", str(rows)[:200000])
            for row in rows:
                code = str(row.get("f12") or "")
                if code in SEMI_BOARD_CODES and code not in boards:
                    boards[code] = row
        if not boards:
            result.ok = False
            result.error = "未从东财板块列表取到任何半导体板块（接口或字段可能已变化）"
            return result

        # 2) 板块明细进 records（涨跌幅、总市值、涨跌家数、领涨股）
        for code, row in boards.items():
            result.records.append(
                {
                    "board_code": code,
                    "board_name": row.get("f14") or SEMI_BOARD_CODES.get(code, ""),
                    "change_pct": _to_float(str(row.get("f3", ""))),
                    "total_mv": _to_float(str(row.get("f20", ""))),
                    "up_count": _to_float(str(row.get("f104", ""))),
                    "down_count": _to_float(str(row.get("f105", ""))),
                    "leader_name": row.get("f128") or "",
                    "leader_code": row.get("f140") or "",
                }
            )

        # 3) 成分股聚合
        for code in SEMI_BOARD_CODES:
            if code not in boards:
                continue
            prefix = BOARD_INDICATOR_PREFIX.get(code)
            if prefix is None:
                # taxonomy 没有该板块的指标码，明细留 records 即可
                continue
            try:
                constituents = self._clist(ctx, host, f"b:{code}", _CONSTITUENT_FIELDS)
            except Exception as exc:  # noqa: BLE001 —— 单个板块失败不影响其它板块
                logger.warning("东财成分股抓取失败 %s: %s", code, exc)
                continue
            ctx.capture(f"eastmoney_constituents_{code}", str(constituents)[:400000])
            if not constituents:
                continue
            self._emit_board_metrics(
                result, prefix, code, boards[code], constituents, host, retrieved
            )

        # 4) 主板块指数日K
        try:
            klines = self._board_index_kline(ctx, host, MAIN_BOARD)
        except Exception as exc:  # noqa: BLE001 —— 指数失败不影响上面已取到的数据
            logger.warning("东财板块指数抓取失败 %s: %s", MAIN_BOARD, exc)
            klines = []
        for row in klines:
            parts = str(row).split(",")
            if len(parts) < 3:
                continue
            trade_date = parts[0]
            close = _to_float(parts[2])  # 字段序：日期,开,收,高,低,成交量,成交额,涨跌幅%
            if close is None:
                continue
            result.observations.append(
                Observation(
                    indicator_code="sector.semi.index",
                    period=trade_date,
                    period_type="actual",
                    value_num=close,
                    value_text=f"半导体板块指数收盘 {close}",
                    unit="点",
                    raw_text=str(row),
                    source_name="东方财富",
                    source_url=f"https://{host}/api/qt/stock/kline/get",
                    tier=TIER_PROXY,
                    retrieved_at=retrieved,
                )
            )

        result.ok = bool(result.observations or result.records)
        if not result.ok:
            result.error = "东财板块未产出任何观测值或明细"
        return result

    def _emit_board_metrics(
        self,
        result: CollectResult,
        prefix: str,
        board_code: str,
        board_row: dict,
        constituents: List[dict],
        host: str,
        retrieved: datetime,
    ) -> None:
        """按成分股汇总出一个板块的估值与财务指标。"""
        total_mv = 0.0
        total_np = 0.0
        total_equity = 0.0
        total_revenue = 0.0
        gross_sum = 0.0
        gross_count = 0
        revenue_yoy_sum = 0.0
        revenue_yoy_count = 0
        stock_count = 0

        for item in constituents:
            mv = _to_float(str(item.get("f20", "")))
            np_ = _to_float(str(item.get("f45", "")))
            pb = _to_float(str(item.get("f23", "")))
            revenue = _to_float(str(item.get("f40", "")))
            gross = _to_float(str(item.get("f49", "")))
            revenue_yoy = _to_float(str(item.get("f41", "")))
            if mv is None or mv <= 0:
                continue
            stock_count += 1
            total_mv += mv
            if np_ is not None:
                total_np += np_
            if revenue is not None:
                total_revenue += revenue
            if pb is not None and pb > 0:
                # 净资产 = 总市值 / PB；用它做 PB 的聚合分母
                total_equity += mv / pb
            if gross is not None:
                gross_sum += gross
                gross_count += 1
            if revenue_yoy is not None:
                revenue_yoy_sum += revenue_yoy
                revenue_yoy_count += 1

        if stock_count == 0:
            return

        board_name = board_row.get("f14") or SEMI_BOARD_CODES.get(board_code, "")
        url = f"https://{host}/api/qt/clist/get"

        # 聚合 PE：总市值合计 ÷ 净利润合计。
        # 不能用成分股 PE 的算术平均 —— 亏损股的负 PE 会把平均值彻底带偏。
        #
        # **指标码归属**：``sector.semi.*`` 只归主板块 BK1036 用；
        # 其它板块用各自的前缀（equipment / material / package），
        # 且 taxonomy 只为它们定义了 ``revenue_yoy``，所以不落 pe/pb/毛利率，
        # 避免不同板块的同名指标混进同一条序列。
        is_main = prefix == "sector.semi"
        if total_np > 0 and is_main:
            value = total_mv / total_np
            result.observations.append(
                Observation(
                    indicator_code="sector.semi.pe_ttm",
                    period=self._period_for(board_row),
                    period_type="actual",
                    value_num=value,
                    value_text=f"{board_name} 板块 PE(总市值/净利润) {value:.2f}",
                    unit="倍",
                    raw_text=(
                        f"{board_name}({board_code}) {stock_count} 只成分股："
                        f"总市值 {total_mv:,.0f} 元 / 净利润 {total_np:,.0f} 元 = {value:.2f} 倍"
                    ),
                    source_name="东方财富",
                    source_url=url,
                    tier=TIER_PROXY,
                    retrieved_at=retrieved,
                )
            )

        # 聚合 PB：总市值合计 ÷ 净资产合计（净资产由 PB 反推）
        if total_equity > 0 and is_main:
            value = total_mv / total_equity
            result.observations.append(
                Observation(
                    indicator_code="sector.semi.pb_mrq",
                    period=self._period_for(board_row),
                    period_type="actual",
                    value_num=value,
                    value_text=f"{board_name} 板块 PB(总市值/净资产) {value:.2f}",
                    unit="倍",
                    raw_text=(
                        f"{board_name}({board_code}) {stock_count} 只成分股："
                        f"总市值 {total_mv:,.0f} 元 / 净资产 {total_equity:,.0f} 元 = {value:.2f} 倍"
                    ),
                    source_name="东方财富",
                    source_url=url,
                    tier=TIER_PROXY,
                    retrieved_at=retrieved,
                )
            )

        if gross_count and is_main:
            value = gross_sum / gross_count
            result.observations.append(
                Observation(
                    indicator_code="sector.semi.gross_margin",
                    period=self._period_for(board_row),
                    period_type="actual",
                    value_num=value,
                    value_text=f"{board_name} 板块平均毛利率 {value:.2f}%",
                    unit="%",
                    raw_text=(
                        f"{board_name}({board_code}) {gross_count} 只有毛利率数据的成分股算术平均："
                        f"{value:.2f}%"
                    ),
                    source_name="东方财富",
                    source_url=url,
                    tier=TIER_PROXY,
                    retrieved_at=retrieved,
                )
            )

        # 营收同比：主板块用 sector.semi.revenue_yoy，
        # 其它板块用各自前缀下的 revenue_yoy（taxonomy 里只有这几个存在）
        revenue_indicator = "sector.semi.revenue_yoy" if is_main else f"{prefix}.revenue_yoy"
        if revenue_yoy_count and revenue_indicator in _PREFIX_INDICATORS.get(prefix, ()):
            value = revenue_yoy_sum / revenue_yoy_count
            result.observations.append(
                Observation(
                    indicator_code=revenue_indicator,
                    period=self._period_for(board_row),
                    period_type="actual",
                    value_num=value,
                    value_text=f"{board_name} 板块平均营收同比 {value:.2f}%",
                    unit="%",
                    raw_text=(
                        f"{board_name}({board_code}) {revenue_yoy_count} 只有营收同比数据的成分股算术平均："
                        f"{value:.2f}%"
                    ),
                    source_name="东方财富",
                    source_url=url,
                    tier=TIER_PROXY,
                    retrieved_at=retrieved,
                )
            )

        # 合计口径的营收/净利润放到 records（taxonomy 里没有对应指标码）
        result.records.append(
            {
                "board_code": board_code,
                "board_name": board_name,
                "stock_count": stock_count,
                "total_mv": total_mv,
                "total_revenue": total_revenue,
                "total_netprofit": total_np,
                "avg_gross_margin": gross_sum / gross_count if gross_count else None,
                "avg_revenue_yoy": revenue_yoy_sum / revenue_yoy_count if revenue_yoy_count else None,
            }
        )

    @staticmethod
    def _period_for(board_row: dict) -> str:
        """板块观测的期间。

        板块列表接口不带交易日期，财务指标取的是最新报告期（季频），
        估值指标则是日频快照。这里统一用抓取日期作为期间，
        财务指标额外在 ``raw_text`` 里带上口径说明。
        """
        return datetime.now().strftime("%Y-%m-%d")

    @staticmethod
    def _index_period(trade_date: str) -> str:
        """板块指数的期间就是 K 线里的交易日。"""
        return trade_date


class TongHuaShunSectorSource(SemiSource):
    """同花顺行业板块汇总：含**板块资金净流入**（免费源里唯一的板块级资金流）。"""

    name = "ths_sector"
    tier = TIER_PROXY

    #: 同花顺页面是 GBK 编码。
    ENCODING = "gbk"

    def collect(self, ctx: CollectContext) -> CollectResult:
        result = CollectResult(source_name=self.name, tier=self.tier)
        try:
            return self._collect(ctx, result)
        except Exception as exc:  # noqa: BLE001 —— 单源失败必须被隔离
            logger.warning("同花顺板块采集失败: %s", exc)
            result.ok = False
            result.error = f"同花顺板块采集异常: {exc}"
            return result

    def _collect(self, ctx: CollectContext, result: CollectResult) -> CollectResult:
        host = ctx.host("ths", "q.10jqka.com.cn")
        url = f"https://{host}/thshy/"
        try:
            page = ctx.http.get_text(url, encoding=self.ENCODING, headers={"Referer": url})
        except Exception as exc:  # noqa: BLE001 —— 单页失败由调用方记录
            logger.warning("同花顺行业板块页抓取失败: %s", exc)
            result.ok = False
            result.error = f"同花顺行业板块页抓取失败: {exc}"
            return result
        ctx.capture("ths_sector_thshy", page)

        tables = _parse_html_tables(page)
        if not tables:
            result.ok = False
            result.error = "同花顺行业板块页未解析到表格（页面结构可能已变化）"
            return result

        # 汇总表行数最多，取行数最多的那张
        table = max(tables, key=len)
        headers = table[0]
        name_col = _find_column(headers, ("板块",))
        change_col = _find_column(headers, ("涨跌幅",))
        amount_col = _find_column(headers, ("总成交额",))
        flow_col = _find_column(headers, ("净流入",))
        up_col = _find_column(headers, ("上涨家数",))
        down_col = _find_column(headers, ("下跌家数",))
        leader_col = _find_column(headers, ("领涨股",))
        if name_col < 0:
            result.ok = False
            result.error = "同花顺行业板块表未找到「板块」列，表头可能已变化"
            return result

        retrieved = ctx.now or datetime.now()
        for row in table[1:]:
            if len(row) <= name_col:
                continue
            board_name = row[name_col].strip()
            if board_name not in THS_SEMI_BOARDS:
                continue

            def cell(index: int) -> str:
                if 0 <= index < len(row):
                    return row[index]
                return ""

            change_pct = _to_float(cell(change_col))
            amount = _to_float(cell(amount_col))
            flow = _to_float(cell(flow_col))
            up_count = _to_float(cell(up_col))
            down_count = _to_float(cell(down_col))

            detail = {
                "board_name": board_name,
                "change_pct": change_pct,
                "turnover_yi": amount,
                "net_inflow_yi": flow,
                "up_count": up_count,
                "down_count": down_count,
                "leader": cell(leader_col),
            }
            result.records.append(detail)

            # 只有主板块「半导体」落成观测值 —— taxonomy 只定义了一个资金流指标码
            if board_name == THS_MAIN_BOARD and flow is not None:
                result.observations.append(
                    Observation(
                        indicator_code="sector.semi.capital_flow",
                        period=retrieved.strftime("%Y-%m-%d"),
                        period_type="actual",
                        value_num=flow,
                        value_text=f"{board_name} 板块资金净流入 {flow} 亿元",
                        unit="亿元",
                        raw_text=(
                            f"{board_name} 涨跌幅 {cell(change_col)}%、"
                            f"成交额 {cell(amount_col)} 亿元、净流入 {cell(flow_col)} 亿元、"
                            f"上涨 {cell(up_col)} 家 / 下跌 {cell(down_col)} 家"
                        ),
                        source_name="同花顺",
                        source_url=url,
                        tier=TIER_PROXY,
                        retrieved_at=retrieved,
                    )
                )

        result.ok = bool(result.records)
        if not result.ok:
            result.error = "同花顺行业板块表未匹配到任何半导体相关板块"
        return result
