import { useState } from 'react'
import { Link } from 'react-router-dom'
import { api } from '../../api'
import { useAuth } from '../../auth'
import { Badge, Card, Due, Empty, ErrorBox, Loading, RiskBadge, StatusBadge, useApi } from '../../components'
import { date, dateTime, inr } from '../../format'
import { ReviewerSelect } from './CaseWork'
import DateChanges from './DateChanges'

const VIEWS = [
  ['review', 'Waiting for review', c => ['Pending review', 'Escalated'].includes(c.status)],
  ['documents', 'Awaiting documents', c => c.status === 'Awaiting documents'],
  ['late', 'Overdue', c => c.overdue],
  ['disputed', 'Disputed', c => c.disputed],
  ['done', 'Decided', c => ['Approved', 'Payment initiated', 'Paid', 'Rejected', 'Closed'].includes(c.status)],
  ['all', 'All', () => true],
]
const MOVABLE = ['Pending review', 'Escalated', 'Awaiting documents']

// Managers move several claims to another reviewer at once, with one reason for all of them
function BulkAssign({ selected, onDone }) {
  const [to, setTo] = useState('')
  const [reason, setReason] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')

  async function move() {
    setBusy(true)
    setError('')
    try {
      onDone(await api('/claims/bulk-assign', { method: 'POST', json: { claim_ids: selected, to_user: Number(to), reason } }))
    } catch (e) {
      setError(e.message)
      setBusy(false)
    }
  }

  return (
    <div className="bulk-bar">
      <strong>{selected.length} selected</strong>
      <ReviewerSelect value={to} onChange={setTo} />
      <input value={reason} onChange={e => setReason(e.target.value)} placeholder="Reason, for example: holiday cover" aria-label="Reason" maxLength={1000} />
      <button className="btn btn-primary" disabled={busy || !to || reason.trim().length < 5} onClick={move}>Move</button>
      <ErrorBox error={error} />
    </div>
  )
}

export default function Queue() {
  const { user } = useAuth()
  const [view, setView] = useState('review')
  const [mine, setMine] = useState(false)
  const [selected, setSelected] = useState([])
  const [moved, setMoved] = useState(null)
  const { data, error, loading, reload } = useApi(`/claims${mine ? '?mine=true' : ''}`, { poll: 15000 })
  const isManager = user.role === 'manager'

  const filter = VIEWS.find(v => v[0] === view)[2]
  const rows = (data || []).filter(filter).sort((a, b) =>
    view === 'review'
      ? (b.status === 'Escalated') - (a.status === 'Escalated') || new Date(a.created_at) - new Date(b.created_at)
      : new Date(b.created_at) - new Date(a.created_at))
  const movable = isManager ? rows.filter(c => MOVABLE.includes(c.status)).map(c => c.id) : []
  const chosen = selected.filter(id => movable.includes(id))
  const toggle = id => setSelected(chosen.includes(id) ? chosen.filter(x => x !== id) : [...chosen, id])
  const count = key => (data || []).filter(VIEWS.find(v => v[0] === key)[2]).length

  return (
    <div>
      <div className="page-head">
        <div>
          <h1>Review queue</h1>
          <p className="muted">
            {isManager
              ? 'Escalated, high-value and suspicious claims come to you. You can approve up to '
              : 'Claims assigned to you. You can approve up to '}
            {inr(user.approval_limit)}.
          </p>
        </div>
        {isManager && (
          <label className="check"><input type="checkbox" checked={mine} onChange={e => setMine(e.target.checked)} /> Only claims assigned to me</label>
        )}
      </div>
      {isManager && <DateChanges />}
      <div className="tabs tabs-line" role="tablist">
        {VIEWS.map(([key, label]) => (
          <button key={key} role="tab" aria-selected={view === key} className={view === key ? 'active' : ''} onClick={() => setView(key)}>
            {label} <span className="tab-count">{count(key)}</span>
          </button>
        ))}
      </div>
      {moved && (
        <div className="alert alert-success spaced" role="status">
          {moved.moved.length > 0 ? `Moved to ${moved.assigned_to}: ${moved.moved.join(', ')}.` : 'No claim was moved.'}
          {moved.skipped.length > 0 && ` Not moved: ${moved.skipped.map(s => `${s.claim_number} ${s.reason}`).join('; ')}.`}
        </div>
      )}
      <Card>
        {chosen.length > 0 && <BulkAssign key={chosen.length} selected={chosen} onDone={r => { setMoved(r); setSelected([]); reload(true) }} />}
        {loading && !data && <Loading />}
        <ErrorBox error={error} />
        {data && rows.length === 0 && <Empty>Nothing here right now.</Empty>}
        {rows.length > 0 && (
          <div className="table-wrap">
            <table className="table">
              <thead>
                <tr>
                  {movable.length > 0 && (
                    <th><input type="checkbox" aria-label="Select all" checked={chosen.length === movable.length}
                               onChange={e => setSelected(e.target.checked ? movable : [])} /></th>
                  )}
                  <th>Claim</th><th>Customer</th><th>Vehicle</th><th>Accident</th><th className="num">Claimed</th><th>Status</th><th>Fraud</th><th>Assigned to</th><th>Due</th><th>Received</th>
                </tr>
              </thead>
              <tbody>
                {rows.map(c => (
                  <tr key={c.id}>
                    {movable.length > 0 && (
                      <td>{movable.includes(c.id) && <input type="checkbox" aria-label={`Select ${c.claim_number}`} checked={chosen.includes(c.id)} onChange={() => toggle(c.id)} />}</td>
                    )}
                    <td><Link to={`/review/${c.id}`} className="strong">{c.claim_number}</Link></td>
                    <td>{c.customer_name}</td>
                    <td>{c.vehicle_reg_no}</td>
                    <td>{date(c.accident_date)}</td>
                    <td className="num">{inr(c.claimed_amount)}</td>
                    <td>
                      <StatusBadge status={c.status} />
                      {c.disputed && <div><Badge tone="warning">Disputed</Badge></div>}
                      {c.reopen_count > 0 && <div className="small muted">reopened</div>}
                    </td>
                    <td><RiskBadge level={c.fraud_risk} score={c.fraud_score} /></td>
                    <td>{c.assigned_to_name || <span className="muted">—</span>}</td>
                    <td><Due at={c.due_at} overdue={c.overdue} /></td>
                    <td className="muted small">{dateTime(c.created_at)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Card>
    </div>
  )
}
