#!/bin/bash
# ============================================================
# PGworkMerge Linux 启动脚本
# ============================================================
# 使用方法:
#   定时合并(默认):  ./start.sh
#   一次性合并:      ./start.sh cli
#   监控模式:        ./start.sh monitor
#   GUI 模式:        ./start.sh gui  (需安装 customtkinter)
#   帮助:            ./start.sh help
# ============================================================

set -e

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

# ---------- 检查 Python 环境 ----------
if command -v python3 &> /dev/null; then
    PYTHON=python3
elif command -v python &> /dev/null; then
    PYTHON=python
else
    echo "错误: 未找到 Python，请先安装 Python 3.9+"
    echo "  Ubuntu/Debian: sudo apt install python3 python3-pip"
    echo "  CentOS/RHEL:   sudo yum install python3 python3-pip"
    exit 1
fi

# ---------- 检查 Python 版本 ----------
PY_VER=$($PYTHON -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}')")
PY_MAJOR=$($PYTHON -c "import sys; print(sys.version_info.major)")
PY_MINOR=$($PYTHON -c "import sys; print(sys.version_info.minor)")
if [ "$PY_MAJOR" -lt 3 ] || ([ "$PY_MAJOR" -eq 3 ] && [ "$PY_MINOR" -lt 9 ]); then
    echo "错误: Python 版本过低 ($PY_VER)，需要 Python 3.9+"
    exit 1
fi

# ---------- 检查核心依赖（不含 GUI） ----------
echo "检查 Python 核心依赖..."
MISSING=$($PYTHON -c "
import importlib.util
required = ['psycopg2', 'yaml', 'requests']
missing = []
for dep in required:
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
    echo "缺少核心依赖: ${MISSING_ARR[*]}"
    echo ""
    echo "请运行安装脚本: ./install.sh"
    exit 1
fi

echo "核心依赖检查通过"
echo ""

# ---------- 根据参数选择模式 ----------
# 默认: 守护进程定时合并模式
MODE="${1:-schedule}"

case "$MODE" in
    gui|start)
        # GUI 模式——额外检查 customtkinter
        HAS_GUI=$($PYTHON -c "
import importlib.util
print('yes' if importlib.util.find_spec('customtkinter') is not None else 'no')
" 2>/dev/null)

        if [ "$HAS_GUI" = "no" ]; then
            echo "错误: customtkinter 未安装，GUI 模式不可用"
            echo ""
            echo "如需 GUI，请运行: ./install.sh --gui"
            echo "可使用 CLI 模式:  ./start.sh cli"
            exit 1
        fi

        echo "启动 GUI 管理平台..."
        $PYTHON gui/main.py
        ;;

    cli|merge|once)
        echo "执行一次性合并..."
        $PYTHON -u merge.py --once --prefix "manual"
        ;;

    schedule|daemon|auto)
        echo "启动定时合并模式（守护进程）..."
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

    status)
        echo "检查目标库状态..."
        $PYTHON check_status.py
        ;;

    check)
        echo "检查残留连接和锁..."
        $PYTHON check_residual.py
        ;;

    test)
        echo "运行测试套件..."
        $PYTHON -m pytest tests/ -v
        ;;

    help|--help|-h)
        echo "PGworkMerge - PostgreSQL 多源数据库合并工具"
        echo ""
        echo "用法: ./start.sh [模式]"
        echo ""
        echo "模式:"
        echo "  schedule  定时合并模式（默认，按 config.yaml 中的 interval_minutes/start_time 定时执行）"
        echo "  cli       执行一次性合并"
        echo "  monitor   启动数据库连接监控"
        echo "  gui       启动 GUI 管理平台（需运行 ./install.sh --gui）"
        echo "  lock      启动锁辅助工具"
        echo "  ddl       启动 DDL 辅助工具"
        echo "  status    检查目标库连接状态"
        echo "  check     检查残留连接和锁"
        echo "  test      运行测试套件（pytest）"
        echo "  help      显示此帮助信息"
        echo ""
        echo "部署前请先修改 config.yaml 中的数据库连接信息"
        ;;
    *)
        echo "未知模式: $MODE"
        echo "请运行 './start.sh help' 查看帮助"
        exit 1
        ;;
esac
