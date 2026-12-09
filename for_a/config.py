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
class StrategyConfig:
    name: str = "double_ma"
    fast: int = 5
    slow: int = 20
    lookback: int = 10
    ma_window: int = 20
    stop_loss_pct: float = 8.0


@dataclass
class TradingConfig:
    """量化模拟盘配置。"""

    enabled: bool = True
    initial_capital: float = 200_000.0
    symbols: List[str] = field(
        default_factory=lambda: [
            "600519",
            "000001",
            "601318",
            "300750",
            "600036",
            "000858",
            "002594",
            "601899",
        ]
    )
    strategy: StrategyConfig = field(default_factory=StrategyConfig)
    commission_rate: float = 0.00025
    min_commission: float = 5.0
    stamp_tax_rate: float = 0.001
    transfer_fee_rate: float = 0.00001
    slippage: float = 0.0
    max_positions: int = 5
    adjust: str = "qfq"
    history_days: int = 120


@dataclass
class ScheduleConfig:
    """定时任务配置。"""

    enabled: bool = True
    run_at: str = "15:30"
    weekdays_only: bool = True
    log_dir: str = "logs"
    report_path: str = ""


@dataclass
class Config:
    watchlist: List[str] = field(default_factory=list)
    sources: SourcesConfig = field(default_factory=SourcesConfig)
    rules: RulesConfig = field(default_factory=RulesConfig)
    poll: PollConfig = field(default_factory=PollConfig)
    alerts: List[AlertChannelConfig] = field(default_factory=lambda: [AlertChannelConfig()])
    storage: StorageConfig = field(default_factory=StorageConfig)
    trading: TradingConfig = field(default_factory=TradingConfig)
    schedule: ScheduleConfig = field(default_factory=ScheduleConfig)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "Config":
        data = data or {}
        sources = data.get("sources") or {}
        rules = data.get("rules") or {}
        poll = data.get("poll") or {}
        storage = data.get("storage") or {}
        trading = data.get("trading") or {}
        strategy = trading.get("strategy") or {}
        schedule = data.get("schedule") or {}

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
            trading=TradingConfig(
                enabled=bool(trading.get("enabled", True)),
                initial_capital=float(trading.get("initial_capital", 200_000.0)),
                symbols=[
                    str(item)
                    for item in (trading.get("symbols") or TradingConfig().symbols)
                ],
                strategy=StrategyConfig(
                    **{
                        k: v
                        for k, v in strategy.items()
                        if k in StrategyConfig.__dataclass_fields__
                    }
                ),
                commission_rate=float(trading.get("commission_rate", 0.00025)),
                min_commission=float(trading.get("min_commission", 5.0)),
                stamp_tax_rate=float(trading.get("stamp_tax_rate", 0.001)),
                transfer_fee_rate=float(trading.get("transfer_fee_rate", 0.00001)),
                slippage=float(trading.get("slippage", 0.0)),
                max_positions=int(trading.get("max_positions", 5)),
                adjust=str(trading.get("adjust", "qfq")),
                history_days=int(trading.get("history_days", 120)),
            ),
            schedule=ScheduleConfig(
                enabled=bool(schedule.get("enabled", True)),
                run_at=str(schedule.get("run_at", "15:30")),
                weekdays_only=bool(schedule.get("weekdays_only", True)),
                log_dir=str(schedule.get("log_dir", "logs")),
                report_path=str(schedule.get("report_path", "")),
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
