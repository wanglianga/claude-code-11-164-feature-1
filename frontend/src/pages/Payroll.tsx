import { useState } from 'react'
import {
  api, PAY_PERIOD_STATUS_LABEL, type BenchmarkReport, type PayPeriod, type PayPeriodSummary,
  type PayTransmission,
} from '../api'
import { useAuth } from '../auth'
import { ErrorBox, Loading, StatusBadge, useAsync, useToast } from '../components/common'
import { fmtHM, fmtMD } from '../format'

function fmtBytes(n: number | null | undefined) {
  const v = n ?? 0
  if (v >= 1024) return `${(v / 1024).toFixed(1)} KB`
  return `${v} B`
}

export default function PayrollPage() {
  const toast = useToast()
  const { employee } = useAuth()
  const role = employee?.role ?? 'employee'
  const canLock = role === 'scheduler' || role === 'supervisor'
  const canPay = role === 'supervisor'

  const listQ = useAsync<{ periods: PayPeriodSummary[] }>(() => api('GET', '/payroll/periods'), [])
  const [code, setCode] = useState<string>('')
  const selected = code || listQ.data?.periods[0]?.code || ''
  const detailQ = useAsync<PayPeriod | null>(
    () => (selected ? api('GET', `/payroll/periods/${encodeURIComponent(selected)}`) : Promise.resolve(null)),
    [selected])
  const benchQ = useAsync<{ available: boolean; report?: BenchmarkReport; message?: string }>(
    () => api('GET', '/payroll/benchmark-result'), [])
  const [busy, setBusy] = useState('')
  const [actionError, setActionError] = useState<any>(null)
  const [txQuery, setTxQuery] = useState('')
  const [txResult, setTxResult] = useState<{ st: number; data: any } | null>(null)

  async function loadLeaveShowcase() {
    setBusy('showcase')
    try {
      await api('POST', '/api/demo/leave-showcase', {})
      toast('已加载请假演示剧本（A 8h→5h→50 元 / D 有薪跨午夜 / C 待批）', 'success')
      listQ.reload()
    } catch (e: any) { toast(e?.detail?.message ?? e.message, 'error') } finally { setBusy('') }
  }

  if (role === 'employee') {
    return (
      <div>
        <div className="page-head"><div><h1>工资模拟端 · 锁期页</h1></div></div>
        <div className="card"><div className="empty">
          工资锁期 / 发薪页面向排班员（S001 林知夏）与主管（S002 周砚）。<br />
          员工可在「请假」详情查看本人假单的工资候选与扣项；请退出后用 S001 / S002（密码 demo1234）登录操作锁期。
        </div></div>
      </div>
    )
  }

  if (listQ.loading || detailQ.loading) return <Loading />
  if (listQ.error || !listQ.data) return <ErrorBox error={listQ.error} onReload={listQ.reload} />
  const periods = listQ.data.periods
  const p = detailQ.data

  async function act(path: string, key: string, ok: string, body?: any) {
    setActionError(null); setBusy(key)
    try {
      await api('POST', path, body ?? {})
      toast(ok, 'success')
      detailQ.reload(); listQ.reload()
    } catch (e: any) {
      setActionError(e)
      toast(e?.detail?.message ?? e.message ?? '操作失败', 'error')
      detailQ.reload()
    } finally { setBusy('') }
  }

  async function queryTx() {
    if (!txQuery.trim()) return
    const st = await api<any>('GET', `/payroll/transmissions/${encodeURIComponent(txQuery.trim())}`)
      .then((d) => ({ st: 200, data: d }))
      .catch((e: any) => ({ st: e.status ?? 0, data: e.detail ?? e }))
    setTxResult(st)
  }

  async function flushOutbox() {
    setBusy('flush')
    try {
      const d = await api<{ ok: boolean; sync: any }>('POST', '/leave/sync/flush', {})
      toast(`发件箱补投完成：acked ${d.sync.acked} / unknown ${d.sync.unknown} / failed ${d.sync.failed}`, d.sync.failed ? 'error' : 'success')
      detailQ.reload(); listQ.reload()
    } catch (e: any) { toast(e?.detail?.message ?? e.message, 'error') } finally { setBusy('') }
  }

  const bench = benchQ.data?.available ? benchQ.data.report : null

  return (
    <div>
      <div className="page-head">
        <div>
          <h1>本地工资模拟端 · 锁期与衔接</h1>
          <div className="sub">
            三个动作严格分离：<b>接受传输</b>（事件/全稿，传输号幂等、seq 查缺）→ <b>锁期</b>（固化工资单快照，缺号拦截）→
            <b>真正发薪</b>（工资单不可回写）。锁期/发薪后的请假更正不改动原单，按假单差额进入下一薪期。
            请假应用采用<b>带来源的正负事件</b>方式衔接；协议规范见 <code>GET /api/payroll/spec</code>。
          </div>
        </div>
        <div className="actions">
          <button className="btn btn-soft btn-sm" disabled={busy === 'flush'} onClick={flushOutbox}>
            {busy === 'flush' ? '补投中…' : '↻ 重投发件箱（重启恢复）'}
          </button>
        </div>
      </div>

      <div className="card mb-16">
        <div className="card-title"><h2>薪期</h2><span className="hint">点击切换；PW-xx 对应公司周（锚点 2026-12-07 周一）</span></div>
        <div className="table-wrap">
          <table className="tbl">
            <thead><tr><th>薪期</th><th>状态</th><th>工资单</th><th>扣项合计(分/元)</th><th>传输数</th><th>载荷字节</th><th>创建</th><th></th></tr></thead>
            <tbody>
              {periods.map((x) => (
                <tr key={x.code} className={x.code === selected ? 'row-selected' : 'clickable'} onClick={() => setCode(x.code)}>
                  <td className="mono"><b>{x.code}</b><div className="small muted">{x.label}</div></td>
                  <td><StatusBadge status={x.status === 'open' ? 'awaiting' : x.status === 'locked' ? 'checked_in' : 'completed'} label={PAY_PERIOD_STATUS_LABEL[x.status]} /></td>
                  <td>{x.slip_count}</td>
                  <td className="mono">{(x.total_deduct_fen / 100).toFixed(2)} 元</td>
                  <td>{x.transmission_count}</td>
                  <td className="mono small">{fmtBytes(x.payload_bytes_total)}</td>
                  <td className="small nowrap">{fmtMD(x.created_clock_min)} {fmtHM(x.created_clock_min)}</td>
                  <td><button className="btn btn-xs btn-ghost">{x.code === selected ? '查看中' : '打开'}</button></td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>

      {periods.length === 0 && (
        <div className="card mb-16">
          <div className="empty">
            工资模拟端还没有薪期数据（请假批准/销假事件或基准脚本到达后会自动创建 PW-xx 薪期）。
            <div className="mt-12">
              <button className="btn btn-primary btn-sm" disabled={busy === 'showcase'} onClick={loadLeaveShowcase}>
                {busy === 'showcase' ? '加载中…' : '▶ 一键加载请假演示剧本'}
              </button>
              <span className="small muted" style={{ marginLeft: 10 }}>或运行 python3 scripts/verify_leave_payroll.py</span>
            </div>
          </div>
        </div>
      )}

      {p?.gap && (
        <>
          <div className="card mb-16">
            <div className="card-title">
              <h2>{p.code} · {p.label}</h2>
              <div className="flex gap-8">
                <StatusBadge status={p.status === 'open' ? 'awaiting' : p.status === 'locked' ? 'checked_in' : 'completed'} label={p.status_text} />
                {p.status === 'open' && canLock && (
                  <button className="btn btn-amber btn-sm" disabled={busy === 'lock'} onClick={() => act(`/payroll/periods/${p.code}/lock`, 'lock', `薪期 ${p.code} 已锁期，工资单快照固化`)}>
                    {busy === 'lock' ? '锁期中…' : '🔒 锁期（查缺+快照）'}
                  </button>
                )}
                {p.status === 'locked' && canPay && (
                  <button className="btn btn-green btn-sm" disabled={busy === 'pay'} onClick={() => act(`/payroll/periods/${p.code}/pay`, 'pay', `薪期 ${p.code} 已真正发薪`)}>
                    {busy === 'pay' ? '发薪中…' : '💰 真正发薪'}
                  </button>
                )}
                {p.status === 'paid' && <span className="small muted">已于 {p.paid_text} 由 {p.paid_by} 发薪，工资单不可回写</span>}
              </div>
            </div>

            {p.gap.gaps && Object.keys(p.gap.gaps).length > 0 && (
              <div className="alert alert-error">
                <b>事件顺序缺号（锁期将被 EVENT_GAP 拦截）：</b>
                {Object.entries(p.gap.gaps).map(([emp, seqs]) => <div key={emp}>员工 {emp} 缺 seq：{seqs.join(', ')}</div>)}
                请用原传输号查询并在发件箱重试补全。
              </div>
            )}
            {actionError && <ErrorBox error={actionError} onReload={detailQ.reload} />}
            {p.locked_text && <div className="small muted mb-8">锁期时间：{p.locked_text} · 操作人 {p.locked_by}</div>}

            <div className="table-wrap">
              <table className="tbl">
                <thead><tr><th>员工</th><th>状态</th><th>事假分钟</th><th>有薪分钟</th><th>当期扣项</th><th>往期差额</th><th>合计应付</th><th>扣项明细 / 更正</th></tr></thead>
                <tbody>
                  {p.slips.map((s) => (
                    <tr key={s.id}>
                      <td className="mono">{s.employee_id}</td>
                      <td><StatusBadge status={s.status === 'candidate' ? 'pending' : s.status === 'locked' ? 'checked_in' : 'completed'} label={s.status === 'candidate' ? '候选/暂定' : s.status === 'locked' ? '已锁定' : '已发薪'} /></td>
                      <td className="mono">{s.personal_minutes}</td>
                      <td className="mono">{s.paid_minutes}</td>
                      <td className="mono">{s.deduct_text} 元</td>
                      <td className={`mono ${s.correction_fen < 0 ? 'neg' : ''}`}>{s.correction_text} 元</td>
                      <td className="mono"><b className={s.total_deduct_fen < 0 ? 'neg' : ''}>{s.total_deduct_text} 元</b></td>
                      <td style={{ minWidth: 260 }}>
                        <details>
                          <summary className="clickable small">按假单 {s.line_items.length} 项 / 更正 {s.corrections.length} 条</summary>
                          <div className="mt-8">
                            {s.line_items.map((i) => (
                              <div key={i.leave_code} className="small chain-evidence">
                                <b className="mono">{i.leave_code}</b>
                                <span className={`badge ${i.leave_type === 'paid' ? 'badge-green' : 'badge-violet'}`} style={{ margin: '0 6px' }}>{i.leave_type === 'paid' ? '有薪' : '事假'}</span>
                                {i.leave_type === 'personal' ? `${i.personal_minutes} 分钟 → ¥${i.deduct_text}${i.provisional ? '（暂定）' : '（已核）'}` : `扣额度 ${i.paid_minutes} 分钟·不扣薪`}
                                <div className="muted-3">{i.sources.map((x) => `${x.source_key}@v${x.version}=${x.minutes}`).join('；')}</div>
                              </div>
                            ))}
                            {s.corrections.map((c) => (
                              <div key={c.id} className="small chain-evidence" style={{ color: c.delta_fen < 0 ? 'var(--green)' : 'var(--red)' }}>
                                更正 {c.leave_code}：{c.delta_minutes} 分钟 / {c.delta_text} 元（{c.from_period_code}→{c.to_period_code}）
                              </div>
                            ))}
                          </div>
                        </details>
                      </td>
                    </tr>
                  ))}
                  {p.slips.length === 0 && <tr><td colSpan={8} className="empty">该薪期暂无工资单（等待请假事件/声明到达）</td></tr>}
                </tbody>
              </table>
            </div>
          </div>

          <div className="grid grid-2 mb-16">
            <div className="card" style={{ marginBottom: 0 }}>
              <div className="card-title"><h2>锁后更正 → 下期差额</h2></div>
              <div className="table-wrap">
                <table className="tbl">
                  <thead><tr><th>原期→下期</th><th>员工/假单</th><th>分钟差</th><th>金额差</th><th>说明</th></tr></thead>
                  <tbody>
                    {p.corrections.map((c) => (
                      <tr key={c.id}>
                        <td className="small nowrap mono">{c.from_period_code}→{c.to_period_code}</td>
                        <td className="small mono">{c.employee_id}<br />{c.leave_code}</td>
                        <td className="mono">{c.delta_minutes}</td>
                        <td className={`mono ${c.delta_fen < 0 ? 'neg' : ''}`}>{c.delta_text} 元</td>
                        <td className="small muted">{c.reason}</td>
                      </tr>
                    ))}
                    {p.corrections.length === 0 && <tr><td colSpan={5} className="empty">无跨期更正</td></tr>}
                  </tbody>
                </table>
              </div>
            </div>

            <div className="card" style={{ marginBottom: 0 }}>
              <div className="card-title"><h2>传输号查询（未知接收再重试）</h2></div>
              <div className="flex gap-8">
                <input className="input" placeholder="输入 transport_no，如 TX-xxxx" value={txQuery} onChange={(e) => setTxQuery(e.target.value)} />
                <button className="btn btn-ghost btn-sm" onClick={queryTx}>查询</button>
              </div>
              {txResult && (
                <div className="mt-12">
                  {txResult.st === 200 ? (
                    <div className="alert alert-success mb-0">
                      已接收：状态 <b>{txResult.data.status}</b>（mode={txResult.data.mode}，{txResult.data.event_count} 条，{txResult.data.payload_bytes} B）
                      <pre className="tx-pre">{JSON.stringify(txResult.data.receipt ?? txResult.data, null, 2).slice(0, 1200)}</pre>
                    </div>
                  ) : (
                    <div className="alert alert-error mb-0">
                      查询结果 {txResult.st}：{txResult.data?.code ?? 'TRANSPORT_UNKNOWN'} — {txResult.data?.message ?? '接收方无记录'}。
                      可在「请假详情→工资同步事件」复制原传输号，或点右上「重投发件箱」用同一传输号重试（幂等）。
                    </div>
                  )}
                </div>
              )}
              <div className="small muted mt-12">最近传输台账（本薪期 {p.transmissions.length} 笔，合计 {fmtBytes(p.payload_bytes_total)}）：</div>
              <div className="tx-list mt-8">
                {p.transmissions.slice(-12).reverse().map((t: PayTransmission) => (
                  <div key={t.transport_no} className="tx-row">
                    <span className="mono small">{t.transport_no.slice(0, 22)}…</span>
                    <span className={`badge ${t.mode === 'events' ? 'badge-blue' : 'badge-violet'}`}>{t.mode}</span>
                    <span className="small muted">{t.event_count}条 · {t.payload_bytes}B · {t.status}</span>
                  </div>
                ))}
              </div>
            </div>
          </div>
        </>
      )}

      <div className="card mt-16">
        <div className="card-title">
          <h2>载荷基准实测（同员工一期 80 段 · 20 次各改一段）</h2>
          <span className="hint">由 scripts/verify_leave_payroll.py 真实 HTTP 发送并按字节统计</span>
        </div>
        {bench ? (
          <div>
            <div className="grid grid-3">
              <div className="bench-box">
                <div className="bench-title">整期声明（所选对照方式）</div>
                <div className="bench-num">{bench.declaration.segment_records_edit_traffic} 段记录</div>
                <div className="small muted">20 次编辑 × 80 段；含初始共 {bench.declaration.segment_records_total_incl_initial} 段 / {fmtBytes(bench.declaration.payload_bytes_total)}（{bench.declaration.transmissions_total} 笔全稿）</div>
                <div className="small mono mt-8">编辑流量 {fmtBytes(bench.declaration.payload_bytes_edit_traffic)}</div>
              </div>
              <div className="bench-box highlight">
                <div className="bench-title">来源正负事件（本应用采用）</div>
                <div className="bench-num">{bench.events.events_edit_traffic} 条事件</div>
                <div className="small muted">20 次 × (撤旧+加新)；含初始 80 add 共 {bench.events.events_total_incl_initial} 条 / {fmtBytes(bench.events.payload_bytes_total)}（{bench.events.transmissions_total} 笔），每笔带 seq/event_uid/transport_no</div>
                <div className="small mono mt-8">编辑流量 {fmtBytes(bench.events.payload_bytes_edit_traffic)}</div>
              </div>
              <div className="bench-box">
                <div className="bench-title">编辑载荷字节比（事件/声明）</div>
                <div className="bench-num">{(bench.comparison.ratio_event_over_decl_edit_bytes * 100).toFixed(1)}%</div>
                <div className="small muted">两种方式最终对账一致：{bench.final_reconciled_minutes} 分钟；事件方式需持久顺序、去重与查缺（本系统已实现）。</div>
              </div>
            </div>
          </div>
        ) : (
          <div className="empty">{benchQ.data?.message ?? '基准结果未生成；运行 ./scripts/verify.sh 或 python3 scripts/verify_leave_payroll.py 后此处展示实测数据。'}</div>
        )}
      </div>
    </div>
  )
}
