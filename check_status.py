import psycopg2

conn=psycopg2.connect(host='localhost',port=5432,user='postgres',password='199906',dbname='test_kill_src')
cur=conn.cursor()
cur.execute('SELECT COUNT(*) FROM large_table')
src_rows=cur.fetchone()[0]
cur.close()
conn.close()

conn=psycopg2.connect(host='localhost',port=5432,user='postgres',password='199906',dbname='test_kill_tgt')
cur=conn.cursor()
cur.execute('SELECT COUNT(*) FROM large_table')
tgt_rows=cur.fetchone()[0]
cur.close()
conn.close()

conn=psycopg2.connect(host='localhost',port=5432,user='postgres',password='199906',dbname='postgres')
conn.autocommit=True
cur=conn.cursor()
cur.execute("""SELECT pid, state, datname, 
    now()-COALESCE(query_start,xact_start) as dur,
    LEFT(query,80) as q
    FROM pg_stat_activity 
    WHERE state IN ('active','idle in transaction') 
    AND datname LIKE 'test_kill%'
    AND pid != pg_backend_pid()""")
conns=cur.fetchall()
cur.close()
conn.close()

print(f'Source rows: {src_rows:,}/3,000,000 ({src_rows/3000000*100:.1f}%)')
print(f'Target rows: {tgt_rows:,}')
print(f'Active connections: {len(conns)}')
for c in conns:
    print(f'  PID={c[0]}, state={c[1]}, db={c[2]}, dur={c[3]}, q={c[4]}')
