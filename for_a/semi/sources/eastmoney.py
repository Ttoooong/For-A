"""东方财富公司财务数据源。

从东财 datacenter API 获取半导体核心公司的财务指标（营收/净利润/毛利率/PE/PB/ROE 等），
属 TIER_PROXY 层。仅抓取 A 股公司（COMPANIES 中 market="A"）。
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import List, Optional

from .base import CollectContext, CollectResult, SemiSource
from ..models import Observation, PERIOD_ACTUAL, SourceStatus, TIER_PROXY
from ..taxonomy import COMPANIES

logger = logging.getLogger(__name__)

_DEFAULT_HOST = "https://datacenter-web.eastmoney.com"
_DEFAULT_MIRROR = "https://datacenter.eastmoney.com"
_ENDPOINT = "/api/data/v1/get"
_REFERER = "https://data.eastmoney.com/"

# 财务指标映射：东财报表字段 -> indicator_code
_FINANCIAL_FIELDS = {
    "OPERATE_INCOME": ("company_revenue", "亿"),
    "PARENT_NETPROFIT": ("company_net_profit", "亿"),
    "GROSS_PROFIT_RATIO": ("company_gross_margin", "%"),
    "ROE_DILUTED": ("company_roe", "%"),
    "DEBT_ASSET_RATIO": ("company_debt_ratio", "%"),
    "INVENTORY": ("company_inventory", "亿"),
    "ACCOUNTS_RECE": ("company_receivable", "亿"),
    "RD_EXPENSE_RATIO": ("company_rnd_ratio", "%"),
}

# 估值指标接口（实时行情接口）
_QUOTE_FIELDS = ",".join([
    "f57",   # 代码
    "f58",   # 名称
    "f162",  # 市盈率(动) ×100
    "f167",  # 市净率 ×100
])

_QUOTE_HOST = "https://push2test.eastmoney.com"
_QUOTE_ENDPOINT = "/api/qt/stock/get"
_EASTMONEY_MARKET_PREFIX = {"SH": "1", "SZ": "0", "BJ": "0"}


class EastmoneySource(SemiSource):
    """东方财富公司财务数据源。"""

    name = "eastmoney"

    def run(self, ctx: CollectContext) -> CollectResult:
        """抓取 A 股半导体公司财务与估值指标。"""
        try:
            host = ctx.host_map.get("eastmoney", _DEFAULT_HOST)
            mirror = ctx.mirror_map.get("eastmoney", _DEFAULT_MIRROR)
            observations: List[Observation] = []
            # 仅取 A 股公司
            a_share = {
                code: info for code, info in COMPANIES.items()
                if info.get("market") == "A"
            }
            for code, info in a_share.items():
                obs = self._fetch_financials(ctx, host, mirror, code, info["name"])
                observations.extend(obs)
                obs_quote = self._fetch_quote(ctx, code, info["name"])
                observations.extend(obs_quote)
            if not observations:
                return CollectResult(
                    source_status=SourceStatus(
                        source=self.name, ok=True, detail="未获取到公司财务数据"
                    )
                )
            return CollectResult(
                observations=observations,
                source_status=SourceStatus(source=self.name, ok=True),
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("东财公司财务采集失败: %s", exc)
            return CollectResult(
                source_status=SourceStatus(
                    source=self.name, ok=False, detail=str(exc)
                )
            )

    def _fetch_financials(
        self,
        ctx: CollectContext,
        host: str,
        mirror: str,
        code: str,
        company_name: str,
    ) -> List[Observation]:
        """抓取单家公司财务报表数据。"""
        market = self._guess_market(code)
        secid = f"{market}.{code}"
        params = {
            "sortColumns": "REPORT_DATE",
            "sortTypes": "-1",
            "pageSize": "4",
            "pageNumber": "1",
            "reportName": "RPT_LICO_FN_CPD",
            "columns": "ALL",
            "filter": f'(SECUCODE="{secid}")',
        }
        payload = None
        for base_url in (host, mirror):
            try:
                payload = ctx.client.get_json(
                    f"{base_url}{_ENDPOINT}",
                    params=params,
                    headers={"Referer": _REFERER},
                )
                if payload and payload.get("result"):
                    break
            except Exception as exc:  # noqa: BLE001
                logger.debug("东财财务 %s 镜像 %s 失败: %s", code, base_url, exc)
        if not payload or not payload.get("result"):
            return []
        result = payload["result"]
        rows = result.get("data") or []
        if not rows:
            return []
        row = rows[0]  # 取最新一期
        now = datetime.now().isoformat(timespec="seconds")
        report_date = str(row.get("REPORT_DATE") or "")[:10] or datetime.now().strftime("%Y-%m")
        observations: List[Observation] = []
        for field, (indicator_code, unit) in _FINANCIAL_FIELDS.items():
            raw = row.get(field)
            if raw in (None, "-"):
                continue
            try:
                value = float(raw)
            except (TypeError, ValueError):
                continue
            # 营收/净利润/存货/应收的单位转换为亿元
            if indicator_code in ("company_revenue", "company_net_profit",
                                  "company_inventory", "company_receivable"):
                value = round(value / 1e8, 2)
            # 毛利率/ROE/资产负债率/研发费用率已是百分比
            observations.append(Observation(
                indicator_code=indicator_code,
                period=report_date,
                period_type=PERIOD_ACTUAL,
                value=value,
                unit=unit,
                source="东方财富",
                source_url=f"{host}{_ENDPOINT}",
                tier=TIER_PROXY,
                collected_at=now,
                note=company_name,
            ))
        return observations

    def _fetch_quote(
        self,
        ctx: CollectContext,
        code: str,
        company_name: str,
    ) -> List[Observation]:
        """抓取实时估值指标（PE/PB）。"""
        market = self._guess_market(code)
        secid = f"{market}.{code}"
        params = {"secid": secid, "fields": _QUOTE_FIELDS}
        now = datetime.now().isoformat(timespec="seconds")
        period = datetime.now().strftime("%Y-%m")
        observations: List[Observation] = []
        try:
            payload = ctx.client.get_json(
                f"{_QUOTE_HOST}{_QUOTE_ENDPOINT}",
                params=params,
                headers={"Referer": _REFERER},
            )
        except Exception as exc:  # noqa: BLE001
            logger.debug("东财估值 %s 失败: %s", code, exc)
            return []
        data = payload.get("data") if payload else None
        if not data:
            return []
        pe = self._scaled(data, "f162")
        pb = self._scaled(data, "f167")
        if pe is not None:
            observations.append(Observation(
                indicator_code="company_pe", period=period,
                period_type=PERIOD_ACTUAL, value=pe, unit="",
                source="东方财富", source_url=f"{_QUOTE_HOST}{_QUOTE_ENDPOINT}",
                tier=TIER_PROXY, collected_at=now, note=company_name,
            ))
        if pb is not None:
            observations.append(Observation(
                indicator_code="company_pb", period=period,
                period_type=PERIOD_ACTUAL, value=pb, unit="",
                source="东方财富", source_url=f"{_QUOTE_HOST}{_QUOTE_ENDPOINT}",
                tier=TIER_PROXY, collected_at=now, note=company_name,
            ))
        return observations

    @staticmethod
    def _scaled(data: dict, key: str) -> Optional[float]:
        raw = data.get(key)
        if raw in (None, "-"):
            return None
        try:
            return float(raw) / 100.0
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _guess_market(code: str) -> str:
        """按代码前缀推断东财市场前缀（1=沪, 0=深/北）。"""
        if code.startswith("6"):
            return "1"
        return "0"
