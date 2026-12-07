"""SQLite 数据访问层：schema 初始化、连接管理、密码哈希。

数据库保存：人员与技能、门店岗位、排班工作表与已发布责任快照、
员工承诺、换班申请与逐人同意、责任变更历史、现场交接、审计事件、公司时钟与会话。
"""
from __future__ import annotations

import hashlib
import os
import secrets
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.environ.get("SCHED_DATA_DIR", str(BASE_DIR / "data")))
DB_PATH = Path(os.environ.get("SCHED_DB_PATH", str(DATA_DIR / "app.db")))

SCHEMA = """
PRAGMA journal_mode=WAL;

CREATE TABLE IF NOT EXISTS employees (
    id TEXT PRIMARY KEY,
    employee_no TEXT UNIQUE NOT NULL,
    name TEXT NOT NULL,
    role TEXT NOT NULL CHECK(role IN ('scheduler','supervisor','lead','employee')),
    password_hash TEXT NOT NULL,
    password_salt TEXT NOT NULL,
    active INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS stores (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    code TEXT UNIQUE NOT NULL,
    address TEXT NOT NULL,
    note TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS posts (
    id TEXT PRIMARY KEY,
    store_id TEXT NOT NULL REFERENCES stores(id),
    code TEXT NOT NULL,
    name TEXT NOT NULL,
    UNIQUE(store_id, code)
);

CREATE TABLE IF NOT EXISTS skills (
    id TEXT PRIMARY KEY,
    employee_id TEXT NOT NULL REFERENCES employees(id),
    post_id TEXT NOT NULL REFERENCES posts(id),
    valid_from_min INTEGER NOT NULL,
    valid_to_min INTEGER,
    note TEXT NOT NULL DEFAULT '',
    created_clock_min INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS shifts (
    id TEXT PRIMARY KEY,
    code TEXT UNIQUE NOT NULL,
    store_id TEXT NOT NULL REFERENCES stores(id),
    post_id TEXT NOT NULL REFERENCES posts(id),
    assignee_id TEXT NOT NULL REFERENCES employees(id),
    start_min INTEGER NOT NULL,
    end_min INTEGER NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('draft','published')),
    version INTEGER NOT NULL DEFAULT 1,
    created_clock_min INTEGER NOT NULL,
    updated_clock_min INTEGER NOT NULL
);

-- 已发布责任快照：草稿编辑不改变这里；发布/换班生效时在同一事务内 upsert。
CREATE TABLE IF NOT EXISTS responsibilities (
    shift_id TEXT PRIMARY KEY REFERENCES shifts(id),
    store_id TEXT NOT NULL,
    post_id TEXT NOT NULL,
    assignee_id TEXT NOT NULL REFERENCES employees(id),
    start_min INTEGER NOT NULL,
    end_min INTEGER NOT NULL,
    source TEXT NOT NULL,
    source_ref TEXT,
    published_clock_min INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS commitments (
    id TEXT PRIMARY KEY,
    shift_id TEXT NOT NULL REFERENCES shifts(id),
    employee_id TEXT NOT NULL REFERENCES employees(id),
    scope_hash TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('confirmed','invalidated')),
    source TEXT NOT NULL DEFAULT 'manual',
    ref_request_id TEXT,
    confirmed_clock_min INTEGER NOT NULL,
    invalidated_clock_min INTEGER,
    UNIQUE(shift_id, employee_id)
);

CREATE TABLE IF NOT EXISTS swap_requests (
    id TEXT PRIMARY KEY,
    code TEXT UNIQUE NOT NULL,
    kind TEXT NOT NULL CHECK(kind IN ('delegate','swap')),
    store_id TEXT NOT NULL REFERENCES stores(id),
    requester_id TEXT NOT NULL REFERENCES employees(id),
    orig_shift_id TEXT NOT NULL REFERENCES shifts(id),
    replacement_employee_id TEXT NOT NULL REFERENCES employees(id),
    reverse_shift_id TEXT REFERENCES shifts(id),
    status TEXT NOT NULL CHECK(status IN ('consulting','approved','rejected','cancelled')),
    title TEXT NOT NULL DEFAULT '',
    frozen_scope_json TEXT NOT NULL,
    lock_shift_ids_json TEXT NOT NULL,
    scope_dirty INTEGER NOT NULL DEFAULT 0,
    created_clock_min INTEGER NOT NULL,
    decided_clock_min INTEGER,
    approved_by TEXT REFERENCES employees(id),
    reject_reason TEXT,
    operation_id TEXT
);

CREATE TABLE IF NOT EXISTS swap_consents (
    id TEXT PRIMARY KEY,
    request_id TEXT NOT NULL REFERENCES swap_requests(id) ON DELETE CASCADE,
    employee_id TEXT NOT NULL REFERENCES employees(id),
    party_role TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('pending','consented','withdrawn','stale')),
    scope_hash TEXT NOT NULL,
    note TEXT NOT NULL DEFAULT '',
    created_clock_min INTEGER NOT NULL,
    decided_clock_min INTEGER,
    UNIQUE(request_id, employee_id)
);

CREATE TABLE IF NOT EXISTS assignment_history (
    id TEXT PRIMARY KEY,
    shift_id TEXT NOT NULL REFERENCES shifts(id),
    employee_id TEXT NOT NULL REFERENCES employees(id),
    old_employee_id TEXT REFERENCES employees(id),
    change_type TEXT NOT NULL,
    ref_type TEXT,
    ref_id TEXT,
    operation_id TEXT,
    clock_min INTEGER NOT NULL,
    note TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS handovers (
    shift_id TEXT PRIMARY KEY REFERENCES shifts(id),
    incoming_employee_id TEXT NOT NULL REFERENCES employees(id),
    checked_in_clock_min INTEGER,
    checked_in_by TEXT REFERENCES employees(id),
    lead_confirmed_clock_min INTEGER,
    confirmed_by TEXT REFERENCES employees(id),
    status TEXT NOT NULL CHECK(status IN ('checked_in','completed'))
);

CREATE TABLE IF NOT EXISTS audit_events (
    id TEXT PRIMARY KEY,
    operation_id TEXT NOT NULL,
    clock_min INTEGER NOT NULL,
    actor_id TEXT,
    actor_name TEXT NOT NULL DEFAULT '',
    type TEXT NOT NULL,
    request_id TEXT,
    shift_id TEXT,
    message TEXT NOT NULL,
    payload_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS sessions (
    token TEXT PRIMARY KEY,
    employee_id TEXT NOT NULL REFERENCES employees(id),
    created_clock_min INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS clock_state (
    id INTEGER PRIMARY KEY CHECK(id = 1),
    now_min INTEGER NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_shifts_assignee_time ON shifts(assignee_id, start_min);
CREATE INDEX IF NOT EXISTS idx_resp_assignee_time ON responsibilities(assignee_id, start_min);
CREATE INDEX IF NOT EXISTS idx_consents_request ON swap_consents(request_id);
CREATE INDEX IF NOT EXISTS idx_audit_request ON audit_events(request_id);
CREATE INDEX IF NOT EXISTS idx_audit_shift ON audit_events(shift_id);
CREATE INDEX IF NOT EXISTS idx_hist_shift ON assignment_history(shift_id);
"""


def hash_password(password: str, salt: str | None = None) -> str:
    salt = salt or secrets.token_hex(16)
    iterations = 120_000
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), iterations)
    return f"pbkdf2${iterations}${salt}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        _, iterations_s, salt, expected = stored.split("$", 3)
        digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), int(iterations_s))
        return secrets.compare_digest(digest.hex(), expected)
    except Exception:
        return False


def new_id(prefix: str = "") -> str:
    return f"{prefix}{secrets.token_hex(8)}"


def connect() -> sqlite3.Connection:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=30, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=30000")
    return conn


def begin_immediate(conn: sqlite3.Connection) -> None:
    """进入立即写事务。

    Python sqlite3  legacy 隔离模式会在 DML 前隐式开事务；若同一连接此前已有
    未提交的简单写（例如演示剧本里先推进时钟），先落盘再开 IMMEDIATE，
    避免 “cannot start a transaction within a transaction”。
    """
    if conn.in_transaction:
        conn.commit()
    conn.execute("BEGIN IMMEDIATE")


@contextmanager
def db() -> Iterator[sqlite3.Connection]:
    """请求级连接；正常关闭。写事务由 service 层显式 BEGIN IMMEDIATE。"""
    conn = connect()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)
    conn.commit()


def reset_database() -> sqlite3.Connection:
    """删除并重建全部表（演示重置用）。"""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    conn = connect()
    tables = [
        "audit_events", "sessions", "clock_state", "handovers", "assignment_history",
        "swap_consents", "swap_requests", "commitments", "responsibilities", "shifts",
        "skills", "posts", "stores", "employees",
    ]
    conn.execute("PRAGMA foreign_keys=OFF")
    for t in tables:
        conn.execute(f"DROP TABLE IF EXISTS {t}")
    conn.execute("PRAGMA foreign_keys=ON")
    init_schema(conn)
    return conn
