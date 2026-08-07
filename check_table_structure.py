"""检查表结构，确认 serial 列"""
import psycopg2

PG = dict(host='localhost', port=5432, user='postgres', password='199906')

def check_table(dbname, tablename):
    conn = psycopg2.connect(**PG, dbname=dbname)
    try:
        with conn.cursor() as cur:
            # 检查表结构
            cur.execute("""
                SELECT 
                    column_name,
                    data_type,
                    column_default,
                    is_nullable,
                    is_identity,
                    identity_generation
                FROM information_schema.columns
                WHERE table_name = %s
                ORDER BY ordinal_position
            """, (tablename,))
            
            print(f"\n{'='*60}")
            print(f"{dbname}/{tablename}")
            print(f"{'='*60}")
            print(f"{'列名':<20} {'类型':<20} {'可空':<5} {'默认值':<40} {'是否自增':<10}")
            print("-" * 100)
            
            for row in cur.fetchall():
                col_name, data_type, col_default, nullable, is_identity, identity_gen = row
                default = str(col_default) if col_default else "-"
                identity = f"IDENTITY({identity_gen})" if is_identity == 'YES' else ("SERIAL" if 'nextval' in default.lower() else "-")
                print(f"{col_name:<20} {data_type:<20} {nullable:<5} {default:<40} {identity:<10}")
                
    finally:
        conn.close()

# 检查源表和目标表
check_table('test_kill_src', 'large_table')
check_table('test_kill_src2', 'large_table')
check_table('test_target', 'large_table')
check_table('test_kill_src', 'pk_incremental_test')
check_table('test_kill_src', 'time_incremental_test')