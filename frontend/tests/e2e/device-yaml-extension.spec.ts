// 外部设备制品经公开安装 API 进入成员设备目录。
//
// 被测动作(真实 GUI, 不可替代): 设备选择器 → 画布拖放 → 侧栏参数 →
// 连线 → 服务端草稿。项目/画像/装配/冻结/配置复用公开 API 脚手架
// (financial-scaffold, 与 0.14 财务验收同模式); 不注入页面状态、不
// mock 求解、不预写结果。非法 YAML/重复 ID 的拒收由定向 Docker 公开
// 初始化验证承担(见 docs/reviews 证据), 不在本用例重建整套 GUI 栈。
//
import fs from 'node:fs'
import path from 'node:path'
import { test, expect } from '@playwright/test'
import type { BrowserContext, Page } from '@playwright/test'
import { createSession, uniqueName, strongPassword } from './fixtures'
import { adminToken, createEngineer, loginToken, requestJson } from './setup/api'
import { APP_URL as APP } from './fixtures/env'
import { scaffoldProject } from './financial-scaffold'

const EXT_DEVICE_TYPE = 'acme.device.constant_load'
const EXT_DEVICE_LABEL = '恒定电负荷'
const EXT_DEVICE_NAME = 'extload1'
const EXT_DEMAND_KW = 40

/** 确认 → 提交(K=1/N=2/付款 0.6+0.4/无维护), 业务步骤经 UI。 */
async function submitEvaluationViaUI(page: Page): Promise<void> {
  await page.getByRole('navigation', { name: /工作台|Workspace/i }).getByText('任务中心').click({ timeout: 30_000 })
  await page.getByRole('button', { name: /提交任务|Submit task/i }).first().click({ timeout: 30_000 })
  await page.locator('#task-type').selectOption('optimization')
  await page.locator('#task-construction-period').fill('1')
  await expect(page.locator('#task-operation-years')).toHaveValue('2')
  await page.locator('#task-discount-rate').fill('0.08')
  await page.locator('#task-construction-payment-0').fill('0.6')
  await page.locator('#task-construction-payment-1').fill('0.4')
  const submitBtn = page.getByRole('button', { name: /提交任务|Submit task/i }).last()
  await expect(submitBtn).toBeEnabled({ timeout: 10_000 })
  await submitBtn.click({ timeout: 30_000 })
  await expect(page.locator('.ies-table__row').first()).toBeVisible({ timeout: 15_000 })
}

/** 完成(真实 Worker 求解, 轮询详情状态)。 */
async function waitCompleted(page: Page): Promise<void> {
  await page.locator('.ies-table__row').first().click({ timeout: 30_000 })
  await expect(page.locator('.ies-task-detail')).toBeVisible({ timeout: 10_000 })
  const detailBadge = page.locator('.ies-task-detail .ies-badge__label').first()
  await expect(async () => {
    const text = (await detailBadge.textContent()) ?? ''
    expect(text).toMatch(/已完成|Completed/i)
  }).toPass({ timeout: 240_000, intervals: [10_000] })
}

/** 详情 → 结果页。 */
async function openResults(page: Page): Promise<void> {
  const viewResults = page.getByRole('link', { name: /查看结果|View results/i })
  await expect(viewResults).toBeVisible({ timeout: 10_000 })
  await viewResults.click({ timeout: 30_000 })
  await expect(page).toHaveURL(/\/results/)
}

test.describe('外部设备 YAML 制品', () => {
  // 全期 17520 h 真实求解超过默认 90s 用例超时, 本文件单独放宽。
  test.setTimeout(900_000)
  test('选择器→拖放/参数/连线→装配→真实求解→结果', async ({ browser }) => {
    const username = uniqueName('es-extdev')
    const password = strongPassword('Init')
    const projectName = uniqueName('外部设备项目')
    const profileId = `ext-dev-${Date.now()}`
    const apiCtx = await browser.newContext({ baseURL: APP })
    await createEngineer(apiCtx.request, username, password)
    const token = await loginToken(apiCtx.request, username, password)
    const admin = await adminToken(apiCtx.request)
    const yamlText = fs.readFileSync(path.resolve('device-catalog-external/constant_load.yaml'), 'utf8')
    const importRes = await apiCtx.request.post(`${APP}/api/ecosystem/device-models/import-package`, {
      headers: { Authorization: `Bearer ${admin}` },
      multipart: {
        file: {
          name: 'constant_load.device.yaml',
          mimeType: 'application/x-yaml',
          buffer: Buffer.from(yamlText, 'utf-8'),
        },
        revision: '1',
        source_origin: 'offline_import',
      },
    })
    expect(importRes.ok()).toBeTruthy()
    const artifact = await importRes.json()
    expect(artifact.stable_id).toBe(EXT_DEVICE_TYPE)
    await requestJson(apiCtx.request, 'POST', `/api/ecosystem/artifacts/${artifact.id}/install`, undefined, token)
    // 其余配置复用公开 API 脚手架(无内置电负荷, 由外部设备承担该角色)。
    const pid = await scaffoldProject(requestJson, apiCtx.request, token, projectName, profileId, {
      operationYears: 2,
      includeElectricLoad: false,
      outputs: ['solution', 'metrics'],
    })

    const context: BrowserContext = await browser.newContext()
    const page: Page = await context.newPage()
    const session = await createSession(page, username, password)
    await page.getByText(projectName).click({ timeout: 30_000 })
    await expect(page).toHaveURL(new RegExp(`/projects/${pid}(?:/|$)`))

    await page.getByRole('navigation', { name: /工作台|Workspace/i }).getByText('系统建模').click()
    await expect(page).toHaveURL(/\/model$/)

    const draftPut = () =>
      page.waitForResponse(
        (res) =>
          res.request().method() === 'PUT' &&
          new URL(res.url()).pathname === `/api/projects/${pid}/draft` &&
          res.status() === 200,
        { timeout: 30_000 },
      )

    const canvas = page.locator('.mp-canvas-wrap')
    const palette = page.locator('.mp-palette')
    await expect(palette).toBeVisible({ timeout: 30_000 })

    // 选择器: 外部 YAML 为 specialized 分层，先从「+ 从设备库挑选更多…」设常驻选框，再从设备原型选框拖放。
    await page.getByTestId('mp-browse-library').click()
    const drawerDialog = page.getByRole('dialog')
    const drawerItem = drawerDialog.getByTestId(`drawer-proto-${EXT_DEVICE_TYPE}`)
    await expect(drawerItem).toBeVisible({ timeout: 15_000 })
    const prefResp = page.waitForResponse(
      (res) => res.request().method() === 'PATCH' && res.url().includes('/preferences') && res.status() === 200,
    )
    await drawerItem.getByRole('button', { name: /常驻选框|In palette/i }).click()
    await prefResp
    await drawerDialog.getByRole('button', { name: /关闭|Close/i }).click()
    await expect(drawerDialog).toBeHidden()

    const extItem = palette.locator(`[aria-label*="${EXT_DEVICE_LABEL}"]`).first()
    await extItem.scrollIntoViewIfNeeded()
    await expect(extItem).toBeVisible({ timeout: 15_000 })

    // 拖放 → 画布出现新设备节点(默认名 = 本地化名 + 序号)。
    const itemBox = await extItem.boundingBox()
    const canvasBox = await canvas.boundingBox()
    expect(itemBox && canvasBox).toBeTruthy()
    await page.mouse.move(itemBox!.x + itemBox!.width / 2, itemBox!.y + itemBox!.height / 2)
    await page.mouse.down()
    await page.mouse.move(
      canvasBox!.x + canvasBox!.width * 0.3,
      canvasBox!.y + canvasBox!.height * 0.72,
      { steps: 8 },
    )
    await page.mouse.up()
    const extNode = page.locator('.react-flow__node', { hasText: EXT_DEVICE_LABEL }).first()
    await expect(extNode).toBeVisible({ timeout: 15_000 })
    await expect(page.locator('.mp-save-state--saved, .wb-autosave--saved').first()).toBeVisible({ timeout: 15_000 })
    await page.waitForTimeout(500)

    // 端口(来自 YAML descriptor): 仅 electricity_in(in) 一个左句柄, 零右句柄。
    await expect(extNode.locator('.mp-handle')).toHaveCount(1)
    await expect(extNode.locator('.react-flow__handle-left.mp-handle--electricity')).toHaveCount(1)
    await expect(extNode.locator('.react-flow__handle-right')).toHaveCount(0)

    // 参数: 侧栏按注册表 schema 渲染 rated_demand_kw; 改名 + 设定真实负荷 40 kW。
    await extNode.click()
    const nameInput = page.locator('#mp-device-name')
    await expect(nameInput).toBeVisible({ timeout: 10_000 })
    const renameSave = draftPut()
    await nameInput.fill(EXT_DEVICE_NAME)
    await nameInput.press('Tab')
    await renameSave
    const extNodeNamed = page.locator('.react-flow__node', { hasText: EXT_DEVICE_NAME }).first()
    await expect(extNodeNamed).toBeVisible({ timeout: 15_000 })

    const demandInput = page.locator('input[aria-label="rated_demand_kw (kW)"]')
    await expect(demandInput).toBeVisible({ timeout: 10_000 })
    const paramSave = draftPut()
    await demandInput.fill(String(EXT_DEMAND_KW))
    await demandInput.press('Tab')
    await paramSave
    // 关闭参数侧栏(画布恢复全宽), 再连线, 避免面板占位影响命中。
    await page.locator('.mp-sidebar').getByRole('button', { name: /关闭|Close/i }).click()
    await expect(page.locator('.mp-sidebar')).toHaveCount(0)

    // 连线: 电网 electricity_import(out) → 外部设备 electricity_in(in), 真实鼠标拖拽。
    const gridNode = page.locator('.react-flow__node', { hasText: 'grid1' }).first()
    const gridOut = gridNode.locator('.mp-handle--electricity').last()
    const extIn = extNodeNamed.locator('.mp-handle--electricity').first()
    await expect(gridOut).toBeVisible({ timeout: 10_000 })
    await expect(extIn).toBeVisible({ timeout: 10_000 })
    const connectSave = draftPut()
    const src = await gridOut.boundingBox()
    const dst = await extIn.boundingBox()
    expect(src && dst).toBeTruthy()
    await page.mouse.move(src!.x + src!.width / 2, src!.y + src!.height / 2)
    await page.mouse.down()
    await page.mouse.move(dst!.x + dst!.width / 2, dst!.y + dst!.height / 2, { steps: 12 })
    await page.mouse.up()
    await connectSave
    // 三条连接: grid1-hp1, hp1-heatload(脚手架) + grid1-extload1(本用例)。
    await expect(page.locator('.react-flow__edge')).toHaveCount(3, { timeout: 10_000 })

    // 服务端草稿即真值: 设备类型 / 真实端口名 / 关键参数。
    const viewResp = await page.request.get(`/api/projects/${pid}`)
    expect(viewResp.ok()).toBeTruthy()
    const view = (await viewResp.json()) as {
      draft: {
        revision: number
        content: {
          model: {
            devices: Array<{
              name: string
              asset_origin?: string
              source_prototype?: { id: string; revision?: number }
              properties?: Record<string, { value: unknown; unit?: string }>
            }>
            connections: Array<{
              name: string
              from_device: string
              from_port: string
              to_device: string
              to_port: string
            }>
          }
        }
      }
    }
    const draftModel = view.draft.content.model
    const draftDevice = draftModel.devices.find((d) => d.name === EXT_DEVICE_NAME)
    expect(draftDevice).toBeTruthy()
    expect(draftDevice!.source_prototype?.id).toBe(EXT_DEVICE_TYPE)
    expect(draftDevice!.asset_origin).toBe('new')
    expect(draftDevice!.properties?.rated_demand_kw?.value).toBe(EXT_DEMAND_KW)
    const draftConn = draftModel.connections.find((c) => c.to_device === EXT_DEVICE_NAME)
    expect(draftConn).toBeTruthy()
    expect(draftConn!.from_device).toBe('grid1')
    expect(draftConn!.from_port).toBe('electricity_import')
    expect(draftConn!.to_port).toBe('electricity_in')

    // 离开画布(卸载自动保存)后直接跑装配预检(1.8.0 未配置 economics 的新实例默认不计费,
    // 无需单独财务绑定命令)。此处不复用造数 token:
    // 重新登录会顶掉进行中的 UI 会话, 后续提交仍需该会话。
    await page.getByRole('navigation', { name: /工作台|Workspace/i }).getByText('任务中心').click({ timeout: 30_000 })
    const precheckResp = await page.request.post(`/api/projects/${pid}/validation/run`, { data: {} })
    expect(precheckResp.ok(), await precheckResp.text()).toBeTruthy()
    const precheck = await precheckResp.json()
    const blockers = (precheck.report?.diagnostics ?? []).filter(
      (d: { blocking: boolean }) => d.blocking,
    )
    expect(blockers).toEqual([])

    // 提交(K=1/N=2) → 真实 Worker 求解 → 完成 → 结果页封存卡。
    await submitEvaluationViaUI(page)
    await waitCompleted(page)
    await openResults(page)
    await expect(page.getByText(/评价现金流[（(]封存[）)]|Sealed evaluation/i)).toBeVisible({ timeout: 30_000 })
    // 会话内读取封存卡展示的建设总额, 与 HTTP oracle 对账在其后完成
    // (重新登录取 token 会顶掉 UI 会话, 故所有 UI 读取先于取 token)。
    const ctorLabel = page.getByText(/建设总额|Construction total/i).first()
    await expect(ctorLabel).toBeVisible({ timeout: 30_000 })
    const ctorDd = ctorLabel.locator('xpath=following-sibling::dd[1]')
    const pageConstructionTotalVisible = ((await ctorDd.textContent()) ?? '').trim()
    const pageConstructionTotal = (
      (await ctorDd.getAttribute('title')) ?? pageConstructionTotalVisible
    ).trim()

    // 校对冻结设备、任务身份和封存投影。
    const token2 = await loginToken(apiCtx.request, username, password)
    const listed = await requestJson(apiCtx.request, 'GET', `/api/projects/${pid}/tasks?limit=10`, undefined, token2)
    const taskId: number = (listed.items ?? [])[0].id
    expect(taskId).toBeTruthy()
    const inputsResp = await requestJson(
      apiCtx.request, 'GET', `/api/projects/${pid}/tasks/${taskId}/inputs`, undefined, token2,
    )
    const inputs = inputsResp.inputs
    const snapshotId = inputs.task.calc_snapshot_id
    expect(snapshotId).toBeTruthy()
    const frozenExt = inputs.snapshot.device_models[EXT_DEVICE_NAME]
    expect(frozenExt.device_id).toBe(EXT_DEVICE_TYPE)
    expect(frozenExt.interfaces.electricity_in.type).toBe('in')
    expect(frozenExt.interfaces.electricity_in.carrier).toBe('electricity')
    expect(frozenExt.interfaces.electricity_in.unit).toBe('kW')
    expect(frozenExt.variables.rated_demand_kw.unit).toBe('kW')
    expect(
      frozenExt.relations.some((r: { rhs_refs: Array<{ name: string }> }) =>
        (r.rhs_refs ?? []).some((x) => x.name === 'rated_demand_kw'),
      ),
    ).toBeTruthy()

    const result = await requestJson(
      apiCtx.request, 'GET', `/api/projects/${pid}/tasks/${taskId}/result`, undefined, token2,
    )
    // 指标摘要: 0.14-R1/R2 已验收契约——runner 只发布 compute_result 块,
    // 内置求解链下缺席是真实形态; 不作为缺陷、不补默认。
    expect(result.result.metrics_summary).toBeNull()
    expect(result.result.snapshot_refs.snapshot_id).toBe(snapshotId)
    const hpCap = (result.result.planning_solution?.params ?? []).find(
      (p: { variable: string }) => p.variable === 'hp_cap',
    )
    expect(hpCap?.unit).toBe('kW')
    const fin = result.result.financial_evaluation
    expect(fin.status).toBe('evaluated')
    expect(result.result.financial_absence).toBeNull()
    // 序列与输入端口保持相同设备身份和单位。
    const refs = result.result.hourly_refs as Array<{
      rows: number
      series: Array<{ series_id: string; instance_id: string; variable_id: string; unit: string }>
    }>
    expect(refs.length).toBeGreaterThan(0)
    expect(refs[0].rows).toBe(17520)
    const extSeries = `${EXT_DEVICE_NAME}.electricity_in`
    const extMeta = refs[0].series.find((s) => s.series_id === extSeries)
    expect(extMeta).toBeTruthy()
    expect(extMeta!.instance_id).toBe(EXT_DEVICE_NAME)
    expect(extMeta!.variable_id).toBe('electricity_in')
    expect(extMeta!.unit).toBe('kW')
    expect(pageConstructionTotal).toContain(fin.construction_total)
    expect(pageConstructionTotalVisible).toContain(fin.construction_total_unit)

    await apiCtx.close()
    session.assertNoErrors()
    await context.close()
  })
})
