#!/bin/bash
# ============================================================
# PGworkMerge Linux 安装脚本
# ============================================================
# 自动安装 Python 依赖和系统组件
# ============================================================
# 支持: Ubuntu/Debian, CentOS/RHEL/Fedora, Arch Linux
# ============================================================

set -e

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

echo "========================================"
echo "  PGworkMerge Linux 安装脚本"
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
            sudo apt-get install -y python3 python3-pip python3-tk
            ;;
        centos|rhel|fedora|rocky|almalinux)
            sudo yum install -y python3 python3-pip python3-tkinter
            ;;
        arch|manjaro)
            sudo pacman -S --noconfirm python python-pip tk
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
        echo "安装 libpq-dev (PostgreSQL 客户端库)..."
        sudo apt-get install -y libpq-dev python3-tk 2>/dev/null || true
        ;;
    centos|rhel|fedora|rocky|almalinux)
        echo "安装 postgresql-devel 和 tkinter..."
        sudo yum install -y postgresql-devel python3-tkinter 2>/dev/null || true
        ;;
    arch|manjaro)
        echo "安装 postgresql-libs 和 tk..."
        sudo pacman -S --noconfirm postgresql-libs tk 2>/dev/null || true
        ;;
esac
echo ""

# ---------- 安装 Python 依赖 ----------
echo "安装 Python 依赖..."
$PYTHON -m pip install --upgrade pip

# 按顺序安装依赖
echo "安装 psycopg2-binary..."
$PYTHON -m pip install psycopg2-binary

echo "安装 customtkinter..."
$PYTHON -m pip install customtkinter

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

MISSING=$($PYTHON -c "
import importlib.util
deps = ['psycopg2', 'customtkinter', 'yaml', 'requests']
ok = True
for dep in deps:
    spec = importlib.util.find_spec(dep)
    if spec is None:
        print(f'  [MISSING] {dep}')
        ok = False
    else:
        print(f'  [OK]      {dep}')
if not ok:
    exit(1)
" 2>&1)

echo "$MISSING"
echo ""

if echo "$MISSING" | grep -q "MISSING"; then
    echo "部分依赖安装失败，请检查网络连接后重试"
    exit 1
else
    echo "========================================"
    echo "  安装完成！"
    echo "========================================"
    echo ""
    echo "使用方法:"
    echo "  GUI 模式:      ./start.sh"
    echo "  命令行合并:     ./start.sh merge"
    echo "  定时合并:       ./start.sh schedule"
    echo "  数据库监控:     ./start.sh monitor"
    echo "  查看帮助:       ./start.sh help"
    echo ""
    echo "首次使用请先修改 config.yaml 配置文件中的数据库连接信息"
    echo ""
fi
