"""SQLite state for the whole run. Every stage reads/writes here so it can resume after a reboot."""
from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS export (
    archive_url   TEXT PRIMARY KEY,
    created_utc   TEXT,
    expires_text  TEXT,
    part_count    INTEGER,
    total_text    TEXT
);
CREATE TABLE IF NOT EXISTS part (
    idx            INTEGER PRIMARY KEY,      -- 0-based, matches 'Download part idx+1 of N'
    name           TEXT,                     -- takeout-...-B-NNN.zip
    status         TEXT NOT NULL DEFAULT 'pending',
        -- pending | downloading | auth_required | downloaded | verifying | verified | failed | extracted
    google_count   INTEGER,                  -- Google's own 'Number of times already downloaded'
    our_starts     INTEGER NOT NULL DEFAULT 0,
    total_bytes    INTEGER,
    received_bytes INTEGER,
    path           TEXT,
    error          TEXT,
    updated        REAL
);
CREATE TABLE IF NOT EXISTS event (
    id    INTEGER PRIMARY KEY AUTOINCREMENT,
    t     REAL NOT NULL,
    kind  TEXT NOT NULL,
    data  TEXT
);
CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT);
"""


class DB:
    def __init__(self, path: str | Path):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(path), isolation_level=None, timeout=30)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.executescript(SCHEMA)

    def event(self, kind: str, **data) -> None:
        self.conn.execute("INSERT INTO event(t, kind, data) VALUES (?,?,?)", (time.time(), kind, json.dumps(data)))

    def get(self, k: str, default=None):
        row = self.conn.execute("SELECT v FROM kv WHERE k=?", (k,)).fetchone()
        return json.loads(row["v"]) if row else default

    def set(self, k: str, v) -> None:
        self.conn.execute("INSERT INTO kv(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (k, json.dumps(v)))

    def upsert_part(self, idx: int, **fields) -> None:
        fields["updated"] = time.time()
        cols = ", ".join(fields)
        marks = ", ".join("?" for _ in fields)
        upd = ", ".join(f"{c}=excluded.{c}" for c in fields)
        self.conn.execute(f"INSERT INTO part(idx, {cols}) VALUES (?, {marks}) ON CONFLICT(idx) DO UPDATE SET {upd}",
                          (idx, *fields.values()))

    def parts(self) -> list[sqlite3.Row]:
        return self.conn.execute("SELECT * FROM part ORDER BY idx").fetchall()

    def part(self, idx: int) -> sqlite3.Row | None:
        return self.conn.execute("SELECT * FROM part WHERE idx=?", (idx,)).fetchone()
