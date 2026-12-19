import { useState } from 'react'
import { Card, ErrorBox, Loading, useApi } from '../../components'
import { dateTime, versionTexts } from '../../format'

const ACTIONS = ['', 'login', 'login_failed', 'registered', 'claim_submitted', 'document_uploaded', 'workflow_started',
  'document_processed', 'policy_checked', 'duplicates_checked', 'fraud_scored', 'summary_written', 'decision_recorded',
  'workflow_failed', 'documents_requested', 'claim_approved', 'claim_rejected', 'claim_escalated', 'payment_completed',
  'payment_repeat_request', 'fields_corrected', 'reprocess_requested', 'user_created', 'user_updated', 'claim_assigned',
  'duplicate_reviewed', 'claim_disputed', 'dispute_declined', 'claim_reopened', 'decision_upheld', 'duplicate_submission',
  'payment_unconfirmed', 'documents_overdue', 'fraud_score_unavailable', 'job_retried', 'claims_exported', 'password_changed',
  'policy_added', 'policy_dates_corrected', 'policy_dates_requested', 'policy_dates_declined']

const text = v => (v === null || v === undefined || v === '' ? 'empty' : typeof v === 'object' ? JSON.stringify(v) : String(v))

// "status: Pending review → Rejected"
function Changes({ before, after }) {
  const keys = [...new Set([...Object.keys(before || {}), ...Object.keys(after || {})])]
  return keys.map(k => (
    <div key={k}>{k.replaceAll('_', ' ')}: {before && k in before && <>{text(before[k])} → </>}<strong>{after && k in after ? text(after[k]) : 'removed'}</strong></div>
  ))
}

const Versions = ({ versions }) => versionTexts(versions).map(v => <div key={v} className="nowrap">{v}</div>)

export default function AuditLog() {
  const [action, setAction] = useState('')
  const [claim, setClaim] = useState('')
  const query = new URLSearchParams({ limit: 300, ...(action && { action }), ...(claim.trim() && { claim: claim.trim() }) })
  const { data, error, loading } = useApi(`/admin/audit?${query}`)
  return (
    <div>
      <div className="page-head">
        <div>
          <h1>Activity</h1>
          <p className="muted">Who changed what, when and why, with the policy and model versions behind each decision. Newest first; entries cannot be changed.</p>
        </div>
        <div className="row-gap">
        <label className="field inline">
          <span className="field-label">Claim number</span>
          <input value={claim} onChange={e => setClaim(e.target.value)} placeholder="CLM-2026-000012" />
        </label>
        <label className="field inline">
          <span className="field-label">Action</span>
          <select value={action} onChange={e => setAction(e.target.value)}>
            {ACTIONS.map(a => <option key={a} value={a}>{a ? a.replaceAll('_', ' ') : 'All actions'}</option>)}
          </select>
        </label>
        </div>
      </div>
      <Card>
        {loading && <Loading />}
        <ErrorBox error={error} />
        {data && (
          <div className="table-wrap">
            <table className="table table-compact">
              <thead><tr><th>When</th><th>Who</th><th>Action</th><th>Item</th><th>Change</th><th>Why</th><th>Versions and details</th></tr></thead>
              <tbody>
                {data.map(a => (
                  <tr key={a.id}>
                    <td className="muted small nowrap">{dateTime(a.created_at)}</td>
                    <td>{a.actor}{a.actor_role && <div className="muted small">{a.actor_role}</div>}</td>
                    <td>{a.action.replaceAll('_', ' ')}</td>
                    <td className="nowrap">{a.claim_number || `${a.entity_type}${a.entity_id ? ` #${a.entity_id}` : ''}`}</td>
                    <td className="small details-cell"><Changes before={a.before} after={a.after} /></td>
                    <td className="small details-cell">{a.reason}</td>
                    <td className="small details-cell">
                      <Versions versions={a.versions} />
                      {a.details && a.details.model !== 'template' && <details><summary className="muted">Details</summary><span className="mono">{JSON.stringify(a.details)}</span></details>}
                    </td>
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
