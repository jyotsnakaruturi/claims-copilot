import { useState } from 'react'
import { api } from '../../api'
import { Badge, Card, Empty, ErrorBox, Loading, StatusBadge, useApi } from '../../components'
import { dateTime } from '../../format'

const TONE = { queued: 'info', running: 'info', retrying: 'warning', succeeded: 'good', failed: 'critical' }

// Every run of the automatic checks. Failed runs can be started again after the cause is fixed.
export default function Jobs() {
  const [status, setStatus] = useState('')
  const [message, setMessage] = useState('')
  const [problem, setProblem] = useState('')
  const { data, error, loading, reload } = useApi(`/admin/jobs${status ? `?status=${status}` : ''}`, { poll: 10000 })

  async function retry(job) {
    setProblem('')
    setMessage('')
    try {
      await api(`/admin/jobs/${job.id}/retry`, { method: 'POST' })
      setMessage(`The checks of ${job.claim_number} were started again.`)
      reload(true)
    } catch (e) { setProblem(e.message) }
  }

  return (
    <div>
      <div className="page-head">
        <div>
          <h1>Background jobs</h1>
          <p className="muted">Automatic claim checks. A failed check is tried again by itself; after the last attempt a person takes over.</p>
        </div>
        <label className="field inline">
          <span className="field-label">Status</span>
          <select value={status} onChange={e => setStatus(e.target.value)}>
            <option value="">All</option>
            {Object.keys(TONE).map(s => <option key={s} value={s}>{s}{data?.counts[s] ? ` (${data.counts[s]})` : ''}</option>)}
          </select>
        </label>
      </div>
      {message && <div className="alert alert-success spaced" role="status">{message}</div>}
      <ErrorBox error={problem} />
      <Card>
        {loading && !data && <Loading />}
        <ErrorBox error={error} />
        {data && data.jobs.length === 0 && <Empty>No jobs here.</Empty>}
        {data && data.jobs.length > 0 && (
          <div className="table-wrap">
            <table className="table table-compact">
              <thead><tr><th>Started</th><th>Claim</th><th>Claim status</th><th>Job</th><th className="num">Attempts</th><th className="num">Seconds</th><th>Last error</th><th /></tr></thead>
              <tbody>
                {data.jobs.map(j => (
                  <tr key={j.id}>
                    <td className="muted small nowrap">{dateTime(j.started_at || j.queued_at)}</td>
                    <td className="strong nowrap">{j.claim_number}</td>
                    <td><StatusBadge status={j.claim_status} /></td>
                    <td><Badge tone={TONE[j.status]}>{j.status}</Badge>{j.status === 'retrying' && j.next_retry_at && <div className="small muted">again at {dateTime(j.next_retry_at)}</div>}</td>
                    <td className="num">{j.attempts} of {j.max_attempts}</td>
                    <td className="num">{j.seconds == null ? '—' : Number(j.seconds).toFixed(1)}</td>
                    <td className="small details-cell">{j.last_error}</td>
                    <td>{j.status === 'failed' && <button className="btn btn-sm" onClick={() => retry(j)}>Start again</button>}</td>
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
