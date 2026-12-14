#!/bin/bash

# Get the directory of the script and cd into it
SCRIPT_DIR="$( cd "$( dirname "${BASH_SOURCE[0]}" )" &> /dev/null && pwd )"
cd "$SCRIPT_DIR"

# MediaCrawler Startup Script
# This script handles dependency sync and starts the API server.

echo "========================================"
echo "   🔥 MediaCrawler Startup Script 🔥   "
echo "========================================"

# Check for uv
if ! command -v uv &> /dev/null
then
    # 兜底：脚本不应依赖用户 shell 的 PATH 配置，依次探测常见安装位置
    for _cand in "$HOME/.local/bin/uv" "/opt/homebrew/bin/uv" "/usr/local/bin/uv" "/usr/bin/uv"
    do
        if [ -x "$_cand" ]; then
            export PATH="$(dirname "$_cand"):$PATH"
            echo "ℹ️  uv 未在 PATH 中，已自动使用: $_cand"
            break
        fi
    done
fi

if ! command -v uv &> /dev/null
then
    echo "❌ Error: 'uv' is not installed."
    echo "Please install it via: curl -LsSf https://astral.sh/uv/install.sh | sh"
    echo "或: python3 -m pip install --user uv"
    exit 1
fi

# Sync dependencies
echo "📦 [1/2] Syncing dependencies..."
uv sync

# 清理可能残留的代理环境变量，确保监控爬虫保持国内直连（不干扰系统/Edge/AI 工具）
unset HTTP_PROXY HTTPS_PROXY ALL_PROXY http_proxy https_proxy all_proxy

# Run the API server
echo "🌐 [2/2] Starting WebUI API server..."
echo "👉 Access the dashboard at: http://localhost:8080"
echo "----------------------------------------"

if [ "${1:-}" = "--reload" ] || [ "${DEV_RELOAD:-0}" = "1" ]; then
    echo "⚠️ [Dev Mode] 热重载 (--reload) 已开启：代码变动会重启服务端并中断当前挂机任务"
    uv run uvicorn api.main:app --port 8080 --host 0.0.0.0 --reload --no-access-log
else
    uv run uvicorn api.main:app --port 8080 --host 0.0.0.0 --no-access-log
fi
