"""修复目标表的 serial 列默认值"""
import psycopg2

PG = dict(host='localhost', port=5432, user='postgres', password='199906')
TARGET = 'test_target'

conn = psycopg2.connect(**PG, dbname=TARGET)
try:
    with conn.cursor() as cur:
        print(f"修复目标库 {TARGET} 的表结构...\n")
        
        # 获取所有用户表
        cur.execute("""
            SELECT tablename FROM pg_tables 
            WHERE schemaname = 'public' 
            AND tablename NOT LIKE '\\_%'
            ORDER BY tablename
        """)
        tables = [row[0] for row in cur.fetchall()]
        print(f"目标库中的表: {tables}\n")
        
        for table in tables:
            print(f"检查 {table}:")
            
            # 检查表中的所有列
            cur.execute("""
                SELECT column_name, column_default, is_nullable, data_type
                FROM information_schema.columns
                WHERE table_name = %s
                ORDER BY ordinal_position
            """, (table,))
            
            cols = cur.fetchall()
            
            for col_name, col_default, nullable, data_type in cols:
                print(f"  {col_name}: {data_type}, nullable={nullable}, default={col_default}")
                
                # 如果列没有默认值但类型是 integer 且是 NOT NULL，检查源表是否有 serial 默认值
                if col_default is None and nullable == 'NO' and col_name != 'source_id':
                    # 检查源表是否有对应的默认值
                    print(f"    ⚠️  NOT NULL 列无默认值，检查源表...")
                    # 注意：这里简化处理，只标记问题
            
            print()
        
        conn.commit()
        print("检查完成！")
        
finally:
    conn.close()

# 直接修复 large_table 的 id 列
print("\n修复 large_table.id 列的默认值...")
conn = psycopg2.connect(**PG, dbname=TARGET)
try:
    with conn.cursor() as cur:
        # 为 large_table 的 id 列添加默认值
        # 注意：由于序列名可能不同，我们使用一个新的序列或引用源表的序列
        try:
            # 尝试添加默认值（使用新的序列）
            cur.execute("""
                ALTER TABLE large_table ALTER COLUMN id SET DEFAULT nextval('large_table_id_seq'::regclass)
            """)
            print("✅ 成功添加默认值")
        except Exception as e:
            print(f"❌ 添加默认值失败: {e}")
            print("  需要先创建序列或使用其他方式")
finally:
    conn.close()

# 验证修复结果
print("\n验证修复结果:")
conn = psycopg2.connect(**PG, dbname=TARGET)
try:
    with conn.cursor() as cur:
        cur.execute("""
            SELECT column_name, data_type, column_default, is_nullable
            FROM information_schema.columns
            WHERE table_name = 'large_table'
            ORDER BY ordinal_position
        """)
        print(f"\n{'列名':<20} {'类型':<20} {'可空':<5} {'默认值'}")
        print("-" * 100)
        for row in cur.fetchall():
            print(f"{row[0]:<20} {row[1]:<20} {row[3]:<5} {row[2]}")
finally:
    conn.close()