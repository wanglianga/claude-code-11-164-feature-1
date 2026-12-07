import { useState } from 'react'
import { useNavigate, useParams } from 'react-router-dom'
import {
  api, OUTBOX_STATUS_LABEL, RETURN_STATUS_LABEL, type LeaveRequest, type LeaveSegment,
  type LeaveReturn, type LeaveCoverage,
} from '../api'
import { useAuth } from '../auth'
import { ErrorBox, Loading, StatusBadge, useAsync, useToast } from '../components/common'
import { fmtDuration, fmtHM } from '../format'
import { buildRange, defaultTimeForm } from '../leaveUtils'

function moneyBox(r: LeaveRequest) {
  if (r.leave_type === 'paid') {
    return (
      <div className="money-box paid">
        <div className="money-label">有薪假 · 额度扣用（不扣工资）</div>
        <div className="money-value">{fmtDuration(r.actual_minutes || r.planned_minutes)}</div>
        <div className="small muted">
          {r.quota ? `本期额度 ${fmtDuration(r.quota.granted_minutes)}，已扣用 ${fmtDuration(r.quota.consumed_minutes)}，可用 ${fmtDuration(r.quota.available_minutes)}` : '无额度记录'}
        </div>
      </div>
    )
  }
  const c = r.salary_candidate
  return (
    <div className={`money-box ${c.provisional ? 'provisional' : 'final'}`}>
      <div className="money-label">事假扣薪 · 10 元/小时 · 分钟折分半分进一</div>
      <div className="money-value">¥ {c.deduct_text}
        <span className={`badge ${c.provisional ? 'badge-amber' : 'badge-green'}`} style={{ marginLeft: 10 }}>
          {c.provisional ? '按批准时长暂定' : `按核实实际 ${fmtDuration(c.minutes)}`}
        </span>
      </div>
      <div className="small muted">{c.note}；批准候选 ¥{r.provisional_deduct_text}，核实后 ¥{r.actual_deduct_text}</div>
    </div>
  )
}

/** 员工申报提前回岗/销假表单（仅创建 claimed 记录）。 */
function ClaimForm({ leave, onDone }: { leave: LeaveRequest; onDone: () => void }) {
  const toast = useToast()
  const [segId, setSegId] = useState(leave.segments[0]?.id ?? '')
  const seg = leave.segments.find((s) => s.id === segId) ?? leave.segments[0]
  const d0 = seg ? defaultTimeForm(seg.start_min, seg.end_min) : { startHM: '09:00', endHM: '17:00', cross: false }
  const [startHM, setStartHM] = useState(d0.startHM)
  const [endHM, setEndHM] = useState(d0.endHM)
  const [cross, setCross] = useState(d0.cross)
  const [note, setNote] = useState('')
  const [busy, setBusy] = useState(false)

  function fillLast(hours: number) {
    if (!seg) return
    const end = seg.end_min
    const start = Math.max(seg.start_min, end - hours * 60)
    setStartHM(fmtHM(start)); setEndHM(fmtHM(end))
    setCross(Math.floor(end / 1440) > Math.floor(start / 1440))
  }

  async function submit() {
    if (!seg) return
    const range = buildRange(seg.start_min, startHM, endHM, cross)
    if (range.end_min <= range.start_min) { toast('返回区间非法', 'error'); return }
    setBusy(true)
    try {
      await api('POST', `/leave/${leave.id}/returns`, {
        segment_id: seg.id, start_min: range.start_min, end_min: range.end_min, note,
      })
      toast('回岗申报已提交：需现场负责人记录、经理确认后销假才生效', 'success')
      onDone()
    } catch (e: any) {
      toast(e?.detail?.message ?? e.message ?? '申报失败', 'error')
    } finally { setBusy(false) }
  }

  return (
    <div className="claim-form">
      <div className="small" style={{ fontWeight: 700, marginBottom: 8 }}>登记实际回岗（申报不等于已工作）</div>
      {leave.segments.length > 1 && (
        <div className="field"><label>销假段（跨班分别记录）</label>
          <select className="input" value={segId} onChange={(e) => setSegId(e.target.value)}>
            {leave.segments.map((s) => <option key={s.id} value={s.id}>{s.shift_code} · {s.range_text}（{fmtDuration(s.planned_minutes)}）</option>)}
          </select>
        </div>
      )}
      <div className="form-row-3">
        <div className="field"><label>返回开始</label><input className="input" type="time" value={startHM} onChange={(e) => setStartHM(e.target.value)} /></div>
        <div className="field"><label>返回结束（段末）</label><input className="input" type="time" value={endHM} onChange={(e) => setEndHM(e.target.value)} /></div>
        <div className="field"><label>跨午夜</label><div className="flex" style={{ height: 38 }}>
          <label className="small flex" style={{ gap: 6 }}><input type="checkbox" checked={cross} onChange={(e) => setCross(e.target.checked)} /> 结束在次日</label>
          <button type="button" className="btn btn-xs btn-ghost" onClick={() => fillLast(3)}>末3小时</button>
        </div></div>
      </div>
      <div className="field"><label>说明</label><input className="input" value={note} onChange={(e) => setNote(e.target.value)} placeholder="例如：事情提前办完，14:00 回店" /></div>
      <button className="btn btn-primary btn-sm" disabled={busy} onClick={submit}>{busy ? '提交中…' : '提交回岗申报'}</button>
    </div>
  )
}

function ReturnChain({ ret, leave, onDone, canSite, canConfirm, busyId, setBusyId }: {
  ret: LeaveReturn
  leave: LeaveRequest
  onDone: () => void
  canSite: boolean
  canConfirm: boolean
  busyId: string
  setBusyId: (s: string) => void
}) {
  const toast = useToast()
  async function siteRecord() {
    setBusyId(ret.id)
    try {
      await api('POST', `/leave/returns/${ret.id}/site-record`, { note: '现场负责人核对到岗记录' })
      toast(`现场已记录 ${ret.code} 实际回岗，待经理确认`, 'success'); onDone()
    } catch (e: any) { toast(e?.detail?.message ?? e.message, 'error') } finally { setBusyId('') }
  }
  async function confirm() {
    setBusyId(ret.id)
    try {
      const d = await api<LeaveRequest>('POST', `/leave/returns/${ret.id}/confirm`, {})
      toast(`${ret.code} 销假生效：实际 ${fmtDuration(d.actual_minutes)}，扣项 ${d.actual_deduct_text} 元`, 'success')
      onDone()
    } catch (e: any) { toast(e?.detail?.message ?? e.message, 'error') } finally { setBusyId('') }
  }
  const step = ret.status === 'claimed' ? 0 : ret.status === 'site_recorded' ? 1 : ret.status === 'confirmed' ? 2 : -1
  return (
    <div className="chain-item">
      <div className="flex-between wrap">
        <div className="flex gap-8 wrap">
          <b className="mono">{ret.code}</b>
          <StatusBadge status={ret.status} label={RETURN_STATUS_LABEL[ret.status] ?? ret.status_label} />
          <span className="small muted">{ret.range_text} · {fmtDuration(ret.minutes)}</span>
        </div>
        <div className="flex gap-8">
          {canSite && ret.status === 'claimed' && (
            <button className="btn btn-amber btn-xs" disabled={busyId === ret.id} onClick={siteRecord}>现场记录回岗</button>
          )}
          {canConfirm && ret.status === 'site_recorded' && (
            <button className="btn btn-green btn-xs" disabled={busyId === ret.id} onClick={confirm}>经理确认销假</button>
          )}
        </div>
      </div>
      <div className="stepper mt-8">
        {['员工申报', '现场记录', '经理确认生效'].map((t, i) => (
          <div key={t} className={`step ${i <= step ? 'done' : ''} ${i === step ? 'current' : ''}`}>
            <span className="dot">{i < step || ret.status === 'confirmed' ? '✓' : i + 1}</span>{t}
          </div>
        ))}
      </div>
      <div className="small muted mt-8 chain-evidence">
        申报 {ret.claimed_text}{ret.claim_note ? `（${ret.claim_note}）` : ''}
        {ret.site_record_text ? ` ｜ 现场记录 ${ret.site_record_text} · ${ret.site_record_by ?? ''}${ret.site_note ? `（${ret.site_note}）` : ''}` : ''}
        {ret.confirmed_text ? ` ｜ 经理确认 ${ret.confirmed_text} · ${ret.confirmed_by ?? ''}` : ''}
      </div>
    </div>
  )
}

function CoveragePanel({ cov, seg, leave, onDone, canAct }: {
  cov: LeaveCoverage
  seg: LeaveSegment | undefined
  leave: LeaveRequest
  onDone: () => void
  canAct: boolean
}) {
  const toast = useToast()
  const [actHM, setActHM] = useState(seg ? defaultTimeForm(seg.start_min, seg.end_min).startHM : '09:00')
  const [actEndHM, setActEndHM] = useState(seg ? fmtHM(seg.start_min + 180) : '12:00')
  const [actCross, setActCross] = useState(false)
  const [resStartHM, setResStartHM] = useState(seg ? defaultTimeForm(seg.start_min, seg.end_min).startHM : '09:00')
  const [resEndHM, setResEndHM] = useState(seg ? defaultTimeForm(seg.start_min, seg.end_min).endHM : '17:00')
  const [resCross, setResCross] = useState(seg ? defaultTimeForm(seg.start_min, seg.end_min).cross : false)
  const [owner, setOwner] = useState(cov.substitute_employee_id ?? '')
  const [note, setNote] = useState('')
  const [busy, setBusy] = useState('')

  async function post(path: string, body: any, key: string, ok: string) {
    setBusy(key)
    try { await api('POST', path, body); toast(ok, 'success'); setNote(''); onDone() }
    catch (e: any) { toast(e?.detail?.message ?? e.message, 'error') } finally { setBusy('') }
  }

  return (
    <div className="chain-item">
      <div className="flex-between wrap">
        <div className="flex gap-8 wrap">
          <b>同岗替班 · {cov.post_name}</b>
          <StatusBadge status={cov.status === 'none' ? 'gray' : cov.status === 'resolved' ? 'confirmed' : cov.status === 'full_actual' ? 'completed' : cov.status === 'partial_actual' ? 'checked_in' : 'pending'} label={cov.status_label} />
          <span className="small muted">计划 {fmtDuration(cov.planned_minutes)} · 已实际接岗 {fmtDuration(cov.actual_minutes)}</span>
        </div>
      </div>
      <div className="small mt-8">
        {cov.substitute ? <>替班人：<b>{cov.substitute.name}</b>（{cov.substitute.employee_no}）{cov.note ? ` · ${cov.note}` : ''}</> : <>主管明确本段<b>不安排替班</b>：{cov.note}</>}
      </div>
      {cov.actuals.length > 0 && (
        <div className="mt-8">
          {cov.actuals.map((a) => (
            <div key={a.id} className="small chain-evidence">🔹 实际接岗 {a.range_text} · {fmtDuration(a.minutes)}{a.note ? `（${a.note}）` : ''}</div>
          ))}
        </div>
      )}
      {cov.decisions.length > 0 && (
        <div className="mt-8">
          {cov.decisions.map((d) => (
            <div key={d.id} className="alert alert-info mb-0 mt-8" style={{ padding: '8px 12px' }}>
              <b>责任归属决定</b>：{d.range_text} 由 <b>{d.owner_name}</b> 负责；现场主管 {d.decision_by_name} 于 {d.clock_text} 确认。{d.note}
            </div>
          ))}
        </div>
      )}
      {canAct && cov.substitute && seg && (
        <div className="mt-12 coverage-actions">
          <div className="small" style={{ fontWeight: 700 }}>现场记录替班实际接岗</div>
          <div className="form-row-3 mt-8">
            <div className="field" style={{ marginBottom: 8 }}><label>开始</label><input className="input" type="time" value={actHM} onChange={(e) => setActHM(e.target.value)} /></div>
            <div className="field" style={{ marginBottom: 8 }}><label>结束</label><input className="input" type="time" value={actEndHM} onChange={(e) => setActEndHM(e.target.value)} /></div>
            <div className="field" style={{ marginBottom: 8 }}><label>跨午夜</label><label className="small flex" style={{ height: 38, gap: 6 }}><input type="checkbox" checked={actCross} onChange={(e) => setActCross(e.target.checked)} /> 次日</label></div>
          </div>
          <button className="btn btn-amber btn-xs" disabled={busy === 'act'}
            onClick={() => { const r = buildRange(seg.start_min, actHM, actEndHM, actCross); post(`/leave/coverages/${cov.id}/actual`, { start_min: r.start_min, end_min: r.end_min }, 'act', '替班实际接岗已记录') }}>
            记录接岗时长
          </button>

          <div className="small mt-16" style={{ fontWeight: 700 }}>原人提前回岗后，明确剩余范围后续由谁负责（不会自动踢掉替班责任）</div>
          <div className="form-row-3 mt-8">
            <div className="field" style={{ marginBottom: 8 }}><label>责任范围开始</label><input className="input" type="time" value={resStartHM} onChange={(e) => setResStartHM(e.target.value)} /></div>
            <div className="field" style={{ marginBottom: 8 }}><label>责任范围结束</label><input className="input" type="time" value={resEndHM} onChange={(e) => setResEndHM(e.target.value)} /></div>
            <div className="field" style={{ marginBottom: 8 }}><label>跨午夜</label><label className="small flex" style={{ height: 38, gap: 6 }}><input type="checkbox" checked={resCross} onChange={(e) => setResCross(e.target.checked)} /> 次日</label></div>
          </div>
          <div className="flex gap-8 wrap">
            <select className="input" style={{ maxWidth: 260 }} value={owner} onChange={(e) => setOwner(e.target.value)}>
              <option value="">选择后续责任人…</option>
              <option value={leave.employee_id}>{leave.employee?.name ?? '原请假人'}（原人）</option>
              <option value={cov.substitute_employee_id ?? ''}>{cov.substitute?.name ?? '替班人'}（替班者）</option>
            </select>
            <input className="input" style={{ maxWidth: 260 }} placeholder="主管说明" value={note} onChange={(e) => setNote(e.target.value)} />
            <button className="btn btn-primary btn-xs" disabled={busy === 'res' || !owner}
              onClick={() => { const r = buildRange(seg.start_min, resStartHM, resEndHM, resCross); post(`/leave/coverages/${cov.id}/resolve`, { range_start_min: r.start_min, range_end_min: r.end_min, owner_employee_id: owner, note }, 'res', '剩余责任归属已由现场主管明确') }}>
              落责任决定
            </button>
          </div>
        </div>
      )}
    </div>
  )
}

export default function LeaveDetailPage() {
  const { id = '' } = useParams()
  const nav = useNavigate()
  const { employee } = useAuth()
  const q = useAsync<LeaveRequest>(() => api('GET', `/leave/${id}`), [id])
  const [busyId, setBusyId] = useState('')
  const [showSync, setShowSync] = useState(false)

  if (q.loading) return <Loading />
  if (q.error || !q.data) return <ErrorBox error={q.error} onReload={q.reload} />
  const r = q.data
  const isOwner = employee?.id === r.employee_id
  const isSupervisor = employee?.role === 'supervisor'
  const isLeadStaff = employee?.role === 'lead' || employee?.role === 'supervisor'
  const canClaim = isOwner && r.status === 'approved'
  const segById = new Map(r.segments.map((s) => [s.id, s]))

  return (
    <div>
      <div className="page-head">
        <div>
          <div className="flex gap-8 wrap">
            <button className="btn btn-xs btn-ghost" onClick={() => nav('/leave')}>← 请假列表</button>
            <h1 style={{ fontSize: 20 }}>{r.code} · {r.leave_type_label}</h1>
            <StatusBadge status={r.status} label={r.status_label} />
            <span className="badge badge-blue">{r.period_code}</span>
          </div>
          <div className="sub mt-8">
            {r.employee?.name}（{r.employee?.employee_no}） · 提交于 {r.created_text}
            {r.approver_name ? ` · ${r.approver_name} 批准于 ${r.decided_text}` : ''}
            {r.reject_reason ? ` · 拒绝原因：${r.reject_reason}` : ''}
          </div>
        </div>
        <div className="actions">
          {isSupervisor && r.status === 'submitted' && (
            <button className="btn btn-green" onClick={() => nav('/leave-review')}>前往审批页处理 →</button>
          )}
        </div>
      </div>

      <div className="grid grid-3 mb-16">
        <div className="card" style={{ marginBottom: 0 }}>
          <div className="card-title"><h3>时间口径</h3></div>
          <div className="kv"><span>批准时长</span><b>{r.planned_text}（{r.planned_minutes} 分钟）</b></div>
          <div className="kv"><span>已确认返回</span><b>{fmtDuration(r.returned_minutes)}</b></div>
          <div className="kv"><span>核实实际请假</span><b>{r.status === 'approved' ? r.actual_text : '—'}</b></div>
        </div>
        <div style={{ gridColumn: 'span 2' }}>{moneyBox(r)}</div>
      </div>

      <div className="card mb-16">
        <div className="card-title"><h2>请假段（已发布班次内求交 · 跨班分别记录）</h2><span className="hint">来源键即工资事件 source_key</span></div>
        <div className="table-wrap">
          <table className="tbl">
            <thead><tr><th>#</th><th>班次</th><th>岗位</th><th>区间（公司墙钟）</th><th>批准</th><th>当前有效</th><th>已返回</th><th>版本</th><th>来源键</th></tr></thead>
            <tbody>
              {r.segments.map((s) => (
                <tr key={s.id}>
                  <td>{s.segment_no}</td>
                  <td className="mono"><b>{s.shift_code}</b></td>
                  <td>{s.post_name}</td>
                  <td className="small nowrap">{s.range_text}</td>
                  <td className="nowrap">{fmtDuration(s.planned_minutes)}</td>
                  <td className="nowrap"><b>{fmtDuration(s.effective_minutes)}</b></td>
                  <td className="nowrap">{fmtDuration(s.returned_minutes)}</td>
                  <td className="mono">v{s.version}</td>
                  <td className="mono small muted">{s.source_key}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>

      <div className="card mb-16">
        <div className="card-title"><h2>销假与实际回岗（申报 → 现场记录 → 经理确认）</h2>
          <span className="hint">只有经理确认才恢复分钟/额度；员工点撤回不证明已工作</span>
        </div>
        {r.returns.length === 0 && <div className="empty">暂无销假/回岗记录。提前回岗请在下方申报。</div>}
        <div className="chain-list">
          {r.returns.map((ret) => (
            <ReturnChain key={ret.id} ret={ret} leave={r} onDone={q.reload} canSite={isLeadStaff}
              canConfirm={isSupervisor} busyId={busyId} setBusyId={setBusyId} />
          ))}
        </div>
        {canClaim && <div className="mt-16"><ClaimForm leave={r} onDone={q.reload} /></div>}
      </div>

      <div className="card mb-16">
        <div className="card-title"><h2>同岗替班核查与现场责任</h2>
          <span className="hint">主管批准前逐段核查技能与时间冲突；替班实际接岗与剩余责任决定留痕</span>
        </div>
        {r.coverages.length === 0 && <div className="empty">该单尚未批准，暂无替班安排（主管在审批页逐段核查）。</div>}
        <div className="chain-list">
          {r.coverages.map((c) => (
            <CoveragePanel key={c.id} cov={c} seg={segById.get(c.segment_id)} leave={r}
              onDone={q.reload} canAct={isLeadStaff} />
          ))}
        </div>
      </div>

      <div className="card mb-16">
        <div className="card-title">
          <h2>工资同步事件（带来源正负事件 · 持久顺序/去重/可重试）</h2>
          <button className="btn btn-xs btn-ghost" onClick={() => setShowSync((v) => !v)}>{showSync ? '收起' : '展开发件箱'}</button>
        </div>
        <div className="small muted mb-8">每次批准发 add（批准时长·暂定）；每次销假确认发 revoke 旧版本 + add 新版本（核实实际）。传输号幂等、seq 查缺；丢失可凭传输号查询后同号重试。</div>
        <div className="table-wrap">
          <table className="tbl">
            <thead><tr><th>seq</th><th>类型</th><th>来源段</th><th>版本</th><th>分钟</th><th>暂定</th><th>状态</th><th>字节</th><th>尝试</th></tr></thead>
            <tbody>
              {r.sync_events.map((e) => (
                <tr key={e.transport_no}>
                  <td className="mono">{e.seq}</td>
                  <td><span className={`badge ${e.event_kind === 'add' ? 'badge-blue' : 'badge-red'}`}>{e.event_kind === 'add' ? 'add 加新' : 'revoke 撤旧'}</span></td>
                  <td className="mono small">{e.source_key}</td>
                  <td className="mono">v{e.version}</td>
                  <td className="mono">{e.minutes}</td>
                  <td>{e.provisional ? '是' : '否'}</td>
                  <td><span className={`badge outbox-${e.status}`}>{OUTBOX_STATUS_LABEL[e.status] ?? e.status}</span>{e.last_error && <div className="small" style={{ color: 'var(--red)' }}>{e.last_error.slice(0, 80)}</div>}</td>
                  <td className="mono small">{e.payload_bytes}</td>
                  <td>{e.attempts}</td>
                </tr>
              ))}
              {r.sync_events.length === 0 && <tr><td colSpan={9} className="empty">批准后才产生工资事件</td></tr>}
            </tbody>
          </table>
        </div>
        {showSync && (
          <div className="mt-12">
            <div className="small muted">传输号：{r.sync_events.map((e) => e.transport_no).join('，') || '—'}</div>
          </div>
        )}
      </div>

      <div className="card">
        <div className="card-title"><h2>办理时间线（审计证据链）</h2></div>
        <div className="timeline">
          {r.timeline.map((e) => (
            <div key={e.id} className="timeline-item">
              <div className="timeline-dot" />
              <div>
                <div className="small muted mono">{e.clock_text} · {e.actor_name} · <span className="icode">[{e.type}]</span></div>
                <div>{e.message}</div>
              </div>
            </div>
          ))}
          {r.timeline.length === 0 && <div className="empty">暂无事件</div>}
        </div>
      </div>
    </div>
  )
}
