// 1.9.0 自包含设备原型、Copy-on-Drop 节点与分层设备库端到端验收（真实 Chromium UI）。

import { test, expect } from '@playwright/test'
import { createSession, uniqueName, strongPassword } from './fixtures'
import { adminToken, createEngineer, createProject, loginToken, requestJson } from './setup/api'
import { APP_URL as APP } from './fixtures/env'

function crc32(buf: Buffer): number {
  let crc = 0xffffffff
  for (let i = 0; i < buf.length; i += 1) {
    crc ^= buf[i]!
    for (let bit = 0; bit < 8; bit += 1) {
      crc = (crc >>> 1) ^ (crc & 1 ? 0xedb88320 : 0)
    }
  }
  return (crc ^ 0xffffffff) >>> 0
}

function buildStoredZip(files: Array<{ name: string; content: string | Buffer }>): Buffer {
  const localParts: Buffer[] = []
  const centralParts: Buffer[] = []
  let offset = 0
  for (const f of files) {
    const nameBuf = Buffer.from(f.name, 'utf8')
    const dataBuf = Buffer.isBuffer(f.content) ? f.content : Buffer.from(f.content, 'utf8')
    const crc = crc32(dataBuf)

    const local = Buffer.alloc(30 + nameBuf.length)
    local.writeUInt32LE(0x04034b50, 0)
    local.writeUInt16LE(20, 4)
    local.writeUInt16LE(0, 6)
    local.writeUInt16LE(0, 8)
    local.writeUInt16LE(0, 10)
    local.writeUInt16LE(0, 12)
    local.writeUInt32LE(crc, 14)
    local.writeUInt32LE(dataBuf.length, 18)
    local.writeUInt32LE(dataBuf.length, 22)
    local.writeUInt16LE(nameBuf.length, 26)
    local.writeUInt16LE(0, 28)
    nameBuf.copy(local, 30)
    localParts.push(local, dataBuf)

    const central = Buffer.alloc(46 + nameBuf.length)
    central.writeUInt32LE(0x02014b50, 0)
    central.writeUInt16LE(20, 4)
    central.writeUInt16LE(20, 6)
    central.writeUInt16LE(0, 8)
    central.writeUInt16LE(0, 10)
    central.writeUInt16LE(0, 12)
    central.writeUInt16LE(0, 14)
    central.writeUInt32LE(crc, 16)
    central.writeUInt32LE(dataBuf.length, 20)
    central.writeUInt32LE(dataBuf.length, 24)
    central.writeUInt16LE(nameBuf.length, 28)
    central.writeUInt16LE(0, 30)
    central.writeUInt16LE(0, 32)
    central.writeUInt16LE(0, 34)
    central.writeUInt16LE(0, 36)
    central.writeUInt32LE(0, 38)
    central.writeUInt32LE(offset, 42)
    nameBuf.copy(central, 46)
    centralParts.push(central)

    offset += local.length + dataBuf.length
  }
  const cdBuf = Buffer.concat(centralParts)
  const eocd = Buffer.alloc(22)
  eocd.writeUInt32LE(0x06054b50, 0)
  eocd.writeUInt16LE(0, 4)
  eocd.writeUInt16LE(0, 6)
  eocd.writeUInt16LE(files.length, 8)
  eocd.writeUInt16LE(files.length, 10)
  eocd.writeUInt32LE(cdBuf.length, 12)
  eocd.writeUInt32LE(offset, 16)
  eocd.writeUInt16LE(0, 20)
  return Buffer.concat([...localParts, cdBuf, eocd])
}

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

const SINGLE_COL_CSV = [
  '# schema: ies.device-data',
  '# schema_version: 1.0.0',
  '# dataset_id: v190_single_col_a',
  '# source_mode: data_repeat',
  '# resolution: 1h',
  '# unit.col_electric_a: kW',
  'step,col_electric_a',
  ...Array.from({ length: 24 }, (_, step) => `${step},${25 + (step % 4) * 5}`),
].join('\n') + '\n'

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
    // P2 #5 & SHA cleanup: no unused expected_sha256 field; blank revision .device.zip preserves manifest revision r3
    await expect(page.locator('#ies-eco-import-sha')).toHaveCount(0)
    const zipProtoId = `acme.device.zip_rev3_${Date.now().toString(36)}`
    const zipBuffer = buildStoredZip([
      {
        name: 'meta.yaml',
        content: [
          'schema: ies.market-artifact-meta',
          'schema_version: 1.0.0',
          `id: ${zipProtoId}`,
          'kind: device_model',
          'revision: 3',
        ].join('\n'),
      },
      {
        name: `${zipProtoId}.device.yaml`,
        content: CUSTOM_PROTO_YAML(zipProtoId),
      },
    ])
    await page.locator('#ies-eco-import-file').setInputFiles({
      name: `${zipProtoId}.device.zip`,
      mimeType: 'application/zip',
      buffer: zipBuffer,
    })
    await expect(page.locator('#ies-eco-import-rev')).toHaveValue('')
    const importZipRespPromise = page.waitForResponse(
      (res) => res.request().method() === 'POST' && res.url().includes('/api/ecosystem/device-models/import-package'),
      { timeout: 15_000 },
    )
    await page.getByRole('button', { name: /导入设备|Import device/i }).last().click()
    const importZipResp = await importZipRespPromise
    expect(importZipResp.status()).toBe(201)
    const importedZipArtifact = await importZipResp.json()
    expect(String(importedZipArtifact.version)).toBe('3')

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

    // 先上传单列数据集 single-col-load-a (col_electric_a)，再上传多列共用数据集 multi-col-shared-load (col_electric_a, col_electric_b)
    const dsSingleCreated = await requestJson(apiCtx.request, 'POST', `/api/projects/${project.id}/datasets`, {
      name: 'single-col-load-a',
    }, engToken)
    const dsSingleId: number = dsSingleCreated.dataset?.id ?? dsSingleCreated.id
    const uploadSingleRes = await apiCtx.request.post(`${APP}/api/projects/${project.id}/datasets/${dsSingleId}/versions`, {
      headers: { Authorization: `Bearer ${engToken}` },
      multipart: {
        resolution: '1h',
        file: {
          name: 'single_col_a.csv',
          mimeType: 'text/csv',
          buffer: Buffer.from(SINGLE_COL_CSV, 'utf8'),
        },
        meta: JSON.stringify({
          source_category: 'user_upload',
          provenance: { source: 'v190 single-column dataset a' },
        }),
      },
    })
    expect(uploadSingleRes.ok()).toBe(true)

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

    // 为后续复制节点留出位置，卸载并重新打开后仍能直接点选外部原型。
    const externalNode = page.locator('.react-flow__node', { hasText: 'V190 测试自定义负荷' })
    await externalNode.hover()
    const box = (await externalNode.boundingBox())!
    await page.mouse.down()
    await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2 + 180, { steps: 12 })
    await page.mouse.up()

    // 2.2 选中电负荷节点 → 三选项卡检查（物理多列绑定、高级解锁、复制节点、另存原型）
    const loadNode = page.locator('.react-flow__node', { hasText: /电负荷|Electric Load/i }).first()
    await expect(loadNode).toBeVisible({ timeout: 10_000 })
    await loadNode.click()

    const predefSlot = page.locator('[data-testid="mp-source-electricity_demand"]')
    await expect(predefSlot).toBeVisible({ timeout: 10_000 })
    await predefSlot.locator('#mp-source-mode-electricity_demand').selectOption('data_repeat')
    await expect(predefSlot.locator('#mp-source-version-electricity_demand option')).not.toHaveCount(1, { timeout: 10_000 })
    const singleVersionOpt = predefSlot.locator('#mp-source-version-electricity_demand option', { hasText: /single-col-load-a/i }).first()
    const multiVersionOpt = predefSlot.locator('#mp-source-version-electricity_demand option', { hasText: /multi-col-shared-load/i }).first()
    const singleVersionVal = await singleVersionOpt.getAttribute('value')
    const multiVersionVal = await multiVersionOpt.getAttribute('value')
    expect(singleVersionVal).toBeTruthy()
    expect(multiVersionVal).toBeTruthy()

    // 先绑定单列数据集 A（自动选择唯一列 col_electric_a）
    const bindSinglePut = page.waitForResponse(
      (res) => res.request().method() === 'PUT' && res.url().endsWith(`/api/projects/${project.id}/draft`),
      { timeout: 15_000 },
    )
    await predefSlot.locator('#mp-source-version-electricity_demand').selectOption(singleVersionVal!)
    expect((await bindSinglePut).status()).toBe(200)
    const colSelect = predefSlot.locator('#mp-source-column-electricity_demand')
    await expect(colSelect).toHaveValue('col_electric_a')

    // P1 #1: 从单列 A 切换到包含同名列 col_electric_a 的多列 B 时，必须重置为空并重新提示，严禁沿用旧列名
    const bindVerPut = page.waitForResponse(
      (res) => res.request().method() === 'PUT' && res.url().endsWith(`/api/projects/${project.id}/draft`),
      { timeout: 15_000 },
    )
    await predefSlot.locator('#mp-source-version-electricity_demand').selectOption(multiVersionVal!)
    expect((await bindVerPut).status()).toBe(200)

    await expect(colSelect).toBeVisible()
    await expect(colSelect).toHaveValue('')
    await expect(predefSlot.locator('[data-testid="mp-source-column-hint-electricity_demand"]')).toBeVisible()
    const draftAfterVerOnly = await requestJson(apiCtx.request, 'GET', `/api/projects/${project.id}`, undefined, engToken)
    const loadBeforeColPick = draftAfterVerOnly.draft.content.model.devices.find(
      (d: any) => d?.source_prototype?.id === 'ies.device.electric_load',
    )
    expect(loadBeforeColPick?.predefined_interfaces?.electricity_demand?.column).toBeUndefined()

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

    // 2.3 高级选项卡：默认只读锁定，解锁后拦截空接口映射并保留输入，且阻断重命名已连线端口
    await page.getByRole('tab', { name: /高级|Advanced/i }).click()
    await expect(page.locator('#mp-adv-equations')).toHaveAttribute('readonly', '')
    await page.locator('[data-testid="mp-advanced-unlock"]').click()
    await expect(page.locator('#mp-adv-equations')).not.toHaveAttribute('readonly', '')

    // P2 #4: null 接口映射保存被阻断并保留编辑器文本
    const origIfaceYaml = await page.locator('#mp-adv-interfaces').inputValue()
    await page.locator('#mp-adv-interfaces').fill(`${origIfaceYaml}\nbroken_port:\n`)
    await page.getByRole('button', { name: /保存端口与方程|Save Ports & Equations/i }).click()
    await expect(page.locator('.mp-sidebar .ies-alert--error')).toBeVisible()
    expect(await page.locator('#mp-adv-interfaces').inputValue()).toContain('broken_port:')
    await page.locator('#mp-adv-interfaces').fill(origIfaceYaml)

    const saveAdvPut = page.waitForResponse(
      (res) => res.request().method() === 'PUT' && res.url().endsWith(`/api/projects/${project.id}/draft`),
      { timeout: 15_000 },
    )
    await page.getByRole('button', { name: /保存端口与方程|Save Ports & Equations/i }).click()
    expect((await saveAdvPut).status()).toBe(200)

    // P2 #3: 将电网与电负荷相连后，重命名已连线端口会被明确阻断且连线保留
    const latestAfterAdv = await requestJson(apiCtx.request, 'GET', `/api/projects/${project.id}`, undefined, engToken)
    const gridCloneRes = await requestJson(apiCtx.request, 'PUT', `/api/projects/${project.id}/draft`, {
      commands: [
        {
          id: 'e2e-clone-grid',
          unit: 'model',
          type: 'model.clone_prototype',
          payload: { prototype_id: 'ies.device.grid_connection', name: 'grid_check', position: { x: 40, y: 120 } },
        },
        {
          id: 'e2e-wire-load',
          unit: 'model',
          type: 'model.upsert_connection',
          payload: {
            name: 'conn-grid-load',
            from_device: 'grid_check',
            from_port: 'electricity_import',
            to_device: clonedLoad.name,
            to_port: 'electricity_in',
          },
        },
      ],
    }, engToken)
    expect(gridCloneRes.revision).toBeGreaterThan(latestAfterAdv.draft.revision)
    await page.reload({ waitUntil: 'networkidle' })
    const connectedLoadNode = page.locator(`.react-flow__node`, { hasText: String(clonedLoad.name) }).first()
    await expect(connectedLoadNode).toBeVisible({ timeout: 10_000 })
    await connectedLoadNode.click()
    await page.getByRole('tab', { name: /高级|Advanced/i }).click()
    await page.locator('[data-testid="mp-advanced-unlock"]').click()
    await page.locator('#mp-adv-interfaces').fill(
      origIfaceYaml.replace('electricity_in:', 'electricity_renamed:'),
    )
    await page.getByRole('button', { name: /保存端口与方程|Save Ports & Equations/i }).click()
    await expect(page.locator('.mp-sidebar .ies-alert--error')).toBeVisible()
    await expect(page.locator('.mp-sidebar .ies-alert--error')).toContainText(/仍有画布连线|still have canvas connections/i)
    await expect(page.locator('.react-flow__edge[data-id="conn-grid-load"]')).toHaveCount(1)
    // 切回物理选项卡继续后续复制节点（重新锁定清理错误状态）
    await page.locator('#mp-adv-interfaces').fill(origIfaceYaml)
    await page.getByRole('tab', { name: /物理参数|Physical/i }).click()

    // 2.4 复制节点
    const dupPut = page.waitForResponse(
      (res) => res.request().method() === 'PUT' && res.url().endsWith(`/api/projects/${project.id}/draft`),
      { timeout: 15_000 },
    )
    await page.locator('[data-testid="mp-duplicate-device"]').click()
    expect((await dupPut).status()).toBe(200)
    const draftAfterDup = await requestJson(apiCtx.request, 'GET', `/api/projects/${project.id}`, undefined, engToken)
    expect(draftAfterDup.draft.content.model.devices.length).toBe(4)

    // 2.5 P1 #2: 项目 draftRevision >= 5 时，显式另存为个人原型默认 revision 为 r1（而非项目 draftRevision）
    expect(draftAfterDup.draft.revision).toBeGreaterThanOrEqual(5)
    await page.locator('[data-testid="mp-save-to-library"]').click()
    const slug = `v190_load_${Date.now().toString(36)}`
    await expect(page.locator('#mp-save-lib-rev')).toHaveValue('')
    await page.locator('#mp-save-lib-slug').fill(slug)
    const saveLibPost = page.waitForResponse(
      (res) => res.request().method() === 'POST' && res.url().includes(`/api/projects/${project.id}/devices/`) && res.url().endsWith('/save-to-library'),
      { timeout: 15_000 },
    )
    await page.getByRole('dialog').getByRole('button', { name: /另存为我的原型|Save to Library/i }).click()
    const saveLibResp = await saveLibPost
    expect(saveLibResp.status()).toBe(201)
    const savedLibArt = await saveLibResp.json()
    expect(String(savedLibArt.version)).toBe('1')

    // 2.6 卸载全局外部原型后，重新加载工程画布节点依然完好可用（Zero Global Lock-in）
    await requestJson(apiCtx.request, 'POST', `/api/ecosystem/artifacts/${extArtifact.id}/uninstall`, undefined, engToken)
    await page.reload({ waitUntil: 'networkidle' })
    await expect(page.locator('.react-flow__node')).toHaveCount(4, { timeout: 15_000 })
    const external = draftAfterCol.draft.content.model.devices.find(
      (device: any) => device.source_prototype?.id === customProtoId,
    )
    await page.locator('.react-flow__node', { hasText: external.name }).click()
    await expect(page.getByLabel('rated_power_kw (kW)', { exact: true })).toHaveValue('100')

    session.assertNoErrors()
    await context.close()
    await apiCtx.close()
  })
})
