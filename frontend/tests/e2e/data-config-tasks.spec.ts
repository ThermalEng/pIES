// 数据上传、质量报告与设备引用验收（方案 A：退役手工“绑定到项目”，以设备引用为唯一权威）。
// 配置保存/提交见 config-revision.spec.ts; 真实求解/结果/导出见 financial-evaluation.spec.ts。
// 前置: 独立用户、项目与纯技术设备/地区财税预设由 API 造数;
// 数据生成、系统建模设备数据/价格序列一对多引用与数据页实时展示全部走 UI。

import { test, expect } from '@playwright/test'
import type { Page, BrowserContext } from '@playwright/test'
import { createSession, uniqueName, strongPassword } from './fixtures'
import { createEngineer, loginToken, requestJson } from './setup/api'
import { financeProfile } from './financial-scaffold'

test.describe('场景 4: 数据上传 / 质量报告 / 设备引用', () => {
  test('内置样例生成后默认未引用、无手工绑定按钮', async ({ browser }) => {
    const username = uniqueName('es-data')
    const password = strongPassword('Init')
    const projectName = uniqueName('QA 数据项目')
    const apiCtx = await browser.newContext({ baseURL: process.env.E2E_APP_URL ?? 'http://web:80' })
    await createEngineer(apiCtx.request, username, password)
    const setupToken = await loginToken(apiCtx.request, username, password)
    const createdProj = await requestJson(apiCtx.request, 'POST', '/api/projects', {
      name: projectName,
      baseline_resolution: '1h',
      baseline_start_year: 2026,
      baseline_scenario_mode: 'single',
    }, setupToken)
    await requestJson(apiCtx.request, 'PUT', `/api/projects/${createdProj.project?.id ?? createdProj.id}/config`, {
      calculation_config: {
        schema: 'ies.calculation-config',
        schema_version: '1.0.0',
        mode: 'planning',
        predictions: [],
        generator: 'ies.generator.highs_milp@1.2.0',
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
    await apiCtx.close()

    const context: BrowserContext = await browser.newContext()
    const page: Page = await context.newPage()
    const session = await createSession(page, username, password)
    await page.getByText(projectName).click()
    await expect(page).toHaveURL(/\/projects\/\d+\/tasks$/)
    await expect(page.getByRole('button', { name: /提交任务|Submit task/i }).first()).toBeVisible()
    await page.getByRole('navigation', { name: /工作台|Workspace/i }).getByText('数据管理').click()
    await expect(page).toHaveURL(/\/data$/)

    // 4a. 打开"内置样例数据"对话框, 生成 1h 合成数据
    await page.getByRole('button', { name: /内置样例数据|Built-in sample data/i }).click()
    await expect(page.getByText(/生成合成数据|Generate synthetic data/i)).toBeVisible()
    await page.getByRole('button', { name: /生成并上传|Generate & upload/i }).click()
    await expect(page.getByText(/已通过校验|Validation passed|Good quality/i).first()).toBeVisible({ timeout: 30_000 })
    await page.getByRole('button', { name: /^确定$|^OK$/i }).click()

    // 4b. 数据集列表出现，默认显示“未引用”，且不再存在旧版手工“绑定到项目”按钮
    await expect(page.getByText(/样例|sample/i).first()).toBeVisible()
    await expect(page.getByText(/^未引用$|^Unused$/i).first()).toBeVisible({ timeout: 10_000 })
    await expect(page.getByRole('button', { name: /绑定到项目|Bind to project|解除绑定|Unbind/i })).toHaveCount(0)

    session.assertNoErrors()
    await context.close()
  })
})

test.describe('设备数据与价格序列一对多引用同步', () => {
  test('多设备复用同一负荷与电价序列后，数据管理页与版本弹窗实时展示引用明细', async ({ browser }) => {
    test.setTimeout(180_000)
    const username = uniqueName('es-usage-sync')
    const password = strongPassword('Init')
    const projectName = uniqueName('QA 一对多引用项目')
    const profileId = uniqueName('usage-sync-prof')
    const loadSampleName = uniqueName('sample-load')
    const priceSampleName = uniqueName('sample-price')

    const setup = await browser.newContext({ baseURL: process.env.E2E_APP_URL ?? 'http://web:80' })
    await createEngineer(setup.request, username, password)
    const token = await loginToken(setup.request, username, password)
    const created = await requestJson(setup.request, 'POST', '/api/projects', {
      name: projectName,
      baseline_resolution: '1h',
      baseline_start_year: 2026,
      baseline_scenario_mode: 'single',
    }, token)
    const projectId = created.project?.id ?? created.id
    await requestJson(setup.request, 'POST', '/api/finance-profiles', {
      finance_profile: financeProfile(profileId),
    }, token)
    await requestJson(setup.request, 'PUT', `/api/projects/${projectId}/finance-profile`, {
      profile_ref: { id: profileId },
    }, token)
    const before = await requestJson(setup.request, 'GET', `/api/projects/${projectId}`, undefined, token)
    await requestJson(setup.request, 'PUT', `/api/projects/${projectId}/draft`, {
      expected_revision: before.draft.revision,
      commands: [
        {
          id: 'u-grid1', unit: 'model', type: 'model.upsert_device',
          payload: {
            name: 'grid1', device_type: 'ies.device.grid_connection', kind: 'existing',
            params: { max_import_power_kw: 2000, max_export_power_kw: 200 },
            position: { x: 80, y: 80 },
          },
        },
        {
          id: 'u-load1', unit: 'model', type: 'model.upsert_device',
          payload: {
            name: 'load1', device_type: 'ies.device.electric_load', kind: 'new',
            params: { peak_power_kw: 2000 },
            position: { x: 360, y: 80 },
          },
        },
        {
          id: 'u-grid2', unit: 'model', type: 'model.upsert_device',
          payload: {
            name: 'grid2', device_type: 'ies.device.grid_connection', kind: 'existing',
            params: { max_import_power_kw: 2000, max_export_power_kw: 200 },
            position: { x: 80, y: 260 },
          },
        },
        {
          id: 'u-load2', unit: 'model', type: 'model.upsert_device',
          payload: {
            name: 'load2', device_type: 'ies.device.electric_load', kind: 'new',
            params: { peak_power_kw: 2000 },
            position: { x: 360, y: 260 },
          },
        },
        {
          id: 'u-conn1', unit: 'model', type: 'model.upsert_connection',
          payload: {
            name: 'c-g1-l1', from_device: 'grid1', from_port: 'electricity_import',
            to_device: 'load1', to_port: 'electricity_in',
          },
        },
        {
          id: 'u-conn2', unit: 'model', type: 'model.upsert_connection',
          payload: {
            name: 'c-g2-l2', from_device: 'grid2', from_port: 'electricity_import',
            to_device: 'load2', to_port: 'electricity_in',
          },
        },
      ],
    }, token)
    await requestJson(setup.request, 'PUT', `/api/projects/${projectId}/config`, {
      calculation_config: {
        schema: 'ies.calculation-config',
        schema_version: '1.0.0',
        mode: 'planning',
        predictions: [],
        generator: 'ies.generator.highs_milp@1.2.0',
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
    }, token)
    await setup.close()

    const context = await browser.newContext()
    const page = await context.newPage()
    const session = await createSession(page, username, password)
    await page.getByText(projectName).click()
    await page.getByRole('navigation', { name: /工作台|Workspace/i }).getByText('数据管理').click()
    await expect(page).toHaveURL(/\/data$/)

    async function addSample(name: string, kind: 'device' | 'price') {
      await page.getByRole('button', { name: /内置样例数据|Built-in sample data/i }).click()
      const dialog = page.getByRole('dialog')
      await dialog.locator('#sample-name').fill(name)
      await dialog.locator('#sample-kind').selectOption(kind)
      await dialog.getByRole('button', { name: /生成并上传|Generate & upload/i }).click()
      await expect(dialog.getByText(/已通过校验|Validation passed/i).first()).toBeVisible({ timeout: 60_000 })
      await dialog.getByRole('button', { name: /^确定$|^OK$/i }).click()
      await expect(page.getByRole('row').filter({ hasText: name })).toBeVisible()
    }

    const row = (name: string) => page.getByRole('row').filter({ hasText: name })
    const unused = /^未引用$|^Unused$/i
    const inUseTwo = /已引用\s*\(2\)|In use\s*\(2\)/i

    // 1. 生成电负荷样例与分时电价样例，初始均为“未引用”且无手工绑定按钮
    await addSample(loadSampleName, 'device')
    await addSample(priceSampleName, 'price')
    await expect(row(loadSampleName).getByText(unused)).toBeVisible()
    await expect(row(priceSampleName).getByText(unused)).toBeVisible()
    await expect(page.getByRole('button', { name: /绑定到项目|Bind to project/i })).toHaveCount(0)

    // 2. 在系统建模中将同一负荷样例绑定到 load1 和 load2，将同一分时电价样例绑定到 grid1 和 grid2
    await page.getByRole('navigation', { name: /工作台|Workspace/i }).getByText(/系统建模|System Modeling/i).click()
    await expect(page).toHaveURL(/\/model$/)

    async function bindLoadSeries(deviceName: string) {
      await page.getByText(deviceName, { exact: true }).first().click()
      await page.locator('#mp-device-sidebar-tab-physical').click()
      await page.locator('#mp-source-mode-electricity_demand').selectOption('data_repeat')
      const versionSelect = page.locator('#mp-source-version-electricity_demand')
      await expect(versionSelect.locator('option', { hasText: loadSampleName }).first()).toBeAttached({ timeout: 15_000 })
      const optVal = await versionSelect.locator('option', { hasText: loadSampleName }).first().getAttribute('value')
      expect(optVal).toBeTruthy()
      const saveResp = page.waitForResponse(
        (r) => r.request().method() === 'PUT' && new URL(r.url()).pathname === `/api/projects/${projectId}/draft` && r.status() === 200,
      )
      await versionSelect.selectOption(optVal!)
      await saveResp
    }

    async function bindGridPrice(deviceName: string) {
      await page.getByText(deviceName, { exact: true }).first().click()
      await page.locator('#mp-device-sidebar-tab-economics').click()
      await page.locator('#mp-tariff-add-port').selectOption('electricity_import')
      await page.locator('#mp-tariff-add-btn').click()
      await page.locator('#mp-tariff-cat-electricity_import').selectOption('op_elec')
      await page.locator('#mp-tariff-kind-electricity_import').selectOption('time_series')
      const pick = page.locator('#mp-tariff-ts-pick-electricity_import')
      await expect(pick.locator('option', { hasText: priceSampleName }).first()).toBeAttached({ timeout: 15_000 })
      const optVal = await pick.locator('option', { hasText: priceSampleName }).first().getAttribute('value')
      expect(optVal).toBeTruthy()
      await pick.selectOption(optVal!)
      await page.locator('#mp-econ-save').click()
      await expect(page.getByTestId('mp-device-economics').getByText(/经济参数已保存|Economics saved/i)).toBeVisible({ timeout: 15_000 })
    }

    await bindLoadSeries('load1')
    await bindLoadSeries('load2')
    await bindGridPrice('grid1')
    await bindGridPrice('grid2')

    // 3. 切回数据管理页（无需整页刷新），立即显示一对多引用明细
    await page.getByRole('navigation', { name: /工作台|Workspace/i }).getByText('数据管理').click()
    await expect(page).toHaveURL(/\/data$/)
    await expect(row(loadSampleName).getByText(inUseTwo)).toBeVisible({ timeout: 15_000 })
    await expect(row(loadSampleName)).toContainText('load1.electricity_demand')
    await expect(row(loadSampleName)).toContainText('load2.electricity_demand')
    await expect(row(priceSampleName).getByText(inUseTwo)).toBeVisible({ timeout: 15_000 })
    await expect(row(priceSampleName)).toContainText('grid1.electricity_import')
    await expect(row(priceSampleName)).toContainText('grid2.electricity_import')

    // 4. 版本弹窗与主表同源显示设备引用明细，无旧“绑定/解除绑定”操作
    for (const [name, expectedTargets] of [
      [loadSampleName, ['load1.electricity_demand', 'load2.electricity_demand']],
      [priceSampleName, ['grid1.electricity_import', 'grid2.electricity_import']],
    ] as const) {
      await row(name).getByRole('button', { name: /版本|Versions/i }).click()
      const dialog = page.getByRole('dialog')
      await expect(dialog.getByText(inUseTwo)).toBeVisible()
      for (const target of expectedTargets) {
        await expect(dialog).toContainText(target)
      }
      await expect(dialog.getByRole('button', { name: /绑定到项目|解除绑定|Bind to project|Unbind/i })).toHaveCount(0)
      await dialog.getByRole('button', { name: /^关闭$|^Close$/i }).last().click()
    }

    // 5. 整页刷新后引用明细仍完整保持
    await page.reload()
    await expect(row(loadSampleName).getByText(inUseTwo)).toBeVisible({ timeout: 15_000 })
    await expect(row(priceSampleName).getByText(inUseTwo)).toBeVisible({ timeout: 15_000 })
    session.assertNoErrors()
    await context.close()
  })
})
