"""请求体模型。"""
from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, Field


class LoginIn(BaseModel):
    employee_no: str
    password: str


class ClockAdvanceIn(BaseModel):
    minutes: Optional[int] = None
    hours: Optional[float] = None
    days: Optional[float] = None


class ClockSetIn(BaseModel):
    now_min: int = Field(ge=0, le=100_000)


class ShiftCreateIn(BaseModel):
    store_id: Optional[str] = None
    post_id: str
    assignee_id: str
    start_min: int = Field(ge=0, le=100_000)
    end_min: int = Field(ge=0, le=100_000)


class ShiftUpdateIn(BaseModel):
    post_id: Optional[str] = None
    assignee_id: Optional[str] = None
    start_min: Optional[int] = Field(default=None, ge=0, le=100_000)
    end_min: Optional[int] = Field(default=None, ge=0, le=100_000)


class PublishIn(BaseModel):
    shift_ids: list[str] = Field(default_factory=list)
    week_index: Optional[int] = None


class ConfirmIn(BaseModel):
    note: str = ""


class SkillIn(BaseModel):
    employee_id: str
    post_id: str
    valid_from_min: int = Field(ge=0, le=100_000)
    valid_to_min: Optional[int] = Field(default=None, ge=0, le=100_000)
    note: str = ""


class SkillUpdateIn(BaseModel):
    valid_from_min: Optional[int] = Field(default=None, ge=0, le=100_000)
    valid_to_min: Optional[int] = Field(default=None, ge=0, le=100_000)
    note: Optional[str] = None


class SwapCreateIn(BaseModel):
    kind: Literal["delegate", "swap"]
    orig_shift_id: str
    replacement_employee_id: str
    reverse_shift_id: Optional[str] = None
    requester_id: Optional[str] = None


class ConsentIn(BaseModel):
    decision: Literal["consent", "withdraw"]
    note: str = ""


class ReasonIn(BaseModel):
    reason: str = ""
    note: str = ""


class CheckinIn(BaseModel):
    shift_id: str


class DayQuery(BaseModel):
    day: Optional[int] = None


# ---------------------------------------------------------------- 请假 / 工资

class LeaveRangeIn(BaseModel):
    start_min: int = Field(ge=0, le=200_000)
    end_min: int = Field(ge=0, le=200_000)


class LeaveCreateIn(BaseModel):
    leave_type: Literal["personal", "paid"]
    ranges: list[LeaveRangeIn] = Field(min_length=1)
    reason: str = ""
    employee_id: Optional[str] = None


class LeaveReselectIn(BaseModel):
    leave_type: Literal["personal", "paid"]
    ranges: list[LeaveRangeIn] = Field(min_length=1)
    reason: Optional[str] = None


class CoverageIn(BaseModel):
    segment_id: str
    substitute_employee_id: Optional[str] = None
    note: str = ""


class LeaveApproveIn(BaseModel):
    note: str = ""
    coverages: list[CoverageIn] = Field(default_factory=list)


class ReturnClaimIn(BaseModel):
    segment_id: Optional[str] = None
    start_min: int = Field(ge=0, le=200_000)
    end_min: int = Field(ge=0, le=200_000)
    note: str = ""


class SiteRecordIn(BaseModel):
    note: str = ""
    start_min: Optional[int] = Field(default=None, ge=0, le=200_000)
    end_min: Optional[int] = Field(default=None, ge=0, le=200_000)


class CoverageActualIn(BaseModel):
    start_min: int = Field(ge=0, le=200_000)
    end_min: int = Field(ge=0, le=200_000)
    note: str = ""


class ResponsibilityResolveIn(BaseModel):
    range_start_min: int = Field(ge=0, le=200_000)
    range_end_min: int = Field(ge=0, le=200_000)
    owner_employee_id: str
    note: str = ""


class QuotaIn(BaseModel):
    employee_id: str
    period_code: str
    granted_minutes: int = Field(ge=0, le=200_000)


class PeriodCreateIn(BaseModel):
    code: str = Field(min_length=1, max_length=40)
    label: str = ""
    start_min: Optional[int] = Field(default=None, ge=0, le=200_000)
    end_min: Optional[int] = Field(default=None, ge=0, le=200_000)


class LockIn(BaseModel):
    force: bool = False


class FaultIn(BaseModel):
    match: dict = Field(default_factory=dict)
