"""本地工资模拟端路由：传输接收（协议面）、传输号查询重试、薪期管理、锁期、发薪、故障注入。

``/api/payroll/ingest`` 读取原始请求体并把**实际线上字节数**记入传输台账，
基准脚本据此核对“实际发送记录计算载荷”，而不是只算理论值。
"""
from __future__ import annotations

import json
import os

from fastapi import APIRouter, Depends, Request

from .. import payroll
from ..deps import current_employee, get_conn, require_roles
from ..schemas import FaultIn, LockIn, PeriodCreateIn

router = APIRouter(prefix="/api/payroll", tags=["payroll-sim"])


@router.get("/spec")
def spec(emp=Depends(current_employee)):
    return payroll.protocol_spec()


@router.get("/benchmark-result")
def benchmark_result(emp=Depends(current_employee)):
    """读取 scripts/leave_benchmark_result.json（由 verify_leave_payroll.py 实际发送后写出）。"""
    from pathlib import Path
    candidates = []
    env_path = os.environ.get("BENCH_RESULT_PATH")
    if env_path:
        candidates.append(Path(env_path))
    candidates.append(Path.cwd() / "scripts" / "leave_benchmark_result.json")
    here = Path(__file__).resolve()
    for parent in here.parents:
        candidates.append(parent / "scripts" / "leave_benchmark_result.json")
    for p in candidates:
        try:
            if p.is_file():
                return {"available": True, "path": str(p), "report": json.loads(p.read_text(encoding="utf-8"))}
        except (OSError, json.JSONDecodeError):
            continue
    return {"available": False, "message": "尚未运行 scripts/verify_leave_payroll.py L9 基准，结果文件不存在"}


@router.post("/ingest")
async def ingest(request: Request, conn=Depends(get_conn), emp=Depends(current_employee)):
    raw = await request.body()
    try:
        env = json.loads(raw.decode("utf-8")) if raw else {}
    except json.JSONDecodeError:
        from ..deps import error
        raise error(422, "BAD_JSON", "请求体不是合法 JSON")
    try:
        return payroll.ingest_envelope(conn, env, raw_bytes=len(raw))
    except payroll.PayrollLoss as e:
        from fastapi import HTTPException
        raise HTTPException(status_code=503, detail={"code": e.code, "message": str(e),
                                                       "transport_no": e.transport_no})


@router.get("/transmissions/{transport_no}")
def transmission(transport_no: str, conn=Depends(get_conn), emp=Depends(current_employee)):
    row = payroll.query_transmission(conn, transport_no)
    if row is None:
        from ..deps import error
        raise error(404, "TRANSPORT_UNKNOWN",
                    f"工资端没有传输号 {transport_no} 的接收记录；可使用同一传输号重试",
                    transport_no=transport_no)
    return row


@router.post("/periods")
def create_period(body: PeriodCreateIn, conn=Depends(get_conn),
                  emp=Depends(require_roles("scheduler", "supervisor"))):
    return payroll.create_period(conn, emp, body.model_dump())


@router.get("/periods")
def periods(conn=Depends(get_conn), emp=Depends(require_roles("scheduler", "supervisor"))):
    return {"periods": payroll.list_periods(conn)}


@router.get("/periods/{code}")
def period_detail(code: str, conn=Depends(get_conn),
                  emp=Depends(require_roles("scheduler", "supervisor"))):
    d = payroll.period_detail(conn, code)
    if d is None:
        from ..deps import error
        raise error(404, "PERIOD_NOT_FOUND", f"薪期 {code} 不存在")
    return d


@router.post("/periods/{code}/lock")
def lock_period(code: str, body: LockIn, conn=Depends(get_conn),
               emp=Depends(require_roles("scheduler", "supervisor"))):
    return payroll.lock_period(conn, emp, code, force=body.force)


@router.post("/periods/{code}/pay")
def pay_period(code: str, conn=Depends(get_conn),
              emp=Depends(require_roles("supervisor"))):
    return payroll.pay_period(conn, emp, code)


@router.post("/test/fault")
def set_fault(body: FaultIn, conn=Depends(get_conn),
              emp=Depends(require_roles("scheduler", "supervisor"))):
    """验证专用：设置一次性传输丢失规则（匹配下一条传输的字段）。"""
    payroll.set_fault(body.match or {})
    return {"ok": True, "fault": body.match, "note": "下一条匹配传输将在工资端模拟丢包（503/无记录）"}


@router.post("/test/fault/clear")
def clear_fault(emp=Depends(require_roles("scheduler", "supervisor"))):
    payroll.clear_fault()
    return {"ok": True}
