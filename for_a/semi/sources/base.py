"""产业数据采集器的抽象基类与结果信封。

设计要点：

* **单源失败不拖垮整轮。** 采集器内部的异常一律被捕获，包成 ``CollectResult(ok=False)``，
  调度层只记录状态，不会因为某个源 403 就中断其它源。
* **主机与镜像写在配置里。** 代码里不出现域名，同一接口的多个可用主机做成列表，
  依次尝试、首个成功即用。沙箱里 ``push2.eastmoney.com`` 被拦而 ``push2test`` 可用，
  生产环境反过来 —— 这属于环境差异，不该写进代码。
* **只取数不落库。** 采集器返回归一化后的对象，落库由 ``for_a.semi.collector`` 统一做，
  这样每个源都能单独用固定报文做离线测试。
"""

from __future__ import annotations

import abc
import logging
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Dict, List, Optional

from ...http import HttpClient
from ..models import News, Observation, Price

logger = logging.getLogger(__name__)


@dataclass(slots=True)
class CollectContext:
    """采集上下文。``hosts`` 是「逻辑名 -> 主机候选列表」。"""

    http: HttpClient
    hosts: Dict[str, List[str]] = field(default_factory=dict)
    capture_dir: Optional[str] = None
    now: Optional[datetime] = None

    def host(self, key: str, default: str = "") -> str:
        """取该逻辑名的第一个主机候选。"""
        candidates = self.hosts.get(key) or []
        if candidates:
            return candidates[0]
        return default

    def host_candidates(self, key: str, default: str = "") -> List[str]:
        candidates = list(self.hosts.get(key) or [])
        if not candidates and default:
            candidates = [default]
        return candidates

    def capture(self, name: str, payload: str) -> None:
        """把原始报文落盘，供离线测试与人工复核。"""
        if not self.capture_dir or not payload:
            return
        try:
            import os

            os.makedirs(self.capture_dir, exist_ok=True)
            stamp = (self.now or datetime.now()).strftime("%Y%m%d_%H%M%S")
            path = os.path.join(self.capture_dir, f"{name}_{stamp}.txt")
            with open(path, "w", encoding="utf-8") as fp:
                fp.write(payload)
        except OSError as exc:  # noqa: BLE001 —— 留存报文失败不该影响采集
            logger.warning("原始报文留存失败 %s: %s", name, exc)


@dataclass(slots=True)
class CollectResult:
    """单个采集器的产出信封。"""

    source_name: str
    tier: str = "proxy"
    ok: bool = False
    observations: List[Observation] = field(default_factory=list)
    prices: List[Price] = field(default_factory=list)
    news: List[News] = field(default_factory=list)
    records: List[dict] = field(default_factory=list)
    error: str = ""
    duration_ms: int = 0

    @property
    def output_count(self) -> int:
        return len(self.observations) + len(self.prices) + len(self.news) + len(self.records)


class SemiSource(abc.ABC):
    """产业数据采集器。"""

    name: str = "semi"
    tier: str = "proxy"

    @abc.abstractmethod
    def collect(self, ctx: CollectContext) -> CollectResult:
        """取数并归一化。实现方必须捕获自身异常并返回 ok=False 的结果。"""

    def run(self, ctx: CollectContext) -> CollectResult:
        """带计时与异常隔离的执行包装。子类不应直接调用它。"""
        started = time.monotonic()
        try:
            result = self.collect(ctx)
        except Exception as exc:  # noqa: BLE001 —— 单源失败必须被隔离
            logger.warning("采集器 %s 失败: %s", self.name, exc)
            result = CollectResult(source_name=self.name, tier=self.tier, ok=False, error=str(exc))
        result.duration_ms = int((time.monotonic() - started) * 1000)
        if result.source_name == "semi":
            result.source_name = self.name
        if result.tier == "proxy":
            result.tier = self.tier
        return result

    def close(self) -> None:
        """释放底层连接。"""
