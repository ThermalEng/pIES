// 真实离线示范项目 ZIP 包（campus-heat-pump.zip 与 campus-pv-gas.zip）。
// 路径：新注册普通工程师用户（验证官方基础套件默认启用）→ 浏览器登录工作台 →
// 导入两份实际交付 ZIP → 分别完成计算 → 克隆项目 → 修改热泵 COP 参数 → 重新计算成功。

import { test, expect, type APIRequestContext } from '@playwright/test'
import { createSession, uniqueName, strongPassword } from './fixtures'
import { createEngineer, loginToken, requestJson } from './setup/api'
import { APP } from './financial-scaffold'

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
        maintenance_expenses: [],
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
      const hpDev = deviceList.find((dev) => dev?.device_type === 'ies.device.heat_pump')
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
      const currentCop = Number(hpDev!.params?.cop ?? 3.5)
      const expectedCop = Number((currentCop + 0.3).toFixed(2))
      await requestJson(
        apiCtx.request,
        'PUT',
        `/api/projects/${clonedId}/draft`,
        {
          commands: [
            {
              id: 'e2e-demo-clone-cop',
              unit: 'model',
              type: 'model.upsert_device',
              payload: {
                name: hpDev!.name,
                device_type: hpDev!.device_type,
                kind: hpDev!.kind ?? 'new',
                params: { ...(hpDev!.params ?? {}), cop: expectedCop },
              },
            },
          ],
        },
        token,
      )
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
      expect(updatedHeatPump?.params?.cop).toBe(expectedCop)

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
