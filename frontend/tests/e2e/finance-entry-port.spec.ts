import { test, expect } from '@playwright/test'
import type { BrowserContext, Page } from '@playwright/test'
import { createSession, uniqueName, strongPassword } from './fixtures'
import { createEngineer, createProject, loginToken } from './setup/api'
import { APP_URL as APP } from './fixtures/env'
import { financeProfile } from './setup/finance'

test.describe('财务入口与反向代理', () => {
  test.beforeEach(() => {
    expect(new URL(APP).port, '请通过 .github/ci/test-browser.sh 运行').toBe('8081')
  })

  test('A: 尾斜杠重定向 Location 保持实际请求的 Host 与端口', async ({ request }) => {
    await test.step('未跟随重定向时, Location 不得丢失部署端口', async () => {
      const res = await request.get('/api/finance-profiles/', { maxRedirects: 0 })
      const origin = new URL(APP).origin
      const loc = res.headers()['location']
      if (res.ok()) {
        // 若路由已消除重定向则无 Location; 不存在旧形状的跨端口跳转
        expect(loc).toBeUndefined()
      } else {
        expect(res.status()).toBe(307)
        expect(loc?.startsWith(origin)).toBe(true)
      }
    })
    await test.step('跟随重定向后回到同一部署并成功(列表 401 为未登录, 不是跨端口 404)', async () => {
      const res = await request.get('/api/finance-profiles/')
      // 未携带会话 → 401; 关键是请求未被重定向到错误端口而 404/5xx
      expect([200, 401]).toContain(res.status())
    })
  })

  test('B: 财务页列表/登记/引用全流程(真实浏览器)', async ({ browser }) => {
    const username = uniqueName('es-finport')
    const password = strongPassword('Init')
    const projectName = uniqueName('S0 财务入口项目')
    const profileId = `s0_port_${Date.now()}`

    // 前置造数(工程师 + 项目)走 API, 与被测 UI 动作隔离。
    const apiCtx = await browser.newContext({ baseURL: APP })
    await createEngineer(apiCtx.request, username, password)
    const token = await loginToken(apiCtx.request, username, password)
    const created = await createProject(apiCtx.request, token, projectName)

    const context: BrowserContext = await browser.newContext()
    const page: Page = await context.newPage()
    await createSession(page, username, password)
    const financeUrl = new URL(`/projects/${created.id}/finance`, APP).href
    await page.goto(financeUrl)
    await expect(page).toHaveURL(financeUrl)
    await expect(page.locator('#finance-profile-select')).toBeVisible({ timeout: 30_000 })

    // 登记(合成画像全文 JSON; 与 financial-scaffold 同一公开契约形状)。
    await page.locator('#finance-profile-doc').fill(JSON.stringify(financeProfile(profileId), null, 2))
    await page.getByRole('button', { name: /登记|Register/ }).click({ timeout: 30_000 })
    await expect(page.getByText(/登记成功|Registered/).first()).toBeVisible({ timeout: 30_000 })

    // 列表出现新画像 → 引用到当前项目(状态变更请求经网络真实往返)。
    const select = page.getByLabel(/选择已登记地区财税预设|Select a registered regional profile/)
    await select.selectOption(profileId, { timeout: 30_000 })
    await page.getByRole('button', { name: /引用\/切换|Reference/ }).click({ timeout: 30_000 })
    await expect(page.getByText(/已引用财税预设|Profile .* referenced/).first()).toBeVisible({
      timeout: 30_000,
    })

    // "当前引用"区域展示绑定结果。
    const currentProfile = page.locator('dd').filter({ hasText: profileId }).first()
    await expect(currentProfile).toHaveText(`${profileId} (CN-North)`)
    await page.reload()
    await expect(currentProfile).toHaveText(`${profileId} (CN-North)`)

    // 切换到不同地区，立即展示新地区；不能依赖刷新重新挂载修正旧 boundRegion。
    const secondProfileId = `${profileId}_eu`
    const secondProfile = financeProfile(secondProfileId)
    ;(secondProfile.profile as Record<string, unknown>).region = 'EU'
    await page.locator('#finance-profile-doc').fill(JSON.stringify(secondProfile, null, 2))
    await page.getByRole('button', { name: /登记|Register/ }).click()
    await expect(select).toHaveValue(secondProfileId)
    const bindButton = page.getByRole('button', { name: /引用\/切换|Reference/ })
    await bindButton.click()
    await expect(page.locator('dd').filter({ hasText: secondProfileId }).first()).toHaveText(
      `${secondProfileId} (EU)`,
    )
    await page.reload()
    await expect(page.locator('dd').filter({ hasText: secondProfileId }).first()).toHaveText(
      `${secondProfileId} (EU)`,
    )

    const templateSelect = page.getByLabel(/或选用内置地区财税模板|Or apply a built-in regional template/)
    const applyButton = page.getByRole('button', { name: /实例化并应用|Apply template/ })
    const overridesDoc = page.getByLabel(/覆盖 YAML 文档|Overrides YAML document/)
    const saveButton = page.getByRole('button', { name: /保存覆盖|Save overrides/ })
    const clearButton = page.getByRole('button', { name: /清空覆盖|Clear overrides/ })
    await templateSelect.selectOption('us-commercial-macrs')

    // 延迟真实后端响应（不伪造业务结果），覆盖 POST 及后续 GET 尚未完成的两个阶段。
    let releaseApply!: () => void
    let releaseEffective!: () => void
    let applyArrived!: () => void
    let effectiveArrived!: () => void
    const applyGate = new Promise<void>((resolve) => { releaseApply = resolve })
    const effectiveGate = new Promise<void>((resolve) => { releaseEffective = resolve })
    const applyResponse = new Promise<void>((resolve) => { applyArrived = resolve })
    const effectiveResponse = new Promise<void>((resolve) => { effectiveArrived = resolve })
    const applyUrl = new URL(`/api/projects/${created.id}/finance-profile/from-template`, APP).href
    const effectiveUrl = new URL(`/api/projects/${created.id}/effective-finance`, APP).href
    await page.route(applyUrl, async (route) => {
      const response = await route.fetch()
      expect(response.ok(), await response.text()).toBe(true)
      applyArrived()
      await applyGate
      await route.fulfill({ response })
    })
    await page.route(effectiveUrl, async (route) => {
      const response = await route.fetch()
      expect(response.ok(), await response.text()).toBe(true)
      effectiveArrived()
      await effectiveGate
      await route.fulfill({ response })
    })
    const lockedControls = [select, bindButton, templateSelect, applyButton, overridesDoc, saveButton, clearButton]
    try {
      await applyButton.click()
      await applyResponse
      for (const control of lockedControls) await expect(control).toBeDisabled()
      releaseApply()
      await effectiveResponse
      for (const control of lockedControls) await expect(control).toBeDisabled()
    } finally {
      releaseApply()
      releaseEffective()
    }
    await expect(page.getByText(/已按项目结算币种|Instantiated and bound template/).first()).toBeVisible()
    for (const control of lockedControls) await expect(control).toBeEnabled()
    await expect(page.locator('dd').filter({ hasText: 'tpl.us_commercial_macrs.v2.cny' }).first()).toHaveText(
      'tpl.us_commercial_macrs.v2.cny (US)',
    )
    await page.unroute(applyUrl)
    await page.unroute(effectiveUrl)
    await page.reload()
    await expect(page.locator('dd').filter({ hasText: 'tpl.us_commercial_macrs.v2.cny' }).first()).toHaveText(
      'tpl.us_commercial_macrs.v2.cny (US)',
    )

    await apiCtx.close()
    await context.close()
  })
})
