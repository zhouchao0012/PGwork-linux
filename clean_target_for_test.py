"""清理目标库以便重新测试"""
import psycopg2

PG = dict(host='localhost', port=5432, user='postgres', password='199906')
TARGET = 'test_target'

conn = psycopg2.connect(**PG, dbname=TARGET)
try:
    with conn.cursor() as cur:
        # 获取所有用户表
        cur.execute("SELECT tablename FROM pg_tables WHERE schemaname = 'public' AND tablename NOT LIKE '\\_%'")
        tables = [row[0] for row in cur.fetchall()]
        
        print('清理目标库 test_target:')
        for table in tables:
            cur.execute(f'DROP TABLE IF EXISTS "{table}" CASCADE')
            print(f'  删除 {table}')
        
        # 删除增量状态表
        cur.execute('DROP TABLE IF EXISTS "__pgwork_incremental_state" CASCADE')
        print('  删除 __pgwork_incremental_state')
        
        cur.execute('DROP TABLE IF EXISTS "__pgwork_merge_status" CASCADE')
        print('  删除 __pgwork_merge_status')
        
        conn.commit()
        print('\n目标库已清空，可以开始手动测试！')
finally:
    conn.close()