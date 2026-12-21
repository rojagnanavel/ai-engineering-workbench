import { expect, test } from '@playwright/test'

import { fetchExecution, output, runCard, startExperiment, uniquePrompt } from './helpers.ts'

test.describe('Milestone 3: the first mocked experiment, end to end', () => {
  test('runs one prompt on several models and shows results side by side as they stream', async ({
    page,
    request,
  }) => {
    const id = await startExperiment(page, uniquePrompt('Explain database transactions'), [
      'Mock Fast',
      'Mock Slow',
      'Mock Failing',
    ])

    // Progressive results (FR-07): Mock Slow's text grows while it is still generating.
    const slow = runCard(page, 'Mock Slow')
    await expect(slow.getByText('Generating…')).toBeVisible()
    await expect(output(slow)).not.toBeEmpty()
    const early = (await output(slow).textContent())!.length
    await expect.poll(async () => (await output(slow).textContent())!.length).toBeGreaterThan(early)
    await expect(slow.getByText('Generating…')).toBeVisible() // still going: this was live

    // Partial failure (FR-08): one model fails, the others still complete.
    await expect(page.getByTestId('execution-status')).toHaveText('Partially failed', {
      timeout: 30_000,
    })
    await expect(runCard(page, 'Mock Fast').getByText('Completed')).toBeVisible()
    await expect(slow.getByText('Completed')).toBeVisible()
    const failing = runCard(page, 'Mock Failing')
    await expect(failing.getByText('Failed', { exact: true })).toBeVisible()
    await expect(failing.getByRole('alert')).toContainText('This may work if you try again.')
    await expect(failing.getByText('Partial output before the failure:')).toBeVisible()

    // What the browser shows is exactly what the backend stored.
    const stored = await fetchExecution(request, id)
    expect(stored.status).toBe('partially_failed')
    for (const run of stored.runs) {
      await expect(output(runCard(page, run.model.display_name))).toHaveText(run.output ?? '', {
        useInnerText: true,
      })
    }
  })

  test('a refresh in the middle of a run loses nothing and repeats nothing', async ({
    page,
    request,
  }) => {
    const id = await startExperiment(page, uniquePrompt('How a write-ahead log works'), [
      'Mock Slow',
    ])
    const slow = runCard(page, 'Mock Slow')
    await expect(output(slow)).not.toBeEmpty()
    await expect(slow.getByText('Generating…')).toBeVisible()

    await page.reload()

    // Straight after the reload: the text saved so far is back, and it is still running.
    await expect(output(slow)).not.toBeEmpty()
    await expect(slow.getByText('Generating…')).toBeVisible()
    const resumedFrom = (await output(slow).textContent())!

    await expect(slow.getByText('Completed')).toBeVisible({ timeout: 30_000 })
    const stored = await fetchExecution(request, id)
    const final = stored.runs[0]!.output!
    await expect(output(slow)).toHaveText(final, { useInnerText: true })
    expect(final.startsWith(resumedFrom)).toBe(true) // continued from where it was
    expect(final.length).toBeGreaterThan(resumedFrom.length)
  })

  test('a link to a finished execution shows the saved results', async ({ page, request }) => {
    const id = await startExperiment(page, uniquePrompt('Saved results'), ['Mock Fast'])
    await expect(page.getByTestId('execution-status')).toHaveText('Completed')

    const stored = await fetchExecution(request, id)
    await page.goto(`/?execution=${id}`) // a fresh page load, e.g. from a bookmark
    const fast = runCard(page, 'Mock Fast')
    await expect(fast.getByText('Completed')).toBeVisible()
    await expect(output(fast)).toHaveText(stored.runs[0]!.output!, { useInnerText: true })
  })

  test('explains why a selection is rejected, without starting anything', async ({ page }) => {
    await page.goto('/')
    await page.getByLabel('Prompt', { exact: true }).fill(uniquePrompt('Rejected'))
    await page.getByLabel('System prompt').fill('Be brief.')
    await page.getByRole('checkbox', { name: /^Mock Failing\b/ }).check()
    await page.getByRole('button', { name: 'Run' }).click()
    await expect(page.getByRole('alert')).toContainText('Mock Failing:')
    await expect(page.getByRole('alert')).toContainText('system prompt')
    await expect(page).not.toHaveURL(/execution=/)
  })

  test('an unknown execution link says so', async ({ page }) => {
    await page.goto('/?execution=00000000-0000-7000-8000-000000000000')
    await expect(page.getByText('This execution was not found.')).toBeVisible()
  })
})
