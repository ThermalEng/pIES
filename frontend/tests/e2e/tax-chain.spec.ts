// D3 (1.8.0) 税务主链整体验收: 财务页录入 1.8.0 地区税画像 + pv1 设备内聚大修维护 →
// 提交 → 真实求解 → 结果税额/折旧/残值 → Excel 下载三方对账。
import fs from 'node:fs'
import path from 'node:path'
import { execFileSync } from 'node:child_process'
import { test, expect } from '@playwright/test'
import type { BrowserContext, Page } from '@playwright/test'
import { createSession, uniqueName, strongPassword } from './fixtures'
import { createEngineer, loginToken, requestJson } from './setup/api'
import { APP, scaffoldProject } from './financial-scaffold'
import { taxProfile } from './tax-chain-profile'

const OUT_DIR = process.env.E2E_OUTPUT_DIR ?? '/app/e2e/test-results'

// 1.8.0 pv1 设备经济参数（含第1运营年 y=2 可抵扣大修 100/1.13 不含税 = 100 含税，及第2运营年 y=3 不可抵扣大修 50）
function pvTaxEconomics(overhaulY1Raw = '88.49557522', overhaulY2Raw = '50', y1Category = 'op_overhaul_deduct') {
  return {
    construction: [
      {
        id: 'pv_array',
        tax_category: 'cap_equip',
        linear: [{ property: 'rated_capacity_kwp', unit_cost: { value: '3000', unit: 'CNY/kWp' } }],
      },
    ],
    maintenance: [
      {
        id: 'annual_om',
        kind: 'annual_constant',
        tax_category: 'op_maint',
        property: 'rated_capacity_kwp',
        unit_cost: { value: '30', unit: 'CNY/kWp/a' },
      },
      {
        id: 'overhaul_y1',
        kind: 'annual_series',
        tax_category: y1Category,
        schedule: { '1': { value: overhaulY1Raw, unit: 'CNY' } },
      },
      {
        id: 'overhaul_y2',
        kind: 'annual_series',
        tax_category: 'op_overhaul_nondeduct',
        schedule: { '2': { value: overhaulY2Raw, unit: 'CNY' } },
      },
    ],
  }
}

const HAND_VAT: Array<{ paid: number; carry: number; claimed: number; arrived: number }> = [
  { paid: 0, carry: 46800, claimed: 0, arrived: 0 },
  { paid: 0, carry: 46800, claimed: 0, arrived: 0 },
  { paid: 0, carry: 46800, claimed: 0, arrived: 0 },
  { paid: 0, carry: 46800, claimed: 0, arrived: 0 },
  { paid: 0, carry: 46800, claimed: 0, arrived: 0 },
  { paid: 0, carry: 46800, claimed: 0, arrived: 0 },
  { paid: 0, carry: 46800, claimed: 0, arrived: 0 },
  { paid: 0, carry: 46800, claimed: 0, arrived: 0 },
  { paid: 0, carry: 46800, claimed: 0, arrived: 0 },
  { paid: 0, carry: 46800, claimed: 0, arrived: 0 },
  { paid: 0, carry: 46800, claimed: 0, arrived: 0 },
  { paid: 0, carry: 46800, claimed: 0, arrived: 0 },
  { paid: 0, carry: 72341.88, claimed: 0, arrived: 0 },
  { paid: 0, carry: 66731.32, claimed: 500, arrived: 0 },
  { paid: 0, carry: 61073.2, claimed: 0, arrived: 0 },
  { paid: 0, carry: 55597.6, claimed: 0, arrived: 500 },
  { paid: 0, carry: 49939.48, claimed: 0, arrived: 0 },
  { paid: 0, carry: 44463.88, claimed: 0, arrived: 0 },
  { paid: 0, carry: 38805.76, claimed: 0, arrived: 0 },
  { paid: 0, carry: 31647.64, claimed: 1500, arrived: 0 },
  { paid: 0, carry: 26172.04, claimed: 0, arrived: 0 },
  { paid: 0, carry: 20513.92, claimed: 0, arrived: 0 },
  { paid: 0, carry: 15038.32, claimed: 0, arrived: 0 },
  { paid: 0, carry: 9751.704424778761, claimed: 0, arrived: 0 },
  { paid: 0, carry: 4093.584424778761, claimed: 0, arrived: 0 },
  { paid: 1016.975575221239, carry: 0, claimed: 0, arrived: 0 },
  { paid: 5658.12, carry: 0, claimed: 0, arrived: 0 },
  { paid: 5475.6, carry: 0, claimed: 0, arrived: 0 },
  { paid: 5658.12, carry: 0, claimed: 0, arrived: 0 },
  { paid: 5475.6, carry: 0, claimed: 0, arrived: 0 },
  { paid: 5658.12, carry: 0, claimed: 0, arrived: 0 },
  { paid: 5658.12, carry: 0, claimed: 0, arrived: 0 },
  { paid: 5475.6, carry: 0, claimed: 0, arrived: 0 },
  { paid: 5658.12, carry: 0, claimed: 0, arrived: 0 },
  { paid: 5475.6, carry: 0, claimed: 0, arrived: 0 },
  { paid: 5298.12, carry: 0, claimed: 0, arrived: 0 },
]

const HAND_ANNUAL = {
  energyNet: 579079.8,
  fixedOm: 6360,
  constructionTotal: 678000,
  annualFixedOm: 6360,
  incomeBase: { 1: 0, 2: 476371.504424778761, 3: 476460 },
  incomeTax: { 1: 0, 2: 119092.876106194690, 3: 119115 },
  depreciation: { 2: 30000, 3: 30000 },
  cashFlows: [
    -406800,
    -271200,
    454026.923893805310,
    397046.704424778761,
  ],
  npv: 46532.271368446514,
}

interface TaskListItem {
  id: number
}
interface SealedEvaluation {
  status: string
  evaluation_years: number
  construction_period: number
  operation_years: number
  construction_total: string
  construction_total_unit: string
  annual_fixed_om: string
  currency: string
  price_basis: string
  base_year: number
  discount_rate: number
  payments_applied: Array<{ t: number; ratio: string; amount: string }>
  salvage_recoveries?: Array<{ asset_id: string; instance_id?: string | null; component: string; item_id?: string | null; t: number; amount: string }>
  net_cashflows: Array<{ id: string; t: number; direction: 'inflow' | 'outflow'; amount: string }>
  annual_operation: Array<{ financial_year: number; energy_net: string; variable_om: string; fixed_om: string; maintenance: string; demand_charge: string; net: string }>
  tax_cash: {
    vat: Array<{ pool: string; month: number; paid: string; refund_claimed: string; refund_arrived: string; carry: string; receivable: string }>
    vat_categories?: Array<{ tax_category: string; pool: string; month: number; output_tax: string; deductible_input: string }>
    refunds: Array<{ pool: string; period: number; arrival_period: number; amount: string }>
    income: Array<{ rule?: string; year: number; taxable_base: string; loss_used: string; loss_generated: string; loss_expired: string; assessed: string; tax: string }>
    depreciation: Array<{ tax_category?: string; rule?: string; base_from: string | Record<string, any>; year: number; amount: string }>
    loss_balances: Array<{ rule?: string; vintage_id: string; year: number; last_usable_year: number; amount: string }>
  }
  annual_net_flows: string[]
  comparison: { mode: 'absolute' }
  evaluation: {
    rows: Array<{ year: number; net: string; discounted: string; cumulative: string; cumulative_discounted: string }>
    npv: string
    npv_unit: string
    irr: number | null
    irr_status: string
    static_payback: number | null
    static_payback_unit: string | null
    static_status: string
    dynamic_payback: number | null
    dynamic_payback_unit: string | null
    dynamic_status: string
  }
}

function norm(text: string | null): string {
  return (text ?? '').replace(/\s+/g, ' ').trim()
}

function approx(actual: number, expected: number, rel = 1e-6, abs = 1e-6): void {
  const diff = Math.abs(actual - expected)
  expect(diff, `actual=${actual} expected=${expected}`).toBeLessThanOrEqual(Math.abs(expected) * rel + abs)
}

async function registerAndBindTaxProfile(page: Page, profile: Record<string, unknown>): Promise<void> {
  await page.getByRole('navigation', { name: /工作台|Workspace/i }).getByText('财务配置').click({ timeout: 30_000 })
  await expect(page).toHaveURL(/\/finance$/)
  await page.locator('#finance-profile-doc').fill(JSON.stringify(profile, null, 2), { timeout: 30_000 })
  await page.getByRole('button', { name: '登记', exact: true }).click({ timeout: 30_000 })
  await expect(page.getByText('登记成功')).toBeVisible({ timeout: 30_000 })
  const profileId = (profile.profile as { id: string }).id
  await page.locator('#finance-profile-select').selectOption(profileId, { timeout: 30_000 })
  await page.getByRole('button', { name: '引用/切换', exact: true }).click({ timeout: 30_000 })
  await expect(page.getByText(`已引用画像 ${profileId}`)).toBeVisible({ timeout: 30_000 })
  await expect(page.getByText(/规划已失效|规划失效/).first()).toBeVisible({ timeout: 30_000 })
}

async function browserJson<T>(page: Page, method: string, url: string, body?: unknown): Promise<T> {
  return page.evaluate(async ({ method, url, body }) => {
    const response = await fetch(url, {
      method,
      credentials: 'include',
      headers: body === undefined ? undefined : { 'Content-Type': 'application/json' },
      body: body === undefined ? undefined : JSON.stringify(body),
    })
    const text = await response.text()
    if (!response.ok) throw new Error(`${method} ${url} -> ${response.status}: ${text.slice(0, 500)}`)
    return (text ? JSON.parse(text) : null) as T
  }, { method, url, body })
}

async function saveAfterTaxPlanningObjective(page: Page, projectId: number): Promise<void> {
  const saved = await browserJson<{ revision: number }>(page, 'PUT', `/api/projects/${projectId}/planning-config`, {
    planning_config: {
      objective: { sense: 'maximize', expression: 'system.after_tax_npv' },
      variables: {
        pv_cap: {
          device_ref: 'pv1', parameter: 'rated_capacity_kwp',
          lower_bound: '50', upper_bound: '200', unit: 'kWp',
        },
      },
      constraints: {},
    },
    expected_revision: null,
  })
  expect(saved.revision).toBeGreaterThan(0)
}

async function updatePvEconomicsAndFreeze(page: Page, projectId: number, economics: Record<string, unknown>, versionName: string): Promise<void> {
  const view = await browserJson<{ draft: { revision: number } }>(page, 'GET', `/api/projects/${projectId}`)
  const put = await browserJson<{ revision: number }>(page, 'PUT', `/api/projects/${projectId}/draft`, {
    expected_revision: view.draft.revision,
    commands: [
      {
        id: `upd-pv-econ-${Date.now()}`,
        unit: 'model',
        type: 'model.upsert_device',
        payload: { name: 'pv1', economics },
      },
    ],
  })
  await browserJson(page, 'POST', `/api/projects/${projectId}/versions`, {
    name: versionName,
    reason: 'snapshot_freeze',
    expected_revision: put.revision,
  })
}

/** 任务中心提交(K=1/N=2/付款, 1.8.0 无维护费提交参数), 走 UI。 */
async function submitEvaluationViaUI(page: Page): Promise<void> {
  await page.getByRole('navigation', { name: /工作台|Workspace/i }).getByText('任务中心').click({ timeout: 30_000 })
  await page.getByRole('button', { name: /提交任务|Submit task/i }).first().click({ timeout: 30_000 })
  await page.locator('#task-type').selectOption('optimization')
  await page.locator('#task-construction-period').fill('1')
  await page.locator('#task-operation-years').fill('2')
  await page.locator('#task-discount-rate').fill('0.08')
  await page.locator('#task-construction-payments').fill('[{"t": 0, "ratio": 0.6}, {"t": 1, "ratio": 0.4}]')
  const submitBtn = page.getByRole('button', { name: /提交任务|Submit task/i }).last()
  await expect(submitBtn).toBeEnabled({ timeout: 10_000 })
  await submitBtn.click({ timeout: 30_000 })
  await expect(page.getByRole('dialog')).toBeHidden({ timeout: 30_000 })
  await expect(page.locator('.ies-table__row').first()).toBeVisible({ timeout: 15_000 })
}

async function waitCompleted(page: Page): Promise<void> {
  await page.locator('.ies-table__row').first().click({ timeout: 30_000 })
  await expect(page.locator('.ies-task-detail')).toBeVisible({ timeout: 10_000 })
  const detailBadge = page.locator('.ies-task-detail .ies-badge__label').first()
  await expect(async () => {
    const text = (await detailBadge.textContent()) ?? ''
    expect(text).toMatch(/已完成|Completed/i)
  }).toPass({ timeout: 300_000, intervals: [10_000] })
}

async function openResults(page: Page): Promise<void> {
  const viewResults = page.getByRole('link', { name: /查看结果|View results/i })
  await expect(viewResults).toBeVisible({ timeout: 10_000 })
  await viewResults.click({ timeout: 30_000 })
  await expect(page).toHaveURL(/\/results/)
}

async function captureTaxCard(page: Page): Promise<{
  vatRows: Array<{ label: string; cols: string[] }>
  refundRows: Array<{ label: string; value: string }>
  incomeRows: Array<{ label: string; cols: string[] }>
  flowRows: Array<{ label: string; value: string }>
  npv: string
}> {
  const card = page.locator('section.ies-card').filter({
    has: page.getByRole('heading', { name: /评价现金流[（(]封存[）)]|Sealed evaluation/i }),
  })
  await expect(card).toBeVisible({ timeout: 30_000 })
  const npvDd = card.locator('xpath=.//dl[contains(@class,"ies-kpi")][./dt[normalize-space()="NPV"]]/dd')
  const npv = norm((await npvDd.getAttribute('title')) || (await npvDd.textContent()))

  const readMultiRows = async (table: ReturnType<Page['locator']>) => {
    await expect(table).toBeVisible({ timeout: 30_000 })
    const count = await table.locator('tbody tr').count()
    const rows: Array<{ label: string; cols: string[] }> = []
    for (let i = 0; i < count; i += 1) {
      const tds = table.locator('tbody tr').nth(i).locator('td')
      const cellCount = await tds.count()
      const cols: string[] = []
      for (let c = 1; c < cellCount; c += 1) cols.push(norm(await tds.nth(c).textContent()))
      rows.push({ label: norm(await tds.nth(0).textContent()), cols })
    }
    return rows
  }
  const readPairRows = async (table: ReturnType<Page['locator']>) => {
    await expect(table).toBeVisible({ timeout: 30_000 })
    const count = await table.locator('tbody tr').count()
    const rows: Array<{ label: string; value: string }> = []
    for (let i = 0; i < count; i += 1) {
      const tds = table.locator('tbody tr').nth(i).locator('td')
      rows.push({ label: norm(await tds.nth(0).textContent()), value: norm(await tds.nth(1).textContent()) })
    }
    return rows
  }

  await page.getByRole('tab', { name: '过程与税务' }).click()
  const vatCard = page.locator('section.ies-card').filter({
    has: page.getByRole('heading', { name: '增值税与退款计划', exact: true }),
  })
  await expect(vatCard.locator('.ies-chart svg')).toBeVisible({ timeout: 30_000 })
  await vatCard.getByRole('button', { name: /查看明细数据/ }).click()

  const vatTable = page.getByRole('table', { name: /增值税/ })
  const vatPage1 = await readMultiRows(vatTable)
  expect(vatPage1.length).toBe(20)
  await page.getByRole('navigation', { name: '表格分页导航' }).getByRole('button', { name: '下一页' }).click()
  const vatPage2 = await readMultiRows(vatTable)
  expect(vatPage2.length).toBe(16)
  const vatRows = [...vatPage1, ...vatPage2].map((r) => ({
    label: `${r.label} / ${r.cols[0]}`,
    cols: r.cols.slice(1),
  }))

  await page.getByRole('tab', { name: /退款计划/ }).click()
  const refundRows = await readPairRows(page.getByRole('table', { name: /退款计划/ }))
  await page.getByRole('button', { name: /返回过程与税务/ }).click()

  const incomeCard = page.locator('section.ies-card').filter({
    has: page.getByRole('heading', { name: '所得税、计税折旧、亏损与派生税费', exact: true }),
  })
  await expect(incomeCard.locator('.ies-chart svg').first()).toBeVisible({ timeout: 30_000 })
  await incomeCard.getByRole('button', { name: /查看明细数据/ }).click()
  const incomeRows = await readMultiRows(page.getByRole('table', { name: /所得税/ }))
  await page.getByRole('button', { name: /返回过程与税务/ }).click()

  await page.getByRole('tab', { name: '财务与现金流' }).click()
  const cfCard = page.locator('section.ies-card').filter({
    has: page.getByRole('heading', { name: /逐年现金流 CF\[0\.\.E\]/ }),
  })
  await cfCard.getByRole('button', { name: /查看明细数据/ }).click()
  const flowRows = await readPairRows(page.getByRole('table', { name: /完整税后现金流/ }))
  await page.getByRole('button', { name: /返回财务与现金流/ }).click()

  return { vatRows, refundRows, incomeRows, flowRows, npv }
}

function expectCashIdentity(fin: SealedEvaluation): void {
  const yearOfMonth = (m: number): number => Math.ceil(m / 12)
  const opNet = new Map(fin.annual_operation.map((a) => [a.financial_year, Number(a.net)]))
  const taxByYear = new Map(fin.tax_cash.income.map((r) => [r.year, Number(r.tax)]))
  const paidByYear = new Map<number, number>()
  const arrivedByYear = new Map<number, number>()
  for (const row of fin.tax_cash.vat) {
    const y = yearOfMonth(row.month)
    paidByYear.set(y, (paidByYear.get(y) ?? 0) + Number(row.paid))
    arrivedByYear.set(y, (arrivedByYear.get(y) ?? 0) + Number(row.refund_arrived))
  }
  const payByT = new Map<number, number>()
  for (const p of fin.payments_applied) {
    payByT.set(p.t, (payByT.get(p.t) ?? 0) + Number(p.amount))
  }
  const salvageByT = new Map<number, number>()
  for (const s of fin.salvage_recoveries ?? []) {
    salvageByT.set(s.t, (salvageByT.get(s.t) ?? 0) + Number(s.amount))
  }
  const ncfByT = new Map<number, number>()
  for (const n of fin.net_cashflows) {
    const signed = n.direction === 'inflow' ? Number(n.amount) : -Number(n.amount)
    ncfByT.set(n.t, (ncfByT.get(n.t) ?? 0) + signed)
  }
  expect(fin.annual_net_flows.length).toBe(fin.evaluation_years + 1)
  fin.annual_net_flows.forEach((amount, t) => {
    const expected =
      -(payByT.get(t) ?? 0) +
      (opNet.get(t) ?? 0) -
      (paidByYear.get(t) ?? 0) +
      (arrivedByYear.get(t) ?? 0) -
      (taxByYear.get(t) ?? 0) +
      (salvageByT.get(t) ?? 0) +
      (ncfByT.get(t) ?? 0)
    approx(Number(amount), expected, 1e-6, 1e-4)
  })
}

async function fetchResult(page: Page, pid: number, taskId: number): Promise<any> {
  const result = await browserJson<any>(page, 'GET', `/api/projects/${pid}/tasks/${taskId}/result`)
  const fin = result.result.financial_evaluation as SealedEvaluation
  expect(fin.status).toBe('evaluated')
  expect(result.result.financial_absence).toBeNull()
  return result
}

async function fetchSealed(page: Page, pid: number, taskId: number): Promise<SealedEvaluation> {
  const result = await fetchResult(page, pid, taskId)
  return result.result.financial_evaluation as SealedEvaluation
}

function excelFinancialPairs(xlsxPath: string): Array<[string, string | number]> {
  const script = String.raw`
import json, sys, zipfile, xml.etree.ElementTree as ET
f = zipfile.ZipFile(sys.argv[1])
ns = {'m':'http://schemas.openxmlformats.org/spreadsheetml/2006/main', 'r':'http://schemas.openxmlformats.org/officeDocument/2006/relationships'}
wb = ET.fromstring(f.read('xl/workbook.xml'))
rels = ET.fromstring(f.read('xl/_rels/workbook.xml.rels'))
targets = {x.attrib['Id']: x.attrib['Target'] for x in rels}
sheet = next(s for s in wb.find('m:sheets', ns) if s.attrib['name'] == '财务摘要')
target = targets[sheet.attrib['{'+ns['r']+'}id']]
path = target.lstrip('/') if target.startswith('/') else 'xl/' + target
shared = []
if 'xl/sharedStrings.xml' in f.namelist():
  root = ET.fromstring(f.read('xl/sharedStrings.xml'))
  shared = [''.join(t.text or '' for t in si.findall('.//m:t', ns)) for si in root]
rows = []
root = ET.fromstring(f.read(path))
for row in root.findall('.//m:sheetData/m:row', ns):
  if int(row.attrib['r']) < 3: continue
  cells = {}
  for c in row.findall('m:c', ns):
    col = ''.join(x for x in c.attrib['r'] if x.isalpha())
    v = c.find('m:v', ns)
    inline = c.find('m:is', ns)
    if c.attrib.get('t') == 's' and v is not None: value = shared[int(v.text)]
    elif inline is not None: value = ''.join(t.text or '' for t in inline.findall('.//m:t', ns))
    elif v is not None:
      raw = v.text or ''
      try: value = int(raw)
      except ValueError:
        try: value = float(raw)
        except ValueError: value = raw
    else: value = None
    cells[col] = value
  if cells.get('A') is None: break
  rows.append([cells.get('A'), cells.get('B')])
print(json.dumps(rows, ensure_ascii=False))
`
  return JSON.parse(execFileSync('python3', ['-c', script, xlsxPath], { encoding: 'utf8' })) as Array<[string, string | number]>
}

function expectedExcelFinancialPairs(fin: SealedEvaluation): Array<[string, string | number]> {
  const ccy = fin.currency
  const rows: Array<[string, string | number]> = [
    ['评价年限 E / Evaluation years', fin.evaluation_years],
    ['评价视角 / Evaluation perspective', '项目全投资 (project) / Project investment'],
    ['建设期 K(财务时点 t=0..K) / Construction period', fin.construction_period],
    ['运营年限 N(第 j 年落 t=K+j) / Operation years', fin.operation_years],
    ['币种 / Currency', ccy],
    ['价格口径 / Price basis', fin.price_basis],
    ['基年 / Base year', fin.base_year],
    ['折现率(冻结) / Discount rate', fin.discount_rate],
    ['建设总额 C / Construction total', `${fin.construction_total} ${fin.construction_total_unit}`],
  ]
  for (const item of fin.payments_applied) {
    rows.push([`建设付款 t=${item.t} / Payment t=${item.t}`, `${item.ratio} × C = ${item.amount} ${ccy}`])
  }
  for (let i = 0; i < fin.annual_operation.length; i += 1) {
    const item = fin.annual_operation[i]
    rows.push([
      `运营年第 ${i + 1} 年(t=${item.financial_year}) / Year ${i + 1}`,
      `能源 ${item.energy_net} − 可变 ${item.variable_om} ` +
        `− 固定 ${item.fixed_om} − 维护 ${item.maintenance} ` +
        `− 需量 ${item.demand_charge} = 净额 ${item.net} ${ccy}`,
    ])
  }
  for (const item of fin.evaluation.rows) {
    rows.push([`CF[t=${item.year}] 净额 / Net`, `${item.net} ${ccy}`])
    rows.push([
      `CF[t=${item.year}] 贴现/累计/贴现累计`,
      `${item.discounted} / ${item.cumulative} / ${item.cumulative_discounted} ${ccy}`,
    ])
  }
  for (const item of fin.net_cashflows) {
    rows.push([`显式净现金 ${item.id} t=${item.t} ${item.direction} / Explicit net cashflow`, `${item.amount} ${ccy}`])
  }
  if (fin.net_cashflows.length === 0) rows.push(['显式净现金 / Explicit net cashflows', '无项目 / None'])
  for (let i = 0; i < fin.annual_net_flows.length; i += 1) {
    rows.push([`税后现金流 CF[t=${i}] / After-tax CF[t=${i}]`, `${fin.annual_net_flows[i]} ${ccy}`])
  }
  rows.push(['评价口径 / Comparison mode', fin.comparison.mode])
  for (const item of fin.tax_cash.vat) {
    const head = `增值税 ${item.pool} m=${item.month} / VAT ${item.pool} m=${item.month}`
    rows.push([`${head} 实缴 / paid`, `${item.paid} ${ccy}`])
    rows.push([`${head} 确认退款 / claimed`, `${item.refund_claimed} ${ccy}`])
    rows.push([`${head} 到账退款 / arrived`, `${item.refund_arrived} ${ccy}`])
    rows.push([`${head} 期末结转 / carry`, `${item.carry} ${ccy}`])
    rows.push([`${head} 期末退款应收(非现金) / receivable`, `${item.receivable} ${ccy}`])
  }
  if (fin.tax_cash.vat.length === 0) rows.push(['增值税 / VAT', '无适用规则 / No applicable rules'])
  for (const item of fin.tax_cash.refunds) {
    const horizon = fin.evaluation_years * 12
    const post = item.arrival_period > horizon ? '(期后应收，非期内现金)' : ''
    rows.push([
      `退款 ${item.pool} 确认m=${item.period}→到账m=${item.arrival_period}${post} / Refund ${item.pool} confirm m=${item.period}→arrive m=${item.arrival_period}`,
      `${item.amount} ${ccy}`,
    ])
  }
  if (fin.tax_cash.refunds.length === 0) rows.push(['退款计划 / Refunds', '无适用规则 / No applicable rules'])
  for (const item of fin.tax_cash.income) {
    const label = item.rule ? ` ${item.rule}` : ''
    const head = `所得税${label} y=${item.year} / Income${label} y=${item.year}`
    rows.push([`${head} 税基 / base`, `${item.taxable_base} ${ccy}`])
    rows.push([`${head} 抵亏 / used`, `${item.loss_used} ${ccy}`])
    rows.push([`${head} 新生亏损 / generated`, `${item.loss_generated} ${ccy}`])
    rows.push([`${head} 到期核销 / expired`, `${item.loss_expired} ${ccy}`])
    rows.push([`${head} 应计税额 / assessed`, `${item.assessed} ${ccy}`])
    rows.push([`${head} 税额 / tax`, `${item.tax} ${ccy}`])
  }
  if (fin.tax_cash.income.length === 0) rows.push(['所得税 / Income tax', '无适用规则 / No applicable rules'])
  for (const item of fin.tax_cash.depreciation) {
    const identity = typeof item.base_from === 'string' ? item.base_from : JSON.stringify(item.base_from)
    const catOrRule = item.tax_category || item.rule || ''
    rows.push([
      `计税折旧 ${catOrRule} ${identity} y=${item.year} / Depreciation ${catOrRule} ${identity} y=${item.year}`,
      `${item.amount} ${ccy}`,
    ])
  }
  if (fin.tax_cash.depreciation.length === 0) rows.push(['计税折旧 / Depreciation', '无适用规则 / No applicable rules'])
  for (const item of fin.tax_cash.loss_balances) {
    const label = item.rule ? ` ${item.rule}` : ''
    rows.push([
      `亏损余额${label} ${item.vintage_id} y=${item.year} (可用至y=${item.last_usable_year}) / Loss balance`,
      `${item.amount} ${ccy}`,
    ])
  }
  if (fin.tax_cash.loss_balances.length === 0) rows.push(['亏损余额 / Loss balances', '无适用规则 / No applicable rules'])
  rows.push(['净现值 NPV / NPV', `${fin.evaluation.npv} ${fin.evaluation.npv_unit}`])
  rows.push([
    '内部收益率 IRR / IRR',
    fin.evaluation.irr !== null ? `${fin.evaluation.irr} / ${fin.evaluation.irr_status}` : `— / ${fin.evaluation.irr_status}`,
  ])
  for (const [key, title, value, unit, status] of [
    ['static', '静态回收期', fin.evaluation.static_payback, fin.evaluation.static_payback_unit, fin.evaluation.static_status],
    ['dynamic', '动态回收期', fin.evaluation.dynamic_payback, fin.evaluation.dynamic_payback_unit, fin.evaluation.dynamic_status],
  ] as const) {
    rows.push([
      `${title} / ${key} payback`,
      value !== null ? `${value} ${unit} / ${status}` : `— / ${status}`,
    ])
  }
  return rows
}

test.describe('D3 (1.8.0): 税务主链(财务页→提交→求解→税额→评估→Excel)', () => {
  test.setTimeout(900_000)

  test('非零税额全链 + 三方对账', async ({ browser }) => {
    const username = uniqueName('d3-tax')
    const password = strongPassword('Init')
    const projectName = uniqueName('D3 税务主链项目')
    const profileId = `d3_base_${Date.now()}`
    const apiCtx = await browser.newContext({ baseURL: APP })
    await createEngineer(apiCtx.request, username, password)
    const token = await loginToken(apiCtx.request, username, password)
    const pid = await scaffoldProject(requestJson, apiCtx.request, token, projectName, profileId, {
      scenario: 'pv_export',
      extraTaxCategories: {
        op_overhaul_deduct: {
          kind: 'operating', display_name: '可抵扣大修',
          vat_rate: { value: '0', unit: '1' }, deductible_ratio: { value: '1', unit: '1' },
          credit_pool: null, cit_included: true,
        },
        op_overhaul_nondeduct: {
          kind: 'operating', display_name: '不可抵扣大修',
          vat_rate: { value: '0', unit: '1' }, deductible_ratio: { value: '1', unit: '1' },
          credit_pool: null, cit_included: false,
        },
      },
      deviceEconomics: { pv1: pvTaxEconomics() },
    })

    const context: BrowserContext = await browser.newContext()
    const page: Page = await context.newPage()
    const session = await createSession(page, username, password)

    await page.getByText(projectName).click({ timeout: 30_000 })
    await expect(page).toHaveURL(/\/projects\/\d+\/tasks$/)
    await expect(page.getByRole('button', { name: /提交任务|Submit task/i }).first()).toBeVisible()

    const profile = taxProfile(`d3_tax_${Date.now()}`)
    await registerAndBindTaxProfile(page, profile)
    await saveAfterTaxPlanningObjective(page, pid)

    await submitEvaluationViaUI(page)
    await waitCompleted(page)
    await openResults(page)
    await expect(page.getByText(/评价现金流[（(]封存[）)]|Sealed evaluation/i)).toBeVisible({ timeout: 30_000 })
    const taxCard = await captureTaxCard(page)

    const listed = await browserJson<{ items: TaskListItem[] }>(page, 'GET', `/api/projects/${pid}/tasks?limit=10`)
    const taskId: number = listed.items[0].id
    const fin = await fetchSealed(page, pid, taskId)
    const taskDetail = await browserJson<any>(page, 'GET', `/api/projects/${pid}/tasks/${taskId}`)
    const taskInputs = await browserJson<any>(page, 'GET', `/api/projects/${pid}/tasks/${taskId}/inputs`)
    expect(fin.evaluation_years).toBe(3)
    expect(fin.construction_period).toBe(1)
    expect(fin.operation_years).toBe(2)
    expect(fin.tax_cash.vat.length).toBe(36)

    expect(fin.annual_operation).toHaveLength(2)
    for (const op of fin.annual_operation) {
      approx(Number(op.energy_net), HAND_ANNUAL.energyNet, 1e-9, 1e-2)
      approx(Number(op.fixed_om), HAND_ANNUAL.fixedOm, 1e-9, 1e-2)
      approx(Number(op.variable_om), 0, 1e-9, 1e-6)
    }
    approx(Number(fin.annual_operation[0].maintenance), 100, 1e-6, 1e-4)
    approx(Number(fin.annual_operation[1].maintenance), 50, 1e-6, 1e-4)
    approx(Number(fin.construction_total), HAND_ANNUAL.constructionTotal, 1e-9, 1e-2)
    approx(Number(fin.annual_fixed_om), HAND_ANNUAL.annualFixedOm, 1e-9, 1e-2)

    for (const row of fin.tax_cash.vat) {
      const hand = HAND_VAT[row.month - 1]
      approx(Number(row.paid), hand.paid, 1e-9, 1e-3)
      approx(Number(row.carry), hand.carry, 1e-9, 1e-3)
      approx(Number(row.refund_claimed), hand.claimed, 1e-9, 1e-6)
      approx(Number(row.refund_arrived), hand.arrived, 1e-9, 1e-6)
      expect(Math.min(Number(row.paid), Number(row.carry))).toBeLessThan(1e-6)
    }
    const paidTotal = fin.tax_cash.vat.reduce((s, r) => s + Number(r.paid), 0)
    expect(paidTotal).toBeGreaterThan(10000)

    expect(fin.tax_cash.income.length).toBe(3)
    for (const row of fin.tax_cash.income) {
      approx(Number(row.taxable_base), HAND_ANNUAL.incomeBase[row.year as 1 | 2 | 3], 1e-9, 1e-2)
      approx(Number(row.tax), HAND_ANNUAL.incomeTax[row.year as 1 | 2 | 3], 1e-9, 1e-2)
      approx(Number(row.tax), 0.25 * (Number(row.taxable_base) - Number(row.loss_used)), 1e-9, 1e-2)
    }
    expect(fin.tax_cash.depreciation.length).toBe(2)
    for (const row of fin.tax_cash.depreciation) {
      approx(Number(row.amount), HAND_ANNUAL.depreciation[row.year as 2 | 3], 1e-9, 1e-2)
    }

    const refundIn = fin.tax_cash.refunds.find((r) => r.period === 14)
    approx(Number(refundIn?.amount), 500, 1e-9, 1e-6)
    expect(refundIn?.arrival_period).toBe(16)
    const refundPost = fin.tax_cash.refunds.find((r) => r.period === 20)
    approx(Number(refundPost?.amount), 1500, 1e-9, 1e-6)
    expect(refundPost?.arrival_period).toBe(40)

    fin.annual_net_flows.forEach((amount, t) => {
      approx(Number(amount), HAND_ANNUAL.cashFlows[t], 1e-9, 1e-2)
    })
    approx(Number(fin.evaluation.npv), HAND_ANNUAL.npv, 1e-9, 1e-2)

    const fullResult = await fetchResult(page, pid, taskId)
    const pvCap = (fullResult.result.planning_solution?.params ?? []).find(
      (item: { variable: string }) => item.variable === 'pv_cap',
    )
    approx(Number(pvCap.value), 200, 1e-9, 1e-2)
    expect(taskInputs.inputs.frozen_refs.planning_revision).toBeGreaterThan(0)
    expect(taskInputs.inputs.frozen_refs.finance_profile_id).toBe((profile.profile as { id: string }).id)
    expectCashIdentity(fin)

    expect(taxCard.vatRows.length).toBe(36)
    expect(taxCard.incomeRows.length).toBe(3)
    expect(taxCard.refundRows.length).toBe(2)
    expect(taxCard.flowRows.length).toBe(4)
    expect(taxCard.npv).toContain(fin.evaluation.npv)

    await page.getByRole('navigation', { name: /工作台|Workspace/i }).getByText('导出').click({ timeout: 30_000 })
    await expect(page).toHaveURL(/\/export$/)
    const downloadPromise = page.waitForEvent('download', { timeout: 120_000 })
    await page.getByRole('button', { name: /导出 Excel 报告|Export Excel report/i }).click({ timeout: 30_000 })
    const download = await downloadPromise
    expect(download.suggestedFilename()).toMatch(/\.xlsx$/)
    const outPath = path.join(OUT_DIR, 'd3-tax-report.xlsx')
    await download.saveAs(outPath)
    const workbookPairs = excelFinancialPairs(outPath)
    expect(workbookPairs).toEqual(expectedExcelFinancialPairs(fin))
    void taskDetail

    await apiCtx.close()
    session.assertNoErrors()
    await context.close()
  })

  test('历史任务切换：旧结果不变', async ({ browser }) => {
    const username = uniqueName('d3-switch')
    const password = strongPassword('Init')
    const projectName = uniqueName('D3 切换项目')
    const apiCtx = await browser.newContext({ baseURL: APP })
    await createEngineer(apiCtx.request, username, password)
    const token = await loginToken(apiCtx.request, username, password)
    const pid = await scaffoldProject(requestJson, apiCtx.request, token, projectName, `d3-sw-${Date.now()}`, {
      scenario: 'pv_export',
      extraTaxCategories: {
        op_overhaul_deduct: {
          kind: 'operating', display_name: '可抵扣大修',
          vat_rate: { value: '0', unit: '1' }, deductible_ratio: { value: '1', unit: '1' },
          credit_pool: null, cit_included: true,
        },
        op_overhaul_nondeduct: {
          kind: 'operating', display_name: '不可抵扣大修',
          vat_rate: { value: '0', unit: '1' }, deductible_ratio: { value: '1', unit: '1' },
          credit_pool: null, cit_included: false,
        },
      },
      deviceEconomics: { pv1: pvTaxEconomics('88.49557522', '50') },
    })
    const context: BrowserContext = await browser.newContext()
    const page: Page = await context.newPage()
    const session = await createSession(page, username, password)
    await page.getByText(projectName).click({ timeout: 30_000 })
    await expect(page).toHaveURL(/\/projects\/\d+\/tasks$/)
    const profile = taxProfile(`d3_switch_${Date.now()}`)
    await registerAndBindTaxProfile(page, profile)
    await saveAfterTaxPlanningObjective(page, pid)
    await submitEvaluationViaUI(page)
    await waitCompleted(page)

    // 修改设备 pv1 大修费用为 200/300 并冻结新版本后提交任务2
    await updatePvEconomicsAndFreeze(page, pid, pvTaxEconomics('176.99115044', '300'), '大修调整基线')
    await submitEvaluationViaUI(page)
    await waitCompleted(page)

    const listed = await browserJson<{ items: TaskListItem[] }>(page, 'GET', `/api/projects/${pid}/tasks?limit=10`)
    const ids = (listed.items as TaskListItem[]).map((t) => t.id).sort((a, b) => a - b)
    expect(ids.length).toBe(2)
    const task1 = ids[0]
    const finBefore = await fetchSealed(page, pid, task1)
    const finSecond = await fetchSealed(page, pid, ids[1])
    approx(Number(finBefore.annual_operation[0].maintenance), 100, 1e-5, 1e-3)
    approx(Number(finSecond.annual_operation[0].maintenance), 200, 1e-5, 1e-3)

    // 更改当前工作区画像税率后，历史任务仍读取各自冻结快照
    const changedProfile = taxProfile(`d3_switch_edited_${Date.now()}`)
    changedProfile.income_tax.rate.value = '0.15'
    await registerAndBindTaxProfile(page, changedProfile)
    await page.getByRole('navigation', { name: /工作台|Workspace/i }).getByText('任务中心').click({ timeout: 30_000 })
    await page.locator('.ies-table__row').first().click({ timeout: 30_000 })

    await openResults(page)
    const selector = page.getByLabel('证据包状态', { exact: true })
    await expect(selector).toBeVisible({ timeout: 30_000 })
    expect(await selector.locator('option').count()).toBe(2)
    await page.getByRole('tab', { name: '财务与现金流' }).click()
    await page.locator('section.ies-card').filter({
      has: page.getByRole('heading', { name: '运营年度分量', exact: true }),
    }).getByRole('button', { name: /查看明细数据/ }).click()
    const annualTable = async (): Promise<string[]> => {
      const table = page.getByRole('table', { name: '运营年度分量', exact: true })
      const count = await table.locator('tbody tr').count()
      const values: string[] = []
      for (let i = 0; i < count; i += 1) {
        values.push(norm(await table.locator('tbody tr').nth(i).locator('td').nth(4).textContent()))
      }
      return values
    }
    await selector.selectOption({ index: 0 })
    await expect.poll(async () => (await annualTable()).join('|'), { timeout: 30_000 }).toContain(String(finBefore.annual_operation[0].maintenance))
    await selector.selectOption({ index: 1 })
    await expect.poll(async () => (await annualTable()).join('|'), { timeout: 30_000 }).toContain(String(finSecond.annual_operation[0].maintenance))
    await selector.selectOption({ index: 0 })
    await expect.poll(async () => (await annualTable()).join('|'), { timeout: 30_000 }).toContain(String(finBefore.annual_operation[0].maintenance))
    expect(await fetchSealed(page, pid, task1)).toEqual(finBefore)

    await apiCtx.close()
    session.assertNoErrors()
    await context.close()
  })

  test('无可用结果不可导出', async ({ browser }) => {
    const username = uniqueName('d3-noexp')
    const password = strongPassword('Init')
    const projectName = uniqueName('D3 无结果项目')
    const apiCtx = await browser.newContext({ baseURL: APP })
    await createEngineer(apiCtx.request, username, password)
    const token = await loginToken(apiCtx.request, username, password)
    await scaffoldProject(requestJson, apiCtx.request, token, projectName, `d3-ne-${Date.now()}`)

    const context: BrowserContext = await browser.newContext()
    const page: Page = await context.newPage()
    const session = await createSession(page, username, password)
    await page.getByText(projectName).click({ timeout: 30_000 })
    await expect(page).toHaveURL(/\/projects\/\d+\/tasks$/)
    await page.getByRole('navigation', { name: /工作台|Workspace/i }).getByText('导出').click({ timeout: 30_000 })
    await expect(page).toHaveURL(/\/export$/)
    await expect(page.getByText(/暂无可用结果/).first()).toBeVisible({ timeout: 30_000 })
    await expect(page.getByRole('button', { name: /导出 Excel 报告|Export Excel report/i })).toBeDisabled()

    await apiCtx.close()
    session.assertNoErrors()
    await context.close()
  })

  test('财务保存错误保留编辑并显示诊断', async ({ browser }) => {
    const username = uniqueName('d3-finerr')
    const password = strongPassword('Init')
    const projectName = uniqueName('D3 财务纠错项目')
    const apiCtx = await browser.newContext({ baseURL: APP })
    await createEngineer(apiCtx.request, username, password)
    const token = await loginToken(apiCtx.request, username, password)
    const pid = await scaffoldProject(requestJson, apiCtx.request, token, projectName, `d3-err-${Date.now()}`)

    const context: BrowserContext = await browser.newContext()
    const page: Page = await context.newPage()
    const session = await createSession(page, username, password)
    await page.getByText(projectName).click({ timeout: 30_000 })
    await page.getByRole('navigation', { name: /工作台|Workspace/i }).getByText('财务配置').click({ timeout: 30_000 })
    await expect(page).toHaveURL(/\/finance$/)

    // 非法 YAML/JSON: 本地拦截, 输入保留
    const badYaml = 'schema: ies.finance-profile\ntax_categories: [broken'
    await page.locator('#finance-profile-doc').fill(badYaml, { timeout: 30_000 })
    await page.getByRole('button', { name: '登记', exact: true }).click({ timeout: 30_000 })
    await expect(page.getByText(/解析失败|parse|invalid/i).first()).toBeVisible({ timeout: 10_000 })
    expect(await page.locator('#finance-profile-doc').inputValue()).toBe(badYaml)

    // 后端字段诊断: 未知科目 kind, 输入保留并展示错误
    const profile: Record<string, any> = taxProfile(`d3_error_${Date.now()}`)
    const badDoc = JSON.stringify({
      ...profile,
      tax_categories: { ...profile.tax_categories, bogus: { kind: 'no_such_kind' } },
    })
    await page.locator('#finance-profile-doc').fill(badDoc, { timeout: 30_000 })
    await page.getByRole('button', { name: '登记', exact: true }).click({ timeout: 30_000 })
    await expect(page.locator('.ies-alert--error').first()).toBeVisible({ timeout: 30_000 })
    expect(await page.locator('#finance-profile-doc').inputValue()).toBe(badDoc)

    // 修复后登记并引用
    await page.locator('#finance-profile-doc').fill(JSON.stringify(profile, null, 2), { timeout: 30_000 })
    await page.getByRole('button', { name: '登记', exact: true }).click({ timeout: 30_000 })
    await expect(page.getByText('登记成功')).toBeVisible({ timeout: 30_000 })
    const profileId = (profile.profile as { id: string }).id
    await page.locator('#finance-profile-select').selectOption(profileId, { timeout: 30_000 })
    await page.getByRole('button', { name: '引用/切换', exact: true }).click({ timeout: 30_000 })
    await expect(page.getByText(`已引用画像 ${profileId}`)).toBeVisible({ timeout: 30_000 })

    await apiCtx.close()
    session.assertNoErrors([
      { method: 'POST', path: '/api/finance-profiles', status: 400, times: 1 },
    ])
    await context.close()
    void pid
  })

  test('S2 (1.8.0): 资本化大修自动折旧 + 期末残值回收 + 显式净现金→结果→Excel→草稿隔离', async ({ browser }) => {
    const username = uniqueName('s2-fin')
    const password = strongPassword('Init')
    const projectName = uniqueName('S2 资本化大修与残值')
    const apiCtx = await browser.newContext({ baseURL: APP })
    await createEngineer(apiCtx.request, username, password)
    const token = await loginToken(apiCtx.request, username, password)
    // pv1 第 1 运营年 (y=2) 大修 100 CNY (tax_exclusive) 绑定 capital 科目 cap_overhaul (VAT 13%, 折旧 2 年, 残值率 10%, 自动残值回收)
    const pid = await scaffoldProject(requestJson, apiCtx.request, token, projectName, 's2-base-' + Date.now(), {
      scenario: 'pv_export',
      extraTaxCategories: {
        cap_overhaul: {
          kind: 'capital',
          display_name: '资本化大修',
          vat_rate: { value: '0', unit: '1' },
          deductible_ratio: { value: '1', unit: '1' },
          credit_pool: null,
          depreciation: { method: 'straight_line', life_years: 2, residual_ratio: { value: '0.1', unit: '1' }, salvage_recovery: true },
        },
        op_overhaul_nondeduct: {
          kind: 'operating',
          display_name: '不可抵扣大修',
          vat_rate: { value: '0', unit: '1' },
          deductible_ratio: { value: '1', unit: '1' },
          credit_pool: null,
          cit_included: false,
        },
      },
      deviceEconomics: { pv1: pvTaxEconomics('100', '50', 'cap_overhaul') },
    })

    const context = await browser.newContext()
    const page = await context.newPage()
    const session = await createSession(page, username, password)
    await page.getByText(projectName).click({ timeout: 30_000 })

    const profile: Record<string, any> = taxProfile('s2-net-' + Date.now())
    profile.tax_categories.cap_overhaul = {
      kind: 'capital',
      display_name: '资本化大修换件',
      vat_rate: { value: '0.13', unit: '1' },
      deductible_ratio: { value: '1', unit: '1' },
      credit_pool: 'main_pool',
      depreciation: {
        method: 'straight_line',
        life_years: 2,
        residual_ratio: { value: '0.1', unit: '1' },
        salvage_recovery: true,
      },
    }
    profile.amounts = {
      end_bonus_amt: { unit: 'CNY', axis: 'scalar', constant: { value: '50', unit: 'CNY' }, terms: {} },
    }
    profile.net_cashflows = {
      replacement_recovery: {
        at: { kind: 'evaluation_end' },
        direction: 'inflow',
        amount: { kind: 'amount_ref', id: 'end_bonus_amt' },
      },
    }
    await registerAndBindTaxProfile(page, profile)
    await saveAfterTaxPlanningObjective(page, pid)
    await submitEvaluationViaUI(page)
    await waitCompleted(page)
    await openResults(page)

    const listed = await browserJson<{ items: TaskListItem[] }>(page, 'GET', `/api/projects/${pid}/tasks?limit=10`)
    const taskId = Number(listed.items[0].id)
    const fin = await fetchSealed(page, pid, taskId)
    const frozenInputs = await browserJson<any>(page, 'GET', `/api/projects/${pid}/tasks/${taskId}/inputs`)
    expect(frozenInputs.inputs.frozen_refs.finance_profile_id).toBe(profile.profile.id)

    // 1) 资本化大修资产: basis=100 (tax_exclusive), y=3 计提折旧 100*(1-0.1)/2 = 45, 期末残值回收 100-45 = 55
    const overhaulAssetId = 'maintenance:pv1:overhaul_y1:op_year_1'
    const overhaulDepr = fin.tax_cash.depreciation.filter((row) => row.base_from === overhaulAssetId)
    expect(overhaulDepr.map((r) => r.year)).toEqual([3])
    approx(Number(overhaulDepr[0].amount), 45, 1e-6, 1e-4)

    const salvage = (fin.salvage_recoveries ?? []).find((s) => s.asset_id === overhaulAssetId)!
    expect(salvage).toBeTruthy()
    expect(salvage.t).toBe(3)
    approx(Number(salvage.amount), 55, 1e-6, 1e-4)

    expect(fin.net_cashflows).toHaveLength(1)
    expect(fin.net_cashflows[0]).toMatchObject({ id: 'replacement_recovery', direction: 'inflow', t: 3 })
    approx(Number(fin.net_cashflows[0].amount), 50, 1e-6, 1e-4)
    expectCashIdentity(fin)

    // 2) 结果页验证期末残值回收 + 显式净现金 + 计税折旧表
    await page.getByRole('tab', { name: '财务与现金流' }).click()
    await expect(page.locator('tr').filter({ hasText: 'replacement_recovery / CF[t=3]' })).toBeVisible()
    await expect(page.locator('body')).toContainText(overhaulAssetId)
    await page.getByRole('tab', { name: '过程与税务' }).click()
    await page.locator('section.ies-card').filter({
      has: page.getByRole('heading', { name: '所得税、计税折旧、亏损与派生税费', exact: true }),
    }).getByRole('button', { name: /查看明细数据/ }).click()
    await page.getByRole('tab', { name: /计税折旧/ }).click()
    await expect(page.locator('tr').filter({ hasText: overhaulAssetId })).toContainText(`${overhaulDepr[0].amount} ${fin.currency}`)

    // 3) 修改当前工作草稿折现率不污染已封存的历史任务与 Excel 报告
    await page.getByRole('navigation', { name: /工作台|Workspace/i }).getByText('任务中心').click({ timeout: 30_000 })
    await page.getByRole('button', { name: /提交任务|Submit task/i }).first().click({ timeout: 30_000 })
    await page.locator('#task-discount-rate').fill('0.12')
    await page.getByRole('dialog').getByRole('button', { name: /取消|Cancel/i }).click({ timeout: 30_000 })
    await expect.poll(async () => {
      const p = await browserJson<any>(page, 'GET', `/api/projects/${pid}`)
      return p.draft.content.task_working_inputs?.discount_rate
    }, { timeout: 30_000 }).toBe('0.12')
    const frozenAgain = await browserJson<any>(page, 'GET', `/api/projects/${pid}/tasks/${taskId}/inputs`)
    expect(frozenAgain.inputs.snapshot.evaluation).toEqual(frozenInputs.inputs.snapshot.evaluation)
    expect(await fetchSealed(page, pid, taskId)).toEqual(fin)

    await page.getByRole('navigation', { name: /工作台|Workspace/i }).getByText('导出').click({ timeout: 30_000 })
    const downloadPromise = page.waitForEvent('download', { timeout: 120_000 })
    await page.getByRole('button', { name: /导出 Excel 报告|Export Excel report/i }).click({ timeout: 30_000 })
    const downloaded = await downloadPromise
    const outPath = path.join(OUT_DIR, 's2-net-source-report.xlsx')
    await downloaded.saveAs(outPath)
    const excel = new Map(excelFinancialPairs(outPath))
    expect(excel.get('显式净现金 replacement_recovery t=3 inflow / Explicit net cashflow'))
      .toBe(`${fin.net_cashflows[0].amount} ${fin.currency}`)
    expect(excel.get(`计税折旧 cap_overhaul ${overhaulAssetId} y=3 / Depreciation cap_overhaul ${overhaulAssetId} y=3`))
      .toBe(`${overhaulDepr[0].amount} ${fin.currency}`)
    expect(excel.get('税后现金流 CF[t=3] / After-tax CF[t=3]'))
      .toBe(`${fin.annual_net_flows[3]} ${fin.currency}`)
    expect(await fetchSealed(page, pid, taskId)).toEqual(fin)

    await apiCtx.close()
    session.assertNoErrors()
    await context.close()
  })
})
