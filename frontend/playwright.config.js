// End-to-end test: run with the API and the frontend already running (npm run dev) on seeded demo data.
//   npx playwright install chromium        (once; or set PW_CHANNEL=msedge / chrome to use an installed browser)
//   npm run test:e2e
import { defineConfig } from '@playwright/test'

export default defineConfig({
  testDir: './e2e',
  timeout: 90_000,
  expect: { timeout: 30_000 },
  workers: 1,
  reporter: [['list'], ['junit', { outputFile: '../data/generated/test_results/e2e.xml' }]],  // scripts/make_evidence.py reads the file
  use: {
    baseURL: process.env.E2E_BASE_URL || 'http://localhost:5173',
    channel: process.env.PW_CHANNEL || undefined,
    headless: true,
    screenshot: 'only-on-failure',
    trace: 'retain-on-failure',
  },
})
