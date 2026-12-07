import { useMemo, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import {
  api, LEAVE_STATUS_LABEL, type LeaveRequest, type LeaveShiftOption, type LeaveShiftOptions,
} from '../api'
import { useAuth } from '../auth'
import { ErrorBox, Loading, StatusBadge, useAsync, useToast } from '../components/common'
import { fmtDuration } from '../format'
import { buildRange, defaultTimeForm } from '../leaveUtils'

interface RangeRow {
  shiftId: string
  startHM: string
  endHM: string
  cross: boolean
}

function newRow(shift: LeaveShiftOption | undefined): RangeRow {
  if (!shift) return { shiftId: '', startHM: '09:00', endHM: '17:00', cross: false }
  const d = defaultTimeForm(shift.start_min, shift.end_min)
  return { shiftId: shift.id, ...d }
}

export default function LeavePage() {
  const nav = useNavigate()
  const toast = useToast()
  const { employee } = useAuth()
  const isEmployee = employee?.role === 'employee'
  const q = useAsync<{ requests: LeaveRequest[] }>(() => api('GET', '/leave'), [])
  const optsQ = useAsync<LeaveShiftOptions>(() => api('GET', '/leave/mine-shifts'), [])

  const [leaveType, setLeaveType] = useState<'personal' | 'paid'>('personal')
  const [reason, setReason] = useState('')
  const [rows, setRows] = useState<RangeRow[]>([newRow(undefined)])
  const [submitting, setSubmitting] = useState(false)
  const [formError, setFormError] = useState('')

  const shifts = optsQ.data?.shifts ?? []
  const quotaList = optsQ.data?.quota?.quotas ?? []

  const shiftById = useMemo(() => new Map(shifts.map((s) => [s.id, s])), [shifts])

  function setRow(i: number, patch: Partial<RangeRow>) {
    setRows((rs) => rs.map((r, idx) => (idx === i ? { ...r, ...patch } : r)))
  }

  function pickShift(i: number, shiftId: string) {
    const sh = shiftById.get(shiftId)
    setRows((rs) => rs.map((r, idx) => (idx === i ? (sh ? newRow(sh) : { ...r, shiftId }) : r)))
  }

  async function submit() {
    setFormError('')
    if (!isEmployee) {
      setFormError('请假申请以员工本人名义提交；管理视角请使用「请假审批」页。')
      return
    }
    const ranges: { start_min: number; end_min: number }[] = []
    for (const r of rows) {
      const sh = shiftById.get(r.shiftId)
      if (!sh) { setFormError('请为每一行选择已发布班次'); return }
      const range = buildRange(sh.start_min, r.startHM, r.endHM, r.cross)
      if (range.end_min <= range.start_min) {
        setFormError(`班次 ${sh.code} 的时间范围非法（结束必须晚于开始；跨午夜请勾选次日）`)
        return
      }
      ranges.push(range)
    }
    setSubmitting(true)
    try {
      const lv = await api<LeaveRequest>('POST', '/leave', {
        leave_type: leaveType, reason, ranges,
      })
      toast(`${lv.code} 已提交（${lv.status_label}），共 ${fmtDuration(lv.planned_minutes)}；等待主管同岗替班核查`, 'success')
      setReason('')
      setRows([newRow(shifts[0])])
      q.reload()
      nav(`/leave/${lv.id}`)
    } catch (e: any) {
      setFormError(e?.detail?.message ?? e.message ?? '提交失败')
      toast(e?.detail?.message ?? '请假提交失败', 'error')
    } finally {
      setSubmitting(false)
    }
  }

  if (q.loading || optsQ.loading) return <Loading />
  if (q.error || !q.data) return <ErrorBox error={q.error} onReload={q.reload} />

  return (
    <div>
      <div className="page-head">
        <div>
          <h1>请假与销假</h1>
          <div className="sub">
            在<b>本人已发布班次</b>内选择请假分钟范围：服务端按班次求交，<b>休息空档与班外时间不扣</b>，
            跨班分别记录、跨午夜保留连续坐标。事假按核实实际分钟 10 元/小时折算到分（半分进一）；
            有薪假直接扣给定分钟额度、不扣工资，额度不足须本人重新选择，不会自动转事假。
          </div>
        </div>
        <div className="actions">
          {employee && <span className="badge badge-blue">{employee.name} · {employee.employee_no}</span>}
        </div>
      </div>

      {isEmployee && (
        <div className="grid grid-3 mb-16">
          {quotaList.map((q) => (
            <div className="card" key={q.id} style={{ marginBottom: 0 }}>
              <div className="card-title"><h3>有薪假额度 · {q.period_code}</h3><StatusBadge status="confirmed" label="按周期给定" /></div>
              <div className="flex-between">
                <div>
                  <div className="mono" style={{ fontSize: 26, fontWeight: 800, color: 'var(--brand-dark)' }}>{fmtDuration(q.available_minutes)}</div>
                  <div className="small muted">可用 / 共 {fmtDuration(q.granted_minutes)}，已扣用 {fmtDuration(q.consumed_minutes)}</div>
                </div>
              </div>
            </div>
          ))}
          {quotaList.length === 0 && (
            <div className="card" style={{ marginBottom: 0 }}><div className="small muted">当前没有有薪假额度记录（请联系排班员/主管登记）；事假无额度、按实际扣薪。</div></div>
          )}
        </div>
      )}

      {isEmployee && (
        <div className="card mb-16">
          <div className="card-title">
            <h2>申请请假</h2>
            <span className="hint">范围必须落在已发布班次内；提交后由主管逐段核查同岗替班再批准</span>
          </div>
          <div className="grid grid-2">
            <div className="field">
              <label>假别（两类均必做，规则不同）</label>
              <div className="flex gap-8">
                <button type="button" className={`btn btn-sm ${leaveType === 'personal' ? 'btn-primary' : 'btn-ghost'}`} onClick={() => setLeaveType('personal')}>
                  事假 · 无额度·按实际扣薪
                </button>
                <button type="button" className={`btn btn-sm ${leaveType === 'paid' ? 'btn-green' : 'btn-ghost'}`} onClick={() => setLeaveType('paid')}>
                  有薪假 · 扣分钟额度·不扣薪
                </button>
              </div>
            </div>
            <div className="field">
              <label>事由</label>
              <input className="input" value={reason} onChange={(e) => setReason(e.target.value)} placeholder="例如：家中有事 / 有薪休假" />
            </div>
          </div>

          {rows.map((r, i) => {
            const sh = shiftById.get(r.shiftId)
            return (
              <div key={i} className="req-card" style={{ marginBottom: 10 }}>
                <div className="flex-between wrap">
                  <b className="small">范围 {i + 1}</b>
                  {rows.length > 1 && <button className="btn btn-xs btn-ghost" onClick={() => setRows((rs) => rs.filter((_, idx) => idx !== i))}>删除此行</button>}
                </div>
                <div className="grid grid-3 mt-8">
                  <div className="field" style={{ marginBottom: 8 }}>
                    <label>已发布班次（同员工）</label>
                    <select className="input" value={r.shiftId} onChange={(e) => pickShift(i, e.target.value)}>
                      <option value="">请选择班次…</option>
                      {shifts.map((s) => (
                        <option key={s.id} value={s.id}>{s.code} · {s.post_name} · {s.range_text}</option>
                      ))}
                    </select>
                  </div>
                  <div className="field" style={{ marginBottom: 8 }}>
                    <label>开始（公司墙钟）</label>
                    <input className="input" type="time" value={r.startHM} onChange={(e) => setRow(i, { startHM: e.target.value })} />
                  </div>
                  <div className="field" style={{ marginBottom: 8 }}>
                    <label>结束（公司墙钟）</label>
                    <div className="flex gap-8">
                      <input className="input" type="time" value={r.endHM} onChange={(e) => setRow(i, { endHM: e.target.value })} />
                      <label className="small flex" style={{ whiteSpace: 'nowrap', gap: 4 }}>
                        <input type="checkbox" checked={r.cross} onChange={(e) => setRow(i, { cross: e.target.checked })} /> 次日
                      </label>
                    </div>
                  </div>
                </div>
                {sh && (
                  <div className="small muted">
                    班次 {sh.code} 区间 {sh.range_text}（{fmtDuration(sh.duration_min)}）；
                    本次将按班次求交，仅计班次内分钟。
                    {sh.leave_segments.length > 0 && (
                      <span style={{ color: 'var(--amber)' }}> 该班已有请假段：{sh.leave_segments.map((s) => `${s.leave_code}(${s.leave_status})`).join('、')}，重叠会被拒绝。</span>
                    )}
                  </div>
                )}
              </div>
            )
          })}
          <div className="flex gap-8 mt-8">
            <button className="btn btn-soft btn-sm" onClick={() => setRows((rs) => [...rs, newRow(shifts[0])])}>＋ 添加一个跨班范围</button>
            <button className="btn btn-primary" disabled={submitting} onClick={submit}>{submitting ? '提交中…' : '提交请假申请'}</button>
          </div>
          {formError && <div className="alert alert-error mt-12 mb-0">{formError}</div>}
          <div className="small muted mt-12">
            提示：原请 8 小时后提前 3 小时回岗，不要删除请假单（删除会抹掉已休事实）；请在详情页走「申报回岗 → 现场记录 → 经理确认」销假链，最终只扣实际 5 小时。
          </div>
        </div>
      )}

      <div className="card">
        <div className="card-title">
          <h2>{isEmployee ? '我的请假单' : '全部请假单'}</h2>
          <span className="hint">点击单号进入详情：销假证据、替班核查、假额与工资事件均可追溯</span>
        </div>
        <div className="table-wrap">
          <table className="tbl">
            <thead>
              <tr><th>单号</th><th>员工</th><th>假别</th><th>状态</th><th>薪资期</th><th>批准时长</th><th>核实实际</th><th>工资候选/扣项</th><th>提交时间</th><th></th></tr>
            </thead>
            <tbody>
              {q.data.requests.map((r) => (
                <tr key={r.id} className="clickable" onClick={() => nav(`/leave/${r.id}`)}>
                  <td className="mono"><b>{r.code}</b></td>
                  <td>{r.employee?.name ?? r.employee_id}</td>
                  <td><span className={`badge ${r.leave_type === 'paid' ? 'badge-green' : 'badge-violet'}`}>{r.leave_type === 'paid' ? '有薪假' : '事假'}</span></td>
                  <td><StatusBadge status={r.status} label={LEAVE_STATUS_LABEL[r.status] ?? r.status_label} /></td>
                  <td className="mono small">{r.period_code}</td>
                  <td className="nowrap">{r.planned_text}</td>
                  <td className="nowrap">{r.status === 'approved' ? r.actual_text : '—'}</td>
                  <td className="nowrap mono">
                    {r.leave_type === 'paid'
                      ? <span className="muted">扣额度 {fmtDuration(r.actual_minutes || r.planned_minutes)}</span>
                      : <span title={r.salary_candidate.note}>{r.salary_candidate.deduct_text} 元{r.salary_candidate.provisional ? '（暂定）' : '（已核）'}</span>}
                  </td>
                  <td className="small nowrap">{r.created_text}</td>
                  <td><button className="btn btn-xs btn-ghost" onClick={(e) => { e.stopPropagation(); nav(`/leave/${r.id}`) }}>详情</button></td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        {q.data.requests.length === 0 && <div className="empty">还没有请假单{isEmployee ? '，使用上方表单发起第一笔请假' : ''}</div>}
      </div>
    </div>
  )
}
