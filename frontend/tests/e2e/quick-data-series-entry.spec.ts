import { test, expect } from '@playwright/test'
import { createSession, uniqueName, strongPassword } from './fixtures'
import { cloneAndConfigureDevices } from './setup/devices'
import { createEngineer, loginToken, requestJson } from './setup/api'
import { APP_URL as APP } from './fixtures/env'

test('model quick data-series entry supports upload and generate without stale-request modal takeover', async ({ browser }) => {
  const username = uniqueName('quick-series')
  const password = strongPassword('Init')
  const api = await browser.newContext({ baseURL: APP })
  await createEngineer(api.request, username, password)
  const token = await loginToken(api.request, username, password)
  const created = await requestJson(api.request, 'POST', '/api/projects', {
    name: uniqueName('quick-series-project'),
    baseline_resolution: '1h',
    baseline_start_year: 2026,
    baseline_operation_years: 1,
    baseline_scenario_mode: 'single',
  }, token)
  const projectId = created.project.id as number
  await cloneAndConfigureDevices(api.request, projectId, token, [
    { prototypeId: 'ies.device.electric_load', name: 'quick-entry-load', economics: null },
  ])
  await api.close()

  const context = await browser.newContext()
  const page = await context.newPage()
  const session = await createSession(page, username, password)

  let delayNextCatalog = false
  let delayedRequestStarted!: () => void
  let delayedRequestFinished!: () => void
  const requestStarted = new Promise<void>((resolve) => { delayedRequestStarted = resolve })
  const requestFinished = new Promise<void>((resolve) => { delayedRequestFinished = resolve })
  await page.route('**/api/ecosystem/stage-catalog', async (route) => {
    if (!delayNextCatalog) {
      await route.continue()
      return
    }
    delayNextCatalog = false
    delayedRequestStarted()
    const response = await route.fetch()
    await new Promise((resolve) => setTimeout(resolve, 1_500))
    await route.fulfill({ response })
    delayedRequestFinished()
  })

  await page.goto(`/projects/${projectId}/model`)
  const node = page.locator('.react-flow__node').filter({ hasText: 'quick-entry-load' }).first()
  await expect(node).toBeVisible({ timeout: 30_000 })
  await node.click()
  await page.locator('#mp-source-mode-electricity_demand').selectOption('data')
  const addSeries = page.getByTestId('mp-source-add-series-electricity_demand')
  await expect(addSeries).toBeVisible()

  await addSeries.click()
  let chooser = page.getByRole('dialog')
  await expect(chooser.getByTestId('quick-data-option-upload')).toBeVisible()
  await expect(chooser.getByTestId('quick-data-option-generate')).toBeVisible()

  // Keep the generator catalog request in flight while the user opens the chooser again and picks upload.
  delayNextCatalog = true
  await chooser.getByTestId('quick-data-option-generate').click()
  await expect(page.getByTestId('mp-quick-data-banner')).toContainText('正在加载')
  await requestStarted
  await addSeries.click()
  chooser = page.getByRole('dialog')
  await chooser.getByTestId('quick-data-option-upload').click()

  const uploadDialog = page.getByRole('dialog')
  await expect(uploadDialog).toContainText('上传完整周期数据')
  await expect(uploadDialog.locator('#dset-name')).toBeVisible()
  await requestFinished
  await expect(uploadDialog.locator('#dset-name')).toBeVisible()
  await expect(page.getByRole('heading', { name: '生成数据序列' })).toHaveCount(0)

  await uploadDialog.getByRole('button', { name: '取消' }).click()
  await addSeries.click()
  chooser = page.getByRole('dialog')
  await chooser.getByTestId('quick-data-option-generate').click()
  await expect(page.getByRole('heading', { name: '生成数据序列' })).toBeVisible()

  session.assertNoErrors([
    { method: 'GET', path: `/api/projects/${projectId}/config`, status: 404 },
  ])
  await context.close()
})
