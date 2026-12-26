import { expect, test } from '@playwright/test'

import { createSession, strongPassword, uniqueName } from './fixtures'
import { APP_URL as APP } from './fixtures/env'
import { scaffoldProject } from './financial-scaffold'
import { createEngineer, loginToken, requestJson } from './setup/api'

test('从任务中心提交并取消排队任务', async ({ browser }) => {
  const setup = await browser.newContext({ baseURL: APP })
  const username = uniqueName('es-queued')
  const password = strongPassword('Queued')
  await createEngineer(setup.request, username, password)
  const token = await loginToken(setup.request, username, password)
  const pid = await scaffoldProject(
    requestJson, setup.request, token, uniqueName('queued-project'), uniqueName('queued-profile'),
  )
  await setup.close()

  const context = await browser.newContext()
  const page = await context.newPage()
  await createSession(page, username, password)
  await page.goto(`/projects/${pid}/tasks`)
  await page.getByRole('button', { name: '提交任务', exact: true }).first().click()
  const submit = page.getByRole('dialog')
  await submit.locator('#task-type').selectOption('optimization')
  await submit.locator('#task-construction-period').fill('0')
  await expect(submit.locator('#task-operation-years')).toHaveValue('1')
  await submit.locator('#task-discount-rate').fill('0.08')
  await expect(submit.locator('#task-construction-payment-0')).toHaveValue('1')
  await expect(submit.locator('#task-construction-payment-0')).not.toBeEditable()

  const submitted = page.waitForResponse((response) =>
    response.request().method() === 'POST'
    && new URL(response.url()).pathname === `/api/projects/${pid}/tasks`,
  )
  await submit.getByRole('button', { name: '提交任务', exact: true }).click()
  const response = await submitted
  expect(response.status()).toBe(201)
  const { task } = await response.json()
  expect(task.status).toBe('queued')
  await expect(submit).toBeHidden()

  const row = page.getByRole('row').filter({ hasText: `#${task.id}` })
  await row.click()
  const detail = page.locator('.ies-task-detail')
  await expect(detail.getByText('排队中', { exact: true })).toBeVisible()

  await page.getByRole('button', { name: '取消任务', exact: true }).click()
  await page.getByRole('dialog').getByRole('button', { name: '确认', exact: true }).click()
  await expect(row.getByText('已取消', { exact: true })).toBeVisible()
  await expect(detail.getByText('已取消', { exact: true })).toBeVisible()
  await expect(detail.getByText('TASK-CANCEL-001', { exact: true })).toBeVisible()
  const view = await page.request.get(`/api/projects/${pid}/tasks/${task.id}`)
  expect((await view.json()).task.status).toBe('cancelled')

  // 重试终态任务必须立刻刷新详情状态并恢复详情轮询
  let detailPollsAfterRetry = 0
  let retryCompleted = false
  page.on('response', (res) => {
    if (
      retryCompleted
      && res.request().method() === 'GET'
      && new URL(res.url()).pathname === `/api/projects/${pid}/tasks/${task.id}`
      && res.status() === 200
    ) {
      detailPollsAfterRetry += 1
    }
  })
  await detail.getByRole('button', { name: '重试任务', exact: true }).click()
  const retryDone = page.waitForResponse((res) =>
    res.request().method() === 'POST'
    && new URL(res.url()).pathname === `/api/projects/${pid}/tasks/${task.id}/retry`,
  )
  await page.getByRole('dialog').getByRole('button', { name: '确认', exact: true }).click()
  expect((await retryDone).status()).toBe(200)
  await expect(detail.getByText('排队中', { exact: true })).toBeVisible()
  await expect(detail.getByRole('button', { name: '取消任务', exact: true })).toBeVisible()
  retryCompleted = true
  await expect.poll(() => detailPollsAfterRetry, { timeout: 10_000 }).toBeGreaterThanOrEqual(1)
  await context.close()
})
