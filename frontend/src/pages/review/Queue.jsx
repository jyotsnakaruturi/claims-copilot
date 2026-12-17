import { useState } from 'react'
import { Link } from 'react-router-dom'
import { useAuth } from '../../auth'
import { Card, Empty, ErrorBox, Loading, RiskBadge, StatusBadge, useApi } from '../../components'
import { date, dateTime, inr } from '../../format'

const VIEWS = [
  ['review', 'Waiting for review', c => ['Pending review', 'Escalated'].includes(c.status)],
  ['documents', 'Awaiting documents', c => c.status === 'Awaiting documents'],
  ['done', 'Decided', c => ['Approved', 'Payment initiated', 'Paid', 'Rejected', 'Closed'].includes(c.status)],
  ['all', 'All', () => true],
]

export default function Queue() {
  const { user } = useAuth()
  const [view, setView] = useState('review')
  const [mine, setMine] = useState(false)
  const { data, error, loading } = useApi(`/claims${mine ? '?mine=true' : ''}`, { poll: 15000 })

  const filter = VIEWS.find(v => v[0] === view)[2]
  const rows = (data || []).filter(filter).sort((a, b) =>
    view === 'review'
      ? (b.status === 'Escalated') - (a.status === 'Escalated') || new Date(a.created_at) - new Date(b.created_at)
      : new Date(b.created_at) - new Date(a.created_at))
  const count = key => (data || []).filter(VIEWS.find(v => v[0] === key)[2]).length

  return (
    <div>
      <div className="page-head">
        <div>
          <h1>Review queue</h1>
          <p className="muted">
            {user.role === 'manager'
              ? 'Escalated, high-value and suspicious claims come to you. You can approve up to '
              : 'Claims assigned to you. You can approve up to '}
            {inr(user.approval_limit)}.
          </p>
        </div>
        {user.role === 'manager' && (
          <label className="check"><input type="checkbox" checked={mine} onChange={e => setMine(e.target.checked)} /> Only claims assigned to me</label>
        )}
      </div>
      <div className="tabs tabs-line" role="tablist">
        {VIEWS.map(([key, label]) => (
          <button key={key} role="tab" aria-selected={view === key} className={view === key ? 'active' : ''} onClick={() => setView(key)}>
            {label} <span className="tab-count">{count(key)}</span>
          </button>
        ))}
      </div>
      <Card>
        {loading && !data && <Loading />}
        <ErrorBox error={error} />
        {data && rows.length === 0 && <Empty>Nothing here right now.</Empty>}
        {rows.length > 0 && (
          <div className="table-wrap">
            <table className="table">
              <thead>
                <tr><th>Claim</th><th>Customer</th><th>Vehicle</th><th>Accident</th><th className="num">Claimed</th><th>Status</th><th>Fraud</th><th>Assigned to</th><th>Received</th></tr>
              </thead>
              <tbody>
                {rows.map(c => (
                  <tr key={c.id}>
                    <td><Link to={`/review/${c.id}`} className="strong">{c.claim_number}</Link></td>
                    <td>{c.customer_name}</td>
                    <td>{c.vehicle_reg_no}</td>
                    <td>{date(c.accident_date)}</td>
                    <td className="num">{inr(c.claimed_amount)}</td>
                    <td><StatusBadge status={c.status} /></td>
                    <td>{c.fraud_risk ? <RiskBadge level={c.fraud_risk} /> : <span className="muted small">—</span>}</td>
                    <td>{c.assigned_to_name || <span className="muted">—</span>}</td>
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
