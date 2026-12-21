import { useEffect, useState } from 'react'
import { Link, useParams } from 'react-router-dom'
import { api } from '../../api'
import { useAuth } from '../../auth'
import { Badge, Card, DefinitionList, Due, ErrorBox, Field, Loading, NotYet, PassFail, RiskBadge, StatusBadge, useApi } from '../../components'
import { DOC_LABELS, RULE_LABELS, date, dateTime, inr, nice, ruleDetail, today, versionTexts } from '../../format'
import { Assignment, Disputes, Duplicates } from './CaseWork'
import { Clause } from './Clause'
import { DocumentFields, EarlierVersions } from './Evidence'

const RULE_ORDER = Object.keys(RULE_LABELS)

function Summary({ summary, status }) {
  if (!summary) return <Card title="Claim summary"><NotYet status={status} /></Card>
  const s = summary.summary
  const list = (title, items, tone) => items?.length > 0 && (
    <div className="sum-block"><h3>{title}</h3><ul className={tone}>{items.map((x, i) => <li key={i}>{x}</li>)}</ul></div>
  )
  return (
    <Card title="Claim summary" actions={summary.model !== 'template' && <span className="muted small">Written by {summary.model}</span>}>
      <p className="lead">{s.summary}</p>
      <div className="grid-2 align-start">
        {list('Key facts', s.key_facts)}
        <div>
          {list('Discrepancies', s.discrepancies, 'warn-list')}
          {list('Missing information', s.missing_information, 'warn-list')}
          {list('Notes for the reviewer', s.reviewer_notes)}
        </div>
      </div>
      <p className="muted small">The summary only describes the claim. Decisions are made by the rules and by you.</p>
    </Card>
  )
}

function Rules({ decisions }) {
  const engine = [...decisions].reverse().find(d => d.decided_by === 'decision_engine' && d.rule_checks)
  if (!engine) return null
  return (
    <Card title="Decision rules" actions={<span className="muted small">{dateTime(engine.created_at)}</span>}>
      <p className="small">{engine.outcome === 'auto_approved' ? 'Every rule passed: approved automatically.' : engine.reason}</p>
      <table className="table table-compact">
        <tbody>
          {Object.entries(engine.rule_checks)
            .sort(([a], [b]) => RULE_ORDER.indexOf(a) - RULE_ORDER.indexOf(b))
            .map(([rule, r]) => (
            <tr key={rule}>
              <td className="strong">{RULE_LABELS[rule] || rule}</td>
              <td><PassFail passed={typeof r === 'object' ? r.passed : r} /></td>
              <td className="muted small">{typeof r === 'object' ? ruleDetail(r.detail) : ''}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </Card>
  )
}

function PolicyCheck({ check, status }) {
  if (!check) return <Card title="Policy check"><NotYet status={status} /></Card>
  const tone = { covered: 'good', not_covered: 'critical', unclear: 'warning' }[check.verdict]
  const ev = check.evidence || {}
  return (
    <Card title="Policy check" actions={<Badge tone={tone}>{nice(check.verdict)}</Badge>}>
      <DefinitionList items={[
        ['Policy in force', check.policy_active ? 'Yes' : 'No'],
        check.wording_version && ['Wording on the loss date', `${ev.wording?.title || ev.wording?.document}, version ${check.wording_version}${check.loss_date ? ` (loss on ${date(check.loss_date)})` : ''}`],
        check.endorsements && ['Endorsements on that date', check.endorsements.length ? check.endorsements.map(e => `${e.code} since ${date(e.effective_from)}`).join(', ') : 'None'],
        ['Deductible', inr(check.deductible)],
        [['Approved', 'Payment initiated', 'Paid', 'Rejected'].includes(status) ? 'Cover left at that time' : 'Remaining cover', inr(check.coverage_limit)],
        check.exclusions?.length > 0 && ['Exclusions matched', check.exclusions.join(', ')],
      ]} />
      {ev.reasons?.length > 0 && <ul className="small">{ev.reasons.map((r, i) => <li key={i}>{r}</li>)}</ul>}
      {ev.clauses?.length > 0 && (
        <details className="more"><summary>Policy clauses ({ev.clauses.length})</summary>
          {ev.clauses.map((c, i) => <Clause key={i} c={c} />)}
        </details>
      )}
    </Card>
  )
}

function Fraud({ fraud }) {
  if (!fraud) return <Card title="Fraud risk" actions={<RiskBadge />}><p className="muted">Not scored yet: the fraud service did not answer. The score is added automatically when it is back; until then the claim needs a person.</p></Card>
  const ind = fraud.indicators || {}
  const threshold = ind.threshold ?? 30
  return (
    <Card title="Fraud risk" actions={<RiskBadge level={fraud.risk_level} />}>
      <div className="meter" role="img" aria-label={`Fraud score ${fraud.score.toFixed(0)} of 100, review from ${threshold}`}>
        <div className="meter-track"><div className="meter-fill" style={{ width: `${Math.max(fraud.score, 1)}%` }} /></div>
        <div className="meter-ref" style={{ left: `${threshold}%` }}><span>review from {threshold}</span></div>
      </div>
      <p className="small">Score <strong>{fraud.score.toFixed(1)}</strong> of 100. Model {fraud.model_version}.</p>
      {ind.top_factors?.length > 0 && (
        <>
          <h3>Main reasons for the score</h3>
          <ul className="small">{ind.top_factors.map(f => <li key={f.feature}>{f.label}: <strong>{f.value}</strong></li>)}</ul>
        </>
      )}
      {fraud.missing_inputs?.length > 0 && <p className="small">Not known when it was scored: {fraud.missing_inputs.join(', ')}.</p>}
      <p className="muted small">The score is a signal for review, never a reason to reject on its own.</p>
    </Card>
  )
}

// Receipts of every payment round, with each attempt (timeouts and receipt checks included)
function Payments({ payments }) {
  if (!payments.length) return null
  return (
    <Card title="Payment">
      {payments.map(p => (
        <div key={p.id} className="spaced">
          <DefinitionList items={[
            payments.length > 1 && ['Round', p.round],
            [p.status === 'completed' ? 'Paid' : 'Amount', inr(p.amount)],
            ['Reference', p.transaction_ref || '—'],
            ['Status', p.status],
            p.last_error && ['Last error', p.last_error],
          ]} />
          {p.attempts.length > 0 && (
            <details className="more"><summary>Attempts ({p.attempts.length})</summary>
              <ul className="small">{p.attempts.map((a, i) => <li key={i}>{dateTime(a.created_at)} · {nice(a.action)}: {nice(a.outcome)}{a.detail && ` (${a.detail})`}</li>)}</ul>
            </details>
          )}
        </div>
      ))}
    </Card>
  )
}

function Activity({ audit }) {
  const changes = a => Object.keys({ ...a.before, ...a.after })
    .map(k => `${nice(k)}: ${a.before && k in a.before ? `${a.before[k] ?? 'empty'} → ` : ''}${a.after?.[k] ?? 'empty'}`).join(', ')
  return (
    <Card title="Activity">
      <ul className="timeline">
        {audit.map((a, i) => (
          <li key={i}>
            <span className="muted small">{dateTime(a.created_at)} · {a.actor}{a.actor_role && ` (${a.actor_role})`}</span> {nice(a.action)}
            {(a.before || a.after) && <div className="small">{changes(a)}</div>}
            {a.reason && <div className="small muted">{a.reason}</div>}
            {a.versions && <div className="small muted">{versionTexts(a.versions).join(' · ')}</div>}
          </li>
        ))}
      </ul>
    </Card>
  )
}

function Actions({ data, user, onDone }) {
  const { claim, policy } = data
  const [approved, setApproved] = useState(String(claim.claimed_amount))
  const [reason, setReason] = useState('')
  const [docs, setDocs] = useState([])
  const [due, setDue] = useState('')
  const [code, setCode] = useState('other')
  const [busy, setBusy] = useState('')
  const [error, setError] = useState('')
  const [result, setResult] = useState('')
  const [confirming, setConfirming] = useState(false)

  const open = ['Pending review', 'Escalated'].includes(claim.status)
  const blocked =
    !open ? `This claim is ${claim.status}.`
    : user.role === 'approver' && claim.status === 'Escalated' ? 'Escalated claims are decided by a manager.'
    : user.role === 'approver' && claim.assigned_to && claim.assigned_to !== user.id ? 'This claim is assigned to another approver.'
    : ''
  const amount = Number(approved || 0)
  const overLimit = amount > Number(user.approval_limit || 0)
  const paidBefore = data.payments.filter(p => p.status === 'completed').reduce((sum, p) => sum + Number(p.amount), 0)
  const payout = Math.max(0, Math.min(Number(policy.remaining_limit) + paidBefore, Math.max(0, amount - Number(policy.deductible))) - paidBefore)
  const reopened = claim.reopen_count > 0 && claim.reopened_from
  const unpaid = ['Approved', 'Payment initiated'].includes(claim.status)

  const paidText = (p, problem) => p?.transaction_ref
    ? `Approved and paid ${inr(p.amount)} (${p.transaction_ref}).`
    : `Approved. ${problem || 'The payment service has not confirmed the payment yet. We look for the receipt before trying again, so it is paid only once.'}`

  async function send(name, path, text) {
    setError('')
    setBusy(name)
    try {
      setResult(text(await api(path, { method: 'POST' })))
      onDone()
    } catch (e) {
      setError(e.message)
    } finally {
      setBusy('')
    }
  }
  const recheck = () => send('recheck', `/claims/${claim.id}/reprocess`, () => 'The checks are running again.')

  async function act(action) {
    setError('')
    if (action !== 'approve' && !reason.trim()) { setError('Please write a reason.'); return }
    setConfirming(false)
    setBusy(action)
    try {
      const body = { action, reason }
      if (action === 'approve') body.approved_loss = amount
      if (action === 'request_documents') Object.assign(body, { documents: docs, due_date: due || null })
      if (action === 'reject') body.reason_code = code
      const r = await api(`/claims/${claim.id}/review`, { method: 'POST', json: body })
      setResult(action !== 'approve' ? `Done: ${r.status}${r.due_date ? `, answer expected by ${date(r.due_date)}` : ''}.` : paidText(r.payment, r.payment_error))
      setReason('')
      onDone()
    } catch (e) {
      setError(e.message)
    } finally {
      setBusy('')
    }
  }

  return (
    <Card title="Your decision">
      {result && <div className="alert alert-success">{result}</div>}
      {blocked ? <p className="muted">{blocked}</p> : (
        <div className="stack">
          {reopened && <div className="alert alert-info small">Reopened claim: it was {claim.reopened_from}{paidBefore > 0 && ` and ${inr(paidBefore)} was paid`}. Only a higher amount leads to another payment.</div>}
          {data.payment_block && <div className="alert alert-error small">{data.payment_block}</div>}
          <Field label="Approved repair cost (₹)" hint={`Claimed ${inr(claim.claimed_amount)}. Pays ${inr(payout)} after the ${inr(policy.deductible)} deductible.`}>
            <input type="number" min="1" max={claim.claimed_amount} step="0.01" value={approved} onChange={e => setApproved(e.target.value)} />
          </Field>
          {overLimit && <div className="alert alert-warning small">Above your approval limit of {inr(user.approval_limit)}. {user.role === 'approver' ? 'Escalate it to a manager.' : ''}</div>}
          {confirming ? (
            <div className="confirm-box">
              <span className="small">Approve {inr(amount)} and pay <strong>{inr(payout)}</strong> to the customer? This cannot be undone.</span>
              <div className="row-gap">
                <button className="btn btn-good" disabled={!!busy} onClick={() => act('approve')}>{busy === 'approve' ? 'Paying…' : 'Yes, approve and pay'}</button>
                <button className="btn btn-ghost" onClick={() => setConfirming(false)}>Cancel</button>
              </div>
            </div>
          ) : (
            <button className="btn btn-good" disabled={!!busy || overLimit || !!data.payment_block || amount <= 0 || amount > claim.claimed_amount} onClick={() => setConfirming(true)}>
              Approve and pay
            </button>
          )}
          <hr />
          <Field label="Reason (needed to reject, ask for documents or escalate)">
            <textarea rows={3} value={reason} onChange={e => setReason(e.target.value)} maxLength={1000} />
          </Field>
          <fieldset className="check-col">
            <legend className="field-label">Documents to ask for</legend>
            {['repair_invoice', 'accident_report', 'repair_estimate', 'vehicle_photo'].map(d => (
              <label key={d} className="check">
                <input type="checkbox" checked={docs.includes(d)} onChange={e => setDocs(e.target.checked ? [...docs, d] : docs.filter(x => x !== d))} /> {DOC_LABELS[d]}
              </label>
            ))}
          </fieldset>
          <Field label="Answer needed by (optional)" hint="Without a date the customer gets the usual number of days.">
            <input type="date" min={today()} value={due} onChange={e => setDue(e.target.value)} />
          </Field>
          <div className="btn-col">
            <button className="btn" disabled={!!busy} onClick={() => act('request_documents')}>Ask for documents</button>
            {user.role === 'approver' && <button className="btn" disabled={!!busy} onClick={() => act('escalate')}>Escalate to manager</button>}
            <button className="btn" disabled={!!busy} onClick={recheck}>{busy === 'recheck' ? 'Checking…' : 'Run the checks again'}</button>
            {reopened && <button className="btn" disabled={!!busy} onClick={() => act('uphold')}>Keep the earlier decision</button>}
          </div>
          {claim.reopened_from !== 'Paid' && (
            <>
              <hr />
              <Field label="Kind of rejection">
                <select value={code} onChange={e => setCode(e.target.value)}>
                  <option value="other">Other reason</option>
                  <option value="not_covered">Not covered by the policy</option>
                  <option value="documents">Documents missing or wrong</option>
                  <option value="duplicate">Duplicate claim</option>
                  <option value="fraud_suspected">Suspected fraud</option>
                </select>
              </Field>
              <button className="btn btn-danger" disabled={!!busy} onClick={() => act('reject')}>Reject</button>
            </>
          )}
        </div>
      )}
      {unpaid && (
        <button className="btn" disabled={!!busy} onClick={() => send('pay', `/claims/${claim.id}/pay`, p => paidText(p))}>
          {busy === 'pay' ? 'Checking…' : 'Check the receipt and finish the payment'}
        </button>
      )}
      <ErrorBox error={error} />
    </Card>
  )
}

export default function Review() {
  const { id } = useParams()
  const { user } = useAuth()
  const [poll, setPoll] = useState(0)
  const { data, error, loading, reload } = useApi(`/claims/${id}`, { poll })
  const working = ['Submitted', 'Processing'].includes(data?.claim.status)
  useEffect(() => { setPoll(working ? 3000 : 0) }, [working])  // follow the checks while they run

  if (loading && !data) return <Loading />
  if (error && !data) return <ErrorBox error={error} />
  const { claim, customer, policy, decisions, assigned_to, sla, job } = data
  const documents = data.documents.filter(d => !d.superseded_by)
  const isManager = user.role === 'manager'
  const refresh = () => reload(true)
  const canEdit = ['Pending review', 'Escalated'].includes(claim.status)

  return (
    <div>
      <div className="page-head">
        <div>
          <Link to="/review" className="muted small">← Review queue</Link>
          <h1>{claim.claim_number} <span className="muted">· {inr(claim.claimed_amount)}</span></h1>
          <p className="muted">{customer.full_name} · {policy.vehicle_make} {policy.vehicle_model} {policy.vehicle_reg_no} · assigned to {assigned_to ? assigned_to.full_name : 'nobody'}</p>
        </div>
        <div className="row-gap">{sla.due_at && <Due at={sla.due_at} overdue={sla.overdue} />}<StatusBadge status={claim.status} /></div>
      </div>
      {job?.last_error && ['failed', 'retrying'].includes(job.status) && (
        <div className="alert alert-error spaced">The automatic checks {job.status === 'failed' ? 'failed' : 'are being tried again'} (attempt {job.attempts} of {job.max_attempts}): {job.last_error}</div>
      )}
      {data.document_request && (
        <div className="alert alert-warning spaced">Waiting for the customer until {date(data.document_request.due_date)}: {data.document_request.message}{data.document_request.reminded_at && ` Reminder sent ${dateTime(data.document_request.reminded_at)}.`}</div>
      )}

      <div className="review-grid">
        <div className="stack">
          <Summary summary={data.summary} status={claim.status} />
          <Rules decisions={decisions} />
          <Card title={`Documents (${documents.length})`}>
            {documents.map(d => <DocumentFields key={d.id} doc={d} corrections={data.corrections} minConfidence={data.min_confidence} canEdit={canEdit} onSaved={refresh} />)}
            <EarlierVersions documents={data.documents.filter(d => d.superseded_by)} />
          </Card>
          <div className="grid-2 align-start">
            <PolicyCheck check={data.policy_check} status={claim.status} />
            <div className="stack">
              <Fraud fraud={data.fraud} />
              <Duplicates claim={claim} check={data.duplicate_check} isManager={isManager} onDone={refresh} />
            </div>
          </div>
          <Activity audit={data.audit} />
        </div>

        <aside className="stack side">
          <Actions data={data} user={user} onDone={refresh} />
          <Payments payments={data.payments} />
          <Disputes claim={claim} disputes={data.disputes} isManager={isManager} onDone={refresh} />
          <Assignment claim={claim} assignedTo={assigned_to} history={data.assignments} isManager={isManager} onDone={refresh} />
          <Card title="Claim">
            <DefinitionList items={[
              ['Accident', `${date(claim.accident_date)}, ${claim.accident_location} (${claim.accident_area})`],
              ['What happened', claim.description],
              ['At fault', claim.fault],
              ['Police report', claim.police_report_filed ? 'Yes' : 'No'],
              ['Witness', claim.witness_present ? 'Yes' : 'No'],
              ['Policy', `${policy.policy_number} (${nice(policy.policy_type)})`],
              ['Policy period', `${date(policy.start_date)} – ${date(policy.end_date)}`],
              ['Customer', `${customer.full_name}, ${customer.phone || customer.email}`],
            ]} />
          </Card>
          <Card title="Decisions">
            <ul className="timeline">
              {decisions.map((d, i) => (
                <li key={i}><span className="muted small">{dateTime(d.created_at)} · {d.by_name || nice(d.decided_by)}</span> {nice(d.outcome)}
                  {d.approved_loss && ` ${inr(d.approved_loss)}`}{d.reason && d.decided_by !== 'decision_engine' && <div className="small">{d.reason}</div>}</li>
              ))}
            </ul>
          </Card>
        </aside>
      </div>
    </div>
  )
}
