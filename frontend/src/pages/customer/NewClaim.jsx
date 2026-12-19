import { useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { upload } from '../../api'
import { Card, Empty, ErrorBox, Field, Loading, UploadProgress, useApi } from '../../components'
import { DOC_LABELS, date, today } from '../../format'

const MAX_BYTES = 10 * 1024 * 1024
const ACCEPT = '.pdf,.jpg,.jpeg,.png,application/pdf,image/jpeg,image/png'
const SLOTS = [
  ['repair_invoice', 'Final bill from the garage. If the repair is not done yet, upload it later.'],
  ['accident_report', 'Claim form or accident report (with the FIR number if a police report was filed).'],
  ['repair_estimate', 'Optional: the garage estimate.'],
  ['vehicle_photo', 'Optional: photos of the damage (you can pick several).'],
]

function checkFile(f) {
  if (f.size > MAX_BYTES) return `${f.name} is larger than 10 MB`
  if (!/\.(pdf|jpe?g|png)$/i.test(f.name)) return `${f.name}: only PDF, JPG and PNG files are accepted`
  return null
}

// One key per opened form: sending the same form twice (double click, lost connection) gives one claim
const newKey = () => Array.from(crypto.getRandomValues(new Uint8Array(16)), b => b.toString(16).padStart(2, '0')).join('')

export default function NewClaim() {
  const navigate = useNavigate()
  const policies = useApi('/policies')
  const [form, setForm] = useState({
    policy_id: '', accident_date: '', accident_location: '', accident_area: 'Urban', fault: 'Third Party',
    police_report_filed: false, witness_present: false, description: '', claimed_amount: '',
  })
  const [files, setFiles] = useState({})
  const [error, setError] = useState('')
  const [percent, setPercent] = useState(null) // null = not sending
  const [submissionKey] = useState(newKey)
  const busy = percent !== null
  const set = k => e => setForm({ ...form, [k]: e.target.type === 'checkbox' ? e.target.checked : e.target.value })

  // The policy that counts is the one valid on the accident day, so one that ended in the last year can be chosen too
  const yearAgo = new Date(Date.now() - 365 * 86400000).toLocaleDateString('en-CA')
  const usable = (policies.data || []).filter(p => p.status === 'active' || (p.status === 'expired' && p.end_date >= yearAgo))
  const chosen = usable.find(p => String(p.id) === String(form.policy_id))
  const outside = chosen && form.accident_date && (form.accident_date < chosen.start_date || form.accident_date > chosen.end_date)

  function pick(slot, list) {
    const chosen = Array.from(list)
    const problem = chosen.map(checkFile).find(Boolean)
    if (problem) { setError(problem); return }
    setError('')
    setFiles({ ...files, [slot]: chosen })
  }

  async function submit(e) {
    e.preventDefault()
    if (busy) return
    setPercent(0)
    setError('')
    const body = new FormData()
    body.append('submission_key', submissionKey)
    Object.entries(form).forEach(([k, v]) => body.append(k, typeof v === 'boolean' ? String(v) : v))
    Object.entries(files).forEach(([slot, list]) => list.forEach(f => { body.append('files', f); body.append('doc_types', slot) }))
    try {
      const claim = await upload('/claims', body, setPercent)
      navigate(`/claims/${claim.id}`, { replace: true, state: { alreadySubmitted: claim.already_submitted } })
    } catch (err) {
      setError(err.message)
      setPercent(null)
    }
  }

  if (policies.loading) return <Loading />
  if (!usable.length) return <Empty>You have no active policy, so a claim cannot be started. Please contact your insurer. <Link to="/claims">Back</Link></Empty>

  return (
    <div className="narrow">
      <h1>New claim</h1>
      <p className="muted">Tell us what happened and upload your documents. Most small claims are settled the same day.</p>
      <form onSubmit={submit} className="stack">
        <Card title="Accident">
          <div className="stack">
            <Field label="Vehicle and policy">
              <select required value={form.policy_id} onChange={set('policy_id')}>
                <option value="">Choose a vehicle</option>
                {usable.map(p => <option key={p.id} value={p.id}>{p.vehicle_make} {p.vehicle_model} · {p.vehicle_reg_no} ({p.policy_number}{p.status === 'expired' && `, ended ${date(p.end_date)}`})</option>)}
              </select>
            </Field>
            <div className="grid-2">
              <Field label="Date of the accident"><input type="date" required max={today()} value={form.accident_date} onChange={set('accident_date')} /></Field>
              <Field label="Area">
                <select value={form.accident_area} onChange={set('accident_area')}><option>Urban</option><option>Rural</option></select>
              </Field>
            </div>
            {outside && (
              <div className="alert alert-warning" role="status">
                This policy was valid from {date(chosen.start_date)} to {date(chosen.end_date)}, not on the day of the accident. Please check the date, or choose the policy that was valid on that day.
              </div>
            )}
            <Field label="Where did it happen?"><input required minLength={3} maxLength={200} value={form.accident_location} onChange={set('accident_location')} placeholder="Road, area, city" /></Field>
            <Field label="What happened?" hint="Describe the accident and the damage.">
              <textarea required minLength={10} maxLength={2000} rows={4} value={form.description} onChange={set('description')} />
            </Field>
            <div className="grid-2">
              <Field label="Who was at fault?">
                <select value={form.fault} onChange={set('fault')}><option value="Third Party">The other party</option><option value="Policy Holder">Me (the driver of my vehicle)</option></select>
              </Field>
              <Field label="Amount claimed (₹)"><input type="number" required min="1" max="10000000" step="0.01" value={form.claimed_amount} onChange={set('claimed_amount')} /></Field>
            </div>
            <div className="check-row">
              <label className="check"><input type="checkbox" checked={form.police_report_filed} onChange={set('police_report_filed')} /> A police report (FIR) was filed</label>
              <label className="check"><input type="checkbox" checked={form.witness_present} onChange={set('witness_present')} /> There was a witness</label>
            </div>
          </div>
        </Card>

        <Card title="Documents">
          <p className="muted small">PDF, JPG or PNG, up to 10 MB each.</p>
          <div className="upload-grid">
            {SLOTS.map(([slot, hint]) => (
              <label key={slot} className={`upload-slot ${files[slot]?.length ? 'filled' : ''}`}>
                <span className="strong">{DOC_LABELS[slot]}</span>
                <span className="muted small">{hint}</span>
                <input type="file" accept={ACCEPT} multiple={slot === 'vehicle_photo'} onChange={e => pick(slot, e.target.files)} />
                {files[slot]?.length > 0 && <span className="small">✓ {files[slot].map(f => f.name).join(', ')}</span>}
              </label>
            ))}
          </div>
        </Card>

        <div className="alert alert-info">Payments go to the bank account registered with your policy. We never ask for bank, card or UPI details in this app.</div>
        <UploadProgress percent={percent} />
        <ErrorBox error={error} />
        <div className="row-end">
          <Link to="/claims" className="btn btn-ghost">Cancel</Link>
          <button className="btn btn-primary" disabled={busy}>{busy ? 'Submitting…' : 'Submit claim'}</button>
        </div>
      </form>
    </div>
  )
}
