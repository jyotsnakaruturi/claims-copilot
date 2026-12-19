import { useState } from 'react'
import { api } from '../../api'
import { useAuth } from '../../auth'
import { Badge, Card, ErrorBox, Field, Loading, useApi } from '../../components'
import { date, inr } from '../../format'
import CustomerPolicies from './CustomerPolicies'
import { blankPolicy, ConfirmPolicy, PolicyFields, policyJson } from './PolicyForm'

const ROLES = ['customer', 'approver', 'manager', 'admin']
const blank = { full_name: '', email: '', role: 'customer', password: '', approval_limit: '100000', phone: '', date_of_birth: '' }

function UserRow({ u, me, onSaved }) {
  const [editing, setEditing] = useState(false)
  const [open, setOpen] = useState(false) // the customer's policies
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
    <>
    <tr className={u.is_active ? '' : 'row-muted'}>
      <td><strong>{u.full_name}</strong><div className="muted small">{u.email}</div></td>
      <td>{editing ? <select value={role} onChange={e => setRole(e.target.value)}>{ROLES.map(r => <option key={r}>{r}</option>)}</select> : u.role}</td>
      <td className="num">
        {editing && ['approver', 'manager'].includes(role)
          ? <input type="number" min="0" step="1000" value={limit} onChange={e => setLimit(e.target.value)} className="input-sm" />
          : u.approval_limit ? inr(u.approval_limit) : '—'}
      </td>
      <td>{u.is_active ? <Badge tone="good">Active</Badge> : <Badge tone="neutral">Inactive</Badge>}
        {u.role === 'customer' && u.active_policies === 0 && <div><Badge tone="warning">No active policy</Badge></div>}
        {u.must_change_password && <div className="muted small">has not chosen a password yet</div>}
      </td>
      <td className="muted small">{date(u.created_at)}</td>
      <td className="row-gap">
        {editing ? (
          <>
            <button className="btn btn-primary btn-sm" onClick={() => save({ role, approval_limit: ['approver', 'manager'].includes(role) ? Number(limit || 0) : null })}>Save</button>
            <button className="btn btn-ghost btn-sm" onClick={() => setEditing(false)}>Cancel</button>
          </>
        ) : (
          <>
            {u.role === 'customer' && (
              <button className="btn btn-sm" aria-expanded={open} onClick={() => setOpen(!open)}>{open ? 'Hide policies' : `Policies (${u.policies})`}</button>
            )}
            <button className="btn btn-ghost btn-sm" onClick={() => setEditing(true)}>Edit</button>
            {u.id !== me && (
              <button className="btn btn-ghost btn-sm" onClick={() => save({ is_active: !u.is_active })}>{u.is_active ? 'Deactivate' : 'Activate'}</button>
            )}
          </>
        )}
        {error && <div className="small warn-text">{error}</div>}
      </td>
    </tr>
    {open && <tr><td colSpan={6}><CustomerPolicies customer={u} onChanged={onSaved} /></td></tr>}
    </>
  )
}

export default function Users() {
  const { user } = useAuth()
  const { data, error, loading, reload } = useApi('/admin/users')
  const [form, setForm] = useState(blank)
  const [formError, setFormError] = useState('')
  const [adding, setAdding] = useState(false)
  const [policy, setPolicy] = useState(blankPolicy)
  const [checking, setChecking] = useState(false) // the dates are shown once more before a customer is saved
  const [busy, setBusy] = useState(false)
  const [saved, setSaved] = useState('')
  const isCustomer = form.role === 'customer'
  const set = k => e => { setForm({ ...form, [k]: e.target.value }); setChecking(false) }

  async function create() {
    setBusy(true)
    setFormError('')
    try {
      const r = await api('/admin/users', { method: 'POST', json: {
        ...form, approval_limit: ['approver', 'manager'].includes(form.role) ? Number(form.approval_limit) : null, phone: form.phone || null,
        date_of_birth: (isCustomer && form.date_of_birth) || null, policy: isCustomer ? policyJson(policy) : null } })
      setSaved(`${form.full_name} was added${r.policy ? ` with policy ${r.policy.policy_number}, valid ${date(r.policy.start_date)} to ${date(r.policy.end_date)}` : ''}. They choose their own password at the first login.`)
      setForm(blank)
      setPolicy(blankPolicy())
      setAdding(false)
      reload(true)
    } catch (err) { setFormError(err.message) }
    setChecking(false)
    setBusy(false)
  }

  function submit(e) {
    e.preventDefault()
    if (isCustomer) { setFormError(''); setChecking(true) } else create()
  }

  return (
    <div>
      <div className="page-head">
        <div>
          <h1>Users</h1>
          <p className="muted">Staff, customers and their policies. Only an admin can add them.</p>
        </div>
        <button className="btn btn-primary" onClick={() => { setAdding(!adding); setSaved('') }}>{adding ? 'Close' : 'Add user'}</button>
      </div>
      {saved && <div className="alert alert-success spaced" role="status">{saved}</div>}
      {adding && (
        <Card title="New user">
          <form onSubmit={submit} className="stack">
            <div className="grid-3">
              <Field label="Role"><select value={form.role} onChange={set('role')}>{ROLES.map(r => <option key={r}>{r}</option>)}</select></Field>
              <Field label="Full name"><input required minLength={2} value={form.full_name} onChange={set('full_name')} /></Field>
              <Field label="Email"><input type="email" required value={form.email} onChange={set('email')} /></Field>
              <Field label="Temporary password" hint="At least 8 characters. They must replace it at the first login."><input type="password" required minLength={8} maxLength={72} value={form.password} onChange={set('password')} autoComplete="new-password" /></Field>
              {['approver', 'manager'].includes(form.role) && (
                <Field label="Approval limit (₹)"><input type="number" min="0" step="1000" required value={form.approval_limit} onChange={set('approval_limit')} /></Field>
              )}
              <Field label="Phone (optional)"><input value={form.phone} onChange={set('phone')} /></Field>
              {isCustomer && <Field label="Date of birth (optional)"><input type="date" value={form.date_of_birth} onChange={set('date_of_birth')} /></Field>}
            </div>
            {isCustomer && (
              <>
                <h2 className="section-title">First policy</h2>
                <PolicyFields value={policy} onChange={v => { setPolicy(v); setChecking(false) }} />
              </>
            )}
            <ErrorBox error={formError} />
            {checking
              ? <ConfirmPolicy value={policy} busy={busy} yes="Yes, save customer and policy" onYes={create} onBack={() => setChecking(false)} />
              : <div><button className="btn btn-primary" disabled={busy}>{isCustomer ? 'Check the dates' : 'Create user'}</button></div>}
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
