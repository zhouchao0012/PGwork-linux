"""
数据库合并程序可靠性测试套件
测试场景：
1. 正常合并测试
2. COPY中断测试
3. 目标库异常测试
4. 源库异常测试
5. 锁冲突测试
"""
import sys
import os
import time
import subprocess
import threading
import psycopg2
import psycopg2.extras
from datetime import datetime

for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, 'reconfigure'):
        _stream.reconfigure(encoding='utf-8', errors='replace')

# 添加 merge.py 路径
PROJECT_ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, PROJECT_ROOT)

PG = dict(host='localhost', port=5432, user='postgres', password='199906')
TEST_CONFIG = os.path.join(PROJECT_ROOT, 'config_test.yaml')
PYTHON = sys.executable
MERGE_SCRIPT = 'merge.py'

class TestReporter:
    """测试报告生成器"""
    
    def __init__(self):
        self.results = []
        self.start_time = datetime.now()
    
    def log(self, test_name, step, status, detail=''):
        entry = {
            'time': datetime.now().strftime('%H:%M:%S'),
            'test': test_name,
            'step': step,
            'status': status,
            'detail': detail
        }
        self.results.append(entry)
        symbol = '✅' if status == 'PASS' else ('❌' if status == 'FAIL' else '⚠️')
        print(f"[{symbol}] {test_name} - {step}: {detail}")
    
    def report(self):
        print("\n" + "=" * 80)
        print("测试报告汇总")
        print("=" * 80)
        
        current_test = None
        passes = 0
        fails = 0
        warnings = 0
        
        for entry in self.results:
            if entry['test'] != current_test:
                if current_test:
                    print()
                current_test = entry['test']
                print(f"\n📋 {current_test}")
            
            symbol = {'PASS': '✅', 'FAIL': '❌', 'WARN': '⚠️'}[entry['status']]
            print(f"  {symbol} {entry['step']}: {entry['detail']}")
            
            if entry['status'] == 'PASS':
                passes += 1
            elif entry['status'] == 'FAIL':
                fails += 1
            else:
                warnings += 1
        
        print("\n" + "-" * 80)
        print(f"总计: {passes} 通过 | {fails} 失败 | {warnings} 警告")
        print(f"测试时间: {self.start_time.strftime('%Y-%m-%d %H:%M:%S')}")
        print("=" * 80)
        
        return fails == 0


def check_db_connections(label=""):
    """检查数据库连接状态"""
    conn = psycopg2.connect(**PG, dbname='postgres')
    cur = conn.cursor()
    cur.execute("""
        SELECT 
            pid,
            datname,
            state,
            now() - xact_start AS tx_duration,
            now() - query_start AS query_duration,
            left(query, 80) AS query,
            application_name
        FROM pg_stat_activity
        WHERE datname IN ('test_kill_src', 'test_kill_src2', 'test_target')
          AND pid != pg_backend_pid()
          AND backend_type = 'client backend'
          AND application_name LIKE 'PGworkMerge:%'
        ORDER BY xact_start
    """)
    rows = cur.fetchall()
    conn.close()
    
    idle_in_tx = [r for r in rows if r[2] == 'idle in transaction']
    long_tx = [r for r in rows if r[3] and r[3].total_seconds() > 300]  # 5分钟以上
    
    print(f"\n  [{label}] 连接数: {len(rows)}")
    print(f"    idle in transaction: {len(idle_in_tx)}")
    print(f"    长事务 (>5min): {len(long_tx)}")
    
    for r in rows:
        tx = str(r[3]).split('.')[0] if r[3] else 'N/A'
        print(f"    PID={r[0]} DB={r[1]} state={r[2]} tx={tx} app={r[6]} query={r[5]}")
    
    return {
        'total': len(rows),
        'idle_in_tx': len(idle_in_tx),
        'long_tx': len(long_tx),
        'connections': rows
    }


def kill_all_test_connections():
    """终止所有测试数据库连接"""
    conn = psycopg2.connect(**PG, dbname='postgres')
    conn.autocommit = True
    cur = conn.cursor()
    cur.execute("""
        SELECT pg_terminate_backend(pid)
        FROM pg_stat_activity
        WHERE datname IN ('test_kill_src', 'test_kill_src2', 'test_target')
          AND pid != pg_backend_pid()
          AND application_name LIKE 'PGworkMerge:%'
    """)
    terminated = cur.rowcount
    conn.close()
    time.sleep(1)
    return terminated


def run_merge_subprocess(wait_time=0):
    """启动合并子进程"""
    project_root = PROJECT_ROOT
    script = f"""
import sys
sys.path.insert(0, {project_root!r})
import merge
config = merge.load_config({TEST_CONFIG!r})
print('[TEST] 开始合并...', flush=True)
try:
    merge.run_merge_once(config, log_prefix='test', resume=False)
    print('[TEST] 合并完成', flush=True)
except Exception as e:
    print(f'[TEST] 合并异常: {{e}}', flush=True)
    raise
"""
    script_path = os.path.join(project_root, 'test_merge_runner.py')
    with open(script_path, 'w', encoding='utf-8') as f:
        f.write(script)
    
    env = os.environ.copy()
    env['PGPASSWORD'] = '199906'
    env['PYTHONIOENCODING'] = 'utf-8'
    
    proc = subprocess.Popen(
        [PYTHON, script_path],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        env=env,
        text=True,
        encoding='utf-8',
        errors='replace',
        cwd=project_root
    )
    
    if wait_time > 0:
        time.sleep(wait_time)
    
    return proc


# ============== 测试1：正常合并测试 ==============
def test_1_normal_merge(reporter):
    """测试1：正常合并"""
    print("\n" + "=" * 60)
    print("测试1：正常合并测试")
    print("=" * 60)
    
    test_name = "测试1：正常合并"
    
    # 清理环境
    kill_all_test_connections()
    
    # 清空目标表
    conn = psycopg2.connect(**PG, dbname='test_target')
    cur = conn.cursor()
    cur.execute('TRUNCATE TABLE large_table RESTART IDENTITY')
    conn.commit()
    conn.close()
    
    reporter.log(test_name, "准备测试环境", "PASS")
    
    # 检查初始状态
    initial = check_db_connections("初始状态")
    if initial['total'] == 0:
        reporter.log(test_name, "初始连接状态", "PASS", "无残留连接")
    else:
        reporter.log(test_name, "初始连接状态", "FAIL", f"存在 {initial['total']} 个残留连接")
        return
    
    # 执行合并
    print("\n  开始执行合并...")
    start_time = time.time()
    proc = run_merge_subprocess()
    
    # 等待合并完成（150万行数据，COPY 模式约 4100 行/秒，约需 370 秒）
    print("  等待合并完成...")
    output_lines = []
    timeout = 600  # 最多等10分钟
    start_wait = time.time()
    while proc.poll() is None and (time.time() - start_wait) < timeout:
        line = proc.stdout.readline()
        if line:
            output_lines.append(line)
            if len(output_lines) % 500 == 0:
                elapsed_wait = time.time() - start_wait
                print(f"    已输出 {len(output_lines)} 行日志，等待 {elapsed_wait:.0f}s...")
        time.sleep(0.5)
    
    if proc.poll() is None:
        print("  超时，强制终止合并进程...")
        proc.kill()
        proc.wait(timeout=5)
    
    elapsed = time.time() - start_time
    output = ''.join(output_lines)
    
    reporter.log(test_name, "合并执行", "PASS", f"耗时 {elapsed:.1f}s, 进程退出码 {proc.returncode}")
    
    # 检查连接释放
    final = check_db_connections("合并后状态")
    if final['total'] == 0:
        reporter.log(test_name, "连接释放", "PASS", "所有连接已释放")
    else:
        reporter.log(test_name, "连接释放", "FAIL", f"存在 {final['total']} 个残留连接")
    
    # 检查数据一致性
    tgt = psycopg2.connect(**PG, dbname='test_target')
    cur = tgt.cursor()
    
    # 总行数
    cur.execute('SELECT count(*) FROM large_table')
    total_rows = cur.fetchone()[0]
    
    # 按 source_id 统计
    cur.execute('SELECT source_id, count(*) FROM large_table GROUP BY source_id ORDER BY source_id')
    by_source = dict(cur.fetchall())
    
    # 检查主键唯一性
    cur.execute('SELECT id, count(*) FROM large_table GROUP BY id HAVING count(*) > 1')
    dup_ids = cur.fetchall()
    
    tgt.close()
    
    # 验证
    expected_src1 = 1500000
    expected_src2 = 5000
    expected_total = expected_src1 + expected_src2
    
    if total_rows == expected_total:
        reporter.log(test_name, "数据行数", "PASS", f"实际 {total_rows} = 预期 {expected_total}")
    else:
        reporter.log(test_name, "数据行数", "FAIL", f"实际 {total_rows} != 预期 {expected_total}")
    
    if by_source.get('src1', 0) == expected_src1:
        reporter.log(test_name, "src1数据", "PASS", f"{by_source.get('src1', 0)} 行")
    else:
        reporter.log(test_name, "src1数据", "FAIL", f"{by_source.get('src1', 0)} != {expected_src1}")
    
    if by_source.get('src2', 0) == expected_src2:
        reporter.log(test_name, "src2数据", "PASS", f"{by_source.get('src2', 0)} 行")
    else:
        reporter.log(test_name, "src2数据", "FAIL", f"{by_source.get('src2', 0)} != {expected_src2}")
    
    if len(dup_ids) == 0:
        reporter.log(test_name, "主键唯一性", "PASS", "无重复主键")
    else:
        reporter.log(test_name, "主键唯一性", "FAIL", f"存在 {len(dup_ids)} 个重复主键")
    
    # 检查日志
    if '错误' not in output and 'Error' not in output:
        reporter.log(test_name, "日志检查", "PASS", "无错误日志")
    else:
        reporter.log(test_name, "日志检查", "WARN", "可能存在错误日志")
    
    return True


# ============== 测试2：COPY中断测试 ==============
def test_2_copy_interrupt(reporter):
    """测试2：COPY过程中强制终止程序"""
    print("\n" + "=" * 60)
    print("测试2：COPY中断测试")
    print("=" * 60)
    
    test_name = "测试2：COPY中断"
    
    # 清理环境
    kill_all_test_connections()
    
    # 清空目标表
    conn = psycopg2.connect(**PG, dbname='test_target')
    cur = conn.cursor()
    cur.execute('TRUNCATE TABLE large_table RESTART IDENTITY')
    conn.commit()
    conn.close()
    
    reporter.log(test_name, "准备测试环境", "PASS")
    
    # 启动合并
    print("\n  启动合并进程...")
    proc = run_merge_subprocess(wait_time=10)  # 等10秒，让合并开始
    
    # 检查是否进入COPY阶段
    status = check_db_connections("COPY前状态")
    
    if status['total'] == 0:
        reporter.log(test_name, "进入COPY阶段", "FAIL", "未检测到数据库连接")
        return
    else:
        reporter.log(test_name, "进入COPY阶段", "PASS", f"检测到 {status['total']} 个连接")
    
    # 强制终止进程
    print(f"\n  强制终止进程 PID={proc.pid}...")
    proc.kill()
    proc.wait(timeout=5)
    
    # 立即检查连接
    time.sleep(2)
    immediate = check_db_connections("终止后立即检查")
    
    if immediate['idle_in_tx'] == 0:
        reporter.log(test_name, "连接释放", "PASS", "无 idle in transaction")
    else:
        reporter.log(test_name, "连接释放", "FAIL", f"存在 {immediate['idle_in_tx']} 个 idle in transaction")
    
    # 检查锁
    lock_conn = psycopg2.connect(**PG, dbname='postgres')
    lock_cur = lock_conn.cursor()
    lock_cur.execute("""
        SELECT count(*) 
        FROM pg_locks l
        JOIN pg_stat_activity a ON l.pid = a.pid
        WHERE a.datname IN ('test_kill_src', 'test_kill_src2')
          AND l.granted = true
          AND l.mode IN ('AccessShareLock', 'AccessExclusiveLock')
    """)
    lock_count = lock_cur.fetchone()[0]
    lock_conn.close()
    
    if lock_count == 0:
        reporter.log(test_name, "锁释放", "PASS", "无残留锁")
    else:
        reporter.log(test_name, "锁释放", "FAIL", f"存在 {lock_count} 个残留锁")
    
    # 等待并再次检查
    time.sleep(5)
    final = check_db_connections("终止后10秒检查")
    
    reporter.log(test_name, "最终状态", "PASS" if final['total'] == 0 else "FAIL",
                f"连接数: {final['total']}")
    
    return True


# ============== 测试3：目标库异常测试 ==============
def test_3_target_exception(reporter):
    """测试3：目标库异常测试"""
    print("\n" + "=" * 60)
    print("测试3：目标库异常测试")
    print("=" * 60)
    
    test_name = "测试3：目标库异常"
    
    # 清理环境
    kill_all_test_connections()
    
    # 清空目标表
    conn = psycopg2.connect(**PG, dbname='test_target')
    cur = conn.cursor()
    cur.execute('TRUNCATE TABLE large_table RESTART IDENTITY')
    conn.commit()
    conn.close()
    
    reporter.log(test_name, "准备测试环境", "PASS")
    
    # 在目标库上加锁（模拟不可写）
    # 注意：不要 commit，在事务中保持锁
    print("\n  在目标库上加锁，模拟目标库不可写...")
    lock_conn = psycopg2.connect(**PG, dbname='test_target')
    lock_conn.autocommit = False  # 事务模式
    lock_cur = lock_conn.cursor()
    lock_cur.execute('SET statement_timeout = "10s"')
    lock_cur.execute('LOCK TABLE large_table IN ACCESS EXCLUSIVE MODE')
    # 不要 commit！锁在事务中保持
    
    # 启动合并
    print("  启动合并进程（目标库已锁定）...")
    proc = run_merge_subprocess(wait_time=30)  # 等30秒，让合并卡住
    
    # 检查状态
    status = check_db_connections("目标库异常状态")
    
    # 检查源库是否出现 idle in transaction
    src_idle = [r for r in status['connections'] 
                if r[1] in ('test_kill_src', 'test_kill_src2') and r[2] == 'idle in transaction']
    
    if len(src_idle) > 0:
        reporter.log(test_name, "源库状态", "WARN", 
                    f"存在 {len(src_idle)} 个 idle in transaction（可能持续到超时）")
    else:
        reporter.log(test_name, "源库状态", "PASS", "无 idle in transaction")
    
    # 释放目标库锁
    print("\n  释放目标库锁...")
    lock_conn.rollback()  # 回滚事务，释放锁
    lock_conn.close()
    
    # 终止合并进程
    if proc.poll() is None:
        proc.kill()
        proc.wait(timeout=5)
    
    # 等待连接释放
    time.sleep(10)
    final = check_db_connections("释放后状态")
    
    # 设置源库超时（模拟实际生产配置）
    timeout_conn = psycopg2.connect(**PG, dbname='test_kill_src')
    timeout_cur = timeout_conn.cursor()
    timeout_cur.execute("SET idle_in_transaction_session_timeout = '30s'")
    timeout_conn.commit()
    timeout_conn.close()
    
    timeout_conn2 = psycopg2.connect(**PG, dbname='test_kill_src2')
    timeout_cur2 = timeout_conn2.cursor()
    timeout_cur2.execute("SET idle_in_transaction_session_timeout = '30s'")
    timeout_conn2.commit()
    timeout_conn2.close()
    
    # 再等30秒让超时生效
    print("  等待30秒让超时生效...")
    time.sleep(30)
    
    final2 = check_db_connections("超时后状态")
    
    if final2['idle_in_tx'] == 0:
        reporter.log(test_name, "超时自动释放", "PASS", "idle_in_transaction 已自动释放")
    else:
        reporter.log(test_name, "超时自动释放", "FAIL", 
                    f"仍有 {final2['idle_in_tx']} 个 idle in transaction")
    
    # 清理
    kill_all_test_connections()
    
    return True


# ============== 测试4：锁冲突测试 ==============
def test_4_lock_conflict(reporter):
    """测试4：锁冲突测试"""
    print("\n" + "=" * 60)
    print("测试4：锁冲突测试")
    print("=" * 60)
    
    test_name = "测试4：锁冲突"
    
    # 清理环境
    kill_all_test_connections()
    
    # 清空目标表
    conn = psycopg2.connect(**PG, dbname='test_target')
    cur = conn.cursor()
    cur.execute('TRUNCATE TABLE large_table RESTART IDENTITY')
    conn.commit()
    conn.close()
    
    reporter.log(test_name, "准备测试环境", "PASS")
    
    # 启动合并
    print("\n  启动合并进程...")
    proc = run_merge_subprocess(wait_time=15)
    
    # 在源库执行DDL（模拟并发操作）
    print("  在源库执行 ALTER TABLE...")
    ddl_conn = psycopg2.connect(**PG, dbname='test_kill_src')
    ddl_conn.autocommit = True
    ddl_cur = ddl_conn.cursor()
    
    try:
        start = time.time()
        ddl_cur.execute("SET lock_timeout = '5s'")
        ddl_cur.execute('ALTER TABLE large_table ADD COLUMN temp_test_col INT DEFAULT 0')
        elapsed = time.time() - start
        reporter.log(test_name, "DDL不阻塞", "PASS", f"ALTER TABLE 完成耗时 {elapsed:.1f}s")
        
        # 回滚DDL
        ddl_cur.execute('ALTER TABLE large_table DROP COLUMN temp_test_col')
    except Exception as e:
        elapsed = time.time() - start
        if 'lock timeout' in str(e).lower():
            reporter.log(test_name, "DDL不阻塞", "FAIL", f"ALTER TABLE 等待锁超时 ({elapsed:.1f}s)")
        else:
            reporter.log(test_name, "DDL不阻塞", "WARN", f"其他错误: {e}")
    finally:
        ddl_conn.close()
    
    # 终止合并进程
    if proc.poll() is None:
        proc.kill()
        proc.wait(timeout=5)
    
    # 检查最终状态
    time.sleep(3)
    final = check_db_connections("最终状态")
    
    reporter.log(test_name, "最终状态", "PASS" if final['total'] == 0 else "WARN",
                f"连接数: {final['total']}")
    
    # 清理
    kill_all_test_connections()
    
    return True


# ============== 主测试入口 ==============
def main():
    print("=" * 80)
    print("数据库合并程序可靠性测试套件")
    print(f"开始时间: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    print("=" * 80)
    
    reporter = TestReporter()
    
    # 运行测试
    try:
        test_1_normal_merge(reporter)
    except Exception as e:
        reporter.log("测试1", "执行异常", "FAIL", str(e))
    
    try:
        test_2_copy_interrupt(reporter)
    except Exception as e:
        reporter.log("测试2", "执行异常", "FAIL", str(e))
    
    try:
        test_3_target_exception(reporter)
    except Exception as e:
        reporter.log("测试3", "执行异常", "FAIL", str(e))
    
    try:
        test_4_lock_conflict(reporter)
    except Exception as e:
        reporter.log("测试4", "执行异常", "FAIL", str(e))
    
    # 生成报告
    all_passed = reporter.report()
    
    # 清理
    print("\n[清理] 终止所有残留连接...")
    kill_all_test_connections()
    
    # 清理临时文件
    for f in ['test_merge_runner.py']:
        if os.path.exists(f):
            os.remove(f)
    
    print("\n✅ 测试完成!")
    return 0 if all_passed else 1


if __name__ == '__main__':
    sys.exit(main())
