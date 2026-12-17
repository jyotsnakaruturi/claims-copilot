import { Link } from 'react-router-dom'
import { api } from '../api'
import { useAuth } from '../auth'
import { Card, Empty, ErrorBox, Loading, useApi } from '../components'
import { dateTime } from '../format'

export default function Notifications() {
  const { user } = useAuth()
  const { data, error, loading, reload } = useApi('/notifications')

  async function markAll() {
    await api('/notifications/read-all', { method: 'POST' })
    reload(true)
  }

  const link = n => (user.role === 'customer' ? `/claims/${n.claim_id}` : `/review/${n.claim_id}`)
  return (
    <div className="narrow">
      <h1>Notifications</h1>
      <Card actions={data?.some(n => !n.is_read) && <button className="btn btn-ghost" onClick={markAll}>Mark all as read</button>}>
        {loading && <Loading />}
        <ErrorBox error={error} />
        {data && data.length === 0 && <Empty>No notifications yet.</Empty>}
        <ul className="note-list">
          {(data || []).map(n => (
            <li key={n.id} className={n.is_read ? '' : 'unread'}>
              <div>{n.message}</div>
              <div className="muted small">
                {dateTime(n.created_at)}
                {n.claim_number && <> · <Link to={link(n)}>{n.claim_number}</Link></>}
              </div>
            </li>
          ))}
        </ul>
      </Card>
    </div>
  )
}
