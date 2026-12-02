// 1.3.0 闭环验收：真实离线示范项目 ZIP 包（campus-heat-pump.zip 与 campus-pv-gas.zip）。
// 路径：新注册普通工程师用户（验证官方基础套件默认启用）→ 导入两份实际交付 ZIP →
// 分别完成计算 → 克隆项目 → 修改参数 → 重新计算成功。

import { test, expect, type APIRequestContext } from '@playwright/test'
import { uniqueName, strongPassword } from './fixtures'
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

async function submitAndWaitSucceeded(
  request: APIRequestContext,
  token: string,
  projectId: number,
): Promise<{ taskId: number; detail: Record<string, any> }> {
  const submitted = await requestJson(
    request,
    'POST',
    `/api/projects/${projectId}/tasks`,
    {},
    token,
  )
  const taskId: number = submitted.task.id
  const deadline = Date.now() + 180_000
  while (Date.now() < deadline) {
    const detail = await requestJson(request, 'GET', `/api/tasks/${taskId}`, undefined, token)
    const status = detail.task?.status
    if (status === 'succeeded') {
      return { taskId, detail }
    }
    if (status === 'failed' || status === 'cancelled') {
      throw new Error(`Task ${taskId} ended with ${status}: ${JSON.stringify(detail.task?.error)}`)
    }
    await new Promise((resolve) => setTimeout(resolve, 1000))
  }
  throw new Error(`Timed out waiting for task ${taskId} on project ${projectId}`)
}

test.describe('1.3.0 离线示范项目包完整闭环验收', () => {
  test.setTimeout(300_000)

  test('新建普通用户导入两份示范 ZIP、完成计算、克隆改参并重算', async ({ browser }) => {
    const username = uniqueName('es-demo')
    const password = strongPassword('Demo')

    const apiCtx = await browser.newContext({ baseURL: APP })
    try {
      await createEngineer(apiCtx.request, username, password)
      const token = await loginToken(apiCtx.request, username, password)

      // 1. 导入并计算 campus-heat-pump.zip
      const hpProjectId = await importDemoZip(apiCtx.request, token, 'campus-heat-pump.zip')
      const hpRun = await submitAndWaitSucceeded(apiCtx.request, token, hpProjectId)
      expect(hpRun.detail.task.status).toBe('succeeded')

      // 2. 导入并计算 campus-pv-gas.zip（含主财务评价与 project 评价视角）
      const pvProjectId = await importDemoZip(apiCtx.request, token, 'campus-pv-gas.zip')
      const pvRun = await submitAndWaitSucceeded(apiCtx.request, token, pvProjectId)
      expect(pvRun.detail.task.status).toBe('succeeded')
      const pvResult = await requestJson(
        apiCtx.request,
        'GET',
        `/api/tasks/${pvRun.taskId}/result`,
        undefined,
        token,
      )
      expect(pvResult.financial_evaluation?.perspective).toBe('project')

      // 3. 克隆已导入的 campus-heat-pump 项目 → 修改设备参数 → 重新计算成功
      const cloned = await requestJson(
        apiCtx.request,
        'POST',
        `/api/projects/${hpProjectId}/clone`,
        { name: uniqueName('热泵示范克隆改参') },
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
      const devices: Record<string, any> = clonedProject.draft?.content?.devices ?? {}
      const hpEntry = Object.entries(devices).find(
        ([, dev]) => dev?.device_type === 'ies.device.heat_pump',
      )
      expect(hpEntry, 'Expected a heat_pump device in campus-heat-pump.zip').toBeTruthy()
      const [hpName, hpDev] = hpEntry!
      const currentCop = Number(hpDev?.params?.cop ?? 3.5)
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
                name: hpName,
                device_type: hpDev.device_type,
                kind: hpDev.kind ?? 'new',
                params: { ...(hpDev.params ?? {}), cop: Number((currentCop + 0.3).toFixed(2)) },
              },
            },
          ],
        },
        token,
      )

      const rerun = await submitAndWaitSucceeded(apiCtx.request, token, clonedId)
      expect(rerun.detail.task.status).toBe('succeeded')
    } finally {
      await apiCtx.close()
    }
  })
})
