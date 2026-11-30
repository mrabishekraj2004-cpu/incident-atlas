import assert from 'node:assert/strict'
import { chromium } from 'playwright'

const baseUrl = process.env.INCIDENT_ATLAS_WEB_URL ?? 'http://127.0.0.1:5173'
const browser = await chromium.launch({
  headless: true,
  executablePath: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH || undefined,
})

try {
  const page = await browser.newPage({ viewport: { width: 1440, height: 1000 } })
  const errors = []
  page.on('pageerror', error => errors.push(error.message))
  await page.goto(`${baseUrl.replace(/\/$/, '')}/pilot?workspace=payments-team`)
  await page.getByRole('heading', { name: 'Sign in to continue' }).waitFor()
  await page.getByLabel('Local seeded identity').selectOption('pilot.payments.editor')
  await page.getByRole('button', { name: 'Open local exercise workspace' }).click()
  await page.getByRole('heading', { name: 'Evidence handoff' }).waitFor()
  await page.getByRole('heading', { name: 'Checkout latency regression after deploy' }).waitFor()
  await page.getByText('synthetic GitHub event').waitFor()
  await page.locator('.pilot-event-top').getByText('ingested metric', { exact: true }).first().waitFor()
  await page.locator('.pilot-event-top').getByText('ingested log', { exact: true }).first().waitFor()
  await page.locator('.pilot-event-top').getByText('ingested trace', { exact: true }).first().waitFor()

  await page.getByRole('button', { name: 'Open investigation' }).click()
  await page.getByRole('heading', { name: 'Evidence-backed hypothesis' }).waitFor()
  await page.getByText('FRESH ANALYSIS').waitFor()
  const citedEvidence = page.locator('.pilot-citations .pilot-citation').first()
  const evidenceId = await citedEvidence.innerText()
  await citedEvidence.click()
  await page.locator('.pilot-evidence-detail').getByText(evidenceId, { exact: true }).waitFor()
  await page.getByText(/Resolved from captured snapshot/).waitFor()
  await page.getByText(/SHA-256/).last().waitFor()

  await page.reload()
  await page.getByRole('heading', { name: 'Evidence handoff' }).waitFor()
  const storedReportRow = page.locator('.pilot-report-row').first()
  await storedReportRow.waitFor()
  await storedReportRow.click()
  await page.getByText('STORED REPORT').waitFor()
  const storedCitation = page.locator('.pilot-citations .pilot-citation').first()
  const storedEvidenceId = await storedCitation.innerText()
  await storedCitation.click()
  await page.locator('.pilot-evidence-detail').getByText(storedEvidenceId, { exact: true }).waitFor()
  await page.getByText(/Resolved from captured snapshot/).waitFor()
  await page.getByText(/SHA-256/).last().waitFor()

  assert.deepEqual(errors, [], 'the pilot workflow should not emit browser exceptions')
  console.log('Pilot browser smoke passed: local sign-in, four signals, fresh analysis, reload, stored-report read, and citation resolution with live provider disabled.')
} finally {
  await browser.close()
}
