import { useMemo, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import {
  api, LEAVE_STATUS_LABEL, type Catalog, type LeaveRequest,
} from '../api'
import { useAuth } from '../auth'
import { ErrorBox, Loading, StatusBadge, useAsync, useToast } from '../components/common'
import { fmtDuration } from '../format'

/** 客户端预筛：同岗 + 技能有效期覆盖该段（服务端批准时仍会终判）。 */
function candidatesFor(catalog: Catalog | null, postId: string, start: number, end: number) {
  if (!catalog) return []
  return catalog.employees.filter((e) => e.role === 'employee' && (e.skills ?? []).some((s) =>
    s.post_id === postId && s.valid_from_min <= start && (s.valid_to_min == null || s.valid_to_min >= end)))
}

function ReviewCard({ leave, catalog, isSupervisor, onChanged }: {
  leave: LeaveRequest
  catalog: Catalog | null
  isSupervisor: boolean
  onChanged: () => void
}) {
  const nav = useNavigate()
  const toast = useToast()
  const { employee } = useAuth()
  const [sel, setSel] = useState<Record<string, string>>(() =>
    Object.fromEntries(leave.segments.map((s) => [s.id, candidatesFor(catalog, s.post_id, s.start_min, s.end_min)[0]?.id ?? '']))
  )
  const [note, setNote] = useState('')
  const [reason, setReason] = useState('')
  const [busy, setBusy] = useState('')
  const [error, setError] = useState<any>(null)

  async function approve() {
    setError(null); setBusy('approve')
    try {
      const coverages = leave.segments.map((s) => ({
        segment_id: s.id,
        substitute_employee_id: sel[s.id] || null,
        note: note || (sel[s.id] ? '主管核查同岗替班' : '主管明确不安排替班'),
      }))
      const d = await api<LeaveRequest>('POST', `/leave/${leave.id}/approve`, { note, coverages })
      toast(`${leave.code} 已批准：${d.coverages.length} 段替班核查落账，工资事件已投递`, 'success')
      onChanged()
    } catch (e: any) {
      setError(e)
      toast(e?.detail?.message ?? e.message ?? '批准被拦截', 'error')
    } finally { setBusy('') }
  }

  async function reject() {
    setError(null); setBusy('reject')
    try {
      await api('POST', `/leave/${leave.id}/reject`, { reason: reason || '主管驳回' })
      toast(`${leave.code} 已拒绝`, 'info')
      onChanged()
    } catch (e: any) {
      setError(e); toast(e?.detail?.message ?? e.message, 'error')
    } finally { setBusy('') }
  }

  return (
    <div className="req-card">
      <div className="flex-between wrap">
        <div className="flex gap-8 wrap">
          <b className="mono" style={{ fontSize: 15 }}>{leave.code}</b>
          <StatusBadge status={leave.status} label={LEAVE_STATUS_LABEL[leave.status] ?? leave.status_label} />
          <span className={`badge ${leave.leave_type === 'paid' ? 'badge-green' : 'badge-violet'}`}>
            {leave.leave_type === 'paid' ? '有薪假（扣额度）' : '事假（按实际扣薪）'}
          </span>
          <span className="small muted">{leave.employee?.name} · {leave.employee?.employee_no} · {leave.period_code}</span>
        </div>
        <button className="btn btn-xs btn-ghost" onClick={() => nav(`/leave/${leave.id}`)}>详情/证据链 →</button>
      </div>
      <div className="mt-8" style={{ fontWeight: 600 }}>{leave.reason || '（未填写事由）'}</div>

      <div className="mt-12">
        {leave.segments.map((s) => {
          const cands = candidatesFor(catalog, s.post_id, s.start_min, s.end_min)
          return (
            <div key={s.id} className="coverage-row">
              <div className="coverage-seg">
                <b className="mono">{s.shift_code}</b> · {s.post_name}
                <div className="small muted">{s.range_text} · {fmtDuration(s.planned_minutes)} · 来源 {s.source_key}</div>
              </div>
              <select className="input coverage-select" disabled={!isSupervisor}
                value={sel[s.id] ?? ''} onChange={(e) => setSel((m) => ({ ...m, [s.id]: e.target.value }))}>
                <option value="">— 无同岗替班（主管明确）—</option>
                {cands.map((c) => <option key={c.id} value={c.id}>{c.name}（{c.employee_no}）· 技能覆盖</option>)}
                {cands.length === 0 && <option value="" disabled>该时段无技能覆盖的候选员工</option>}
              </select>
            </div>
          )
        })}
      </div>

      {leave.leave_type === 'paid' && leave.quota && (
        <div className={`alert ${leave.quota.available_minutes >= leave.planned_minutes ? 'alert-info' : 'alert-error'} mt-12 mb-0`}>
          有薪额度：{leave.quota.period_code} 可用 {fmtDuration(leave.quota.available_minutes)} / 本单需 {fmtDuration(leave.planned_minutes)}。
          额度不足时批准会被 <b>PAID_QUOTA_EXCEEDED</b> 拦截，系统不会自动转事假，须员工本人重新选择。
        </div>
      )}

      {error && <div className="mt-12"><ErrorBox error={error} onReload={onChanged} /></div>}

      {isSupervisor ? (
        <div className="flex gap-8 mt-12 wrap">
          <input className="input" style={{ maxWidth: 260 }} placeholder="审批备注（可选）" value={note} onChange={(e) => setNote(e.target.value)} />
          <button className="btn btn-green btn-sm" disabled={busy === 'approve'} onClick={approve}>
            {busy === 'approve' ? '生效中…' : '✅ 核查替班并批准'}
          </button>
          <input className="input" style={{ maxWidth: 220 }} placeholder="拒绝原因" value={reason} onChange={(e) => setReason(e.target.value)} />
          <button className="btn btn-red btn-sm" disabled={busy === 'reject'} onClick={reject}>拒绝</button>
        </div>
      ) : (
        <div className="alert alert-warn mt-12 mb-0">当前账号 {employee?.name}（{employee?.role}）无批准权，批准/拒绝仅主管（S002 周砚）可操作；现场负责人（S003）可在详情页记录回岗与替班接岗、明确责任归属。</div>
      )}
    </div>
  )
}

export default function LeaveReviewPage() {
  const nav = useNavigate()
  const { employee } = useAuth()
  const isSupervisor = employee?.role === 'supervisor'
  const q = useAsync<{ requests: LeaveRequest[] }>(() => api('GET', '/leave'), [])
  const catQ = useAsync<Catalog>(() => api('GET', '/catalog'), [])

  const pending = useMemo(() => (q.data?.requests ?? []).filter((r) => r.status === 'submitted'), [q.data])
  const decided = useMemo(() => (q.data?.requests ?? []).filter((r) => r.status !== 'submitted'), [q.data])

  if (q.loading || catQ.loading) return <Loading />
  if (q.error || !q.data) return <ErrorBox error={q.error} onReload={q.reload} />

  return (
    <div>
      <div className="page-head">
        <div>
          <h1>请假审批 · 同岗替班核查</h1>
          <div className="sub">
            主管逐段核对<b>同岗位技能覆盖与时间冲突</b>后批准；批准在同一事务内冻结请假范围（该范围不再是员工可工作空闲）、
            扣用有薪额度并向工资端发送来源事件。额度争用由 SQLite 写锁串行化，并发批准恰好一成一败。
            {!isSupervisor && <b> 当前账号 {employee?.name}（{employee?.role}）无批准权，请用 S002 周砚登录。</b>}
          </div>
        </div>
        <div className="actions">
          <button className="btn btn-ghost btn-sm" onClick={() => nav('/payroll')}>工资锁期页 →</button>
        </div>
      </div>

      <div className="card mb-16">
        <div className="card-title"><h2>待审批（{pending.length}）</h2></div>
        {pending.length === 0 && <div className="empty">没有待审批请假单。员工在「请假申请」页提交后会出现在这里。</div>}
        {pending.map((r) => (
          <ReviewCard key={r.id} leave={r} catalog={catQ.data ?? null} isSupervisor={isSupervisor} onChanged={q.reload} />
        ))}
      </div>

      <div className="card">
        <div className="card-title"><h2>已办结（{decided.length}）</h2></div>
        <div className="table-wrap">
          <table className="tbl">
            <thead><tr><th>单号</th><th>员工</th><th>假别</th><th>状态</th><th>时长/扣项</th><th>办结时间</th><th></th></tr></thead>
            <tbody>
              {decided.map((r) => (
                <tr key={r.id} className="clickable" onClick={() => nav(`/leave/${r.id}`)}>
                  <td className="mono"><b>{r.code}</b></td>
                  <td>{r.employee?.name}</td>
                  <td>{r.leave_type === 'paid' ? '有薪假' : '事假'}</td>
                  <td><StatusBadge status={r.status} label={LEAVE_STATUS_LABEL[r.status]} /></td>
                  <td className="small nowrap">
                    {r.leave_type === 'paid' ? `额度 ${fmtDuration(r.actual_minutes || r.planned_minutes)}` : `¥${r.actual_deduct_text}${r.status === 'approved' && r.salary_candidate.provisional ? '（暂定）' : ''}`}
                  </td>
                  <td className="small nowrap">{r.decided_text ?? '—'}</td>
                  <td><button className="btn btn-xs btn-ghost">追溯</button></td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  )
}
