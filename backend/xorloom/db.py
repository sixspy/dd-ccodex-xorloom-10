"""SQLite 访问 — 环境变量 XORLOOM_DB 默认 data/xorloom.sqlite。"""

from __future__ import annotations

import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path

DEFAULT_DB = Path("data/xorloom.sqlite")


def db_path() -> Path:
    raw = os.environ.get("XORLOOM_DB", str(DEFAULT_DB))
    return Path(raw)


def ensure_parent(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)


def connect() -> sqlite3.Connection:
    path = db_path()
    ensure_parent(path)
    conn = sqlite3.connect(str(path), check_same_thread=False, timeout=15.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 8000")
    # synchronous 是连接级设置；journal_mode=WAL 是库级持久属性，
    # 只在 init_schema 建库时设置一次，避免每个热连接都做一次 journal 切换/加锁。
    try:
        conn.execute("PRAGMA synchronous = NORMAL")
    except sqlite3.DatabaseError:
        pass
    return conn


SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY,
    username TEXT UNIQUE NOT NULL,
    password TEXT NOT NULL,
    display_name TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS comb_feeds (
    id INTEGER PRIMARY KEY,
    label TEXT NOT NULL,
    raw_hex TEXT NOT NULL,
    byte_len INTEGER NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS cut_traces (
    id INTEGER PRIMARY KEY,
    feed_id INTEGER REFERENCES comb_feeds(id),
    tooth_count INTEGER NOT NULL,
    spindle_id INTEGER NOT NULL,
    summary_json TEXT NOT NULL,
    preview_ok INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS formal_cuts (
    id INTEGER PRIMARY KEY,
    trace_id INTEGER REFERENCES cut_traces(id),
    book_no TEXT NOT NULL,
    version INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'draft',
    shift_code TEXT,
    loom_id INTEGER,
    actor TEXT,
    claim_key TEXT,
    promoted_at TEXT
);

CREATE TABLE IF NOT EXISTS scrap_blocks (
    id INTEGER PRIMARY KEY,
    feed_id INTEGER,
    reason_code TEXT NOT NULL,
    detail TEXT,
    boxed_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS thermal_samples (
    id INTEGER PRIMARY KEY,
    loom_id INTEGER NOT NULL,
    mem_kb INTEGER NOT NULL,
    threshold_kb INTEGER NOT NULL,
    xor_digest_hex TEXT NOT NULL,
    kit_green INTEGER NOT NULL DEFAULT 0,
    version INTEGER,
    sampled_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS weave_logs (
    id INTEGER PRIMARY KEY,
    loom_id INTEGER NOT NULL,
    block_no INTEGER NOT NULL,
    half_write INTEGER NOT NULL DEFAULT 0,
    recovered INTEGER NOT NULL DEFAULT 0,
    note TEXT,
    logged_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS loom_sessions (
    id INTEGER PRIMARY KEY,
    loom_name TEXT NOT NULL,
    buffer_token TEXT NOT NULL,
    active INTEGER NOT NULL DEFAULT 1,
    started_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS blackbox_versions (
    version INTEGER PRIMARY KEY,
    label TEXT NOT NULL,
    registered INTEGER NOT NULL DEFAULT 1
);

-- 版本门闸每次判定的同源流水（登记面/升册面/册内面共用同一事实源）
CREATE TABLE IF NOT EXISTS version_gate_decisions (
    id INTEGER PRIMARY KEY,
    decided_at TEXT NOT NULL DEFAULT (datetime('now')),
    shift_code TEXT,
    actor TEXT,
    loom_id INTEGER,
    version INTEGER NOT NULL,
    trace_id INTEGER,
    book_no TEXT,
    decision TEXT NOT NULL,
    reason_code TEXT NOT NULL,
    detail TEXT
);

CREATE INDEX IF NOT EXISTS ix_gate_decisions_at ON version_gate_decisions(decided_at DESC);
CREATE INDEX IF NOT EXISTS ix_gate_decisions_version ON version_gate_decisions(version);

-- 门闸指示灯锁存状态（拒写点亮后需显式消灯）
CREATE TABLE IF NOT EXISTS gate_state (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);

-- 升册主张幂等表：同一 claim_key 并发只有一个晋升成功
CREATE TABLE IF NOT EXISTS promotion_claims (
    claim_key TEXT PRIMARY KEY,
    version INTEGER NOT NULL,
    trace_id INTEGER,
    book_no TEXT,
    formal_id INTEGER,
    won_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS cut_runs (
    id INTEGER PRIMARY KEY,
    cut_no INTEGER NOT NULL,
    payload_json TEXT,
    status TEXT NOT NULL DEFAULT 'pending',
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
"""

# 旧库幂等补列 — 新列只增不删，保证既有 sqlite 文件可平滑升级。
_COLUMN_MIGRATIONS: dict[str, list[tuple[str, str]]] = {
    "formal_cuts": [
        ("shift_code", "TEXT"),
        ("loom_id", "INTEGER"),
        ("actor", "TEXT"),
        ("claim_key", "TEXT"),
    ],
    "thermal_samples": [
        ("version", "INTEGER"),
    ],
}


def _apply_migrations(conn: sqlite3.Connection) -> None:
    for table, columns in _COLUMN_MIGRATIONS.items():
        existing = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}
        for name, decl in columns:
            if name not in existing:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {decl}")
    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS ux_formal_cuts_claim_key "
        "ON formal_cuts(claim_key) WHERE claim_key IS NOT NULL"
    )


def init_schema(conn: sqlite3.Connection | None = None) -> None:
    own = conn is None
    c = conn or connect()
    try:
        c.executescript(SCHEMA_SQL)
        _apply_migrations(c)
        # 库级持久切换一次 WAL：读写并发更顺、提交 fsync 更轻；失败则沿用默认。
        try:
            c.execute("PRAGMA journal_mode = WAL")
            c.execute("PRAGMA synchronous = NORMAL")
        except sqlite3.DatabaseError:
            pass
        c.commit()
    finally:
        if own:
            c.close()


@contextmanager
def transaction():
    conn = connect()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()