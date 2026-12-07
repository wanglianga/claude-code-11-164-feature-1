"""请假与销假路由：员工申请/重新选择/申报回岗，主管批准/拒绝/确认销假，
现场负责人记录回岗与替班实际接岗、明确剩余责任，假额登记与发件箱重试。"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Query

from .. import leave as leave_svc
from ..deps import current_employee, get_conn, require_roles
from ..schemas import (
    CoverageActualIn, LeaveApproveIn, LeaveCreateIn, LeaveReselectIn,
    QuotaIn, ResponsibilityResolveIn, ReturnClaimIn, SiteRecordIn,
)

router = APIRouter(prefix="/api/leave", tags=["leave"])


@router.get("")
def list_leaves(conn=Depends(get_conn), emp=Depends(current_employee)):
    return {"requests": leave_svc.list_leaves(conn, emp)}


@router.get("/mine-shifts")
def my_shift_options(conn=Depends(get_conn), emp=Depends(current_employee)):
    return leave_svc.my_shift_options(conn, emp)


@router.get("/balances")
def balances(conn=Depends(get_conn), emp=Depends(current_employee)):
    return leave_svc.quota_overview(conn, emp)


@router.put("/quota")
def set_quota(body: QuotaIn, conn=Depends(get_conn),
              emp=Depends(require_roles("scheduler", "supervisor"))):
    return leave_svc.set_quota(conn, emp, body.model_dump())


@router.get("/availability")
def availability(employee_id: str = Query(...), day: int | None = Query(default=None, ge=0, le=60),
                 conn=Depends(get_conn), emp=Depends(current_employee)):
    return leave_svc.availability(conn, employee_id, day)


@router.get("/sync/outbox")
def outbox(leave_id: str | None = None, conn=Depends(get_conn),
           emp=Depends(require_roles("scheduler", "supervisor"))):
    return leave_svc.outbox_list(conn, leave_id)


@router.post("/sync/flush")
def flush(conn=Depends(get_conn), emp=Depends(require_roles("scheduler", "supervisor"))):
    return {"ok": True, "sync": leave_svc.flush_outbox(conn)}


@router.post("", status_code=201)
def create_leave(body: LeaveCreateIn, conn=Depends(get_conn), emp=Depends(current_employee)):
    return leave_svc.create_leave(conn, emp, body.model_dump())


@router.get("/{leave_id}")
def get_leave(leave_id: str, conn=Depends(get_conn), emp=Depends(current_employee)):
    row = conn.execute("SELECT * FROM leave_requests WHERE id=?", (leave_id,)).fetchone()
    if not row:
        from ..deps import error
        raise error(404, "LEAVE_NOT_FOUND", "请假单不存在")
    if emp["role"] == "employee" and row["employee_id"] != emp["id"]:
        from ..deps import error
        raise error(403, "FORBIDDEN", "只能查看本人的请假单")
    return leave_svc.leave_detail(conn, row)


@router.post("/{leave_id}/reselect")
def reselect(leave_id: str, body: LeaveReselectIn, conn=Depends(get_conn),
             emp=Depends(current_employee)):
    return leave_svc.reselect_leave(conn, emp, leave_id, body.model_dump())


@router.post("/{leave_id}/approve")
def approve(leave_id: str, body: LeaveApproveIn, conn=Depends(get_conn),
            emp=Depends(require_roles("supervisor"))):
    return leave_svc.approve_leave(conn, emp, leave_id, body.model_dump())


@router.post("/{leave_id}/reject")
def reject(leave_id: str, body: dict, conn=Depends(get_conn),
           emp=Depends(require_roles("supervisor"))):
    return leave_svc.reject_leave(conn, emp, leave_id, body.get("reason", "") or body.get("note", ""))


@router.post("/{leave_id}/cancel")
def cancel(leave_id: str, body: dict, conn=Depends(get_conn), emp=Depends(current_employee)):
    return leave_svc.cancel_leave(conn, emp, leave_id, body.get("reason", "") or body.get("note", ""))


@router.post("/{leave_id}/returns", status_code=201)
def claim_return(leave_id: str, body: ReturnClaimIn, conn=Depends(get_conn),
                 emp=Depends(current_employee)):
    return leave_svc.create_return_claim(conn, emp, leave_id, body.model_dump())


@router.post("/returns/{return_id}/site-record")
def site_record(return_id: str, body: SiteRecordIn, conn=Depends(get_conn),
                emp=Depends(require_roles("lead", "supervisor"))):
    return leave_svc.site_record_return(conn, emp, return_id, body.model_dump())


@router.post("/returns/{return_id}/confirm")
def confirm_return(return_id: str, conn=Depends(get_conn),
                   emp=Depends(require_roles("supervisor"))):
    return leave_svc.confirm_return(conn, emp, return_id)


@router.post("/coverages/{coverage_id}/actual")
def coverage_actual(coverage_id: str, body: CoverageActualIn, conn=Depends(get_conn),
                    emp=Depends(require_roles("lead", "supervisor"))):
    return leave_svc.record_coverage_actual(conn, emp, coverage_id, body.model_dump())


@router.post("/coverages/{coverage_id}/resolve")
def coverage_resolve(coverage_id: str, body: ResponsibilityResolveIn, conn=Depends(get_conn),
                     emp=Depends(require_roles("lead", "supervisor"))):
    return leave_svc.resolve_coverage_responsibility(conn, emp, coverage_id, body.model_dump())
