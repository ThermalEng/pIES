// 1.5.0-S1 真浏览器验收：SettingsPage 多命名 MCP 凭证签发、一次性明文展示、
// 实际经 /api/mcp 握手与发现、双向 REST 隔离、刷新不复现明文及立即撤销。

import { test, expect } from '@playwright/test'
import type { BrowserContext, Page } from '@playwright/test'
import { createSession, strongPassword, uniqueName } from './fixtures'
import { createEngineer } from './setup/api'

test.describe('1.5.0-S1 MCP 专用凭证管理与协议隔离', () => {
  test('在系统设置签发 MCP 凭证、完成 MCP 握手发现并撤销失效', async ({ browser }) => {
    const appUrl = process.env.E2E_APP_URL ?? 'http://web:80'
    const username = uniqueName('mcp-eng')
    const password = strongPassword('Mcp150')

    const apiCtx = await browser.newContext({ baseURL: appUrl })
    await createEngineer(apiCtx.request, username, password)
    await apiCtx.close()

    const context: BrowserContext = await browser.newContext({ baseURL: appUrl })
    const page: Page = await context.newPage()
    const session = await createSession(page, username, password)

    // 1. 进入系统设置页
    await page.getByRole('navigation', { name: /项目列表|Projects/i }).getByText(/系统设置|Settings/i).click()
    await expect(page).toHaveURL(/\/settings$/)

    // 2. 签发一个记录了计算授权标记的命名凭证
    await page.getByLabel(/凭证名称|Credential name/i).fill('Cursor S1')
    await page.getByLabel(/有效期|Expiration/i).selectOption('30')
    await page.getByLabel(/记录计算与方案选定授权标记|Record compute & scheme selection opt-in/i).check()
    await page.getByRole('button', { name: /生成 MCP 凭证|Create MCP credential/i }).click()

    const plaintextEl = page.getByTestId('mcp-plaintext-token')
    await expect(plaintextEl).toBeVisible({ timeout: 10_000 })
    const plaintextToken = (await plaintextEl.textContent())?.trim() ?? ''
    expect(plaintextToken.startsWith('pies_mcp_')).toBeTruthy()

    const snippetEl = page.getByTestId('mcp-config-snippet')
    await expect(snippetEl).toBeVisible()
    const snippetJson = JSON.parse((await snippetEl.textContent()) ?? '{}')
    expect(snippetJson.mcpServers?.pies?.url).toMatch(/\/api\/mcp$/)
    expect(snippetJson.mcpServers?.pies?.headers?.Authorization).toBe(`Bearer ${plaintextToken}`)

    // 3. 持新签发的 MCP 凭证直接向 /api/mcp 发起 Streamable HTTP 握手与只读发现
    const initResp = await page.request.post(`${appUrl}/api/mcp`, {
      headers: { Authorization: `Bearer ${plaintextToken}` },
      data: {
        jsonrpc: '2.0',
        id: 1,
        method: 'initialize',
        params: {
          protocolVersion: '2025-03-26',
          capabilities: {},
          clientInfo: { name: 'e2e-mcp', version: '1.0.0' },
        },
      },
    })
    expect(initResp.status()).toBe(200)
    const initBody = await initResp.json()
    expect(initBody.result.serverInfo.name).toBe('pIES')

    const notifResp = await page.request.post(`${appUrl}/api/mcp`, {
      headers: { Authorization: `Bearer ${plaintextToken}` },
      data: { jsonrpc: '2.0', method: 'notifications/initialized' },
    })
    expect(notifResp.status()).toBe(202)

    const semResp = await page.request.post(`${appUrl}/api/mcp`, {
      headers: { Authorization: `Bearer ${plaintextToken}` },
      data: {
        jsonrpc: '2.0',
        id: 2,
        method: 'tools/call',
        params: { name: 'get_platform_semantics', arguments: { domain: 'evaluation' } },
      },
    })
    expect(semResp.status()).toBe(200)
    const semBody = await semResp.json()
    expect(semBody.result.isError).toBe(false)

    // 4. 双向隔离验证：MCP 凭证不能调用常规 REST（/api/projects 返回 401）
    const restCtx = await browser.newContext({ baseURL: appUrl })
    const restDenied = await restCtx.request.get(`${appUrl}/api/projects`, {
      headers: { Authorization: `Bearer ${plaintextToken}` },
    })
    expect(restDenied.status()).toBe(401)
    await restCtx.close()

    // 5. 刷新页面后，一次性明文消失，列表保留名称、前缀与授权徽标
    await page.reload()
    await expect(page.getByTestId('mcp-plaintext-token')).toHaveCount(0)
    const itemRow = page.locator('.ies-mcp-item', { hasText: 'Cursor S1' })
    await expect(itemRow).toBeVisible({ timeout: 10_000 })
    await expect(itemRow.getByText(/已记录计算授权|Compute opt-in recorded/i)).toBeVisible()

    // 6. 撤销凭证后状态立即切换为已撤销，且 /api/mcp 立即返回 401
    await itemRow.getByRole('button', { name: /撤销|Revoke/i }).click()
    await expect(itemRow.getByText(/已撤销|Revoked/i)).toBeVisible({ timeout: 10_000 })

    const afterRevoke = await page.request.post(`${appUrl}/api/mcp`, {
      headers: { Authorization: `Bearer ${plaintextToken}` },
      data: { jsonrpc: '2.0', id: 3, method: 'ping' },
    })
    expect(afterRevoke.status()).toBe(401)

    session.assertNoErrors()
    await context.close()
  })
})
