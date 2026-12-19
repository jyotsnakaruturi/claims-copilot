import { Card, ErrorBox, Loading, useApi } from '../../components'

const EXPLAIN = {
  AUTO_APPROVE_LIMIT: 'Claims up to this amount (₹) can be approved automatically if every rule passes.',
  FRAUD_REVIEW_SCORE: 'Fraud scores (0-100) at or above this go to human review; lower scores pass.',
  FRAUD_HIGH_SCORE: 'Fraud scores at or above this are shown as High risk and go to a manager.',
  MIN_FIELD_CONFIDENCE: 'Values read from a document with less confidence than this are flagged for a person to check.',
  HISTORY_MAX_CLAIMS_PER_YEAR: 'This many other claims by a customer in 12 months sends a claim to review.',
  FRAUD_SERVICE_ENABLED: 'When off, no claim is auto-approved (all go to review).',
  REVIEW_SLA_HOURS: 'A claim waiting for a reviewer longer than this is overdue.',
  ESCALATED_SLA_HOURS: 'An escalated claim waiting for a manager longer than this is overdue.',
  DOCUMENT_DUE_DAYS: 'Days a customer gets to send documents, unless the reviewer sets another date.',
  FRAUD_SERVICE: 'Where the fraud model runs: the fraud microservice or inside the API.',
  PAYMENT_GATEWAY: 'Where payments go: the (simulated) payment microservice or inside the API.',
  JOB_MAX_ATTEMPTS: 'How often a failed background job is tried before a person takes over.',
  WORKFLOW_MODE: 'celery = background worker; inline = inside the API process.',
  SUMMARY_PROVIDERS: 'Models tried in order for reviewer summaries.',
  CHAT_PROVIDERS: 'Models tried in order for the customer assistant and policy questions.',
  EMBEDDING_MODEL: 'Model that turns policy clauses into vectors for search.',
}

export default function Settings() {
  const { data, error, loading } = useApi('/admin/settings')
  return (
    <div className="narrow">
      <h1>Rules and settings</h1>
      <p className="muted">These are set in the server's .env file. Changing one needs a restart of the API and worker, and is recorded in the deployment history.</p>
      <Card>
        {loading && <Loading />}
        <ErrorBox error={error} />
        {data && (
          <table className="table">
            <tbody>
              {Object.entries(data).map(([k, v]) => (
                <tr key={k}>
                  <td><code>{k}</code><div className="muted small">{EXPLAIN[k]}</div></td>
                  <td className="num strong">{Array.isArray(v) ? v.join(', ') : String(v)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </Card>
    </div>
  )
}
