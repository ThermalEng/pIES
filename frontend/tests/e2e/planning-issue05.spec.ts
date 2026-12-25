// ISSUE-05: public PlanningConfig UI; only account/project/finance prerequisites
// are seeded through API. Planning read, edit, save, reload, and conflict use real GUI.
import { test, expect, type APIRequestContext } from '@playwright/test'
import { createSession, attachTab, uniqueName, strongPassword } from './fixtures'
import { createEngineer, loginToken, requestJson } from './setup/api'
import { cloneAndConfigureDevices } from './setup/devices'
import { scaffoldProject } from './financial-scaffold'
import { financeProfile } from './setup/finance'

test('planning editor: new revision, readback, last-write-wins', async ({ browser }) => {
  const username = uniqueName('planning-ui')
  const password = strongPassword('Init')
  const projectName = uniqueName('Planning GUI acceptance')
  const profileId = uniqueName('plan-profile')
  const apiContext = await browser.newContext({ baseURL: process.env.E2E_APP_URL ?? 'http://web:80' })
  await createEngineer(apiContext.request, username, password)
  const token = await loginToken(apiContext.request, username, password)
  const created = await requestJson(apiContext.request, 'POST', '/api/projects', {
    name: projectName, baseline_resolution: '1h', baseline_start_year: 2026, baseline_operation_years: 1, baseline_scenario_mode: 'single',
  }, token)
  const projectId = created.project.id as number
  await requestJson(apiContext.request, 'POST', '/api/finance-profiles', {
    finance_profile: financeProfile(profileId),
  }, token)
  await requestJson(apiContext.request, 'PUT', '/api/projects/' + projectId + '/finance-profile', {
    profile_ref: { id: profileId },
  }, token)
  await cloneAndConfigureDevices(apiContext.request, projectId, token, [{
    prototypeId: 'ies.device.heat_pump', name: 'hp1', assetOrigin: 'new',
    propertyValues: { rated_heat_kw: 100 },
  }])
  await apiContext.close()

  const context = await browser.newContext()
  const page = await context.newPage()
  const session = await createSession(page, username, password)
  // attachTab replaces the harness callback; retain the main tab monitor separately.
  const assertMainErrors = session.assertNoErrors
  await page.goto('/projects/' + projectId + '/planning')
  await expect(page.getByText(/尚未保存规划配置|No saved planning configuration/)).toBeVisible()
  await expect(page.getByRole('button', { name: /NPV/ })).toHaveAttribute('aria-pressed', 'true')
  await page.getByRole('button', { name: /自定义目标表达式|Custom Objective/ }).click()
  await page.locator('#planning-sense').selectOption('maximize')
  await page.locator('#planning-expression').fill('system.after_tax_npv')
  await page.getByRole('button', { name: /添加规划变量|Add variable/ }).click()
  await page.locator('[id^="planning-var-device-"]').selectOption('hp1')
  await page.locator('select[id^="planning-var-param-"]').selectOption('rated_heat_kw')
  await page.locator('input[id^="planning-var-lower-"]').fill('50')
  await page.locator('input[id^="planning-var-upper-"]').fill('1000')
  await expect(page.locator('select[id^="planning-var-param-"] option:checked')).toContainText('kW')
  await expect(page.getByLabel(/选择高级自定义约束作用域|Advanced constraint scope/)).toHaveCount(0)
  await page.getByRole('button', { name: /添加高级自定义约束|Add Custom Constraint/ }).click()
  await expect(page.getByLabel(/选择高级自定义约束作用域|Advanced constraint scope/)).toBeVisible()
  await page.getByRole('button', { name: '取消', exact: true }).click()
  await expect(page.getByLabel(/选择高级自定义约束作用域|Advanced constraint scope/)).toHaveCount(0)
  await page.getByRole('button', { name: /添加高级自定义约束|Add Custom Constraint/ }).click()
  await page.getByLabel(/选择高级自定义约束作用域|Advanced constraint scope/).selectOption('custom_scalar')
  await expect(page.getByLabel(/选择高级自定义约束作用域|Advanced constraint scope/)).toHaveCount(0)
  await page.locator('textarea[id^="planning-con-expression-"]').fill('1 <= 2')
  // Hold the real PUT at the browser transport boundary. No response mocking:
  // edits (including adding/removing rows) must be blocked until it completes.
  let releaseSave!: () => void
  let saveIntercepted!: () => void
  const saveGate = new Promise<void>((resolve) => { releaseSave = resolve })
  const saveStarted = new Promise<void>((resolve) => { saveIntercepted = resolve })
  const planningPath = '/api/projects/' + projectId + '/planning-config'
  const planningRoute = '**' + planningPath
  await page.route(planningRoute, async (route) => {
    if (route.request().method() === 'PUT') {
      saveIntercepted()
      await saveGate
    }
    await route.continue()
  })
  await page.getByRole('button', { name: /保存规划配置|Save planning config/ }).click()
  await saveStarted
  await expect(page.locator('#planning-expression')).toBeDisabled()
  await expect(page.locator('input[id^="planning-var-lower-"]')).toBeDisabled()
  await expect(page.locator('textarea[id^="planning-con-expression-"]')).toBeDisabled()
  await expect(page.getByRole('button', { name: /添加规划变量|Add variable/ })).toBeDisabled()
  await expect(page.getByRole('button', { name: /添加高级自定义约束|Add Custom Constraint/ })).toBeDisabled()
  releaseSave()
  await expect(page.getByText(/规划配置已保存 revision v1|Planning config saved, revision v1/)).toBeVisible()
  await page.unroute(planningRoute)
  await expect(page.getByRole('button', { name: /NPV/ })).toBeEnabled()

  const response = await page.request.get('/api/projects/' + projectId + '/planning-config')
  const body = await response.json()
  expect(body.planning_config.objective).toEqual({ sense: 'maximize', expression: 'system.after_tax_npv' })
  expect(body.planning_config.variables.var_1).toEqual({
    device_ref: 'hp1', parameter: 'rated_heat_kw', lower_bound: '50', upper_bound: '1000', unit: 'kW',
  })
  expect(body.planning_config.constraints.custom_scalar_1).toEqual({ type: 'scalar_relation', expression: '1 <= 2', enabled: true })

  await page.reload()
  await expect(page.getByRole('button', { name: /NPV/ })).toHaveAttribute('aria-pressed', 'true')
  const second = await context.newPage()
  attachTab(session, second)
  const assertSecondErrors = session.assertNoErrors
  await second.goto('/projects/' + projectId + '/planning')
  await expect(second.getByRole('button', { name: /NPV/ })).toHaveAttribute('aria-pressed', 'true')
  await second.getByRole('button', { name: /自定义目标表达式|Custom Objective/ }).click()
  await expect(second.locator('#planning-expression')).toHaveValue('system.after_tax_npv')
  // The general editor no longer asks for IDs or a backend type. Existing
  // user-supplied constraint & variable IDs remain editable via YAML.
  await second.getByRole('button', { name: /完整 YAML 文档|Full YAML document/ }).click()
  const document = second.locator('#planning-yaml')
  await document.fill((await document.inputValue())
    .replace('var_1:', 'capacity:').replace('custom_scalar_1:', 'max_carbon:'))
  await second.getByRole('button', { name: /表单编辑|Form editor/ }).click()
  await second.locator('input[id^="planning-var-upper-"]').fill('900')
  await second.getByRole('button', { name: /保存规划配置|Save planning config/ }).click()
  await expect(second.getByText(/revision v2/).first()).toBeVisible()
  const { planning_config: legacy } = await (await second.request.get(planningPath)).json()
  expect(legacy.variables.capacity).toEqual({ ...body.planning_config.variables.var_1, upper_bound: '900' })
  expect(legacy.constraints.max_carbon).toEqual({ type: 'scalar_relation', expression: '1 <= 2', enabled: true })
  await second.close()

  await page.locator('input[id^="planning-var-lower-"]').fill('60')
  await page.getByRole('button', { name: /保存规划配置|Save planning config/ }).click()
  await expect(page.getByText(/revision v3/).first()).toBeVisible()
  await page.reload()
  await expect(page.locator('input[id^="planning-var-lower-"]')).toHaveValue('60')
  assertMainErrors([
    { method: 'GET', path: planningPath, status: 404, times: 1 },
  ])
  assertSecondErrors()
  await context.close()
})

async function planningFixture(request: APIRequestContext) {
  const user = uniqueName('es-planning')
  const password = strongPassword('Init')
  await createEngineer(request, user, password)
  const token = await loginToken(request, user, password)
  const pid = await scaffoldProject(requestJson, request, token, uniqueName('plan'), uniqueName('plan-fin'))
  return { user, password, token, pid }
}

test('规划约束按实际单位精确回读，切换启用不改变工程限值', async ({ page, request }) => {
  const { user: username, password, pid } = await planningFixture(request)
  const session = await createSession(page, username, password)
  await page.goto(`/projects/${pid}/planning`)
  const yaml = page.getByRole('button', { name: /完整 YAML 文档|Full YAML document/ })
  await yaml.click()
  const editor = page.locator('#planning-yaml')
  await editor.fill(`objective:
  sense: maximize
  expression: system.after_tax_npv
variables:
  hp_cap:
    device_ref: hp1
    parameter: rated_heat_kw
    unit: kW
constraints:
  legacy_heat:
    type: step_relation
    references:
      heat:
        instance: hp1
        interface: heat_out
    expression: heat[t] <= 1 MW
    enabled: true
  legacy_cap:
    type: scalar_relation
    expression: hp_cap <= 2 MW
    enabled: true
`)
  await page.getByRole('button', { name: /表单编辑|Form editor/ }).click()
  const switches = page.getByRole('checkbox', { name: /^启用$|^禁用$/ })
  await expect(switches).toHaveCount(2)
  for (const toggle of await switches.all()) {
    await toggle.uncheck()
    await toggle.check()
  }
  await yaml.click()
  const restored = await editor.inputValue()
  expect.soft(restored).toContain('heat[t] <= 1 MW')
  expect.soft(restored).toContain('hp_cap <= 2 MW')
  session.assertNoErrors()
})

test('逐时刻插入器只提供合法作用域，端口别名避开已存在的规划变量', async ({ page, request }) => {
  const { user, password, pid } = await planningFixture(request)
  const session = await createSession(page, user, password)
  await page.goto(`/projects/${pid}/planning`)
  const yaml = page.getByRole('button', { name: /完整 YAML 文档|Full YAML document/ })
  await yaml.click()
  const editor = page.locator('#planning-yaml')
  await editor.fill((await editor.inputValue()).replace('hp_cap:', 'p1:'))
  await page.getByRole('button', { name: /表单编辑|Form editor/ }).click()
  await page.getByRole('button', { name: /添加高级自定义约束/ }).click()
  await page.getByLabel('选择高级自定义约束作用域').selectOption('custom_step')
  const categories = page.getByLabel('变量类别').getByRole('option')
  await expect(categories).toHaveText(['端口实时流量 [t]', '待优化装机规模', '步长时间 (step_duration)'])
  const expr = page.locator('textarea[id^="planning-con-expression-"]')
  await expr.fill('<= p1')
  await expr.press('Home')
  await page.getByLabel('选择设备', { exact: true }).selectOption('hp1')
  await page.getByLabel('选择端口', { exact: true }).selectOption('heat_out')
  await page.getByRole('button', { name: '插入', exact: true }).click()
  await expect(expr).toBeFocused()
  const match = /^(\w+)\[t\] <= p1$/.exec(await expr.inputValue())
  expect(match).toBeTruthy()
  const alias = match![1]
  expect.soft(alias).not.toBe('p1')
  await yaml.click()
  const doc = await editor.inputValue()
  expect(doc).toContain('p1:')
  expect(doc).toContain(`${alias}:`)
  expect(doc).toContain('instance: hp1')
  expect(doc).toContain('interface: heat_out')
  const save = page.waitForResponse(r => r.url().endsWith('/planning-config') && r.request().method() === 'PUT')
  await page.getByRole('button', { name: /保存规划配置/ }).click()
  const response = await save
  expect(response.status(), await response.text()).toBe(200)
  session.assertNoErrors()
})

test('预设目标与常用约束保存实际设备分量，装机配比补齐时间单位', async ({ page, request }) => {
  const { user, password, pid, token } = await planningFixture(request)
  await cloneAndConfigureDevices(request, pid, token, [{
    prototypeId: 'ies.device.battery', name: 'bat', assetOrigin: 'new', economics: null,
    propertyValues: { capacity_kwh: 200, rated_power_kw: 100 },
  }])
  const session = await createSession(page, user, password)
  await page.goto(`/projects/${pid}/planning`)
  await expect(page.getByRole('button', { name: /全周期总成本最小/ })).toHaveAttribute('aria-pressed', 'true')
  await page.getByRole('button', { name: /初始建设总投资最小/ }).click()
  for (const parameter of ['capacity_kwh', 'rated_power_kw']) {
    await page.getByRole('button', { name: /添加规划变量/ }).click()
    await page.locator('select[id^="planning-var-device-"]').last().selectOption('bat')
    const params = page.getByLabel('待优化规模参数').last()
    if (parameter === 'rated_power_kw') await expect(params.locator('option[value="capacity_kwh"]')).toHaveCount(0)
    await params.selectOption(parameter)
  }
  await expect(page.getByLabel('选择常用工程约束类型')).toHaveCount(0)
  await page.getByRole('button', { name: /添加常用工程约束/ }).click()
  await expect(page.getByLabel('选择常用工程约束类型')).toBeVisible()
  await page.getByRole('button', { name: '取消', exact: true }).click()
  await expect(page.getByLabel('选择常用工程约束类型')).toHaveCount(0)
  const add = async (kind: string) => {
    await page.getByRole('button', { name: /添加常用工程约束/ }).click()
    await page.getByLabel('选择常用工程约束类型').selectOption(kind)
    await expect(page.getByLabel('选择常用工程约束类型')).toHaveCount(0)
  }
  await add('capex_limit')
  await page.getByLabel('上限金额').fill('1200000')
  await add('purchase_limit')
  await page.getByLabel('上限金额').last().fill('350000')
  await add('scale_sum')
  await expect(page.getByText('（勾选规模后显示单位）')).toBeVisible()
  await page.getByRole('checkbox', { name: /待优化规模 #1 · hp1/ }).check()
  await expect(page.getByRole('checkbox', { name: /待优化规模 #2 · bat/ })).toBeDisabled()
  await page.getByRole('checkbox', { name: /待优化规模 #3 · bat/ }).check()
  await page.getByLabel('限额数值').fill('500')
  await add('scale_ratio')
  await expect(page.getByLabel('规模 A').locator('option[value="var_1"]')).toContainText('bat')
  await expect(page.getByLabel('规模 B').locator('option[value="var_2"]')).toContainText('bat')
  await page.getByLabel('规模 A').selectOption('var_1')
  await page.getByLabel('规模 B').selectOption('var_2')
  await page.getByLabel('配比系数').fill('3')
  await add('port_limit')
  await page.getByLabel('选择设备', { exact: true }).selectOption('hp1')
  await page.getByLabel('选择端口', { exact: true }).selectOption('heat_out')
  await page.getByLabel('限值', { exact: true }).fill('450')
  await page.getByRole('button', { name: /保存规划配置/ }).click()
  await expect(page.getByText(/revision v2/).first()).toBeVisible()
  const { planning_config: saved } = await requestJson(request, 'GET', `/api/projects/${pid}/planning-config`, undefined, token)
  expect(saved.objective).toEqual({ sense: 'minimize', expression: 'hp1__construction' })
  expect(saved.constraints).toMatchObject({
    capex_limit_1: { type: 'scalar_relation', expression: 'hp1__construction <= 1200000 CNY' },
    purchase_limit_1: { type: 'scalar_relation', expression: 'grid1__electricity_import__energy_purchase <= 350000 CNY' },
    scale_sum_1: { type: 'scalar_relation', expression: 'hp_cap + var_2 <= 500 kW' },
    scale_ratio_1: { type: 'scalar_relation', expression: 'var_1 >= 3 h * var_2' },
    port_limit_1: { type: 'step_relation', expression: 'p1[t] <= 450 kW', references: { p1: { instance: 'hp1', interface: 'heat_out' } } },
  })
  await page.reload()
  await expect(page.getByLabel('配比系数')).toHaveValue('3')
  await expect(page.getByLabel('限值', { exact: true })).toHaveValue('450')
  session.assertNoErrors()
})

test('规划页保存报错按当前约束卡片编号定位，保留旧 ID', async ({ page, request }) => {
  const { user, password, pid } = await planningFixture(request)
  const session = await createSession(page, user, password)
  await page.goto(`/projects/${pid}/planning`)
  await page.getByRole('button', { name: /完整 YAML 文档/ }).click()
  await page.locator('#planning-yaml').fill(`objective:
  sense: maximize
  expression: system.after_tax_npv
variables:
  hp_cap: {device_ref: hp1, parameter: rated_heat_kw, unit: kW}
constraints:
  legacy_a:
    type: scalar_relation
    expression: 1 <= 2
  legacy_b:
    type: step_relation
    references:
      heat: {instance: hp1, interface: heat_out}
    expression: heat[t] + 0 kW <= 1 kWh
`)
  await page.getByRole('button', { name: /表单编辑/ }).click()
  await expect(page.getByText('高级自定义约束（逐时刻） #1', { exact: true })).toBeVisible()
  const path = `/api/projects/${pid}/planning-config`
  const save = page.waitForResponse(r => r.url().endsWith(path) && r.request().method() === 'PUT')
  await page.getByRole('button', { name: /保存规划配置/ }).click()
  const response = await save
  expect(response.status()).toBe(400)
  expect((await response.json()).error.params.diagnostics).toContainEqual(expect.objectContaining({
    field: 'planning.constraints.legacy_b.expression',
  }))
  await expect(page.getByRole('alert')).toContainText('高级自定义约束（逐时刻） #1')
  session.assertNoErrors([{ method: 'PUT', path, status: 400, times: 1 }])
})

test('校验页按当前草稿顺序定位旧变量，模型缺失时保留原始引用', async ({ page, request }) => {
  const { user, password, pid } = await planningFixture(request)
  const session = await createSession(page, user, password)
  await page.goto(`/projects/${pid}/planning`)
  await page.getByRole('button', { name: /完整 YAML 文档/ }).click()
  const editor = page.locator('#planning-yaml')
  await editor.fill((await editor.inputValue()).replace('device_ref: hp1', 'device_ref: removed_hp'))
  await page.getByRole('button', { name: /表单编辑/ }).click()
  await expect(page.getByText('画布中未找到对应设备/属性')).toBeVisible()
  await expect(page.locator('select[id^="planning-var-device-"]')).toHaveValue('removed_hp')
  await page.getByRole('button', { name: /保存规划配置/ }).click()
  await expect(page.getByText(/revision v2/).first()).toBeVisible()
  await page.goto(`/projects/${pid}/validation`)
  await page.getByRole('button', { name: '运行校验' }).first().click()
  await expect(page.locator('.ies-diagnostics')).toContainText('待优化规模 #1')
  await page.getByRole('button', { name: '语言', exact: true }).click()
  await expect(page.locator('.ies-diagnostics')).toContainText('Optimization Scale #1')
  session.assertNoErrors()
})

for (const scenario of ['改选为不兼容量纲', '系数为零'] as const) {
  test(`常用配比在${scenario}时阻止保存`, async ({ page, request }) => {
    const { user, password, token, pid } = await planningFixture(request)
    if (scenario === '改选为不兼容量纲') {
      await cloneAndConfigureDevices(request, pid, token, [{
        prototypeId: 'ies.device.battery',
        name: 'bat1',
        assetOrigin: 'new',
        propertyValues: { capacity_kwh: 200, rated_power_kw: 100 },
      }])
    }
    const session = await createSession(page, user, password)
    await page.goto(`/projects/${pid}/planning`)
    await page.getByRole('button', { name: /添加规划变量/ }).click()
    await page.locator('select[id^="planning-var-device-"]').last().selectOption('grid1')
    await page.getByLabel('待优化规模参数').last().selectOption('max_import_power_kw')
    await page.getByRole('button', { name: /添加常用工程约束/ }).click()
    await page.getByLabel('选择常用工程约束类型').selectOption('scale_ratio')
    const a = page.getByLabel('规模 A')
    const b = page.getByLabel('规模 B')
    await a.selectOption('hp_cap')
    await b.selectOption('var_1')
    if (scenario === '改选为不兼容量纲') {
      await page.locator('select[id^="planning-var-device-"]').last().selectOption('bat1')
      await page.getByLabel('待优化规模参数').last().selectOption('capacity_kwh')
      await expect(b.locator('option[value="var_1"]')).toBeDisabled()
    } else {
      await page.getByLabel('配比系数').fill('0')
    }
    const puts: unknown[] = []
    page.on('request', req => {
      if (req.method() === 'PUT' && req.url().endsWith('/planning-config')) {
        puts.push(req.postDataJSON().planning_config.constraints)
      }
    })
    await page.getByRole('button', { name: /保存规划配置/ }).click()
    await expect.poll(async () => puts.length > 0 || await page.getByRole('alert').count() > 0).toBe(true)
    expect(puts).toEqual([])
    session.assertNoErrors()
  })
}
