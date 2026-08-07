from datetime import datetime

import merge


class FakeCursor:
    def __init__(self, fetchone_values=None):
        self.fetchone_values = list(fetchone_values or [])
        self.executed = []
        self.rowcount = 0

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def execute(self, sql, params=None):
        self.executed.append((sql, params))

    def fetchone(self):
        if self.fetchone_values:
            return self.fetchone_values.pop(0)
        return [0]

    def close(self):
        pass


class FakeConnection:
    def __init__(self, name, cursor_factory=None):
        self.name = name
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


def base_config(strategy):
    return {
        "sources": [
            {
                "source_id": "src1",
                "host": "localhost",
                "port": 5432,
                "user": "postgres",
                "password": "pw",
                "dbname": "src_db",
            }
        ],
        "target": {
            "host": "localhost",
            "port": 5432,
            "user": "postgres",
            "password": "pw",
            "dbname": "tgt_db",
        },
        "merge": {"batch_size": 100, "fetch_size": 50, "connect_timeout": 10},
        "incremental": {
            "enabled": True,
            "default_strategy": "full_refresh",
            "default_lookback_hours": 72,
            "tables": {"energy_report": strategy},
        },
        "notification": {"enabled": False},
        "schedule": {"enabled": False},
    }


def common_tables():
    return {
        "energy_report": {
            "union_columns": [
                ("id", "INTEGER", "NO", None),
                ("value", "INTEGER", "YES", None),
                ("source_id", "TEXT", "YES", None),
            ],
            "columns": {
                "src1": [
                    ("id", "INTEGER", "NO", None),
                    ("value", "INTEGER", "YES", None),
                ]
            },
            "pk_columns": ["id"],
            "estimated_rows": {"src1": 2},
        }
    }


def patch_merge_data_boilerplate(monkeypatch):
    monkeypatch.setattr(merge, "ensure_incremental_state_table", lambda conn: None)
    monkeypatch.setattr(merge, "init_merge_status_table", lambda conn: None)
    monkeypatch.setattr(merge, "update_merge_status", lambda *args, **kwargs: None)
    monkeypatch.setattr(merge, "_save_checkpoint", lambda *args, **kwargs: None)
    monkeypatch.setattr(merge, "_remove_checkpoint", lambda *args, **kwargs: None)
    merge.clear_stop_flag()


def test_pk_watermark_incremental_uses_stage_window_and_saves_watermark(monkeypatch):
    patch_merge_data_boilerplate(monkeypatch)
    target = FakeConnection("target")
    source_max_cursor = FakeCursor(fetchone_values=[[3]])
    source = FakeConnection("source", lambda *args, **kwargs: source_max_cursor)
    connections = [target, source]

    connect_calls = []

    def fake_connect(info, timeout, **kwargs):
        connect_calls.append((info["dbname"], kwargs))
        return connections.pop(0)

    monkeypatch.setattr(merge, "connect_pg", fake_connect)
    monkeypatch.setattr(
        merge,
        "load_incremental_watermark",
        lambda conn, source_id, table_name: {"watermark_value": "1"},
    )

    saved_watermarks = []
    monkeypatch.setattr(
        merge,
        "save_incremental_watermark",
        lambda conn, source_id, table_name, strategy, value: saved_watermarks.append(
            (source_id, table_name, strategy, value)
        ),
    )

    stage_calls = []
    monkeypatch.setattr(
        merge,
        "_stage_and_publish_table_data",
        lambda *args, **kwargs: stage_calls.append(kwargs) or (2, 2),
    )

    stats = merge.merge_data(
        base_config({"strategy": "pk_watermark", "key_column": "id"}),
        common_tables(),
        resume=False,
    )

    assert stats["src1"]["energy_report"] == 2
    assert connect_calls == [("tgt_db", {}), ("src_db", {"readonly": True})]
    assert source.rollbacks >= 2
    assert source.closed == 1
    assert target.closed == 1
    assert stage_calls[0]["where_clause"] == '"id" > %s AND "id" <= %s'
    assert stage_calls[0]["where_params"] == (1, 3)
    assert stage_calls[0]["delete_condition"] == 'source_id = %s AND "id" > %s AND "id" <= %s'
    assert stage_calls[0]["delete_params"] == ("src1", 1, 3)
    assert saved_watermarks == [("src1", "energy_report", "pk_watermark", 3)]


def test_time_window_incremental_uses_stage_and_rewrites_window(monkeypatch):
    patch_merge_data_boilerplate(monkeypatch)
    target = FakeConnection("target")
    current_max = datetime(2026, 8, 4, 9, 0, 0)
    old_watermark = datetime(2026, 8, 4, 8, 0, 0)
    source_max_cursor = FakeCursor(fetchone_values=[[current_max]])
    source = FakeConnection("source", lambda *args, **kwargs: source_max_cursor)
    connections = [target, source]

    connect_calls = []

    def fake_connect(info, timeout, **kwargs):
        connect_calls.append((info["dbname"], kwargs))
        return connections.pop(0)

    monkeypatch.setattr(merge, "connect_pg", fake_connect)
    monkeypatch.setattr(
        merge,
        "load_incremental_watermark",
        lambda conn, source_id, table_name: {"watermark_value": old_watermark},
    )

    saved_watermarks = []
    monkeypatch.setattr(
        merge,
        "save_incremental_watermark",
        lambda conn, source_id, table_name, strategy, value: saved_watermarks.append(
            (source_id, table_name, strategy, value)
        ),
    )

    stage_calls = []
    monkeypatch.setattr(
        merge,
        "_stage_and_publish_table_data",
        lambda *args, **kwargs: stage_calls.append(kwargs) or (2, 2),
    )

    cfg = base_config(
        {
            "strategy": "time_window",
            "time_column": "id",
            "lookback_hours": 72,
        }
    )
    stats = merge.merge_data(cfg, common_tables(), resume=False)

    assert stats["src1"]["energy_report"] == 2
    assert connect_calls == [("tgt_db", {}), ("src_db", {"readonly": True})]
    assert source.rollbacks >= 2
    assert stage_calls[0]["where_clause"] == '"id" >= %s AND "id" <= %s'
    assert stage_calls[0]["where_params"][1] == current_max
    assert stage_calls[0]["delete_condition"] == 'source_id = %s AND "id" >= %s AND "id" <= %s'
    assert stage_calls[0]["delete_params"][0] == "src1"
    assert stage_calls[0]["delete_params"][2] == current_max
    assert saved_watermarks == [("src1", "energy_report", "time_window", current_max)]


def test_resume_skips_completed_source_without_opening_source_connection(monkeypatch):
    patch_merge_data_boilerplate(monkeypatch)
    target = FakeConnection("target")
    connect_calls = []

    def fake_connect(info, timeout, **kwargs):
        connect_calls.append((info["dbname"], kwargs))
        return target

    monkeypatch.setattr(merge, "connect_pg", fake_connect)
    monkeypatch.setattr(merge, "_load_checkpoint", lambda config: {"src1": ["energy_report"]})
    monkeypatch.setattr(
        merge,
        "_stage_and_publish_table_data",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("completed table must be skipped")),
    )

    stats = merge.merge_data(
        base_config({"strategy": "pk_watermark", "key_column": "id"}),
        common_tables(),
        resume=True,
    )

    assert connect_calls == [("tgt_db", {})]
    assert stats["src1"]["_skipped"] is True
    assert stats["src1"]["energy_report"] == 0
    assert target.closed == 1
