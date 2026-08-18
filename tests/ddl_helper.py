"""
测试5辅助脚本：在源库执行 DDL，验证合并程序不会阻塞 DDL

使用方法：
1. 在合并程序运行过程中，运行此脚本
2. 观察 ALTER TABLE 是否被阻塞超过 5 秒
3. 如果快速完成或快速报错（锁超时），说明测试通过
"""
import psycopg2
import time

PG = dict(host='localhost', port=5432, user='postgres', password='199906', dbname='test_kill_src')

print("=" * 60)
print("测试5：DDL 冲突测试")
print("=" * 60)

conn = psycopg2.connect(**PG)
conn.autocommit = True  # DDL 需要 autocommit
cur = conn.cursor()

print("\n在源库 test_kill_src 上执行 DDL...")
print("目标：验证合并程序不会长时间阻塞 DDL")

# 设置 5 秒锁超时
print("\n设置 lock_timeout = '5s'")
cur.execute("SET lock_timeout = '5s'")

print("\n正在执行：ALTER TABLE large_table ADD COLUMN temp_test_col INT DEFAULT 0")
print("（如果被阻塞，最多等待 5 秒后报错）")

start_time = time.time()

try:
    cur.execute('ALTER TABLE large_table ADD COLUMN temp_test_col INT DEFAULT 0')
    elapsed = time.time() - start_time
    
    print(f"\n✅ DDL 完成！耗时: {elapsed:.2f} 秒")
    
    if elapsed < 5:
        print("✅ 测试通过：DDL 没有被长时间阻塞")
    else:
        print(f"⚠️  DDL 耗时 {elapsed:.2f} 秒，可能被阻塞")
    
    # 回滚 DDL
    print("\n正在回滚 DDL（删除临时列）...")
    cur.execute('ALTER TABLE large_table DROP COLUMN temp_test_col')
    print("✅ 已删除临时列")
    
except Exception as e:
    elapsed = time.time() - start_time
    print(f"\n❌ DDL 失败！耗时: {elapsed:.2f} 秒")
    print(f"错误信息: {e}")
    
    if 'lock timeout' in str(e).lower() or 'timeout' in str(e).lower():
        print("⚠️  锁超时：合并程序持有了锁，阻塞了 DDL")
        print("❌ 测试失败：DDL 被阻塞超过 5 秒")
    else:
        print(f"ℹ️  其他错误: {e}")

finally:
    conn.close()
    print("\n数据库连接已关闭")

print("\n" + "=" * 60)
print("测试完成")
print("=" * 60)