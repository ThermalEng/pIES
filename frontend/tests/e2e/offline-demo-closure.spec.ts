// 真实离线示范项目 ZIP 包（campus-heat-pump.zip 与 campus-pv-gas.zip）。
// 路径：新注册普通工程师用户（验证官方基础套件默认启用）→ 浏览器登录工作台 →
// 导入两份实际交付 ZIP → 分别完成计算 → 克隆项目 → 修改热泵 COP 参数 → 重新计算成功。

import { test, expect, type APIRequestContext } from '@playwright/test'
import { createSession, uniqueName, strongPassword } from './fixtures'
import { createEngineer, loginToken, requestJson } from './setup/api'
import { APP_URL as APP } from './fixtures/env'

async function importDemoZip(
  request: APIRequestContext,
  token: string,
  filename: string,
): Promise<number> {
  const download = await request.get(`${APP}/examples/${filename}`)
  expect(download.ok(), `Failed to fetch /examples/${filename}: ${download.status()}`).toBe(true)
  const zipBytes = await download.body()

  const proposalResp = await request.post(`${APP}/api/projects/import`, {
    headers: { Authorization: `Bearer ${token}` },
    multipart: {
      file: {
        name: filename,
        mimeType: 'application/zip',
        buffer: zipBytes,
      },
    },
  })
  expect(proposalResp.ok(), `Import proposal failed for ${filename}: ${proposalResp.status()}`).toBe(true)
  const proposalJson = await proposalResp.json()
  const proposal = proposalJson.proposal
  expect(proposal.missing_dependencies ?? []).toEqual([])

  const confirmed = await requestJson(
    request,
    'POST',
    `/api/projects/import/${proposal.id}/confirm`,
    {},
    token,
  )
  return confirmed.project.id as number
}

async function submitAndWaitCompleted(
  request: APIRequestContext,
  token: string,
  projectId: number,
): Promise<{ taskId: number; detail: Record<string, any> }> {
  const cfgResp = await requestJson(
    request,
    'GET',
    `/api/projects/${projectId}/config`,
    undefined,
    token,
  )
  const configRevision: number = cfgResp.config?.revision ?? cfgResp.revision
  expect(configRevision, `Expected saved config revision on project ${projectId}`).toBeGreaterThan(0)

  const submitted = await requestJson(
    request,
    'POST',
    `/api/projects/${projectId}/tasks`,
    {
      task_type: 'calc',
      config: { config_revision: configRevision },
      evaluation: {
        evaluation_years: 1,
        construction_period: 0,
        operation_years: 1,
        discount_rate: 0.08,
        construction_payments: [{ t: 0, ratio: 1 }],
      },
    },
    token,
  )
  const taskId: number = submitted.task.id
  const deadline = Date.now() + 180_000
  while (Date.now() < deadline) {
    const detail = await requestJson(
      request,
      'GET',
      `/api/projects/${projectId}/tasks/${taskId}`,
      undefined,
      token,
    )
    const status = detail.task?.status
    if (status === 'completed') {
      return { taskId, detail }
    }
    if (status === 'failed' || status === 'cancelled') {
      throw new Error(`Task ${taskId} ended with ${status}: ${JSON.stringify(detail.task?.error)}`)
    }
    await new Promise((resolve) => setTimeout(resolve, 1000))
  }
  throw new Error(`Timed out waiting for task ${taskId} on project ${projectId}`)
}

for (const [width, height] of [[1024, 768], [1280, 720], [1440, 900]]) {
  test(`热泵示例建模：画布、设备库与校验交互 ${width}×${height}`, async ({ page, request }) => {
    const username = uniqueName('es-canvas')
    const password = strongPassword('Demo')
    await createEngineer(request, username, password)
    const token = await loginToken(request, username, password)
    const pid = await importDemoZip(request, token, 'campus-heat-pump.zip')
    await page.setViewportSize({ width, height })
    const session = await createSession(page, username, password)
    await page.goto(`/projects/${pid}/model`)

    // 首次异步加载，未手动点击适应画布或设置布局。
    const canvas = page.locator('.mp-canvas')
    const nodes = canvas.locator('.mp-node')
    await expect(nodes).toHaveCount(4)
    const bounds = (await canvas.boundingBox())!
    await expect.poll(() => nodes.evaluateAll((items, view) => items.every(item => {
      const box = item.getBoundingClientRect()
      return box.width > 0 && box.height > 0 && box.left >= view.x && box.top >= view.y
        && box.right <= view.x + view.width && box.bottom <= view.y + view.height
    }), bounds)).toBe(true)

    const palette = page.locator('.mp-palette__list')
    const lastCard = palette.locator('.mp-palette-item').last()
    await lastCard.scrollIntoViewIfNeeded()
    await expect(lastCard).toBeInViewport({ ratio: 1 })
    const list = (await palette.boundingBox())!
    const browse = page.getByTestId('mp-browse-library')
    expect(list.y + list.height).toBeLessThanOrEqual((await browse.boundingBox())!.y)
    await lastCard.getByRole('button').click({ trial: true })
    await browse.click()
    const rows = page.getByTestId(/^drawer-proto-/)
    const lastRow = rows.last()
    await lastRow.scrollIntoViewIfNeeded()
    await expect(lastRow).toBeInViewport({ ratio: 1 })
    for (const row of await rows.all()) {
      await expect(row.locator('button.ies-btn--primary')).toHaveText('克隆到画布')
      await expect(row.locator('button.ies-btn--secondary[aria-pressed]')).toHaveCount(2)
    }
    const pumpRow = page.getByTestId('drawer-proto-ies.device.heat_pump')
    for (const name of [/置顶/, /选框/]) {
      const toggle = pumpRow.getByRole('button', { name })
      const before = await toggle.getAttribute('aria-pressed')
      await toggle.click()
      await expect(toggle).toHaveAttribute('aria-pressed', String(before !== 'true'))
      await toggle.click()
      await expect(toggle).toHaveAttribute('aria-pressed', before!)
    }
    await page.keyboard.press('Escape')
    await expect(pumpRow).toBeHidden()

    const pump = page.getByRole('button', { name: /热泵.*hp1/ })
    const initial = (await pump.boundingBox())!
    await pump.click()
    const editor = page.getByRole('region', { name: '编辑设备' })
    await expect(editor).toBeVisible()
    const drawer = (await editor.boundingBox())!
    await expect.poll(async () => {
      const box = (await pump.boundingBox())!
      return box.x + box.width
    }).toBeLessThanOrEqual(drawer.x)
    // 等待视口动画完成并确认选中节点仍可接收指针事件。
    await pump.click({ trial: true })
    const moved = (await pump.boundingBox())!
    expect(moved.x).toBeGreaterThanOrEqual(bounds.x)
    expect(moved.x + moved.width).toBeLessThanOrEqual(drawer.x)
    if (width === 1024) {
      // 窄屏下整图适配会低于最小缩放，保留原比例，仅平移选中节点。
      expect(moved.width).toBeCloseTo(initial.width, 1)
      expect(moved.y).toBeCloseTo(initial.y, 1)
    } else {
      // ccfc4a53：仅平移会把左侧设备推到选框后，整图应等比缩小至可见区域。
      expect(moved.width).toBeLessThan(initial.width)
      expect(moved.width / moved.height).toBeCloseTo(initial.width / initial.height, 3)
      const visibleNodes = await nodes.evaluateAll(items => items.map(item => {
        const { left, top, right, bottom } = item.getBoundingClientRect()
        return { left, top, right, bottom }
      }))
      expect(visibleNodes).toHaveLength(4)
      for (const box of visibleNodes) {
        expect(box.left).toBeGreaterThanOrEqual(bounds.x)
        expect(box.right).toBeLessThanOrEqual(drawer.x)
        expect(box.top).toBeGreaterThanOrEqual(bounds.y)
        expect(box.bottom).toBeLessThanOrEqual(bounds.y + bounds.height)
        expect(box.right).toBeGreaterThan(box.left)
        expect(box.bottom).toBeGreaterThan(box.top)
      }
    }
    await editor.getByRole('button', { name: '关闭' }).click({ timeout: 5000 })
    await expect(editor).toBeHidden()

    const validate = page.getByRole('button', { name: /校验系统图$/ })
    const endpoint = `/api/projects/${pid}/validation/run`
    let posts = 0
    page.on('request', req => {
      if (req.method() === 'POST' && new URL(req.url()).pathname === endpoint) posts++
    })
    await validate.dblclick({ delay: 30 })
    const diagnostics = page.getByRole('region', { name: '校验诊断' })
    await expect(diagnostics).toBeVisible()
    await expect(validate).toBeEnabled()
    await diagnostics.getByRole('button', { name: '关闭' }).click({ timeout: 5000 })
    await expect(diagnostics).toBeHidden()
    expect(posts).toBe(1)

    // 允许键盘重新校验。暂缓转发真实请求，稳定观察请求中的禁用态。
    let release!: () => void
    const pending = new Promise<void>(resolve => { release = resolve })
    await page.route(`**${endpoint}`, async route => {
      await pending
      await route.continue()
    }, { times: 1 })
    try {
      await validate.press('Enter')
      await expect(validate).toBeDisabled()
      await expect(validate).toHaveAttribute('aria-busy', 'true')
    } finally {
      release()
    }
    await expect(diagnostics).toBeVisible()
    await expect(validate).toBeEnabled()
    expect(posts).toBe(2)
    session.assertNoErrors()
  })
}

test.describe('离线示范项目包完整闭环验收', () => {
  test.setTimeout(300_000)

  test('新建普通用户导入两份示范 ZIP、完成计算、克隆改参并重算', async ({ browser }) => {
    const username = uniqueName('es-demo')
    const password = strongPassword('Demo')

    const apiCtx = await browser.newContext({ baseURL: APP })
    const uiCtx = await browser.newContext()
    try {
      await createEngineer(apiCtx.request, username, password)
      const token = await loginToken(apiCtx.request, username, password)

      // 1. 导入并计算 campus-heat-pump.zip
      const hpProjectId = await importDemoZip(apiCtx.request, token, 'campus-heat-pump.zip')
      const hpRun = await submitAndWaitCompleted(apiCtx.request, token, hpProjectId)
      expect(hpRun.detail.task.status).toBe('completed')

      // 2. 导入并计算 campus-pv-gas.zip（含主财务评价与 project 评价视角）
      const pvProjectId = await importDemoZip(apiCtx.request, token, 'campus-pv-gas.zip')
      const pvRun = await submitAndWaitCompleted(apiCtx.request, token, pvProjectId)
      expect(pvRun.detail.task.status).toBe('completed')
      const pvResult = await requestJson(
        apiCtx.request,
        'GET',
        `/api/projects/${pvProjectId}/tasks/${pvRun.taskId}/result`,
        undefined,
        token,
      )
      expect(pvResult.result?.financial_evaluation?.perspective).toBe('project')

      // 3. 在真实浏览器登录并验证财务结果页（/results?package=...）无报错渲染且呈现 project 视角
      const pvPackageId = pvResult.result?.evidence?.id
      expect(pvPackageId, 'Expected evidence.id on task result response').toBeTruthy()
      const page = await uiCtx.newPage()
      const session = await createSession(page, username, password)
      await page.goto(`${APP}/projects/${pvProjectId}/results?package=${pvPackageId}`, {
        waitUntil: 'networkidle',
      })
      await expect(page.locator('body')).toContainText(/项目投资|Project investment/i, {
        timeout: 30_000,
      })
      await expect(page.locator('body')).toContainText(/\(project\)/i, {
        timeout: 15_000,
      })

      // 4. 克隆已导入的 campus-heat-pump 项目 → 修改热泵 COP 参数 → 重新计算成功
      const clonedName = uniqueName('热泵示范克隆改参')
      const cloned = await requestJson(
        apiCtx.request,
        'POST',
        `/api/projects/${hpProjectId}/clone`,
        { name: clonedName },
        token,
      )
      const clonedId: number = cloned.project.id
      expect(clonedId).not.toBe(hpProjectId)

      const clonedProject = await requestJson(
        apiCtx.request,
        'GET',
        `/api/projects/${clonedId}`,
        undefined,
        token,
      )
      const rawDevices = clonedProject.draft?.content?.model?.devices
      const deviceList: Array<Record<string, any>> = Array.isArray(rawDevices)
        ? rawDevices
        : Object.values(rawDevices ?? {})
      const hpDev = deviceList.find((dev) => dev?.source_prototype?.id === 'ies.device.heat_pump')
      expect(hpDev?.name, 'Expected a heat_pump device in campus-heat-pump.zip').toBeTruthy()
      await page.goto(`${APP}/projects/${clonedId}/model`)
      await page.getByText(hpDev!.name, { exact: true }).first().click()
      const copHelp = page.locator('[data-engineering-help="cop"]')
      await copHelp.hover()
      const copPopover = page.getByRole('tooltip')
      await expect(copPopover).toBeVisible()
      await expect(copPopover).toContainText(/有效热或冷输出功率与输入电功率之比|Useful thermal output divided by electric input/)
      await expect(copPopover).toContainText(/COP 越高|Higher COP/)
      await page.keyboard.press('Escape')
      await expect(copPopover).toHaveCount(0)
      const cop = page.getByRole('spinbutton', { name: 'cop (1)', exact: true })
      await expect(cop).toHaveValue('3.5')
      const expectedCop = 3.8
      const saved = page.waitForResponse((res) =>
        res.request().method() === 'PUT' && res.url().endsWith(`/api/projects/${clonedId}/draft`),
      )
      await cop.fill(String(expectedCop))
      await cop.press('Tab')
      expect((await saved).status()).toBe(200)
      const updatedProject = await requestJson(
        apiCtx.request,
        'GET',
        `/api/projects/${clonedId}`,
        undefined,
        token,
      )
      const updatedDevices: Array<Record<string, any>> = Array.isArray(
        updatedProject.draft?.content?.model?.devices,
      )
        ? updatedProject.draft.content.model.devices
        : Object.values(updatedProject.draft?.content?.model?.devices ?? {})
      expect(updatedDevices.length).toBe(deviceList.length)
      const updatedHeatPump = updatedDevices.find((dev) => dev.name === hpDev!.name)
      expect(updatedHeatPump?.properties?.cop?.value).toBe(expectedCop)

      const rerun = await submitAndWaitCompleted(apiCtx.request, token, clonedId)
      expect(rerun.detail.task.status).toBe('completed')
      const rerunResult = await requestJson(
        apiCtx.request,
        'GET',
        `/api/projects/${clonedId}/tasks/${rerun.taskId}/result`,
        undefined,
        token,
      )
      expect(rerunResult.result?.solver_summary?.has_feasible_solution).toBe(true)
      session.assertNoErrors()
    } finally {
      await uiCtx.close()
      await apiCtx.close()
    }
  })
})
