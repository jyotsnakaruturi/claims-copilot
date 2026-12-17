import { BarList, ChartCard, Columns, StatTile } from '../../charts'
import { Card, ErrorBox, Loading, useApi } from '../../components'
import { RULE_LABELS, inr, inrShort, num } from '../../format'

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

export default function Reports() {
  const { data, error, loading } = useApi('/reports/summary', { poll: 30000 })
  if (loading && !data) return <Loading />
  if (error) return <ErrorBox error={error} />

  const { totals, by_status, engine, failed_rules, fraud, monthly, reviewers } = data
  const decided = engine.auto_approved + engine.human_review
  const autoShare = decided ? Math.round((engine.auto_approved / decided) * 100) : 0
  const months = lastTwelveMonths(monthly)
  const fraudOrder = ['Low', 'Medium', 'High'].map(level => ({ level, claims: fraud.find(f => f.risk_level === level)?.claims || 0 }))

  return (
    <div>
      <div className="page-head">
        <div>
          <h1>Reports</h1>
          <p className="muted">All claims in the system. Amounts in rupees.</p>
        </div>
      </div>

      <div className="stat-row">
        <StatTile label="Claims received" value={num(totals.claims)} note={`${inrShort(totals.claimed)} claimed`} />
        <StatTile label="Paid out" value={inrShort(totals.paid)} note={`${num(totals.payments)} payments`} />
        <StatTile label="Settled automatically" value={`${autoShare}%`} note={`${engine.auto_approved} of ${decided} claims checked by the rules`} />
        <StatTile label="Waiting for review" value={num(totals.waiting_review)} note="Pending review or escalated" />
        <StatTile label="Waiting for documents" value={num(totals.awaiting_documents)} note="Asked the customer" />
      </div>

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

        <ChartCard title="Fraud risk of scored claims" subtitle="From the fraud model; a signal for review only"
                   table={{ columns: ['Risk level', 'Claims'], rows: fraudOrder.map(f => [f.level, f.claims]) }}>
          <BarList items={fraudOrder.map(f => ({ label: `${f.level} risk`, value: f.claims, tooltip: `${f.claims} claims with ${f.level.toLowerCase()} risk` }))} />
        </ChartCard>

        <Card title="Reviewer workload">
          <table className="table table-compact">
            <thead><tr><th>Reviewer</th><th>Role</th><th className="num">Open claims</th><th className="num">Decisions made</th></tr></thead>
            <tbody>
              {reviewers.map(r => (
                <tr key={r.full_name}><td>{r.full_name}</td><td>{r.role}</td><td className="num">{r.open_claims}</td><td className="num">{r.decisions}</td></tr>
              ))}
            </tbody>
          </table>
        </Card>
      </div>
    </div>
  )
}
