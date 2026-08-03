"""
实时监控脚本：监控测试过程中的数据库连接状态
可以观察到：
- idle in transaction 连接
- 活跃连接
- 锁等待
"""
import psycopg2
import time
import os

PG = dict(host='localhost', port=5432, user='postgres', password='199906', dbname='postgres')

def clear_screen():
    os.system('cls' if os.name == 'nt' else 'clear')

def get_connections():
    """获取测试数据库的连接状态"""
    conn = psycopg2.connect(**PG)
    cur = conn.cursor()
    cur.execute("""
        SELECT 
            pid,
            datname,
            state,
            now() - xact_start AS tx_duration,
            now() - query_start AS query_duration,
            left(query, 80) AS query
        FROM pg_stat_activity
        WHERE datname IN ('test_kill_src', 'test_kill_src2', 'test_target')
          AND pid != pg_backend_pid()
        ORDER BY 
            CASE WHEN state = 'idle in transaction' THEN 0 ELSE 1 END,
            xact_start
    """)
    rows = cur.fetchall()
    conn.close()
    return rows

def get_locks():
    """获取锁信息"""
    conn = psycopg2.connect(**PG)
    cur = conn.cursor()
    cur.execute("""
        SELECT 
            l.pid,
            c.relname AS table_name,
            l.mode,
            l.granted,
            a.state
        FROM pg_locks l
        JOIN pg_class c ON l.relation = c.oid
        JOIN pg_stat_activity a ON l.pid = a.pid
        WHERE a.datname IN ('test_kill_src', 'test_kill_src2', 'test_target')
          AND l.mode != 'NoLock'
        ORDER BY l.granted DESC
    """)
    rows = cur.fetchall()
    conn.close()
    return rows

def main():
    print("=" * 80)
    print("数据库连接状态实时监控")
    print("按 Ctrl+C 退出")
    print("=" * 80)
    
    try:
        while True:
            clear_screen()
            print("=" * 80)
            print(f"数据库连接状态监控 - {time.strftime('%H:%M:%S')}")
            print("=" * 80)
            
            # 连接状态
            connections = get_connections()
            
            idle_in_tx = [r for r in connections if r[2] == 'idle in transaction']
            active = [r for r in connections if r[2] == 'active']
            idle = [r for r in connections if r[2] == 'idle']
            
            print(f"\n📊 连接统计:")
            print(f"  idle in transaction: {len(idle_in_tx)}  ⚠️ 关键指标")
            print(f"  active:              {len(active)}")
            print(f"  idle:                {len(idle)}")
            print(f"  总计:                {len(connections)}")
            
            if idle_in_tx:
                print(f"\n⚠️  idle in transaction 详情（需要关注）:")
                for r in idle_in_tx:
                    tx_dur = str(r[3]).split('.')[0] if r[3] else 'N/A'
                    print(f"  PID={r[0]:<7} DB={r[1]:<15} 持续={tx_dur}  query={r[5]}")
            
            if active:
                print(f"\n🔄 活跃连接:")
                for r in active:
                    tx_dur = str(r[3]).split('.')[0] if r[3] else 'N/A'
                    print(f"  PID={r[0]:<7} DB={r[1]:<15} 持续={tx_dur}  query={r[5]}")
            
            # 锁信息
            locks = get_locks()
            if locks:
                print(f"\n🔒 锁信息:")
                for r in locks:
                    granted = '✅' if r[3] else '⏳'
                    print(f"  {granted} PID={r[0]:<7} 表={r[1]:<20} 模式={r[2]:<25} 状态={r[4]}")
            
            if not connections:
                print("\n✅ 无测试数据库连接")
            
            print("\n" + "=" * 80)
            print("每 3 秒刷新一次 | 按 Ctrl+C 退出")
            
            time.sleep(3)
            
    except KeyboardInterrupt:
        print("\n\n监控已停止")

if __name__ == '__main__':
    main()