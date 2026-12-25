// 1.8.0 设备内聚经济参数 GUI 验收（替代已退役的 /bindings 独立绑定页）。
// Setup API 仅创建用户、项目、地区财税画像与纯技术设备；
// 全部设备 economics 配置（存量端口计价/非凸阶梯警告/最大容量费、新建多科目建设费与混合维护费、
// Form <-> YAML 切换、保存、刷新回读与清空）均在真实 /model 画布侧栏执行。
import { test, expect, type Browser } from '@playwright/test'
import { createSession, uniqueName, strongPassword } from './fixtures'
import { cloneAndConfigureDevices } from './setup/devices'
import { createEngineer, loginToken, requestJson } from './setup/api'
import { APP_URL as APP } from './fixtures/env'
import { financeProfile } from './setup/finance'

async function openEconomicsProject(browser: Browser, makeProfile = financeProfile) {
  const username = uniqueName('v180-econ')
  const password = strongPassword('Init')
  const projectName = uniqueName('1.8.0 设备经济参数')
  const profileId = uniqueName('v180-econ-profile')
  const api = await browser.newContext({ baseURL: APP })
  await createEngineer(api.request, username, password)
  const token = await loginToken(api.request, username, password)
  const created = await requestJson(api.request, 'POST', '/api/projects', {
    name: projectName, baseline_resolution: '1h', baseline_start_year: 2026, baseline_operation_years: 1, baseline_scenario_mode: 'single',
  }, token)
  const pid = created.project.id as number
  await requestJson(api.request, 'POST', '/api/finance-profiles', {
    finance_profile: makeProfile(profileId),
  }, token)
  await requestJson(api.request, 'PUT', `/api/projects/${pid}/finance-profile`, {
    profile_ref: { id: profileId },
  }, token)
  await cloneAndConfigureDevices(
    api.request,
    pid,
    token,
    [
      {
        id: 'v180-econ-grid',
        prototypeId: 'ies.device.grid_connection',
        name: 'grid1',
        assetOrigin: 'existing',
        propertyValues: { max_import_power_kw: 800, max_export_power_kw: 100 },
        position: { x: 1, y: 1 },
        economics: null,
      },
      {
        id: 'v180-econ-hp',
        prototypeId: 'ies.device.heat_pump',
        name: 'hp1',
        assetOrigin: 'new',
        propertyValues: { rated_heat_kw: 500 },
        predefinedInterfaces: { cop: { mode: 'constant', value: 3.5 } },
        position: { x: 4, y: 1 },
        economics: null,
      },
    ],
    () => [
      {
        id: 'v180-econ-conn', unit: 'model', type: 'model.upsert_connection',
        payload: {
          name: 'grid1-to-hp1',
          from_device: 'grid1',
          from_port: 'electricity_import',
          to_device: 'hp1',
          to_port: 'electricity_in',
        },
      },
    ],
  )
  await api.close()

  const context = await browser.newContext()
  const page = await context.newPage()
  const session = await createSession(page, username, password)
  await page.goto(`/projects/${pid}/model`)
  return { page, context, session, pid }
}

test('1.8.0 device-bound economics GUI: existing tariffs + non-convex warning + new construction/maintenance + reload + clear', async ({ browser }) => {
  const { page, context, session, pid } = await openEconomicsProject(browser)

  // 1.8.0 侧边导航栏已移除独立“经济绑定 / Bindings”入口
  await expect(page.locator(`a[href="/projects/${pid}/bindings"]`)).toHaveCount(0)

  // 1) 存量设备 grid1：物理参数与经济参数分选项卡呈现；仅列出已连接单向端口、自动推导买/卖方向且无 hex 输入框
  await page.getByText('grid1', { exact: true }).first().click()
  await expect(page.locator('#mp-device-sidebar-tab-physical')).toHaveAttribute('aria-selected', 'true')
  const econPanel = page.getByTestId('mp-device-economics')
  await expect(econPanel).toBeHidden()
  await page.locator('#mp-device-sidebar-tab-economics').click()
  await expect(econPanel).toBeVisible({ timeout: 30_000 })
  await expect(page.locator('#mp-cons-add-btn')).toHaveCount(0)
  await expect(page.locator('#mp-maint-add-btn')).toHaveCount(0)

  // 仅已连接的 electricity_import 可添加计价，未连接的 electricity_export 不出现在下拉中
  const addPortOptions = await page.locator('#mp-tariff-add-port option').evaluateAll((opts) =>
    opts.map((o) => (o as HTMLOptionElement).value),
  )
  expect(addPortOptions).toEqual(['electricity_import'])
  await page.locator('#mp-tariff-add-port').selectOption('electricity_import')
  await page.locator('#mp-tariff-add-btn').click()
  await expect(page.getByTestId('mp-tariff-electricity_import')).toBeVisible()
  // 自动推导方向为只读标签（out -> 购入），不渲染方向下拉框
  await expect(page.getByTestId('mp-tariff-dir-electricity_import')).toContainText(/购入|Purchase/)
  await expect(page.locator('#mp-tariff-dir-electricity_import')).toHaveCount(0)
  await expect(page.locator('#mp-tariff-cat-electricity_import')).toHaveValue('')
  await page.locator('#mp-tariff-cat-electricity_import').selectOption('op_elec')

  const pricingKind = econPanel.getByRole('combobox', { name: '计价方式' })
  await expect(pricingKind.getByRole('option')).toHaveText([
    '固定单价', '分时价格序列（全运营期 CSV）', '月度阶梯计价（按月累计用能分档）',
  ])

  // 切换到分时价格序列：仅展示下拉绑定控件（无 64-hex 文本框）
  await pricingKind.selectOption('time_series')
  await expect(econPanel.getByText(/绑定一条全运营期价格 CSV 序列/)).toBeVisible()
  await expect(page.locator('#mp-tariff-ts-pick-electricity_import')).toBeVisible()
  await expect(page.locator('#mp-tariff-ts-ref-electricity_import')).toHaveCount(0)

  // 切换到月度阶梯计价，配置递减购入单价（非凸）并验证阈值/单价单位可编辑 → 弹出非凸 MILP 求解性能警告
  await pricingKind.selectOption('monthly_tiered')
  await expect(econPanel.getByText(/按自然月累计.*末档无上限/)).toBeVisible()
  await page.getByLabel('electricity_import tier 1 threshold unit').fill('MWh')
  await page.getByLabel('electricity_import tier 1 unit').fill('CNY/MWh')
  await page.getByLabel('electricity_import tier 2 unit').fill('CNY/MWh')
  await page.getByLabel('electricity_import tier 1 price').fill('900')
  await page.getByLabel('electricity_import tier 2 price').fill('500')
  await expect(econPanel).toContainText(/非凸阶梯单价|Non-convex tiered prices/i)

  // 切回常量单价 0.7 CNY/kWh 并开启按月最大容量收费 30 CNY/kW
  await pricingKind.selectOption('constant')
  await expect(econPanel.getByText('全运营期采用同一固定单价。')).toBeVisible()
  await page.locator('#mp-tariff-const-val-electricity_import').fill('0.7')
  await page.locator('#mp-tariff-mcc-toggle-electricity_import').check()
  await page.locator('#mp-tariff-mcc-rate-electricity_import').fill('30')
  await expect(page.locator('#mp-tariff-mcc-cat-electricity_import')).toHaveCount(0)
  await expect(page.getByText(/默认自动继承上方端口财税科目|inherit.*port/i)).toBeVisible()

  // 延迟真实 PUT 校验在途按钮锁定（不 mock 响应）
  let releaseSave!: () => void
  let signalSave!: () => void
  const saveGate = new Promise<void>((resolve) => { releaseSave = resolve })
  const saveStarted = new Promise<void>((resolve) => { signalSave = resolve })
  const draftPath = `/api/projects/${pid}/draft`
  await page.route(`**${draftPath}`, async (route) => {
    if (route.request().method() === 'PUT') {
      signalSave()
      await saveGate
    }
    await route.continue()
  })
  await page.locator('#mp-econ-save').click()
  await saveStarted
  await expect(page.locator('#mp-tariff-const-val-electricity_import')).toBeDisabled()
  releaseSave()
  await expect(econPanel.getByText(/经济参数已保存|Economics saved/)).toBeVisible({ timeout: 15_000 })
  await page.unroute(`**${draftPath}`)

  // 2) 新建设备 hp1：仅展示 construction[] 与 maintenance[]（无 energy_tariffs），验证 Form <-> YAML 与保存
  await page.getByText('hp1', { exact: true }).first().click()
  await expect(page.locator('#mp-tariff-add-btn')).toHaveCount(0)
  await page.locator('#mp-cons-add-btn').click()
  await expect(econPanel.getByText('建设费 #1')).toBeVisible()
  await expect(page.locator('#mp-cons-id-0')).toHaveCount(0)
  await expect(page.getByTestId('mp-cons-cat-0-summary')).toContainText('设备购置')
  await page.getByTestId('mp-cons-cat-0-change').click()
  await expect(page.locator('#mp-cons-cat-0')).toHaveValue('cap_equip')
  await expect(page.locator('#mp-cons-cat-0 option:checked')).toHaveText('设备购置')
  await expect(econPanel.getByText(/计费基准（固定造价 \/ 按规模乘算）|Billing basis/)).toBeVisible()
  const consProp0 = page.getByLabel('construction[0].linear[0].property')
  await expect(consProp0.getByRole('option', { name: /固定造价（不乘任何参数）|Fixed cost/ })).toHaveAttribute('value', '')
  const ratedHeat = { label: '额定供热功率 (kW)' }
  await consProp0.selectOption(ratedHeat)
  await expect(page.getByLabel('construction[0].linear[0].unit')).toHaveValue('CNY/kW')
  await page.getByLabel('construction[0].linear[0].value').fill('2800')

  await page.locator('#mp-maint-add-btn').click()
  await page.locator('#mp-maint-cat-0').selectOption('op_maint')
  await expect(econPanel.getByText(/计费基准（固定年费/)).toBeVisible()
  await page.getByLabel('maintenance[0].property').selectOption(ratedHeat)
  await expect(page.getByLabel('maintenance[0].unit_cost.unit')).toHaveValue('CNY/kW/a')
  await page.getByLabel('maintenance[0].unit_cost.value').fill('28')

  await page.locator('#mp-maint-add-btn').click()
  await page.locator('#mp-maint-kind-1').selectOption('interface_flow')
  await page.locator('#mp-maint-cat-1').selectOption('op_maint')
  await page.getByLabel('maintenance[1].interface').selectOption('electricity_in')
  await expect(page.getByLabel('maintenance[1].unit_cost.unit')).toHaveValue('CNY/kWh')
  await page.getByLabel('maintenance[1].aggregation').selectOption('sum_positive')
  await expect(page.getByLabel('maintenance[1].unit_cost.unit')).toHaveValue('CNY/kW')
  await page.getByLabel('maintenance[1].aggregation').selectOption('integrate_positive')
  await expect(page.getByLabel('maintenance[1].unit_cost.unit')).toHaveValue('CNY/kWh')
  await page.getByLabel('maintenance[1].unit_cost.value').fill('0.008')

  // 逐年维护(annual_series)：校验逐键输入多位年份不串行重排、重复年份拒绝覆盖原记录 + 支持单年份删除
  await page.locator('#mp-maint-add-btn').click()
  await page.locator('#mp-maint-kind-2').selectOption('annual_series')
  for (const title of ['年度固定维护 #1', '指定年大修维护 #1', '按流量变动维护 #1']) {
    await expect(econPanel.getByText(title)).toBeVisible()
  }
  await page.locator('#mp-maint-cat-2').selectOption('cap_equip')
  await expect(econPanel.getByText(/计费基准（按年固定金额/)).toBeVisible()
  const seriesBasis = page.getByLabel('maintenance[2].property')
  await seriesBasis.selectOption(ratedHeat)
  await expect(seriesBasis).toHaveValue('rated_heat_kw')
  await expect(page.getByLabel('maintenance[2].schedule[1].unit')).toHaveValue('CNY/kW')
  const language = page.getByRole('button', { name: /语言|Language/i })
  await language.click()
  await expect(seriesBasis.getByRole('option', { name: 'Rated heating power (kW)' })).toHaveAttribute('value', 'rated_heat_kw')
  await expect(seriesBasis).toHaveValue('rated_heat_kw')
  await language.click()
  await seriesBasis.selectOption({ label: '按年固定金额（不乘任何参数）' })
  await expect(page.getByLabel('maintenance[2].schedule[1].unit')).toHaveValue('CNY')
  const y1Input = page.getByLabel('maintenance[2].year[1]', { exact: true })
  await y1Input.fill('2')
  await y1Input.press('Enter')
  await page.getByLabel('maintenance[2].schedule[2].value').fill('12000')
  await page.getByRole('button', { name: /\+ 添加运营年|\+ Add year/ }).click()
  const y3Input = page.getByLabel('maintenance[2].year[3]', { exact: true })
  await y3Input.fill('5')
  await y3Input.press('Enter')
  await page.getByLabel('maintenance[2].schedule[5].value').fill('25000')
  // 真实逐键输入：在 {2: 12000, 5: 25000} 下选中第 5 年逐键输入 "10" 并提交，不得因键重排串改第 2 年
  const y5Input = page.getByLabel('maintenance[2].year[5]', { exact: true })
  await y5Input.click()
  await y5Input.selectText()
  await y5Input.pressSequentially('10')
  await y5Input.press('Enter')
  await expect(page.getByLabel('maintenance[2].schedule[2].value')).toHaveValue('12000')
  await expect(page.getByLabel('maintenance[2].schedule[10].value')).toHaveValue('25000')
  // 将第 2 年改为已存在的第 10 年：失焦/回车必须报错提示冲突且保留原有第 2 年与第 10 年记录
  const y2Input = page.getByLabel('maintenance[2].year[2]', { exact: true })
  await y2Input.fill('10')
  await y2Input.press('Enter')
  await expect(econPanel.getByRole('alert')).toContainText(/运营年 10 已存在|Operating year 10 already exists/)
  await expect(page.getByLabel('maintenance[2].schedule[10].value')).toHaveValue('25000')
  await expect(page.getByLabel('maintenance[2].schedule[2].value')).toHaveValue('12000')
  // 删除第 2 年，仅保留第 10 年 (25000)
  await page.getByRole('button', { name: 'remove maintenance[2].year[2]', exact: true }).click()
  await expect(page.getByLabel('maintenance[2].schedule[10].value')).toHaveValue('25000')
  await expect(page.getByLabel('maintenance[2].schedule[2].value')).toHaveCount(0)

  // 切换到 YAML 模式确认可无损查看并保存
  await page.getByTestId('mp-econ-mode-yaml').click()
  const yamlText = await page.locator('#mp-econ-yaml').inputValue()
  expect(yamlText).toContain('capex_1')
  expect(yamlText).toContain('maint_const_1')
  expect.soft(yamlText).toContain('maint_flow_1')
  expect.soft(yamlText).toContain('maint_series_1')
  await page.locator('#mp-econ-save').click()
  await expect(econPanel.getByText(/经济参数已保存|Economics saved/)).toBeVisible({ timeout: 15_000 })

  // 3) 持久化核验与页面刷新回读
  const saved = await page.request.get(`/api/projects/${pid}`)
  expect(saved.ok()).toBe(true)
  const devices: Array<Record<string, any>> = (await saved.json()).draft.content.model.devices
  const savedGrid = devices.find((d) => d.name === 'grid1')!
  const savedHp = devices.find((d) => d.name === 'hp1')!
  expect(savedGrid.economics.energy_tariffs.electricity_import).toMatchObject({
    direction: 'purchase',
    tax_category: 'op_elec',
    pricing: { kind: 'constant', value: { value: '0.7', unit: 'CNY/kWh' } },
    max_capacity_charge: { rate: { value: '30', unit: 'CNY/kW' } },
  })
  expect(savedGrid.economics.energy_tariffs.electricity_import.max_capacity_charge).not.toHaveProperty('tax_category')
  expect(savedHp.economics.construction).toEqual([
    {
      id: 'capex_1',
      tax_category: 'cap_equip',
      linear: [{ property: 'rated_heat_kw', unit_cost: { value: '2800', unit: 'CNY/kW' } }],
    },
  ])
  expect(savedHp.economics.maintenance).toHaveLength(3)
  expect(savedHp.economics.maintenance[0].property).toBe('rated_heat_kw')
  expect(savedHp.economics.maintenance[2]).not.toHaveProperty('property')
  expect(savedHp.economics.maintenance[2].schedule).toEqual({
    '10': { value: '25000', unit: 'CNY' },
  })

  // 首次保存后该条目即有持久化身份。同一侧栏继续改类型也必须保留它。
  const savedIds = savedHp.economics.maintenance.map((item: { id: string }) => item.id)
  expect(savedIds).toEqual(['maint_const_1', 'maint_flow_1', 'maint_series_1'])
  await page.getByTestId('mp-econ-mode-form').click()
  await page.locator('#mp-maint-kind-0').selectOption('interface_flow')
  await page.getByLabel('maintenance[0].interface').selectOption('electricity_in')
  await page.getByLabel('maintenance[0].unit_cost.value').fill('0.008')
  await page.getByLabel('maintenance[0].unit_cost.unit').fill('CNY/kWh')
  await page.locator('#mp-econ-save').click()
  await expect(econPanel.getByText(/经济参数已保存|Economics saved/)).toBeVisible()
  const updated = await page.request.get(`/api/projects/${pid}`)
  expect(updated.ok()).toBe(true)
  const updatedDevices: typeof devices = (await updated.json()).draft.content.model.devices
  const updatedItems = updatedDevices.find((d) => d.name === 'hp1')!.economics.maintenance
  expect(updatedItems[0].kind).toBe('interface_flow')
  expect.soft(updatedItems.map((item: { id: string }) => item.id)).toEqual(savedIds)

  await page.reload()
  await page.getByText('grid1', { exact: true }).first().click()
  await page.locator('#mp-device-sidebar-tab-economics').click()
  // 无 default_tax_categories 的旧配置下，已配合法财税科目默认折叠为摘要行
  await expect(page.getByTestId('mp-tariff-cat-electricity_import-summary')).toContainText('电力购售')
  await expect(page.locator('#mp-tariff-cat-electricity_import')).toHaveCount(0)
  await econPanel.getByRole('button', { name: '更改', exact: true }).click()
  await expect(econPanel.getByLabel('electricity_import tax category')).toHaveValue('op_elec')
  await econPanel.getByRole('button', { name: '收起', exact: true }).click()
  await expect(page.getByTestId('mp-tariff-cat-electricity_import-summary')).toContainText('电力购售')
  await expect(page.locator('#mp-tariff-cat-electricity_import')).toHaveCount(0)
  await expect(page.locator('#mp-tariff-const-val-electricity_import')).toHaveValue('0.7')
  await expect(page.locator('#mp-tariff-mcc-rate-electricity_import')).toHaveValue('30')

  // 4) 清空 grid1 经济参数并刷新验证
  await page.locator('#mp-econ-clear').click()
  await expect(econPanel.getByText(/已清空经济参数|Economics cleared/)).toBeVisible({ timeout: 15_000 })
  await page.reload()
  await page.getByText('grid1', { exact: true }).first().click()
  await page.locator('#mp-device-sidebar-tab-economics').click()
  await expect(page.getByTestId('mp-tariff-electricity_import')).toHaveCount(0)

  session.assertNoErrors()
  await context.close()
})

function routedProfile(id: string, replacement = false) {
  const profile = financeProfile(id)
  const cats = profile.tax_categories as Record<string, Record<string, unknown>>
  const electricity = { ...cats.op_elec, usage: 'energy', carriers: ['electricity'] }
  const powerId = replacement ? 'new_power' : 'op_elec'
  const overhaulId = replacement ? 'new_repair' : 'repair'
  return {
    ...profile,
    profile: {
      ...profile.profile as Record<string, unknown>,
      price_basis: replacement ? 'tax_exclusive' : 'tax_inclusive',
    },
    tax_categories: {
      [powerId]: electricity,
      other: { ...electricity, display_name: '第二电力' },
      op_heat: { ...cats.op_heat, usage: 'energy', carriers: ['heat'] },
      op_maint: { ...cats.op_maint, usage: 'maintenance' },
      cap_equip: cats.cap_equip,
      [overhaulId]: { ...cats.cap_equip, display_name: '大修资本' },
    },
    default_tax_categories: {
      energy_by_carrier: { electricity: powerId },
      maintenance: 'op_maint',
      overhaul: overhaulId,
    },
  }
}

test('切换预设后按最新适用域确认设备科目，应用映射保留未保存的覆盖文档', async ({ browser }) => {
  const { page, context, session, pid } = await openEconomicsProject(browser, id => routedProfile(id))
  const saveEconomics = async () => {
    await page.locator('#mp-econ-save').click()
    await expect(page.getByTestId('mp-device-economics').getByText(/经济参数已保存/)).toBeVisible()
  }
  await page.getByText('grid1', { exact: true }).first().click()
  await page.locator('#mp-device-sidebar-tab-economics').click()
  await page.locator('#mp-tariff-add-port').selectOption('electricity_import')
  await page.locator('#mp-tariff-add-btn').click()
  await expect(page.getByTestId('mp-tariff-cat-electricity_import-summary')).toContainText('电力购售')
  await page.getByTestId('mp-tariff-cat-electricity_import-change').click()
  const options = page.locator('#mp-tariff-cat-electricity_import option:not([value=""])')
  expect((await options.allTextContents()).sort()).toEqual(['电力购售', '第二电力'].sort())
  await page.locator('#mp-tariff-const-val-electricity_import').fill('0.72')
  await saveEconomics()
  await page.getByText('hp1', { exact: true }).first().click()
  await page.locator('#mp-maint-add-btn').click()
  await expect(page.getByTestId('mp-maint-cat-0-summary')).toContainText('运维服务')
  await page.locator('#mp-maint-kind-0').selectOption('annual_series')
  await expect(page.getByTestId('mp-maint-cat-0-summary')).toContainText('大修资本')
  await page.getByLabel('maintenance[0].schedule[1].value').fill('300')
  await saveEconomics()

  const readDevices = async () => {
    const project = await requestJson(page.request, 'GET', `/api/projects/${pid}`)
    return project.draft.content.model.devices as Array<Record<string, any>>
  }
  const initial = await readDevices()
  const profileId = uniqueName('replacement')
  await page.goto(`/projects/${pid}/finance`)
  await page.locator('#finance-profile-doc').fill(JSON.stringify(routedProfile(profileId, true)))
  await page.getByRole('button', { name: /^登记$/ }).click()
  await expect(page.getByText(/登记成功/).first()).toBeVisible()
  await page.locator('#finance-profile-select').selectOption(profileId)
  await page.getByRole('button', { name: /引用\/切换/ }).click()
  await expect(page.getByText(/含税口径已从\s*含税价\s*切换为\s*不含税价/)).toBeVisible()
  const grid = page.getByTestId('finance-pending-row-grid1:tariff:electricity_import')
  const hp = page.getByTestId('finance-pending-row-hp1:maint:0')
  await expect(grid.locator('select')).toHaveValue('new_power')
  await expect(hp.locator('select')).toHaveValue('new_repair')
  expect(await readDevices()).toEqual(initial)

  // 旧科目失效时，侧栏应直接展开并保留原值，等待显式确认。
  const model = await context.newPage()
  await model.goto(`/projects/${pid}/model`)
  await model.getByText('grid1', { exact: true }).first().click()
  await model.locator('#mp-device-sidebar-tab-economics').click()
  const panel = model.getByTestId('mp-device-economics')
  await expect(panel.getByText(/当前科目「op_elec」在当前预设下缺失或不适用/)).toBeVisible()
  await expect(panel.getByLabel('electricity_import tax category')).toHaveValue('op_elec')
  await expect(panel.getByRole('button', { name: '收起', exact: true })).toHaveCount(0)
  await model.close()

  await grid.locator('select').selectOption('other')
  const doc = page.locator('#finance-overrides-doc')
  const edits = JSON.stringify({
    schema: 'ies.finance-overrides', schema_version: '1.0.0', profile_ref: { id: profileId },
    tax_categories: { other: { carriers: ['heat'] } },
  })
  await doc.fill(edits)
  await hp.getByRole('button', { name: '应用' }).click()
  await expect(hp).toHaveCount(0)
  await expect(grid.locator('select')).toHaveValue('other')
  expect.soft(await doc.inputValue()).toBe(edits)

  // 独立验证保存覆盖后的候选变化，即使上一步丢失草稿也重新填入相同文档。
  await doc.fill(edits)
  await page.getByRole('button', { name: /保存覆盖/ }).click()
  await expect(page.getByText(/覆盖已保存/).first()).toBeVisible()
  await expect(grid.locator('option[value="other"]')).toHaveCount(0)
  await page.getByTestId('finance-apply-all-recommended').click()
  await expect(page.getByText(/已更新 1 项/)).toBeVisible()
  const final = await readDevices()
  const tariff = final.find(d => d.name === 'grid1')!.economics.energy_tariffs.electricity_import
  expect.soft(tariff.tax_category).toBe('new_power')
  expect(tariff.pricing.value).toEqual({ value: '0.72', unit: 'CNY/kWh' })
  const original = initial.find(d => d.name === 'hp1')!.economics.maintenance[0]
  expect(final.find(d => d.name === 'hp1')!.economics.maintenance[0]).toEqual({
    ...original, tax_category: 'new_repair',
  })
  expect(await grid.count()).toBe(0)
  session.assertNoErrors()
  await context.close()
})
