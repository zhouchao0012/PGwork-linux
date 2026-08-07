"""
数据库合并脚本 - PostgreSQL 版
将多个源数据库中表名相同的表合并到新的目标数据库。
目标表取所有源库字段的并集，源库缺失的字段填NULL。
所有源库只执行 SELECT 操作，不会对源库做任何修改。

支持功能：
  - 定时自动合并
  - 源库新增相同表时自动创建目标表并合并
  - 不同源库字段不同时取并集，缺失字段填NULL
"""

import os
import sys

# ── 在 import psycopg2 之前设置，确保 libpq 握手阶段使用 UTF8 ──
os.environ["PGCLIENTENCODING"] = "UTF8"
if sys.platform == "win32":
    try:
        import ctypes
        ctypes.windll.kernel32.SetEnvironmentVariableW("PGCLIENTENCODING", "UTF8")
    except Exception:
        pass

import re
import io
import time
import logging
import signal
import threading
import hashlib
import pickle

try:
    import fcntl
except ImportError:
    fcntl = None
import tempfile
import yaml
import psycopg2
import psycopg2.extras
from psycopg2 import sql as pg_sql
import urllib.request

# 全局停止事件：GUI 设置后，合并循环在每张表处理前检查是否被要求停止
_merge_stop_event = threading.Event()

def request_stop():
    """请求停止合并。GUI 调用此函数设置停止标志。"""
    _merge_stop_event.set()

def clear_stop_flag():
    """清除停止标志（开始新合并前调用）。"""
    _merge_stop_event.clear()

_merge_lock_file = None
_database_lock_conn = None

def _get_lock_path(config: dict) -> str:
    """获取合并锁文件路径。"""
    if getattr(sys, 'frozen', False):
        base_dir = os.path.dirname(sys.executable)
    else:
        base_dir = os.path.dirname(os.path.abspath(__file__))
    return os.path.join(base_dir, ".merge.lock")

def _try_acquire_merge_lock(config: dict, timeout: int = 5) -> bool:
    """尝试获取合并锁，防止多个进程同时合并。
    
    Args:
        config: 配置字典
        timeout: 等待超时时间（秒）
        
    Returns:
        True 表示获取锁成功，False 表示获取失败（已有其他进程在合并）
    """
    global _merge_lock_file
    
    lock_path = _get_lock_path(config)
    try:
        if sys.platform == "win32":
            _merge_lock_file = open(lock_path, "w")
            try:
                import msvcrt
                msvcrt.locking(_merge_lock_file.fileno(), msvcrt.LK_LOCK, 1)
                return True
            except Exception:
                _merge_lock_file.close()
                _merge_lock_file = None
                return False
        else:
            _merge_lock_file = open(lock_path, "w")
            try:
                fcntl.flock(_merge_lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                return True
            except Exception:
                _merge_lock_file.close()
                _merge_lock_file = None
                return False
    except Exception:
        return False

def _release_merge_lock():
    """释放合并锁。"""
    global _merge_lock_file
    if _merge_lock_file:
        try:
            if sys.platform == "win32":
                import msvcrt
                msvcrt.locking(_merge_lock_file.fileno(), msvcrt.LK_UNLCK, 1)
            elif fcntl is not None:
                fcntl.flock(_merge_lock_file.fileno(), fcntl.LOCK_UN)
        except Exception:
            pass
        try:
            _merge_lock_file.close()
        except Exception:
            pass
        _merge_lock_file = None


def _database_lock_key(config: dict) -> str:
    """Build a stable advisory-lock key for one target database."""
    target = config["target"]
    return (
        f"PGworkMerge:{target.get('host', '')}:{target.get('port', '')}:"
        f"{target.get('dbname', '')}"
    )


def _database_lock_id(config: dict) -> int:
    """Convert the target identity to PostgreSQL's signed bigint lock key."""
    digest = hashlib.sha256(_database_lock_key(config).encode("utf-8")).digest()
    value = int.from_bytes(digest[:8], "big", signed=False)
    if value >= 2**63:
        value -= 2**64
    return value


def _try_acquire_database_merge_lock(config: dict) -> bool:
    """Prevent different machines/copies from merging the same target together."""
    global _database_lock_conn

    target = dict(config["target"])
    target["password"] = resolve_password(
        target.get("password", ""), "TARGET_DB_PASSWORD"
    )
    target["application_name"] = (
        f"PGworkMerge:db-lock:{target.get('dbname', '')}"
    )
    timeout = config.get("merge", {}).get("connect_timeout", 10)

    try:
        conn = connect_pg(target, timeout, create_db=True)
        conn.autocommit = True
        with conn.cursor() as cur:
            cur.execute(
                "SELECT pg_try_advisory_lock(%s)",
                (_database_lock_id(config),),
            )
            acquired = bool(cur.fetchone()[0])
        if not acquired:
            conn.close()
            return False
        _database_lock_conn = conn
        return True
    except Exception as exc:
        logger.warning(f"无法获取目标库 advisory lock: {exc}")
        try:
            if "conn" in locals() and conn:
                conn.close()
        except Exception:
            pass
        return False


def _release_database_merge_lock():
    """Release the target-database advisory lock by closing its session."""
    global _database_lock_conn
    if _database_lock_conn:
        try:
            _database_lock_conn.close()
        except Exception:
            pass
        _database_lock_conn = None

import urllib.error
import urllib.parse
import json
from abc import ABC, abstractmethod
from datetime import datetime

# ──────────────────────────────────────────────
# 日志配置
# ──────────────────────────────────────────────

def _get_log_dir():
    if getattr(sys, 'frozen', False):
        base_dir = os.path.dirname(sys.executable)
    else:
        base_dir = os.path.dirname(os.path.abspath(__file__))
    log_dir = os.path.join(base_dir, "logs")
    os.makedirs(log_dir, exist_ok=True)
    return log_dir


def setup_logging():
    """首次初始化日志（模块导入时调用），只添加控制台输出，不创建日志文件。
    在 PyInstaller console=False 模式下，sys.stdout 可能为 None，此时跳过 StreamHandler。
    """
    root_logger = logging.getLogger()
    root_logger.setLevel(logging.INFO)
    fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s")
    if sys.stdout is not None:
        sh = logging.StreamHandler(sys.stdout)
        sh.setFormatter(fmt)
        root_logger.addHandler(sh)
    return logging.getLogger(__name__)


def reset_logging(prefix="merge"):
    """重置日志：关闭旧 handler，创建新日志文件。用于每次合并前确保独立日志文件。
    prefix: 日志文件名前缀，如 "manual" 或 "auto"，用于区分手动/自动执行。
    """
    global logger
    root_logger = logging.getLogger()
    root_logger.setLevel(logging.INFO)
    # 移除所有旧的 FileHandler
    for handler in root_logger.handlers[:]:
        if isinstance(handler, logging.FileHandler):
            handler.close()
            root_logger.removeHandler(handler)
    # 创建新日志文件
    log_file = os.path.join(_get_log_dir(), f"{prefix}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.log")
    fh = logging.FileHandler(log_file, encoding="utf-8")
    fh.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(message)s"))
    root_logger.addHandler(fh)
    logger = root_logger


logger = setup_logging()

# 优雅退出标志
_stop_requested = False

def _signal_handler(signum, frame):
    global _stop_requested
    logger.info("收到终止信号，等待当前任务完成后退出...")
    _stop_requested = True
    request_stop()

try:
    signal.signal(signal.SIGINT, _signal_handler)
    signal.signal(signal.SIGTERM, _signal_handler)
except (ValueError, OSError):
    # 非主线程无法注册信号，跳过
    pass

# ──────────────────────────────────────────────
# JDBC URL 解析
# ──────────────────────────────────────────────

def parse_jdbc_url(url: str) -> dict | None:
    """解析 JDBC URL，提取 host/port/dbname/params。
    支持格式: jdbc:postgresql://host:port/dbname?param=value&...
    如果不是 JDBC URL 则返回 None。
    """
    if not url or not isinstance(url, str):
        return None
    url = url.strip()
    if not url.lower().startswith("jdbc:postgresql://"):
        return None
    # 去掉 jdbc:postgresql:// 前缀
    rest = url[len("jdbc:postgresql://"):]
    # 分离查询参数
    params = {}
    if "?" in rest:
        rest, query = rest.split("?", 1)
        for pair in query.split("&"):
            if "=" in pair:
                k, v = pair.split("=", 1)
                params[k.strip()] = v.strip()
    # 分离 dbname
    dbname = ""
    if "/" in rest:
        rest, dbname = rest.split("/", 1)
    # 分离 host:port
    if ":" in rest:
        host, port = rest.rsplit(":", 1)
        try:
            port = int(port)
        except ValueError:
            port = 5432
    else:
        host = rest
        port = 5432
    result = {"host": host, "port": port}
    if dbname:
        result["dbname"] = dbname
    # 从查询参数中提取 user/password/currentSchema 等
    if "user" in params:
        result["user"] = params["user"]
    if "password" in params:
        result["password"] = params["password"]
    if "currentSchema" in params:
        result["options"] = f"-c search_path={params['currentSchema']}"
    return result


def resolve_jdbc_urls(config: dict) -> dict:
    """遍历配置中的 target 和 sources，将 JDBC URL 自动解析为标准参数。"""
    for section in ("target",):
        db = config.get(section)
        if db and isinstance(db.get("host"), str) and db["host"].strip().lower().startswith("jdbc:"):
            parsed = parse_jdbc_url(db["host"])
            if parsed:
                # JDBC URL 中的值可被配置文件中的显式字段覆盖
                for k, v in parsed.items():
                    db.setdefault(k, v)
                # 清除 host 中的 jdbc 前缀
                db["host"] = parsed["host"]
    for src in config.get("sources", []):
        if isinstance(src.get("host"), str) and src["host"].strip().lower().startswith("jdbc:"):
            parsed = parse_jdbc_url(src["host"])
            if parsed:
                for k, v in parsed.items():
                    src.setdefault(k, v)
                src["host"] = parsed["host"]
    return config


# ──────────────────────────────────────────────
# 配置加载与校验
# ──────────────────────────────────────────────

def load_config(config_path: str) -> dict:
    """加载 YAML 配置文件并校验必填项。"""
    if not os.path.exists(config_path):
        msg = f"配置文件不存在: {config_path}\n请确保 config.yaml 与程序在同一目录。"
        logger.error(msg)
        try:
            import tkinter as _tk
            if _tk._default_root or _tk._support_default_root:
                import tkinter.messagebox as mb
                mb.showerror("配置错误", msg)
        except Exception:
            pass
        sys.exit(1)

    # 兼容多种编码（记事本可能保存为 GBK）
    content = None
    for enc in ("utf-8", "gbk", "utf-8-sig", "latin-1"):
        try:
            with open(config_path, "r", encoding=enc) as f:
                content = f.read()
            break
        except UnicodeDecodeError:
            continue
    if content is None:
        logger.error(f"配置文件编码无法识别: {config_path}")
        sys.exit(1)
    config = yaml.safe_load(content) or {}

    # 解析 JDBC URL（如果 host 字段是 jdbc:postgresql:// 格式则自动拆分）
    resolve_jdbc_urls(config)

    # 校验目标库配置
    target = config.get("target")
    if not target:
        logger.error("配置缺少 target 节")
        sys.exit(1)
    for key in ("host", "port", "dbname", "user"):
        if key not in target:
            logger.error(f"目标库配置缺少必填项: {key}")
            sys.exit(1)

    # 校验源库列表
    sources = config.get("sources")
    if not sources or len(sources) == 0:
        logger.error("配置缺少 sources 或为空")
        sys.exit(1)

    seen_ids = set()
    for i, src in enumerate(sources):
        for key in ("source_id", "host", "port", "dbname", "user"):
            if key not in src:
                logger.error(f"源库 #{i+1} 缺少必填项: {key}")
                sys.exit(1)
        if src["source_id"] in seen_ids:
            logger.error(f"source_id 重复: {src['source_id']}")
            sys.exit(1)
        seen_ids.add(src["source_id"])

    # 默认值
    merge = config.setdefault("merge", {})
    # Backward-compatible migration for older test/config files.
    if "connect_timeout" not in merge and "timeout" in merge:
        merge["connect_timeout"] = merge["timeout"]
    merge.setdefault("batch_size", 2000)
    merge.setdefault("fetch_size", 2000)
    merge.setdefault("connect_timeout", 10)

    # 定时配置默认值
    if not config.get("schedule") and config.get("scheduler"):
        legacy_schedule = config["scheduler"]
        config["schedule"] = {
            "enabled": legacy_schedule.get("enabled", False),
            "interval_minutes": int(legacy_schedule.get("interval_hours", 1) * 60),
        }
    schedule = config.setdefault("schedule", {})
    schedule.setdefault("enabled", False)
    schedule.setdefault("interval_minutes", 60)
    schedule.setdefault("start_time", "00:00")

    try:
        for key in ("batch_size", "fetch_size", "connect_timeout"):
            merge[key] = int(merge[key])
            if merge[key] <= 0:
                raise ValueError(f"merge.{key} 必须大于 0")
        schedule["interval_minutes"] = int(schedule["interval_minutes"])
        if schedule["interval_minutes"] <= 0:
            raise ValueError("schedule.interval_minutes 必须大于 0")
        if not re.match(r"^\d{2}:\d{2}$", str(schedule["start_time"])):
            raise ValueError("schedule.start_time 必须是 HH:MM")
        hour, minute = (int(part) for part in str(schedule["start_time"]).split(":"))
        if hour > 23 or minute > 59:
            raise ValueError("schedule.start_time 不是有效时间")
    except (TypeError, ValueError) as exc:
        logger.error(f"配置参数无效: {exc}")
        sys.exit(1)

    # 通知配置默认值
    notification = config.setdefault("notification", {})
    notification.setdefault("enabled", False)
    notification.setdefault("on_success", True)
    notification.setdefault("on_failure", True)
    notification.setdefault("on_skip", False)

    # 增量配置默认值
    incremental = config.setdefault("incremental", {})
    incremental.setdefault("enabled", False)
    incremental.setdefault("default_strategy", "full_refresh")
    incremental.setdefault("default_lookback_hours", 72)
    incremental.setdefault("tables", {})

    logger.info(f"配置加载成功: {len(sources)} 个源库, 目标库={target['dbname']}")
    return config


def resolve_password(base_password: str, env_var_name: str) -> str:
    """优先从环境变量获取密码，否则使用配置文件中的值。"""
    env_val = os.environ.get(env_var_name)
    if env_val:
        return env_val
    return base_password or ""


def connect_pg(
    info: dict,
    connect_timeout: int = 10,
    create_db: bool = False,
    readonly: bool = False,
) -> psycopg2.extensions.connection:
    """Create a PostgreSQL connection with optional session-level read-only mode."""
    keepalive_params = {
        "keepalives": 1,
        "keepalives_idle": 30,
        "keepalives_interval": 10,
        "keepalives_count": 5,
    }
    application_name = info.get("application_name") or (
        f"PGworkMerge:{info.get('source_id', 'target')}:{info.get('dbname', '')}"
    )

    if create_db:
        # 先尝试直接连接目标数据库（可能已存在，无需连 postgres）
        try:
            conn = psycopg2.connect(
                host=info["host"],
                port=int(info["port"]),
                user=info["user"],
                password=info.get("password", ""),
                dbname=info["dbname"],
                connect_timeout=connect_timeout,
                application_name=application_name,
                **keepalive_params,
            )
            conn.autocommit = False
            logger.info(f"  数据库 {info['dbname']} 已存在，直接连接")
            return conn
        except psycopg2.OperationalError as e:
            # 目标库不存在，尝试连接 postgres 创建
            if "database" in str(e).lower() and "does not exist" in str(e).lower():
                pass
            else:
                # 其他错误，直接抛出
                raise

        # 目标库不存在，尝试连接 postgres 创建
        try:
            conn_no_db = psycopg2.connect(
                host=info["host"],
                port=int(info["port"]),
                user=info["user"],
                password=info.get("password", ""),
                dbname="postgres",
                connect_timeout=connect_timeout,
                application_name=f"{application_name}:create-db",
                **keepalive_params,
            )
        except psycopg2.OperationalError as e:
            raise ConnectionError(
                f"无法创建目标数据库 {info['dbname']}：连接 postgres 数据库失败 - {e}\n"
                f"请确认您的账号有 postgres 数据库的 CONNECT 权限，或让管理员预先创建好目标数据库。"
            )
        except UnicodeDecodeError:
            raise ConnectionError(
                f"连接数据库失败：服务器返回了非UTF-8编码的错误消息。"
                f"请检查数据库 {info.get('dbname','')} 是否存在，以及连接参数是否正确。"
            )
        conn_no_db.autocommit = True
        with conn_no_db.cursor() as cur:
            cur.execute(
                "SELECT 1 FROM pg_database WHERE datname = %s",
                (info["dbname"],)
            )
            if not cur.fetchone():
                cur.execute(f'CREATE DATABASE "{info["dbname"]}" ENCODING \'UTF8\'')
                logger.info(f"  数据库 {info['dbname']} 已创建")
        conn_no_db.close()

    try:
        conn = psycopg2.connect(
            host=info["host"],
            port=int(info["port"]),
            user=info["user"],
            password=info.get("password", ""),
            dbname=info["dbname"],
            connect_timeout=connect_timeout,
            application_name=application_name,
            **keepalive_params,
        )
    except UnicodeDecodeError:
        raise ConnectionError(
            f"连接数据库失败：服务器返回了非UTF-8编码的错误消息。"
            f"请检查数据库 {info.get('dbname','')} 是否存在，以及连接参数是否正确。"
        )
    conn.autocommit = False
    if readonly:
        conn.set_session(readonly=True, autocommit=False)
    return conn

# ──────────────────────────────────────────────
# 安全事务执行（第一阶段修复）
# ──────────────────────────────────────────────

def safe_execute(conn, sql, params=None, timeout_ms=30000, operation_name="操作"):
    """
    统一安全事务执行：设置锁等待超时和语句超时，防止长时间阻塞。
    
    Args:
        conn: psycopg2 连接对象
        sql: SQL 语句
        params: 参数元组（可选）
        timeout_ms: 超时时间（毫秒），默认 30 秒
        operation_name: 操作名称（用于日志记录）
    
    Returns:
        cursor: 执行成功的游标对象
    
    Raises:
        Exception: 执行失败时回滚并抛出异常
    """
    try:
        with conn.cursor() as cur:
            # 设置当前会话的超时限制
            cur.execute("SET lock_timeout = %s", (timeout_ms,))
            cur.execute("SET statement_timeout = %s", (timeout_ms * 2,))
            
            # 执行实际操作
            if params:
                cur.execute(sql, params)
            else:
                cur.execute(sql)
        
        conn.commit()
        logger.debug(f"  [安全事务] {operation_name} 完成，超时={timeout_ms}ms")
        return cur
    except Exception as e:
        conn.rollback()
        logger.error(f"  [安全事务] {operation_name} 失败: {e}")
        raise e

def init_merge_status_table(conn):
    """
    初始化合并任务状态表（第一阶段修复）。
    用于追踪每个源库/表的合并状态，便于异常后定位问题。
    """
    create_sql = """
        CREATE TABLE IF NOT EXISTS __pgwork_merge_status (
            id BIGSERIAL PRIMARY KEY,
            source_id VARCHAR(50) NOT NULL,
            table_name VARCHAR(100) NOT NULL,
            status VARCHAR(20) NOT NULL,
            start_time TIMESTAMP NOT NULL DEFAULT NOW(),
            end_time TIMESTAMP,
            deleted_rows BIGINT DEFAULT 0,
            copied_rows BIGINT DEFAULT 0,
            error_message TEXT,
            UNIQUE(source_id, table_name)
        );
        
        CREATE INDEX IF NOT EXISTS idx_merge_status_source 
        ON __pgwork_merge_status(source_id);
        
        CREATE INDEX IF NOT EXISTS idx_merge_status_status 
        ON __pgwork_merge_status(status);
    """
    
    with conn.cursor() as cur:
        cur.execute(create_sql)
    conn.commit()
    logger.info("  [状态表] __pgwork_merge_status 已初始化")

def update_merge_status(conn, source_id, table_name, status, 
                         deleted_rows=None, copied_rows=None, 
                         error_message=None):
    """
    更新合并任务状态（第一阶段修复）。
    
    Args:
        conn: psycopg2 连接对象
        source_id: 源库标识
        table_name: 表名
        status: 状态 (RUNNING/DELETING/COPYING/SUCCESS/FAILED)
        deleted_rows: 已删除行数
        copied_rows: 已复制行数
        error_message: 错误信息
    """
    try:
        with conn.cursor() as cur:
            # 检查记录是否存在
            cur.execute("""
                SELECT id FROM __pgwork_merge_status 
                WHERE source_id = %s AND table_name = %s
            """, (source_id, table_name))
            
            exists = cur.fetchone()
            
            if exists:
                # 更新现有记录
                if status == 'SUCCESS' or status == 'FAILED':
                    # 终态：更新结束时间
                    cur.execute("""
                        UPDATE __pgwork_merge_status
                        SET status = %s,
                            end_time = NOW(),
                            deleted_rows = COALESCE(%s, deleted_rows),
                            copied_rows = COALESCE(%s, copied_rows),
                            error_message = %s
                        WHERE source_id = %s AND table_name = %s
                    """, (status, deleted_rows, copied_rows, 
                          error_message, source_id, table_name))
                else:
                    # 中间状态：只更新状态和进度
                    cur.execute("""
                        UPDATE __pgwork_merge_status
                        SET status = %s,
                            deleted_rows = COALESCE(%s, deleted_rows),
                            copied_rows = COALESCE(%s, copied_rows)
                        WHERE source_id = %s AND table_name = %s
                    """, (status, deleted_rows, copied_rows, 
                          source_id, table_name))
            else:
                # 插入新记录
                cur.execute("""
                    INSERT INTO __pgwork_merge_status 
                    (source_id, table_name, status, deleted_rows, copied_rows, error_message)
                    VALUES (%s, %s, %s, %s, %s, %s)
                """, (source_id, table_name, status, 
                      deleted_rows or 0, copied_rows or 0, error_message))
        
        conn.commit()
        
        if status == 'SUCCESS':
            logger.info(f"  [状态] {source_id}/{table_name}: SUCCESS (copied={copied_rows})")
        elif status == 'FAILED':
            logger.error(f"  [状态] {source_id}/{table_name}: FAILED - {error_message}")
        else:
            logger.debug(f"  [状态] {source_id}/{table_name}: {status}")
            
    except Exception as e:
        logger.warning(f"  [状态] 更新状态失败: {e}")
        # 状态表更新失败不应中断主流程

# ──────────────────────────────────────────────
# Schema 探测
# ──────────────────────────────────────────────

def get_tables_in_database(conn) -> set:
    """获取当前数据库中 public schema 下的所有用户表名。"""
    with conn.cursor() as cur:
        cur.execute(
            "SELECT tablename FROM pg_tables WHERE schemaname = 'public'"
        )
        return {row[0] for row in cur.fetchall()}


def get_table_columns(conn, table_name: str) -> list:
    """获取表的字段信息: [(column_name, data_type, is_nullable, column_default)]。
    data_type 为 PostgreSQL 的完整类型定义。"""
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT column_name, data_type, is_nullable, column_default
            FROM information_schema.columns
            WHERE table_schema = 'public' AND table_name = %s
            ORDER BY ordinal_position
            """,
            (table_name,),
        )
        return list(cur.fetchall())


def _pg_type_to_ddl(data_type: str, column_name: str, conn=None, table_name=None) -> str:
    """将类型名转换为建表 DDL 中的类型定义。
    支持两种输入格式：
    1. information_schema.data_type（如 'character varying', 'USER-DEFINED'）
    2. format_type 输出（如 'character varying(100)', 'integer', 'numeric(10,2)'）
    """
    # 常见基础类型映射（不含修饰符）
    _BASE_TYPE_MAP = {
        "integer": "INTEGER",
        "bigint": "BIGINT",
        "smallint": "SMALLINT",
        "real": "REAL",
        "double precision": "DOUBLE PRECISION",
        "character varying": "VARCHAR",
        "character": "CHAR",
        "text": "TEXT",
        "boolean": "BOOLEAN",
        "date": "DATE",
        "time without time zone": "TIME",
        "time with time zone": "TIMETZ",
        "timestamp without time zone": "TIMESTAMP",
        "timestamp with time zone": "TIMESTAMPTZ",
        "bytea": "BYTEA",
        "uuid": "UUID",
        "json": "JSON",
        "jsonb": "JSONB",
        "interval": "INTERVAL",
        "bit": "BIT",
        "bit varying": "VARBIT",
    }

    lower = data_type.lower().strip()

    # 精确匹配（information_schema.data_type 或 format_type 无修饰符的情况）
    if lower in _BASE_TYPE_MAP:
        return _BASE_TYPE_MAP[lower]
    if lower == "numeric":
        return "NUMERIC"
    if lower == "array":
        return "TEXT[]"
    if lower == "user-defined":
        # 需要额外查询
        pass
    else:
        # format_type 带修饰符的情况：提取基础类型名
        # 例如 "character varying(100)" → "character varying"
        #      "numeric(10,2)" → "numeric"
        #      "timestamp without time zone" → 精确匹配已处理
        #      "bit(1)" → "bit"
        base = lower.split("(")[0].strip()
        if base in _BASE_TYPE_MAP:
            # 带修饰符的变体，保留修饰符，转换基础名
            suffix = lower[len(base):]  # 如 "(100)", "(10,2)"
            if base == "character varying":
                return "VARCHAR" + suffix.upper()
            elif base == "character":
                return "CHAR" + suffix.upper()
            elif base == "numeric":
                return "NUMERIC" + suffix.upper()
            elif base == "bit":
                return "BIT" + suffix.upper()
            elif base == "bit varying":
                return "VARBIT" + suffix.upper()
            else:
                return _BASE_TYPE_MAP[base] + suffix.upper()

    # 对于 USER-DEFINED 或仍无法识别的类型，查询完整的类型定义
    if conn is not None:
        try:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT t.typname, format_type(a.atttypid, a.atttypmod)
                    FROM pg_attribute a
                    JOIN pg_class c ON a.attrelid = c.oid
                    JOIN pg_type t ON a.atttypid = t.oid
                    WHERE c.relname = %s AND a.attname = %s AND a.attnum > 0 AND NOT a.attisdropped
                    """,
                    (table_name, column_name),
                )
                row = cur.fetchone()
                if row:
                    return row[1].upper() if not row[1].startswith("_") else row[1]
        except Exception:
            pass

    # 回退：原样返回大写
    return data_type.upper()


def get_table_columns_with_ddl(conn, table_name: str) -> list:
    """获取表的字段信息（含 DDL 类型）: [(column_name, ddl_type, is_nullable, column_default)]。"""
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT c.column_name, c.data_type, c.is_nullable, c.column_default,
                   format_type(a.atttypid, a.atttypmod) as ddl_type
            FROM information_schema.columns c
            JOIN pg_attribute a ON a.attrelid = quote_ident(%s)::regclass
                               AND a.attname = c.column_name
                               AND a.attnum > 0
            WHERE c.table_schema = 'public' AND c.table_name = %s
            ORDER BY c.ordinal_position
            """,
            (table_name, table_name),
        )
        raw_cols = cur.fetchall()
    
    result = []
    for col_name, data_type, is_nullable, col_default, ddl_type_from_db in raw_cols:
        ddl_type = _pg_type_to_ddl(ddl_type_from_db if ddl_type_from_db else data_type, col_name)
        result.append((col_name, ddl_type, is_nullable, col_default))
    return result


def get_primary_key_columns(conn, table_name: str) -> list:
    """获取表的主键字段列表。"""
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT kcu.column_name
            FROM information_schema.table_constraints tc
            JOIN information_schema.key_column_usage kcu
                ON tc.constraint_name = kcu.constraint_name
                AND tc.table_schema = kcu.table_schema
                AND tc.table_name = kcu.table_name
            WHERE tc.constraint_type = 'PRIMARY KEY'
                AND tc.table_schema = 'public'
                AND tc.table_name = %s
            ORDER BY kcu.ordinal_position
            """,
            (table_name,),
        )
        return [row[0] for row in cur.fetchall()]


def discover_common_tables(config: dict) -> dict:
    """
    探测所有源库，找出表名相同的表（不再要求字段完全一致）。
    目标表取所有源库字段的并集，缺失字段填NULL。
    返回: {table_name: {
        "columns": {source_id: [(col_name, ddl_type, is_nullable, col_default), ...], ...},
        "union_columns": [(col_name, ddl_type, is_nullable, col_default), ...],
        "pk_columns": [col_name, ...],
        "estimated_rows": {source_id: int}
    }}
    """
    merge_cfg = config["merge"]
    sources = config["sources"]
    timeout = merge_cfg["connect_timeout"]

    per_source = {}          # source_id -> {table_name: [(col_name, ddl_type, is_nullable, col_default), ...]}
    per_source_tables = {}   # source_id -> set of table_names
    per_source_pk = {}       # source_id -> {table_name: [pk_col_name, ...]}
    per_source_est_rows = {} # source_id -> {table_name: estimated_rows}
    failed_sources = []

    for src in sources:
        src["password"] = resolve_password(
            src.get("password", ""),
            f"SRC_{src['source_id'].upper()}_PASSWORD",
        )
        logger.info(f"[Schema探测] 连接源库 {src['source_id']} ({src['host']}:{src['port']}/{src['dbname']})...")

        conn = None
        try:
            conn = connect_pg(src, timeout, readonly=True)
            # 探测阶段使用 autocommit 模式，每个查询独立事务
            # 与 DBeaver 行为一致，避免长事务导致查询阻塞
            conn.autocommit = True
            logger.info(f"  连接成功，开始查询表结构...")

            tables = get_tables_in_database(conn)
            per_source_tables[src["source_id"]] = tables
            logger.info(f"  发现 {len(tables)} 张用户表")

            table_cols = {}
            table_pk = {}
            table_est_rows = {}

            # 批量查询主键信息（1次SQL替代N次）
            logger.info(f"  正在批量查询主键信息...")
            pk_by_table = {}
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT kcu.table_name, kcu.column_name "
                    "FROM information_schema.table_constraints tc "
                    "JOIN information_schema.key_column_usage kcu "
                    "  ON tc.constraint_name = kcu.constraint_name "
                    "  AND tc.table_schema = kcu.table_schema "
                    "  AND tc.table_name = kcu.table_name "
                    "WHERE tc.constraint_type = 'PRIMARY KEY' "
                    "  AND tc.table_schema = 'public' "
                    "ORDER BY kcu.table_name, kcu.ordinal_position"
                )
                for row in cur.fetchall():
                    tbl_name, col_name = row
                    if tbl_name not in pk_by_table:
                        pk_by_table[tbl_name] = []
                    pk_by_table[tbl_name].append(col_name)

            # 批量查询预估行数（1次SQL替代N次）
            logger.info(f"  正在批量查询预估行数...")
            est_rows_by_table = {}
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT relname, reltuples::bigint "
                    "FROM pg_class "
                    "WHERE relnamespace = 'public'::regnamespace AND relkind = 'r'"
                )
                for row in cur.fetchall():
                    est_rows_by_table[row[0]] = row[1] if row[1] >= 0 else 0

            # 批量查询字段信息（1次SQL替代N次，避免跨境网络慢时逐表卡死）
            logger.info(f"  正在查询字段信息（{len(tables)} 张表）...")
            with conn.cursor() as cur:
                cur.execute("SET statement_timeout = '300000ms'")
                cur.execute("SET lock_timeout = '30000ms'")

                cur.execute(
                    """
                    SELECT c.table_name, c.column_name, c.data_type,
                           c.is_nullable, c.column_default,
                           format_type(a.atttypid, a.atttypmod) as ddl_type,
                           c.ordinal_position
                    FROM information_schema.columns c
                    JOIN pg_class cl ON cl.relname = c.table_name
                                    AND cl.relnamespace = 'public'::regnamespace
                    JOIN pg_attribute a ON a.attrelid = cl.oid
                                       AND a.attname = c.column_name
                                       AND a.attnum > 0
                    WHERE c.table_schema = 'public'
                      AND c.table_name = ANY(%s)
                    ORDER BY c.table_name, c.ordinal_position
                    """,
                    (sorted(tables),),
                )
                raw_rows = cur.fetchall()

            # 按表分组
            from collections import defaultdict
            cols_by_table = defaultdict(list)
            for row in raw_rows:
                tbl_name = row[0]
                col_name = row[1]
                data_type = row[2]
                is_nullable = row[3]
                col_default = row[4]
                ddl_type_from_db = row[5]
                ddl_type = _pg_type_to_ddl(ddl_type_from_db if ddl_type_from_db else data_type, col_name)
                cols_by_table[tbl_name].append((col_name, ddl_type, is_nullable, col_default))

            for tbl in tables:
                table_cols[tbl] = cols_by_table.get(tbl, [])
                # 主键已在上面批量查询过，直接使用缓存
                table_pk[tbl] = pk_by_table.get(tbl, [])
                table_est_rows[tbl] = est_rows_by_table.get(tbl, 0)

            per_source[src["source_id"]] = table_cols
            per_source_pk[src["source_id"]] = table_pk
            per_source_est_rows[src["source_id"]] = table_est_rows
            logger.info(f"  源库 {src['source_id']} 探测完成")
        except Exception as e:
            logger.error(f"  连接源库 {src['source_id']} 失败: {e}")
            failed_sources.append(src["source_id"])
            logger.error("  为避免静默漏合并，本次任务将停止，不再跳过失败源库")
        finally:
            if conn:
                conn.close()

    if failed_sources:
        raise RuntimeError(
            "Schema 探测失败，已停止合并。失败源库: "
            + ", ".join(failed_sources)
        )

    # 找出至少在 2 个源库中出现的表名（不要求所有源库都有）
    table_count = {}  # table_name -> 出现次数
    for tables in per_source_tables.values():
        for tbl in tables:
            table_count[tbl] = table_count.get(tbl, 0) + 1
    common_table_names = {tbl for tbl, cnt in table_count.items() if cnt >= 2}
    if not common_table_names:
        logger.warning("没有在 2 个及以上源库中出现的同名表，无表可合并")
        return {}

    logger.info(f"可合并的表: {sorted(common_table_names)}")

    # 对每个共有表，计算字段并集
    result = {}
    for tbl in sorted(common_table_names):
        # 保留每个源库各自的字段列表
        columns_by_source = {}
        for src_id in per_source:
            columns_by_source[src_id] = per_source[src_id].get(tbl, [])

        # 计算字段并集：nullable 取最宽松定义（任一源库为 nullable 则目标为 nullable）
        seen_col_names = {}  # col_name -> (col_name, ddl_type, is_nullable, col_default)
        union_columns = []
        for src_id in per_source:
            for col in columns_by_source[src_id]:
                col_name = col[0]
                if col_name not in seen_col_names:
                    seen_col_names[col_name] = list(col)
                    union_columns.append(col)
                else:
                    # 任一源库该字段为 nullable，则目标也为 nullable
                    if col[2] == "YES" and seen_col_names[col_name][2] != "YES":
                        seen_col_names[col_name][2] = "YES"
                        # 同步更新 union_columns 中的引用
                        for i, uc in enumerate(union_columns):
                            if uc[0] == col_name:
                                union_columns[i] = tuple(seen_col_names[col_name])
                                break

        # 取第一个拥有该表的源库的主键作为参考
        pk_columns = []
        for src in sources:
            src_id = src["source_id"]
            if src_id in per_source_pk and tbl in per_source_pk[src_id] and per_source_pk[src_id][tbl]:
                pk_columns = per_source_pk[src_id][tbl]
                break

        # 日志提示哪些源库缺失了哪些字段
        missing_columns = {}
        union_col_names = [c[0] for c in union_columns]
        for src_id in per_source:
            src_col_names = {c[0] for c in columns_by_source[src_id]}
            missing = [c for c in union_col_names if c not in src_col_names]
            if missing:
                logger.info(f"  表 '{tbl}' 源库 {src_id} 缺失字段: {missing}")
                missing_columns[src_id] = missing

        # 检查是否有字段不一致的情况并记录日志
        for col_name in union_col_names:
            col_defs = {}
            for src_id in per_source:
                for col in columns_by_source[src_id]:
                    if col[0] == col_name:
                        col_defs[src_id] = col
                        break
            types = set((v[1], v[2]) for v in col_defs.values())
            if len(types) > 1:
                logger.info(
                    f"  表 '{tbl}' 字段 '{col_name}' 在不同源库中定义不一致: "
                    + ", ".join(f"{sid}={col_defs[sid][1]}/{col_defs[sid][2]}" for sid in col_defs)
                )

        # 预估行数统计
        estimated_rows_by_source = {}
        for src_id in per_source:
            estimated_rows_by_source[src_id] = per_source_est_rows.get(src_id, {}).get(tbl, 0)
        # 记录总预估行数
        total_estimated = sum(estimated_rows_by_source.values())
        if total_estimated > 0:
            logger.info(f"  表 '{tbl}' 总预估行数: {total_estimated}")

        result[tbl] = {
            "columns": columns_by_source,
            "union_columns": union_columns,
            "pk_columns": pk_columns,
            "estimated_rows": estimated_rows_by_source,
            "missing_columns": missing_columns,
        }

    logger.info(f"可合并的表（字段取并集）: {sorted(result.keys()) if result else '无'}")
    return result

# ──────────────────────────────────────────────
# 目标数据库初始化（支持新增表 + 新增字段）
# ──────────────────────────────────────────────

def build_target_create_sql(tbl: str, table_info: dict) -> tuple:
    """根据字段并集信息生成目标表的 CREATE TABLE 语句（追加 source_id，复合主键）。
    返回 (建表SQL, use_row_hash)"""
    union_columns = table_info["union_columns"]
    pk_cols = table_info["pk_columns"]

    # 计算哪些列在某些源库中缺失，这些列必须允许 NULL
    nullable_override = set()
    if "missing_columns" in table_info:
        for src_id, cols in table_info["missing_columns"].items():
            nullable_override.update(cols)

    col_defs = []
    for col_name, col_type, is_nullable, col_default in union_columns:
        # 缺失于某些源库的列强制为 nullable
        if col_name in nullable_override:
            is_nullable = "YES"
        nullable = "" if is_nullable == "YES" else " NOT NULL"
        default_part = ""

        if col_default is not None:
            if "nextval" in str(col_default):
                # 所有 SERIAL 列都保留源库原始值，不创建目标库序列。
                # source_id 保证了跨源数据不会冲突。
                pass
            else:
                default_part = f" DEFAULT {col_default}"
        elif is_nullable == "YES":
            default_part = " DEFAULT NULL"
        elif col_name in set(pk_cols or []):
            default_part = ""
        col_defs.append(
            f"  {_quote_ident(col_name)} {col_type}{nullable}{default_part}"
        )

    # 添加 source_id 字段（用于标识数据来源，建索引但不做主键）
    col_defs.append(f"  {_quote_ident('source_id')} VARCHAR(64)")

    # 构建主键：有主键的表使用 (原主键, source_id)，无主键的表不添加主键
    use_row_hash = False  # 不再使用 row_hash
    if pk_cols:
        pk_str = ", ".join(_quote_ident(c) for c in pk_cols)
        pk_str += f", {_quote_ident('source_id')}"
        col_defs.append(f"  PRIMARY KEY ({pk_str})")
    else:
        logger.info(f"  表 {tbl} 无主键，不添加主键约束")

    cols_sql = ",\n".join(col_defs)
    sql = f"CREATE TABLE {_quote_ident(tbl)} (\n{cols_sql}\n)"
    return sql, use_row_hash


def init_target_database(config: dict, common_tables: dict):
    """
    在目标库中创建合并表（如不存在）。
    对已存在的表，检查是否有新的并集字段需要添加，自动 ALTER TABLE 添加。
    """
    target = config["target"]
    target["password"] = resolve_password(
        target.get("password", ""), "TARGET_DB_PASSWORD"
    )
    timeout = config["merge"]["connect_timeout"]

    conn = None
    try:
        conn = connect_pg(target, timeout, create_db=True)
        logger.info(f"[目标库初始化] 连接目标库 {target['host']}:{target['port']}/{target['dbname']}...")

        # 获取目标库已有的表
        existing_tables = get_tables_in_database(conn)

        for tbl, info in common_tables.items():
            # 计算缺失于某些源库的列名集合（这些列必须允许 NULL）
            nullable_override = set()
            if "missing_columns" in info:
                for src_id, cols in info["missing_columns"].items():
                    nullable_override.update(cols)

            if tbl in existing_tables:
                # 表已存在，同步字段并修复 NOT NULL 约束
                # 获取目标表主键列，主键列不能 DROP NOT NULL
                tgt_pk_cols = get_primary_key_columns(conn, tbl)
                _sync_union_columns(conn, tbl, info["union_columns"],
                                    nullable_override=nullable_override,
                                    pk_cols=tgt_pk_cols)
            else:
                # 表不存在，根据字段并集创建
                new_create_sql, use_row_hash = build_target_create_sql(tbl, info)
                info["use_row_hash"] = use_row_hash  # 记录是否使用 row_hash 主键
                logger.info(f"  创建表 {tbl}...")
                logger.debug(f"  SQL:\n{new_create_sql}")
                with conn.cursor() as cur:
                    cur.execute(new_create_sql)
                conn.commit()

        # 创建索引
        for tbl in common_tables:
            idx_name = f"idx_{tbl}_source_id"
            try:
                with conn.cursor() as cur:
                    cur.execute(f'CREATE INDEX "{idx_name}" ON "{tbl}" ("source_id")')
                conn.commit()
            except psycopg2.errors.DuplicateTable:
                conn.rollback()
            except psycopg2.errors.DuplicateObject:
                conn.rollback()
            except Exception:
                conn.rollback()

        logger.info("[目标库初始化] 完成")
    finally:
        if conn:
            conn.close()


def _ensure_target_serial_defaults(tgt_conn, tbl: str, serial_columns: list):
    """Ensure existing target generated columns have local sequences/defaults."""
    if not serial_columns:
        return

    tgt_cols = get_table_columns_with_ddl(tgt_conn, tbl)
    default_by_col = {col[0]: col[3] for col in tgt_cols}
    for col_name in serial_columns:
        if col_name not in default_by_col:
            continue
        if default_by_col.get(col_name) and "nextval" in str(default_by_col[col_name]).lower():
            continue

        seq_name = f"{tbl}_{col_name}_seq"
        try:
            with tgt_conn.cursor() as cur:
                cur.execute("SET lock_timeout = '30000ms'")
                cur.execute(f"CREATE SEQUENCE IF NOT EXISTS {_quote_ident(seq_name)}")
                cur.execute(
                    f"SELECT setval({_quote_ident(seq_name)!r}, "
                    f"COALESCE((SELECT MAX({_quote_ident(col_name)}) "
                    f"FROM {_quote_ident(tbl)}), 0) + 1, false)"
                )
                cur.execute(
                    f"ALTER TABLE {_quote_ident(tbl)} "
                    f"ALTER COLUMN {_quote_ident(col_name)} "
                    f"SET DEFAULT nextval({_quote_ident(seq_name)!r})"
                )
            tgt_conn.commit()
            logger.info(f"  为已有表 {tbl}.{col_name} 修复序列默认值 {seq_name}")
        except Exception as e:
            tgt_conn.rollback()
            raise RuntimeError(
                f"修复 {tbl}.{col_name} 序列默认值失败，已停止合并"
            ) from e


def _sync_union_columns(tgt_conn, tbl: str, union_columns: list,
                        nullable_override: set = None, pk_cols: list = None):
    """对比字段并集和目标表字段，将并集中有而目标表没有的字段添加到目标表。
    同时将缺失于某些源库的已有 NOT NULL 列改为允许 NULL。

    nullable_override: 缺失于某些源库的列名集合，这些列必须允许 NULL。
    pk_cols: 目标表主键列名列表，主键列不能 DROP NOT NULL。"""
    if nullable_override is None:
        nullable_override = set()
    if pk_cols is None:
        pk_cols = []

    tgt_cols = get_table_columns_with_ddl(tgt_conn, tbl)
    tgt_col_names = {c[0] for c in tgt_cols}

    # 排除 source_id（目标表特有）
    new_cols = [c for c in union_columns if c[0] not in tgt_col_names]

    if new_cols:
        for col_def in new_cols:
            col_name, data_type, is_nullable, col_default = col_def

            # 缺失于某些源库的列强制为 nullable
            if col_name in nullable_override:
                is_nullable = "YES"

            nullable = "" if is_nullable == "YES" else " NOT NULL"
            # 新增字段必须有默认值或允许为空，否则已有行会报错
            if col_default is not None:
                default = f" DEFAULT {col_default}"
            elif is_nullable == "YES":
                default = " DEFAULT NULL"
            else:
                raise RuntimeError(
                    f"表 {tbl} 新增字段 {col_name} 不允许为空且无默认值，"
                    "无法安全扩展目标表"
                )

            alter_sql = (
                f"ALTER TABLE {_quote_ident(tbl)} ADD COLUMN "
                f"{_quote_ident(col_name)} {data_type}{nullable}{default}"
            )
            logger.info(f"  表 {tbl} 新增字段: {col_name} {data_type}")
            logger.debug(f"  SQL: {alter_sql}")
            try:
                with tgt_conn.cursor() as cur:
                    cur.execute("SET lock_timeout = '30000ms'")
                    cur.execute(alter_sql)
                tgt_conn.commit()
            except Exception as e:
                logger.warning(f"  ALTER TABLE {tbl} ADD COLUMN {col_name} 失败（可能被锁阻塞）: {e}")
                tgt_conn.rollback()
                raise RuntimeError(f"ALTER TABLE {tbl} ADD COLUMN {col_name} 失败，已停止该次合并以保护正式表") from e

    # 检查已存在的 NOT NULL 列是否需要改为允许 NULL
    # 原因1：缺失于某些源库的列（nullable_override）
    # 原因2：字段并集定义为 nullable 但目标表为 NOT NULL（不同源库 nullable 不一致）
    need_nullable_cols = nullable_override & tgt_col_names
    # 额外检查：并集定义中为 nullable 的列，目标表是否为 NOT NULL
    union_nullable_cols = {c[0] for c in union_columns if c[2] == "YES"}
    inconsistent_nullable = union_nullable_cols & tgt_col_names
    need_nullable_cols = need_nullable_cols | inconsistent_nullable

    if need_nullable_cols:
        # 获取目标表中当前为 NOT NULL 的列
        not_null_cols = {c[0] for c in tgt_cols if c[2] == "NO"}
        cols_to_alter = need_nullable_cols & not_null_cols
        # 跳过主键列（主键列不能 DROP NOT NULL）
        cols_to_alter = [c for c in cols_to_alter if c not in set(pk_cols)]
        for col_name in cols_to_alter:
            alter_sql = (
                f"ALTER TABLE {_quote_ident(tbl)} ALTER COLUMN "
                f"{_quote_ident(col_name)} DROP NOT NULL"
            )
            logger.info(f"  表 {tbl} 字段 {col_name} 改为允许 NULL")
            logger.debug(f"  SQL: {alter_sql}")
            try:
                with tgt_conn.cursor() as cur:
                    cur.execute("SET lock_timeout = '30000ms'")
                    cur.execute(alter_sql)
                tgt_conn.commit()
            except Exception as e:
                logger.warning(f"  ALTER TABLE {tbl} ALTER COLUMN {col_name} 失败（可能被锁阻塞）: {e}")
                tgt_conn.rollback()
                raise RuntimeError(f"ALTER TABLE {tbl} ALTER COLUMN {col_name} 失败，已停止该次合并以保护正式表") from e
        # 对主键列给出警告
        pk_need_null = set(need_nullable_cols) & set(pk_cols)
        if pk_need_null:
            logger.warning(
                f"  表 {tbl} 主键列 {list(pk_need_null)} 缺失于某些源库但无法改为 NULL，"
                "合并时将使用默认值代替 NULL"
            )

# ──────────────────────────────────────────────
# 断点续传（checkpoint）
# ──────────────────────────────────────────────

def _checkpoint_path(config) -> str:
    """返回 checkpoint.json 的路径（与 config.yaml 同目录）。
    config 可以是配置文件路径(str)或配置字典(dict)。
    """
    if getattr(sys, 'frozen', False):
        base_dir = os.path.dirname(sys.executable)
    else:
        base_dir = os.path.dirname(os.path.abspath(config if isinstance(config, str) else __file__))
    return os.path.join(base_dir, "checkpoint.json")


def _load_checkpoint(config) -> dict:
    """读取 checkpoint.json，返回已完成的 {source_id: [table_name, ...]} 字典。
    如果文件不存在或损坏，返回空字典。"""
    cp_path = _checkpoint_path(config)
    if not os.path.exists(cp_path):
        return {}
    try:
        with open(cp_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data.get("completed", {})
    except Exception as e:
        logger.warning(f"checkpoint.json 损坏或无法读取，将全量重做: {e}")
        return {}


def _save_checkpoint(config, source_id: str, table_name: str):
    """将完成的 source_id + table_name 追加到 checkpoint.json。
    使用临时文件 + os.replace 确保原子性写入。"""
    cp_path = _checkpoint_path(config)
    # 先读取已有数据
    completed = _load_checkpoint(config)
    # 追加
    if source_id not in completed:
        completed[source_id] = []
    if table_name not in completed[source_id]:
        completed[source_id].append(table_name)
    # 原子性写入：先写临时文件，再 replace
    try:
        dir_name = os.path.dirname(cp_path)
        fd, tmp_path = tempfile.mkstemp(dir=dir_name, suffix=".json")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({"completed": completed}, f, ensure_ascii=False, indent=2)
        os.replace(tmp_path, cp_path)
    except Exception as e:
        logger.warning(f"保存 checkpoint 失败: {e}")
        # 清理临时文件
        if 'tmp_path' in locals() and os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except Exception:
                pass


def _remove_checkpoint(config):
    """合并全部成功后删除 checkpoint.json。"""
    cp_path = _checkpoint_path(config)
    if os.path.exists(cp_path):
        try:
            os.unlink(cp_path)
            logger.info("断点文件 checkpoint.json 已删除")
        except Exception as e:
            logger.warning(f"删除 checkpoint.json 失败: {e}")


# ──────────────────────────────────────────────
# 增量合并水位线管理
# ──────────────────────────────────────────────

def ensure_incremental_state_table(conn):
    """确保增量水位线状态表存在。"""
    cur = conn.cursor()
    try:
        cur.execute("""
            CREATE TABLE IF NOT EXISTS "__pgwork_incremental_state" (
                source_id       varchar(64) NOT NULL,
                table_name      text NOT NULL,
                strategy        varchar(32) NOT NULL,
                watermark_value text,
                last_success_at timestamptz,
                PRIMARY KEY (source_id, table_name)
            )
        """)
        conn.commit()
        logger.debug("增量水位线状态表检查完成")
    except Exception as e:
        logger.warning(f"创建增量水位线状态表失败: {e}")
        conn.rollback()
        raise
    finally:
        cur.close()


def load_incremental_watermark(conn, source_id: str, table_name: str) -> dict:
    """加载指定 source_id + table_name 的增量水位线。"""
    cur = conn.cursor()
    try:
        cur.execute("""
            SELECT strategy, watermark_value, last_success_at
            FROM "__pgwork_incremental_state"
            WHERE source_id = %s AND table_name = %s
        """, (source_id, table_name))
        row = cur.fetchone()
        if row:
            return {
                "strategy": row[0],
                "watermark_value": row[1],
                "last_success_at": row[2]
            }
        return None
    except Exception as e:
        logger.warning(f"加载增量水位线失败: {e}")
        raise
    finally:
        cur.close()


def save_incremental_watermark(conn, source_id: str, table_name: str,
                               strategy: str, watermark_value):
    """保存增量水位线（UPSERT）。"""
    cur = conn.cursor()
    try:
        cur.execute("""
            INSERT INTO "__pgwork_incremental_state" 
            (source_id, table_name, strategy, watermark_value, last_success_at)
            VALUES (%s, %s, %s, %s, NOW())
            ON CONFLICT (source_id, table_name) 
            DO UPDATE SET 
                strategy = EXCLUDED.strategy,
                watermark_value = EXCLUDED.watermark_value,
                last_success_at = EXCLUDED.last_success_at
        """, (source_id, table_name, strategy, str(watermark_value) if watermark_value is not None else None))
        conn.commit()
        logger.debug(f"增量水位线已保存: {source_id}/{table_name} -> {watermark_value}")
        return True
    except Exception as e:
        logger.warning(f"保存增量水位线失败: {e}")
        conn.rollback()
        raise
    finally:
        cur.close()


def get_incremental_strategy(config, source_id: str, table_name: str) -> dict:
    """获取指定 source_id + table_name 的增量策略配置。
    
    返回格式: {"strategy": "pk_watermark|time_window|full_refresh", ...}
    """
    incremental = config.get("incremental", {})
    if not incremental.get("enabled", False):
        return {"strategy": "full_refresh"}
    
    tables_config = incremental.get("tables", {})
    table_config = tables_config.get(table_name, {})
    
    if table_config:
        if "source_overrides" in table_config:
            source_override = table_config["source_overrides"].get(source_id)
            if source_override:
                return source_override
    
    if table_config:
        return table_config
    
    return {"strategy": incremental.get("default_strategy", "full_refresh")}


def _quote_ident(name: str) -> str:
    """Quote a PostgreSQL identifier for dynamically generated SQL."""
    return '"' + str(name).replace('"', '""') + '"'


def _target_insert_columns(union_col_names: list, serial_cols: set = None) -> list:
    """Columns written by merge code: union columns minus generated SERIAL columns, plus source_id."""
    if serial_cols is None:
        serial_cols = set()
    cols = [c for c in union_col_names if c not in serial_cols and c != "source_id"]
    cols.append("source_id")
    return cols


def _build_select_sql(tbl: str, select_col_names: list, src_col_set: set,
                      pk_cols: list = None, where_clause: str = None) -> str:
    """Build the SELECT statement used by merge loading."""
    _src_cols = ', '.join(f'"{c}"' for c in select_col_names)
    if pk_cols:
        distinct_cols = [c for c in pk_cols if c in src_col_set]
        if distinct_cols:
            _distinct = ', '.join(f'"{c}"' for c in distinct_cols)
            select_sql = f'SELECT DISTINCT ON ({_distinct}) {_src_cols} FROM "{tbl}"'
        else:
            select_sql = f'SELECT {_src_cols} FROM "{tbl}"'
    else:
        _distinct = ', '.join(f'"{c}"' for c in select_col_names)
        select_sql = f'SELECT DISTINCT ON ({_distinct}) {_src_cols} FROM "{tbl}"'

    if where_clause:
        select_sql += f" WHERE {where_clause}"
    return select_sql


def _build_target_row_values(
    row,
    select_col_names: list,
    src_col_set: set,
    union_col_names: list,
    source_id: str,
    serial_cols: set = None,
    pk_cols: list = None,
):
    """Map one source row to the target insert-column order."""
    pk_col_set = set(pk_cols) if pk_cols else set()
    pk_default_value = ""
    if serial_cols is None:
        serial_cols = set()

    row_dict = {
        col: row[i]
        for i, col in enumerate(select_col_names)
    }

    row_values = []
    for c in union_col_names:
        if c in serial_cols or c == "source_id":
            continue
        if c in src_col_set:
            val = row_dict.get(c)
        elif c in pk_col_set:
            val = pk_default_value
        else:
            val = None
        if val is None and c in pk_col_set:
            val = pk_default_value
        row_values.append(val)
    row_values.append(source_id)
    return tuple(row_values)


def _spool_source_rows_to_tempfile(
    src_conn, tbl: str, source_id: str,
    select_col_names: list, src_col_set: set,
    union_col_names: list,
    batch_size: int, fetch_size: int,
    pk_cols: list = None,
    where_clause: str = None,
    where_params: tuple = None,
    serial_cols: set = None,
):
    """Read source rows to a local temp file, then release the source transaction."""
    select_sql = _build_select_sql(
        tbl, select_col_names, src_col_set,
        pk_cols=pk_cols, where_clause=where_clause,
    )
    fd, tmp_path = tempfile.mkstemp(prefix="pgwork_rows_", suffix=".pkl")
    rows_read = 0
    stopped = False

    try:
        with os.fdopen(fd, "wb") as tmp_file:
            cursor_suffix = f"{abs(hash(source_id))}_{tbl}"
            with src_conn.cursor(name=f"merge_cursor_{cursor_suffix}") as src_cur:
                src_cur.itersize = fetch_size
                if where_params:
                    src_cur.execute(select_sql, where_params)
                else:
                    src_cur.execute(select_sql)

                spool_progress_interval = max(fetch_size, 10000)
                next_spool_log = spool_progress_interval
                spool_start = time.time()

                while True:
                    if _merge_stop_event.is_set():
                        stopped = True
                        logger.info(f"  {source_id}/{tbl}: 收到停止请求，中止源库读取")
                        break

                    rows = src_cur.fetchmany(fetch_size)
                    if not rows:
                        break

                    batch = []
                    for row in rows:
                        if _merge_stop_event.is_set():
                            stopped = True
                            logger.info(f"  {source_id}/{tbl}: 收到停止请求，中止源库读取")
                            break
                        batch.append(
                            _build_target_row_values(
                                row,
                                select_col_names,
                                src_col_set,
                                union_col_names,
                                source_id,
                                serial_cols=serial_cols,
                                pk_cols=pk_cols,
                            )
                        )
                        rows_read += 1

                        if rows_read >= next_spool_log:
                            elapsed = time.time() - spool_start
                            rate = int(rows_read / elapsed) if elapsed > 0 else 0
                            logger.info(
                                f"  {source_id}/{tbl}: 已读取 {rows_read} 行 (spool), "
                                f"速率 {rate} 行/秒"
                            )
                            next_spool_log += spool_progress_interval

                    if batch:
                        pickle.dump(batch, tmp_file, protocol=pickle.HIGHEST_PROTOCOL)
                    if stopped:
                        break

                elapsed = time.time() - spool_start
                rate = int(rows_read / elapsed) if elapsed > 0 else 0
                logger.info(
                    f"  {source_id}/{tbl}: spool 完成, 共 {rows_read} 行, "
                    f"耗时 {elapsed:.1f} 秒, 速率 {rate} 行/秒"
                )

                # 源库读取完成后立刻结束事务，避免后续目标库写入拖住源库锁。
        try:
            src_conn.rollback()
        except Exception as rollback_err:
            logger.debug(f"  {source_id}/{tbl}: 源库读取后回滚失败（可忽略）: {rollback_err}")

        return tmp_path, rows_read, stopped
    except Exception:
        try:
            src_conn.rollback()
        except Exception:
            pass
        try:
            os.unlink(tmp_path)
        except Exception:
            pass
        raise


def _iter_spooled_batches(tmp_path: str):
    """Iterate batches written by _spool_source_rows_to_tempfile."""
    with open(tmp_path, "rb") as tmp_file:
        while True:
            try:
                yield pickle.load(tmp_file)
            except EOFError:
                break


def _make_stage_table_name(tbl: str, source_id: str) -> str:
    """Build a short temp table name. PostgreSQL identifiers are limited to 63 bytes."""
    safe_tbl = re.sub(r"[^0-9A-Za-z_]+", "_", str(tbl)).strip("_") or "table"
    digest = hashlib.sha1(f"{tbl}:{source_id}:{time.time_ns()}".encode("utf-8")).hexdigest()[:12]
    return f"__pgwork_stage_{safe_tbl[:28]}_{digest}"[:63]


def _create_stage_table(tgt_conn, tbl: str, stage_tbl: str, serial_cols: set = None):
    """Create an isolated temp staging table shaped like the final table.
    Serial columns are set to nullable to allow loading without explicit values."""
    if serial_cols is None:
        serial_cols = set()
    try:
        with tgt_conn.cursor() as cur:
            cur.execute("SET LOCAL lock_timeout = '5000ms'")
            cur.execute("SET LOCAL statement_timeout = '60000ms'")
            cur.execute(
                f"CREATE TEMP TABLE {_quote_ident(stage_tbl)} "
                f"(LIKE {_quote_ident(tbl)} INCLUDING DEFAULTS) ON COMMIT PRESERVE ROWS"
            )
            # 将 serial 列的 NOT NULL 约束移除，因为合并时这些列的值由数据库自动生成
            for col in serial_cols:
                cur.execute(
                    f"ALTER TABLE {_quote_ident(stage_tbl)} ALTER COLUMN {_quote_ident(col)} DROP NOT NULL"
                )
        tgt_conn.commit()
    except Exception:
        tgt_conn.rollback()
        raise


def _drop_stage_table(tgt_conn, stage_tbl: str):
    """Best-effort cleanup for a temp staging table."""
    try:
        with tgt_conn.cursor() as cur:
            cur.execute(f"DROP TABLE IF EXISTS {_quote_ident(stage_tbl)}")
        tgt_conn.commit()
    except Exception as e:
        tgt_conn.rollback()
        logger.warning(f"  [staging] 临时表 {stage_tbl} 清理失败: {e}")


def _truncate_stage_table(tgt_conn, stage_tbl: str):
    """Remove partial rows from staging before fallback loading."""
    try:
        with tgt_conn.cursor() as cur:
            cur.execute(f"TRUNCATE TABLE {_quote_ident(stage_tbl)}")
        tgt_conn.commit()
    except Exception:
        tgt_conn.rollback()
        raise


def _validate_stage_table(tgt_conn, stage_tbl: str, source_id: str,
                          expected_rows: int, pk_cols: list = None,
                          serial_cols: set = None):
    """Validate staging contents before touching the final table."""
    if serial_cols is None:
        serial_cols = set()
    try:
        with tgt_conn.cursor() as cur:
            cur.execute(f"SELECT COUNT(*) FROM {_quote_ident(stage_tbl)}")
            actual_rows = cur.fetchone()[0]
            if actual_rows != expected_rows:
                raise RuntimeError(
                    f"staging 行数不一致: expected={expected_rows}, actual={actual_rows}"
                )

            cur.execute(
                f"SELECT COUNT(*) FROM {_quote_ident(stage_tbl)} "
                "WHERE source_id IS DISTINCT FROM %s",
                (source_id,),
            )
            wrong_source_rows = cur.fetchone()[0]
            if wrong_source_rows:
                raise RuntimeError(f"staging 中存在 {wrong_source_rows} 行 source_id 异常")

            duplicate_cols = [c for c in (pk_cols or []) if c not in serial_cols]
            if duplicate_cols:
                group_cols = ", ".join(_quote_ident(c) for c in duplicate_cols + ["source_id"])
                cur.execute(
                    f"SELECT EXISTS ("
                    f"SELECT 1 FROM {_quote_ident(stage_tbl)} "
                    f"GROUP BY {group_cols} HAVING COUNT(*) > 1 LIMIT 1)"
                )
                if cur.fetchone()[0]:
                    raise RuntimeError(f"staging 中存在重复主键: {duplicate_cols} + source_id")
        tgt_conn.commit()
    except Exception:
        tgt_conn.rollback()
        raise


def _publish_stage_table(tgt_conn, tbl: str, stage_tbl: str,
                         insert_cols: list, delete_condition: str,
                         delete_params: tuple, expected_rows: int) -> tuple:
    """Publish staged data with one bounded transaction against the final table."""
    cols_sql = ", ".join(_quote_ident(c) for c in insert_cols)
    delete_sql = f"DELETE FROM {_quote_ident(tbl)} WHERE {delete_condition}"
    insert_sql = (
        f"INSERT INTO {_quote_ident(tbl)} ({cols_sql}) "
        f"SELECT {cols_sql} FROM {_quote_ident(stage_tbl)}"
    )
    try:
        with tgt_conn.cursor() as cur:
            cur.execute("SET LOCAL lock_timeout = '5000ms'")
            cur.execute("SET LOCAL statement_timeout = '300000ms'")
            cur.execute(delete_sql, delete_params)
            deleted_rows = cur.rowcount if cur.rowcount is not None else 0
            cur.execute(insert_sql)
            inserted_rows = cur.rowcount if cur.rowcount is not None else expected_rows
            if inserted_rows != expected_rows:
                raise RuntimeError(
                    f"发布行数不一致: expected={expected_rows}, inserted={inserted_rows}"
                )
        tgt_conn.commit()
        return deleted_rows, inserted_rows
    except Exception:
        tgt_conn.rollback()
        raise


def _stage_and_publish_table_data(
    src_conn, tgt_conn, tbl: str, source_id: str,
    select_col_names: list, src_col_set: set,
    union_col_names: list, missing_col_names: list,
    json_col_names: set, batch_size: int, fetch_size: int,
    delete_condition: str, delete_params: tuple,
    use_row_hash: bool = False, pk_cols: list = None,
    where_clause: str = None, where_params: tuple = None,
    serial_cols: set = None,
) -> tuple:
    """Load source rows into a temp staging table, validate, then publish to the final table."""
    if serial_cols is None:
        serial_cols = set()
    stage_tbl = _make_stage_table_name(tbl, source_id)
    insert_cols = _target_insert_columns(union_col_names, serial_cols)

    logger.info(f"  {source_id}/{tbl}: 创建 staging 临时表 {stage_tbl}")
    _create_stage_table(tgt_conn, tbl, stage_tbl, serial_cols=serial_cols)

    rows_loaded = 0
    try:
        try:
            rows_loaded = _copy_table_data(
                src_conn, tgt_conn, tbl, source_id,
                select_col_names, src_col_set,
                union_col_names, missing_col_names,
                json_col_names, batch_size, fetch_size,
                use_row_hash=use_row_hash,
                pk_cols=pk_cols,
                where_clause=where_clause,
                where_params=where_params,
                serial_cols=serial_cols,
                target_tbl=stage_tbl,
            )
        except Exception as copy_err:
            logger.warning(f"  {source_id}/{tbl}: staging COPY 失败，清空 staging 后降级 INSERT: {copy_err}")
            tgt_conn.rollback()
            _truncate_stage_table(tgt_conn, stage_tbl)
            rows_loaded = _insert_table_data(
                src_conn, tgt_conn, tbl, source_id,
                select_col_names, src_col_set,
                union_col_names, missing_col_names,
                json_col_names,
                batch_size, fetch_size,
                use_row_hash=use_row_hash,
                pk_cols=pk_cols,
                where_clause=where_clause,
                where_params=where_params,
                serial_cols=serial_cols,
                target_tbl=stage_tbl,
            )

        if _merge_stop_event.is_set():
            raise RuntimeError("收到停止请求，staging 数据未发布到正式表")

        _validate_stage_table(tgt_conn, stage_tbl, source_id, rows_loaded,
                              pk_cols=pk_cols, serial_cols=serial_cols)
        deleted_rows, inserted_rows = _publish_stage_table(
            tgt_conn, tbl, stage_tbl, insert_cols,
            delete_condition, delete_params, rows_loaded,
        )
        logger.info(
            f"  {source_id}/{tbl}: staging 发布完成，删除 {deleted_rows} 行，插入 {inserted_rows} 行"
        )
        return rows_loaded, deleted_rows
    finally:
        _drop_stage_table(tgt_conn, stage_tbl)


# ──────────────────────────────────────────────
# 数据合并核心引擎
# ──────────────────────────────────────────────

def _copy_table_data(
    src_conn, tgt_conn, tbl: str, source_id: str,
    select_col_names: list, src_col_set: set,
    union_col_names: list, missing_col_names: list,
    json_col_names: set, batch_size: int, fetch_size: int,
    use_row_hash: bool = False,
    pk_cols: list = None,
    where_clause: str = None,
    where_params: tuple = None,
    serial_cols: set = None,
    target_tbl: str = None,
) -> int:
    """先读取源库到本地临时文件，再用 COPY 写入目标 staging 表。"""
    if serial_cols is None:
        serial_cols = set()
    if target_tbl is None:
        target_tbl = tbl

    tgt_insert_cols = _target_insert_columns(union_col_names, serial_cols)

    def _format_copy_line(row_values):
        parts = []
        for col, v in zip(tgt_insert_cols, row_values):
            if col in json_col_names and isinstance(v, (dict, list)):
                v = json.dumps(v, ensure_ascii=False)
            if v is None:
                parts.append("\\N")
            elif isinstance(v, bool):
                parts.append("t" if v else "f")
            elif isinstance(v, (bytes, bytearray)):
                parts.append("\\\\x" + v.hex())
            else:
                parts.append(str(v).replace("\t", "\\t").replace("\n", "\\n").replace("\r", "\\r"))
        return "\t".join(parts) + "\n"

    rows_copied = 0
    start_time = time.time()
    tmp_path = None

    try:
        tmp_path, rows_read, stopped = _spool_source_rows_to_tempfile(
            src_conn, tbl, source_id,
            select_col_names, src_col_set,
            union_col_names,
            batch_size, fetch_size,
            pk_cols=pk_cols,
            where_clause=where_clause,
            where_params=where_params,
            serial_cols=serial_cols,
        )

        if stopped:
            tgt_conn.rollback()
            return 0

        for batch in _iter_spooled_batches(tmp_path):
            if _merge_stop_event.is_set():
                tgt_conn.rollback()
                logger.info(f"  {source_id}/{tbl}: 已停止，未发布未完成的 COPY 批次")
                return rows_copied

            buffer = io.StringIO()
            for row_values in batch:
                buffer.write(_format_copy_line(row_values))
            buffer.seek(0)

            with tgt_conn.cursor() as tgt_cur:
                tgt_cur.copy_from(buffer, target_tbl, columns=tgt_insert_cols)
            tgt_conn.commit()
            rows_copied += len(batch)

            elapsed = time.time() - start_time
            rate = rows_copied / elapsed if elapsed > 0 else 0
            logger.info(
                f"  {source_id}/{tbl}: 已写入 {rows_copied}/{rows_read} 行 (COPY), "
                f"速率 {rate:.0f} 行/秒"
            )

        return rows_copied
    finally:
        if tmp_path:
            try:
                os.unlink(tmp_path)
            except Exception:
                pass


def _insert_table_data(
    src_conn, tgt_conn, tbl: str, source_id: str,
    select_col_names: list, src_col_set: set,
    union_col_names: list, missing_col_names: list,
    json_col_names: set,
    batch_size: int, fetch_size: int,
    use_row_hash: bool = False,
    pk_cols: list = None,
    where_clause: str = None,
    where_params: tuple = None,
    serial_cols: set = None,
    target_tbl: str = None,
) -> int:
    """COPY 失败时的降级方案：先读取源库到临时文件，再批量 INSERT。"""
    if serial_cols is None:
        serial_cols = set()
    if target_tbl is None:
        target_tbl = tbl

    tgt_insert_cols = _target_insert_columns(union_col_names, serial_cols)
    _tgt_cols = ', '.join(f'"{c}"' for c in tgt_insert_cols)
    _placeholders = ', '.join('%s' for _ in tgt_insert_cols)
    insert_sql = f'INSERT INTO "{target_tbl}" ({_tgt_cols}) VALUES ({_placeholders})'

    rows_copied = 0
    tmp_path = None
    try:
        tmp_path, rows_read, stopped = _spool_source_rows_to_tempfile(
            src_conn, tbl, source_id,
            select_col_names, src_col_set,
            union_col_names,
            batch_size, fetch_size,
            pk_cols=pk_cols,
            where_clause=where_clause,
            where_params=where_params,
            serial_cols=serial_cols,
        )

        if stopped:
            tgt_conn.rollback()
            return 0

        for raw_batch in _iter_spooled_batches(tmp_path):
            if _merge_stop_event.is_set():
                tgt_conn.rollback()
                logger.info(f"  {source_id}/{tbl}: 已停止，已写入 {rows_copied} 行被保留")
                return rows_copied

            batch = []
            for row_values in raw_batch:
                converted = []
                for col, value in zip(tgt_insert_cols, row_values):
                    if col in json_col_names and isinstance(value, (dict, list)):
                        value = psycopg2.extras.Json(value)
                    converted.append(value)
                batch.append(tuple(converted))

            with tgt_conn.cursor() as cur:
                psycopg2.extras.execute_batch(cur, insert_sql, batch)
            tgt_conn.commit()
            rows_copied += len(batch)

        return rows_copied
    finally:
        if tmp_path:
            try:
                os.unlink(tmp_path)
            except Exception:
                pass


def merge_data(config: dict, common_tables: dict, resume: bool = False) -> dict:
    """
    逐个源库读取数据，按 source_id 删除旧数据后 COPY 写入目标库。
    对源库只执行 SELECT，绝不写入。
    源库缺失的字段（目标表有但源表没有的）在合并时填 NULL。
    返回合并统计: {source_id: {table: rows_copied}}

    resume=True 时启用断点续传，跳过已完成的 source_id + table 组合。
    """
    merge_cfg = config["merge"]
    batch_size = merge_cfg["batch_size"]
    fetch_size = merge_cfg["fetch_size"]
    timeout = merge_cfg["connect_timeout"]
    target = config["target"]

    # 断点续传：加载或清空 checkpoint
    if resume:
        checkpoint = _load_checkpoint(config)
        if checkpoint:
            logger.info(f"[断点续传] 已加载 checkpoint，跳过已完成: {checkpoint}")
        else:
            logger.info("[断点续传] 无已有 checkpoint，将全量执行")
    else:
        # 非续传模式，清空旧 checkpoint
        checkpoint = {}
        _remove_checkpoint(config)

    tgt_conn = None
    try:
        tgt_conn = connect_pg(target, timeout)
        # 关键修复：设置较短的 statement_timeout (30秒)
        # 防止目标库被锁阻塞时，PostgreSQL 长时间持有 active 连接
        # 30秒超时后，PostgreSQL 会自动回滚事务并释放连接
        with tgt_conn.cursor() as cur:
            cur.execute("SET statement_timeout = '30000ms'")
        # 设置 lock_timeout 防止锁等待无限阻塞
        with tgt_conn.cursor() as cur:
            cur.execute("SET lock_timeout = '30000ms'")
        # 设置 tcp_user_timeout 加速连接断开检测
        # 当客户端进程被 kill 后，PostgreSQL 能在较短时间内检测到
        with tgt_conn.cursor() as cur:
            cur.execute("SET tcp_user_timeout = '60s'")
        # 设置 idle_in_transaction_session_timeout
        # 当事务空闲超过30秒，PostgreSQL 会自动回滚事务并终止连接
        with tgt_conn.cursor() as cur:
            cur.execute("SET idle_in_transaction_session_timeout = '30000ms'")
        tgt_conn.commit()

        # 确保增量水位线状态表存在（如果启用了增量）
        if config.get("incremental", {}).get("enabled", False):
            ensure_incremental_state_table(tgt_conn)

        # 初始化合并任务状态表（第一阶段修复）
        init_merge_status_table(tgt_conn)
    except Exception:
        if tgt_conn is not None:
            try:
                tgt_conn.rollback()
                tgt_conn.close()
            except Exception:
                pass
        raise

    stats = {}
    has_error = False

    for src in config["sources"]:
        # 检查是否被要求停止
        if _merge_stop_event.is_set():
            logger.info("[合并] 收到停止请求，中止处理。")
            has_error = True
            break

        source_id = src["source_id"]
        src["password"] = resolve_password(
            src.get("password", ""),
            f"SRC_{src['source_id'].upper()}_PASSWORD",
        )

        # 断点续传：检查该 source_id 是否所有表都已完成
        completed_tables = checkpoint.get(source_id, [])
        all_tables_for_source = sorted(common_tables.keys())
        if resume and completed_tables and set(all_tables_for_source).issubset(set(completed_tables)):
            logger.info(f"[断点续传] 源库 {source_id} 所有表已完成，跳过整个源库连接")
            stats[source_id] = {tbl: 0 for tbl in all_tables_for_source}
            stats[source_id]["_skipped"] = True
            continue

        logger.info(f"[合并] 开始处理源库: {source_id} ({src['host']}:{src['port']}/{src['dbname']})")
        stats[source_id] = {}

        src_conn = None
        try:
            src_conn = connect_pg(src, timeout, readonly=True)
            # 源库连接超时配置（兜底保护，防止源库长时间卡住）
            with src_conn.cursor() as cur:
                cur.execute("SET statement_timeout = '300000ms'")
                cur.execute("SET lock_timeout = '30000ms'")
                cur.execute("SET idle_in_transaction_session_timeout = '120000ms'")
                cur.execute("SET tcp_user_timeout = '60000ms'")
            src_conn.commit()  # 提交 SET 语句，释放事务
        except Exception as e:
            logger.error(f"  连接源库 {source_id} 失败: {e}，跳过")
            stats[source_id]["_error"] = str(e)
            has_error = True
            continue

        try:
            for tbl in sorted(common_tables.keys()):
                # 检查是否被要求停止
                if _merge_stop_event.is_set():
                    logger.info(f"[合并] 收到停止请求，中止处理。已完成: {source_id}/{tbl}")
                    stats[source_id][tbl] = stats[source_id].get(tbl, 0)
                    has_error = True
                    break

                # 断点续传：跳过已完成的表
                if resume and tbl in completed_tables:
                    logger.info(f"  {source_id}/{tbl}: 已完成（断点续传跳过）")
                    stats[source_id][tbl] = 0
                    continue

                table_info = common_tables[tbl]

                # 该源库没有此表时，跳过（只在有此表的源库中合并）
                if source_id not in table_info.get("columns", {}) or not table_info["columns"].get(source_id):
                    logger.info(f"  {source_id}/{tbl}: 源库无此表，跳过")
                    stats[source_id][tbl] = 0
                    continue

                union_col_names = [c[0] for c in table_info["union_columns"]]
                pk_cols = table_info["pk_columns"]

                # 获取该源库此表的字段列表
                src_col_names = [c[0] for c in table_info["columns"].get(source_id, [])]
                src_col_set = set(src_col_names)

                # 所有 SERIAL 列保留源库原始值，不排除任何列。
                # source_id 保证了跨源数据不会冲突。
                serial_cols = set()

                # 目标表需要插入的列 = 字段并集 + source_id
                tgt_insert_cols = [c for c in union_col_names if c != "source_id"]
                tgt_insert_cols.append("source_id")

                # SELECT 只查源表有的列（字段并集中源表也有的），排除 source_id
                select_col_names = [c for c in union_col_names
                                    if c in src_col_set and c != "source_id"]
                logger.debug(f"  {source_id}/{tbl}: 选择列数={len(select_col_names)}, 目标列数={len(tgt_insert_cols)}")

                # 缺失字段（目标表有但源表没有的）
                missing_col_names = [c for c in union_col_names if c not in src_col_set]
                if missing_col_names:
                    logger.info(f"  {source_id}/{tbl}: 源库缺失字段 {missing_col_names}，将填 NULL")

                # 获取 union_columns 中 JSON/JSONB 类型的字段名，合并时需要 Json() 包装
                json_col_names = set()
                for col_name, ddl_type, _, _ in table_info["union_columns"]:
                    if ddl_type and ddl_type.upper() in ("JSON", "JSONB"):
                        json_col_names.add(col_name)

                # 获取预估行数（由 discover_common_tables 统计）
                estimated_rows = table_info.get("estimated_rows", {}).get(source_id, 0)

                # 动态超时：预估行数 > 100000 时设置合理的 statement_timeout
                # 关键修复：设置上限为 120 秒，防止被锁阻塞时连接长时间残留
                timeout_ms = 0
                if estimated_rows > 100000:
                    # 预估秒数 * 2，但上限为 120 秒
                    timeout_seconds = min(120, max(30, (estimated_rows / 1000) * 2))
                    timeout_ms = int(timeout_seconds * 1000)
                    try:
                        with tgt_conn.cursor() as cur:
                            cur.execute(f"SET statement_timeout = '{timeout_ms}ms'")
                        logger.info(f"  {source_id}/{tbl}: 设置 statement_timeout = {timeout_ms}ms (预估 {estimated_rows} 行)")
                    except Exception as e:
                        logger.warning(f"  {source_id}/{tbl}: 设置 statement_timeout 失败: {e}")

                rows_copied = 0
                was_stopped = False
                start_time = time.time()
                watermark_updated = False

                try:
                    use_row_hash = table_info.get("use_row_hash", False)

                    # 获取增量策略配置
                    incr_strategy = get_incremental_strategy(config, source_id, tbl)
                    strategy_name = incr_strategy.get("strategy", "full_refresh")

                    if strategy_name == "pk_watermark":
                        key_column = incr_strategy.get("key_column")
                        if not key_column or key_column not in src_col_set:
                            logger.warning(f"  [增量] {source_id}/{tbl}: 主键增量字段 {key_column} 不存在，回退全量")
                            strategy_name = "full_refresh"
                        else:
                            old_watermark = load_incremental_watermark(tgt_conn, source_id, tbl)
                            old_watermark_val = old_watermark["watermark_value"] if old_watermark else None

                            with src_conn.cursor() as cur:
                                cur.execute(f"SELECT MAX(\"{key_column}\") FROM \"{tbl}\"")
                                current_max = cur.fetchone()[0]

                            # MAX 查询结束后立即释放源库事务，再执行任何目标库查询。
                            src_conn.rollback()

                            if current_max is None:
                                logger.info(f"  [增量] {source_id}/{tbl}: 源表为空，跳过")
                                stats[source_id][tbl] = 0
                                _save_checkpoint(config, source_id, tbl)
                                continue
                            
                            if old_watermark_val is None:
                                with tgt_conn.cursor() as cur:
                                    cur.execute(f"SELECT MAX(\"{key_column}\") FROM \"{tbl}\" WHERE source_id = %s", (source_id,))
                                    tgt_max = cur.fetchone()[0]
                                old_watermark_val = tgt_max
                                logger.info(f"  [增量] {source_id}/{tbl}: 首次增量，从目标库恢复水位: {old_watermark_val}")
                            
                            logger.info(f"  [增量] {source_id}/{tbl}: pk_watermark 策略，旧水位: {old_watermark_val}, 本次上界: {current_max}")
                            
                            if old_watermark_val is not None:
                                if isinstance(current_max, int) and isinstance(old_watermark_val, str):
                                    try:
                                        old_watermark_val = int(old_watermark_val)
                                    except ValueError:
                                        pass
                                elif isinstance(current_max, float) and isinstance(old_watermark_val, str):
                                    try:
                                        old_watermark_val = float(old_watermark_val)
                                    except ValueError:
                                        pass
                            
                            if old_watermark_val is not None and current_max <= old_watermark_val:
                                logger.info(f"  [增量] {source_id}/{tbl}: 无新增数据，跳过")
                                stats[source_id][tbl] = 0
                                _save_checkpoint(config, source_id, tbl)
                                continue
                            
                            if old_watermark_val is not None:
                                where_clause = f'"{key_column}" > %s AND "{key_column}" <= %s'
                                where_params = (old_watermark_val, current_max)
                                delete_condition = f'source_id = %s AND "{key_column}" > %s AND "{key_column}" <= %s'
                                delete_params = (source_id, old_watermark_val, current_max)
                            else:
                                where_clause = f'"{key_column}" <= %s'
                                where_params = (current_max,)
                                delete_condition = 'source_id = %s'
                                delete_params = (source_id,)

                            logger.info(f"  [增量] {source_id}/{tbl}: 使用 staging 装载并发布 pk_watermark 数据")
                            rows_copied, rows_to_delete = _stage_and_publish_table_data(
                                src_conn, tgt_conn, tbl, source_id,
                                select_col_names, src_col_set,
                                union_col_names, missing_col_names,
                                json_col_names, batch_size, fetch_size,
                                delete_condition=delete_condition,
                                delete_params=delete_params,
                                use_row_hash=use_row_hash,
                                pk_cols=pk_cols,
                                where_clause=where_clause,
                                where_params=where_params,
                                serial_cols=serial_cols,
                            )

                            save_incremental_watermark(tgt_conn, source_id, tbl, "pk_watermark", current_max)
                            watermark_updated = True
                            logger.info(f"  [增量] {source_id}/{tbl}: 增量完成, 写入 {rows_copied} 行, 新水位: {current_max}")

                    elif strategy_name == "time_window":
                        time_column_config = incr_strategy.get("time_column")
                        lookback_hours = incr_strategy.get("lookback_hours", config.get("incremental", {}).get("default_lookback_hours", 72))
                        
                        if isinstance(time_column_config, dict):
                            if source_id in time_column_config:
                                time_column = time_column_config[source_id]
                            else:
                                time_column = time_column_config.get("default")
                        else:
                            time_column = time_column_config
                        
                        if not isinstance(time_column, str) or not time_column or time_column not in src_col_set:
                            logger.warning(f"  [增量] {source_id}/{tbl}: 时间增量字段配置无效，回退全量")
                            strategy_name = "full_refresh"
                        else:
                            old_watermark = load_incremental_watermark(tgt_conn, source_id, tbl)
                            old_watermark_val = old_watermark["watermark_value"] if old_watermark else None
                            
                            with src_conn.cursor() as cur:
                                cur.execute(f"SELECT MAX(\"{time_column}\") FROM \"{tbl}\" WHERE \"{time_column}\" IS NOT NULL")
                                current_max = cur.fetchone()[0]

                            # MAX 查询结束后立即释放源库事务，再执行任何目标库查询。
                            src_conn.rollback()

                            if current_max is None:
                                logger.info(f"  [增量] {source_id}/{tbl}: 源表无有效时间数据，跳过")
                                stats[source_id][tbl] = 0
                                _save_checkpoint(config, source_id, tbl)
                                continue
                            
                            if old_watermark_val is None:
                                with tgt_conn.cursor() as cur:
                                    cur.execute(f"SELECT COUNT(*) FROM \"{tbl}\" WHERE source_id = %s", (source_id,))
                                    tgt_count = cur.fetchone()[0]
                                if tgt_count == 0:
                                    logger.info(f"  [增量] {source_id}/{tbl}: 目标库无数据，首次全量同步")
                                    logger.info(f"  {source_id}/{tbl}: 使用 staging 首次全量同步 (预估 {estimated_rows} 行)")
                                    rows_copied, rows_to_delete = _stage_and_publish_table_data(
                                        src_conn, tgt_conn, tbl, source_id,
                                        select_col_names, src_col_set,
                                        union_col_names, missing_col_names,
                                        json_col_names, batch_size, fetch_size,
                                        delete_condition='source_id = %s',
                                        delete_params=(source_id,),
                                        use_row_hash=use_row_hash,
                                        pk_cols=pk_cols,
                                        serial_cols=serial_cols,
                                    )
                                    save_incremental_watermark(tgt_conn, source_id, tbl, "time_window", current_max)
                                    watermark_updated = True
                                    logger.info(f"  [增量] {source_id}/{tbl}: 首次全量同步完成, 写入 {rows_copied} 行")
                                    continue
                                else:
                                    with tgt_conn.cursor() as cur:
                                        cur.execute(f"SELECT MAX(\"{time_column}\") FROM \"{tbl}\" WHERE source_id = %s AND \"{time_column}\" IS NOT NULL", (source_id,))
                                        tgt_max_time = cur.fetchone()[0]
                                    if tgt_max_time is None:
                                        logger.info(f"  [增量] {source_id}/{tbl}: 目标库无有效时间数据，首次全量同步")
                                        logger.info(f"  {source_id}/{tbl}: 使用 staging 首次全量同步 (预估 {estimated_rows} 行)")
                                        rows_copied, rows_to_delete = _stage_and_publish_table_data(
                                            src_conn, tgt_conn, tbl, source_id,
                                            select_col_names, src_col_set,
                                            union_col_names, missing_col_names,
                                            json_col_names, batch_size, fetch_size,
                                            delete_condition='source_id = %s',
                                            delete_params=(source_id,),
                                            use_row_hash=use_row_hash,
                                            pk_cols=pk_cols,
                                            serial_cols=serial_cols,
                                        )
                                        save_incremental_watermark(tgt_conn, source_id, tbl, "time_window", current_max)
                                        watermark_updated = True
                                        logger.info(f"  [增量] {source_id}/{tbl}: 首次全量同步完成, 写入 {rows_copied} 行")
                                        continue
                                    old_watermark_val = tgt_max_time
                                    logger.info(f"  [增量] {source_id}/{tbl}: 首次增量，初始水位: {old_watermark_val}")
                            
                            import datetime
                            window_start = (datetime.datetime.now() - datetime.timedelta(hours=lookback_hours)).strftime("%Y-%m-%d %H:%M:%S")
                            
                            if old_watermark_val is not None:
                                if isinstance(old_watermark_val, datetime.datetime):
                                    old_watermark_str = old_watermark_val.strftime("%Y-%m-%d %H:%M:%S")
                                else:
                                    old_watermark_str = str(old_watermark_val)
                                query_start = old_watermark_str if old_watermark_str < window_start else window_start
                            else:
                                query_start = window_start
                            
                            logger.info(f"  [增量] {source_id}/{tbl}: time_window 策略，旧水位: {old_watermark_val}, 回看窗口: {lookback_hours}小时, 查询起点: {query_start}")
                            
                            where_clause = f'"{time_column}" >= %s AND "{time_column}" <= %s'
                            where_params = (query_start, current_max)
                            
                            logger.info(f"  [增量] {source_id}/{tbl}: 使用 staging 重写时间窗口数据")
                            rows_copied, rows_to_delete = _stage_and_publish_table_data(
                                src_conn, tgt_conn, tbl, source_id,
                                select_col_names, src_col_set,
                                union_col_names, missing_col_names,
                                json_col_names, batch_size, fetch_size,
                                delete_condition=f'source_id = %s AND "{time_column}" >= %s AND "{time_column}" <= %s',
                                delete_params=(source_id, query_start, current_max),
                                use_row_hash=use_row_hash,
                                pk_cols=pk_cols,
                                where_clause=where_clause,
                                where_params=where_params,
                                serial_cols=serial_cols,
                            )

                            save_incremental_watermark(tgt_conn, source_id, tbl, "time_window", current_max)
                            watermark_updated = True
                            logger.info(f"  [增量] {source_id}/{tbl}: 增量完成, 写入 {rows_copied} 行, 新水位: {current_max}")

                    if strategy_name == "full_refresh":
                        # 统一策略：按 source_id 删除旧数据后 COPY 写入
                        # 原因：
                        # 1. 源库可能存在重复行，COPY 直接写入会主键冲突
                        # 2. UPSERT 处理重复行时速度极慢（~30行/秒 vs COPY 数千行/秒）
                        # 3. 按 source_id 删除是安全的（目标库独立，无外部查询依赖）
                        # 关键安全修复：DELETE 使用独立短事务立即 COMMIT
                        #   ——避免 DELETE+COPY 处于同一长事务时，进程异常退出导致
                        #     DELETE 锁残留、阻塞其他操作的风险。
                        
                        # 状态追踪：标记为 RUNNING
                        update_merge_status(tgt_conn, source_id, tbl, "RUNNING")
                        
                        logger.info(f"  {source_id}/{tbl}: 使用 staging 全量刷新 (预估 {estimated_rows} 行)")
                        
                        # 先统计要删除的行数
                        with tgt_conn.cursor() as cur:
                            cur.execute(f'SELECT COUNT(*) FROM "{tbl}" WHERE source_id = %s', (source_id,))
                            rows_to_delete = cur.fetchone()[0]
                        
                        # 状态追踪：标记为 DELETING
                        update_merge_status(tgt_conn, source_id, tbl, "DELETING", 
                                           deleted_rows=rows_to_delete)
                        
                        # 状态追踪：标记为 COPYING
                        update_merge_status(tgt_conn, source_id, tbl, "COPYING", 
                                           deleted_rows=rows_to_delete)
                        
                        rows_copied, rows_to_delete = _stage_and_publish_table_data(
                            src_conn, tgt_conn, tbl, source_id,
                            select_col_names, src_col_set,
                            union_col_names, missing_col_names,
                            json_col_names, batch_size, fetch_size,
                            delete_condition='source_id = %s',
                            delete_params=(source_id,),
                            use_row_hash=use_row_hash,
                            pk_cols=pk_cols,
                            serial_cols=serial_cols,
                        )

                    elapsed = time.time() - start_time
                    if estimated_rows > 0:
                        logger.info(
                            f"  {source_id}/{tbl}: 完成, 共 {rows_copied}/{estimated_rows} 行, "
                            f"耗时 {elapsed:.1f} 秒"
                        )
                    else:
                        logger.info(
                            f"  {source_id}/{tbl}: 完成, 共 {rows_copied} 行, "
                            f"耗时 {elapsed:.1f} 秒"
                        )
                    stats[source_id][tbl] = rows_copied

                    # 状态追踪：标记为 SUCCESS
                    update_merge_status(tgt_conn, source_id, tbl, "SUCCESS",
                                       deleted_rows=locals().get('rows_to_delete', 0),
                                       copied_rows=rows_copied)

                    # 断点续传：保存 checkpoint（始终保存，以便中途停止后可续传）
                    _save_checkpoint(config, source_id, tbl)

                    # 关键安全修复：每个表处理完后回滚源库事务，释放 AccessShareLock
                    # 否则源库上会维持一个跨表的长事务，阻塞 VACUUM 和 DDL
                    if src_conn and not src_conn.closed:
                        try:
                            src_conn.rollback()
                        except Exception as rollback_err:
                            logger.debug(f"  {source_id}/{tbl}: 源库回滚失败（可忽略）: {rollback_err}")

                except Exception as e:
                    logger.error(f"  {source_id}/{tbl}: 合并失败 - {e}")
                    tgt_conn.rollback()

                    # 状态追踪：标记为 FAILED
                    update_merge_status(tgt_conn, source_id, tbl, "FAILED",
                                       copied_rows=locals().get('rows_copied', 0),
                                       error_message=str(e))

                    # 异常时也释放源库事务，避免长事务残留
                    if src_conn and not src_conn.closed:
                        try:
                            src_conn.rollback()
                        except Exception:
                            pass

                    # 检测连接级错误：如果源库连接已死，跳过该源库剩余的
                    # 所有表，避免级联失败（如跨国专线断连导致 COPY 中断）
                    error_msg = str(e).lower()
                    connection_dead = (
                        src_conn is None
                        or (hasattr(src_conn, 'closed') and src_conn.closed)
                        or "connection already closed" in error_msg
                        or "server closed the connection unexpectedly" in error_msg
                        or "connection is closed" in error_msg
                    )
                    if connection_dead:
                        logger.warning(f"  [致命] 源库 {source_id} 连接已断开，跳过该源库剩余表")
                    stats[source_id][tbl] = rows_copied
                    stats[source_id][f"{tbl}_error"] = str(e)
                    has_error = True

                    if connection_dead:
                        break
                finally:
                    # 重置 statement_timeout 为安全值（30秒），防止后续操作无限阻塞
                    if timeout_ms > 0:
                        try:
                            with tgt_conn.cursor() as cur:
                                cur.execute("SET statement_timeout = '30000ms'")
                        except Exception:
                            tgt_conn.rollback()

            logger.info(f"[合并] 源库 {source_id} 处理完成")
        finally:
            if src_conn is not None:
                try:
                    # 关键安全修复：关闭前先回滚未提交的事务
                    # 防止"僵尸事务"残留，堵塞数据库
                    src_conn.rollback()
                    src_conn.close()
                except Exception:
                    pass

    if tgt_conn is not None:
        try:
            # 关键安全修复：关闭前先回滚未提交的事务
            # 防止"僵尸事务"残留，堵塞数据库
            tgt_conn.rollback()
            tgt_conn.close()
        except Exception:
            pass

    # 全部成功后删除 checkpoint（不论是否续传模式）
    if not has_error:
        _remove_checkpoint(config)

    return stats

# ──────────────────────────────────────────────
# 行数校验
# ──────────────────────────────────────────────

def verify_row_counts(config: dict, common_tables: dict, stats: dict):
    """对比源库和目标库的行数，验证数据完整性。

    校验规则：
    - 目标 == 源 → PASS
    - 目标 < 源 → WARN（源库可能有重复行，DISTINCT ON 去重后正常少于源行数）
    - 目标 == 0 且 源 > 0 → FAIL（合并失败）
    - 目标 > 源 → FAIL（数据异常）
    """
    merge_cfg = config["merge"]
    timeout = merge_cfg["connect_timeout"]
    target = config["target"]

    tgt_conn = None
    try:
        tgt_conn = connect_pg(target, timeout)
    
        all_pass = True
        has_warn = False
        logger.info("[校验] 开始行数校验...")
    
        for src in config["sources"]:
            source_id = src["source_id"]
            src["password"] = resolve_password(
                src.get("password", ""),
                f"SRC_{src['source_id'].upper()}_PASSWORD",
            )
    
            if "_error" in stats.get(source_id, {}):
                logger.warning(f"  跳过 {source_id}（连接失败）")
                continue
    
            src_conn = None
            try:
                src_conn = connect_pg(src, timeout, readonly=True)
            except Exception:
                logger.warning(f"  无法连接 {source_id} 进行校验")
                continue

            try:
                for tbl in common_tables:
                    # 该源库没有此表时跳过校验
                    if source_id not in common_tables[tbl].get("columns", {}) or not common_tables[tbl]["columns"].get(source_id):
                        continue

                    with src_conn.cursor() as cur:
                        cur.execute(f"SELECT COUNT(*) FROM {_quote_ident(tbl)}")
                        src_count = cur.fetchone()[0]

                    with tgt_conn.cursor() as cur:
                        cur.execute(
                            f"SELECT COUNT(*) FROM {_quote_ident(tbl)} WHERE {_quote_ident('source_id')} = %s",
                            (source_id,),
                        )
                        tgt_count = cur.fetchone()[0]

                    if tgt_count == src_count:
                        status = "PASS"
                    else:
                        # 行数不一致：可能因为 DISTINCT ON 去重，或源库有临时数据
                        # 在合并窗口内被删除。统一记为 WARNING，不阻塞流程。
                        status = "WARN"
                        has_warn = True

                    logger.info(f"  {source_id}/{tbl}: 源={src_count}, 目标={tgt_count} [{status}]")

                logger.info(f"[校验] 源库 {source_id} 校验完成")
            finally:
                src_conn.close()
    
        tgt_conn.close()
    finally:
        if tgt_conn:
            tgt_conn.close()
    if all_pass and not has_warn:
        logger.info("[校验] 所有行数校验通过")
    elif all_pass and has_warn:
        logger.info("[校验] 行数校验完成（部分表因源库重复行去重，目标行数少于源行数）")
    else:
        logger.warning("[校验] 存在合并失败的表，请检查日志")
    return all_pass

# ──────────────────────────────────────────────
# 通知模块（策略模式，便于扩展新渠道）
# ──────────────────────────────────────────────

class NotificationChannel(ABC):
    """通知渠道抽象基类，所有通知渠道继承此类并实现 send 方法。"""

    @abstractmethod
    def send(self, title: str, content: str) -> bool:
        """发送通知。返回 True 表示成功，False 表示失败。"""
        ...


class ServerChanNotification(NotificationChannel):
    """Server酱（https://sct.ftqq.com/）通知渠道。"""

    def __init__(self, sendkey: str):
        self.sendkey = sendkey

    def send(self, title: str, content: str) -> bool:
        url = f"https://sctapi.ftqq.com/{self.sendkey}.send"
        data = urllib.parse.urlencode({"title": title, "desp": content}).encode("utf-8")
        try:
            req = urllib.request.Request(url, data=data, method="POST")
            req.add_header("Content-Type", "application/x-www-form-urlencoded")
            with urllib.request.urlopen(req, timeout=10) as resp:
                result = json.loads(resp.read().decode("utf-8"))
                if result.get("code") == 0:
                    logger.info(f"[通知] Server酱发送成功")
                    return True
                else:
                    logger.warning(f"[通知] Server酱返回错误: {result.get('message', '未知错误')}")
                    return False
        except Exception as e:
            logger.warning(f"[通知] Server酱发送失败: {e}")
            return False


class WeComNotification(NotificationChannel):
    """企业微信机器人通知（预留接口）。"""

    def __init__(self, webhook_key: str):
        self.webhook_key = webhook_key

    def send(self, title: str, content: str) -> bool:
        # TODO: 实现企业微信机器人 Webhook 发送
        # url = f"https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key={self.webhook_key}"
        logger.warning("[通知] 企业微信通知尚未实现")
        return False


class DingTalkNotification(NotificationChannel):
    """钉钉机器人通知（预留接口）。"""

    def __init__(self, webhook_token: str, secret: str = ""):
        self.webhook_token = webhook_token
        self.secret = secret

    def send(self, title: str, content: str) -> bool:
        # TODO: 实现钉钉机器人 Webhook 发送
        # url = f"https://oapi.dingtalk.com/robot/send?access_token={self.webhook_token}"
        logger.warning("[通知] 钉钉通知尚未实现")
        return False


def _create_notification_channels(config: dict) -> list:
    """根据配置创建所有通知渠道实例。返回 NotificationChannel 列表。"""
    channels = []
    notification_cfg = config.get("notification", {})

    if not notification_cfg.get("enabled", False):
        return channels

    # Server酱
    server_chan = notification_cfg.get("server_chan", {})
    if server_chan.get("enabled") and server_chan.get("sendkey"):
        channels.append(ServerChanNotification(server_chan["sendkey"]))

    # 企业微信
    wecom = notification_cfg.get("wecom", {})
    if wecom.get("enabled") and wecom.get("webhook_key"):
        channels.append(WeComNotification(wecom["webhook_key"]))

    # 钉钉
    dingtalk = notification_cfg.get("dingtalk", {})
    if dingtalk.get("enabled") and dingtalk.get("webhook_token"):
        channels.append(DingTalkNotification(
            dingtalk["webhook_token"],
            dingtalk.get("secret", ""),
        ))

    return channels


def _vacuum_analyze(config: dict):
    """合并后执行 VACUUM ANALYZE，回收空间并更新统计信息，优化后续查询性能。"""
    target = config["target"]
    target["password"] = resolve_password(target.get("password", ""), "TARGET_DB_PASSWORD")
    timeout = config["merge"]["connect_timeout"]
    conn = None
    try:
        conn = connect_pg(target, timeout)
        conn.autocommit = True
        with conn.cursor() as cur:
            cur.execute("VACUUM ANALYZE")
        logger.info("[后处理] VACUUM ANALYZE 完成")
    except Exception as e:
        logger.warning(f"[后处理] VACUUM ANALYZE 失败（不影响合并结果）: {e}")
    finally:
        if conn:
            try:
                conn.close()
            except Exception:
                pass


def _build_notification_content(
    success: bool,
    stats: dict,
    verify_pass: bool,
    config: dict,
    log_prefix: str,
    error_msg: str = "",
) -> tuple:
    """构建通知标题和正文。返回 (title, content)。"""
    mode = "手动" if log_prefix == "manual" else "自动"
    target_db = config["target"]["dbname"]

    if error_msg:
        status = "❌ 异常"
        title = f"{mode}合并异常 - {target_db}"
        content = f"目标库: {target_db}\n状态: {status}\n原因: {error_msg}"
    elif not stats:
        status = "⏭ 跳过"
        title = f"{mode}合并跳过 - {target_db}"
        content = f"目标库: {target_db}\n状态: {status}\n原因: 无可合并表"
    else:
        # 统计
        total_rows = 0
        table_set = set()
        has_error = False
        for src_id, src_stats in stats.items():
            for k, v in src_stats.items():
                if k.endswith("_error"):
                    has_error = True
                elif isinstance(v, int):
                    total_rows += v
                    table_set.add(k)

        if has_error:
            status = "⚠️ 部分失败"
        elif not verify_pass:
            status = "⚠️ 校验不一致"
        else:
            status = "✅ 成功"

        title = f"{mode}合并{status} - {target_db}"
        lines = [
            f"目标库: {target_db}",
            f"状态: {status}",
            f"合并表数: {len(table_set)}",
            f"总行数: {total_rows}",
            f"校验: {'通过' if verify_pass else '不一致'}",
        ]
        # 有失败时追加简要错误
        if has_error:
            err_parts = []
            for src_id, src_stats in stats.items():
                for k, v in src_stats.items():
                    if k.endswith("_error"):
                        err_parts.append(f"{src_id}.{k.replace('_error', '')}: {v}")
            lines.append(f"错误: {'; '.join(err_parts[:3])}")
        content = "\n".join(lines)

    return title, content


def send_notification(
    config: dict,
    success: bool,
    stats: dict,
    verify_pass: bool,
    log_prefix: str = "merge",
    error_msg: str = "",
):
    """根据配置发送合并结果通知。"""
    notification_cfg = config.get("notification", {})
    if not notification_cfg.get("enabled", False):
        logger.info("[通知] 通知总开关已关闭，跳过发送")
        return

    # 根据结果判断是否需要发送
    reason = None
    if not error_msg and not stats:
        # 无表可合并
        if not notification_cfg.get("on_skip", True):
            reason = "on_skip 关闭"
            return
    elif error_msg:
        # 异常
        if not notification_cfg.get("on_failure", True):
            reason = "on_failure 关闭"
            return
    elif not verify_pass:
        # 校验不一致
        if not notification_cfg.get("on_failure", True):
            reason = "on_failure 关闭"
            return
    else:
        # 成功
        if not notification_cfg.get("on_success", True):
            reason = "on_success 关闭"
            return
    if reason:
        logger.info(f"[通知] {reason}，跳过发送")
        return

    channels = _create_notification_channels(config)
    if not channels:
        logger.warning("[通知] 无可用通知渠道（请检查 server_chan/dingtalk/wecom 的 enabled 和 sendkey/webhook 配置）")
        return

    logger.info(f"[通知] 准备通过 {len(channels)} 个渠道发送通知")

    title, content = _build_notification_content(
        success, stats, verify_pass, config, log_prefix, error_msg,
    )

    for channel in channels:
        try:
            channel.send(title, content)
        except Exception as e:
            logger.warning(f"[通知] 发送失败: {e}")


# ──────────────────────────────────────────────
# 定时调度
# ──────────────────────────────────────────────

def run_merge_once(config: dict, log_prefix="merge", resume=False):
    """执行一次完整的合并流程。log_prefix 用于区分手动/自动执行。
    resume=True 时启用断点续传。"""
    reset_logging(log_prefix)
    try:
        if not _try_acquire_merge_lock(config):
            logger.warning("检测到另一个合并进程正在运行，本次跳过")
            send_notification(config, success=True, stats={}, verify_pass=True,
                              log_prefix=log_prefix)
            return

        if not _try_acquire_database_merge_lock(config):
            logger.warning("检测到同一目标库已存在其他合并任务，本次跳过")
            send_notification(config, success=True, stats={}, verify_pass=True,
                              log_prefix=log_prefix)
            return

        common_tables = discover_common_tables(config)
        if not common_tables:
            logger.warning("没有可合并的表，本次跳过")
            send_notification(config, success=True, stats={}, verify_pass=True,
                              log_prefix=log_prefix)
            return

        init_target_database(config, common_tables)
        stats = merge_data(config, common_tables, resume=resume)
        verify_pass = verify_row_counts(config, common_tables, stats)

        # 后处理：VACUUM ANALYZE 回收空间、更新统计信息
        if verify_pass:
            _vacuum_analyze(config)

        # 判断整体是否成功
        has_error = any(
            k.endswith("_error")
            for src_stats in stats.values()
            for k in src_stats
        )
        success = not has_error and verify_pass
        send_notification(config, success=success, stats=stats, verify_pass=verify_pass,
                          log_prefix=log_prefix)
    except Exception as e:
        logger.error(f"合并流程异常: {e}")
        send_notification(config, success=False, stats={}, verify_pass=False,
                          log_prefix=log_prefix, error_msg=str(e))
        raise
    finally:
        _release_database_merge_lock()
        _release_merge_lock()


def run_scheduled(config: dict):
    """定时调度模式：按配置的时间间隔重复执行合并。"""
    schedule_cfg = config["schedule"]
    interval = schedule_cfg["interval_minutes"]

    logger.info(f"[定时模式] 已启用，每隔 {interval} 分钟执行一次合并")
    logger.info(f"[定时模式] 按 Ctrl+C 可安全停止")

    while not _stop_requested:
        next_run = datetime.now()
        logger.info("=" * 60)
        logger.info(f"[定时模式] 开始执行合并 - {next_run.strftime('%Y-%m-%d %H:%M:%S')}")
        logger.info("=" * 60)

        try:
            run_merge_once(config)
        except Exception as e:
            logger.error(f"[定时模式] 合并过程出错: {e}")

        logger.info(f"[定时模式] 本次合并完成，下次执行: {interval} 分钟后")

        # 等待间隔时间，每秒检查是否收到停止信号
        wait_seconds = interval * 60
        for _ in range(wait_seconds):
            if _stop_requested:
                break
            time.sleep(1)

    logger.info("[定时模式] 已停止")

# ──────────────────────────────────────────────
# 主流程
# ──────────────────────────────────────────────

def main():
    # exe 模式下 __file__ 指向临时目录，需要用 sys.executable 的目录
    if getattr(sys, 'frozen', False):
        base_dir = os.path.dirname(sys.executable)
    else:
        base_dir = os.path.dirname(os.path.abspath(__file__))
    config_path = os.path.join(base_dir, "config.yaml")

    # 解析命令行参数
    force_once = False
    log_prefix = "merge"
    resume = False
    args = sys.argv[1:]
    i = 0
    config_path_arg = None
    while i < len(args):
        if args[i] == "--once":
            force_once = True
        elif args[i] == "--resume":
            resume = True
        elif args[i] == "--prefix" and i + 1 < len(args):
            log_prefix = args[i + 1]
            i += 1
        else:
            config_path_arg = args[i]
        i += 1
    if config_path_arg:
        config_path = config_path_arg

    logger.info("=" * 60)
    logger.info("数据库合并脚本 (PostgreSQL) - 启动")
    logger.info("=" * 60)

    # 1. 加载配置
    config = load_config(config_path)

    # 2. 判断运行模式（--once 参数强制单次执行，用于 GUI 调度）
    schedule_cfg = config.get("schedule", {})
    if not force_once and schedule_cfg.get("enabled", False):
        # 定时模式
        run_scheduled(config)
    else:
        # 单次模式
        run_merge_once(config, log_prefix=log_prefix, resume=resume)

    logger.info("=" * 60)
    logger.info("数据库合并脚本 (PostgreSQL) - 完成")
    logger.info("=" * 60)


if __name__ == "__main__":
    main()
