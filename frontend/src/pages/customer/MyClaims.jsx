import { Link } from 'react-router-dom'
import { Badge, Card, Empty, ErrorBox, Loading, StatusBadge, useApi } from '../../components'
import { POLICY_STATUS_TONE, date, dueText, inr, nice, policyTitle } from '../../format'

export default function MyClaims() {
  const claims = useApi('/claims', { poll: 10000 })
  const policies = useApi('/policies')

  return (
    <div>
      <div className="page-head">
        <div>
          <h1>My claims</h1>
          <p className="muted">Track your motor claims. We update the status here and in your notifications.</p>
        </div>
        <Link to="/claims/new" className="btn btn-primary">New claim</Link>
      </div>

      <Card>
        {claims.loading && <Loading />}
        <ErrorBox error={claims.error} />
        {claims.data && claims.data.length === 0 && <Empty>No claims yet. Start one with “New claim”.</Empty>}
        {claims.data && claims.data.length > 0 && (
          <div className="table-wrap">
            <table className="table">
              <thead>
                <tr><th>Claim</th><th>Vehicle</th><th>Accident</th><th className="num">Claimed</th><th>Status</th><th className="num">Paid</th></tr>
              </thead>
              <tbody>
                {claims.data.map(c => (
                  <tr key={c.id}>
                    <td><Link to={`/claims/${c.id}`} className="strong">{c.claim_number}</Link></td>
                    <td>{c.vehicle_reg_no}</td>
                    <td>{date(c.accident_date)}</td>
                    <td className="num">{inr(c.claimed_amount)}</td>
                    <td><StatusBadge status={c.status} />{c.due_at && <div className="small warn-text">{dueText(c.due_at)}</div>}</td>
                    <td className="num">{c.paid_amount ? inr(c.paid_amount) : '—'}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Card>

      <Card title="My policies">
        {policies.loading && <Loading />}
        {policies.data && policies.data.length === 0 && <Empty>No policies are linked to your account yet. Please contact your insurer.</Empty>}
        <div className="policy-grid">
          {(policies.data || []).map(p => (
            <div key={p.id} className={`policy-tile ${p.status !== 'active' ? 'inactive' : ''}`}>
              <div className="policy-top">
                <strong>{policyTitle(p)}</strong>
                <Badge tone={POLICY_STATUS_TONE[p.status]}>{nice(p.status)}</Badge>
              </div>
              <div className="muted small">{p.policy_number} · {p.vehicle_make} {p.vehicle_model} · {p.vehicle_reg_no}</div>
              <div className="small">{nice(p.policy_type)} · {date(p.start_date)} – {date(p.end_date)}</div>
              <div className="small">Deductible {inr(p.deductible)} · Remaining cover {inr(p.remaining_limit)}</div>
            </div>
          ))}
        </div>
        <p className="muted small spaced-top">To add a vehicle or renew a policy, or if a date is wrong, contact your insurer. Only they can change your policies.</p>
      </Card>
    </div>
  )
}
