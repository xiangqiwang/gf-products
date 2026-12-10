#!/bin/bash

# ==============================================================================
#  🔥 MediaCrawler - 一键启动 CDP 模式浏览器脚本 (macOS) 🔥
# ==============================================================================

# 默认端口
DEFAULT_PORT=9222
PORT=$DEFAULT_PORT

# 尝试从 config/base_config.py 读取 CDP_DEBUG_PORT
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CONFIG_FILE="$SCRIPT_DIR/config/base_config.py"
if [ -f "$CONFIG_FILE" ]; then
    CONFIG_PORT=$(grep -E "^CDP_DEBUG_PORT[[:space:]]*=[[:space:]]*[0-9]+" "$CONFIG_FILE" | grep -oE "[0-9]+")
    if [ ! -z "$CONFIG_PORT" ]; then
        PORT=$CONFIG_PORT
        echo "⚙️ 从 config/base_config.py 中检测到 CDP 调试端口: $PORT"
    fi
fi

# 独立的用户数据目录，避免干扰用户的日常 Chrome 浏览器
DATA_DIR="$SCRIPT_DIR/browser_data/chrome_cdp_profile"
mkdir -p "$DATA_DIR"

echo "🌐 准备在端口 $PORT 启动 Chrome 浏览器..."
echo "📁 浏览器数据目录: $DATA_DIR"

# 清理终端代理环境变量，并强制监控浏览器绕过系统代理直接走 TUN 进程分流
unset HTTP_PROXY HTTPS_PROXY ALL_PROXY http_proxy https_proxy all_proxy

# 检测操作系统
OS_TYPE="$(uname)"

if [ "$OS_TYPE" = "Darwin" ]; then
    CHROME_PATH="/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
    
    if [ ! -f "$CHROME_PATH" ]; then
        echo "❌ 错误: 未能在默认路径找到 Google Chrome。"
        echo "当前路径: $CHROME_PATH"
        exit 1
    fi
    
    # 启动 Chrome
    echo "🚀 正在启动 Google Chrome (CDP 模式, 已启用 --no-proxy-server 直连)..."
    "$CHROME_PATH" \
        --remote-debugging-port=$PORT \
        --user-data-dir="$DATA_DIR" \
        --no-first-run \
        --no-default-browser-check \
        --no-proxy-server \
        --disable-blink-features=AutomationControlled \
        --exclude-switches=enable-automation \
        --disable-infobars > /dev/null 2>&1 &
        
elif [ "$OS_TYPE" = "Linux" ]; then
    CHROME_PATH=""
    for path in "/usr/bin/google-chrome" "/usr/bin/google-chrome-stable" "/usr/bin/chromium-browser" "/usr/bin/chromium"; do
        if [ -x "$path" ]; then
            CHROME_PATH="$path"
            break
        fi
    done
    
    if [ -z "$CHROME_PATH" ]; then
        echo "❌ 错误: 未找到 Google Chrome 或 Chromium。"
        exit 1
    fi
    
    echo "🚀 正在启动 Chrome (CDP 模式, 已启用 --no-proxy-server 直连)..."
    "$CHROME_PATH" \
        --remote-debugging-port=$PORT \
        --user-data-dir="$DATA_DIR" \
        --no-first-run \
        --no-default-browser-check \
        --no-proxy-server \
        --disable-blink-features=AutomationControlled \
        --exclude-switches=enable-automation \
        --disable-infobars > /dev/null 2>&1 &
else
    echo "❌ 暂不支持的操作系统: $OS_TYPE"
    echo "如果是 Windows 系统，请参考 docs/CDP模式使用指南.md 手动配置启动参数。"
    exit 1
fi

# 检查是否成功启动并监听端口
echo "⏳ 正在等待浏览器就绪..."
for i in {1..10}; do
    if lsof -iTCP:$PORT -sTCP:LISTEN > /dev/null 2>&1 || nc -z localhost $PORT > /dev/null 2>&1; then
        echo "✅ Chrome 成功启动，并在端口 $PORT 监听 CDP 调试信号！"
        echo "👉 现在你可以运行爬虫了，例如: uv run main.py --platform xhs --lt qrcode --type search"
        exit 0
    fi
    sleep 1
done

echo "⚠️ 警告: 未检测到端口 $PORT 的监听状态，请检查浏览器是否已正常打开。"
