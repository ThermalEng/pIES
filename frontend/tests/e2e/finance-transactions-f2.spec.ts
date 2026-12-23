// F2 (1.8.0) public financial configuration: cash_movements + assets + surtaxes + VAT categories +
// income tax -> same-solve facts -> Results tables -> Excel -> frozen history.
import { execFileSync } from 'node:child_process'
import { expect, test } from '@playwright/test'
import { createSession, strongPassword, uniqueName } from './fixtures'
import { createEngineer, loginToken, requestJson } from './setup/api'
import { APP_URL as APP } from './fixtures/env'
import { financeProfile } from './setup/finance'
import { scaffoldProject } from './financial-scaffold'
import type { FinancialEvaluationBlock } from '../../src/types'

function workbookRows(file: string, sheet: string): unknown[][] {
  return JSON.parse(execFileSync('python3', ['-c', String.raw`
import json, sys, zipfile, xml.etree.ElementTree as ET
z=zipfile.ZipFile(sys.argv[1]); ns={'m':'http://schemas.openxmlformats.org/spreadsheetml/2006/main'}
wb=ET.fromstring(z.read('xl/workbook.xml')); rels=ET.fromstring(z.read('xl/_rels/workbook.xml.rels'))
targets={r.attrib['Id']:r.attrib['Target'] for r in rels}
s=next(s for s in wb.find('m:sheets',ns) if s.attrib['name']==sys.argv[2])
p=targets[s.attrib['{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id']]
p=p.lstrip('/') if p.startswith('/') else 'xl/'+p
shared=[]
if 'xl/sharedStrings.xml' in z.namelist():
  shared=[''.join(t.text or '' for t in v.findall('.//m:t',ns)) for v in ET.fromstring(z.read('xl/sharedStrings.xml'))]
out=[]
for r in ET.fromstring(z.read(p)).findall('.//m:sheetData/m:row',ns):
  if int(r.attrib['r'])<3: continue
  row=[]
  for c in r.findall('m:c',ns):
    v=c.find('m:v',ns); inline=c.find('m:is',ns)
    if c.attrib.get('t')=='s': value=shared[int(v.text)]
    elif inline is not None: value=''.join(t.text or '' for t in inline.findall('.//m:t',ns))
    elif v is not None: value=int(v.text)
    else: value=None
    row.append(value)
  out.append(row)
print(json.dumps(out,ensure_ascii=False))
`, file, sheet], { encoding: 'utf8' }))
}

test('F2 (1.8.0) documents -> same-solve payment/asset/tax facts -> Excel and frozen history', async ({ browser }, testInfo) => {
  test.setTimeout(900_000)
  const username = uniqueName('f2-cash')
  const password = strongPassword('Init')
  const api = await browser.newContext({ baseURL: APP })
  await createEngineer(api.request, username, password)
  const token = await loginToken(api.request, username, password)
  // Use the project's financial profile as the source of cash movements, assets, and tax settings.
  const pid = await scaffoldProject(requestJson, api.request, token, uniqueName('F2关系'), uniqueName('f2-base'), {
    operationYears: 2,
    deviceEconomics: { grid1: null, hp1: null },
    planningObjective: { sense: 'maximize', expression: 'system.after_tax_npv' },
  })
  await api.close()

  const context = await browser.newContext()
  const page = await context.newPage()
  const session = await createSession(page, username, password)
  const profileId = uniqueName('f2-profile')
  const profile: Record<string, any> = financeProfile(profileId, {
    op_service: {
      kind: 'operating',
      display_name: '合成服务进项',
      vat_rate: { value: '0.1', unit: '1' },
      deductible_ratio: { value: '1', unit: '1' },
      credit_pool: 'shared',
      cit_included: true,
    },
    op_revenue: {
      kind: 'operating',
      display_name: '合成服务销项',
      vat_rate: { value: '0.1', unit: '1' },
      deductible_ratio: { value: '1', unit: '1' },
      credit_pool: 'shared',
      cit_included: true,
    },
    cap_asset_a: {
      kind: 'capital',
      display_name: '组合资产折旧',
      vat_rate: { value: '0', unit: '1' },
      deductible_ratio: { value: '1', unit: '1' },
      credit_pool: null,
      depreciation: {
        method: 'straight_line',
        life_years: 5,
        residual_ratio: { value: '0', unit: '1' },
        salvage_recovery: false,
      },
    },
  })
  profile.profile.price_basis = 'tax_exclusive'
  profile.credit_pools = {
    shared: { opening_credit: { value: '0', unit: 'CNY' }, receivable_policy: 'end_receivable', refunds: [] },
  }
  profile.amounts = Object.fromEntries([
    ['purchase_quote', '100'], ['service_quote', '100'], ['revenue_quote', '1000'], ['net_receipt', '5'],
  ].map(([id, value]) => [id, { unit: 'CNY', axis: 'scalar', constant: { value, unit: 'CNY' }, terms: {} }]))
  profile.cash_movements = {
    purchase: {
      amount: { kind: 'amount', id: 'purchase_quote', period: { kind: 'scalar' } },
      direction: 'outflow',
      tax_category: null,
      recognition: { kind: 'at', at: { kind: 'financial_year', year: 0 } },
      payments: [{ offset: 0, ratio: '1' }],
    },
    service: {
      amount: { kind: 'amount', id: 'service_quote', period: { kind: 'scalar' } },
      direction: 'outflow',
      tax_category: 'op_service',
      recognition: { kind: 'each', axis: 'financial_year', first: 1, last: 2 },
      payments: [{ offset: 0, ratio: '1' }],
    },
    revenue: {
      amount: { kind: 'amount', id: 'revenue_quote', period: { kind: 'scalar' } },
      direction: 'inflow',
      tax_category: 'op_revenue',
      recognition: { kind: 'each', axis: 'financial_year', first: 1, last: 3 },
      payments: [{ offset: 0, ratio: '1' }],
    },
  }
  profile.assets = {
    asset_a: {
      basis_from: { kind: 'movement', id: 'purchase', basis: 'net_basis', period: { kind: 'financial_year', year: 0 } },
      tax_category: 'cap_asset_a',
      capitalized_at: { kind: 'financial_year', year: 1 },
      available_from: 2,
    },
  }
  profile.surtaxes = {
    levy: {
      display_name: '合成派生费',
      axis: 'tax_month',
      base_pool: 'shared',
      rate: { value: '0.02', unit: '1' },
      payment_lag: 0,
      cit_deductible: true,
    },
  }
  profile.income_tax = {
    enabled: true,
    rate: { value: '0.25', unit: '1' },
    loss_carryforward_years: 0,
    opening_losses: [],
  }
  profile.net_cashflows = {
    explicit_receipt: { at: { kind: 'evaluation_end' }, direction: 'inflow', amount: { kind: 'amount_ref', id: 'net_receipt' } },
  }

  await page.goto(`/projects/${pid}/finance`)
  await page.locator('#finance-profile-doc').fill(JSON.stringify(profile, null, 2))
  await page.getByRole('button', { name: /^登记$|^Register$/ }).click()
  await expect(page.getByText(/登记成功|Registered/).first()).toBeVisible()
  await page.locator('#finance-profile-select').selectOption(profileId)
  await page.getByRole('button', { name: /引用\/切换|Reference/ }).click()
  await expect(page.getByText(`已引用财税预设 ${profileId}`)).toBeVisible()

  const overrides = {
    schema: 'ies.finance-overrides',
    schema_version: '1.0.0',
    profile_ref: { id: profileId },
    cash_movements: { purchase: { payments: [{ offset: 0, ratio: '0.4' }, { offset: 2, ratio: '0.6' }] } },
    assets: { asset_a: { capitalized_at: { kind: 'financial_year', year: 1 }, available_from: 1 } },
    surtaxes: { levy: { rate: { value: '0.04', unit: '1' }, payment_lag: 2 } },
  }
  await page.locator('#finance-overrides-doc').fill(JSON.stringify(overrides, null, 2))
  await page.getByRole('button', { name: /保存覆盖|Save overrides/ }).click()
  await expect(page.getByText(/覆盖已保存|Overrides saved/).first()).toBeVisible()
  await page.reload()
  const reloadedOverridesYaml = await page.locator('#finance-overrides-doc').inputValue()
  const reloadedEffectiveYaml = (await page.locator('pre.ies-pre').last().textContent()) ?? ''
  for (const snippet of ['asset_a', 'ratio: "0.4"', 'ratio: "0.6"', 'offset: 2', 'available_from: 1', 'value: "0.04"', 'payment_lag: 2']) {
    expect(reloadedOverridesYaml).toContain(snippet)
  }
  for (const snippet of ['levy', 'value: "0.04"', 'payment_lag: 2', 'available_from: 1']) {
    expect(reloadedEffectiveYaml).toContain(snippet)
  }
  const persistedOverrides = (await requestJson(page.request, 'GET', `/api/projects/${pid}/finance-overrides`)).finance_overrides
  expect(persistedOverrides.cash_movements.purchase.payments).toEqual([{ offset: 0, ratio: '0.4' }, { offset: 2, ratio: '0.6' }])
  expect(persistedOverrides.assets.asset_a).toEqual({ capitalized_at: { kind: 'financial_year', year: 1 }, available_from: 1 })
  expect(persistedOverrides.surtaxes.levy).toEqual({ rate: { value: '0.04', unit: '1' }, payment_lag: 2 })
  const persistedEffective = (await requestJson(page.request, 'GET', `/api/projects/${pid}/effective-finance`)).effective_finance_config
  expect(persistedEffective.cash_movements.purchase.payments).toEqual([{ offset: 0, ratio: '0.4' }, { offset: 2, ratio: '0.6' }])
  expect(persistedEffective.assets.asset_a.available_from).toBe(1)
  expect(persistedEffective.surtaxes.levy.rate.value).toBe('0.04')
  expect(persistedEffective.surtaxes.levy.payment_lag).toBe(2)

  await page.goto(`/projects/${pid}/planning`)
  await page.getByRole('button', { name: /完整 YAML 文档|Full YAML document/ }).click()
  await page.locator('#planning-yaml').fill(JSON.stringify({
    objective: { sense: 'maximize', expression: 'system.after_tax_npv' },
    variables: { hp_cap: { device_ref: 'hp1', parameter: 'rated_heat_kw', lower_bound: '50', upper_bound: '1000', unit: 'kW' } },
    constraints: {},
  }))
  await page.getByRole('button', { name: /表单编辑|Form editor/ }).click()
  await page.getByRole('button', { name: /保存规划配置|Save planning config/ }).click()
  await expect(page.getByText(/规划配置已保存 revision|Planning config saved/)).toBeVisible()

  await page.goto(`/projects/${pid}/versions`)
  await page.getByRole('button', { name: /创建版本|Create version/ }).first().click()
  await page.locator('#version-name').fill('F2 frozen relations')
  await page.getByRole('button', { name: /^创建$|^Create$/ }).click()
  await expect(page.getByText('F2 frozen relations')).toBeVisible()

  await page.goto(`/projects/${pid}/tasks`)
  await page.getByRole('button', { name: /提交任务|Submit task/ }).first().click()
  await page.locator('#task-type').selectOption('optimization')
  await page.locator('#task-construction-period').fill('1')
  await expect(page.locator('#task-operation-years')).toHaveValue('2')
  await page.locator('#task-discount-rate').fill('0.08')
  await page.locator('#task-construction-payment-0').fill('')
  await page.locator('#task-construction-payment-1').fill('1')
  await page.getByRole('button', { name: /提交任务|Submit task/ }).last().click()
  await page.locator('.ies-table__row').first().click()
  await expect(async () => expect(await page.locator('.ies-task-detail .ies-badge__label').first().textContent()).toMatch(/已完成|Completed/))
    .toPass({ timeout: 420_000, intervals: [10_000] })
  await page.getByRole('link', { name: /查看结果|View results/ }).click()

  const tasks = await requestJson(page.request, 'GET', `/api/projects/${pid}/tasks?limit=10`)
  const taskId = tasks.items[0].id
  const fetchResult = () => requestJson(page.request, 'GET', `/api/projects/${pid}/tasks/${taskId}/result`)
  const fin = (await fetchResult()).result.financial_evaluation as FinancialEvaluationBlock

  expect(fin.status).toBe('evaluated')
  const inputs = await requestJson(page.request, 'GET', `/api/projects/${pid}/tasks/${taskId}/inputs`)
  expect(inputs.inputs.frozen_refs.finance_profile_id).toBe(profileId)
  const purchase = fin.cash_movements.find((item) => item.id === 'purchase')!
  expect(purchase).toMatchObject({
    axis: 'financial_year',
    period: 0,
    direction: 'outflow',
    payments: [
      { at: { kind: 'financial_year', year: 0 }, ratio: '0.4' },
      { at: { kind: 'financial_year', year: 2 }, ratio: '0.6' },
    ],
  })

  const service = fin.cash_movements.filter((item) => item.id === 'service')
  expect(service.map((item) => ({ period: item.period, category: item.tax_category }))).toEqual([
    { period: 1, category: 'op_service' },
    { period: 2, category: 'op_service' },
  ])
  const assetA = fin.assets.find((a) => a.id === 'asset_a')!
  expect(assetA).toMatchObject({
    id: 'asset_a', tax_category: 'cap_asset_a', capitalized_at: { kind: 'financial_year', year: 1 }, available_from: 1,
  })
  expect(fin.tax_cash.depreciation.filter((row) => row.base_from === 'asset_a').map((row) => row.year)).toEqual([2, 3])
  expect(fin.tax_cash.income.map((row) => row.year)).toEqual([1, 2, 3])
  expect(fin.tax_cash.vat_categories).toEqual(expect.arrayContaining([
    expect.objectContaining({ tax_category: 'op_service', pool: 'shared' }),
    expect.objectContaining({ tax_category: 'op_revenue', pool: 'shared' }),
  ]))
  for (const [period, paymentPeriod] of [[12, 14], [24, 26], [36, 38]]) {
    expect(fin.tax_cash.derived).toContainEqual(expect.objectContaining({
      surtax_id: 'levy', axis: 'tax_month', period, payment_period: paymentPeriod,
    }))
  }
  const lastLevy = fin.tax_cash.derived.find((row) => row.surtax_id === 'levy' && row.period === 36)!

  await page.getByRole('tab', { name: /过程与税务|Process & Tax/i }).click()
  const txCard = page.locator('section.ies-card').filter({
    has: page.getByRole('heading', { name: /具名收付与资产账面值|Cash movements & assets/i }),
  })
  await txCard.getByRole('button', { name: /查看明细数据|View data table/i }).click()
  const movementTable = page.getByRole('table', { name: /具名收付|Cash movements/ })
  await expect(movementTable.locator('tr', { hasText: 'purchase / financial_year=0' })).toContainText(purchase.gross)
  const assetTable = page.getByRole('table', { name: /资产及账面值|Assets and book values/ })
  await expect(assetTable).toContainText(assetA.basis)
  await page.getByRole('button', { name: /返回过程与税务|Back to Process & Tax/i }).click()

  const incomeCard = page.locator('section.ies-card').filter({
    has: page.getByRole('heading', { name: /所得税、计税折旧、亏损与派生税费|Income tax, depreciation, losses & derived taxes/i }),
  })
  await incomeCard.getByRole('button', { name: /查看明细数据|View data table/i }).click()
  await page.getByRole('tab', { name: /派生税费|Derived taxes/ }).click()
  await page.locator('.ies-pagination__size select').selectOption('50')
  const derivedTable = page.getByRole('table', { name: /派生税费|Derived taxes/ })
  const levyRow = derivedTable.getByRole('row', {
    name: new RegExp(`^levy tax_month ${lastLevy.period}\\s`),
  })
  await expect(levyRow.getByRole('cell', { name: String(lastLevy.payment_period), exact: true })).toBeVisible()
  await expect(levyRow).toContainText(`${lastLevy.paid} ${fin.currency}`)
  await page.getByRole('button', { name: /返回过程与税务|Back to Process & Tax/i }).click()

  const vatCard = page.locator('section.ies-card').filter({
    has: page.getByRole('heading', { name: /增值税与退款计划|VAT & refund schedule/i }),
  })
  await vatCard.getByRole('button', { name: /查看明细数据|View data table/i }).click()
  await page.getByRole('tab', { name: /规则级增值税确认|科目级增值税|Rule VAT recognition|Category VAT/ }).click()
  await expect(page.getByRole('table', { name: /规则级增值税确认|科目级增值税|Rule-level VAT|Category VAT/ })).toBeVisible()
  await page.screenshot({ path: testInfo.outputPath('f2-frozen-transactions.png'), fullPage: true })

  // Mutate overrides after task completion: frozen result must stay identical.
  await page.goto(`/projects/${pid}/finance`)
  overrides.cash_movements.purchase.payments = [{ offset: 0, ratio: '1' }]
  await page.locator('#finance-overrides-doc').fill(JSON.stringify(overrides, null, 2))
  await page.getByRole('button', { name: /保存覆盖|Save overrides/ }).click()
  await expect(page.getByText(/覆盖已保存|Overrides saved/).first()).toBeVisible()
  expect((await fetchResult()).result.financial_evaluation).toEqual(fin)

  await page.goto(`/projects/${pid}/export`)
  const downloadPromise = page.waitForEvent('download', { timeout: 120_000 })
  await page.getByRole('button', { name: /导出 Excel 报告|Export Excel report/ }).click()
  const download = await downloadPromise
  const file = testInfo.outputPath('f2-frozen-report.xlsx')
  await download.saveAs(file)
  expect(workbookRows(file, '收付发生项')).toEqual(fin.cash_movements.map((row) => [
    row.id, row.axis, row.period, row.direction, row.tax_category,
    row.raw, row.gross, row.deductible_input, row.net_basis, row.output_tax, row.net_revenue, row.end_unpaid, fin.currency,
  ]))
  expect(workbookRows(file, '收付支付计划')).toEqual(fin.cash_movements.flatMap((row) => row.payments.map((p, index) => [
    row.id, row.axis, row.period, index + 1, p.at.kind,
    p.at.kind === 'financial_year' ? p.at.year : p.at.month, p.ratio, p.amount, fin.currency,
  ])))
  expect(workbookRows(file, '资产基础')).toEqual(fin.assets.map((a) => [
    a.id, a.tax_category, a.basis, a.capitalized_at.kind,
    a.capitalized_at.kind === 'financial_year' ? a.capitalized_at.year : a.capitalized_at.month, a.available_from, fin.currency,
  ]))
  expect(workbookRows(file, '资产账面值')).toEqual(fin.assets.flatMap((a) => a.book_values.map((v) => [
    a.id, v.year, v.value, fin.currency,
  ])))
  expect(workbookRows(file, '科目级增值税')).toEqual(fin.tax_cash.vat_categories.map((r) => [
    r.tax_category, r.pool, r.month, r.output_tax, r.deductible_input, fin.currency,
  ]))
  expect(workbookRows(file, '派生税费')).toEqual(fin.tax_cash.derived.map((r) => [
    r.surtax_id, r.axis, r.period, r.assessed, r.payment_period, r.paid, fin.currency,
  ]))
  expect((await fetchResult()).result.financial_evaluation).toEqual(fin)
  session.assertNoErrors([
    { method: 'GET', path: `/api/projects/${pid}/planning-config`, status: 404, times: 1 },
  ])
  await context.close()
})
