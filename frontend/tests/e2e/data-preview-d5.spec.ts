import { uploadLoad } from './setup/api'
import { test, expect } from '@playwright/test'
import { createSession, uniqueName, strongPassword } from './fixtures'
import { createEngineer, loginToken, requestJson } from './setup/api'
import { APP_URL as APP } from './fixtures/env'

test.describe('D5: 标准样例数据预览', () => {
  test.setTimeout(300_000)

  test('预览样例原步序列，数据列与版本响应一致', async ({ browser }) => {
    const userName = uniqueName('es-d5-doer')
    const password = strongPassword('Init')
    const projectName = uniqueName('D5预览项目')
    const apiCtx = await browser.newContext({ baseURL: APP })
    await createEngineer(apiCtx.request, userName, password)
    const userToken = await loginToken(apiCtx.request, userName, password)
    const created = await requestJson(apiCtx.request, 'POST', '/api/projects', {
      name: projectName,
      baseline_resolution: '1h',
      baseline_start_year: 2026,
      baseline_operation_years: 1,
      baseline_scenario_mode: 'single',
    }, userToken)
    const pid: number = created.project?.id ?? created.id
    expect(pid).toBeTruthy()
    const dsName = uniqueName('D5预览集')
    const ds = await requestJson(apiCtx.request, 'POST', `/api/projects/${pid}/datasets`, {
      name: dsName,
    }, userToken)
    const dsId: number = ds.dataset?.id ?? ds.id
    await uploadLoad(apiCtx.request, `/api/projects/${pid}/datasets/${dsId}`, userToken)
    const detail = await requestJson(apiCtx.request, 'GET', `/api/projects/${pid}/datasets/${dsId}`, undefined, userToken)
    const ver = (detail.versions ?? [])[0]
    expect(ver?.id).toBeTruthy()
    const fieldNames = Object.keys(ver.fields ?? {}).filter((name) => name !== 'step')
    expect(fieldNames.length).toBeGreaterThan(0)

    const context = await browser.newContext()
    const page = await context.newPage()
    const session = await createSession(page, userName, password)
    await page.getByText(projectName).click({ timeout: 30_000 })
    await expect(page).toHaveURL(/\/projects\/\d+\/tasks$/)
    await expect(page.getByRole('button', { name: /提交任务|Submit task/i }).first()).toBeVisible()
    await page.getByRole('navigation', { name: /工作台|Workspace/i }).getByText('数据管理').click({ timeout: 30_000 })
    await expect(page).toHaveURL(/\/data$/)
    await expect(page.getByText(dsName)).toBeVisible({ timeout: 60_000 })

    const dsRow = page.locator('tr', { hasText: dsName })
    await dsRow.getByRole('button', { name: '数据预览' }).click({ timeout: 30_000 })
    const dialog = page.getByRole('dialog')
    await expect(dialog).toBeVisible({ timeout: 30_000 })

    await expect(dialog.getByRole('img', { name: '原分辨率曲线' })).toBeVisible()
    await expect(dialog.getByRole('combobox', { name: '版本' })).toHaveValue(String(ver.version_no))
    await expect(dialog.getByRole('combobox', { name: '数据列' }).locator('option')).toHaveText(fieldNames)
    await expect(dialog.getByText(`step 0–167 / ${ver.quality_report.row_count}`)).toBeVisible()

    await apiCtx.close()
    session.assertNoErrors([
      // 进项目读尚无保存的计算配置 404(既有行为, 计数锁定防漂移)。
      { method: 'GET', path: `/api/projects/${pid}/config`, status: 404, times: 1 },
    ])
    await context.close()
  })
})
