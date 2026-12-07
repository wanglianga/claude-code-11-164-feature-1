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

-- ============================================================
-- 请假 / 销假 / 替班 / 假额（本题新增）
-- ============================================================

-- 请假单：append-only 业务事实。批准后不可删除（删除会抹掉已休事实）；
-- 状态机 submitted -> approved / rejected / cancelled（cancelled 仅发生在批准前）。
CREATE TABLE IF NOT EXISTS leave_requests (
    id TEXT PRIMARY KEY,
    code TEXT UNIQUE NOT NULL,                 -- LV-001
    employee_id TEXT NOT NULL REFERENCES employees(id),
    leave_type TEXT NOT NULL CHECK(leave_type IN ('personal','paid')),
    status TEXT NOT NULL CHECK(status IN ('submitted','approved','rejected','cancelled')),
    reason TEXT NOT NULL DEFAULT '',
    period_code TEXT NOT NULL,                 -- 归属薪资期（按首段起点坐标）
    created_clock_min INTEGER NOT NULL,
    decided_clock_min INTEGER,
    approver_id TEXT REFERENCES employees(id),
    reject_reason TEXT,
    planned_minutes INTEGER NOT NULL DEFAULT 0,   -- 批准时长（候选工资按此暂定）
    returned_minutes INTEGER NOT NULL DEFAULT 0,  -- 已经理确认的未休返回分钟
    actual_minutes INTEGER NOT NULL DEFAULT 0,    -- 最终确认实际请假分钟 = planned - returned
    provisional_deduct_fen INTEGER NOT NULL DEFAULT 0,  -- 按批准时长的暂定扣薪（分）
    actual_deduct_fen INTEGER NOT NULL DEFAULT 0,      -- 按核实实际的扣薪（分，半分进一）
    operation_id TEXT
);

-- 请假段：员工在“已发布班次”内选择的分钟范围与班次求交后，按班次分别落段；
-- 跨午夜仍是一个班一段；跨班/休息空档被裁剪掉，不计请假。
CREATE TABLE IF NOT EXISTS leave_segments (
    id TEXT PRIMARY KEY,
    leave_id TEXT NOT NULL REFERENCES leave_requests(id) ON DELETE CASCADE,
    segment_no INTEGER NOT NULL,
    source_key TEXT UNIQUE NOT NULL,           -- 工资事件来源键 LV-001#S1（跨版本稳定）
    shift_id TEXT NOT NULL REFERENCES shifts(id),
    employee_id TEXT NOT NULL REFERENCES employees(id),
    post_id TEXT NOT NULL REFERENCES posts(id),
    period_code TEXT NOT NULL,
    start_min INTEGER NOT NULL,                -- 段起点（与班次相交后，左闭右开）
    end_min INTEGER NOT NULL,
    planned_minutes INTEGER NOT NULL,
    effective_minutes INTEGER NOT NULL,        -- 当前有效请假分钟（销假确认后递减）
    version INTEGER NOT NULL DEFAULT 1,        -- 段版本：每次销假更正 +1
    created_clock_min INTEGER NOT NULL,
    updated_clock_min INTEGER NOT NULL,
    UNIQUE(leave_id, segment_no)
);

-- 段版本历史（撤旧加新事件的“旧”证据，永不覆盖）
CREATE TABLE IF NOT EXISTS leave_segment_versions (
    id TEXT PRIMARY KEY,
    segment_id TEXT NOT NULL REFERENCES leave_segments(id) ON DELETE CASCADE,
    version INTEGER NOT NULL,
    minutes INTEGER NOT NULL,
    reason TEXT NOT NULL DEFAULT '',
    clock_min INTEGER NOT NULL,
    operation_id TEXT,
    UNIQUE(segment_id, version)
);

-- 销假 / 实际回岗：员工申报(claimed) -> 现场记录(site_recorded) -> 经理确认(confirmed)。
-- 员工点撤回/申报本身绝不证明已经工作；只有 confirmed 才恢复分钟与额度。
CREATE TABLE IF NOT EXISTS leave_returns (
    id TEXT PRIMARY KEY,
    code TEXT UNIQUE NOT NULL,                 -- LR-001
    leave_id TEXT NOT NULL REFERENCES leave_requests(id),
    segment_id TEXT NOT NULL REFERENCES leave_segments(id),
    employee_id TEXT NOT NULL REFERENCES employees(id),
    ret_start_min INTEGER NOT NULL,            -- 已确认返回区间（必须落在段内）
    ret_end_min INTEGER NOT NULL,
    minutes INTEGER NOT NULL,
    claim_note TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL CHECK(status IN ('claimed','site_recorded','confirmed','rejected','cancelled')),
    claimed_clock_min INTEGER NOT NULL,
    site_record_clock_min INTEGER,
    site_record_by TEXT REFERENCES employees(id),
    site_note TEXT NOT NULL DEFAULT '',
    confirmed_clock_min INTEGER,
    confirmed_by TEXT REFERENCES employees(id),
    reject_reason TEXT,
    operation_id TEXT,
    UNIQUE(leave_id, ret_start_min, ret_end_min)
);

-- 有薪假分钟额度（按员工 + 薪资期直接给定）；批准即扣用，确认销假按未休分钟回补。
CREATE TABLE IF NOT EXISTS leave_paid_quota (
    id TEXT PRIMARY KEY,
    employee_id TEXT NOT NULL REFERENCES employees(id),
    period_code TEXT NOT NULL,
    granted_minutes INTEGER NOT NULL,
    consumed_minutes INTEGER NOT NULL DEFAULT 0,
    updated_clock_min INTEGER NOT NULL,
    UNIQUE(employee_id, period_code)
);

-- 同岗替班安排：主管批准前逐段核查（同岗位技能覆盖 + 时间不冲突）。
CREATE TABLE IF NOT EXISTS leave_coverages (
    id TEXT PRIMARY KEY,
    leave_id TEXT NOT NULL REFERENCES leave_requests(id),
    segment_id TEXT NOT NULL REFERENCES leave_segments(id),
    shift_id TEXT NOT NULL REFERENCES shifts(id),
    post_id TEXT NOT NULL REFERENCES posts(id),
    substitute_employee_id TEXT REFERENCES employees(id),  -- NULL = 主管明确不安排替班
    planned_minutes INTEGER NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('planned','partial_actual','full_actual','resolved','none')),
    note TEXT NOT NULL DEFAULT '',
    decided_by TEXT REFERENCES employees(id),
    decided_clock_min INTEGER,
    created_clock_min INTEGER NOT NULL,
    UNIQUE(segment_id)
);

-- 替班者实际接岗记录（现场负责人记录）
CREATE TABLE IF NOT EXISTS leave_coverage_actuals (
    id TEXT PRIMARY KEY,
    coverage_id TEXT NOT NULL REFERENCES leave_coverages(id) ON DELETE CASCADE,
    start_min INTEGER NOT NULL,
    end_min INTEGER NOT NULL,
    minutes INTEGER NOT NULL,
    recorded_by TEXT REFERENCES employees(id),
    status TEXT NOT NULL CHECK(status IN ('recorded','confirmed')),
    clock_min INTEGER NOT NULL,
    note TEXT NOT NULL DEFAULT ''
);

-- 原人提前回岗后，现场主管对“剩余范围后续谁负责”的明确决定；
-- 原人回岗不会自动踢掉替班责任，必须由此决定落账。
CREATE TABLE IF NOT EXISTS leave_responsibility_decisions (
    id TEXT PRIMARY KEY,
    coverage_id TEXT NOT NULL REFERENCES leave_coverages(id),
    leave_id TEXT NOT NULL REFERENCES leave_requests(id),
    segment_id TEXT NOT NULL REFERENCES leave_segments(id),
    range_start_min INTEGER NOT NULL,
    range_end_min INTEGER NOT NULL,
    owner_employee_id TEXT NOT NULL REFERENCES employees(id),
    decision_by TEXT NOT NULL REFERENCES employees(id),
    clock_min INTEGER NOT NULL,
    note TEXT NOT NULL DEFAULT ''
);

-- 工资同步发件箱：带来源的正负事件，持久顺序(seq)、去重(event_uid/transport_no)、可重发。
CREATE TABLE IF NOT EXISTS leave_sync_outbox (
    id TEXT PRIMARY KEY,
    event_uid TEXT UNIQUE NOT NULL,
    transport_no TEXT UNIQUE NOT NULL,
    seq INTEGER NOT NULL,
    employee_id TEXT NOT NULL REFERENCES employees(id),
    period_code TEXT NOT NULL,
    leave_id TEXT NOT NULL REFERENCES leave_requests(id),
    source_key TEXT NOT NULL,
    event_kind TEXT NOT NULL CHECK(event_kind IN ('add','revoke')),
    version INTEGER NOT NULL,
    minutes INTEGER NOT NULL,                  -- add=该版本全量分钟；revoke=被撤版本分钟(正数)
    signed_minutes INTEGER NOT NULL,            -- +m / -m（台账参考）
    leave_type TEXT NOT NULL CHECK(leave_type IN ('personal','paid')),
    provisional INTEGER NOT NULL DEFAULT 0,
    envelope_json TEXT NOT NULL,                -- 实际传输载荷（含传输号/顺序元数据）
    payload_bytes INTEGER NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('pending','sent','acked','unknown','failed')),
    attempts INTEGER NOT NULL DEFAULT 0,
    last_error TEXT NOT NULL DEFAULT '',
    created_clock_min INTEGER NOT NULL,
    sent_clock_min INTEGER,
    UNIQUE(employee_id, period_code, seq)
);

-- ============================================================
-- 本地工资模拟端（独立接收方语义：接受 / 锁期 / 发薪三分离）
-- ============================================================

CREATE TABLE IF NOT EXISTS pay_periods (
    code TEXT PRIMARY KEY,                     -- PW-00 / BENCH-EVT ...
    label TEXT NOT NULL DEFAULT '',
    start_min INTEGER NOT NULL,
    end_min INTEGER NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('open','locked','paid')),
    created_clock_min INTEGER NOT NULL,
    locked_clock_min INTEGER,
    locked_by TEXT,
    paid_clock_min INTEGER,
    paid_by TEXT
);

-- 每一次传输的原始记录（传输号幂等；载荷字节数按实际序列化计算）
CREATE TABLE IF NOT EXISTS pay_transmissions (
    transport_no TEXT PRIMARY KEY,
    mode TEXT NOT NULL CHECK(mode IN ('events','declaration')),
    employee_id TEXT,
    period_code TEXT,
    payload_json TEXT NOT NULL,
    payload_bytes INTEGER NOT NULL,
    event_count INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL CHECK(status IN ('received','processed','duplicate','rejected','lost')),
    receipt_json TEXT NOT NULL DEFAULT '{}',
    received_clock_min INTEGER NOT NULL,
    processed_clock_min INTEGER,
    error TEXT NOT NULL DEFAULT ''
);

-- 已应用的来源事件台账（event_uid 去重；seq 用于查缺）
CREATE TABLE IF NOT EXISTS pay_events (
    event_uid TEXT PRIMARY KEY,
    transport_no TEXT NOT NULL REFERENCES pay_transmissions(transport_no),
    seq INTEGER NOT NULL,
    employee_id TEXT NOT NULL,
    period_code TEXT NOT NULL,
    leave_code TEXT NOT NULL,
    source_key TEXT NOT NULL,
    event_kind TEXT NOT NULL,
    version INTEGER NOT NULL,
    minutes INTEGER NOT NULL,
    signed_minutes INTEGER NOT NULL,
    leave_type TEXT NOT NULL,
    provisional INTEGER NOT NULL DEFAULT 0,
    applied_clock_min INTEGER NOT NULL,
    UNIQUE(employee_id, period_code, seq)
);

-- 来源段当前状态：按版本对账（高版本全量 add 覆盖；旧 revoke 不降级），天然防双份扣薪
CREATE TABLE IF NOT EXISTS pay_source_state (
    source_key TEXT PRIMARY KEY,
    employee_id TEXT NOT NULL,
    period_code TEXT NOT NULL,
    leave_code TEXT NOT NULL,
    segment_no INTEGER NOT NULL,
    leave_type TEXT NOT NULL,
    current_version INTEGER NOT NULL,
    effective_minutes INTEGER NOT NULL,
    provisional INTEGER NOT NULL DEFAULT 1,
    latest_event_uid TEXT,
    updated_clock_min INTEGER NOT NULL
);

-- 整期声明模式的每份全稿快照（后续全稿可纠正漏中间通知）
CREATE TABLE IF NOT EXISTS pay_declarations (
    id TEXT PRIMARY KEY,
    transport_no TEXT NOT NULL,
    employee_id TEXT NOT NULL,
    period_code TEXT NOT NULL,
    revision INTEGER NOT NULL,
    segment_count INTEGER NOT NULL,
    segments_json TEXT NOT NULL,
    payload_bytes INTEGER NOT NULL,
    received_clock_min INTEGER NOT NULL,
    UNIQUE(employee_id, period_code, revision)
);

-- 工资单：candidate（候选/暂定）-> locked（锁期快照，不可回写）-> paid（真正发薪）
CREATE TABLE IF NOT EXISTS pay_slips (
    id TEXT PRIMARY KEY,
    period_code TEXT NOT NULL,
    employee_id TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('candidate','locked','paid')),
    personal_minutes INTEGER NOT NULL DEFAULT 0,
    paid_minutes INTEGER NOT NULL DEFAULT 0,
    deduct_fen INTEGER NOT NULL DEFAULT 0,       -- 事假扣薪（分，半分进一）
    line_items_json TEXT NOT NULL DEFAULT '[]',  -- 按假单扣项/额度明细，可追原证据
    correction_fen INTEGER NOT NULL DEFAULT 0,   -- 本薪期承接的往期更正差额合计（分）
    corrections_json TEXT NOT NULL DEFAULT '[]',
    locked_clock_min INTEGER,
    locked_by TEXT,
    paid_clock_min INTEGER,
    paid_by TEXT,
    created_clock_min INTEGER NOT NULL,
    UNIQUE(period_code, employee_id)
);

-- 锁期/发薪之后到达的请假更正 -> 进入下一薪期差额；原工资单与原请假事实保留
CREATE TABLE IF NOT EXISTS pay_corrections (
    id TEXT PRIMARY KEY,
    from_period_code TEXT NOT NULL,
    to_period_code TEXT NOT NULL,
    employee_id TEXT NOT NULL,
    leave_code TEXT NOT NULL,
    source_key TEXT NOT NULL,
    delta_minutes INTEGER NOT NULL,
    delta_fen INTEGER NOT NULL,                 -- 负=少扣退回，正=补扣
    reason TEXT NOT NULL DEFAULT '',
    evidence_json TEXT NOT NULL DEFAULT '{}',
    created_clock_min INTEGER NOT NULL,
    applied_to_slip_id TEXT
);

CREATE INDEX IF NOT EXISTS idx_leave_emp_status ON leave_requests(employee_id, status);
CREATE INDEX IF NOT EXISTS idx_leave_seg_leave ON leave_segments(leave_id);
CREATE INDEX IF NOT EXISTS idx_return_leave ON leave_returns(leave_id);
CREATE INDEX IF NOT EXISTS idx_outbox_status ON leave_sync_outbox(status);
CREATE INDEX IF NOT EXISTS idx_pay_events_period ON pay_events(employee_id, period_code, seq);
CREATE INDEX IF NOT EXISTS idx_pay_events_src ON pay_events(source_key);
CREATE INDEX IF NOT EXISTS idx_pay_slips_period ON pay_slips(period_code);
CREATE INDEX IF NOT EXISTS idx_pay_corr_to ON pay_corrections(to_period_code, applied_to_slip_id);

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
        "pay_corrections", "pay_slips", "pay_declarations", "pay_source_state",
        "pay_events", "pay_transmissions", "pay_periods",
        "leave_sync_outbox", "leave_responsibility_decisions",
        "leave_coverage_actuals", "leave_coverages", "leave_paid_quota",
        "leave_returns", "leave_segment_versions", "leave_segments", "leave_requests",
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
