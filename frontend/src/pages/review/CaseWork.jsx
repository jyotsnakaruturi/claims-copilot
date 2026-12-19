// Working on a case around the decision: who has it, possible duplicates, disputes and reopening. Every step needs a reason.
import { useState } from 'react'
import { api } from '../../api'
import { Badge, Card, DefinitionList, ErrorBox, Field, NotYet, useApi } from '../../components'
import { MATCH_STATUS, dateTime, inr } from '../../format'

// Sends one action and keeps its error message and busy state
function useAction(onDone) {
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  async function run(path, json) {
    setError('')
    setBusy(true)
    try {
      const r = await api(path, { method: 'POST', json })
      onDone?.(r)
      return r
    } catch (e) {
      setError(e.message)
      return null
    } finally {
      setBusy(false)
    }
  }
  return { run, error, busy }
}

export function ReviewerSelect({ value, onChange }) {
  const { data } = useApi('/reviewers')
  return (
    <select value={value} onChange={e => onChange(e.target.value)} aria-label="Reviewer">
      <option value="">Choose a reviewer</option>
      {(data || []).map(r => (
        <option key={r.id} value={r.id}>{r.full_name} ({r.role}, up to {inr(r.approval_limit || 0)}, {r.open_claims} open)</option>
      ))}
    </select>
  )
}

const MOVES = { auto: 'Assigned automatically', assigned: 'Assigned', transferred: 'Transferred', bulk: 'Moved in bulk', escalated: 'Escalated' }

export function Assignment({ claim, assignedTo, history, isManager, onDone }) {
  const [to, setTo] = useState('')
  const [reason, setReason] = useState('')
  const { run, error, busy } = useAction(() => { setTo(''); setReason(''); onDone() })
  const open = ['Pending review', 'Escalated', 'Awaiting documents'].includes(claim.status)
  return (
    <Card title="Assigned to">
      <p>{assignedTo ? <><strong>{assignedTo.full_name}</strong> <span className="muted small">{assignedTo.role}</span></> : <span className="muted">Nobody</span>}</p>
      {isManager && open && (
        <details className="more"><summary>{assignedTo ? 'Transfer to someone else' : 'Assign'}</summary>
          <div className="stack">
            <ReviewerSelect value={to} onChange={setTo} />
            <Field label="Reason"><input value={reason} maxLength={1000} onChange={e => setReason(e.target.value)} /></Field>
            <button className="btn" disabled={busy || !to || reason.trim().length < 5}
                    onClick={() => run(`/claims/${claim.id}/assign`, { to_user: Number(to), reason })}>
              {assignedTo ? 'Transfer' : 'Assign'}
            </button>
            <ErrorBox error={error} />
          </div>
        </details>
      )}
      {history.length > 0 && (
        <details className="more"><summary>History ({history.length})</summary>
          <ul className="timeline">
            {history.map((h, i) => (
              <li key={i}>
                <span className="muted small">{dateTime(h.created_at)}{h.changed_by && ` · ${h.changed_by}`}</span>
                {MOVES[h.action] || h.action}{h.from_name && ` from ${h.from_name}`} to {h.to_name || 'nobody'}
                {h.reason && <div className="small muted">{h.reason}</div>}
              </li>
            ))}
          </ul>
        </details>
      )}
    </Card>
  )
}

function Match({ claimId, match, canInvestigate, onDone }) {
  const [reason, setReason] = useState('')
  const { run, error, busy } = useAction(() => { setReason(''); onDone() })
  const [tone, label] = MATCH_STATUS[match.review?.status] || ['critical', 'Not investigated']
  const send = status => run(`/claims/${claimId}/duplicates`, { match_key: match.key, status, reason })
  return (
    <div className="match">
      <div className="doc-head">
        <div className="small">{match.detail} <span className="muted">({match.status})</span></div>
        <Badge tone={tone}>{label}</Badge>
      </div>
      {match.review && <p className="small muted">{match.review.reviewed_by}, {dateTime(match.review.created_at)}: {match.review.reason}</p>}
      {canInvestigate && (
        <div className="stack">
          <Field label="What did you find out?"><input value={reason} maxLength={1000} onChange={e => setReason(e.target.value)} /></Field>
          <div className="row-gap">
            <button className="btn btn-sm" disabled={busy || reason.trim().length < 5} onClick={() => send('cleared')}>Not a duplicate</button>
            <button className="btn btn-sm" disabled={busy || reason.trim().length < 5} onClick={() => send('pending_evidence')}>Waiting for evidence</button>
            <button className="btn btn-sm btn-danger" disabled={busy || reason.trim().length < 5} onClick={() => send('confirmed')}>Confirm duplicate</button>
          </div>
          <ErrorBox error={error} />
        </div>
      )}
    </div>
  )
}

export function Duplicates({ claim, check, isManager, onDone }) {
  if (!check) return <Card title="Duplicates and history"><NotYet status={claim.status} /></Card>
  const m = check.matches || {}
  const matches = m.matches || []
  const clear = matches.every(x => x.review?.status === 'cleared')
  const open = ['Pending review', 'Escalated', 'Awaiting documents'].includes(claim.status)
  return (
    <Card title="Duplicates and history"
          actions={<Badge tone={clear ? 'good' : 'critical'}>{matches.length === 0 ? 'No duplicates' : clear ? 'Cleared' : 'Possible duplicate'}</Badge>}>
      {matches.map(x => <Match key={x.key} claimId={claim.id} match={x} canInvestigate={isManager && open} onDone={onDone} />)}
      {!clear && <p className="small warn-text">No payment is possible until a manager has cleared {matches.length > 1 ? 'every match' : 'the match'}.</p>}
      <DefinitionList items={[
        ['Earlier claims by this customer', check.previous_claims_count],
        ['Claims in the last 12 months', m.claims_last_12_months],
        ['Earlier claims rejected', m.previous_rejected],
        ['Earlier claims with suspicious flags', m.flagged_claims ? m.flagged_claims.length : '—'],
      ]} />
      {m.flagged_claims?.length > 0 && (
        <ul className="small">{m.flagged_claims.map(f => <li key={f.claim_number}>{f.claim_number} ({f.status}): {f.flags.join(', ')}</li>)}</ul>
      )}
    </Card>
  )
}

export function Disputes({ claim, disputes, isManager, onDone }) {
  const [reason, setReason] = useState('')
  const { run, error, busy } = useAction(() => { setReason(''); onDone() })
  const open = disputes.find(d => d.status === 'open')
  const canReopen = isManager && ['Rejected', 'Paid'].includes(claim.status)
  if (!canReopen && disputes.length === 0) return null
  const ready = !busy && reason.trim().length >= 5
  return (
    <Card title={open ? 'The customer disputes the decision' : 'Dispute and reopening'}>
      {disputes.map((d, i) => (
        <div key={i} className={`alert small ${d.status === 'open' ? 'alert-warning' : 'alert-info'}`}>
          <strong>{{ open: 'Open', reopened: 'Reopened', declined: 'Declined' }[d.status]}</strong> · {dateTime(d.created_at)} (was {d.claim_status})
          <div>{d.reason}</div>
          {d.response && <div>Answer: {d.response}</div>}
        </div>
      ))}
      {canReopen && (
        <div className="stack spaced-top">
          <Field label="Reason" hint="The earlier decision and receipt stay in the history.">
            <textarea rows={2} maxLength={1000} value={reason} onChange={e => setReason(e.target.value)} />
          </Field>
          <div className="row-gap">
            <button className="btn" disabled={!ready} onClick={() => run(`/claims/${claim.id}/reopen`, { reason })}>Reopen the claim</button>
            {open && <button className="btn" disabled={!ready} onClick={() => run(`/claims/${claim.id}/dispute/decline`, { reason })}>Keep the decision</button>}
          </div>
          <ErrorBox error={error} />
        </div>
      )}
    </Card>
  )
}
