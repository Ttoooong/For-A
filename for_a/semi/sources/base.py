"""半导体数据源抽象基类。

统一定义采集结果容器、采集上下文和数据源接口，
``safe_run`` 作为异常安全网，确保单个数据源失败不会拖垮整轮采集。
"""

from __future__ import annotations

import abc
import logging
from dataclasses import dataclass, field
from typing import List, Optional

from ...http import HttpClient
from ..models import News, Observation, Price, SourceStatus

logger = logging.getLogger(__name__)


@dataclass(slots=True)
class CollectResult:
    """单次采集结果。"""

    observations: List[Observation] = field(default_factory=list)
    prices: List[Price] = field(default_factory=list)
    news: List[News] = field(default_factory=list)
    source_status: Optional[SourceStatus] = None


@dataclass(slots=True)
class CollectContext:
    """采集上下文，承载共享 HTTP 客户端与主机映射。"""

    client: HttpClient
    host_map: dict = field(default_factory=dict)
    mirror_map: dict = field(default_factory=dict)
    # 是否回补历史K线（首次/定时任务开启，常驻 Web 轮询关闭以降低请求量）
    include_history: bool = True


class SemiSource(abc.ABC):
    """半导体数据源统一接口。

    实现约定：

    * ``run`` 从 :class:`CollectContext` 获取 HTTP 客户端与主机配置；
    * 返回 :class:`CollectResult`，内部异常应自行捕获并返回空结果；
    * ``safe_run`` 作为最后一道安全网。
    """

    name: str = "base"

    @abc.abstractmethod
    def run(self, ctx: CollectContext) -> CollectResult:
        """执行采集，返回结果容器。"""


def safe_run(source: SemiSource, ctx: CollectContext) -> CollectResult:
    """异常安全地执行数据源采集。

    数据源内部已应捕获已知异常，这里作为兜底：
    一旦出现未预期异常，记录日志并返回带失败状态的空结果。
    """
    try:
        return source.run(ctx)
    except Exception as exc:  # noqa: BLE001
        logger.exception("数据源 %s 采集异常: %s", source.name, exc)
        return CollectResult(
            source_status=SourceStatus(
                source=source.name,
                ok=False,
                detail=str(exc),
            )
        )
