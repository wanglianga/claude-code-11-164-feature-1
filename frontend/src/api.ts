// 与后端 API 对应的轻量客户端与类型（字段以后端序列化为准）。

const TOKEN_KEY = 'xq_sched_token'
const EMP_KEY = 'xq_sched_employee'

export function getToken(): string | null {
  return localStorage.getItem(TOKEN_KEY)
}
export function setSession(token: string, employee: Employee) {
  localStorage.setItem(TOKEN_KEY, token)
  localStorage.setItem(EMP_KEY, JSON.stringify(employee))
}
export function clearSession() {
  localStorage.removeItem(TOKEN_KEY)
  localStorage.removeItem(EMP_KEY)
}
export function getStoredEmployee(): Employee | null {
  try {
    const raw = localStorage.getItem(EMP_KEY)
    return raw ? (JSON.parse(raw) as Employee) : null
  } catch {
    return null
  }
}

export class ApiError extends Error {
  status: number
  detail: any
  code: string
  constructor(status: number, detail: any) {
    const code = detail?.code ?? (typeof detail === 'string' ? detail : 'ERROR')
    super(detail?.message ?? `请求失败（${status}）`)
    this.status = status
    this.detail = detail
    this.code = code
  }
}

export async function api<T = any>(method: string, path: string, body?: any): Promise<T> {
  const token = getToken()
  const res = await fetch(`/api${path}`, {
    method,
    headers: {
      'Content-Type': 'application/json',
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
    },
    body: body !== undefined ? JSON.stringify(body) : undefined,
  })
  const text = await res.text()
  let data: any = null
  if (text) {
    try {
      data = JSON.parse(text)
    } catch {
      data = text
    }
  }
  if (!res.ok) {
    throw new ApiError(res.status, data?.detail ?? data)
  }
  return data as T
}

// ---------------------------------------------------------------- 类型

export type Role = 'scheduler' | 'supervisor' | 'lead' | 'employee'

export interface Employee {
  id: string
  employee_no: string
  name: string
  role: Role
  skills?: Skill[]
}

export interface Skill {
  id: string
  employee_id: string
  post_id: string
  valid_from_min: number
  valid_to_min: number | null
  valid_from_text: string
  valid_to_text: string
  note?: string
}

export interface Catalog {
  stores: { id: string; name: string; code: string; address: string; note: string }[]
  posts: { id: string; store_id: string; code: string; name: string }[]
  employees: Employee[]
  skills: Skill[]
  clock: Clock
}

export interface Clock {
  now_min: number
  now_text: string
  now_full: string
  week_index: number
  weekday: number
}

export interface CommitmentInfo {
  id: string
  status: 'confirmed' | 'invalidated'
  source: string
  confirmed_clock_min: number
  confirmed_text: string
  scope_matches: boolean
}

export interface Responsibility {
  shift_id: string
  store_name: string
  post_name: string
  assignee_id: string
  assignee_name: string
  start_min: number
  end_min: number
  range_text: string
  source: string
  source_ref?: string
  published_text: string
}

export interface Shift {
  id: string
  code: string
  store_id: string
  store_name: string
  post_id: string
  post_name: string
  assignee_id: string
  assignee_name: string
  assignee_no?: string
  start_min: number
  end_min: number
  start_text: string
  end_text: string
  range_text: string
  duration_min: number
  status: 'draft' | 'published'
  version: number
  commitment?: CommitmentInfo | null
  responsibility?: Responsibility | null
  issue_codes: string[]
  locked_by: { request_id: string; code: string; status: string }[]
}

export interface Issue {
  code: string
  severity: string
  message: string
  facts: Record<string, any>
}

export interface WeekPayload {
  week_index: number
  start_min: number
  end_min: number
  clock: Clock
  shifts: Shift[]
  issues: Issue[]
  issue_counts: Record<string, number>
  employee_minutes: Record<string, Record<string, number>>
}

export interface Consent {
  id: string
  employee_id: string
  employee_name: string
  employee_no?: string
  party_role: 'initiator' | 'counterparty'
  status: 'pending' | 'consented' | 'withdrawn' | 'stale'
  scope_hash: string
  note: string
  created_clock_min: number
  created_text: string
  decided_clock_min: number | null
  decided_text: string | null
}

export interface FrozenScope {
  employee_id: string
  employee_name: string
  role: string
  action: 'bear' | 'release'
  shift_id: string
  code: string
  post_name: string
  store_name: string
  start_min: number
  end_min: number
  range_text: string
  scope_hash: string
}

export interface TimelineEvent {
  id: string
  operation_id: string
  clock_min: number
  clock_text: string
  actor_id?: string
  actor_name: string
  type: string
  request_id?: string
  shift_id?: string
  message: string
  payload: any
}

export interface SwapRequest {
  id: string
  code: string
  kind: 'delegate' | 'swap'
  status: 'consulting' | 'approved' | 'rejected' | 'cancelled'
  title: string
  store_id: string
  requester: Employee
  replacement: Employee
  orig_shift: Shift | null
  reverse_shift: Shift | null
  frozen_scopes: FrozenScope[]
  consents: Consent[]
  lock_shift_ids: string[]
  lock_shifts: Shift[]
  current_responsibility: Responsibility[]
  timeline: TimelineEvent[]
  projected: {
    changes: Record<string, string>
    issues: Issue[]
    all_issues: Issue[]
    valid: boolean
    employee_minutes: Record<string, Record<string, number>>
  }
  scope_dirty: boolean
  created_clock_min: number
  created_text: string
  decided_clock_min: number | null
  decided_text: string | null
  now_min: number
  waiting_minutes: number | null
  operation_id: string | null
  reject_reason?: string | null
  approved_by?: string | null
}

export interface Handover {
  shift_id: string
  incoming_employee_id: string
  checked_in_clock_min: number | null
  checked_in_by: string | null
  lead_confirmed_clock_min: number | null
  confirmed_by: string | null
  status: 'checked_in' | 'completed'
}

export interface BoardEntry extends Shift {
  expected: Responsibility
  handover: Handover | null
  actual_employee: Employee | null
  site_status: 'awaiting' | 'checked_in' | 'completed'
  late_minutes: number | null
  on_duty: boolean
  ongoing_now: boolean
  checked_in_text?: string | null
  confirmed_text?: string | null
}

export interface Board {
  day_index: number
  day_start_min: number
  day_end_min: number
  day_text: string
  now: Clock
  entries: BoardEntry[]
}

export interface Dashboard {
  clock: Clock
  counts: Record<string, number>
  active_requests: SwapRequest[]
  on_duty: BoardEntry[]
  pending_handovers: BoardEntry[]
  issue_counts: Record<string, number>
}

export interface AuditEvent extends TimelineEvent {}

export const ROLE_LABEL: Record<Role, string> = {
  scheduler: '排班员',
  supervisor: '主管',
  lead: '现场负责人',
  employee: '员工',
}

export const CONSENT_LABEL: Record<string, string> = {
  pending: '待同意',
  consented: '已同意',
  withdrawn: '已撤回',
  stale: '范围变更·需重新同意',
}

export const REQUEST_STATUS_LABEL: Record<string, string> = {
  consulting: '征询中',
  approved: '已批准生效',
  rejected: '已拒绝',
  cancelled: '已关闭',
}

export const ISSUE_LABEL: Record<string, string> = {
  OVERLAP: '班次重叠',
  REST_TOO_SHORT: '休息不足10小时',
  WEEK_HOURS_EXCEEDED: '周工时超40小时',
  SKILL_MISSING: '缺岗位技能',
  SKILL_EXPIRED_MIDSHIFT: '技能班中到期',
  SKILL_NOT_YET_VALID: '技能未生效',
  BAD_INTERVAL: '时间区间非法',
}
