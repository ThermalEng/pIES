// 数据上传、质量报告与版本绑定验收。
// 配置保存/提交见 config-revision.spec.ts; 真实求解/结果/导出见 financial-evaluation.spec.ts。
// 前置: 独立用户、项目与一份占位配置由 API 造数;
// 数据上传/质量报告/绑定业务流程全部走 UI。

import { test, expect } from '@playwright/test'
import type { Page, BrowserContext } from '@playwright/test'
import { createSession, uniqueName, strongPassword } from './fixtures'
import { createEngineer, loginToken, requestJson } from './setup/api'

test.describe('场景 4: 数据上传 / 质量报告 / 绑定', () => {
  test('内置样例生成并绑定到项目', async ({ browser }) => {
    const username = uniqueName('es-data')
    const password = strongPassword('Init')
    const projectName = uniqueName('QA 数据项目')
    // 造数阶段(UI 登录前): 建用户 → API 建项目 → API 保存
    // 一份配置。配置与数据验收无关, 仅使工作台落地(tasks 重定向)时的
    // 配置读取为 200, 避免 404-as-absence 的控制台噪声误触发断言;
    // 数据上传/质量报告/绑定全走 UI。
    const apiCtx = await browser.newContext({ baseURL: process.env.E2E_APP_URL ?? 'http://web:80' })
    await createEngineer(apiCtx.request, username, password)
    const setupToken = await loginToken(apiCtx.request, username, password)
    const createdProj = await requestJson(apiCtx.request, 'POST', '/api/projects', {
      name: projectName,
      baseline_resolution: '1h',
      baseline_start_year: 2026,
      baseline_scenario_mode: 'single',
    }, setupToken)
    await requestJson(apiCtx.request, 'PUT', `/api/projects/${createdProj.project?.id ?? createdProj.id}/config`, {
      calculation_config: {
        schema: 'ies.calculation-config',
        schema_version: '1.0.0',
        mode: 'planning',
        predictions: [],
        generator: 'ies.generator.highs_milp@1.2.0',
        solver: 'ies.solver.highs@1.16.1',
        algorithm: null,
        evaluators: [],
        precision: 'medium',
        time_limit_seconds: 600,
        options: {},
        seed: null,
        outputs: ['solution'],
      },
      expected_revision: null,
    }, setupToken)
    await apiCtx.close()

    const context: BrowserContext = await browser.newContext()
    const page: Page = await context.newPage()
    const session = await createSession(page, username, password)
    await page.getByText(projectName).click()
    await expect(page).toHaveURL(/\/projects\/\d+\/tasks$/)
    await expect(page.getByRole('button', { name: /提交任务|Submit task/i }).first()).toBeVisible()
    await page.getByRole('navigation', { name: /工作台|Workspace/i }).getByText('数据管理').click()
    await expect(page).toHaveURL(/\/data$/)

    // 4a. 打开"内置样例数据"对话框, 生成 1h 合成数据
    await page.getByRole('button', { name: /内置样例数据|Built-in sample data/i }).click()
    await expect(page.getByText(/生成合成数据|Generate synthetic data/i)).toBeVisible()
    await page.getByRole('button', { name: /生成并上传|Generate & upload/i }).click()
    // 等待上传完成(质量报告面板出现: 上传结果 Alert 文案为"已通过校验")
    await expect(page.getByText(/已通过校验|Validation passed|Good quality/i).first()).toBeVisible({ timeout: 30_000 })
    // 关闭对话框(确定按钮)
    await page.getByRole('button', { name: /^确定$|^OK$/i }).click()

    // 4b. 数据集列表出现, 绑定最新版本到项目草稿
    await expect(page.getByText(/样例|sample/i).first()).toBeVisible()
    const bindBtn = page.getByRole('button', { name: /绑定到项目|Bind to project/i }).first()
    await bindBtn.click()
    // 绑定后按钮变为"解绑" 或状态徽章变化
    await expect(page.getByText(/已绑定|Bound/i).first()).toBeVisible({ timeout: 10_000 })

    session.assertNoErrors()
    await context.close()
  })
})

test.describe('PR #26: 两份数据集绑定状态与读回失败恢复', () => {
  test('逐项 GUI 绑定、刷新一致、读回失败仅重读、不重复提交', async ({ browser }) => {
    test.setTimeout(180_000)
    const username = uniqueName('es-bind-refresh')
    const password = strongPassword('Init')
    const projectName = uniqueName('QA 双数据绑定项目')
    const firstName = uniqueName('sample-first')
    const secondName = uniqueName('sample-second')

    const setup = await browser.newContext({ baseURL: process.env.E2E_APP_URL ?? 'http://web:80' })
    await createEngineer(setup.request, username, password)
    const token = await loginToken(setup.request, username, password)
    const created = await requestJson(setup.request, 'POST', '/api/projects', {
      name: projectName, baseline_resolution: '1h', baseline_start_year: 2026,
      baseline_scenario_mode: 'single',
    }, token)
    const projectId = created.project?.id ?? created.id
    await requestJson(setup.request, 'PUT', `/api/projects/${projectId}/config`, {
      calculation_config: {
        schema: 'ies.calculation-config', schema_version: '1.0.0',
        mode: 'planning', predictions: [], generator: 'ies.generator.highs_milp@1.2.0',
        solver: 'ies.solver.highs@1.16.1', algorithm: null, evaluators: [],
        precision: 'medium',
        time_limit_seconds: 600, options: {}, seed: null, outputs: ['solution'],
      },
      expected_revision: null,
    }, token)
    await setup.close()

    const context = await browser.newContext()
    const page = await context.newPage()
    const session = await createSession(page, username, password)
    await page.getByText(projectName).click()
    await page.getByRole('navigation', { name: /工作台|Workspace/i }).getByText('数据管理').click()
    await expect(page).toHaveURL(/\/data$/)

    async function addSample(name: string) {
      await page.getByRole('button', { name: /内置样例数据|Built-in sample data/i }).click()
      const dialog = page.getByRole('dialog')
      await dialog.locator('#sample-name').fill(name)
      await dialog.getByRole('button', { name: /生成并上传|Generate & upload/i }).click()
      await expect(dialog.getByText(/已通过校验|Validation passed/i).first()).toBeVisible({ timeout: 60_000 })
      await dialog.getByRole('button', { name: /^确定$|^OK$/i }).click()
      await expect(page.getByRole('row').filter({ hasText: name })).toBeVisible()
    }

    const row = (name: string) => page.getByRole('row').filter({ hasText: name })
    const bound = /^已绑定$|^Bound$/i
    const unbound = /^未绑定$|^Unbound$/i
    const bind = /绑定到项目|Bind to project/i

    await addSample(firstName)
    await addSample(secondName)
    await expect(row(firstName).getByText(unbound)).toBeVisible()
    await expect(row(secondName).getByText(unbound)).toBeVisible()

    // Hold delivery of the real write: a new upload must not start before the
    // subsequent project read has settled and would remount its empty form.
    let releaseBinding!: () => void
    let receivedBinding!: () => void
    const bindingGate = new Promise<void>(resolve => { releaseBinding = resolve })
    const bindingReady = new Promise<void>(resolve => { receivedBinding = resolve })
    const draftPath = `**/api/projects/${projectId}/draft`
    await page.route(draftPath, async route => {
      if (route.request().method() !== 'PUT') return route.continue()
      const response = await route.fetch()
      receivedBinding()
      await bindingGate
      await route.fulfill({ response })
    })
    const upload = page.getByRole('button', { name: /^上传数据$|^Upload data$/i })
    const sample = page.getByRole('button', { name: /内置样例数据|Built-in sample data/i })
    try {
      await row(firstName).getByRole('button', { name: bind }).click()
      await bindingReady
      await expect(upload).toBeDisabled()
      await expect(sample).toBeDisabled()
    } finally {
      releaseBinding()
    }
    await expect(row(firstName).getByText(bound)).toBeVisible()
    await page.unroute(draftPath)
    await expect(upload).toBeEnabled()
    await expect(sample).toBeEnabled()
    await upload.click()
    await page.locator('#dset-name').fill('next upload input')
    await expect(page.locator('#dset-name')).toHaveValue('next upload input')
    await page.getByRole('dialog').getByRole('button', { name: /^取消$|^Cancel$/i }).click()
    await expect(row(firstName).getByRole('button', { name: bind })).toBeDisabled()
    await expect(row(secondName).getByText(unbound)).toBeVisible()
    await expect(row(secondName).getByRole('button', { name: bind })).toBeEnabled()

    await page.reload()
    await expect(row(firstName).getByText(bound)).toBeVisible()
    await expect(row(secondName).getByText(unbound)).toBeVisible()

    // 只拦第二次真实绑定成功后的首个项目 GET；被测 PUT 由用户点击产生。
    let draftWrites = 0
    let failNextRead = false
    let failedReads = 0
    page.on('response', (response) => {
      if (response.request().method() === 'PUT' &&
          new URL(response.url()).pathname === `/api/projects/${projectId}/draft` &&
          response.status() === 200) {
        draftWrites += 1
        failNextRead = true
      }
    })
    await page.route(`**/api/projects/${projectId}`, (route) => {
      if (route.request().method() === 'GET' && failNextRead) {
        failNextRead = false
        failedReads += 1
        return route.fulfill({ status: 503, contentType: 'application/json', body: '{"error":"synthetic read failure"}' })
      }
      return route.continue()
    })

    await row(secondName).getByRole('button', { name: bind }).click()
    await expect(page.getByText(/写入成功.*读回失败|was saved, but reading project state failed/i)).toBeVisible()
    const retry = page.getByRole('button', { name: /只重读项目绑定状态|Retry reading project bindings only/i })
    await expect(retry).toBeVisible()
    await expect(page.getByRole('button', { name: bind })).toHaveCount(0)
    expect(draftWrites).toBe(1)
    expect(failedReads).toBe(1)

    await retry.click()
    await expect(row(firstName).getByText(bound)).toBeVisible()
    await expect(row(secondName).getByText(bound)).toBeVisible()
    await expect(row(firstName).getByRole('button', { name: bind })).toBeDisabled()
    await expect(row(secondName).getByRole('button', { name: bind })).toBeDisabled()
    expect(draftWrites).toBe(1)

    // 来源版本弹窗使用同一权威项目草稿，不因仅刷新数据列表而滞后。
    for (const name of [firstName, secondName]) {
      await row(name).getByRole('button', { name: /版本|Versions/i }).click()
      const dialog = page.getByRole('dialog')
      await expect(dialog.getByText(bound)).toBeVisible()
      await expect(dialog.getByRole('button', { name: /解除绑定|Unbind/i })).toBeVisible()
      await dialog.getByRole('button', { name: /^关闭$|^Close$/i }).last().click()
    }

    await page.reload()
    await expect(row(firstName).getByText(bound)).toBeVisible()
    await expect(row(secondName).getByText(bound)).toBeVisible()
    expect(draftWrites).toBe(1)
    session.assertNoErrors([
      { method: 'GET', path: `/api/projects/${projectId}`, status: 503, times: 1 },
    ])
    await context.close()
  })
})
