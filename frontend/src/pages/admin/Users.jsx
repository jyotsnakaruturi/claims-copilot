import { useState } from 'react'
import { api } from '../../api'
import { useAuth } from '../../auth'
import { Badge, Card, ErrorBox, Field, Loading, useApi } from '../../components'
import { date, inr } from '../../format'

const ROLES = ['customer', 'approver', 'manager', 'admin']
const blank = { full_name: '', email: '', role: 'approver', password: '', approval_limit: '100000', phone: '' }

function UserRow({ u, me, onSaved }) {
  const [editing, setEditing] = useState(false)
  const [role, setRole] = useState(u.role)
  const [limit, setLimit] = useState(u.approval_limit ?? '')
  const [error, setError] = useState('')

  async function save(changes) {
    setError('')
    try {
      await api(`/admin/users/${u.id}`, { method: 'PATCH', json: changes })
      setEditing(false)
      onSaved()
    } catch (e) { setError(e.message) }
  }

  return (
    <tr className={u.is_active ? '' : 'row-muted'}>
      <td><strong>{u.full_name}</strong><div className="muted small">{u.email}</div></td>
      <td>{editing ? <select value={role} onChange={e => setRole(e.target.value)}>{ROLES.map(r => <option key={r}>{r}</option>)}</select> : u.role}</td>
      <td className="num">
        {editing && ['approver', 'manager'].includes(role)
          ? <input type="number" min="0" step="1000" value={limit} onChange={e => setLimit(e.target.value)} className="input-sm" />
          : u.approval_limit ? inr(u.approval_limit) : '—'}
      </td>
      <td>{u.is_active ? <Badge tone="good">Active</Badge> : <Badge tone="neutral">Inactive</Badge>}</td>
      <td className="muted small">{date(u.created_at)}</td>
      <td className="row-gap">
        {editing ? (
          <>
            <button className="btn btn-primary btn-sm" onClick={() => save({ role, approval_limit: ['approver', 'manager'].includes(role) ? Number(limit || 0) : null })}>Save</button>
            <button className="btn btn-ghost btn-sm" onClick={() => setEditing(false)}>Cancel</button>
          </>
        ) : (
          <>
            <button className="btn btn-ghost btn-sm" onClick={() => setEditing(true)}>Edit</button>
            {u.id !== me && (
              <button className="btn btn-ghost btn-sm" onClick={() => save({ is_active: !u.is_active })}>{u.is_active ? 'Deactivate' : 'Activate'}</button>
            )}
          </>
        )}
        {error && <div className="small warn-text">{error}</div>}
      </td>
    </tr>
  )
}

export default function Users() {
  const { user } = useAuth()
  const { data, error, loading, reload } = useApi('/admin/users')
  const [form, setForm] = useState(blank)
  const [formError, setFormError] = useState('')
  const [adding, setAdding] = useState(false)
  const set = k => e => setForm({ ...form, [k]: e.target.value })

  async function create(e) {
    e.preventDefault()
    setFormError('')
    try {
      await api('/admin/users', { method: 'POST', json: { ...form, approval_limit: ['approver', 'manager'].includes(form.role) ? Number(form.approval_limit) : null, phone: form.phone || null } })
      setForm(blank)
      setAdding(false)
      reload(true)
    } catch (err) { setFormError(err.message) }
  }

  return (
    <div>
      <div className="page-head">
        <div>
          <h1>Users</h1>
          <p className="muted">Staff accounts and approval limits. Customers create their own accounts.</p>
        </div>
        <button className="btn btn-primary" onClick={() => setAdding(!adding)}>{adding ? 'Close' : 'Add user'}</button>
      </div>
      {adding && (
        <Card title="New user">
          <form onSubmit={create} className="stack">
            <div className="grid-3">
              <Field label="Full name"><input required minLength={2} value={form.full_name} onChange={set('full_name')} /></Field>
              <Field label="Email"><input type="email" required value={form.email} onChange={set('email')} /></Field>
              <Field label="Temporary password" hint="At least 8 characters"><input type="password" required minLength={8} value={form.password} onChange={set('password')} autoComplete="new-password" /></Field>
              <Field label="Role"><select value={form.role} onChange={set('role')}>{ROLES.map(r => <option key={r}>{r}</option>)}</select></Field>
              {['approver', 'manager'].includes(form.role) && (
                <Field label="Approval limit (₹)"><input type="number" min="0" step="1000" required value={form.approval_limit} onChange={set('approval_limit')} /></Field>
              )}
              <Field label="Phone (optional)"><input value={form.phone} onChange={set('phone')} /></Field>
            </div>
            <ErrorBox error={formError} />
            <div><button className="btn btn-primary">Create user</button></div>
          </form>
        </Card>
      )}
      <Card>
        {loading && <Loading />}
        <ErrorBox error={error} />
        {data && (
          <div className="table-wrap">
            <table className="table">
              <thead><tr><th>User</th><th>Role</th><th className="num">Approval limit</th><th>Status</th><th>Since</th><th></th></tr></thead>
              <tbody>{data.map(u => <UserRow key={u.id} u={u} me={user.id} onSaved={() => reload(true)} />)}</tbody>
            </table>
          </div>
        )}
      </Card>
    </div>
  )
}
