// Customer submits a claim; an approver approves a claim waiting for review; its customer sees it Paid.
// A manager checks the evidence, moves claims, rejects one; the customer sees why, disputes it, the manager answers.
// An admin adds a customer with a policy; the customer chooses a password; a manager decides a correction of dates.
// Uses the seeded demo accounts. It changes demo data: re-seed afterwards if you want a clean demo
// (python scripts/seed_data.py --reset, then python scripts/process_claims.py).
import { expect, test } from '@playwright/test'

const PASSWORD = process.env.E2E_PASSWORD || 'Demo@1234' // demo password, local development only

async function login(page, email) {
  await page.goto('/login')
  await page.evaluate(() => sessionStorage.clear())
  await page.goto('/login')
  await page.getByLabel('Email').fill(email)
  await page.getByLabel('Password').fill(PASSWORD)
  await page.getByRole('button', { name: 'Log in', exact: true }).click()
}

async function apiLogin(request, email) {
  const r = await request.post('/api/auth/login', { data: { email, password: PASSWORD } })
  expect(r.ok()).toBeTruthy()
  return { Authorization: `Bearer ${(await r.json()).token}` }
}

test('customer submits a claim and is asked for the missing documents', async ({ page }) => {
  await login(page, 'customer@example.com')
  await expect(page.getByRole('heading', { name: 'My claims' })).toBeVisible()
  await page.getByRole('link', { name: 'New claim' }).first().click()

  await page.getByLabel('Vehicle and policy').selectOption({ index: 1 })
  const day = new Date(Date.now() - 2 * 86400000).toLocaleDateString('en-CA')
  await page.getByLabel('Date of the accident').fill(day)
  await page.getByLabel('Where did it happen?').fill('Jubilee Hills Check Post, Hyderabad')
  await page.getByLabel('What happened?').fill('A cab scraped the right side mirror while overtaking in traffic.')
  await page.getByLabel('Amount claimed (₹)').fill('4200')
  await page.getByRole('button', { name: 'Submit claim' }).click()

  await expect(page).toHaveURL(/\/claims\/\d+$/)
  await expect(page.getByText('Awaiting documents').first()).toBeVisible()
  await expect(page.getByLabel('Claim progress').locator('li.current')).toContainText('Checking')
  await expect(page.getByRole('heading', { name: 'We need more documents' })).toBeVisible()
  await expect(page.getByText(/Please upload: repair invoice, accident report/).first()).toBeVisible()
})

test('approver approves a claim and the customer sees it paid', async ({ page, request }) => {
  // Find a claim waiting for this approver, within their limit
  const approver = await apiLogin(request, 'approver@example.com')
  const me = await (await request.get('/api/auth/me', { headers: approver })).json()
  const claims = await (await request.get('/api/claims', { headers: approver })).json()
  let claim, detail
  for (const c of claims.filter(c => c.status === 'Pending review' && c.assigned_to === me.id && Number(c.claimed_amount) <= me.approval_limit)) {
    detail = await (await request.get(`/api/claims/${c.id}`, { headers: approver })).json()
    if (!detail.payment_block) { claim = c; break } // a possible duplicate must be investigated by a manager first
  }
  test.skip(!claim, 'No claim waiting for review: re-seed the demo data')

  await login(page, 'approver@example.com')
  await expect(page.getByRole('heading', { name: 'Review queue' })).toBeVisible()
  await page.getByRole('link', { name: claim.claim_number }).click()
  await expect(page.getByRole('heading', { name: 'Claim summary' })).toBeVisible()
  await expect(page.getByRole('heading', { name: 'Decision rules' })).toBeVisible()
  await page.getByRole('button', { name: 'Approve and pay' }).click()
  await page.getByRole('button', { name: 'Yes, approve and pay' }).click()
  await expect(page.getByText(/Approved and paid ₹/)).toBeVisible()

  await login(page, detail.customer.email)
  await expect(page.getByRole('heading', { name: 'My claims' })).toBeVisible()
  const row = page.getByRole('row', { name: new RegExp(claim.claim_number) })
  await expect(row.getByText('Paid')).toBeVisible()
  await row.getByRole('link', { name: claim.claim_number }).click()
  await expect(page.getByRole('heading', { name: 'Payment' })).toBeVisible()
  await expect(page.getByText(/SIMTXN-/)).toBeVisible()
})

test('an unsafe file is refused, a good one is checked and versioned', async ({ page, request }) => {
  const customer = await apiLogin(request, 'customer@example.com')
  const claims = await (await request.get('/api/claims', { headers: customer })).json()
  const waiting = claims.find(c => c.status === 'Awaiting documents')
  const other = claims.find(c => c.status === 'Paid')
  test.skip(!waiting || !other, 'Needs a claim waiting for documents: run the first test')
  const docs = (await (await request.get(`/api/claims/${other.id}`, { headers: customer })).json()).documents
  const pdf = await (await request.get(`/api/documents/${docs.find(d => d.doc_type === 'accident_report').id}/file`, { headers: customer })).body()

  await login(page, 'customer@example.com')
  await page.getByRole('link', { name: waiting.claim_number }).click()
  await page.getByLabel('Document type').selectOption('repair_estimate')
  const file = page.getByLabel(/^File/)
  await file.setInputFiles({ name: 'bill.pdf', mimeType: 'application/pdf', buffer: Buffer.from('MZ this is a program') })
  await page.getByRole('button', { name: 'Upload' }).click()
  await expect(page.getByRole('alert')).toBeVisible()
  await file.setInputFiles({ name: 'estimate.pdf', mimeType: 'application/pdf', buffer: pdf })
  await page.getByRole('button', { name: 'Upload' }).click()
  await expect(page.getByText(/Repair estimate uploaded and checked/)).toBeVisible()
  await expect(page.getByText(/Still needed: /)).toBeVisible()
  await expect(page.getByText(/Checked, safe/).first()).toBeVisible()
})

test('manager checks the evidence and moves claims to another reviewer', async ({ page, request }) => {
  const manager = await apiLogin(request, 'manager@example.com')
  const claims = (await (await request.get('/api/claims', { headers: manager })).json()).filter(c => c.status === 'Pending review')
  test.skip(claims.length === 0, 'No claim waiting for review: re-seed the demo data')
  const claim = claims[0]

  await login(page, 'manager@example.com')
  await page.getByRole('checkbox', { name: `Select ${claim.claim_number}` }).check()
  await page.getByRole('combobox', { name: 'Reviewer' }).selectOption({ label: await page.locator('option', { hasText: 'Demo Manager' }).innerText() })
  await page.getByLabel('Reason').fill('Holiday cover for the team')
  await page.getByRole('button', { name: 'Move', exact: true }).click()
  await expect(page.getByText(/Moved to Demo Manager|already assigned to Demo Manager/)).toBeVisible()

  await page.getByRole('link', { name: claim.claim_number }).click()
  await expect(page.getByText(/Score \d+\.\d of 100/)).toBeVisible()
  await page.getByRole('button', { name: 'Show where Vehicle number was read' }).first().click()
  await expect(page.getByRole('img', { name: /Page 1 with Vehicle number marked/ })).toBeVisible()
  await expect(page.locator('.source-box')).toBeVisible()
  await page.getByText(/^History \(/).click()
  await expect(page.getByText('Holiday cover for the team').first()).toBeVisible()
})

test('a rejected claim ends at the decision, can be disputed and is answered', async ({ page, request }) => {
  const manager = await apiLogin(request, 'manager@example.com')
  const claim = (await (await request.get('/api/claims', { headers: manager })).json()).find(c => ['Pending review', 'Escalated'].includes(c.status))
  test.skip(!claim, 'No claim waiting for review: re-seed the demo data')
  const { customer } = await (await request.get(`/api/claims/${claim.id}`, { headers: manager })).json()
  const why = 'The damage is older than the accident.'

  await login(page, 'manager@example.com')
  await page.getByRole('link', { name: claim.claim_number }).click()
  await page.getByLabel('Reason (needed to reject, ask for documents or escalate)').fill(why)
  await page.getByRole('button', { name: 'Reject', exact: true }).click()
  await expect(page.getByText('Done: Rejected.')).toBeVisible()

  await login(page, customer.email)
  await page.getByRole('link', { name: claim.claim_number }).click()
  const steps = page.getByLabel('Claim progress').locator('li')
  await expect(steps).toHaveCount(3) // no Paid step
  await expect(steps.nth(0)).toHaveClass('done')
  await expect(steps.nth(1)).toHaveClass('done')
  await expect(steps.nth(2)).toHaveClass('rejected')
  await expect(steps.nth(2)).toContainText('Decision: rejected')
  await expect(page.getByText('This claim was rejected, so it ends here. No payment will be made.')).toBeVisible()
  await expect(page.getByText(`Reason: ${why}`)).toBeVisible()
  await expect(page.getByRole('heading', { name: 'Payment' })).toHaveCount(0)

  await page.getByText('Ask a manager to look again').click()
  await page.getByLabel('What should be looked at again?').fill('The photos show new damage.')
  await page.getByRole('button', { name: 'Send' }).click()
  await expect(page.getByText('A manager is looking at your objection.')).toBeVisible()

  await login(page, 'manager@example.com')
  await page.getByRole('tab', { name: /Disputed/ }).click()
  await page.getByRole('link', { name: claim.claim_number }).click()
  await expect(page.getByRole('heading', { name: 'The customer disputes the decision' })).toBeVisible()
  await page.getByLabel(/^Reason.*stay in the history/).fill('New photos need another look')
  await page.getByRole('button', { name: 'Reopen the claim' }).click()
  await expect(page.getByText(/Reopened claim: it was Rejected/)).toBeVisible()
  await page.getByLabel('Reason (needed to reject, ask for documents or escalate)').fill('The surveyor confirmed old damage')
  await page.getByRole('button', { name: 'Keep the earlier decision' }).click()
  await expect(page.getByText('Done: Rejected.')).toBeVisible()
})

test('only an admin adds a customer with a policy; the customer chooses a password', async ({ page, request }) => {
  const admin = await apiLogin(request, 'admin@example.com')
  const n = Date.now() % 1_000_000
  const name = `Kavya Rao ${n}`, email = `kavya.rao.${n}@example.com`, vehicle = `TS07KR${String(n % 10000).padStart(4, '0')}`
  const iso = offset => new Date(Date.now() + offset * 86400000).toLocaleDateString('en-CA')
  const shown = (day, years = 0, days = 0) => { // like the app: 19 Dec 2026
    const [y, m, d] = day.split('-').map(Number)
    return new Date(y + years, m - 1, d + days).toLocaleDateString('en-IN', { day: 'numeric', month: 'short', year: 'numeric' })
  }

  // The login page offers no sign-up
  await page.goto('/login')
  await expect(page.getByRole('button', { name: 'Log in', exact: true })).toBeVisible()
  await expect(page.getByText('Create account')).toHaveCount(0)

  // Customer and first policy in one form; the app sets the end date and shows both dates before saving
  await login(page, 'admin@example.com')
  await page.getByRole('button', { name: 'Add user' }).click()
  await page.getByLabel('Full name', { exact: true }).fill(name)
  await page.getByLabel('Email').fill(email)
  await page.getByLabel(/^Temporary password/).fill('Temporary@1')
  await page.getByLabel(/^Vehicle number/).fill(vehicle)
  await page.getByLabel('Make', { exact: true }).fill('Hyundai')
  await page.getByLabel('Model', { exact: true }).fill('i20 Asta')
  await page.getByLabel('Year', { exact: true }).fill('2023')
  await page.getByLabel(/^Category/).selectOption('Sedan')
  await page.getByLabel('Insured value (₹)').fill('650000')
  await page.getByLabel('Deductible (₹)').fill('1000')
  await page.getByLabel(/^Start date/).fill(iso(-1))
  await expect(page.getByLabel(/^Why is the start date in the past/)).toBeVisible()
  await page.getByLabel(/^Start date/).fill(iso(0))
  await page.getByRole('button', { name: 'Check the dates' }).click()
  await expect(page.getByText(`Valid ${shown(iso(0))} to ${shown(iso(0), 1, -1)}`)).toBeVisible()
  await page.getByRole('button', { name: 'Yes, save customer and policy' }).click()
  await expect(page.getByText(new RegExp(`${name} was added with policy MOT-`))).toBeVisible()

  // Without a claim, a wrong date is corrected at once; a renewal follows on the old policy
  const row = page.getByRole('row', { name: new RegExp(email) })
  await row.getByRole('button', { name: 'Policies (1)' }).click()
  await page.getByRole('button', { name: 'Correct dates' }).click()
  await page.getByLabel(/^Right start date/).fill(iso(-5))
  await page.getByLabel(/^Reason/).fill('The certificate shows an earlier date')
  await page.getByRole('button', { name: 'Save the new dates' }).click()
  await expect(page.getByText(new RegExp(`is now valid ${shown(iso(-5))} to ${shown(iso(-5), 1, -1)}`))).toBeVisible()
  await page.getByRole('button', { name: 'Renew' }).click()
  await page.getByRole('button', { name: 'Check the dates' }).click()
  await expect(page.getByText(`Valid ${shown(iso(-5), 1)} to ${shown(iso(-5), 2, -1)}`)).toBeVisible()
  await page.getByRole('button', { name: 'Yes, save the policy' }).click()
  await expect(page.getByText('Upcoming')).toBeVisible()

  // First login: nothing opens before the customer has chosen a password
  await page.evaluate(() => sessionStorage.clear())
  await page.goto('/login')
  await page.getByLabel('Email').fill(email)
  await page.getByLabel('Password').fill('Temporary@1')
  await page.getByRole('button', { name: 'Log in', exact: true }).click()
  await expect(page.getByRole('heading', { name: 'Choose your own password' })).toBeVisible()
  await page.goto('/claims')
  await expect(page).toHaveURL(/\/password$/)
  await page.getByLabel('Temporary password').fill('Temporary@1')
  await page.getByLabel(/^New passwordAt least|^New password At least/).fill('MyOwn@Password1')
  await page.getByLabel('New password again').fill('MyOwn@Password1')
  await page.getByRole('button', { name: 'Save and continue' }).click()
  await expect(page.getByRole('heading', { name: 'My claims' })).toBeVisible()
  await expect(page.locator('.policy-tile', { hasText: vehicle })).toHaveCount(2)
  await expect(page.getByText('contact your insurer').first()).toBeVisible()
  await expect(page.getByRole('button', { name: 'Add policy' })).toHaveCount(0)

  const people = await (await request.get('/api/admin/users', { headers: admin })).json()
  expect(people.find(u => u.email === email)).toMatchObject({ role: 'customer', must_change_password: false, policies: 2, active_policies: 1 })
})

test('a manager decides a correction of dates when the policy already has a claim', async ({ page, request }) => {
  const admin = await apiLogin(request, 'admin@example.com')
  const people = await (await request.get('/api/admin/users', { headers: admin })).json()
  let policy, person
  for (const u of people.filter(u => u.role === 'customer')) {
    const list = await (await request.get(`/api/admin/users/${u.id}/policies`, { headers: admin })).json()
    policy = list.find(p => p.claims > 0 && p.status === 'active' && !p.waiting_change)
    if (policy) { person = u; break }
  }
  test.skip(!policy, 'No policy with a claim: re-seed the demo data')

  await login(page, 'admin@example.com')
  await page.getByRole('row', { name: new RegExp(person.email) }).getByRole('button', { name: /^Policies/ }).click()
  await page.getByRole('row', { name: new RegExp(policy.policy_number) }).last().getByRole('button', { name: 'Correct dates' }).click()
  await expect(page.getByText(/so a manager must agree/)).toBeVisible()
  const [y, m, d] = policy.start_date.split('-').map(Number)
  await page.getByLabel(/^Right start date/).fill(new Date(Date.UTC(y, m - 1, d + 1)).toISOString().slice(0, 10))
  await page.getByLabel(/^Reason/).fill('One day too early')
  await page.getByRole('button', { name: 'Send to a manager' }).click()
  await expect(page.getByText(/was sent to the managers/)).toBeVisible()

  await login(page, 'manager@example.com')
  await expect(page.getByRole('heading', { name: 'Policy dates waiting for your decision' })).toBeVisible()
  const change = page.locator('.match', { hasText: policy.policy_number })
  await expect(change.getByText('Demo Admin: One day too early')).toBeVisible()
  await change.getByLabel(/^Reason for/).fill('The certificate shows the old date')
  await change.getByRole('button', { name: 'Decline' }).click()
  await expect(page.getByText(/was declined. The dates stay the same/)).toBeVisible()
})

test('policy answers name the wording valid on the loss date; pages fit a phone', async ({ page }) => {
  await login(page, 'manager@example.com')
  await page.getByRole('link', { name: 'Policy wording' }).click()
  for (const [day, version] of [['2025-06-01', '1.0'], ['2026-06-01', '2.0']]) {
    await page.getByLabel('Question').fill('Is only the tyre covered?')
    await page.getByLabel(/^Loss date/).fill(day)
    await page.getByRole('button', { name: 'Ask' }).click()
    await expect(page.getByText(new RegExp(`^Wording valid on .* Package Policy, version ${version}`))).toBeVisible()
  }
  await page.setViewportSize({ width: 390, height: 840 })
  for (const [path, text] of [['/review', 'Review queue'], ['/reports', 'Reviewer workload'], ['/admin/jobs', 'Last error'], ['/admin/audit', 'Change']]) {
    await page.goto(path)
    await expect(page.getByText(text).first()).toBeVisible()
    await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390)
  }
  await login(page, 'admin@example.com')
  await page.getByRole('button', { name: 'Add user' }).click()
  await page.getByRole('button', { name: /^Policies/ }).first().click()
  await expect(page.getByRole('button', { name: 'Renew' }).first()).toBeVisible()
  await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390)
})
