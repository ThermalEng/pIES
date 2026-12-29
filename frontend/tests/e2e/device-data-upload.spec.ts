// 从数据管理页验收标准 step 文件、原始曲线窗口与退役格式提示。

import { OFFICIAL_GENERATOR, OFFICIAL_SOLVER } from './setup/assembly'
import { test, expect } from '@playwright/test'
import type { Page, BrowserContext } from '@playwright/test'
import { createSession, uniqueName, strongPassword } from './fixtures'
import { buildMinimalModel } from './setup/devices'
import { createEngineer, loginToken, requestJson } from './setup/api'

const STEP_CSV = [
  '# schema: ies.device-data',
  '# schema_version: 1.0.0',
  '# dataset_id: e2e_history',
  '# source_mode: data_raw',
  '# resolution: 1h',
  '# unit.electricity_demand: kW',
  'step,electricity_demand',
  ...Array.from({ length: 24 }, (_, i) => `${i},${i % 2 === 0 ? 48 : 49}`),
].join('\n') + '\n'

test.describe('标准 step 数据', () => {
  test('上传、预览并拒绝旧时间戳文件 @basic', async ({ browser }) => {
    const username = uniqueName('es-ddupload')
    const password = strongPassword('Init')
    const projectName = uniqueName('QA 上传格式项目')
    const apiCtx = await browser.newContext({ baseURL: process.env.E2E_APP_URL ?? 'http://web:80' })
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

    const context: BrowserContext = await browser.newContext()
    const page: Page = await context.newPage()
    const session = await createSession(page, username, password)
    await page.getByText(projectName).click()
    await expect(page).toHaveURL(/\/projects\/\d+\/tasks$/)
    await expect(page.getByRole('button', { name: /提交任务|Submit task/i }).first()).toBeVisible()
    await page.getByRole('navigation', { name: /工作台|Workspace/i }).getByText('数据管理').click()
    await expect(page).toHaveURL(/\/data$/)

    // step 文件: 进入自描述模式并上传成功。
    await page.getByRole('button', { name: /上传数据|Upload/ }).first().click()
    await page.locator('#dset-name').fill('e2e-step-history')
    await page.locator('#dset-file').setInputFiles({
      name: 'history.csv',
      mimeType: 'text/csv',
      buffer: Buffer.from(STEP_CSV),
    })
    await expect(page.getByText(/标准 step 数据文件（ies\.device-data）|Standard step CSV \(ies\.device-data\)/).first()).toBeVisible()
    await expect(page.locator('#dset-offset')).toHaveCount(0)
    await page.getByRole('textbox', { name: /来源与转换说明|Source and conversion notes/i }).fill('Meter readings converted to kW')
    await page.getByRole('button', { name: /上传数据|Upload/ }).last().click()
    await expect(page.getByText(/已通过校验|Validation passed/).first()).toBeVisible({ timeout: 30_000 })
    await page.getByRole('button', { name: /^确定$|^OK$/i }).click()

    const row = page.getByRole('row', { name: /e2e-step-history/i })
    await expect(row.getByText(/Meter readings converted to kW/)).toBeVisible()
    await row.getByRole('button', { name: /预览|Preview/i }).click()
    const preview = page.getByRole('dialog')
    await expect(preview.getByRole('img', { name: /原分辨率曲线|Original-resolution curve/i })).toBeVisible()
    await expect(preview.getByText('1,164', { exact: true })).toBeVisible()
    await expect(preview.getByText(/最大值 \(kW\)|Maximum \(kW\)/)).toBeVisible()
    await expect(preview.getByRole('img', { name: /月度分布|Monthly distribution/i })).toHaveCount(0)
    await preview.getByRole('spinbutton', { name: /指定起始 step|Start step/i }).fill('20')
    await preview.getByRole('button', { name: /定位|Go to step/i }).click()
    await expect(preview.getByText('step 20–23 / 24')).toBeVisible()
    await preview.getByRole('button', { name: /关闭|Close/i }).last().click()

    await page.getByRole('button', { name: /上传数据|Upload/ }).first().click()
    await page.locator('#dset-name').fill('e2e-generic')
    await page.locator('#dset-file').setInputFiles({
      name: 'generic.csv',
      mimeType: 'text/csv',
      buffer: Buffer.from('timestamp,e_load\n2026-01-01 00:00,100\n'),
    })
    await expect(page.getByRole('alert').filter({ hasText: /ies.device-data/ })).toBeVisible()
    await expect(page.getByRole('button', { name: /上传数据|Upload/ }).last()).toBeDisabled()

    session.assertNoErrors()
    await context.close()
  })
})
