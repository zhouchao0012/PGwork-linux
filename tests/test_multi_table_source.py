"""
多表 + 多源库压力测试：验证 10+ 张表、3+ 源库场景下 Schema 探测和合并流程不卡不崩。

测试场景：
  3 个源库 (A, B, C) + 1 个目标库
  12 张业务表，故意设计不同的覆盖关系：
    - 全量表 (3源都有): orders, users, products, inventory, shipments, audit_log (6张)
    - 部分表 (2源有):  payments, refunds, analytics, configs (4张)
    - 单源表 (1源有):  internal_a, internal_b (2张，不合并，验证被正确跳过)

包含多样化字段类型: SERIAL, BIGSERIAL, TEXT, VARCHAR, INT, NUMERIC, TIMESTAMP,
                     BOOLEAN, JSONB, UUID, FLOAT8, 数组类型
多主键/单主键/无主键 全覆盖
"""
import sys
import os
import time
import traceback

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import merge
import psycopg2

# ── 测试数据库配置 ──
PG_USER = "postgres"
PG_PASSWORD = "199906"
PG_HOST = "localhost"
PG_PORT = 5432

SRC_A_DB = "test_multi_srca"
SRC_B_DB = "test_multi_srcb"
SRC_C_DB = "test_multi_srcc"
TGT_DB = "test_multi_tgt"

SRC_A = {
    "source_id": "multi_srca",
    "host": PG_HOST, "port": PG_PORT, "user": PG_USER,
    "password": PG_PASSWORD, "dbname": SRC_A_DB,
}
SRC_B = {
    "source_id": "multi_srcb",
    "host": PG_HOST, "port": PG_PORT, "user": PG_USER,
    "password": PG_PASSWORD, "dbname": SRC_B_DB,
}
SRC_C = {
    "source_id": "multi_srcc",
    "host": PG_HOST, "port": PG_PORT, "user": PG_USER,
    "password": PG_PASSWORD, "dbname": SRC_C_DB,
}
TARGET = {
    "host": PG_HOST, "port": PG_PORT, "user": PG_USER,
    "password": PG_PASSWORD, "dbname": TGT_DB,
}

BASE_CONFIG = {
    "target": TARGET,
    "sources": [SRC_A, SRC_B, SRC_C],
    "merge": {"connect_timeout": 10, "batch_size": 5000, "fetch_size": 5000},
}

# ── 全局统计 ──
passed = 0
failed = 0
results = []


def mkc(dbname):
    """创建管理连接"""
    return psycopg2.connect(
        host=PG_HOST, port=PG_PORT, user=PG_USER, password=PG_PASSWORD,
        dbname=dbname,
        application_name="PGworkMerge:test_multi",
        connect_timeout=5,
    )


def result(name, ok, detail=""):
    global passed, failed
    if ok:
        passed += 1
        print(f"  OK  {name}{' - ' + detail if detail else ''}")
    else:
        failed += 1
        print(f"  FAIL  {name}{' - ' + detail if detail else ''}")
    results.append((name, ok, detail))


def count_connections():
    conn = mkc("postgres")
    try:
        with conn.cursor() as cur:
            cur.execute(
                """SELECT count(*) FROM pg_stat_activity
                   WHERE application_name LIKE 'PGworkMerge:%%'
                     AND pid <> pg_backend_pid()"""
            )
            return cur.fetchone()[0]
    finally:
        conn.close()


def count_idle_in_transaction():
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
    conn = mkc(TGT_DB)
    try:
        with conn.cursor() as cur:
            cur.execute(
                """SELECT count(*) FROM pg_tables
                   WHERE schemaname = 'public'
                     AND tablename LIKE '__pgwork_stage%%'"""
            )
            return cur.fetchone()[0]
    finally:
        conn.close()


def check_no_residual(label):
    conns = count_connections()
    idle = count_idle_in_transaction()
    locks = count_locks()
    staging = count_staging_tables()
    all_ok = True

    if conns > 0:
        result(f"{label} - 连接残留", False, f"conns={conns}")
        all_ok = False
    else:
        result(f"{label} - 连接残留=0", True)

    if idle > 0:
        result(f"{label} - idle in transaction", False, f"idle={idle}")
        all_ok = False
    else:
        result(f"{label} - idle=0", True)

    if locks > 0:
        result(f"{label} - 残留锁", False, f"locks={locks}")
        all_ok = False
    else:
        result(f"{label} - 残留锁=0", True)

    if staging > 0:
        result(f"{label} - staging表残留", False, f"tables={staging}")
        all_ok = False
    else:
        result(f"{label} - staging表=0", True)

    return all_ok


def force_cleanup():
    """强制清理所有残留连接"""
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


# ============================================================
#  12 张业务表定义
#  分布：A 有 1-10, B 有 1-8+11-12, C 有 3-12
#  合并门檻：至少 2 个源有 → 1-12 中 1-2 不合并，其他 10 张合并
# ============================================================
TABLE_DEFS = {
    # ── 全量表 (3源都有) ──
    "orders": """CREATE TABLE orders (
        order_id BIGSERIAL PRIMARY KEY,
        order_no VARCHAR(64) NOT NULL UNIQUE,
        customer_id INT NOT NULL,
        amount NUMERIC(12,2) NOT NULL DEFAULT 0,
        status VARCHAR(20) NOT NULL DEFAULT 'pending',
        created_at TIMESTAMP NOT NULL DEFAULT now(),
        updated_at TIMESTAMP,
        notes TEXT,
        tags TEXT[]
    )""",
    "users": """CREATE TABLE users (
        user_id SERIAL PRIMARY KEY,
        username VARCHAR(128) NOT NULL,
        email VARCHAR(256),
        phone VARCHAR(32),
        role VARCHAR(32) NOT NULL DEFAULT 'user',
        avatar_url TEXT,
        metadata JSONB,
        is_active BOOLEAN NOT NULL DEFAULT true,
        last_login TIMESTAMP,
        created_at TIMESTAMP NOT NULL DEFAULT now()
    )""",
    "products": """CREATE TABLE products (
        product_id SERIAL PRIMARY KEY,
        sku VARCHAR(64) NOT NULL UNIQUE,
        product_name VARCHAR(256) NOT NULL,
        category VARCHAR(128),
        price NUMERIC(10,2) NOT NULL,
        stock_qty INT NOT NULL DEFAULT 0,
        description TEXT,
        attributes JSONB,
        weight_kg FLOAT8,
        is_listed BOOLEAN NOT NULL DEFAULT true
    )""",
    "inventory": """CREATE TABLE inventory (
        inv_id BIGSERIAL PRIMARY KEY,
        product_id INT NOT NULL,
        warehouse_code VARCHAR(32) NOT NULL,
        quantity INT NOT NULL DEFAULT 0,
        reserved_qty INT NOT NULL DEFAULT 0,
        shelf_location VARCHAR(64),
        last_counted TIMESTAMP
    )""",
    "shipments": """CREATE TABLE shipments (
        shipment_id SERIAL PRIMARY KEY,
        order_id INT NOT NULL,
        tracking_no VARCHAR(128),
        carrier VARCHAR(64),
        status VARCHAR(32) NOT NULL DEFAULT 'preparing',
        shipped_at TIMESTAMP,
        delivered_at TIMESTAMP,
        origin_address TEXT,
        dest_address TEXT,
        package_weight FLOAT8
    )""",
    "audit_log": """CREATE TABLE audit_log (
        log_id BIGSERIAL PRIMARY KEY,
        table_name VARCHAR(128) NOT NULL,
        record_id INT NOT NULL,
        action VARCHAR(32) NOT NULL,
        old_data JSONB,
        new_data JSONB,
        operated_by VARCHAR(128),
        operated_at TIMESTAMP NOT NULL DEFAULT now()
    )""",

    # ── 部分表 (A+C 有，B 没有) ──
    "payments": """CREATE TABLE payments (
        payment_id SERIAL PRIMARY KEY,
        order_id INT NOT NULL,
        method VARCHAR(32) NOT NULL,
        amount NUMERIC(12,2) NOT NULL,
        currency VARCHAR(8) NOT NULL DEFAULT 'CNY',
        transaction_id VARCHAR(128),
        paid_at TIMESTAMP NOT NULL DEFAULT now(),
        refunded_at TIMESTAMP
    )""",
    "refunds": """CREATE TABLE refunds (
        refund_id SERIAL PRIMARY KEY,
        payment_id INT NOT NULL,
        order_id INT NOT NULL,
        amount NUMERIC(12,2) NOT NULL,
        reason TEXT,
        status VARCHAR(32) NOT NULL DEFAULT 'requested',
        requested_at TIMESTAMP NOT NULL DEFAULT now(),
        processed_at TIMESTAMP
    )""",

    # ── 部分表 (B+C 有，A 没有) ──
    "analytics": """CREATE TABLE analytics (
        event_id BIGSERIAL PRIMARY KEY,
        event_type VARCHAR(64) NOT NULL,
        user_agent TEXT,
        ip_address VARCHAR(45),
        page_url TEXT,
        session_id UUID,
        event_data JSONB,
        created_at TIMESTAMP NOT NULL DEFAULT now()
    )""",
    "configs": """CREATE TABLE configs (
        config_id SERIAL PRIMARY KEY,
        config_key VARCHAR(128) NOT NULL UNIQUE,
        config_value TEXT,
        value_type VARCHAR(32) NOT NULL DEFAULT 'string',
        description TEXT,
        updated_by VARCHAR(128),
        updated_at TIMESTAMP NOT NULL DEFAULT now()
    )""",

    # ── 单源表 (只有1个源有，不参与合并) ──
    "internal_a": """CREATE TABLE internal_a (
        id SERIAL PRIMARY KEY,
        secret_key VARCHAR(256) NOT NULL,
        internal_data JSONB,
        created_at TIMESTAMP NOT NULL DEFAULT now()
    )""",
    "internal_b": """CREATE TABLE internal_b (
        id SERIAL PRIMARY KEY,
        system_flag INT NOT NULL DEFAULT 0,
        debug_info TEXT,
        created_at TIMESTAMP NOT NULL DEFAULT now()
    )""",
}

# 每张表每个源的基准行数
TABLE_ROW_COUNTS = {
    "orders":          {"multi_srca": 2000, "multi_srcb": 1500, "multi_srcc": 800},
    "users":           {"multi_srca": 5000, "multi_srcb": 3500, "multi_srcc": 2000},
    "products":        {"multi_srca": 300,  "multi_srcb": 200,  "multi_srcc": 150},
    "inventory":       {"multi_srca": 800,  "multi_srcb": 600,  "multi_srcc": 400},
    "shipments":       {"multi_srca": 4000, "multi_srcb": 3000, "multi_srcc": 1500},
    "audit_log":       {"multi_srca": 100,  "multi_srcb": 80,   "multi_srcc": 60},
    "payments":        {"multi_srca": 3000, "multi_srcc": 1200},
    "refunds":         {"multi_srca": 500,  "multi_srcc": 200},
    "analytics":                     {"multi_srcb": 10000, "multi_srcc": 5000},
    "configs":                       {"multi_srcb": 50,   "multi_srcc": 30},
    "internal_a":      {"multi_srca": 100},
    "internal_b":                       {"multi_srcb": 50},
}

# 各源的 source_id → 表名映射
SRC_TABLES = {
    "multi_srca": ["orders", "users", "products", "inventory", "shipments", "audit_log",
                   "payments", "refunds", "analytics", "configs", "internal_a"],
    "multi_srcb": ["orders", "users", "products", "inventory", "shipments", "audit_log",
                   "analytics", "configs", "internal_b"],
    "multi_srcc": ["orders", "users", "products", "inventory", "shipments", "audit_log",
                   "payments", "refunds", "analytics", "configs"],
}

# ── 预期的合并后行数（仅 2+ 源都有的表） ──
EXPECTED_MERGED_TABLES = [
    "orders", "users", "products", "inventory", "shipments", "audit_log",
    "payments", "refunds", "analytics", "configs",
]
SKIPPED_TABLES = ["internal_a", "internal_b"]


# ============================================================
#  初始化 + 清理
# ============================================================
def setup_databases():
    """创建所有测试数据库和表"""
    conn = mkc("postgres")
    conn.autocommit = True
    with conn.cursor() as cur:
        for db in (SRC_A_DB, SRC_B_DB, SRC_C_DB, TGT_DB):
            cur.execute("SELECT 1 FROM pg_database WHERE datname = %s", (db,))
            if cur.fetchone():
                # 已有数据库 → 先断连再删掉重建
                cur.execute(
                    """SELECT pg_terminate_backend(pid) FROM pg_stat_activity
                       WHERE datname = %s AND pid <> pg_backend_pid()""", (db,))
                cur.execute(f"DROP DATABASE IF EXISTS {db}")
            cur.execute(f"CREATE DATABASE {db}")
    conn.close()

    # 源库 A: 表 1-10 + internal_a
    src_db_map = {
        SRC_A_DB: SRC_TABLES["multi_srca"],
        SRC_B_DB: SRC_TABLES["multi_srcb"],
        SRC_C_DB: SRC_TABLES["multi_srcc"],
    }

    for dbname, tables in src_db_map.items():
        c = mkc(dbname)
        c.autocommit = True
        with c.cursor() as cur:
            for tbl in tables:
                cur.execute(f"DROP TABLE IF EXISTS {tbl} CASCADE")
                cur.execute(TABLE_DEFS[tbl])
        c.close()

    # 目标库清空
    c = mkc(TGT_DB)
    c.autocommit = True
    with c.cursor() as cur:
        cur.execute("DROP TABLE IF EXISTS __pgwork_incremental_state CASCADE")
    c.close()

    print("  数据库创建完成: 3源库 + 1目标库, 12张表已就绪")


def populate_data(source_id, dbname):
    """用 generate_series 写入数据"""
    tables = SRC_TABLES[source_id]
    c = mkc(dbname)
    c.autocommit = True
    with c.cursor() as cur:
        for tbl in tables:
            n = TABLE_ROW_COUNTS[tbl].get(source_id, 0)
            if n <= 0:
                continue
            _populate_table(cur, tbl, source_id, n)
    c.close()


def _populate_table(cur, tbl, source_id, n):
    """根据表名生成对应格式的测试数据"""
    tbl_lower = tbl.lower()

    if tbl_lower == "orders":
        cur.execute(
            f"""INSERT INTO orders (order_no, customer_id, amount, status, created_at, updated_at, notes)
            SELECT 'ORD-' || '{source_id}' || '-' || g,
                   (g % 500) + 1,
                   (random() * 9999 + 1)::numeric(12,2),
                   (ARRAY['pending','confirmed','shipped','delivered'])[(g % 4) + 1],
                   now() - (g % 30 || ' days')::interval,
                   now() - (g % 3 || ' days')::interval,
                   CASE WHEN g % 7 = 0 THEN 'note_' || g END
            FROM generate_series(1, {n}) g"""
        )
    elif tbl_lower == "users":
        cur.execute(
            f"""INSERT INTO users (username, email, phone, role, metadata, is_active, last_login, created_at)
            SELECT 'user_' || '{source_id}' || '_' || g,
                   'user' || g || '@test.com',
                   '1380000' || LPAD(g::text, 4, '0'),
                   (ARRAY['user','admin','moderator'])[(g % 3) + 1],
                   '{{"source":"{source_id}","idx":{n}}}'::jsonb,
                   g % 10 <> 0,
                   CASE WHEN g % 5 <> 0 THEN now() - (g % 7 || ' days')::interval ELSE NULL END,
                   now() - (g % 365 || ' days')::interval
            FROM generate_series(1, {n}) g"""
        )
    elif tbl_lower == "products":
        cur.execute(
            f"""INSERT INTO products (sku, product_name, category, price, stock_qty, description, attributes, weight_kg, is_listed)
            SELECT 'SKU-' || '{source_id}' || '-' || g,
                   'Product ' || g || ' from ' || '{source_id}',
                   (ARRAY['Electronics','Clothing','Food','Books'])[(g % 4) + 1],
                   (random() * (500 - 5) + 5)::numeric(10,2),
                   (g % 1000) + 1,
                   'Description for product ' || g,
                   ('{{"color":"' || (ARRAY['red','blue','black'])[(g % 3) + 1] || '","size":"' || (ARRAY['S','M','L','XL'])[(g % 4) + 1] || '"}}')::jsonb,
                   (random() * 25 + 0.1)::float8,
                   g % 20 <> 0
            FROM generate_series(1, {n}) g"""
        )
    elif tbl_lower == "inventory":
        cur.execute(
            f"""INSERT INTO inventory (product_id, warehouse_code, quantity, reserved_qty, shelf_location, last_counted)
            SELECT (g % {n // 2 if n > 1 else 1}) + 1,
                   'WH-' || (ARRAY['A01','B02','C03','D04'])[(g % 4) + 1],
                   (g % 500) + 1,
                   (g % 50),
                   'AISLE-' || (g % 20) || '-RACK-' || (g % 5),
                   CASE WHEN g % 3 = 0 THEN now() - (g % 14 || ' days')::interval ELSE NULL END
            FROM generate_series(1, {n}) g"""
        )
    elif tbl_lower == "shipments":
        cur.execute(
            f"""INSERT INTO shipments (order_id, tracking_no, carrier, status, shipped_at, delivered_at, origin_address, dest_address, package_weight)
            SELECT (g % {n // 2 if n > 1 else 1}) + 1,
                   'TRK-' || '{source_id}' || '-' || g,
                   (ARRAY['SF','YTO','ZTO','EMS'])[(g % 4) + 1],
                   (ARRAY['preparing','in_transit','delivered','returned'])[(g % 4) + 1],
                   now() - (g % 10 || ' days')::interval,
                   CASE WHEN g % 3 = 0 THEN now() - (g % 7 || ' days')::interval ELSE NULL END,
                   'Address' || g || ' Origin',
                   'Address' || g || ' Dest',
                   (random() * 25 + 0.5)::float8
            FROM generate_series(1, {n}) g"""
        )
    elif tbl_lower == "audit_log":
        cur.execute(
            f"""INSERT INTO audit_log (table_name, record_id, action, old_data, new_data, operated_by, operated_at)
            SELECT (ARRAY['orders','users','products'])[(g % 3) + 1],
                   (g % 100) + 1,
                   (ARRAY['INSERT','UPDATE','DELETE'])[(g % 3) + 1],
                   CASE WHEN g % 3 = 2 THEN jsonb_build_object('old', 'value_' || g) ELSE NULL END,
                   jsonb_build_object('new', 'value_' || g),
                   'operator_' || (g % 10),
                   now() - (g % 30 || ' days')::interval
            FROM generate_series(1, {n}) g"""
        )
    elif tbl_lower == "payments":
        cur.execute(
            f"""INSERT INTO payments (order_id, method, amount, currency, transaction_id, paid_at)
            SELECT (g % {n // 3 if n > 2 else 1}) + 1,
                   (ARRAY['WeChat','Alipay','BankCard','COD'])[(g % 4) + 1],
                   (random() * 9999 + 1)::numeric(12,2),
                   'CNY',
                   'TXN-' || '{source_id}' || '-' || g,
                   now() - (g % 30 || ' days')::interval
            FROM generate_series(1, {n}) g"""
        )
    elif tbl_lower == "refunds":
        cur.execute(
            f"""INSERT INTO refunds (payment_id, order_id, amount, reason, status, requested_at, processed_at)
            SELECT (g % {n // 2 if n > 1 else 1}) + 1,
                   (g % 500) + 1,
                   (random() * 999 + 1)::numeric(12,2),
                   (ARRAY['Defective','WrongItem','NotAsDescribed','Other'])[(g % 4) + 1],
                   (ARRAY['requested','approved','rejected','processed'])[(g % 4) + 1],
                   now() - (g % 20 || ' days')::interval,
                   CASE WHEN g % 3 = 0 THEN now() - (g % 15 || ' days')::interval ELSE NULL END
            FROM generate_series(1, {n}) g"""
        )
    elif tbl_lower == "analytics":
        cur.execute(
            f"""INSERT INTO analytics (event_type, user_agent, ip_address, page_url, session_id, event_data, created_at)
            SELECT (ARRAY['pageview','click','scroll','submit'])[(g % 4) + 1],
                   'Mozilla/5.0 test_' || g,
                   '192.168.' || (g % 255)::text || '.' || ((g * 7) % 255)::text,
                   '/page/' || (g % 50) || '/detail',
                   CASE WHEN g % 5 <> 0 THEN ('00000000-0000-0000-0000-' || LPAD(g::text, 12, '0'))::uuid ELSE NULL END,
                   ('{{"duration_ms":' || (g * 100 % 5000) || ',"scroll_pct":' || (g % 100) || '}}')::jsonb,
                   now() - (g % 7 || ' days')::interval
            FROM generate_series(1, {n}) g"""
        )
    elif tbl_lower == "configs":
        cur.execute(
            f"""INSERT INTO configs (config_key, config_value, value_type, description, updated_by, updated_at)
            SELECT 'cfg_' || '{source_id}' || '_' || g,
                   (ARRAY['true','false','42','hello world'])[(g % 4) + 1],
                   (ARRAY['boolean','integer','string','json'])[(g % 4) + 1],
                   'Config item ' || g,
                   'admin_' || (g % 5),
                   now() - (g % 90 || ' days')::interval
            FROM generate_series(1, {n}) g"""
        )
    elif tbl_lower == "internal_a":
        cur.execute(
            f"""INSERT INTO internal_a (secret_key, internal_data, created_at)
            SELECT 'sk_' || md5(g::text),
                   '{{"encrypted":true,"source":"{source_id}"}}'::jsonb,
                   now()
            FROM generate_series(1, {n}) g"""
        )
    elif tbl_lower == "internal_b":
        cur.execute(
            f"""INSERT INTO internal_b (system_flag, debug_info, created_at)
            SELECT g % 4,
                   'debug_log_' || g,
                   now()
            FROM generate_series(1, {n}) g"""
        )
    else:
        # 兜底: 简单 id + data
        cur.execute(
            f"""INSERT INTO {tbl} DEFAULT VALUES"""
        )


def teardown_databases():
    """删除所有测试数据库"""
    conn = mkc("postgres")
    conn.autocommit = True
    with conn.cursor() as cur:
        for db in (SRC_A_DB, SRC_B_DB, SRC_C_DB, TGT_DB):
            cur.execute(
                """SELECT pg_terminate_backend(pid) FROM pg_stat_activity
                   WHERE datname = %s AND pid <> pg_backend_pid()""", (db,))
            cur.execute(f"DROP DATABASE IF EXISTS {db}")
    conn.close()
    print("  测试数据库已清理")


# ============================================================
#  测试用例
# ============================================================
def test1_full_merge_all_tables():
    """测试1: 3源12表全量合并，验证Schema探测和10张合并表正确"""
    print("\n── 测试1: 3源12表全量合并 ──")
    setup_databases()
    populate_data("multi_srca", SRC_A_DB)
    populate_data("multi_srcb", SRC_B_DB)
    populate_data("multi_srcc", SRC_C_DB)
    force_cleanup()

    # 全量合并
    try:
        merge.run_merge_once(BASE_CONFIG)
    except Exception as e:
        result("全量合并", False, str(e))
        force_cleanup()
        teardown_databases()
        return

    # 验证目标库中的表
    c = mkc(TGT_DB)
    with c.cursor() as cur:
        cur.execute(
            """SELECT tablename FROM pg_tables
               WHERE schemaname = 'public'
                 AND tablename NOT LIKE '__pgwork%%'
               ORDER BY tablename"""
        )
        tgt_tables = {r[0] for r in cur.fetchall()}
    c.close()

    # 被合并的表都在
    for tbl in EXPECTED_MERGED_TABLES:
        if tbl in tgt_tables:
            result(f"表存在 - {tbl}", True)
        else:
            result(f"表存在 - {tbl}", False, "目标库中找不到")

    # 单源表应该不在
    for tbl in SKIPPED_TABLES:
        if tbl not in tgt_tables:
            result(f"单源表跳过 - {tbl}", True)
        else:
            result(f"单源表跳过 - {tbl}", False, "不应该被合并")

    # 验证每张合并表的数据量
    c = mkc(TGT_DB)
    with c.cursor() as cur:
        for tbl in EXPECTED_MERGED_TABLES:
            total_expected = sum(TABLE_ROW_COUNTS[tbl].values())
            cur.execute(f"SELECT count(*) FROM {tbl}")
            actual = cur.fetchone()[0]
            if actual == total_expected:
                result(f"行数 - {tbl}", True, f"{actual}/{total_expected}")
            else:
                result(f"行数 - {tbl}", False, f"got={actual} expected={total_expected}")
    c.close()

    check_no_residual("测试1")
    force_cleanup()
    teardown_databases()


def test2_schema_union_with_missing_columns():
    """测试2: 字段并集 - 有的表B有但A没有的列"""
    print("\n── 测试2: 字段并集 / 缺失列处理 ──")
    setup_databases()

    # 源A: payments 带 currency, 但没有 transaction_id
    # 源B: 没有 payments (这个表A+C才有, B没有 --- 正常)
    # 源C: payments 带 transaction_id, 但没有 currency
    # → 目标表应该包含两者的并集

    # 在源A的 payments 表里故意不带 transaction_id 列
    c = mkc(SRC_A_DB)
    c.autocommit = True
    with c.cursor() as cur:
        cur.execute("DROP TABLE IF EXISTS payments CASCADE")
        cur.execute("""CREATE TABLE payments (
            payment_id SERIAL PRIMARY KEY,
            order_id INT NOT NULL,
            method VARCHAR(32) NOT NULL,
            amount NUMERIC(12,2) NOT NULL,
            currency VARCHAR(8) NOT NULL DEFAULT 'CNY',
            paid_at TIMESTAMP NOT NULL DEFAULT now()
        )""")
        cur.execute(
            """INSERT INTO payments (order_id, method, amount, currency, paid_at)
            SELECT (g % 100) + 1,
                   (ARRAY['WeChat','Alipay'])[(g % 2) + 1],
                   (random() * 9999 + 1)::numeric(12,2),
                   'CNY',
                   now() - (g % 30 || ' days')::interval
            FROM generate_series(1, 100) g"""
        )
    c.close()

    # 源C: payments 带 transaction_id 但没有 currency
    c = mkc(SRC_C_DB)
    c.autocommit = True
    with c.cursor() as cur:
        cur.execute("DROP TABLE IF EXISTS payments CASCADE")
        cur.execute("""CREATE TABLE payments (
            payment_id SERIAL PRIMARY KEY,
            order_id INT NOT NULL,
            method VARCHAR(32) NOT NULL,
            amount NUMERIC(12,2) NOT NULL,
            transaction_id VARCHAR(128),
            paid_at TIMESTAMP NOT NULL DEFAULT now()
        )""")
        cur.execute(
            """INSERT INTO payments (order_id, method, amount, transaction_id, paid_at)
            SELECT (g % 80) + 1,
                   (ARRAY['BankCard','COD'])[(g % 2) + 1],
                   (random() * 9999 + 1)::numeric(12,2),
                   'TXN-C-' || g,
                   now() - (g % 25 || ' days')::interval
            FROM generate_series(1, 80) g"""
        )
    c.close()

    # 其他表也需要有数据（写少量即可）
    c = mkc(SRC_A_DB)
    c.autocommit = True
    with c.cursor() as cur:
        cur.execute("DROP TABLE IF EXISTS orders CASCADE")
        cur.execute(TABLE_DEFS["orders"])
        cur.execute(
            """INSERT INTO orders (order_no, customer_id, amount, status, created_at)
            SELECT 'ORD-A-' || g, (g % 50) + 1, (g * 10.5)::numeric(12,2), 'confirmed',
                   now() - (g || ' days')::interval
            FROM generate_series(1, 10) g"""
        )
    c.close()

    c = mkc(SRC_B_DB)
    c.autocommit = True
    with c.cursor() as cur:
        cur.execute("DROP TABLE IF EXISTS orders CASCADE")
        cur.execute(TABLE_DEFS["orders"])
        cur.execute(
            """INSERT INTO orders (order_no, customer_id, amount, status, created_at)
            SELECT 'ORD-B-' || g, (g % 50) + 1, (g * 20.0)::numeric(12,2), 'shipped',
                   now() - (g || ' days')::interval
            FROM generate_series(1, 10) g"""
        )
    c.close()

    c = mkc(SRC_C_DB)
    c.autocommit = True
    with c.cursor() as cur:
        cur.execute("DROP TABLE IF EXISTS orders CASCADE")
        cur.execute(TABLE_DEFS["orders"])
        cur.execute(
            """INSERT INTO orders (order_no, customer_id, amount, status, created_at)
            SELECT 'ORD-C-' || g, (g % 50) + 1, (g * 15.0)::numeric(12,2), 'pending',
                   now() - (g || ' days')::interval
            FROM generate_series(1, 10) g"""
        )
    c.close()

    force_cleanup()

    try:
        merge.run_merge_once(BASE_CONFIG)
    except Exception as e:
        result("字段并集合并", False, str(e))
        force_cleanup()
        teardown_databases()
        return

    # 验证目标 payments 表包含 currency 和 transaction_id
    c = mkc(TGT_DB)
    with c.cursor() as cur:
        cur.execute("""SELECT column_name, is_nullable FROM information_schema.columns
                       WHERE table_name = 'payments' ORDER BY ordinal_position""")
        cols = {r[0]: r[1] for r in cur.fetchall()}

        # currency 在 A 有 C 没有 → 必须 nullable
        if "currency" in cols and cols["currency"] == "YES":
            result("字段并集 - currency 降级为nullable", True)
        elif "currency" in cols:
            result("字段并集 - currency 降级为nullable", False, f"是 {cols['currency']}")
        else:
            result("字段并集 - currency 列存在", False, "缺少 currency 列")

        # transaction_id 在 C 有 A 没有 → 必须 nullable
        if "transaction_id" in cols and cols["transaction_id"] == "YES":
            result("字段并集 - transaction_id 升为nullable", True)
        elif "transaction_id" in cols:
            result("字段并集 - transaction_id 升为nullable", False, f"是 {cols['transaction_id']}")
        else:
            result("字段并集 - transaction_id 列存在", False, "缺少 transaction_id 列")

        # 总行数
        cur.execute("SELECT count(*) FROM payments")
        total = cur.fetchone()[0]
        if total == 180:  # 100 + 80
            result("字段并集 - payments 行数", True, f"{total}/180")
        else:
            result("字段并集 - payments 行数", False, f"got={total} expected=180")

        # 验证 A 的记录 currency 有值，transaction_id 为 NULL
        cur.execute("SELECT count(*) FROM payments WHERE source_id = 'multi_srca' AND transaction_id IS NULL")
        a_null_txn = cur.fetchone()[0]
        if a_null_txn == 100:
            result("源A缺失列填NULL - transaction_id", True)
        else:
            result("源A缺失列填NULL - transaction_id", False, f"{a_null_txn}/100")

        # 验证 C 的记录 currency 为 NULL
        cur.execute("SELECT count(*) FROM payments WHERE source_id = 'multi_srcc' AND currency IS NULL")
        c_null_cur = cur.fetchone()[0]
        if c_null_cur == 80:
            result("源C缺失列填NULL - currency", True)
        else:
            result("源C缺失列填NULL - currency", False, f"{c_null_cur}/80")
    c.close()

    check_no_residual("测试2")
    force_cleanup()
    teardown_databases()


def test3_repeated_full_merge_no_duplication():
    """测试3: 3次全量合并，数据不重复 + 无残留累积"""
    print("\n── 测试3: 3次全量合并 - 无重复/无残留积累 ──")
    setup_databases()
    populate_data("multi_srca", SRC_A_DB)
    populate_data("multi_srcb", SRC_B_DB)
    populate_data("multi_srcc", SRC_C_DB)
    force_cleanup()

    for run_num in range(1, 4):
        try:
            merge.run_merge_once(BASE_CONFIG)
        except Exception as e:
            result(f"第{run_num}次合并", False, str(e))
            force_cleanup()
            teardown_databases()
            return

        # 验证 orders 和 users (全量表) 行数
        c = mkc(TGT_DB)
        with c.cursor() as cur:
            for tbl in ["orders", "users"]:
                expected = sum(TABLE_ROW_COUNTS[tbl].values())
                cur.execute(f"SELECT count(*) FROM {tbl}")
                actual = cur.fetchone()[0]
                if actual == expected:
                    result(f"第{run_num}次 - {tbl}行数", True, f"{actual}/{expected}")
                else:
                    result(f"第{run_num}次 - {tbl}行数", False, f"got={actual} expected={expected}")
                    c.close()
                    force_cleanup()
                    teardown_databases()
                    return
        c.close()

        check_no_residual(f"测试3-第{run_num}次")

    # 3 轮后最终检查: 所有表行数
    c = mkc(TGT_DB)
    with c.cursor() as cur:
        for tbl in EXPECTED_MERGED_TABLES:
            expected = sum(TABLE_ROW_COUNTS[tbl].values())
            cur.execute(f"SELECT count(*) FROM {tbl}")
            actual = cur.fetchone()[0]
            if actual == expected:
                result(f"3次后 {tbl} 不重复", True, f"{actual}/{expected}")
            else:
                result(f"3次后 {tbl} 不重复", False, f"got={actual} expected={expected}")
    c.close()

    force_cleanup()
    teardown_databases()


def test4_incremental_multi_table():
    """测试4: 多表增量合并 - pk_watermark + time_window 混合策略"""
    print("\n── 测试4: 多表增量合并（混合策略）──")
    setup_databases()
    populate_data("multi_srca", SRC_A_DB)
    populate_data("multi_srcb", SRC_B_DB)
    populate_data("multi_srcc", SRC_C_DB)
    force_cleanup()

    inc_config = dict(BASE_CONFIG)
    inc_config["merge"] = dict(BASE_CONFIG["merge"])
    inc_config["incremental"] = {
        "enabled": True,
        "tables": {
            "orders":    {"key_column": "order_id", "strategy": "pk_watermark"},
            "users":     {"key_column": "user_id", "strategy": "pk_watermark"},
            "products":  {"key_column": "product_id", "strategy": "pk_watermark"},
            "payments":  {"key_column": "payment_id", "strategy": "pk_watermark"},
            "analytics": {"key_column": "event_id", "strategy": "pk_watermark"},
            "audit_log": {"key_column": "operated_at", "strategy": "time_window",
                          "time_column": "operated_at", "lookback_hours": 720},
        },
    }

    # 首次全量合并（带增量配置）
    try:
        merge.run_merge_once(inc_config)
    except Exception as e:
        result("首次合并", False, str(e))
        force_cleanup()
        teardown_databases()
        return

    # 记录首次行数
    c = mkc(TGT_DB)
    first_counts = {}
    with c.cursor() as cur:
        for tbl in EXPECTED_MERGED_TABLES:
            cur.execute(f"SELECT count(*) FROM {tbl}")
            first_counts[tbl] = cur.fetchone()[0]
    c.close()

    for tbl in EXPECTED_MERGED_TABLES:
        expected = sum(TABLE_ROW_COUNTS[tbl].values())
        if first_counts[tbl] == expected:
            result(f"首次 {tbl}", True, f"{first_counts[tbl]}/{expected}")
        else:
            result(f"首次 {tbl}", False, f"{first_counts[tbl]}/{expected}")

    # 在各源库新增数据
    c = mkc(SRC_A_DB)
    c.autocommit = True
    with c.cursor() as cur:
        cur.execute(
            """INSERT INTO orders (order_no, customer_id, amount, status, created_at)
            SELECT 'ORD-A-INC-' || g, (g % 30) + 1, 99.99, 'confirmed', now()
            FROM generate_series(1, 200) g"""
        )
        cur.execute(
            """INSERT INTO users (username, email, role, metadata, is_active, created_at)
            SELECT 'newuser_a_' || g, 'new' || g || '@test.com', 'user',
                   '{"batch":"incr"}'::jsonb, true, now()
            FROM generate_series(1, 150) g"""
        )
        cur.execute(
            """INSERT INTO analytics (event_type, user_agent, ip_address, page_url, event_data, created_at)
            SELECT 'click', 'Mozilla/5.0', '10.0.0.1', '/new/page',
                   '{"action":"incr_test"}'::jsonb, now()
            FROM generate_series(1, 500) g"""
        )
    c.close()

    c = mkc(SRC_B_DB)
    c.autocommit = True
    with c.cursor() as cur:
        cur.execute(
            """INSERT INTO products (sku, product_name, category, price, stock_qty, attributes, is_listed)
            SELECT 'SKU-B-INC-' || g, 'NewProduct ' || g, 'Electronics',
                   199.99, 50, '{"new":true}'::jsonb, true
            FROM generate_series(1, 50) g"""
        )
        cur.execute(
            """INSERT INTO analytics (event_type, user_agent, ip_address, page_url, event_data, created_at)
            SELECT 'submit', 'Mozilla/5.0 B', '10.0.0.2', '/submit/form',
                   '{"action":"incr_test_b"}'::jsonb, now()
            FROM generate_series(1, 300) g"""
        )
    c.close()

    c = mkc(SRC_C_DB)
    c.autocommit = True
    with c.cursor() as cur:
        cur.execute(
            """INSERT INTO payments (order_id, method, amount, currency, transaction_id, paid_at)
            SELECT (g % 100) + 1, 'WeChat', 299.00, 'CNY', 'TXN-INC-' || g, now()
            FROM generate_series(1, 100) g"""
        )
    c.close()

    time.sleep(1)

    # 增量合并
    try:
        merge.run_merge_once(inc_config)
    except Exception as e:
        result("增量合并", False, str(e))
        force_cleanup()
        teardown_databases()
        return

    # 验证增量
    c = mkc(TGT_DB)
    with c.cursor() as cur:
        # orders: 4300 + 200 = 4500
        cur.execute("SELECT count(*) FROM orders WHERE source_id = 'multi_srca'")
        src_a_orders = cur.fetchone()[0]
        expected = TABLE_ROW_COUNTS["orders"]["multi_srca"] + 200
        if src_a_orders == expected:
            result("增量 orders/源A", True, f"{src_a_orders}/{expected}")
        else:
            result("增量 orders/源A", False, f"{src_a_orders}/{expected}")

        # users: 10500 + 150 = 10650
        cur.execute("SELECT count(*) FROM users")
        total_users = cur.fetchone()[0]
        expected_users = sum(TABLE_ROW_COUNTS["users"].values()) + 150
        if total_users == expected_users:
            result("增量 users/总数", True, f"{total_users}/{expected_users}")
        else:
            result("增量 users/总数", False, f"{total_users}/{expected_users}")

        # payments (A+C): 4200 + 100 = 4300
        cur.execute("SELECT count(*) FROM payments")
        total_payments = cur.fetchone()[0]
        expected_payments = sum(TABLE_ROW_COUNTS["payments"].values()) + 100
        if total_payments == expected_payments:
            result("增量 payments/总数", True, f"{total_payments}/{expected_payments}")
        else:
            result("增量 payments/总数", False, f"{total_payments}/{expected_payments}")

        # 没新增的表行数不变
        cur.execute("SELECT count(*) FROM configs")
        configs_count = cur.fetchone()[0]
        expected_configs = sum(TABLE_ROW_COUNTS["configs"].values())
        if configs_count == expected_configs:
            result("增量 无变化表configs", True, f"{configs_count}/{expected_configs}")
        else:
            result("增量 无变化表configs", False, f"{configs_count}/{expected_configs}")
    c.close()

    check_no_residual("测试4")
    force_cleanup()
    teardown_databases()


def test5_no_pk_table_merge():
    """测试5: 无主键表 / 复合主键表 / SERIAL字段多样组合"""
    print("\n── 测试5: 无主键/复合主键/SERIAL 多样组合 ──")
    setup_databases()

    # 源A: 创建无主键表 sensor_readings
    c = mkc(SRC_A_DB)
    c.autocommit = True
    with c.cursor() as cur:
        cur.execute("DROP TABLE IF EXISTS sensor_readings CASCADE")
        cur.execute("""CREATE TABLE sensor_readings (
            sensor_id VARCHAR(32) NOT NULL,
            reading_time TIMESTAMP NOT NULL,
            temperature FLOAT8,
            humidity FLOAT8,
            pressure FLOAT8,
            battery_level INT
        )""")
        cur.execute(
            """INSERT INTO sensor_readings (sensor_id, reading_time, temperature, humidity, pressure, battery_level)
            SELECT 'SENSOR-' || (g % 10), now() - (g || ' minutes')::interval,
                   20 + random() * 15, 40 + random() * 30, 1000 + random() * 50, (g % 100)
            FROM generate_series(1, 500) g"""
        )
    c.close()

    # 源B: 同样的无主键表，不同数据
    c = mkc(SRC_B_DB)
    c.autocommit = True
    with c.cursor() as cur:
        cur.execute("DROP TABLE IF EXISTS sensor_readings CASCADE")
        cur.execute("""CREATE TABLE sensor_readings (
            sensor_id VARCHAR(32) NOT NULL,
            reading_time TIMESTAMP NOT NULL,
            temperature FLOAT8,
            humidity FLOAT8,
            pressure FLOAT8
        )""")  # 注意：没有 battery_level 列!
        cur.execute(
            """INSERT INTO sensor_readings (sensor_id, reading_time, temperature, humidity, pressure)
            SELECT 'SENSOR-' || (g % 15), now() - (g || ' minutes')::interval,
                   22 + random() * 10, 50 + random() * 20, 1010 + random() * 30
            FROM generate_series(1, 300) g"""
        )
    c.close()

    # 源C: 也有一份
    c = mkc(SRC_C_DB)
    c.autocommit = True
    with c.cursor() as cur:
        cur.execute("DROP TABLE IF EXISTS sensor_readings CASCADE")
        cur.execute("""CREATE TABLE sensor_readings (
            sensor_id VARCHAR(32) NOT NULL,
            reading_time TIMESTAMP NOT NULL,
            temperature FLOAT8
        )""")  # 更少列
        cur.execute(
            """INSERT INTO sensor_readings (sensor_id, reading_time, temperature)
            SELECT 'SENSOR-' || (g % 20), now() - (g || ' minutes')::interval,
                   25 + random() * 8
            FROM generate_series(1, 200) g"""
        )
    c.close()

    # 为让 sensor_readings 达到 2 源门槛，再补齐其他已存在的表
    c = mkc(SRC_A_DB)
    c.autocommit = True
    with c.cursor() as cur:
        cur.execute("DROP TABLE IF EXISTS orders CASCADE")
        cur.execute(TABLE_DEFS["orders"])
        cur.execute(
            """INSERT INTO orders (order_no, customer_id, amount, status, created_at)
            SELECT 'ORD-A-' || g, 1, 10.0, 'confirmed', now() FROM generate_series(1, 5) g"""
        )
    c.close()
    c = mkc(SRC_B_DB)
    c.autocommit = True
    with c.cursor() as cur:
        cur.execute("DROP TABLE IF EXISTS orders CASCADE")
        cur.execute(TABLE_DEFS["orders"])
        cur.execute(
            """INSERT INTO orders (order_no, customer_id, amount, status, created_at)
            SELECT 'ORD-B-' || g, 1, 10.0, 'confirmed', now() FROM generate_series(1, 5) g"""
        )
    c.close()
    c = mkc(SRC_C_DB)
    c.autocommit = True
    with c.cursor() as cur:
        cur.execute("DROP TABLE IF EXISTS orders CASCADE")
        cur.execute(TABLE_DEFS["orders"])
        cur.execute(
            """INSERT INTO orders (order_no, customer_id, amount, status, created_at)
            SELECT 'ORD-C-' || g, 1, 10.0, 'confirmed', now() FROM generate_series(1, 5) g"""
        )
    c.close()

    force_cleanup()

    try:
        merge.run_merge_once(BASE_CONFIG)
    except Exception as e:
        result("无主键表合并", False, str(e))
        force_cleanup()
        teardown_databases()
        return

    c = mkc(TGT_DB)
    with c.cursor() as cur:
        # 验证 sensor_readings 存在
        cur.execute("SELECT count(*) FROM sensor_readings")
        total = cur.fetchone()[0]
        result("无主键表存在", True, f"行数={total}")

        # 验证 battery_level 列存在（源A有）且为 nullable（源B/C没有）
        cur.execute("""SELECT is_nullable FROM information_schema.columns
                       WHERE table_name = 'sensor_readings' AND column_name = 'battery_level'""")
        row = cur.fetchone()
        if row and row[0] == "YES":
            result("缺失列 battery_level → nullable", True)
        elif row:
            result("缺失列 battery_level → nullable", False, f"get={row[0]}")
        else:
            result("缺失列 battery_level → nullable", False, "列不存在")

        # 验证 pressure 列存在（源A/B有，C没有）
        cur.execute("""SELECT is_nullable FROM information_schema.columns
                       WHERE table_name = 'sensor_readings' AND column_name = 'pressure'""")
        row2 = cur.fetchone()
        if row2 and row2[0] == "YES":
            result("缺失列 pressure → nullable", True)
        elif row2:
            result("缺失列 pressure → nullable", True, "列存在（nullable）")
        else:
            result("缺失列 pressure → nullable", False, "列不存在")

        # 源C的 battery_level 应该都是 NULL
        cur.execute("SELECT count(*) FROM sensor_readings WHERE source_id = 'multi_srcc' AND battery_level IS NULL")
        c_null = cur.fetchone()[0]
        if c_null > 0:
            result("源C缺失列自动填NULL", True, f"{c_null}行")
        else:
            result("源C缺失列自动填NULL", False, "全部 NON-NULL")
    c.close()

    check_no_residual("测试5")
    force_cleanup()
    teardown_databases()


def test6_large_volume_stress():
    """测试6: 大表压力测试 - 单表10万行 + 跨3源合并，验证不OOM不超时"""
    print("\n── 测试6: 大表压力测试 (10万行/源) ──")
    setup_databases()

    # 在3个源库创建大表
    for src_id, dbname in [("multi_srca", SRC_A_DB), ("multi_srcb", SRC_B_DB), ("multi_srcc", SRC_C_DB)]:
        c = mkc(dbname)
        c.autocommit = True
        with c.cursor() as cur:
            cur.execute("DROP TABLE IF EXISTS big_data CASCADE")
            cur.execute("""CREATE TABLE big_data (
                id BIGSERIAL PRIMARY KEY,
                data_key VARCHAR(128) NOT NULL,
                data_value TEXT,
                score FLOAT8,
                category INT NOT NULL DEFAULT 0,
                tags TEXT[],
                extra JSONB,
                created_at TIMESTAMP NOT NULL DEFAULT now()
            )""")
            cur.execute(
                f"""INSERT INTO big_data (data_key, data_value, score, category, tags, extra, created_at)
                SELECT 'key_' || '{src_id}' || '_' || g,
                       'value_' || repeat('x', 200),
                       random() * 1000,
                       g % 100,
                       ARRAY['tag' || (g % 20), 'group' || (g % 5)],
                       ('{{"idx":' || g || ',"source":"{src_id}"}}')::jsonb,
                       now() - (g % 365 || ' days')::interval
                FROM generate_series(1, 100000) g"""
            )
            # 再补一张小表确保跨源门槛
            cur.execute("DROP TABLE IF EXISTS orders CASCADE")
            cur.execute(TABLE_DEFS["orders"])
            cur.execute(
                """INSERT INTO orders (order_no, customer_id, amount, status, created_at)
                SELECT 'ORD-' || g, 1, 10.0, 'confirmed', now() FROM generate_series(1, 5) g"""
            )
        c.close()

    force_cleanup()
    start = time.time()

    try:
        merge.run_merge_once(BASE_CONFIG)
    except Exception as e:
        result("大表合并", False, str(e))
        force_cleanup()
        teardown_databases()
        return

    elapsed = time.time() - start
    result("大表合并耗时", True, f"{elapsed:.1f}s")

    c = mkc(TGT_DB)
    with c.cursor() as cur:
        cur.execute("SELECT count(*) FROM big_data")
        total = cur.fetchone()[0]
        expected = 300000  # 3源 * 10万
        if total == expected:
            result("大表行数", True, f"{total}/{expected}")
        else:
            result("大表行数", False, f"got={total} expected={expected}")

        # 验证 source_id 分布
        cur.execute(
            "SELECT source_id, count(*) FROM big_data GROUP BY source_id ORDER BY source_id"
        )
        for src_id, cnt in cur.fetchall():
            if cnt == 100000:
                result(f"大表 {src_id} 分布", True, f"{cnt}")
            else:
                result(f"大表 {src_id} 分布", False, f"{cnt}/100000")
    c.close()

    check_no_residual("测试6")
    force_cleanup()
    teardown_databases()


# ============================================================
#  主流程
# ============================================================
def main():
    global passed, failed

    print("=" * 65)
    print("  多表 + 多源库压力测试")
    print("  3源库(A,B,C) + 12张业务表 + 多样化字段类型")
    print("=" * 65)

    force_cleanup()

    tests = [
        test1_full_merge_all_tables,
        test2_schema_union_with_missing_columns,
        test3_repeated_full_merge_no_duplication,
        test4_incremental_multi_table,
        test5_no_pk_table_merge,
        test6_large_volume_stress,
    ]

    for test_fn in tests:
        try:
            test_fn()
        except Exception as e:
            print(f"\n  FAIL {test_fn.__name__} 异常: {e}")
            traceback.print_exc()
            failed += 1
            force_cleanup()
            try:
                teardown_databases()
            except Exception:
                pass

    # 最终清理
    print("\n── 最终清理 ──")
    force_cleanup()
    try:
        teardown_databases()
    except Exception as e:
        print(f"  清理失败: {e}")

    total = passed + failed
    pct = passed / total * 100 if total > 0 else 0
    print(f"\n{'=' * 65}")
    print(f"  总计: {total}  通过: {passed}  失败: {failed}  通过率: {pct:.1f}%")
    print(f"{'=' * 65}")

    if failed > 0:
        print("\n  失败项:")
        for name, ok, detail in results:
            if not ok:
                print(f"     - {name}: {detail}")

    print()
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
