// QA-E2E-01 0.12-A1 配置收口验收 + 0.12-A2 绑定验收(13.3 范围外新增聚焦场景):
//   计算配置 revision 编辑器: 空白新建无预填 / 填写保存 / 重读 /
//   409 保留表单 + 用户主动重载;
//   A2: GUI 真实保存后提交, 任务冻结所引 revision, 详情展示。
//
// 前置: 独立用户(API 造数); 测试 1 项目由 UI 创建, 并发修改由同一用户的
// 第二个标签页经 UI 保存产生(真实用户行为, 无 API 并发写); 测试 2 的
// 模型/财务/规划/装配/基准走 API 造数(场景 6 同模式), 数据绑定、配置
// 保存、任务提交、详情查看全走 UI。

import { test, expect } from '@playwright/test'
import type { APIRequestContext, Page, BrowserContext } from '@playwright/test'
import { createSession, attachTab, uniqueName, strongPassword } from './fixtures'
import { buildMinimalModel } from './setup/devices'
import { createEngineer, loginToken, requestJson } from './setup/api'
import { OFFICIAL_GENERATOR, seedAssembly } from './setup/assembly'


const SAVE_BTN = /保存计算配置|Save calculation config/i
const SAVED_OK = /已保存 revision v\d+|Saved revision v\d+/i

/** UI 创建项目并进入计算配置页, 返回项目 id(起始年必填, 无默认值, 必须显式填写)。 */
async function createProjectEnterConfig(page: Page, projectName: string): Promise<string> {
  await page.getByRole('button', { name: /新建项目|New project/i }).first().click()
  await page.getByLabel(/名称|Name/i).fill(projectName)
  await page.locator('#pp-create-start-year').fill('2026')
  await page.getByRole('button', { name: /确认|Confirm/i }).click()
  await expect(page.getByText(projectName)).toBeVisible()
  await page.getByText(projectName).click()
  await expect(page).toHaveURL(/\/projects\/\d+(\/tasks)?$/)
  await page.getByRole('navigation', { name: /工作台|Workspace/i }).getByText('计算配置').click()
  await expect(page).toHaveURL(/\/config$/)
  const m = page.url().match(/\/projects\/(\d+)\/config$/)
  if (!m) throw new Error(`未解析出项目 id: ${page.url()}`)
  return m[1]
}

/** 填写全部必填字段(精度由用户明确选择 medium)。 */
async function fillConfig(page: Page, mode: string, timeLimit: string): Promise<void> {
  await page.locator('#calc-mode').fill(mode)
  await page.locator('#calc-catalog-generator').selectOption(OFFICIAL_GENERATOR)
  await page.locator('#calc-catalog-solver').selectOption('ies.solver.highs@1.16.1')
  await page.locator('#calc-precision').selectOption('medium')
  await page.locator('#calc-time-limit').fill(timeLimit)
  await page.locator('#calc-output-solution').check()
}

test.describe('0.12-A1: 计算配置 revision 编辑器', () => {
  test('部署初值预填时间其余无预填 / 保存 / 重读 / 单所有者最后写胜出', async ({ browser }) => {
    const username = uniqueName('es-cfgrev')
    const password = strongPassword('Init')
    const apiCtx = await browser.newContext({ baseURL: process.env.E2E_APP_URL ?? 'http://web:80' })
    await createEngineer(apiCtx.request, username, password)
    await apiCtx.close()

    const context: BrowserContext = await browser.newContext()
    const page: Page = await context.newPage()
    const session = await createSession(page, username, password)
    const projectId = await createProjectEnterConfig(page, uniqueName('QA 配置收口项目'))

    // 1) 空白新建: 无已保存配置, 精度/mode 不得预填; 时间限制取统一部署配置公开初值
    await expect(page.getByText(/尚未保存|Not saved yet/i)).toBeVisible()
    await expect(page.locator('#calc-precision')).toHaveValue('')
    const defaultsResp = await page.request.get('/api/deployment/defaults')
    const defaultsBody = await defaultsResp.json()
    const expectedInitial = String(defaultsBody.calculation_defaults.time_limit_seconds)
    await expect(page.locator('#calc-time-limit')).toHaveValue(expectedInitial, { timeout: 15000 })
    await expect(page.locator('#calc-mode')).toHaveValue('')

    // 2) 填写并保存 → v1
    await fillConfig(page, 'planning', '600')
    const guidance = page.locator('[data-engineering-help="acceleration.mode"]')
    await guidance.hover()
    const popover = page.getByRole('tooltip')
    await expect(popover).toBeVisible()
    await expect(popover).toContainText(/off 保留全量互斥|off emits the full binary MILP/i)
    await expect(popover).toContainText(/工程影响与选用|Engineering Impact/i)
    await expect(popover).toContainText(/on_demand_mutex/)
    await page.keyboard.press('Escape')
    await expect(popover).toHaveCount(0)
    // 平台自有枚举参数（如求解精度）支持悬停、键盘聚焦与点击固定，无专门问号图标
    await page.mouse.move(0, 0)
    const precisionTrigger = page.locator('label[for="calc-precision"] .ies-engineering-help__trigger')
    await precisionTrigger.focus()
    await expect(page.getByRole('tooltip')).toContainText(/medium/)
    await precisionTrigger.click()
    await page.mouse.move(0, 0)
    await expect(page.getByRole('tooltip')).toContainText(/medium/)
    await page.keyboard.press('Escape')
    await expect(page.getByRole('tooltip')).toHaveCount(0)
    await expect(page.locator('#calc-slot-generator-acceleration')).toHaveCount(0)
    await expect(page.locator('#calc-slot-generator-acceleration-json')).toHaveCount(0)
    // 表单视图不重复渲染下方高级 JSON 卡片
    await expect(page.locator('#calc-generator')).toHaveCount(0)
    await expect(page.locator('#calc-options')).toHaveCount(0)
    const generatorOptions = { acceleration: { mode: 'off' } }
    await page.getByRole('link', { name: '在 JSON 中编辑' }).click()
    const inlineJson = page.locator('#calc-slot-generator-acceleration-json')
    await expect(inlineJson).toBeVisible()
    await expect(inlineJson).toBeFocused()
    await inlineJson.fill('{"mode":')
    await expect(page.locator('.ies-json-field-inline [role="alert"]')).toBeVisible()
    await page.getByRole('button', { name: SAVE_BTN }).click()
    await expect(page.getByText(SAVED_OK)).toHaveCount(0)
    await inlineJson.fill(JSON.stringify({ mode: 'on_demand_mutex' }))
    await expect(page.locator('.ies-json-field-inline [role="alert"]')).toHaveCount(0)
    // 切换至完整 YAML 文档：核对行内编辑实时同步，并在 YAML 中修改为 mode: off 切回表单同步
    await page.locator('#calc-view-yaml').click()
    const yamlEditor = page.locator('#calc-yaml')
    await expect(yamlEditor).toBeVisible()
    const yamlAfterInline = await yamlEditor.inputValue()
    expect(yamlAfterInline).toContain('mode: on_demand_mutex')
    await yamlEditor.fill(yamlAfterInline.replace('mode: on_demand_mutex', 'mode: off'))
    await page.locator('#calc-view-form').click()
    await page.getByRole('link', { name: '在 JSON 中编辑' }).click()
    expect(JSON.parse(await page.locator('#calc-slot-generator-acceleration-json').inputValue())).toEqual(generatorOptions.acceleration)
    await page.getByLabel('求解线程数', { exact: true }).fill('2')
    await page.getByRole('button', { name: SAVE_BTN }).click()
    await expect(page.getByText(SAVED_OK).first()).toBeVisible({ timeout: 10_000 })
    await expect(page.getByText(/当前 revision: v1|Current revision.*v1/i)).toBeVisible()

    // 3) 重读(刷新) → 表单与 YAML 视图均保持完整配置
    await page.reload()
    await expect(page.locator('#calc-mode')).toHaveValue('planning')
    await expect(page.locator('#calc-precision')).toHaveValue('medium')
    await expect(page.locator('#calc-time-limit')).toHaveValue('600')
    await expect(page.locator('#calc-output-solution')).toBeChecked()
    await page.locator('#calc-view-yaml').click()
    const reloadedYaml = await page.locator('#calc-yaml').inputValue()
    expect(reloadedYaml).toContain('mode: off')
    expect(reloadedYaml).toContain('threads: 2')
    expect(reloadedYaml).toContain('- solution')
    await page.locator('#calc-view-form').click()

    // 4) 第二标签页保存 v2(时间限制 600→900)
    const tabB = await context.newPage()
    attachTab(session, tabB)
    await tabB.goto(`/projects/${projectId}/config`)
    await expect(tabB.locator('#calc-mode')).toHaveValue('planning')
    await tabB.locator('#calc-time-limit').fill('900')
    await tabB.getByRole('button', { name: SAVE_BTN }).click()
    await expect(tabB.getByText(/已保存 revision v2|Saved revision v2/i).first()).toBeVisible({ timeout: 10_000 })
    await tabB.close()

    // 5) 原页修改并保存 → 单所有者最后写胜出 v3
    await page.locator('#calc-time-limit').fill('650')
    await page.getByRole('button', { name: SAVE_BTN }).click()
    await expect(page.getByText(/已保存 revision v3|Saved revision v3/i).first()).toBeVisible({ timeout: 10_000 })
    await expect(page.getByText(/当前 revision: v3|Current revision.*v3/i)).toBeVisible()

    // 6) 刷新重读 → 保留最新保存的 v3 内容
    await page.reload()
    await expect(page.locator('#calc-mode')).toHaveValue('planning')
    await expect(page.locator('#calc-time-limit')).toHaveValue('650')
    await expect(page.getByText(/当前 revision: v3|Current revision.*v3/i)).toBeVisible()

    session.assertNoErrors()
    await context.close()
  })

  test('GUI 真实保存后提交: 引用提示 + 任务创建 + 详情显示 revision', async ({ browser }) => {
    const username = uniqueName('es-cfgsub')
    const password = strongPassword('Init')
    const projectName = uniqueName('QA 提交绑定项目')
    const profileId = `cn-e2e-${uniqueName('fin')}`
    // 造数阶段(UI 登录前, 场景 6 同模式): 用户/项目/模型/财务/规划/
    // 装配声明/基准确认走 API, 之后 UI 登录自然顶掉 API 会话。
    // 数据绑定、配置保存、提交对话框全走 UI。
    const apiCtx = await browser.newContext({ baseURL: process.env.E2E_APP_URL ?? 'http://web:80' })
    await createEngineer(apiCtx.request, username, password)
    const setupToken = await loginToken(apiCtx.request, username, password)
    const createdProj = await requestJson(apiCtx.request, 'POST', '/api/projects', {
      name: projectName,
      baseline_resolution: '1h',
      baseline_start_year: 2026,
      baseline_scenario_mode: 'single',
    }, setupToken)
    const projectId = createdProj.project?.id ?? createdProj.id
    await buildMinimalModel(apiCtx.request, projectId, setupToken)
    await seedAssembly(apiCtx.request, projectId, setupToken, profileId)
    await requestJson(apiCtx.request, 'POST', `/api/projects/${projectId}/validation/baseline-confirm`, {
      assumptions: { period_years: 20, discount_rate: 0.08, currency: 'CNY' },
    }, setupToken)
    await apiCtx.close()

    const context: BrowserContext = await browser.newContext()
    const page: Page = await context.newPage()
    const session = await createSession(page, username, password)

    // 打开项目(已由 API 造数)
    await page.getByText(projectName).click()
    await expect(page).toHaveURL(/\/projects\/\d+(\/tasks)?$/)

    // 数据: 内置样例生成(场景 4 同流程; 设备常量需求已就绪, 无需手工绑定到项目)
    await page.getByRole('navigation', { name: /工作台|Workspace/i }).getByText('数据管理').click()
    await expect(page).toHaveURL(/\/data$/)
    await page.getByRole('button', { name: /内置样例数据|Built-in sample data/i }).click()
    await page.getByRole('button', { name: /生成并上传|Generate & upload/i }).click()
    await expect(page.getByText(/已通过校验|Validation passed|Good quality/i).first()).toBeVisible({ timeout: 30_000 })
    await page.getByRole('button', { name: /^确定$|^OK$/i }).click()
    await expect(page.getByText(/样例|sample/i).first()).toBeVisible({ timeout: 10_000 })

    // 配置: GUI 真实填写保存 → v1
    await page.getByRole('navigation', { name: /工作台|Workspace/i }).getByText('计算配置').click()
    await expect(page).toHaveURL(/\/config$/)
    await fillConfig(page, 'planning', '600')
    await page.getByRole('button', { name: SAVE_BTN }).click()
    await expect(page.getByText(SAVED_OK).first()).toBeVisible({ timeout: 10_000 })

    // 任务中心 → 提交对话框展示所引用的 revision, 提交可用
    await page.getByRole('navigation', { name: /工作台|Workspace/i }).getByText('任务中心').click()
    await expect(page).toHaveURL(/\/tasks$/)
    await page.getByRole('button', { name: /提交任务|Submit task/i }).first().click()
    const dialog = page.getByRole('dialog')
    await expect(dialog.getByText(/本次提交将引用已保存配置 revision v1/i)).toBeVisible()
    await dialog.locator('#task-construction-period').fill('0')
    await dialog.locator('#task-operation-years').fill('1')
    await dialog.locator('#task-discount-rate').fill('0.08')
    await dialog.locator('#task-construction-payments').fill('[{"t": 0, "ratio": 1}]')
    const submitBtn = dialog.getByRole('button', { name: /^提交任务$|^Submit task$/i })
    await expect(submitBtn).toBeEnabled()
    await submitBtn.click()
    // 任务出现在列表, 打开详情展示冻结的 revision(任务排队等待执行, 不声称已计算)
    const taskTable = page.getByRole('table')
    const firstBodyRow = taskTable.getByRole('row').nth(1)
    await expect(firstBodyRow).toBeVisible({ timeout: 15_000 })
    await firstBodyRow.click()
    await expect(page.getByRole('heading', { name: /任务详情|Task detail/ })).toBeVisible({ timeout: 10_000 })
    await expect(page.getByText(/配置 revision v1/i).first()).toBeVisible({ timeout: 10_000 })

    // 预期内噪声: 空白项目在保存前读配置(工作台落地 + 配置页挂载各一次)
    // 必为“尚未保存”404(公开契约); 精确到本项目路径与确切次数, 其余
    // 任何 console/pageerror/失败请求仍零容忍。
    session.assertNoErrors([
      { method: 'GET', path: `/api/projects/${projectId}/config`, status: 404, times: 2 },
    ])
    await context.close()
  })
})

test.describe('PR #26: 生成器静态能力在保存边界反馈', () => {
  test('不兼容模式/精度/solver/outputs 可定位，保留编辑，修正后保存', async ({ browser }) => {
    const username = uniqueName('es-config-caps')
    const password = strongPassword('Init')
    const setup = await browser.newContext({ baseURL: process.env.E2E_APP_URL ?? 'http://web:80' })
    await createEngineer(setup.request, username, password)
    await setup.close()

    const context = await browser.newContext()
    const page = await context.newPage()
    const session = await createSession(page, username, password)
    const projectId = await createProjectEnterConfig(page, uniqueName('QA 能力反馈项目'))
    await fillConfig(page, 'planning', '600')

    await page.locator('#calc-precision').selectOption('high')
    await page.getByRole('button', { name: SAVE_BTN }).click()
    await expect(page.getByText(/不支持精度|does not support precision/i).first()).toBeVisible()
    await expect(page.locator('#calc-precision')).toHaveValue('high')
    await expect(page.getByText(/尚未保存|Not saved yet/i)).toBeVisible()

    await page.locator('#calc-precision').selectOption('medium')
    await page.locator('#calc-mode').fill('unsupported_mode')
    await page.getByRole('button', { name: SAVE_BTN }).click()
    await expect(page.getByText(/不支持模式|does not support mode/i).first()).toBeVisible()
    await expect(page.locator('#calc-mode')).toHaveValue('unsupported_mode')

    await page.locator('#calc-mode').fill('planning')
    // 切换至完整 YAML 文档编辑未注册求解器与非法输出项：422 保留 YAML 原文并可修正保存
    await page.locator('#calc-view-yaml').click()
    const yamlBox = page.locator('#calc-yaml')
    const baseYaml = await yamlBox.inputValue()
    const badSolverYaml = baseYaml.replace('ies.solver.highs@1.16.1', 'test.solver.unknown@1.0.0')
    await yamlBox.fill(badSolverYaml)
    await page.getByRole('button', { name: SAVE_BTN }).click()
    await expect(page.getByText(/不支持求解器|does not support solver/i).first()).toBeVisible()
    await expect(yamlBox).toHaveValue(badSolverYaml)

    const badOutputsYaml = baseYaml.replace('- solution', '- solution\n  - unknown')
    await yamlBox.fill(badOutputsYaml)
    await page.getByRole('button', { name: SAVE_BTN }).click()
    await expect(page.getByText(/不支持输出|does not support outputs/i).first()).toBeVisible()
    await expect(yamlBox).toHaveValue(badOutputsYaml)

    await yamlBox.fill(baseYaml)
    await page.getByRole('button', { name: SAVE_BTN }).click()
    await expect(page.getByText(SAVED_OK).first()).toBeVisible()
    await expect(page.getByText(/当前 revision: v1|Current revision.*v1/i)).toBeVisible()

    session.assertNoErrors([
      { method: 'GET', path: `/api/projects/${projectId}/config`, status: 404, times: 2 },
      { method: 'PUT', path: `/api/projects/${projectId}/config`, status: 422, times: 4 },
    ])
    await context.close()
  })
})

test.describe('0.12-B: 部署公开初值装配时序', () => {
  test('部署初值不可用时明确报错而非静默空白', async ({ browser }) => {
    const username = uniqueName('es-cfgdep-fail')
    const password = strongPassword('Init')
    const apiCtx = await browser.newContext({ baseURL: process.env.E2E_APP_URL ?? 'http://web:80' })
    await createEngineer(apiCtx.request, username, password)
    await apiCtx.close()

    const context: BrowserContext = await browser.newContext()
    const page: Page = await context.newPage()
    const session = await createSession(page, username, password)
    await page.route('**/api/deployment/defaults', (route) =>
      route.fulfill({ status: 500, contentType: 'application/json', body: '{"error":"boom"}' }),
    )
    const projectId = await createProjectEnterConfig(page, uniqueName('QA 部署初值失败项目'))

    // 失败可见: 错误横幅出现, 时间栏保持未填入的空白(非正常初值)
    await expect(page.getByText(/页面加载失败|Load failed/i)).toBeVisible({ timeout: 15000 })
    await expect(page.locator('#calc-time-limit')).toHaveCount(0)

    session.assertNoErrors([
      { method: 'GET', path: `/api/projects/${projectId}/config`, status: 404, times: 2 },
      { method: 'GET', path: '/api/deployment/defaults', status: 500, times: 1 },
    ])
    await context.close()
  })

  test('迟到部署初值原子填入且不覆盖用户编辑', async ({ browser }) => {
    const username = uniqueName('es-cfgdep-late')
    const password = strongPassword('Init')
    const apiCtx = await browser.newContext({ baseURL: process.env.E2E_APP_URL ?? 'http://web:80' })
    await createEngineer(apiCtx.request, username, password)
    await apiCtx.close()

    const context: BrowserContext = await browser.newContext()
    const page: Page = await context.newPage()
    const session = await createSession(page, username, password)
    // 部署初值延迟 1.5s 到达(使用非常值, 不硬编码生产初值)
    await page.route('**/api/deployment/defaults', async (route) => {
      await new Promise((resolve) => setTimeout(resolve, 1500))
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({ calculation_defaults: { time_limit_seconds: 77777 } }),
      })
    })
    const projectId = await createProjectEnterConfig(page, uniqueName('QA 部署初值迟到项目'))

    // 同一次 load 原子填入延迟到达的初值
    await expect(page.locator('#calc-time-limit')).toHaveValue('77777', { timeout: 15000 })
    // 用户编辑后不再有写入: 等待超过原延迟后编辑值保持
    await page.locator('#calc-time-limit').fill('123')
    await page.waitForTimeout(2500)
    await expect(page.locator('#calc-time-limit')).toHaveValue('123')

    session.assertNoErrors([
      { method: 'GET', path: `/api/projects/${projectId}/config`, status: 404, times: 2 },
    ])
    await context.close()
  })
})
