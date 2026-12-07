"""本地工资模拟端（题目中的“工资端”）。

它是一个独立语义的接收方模拟器，与请假应用共用同一 SQLite 库但通过
``/api/payroll`` 协议面交互，完整规范见 README 第 9 节与 ``GET /api/payroll/spec``。

两种衔接方式都支持接收，请假应用实际采用 **带来源的正负事件（events）**：

- 事件信封每条带 ``transport_no``（传输号，幂等）、``event_uid``（事件去重）、
  同员工同期单调 ``seq``（查缺/持久顺序）、``source_key``（原假单段来源，跨版本稳定）、
  ``version``、``kind=add|revoke``、``minutes``。
- 工资端按 **来源版本对账**：``add`` 是该版本的全量分钟，高版本覆盖低版本；
  ``revoke`` 只在匹配当前版本时清零。因此即使丢失一条撤销、或撤销迟到，
  也不会把旧值与新值双份相加（朴素正负台账才会双扣）。
- ``seq`` 不连续即报缺；锁期前必须查缺补全（可用原传输号重试，传输号幂等）。
- 工资三分离：接受(ingest) -> 锁期(lock，快照候选工资单) -> 发薪(pay，不可回写)。
  锁期/发薪后到达的更正不改动原工资单，按假单差额 upsert 为下一薪期 ``pay_corrections``。

另支持 ``mode=declaration`` 整期全稿声明（基准对比用）：每份全稿替换该员工当期集合，
漏中间通知可由后续全稿纠正；每次小改都要重传 80 段。
"""
from __future__ import annotations

import json
import threading
from typing import Any

from . import services
from .db import new_id
from .deps import error
from .paymoney import fen_to_yuan, leave_deduct_fen
from .serializers import json_dumps
from .timeutil import WEEK_MIN, fmt_full

# 测试用一次性网络故障（仅演示/验证脚本使用）：匹配下一条传输后抛出 PayrollLoss，
# 模拟“传输丢失、接收方无回执”。进程内网关与 HTTP 入口共用同一检查。
_FAULT_LOCK = threading.Lock()
FAULT: dict[str, Any] | None = None


class PayrollLoss(Exception):
    """模拟传输层丢失：接收方未记录任何内容，发送方应凭传输号查询后重试。"""

    def __init__(self, transport_no: str, reason: str = "simulated packet loss"):
        super().__init__(f"PAYROLL_SIM_LOSS {transport_no}: {reason}")
        self.transport_no = transport_no
        self.code = "PAYROLL_SIM_LOSS"


def set_fault(match: dict[str, Any] | None) -> None:
    global FAULT
    with _FAULT_LOCK:
        FAULT = match


def clear_fault() -> None:
    set_fault(None)


def _fault_matches(env: dict[str, Any]) -> dict[str, Any] | None:
    """若当前故障规则匹配本信封，返回规则并消费（一次性）。"""
    global FAULT
    with _FAULT_LOCK:
        rule = FAULT
        if not rule:
            return None
        events = env.get("events") or ([env["event"]] if env.get("event") else [])
        candidates = [env] + events
        for c in candidates:
            ok = True
            for k, v in (rule.get("match") or rule).items():
                if k in ("once",):
                    continue
                if c.get(k) != v and env.get(k) != v:
                    ok = False
                    break
            if ok:
                FAULT = None
                return rule
    return None


# ---------------------------------------------------------------- 薪期

def period_code_for_min(t: int) -> str:
    return f"PW-{int(t) // WEEK_MIN:02d}"


def next_period_code(code: str) -> str:
    if code.startswith("PW-"):
        try:
            return f"PW-{int(code[3:]) + 1:02d}"
        except ValueError:
            pass
    return f"{code}-NEXT"


def ensure_period(conn, code: str, label: str = "", start_min: int | None = None,
                  end_min: int | None = None, clock_min: int | None = None) -> dict[str, Any]:
    row = conn.execute("SELECT * FROM pay_periods WHERE code=?", (code,)).fetchone()
    if row:
        return dict(row)
    if start_min is None or end_min is None:
        if code.startswith("PW-"):
            try:
                wi = int(code[3:])
                start_min, end_min = wi * WEEK_MIN, (wi + 1) * WEEK_MIN
            except ValueError:
                start_min, end_min = 0, WEEK_MIN
        else:
            start_min, end_min = 0, WEEK_MIN
    now = clock_min if clock_min is not None else services.get_now(conn)
    conn.execute(
        "INSERT INTO pay_periods(code,label,start_min,end_min,status,created_clock_min) "
        "VALUES(?,?,?,?,'open',?)",
        (code, label or code, int(start_min), int(end_min), now),
    )
    return dict(conn.execute("SELECT * FROM pay_periods WHERE code=?", (code,)).fetchone())


def create_period(conn, actor: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    code = str(body["code"]).strip()
    if not code:
        raise error(422, "BAD_PERIOD", "薪期编码不能为空")
    if conn.execute("SELECT 1 FROM pay_periods WHERE code=?", (code,)).fetchone():
        raise error(409, "PERIOD_EXISTS", f"薪期 {code} 已存在")
    p = ensure_period(conn, code, body.get("label", ""),
                      body.get("start_min"), body.get("end_min"))
    services.add_event(conn, type_="payroll.period_created", actor=actor,
                       message=f"工资模拟端创建薪期 {code}（{p['label']}）",
                       payload={"code": code})
    return period_detail(conn, code)


# ---------------------------------------------------------------- 金额/装配

def _leave_line(conn, employee_id: str, period_code: str) -> list[dict[str, Any]]:
    """按假单(leave_code)聚合来源当前状态，生成可追证据的扣项行。"""
    rows = conn.execute(
        "SELECT * FROM pay_source_state WHERE employee_id=? AND period_code=? ORDER BY leave_code, segment_no",
        (employee_id, period_code),
    ).fetchall()
    groups: dict[str, dict[str, Any]] = {}
    for r in rows:
        d = dict(r)
        g = groups.setdefault(d["leave_code"], {
            "leave_code": d["leave_code"], "leave_type": d["leave_type"],
            "personal_minutes": 0, "paid_minutes": 0, "sources": [],
            "provisional": True,
        })
        if d["leave_type"] == "personal":
            g["personal_minutes"] += int(d["effective_minutes"])
        else:
            g["paid_minutes"] += int(d["effective_minutes"])
        g["provisional"] = g["provisional"] and bool(d["provisional"])
        g["sources"].append({
            "source_key": d["source_key"], "segment_no": d["segment_no"],
            "version": d["current_version"], "minutes": int(d["effective_minutes"]),
            "provisional": bool(d["provisional"]),
        })
    lines = []
    for code, g in groups.items():
        g["deduct_fen"] = leave_deduct_fen(g["personal_minutes"])
        g["deduct_text"] = fen_to_yuan(g["deduct_fen"])
        lines.append(g)
    return sorted(lines, key=lambda x: x["leave_code"])


def _pending_corrections(conn, period_code: str, employee_id: str) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT * FROM pay_corrections WHERE to_period_code=? AND employee_id=? "
        "AND applied_to_slip_id IS NULL ORDER BY created_clock_min, rowid",
        (period_code, employee_id),
    ).fetchall()
    return [correction_dict(r) for r in rows]


def correction_dict(row) -> dict[str, Any]:
    d = dict(row)
    try:
        ev = json.loads(d.get("evidence_json") or "{}")
    except json.JSONDecodeError:
        ev = {}
    return {
        "id": d["id"], "from_period_code": d["from_period_code"],
        "to_period_code": d["to_period_code"], "employee_id": d["employee_id"],
        "leave_code": d["leave_code"], "source_key": d["source_key"],
        "delta_minutes": d["delta_minutes"], "delta_fen": d["delta_fen"],
        "delta_text": fen_to_yuan(d["delta_fen"]),
        "reason": d["reason"], "evidence": ev,
        "created_clock_min": d["created_clock_min"],
        "created_text": fmt_full(d["created_clock_min"]),
        "applied_to_slip_id": d["applied_to_slip_id"],
    }


def slip_dict(row) -> dict[str, Any]:
    d = dict(row)
    try:
        lines = json.loads(d.get("line_items_json") or "[]")
    except json.JSONDecodeError:
        lines = []
    try:
        corrs = json.loads(d.get("corrections_json") or "[]")
    except json.JSONDecodeError:
        corrs = []
    total = int(d["deduct_fen"]) + int(d["correction_fen"])
    return {
        "id": d["id"], "period_code": d["period_code"], "employee_id": d["employee_id"],
        "status": d["status"],
        "personal_minutes": d["personal_minutes"], "paid_minutes": d["paid_minutes"],
        "deduct_fen": d["deduct_fen"], "deduct_text": fen_to_yuan(d["deduct_fen"]),
        "correction_fen": d["correction_fen"], "correction_text": fen_to_yuan(d["correction_fen"]),
        "total_deduct_fen": total, "total_deduct_text": fen_to_yuan(total),
        "line_items": lines, "corrections": corrs,
        "locked_clock_min": d["locked_clock_min"],
        "locked_text": fmt_full(d["locked_clock_min"]) if d["locked_clock_min"] is not None else None,
        "locked_by": d["locked_by"],
        "paid_clock_min": d["paid_clock_min"],
        "paid_text": fmt_full(d["paid_clock_min"]) if d["paid_clock_min"] is not None else None,
        "paid_by": d["paid_by"],
    }


def _upsert_candidate_slip(conn, employee_id: str, period_code: str, now: int) -> dict[str, Any]:
    """open 薪期的候选工资单：由来源当前状态 + 待承接更正实时聚合。"""
    period = ensure_period(conn, period_code, clock_min=now)
    if period["status"] != "open":
        row = conn.execute(
            "SELECT * FROM pay_slips WHERE period_code=? AND employee_id=?",
            (period_code, employee_id)).fetchone()
        return slip_dict(row) if row else None
    lines = _leave_line(conn, employee_id, period_code)
    corrs = _pending_corrections(conn, period_code, employee_id)
    personal = sum(l["personal_minutes"] for l in lines)
    paid = sum(l["paid_minutes"] for l in lines)
    deduct = sum(l["deduct_fen"] for l in lines)
    corr_fen = sum(c["delta_fen"] for c in corrs)
    existing = conn.execute("SELECT id FROM pay_slips WHERE period_code=? AND employee_id=?",
                            (period_code, employee_id)).fetchone()
    payload_lines = json_dumps(lines)
    payload_corr = json_dumps(corrs)
    if existing:
        conn.execute(
            "UPDATE pay_slips SET status='candidate', personal_minutes=?, paid_minutes=?, "
            "deduct_fen=?, line_items_json=?, correction_fen=?, corrections_json=? "
            "WHERE id=?",
            (personal, paid, deduct, payload_lines, corr_fen, payload_corr, existing["id"]))
        sid = existing["id"]
    else:
        sid = new_id("ps-")
        conn.execute(
            "INSERT INTO pay_slips(id,period_code,employee_id,status,personal_minutes,paid_minutes,"
            "deduct_fen,line_items_json,correction_fen,corrections_json,created_clock_min) "
            "VALUES(?,?,?, 'candidate',?,?,?,?,?,?,?)",
            (sid, period_code, employee_id, personal, paid, deduct,
             payload_lines, corr_fen, payload_corr, now))
    return slip_dict(conn.execute("SELECT * FROM pay_slips WHERE id=?", (sid,)).fetchone())


# ---------------------------------------------------------------- 接收

def _record_transmission(conn, env: dict[str, Any], raw_bytes: int | None,
                         mode: str, event_count: int, now: int) -> int:
    body_text = json_dumps(env)
    payload_bytes = raw_bytes if raw_bytes is not None else len(body_text.encode("utf-8"))
    conn.execute(
        "INSERT INTO pay_transmissions(transport_no,mode,employee_id,period_code,payload_json,"
        "payload_bytes,event_count,status,received_clock_min) VALUES(?,?,?,?,?,?,?, 'received',?)",
        (env["transport_no"], mode, env.get("employee_id"), env.get("period_code"),
         body_text, payload_bytes, event_count, now),
    )
    return payload_bytes


def ingest_envelope(conn, env: dict[str, Any], *, raw_bytes: int | None = None,
                    actor: dict[str, Any] | None = None) -> dict[str, Any]:
    """接收一笔传输（事件或全稿声明）。传输号幂等；返回回执。"""
    if not isinstance(env, dict) or not env.get("transport_no"):
        raise error(422, "BAD_ENVELOPE", "信封缺少 transport_no（原传输号）")
    transport_no = str(env["transport_no"])
    mode = env.get("mode", "events")
    if mode not in ("events", "declaration"):
        raise error(422, "BAD_MODE", "mode 必须是 events 或 declaration")

    # 幂等：同一传输号重发直接返回既有回执，绝不重复应用
    old = conn.execute("SELECT * FROM pay_transmissions WHERE transport_no=?",
                       (transport_no,)).fetchone()
    if old:
        receipt = json.loads(old["receipt_json"] or "{}")
        return {"transport_no": transport_no, "status": "duplicate",
                "mode": old["mode"], "payload_bytes": old["payload_bytes"],
                "receipt": receipt, "already": True}

    # 故障模拟在开事务前抛出（接收方无任何记录）
    if _fault_matches(env):
        raise PayrollLoss(transport_no)

    now = services.get_now(conn)
    from .db import begin_immediate
    begin_immediate(conn)
    try:
        if mode == "events":
            receipt = _ingest_events(conn, env, raw_bytes, now)
        else:
            receipt = _ingest_declaration(conn, env, raw_bytes, now)
        conn.execute(
            "UPDATE pay_transmissions SET status='processed', receipt_json=?, "
            "processed_clock_min=? WHERE transport_no=?",
            (json_dumps(receipt), now, transport_no))
        conn.commit()
        return {"transport_no": transport_no, "status": "accepted",
                "mode": mode, "payload_bytes": receipt["payload_bytes"], "receipt": receipt}
    except PayrollLoss:
        conn.rollback()
        raise
    except Exception:
        conn.rollback()
        raise


def _ingest_events(conn, env: dict[str, Any], raw_bytes: int | None, now: int) -> dict[str, Any]:
    events = env.get("events")
    if events is None:
        events = [env["event"]] if env.get("event") else []
    if not events:
        raise error(422, "BAD_EVENT", "events 模式信封必须包含 event 或 events")
    employee_id = env.get("employee_id") or events[0].get("employee_id")
    period_code = env.get("period_code") or events[0].get("period_code")
    if not employee_id or not period_code:
        raise error(422, "BAD_EVENT", "信封必须带 employee_id 与 period_code")
    ensure_period(conn, period_code, clock_min=now)
    payload_bytes = _record_transmission(conn, env, raw_bytes, "events", len(events), now)

    applied, deduped = 0, 0
    affected: set[tuple[str, str]] = set()
    for ev in events:
        euid = str(ev["event_uid"])
        if conn.execute("SELECT 1 FROM pay_events WHERE event_uid=?", (euid,)).fetchone():
            deduped += 1
            continue
        kind = ev["kind"]
        if kind not in ("add", "revoke"):
            raise error(422, "BAD_EVENT_KIND", f"未知事件类型 {kind}")
        minutes = int(ev["minutes"])
        signed = int(ev.get("signed_minutes") or (minutes if kind == "add" else -minutes))
        conn.execute(
            "INSERT INTO pay_events(event_uid,transport_no,seq,employee_id,period_code,"
            "leave_code,source_key,event_kind,version,minutes,signed_minutes,leave_type,"
            "provisional,applied_clock_min) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (euid, env["transport_no"], int(ev["seq"]), ev.get("employee_id", employee_id),
             ev.get("period_code", period_code), ev["leave_code"], ev["source_key"], kind,
             int(ev["version"]), minutes, signed, ev.get("leave_type", "personal"),
             1 if ev.get("provisional") else 0, now),
        )
        _reconcile_source(conn, ev, now, employee_id, period_code)
        applied += 1
        affected.add((ev.get("employee_id", employee_id), ev.get("period_code", period_code)))

    for emp, per in affected:
        _post_event_reconcile(conn, emp, per, now)
    gaps = gap_report(conn, period_code, employee_id)["missing_seqs"]
    return {"applied": applied, "deduped": deduped, "event_count": len(events),
            "payload_bytes": payload_bytes, "missing_seqs": gaps}


def _reconcile_source(conn, ev: dict[str, Any], now: int,
                      employee_id: str, period_code: str) -> None:
    key = ev["source_key"]
    state = conn.execute("SELECT * FROM pay_source_state WHERE source_key=?", (key,)).fetchone()
    if ev["kind"] == "add":
        ver = int(ev["version"])
        if state is None:
            conn.execute(
                "INSERT INTO pay_source_state(source_key,employee_id,period_code,leave_code,"
                "segment_no,leave_type,current_version,effective_minutes,provisional,"
                "latest_event_uid,updated_clock_min) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (key, ev.get("employee_id", employee_id), ev.get("period_code", period_code),
                 ev["leave_code"],
                 int(ev.get("segment_no", 0)), ev.get("leave_type", "personal"), ver,
                 int(ev["minutes"]), 1 if ev.get("provisional") else 0, ev["event_uid"], now))
        elif ver > int(state["current_version"]):
            conn.execute(
                "UPDATE pay_source_state SET current_version=?, effective_minutes=?, "
                "leave_type=?, provisional=?, latest_event_uid=?, updated_clock_min=? "
                "WHERE source_key=?",
                (ver, int(ev["minutes"]), ev.get("leave_type", state["leave_type"]),
                 1 if ev.get("provisional") else int(state["provisional"]),
                 ev["event_uid"], now, key))
        # 旧版本 add 迟到：保留高版本现状，不降级
    else:  # revoke
        ver = int(ev["version"])
        if state is not None and ver == int(state["current_version"]):
            conn.execute(
                "UPDATE pay_source_state SET effective_minutes=0, latest_event_uid=?, "
                "updated_clock_min=? WHERE source_key=?",
                (ev["event_uid"], now, key))
        # revoke 针对旧版本（或先于 add 到达）：不覆盖；后续 add 版本对账自然收敛


def _post_event_reconcile(conn, employee_id: str, period_code: str, now: int) -> None:
    period = conn.execute("SELECT status FROM pay_periods WHERE code=?", (period_code,)).fetchone()
    if period is None or period["status"] == "open":
        _upsert_candidate_slip(conn, employee_id, period_code, now)
    else:
        _route_locked_correction(conn, employee_id, period_code, now)


def _route_locked_correction(conn, employee_id: str, period_code: str, now: int) -> None:
    """锁期/发薪后事件：与已锁工资单的假单快照比对，差额 upsert 到下一薪期。"""
    slip = conn.execute(
        "SELECT * FROM pay_slips WHERE period_code=? AND employee_id=? "
        "AND status IN ('locked','paid') ORDER BY locked_clock_min DESC LIMIT 1",
        (period_code, employee_id)).fetchone()
    locked_lines: dict[str, dict[str, Any]] = {}
    if slip:
        for ln in json.loads(slip["line_items_json"] or "[]"):
            locked_lines[ln["leave_code"]] = ln
    current = _leave_line(conn, employee_id, period_code)
    target = next_period_code(period_code)
    ensure_period(conn, target, clock_min=now)
    touched = {l["leave_code"] for l in current} | set(locked_lines)
    for code in touched:
        cur = next((l for l in current if l["leave_code"] == code), None)
        lock = locked_lines.get(code)
        cur_personal = cur["personal_minutes"] if cur else 0
        cur_paid = cur["paid_minutes"] if cur else 0
        cur_fen = cur["deduct_fen"] if cur else 0
        lock_personal = int(lock["personal_minutes"]) if lock else 0
        lock_fen = int(lock["deduct_fen"]) if lock else 0
        delta_min = cur_personal - lock_personal
        delta_fen = cur_fen - lock_fen
        if delta_min == 0 and delta_fen == 0 and cur_paid == (int(lock.get("paid_minutes", 0)) if lock else 0):
            continue
        # 证据：最近相关事件
        evs = conn.execute(
            "SELECT event_uid,event_kind,version,minutes FROM pay_events "
            "WHERE employee_id=? AND period_code=? AND leave_code=? ORDER BY seq DESC LIMIT 4",
            (employee_id, period_code, code)).fetchall()
        evidence = {"locked_slip_id": slip["id"] if slip else None,
                    "locked_personal_minutes": lock_personal, "locked_deduct_fen": lock_fen,
                    "current_personal_minutes": cur_personal, "current_deduct_fen": cur_fen,
                    "recent_events": [dict(e) for e in evs]}
        existing = conn.execute(
            "SELECT * FROM pay_corrections WHERE from_period_code=? AND employee_id=? AND leave_code=?",
            (period_code, employee_id, code)).fetchone()
        reason = f"{period_code} 锁期/发薪后 {code} 请假事实更正，差额转入 {target}"
        if existing:
            conn.execute(
                "UPDATE pay_corrections SET to_period_code=?, source_key=?, delta_minutes=?, "
                "delta_fen=?, reason=?, evidence_json=?, created_clock_min=? WHERE id=?",
                (target, (cur["sources"][0]["source_key"] if cur and cur["sources"] else code),
                 delta_min, delta_fen, reason, json_dumps(evidence), now, existing["id"]))
            corr_id = existing["id"]
            # 若目标期候选单已存在，刷新其更正汇总
            _upsert_candidate_slip(conn, employee_id, target, now)
        else:
            corr_id = new_id("pc-")
            conn.execute(
                "INSERT INTO pay_corrections(id,from_period_code,to_period_code,employee_id,"
                "leave_code,source_key,delta_minutes,delta_fen,reason,evidence_json,created_clock_min) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (corr_id, period_code, target, employee_id, code,
                 cur["sources"][0]["source_key"] if cur and cur["sources"] else code,
                 delta_min, delta_fen, reason, json_dumps(evidence), now))
            _upsert_candidate_slip(conn, employee_id, target, now)
        services.add_event(conn, type_="payroll.correction_routed",
                           message=f"工资更正：{employee_id} 的 {code} 在 {period_code} 锁期后变更，"
                                   f"差额 {fen_to_yuan(delta_fen)} 分转入 {target}",
                           payload={"correction_id": corr_id, "delta_minutes": delta_min,
                                    "delta_fen": delta_fen, "from": period_code, "to": target})


def _ingest_declaration(conn, env: dict[str, Any], raw_bytes: int | None, now: int) -> dict[str, Any]:
    employee_id = env["employee_id"]
    period_code = env["period_code"]
    revision = int(env.get("revision", 1))
    segments = env.get("segments") or []
    ensure_period(conn, period_code, env.get("label", ""),
                  env.get("period_start_min"), env.get("period_end_min"), clock_min=now)
    if conn.execute("SELECT 1 FROM pay_declarations WHERE employee_id=? AND period_code=? AND revision=?",
                    (employee_id, period_code, revision)).fetchone():
        raise error(409, "DECL_REVISION_CONFLICT",
                    f"{employee_id} {period_code} 的声明版本 revision={revision} 已存在；"
                    "全稿声明应使用递增 revision（同一传输号重发走幂等）")
    payload_bytes = _record_transmission(conn, env, raw_bytes, "declaration", len(segments), now)
    conn.execute(
        "INSERT INTO pay_declarations(id,transport_no,employee_id,period_code,revision,"
        "segment_count,segments_json,payload_bytes,received_clock_min) VALUES(?,?,?,?,?,?,?,?,?)",
        (new_id("pd-"), env["transport_no"], employee_id, period_code, revision,
         len(segments), json_dumps(segments), payload_bytes, now))
    keys = set()
    for s in segments:
        key = s["source_key"]
        keys.add(key)
        ver = int(s.get("version", revision))
        minutes = int(s.get("effective_minutes", s.get("minutes", 0)))
        state = conn.execute("SELECT * FROM pay_source_state WHERE source_key=?", (key,)).fetchone()
        if state is None:
            conn.execute(
                "INSERT INTO pay_source_state(source_key,employee_id,period_code,leave_code,"
                "segment_no,leave_type,current_version,effective_minutes,provisional,"
                "latest_event_uid,updated_clock_min) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (key, employee_id, period_code, s.get("leave_code", key.split("#")[0]),
                 int(s.get("segment_no", 0)), s.get("leave_type", "personal"), ver, minutes,
                 1 if s.get("provisional") else 0, env["transport_no"], now))
        else:
            conn.execute(
                "UPDATE pay_source_state SET current_version=?, effective_minutes=?, leave_type=?, "
                "provisional=?, updated_clock_min=? WHERE source_key=?",
                (max(int(state["current_version"]), ver), minutes,
                 s.get("leave_type", state["leave_type"]),
                 1 if s.get("provisional") else int(state["provisional"]), now, key))
    # 全稿之外的旧来源：本稿不再包含 -> 置零（全稿纠正语义）
    for r in conn.execute(
            "SELECT source_key FROM pay_source_state WHERE employee_id=? AND period_code=?",
            (employee_id, period_code)).fetchall():
        if r["source_key"] not in keys:
            conn.execute("UPDATE pay_source_state SET effective_minutes=0, updated_clock_min=? "
                         "WHERE source_key=?", (now, r["source_key"]))
    _post_event_reconcile(conn, employee_id, period_code, now)
    return {"applied_segments": len(segments), "revision": revision,
            "payload_bytes": payload_bytes, "missing_seqs": []}


# ---------------------------------------------------------------- 查缺 / 查询

def gap_report(conn, period_code: str, employee_id: str | None = None) -> dict[str, Any]:
    out: dict[str, list[int]] = {}
    sql = "SELECT employee_id, seq FROM pay_events WHERE period_code=?"
    args: list[Any] = [period_code]
    if employee_id:
        sql += " AND employee_id=?"
        args.append(employee_id)
    seqs_by_emp: dict[str, list[int]] = {}
    for r in conn.execute(sql + " ORDER BY seq", args):
        seqs_by_emp.setdefault(r["employee_id"], []).append(int(r["seq"]))
    for emp, seqs in seqs_by_emp.items():
        head = max(seqs)
        have = set(seqs)
        missing = [n for n in range(1, head + 1) if n not in have]
        if missing:
            out[emp] = missing
    return {"period_code": period_code, "gaps": out,
            "missing_seqs": out.get(employee_id, []) if employee_id else
            sorted({n for xs in out.values() for n in xs})}


def query_transmission(conn, transport_no: str) -> dict[str, Any] | None:
    r = conn.execute("SELECT * FROM pay_transmissions WHERE transport_no=?",
                     (transport_no,)).fetchone()
    if not r:
        return None
    d = dict(r)
    try:
        d["payload"] = json.loads(d.pop("payload_json"))
    except json.JSONDecodeError:
        d["payload"] = None
    try:
        d["receipt"] = json.loads(d.get("receipt_json") or "{}")
    except json.JSONDecodeError:
        d["receipt"] = {}
    d["payload_bytes"] = int(d["payload_bytes"])
    return d


# ---------------------------------------------------------------- 锁期 / 发薪

def lock_period(conn, actor: dict[str, Any], code: str, force: bool = False) -> dict[str, Any]:
    from .db import begin_immediate
    begin_immediate(conn)
    try:
        now = services.get_now(conn)
        p = conn.execute("SELECT * FROM pay_periods WHERE code=?", (code,)).fetchone()
        if not p:
            raise error(404, "PERIOD_NOT_FOUND", f"薪期 {code} 不存在，请先创建/接收数据")
        if p["status"] != "open":
            raise error(409, "PERIOD_NOT_OPEN",
                        f"薪期 {code} 已 {p['status']}，锁期快照不可改写；更正进入下期差额",
                        current=period_detail(conn, code))
        gaps = gap_report(conn, code)
        if gaps["gaps"] and not force:
            raise error(409, "EVENT_GAP",
                        "事件顺序有缺号，必须凭原传输号查询/重试补全后才能锁期",
                        gaps=gaps, current=period_detail(conn, code))
        # 为所有有来源状态或待承接更正的员工落锁快照
        emp_ids = {r["employee_id"] for r in conn.execute(
            "SELECT DISTINCT employee_id FROM pay_source_state WHERE period_code=?", (code,))}
        emp_ids |= {r["employee_id"] for r in conn.execute(
            "SELECT DISTINCT employee_id FROM pay_corrections WHERE to_period_code=? "
            "AND applied_to_slip_id IS NULL", (code,))}
        slips = []
        for emp in sorted(emp_ids):
            slip = _upsert_candidate_slip(conn, emp, code, now)
            conn.execute(
                "UPDATE pay_slips SET status='locked', locked_clock_min=?, locked_by=? "
                "WHERE id=?", (now, actor["id"], slip["id"]))
            conn.execute(
                "UPDATE pay_corrections SET applied_to_slip_id=? WHERE to_period_code=? "
                "AND employee_id=? AND applied_to_slip_id IS NULL",
                (slip["id"], code, emp))
            slips.append(slip_dict(conn.execute(
                "SELECT * FROM pay_slips WHERE id=?", (slip["id"],)).fetchone()))
        conn.execute(
            "UPDATE pay_periods SET status='locked', locked_clock_min=?, locked_by=? WHERE code=?",
            (now, actor["id"], code))
        services.add_event(conn, type_="payroll.period_locked", actor=actor, clock_min=now,
                           message=f"{actor['name']} 锁定薪期 {code}：{len(slips)} 张工资单快照固化，"
                                   "锁后更正只进下期差额",
                           payload={"code": code, "slip_count": len(slips),
                                    "total_deduct_fen": sum(s["total_deduct_fen"] for s in slips)})
        conn.commit()
        return period_detail(conn, code)
    except Exception:
        conn.rollback()
        raise


def pay_period(conn, actor: dict[str, Any], code: str) -> dict[str, Any]:
    from .db import begin_immediate
    begin_immediate(conn)
    try:
        now = services.get_now(conn)
        p = conn.execute("SELECT * FROM pay_periods WHERE code=?", (code,)).fetchone()
        if not p:
            raise error(404, "PERIOD_NOT_FOUND", f"薪期 {code} 不存在")
        if p["status"] == "paid":
            raise error(409, "PERIOD_ALREADY_PAID", f"薪期 {code} 已真正发薪，工资单不可回写",
                        current=period_detail(conn, code))
        if p["status"] != "locked":
            raise error(409, "PERIOD_NOT_LOCKED",
                        "必须先锁期生成快照，才能执行真正发薪（接受/锁期/发薪三分离）",
                        current=period_detail(conn, code))
        n = conn.execute(
            "UPDATE pay_slips SET status='paid', paid_clock_min=?, paid_by=? "
            "WHERE period_code=? AND status='locked'", (now, actor["id"], code)).rowcount
        conn.execute("UPDATE pay_periods SET status='paid', paid_clock_min=?, paid_by=? WHERE code=?",
                     (now, actor["id"], code))
        services.add_event(conn, type_="payroll.period_paid", actor=actor, clock_min=now,
                           message=f"{actor['name']} 执行薪期 {code} 发薪：{n} 张工资单标记已发，"
                                   "原工资单与原请假事实永久保留",
                           payload={"code": code, "slip_count": n})
        conn.commit()
        return period_detail(conn, code)
    except Exception:
        conn.rollback()
        raise


def period_detail(conn, code: str) -> dict[str, Any]:
    p = conn.execute("SELECT * FROM pay_periods WHERE code=?", (code,)).fetchone()
    if not p:
        return None
    d = dict(p)
    d["status_text"] = {"open": "接受中/未锁期", "locked": "已锁期", "paid": "已发薪"}[p["status"]]
    d["created_text"] = fmt_full(p["created_clock_min"])
    d["locked_text"] = fmt_full(p["locked_clock_min"]) if p["locked_clock_min"] is not None else None
    d["paid_text"] = fmt_full(p["paid_clock_min"]) if p["paid_clock_min"] is not None else None
    slips = [slip_dict(r) for r in conn.execute(
        "SELECT * FROM pay_slips WHERE period_code=? ORDER BY employee_id", (code,))]
    txs = [dict(r) for r in conn.execute(
        "SELECT transport_no,mode,employee_id,event_count,payload_bytes,status,received_clock_min "
        "FROM pay_transmissions WHERE period_code=? ORDER BY received_clock_min,rowid", (code,))]
    for t in txs:
        t["received_text"] = fmt_full(t["received_clock_min"])
    corrs = [correction_dict(r) for r in conn.execute(
        "SELECT * FROM pay_corrections WHERE from_period_code=? OR to_period_code=? "
        "ORDER BY created_clock_min,rowid", (code, code))]
    d["slips"] = slips
    d["transmissions"] = txs
    d["corrections"] = corrs
    d["gap"] = gap_report(conn, code)
    d["transmission_count"] = len(txs)
    d["payload_bytes_total"] = sum(int(t["payload_bytes"]) for t in txs)
    return d


def list_periods(conn) -> list[dict[str, Any]]:
    out = []
    for p in conn.execute("SELECT * FROM pay_periods ORDER BY code").fetchall():
        d = dict(p)
        agg = conn.execute(
            "SELECT COUNT(*) c, COALESCE(SUM(deduct_fen+correction_fen),0) fen FROM pay_slips "
            "WHERE period_code=?", (p["code"],)).fetchone()
        txn = conn.execute("SELECT COUNT(*) c, COALESCE(SUM(payload_bytes),0) b FROM pay_transmissions "
                           "WHERE period_code=?", (p["code"],)).fetchone()
        d["slip_count"] = agg["c"]
        d["total_deduct_fen"] = int(agg["fen"])
        d["transmission_count"] = txn["c"]
        d["payload_bytes_total"] = int(txn["b"])
        out.append(d)
    return out


def protocol_spec() -> dict[str, Any]:
    return {
        "name": "星桥本地工资模拟端协议（虚构教学）",
        "version": "1.0",
        "money_rule": {
            "personal_leave_rate_yuan_per_hour": 10,
            "unit": "分(fen)整数计算",
            "rounding": "ROUND_HALF_UP（半分进一）",
            "formula_fen": "ceil_half(minutes * 10 * 100 / 60)",
            "examples": {"480_min": "80.00元（原请8h候选）", "300_min": "50.00元（实休5h）",
                         "1_min": "0.17元"},
            "provisional": "未核实际前按批准时长计算并标记 provisional=true（暂定）",
        },
        "lifecycle": ["ingest(接受传输，传输号幂等)", "lock(锁期+查缺+快照工资单)",
                      "pay(真正发薪，工资单不可回写)"],
        "chosen_mode": "events（带来源的正负事件）",
        "envelope_event": {
            "transport_no": "每笔传输唯一传输号；未知回执时用 GET /api/payroll/transmissions/{transport_no} 查询，再用同一传输号重试",
            "mode": "events",
            "employee_id": "工号/员工id", "period_code": "薪资期，如 PW-00",
            "event": {
                "event_uid": "事件唯一ID（去重）", "seq": "同员工同期从1开始的持久单调序号（查缺）",
                "kind": "add=该来源版本全量分钟；revoke=撤销指定版本",
                "source_key": "原假单段稳定来源，如 LV-001#S1",
                "leave_code": "假单号 LV-001", "segment_no": 1, "version": 1,
                "minutes": "add=当前全量分钟；revoke=被撤版本分钟（正数）",
                "leave_type": "personal|paid", "provisional": "1=批准时长暂定，0=已核实实际",
            },
        },
        "reconciliation": "按 source_key 做版本对账：高版本 add 覆盖；revoke 仅匹配当前版本时清零；"
                          "重复 event_uid/transport_no 不重复应用；seq 缺号锁期被 EVENT_GAP 拦截。",
        "declaration_mode": {
            "mode": "declaration", "revision": "递增全稿版本",
            "segments": "当期该员工完整段集合（每次小改也重传全部 80 段）",
            "semantics": "后到全稿替换当期集合，可纠正漏中间通知；同 revision 不同传输拒绝",
        },
        "late_correction": "锁期/发薪后事件不回写原工资单；按 leave_code 与锁期快照差额 upsert "
                           "pay_corrections 转入下一薪期，原单与原请假事实保留。",
        "endpoints": [
            "POST /api/payroll/ingest", "GET /api/payroll/transmissions/{transport_no}",
            "POST /api/payroll/periods", "GET /api/payroll/periods",
            "GET /api/payroll/periods/{code}", "POST /api/payroll/periods/{code}/lock",
            "POST /api/payroll/periods/{code}/pay", "POST /api/payroll/test/fault",
            "GET /api/payroll/spec",
        ],
        "error_codes": ["BAD_ENVELOPE", "BAD_MODE", "TRANSPORT_UNKNOWN", "DECL_REVISION_CONFLICT",
                        "EVENT_GAP", "PERIOD_NOT_FOUND", "PERIOD_NOT_OPEN", "PERIOD_NOT_LOCKED",
                        "PERIOD_ALREADY_PAID", "PAYROLL_SIM_LOSS"],
    }
