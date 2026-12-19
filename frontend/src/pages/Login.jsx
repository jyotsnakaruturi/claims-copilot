import { useState } from 'react'
import { useNavigate, useSearchParams } from 'react-router-dom'
import { useAuth } from '../auth'
import { ErrorBox, Field } from '../components'
import { ROLE_HOME } from '../format'

// Demo accounts are listed only in development builds (npm run dev), never in production.
const DEMO_ACCOUNTS = import.meta.env.DEV
  ? [['customer@example.com', 'Customer'], ['approver@example.com', 'Approver'],
     ['manager@example.com', 'Manager'], ['admin@example.com', 'Admin']]
  : []

// Nobody can create an account here: an admin adds staff, and customers together with their policy.
export default function Login() {
  const { login } = useAuth()
  const navigate = useNavigate()
  const [params] = useSearchParams()
  const [form, setForm] = useState({ email: '', password: '' })
  const [error, setError] = useState(params.get('expired') ? 'Your session has ended. Please log in again.' : '')
  const [busy, setBusy] = useState(false)
  const set = k => e => setForm({ ...form, [k]: e.target.value })

  async function submit(e) {
    e.preventDefault()
    setBusy(true)
    setError('')
    try {
      const user = await login(form.email.trim(), form.password)
      navigate(user.must_change_password ? '/password' : ROLE_HOME[user.role], { replace: true })
    } catch (err) {
      setError(err.message)
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="login-wrap">
      <div className="login-card">
        <div className="brand brand-lg"><span className="brand-mark" aria-hidden="true">✓</span> Claims Copilot</div>
        <p className="muted">Motor insurance claims: submit, track and review.</p>
        <form onSubmit={submit} className="stack">
          <Field label="Email"><input type="email" required value={form.email} onChange={set('email')} autoComplete="email" /></Field>
          <Field label="Password"><input type="password" required value={form.password} onChange={set('password')} autoComplete="current-password" /></Field>
          <ErrorBox error={error} />
          <button className="btn btn-primary btn-block" disabled={busy}>{busy ? 'Please wait…' : 'Log in'}</button>
        </form>
        <p className="muted small spaced-top">New customer? Your insurer creates your account together with your policy.</p>
        {DEMO_ACCOUNTS.length > 0 && (
          <div className="demo-accounts">
            <span className="muted small">Demo accounts (local development only, password Demo@1234):</span>
            <div className="chip-row">
              {DEMO_ACCOUNTS.map(([email, label]) => (
                <button key={email} type="button" className="chip" onClick={() => setForm({ email, password: '' })}>{label}</button>
              ))}
            </div>
          </div>
        )}
      </div>
    </div>
  )
}
