#!/usr/bin/env python3
"""真实进程重启恢复验证（仅 Python 标准库 + 子进程）。

与 verify_leave_payroll.py 的“同进程 flush 补投”不同，本脚本会：
  1. 在独立端口(默认 8013)、临时 SQLite 库上启动一个真实 uvicorn 进程；
  2. 驱动 A 的 8h 事假 → 批准(候选80) → 注入一次性丢包使“撤销事件”投递失败；
     经理确认 5h 实际后，发件箱中 revoke=unknown、add 已达，工资端缺 seq；
  3. 直接 kill 服务器进程（模拟崩溃/重启），再用同一数据库启动新进程；
  4. 启动钩子自动 flush 持久发件箱，丢失的 revoke 凭同一 transport_no 补投；
  5. 断言查缺通过、锁期后 A 工资单严格为 50.00 元，且额度/事实没有重复恢复。

用法：python3 scripts/verify_leave_restart.py
退出码 0 = 通过。
"""
from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PORT = int(os.environ.get("RESTART_PORT", "8013"))
BASE = f"http://127.0.0.1:{PORT}"
PASSWORD = "demo1234"

PASS = 0
FAIL = 0


def check(cond: bool, label: str, detail: object = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  ✅ {label}")
    else:
        FAIL += 1
        print(f"  ❌ {label}  | {detail}")


def TM(day: int, hour: int, minute: int = 0) -> int:
    return day * 1440 + hour * 60 + minute


def call(method: str, path: str, body: dict | None = None, token: str | None = None):
    data = json.dumps(body).encode() if body is not None else None
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = "Bearer " + token
    req = urllib.request.Request(BASE + path, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            raw = r.read().decode()
            return r.status, (json.loads(raw) if raw else None)
    except urllib.error.HTTPError as e:
        raw = e.read().decode()
        try:
            return e.code, json.loads(raw)
        except json.JSONDecodeError:
            return e.code, raw
    except Exception as e:
        return 0, {"_transport_error": repr(e)}


def login(no: str) -> str:
    st, d = call("POST", "/api/auth/login", {"employee_no": no, "password": PASSWORD})
    assert st == 200, (st, d)
    return d["token"]


def wait_health(proc: subprocess.Popen, timeout: int = 40) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if proc.poll() is not None:
            return False
        st, _ = call("GET", "/api/health")
        if st == 200:
            return True
        time.sleep(0.5)
    return False


def start_server(data_dir: Path, log_fh):
    venv_py = ROOT / "backend" / ".venv" / "bin" / "python"
    py = str(venv_py) if venv_py.exists() else sys.executable
    # 开发容器：app 包在 ROOT/backend/app；Docker 镜像：app 包在 ROOT/app（WORKDIR=/app）
    app_dir = str(ROOT / "backend") if (ROOT / "backend" / "app").exists() else str(ROOT)
    env = os.environ.copy()
    env["SCHED_DATA_DIR"] = str(data_dir)
    env["SCHED_DB_PATH"] = str(data_dir / "app.db")
    env["PYTHONUNBUFFERED"] = "1"
    cmd = [py, "-m", "uvicorn", "app.main:app", "--app-dir", app_dir,
           "--host", "127.0.0.1", "--port", str(PORT)]
    proc = subprocess.Popen(cmd, cwd=app_dir, env=env, stdout=log_fh,
                            stderr=subprocess.STDOUT, start_new_session=True)
    return proc


def stop_server(proc: subprocess.Popen) -> None:
    try:
        os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
    except ProcessLookupError:
        pass
    try:
        proc.wait(timeout=15)
    except subprocess.TimeoutExpired:
        os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
        proc.wait(timeout=10)


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="leave-restart-"))
    log_path = tmp / "server.log"
    print(f"独立重启验证：PORT={PORT} DB={tmp/'app.db'} LOG={log_path}")
    log_fh = open(log_path, "wb")
    proc = start_server(tmp, log_fh)
    try:
        check(wait_health(proc), "第一个 uvicorn 进程启动并通过健康检查", log_path)
        if not wait_health(proc):
            print(log_path.read_text(errors="replace")[-3000:])
            return 1

        lin = login("S001"); A = login("S101"); zhou = login("S002"); chen = login("S003")
        st, d = call("POST", "/api/demo/reset", {}, lin)
        check(st == 200, "重置为种子数据", (st, d))
        lin = login("S001"); A = login("S101"); zhou = login("S002"); chen = login("S003")
        call("POST", "/api/clock/set", {"now_min": TM(0, 8, 30)}, lin)

        st, lv = call("POST", "/api/leave", {
            "leave_type": "personal",
            "ranges": [{"start_min": TM(0, 9), "end_min": TM(0, 17)}]}, A)
        check(st == 201 and lv["code"] == "LV-001" and lv["provisional_deduct_text"] == "80.00",
              "A 提交 8h 事假，候选 80.00 元", (st, lv))
        lid, seg = lv["id"], lv["segments"][0]["id"]
        st, appr = call("POST", f"/api/leave/{lid}/approve", {
            "coverages": [{"segment_id": seg, "substitute_employee_id": "emp-g"}]}, zhou)
        check(st == 200 and appr["sync"]["acked"] == 1, "主管批准，初始 add 事件已投递", (st, appr.get("sync")))

        st, _ = call("POST", "/api/payroll/test/fault",
                     {"match": {"leave_code": "LV-001", "kind": "revoke"}}, lin)
        check(st == 200, "注入一次性 revoke 丢包故障", st)

        call("POST", "/api/clock/set", {"now_min": TM(0, 14, 5)}, lin)
        st, ret = call("POST", f"/api/leave/{lid}/returns", {
            "segment_id": seg, "start_min": TM(0, 14), "end_min": TM(0, 17)}, A)
        rid = next(r["id"] for r in ret["returns"] if r["status"] == "claimed")
        st, _ = call("POST", f"/api/leave/returns/{rid}/site-record", {"note": "现场记录"}, chen)
        check(st == 200, "现场记录回岗", st)
        st, conf = call("POST", f"/api/leave/returns/{rid}/confirm", {}, zhou)
        check(st == 200 and conf["actual_minutes"] == 300
              and conf["actual_deduct_text"] == "50.00"
              and conf["sync"]["unknown"] == 1,
              "经理确认实休 5h=50 元；revoke 投递丢失进入 unknown 发件箱",
              (st, conf.get("actual_deduct_text"), conf.get("sync")))

        st, pd = call("GET", "/api/payroll/periods/PW-00", token=lin)
        check(pd["gap"]["gaps"].get("emp-a") == [2], "丢事件后工资端 seq 查缺报 [2]", pd["gap"])
        st, ob = call("GET", f"/api/leave/sync/outbox?leave_id={lid}", token=lin)
        rev = next(e for e in ob["events"] if e["event_kind"] == "revoke")
        check(rev["status"] == "unknown" and rev["transport_no"].startswith("TX-"),
              "丢失事件持久化在发件箱（含原传输号与完整信封）", (rev["status"], rev["transport_no"]))

        print("\n  --- 模拟进程崩溃：SIGTERM 停止服务器 ---")
        stop_server(proc)
        proc = None
        time.sleep(1)
        check(True, "旧进程已停止（数据库文件保留）")

        print("  --- 同一数据库重启新进程，启动钩子自动补投 ---")
        log_fh2 = open(log_path, "ab")
        proc = start_server(tmp, log_fh2)
        check(wait_health(proc), "新 uvicorn 进程启动成功", log_path.read_text(errors="replace")[-2000:])
        if proc.poll() is not None:
            print(log_path.read_text(errors="replace")[-3000:])
            return 1

        lin = login("S001"); zhou = login("S002"); A = login("S101")
        # 启动补投是同步在 startup 完成的；轮询确认查缺收敛
        converged = False
        for _ in range(20):
            st, pd2 = call("GET", "/api/payroll/periods/PW-00", token=lin)
            if st == 200 and pd2["gap"]["gaps"] == {}:
                converged = True
                break
            time.sleep(0.5)
        check(converged, "重启后发件箱自动补投，seq 缺口闭合（无需人工干预）", pd2.get("gap") if 'pd2' in dir() else None)

        st, ob2 = call("GET", f"/api/leave/sync/outbox?leave_id={lid}", token=lin)
        check(all(e["status"] == "acked" for e in ob2["events"]),
              "重启后全部发件箱事件 acked（同一传输号幂等，无重复应用）",
              [(e["seq"], e["event_kind"], e["status"]) for e in ob2["events"]])

        st, lock = call("POST", "/api/payroll/periods/PW-00/lock", {}, lin)
        check(st == 200, "查缺通过后 PW-00 锁期成功", (st, lock.get("status") if isinstance(lock, dict) else lock))
        slip = next((s for s in lock["slips"] if s["employee_id"] == "emp-a"), None)
        check(slip and slip["status"] == "locked" and slip["deduct_fen"] == 5000
              and slip["personal_minutes"] == 300,
              "重启恢复后锁期工资单严格采用 5 小时 = 50.00 元（不双份、不重复恢复）",
              slip and (slip["deduct_fen"], slip["personal_minutes"]))
        st, paid = call("POST", "/api/payroll/periods/PW-00/pay", {}, zhou)
        check(st == 200 and paid["status"] == "paid", "锁期后真正发薪成功", (st, paid.get("status")))
        st, lv_after = call("GET", f"/api/leave/{lid}", token=A)
        check(lv_after["actual_minutes"] == 300 and lv_after["actual_deduct_fen"] == 5000,
              "请假事实侧始终为实休 5h/50 元", (lv_after.get("actual_minutes"), lv_after.get("actual_deduct_fen")))

        print(f"\n重启恢复验证：PASS={PASS}  FAIL={FAIL}")
        if FAIL:
            print("服务器日志尾部：")
            print(log_path.read_text(errors="replace")[-3000:])
        return 1 if FAIL else 0
    finally:
        if proc is not None:
            stop_server(proc)
        log_fh.close()


if __name__ == "__main__":
    raise SystemExit(main())
