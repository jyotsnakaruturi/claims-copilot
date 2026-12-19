import { useState } from 'react'
import { Link } from 'react-router-dom'
import { api } from '../../api'
import { Card, ErrorBox, StatusBadge, useApi } from '../../components'
import { date } from '../../format'

function Change({ c, onDone }) {
  const [reason, setReason] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)

  async function decide(agree) {
    setBusy(true)
    setError('')
    try {
      const r = await api(`/policy-date-changes/${c.id}`, { method: 'POST', json: { agree, reason: reason || null } })
      onDone(agree
        ? `Policy ${c.policy_number} has the new dates.${r.claims_checked_again ? ' Its open claims are being checked again.' : ''}`
        : `The correction of ${c.policy_number} was declined. The dates stay the same.`)
    } catch (e) {
      setError(e.message)
      setBusy(false)
    }
  }

  return (
    <div className="match">
      <strong>{c.policy_number}</strong> · {c.vehicle_reg_no} · {c.customer_name}
      <div>Now {date(c.old_start)} – {date(c.old_end)} → <strong>{date(c.new_start)} – {date(c.new_end)}</strong></div>
      <div className="small muted">{c.requested_by}: {c.reason}</div>
      {c.claims.map(cl => (
        <div key={cl.id} className="small">
          <Link to={`/review/${cl.id}`}>{cl.claim_number}</Link> · accident {date(cl.accident_date)}
          {cl.accident_date >= c.new_start && cl.accident_date <= c.new_end ? ', inside the new dates ' : ', outside the new dates '}
          <StatusBadge status={cl.status} />
        </div>
      ))}
      <div className="row-gap spaced-top">
        <input className="grow" value={reason} onChange={e => setReason(e.target.value)} placeholder="Reason (needed to decline)" aria-label={`Reason for ${c.policy_number}`} maxLength={1000} />
        <button className="btn btn-good btn-sm" disabled={busy} onClick={() => decide(true)}>Agree to the new dates</button>
        <button className="btn btn-danger btn-sm" disabled={busy || reason.trim().length < 5} onClick={() => decide(false)}>Decline</button>
      </div>
      <ErrorBox error={error} />
    </div>
  )
}

// Only for managers: an admin corrected the dates of a policy that already has a claim
export default function DateChanges() {
  const { data, reload } = useApi('/policy-date-changes', { poll: 30000 })
  const [done, setDone] = useState('')
  if (!data?.length && !done) return null
  return (
    <Card title="Policy dates waiting for your decision">
      {done && <div className="alert alert-success spaced" role="status">{done}</div>}
      {(data || []).map(c => <Change key={c.id} c={c} onDone={m => { setDone(m); reload(true) }} />)}
    </Card>
  )
}
