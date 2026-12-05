"""配置模型与 YAML 加载。"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

import yaml

DEFAULT_ANNOUNCEMENT_KEYWORDS = [
    "重组",
    "停牌",
    "复牌",
    "立案",
    "处罚",
    "问询函",
    "关注函",
    "业绩预增",
    "业绩预亏",
    "减持",
    "增持",
    "回购",
    "质押",
    "重大资产",
    "中标",
    "业绩说明会",
]


@dataclass
class SourcesConfig:
    primary: str = "eastmoney"
    verify: List[str] = field(default_factory=lambda: ["tencent", "sina"])
    min_interval: float = 0.5
    timeout: float = 10.0
    retries: int = 3
    divergence_tolerance: float = 0.005


@dataclass
class PriceChangeRuleConfig:
    enabled: bool = True
    threshold_pct: float = 5.0
    level: str = "warning"


@dataclass
class LimitRuleConfig:
    enabled: bool = True
    level: str = "critical"


@dataclass
class TurnoverRuleConfig:
    enabled: bool = True
    threshold_pct: float = 10.0
    level: str = "info"


@dataclass
class VolumeSurgeRuleConfig:
    enabled: bool = True
    ratio: float = 3.0
    min_seconds: int = 60
    level: str = "warning"


@dataclass
class AnnouncementRuleConfig:
    enabled: bool = True
    keywords: List[str] = field(default_factory=lambda: list(DEFAULT_ANNOUNCEMENT_KEYWORDS))
    page_size: int = 20
    level: str = "info"


@dataclass
class RulesConfig:
    price_change: PriceChangeRuleConfig = field(default_factory=PriceChangeRuleConfig)
    limit: LimitRuleConfig = field(default_factory=LimitRuleConfig)
    turnover: TurnoverRuleConfig = field(default_factory=TurnoverRuleConfig)
    volume_surge: VolumeSurgeRuleConfig = field(default_factory=VolumeSurgeRuleConfig)
    announcement: AnnouncementRuleConfig = field(default_factory=AnnouncementRuleConfig)


@dataclass
class PollConfig:
    interval_seconds: int = 15
    announcement_interval_seconds: int = 300


@dataclass
class WebhookConfig:
    url: str = ""
    type: str = "generic"  # generic | lark | dingtalk | wecom
    secret: str = ""
    timeout: float = 10.0
    env_url: str = ""
    env_secret: str = ""


@dataclass
class AlertChannelConfig:
    type: str = "console"
    webhook: WebhookConfig = field(default_factory=WebhookConfig)


@dataclass
class StorageConfig:
    path: str = "for_a.db"


@dataclass
class SemiHostsConfig:
    """产业数据源主机候选列表。

    同一接口可能有多个可用主机（例如 ``push2test`` 与 ``push2`` 结构一致），
    采集时依次尝试、首个成功即用。放在配置里而不是代码里，是因为不同网络
    环境可用的主机不同（沙箱里 ``push2.eastmoney.com`` 被拦而 ``push2test`` 可用）。
    """

    push2: List[str] = field(
        default_factory=lambda: ["push2test.eastmoney.com", "push2.eastmoney.com"]
    )
    datacenter: List[str] = field(
        default_factory=lambda: ["datacenter-web.eastmoney.com"]
    )
    trendforce: List[str] = field(default_factory=lambda: ["www.trendforce.com"])
    wsts: List[str] = field(default_factory=lambda: ["www.wsts.org"])
    ths: List[str] = field(
        default_factory=lambda: ["q.10jqka.com.cn", "d.10jqka.com.cn"]
    )
    stats_gov: List[str] = field(default_factory=lambda: ["www.stats.gov.cn"])


@dataclass
class SemiRuleConfig:
    """产业级告警规则阈值。"""

    enabled: bool = True
    price_trend_streak: int = 3
    price_trend_threshold_pct: float = 2.0
    price_spike_threshold_pct: float = 8.0
    valuation_percentile: float = 90.0
    capital_outflow_yi: float = -50.0
    source_failure_count: int = 3
    level: str = "warning"


@dataclass
class SemiConfig:
    """半导体产业情报模块配置。"""

    enabled: bool = True
    hosts: SemiHostsConfig = field(default_factory=SemiHostsConfig)
    rules: SemiRuleConfig = field(default_factory=SemiRuleConfig)
    codes: List[str] = field(default_factory=list)
    refresh_interval_seconds: int = 3600
    store_prices: bool = True
    capture_dir: str = ""
    web_host: str = "127.0.0.1"
    web_port: int = 8848


@dataclass
class Config:
    watchlist: List[str] = field(default_factory=list)
    sources: SourcesConfig = field(default_factory=SourcesConfig)
    rules: RulesConfig = field(default_factory=RulesConfig)
    poll: PollConfig = field(default_factory=PollConfig)
    alerts: List[AlertChannelConfig] = field(default_factory=lambda: [AlertChannelConfig()])
    storage: StorageConfig = field(default_factory=StorageConfig)
    semi: SemiConfig = field(default_factory=SemiConfig)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "Config":
        data = data or {}
        sources = data.get("sources") or {}
        rules = data.get("rules") or {}
        poll = data.get("poll") or {}
        storage = data.get("storage") or {}
        semi = data.get("semi") or {}
        semi_hosts = semi.get("hosts") or {}
        semi_rules = semi.get("rules") or {}

        alert_channels: List[AlertChannelConfig] = []
        for item in data.get("alerts") or []:
            hook = item.get("webhook") or {}
            alert_channels.append(
                AlertChannelConfig(
                    type=item.get("type", "console"),
                    webhook=WebhookConfig(
                        url=hook.get("url", ""),
                        type=hook.get("type", "generic"),
                        secret=hook.get("secret", ""),
                        timeout=float(hook.get("timeout", 10.0)),
                        env_url=hook.get("env_url", ""),
                        env_secret=hook.get("env_secret", ""),
                    ),
                )
            )
        if not alert_channels:
            alert_channels = [AlertChannelConfig()]

        return cls(
            watchlist=[str(item) for item in (data.get("watchlist") or [])],
            sources=SourcesConfig(
                primary=sources.get("primary", "eastmoney"),
                verify=list(sources.get("verify") or ["tencent", "sina"]),
                min_interval=float(sources.get("min_interval", 0.5)),
                timeout=float(sources.get("timeout", 10.0)),
                retries=int(sources.get("retries", 3)),
                divergence_tolerance=float(sources.get("divergence_tolerance", 0.005)),
            ),
            rules=RulesConfig(
                price_change=PriceChangeRuleConfig(
                    **{
                        k: v
                        for k, v in (rules.get("price_change") or {}).items()
                        if k in PriceChangeRuleConfig.__dataclass_fields__
                    }
                ),
                limit=LimitRuleConfig(
                    **{
                        k: v
                        for k, v in (rules.get("limit") or {}).items()
                        if k in LimitRuleConfig.__dataclass_fields__
                    }
                ),
                turnover=TurnoverRuleConfig(
                    **{
                        k: v
                        for k, v in (rules.get("turnover") or {}).items()
                        if k in TurnoverRuleConfig.__dataclass_fields__
                    }
                ),
                volume_surge=VolumeSurgeRuleConfig(
                    **{
                        k: v
                        for k, v in (rules.get("volume_surge") or {}).items()
                        if k in VolumeSurgeRuleConfig.__dataclass_fields__
                    }
                ),
                announcement=AnnouncementRuleConfig(
                    **{
                        k: v
                        for k, v in (rules.get("announcement") or {}).items()
                        if k in AnnouncementRuleConfig.__dataclass_fields__
                    }
                ),
            ),
            poll=PollConfig(
                interval_seconds=int(poll.get("interval_seconds", 15)),
                announcement_interval_seconds=int(
                    poll.get("announcement_interval_seconds", 300)
                ),
            ),
            alerts=alert_channels,
            storage=StorageConfig(path=storage.get("path", "for_a.db")),
            semi=SemiConfig(
                enabled=bool(semi.get("enabled", True)),
                hosts=SemiHostsConfig(
                    **{
                        k: v
                        for k, v in semi_hosts.items()
                        if k in SemiHostsConfig.__dataclass_fields__
                    }
                ),
                rules=SemiRuleConfig(
                    **{
                        k: v
                        for k, v in semi_rules.items()
                        if k in SemiRuleConfig.__dataclass_fields__
                    }
                ),
                codes=[str(item) for item in (semi.get("codes") or [])],
                refresh_interval_seconds=int(semi.get("refresh_interval_seconds", 3600)),
                store_prices=bool(semi.get("store_prices", True)),
                capture_dir=str(semi.get("capture_dir", "")),
                web_host=str(semi.get("web_host", "127.0.0.1")),
                web_port=int(semi.get("web_port", 8848)),
            ),
        )

    def resolve_webhook(self, hook: WebhookConfig) -> tuple[str, str]:
        """返回 (url, secret)，环境变量优先于配置文件。"""
        url = hook.url
        secret = hook.secret
        if hook.env_url:
            url = os.environ.get(hook.env_url, url)
        if hook.env_secret:
            secret = os.environ.get(hook.env_secret, secret)
        return url, secret


def load_config(path: Optional[str]) -> Config:
    """从 YAML 文件加载配置；``path`` 为空时返回默认配置。"""
    if not path:
        return Config()
    if not os.path.exists(path):
        raise FileNotFoundError(f"配置文件不存在: {path}")
    with open(path, "r", encoding="utf-8") as fp:
        data = yaml.safe_load(fp) or {}
    return Config.from_dict(data)
