#!/bin/bash
# ============================================================
# PGworkMerge 停止脚本
# ============================================================
# 安全停止所有 PGworkMerge 相关进程
# ============================================================

echo "正在查找 PGworkMerge 相关进程..."

# 查找 merge.py 和 gui/main.py 相关进程
PIDS=$(ps aux | grep -E "(merge\.py|gui/main\.py|monitor\.py)" | grep -v grep | awk '{print $2}')

if [ -z "$PIDS" ]; then
    echo "未找到运行中的 PGworkMerge 进程"
    exit 0
fi

echo "找到以下进程:"
ps aux | grep -E "(merge\.py|gui/main\.py|monitor\.py)" | grep -v grep

echo ""
echo "正在发送 SIGTERM 信号..."

for pid in $PIDS; do
    kill -TERM "$pid" 2>/dev/null && echo "  已终止 PID: $pid" || echo "  跳过 PID: $pid (可能已退出)"
done

# 等待 3 秒
sleep 3

# 检查是否还有残留进程
REMAINING=$(ps aux | grep -E "(merge\.py|gui/main\.py|monitor\.py)" | grep -v grep | awk '{print $2}')
if [ -n "$REMAINING" ]; then
    echo ""
    echo "仍有进程未退出，强制终止..."
    for pid in $REMAINING; do
        kill -KILL "$pid" 2>/dev/null && echo "  已强制终止 PID: $pid"
    done
fi

echo ""
echo "停止完成"
