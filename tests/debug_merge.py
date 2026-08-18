"""调试合并脚本运行情况"""
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import merge

# 加载测试配置
config = merge.load_config(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'config_test.yaml'))
print("配置加载成功")
print(f"源库: {[s['source_id'] for s in config['sources']]}")
print(f"目标库: {config['target']['dbname']}")

# 清空目标表
import psycopg2
PG = dict(host='localhost', port=5432, user='postgres', password='199906')
conn = psycopg2.connect(**PG, dbname='test_target')
cur = conn.cursor()
try:
    cur.execute('TRUNCATE TABLE large_table RESTART IDENTITY')
    conn.commit()
    print("目标表已清空")
except Exception as e:
    print(f"清空目标表失败: {e}")
    conn.rollback()
conn.close()

# 运行合并
print("\n开始运行合并...")
try:
    merge.run_merge_once(config, log_prefix='test', resume=False)
    print("合并完成！")
    
    # 检查数据
    conn = psycopg2.connect(**PG, dbname='test_target')
    cur = conn.cursor()
    cur.execute('SELECT count(*) FROM large_table')
    count = cur.fetchone()[0]
    print(f"目标表行数: {count}")
    
    cur.execute('SELECT source_id, count(*) FROM large_table GROUP BY source_id')
    for row in cur.fetchall():
        print(f"  {row[0]}: {row[1]} 行")
    conn.close()
    
except Exception as e:
    import traceback
    print(f"合并失败: {e}")
    traceback.print_exc()
