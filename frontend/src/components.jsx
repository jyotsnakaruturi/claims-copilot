import { useCallback, useEffect, useState } from 'react'
import { api } from './api'
import { STATUS_TONE, dateTime, dueText } from './format'

// Load data from the API; returns {data, error, loading, reload}
export function useApi(path, { poll = 0 } = {}) {
  const [state, setState] = useState({ data: null, error: null, loading: true })
  const load = useCallback(async (quiet = false) => {
    if (!path) return
    if (!quiet) setState(s => ({ ...s, loading: true }))
    try {
      const data = await api(path)
      setState({ data, error: null, loading: false })
    } catch (e) {
      setState(s => ({ data: quiet ? s.data : null, error: e.message, loading: false }))
    }
  }, [path])
  useEffect(() => { load() }, [load])
  useEffect(() => {
    if (!poll) return
    const id = setInterval(() => load(true), poll)
    return () => clearInterval(id)
  }, [poll, load])
  return { ...state, reload: load }
}

const TONE_ICON = { good: '✓', warning: '!', serious: '▲', critical: '✕', info: '•', neutral: '○' }

export function Badge({ tone = 'neutral', children }) {
  return (
    <span className={`badge badge-${tone}`}>
      <span aria-hidden="true">{TONE_ICON[tone]}</span>
      {children}
    </span>
  )
}

export const StatusBadge = ({ status }) => <Badge tone={STATUS_TONE[status] || 'neutral'}>{status}</Badge>

export function RiskBadge({ level, score }) {
  if (!level) return <Badge tone="neutral">Not scored yet</Badge>
  const tone = { Low: 'good', Medium: 'warning', High: 'critical' }[level] || 'neutral'
  return <Badge tone={tone}>{level} risk{score != null && ` · ${Math.round(score)}`}</Badge>
}

// When the current step must be finished; red once it is late
export function Due({ at, overdue }) {
  if (!at) return <span className="muted">—</span>
  return overdue ? <Badge tone="critical">{dueText(at)}</Badge> : <span className="small nowrap" title={dateTime(at)}>{dueText(at)}</span>
}

export function UploadProgress({ percent }) {
  if (percent == null) return null
  return (
    <div className="upload-progress" role="status">
      <progress max="100" value={percent} aria-label="Upload progress" />
      <span className="small">{percent < 100 ? `Uploading: ${percent}%` : 'Uploaded. Checking the files for viruses and errors…'}</span>
    </div>
  )
}

export function PassFail({ passed }) {
  if (passed === true) return <Badge tone="good">Passed</Badge>
  if (passed === false) return <Badge tone="critical">Failed</Badge>
  return <Badge tone="neutral">Not checked</Badge>
}

// A check that has no result yet. Finished or waiting claims get it from a background task (backend: missing_checks.py).
export const NotYet = ({ status }) => (
  <p className="muted">{['Submitted', 'Processing'].includes(status) ? 'The automatic checks are running.' : 'Not available yet. It is added automatically within a few minutes.'}</p>
)

export const Loading = ({ label = 'Loading…' }) => <div className="loading" role="status">{label}</div>

export const ErrorBox = ({ error }) => (error ? <div className="alert alert-error" role="alert">{error}</div> : null)

export const Empty = ({ children }) => <div className="empty">{children}</div>

export function Card({ title, actions, children, className = '' }) {
  return (
    <section className={`card ${className}`}>
      {(title || actions) && (
        <header className="card-head">
          {title && <h2>{title}</h2>}
          {actions && <div className="card-actions">{actions}</div>}
        </header>
      )}
      {children}
    </section>
  )
}

export function Field({ label, hint, children }) {
  return (
    <label className="field">
      <span className="field-label">{label}</span>
      {children}
      {hint && <span className="field-hint">{hint}</span>}
    </label>
  )
}

export function DefinitionList({ items }) {
  return (
    <dl className="deflist">
      {items.filter(Boolean).map(([k, v]) => (
        <div key={k}><dt>{k}</dt><dd>{v ?? '—'}</dd></div>
      ))}
    </dl>
  )
}
