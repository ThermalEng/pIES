// F1 (1.8.0): device-bound economics + project FinanceOverrides named amounts ->
// planning amount_relation -> same-solve named facts -> exact Excel & frozen history.
import fs from 'node:fs'
import path from 'node:path'
import { execFileSync } from 'node:child_process'
import { expect, test } from '@playwright/test'
import { createSession, strongPassword, uniqueName } from './fixtures'
import { createEngineer, loginToken, requestJson } from './setup/api'
import { APP_URL as APP } from './fixtures/env'
import { financeProfile } from './setup/finance'
import { scaffoldProject } from './financial-scaffold'
import type { FinancialEvaluationBlock } from '../../src/types'

function excelRows(file: string, sheetName: string): unknown[][] {
  return JSON.parse(execFileSync('python3', ['-c', String.raw`
import json, sys, zipfile, xml.etree.ElementTree as ET
z = zipfile.ZipFile(sys.argv[1])
ns = {'s':'http://schemas.openxmlformats.org/spreadsheetml/2006/main'}
wb = ET.fromstring(z.read('xl/workbook.xml'))
relations = ET.fromstring(z.read('xl/_rels/workbook.xml.rels'))
targets = {r.attrib['Id']:r.attrib['Target'] for r in relations}
sheet = next(s for s in wb.find('s:sheets', ns) if s.attrib['name'] == sys.argv[2])
target = targets[sheet.attrib['{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id']]
sheet_path = target.lstrip('/') if target.startswith('/') else 'xl/' + target
shared = []
if 'xl/sharedStrings.xml' in z.namelist():
  shared = [''.join(t.text or '' for t in item.findall('.//s:t', ns)) for item in ET.fromstring(z.read('xl/sharedStrings.xml'))]
def col_idx(ref):
  letters = ''.join(ch for ch in ref if ch.isalpha())
  idx = 0
  for ch in letters: idx = idx * 26 + (ord(ch) - 64)
  return idx - 1
all_rows = ET.fromstring(z.read(sheet_path)).findall('.//s:sheetData/s:row', ns)
header_cells = next((r.findall('s:c', ns) for r in all_rows if int(r.attrib['r']) == 2), [])
width = max((col_idx(c.attrib['r']) + 1 for c in header_cells), default=0)
rows = []
for row in all_rows:
  if int(row.attrib['r']) < 3: continue
  values = [None] * width
  for c in row.findall('s:c', ns):
    v = c.find('s:v', ns)
    if c.attrib.get('t') == 's': value = shared[int(v.text)]
    elif c.find('s:is', ns) is not None: value = ''.join(t.text or '' for t in c.findall('.//s:t', ns))
    elif v is not None: value = int(v.text)
    else: value = None
    ci = col_idx(c.attrib['r'])
    if ci >= len(values): values.extend([None] * (ci + 1 - len(values)))
    values[ci] = value
  rows.append(values)
print(json.dumps(rows, ensure_ascii=False))
`, file, sheetName], { encoding: 'utf8' }))
}

test('F1 (1.8.0) overrides named amount -> amount_relation -> same-solve facts -> exact Excel and frozen history', async ({ browser }, testInfo) => {
  test.setTimeout(900_000)
  const username = uniqueName('f1-named')
  const password = strongPassword('Init')
  const api = await browser.newContext({ baseURL: APP })
  await createEngineer(api.request, username, password)
  const token = await loginToken(api.request, username, password)
  // Device hp1 carries named maintenance[] items (materials + service_scale + service_fixed + running_om).
  const pid = await scaffoldProject(requestJson, api.request, token, uniqueName('F1金额'), uniqueName('f1-base'), {
    deviceEconomics: {
      hp1: {
        construction: [
          {
            id: 'heat_pump_unit',
            tax_category: 'cap_equip',
            linear: [{ property: 'rated_heat_kw', unit_cost: { value: '2800', unit: 'CNY/kW' } }],
          },
        ],
        maintenance: [
          {
            id: 'materials',
            kind: 'annual_constant',
            tax_category: 'op_maint',
            property: 'rated_heat_kw',
            unit_cost: { value: '2', unit: 'CNY/kW/a' },
          },
          {
            id: 'service_scale',
            kind: 'annual_constant',
            tax_category: 'op_maint',
            property: 'rated_heat_kw',
            unit_cost: { value: '5', unit: 'CNY/kW/a' },
          },
          {
            id: 'service_fixed',
            kind: 'annual_constant',
            tax_category: 'op_maint',
            unit_cost: { value: '12', unit: 'CNY/a' },
          },
          {
            id: 'running_om',
            kind: 'interface_flow',
            tax_category: 'op_maint',
            interface: 'electricity_in',
            aggregation: 'integrate_positive',
            unit_cost: { value: '0.008', unit: 'CNY/kWh' },
          },
        ],
      },
    },
  })
  await api.close()

  const context = await browser.newContext()
  const page = await context.newPage()
  const session = await createSession(page, username, password)
  await page.goto(`/projects/${pid}/finance`)
  const profileId = uniqueName('f1-profile')
  const profile = financeProfile(profileId)
  await page.locator('#finance-profile-doc').fill(JSON.stringify(profile, null, 2))
  await page.getByRole('button', { name: /^登记$|^Register$/ }).click()
  await expect(page.getByText(/登记成功|Registered/).first()).toBeVisible()
  await page.locator('#finance-profile-select').selectOption(profileId)
  await page.getByRole('button', { name: /引用\/切换|Reference/ }).click()
  await expect(page.getByText(`已引用财税预设 ${profileId}`)).toBeVisible()

  // Project-specific device_property named amount belongs in FinanceOverrides (YAML or pasted JSON).
  const overrides = {
    schema: 'ies.finance-overrides',
    schema_version: '1.0.0',
    profile_ref: { id: profileId },
    amounts: {
      capacity_quote: {
        axis: 'scalar',
        unit: 'CNY',
        constant: { value: '0.0000000000000000000000', unit: 'CNY' },
        terms: {
          scale: {
            coefficient: { value: '2', unit: 'CNY/kW' },
            source: {
              kind: 'device_property',
              instance: 'hp1',
              property: 'rated_heat_kw',
              period: { kind: 'scalar' },
            },
          },
        },
      },
    },
  }
  await page.locator('#finance-overrides-doc').fill(JSON.stringify(overrides, null, 2))
  await page.getByRole('button', { name: /保存覆盖|Save overrides/ }).click()
  await expect(page.getByText(/覆盖已保存|Overrides saved/).first()).toBeVisible()
  await page.reload()
  const savedOverridesText = await page.locator('#finance-overrides-doc').inputValue()
  expect(savedOverridesText).toContain('0.0000000000000000000000')
  expect(savedOverridesText).toContain('capacity_quote')
  const effectiveText = await page.locator('pre.ies-pre').last().textContent() ?? ''
  expect(effectiveText).toContain('capacity_quote')
  expect(effectiveText).toContain('rated_heat_kw')
  const persistedOverrides = (await requestJson(page.request, 'GET', `/api/projects/${pid}/finance-overrides`)).finance_overrides
  expect(persistedOverrides.amounts.capacity_quote).toEqual(overrides.amounts.capacity_quote)
  const persistedEffective = (await requestJson(page.request, 'GET', `/api/projects/${pid}/effective-finance`)).effective_finance_config
  expect(persistedEffective.amounts.capacity_quote).toEqual(overrides.amounts.capacity_quote)

  await page.goto(`/projects/${pid}/planning`)
  await page.getByRole('button', { name: /完整 YAML 文档|Full YAML document/ }).click()
  const planning = {
    objective: {
      sense: 'minimize',
      expression: 'grid1__electricity_import__energy_purchase + hp1__construction + hp1__maintenance',
    },
    variables: {
      hp_cap: { device_ref: 'hp1', parameter: 'rated_heat_kw', lower_bound: '50', upper_bound: '1000', unit: 'kW' },
    },
    constraints: {
      minimum_quote: {
        type: 'amount_relation',
        enabled: true,
        references: { quote: { kind: 'amount', id: 'capacity_quote', period: { kind: 'scalar' } } },
        expression: 'quote >= 120 CNY',
      },
    },
  }
  await page.locator('#planning-yaml').fill(JSON.stringify(planning, null, 2))
  await page.getByRole('button', { name: /表单编辑|Form editor/ }).click()
  await expect(page.getByText(/高级自定义约束（期间金额） #1|Advanced Custom \(Period Amount\) #1/)).toBeVisible()
  await page.locator('input[id^="planning-var-upper-"]').fill('900')
  await page.getByRole('button', { name: /保存规划配置|Save planning config/ }).click()
  await expect(page.getByText(/规划配置已保存 revision|Planning config saved/)).toBeVisible()
  await page.reload()
  await page.getByRole('button', { name: /完整 YAML 文档|Full YAML document/ }).click()
  const savedPlanning = await requestJson(page.request, 'GET', `/api/projects/${pid}/planning-config`)
  expect(savedPlanning.planning_config.constraints.minimum_quote).toEqual(planning.constraints.minimum_quote)
  expect(await page.locator('#planning-yaml').inputValue()).toContain('capacity_quote')

  await page.goto(`/projects/${pid}/versions`)
  await page.getByRole('button', { name: /创建版本|Create version/ }).first().click()
  await page.locator('#version-name').fill('F1 named amount frozen')
  await page.getByRole('button', { name: /^创建$|^Create$/ }).click()
  await expect(page.getByText('F1 named amount frozen')).toBeVisible()
  await page.goto(`/projects/${pid}/tasks`)
  await page.getByRole('button', { name: /提交任务|Submit task/ }).first().click()
  await page.locator('#task-type').selectOption('optimization')
  await page.locator('#task-construction-period').fill('0')
  await expect(page.locator('#task-operation-years')).toHaveValue('1')
  await page.locator('#task-discount-rate').fill('0.08')
  await expect(page.locator('#task-construction-payment-0')).toHaveValue('1')
  await expect(page.locator('#task-construction-payment-0')).not.toBeEditable()
  const submission = page.waitForResponse((response) => response.request().method() === 'POST'
    && response.url().endsWith(`/api/projects/${pid}/tasks`))
  await page.getByRole('button', { name: /提交任务|Submit task/ }).last().click()
  const submitted = await submission
  expect(submitted.status(), await submitted.text()).toBe(201)
  await page.locator('.ies-table__row').first().click()
  await expect(async () => expect(await page.locator('.ies-task-detail .ies-badge__label').first().textContent()).toMatch(/已完成|Completed/))
    .toPass({ timeout: 420_000, intervals: [10_000] })
  await page.getByRole('link', { name: /查看结果|View results/ }).click()
  const tasks = await requestJson(page.request, 'GET', `/api/projects/${pid}/tasks?limit=10`)
  const taskId = tasks.items[0].id
  const result = await requestJson(page.request, 'GET', `/api/projects/${pid}/tasks/${taskId}/result`)
  const fin = result.result.financial_evaluation as FinancialEvaluationBlock
  const quote = fin.amounts.find((amount) => amount.id === 'capacity_quote')!
  expect(fin.status).toBe('evaluated')
  expect(quote).toMatchObject({ axis: 'scalar', unit: 'CNY', values: [{ period: 0 }] })
  const inputs = await requestJson(page.request, 'GET', `/api/projects/${pid}/tasks/${taskId}/inputs`)
  expect(inputs.inputs.frozen_refs.finance_profile_id).toBe(profileId)

  const maintItems = fin.cost_items.filter((item) => item.instance_id === 'hp1' && item.component === 'maintenance')
  expect(maintItems.map((item) => item.item_id).sort()).toEqual([
    'materials', 'running_om', 'service_fixed', 'service_scale',
  ])
  for (const item of maintItems) {
    expect(item).toMatchObject({ tax_category: 'op_maint', axis: 'financial_year', period: 1, unit: 'CNY' })
  }

  await page.getByRole('tab', { name: /过程与税务|Process & Tax/i }).click()
  const relationsCard = page.locator('section.ies-card').filter({
    has: page.getByRole('heading', { name: /命名成本明细与命名金额|Named cost items & amounts/i }),
  })
  await relationsCard.getByRole('button', { name: /查看明细数据|View data table/i }).click()
  const costTable = page.getByRole('table', { name: /命名成本明细|Named cost items/ })
  for (const item of maintItems.filter((it) => it.item_id !== 'running_om')) {
    const row = costTable.locator('tbody tr')
      .filter({ hasText: `${item.tax_category} / ${item.component} / ${item.item_id}` })
      .filter({ hasText: item.unit })
    await expect(row.first()).toContainText(item.raw)
    await expect(row.first()).toContainText(item.net_basis)
  }
  await expect(page.getByRole('table', { name: /命名金额|Named amounts/ })).toContainText(quote.values[0].value)
  await page.screenshot({ path: testInfo.outputPath('f1-named-facts.png'), fullPage: true })

  // Change only the current overrides document. Historical result and report stay frozen.
  await page.goto(`/projects/${pid}/finance`)
  overrides.amounts.capacity_quote.constant.value = '999'
  await page.locator('#finance-overrides-doc').fill(JSON.stringify(overrides, null, 2))
  await page.getByRole('button', { name: /保存覆盖|Save overrides/ }).click()
  await expect(page.getByText(/覆盖已保存|Overrides saved/).first()).toBeVisible()
  const oldResult = await requestJson(page.request, 'GET', `/api/projects/${pid}/tasks/${taskId}/result`)
  expect(oldResult.result.financial_evaluation).toEqual(fin)

  await page.goto(`/projects/${pid}/export`)
  const downloadPromise = page.waitForEvent('download', { timeout: 120_000 })
  await page.getByRole('button', { name: /导出 Excel 报告|Export Excel report/ }).click()
  const download = await downloadPromise
  const file = testInfo.outputPath('f1-named-report.xlsx')
  await download.saveAs(file)
  expect(fs.statSync(file).size).toBeGreaterThan(0)
  const expectedCosts = fin.cost_items.map((item) => [
    item.instance_id,
    item.component,
    item.item_id ?? null,
    item.interface_id ?? null,
    item.tax_category,
    item.axis,
    item.period,
    item.raw,
    item.gross,
    item.deductible_input ?? '0',
    item.output_tax ?? '0',
    item.net_basis ?? '0',
    item.net_revenue ?? '0',
    item.unit,
  ])
  const expectedAmounts = fin.amounts.flatMap((amount) =>
    amount.values.map((value) => [amount.id, amount.axis, value.period, value.value, amount.unit]),
  )
  expect(excelRows(file, '经济明细')).toEqual(expectedCosts)
  expect(excelRows(file, '命名金额')).toEqual(expectedAmounts)
  expect(path.extname(download.suggestedFilename())).toBe('.xlsx')
  session.assertNoErrors([{ method: 'GET', path: `/api/projects/${pid}/planning-config`, status: 404, times: 1 }])
  await context.close()
})
