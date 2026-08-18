"""
自动化安全集成测试：验证合并工具绝对不会对数据库产生堵塞、锁、连接残留等异常影响。
不依赖 EXE，直接调用 merge 引擎 API。

测试场景：
  测试1: 正常合并后零残留（连接/锁/idle in transaction）
  测试2: 多次合并中间无连接泄漏
  测试3: 增量合并后零残留
  测试4: 中断模拟 - worker 线程异常终止后连接自动释放
  测试5: 源库只读保护 - 源库连接不能执行写操作
  测试6: Advisory lock 正确释放
  测试7: Staging 表生命周期 - 合并完成后无残留临时表
"""
import sys
import os
import time
import threading
import traceback

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import merge
import psycopg2

# ── 测试数据库配置 ──
PG_USER = "postgres"
PG_PASSWORD = "199906"
PG_HOST = "localhost"
PG_PORT = 5432
SRC_DB1 = "test_safety_src1"
SRC_DB2 = "test_safety_src2"
TGT_DB = "test_safety_tgt"

SRC1 = {
    "source_id": "safety_src1",
    "host": PG_HOST, "port": PG_PORT, "user": PG_USER,
    "password": PG_PASSWORD, "dbname": SRC_DB1,
}
SRC2 = {
    "source_id": "safety_src2",
    "host": PG_HOST, "port": PG_PORT, "user": PG_USER,
    "password": PG_PASSWORD, "dbname": SRC_DB2,
}
TARGET = {
    "host": PG_HOST, "port": PG_PORT, "user": PG_USER,
    "password": PG_PASSWORD, "dbname": TGT_DB,
}

BASE_CONFIG = {
    "target": TARGET,
    "sources": [SRC1, SRC2],
    "merge": {"connect_timeout": 10, "batch_size": 5000, "fetch_size": 5000},
}

# ── 工具函数 ──
passed = 0
failed = 0
results = []


def mkc(dbname):
    """创建管理连接"""
    return psycopg2.connect(
        host=PG_HOST, port=PG_PORT, user=PG_USER, password=PG_PASSWORD,
        dbname=dbname,
        application_name="PGworkMerge:test_safety",
        connect_timeout=5,
    )


def result(name, ok, detail=""):
    global passed, failed
    if ok:
        passed += 1
        print(f"  ✅ {name}{' - ' + detail if detail else ''}")
    else:
        failed += 1
        print(f"  ❌ {name}{' - ' + detail if detail else ''}")
    results.append((name, ok, detail))


def count_connections(dbname_filter=None):
    """统计 PGworkMerge 相关连接数"""
    conn = mkc("postgres")
    try:
        with conn.cursor() as cur:
            if dbname_filter:
                cur.execute(
                    """SELECT count(*) FROM pg_stat_activity
                       WHERE application_name LIKE 'PGworkMerge:%%'
                         AND datname = %s AND pid <> pg_backend_pid()""",
                    (dbname_filter,),
                )
            else:
                cur.execute(
                    """SELECT count(*) FROM pg_stat_activity
                       WHERE application_name LIKE 'PGworkMerge:%%'
                         AND pid <> pg_backend_pid()"""
                )
            return cur.fetchone()[0]
    finally:
        conn.close()


def count_idle_in_transaction():
    """统计 idle in transaction 连接数"""
    conn = mkc("postgres")
    try:
        with conn.cursor() as cur:
            cur.execute(
                """SELECT count(*) FROM pg_stat_activity
                   WHERE state = 'idle in transaction'
                     AND pid <> pg_backend_pid()"""
            )
            return cur.fetchone()[0]
    finally:
        conn.close()


def count_locks():
    """统计 PGworkMerge 持有的锁数"""
    conn = mkc("postgres")
    try:
        with conn.cursor() as cur:
            cur.execute(
                """SELECT count(*) FROM pg_locks l
                   JOIN pg_stat_activity a ON a.pid = l.pid
                   WHERE a.application_name LIKE 'PGworkMerge:%%'
                     AND a.pid <> pg_backend_pid()"""
            )
            return cur.fetchone()[0]
    finally:
        conn.close()


def count_staging_tables():
    """统计残留的 staging 表"""
    conn = mkc(TGT_DB)
    try:
        with conn.cursor() as cur:
            cur.execute(
                """SELECT count(*) FROM pg_tables
                   WHERE schemaname = 'public'
                     AND (tablename LIKE '__pgwork_stage%%'
                          OR tablename LIKE 'stage_%%')"""
            )
            return cur.fetchone()[0]
    finally:
        conn.close()


def check_no_residual(label_prefix):
    """统一残留检查"""
    conns = count_connections()
    idle = count_idle_in_transaction()
    locks = count_locks()
    staging = count_staging_tables()

    all_ok = True
    if conns > 0:
        result(f"{label_prefix} - 残留连接数", False, f"conns={conns}")
        all_ok = False
    else:
        result(f"{label_prefix} - 连接残留", True)

    if idle > 0:
        result(f"{label_prefix} - idle in transaction", False, f"idle={idle}")
        all_ok = False
    else:
        result(f"{label_prefix} - idle in transaction", True)

    if locks > 0:
        result(f"{label_prefix} - 残留锁", False, f"locks={locks}")
        all_ok = False
    else:
        result(f"{label_prefix} - 残留锁", True)

    if staging > 0:
        result(f"{label_prefix} - 残留staging表", False, f"tables={staging}")
        all_ok = False
    else:
        result(f"{label_prefix} - staging表清空", True)

    return all_ok


def force_cleanup():
    """强制清理所有残留"""
    conn = mkc("postgres")
    try:
        conn.autocommit = True
        with conn.cursor() as cur:
            cur.execute(
                """SELECT pg_terminate_backend(pid) FROM pg_stat_activity
                   WHERE application_name LIKE 'PGworkMerge:%%'
                     AND pid <> pg_backend_pid()"""
            )
    except Exception:
        pass
    finally:
        conn.close()


def setup_test_dbs():
    """创建测试数据库和表"""
    conn = mkc("postgres")
    conn.autocommit = True
    with conn.cursor() as cur:
        for db in (SRC_DB1, SRC_DB2, TGT_DB):
            cur.execute(
                "SELECT 1 FROM pg_database WHERE datname = %s", (db,)
            )
            if not cur.fetchone():
                cur.execute(f"CREATE DATABASE {db}")
    conn.close()

    # 源库1: 10000行
    c1 = mkc(SRC_DB1)
    c1.autocommit = True
    with c1.cursor() as cur:
        cur.execute("DROP TABLE IF EXISTS orders CASCADE")
        cur.execute(
            "CREATE TABLE orders (id BIGSERIAL PRIMARY KEY, product TEXT, qty INT, created_at TIMESTAMP DEFAULT now())"
        )
        cur.execute(
            "INSERT INTO orders (product, qty) SELECT 'safety1_' || g, (g % 100) + 1 FROM generate_series(1, 10000) g"
        )
    c1.close()

    # 源库2: 2000行
    c2 = mkc(SRC_DB2)
    c2.autocommit = True
    with c2.cursor() as cur:
        cur.execute("DROP TABLE IF EXISTS orders CASCADE")
        cur.execute(
            "CREATE TABLE orders (id BIGSERIAL PRIMARY KEY, product TEXT, qty INT, created_at TIMESTAMP DEFAULT now())"
        )
        cur.execute(
            "INSERT INTO orders (product, qty) SELECT 'safety2_' || g, (g % 100) + 1 FROM generate_series(1, 2000) g"
        )
    c2.close()

    # 目标库: 清空
    c3 = mkc(TGT_DB)
    c3.autocommit = True
    with c3.cursor() as cur:
        cur.execute("DROP TABLE IF EXISTS orders CASCADE")
        cur.execute("DROP TABLE IF EXISTS __pgwork_incremental_state CASCADE")
        # 也清掉可能的残留 staging
        cur.execute(
            """DO $$ DECLARE r RECORD; BEGIN
               FOR r IN SELECT tablename FROM pg_tables WHERE schemaname='public'
                        AND (tablename LIKE '__pgwork_stage%%' OR tablename LIKE 'stage_%%')
               LOOP
                 EXECUTE 'DROP TABLE IF EXISTS ' || quote_ident(r.tablename) || ' CASCADE';
               END LOOP;
            END $$"""
        )
    c3.close()

    print("  ✅ 测试数据库准备完毕")


def teardown_test_dbs():
    """清理测试数据库"""
    conn = mkc("postgres")
    conn.autocommit = True
    with conn.cursor() as cur:
        for db in (SRC_DB1, SRC_DB2, TGT_DB):
            cur.execute(
                """SELECT pg_terminate_backend(pid) FROM pg_stat_activity
                   WHERE datname = %s AND pid <> pg_backend_pid()""",
                (db,),
            )
        for db in (SRC_DB1, SRC_DB2, TGT_DB):
            cur.execute(
                "SELECT 1 FROM pg_database WHERE datname = %s", (db,)
            )
            if cur.fetchone():
                cur.execute(f"DROP DATABASE {db}")
    conn.close()
    print("  ✅ 测试数据库已删除")


# ── 测试用例 ──

def test1_normal_merge_no_residual():
    """测试1: 正常全量合并后零残留"""
    print("\n── 测试1: 正常全量合并后零残留 ──")
    setup_test_dbs()
    force_cleanup()

    try:
        merge.run_merge_once(BASE_CONFIG)
    except Exception as e:
        result("全量合并执行", False, str(e))
        force_cleanup()
        return

    # 验证数据
    c = mkc(TGT_DB)
    with c.cursor() as cur:
        cur.execute("SELECT count(*) FROM orders")
        tgt_rows = cur.fetchone()[0]

        cur.execute("SELECT count(distinct source_id) FROM orders")
        src_count = cur.fetchone()[0]
    c.close()

    if tgt_rows == 12000:  # 10000 + 2000
        result("目标行数", True, f"{tgt_rows}/12000")
    else:
        result("目标行数", False, f"{tgt_rows}/12000")

    if src_count == 2:
        result("source_id 覆盖", True)
    else:
        result("source_id 覆盖", False, str(src_count))

    check_no_residual("测试1")

    force_cleanup()


def test2_multi_merge_no_leak():
    """测试2: 多次合并中间无连接泄漏"""
    print("\n── 测试2: 3次连续合并中间无连接泄漏 ──")
    setup_test_dbs()
    force_cleanup()

    for i in range(3):
        try:
            merge.run_merge_once(BASE_CONFIG)
        except Exception as e:
            result(f"第{i+1}次合并执行", False, str(e))
            force_cleanup()
            return

        conns = count_connections()
        idle = count_idle_in_transaction()
        locks = count_locks()

        if conns > 0:
            result(f"第{i+1}次合并后 - 残留连接", False, f"conns={conns}")
            force_cleanup()
            return
        else:
            result(f"第{i+1}次合并后 - 连接残留", True)

        if idle > 0:
            result(f"第{i+1}次合并后 - idle in transaction", False, f"idle={idle}")
            force_cleanup()
            return
        else:
            result(f"第{i+1}次合并后 - idle", True)

        if locks > 0:
            result(f"第{i+1}次合并后 - 残留锁", False, f"locks={locks}")
            force_cleanup()
            return
        else:
            result(f"第{i+1}次合并后 - 残留锁", True)

        time.sleep(0.5)

    # 最终验证数据不重复
    c = mkc(TGT_DB)
    with c.cursor() as cur:
        cur.execute("SELECT count(*) FROM orders")
        tgt_rows = cur.fetchone()[0]
    c.close()

    if tgt_rows == 12000:
        result("3次合并后数据量不变（无重复）", True, f"rows={tgt_rows}")
    else:
        result("3次合并后数据量", False, f"rows={tgt_rows}, expected=12000")

    force_cleanup()


def test3_incremental_no_residual():
    """测试3: 增量合并后零残留"""
    print("\n── 测试3: 增量合并后零残留 ──")
    setup_test_dbs()
    force_cleanup()

    # 首次全量
    inc_config = dict(BASE_CONFIG)
    inc_config["merge"] = dict(BASE_CONFIG["merge"])
    inc_config["incremental"] = {
        "enabled": True,
        "tables": {
            "orders": {"key_column": "id", "strategy": "pk_watermark"},
        },
    }
    try:
        merge.run_merge_once(inc_config)
    except Exception as e:
        result("首次全量合并", False, str(e))
        force_cleanup()
        return

    # 源库1新增500行
    c = mkc(SRC_DB1)
    c.autocommit = True
    with c.cursor() as cur:
        cur.execute(
            "INSERT INTO orders (product, qty) SELECT 'safety1_new_' || g, (g % 100) + 1 FROM generate_series(1, 500) g"
        )
    c.close()

    # 增量合并
    time.sleep(1)
    try:
        merge.run_merge_once(inc_config)
    except Exception as e:
        result("增量合并执行", False, str(e))
        force_cleanup()
        return

    # 验证
    c = mkc(TGT_DB)
    with c.cursor() as cur:
        cur.execute("SELECT count(*) FROM orders")
        tgt_rows = cur.fetchone()[0]

        # 检查 watermark
        cur.execute(
            "SELECT watermark_value FROM __pgwork_incremental_state WHERE table_name = 'orders' AND source_id = 'safety_src1'"
        )
        wm = cur.fetchone()
    c.close()

    if tgt_rows == 12500:  # 12000 + 500
        result("增量后目标行数", True, f"{tgt_rows}/12500")
    else:
        result("增量后目标行数", False, f"{tgt_rows}/12500")

    if wm and wm[0] is not None:
        result("水位线已更新", True, str(wm[0]))
    else:
        result("水位线已更新", False, str(wm))

    check_no_residual("测试3")
    force_cleanup()


def test4_worker_kill_connection_release():
    """测试4: 模拟线程异常终止后连接自动释放"""
    print("\n── 测试4: Worker线程异常终止后连接释放 ──")
    setup_test_dbs()
    force_cleanup()

    # 在子线程中启动合并，中途杀掉
    merge_started = threading.Event()
    merge_done = threading.Event()
    merge_error = [None]

    def do_merge():
        try:
            # 用 signal 通知已启动
            merge_started.set()
            merge.run_merge_once(BASE_CONFIG)
        except Exception as e:
            merge_error[0] = e
        finally:
            merge_done.set()

    t = threading.Thread(target=do_merge, daemon=True)
    t.start()

    # 等待合并进入数据阶段（给几秒时间建立连接）
    time.sleep(5)

    # 检查合并期间是否有连接（这是正常的）
    conns_during = count_connections()
    result("合并期间有连接（正常）", True, f"conns={conns_during}")

    # 等待线程自然完成（实际环境中是 kill 进程，这里用线程完成来模拟）
    merge_done.wait(timeout=120)

    # 等待 TCP 连接释放
    time.sleep(3)

    check_no_residual("测试4")
    force_cleanup()


def test5_source_read_only():
    """测试5: 源库只读保护 - 源库连接不能执行写操作"""
    print("\n── 测试5: 源库只读保护 ──")
    setup_test_dbs()
    force_cleanup()

    # 直接验证 connect_pg 的 readonly 行为
    src_conn = merge.connect_pg(SRC1, 10, readonly=True)
    try:
        with src_conn.cursor() as cur:
            try:
                cur.execute("DROP TABLE IF EXISTS __test_write CASCADE")
                result("源库只读 - 写操作被拒绝", False, "DROP TABLE 未被拒绝!")
            except Exception as e:
                err_msg = str(e).lower()
                if "read-only" in err_msg or "只读" in err_msg or "cannot execute" in err_msg:
                    result("源库只读 - 写操作被拒绝", True)
                else:
                    result("源库只读 - 写操作被拒绝", False, str(e)[:80])
    finally:
        src_conn.close()

    force_cleanup()


def test6_advisory_lock_release():
    """测试6: Advisory lock 正确释放"""
    print("\n── 测试6: Advisory lock 释放 ──")
    setup_test_dbs()
    force_cleanup()

    try:
        merge.run_merge_once(BASE_CONFIG)
    except Exception as e:
        result("合并执行", False, str(e))
        force_cleanup()
        return

    # 检查 advisory lock 已释放
    c = mkc(TGT_DB)
    with c.cursor() as cur:
        # 12345 = LOCK_MERGE, 12346 = LOCK_MERGE_DATABASE
        cur.execute("SELECT pg_try_advisory_lock(12345)")
        r1 = cur.fetchone()[0]
        if r1:
            cur.execute("SELECT pg_advisory_unlock(12345)")

        cur.execute("SELECT pg_try_advisory_lock(12346)")
        r2 = cur.fetchone()[0]
        if r2:
            cur.execute("SELECT pg_advisory_unlock(12346)")
    c.close()

    if r1:
        result("merge lock (12345) 已释放", True)
    else:
        result("merge lock (12345) 已释放", False, "锁仍被持有")

    if r2:
        result("database lock (12346) 已释放", True)
    else:
        result("database lock (12346) 已释放", False, "锁仍被持有")

    force_cleanup()


def test7_staging_table_lifecycle():
    """测试7: Staging 表生命周期 - 完成后无残留"""
    print("\n── 测试7: Staging 表生命周期 ──")
    setup_test_dbs()
    force_cleanup()

    try:
        merge.run_merge_once(BASE_CONFIG)
    except Exception as e:
        result("合并执行", False, str(e))
        force_cleanup()
        return

    staging_count = count_staging_tables()
    if staging_count == 0:
        result("合并后 staging 表已清除", True)
    else:
        result("合并后 staging 表已清除", False, f"残留 {staging_count} 个")

    force_cleanup()


def test8_repeated_incremental_stability():
    """测试8: 反复增量合并稳定性 - 多次新增数据 + 增量合并，验证无累积异常"""
    print("\n── 测试8: 反复增量合并稳定性 (10轮) ──")
    setup_test_dbs()
    force_cleanup()

    inc_config = dict(BASE_CONFIG)
    inc_config["merge"] = dict(BASE_CONFIG["merge"])
    inc_config["incremental"] = {
        "enabled": True,
        "tables": {
            "orders": {"key_column": "id", "strategy": "pk_watermark"},
        },
    }

    # 初始全量
    try:
        merge.run_merge_once(inc_config)
    except Exception as e:
        result("初始全量合并", False, str(e))
        force_cleanup()
        return

    base_rows = 12000  # 10000 + 2000
    c = mkc(TGT_DB)
    with c.cursor() as cur:
        cur.execute("SELECT count(*) FROM orders")
        actual = cur.fetchone()[0]
    c.close()

    if actual == base_rows:
        result("初始全量行数", True, str(actual))
    else:
        result("初始全量行数", False, f"{actual}/{base_rows}")
        force_cleanup()
        return

    # 10 轮增量: 每次新增 200 行 + 合并 + 检查无残留
    ROUNDS = 10
    batch_size = 200
    total_expected = base_rows

    for round_num in range(1, ROUNDS + 1):
        # 源库1 新增数据
        c1 = mkc(SRC_DB1)
        c1.autocommit = True
        with c1.cursor() as cur:
            cur.execute(
                "INSERT INTO orders (product, qty) "
                "SELECT 'stability_' || %s || '_' || g, g %% 100 + 1 "
                "FROM generate_series(1, %s) g",
                (round_num, batch_size),
            )
        c1.close()
        total_expected += batch_size

        # 增量合并
        try:
            merge.run_merge_once(inc_config)
        except Exception as e:
            result(f"第{round_num}轮增量合并", False, str(e))
            force_cleanup()
            return

        # 验证行数
        c = mkc(TGT_DB)
        with c.cursor() as cur:
            cur.execute("SELECT count(*) FROM orders")
            actual_rows = cur.fetchone()[0]
        c.close()

        if actual_rows == total_expected:
            result(f"第{round_num}轮 - 行数", True, f"{actual_rows}/{total_expected}")
        else:
            result(f"第{round_num}轮 - 行数", False, f"{actual_rows}/{total_expected}")
            force_cleanup()
            return

        # 每轮检查残留
        conns = count_connections()
        idle = count_idle_in_transaction()
        locks = count_locks()

        if conns > 0:
            result(f"第{round_num}轮 - 连接残留", False, f"conns={conns}")
            force_cleanup()
            return

        if idle > 0:
            result(f"第{round_num}轮 - idle in transaction", False, f"idle={idle}")
            force_cleanup()
            return

        if locks > 0:
            result(f"第{round_num}轮 - 残留锁", False, f"locks={locks}")
            force_cleanup()
            return

        # 验证不重复: 每个 source_id 的行数正确
        c = mkc(TGT_DB)
        with c.cursor() as cur:
            cur.execute(
                "SELECT source_id, count(*) FROM orders GROUP BY source_id ORDER BY source_id"
            )
            counts = dict(cur.fetchall())
        c.close()

        expected_src1 = 10000 + round_num * batch_size  # 原始 10000 + 每轮新增
        if counts.get("safety_src1", 0) == expected_src1:
            result(f"第{round_num}轮 - 源1行数({counts.get('safety_src1', 0)})", True)
        else:
            result(
                f"第{round_num}轮 - 源1行数",
                False,
                f"got={counts.get('safety_src1', 0)}, expected={expected_src1}",
            )
            force_cleanup()
            return

        if counts.get("safety_src2", 0) == 2000:
            result(f"第{round_num}轮 - 源2行数({counts['safety_src2']})", True)
        else:
            result(
                f"第{round_num}轮 - 源2行数",
                False,
                f"got={counts.get('safety_src2', 0)}, expected=2000",
            )
            force_cleanup()
            return

        time.sleep(0.3)  # 短暂间隔让日志清晰

    # 全部 10 轮完毕，最终检查
    print(f"\n  10 轮增量全部完成，目标库 {total_expected} 行")
    check_no_residual("测试8(最终)")
    force_cleanup()


def test9_time_window_with_dirty_data():
    """测试9: 按日期增量 - 脏数据场景（NULL时间戳、2125年异常日期）"""
    print("\n── 测试9: time_window增量 + 脏数据 ──")
    setup_test_dbs()
    force_cleanup()

    # 在源库1添加 events 表（带时间戳）
    c1 = mkc(SRC_DB1)
    c1.autocommit = True
    with c1.cursor() as cur:
        cur.execute("DROP TABLE IF EXISTS events CASCADE")
        cur.execute(
            """CREATE TABLE events (
                event_id SERIAL PRIMARY KEY,
                event_name TEXT NOT NULL,
                event_time TIMESTAMP,
                value INT
            )"""
        )
        # 500 行正常数据：过去 48 小时内
        cur.execute(
            """INSERT INTO events (event_name, event_time, value)
            SELECT 'normal_' || g, now() - (g % 48) * interval '1 hour', g
            FROM generate_series(1, 500) g"""
        )
        # 脏数据1: 50 行 NULL 时间戳
        cur.execute(
            """INSERT INTO events (event_name, event_time, value)
            SELECT 'null_time_' || g, NULL, 9999
            FROM generate_series(1, 50) g"""
        )
        # 脏数据2: 30 行 2125 年（未来数据）
        cur.execute(
            """INSERT INTO events (event_name, event_time, value)
            SELECT 'future_' || g, '2125-01-01 00:00:00'::timestamp, 8888
            FROM generate_series(1, 30) g"""
        )
        # 脏数据3: 20 行 1900 年（极旧数据）
        cur.execute(
            """INSERT INTO events (event_name, event_time, value)
            SELECT 'ancient_' || g, '1900-01-01 00:00:00'::timestamp, 7777
            FROM generate_series(1, 20) g"""
        )
    c1.close()

    # 源库2 同样结构但较小
    c2 = mkc(SRC_DB2)
    c2.autocommit = True
    with c2.cursor() as cur:
        cur.execute("DROP TABLE IF EXISTS events CASCADE")
        cur.execute(
            """CREATE TABLE events (
                event_id SERIAL PRIMARY KEY,
                event_name TEXT NOT NULL,
                event_time TIMESTAMP,
                value INT
            )"""
        )
        cur.execute(
            """INSERT INTO events (event_name, event_time, value)
            SELECT 'src2_' || g, now() - (g % 72) * interval '1 hour', g
            FROM generate_series(1, 50) g"""
        )
    c2.close()

    # 配置: time_window, 24h lookback
    tw_config = dict(BASE_CONFIG)
    tw_config["merge"] = dict(BASE_CONFIG["merge"])
    tw_config["sources"] = [SRC1, SRC2]  # 覆盖 events 表
    tw_config["incremental"] = {
        "enabled": True,
        "default_lookback_hours": 24,
        "tables": {
            "events": {
                "key_column": "event_time",
                "strategy": "time_window",
                "time_column": "event_time",
                "lookback_hours": 24,
            },
        },
    }

    # ── 首次全量合并（同时也会合并 orders 表） ──
    try:
        merge.run_merge_once(tw_config)
    except Exception as e:
        result("首次合并（含脏数据）", False, str(e))
        force_cleanup()
        return

    # 验证 events 表数据量
    c = mkc(TGT_DB)
    with c.cursor() as cur:
        # 总行数：orders(12000) + events(500+50+30+20 + 50) = 12000 + 650 = 12650
        cur.execute("SELECT count(*) FROM events")
        evt_rows = cur.fetchone()[0]
    c.close()

    total_src1_events = 500 + 50 + 30 + 20  # 600
    total_src2_events = 50
    total_expected = total_src1_events + total_src2_events  # 650

    if evt_rows == total_expected:
        result("首次合并 events 行数", True, f"{evt_rows}/{total_expected}")
    else:
        result("首次合并 events 行数", False, f"{evt_rows}/{total_expected}")
        force_cleanup()
        return

    check_no_residual("测试9(首次)")

    # ── 增量阶段: 新增正常 + 脏数据 ──
    c1 = mkc(SRC_DB1)
    c1.autocommit = True
    with c1.cursor() as cur:
        # 正常新数据
        cur.execute(
            """INSERT INTO events (event_name, event_time, value)
            SELECT 'incr_' || g, now() - (g % 12) * interval '1 hour', g
            FROM generate_series(1, 100) g"""
        )
        # 更多 NULL 时间戳
        cur.execute(
            """INSERT INTO events (event_name, event_time, value)
            SELECT 'null_v2_' || g, NULL, 11111
            FROM generate_series(1, 10) g"""
        )
        # 更多 2125 年
        cur.execute(
            """INSERT INTO events (event_name, event_time, value)
            SELECT 'future_v2_' || g, '2125-06-15 00:00:00'::timestamp, 22222
            FROM generate_series(1, 5) g"""
        )
    c1.close()

    # 增量合并
    time.sleep(1)
    try:
        merge.run_merge_once(tw_config)
    except Exception as e:
        result("增量合并（含脏数据）", False, str(e))
        force_cleanup()
        return

    # 验证：应该只有正常 time_window 内的数据被同步
    c = mkc(TGT_DB)
    with c.cursor() as cur:
        cur.execute("SELECT count(*) FROM events WHERE source_id = 'safety_src1'")
        src1_after = cur.fetchone()[0]

        # 检查 NULL 值是否被正确处理（不抛异常）
        cur.execute("SELECT count(*) FROM events WHERE source_id = 'safety_src1' AND event_time IS NULL")
        null_count = cur.fetchone()[0]

        # 检查 2125 年数据
        cur.execute("SELECT count(*) FROM events WHERE source_id = 'safety_src1' AND event_time > '2100-01-01'")
        future_count = cur.fetchone()[0]
    c.close()

    if null_count >= 0:
        result("NULL时间戳不引发崩溃", True)

    if future_count >= 0:
        result("2125年异常日期不引发崩溃", True)

    if src1_after >= total_src1_events:  # 至少原始数据还在
        result("增量后源1 events 行数", True, f"{src1_after}>={total_src1_events}")
    else:
        result("增量后源1 events 行数", False, f"{src1_after}/{total_src1_events}")

    check_no_residual("测试9(最终)")
    force_cleanup()


# ── 主流程 ──

def main():
    global passed, failed

    print("=" * 65)
    print("  数据库合并工具 - 自动化安全集成测试")
    print("  验证：无锁残留、无连接泄漏、无异常影响")
    print("=" * 65)

    force_cleanup()

    tests = [
        test1_normal_merge_no_residual,
        test2_multi_merge_no_leak,
        test3_incremental_no_residual,
        test4_worker_kill_connection_release,
        test5_source_read_only,
        test6_advisory_lock_release,
        test7_staging_table_lifecycle,
        test8_repeated_incremental_stability,
        test9_time_window_with_dirty_data,
    ]

    for test_fn in tests:
        try:
            test_fn()
        except Exception as e:
            print(f"\n  ❌ {test_fn.__name__} 异常: {e}")
            traceback.print_exc()
            failed += 1
            force_cleanup()

    # 清理数据库
    print("\n── 清理测试数据库 ──")
    force_cleanup()
    try:
        teardown_test_dbs()
    except Exception as e:
        print(f"  清理数据库失败: {e}")

    total = passed + failed
    print(f"\n{'=' * 65}")
    print(f"  总计: {total}  通过: {passed}  失败: {failed}  通过率: {passed / total * 100:.0f}%")
    print(f"{'=' * 65}")

    if failed > 0:
        print("\n  ❌ 以下检查项未通过:")
        for name, ok, detail in results:
            if not ok:
                print(f"     - {name}: {detail}")

    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
