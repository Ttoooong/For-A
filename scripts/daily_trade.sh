#!/usr/bin/env bash
# For-A 量化模拟盘每日任务脚本
#
# 给 crontab / systemd 调用。不直接依赖 shell 的工作目录，
# 所有路径都从脚本自身位置推导，所以从任何目录调用都能跑对。
#
# 用法:
#   ./scripts/daily_trade.sh              # 用默认配置跑一次
#   CONFIG=config.yaml ./scripts/daily_trade.sh   # 指定配置

set -euo pipefail

# 脚本所在目录的上级就是项目根目录
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
cd "${PROJECT_DIR}"

CONFIG="${CONFIG:-config.yaml}"
LOG_DIR="${LOG_DIR:-logs}"
LOG_FILE="${LOG_DIR}/paper-daily-$(date +%Y-%m).log"

mkdir -p "${LOG_DIR}"

# 优先用项目自己的虚拟环境里的 python，找不到就用 PATH 里的
if [[ -x "${PROJECT_DIR}/.venv/bin/python" ]]; then
    PYTHON="${PROJECT_DIR}/.venv/bin/python"
elif [[ -x "${PROJECT_DIR}/venv/bin/python" ]]; then
    PYTHON="${PROJECT_DIR}/venv/bin/python"
else
    PYTHON="$(command -v python3 || command -v python)"
fi

# 配置文件不存在时用默认配置跑（不传 --config）
CONFIG_ARGS=()
if [[ -f "${CONFIG}" ]]; then
    CONFIG_ARGS=(--config "${CONFIG}")
else
    echo "[$(date '+%F %T')] 未找到 ${CONFIG}，使用默认配置" >&2
fi

{
    echo "===== $(date '+%F %T') 每日交易任务开始 ====="
    "${PYTHON}" -m for_a paper --daily "${CONFIG_ARGS[@]}"
    echo "===== $(date '+%F %T') 结束，退出码 $? ====="
} >>"${LOG_FILE}" 2>&1

echo "日志: ${LOG_FILE}"
