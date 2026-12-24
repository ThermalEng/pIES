// 一次真实上传与任务中心提交覆盖版本绑定、冻结与页面投影。
// 装配准备使用公开接口。序列重复与单位换算在后端的插件输入边界验证。
import { OFFICIAL_FINANCE_EVALUATOR, OFFICIAL_GENERATOR } from './setup/assembly'
import { test, expect } from '@playwright/test'
import type { BrowserContext, Page } from '@playwright/test'
import path from 'node:path'
import { createSession, uniqueName, strongPassword } from './fixtures'
import { APP_URL as APP } from './fixtures/env'
import { financeProfile } from './setup/finance'
import { cloneAndConfigureDevices } from './setup/devices'
import { createEngineer, loginToken, requestJson } from './setup/api'

const CSV_PATH = path.join(process.cwd(), 'device-data-external', 'electric_load_repeat_24h.csv')

const HOURLY_ROWS = 8760
const EVALUATION_INPUTS = {
  constructionPeriod: '0',
  operationYears: '1',
  discountRate: '0.08',
}

function norm(text: string | null): string {
  return (text ?? '').replace(/\s+/g, ' ').trim()
}

interface HourlySeriesMeta {
  series_id: string
  instance_id: string
  variable_id: string
  unit: string
}

interface HourlyBody {
  field: string
  values: number[]
  total_rows: number
  unit: string
  instance_id: string
  variable_id: string
}

test.describe('外部数据 CSV 绑定与提交', () => {
  test.setTimeout(900_000)

  test('GUI 上传 → 声明/装配(公开 API) → GUI 提交(无阻断) → 核对冻结版本和结果展示', async ({ browser }) => {
    const username = uniqueName('es-csvgui')
    const password = strongPassword('Init')
    const projectName = uniqueName('CSV 提交项目')
    const profileId = `csv-gui-${Date.now()}`

    // ---- 0. 公开 API 前置: 用户/项目/画像/占位配置 ----
    const apiCtx = await browser.newContext({ baseURL: APP })
    await createEngineer(apiCtx.request, username, password)
    const setupToken = await loginToken(apiCtx.request, username, password)
    const created = await requestJson(apiCtx.request, 'POST', '/api/projects', {
      name: projectName,
      baseline_resolution: '1h',
      baseline_start_year: 2025,
      baseline_operation_years: 1,
      baseline_scenario_mode: 'single',
    }, setupToken)
    const pid: number = created.project?.id ?? created.id
    await requestJson(apiCtx.request, 'POST', '/api/finance-profiles', {
      finance_profile: financeProfile(profileId),
    }, setupToken)
    await requestJson(apiCtx.request, 'PUT', `/api/projects/${pid}/finance-profile`, {
      profile_ref: { id: profileId },
    }, setupToken)

    // 占位计算配置: 任务中心对话框需要已保存配置 revision(无配置时提交按钮
    // 保持禁用); 装配完成后以最终配置重写。outputs 含 metrics(公开配置词汇)。
    const placeholderConfig = await requestJson(apiCtx.request, 'PUT', `/api/projects/${pid}/config`, {
      calculation_config: {
        schema: 'ies.calculation-config',
        schema_version: '1.0.0',
        mode: 'planning',
        generator: OFFICIAL_GENERATOR,
        solver: 'ies.solver.highs@1.16.1',
        algorithm: null,
        evaluators: [{ evaluator: OFFICIAL_FINANCE_EVALUATOR, parameters: {} }],
        precision: 'medium',
        time_limit_seconds: 600,
        options: {},
        seed: null,
        outputs: ['solution', 'metrics'],
      },
      expected_revision: null,
    }, setupToken)

    // ---- 1. 真实 GUI: 数据页上传仓库外 step CSV ----
    const context1: BrowserContext = await browser.newContext()
    const page1: Page = await context1.newPage()
    const uploadSession = await createSession(page1, username, password)
    await page1.getByText(projectName).click()
    await expect(page1).toHaveURL(/\/projects\/\d+\/tasks$/)
    await expect(page1.getByRole('button', { name: /提交任务|Submit task/i }).first()).toBeVisible()
    await page1.getByRole('navigation', { name: /工作台|Workspace/i }).getByText('数据管理').click()
    await expect(page1).toHaveURL(/\/data$/)
    await page1.getByRole('button', { name: /上传数据|Upload/ }).first().click()
    await page1.locator('#dset-name').fill('e2e-device-data')
    await page1.locator('#dset-file').setInputFiles(CSV_PATH)
    await expect(page1.getByText(/设备数据 step 文件|Device-data step file/).first()).toBeVisible()
    await expect(page1.locator('#dset-offset')).toHaveCount(0)
    await page1.getByRole('button', { name: /上传数据|Upload/ }).last().click()
    await expect(page1.getByText(/已通过校验|Validation passed/).first()).toBeVisible({ timeout: 30_000 })
    await page1.getByRole('button', { name: /^确定$|^OK$/i }).click()
    uploadSession.assertNoErrors()
    await context1.close()

    // GUI 登录会替换该用户的既有 API 会话(每用户单活动会话), 重新登录取会话。
    const token = await loginToken(apiCtx.request, username, password)

    // ---- 2. 公开列表读取上传版本 id ----
    const dsList = await requestJson(apiCtx.request, 'GET', `/api/projects/${pid}/datasets`, undefined, token)
    const entry = (dsList.datasets as Array<{
      dataset: { name: string }
      latest_version: { id: number; resolution: string }
    }>).find((d) => d.dataset.name === 'e2e-device-data')
    expect(entry, 'GUI 上传的数据集应出现在公开列表').toBeTruthy()
    const dvid = Number(entry!.latest_version.id)
    expect(entry!.latest_version.resolution).toBe('1h')

    // ---- 3. 公开草稿命令: 来源声明 + 装配 + 计算基线/确认/配置 ----
    const rev: number = await cloneAndConfigureDevices(
      apiCtx.request,
      pid,
      token,
      [
        {
          id: 'guicsv-dev-grid1',
          prototypeId: 'ies.device.grid_connection',
          name: 'grid1',
          assetOrigin: 'existing',
          propertyValues: { max_import_power_kw: 800, max_export_power_kw: 200 },
          position: { x: 0.0, y: 0.0 },
          economics: {
            energy_tariffs: {
              electricity_import: {
                direction: 'purchase',
                tax_category: 'op_elec',
                aggregation: 'integrate_positive',
                pricing: { kind: 'constant', value: { value: '0.7', unit: 'CNY/kWh' } },
              },
            },
          },
        },
        {
          // 外部 CSV 消费入口: 预定义槽 electricity_demand 的数据来源声明
          // (本轮修复的预检对象; 合法 dict 声明必须经校验门禁放行)。
          id: 'guicsv-dev-load1',
          prototypeId: 'ies.device.electric_load',
          name: 'load1',
          assetOrigin: 'new',
          propertyValues: { peak_power_kw: 200 },
          predefinedInterfaces: {
            electricity_demand: {
              mode: 'data_repeat',
              dataset_version_id: dvid,
              column: 'electricity_demand',
            },
          },
          position: { x: 2.0, y: 0.0 },
        },
        {
          id: 'guicsv-dev-hp1',
          prototypeId: 'ies.device.heat_pump',
          name: 'hp1',
          assetOrigin: 'new',
          propertyValues: { rated_heat_kw: 600, cop: 3.5 },
          position: { x: 1.0, y: 1.0 },
          economics: {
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
            ],
          },
        },
        {
          id: 'guicsv-dev-heatload',
          prototypeId: 'ies.device.heat_load',
          name: 'heatload',
          assetOrigin: 'new',
          predefinedInterfaces: { heat_demand: { mode: 'constant', value: 30 } },
          position: { x: 3.0, y: 1.0 },
        },
      ],
      () => [
        {
          id: 'guicsv-conn-grid-load1', unit: 'model', type: 'model.upsert_connection',
          payload: {
            name: 'c-grid-load1', from_device: 'grid1', from_port: 'electricity_import',
            to_device: 'load1', to_port: 'electricity_in',
          },
        },
        {
          id: 'guicsv-conn-grid-hp1', unit: 'model', type: 'model.upsert_connection',
          payload: {
            name: 'c-grid-hp1', from_device: 'grid1', from_port: 'electricity_import',
            to_device: 'hp1', to_port: 'electricity_in',
          },
        },
        {
          id: 'guicsv-conn-hp-heat', unit: 'model', type: 'model.upsert_connection',
          payload: {
            name: 'c-hp-heat', from_device: 'hp1', from_port: 'heat_out',
            to_device: 'heatload', to_port: 'heat_in',
          },
        },
        {
          id: 'guicsv-calc', unit: 'config', type: 'config.patch',
          payload: {
            mode: 'fixed_operation',
            generator: OFFICIAL_GENERATOR,
            solver: 'ies.solver.highs@1.16.1',
            time_axis: { resolution: '1h', start: '2025-01-01T00:00:00Z' },
          },
        },
      ],
    )

    await requestJson(apiCtx.request, 'PUT', `/api/projects/${pid}/planning-config`, {
      planning_config: {
        objective: {
          sense: 'minimize',
          expression: 'grid1__electricity_import__energy_purchase + hp1__construction + hp1__maintenance',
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
    }, token)
    await requestJson(apiCtx.request, 'POST', `/api/projects/${pid}/versions`, {
      name: '计算基线', reason: 'snapshot_freeze', expected_revision: rev,
    }, token)
    await requestJson(apiCtx.request, 'POST', `/api/projects/${pid}/validation/baseline-confirm`, {
      assumptions: {},
    }, token)
    await requestJson(apiCtx.request, 'PUT', `/api/projects/${pid}/config`, {
      calculation_config: {
        schema: 'ies.calculation-config',
        schema_version: '1.0.0',
        mode: 'planning',
        generator: OFFICIAL_GENERATOR,
        solver: 'ies.solver.highs@1.16.1',
        algorithm: null,
        evaluators: [{ evaluator: OFFICIAL_FINANCE_EVALUATOR, parameters: {} }],
        precision: 'medium',
        time_limit_seconds: 600,
        options: {},
        seed: null,
        outputs: ['solution', 'metrics'],
      },
      expected_revision: placeholderConfig.revision,
    }, token)

    // ---- 4. 真实 GUI: 任务中心提交(本轮修复的被测动作) ----
    const context2: BrowserContext = await browser.newContext()
    const page2: Page = await context2.newPage()
    const submitSession = await createSession(page2, username, password)
    await page2.getByText(projectName).click({ timeout: 30_000 })
    await expect(page2).toHaveURL(/\/projects\/\d+\/tasks$/)
    await expect(page2.getByRole('button', { name: /提交任务|Submit task/i }).first()).toBeVisible()
    await page2.getByRole('navigation', { name: /工作台|Workspace/i }).getByText('任务中心').click({ timeout: 30_000 })
    await page2.getByRole('button', { name: /提交任务|Submit task/i }).first().click({ timeout: 30_000 })
    await page2.locator('#task-type').selectOption('optimization')
    await page2.locator('#task-construction-period').fill(EVALUATION_INPUTS.constructionPeriod)
    await expect(page2.locator('#task-operation-years')).toHaveValue(EVALUATION_INPUTS.operationYears)
    await page2.locator('#task-discount-rate').fill(EVALUATION_INPUTS.discountRate)
    await expect(page2.locator('#task-construction-payment-0')).toHaveValue('1')
    await expect(page2.locator('#task-construction-payment-0')).not.toBeEditable()
    const submitBtn = page2.getByRole('button', { name: /提交任务|Submit task/i }).last()
    // 对话框打开即触发的门禁预检须完成(检查中按钮 loading 禁用), 且合法来源
    // 声明不得产出阻断(修复前此处渲染 PARAM-UNIT-002 阻断弹层, 提交被驳回)。
    await expect(submitBtn).toBeEnabled({ timeout: 30_000 })
    await expect(page2.getByText(/正在检查项目校验门禁/)).toHaveCount(0)
    await expect(page2.getByText(/阻断问题|blocking issue/i)).toHaveCount(0)
    await submitBtn.click({ timeout: 30_000 })
    // 提交成功: 任务入列(修复前校验门禁驳回, 无新任务行, 弹层保留)。
    await expect(page2.locator('.ies-table__row').first()).toBeVisible({ timeout: 15_000 })

    // ---- 5. 真实 Worker: GUI 详情轮询“已完成” ----
    await page2.locator('.ies-table__row').first().click({ timeout: 30_000 })
    await expect(page2.locator('.ies-task-detail')).toBeVisible({ timeout: 10_000 })
    const detailBadge = page2.locator('.ies-task-detail .ies-badge__label').first()
    await expect(async () => {
      const text = (await detailBadge.textContent()) ?? ''
      expect(text).toMatch(/已完成|Completed/i)
    }).toPass({ timeout: 420_000, intervals: [10_000] })
    submitSession.assertNoErrors()
    await context2.close()

    // ---- 6. 公开 API 核对: 任务身份与冻结版本 ----
    const verifyToken = await loginToken(apiCtx.request, username, password)
    const tasks = await requestJson(apiCtx.request, 'GET', `/api/projects/${pid}/tasks`, undefined, verifyToken)
    const items = tasks.items as Array<{ id: number; status: string }>
    // 新项目仅本次 GUI 提交产生 1 个任务, 且已完成(GUI 轮询与此交叉印证)。
    expect(items.length).toBe(1)
    expect(items[0].status).toBe('completed')
    const taskId = Number(items[0].id)

    const inputs = await requestJson(apiCtx.request, 'GET', `/api/projects/${pid}/tasks/${taskId}/inputs`, undefined, verifyToken)
    expect((inputs.inputs.snapshot.dataset_version_ids as number[]).map(Number)).toContain(dvid)

    const viewRes = await requestJson(apiCtx.request, 'GET', `/api/projects/${pid}/tasks/${taskId}/result`, undefined, verifyToken)
    const result = viewRes.result
    const refs = result.hourly_refs as Array<{ rows: number; series: HourlySeriesMeta[] }>
    expect(refs.length).toBeGreaterThan(0)
    expect(refs[0].rows).toBe(HOURLY_ROWS)
    const metas = refs[0].series
    // 封存逐时引用按真实运行留存的公开输出精确匹配身份
    // (series_id = "<instance_id>.<variable_id>"), 不设同实例兜底。
    const loadMeta = metas.find((m) => m.instance_id === 'load1' && m.variable_id === 'electricity_in')
    expect(loadMeta, '封存引用应含 load1.electricity_in').toMatchObject({
      instance_id: 'load1',
      variable_id: 'electricity_in',
      series_id: 'load1.electricity_in',
      unit: 'kW',
    })
    const gridMeta = metas.find((m) => m.instance_id === 'grid1' && m.variable_id === 'electricity_import')
    expect(gridMeta, '封存引用应含 grid1.electricity_import').toMatchObject({
      instance_id: 'grid1',
      variable_id: 'electricity_import',
      series_id: 'grid1.electricity_import',
      unit: 'kW',
    })

    // 逐时响应身份/单位须与所选封存引用同源一致(field 为服务端对请求的回显)。
    const hourly = async (meta: HourlySeriesMeta): Promise<HourlyBody> => {
      const res = await apiCtx.request.get(
        `${APP}/api/projects/${pid}/tasks/${taskId}/result/hourly` +
        `?field=${encodeURIComponent(meta.series_id)}&start=0&end=2&limit=2`,
        { headers: { Authorization: `Bearer ${verifyToken}` } },
      )
      expect(res.ok()).toBe(true)
      const body = (await res.json()) as HourlyBody
      expect(body.field).toBe(meta.series_id)
      expect(body.instance_id).toBe(meta.instance_id)
      expect(body.variable_id).toBe(meta.variable_id)
      expect(body.unit).toBe(meta.unit)
      return body
    }

    for (const meta of [loadMeta!, gridMeta!]) {
      const body = await hourly(meta)
      expect(body.total_rows).toBe(HOURLY_ROWS)
      expect(body.values).toHaveLength(2)
    }
    const fin = result.financial_evaluation
    expect(fin.annual_operation).toHaveLength(1)

    const resultContext = await browser.newContext()
    const resultsPage = await resultContext.newPage()
    const resultSession = await createSession(resultsPage, username, password)
    await resultsPage.goto(`/projects/${pid}/results`)
    await expect(resultsPage.getByRole('tab', { name: '总览' })).toBeVisible({ timeout: 60_000 })

    // 结果摘要: 任务编号可见, 且“数据版本”解析为 GUI 上传的数据集版本。
    const summaryCard = resultsPage.locator('section.ies-result-bar').first()
    await expect(summaryCard).toBeVisible()
    await expect(summaryCard.getByText(new RegExp(`任务\\s*#${taskId}\\b`))).toBeVisible()
    await expect(summaryCard.getByText(/e2e-device-data v1/)).toBeVisible()

    // 展示字段与同一任务封存的规划变量对应。
    const planCard = resultsPage.locator('section.ies-card', { hasText: '规划解参数预览' }).first()
    await expect(planCard).toBeVisible({ timeout: 30_000 })
    const planRow = planCard.locator('.ies-table__body .ies-table__row', { hasText: 'hp_cap' })
    await expect(planRow).toBeVisible({ timeout: 10_000 })
    const planCells = planRow.locator('td')
    await expect(planCells.nth(0)).toHaveText('hp_cap')
    await expect(planCells.nth(1)).toHaveText('hp1')
    await expect(planCells.nth(2)).toHaveText('rated_heat_kw')
    const hp = result.planning_solution.params.find((item: { variable: string }) => item.variable === 'hp_cap')
    const [value, unit] = norm(await planCells.nth(3).textContent()).split(/\s+/)
    expect(Number(value)).toBe(Number(hp.value))
    expect(unit).toBe(hp.unit)

    // 封存卡: 总览可见封存评价核心，切到「财务与现金流」→ 二级「运营年度分量」核对逐行同源。
    const sealedCard = resultsPage.locator('section.ies-card').filter({
      has: resultsPage.getByRole('heading', { name: /评价现金流[（(]封存[）)]|Sealed evaluation/i }),
    })
    await expect(sealedCard).toBeVisible({ timeout: 30_000 })
    await resultsPage.getByRole('tab', { name: '财务与现金流' }).click()
    await resultsPage.locator('section.ies-card').filter({
      has: resultsPage.getByRole('heading', { name: '运营年度分量', exact: true }),
    }).getByRole('button', { name: /查看明细数据/ }).click()
    const annualTable = resultsPage.getByRole('table', { name: '运营年度分量', exact: true })
    await expect(annualTable).toBeVisible({ timeout: 30_000 })
    const rowCount = await annualTable.locator('tbody tr').count()
    const annualRows: Array<{ label: string; cols: string[] }> = []
    for (let i = 0; i < rowCount; i += 1) {
      const tds = annualTable.locator('tbody tr').nth(i).locator('td')
      const cellCount = await tds.count()
      const cols: string[] = []
      for (let c = 1; c < cellCount; c += 1) cols.push(norm(await tds.nth(c).textContent()))
      annualRows.push({
        label: norm(await tds.nth(0).textContent()),
        cols,
      })
    }
    type SealedAnnual = {
      financial_year: number
      energy_net: string
      variable_om: string
      fixed_om: string
      maintenance: string
      demand_charge: string
      net: string
    }
    expect(annualRows.map((r) => r.label)).toEqual(
      (fin.annual_operation as SealedAnnual[]).map((a, i) => `第${i + 1}年(t=${a.financial_year})`),
    )
    expect(annualRows.map((r) => r.cols)).toEqual(
      (fin.annual_operation as SealedAnnual[]).map((a) => [
        a.energy_net,
        a.variable_om,
        a.fixed_om,
        a.maintenance,
        a.demand_charge,
        a.net,
      ]),
    )

    resultSession.assertNoErrors()
    await apiCtx.close()
    await resultContext.close()
  })
})
