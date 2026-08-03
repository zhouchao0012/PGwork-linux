"""
测试4辅助脚本：在目标库上加锁，模拟目标库不可写
运行后会一直持有锁，按 Ctrl+C 释放锁

关键点：不要 commit！在事务中持有锁
"""
import psycopg2
import time
import sys

PG = dict(host='localhost', port=5432, user='postgres', password='199906', dbname='test_target')

print("=" * 60)
print("目标库加锁工具（测试4：目标库异常）")
print("=" * 60)

conn = None
cur = None

try:
    conn = psycopg2.connect(**PG)
    conn.autocommit = False  # 开启事务模式
    
    cur = conn.cursor()
    
    # 设置超时，避免无限等待
    cur.execute("SET statement_timeout = '5000ms'")
    
    print("\n正在对 large_table 加 ACCESS EXCLUSIVE LOCK...")
    print("(这会阻塞所有对 large_table 的读写操作)")
    
    # 加锁（在事务中，不要 commit！）
    cur.execute('LOCK TABLE large_table IN ACCESS EXCLUSIVE MODE')
    
    # 不提交事务！锁会一直持有直到事务结束
    print("\n" + "=" * 60)
    print("✅ 锁已成功获取并持有！")
    print("=" * 60)
    print("\n⚠️  保持此窗口打开，不要关闭！")
    print("📋 其他进程对 large_table 的操作将被阻塞")
    print("\n💡 现在可以：")
    print("   1. 启动合并程序 (PGworkMerge.exe)")
    print("   2. 观察合并是否卡在目标库写入")
    print("   3. 检查源库是否出现 idle in transaction")
    print("\n按 Ctrl+C 释放锁并退出")
    print("=" * 60)
    
    # 保持连接，不提交事务
    while True:
        time.sleep(1)
        # 定期发送一个简单查询保持连接活跃
        cur.execute("SELECT 1")
        
except KeyboardInterrupt:
    print("\n\n正在释放锁...")
    
except Exception as e:
    print(f"\n❌ 错误: {e}")
    import traceback
    traceback.print_exc()

finally:
    # 回滚事务，释放锁
    if conn is not None:
        try:
            conn.rollback()
            conn.close()
            print("✅ 锁已释放，事务已回滚")
        except:
            pass