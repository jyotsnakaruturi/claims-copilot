const inrFormat = new Intl.NumberFormat('en-IN', { maximumFractionDigits: 2, minimumFractionDigits: 0 })
const inrCompact = new Intl.NumberFormat('en-IN', { notation: 'compact', maximumFractionDigits: 1 })

export const inr = v => (v === null || v === undefined || v === '' ? '—' : `₹${inrFormat.format(Number(v))}`)
export const inrShort = v => `₹${inrCompact.format(Number(v || 0))}`
export const num = v => inrFormat.format(Number(v || 0))

export function date(v) {
  if (!v) return '—'
  const d = new Date(v.length === 10 ? `${v}T00:00:00` : v)
  return d.toLocaleDateString('en-IN', { day: 'numeric', month: 'short', year: 'numeric' })
}

export function dateTime(v) {
  if (!v) return '—'
  return new Date(v).toLocaleString('en-IN', { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' })
}

export const today = () => new Date().toLocaleDateString('en-CA') // yyyy-mm-dd in local time

export const DOC_LABELS = {
  repair_invoice: 'Repair invoice',
  repair_estimate: 'Repair estimate',
  accident_report: 'Accident report',
  vehicle_photo: 'Vehicle photo',
  policy: 'Policy document',
  other: 'Other document',
}

export const RULE_LABELS = {
  amount: 'Amount within auto-approve limit',
  policy_valid: 'Policy in force on accident date',
  coverage: 'Damage covered by the policy',
  evidence: 'Documents complete and consistent',
  duplicates: 'No duplicate invoice or claim',
  history: 'Claim history within limit',
  fraud: 'Fraud risk below threshold',
  availability: 'All checks completed',
}

// Status -> tone for badges (tone also has an icon, so colour is never the only signal)
export const STATUS_TONE = {
  Submitted: 'info',
  Processing: 'info',
  'Awaiting documents': 'warning',
  'Pending review': 'neutral',
  Escalated: 'serious',
  Approved: 'good',
  'Payment initiated': 'good',
  Paid: 'good',
  Rejected: 'critical',
  Closed: 'neutral',
}

export const ROLE_HOME = {
  customer: '/claims',
  approver: '/review',
  manager: '/review',
  admin: '/admin/users',
}
