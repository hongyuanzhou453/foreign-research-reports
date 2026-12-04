#!/usr/bin/env bash
# ==============================================================================
# start_learning_ecosystem.sh
# 外资研报智库 × 英语精读工坊 (Reading Card Studio) 一键协同生态启动脚本
# ==============================================================================

set -e

REPORT_DIR="/Volumes/NAMEZY/外资研报"
ENGLISH_DIR="/Users/zhouhongyuan/Desktop/English/reading-card-studio"

echo "=================================================================="
echo "🚀 启动【外资研报库 × 英语精读工坊】本地协同学习生态"
echo "=================================================================="

# 1. 寻找最佳 Python 解释器 (优先带有 pypdf/pdfplumber 的 anaconda)
PYTHON_CMD="python3"
if [ -x "/opt/anaconda3/bin/python3" ]; then
    PYTHON_CMD="/opt/anaconda3/bin/python3"
elif command -v python3 >/dev/null 2>&1; then
    PYTHON_CMD="python3"
fi

# 2. 检查 Node.js 与核心目录
if ! command -v node >/dev/null 2>&1; then
    echo "❌ 错误: 未检测到 Node.js，精读工坊需要 Node >= 18"
    exit 1
fi

if [ ! -d "$REPORT_DIR" ]; then
    echo "❌ 错误: 未检测到外资研报目录 ($REPORT_DIR)"
    exit 1
fi

if [ ! -d "$ENGLISH_DIR" ]; then
    echo "❌ 错误: 未检测到英语精读工坊目录 ($ENGLISH_DIR)"
    exit 1
fi

echo "🔍 Python 解释器: $($PYTHON_CMD --version) ($PYTHON_CMD)"
echo "🔍 Node 运行环境: $(node --version)"
echo "------------------------------------------------------------------"

# 清理旧残留进程 (端口 8765 与 4870)
echo "🧹 检查并释放端口占用 (8765, 4870)..."
lsof -ti :8765 | xargs kill -9 2>/dev/null || true
lsof -ti :4870 | xargs kill -9 2>/dev/null || true

# 3. 启动后台服务
echo "⏳ 正在启动服务..."

# 启动 1：外资研报智能浏览器 (8765)
(
    cd "$REPORT_DIR"
    "$PYTHON_CMD" launch_report_browser.py --port 8765 --no-open
) &
PID_BROWSER=$!

# 启动 2：英语精读工坊 (4870)
(
    cd "$ENGLISH_DIR"
    node server.js --port 4870
) &
PID_STUDIO=$!

cleanup() {
    echo ""
    echo "🛑 正在关闭本地协同生态服务..."
    kill $PID_BROWSER 2>/dev/null || true
    kill $PID_STUDIO 2>/dev/null || true
    echo "✓ 全部服务已安全退出。"
    exit 0
}

trap cleanup SIGINT SIGTERM EXIT

# 等待端口就绪
sleep 2

echo ""
echo "=================================================================="
echo "🎉 研报英语学习协同生态已就绪！"
echo "=================================================================="
echo "🌐 外资研报智能浏览器:     http://127.0.0.1:8765"
echo "🎯 研报英语 AI 精读教练:   http://127.0.0.1:4870/train.html"
echo "🗂 研报精读制卡工作台:     http://127.0.0.1:4870/"
echo "------------------------------------------------------------------"
echo "💡 学习小贴士:"
echo " 1. 在研报浏览器 (8765) 中挑选感兴趣的研报，点击「🚀 启动 AI 精读教练」即可一键开练；"
echo " 2. 在精读训练页 (4870) 输入框上方点击「📚 研报智库选材」，直接检索 2.8 万篇研报并黄金切片；"
echo " 3. 按 Ctrl + C 即可同时停止两个服务。"
echo "=================================================================="
echo ""

# 自动在默认浏览器打开
if [ "$1" != "--no-open" ]; then
    open "http://127.0.0.1:8765"
    open "http://127.0.0.1:4870/train.html"
fi

wait
