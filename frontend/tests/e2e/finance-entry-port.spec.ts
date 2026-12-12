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
    const session = await createSession(page, username, password)

    await page.getByText(projectName).click({ timeout: 30_000 })
    await expect(page).toHaveURL(new RegExp(`/projects/${created.id}$`))
    await page.goto(`${APP.replace(/\/$/, '')}/projects/${created.id}/finance`)
    await expect(page.locator('#finance-profile-select')).toBeVisible({ timeout: 30_000 })

    // 登记(合成画像全文 JSON; 与 financial-scaffold 同一公开契约形状)。
    await page.locator('#finance-profile-doc').fill(JSON.stringify(financeProfile(profileId), null, 2))
    await page.getByRole('button', { name: /登记|Register/ }).click({ timeout: 30_000 })
    await expect(page.getByText(/登记成功|Registered/).first()).toBeVisible({ timeout: 30_000 })

    // 列表出现新画像 → 引用到当前项目(状态变更请求经网络真实往返)。
    const select = page.locator('#finance-profile-select')
    await select.selectOption(profileId, { timeout: 30_000 })
    await page.getByRole('button', { name: /引用\/切换|Reference/ }).click({ timeout: 30_000 })
    await expect(page.getByText(/已引用财税预设|Profile .* referenced/).first()).toBeVisible({
      timeout: 30_000,
    })

    // "当前引用"区域展示绑定结果。
    await expect(page.locator('dd').filter({ hasText: profileId }).first()).toBeVisible({
      timeout: 15_000,
    })

    await apiCtx.close()
    await context.close()
  })
})
