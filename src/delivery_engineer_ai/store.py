"""What the agent remembers: one record per chat thread, plus seen event ids."""

from __future__ import annotations

import sqlite3
import threading
import time
from dataclasses import dataclass, fields
from enum import StrEnum
from pathlib import Path
from typing import Any


class State(StrEnum):
    INTAKE = "intake"  # talking to the requester, no ticket yet
    WORKING = "working"  # ticket exists, the change is being written
    MR_OPEN = "mr_open"  # merge request open, waiting for CI and review
    MERGED = "merged"  # a person merged it, the pipeline is deploying
    DONE = "done"  # reached the last environment
    NEEDS_HUMAN = "needs_human"  # the agent stopped and asked for a person
    CANCELLED = "cancelled"


@dataclass(frozen=True)
class Request:
    id: int
    channel: str
    thread_ts: str
    requester: str
    state: State
    title: str
    jira_key: str
    branch: str
    mr_iid: int
    mr_url: str
    merge_sha: str
    clarify_rounds: int
    repair_attempts: int
    deployed_to: str  # comma separated environments that finished successfully
    changed_paths: str  # newline separated paths the agent committed so far


_COLUMNS = [f.name for f in fields(Request)]

_SCHEMA = """
CREATE TABLE IF NOT EXISTS requests (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    channel TEXT NOT NULL,
    thread_ts TEXT NOT NULL,
    requester TEXT NOT NULL,
    state TEXT NOT NULL,
    title TEXT NOT NULL DEFAULT '',
    jira_key TEXT NOT NULL DEFAULT '',
    branch TEXT NOT NULL DEFAULT '',
    mr_iid INTEGER NOT NULL DEFAULT 0,
    mr_url TEXT NOT NULL DEFAULT '',
    merge_sha TEXT NOT NULL DEFAULT '',
    clarify_rounds INTEGER NOT NULL DEFAULT 0,
    repair_attempts INTEGER NOT NULL DEFAULT 0,
    deployed_to TEXT NOT NULL DEFAULT '',
    changed_paths TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL,
    UNIQUE (channel, thread_ts)
);
CREATE TABLE IF NOT EXISTS seen (
    key TEXT PRIMARY KEY,
    seen_at REAL NOT NULL
);
"""


def _row(row: sqlite3.Row) -> Request:
    values: dict[str, Any] = {name: row[name] for name in _COLUMNS}
    values["state"] = State(values["state"])
    return Request(**values)


class Store:
    """SQLite, one connection, every call under a lock.

    The calls are short and the agent runs as one process, which is enough for
    a reference. A real deployment with several replicas needs a shared
    database (the schema is plain SQL and moves to Postgres as it is).
    """

    def __init__(self, path: str) -> None:
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(path, check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._lock = threading.Lock()
        with self._lock:
            self._db.executescript(_SCHEMA)

    def create(self, channel: str, thread_ts: str, requester: str) -> Request:
        with self._lock:
            self._db.execute(
                "INSERT INTO requests"
                " (channel, thread_ts, requester, state, created_at)"
                " VALUES (?, ?, ?, ?, ?)",
                (channel, thread_ts, requester, State.INTAKE.value, time.time()),
            )
            self._db.commit()
        found = self.by_thread(channel, thread_ts)
        assert found is not None
        return found

    def _one(self, where: str, args: tuple[Any, ...]) -> Request | None:
        with self._lock:
            row = self._db.execute(
                f"SELECT * FROM requests WHERE {where} LIMIT 1", args
            ).fetchone()
        return _row(row) if row else None

    def get(self, request_id: int) -> Request | None:
        return self._one("id = ?", (request_id,))

    def by_thread(self, channel: str, thread_ts: str) -> Request | None:
        return self._one("channel = ? AND thread_ts = ?", (channel, thread_ts))

    def by_mr(self, mr_iid: int) -> Request | None:
        if not mr_iid:
            return None
        return self._one("mr_iid = ?", (mr_iid,))

    def by_branch(self, branch: str) -> Request | None:
        if not branch:
            return None
        return self._one("branch = ?", (branch,))

    def merged(self) -> list[Request]:
        """Requests whose merge request is merged and not yet deployed everywhere."""
        with self._lock:
            rows = self._db.execute(
                "SELECT * FROM requests WHERE state = ?", (State.MERGED.value,)
            ).fetchall()
        return [_row(row) for row in rows]

    def update(self, request_id: int, **changes: Any) -> Request:
        bad = (set(changes) - set(_COLUMNS)) | ({"id"} & set(changes))
        if bad:
            raise ValueError(f"cannot update {sorted(bad)}")
        if "state" in changes:
            changes["state"] = State(changes["state"]).value
        if changes:
            assignments = ", ".join(f"{name} = ?" for name in changes)
            with self._lock:
                self._db.execute(
                    f"UPDATE requests SET {assignments} WHERE id = ?",
                    (*changes.values(), request_id),
                )
                self._db.commit()
        found = self.get(request_id)
        assert found is not None
        return found

    def already_seen(self, key: str) -> bool:
        """Record `key` and say whether it had been recorded before."""
        with self._lock:
            cursor = self._db.execute(
                "INSERT OR IGNORE INTO seen (key, seen_at) VALUES (?, ?)",
                (key, time.time()),
            )
            self._db.commit()
            return cursor.rowcount == 0

    def forget(self, key: str) -> None:
        """Let `key` count as new again, for work that failed and may be retried."""
        with self._lock:
            self._db.execute("DELETE FROM seen WHERE key = ?", (key,))
            self._db.commit()
