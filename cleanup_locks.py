"""清理残留的数据库连接"""
import psycopg2

conn = psycopg2.connect(host="localhost", port=5432, user="postgres",
                        password="199906", dbname="postgres")
try:
    cur = conn.cursor()
    
    # 终止所有测试库连接
    cur.execute("""
        SELECT pid, datname, state, application_name, pg_terminate_backend(pid) AS killed
        FROM pg_stat_activity
        WHERE datname IN ('test_kill_src', 'test_kill_src2', 'test_target')
          AND pid <> pg_backend_pid()
    """)
    
    for row in cur.fetchall():
        print(f"终止连接: pid={row[0]}, db={row[1]}, state={row[2]}, app={row[3]}")
    
    conn.commit()
    print("\n清理完成")
except Exception as e:
    print(f"错误: {e}")
    conn.rollback()
finally:
    conn.close()
