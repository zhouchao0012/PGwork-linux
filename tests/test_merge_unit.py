import os
import subprocess
import textwrap

import pytest

import merge


class FakeCursor:
    def __init__(self, rows=None, fetchone_values=None, rowcount=0):
        self.rows = list(rows or [])
        self.fetchone_values = list(fetchone_values or [])
        self.rowcount = rowcount
        self.executed = []
        self.copy_calls = []
        self.itersize = None

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def execute(self, sql, params=None):
        self.executed.append((sql, params))

    def fetchmany(self, size):
        if not self.rows:
            return []
        batch = self.rows[:size]
        self.rows = self.rows[size:]
        return batch

    def fetchone(self):
        if self.fetchone_values:
            return self.fetchone_values.pop(0)
        return [0]

    def copy_from(self, buffer, table, columns=None):
        self.copy_calls.append((table, tuple(columns or ()), buffer.getvalue()))

    def close(self):
        pass


class FakeConnection:
    def __init__(self, cursor_factory=None):
        self.cursor_factory = cursor_factory or (lambda *args, **kwargs: FakeCursor())
        self.commits = 0
        self.rollbacks = 0
        self.closed = 0
        self.cursor_calls = []

    def cursor(self, *args, **kwargs):
        self.cursor_calls.append((args, kwargs))
        return self.cursor_factory(*args, **kwargs)

    def commit(self):
        self.commits += 1

    def rollback(self):
        self.rollbacks += 1

    def close(self):
        self.closed = 1


def test_spool_source_rows_rolls_back_and_maps_target_rows():
    merge.clear_stop_flag()
    source_cursor = FakeCursor(rows=[(1, "a"), (2, "b")])
    source = FakeConnection(lambda *args, **kwargs: source_cursor)

    tmp_path, rows_read, stopped = merge._spool_source_rows_to_tempfile(
        source,
        tbl="sample",
        source_id="src1",
        select_col_names=["id", "name"],
        src_col_set={"id", "name"},
        union_col_names=["id", "name", "missing_col", "source_id"],
        batch_size=10,
        fetch_size=2,
        pk_cols=["id"],
    )

    try:
        assert rows_read == 2
        assert stopped is False
        assert source.rollbacks == 1
        assert source_cursor.executed[0][0].startswith('SELECT DISTINCT ON ("id")')
        assert list(merge._iter_spooled_batches(tmp_path)) == [
            [(1, "a", None, "src1"), (2, "b", None, "src1")]
        ]
    finally:
        os.unlink(tmp_path)


def test_copy_table_data_writes_target_only_after_source_spool(monkeypatch, tmp_path):
    order = []
    spool_file = tmp_path / "rows.pkl"
    with spool_file.open("wb") as fh:
        import pickle

        pickle.dump([(1, "a", "src1"), (2, "b", "src1")], fh)

    def fake_spool(*args, **kwargs):
        order.append("source_spooled_and_released")
        return str(spool_file), 2, False

    target_cursor = FakeCursor()
    target = FakeConnection(lambda *args, **kwargs: target_cursor)
    monkeypatch.setattr(merge, "_spool_source_rows_to_tempfile", fake_spool)

    rows = merge._copy_table_data(
        FakeConnection(),
        target,
        tbl="sample",
        source_id="src1",
        select_col_names=["id", "name"],
        src_col_set={"id", "name"},
        union_col_names=["id", "name", "source_id"],
        missing_col_names=[],
        json_col_names=set(),
        batch_size=10,
        fetch_size=10,
        pk_cols=["id"],
        target_tbl="stage_sample",
    )

    assert rows == 2
    assert order == ["source_spooled_and_released"]
    assert target.commits == 1
    assert target_cursor.copy_calls[0][0] == "stage_sample"
    assert target_cursor.copy_calls[0][1] == ("id", "name", "source_id")


def test_publish_stage_table_uses_bounded_transaction():
    cursor = FakeCursor(rowcount=2)
    target = FakeConnection(lambda *args, **kwargs: cursor)

    deleted, inserted = merge._publish_stage_table(
        target,
        tbl="final_table",
        stage_tbl="stage_table",
        insert_cols=["id", "name", "source_id"],
        delete_condition="source_id = %s",
        delete_params=("src1",),
        expected_rows=2,
    )

    sqls = [sql for sql, _params in cursor.executed]
    assert sqls[0] == "SET LOCAL lock_timeout = '5000ms'"
    assert sqls[1] == "SET LOCAL statement_timeout = '300000ms'"
    assert sqls[2].startswith('DELETE FROM "final_table"')
    assert sqls[3].startswith('INSERT INTO "final_table"')
    assert target.commits == 1
    assert target.rollbacks == 0
    assert (deleted, inserted) == (2, 2)


def test_checkpoint_save_load_remove_is_atomic(monkeypatch, tmp_path):
    checkpoint = tmp_path / "checkpoint.json"
    monkeypatch.setattr(merge, "_checkpoint_path", lambda _config: str(checkpoint))

    merge._save_checkpoint({}, "src1", "table_a")
    merge._save_checkpoint({}, "src1", "table_b")
    merge._save_checkpoint({}, "src1", "table_a")

    assert merge._load_checkpoint({}) == {"src1": ["table_a", "table_b"]}

    merge._remove_checkpoint({})
    assert not checkpoint.exists()


def test_run_merge_once_skips_when_merge_lock_is_busy(monkeypatch):
    calls = []

    monkeypatch.setattr(merge, "reset_logging", lambda prefix: calls.append(("reset", prefix)))
    monkeypatch.setattr(merge, "_try_acquire_merge_lock", lambda config: False)
    monkeypatch.setattr(merge, "_try_acquire_database_merge_lock", lambda config: pytest.fail("database lock must not run when file lock is busy"))
    monkeypatch.setattr(merge, "_release_merge_lock", lambda: calls.append(("release", None)))
    monkeypatch.setattr(merge, "_release_database_merge_lock", lambda: calls.append(("db_release", None)))
    monkeypatch.setattr(merge, "send_notification", lambda *args, **kwargs: calls.append(("notify", kwargs)))
    monkeypatch.setattr(
        merge,
        "discover_common_tables",
        lambda config: pytest.fail("discover_common_tables must not run when lock is busy"),
    )

    merge.run_merge_once({"notification": {"enabled": False}}, log_prefix="unit", resume=False)

    assert ("reset", "unit") in calls
    assert ("release", None) in calls
    assert ("db_release", None) in calls
    notify = [item for item in calls if item[0] == "notify"][0][1]
    assert notify["success"] is True
    assert notify["verify_pass"] is True


def test_connect_pg_passes_application_name_and_keepalives(monkeypatch):
    captured = {}

    class FakePsycopgConnection:
        autocommit = None

    def fake_connect(**kwargs):
        captured.update(kwargs)
        return FakePsycopgConnection()

    monkeypatch.setattr(merge.psycopg2, "connect", fake_connect)

    conn = merge.connect_pg(
        {
            "host": "localhost",
            "port": 5432,
            "user": "postgres",
            "password": "secret",
            "dbname": "unity",
            "source_id": "hangzhou",
        },
        connect_timeout=7,
    )

    assert conn.autocommit is False
    assert captured["application_name"] == "PGworkMerge:hangzhou:unity"
    assert captured["connect_timeout"] == 7
    assert captured["keepalives"] == 1


def test_connect_pg_can_enforce_readonly_session(monkeypatch):
    captured = {}

    class FakePsycopgConnection:
        autocommit = None

        def set_session(self, **kwargs):
            captured["set_session"] = kwargs

    monkeypatch.setattr(merge.psycopg2, "connect", lambda **kwargs: FakePsycopgConnection())

    conn = merge.connect_pg(
        {
            "host": "localhost",
            "port": 5432,
            "user": "postgres",
            "password": "secret",
            "dbname": "unity",
            "source_id": "hangzhou",
        },
        connect_timeout=7,
        readonly=True,
    )

    assert conn.autocommit is False
    assert captured["set_session"] == {"readonly": True, "autocommit": False}


def test_serial_primary_key_is_preserved_for_incremental_identity():
    table_info = {
        "union_columns": [
            ("id", "INTEGER", "NO", "nextval('src_id_seq'::regclass)"),
            ("value", "INTEGER", "YES", None),
        ],
        "pk_columns": ["id"],
        "missing_columns": {},
    }

    sql, _use_row_hash = merge.build_target_create_sql("sample", table_info)

    assert '"id" INTEGER NOT NULL' in sql
    assert "nextval('src_id_seq'" not in sql
    # 所有 SERIAL 列保留源库原始值，不排除任何列
    assert merge._target_insert_columns(["id", "value"], set()) == ["id", "value", "source_id"]
    assert merge._build_target_row_values(
        (7, 42),
        ["id", "value"],
        {"id", "value"},
        ["id", "value"],
        "src1",
        serial_cols=set(),
        pk_cols=["id"],
    ) == (7, 42, "src1")


def test_non_primary_serial_column_preserves_source_value():
    """非主键 SERIAL 列也保留源库原始值，不排除。source_id 消除了跨源冲突。"""
    table_info = {
        "union_columns": [
            ("id", "INTEGER", "NO", None),
            ("line_no", "INTEGER", "NO", "nextval('src_line_seq'::regclass)"),
            ("value", "INTEGER", "YES", None),
        ],
        "pk_columns": ["id"],
        "missing_columns": {},
    }

    _sql, _use_row_hash = merge.build_target_create_sql("sample", table_info)

    # 所有列都保留，包括非主键 SERIAL 列
    assert merge._target_insert_columns(["id", "line_no", "value"], set()) == [
        "id",
        "line_no",
        "value",
        "source_id",
    ]


def test_discover_common_tables_stops_when_source_schema_probe_fails(monkeypatch):
    config = {
        "merge": {"connect_timeout": 1},
        "sources": [
            {
                "source_id": "src1",
                "host": "localhost",
                "port": 5432,
                "user": "u",
                "password": "p",
                "dbname": "s1",
            }
        ],
    }

    monkeypatch.setattr(merge, "connect_pg", lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("down")))

    with pytest.raises(RuntimeError, match="Schema 探测失败"):
        merge.discover_common_tables(config)


def test_load_config_accepts_legacy_timeout_and_scheduler_keys(tmp_path):
    config_file = tmp_path / "config.yaml"
    config_file.write_text(
        textwrap.dedent(
            """
            target:
              host: localhost
              port: 5432
              user: postgres
              dbname: target_db
            sources:
              - source_id: src1
                host: localhost
                port: 5432
                user: postgres
                dbname: source_db
            merge:
              batch_size: 100
              fetch_size: 50
              timeout: 9
            scheduler:
              enabled: false
              interval_hours: 2
            """
        ),
        encoding="utf-8",
    )

    config = merge.load_config(str(config_file))

    assert config["merge"]["connect_timeout"] == 9
    assert config["schedule"]["interval_minutes"] == 120


def test_run_merge_once_releases_lock_when_pipeline_fails(monkeypatch):
    calls = []

    monkeypatch.setattr(merge, "reset_logging", lambda prefix: None)
    monkeypatch.setattr(merge, "_try_acquire_merge_lock", lambda config: True)
    monkeypatch.setattr(merge, "_try_acquire_database_merge_lock", lambda config: True)
    monkeypatch.setattr(merge, "_release_merge_lock", lambda: calls.append("release"))
    monkeypatch.setattr(merge, "_release_database_merge_lock", lambda: calls.append("db_release"))
    monkeypatch.setattr(merge, "send_notification", lambda *args, **kwargs: calls.append(("notify", kwargs)))
    monkeypatch.setattr(merge, "discover_common_tables", lambda config: (_ for _ in ()).throw(RuntimeError("boom")))

    with pytest.raises(RuntimeError, match="boom"):
        merge.run_merge_once({"notification": {"enabled": False}}, log_prefix="unit", resume=False)

    assert "release" in calls
    assert "db_release" in calls
    assert [c for c in calls if isinstance(c, tuple)][0][1]["success"] is False


def test_run_merge_once_skips_when_database_lock_is_busy(monkeypatch):
    calls = []

    monkeypatch.setattr(merge, "reset_logging", lambda prefix: calls.append(("reset", prefix)))
    monkeypatch.setattr(merge, "_try_acquire_merge_lock", lambda config: True)
    monkeypatch.setattr(merge, "_try_acquire_database_merge_lock", lambda config: False)
    monkeypatch.setattr(merge, "_release_merge_lock", lambda: calls.append(("release", None)))
    monkeypatch.setattr(merge, "_release_database_merge_lock", lambda: calls.append(("db_release", None)))
    monkeypatch.setattr(merge, "send_notification", lambda *args, **kwargs: calls.append(("notify", kwargs)))
    monkeypatch.setattr(
        merge,
        "discover_common_tables",
        lambda config: pytest.fail("discover_common_tables must not run when database lock is busy"),
    )

    merge.run_merge_once({"notification": {"enabled": False}}, log_prefix="unit", resume=False)

    assert ("release", None) in calls
    assert ("db_release", None) in calls
    notify = [item for item in calls if item[0] == "notify"][0][1]
    assert notify["success"] is True
    assert notify["verify_pass"] is True


def test_database_lock_id_is_stable_signed_bigint():
    config = {
        "target": {"host": "localhost", "port": 5432, "dbname": "target_db"}
    }

    lock_id = merge._database_lock_id(config)

    assert lock_id == merge._database_lock_id(config)
    assert -(2**63) <= lock_id < 2**63
