#!/bin/bash
# ============================================================
# PGworkMerge Linux 安装脚本
# ============================================================
# 自动安装 Python 依赖和系统组件
# 默认按无头服务器模式安装（不含 GUI）
# 如需 GUI，加参数: ./install.sh --gui
# ============================================================
# 支持: Ubuntu/Debian, CentOS/RHEL/Fedora, Arch Linux
# ============================================================

set -e

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

WITH_GUI=false
if [ "$1" = "--gui" ]; then
    WITH_GUI=true
fi

echo "========================================"
echo "  PGworkMerge Linux 安装脚本"
if [ "$WITH_GUI" = true ]; then
    echo "  模式: 含 GUI 界面"
else
    echo "  模式: 无头服务器（无 GUI）"
fi
echo "========================================"
echo ""

# ---------- 检测操作系统 ----------
if [ -f /etc/os-release ]; then
    . /etc/os-release
    OS=$ID
    OS_VERSION=$VERSION_ID
else
    echo "错误: 无法检测操作系统类型"
    exit 1
fi

echo "检测到操作系统: $OS $OS_VERSION"
echo ""

# ---------- 检测 Python ----------
if command -v python3 &> /dev/null; then
    PYTHON=python3
elif command -v python &> /dev/null; then
    PYTHON=python
else
    echo "未找到 Python，正在安装..."
    case "$OS" in
        ubuntu|debian)
            sudo apt-get update
            if [ "$WITH_GUI" = true ]; then
                sudo apt-get install -y python3 python3-pip python3-tk
            else
                sudo apt-get install -y python3 python3-pip
            fi
            ;;
        centos|rhel|fedora|rocky|almalinux)
            if [ "$WITH_GUI" = true ]; then
                sudo yum install -y python3 python3-pip python3-tkinter
            else
                sudo yum install -y python3 python3-pip
            fi
            ;;
        arch|manjaro)
            if [ "$WITH_GUI" = true ]; then
                sudo pacman -S --noconfirm python python-pip tk
            else
                sudo pacman -S --noconfirm python python-pip
            fi
            ;;
        *)
            echo "不支持的操作系统: $OS"
            echo "请手动安装 Python 3.9+ 后再运行此脚本"
            exit 1
            ;;
    esac
    PYTHON=python3
fi

PY_VER=$($PYTHON --version 2>&1)
echo "Python 版本: $PY_VER"
echo ""

# ---------- 安装系统依赖 ----------
echo "检查系统依赖..."
case "$OS" in
    ubuntu|debian)
        if [ "$WITH_GUI" = true ]; then
            echo "安装 libpq-dev, python3-tk..."
            sudo apt-get install -y libpq-dev python3-tk 2>/dev/null || true
        else
            echo "安装 libpq-dev (PostgreSQL 客户端库)..."
            sudo apt-get install -y libpq-dev 2>/dev/null || true
        fi
        ;;
    centos|rhel|fedora|rocky|almalinux)
        if [ "$WITH_GUI" = true ]; then
            echo "安装 postgresql-devel, python3-tkinter..."
            sudo yum install -y postgresql-devel python3-tkinter 2>/dev/null || true
        else
            echo "安装 postgresql-devel (PostgreSQL 客户端库)..."
            sudo yum install -y postgresql-devel 2>/dev/null || true
        fi
        ;;
    arch|manjaro)
        if [ "$WITH_GUI" = true ]; then
            echo "安装 postgresql-libs, tk..."
            sudo pacman -S --noconfirm postgresql-libs tk 2>/dev/null || true
        else
            echo "安装 postgresql-libs (PostgreSQL 客户端库)..."
            sudo pacman -S --noconfirm postgresql-libs 2>/dev/null || true
        fi
        ;;
esac
echo ""

# ---------- 安装 Python 依赖 ----------
echo "安装 Python 依赖..."
$PYTHON -m pip install --upgrade pip

echo "安装 psycopg2-binary..."
$PYTHON -m pip install psycopg2-binary

if [ "$WITH_GUI" = true ]; then
    echo "安装 customtkinter..."
    $PYTHON -m pip install customtkinter 2>/dev/null || {
        echo "  [警告] customtkinter 安装失败，GUI 模式将不可用"
        echo "  CLI/定时合并模式不受影响"
    }
fi

echo "安装 PyYAML..."
$PYTHON -m pip install pyyaml

echo "安装 requests..."
$PYTHON -m pip install requests

echo ""

# ---------- 验证安装 ----------
echo "========================================"
echo "  验证安装..."
echo "========================================"
echo ""

# 核心依赖（始终需要）
MISSING=$($PYTHON -c "
import importlib.util
required = ['psycopg2', 'yaml', 'requests']
ok = True
for dep in required:
    spec = importlib.util.find_spec(dep)
    if spec is None:
        print(f'  [MISSING] {dep}')
        ok = False
    else:
        print(f'  [OK]      {dep}')
# GUI 依赖（可选）
gui_dep = importlib.util.find_spec('customtkinter')
if gui_dep is None:
    print(f'  [SKIP]    customtkinter (GUI 不可用)')
else:
    print(f'  [OK]      customtkinter')

if not ok:
    exit(1)
" 2>&1)

echo "$MISSING"
echo ""

if echo "$MISSING" | grep -q "MISSING"; then
    echo "部分核心依赖安装失败，请检查网络连接后重试"
    exit 1
else
    echo "========================================"
    echo "  安装完成！"
    echo "========================================"
    echo ""
    echo "使用方法:"
    echo "  定时合并（推荐）:  ./start.sh"
    echo "  一次性合并:        ./start.sh cli"
    echo "  数据库监控:        ./start.sh monitor"
    echo ""
    if [ "$WITH_GUI" = false ]; then
        echo "如需 GUI 模式:  ./install.sh --gui"
    fi
    echo "首次使用请先修改 config.yaml 配置文件中的数据库连接信息"
    echo ""
fi
