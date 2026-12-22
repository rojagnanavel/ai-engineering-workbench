import { expect, test } from '@playwright/test'

import { auth } from './helpers.ts'

// The mock provider accepts any key except this one (ADR-012).
const REJECTED_KEY = 'mock-invalid'
const FIRST_KEY = ['mock', 'first', 'connection', 'AAA1'].join('-')
const SECOND_KEY = ['mock', 'second', 'connection', 'BBB2'].join('-')
const CONNECTION = '/api/v1/providers/mock/connection'

test.describe('Milestone 4: provider keys, end to end', () => {
  // The dev user is shared: start and finish without a stored key.
  test.beforeEach(({ request }) => request.delete(CONNECTION, { headers: auth }))
  test.afterEach(({ request }) => request.delete(CONNECTION, { headers: auth }))

  test('an invalid replacement never overwrites a working key', async ({ page, request }) => {
    await page.goto('/')
    await page.getByRole('button', { name: 'Provider keys' }).click()
    const card = page.getByRole('article', { name: 'Mock (development)' })

    await card.getByRole('button', { name: 'Connect' }).click()
    await card.getByLabel('API key').fill(FIRST_KEY)
    await card.getByRole('button', { name: 'Check and save' }).click()
    await expect(card.getByText('Mock (development) connected.')).toBeVisible()
    await expect(card.getByText('…AAA1')).toBeVisible()
    const before = await (await request.get(CONNECTION, { headers: auth })).json()

    await card.getByRole('button', { name: 'Replace key' }).click()
    await card.getByLabel('New API key').fill(REJECTED_KEY)
    await card.getByRole('button', { name: 'Check and save' }).click()
    await expect(card.getByRole('alert')).toContainText('still in use')
    // The stored connection is exactly as it was, also after a reload.
    expect(await (await request.get(CONNECTION, { headers: auth })).json()).toEqual(before)
    await page.reload()
    await expect(card.getByText('…AAA1')).toBeVisible()
    await expect(card.getByText('Connected', { exact: true })).toBeVisible()

    await card.getByRole('button', { name: 'Replace key' }).click()
    await card.getByLabel('New API key').fill(SECOND_KEY)
    await card.getByRole('button', { name: 'Check and save' }).click()
    await expect(card.getByText('Mock (development) key replaced.')).toBeVisible()
    await expect(card.getByText('…BBB2')).toBeVisible()

    await card.getByRole('button', { name: 'Remove' }).click()
    await card.getByRole('button', { name: 'Remove key' }).click()
    await expect(card.getByText('Mock (development) key removed.')).toBeVisible()
    expect((await request.get(CONNECTION, { headers: auth })).status()).toBe(404)
  })

  test('the full key never comes back from the server or stays in the browser', async ({
    page,
  }) => {
    const bodies: Promise<string>[] = []
    page.on('response', (response) => {
      if (response.url().includes('/api/')) bodies.push(response.text().catch(() => ''))
    })
    await page.goto('/?page=keys')
    const card = page.getByRole('article', { name: 'Mock (development)' })
    await card.getByRole('button', { name: 'Connect' }).click()
    await card.getByLabel('API key').fill(FIRST_KEY)
    await card.getByRole('button', { name: 'Check and save' }).click()
    await expect(card.getByText('…AAA1')).toBeVisible()

    const received = await Promise.all(bodies)
    expect(received.some((body) => body.includes('…AAA1'))).toBe(true) // we did capture the save
    expect(received.join()).not.toContain(FIRST_KEY)
    const stored = await page.evaluate(() =>
      JSON.stringify([{ ...localStorage }, { ...sessionStorage }, document.cookie]),
    )
    expect(stored).not.toContain(FIRST_KEY)
    expect(await page.content()).not.toContain(FIRST_KEY)
  })
})
