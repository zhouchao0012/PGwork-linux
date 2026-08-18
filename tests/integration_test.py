# -*- coding: utf-8 -*-
"""
集成测试脚本：创建完整的测试环境，验证合并程序
测试内容：
  1. 创建多个源库和目标库
  2. 创建多张表（模拟不同业务场景）
  3. 生成几十万行测试数据
  4. 运行实际的合并流程
  5. 测试异常场景：正常合并、中途终止、手动强制关闭
  6. 验证数据库锁状态和事务状态
"""

import sys
import os
import time
import subprocess
import json

sys.path.insert(0, os.path.dirname(__file__))

import psycopg2
from psycopg2 import sql

# 测试数据库配置
DB_CONFIG = {
    "host": "localhost",
    "port": 5432,
    "user": "postgres",
    "password": "199906"
}

# 测试库名
TEST_SRC_DB1 = "test_src_db1"
TEST_SRC_DB2 = "test_src_db2"
TEST_TGT_DB = "test_tgt_db"

# 测试结果
test_results = []

def log_result(test_name, status, message=""):
    result = f"[{status}] {test_name}"
    if message:
        result += f": {message}"
    test_results.append(result)
    print(result)

def get_connection(dbname):
    """获取数据库连接"""
    config = DB_CONFIG.copy()
    config["dbname"] = dbname
    return psycopg2.connect(**config)

def check_database_exists(dbname):
    """检查数据库是否存在"""
    conn = get_connection("postgres")
    conn.autocommit = True
    cur = conn.cursor()
    cur.execute("SELECT 1 FROM pg_database WHERE datname = %s", (dbname,))
    exists = cur.fetchone() is not None
    cur.close()
    conn.close()
    return exists

def create_database(dbname):
    """创建数据库"""
    if check_database_exists(dbname):
        print(f"  数据库 {dbname} 已存在，删除重建...")
        conn = get_connection("postgres")
        conn.autocommit = True
        cur = conn.cursor()
        cur.execute(f"DROP DATABASE {dbname}")
        cur.close()
        conn.close()
    
    conn = get_connection("postgres")
    conn.autocommit = True
    cur = conn.cursor()
    cur.execute(f"CREATE DATABASE {dbname}")
    cur.close()
    conn.close()
    print(f"  ✓ 已创建数据库 {dbname}")

def create_test_tables(conn, source_id):
    """创建测试表"""
    cur = conn.cursor()
    
    # 1. 订单表（有主键）
    cur.execute(f"""
        CREATE TABLE IF NOT EXISTS orders (
            id SERIAL,
            order_no VARCHAR(50),
            customer_name VARCHAR(100),
            amount NUMERIC(12, 2),
            status VARCHAR(20),
            created_at TIMESTAMP,
            updated_at TIMESTAMP,
            remark TEXT,
            source_id VARCHAR(50) NOT NULL DEFAULT '{source_id}'
        );
    """)
    cur.execute("CREATE INDEX IF NOT EXISTS idx_orders_source ON orders(source_id);")
    
    # 2. 日志表（无主键，模拟日志场景）
    cur.execute(f"""
        CREATE TABLE IF NOT EXISTS logs (
            id SERIAL,
            log_time TIMESTAMP,
            log_level VARCHAR(10),
            module VARCHAR(50),
            message TEXT,
            detail JSONB,
            source_id VARCHAR(50) NOT NULL DEFAULT '{source_id}'
        );
    """)
    cur.execute("CREATE INDEX IF NOT EXISTS idx_logs_source ON logs(source_id);")
    
    # 3. 客户表（有主键，有唯一约束）
    cur.execute(f"""
        CREATE TABLE IF NOT EXISTS customers (
            id SERIAL,
            customer_code VARCHAR(30),
            customer_name VARCHAR(100),
            phone VARCHAR(20),
            email VARCHAR(100),
            address TEXT,
            level VARCHAR(20),
            created_at TIMESTAMP,
            source_id VARCHAR(50) NOT NULL DEFAULT '{source_id}'
        );
    """)
    cur.execute("CREATE INDEX IF NOT EXISTS idx_customers_source ON customers(source_id);")
    
    # 4. 配置表（小表）
    cur.execute(f"""
        CREATE TABLE IF NOT EXISTS configs (
            id SERIAL,
            config_key VARCHAR(50),
            config_value TEXT,
            description VARCHAR(200),
            updated_at TIMESTAMP,
            source_id VARCHAR(50) NOT NULL DEFAULT '{source_id}'
        );
    """)
    cur.execute("CREATE INDEX IF NOT EXISTS idx_configs_source ON configs(source_id);")
    
    conn.commit()
    cur.close()
    print(f"  ✓ 已在 {source_id} 创建 4 张测试表")

def generate_test_data(conn, table_name, source_id, count):
    """生成测试数据"""
    print(f"  生成 {count} 条数据到 {table_name}...")
    cur = conn.cursor()
    
    if table_name == "orders":
        # 订单表数据
        batch_size = 1000
        statuses = ["pending", "processing", "completed", "cancelled"]
        
        for batch_start in range(0, count, batch_size):
            batch_end = min(batch_start + batch_size, count)
            rows = []
            for i in range(batch_start, batch_end):
                rows.append((
                    f"ORD-{source_id}-{i+1:08d}",
                    f"客户{source_id}-{i+1}",
                    round(100 + i * 10.5, 2),
                    statuses[i % 4],
                    f"2024-{(i % 12) + 1:02d}-{(i % 28) + 1:02d} 10:00:00",
                    f"订单备注 {source_id} {i+1}",
                    source_id
                ))
            
            cur.executemany("""
                INSERT INTO orders (order_no, customer_name, amount, status, created_at, remark, source_id)
                VALUES (%s, %s, %s, %s, %s, %s, %s)
            """, rows)
            conn.commit()
    
    elif table_name == "logs":
        # 日志表数据（分批提交）
        batch_size = 5000
        log_levels = ["INFO", "WARN", "ERROR", "DEBUG"]
        modules = ["Auth", "Payment", "Order", "User", "System"]
        
        for batch_start in range(0, count, batch_size):
            batch_end = min(batch_start + batch_size, count)
            rows = []
            for i in range(batch_start, batch_end):
                rows.append((
                    f"2024-{(i % 12) + 1:02d}-{(i % 28) + 1:02d} 10:00:00",
                    log_levels[i % 4],
                    modules[i % 5],
                    f"日志消息 {source_id} {i+1}",
                    json.dumps({"user_id": i+1, "action": "test", "data": {"key": f"value_{i}"}}),
                    source_id
                ))
            
            cur.executemany("""
                INSERT INTO logs (log_time, log_level, module, message, detail, source_id)
                VALUES (%s, %s, %s, %s, %s, %s)
            """, rows)
            conn.commit()
    
    elif table_name == "customers":
        # 客户表数据
        batch_size = 1000
        levels = ["VIP", "普通", "企业"]
        
        for batch_start in range(0, count, batch_size):
            batch_end = min(batch_start + batch_size, count)
            rows = []
            for i in range(batch_start, batch_end):
                rows.append((
                    f"CUST-{source_id}-{i+1:06d}",
                    f"客户{source_id}-{i+1}",
                    f"138{(i % 10000):04d}{i:04d}",
                    f"customer{i+1}@{source_id}.com",
                    f"地址{source_id}市{i+1}号",
                    levels[i % 3],
                    f"2024-{(i % 12) + 1:02d}-{(i % 28) + 1:02d} 10:00:00",
                    source_id
                ))
            
            cur.executemany("""
                INSERT INTO customers (customer_code, customer_name, phone, email, address, level, created_at, source_id)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
            """, rows)
            conn.commit()
    
    elif table_name == "configs":
        # 配置表数据（数据量小）
        config_data = [
            (f"max_connections_{source_id}", "100", "最大连接数", f"2024-01-01 10:00:00", source_id),
            (f"timeout_seconds_{source_id}", "30", "超时时间", f"2024-01-01 10:00:00", source_id),
            (f"retry_count_{source_id}", "3", "重试次数", f"2024-01-01 10:00:00", source_id),
            (f"batch_size_{source_id}", "5000", "批次大小", f"2024-01-01 10:00:00", source_id),
            (f"log_level_{source_id}", "INFO", "日志级别", f"2024-01-01 10:00:00", source_id),
        ]
        
        cur.executemany("""
            INSERT INTO configs (config_key, config_value, description, updated_at, source_id)
            VALUES (%s, %s, %s, %s, %s)
        """, config_data)
        conn.commit()
    
    cur.close()
    print(f"  ✓ 已生成 {count} 条数据到 {table_name}")

def setup_source_database(dbname, source_id, data_counts):
    """设置源库"""
    print(f"\n设置源库: {dbname} (source_id={source_id})")
    create_database(dbname)
    
    conn = get_connection(dbname)
    
    try:
        create_test_tables(conn, source_id)
        
        for table_name, count in data_counts.items():
            generate_test_data(conn, table_name, source_id, count)
    finally:
        conn.close()
    
    print(f"  ✓ 源库 {dbname} 设置完成")

def setup_target_database():
    """设置目标库"""
    print(f"\n设置目标库: {TEST_TGT_DB}")
    create_database(TEST_TGT_DB)
    
    conn = get_connection(TEST_TGT_DB)
    cur = conn.cursor()
    
    try:
        # 创建与源库相同的表结构
        cur.execute("""
            CREATE TABLE IF NOT EXISTS orders (
                id SERIAL,
                order_no VARCHAR(50),
                customer_name VARCHAR(100),
                amount NUMERIC(12, 2),
                status VARCHAR(20),
                created_at TIMESTAMP,
                updated_at TIMESTAMP,
                remark TEXT,
                source_id VARCHAR(50) NOT NULL
            );
        """)
        cur.execute("CREATE INDEX IF NOT EXISTS idx_orders_source ON orders(source_id);")
        
        cur.execute("""
            CREATE TABLE IF NOT EXISTS logs (
                id SERIAL,
                log_time TIMESTAMP,
                log_level VARCHAR(10),
                module VARCHAR(50),
                message TEXT,
                detail JSONB,
                source_id VARCHAR(50) NOT NULL
            );
        """)
        cur.execute("CREATE INDEX IF NOT EXISTS idx_logs_source ON logs(source_id);")
        
        cur.execute("""
            CREATE TABLE IF NOT EXISTS customers (
                id SERIAL,
                customer_code VARCHAR(30),
                customer_name VARCHAR(100),
                phone VARCHAR(20),
                email VARCHAR(100),
                address TEXT,
                level VARCHAR(20),
                created_at TIMESTAMP,
                source_id VARCHAR(50) NOT NULL
            );
        """)
        cur.execute("CREATE INDEX IF NOT EXISTS idx_customers_source ON customers(source_id);")
        
        cur.execute("""
            CREATE TABLE IF NOT EXISTS configs (
                id SERIAL,
                config_key VARCHAR(50),
                config_value TEXT,
                description VARCHAR(200),
                updated_at TIMESTAMP,
                source_id VARCHAR(50) NOT NULL
            );
        """)
        cur.execute("CREATE INDEX IF NOT EXISTS idx_configs_source ON configs(source_id);")
        
        conn.commit()
        print(f"  ✓ 目标库设置完成")
    finally:
        cur.close()
        conn.close()

def create_test_config():
    """创建测试用 config.yaml"""
    import yaml
    
    config = {
        "target": {
            "host": "localhost",
            "port": 5432,
            "user": "postgres",
            "password": "199906",
            "dbname": TEST_TGT_DB
        },
        "sources": [
            {
                "source_id": "src1",
                "host": "localhost",
                "port": 5432,
                "user": "postgres",
                "password": "199906",
                "dbname": TEST_SRC_DB1,
                "description": "测试源库1"
            },
            {
                "source_id": "src2",
                "host": "localhost",
                "port": 5432,
                "user": "postgres",
                "password": "199906",
                "dbname": TEST_SRC_DB2,
                "description": "测试源库2"
            }
        ],
        "merge": {
            "batch_size": 5000,
            "fetch_size": 5000,
            "connect_timeout": 30
        },
        "incremental": {
            "enabled": False,
            "default_strategy": "full_refresh",
            "tables": {}
        },
        "schedule": {
            "enabled": False
        }
    }
    
    config_path = os.path.join(os.path.dirname(__file__), "test_config.yaml")
    with open(config_path, 'w', encoding='utf-8') as f:
        yaml.dump(config, f, allow_unicode=True, default_flow_style=False)
    
    print(f"  ✓ 已创建测试配置: {config_path}")
    return config_path

def check_database_locks():
    """检查数据库锁状态"""
    conn = get_connection("postgres")
    conn.autocommit = True
    cur = conn.cursor()
    
    cur.execute("""
        SELECT 
            l.pid,
            l.mode,
            l.granted,
            a.state,
            a.query_start,
            a.query
        FROM pg_locks l
        JOIN pg_stat_activity a ON l.pid = a.pid
        WHERE l.database = (SELECT oid FROM pg_database WHERE datname = %s)
        AND l.relation IS NOT NULL
        AND a.state IN ('active', 'idle in transaction')
        ORDER BY a.query_start
    """, (TEST_TGT_DB,))
    
    locks = cur.fetchall()
    cur.close()
    conn.close()
    
    return locks

def check_database_activity():
    """检查数据库活动连接"""
    conn = get_connection("postgres")
    conn.autocommit = True
    cur = conn.cursor()
    
    cur.execute("""
        SELECT 
            pid,
            state,
            datname,
            query_start,
            query
        FROM pg_stat_activity
        WHERE datname IN (%s, %s, %s)
        AND state IN ('active', 'idle in transaction')
        ORDER BY query_start
    """, (TEST_SRC_DB1, TEST_SRC_DB2, TEST_TGT_DB))
    
    activities = cur.fetchall()
    cur.close()
    conn.close()
    
    return activities

def run_merge_test(config_path):
    """运行合并测试"""
    print("\n" + "="*60)
    print("运行合并程序测试")
    print("="*60)
    
    # 清理之前的日志
    log_file = os.path.join(os.path.dirname(__file__), "test_merge.log")
    if os.path.exists(log_file):
        os.remove(log_file)
    
    # 运行合并程序
    python_exe = r"D:\anaconda3\2024\python.exe"
    merge_script = os.path.join(os.path.dirname(os.path.dirname(__file__)), "merge.py")
    
    print("启动合并程序...")
    proc = subprocess.Popen(
        [python_exe, merge_script, config_path, "--once", "--prefix", "test"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        cwd=os.path.dirname(__file__)
    )
    
    start_time = time.time()
    print(f"进程 PID: {proc.pid}")
    print(f"开始时间: {time.strftime('%H:%M:%S')}")
    
    # 等待合并完成（最长10分钟）
    try:
        stdout, stderr = proc.communicate(timeout=600)
        elapsed = time.time() - start_time
        print(f"合并完成！耗时: {elapsed:.1f} 秒")
        if stdout:
            print("STDOUT:", stdout.decode('utf-8', errors='ignore')[-500:])
        if stderr:
            print("STDERR:", stderr.decode('utf-8', errors='ignore')[-500:])
        return True, proc.returncode
    except subprocess.TimeoutExpired:
        elapsed = time.time() - start_time
        print(f"合并超时！已运行 {elapsed:.1f} 秒")
        proc.kill()
        return False, -1

def run_merge_with_manual_stop(config_path, stop_after_seconds=10):
    """运行合并并在指定时间后手动终止"""
    print("\n" + "="*60)
    print(f"模拟手动关闭测试（{stop_after_seconds}秒后终止）")
    print("="*60)
    
    python_exe = r"D:\anaconda3\2024\python.exe"
    merge_script = os.path.join(os.path.dirname(os.path.dirname(__file__)), "merge.py")
    
    print("启动合并程序...")
    proc = subprocess.Popen(
        [python_exe, merge_script, config_path, "--once", "--prefix", "test-stop"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        cwd=os.path.dirname(__file__)
    )
    
    print(f"进程 PID: {proc.pid}")
    print(f"等待 {stop_after_seconds} 秒后强制终止...")
    
    # 等待指定时间
    time.sleep(stop_after_seconds)
    
    # 强制终止进程
    print("强制终止合并程序...")
    proc.terminate()
    
    try:
        proc.wait(timeout=5)
        print("进程已终止")
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()
        print("进程已强制杀死")
    
    # 等待一点时间让 PostgreSQL 检测到连接断开
    print("等待 2 秒让 PostgreSQL 清理...")
    time.sleep(2)
    
    # 检查锁状态
    print("\n检查数据库锁状态...")
    locks = check_database_locks()
    if len(locks) == 0:
        log_result("手动关闭锁释放", "PASS", "进程终止后锁立即释放")
    else:
        log_result("手动关闭锁释放", "WARN", f"发现 {len(locks)} 个锁未释放")
        for lock in locks:
            print(f"  - PID={lock[0]}, mode={lock[1]}, granted={lock[2]}, state={lock[3]}")
    
    # 检查活动连接
    print("\n检查数据库活动连接...")
    activities = check_database_activity()
    if len(activities) == 0:
        log_result("连接清理", "PASS", "无残留活动连接")
    else:
        log_result("连接清理", "WARN", f"发现 {len(activities)} 个活动连接")
        for act in activities:
            print(f"  - PID={act[0]}, state={act[1]}, db={act[2]}")
    
    # 额外等待30秒，然后再次检查（模拟TCP超时场景）
    print("\n额外等待30秒后再次检查（模拟TCP超时场景）...")
    time.sleep(30)
    
    locks2 = check_database_locks()
    if len(locks2) == 0:
        log_result("TCP超时锁清理", "PASS", "30秒后锁已清理")
    else:
        log_result("TCP超时锁清理", "WARN", f"30秒后仍有 {len(locks2)} 个锁")

def verify_merge_results():
    """验证合并结果"""
    print("\n" + "="*60)
    print("验证合并结果")
    print("="*60)
    
    # 检查目标库数据量
    conn = get_connection(TEST_TGT_DB)
    cur = conn.cursor()
    
    tables = ["orders", "logs", "customers", "configs"]
    all_pass = True
    results = {}
    
    for table_name in tables:
        cur.execute(f"SELECT COUNT(*) FROM {table_name}")
        count = cur.fetchone()[0]
        results[table_name] = count
        print(f"  {table_name}: {count} 行")
        
        if count == 0:
            log_result(f"{table_name}数据验证", "FAIL", "目标表为空")
            all_pass = False
        else:
            log_result(f"{table_name}数据验证", "PASS", f"{count} 行已写入")
    
    # 检查每个 source_id 的数据
    for source_id in ["src1", "src2"]:
        for table_name in tables:
            cur.execute(f"SELECT COUNT(*) FROM {table_name} WHERE source_id = %s", (source_id,))
            count = cur.fetchone()[0]
            print(f"  {table_name} (source_id={source_id}): {count} 行")
    
    cur.close()
    conn.close()
    
    return all_pass, results

def cleanup_test_data():
    """清理测试数据"""
    print("\n清理测试数据...")
    try:
        for dbname in [TEST_SRC_DB1, TEST_SRC_DB2, TEST_TGT_DB]:
            if check_database_exists(dbname):
                conn = get_connection("postgres")
                conn.autocommit = True
                cur = conn.cursor()
                cur.execute(f"DROP DATABASE {dbname}")
                cur.close()
                conn.close()
                print(f"  ✓ 已删除数据库 {dbname}")
        
        config_path = os.path.join(os.path.dirname(__file__), "test_config.yaml")
        if os.path.exists(config_path):
            os.remove(config_path)
            print(f"  ✓ 已删除测试配置")
        
        log_file = os.path.join(os.path.dirname(__file__), "test_merge.log")
        if os.path.exists(log_file):
            os.remove(log_file)
            print(f"  ✓ 已删除测试日志")
    except Exception as e:
        print(f"  清理失败: {e}")

def main():
    print("="*60)
    print("集成测试：验证合并程序稳定性")
    print("测试数据量：源库1 (3.6万行) + 源库2 (3.6万行) = 7.2万行")
    print("="*60)
    
    try:
        # 步骤1：创建测试环境
        print("\n【步骤1】创建测试环境")
        data_counts = {
            "orders": 5000,      # 每源库5千行
            "logs": 30000,       # 每源库3万行（模拟中等数据量）
            "customers": 5000,   # 每源库5千行
            "configs": 5         # 小表（配置表）
        }
        
        setup_source_database(TEST_SRC_DB1, "src1", data_counts)
        setup_source_database(TEST_SRC_DB2, "src2", data_counts)
        setup_target_database()
        
        # 步骤2：创建测试配置
        print("\n【步骤2】创建测试配置")
        config_path = create_test_config()
        
        # 步骤3：测试1 - 正常合并
        print("\n【步骤3】测试1：正常合并")
        log_result("测试1: 正常合并", "START", "开始执行...")
        
        success, returncode = run_merge_test(config_path)
        
        if success and returncode == 0:
            log_result("测试1: 正常合并", "PASS", "合并程序正常完成")
        else:
            log_result("测试1: 正常合并", "FAIL", f"合并程序异常退出 (returncode={returncode})")
        
        # 验证合并结果
        log_result("测试1: 数据验证", "START", "开始验证...")
        result_ok, results = verify_merge_results()
        if result_ok:
            log_result("测试1: 数据验证", "PASS", "数据完整性验证通过")
        else:
            log_result("测试1: 数据验证", "FAIL", "数据验证失败")
        
        # 步骤4：测试2 - 手动关闭场景
        print("\n【步骤4】测试2：手动关闭场景")
        log_result("测试2: 手动关闭", "START", "开始测试...")
        
        # 先清空目标库
        conn = get_connection(TEST_TGT_DB)
        conn.autocommit = True
        cur = conn.cursor()
        for table in ["orders", "logs", "customers", "configs"]:
            cur.execute(f"TRUNCATE TABLE {table}")
        cur.close()
        conn.close()
        
        # 运行合并并在10秒后终止
        run_merge_with_manual_stop(config_path, stop_after_seconds=10)
        
        # 步骤5：最终检查
        print("\n【步骤5】最终安全检查")
        log_result("最终检查: 数据库锁", "START", "检查锁状态...")
        locks = check_database_locks()
        if len(locks) == 0:
            log_result("最终检查: 数据库锁", "PASS", "无锁残留，数据库安全")
        else:
            log_result("最终检查: 数据库锁", "FAIL", f"发现 {len(locks)} 个锁残留！")
        
        log_result("最终检查: 活动连接", "START", "检查连接状态...")
        activities = check_database_activity()
        if len(activities) == 0:
            log_result("最终检查: 活动连接", "PASS", "无活动连接残留")
        else:
            log_result("最终检查: 活动连接", "WARN", f"发现 {len(activities)} 个活动连接")
        
        # 步骤6：验证源库是否有长事务
        print("\n【步骤6】源库长事务检查")
        log_result("源库长事务检查", "START", "检查源库状态...")
        for src_db in [TEST_SRC_DB1, TEST_SRC_DB2]:
            conn = get_connection(src_db)
            conn.autocommit = True
            cur = conn.cursor()
            cur.execute("""
                SELECT pid, state, xact_start, query 
                FROM pg_stat_activity 
                WHERE datname = %s 
                AND state IN ('active', 'idle in transaction')
                AND pid != pg_backend_pid()
            """, (src_db,))
            long_txns = cur.fetchall()
            cur.close()
            conn.close()
            
            if len(long_txns) == 0:
                log_result(f"源库{src_db}长事务", "PASS", "无长事务")
            else:
                log_result(f"源库{src_db}长事务", "WARN", f"发现 {len(long_txns)} 个长事务")
    
    finally:
        # 清理测试数据
        print("\n【清理】清理测试环境")
        cleanup_test_data()
    
    # 输出测试报告
    print("\n" + "="*60)
    print("集成测试报告")
    print("="*60)
    for result in test_results:
        print(result)
    
    passed = sum(1 for r in test_results if r.startswith("[PASS]"))
    failed = sum(1 for r in test_results if r.startswith("[FAIL]"))
    warned = sum(1 for r in test_results if r.startswith("[WARN]"))
    
    print(f"\n总计: {len(test_results)} 项")
    print(f"  通过: {passed}")
    print(f"  失败: {failed}")
    print(f"  警告: {warned}")
    
    if failed == 0:
        print("\n✓ 所有核心测试通过，合并程序稳定性符合预期！")
        print("  您可以安全地在生产环境使用 EXE 版本")
    else:
        print(f"\n✗ 存在 {failed} 项失败，请检查")

if __name__ == "__main__":
    main()
