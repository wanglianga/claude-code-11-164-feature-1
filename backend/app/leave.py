"""请假 / 销假 / 替班核查 / 假额 / 工资同步发件箱 业务层。

事实口径（题目虚构规则）：
- 员工只能在**已发布班次**内选择请假分钟范围；服务端把请求区间与当前责任班次求交，
  按班次切成 leave_segments：休息空档与班外时间被裁剪（不扣），跨班分别成段，
  跨午夜的一个班仍是连续坐标的一段（墙钟跨日由展示层标注）。
- 请假单是 append-only 事实：没有删除接口；批准后只能走“销假/实际回岗”更正。
- 实际回岗三段证据：员工申报 claimed -> 现场负责人记录 site_recorded -> 经理确认 confirmed；
  员工点撤回/申报不证明已工作。只有 confirmed 才缩减实际请假分钟、回补有薪额度、释放计划块。
- 事假无额度：扣薪按确认实际分钟 ×10 元/h、整数分半分进一（paymoney）；
  未核实际前工资候选按批准时长（事件 provisional=1）列暂定。
- 有薪假直接占用按员工+薪期给定的分钟额度，不扣工资；额度不足批准被拒（PAID_QUOTA_EXCEEDED），
  系统绝不自动改事假，必须员工本人重新选择（reselect）并再次确认。
- 批准要求主管逐段核查“同岗替班安排”（技能覆盖 + 时间不冲突）；替班者实际接岗后，
  原人提前回岗不自动移除替班责任，由现场主管对剩余范围作责任归属决定。
- 工资衔接采用带来源的正负事件：状态变更写 leave_sync_outbox（持久 seq/transport_no/event_uid），
  提交后由 flush_outbox 投递到本地工资模拟端；失败可凭传输号查询、同号重试，幂等不重复。
"""
from __future__ import annotations

import json
import sqlite3
from typing import Any

from . import payroll, services
from .db import begin_immediate, new_id
from .deps import error
from .paymoney import fen_to_yuan, leave_deduct_fen
from .serializers import employee_brief, load_maps, json_dumps, shift_dict
from .timeutil import fmt_full, range_text

LEAVE_STATUS_LABEL = {
    "submitted": "待主管批准", "approved": "已批准", "rejected": "已拒绝", "cancelled": "已撤回",
}
RETURN_STATUS_LABEL = {
    "claimed": "员工已申报·待现场记录", "site_recorded": "现场已记录·待经理确认",
    "confirmed": "经理已确认·销假生效", "rejected": "已驳回", "cancelled": "已撤回",
}
COVERAGE_STATUS_LABEL = {
    "planned": "替班计划", "partial_actual": "替班已实际接部分时长",
    "full_actual": "替班已实际接满", "resolved": "剩余责任已由现场主管明确", "none": "主管明确不安排替班",
}


# ---------------------------------------------------------------- 编码 / 基础

def _next_code(conn, table: str, col: str, prefix: str, width: int = 3) -> str:
    row = conn.execute(f"SELECT COALESCE(MAX(CAST(SUBSTR({col}, {len(prefix) + 1}) AS INTEGER)),0) AS m FROM {table}").fetchone()
    return f"{prefix}{int(row['m']) + 1:0{width}d}"


def leave_code(conn) -> str:
    return _next_code(conn, "leave_requests", "code", "LV-")


def return_code(conn) -> str:
    return _next_code(conn, "leave_returns", "code", "LR-")


def _get_leave(conn, leave_id: str) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM leave_requests WHERE id=?", (leave_id,)).fetchone()
    if not row:
        raise error(404, "LEAVE_NOT_FOUND", "请假单不存在")
    return row


def _money_for_segments(conn, leave_id: str, leave_type: str) -> int:
    if leave_type != "personal":
        return 0
    total = conn.execute(
        "SELECT COALESCE(SUM(effective_minutes),0) AS m FROM leave_segments WHERE leave_id=?",
        (leave_id,)).fetchone()["m"]
    return leave_deduct_fen(int(total))


# ---------------------------------------------------------------- 区间裁剪

def clip_ranges_to_shifts(conn, employee_id: str, ranges: list[dict[str, Any]],
                          exclude_leave_id: str | None = None) -> list[dict[str, Any]]:
    """把员工选择的绝对区间与该员工当前已发布责任班次求交，按班产出段规格。

    返回 [{shift_id, code, post_id, start_min, end_min, planned_minutes,
           shift_start, shift_end, requested_index, excluded_minutes}]。
    休息空档/班外部分自然不进入任何段。``exclude_leave_id`` 用于重新选择时
    排除本单自己的旧段（旧段随后会被重建）。
    """
    if not ranges:
        raise error(422, "NO_RANGES", "请至少选择一个请假分钟范围")
    norm = []
    for i, r in enumerate(ranges):
        rs, re_ = int(r["start_min"]), int(r["end_min"])
        if re_ <= rs:
            raise error(422, "BAD_RANGE", f"第 {i + 1} 个范围结束必须晚于开始（跨午夜请用连续绝对坐标）")
        norm.append((i, rs, re_))
    # 请求区间之间不得重叠
    ordered = sorted(norm, key=lambda x: x[1])
    for a, b in zip(ordered, ordered[1:]):
        if b[1] < a[2]:
            raise error(422, "RANGES_OVERLAP", "选择的多个请假范围相互重叠，请合并或调整")

    resp = conn.execute(
        "SELECT r.shift_id, r.post_id, r.start_min AS rs, r.end_min AS re, s.code AS code "
        "FROM responsibilities r JOIN shifts s ON s.id=r.shift_id "
        "WHERE r.assignee_id=? ORDER BY r.start_min", (employee_id,)).fetchall()
    if not resp:
        raise error(409, "NO_PUBLISHED_SHIFT",
                    "该员工当前没有已发布班次，不能在已发布班次内选择请假范围")

    segments: list[dict[str, Any]] = []
    for idx, rs, re_ in norm:
        clipped_total = 0
        for r in resp:
            lo, hi = max(rs, int(r["rs"])), min(re_, int(r["re"]))
            if hi <= lo:
                continue
            segments.append({
                "shift_id": r["shift_id"], "code": r["code"], "post_id": r["post_id"],
                "start_min": lo, "end_min": hi, "planned_minutes": hi - lo,
                "shift_start": int(r["rs"]), "shift_end": int(r["re"]),
                "requested_index": idx,
            })
            clipped_total += hi - lo
        if clipped_total == 0:
            raise error(422, "RANGE_OUTSIDE_SHIFTS",
                        f"范围 {fmt_full(rs)} → {fmt_full(re_)} 与该员工任何已发布班次都不相交；"
                        "请假范围必须落在已发布班次内（休息空档不扣）")
        excluded = (re_ - rs) - clipped_total
        if excluded > 0:
            # 挂到该请求产生的最后一段上仅作展示汇总
            for seg in reversed(segments):
                if seg["requested_index"] == idx:
                    seg["excluded_minutes"] = seg.get("excluded_minutes", 0) + excluded
                    break
    if not segments:
        raise error(422, "NO_SEGMENT", "未能从所选范围切出任何班次内请假段")

    # 同一薪资期约束（跨周范围需分单提交）
    periods = {payroll.period_code_for_min(s["start_min"]) for s in segments}
    if len(periods) > 1:
        raise error(422, "LEAVE_CROSSES_PERIOD",
                    "所选范围跨越了两个薪资期（公司周），请按薪资期分别提交请假单")

    # 与既有在途/已批准请假段冲突检查（含本单重建场景由调用方排除自身）
    clash_sql = (
        "SELECT l.code FROM leave_segments ls JOIN leave_requests l ON l.id=ls.leave_id "
        "WHERE l.employee_id=? AND l.status IN ('submitted','approved') "
        "AND ls.start_min < ? AND ls.end_min > ?")
    for s in segments:
        clash_args: list[Any] = [employee_id, s["end_min"], s["start_min"]]
        sql = clash_sql
        if exclude_leave_id:
            sql += " AND l.id <> ?"
            clash_args.append(exclude_leave_id)
        clash = conn.execute(sql + " LIMIT 1", clash_args).fetchone()
        if clash:
            raise error(409, "LEAVE_OVERLAP",
                        f"所选范围与已有请假单 {clash['code']} 的请假段重叠，不能重复请假",
                        existing_code=clash["code"])
    return segments


# ---------------------------------------------------------------- 序列化

def _return_dict(conn, r: sqlite3.Row | dict[str, Any], maps: dict[str, Any]) -> dict[str, Any]:
    d = dict(r)
    seg = conn.execute("SELECT * FROM leave_segments WHERE id=?", (d["segment_id"],)).fetchone()
    leave = conn.execute("SELECT code FROM leave_requests WHERE id=?", (d["leave_id"],)).fetchone()
    return {
        "id": d["id"], "code": d["code"], "leave_id": d["leave_id"],
        "leave_code": leave["code"] if leave else None,
        "segment_id": d["segment_id"],
        "segment_source_key": seg["source_key"] if seg else None,
        "shift_code": None,
        "ret_start_min": d["ret_start_min"], "ret_end_min": d["ret_end_min"],
        "ret_start_text": fmt_full(d["ret_start_min"]), "ret_end_text": fmt_full(d["ret_end_min"]),
        "range_text": range_text(d["ret_start_min"], d["ret_end_min"]),
        "minutes": d["minutes"], "claim_note": d["claim_note"],
        "status": d["status"], "status_label": RETURN_STATUS_LABEL.get(d["status"], d["status"]),
        "claimed_clock_min": d["claimed_clock_min"], "claimed_text": fmt_full(d["claimed_clock_min"]),
        "site_record_clock_min": d["site_record_clock_min"],
        "site_record_text": fmt_full(d["site_record_clock_min"]) if d["site_record_clock_min"] is not None else None,
        "site_record_by": maps["employees"].get(d["site_record_by"], {}).get("name") if d["site_record_by"] else None,
        "site_note": d["site_note"],
        "confirmed_clock_min": d["confirmed_clock_min"],
        "confirmed_text": fmt_full(d["confirmed_clock_min"]) if d["confirmed_clock_min"] is not None else None,
        "confirmed_by": maps["employees"].get(d["confirmed_by"], {}).get("name") if d["confirmed_by"] else None,
        "reject_reason": d["reject_reason"], "operation_id": d["operation_id"],
    }


def _coverage_dict(conn, c: sqlite3.Row | dict[str, Any], maps: dict[str, Any]) -> dict[str, Any]:
    d = dict(c)
    sub = maps["employees"].get(d["substitute_employee_id"]) if d["substitute_employee_id"] else None
    actuals = [dict(a) for a in conn.execute(
        "SELECT * FROM leave_coverage_actuals WHERE coverage_id=? ORDER BY clock_min,rowid", (d["id"],))]
    actual_minutes = sum(int(a["minutes"]) for a in actuals)
    decisions = [dict(x) for x in conn.execute(
        "SELECT * FROM leave_responsibility_decisions WHERE coverage_id=? ORDER BY clock_min,rowid",
        (d["id"],))]
    dec_out = []
    for x in decisions:
        owner = maps["employees"].get(x["owner_employee_id"])
        dec_by = maps["employees"].get(x["decision_by"])
        dec_out.append({**x, "owner_name": owner["name"] if owner else x["owner_employee_id"],
                        "decision_by_name": dec_by["name"] if dec_by else x["decision_by"],
                        "range_text": range_text(x["range_start_min"], x["range_end_min"]),
                        "clock_text": fmt_full(x["clock_min"])})
    return {
        "id": d["id"], "leave_id": d["leave_id"], "segment_id": d["segment_id"],
        "shift_id": d["shift_id"], "post_id": d["post_id"], "post_name": maps["posts"].get(d["post_id"], {}).get("name", d["post_id"]),
        "substitute_employee_id": d["substitute_employee_id"],
        "substitute": employee_brief(sub),
        "planned_minutes": d["planned_minutes"],
        "status": d["status"], "status_label": COVERAGE_STATUS_LABEL.get(d["status"], d["status"]),
        "note": d["note"], "decided_by": d["decided_by"],
        "decided_clock_min": d["decided_clock_min"],
        "decided_text": fmt_full(d["decided_clock_min"]) if d["decided_clock_min"] is not None else None,
        "created_clock_min": d["created_clock_min"],
        "actual_minutes": actual_minutes,
        "actuals": [{**a, "range_text": range_text(a["start_min"], a["end_min"]),
                     "clock_text": fmt_full(a["clock_min"])} for a in actuals],
        "decisions": dec_out,
    }


def leave_detail(conn, leave_row: sqlite3.Row | dict[str, Any],
                 maps: dict[str, Any] | None = None, now: int | None = None) -> dict[str, Any]:
    d = dict(leave_row)
    maps = maps or load_maps(conn)
    now = services.get_now(conn) if now is None else now
    emp = maps["employees"].get(d["employee_id"])
    segments = []
    for s in conn.execute("SELECT * FROM leave_segments WHERE leave_id=? ORDER BY segment_no", (d["id"],)):
        sd = dict(s)
        sh = conn.execute("SELECT * FROM shifts WHERE id=?", (sd["shift_id"],)).fetchone()
        seg_returns = [dict(r) for r in conn.execute(
            "SELECT * FROM leave_returns WHERE segment_id=? AND status='confirmed' ORDER BY claimed_clock_min",
            (sd["id"],))]
        returned = sum(int(r["minutes"]) for r in seg_returns)
        segments.append({
            "id": sd["id"], "segment_no": sd["segment_no"], "source_key": sd["source_key"],
            "shift_id": sd["shift_id"], "shift_code": sh["code"] if sh else sd["shift_id"],
            "post_id": sd["post_id"], "post_name": maps["posts"].get(sd["post_id"], {}).get("name", sd["post_id"]),
            "start_min": sd["start_min"], "end_min": sd["end_min"],
            "start_text": fmt_full(sd["start_min"]), "end_text": fmt_full(sd["end_min"]),
            "range_text": range_text(sd["start_min"], sd["end_min"]),
            "shift_range_text": range_text(sh["start_min"], sh["end_min"]) if sh else None,
            "planned_minutes": sd["planned_minutes"],
            "effective_minutes": sd["effective_minutes"],
            "returned_minutes": returned,
            "version": sd["version"],
        })
    returns = [_return_dict(conn, r, maps) for r in conn.execute(
        "SELECT * FROM leave_returns WHERE leave_id=? ORDER BY claimed_clock_min,rowid", (d["id"],))]
    coverages = [_coverage_dict(conn, c, maps) for c in conn.execute(
        "SELECT * FROM leave_coverages WHERE leave_id=? ORDER BY created_clock_min,rowid", (d["id"],))]
    outbox = [dict(o) for o in conn.execute(
        "SELECT transport_no,event_uid,seq,source_key,event_kind,version,minutes,signed_minutes,"
        "provisional,status,attempts,last_error,payload_bytes,sent_clock_min,created_clock_min "
        "FROM leave_sync_outbox WHERE leave_id=? ORDER BY seq", (d["id"],))]
    quota_row = conn.execute(
        "SELECT * FROM leave_paid_quota WHERE employee_id=? AND period_code=?",
        (d["employee_id"], d["period_code"])).fetchone()
    quota = None
    if quota_row:
        q = dict(quota_row)
        quota = {**q, "available_minutes": int(q["granted_minutes"]) - int(q["consumed_minutes"])}
    timeline = [services.audit_dict(r) for r in conn.execute(
        "SELECT * FROM audit_events WHERE request_id=? ORDER BY clock_min,rowid", (d["id"],))]
    candidate_fen = int(d["provisional_deduct_fen"])
    actual_fen = int(d["actual_deduct_fen"])
    verified = int(d["returned_minutes"]) > 0 or d["status"] != "approved"
    return {
        "id": d["id"], "code": d["code"], "employee_id": d["employee_id"],
        "employee": employee_brief(emp),
        "leave_type": d["leave_type"],
        "leave_type_label": "事假（无带薪额度·按实际小时扣薪）" if d["leave_type"] == "personal"
                              else "有薪假（扣给定分钟额度·不扣工资）",
        "status": d["status"], "status_label": LEAVE_STATUS_LABEL.get(d["status"], d["status"]),
        "reason": d["reason"], "period_code": d["period_code"],
        "created_clock_min": d["created_clock_min"], "created_text": fmt_full(d["created_clock_min"]),
        "decided_clock_min": d["decided_clock_min"],
        "decided_text": fmt_full(d["decided_clock_min"]) if d["decided_clock_min"] is not None else None,
        "approver_id": d["approver_id"],
        "approver_name": maps["employees"].get(d["approver_id"], {}).get("name") if d["approver_id"] else None,
        "reject_reason": d["reject_reason"], "operation_id": d["operation_id"],
        "planned_minutes": d["planned_minutes"], "returned_minutes": d["returned_minutes"],
        "actual_minutes": d["actual_minutes"],
        "planned_text": _dur(d["planned_minutes"]), "actual_text": _dur(d["actual_minutes"]),
        "provisional_deduct_fen": candidate_fen,
        "provisional_deduct_text": fen_to_yuan(candidate_fen),
        "actual_deduct_fen": actual_fen, "actual_deduct_text": fen_to_yuan(actual_fen),
        "salary_candidate": {
            "minutes": d["actual_minutes"] if verified else d["planned_minutes"],
            "deduct_fen": actual_fen if verified else candidate_fen,
            "deduct_text": fen_to_yuan(actual_fen if verified else candidate_fen),
            "provisional": not verified,
            "note": ("已有经理确认的实际回岗，按核实实际分钟计算" if verified
                     else "尚未核实际回岗，工资候选按批准时长列暂定"),
        },
        "quota": quota,
        "segments": segments, "returns": returns, "coverages": coverages,
        "sync_events": outbox, "timeline": timeline, "now_min": now,
    }


def _dur(minutes: int) -> str:
    from .timeutil import fmt_duration
    return fmt_duration(int(minutes))


def list_leaves(conn, actor: dict[str, Any]) -> list[dict[str, Any]]:
    maps = load_maps(conn)
    if actor["role"] == "employee":
        rows = conn.execute(
            "SELECT * FROM leave_requests WHERE employee_id=? ORDER BY created_clock_min DESC,rowid DESC",
            (actor["id"],)).fetchall()
    else:
        rows = conn.execute(
            "SELECT * FROM leave_requests ORDER BY created_clock_min DESC,rowid DESC").fetchall()
    return [leave_detail(conn, r, maps) for r in rows]


# ---------------------------------------------------------------- 申请 / 重新选择

def create_leave(conn, actor: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    begin_immediate(conn)
    try:
        now = services.get_now(conn)
        ltype = body["leave_type"]
        if ltype not in ("personal", "paid"):
            raise error(422, "BAD_LEAVE_TYPE", "leave_type 必须是 personal 或 paid")
        if actor["role"] == "employee":
            employee_id = actor["id"]
            if body.get("employee_id") and body["employee_id"] != actor["id"]:
                raise error(403, "FORBIDDEN", "员工只能以本人名义请假")
        else:
            employee_id = body.get("employee_id") or actor["id"]
        emp = conn.execute("SELECT * FROM employees WHERE id=?", (employee_id,)).fetchone()
        if not emp or not emp["active"]:
            raise error(404, "EMPLOYEE_NOT_FOUND", "员工不存在或已停用")

        segments = clip_ranges_to_shifts(conn, employee_id, body["ranges"])
        period_code = payroll.period_code_for_min(segments[0]["start_min"])
        planned_total = sum(s["planned_minutes"] for s in segments)

        code = leave_code(conn)
        lid = new_id("lv-")
        op = new_id("op-")
        conn.execute(
            "INSERT INTO leave_requests(id,code,employee_id,leave_type,status,reason,period_code,"
            "created_clock_min,planned_minutes,returned_minutes,actual_minutes,"
            "provisional_deduct_fen,actual_deduct_fen,operation_id) "
            "VALUES(?,?,?,?, 'submitted',?,?,?, ?,0,?, ?,?,?)",
            (lid, code, employee_id, ltype, body.get("reason", ""), period_code, now,
             planned_total, planned_total,
             leave_deduct_fen(planned_total) if ltype == "personal" else 0,
             leave_deduct_fen(planned_total) if ltype == "personal" else 0, op))
        for i, s in enumerate(segments, start=1):
            sid = new_id("ls-")
            source_key = f"{code}#S{i}"
            conn.execute(
                "INSERT INTO leave_segments(id,leave_id,segment_no,source_key,shift_id,employee_id,"
                "post_id,period_code,start_min,end_min,planned_minutes,effective_minutes,version,"
                "created_clock_min,updated_clock_min) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,1,?,?)",
                (sid, lid, i, source_key, s["shift_id"], employee_id, s["post_id"], period_code,
                 s["start_min"], s["end_min"], s["planned_minutes"], s["planned_minutes"], now, now))
            s["id"] = sid
        services.add_event(conn, type_="leave.created", operation_id=op, request_id=lid, actor=actor,
                           clock_min=now,
                           message=f"{emp['name']} 提交 {code}（{'事假' if ltype=='personal' else '有薪假'}）："
                                   f"{len(segments)} 个班次内段、共 {_dur(planned_total)}；"
                                   "休息空档/班外时间已裁剪不计",
                           payload={"code": code, "leave_type": ltype, "period_code": period_code,
                                    "planned_minutes": planned_total,
                                    "segments": [{"source_key": f"{code}#S{i}", **{k: s[k] for k in
                                                  ('shift_id','start_min','end_min','planned_minutes')}}
                                                 for i, s in enumerate(segments, 1)]})
        conn.commit()
        return leave_detail(conn, _get_leave(conn, lid))
    except Exception:
        conn.rollback()
        raise


def reselect_leave(conn, actor: dict[str, Any], leave_id: str, body: dict[str, Any]) -> dict[str, Any]:
    """额度不足被拒后的“本人重新选择并确认”：仅提交中、本人可改类型/范围后重新待批。"""
    begin_immediate(conn)
    try:
        now = services.get_now(conn)
        lv = _get_leave(conn, leave_id)
        if actor["role"] == "employee" and lv["employee_id"] != actor["id"]:
            raise error(403, "FORBIDDEN", "只能重新选择本人的请假单")
        if lv["status"] != "submitted":
            raise error(409, "LEAVE_NOT_SUBMITTED",
                        f"请假单 {lv['code']} 当前为 {lv['status']}，不能重新选择；已批准的变更请走销假",
                        current=leave_detail(conn, lv))
        ltype = body.get("leave_type", lv["leave_type"])
        if ltype not in ("personal", "paid"):
            raise error(422, "BAD_LEAVE_TYPE", "leave_type 必须是 personal 或 paid")
        segments = clip_ranges_to_shifts(conn, lv["employee_id"], body["ranges"],
                                          exclude_leave_id=leave_id)
        period_code = payroll.period_code_for_min(segments[0]["start_min"])
        planned_total = sum(s["planned_minutes"] for s in segments)
        # 清理旧段（尚无事件/批准事实；outbox 不会有本单行，因为未批准）
        old_seg_ids = [r["id"] for r in conn.execute(
            "SELECT id FROM leave_segments WHERE leave_id=?", (leave_id,)).fetchall()]
        if old_seg_ids:
            conn.execute("DELETE FROM leave_segment_versions WHERE segment_id IN ({})".format(
                ",".join("?" * len(old_seg_ids))), old_seg_ids)
            conn.execute("DELETE FROM leave_segments WHERE leave_id=?", (leave_id,))
        for i, s in enumerate(segments, start=1):
            conn.execute(
                "INSERT INTO leave_segments(id,leave_id,segment_no,source_key,shift_id,employee_id,"
                "post_id,period_code,start_min,end_min,planned_minutes,effective_minutes,version,"
                "created_clock_min,updated_clock_min) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,1,?,?)",
                (new_id("ls-"), leave_id, i, f"{lv['code']}#S{i}", s["shift_id"], lv["employee_id"],
                 s["post_id"], period_code, s["start_min"], s["end_min"],
                 s["planned_minutes"], s["planned_minutes"], now, now))
        money = leave_deduct_fen(planned_total) if ltype == "personal" else 0
        conn.execute(
            "UPDATE leave_requests SET leave_type=?, reason=COALESCE(NULLIF(?, ''), reason), "
            "period_code=?, planned_minutes=?, actual_minutes=?, provisional_deduct_fen=?, "
            "actual_deduct_fen=? WHERE id=?",
            (ltype, body.get("reason", ""), period_code, planned_total, planned_total, money, money, leave_id))
        services.add_event(conn, type_="leave.reselected", request_id=leave_id, actor=actor, clock_min=now,
                           message=f"{actor['name']} 对 {lv['code']} 重新选择为"
                                   f"{'事假' if ltype=='personal' else '有薪假'}（{_dur(planned_total)}）并再次确认提交",
                           payload={"leave_type": ltype, "planned_minutes": planned_total,
                                    "reason": "额度不足时不得自动改事假，由本人重新选择"})
        conn.commit()
        return leave_detail(conn, _get_leave(conn, leave_id))
    except Exception:
        conn.rollback()
        raise


# ---------------------------------------------------------------- 批准 / 拒绝 / 撤回

def _check_substitute(conn, seg: dict[str, Any], sub_id: str) -> dict[str, Any]:
    sub = conn.execute("SELECT * FROM employees WHERE id=?", (sub_id,)).fetchone()
    if not sub or not sub["active"]:
        raise error(404, "SUBSTITUTE_NOT_FOUND", "替班员工不存在或已停用")
    if sub["role"] != "employee":
        raise error(422, "SUBSTITUTE_NOT_EMPLOYEE", f"{sub['name']} 不是可排班的员工账号")
    if sub_id == seg["employee_id"]:
        raise error(422, "SAME_PERSON", "替班人不能是请假员工本人")
    skill = conn.execute(
        "SELECT * FROM skills WHERE employee_id=? AND post_id=? "
        "AND valid_from_min <= ? AND (valid_to_min IS NULL OR valid_to_min >= ?) LIMIT 1",
        (sub_id, seg["post_id"], seg["start_min"], seg["end_min"])).fetchone()
    if not skill:
        raise error(409, "COVERAGE_SKILL_MISSING",
                    f"替班人 {sub['name']} 对该段岗位在 {fmt_full(seg['start_min'])}–"
                    f"{fmt_full(seg['end_min'])} 没有有效技能覆盖（同岗替班核查未过）",
                    substitute_id=sub_id, post_id=seg["post_id"])
    clash = conn.execute(
        "SELECT s.code FROM responsibilities r JOIN shifts s ON s.id=r.shift_id "
        "WHERE r.assignee_id=? AND r.start_min < ? AND r.end_min > ? LIMIT 1",
        (sub_id, seg["end_min"], seg["start_min"])).fetchone()
    if clash:
        raise error(409, "COVERAGE_SHIFT_OVERLAP",
                    f"替班人 {sub['name']} 在该时段已有发布班次 {clash['code']}，时间冲突",
                    existing_code=clash["code"])
    return dict(sub)


def _enqueue_event(conn, *, employee_id: str, period_code: str, leave_id: str, source_key: str,
                   kind: str, version: int, minutes: int, leave_type: str, provisional: bool,
                   event_extra: dict[str, Any] | None = None, now: int | None = None) -> str:
    now = now if now is not None else services.get_now(conn)
    seq = conn.execute(
        "SELECT COALESCE(MAX(seq),0)+1 AS s FROM leave_sync_outbox "
        "WHERE employee_id=? AND period_code=?", (employee_id, period_code)).fetchone()["s"]
    leave = conn.execute("SELECT code FROM leave_requests WHERE id=?", (leave_id,)).fetchone()
    seg_no = int(source_key.split("#S")[-1]) if "#S" in source_key else 1
    euid = f"EV-{leave['code']}-S{seg_no}-{kind}-v{version}-{new_id('x')[ -6:]}"
    tx = f"TX-{new_id('tx-')}"
    ev = {
        "event_uid": euid, "seq": seq, "kind": kind, "source_key": source_key,
        "leave_code": leave["code"], "segment_no": seg_no, "version": version,
        "minutes": minutes,
        "signed_minutes": minutes if kind == "add" else -minutes,
        "leave_type": leave_type, "provisional": 1 if provisional else 0,
    }
    if event_extra:
        ev.update(event_extra)
    envelope = {"transport_no": tx, "mode": "events", "employee_id": employee_id,
                "period_code": period_code, "event": ev}
    body = json_dumps(envelope)
    conn.execute(
        "INSERT INTO leave_sync_outbox(id,event_uid,transport_no,seq,employee_id,period_code,"
        "leave_id,source_key,event_kind,version,minutes,signed_minutes,leave_type,provisional,"
        "envelope_json,payload_bytes,status,created_clock_min) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,'pending',?)",
        (new_id("ob-"), euid, tx, seq, employee_id, period_code, leave_id, source_key,
         kind, version, minutes, ev["signed_minutes"], leave_type, 1 if provisional else 0,
         body, len(body.encode("utf-8")), now))
    return tx


def approve_leave(conn, actor: dict[str, Any], leave_id: str, body: dict[str, Any]) -> dict[str, Any]:
    begin_immediate(conn)
    try:
        now = services.get_now(conn)
        lv = _get_leave(conn, leave_id)
        if lv["status"] != "submitted":
            raise error(409, "LEAVE_NOT_SUBMITTED",
                        f"请假单 {lv['code']} 当前为 {lv['status']}，旧页面的批准不能生效，请刷新当前状态",
                        current=leave_detail(conn, lv))
        segs = [dict(r) for r in conn.execute(
            "SELECT * FROM leave_segments WHERE leave_id=? ORDER BY segment_no", (leave_id,))]
        cov_inputs = {c["segment_id"]: c for c in (body.get("coverages") or [])}
        missing = [s["id"] for s in segs if s["id"] not in cov_inputs]
        if missing:
            raise error(422, "COVERAGE_REQUIRED",
                        "批准前必须逐段完成同岗替班核查：为每段指定同岗替班人，或明确标记“无替班”",
                        segment_ids=missing)

        # 有薪额度争用门禁（BEGIN IMMEDIATE 已持写锁，并发批准在此串行；先于任何写入）
        quota_gate = None
        if lv["leave_type"] == "paid":
            q = conn.execute("SELECT * FROM leave_paid_quota WHERE employee_id=? AND period_code=?",
                             (lv["employee_id"], lv["period_code"])).fetchone()
            if not q:
                raise error(409, "PAID_QUOTA_NOT_CONFIGURED",
                            f"员工 {lv['employee_id']} 在 {lv['period_code']} 没有有薪假分钟额度，"
                            "请排班/主管先登记额度；额度不足不能自动改事假，须员工重新选择",
                            current=leave_detail(conn, lv))
            need = int(lv["planned_minutes"])
            available = int(q["granted_minutes"]) - int(q["consumed_minutes"])
            if available < need:
                raise error(409, "PAID_QUOTA_EXCEEDED",
                            f"有薪额度不足：本单需 {need} 分钟，当前可用 {available} 分钟"
                            f"（额度 {q['granted_minutes']}、已用 {q['consumed_minutes']}）；"
                            "系统不会自动转为事假，请员工本人重新选择假别/范围并确认",
                            quota={"granted_minutes": q["granted_minutes"],
                                   "consumed_minutes": q["consumed_minutes"],
                                   "available_minutes": available, "required_minutes": need},
                            current=leave_detail(conn, lv))
            quota_gate = (q["id"], need)

        coverage_rows = []
        for s in segs:
            cin = cov_inputs[s["id"]]
            sub_id = cin.get("substitute_employee_id") or None
            if sub_id:
                sub = _check_substitute(conn, s, sub_id)
                cid = new_id("lc-")
                conn.execute(
                    "INSERT INTO leave_coverages(id,leave_id,segment_id,shift_id,post_id,"
                    "substitute_employee_id,planned_minutes,status,note,decided_by,decided_clock_min,"
                    "created_clock_min) VALUES(?,?,?,?,?,?,?, 'planned',?,?,?,?)",
                    (cid, leave_id, s["id"], s["shift_id"], s["post_id"], sub_id,
                     s["planned_minutes"], cin.get("note", ""), actor["id"], now, now))
                coverage_rows.append({"segment_id": s["id"], "coverage_id": cid,
                                      "substitute": sub["name"], "minutes": s["planned_minutes"]})
            else:
                cid = new_id("lc-")
                conn.execute(
                    "INSERT INTO leave_coverages(id,leave_id,segment_id,shift_id,post_id,"
                    "substitute_employee_id,planned_minutes,status,note,decided_by,decided_clock_min,"
                    "created_clock_min) VALUES(?,?,?,?,?,NULL,?, 'none',?,?,?,?)",
                    (cid, leave_id, s["id"], s["shift_id"], s["post_id"],
                     s["planned_minutes"], cin.get("note", "主管核查后明确本段不安排同岗替班"),
                     actor["id"], now, now))
                coverage_rows.append({"segment_id": s["id"], "coverage_id": cid,
                                      "substitute": None, "minutes": s["planned_minutes"]})

        if quota_gate is not None:
            qid, need = quota_gate
            conn.execute("UPDATE leave_paid_quota SET consumed_minutes=consumed_minutes+?, "
                         "updated_clock_min=? WHERE id=?", (need, now, qid))

        op = new_id("op-")
        conn.execute(
            "UPDATE leave_requests SET status='approved', decided_clock_min=?, approver_id=?, "
            "operation_id=? WHERE id=?", (now, actor["id"], op, leave_id))
        # 段 v1 版本留痕 + 批准事件（暂定按批准时长）
        for s in segs:
            conn.execute(
                "INSERT INTO leave_segment_versions(id,segment_id,version,minutes,reason,clock_min,operation_id) "
                "VALUES(?,?,1,?, '批准时冻结的申请范围',?,?)",
                (new_id("lvv-"), s["id"], s["planned_minutes"], now, op))
            _enqueue_event(conn, employee_id=lv["employee_id"], period_code=lv["period_code"],
                           leave_id=leave_id, source_key=s["source_key"], kind="add", version=1,
                           minutes=s["planned_minutes"], leave_type=lv["leave_type"], provisional=True,
                           now=now)
        # 批准后把原班相应范围标记为该员工不可工作的请假块（由可用性查询从段派生）
        services.add_event(conn, type_="leave.approved", operation_id=op, request_id=leave_id,
                           actor=actor, clock_min=now,
                           message=f"{actor['name']} 批准 {lv['code']}（{lv['leave_type']}）："
                                   f"逐段完成同岗替班核查 {len(coverage_rows)} 段；批准范围已锁定为"
                                   "该员工不可工作的请假时间，工资端收到批准事件（候选按批准时长暂定）",
                           payload={"note": body.get("note", ""), "coverages": coverage_rows,
                                    "planned_minutes": lv["planned_minutes"],
                                    "deduct_fen": lv["provisional_deduct_fen"]})
        conn.commit()
        detail = leave_detail(conn, _get_leave(conn, leave_id))
        detail["sync"] = flush_outbox(conn)
        return detail
    except Exception:
        conn.rollback()
        raise


def reject_leave(conn, actor: dict[str, Any], leave_id: str, reason: str = "") -> dict[str, Any]:
    begin_immediate(conn)
    try:
        now = services.get_now(conn)
        lv = _get_leave(conn, leave_id)
        if lv["status"] != "submitted":
            raise error(409, "LEAVE_NOT_SUBMITTED", f"请假单 {lv['code']} 已 {lv['status']}",
                        current=leave_detail(conn, lv))
        conn.execute("UPDATE leave_requests SET status='rejected', decided_clock_min=?, "
                     "approver_id=?, reject_reason=? WHERE id=?",
                     (now, actor["id"], reason, leave_id))
        services.add_event(conn, type_="leave.rejected", request_id=leave_id, actor=actor, clock_min=now,
                           message=f"{actor['name']} 拒绝 {lv['code']}：{reason or '未填写原因'}",
                           payload={"reason": reason})
        conn.commit()
        return leave_detail(conn, _get_leave(conn, leave_id))
    except Exception:
        conn.rollback()
        raise


def cancel_leave(conn, actor: dict[str, Any], leave_id: str, reason: str = "") -> dict[str, Any]:
    begin_immediate(conn)
    try:
        now = services.get_now(conn)
        lv = _get_leave(conn, leave_id)
        is_owner = lv["employee_id"] == actor["id"]
        if not is_owner and actor["role"] not in ("scheduler", "supervisor"):
            raise error(403, "FORBIDDEN", "只有请假本人或排班/主管可以撤回")
        if lv["status"] != "submitted":
            raise error(409, "LEAVE_NOT_CANCELLABLE",
                        f"请假单 {lv['code']} 已{lv['status']}；批准后的请假事实不能删除或撤回，"
                        "提前回岗请走“销假/实际回岗确认”，已休分钟与工资记录必须保留",
                        current=leave_detail(conn, lv))
        conn.execute("UPDATE leave_requests SET status='cancelled', decided_clock_min=?, "
                     "approver_id=? WHERE id=?", (now, actor["id"], leave_id))
        services.add_event(conn, type_="leave.cancelled", request_id=leave_id, actor=actor, clock_min=now,
                           message=f"{actor['name']} 撤回尚未批准的 {lv['code']}：{reason or '员工撤回申请'}；"
                                   "申请记录保留，不产生任何工资事件",
                           payload={"reason": reason})
        conn.commit()
        return leave_detail(conn, _get_leave(conn, leave_id))
    except Exception:
        conn.rollback()
        raise


# ---------------------------------------------------------------- 销假 / 实际回岗

def create_return_claim(conn, actor: dict[str, Any], leave_id: str, body: dict[str, Any]) -> dict[str, Any]:
    begin_immediate(conn)
    try:
        now = services.get_now(conn)
        lv = _get_leave(conn, leave_id)
        if lv["employee_id"] != actor["id"] and actor["role"] == "employee":
            raise error(403, "FORBIDDEN", "只能对本人请假单申报回岗")
        if lv["status"] != "approved":
            raise error(409, "LEAVE_NOT_APPROVED",
                        f"请假单 {lv['code']} 状态为 {lv['status']}，只有已批准请假可登记销假/回岗")
        segs = conn.execute("SELECT * FROM leave_segments WHERE leave_id=? ORDER BY segment_no",
                            (leave_id,)).fetchall()
        seg = None
        if body.get("segment_id"):
            seg = next((s for s in segs if s["id"] == body["segment_id"]), None)
            if seg is None:
                raise error(404, "SEGMENT_NOT_FOUND", "请假段不属于该请假单")
        elif len(segs) == 1:
            seg = segs[0]
        else:
            raise error(422, "SEGMENT_REQUIRED", "该请假单含多个跨班段，请指定要销假的段")
        rs, re_ = int(body["start_min"]), int(body["end_min"])
        if re_ <= rs:
            raise error(422, "BAD_RETURN_INTERVAL", "返回区间结束必须晚于开始")
        if rs < seg["start_min"] or re_ > seg["end_min"]:
            raise error(422, "RETURN_OUTSIDE_SEGMENT",
                        "实际返回区间必须落在该请假段范围内（只能恢复没休的分钟）",
                        segment_range=[seg["start_min"], seg["end_min"]])
        overlap = conn.execute(
            "SELECT code FROM leave_returns WHERE segment_id=? AND status IN ('claimed','site_recorded','confirmed') "
            "AND ret_start_min < ? AND ret_end_min > ? LIMIT 1",
            (seg["id"], re_, rs)).fetchone()
        if overlap:
            raise error(409, "RETURN_OVERLAP", f"返回区间与销假记录 {overlap['code']} 重叠")
        code = return_code(conn)
        rid = new_id("lr-")
        conn.execute(
            "INSERT INTO leave_returns(id,code,leave_id,segment_id,employee_id,ret_start_min,ret_end_min,"
            "minutes,claim_note,status,claimed_clock_min) VALUES(?,?,?,?,?,?,?,?,?, 'claimed',?)",
            (rid, code, leave_id, seg["id"], lv["employee_id"], rs, re_, re_ - rs,
             body.get("note", ""), now))
        services.add_event(conn, type_="leave.return_claimed", request_id=leave_id, actor=actor,
                           shift_id=seg["shift_id"], clock_min=now,
                           message=f"{actor['name']} 申报 {lv['code']} / {code} 提前回岗："
                                   f"{range_text(rs, re_)}（{_dur(re_ - rs)}）；"
                                   "申报仅为意向，需现场记录 + 经理确认才生效",
                           payload={"return_code": code, "segment_source_key": seg["source_key"],
                                    "start_min": rs, "end_min": re_, "minutes": re_ - rs})
        conn.commit()
        return leave_detail(conn, _get_leave(conn, leave_id))
    except Exception:
        conn.rollback()
        raise


def site_record_return(conn, actor: dict[str, Any], return_id: str, body: dict[str, Any]) -> dict[str, Any]:
    begin_immediate(conn)
    try:
        now = services.get_now(conn)
        r = conn.execute("SELECT * FROM leave_returns WHERE id=?", (return_id,)).fetchone()
        if not r:
            raise error(404, "RETURN_NOT_FOUND", "销假记录不存在")
        if r["status"] == "confirmed":
            conn.commit()
            return leave_detail(conn, _get_leave(conn, r["leave_id"]))  # 幂等
        if r["status"] not in ("claimed", "site_recorded"):
            raise error(409, "RETURN_BAD_STATE", f"销假记录状态 {r['status']}，不能再做现场记录")
        rs, re_ = r["ret_start_min"], r["ret_end_min"]
        if body.get("start_min") is not None and body.get("end_min") is not None:
            seg = conn.execute("SELECT * FROM leave_segments WHERE id=?", (r["segment_id"],)).fetchone()
            rs, re_ = int(body["start_min"]), int(body["end_min"])
            if re_ <= rs or rs < seg["start_min"] or re_ > seg["end_min"]:
                raise error(422, "BAD_SITE_INTERVAL", "现场实测区间非法或超出请假段")
        conn.execute(
            "UPDATE leave_returns SET status='site_recorded', ret_start_min=?, ret_end_min=?, "
            "minutes=?, site_record_clock_min=?, site_record_by=?, site_note=? WHERE id=?",
            (rs, re_, re_ - rs, now, actor["id"], body.get("note", ""), return_id))
        services.add_event(conn, type_="leave.return_site_recorded", request_id=r["leave_id"],
                           actor=actor, shift_id=conn.execute(
                               "SELECT shift_id FROM leave_segments WHERE id=?", (r["segment_id"],)
                           ).fetchone()["shift_id"], clock_min=now,
                           message=f"现场负责人 {actor['name']} 记录 {r['code']} 实际回岗证据："
                                   f"{range_text(rs, re_)}（{_dur(re_ - rs)}），待经理确认销假",
                           payload={"return_code": r["code"], "start_min": rs, "end_min": re_,
                                    "minutes": re_ - rs, "recorder": actor["id"]})
        conn.commit()
        return leave_detail(conn, _get_leave(conn, r["leave_id"]))
    except Exception:
        conn.rollback()
        raise


def confirm_return(conn, actor: dict[str, Any], return_id: str) -> dict[str, Any]:
    """经理确认实际回岗 -> 销假生效：缩减段有效分钟、回补有薪额度、发撤旧加新事件。"""
    begin_immediate(conn)
    try:
        now = services.get_now(conn)
        r = conn.execute("SELECT * FROM leave_returns WHERE id=?", (return_id,)).fetchone()
        if not r:
            raise error(404, "RETURN_NOT_FOUND", "销假记录不存在")
        lv = _get_leave(conn, r["leave_id"])
        if r["status"] == "confirmed":
            # 幂等：重复确认/重试不得二次恢复额度或分钟
            conn.commit()
            detail = leave_detail(conn, lv)
            detail["idempotent"] = True
            detail["sync"] = flush_outbox(conn)
            return detail
        if r["status"] != "site_recorded":
            raise error(409, "RETURN_NEEDS_SITE_RECORD",
                        f"销假记录当前为 {r['status']}：员工申报/撤回不等于实际工作，"
                        "必须先由现场负责人记录实际回岗，经理才能确认",
                        current=leave_detail(conn, lv))
        seg = conn.execute("SELECT * FROM leave_segments WHERE id=?", (r["segment_id"],)).fetchone()
        old_version = int(seg["version"])
        old_effective = int(seg["effective_minutes"])
        ret_minutes = int(r["minutes"])
        new_effective = old_effective - ret_minutes
        if new_effective < 0:
            raise error(409, "RETURN_EXCEEDS_SEGMENT", "返回分钟超过段内尚未恢复的请假分钟")
        new_version = old_version + 1
        op = new_id("op-")

        conn.execute(
            "UPDATE leave_returns SET status='confirmed', confirmed_clock_min=?, confirmed_by=?, "
            "operation_id=? WHERE id=?", (now, actor["id"], op, return_id))
        conn.execute(
            "UPDATE leave_segments SET effective_minutes=?, version=?, updated_clock_min=? WHERE id=?",
            (new_effective, new_version, now, seg["id"]))
        conn.execute(
            "INSERT INTO leave_segment_versions(id,segment_id,version,minutes,reason,clock_min,operation_id) "
            "VALUES(?,?,?,?,?,?,?)",
            (new_id("lvv-"), seg["id"], new_version, new_effective,
             f"销假 {r['code']} 经理确认：恢复已核实返回 {ret_minutes} 分钟", now, op))
        new_returned = int(lv["returned_minutes"]) + ret_minutes
        new_actual = int(lv["planned_minutes"]) - new_returned
        new_deduct = _money_for_segments(conn, lv["id"], lv["leave_type"])
        conn.execute(
            "UPDATE leave_requests SET returned_minutes=?, actual_minutes=?, actual_deduct_fen=? WHERE id=?",
            (new_returned, new_actual, new_deduct, lv["id"]))
        # 有薪额度同步回补（只此一处，且状态条件保证一次）
        if lv["leave_type"] == "paid":
            q = conn.execute("SELECT * FROM leave_paid_quota WHERE employee_id=? AND period_code=?",
                             (lv["employee_id"], lv["period_code"])).fetchone()
            if q:
                conn.execute("UPDATE leave_paid_quota SET consumed_minutes=MAX(0, consumed_minutes-?), "
                             "updated_clock_min=? WHERE id=?", (ret_minutes, now, q["id"]))
        evidence = {"return_code": r["code"], "return_id": r["id"],
                    "claimed_clock_min": r["claimed_clock_min"],
                    "site_record_clock_min": r["site_record_clock_min"],
                    "confirmed_clock_min": now, "confirmed_by": actor["id"],
                    "interval": [r["ret_start_min"], r["ret_end_min"]], "minutes": ret_minutes}
        # 撤旧（旧版本全量）+ 加新（新版本全量），带来源原假单
        _enqueue_event(conn, employee_id=lv["employee_id"], period_code=lv["period_code"],
                       leave_id=lv["id"], source_key=seg["source_key"], kind="revoke",
                       version=old_version, minutes=old_effective, leave_type=lv["leave_type"],
                       provisional=False, event_extra={"evidence": evidence}, now=now)
        _enqueue_event(conn, employee_id=lv["employee_id"], period_code=lv["period_code"],
                       leave_id=lv["id"], source_key=seg["source_key"], kind="add",
                       version=new_version, minutes=new_effective, leave_type=lv["leave_type"],
                       provisional=False, event_extra={"evidence": evidence}, now=now)
        services.add_event(conn, type_="leave.return_confirmed", operation_id=op, request_id=lv["id"],
                           shift_id=seg["shift_id"], actor=actor, clock_min=now,
                           message=f"{actor['name']} 确认 {lv['code']} 销假 {r['code']} 生效："
                                   f"恢复没休且已核实返回 {_dur(ret_minutes)}；该段实际请假 "
                                   f"{_dur(new_effective)}，事假扣薪更新为 {fen_to_yuan(new_deduct)} 元；"
                                   + ("有薪额度已同步回补；" if lv["leave_type"] == "paid" else "")
                                   + "工资端撤旧加新事件已入发件箱",
                           payload={"return_code": r["code"], "ret_minutes": ret_minutes,
                                    "segment_source_key": seg["source_key"],
                                    "old_version": old_version, "new_version": new_version,
                                    "old_effective": old_effective, "new_effective": new_effective,
                                    "actual_deduct_fen": new_deduct, "evidence": evidence})
        conn.commit()
        detail = leave_detail(conn, _get_leave(conn, lv["id"]))
        detail["sync"] = flush_outbox(conn)
        return detail
    except Exception:
        conn.rollback()
        raise


# ---------------------------------------------------------------- 替班实际接岗 / 责任决定

def record_coverage_actual(conn, actor: dict[str, Any], coverage_id: str, body: dict[str, Any]) -> dict[str, Any]:
    begin_immediate(conn)
    try:
        now = services.get_now(conn)
        c = conn.execute("SELECT * FROM leave_coverages WHERE id=?", (coverage_id,)).fetchone()
        if not c:
            raise error(404, "COVERAGE_NOT_FOUND", "替班安排不存在")
        if not c["substitute_employee_id"]:
            raise error(409, "NO_SUBSTITUTE", "本段主管明确不安排替班，无替班接岗记录")
        seg = conn.execute("SELECT * FROM leave_segments WHERE id=?", (c["segment_id"],)).fetchone()
        rs, re_ = int(body["start_min"]), int(body["end_min"])
        if re_ <= rs or rs < seg["start_min"] or re_ > seg["end_min"]:
            raise error(422, "BAD_COVERAGE_INTERVAL", "替班实际接岗区间必须落在请假段内")
        conn.execute(
            "INSERT INTO leave_coverage_actuals(id,coverage_id,start_min,end_min,minutes,recorded_by,"
            "status,clock_min,note) VALUES(?,?,?,?,?,?,'recorded',?,?)",
            (new_id("lca-"), coverage_id, rs, re_, re_ - rs, actor["id"], now, body.get("note", "")))
        total = conn.execute("SELECT COALESCE(SUM(minutes),0) m FROM leave_coverage_actuals WHERE coverage_id=?",
                             (coverage_id,)).fetchone()["m"]
        status = "full_actual" if int(total) >= int(c["planned_minutes"]) else "partial_actual"
        if c["status"] != "resolved":
            conn.execute("UPDATE leave_coverages SET status=? WHERE id=?", (status, coverage_id))
        services.add_event(conn, type_="leave.coverage_actual", request_id=c["leave_id"],
                           shift_id=c["shift_id"], actor=actor, clock_min=now,
                           message=f"现场记录替班 {c['substitute_employee_id']} 实际接岗 "
                                   f"{range_text(rs, re_)}（{_dur(re_ - rs)}）；原人提前回岗不会自动"
                                   "踢掉替班责任，剩余责任待现场主管明确",
                           payload={"coverage_id": coverage_id, "minutes": re_ - rs,
                                    "total_actual_minutes": int(total)})
        conn.commit()
        return leave_detail(conn, _get_leave(conn, c["leave_id"]))
    except Exception:
        conn.rollback()
        raise


def resolve_coverage_responsibility(conn, actor: dict[str, Any], coverage_id: str,
                                    body: dict[str, Any]) -> dict[str, Any]:
    begin_immediate(conn)
    try:
        now = services.get_now(conn)
        c = conn.execute("SELECT * FROM leave_coverages WHERE id=?", (coverage_id,)).fetchone()
        if not c:
            raise error(404, "COVERAGE_NOT_FOUND", "替班安排不存在")
        seg = conn.execute("SELECT * FROM leave_segments WHERE id=?", (c["segment_id"],)).fetchone()
        rs, re_ = int(body["range_start_min"]), int(body["range_end_min"])
        if re_ <= rs or rs < seg["start_min"] or re_ > seg["end_min"]:
            raise error(422, "BAD_RESPONSIBILITY_RANGE", "责任归属范围必须落在请假段内")
        owner_id = body["owner_employee_id"]
        allowed = {seg["employee_id"]}
        if c["substitute_employee_id"]:
            allowed.add(c["substitute_employee_id"])
        if owner_id not in allowed:
            raise error(422, "OWNER_NOT_ALLOWED",
                        "后续责任人只能是原请假员工或本案已核岗的替班人；如需换人请另办替班核查")
        owner = conn.execute("SELECT name FROM employees WHERE id=?", (owner_id,)).fetchone()
        conn.execute(
            "INSERT INTO leave_responsibility_decisions(id,coverage_id,leave_id,segment_id,"
            "range_start_min,range_end_min,owner_employee_id,decision_by,clock_min,note) "
            "VALUES(?,?,?,?,?,?,?,?,?,?)",
            (new_id("lrd-"), coverage_id, c["leave_id"], c["segment_id"], rs, re_, owner_id,
             actor["id"], now, body.get("note", "")))
        conn.execute("UPDATE leave_coverages SET status='resolved' WHERE id=?", (coverage_id,))
        services.add_event(conn, type_="leave.responsibility_resolved", request_id=c["leave_id"],
                           shift_id=c["shift_id"], actor=actor, clock_min=now,
                           message=f"现场主管 {actor['name']} 明确 {range_text(rs, re_)} 的后续责任由 "
                                   f"{owner['name']} 承担（原人提前回岗不自动移除替班责任）",
                           payload={"coverage_id": coverage_id, "range": [rs, re_],
                                    "owner_employee_id": owner_id, "decision_by": actor["id"],
                                    "note": body.get("note", "")})
        conn.commit()
        return leave_detail(conn, _get_leave(conn, c["leave_id"]))
    except Exception:
        conn.rollback()
        raise


# ---------------------------------------------------------------- 假额 / 可用性

def set_quota(conn, actor: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    now = services.get_now(conn)
    emp_id, period = body["employee_id"], body["period_code"]
    granted = int(body["granted_minutes"])
    if granted < 0:
        raise error(422, "BAD_QUOTA", "额度分钟不能为负")
    if not conn.execute("SELECT 1 FROM employees WHERE id=?", (emp_id,)).fetchone():
        raise error(404, "EMPLOYEE_NOT_FOUND", "员工不存在")
    row = conn.execute("SELECT id FROM leave_paid_quota WHERE employee_id=? AND period_code=?",
                       (emp_id, period)).fetchone()
    if row:
        conn.execute("UPDATE leave_paid_quota SET granted_minutes=?, updated_clock_min=? WHERE id=?",
                     (granted, now, row["id"]))
    else:
        conn.execute(
            "INSERT INTO leave_paid_quota(id,employee_id,period_code,granted_minutes,consumed_minutes,updated_clock_min) "
            "VALUES(?,?,?,?,0,?)", (new_id("lq-"), emp_id, period, granted, now))
    services.add_event(conn, type_="leave.quota_set", actor=actor,
                       message=f"{actor['name']} 登记有薪假额度：{emp_id} / {period} = {_dur(granted)}",
                       payload={"employee_id": emp_id, "period_code": period, "granted_minutes": granted})
    return quota_overview(conn, actor)


def quota_overview(conn, actor: dict[str, Any]) -> dict[str, Any]:
    maps = load_maps(conn)
    if actor["role"] == "employee":
        rows = conn.execute("SELECT * FROM leave_paid_quota WHERE employee_id=? ORDER BY period_code",
                            (actor["id"],)).fetchall()
    else:
        rows = conn.execute(
            "SELECT q.*, e.name AS emp_name, e.employee_no AS emp_no FROM leave_paid_quota q "
            "JOIN employees e ON e.id=q.employee_id ORDER BY q.period_code,q.employee_id").fetchall()
    quotas = []
    for r in rows:
        d = dict(r)
        d["available_minutes"] = int(d["granted_minutes"]) - int(d["consumed_minutes"])
        emp = maps["employees"].get(d["employee_id"])
        d["employee_name"] = emp["name"] if emp else d.get("emp_name")
        d["employee_no"] = emp["employee_no"] if emp else d.get("emp_no")
        quotas.append(d)
    my_leave = conn.execute(
        "SELECT leave_type, COALESCE(SUM(actual_minutes),0) m FROM leave_requests "
        "WHERE employee_id=? AND status='approved' GROUP BY leave_type", (actor["id"],)).fetchall()
    return {"quotas": quotas,
            "my_approved_minutes": {r["leave_type"]: int(r["m"]) for r in my_leave}}


def my_shift_options(conn, actor: dict[str, Any]) -> dict[str, Any]:
    """请假向导：本人已发布班次 + 已有在途/批准段（前端据此限制范围与提示冲突）。"""
    maps = load_maps(conn)
    resp_rows = conn.execute(
        "SELECT r.shift_id AS sid FROM responsibilities r WHERE r.assignee_id=? "
        "ORDER BY r.start_min", (actor["id"],)).fetchall()
    shifts = []
    for rr in resp_rows:
        sh = conn.execute("SELECT * FROM shifts WHERE id=?", (rr["sid"],)).fetchone()
        if not sh:
            continue
        segs = conn.execute(
            "SELECT ls.id,ls.source_key,ls.start_min,ls.end_min,ls.effective_minutes,ls.version,"
            "l.code AS leave_code,l.status AS leave_status,l.leave_type "
            "FROM leave_segments ls JOIN leave_requests l ON l.id=ls.leave_id "
            "WHERE ls.shift_id=? AND l.status IN ('submitted','approved') ORDER BY ls.start_min",
            (sh["id"],)).fetchall()
        shifts.append({**shift_dict(sh, maps),
                       "leave_segments": [dict(s) for s in segs]})
    return {"employee": employee_brief(actor), "shifts": shifts,
            "quota": quota_overview(conn, actor)}


def availability(conn, employee_id: str, day_index: int | None = None) -> dict[str, Any]:
    """某员工某天的班次时间轴：批准请假块（段减去已确认返回区间）与剩余可工作区间。"""
    now = services.get_now(conn)
    if day_index is None:
        day_index = now // 1440
    day_start, day_end = day_index * 1440, (day_index + 1) * 1440
    maps = load_maps(conn)
    entries = []
    for r in conn.execute(
            "SELECT * FROM responsibilities WHERE assignee_id=? AND start_min < ? AND end_min > ? "
            "ORDER BY start_min", (employee_id, day_end, day_start)).fetchall():
        sh = conn.execute("SELECT * FROM shifts WHERE id=?", (r["shift_id"],)).fetchone()
        blocks = []
        for s in conn.execute(
                "SELECT ls.*, l.code AS leave_code FROM leave_segments ls JOIN leave_requests l ON l.id=ls.leave_id "
                "WHERE ls.shift_id=? AND l.status='approved' ORDER BY ls.start_min", (r["shift_id"],)):
            # 块 = 段区间减去已确认返回区间（未休且已确认返回的分钟被释放）
            cuts = [(int(x["ret_start_min"]), int(x["ret_end_min"])) for x in conn.execute(
                "SELECT ret_start_min,ret_end_min FROM leave_returns WHERE segment_id=? AND status='confirmed'",
                (s["id"],))]
            intervals = [(int(s["start_min"]), int(s["end_min"]))]
            for cs, ce in cuts:
                nxt = []
                for a, b in intervals:
                    if ce <= a or cs >= b:
                        nxt.append((a, b))
                    else:
                        if cs > a:
                            nxt.append((a, min(cs, b)))
                        if ce < b:
                            nxt.append((max(ce, a), b))
                intervals = [(a, b) for a, b in nxt if b - a > 0]
            for a, b in intervals:
                blocks.append({"start_min": a, "end_min": b, "minutes": b - a,
                               "source_key": s["source_key"], "leave_code": s["leave_code"]})
        free = []
        cursor = int(r["start_min"])
        for b in sorted(blocks, key=lambda x: x["start_min"]):
            if b["start_min"] > cursor:
                free.append({"start_min": cursor, "end_min": b["start_min"],
                             "minutes": b["start_min"] - cursor})
            cursor = max(cursor, b["end_min"])
        if cursor < int(r["end_min"]):
            free.append({"start_min": cursor, "end_min": int(r["end_min"]),
                         "minutes": int(r["end_min"]) - cursor})
        entries.append({**responsibility_brief(r, maps), "shift_code": sh["code"] if sh else None,
                        "leave_blocks": blocks, "free_ranges": free})
    return {"employee_id": employee_id, "day_index": day_index,
            "day_text": f"{fmt_full(day_start)} 的一天", "entries": entries}


def responsibility_brief(row, maps) -> dict[str, Any]:
    return {"shift_id": row["shift_id"], "post_id": row["post_id"],
            "post_name": maps["posts"].get(row["post_id"], {}).get("name", row["post_id"]),
            "start_min": row["start_min"], "end_min": row["end_min"],
            "range_text": range_text(row["start_min"], row["end_min"])}


# ---------------------------------------------------------------- 发件箱投递 / 重启恢复

def flush_outbox(conn) -> dict[str, Any]:
    """投递所有 pending/unknown/failed 事件；同一 transport_no 由工资端幂等去重。

    服务启动时也调用一次 —— 进程重启后持久化的发件箱会自动补投，等价于“重启续传”。
    """
    rows = conn.execute(
        "SELECT * FROM leave_sync_outbox WHERE status IN ('pending','unknown','failed') "
        "ORDER BY created_clock_min,rowid").fetchall()
    summary = {"processed": 0, "acked": 0, "unknown": 0, "failed": 0, "items": []}
    for o in rows:
        env = json.loads(o["envelope_json"])
        try:
            receipt = payroll.ingest_envelope(conn, env)
            conn.execute(
                "UPDATE leave_sync_outbox SET status='acked', attempts=attempts+1, "
                "last_error='', sent_clock_min=? WHERE id=?",
                (services.get_now(conn), o["id"]))
            conn.commit()
            summary["acked"] += 1
            summary["processed"] += 1
            summary["items"].append({"transport_no": o["transport_no"], "seq": o["seq"],
                                     "status": "acked", "receipt_status": receipt.get("status")})
        except payroll.PayrollLoss as e:
            conn.execute(
                "UPDATE leave_sync_outbox SET status='unknown', attempts=attempts+1, last_error=? WHERE id=?",
                (str(e), o["id"]))
            conn.commit()
            summary["unknown"] += 1
            summary["items"].append({"transport_no": o["transport_no"], "seq": o["seq"],
                                     "status": "unknown", "error": str(e)})
        except Exception as e:  # 协议/服务端错误：保留待重试，不丢事件
            conn.execute(
                "UPDATE leave_sync_outbox SET status='failed', attempts=attempts+1, last_error=? WHERE id=?",
                (repr(e)[:500], o["id"]))
            conn.commit()
            summary["failed"] += 1
            summary["items"].append({"transport_no": o["transport_no"], "seq": o["seq"],
                                     "status": "failed", "error": repr(e)[:300]})
    return summary


def outbox_list(conn, leave_id: str | None = None) -> dict[str, Any]:
    sql = ("SELECT o.*, l.code AS leave_code FROM leave_sync_outbox o "
           "JOIN leave_requests l ON l.id=o.leave_id")
    args: list[Any] = []
    if leave_id:
        sql += " WHERE o.leave_id=?"
        args.append(leave_id)
    sql += " ORDER BY o.created_clock_min,o.rowid"
    rows = [dict(r) for r in conn.execute(sql, args).fetchall()]
    for r in rows:
        r["payload"] = json.loads(r.pop("envelope_json"))
    return {"events": rows}


# ---------------------------------------------------------------- 演示剧本

def run_leave_showcase(conn) -> dict[str, Any]:
    """重置后构建可浏览的请假剧本：A 的 8h→实休5h→扣50 完整链 + D 有薪跨午夜段 + C 待批。"""
    services.reseed(conn)
    from .timeutil import at
    a = dict(conn.execute("SELECT * FROM employees WHERE id='emp-a'").fetchone())
    d = dict(conn.execute("SELECT * FROM employees WHERE id='emp-d'").fetchone())
    c = dict(conn.execute("SELECT * FROM employees WHERE id='emp-c'").fetchone())
    g = dict(conn.execute("SELECT * FROM employees WHERE id='emp-g'").fetchone())
    zhou = dict(conn.execute("SELECT * FROM employees WHERE id='emp-zhou'").fetchone())
    chen = dict(conn.execute("SELECT * FROM employees WHERE id='emp-chen'").fetchone())
    lin = dict(conn.execute("SELECT * FROM employees WHERE id='emp-lin'").fetchone())

    services.set_now(conn, at(0, 8, 30))
    lv_a = create_leave(conn, a, {
        "leave_type": "personal", "reason": "家里有事请事假 8 小时（周一收银班全程）",
        "ranges": [{"start_min": at(0, 9), "end_min": at(0, 17)}]})
    appr_a = approve_leave(conn, zhou, lv_a["id"], {"note": "同岗替班 G（全岗位有效）已核查",
        "coverages": [{"segment_id": lv_a["segments"][0]["id"],
                       "substitute_employee_id": "emp-g", "note": "G 接收银岗"}]})
    # 替班 G 实际接了 3 小时（09:00-12:00）
    cov_a = appr_a["coverages"][0]["id"]
    record_coverage_actual(conn, chen, cov_a, {"start_min": at(0, 9), "end_min": at(0, 12),
                                               "note": "G 现场接岗 3 小时"})
    # A 提前 3 小时（14:00）回岗：申报 -> 现场记录 -> 经理确认
    services.set_now(conn, at(0, 14, 5))
    ret = create_return_claim(conn, a, lv_a["id"], {
        "segment_id": lv_a["segments"][0]["id"],
        "start_min": at(0, 14), "end_min": at(0, 17), "note": "事情提前办完，14:00 回店"})
    rid = next(r["id"] for r in ret["returns"] if r["status"] == "claimed")
    site_record_return(conn, chen, rid, {"note": "现场看到 A 14:02 到岗"})
    services.set_now(conn, at(0, 14, 10))
    confirmed = confirm_return(conn, zhou, rid)
    # 现场主管明确 12:00-17:00 剩余责任归属（A 已回岗区间归 A；12-14 过渡由 G 负责的决定留痕）
    resolve_coverage_responsibility(conn, chen, cov_a, {
        "range_start_min": at(0, 12), "range_end_min": at(0, 17),
        "owner_employee_id": "emp-a", "note": "A 14:00 已实际回岗并经确认；12:00-14:00 过渡时段由 G 继续负责（此处按整段明确 A 恢复主责，G 的 3h 实际接岗证据保留）"})

    # D：有薪假跨午夜夜班只休前 4 小时（22:00-02:00），额度扣用 240 分钟
    services.set_now(conn, at(1, 20))
    lv_d = create_leave(conn, d, {
        "leave_type": "paid", "reason": "有薪假：跨午夜夜班前段 4 小时",
        "ranges": [{"start_min": at(1, 22), "end_min": at(2, 2)}]})
    approve_leave(conn, zhou, lv_d["id"], {"note": "G 持后厨技能，同岗替班核查通过",
        "coverages": [{"segment_id": lv_d["segments"][0]["id"],
                       "substitute_employee_id": "emp-g"}]})

    # C：周五班请假待主管核查（演示审批页）
    services.set_now(conn, at(3, 9))
    lv_c = create_leave(conn, c, {
        "leave_type": "personal", "reason": "周五下午事假（待批）",
        "ranges": [{"start_min": at(4, 10), "end_min": at(4, 15)}]})

    conn.commit()
    return {"ok": True,
            "A": {"code": confirmed["code"], "actual_minutes": confirmed["actual_minutes"],
                  "deduct_text": confirmed["actual_deduct_text"], "status": confirmed["status"]},
            "D": {"code": lv_d["code"], "leave_type": "paid", "minutes": lv_d["planned_minutes"]},
            "C_pending": {"code": lv_c["code"], "id": lv_c["id"]},
            "clock": services.clock_state(conn),
            "note": "A 原请8h候选80元；核实实休5h后扣50元；G 实际替班3h且责任决定留痕；D 有薪跨午夜段扣额度不扣薪；C 单待批。"}
