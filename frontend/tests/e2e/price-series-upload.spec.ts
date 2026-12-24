// F3 收口①：价格序列文件上传后用户可取得 ref，刷新版本详情仍可取得。
//
// - 价格 CSV 经上传对话框同口上传：头扫描识别 price-series（文件分辨率
//   只读行可见，字段/UTC 偏移隐藏），与 device-data 同一自描述路径；
// - 上传成功后结果面板显示可复制的价格对象 ID（存量设备端口能源计价
//   time_series.ref 即填该值）；关闭后打开版本详情仍可见同一 oid（DB 版本行持久化，
//   非仅上传返回体）；刷新页面后复查仍可见。
// F3 复制语义收口：成功态只在真实复制成功后出现；复制不可用时给出
// 可见失败反馈（结果面板与版本详情共用同一局部复制块）。
// 文件选择用 setInputFiles（无需拖放）；独立用户 + API 前置造数。

import { OFFICIAL_GENERATOR } from './setup/assembly'
import { test, expect } from '@playwright/test'
import type { Browser, Page, BrowserContext } from '@playwright/test'
import { createSession, uniqueName, strongPassword } from './fixtures'
import { scaffoldProject } from './financial-scaffold'
import { regenerate } from './generator-ui'
import { buildMinimalModel } from './setup/devices'
import { createEngineer, loginToken, requestJson } from './setup/api'

const priceCsv = (points: number) => [
  '# schema: ies.price-series',
  '# schema_version: 1.0.0',
  '# resolution: 1h',
  '# unit: CNY/kWh',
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
      solver: 'ies.solver.highs@1.16.1',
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

/** 上传价格文件并返回结果面板中的 oid（上传对话框保持打开）。 */
async function uploadPriceAndReadOid(page: Page, datasetName: string, points = 24): Promise<string> {
  await page.getByRole('button', { name: /上传数据|Upload/ }).first().click()
  await page.locator('#dset-name').fill(datasetName)
  await page.locator('#dset-file').setInputFiles({
    name: 'tou.price.csv',
    mimeType: 'text/csv',
    buffer: Buffer.from(priceCsv(points)),
  })
  await expect(page.locator('#dset-res-ro')).toBeVisible()
  await expect(page.locator('#dset-offset')).toHaveCount(0)
  await page.getByRole('button', { name: /上传数据|Upload/ }).last().click()
  await expect(page.getByText(/已通过校验|Validation passed/).first()).toBeVisible({ timeout: 30_000 })
  const oidInput = page.getByLabel(/价格对象 ID|Price object ID/)
  await expect(oidInput).toBeVisible()
  const oid = await oidInput.inputValue()
  expect(oid).toMatch(/^[0-9a-f]{64}$/)
  return oid
}

test.describe('价格序列上传：对象 ID 可取且版本详情持久可查', () => {
  test('上传显示可复制 oid，刷新后版本详情仍显示同一 oid', async ({ browser }) => {
    const { username, password, projectName } = await prepareProject(browser, 'es-priceupload')
    const context: BrowserContext = await browser.newContext()
    const page: Page = await context.newPage()
    const session = await gotoDataPage(page, username, password, projectName)
    const oid = await uploadPriceAndReadOid(page, 'e2e-price-series')
    await page.getByRole('button', { name: /^确定$|^OK$/i }).click()

    // 版本详情复查同源可得（DB 持久化，非仅上传返回体）：点开对应数据集版本行，
    // 详情内的可复制输入框值与上传所得为同一 oid。
    await page.getByRole('row').filter({ hasText: 'e2e-price-series' }).first().getByRole('button', { name: /版本|Versions/ }).click()
    const versionsDialog = page.getByRole('dialog').filter({ hasText: /版本列表/ })
    await versionsDialog.getByRole('row').filter({ hasText: /v1/ }).first().click()
    await expect(page.locator('#price-oid-detail')).toHaveValue(oid)
    // 版本详情也能实际复制：点击后出现已复制。
    await versionsDialog.getByRole('button', { name: /复制|Copy/ }).click()
    await expect(versionsDialog.getByText(/已复制|Copied/)).toBeVisible()

    // 刷新后仍可取得同一 oid。
    await page.reload()
    await page.getByRole('row').filter({ hasText: 'e2e-price-series' }).first().getByRole('button', { name: /版本|Versions/ }).click()
    const versionsDialog2 = page.getByRole('dialog').filter({ hasText: /版本列表/ })
    await versionsDialog2.getByRole('row').filter({ hasText: /v1/ }).first().click()
    await expect(page.locator('#price-oid-detail')).toHaveValue(oid)

    session.assertNoErrors()
    await context.close()
  })

  test('复制按钮真实成功后才显示已复制', async ({ browser }) => {
    const { username, password, projectName } = await prepareProject(browser, 'es-pricecopy-ok')
    const context: BrowserContext = await browser.newContext({ permissions: ['clipboard-read', 'clipboard-write'] })
    const page: Page = await context.newPage()
    const session = await gotoDataPage(page, username, password, projectName)
    await uploadPriceAndReadOid(page, 'e2e-price-copy-ok')
    await page.getByRole('button', { name: /复制|Copy/ }).first().click()
    // 本环境无 Clipboard API，走框选回退：浏览器返回成功信号才显示已复制。
    await expect(page.getByText(/已复制|Copied/).first()).toBeVisible()
    await expect(page.getByText(/复制失败|Copy failed/)).toHaveCount(0)
    session.assertNoErrors()
    await context.close()
  })

  test('复制不可用时给出可见失败反馈且不显示已复制', async ({ browser }) => {
    const { username, password, projectName } = await prepareProject(browser, 'es-pricecopy-fail')
    const context: BrowserContext = await browser.newContext()
    const page: Page = await context.newPage()
    await page.addInitScript(() => {
      Object.defineProperty(window.navigator, 'clipboard', { value: undefined, configurable: true })
      document.execCommand = () => false
    })
    const session = await gotoDataPage(page, username, password, projectName)
    await uploadPriceAndReadOid(page, 'e2e-price-copy-fail')
    await page.getByRole('button', { name: /复制|Copy/ }).first().click()
    await expect(page.getByText(/复制失败|Copy failed/).first()).toBeVisible()
    await expect(page.getByText(/已复制|Copied/)).toHaveCount(0)
    session.assertNoErrors()
    await context.close()
  })
})

async function generateMonthlyPrice(page: Page): Promise<string> {
  await uploadPriceAndReadOid(page, 'daily-price')
  await page.getByRole('button', { name: '确定' }).click()
  await page.getByRole('button', { name: '插入数据生成器' }).click()
  const dialog = page.getByRole('dialog')
  await dialog.getByLabel('名称').fill('monthly-price')
  await dialog.getByLabel('数据生成器插件').selectOption('ies.data_generator.monthly_tou@1.0.0')
  await dialog.getByLabel('年均价格涨幅').fill('0.02')
  for (let month = 1; month <= 12; month++) {
    const curve = dialog.getByRole('combobox', { name: new RegExp(`^${month}月典型日价格曲线`) })
    const daily = curve.getByRole('option', { name: /daily-price.*price.*CNY\/kWh/ })
    await curve.selectOption(await daily.getAttribute('value') as string)
  }
  await expect(dialog.getByTestId('dg-output-preview')).toContainText('price (CNY/kWh)')
  await dialog.getByRole('button', { name: '保存生成器' }).click()
  await expect(dialog).toBeHidden()
  await regenerate(page, 1)
  await page.getByRole('row', { name: /monthly-price/ }).getByRole('button', { name: /版本/ }).click()
  await dialog.getByRole('row', { name: /v1/ }).click()
  const oid = await dialog.getByLabel(/价格对象 ID/).inputValue()
  expect(oid).toMatch(/^[0-9a-f]{64}$/)
  await page.reload()
  return oid
}

for (const [title, preparePrice] of [
  ['手工上传两年逐时价格后，设备绑定按项目总步数选用全周期模式', async (page: Page) => {
    const oid = await uploadPriceAndReadOid(page, 'price-2025-2026', 17520)
    await page.getByRole('button', { name: /^确定$|^OK$/i }).click()
    return oid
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
    const oid = await preparePrice(page)
    await page.getByRole('navigation', { name: /工作台|Workspace/ }).getByText('系统建模').click()
    await page.getByText('grid1', { exact: true }).first().click()
    await page.locator('#mp-device-sidebar-tab-economics').click()
    await page.locator('#mp-tariff-kind-electricity_import').selectOption('time_series')
    await page.getByLabel('electricity_import price dataset').selectOption(oid)
    await page.locator('#mp-econ-save').click()
    await expect(page.getByTestId('mp-device-economics').getByText(/经济参数已保存|Economics saved/)).toBeVisible()
    const project = await requestJson(request, 'GET', `/api/projects/${pid}`, undefined, token)
    const grid = project.draft.content.model.devices.find((d: { name: string }) => d.name === 'grid1')
    expect(grid.economics.energy_tariffs.electricity_import.pricing).toMatchObject({
      kind: 'time_series', mode: 'data_full', ref: oid, series_meta: { point_count: 17520 },
    })
    session.assertNoErrors()
  })
}
