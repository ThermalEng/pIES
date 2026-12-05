// R7 直接证据包导出: 内置四维评估体系退役后, Excel 导出直接按 evidence_package_id 导出,
// 不触发任何 /result/assess 或 /result/assessments 请求。
// A(结果页「导出」Tab 入口, 真实链): 直接导出成功、零评估请求、请求体仅含 evidence_package_id + lang。
// B(独立导出页入口, 定向失败注入): POST /exports/excel 返回 500 时页面显示真实导出错误且不静默吞错,
//   解除注入后可正常下载。
// 准备走公开 API(脚手架＋真实求解); 被测点击/导出走 GUI, API 正文不 mock。

import { test, expect } from '@playwright/test'
import type { Page, BrowserContext } from '@playwright/test'
import { createSession, uniqueName, strongPassword } from './fixtures'
import { createEngineer, loginToken, requestJson } from './setup/api'
import { APP, scaffoldProject } from './financial-scaffold'

interface PostRecord {
  url: string
  body: string
}

function watchExportPosts(page: Page): PostRecord[] {
  const posts: PostRecord[] = []
  page.on('request', (req) => {
    if (req.url().includes('/result/assess') || (req.method() === 'POST' && req.url().includes('/exports/excel'))) {
      posts.push({ url: req.url(), body: req.postData() ?? '' })
    }
  })
  return posts
}

async function submitEvaluationViaUI(page: Page): Promise<void> {
  await page.getByRole('navigation', { name: /工作台|Workspace/i }).getByText('任务中心').click({ timeout: 30_000 })
  await page.getByRole('button', { name: /提交任务|Submit task/i }).first().click({ timeout: 30_000 })
  await page.locator('#task-type').selectOption('optimization')
  await page.locator('#task-construction-period').fill('1')
  await page.locator('#task-operation-years').fill('2')
  await page.locator('#task-discount-rate').fill('0.08')
  await page.locator('#task-construction-payments').fill('[{"t": 0, "ratio": 0.6}, {"t": 1, "ratio": 0.4}]')
  await page.locator('#task-maintenance-expenses').fill('[]')
  const submitBtn = page.getByRole('button', { name: /提交任务|Submit task/i }).last()
  await expect(submitBtn).toBeEnabled({ timeout: 10_000 })
  await submitBtn.click({ timeout: 30_000 })
  await expect(page.locator('.ies-table__row').first()).toBeVisible({ timeout: 15_000 })
}

async function waitCompleted(page: Page): Promise<void> {
  await page.locator('.ies-table__row').first().click({ timeout: 30_000 })
  await expect(page.locator('.ies-task-detail')).toBeVisible({ timeout: 10_000 })
  const detailBadge = page.locator('.ies-task-detail .ies-badge__label').first()
  await expect(async () => {
    const text = (await detailBadge.textContent()) ?? ''
    expect(text).toMatch(/已完成|Completed/i)
  }).toPass({ timeout: 240_000, intervals: [10_000] })
}

async function openResults(page: Page): Promise<void> {
  const viewResults = page.getByRole('link', { name: /查看结果|View results/i })
  await expect(viewResults).toBeVisible({ timeout: 10_000 })
  await viewResults.click({ timeout: 30_000 })
  await expect(page).toHaveURL(/\/results/)
}

/** 单账号全流程脚手架: 公开 API 建项目(真实求解在 GUI 提交后发生)。 */
async function scaffoldSolvedBase(
  browser: import('@playwright/test').Browser,
  tag: string,
  projectName: string,
) {
  const soloUser = uniqueName(`es-r7-${tag}`)
  const soloPass = strongPassword('Init')
  const soloCtx = await browser.newContext({ baseURL: APP })
  await createEngineer(soloCtx.request, soloUser, soloPass)
  const soloToken = await loginToken(soloCtx.request, soloUser, soloPass)
  const soloPid = await scaffoldProject(
    requestJson, soloCtx.request, soloToken, projectName, `r7${tag}-hp-${Date.now()}`,
  )
  const pre = await requestJson(soloCtx.request, 'POST', `/api/projects/${soloPid}/validation/run`, {}, soloToken)
  expect(
    (pre.report?.diagnostics ?? []).filter((d: { blocking: boolean }) => d.blocking),
  ).toEqual([])
  return { soloCtx, soloUser, soloPass, soloToken, soloPid }
}

test.describe('R7: 直接按证据包导出 Excel', () => {
  test.setTimeout(900_000)

  test('A: 结果页导出直接携带 evidence_package_id 且零评估请求', async ({ browser }) => {
    const projectName = uniqueName('R7导出A项目')
    const { soloCtx, soloUser, soloPass } = await scaffoldSolvedBase(browser, 'a', projectName)

    const context: BrowserContext = await browser.newContext()
    const page: Page = await context.newPage()
    const session = await createSession(page, soloUser, soloPass)
    const posts = watchExportPosts(page)
    await page.getByText(projectName).click({ timeout: 30_000 })
    await expect(page).toHaveURL(/\/projects\/\d+\/tasks$/)
    await expect(page.getByRole('button', { name: /提交任务|Submit task/i }).first()).toBeVisible()
    await submitEvaluationViaUI(page)
    await waitCompleted(page)
    await openResults(page)

    await page.getByRole('tab', { name: /^导出$|^Export$/i }).click()
    const exportCard = page.locator('section.ies-card').filter({
      has: page.getByRole('heading', { name: '导出', exact: true }),
    })
    const downloadPromise = page.waitForEvent('download', { timeout: 120_000 })
    await exportCard.getByRole('button', { name: '导出 Excel', exact: true }).click({ timeout: 30_000 })
    const download = await downloadPromise
    expect(download.suggestedFilename()).toMatch(/\.xlsx$/)

    // 零评估相关请求; Excel 请求仅携带 evidence_package_id 与 lang。
    expect(posts.filter((p) => p.url.includes('/result/assess'))).toEqual([])
    const excelPosts = posts.filter((p) => p.url.includes('/exports/excel'))
    expect(excelPosts.length).toBe(1)
    const body = JSON.parse(excelPosts[0].body) as Record<string, unknown>
    expect(typeof body.evidence_package_id).toBe('number')
    expect(body.evidence_package_id as number).toBeGreaterThan(0)
    expect('assessment_id' in body).toBe(false)

    await soloCtx.close()
    session.assertNoErrors()
    await context.close()
  })

  test('B: 独立导出页导出失败显示真实错误且解除后可恢复下载', async ({ browser }) => {
    const projectName = uniqueName('R7导出B项目')
    const { soloCtx, soloUser, soloPass, soloPid } = await scaffoldSolvedBase(browser, 'b', projectName)

    const context: BrowserContext = await browser.newContext()
    const page: Page = await context.newPage()
    const session = await createSession(page, soloUser, soloPass)
    const posts = watchExportPosts(page)
    await page.getByText(projectName).click({ timeout: 30_000 })
    await expect(page).toHaveURL(/\/projects\/\d+\/tasks$/)
    await expect(page.getByRole('button', { name: /提交任务|Submit task/i }).first()).toBeVisible()
    await submitEvaluationViaUI(page)
    await waitCompleted(page)

    // 独立导出页, 对 POST /exports/excel 定向注入 500。
    await page.getByRole('navigation', { name: /工作台|Workspace/i }).getByText('导出').click({ timeout: 30_000 })
    await expect(page).toHaveURL(/\/export$/)
    await context.route(
      (url) => url.pathname.endsWith('/exports/excel'),
      async (route) => {
        if (route.request().method() === 'POST') {
          await route.fulfill({
            status: 500,
            contentType: 'application/json',
            body: '{"detail":"r7 injected excel export failure"}',
          })
          return
        }
        await route.continue()
      },
    )
    await page.getByRole('button', { name: '导出 Excel 报告', exact: true }).click({ timeout: 30_000 })

    // 显示真实错误且零评估请求。
    await expect(page.getByText(/导出失败/).first()).toBeVisible({ timeout: 30_000 })
    expect(posts.filter((p) => p.url.includes('/result/assess'))).toEqual([])

    // 解除注入后重新点击可正常下载。
    await context.unrouteAll({ behavior: 'wait' })
    const downloadPromise = page.waitForEvent('download', { timeout: 120_000 })
    await page.getByRole('button', { name: '导出 Excel 报告', exact: true }).click({ timeout: 30_000 })
    const download = await downloadPromise
    expect(download.suggestedFilename()).toMatch(/\.xlsx$/)

    await soloCtx.close()
    session.assertNoErrors([
      { method: 'POST', path: `/api/projects/${soloPid}/exports/excel`, status: 500, times: 1 },
    ])
    await context.close()
  })
})
