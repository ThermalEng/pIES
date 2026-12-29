// PR11（ADR-0024 B3）：价格序列统一使用 ies.device-data@1.0.0，通过 dataset_version_id（+ column）绑定。
//
// - 价格 CSV 经上传对话框同口上传：头扫描识别 device-data（文件分辨率只读行可见，字段/UTC 偏移隐藏）；
// - 支持 data_raw（供 monthly_tou@2.0.0 生成全运营期序列）与 data_full（直接绑定到存量设备能源计价）；
// - 设备侧栏选择价格列后保存为 pricing: { kind: 'time_series', mode: 'data_full', dataset_version_id, column }。

import { readFileSync } from 'node:fs'
import { OFFICIAL_GENERATOR, OFFICIAL_SOLVER } from './setup/assembly'
import { test, expect } from '@playwright/test'
import type { Browser, Page, BrowserContext } from '@playwright/test'
import { createSession, uniqueName, strongPassword } from './fixtures'
import { scaffoldProject } from './financial-scaffold'
import { regenerate } from './generator-ui'
import { buildMinimalModel } from './setup/devices'
import { createEngineer, loginToken, requestJson } from './setup/api'

const priceCsv = (points: number, sourceMode: 'data_full' | 'data_raw' = 'data_full', datasetId = 'tou_price') => [
  '# schema: ies.device-data',
  '# schema_version: 1.0.0',
  `# dataset_id: ${datasetId}`,
  `# source_mode: ${sourceMode}`,
  '# resolution: 1h',
  '# unit.price: CNY/kWh',
  'step,price',
  ...Array.from({ length: points }, (_, i) => `${i},${i % 2 === 0 ? 0.7 : 0.35}`),
].join('\n') + '\n'

function appUrl(): string {
  return process.env.E2E_APP_URL ?? 'http://web:80'
}

async function prepareProject(browser: Browser, tag: string): Promise<{ username: string; password: string; projectName: string }> {
  const username = uniqueName(tag)
  const password = strongPassword('Init')
  const projectName = uniqueName('QA 价格项目')
  const apiCtx = await browser.newContext({ baseURL: appUrl() })
  await createEngineer(apiCtx.request, username, password)
  const setupToken = await loginToken(apiCtx.request, username, password)
  const createdProj = await requestJson(apiCtx.request, 'POST', '/api/projects', {
    name: projectName,
    baseline_resolution: '1h',
    baseline_start_year: 2026,
    baseline_operation_years: 1,
    baseline_scenario_mode: 'single',
  }, setupToken)
  const projectId = createdProj.project?.id ?? createdProj.id
  await requestJson(apiCtx.request, 'PUT', `/api/projects/${projectId}/config`, {
    calculation_config: {
      schema: 'ies.calculation-config',
      schema_version: '1.0.0',
      mode: 'planning',
      generator: OFFICIAL_GENERATOR,
      solver: OFFICIAL_SOLVER,
      algorithm: null,
      evaluators: [],
      precision: 'medium',
      time_limit_seconds: 600,
      options: {},
      seed: null,
      outputs: ['solution'],
    },
    expected_revision: null,
  }, setupToken)
  await buildMinimalModel(apiCtx.request, projectId, setupToken)
  await apiCtx.close()
  return { username, password, projectName }
}

async function gotoDataPage(page: Page, username: string, password: string, projectName: string) {
  const session = await createSession(page, username, password)
  await page.getByText(projectName).click()
  await expect(page).toHaveURL(/\/projects\/\d+\/tasks$/)
  await expect(page.getByRole('button', { name: /提交任务|Submit task/i }).first()).toBeVisible()
  await page.getByRole('navigation', { name: /工作台|Workspace/i }).getByText('数据管理').click()
  await expect(page).toHaveURL(/\/data$/)
  return session
}

/** 上传标准 ies.device-data 价格 CSV（上传对话框保持打开）。 */
async function uploadPriceCsv(
  page: Page,
  datasetName: string,
  points = 8760,
  sourceMode: 'data_full' | 'data_raw' = 'data_full',
): Promise<void> {
  await page.getByRole('button', { name: /上传数据|Upload/ }).first().click()
  await page.locator('#dset-name').fill(datasetName)
  await page.locator('#dset-file').setInputFiles({
    name: 'tou.price.csv',
    mimeType: 'text/csv',
    buffer: Buffer.from(priceCsv(points, sourceMode)),
  })
  await expect(page.locator('#dset-res-ro')).toBeVisible()
  await expect(page.locator('#dset-offset')).toHaveCount(0)
  await page.getByRole('button', { name: /上传数据|Upload/ }).last().click()
  await expect(page.getByText(/已通过校验|Validation passed/).first()).toBeVisible({ timeout: 30_000 })
}

test.describe('价格序列统一上传（ies.device-data）', () => {
  test('上传标准价格 CSV 后主表版本持久可查、支持下载且不展示已退役价格对象 ID', async ({ browser }) => {
    const { username, password, projectName } = await prepareProject(browser, 'es-priceupload')
    const context: BrowserContext = await browser.newContext()
    const page: Page = await context.newPage()
    const session = await gotoDataPage(page, username, password, projectName)
    await uploadPriceCsv(page, 'e2e-price-series', 8760, 'data_full')
    await expect(page.getByLabel(/价格对象 ID|Price object ID/)).toHaveCount(0)
    await page.getByRole('button', { name: /^确定$|^OK$/i }).click()

    const priceRow = page.getByRole('row').filter({ hasText: 'e2e-price-series' }).first()
    await expect(priceRow.getByText('v1', { exact: true })).toBeVisible()
    await expect(priceRow.getByText('1h', { exact: true })).toBeVisible()
    await expect(page.locator('#price-oid-detail')).toHaveCount(0)
    const [download] = await Promise.all([
      page.waitForEvent('download', { timeout: 60_000 }),
      priceRow.getByRole('button', { name: /下载 CSV|Download CSV/i }).click(),
    ])
    expect(download.suggestedFilename()).toBe('e2e-price-series_v1.csv')
    const downloadPath = await download.path()
    expect(downloadPath).toBeTruthy()
    expect(readFileSync(downloadPath as string, 'utf-8')).toContain('step,price')

    await page.reload()
    const priceRowReloaded = page.getByRole('row').filter({ hasText: 'e2e-price-series' }).first()
    await expect(priceRowReloaded.getByText('v1', { exact: true })).toBeVisible()
    await expect(priceRowReloaded.getByText('1h', { exact: true })).toBeVisible()
    await expect(priceRowReloaded.getByRole('button', { name: /下载 CSV|Download CSV/i })).toBeEnabled()

    session.assertNoErrors()
    await context.close()
  })
})

async function generateMonthlyPrice(page: Page): Promise<string> {
  await uploadPriceCsv(page, 'daily-price', 24, 'data_raw')
  await page.getByRole('button', { name: '确定' }).click()
  await page.getByRole('button', { name: '生成数据序列' }).click()
  const dialog = page.getByRole('dialog')
  await dialog.getByLabel('名称').fill('monthly-price')
  await dialog.getByLabel('数据生成器插件').selectOption('ies.data_generator.monthly_tou@2.0.0')
  await dialog.getByLabel('年均价格涨幅').fill('0.02')
  for (let month = 1; month <= 12; month++) {
    const curve = dialog.getByRole('combobox', { name: new RegExp(`^${month}月典型日价格曲线`) })
    const daily = curve.getByRole('option', { name: /daily-price.*price.*CNY\/kWh/ })
    await curve.selectOption(await daily.getAttribute('value') as string)
  }
  await expect(dialog.getByTestId('dg-output-preview')).toContainText('price (CNY/kWh)')
  await dialog.getByRole('button', { name: /保存生成数据序列/ }).click()
  await expect(dialog).toBeHidden()
  await regenerate(page, 1)
  await page.reload()
  return 'monthly-price'
}

for (const [title, preparePrice] of [
  ['手工上传两年逐时价格后，设备绑定按项目总步数选用全周期模式', async (page: Page) => {
    await uploadPriceCsv(page, 'price-2025-2026', 17520, 'data_full')
    await page.getByRole('button', { name: /^确定$|^OK$/i }).click()
    return 'price-2025-2026'
  }],
  ['分月典型日生成两年电价后，设备直接绑定物化的全周期序列', generateMonthlyPrice],
] as const) {
  test(title, async ({ page, request }) => {
    if (preparePrice === generateMonthlyPrice) test.setTimeout(180_000)
    const username = uniqueName('es-full-price')
    const password = strongPassword('Init')
    await createEngineer(request, username, password)
    const token = await loginToken(request, username, password)
    const name = uniqueName('full-price')
    const pid = await scaffoldProject(requestJson, request, token, name, uniqueName('price-fin'), { operationYears: 2 })
    const session = await gotoDataPage(page, username, password, name)
    const targetDatasetName = await preparePrice(page)
    await page.getByRole('navigation', { name: /工作台|Workspace/ }).getByText('系统建模').click()
    await page.getByText('grid1', { exact: true }).first().click()
    await page.locator('#mp-device-sidebar-tab-economics').click()
    await page.locator('#mp-tariff-kind-electricity_import').selectOption('time_series')
    const picker = page.getByLabel('electricity_import price dataset')
    const targetOpt = picker.locator('option', { hasText: targetDatasetName }).first()
    const optVal = await targetOpt.getAttribute('value')
    expect(optVal).toBeTruthy()
    await picker.selectOption(optVal as string)
    await page.locator('#mp-econ-save').click()
    await expect(page.getByTestId('mp-device-economics').getByText(/经济参数已保存|Economics saved/)).toBeVisible()
    const project = await requestJson(request, 'GET', `/api/projects/${pid}`, undefined, token)
    const grid = project.draft.content.model.devices.find((d: { name: string }) => d.name === 'grid1')
    expect(grid.economics.energy_tariffs.electricity_import.pricing).toMatchObject({
      kind: 'time_series',
      mode: 'data_full',
      column: 'price',
      series_meta: { point_count: 17520 },
    })
    expect(typeof grid.economics.energy_tariffs.electricity_import.pricing.dataset_version_id).toBe('number')
    session.assertNoErrors()
  })
}
