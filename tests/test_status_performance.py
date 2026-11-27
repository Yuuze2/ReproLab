"""Polling keeps latest timestamp semantics while using bounded index seeks."""

import sqlite3

from fastapi.testclient import TestClient

from reprolab.core import Settings
from reprolab.store import Store
from reprolab.viewer import create_app


def test_status_handles_empty_foreign_and_out_of_order_events(tmp_path):
    store = Store(Settings(home=tmp_path))
    run = store.create("task", {"repository": "fixture/demo", "buggy": "a" * 40})
    with store.connect() as db:
        db.execute("DELETE FROM events WHERE run_id=?", (run,))
    with TestClient(create_app(store)) as client:
        empty = client.get(f"/runs/{run}/status").json()
        assert empty["last_event_seq"] == 0
        assert empty["updated_at"] == store.run(run)["created"]
        with store.connect() as db:
            db.executemany(
                "INSERT INTO events(run_id,at,kind,value) VALUES(?,?,?,?)",
                [
                    (run, "2090-01-02", "tool", "{}"),
                    (run, "2090-01-01", "tool", "{}"),
                    ("foreign", "2099-01-01", "tool", "{}"),
                ],
            )
            expected = db.execute("SELECT MAX(seq) FROM events WHERE run_id=?", (run,)).fetchone()[0]
        response = client.get(f"/runs/{run}/status")
        assert response.status_code == 200
        assert response.json() == {
            "status": "prepared",
            "last_event_seq": expected,
            "updated_at": "2090-01-02",
        }


def test_existing_event_database_gets_covering_indexes(tmp_path):
    with sqlite3.connect(tmp_path / "state.sqlite") as db:
        db.execute(
            "CREATE TABLE events(seq INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT, at TEXT, kind TEXT, value TEXT)"
        )
        db.execute("INSERT INTO events(run_id,at,kind,value) VALUES('old','2090','tool','{}')")
    store = Store(Settings(home=tmp_path))
    Store(Settings(home=tmp_path))  # startup migration is idempotent
    with store.connect() as db:
        assert db.execute("SELECT COUNT(*) FROM events").fetchone()[0] == 1
        for field in ["seq", "at"]:
            plan = [
                row[3]
                for row in db.execute(
                    f"EXPLAIN QUERY PLAN SELECT MAX({field}) FROM events WHERE run_id=?",
                    ("old",),
                )
            ]
            assert any(f"COVERING INDEX events_run_{field}" in row for row in plan), plan
