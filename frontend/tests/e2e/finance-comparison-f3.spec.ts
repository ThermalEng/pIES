// F3: explicit comparison document -> frozen task -> same-solve evaluation and export.
// Reusable physical prerequisites use public APIs; all comparison entry/submission
// and result/export actions use the real UI with no state injection or mocked solver.
import { execFileSync } from 'node:child_process'
import { expect, test } from '@playwright/test'
import { createSession, strongPassword, uniqueName } from './fixtures'
import { createEngineer, loginToken, requestJson } from './setup/api'
import { APP_URL as APP } from './fixtures/env'
import { scaffoldProject } from './financial-scaffold'
import type { FinancialEvaluationBlock } from '../../src/types'

test('F3 exact sealed baseline -> comparison document -> frozen differences and Excel', async ({ browser }, testInfo) => {
  test.setTimeout(900_000)
  const username = uniqueName('f3-compare')
  const password = strongPassword('Init')
  const api = await browser.newContext({ baseURL: APP })
  await createEngineer(api.request, username, password)
  const token = await loginToken(api.request, username, password)
  const pid = await scaffoldProject(requestJson, api.request, token, uniqueName('F3比较'), uniqueName('f3-profile'))
  await api.close()
  const context = await browser.newContext()
  const page = await context.newPage()
  await createSession(page, username, password)

  async function submit(comparison = '') {
    await page.goto(`/projects/${pid}/tasks`)
    await page.getByRole('button', { name: /提交任务|Submit task/ }).first().click()
    await page.locator('#task-type').selectOption('optimization')
    await page.locator('#task-construction-period').fill('0')
    await expect(page.locator('#task-operation-years')).toHaveValue('1')
    await page.locator('#task-discount-rate').fill('0.08')
    await expect(page.locator('#task-construction-payment-0')).toHaveValue('1')
    await expect(page.locator('#task-construction-payment-0')).not.toBeEditable()
    if (comparison) {
      await page.getByRole('button', { name: /编辑对比原始 JSON|edit comparison JSON/i }).click()
      await page.locator('#task-comparison').fill(comparison)
    } else {
      await expect(page.locator('#task-comparison')).toHaveCount(0)
    }
    const response = page.waitForResponse(r => r.request().method() === 'POST' && r.url().endsWith(`/projects/${pid}/tasks`))
    await page.getByRole('button', { name: /提交任务|Submit task/ }).last().click()
    const created = await response
    expect(created.status(), await created.text()).toBe(201)
    const tid = (await created.json()).task.id
    await page.locator('.ies-table__row').filter({ hasText: new RegExp(`#${tid}(?!\\d)`) }).first().click()
    await expect(async () => {
      const status = await page.locator('.ies-task-detail .ies-badge__label').first().textContent()
      expect(status).toMatch(/已完成|Completed/)
    }).toPass({ timeout: 420_000, intervals: [5000] })
    await page.getByRole('link', { name: /查看结果|View results/ }).click()
    const view = (await requestJson(page.request, 'GET', `/api/projects/${pid}/tasks/${tid}/result`)).result
    expect(view.financial_evaluation).not.toBeNull()
    return { tid, view, fin: view.financial_evaluation as FinancialEvaluationBlock }
  }

  const baseline = await submit()
  expect(baseline.fin.comparison).toEqual({ mode: 'absolute' })

  // 先通过 1.8.0 可视化差额评价控件选择模式、基线任务与可比性说明，验证自动生成 JSON 与基线引用
  await page.goto(`/projects/${pid}/tasks`)
  await page.getByRole('button', { name: /提交任务|Submit task/ }).first().click()
  await page.locator('#task-type').selectOption('optimization')
  await page.locator('#task-construction-period').fill('0')
  await expect(page.locator('#task-operation-years')).toHaveValue('1')
  await page.locator('#task-discount-rate').fill('0.08')
  await expect(page.locator('#task-construction-payment-0')).toHaveValue('1')
  await expect(page.locator('#task-construction-payment-0')).not.toBeEditable()
  await expect(page.locator('#task-comparison')).toHaveCount(0)
  await page.locator('#task-comparison-mode').selectOption('difference')
  await page.getByRole('button', { name: /编辑对比原始 JSON|edit comparison JSON/i }).click()
  await page.locator('#task-comparison-baseline-task').selectOption(String(baseline.tid))
  await expect(async () => {
    const parsed = JSON.parse(await page.locator('#task-comparison').inputValue())
    expect(parsed.mode).toBe('difference')
    expect(parsed.baseline).toMatchObject({
      kind: 'task_result',
      task_id: baseline.tid,
      evidence_id: baseline.view.evidence.id,
    })
  }).toPass({ timeout: 15_000 })
  await page.locator('#task-comparison-service-basis').fill('同一公开合成供热负荷与承担范围')
  await page.locator('#task-comparison-differences').fill('无额外差异，验证独立基准冻结')
  const visualDoc = JSON.parse(await page.locator('#task-comparison').inputValue())
  expect(visualDoc.comparability).toEqual({
    service_basis: '同一公开合成供热负荷与承担范围',
    differences: '无额外差异，验证独立基准冻结',
  })
  visualDoc.facts = { energy: { kind: 'operation', measure: 'energy_net' } }
  await page.locator('#task-comparison').fill(JSON.stringify(visualDoc, null, 2))
  const cmpResp = page.waitForResponse(r => r.request().method() === 'POST' && r.url().endsWith(`/projects/${pid}/tasks`))
  await page.getByRole('button', { name: /提交任务|Submit task/ }).last().click()
  const cmpCreated = await cmpResp
  expect(cmpCreated.status(), await cmpCreated.text()).toBe(201)
  const cmpTid = (await cmpCreated.json()).task.id
  await page.locator('.ies-table__row').filter({ hasText: new RegExp(`#${cmpTid}(?!\\d)`) }).first().click()
  await expect(async () => {
    const status = await page.locator('.ies-task-detail .ies-badge__label').first().textContent()
    expect(status).toMatch(/已完成|Completed/)
  }).toPass({ timeout: 420_000, intervals: [5000] })
  await page.getByRole('link', { name: /查看结果|View results/ }).click()
  const cmpView = (await requestJson(page.request, 'GET', `/api/projects/${pid}/tasks/${cmpTid}/result`)).result
  expect(cmpView.financial_evaluation).not.toBeNull()
  const candidate = { tid: cmpTid, view: cmpView, fin: cmpView.financial_evaluation as FinancialEvaluationBlock }
  const comparison = candidate.fin.comparison
  expect(comparison.mode).toBe('difference')
  if (comparison.mode !== 'difference') throw new Error('difference not restored')
  expect(comparison.baseline_source).toMatchObject({ kind: 'task_result', task_id: baseline.tid, evidence_id: baseline.view.evidence.id })
  expect(comparison.baseline_net_flows).toEqual(baseline.fin.annual_net_flows)
  expect(comparison.comparability).toEqual(visualDoc.comparability)
  expect(comparison.evaluation_net_flows.map(Number)).toEqual(candidate.fin.evaluation.rows.map(row => Number(row.net)))
  await page.getByRole('tab', { name: /财务与现金流|Financials & Cash Flows/i }).click()
  const comparisonCard = page.locator('section.ies-card').filter({
    has: page.getByRole('heading', { name: /冻结基准与评价口径|Frozen baseline and evaluation scope/i }),
  })
  await comparisonCard.getByRole('button', { name: /查看明细数据|View data table/i }).click()
  const table = page.getByRole('table', { name: /冻结基准与评价口径|Frozen baseline and evaluation scope/ })
  await expect(table).toBeVisible()
  await expect(table).toContainText(candidate.fin.annual_net_flows[0])
  await expect(table).toContainText(comparison.baseline_net_flows[0])
  await expect(table).toContainText(comparison.evaluation_net_flows[0])
  await page.screenshot({ path: testInfo.outputPath('f3-sealed-comparison.png'), fullPage: true })

  await page.goto(`/projects/${pid}/export`)
  const downloadPromise = page.waitForEvent('download', { timeout: 120_000 })
  await page.getByRole('button', { name: /导出 Excel 报告|Export Excel report/ }).click()
  const file = testInfo.outputPath('f3-comparison.xlsx')
  await (await downloadPromise).saveAs(file)
  const xml = execFileSync('python3', ['-c', String.raw`
import sys,zipfile,xml.etree.ElementTree as ET
z=zipfile.ZipFile(sys.argv[1])
ns={'m':'http://schemas.openxmlformats.org/spreadsheetml/2006/main'}
for p in z.namelist():
  if not p.startswith('xl/worksheets/') or not p.endswith('.xml'): continue
  for row in ET.fromstring(z.read(p)).findall('.//m:sheetData/m:row',ns):
    text=[''.join(t.text or '' for t in c.findall('.//m:t',ns)) for c in row.findall('m:c',ns)]
    if text and ('Baseline CF[' in text[0] or 'Difference CF[' in text[0] or 'Comparison mode' in text[0]):
      print(' | '.join(text))
`, file], { encoding: 'utf8' })
  comparison.baseline_net_flows.forEach((value, period) => {
    expect(xml).toContain(`Baseline CF[t=${period}] | ${value} ${candidate.fin.currency}`)
  })
  comparison.evaluation_net_flows.forEach((value, period) => {
    expect(xml).toContain(`Difference CF[t=${period}] | ${value} ${candidate.fin.currency}`)
  })
  expect(xml).toContain('difference')

  // Re-authoring uses the frozen values as declared input, not old server IDs.
  // Clicking a task row only inspects details; explicitly clicking #task-load-snapshot-btn loads into workspace.
  await page.goto(`/projects/${pid}/tasks`)
  await page.locator('.ies-table__row').filter({ hasText: new RegExp(`#${baseline.tid}(?!\\d)`) }).first().click()
  await expect(page.locator('.ies-task-detail')).toContainText(`#${baseline.tid}`)
  await page.locator('#task-load-snapshot-btn').click()
  await expect(page.getByRole('status').filter({ hasText: /载入工作草稿/ }).last()).toContainText(`#${baseline.tid}`)
  await page.locator('.ies-table__row').filter({ hasText: new RegExp(`#${candidate.tid}(?!\\d)`) }).first().click()
  await expect(page.locator('.ies-task-detail')).toContainText(`#${candidate.tid}`)
  await page.locator('#task-load-snapshot-btn').click()
  await expect(page.getByRole('status').filter({ hasText: /载入工作草稿/ }).last()).toContainText(`#${candidate.tid}`)
  await page.getByRole('button', { name: /提交任务|Submit task/ }).first().click()
  const restored = JSON.parse(await page.locator('#task-comparison').inputValue())
  expect(restored.baseline.kind).toBe('declared')
  expect(restored.baseline.annual_net_flows).toEqual(comparison.baseline_net_flows)
  expect(restored.baseline.task_id).toBeUndefined()
  const result = (await requestJson(page.request, 'GET', `/api/projects/${pid}/tasks/${candidate.tid}/result`)).result
  expect(result.financial_evaluation).toEqual(candidate.fin)
  await context.close()
})
