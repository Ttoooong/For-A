"""东方财富半导体板块数据源。

从东财 push2 接口获取半导体板块估值指标（PE/PB/毛利率/资产负债率/资金流向等），
属 TIER_PROXY 层。主用 push2test.eastmoney.com，镜像回退到 push2.eastmoney.com。
"""

from __future__ import annotations

import json
import logging
import re
from datetime import datetime
from typing import List, Optional

from .base import CollectContext, CollectResult, SemiSource
from ..models import Observation, PERIOD_ACTUAL, SourceStatus, TIER_PROXY
from ..taxonomy import SEMI_BOARD_CODES

logger = logging.getLogger(__name__)

# 东财板块接口字段
_FIELDS = ",".join([
    "f43",   # 最新价
    "f49",   # 毛利率 ×100
    "f57",   # 代码
    "f58",   # 名称
    "f62",   # 主力净流入
    "f162",  # 市盈率(动) ×100
    "f167",  # 市净率 ×100
    "f168",  # 换手率 ×100
    "f170",  # 涨跌幅 ×100
    "f173",  # 资产负债率 ×100
])

# 默认主机与镜像
_DEFAULT_HOST = "https://push2test.eastmoney.com"
_DEFAULT_MIRROR = "https://push2.eastmoney.com"
_ENDPOINT = "/api/qt/stock/get"
_REFERER = "https://quote.eastmoney.com/"


class SectorSource(SemiSource):
    """东方财富半导体板块估值数据源。"""

    name = "sector"

    def run(self, ctx: CollectContext) -> CollectResult:
        """抓取半导体各子板块估值指标。"""
        try:
            host = ctx.host_map.get("sector", _DEFAULT_HOST)
            mirror = ctx.mirror_map.get("sector", _DEFAULT_MIRROR)
            observations = []
            for board_code, board_name in SEMI_BOARD_CODES.items():
                obs = self._fetch_sector(ctx, host, mirror, board_code, board_name)
                observations.extend(obs)
            if not observations:
                return CollectResult(
                    source_status=SourceStatus(
                        source=self.name, ok=True, detail="未获取到板块数据"
                    )
                )
            return CollectResult(
                observations=observations,
                source_status=SourceStatus(source=self.name, ok=True),
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("板块数据采集失败: %s", exc)
            return CollectResult(
                source_status=SourceStatus(
                    source=self.name, ok=False, detail=str(exc)
                )
            )

    def _fetch_sector(
        self,
        ctx: CollectContext,
        host: str,
        mirror: str,
        board_code: str,
        board_name: str,
    ) -> List[Observation]:
        """抓取单个板块的估值指标。"""
        secid = f"90.{board_code}"
        params = {"secid": secid, "fields": _FIELDS}
        payload = None
        for base_url in (host, mirror):
            try:
                payload = ctx.client.get_json(
                    f"{base_url}{_ENDPOINT}",
                    params=params,
                    headers={"Referer": _REFERER},
                )
                if payload and payload.get("data"):
                    break
            except Exception as exc:  # noqa: BLE001
                logger.debug("板块 %s 镜像 %s 失败: %s", board_code, base_url, exc)
        if not payload or not payload.get("data"):
            return []
        data = payload["data"]
        now = datetime.now().isoformat(timespec="seconds")
        period = datetime.now().strftime("%Y-%m")
        source_url = f"{host}{_ENDPOINT}?secid={secid}"
        observations: List[Observation] = []

        def scaled(key: str) -> Optional[float]:
            raw = data.get(key)
            if raw in (None, "-"):
                return None
            try:
                return float(raw) / 100.0
            except (TypeError, ValueError):
                return None

        def as_float(key: str) -> Optional[float]:
            raw = data.get(key)
            if raw in (None, "-"):
                return None
            try:
                return float(raw)
            except (TypeError, ValueError):
                return None

        # PE
        pe = scaled("f162")
        if pe is not None:
            observations.append(Observation(
                indicator_code="sector_pe", period=period,
                period_type=PERIOD_ACTUAL, value=pe, unit="",
                source="东方财富", source_url=source_url, tier=TIER_PROXY,
                collected_at=now, note=board_name,
            ))
        # PB
        pb = scaled("f167")
        if pb is not None:
            observations.append(Observation(
                indicator_code="sector_pb", period=period,
                period_type=PERIOD_ACTUAL, value=pb, unit="",
                source="东方财富", source_url=source_url, tier=TIER_PROXY,
                collected_at=now, note=board_name,
            ))
        # 毛利率
        gm = scaled("f49")
        if gm is not None:
            observations.append(Observation(
                indicator_code="sector_gross_margin", period=period,
                period_type=PERIOD_ACTUAL, value=gm, unit="%",
                source="东方财富", source_url=source_url, tier=TIER_PROXY,
                collected_at=now, note=board_name,
            ))
        # 资产负债率
        dr = scaled("f173")
        if dr is not None:
            observations.append(Observation(
                indicator_code="sector_debt_ratio", period=period,
                period_type=PERIOD_ACTUAL, value=dr, unit="%",
                source="东方财富", source_url=source_url, tier=TIER_PROXY,
                collected_at=now, note=board_name,
            ))
        # 主力净流入（亿元）
        inflow = as_float("f62")
        if inflow is not None:
            observations.append(Observation(
                indicator_code="sector_net_inflow", period=period,
                period_type=PERIOD_ACTUAL, value=round(inflow / 1e8, 2), unit="亿",
                source="东方财富", source_url=source_url, tier=TIER_PROXY,
                collected_at=now, note=board_name,
            ))
        # 换手率
        tr = scaled("f168")
        if tr is not None:
            observations.append(Observation(
                indicator_code="sector_turnover_rate", period=period,
                period_type=PERIOD_ACTUAL, value=tr, unit="%",
                source="东方财富", source_url=source_url, tier=TIER_PROXY,
                collected_at=now, note=board_name,
            ))
        return observations
