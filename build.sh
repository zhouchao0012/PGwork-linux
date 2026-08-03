#!/bin/bash
# ============================================================
# PGworkMerge Linux 打包脚本（PyInstaller）
# ============================================================
# 将项目打包为独立可执行文件，目标服务器无需安装 Python 环境
#
# 重要提示：
#   - 必须在与目标服务器相同或更旧版本的 Linux 上构建
#   - 打包机器的 glibc 版本必须 <= 目标服务器
#   - 推荐用 CentOS 7 或 Ubuntu 18.04 构建兼容性最好
# ============================================================

set -e

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

echo "========================================"
echo "  PGworkMerge Linux 打包构建"
echo "========================================"
echo ""

# ---------- 检测 Python ----------
if command -v python3 &> /dev/null; then
    PYTHON=python3
elif command -v python &> /dev/null; then
    PYTHON=python
else
    echo "错误: 未找到 Python，请先安装 Python 3.9+"
    exit 1
fi

echo "Python: $($PYTHON --version)"
echo ""

# ---------- 安装 PyInstaller ----------
echo "[1/3] 安装 PyInstaller..."
$PYTHON -m pip install pyinstaller --quiet
echo "  PyInstaller $($PYTHON -c 'import PyInstaller; print(PyInstaller.__version__)')"
echo ""

# ---------- 安装依赖 ----------
echo "[2/3] 安装项目依赖..."
$PYTHON -m pip install -r requirements.txt --quiet
echo "  依赖安装完成"
echo ""

# ---------- 清理旧构建 ----------
echo "[3/3] 开始打包..."
rm -rf build dist __pycache__ gui/__pycache__ .app.lock
rm -f *.spec

# ---------- GUI 可执行文件（包含图形界面） ----------
echo ""
echo "  打包 GUI 版本: PGworkMerge..."

$PYTHON -m PyInstaller \
    --onefile \
    --windowed \
    --name "PGworkMerge" \
    --add-data "config.yaml:." \
    --add-data "merge.py:." \
    --collect-all customtkinter \
    --hidden-import psycopg2 \
    --hidden-import yaml \
    --hidden-import requests \
    --hidden-import fcntl \
    --clean \
    gui/main.py

echo "  GUI 版本打包完成: dist/PGworkMerge"
echo ""

# ---------- CLI 可执行文件（命令行后台模式） ----------
echo "  打包 CLI 版本: PGworkMerge-cli..."

# 创建一个简单的 CLI 入口
cat > cli_entry.py << 'PYEOF'
#!/usr/bin/env python3
"""命令行合并入口"""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import merge

if __name__ == "__main__":
    config = merge.load_config("config.yaml")
    merge.run_merge_once(config, log_prefix="manual")
PYEOF

$PYTHON -m PyInstaller \
    --onefile \
    --console \
    --name "PGworkMerge-cli" \
    --add-data "config.yaml:." \
    --add-data "merge.py:." \
    --hidden-import psycopg2 \
    --hidden-import yaml \
    --hidden-import requests \
    --hidden-import fcntl \
    --clean \
    cli_entry.py

rm -f cli_entry.py
echo "  CLI 版本打包完成: dist/PGworkMerge-cli"
echo ""

# ---------- 清理 ----------
rm -rf build __pycache__ gui/__pycache__ *.spec cli_entry.py 2>/dev/null || true

# ---------- 完成 ----------
echo "========================================"
echo "  打包完成！"
echo "========================================"
echo ""
echo "生成的文件:"
ls -lh dist/
echo ""
echo "部署方法:"
echo "  1. 将 dist/PGworkMerge 复制到目标 Linux 服务器"
echo "  2. chmod +x PGworkMerge"
echo "  3. 在同目录下放置 config.yaml 配置文件"
echo "  4. 运行: ./PGworkMerge"
echo ""
echo "注意事项:"
echo "  - 打包机器的 glibc 版本必须 <= 目标服务器"
echo "  - 如需跨发行版兼容，建议在 CentOS 7 或 Ubuntu 18.04 上构建"
echo "  - CLI 版本适用于无桌面环境的服务器"
echo ""
