"""测试后残留检查脚本：确认无连接/锁/staging 表残留。"""
import psycopg2

CHECK_SQL = """
SELECT '① PGworkMerge连接数' AS 检查项, count(*) AS 数量
  FROM pg_stat_activity
 WHERE application_name LIKE 'PGworkMerge:%'
   AND pid <> pg_backend_pid()
UNION ALL
SELECT '② idle_in_transaction数', count(*)
  FROM pg_stat_activity
 WHERE state = 'idle in transaction'
   AND datname IN ('test_kill_src','test_kill_src2','test_target',
                   'pgwork_inc_src1','pgwork_inc_src2','pgwork_inc_tgt')
   AND pid <> pg_backend_pid()
UNION ALL
SELECT '③ 长事务数(>5min)', count(*)
  FROM pg_stat_activity
 WHERE datname IN ('test_kill_src','test_kill_src2','test_target',
                   'pgwork_inc_src1','pgwork_inc_src2','pgwork_inc_tgt')
   AND xact_start IS NOT NULL
   AND now() - xact_start > interval '5 minutes'
   AND pid <> pg_backend_pid()
UNION ALL
SELECT '④ 测试库残留锁数', count(*)
  FROM pg_locks l
  JOIN pg_stat_activity a ON a.pid = l.pid
 WHERE a.datname IN ('test_kill_src','test_kill_src2','test_target',
                     'pgwork_inc_src1','pgwork_inc_src2','pgwork_inc_tgt')
   AND a.application_name LIKE 'PGworkMerge:%'
   AND l.granted = true
UNION ALL
SELECT '⑤ staging表残留(public)', count(*)
  FROM pg_tables
 WHERE schemaname = 'public' AND tablename LIKE 'stage_%'
UNION ALL
SELECT '⑥ __pgwork_stage残留表', count(*)
  FROM pg_tables
 WHERE schemaname = 'public' AND tablename LIKE '\\_\\_pgwork\\_stage%'
UNION ALL
SELECT '⑦ 测试库连接总数', count(*)
  FROM pg_stat_activity
 WHERE datname IN ('test_kill_src','test_kill_src2','test_target',
                   'pgwork_inc_src1','pgwork_inc_src2','pgwork_inc_tgt')
   AND pid <> pg_backend_pid();
"""

DETAIL_SQL = """
SELECT pid, datname, application_name, state,
       now() - xact_start AS tx_age,
       left(query, 120) AS query
  FROM pg_stat_activity
 WHERE datname IN ('test_kill_src','test_kill_src2','test_target',
                   'pgwork_inc_src1','pgwork_inc_src2','pgwork_inc_tgt')
   AND pid <> pg_backend_pid()
 ORDER BY xact_start NULLS LAST;
"""

def main():
    conn = psycopg2.connect(host="localhost", port=5432, user="postgres",
                            password="199906", dbname="postgres",
                            application_name="PGworkMerge:残留检查")
    try:
        cur = conn.cursor()
        cur.execute(CHECK_SQL)
        rows = cur.fetchall()
        print("=" * 60)
        print("残留检查结果（预期全部为 0）")
        print("=" * 60)
        all_zero = True
        for 检查项, 数量 in rows:
            mark = "✅" if 数量 == 0 else "❌"
            if 数量 != 0:
                all_zero = False
            print(f"{mark} {检查项:30s} : {数量}")
        print("=" * 60)

        if all_zero:
            print("✅ 全部检查通过，无残留")
        else:
            print("❌ 存在残留，详情如下：")
            cur.execute(DETAIL_SQL)
            for pid, datname, app, state, tx_age, query in cur.fetchall():
                print(f"  pid={pid} db={datname} app={app} state={state} tx_age={tx_age}")
                print(f"    query: {query}")
        cur.close()
    finally:
        conn.close()

if __name__ == "__main__":
    main()
