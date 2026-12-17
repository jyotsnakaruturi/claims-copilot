import { useState } from 'react'
import { Card, ErrorBox, Loading, useApi } from '../../components'
import { dateTime } from '../../format'

const ACTIONS = ['', 'login', 'login_failed', 'registered', 'claim_submitted', 'document_uploaded', 'workflow_started',
  'document_processed', 'policy_checked', 'duplicates_checked', 'fraud_scored', 'summary_written', 'decision_recorded',
  'workflow_failed', 'documents_requested', 'claim_approved', 'claim_rejected', 'claim_escalated', 'payment_completed',
  'payment_repeat_request', 'fields_corrected', 'reprocess_requested', 'user_created', 'user_updated']

export default function AuditLog() {
  const [action, setAction] = useState('')
  const { data, error, loading } = useApi(`/admin/audit?limit=300${action ? `&action=${action}` : ''}`)
  return (
    <div>
      <div className="page-head">
        <div>
          <h1>Activity</h1>
          <p className="muted">Every login, upload, decision and payment, newest first.</p>
        </div>
        <label className="field inline">
          <span className="field-label">Action</span>
          <select value={action} onChange={e => setAction(e.target.value)}>
            {ACTIONS.map(a => <option key={a} value={a}>{a ? a.replaceAll('_', ' ') : 'All actions'}</option>)}
          </select>
        </label>
      </div>
      <Card>
        {loading && <Loading />}
        <ErrorBox error={error} />
        {data && (
          <div className="table-wrap">
            <table className="table table-compact">
              <thead><tr><th>When</th><th>Who</th><th>Action</th><th>Item</th><th>Details</th></tr></thead>
              <tbody>
                {data.map(a => (
                  <tr key={a.id}>
                    <td className="muted small nowrap">{dateTime(a.created_at)}</td>
                    <td>{a.actor}</td>
                    <td>{a.action.replaceAll('_', ' ')}</td>
                    <td className="nowrap">{a.entity_type}{a.entity_id ? ` #${a.entity_id}` : ''}</td>
                    <td className="small mono details-cell">{a.details ? JSON.stringify(a.details) : ''}</td>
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
