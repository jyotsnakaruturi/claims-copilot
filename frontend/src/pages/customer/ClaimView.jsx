import { useEffect, useState } from 'react'
import { Link, useParams } from 'react-router-dom'
import { api, openDocument } from '../../api'
import { Card, DefinitionList, ErrorBox, Field, Loading, StatusBadge, useApi } from '../../components'
import { DOC_LABELS, date, dateTime, inr } from '../../format'

const STEPS = ['Submitted', 'Checking', 'Decision', 'Paid']
const WORKING = ['Submitted', 'Processing']
const FINAL = ['Paid', 'Rejected', 'Closed']

function stepIndex(status) {
  if (WORKING.includes(status)) return 1
  if (['Awaiting documents', 'Pending review', 'Escalated', 'Approved', 'Payment initiated', 'Rejected'].includes(status)) return 2
  if (['Paid', 'Closed'].includes(status)) return 3
  return 0
}

function Progress({ status }) {
  const at = stepIndex(status)
  return (
    <ol className="progress" aria-label="Claim progress">
      {STEPS.map((s, i) => (
        <li key={s} className={i < at ? 'done' : i === at ? 'current' : ''}>
          <span className="dot" aria-hidden="true">{i < at ? '✓' : i + 1}</span>{s}
        </li>
      ))}
    </ol>
  )
}

function UploadMore({ claimId, requested, onDone }) {
  const [docType, setDocType] = useState('repair_invoice')
  const [file, setFile] = useState(null)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)

  async function upload(e) {
    e.preventDefault()
    if (!file) return
    setBusy(true)
    setError('')
    const body = new FormData()
    body.append('doc_type', docType)
    body.append('file', file)
    try {
      await api(`/claims/${claimId}/documents`, { method: 'POST', form: body })
      setFile(null)
      e.target.reset()
      onDone()
    } catch (err) {
      setError(err.message)
    } finally {
      setBusy(false)
    }
  }

  return (
    <form onSubmit={upload} className="stack">
      {requested?.length > 0 && <div className="alert alert-warning">{requested.join(' ')}</div>}
      <div className="grid-2">
        <Field label="Document type">
          <select value={docType} onChange={e => setDocType(e.target.value)}>
            {Object.entries(DOC_LABELS).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
          </select>
        </Field>
        <Field label="File (PDF, JPG or PNG, up to 10 MB)">
          <input type="file" required accept=".pdf,.jpg,.jpeg,.png" onChange={e => setFile(e.target.files[0])} />
        </Field>
      </div>
      <ErrorBox error={error} />
      <div><button className="btn btn-primary" disabled={busy || !file}>{busy ? 'Uploading…' : 'Upload'}</button></div>
    </form>
  )
}

export default function ClaimView() {
  const { id } = useParams()
  const [poll, setPoll] = useState(4000)
  const { data, error, loading, reload } = useApi(`/claims/${id}`, { poll })
  const status = data?.claim.status
  // Check often while the agents work, rarely while waiting for a reviewer, never once final
  useEffect(() => {
    if (status) setPoll(WORKING.includes(status) ? 3000 : FINAL.includes(status) ? 0 : 15000)
  }, [status])

  if (loading && !data) return <Loading />
  if (error && !data) return <ErrorBox error={error} />
  const { claim, policy, documents, timeline, requested, payment } = data
  const working = WORKING.includes(claim.status)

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

      <Card><Progress status={claim.status} />
        {working && <p className="muted small center">We are checking your documents and policy. This usually takes under a minute.</p>}
      </Card>

      {payment && (
        <Card title="Payment">
          <div className="pay-box">
            <div className="hero-number">{inr(payment.amount)}</div>
            <DefinitionList items={[
              ['Approved amount', inr(payment.approved_loss)],
              ['Deductible', inr(payment.deductible_applied)],
              ['Reference', payment.transaction_ref],
              ['Status', payment.status],
              ['Date', dateTime(payment.created_at)],
            ]} />
            <p className="muted small">Paid to the bank account registered with your policy (simulated payment for this demo).</p>
          </div>
        </Card>
      )}

      {claim.status === 'Awaiting documents' && (
        <Card title="We need more documents">
          <UploadMore claimId={claim.id} requested={requested} onDone={() => { setPoll(3000); reload(true) }} />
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
          <Card title="Documents">
            <ul className="doc-list">
              {documents.map(d => (
                <li key={d.id}>
                  <span><strong>{DOC_LABELS[d.doc_type] || d.doc_type}</strong> <span className="muted small">{d.file_name}</span></span>
                  <button className="btn btn-link" onClick={() => openDocument(d.id)}>Open</button>
                </li>
              ))}
              {documents.length === 0 && <li className="muted">No documents uploaded.</li>}
            </ul>
            {!['Awaiting documents', 'Paid', 'Closed', 'Rejected', 'Payment initiated'].includes(claim.status) && (
              <details className="more"><summary>Add another document</summary>
                <UploadMore claimId={claim.id} onDone={() => reload(true)} />
              </details>
            )}
          </Card>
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
