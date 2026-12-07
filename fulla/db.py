"""Fulla's records, in one SQLite file: `fulla.db` in the data directory.

The list-shaped stores live here: facts, directives, feedback, gaps, each
group's facts, and the indexes of runs Fulla started (reminders, follow-ups,
Mac tasks, group reminders). They were JSON files, each rewritten whole
through a tmp file of a fixed name; two tool calls in one turn run on two
threads, and on 2026-12-04 a `remember` and a `forget` wrote that tmp file
at once and left `facts.json` unreadable, so every start crashed for three
days. Here every change is one transaction, threads and processes (the
`fulla-feedback` CLI) included, and a change reads the row it changes inside
the same transaction instead of rewriting a copy it held in memory.

What is not a list stays a file: the channel's state, hosts, people, each
group's record and encrypted credentials, the soul.

A connection is opened per operation and closed after it: cheap for a file
this size, and nothing is shared between threads. The first open of a data
directory imports any legacy JSON file once (`imported` records which) and
renames it `<name>.imported`, so a rollback to the JSON code finds nothing
half-moved and the file is still there to read.
"""

from __future__ import annotations

import dataclasses
import json
import logging
import sqlite3
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, ClassVar, Generic, TypeVar

logger = logging.getLogger(__name__)

FILENAME = "fulla.db"
SCHEMA_VERSION = 1

SCHEMA = [
    """CREATE TABLE facts (
        id INTEGER PRIMARY KEY, text TEXT NOT NULL, created_at TEXT NOT NULL)""",
    """CREATE TABLE directives (
        id INTEGER PRIMARY KEY, text TEXT NOT NULL, created_at TEXT NOT NULL)""",
    """CREATE TABLE feedback (
        id INTEGER PRIMARY KEY, text TEXT NOT NULL, context TEXT NOT NULL, created_at TEXT NOT NULL,
        resolved_at TEXT, outcome TEXT, note TEXT, shipped TEXT, shipped_at TEXT)""",
    """CREATE TABLE gaps (
        id INTEGER PRIMARY KEY, asked TEXT NOT NULL, missing TEXT NOT NULL, created_at TEXT NOT NULL,
        last_asked_at TEXT NOT NULL, rung INTEGER, proposal TEXT, proposed_at TEXT, resolved_at TEXT,
        note TEXT, from_feedback TEXT NOT NULL DEFAULT '[]', shipped TEXT, shipped_at TEXT)""",
    """CREATE TABLE group_facts (
        id INTEGER PRIMARY KEY, group_id TEXT NOT NULL, text TEXT NOT NULL, at TEXT NOT NULL)""",
    "CREATE INDEX group_facts_by_group ON group_facts (group_id, id)",
    # A run Fulla started, by kind, with what it was for. `scope` is the group
    # a group reminder belongs to ('' for a friend's one-to-one chat).
    """CREATE TABLE runs (
        seq INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL, scope TEXT NOT NULL DEFAULT '',
        run_id TEXT NOT NULL, entry TEXT NOT NULL, UNIQUE (kind, run_id))""",
    "CREATE TABLE imported (file TEXT PRIMARY KEY, at TEXT NOT NULL)",
]

# Columns holding a list, kept as JSON text.
JSON_COLUMNS = {"gaps": ("asked", "from_feedback")}

# Legacy files: what each held and where it goes.
LEGACY_TABLES = {"facts.json": "facts", "directives.json": "directives",
                 "feedback.json": "feedback", "gaps.json": "gaps"}
LEGACY_RUNS = {"reminders.json": "reminder", "followups.json": "followup",
               "mac_queue.json": "mac_task", "group_reminders.json": "group_reminder"}


def _now() -> str:
    return datetime.now(UTC).isoformat()


class Database:
    _open: ClassVar[dict[Path, Database]] = {}
    _open_lock: ClassVar[threading.Lock] = threading.Lock()

    @classmethod
    def at(cls, data_dir: Path) -> Database:
        """The database of a data directory, opened (and imported into) once per process."""
        path = (Path(data_dir) / FILENAME).resolve()
        with cls._open_lock:
            db = cls._open.get(path)
            if db is None or not path.exists():
                db = cls._open[path] = cls(path)
        return db

    def __init__(self, path: Path):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        c = self._connect()
        try:
            c.execute("PRAGMA journal_mode=WAL")
        finally:
            c.close()
        with self.write() as c:
            if c.execute("PRAGMA user_version").fetchone()[0] < SCHEMA_VERSION:
                for statement in SCHEMA:
                    c.execute(statement)
                c.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
        self._import_legacy(path.parent)

    def _connect(self) -> sqlite3.Connection:
        c = sqlite3.connect(self.path, timeout=10, isolation_level=None)
        c.row_factory = sqlite3.Row
        return c

    @contextmanager
    def read(self) -> Iterator[sqlite3.Connection]:
        c = self._connect()
        try:
            yield c
        finally:
            c.close()

    @contextmanager
    def write(self) -> Iterator[sqlite3.Connection]:
        """One transaction, taken for writing at the start, so a read inside it
        is never stale by the time the write lands."""
        c = self._connect()
        try:
            c.execute("BEGIN IMMEDIATE")
            try:
                yield c
            except BaseException:
                c.execute("ROLLBACK")
                raise
            c.execute("COMMIT")
        finally:
            c.close()

    # --- the legacy JSON files, imported once

    def _import_legacy(self, data_dir: Path) -> None:
        jobs: list[tuple[Path, Callable[[sqlite3.Connection, Any], None]]] = []
        for name, table in LEGACY_TABLES.items():
            jobs.append((data_dir / name, lambda c, raw, t=table: _import_rows(c, t, raw)))
        for name, kind in LEGACY_RUNS.items():
            jobs.append((data_dir / name, lambda c, raw, k=kind: _import_runs(c, k, "", raw)))
        groups = data_dir / "groups"
        if groups.is_dir():
            for d in sorted(p for p in groups.iterdir() if p.is_dir()):
                jobs.append((d / "reminders.json",
                             lambda c, raw, g=d.name: _import_runs(c, "group_reminder", g, raw)))
                jobs.append((d / "facts.json", lambda c, raw, g=d.name: _import_rows(
                    c, "group_facts", [{"group_id": g, "text": f["text"], "at": f["at"]} for f in raw])))
        for path, load in jobs:
            if not path.exists():
                continue
            key = str(path.relative_to(data_dir))
            with self.write() as c:
                if c.execute("SELECT 1 FROM imported WHERE file = ?", (key,)).fetchone() is None:
                    try:
                        raw = json.loads(path.read_text() or "null")
                    except json.JSONDecodeError as e:
                        raise RuntimeError(f"{path} is not valid JSON ({e}); fix it and start again") from e
                    if raw:
                        load(c, raw)
                    c.execute("INSERT INTO imported (file, at) VALUES (?, ?)", (key, _now()))
                    logger.info("imported %s into %s", key, self.path.name)
            path.rename(path.with_name(path.name + ".imported"))


def _import_rows(c: sqlite3.Connection, table: str, raw: list[dict]) -> None:
    for fields in raw:
        insert_row(c, table, fields)


def _import_runs(c: sqlite3.Connection, kind: str, scope: str, raw: dict) -> None:
    for run_id, entry in raw.items():
        c.execute("INSERT INTO runs (kind, scope, run_id, entry) VALUES (?, ?, ?, ?) "
                  "ON CONFLICT (kind, run_id) DO NOTHING", (kind, scope, str(run_id), json.dumps(entry)))


def insert_row(c: sqlite3.Connection, table: str, fields: dict) -> int:
    """Insert a record; an `id` in `fields` is kept, else the next one is taken
    (one past the highest, as the JSON stores did)."""
    fields = {k: json.dumps(v) if k in JSON_COLUMNS.get(table, ()) else v for k, v in fields.items()}
    cols = ", ".join(fields)
    marks = ", ".join("?" for _ in fields)
    cur = c.execute(f"INSERT INTO {table} ({cols}) VALUES ({marks})", tuple(fields.values()))
    return cur.lastrowid  # pyright: ignore[reportReturnType]


T = TypeVar("T")


class Table(Generic[T]):
    """A table of one dataclass, by integer id, in id order."""

    def __init__(self, db: Database, table: str, cls: type[T]):
        self.db, self.table, self.cls = db, table, cls
        self._json = JSON_COLUMNS.get(table, ())

    def _record(self, row: sqlite3.Row) -> T:
        return self.cls(**{k: json.loads(row[k]) if k in self._json else row[k] for k in row.keys()})  # noqa: SIM118 (a Row iterates values)

    def all(self) -> list[T]:
        with self.db.read() as c:
            return [self._record(r) for r in c.execute(f"SELECT * FROM {self.table} ORDER BY id")]

    def get(self, id: int) -> T | None:
        with self.db.read() as c:
            row = c.execute(f"SELECT * FROM {self.table} WHERE id = ?", (id,)).fetchone()
        return self._record(row) if row else None

    def insert(self, **fields) -> T:
        with self.db.write() as c:
            id = insert_row(c, self.table, fields)
            return self._record(c.execute(f"SELECT * FROM {self.table} WHERE id = ?", (id,)).fetchone())

    def delete(self, id: int) -> bool:
        with self.db.write() as c:
            return c.execute(f"DELETE FROM {self.table} WHERE id = ?", (id,)).rowcount > 0

    def change(self, id: int, fn: Callable[[T], bool]) -> T | None:
        """Read record `id`, let `fn` change it in place, and write it back, in one
        transaction. `fn` returns False to leave it as it was. None when there
        is no such record or `fn` declined."""
        with self.db.write() as c:
            row = c.execute(f"SELECT * FROM {self.table} WHERE id = ?", (id,)).fetchone()
            if row is None:
                return None
            record = self._record(row)
            if not fn(record):
                return None
            fields = {k: v for k, v in dataclasses.asdict(record).items() if k != "id"}  # pyright: ignore[reportArgumentType]
            fields = {k: json.dumps(v) if k in self._json else v for k, v in fields.items()}
            sets = ", ".join(f"{k} = ?" for k in fields)
            c.execute(f"UPDATE {self.table} SET {sets} WHERE id = ?", (*fields.values(), id))
            return record


class RunIndex:
    """The runs of one kind Fulla started, each with what it was for, in the
    order they were started."""

    def __init__(self, db: Database, kind: str):
        self.db, self.kind = db, kind

    def put(self, run_id: int | str, entry: dict, scope: str = "") -> None:
        with self.db.write() as c:
            c.execute("INSERT INTO runs (kind, scope, run_id, entry) VALUES (?, ?, ?, ?) "
                      "ON CONFLICT (kind, run_id) DO UPDATE SET entry = excluded.entry",
                      (self.kind, scope, str(run_id), json.dumps(entry)))

    def get(self, run_id: int | str) -> dict | None:
        with self.db.read() as c:
            row = c.execute("SELECT entry FROM runs WHERE kind = ? AND run_id = ?",
                            (self.kind, str(run_id))).fetchone()
        return json.loads(row["entry"]) if row else None

    def remove(self, *run_ids: int | str) -> None:
        with self.db.write() as c:
            c.executemany("DELETE FROM runs WHERE kind = ? AND run_id = ?",
                          [(self.kind, str(r)) for r in run_ids])

    def items(self, scope: str | None = None) -> list[tuple[str, dict]]:
        """(run id, entry) for every run of this kind, or of this kind in `scope`."""
        sql, args = "SELECT run_id, entry FROM runs WHERE kind = ?", [self.kind]
        if scope is not None:
            sql, args = sql + " AND scope = ?", [*args, scope]
        with self.db.read() as c:
            return [(r["run_id"], json.loads(r["entry"])) for r in c.execute(sql + " ORDER BY seq", args)]

    def scope_of(self, run_id: int | str) -> str | None:
        with self.db.read() as c:
            row = c.execute("SELECT scope FROM runs WHERE kind = ? AND run_id = ?",
                            (self.kind, str(run_id))).fetchone()
        return row["scope"] if row else None
