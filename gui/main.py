"""
数据库合并管理平台 (PostgreSQL) - CustomTkinter 桌面 GUI
"""

import sys
import os
import re
import time
import threading
import subprocess
import datetime

# 路径定位：区分开发模式和 PyInstaller 打包模式
_FROZEN = getattr(sys, 'frozen', False)
if _FROZEN:
    # exe 模式：以 exe 所在目录为项目根目录
    _PROJECT_ROOT = os.path.dirname(sys.executable)
    # 注意：不将 _PROJECT_ROOT 插入 sys.path 前端，避免覆盖 PyInstaller 打包的模块
else:
    # 开发模式：以 main.py 的上级目录为项目根目录
    _APP_DIR = os.path.dirname(os.path.abspath(__file__))
    _PROJECT_ROOT = os.path.dirname(_APP_DIR)  # PGwork/
    sys.path.insert(0, _PROJECT_ROOT)

import customtkinter as ctk
import yaml

# ── 在 import psycopg2 之前设置，确保 libpq 握手阶段使用 UTF8 ──
os.environ["PGCLIENTENCODING"] = "UTF8"
if sys.platform == "win32":
    try:
        import ctypes
        ctypes.windll.kernel32.SetEnvironmentVariableW("PGCLIENTENCODING", "UTF8")
    except Exception:
        pass

import psycopg2
import tkinter.messagebox as messagebox
import merge as merge_mod
import logging

# ──────────────────────────────────────────────
# 常量与配置
# ──────────────────────────────────────────────

APP_TITLE = "数据库合并管理平台 (PostgreSQL)"
APP_WIDTH = 1100
APP_HEIGHT = 700
SIDEBAR_WIDTH = 220
CYAN = "#06b6d4"
CYAN_HOVER = "#0891b2"
DARK_BG = "#1e1e2e"
CARD_BG = "#2a2a3d"
SIDEBAR_BG = "#181825"
TEXT_PRIMARY = "#e0e0e0"
TEXT_SECONDARY = "#a0a0b0"
BORDER_COLOR = "#3a3a50"
RED = "#ef4444"
GREEN = "#22c55e"
ORANGE = "#f59e0b"

CONFIG_PATH = os.path.join(_PROJECT_ROOT, "config.yaml")
LOGS_DIR = os.path.join(_PROJECT_ROOT, "logs")
MERGE_SCRIPT = os.path.join(_PROJECT_ROOT, "merge.py")
MERGE_WORKER_ARG = "--pgwork-worker-merge"

NAV_ITEMS = [
    ("📊", "仪表盘"),
    ("🗄️", "源管理"),
    ("🔄", "合并操作"),
    ("⏰", "定时任务"),
    ("📋", "执行日志"),
]


def _build_merge_worker_command(prefix="manual", resume=False):
    """构建合并 worker 命令。EXE 模式用当前 exe 的隐藏 worker 入口。"""
    if _FROZEN:
        cmd = [sys.executable, MERGE_WORKER_ARG, "--prefix", prefix]
    else:
        cmd = [sys.executable, "-u", MERGE_SCRIPT, "--once", "--prefix", prefix]
    if resume:
        cmd.append("--resume")
    return cmd


def _get_worker_env():
    """获取 worker 子进程的环境变量，强制 UTF-8 输出避免中文乱码。"""
    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"
    return env


def _decode_output_bytes(data):
    """健壮地解码子进程输出字节，优先 UTF-8，失败则回退到 GBK。"""
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        try:
            return data.decode("gbk")
        except UnicodeDecodeError:
            return data.decode("utf-8", errors="replace")


def _run_merge_worker_from_cli():
    """PyInstaller worker 入口：不启动 GUI，只执行一次合并。"""
    args = sys.argv[1:]
    if MERGE_WORKER_ARG not in args:
        return False

    prefix = "manual"
    resume = False
    i = 0
    while i < len(args):
        if args[i] == "--prefix" and i + 1 < len(args):
            prefix = args[i + 1]
            i += 1
        elif args[i] == "--resume":
            resume = True
        i += 1

    config = merge_mod.load_config(CONFIG_PATH)
    merge_mod.run_merge_once(config, log_prefix=prefix, resume=resume)
    return True


# ──────────────────────────────────────────────
# 工具函数
# ──────────────────────────────────────────────

def load_config():
    """加载配置文件（兼容 UTF-8 / GBK / Latin-1 编码）。
    返回 (config_dict, None) 成功，或 (None, error_msg) 失败。
    为保持向后兼容，也可直接 if not load_config() 判断。
    """
    if not os.path.exists(CONFIG_PATH):
        return None

    # 依次尝试多种编码读取文件内容
    content = None
    for enc in ("utf-8", "gbk", "utf-8-sig", "latin-1"):
        try:
            with open(CONFIG_PATH, "r", encoding=enc) as f:
                content = f.read()
            break
        except UnicodeDecodeError:
            continue
    if content is None:
        return None

    # 解析 YAML
    try:
        config = yaml.safe_load(content)
    except yaml.YAMLError as e:
        # YAML 语法错误，给出具体提示
        _yaml_error_msg = f"配置文件格式错误：{e}"
        # 返回一个带 _error 属性的对象，使 bool() 为 True 但可检测错误
        class _ConfigLoadError:
            def __bool__(self): return False
            def __nonzero__(self): return False
        err = _ConfigLoadError()
        err._error_msg = _yaml_error_msg
        return err

    if config is None:
        return None
    return config


def _check_config(config, show_error=True):
    """检查 load_config() 返回值，如果失败则弹窗提示具体原因。
    返回 True 表示配置有效，False 表示失败。
    """
    if config is not None and hasattr(config, '_error_msg'):
        if show_error:
            messagebox.showerror("配置错误", config._error_msg)
        return False
    if not config:
        if show_error:
            messagebox.showerror("配置错误", "配置文件不存在或为空，请确保 config.yaml 与程序在同一目录。")
        return False
    return True


def _safe_config(config):
    """将 load_config() 的返回值安全转为 dict。
    如果配置有效则原样返回，否则返回空 dict（用于 UI 初始化等容错场景）。
    """
    if config is None or (hasattr(config, '_error_msg')):
        return {}
    return config


def save_config(config):
    """保存配置文件"""
    with open(CONFIG_PATH, "w", encoding="utf-8") as f:
        yaml.dump(config, f, default_flow_style=False, allow_unicode=True)


def _parse_log_filename(fn):
    """从日志文件名解析 (前缀, 时间戳)。格式: {prefix}_YYYYMMDD_HHMMSS.log
    返回 (prefix, timestamp) 或 (None, None)。
    """
    m = re.match(r"(manual|auto|merge)_(\d{8})_(\d{6})\.log$", fn)
    if m:
        try:
            prefix = m.group(1)
            dt = datetime.datetime.strptime(m.group(2) + m.group(3), "%Y%m%d%H%M%S")
            return prefix, dt.timestamp()
        except ValueError:
            pass
    # 旧格式兼容: merge_YYYYMMDD_HHMMSS.log
    m2 = re.match(r"merge_(\d{8})_(\d{6})\.log$", fn)
    if m2:
        try:
            dt = datetime.datetime.strptime(m2.group(1) + m2.group(2), "%Y%m%d%H%M%S")
            return "merge", dt.timestamp()
        except ValueError:
            pass
    # 无法解析文件名时回退到 mtime
    fp = os.path.join(LOGS_DIR, fn)
    return "merge", os.path.getmtime(fp)


def get_log_files():
    """获取日志文件列表（按文件名中的创建时间倒序）。
    返回 [(filename, timestamp, size, prefix), ...]
    """
    if not os.path.exists(LOGS_DIR):
        return []
    files = []
    for fn in os.listdir(LOGS_DIR):
        if fn.endswith(".log") and any(fn.startswith(p + "_") for p in ("merge", "manual", "auto")):
            fp = os.path.join(LOGS_DIR, fn)
            prefix, ts = _parse_log_filename(fn)
            files.append((fn, ts, os.path.getsize(fp), prefix))
    files.sort(key=lambda x: x[1], reverse=True)
    return files


def get_last_log_info():
    """从最近的日志文件提取可合并表数等信息"""
    logs = get_log_files()
    if not logs:
        return None
    fp = os.path.join(LOGS_DIR, logs[0][0])
    try:
        with open(fp, "r", encoding="utf-8") as f:
            content = f.read()
    except Exception:
        return None

    info = {"mtime": logs[0][1], "tables": 0, "success": False}
    # 兼容新旧日志格式："可合并的表（字段取并集）" 和 "字段完全一致的表"
    m = re.search(r"可合并的表（字段取并集）: \[(.*?)\]", content)
    if not m:
        m = re.search(r"字段完全一致的表: \[(.*?)\]", content)
    if m:
        if m.group(1).strip():
            info["tables"] = len([t.strip().strip("'\"") for t in m.group(1).split(",") if t.strip()])
        else:
            info["tables"] = 0
    else:
        m2 = re.search(r"可合并的表（字段取并集）: 无", content)
        if not m2:
            m2 = re.search(r"字段完全一致的表: 无", content)
        if m2:
            info["tables"] = 0

    if "[校验] 所有行数校验通过" in content:
        info["success"] = True
    elif "[校验] 存在行数不一致" in content:
        info["success"] = False
    elif "合并脚本 (PostgreSQL) - 完成" in content:
        info["success"] = True

    return info


def format_size(size_bytes):
    """格式化文件大小"""
    if size_bytes < 1024:
        return f"{size_bytes} B"
    elif size_bytes < 1024 * 1024:
        return f"{size_bytes / 1024:.1f} KB"
    else:
        return f"{size_bytes / (1024 * 1024):.1f} MB"


def test_pg_connection(host, port, user, password, dbname="", timeout=5):
    """测试 PostgreSQL 连接"""
    # 自动解析 JDBC URL
    parsed = merge_mod.parse_jdbc_url(host)
    if parsed:
        host = parsed["host"]
        port = parsed.get("port", port)
        # JDBC URL 中的值作为默认值，不覆盖显式传入的非空参数
        if not dbname and "dbname" in parsed:
            dbname = parsed["dbname"]
        if not user and "user" in parsed:
            user = parsed["user"]
        if not password and "password" in parsed:
            password = parsed["password"]

    try:
        # PGCLIENTENCODING 已在模块顶部全局设置
        conn = psycopg2.connect(
            host=host, port=int(port), user=user, password=password or "",
            dbname=dbname if dbname else "postgres",
            connect_timeout=timeout,
        )
        conn.close()
        return True, "连接成功"
    except UnicodeDecodeError:
        return False, "连接失败：数据库不存在或连接参数错误（服务器返回了非UTF-8编码的错误消息）"
    except Exception as e:
        return False, str(e)


def _resolve_jdbc_in_dict(db_info: dict):
    """如果 db_info 的 host 字段是 JDBC URL，自动拆分为独立参数并写入 dict。"""
    parsed = merge_mod.parse_jdbc_url(db_info.get("host", ""))
    if parsed:
        for k, v in parsed.items():
            db_info.setdefault(k, v)
        db_info["host"] = parsed["host"]
        if "port" in parsed:
            db_info["port"] = parsed["port"]


def show_toast(parent, title, message, duration=4000):
    """在屏幕右下角显示一个自动消失的 Toast 通知"""
    toast = ctk.CTkToplevel(parent)
    toast.overrideredirect(True)
    toast.attributes("-topmost", True)
    toast.configure(fg_color="#2a2a3d")

    # 定位到屏幕右下角
    toast.update_idletasks()
    tw, th = 320, 80
    sw = toast.winfo_screenwidth()
    sh = toast.winfo_screenheight()
    x = sw - tw - 20
    y = sh - th - 60
    toast.geometry(f"{tw}x{th}+{x}+{y}")

    # 内容
    inner = ctk.CTkFrame(toast, fg_color=CARD_BG, corner_radius=10)
    inner.pack(fill="both", expand=True, padx=2, pady=2)

    ctk.CTkLabel(inner, text=title, font=ctk.CTkFont(size=13, weight="bold"),
                  text_color=CYAN, anchor="w").pack(anchor="w", padx=12, pady=(10, 2))
    ctk.CTkLabel(inner, text=message, font=ctk.CTkFont(size=11),
                  text_color=TEXT_PRIMARY, anchor="w", wraplength=280).pack(anchor="w", padx=12, pady=(0, 10))

    # 自动关闭
    toast.after(duration, toast.destroy)


# ──────────────────────────────────────────────
# 主应用类
# ──────────────────────────────────────────────

class App(ctk.CTk):
    def __init__(self):
        super().__init__()

        ctk.set_appearance_mode("dark")
        ctk.set_default_color_theme("blue")

        self.title(APP_TITLE)
        self.geometry(f"{APP_WIDTH}x{APP_HEIGHT}")
        self.minsize(900, 600)
        self.configure(fg_color=DARK_BG)

        self.current_page = 0
        self.merge_process = None
        self.merge_running = False
        self._merge_thread = None  # exe 模式下合并工作线程引用
        self.schedule_thread = None
        self.schedule_stop_event = threading.Event()
        self._next_merge_time = None
        self.schedule_process = None
        self._auto_toast = None  # 跟踪当前自动合并 toast 窗口
        self._discovered_table_count = None  # 探测结果缓存

        # 构建布局
        self._build_sidebar()
        self._build_content_area()

        # 显示默认页面
        self._show_page(0)

        # 注册窗口关闭事件，确保关闭窗口时停止所有后台线程和子进程
        self.protocol("WM_DELETE_WINDOW", self._on_close)

        # 如果配置中已启用定时任务，启动后台线程
        self._init_schedule_from_config()

        # 定时刷新倒计时（每10秒）
        self._tick_schedule_countdown()

    # ────── 侧边栏 ──────

    def _build_sidebar(self):
        self.sidebar = ctk.CTkFrame(self, width=SIDEBAR_WIDTH, fg_color=SIDEBAR_BG, corner_radius=0)
        self.sidebar.pack(side="left", fill="y")
        self.sidebar.pack_propagate(False)

        # 标题
        title_label = ctk.CTkLabel(
            self.sidebar, text="PG数据库合并",
            font=ctk.CTkFont(size=18, weight="bold"), text_color=CYAN,
        )
        title_label.pack(pady=(25, 30), padx=15, anchor="w")

        # 导航按钮
        self.nav_buttons = []
        for i, (icon, label) in enumerate(NAV_ITEMS):
            btn = ctk.CTkButton(
                self.sidebar, text=f"{icon} {label}",
                font=ctk.CTkFont(size=14), anchor="w",
                fg_color="transparent", text_color=TEXT_SECONDARY,
                hover_color="#2a2a40", corner_radius=8,
                height=40, command=lambda idx=i: self._show_page(idx),
            )
            btn.pack(pady=2, padx=10, fill="x")
            self.nav_buttons.append(btn)

        # 底部状态
        self.sidebar_bottom = ctk.CTkFrame(self.sidebar, fg_color="transparent")
        self.sidebar_bottom.pack(side="bottom", fill="x", padx=15, pady=15)

        self.schedule_status_label = ctk.CTkLabel(
            self.sidebar_bottom, text="⏸ 定时任务: 未启用",
            font=ctk.CTkFont(size=12), text_color=TEXT_SECONDARY,
        )
        self.schedule_status_label.pack(anchor="w")

    # ────── 内容区域 ──────

    def _build_content_area(self):
        self.content_area = ctk.CTkFrame(self, fg_color=DARK_BG, corner_radius=0)
        self.content_area.pack(side="right", fill="both", expand=True)

        self.pages = []
        self._build_dashboard_page()
        self._build_sources_page()
        self._build_merge_page()
        self._build_schedule_page()
        self._build_logs_page()

    def _show_page(self, index):
        self.current_page = index
        for i, page in enumerate(self.pages):
            if i == index:
                page.pack(fill="both", expand=True, padx=20, pady=20)
            else:
                page.pack_forget()

        # 更新导航按钮样式
        for i, btn in enumerate(self.nav_buttons):
            if i == index:
                btn.configure(fg_color="#2a2a40", text_color=CYAN)
            else:
                btn.configure(fg_color="transparent", text_color=TEXT_SECONDARY)

        # 切换到特定页面时刷新数据
        if index == 0:
            self._refresh_dashboard()
        elif index == 1:
            self._refresh_sources()
        elif index == 4:
            self._refresh_logs()

    # ────── 工具方法 ──────

    def _make_stat_card(self, parent, value, label, row, col):
        """创建统计卡片"""
        card = ctk.CTkFrame(parent, fg_color=CARD_BG, corner_radius=8, height=100)
        card.grid(row=row, column=col, padx=10, pady=10, sticky="nsew")
        card.grid_propagate(False)

        # 左侧青色边条
        border = ctk.CTkFrame(card, fg_color=CYAN, width=4, corner_radius=0)
        border.pack(side="left", fill="y", padx=(0, 0))

        inner = ctk.CTkFrame(card, fg_color="transparent")
        inner.pack(side="left", fill="both", expand=True, padx=15, pady=15)

        val_label = ctk.CTkLabel(inner, text=str(value), font=ctk.CTkFont(size=28, weight="bold"), text_color=CYAN)
        val_label.pack(anchor="w")

        lbl = ctk.CTkLabel(inner, text=label, font=ctk.CTkFont(size=13), text_color=TEXT_SECONDARY)
        lbl.pack(anchor="w", pady=(4, 0))

        return val_label

    # ──────────────────────────────────────────
    # Page 1: 仪表盘
    # ──────────────────────────────────────────

    def _build_dashboard_page(self):
        page = ctk.CTkScrollableFrame(self.content_area, fg_color=DARK_BG, corner_radius=0)
        self.pages.append(page)

        # 标题
        ctk.CTkLabel(page, text="仪表盘", font=ctk.CTkFont(size=22, weight="bold"),
                      text_color=TEXT_PRIMARY).pack(anchor="w", pady=(0, 15))

        # 统计卡片 2x2
        stats_frame = ctk.CTkFrame(page, fg_color="transparent")
        stats_frame.pack(fill="x", pady=(0, 20))
        stats_frame.grid_columnconfigure(0, weight=1)
        stats_frame.grid_columnconfigure(1, weight=1)

        self.stat_source_count = self._make_stat_card(stats_frame, "0", "源库数量", 0, 0)
        self.stat_target_db = self._make_stat_card(stats_frame, "-", "目标数据库", 0, 1)
        self.stat_table_count = self._make_stat_card(stats_frame, "0", "可合并表数", 1, 0)
        self.stat_last_merge = self._make_stat_card(stats_frame, "-", "上次合并时间", 1, 1)

        # 快捷操作
        actions_frame = ctk.CTkFrame(page, fg_color="transparent")
        actions_frame.pack(fill="x", pady=(0, 20))

        ctk.CTkLabel(actions_frame, text="快捷操作", font=ctk.CTkFont(size=16, weight="bold"),
                      text_color=TEXT_PRIMARY).pack(anchor="w", pady=(0, 10))

        btn_frame = ctk.CTkFrame(actions_frame, fg_color="transparent")
        btn_frame.pack(fill="x")

        ctk.CTkButton(btn_frame, text="▶  立即合并", font=ctk.CTkFont(size=14, weight="bold"),
                       fg_color=CYAN, hover_color=CYAN_HOVER, text_color="white",
                       width=160, height=40, command=self._quick_merge).pack(side="left", padx=(0, 15))

        ctk.CTkButton(btn_frame, text="✏  编辑配置", font=ctk.CTkFont(size=14),
                       fg_color="#3a3a50", hover_color="#4a4a60", text_color=TEXT_PRIMARY,
                       width=130, height=40, command=lambda: self._show_page(1)).pack(side="left")

        # 最近执行
        ctk.CTkLabel(page, text="最近执行", font=ctk.CTkFont(size=16, weight="bold"),
                      text_color=TEXT_PRIMARY).pack(anchor="w", pady=(0, 10))

        self.recent_logs_frame = ctk.CTkFrame(page, fg_color=CARD_BG, corner_radius=8)
        self.recent_logs_frame.pack(fill="x")

        # 表头
        header = ctk.CTkFrame(self.recent_logs_frame, fg_color="transparent")
        header.pack(fill="x", padx=15, pady=(10, 5))
        ctk.CTkLabel(header, text="时间", font=ctk.CTkFont(size=12, weight="bold"),
                      text_color=TEXT_SECONDARY, width=180).pack(side="left")
        ctk.CTkLabel(header, text="状态", font=ctk.CTkFont(size=12, weight="bold"),
                      text_color=TEXT_SECONDARY, width=80).pack(side="left")
        ctk.CTkLabel(header, text="操作", font=ctk.CTkFont(size=12, weight="bold"),
                      text_color=TEXT_SECONDARY, width=60).pack(side="left")

        self.recent_logs_list = ctk.CTkFrame(self.recent_logs_frame, fg_color="transparent")
        self.recent_logs_list.pack(fill="x", padx=15, pady=(0, 10))

    def _refresh_dashboard(self):
        config = load_config()
        if config:
            sources = config.get("sources", [])
            target = config.get("target", {})
            self.stat_source_count.configure(text=str(len(sources)))
            self.stat_target_db.configure(text=target.get("dbname", "-"))
        else:
            self.stat_source_count.configure(text="0")
            self.stat_target_db.configure(text="-")

        info = get_last_log_info()
        if info:
            # 优先使用探测缓存（探测后立即更新，不等合并）
            if self._discovered_table_count is not None and info.get("tables") == 0:
                self.stat_table_count.configure(text=str(self._discovered_table_count))
            else:
                self.stat_table_count.configure(text=str(info["tables"]))
            t = datetime.datetime.fromtimestamp(info["mtime"])
            self.stat_last_merge.configure(text=t.strftime("%m-%d %H:%M"))
        elif self._discovered_table_count is not None:
            self.stat_table_count.configure(text=str(self._discovered_table_count))
            self.stat_last_merge.configure(text="-")
        else:
            self.stat_table_count.configure(text="0")
            self.stat_last_merge.configure(text="-")

        # 刷新最近执行列表
        for w in self.recent_logs_list.winfo_children():
            w.destroy()

        logs = get_log_files()[:5]
        _PREFIX_LABEL = {"manual": "手动", "auto": "自动", "merge": "合并"}
        _PREFIX_COLOR = {"manual": "#60a5fa", "auto": "#f59e0b", "merge": TEXT_SECONDARY}
        for fn, mtime, size, prefix in logs:
            row = ctk.CTkFrame(self.recent_logs_list, fg_color="transparent", height=32)
            row.pack(fill="x", pady=2)

            t = datetime.datetime.fromtimestamp(mtime)
            ctk.CTkLabel(row, text=t.strftime("%Y-%m-%d %H:%M:%S"),
                          font=ctk.CTkFont(size=12), text_color=TEXT_PRIMARY, width=160).pack(side="left")

            # 类型标签
            tag_text = _PREFIX_LABEL.get(prefix, prefix)
            tag_color = _PREFIX_COLOR.get(prefix, TEXT_SECONDARY)
            ctk.CTkLabel(row, text=tag_text, font=ctk.CTkFont(size=11, weight="bold"),
                          text_color=tag_color, width=50).pack(side="left")

            # 读取状态
            fp = os.path.join(LOGS_DIR, fn)
            status = "未知"
            status_color = TEXT_SECONDARY
            try:
                with open(fp, "r", encoding="utf-8") as f:
                    content = f.read()
                if "[校验] 所有行数校验通过" in content:
                    status = "成功"
                    status_color = GREEN
                elif "[校验] 行数校验完成" in content:
                    status = "去重"
                    status_color = ORANGE
                elif "ERROR" in content:
                    status = "失败"
                    status_color = RED
                elif "合并脚本 (PostgreSQL) - 完成" in content:
                    status = "成功"
                    status_color = GREEN
            except Exception:
                pass

            ctk.CTkLabel(row, text=status, font=ctk.CTkFont(size=12, weight="bold"),
                          text_color=status_color, width=80).pack(side="left")

            ctk.CTkButton(row, text="查看", font=ctk.CTkFont(size=11), width=50, height=26,
                           fg_color="#3a3a50", hover_color="#4a4a60", text_color=TEXT_PRIMARY,
                           command=lambda f=fn: self._view_log_from_dashboard(f)).pack(side="left")

    def _view_log_from_dashboard(self, filename):
        self._show_page(4)
        self._load_log_content(filename)

    def _quick_merge(self):
        self._show_page(2)
        self._start_merge()

    # ──────────────────────────────────────────
    # Page 2: 数据源管理
    # ──────────────────────────────────────────

    def _build_sources_page(self):
        page = ctk.CTkScrollableFrame(self.content_area, fg_color=DARK_BG, corner_radius=0)
        self.pages.append(page)

        ctk.CTkLabel(page, text="数据源管理", font=ctk.CTkFont(size=22, weight="bold"),
                      text_color=TEXT_PRIMARY).pack(anchor="w", pady=(0, 15))

        # 目标数据库区域
        target_section = ctk.CTkFrame(page, fg_color=CARD_BG, corner_radius=8)
        target_section.pack(fill="x", pady=(0, 15))

        target_header = ctk.CTkFrame(target_section, fg_color="transparent")
        target_header.pack(fill="x", padx=15, pady=(12, 8))

        ctk.CTkLabel(target_header, text="🎯 目标数据库", font=ctk.CTkFont(size=15, weight="bold"),
                      text_color=CYAN).pack(side="left")

        ctk.CTkButton(target_header, text="编辑", font=ctk.CTkFont(size=12), width=60, height=28,
                       fg_color="#3a3a50", hover_color="#4a4a60", text_color=TEXT_PRIMARY,
                       command=self._edit_target).pack(side="right", padx=(5, 0))

        ctk.CTkButton(target_header, text="测试连接", font=ctk.CTkFont(size=12), width=80, height=28,
                       fg_color="#3a3a50", hover_color="#4a4a60", text_color=TEXT_PRIMARY,
                       command=self._test_target_connection).pack(side="right")

        self.target_info_label = ctk.CTkLabel(
            target_section, text="", font=ctk.CTkFont(size=13), text_color=TEXT_PRIMARY,
            justify="left", anchor="w",
        )
        self.target_info_label.pack(fill="x", padx=15, pady=(0, 12))

        # 目标库编辑区域（默认隐藏）
        self.target_edit_frame = ctk.CTkFrame(target_section, fg_color="transparent")
        self.target_edit_entries = {}
        self._build_db_form(self.target_edit_frame, self.target_edit_entries, include_id=False)
        btn_row = ctk.CTkFrame(self.target_edit_frame, fg_color="transparent")
        btn_row.pack(fill="x", pady=(10, 10))
        ctk.CTkButton(btn_row, text="保存", font=ctk.CTkFont(size=12), width=80, height=30,
                       fg_color=CYAN, hover_color=CYAN_HOVER, text_color="white",
                       command=self._save_target).pack(side="left", padx=(0, 10))
        ctk.CTkButton(btn_row, text="取消", font=ctk.CTkFont(size=12), width=80, height=30,
                       fg_color="#3a3a50", hover_color="#4a4a60", text_color=TEXT_PRIMARY,
                       command=self._cancel_target_edit).pack(side="left")

        # 源数据库区域
        sources_header = ctk.CTkFrame(page, fg_color="transparent")
        sources_header.pack(fill="x", pady=(5, 10))

        ctk.CTkLabel(sources_header, text="📂 源数据库列表", font=ctk.CTkFont(size=15, weight="bold"),
                      text_color=CYAN).pack(side="left")

        ctk.CTkButton(sources_header, text="+ 添加源库", font=ctk.CTkFont(size=12), width=100, height=30,
                       fg_color=CYAN, hover_color=CYAN_HOVER, text_color="white",
                       command=self._add_source).pack(side="right")

        self.sources_list_frame = ctk.CTkFrame(page, fg_color="transparent")
        self.sources_list_frame.pack(fill="x")

    def _build_db_form(self, parent, entries_dict, include_id=True):
        """构建数据库连接表单"""
        fields = []
        if include_id:
            fields.append(("source_id", "source_id"))
        fields += [("host", "host"), ("port", "端口"), ("dbname", "数据库名"),
                    ("user", "用户名"), ("password", "密码")]

        form = ctk.CTkFrame(parent, fg_color="transparent")
        form.pack(fill="x", padx=5, pady=5)

        for i, (key, label) in enumerate(fields):
            row = i // 2
            col = (i % 2) * 2
            ctk.CTkLabel(form, text=label + ":", font=ctk.CTkFont(size=12),
                          text_color=TEXT_SECONDARY).grid(row=row, column=col, padx=(0, 5), pady=3, sticky="e")
            show = "*" if key == "password" else ""
            entry = ctk.CTkEntry(form, width=180, height=30, show=show, font=ctk.CTkFont(size=12))
            entry.grid(row=row, column=col + 1, padx=(0, 15), pady=3, sticky="w")
            entries_dict[key] = entry

    def _refresh_sources(self):
        config = load_config()
        if not _check_config(config, show_error=False):
            if config is not None and hasattr(config, '_error_msg'):
                self.target_info_label.configure(text=config._error_msg)
            else:
                self.target_info_label.configure(text="配置文件不存在或为空")
            return

        target = config.get("target", {})
        self.target_info_label.configure(
            text=f"  主机: {target.get('host', '-')}   端口: {target.get('port', '-')}   "
                 f"数据库: {target.get('dbname', '-')}   用户: {target.get('user', '-')}"
        )

        # 隐藏编辑区域
        self.target_edit_frame.pack_forget()

        # 刷新源库列表
        for w in self.sources_list_frame.winfo_children():
            w.destroy()

        sources = config.get("sources", [])
        for src in sources:
            card = ctk.CTkFrame(self.sources_list_frame, fg_color=CARD_BG, corner_radius=8)
            card.pack(fill="x", pady=5)

            info_row = ctk.CTkFrame(card, fg_color="transparent")
            info_row.pack(fill="x", padx=15, pady=(10, 5))

            ctk.CTkLabel(info_row, text=src.get("source_id", ""), font=ctk.CTkFont(size=14, weight="bold"),
                          text_color=CYAN).pack(side="left", padx=(0, 15))

            ctk.CTkLabel(info_row,
                          text=f"{src.get('host', '-')}:{src.get('port', '-')}/{src.get('dbname', '-')}   用户: {src.get('user', '-')}",
                          font=ctk.CTkFont(size=12), text_color=TEXT_PRIMARY).pack(side="left")

            btn_row = ctk.CTkFrame(info_row, fg_color="transparent")
            btn_row.pack(side="right")

            ctk.CTkButton(btn_row, text="测试连接", font=ctk.CTkFont(size=11), width=75, height=26,
                           fg_color="#3a3a50", hover_color="#4a4a60", text_color=TEXT_PRIMARY,
                           command=lambda s=src: self._test_source_connection(s)).pack(side="left", padx=(0, 5))

            ctk.CTkButton(btn_row, text="删除", font=ctk.CTkFont(size=11), width=55, height=26,
                           fg_color="#5a2020", hover_color="#7a3030", text_color=RED,
                           command=lambda s=src: self._delete_source(s)).pack(side="left")

            ctk.CTkLabel(card, text="", height=5).pack()

    def _edit_target(self):
        config = load_config()
        if not _check_config(config):
            return
        target = config.get("target", {})
        for key, entry in self.target_edit_entries.items():
            entry.delete(0, "end")
            entry.insert(0, str(target.get(key, "")))
        self.target_edit_frame.pack(fill="x", padx=15, pady=(0, 12))

    def _cancel_target_edit(self):
        self.target_edit_frame.pack_forget()

    def _save_target(self):
        config = load_config()
        if not _check_config(config):
            return
        for key, entry in self.target_edit_entries.items():
            val = entry.get().strip()
            if val:
                config["target"][key] = int(val) if key == "port" else val
        # 如果 host 字段是 JDBC URL，自动拆分为独立参数
        _resolve_jdbc_in_dict(config["target"])
        try:
            save_config(config)
            self.target_edit_frame.pack_forget()
            self._refresh_sources()
            messagebox.showinfo("成功", "目标数据库配置已保存")
        except Exception as e:
            messagebox.showerror("错误", f"保存失败: {e}")

    def _test_target_connection(self):
        config = load_config()
        if not _check_config(config):
            return
        t = config.get("target", {})
        self._do_test_connection(t.get("host", ""), t.get("port", 5432),
                                  t.get("user", ""), t.get("password", ""), t.get("dbname", ""))

    def _test_source_connection(self, src):
        self._do_test_connection(src.get("host", ""), src.get("port", 5432),
                                  src.get("user", ""), src.get("password", ""), src.get("dbname", ""))

    def _do_test_connection(self, host, port, user, password, dbname):
        def _run():
            ok, msg = test_pg_connection(host, int(port), user, password, dbname)
            if ok:
                self.after(0, lambda: messagebox.showinfo("连接测试", "✅ 连接成功！"))
            else:
                self.after(0, lambda: messagebox.showerror("连接测试", f"❌ 连接失败:\n{msg}"))

        threading.Thread(target=_run, daemon=True).start()

    def _delete_source(self, src):
        source_id = src.get("source_id", "")
        dialog = ctk.CTkInputDialog(text=f"确认删除源库 \"{source_id}\"？\n输入 yes 确认:", title="确认删除")
        result = dialog.get_input()
        if result and result.strip().lower() == "yes":
            config = load_config()
            if config:
                config["sources"] = [s for s in config.get("sources", []) if s.get("source_id") != source_id]
                try:
                    save_config(config)
                    self._refresh_sources()
                except Exception as e:
                    messagebox.showerror("错误", f"保存失败: {e}")

    def _add_source(self):
        """弹出添加源库对话框"""
        dialog = ctk.CTkToplevel(self)
        dialog.title("添加源库")
        dialog.geometry("500x350")
        dialog.configure(fg_color=DARK_BG)
        dialog.transient(self)
        dialog.grab_set()

        ctk.CTkLabel(dialog, text="添加源数据库", font=ctk.CTkFont(size=18, weight="bold"),
                      text_color=CYAN).pack(pady=(20, 15))

        form_frame = ctk.CTkFrame(dialog, fg_color="transparent")
        form_frame.pack(fill="x", padx=30)

        entries = {}
        fields = [("source_id", "source_id"), ("host", "host"), ("port", "端口"),
                   ("dbname", "数据库名"), ("user", "用户名"), ("password", "密码")]

        for i, (key, label) in enumerate(fields):
            row = i // 2
            col = (i % 2) * 2
            ctk.CTkLabel(form_frame, text=label + ":", font=ctk.CTkFont(size=12),
                          text_color=TEXT_SECONDARY).grid(row=row, column=col, padx=(0, 5), pady=5, sticky="e")
            show = "*" if key == "password" else ""
            entry = ctk.CTkEntry(form_frame, width=180, height=30, show=show, font=ctk.CTkFont(size=12))
            entry.grid(row=row, column=col + 1, padx=(0, 15), pady=5, sticky="w")
            entries[key] = entry

        def _save():
            new_src = {}
            for key, entry in entries.items():
                val = entry.get().strip()
                if not val and key != "password":
                    messagebox.showwarning("提示", f"请填写 {key}")
                    return
                new_src[key] = int(val) if key == "port" else val
            if not new_src.get("password"):
                new_src["password"] = ""
            # 如果 host 字段是 JDBC URL，自动拆分为独立参数
            _resolve_jdbc_in_dict(new_src)

            config = load_config()
            if not _check_config(config):
                return
            existing_ids = [s.get("source_id") for s in config.get("sources", [])]
            if new_src["source_id"] in existing_ids:
                messagebox.showerror("错误", "source_id 已存在")
                return
            config["sources"].append(new_src)
            try:
                save_config(config)
                dialog.destroy()
                self._refresh_sources()
                messagebox.showinfo("成功", f"源库 {new_src['source_id']} 已添加")
            except Exception as e:
                messagebox.showerror("错误", f"保存失败: {e}")

        btn_frame = ctk.CTkFrame(dialog, fg_color="transparent")
        btn_frame.pack(pady=20)
        ctk.CTkButton(btn_frame, text="保存", font=ctk.CTkFont(size=13), width=100, height=35,
                       fg_color=CYAN, hover_color=CYAN_HOVER, text_color="white",
                       command=_save).pack(side="left", padx=10)
        ctk.CTkButton(btn_frame, text="取消", font=ctk.CTkFont(size=13), width=100, height=35,
                       fg_color="#3a3a50", hover_color="#4a4a60", text_color=TEXT_PRIMARY,
                       command=dialog.destroy).pack(side="left", padx=10)

    # ──────────────────────────────────────────
    # Page 3: 合并操作
    # ──────────────────────────────────────────

    def _build_merge_page(self):
        page = ctk.CTkScrollableFrame(self.content_area, fg_color=DARK_BG, corner_radius=0)
        self.pages.append(page)

        ctk.CTkLabel(page, text="合并操作", font=ctk.CTkFont(size=22, weight="bold"),
                      text_color=TEXT_PRIMARY).pack(anchor="w", pady=(0, 15))

        # Schema 探测
        schema_section = ctk.CTkFrame(page, fg_color=CARD_BG, corner_radius=8)
        schema_section.pack(fill="x", pady=(0, 15))

        schema_header = ctk.CTkFrame(schema_section, fg_color="transparent")
        schema_header.pack(fill="x", padx=15, pady=(12, 8))

        ctk.CTkLabel(schema_header, text="🔍 Schema 探测", font=ctk.CTkFont(size=15, weight="bold"),
                      text_color=CYAN).pack(side="left")

        self.discover_btn = ctk.CTkButton(schema_header, text="开始探测", font=ctk.CTkFont(size=12),
                                            width=100, height=30, fg_color=CYAN, hover_color=CYAN_HOVER,
                                            text_color="white", command=self._start_discover)
        self.discover_btn.pack(side="right")

        self.discover_result_frame = ctk.CTkFrame(schema_section, fg_color="transparent")
        self.discover_result_frame.pack(fill="x", padx=15, pady=(0, 12))

        # 合并执行
        merge_section = ctk.CTkFrame(page, fg_color=CARD_BG, corner_radius=8)
        merge_section.pack(fill="x", pady=(0, 15))

        merge_header = ctk.CTkFrame(merge_section, fg_color="transparent")
        merge_header.pack(fill="x", padx=15, pady=(12, 8))

        ctk.CTkLabel(merge_header, text="🔄 合并执行", font=ctk.CTkFont(size=15, weight="bold"),
                      text_color=CYAN).pack(side="left")

        self.resume_merge_btn = ctk.CTkButton(merge_header, text="⏩  续传合并", font=ctk.CTkFont(size=13),
                                                width=120, height=35, fg_color="#2a6a4a", hover_color="#3a8a5a",
                                                text_color=GREEN, command=self._start_resume_merge)
        self.resume_merge_btn.pack(side="right", padx=(10, 0))

        self.merge_btn = ctk.CTkButton(merge_header, text="▶  开始合并", font=ctk.CTkFont(size=13, weight="bold"),
                                         width=120, height=35, fg_color=CYAN, hover_color=CYAN_HOVER,
                                         text_color="white", command=self._start_merge)
        self.merge_btn.pack(side="right", padx=(10, 0))

        self.stop_merge_btn = ctk.CTkButton(merge_header, text="⏹  停止合并", font=ctk.CTkFont(size=13),
                                              width=120, height=35, fg_color="#5a2020", hover_color="#7a3030",
                                              text_color=RED, command=self._stop_merge)
        self.stop_merge_btn.pack(side="right")
        self.stop_merge_btn.pack_forget()

        self.merge_output = ctk.CTkTextbox(merge_section, height=200, font=ctk.CTkFont(size=11),
                                             fg_color="#1a1a2e", text_color=TEXT_PRIMARY)
        self.merge_output.pack(fill="x", padx=15, pady=(0, 12))

        # 校验结果
        verify_section = ctk.CTkFrame(page, fg_color=CARD_BG, corner_radius=8)
        verify_section.pack(fill="x", pady=(0, 15))

        ctk.CTkLabel(verify_section, text="✅ 校验结果", font=ctk.CTkFont(size=15, weight="bold"),
                      text_color=CYAN).pack(anchor="w", padx=15, pady=(12, 8))

        self.verify_result_frame = ctk.CTkFrame(verify_section, fg_color="transparent")
        self.verify_result_frame.pack(fill="x", padx=15, pady=(0, 12))

        ctk.CTkLabel(self.verify_result_frame, text="合并完成后将在此显示校验结果",
                      font=ctk.CTkFont(size=12), text_color=TEXT_SECONDARY).pack(anchor="w")

        # 合并参数
        params_section = ctk.CTkFrame(page, fg_color=CARD_BG, corner_radius=8)
        params_section.pack(fill="x")

        ctk.CTkLabel(params_section, text="⚙ 合并参数", font=ctk.CTkFont(size=15, weight="bold"),
                      text_color=CYAN).pack(anchor="w", padx=15, pady=(12, 8))

        params_form = ctk.CTkFrame(params_section, fg_color="transparent")
        params_form.pack(fill="x", padx=15, pady=(0, 12))

        config = _safe_config(load_config())
        merge_cfg = config.get("merge", {})

        self.param_entries = {}
        param_fields = [("batch_size", "batch_size", merge_cfg.get("batch_size", 2000)),
                         ("fetch_size", "fetch_size", merge_cfg.get("fetch_size", 2000)),
                         ("connect_timeout", "连接超时(秒)", merge_cfg.get("connect_timeout", 10))]

        for i, (key, label, default) in enumerate(param_fields):
            ctk.CTkLabel(params_form, text=label + ":", font=ctk.CTkFont(size=12),
                          text_color=TEXT_SECONDARY).grid(row=0, column=i * 2, padx=(0, 5), pady=3)
            entry = ctk.CTkEntry(params_form, width=100, height=30, font=ctk.CTkFont(size=12))
            entry.insert(0, str(default))
            entry.grid(row=0, column=i * 2 + 1, padx=(0, 15), pady=3)
            self.param_entries[key] = entry

        ctk.CTkButton(params_form, text="保存参数", font=ctk.CTkFont(size=12), width=80, height=30,
                       fg_color=CYAN, hover_color=CYAN_HOVER, text_color="white",
                       command=self._save_merge_params).grid(row=0, column=len(param_fields) * 2, padx=10)

    def _start_discover(self):
        self.discover_btn.configure(text="探测中...", state="disabled")
        self.discover_result_frame.pack(fill="x", padx=15, pady=(0, 12))
        for w in self.discover_result_frame.winfo_children():
            w.destroy()

        self._discover_progress_label = ctk.CTkLabel(self.discover_result_frame, text="正在连接源库进行探测...",
                                                      font=ctk.CTkFont(size=12), text_color=ORANGE)
        self._discover_progress_label.pack(anchor="w")

        def _run():
            try:
                config = load_config()
                if not _check_config(config):
                    return

                sources = config.get("sources", [])
                timeout = config.get("merge", {}).get("connect_timeout", 10)

                per_source = {}
                per_source_tables = {}

                for i, src in enumerate(sources):
                    sid = src.get("source_id", "")
                    # 更新进度提示
                    self.after(0, lambda s=sid, idx=i+1, total=len(sources):
                        self._update_discover_progress(f"正在连接源库 {s}（{idx}/{total}）..."))
                    try:
                        # PGCLIENTENCODING 已在模块顶部全局设置
                        try:
                            conn = psycopg2.connect(
                                host=src["host"], port=int(src["port"]),
                                user=src["user"], password=src.get("password", ""),
                                dbname=src["dbname"], connect_timeout=timeout,
                            )
                        except UnicodeDecodeError:
                            raise ConnectionError(
                                f"连接源库 {sid} 失败：数据库不存在或连接参数错误"
                            )
                        # 探测阶段使用 autocommit 模式，每个查询独立事务
                        # 与 DBeaver 行为一致，避免长事务导致查询阻塞
                        conn.autocommit = True

                        self.after(0, lambda s=sid: self._update_discover_progress(
                            f"正在查询源库 {s} 的表结构..."))

                        with conn.cursor() as cur:
                            cur.execute(
                                "SELECT tablename FROM pg_tables WHERE schemaname = 'public'"
                            )
                            tables = {row[0] for row in cur.fetchall()}

                        # 逐表查询字段信息（使用 information_schema，与旧版一致）
                        table_cols = {}
                        for tbl in tables:
                            with conn.cursor() as cur:
                                cur.execute(
                                    "SELECT column_name, is_nullable "
                                    "FROM information_schema.columns "
                                    "WHERE table_schema = 'public' AND table_name = %s "
                                    "ORDER BY ordinal_position",
                                    (tbl,)
                                )
                                cols = [(row[0], row[1]) for row in cur.fetchall()]
                                table_cols[tbl] = tuple(cols)

                        per_source[sid] = table_cols
                        per_source_tables[sid] = tables
                        conn.close()
                    except Exception as e:
                        raise Exception(f"连接源库 {sid} 失败: {e}")

                # 找出至少在 2 个源库中出现的表名（与 merge.py 的 discover_common_tables 逻辑一致）
                if not per_source_tables:
                    tables_result = {}
                else:
                    table_count = {}
                    for tables in per_source_tables.values():
                        for tbl in tables:
                            table_count[tbl] = table_count.get(tbl, 0) + 1
                    common_names = {tbl for tbl, cnt in table_count.items() if cnt >= 2}
                    tables_result = {}
                    for tbl in sorted(common_names):
                        # 取所有源库该表的字段并集（不再要求字段完全一致）
                        seen = set()
                        union_cols = []
                        for sid in per_source:
                            for col in per_source[sid].get(tbl, []):
                                if col[0] not in seen:
                                    seen.add(col[0])
                                    union_cols.append(col)
                        tables_result[tbl] = {"columns": union_cols}

                def _update():
                    for w in self.discover_result_frame.winfo_children():
                        w.destroy()

                    # 更新探测结果缓存并刷新仪表盘
                    self._discovered_table_count = len(tables_result)
                    self.stat_table_count.configure(text=str(self._discovered_table_count))

                    if not tables_result:
                        ctk.CTkLabel(self.discover_result_frame, text="未发现可合并的表",
                                      font=ctk.CTkFont(size=12), text_color=ORANGE).pack(anchor="w")
                        return

                    header = ctk.CTkFrame(self.discover_result_frame, fg_color="transparent")
                    header.pack(fill="x", pady=(0, 5))
                    ctk.CTkLabel(header, text="表名", font=ctk.CTkFont(size=12, weight="bold"),
                                  text_color=TEXT_SECONDARY, width=200).pack(side="left")
                    ctk.CTkLabel(header, text="字段数", font=ctk.CTkFont(size=12, weight="bold"),
                                  text_color=TEXT_SECONDARY, width=80).pack(side="left")
                    ctk.CTkLabel(header, text="状态", font=ctk.CTkFont(size=12, weight="bold"),
                                  text_color=TEXT_SECONDARY, width=80).pack(side="left")

                    for tbl_name, tbl_info in sorted(tables_result.items()):
                        row = ctk.CTkFrame(self.discover_result_frame, fg_color="transparent", height=28)
                        row.pack(fill="x", pady=1)
                        ctk.CTkLabel(row, text=tbl_name, font=ctk.CTkFont(size=12),
                                      text_color=TEXT_PRIMARY, width=200).pack(side="left")
                        col_count = len(tbl_info.get("columns", []))
                        ctk.CTkLabel(row, text=str(col_count), font=ctk.CTkFont(size=12),
                                      text_color=TEXT_PRIMARY, width=80).pack(side="left")
                        ctk.CTkLabel(row, text="✅ 可合并", font=ctk.CTkFont(size=12),
                                      text_color=GREEN, width=80).pack(side="left")

                self.after(0, _update)

            except Exception as e:
                err_msg = str(e)
                def _show_error(msg=err_msg):
                    for w in self.discover_result_frame.winfo_children():
                        w.destroy()
                    ctk.CTkLabel(self.discover_result_frame, text=f"探测失败: {msg}",
                                  font=ctk.CTkFont(size=12), text_color=RED).pack(anchor="w")
                self.after(0, _show_error)

            finally:
                self.after(0, lambda: self.discover_btn.configure(text="开始探测", state="normal"))

        threading.Thread(target=_run, daemon=True).start()

    def _start_resume_merge(self):
        """续传合并：跳过已完成的 source_id+table 组合，只合并剩余部分"""
        if self.merge_running:
            return

        # 检查是否存在断点文件
        config = load_config()
        if config:
            ckpt_path = merge_mod._checkpoint_path(config)
            if not os.path.exists(ckpt_path):
                messagebox.showinfo("续传合并", "没有找到断点记录，无需续传。\n请使用「开始合并」执行完整合并。")
                return

        self.merge_running = True
        self.merge_output.delete("0.0", "end")
        self.merge_output.insert("end", "正在启动续传合并（跳过已完成部分）...\n")
        self.merge_btn.configure(state="disabled")
        self.resume_merge_btn.configure(state="disabled")
        self.stop_merge_btn.pack(side="right")
        merge_mod.clear_stop_flag()

        # 清空校验结果
        for w in self.verify_result_frame.winfo_children():
            w.destroy()
        ctk.CTkLabel(self.verify_result_frame, text="续传合并进行中，请等待...",
                      font=ctk.CTkFont(size=12), text_color=ORANGE).pack(anchor="w")

        self._run_merge_subprocess(resume=True)

    def _start_merge(self):
        if self.merge_running:
            return

        self.merge_running = True
        self.merge_output.delete("0.0", "end")
        self.merge_output.insert("end", "正在启动合并...\n")
        self.merge_btn.configure(state="disabled")
        self.resume_merge_btn.configure(state="disabled")
        self.stop_merge_btn.pack(side="right")
        merge_mod.clear_stop_flag()

        # 清空校验结果
        for w in self.verify_result_frame.winfo_children():
            w.destroy()
        ctk.CTkLabel(self.verify_result_frame, text="合并进行中，请等待...",
                      font=ctk.CTkFont(size=12), text_color=ORANGE).pack(anchor="w")

        self._run_merge_subprocess()

    def _run_merge_subprocess(self, resume=False):
        """通过独立 worker 子进程执行合并，关闭 GUI 时可强制终止。"""
        def _run():
            try:
                cmd = _build_merge_worker_command(prefix="manual", resume=resume)
                self.merge_process = subprocess.Popen(
                    cmd,
                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                    bufsize=0,
                    cwd=_PROJECT_ROOT,
                    env=_get_worker_env(),
                )

                fd = self.merge_process.stdout.fileno()
                buf = b""
                while True:
                    chunk = os.read(fd, 4096)
                    if not chunk:
                        break
                    buf += chunk
                    while b"\n" in buf:
                        line_bytes, buf = buf.split(b"\n", 1)
                        line = _decode_output_bytes(line_bytes).rstrip()
                        if line:
                            self.after(0, lambda l=line: self._append_merge_output(l))

                if buf:
                    line = _decode_output_bytes(buf).rstrip()
                    if line:
                        self.after(0, lambda l=line: self._append_merge_output(l))

                self.merge_process.wait()

                if self.merge_process.returncode == 0:
                    self.after(0, lambda: self._append_merge_output("\n✅ 合并进程正常结束"))
                else:
                    self.after(0, lambda: self._append_merge_output(f"\n❌ 合并进程退出，返回码: {self.merge_process.returncode}"))

            except Exception as e:
                self.after(0, lambda: self._append_merge_output(f"\n❌ 启动合并进程失败: {e}"))

            finally:
                self.merge_running = False
                self.merge_process = None
                self.after(0, self._on_merge_finished)

        threading.Thread(target=_run, daemon=True).start()

    def _run_merge_direct(self, resume=False):
        """兼容旧调用：EXE 模式也统一走 worker 子进程。"""
        self._run_merge_subprocess(resume=resume)

    def _append_merge_output(self, text):
        self.merge_output.insert("end", text + "\n")
        self.merge_output.see("end")

    def _stop_merge(self):
        if _FROZEN:
            # EXE 模式：设置停止标志，合并线程在下一张表处理前检查并退出
            merge_mod.request_stop()
            self._append_merge_output("\n⏹ 已请求停止，等待当前表处理完成后中止...")
            return
        if self.merge_process and self.merge_running:
            try:
                self.merge_process.terminate()
                self._append_merge_output("\n⏹ 已发送终止信号...")
            except Exception as e:
                self._append_merge_output(f"\n❌ 终止失败: {e}")

    def _on_merge_finished(self, show_notification=True):
        self.merge_btn.configure(state="normal")
        self.resume_merge_btn.configure(state="normal")
        self.stop_merge_btn.pack_forget()
        self._parse_verification_results()
        if show_notification:
            self._show_merge_result_notification()

    def _show_merge_result_notification(self):
        """手动合并完成后显示 toast 通知（自动消失，无需手动关闭）"""
        logs = get_log_files()
        if not logs:
            self._show_toast("合并完成", "合并已完成，但未找到日志文件", "warning")
            return

        fp = os.path.join(LOGS_DIR, logs[0][0])
        try:
            with open(fp, "r", encoding="utf-8") as f:
                content = f.read()
        except Exception:
            self._show_toast("合并完成", "合并已完成，但无法读取日志", "warning")
            return

        if "[校验] 所有行数校验通过" in content:
            self._show_toast("合并成功", "数据合并已完成，所有行数校验通过！", "success")
        elif "[校验] 行数校验完成" in content:
            self._show_toast("合并完成", "数据合并已完成。部分表因源库重复行去重，目标行数少于源行数。", "info")
        elif "[校验] 存在合并失败的表" in content:
            self._show_toast("合并完成", "数据合并已完成，但存在合并失败的表，请检查日志。", "warning")
        elif "合并脚本 (PostgreSQL) - 完成" in content:
            self._show_toast("合并成功", "数据合并已完成！", "success")
        elif "没有可合并的表" in content:
            self._show_toast("合并完成", "没有发现可合并的表，本次跳过。", "info")
        elif "ERROR" in content:
            self._show_toast("合并失败", "合并过程中出现错误，请查看日志了解详情。", "error")
        else:
            self._show_toast("合并完成", "合并流程已结束，请查看日志了解详情。", "info")

    def _show_scheduled_merge_result(self):
        """定时合并完成后用 toast 通知（自动消失，不会堆积）"""
        logs = get_log_files()
        if not logs:
            self._show_auto_toast("自动合并完成", "自动合并已完成，但未找到日志文件", "warning")
            return

        fp = os.path.join(LOGS_DIR, logs[0][0])
        try:
            with open(fp, "r", encoding="utf-8") as f:
                content = f.read()
        except Exception:
            self._show_auto_toast("自动合并完成", "自动合并已完成，但无法读取日志", "warning")
            return

        if "[校验] 所有行数校验通过" in content:
            self._show_auto_toast("自动合并成功", "数据自动合并已完成，所有行数校验通过！", "success")
        elif "[校验] 行数校验完成" in content:
            self._show_auto_toast("自动合并完成", "数据自动合并已完成（部分表因去重行数偏少）", "info")
        elif "[校验] 存在合并失败的表" in content:
            self._show_auto_toast("自动合并完成", "数据自动合并已完成，但存在合并失败的表", "warning")
        elif "合并脚本 (PostgreSQL) - 完成" in content:
            self._show_auto_toast("自动合并成功", "数据自动合并已完成！", "success")
        elif "没有可合并的表" in content:
            self._show_auto_toast("自动合并完成", "没有发现可合并的表，本次跳过", "info")
        elif "ERROR" in content:
            self._show_auto_toast("自动合并失败", "合并过程中出现错误，请查看日志", "error")
        else:
            self._show_auto_toast("自动合并完成", "自动合并流程已结束", "info")

    def _show_toast(self, title, message, level="info", duration=5000):
        """显示 toast 通知（自动消失，无需手动关闭），用于所有合并相关通知"""
        # 关闭旧的 toast
        if self._auto_toast is not None:
            try:
                self._auto_toast.destroy()
            except Exception:
                pass
            self._auto_toast = None

        # 根据级别选择颜色
        color_map = {
            "success": GREEN,
            "warning": ORANGE,
            "error": RED,
            "info": CYAN,
        }
        accent = color_map.get(level, CYAN)

        toast = ctk.CTkToplevel(self)
        toast.overrideredirect(True)
        toast.attributes("-topmost", True)
        toast.configure(fg_color="#2a2a3d")

        toast.update_idletasks()
        tw, th = 340, 90
        sw = toast.winfo_screenwidth()
        sh = toast.winfo_screenheight()
        x = sw - tw - 20
        y = sh - th - 60
        toast.geometry(f"{tw}x{th}+{x}+{y}")

        # 左侧彩色边条
        border = ctk.CTkFrame(toast, fg_color=accent, width=4, corner_radius=0)
        border.pack(side="left", fill="y", padx=(0, 0))

        inner = ctk.CTkFrame(toast, fg_color=CARD_BG, corner_radius=10)
        inner.pack(side="left", fill="both", expand=True, padx=(0, 2), pady=2)

        ctk.CTkLabel(inner, text=title, font=ctk.CTkFont(size=13, weight="bold"),
                      text_color=accent, anchor="w").pack(anchor="w", padx=12, pady=(10, 2))
        ctk.CTkLabel(inner, text=message, font=ctk.CTkFont(size=11),
                      text_color=TEXT_PRIMARY, anchor="w", wraplength=290).pack(anchor="w", padx=12, pady=(0, 10))

        # 点击可关闭
        toast.bind("<Button-1>", lambda e: toast.destroy())

        self._auto_toast = toast

        # 自动关闭，同时清除引用
        def _on_timeout():
            if self._auto_toast is toast:
                self._auto_toast = None
            try:
                toast.destroy()
            except Exception:
                pass

        toast.after(duration, _on_timeout)

    def _show_auto_toast(self, title, message, level="info", duration=5000):
        """自动合并的 toast 通知（复用通用方法）"""
        self._show_toast(title, message, level, duration)

    def _parse_verification_results(self):
        """从最近的日志文件解析校验结果"""
        for w in self.verify_result_frame.winfo_children():
            w.destroy()

        logs = get_log_files()
        if not logs:
            ctk.CTkLabel(self.verify_result_frame, text="无日志文件",
                          font=ctk.CTkFont(size=12), text_color=TEXT_SECONDARY).pack(anchor="w")
            return

        fp = os.path.join(LOGS_DIR, logs[0][0])
        try:
            with open(fp, "r", encoding="utf-8") as f:
                content = f.read()
        except Exception:
            ctk.CTkLabel(self.verify_result_frame, text="无法读取日志",
                          font=ctk.CTkFont(size=12), text_color=RED).pack(anchor="w")
            return

        # 解析校验行
        verify_lines = re.findall(
            r"\s+(\w+)/(\w+):\s*源=(\d+),\s*目标=(\d+)\s*\[(\w+)\]", content
        )

        if not verify_lines:
            ctk.CTkLabel(self.verify_result_frame, text="未找到校验结果（可能合并未完成或校验被跳过）",
                          font=ctk.CTkFont(size=12), text_color=ORANGE).pack(anchor="w")
            return

        # 表头
        header = ctk.CTkFrame(self.verify_result_frame, fg_color="transparent")
        header.pack(fill="x", pady=(0, 5))
        ctk.CTkLabel(header, text="源库", font=ctk.CTkFont(size=12, weight="bold"),
                      text_color=TEXT_SECONDARY, width=120).pack(side="left")
        ctk.CTkLabel(header, text="表名", font=ctk.CTkFont(size=12, weight="bold"),
                      text_color=TEXT_SECONDARY, width=150).pack(side="left")
        ctk.CTkLabel(header, text="源库行数", font=ctk.CTkFont(size=12, weight="bold"),
                      text_color=TEXT_SECONDARY, width=80).pack(side="left")
        ctk.CTkLabel(header, text="目标行数", font=ctk.CTkFont(size=12, weight="bold"),
                      text_color=TEXT_SECONDARY, width=80).pack(side="left")
        ctk.CTkLabel(header, text="状态", font=ctk.CTkFont(size=12, weight="bold"),
                      text_color=TEXT_SECONDARY, width=60).pack(side="left")

        for source_id, table, src_count, tgt_count, status in verify_lines:
            row = ctk.CTkFrame(self.verify_result_frame, fg_color="transparent", height=26)
            row.pack(fill="x", pady=1)
            ctk.CTkLabel(row, text=source_id, font=ctk.CTkFont(size=12),
                          text_color=TEXT_PRIMARY, width=120).pack(side="left")
            ctk.CTkLabel(row, text=table, font=ctk.CTkFont(size=12),
                          text_color=TEXT_PRIMARY, width=150).pack(side="left")
            ctk.CTkLabel(row, text=src_count, font=ctk.CTkFont(size=12),
                          text_color=TEXT_PRIMARY, width=80).pack(side="left")
            ctk.CTkLabel(row, text=tgt_count, font=ctk.CTkFont(size=12),
                          text_color=TEXT_PRIMARY, width=80).pack(side="left")
            if status == "PASS":
                color = GREEN
            elif status == "WARN":
                color = ORANGE
            else:
                color = RED
            ctk.CTkLabel(row, text=status, font=ctk.CTkFont(size=12, weight="bold"),
                          text_color=color, width=60).pack(side="left")

    def _update_discover_progress(self, text):
        """更新探测进度提示文本"""
        if hasattr(self, '_discover_progress_label') and self._discover_progress_label.winfo_exists():
            self._discover_progress_label.configure(text=text)

    def _save_merge_params(self):
        config = load_config()
        if not _check_config(config):
            return
        config.setdefault("merge", {})
        for key, entry in self.param_entries.items():
            val = entry.get().strip()
            if val:
                try:
                    config["merge"][key] = int(val)
                except ValueError:
                    messagebox.showerror("错误", f"{key} 必须是整数")
                    return
        try:
            save_config(config)
            messagebox.showinfo("成功", "参数已保存")
        except Exception as e:
            messagebox.showerror("错误", f"保存失败: {e}")

    # ──────────────────────────────────────────
    # Page 4: 定时任务
    # ──────────────────────────────────────────

    def _build_schedule_page(self):
        page = ctk.CTkScrollableFrame(self.content_area, fg_color=DARK_BG, corner_radius=0)
        self.pages.append(page)

        ctk.CTkLabel(page, text="定时任务", font=ctk.CTkFont(size=22, weight="bold"),
                      text_color=TEXT_PRIMARY).pack(anchor="w", pady=(0, 15))

        # 配置区域
        config_card = ctk.CTkFrame(page, fg_color=CARD_BG, corner_radius=8)
        config_card.pack(fill="x", pady=(0, 15))

        ctk.CTkLabel(config_card, text="⏰ 定时配置", font=ctk.CTkFont(size=15, weight="bold"),
                      text_color=CYAN).pack(anchor="w", padx=15, pady=(12, 10))

        toggle_frame = ctk.CTkFrame(config_card, fg_color="transparent")
        toggle_frame.pack(fill="x", padx=15, pady=(0, 10))

        ctk.CTkLabel(toggle_frame, text="启用定时合并:", font=ctk.CTkFont(size=13),
                      text_color=TEXT_PRIMARY).pack(side="left", padx=(0, 10))

        config = _safe_config(load_config())
        schedule_cfg = config.get("schedule", {})
        self.schedule_enabled_var = ctk.BooleanVar(value=schedule_cfg.get("enabled", False))
        self.schedule_switch = ctk.CTkSwitch(toggle_frame, text="", variable=self.schedule_enabled_var,
                                               button_color=CYAN, button_hover_color=CYAN_HOVER,
                                               progress_color=CYAN)
        self.schedule_switch.pack(side="left")

        start_time_frame = ctk.CTkFrame(config_card, fg_color="transparent")
        start_time_frame.pack(fill="x", padx=15, pady=(0, 10))

        ctk.CTkLabel(start_time_frame, text="开始时间 (HH:MM):", font=ctk.CTkFont(size=13),
                      text_color=TEXT_PRIMARY).pack(side="left", padx=(0, 10))

        self.start_time_entry = ctk.CTkEntry(start_time_frame, width=100, height=30, font=ctk.CTkFont(size=13))
        self.start_time_entry.insert(0, schedule_cfg.get("start_time", "00:00"))
        self.start_time_entry.pack(side="left", padx=(0, 15))

        interval_frame = ctk.CTkFrame(config_card, fg_color="transparent")
        interval_frame.pack(fill="x", padx=15, pady=(0, 10))

        ctk.CTkLabel(interval_frame, text="执行间隔 (分钟):", font=ctk.CTkFont(size=13),
                      text_color=TEXT_PRIMARY).pack(side="left", padx=(0, 10))

        self.interval_entry = ctk.CTkEntry(interval_frame, width=100, height=30, font=ctk.CTkFont(size=13))
        self.interval_entry.insert(0, str(schedule_cfg.get("interval_minutes", 60)))
        self.interval_entry.pack(side="left", padx=(0, 15))

        ctk.CTkButton(config_card, text="保存配置", font=ctk.CTkFont(size=13), width=120, height=35,
                       fg_color=CYAN, hover_color=CYAN_HOVER, text_color="white",
                       command=self._save_schedule).pack(anchor="w", padx=15, pady=(0, 15))

        # 通知配置区域
        notif_card = ctk.CTkFrame(page, fg_color=CARD_BG, corner_radius=8)
        notif_card.pack(fill="x", pady=(0, 15))

        ctk.CTkLabel(notif_card, text="🔔 通知配置", font=ctk.CTkFont(size=15, weight="bold"),
                      text_color=CYAN).pack(anchor="w", padx=15, pady=(12, 10))

        notification_cfg = config.get("notification", {})

        # 总开关
        notif_toggle_frame = ctk.CTkFrame(notif_card, fg_color="transparent")
        notif_toggle_frame.pack(fill="x", padx=15, pady=(0, 6))
        ctk.CTkLabel(notif_toggle_frame, text="启用通知:", font=ctk.CTkFont(size=13),
                      text_color=TEXT_PRIMARY).pack(side="left", padx=(0, 10))
        self.notif_enabled_var = ctk.BooleanVar(value=notification_cfg.get("enabled", False))
        ctk.CTkSwitch(notif_toggle_frame, text="", variable=self.notif_enabled_var,
                       button_color=CYAN, button_hover_color=CYAN_HOVER,
                       progress_color=CYAN).pack(side="left")

        # 成功/失败/跳过 子开关
        sub_toggle_frame = ctk.CTkFrame(notif_card, fg_color="transparent")
        sub_toggle_frame.pack(fill="x", padx=15, pady=(0, 6))

        ctk.CTkLabel(sub_toggle_frame, text="成功通知:", font=ctk.CTkFont(size=12),
                      text_color=TEXT_SECONDARY).pack(side="left", padx=(0, 4))
        self.notif_success_var = ctk.BooleanVar(value=notification_cfg.get("on_success", True))
        ctk.CTkSwitch(sub_toggle_frame, text="", variable=self.notif_success_var, width=40,
                       button_color=CYAN, button_hover_color=CYAN_HOVER,
                       progress_color=CYAN).pack(side="left", padx=(0, 15))

        ctk.CTkLabel(sub_toggle_frame, text="失败通知:", font=ctk.CTkFont(size=12),
                      text_color=TEXT_SECONDARY).pack(side="left", padx=(0, 4))
        self.notif_failure_var = ctk.BooleanVar(value=notification_cfg.get("on_failure", True))
        ctk.CTkSwitch(sub_toggle_frame, text="", variable=self.notif_failure_var, width=40,
                       button_color=CYAN, button_hover_color=CYAN_HOVER,
                       progress_color=CYAN).pack(side="left", padx=(0, 15))

        ctk.CTkLabel(sub_toggle_frame, text="跳过通知:", font=ctk.CTkFont(size=12),
                      text_color=TEXT_SECONDARY).pack(side="left", padx=(0, 4))
        self.notif_skip_var = ctk.BooleanVar(value=notification_cfg.get("on_skip", False))
        ctk.CTkSwitch(sub_toggle_frame, text="", variable=self.notif_skip_var, width=40,
                       button_color=CYAN, button_hover_color=CYAN_HOVER,
                       progress_color=CYAN).pack(side="left")

        # Server酱
        serverchan_cfg = notification_cfg.get("server_chan", {})
        sc_frame = ctk.CTkFrame(notif_card, fg_color="transparent")
        sc_frame.pack(fill="x", padx=15, pady=(0, 4))
        ctk.CTkLabel(sc_frame, text="Server酱:", font=ctk.CTkFont(size=13),
                      text_color=TEXT_PRIMARY).pack(side="left", padx=(0, 8))
        self.sc_enabled_var = ctk.BooleanVar(value=serverchan_cfg.get("enabled", False))
        ctk.CTkSwitch(sc_frame, text="", variable=self.sc_enabled_var, width=40,
                       button_color=CYAN, button_hover_color=CYAN_HOVER,
                       progress_color=CYAN).pack(side="left", padx=(0, 10))
        ctk.CTkLabel(sc_frame, text="SendKey:", font=ctk.CTkFont(size=12),
                      text_color=TEXT_SECONDARY).pack(side="left", padx=(0, 4))
        self.sc_sendkey_entry = ctk.CTkEntry(sc_frame, width=260, height=28, font=ctk.CTkFont(size=12),
                                               show="*")
        self.sc_sendkey_entry.insert(0, serverchan_cfg.get("sendkey", ""))
        self.sc_sendkey_entry.pack(side="left")

        # 企业微信
        wecom_cfg = notification_cfg.get("wecom", {})
        wecom_frame = ctk.CTkFrame(notif_card, fg_color="transparent")
        wecom_frame.pack(fill="x", padx=15, pady=(0, 4))
        ctk.CTkLabel(wecom_frame, text="企业微信:", font=ctk.CTkFont(size=13),
                      text_color=TEXT_PRIMARY).pack(side="left", padx=(0, 8))
        self.wecom_enabled_var = ctk.BooleanVar(value=wecom_cfg.get("enabled", False))
        ctk.CTkSwitch(wecom_frame, text="", variable=self.wecom_enabled_var, width=40,
                       button_color=CYAN, button_hover_color=CYAN_HOVER,
                       progress_color=CYAN).pack(side="left", padx=(0, 10))
        ctk.CTkLabel(wecom_frame, text="Key:", font=ctk.CTkFont(size=12),
                      text_color=TEXT_SECONDARY).pack(side="left", padx=(0, 4))
        self.wecom_key_entry = ctk.CTkEntry(wecom_frame, width=260, height=28, font=ctk.CTkFont(size=12),
                                              show="*")
        self.wecom_key_entry.insert(0, wecom_cfg.get("webhook_key", ""))
        self.wecom_key_entry.pack(side="left")

        # 钉钉
        dingtalk_cfg = notification_cfg.get("dingtalk", {})
        dt_frame = ctk.CTkFrame(notif_card, fg_color="transparent")
        dt_frame.pack(fill="x", padx=15, pady=(0, 4))
        ctk.CTkLabel(dt_frame, text="钉    钉:", font=ctk.CTkFont(size=13),
                      text_color=TEXT_PRIMARY).pack(side="left", padx=(0, 8))
        self.dt_enabled_var = ctk.BooleanVar(value=dingtalk_cfg.get("enabled", False))
        ctk.CTkSwitch(dt_frame, text="", variable=self.dt_enabled_var, width=40,
                       button_color=CYAN, button_hover_color=CYAN_HOVER,
                       progress_color=CYAN).pack(side="left", padx=(0, 10))
        ctk.CTkLabel(dt_frame, text="Token:", font=ctk.CTkFont(size=12),
                      text_color=TEXT_SECONDARY).pack(side="left", padx=(0, 4))
        self.dt_token_entry = ctk.CTkEntry(dt_frame, width=160, height=28, font=ctk.CTkFont(size=12),
                                             show="*")
        self.dt_token_entry.insert(0, dingtalk_cfg.get("webhook_token", ""))
        self.dt_token_entry.pack(side="left", padx=(0, 10))
        ctk.CTkLabel(dt_frame, text="Secret:", font=ctk.CTkFont(size=12),
                      text_color=TEXT_SECONDARY).pack(side="left", padx=(0, 4))
        self.dt_secret_entry = ctk.CTkEntry(dt_frame, width=100, height=28, font=ctk.CTkFont(size=12),
                                              show="*")
        self.dt_secret_entry.insert(0, dingtalk_cfg.get("secret", ""))
        self.dt_secret_entry.pack(side="left")

        # 保存按钮
        ctk.CTkButton(notif_card, text="保存通知配置", font=ctk.CTkFont(size=13), width=140, height=35,
                       fg_color=CYAN, hover_color=CYAN_HOVER, text_color="white",
                       command=self._save_notification).pack(anchor="w", padx=15, pady=(8, 15))

        # 当前状态
        status_card = ctk.CTkFrame(page, fg_color=CARD_BG, corner_radius=8)
        status_card.pack(fill="x", pady=(0, 15))

        ctk.CTkLabel(status_card, text="📋 当前状态", font=ctk.CTkFont(size=15, weight="bold"),
                      text_color=CYAN).pack(anchor="w", padx=15, pady=(12, 10))

        self.schedule_status_display = ctk.CTkLabel(
            status_card, text="定时任务未启用", font=ctk.CTkFont(size=13), text_color=TEXT_SECONDARY,
            justify="left", anchor="w",
        )
        self.schedule_status_display.pack(fill="x", padx=15, pady=(0, 15))

        # 说明卡片
        info_card = ctk.CTkFrame(page, fg_color=CARD_BG, corner_radius=8)
        info_card.pack(fill="x")

        ctk.CTkLabel(info_card, text="💡 说明", font=ctk.CTkFont(size=15, weight="bold"),
                      text_color=CYAN).pack(anchor="w", padx=15, pady=(12, 10))

        info_text = (
            "• 启用定时任务后，应用将在后台按照设定的时间间隔自动执行合并操作。\n"
            "• 合并操作将通过子进程运行 merge.py 脚本完成。\n"
            "• 配置保存后立即生效，无需重启应用。\n"
            "• 可在【合并操作】页面查看实时执行输出，在【执行日志】页面查看历史记录。"
        )
        ctk.CTkLabel(info_card, text=info_text, font=ctk.CTkFont(size=12),
                      text_color=TEXT_SECONDARY, justify="left", anchor="w").pack(fill="x", padx=15, pady=(0, 15))

        self._update_schedule_status_display()

    def _save_notification(self):
        config = load_config()
        if not _check_config(config):
            return

        notif = config.setdefault("notification", {})
        notif["enabled"] = self.notif_enabled_var.get()
        notif["on_success"] = self.notif_success_var.get()
        notif["on_failure"] = self.notif_failure_var.get()
        notif["on_skip"] = self.notif_skip_var.get()

        notif.setdefault("server_chan", {})["enabled"] = self.sc_enabled_var.get()
        notif["server_chan"]["sendkey"] = self.sc_sendkey_entry.get().strip()

        notif.setdefault("wecom", {})["enabled"] = self.wecom_enabled_var.get()
        notif["wecom"]["webhook_key"] = self.wecom_key_entry.get().strip()

        notif.setdefault("dingtalk", {})["enabled"] = self.dt_enabled_var.get()
        notif["dingtalk"]["webhook_token"] = self.dt_token_entry.get().strip()
        notif["dingtalk"]["secret"] = self.dt_secret_entry.get().strip()

        try:
            save_config(config)
        except Exception as e:
            messagebox.showerror("错误", f"保存失败: {e}")
            return

        messagebox.showinfo("成功", "通知配置已保存")

    def _save_schedule(self):
        config = load_config()
        if not _check_config(config):
            return

        enabled = self.schedule_enabled_var.get()
        try:
            interval = int(self.interval_entry.get().strip())
        except ValueError:
            messagebox.showerror("错误", "间隔必须是整数")
            return

        start_time = self.start_time_entry.get().strip()
        if not re.match(r'^\d{2}:\d{2}$', start_time):
            messagebox.showerror("错误", "开始时间格式必须是 HH:MM")
            return

        config.setdefault("schedule", {})
        config["schedule"]["enabled"] = enabled
        config["schedule"]["start_time"] = start_time
        config["schedule"]["interval_minutes"] = interval

        try:
            save_config(config)
        except Exception as e:
            messagebox.showerror("错误", f"保存失败: {e}")
            return

        if enabled:
            self._start_schedule_thread(start_time, interval)
            messagebox.showinfo("成功", "定时配置已保存，后台定时任务已启动")
        else:
            self._stop_schedule_thread()
            messagebox.showinfo("成功", "定时配置已保存，定时任务已停止")

        self._update_schedule_status_display()

    def _init_schedule_from_config(self):
        """启动时从配置文件恢复定时任务状态"""
        config = _safe_config(load_config())
        schedule_cfg = config.get("schedule", {})
        if schedule_cfg.get("enabled", False):
            start_time = schedule_cfg.get("start_time", "00:00")
            interval = schedule_cfg.get("interval_minutes", 60)
            self._start_schedule_thread(start_time, interval)
        self._update_schedule_status_display()

    def _start_schedule_thread(self, start_time, interval_minutes):
        """启动后台定时合并线程（准点对齐版）"""
        self._stop_schedule_thread()

        now = datetime.datetime.now()
        start_dt = datetime.datetime.strptime(start_time, "%H:%M")
        first_run = now.replace(hour=start_dt.hour, minute=start_dt.minute, second=0, microsecond=0)
        if first_run < now:
            first_run += datetime.timedelta(days=1)
        self._next_merge_time = first_run.timestamp()

        self.schedule_stop_event.clear()

        def _schedule_loop():
            while not self.schedule_stop_event.is_set():
                now = time.time()
                wait_seconds = self._next_merge_time - now if self._next_merge_time else 0

                if wait_seconds > 0:
                    while wait_seconds > 0 and not self.schedule_stop_event.is_set():
                        sleep_time = min(wait_seconds, 1.0)
                        self.schedule_stop_event.wait(sleep_time)
                        wait_seconds = (self._next_merge_time - time.time()) if self._next_merge_time else 0

                if self.schedule_stop_event.is_set():
                    break

                self.after(0, lambda: self._append_merge_output(f"\n⏰ [定时任务] 开始自动合并...\n"))
                self._run_scheduled_merge()

                config = _safe_config(load_config())
                schedule_cfg = config.get("schedule", {})
                interval = schedule_cfg.get("interval_minutes", interval_minutes)
                self._next_merge_time += interval * 60

        self.schedule_thread = threading.Thread(target=_schedule_loop, daemon=True)
        self.schedule_thread.start()

    def _stop_schedule_thread(self):
        """停止后台定时合并线程及子进程"""
        if self.schedule_process and self.schedule_process.poll() is None:
            try:
                self.schedule_process.terminate()
                try:
                    self.schedule_process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    self.schedule_process.kill()
                    self.schedule_process.wait(timeout=5)
            except Exception:
                pass
            self.schedule_process = None

        if self.schedule_thread and self.schedule_thread.is_alive():
            self.schedule_stop_event.set()
            self.schedule_thread.join(timeout=10)
        self.schedule_thread = None
        self._next_merge_time = None

    def _on_close(self):
        """窗口关闭时清理所有后台资源，确保进程安全退出。
        
        关机顺序（务必严格遵守，防止数据库连接残留）：
        1. 设置停止标志 → merge 线程在表边界检查并退出
        2. 等待 merge 线程结束（给足够时间提交事务并关闭 DB 连接）
        3. 停止定时任务
        4. 清理日志句柄
        5. 释放互斥锁
        6. 销毁窗口
        """
        # 1. 请求停止正在运行的合并（发送信号，不等结果）
        merge_mod.request_stop()

        # 2. 停止定时任务线程（含终止定时合并子进程）
        self._stop_schedule_thread()

        # 3. 关闭时自动禁用定时任务，下次启动不会自动执行
        try:
            config = load_config()
            if config and config.get("schedule", {}).get("enabled"):
                config["schedule"]["enabled"] = False
                save_config(config)
        except Exception:
            pass

        # 4. 终止手动合并子进程（开发模式）
        #    子进程被杀后，OS 会回收其所有 TCP 连接，PostgreSQL 可立即检测
        if self.merge_process and self.merge_process.poll() is None:
            try:
                self.merge_process.terminate()
                try:
                    self.merge_process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    self.merge_process.kill()
                    self.merge_process.wait(timeout=5)
            except Exception:
                pass
            self.merge_process = None

        # 5. 等待 EXE 模式下的合并工作线程安全结束
        #    线程已收到停止信号（步骤1），merge_data 在每行读取时检查 _merge_stop_event
        #    给足够时间让线程完成当前批次、提交事务、关闭数据库连接
        if self._merge_thread and self._merge_thread.is_alive():
            _close_timeout = 30
            self._merge_thread.join(timeout=_close_timeout)
            if self._merge_thread.is_alive():
                # 兼容旧的线程内合并路径：超时后硬退出整个进程，避免后台线程残留连接。
                os._exit(0)
            self._merge_thread = None

        # 6. 关闭所有日志 FileHandler，释放日志文件句柄
        for handler in logging.getLogger().handlers[:]:
            if isinstance(handler, logging.FileHandler):
                try:
                    handler.close()
                    logging.getLogger().removeHandler(handler)
                except Exception:
                    pass

        # 7. 释放单实例文件锁，允许再次启动
        try:
            _lf = getattr(self, "_lock_file", None)
            if _lf:
                import fcntl
                fcntl.flock(_lf.fileno(), fcntl.LOCK_UN)
                _lf.close()
        except Exception:
            pass

        # 8. 销毁窗口
        self.destroy()

        # onedir 模式下没有 bootloader 父进程，直接退出即可
        sys.exit(0)

    def _run_scheduled_merge(self):
        """定时任务触发合并"""
        if self.merge_running or (self.schedule_process and self.schedule_process.poll() is None):
            self.after(0, lambda: self._append_merge_output("\n⚠️ [定时任务] 合并正在进行中，跳过本次自动合并\n"))
            return
        self.merge_running = True
        self._run_scheduled_merge_subprocess()

    def _run_scheduled_merge_subprocess(self):
        """通过独立 worker 子进程执行定时合并。"""
        def _run():
            proc = None
            try:
                proc = subprocess.Popen(
                    _build_merge_worker_command(prefix="auto"),
                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                    bufsize=0,
                    cwd=_PROJECT_ROOT,
                    env=_get_worker_env(),
                )
                self.schedule_process = proc
                fd = proc.stdout.fileno()
                buf = b""
                while True:
                    chunk = os.read(fd, 4096)
                    if not chunk:
                        break
                    buf += chunk
                    while b"\n" in buf:
                        line_bytes, buf = buf.split(b"\n", 1)
                        line = _decode_output_bytes(line_bytes).rstrip()
                        if line:
                            self.after(0, lambda l=line: self._append_merge_output(l))
                if buf:
                    line = _decode_output_bytes(buf).rstrip()
                    if line:
                        self.after(0, lambda l=line: self._append_merge_output(l))

                proc.wait()
                rc = proc.returncode
                if rc == 0:
                    self.after(0, lambda: self._append_merge_output("\n✅ [定时任务] 自动合并完成\n"))
                    self.after(0, self._show_scheduled_merge_result)
                else:
                    self.after(0, lambda: self._append_merge_output(f"\n❌ [定时任务] 自动合并失败，返回码: {rc}\n"))
            except Exception as e:
                self.after(0, lambda: self._append_merge_output(f"\n❌ [定时任务] 自动合并异常: {e}\n"))
            finally:
                self.schedule_process = None
                self.merge_running = False
                self.after(0, lambda: self._on_merge_finished(show_notification=False))

        threading.Thread(target=_run, daemon=True).start()

    def _run_scheduled_merge_direct(self):
        """兼容旧调用：定时合并也统一走 worker 子进程。"""
        self._run_scheduled_merge_subprocess()

    def _update_schedule_status_display(self):
        config = _safe_config(load_config())
        schedule_cfg = config.get("schedule", {})

        if schedule_cfg.get("enabled", False) and self.schedule_thread and self.schedule_thread.is_alive():
            interval = schedule_cfg.get("interval_minutes", 60)

            next_time_str = "计算中..."
            if self._next_merge_time is not None:
                now = time.time()
                remaining_seconds = self._next_merge_time - now
                if remaining_seconds > 0:
                    next_dt = datetime.datetime.fromtimestamp(self._next_merge_time)
                    total_seconds = int(remaining_seconds)
                    hours, remainder = divmod(total_seconds, 3600)
                    minutes, seconds = divmod(remainder, 60)
                    if hours > 0:
                        remaining_str = f"{hours}h{minutes}m{seconds}s"
                    else:
                        remaining_str = f"{minutes}m{seconds}s"
                    next_time_str = f"{next_dt.strftime('%H:%M:%S')} (剩余 {remaining_str})"
                else:
                    next_time_str = "即将执行..."
            else:
                next_time_str = "首次执行中..."

            self.schedule_status_display.configure(
                text=f"✅ 定时任务已启用\n执行间隔: 每 {interval} 分钟\n下一次合并: {next_time_str}",
                text_color=GREEN,
            )
            self.schedule_status_label.configure(text="▶ 定时任务: 已启用", text_color=GREEN)
        else:
            self.schedule_status_display.configure(
                text="⏸ 定时任务未启用",
                text_color=TEXT_SECONDARY,
            )
            self.schedule_status_label.configure(text="⏸ 定时任务: 未启用", text_color=TEXT_SECONDARY)

    def _tick_schedule_countdown(self):
        """每1秒刷新一次倒计时显示"""
        if hasattr(self, 'schedule_status_display'):
            self._update_schedule_status_display()
        self.after(1000, self._tick_schedule_countdown)

    # ──────────────────────────────────────────
    # Page 5: 执行日志
    # ──────────────────────────────────────────

    def _build_logs_page(self):
        page = ctk.CTkFrame(self.content_area, fg_color=DARK_BG, corner_radius=0)
        self.pages.append(page)

        ctk.CTkLabel(page, text="执行日志", font=ctk.CTkFont(size=22, weight="bold"),
                      text_color=TEXT_PRIMARY).pack(anchor="w", pady=(0, 10))

        # 刷新按钮
        ctk.CTkButton(page, text="🔄 刷新", font=ctk.CTkFont(size=12), width=80, height=30,
                       fg_color="#3a3a50", hover_color="#4a4a60", text_color=TEXT_PRIMARY,
                       command=self._refresh_logs).pack(anchor="e", pady=(0, 10))

        # 上下分割
        split = ctk.CTkFrame(page, fg_color="transparent")
        split.pack(fill="both", expand=True)

        # 左侧日志列表
        left = ctk.CTkFrame(split, fg_color=CARD_BG, corner_radius=8, width=350)
        left.pack(side="left", fill="y", padx=(0, 10))
        left.pack_propagate(False)

        ctk.CTkLabel(left, text="日志文件", font=ctk.CTkFont(size=14, weight="bold"),
                      text_color=CYAN).pack(anchor="w", padx=10, pady=(10, 5))

        self.log_list_frame = ctk.CTkScrollableFrame(left, fg_color="transparent")
        self.log_list_frame.pack(fill="both", expand=True, padx=5, pady=(0, 5))

        # 右侧日志内容
        right = ctk.CTkFrame(split, fg_color=CARD_BG, corner_radius=8)
        right.pack(side="right", fill="both", expand=True)

        self.log_content_label = ctk.CTkLabel(right, text="选择日志文件查看内容",
                                                font=ctk.CTkFont(size=13), text_color=TEXT_SECONDARY)
        self.log_content_label.pack(anchor="w", padx=10, pady=(10, 5))

        self.log_content_text = ctk.CTkTextbox(right, font=ctk.CTkFont(size=11),
                                                 fg_color="#1a1a2e", text_color=TEXT_PRIMARY)
        self.log_content_text.pack(fill="both", expand=True, padx=10, pady=(0, 10))

    def _refresh_logs(self):
        for w in self.log_list_frame.winfo_children():
            w.destroy()

        logs = get_log_files()
        if not logs:
            ctk.CTkLabel(self.log_list_frame, text="暂无日志文件",
                          font=ctk.CTkFont(size=12), text_color=TEXT_SECONDARY).pack(anchor="w", padx=5, pady=5)
            return

        _PREFIX_LABEL = {"manual": "[手动]", "auto": "[自动]", "merge": "[合并]"}
        _PREFIX_COLOR = {"manual": "#60a5fa", "auto": "#f59e0b", "merge": TEXT_SECONDARY}
        for fn, mtime, size, prefix in logs:
            t = datetime.datetime.fromtimestamp(mtime)
            tag = _PREFIX_LABEL.get(prefix, f"[{prefix}]")
            tag_color = _PREFIX_COLOR.get(prefix, TEXT_SECONDARY)
            btn = ctk.CTkButton(
                self.log_list_frame,
                text=f"{tag} {t.strftime('%m-%d %H:%M')}  {format_size(size)}",
                font=ctk.CTkFont(size=11), anchor="w",
                fg_color="transparent", hover_color="#3a3a50",
                text_color=tag_color, height=30,
                command=lambda f=fn: self._load_log_content(f),
            )
            btn.pack(fill="x", pady=2, padx=2)

            ctk.CTkLabel(self.log_list_frame, text=fn, font=ctk.CTkFont(size=9),
                          text_color=TEXT_SECONDARY, anchor="w").pack(anchor="w", padx=10)

    def _load_log_content(self, filename):
        fp = os.path.join(LOGS_DIR, filename)
        try:
            with open(fp, "r", encoding="utf-8") as f:
                content = f.read()
        except Exception as e:
            content = f"无法读取日志: {e}"

        self.log_content_label.configure(text=filename)
        self.log_content_text.delete("0.0", "end")
        self.log_content_text.insert("end", content)
        self.log_content_text.see("end")


# ──────────────────────────────────────────────
# 入口
# ──────────────────────────────────────────────

if __name__ == "__main__":
    if _run_merge_worker_from_cli():
        sys.exit(0)

    import tkinter as _tk
    _root = _tk.Tk()
    _root.withdraw()

    # 单实例检查：使用文件锁防止重复打开
    _lock_file = None
    try:
        import fcntl
        _lock_dir = os.path.dirname(os.path.abspath(__file__)) if not getattr(sys, 'frozen', False) else os.path.dirname(sys.executable)
        _lock_path = os.path.join(_lock_dir, ".app.lock")
        _lock_file = open(_lock_path, "w")
        fcntl.flock(_lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except (IOError, OSError):
        from tkinter import messagebox as _mb
        _mb.showwarning("程序已运行", "PGworkMerge 已经在运行中，不能重复打开。")
        sys.exit(0)
    except Exception:
        pass  # 非 Linux 环境跳过互斥锁检查

    # 检测是否从压缩包内直接运行（仅 Windows 平台）
    if sys.platform == "win32":
        _exe_dir = os.path.dirname(sys.executable) if getattr(sys, 'frozen', False) else os.path.dirname(os.path.abspath(__file__))
        _exe_dir_lower = _exe_dir.lower()
        _temp_dir_lower = os.environ.get("TEMP", os.environ.get("TMP", "")).lower()
        _in_archive = False
        if _temp_dir_lower and _exe_dir_lower.startswith(_temp_dir_lower):
            _in_archive = True
        # 常见解压软件临时目录特征
        for _pattern in ("rar$", "7z", "zip-", "winrar", "bandizip", "haozip"):
            if _pattern in _exe_dir_lower:
                _in_archive = True
                break
        if _in_archive:
            from tkinter import messagebox as _mb
            _mb.showerror("运行错误",
                "检测到程序正在压缩包内运行！\n\n"
                "请先将整个文件夹解压到电脑上，再运行程序。\n"
                "直接在压缩包内运行会导致配置文件丢失、无法保存等问题。")
            sys.exit(1)

    if not os.path.exists(CONFIG_PATH):
        from tkinter import messagebox as _mb
        _mb.showerror("配置错误",
            f"找不到配置文件:\n{CONFIG_PATH}\n\n请确保 config.yaml 与程序在同一目录。")
        sys.exit(1)
    app = App()
    app._lock_file = _lock_file  # 将文件锁句柄挂到 App 实例，关闭时释放
    app._root_window = _root  # 保存隐藏根窗口引用，关闭时一并销毁

    app.mainloop()

    # mainloop 退出后销毁隐藏的根窗口，确保 Tcl 解释器完全退出
    try:
        _root.destroy()
    except Exception:
        pass
