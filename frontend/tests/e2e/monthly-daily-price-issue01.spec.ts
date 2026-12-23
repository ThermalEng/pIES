/** ISSUE-01 (1.8.0) real browser: upload daily price series, configure 12-month
 * monthly_daily pricing directly on grid1.electricity_import in /model sidebar,
 * reload and verify the saved bindings, then submit and read the completed task;
 * also verify YAML/JSON draft error tolerance in /finance without clobbering raw text.
 */
import { test, expect } from '@playwright/test'
import { createSession, uniqueName, strongPassword } from './fixtures'
import { createEngineer, loginToken, requestJson } from './setup/api'
import { APP_URL as APP } from './fixtures/env'
import { financeProfile } from './setup/finance'
import { scaffoldProject } from './financial-scaffold'

function dayCsv(price: string): Buffer {
  return Buffer.from([
    '# schema: ies.price-series',
    '# schema_version: 1.0.0',
    '# resolution: 1h',
    '# unit: CNY/kWh',
    'step,price',
    ...Array.from({ length: 24 }, (_, i) => `${i},${price}`),
    '',
  ].join('\n'), 'utf8')
}

test.describe('ISSUE-01 (1.8.0) 设备端口分月典型日价格与任务冻结', () => {
  test.setTimeout(900_000)

  test('设备侧栏配置完整12月曲线、一键填充、保存回读及真实求解', async ({ browser }) => {
    const username = uniqueName('issue01-user')
    const password = strongPassword('Init')
    const projectName = uniqueName('ISSUE-01 月份价格')
    const profileId = uniqueName('issue01-profile')
    const api = await browser.newContext({ baseURL: APP })
    await createEngineer(api.request, username, password)
    const token = await loginToken(api.request, username, password)
    const pid = await scaffoldProject(requestJson, api.request, token, projectName, profileId)
    const ds = await requestJson(api.request, 'POST', `/api/projects/${pid}/datasets`, {
      name: 'synthetic-daily-prices',
    }, token)
    const dsId: number = ds.dataset?.id ?? ds.id

    async function upload(price: string, filename: string): Promise<string> {
      const response = await api.request.post(
        `${APP}/api/projects/${pid}/datasets/${dsId}/versions`, {
          headers: { Authorization: `Bearer ${token}` },
          multipart: {
            file: { name: filename, mimeType: 'text/csv', buffer: dayCsv(price) },
            resolution: '1h',
          },
        },
      )
      expect(response.status(), await response.text()).toBe(201)
      const body = await response.json()
      const oid: string = body.quality_report?.price_object_id
      expect(typeof oid).toBe('string')
      expect(oid.length).toBeGreaterThan(0)
      return oid
    }
    const janRef = await upload('0.2', 'jan.price.csv')
    const febRef = await upload('0.7', 'feb.price.csv')
    const restRef = await upload('0.3', 'other.price.csv')

    const context = await browser.newContext()
    const page = await context.newPage()
    const session = await createSession(page, username, password)

    await page.goto(`${APP}/projects/${pid}/model`)
    await page.getByText('grid1', { exact: true }).first().click()
    await page.locator('#mp-device-sidebar-tab-economics').click()
    const kind = page.locator('#mp-tariff-kind-electricity_import')
    await expect(kind).toBeVisible({ timeout: 30_000 })
    // 验证 time_series 下拉可直接选择已上传价格序列且无手填 hex 框
    await kind.selectOption('time_series')
    await expect(page.locator('#mp-tariff-ts-pick-electricity_import')).toBeVisible()
    await expect(page.locator('#mp-tariff-ts-ref-electricity_import')).toHaveCount(0)
    await page.locator('#mp-tariff-ts-pick-electricity_import').selectOption(janRef)
    await expect(page.locator('#mp-tariff-ts-pick-electricity_import')).toHaveValue(janRef)

    await kind.selectOption('monthly_daily')

    // 一键填充 1-12 月为 restRef，再单独覆盖 1 月与 2 月
    const applyAll = page.locator('#mp-tariff-md-all-electricity_import')
    await expect(applyAll).toBeVisible({ timeout: 15_000 })
    await applyAll.selectOption(restRef)
    await page.locator('details summary').filter({ hasText: /逐月配置|Per-month curves/ }).click()
    await page.locator('#mp-tariff-md-m1-electricity_import').selectOption(janRef)
    await page.locator('#mp-tariff-md-m2-electricity_import').selectOption(febRef)

    const goodSave = page.waitForResponse((r) =>
      r.url().includes(`/projects/${pid}/draft`) && r.request().method() === 'PUT')
    await page.locator('#mp-econ-save').click()
    expect((await goodSave).status()).toBe(200)
    await expect(page.getByText(/经济参数已保存|Economics saved/)).toBeVisible({ timeout: 15_000 })

    // 刷新回读确认 12 个月完整持久化
    await page.reload()
    await page.getByText('grid1', { exact: true }).first().click()
    await page.locator('#mp-device-sidebar-tab-economics').click()
    await expect(page.locator('#mp-tariff-kind-electricity_import')).toHaveValue('monthly_daily')
    await page.locator('details summary').filter({ hasText: /逐月配置|Per-month curves/ }).click()
    await expect(page.locator('#mp-tariff-md-m1-electricity_import')).toHaveValue(janRef)
    await expect(page.locator('#mp-tariff-md-m2-electricity_import')).toHaveValue(febRef)
    for (let m = 3; m <= 12; m++) {
      await expect(page.locator(`#mp-tariff-md-m${m}-electricity_import`)).toHaveValue(restRef)
    }

    const draft = await requestJson(page.request, 'GET', `/api/projects/${pid}`)
    const grid = draft.draft.content.model.devices.find((device: { name: string }) => device.name === 'grid1')
    const pricing = grid.economics.energy_tariffs.electricity_import.pricing
    expect(pricing.kind).toBe('monthly_daily')
    expect(Object.fromEntries(Object.entries(pricing.months).map(
      ([month, series]) => [month, (series as { ref: string }).ref],
    ))).toEqual({
      '1': janRef, '2': febRef, '3': restRef, '4': restRef, '5': restRef, '6': restRef,
      '7': restRef, '8': restRef, '9': restRef, '10': restRef, '11': restRef, '12': restRef,
    })
    const { version } = await requestJson(page.request, 'POST', `/api/projects/${pid}/versions`, {
      name: 'ISSUE-01 月份价格冻结',
      reason: 'snapshot_freeze',
      expected_revision: draft.draft.revision,
    })
    const check = await requestJson(page.request, 'POST', `/api/projects/${pid}/validation/run`, {})
    expect((check.report?.diagnostics ?? []).filter((d: { blocking: boolean }) => d.blocking)).toEqual([])

    // 真实提交与 Worker 求解（K=0, N=1, 2025 平年）
    await page.goto(`${APP}/projects/${pid}/tasks`)
    await page.getByRole('button', { name: /提交任务|Submit task/i }).first().click()
    await page.locator('#task-type').selectOption('optimization')
    await page.locator('#task-construction-period').fill('0')
    await expect(page.locator('#task-operation-years')).toHaveValue('1')
    await page.locator('#task-discount-rate').fill('0.08')
    await expect(page.locator('#task-construction-payment-0')).toHaveValue('1')
    await expect(page.locator('#task-construction-payment-0')).not.toBeEditable()
    await page.getByRole('button', { name: /提交任务|Submit task/i }).last().click()
    await page.locator('.ies-table__row').first().click({ timeout: 30_000 })
    const badge = page.locator('.ies-task-detail .ies-badge__label').first()
    await expect(async () => {
      expect(await badge.textContent()).toMatch(/已完成|Completed/i)
    }).toPass({ timeout: 240_000, intervals: [10_000] })

    const listing = await requestJson(page.request, 'GET', `/api/projects/${pid}/tasks?limit=10`)
    const taskId: number = listing.items[0].id
    const { inputs } = await requestJson(page.request, 'GET', `/api/projects/${pid}/tasks/${taskId}/inputs`)
    expect(inputs.snapshot.project_version_id).toBe(version.id)
    const result = await requestJson(page.request, 'GET', `/api/projects/${pid}/tasks/${taskId}/result`)
    const fin = result.result.financial_evaluation
    expect(fin.status).toBe('evaluated')
    expect(fin.annual_operation).toMatchObject([{ financial_year: 1 }])
    session.assertNoErrors()
    await context.close()
    await api.close()
  })

  test('财务页手工编辑非法 YAML/JSON 不崩溃：保留原文、提示并修复后正常登记与保存覆盖', async ({ browser }) => {
    const username = uniqueName('issue01-partial')
    const password = strongPassword('Init')
    const profileId = uniqueName('issue01-bound')
    const projectName = uniqueName('ISSUE-01 草稿容错')
    const api = await browser.newContext({ baseURL: APP })
    await createEngineer(api.request, username, password)
    const token = await loginToken(api.request, username, password)
    const pid = await scaffoldProject(requestJson, api.request, token, projectName, profileId)

    const context = await browser.newContext()
    const page = await context.newPage()
    const session = await createSession(page, username, password)
    await page.goto(`${APP}/projects/${pid}/finance`)

    const profileDoc = page.locator('#finance-profile-doc')
    const brokenProfile = 'schema: ies.finance-profile\ntax_categories: [unclosed'
    await profileDoc.fill(brokenProfile)
    await page.getByRole('button', { name: /^登记$|^Register$/ }).click()
    await expect(page.getByRole('alert').first()).toBeVisible()
    await expect(profileDoc).toHaveValue(brokenProfile)
    await expect(page.locator('#finance-overrides-doc')).toBeVisible()

    // 修复后以粘贴 JSON 兼容形态登记合法 1.8.0 画像
    const newProfileId = uniqueName('issue01-repaired-profile')
    await profileDoc.fill(JSON.stringify(financeProfile(newProfileId), null, 2))
    await page.getByRole('button', { name: /^登记$|^Register$/ }).click()
    await expect(page.getByText(/登记成功|Registered and added/i)).toBeVisible()

    // Overrides 输入非法文本不崩溃且保留原文，修复后成功保存
    const overridesDoc = page.locator('#finance-overrides-doc')
    const brokenOverrides = 'profile_ref: [broken'
    await overridesDoc.fill(brokenOverrides)
    await page.getByRole('button', { name: /保存覆盖|Save overrides/i }).click()
    await expect(page.getByRole('alert').first()).toBeVisible()
    await expect(overridesDoc).toHaveValue(brokenOverrides)

    const validOverridesYaml = [
      'schema: ies.finance-overrides',
      'schema_version: "1.0.0"',
      'profile_ref:',
      `  id: ${profileId}`,
      'income_tax:',
      '  rate:',
      '    value: "0.15"',
      '    unit: "1"',
    ].join('\n')
    await overridesDoc.fill(validOverridesYaml)
    const put = page.waitForResponse((r) =>
      r.url().includes(`/projects/${pid}/finance-overrides`) && r.request().method() === 'PUT')
    await page.getByRole('button', { name: /保存覆盖|Save overrides/i }).click()
    expect((await put).status()).toBe(200)
    await page.reload()
    await expect(page.locator('#finance-overrides-doc')).toHaveValue(/0\.15/)

    // 建模页设备经济参数：
    // 1) 未保存输入在切换 EN/中文界面语言后仍保留原文与 dirty 可保存态；
    // 2) 省略 max_capacity_charge.tax_category（契约允许继承端口科目）的合法 YAML 可正常切回表单；
    // 3) 合法 YAML 语法但结构未完成时切回表单不崩溃、保留原文并给出提示。
    await page.goto(`${APP}/projects/${pid}/model`)
    await page.getByText('grid1', { exact: true }).first().click()
    await page.locator('#mp-device-sidebar-tab-economics').click()
    const priceInput = page.locator('#mp-tariff-const-val-electricity_import')
    await expect(priceInput).toBeVisible()
    await priceInput.fill('0.88')
    await expect(page.locator('#mp-econ-save')).toBeEnabled()
    await page.getByRole('button', { name: '语言', exact: true }).click()
    await expect(priceInput).toHaveValue('0.88')
    await expect(page.locator('#mp-econ-save')).toBeEnabled()
    await page.getByRole('button', { name: 'Language', exact: true }).click()
    await expect(priceInput).toHaveValue('0.88')

    await page.getByTestId('mp-econ-mode-yaml').click()
    const omittedMccCatYaml = [
      'energy_tariffs:',
      '  electricity_import:',
      '    direction: purchase',
      '    tax_category: op_elec',
      '    pricing:',
      '      kind: constant',
      '      value: { value: "0.7", unit: CNY/kWh }',
      '    max_capacity_charge:',
      '      rate: { value: "30", unit: CNY/kW }',
    ].join('\n')
    await page.locator('#mp-econ-yaml').fill(omittedMccCatYaml)
    await page.getByTestId('mp-econ-mode-form').click()
    await expect(page.locator('#mp-tariff-mcc-rate-electricity_import')).toHaveValue('30')
    await expect(page.locator('#mp-tariff-mcc-cat-electricity_import')).toHaveCount(0)
    await expect(page.getByText(/默认自动继承上方端口财税科目|inherit.*port/i)).toBeVisible()

    await page.getByTestId('mp-econ-mode-yaml').click()
    await page.locator('#mp-econ-yaml').fill(omittedMccCatYaml + '\n      tax_category: op_maint')
    await page.getByTestId('mp-econ-mode-form').click()
    await expect(page.getByText(/独立财税科目.*op_maint/)).toBeVisible()
    await page.locator('#mp-tariff-mcc-rate-electricity_import').fill('31')
    await page.getByTestId('mp-econ-mode-yaml').click()
    await expect(page.locator('#mp-econ-yaml')).toHaveValue(/max_capacity_charge:[\s\S]*tax_category: op_maint/)
    const incompleteYaml = 'energy_tariffs:\n  electricity_import:\n    direction: purchase\n'
    await page.locator('#mp-econ-yaml').fill(incompleteYaml)
    await page.getByTestId('mp-econ-mode-form').click()
    await expect(page.getByTestId('mp-device-economics').getByRole('alert')).toBeVisible()
    await expect(page.locator('#mp-econ-yaml')).toBeVisible()
    await expect(page.locator('#mp-econ-yaml')).toHaveValue(incompleteYaml)

    // 4) 非法结构 YAML（如 construction: 1000）不得被误判为空配置并静默清空为 null
    await page.getByText('hp1', { exact: true }).first().click()
    await page.getByTestId('mp-econ-mode-yaml').click()
    await page.locator('#mp-econ-yaml').fill('construction: 1000\n')
    const badPut = page.waitForResponse((r) =>
      r.url().includes(`/projects/${pid}/draft`) && r.request().method() === 'PUT')
    await page.locator('#mp-econ-save').click()
    const badResp = await badPut
    const sentPayload = JSON.parse(badResp.request().postData() ?? '{}')
    const hpCmd = (sentPayload.commands ?? []).find((c: { type?: string }) => c.type === 'model.upsert_device')
    expect(hpCmd?.payload?.economics).toEqual({ construction: 1000 })

    session.assertNoErrors([
      { method: 'GET', path: `/api/projects/${pid}/finance-overrides`, status: 404 },
    ])
    await context.close()
    await api.close()
  })
})
