#!/usr/bin/env python3
"""请假 / 销假 / 工资衔接 —— 端到端验证 + 载荷基准（仅 Python 标准库）。

用法：
    python3 scripts/verify_leave_payroll.py                 # 默认 http://127.0.0.1:8000
    BASE=http://127.0.0.1:8000 python3 scripts/verify_leave_payroll.py

覆盖题目全部验收点：
  L1 种子有薪额度；
  L2 小例 8h 事假候选 80 元 → 实休 5h、核实返岗 3h → 50 元；
     注入“撤销事件丢失”→ 传输号未知查询 → 同号重试/重启式补投 → 查缺收敛，
     锁期门禁 EVENT_GAP；重复投递幂等，不双份扣薪、不重复恢复；
  L3 跨午夜只休部分（一段）+ 跨越休息空档（两段、空档 600 分钟不扣）；
  L4 有薪额度两案并发争用（Barrier 同时批准，恰一成一败），不足不自动转事假，
     本人 reselect 改事假后批准；有薪销假回补额度且重复确认不重复回补；
  L5 已撤回申请旧页重放 409、员工越权批准 403、删除接口 405、记录保留、跨人查看 403；
  L6 工资锁期 vs 更正并发 4 轮（锁快照不可变 / 锁后更正进下期差额）；
     PW-00 锁期 → 三分离中的“锁”，断言各员工扣项；
  L7 PW-00 真正发薪（再发 409、员工锁期 403）；
  L8 上期（已发薪）迟到销假：C 8h 锁单 80 元保留，核实 5h 后 -30 元差额进 PW-01，
     锁 PW-01 看到差额；原工资单与原请假事实不回写；
  L9 载荷基准：同员工一期 80 段 × 20 次各改一段；
     整期声明 21 份全稿（编辑流量 20×80=1600 段，含初始 1680）；
     事件 初始 80 add + 20×(revoke+add)=120 条；逐笔真实 HTTP 发送并核对服务端字节数；
  L10 协议规范端点、追溯链、leave-showcase 剧本（A=50 元）。

退出码 0 = 全部断言通过。
"""
from __future__ import annotations

import json
import os
import threading
import urllib.error
import urllib.request
from pathlib import Path

BASE = os.environ.get("BASE", "http://127.0.0.1:8000").rstrip("/")
PASSWORD = "demo1234"
BENCH_RESULT = Path(__file__).resolve().parent / "leave_benchmark_result.json"

PASS = 0
FAIL = 0
FAILURES: list[str] = []


def check(cond: bool, label: str, *details: object) -> None:
    global PASS, FAIL
    detail = " | ".join(str(d) for d in details)
    if cond:
        PASS += 1
        print(f"  ✅ {label}")
    else:
        FAIL += 1
        FAILURES.append(f"{label} :: {detail}")
        print(f"  ❌ {label}  | {detail}")


def TM(day: int, hour: int, minute: int = 0) -> int:
    return day * 1440 + hour * 60 + minute


def _request(method: str, path: str, raw: bytes | None, token: str | None, ctype: str):
    url = BASE + path
    headers = {}
    if raw is not None:
        headers["Content-Type"] = ctype
    if token:
        headers["Authorization"] = "Bearer " + token
    req = urllib.request.Request(url, data=raw, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            text = resp.read().decode("utf-8")
            return resp.status, (json.loads(text) if text else None)
    except urllib.error.HTTPError as e:
        text = e.read().decode("utf-8")
        try:
            return e.code, json.loads(text)
        except json.JSONDecodeError:
            return e.code, text
    except Exception as e:  # 连接级错误
        return 0, {"_transport_error": repr(e)}


def call(method: str, path: str, body: dict | None = None, token: str | None = None):
    raw = json.dumps(body).encode("utf-8") if body is not None else None
    return _request(method, path, raw, token, "application/json")


def call_raw_json(method: str, path: str, env: dict, token: str | None):
    """用紧凑、不转义中文的序列化发送，返回 (status, data, wire_bytes)。"""
    raw = json.dumps(env, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    st, data = _request(method, path, raw, token, "application/json; charset=utf-8")
    return st, data, len(raw)


def detail_of(resp) -> dict:
    data = resp[1]
    if isinstance(data, dict) and isinstance(data.get("detail"), dict):
        return data["detail"]
    if isinstance(data, dict):
        return data
    return {"code": "UNKNOWN", "message": str(data)}


def login(no: str) -> str:
    st, data = call("POST", "/api/auth/login", {"employee_no": no, "password": PASSWORD})
    assert st == 200, f"登录 {no} 失败: {st} {data}"
    return data["token"]


def section(title: str) -> None:
    print("\n" + "=" * 86)
    print(title)
    print("=" * 86)


def get_leave(token: str, lid: str):
    return call("GET", f"/api/leave/{lid}", token=token)


def main() -> int:
    print(f"验证目标：{BASE}")
    st, health = call("GET", "/api/health")
    check(st == 200 and health.get("ok") is True, "健康检查", (st, health))

    lin = login("S001")
    st, data = call("POST", "/api/demo/reset", {}, lin)
    check(st == 200 and data.get("ok") is True, "重置演示数据（含请假/工资新表）", (st, data))
    T = {no: login(no) for no in ("S001", "S002", "S003", "S101", "S102", "S103", "S104", "S105")}
    lin, zhou, chen = T["S001"], T["S002"], T["S003"]
    A, B, C, D, E = T["S101"], T["S102"], T["S103"], T["S104"], T["S105"]

    # ------------------------------------------------------------ L1 额度种子
    section("L1. 种子有薪假额度（每人每期 480 分钟）")
    st, bal = call("GET", "/api/leave/balances", token=A)
    qa = next((q for q in bal["quotas"] if q["period_code"] == "PW-00"), None)
    check(st == 200 and qa and qa["granted_minutes"] == 480 and qa["available_minutes"] == 480,
          "A 的 PW-00 有薪额度 480 分钟、可用 480", qa)

    # ------------------------------------------------------------ L2 小例 + 丢事件恢复
    section("L2. 8h 事假候选 80 元 → 实休 5h 扣 50 元；丢撤销事件→查缺→同号重试收敛")
    call("POST", "/api/clock/set", {"now_min": TM(0, 8, 30)}, lin)
    st, lv = call("POST", "/api/leave", {
        "leave_type": "personal", "reason": "原请八小时事假（周一收银班 09-17）",
        "ranges": [{"start_min": TM(0, 9), "end_min": TM(0, 17)}]}, A)
    check(st == 201, "A 提交 8h 事假单", (st, lv))
    lv_a_id = lv["id"]
    check(lv["code"] == "LV-001" and lv["planned_minutes"] == 480
          and lv["provisional_deduct_text"] == "80.00"
          and len(lv["segments"]) == 1
          and lv["segments"][0]["shift_code"] == "W1-MON-A"
          and lv["segments"][0]["source_key"] == "LV-001#S1",
          "LV-001 单段 480 分钟、候选扣薪 ¥80.00、来源键 LV-001#S1",
          {k: lv.get(k) for k in ("code", "planned_minutes", "provisional_deduct_text")})
    seg_a = lv["segments"][0]["id"]

    st, appr = call("POST", f"/api/leave/{lv_a_id}/approve", {
        "note": "G 持收银全岗技能，同岗替班核查通过",
        "coverages": [{"segment_id": seg_a, "substitute_employee_id": "emp-g", "note": "G 替收银"}]}, zhou)
    check(st == 200 and appr["status"] == "approved"
          and appr["coverages"][0]["substitute"]["id"] == "emp-g"
          and appr["sync"]["acked"] == 1,
          "主管周砚批准并核查同岗替班 G；批准事件已投递工资端", (st, appr.get("status"), appr.get("sync")))
    cov_a = appr["coverages"][0]["id"]

    st, pd0 = call("GET", "/api/payroll/periods/PW-00", token=lin)
    slip_a0 = next((s for s in pd0["slips"] if s["employee_id"] == "emp-a"), None)
    check(st == 200 and slip_a0 and slip_a0["status"] == "candidate"
          and slip_a0["deduct_fen"] == 8000 and slip_a0["line_items"][0]["provisional"] is True,
          "工资端候选单按批准时长列暂定：A 480 分钟 = 80.00 元（provisional）",
          slip_a0 and {k: slip_a0.get(k) for k in ("status", "deduct_fen")})

    st, ca = call("POST", f"/api/leave/coverages/{cov_a}/actual",
                  {"start_min": TM(0, 9), "end_min": TM(0, 12), "note": "G 实际接岗 3 小时"}, chen)
    check(st == 200 and next(c for c in ca["coverages"] if c["id"] == cov_a)["actual_minutes"] == 180,
          "现场记录替班 G 实际接岗 180 分钟（3h）", st)

    call("POST", "/api/clock/set", {"now_min": TM(0, 14, 5)}, lin)
    st, ret = call("POST", f"/api/leave/{lv_a_id}/returns", {
        "segment_id": seg_a, "start_min": TM(0, 14), "end_min": TM(0, 17),
        "note": "提前三小时回来，14:00 到店"}, A)
    check(st == 201, "A 申报 14:00-17:00 返回（仅申报，不证明工作）", (st, ret))
    rid = next(r["id"] for r in ret["returns"] if r["status"] == "claimed")
    check(rid, "销假记录状态 claimed", ret["returns"])

    # 注入一次性丢包：下一条 LV-001 的 revoke 事件在工资端“丢失”（无接收记录）
    st, flt = call("POST", "/api/payroll/test/fault",
                   {"match": {"leave_code": "LV-001", "kind": "revoke"}}, lin)
    check(st == 200, "设置一次性丢包故障（匹配 LV-001 revoke）", (st, flt))

    st, sr = call("POST", f"/api/leave/returns/{rid}/site-record",
                  {"note": "现场负责人陈岸记录 A 14:02 到岗"}, chen)
    check(st == 200 and any(r["id"] == rid and r["status"] == "site_recorded" for r in sr["returns"]),
          "现场记录实际回岗证据 → site_recorded", st)

    st, conf = call("POST", f"/api/leave/returns/{rid}/confirm", {}, zhou)
    check(st == 200 and conf["actual_minutes"] == 300 and conf["returned_minutes"] == 180
          and conf["actual_deduct_text"] == "50.00"
          and conf["salary_candidate"]["provisional"] is False,
          "经理确认销假生效：实际请假 300 分钟（5h）→ 扣 50.00 元（不再暂定）",
          (st, conf.get("actual_minutes"), conf.get("actual_deduct_text"), conf.get("sync")))
    sync = conf.get("sync", {})
    unknown_item = next((i for i in sync.get("items", []) if i["status"] == "unknown"), None)
    check(sync.get("unknown") == 1 and unknown_item is not None,
          "撤旧事件投递被模拟丢失，发件箱标记 unknown（持久化待重试）", sync)
    revoke_tx = unknown_item["transport_no"] if unknown_item else None

    st, outbox = call("GET", f"/api/leave/sync/outbox?leave_id={lv_a_id}", token=lin)
    ob_rev = next(e for e in outbox["events"] if e["event_kind"] == "revoke" and e["seq"] == 2)
    ob_add = next(e for e in outbox["events"] if e["event_kind"] == "add" and e["seq"] == 3)
    check(ob_rev["status"] == "unknown" and ob_rev["transport_no"] == revoke_tx
          and ob_add["status"] == "acked",
          "发件箱顺序元数据：seq2 revoke=unknown、seq3 add=acked",
          [(e["seq"], e["event_kind"], e["status"]) for e in outbox["events"]])

    st, qtx = call("GET", f"/api/payroll/transmissions/{revoke_tx}", token=lin)
    check(st == 404 and detail_of((st, qtx))["code"] == "TRANSPORT_UNKNOWN",
          "未知接收：凭原传输号查询 → 404 TRANSPORT_UNKNOWN（接收方无记录）", (st, qtx))

    st, pd_lost = call("GET", "/api/payroll/periods/PW-00", token=lin)
    gap = pd_lost["gap"]
    slip_a_lost = next(s for s in pd_lost["slips"] if s["employee_id"] == "emp-a")
    check(gap["gaps"].get("emp-a") == [2], "事件查缺：emp-a 缺 seq=2（丢失的撤销）", gap)
    check(slip_a_lost["deduct_fen"] == 5000,
          "版本对账下后到的 add-v2 已把来源收敛到 300 分钟=50 元（无朴素双份 780）",
          slip_a_lost["deduct_fen"])

    st, lock_blocked = call("POST", "/api/payroll/periods/PW-00/lock", {}, lin)
    check(st == 409 and detail_of((st, lock_blocked))["code"] == "EVENT_GAP",
          "有缺号时锁期被 EVENT_GAP 拦截（必须查缺补全）", (st, detail_of((st, lock_blocked)).get("code")))

    # “重启”等价动作：启动钩子与 /sync/flush 走同一持久发件箱补投路径
    st, flush = call("POST", "/api/leave/sync/flush", {}, lin)
    check(st == 200 and flush["sync"]["acked"] == 1 and flush["sync"]["unknown"] == 0,
          "重启式补投：同一传输号重试丢失的 revoke → acked 1 条", flush.get("sync"))

    st, pd_fixed = call("GET", "/api/payroll/periods/PW-00", token=lin)
    check(pd_fixed["gap"]["gaps"] == {}, "补投后 seq 连续，查缺通过", pd_fixed["gap"])
    st, qtx2 = call("GET", f"/api/payroll/transmissions/{revoke_tx}", token=lin)
    check(st == 200 and qtx2["status"] == "processed" and qtx2["event_count"] == 1,
          "原传输号现在可查到已处理回执", (st, qtx2.get("status") if isinstance(qtx2, dict) else qtx2))

    # 同信封再发一次 → 传输号幂等 duplicate；再 flush 无待发
    st, dup, _wb_dup = call_raw_json("POST", "/api/payroll/ingest", ob_rev["payload"], lin)
    check(st == 200 and dup.get("status") == "duplicate",
          "同一传输号/事件重放 → duplicate，不重复应用", (st, dup.get("status")))
    st, flush2 = call("POST", "/api/leave/sync/flush", {}, lin)
    check(flush2["sync"]["processed"] == 0, "发件箱全部 acked，再 flush 无动作", flush2.get("sync"))

    st, lv_after = get_leave(A, lv_a_id)
    check(lv_after["actual_minutes"] == 300 and lv_after["actual_deduct_fen"] == 5000
          and lv_after["returned_minutes"] == 180,
          "请假事实侧始终是实休 5h（销假只生效一次，未重复恢复）",
          (lv_after["actual_minutes"], lv_after["actual_deduct_fen"]))

    # ------------------------------------------------------------ L3 跨午夜 / 休息空档
    section("L3. 跨午夜只休部分 + 跨班休息空档不扣、跨班分别记录")
    call("POST", "/api/clock/set", {"now_min": TM(1, 20)}, lin)
    st, lv_d1 = call("POST", "/api/leave", {
        "leave_type": "personal", "reason": "跨午夜夜班只休前段 4 小时",
        "ranges": [{"start_min": TM(1, 22), "end_min": TM(2, 2)}]}, D)
    check(st == 201 and len(lv_d1["segments"]) == 1
          and lv_d1["segments"][0]["shift_code"] == "W1-TUE-NIGHT-D"
          and lv_d1["segments"][0]["start_min"] == TM(1, 22)
          and lv_d1["segments"][0]["end_min"] == TM(2, 2)
          and lv_d1["planned_minutes"] == 240
          and "跨午夜" in lv_d1["segments"][0]["range_text"]
          and lv_d1["provisional_deduct_text"] == "40.00",
          "D 跨午夜班 22:00→次日02:00 局部请假=240 分钟=40 元，墙钟标注跨午夜",
          lv_d1.get("segments") and lv_d1["segments"][0])
    st, ap_d1 = call("POST", f"/api/leave/{lv_d1['id']}/approve", {
        "coverages": [{"segment_id": lv_d1["segments"][0]["id"], "substitute_employee_id": "emp-g"}]}, zhou)
    check(st == 200, "D 跨午夜段主管批准（G 后厨技能覆盖）", (st, ap_d1))

    # 请求 Wed 02:00 → Wed 18:40：与夜班尾部交 240（02-06）、与晚班头部交 160（16-18:40），
    # 中间 06:00-16:00 共 600 分钟为休息/空档，不扣。
    st, lv_d2 = call("POST", "/api/leave", {
        "leave_type": "personal", "reason": "跨两个班、含 10 小时休息空档的范围",
        "ranges": [{"start_min": TM(2, 2), "end_min": TM(2, 18, 40)}]}, D)
    check(st == 201, "D 提交跨班范围", (st, lv_d2))
    seg_codes = sorted(s["shift_code"] for s in lv_d2["segments"])
    seg_mins = {s["shift_code"]: s["planned_minutes"] for s in lv_d2["segments"]}
    check(len(lv_d2["segments"]) == 2 and seg_codes == ["W1-TUE-NIGHT-D", "W1-WED-EVE-D"]
          and seg_mins == {"W1-TUE-NIGHT-D": 240, "W1-WED-EVE-D": 160}
          and lv_d2["planned_minutes"] == 400,
          "跨班分别记录两段：夜班尾 240 + 晚班头 160；600 分钟休息空档被裁剪不扣",
          (seg_codes, seg_mins, lv_d2.get("planned_minutes")))
    st, ap_d2 = call("POST", f"/api/leave/{lv_d2['id']}/approve", {
        "coverages": [{"segment_id": s["id"], "substitute_employee_id": "emp-g"} for s in lv_d2["segments"]]}, zhou)
    check(st == 200 and len(ap_d2["coverages"]) == 2, "D 跨班两均段完成同岗替班核查后批准", (st, ap_d2))

    # ------------------------------------------------------------ L4 有薪额度争用
    section("L4. 有薪额度两案并发争用 + 不足不自动转事假 + 销假回补一次")
    st, qset = call("PUT", "/api/leave/quota",
                    {"employee_id": "emp-b", "period_code": "PW-00", "granted_minutes": 300}, lin)
    check(st == 200, "排班员把 B 的 PW-00 有薪额度设为 300 分钟", (st, qset))
    rng_mon = [{"start_min": TM(0, 13), "end_min": TM(0, 18)}]   # W1-MON-B 13-21 内 300
    rng_tue = [{"start_min": TM(1, 7), "end_min": TM(1, 12)}]    # W1-TUE-B 07-15 内 300
    st, lb1 = call("POST", "/api/leave", {"leave_type": "paid", "reason": "争用案一（周一300）",
                                            "ranges": rng_mon}, B)
    st, lb2 = call("POST", "/api/leave", {"leave_type": "paid", "reason": "争用案二（周二300）",
                                            "ranges": rng_tue}, B)
    check(lb1["code"] == "LV-004" and lb2["code"] == "LV-005"
          and lb1["planned_minutes"] == 300 and lb2["planned_minutes"] == 300,
          "B 两笔各 300 分钟有薪假已提交（额度仅 300）", (lb1.get("code"), lb2.get("code")))

    results = {}
    barrier = threading.Barrier(2)

    def approve_b(key, lid, sid):
        barrier.wait()
        stt, dat = call("POST", f"/api/leave/{lid}/approve", {
            "coverages": [{"segment_id": sid, "substitute_employee_id": "emp-g"}]}, zhou)
        results[key] = (stt, dat)

    t1 = threading.Thread(target=approve_b, args=("b1", lb1["id"], lb1["segments"][0]["id"]))
    t2 = threading.Thread(target=approve_b, args=("b2", lb2["id"], lb2["segments"][0]["id"]))
    t1.start(); t2.start(); t1.join(); t2.join()
    wins = [k for k, (stt, _) in results.items() if stt == 200]
    loses = [k for k, (stt, dat) in results.items()
             if stt == 409 and detail_of((stt, dat))["code"] == "PAID_QUOTA_EXCEEDED"]
    check(len(wins) == 1 and len(loses) == 1,
          "Barrier 同刻并发批准两案：恰好一成一败，败者 PAID_QUOTA_EXCEEDED",
          {k: (v[0], detail_of(v)["code"]) for k, v in results.items()})
    loser_key = loses[0]
    winner_key = wins[0]
    loser_lv = lb1 if loser_key == "b1" else lb2
    winner_lv = lb1 if winner_key == "b1" else lb2
    loser_resp = results[loser_key][1]
    check(detail_of((409, loser_resp)).get("quota", {}).get("available_minutes") == 0,
          "败者响应带回额度快照：可用 0 分钟", detail_of((409, loser_resp)).get("quota"))

    st, bal_b = call("GET", "/api/leave/balances", token=lin)
    qb = next(q for q in bal_b["quotas"] if q["employee_id"] == "emp-b" and q["period_code"] == "PW-00")
    check(qb["consumed_minutes"] == 300 and qb["available_minutes"] == 0,
          "胜者占用全部 300 额度（并发串行化，无超扣）", qb)

    st, loser_detail = get_leave(B, loser_lv["id"])
    st, ob_loser = call("GET", f"/api/leave/sync/outbox?leave_id={loser_lv['id']}", token=lin)
    check(loser_detail["status"] == "submitted" and loser_detail["leave_type"] == "paid"
          and ob_loser["events"] == [],
          "额度不足未自动改事假：败者仍是 submitted/paid，且没有任何工资事件",
          (loser_detail["status"], loser_detail["leave_type"], len(ob_loser["events"])))

    # 本人重新选择为事假并确认
    loser_ranges = rng_mon if loser_key == "b1" else rng_tue
    st, rese = call("POST", f"/api/leave/{loser_lv['id']}/reselect",
                    {"leave_type": "personal", "ranges": loser_ranges,
                     "reason": "有薪额度不足，本人重新选择事假并确认"}, B)
    check(st == 200 and rese["leave_type"] == "personal" and rese["status"] == "submitted",
          "员工本人 reselect 改为事假（系统不自动转换）", (st, rese.get("leave_type"), rese.get("status")))
    st, ap_res = call("POST", f"/api/leave/{loser_lv['id']}/approve", {
        "coverages": [{"segment_id": rese["segments"][0]["id"], "substitute_employee_id": "emp-g"}]}, zhou)
    check(st == 200 and ap_res["actual_deduct_text"] == "50.00",
          "改事假后主管批准：300 分钟候选扣 50.00 元，不占用有薪额度", (st, ap_res.get("actual_deduct_text")))
    st, bal_b2 = call("GET", "/api/leave/balances", token=lin)
    qb2 = next(q for q in bal_b2["quotas"] if q["employee_id"] == "emp-b" and q["period_code"] == "PW-00")
    check(qb2["consumed_minutes"] == 300, "事假批准后有薪额度占用仍为 300（未被事假消耗）", qb2)

    # 胜者有薪假销假 60 分钟 → 额度回补；重复确认幂等不重复回补
    st, win_detail = get_leave(B, winner_lv["id"])
    wseg = win_detail["segments"][0]
    ret_start = wseg["end_min"] - 60
    st, wret = call("POST", f"/api/leave/{winner_lv['id']}/returns", {
        "segment_id": wseg["id"], "start_min": ret_start, "end_min": wseg["end_min"],
        "note": "末尾 1 小时已回岗"}, B)
    wrid = next(r["id"] for r in wret["returns"] if r["status"] == "claimed")
    call("POST", f"/api/leave/returns/{wrid}/site-record", {"note": "现场确认"}, chen)
    st, wconf = call("POST", f"/api/leave/returns/{wrid}/confirm", {}, zhou)
    check(st == 200 and wconf["actual_minutes"] == 240 and wconf["leave_type"] == "paid",
          "有薪假销假 60 分钟生效：实际有薪 240 分钟、不扣工资", (st, wconf.get("actual_minutes")))
    st, bal_b3 = call("GET", "/api/leave/balances", token=lin)
    qb3 = next(q for q in bal_b3["quotas"] if q["employee_id"] == "emp-b" and q["period_code"] == "PW-00")
    check(qb3["consumed_minutes"] == 240 and qb3["available_minutes"] == 60,
          "有薪余额同步回补：已用 240、可用 60", qb3)
    st, wconf2 = call("POST", f"/api/leave/returns/{wrid}/confirm", {}, zhou)
    check(st == 200 and wconf2.get("idempotent") is True, "重复确认销假幂等返回", (st, wconf2.get("idempotent")))
    st, bal_b4 = call("GET", "/api/leave/balances", token=lin)
    qb4 = next(q for q in bal_b4["quotas"] if q["employee_id"] == "emp-b" and q["period_code"] == "PW-00")
    check(qb4["consumed_minutes"] == 240, "重复确认/重放没有二次恢复额度（仍 240）", qb4)

    # ------------------------------------------------------------ L5 旧页重放 / 权限 / 删除
    section("L5. 已撤回申请旧页重放、角色权限、禁止删除请假事实")
    st, le = call("POST", "/api/leave", {"leave_type": "personal",
                                           "ranges": [{"start_min": TM(0, 9), "end_min": TM(0, 12)}]}, E)
    check(st == 201, "E 提交一笔请假", (st, le.get("code")))
    le_id = le["id"]
    st, cancel_e = call("POST", f"/api/leave/{le_id}/cancel", {"reason": "员工本人撤回"}, E)
    check(st == 200 and cancel_e["status"] == "cancelled", "批准前员工撤回成功（记录保留）", st)
    st, old_appr = call("POST", f"/api/leave/{le_id}/approve", {
        "coverages": [{"segment_id": le["segments"][0]["id"], "substitute_employee_id": "emp-g"}]}, zhou)
    d_old = detail_of((st, old_appr))
    check(st == 409 and d_old["code"] == "LEAVE_NOT_SUBMITTED"
          and d_old.get("current", {}).get("status") == "cancelled",
          "已撤申请旧页点批准 → 409 并回带最新 cancelled 快照", (st, d_old.get("code")))
    st, emp_appr = call("POST", f"/api/leave/{le_id}/approve",
                       {"coverages": []}, E)
    check(st == 403 and detail_of((st, emp_appr))["code"] == "FORBIDDEN_ROLE",
          "员工身份调用主管批准接口 → 403", st)
    st, del_resp = call("DELETE", f"/api/leave/{le_id}", token=lin)
    check(st == 405, "不存在删除请假单接口（DELETE → 405），已发生/已撤回事实都不能抹掉", st)
    st, le_get = get_leave(E, le_id)
    check(st == 200 and le_get["status"] == "cancelled" and le_get["code"] == le["code"],
          "撤回单仍可查询、事实保留", (st, le_get.get("status")))
    st, cross = get_leave(A, le_id)
    check(st == 403, "A 查看 E 的请假单 → 403（员工仅本人）", st)

    # ------------------------------------------------------------ L6-pre C 单（锁前批准，供迟到销假）
    section("L6-pre. C 周五 8h 事假在 PW-00 锁期前批准（后续演示锁后迟到销假）")
    call("POST", "/api/clock/set", {"now_min": TM(4, 9)}, lin)
    st, lc = call("POST", "/api/leave", {
        "leave_type": "personal", "reason": "周五 10-18 收银/理货班 8h 事假",
        "ranges": [{"start_min": TM(4, 10), "end_min": TM(4, 18)}]}, C)
    check(st == 201 and lc["planned_minutes"] == 480 and lc["provisional_deduct_text"] == "80.00",
          "C 周五全段 480 分钟、候选 80 元", (st, lc.get("planned_minutes")))
    st, ap_c = call("POST", f"/api/leave/{lc['id']}/approve", {
        "coverages": [{"segment_id": lc["segments"][0]["id"], "substitute_employee_id": "emp-h",
                       "note": "H 为备用员工，持理货/收银全岗技能且周五无班次"}]}, zhou)
    check(st == 200, "C 单批准，同岗替班 H 核查通过（E 周五自有短班冲突已被门禁拦截）", (st, ap_c))
    lc_id = lc["id"]
    lc_code = lc["code"]
    lc_seg = lc["segments"][0]["id"]

    # ------------------------------------------------------------ L6 锁期 vs 更正并发
    section("L6. 工资锁期与更正并发 4 轮（串行化；锁快照不变 / 锁后更正进下期）")
    race_report = []
    for r in range(1, 5):
        code = f"RACE-{r}"
        call("POST", "/api/payroll/periods",
             {"code": code, "label": f"并发轮{r}", "start_min": 0, "end_min": 200000}, lin)
        env_init = {"transport_no": f"TX-RACE-{r}-INIT", "mode": "events",
                    "employee_id": "emp-race", "period_code": code,
                    "event": {"event_uid": f"EV-RACE-{r}-1", "seq": 1, "kind": "add",
                              "source_key": f"RACE#{r}S1", "leave_code": f"LRACE{r}",
                              "segment_no": 1, "version": 1, "minutes": 100,
                              "leave_type": "personal", "provisional": 0}}
        sti, d_init, wb = call_raw_json("POST", "/api/payroll/ingest", env_init, lin)
        assert sti == 200, (r, sti, d_init)
        out = {}
        bar = threading.Barrier(2)

        def do_lock():
            bar.wait()
            out["lock"] = call("POST", f"/api/payroll/periods/{code}/lock", {}, lin)

        def do_event():
            bar.wait()
            env2 = {"transport_no": f"TX-RACE-{r}-UPD", "mode": "events",
                    "employee_id": "emp-race", "period_code": code,
                    "event": {"event_uid": f"EV-RACE-{r}-2", "seq": 2, "kind": "add",
                              "source_key": f"RACE#{r}S1", "leave_code": f"LRACE{r}",
                              "segment_no": 1, "version": 2, "minutes": 120,
                              "leave_type": "personal", "provisional": 0}}
            out["event"] = call_raw_json("POST", "/api/payroll/ingest", env2, lin)

        th1 = threading.Thread(target=do_lock)
        th2 = threading.Thread(target=do_event)
        th1.start(); th2.start(); th1.join(); th2.join()
        stl, dl = out["lock"]
        ste, de, _wb2 = out["event"]
        check(stl == 200 and ste == 200, f"轮{r}：锁期与更正并发均无 5xx/丢失", (stl, dl, ste, de))
        std, det = call("GET", f"/api/payroll/periods/{code}", token=lin)
        slip = next(s for s in det["slips"] if s["employee_id"] == "emp-race")
        corr = [c for c in det["corrections"] if c["leave_code"] == f"LRACE{r}"]
        before_lock_value = slip["deduct_fen"]
        if slip["line_items"] and slip["line_items"][0]["personal_minutes"] == 120:
            check(before_lock_value == 2000 and not corr,
                  f"轮{r}：更正先于锁期 → 直接进入锁快照 120 分钟=20.00 元，无更正单",
                  (before_lock_value, corr))
            outcome = "event-before-lock"
        else:
            check(slip["status"] == "locked" and slip["deduct_fen"] == 1667 and len(corr) == 1
                  and corr[0]["delta_fen"] == 333 and corr[0]["to_period_code"] == f"{code}-NEXT",
                  f"轮{r}：锁先于更正 → 原快照保留 100 分钟=16.67 元，差额 +0.33 元进下期",
                  (slip["deduct_fen"], corr))
            outcome = "lock-before-event"
        check(det["gap"]["gaps"] == {}, f"轮{r}：事件 seq1/2 均落台账，查缺无缺口", det["gap"])
        race_report.append({"round": r, "outcome": outcome})
    check(len({r["outcome"] for r in race_report}) >= 1, "并发 4 轮均在串行化下收敛（结果顺序如实记录）", race_report)
    print("    并发轮次顺序：", race_report)

    # PW-00 锁期（此时包含 A/D/B/C 全部当期请假）
    st, lock0 = call("POST", "/api/payroll/periods/PW-00/lock", {}, lin)
    check(st == 200 and lock0["status"] == "locked", "PW-00 锁期成功（接受→锁期分离）", (st, lock0 and lock0.get("status")))
    slips0 = {s["employee_id"]: s for s in lock0["slips"]}
    check(slips0["emp-a"]["total_deduct_fen"] == 5000
          and any(i["leave_code"] == "LV-001" and i["personal_minutes"] == 300
                  for i in slips0["emp-a"]["line_items"]),
          "PW-00 锁单 A：按核实实际 300 分钟扣 50.00 元，扣项可追 LV-001",
          slips0["emp-a"]["total_deduct_fen"])
    d_lines = {i["leave_code"]: i for i in slips0["emp-d"]["line_items"]}
    check(d_lines.get("LV-002", {}).get("deduct_fen") == 4000
          and d_lines.get("LV-003", {}).get("deduct_fen") == 6667
          and slips0["emp-d"]["deduct_fen"] == 10667,
          "PW-00 锁单 D：跨午夜段 40.00 + 跨班段 66.67 = 106.67 元（按假单分别半入）",
          {k: d_lines.get(k, {}).get("deduct_fen") for k in ("LV-002", "LV-003")},
          slips0["emp-d"]["deduct_fen"])
    b_lines = {i["leave_code"]: i for i in slips0["emp-b"]["line_items"]}
    paid_line = next((i for i in b_lines.values() if i["leave_type"] == "paid"), None)
    personal_b = [i for i in b_lines.values() if i["leave_type"] == "personal"]
    check(paid_line and paid_line["paid_minutes"] == 240 and paid_line["deduct_fen"] == 0
          and any(i["deduct_fen"] == 5000 for i in personal_b)
          and slips0["emp-b"]["deduct_fen"] == 5000,
          "PW-00 锁单 B：有薪实际 240 分钟不扣钱；改事假的争用败者 300 分钟扣 50.00",
          {"paid": paid_line and (paid_line["paid_minutes"], paid_line["deduct_fen"]),
           "personal": [(i["leave_code"], i["deduct_fen"]) for i in personal_b]})
    check(slips0["emp-c"]["deduct_fen"] == 8000
          and any(i["leave_code"] == lc_code and i["personal_minutes"] == 480
                  for i in slips0["emp-c"]["line_items"]),
          f"PW-00 锁单 C：{lc_code} 周五 8h 按批准时长暂定 80.00（尚未销假）", slips0["emp-c"]["deduct_fen"])

    # ------------------------------------------------------------ L7 真正发薪
    section("L7. 真正发薪与三分离权限")
    st, pay0 = call("POST", "/api/payroll/periods/PW-00/pay", {}, zhou)
    check(st == 200 and pay0["status"] == "paid"
          and all(s["status"] == "paid" for s in pay0["slips"]),
          "主管执行 PW-00 发薪：全部工资单 paid", (st, pay0.get("status")))
    st, pay_again = call("POST", "/api/payroll/periods/PW-00/pay", {}, zhou)
    check(st == 409 and detail_of((st, pay_again))["code"] == "PERIOD_ALREADY_PAID",
          "重复发薪被 409 PERIOD_ALREADY_PAID（工资单不可回写）", st)
    st, lock_emp = call("POST", "/api/payroll/periods/PW-00/lock", {}, A)
    check(st == 403 and detail_of((st, lock_emp))["code"] == "FORBIDDEN_ROLE",
          "员工调用锁期接口 → 403", st)

    # ------------------------------------------------------------ L8 上期迟到销假
    section("L8. 上期（已发薪）迟到销假：原单保留 80 元，-30 元差额进 PW-01")
    call("POST", "/api/clock/set", {"now_min": TM(5, 10)}, lin)  # 周六，事实发生在锁期之后
    st, cr = call("POST", f"/api/leave/{lc_id}/returns", {
        "segment_id": lc_seg, "start_min": TM(4, 15), "end_min": TM(4, 18),
        "note": "周五实际 15:00 提前回岗 3 小时，周六补登记"}, C)
    check(st == 201, "C 对已发薪期的旧单补提销假（迟到销假允许，事实不被锁期阻断）", (st, cr))
    crid = next(r["id"] for r in cr["returns"] if r["status"] == "claimed")
    call("POST", f"/api/leave/returns/{crid}/site-record", {"note": "现场补记周五 15:00 到岗"}, chen)
    st, cconf = call("POST", f"/api/leave/returns/{crid}/confirm", {}, zhou)
    check(st == 200 and cconf["actual_minutes"] == 300 and cconf["actual_deduct_text"] == "50.00",
          "迟到销假确认：C 实际 5h=50 元（请假事实更新）", (st, cconf.get("actual_minutes")))

    st, pw0_after = call("GET", "/api/payroll/periods/PW-00", token=lin)
    slip_c_paid = next(s for s in pw0_after["slips"] if s["employee_id"] == "emp-c")
    line_c_locked = next(i for i in slip_c_paid["line_items"] if i["leave_code"] == lc_code)
    check(slip_c_paid["status"] == "paid" and slip_c_paid["deduct_fen"] == 8000
          and line_c_locked["personal_minutes"] == 480 and line_c_locked["deduct_fen"] == 8000,
          "原 PW-00 C 工资单仍为已发薪快照：8h/80 元原样保留，未被回写",
          (slip_c_paid["status"], slip_c_paid["deduct_fen"], line_c_locked))
    st, pw1 = call("GET", "/api/payroll/periods/PW-01", token=lin)
    corr_c = [c for c in pw1["corrections"] if c["leave_code"] == lc_code]
    check(st == 200 and len(corr_c) == 1 and corr_c[0]["delta_minutes"] == -180
          and corr_c[0]["delta_fen"] == -3000 and corr_c[0]["delta_text"] == "-30.00"
          and corr_c[0]["from_period_code"] == "PW-00",
          f"PW-01 承接差额更正：{lc_code} -180 分钟 / -30.00 元（80→50），带原假单与证据", corr_c)
    check(corr_c[0]["evidence"].get("locked_deduct_fen") == 8000
          and corr_c[0]["evidence"].get("current_deduct_fen") == 5000,
          "更正证据链含锁期快照值与当前值，可追原证据", corr_c[0].get("evidence"))
    st, lock1 = call("POST", "/api/payroll/periods/PW-01/lock", {}, lin)
    check(st == 200, "锁定 PW-01（含上期差额）", (st, lock1))
    slip_c_pw1 = next(s for s in lock1["slips"] if s["employee_id"] == "emp-c")
    check(slip_c_pw1["deduct_fen"] == 0 and slip_c_pw1["correction_fen"] == -3000
          and slip_c_pw1["total_deduct_fen"] == -3000
          and len(slip_c_pw1["corrections"]) == 1,
          "PW-01 C 工资单：当期扣项 0 + 上期差额 -30.00 = 合计 -30.00",
          {k: slip_c_pw1.get(k) for k in ("deduct_fen", "correction_fen", "total_deduct_fen")})

    # ------------------------------------------------------------ L9 载荷基准
    section("L9. 载荷基准：同员工一期 80 段 × 20 次各改一段（真实 HTTP 计字节）")
    run_id = "BENCH1"
    N, EDITS = 80, 20
    for code in ("BENCH-DECL", "BENCH-EVT"):
        st, _ = call("POST", "/api/payroll/periods",
                     {"code": code, "label": "载荷基准 " + code, "start_min": 0, "end_min": 200000}, lin)
        check(st == 200 or detail_of((st, _))["code"] == "PERIOD_EXISTS", f"创建基准薪期 {code}", st)

    def seg_payload(i: int, mins: int, version: int = 1, prefix: str = "BENCHD"):
        # 两种衔接方式是两组独立实验，使用不同 source 命名空间；
        # 真实应用中 source_key 为全局唯一的原假单段键（如 LV-001#S1）。
        return {"source_key": f"{prefix}#S{i:02d}", "leave_code": "LB-BENCH-D", "segment_no": i + 1,
                "leave_type": "personal", "version": version, "effective_minutes": mins,
                "planned_minutes": mins, "provisional": 0,
                "start_min": i * 120, "end_min": i * 120 + mins}

    base_mins = [60 + (i % 10) * 6 for i in range(N)]  # 均为 6 的倍数 → 金额精确到分
    cur = list(base_mins)

    # ---- 整期声明：初始 80 + 20 次全稿重传
    decl_client_bytes = []
    decl_server_bytes = []
    st, d0, wb = call_raw_json("POST", "/api/payroll/ingest", {
        "transport_no": f"TX-{run_id}-DECL-INIT", "mode": "declaration",
        "employee_id": "emp-bench", "period_code": "BENCH-DECL", "revision": 1,
        "segments": [seg_payload(i, cur[i]) for i in range(N)]}, lin)
    check(st == 200 and d0["receipt"]["applied_segments"] == 80, "声明基准：初始全稿 80 段已接收", (st, d0))
    decl_client_bytes.append(wb); decl_server_bytes.append(d0["payload_bytes"])
    decl_edit_records = 0
    for k in range(EDITS):
        cur[k] = base_mins[k] + 12  # 每次只改第 k 段
        env = {"transport_no": f"TX-{run_id}-DECL-R{k + 2}", "mode": "declaration",
               "employee_id": "emp-bench", "period_code": "BENCH-DECL", "revision": k + 2,
               "segments": [seg_payload(i, cur[i], version=2 if i == k else 1) for i in range(N)]}
        st, dd, wb = call_raw_json("POST", "/api/payroll/ingest", env, lin)
        check(st == 200, f"声明第 {k + 1} 次全稿（revision {k + 2}，80 段）", (st, dd))
        decl_client_bytes.append(wb); decl_server_bytes.append(dd["payload_bytes"])
        decl_edit_records += N
    check(decl_client_bytes == decl_server_bytes,
          "声明模式：客户端实际发送字节与工资端记录 payload_bytes 逐笔一致",
          list(zip(decl_client_bytes, decl_server_bytes))[:3])
    decl_total_bytes = sum(decl_client_bytes)
    decl_edit_bytes = sum(decl_client_bytes[1:])
    decl_total_records = N + decl_edit_records
    check(decl_edit_records == 1600 and decl_total_records == 1680,
          "声明段记录数：20 次编辑 × 80 = 1600（另计初始 80，共 1680）", decl_total_records)

    # ---- 事件模式：初始 80 add；每次编辑 revoke 旧 + add 新（40 条）
    cur2 = list(base_mins)
    evt_client_bytes = []
    evt_server_bytes = []
    for i in range(N):
        env = {"transport_no": f"TX-{run_id}-EVT-INIT-{i:02d}", "mode": "events",
               "employee_id": "emp-bench", "period_code": "BENCH-EVT",
               "event": {"event_uid": f"EV-{run_id}-INIT-ADD-{i:02d}", "seq": i + 1,
                         "kind": "add", "source_key": f"BENCHE#S{i:02d}",
                         "leave_code": "LB-BENCH-E", "segment_no": i + 1, "version": 1,
                         "minutes": cur2[i], "leave_type": "personal", "provisional": 0}}
        st, de, wb = call_raw_json("POST", "/api/payroll/ingest", env, lin)
        check(st == 200 and de["receipt"]["applied"] == 1, f"事件初始 add S{i:02d}", (st, de))
        evt_client_bytes.append(wb); evt_server_bytes.append(de["payload_bytes"])
    evt_edit_events = 0
    for k in range(EDITS):
        old = cur2[k]; new = old + 12
        seq_rev = N + 2 * k + 1
        seq_add = seq_rev + 1
        env_rev = {"transport_no": f"TX-{run_id}-EVT-R{k:02d}-REV", "mode": "events",
                   "employee_id": "emp-bench", "period_code": "BENCH-EVT",
                   "event": {"event_uid": f"EV-{run_id}-EDIT-{k:02d}-REV", "seq": seq_rev,
                             "kind": "revoke", "source_key": f"BENCHE#S{k:02d}",
                             "leave_code": "LB-BENCH-E", "segment_no": k + 1, "version": 1,
                             "minutes": old, "leave_type": "personal", "provisional": 0}}
        env_add = {"transport_no": f"TX-{run_id}-EVT-R{k:02d}-ADD", "mode": "events",
                   "employee_id": "emp-bench", "period_code": "BENCH-EVT",
                   "event": {"event_uid": f"EV-{run_id}-EDIT-{k:02d}-ADD", "seq": seq_add,
                             "kind": "add", "source_key": f"BENCHE#S{k:02d}",
                             "leave_code": "LB-BENCH-E", "segment_no": k + 1, "version": 2,
                             "minutes": new, "leave_type": "personal", "provisional": 0}}
        for env in (env_rev, env_add):
            st, ee, wb = call_raw_json("POST", "/api/payroll/ingest", env, lin)
            check(st == 200, f"事件编辑 k={k} {'revoke' if env['event']['kind']=='revoke' else 'add'}", (st, ee))
            evt_client_bytes.append(wb); evt_server_bytes.append(ee["payload_bytes"])
            evt_edit_events += 1
        cur2[k] = new
    check(evt_client_bytes == evt_server_bytes,
          "事件模式：客户端发送字节与服务端台账逐笔一致", "bytes mismatch")
    evt_total_bytes = sum(evt_client_bytes)
    evt_edit_bytes = sum(evt_client_bytes[N:])  # 后 40 条为编辑流量
    check(evt_edit_events == 40 and len(evt_client_bytes) == 120,
          "事件条数：编辑撤旧加新 40 条；另计初始 80，共 120 条（含顺序元数据 seq）",
          (evt_edit_events, len(evt_client_bytes)))

    st, bd_decl = call("GET", "/api/payroll/periods/BENCH-DECL", token=lin)
    st, bd_evt = call("GET", "/api/payroll/periods/BENCH-EVT", token=lin)
    slip_decl = next(s for s in bd_decl["slips"] if s["employee_id"] == "emp-bench")
    slip_evt = next(s for s in bd_evt["slips"] if s["employee_id"] == "emp-bench")
    expect_minutes = sum(cur)
    check(slip_decl["personal_minutes"] == expect_minutes and slip_evt["personal_minutes"] == expect_minutes,
          "两种方式最终对账到同一组 80 段（20 段各 +12 后总分钟一致）",
          (slip_decl["personal_minutes"], slip_evt["personal_minutes"], expect_minutes))
    check(bd_evt["gap"]["gaps"] == {} and bd_decl["transmission_count"] == 21
          and bd_evt["transmission_count"] == 120,
          "基准薪期：事件 seq 无缺；声明 21 笔传输、事件 120 笔传输",
          (bd_evt["gap"], bd_decl["transmission_count"], bd_evt["transmission_count"]))
    check(evt_edit_bytes < decl_edit_bytes * 0.5 and evt_total_bytes < decl_total_bytes,
          "载荷对比：20 次小改的事件流量显著小于整期重传（实测字节见结果文件）",
          {"decl_edit_bytes": decl_edit_bytes, "evt_edit_bytes": evt_edit_bytes,
           "decl_total_bytes": decl_total_bytes, "evt_total_bytes": evt_total_bytes})

    benchmark = {
        "generated_at_note": "由 scripts/verify_leave_payroll.py 实际 HTTP 发送并按响应/台账字节统计",
        "employee": "emp-bench", "period_segments": N, "edits": EDITS,
        "declaration": {
            "transmissions_total": bd_decl["transmission_count"],
            "segment_records_edit_traffic": decl_edit_records,
            "segment_records_total_incl_initial": decl_total_records,
            "payload_bytes_edit_traffic": decl_edit_bytes,
            "payload_bytes_total": decl_total_bytes,
            "server_payload_bytes_total": bd_decl["payload_bytes_total"],
        },
        "events": {
            "transmissions_total": bd_evt["transmission_count"],
            "events_edit_traffic": evt_edit_events,
            "events_total_incl_initial": len(evt_client_bytes),
            "payload_bytes_edit_traffic": evt_edit_bytes,
            "payload_bytes_total": evt_total_bytes,
            "server_payload_bytes_total": bd_evt["payload_bytes_total"],
            "order_metadata": "每事件含 seq（同员工同期 1..120 单调）、event_uid、transport_no、source_key/version",
        },
        "final_reconciled_minutes": expect_minutes,
        "comparison": {
            "edit_traffic_segment_records_decl_vs_events": f"{decl_edit_records} vs {evt_edit_events}",
            "edit_traffic_bytes_decl_vs_events": [decl_edit_bytes, evt_edit_bytes],
            "ratio_event_over_decl_edit_bytes": round(evt_edit_bytes / max(1, decl_edit_bytes), 4),
        },
    }
    BENCH_RESULT.write_text(json.dumps(benchmark, ensure_ascii=False, indent=2), encoding="utf-8")
    print("\n  📊 载荷基准实测：")
    print(f"     声明(整期) 编辑流量：{decl_edit_records} 段记录 / {decl_edit_bytes} B；"
          f"含初始共 {decl_total_records} 段 / {decl_total_bytes} B（{bd_decl['transmission_count']} 笔传输）")
    print(f"     事件(正负) 编辑流量：{evt_edit_events} 条事件 / {evt_edit_bytes} B；"
          f"含初始共 {len(evt_client_bytes)} 条 / {evt_total_bytes} B（{bd_evt['transmission_count']} 笔传输）")
    print(f"     编辑流量字节比 事件/声明 = {benchmark['comparison']['ratio_event_over_decl_edit_bytes']}")
    print(f"     结果已写入 {BENCH_RESULT.relative_to(Path(__file__).resolve().parent.parent)}")

    # ------------------------------------------------------------ L10 规范 / 追溯 / 剧本
    section("L10. 工资协议规范、追溯链与一键请假剧本")
    st, spec = call("GET", "/api/payroll/spec", token=lin)
    check(st == 200 and str(spec.get("chosen_mode", "")).startswith("events")
          and "transport_no" in json.dumps(spec, ensure_ascii=False),
          "工资模拟端提供完整协议规范 /api/payroll/spec（选定事件模式）", (st, spec.get("chosen_mode")))
    st, evs = call("GET", f"/api/audit?request_id={lv_a_id}&limit=100", token=lin)
    types = {e["type"] for e in evs["events"]}
    need = {"leave.created", "leave.approved", "leave.return_claimed",
            "leave.return_site_recorded", "leave.return_confirmed"}
    check(need <= types, "A 单追溯链覆盖 创建/批准/申报/现场记录/经理确认", sorted(types))
    st, trace_shift = call("GET", "/api/schedule/shifts/sh-mon-a/trace", token=lin)
    check(st == 200 and "events" in trace_shift, "原班 W1-MON-A 班次追溯接口仍可用（请假事件带 shift_id）", st)

    st, sc = call("POST", "/api/demo/leave-showcase", {}, lin)
    check(st == 200 and sc["A"]["code"] == "LV-001" and sc["A"]["actual_minutes"] == 300
          and sc["A"]["deduct_text"] == "50.00" and sc["D"]["leave_type"] == "paid"
          and sc["C_pending"]["code"] == "LV-003",
          "一键请假剧本：A 8h→5h→50 元、D 有薪跨午夜、C 待批", (st, sc))
    lin2 = login("S001")  # showcase 重置了 sessions
    st, lst = call("GET", "/api/leave", token=lin2)
    check(st == 200 and len(lst["requests"]) == 3, "剧本态请假列表恰 3 单（A 已确认销假/D 已批/C 待批）",
          [r["code"] for r in lst.get("requests", [])])
    st, pw = call("GET", "/api/payroll/periods/PW-00", token=lin2)
    sa = next((s for s in pw["slips"] if s["employee_id"] == "emp-a"), None)
    check(sa and sa["deduct_fen"] == 5000 and sa["status"] == "candidate",
          "剧本态工资候选 A=50.00 元（未锁期，供锁期页操作）", sa and (sa["deduct_fen"], sa["status"]))

    print("\n" + "#" * 86)
    print(f"请假/工资验证完成：PASS={PASS}  FAIL={FAIL}")
    if FAILURES:
        print("失败项：")
        for f in FAILURES:
            print("  -", f)
    print("#" * 86)
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys_exit = main()
    raise SystemExit(sys_exit)
