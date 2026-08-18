"""
手动测试数据准备脚本
====================
1. 查看现有数据库结构
2. 创建新的测试表（主键增量 + 日期增量）
3. 填充 10,000 条测试数据

运行: python setup_manual_test_data.py
"""

import psycopg2
from datetime import datetime, timedelta
import random

PG_CONFIG = dict(host="localhost", port=5432, user="postgres", password="199906")
SOURCE_DBS = ["test_kill_src", "test_kill_src2"]
TARGET_DB = "test_target"

ROW_COUNT = 10000  # 每个表的数据量


def connect(dbname):
    return psycopg2.connect(**PG_CONFIG, dbname=dbname)


def view_existing():
    """查看现有数据库表结构"""
    print("=" * 60)
    print("查看现有数据库表结构")
    print("=" * 60)

    for dbname in SOURCE_DBS:
        conn = connect(dbname)
        try:
            with conn.cursor() as cur:
                cur.execute("""
                    SELECT tablename FROM pg_tables 
                    WHERE schemaname = 'public' 
                    AND tablename NOT LIKE '\\_%'
                    ORDER BY tablename
                """)
                tables = [row[0] for row in cur.fetchall()]
                print(f"\n{dbname} 的表:")
                if not tables:
                    print("  (空)")
                for table in tables:
                    cur.execute(f'SELECT count(*) FROM "{table}"')
                    count = cur.fetchone()[0]
                    # 获取字段信息
                    cur.execute(f'SELECT column_name, data_type FROM information_schema.columns WHERE table_name = %s ORDER BY ordinal_position', (table,))
                    columns = cur.fetchall()
                    print(f"  {table}: {count} 行")
                    print(f"    字段: {', '.join([f'{c[0]}({c[1]})' for c in columns])}")
        finally:
            conn.close()

    # 查看目标库
    print(f"\n{TARGET_DB} 的表:")
    conn = connect(TARGET_DB)
    try:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT tablename FROM pg_tables 
                WHERE schemaname = 'public' 
                AND tablename NOT LIKE '\\_%'
                ORDER BY tablename
            """)
            tables = [row[0] for row in cur.fetchall()]
            if not tables:
                print("  (空)")
            for table in tables:
                cur.execute(f'SELECT count(*) FROM "{table}"')
                count = cur.fetchone()[0]
                print(f"  {table}: {count} 行")
            # 查看增量状态表
            cur.execute("""
                SELECT tablename FROM pg_tables WHERE tablename = '__pgwork_incremental_state'
            """)
            if cur.fetchone():
                cur.execute('SELECT source_id, table_name, strategy, watermark_value, last_success_at FROM "__pgwork_incremental_state"')
                states = cur.fetchall()
                print(f"\n  增量状态表内容 ({len(states)} 条):")
                for s in states:
                    print(f"    {s[0]}/{s[1]}: strategy={s[2]}, watermark={s[3]}, time={s[4]}")
    finally:
        conn.close()


def create_pk_incremental_table(dbname):
    """创建主键增量测试表 - pk_watermark"""
    conn = connect(dbname)
    try:
        with conn.cursor() as cur:
            # 创建 pk_incremental_test 表
            cur.execute("""
                CREATE TABLE IF NOT EXISTS pk_incremental_test (
                    id INTEGER PRIMARY KEY,
                    value INTEGER NOT NULL,
                    status TEXT DEFAULT 'normal',
                    created_at TIMESTAMP DEFAULT NOW()
                )
            """)
            
            # 清空旧数据
            cur.execute('TRUNCATE TABLE pk_incremental_test')
            
            # 插入数据
            values = []
            for i in range(1, ROW_COUNT + 1):
                value = i * 10 + random.randint(-5, 5)
                status = 'active' if i % 3 == 0 else ('pending' if i % 3 == 1 else 'completed')
                values.append((i, value, status))
            
            cur.executemany(
                'INSERT INTO pk_incremental_test (id, value, status) VALUES (%s, %s, %s)',
                values
            )
            
            conn.commit()
            print(f"  {dbname}/pk_incremental_test: 插入 {ROW_COUNT} 行")
    finally:
        conn.close()


def create_time_incremental_table(dbname):
    """创建日期增量测试表 - time_window"""
    conn = connect(dbname)
    try:
        with conn.cursor() as cur:
            # 创建 time_incremental_test 表
            cur.execute("""
                CREATE TABLE IF NOT EXISTS time_incremental_test (
                    id INTEGER PRIMARY KEY,
                    event_time TIMESTAMP NOT NULL,
                    metric_value NUMERIC(10, 2) DEFAULT 0,
                    description TEXT
                )
            """)
            
            # 清空旧数据
            cur.execute('TRUNCATE TABLE time_incremental_test')
            
            # 插入数据 - 时间分布在最近 10 天内
            now = datetime.now().replace(microsecond=0)
            values = []
            for i in range(1, ROW_COUNT + 1):
                # 均匀分布在 10 天内
                hours_ago = (i / ROW_COUNT) * 240  # 240 小时 = 10 天
                event_time = now - timedelta(hours=hours_ago)
                
                metric = round(random.uniform(10, 1000), 2)
                desc = f"event-{i:05d}"
                
                values.append((i, event_time, metric, desc))
            
            cur.executemany(
                'INSERT INTO time_incremental_test (id, event_time, metric_value, description) VALUES (%s, %s, %s, %s)',
                values
            )
            
            conn.commit()
            print(f"  {dbname}/time_incremental_test: 插入 {ROW_COUNT} 行")
    finally:
        conn.close()


def add_more_data_to_existing(dbname):
    """给现有表 large_table 添加数据（如果存在）"""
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
            if cur.fetchone()[0]:
                # 查看现有行数
                cur.execute('SELECT count(*) FROM large_table')
                existing = cur.fetchone()[0]
                print(f"  {dbname}/large_table: 现有 {existing} 行")
                
                # 查看最大 id
                cur.execute('SELECT MAX(id) FROM large_table')
                max_id = cur.fetchone()[0] or 0
                
                # 检查表结构
                cur.execute("""
                    SELECT column_name, data_type 
                    FROM information_schema.columns 
                    WHERE table_name = 'large_table' 
                    ORDER BY ordinal_position
                """)
                columns = cur.fetchall()
                print(f"    字段: {[(c[0], c[1]) for c in columns]}")
                
                # 如果 id 存在且已经有足够数据，跳过
                if 'id' in [c[0] for c in columns] and existing >= ROW_COUNT:
                    print(f"    已有足够数据，跳过")
                    return
                
                # 获取字段名列表
                col_names = [c[0] for c in columns]
                non_serial_cols = col_names  # 简化处理，不检查 serial
                
                # 添加数据
                values = []
                start_id = max_id + 1 if 'id' in col_names else 1
                for i in range(ROW_COUNT):
                    row_data = []
                    for col, dtype in columns:
                        if col == 'id' and dtype == 'integer':
                            row_data.append(start_id + i)
                        elif 'time' in col.lower() or 'date' in col.lower():
                            row_data.append(datetime.now() - timedelta(hours=random.uniform(0, 720)))
                        elif 'text' in dtype.lower() or 'char' in dtype.lower():
                            row_data.append(f"data-{start_id + i}-{col}")
                        elif 'int' in dtype.lower():
                            row_data.append(random.randint(1, 10000))
                        elif 'numeric' in dtype.lower() or 'real' in dtype.lower() or 'float' in dtype.lower():
                            row_data.append(round(random.uniform(0, 1000), 2))
                        else:
                            row_data.append(None)
                    values.append(tuple(row_data))
                
                placeholders = ', '.join(['%s'] * len(columns))
                col_list = ', '.join([c[0] for c in columns])
                cur.executemany(
                    f'INSERT INTO large_table ({col_list}) VALUES ({placeholders})',
                    values
                )
                conn.commit()
                print(f"    新增 {ROW_COUNT} 行 (从 id={start_id} 开始)")
            else:
                print(f"  {dbname}/large_table: 不存在")
    finally:
        conn.close()


def cleanup_target():
    """清理目标库的数据（方便重新测试）"""
    conn = connect(TARGET_DB)
    try:
        with conn.cursor() as cur:
            # 获取所有用户表
            cur.execute("""
                SELECT tablename FROM pg_tables 
                WHERE schemaname = 'public' 
                AND tablename NOT LIKE '\\_%'
            """)
            tables = [row[0] for row in cur.fetchall()]
            
            if tables:
                print(f"\n清理目标库 {TARGET_DB}:")
                for table in tables:
                    cur.execute(f'TRUNCATE TABLE "{table}" CASCADE')
                    print(f"  清空 {table}")
                
                # 重置增量状态表
                cur.execute('DELETE FROM "__pgwork_incremental_state"')
                print(f"  重置增量状态表")
                
                conn.commit()
            else:
                print(f"\n目标库 {TARGET_DB} 为空")
    finally:
        conn.close()


def main():
    print("=" * 60)
    print("PGwork 手动测试数据准备")
    print("=" * 60)
    print(f"测试数据量: {ROW_COUNT:,} 行/表")
    print()

    # 1. 查看现有结构
    view_existing()

    # 2. 清理目标库（可选）
    print("\n" + "=" * 60)
    if input("\n是否清空目标库以便重新测试? (y/N): ").lower() == 'y':
        cleanup_target()
    else:
        print("跳过清理目标库")

    # 3. 创建增量测试表并填充数据
    print("\n" + "=" * 60)
    print("创建增量测试表并填充数据")
    print("=" * 60)

    for dbname in SOURCE_DBS:
        print(f"\n处理 {dbname}:")
        create_pk_incremental_table(dbname)
        create_time_incremental_table(dbname)
        add_more_data_to_existing(dbname)

    # 4. 验证数据
    print("\n" + "=" * 60)
    print("验证数据")
    print("=" * 60)
    
    for dbname in SOURCE_DBS:
        conn = connect(dbname)
        try:
            with conn.cursor() as cur:
                cur.execute('SELECT count(*) FROM pk_incremental_test')
                pk_count = cur.fetchone()[0]
                cur.execute('SELECT count(*) FROM time_incremental_test')
                time_count = cur.fetchone()[0]
                print(f"\n{dbname}:")
                print(f"  pk_incremental_test: {pk_count} 行")
                print(f"  time_incremental_test: {time_count} 行")
                
                # 查看样本数据
                cur.execute('SELECT * FROM pk_incremental_test LIMIT 3')
                pk_samples = cur.fetchall()
                cur.execute('SELECT * FROM time_incremental_test ORDER BY event_time DESC LIMIT 3')
                time_samples = cur.fetchall()
                
                if pk_samples:
                    print(f"  pk_incremental_test 样本: {pk_samples[0]}")
                if time_samples:
                    print(f"  time_incremental_test 样本: {time_samples[0]}")
        finally:
            conn.close()

    # 5. 输出配置说明
    print("\n" + "=" * 60)
    print("配置说明")
    print("=" * 60)
    print("""
在 config.yaml 中添加以下配置来启用新表的增量合并:

incremental:
  enabled: true
  default_lookback_hours: 72
  default_strategy: full_refresh
  tables:
    # ... 现有配置 ...
    
    # 新增: 主键增量测试表
    pk_incremental_test:
      key_column: id
      strategy: pk_watermark
    
    # 新增: 日期增量测试表  
    time_incremental_test:
      time_column: event_time
      lookback_hours: 72
      strategy: time_window

注意事项:
1. 首次合并会自动全量导入，之后自动增量
2. pk_watermark: 只同步主键大于上次最大值的新数据
3. time_window: 同步回看窗口内的所有数据（包括更新）
4. 合并前请确保目标库是空的或已清空
""")


if __name__ == "__main__":
    main()