#!/bin/bash
# ============================================================
# PGworkMerge Linux 启动脚本
# ============================================================
# 使用方法:
#   GUI 模式:     ./start.sh
#   命令行模式:    ./start.sh merge        (执行一次合并)
#   监控模式:      ./start.sh monitor      (启动数据库监控)
#   帮助:          ./start.sh help
# ============================================================

set -e

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

# 检查 Python 环境
if command -v python3 &> /dev/null; then
    PYTHON=python3
elif command -v python &> /dev/null; then
    PYTHON=python
else
    echo "错误: 未找到 Python，请先安装 Python 3.11+"
    echo "  Ubuntu/Debian: sudo apt install python3 python3-pip"
    echo "  CentOS/RHEL:   sudo yum install python3 python3-pip"
    exit 1
fi

# 检查 Python 版本
PY_VER=$($PYTHON -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}')")
PY_MAJOR=$($PYTHON -c "import sys; print(sys.version_info.major)")
PY_MINOR=$($PYTHON -c "import sys; print(sys.version_info.minor)")
if [ "$PY_MAJOR" -lt 3 ] || ([ "$PY_MAJOR" -eq 3 ] && [ "$PY_MINOR" -lt 9 ]); then
    echo "错误: Python 版本过低 ($PY_VER)，需要 Python 3.9+"
    exit 1
fi

# 检查依赖
echo "检查 Python 依赖..."
MISSING=$($PYTHON -c "
import importlib.util
deps = ['psycopg2', 'customtkinter', 'yaml', 'requests']
missing = []
for dep in deps:
    try:
        if importlib.util.find_spec(dep) is None:
            missing.append(dep)
    except Exception:
        missing.append(dep)
if missing:
    print(';'.join(missing))
" 2>/dev/null)

if [ -n "$MISSING" ]; then
    IFS=';' read -ra MISSING_ARR <<< "$MISSING"
    echo "缺少以下依赖: ${MISSING_ARR[*]}"
    echo ""
    echo "请运行安装脚本: ./install.sh"
    echo "或手动安装:     $PYTHON -m pip install -r requirements.txt"
    exit 1
fi

echo "依赖检查通过"

# 根据参数选择运行模式
MODE="${1:-gui}"

case "$MODE" in
    gui|start)
        echo "启动 GUI 管理平台..."
        $PYTHON gui/main.py
        ;;
    merge|once)
        echo "执行一次性合并..."
        $PYTHON -u merge.py --once --prefix "manual"
        ;;
    schedule|auto)
        echo "启动定时合并模式..."
        $PYTHON -u merge.py --prefix "auto"
        ;;
    monitor)
        echo "启动数据库监控..."
        $PYTHON monitor.py
        ;;
    lock)
        echo "启动锁辅助工具..."
        $PYTHON lock_helper.py
        ;;
    ddl)
        echo "启动 DDL 辅助工具..."
        $PYTHON ddl_helper.py
        ;;
    help|--help|-h)
        echo "PGworkMerge - PostgreSQL 数据库合并工具"
        echo ""
        echo "用法: ./start.sh [模式]"
        echo ""
        echo "模式:"
        echo "  gui      启动 GUI 管理平台（默认）"
        echo "  merge    执行一次性合并"
        echo "  schedule 启动定时合并模式"
        echo "  monitor  启动数据库连接监控"
        echo "  lock     启动锁辅助工具"
        echo "  ddl      启动 DDL 辅助工具"
        echo "  help     显示此帮助信息"
        ;;
    *)
        echo "未知模式: $MODE"
        echo "请运行 './start.sh help' 查看帮助"
        exit 1
        ;;
esac
