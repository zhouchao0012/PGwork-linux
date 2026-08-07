"""
增量合并测试 - 第二步：添加增量数据
====================================
在首次全量合并后运行，添加新数据以测试增量合并功能。

测试内容:
1. pk_watermark 策略: 新增数据 + 旧数据更新（验证旧更新不会被同步）
2. time_window 策略: 新增数据 + 窗口内旧数据更新（验证更新会被同步）

运行: python add_incremental_test_data.py
"""

import psycopg2
from datetime import datetime, timedelta
import random

PG_CONFIG = dict(host="localhost", port=5432, user="postgres", password="199906")
SOURCE_DBS = ["test_kill_src", "test_kill_src2"]
NEW_ROWS = 10  # 每个源库新增 10 行


def connect(dbname):
    return psycopg2.connect(**PG_CONFIG, dbname=dbname)


def get_max_id(dbname, table_name):
    """获取表中最大 id"""
    conn = connect(dbname)
    try:
        with conn.cursor() as cur:
            cur.execute(f'SELECT MAX(id) FROM "{table_name}"')
            max_id = cur.fetchone()[0] or 0
            return max_id
    finally:
        conn.close()


def add_pk_incremental_data(dbname):
    """
    为 pk_watermark 策略添加增量数据
    
    测试点:
    - 新增数据（id > 10000）: 应该被同步
    - 旧数据更新（id <= 10000）: 不应该被同步（pk_watermark 只增量不同步更新）
    """
    print(f"\n{'='*50}")
    print(f"处理 {dbname}/pk_incremental_test")
    print(f"{'='*50}")

    conn = connect(dbname)
    try:
        with conn.cursor() as cur:
            # 1. 获取当前最大 id
            cur.execute('SELECT MAX(id) FROM pk_incremental_test')
            max_id = cur.fetchone()[0] or 0
            print(f"  当前最大 id: {max_id}")

            # 2. 新增数据（应该被增量同步）
            new_values = []
            for i in range(1, NEW_ROWS + 1):
                new_id = max_id + i
                new_value = new_id * 10 + random.randint(-5, 5)
                new_status = 'new_data'  # 标记为新数据
                new_values.append((new_id, new_value, new_status))

            cur.executemany(
                'INSERT INTO pk_incremental_test (id, value, status) VALUES (%s, %s, %s)',
                new_values
            )
            print(f"  ✅ 新增 {NEW_ROWS} 行 (id: {max_id+1} ~ {max_id+NEW_ROWS})")
            print(f"     status='new_data' - 应该被增量同步")

            # 3. 更新旧数据（不应该被同步，用于验证 pk_watermark 特性）
            old_id = max_id - NEW_ROWS  # 选择一个旧记录
            if old_id > 0:
                cur.execute(
                    'UPDATE pk_incremental_test SET status = %s WHERE id = %s',
                    ('UPDATED_OLD_DATA', old_id)
                )
                print(f"  ⚠️  故意更新旧数据 id={old_id} 为 'UPDATED_OLD_DATA'")
                print(f"     pk_watermark 策略下，此更新不会被同步到目标库")

            conn.commit()

            # 4. 验证
            cur.execute('SELECT count(*) FROM pk_incremental_test')
            total = cur.fetchone()[0]
            cur.execute("SELECT count(*) FROM pk_incremental_test WHERE status = 'new_data'")
            new_count = cur.fetchone()[0]
            cur.execute("SELECT count(*) FROM pk_incremental_test WHERE status = 'UPDATED_OLD_DATA'")
            updated_count = cur.fetchone()[0]
            print(f"\n  验证:")
            print(f"    总行数: {total}")
            print(f"    新增数据 (status='new_data'): {new_count}")
            print(f"    旧数据更新 (status='UPDATED_OLD_DATA'): {updated_count}")

    finally:
        conn.close()


def add_time_incremental_data(dbname):
    """
    为 time_window 策略添加增量数据
    
    测试点:
    - 新增最近时间数据: 应该被同步
    - 更新窗口内旧数据: 应该被同步（time_window 会重刷窗口内数据）
    """
    print(f"\n{'='*50}")
    print(f"处理 {dbname}/time_incremental_test")
    print(f"{'='*50}")

    now = datetime.now()
    conn = connect(dbname)
    try:
        with conn.cursor() as cur:
            # 1. 获取当前最大 id
            cur.execute('SELECT MAX(id) FROM time_incremental_test')
            max_id = cur.fetchone()[0] or 0
            print(f"  当前最大 id: {max_id}")

            # 2. 新增最近时间的数据（应该被增量同步）
            new_values = []
            for i in range(1, NEW_ROWS + 1):
                new_id = max_id + i
                # 数据分布在最近 24 小时内（在 72 小时回看窗口内）
                event_time = now - timedelta(hours=random.uniform(0, 24))
                metric = round(random.uniform(100, 999), 2)
                desc = f"new-event-{new_id}"
                new_values.append((new_id, event_time, metric, desc))

            cur.executemany(
                'INSERT INTO time_incremental_test (id, event_time, metric_value, description) VALUES (%s, %s, %s, %s)',
                new_values
            )
            print(f"  ✅ 新增 {NEW_ROWS} 行 (id: {max_id+1} ~ {max_id+NEW_ROWS})")
            print(f"     时间: 最近 24 小时内 (在 72h 回看窗口内)")

            # 3. 更新窗口内旧数据（应该被同步，用于验证 time_window 特性）
            cur.execute("""
                SELECT id FROM time_incremental_test 
                WHERE event_time > NOW() - INTERVAL '72 hours'
                ORDER BY event_time DESC
                LIMIT 1
            """)
            row = cur.fetchone()
            if row:
                old_id = row[0]
                cur.execute(
                    'UPDATE time_incremental_test SET metric_value = %s, description = %s WHERE id = %s',
                    (999.99, 'UPDATED_IN_WINDOW', old_id)
                )
                print(f"  ✅ 更新窗口内旧数据 id={old_id} 为 'UPDATED_IN_WINDOW'")
                print(f"     time_window 策略下，此更新会被同步到目标库")

            conn.commit()

            # 4. 验证
            cur.execute('SELECT count(*) FROM time_incremental_test')
            total = cur.fetchone()[0]
            cur.execute("SELECT count(*) FROM time_incremental_test WHERE description LIKE 'new-event-%'")
            new_count = cur.fetchone()[0]
            cur.execute("SELECT count(*) FROM time_incremental_test WHERE description = 'UPDATED_IN_WINDOW'")
            updated_count = cur.fetchone()[0]
            print(f"\n  验证:")
            print(f"    总行数: {total}")
            print(f"    新增数据 (description LIKE 'new-event-%'): {new_count}")
            print(f"    窗口内更新 (description='UPDATED_IN_WINDOW'): {updated_count}")

    finally:
        conn.close()


def add_large_table_data(dbname):
    """
    为 large_table 添加一些数据
    """
    conn = connect(dbname)
    try:
        with conn.cursor() as cur:
            # 检查 large_table 是否存在
            cur.execute("""
                SELECT EXISTS (
                    SELECT FROM information_schema.tables 
                    WHERE table_name = 'large_table'
                )
            """)
            if not cur.fetchone()[0]:
                print(f"\n{dbname}/large_table: 不存在，跳过")
                return

            # 获取当前最大 id
            cur.execute('SELECT MAX(id) FROM large_table')
            max_id = cur.fetchone()[0] or 0
            print(f"\n{dbname}/large_table:")
            print(f"  当前最大 id: {max_id}")

            # 检查表结构
            cur.execute("""
                SELECT column_name FROM information_schema.columns 
                WHERE table_name = 'large_table'
                ORDER BY ordinal_position
            """)
            columns = [row[0] for row in cur.fetchall()]
            print(f"  字段: {columns}")

            # 插入新数据
            values = []
            for i in range(1, 6):  # 添加 5 行
                row_data = []
                for col in columns:
                    if col == 'id':
                        row_data.append(max_id + i)
                    elif col == 'time':
                        row_data.append(datetime.now() - timedelta(hours=random.uniform(0, 48)))
                    elif col == 'created_at':
                        row_data.append(datetime.now())
                    elif col == 'temperature':
                        row_data.append(round(random.uniform(20, 40), 2))
                    elif col == 'pressure':
                        row_data.append(round(random.uniform(0.8, 1.2), 4))
                    elif col == 'status':
                        row_data.append('NORMAL')
                    elif col == 'data':
                        row_data.append('{"source":"incremental-test"}')
                    else:
                        row_data.append(None)
                values.append(tuple(row_data))

            placeholders = ', '.join(['%s'] * len(columns))
            col_list = ', '.join(columns)
            cur.executemany(
                f'INSERT INTO large_table ({col_list}) VALUES ({placeholders})',
                values
            )
            conn.commit()
            print(f"  ✅ 新增 5 行 (id: {max_id+1} ~ {max_id+5})")

    finally:
        conn.close()


def print_verification_sql():
    """输出验证用的 SQL 语句"""
    print(f"\n{'='*60}")
    print("📋 验证 SQL 语句（在 DBeaver 或 pgAdmin 中执行）")
    print(f"{'='*60}")
    print("""
-- ============================================
-- 1. 验证 pk_watermark 增量合并
-- ============================================

-- 检查目标库 pk_incremental_test 表的新增数据是否同步
SELECT 
    source_id,
    status,
    COUNT(*) as cnt
FROM pk_incremental_test
GROUP BY source_id, status
ORDER BY source_id, status;

-- 预期结果:
-- src1: normal/active/pending/completed = 10000 行
-- src1: new_data = 10 行  ← 新增数据应被同步
-- src2: 同上
-- src1: UPDATED_OLD_DATA = 0 行 ← 旧更新不应被同步（pk_watermark 特性）


-- ============================================
-- 2. 验证 time_window 增量合并
-- ============================================

-- 检查目标库 time_incremental_test 表的数据
SELECT 
    source_id,
    description,
    COUNT(*) as cnt
FROM time_incremental_test
GROUP BY source_id, description
ORDER BY source_id, description
LIMIT 20;

-- 检查窗口内更新是否被同步
SELECT 
    id,
    source_id,
    event_time,
    metric_value,
    description
FROM time_incremental_test
WHERE description = 'UPDATED_IN_WINDOW';

-- 预期结果: 有 2 行（src1 和 src2 各 1 行）


-- ============================================
-- 3. 检查增量状态表
-- ============================================

SELECT 
    source_id,
    table_name,
    strategy,
    watermark_value,
    last_success_at
FROM __pgwork_incremental_state
WHERE table_name IN ('pk_incremental_test', 'time_incremental_test')
ORDER BY source_id, table_name;

-- 预期结果:
-- pk_incremental_test: watermark = 10010 (已同步到 id=10010)
-- time_incremental_test: watermark = 当前时间 (回看窗口起点)
""")


def main():
    print("=" * 60)
    print("PGwork 增量测试数据 - 第二步：添加增量数据")
    print("=" * 60)
    print(f"测试策略: pk_watermark + time_window")
    print(f"每个源库新增: {NEW_ROWS} 行")
    print()

    # 为每个源库添加数据
    for dbname in SOURCE_DBS:
        add_pk_incremental_data(dbname)
        add_time_incremental_data(dbname)
        add_large_table_data(dbname)

    # 输出验证 SQL
    print_verification_sql()

    print(f"\n{'='*60}")
    print("✅ 增量数据已添加！")
    print(f"{'='*60}")
    print("\n下一步:")
    print("1. 运行 PGworkMerge.exe")
    print("2. 点击 '开始合并'")
    print("3. 观察日志中的增量合并行为")
    print("4. 使用上面的 SQL 验证结果")


if __name__ == "__main__":
    main()