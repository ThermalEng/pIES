/**
 * 系统版本检测与一键自动升级 GUI 真浏览器验收（Docker Playwright Chromium）。
 *
 * 覆盖：
 * 1. 管理员真实访问 /settings 展示「系统版本与更新」面板（无未处理错误），普通工程师不可见且直调 API 403；
 * 2. 检测到新版本时管理员顶栏显示非阻断更新告警条、点击跳转 /settings#system-update、点击「忽略此版本」写入 localStorage 且刷新后保持隐藏；
 * 3. 设置页一键升级二次确认、分阶段进度条、重启窗口 502 容忍自动重连、以及升级成功后展示备份路径与一键刷新按钮。
 */

import { test, expect } from '@playwright/test'
import { createSession, uniqueName, strongPassword } from './fixtures'
import { createEngineer, loginToken } from './setup/api'
import { APP_URL as APP } from './fixtures/env'

const ADMIN_PASSWORD = process.env.E2E_ADMIN_PASSWORD ?? 'Pies-Admin-2026!'

const MOCK_UPDATE_AVAILABLE = {
  current_version: '2.0.0',
  latest_version: '2.9.0',
  latest_tag: 'v2.9.0',
  update_available: true,
  release_created_at: '2026-12-24T05:00:00Z',
  changelog_url: 'https://gitee.com/ThermalEng/pIES/releases/tag/v2.9.0',
  mirror: 'cn',
  image_prefix: 'ccr.ccs.tencentyun.com/pies',
  infra_prefix: 'ccr.ccs.tencentyun.com/pies/',
  available_registries: [
    {
      id: 'tcr',
      region: 'cn',
      label_zh: '腾讯云 TCR（中国大陆主源）',
      label_en: 'Tencent Cloud TCR (China Primary)',
      image_prefix: 'ccr.ccs.tencentyun.com/pies',
      infra_prefix: 'ccr.ccs.tencentyun.com/pies/',
    },
    {
      id: 'ghcr',
      region: 'global',
      label_zh: 'GitHub GHCR（国际主源）',
      label_en: 'GitHub GHCR (Global Primary)',
      image_prefix: 'ghcr.io/thermaleng',
      infra_prefix: '',
    },
  ],
  deployment_mode: 'image',
  auto_upgrade_enabled: true,
  can_auto_upgrade: true,
  compose_schema_compatible: true,
  local_compose_schema: 1,
  target_compose_schema: 1,
  min_upgrade_from: '2.0.0',
  min_upgrade_satisfied: true,
  active_tasks_count: 0,
  registry_reachable: true,
  registry_error: null,
  checked_at: '2026-12-24T06:00:00Z',
  upgrade_job: { status: 'idle', logs: [] },
}

test.describe('系统版本检测与一键自动升级', () => {
  test('管理员可见面板与真实接口正常响应；普通成员无入口且 API 403', async ({ browser }) => {
    // 1. 管理员真实请求 /settings，面板正常渲染且无未处理报错
    const adminCtx = await browser.newContext()
    const adminPage = await adminCtx.newPage()
    const adminSession = await createSession(adminPage, 'admin', ADMIN_PASSWORD)
    await adminPage.goto('/settings')
    const panel = adminPage.locator('#system-update')
    await expect(panel).toBeVisible({ timeout: 20_000 })
    await expect(panel.getByText(/系统版本与更新|System Version & Updates/i)).toBeVisible()
    await expect(panel.getByRole('button', { name: /检查更新|Check for Updates/i })).toBeVisible()
    adminSession.assertNoErrors()
    await adminCtx.close()

    // 2. 普通成员不显示顶栏更新告警条、设置页无 #system-update 面板、直调 API 返回 403
    const userName = uniqueName('sys-upd-eng')
    const password = strongPassword('Init')
    const apiCtx = await browser.newContext({ baseURL: APP })
    await createEngineer(apiCtx.request, userName, password)

    const engCtx = await browser.newContext()
    const engPage = await engCtx.newPage()
    const engSession = await createSession(engPage, userName, password)
    await expect(engPage.getByTestId('system-update-banner')).toHaveCount(0)
    await engPage.goto('/settings')
    await expect(engPage.getByLabel(/当前密码|Current password/i)).toBeVisible()
    await expect(engPage.locator('#system-update')).toHaveCount(0)
    engSession.assertNoErrors()
    await engCtx.close()

    const engToken = await loginToken(apiCtx.request, userName, password)
    const statusRes = await apiCtx.request.get(`${APP}/api/admin/system/update-status`, {
      headers: { Authorization: `Bearer ${engToken}` },
    })
    expect(statusRes.status()).toBe(403)
    const upgradeRes = await apiCtx.request.post(`${APP}/api/admin/system/upgrade`, {
      headers: { Authorization: `Bearer ${engToken}` },
      data: { target_tag: 'v2.9.0' },
    })
    expect(upgradeRes.status()).toBe(403)
    await apiCtx.close()
  })

  test('管理员顶栏新版本告警条跳转 #system-update 与 localStorage 忽略此版本', async ({ browser }) => {
    const ctx = await browser.newContext()
    const page = await ctx.newPage()
    await page.route('**/api/admin/system/update-status*', (route) =>
      route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify(MOCK_UPDATE_AVAILABLE),
      }),
    )

    const session = await createSession(page, 'admin', ADMIN_PASSWORD)
    const banner = page.getByTestId('system-update-banner')
    await expect(banner).toBeVisible({ timeout: 20_000 })
    await expect(banner).toContainText('v2.9.0')

    // 点击「前往设置更新」跳转到 /settings#system-update，且在 /settings 页自动隐藏顶栏告警条
    await banner.getByRole('button', { name: /前往设置更新|Open Update Settings/i }).click()
    await expect(page).toHaveURL(/\/settings#system-update$/)
    await expect(banner).toBeHidden()
    const panel = page.locator('#system-update')
    await expect(panel).toBeVisible()
    await expect(panel).toContainText('发现新版本 v2.9.0')
    await expect(panel.getByRole('button', { name: /一键升级到 v2\.9\.0/ })).toBeVisible()

    // 返回首页点击「忽略此版本」，验证写入 localStorage 且刷新后不再出现
    await page.goto('/')
    await expect(banner).toBeVisible()
    await banner.getByRole('button', { name: /忽略此版本|Dismiss/i }).click()
    await expect(banner).toBeHidden()
    const dismissed = await page.evaluate(() => window.localStorage.getItem('pies.dismissed_update_tag'))
    expect(dismissed).toBe('v2.9.0')

    await page.reload()
    await expect(page.getByRole('navigation')).toBeVisible()
    await expect(banner).toHaveCount(0)
    session.assertNoErrors()
    await ctx.close()
  })

  test('一键升级二次确认、502 重启窗口自动重连容忍与完成后刷新引导', async ({ browser }) => {
    const ctx = await browser.newContext()
    const page = await ctx.newPage()

    let upgradePostPayload: Record<string, unknown> | null = null
    let pollCount = 0

    await page.route('**/api/admin/system/update-status*', (route) =>
      route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify(MOCK_UPDATE_AVAILABLE),
      }),
    )

    await page.route('**/api/admin/system/upgrade', async (route) => {
      const req = route.request()
      if (req.method() === 'POST') {
        upgradePostPayload = req.postDataJSON() as Record<string, unknown>
        return route.fulfill({
          status: 202,
          contentType: 'application/json',
          body: JSON.stringify({
            job_id: 'upg-e2e-01',
            status: 'pulling',
            target_tag: 'v2.9.0',
            pinned_tag: 'v2.9.0',
            image_prefix: 'ccr.ccs.tencentyun.com/pies',
            infra_prefix: 'ccr.ccs.tencentyun.com/pies/',
            from_version: '2.0.0',
            logs: ['[2026-12-24T06:00:00Z] 开始预拉取目标版本镜像'],
          }),
        })
      }

      pollCount += 1
      if (pollCount === 1) {
        // 模拟容器栈重启窗口 nginx 502 Bad Gateway
        return route.fulfill({
          status: 502,
          contentType: 'text/html',
          body: '<html><body>502 Bad Gateway</body></html>',
        })
      }
      return route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          job_id: 'upg-e2e-01',
          status: 'succeeded',
          target_tag: 'v2.9.0',
          pinned_tag: 'v2.9.0',
          backup_path: '/opt/pies/backups/pre-upgrade-20261224T060000Z-2.0.0.tar.gz',
          logs: [
            '[2026-12-24T06:00:00Z] 开始预拉取目标版本镜像',
            '[2026-12-24T06:00:25Z] 升级验证通过！当前版本已切换至 v2.9.0',
          ],
        }),
      })
    })

    const session = await createSession(page, 'admin', ADMIN_PASSWORD)
    await page.goto('/settings#system-update')
    const panel = page.locator('#system-update')
    await expect(panel.getByRole('button', { name: /一键升级到 v2\.9\.0/ })).toBeVisible({ timeout: 20_000 })

    // 二次确认交互
    await panel.getByRole('button', { name: /一键升级到 v2\.9\.0/ }).click()
    await expect(panel.getByText(/确认升级到 v2\.9\.0/)).toBeVisible()
    await panel.getByRole('button', { name: /确认开始升级|Confirm Upgrade/i }).click()

    // 验证 POST 载荷与阶段进度条
    await expect(panel.getByText(/1\. 预拉取镜像/)).toBeVisible()
    await expect(panel.getByText(/4\. 就绪验收/)).toBeVisible()
    expect(upgradePostPayload).toEqual({
      target_tag: 'v2.9.0',
      image_prefix: 'ccr.ccs.tencentyun.com/pies',
      infra_prefix: 'ccr.ccs.tencentyun.com/pies/',
    })

    // 第一次轮询遇到 502：页面不得登出或报错中断，展示自动重连提示
    await expect(panel.getByText(/正在切换容器并重启服务，自动重连中/)).toBeVisible({ timeout: 10_000 })
    await expect(page).toHaveURL(/\/settings#system-update$/)

    // 下一次轮询恢复 200 succeeded：展示成功提示、备份路径、日志与刷新按钮
    await expect(panel.getByText(/系统已成功升级至 v2\.9\.0/)).toBeVisible({ timeout: 15_000 })
    await expect(panel).toContainText('pre-upgrade-20261224T060000Z-2.0.0.tar.gz')
    await expect(panel.getByRole('button', { name: /立即刷新页面加载新版本|Reload Page/i })).toBeVisible()

    // 预期仅有 1 次模拟的 502 重启窗口响应，无其他任何错误
    session.assertNoErrors([{ method: 'GET', path: '/api/admin/system/upgrade', status: 502, times: 1 }])
    await ctx.close()
  })
})
