"""
PGworkMerge 安全关键路径静态测试。

这些测试不连接数据库，用于防止以下事故复发：
- EXE 模式在 GUI 进程内用非 daemon 线程直接跑合并，关闭窗口后进程残留。
- COPY 路径边读源库边等目标库，导致源库 idle in transaction 长时间持锁。
- 增量 MAX 查询或 fallback INSERT 重新引入源库长事务。
- GUI 停止按钮只设置本进程 stop flag，没有终止手动/定时 worker 子进程。
- 数据库现场缺少 application_name，无法判断连接来源。
"""
import inspect
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import merge
import gui.main as gui_main


class SafetyStaticTests(unittest.TestCase):
    def test_gui_uses_worker_subprocess_entry(self):
        src = inspect.getsource(gui_main)
        self.assertIn("MERGE_WORKER_ARG", src)
        self.assertIn("_run_merge_worker_from_cli", src)
        self.assertIn("subprocess.Popen", inspect.getsource(gui_main.App._run_merge_subprocess))
        self.assertNotIn("daemon=False", inspect.getsource(gui_main.App._run_merge_direct))
        self.assertNotIn("daemon=False", inspect.getsource(gui_main.App._run_scheduled_merge_direct))

    def test_gui_close_can_terminate_worker(self):
        src = inspect.getsource(gui_main.App._on_close)
        self.assertIn("threading.Thread(target=_cleanup_worker", src)
        self.assertIn("self.after(0, self._finalize_close)", src)
        self.assertIn("_stop_schedule_thread", src)

    def test_gui_stop_button_terminates_worker_process(self):
        src = inspect.getsource(gui_main.App._stop_merge)
        selector = inspect.getsource(gui_main.App._get_active_worker_process)
        terminator = inspect.getsource(gui_main.App._terminate_worker_process_async)
        self.assertIn("merge_mod.request_stop()", src)
        self.assertIn("_get_active_worker_process", src)
        self.assertIn("schedule_process", selector)
        self.assertIn("proc.terminate()", terminator)
        self.assertIn("proc.kill()", terminator)
        self.assertIn("threading.Thread", terminator)
        self.assertNotIn("if _FROZEN:", src)

    def test_copy_releases_source_before_target_copy(self):
        src = inspect.getsource(merge._copy_table_data)
        spool = inspect.getsource(merge._spool_source_rows_to_tempfile)
        self.assertIn("tempfile.mkstemp", spool)
        self.assertIn("src_conn.rollback()", spool)
        self.assertIn("fetchmany", spool)
        self.assertNotIn("withhold=True", src)
        self.assertLess(spool.index("src_conn.rollback()"), spool.index("return tmp_path"))
        self.assertLess(src.index("_spool_source_rows_to_tempfile"), src.index("copy_from"))

    def test_connection_has_application_name(self):
        src = inspect.getsource(merge.connect_pg)
        self.assertIn("application_name", src)
        self.assertIn("PGworkMerge", src)

    def test_fallback_insert_spools_source_before_target_write(self):
        src = inspect.getsource(merge._insert_table_data)
        self.assertIn("_spool_source_rows_to_tempfile", src)
        self.assertIn("execute_batch", src)
        self.assertLess(
            src.index("_spool_source_rows_to_tempfile"),
            src.index("execute_batch"),
        )
        self.assertNotIn("with src_conn.cursor(name=", src)

    def test_incremental_max_releases_source_transaction_before_target_queries(self):
        src = inspect.getsource(merge.merge_data)

        pk_start = src.index('strategy_name == "pk_watermark"')
        time_start = src.index('strategy_name == "time_window"')
        pk_block = src[pk_start:time_start]
        time_block = src[time_start:src.index('if strategy_name == "full_refresh"', time_start)]

        for block in (pk_block, time_block):
            max_pos = block.index("current_max = cur.fetchone()[0]")
            rollback_pos = block.index("src_conn.rollback()", max_pos)
            target_query_pos = block.find("with tgt_conn.cursor()", rollback_pos)
            self.assertGreaterEqual(target_query_pos, 0)
            self.assertLess(rollback_pos, target_query_pos)


if __name__ == "__main__":
    unittest.main()
