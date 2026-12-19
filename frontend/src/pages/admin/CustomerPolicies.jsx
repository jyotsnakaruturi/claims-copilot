import { useState } from 'react'
import { api } from '../../api'
import { Badge, Empty, ErrorBox, Field, Loading, useApi } from '../../components'
import { POLICY_STATUS_TONE, date, inr, nice } from '../../format'
import { blankPolicy, ConfirmPolicy, endOfTerm, PolicyFields, policyJson, renewalStart } from './PolicyForm'

// One more policy: another vehicle, or the renewal of an old policy
function AddPolicy({ customer, renews, onDone, onFailed, onCancel }) {
  const [form, setForm] = useState(renews
    ? { ...blankPolicy(), policy_type: renews.policy_type, sum_insured: renews.sum_insured, deductible: renews.deductible, engine_protection: renews.engine_protection }
    : blankPolicy())
  const [checking, setChecking] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')

  async function save() {
    setBusy(true)
    setError('')
    try {
      const body = renews ? { policy_type: form.policy_type, sum_insured: Number(form.sum_insured), deductible: Number(form.deductible), engine_protection: form.engine_protection, renews: renews.id, start_date: renewalStart(renews) } : policyJson(form)
      const p = await api(`/admin/users/${customer.id}/policies`, { method: 'POST', json: body })
      await onDone(`Policy ${p.policy_number} was added. It is valid ${date(p.start_date)} to ${date(p.end_date)}.`)
    } catch (e) {
      setError(e.message)
      onFailed() // the list may have changed meanwhile
      setChecking(false)
      setBusy(false)
    }
  }

  return (
    <form className="stack spaced-top" onSubmit={e => { e.preventDefault(); setError(''); setChecking(true) }}>
      <h3>{renews ? `Renew ${renews.policy_number} for ${renews.vehicle_reg_no}` : `Add a policy for ${customer.full_name}`}</h3>
      <PolicyFields value={form} renews={renews} onChange={v => { setForm(v); setChecking(false) }} />
      <ErrorBox error={error} />
      {checking
        ? <ConfirmPolicy value={form} renews={renews} busy={busy} yes="Yes, save the policy" onYes={save} onBack={() => setChecking(false)} />
        : <div className="row-gap"><button className="btn btn-primary">Check the dates</button><button type="button" className="btn btn-ghost" onClick={onCancel}>Cancel</button></div>}
    </form>
  )
}

function CorrectDates({ policy, onDone, onCancel }) {
  const [start, setStart] = useState(policy.start_date)
  const [reason, setReason] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)

  async function save(e) {
    e.preventDefault()
    setBusy(true)
    setError('')
    try {
      const r = await api(`/admin/policies/${policy.id}/dates`, { method: 'POST', json: { start_date: start, reason } })
      await onDone(r.status === 'waiting'
        ? `The correction of ${policy.policy_number} was sent to the managers. The old dates stay until one of them agrees.`
        : `Policy ${policy.policy_number} is now valid ${date(r.start_date)} to ${date(r.end_date)}.`)
    } catch (err) {
      setError(err.message)
      setBusy(false)
    }
  }

  return (
    <form className="stack spaced-top" onSubmit={save}>
      <h3>Correct the dates of {policy.policy_number}</h3>
      {policy.claims > 0 && <div className="alert alert-warning">This policy already has {policy.claims === 1 ? 'a claim' : `${policy.claims} claims`}, so a manager must agree to the new dates.</div>}
      <div className="grid-2">
        <Field label="Right start date" hint={start ? `New dates: ${date(start)} to ${date(endOfTerm(start))}` : null}>
          <input type="date" required value={start} onChange={e => setStart(e.target.value)} />
        </Field>
        <Field label="Reason" hint="Old and new dates stay in the activity log."><input required minLength={5} maxLength={1000} value={reason} onChange={e => setReason(e.target.value)} /></Field>
      </div>
      <ErrorBox error={error} />
      <div className="row-gap">
        <button className="btn btn-primary" disabled={busy || start === policy.start_date}>{policy.claims > 0 ? 'Send to a manager' : 'Save the new dates'}</button>
        <button type="button" className="btn btn-ghost" onClick={onCancel}>Cancel</button>
      </div>
    </form>
  )
}

export default function CustomerPolicies({ customer, onChanged }) {
  const { data, error, loading, reload } = useApi(`/admin/users/${customer.id}/policies`)
  const [open, setOpen] = useState(null) // { what: 'add' | 'renew' | 'dates', id }
  const [saved, setSaved] = useState('')
  const policy = data?.find(p => p.id === open?.id) // from the list as it is now, so a form never shows old dates
  const show = (what, id) => { setSaved(''); setOpen({ what, id }) }
  const done = async message => { await reload(true); setSaved(message); setOpen(null); onChanged() }

  if (loading && !data) return <Loading />
  return (
    <div className="sub-panel">
      <ErrorBox error={error} />
      {data?.length === 0 && <Empty>{customer.full_name} has no policy yet, so they cannot make a claim.</Empty>}
      {data?.length > 0 && (
        <div className="table-wrap">
          <table className="table table-compact">
            <thead><tr><th>Policy</th><th>Vehicle</th><th>Valid</th><th>Status</th><th className="num">Insured value</th><th className="num">Deductible</th><th></th></tr></thead>
            <tbody>
              {data.map(p => (
                <tr key={p.id}>
                  <td><strong className="nowrap">{p.policy_number}</strong><div className="muted small">{nice(p.policy_type)}{p.engine_protection && ', engine protection'}</div></td>
                  <td>{p.vehicle_make} {p.vehicle_model}<div className="muted small">{p.vehicle_reg_no} · {p.vehicle_year}</div></td>
                  <td>
                    <span className="nowrap">{date(p.start_date)}</span> – <span className="nowrap">{date(p.end_date)}</span>
                    {p.waiting_change && <div className="small warn-text">Waiting for a manager: {date(p.waiting_change.start_date)} – {date(p.waiting_change.end_date)}</div>}
                  </td>
                  <td><Badge tone={POLICY_STATUS_TONE[p.status]}>{nice(p.status)}</Badge></td>
                  <td className="num">{inr(p.sum_insured)}</td>
                  <td className="num">{inr(p.deductible)}</td>
                  <td>
                    {p.status !== 'cancelled' && (
                      <div className="row-gap">
                        <button className="btn btn-ghost btn-sm" onClick={() => show('renew', p.id)}>Renew</button>
                        {!p.waiting_change && <button className="btn btn-ghost btn-sm" onClick={() => show('dates', p.id)}>Correct dates</button>}
                      </div>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {saved && <div className="alert alert-success spaced-top" role="status">{saved}</div>}
      {!open && <button className="btn btn-sm spaced-top" onClick={() => show('add')}>Add policy</button>}
      {(open?.what === 'add' || (open?.what === 'renew' && policy)) && (
        <AddPolicy key={open.id || 'new'} customer={customer} renews={policy} onDone={done} onFailed={() => reload(true)} onCancel={() => setOpen(null)} />
      )}
      {open?.what === 'dates' && policy && <CorrectDates key={open.id} policy={policy} onDone={done} onCancel={() => setOpen(null)} />}
    </div>
  )
}
