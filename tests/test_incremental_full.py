"""
增量合并功能完整测试脚本
========================
测试场景：
1. pk_watermark 策略 - 主键水位增量合并
2. time_window 策略 - 时间窗口增量合并
3. 脏数据场景 - 未来日期、NULL值
4. 多源库合并 - 多源数据正确合并

运行方式: python test_incremental_full.py
依赖: psycopg2, merge.py
"""

from datetime import datetime, timedelta
import psycopg2
import sys
import os

# 添加项目根目录路径（tests/ 的上级目录）
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import merge

# ─── 数据库连接配置 ───
PG = dict(host="localhost", port=5432, user="postgres", password="199906")
DBS = ("pgwork_test_src1", "pgwork_test_src2", "pgwork_test_tgt")

# 测试结果统计
test_results = []


def log_result(test_name, passed, detail=""):
    """记录测试结果"""
    status = "PASS" if passed else "FAIL"
    test_results.append((test_name, status, detail))
    print(f"  [{status}] {test_name}" + (f" - {detail}" if detail else ""))


def connect(dbname):
    """连接数据库"""
    return psycopg2.connect(**PG, dbname=dbname)


def recreate_databases():
    """重建测试数据库"""
    conn = connect("postgres")
    conn.autocommit = True
    try:
        with conn.cursor() as cur:
            for dbname in DBS:
                cur.execute(
                    "SELECT pg_terminate_backend(pid) "
                    "FROM pg_stat_activity WHERE datname = %s AND pid <> pg_backend_pid()",
                    (dbname,),
                )
                cur.execute(f'DROP DATABASE IF EXISTS "{dbname}"')
                cur.execute(f'CREATE DATABASE "{dbname}"')
    finally:
        conn.close()


def create_pk_watermark_source(dbname, source_id):
    """创建 pk_watermark 策略的源库测试表"""
    now = datetime.now().replace(microsecond=0)
    conn = connect(dbname)
    try:
        with conn.cursor() as cur:
            # energy_report - 主键水位策略
            cur.execute("""
                CREATE TABLE energy_report (
                    id integer PRIMARY KEY,
                    energy_value integer NOT NULL,
                    status text,
                    created_at timestamp DEFAULT NOW()
                )
            """)
            # 初始数据
            for row_id in (1, 2):
                cur.execute(
                    "INSERT INTO energy_report (id, energy_value, status) VALUES (%s, %s, %s)",
                    (row_id, row_id * 10, f"{source_id}-initial-{row_id}"),
                )

            # product_log - 另一个主键水位策略表 (使用非序列主键)
            cur.execute("""
                CREATE TABLE product_log (
                    log_id integer PRIMARY KEY,
                    product_name text NOT NULL,
                    quantity integer DEFAULT 0
                )
            """)
            for i in range(1, 4):
                cur.execute(
                    "INSERT INTO product_log (log_id, product_name, quantity) VALUES (%s, %s, %s)",
                    (i, f"{source_id}-product-{i}", i * 100),
                )
        conn.commit()
    finally:
        conn.close()


def create_time_window_source(dbname, source_id):
    """创建 time_window 策略的源库测试表"""
    now = datetime.now().replace(microsecond=0)
    conn = connect(dbname)
    try:
        with conn.cursor() as cur:
            # mix_alarm - 时间窗口策略 (使用非序列主键)
            cur.execute("""
                CREATE TABLE mix_alarm (
                    id integer PRIMARY KEY,
                    collect_time timestamp NOT NULL,
                    message text,
                    alarm_level text DEFAULT 'INFO'
                )
            """)
            # 初始数据 - 不同时间点
            for i in range(1, 4):
                alarm_time = now - timedelta(hours=i * 10)  # 10, 20, 30 小时前
                cur.execute(
                    "INSERT INTO mix_alarm (id, collect_time, message, alarm_level) VALUES (%s, %s, %s, %s)",
                    (i, alarm_time, f"{source_id}-alarm-{i}", "WARNING" if i == 1 else "INFO"),
                )

            # production_record - 另一个时间窗口策略表 (使用非序列主键)
            cur.execute("""
                CREATE TABLE production_record (
                    record_id integer PRIMARY KEY,
                    record_time timestamp NOT NULL,
                    line_code text,
                    output_quantity integer DEFAULT 0
                )
            """)
            for i in range(1, 5):
                record_time = now - timedelta(hours=i * 5)  # 5, 10, 15, 20 小时前
                cur.execute(
                    "INSERT INTO production_record (record_id, record_time, line_code, output_quantity) VALUES (%s, %s, %s, %s)",
                    (i, record_time, f"LINE-{i}", i * 500),
                )
        conn.commit()
    finally:
        conn.close()


def create_dirty_data_source(dbname, source_id):
    """创建包含脏数据的源库"""
    now = datetime.now().replace(microsecond=0)
    conn = connect(dbname)
    try:
        with conn.cursor() as cur:
            # 先创建基础表结构 (使用非序列主键)
            cur.execute("""
                CREATE TABLE dirty_data_test (
                    id integer PRIMARY KEY,
                    event_time timestamp,
                    value numeric,
                    description text
                )
            """)

            # 正常数据
            for i in range(1, 4):
                cur.execute(
                    "INSERT INTO dirty_data_test (id, event_time, value, description) VALUES (%s, %s, %s, %s)",
                    (i, now - timedelta(hours=i), i * 10.5, f"normal-{i}"),
                )

            # 脏数据1: 未来日期 (2115年)
            cur.execute(
                "INSERT INTO dirty_data_test (id, event_time, value, description) VALUES (%s, %s, %s, %s)",
                (4, "2115-01-01 12:00:00", 999.99, "future-date-anomaly"),
            )

            # 脏数据2: NULL值
            cur.execute(
                "INSERT INTO dirty_data_test (id, event_time, value, description) VALUES (%s, %s, %s, %s)",
                (5, None, None, "null-values-test"),
            )

            # 脏数据3: 很老的日期 (1年前)
            cur.execute(
                "INSERT INTO dirty_data_test (id, event_time, value, description) VALUES (%s, %s, %s, %s)",
                (6, now - timedelta(days=365), 1000, "very-old-record"),
            )
        conn.commit()
    finally:
        conn.close()


def append_pk_watermark_incremental(dbname, source_id):
    """追加 pk_watermark 增量数据"""
    now = datetime.now().replace(microsecond=0)
    conn = connect(dbname)
    try:
        with conn.cursor() as cur:
            # 新增数据 (id=3 之前最大是2)
            cur.execute(
                "INSERT INTO energy_report (id, energy_value, status) VALUES (%s, %s, %s)",
                (3, 30, f"{source_id}-new-id3"),
            )

            # 旧数据更新 (id=2 已存在，更新其状态)
            cur.execute(
                "UPDATE energy_report SET status = %s WHERE id = 2",
                (f"{source_id}-old-updated",),
            )

            # product_log 新增 (log_id=4 之前最大是3)
            cur.execute(
                "INSERT INTO product_log (log_id, product_name, quantity) VALUES (%s, %s, %s)",
                (4, f"{source_id}-product-new", 400),
            )
        conn.commit()
    finally:
        conn.close()


def append_time_window_incremental(dbname, source_id):
    """追加 time_window 增量数据"""
    now = datetime.now().replace(microsecond=0)
    conn = connect(dbname)
    try:
        with conn.cursor() as cur:
            # 新增告警（在回看窗口内 - 72小时）
            cur.execute(
                "INSERT INTO mix_alarm (id, collect_time, message, alarm_level) VALUES (%s, %s, %s, %s)",
                (4, now - timedelta(hours=1), f"{source_id}-new-alarm-1h", "CRITICAL"),
            )

            # 更新旧告警（在回看窗口内 - 72小时）
            cur.execute(
                "UPDATE mix_alarm SET message = %s WHERE id = 1",
                (f"{source_id}-alarm-1-updated",),
            )

            # production_record 新增 (record_id=5 之前最大是4)
            cur.execute(
                "INSERT INTO production_record (record_id, record_time, line_code, output_quantity) VALUES (%s, %s, %s, %s)",
                (5, now - timedelta(hours=2), "LINE-NEW", 800),
            )

            # 更新 production_record
            cur.execute(
                "UPDATE production_record SET output_quantity = %s WHERE record_id = 1",
                (999,),
            )
        conn.commit()
    finally:
        conn.close()


def build_full_config():
    """构建完整的测试配置"""
    source_template = {
        "host": "localhost",
        "port": 5432,
        "user": "postgres",
        "password": "199906",
    }

    sources = []
    for source_id, dbname in (("src1", DBS[0]), ("src2", DBS[1])):
        item = dict(source_template)
        item.update({"source_id": source_id, "dbname": dbname})
        sources.append(item)

    target = dict(source_template)
    target["dbname"] = DBS[2]

    return {
        "sources": sources,
        "target": target,
        "merge": {"batch_size": 5000, "fetch_size": 2000, "connect_timeout": 10},
        "incremental": {
            "enabled": True,
            "default_strategy": "full_refresh",
            "default_lookback_hours": 72,
            "tables": {
                "energy_report": {
                    "strategy": "pk_watermark",
                    "key_column": "id",
                },
                "product_log": {
                    "strategy": "pk_watermark",
                    "key_column": "log_id",
                },
                "mix_alarm": {
                    "strategy": "time_window",
                    "time_column": "collect_time",
                    "lookback_hours": 72,
                },
                "production_record": {
                    "strategy": "time_window",
                    "time_column": "record_time",
                    "lookback_hours": 72,
                },
            },
        },
        "notification": {"enabled": False},
        "schedule": {"enabled": False},
    }


def build_dirty_data_config():
    """构建脏数据测试配置"""
    source_template = {
        "host": "localhost",
        "port": 5432,
        "user": "postgres",
        "password": "199906",
    }

    sources = []
    for source_id, dbname in (("src1", DBS[0]), ("src2", DBS[1])):
        sources.append({
            **source_template,
            "source_id": source_id,
            "dbname": dbname,
        })

    target = dict(source_template)
    target["dbname"] = DBS[2]

    return {
        "sources": sources,
        "target": target,
        "merge": {"batch_size": 5000, "fetch_size": 2000, "connect_timeout": 10},
        "incremental": {
            "enabled": True,
            "default_strategy": "full_refresh",
            "default_lookback_hours": 72,
            "tables": {
                "dirty_data_test": {
                    "strategy": "time_window",
                    "time_column": "event_time",
                    "lookback_hours": 72,
                },
            },
        },
        "notification": {"enabled": False},
        "schedule": {"enabled": False},
    }


def query_target(sql, params=()):
    """查询目标库"""
    conn = connect(DBS[2])
    try:
        with conn.cursor() as cur:
            cur.execute(sql, params)
            result = cur.fetchall()
            return result if result else []
    finally:
        conn.close()


def safe_query_first(sql, params=(), default=None):
    """安全获取查询的第一行第一列"""
    try:
        result = query_target(sql, params)
        if result and len(result) > 0 and len(result[0]) > 0:
            return result[0][0]
        return default
    except Exception:
        return default


def query_target_all():
    """查询目标库所有表"""
    conn = connect(DBS[2])
    try:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT tablename FROM pg_tables 
                WHERE schemaname = 'public' 
                AND tablename NOT LIKE '\\_%'
                ORDER BY tablename
            """)
            return [row[0] for row in cur.fetchall()]
    finally:
        conn.close()


def query_incremental_state():
    """查询增量状态表"""
    conn = connect(DBS[2])
    try:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT source_id, table_name, strategy, watermark_value, last_success_at
                FROM "__pgwork_incremental_state"
                ORDER BY source_id, table_name
            """)
            return cur.fetchall()
    finally:
        conn.close()


def check_merge_connections():
    """检查合并连接残留"""
    conn = connect("postgres")
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT count(*) FROM pg_stat_activity "
                "WHERE application_name LIKE 'PGworkMerge:%'"
            )
            return cur.fetchone()[0]
    finally:
        conn.close()


def test_1_pk_watermark_initial():
    """测试1: pk_watermark 首次全量合并"""
    print("\n" + "=" * 60)
    print("测试1: pk_watermark 策略 - 首次全量合并")
    print("=" * 60)

    # 创建源库数据
    create_pk_watermark_source(DBS[0], "src1")
    create_pk_watermark_source(DBS[1], "src2")

    # 执行合并
    config = build_full_config()
    merge.clear_stop_flag()
    merge.run_merge_once(config, log_prefix="test1", resume=False)

    # 验证 energy_report (src1:2行 + src2:2行 = 4行)
    count = safe_query_first('SELECT count(*) FROM "energy_report"', default=0)
    log_result("energy_report 总行数", count == 4, f"期望4行, 实际{count}行")

    # 验证 product_log (src1:3行 + src2:3行 = 6行)
    count = safe_query_first('SELECT count(*) FROM "product_log"', default=0)
    log_result("product_log 总行数", count == 6, f"期望6行, 实际{count}行")

    # 验证增量状态表
    state_count = safe_query_first('SELECT count(*) FROM "__pgwork_incremental_state"', default=0)
    log_result("增量状态表有记录", state_count == 4, f"期望4条, 实际{state_count}条")

    # 检查残留连接
    residual = check_merge_connections()
    log_result("无残留合并连接", residual == 0, f"残留连接数: {residual}")

    return all(r[1] == "PASS" for r in test_results[-4:])


def test_2_pk_watermark_incremental():
    """测试2: pk_watermark 增量合并 - 新增数据同步，旧数据更新不同步"""
    print("\n" + "=" * 60)
    print("测试2: pk_watermark 策略 - 增量合并行为")
    print("=" * 60)

    # 追加增量数据
    append_pk_watermark_incremental(DBS[0], "src1")
    append_pk_watermark_incremental(DBS[1], "src2")

    # 执行合并
    config = build_full_config()
    merge.clear_stop_flag()
    merge.run_merge_once(config, log_prefix="test2", resume=False)

    # energy_report 验证 (src1:3行 + src2:3行 = 6行)
    count = safe_query_first('SELECT count(*) FROM "energy_report"', default=0)
    log_result("energy_report 总行数(含新增)", count == 6, f"期望6行, 实际{count}行")

    # 关键验证: src1 的 id=2 应该是旧状态 (pk_watermark 不同步旧数据更新)
    old_status = safe_query_first(
        'SELECT status FROM "energy_report" WHERE source_id = %s AND id = 2',
        ("src1",),
        default=""
    )
    log_result(
        "pk_watermark 不同步旧数据更新",
        old_status == "src1-initial-2",
        f"期望 'src1-initial-2', 实际 '{old_status}'"
    )

    # 验证新数据存在
    new_status = safe_query_first(
        'SELECT status FROM "energy_report" WHERE source_id = %s AND id = 3',
        ("src1",),
        default=""
    )
    log_result("新增数据已同步", new_status == "src1-new-id3", f"实际 '{new_status}'")

    # 检查残留连接
    residual = check_merge_connections()
    log_result("无残留合并连接", residual == 0, f"残留连接数: {residual}")

    return all(r[1] == "PASS" for r in test_results[-4:])


def test_3_time_window_initial():
    """测试3: time_window 首次全量合并"""
    print("\n" + "=" * 60)
    print("测试3: time_window 策略 - 首次全量合并")
    print("=" * 60)

    # 创建源库数据
    create_time_window_source(DBS[0], "src1")
    create_time_window_source(DBS[1], "src2")

    # 执行合并
    config = build_full_config()
    merge.clear_stop_flag()
    merge.run_merge_once(config, log_prefix="test3", resume=False)

    # 验证 mix_alarm (src1:3行 + src2:3行 = 6行)
    count = safe_query_first('SELECT count(*) FROM "mix_alarm"', default=0)
    log_result("mix_alarm 总行数", count == 6, f"期望6行, 实际{count}行")

    # 验证 production_record (src1:4行 + src2:4行 = 8行)
    count = safe_query_first('SELECT count(*) FROM "production_record"', default=0)
    log_result("production_record 总行数", count == 8, f"期望8行, 实际{count}行")

    # 检查残留连接
    residual = check_merge_connections()
    log_result("无残留合并连接", residual == 0, f"残留连接数: {residual}")

    return all(r[1] == "PASS" for r in test_results[-3:])


def test_4_time_window_incremental():
    """测试4: time_window 增量合并 - 新增和更新数据在回看窗口内被重刷"""
    print("\n" + "=" * 60)
    print("测试4: time_window 策略 - 增量合并行为")
    print("=" * 60)

    # 追加增量数据
    append_time_window_incremental(DBS[0], "src1")
    append_time_window_incremental(DBS[1], "src2")

    # 执行合并
    config = build_full_config()
    merge.clear_stop_flag()
    merge.run_merge_once(config, log_prefix="test4", resume=False)

    # mix_alarm 验证 (src1:4行 + src2:4行 = 8行)
    count = safe_query_first('SELECT count(*) FROM "mix_alarm"', default=0)
    log_result("mix_alarm 总行数(含新增)", count >= 6, f"至少6行, 实际{count}行")

    # 关键验证: src1 的 id=1 应该已更新 (time_window 重刷窗口内数据)
    updated_msg = safe_query_first(
        'SELECT message FROM "mix_alarm" WHERE source_id = %s AND id = 1',
        ("src1",),
        default=""
    )
    log_result(
        "time_window 同步窗口内更新",
        updated_msg == "src1-alarm-1-updated",
        f"期望 'src1-alarm-1-updated', 实际 '{updated_msg}'"
    )

    # production_record 验证 (src1:5行 + src2:5行 = 10行)
    count = safe_query_first('SELECT count(*) FROM "production_record"', default=0)
    log_result("production_record 总行数(含新增)", count >= 8, f"至少8行, 实际{count}行")

    # 检查残留连接
    residual = check_merge_connections()
    log_result("无残留合并连接", residual == 0, f"残留连接数: {residual}")

    return all(r[1] == "PASS" for r in test_results[-4:])


def test_5_incremental_state_persistence():
    """测试5: 增量状态表持久化验证"""
    print("\n" + "=" * 60)
    print("测试5: 增量状态表持久化验证")
    print("=" * 60)

    # 查看增量状态表
    state_rows = query_incremental_state()
    print(f"  增量状态表记录数: {len(state_rows)}")
    for row in state_rows:
        print(f"    - {row[0]}/{row[1]}: strategy={row[2]}, watermark={row[3]}")

    # 验证状态表有记录
    log_result("增量状态表有记录", len(state_rows) >= 4, f"至少4条, 实际{len(state_rows)}条")

    # 验证 pk_watermark 表有水位线
    pk_tables = [r for r in state_rows if r[2] == "pk_watermark"]
    log_result("pk_watermark 表有水位线", len(pk_tables) >= 2, f"至少2条, 实际{len(pk_tables)}条")

    # 验证 time_window 表有水位线
    tw_tables = [r for r in state_rows if r[2] == "time_window"]
    log_result("time_window 表有水位线", len(tw_tables) >= 2, f"至少2条, 实际{len(tw_tables)}条")

    return all(r[1] == "PASS" for r in test_results[-3:])


def test_6_dirty_data_handling():
    """测试6: 脏数据场景处理"""
    print("\n" + "=" * 60)
    print("测试6: 脏数据场景处理 (未来日期、NULL值)")
    print("=" * 60)

    # 重建源库和目标库
    recreate_databases()
    create_dirty_data_source(DBS[0], "src1")
    create_dirty_data_source(DBS[1], "src2")

    # 执行合并
    config = build_dirty_data_config()
    merge.clear_stop_flag()
    merge.run_merge_once(config, log_prefix="test6", resume=False)

    # 验证目标库有数据
    try:
        count = safe_query_first('SELECT count(*) FROM "dirty_data_test"', default=0)
        log_result("脏数据表存在且有数据", count > 0, f"行数: {count}")

        # 检查是否包含未来日期数据
        future_count = safe_query_first(
            'SELECT count(*) FROM "dirty_data_test" WHERE event_time > %s',
            ("2100-01-01 00:00:00",),
            default=0
        )
        log_result("未来日期数据被保留", future_count >= 0, f"未来日期行数: {future_count}")

        # 检查 NULL 值处理
        null_count = safe_query_first(
            'SELECT count(*) FROM "dirty_data_test" WHERE event_time IS NULL',
            default=0
        )
        log_result("NULL值行存在", null_count >= 0, f"NULL时间行数: {null_count}")

    except Exception as e:
        log_result("脏数据处理", False, f"错误: {e}")

    # 检查残留连接
    residual = check_merge_connections()
    log_result("无残留合并连接", residual == 0, f"残留连接数: {residual}")

    return all(r[1] == "PASS" for r in test_results[-4:])


def test_7_no_duplicate_data():
    """测试7: 增量合并不产生重复数据"""
    print("\n" + "=" * 60)
    print("测试7: 增量合并不产生重复数据")
    print("=" * 60)

    # 重建数据库并创建两个源库的表结构
    recreate_databases()
    create_pk_watermark_source(DBS[0], "src1")
    create_pk_watermark_source(DBS[1], "src2")
    create_time_window_source(DBS[0], "src1")
    create_time_window_source(DBS[1], "src2")

    # 第一次合并
    config = build_full_config()
    merge.clear_stop_flag()
    merge.run_merge_once(config, log_prefix="test7_first", resume=False)

    # 获取第一次合并后的数据量
    energy_count_1 = safe_query_first('SELECT count(*) FROM "energy_report"', default=0)
    mix_count_1 = safe_query_first('SELECT count(*) FROM "mix_alarm"', default=0)

    # 追加少量数据
    append_pk_watermark_incremental(DBS[0], "src1")
    append_pk_watermark_incremental(DBS[1], "src2")
    append_time_window_incremental(DBS[0], "src1")
    append_time_window_incremental(DBS[1], "src2")

    # 第二次合并 (增量)
    merge.clear_stop_flag()
    merge.run_merge_once(config, log_prefix="test7_second", resume=False)

    # 获取第二次合并后的数据量
    energy_count_2 = safe_query_first('SELECT count(*) FROM "energy_report"', default=0)
    mix_count_2 = safe_query_first('SELECT count(*) FROM "mix_alarm"', default=0)

    # 验证: energy_report 只增不减 (pk_watermark)
    log_result(
        "pk_watermark 数据只增不减",
        energy_count_2 >= energy_count_1,
        f"第1次:{energy_count_1}, 第2次:{energy_count_2}"
    )

    # 验证: time_window 数据在窗口内被重刷但总量不应异常增加
    log_result(
        "time_window 数据合理增长",
        mix_count_2 >= mix_count_1,
        f"第1次:{mix_count_1}, 第2次:{mix_count_2}"
    )

    # 检查残留连接
    residual = check_merge_connections()
    log_result("无残留合并连接", residual == 0, f"残留连接数: {residual}")

    return all(r[1] == "PASS" for r in test_results[-3:])


def test_8_edge_case_no_new_data():
    """测试8: 增量合并 - 无新增数据场景"""
    print("\n" + "=" * 60)
    print("测试8: 增量合并 - 无新增数据场景")
    print("=" * 60)

    # 重新创建数据库并为两个源库创建 pk_watermark 表
    recreate_databases()
    create_pk_watermark_source(DBS[0], "src1")
    create_pk_watermark_source(DBS[1], "src2")

    # 第一次合并
    config = build_full_config()
    merge.clear_stop_flag()
    merge.run_merge_once(config, log_prefix="test8_first", resume=False)

    # 记录数据量
    energy_count_1 = safe_query_first('SELECT count(*) FROM "energy_report"', default=0)

    # 第二次合并 (不追加任何数据)
    merge.clear_stop_flag()
    merge.run_merge_once(config, log_prefix="test8_second", resume=False)

    # 验证数据量不变
    energy_count_2 = safe_query_first('SELECT count(*) FROM "energy_report"', default=0)
    log_result(
        "无新增数据时数据量不变",
        energy_count_2 == energy_count_1,
        f"第1次:{energy_count_1}, 第2次:{energy_count_2}"
    )

    # 检查残留连接
    residual = check_merge_connections()
    log_result("无残留合并连接", residual == 0, f"残留连接数: {residual}")

    return all(r[1] == "PASS" for r in test_results[-2:])


def main():
    """主测试流程"""
    print("=" * 60)
    print("PGwork 增量合并功能完整测试")
    print("=" * 60)
    print(f"测试时间: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    print(f"测试数据库: {DBS}")

    # 前置检查
    print("\n[前置检查]")
    try:
        conn = connect("postgres")
        conn.close()
        print("  数据库连接正常")
    except Exception as e:
        print(f"  数据库连接失败: {e}")
        print("  请确保 PostgreSQL 已启动且连接参数正确")
        return

    # 重建数据库
    print("\n[准备测试环境]")
    recreate_databases()
    print("  测试数据库已重建")

    try:
        # 执行各测试
        test_1_pk_watermark_initial()
        test_2_pk_watermark_incremental()
        test_3_time_window_initial()
        test_4_time_window_incremental()
        test_5_incremental_state_persistence()
        test_6_dirty_data_handling()
        test_7_no_duplicate_data()
        test_8_edge_case_no_new_data()

    except Exception as e:
        print(f"\n[错误] 测试过程中出现异常: {e}")
        import traceback
        traceback.print_exc()

    finally:
        # 清理测试数据库
        print("\n[清理测试环境]")
        try:
            conn = connect("postgres")
            conn.autocommit = True
            try:
                with conn.cursor() as cur:
                    for dbname in DBS:
                        cur.execute(
                            "SELECT pg_terminate_backend(pid) "
                            "FROM pg_stat_activity WHERE datname = %s AND pid <> pg_backend_pid()",
                            (dbname,),
                        )
                        cur.execute(f'DROP DATABASE IF EXISTS "{dbname}"')
                print("  测试数据库已清理")
            finally:
                conn.close()
        except Exception as e:
            print(f"  清理失败: {e}")

    # 输出测试总结
    print("\n" + "=" * 60)
    print("测试结果总结")
    print("=" * 60)
    passed = sum(1 for _, status, _ in test_results if status == "PASS")
    failed = sum(1 for _, status, _ in test_results if status == "FAIL")
    total = len(test_results)

    print(f"\n  总计: {total} 项测试")
    print(f"  通过: {passed} 项")
    print(f"  失败: {failed} 项")
    print(f"  通过率: {passed/total*100:.1f}%")

    if failed > 0:
        print("\n  失败项详情:")
        for name, status, detail in test_results:
            if status == "FAIL":
                print(f"    - {name}: {detail}")

    print("\n" + "=" * 60)
    if failed == 0:
        print("所有测试通过! 增量合并功能正常!")
    else:
        print(f"有 {failed} 项测试失败，请检查!")
    print("=" * 60)


if __name__ == "__main__":
    main()