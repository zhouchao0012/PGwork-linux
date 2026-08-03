import psycopg2
import os

PG = dict(host='localhost', port=5432, user='postgres', password='199906')

# 检查目标库状态
print("检查 test_target 目标库状态...")
conn = psycopg2.connect(**PG, dbname='test_target')
cur = conn.cursor()

# 检查表是否存在
cur.execute("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
tables = cur.fetchall()
print(f"目标库中的表: {tables}")

# 如果表存在，检查数据
if tables:
    cur.execute('SELECT count(*) FROM large_table')
    count = cur.fetchone()[0]
    print(f"large_table 行数: {count}")
    
    if count > 0:
        cur.execute('SELECT source_id, count(*) FROM large_table GROUP BY source_id')
        by_source = cur.fetchall()
        print(f"按 source_id 统计: {by_source}")
    else:
        print("⚠️  目标库是空的！")
        print("\n原因：测试套件的最后一个测试（测试4：锁冲突测试）在开始前清空了目标表，")
        print("然后合并进程被强制终止，所以目标库没有数据。")
        print("\n解决方案：重新运行一次正常合并即可填充数据。")

conn.close()
