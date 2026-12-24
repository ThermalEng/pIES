// 财务评价页面与 Excel 验收。通过真实页面提交任务，对照任务冻结输入、
// 封存结果、结果页和工作簿，覆盖草稿修改后历史结果稳定及 IRR、回收期状态展示。

import fs from 'node:fs'
import path from 'node:path'
import { execFileSync } from 'node:child_process'
import { test, expect } from '@playwright/test'
import type { BrowserContext, Locator, Page } from '@playwright/test'
import type { FinancialConstructionUnit } from '../../src/types'
import { createSession, uniqueName, strongPassword } from './fixtures'
import { createEngineer, loginToken, requestJson } from './setup/api'
import { APP_URL as APP } from './fixtures/env'
import { scaffoldProject } from './financial-scaffold'
import { OFFICIAL_FINANCE_EVALUATOR, OFFICIAL_GENERATOR } from './setup/assembly'

// 公开任务列表/结果视图的契约形态(后端返回 {items, next_cursor},
// 列表项为 task_summary 含 id, 由任务功能 API 直接读取)。
interface TaskListItem {
  id: number
}
interface SealedCashflowRow {
  year: number
  net: string
  discounted: string
  cumulative: string
  cumulative_discounted: string
}
interface SealedAnnualOperation {
  financial_year: number
  energy_net: string
  variable_om: string
  fixed_om: string
  maintenance: string
  demand_charge: string
  net: string
}
interface SealedEvaluation {
  status: string
  evaluation_years: number
  construction_period: number
  operation_years: number
  construction_total: string
  construction_total_unit: string
  currency: string
  price_basis: string
  base_year: number
  discount_rate: number
  payments_applied: Array<{ t: number; ratio: string; amount: string }>
  construction_units: FinancialConstructionUnit[]
  annual_operation: SealedAnnualOperation[]
  annual_net_flows: string[]
  evaluation: {
    rows: SealedCashflowRow[]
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
    discount_rate: string
    price_basis: string
    base_year: number
    currency: string
  }
}

/** 1.8.0 hp1 内聚经济参数：含建设费、日常/变动运维与运营第 2 年(t=3)周期大修(规模线性+固定叠加)。 */
const HP1_ECONOMICS_WITH_SERIES = {
  construction: [
    {
      id: 'heat_pump_unit',
      tax_category: 'cap_equip',
      linear: [
        { property: 'rated_heat_kw', unit_cost: { value: '2800', unit: 'CNY/kW' } },
      ],
    },
  ],
  maintenance: [
    {
      id: 'annual_om',
      kind: 'annual_constant',
      tax_category: 'op_maint',
      property: 'rated_heat_kw',
      unit_cost: { value: '28', unit: 'CNY/kW/a' },
    },
    {
      id: 'running_om',
      kind: 'interface_flow',
      tax_category: 'op_maint',
      interface: 'electricity_in',
      aggregation: 'integrate_positive',
      unit_cost: { value: '0.008', unit: 'CNY/kWh' },
    },
    {
      id: 'scale_overhaul',
      kind: 'annual_series',
      tax_category: 'op_maint',
      property: 'rated_heat_kw',
      schedule: { '2': { value: '30', unit: 'CNY/kW' } },
    },
    {
      id: 'fixed_overhaul',
      kind: 'annual_series',
      tax_category: 'op_maint',
      schedule: { '2': { value: '3500.50', unit: 'CNY' } },
    },
  ],
}

/** 从下载的 xlsx 财务摘要提取 A/B 单元格；仅用 Docker 内 Python 标准库。 */
function excelRows(xlsxPath: string, sheetName: string): unknown[][] {
  const script = String.raw`
import json, sys, zipfile, xml.etree.ElementTree as ET
z = zipfile.ZipFile(sys.argv[1])
ns = {'m':'http://schemas.openxmlformats.org/spreadsheetml/2006/main', 'r':'http://schemas.openxmlformats.org/officeDocument/2006/relationships'}
wb = ET.fromstring(z.read('xl/workbook.xml'))
rels = ET.fromstring(z.read('xl/_rels/workbook.xml.rels'))
targets = {x.attrib['Id']: x.attrib['Target'] for x in rels}
sheet = next(s for s in wb.find('m:sheets', ns) if s.attrib['name'] == sys.argv[2])
target = targets[sheet.attrib['{'+ns['r']+'}id']]
sheet_path = target.lstrip('/') if target.startswith('/') else 'xl/' + target
shared = []
if 'xl/sharedStrings.xml' in z.namelist():
  root = ET.fromstring(z.read('xl/sharedStrings.xml'))
  shared = [''.join(t.text or '' for t in si.findall('.//m:t', ns)) for si in root]
rows = []
for row in ET.fromstring(z.read(sheet_path)).findall('.//m:sheetData/m:row', ns):
  if int(row.attrib['r']) < 3: continue
  cells = {}
  for cell in row.findall('m:c', ns):
    col = ''.join(x for x in cell.attrib['r'] if x.isalpha())
    v = cell.find('m:v', ns)
    inline = cell.find('m:is', ns)
    if cell.attrib.get('t') == 's' and v is not None: value = shared[int(v.text)]
    elif inline is not None: value = ''.join(t.text or '' for t in inline.findall('.//m:t', ns))
    elif cell.attrib.get('t') == 'b' and v is not None: value = v.text == '1'
    elif v is not None:
      raw = v.text or ''
      try: value = int(raw)
      except ValueError:
        try: value = float(raw)
        except ValueError: value = raw
    else: value = None
    cells[col] = value
  if cells.get('A') is None: break
  rows.append([cells[col] for col in sorted(cells)])
print(json.dumps(rows, ensure_ascii=False))
`
  return JSON.parse(execFileSync('python3', ['-c', script, xlsxPath, sheetName], { encoding: 'utf8' }))
}

function excelSummaryPairs(xlsxPath: string): Map<string, string | number> {
  return new Map(excelRows(xlsxPath, '财务摘要') as Array<[string, string | number]>)
}

/** 已知封存 irr_status → 页面徽章标签(测试 oracle; 未知状态直接失败, 不猜测)。 */
const IRR_LABEL: Record<string, string> = {
  normal: '唯一解',
  no_solution: '无解',
  multiple: '多解',
  degenerate: '退化',
  out_of_domain: '超出定义域',
  numeric_failure: '数值失败',
}

/** 已知封存回收期状态 → 页面状态标签(测试 oracle; 未知状态直接失败)。 */
const PAYBACK_LABEL: Record<string, string> = {
  recovered: '已回收',
  not_recovered: '未回收',
  not_applicable: '不适用',
}

function norm(text: string | null): string {
  return (text ?? '').replace(/\s+/g, ' ').trim()
}

/** 页面回收期展示口径: 值 + 年单位 + 状态(未回收时缺席值“—”)。 */
function paybackText(value: number | null, status: string): string {
  const label = PAYBACK_LABEL[status]
  expect(label, `未知封存回收期状态: ${status}`).toBeTruthy()
  return value === null ? `— ${label}` : `${value} 年 ${label}`
}

interface SealedCardSnapshot {
  header: Record<string, string>
  npv: string
  irr: string
  irrStatus: string
  staticPayback: string
  dynamicPayback: string
  annualRows: Array<{ label: string; cols: string[] }>
  cfRows: Array<{ label: string; cols: string[] }>
}

/**
 * 结果页读取封存财务事实(总览核心卡 + 财务与现金流一级图表 + 二级明细表):
 * 校验 Tab 分区、一级 SVG 图表可视化与二级分页明细表同源。
 */
async function captureSealedCard(page: Page): Promise<SealedCardSnapshot> {
  // 完整口径元数据(E/K/N/建设总额/折现率/价格口径)与核心 KPI 在「财务与现金流」Tab 全量呈现
  await page.getByRole('tab', { name: '财务与现金流' }).click()
  const card = page.locator('section.ies-card').filter({
    has: page.getByRole('heading', { name: /评价现金流[（(]封存[）)]|Sealed evaluation/i }),
  })
  await expect(card).toBeVisible({ timeout: 30_000 })

  const readMultiRows = async (table: Locator) => {
    await expect(table).toBeVisible({ timeout: 30_000 })
    const count = await table.locator('tbody tr').count()
    const rows: Array<{ label: string; cols: string[] }> = []
    for (let i = 0; i < count; i += 1) {
      const tds = table.locator('tbody tr').nth(i).locator('td')
      const cellCount = await tds.count()
      const cols: string[] = []
      for (let c = 1; c < cellCount; c += 1) {
        cols.push(norm(await tds.nth(c).textContent()))
      }
      rows.push({
        label: norm(await tds.nth(0).textContent()),
        cols,
      })
    }
    return rows
  }

  const metaDd = async (label: string, preferTitle = false) => {
    const el = card.locator(
      `xpath=.//dl[contains(@class,"ies-fin-meta")]//dt[normalize-space()="${label}"]/following-sibling::dd[1]`,
    )
    if (preferTitle) {
      const title = await el.getAttribute('title')
      if (title && title.trim()) return norm(title)
    }
    return norm(await el.textContent())
  }
  const kpiBlock = (label: string) =>
    card.locator(`xpath=.//dl[contains(@class,"ies-kpi")][./dt[normalize-space()="${label}"]]`)

  const header: Record<string, string> = {
    '评价年限 E': await metaDd('评价年限 E'),
    '建设期 K': await metaDd('建设期 K'),
    '运营年限 N': await metaDd('运营年限 N'),
    '建设总额 C': await metaDd('建设总额 C', true),
    '折现率(冻结)': await metaDd('折现率(冻结)', true),
    '价格口径': await metaDd('价格口径', true),
  }

  const npvDd = kpiBlock('NPV').locator('dd')
  const npv = norm((await npvDd.getAttribute('title')) || (await npvDd.textContent()))
  const irrKpi = kpiBlock('项目投资 IRR')
  const irrDd = irrKpi.locator('dd')
  const irrTitle = (await irrDd.getAttribute('title')) ?? ''
  const irr = irrTitle.trim() ? norm(irrTitle) : norm(await irrDd.textContent())
  const irrStatus = norm(await irrKpi.locator('.ies-badge__label').textContent())

  const readPayback = async (label: string) => {
    const kpi = kpiBlock(label)
    const ddEl = kpi.locator('dd')
    const rawVal = ((await ddEl.getAttribute('title')) ?? '').trim()
    const visibleDd = norm(await ddEl.textContent())
    const sub = norm(await kpi.locator('.ies-kpi__sub').textContent())
    if (rawVal) {
      expect(visibleDd).toContain('年')
      return `${rawVal} 年 ${sub}`
    }
    expect(visibleDd).toBe('—')
    return `— ${sub}`
  }
  const staticPayback = await readPayback('静态回收期')
  const dynamicPayback = await readPayback('动态回收期')

  // 校验「财务与现金流」Tab 一级图表渲染，再分别下钻二级明细表并返回
  const cfCard = page.locator('section.ies-card').filter({
    has: page.getByRole('heading', { name: /逐年现金流 CF\[0\.\.E\]/ }),
  })
  await expect(cfCard.locator('.ies-chart svg')).toBeVisible({ timeout: 30_000 })
  await cfCard.getByRole('button', { name: /查看明细数据/ }).click()
  const cfRows = await readMultiRows(page.getByRole('table', { name: /逐年现金流 CF\[0\.\.E\]/ }))
  await page.getByRole('button', { name: /返回财务与现金流/ }).click()

  const opCard = page.locator('section.ies-card').filter({
    has: page.getByRole('heading', { name: '运营年度分量', exact: true }),
  })
  await expect(opCard.locator('.ies-chart svg')).toBeVisible({ timeout: 30_000 })
  await opCard.getByRole('button', { name: /查看明细数据/ }).click()
  const annualRows = await readMultiRows(page.getByRole('table', { name: '运营年度分量', exact: true }))
  await page.getByRole('button', { name: /返回财务与现金流/ }).click()

  await page.getByRole('tab', { name: '总览' }).click()

  return {
    header,
    npv,
    irr,
    irrStatus,
    staticPayback,
    dynamicPayback,
    annualRows,
    cfRows,
  }
}

/** 封存卡快照与同任务 HTTP 封存事实(oracle)逐项对账(值/单位/状态/口径/逐行同源)。 */
function expectSealedCardMatches(snapshot: SealedCardSnapshot, fin: SealedEvaluation): void {
  const ev = fin.evaluation
  expect(snapshot.header['评价年限 E']).toBe(String(fin.evaluation_years))
  expect(snapshot.header['建设期 K']).toBe(String(fin.construction_period))
  expect(snapshot.header['运营年限 N']).toBe(String(fin.operation_years))
  expect(snapshot.header['建设总额 C']).toBe(
    `${fin.construction_total} ${fin.construction_total_unit}`,
  )
  expect(snapshot.header['折现率(冻结)']).toBe(String(fin.discount_rate))
  expect(snapshot.header['价格口径']).toBe(`${fin.price_basis} / 基年: ${fin.base_year}`)
  expect(snapshot.npv).toBe(`${ev.npv} ${ev.npv_unit}`)
  expect(snapshot.irr).toBe(ev.irr === null ? '—' : String(ev.irr))
  const irrLabel = IRR_LABEL[ev.irr_status]
  expect(irrLabel, `未知封存 irr_status: ${ev.irr_status}`).toBeTruthy()
  expect(snapshot.irrStatus).toBe(irrLabel)
  expect(snapshot.staticPayback).toBe(paybackText(ev.static_payback, ev.static_status))
  expect(snapshot.dynamicPayback).toBe(paybackText(ev.dynamic_payback, ev.dynamic_status))
  expect(snapshot.annualRows.map((r) => r.label)).toEqual(
    fin.annual_operation.map((a, i) => `第${i + 1}年(t=${a.financial_year})`),
  )
  expect(snapshot.annualRows.map((r) => r.cols)).toEqual(
    fin.annual_operation.map((a) => [
      a.energy_net,
      a.variable_om,
      a.fixed_om,
      a.maintenance,
      a.demand_charge,
      a.net,
    ]),
  )
  expect(snapshot.cfRows.map((r) => r.label)).toEqual(ev.rows.map((r) => `CF[t=${r.year}]`))
  expect(snapshot.cfRows.map((r) => r.cols)).toEqual(
    ev.rows.map((r) => [r.net, r.discounted, r.cumulative, r.cumulative_discounted]),
  )
}

/** 确认 → 提交(K=1/N=2/付款 0.6+0.4), 业务步骤经 UI（1.8.0 维护费已归属设备 economics.maintenance[]）。 */
async function submitEvaluationViaUI(page: Page, verifyDraft = false): Promise<void> {
  // 编辑草稿保留十进制原文，只有提交时的 evaluation 才转换为数字。
  const paymentsJson = '[{"t":0,"ratio":"0.6"},{"t":1,"ratio":"0.4"}]'
  await page.getByRole('navigation', { name: /工作台|Workspace/i }).getByText('任务中心').click({ timeout: 30_000 })
  await page.getByRole('button', { name: /提交任务|Submit task/i }).first().click({ timeout: 30_000 })
  await page.locator('#task-type').selectOption('optimization')
  await page.locator('#task-construction-period').fill('1')
  await expect(page.locator('#task-operation-years')).toHaveValue('2')
  await page.locator('#task-discount-rate').fill('0.08')
  await page.locator('#task-construction-payment-0').fill('0.6')
  await page.locator('#task-construction-payment-1').fill('0.4')
  if (verifyDraft) {
    // 先取消关闭当前编辑，再等自动草稿保存完成；重新加载页面验证是服务端草稿，
    // 而非同一个未卸载的 React 输入框仍握着这份输入。
    await page.getByRole('dialog').getByRole('button', { name: /取消|Cancel/i }).click({ timeout: 30_000 })
    await expect(page.getByRole('dialog')).toBeHidden({ timeout: 10_000 })
    const pid = Number(new URL(page.url()).pathname.match(/\/projects\/(\d+)/)?.[1])
    expect(pid).toBeGreaterThan(0)
    await expect.poll(async () => {
      const project = await requestJson(page.request, 'GET', `/api/projects/${pid}`)
      return project.draft.content.task_working_inputs?.construction_payments
    }, { timeout: 30_000 }).toBe(paymentsJson)
    await page.reload()
    await page.getByRole('button', { name: /提交任务|Submit task/i }).first().click({ timeout: 30_000 })
    await expect(page.locator('#task-construction-period')).toHaveValue('1')
    await expect(page.locator('#task-operation-years')).toHaveValue('2')
    await expect(page.locator('#task-discount-rate')).toHaveValue('0.08')
    await expect(page.locator('#task-construction-payment-0')).toHaveValue('0.6')
    await expect(page.locator('#task-construction-payment-1')).toHaveValue('0.4')
  }
  const submitBtn = page.getByRole('button', { name: /提交任务|Submit task/i }).last()
  await expect(submitBtn).toBeEnabled({ timeout: 10_000 })
  await submitBtn.click({ timeout: 30_000 })
  await expect(page.locator('.ies-table__row').first()).toBeVisible({ timeout: 15_000 })
}

/** 完成(真实 Worker 求解, 轮询详情状态)。 */
async function waitCompleted(page: Page): Promise<void> {
  await page.locator('.ies-table__row').first().click({ timeout: 30_000 })
  await expect(page.locator('.ies-task-detail')).toBeVisible({ timeout: 10_000 })
  const detailBadge = page.locator('.ies-task-detail .ies-badge__label').first()
  await expect(async () => {
    const text = (await detailBadge.textContent()) ?? ''
    expect(text).toMatch(/已完成|Completed/i)
  }).toPass({ timeout: 240_000, intervals: [10_000] })
}

/** 详情 → 结果页。 */
async function openResults(page: Page): Promise<void> {
  const viewResults = page.getByRole('link', { name: /查看结果|View results/i })
  await expect(viewResults).toBeVisible({ timeout: 10_000 })
  await viewResults.click({ timeout: 30_000 })
  await expect(page).toHaveURL(/\/results/)
}

/** Construction declarations use the existing full-document editor, not a new form. */
async function saveConstructionPlanning(page: Page, pid: number): Promise<void> {
  await page.goto(`/projects/${pid}/planning`)
  await expect(page.getByRole('button', { name: /自定义目标表达式|Custom Objective/ })).toBeVisible()
  const current = await requestJson(page.request, 'GET', `/api/projects/${pid}/planning-config`)
  const config = {
    ...current.planning_config,
    construction_units: {
      heat_build: {
        device_ref: 'hp1', mode: 'optional',
        scales: { hp_cap: { active_lower_bound: '0', active_upper_bound: null } },
      },
    },
  }
  await page.getByRole('button', { name: /完整 YAML 文档|Full YAML document/ }).click()
  await page.locator('#planning-yaml').fill(JSON.stringify(config, null, 2))
  await page.getByRole('button', { name: /表单编辑|Form editor/ }).click()
  await page.getByRole('button', { name: /完整 YAML 文档|Full YAML document/ }).click()
  expect(await page.locator('#planning-yaml').inputValue()).toContain('heat_build')
  await page.getByRole('button', { name: /保存规划配置|Save planning config/ }).click()
  await expect(page.getByText(/规划配置已保存 revision|Planning config saved/)).toBeVisible()
  await page.reload()
  await expect(page.getByRole('button', { name: /自定义目标表达式|Custom Objective/ })).toBeVisible()
  await page.getByRole('button', { name: /完整 YAML 文档|Full YAML document/ }).click()
  expect(await page.locator('#planning-yaml').inputValue()).toContain('heat_build')
  const saved = await requestJson(page.request, 'GET', `/api/projects/${pid}/planning-config`)
  expect(saved.planning_config.construction_units).toEqual(config.construction_units)
  await page.goto(`/projects/${pid}/versions`)
  await page.getByRole('button', { name: /创建版本|Create version/ }).first().click()
  await page.locator('#version-name').fill('Construction decisions')
  await page.getByRole('button', { name: /^创建$|^Create$/ }).click()
  await expect(page.getByText('Construction decisions', { exact: true })).toBeVisible()
}

async function expectConstructionDecisions(page: Page, units: FinancialConstructionUnit[]): Promise<void> {
  const table = page.getByRole('table', { name: '建设决策（封存）', exact: true })
  await expect(table).toBeVisible()
  await expect(table.locator('tbody tr')).toHaveCount(units.length)
  for (const unit of units) {
    const row = table.getByRole('row').filter({ has: page.getByRole('cell', { name: unit.unit_id, exact: true }) })
    await expect(row.getByRole('cell', { name: unit.instance_id, exact: true })).toBeVisible()
    await expect(row.getByRole('cell', { name: unit.mode === 'mandatory' ? '必建' : '可选建', exact: true })).toBeVisible()
    await expect(row.getByRole('cell', { name: unit.built ? '建设' : '不建设', exact: true })).toBeVisible()
    for (const scale of unit.scales) {
      await expect(row.getByText(`${scale.planning_variable_id}: ${scale.value} ${scale.unit}`, { exact: true })).toBeVisible()
    }
  }
}

test.describe('T3: K1N2 财务评价确认/求解/结果/导出', () => {
  // 真实 HiGHS 全期求解耗时超过默认 90s 用例超时, 本文件单独放宽。
  test.setTimeout(900_000)
  test('无池销售税与比例表折旧随真实任务冻结和封存', async ({ page, request }) => {
    const eng = await createEngineer(request, uniqueName('fx-schedule'), strongPassword('Schedule'))
    const token = await loginToken(request, eng.username, eng.password)
    const name = uniqueName('scheduled')
    const profile = uniqueName('tax')
    const depreciation = {
      method: 'schedule',
      rates: [{ value: '0.6', unit: '1' }, { value: '0.4', unit: '1' }],
      residual_ratio: { value: '0', unit: '1' },
      salvage_recovery: true,
    }
    const pid = await scaffoldProject(requestJson, request, token, name, profile, {
      operationYears: 2,
      extraTaxCategories: {
        cap_equip: {
          kind: 'capital', display_name: '设备购置',
          vat_rate: { value: '0.07', unit: '1' },
          deductible_ratio: { value: '0', unit: '1' },
          credit_pool: null, depreciation,
        },
      },
    })
    const session = await createSession(page, eng.username, eng.password)
    await page.getByText(name, { exact: true }).click()
    await expect(page).toHaveURL(/\/projects\/\d+\/tasks$/)
    await submitEvaluationViaUI(page)
    await waitCompleted(page)
    await openResults(page)
    const card = await captureSealedCard(page)
    const tasks = await requestJson(page.request, 'GET', `/api/projects/${pid}/tasks?limit=10`)
    const path = `/api/projects/${pid}/tasks/${tasks.items[0].id}`
    const { inputs } = await requestJson(page.request, 'GET', `${path}/inputs`)
    expect(inputs.frozen_refs.finance_profile_id).toBe(profile)
    expect(inputs.snapshot.calc_config_snapshot).toMatchObject({
      generator: OFFICIAL_GENERATOR,
      evaluators: [{ evaluator: OFFICIAL_FINANCE_EVALUATOR }],
    })
    const { result } = await requestJson(page.request, 'GET', `${path}/result`)
    expect(result.financial_evaluation.status).toBe('evaluated')
    expectSealedCardMatches(card, result.financial_evaluation)
    session.assertNoErrors()
  })

  test('S3 组合维护草稿→提交→同次解封存→评估→Excel／旧任务不漂移', async ({ browser }) => {
    const username = uniqueName('es-fin')
    const password = strongPassword('Init')
    const projectName = uniqueName('T3 财务项目')
    const profileId = `t3-hp-${Date.now()}`
    const apiCtx = await browser.newContext({ baseURL: APP })
    await createEngineer(apiCtx.request, username, password)
    const token = await loginToken(apiCtx.request, username, password)
    const pid = await scaffoldProject(requestJson, apiCtx.request, token, projectName, profileId, {
      operationYears: 2,
      deviceEconomics: { hp1: HP1_ECONOMICS_WITH_SERIES },
    })
    const precheck = await requestJson(apiCtx.request, 'POST', `/api/projects/${pid}/validation/run`, {}, token)
    const blockers = (precheck.report?.diagnostics ?? []).filter(
      (d: { blocking: boolean }) => d.blocking,
    )
    expect(blockers).toEqual([])

    const context: BrowserContext = await browser.newContext()
    const page: Page = await context.newPage()
    const session = await createSession(page, username, password)
    await page.getByText(projectName).click({ timeout: 30_000 })
    await expect(page).toHaveURL(/\/projects\/\d+\/tasks$/)
    await expect(page.getByRole('button', { name: /提交任务|Submit task/i }).first()).toBeVisible()

    await saveConstructionPlanning(page, pid)
    // 确认 → 草稿保存/重开 → 提交(hp1.economics.maintenance 含日常/变动/第2年周期大修)。
    await submitEvaluationViaUI(page, true)
    await waitCompleted(page)

    // 详情 → 结果页封存卡(同一封存事实展示)
    await openResults(page)
    await expect(page.getByText(/评价现金流[（(]封存[）)]|Sealed evaluation/i)).toBeVisible({ timeout: 30_000 })
    await page.getByRole('tab', { name: '财务与现金流' }).click()
    await expect(page.getByText(/t=K\+j/).first()).toBeVisible()
    // 会话内读取封存卡实际展示(与 HTTP oracle 的对账在其后完成)。
    const snapshot = await captureSealedCard(page)
    await page.getByRole('tab', { name: '过程与税务' }).click()
    await expect(page.getByText(/未配置端口最大容量费|No port max-capacity charge was configured/i)).toBeVisible()
    await page.getByRole('tab', { name: '总览' }).click()

    // 对照同一任务的冻结确认、主解容量和财务结果。
    const listedBefore = await requestJson(page.request, 'GET', `/api/projects/${pid}/tasks?limit=10`)
    const taskId: number = (listedBefore.items as TaskListItem[])[0].id
    const before = await requestJson(page.request, 'GET', `/api/projects/${pid}/tasks/${taskId}/result`)
    const frozen = await requestJson(page.request, 'GET', `/api/projects/${pid}/tasks/${taskId}/inputs`)
    const frozenEval = frozen.inputs.snapshot.evaluation as Record<string, unknown>
    expect(frozen.inputs.snapshot.schema_version).toBe('1.0.0')
    expect('maintenance_expenses' in frozenEval).toBe(false)
    expect(
      (frozenEval.construction_payments as Array<{ t: number; ratio: string | number }>).map((p) => ({
        t: p.t,
        ratio: Number(p.ratio),
      })),
    ).toEqual([{ t: 0, ratio: 0.6 }, { t: 1, ratio: 0.4 }])
    const finBefore = before.result.financial_evaluation as SealedEvaluation
    const cap = (before.result.planning_solution?.params ?? []).find(
      (item: { variable: string }) => item.variable === 'hp_cap',
    )
    expect(cap, '封存主解应含 hp_cap 规划容量').toBeTruthy()
    const capacity = Number(cap.value)
    expect(finBefore.construction_units).toEqual([{
      unit_id: 'heat_build', instance_id: 'hp1', mode: 'optional', built: expect.any(Boolean),
      scales: [{ planning_variable_id: 'hp_cap', value: capacity, unit: 'kW' }],
    }])
    await expectConstructionDecisions(page, finBefore.construction_units)
    expect(finBefore.annual_operation.map((row) => row.financial_year)).toEqual([2, 3])
    const op3 = finBefore.annual_operation[1]
    expect(finBefore.annual_net_flows.map(Number)).toEqual(finBefore.evaluation.rows.map((row) => Number(row.net)))
    expectSealedCardMatches(snapshot, finBefore)

    // 提交后修改当前草稿, 不创建第二个大模型任务；结果页旧任务必须不变。
    const changedPayments = '[{"t":0,"ratio":"0.5"},{"t":1,"ratio":"0.5"}]'
    await page.goto(`/projects/${pid}/planning`)
    await expect(page.getByRole('button', { name: /自定义目标表达式|Custom Objective/ })).toBeVisible()
    await page.locator('input[id^="planning-var-lower-"]').first().fill('90')
    await page.getByRole('button', { name: /保存规划配置|Save planning config/ }).click()
    await expect(page.getByText(/规划配置已保存 revision|Planning config saved/)).toBeVisible()
    await page.getByRole('navigation', { name: /工作台|Workspace/i }).getByText('任务中心').click({ timeout: 30_000 })
    await page.getByRole('button', { name: /提交任务|Submit task/i }).first().click({ timeout: 30_000 })
    await page.locator('#task-construction-payment-0').fill('0.5')
    await page.locator('#task-construction-payment-1').fill('0.5')
    await page.getByRole('dialog').getByRole('button', { name: /取消|Cancel/i }).click({ timeout: 30_000 })
    await expect.poll(async () => {
      const p = await requestJson(page.request, 'GET', `/api/projects/${pid}`)
      return p.draft.content.task_working_inputs?.construction_payments
    }, { timeout: 30_000 }).toBe(changedPayments)
    await page.getByRole('navigation', { name: /工作台|Workspace/i }).getByText('结果分析').click({ timeout: 30_000 })
    await expect(page).toHaveURL(/\/results/)
    expectSealedCardMatches(await captureSealedCard(page), finBefore)
    await expectConstructionDecisions(page, finBefore.construction_units)
    const after = await requestJson(page.request, 'GET', `/api/projects/${pid}/tasks/${taskId}/result`)
    expect(after.result.financial_evaluation).toEqual(finBefore)
    const inputsAfter = await requestJson(page.request, 'GET', `/api/projects/${pid}/tasks/${taskId}/inputs`)
    expect(inputsAfter.inputs.snapshot.evaluation).toEqual(frozenEval)

    // 导出页: Excel 报告下载并落盘, 供下载内容验证消费同一封存事实。
    await page.getByRole('navigation', { name: /工作台|Workspace/i }).getByText('导出').click({ timeout: 30_000 })
    await expect(page).toHaveURL(/\/export$/)
    const downloadPromise = page.waitForEvent('download', { timeout: 120_000 })
    await page.getByRole('button', { name: /导出 Excel 报告|Export Excel report/i }).click({ timeout: 30_000 })
    const download = await downloadPromise
    expect(download.suggestedFilename()).toMatch(/\.xlsx$/)
    const outDir = process.env.E2E_OUTPUT_DIR ?? '/app/e2e/test-results'
    const reportPath = path.join(outDir, 't3-report.xlsx')
    await download.saveAs(reportPath)

    // 将工作簿中的建设决策、年度净额、税后现金流和 NPV 与同一任务的封存结果对账。
    const workbook = excelSummaryPairs(reportPath)
    expect(excelRows(reportPath, '建设决策')).toEqual(finBefore.construction_units.flatMap((unit) =>
      unit.scales.map((scale) => [unit.unit_id, unit.instance_id, unit.mode, unit.built,
        scale.planning_variable_id, scale.value, scale.unit]),
    ))
    expect(workbook.get('运营年第 2 年(t=3) / Year 2')).toBe(
      `能源 ${op3.energy_net} − 可变 ${op3.variable_om} ` +
      `− 固定 ${op3.fixed_om} − 维护 ${op3.maintenance} ` +
      `− 需量 ${op3.demand_charge} = 净额 ${op3.net} ${finBefore.currency}`,
    )
    expect(workbook.get('税后现金流 CF[t=3] / After-tax CF[t=3]')).toBe(
      `${finBefore.annual_net_flows[3]} ${finBefore.currency}`,
    )
    expect(workbook.get('CF[t=3] 净额 / Net')).toBe(
      `${finBefore.evaluation.rows[3].net} ${finBefore.currency}`,
    )
    expect(workbook.get('净现值 NPV / NPV')).toBe(
      `${finBefore.evaluation.npv} ${finBefore.evaluation.npv_unit}`,
    )

    // 当前草稿变化未生成新任务，仍指向原任务的同一证据包。
    const listed = await requestJson(page.request, 'GET', `/api/projects/${pid}/tasks?limit=10`)
    const items = (listed.items ?? []) as TaskListItem[]
    expect(items.map((item) => item.id)).toEqual([taskId])
    const fin = finBefore
    expect((fin as SealedEvaluation & { monthly_demand: unknown[] }).monthly_demand).toEqual([])
    expect(fin.status).toBe('evaluated')
    expect(fin.evaluation_years).toBe(3)
    expect(fin.construction_period).toBe(1)
    expect(fin.operation_years).toBe(2)
    expect(fin.evaluation.rows.map((r) => r.year)).toEqual([0, 1, 2, 3])
    expect(before.result.financial_absence).toBeNull()
    // 负控: 该场景现金流全负(建设付款+全成本, 无收益), 封存期望无解与
    // 未回收——IRR/回收期值为 null, 状态字段是状态不是数值。
    expect(fin.evaluation.irr).toBeNull()
    expect(fin.evaluation.irr_status).toBe('no_solution')
    expect(fin.evaluation.static_payback).toBeNull()
    expect(fin.evaluation.static_status).toBe('not_recovered')
    expect(fin.evaluation.dynamic_payback).toBeNull()
    expect(fin.evaluation.dynamic_status).toBe('not_recovered')
    // 页面封存卡与同轮 HTTP oracle 对账: 值、单位、状态、口径、逐行同源。
    expectSealedCardMatches(snapshot, fin)
    // 缺席值展示: 页面以“—”呈现无解/未回收, 不把状态字段当数值。
    expect(snapshot.irr).toBe('—')
    expect(snapshot.irrStatus).toBe('无解')
    expect(snapshot.staticPayback).toBe('— 未回收')
    expect(snapshot.dynamicPayback).toBe('— 未回收')
    // 封存事实落盘, 供下载内容验证逐项比对。
    fs.writeFileSync(path.join(outDir, 't3-sealed.json'), JSON.stringify(fin))
    console.log(
      `[evidence] financial-evaluation A: project=${pid} task=${taskId} profile=${profileId} ` +
        `irr_status=${fin.evaluation.irr_status} static=${fin.evaluation.static_status} ` +
        `dynamic=${fin.evaluation.dynamic_status}`,
    )

    await apiCtx.close()
    session.assertNoErrors()
    await context.close()
  })

  test('C: 零现金流→IRR退化与回收期不适用，页面和Excel同源', async ({ browser }) => {
    const username = uniqueName('es-fin-zero')
    const password = strongPassword('Init')
    const projectName = uniqueName('零现金流指标项目')
    const apiCtx = await browser.newContext({ baseURL: APP })
    await createEngineer(apiCtx.request, username, password)
    const token = await loginToken(apiCtx.request, username, password)
    const pid = await scaffoldProject(requestJson, apiCtx.request, token, projectName, `zero-${Date.now()}`, {
      operationYears: 2,
      includeElectricLoad: false,
      deviceEconomics: {
        grid1: {
          energy_tariffs: {
            electricity_import: {
              direction: 'purchase',
              tax_category: 'op_elec',
              aggregation: 'integrate_positive',
              pricing: { kind: 'constant', value: { value: '0', unit: 'CNY/kWh' } },
            },
          },
        },
        hp1: {
          construction: [
            {
              id: 'heat_pump_unit',
              tax_category: 'cap_equip',
              linear: [{ property: 'rated_heat_kw', unit_cost: { value: '0', unit: 'CNY/kW' } }],
            },
          ],
          maintenance: [
            {
              id: 'annual_om',
              kind: 'annual_constant',
              tax_category: 'op_maint',
              property: 'rated_heat_kw',
              unit_cost: { value: '0', unit: 'CNY/kW/a' },
            },
          ],
        },
      },
      planningObjective: {
        sense: 'minimize',
        expression: 'grid1__electricity_import__energy_purchase + hp1__construction + hp1__maintenance',
      },
    })
    const context = await browser.newContext()
    const page = await context.newPage()
    const session = await createSession(page, username, password)
    await page.getByText(projectName).click()
    await submitEvaluationViaUI(page)
    await waitCompleted(page)
    await openResults(page)
    const snapshot = await captureSealedCard(page)
    const listed = await requestJson(page.request, 'GET', `/api/projects/${pid}/tasks?limit=10`)
    const taskId = listed.items[0].id
    const result = await requestJson(page.request, 'GET', `/api/projects/${pid}/tasks/${taskId}/result`)
    const fin = result.result.financial_evaluation as SealedEvaluation
    expect(fin.annual_net_flows.map(Number)).toEqual([0, 0, 0, 0])
    expect(fin.evaluation.irr).toBeNull()
    expect(fin.evaluation.irr_status).toBe('degenerate')
    expect(fin.evaluation.static_status).toBe('not_applicable')
    expect(fin.evaluation.dynamic_status).toBe('not_applicable')
    expect(fin.evaluation.static_payback).toBeNull()
    expect(fin.evaluation.dynamic_payback).toBeNull()
    expectSealedCardMatches(snapshot, fin)
    expect(snapshot.irr).toBe('—')
    expect(snapshot.irrStatus).toBe('退化')
    expect(snapshot.staticPayback).toBe('— 不适用')
    expect(snapshot.dynamicPayback).toBe('— 不适用')

    await page.getByRole('navigation', { name: /工作台|Workspace/i }).getByText('导出').click()
    const downloadPromise = page.waitForEvent('download', { timeout: 120_000 })
    await page.getByRole('button', { name: /导出 Excel 报告|Export Excel report/i }).click()
    const reportPath = path.join(process.env.E2E_OUTPUT_DIR ?? '/app/e2e/test-results', 'zero-metrics.xlsx')
    await (await downloadPromise).saveAs(reportPath)
    const summary = excelSummaryPairs(reportPath)
    expect(summary.get('内部收益率 IRR / IRR')).toBe('— / degenerate')
    expect(summary.get('静态回收期 / static payback')).toBe('— / not_applicable')
    expect(summary.get('动态回收期 / dynamic payback')).toBe('— / not_applicable')
    session.assertNoErrors()
    await context.close()
    await apiCtx.close()
  })

  test('B: 正收益可回收→非空 IRR 与两种回收期数值', async ({ browser }) => {
    const username = uniqueName('es-fin-pos')
    const password = strongPassword('Init')
    const projectName = uniqueName('T3 售热正收益项目')
    const profileId = `t3-hp-pos-${Date.now()}`
    const apiCtx = await browser.newContext({ baseURL: APP })
    await createEngineer(apiCtx.request, username, password)
    const token = await loginToken(apiCtx.request, username, password)
    // 真实公开输入(1.8.0 设备内聚契约): heatload 设为 existing 并在 heat_in 端口配置售热电价
    // (direction: sale, tax_category: op_heat, CNY/kWh); 不建电负荷, 项目为“建热泵售热”正收益场景。
    const pid = await scaffoldProject(requestJson, apiCtx.request, token, projectName, profileId, {
      operationYears: 2,
      includeElectricLoad: false,
      deviceKinds: { heatload: 'existing' },
      deviceEconomics: {
        heatload: {
          energy_tariffs: {
            heat_in: {
              direction: 'sale',
              tax_category: 'op_heat',
              aggregation: 'integrate_positive',
              pricing: { kind: 'constant', value: { value: '0.6', unit: 'CNY/kWh' } },
            },
          },
        },
      },
      planningObjective: {
        sense: 'minimize',
        expression: 'grid1__electricity_import__energy_purchase + heatload__heat_in__energy_sale + hp1__construction + hp1__maintenance',
      },
    })
    const precheck = await requestJson(apiCtx.request, 'POST', `/api/projects/${pid}/validation/run`, {}, token)
    const blockers = (precheck.report?.diagnostics ?? []).filter(
      (d: { blocking: boolean }) => d.blocking,
    )
    expect(blockers).toEqual([])

    const context: BrowserContext = await browser.newContext()
    const page: Page = await context.newPage()
    const session = await createSession(page, username, password)
    await page.getByText(projectName).click({ timeout: 30_000 })
    await expect(page).toHaveURL(/\/projects\/\d+\/tasks$/)
    await expect(page.getByRole('button', { name: /提交任务|Submit task/i }).first()).toBeVisible()

    // 确认 → 提交(K=1/N=2/付款 0.6+0.4)。
    await submitEvaluationViaUI(page)
    await waitCompleted(page)
    await openResults(page)

    // 会话内读取封存卡实际展示(与 HTTP oracle 的对账在其后完成)。
    const snapshot = await captureSealedCard(page)

    // oracle: 同任务 HTTP 封存事实。
    const token2 = await loginToken(apiCtx.request, username, password)
    const listed = await requestJson(apiCtx.request, 'GET', `/api/projects/${pid}/tasks?limit=10`, undefined, token2)
    const items = (listed.items ?? []) as TaskListItem[]
    const taskId: number = items[0].id
    expect(taskId).toBeTruthy()
    const result = await requestJson(
      apiCtx.request, 'GET', `/api/projects/${pid}/tasks/${taskId}/result`, undefined, token2,
    )
    const fin = result.result.financial_evaluation as SealedEvaluation
    expect(fin.status).toBe('evaluated')
    const ev = fin.evaluation
    // 正收益可回收: 非空 IRR(唯一解)与两种回收期真实数值, 单位随值出现。
    expect(ev.irr_status).toBe('normal')
    expect(typeof ev.irr).toBe('number')
    expect(ev.static_status).toBe('recovered')
    expect(ev.dynamic_status).toBe('recovered')
    expect(ev.static_payback_unit).toBe('year')
    expect(ev.dynamic_payback_unit).toBe('year')
    expect(typeof ev.static_payback).toBe('number')
    expect(typeof ev.dynamic_payback).toBe('number')
    // 页面封存卡与同轮 HTTP oracle 对账: 值、单位、状态、口径、逐行同源。
    expectSealedCardMatches(snapshot, fin)
    expect(snapshot.irrStatus).toBe('唯一解')

    const outDir = process.env.E2E_OUTPUT_DIR ?? '/app/e2e/test-results'
    fs.writeFileSync(path.join(outDir, 't3-positive-sealed.json'), JSON.stringify(fin))
    console.log(
      `[evidence] financial-evaluation B: project=${pid} task=${taskId} profile=${profileId} ` +
        `irr=${ev.irr} static=${ev.static_payback} dynamic=${ev.dynamic_payback}`,
    )

    await apiCtx.close()
    session.assertNoErrors()
    await context.close()
  })
})
