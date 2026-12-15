// Real Worker observations, real task and browser. No response or state injection.
import { test, expect } from '@playwright/test'
import { createSession, strongPassword, uniqueName } from './fixtures'
import { createEngineer, loginToken, requestJson } from './setup/api'
import { APP_URL as APP } from './fixtures/env'
import { scaffoldProject } from './financial-scaffold'

test('任务运行图标旋转、完成进度100%，保留共享资源观测', async ({ browser }, testInfo) => {
  test.setTimeout(420_000)
  const username = uniqueName('es_resources')
  const password = strongPassword('Resources')
  const setup = await browser.newContext({ baseURL: APP })
  await createEngineer(setup.request, username, password)
  const token = await loginToken(setup.request, username, password)
  const pid = await scaffoldProject(requestJson, setup.request, token,
    uniqueName('运行资源验收'), uniqueName('resources-finance'), { operationYears: 5 })
  const config = await requestJson(setup.request, 'GET', `/api/projects/${pid}/config`, undefined, token)
  const context = await browser.newContext({ reducedMotion: 'no-preference' })
  const page = await context.newPage()
  await createSession(page, username, password)
  await page.goto(`/projects/${pid}/tasks`)
  const created = await requestJson(page.request, 'POST', `/api/projects/${pid}/tasks`, {
    task_type: 'optimization', config: { config_revision: config.revision },
    evaluation: { evaluation_years: 5, construction_period: 0, operation_years: 5,
      discount_rate: 0.08, construction_payments: [{ t: 0, ratio: 1 }] },
    idempotency_key: uniqueName('resource-task'),
  })
  const taskId = created.task.id
  await page.reload()
  const row = page.locator('section.ies-card')
    .filter({ has: page.getByRole('heading', { name: '任务列表' }) })
    .locator('.ies-table__row').filter({ hasText: new RegExp(`#${taskId}(?!\\d)`) })
  const runningIcon = row.locator('.ies-badge').filter({ hasText: /^运行中$/ })
    .locator('.ies-badge__icon svg')
  await expect(runningIcon).toBeVisible({ timeout: 30_000 })
  await expect(runningIcon).toHaveCSS('animation-name', 'ies-rotate')
  const animationTime = await runningIcon.evaluate(el => Number(el.getAnimations()[0].currentTime))
  await expect.poll(() => runningIcon.evaluate(el => Number(el.getAnimations()[0].currentTime)))
    .toBeGreaterThan(animationTime)
  await page.screenshot({ path: testInfo.outputPath('task-running.png') })
  let facts: any
  await expect(async () => {
    const response = await requestJson(page.request, 'GET',
      `/api/projects/${pid}/tasks/${taskId}`)
    expect(response.task.status).toBe('completed')
    expect(response.task.summary.percent).toBe(100)
    expect(response.task.progress.percent).toBe(100)
    expect(response.task.progress.stage).toBe('done')
    facts = response.task.progress.detail.worker_resources
  }).toPass({ timeout: 300_000, intervals: [2000] })
  expect(facts.source).toBe('docker_attrs')
  if (process.env.E2E_WORKER_MEMORY_BYTES) {
    expect(facts.memory_limit_bytes).toBe(Number(process.env.E2E_WORKER_MEMORY_BYTES))
  } else {
    expect(facts.memory_limit_bytes === null || typeof facts.memory_limit_bytes === 'number').toBe(true)
  }
  await expect(row.getByText('已完成', { exact: true })).toBeVisible()
  await expect(row.getByRole('progressbar')).toHaveAttribute('aria-valuenow', '100')
  await expect(row.locator('.ies-badge').filter({ hasText: /^已完成$/ })
    .locator('.ies-badge__icon svg')).toHaveCSS('animation-name', 'none')
  await row.click()
  const detail = page.locator('.ies-task-detail')
  await expect(detail.getByRole('heading', { name: '任务详情', exact: true })).toBeVisible()
  await expect(detail.getByText(`#${taskId}`, { exact: true })).toBeVisible()
  await expect(detail.getByText('已完成', { exact: true })).toBeVisible()
  await detail.getByText('运行资源与尝试记录', { exact: true }).click()
  const resources = page.getByRole('region', { name: '运行资源（最近阶段观测）' })
  await expect(resources).toBeVisible()
  await expect(resources).toContainText('不是任务独享额度')
  await expect(resources).toContainText('不代表本任务峰值')
  const memory = resources.locator('dt').filter({ hasText: '共享内存硬限额' }).locator('xpath=following-sibling::dd[1]')
  if (typeof facts.memory_limit_bytes === 'number') {
    const value = (facts.memory_limit_bytes / 1024 ** 3).toLocaleString(undefined, { maximumFractionDigits: 2 })
    await expect(memory).toHaveText(`${value} GiB`)
  } else {
    await expect(memory).toContainText('未知')
  }
  await page.getByRole('button', { name: '语言', exact: true }).click()
  await expect(page.getByRole('region', { name: 'Runtime resources (latest stage observation)' }))
    .toContainText('not reserved for this task')
  await page.screenshot({ path: testInfo.outputPath('task-completed.png') })
  await context.close()
  await setup.close()
})
