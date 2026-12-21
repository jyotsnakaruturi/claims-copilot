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

// Decisions saved before 21 Dec 2026 keep their old wording; show it the new way
export const ruleDetail = text => (text || '')
  .replace(/^Policy entered before the accident$/, 'Policy issued before the accident')
  .replace(/^Policy or its dates entered on (.+), not before the accident$/, 'The policy was issued or its dates were changed on $1, on or after the accident date')

// Title of a policy on the customer's page: the kind of vehicle it covers (all three categories are cars)
export const policyTitle = p => (['Sedan', 'Sport', 'Utility'].includes(p.vehicle_category) ? 'Four Wheeler Insurance' : 'Motor Insurance')

export const RULE_LABELS = {
  amount: 'Amount within auto-approve limit',
  policy_valid: 'Policy in force on accident date',
  policy_timing: 'Policy issued before the accident',
  coverage: 'Damage covered by the policy',
  evidence: 'Documents complete and consistent',
  duplicates: 'No duplicate invoice or claim',
  history: 'Claim history within limit',
  fraud: 'Fraud score below 30 of 100',
  availability: 'All checks completed',
  reopened: 'Not reopened after a decision',
}

export const FIELD_LABELS = {
  fir_number: 'FIR number', vehicle_reg_no: 'Vehicle number', gst: 'GST', gstin: 'GSTIN', total: 'Total amount',
}
export const nice = k => (FIELD_LABELS[k] || k.replaceAll('_', ' ').replace(/^./, c => c.toUpperCase()))

// The versions an action was based on, as short texts: "package_policy.pdf v2.0", "motor-xgb-2026-12-19"
export const versionTexts = versions => ['policy_wording', 'fraud_model', 'summary_model'].map(k => versions?.[k]).filter(v => v && v !== 'template')
  .map(v => (typeof v === 'object' ? `${v.title || v.document} v${v.version}` : String(v)))

export const SCAN_LABELS = { clean: 'Checked, safe', not_scanned: 'uploaded before file checks existed' }

export const MATCH_STATUS = {
  cleared: ['good', 'Cleared: not a duplicate'],
  confirmed: ['critical', 'Confirmed duplicate'],
  pending_evidence: ['warning', 'Waiting for evidence'],
}

export function fileSize(bytes) {
  if (!bytes) return ''
  return bytes < 1024 * 1024 ? `${Math.max(1, Math.round(bytes / 1024))} KB` : `${(bytes / 1024 / 1024).toFixed(1)} MB`
}

// "in 5 h", "2 days late"
export function dueText(v) {
  if (!v) return ''
  const hours = (new Date(v) - Date.now()) / 3600000
  const n = Math.abs(hours)
  const span = n < 1 ? 'less than 1 h' : n < 48 ? `${Math.round(n)} h` : `${Math.round(n / 24)} days`
  return hours < 0 ? `${span} late` : `due in ${span}`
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

export const POLICY_STATUS_TONE = { active: 'good', upcoming: 'info', expired: 'neutral', cancelled: 'critical' }

export const ROLE_HOME = {
  customer: '/claims',
  approver: '/review',
  manager: '/review',
  admin: '/admin/users',
}
