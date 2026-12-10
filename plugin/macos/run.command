#!/bin/bash
# MiniToo macOS 插件入口：前台启动本地服务（默认 8788）。
#
# 可用环境变量：
#   MOSHAN_DIVOOM_PORT  监听端口，默认 8788
#   MOSHAN_DIVOOM_DIR   状态与截图目录，默认 ~/.divoom-minitoo
#   DIVOOM_TOOLKIT      蓝牙工具包目录（含 core/dv），不设则自动探测
#   DIVOOM_MAC          设备蓝牙地址，不设则读工具包里的 core/daemon.conf
#
# 工具包不在本仓库内，许可与获取方式见 NOTICE.md。
cd "$(dirname "$0")" || exit 1
export MOSHAN_DIVOOM_PORT="${MOSHAN_DIVOOM_PORT:-8788}"

PY=""
for P in \
  "${PYTHON:-}" \
  "../.venv/bin/python" \
  "$(command -v python3 2>/dev/null)" \
  "/usr/bin/python3"; do
  if [ -n "$P" ] && [ -x "$P" ] && "$P" -c "import psutil, PIL" >/dev/null 2>&1; then
    PY="$P"
    break
  fi
done

if [ -z "$PY" ]; then
  echo "需要带 psutil 和 pillow 的 Python 3。先建虚拟环境：" >&2
  echo "  python3 -m venv .venv && .venv/bin/pip install psutil pillow" >&2
  exit 1
fi

exec "$PY" server.py
