import { useState } from 'react'
import { Link, useParams } from 'react-router-dom'
import { api, openDocument } from '../../api'
import { useAuth } from '../../auth'
import { Badge, Card, DefinitionList, ErrorBox, Field, Loading, PassFail, RiskBadge, StatusBadge, useApi } from '../../components'
import { DOC_LABELS, RULE_LABELS, date, dateTime, inr } from '../../format'

const EDITABLE = {
  repair_invoice: ['invoice_number', 'invoice_date', 'total', 'vehicle_reg_no', 'policy_number'],
  repair_estimate: ['estimate_number', 'estimate_date', 'total', 'vehicle_reg_no'],
  accident_report: ['accident_date', 'vehicle_reg_no', 'policy_number', 'fir_number'],
}
const RULE_ORDER = Object.keys(RULE_LABELS)
const nice = k => k.replaceAll('_', ' ').replace(/^./, c => c.toUpperCase())

function Summary({ summary }) {
  if (!summary) return <Card title="Claim summary"><p className="muted">No summary yet.</p></Card>
  const s = summary.summary
  const list = (title, items, tone) => items?.length > 0 && (
    <div className="sum-block"><h3>{title}</h3><ul className={tone}>{items.map((x, i) => <li key={i}>{x}</li>)}</ul></div>
  )
  return (
    <Card title="Claim summary" actions={<span className="muted small">Written by {summary.model === 'template' ? 'template (no AI model)' : summary.model}</span>}>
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
              <td className="muted small">{typeof r === 'object' ? r.detail : ''}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </Card>
  )
}

function DocumentFields({ doc, canEdit, onSaved }) {
  const [editing, setEditing] = useState(false)
  const [values, setValues] = useState({})
  const [error, setError] = useState('')
  const fields = doc.fields || {}
  const editable = EDITABLE[doc.doc_type] || []

  async function save() {
    setError('')
    const changed = Object.fromEntries(Object.entries(values).filter(([k, v]) => String(fields[k] ?? '') !== v))
    if (Object.keys(changed).length === 0) { setEditing(false); return }
    if ('total' in changed) changed.total = Number(changed.total)
    try {
      await api(`/documents/${doc.id}/fields`, { method: 'PATCH', json: { fields: changed } })
      setEditing(false)
      onSaved()
    } catch (e) { setError(e.message) }
  }

  const shown = Object.entries(fields).filter(([k, v]) => !['line_items', 'document_type', 'read_by', 'error', 'corrected_by'].includes(k) && typeof v !== 'object')
  return (
    <div className="doc-block">
      <div className="doc-head">
        <div>
          <strong>{DOC_LABELS[doc.doc_type] || doc.doc_type}</strong> <span className="muted small">{doc.file_name}</span>
          <div className="small muted">
            {fields.read_by ? `Read by ${fields.read_by === 'ocr' ? 'OCR (scanned)' : 'PDF text'}` : 'Not read'}
            {doc.confidence != null && ` · confidence ${Math.round(doc.confidence * 100)}%`}
            {fields.corrected_by && ` · corrected by ${fields.corrected_by}`}
          </div>
        </div>
        <div className="row-gap">
          <button className="btn btn-link" onClick={() => openDocument(doc.id)}>Open file</button>
          {canEdit && editable.length > 0 && doc.fields && !editing && (
            <button className="btn btn-link" onClick={() => { setValues(Object.fromEntries(editable.map(k => [k, String(fields[k] ?? '')]))); setEditing(true) }}>Correct fields</button>
          )}
        </div>
      </div>
      {fields.error && <div className="alert alert-warning small">{fields.error}</div>}
      {doc.missing_fields?.length > 0 && <div className="small warn-text">Could not read: {doc.missing_fields.map(nice).join(', ')}</div>}
      {editing ? (
        <div className="stack">
          <div className="grid-3">
            {editable.map(k => (
              <Field key={k} label={nice(k)}><input value={values[k]} onChange={e => setValues({ ...values, [k]: e.target.value })} /></Field>
            ))}
          </div>
          <ErrorBox error={error} />
          <div className="row-gap"><button className="btn btn-primary" onClick={save}>Save correction</button><button className="btn btn-ghost" onClick={() => setEditing(false)}>Cancel</button></div>
        </div>
      ) : shown.length > 0 && (
        <dl className="field-grid">
          {shown.map(([k, v]) => <div key={k}><dt>{nice(k)}</dt><dd>{k === 'total' || k === 'subtotal' || k === 'gst' ? inr(v) : String(v)}</dd></div>)}
        </dl>
      )}
      {fields.line_items?.length > 0 && !editing && (
        <details className="more"><summary>{fields.line_items.length} line items</summary>
          <table className="table table-compact"><tbody>
            {fields.line_items.map((li, i) => <tr key={i}><td>{li.description}</td><td className="muted">{li.type}</td><td className="num">{inr(li.amount)}</td></tr>)}
          </tbody></table>
        </details>
      )}
    </div>
  )
}

function PolicyCheck({ check }) {
  if (!check) return <Card title="Policy check"><p className="muted">Not checked.</p></Card>
  const tone = { covered: 'good', not_covered: 'critical', unclear: 'warning' }[check.verdict]
  const ev = check.evidence || {}
  return (
    <Card title="Policy check" actions={<Badge tone={tone}>{nice(check.verdict)}</Badge>}>
      <DefinitionList items={[
        ['Policy in force', check.policy_active ? 'Yes' : 'No'],
        ['Deductible', inr(check.deductible)],
        ['Remaining cover', inr(check.coverage_limit)],
        check.exclusions?.length > 0 && ['Exclusions matched', check.exclusions.join(', ')],
      ]} />
      {ev.reasons?.length > 0 && <ul className="small">{ev.reasons.map((r, i) => <li key={i}>{r}</li>)}</ul>}
      {ev.clauses?.length > 0 && (
        <details className="more"><summary>Policy clauses ({ev.clauses.length})</summary>
          {ev.clauses.map((c, i) => (
            <blockquote key={i} className="clause"><strong>Clause {c.clause}</strong> <span className="muted small">{c.document}, page {c.page}</span><div className="small">{c.text}</div></blockquote>
          ))}
        </details>
      )}
    </Card>
  )
}

function Duplicates({ check }) {
  if (!check) return <Card title="Duplicates and history"><p className="muted">Not checked.</p></Card>
  const m = check.matches || {}
  return (
    <Card title="Duplicates and history" actions={<Badge tone={check.is_clear ? 'good' : 'critical'}>{check.is_clear ? 'No duplicates' : 'Possible duplicate'}</Badge>}>
      {(m.matches || []).map((x, i) => <div key={i} className="alert alert-error small">{x.detail} ({x.status})</div>)}
      <DefinitionList items={[
        ['Earlier claims by this customer', check.previous_claims_count],
        ['Claims in the last 12 months', m.claims_last_12_months],
        ['Earlier claims rejected', m.previous_rejected],
      ]} />
    </Card>
  )
}

function Fraud({ fraud }) {
  if (!fraud) return <Card title="Fraud risk"><p className="muted">Not scored (the fraud service was unavailable). Review the claim carefully.</p></Card>
  const ind = fraud.indicators || {}
  const threshold = ind.threshold ?? 0.5
  return (
    <Card title="Fraud risk" actions={<RiskBadge level={fraud.risk_level} />}>
      <div className="meter" role="img" aria-label={`Fraud score ${fraud.score.toFixed(2)}, threshold ${threshold}`}>
        <div className="meter-track"><div className="meter-fill" style={{ width: `${Math.max(fraud.score * 100, 1)}%` }} /></div>
        <div className="meter-ref" style={{ left: `${threshold * 100}%` }}><span>threshold {threshold.toFixed(2)}</span></div>
      </div>
      <p className="small">Score <strong>{fraud.score.toFixed(2)}</strong> (0 = no signs, 1 = strong signs). Model {fraud.model_version}.</p>
      {ind.top_factors?.length > 0 && (
        <>
          <h3>Main reasons for the score</h3>
          <ul className="small">{ind.top_factors.map(f => <li key={f.feature}>{f.label}: <strong>{f.value}</strong></li>)}</ul>
        </>
      )}
      <p className="muted small">The score is a signal for review, never a reason to reject on its own.</p>
    </Card>
  )
}

function Actions({ data, user, onDone }) {
  const { claim, policy } = data
  const [approved, setApproved] = useState(String(claim.claimed_amount))
  const [reason, setReason] = useState('')
  const [docs, setDocs] = useState([])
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
  const payout = Math.min(Number(policy.remaining_limit), Math.max(0, amount - Number(policy.deductible)))

  async function act(action) {
    setError('')
    if (action !== 'approve' && !reason.trim()) { setError('Please write a reason.'); return }
    setConfirming(false)
    setBusy(action)
    try {
      const body = { action, reason }
      if (action === 'approve') body.approved_loss = amount
      if (action === 'request_documents') body.documents = docs
      const r = await api(`/claims/${claim.id}/review`, { method: 'POST', json: body })
      setResult(action === 'approve' ? `Approved and paid ${inr(r.payment.amount)} (${r.payment.transaction_ref}).` : `Done: ${r.status}.`)
      onDone()
    } catch (e) {
      setError(e.message)
    } finally {
      setBusy('')
    }
  }

  return (
    <Card title="Your decision" className="sticky">
      {result && <div className="alert alert-success">{result}</div>}
      {blocked ? <p className="muted">{blocked}</p> : (
        <div className="stack">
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
            <button className="btn btn-good" disabled={!!busy || overLimit || amount <= 0 || amount > claim.claimed_amount} onClick={() => setConfirming(true)}>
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
          <div className="btn-col">
            <button className="btn" disabled={!!busy} onClick={() => act('request_documents')}>Ask for documents</button>
            {user.role === 'approver' && <button className="btn" disabled={!!busy} onClick={() => act('escalate')}>Escalate to manager</button>}
            <button className="btn btn-danger" disabled={!!busy} onClick={() => act('reject')}>Reject</button>
          </div>
        </div>
      )}
      <ErrorBox error={error} />
    </Card>
  )
}

export default function Review() {
  const { id } = useParams()
  const { user } = useAuth()
  const { data, error, loading, reload } = useApi(`/claims/${id}`)

  if (loading && !data) return <Loading />
  if (error && !data) return <ErrorBox error={error} />
  const { claim, customer, policy, documents, decisions, payment, assigned_to } = data
  const canEdit = ['Pending review', 'Escalated'].includes(claim.status)

  return (
    <div>
      <div className="page-head">
        <div>
          <Link to="/review" className="muted small">← Review queue</Link>
          <h1>{claim.claim_number} <span className="muted">· {inr(claim.claimed_amount)}</span></h1>
          <p className="muted">{customer.full_name} · {policy.vehicle_make} {policy.vehicle_model} {policy.vehicle_reg_no} · assigned to {assigned_to ? assigned_to.full_name : 'nobody'}</p>
        </div>
        <StatusBadge status={claim.status} />
      </div>

      <div className="review-grid">
        <div className="stack">
          <Summary summary={data.summary} />
          <Rules decisions={decisions} />
          <Card title={`Documents (${documents.length})`}>
            {documents.map(d => <DocumentFields key={d.id} doc={d} canEdit={canEdit} onSaved={() => reload(true)} />)}
          </Card>
          <div className="grid-2 align-start">
            <PolicyCheck check={data.policy_check} />
            <div className="stack">
              <Fraud fraud={data.fraud} />
              <Duplicates check={data.duplicate_check} />
            </div>
          </div>
          <Card title="Activity">
            <ul className="timeline">
              {data.audit.map((a, i) => <li key={i}><span className="muted small">{dateTime(a.created_at)} · {a.actor}</span> {nice(a.action)}</li>)}
            </ul>
          </Card>
        </div>

        <aside className="stack">
          <Actions data={data} user={user} onDone={() => reload(true)} />
          {payment && (
            <Card title="Payment">
              <DefinitionList items={[['Paid', inr(payment.amount)], ['Reference', payment.transaction_ref], ['Status', payment.status]]} />
            </Card>
          )}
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
