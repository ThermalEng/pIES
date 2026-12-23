// 0.12-F1 修正验收(非画布 GUI): 起始年与评价确认的空值门禁。
//
// 空字符串经 Number() 会静默变为 0, 前端必须先判空并给出内联错误,
// 不得提交; 后端仍为权威校验(400 TASK-REQ-015)。
// 业务动作全部走 UI; API 仅用于造数(建用户/建项目/最小模型), 与被测动作隔离。

import { test, expect } from '@playwright/test'
import type { Page, BrowserContext } from '@playwright/test'
import { createSession, uniqueName, strongPassword } from './fixtures'
import { scaffoldProject } from './financial-scaffold'
import { buildMinimalModel } from './setup/devices'
import { createEngineer, loginToken, requestJson } from './setup/api'
import { OFFICIAL_GENERATOR, seedAssembly } from './setup/assembly'

const APP_URL = process.env.E2E_APP_URL ?? 'http://web:80'

test.describe('空值门禁(非画布 GUI)', () => {
  test('新建项目起始年留空被拒绝, 填入后可创建', async ({ browser }) => {
    const username = uniqueName('es-emptygate')
    const password = strongPassword('Init')
    const projectName = uniqueName('QA 空值门禁项目')
    const apiCtx = await browser.newContext({ baseURL: APP_URL })
    await createEngineer(apiCtx.request, username, password)
    await apiCtx.close()

    const context: BrowserContext = await browser.newContext()
    const page: Page = await context.newPage()
    const session = await createSession(page, username, password)

    // 打开新建项目对话框, 只填名称, 起始年留空提交
    await page.getByRole('button', { name: /新建项目|New project/i }).first().click()
    const dialog = page.getByRole('dialog')
    await dialog.locator('#pp-create-name').fill(projectName)
    await expect(dialog.locator('#pp-create-start-year')).toHaveValue('')
    await dialog.getByRole('button', { name: /确认|Confirm|OK/i }).click()
    // 内联错误出现, 对话框保持打开, 项目未创建
    await expect(dialog.getByText('请输入公历整数起始年(如 2026)')).toBeVisible()
    await expect(dialog).toBeVisible()

    // 填入合法起始年后可创建
    await dialog.locator('#pp-create-start-year').fill('2026')
    await expect(dialog.locator('#pp-create-operation-years')).toHaveValue('')
    await dialog.getByRole('button', { name: /确认|Confirm|OK/i }).click()
    await expect(dialog.getByText(/请输入正整数运营年限/)).toBeVisible()
    await dialog.locator('#pp-create-operation-years').fill('2')
    await dialog.getByRole('button', { name: /确认|Confirm|OK/i }).click()
    await expect(page.getByText('项目创建成功')).toBeVisible({ timeout: 10_000 })
    await expect(page.getByText(projectName).first()).toBeVisible({ timeout: 10_000 })

    session.assertNoErrors()
    await context.close()
  })

  test('提交任务评价留空被拒绝, 合法提交走顶层字段', async ({ browser }) => {
    const username = uniqueName('es-emptyeval')
    const password = strongPassword('Init')
    const projectName = uniqueName('QA 评价空值项目')
    // 造数(UI 登录前): 建用户 → API 建项目 → 最小模型(设备/财务/规划声明)
    const apiCtx = await browser.newContext({ baseURL: APP_URL })
    await createEngineer(apiCtx.request, username, password)
    const userTok = await loginToken(apiCtx.request, username, password)
    const createdProj = await requestJson(apiCtx.request, 'POST', '/api/projects', {
      name: projectName,
      baseline_resolution: '1h',
      baseline_start_year: 2026,
      baseline_operation_years: 1,
      baseline_scenario_mode: 'single',
    }, userTok)
    const projectId = createdProj.project?.id ?? createdProj.id
    await buildMinimalModel(apiCtx.request, projectId, userTok)
    // 造数: 显式计算声明 + 储能/负荷设备 + 装配节 + 财务画像引用 + 规划配置
    // (与 config-revision 提交场景同源), 使提交装配闸门有冻结引用可用。
    await seedAssembly(apiCtx.request, projectId, userTok, `cn-e2e-${uniqueName('fin')}`)
    // 造数: 记录财务基准确认证据(评价年限/折现率关联本次计算), 使提交校验
    // 门禁通过; 被测动作是评价确认栏的空值门禁, 与该确认入口隔离。
    // (显式确认 UI 已暂停, 待评价输入切片恢复; 见 ValidationPage 注释)
    await requestJson(apiCtx.request, 'POST', `/api/projects/${projectId}/validation/baseline-confirm`, {
      assumptions: { evaluation_years: 1, discount_rate: 0.08 },
    }, userTok)
    await apiCtx.close()

    const context: BrowserContext = await browser.newContext()
    const page: Page = await context.newPage()
    const session = await createSession(page, username, password)
    // Invalid submissions must never enter the HTTP submit path, even when
    // an earlier async validation races with later valid form edits.
    const taskPosts: Array<{ body: Record<string, unknown> }> = []
    page.on('request', (request) => {
      if (request.method() === 'POST' && new URL(request.url()).pathname === `/api/projects/${projectId}/tasks`) {
        taskPosts.push({ body: request.postDataJSON() as Record<string, unknown> })
      }
    })

    await page.getByText(projectName).click()
    await expect(page).toHaveURL(/\/projects\/\d+\/tasks$/)
    await expect(page.getByRole('button', { name: /提交任务|Submit task/i }).first()).toBeVisible()

    // 配置: 填写全部必填字段并保存(精度由用户明确选择, 无预填默认值)
    await page.getByRole('navigation', { name: /工作台|Workspace/i }).getByText('计算配置').click()
    await expect(page).toHaveURL(/\/config$/)
    await page.locator('#calc-mode').fill('planning')
    await page.locator('#calc-catalog-generator').selectOption(OFFICIAL_GENERATOR)
    await page.locator('#calc-catalog-solver').selectOption('ies.solver.highs@1.16.1')
    await page.locator('#calc-precision').selectOption('medium')
    await page.locator('#calc-time-limit').fill('600')
    await page.locator('#calc-output-solution').check()
    await page.getByRole('button', { name: /保存计算配置|Save calculation config/i }).click()
    await expect(page.getByText(/已保存 revision v\d+|Saved revision v\d+/i).first()).toBeVisible({ timeout: 10_000 })

    // 任务中心 → 提交对话框, 评价各栏留空提交
    await page.getByRole('navigation', { name: /工作台|Workspace/i }).getByText('任务中心').click()
    await page.getByRole('button', { name: /提交任务|Submit task/i }).first().click()
    const dialog = page.getByRole('dialog')
    await expect(dialog.locator('#task-construction-period')).toHaveValue('')
    await expect(dialog.locator('#task-operation-years')).toHaveValue('1')
    await expect(dialog.locator("#task-operation-years")).not.toBeEditable()
    await expect(dialog.locator('#task-discount-rate')).toHaveValue('')
    await dialog.getByRole('button', { name: /^提交任务$|^Submit task$/i }).click()
    // 评价非法提示出现, 对话框保持打开, 未产生任务
    await expect(dialog.getByRole('alert').filter({ hasText: /0\.\.1/ }).last()).toBeVisible({ timeout: 10_000 })
    await expect(dialog).toBeVisible()
    await expect(dialog.locator('#task-construction-payments')).toContainText(/先填写合法的建设期|valid construction period/)
    await expect(dialog.locator('[id^="task-construction-payment-"]')).toHaveCount(0)
    for (const label of [/建设期\(/, /折现率/]) {
      const field = dialog.getByLabel(label)
      await expect(field).toHaveValue('')
      await expect(field).toHaveAttribute('aria-invalid', 'true')
      await expect(field).toHaveAccessibleDescription(/填写|Enter/)
    }
    expect(taskPosts).toHaveLength(0)

    // 折现率留空(0 被静默接受的回归点): 只填年限仍被拒绝
    await dialog.locator('#task-construction-period').fill('0')
    // E depends only on valid K/N, even before the remaining fields are filled.
    await expect(dialog.getByText(/E=K\+N.*[:：]\s*1$/)).toBeVisible()
    await dialog.getByRole('button', { name: /^提交任务$|^Submit task$/i }).click()
    await expect(dialog.getByRole('alert').filter({ hasText: /0\.\.1/ }).last()).toBeVisible({ timeout: 10_000 })
    expect(taskPosts).toHaveLength(0)

    // 填入合法评价后提交: 先断言发出请求的形态(本切片契约)——评价确认走顶层
    // evaluation 字段(不在 config 内), 评价年限 E=K+N 随提交明确发送,
    // 幂等键落在后端格式集内; 再断言任务创建成功并出现在列表(造数已备齐冻结引用)。
    await dialog.locator('#task-discount-rate').fill('0.08')
    await expect(dialog.locator('#task-construction-payment-0')).toHaveValue('1')
    await expect(dialog.locator('#task-construction-payment-0')).not.toBeEditable()
    // Invalid scalar and payment edits identify the field without making a task request.
    const rateField = dialog.getByLabel(/折现率/)
    await rateField.fill('1.5')
    await expect(dialog.getByText(/E=K\+N.*[:：]\s*1$/)).toBeVisible()
    await dialog.getByRole('button', { name: /^提交任务$/ }).click()
    await expect(rateField).toHaveAttribute('aria-invalid', 'true')
    await expect(rateField).toHaveAccessibleDescription(/0\.\.1/)
    await expect(rateField).toHaveValue('1.5')
    expect(taskPosts).toHaveLength(0)
    await rateField.fill('0.08')
    await dialog.locator('#task-construction-period').fill('1')
    const paymentField = dialog.locator('#task-construction-payment-0')
    await paymentField.fill('not decimal')
    await dialog.getByRole('button', { name: /^提交任务$/ }).click()
    await expect.soft(paymentField).toHaveAttribute('aria-invalid', 'true', { timeout: 2000 })
    await expect.soft(paymentField).toHaveAccessibleDescription(/小数|比例|decimal|ratio/i, { timeout: 2000 })
    await expect(paymentField).toHaveValue('not decimal')
    expect(taskPosts).toHaveLength(0)
    await paymentField.fill('0.6')
    await dialog.locator('#task-construction-payment-1').fill('0.4')
    await expect(dialog.getByText(/精确合计：1 \/ 1/)).toBeVisible()
    await dialog.locator('#task-construction-period').fill('0')
    await expect(paymentField).not.toBeEditable()
    await expect(paymentField).toHaveValue('1')
    // K=0 locks t=0. Exercise real server field feedback by sending the former
    // out-of-range t at the transport boundary only. No mocked response.
    await page.route(`**/api/projects/${projectId}/tasks`, async route => {
      const body = route.request().postDataJSON()
      expect(body.evaluation.construction_payments).toEqual([{ t: 0, ratio: 1 }])
      body.evaluation.construction_payments[0].t = 1
      await route.continue({ postData: JSON.stringify(body) })
    }, { times: 1 })
    const rejected = page.waitForResponse(r => r.request().method() === 'POST' &&
      new URL(r.url()).pathname === `/api/projects/${projectId}/tasks`)
    await dialog.getByRole('button', { name: /^提交任务$/ }).click()
    expect((await rejected).status()).toBe(400)
    await expect.soft(paymentField).toBeFocused({ timeout: 2000 })
    await expect.soft(paymentField).toHaveAttribute('aria-invalid', 'true', { timeout: 2000 })
    await expect.soft(paymentField).toHaveAccessibleDescription(/construction_payments\[0\]\.t/, { timeout: 2000 })
    await expect.soft(paymentField).toHaveAccessibleDescription(/K=0.*t=0/, { timeout: 2000 })
    await expect(paymentField).toHaveValue('1')
    await expect(dialog.getByLabel(/运营年限/)).toHaveValue('1')
    await expect(dialog.getByText('ies.diag.param.invalid', { exact: true })).toHaveCount(0)
    await dialog.locator('#task-construction-period').fill('1')
    await dialog.locator('#task-construction-period').fill('0')
    await expect(paymentField).not.toHaveAttribute('aria-invalid', 'true')
    const [submitResponse] = await Promise.all([
      page.waitForResponse(
        (res) => res.url().includes(`/api/projects/${projectId}/tasks`) && res.request().method() === 'POST',
      ),
      dialog.getByRole('button', { name: /^提交任务$|^Submit task$/i }).click(),
    ])
    const submitBody = submitResponse.request().postDataJSON() as Record<string, unknown>
    expect(taskPosts).toHaveLength(2)
    expect(taskPosts[1].body).toEqual(submitBody)
    expect(submitBody.evaluation).toEqual({
      evaluation_years: 1,
      construction_period: 0,
      operation_years: 1,
      discount_rate: 0.08,
      construction_payments: [{ t: 0, ratio: 1 }],
    })
    expect(submitBody.config).not.toHaveProperty('evaluation')
    expect(submitBody.idempotency_key ?? null).toBeNull()
    expect(submitResponse.status()).toBe(201)
    await expect(page.locator('.ies-table__row').first()).toBeVisible({ timeout: 15_000 })

    // K=1/N=1/E=2 二次提交: 付款 0.6/0.4。
    // 幂等键不得含原始 JSON(引号/空格/超长 → 后端 422), 必须合法且 201;
    // 不同评价输入签名必须与上一次不同(对话框重开换新随机段)。
    await page.getByRole('button', { name: /提交任务|Submit task/i }).first().click()
    const dialog2 = page.getByRole('dialog')
    await dialog2.locator('#task-construction-period').fill('1')
    await expect(dialog2.locator('#task-operation-years')).toHaveValue('1')
    await dialog2.locator('#task-discount-rate').fill('0.08')
    await dialog2.locator('#task-construction-payment-0').fill('0.6')
    await dialog2.locator('#task-construction-payment-1').fill('0.4')
    const [submitResponse2] = await Promise.all([
      page.waitForResponse(
        (res) => res.url().includes(`/api/projects/${projectId}/tasks`) && res.request().method() === 'POST',
      ),
      dialog2.getByRole('button', { name: /^提交任务$|^Submit task$/i }).click(),
    ])
    const submitBody2 = submitResponse2.request().postDataJSON() as Record<string, unknown>
    expect(submitBody2.evaluation).toEqual({
      evaluation_years: 2,
      construction_period: 1,
      operation_years: 1,
      discount_rate: 0.08,
      construction_payments: [{ t: 0, ratio: 0.6 }, { t: 1, ratio: 0.4 }],
    })
    expect(submitBody2.idempotency_key ?? null).toBeNull()
    expect(submitResponse2.status()).toBe(201)
    await expect(page.locator('.ies-table__row').nth(1)).toBeVisible({ timeout: 15_000 })

    // 数值写法边界('+1'/合法长小数): 接受口径与展示 E 同源, 发出的键仍
    // 合法且不超 128。展示 E 应为 2(此前正则会显示 '—' 却接受提交)。
    await page.getByRole('button', { name: /提交任务|Submit task/i }).first().click()
    const dialog3 = page.getByRole('dialog')
    await dialog3.locator('#task-construction-period').fill('+1')
    await expect(dialog3.locator('#task-operation-years')).toHaveValue('1')
    await dialog3.locator('#task-discount-rate').fill('0.08000000000000000000000001')
    await dialog3.locator('#task-construction-payment-0').fill('0.6')
    await dialog3.locator('#task-construction-payment-1').fill('0.4')
    await expect(dialog3.getByText(/评价年限 E=K\+N.*：2/)).toBeVisible({ timeout: 10_000 })
    const [submitResponse3] = await Promise.all([
      page.waitForResponse(
        (res) => res.url().includes(`/api/projects/${projectId}/tasks`) && res.request().method() === 'POST',
      ),
      dialog3.getByRole('button', { name: /^提交任务$|^Submit task$/i }).click(),
    ])
    const submitBody3 = submitResponse3.request().postDataJSON() as Record<string, unknown>
    expect(submitBody3.evaluation).toEqual({
      evaluation_years: 2,
      construction_period: 1,
      operation_years: 1,
      discount_rate: 0.08,
      construction_payments: [{ t: 0, ratio: 0.6 }, { t: 1, ratio: 0.4 }],
    })
    expect(submitBody3.idempotency_key ?? null).toBeNull()
    expect(submitResponse3.status()).toBe(201)
    await expect(page.locator('.ies-table__row').nth(2)).toBeVisible({ timeout: 15_000 })

    // 重开对话框填完全相同输入 → 未提供幂等键时直接创建独立新任务 201。
    await page.getByRole('button', { name: /提交任务|Submit task/i }).first().click()
    const dialog4 = page.getByRole('dialog')
    await dialog4.locator('#task-construction-period').fill('1')
    await expect(dialog4.locator('#task-operation-years')).toHaveValue('1')
    await dialog4.locator('#task-discount-rate').fill('0.08')
    await dialog4.locator('#task-construction-payment-0').fill('0.6')
    await dialog4.locator('#task-construction-payment-1').fill('0.4')
    const [submitResponse4] = await Promise.all([
      page.waitForResponse(
        (res) => res.url().includes(`/api/projects/${projectId}/tasks`) && res.request().method() === 'POST',
      ),
      dialog4.getByRole('button', { name: /^提交任务$|^Submit task$/i }).click(),
    ])
    const submitBody4 = submitResponse4.request().postDataJSON() as Record<string, unknown>
    expect(submitBody4.idempotency_key ?? null).toBeNull()
    expect(submitResponse4.status()).toBe(201)
    await expect(page.getByText('检测到相同任务')).toHaveCount(0)
    await expect(page.locator('.ies-table__row').nth(3)).toBeVisible({ timeout: 15_000 })

    await page.getByRole('button', { name: /提交任务|Submit task/i }).first().click()
    const dialog5 = page.getByRole('dialog')
    await dialog5.locator('#task-construction-period').fill('1')
    await expect(dialog5.locator('#task-operation-years')).toHaveValue('1')
    await dialog5.locator('#task-discount-rate').fill('0.09')
    await dialog5.locator('#task-construction-payment-0').fill('0.6')
    await dialog5.locator('#task-construction-payment-1').fill('0.4')
    const [submitResponse5] = await Promise.all([
      page.waitForResponse(
        (res) => res.url().includes(`/api/projects/${projectId}/tasks`) && res.request().method() === 'POST',
      ),
      dialog5.getByRole('button', { name: /^提交任务$|^Submit task$/i }).click(),
    ])
    expect(submitResponse5.status()).toBe(201)
    await expect(page.getByText('检测到相同任务')).toHaveCount(0)
    await expect(page.locator('.ies-table__row').nth(4)).toBeVisible({ timeout: 15_000 })

    // 预期内噪声(与 config-revision.spec 同构, 精确到本项目路径与次数):
    // 空白项目在保存前读配置(工作台落地 + 配置页挂载各一次)必为“尚未保存”
    // 404(公开契约); 其余任何 console/pageerror/失败请求仍零容忍。
    session.assertNoErrors([
      { method: 'GET', path: `/api/projects/${projectId}/config`, status: 404, times: 2 },
      { method: 'POST', path: `/api/projects/${projectId}/tasks`, status: 400, times: 1 },
    ])
    await context.close()
  })
})

test('未完成的分年付款在延长建设期和重载草稿后保留输入原文', async ({ page, request }) => {
  const user = uniqueName('es-pay-draft')
  const password = strongPassword('Init')
  await createEngineer(request, user, password)
  const token = await loginToken(request, user, password)
  const pid = await scaffoldProject(requestJson, request, token, uniqueName('pay-draft'), uniqueName('pay-fin'))
  const session = await createSession(page, user, password)
  await page.goto(`/projects/${pid}/tasks`)
  const open = page.getByRole('button', { name: /提交任务|Submit task/ }).first()
  await open.click()
  const dialog = page.getByRole('dialog')
  const period = dialog.locator('#task-construction-period')
  const row = (t: number) => dialog.locator(`#task-construction-payment-${t}`)
  await period.fill('2')
  await row(0).fill('0.10')
  await row(1).fill('0.20')
  await period.fill('3')
  await expect(row(3)).toBeVisible()
  expect.soft([await row(0).inputValue(), await row(1).inputValue()]).toEqual(['0.10', '0.20'])

  // 独立验证保存路径，即使上一步丢失输入，也用相同原文重新填入。
  await row(0).fill('0.10')
  await row(1).fill('0.20')
  const saved = page.waitForResponse(r => r.request().postData()?.includes('task.set_working_inputs') ?? false)
  await page.keyboard.press('Escape')
  expect((await saved).ok()).toBe(true)
  await page.reload()
  await open.click()
  await expect(period).toHaveValue('3')
  await expect(row(3)).toBeVisible()
  expect([await row(0).inputValue(), await row(1).inputValue()]).toEqual(['0.10', '0.20'])
  session.assertNoErrors()
})

for (const scenario of ['缩短建设期', '小数合计超出 1'] as const) {
  test(`${scenario} 时按当前可见付款行精确阻止提交`, async ({ page, request }) => {
    const user = uniqueName('es-payments')
    const password = strongPassword('Init')
    await createEngineer(request, user, password)
    const token = await loginToken(request, user, password)
    const pid = await scaffoldProject(requestJson, request, token, uniqueName('payments'), uniqueName('pay-fin'))
    const session = await createSession(page, user, password)
    await page.goto(`/projects/${pid}/tasks`)
    await page.getByRole('button', { name: /提交任务|Submit task/ }).first().click()
    const dialog = page.getByRole('dialog')
    const period = dialog.locator('#task-construction-period')
    await dialog.locator('#task-type').selectOption('optimization')
    await dialog.locator('#task-discount-rate').fill('0.08')
    await period.fill('2')
    const row = (t: number) => dialog.locator(`#task-construction-payment-${t}`)
    await row(0).fill('0.1')
    await row(1).fill('0.2')
    await row(2).fill('0.7')
    await expect(dialog.getByText('精确合计：1 / 1', { exact: true })).toBeVisible()
    if (scenario === '缩短建设期') {
      await period.fill('1')
      await expect(row(2)).toHaveCount(0)
      await expect(dialog.getByText('精确合计：0.3 / 1')).toBeVisible()
    } else {
      await row(2).fill('0.70000000000000001')
      await expect(dialog.getByText('精确合计：1.00000000000000001 / 1')).toBeVisible()
    }
    const posted: unknown[] = []
    page.on('request', req => {
      if (req.method() === 'POST' && req.url().endsWith(`/projects/${pid}/tasks`)) {
        posted.push(req.postDataJSON().evaluation)
      }
    })
    await dialog.getByRole('button', { name: /提交任务|Submit task/ }).click()
    await expect.poll(async () => posted.length > 0 || await dialog.getByRole('alert').count() > 0).toBe(true)
    expect(posted).toEqual([])
    await expect(dialog).toBeVisible()
    session.assertNoErrors()
  })
}
