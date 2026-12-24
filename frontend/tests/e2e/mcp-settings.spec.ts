// 1.5.0-S1/S2 真浏览器验收：SettingsPage 多命名 MCP 凭证签发、一次性明文展示、
// 默认凭证建模与纯载荷 CSV 上传（含 conversion_note 在 DataPage 展示）及拒算门禁、
// 授权凭证徽标、双向 REST 隔离、刷新不复现明文及立即撤销。

import { test, expect } from '@playwright/test'
import type { BrowserContext, Page } from '@playwright/test'
import { createSession, strongPassword, uniqueName } from './fixtures'
import { createEngineer } from './setup/api'

test.describe('1.5.0 MCP 专用凭证管理、协议隔离与数据转换说明闭环', () => {
  test('签发默认与计算授权凭证、经 MCP 创建项目上传数据并在 DataPage 验证 conversion_note 后撤销', async ({ browser }) => {
    const appUrl = process.env.E2E_APP_URL ?? 'http://web:80'
    const username = uniqueName('mcp-eng')
    const password = strongPassword('Mcp150')

    const apiCtx = await browser.newContext({ baseURL: appUrl })
    await createEngineer(apiCtx.request, username, password)
    await apiCtx.close()

    const context: BrowserContext = await browser.newContext({ baseURL: appUrl })
    const page: Page = await context.newPage()
    const session = await createSession(page, username, password)

    // 1. 进入系统设置页并验证官方 Skill 包下载入口与静态分发包
    await page.getByRole('navigation', { name: /项目工作台|Project Workspace/i }).getByText(/系统设置|Settings/i).click()
    await expect(page).toHaveURL(/\/settings$/)

    const settingsSkillLink = page.getByTestId('mcp-skill-download')
    await expect(settingsSkillLink).toBeVisible({ timeout: 10_000 })
    await expect(settingsSkillLink).toHaveAttribute('href', '/skills/pies-mcp-workflow.zip')

    const skillZipResp = await page.request.get(`${appUrl}/skills/pies-mcp-workflow.zip`)
    expect(skillZipResp.status()).toBe(200)
    const skillZipBuf = await skillZipResp.body()
    expect(skillZipBuf.length).toBeGreaterThan(200)
    expect(skillZipBuf.readUInt32LE(0)).toBe(0x04034b50)
    expect(skillZipBuf.toString('latin1')).toContain('pies-mcp-workflow/SKILL.md')

    // 2. 先签发一个默认凭证（不勾选计算授权）
    await page.getByLabel(/凭证名称|Credential name/i).fill('Cursor Default')
    await page.getByLabel(/有效期|Expiration/i).selectOption('30')
    await page.getByRole('button', { name: /生成 MCP 凭证|Create MCP credential/i }).click()

    const plaintextEl = page.getByTestId('mcp-plaintext-token')
    await expect(plaintextEl).toBeVisible({ timeout: 10_000 })
    const defaultToken = (await plaintextEl.textContent())?.trim() ?? ''
    expect(defaultToken.startsWith('pies_mcp_')).toBeTruthy()

    const snippetEl = page.getByTestId('mcp-config-snippet')
    await expect(snippetEl).toBeVisible()
    const snippetJson = JSON.parse((await snippetEl.textContent()) ?? '{}')
    expect(snippetJson.mcpServers?.pies?.url).toMatch(/\/api\/mcp$/)
    expect(snippetJson.mcpServers?.pies?.headers?.Authorization).toBe(`Bearer ${defaultToken}`)

    // 3. 持默认凭证完成 Streamable HTTP 握手、创建项目并纯载荷上传带 conversion_note 的价格 CSV
    const initResp = await page.request.post(`${appUrl}/api/mcp`, {
      headers: { Authorization: `Bearer ${defaultToken}` },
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
      headers: { Authorization: `Bearer ${defaultToken}` },
      data: { jsonrpc: '2.0', method: 'notifications/initialized' },
    })
    expect(notifResp.status()).toBe(202)

    const projectName = uniqueName('MCP-S2-Proj')
    const createProjResp = await page.request.post(`${appUrl}/api/mcp`, {
      headers: { Authorization: `Bearer ${defaultToken}` },
      data: {
        jsonrpc: '2.0',
        id: 2,
        method: 'tools/call',
        params: {
          name: 'create_project',
          arguments: {
            name: projectName,
            currency: 'CNY',
            baseline_resolution: '1h',
            baseline_start_year: 2026,
            baseline_operation_years: 1,
            baseline_scenario_mode: 'single',
          },
        },
      },
    })
    expect(createProjResp.status()).toBe(200)
    const createdProj = JSON.parse((await createProjResp.json()).result.content[0].text)
    const projectId = createdProj.project.id as number

    const createDsResp = await page.request.post(`${appUrl}/api/mcp`, {
      headers: { Authorization: `Bearer ${defaultToken}` },
      data: {
        jsonrpc: '2.0',
        id: 3,
        method: 'tools/call',
        params: {
          name: 'create_dataset',
          arguments: { project_id: projectId, name: 'TOU Price MCP' },
        },
      },
    })
    expect(createDsResp.status()).toBe(200)
    const createdDs = JSON.parse((await createDsResp.json()).result.content[0].text)
    const datasetId = createdDs.dataset.id as number

    const conversionNote = '=SUM(A1:A2) Cleaned from Sheet1 (CNY/kWh)'
    const priceRows = Array.from({ length: 24 }, (_, idx) => `${idx},${idx === 0 ? '-0.05' : '0.65'}`).join('\n')
    const priceCsv = `# schema: ies.device-data\n# schema_version: 1.0.0\n# dataset_id: tou_price_mcp\n# source_mode: data_raw\n# resolution: 1h\n# unit.price: CNY/kWh\nstep,price\n${priceRows}\n`
    const uploadResp = await page.request.post(`${appUrl}/api/mcp`, {
      headers: { Authorization: `Bearer ${defaultToken}` },
      data: {
        jsonrpc: '2.0',
        id: 4,
        method: 'tools/call',
        params: {
          name: 'upload_dataset_version',
          arguments: {
            project_id: projectId,
            dataset_id: datasetId,
            resolution: '1h',
            csv_text: priceCsv,
            conversion_note: conversionNote,
          },
        },
      },
    })
    expect(uploadResp.status()).toBe(200)
    const uploadResult = (await uploadResp.json()).result
    expect(uploadResult.isError).toBe(false)

    // 4. 默认凭证调用受控计算提交工具必须被服务端拒绝（PERM-DENIED-001）
    const deniedSubmitResp = await page.request.post(`${appUrl}/api/mcp`, {
      headers: { Authorization: `Bearer ${defaultToken}` },
      data: {
        jsonrpc: '2.0',
        id: 5,
        method: 'tools/call',
        params: {
          name: 'submit_task',
          arguments: {
            project_id: projectId,
            task_type: 'calc',
            config: { config_revision: 1 },
            evaluation: {
              evaluation_years: 1,
              construction_period: 0,
              operation_years: 1,
              discount_rate: 0.08,
              construction_payments: [{ t: 0, ratio: 1 }],
            },
          },
        },
      },
    })
    expect(deniedSubmitResp.status()).toBe(200)
    const deniedBody = (await deniedSubmitResp.json()).result
    expect(deniedBody.isError).toBe(true)
    const deniedErr = JSON.parse(deniedBody.content[0].text)
    expect(deniedErr.error.code).toBe('PERM-DENIED-001')

    // 5. 双向隔离验证：MCP 凭证不能调用常规 REST（/api/projects 返回 401）
    const restCtx = await browser.newContext({ baseURL: appUrl })
    const restDenied = await restCtx.request.get(`${appUrl}/api/projects`, {
      headers: { Authorization: `Bearer ${defaultToken}` },
    })
    expect(restDenied.status()).toBe(401)
    await restCtx.close()

    // 6. 在浏览器打开该项目的 DataPage，验证 MCP 上传的 conversion_note 完整原样展示
    await page.goto(`/projects/${projectId}/data`)
    await expect(page.getByText('TOU Price MCP')).toBeVisible({ timeout: 10_000 })
    await page.getByText('TOU Price MCP').click()
    await expect(page.getByText(conversionNote)).toBeVisible({ timeout: 10_000 })

    // 7. 返回系统设置页，签发一个开启计算授权的凭证，刷新后确认明文消失且徽标保留，最后撤销
    await page.goto('/settings')
    await page.getByLabel(/凭证名称|Credential name/i).fill('Cursor Compute')
    await page.getByLabel(/有效期|Expiration/i).selectOption('30')
    await page.getByLabel(/允许提交计算任务与选定结果方案|Allow compute task submission & scheme selection/i).check()
    await page.getByRole('button', { name: /生成 MCP 凭证|Create MCP credential/i }).click()
    await expect(page.getByTestId('mcp-plaintext-token')).toBeVisible({ timeout: 10_000 })

    await page.reload()
    await expect(page.getByTestId('mcp-plaintext-token')).toHaveCount(0)
    const computeRow = page.locator('.ies-mcp-item', { hasText: 'Cursor Compute' })
    await expect(computeRow).toBeVisible({ timeout: 10_000 })
    await expect(computeRow.getByText(/含计算与方案选定授权|Compute & selection enabled/i)).toBeVisible()

    const defaultRow = page.locator('.ies-mcp-item', { hasText: 'Cursor Default' })
    await expect(defaultRow).toBeVisible()
    await defaultRow.getByRole('button', { name: /撤销|Revoke/i }).click()
    await expect(defaultRow.getByText(/已撤销|Revoked/i)).toBeVisible({ timeout: 10_000 })

    const afterRevoke = await page.request.post(`${appUrl}/api/mcp`, {
      headers: { Authorization: `Bearer ${defaultToken}` },
      data: { jsonrpc: '2.0', id: 6, method: 'ping' },
    })
    expect(afterRevoke.status()).toBe(401)

    // 8. 校验帮助中心侧栏官方 Skill 下载入口与 2.0.0 产品版本
    await page.goto('/help')
    const helpSkillLink = page.getByTestId('help-skill-download')
    await expect(helpSkillLink).toBeVisible({ timeout: 10_000 })
    await expect(helpSkillLink).toHaveAttribute('href', '/skills/pies-mcp-workflow.zip')
    const helpManifestResp = await page.request.get(`${appUrl}/help/manifest.json`)
    expect(helpManifestResp.status()).toBe(200)
    const helpManifest = await helpManifestResp.json()
    expect(helpManifest.appVersion).toBe('2.0.0')

    session.assertNoErrors()
    await context.close()
  })
})
