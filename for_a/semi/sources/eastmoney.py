"""东方财富产业数据采集器。

三个接口，都走 ``datacenter-web.eastmoney.com/api/data/v1/get`` 这个 JSON 网关：

* ``RPT_LICO_FN_CPD`` —— 主要财务指标，多季度（营收/净利/毛利率/ROE/同比环比）
* ``RPT_VALUEANALYSIS_DET`` —— 估值日频序列（PE_TTM/PB/PS/市值）
* ``RPT_F10_FINANCE_G*`` —— 三张报表（存货/在建工程/研发费用/购建固定资产=capex）

字段语义要点（已实测）：

* ``XSMLL`` 是销售毛利率（%），``WEIGHTAVG_ROE`` 是加权 ROE（%），
  ``YSTZ``/``SJLTZ`` 是营收/净利同比（%），``YSHZ``/``SJLHZ`` 是环比（%）。
* 三张报表用 ``SECUCODE``（带市场后缀）+ ``REPORT_DATE`` 过滤，
  而主要指标用 ``SECURITY_CODE``（纯 6 位）过滤 —— 两者不能混用。
* ``CONSTRUCT_LONG_ASSET`` 是「购建固定资产、无形资产和其他长期资产支付的现金」，
  是 capex 的现金口径；``INVENTORY`` 是存货；``CIP`` 是在建工程。

注意：``emweb.securities.eastmoney.com`` 的 F10 路径在当前环境返回的是「无F10资料」
HTML 假数据，不能用；报表名拼错会返回「报表配置不存在」（code 9501）。
"""

from __future__ import annotations

import logging
import re
from datetime import datetime
from typing import Dict, List, Optional, Tuple

from ..models import TIER_PROXY, Observation
from .base import CollectContext, CollectResult, SemiSource

logger = logging.getLogger(__name__)

API_PATH = "/api/data/v1/get"
REFERER = "https://data.eastmoney.com/"

REPORT_MAIN = "RPT_LICO_FN_CPD"
REPORT_VALUATION = "RPT_VALUEANALYSIS_DET"
REPORT_BALANCE = "RPT_F10_FINANCE_GBALANCE"
REPORT_INCOME = "RPT_F10_FINANCE_GINCOME"
REPORT_CASHFLOW = "RPT_F10_FINANCE_GCASHFLOW"

#: A 股代码 -> 带市场后缀的 SECUCODE。三张报表要用后者。
_SUFFIX = {"SH": ".SH", "SZ": ".SZ", "BJ": ".BJ"}


def to_seccucode(code: str) -> str:
    """``002049.SZ`` 或 ``002049`` -> ``002049.SZ``。"""
    if "." in code:
        return code
    digits = code[:6]
    if digits.startswith(("60", "68", "9")):
        return digits + ".SH"
    if digits.startswith(("4", "8")):
        return digits + ".BJ"
    return digits + ".SZ"


def _build_filter(code: str, extra: Optional[Dict[str, str]] = None) -> str:
    """构造 ``filter`` 表达式。注意值里的引号要按 JSON 风格转义。"""
    parts = [f'(SECURITY_CODE="{code}")']
    for key, value in (extra or {}).items():
        parts.append(f"({key}='{value}')")
    return "".join(parts)


def _query(ctx: CollectContext, host: str, params: Dict[str, str]) -> Optional[dict]:
    """调用东财数据网关。"""
    url = f"https://{host}{API_PATH}"
    try:
        payload = ctx.http.get_json(url, params=params, headers={"Referer": REFERER})
    except Exception as exc:  # noqa: BLE001 —— 单次查询失败由调用方处理
        logger.warning("东财数据查询失败 %s: %s", params.get("reportName"), exc)
        return None
    if not isinstance(payload, dict):
        return None
    result = payload.get("result")
    if not isinstance(result, dict):
        logger.warning("东财数据查询无 result: %s", params.get("reportName"))
        return None
    return result


def _rows(result: Optional[dict]) -> List[dict]:
    if not result:
        return []
    data = result.get("data")
    return data if isinstance(data, list) else []


def _report_period(row: dict) -> str:
    """把报告期归一成 ``2026Q3`` 这样的可比较格式。

    主要指标表用 ``REPORTDATE``，三张报表用 ``REPORT_DATE``，两者都要认。
    """
    raw = str(row.get("REPORTDATE") or row.get("REPORT_DATE") or "")
    match = re.match(r"(\d{4})-(\d{2})-(\d{2})", raw)
    if not match:
        return raw[:10]
    year, month, _ = match.groups()
    quarter = (int(month) - 1) // 3 + 1
    return f"{year}Q{quarter}"


class EastmoneyFundamentalsSource(SemiSource):
    """主要财务指标（多季度），用于板块盈利周期与公司经营表现。"""

    name = "eastmoney_fundamentals"
    tier = TIER_PROXY

    def collect(self, ctx: CollectContext) -> CollectResult:
        result = CollectResult(source_name=self.name, tier=self.tier)
        host = ctx.host("datacenter", "datacenter-web.eastmoney.com")
        codes = ctx.hosts.get("codes") or []
        for code in codes:
            digits = code.split(".")[0]
            params = {
                "reportName": REPORT_MAIN,
                "columns": "ALL",
                "filter": _build_filter(digits),
                "pageNumber": "1",
                "pageSize": "8",
                "sortColumns": "REPORTDATE",
                "sortTypes": "-1",
                "source": "WEB",
                "client": "WEB",
            }
            payload = _query(ctx, host, params)
            if payload is None:
                continue
            ctx.capture(f"eastmoney_main_{digits}", str(payload)[:200000])
            for row in _rows(payload):
                period = _report_period(row)
                revenue = row.get("TOTAL_OPERATE_INCOME")
                gross = row.get("XSMLL")
                obs = Observation(
                    indicator_code=f"company.{digits}.revenue",
                    period=period,
                    period_type="actual",
                    value_num=revenue if isinstance(revenue, (int, float)) else None,
                    value_text=f"营收 {revenue}",
                    unit="元",
                    raw_text=str(row.get("DATATYPE") or ""),
                    source_name="东方财富",
                    source_url=ctx.host("datacenter", "datacenter-web.eastmoney.com"),
                    tier=self.tier,
                    retrieved_at=ctx.now or datetime.now(),
                )
                result.observations.append(obs)
                if isinstance(gross, (int, float)):
                    result.observations.append(
                        Observation(
                            indicator_code=f"company.{digits}.gross_margin",
                            period=period,
                            period_type="actual",
                            value_num=gross,
                            value_text=f"毛利率 {gross}%",
                            unit="%",
                            raw_text=f"{row.get('DATATYPE')} 毛利率 {gross}%",
                            source_name="东方财富",
                            source_url=host,
                            tier=self.tier,
                            retrieved_at=ctx.now or datetime.now(),
                        )
                    )
                yoy = row.get("YSTZ")
                if isinstance(yoy, (int, float)):
                    result.observations.append(
                        Observation(
                            indicator_code=f"company.{digits}.revenue_yoy",
                            period=period,
                            period_type="actual",
                            value_num=yoy,
                            value_text=f"营收同比 {yoy}%",
                            unit="%",
                            raw_text=f"{row.get('DATATYPE')} 营收同比 {yoy}%",
                            source_name="东方财富",
                            source_url=host,
                            tier=self.tier,
                            retrieved_at=ctx.now or datetime.now(),
                        )
                    )
        result.ok = bool(result.observations)
        if not result.ok:
            result.error = "未取到财务指标数据"
        return result


class EastmoneyValuationSource(SemiSource):
    """估值日频序列，用于估值分位。"""

    name = "eastmoney_valuation"
    tier = TIER_PROXY

    def collect(self, ctx: CollectContext) -> CollectResult:
        result = CollectResult(source_name=self.name, tier=self.tier)
        host = ctx.host("datacenter", "datacenter-web.eastmoney.com")
        for code in ctx.hosts.get("codes") or []:
            digits = code.split(".")[0]
            params = {
                "reportName": REPORT_VALUATION,
                "columns": "ALL",
                "filter": _build_filter(digits),
                "pageNumber": "1",
                "pageSize": "120",
                "sortColumns": "TRADE_DATE",
                "sortTypes": "-1",
                "source": "WEB",
                "client": "WEB",
            }
            payload = _query(ctx, host, params)
            if payload is None:
                continue
            ctx.capture(f"eastmoney_valuation_{digits}", str(payload)[:200000])
            for row in _rows(payload):
                trade_date = str(row.get("TRADE_DATE") or "")[:10]
                if not trade_date:
                    continue
                for field, indicator in (
                    ("PE_TTM", "pe_ttm"),
                    ("PB_MRQ", "pb_mrq"),
                    ("PS_TTM", "ps_ttm"),
                ):
                    value = row.get(field)
                    if not isinstance(value, (int, float)) or value <= 0:
                        continue
                    result.observations.append(
                        Observation(
                            indicator_code=f"company.{digits}.{indicator}",
                            period=trade_date,
                            period_type="actual",
                            value_num=float(value),
                            value_text=f"{field} {value}",
                            unit="倍",
                            raw_text=f"{trade_date} {field}={value}",
                            source_name="东方财富",
                            source_url=host,
                            tier=self.tier,
                            retrieved_at=ctx.now or datetime.now(),
                        )
                    )
        result.ok = bool(result.observations)
        if not result.ok:
            result.error = "未取到估值数据"
        return result


class EastmoneyFinancialsSource(SemiSource):
    """三张报表：存货、在建工程、研发费用、资本开支。"""

    name = "eastmoney_financials"
    tier = TIER_PROXY

    #: 报表 -> (字段, 指标后缀, 单位, 中文名)
    _FIELDS: Tuple[Tuple[str, str, str, str], ...] = (
        (REPORT_BALANCE, "INVENTORY", "inventory", "元", "存货"),
        (REPORT_BALANCE, "CIP", "cip", "元", "在建工程"),
        (REPORT_BALANCE, "FIXED_ASSET", "fixed_asset", "元", "固定资产"),
        (REPORT_INCOME, "RESEARCH_EXPENSE", "rnd", "元", "研发费用"),
        (REPORT_CASHFLOW, "CONSTRUCT_LONG_ASSET", "capex", "元", "资本开支"),
    )

    def collect(self, ctx: CollectContext) -> CollectResult:
        result = CollectResult(source_name=self.name, tier=self.tier)
        host = ctx.host("datacenter", "datacenter-web.eastmoney.com")
        for code in ctx.hosts.get("codes") or []:
            seccucode = to_seccucode(code)
            digits = seccucode.split(".")[0]
            for report, field, suffix, unit, label in self._FIELDS:
                params = {
                    "reportName": report,
                    "columns": "ALL",
                    "filter": f'(SECUCODE="{seccucode}")',
                    "pageNumber": "1",
                    "pageSize": "8",
                    "sortColumns": "REPORT_DATE",
                    "sortTypes": "-1",
                    "source": "WEB",
                    "client": "WEB",
                }
                payload = _query(ctx, host, params)
                if payload is None:
                    continue
                for row in _rows(payload):
                    value = row.get(field)
                    if not isinstance(value, (int, float)):
                        continue
                    period = _report_period(row)
                    result.observations.append(
                        Observation(
                            indicator_code=f"company.{digits}.{suffix}",
                            period=period,
                            period_type="actual",
                            value_num=float(value),
                            value_text=f"{label} {value}",
                            unit=unit,
                            raw_text=f"{row.get('REPORT_DATE')} {label}={value}",
                            source_name="东方财富",
                            source_url=host,
                            tier=self.tier,
                            retrieved_at=ctx.now or datetime.now(),
                        )
                    )
        result.ok = bool(result.observations)
        if not result.ok:
            result.error = "未取到三张报表数据"
        return result
