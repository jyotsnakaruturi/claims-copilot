import { BarList, ChartCard, Columns, StatTile } from '../../charts'
import { useState } from 'react'
import { Link } from 'react-router-dom'
import { download } from '../../api'
import { useAuth } from '../../auth'
import { Badge, Card, Due, ErrorBox, Loading, StatusBadge, useApi } from '../../components'
import { RULE_LABELS, inr, inrShort, num, today } from '../../format'

function lastTwelveMonths(monthly) {
  const byMonth = Object.fromEntries(monthly.map(m => [m.month, m]))
  const out = []
  const d = new Date()
  d.setDate(1)
  d.setMonth(d.getMonth() - 11)
  for (let i = 0; i < 12; i++) {
    const key = `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}`
    const label = d.toLocaleDateString('en-IN', { month: 'short', year: '2-digit' })
    out.push({ key, label, claims: byMonth[key]?.claims || 0, paid: Number(byMonth[key]?.paid || 0) })
    d.setMonth(d.getMonth() + 1)
  }
  return out
}

function ExportButton() {
  const [error, setError] = useState('')
  const save = path => download(path, `claims-${today()}.csv`).then(() => setError('')).catch(e => setError(e.message))
  return (
    <div className="row-gap">
      <button className="btn" onClick={() => save('/reports/claims.csv')} title="Names, policy and vehicle numbers are masked">Export CSV (masked)</button>
      <button className="btn" onClick={() => save('/reports/claims.csv?overdue=true')}>Overdue only</button>
      <ErrorBox error={error} />
    </div>
  )
}

export default function Reports() {
  const { user } = useAuth()
  const { data, error, loading } = useApi('/reports/summary', { poll: 30000 })
  if (loading && !data) return <Loading />
  if (error) return <ErrorBox error={error} />

  const { totals, by_status, engine, failed_rules, fraud, monthly, reviewers, sla, overdue_claims: overdue } = data
  const decided = engine.auto_approved + engine.human_review
  const autoShare = decided ? Math.round((engine.auto_approved / decided) * 100) : 0
  const months = lastTwelveMonths(monthly)
  const fraudOrder = ['Low', 'Medium', 'High'].map(level => ({ level, claims: fraud.find(f => f.risk_level === level)?.claims || 0 }))

  return (
    <div>
      <div className="page-head">
        <div>
          <h1>Reports</h1>
          <p className="muted">All claims of your company. Amounts in rupees.</p>
        </div>
        <ExportButton />
      </div>

      <div className="stat-row">
        <StatTile label="Claims received" value={num(totals.claims)} note={`${inrShort(totals.claimed)} claimed`} />
        <StatTile label="Paid out" value={inrShort(totals.paid)} note={`${num(totals.payments)} payments`} />
        <StatTile label="Settled automatically" value={`${autoShare}%`} note={`${engine.auto_approved} of ${decided} claims checked by the rules`} />
        <StatTile label="Waiting for review" value={num(totals.waiting_review)} note="Pending review or escalated" />
        <StatTile label="Waiting for documents" value={num(totals.awaiting_documents)} note="Asked the customer" />
      </div>

      <div className="stat-row">
        <StatTile label="Reviews overdue" value={num(sla.review_overdue)} note={`Limit ${sla.review_hours} h, escalated ${sla.escalated_hours} h`} />
        <StatTile label="Due within 12 hours" value={num(sla.review_due_soon)} note={`${num(sla.unassigned)} without a reviewer`} />
        <StatTile label="Documents overdue" value={num(sla.documents_overdue)} note="Customer has not answered in time" />
        <StatTile label="Decided in time" value={sla.reviewed ? `${sla.within_sla_percent}%` : '—'} note={sla.reviewed ? `${sla.average_hours} h on average, ${sla.reviewed} reviewed` : 'No reviews yet'} />
        <StatTile label="Open disputes" value={num(sla.open_disputes)} note={`${num(sla.payments_unconfirmed)} payments without a receipt yet`} />
      </div>

      {overdue.length > 0 && (
        <Card title="Overdue claims" actions={<Badge tone="critical">{overdue.length}</Badge>}>
          <div className="table-wrap">
            <table className="table table-compact">
              <thead><tr><th>Claim</th><th>Status</th><th className="num">Claimed</th><th>Assigned to</th><th>Late</th></tr></thead>
              <tbody>
                {overdue.map(c => (
                  <tr key={c.id}>
                    <td>{user.role === 'manager' ? <Link to={`/review/${c.id}`} className="strong">{c.claim_number}</Link> : c.claim_number}</td>
                    <td><StatusBadge status={c.status} /></td>
                    <td className="num">{inr(c.claimed_amount)}</td>
                    <td>{c.assigned_to_name || '—'}</td>
                    <td><Due at={c.due_at} overdue /></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </Card>
      )}

      <div className="grid-2 align-start">
        <ChartCard title="Claims by status" subtitle="Number of claims, largest first"
                   table={{ columns: ['Status', 'Claims', 'Claimed'], rows: by_status.map(s => [s.status, s.claims, inr(s.amount)]) }}>
          <BarList items={by_status.map(s => ({ label: s.status, value: s.claims, tooltip: `${s.claims} claims · ${inr(s.amount)} claimed` }))} />
        </ChartCard>

        <ChartCard title="Why claims went to human review" subtitle="Rules that failed, counted per claim (a claim can fail several)"
                   table={{ columns: ['Rule', 'Claims'], rows: failed_rules.map(r => [RULE_LABELS[r.rule] || r.rule, r.claims]) }}>
          <BarList items={failed_rules.map(r => ({ label: RULE_LABELS[r.rule] || r.rule, value: r.claims, tooltip: `${r.claims} claims failed: ${RULE_LABELS[r.rule] || r.rule}` }))} />
        </ChartCard>

        <ChartCard title="Claims per month" subtitle="By the date the claim was received, last 12 months"
                   table={{ columns: ['Month', 'Claims'], rows: months.map(m => [m.label, m.claims]) }}>
          <Columns items={months.map(m => ({ label: m.label, value: m.claims, tooltip: `${m.claims} claims` }))} tick={v => num(v)} />
        </ChartCard>

        <ChartCard title="Paid out per month" subtitle="Completed payments, by the month the claim was received"
                   table={{ columns: ['Month', 'Paid'], rows: months.map(m => [m.label, inr(m.paid)]) }}>
          <Columns items={months.map(m => ({ label: m.label, value: m.paid, tooltip: inr(m.paid) }))} tick={v => inrShort(v)} />
        </ChartCard>

        <ChartCard title="Fraud risk of scored claims" subtitle={`Score below 30 is Low, 30 to 59 Medium, 60 or more High; a signal for review only${data.not_scored ? `. ${data.not_scored} not scored yet` : ''}`}
                   table={{ columns: ['Risk level', 'Claims'], rows: fraudOrder.map(f => [f.level, f.claims]) }}>
          <BarList items={fraudOrder.map(f => ({ label: `${f.level} risk`, value: f.claims, tooltip: `${f.claims} claims with ${f.level.toLowerCase()} risk` }))} />
        </ChartCard>

        <Card title="Reviewer workload">
          <div className="table-wrap"><table className="table table-compact">
            <thead><tr><th>Reviewer</th><th>Role</th><th className="num">Open claims</th><th className="num">Overdue</th><th className="num">Decisions made</th></tr></thead>
            <tbody>
              {reviewers.map(r => (
                <tr key={r.full_name}><td>{r.full_name}</td><td>{r.role}</td><td className="num">{r.open_claims}</td><td className={`num ${r.overdue ? 'warn-text strong' : ''}`}>{r.overdue}</td><td className="num">{r.decisions}</td></tr>
              ))}
            </tbody>
          </table></div>
        </Card>
      </div>
    </div>
  )
}
