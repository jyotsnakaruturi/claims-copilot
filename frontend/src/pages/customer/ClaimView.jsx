import { useEffect, useState } from 'react'
import { Link, useLocation, useParams } from 'react-router-dom'
import { api, openDocument, upload } from '../../api'
import { Badge, Card, DefinitionList, ErrorBox, Field, Loading, StatusBadge, UploadProgress, useApi } from '../../components'
import { DOC_LABELS, SCAN_LABELS, date, dateTime, fileSize, inr } from '../../format'

const WORKING = ['Submitted', 'Processing']
const FINAL = ['Paid', 'Rejected', 'Closed']
const REVIEWED = ['Pending review', 'Escalated']

// The steps a customer sees. A rejected claim ends at the decision: there is no payment step for it.
function progressSteps(status) {
  if (status === 'Rejected') return [['Submitted', 'done'], ['Checking', 'done'], ['Rejected', 'rejected']]
  const at = [...WORKING, 'Awaiting documents'].includes(status) ? 1
    : REVIEWED.includes(status) ? 2
    : ['Approved', 'Payment initiated'].includes(status) ? 3 : 4
  return ['Submitted', 'Checking', 'Decision', 'Paid'].map((s, i) => [s, i < at ? 'done' : i === at ? 'current' : ''])
}

function Progress({ status }) {
  const steps = progressSteps(status)
  return (
    <ol className="progress" aria-label="Claim progress">
      {steps.map(([name, state], i) => (
        <li key={name} className={state} aria-current={state === 'current' || state === 'rejected' ? 'step' : undefined}>
          <span className="dot" aria-hidden="true">{state === 'done' ? '✓' : state === 'rejected' ? '✕' : i + 1}</span>
          {name === 'Rejected' ? <span>Decision: rejected</span> : name}
        </li>
      ))}
    </ol>
  )
}

function UploadMore({ claimId, wanted = [], onDone }) {
  const [docType, setDocType] = useState(wanted[0] || 'repair_invoice')
  const [file, setFile] = useState(null)
  const [error, setError] = useState('')
  const [sent, setSent] = useState('')
  const [percent, setPercent] = useState(null)

  // After one requested document arrived, offer the next one
  const next = wanted.join()
  useEffect(() => { if (next) setDocType(next.split(',')[0]) }, [next])

  async function send(e) {
    e.preventDefault()
    if (!file) return
    const form = e.target
    setPercent(0)
    setError('')
    setSent('')
    const body = new FormData()
    body.append('doc_type', docType)
    body.append('file', file)
    try {
      const r = await upload(`/claims/${claimId}/documents`, body, setPercent)
      setSent(r.unchanged ? 'We already have this file; nothing was added.'
        : `${DOC_LABELS[docType]} uploaded and checked.${r.version > 1 ? ` It is version ${r.version}; the earlier version is kept.` : ''}`
          + (r.still_needed.length ? ` Still needed: ${r.still_needed.map(d => DOC_LABELS[d].toLowerCase()).join(', ')}.` : ''))
      setFile(null)
      form.reset()
      onDone()
    } catch (err) {
      setError(err.message)
    } finally {
      setPercent(null)
    }
  }

  return (
    <form onSubmit={send} className="stack">
      <div className="grid-2">
        <Field label="Document type">
          <select value={docType} onChange={e => setDocType(e.target.value)}>
            {Object.entries(DOC_LABELS).map(([k, v]) => <option key={k} value={k}>{v}{wanted.includes(k) ? ' (needed)' : ''}</option>)}
          </select>
        </Field>
        <Field label="File (PDF, JPG or PNG, up to 10 MB)">
          <input type="file" required accept=".pdf,.jpg,.jpeg,.png" onChange={e => setFile(e.target.files[0])} />
        </Field>
      </div>
      <UploadProgress percent={percent} />
      {sent && <div className="alert alert-success" role="status">{sent}</div>}
      <ErrorBox error={error} />
      <div><button className="btn btn-primary" disabled={percent != null || !file}>{percent != null ? 'Uploading…' : 'Upload'}</button></div>
    </form>
  )
}

function Documents({ documents, children }) {
  const current = documents.filter(d => !d.superseded_by)
  const earlier = documents.filter(d => d.superseded_by)
  const row = d => (
    <li key={d.id}>
      <span>
        <strong>{DOC_LABELS[d.doc_type] || d.doc_type}</strong> {d.version > 1 && <span className="small">version {d.version}</span>}
        <span className="muted small block">{d.file_name} · {fileSize(d.size_bytes)} {d.scan_status && `· ${SCAN_LABELS[d.scan_status] || d.scan_status}`}</span>
      </span>
      <button className="btn btn-link" onClick={() => openDocument(d.id)}>Open</button>
    </li>
  )
  return (
    <Card title="Documents">
      <ul className="doc-list">
        {current.map(row)}
        {current.length === 0 && <li className="muted">No documents uploaded.</li>}
      </ul>
      {earlier.length > 0 && (
        <details className="more"><summary>Earlier versions ({earlier.length})</summary><ul className="doc-list">{earlier.map(row)}</ul></details>
      )}
      {children}
    </Card>
  )
}

function Dispute({ claim, disputes, onDone }) {
  const [reason, setReason] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const open = disputes.find(d => d.status === 'open')
  const canDispute = ['Rejected', 'Paid'].includes(claim.status) && !open
  if (!canDispute && disputes.length === 0) return null

  async function send(e) {
    e.preventDefault()
    setBusy(true)
    setError('')
    try {
      await api(`/claims/${claim.id}/dispute`, { method: 'POST', json: { reason } })
      setReason('')
      onDone()
    } catch (err) {
      setError(err.message)
    } finally {
      setBusy(false)
    }
  }

  return (
    <Card title="Do you disagree with the decision?">
      {disputes.map((d, i) => (
        <div key={i} className={`alert small ${d.status === 'open' ? 'alert-info' : d.status === 'reopened' ? 'alert-success' : 'alert-warning'}`}>
          <strong>{{ open: 'A manager is looking at your objection.', reopened: 'A manager reopened your claim.', declined: 'A manager kept the decision.' }[d.status]}</strong>
          <div>You wrote on {date(d.created_at)}: {d.reason}</div>
          {d.response && <div>Answer: {d.response}</div>}
        </div>
      ))}
      {canDispute && (
        <details className="more"><summary>Ask a manager to look again</summary>
          <form onSubmit={send} className="stack">
            <Field label="What should be looked at again?" hint="The earlier decision and any payment stay as they are while a manager checks.">
              <textarea required minLength={5} maxLength={1000} rows={3} value={reason} onChange={e => setReason(e.target.value)} />
            </Field>
            <ErrorBox error={error} />
            <div><button className="btn" disabled={busy}>{busy ? 'Sending…' : 'Send'}</button></div>
          </form>
        </details>
      )}
    </Card>
  )
}

export default function ClaimView() {
  const { id } = useParams()
  const { state } = useLocation()
  const [poll, setPoll] = useState(4000)
  const { data, error, loading, reload } = useApi(`/claims/${id}`, { poll })
  const status = data?.claim.status
  // Check often while the agents work, rarely while waiting for a reviewer, never once final
  useEffect(() => {
    if (status) setPoll(WORKING.includes(status) ? 3000 : FINAL.includes(status) ? 0 : 15000)
  }, [status])

  if (loading && !data) return <Loading />
  if (error && !data) return <ErrorBox error={error} />
  const { claim, policy, documents, timeline, requested, payment, payments, document_request: request, disputes } = data
  const reopened = claim.reopen_count > 0 && REVIEWED.includes(claim.status)

  return (
    <div>
      <div className="page-head">
        <div>
          <Link to="/claims" className="muted small">← My claims</Link>
          <h1>{claim.claim_number}</h1>
          <p className="muted">{policy.vehicle_make} {policy.vehicle_model} · {policy.vehicle_reg_no} · submitted {dateTime(claim.created_at)}</p>
        </div>
        <StatusBadge status={claim.status} />
      </div>
      {state?.alreadySubmitted && <div className="alert alert-info spaced">You already sent this claim, so we did not create a second one. This is the claim.</div>}

      <Card><Progress status={claim.status} />
        {WORKING.includes(claim.status) && <p className="muted small center">We are checking your documents and policy. This usually takes under a minute.</p>}
        {claim.status === 'Awaiting documents' && <p className="muted small center">The check continues as soon as we have your documents.</p>}
        {reopened && <p className="muted small center">A manager reopened this claim and is looking at it again. The earlier decision stays in the history.</p>}
        {claim.status === 'Rejected' && (
          <div className="alert alert-error" role="status">
            <strong>This claim was rejected, so it ends here. No payment will be made.</strong>
            {data.rejection_reason && <div>Reason: {data.rejection_reason}</div>}
          </div>
        )}
      </Card>

      {payment && (
        <Card title="Payment">
          <div className="pay-box">
            <div className="hero-number">{inr(payment.amount)}</div>
            <DefinitionList items={[
              ['Approved amount', inr(payment.approved_loss)],
              ['Deductible', inr(payment.deductible_applied)],
              ['Reference', payment.transaction_ref || 'Waiting for the receipt'],
              ['Status', payment.status],
              ['Date', dateTime(payment.created_at)],
            ]} />
            <p className="muted small">Paid to the bank account registered with your policy (simulated payment for this demo).</p>
          </div>
          {payments.length > 1 && (
            <details className="more" open><summary>All receipts ({payments.length})</summary>
              <ul className="small">{payments.map(p => <li key={p.transaction_ref}>{dateTime(p.created_at)}: {inr(p.amount)}, {p.transaction_ref}</li>)}</ul>
            </details>
          )}
        </Card>
      )}

      {claim.status === 'Awaiting documents' && (
        <Card title="We need more documents" actions={request && <Badge tone={request.due_date < new Date().toLocaleDateString('en-CA') ? 'critical' : 'warning'}>Please send by {date(request.due_date)}</Badge>}>
          <div className="stack">
            <div className="alert alert-warning">{request?.message || requested.join(' ')}</div>
            <UploadMore claimId={claim.id} wanted={request?.still_needed || []} onDone={() => { setPoll(3000); reload(true) }} />
          </div>
        </Card>
      )}

      <div className="grid-2 align-start">
        <Card title="Claim details">
          <DefinitionList items={[
            ['Accident date', date(claim.accident_date)],
            ['Location', `${claim.accident_location} (${claim.accident_area})`],
            ['What happened', claim.description],
            ['At fault', claim.fault === 'Third Party' ? 'The other party' : 'Me'],
            ['Police report', claim.police_report_filed ? 'Yes' : 'No'],
            ['Witness', claim.witness_present ? 'Yes' : 'No'],
            ['Amount claimed', inr(claim.claimed_amount)],
          ]} />
        </Card>
        <div className="stack">
          <Documents documents={documents}>
            {REVIEWED.includes(claim.status) && (
              <details className="more"><summary>Add another document</summary>
                <UploadMore claimId={claim.id} onDone={() => reload(true)} />
              </details>
            )}
          </Documents>
          <Dispute claim={claim} disputes={disputes} onDone={() => reload(true)} />
          <Card title="History">
            <ul className="timeline">
              <li><span className="muted small">{dateTime(claim.created_at)}</span> Claim submitted</li>
              {timeline.map((t, i) => (
                <li key={i}><span className="muted small">{dateTime(t.created_at)}</span> {t.outcome}{t.reason && <div className="small">{t.reason}</div>}</li>
              ))}
            </ul>
          </Card>
        </div>
      </div>
    </div>
  )
}
