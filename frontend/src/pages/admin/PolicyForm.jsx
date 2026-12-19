import { Field } from '../../components'
import { date, inr, nice, today } from '../../format'

export const POLICY_TYPES = ['comprehensive', 'own_damage', 'third_party']
const CATEGORIES = ['Sedan', 'Sport', 'Utility']

export const blankPolicy = () => ({
  policy_type: 'comprehensive', vehicle_reg_no: '', vehicle_make: '', vehicle_model: '', vehicle_year: '', vehicle_category: '',
  start_date: today(), sum_insured: '', deductible: '', engine_protection: false, reason: '',
})

const shift = (day, years, days) => {
  const [y, m, d] = day.split('-').map(Number)
  return new Date(Date.UTC(y + years, m - 1, d + days)).toISOString().slice(0, 10)
}
// The last day of a policy that starts on this day: one year (the server works it out again)
export const endOfTerm = start => (start ? shift(start, 1, -1) : '')
// A renewal starts the day after the old policy ends, or today if that day has passed
export const renewalStart = old => { const next = shift(old.end_date, 0, 1); return next > today() ? next : today() }

export const policyJson = p => ({
  ...p, vehicle_year: p.vehicle_year ? Number(p.vehicle_year) : null, vehicle_category: p.vehicle_category || null,
  sum_insured: Number(p.sum_insured), deductible: Number(p.deductible), start_date: p.start_date || null, reason: p.reason || null,
})

// The details an admin types. renews = the old policy: its vehicle and the start date are taken over.
export function PolicyFields({ value, onChange, renews }) {
  const set = k => e => onChange({ ...value, [k]: e.target.type === 'checkbox' ? e.target.checked : e.target.value })
  const past = !renews && value.start_date && value.start_date < today()
  return (
    <>
      <div className="grid-3">
        <Field label="Policy type">
          <select value={value.policy_type} onChange={set('policy_type')}>{POLICY_TYPES.map(t => <option key={t} value={t}>{nice(t)}</option>)}</select>
        </Field>
        {!renews && (
          <>
            <Field label="Vehicle number" hint="As on the registration certificate (RC)"><input required maxLength={20} placeholder="TS09EX4521" value={value.vehicle_reg_no} onChange={set('vehicle_reg_no')} /></Field>
            <Field label="Make"><input required maxLength={60} placeholder="Hyundai" value={value.vehicle_make} onChange={set('vehicle_make')} /></Field>
            <Field label="Model"><input required maxLength={60} placeholder="i20 Asta" value={value.vehicle_model} onChange={set('vehicle_model')} /></Field>
            <Field label="Year"><input type="number" required min="1980" max={new Date().getFullYear() + 1} value={value.vehicle_year} onChange={set('vehicle_year')} /></Field>
            <Field label="Category">
              <select required value={value.vehicle_category} onChange={set('vehicle_category')}>
                <option value="">Choose</option>{CATEGORIES.map(c => <option key={c}>{c}</option>)}
              </select>
            </Field>
          </>
        )}
        <Field label="Insured value (₹)"><input type="number" required min="1" step="0.01" value={value.sum_insured} onChange={set('sum_insured')} /></Field>
        <Field label="Deductible (₹)"><input type="number" required min="0" step="0.01" value={value.deductible} onChange={set('deductible')} /></Field>
        {!renews && (
          <Field label="Start date" hint={value.start_date ? `Ends ${date(endOfTerm(value.start_date))} (one year, set by the app)` : 'The app sets the end date'}>
            <input type="date" required value={value.start_date} onChange={set('start_date')} />
          </Field>
        )}
      </div>
      <label className="check"><input type="checkbox" checked={value.engine_protection} onChange={set('engine_protection')} /> Engine protection add-on</label>
      {past && (
        <Field label="Why is the start date in the past?" hint="Stored in the activity log.">
          <input required minLength={5} maxLength={1000} value={value.reason} onChange={set('reason')} />
        </Field>
      )}
    </>
  )
}

// The last look before saving: the exact dates the policy will have
export function ConfirmPolicy({ value, renews, busy, onYes, onBack, yes }) {
  const start = renews ? renewalStart(renews) : value.start_date
  const vehicle = renews || value
  return (
    <div className="confirm-box" role="group" aria-label="Check before saving">
      <strong>Valid {date(start)} to {date(endOfTerm(start))}</strong>
      <span className="small">
        {nice(value.policy_type)} · {vehicle.vehicle_make} {vehicle.vehicle_model} · {vehicle.vehicle_reg_no.toUpperCase()} · insured for {inr(value.sum_insured)},
        deductible {inr(value.deductible)}{value.engine_protection && ' · engine protection'}
      </span>
      <div className="row-gap">
        <button type="button" className="btn btn-good" disabled={busy} onClick={onYes}>{yes}</button>
        <button type="button" className="btn btn-ghost" disabled={busy} onClick={onBack}>Change something</button>
      </div>
    </div>
  )
}
