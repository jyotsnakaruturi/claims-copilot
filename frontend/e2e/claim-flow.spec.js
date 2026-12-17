// Customer submits a claim; an approver approves a claim waiting for review; its customer sees it Paid.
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
  await expect(page.getByRole('heading', { name: 'We need more documents' })).toBeVisible()
  await expect(page.getByText(/Please upload: repair invoice, accident report/).first()).toBeVisible()
})

test('approver approves a claim and the customer sees it paid', async ({ page, request }) => {
  // Find a claim waiting for this approver, within their limit
  const approver = await apiLogin(request, 'approver@example.com')
  const me = await (await request.get('/api/auth/me', { headers: approver })).json()
  const claims = await (await request.get('/api/claims', { headers: approver })).json()
  const claim = claims.find(c => c.status === 'Pending review' && c.assigned_to === me.id && Number(c.claimed_amount) <= me.approval_limit)
  test.skip(!claim, 'No claim waiting for review: re-seed the demo data')
  const detail = await (await request.get(`/api/claims/${claim.id}`, { headers: approver })).json()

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
