import { Card, ErrorBox, Loading, useApi } from '../../components'
import { dateTime } from '../../format'

const text = v => (v === null || v === undefined || v === '' ? 'empty' : typeof v === 'object' ? JSON.stringify(v) : String(v))

// "status: Pending review → Rejected"
function Changes({ before, after }) {
  const keys = [...new Set([...Object.keys(before || {}), ...Object.keys(after || {})])]
  return keys.map(k => (
    <div key={k}>{k.replaceAll('_', ' ')}: {before && k in before && <>{text(before[k])} → </>}<strong>{after && k in after ? text(after[k]) : 'removed'}</strong></div>
  ))
}

export default function AuditLog() {
  const { data, error, loading } = useApi('/admin/audit?limit=300')
  return (
    <div>
      <div className="page-head">
        <div>
          <h1>Activity</h1>
          <p className="muted">Who changed what, when and why. Newest first; entries cannot be changed.</p>
        </div>
      </div>
      <Card>
        {loading && <Loading />}
        <ErrorBox error={error} />
        {data && (
          <div className="table-wrap">
            <table className="table table-compact">
              <thead><tr><th>When</th><th>Who</th><th>Action</th><th>Item</th><th>Change</th><th>Why</th></tr></thead>
              <tbody>
                {data.map(a => (
                  <tr key={a.id}>
                    <td className="muted small nowrap">{dateTime(a.created_at)}</td>
                    <td>{a.actor}{a.actor_role && <div className="muted small">{a.actor_role}</div>}</td>
                    <td>{a.action.replaceAll('_', ' ')}</td>
                    <td className="nowrap">{a.claim_number || `${a.entity_type}${a.entity_id ? ` #${a.entity_id}` : ''}`}</td>
                    <td className="small details-cell"><Changes before={a.before} after={a.after} /></td>
                    <td className="small details-cell">{a.reason}</td>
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
