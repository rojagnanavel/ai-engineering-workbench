import { expect, type APIRequestContext, type Locator, type Page } from '@playwright/test'

import { E2E_AUTH_TOKEN } from './env.ts'

export const auth = { Authorization: `Bearer ${E2E_AUTH_TOKEN}` }

/** A prompt no earlier run used, so a result can't come from a previous test. */
export const uniquePrompt = (topic: string) => `${topic} (e2e ${Date.now()})`

export async function startExperiment(
  page: Page,
  prompt: string,
  models: string[],
  systemPrompt?: string,
): Promise<string> {
  await page.goto('/')
  await page.getByLabel('Prompt', { exact: true }).fill(prompt)
  if (systemPrompt) await page.getByLabel('System prompt').fill(systemPrompt)
  for (const name of models) {
    await page.getByRole('checkbox', { name: new RegExp(`^${name}\\b`) }).check()
  }
  await page.getByRole('button', { name: 'Run' }).click()
  await expect(page).toHaveURL(/\?execution=[0-9a-f-]{36}$/)
  return new URL(page.url()).searchParams.get('execution')!
}

export const runCard = (page: Page, model: string): Locator =>
  page.getByRole('article', { name: `${model} result` })

export const output = (card: Locator): Locator => card.getByTestId(/^output-\d+$/)

export interface ApiRun {
  model: { display_name: string }
  status: string
  output: string | null
}

export async function fetchExecution(
  request: APIRequestContext,
  id: string,
): Promise<{ status: string; runs: ApiRun[] }> {
  const response = await request.get(`/api/v1/executions/${id}`, { headers: auth })
  expect(response.ok()).toBe(true)
  return response.json()
}
