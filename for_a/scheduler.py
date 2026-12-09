"""定时任务：每天收盘后自动跑一次模拟盘。

调度器只做三件事：

1. 到点触发（交易日的收盘之后）；
2. 调用 :mod:`for_a.cli` 的 ``paper --daily`` 做增量推进；
3. 把每次运行的摘要写进日志文件，出问题时能查到最近一次发生了什么。

**为什么不在这里判断"是不是交易日"**：交易日历会随法定节假日调整，
而日线数据源本身就知道哪些天有数据——用"有没有新的日线"作为判据，
天然不会在节假日误触发，也不用维护一份会过期的节假日表。

用法::

    for-a schedule --config config.yaml            # 前台常驻，按配置的时间每天跑
    for-a schedule --config config.yaml --once     # 立刻跑一次（测试用）
    for-a schedule --config config.yaml --print-crontab   # 打印 crontab 配置
"""

from __future__ import annotations

import logging
import os
import subprocess
import sys
import time
from dataclasses import dataclass
from datetime import datetime, time as dt_time
from typing import List, Optional

logger = logging.getLogger(__name__)

DEFAULT_RUN_TIME = dt_time(15, 30)  # 收盘后半小时，此时日线已是结算价
DEFAULT_LOG_DIR = "logs"


@dataclass(slots=True)
class ScheduleConfig:
    """定时任务配置。"""

    enabled: bool = True
    # 每天执行时刻（24 小时制）。默认收盘后半小时
    run_at: str = "15:30"
    # 是否只在工作日（周一到周五）尝试执行。
    # 节假日仍会触发，但引擎发现没有新日线就什么都不做。
    weekdays_only: bool = True
    # 运行日志目录
    log_dir: str = DEFAULT_LOG_DIR
    # 每次运行后是否写一份 Markdown 报告
    report_path: str = ""

    @classmethod
    def from_dict(cls, data: dict) -> "ScheduleConfig":
        data = data or {}
        run_at = str(data.get("run_at", "15:30"))
        return cls(
            enabled=bool(data.get("enabled", True)),
            run_at=run_at,
            weekdays_only=bool(data.get("weekdays_only", True)),
            log_dir=str(data.get("log_dir", DEFAULT_LOG_DIR)),
            report_path=str(data.get("report_path", "")),
        )

    @property
    def parsed_time(self) -> dt_time:
        """把 ``"15:30"`` 解析成 ``datetime.time``。"""
        parts = self.run_at.strip().split(":")
        if len(parts) != 2:
            raise ValueError(f"run_at 格式应为 HH:MM，当前 {self.run_at!r}")
        try:
            return dt_time(int(parts[0]), int(parts[1]))
        except ValueError as exc:
            raise ValueError(f"run_at 不是合法时间: {self.run_at!r}") from exc


def next_run_at(now: datetime, run_at: dt_time) -> datetime:
    """算出下一次执行时刻。

    今天还没到点就用今天，已经过点就顺延到明天。
    """
    candidate = now.replace(
        hour=run_at.hour, minute=run_at.minute, second=0, microsecond=0
    )
    if candidate <= now:
        candidate = candidate.replace(day=candidate.day) + _one_day()
    return candidate


def _one_day():
    from datetime import timedelta

    return timedelta(days=1)


def should_run_today(now: datetime, weekdays_only: bool = True) -> bool:
    """今天是否值得尝试执行。

    周末直接跳过；节假日不判断——是否有新日线由数据源说了算。
    """
    if weekdays_only and now.weekday() >= 5:
        return False
    return True


def build_command(
    config_path: Optional[str] = None,
    strategy: Optional[str] = None,
    codes: Optional[str] = None,
    report: Optional[str] = None,
) -> List[str]:
    """拼出 ``paper --daily`` 的命令行参数。

    增量模式必须显式带 ``--daily``，否则每次都会从初始本金重跑。
    """
    cmd: List[str] = [sys.executable, "-m", "for_a", "paper", "--daily"]
    if config_path:
        cmd += ["--config", config_path]
    if strategy:
        cmd += ["--strategy", strategy]
    if codes:
        cmd += ["--codes", codes]
    if report:
        cmd += ["--report", report]
    return cmd


def run_once(
    config_path: Optional[str] = None,
    strategy: Optional[str] = None,
    codes: Optional[str] = None,
    report: Optional[str] = None,
    timeout: float = 300.0,
) -> int:
    """执行一次增量模拟盘，返回子进程的退出码。

    用子进程而不是直接调函数，是为了让定时任务与手动运行走**完全相同**的代码路径——
    手动能跑通，定时就不会因为调用方式不同而出错。
    """
    cmd = build_command(config_path, strategy, codes, report)
    logger.info("开始执行: %s", " ".join(cmd))
    try:
        completed = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        logger.error("执行超时（%.0f 秒）", timeout)
        return 124

    stdout = (completed.stdout or "").strip()
    stderr = (completed.stderr or "").strip()
    if stdout:
        for line in stdout.splitlines():
            logger.info("%s", line)
    if stderr:
        for line in stderr.splitlines():
            logger.warning("%s", line)

    if completed.returncode != 0:
        logger.error("执行失败，退出码 %s", completed.returncode)
    else:
        logger.info("执行完成")
    return completed.returncode


def log_file_path(log_dir: str, now: Optional[datetime] = None) -> str:
    """当天的运行日志路径。"""
    now = now or datetime.now()
    os.makedirs(log_dir, exist_ok=True)
    return os.path.join(log_dir, f"paper-{now:%Y-%m}.log")


def append_log(log_dir: str, text: str, now: Optional[datetime] = None) -> str:
    """把一段输出追加到当月日志文件，返回文件路径。"""
    path = log_file_path(log_dir, now)
    with open(path, "a", encoding="utf-8") as fp:
        fp.write(text.rstrip() + "\n")
    return path


def print_crontab(config_path: Optional[str] = None, run_at: str = "15:30") -> str:
    """生成等价的 crontab 配置。

    cron 表达式的星期位用 ``1-5``（周一到周五），节假日多跑一次也无妨——
    引擎发现没有新日线就会直接返回，不会重复交易。
    """
    parts = run_at.strip().split(":")
    if len(parts) != 2:
        raise ValueError(f"run_at 格式应为 HH:MM，当前 {run_at!r}")
    minute, hour = parts[0], parts[1]

    config_arg = f" --config {config_path}" if config_path else ""
    python = sys.executable
    return (
        "# For-A 量化模拟盘：每个交易日收盘后自动推进一次\n"
        f"{int(minute)} {int(hour)} * * 1-5 cd {os.getcwd()} && "
        f"{python} -m for_a paper --daily{config_arg} "
        ">> logs/paper-cron.log 2>&1\n"
    )


class Scheduler:
    """前台常驻的定时调度器。

    用轮询而不是 ``schedule`` 之类的第三方库——本项目只依赖 requests 和 PyYAML，
    不想为了一个定时任务引入新依赖。
    """

    def __init__(
        self,
        run_at: dt_time = DEFAULT_RUN_TIME,
        weekdays_only: bool = True,
        log_dir: str = DEFAULT_LOG_DIR,
        config_path: Optional[str] = None,
        strategy: Optional[str] = None,
        codes: Optional[str] = None,
        report_path: str = "",
        sleep_seconds: float = 30.0,
    ) -> None:
        self.run_at = run_at
        self.weekdays_only = weekdays_only
        self.log_dir = log_dir
        self.config_path = config_path
        self.strategy = strategy
        self.codes = codes
        self.report_path = report_path
        self.sleep_seconds = sleep_seconds
        self._last_run_date: Optional[str] = None

    def tick(self, now: Optional[datetime] = None) -> bool:
        """检查一次是否该执行。

        返回 True 表示这次真的跑了。同一天只会跑一次。
        """
        now = now or datetime.now()
        today = now.strftime("%Y-%m-%d")
        if self._last_run_date == today:
            return False
        if not should_run_today(now, self.weekdays_only):
            return False
        if now.time() < self.run_at:
            return False

        self._last_run_date = today
        header = f"\n===== {now:%Y-%m-%d %H:%M:%S} 定时任务开始 ====="
        logger.info("到点了，开始每日交易")

        report = self.report_path
        if report and not report.endswith(".md"):
            report = f"{report}/{now:%Y-%m-%d}.md"
        code = run_once(
            config_path=self.config_path,
            strategy=self.strategy,
            codes=self.codes,
            report=report,
        )
        footer = f"===== {now:%Y-%m-%d %H:%M:%S} 结束，退出码 {code} ====="
        try:
            append_log(self.log_dir, header + "\n" + footer)
        except OSError as exc:  # noqa: BLE001 —— 日志写失败不该中断交易
            logger.warning("写运行日志失败: %s", exc)
        return True

    def run_forever(self) -> None:
        """常驻循环，直到 Ctrl-C。"""
        logger.info(
            "定时任务已启动：每天 %s 执行（%s），日志目录 %s",
            self.run_at.strftime("%H:%M"),
            "仅工作日" if self.weekdays_only else "每天",
            self.log_dir,
        )
        try:
            while True:
                self.tick()
                time.sleep(self.sleep_seconds)
        except KeyboardInterrupt:
            logger.info("定时任务已停止")


def install_cron(job: str) -> int:
    """把 crontab 条目装到当前用户的 crontab 里。

    读取现有 crontab，替换掉本项目旧的条目，避免重复安装。
    """
    marker = "# For-A 量化模拟盘"
    try:
        existing = subprocess.run(
            ["crontab", "-l"], capture_output=True, text=True
        ).stdout
    except FileNotFoundError:
        print("系统没有 crontab 命令，请手动配置", file=sys.stderr)
        return 1

    kept = [
        line
        for line in existing.splitlines()
        if marker not in line and "for_a paper" not in line
    ]
    content = "\n".join([line for line in kept if line.strip()] + ["", job.rstrip(), ""])
    try:
        result = subprocess.run(
            ["crontab", "-"],
            input=content,
            text=True,
            capture_output=True,
        )
    except FileNotFoundError:
        print("系统没有 crontab 命令，请手动配置", file=sys.stderr)
        return 1
    if result.returncode != 0:
        print(f"安装 crontab 失败: {result.stderr.strip()}", file=sys.stderr)
        return result.returncode
    print("crontab 已安装：")
    print(job)
    return 0


def remove_cron() -> int:
    """移除本项目在 crontab 里的条目。"""
    try:
        existing = subprocess.run(
            ["crontab", "-l"], capture_output=True, text=True
        ).stdout
    except FileNotFoundError:
        print("系统没有 crontab 命令", file=sys.stderr)
        return 1
    kept = [
        line
        for line in existing.splitlines()
        if "# For-A 量化模拟盘" not in line and "for_a paper" not in line
    ]
    content = "\n".join(kept).strip()
    try:
        result = subprocess.run(
            ["crontab", "-"], input=content + "\n", text=True, capture_output=True
        )
    except FileNotFoundError:
        print("系统没有 crontab 命令", file=sys.stderr)
        return 1
    if result.returncode != 0:
        print(f"移除 crontab 失败: {result.stderr.strip()}", file=sys.stderr)
        return result.returncode
    print("已移除 For-A 的 crontab 条目")
    return 0
