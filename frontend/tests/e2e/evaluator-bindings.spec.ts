import { readFileSync } from 'node:fs'
import { test, expect, type APIRequestContext, type Page } from '@playwright/test'
import { parse } from 'yaml'
import { createSession, strongPassword, uniqueName } from './fixtures'
import { createEngineer, createProject, loginToken } from './setup/api'
import { OFFICIAL_GENERATOR, OFFICIAL_SOLVER } from './setup/assembly'

const carbon = parse(readFileSync(
  new URL('../../../market/artifacts/ies/ies.evaluator.carbon/1.0.0/plugin/plugin.yaml', import.meta.url),
  'utf8',
))
const water = {
  plugin_id: 'example.evaluator.cooling', version: '1.0.0', kind: 'evaluator',
  indicators: [{ id: 'makeup', label: { 'zh-CN': '补水量', 'en-US': 'Makeup water' }, unit: 'm³' }],
  factor_presets: [{
    id: 'wet', label: { 'zh-CN': '湿冷', 'en-US': 'Wet cooling' },
    value: 0.72, unit: 'm³/MWh', carrier: 'electricity',
  }],
  parameter_presets: [{
    id: 'summer', label: { 'zh-CN': '夏季', 'en-US': 'Summer' }, values: { recovery: 75 },
  }],
  parameters_schema: {
    type: 'object', properties: {
      recovery: { type: 'number', unit: '%' },
      circuits: {
        type: 'array', items: {
          type: 'object', properties: {
            meter: {
              type: 'object', properties: { instance_id: { type: 'string' }, interface: { type: 'string' } },
              required: ['instance_id', 'interface'], additionalProperties: false,
              project_reference: { kind: 'device_interface', allowed_categories: ['generation'], unique_targets: true },
            },
            intensity: {
              type: 'object', factor_reference: { port_field: 'meter', product_unit_compatible_with: 'm³' },
            },
            climate: {
              type: 'object', properties: {
                station: {
                  type: 'object', properties: { instance_id: { type: 'string' } },
                  required: ['instance_id'], additionalProperties: false,
                  project_reference: { kind: 'device', allowed_categories: ['generation'], unique_targets: true },
                },
                losses: {
                  type: 'object', properties: { dataset_id: { type: 'integer' }, column: { type: 'string' } },
                  required: ['dataset_id', 'column'], additionalProperties: false,
                  data_reference: { kind: 'dataset_column', unit_compatible_with: 'm³/MWh' },
                },
              },
            },
          },
        },
      },
    },
  },
}
const solver = OFFICIAL_SOLVER
const catalog = [carbon, water].map(plugin => ({
  ...plugin, ref: plugin.plugin_id + '@' + plugin.version, source: 'ecosystem',
}))

async function openConfig(page: Page, request: APIRequestContext, index: number) {
  const eng = await createEngineer(request, uniqueName('s4'), strongPassword())
  const token = await loginToken(request, eng.username, eng.password)
  const project = await createProject(request, token, uniqueName('s4project'))
  const path = '/api/projects/' + project.id
  await page.route('**/api/ecosystem/stage-catalog', route => route.fulfill({ json: {
    generators: [{ ref: OFFICIAL_GENERATOR, kind: 'generator', source: 'ecosystem', modes: ['planning'], produces: ['ies.solver-bundle.mps@1.0.0'], consumes: ['ies.stage-input@1.0.0'], parameters_schema: {} }],
    solvers: [{ ref: solver, kind: 'solver', source: 'ecosystem', consumes: ['ies.solver-bundle.mps@1.0.0'], produces: ['ies.primal-solution@1.0.0'], parameters_schema: {} }],
    algorithms: [], data_generators: [], evaluators: catalog,
  } }))
  await page.route('**' + path, async route => {
    const response = await route.fetch()
    const json = await response.json()
    json.draft.content.model.devices = [
      { name: 'grid', ref: 'grid', category: 'generation' },
      { name: 'wind', ref: 'wind', category: 'generation' },
      { name: 'Grid A', ref: 'grid_a', category: 'generation' },
      { name: 'load', ref: 'load', category: 'load' },
    ].map(device => ({
      ...device, display_name: device.name, asset_origin: 'new',
      interfaces: { net: { type: 'out', carrier: 'electricity', unit: 'kW' } },
    }))
    json.draft.content.model.devices.push({
      name: 'gas', ref: 'gas', category: 'load', asset_origin: 'new',
      interfaces: {
        flow: { type: 'in', carrier: 'gas', unit: 'm³/h' },
        power: { type: 'out', carrier: 'electricity', unit: 'W' },
        turbine: { type: 'out', carrier: 'electricity', unit: 'GW' },
      },
    })
    await route.fulfill({ response, json })
  })
  await page.route('**' + path + '/datasets', route => route.fulfill({ json: {
    datasets: ['data_full', 'data_raw'].map((source_mode, i) => ({
      dataset: { id: 41 + i, name: source_mode },
      latest_version: {
        id: 101 + i, dataset_id: 41 + i, resolution: '1h', fields: {},
        units: { grid_mix: 'kgCO2/kWh', makeup: 'm³/MWh' },
        quality_report: { schema: 'ies.device-data', source_mode },
      },
    })),
  } }))
  await page.route('**' + path + '/config', async route => {
    if (route.request().method() !== 'PUT') return route.continue()
    await route.fulfill({ json: { revision: 1, calculation_config: route.request().postDataJSON().calculation_config } })
  })
  await createSession(page, eng.username, eng.password)
  await page.goto('/projects/' + project.id + '/config')
  await page.locator('#calc-catalog-generator').selectOption(OFFICIAL_GENERATOR)
  await page.locator('#calc-catalog-solver').selectOption(solver)
  await page.locator('#calc-mode').fill('planning')
  await page.locator('#calc-precision').selectOption('medium')
  await page.locator('#calc-output-solution').check()
  await page.locator('#calc-output-metrics').check()
  await page.locator('#calc-catalog-evaluator').selectOption(catalog[index].ref)
  await expect(page.getByTestId('plugin-indicators-preview')).toContainText(catalog[index].indicators[0].label['zh-CN'])
  await page.getByRole('button', { name: '添加评价器' }).click()
  await page.getByTestId('parameter-preset-select').selectOption(catalog[index].parameter_presets[0].id)
  await page.getByTestId('parameter-preset-apply').click()
}

async function save(page: Page) {
  const put = page.waitForRequest(req => req.method() === 'PUT' && req.url().endsWith('/config'))
  await page.getByRole('button', { name: '保存计算配置' }).click()
  return (await put).postDataJSON().calculation_config.evaluators
}

const first = '#calc-eval-0-emission_bindings-0-'
test('官方碳评价器 1.0.0 同时绑定常数与动态列，往返 YAML 并只保存具体值', async ({ page, request }) => {
  await openConfig(page, request, 0)
  const array = page.getByTestId('calc-eval-0-emission_bindings-array')
  await array.getByTestId('binding-array-add').click()
  await page.locator(first + 'port').selectOption('grid::net')
  await page.getByTestId('factor-preset-select').selectOption('cn_grid_avg_2023')
  const value = page.locator(first + 'factor-value')
  await expect(value).toHaveValue('0.5306')
  await value.fill('')
  await value.pressSequentially('0.45')
  await array.getByTestId('binding-array-add').click()
  const other = page.locator('#calc-eval-0-emission_bindings-1-port')
  await expect(other.locator('option[value="grid::net"]')).toBeDisabled()
  await other.selectOption('wind::net')
  await array.getByTestId('factor-mode-dataset').last().click()
  const columns = array.getByTestId('factor-dataset-select')
  await expect(columns.locator('option:not([value=""])')).toHaveCount(1)
  await columns.selectOption('41::grid_mix')
  await page.locator('#calc-view-yaml').click()
  const yaml = page.locator('#calc-yaml')
  const text = await yaml.inputValue()
  expect(parse(text).evaluators[0].parameters.emission_bindings[0].factor.value).toBe(0.45)
  await yaml.fill(text.replace('0.45', '0.51'))
  await page.locator('#calc-view-form').click()
  await expect(value).toHaveValue('0.51')
  await expect(columns).toHaveValue('41::grid_mix')
  expect(await save(page)).toEqual([{ evaluator: catalog[0].ref, parameters: {
    ...carbon.parameter_presets[0].values,
    emission_bindings: [
      { port: { instance_id: 'grid', interface: 'net' }, factor: { kind: 'constant', value: 0.51, unit: 'kgCO2/kWh' }, scope: 'auto' },
      { port: { instance_id: 'wind', interface: 'net' }, factor: { kind: 'dataset_column', dataset_id: 41, column: 'grid_mix' }, scope: 'auto' },
    ],
  } }])
})

test('未完成的因子数值阻止保存和切换 YAML，补全后解除', async ({ page, request }) => {
  await openConfig(page, request, 0)
  const puts: string[] = []
  page.on('request', req => {
    if (req.method() === 'PUT' && req.url().endsWith('/config')) puts.push(req.url())
  })
  await page.getByTestId('calc-eval-0-emission_bindings-array').getByTestId('binding-array-add').click()
  await page.locator(first + 'port').selectOption('grid::net')
  await page.getByTestId('factor-preset-select').selectOption('cn_grid_avg_2023')
  const field = page.locator(first + 'factor-value')
  for (const partial of ['0.', '.', '-', '1e-']) {
    await field.fill(partial)
    await page.getByRole('button', { name: '保存计算配置' }).click()
    await expect(page.getByText(/请先修正参数输入错误后再保存/)).toBeVisible()
    await page.locator('#calc-view-yaml').click()
    await expect(page.getByText(/请先修正参数输入错误后再切换视图/)).toBeVisible()
    await expect(field).toHaveValue(partial)
  }
  expect(puts).toEqual([])
  await field.press('End')
  await field.press('2')
  await page.locator('#calc-view-yaml').click()
  const doc = parse(await page.locator('#calc-yaml').inputValue())
  expect(doc.evaluators[0].parameters.emission_bindings[0].factor.value).toBe(0.01)
  await page.locator('#calc-view-form').click()
  expect((await save(page))[0].parameters.emission_bindings[0].factor.value).toBe(0.01)
})

test('积分单位示例与公共词表一致，不能推导时留空', async ({ page, request }) => {
  await openConfig(page, request, 0)
  await page.getByTestId('calc-eval-0-emission_bindings-array').getByTestId('binding-array-add').click()
  const port = page.locator(first + 'port')
  const unit = page.locator(first + 'factor-unit')
  await port.selectOption('grid::net')
  await expect(unit).toHaveAttribute('placeholder', 'kgCO2/kWh')
  await port.selectOption('gas::flow')
  await expect(unit).toHaveAttribute('placeholder', 'kgCO2/m³')
  await port.selectOption('gas::turbine')
  await expect(unit).toHaveAttribute('placeholder', 'kgCO2/GWh')
  await port.selectOption('gas::power')
  // Wh 不在公共单位词表中。
  await expect(unit).toHaveJSProperty('placeholder', '')
})

test('自定义用水评价器按类别和乘积量纲选列，复制预设后可单独修改', async ({ page, request }) => {
  await openConfig(page, request, 1)
  const recovery = page.locator('#calc-eval-0-recovery')
  await expect(recovery).toHaveValue('75')
  await recovery.fill('68.5')
  await page.getByTestId('binding-array-add').click()
  const meter = page.locator('#calc-eval-0-circuits-0-meter')
  await expect(meter.locator('option[value="load::net"]')).toHaveCount(0)
  await meter.selectOption('wind::net')
  await page.getByTestId('factor-mode-dataset').click()
  const columns = page.getByTestId('factor-dataset-select')
  await expect(columns.locator('option:not([value=""])')).toHaveCount(1)
  await columns.selectOption('41::makeup')
  await page.getByTestId('factor-mode-constant').click()
  await page.getByTestId('factor-preset-select').selectOption('wet')
  expect(await save(page)).toEqual([{ evaluator: catalog[1].ref, parameters: {
    recovery: 68.5, circuits: [{
      meter: { instance_id: 'wind', interface: 'net' },
      intensity: { kind: 'constant', value: 0.72, unit: 'm³/MWh' },
    }],
  } }])
})

test('小数输入 .5 不得静默保存为预设旧值', async ({ page, request }) => {
  await openConfig(page, request, 1)
  await page.getByTestId('binding-array-add').click()
  await page.locator('#calc-eval-0-circuits-0-meter').selectOption('wind::net')
  await page.getByTestId('factor-preset-select').selectOption('wet')
  await page.locator('#calc-eval-0-circuits-0-intensity-value').fill('.35')
  await page.locator('#calc-eval-0-recovery').fill('-')
  await page.locator('#calc-view-yaml').click()
  await expect(page.getByText(/请先修正参数输入错误后再切换视图/)).toBeVisible()
  await page.locator('#calc-eval-0-recovery').fill('.5')
  const params = (await save(page))[0].parameters
  expect([params.recovery, params.circuits[0].intensity.value]).toEqual([0.5, 0.35])
})

test('数组中嵌套对象的 data_reference 在表单中可编辑并排除 data_raw', async ({ page, request }) => {
  await openConfig(page, request, 1)
  await page.getByTestId('binding-array-add').click()
  await page.locator('#calc-eval-0-circuits-0-meter').selectOption('wind::net')
  await page.getByTestId('factor-preset-select').selectOption('wet')
  await page.locator('#calc-view-yaml').click()
  const yaml = page.locator('#calc-yaml')
  const doc = parse(await yaml.inputValue())
  const losses = { dataset_id: 41, column: 'makeup' }
  doc.evaluators[0].parameters.circuits[0].climate = { losses }
  await yaml.fill(JSON.stringify(doc))
  await page.locator('#calc-view-form').click()
  const array = page.getByTestId('calc-eval-0-circuits-array')
  expect(await array.locator('input').evaluateAll(nodes => nodes.map(node => node.value))).not.toContain('[object Object]')
  const selector = array.locator('select').filter({ has: page.locator('option[value="41::makeup"]') })
  await expect(selector).toHaveValue('41::makeup')
  await expect(selector.locator('option:not([value=""])')).toHaveCount(1)
  await selector.selectOption('')
  await page.locator('#calc-view-yaml').click()
  expect(parse(await yaml.inputValue()).evaluators[0].parameters.circuits[0]).not.toHaveProperty('climate')
  await page.locator('#calc-view-form').click()
  await selector.selectOption('41::makeup')
  expect((await save(page))[0].parameters.circuits[0].climate).toEqual({ losses })
})

test('同一数组各行的嵌套 station 按 unique_targets 去重，删除行后释放', async ({ page, request }) => {
  await openConfig(page, request, 1)
  const array = page.getByTestId('calc-eval-0-circuits-array')
  const add = array.getByTestId('binding-array-add')
  await add.click()
  await page.locator('#calc-eval-0-circuits-0-climate-station').selectOption('grid_a')
  await add.click()
  const station = page.locator('#calc-eval-0-circuits-1-climate-station')
  await expect(station.locator('option[value="grid_a"]')).toBeDisabled()
  await expect(station.locator('option[value="wind"]')).toBeEnabled()
  await array.getByTestId('binding-array-remove').first().click()
  await expect(page.locator('#calc-eval-0-circuits-0-climate-station option[value="grid_a"]')).toBeEnabled()
})

test('设备端口引用使用装配 ref，保留设备显示名', async ({ page, request }) => {
  await openConfig(page, request, 1)
  await page.getByTestId('binding-array-add').click()
  const meter = page.locator('#calc-eval-0-circuits-0-meter')
  const target = meter.locator('option[value="grid_a::net"]')
  await expect(target).toContainText('Grid A')
  await meter.selectOption({ label: (await target.innerText()).trim() })
  await page.getByTestId('factor-preset-select').selectOption('wet')
  expect((await save(page))[0].parameters.circuits[0].meter).toEqual({ instance_id: 'grid_a', interface: 'net' })
})

test('扩展中心按指标检索并查看技术规格中的指标及两类预设', async ({ page, request }) => {
  const eng = await createEngineer(request, uniqueName('s4spec'), strongPassword())
  await createSession(page, eng.username, eng.password)
  const entries = catalog.map((plugin, i) => ({
    id: 701 + i, stable_id: plugin.plugin_id, version: plugin.version, ref: plugin.ref, kind: 'evaluator',
    source_origin: 'offline_import', approval_status: 'approved', install_status: 'ready',
    installed: true, enabled: true, metadata: { ...plugin, names: { 'zh-CN': plugin.plugin_id, 'en-US': plugin.plugin_id } },
  }))
  await page.route('**/api/ecosystem/artifacts', route => route.fulfill({ json: { items: entries } }))
  await page.route('**/api/ecosystem/artifacts/702/detail', route => route.fulfill({ json: {
    source: 'local', artifact: entries[1], docs: {}, media: [], specs: water,
  } }))
  await page.goto('/custom?tab=market&section=plugins')
  const card = page.locator('[data-artifact-key="evaluator:example.evaluator.cooling"]')
  const official = page.locator('[data-artifact-key="evaluator:ies.evaluator.carbon"]')
  await expect(official.getByTestId('catalog-evaluator-indicators')).toContainText('总二氧化碳排放量')
  await expect(card.getByTestId('catalog-evaluator-indicators')).toContainText('补水量')
  await page.getByPlaceholder(/按 ID/).fill('补水量')
  await expect(official).toHaveCount(0)
  await card.getByTestId('artifact-detail-link').click()
  await page.getByText('技术规格与参数', { exact: true }).click()
  await expect(page.getByTestId('artifact-detail-indicators')).toContainText('补水量')
  await expect(page.getByTestId('artifact-detail-factor-presets')).toContainText('湿冷')
  await expect(page.getByTestId('artifact-detail-param-presets')).toContainText('夏季')
})
