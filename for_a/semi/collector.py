"""采集调度层。

职责边界很清楚：
* 采集器只管「取数 + 归一化」，不碰数据库；
* 这一层负责调度、落库、更新源健康状态、记录采集批次。

两条不可违背的规则：
1. **单源失败不中断整轮。** 一个源 403、403、500 都只影响它自己那一行状态。
2. **只落有溯源的观测。** 缺来源或缺期间的数据直接丢弃并计数，不能进库。

另外要处理一个容易被忽略的问题：现货价快照会累积成时间序列，而观测值是按
(指标, 期间) 幂等写入的。所以现货价落库后还要**同步生成观测值**，
否则价格监控页只有快照、没有序列，规则也无法判断「连续三期上涨」。
"""

from __future__ import annotations

import logging
import uuid
from datetime import datetime
from typing import Dict, List, Optional, Sequence

from ..http import HttpClient
from .models import Observation, SourceStatus
from .sources.base import CollectContext, CollectResult
from .storage import SemiStorage
from .sources import SOURCE_NAMES, build_source
from .sources.trendforce_spot import price_indicator_code
from .taxonomy import COMPANIES

logger = logging.getLogger(__name__)


class SemiCollector:
    """产业数据采集调度器。"""

    def __init__(
        self,
        storage: SemiStorage,
        http: Optional[HttpClient] = None,
        hosts: Optional[Dict[str, List[str]]] = None,
        codes: Optional[Sequence[str]] = None,
        capture_dir: Optional[str] = None,
    ) -> None:
        self.storage = storage
        self.http = http or HttpClient()
        self.hosts = dict(hosts or {})
        self.codes = list(codes or [])
        self.capture_dir = capture_dir

    def _context(self) -> CollectContext:
        hosts = dict(self.hosts)
        # 关注股票清单走 hosts 的特殊键，让采集器统一从 ctx 读。
        # 没显式配置时，从公司档案自动推导 A 股标的 ——
        # 否则财报/估值/公告这几个源会因为没有代码而无从采集。
        codes = list(self.codes) or [
            company.code
            for company in COMPANIES
            if company.market == "A" and "." in company.code
        ]
        hosts["codes"] = codes
        return CollectContext(
            http=self.http, hosts=hosts, capture_dir=self.capture_dir,
            now=datetime.now(),
        )

    def _price_observations(self, result: CollectResult) -> List[Observation]:
        """把现货价快照转成可落库的观测值。

        期间用 ``quote_time`` 的日期部分；同一物品同一报价时间只会写一条，
        重复采集同一时点会覆盖而不是追加。
        """
        observations: List[Observation] = []
        for price in result.prices:
            code = price_indicator_code(price.item)
            if code is None:
                continue
            # 期间取报价时间的日期部分。TrendForce 的报价时间戳带时分，
            # 但作为观测期只需要日期粒度 —— 同一物品一天一条。
            period = price.quote_time[:10] or datetime.now().strftime("%Y-%m-%d")
            raw = (
                f"{price.item} 均价 {price.avg} {price.currency}"
                f"（高 {price.high} 低 {price.low}，涨跌 {price.change_pct}%）"
            )
            observations.append(
                Observation(
                    indicator_code=code,
                    period=period,
                    period_type="actual",
                    value_num=price.avg,
                    value_text=f"{price.item} 均价 {price.avg} {price.currency}",
                    unit=price.currency,
                    raw_text=raw,
                    source_name=result.source_name,
                    source_url=price.source_url,
                    tier=result.tier,
                    confidence=0.9,
                    # 单位不在 HTML 里声明（页面 JS 中才有 currency='USD'），
                    # 属推断值，标记待人工复核。
                    flags="unit_basis_suspect",
                    retrieved_at=datetime.now(),
                )
            )
        return observations

    def _update_status(self, result: CollectResult) -> None:
        previous = self.storage.source_status_row(result.source_name)
        failures = previous["consecutive_failures"] if previous else 0
        obs_count = previous["obs_count"] if previous else 0
        if result.ok:
            failures = 0
            obs_count += result.output_count
        else:
            failures += 1
        self.storage.save_source_status(
            SourceStatus(
                source_name=result.source_name,
                last_ok_at=datetime.now().isoformat(timespec="seconds")
                if result.ok
                else (previous["last_ok_at"] if previous else None),
                last_error="" if result.ok else result.error[:500],
                consecutive_failures=failures,
                last_duration_ms=result.duration_ms,
                obs_count=obs_count,
            )
        )

    def run(
        self, source_names: Optional[Sequence[str]] = None
    ) -> Dict[str, CollectResult]:
        """跑一轮采集。返回每个源的结果信封。"""
        names = list(source_names) if source_names else list(SOURCE_NAMES)
        unknown = [n for n in names if n not in SOURCE_NAMES]
        if unknown:
            raise ValueError(f"未知的数据源: {', '.join(unknown)}")

        run_id = uuid.uuid4().hex[:12]
        self.storage.start_run(run_id)
        ctx = self._context()
        results: Dict[str, CollectResult] = {}
        ok_count = 0
        dropped = 0

        for name in names:
            try:
                source = build_source(name)
            except Exception as exc:  # noqa: BLE001 —— 构造失败也算单源失败
                logger.warning("采集器 %s 构造失败: %s", name, exc)
                result = CollectResult(
                    source_name=name, ok=False, error=f"构造失败: {exc}"
                )
                results[name] = result
                self._update_status(result)
                continue

            result = source.run(ctx)
            results[name] = result

            if result.ok:
                ok_count += 1
                try:
                    self._persist(result)
                except Exception as exc:  # noqa: BLE001 —— 落库失败不该算采集失败
                    logger.warning("采集器 %s 落库失败: %s", name, exc)
                    result.error = f"落库失败: {exc}"
            else:
                logger.warning("采集器 %s 失败: %s", name, result.error)

            self._update_status(result)

        summary = {
            "sources": len(names),
            "ok": ok_count,
            "failed": len(names) - ok_count,
            "observations": sum(len(r.observations) for r in results.values()),
            "prices": sum(len(r.prices) for r in results.values()),
            "news": sum(len(r.news) for r in results.values()),
            "dropped": dropped,
            "details": {
                name: {
                    "ok": r.ok,
                    "error": r.error,
                    "duration_ms": r.duration_ms,
                    "observations": len(r.observations),
                    "prices": len(r.prices),
                    "news": len(r.news),
                    "records": len(r.records),
                }
                for name, r in results.items()
            },
        }
        self.storage.finish_run(
            run_id, "ok" if ok_count == len(names) else "partial", summary
        )
        return results

    def _persist(self, result: CollectResult) -> None:
        """落库。缺溯源的观测直接丢弃。"""
        observations = [
            o
            for o in result.observations
            if o.indicator_code and o.period and o.source_name
        ]
        dropped = len(result.observations) - len(observations)
        if dropped:
            logger.warning(
                "采集器 %s 有 %s 条观测缺溯源，已丢弃", result.source_name, dropped
            )
        if observations:
            self.storage.save_observations(observations)

        if result.prices:
            self.storage.save_prices(result.prices)
            # 价格快照同时转成观测值，供规则判断趋势与序列展示。
            derived = self._price_observations(result)
            if derived:
                self.storage.save_observations(derived)

        if result.news:
            self.storage.save_news(result.news)
