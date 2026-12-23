/** D3 (1.8.0) browser acceptance: regional FinanceProfile YAML + overrides lock +
 * device-bound max_capacity_charge CRUD in /model sidebar + frozen solve/results/Excel.
 */
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import zlib from 'node:zlib'
import { test, expect } from '@playwright/test'
import type { Page } from '@playwright/test'
import { createSession, strongPassword, uniqueName } from './fixtures'
import { createEngineer, loginToken, requestJson } from './setup/api'
import { APP_URL as APP } from './fixtures/env'
import { financeProfile } from './setup/finance'
import { scaffoldProject } from './financial-scaffold'

async function browserJson<T>(page: Page, method: 'GET' | 'POST' | 'PUT', url: string, body?: unknown): Promise<T> {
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

type Month = {
  instance_id: string
  interface_id: string
  calendar_year: number
  calendar_month: number
  financial_year: number
  peak_power: string
  peak_unit: string
  rate: { value: string; unit: string }
  charge: string
}

function workbookXml(bytes: Buffer): string {
  const parts: string[] = []
  let offset = 0
  while (offset + 30 <= bytes.length && bytes.readUInt32LE(offset) === 0x04034b50) {
    const compression = bytes.readUInt16LE(offset + 8)
    const size = bytes.readUInt32LE(offset + 18)
    const dataOffset = offset + 30 + bytes.readUInt16LE(offset + 26) + bytes.readUInt16LE(offset + 28)
    const data = bytes.subarray(dataOffset, dataOffset + size)
    parts.push((compression === 8 ? zlib.inflateRawSync(data) : data).toString('utf8'))
    offset = dataOffset + size
  }
  return parts.join('\n')
}

test.describe('D3 (1.8.0) 按月最大容量费 GUI → 任务 → 封存账单与导出', () => {
  test.setTimeout(900_000)

  test('regional finance overrides save/readback and profile switch lock both controls', async ({ browser }) => {
    const username = uniqueName('d3-lock')
    const password = strongPassword('Init')
    const api = await browser.newContext({ baseURL: APP })
    await createEngineer(api.request, username, password)
    const token = await loginToken(api.request, username, password)
    const firstId = uniqueName('d3-lock-first')
    const secondId = uniqueName('d3-lock-second')
    for (const pidStr of [firstId, secondId]) {
      await requestJson(api.request, 'POST', '/api/finance-profiles', { finance_profile: financeProfile(pidStr) }, token)
    }
    const created = await requestJson(api.request, 'POST', '/api/projects', {
      name: uniqueName('D3 在途覆盖'), baseline_resolution: '1h',
      baseline_start_year: 2025,
      baseline_operation_years: 1, baseline_scenario_mode: 'single',
    }, token)
    const pid: number = created.project.id
    await requestJson(api.request, 'PUT', `/api/projects/${pid}/finance-profile`, {
      profile_ref: { id: firstId },
    }, token)

    const context = await browser.newContext()
    const page = await context.newPage()
    const session = await createSession(page, username, password)
    await page.goto(`${APP}/projects/${pid}/finance`)
    const overridesPath = `/api/projects/${pid}/finance-overrides`
    const raw = page.locator('#finance-overrides-doc')
    const save = page.getByRole('button', { name: /保存覆盖|Save overrides/i })
    const clear = page.getByRole('button', { name: /清空覆盖|Clear overrides/i })
    const select = page.locator('#finance-profile-select')
    const bind = page.getByRole('button', { name: /引用|Reference/i })
    await expect(raw).toBeEnabled()

    const ov1 = [
      'schema: ies.finance-overrides',
      'schema_version: "1.0.0"',
      'profile_ref:',
      `  id: ${firstId}`,
      'income_tax:',
      '  rate:',
      '    value: "0.20"',
      '    unit: "1"',
    ].join('\n')
    await raw.fill(ov1)
    await save.click()
    await expect(page.getByText(/覆盖已保存|Overrides saved/i)).toBeVisible()
    await expect(clear).toBeEnabled()

    // Hold real PUT and follow-up GET to verify UI locks while in flight.
    let releasePut!: () => void
    let releaseRead!: () => void
    const heldPut = new Promise<void>((resolve) => { releasePut = resolve })
    const heldRead = new Promise<void>((resolve) => { releaseRead = resolve })
    let putEntered = false
    let readEntered = false
    let holdNextRead = false
    await page.route(`**${overridesPath}`, async (route) => {
      if (route.request().method() === 'PUT') {
        putEntered = true
        await heldPut
        holdNextRead = true
      } else if (route.request().method() === 'GET' && holdNextRead) {
        readEntered = true
        holdNextRead = false
        await heldRead
      }
      await route.continue()
    })
    await raw.fill(ov1.replace('0.20', '0.15'))
    await save.click()
    await expect.poll(() => putEntered).toBe(true)
    await expect(raw).toBeDisabled()
    await expect(clear).toBeDisabled()
    await expect(select).toBeDisabled()
    await expect(bind).toBeDisabled()

    releasePut()
    await expect.poll(() => readEntered).toBe(true)
    await expect(raw).toBeDisabled()
    await expect(select).toBeDisabled()
    releaseRead()
    await expect(save).toBeEnabled()
    await expect(raw).toBeEnabled()
    await expect(raw).toHaveValue(/0\.15/)
    await page.unroute(`**${overridesPath}`)

    // Switch regional profile and verify UI locks until completion.
    await select.selectOption(secondId)
    await bind.click()
    await expect(page.locator('dd').filter({ hasText: secondId }).first()).toBeVisible({ timeout: 15_000 })
    await expect(raw).toBeEnabled()

    session.assertNoErrors([
      { method: 'GET', path: overridesPath, status: 404 },
    ])
    await context.close()
    await api.close()
  })

  test('device max_capacity_charge persists, solves, renders monthly_demand table and exports Excel', async ({ browser }) => {
    const name = uniqueName('d3-demand')
    const password = strongPassword('Init')
    const api = await browser.newContext({ baseURL: APP })
    await createEngineer(api.request, name, password)
    const token = await loginToken(api.request, name, password)
    const profileId = uniqueName('d3-profile')
    const pid = await scaffoldProject(requestJson, api.request, token, uniqueName('D3 最大容量费项目'), profileId)

    const context = await browser.newContext({ acceptDownloads: true })
    const page = await context.newPage()
    const session = await createSession(page, name, password)

    // 在 /model 设备侧栏启用 grid1.electricity_import 按月最大容量收费 20 CNY/kW
    await page.goto(`${APP}/projects/${pid}/model`)
    await page.getByText('grid1', { exact: true }).first().click()
    await page.locator('#mp-device-sidebar-tab-economics').click()
    await expect(page.getByTestId('mp-tariff-electricity_import')).toBeVisible({ timeout: 30_000 })
    await page.locator('#mp-tariff-mcc-toggle-electricity_import').check()
    await page.locator('#mp-tariff-mcc-rate-electricity_import').fill('20')
    await expect(page.locator('#mp-tariff-mcc-cat-electricity_import')).toHaveCount(0)
    await expect(page.getByText(/默认自动继承上方端口财税科目|inherit.*port/i)).toBeVisible()
    await page.locator('#mp-econ-save').click()
    await expect(page.getByText(/经济参数已保存|Economics saved/)).toBeVisible({ timeout: 15_000 })

    await page.reload()
    await page.getByText('grid1', { exact: true }).first().click()
    await page.locator('#mp-device-sidebar-tab-economics').click()
    await expect(page.locator('#mp-tariff-mcc-toggle-electricity_import')).toBeChecked()
    await expect(page.locator('#mp-tariff-mcc-rate-electricity_import')).toHaveValue('20')

    // 更新规划目标包含 grid1__electricity_import__max_capacity_charge 并冻结版本
    const draft = await browserJson<{ draft: { revision: number; content: { model: { devices: Array<Record<string, any>> } } } }>(
      page, 'GET', `/api/projects/${pid}`,
    )
    const grid = draft.draft.content.model.devices.find((d) => d.name === 'grid1')!
    expect(grid.economics.energy_tariffs.electricity_import.tax_category).toBe('op_elec')
    expect(grid.economics.energy_tariffs.electricity_import.max_capacity_charge).toEqual({
      rate: { value: '20', unit: 'CNY/kW' },
    })
    await browserJson(page, 'PUT', `/api/projects/${pid}/planning-config`, {
      planning_config: {
        objective: {
          sense: 'minimize',
          expression: 'grid1__electricity_import__energy_purchase + grid1__electricity_import__max_capacity_charge + hp1__construction + hp1__maintenance',
        },
        variables: {
          hp_cap: {
            device_ref: 'hp1', parameter: 'rated_heat_kw',
            lower_bound: '50', upper_bound: '1000', unit: 'kW',
          },
        },
        constraints: {},
      },
      expected_revision: null,
    })
    await browserJson(page, 'POST', `/api/projects/${pid}/versions`, {
      name: 'D3 最大容量费配置', reason: 'snapshot_freeze', expected_revision: draft.draft.revision,
    })
    const precheck = await browserJson<{ report: { diagnostics: Array<{ blocking: boolean }> } }>(
      page, 'POST', `/api/projects/${pid}/validation/run`, {},
    )
    expect((precheck.report?.diagnostics ?? []).filter((d) => d.blocking)).toEqual([])

    // 通过真实任务页提交并等待完成
    await page.goto(`${APP}/projects/${pid}/tasks`)
    await page.getByRole('button', { name: /提交任务|Submit task/i }).first().click()
    await page.locator('#task-type').selectOption('optimization')
    await page.locator('#task-construction-period').fill('0')
    await expect(page.locator('#task-operation-years')).toHaveValue('1')
    await page.locator('#task-discount-rate').fill('0.08')
    await expect(page.locator('#task-construction-payment-0')).toHaveValue('1')
    await expect(page.locator('#task-construction-payment-0')).not.toBeEditable()
    await page.getByRole('button', { name: /提交任务|Submit task/i }).last().click()
    await page.locator('.ies-table__row').first().click()
    await expect(page.getByRole('link', { name: /查看结果|View results/i })).toBeVisible({ timeout: 600_000 })
    await page.getByRole('link', { name: /查看结果|View results/i }).click()

    const listed = await browserJson<{ items: Array<{ id: number }> }>(page, 'GET', `/api/projects/${pid}/tasks?limit=10`)
    const taskId: number = listed.items[0].id
    const result = await browserJson<{ result: { financial_evaluation: { monthly_demand: Month[]; annual_operation: Array<{ demand_charge: string }>; currency: string }; evidence: { id: number } } }>(
      page, 'GET', `/api/projects/${pid}/tasks/${taskId}/result`,
    )
    const fin = result.result.financial_evaluation
    const months: Month[] = fin.monthly_demand
    expect(months.map((row) => row.calendar_month)).toEqual([1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12])
    for (const row of months) {
      expect(row.instance_id).toBe('grid1')
      expect(row.interface_id).toBe('electricity_import')
      expect(row.calendar_year).toBe(2025)
      expect(row.financial_year).toBe(1)
      expect(row.peak_unit).toBe('kW')
      expect(row.rate).toEqual({ value: '20', unit: 'CNY/kW' })
    }

    // 核验结果页二级表渲染全部 12 个自然月账单
    await page.getByRole('tab', { name: /过程与税务|Process & Tax/i }).click()
    const demandCard = page.locator('section.ies-card').filter({
      has: page.getByRole('heading', { name: /自然月最大容量费账单|自然月需量账单|Calendar-month max-capacity bills|Calendar-month demand bills/i }),
    })
    await demandCard.getByRole('button', { name: /查看明细数据|View data table/i }).click()
    const demandTable = page.getByRole('table').filter({
      has: page.getByRole('cell', { name: 'grid1.electricity_import', exact: true }),
    })
    await expect(demandTable.getByRole('row')).toHaveCount(13)
    for (const row of months) {
      const line = demandTable.getByRole('row').filter({
        hasText: `${row.calendar_year}-${String(row.calendar_month).padStart(2, '0')}`,
      })
      await expect(line).toContainText(`${row.peak_power} ${row.peak_unit}`)
      await expect(line).toContainText(`${row.charge} ${fin.currency}`)
    }

    // 返回结果主视图直接导出 Excel 并对账
    await page.getByRole('button', { name: /返回过程与税务|Back to Process & Tax/i }).click()
    const seenExports: number[] = []
    page.on('request', (req) => {
      if (req.method() === 'POST' && new URL(req.url()).pathname.endsWith('/exports/excel')) {
        const body = req.postDataJSON() as { evidence_package_id: number }
        seenExports.push(body.evidence_package_id)
      }
    })
    const pending = page.waitForEvent('download', { timeout: 120_000 })
    await page.getByRole('button', { name: /导出 Excel|Export Excel/i }).click()
    const download = await pending
    const file = path.join(fs.mkdtempSync(path.join(os.tmpdir(), 'pies-d3-')), 'report.xlsx')
    await download.saveAs(file)
    const xml = workbookXml(fs.readFileSync(file))
    expect(seenExports.at(-1)).toBe(result.result.evidence.id)
    expect(xml).toContain('grid1')
    expect(xml).toContain('electricity_import')
    expect(xml).toContain('CNY/kW')
    expect(xml).toContain(String(taskId))
    expect(xml).toContain(fin.annual_operation[0].demand_charge)

    session.assertNoErrors()
    await context.close()
    await api.close()
  })
})
