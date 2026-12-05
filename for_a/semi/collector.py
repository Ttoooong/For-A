"""半导体数据采集调度器。

SemiCollector 负责按序调度全部数据源、持久化采集结果、从现货价格快照
衍生观测值，并返回汇总摘要。单个数据源失败不影响整轮采集。
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Dict, List, Optional

from ..http import HttpClient
from .models import (
    Observation,
    PERIOD_ACTUAL,
    Price,
    SourceStatus,
    TIER_SPOT_QUOTE,
)
from .sources import SOURCE_NAMES, build_source, safe_run
from .sources.base import CollectContext, CollectResult
from .storage import SemiStorage

logger = logging.getLogger(__name__)

# 现货品种 -> indicator_code 映射
_DRAM_PREFIXES = ("DDR", "GDDR", "LPDDR")
_NAND_PREFIXES = ("NAND", "SLC", "MLC", "MicroSD")


class SemiCollector:
    """半导体数据采集调度器。"""

    def __init__(
        self,
        storage: SemiStorage,
        client: HttpClient,
        host_map: Optional[Dict[str, str]] = None,
    ) -> None:
        self.storage = storage
        self.client = client
        self.host_map: dict = host_map or {}
        # 镜像映射默认为空，由各数据源内部回退
        self.mirror_map: dict = {}

    def collect_all(self, include_history: bool = True) -> Dict[str, dict]:
        """调度全部数据源，保存结果并返回汇总摘要。"""
        ctx = CollectContext(
            client=self.client,
            host_map=self.host_map,
            mirror_map=self.mirror_map,
            include_history=include_history,
        )
        summary: Dict[str, dict] = {}
        for name in SOURCE_NAMES:
            summary[name] = self._collect_one(name, ctx)
        return summary

    def _collect_one(self, name: str, ctx: CollectContext) -> dict:
        """采集单个数据源并持久化结果。"""
        run_id = self.storage.start_run(name)
        try:
            source = build_source(name, self.client, self.host_map)
            result = safe_run(source, ctx)
            # 持久化采集结果
            obs_count = len(result.observations)
            price_count = len(result.prices)
            news_count = len(result.news)
            self.storage.save_observations(result.observations)
            self.storage.save_prices(result.prices)
            self.storage.save_news(result.news)
            # 从现货价格衍生观测值
            price_obs = self._observations_from_prices(result.prices)
            if price_obs:
                self.storage.save_observations(price_obs)
                obs_count += len(price_obs)
            # 源健康状态
            status = result.source_status or SourceStatus(source=name, ok=True)
            self.storage.save_source_status(status)
            ok = status.ok
            self.storage.finish_run(run_id, ok=ok, detail=status.detail)
            logger.info(
                "数据源 %s 采集完成: ok=%s obs=%d prices=%d news=%d",
                name, ok, obs_count, price_count, news_count,
            )
            return {
                "ok": ok,
                "observations": obs_count,
                "prices": price_count,
                "news": news_count,
            }
        except Exception as exc:  # noqa: BLE001
            logger.exception("数据源 %s 采集异常: %s", name, exc)
            self.storage.finish_run(run_id, ok=False, detail=str(exc))
            self.storage.save_source_status(
                SourceStatus(source=name, ok=False, detail=str(exc))
            )
            return {"ok": False, "observations": 0, "prices": 0, "news": 0}

    @staticmethod
    def _observations_from_prices(prices: List[Price]) -> List[Observation]:
        """从现货价格快照衍生观测值。

        将 DRAM 系品种均值映射到 dram_spot_price，
        NAND 系品种均值映射到 nand_spot_price。
        """
        if not prices:
            return []
        now = datetime.now().isoformat(timespec="seconds")
        period = datetime.now().strftime("%Y-%m")
        observations: List[Observation] = []

        dram_prices = [
            p for p in prices
            if p.price is not None
            and (
                "DRAM" in (p.note or "")
                or any(p.variety.startswith(prefix) for prefix in _DRAM_PREFIXES)
            )
        ]
        nand_prices = [
            p for p in prices
            if p.price is not None
            and (
                "NAND" in (p.note or "")
                or any(p.variety.startswith(prefix) for prefix in _NAND_PREFIXES)
            )
        ]

        if dram_prices:
            avg = sum(p.price for p in dram_prices) / len(dram_prices)  # type: ignore[arg-type]
            observations.append(Observation(
                indicator_code="dram_spot_price",
                period=period,
                period_type=PERIOD_ACTUAL,
                value=round(avg, 4),
                unit="USD",
                source="TrendForce",
                source_url="",
                tier=TIER_SPOT_QUOTE,
                collected_at=now,
                note=f"DRAM 现货均价（{len(dram_prices)} 个品种）",
            ))

        if nand_prices:
            avg = sum(p.price for p in nand_prices) / len(nand_prices)  # type: ignore[arg-type]
            observations.append(Observation(
                indicator_code="nand_spot_price",
                period=period,
                period_type=PERIOD_ACTUAL,
                value=round(avg, 4),
                unit="USD",
                source="TrendForce",
                source_url="",
                tier=TIER_SPOT_QUOTE,
                collected_at=now,
                note=f"NAND 现货均价（{len(nand_prices)} 个品种）",
            ))

        return observations
