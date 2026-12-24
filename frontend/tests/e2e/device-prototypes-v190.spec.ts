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
    local.writeUInt16LE(0x0800, 6) // UTF-8 filenames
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
    central.writeUInt16LE(0x0800, 8)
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

  test('/custom 工作台 ZIP 往返、静态校验、多维筛选、置顶与二级详情 seed CSV 下载', async ({ browser }) => {
    const username = uniqueName('es-v190-custom')
    const password = strongPassword('V190')
    const apiCtx = await browser.newContext({ baseURL: APP })
    await createEngineer(apiCtx.request, username, password)
    await apiCtx.close()

    const context = await browser.newContext()
    const page = await context.newPage()
    const session = await createSession(page, username, password)

    await page.goto('/custom')
    const importPackage = page.getByText(/^(导入设备包|Import Package)$/i)
    await expect(importPackage).toBeVisible()
    // 载入仅影响草稿。先导出，清空工作台后重载，再将包内 r3 原样保存到库。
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
          'license: MIT',
          'description: V190 round trip',
          'compatibility: { pies: ">=1.9.0,<3.0.0" }',
        ].join('\n'),
      },
      {
        name: `${zipProtoId}.device.yaml`,
        content: CUSTOM_PROTO_YAML(zipProtoId),
      },
      { name: 'README.zh-CN.md', content: '# V190 负荷示例' },
      { name: 'data/sub/成都.data.csv', content: SINGLE_COL_CSV },
      { name: 'assets/diagrams/原理图.svg', content: '<svg xmlns="http://www.w3.org/2000/svg"/>' },
    ])
    const choosePackage = async (file: string | { name: string; mimeType: string; buffer: Buffer }) => {
      const [chooser] = await Promise.all([page.waitForEvent('filechooser'), importPackage.click()])
      await chooser.setFiles(file)
    }
    const checkRelease = async (revision: string) => {
      await expect(page.locator('#ies-device-form-id')).toHaveValue(zipProtoId)
      await page.getByRole('button', { name: /发布信息|Release Info/i }).click()
      await expect(page.locator('#ies-editor-rev')).toHaveValue(revision)
      await expect(page.locator('#ies-pkg-meta-license')).toHaveValue('MIT')
      await expect(page.locator('#ies-pkg-meta-desc')).toHaveValue('V190 round trip')
      await expect(page.locator('#ies-pkg-meta-compat')).toHaveValue('>=1.9.0,<3.0.0')
    }
    await choosePackage({
      name: `${zipProtoId}.device.zip`,
      mimeType: 'application/zip',
      buffer: zipBuffer,
    })
    const idInput = page.locator('#ies-device-form-id')
    await expect(idInput).toHaveValue(zipProtoId)
    const download = page.waitForEvent('download')
    await page.getByRole('button', { name: /导出 ZIP|Export ZIP/i }).click()
    const zip = await download
    expect(zip.suggestedFilename()).toBe(`${zipProtoId}-r3.device.zip`)
    await page.getByRole('button', { name: /新建原型|New Prototype/i }).click()
    await expect(idInput).not.toHaveValue(zipProtoId)
    await page.getByRole('button', { name: /发布信息|Release Info/i }).click()
    await expect(page.locator('#ies-pkg-meta-compat')).toHaveValue('>=2.0.0,<3.0.0')
    await page.getByRole('button', { name: /设备定义|Device Definition/i }).click()
    const filePath = test.info().outputPath(zip.suggestedFilename())
    await zip.saveAs(filePath)
    await choosePackage(filePath)
    await checkRelease('3')
    await page.getByRole('button', { name: /说明文档|Documentation/i }).click()
    await expect(page.locator('#ies-pkg-readme-editor')).toHaveValue('# V190 负荷示例')
    const importZipRespPromise = page.waitForResponse(
      (res) => res.request().method() === 'POST' && res.url().includes('/api/ecosystem/device-models/import-package'),
      { timeout: 15_000 },
    )
    await page.getByRole('button', { name: /保存到设备库|Save to Library/i }).click()
    const importZipResp = await importZipRespPromise
    expect(importZipResp.status()).toBe(201)
    const importedZipArtifact = await importZipResp.json()
    expect(importedZipArtifact).toMatchObject({
      stable_id: zipProtoId, version: '3',
      metadata: {
        description: 'V190 round trip', license: 'MIT', compatibility: { pies: '>=1.9.0,<3.0.0' },
        seed_datasets: [{ path: 'data/sub/成都.data.csv', resolution: '1h', point_count: 24 }],
        media: [{ path: 'assets/diagrams/原理图.svg', media_type: 'image/svg+xml' }],
      },
    })
    // 再读后端导出的压缩包，清空草稿以排除旧值残留。
    await page.getByRole('button', { name: /新建原型|New Prototype/i }).click()
    await page.getByRole('button', { name: /从设备库选择|Pick from Library/i }).click()
    const picker = page.getByRole('dialog')
    await picker.getByRole('textbox').fill(zipProtoId)
    await picker.getByRole('button', { name: /载入编辑|Load/i }).click()
    await checkRelease('4')

    // 1.1 非法 YAML 静态校验（无副作用，提示阻断诊断）
    await page.getByRole('button', { name: /设备定义|Device Definition/i }).click()
    await page.getByTestId('pkg-toggle-yaml').click()
    await page.locator('#ies-custom-yaml').fill('schema: ies.device-model\nschema_version: "1.0.0"\ndevice:\n  id: bad\n')
    await page.getByRole('button', { name: /^(静态校验|Validate)$/ }).first().click()
    await expect(page.locator('.ies-alert--error')).toBeVisible()

    // 1.2 合法 1.9.0 原型静态校验
    await page.locator('#ies-custom-yaml').fill(CUSTOM_PROTO_YAML('user.0123456789ab.device.custom_check'))
    await page.getByRole('button', { name: /^(静态校验|Validate)$/ }).first().click()
    await expect(page.locator('.ies-alert--success')).toContainText('user.0123456789ab.device.custom_check')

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

  test('工作台阻断清单冲突并保留草稿，改名后按当前发布者打包中文附件', async ({ page, request }) => {
    const eng = await createEngineer(request, uniqueName('es-v190-files'), strongPassword('V190'))
    const session = await createSession(page, eng.username, eng.password)
    await page.goto('/custom')
    const deviceId = `other.device.${uniqueName('load')}`
    const idInput = page.locator('#ies-device-form-id')
    await idInput.fill(deviceId)
    await page.getByRole('button', { name: /发布信息|Release Info/i }).click()
    await expect(page.locator('.ies-pkg-workbench input[readonly]')).toHaveValue('other')
    await page.getByRole('button', { name: /设备定义|Device Definition/i }).click()
    const validation = page.waitForResponse((res) => res.url().endsWith('/device-models/validate-package'))
    await page.locator('#ies-eco-import-file').setInputFiles({
      name: 'acme.device.load-r7.device.zip',
      mimeType: 'application/zip',
      buffer: buildStoredZip([
        { name: 'acme.device.load.device.yaml', content: CUSTOM_PROTO_YAML('acme.device.load') },
        {
          name: 'meta.yaml',
          content: 'schema: ies.market-artifact-meta\nschema_version: 1.0.0\nid: acme.device.wrong\nkind: device_model\nrevision: 7\n',
        },
      ]),
    })
    expect(await (await validation).json()).toMatchObject({
      valid: false, diagnostics: [{ code: 'SYS-CFG-001', blocking: true, location: { field: 'meta.yaml' } }],
    })
    const error = page.locator('.ies-alert--error')
    await expect(error).toBeVisible()
    await expect(idInput).toHaveValue(deviceId)
    await page.getByTestId('pkg-toggle-yaml').click()
    await page.locator('#ies-custom-yaml').fill(CUSTOM_PROTO_YAML(deviceId))

    await page.getByRole('button', { name: /数据序列|Data Series/i }).click()
    const csv = (name: string, body: string) => ({ name, mimeType: 'text/csv', buffer: Buffer.from(body) })
    const dataUpload = page.locator('#ies-pkg-data-upload')
    await dataUpload.setInputFiles([csv('成都.data.csv', SINGLE_COL_CSV), csv('北京.data.csv', MULTI_COL_CSV)])
    await expect(page.getByRole('cell', { name: 'data/成都.data.csv' })).toBeVisible()
    await expect(page.getByRole('cell', { name: 'data/北京.data.csv' })).toBeVisible()
    await dataUpload.setInputFiles(csv('成都.data.csv', MULTI_COL_CSV))
    await expect(error).toContainText('data/成都.data.csv')

    await page.getByRole('button', { name: /设备配图|Device Media/i }).click()
    const images = Array.from({ length: 11 }, (_, i) => ({
      name: `配图${i + 1}.svg`,
      mimeType: 'image/svg+xml',
      buffer: Buffer.from(`<svg xmlns="http://www.w3.org/2000/svg" width="${i + 1}" height="1"/>`),
    }))
    const mediaUpload = page.locator('#ies-pkg-media-upload')
    await mediaUpload.setInputFiles(images)
    await expect(error).toContainText('assets/配图11.svg')
    await expect(page.getByText(/\(10\/10\)/)).toBeVisible()
    await expect(page.getByRole('img', { name: /^assets\/配图/ })).toHaveCount(10)
    await mediaUpload.setInputFiles(images[0]!)
    await expect(error).toContainText(/同名配图|duplicate media/i)

    const saved = page.waitForResponse((res) => res.url().endsWith('/device-models/import-package'))
    await page.getByRole('button', { name: /保存到设备库|Save to Library/i }).click()
    const response = await saved
    expect(response.status()).toBe(201)
    const artifact = await response.json()
    expect(artifact).toMatchObject({ stable_id: deviceId, version: '1', metadata: { publisher: 'other' } })
    const { seed_datasets: seeds, media } = artifact.metadata
    expect(seeds).toHaveLength(2)
    expect(seeds).toEqual(expect.arrayContaining([
      expect.objectContaining({ path: 'data/成都.data.csv', columns: [{ name: 'col_electric_a', unit: 'kW' }] }),
      expect.objectContaining({
        path: 'data/北京.data.csv',
        columns: [{ name: 'col_electric_a', unit: 'kW' }, { name: 'col_electric_b', unit: 'kW' }],
      }),
    ]))
    expect(media.map((m: { path: string }) => m.path).sort()).toEqual(
      images.slice(0, 10).map((image) => `assets/${image.name}`).sort(),
    )
    session.assertNoErrors()
  })

  test('工作台改名保留属性类型、重输保留币种、切换计价保留合同字段，高阶计价只读', async ({ page, request }) => {
    const eng = await createEngineer(request, uniqueName('es-v190-econ'), strongPassword('V190'))
    const session = await createSession(page, eng.username, eng.password)
    await page.goto('/custom')
    const toggle = page.getByTestId('pkg-toggle-yaml')
    const yaml = page.locator('#ies-custom-yaml')
    const model = CUSTOM_PROTO_YAML('acme.device.load').replace('  tier: specialized\n', '')
    await toggle.click()
    await yaml.fill(model.replace('properties:\n', `properties:
  code: {value: "001", unit: "1"}
  flag: {value: "true", unit: "1"}
`))
    await toggle.click()
    await page.getByLabel('prop-name-0', { exact: true }).fill('product_code')
    await page.getByLabel('prop-name-1', { exact: true }).fill('flag_value')
    await toggle.click()
    await expect(yaml).toHaveValue(/product_code:\s+value: "001"/)
    await expect(yaml).toHaveValue(/flag_value:\s+value: "true"/)

    await yaml.fill(model + `economics:
  construction:
    - id: equip_1
      tax_category: equip_10y
      fixed: {value: "100", unit: USD}
`)
    await toggle.click()
    await expect(page.locator('#ies-device-form-tier')).toHaveValue('generic')
    await page.locator('#ies-device-form-zh').fill('测试设备')
    const economics = page.getByRole('tab', { name: /默认经济参数|Economics/i })
    await economics.click()
    await page.getByPlaceholder(/固定费 \(USD\)|fixed \(USD\)/).fill('250')
    await toggle.click()
    await expect(yaml).toHaveValue(/fixed:\s+value: "250"\s+unit: USD/)
    await expect(yaml).toHaveValue(/id: equip_1/)
    await expect(yaml).not.toHaveValue(/\btier:/)
    await toggle.click()
    const fixed = page.getByPlaceholder(/固定费 \(|fixed \(/)
    await fixed.clear()
    await expect(fixed).toHaveAttribute('placeholder', /\(USD\)$/)
    await toggle.click()
    await expect(yaml).not.toHaveValue(/\bfixed:/)
    await toggle.click()
    await fixed.fill('350')
    await toggle.click()
    await expect(yaml).toHaveValue(/fixed:\s+value: "350"\s+unit: USD/)

    const expectValidPackage = async () => {
      const validation = page.waitForResponse(res => res.url().endsWith('/device-models/validate-package'))
      await page.getByRole('button', { name: /^(静态校验|Validate)$/ }).click()
      expect(await (await validation).json()).toMatchObject({ valid: true, diagnostics: [] })
    }
    await expectValidPackage()

    // 先复用一个可自动分配的 ID，检查删除后同名条目不继承已删除项的 USD。
    await yaml.fill((await yaml.inputValue()).replace('id: equip_1', 'id: capex_1'))
    await toggle.click()
    const fee = page.locator('.ies-subblock').filter({ has: fixed })
    await fee.getByRole('button', { name: /^(删除|Remove)$/ }).click()
    await expect(fixed).toHaveCount(0)
    await page.getByRole('button', { name: /添加建设费项|Add construction item/i }).click()
    await expect(fee.getByPlaceholder('id', { exact: true })).toHaveCount(0)
    await expect(fee.getByText(/建设费 #1|Construction #1/)).toBeVisible()
    await expect(fixed).toHaveAttribute('placeholder', /\(CNY\)$/)
    await fixed.fill('120')
    await toggle.click()
    await expect(yaml).toHaveValue(/id: capex_1/)
    await expect(yaml).toHaveValue(/unit_cost:\s+value: "1000"\s+unit: CNY\/kW/)
    await expect(yaml).toHaveValue(/fixed:\s+value: "120"\s+unit: CNY/)
    await expectValidPackage()

    await toggle.click()
    await page.getByRole('tab', { name: /技术方程|Equations/ }).click()
    await page.getByRole('button', { name: /添加关系|Add relation/ }).click()
    const second = page.getByRole('textbox', { name: /方程 #2 表达式|Relation #2 expression/ })
    await second.fill(' = rated_power_kw')
    await second.press('Home')
    await page.getByRole('button', { name: 'electricity_in[t]', exact: true }).click()
    await expect(second).toBeFocused()
    await expect(second).toHaveValue('electricity_in[t] = rated_power_kw')
    await toggle.click()
    await expect(yaml).toHaveValue(/id: fixed_draw/)
    await expect(yaml).toHaveValue(/id: rel_1/)

    const boundary = model.replace('asset_origin: new', 'asset_origin: existing')
    const tariff = page.locator('.ies-subblock').filter({ has: page.getByText('electricity_in', { exact: true }) })
    const showPricing = async (pricing: object) => {
      await yaml.fill(boundary + `economics:
  energy_tariffs:
    electricity_in:
      direction: purchase
      tax_category: custom_trade
      aggregation: integrate_positive
      max_capacity_charge:
        rate: {value: "38", unit: CNY/kW}
        tax_category: power_trade
      pricing: ${JSON.stringify(pricing)}
`)
      await toggle.click()
      await economics.click()
    }
    await showPricing({ kind: 'constant', value: { value: '0.65', unit: 'CNY/kWh' } })
    await expect(tariff.getByText(/^(购入|purchase)$/)).toBeVisible()
    for (const kind of ['time_series', 'constant']) {
      await tariff.getByRole('combobox').filter({ has: page.locator('option[value="constant"]') }).selectOption(kind)
      await toggle.click()
      await expect(yaml).toHaveValue(new RegExp(`kind: ${kind}\\b`))
      await expect(yaml).toHaveValue(/direction: purchase/)
      await expect(yaml).toHaveValue(/tax_category: custom_trade/)
      await expect(yaml).toHaveValue(/aggregation: integrate_positive/)
      await expect(yaml).toHaveValue(/max_capacity_charge:\s+rate:\s+value: "38"\s+unit: CNY\/kW\s+tax_category: power_trade/)
      if (kind === 'time_series') await toggle.click()
    }

    const tiers = [
      { up_to: { value: '100', unit: 'kWh' }, price: { value: '0.5', unit: 'CNY/kWh' } },
      { up_to: null, price: { value: '0.8', unit: 'CNY/kWh' } },
    ]
    const months = Object.fromEntries(Array.from({ length: 12 }, (_, i) => [i + 1, { path: 'data/day.price.csv' }]))
    for (const pricing of [{ kind: 'monthly_tiered', tiers }, { kind: 'monthly_daily', months }]) {
      await showPricing(pricing)
      await expect(tariff.getByText(pricing.kind)).toBeVisible()
      await expect(tariff.getByText(/高阶计价|advanced pricing/i)).toBeVisible()
      await expect(tariff.getByRole('combobox')).toHaveCount(0)
      await toggle.click()
    }
    session.assertNoErrors()
  })

  test('项目数据页重复导入和画布克隆光伏原型复用同一版本并标明来源', async ({ page, request }) => {
    const eng = await createEngineer(request, uniqueName('es-v190-seed'), strongPassword('V190'))
    const token = await loginToken(request, eng.username, eng.password)
    const project = await createProject(request, token, uniqueName('seed'))
    const session = await createSession(page, eng.username, eng.password)
    await page.goto(`/projects/${project.id}/data`)
    const importSolar = async () => {
      await page.getByRole('button', { name: /从设备包导入示例|Import Seed from Device/i }).click()
      const pv = page.getByRole('dialog').locator('.ies-subblock').filter({ hasText: 'ies.device.pv · r3' })
      await expect(pv).toContainText('data/typical_solar_1h.data.csv')
      const response = page.waitForResponse((res) =>
        res.request().method() === 'POST' && res.url().endsWith(`/api/projects/${project.id}/datasets/import-seed`),
      )
      await pv.getByRole('button', { name: /导入到项目|Import/i }).click()
      const res = await response
      expect(res.status()).toBe(201)
      await expect(page.getByRole('dialog')).toBeHidden()
      return (await res.json()).dataset_version
    }
    const first = await importSolar()
    expect(first).toMatchObject({
      version_no: 1, resolution: '1h', units: { solar_irradiance: 'W/m2' },
      provenance: {
        source_category: 'prototype_seed',
        conversion_note: 'seed:ies.device.pv@r3:data/typical_solar_1h.data.csv',
      },
    })
    const row = page.getByRole('row').filter({ hasText: 'ies.device.pv:typical_solar_1h.data.csv' })
    await expect(row.getByText(/^(原型示例|Prototype seed)$/)).toBeVisible()
    expect(await importSolar()).toMatchObject({ id: first.id, dataset_id: first.dataset_id, version_no: 1 })
    await page.reload()
    await expect(row).toHaveCount(1)
    await page.goto(`/projects/${project.id}/model`)
    await page.getByTestId('mp-browse-library').click()
    await page.getByTestId('drawer-proto-ies.device.pv')
      .getByRole('button', { name: /克隆到画布|Clone to canvas/i }).click()
    await page.locator('.react-flow__node').click()
    const slot = page.getByTestId('mp-source-solar_irradiance')
    await expect(slot.locator('#mp-source-version-solar_irradiance')).toHaveValue(String(first.id))
    await expect(slot.getByText(/^(原型示例|Seed)$/i)).toBeVisible()
    await expect(page.getByTestId('mp-candidate-device-seeds')).toHaveCount(0)
    await expect(page.getByRole('link', { name: /去数据管理生成.*上传数据/ })).toHaveAttribute('href', `/projects/${project.id}/data`)
    await expect(page.getByRole('button', { name: /导入本设备默认示例数据/ })).toHaveCount(0)
    session.assertNoErrors()
  })

  test('15min 项目保留光伏 1h 示例，区分已导入与可绑定', async ({ page, request }) => {
    const eng = await createEngineer(request, uniqueName('es-seed-res'), strongPassword('Seed'))
    const session = await createSession(page, eng.username, eng.password)
    const name = uniqueName('seed-res')
    await page.getByRole('button', { name: '新建项目', exact: true }).first().click()
    await page.getByLabel(/名称/).fill(name)
    await page.getByLabel(/运行起始年/).fill('2026')
    await page.getByLabel(/运营年限/).fill('1')
    await page.getByLabel(/计算分辨率/).selectOption('15min')
    await page.getByRole('button', { name: '确认', exact: true }).click()
    const initialConfig = page.waitForResponse((res) =>
      res.request().method() === 'GET' && /\/api\/projects\/\d+\/config$/.test(res.url()),
    )
    await page.getByText(name, { exact: true }).click()
    // 新建项目落地任务页，尚未保存计算配置，GET /config 按契约返回 404。
    const config = await initialConfig
    expect(config.status()).toBe(404)
    expect((await config.json()).error.code).toBe('RES-MISS-003')
    const nav = page.getByRole('navigation', { name: '工作台', exact: true })
    await nav.getByText('系统建模', { exact: true }).click()
    await page.getByTestId('mp-browse-library').click()
    await page.getByTestId('drawer-proto-ies.device.pv').getByRole('button', { name: '克隆到画布' }).click()
    await expect(page.getByText(/solar_irradiance.*1h.*15min/)).toBeVisible()
    const mode = page.locator('#mp-source-mode-solar_irradiance')
    await expect(mode).toHaveValue('')
    await mode.selectOption('data')
    await expect(page.locator('#mp-source-version-solar_irradiance')).not.toContainText('typical_solar_1h')
    await nav.getByText('数据管理', { exact: true }).click()
    const filter = page.getByRole('checkbox', { name: /隐藏分辨率不匹配的数据/ })
    await expect(filter).toBeChecked()
    const row = page.getByRole('row').filter({ hasText: 'typical_solar_1h.data.csv' })
    await expect(page.getByRole('button', { name: '显示全部数据' })).toBeVisible()
    await expect(row).toHaveCount(0)
    await filter.uncheck()
    await expect(row).toContainText('分辨率不匹配')
    await expect(row).toContainText('1h')
    await nav.getByText('系统建模', { exact: true }).click()
    await page.locator('.react-flow__node').click()
    await expect(page.getByRole('link', { name: /去数据管理生成.*上传数据/ })).toBeVisible()
    await expect(page.getByRole('button', { name: /导入本设备默认示例数据/ })).toHaveCount(0)
    const projectId = page.url().match(/\/projects\/(\d+)/)![1]
    session.assertNoErrors([
      { method: 'GET', path: `/api/projects/${projectId}/config`, status: 404, times: 1 },
    ])
  })

  test('更新设备库后已克隆节点保留源版本，电价数据统一从数据管理进入', async ({ page, request }) => {
    const eng = await createEngineer(request, uniqueName('es-v190-rev'), strongPassword('V190'))
    const token = await loginToken(request, eng.username, eng.password)
    const project = await createProject(request, token, uniqueName('rev'))
    const session = await createSession(page, eng.username, eng.password)
    await page.goto(`/projects/${project.id}/model`)
    await page.getByTestId('mp-browse-library').click()
    await page.getByTestId('drawer-proto-ies.device.grid_connection')
      .getByRole('button', { name: /克隆到画布|Clone to canvas/i }).click()
    // 旧项目未指定地区，需先确认示例电价。
    await expect(page.getByTestId('mp-quote-confirm-dialog')).toContainText('CN-Mainland')
    await page.getByRole('button', { name: /确认并添加设备|Confirm and add/i }).click()
    const economics = page.locator('#mp-device-sidebar-tab-economics')
    await economics.click()
    const link = page.getByRole('link', { name: /去数据管理生成.*上传价格数据/ })
    await expect(link).toHaveAttribute('href', `/projects/${project.id}/data`)
    await expect(page.getByTestId('mp-candidate-price-seeds')).toHaveCount(0)
    const source = async () => (await requestJson(request, 'GET', `/api/projects/${project.id}`, undefined, token))
      .draft.content.model.devices[0].source_prototype
    const original = await source()
    expect(original.id).toBe('ies.device.grid_connection')

    // Only the catalog advances. Reload the real persisted r3 node.
    await page.route('**/api/ecosystem/artifacts?kind=device_model', async route => {
      const response = await route.fetch()
      const json = await response.json()
      const grid = json.items.find((item: { stable_id: string }) => item.stable_id === 'ies.device.grid_connection')
      grid.version = '4'
      grid.ref = 'ies.device.grid_connection@4'
      await route.fulfill({ response, json })
    })
    await page.reload()
    await page.locator('.react-flow__node').click()
    await economics.click()
    await expect(link).toBeVisible()
    await expect(page.getByTestId('mp-candidate-price-seeds')).toHaveCount(0)
    expect(await source()).toEqual(original)
    session.assertNoErrors()
  })

  test('地区推荐、独立结算币种、跨地区电价换算与模板切换', async ({ page, request }) => {
    const eng = await createEngineer(request, uniqueName('fx-grid'), strongPassword('Quote'))
    const session = await createSession(page, eng.username, eng.password)
    await page.getByRole('button', { name: '新建项目', exact: true }).first().click()
    await page.locator('#pp-create-name').fill(uniqueName('fx-project'))
    await page.locator('#pp-create-start-year').fill('2026')
    await page.locator('#pp-create-operation-years').fill('10')
    const currency = page.locator('#pp-create-currency')
    for (const [region, code, template] of [
      ['DE', 'EUR', 'de-commercial'],
      ['GB', 'GBP', 'gb-commercial'],
      ['JP', 'JPY', 'jp-general-industrial'],
      ['CN-Mainland', 'CNY', 'cn-general-industrial'],
      ['US', 'USD', 'us-commercial-macrs'],
    ] as const) {
      await page.locator('#pp-create-region').selectOption(region)
      await expect(currency).toHaveValue(code)
      await expect(page.locator('#pp-create-template')).toHaveValue(template)
    }
    await currency.selectOption('EUR')
    const created = page.waitForResponse(r => r.url().endsWith('/api/projects') && r.request().method() === 'POST')
    await page.getByRole('button', { name: '确认', exact: true }).click()
    const { project } = await (await created).json()
    expect(project).toMatchObject({ region: 'US', currency: 'EUR' })
    const path = `/projects/${project.id}`
    const readProfile = async () =>
      (await requestJson(page.request, 'GET', `/api${path}/finance-profile`)).finance_profile.profile
    const original = await readProfile()
    expect(original).toMatchObject({ region: 'US', currency: 'EUR', price_basis: 'tax_exclusive' })
    await page.goto(`${path}/model`)
    await page.getByTestId('mp-browse-library').click()
    await page.getByTestId('drawer-proto-ies.device.grid_connection')
      .getByRole('button', { name: '克隆到画布' }).click()
    const dialog = page.getByTestId('mp-quote-confirm-dialog')
    await expect(dialog).toContainText('CN-Mainland')
    await expect(dialog).toContainText('tax_exclusive')
    const confirm = page.getByRole('button', { name: '确认并添加设备' })
    await page.locator('#mp-quote-fx-rate').fill('0')
    await confirm.click()
    await expect(dialog).toContainText('正数汇率')
    await page.locator('#mp-quote-fx-rate').fill('7.20')
    await page.locator('#mp-quote-save-rate').check()
    await page.locator('#mp-quote-convert-csv').check()
    const saved = page.waitForResponse(r => r.url().endsWith(`/api${path}/draft`) && r.request().method() === 'PUT')
    await confirm.click()
    expect((await saved).status()).toBe(200)
    const state = await requestJson(page.request, 'GET', `/api${path}`)
    expect(state.project.exchange_rates).toEqual({ CNY: '7.20' })
    const tariffs = state.draft.content.model.devices[0].economics.energy_tariffs
    expect(tariffs.electricity_import.pricing.series_meta.unit).toBe('EUR/kWh')
    expect(tariffs.electricity_import.max_capacity_charge.rate.unit).toBe('EUR/kW')
    expect(tariffs.electricity_export.pricing.value.unit).toBe('EUR/kWh')
    await page.goto(`${path}/finance`)
    await page.locator('#finance-template-select').selectOption('cn-general-industrial')
    await page.getByRole('button', { name: '实例化并应用' }).click()
    await expect(page.getByText(/已按项目结算币种/).first()).toBeVisible()
    expect(await readProfile()).toMatchObject({ region: 'CN-Mainland', currency: 'EUR' })
    expect((await requestJson(page.request, 'GET', `/api${path}`)).project.region).toBe('US')
    session.assertNoErrors()
  })

  test('模板目录不可用时按提示创建未绑定项目', async ({ page, request }) => {
    const eng = await createEngineer(request, uniqueName('fx-offline'), strongPassword('Quote'))
    await createSession(page, eng.username, eng.password)
    await page.route('**/api/finance-profiles/templates', route =>
      route.fulfill({ status: 503, json: { detail: 'unavailable' } }))
    await page.getByRole('button', { name: '新建项目', exact: true }).first().click()
    await expect(page.getByText('地区与财税模板目录加载失败')).toBeVisible()
    await page.locator('#pp-create-name').fill(uniqueName('no-template'))
    await page.locator('#pp-create-start-year').fill('2026')
    await page.locator('#pp-create-operation-years').fill('10')
    const created = page.waitForResponse(r => r.url().endsWith('/api/projects') && r.request().method() === 'POST')
    await page.getByRole('button', { name: '确认', exact: true }).click()
    const { project } = await (await created).json()
    const profile = await page.request.get(`/api/projects/${project.id}/finance-profile`)
    expect(profile.status()).toBe(404)
  })

  for (const bindLocal of [true, false]) {
    test(`手填美元电网报价并${bindLocal ? '绑定本地日循环电价' : '保留待绑定电价'}`, async ({ page, request }) => {
      const eng = await createEngineer(request, uniqueName('fx-manual'), strongPassword('Quote'))
      const session = await createSession(page, eng.username, eng.password)
      const { project } = await requestJson(page.request, 'POST', '/api/projects', {
        name: uniqueName('local-quote'), region: 'US', currency: 'USD',
        baseline_resolution: '1h', baseline_start_year: 2026,
        baseline_operation_years: 10, baseline_scenario_mode: 'single',
      })
      const root = `/api/projects/${project.id}`
      if (bindLocal) {
        // 先按显式汇率导入一条项目币种的 24 点价格序列。
        await requestJson(page.request, 'PUT', `${root}/draft`, {
          expected_revision: 1,
          commands: [{
            id: 'seed', unit: 'model', type: 'model.clone_prototype',
            payload: {
              prototype_id: 'ies.device.grid_connection', name: 'seed',
              fx_rate: '7.2', confirm_quote: true, convert_price_series: true,
            },
          }],
        })
      }
      await page.goto(`/projects/${project.id}/model`)
      await page.getByTestId('mp-browse-library').click()
      await page.getByTestId('drawer-proto-ies.device.grid_connection')
        .getByRole('button', { name: '克隆到画布' }).click()
      await page.locator('#mp-quote-mode-manual').check()
      const panel = page.getByTestId('mp-quote-manual-panel')
      await panel.locator('input[id$=".pricing.value"]').fill('0.06')
      await panel.locator('input[id$=".max_capacity_charge.rate"]').fill('12.34')
      const series = panel.locator('#mp-quote-price-series-electricity_import')
      if (bindLocal) await series.selectOption({ index: 1 })
      const oid = await series.inputValue()
      const saved = page.waitForResponse(r => r.url().endsWith(`${root}/draft`) && r.request().method() === 'PUT')
      await page.getByRole('button', { name: '确认并添加设备' }).click()
      const response = await saved
      expect(response.status(), await response.text()).toBe(200)
      const state = await requestJson(page.request, 'GET', root)
      const tariffs = state.draft.content.model.devices.at(-1).economics.energy_tariffs
      expect(tariffs.electricity_export.pricing.value).toEqual({ value: '0.06', unit: 'USD/kWh' })
      expect(tariffs.electricity_import.max_capacity_charge.rate).toEqual({ value: '12.34', unit: 'USD/kW' })
      const pricing = tariffs.electricity_import.pricing
      expect(pricing).not.toHaveProperty('path')
      if (bindLocal) {
        expect(pricing).toMatchObject({
          kind: 'time_series', mode: 'data_repeat', ref: oid,
          series_meta: { resolution: '1h', point_count: 24, unit: 'USD/kWh' },
        })
      } else {
        expect(pricing).not.toHaveProperty('series_meta')
        expect(pricing).not.toHaveProperty('ref')
      }
      session.assertNoErrors()
    })
  }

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
    await predefSlot.locator('#mp-source-mode-electricity_demand').selectOption('data')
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
    await expect(colSelect).toHaveCount(0)
    const single = await requestJson(apiCtx.request, 'GET', `/api/projects/${project.id}`, undefined, engToken)
    const singleLoad = single.draft.content.model.devices.find((d: any) => d.source_prototype?.id === 'ies.device.electric_load')
    expect(singleLoad.predefined_interfaces.electricity_demand).toMatchObject({
      mode: 'data_repeat', column: 'col_electric_a', dataset_version_id: Number(singleVersionVal),
    })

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
          payload: { prototype_id: 'ies.device.grid_connection', name: 'grid_check', confirm_quote: true, position: { x: 40, y: 120 } },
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
