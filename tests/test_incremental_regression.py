"""Small end-to-end regression test for pk_watermark and time_window."""
from datetime import datetime, timedelta
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import psycopg2

import merge


PG = dict(host="localhost", port=5432, user="postgres", password="199906")
DBS = ("pgwork_inc_src1", "pgwork_inc_src2", "pgwork_inc_tgt")


def connect(dbname):
    return psycopg2.connect(**PG, dbname=dbname)


def recreate_databases():
    conn = connect("postgres")
    conn.autocommit = True
    try:
        with conn.cursor() as cur:
            for dbname in DBS:
                cur.execute(
                    "SELECT pg_terminate_backend(pid) "
                    "FROM pg_stat_activity WHERE datname = %s AND pid <> pg_backend_pid()",
                    (dbname,),
                )
                cur.execute(f'DROP DATABASE IF EXISTS "{dbname}"')
                cur.execute(f'CREATE DATABASE "{dbname}"')
    finally:
        conn.close()


def create_source(dbname, source_id):
    now = datetime.now().replace(microsecond=0)
    conn = connect(dbname)
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                CREATE TABLE energy_report (
                    id integer PRIMARY KEY,
                    energy_value integer NOT NULL,
                    status text
                )
                """
            )
            cur.execute(
                """
                CREATE TABLE mix_alarm (
                    id integer PRIMARY KEY,
                    collect_time timestamp NOT NULL,
                    message text
                )
                """
            )
            for row_id in (1, 2):
                cur.execute(
                    "INSERT INTO energy_report VALUES (%s, %s, %s)",
                    (row_id, row_id * 10, f"{source_id}-initial"),
                )
                cur.execute(
                    "INSERT INTO mix_alarm VALUES (%s, %s, %s)",
                    (row_id, now - timedelta(minutes=row_id), f"{source_id}-alarm-{row_id}"),
                )
        conn.commit()
    finally:
        conn.close()


def append_incremental_rows(dbname, source_id):
    now = datetime.now().replace(microsecond=0)
    conn = connect(dbname)
    try:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO energy_report VALUES (3, 30, %s)",
                (f"{source_id}-new",),
            )
            cur.execute(
                "UPDATE energy_report SET status = %s WHERE id = 2",
                (f"{source_id}-old-row-updated",),
            )
            cur.execute(
                "INSERT INTO mix_alarm VALUES (3, %s, %s)",
                (now, f"{source_id}-new-alarm"),
            )
            cur.execute(
                "UPDATE mix_alarm SET message = %s WHERE id = 1",
                (f"{source_id}-alarm-updated",),
            )
        conn.commit()
    finally:
        conn.close()


def build_config():
    source_template = {
        "host": "localhost",
        "port": 5432,
        "user": "postgres",
        "password": "199906",
    }
    sources = []
    for source_id, dbname in (("src1", DBS[0]), ("src2", DBS[1])):
        item = dict(source_template)
        item.update({"source_id": source_id, "dbname": dbname})
        sources.append(item)

    target = dict(source_template)
    target["dbname"] = DBS[2]
    return {
        "sources": sources,
        "target": target,
        "merge": {"batch_size": 2, "fetch_size": 2, "connect_timeout": 10},
        "incremental": {
            "enabled": True,
            "default_strategy": "full_refresh",
            "default_lookback_hours": 72,
            "tables": {
                "energy_report": {
                    "strategy": "pk_watermark",
                    "key_column": "id",
                },
                "mix_alarm": {
                    "strategy": "time_window",
                    "time_column": "collect_time",
                    "lookback_hours": 72,
                },
            },
        },
        "notification": {"enabled": False},
        "schedule": {"enabled": False},
    }


def query_target(sql, params=()):
    conn = connect(DBS[2])
    try:
        with conn.cursor() as cur:
            cur.execute(sql, params)
            return cur.fetchall()
    finally:
        conn.close()


def assert_no_merge_connections():
    conn = connect("postgres")
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT count(*) FROM pg_stat_activity "
                "WHERE application_name LIKE 'PGworkMerge:%'"
            )
            count = cur.fetchone()[0]
            assert count == 0, f"残留合并连接: {count}"
    finally:
        conn.close()


def main():
    recreate_databases()
    try:
        create_source(DBS[0], "src1")
        create_source(DBS[1], "src2")
        config = build_config()

        merge.clear_stop_flag()
        merge.run_merge_once(config, log_prefix="incremental_test", resume=False)

        assert query_target(
            'SELECT count(*) FROM "energy_report"'
        )[0][0] == 4
        assert query_target(
            'SELECT count(*) FROM "mix_alarm"'
        )[0][0] == 4
        assert_no_merge_connections()

        append_incremental_rows(DBS[0], "src1")
        append_incremental_rows(DBS[1], "src2")

        merge.clear_stop_flag()
        merge.run_merge_once(config, log_prefix="incremental_test", resume=False)

        assert query_target(
            'SELECT count(*) FROM "energy_report"'
        )[0][0] == 6
        assert query_target(
            'SELECT status FROM "energy_report" WHERE source_id = %s AND id = 2',
            ("src1",),
        )[0][0] == "src1-initial", "pk_watermark 不应同步旧 ID 更新"
        assert query_target(
            'SELECT count(*) FROM "mix_alarm"'
        )[0][0] == 6
        assert query_target(
            'SELECT message FROM "mix_alarm" WHERE source_id = %s AND id = 1',
            ("src1",),
        )[0][0] == "src1-alarm-updated"
        assert query_target(
            'SELECT count(*) FROM "__pgwork_incremental_state"'
        )[0][0] == 4
        assert_no_merge_connections()
        print("incremental regression: PASS")
    finally:
        conn = connect("postgres")
        conn.autocommit = True
        try:
            with conn.cursor() as cur:
                for dbname in DBS:
                    cur.execute(
                        "SELECT pg_terminate_backend(pid) "
                        "FROM pg_stat_activity WHERE datname = %s AND pid <> pg_backend_pid()",
                        (dbname,),
                    )
                    cur.execute(f'DROP DATABASE IF EXISTS "{dbname}"')
        finally:
            conn.close()


if __name__ == "__main__":
    main()
