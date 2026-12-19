import { useEffect, useState } from 'react'
import { useNavigate, useSearchParams } from 'react-router-dom'
import { api } from '../api'
import { useAuth } from '../auth'
import { ErrorBox, Field } from '../components'
import { ROLE_HOME } from '../format'

// Demo accounts are listed only in development builds (npm run dev), never in production.
const DEMO_ACCOUNTS = import.meta.env.DEV
  ? [['customer@example.com', 'Customer'], ['approver@example.com', 'Approver'],
     ['manager@example.com', 'Manager'], ['admin@example.com', 'Admin']]
  : []

export default function Login() {
  const { login, register } = useAuth()
  const navigate = useNavigate()
  const [params] = useSearchParams()
  const [mode, setMode] = useState('login')
  const [form, setForm] = useState({ email: '', password: '', full_name: '', phone: '', date_of_birth: '', insurer: '' })
  const [insurers, setInsurers] = useState([])
  const [error, setError] = useState(params.get('expired') ? 'Your session has ended. Please log in again.' : '')
  const [busy, setBusy] = useState(false)
  const set = k => e => setForm({ ...form, [k]: e.target.value })

  useEffect(() => {
    if (mode === 'register') api('/auth/insurers').then(setInsurers).catch(err => setError(err.message))
  }, [mode])

  async function submit(e) {
    e.preventDefault()
    setBusy(true)
    setError('')
    try {
      const user = mode === 'login'
        ? await login(form.email.trim(), form.password)
        : await register({ full_name: form.full_name, email: form.email.trim(), password: form.password,
                           phone: form.phone || null, date_of_birth: form.date_of_birth || null, insurer: form.insurer || null })
      navigate(ROLE_HOME[user.role], { replace: true })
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
        <div className="tabs" role="tablist">
          <button role="tab" aria-selected={mode === 'login'} className={mode === 'login' ? 'active' : ''} onClick={() => setMode('login')}>Log in</button>
          <button role="tab" aria-selected={mode === 'register'} className={mode === 'register' ? 'active' : ''} onClick={() => setMode('register')}>Create account</button>
        </div>
        <form onSubmit={submit} className="stack">
          {mode === 'register' && (
            <Field label="Full name"><input required minLength={2} value={form.full_name} onChange={set('full_name')} autoComplete="name" /></Field>
          )}
          {mode === 'register' && insurers.length > 1 && (
            <Field label="Your insurance company">
              <select required value={form.insurer} onChange={set('insurer')}>
                <option value="">Choose your insurer</option>
                {insurers.map(i => <option key={i.code} value={i.code}>{i.name}</option>)}
              </select>
            </Field>
          )}
          <Field label="Email"><input type="email" required value={form.email} onChange={set('email')} autoComplete="email" /></Field>
          <Field label="Password" hint={mode === 'register' ? 'At least 8 characters' : null}>
            <input type="password" required minLength={mode === 'register' ? 8 : 1} value={form.password} onChange={set('password')}
                   autoComplete={mode === 'login' ? 'current-password' : 'new-password'} />
          </Field>
          {mode === 'register' && (
            <div className="grid-2">
              <Field label="Phone (optional)"><input value={form.phone} onChange={set('phone')} autoComplete="tel" /></Field>
              <Field label="Date of birth (optional)"><input type="date" value={form.date_of_birth} onChange={set('date_of_birth')} /></Field>
            </div>
          )}
          <ErrorBox error={error} />
          <button className="btn btn-primary btn-block" disabled={busy}>{busy ? 'Please wait…' : mode === 'login' ? 'Log in' : 'Create account'}</button>
        </form>
        {DEMO_ACCOUNTS.length > 0 && mode === 'login' && (
          <div className="demo-accounts">
            <span className="muted small">Demo accounts (local development only, password Demo@1234):</span>
            <div className="chip-row">
              {DEMO_ACCOUNTS.map(([email, label]) => (
                <button key={email} type="button" className="chip" onClick={() => setForm({ ...form, email, password: '' })}>{label}</button>
              ))}
            </div>
          </div>
        )}
      </div>
    </div>
  )
}
