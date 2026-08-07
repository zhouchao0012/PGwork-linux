"""
增量合并测试 - 添加第二轮增量数据
====================================
在首次全量合并后运行，添加更多数据以测试增量合并功能。

测试内容:
1. pk_watermark 策略: 新增数据 + 旧数据更新
2. time_window 策略: 新增数据 + 窗口内旧数据更新

运行: python add_incremental_data_round2.py
"""

import psycopg2
from datetime import datetime, timedelta
import random

PG_CONFIG = dict(host="localhost", port=5432, user="postgres", password="199906")
SOURCE_DBS = ["test_kill_src", "test_kill_src2"]
NEW_ROWS = 15  # 每个源库新增 15 行


def connect(dbname):
    return psycopg2.connect(**PG_CONFIG, dbname=dbname)


def get_max_id(dbname, table_name):
    conn = connect(dbname)
    try:
        with conn.cursor() as cur:
            cur.execute(f'SELECT MAX(id) FROM "{table_name}"')
            max_id = cur.fetchone()[0] or 0
            return max_id
    finally:
        conn.close()


def add_pk_incremental_data(dbname):
    """为 pk_watermark 策略添加更多增量数据"""
    print(f"\n{'='*50}")
    print(f"处理 {dbname}/pk_incremental_test")
    print(f"{'='*50}")

    conn = connect(dbname)
    try:
        with conn.cursor() as cur:
            cur.execute('SELECT MAX(id) FROM pk_incremental_test')
            max_id = cur.fetchone()[0] or 0
            print(f"  当前最大 id: {max_id}")

            # 1. 新增数据（应该被增量同步）
            new_values = []
            for i in range(1, NEW_ROWS + 1):
                new_id = max_id + i
                new_value = new_id * 10 + random.randint(-10, 10)
                new_status = 'ROUND2_NEW'  # 标记为第二轮新数据
                new_values.append((new_id, new_value, new_status))

            cur.executemany(
                'INSERT INTO pk_incremental_test (id, value, status) VALUES (%s, %s, %s)',
                new_values
            )
            print(f"  ✅ 新增 {NEW_ROWS} 行 (id: {max_id+1} ~ {max_id+NEW_ROWS})")
            print(f"     status='ROUND2_NEW' - 应该被增量同步")

            # 2. 更新旧数据（不应该被同步，用于验证 pk_watermark 特性）
            # 选择一个在水位线之后的记录进行更新
            update_id = max_id + NEW_ROWS + 50  # 选择一个未来的 id
            if update_id <= max_id:
                update_id = max_id - 50  # 回退方案
            
            cur.execute(
                'SELECT id FROM pk_incremental_test WHERE id > %s ORDER BY id DESC LIMIT 1',
                (max_id - NEW_ROWS - 20,)
            )
            row = cur.fetchone()
            if row:
                update_id = row[0]
                cur.execute(
                    'UPDATE pk_incremental_test SET status = %s WHERE id = %s',
                    ('ROUND2_UPDATED_OLD', update_id)
                )
                print(f"  ⚠️  故意更新旧数据 id={update_id} 为 'ROUND2_UPDATED_OLD'")
                print(f"     pk_watermark 策略下，此更新不会被同步到目标库")

            # 3. 更新最近新增的数据（应该被同步！因为在水位线之后）
            if max_id >= NEW_ROWS + 10:
                recent_id = max_id - 5  # 最近的一条数据
                cur.execute(
                    'UPDATE pk_incremental_test SET status = %s WHERE id = %s',
                    ('ROUND2_UPDATED_NEW', recent_id)
                )
                print(f"  ℹ️  更新最近数据 id={recent_id} 为 'ROUND2_UPDATED_NEW'")
                print(f"     pk_watermark 策略下，此更新也不会被同步（因为是更新不是新增）")

            conn.commit()

            # 4. 验证
            cur.execute('SELECT count(*) FROM pk_incremental_test')
            total = cur.fetchone()[0]
            cur.execute("SELECT count(*) FROM pk_incremental_test WHERE status = 'ROUND2_NEW'")
            new_count = cur.fetchone()[0]
            cur.execute("SELECT count(*) FROM pk_incremental_test WHERE status = 'ROUND2_UPDATED_OLD'")
            updated_count = cur.fetchone()[0]
            
            print(f"\n  验证:")
            print(f"    总行数: {total}")
            print(f"    第二轮新增 (status='ROUND2_NEW'): {new_count}")
            print(f"    旧数据更新 (status='ROUND2_UPDATED_OLD'): {updated_count}")

    finally:
        conn.close()


def add_time_incremental_data(dbname):
    """为 time_window 策略添加更多增量数据"""
    print(f"\n{'='*50}")
    print(f"处理 {dbname}/time_incremental_test")
    print(f"{'='*50}")

    now = datetime.now()
    conn = connect(dbname)
    try:
        with conn.cursor() as cur:
            cur.execute('SELECT MAX(id) FROM time_incremental_test')
            max_id = cur.fetchone()[0] or 0
            print(f"  当前最大 id: {max_id}")

            # 1. 新增最近时间的数据（应该被增量同步）
            new_values = []
            for i in range(1, NEW_ROWS + 1):
                new_id = max_id + i
                event_time = now - timedelta(hours=random.uniform(0, 48))  # 最近 48 小时
                metric = round(random.uniform(100, 999), 2)
                desc = f"round2-new-event-{new_id}"
                new_values.append((new_id, event_time, metric, desc))

            cur.executemany(
                'INSERT INTO time_incremental_test (id, event_time, metric_value, description) VALUES (%s, %s, %s, %s)',
                new_values
            )
            print(f"  ✅ 新增 {NEW_ROWS} 行 (id: {max_id+1} ~ {max_id+NEW_ROWS})")
            print(f"     时间: 最近 48 小时内 (在 72h 回看窗口内)")
            print(f"     description='round2-new-event-*' - 应该被增量同步")

            # 2. 更新窗口内旧数据（应该被同步）
            cur.execute("""
                SELECT id FROM time_incremental_test 
                WHERE event_time > NOW() - INTERVAL '72 hours'
                ORDER BY event_time DESC
                LIMIT 3
            """)
            rows = cur.fetchall()
            for idx, row in enumerate(rows):
                old_id = row[0]
                new_metric = 888.88 + idx
                new_desc = f'ROUND2_UPDATED_IN_WINDOW_{idx}'
                cur.execute(
                    'UPDATE time_incremental_test SET metric_value = %s, description = %s WHERE id = %s',
                    (new_metric, new_desc, old_id)
                )
                print(f"  ✅ 更新窗口内数据 id={old_id} 为 '{new_desc}' (metric={new_metric})")
            
            print(f"     time_window 策略下，这些更新会被同步到目标库")

            # 3. 添加一条"未来"日期的数据（测试脏数据处理）
            future_id = max_id + NEW_ROWS + 1
            future_time = now + timedelta(hours=random.uniform(1, 24))  # 未来 1-24 小时
            cur.execute(
                'INSERT INTO time_incremental_test (id, event_time, metric_value, description) VALUES (%s, %s, %s, %s)',
                (future_id, future_time, 9999.99, 'FUTURE_EVENT_ROUND2')
            )
            print(f"  ℹ️  添加未来日期数据 id={future_id} (时间: {future_time})")
            print(f"     用于测试脏数据处理，应该被正确同步")

            conn.commit()

            # 4. 验证
            cur.execute('SELECT count(*) FROM time_incremental_test')
            total = cur.fetchone()[0]
            cur.execute("SELECT count(*) FROM time_incremental_test WHERE description LIKE 'round2-new-event-%'")
            new_count = cur.fetchone()[0]
            cur.execute("SELECT count(*) FROM time_incremental_test WHERE description LIKE 'ROUND2_UPDATED_IN_WINDOW_%'")
            updated_count = cur.fetchone()[0]
            cur.execute("SELECT count(*) FROM time_incremental_test WHERE description = 'FUTURE_EVENT_ROUND2'")
            future_count = cur.fetchone()[0]
            
            print(f"\n  验证:")
            print(f"    总行数: {total}")
            print(f"    第二轮新增 (round2-new-event-*): {new_count}")
            print(f"    窗口内更新 (ROUND2_UPDATED_IN_WINDOW_*): {updated_count}")
            print(f"    未来数据 (FUTURE_EVENT_ROUND2): {future_count}")

    finally:
        conn.close()


def add_large_table_data(dbname):
    """为 large_table 添加更多数据"""
    conn = connect(dbname)
    try:
        with conn.cursor() as cur:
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

            # 插入新数据
            values = []
            for i in range(1, 11):  # 添加 10 行
                row_data = []
                for col in columns:
                    if col == 'id':
                        row_data.append(max_id + i)
                    elif col == 'time':
                        row_data.append(datetime.now() - timedelta(hours=random.uniform(0, 24)))
                    elif col == 'created_at':
                        row_data.append(datetime.now())
                    elif col == 'temperature':
                        row_data.append(round(random.uniform(20, 40), 2))
                    elif col == 'pressure':
                        row_data.append(round(random.uniform(0.8, 1.2), 4))
                    elif col == 'status':
                        row_data.append('NORMAL')
                    elif col == 'data':
                        row_data.append('{"source":"round2-test"}')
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
            print(f"  ✅ 新增 10 行 (id: {max_id+1} ~ {max_id+10})")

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

-- 检查目标库数据分布
SELECT 
    source_id,
    status,
    COUNT(*) as cnt
FROM pk_incremental_test
GROUP BY source_id, status
ORDER BY source_id, status;

-- 预期结果:
-- src1/src2: ROUND2_NEW = 15 行  ← 第二轮新增数据，应该被同步
-- src1/src2: ROUND2_UPDATED_OLD = 1 行 ← 旧数据更新，不应该被同步
-- src1/src2: ROUND2_UPDATED_NEW = 1 行 ← 最近数据更新，不应该被同步


-- ============================================
-- 2. 验证 time_window 增量合并
-- ============================================

-- 检查目标库数据分布
SELECT 
    source_id,
    CASE 
        WHEN description LIKE 'round2-new-event-%' THEN '第二轮新增'
        WHEN description LIKE 'ROUND2_UPDATED_IN_WINDOW_%' THEN '窗口内更新'
        WHEN description = 'FUTURE_EVENT_ROUND2' THEN '未来数据'
        WHEN description LIKE 'new-event-%' THEN '第一轮新增'
        ELSE '原始数据'
    END as data_type,
    COUNT(*) as cnt
FROM time_incremental_test
GROUP BY source_id, data_type
ORDER BY source_id, data_type;

-- 检查未来日期数据
SELECT id, event_time, description 
FROM time_incremental_test 
WHERE description = 'FUTURE_EVENT_ROUND2'
ORDER BY source_id, id;

-- 预期结果:
-- src1/src2: 各有 15 行第二轮新增
-- src1/src2: 各有 3 行窗口内更新
-- src1/src2: 各有 1 行未来数据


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
-- pk_incremental_test: watermark = 10025 (已同步到最新的 id)
-- time_incremental_test: watermark = 当前时间附近
""")


def main():
    print("=" * 60)
    print("PGwork 增量测试数据 - 第二轮增量数据")
    print("=" * 60)
    print(f"测试策略: pk_watermark + time_window")
    print(f"每个源库新增: {NEW_ROWS} 行 + 更新数据 + 未来数据")
    print()

    for dbname in SOURCE_DBS:
        add_pk_incremental_data(dbname)
        add_time_incremental_data(dbname)
        add_large_table_data(dbname)

    print_verification_sql()

    print(f"\n{'='*60}")
    print("✅ 第二轮增量数据已添加！")
    print(f"{'='*60}")
    print("\n测试场景:")
    print("1. pk_watermark:")
    print("   - 新增数据 (ROUND2_NEW): 应该被同步")
    print("   - 旧数据更新 (ROUND2_UPDATED_OLD): 不应该被同步")
    print("   - 最近数据更新 (ROUND2_UPDATED_NEW): 不应该被同步")
    print()
    print("2. time_window:")
    print("   - 新增数据 (round2-new-event-*): 应该被同步")
    print("   - 窗口内更新 (ROUND2_UPDATED_IN_WINDOW_*): 应该被同步")
    print("   - 未来日期数据 (FUTURE_EVENT_ROUND2): 应该被同步")


if __name__ == "__main__":
    main()