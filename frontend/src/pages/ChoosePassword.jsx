import { useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { useAuth } from '../auth'
import { ErrorBox, Field } from '../components'
import { ROLE_HOME } from '../format'

// First login: the password an admin typed in is replaced by the person's own. Nothing else opens before that.
export default function ChoosePassword() {
  const { user, changePassword, logout } = useAuth()
  const navigate = useNavigate()
  const [form, setForm] = useState({ current: '', next: '', again: '' })
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const set = k => e => setForm({ ...form, [k]: e.target.value })

  async function submit(e) {
    e.preventDefault()
    if (form.next !== form.again) { setError('The two new passwords are not the same'); return }
    setBusy(true)
    setError('')
    try {
      await changePassword(form.current, form.next)
      navigate(ROLE_HOME[user.role], { replace: true })
    } catch (err) {
      setError(err.message)
      setBusy(false)
    }
  }

  return (
    <div className="login-wrap">
      <div className="login-card">
        <div className="brand brand-lg"><span className="brand-mark" aria-hidden="true">✓</span> Claims Copilot</div>
        <h1 className="spaced-top">Choose your own password</h1>
        <p className="muted">Welcome, {user.full_name}. Your first password was set by an administrator. Please replace it, so that only you know it.</p>
        <form onSubmit={submit} className="stack">
          <Field label="Temporary password"><input type="password" required value={form.current} onChange={set('current')} autoComplete="current-password" /></Field>
          <Field label="New password" hint="At least 8 characters"><input type="password" required minLength={8} maxLength={72} value={form.next} onChange={set('next')} autoComplete="new-password" /></Field>
          <Field label="New password again"><input type="password" required minLength={8} maxLength={72} value={form.again} onChange={set('again')} autoComplete="new-password" /></Field>
          <ErrorBox error={error} />
          <button className="btn btn-primary btn-block" disabled={busy}>{busy ? 'Please wait…' : 'Save and continue'}</button>
          <button type="button" className="btn btn-ghost btn-block" onClick={() => { logout(); navigate('/login') }}>Log out</button>
        </form>
      </div>
    </div>
  )
}
