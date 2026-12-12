// 1.9.0 自包含设备原型、Copy-on-Drop 节点与分层设备库端到端验收（真实 Chromium UI）。

import { test, expect } from '@playwright/test'
import { createSession, uniqueName, strongPassword } from './fixtures'
import { adminToken, createEngineer, createProject, loginToken, requestJson } from './setup/api'
import { APP } from './financial-scaffold'

const CUSTOM_PROTO_YAML = (deviceId: string) => `schema: ies.device-model
schema_version: "1.0.0"
device:
  id: ${deviceId}
  names:
    zh-CN: V190 测试自定义负荷
    en-US: V190 Custom Test Load
  category: load
  tier: specialized
  tags: [e2e, v190]
asset_origin: new
properties:
  rated_power_kw:
    value: 100
    unit: kW
    valid_range:
      minimum: 0
      maximum: 10000
interfaces:
  electricity_in:
    type: in
    carrier: electricity
    unit: kW
    valid_range:
      minimum: 0
      maximum: null
equations:
  variables: {}
  relations:
    - id: fixed_draw
      expression: "electricity_in[t] = rated_power_kw"
`

const MULTI_COL_CSV = [
  '# schema: ies.device-data',
  '# schema_version: 1.0.0',
  '# dataset_id: v190_multi_col',
  '# source_mode: data_repeat',
  '# resolution: 1h',
  '# unit.col_electric_a: kW',
  '# unit.col_electric_b: kW',
  'step,col_electric_a,col_electric_b',
  ...Array.from({ length: 24 }, (_, step) => `${step},${20 + (step % 3) * 5},${40 + (step % 2) * 10}`),
].join('\n') + '\n'

test.describe('1.9.0 自包含设备原型与分层设备库', () => {
  test.setTimeout(180_000)

  test('/custom 静态校验、多维筛选、置顶与二级详情 seed CSV 下载', async ({ browser }) => {
    const username = uniqueName('es-v190-custom')
    const password = strongPassword('V190')
    const apiCtx = await browser.newContext({ baseURL: APP })
    await createEngineer(apiCtx.request, username, password)
    await apiCtx.close()

    const context = await browser.newContext()
    const page = await context.newPage()
    const session = await createSession(page, username, password)

    await page.goto('/custom')
    await expect(page.locator('#ies-custom-yaml')).toBeVisible({ timeout: 15_000 })

    // 1.1 非法 YAML 静态校验（无副作用，提示阻断诊断）
    await page.locator('#ies-custom-yaml').fill('schema: ies.device-model\nschema_version: "1.0.0"\ndevice:\n  id: bad\n')
    await page.getByRole('button', { name: /^(静态校验|Validate)$/ }).first().click()
    await expect(page.locator('.ies-diag, .ies-alert--error, [role="alert"]').first()).toBeVisible({ timeout: 10_000 })

    // 1.2 合法 1.9.0 原型静态校验
    await page.locator('#ies-custom-yaml').fill(CUSTOM_PROTO_YAML('user.0123456789ab.device.custom_check'))
    await page.getByRole('button', { name: /^(静态校验|Validate)$/ }).first().click()
    await expect(page.locator('.ies-alert--success').first()).toBeVisible({ timeout: 10_000 })

    // 1.3 切换至「市场与已安装」使用多维筛选与置顶切换，并导出 .device.zip
    await page.getByRole('tab', { name: /市场与已安装|Market & Installed/i }).click()
    const catSelect = page.getByLabel(/^(分类|Category)$/)
    await expect(catSelect).toBeVisible({ timeout: 10_000 })
    await catSelect.selectOption('generation')
    await page.getByLabel(/^(载能|能源介质|Carrier)$/).selectOption('electricity')
    const pvCard = page.locator('.ies-custom-card[data-artifact-key*="ies.device.pv"]').first()
    await expect(pvCard).toBeVisible({ timeout: 10_000 })

    // 导出 .device.zip 验证真实 200 ZIP 响应
    const zipRespPromise = page.waitForResponse(
      (res) => res.url().includes('/api/ecosystem/device-models/') && res.url().includes('format=zip'),
      { timeout: 15_000 },
    )
    await pvCard.getByRole('button', { name: /导出 \.device\.zip|Export \.device\.zip/i }).click()
    expect((await zipRespPromise).status()).toBe(200)

    // 1.4 置顶偏好切换持久化
    const prefRespPromise = page.waitForResponse(
      (res) => res.request().method() === 'PATCH' && res.url().includes('/preferences'),
      { timeout: 15_000 },
    )
    await pvCard.getByRole('button', { name: /置顶|Pin/i }).first().click()
    expect((await prefRespPromise).status()).toBe(200)

    // 1.5 进入二级详情页（自带初始数据清单 + 下载 seed CSV）
    await pvCard.locator('[data-testid="artifact-detail-link"]').click()
    await expect(page).toHaveURL(/\/custom\/artifacts\/device_model\/ies\.device\.pv/)
    await expect(page.locator('body')).toContainText('ies.device.pv', { timeout: 15_000 })
    await page.getByRole('tab', { name: /技术规格与参数|Specs & Parameters/i }).click()
    const downloadBtn = page.getByRole('button', { name: /下载|Download/i }).first()
    await expect(downloadBtn).toBeVisible({ timeout: 10_000 })
    const seedRespPromise = page.waitForResponse(
      (res) => res.url().includes('/api/ecosystem/device-models/') && res.url().includes('/seed-data/'),
      { timeout: 15_000 },
    )
    await downloadBtn.click()
    expect((await seedRespPromise).status()).toBe(200)

    session.assertNoErrors()
    await context.close()
  })

  test('分层选框与设备库 Copy-on-Drop、多列绑定、高级方程解锁、复制节点、另存入库与卸载独立性', async ({ browser }) => {
    const username = uniqueName('es-v190-model')
    const password = strongPassword('V190')
    const projectName = uniqueName('V190自包含原型工程')
    const customProtoId = `acme.device.${uniqueName('v190unit').toLowerCase().replace(/[^a-z0-9_-]/g, '_').slice(0, 20)}`

    const apiCtx = await browser.newContext({ baseURL: APP })
    await createEngineer(apiCtx.request, username, password)
    const engToken = await loginToken(apiCtx.request, username, password)
    const adminTok = await adminToken(apiCtx.request)
    const project = await createProject(apiCtx.request, engToken, projectName)

    // Admin 导入一个自定义全局原型并安装给该成员（稍后测试卸载不影响已克隆项目节点）
    const extArtifact = await requestJson(apiCtx.request, 'POST', '/api/ecosystem/device-models/import', {
      yaml_text: CUSTOM_PROTO_YAML(customProtoId),
      revision: 1,
      source_origin: 'offline_import',
    }, adminTok)
    await requestJson(apiCtx.request, 'POST', `/api/ecosystem/artifacts/${extArtifact.id}/install`, undefined, engToken)

    // 创建并上传无 # device_id 的多列共用设备数据集
    const dsCreated = await requestJson(apiCtx.request, 'POST', `/api/projects/${project.id}/datasets`, {
      name: 'multi-col-shared-load',
    }, engToken)
    const dsId: number = dsCreated.dataset?.id ?? dsCreated.id
    const uploadRes = await apiCtx.request.post(`${APP}/api/projects/${project.id}/datasets/${dsId}/versions`, {
      headers: { Authorization: `Bearer ${engToken}` },
      multipart: {
        resolution: '1h',
        file: {
          name: 'multi_col_load.csv',
          mimeType: 'text/csv',
          buffer: Buffer.from(MULTI_COL_CSV, 'utf8'),
        },
        meta: JSON.stringify({
          source_category: 'user_upload',
          provenance: { source: 'v190 device_id-free multi-column dataset' },
        }),
      },
    })
    expect(uploadRes.ok()).toBe(true)

    const context = await browser.newContext()
    const page = await context.newPage()
    const session = await createSession(page, username, password)

    await page.goto(`/projects/${project.id}/model`)
    await expect(page.locator('.mp-palette')).toBeVisible({ timeout: 15_000 })

    // 2.1 打开设备库抽屉并按 Copy-on-Drop 克隆内置负荷与外部定制原型
    await page.locator('[data-testid="mp-browse-library"]').click()
    const loadItem = page.locator('[data-testid="drawer-proto-ies.device.electric_load"]')
    await expect(loadItem).toBeVisible({ timeout: 10_000 })
    const cloneLoadPut = page.waitForResponse(
      (res) => res.request().method() === 'PUT' && res.url().endsWith(`/api/projects/${project.id}/draft`),
      { timeout: 15_000 },
    )
    await loadItem.getByRole('button', { name: /克隆到画布|Clone to canvas/i }).click()
    expect((await cloneLoadPut).status()).toBe(200)

    await page.locator('[data-testid="mp-browse-library"]').click()
    const extItem = page.locator(`[data-testid="drawer-proto-${customProtoId}"]`)
    await expect(extItem).toBeVisible({ timeout: 10_000 })
    const cloneExtPut = page.waitForResponse(
      (res) => res.request().method() === 'PUT' && res.url().endsWith(`/api/projects/${project.id}/draft`),
      { timeout: 15_000 },
    )
    await extItem.getByRole('button', { name: /克隆到画布|Clone to canvas/i }).click()
    expect((await cloneExtPut).status()).toBe(200)

    // 2.2 选中电负荷节点 → 三选项卡检查（物理多列绑定、高级解锁、复制节点、另存原型）
    const loadNode = page.locator('.react-flow__node', { hasText: /电负荷|Electric Load/i }).first()
    await expect(loadNode).toBeVisible({ timeout: 10_000 })
    await loadNode.click()

    const predefSlot = page.locator('[data-testid="mp-source-electricity_demand"]')
    await expect(predefSlot).toBeVisible({ timeout: 10_000 })
    await predefSlot.locator('#mp-source-mode-electricity_demand').selectOption('data_repeat')
    await expect(predefSlot.locator('#mp-source-version-electricity_demand option')).not.toHaveCount(1, { timeout: 10_000 })
    const versionOptionVal = await predefSlot.locator('#mp-source-version-electricity_demand option').nth(1).getAttribute('value')
    expect(versionOptionVal).toBeTruthy()
    const bindVerPut = page.waitForResponse(
      (res) => res.request().method() === 'PUT' && res.url().endsWith(`/api/projects/${project.id}/draft`),
      { timeout: 15_000 },
    )
    await predefSlot.locator('#mp-source-version-electricity_demand').selectOption(versionOptionVal!)
    expect((await bindVerPut).status()).toBe(200)

    const colSelect = predefSlot.locator('#mp-source-column-electricity_demand')
    await expect(colSelect).toBeVisible()
    const bindColPut = page.waitForResponse(
      (res) => res.request().method() === 'PUT' && res.url().endsWith(`/api/projects/${project.id}/draft`),
      { timeout: 15_000 },
    )
    await colSelect.selectOption('col_electric_b')
    expect((await bindColPut).status()).toBe(200)

    // 验证后端草稿确已记录 column: 'col_electric_b'
    const draftAfterCol = await requestJson(apiCtx.request, 'GET', `/api/projects/${project.id}`, undefined, engToken)
    const clonedLoad = draftAfterCol.draft.content.model.devices.find(
      (d: any) => d?.source_prototype?.id === 'ies.device.electric_load',
    )
    expect(clonedLoad?.predefined_interfaces?.electricity_demand?.column).toBe('col_electric_b')

    // 2.3 高级选项卡：默认只读锁定，解锁后可编辑并保存方程
    await page.getByRole('tab', { name: /高级|Advanced/i }).click()
    await expect(page.locator('#mp-adv-equations')).toHaveAttribute('readonly', '')
    await page.locator('[data-testid="mp-advanced-unlock"]').click()
    await expect(page.locator('#mp-adv-equations')).not.toHaveAttribute('readonly', '')
    const saveAdvPut = page.waitForResponse(
      (res) => res.request().method() === 'PUT' && res.url().endsWith(`/api/projects/${project.id}/draft`),
      { timeout: 15_000 },
    )
    await page.getByRole('button', { name: /保存端口与方程|Save Ports & Equations/i }).click()
    expect((await saveAdvPut).status()).toBe(200)

    // 2.4 复制节点
    const dupPut = page.waitForResponse(
      (res) => res.request().method() === 'PUT' && res.url().endsWith(`/api/projects/${project.id}/draft`),
      { timeout: 15_000 },
    )
    await page.locator('[data-testid="mp-duplicate-device"]').click()
    expect((await dupPut).status()).toBe(200)
    const draftAfterDup = await requestJson(apiCtx.request, 'GET', `/api/projects/${project.id}`, undefined, engToken)
    expect(draftAfterDup.draft.content.model.devices.length).toBe(3)

    // 2.5 显式另存为个人原型 (user.<ns>.device.<slug>)
    await page.locator('[data-testid="mp-save-to-library"]').click()
    const slug = `v190_load_${Date.now().toString(36)}`
    await page.locator('#mp-save-lib-slug').fill(slug)
    const saveLibPost = page.waitForResponse(
      (res) => res.request().method() === 'POST' && res.url().includes(`/api/projects/${project.id}/devices/`) && res.url().endsWith('/save-to-library'),
      { timeout: 15_000 },
    )
    await page.getByRole('dialog').getByRole('button', { name: /另存为我的原型|Save to Library/i }).click()
    expect((await saveLibPost).status()).toBe(201)

    // 2.6 卸载全局外部原型后，重新加载工程画布节点依然完好可用（Zero Global Lock-in）
    await requestJson(apiCtx.request, 'POST', `/api/ecosystem/artifacts/${extArtifact.id}/uninstall`, undefined, engToken)
    await page.reload({ waitUntil: 'networkidle' })
    await expect(page.locator('.react-flow__node')).toHaveCount(3, { timeout: 15_000 })

    session.assertNoErrors()
    await context.close()
    await apiCtx.close()
  })
})
