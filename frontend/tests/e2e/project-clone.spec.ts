// Slice 4a: 工作台轻量项目克隆 GUI 真浏览器验收。
// 覆盖：项目列表克隆弹窗（默认名称预填、重名 409 就地报错与修正、刷新显示新项目）、
// 克隆项目工作状态独立可编辑（修改克隆项目计算配置不影响原项目）、
// 工作台顶栏克隆并直达新项目。

import { OFFICIAL_GENERATOR, OFFICIAL_SOLVER } from './setup/assembly'
import { test, expect } from '@playwright/test'
import { createSession, uniqueName, strongPassword } from './fixtures'
import { cloneAndConfigureDevices } from './setup/devices'
import { createEngineer, loginToken, requestJson } from './setup/api'
import { APP_URL as APP } from './fixtures/env'

test.describe('Slice 4a: 轻量项目克隆', () => {
  test.setTimeout(300_000)

  test('项目列表克隆、独立编辑隔离与工作台顶栏克隆直达', async ({ browser }) => {
    const username = uniqueName('es-clone')
    const password = strongPassword('Init')
    const sourceName = uniqueName('克隆源项目')
    const clonedName = uniqueName('克隆副本项目')

    // 脚手架：创建工程师账号与源项目（带一条计算配置与一个模型设备）
    const apiCtx = await browser.newContext({ baseURL: APP })
    await createEngineer(apiCtx.request, username, password)
    const token = await loginToken(apiCtx.request, username, password)
    const created = await requestJson(apiCtx.request, 'POST', '/api/projects', {
      name: sourceName,
      currency: 'CNY',
      baseline_resolution: '1h',
      baseline_start_year: 2026,
      baseline_operation_years: 1,
      baseline_scenario_mode: 'single',
    }, token)
    const sourceId: number = created.project.id

    await cloneAndConfigureDevices(apiCtx.request, sourceId, token, [
      {
        id: 'e2e-clone-dev-1',
        prototypeId: 'ies.device.heat_pump',
        name: '源热泵',
        assetOrigin: 'new',
        predefinedInterfaces: { cop: { mode: 'constant', value: 3.5 } },
        position: { x: 100, y: 120 },
      },
    ])

    await requestJson(apiCtx.request, 'PUT', `/api/projects/${sourceId}/config`, {
      calculation_config: {
        schema: 'ies.calculation-config',
        schema_version: '1.0.0',
        mode: 'planning',
        generator: OFFICIAL_GENERATOR,
        solver: OFFICIAL_SOLVER,
        algorithm: null,
        evaluators: [],
        precision: 'medium',
        time_limit_seconds: 3600,
        options: { generator: {}, solver: {} },
        seed: null,
        outputs: ['solution'],
      },
    }, token)

    // 1. 登录并进入项目列表
    const context = await browser.newContext()
    const page = await context.newPage()
    const session = await createSession(page, username, password)

    const sourceRow = page.locator('.ies-table__body .ies-table__row', { hasText: sourceName })
    await expect(sourceRow).toBeVisible({ timeout: 30_000 })

    // 模拟用户在建模页拖动节点后写入本地画布布局
    await page.evaluate((pid) => {
      window.localStorage.setItem(
        `pies.model.layout.${pid}`,
        JSON.stringify({ '源热泵': { x: 420, y: 260 } }),
      )
    }, sourceId)

    // 2. 点击行内"克隆"按钮 -> 校验默认名称预填
    await sourceRow.getByRole('button', { name: /^克隆$|^Clone$/i }).click()
    const dialog = page.getByRole('dialog')
    await expect(dialog).toBeVisible({ timeout: 10_000 })
    const nameInput = dialog.locator('#pp-clone-name')
    await expect(nameInput).toHaveValue(`${sourceName} (副本)`)

    // 3. 输入已存在源项目名 -> 409 错误在弹窗内可见且不关闭弹窗
    await nameInput.fill(sourceName)
    const conflictResp = page.waitForResponse(
      (r) => r.request().method() === 'POST'
        && new URL(r.url()).pathname === `/api/projects/${sourceId}/clone`,
    )
    await dialog.getByRole('button', { name: /确认克隆|^Clone$/i }).click()
    expect((await conflictResp).status()).toBe(409)
    await expect(dialog).toBeVisible()
    await expect(dialog.getByRole('alert')).toBeVisible()

    // 4. 修改为唯一新名称 -> 点击"确认克隆" -> 列表刷新显示新项目
    await nameInput.fill(clonedName)
    const okResp = page.waitForResponse(
      (r) => r.request().method() === 'POST'
        && new URL(r.url()).pathname === `/api/projects/${sourceId}/clone`,
    )
    await dialog.getByRole('button', { name: /确认克隆|^Clone$/i }).click()
    const cloneResponse = await okResp
    expect(cloneResponse.status()).toBe(201)
    expect(await cloneResponse.json()).not.toHaveProperty('my_role')
    await expect(dialog).toBeHidden({ timeout: 10_000 })

    const clonedRow = page.locator('.ies-table__body .ies-table__row', { hasText: clonedName })
    await expect(clonedRow).toBeVisible({ timeout: 30_000 })

    // 5. 打开克隆项目，验证计算配置已复制且修改不影响原项目
    await clonedRow.click()
    await expect(page).toHaveURL(/\/projects\/\d+\/tasks$/)
    const clonedId = Number(page.url().match(/\/projects\/(\d+)/)![1])
    expect(clonedId).not.toBe(sourceId)

    // 校验本地画布节点坐标已随克隆复制到新项目
    const clonedLayout = await page.evaluate((pid) => {
      const raw = window.localStorage.getItem(`pies.model.layout.${pid}`)
      return raw ? JSON.parse(raw) : null
    }, clonedId)
    expect(clonedLayout).toEqual({ '源热泵': { x: 420, y: 260 } })

    await page.getByRole('navigation', { name: /工作台|Workspace/i })
      .getByText('计算配置', { exact: true }).click()
    await expect(page.locator('#calc-time-limit')).toHaveValue('3600', { timeout: 30_000 })
    await page.locator('#calc-time-limit').fill('7200')
    const saveCfg = page.waitForResponse(
      (r) => r.request().method() === 'PUT'
        && new URL(r.url()).pathname === `/api/projects/${clonedId}/config`,
    )
    await page.getByRole('button', { name: /保存计算配置|Save calculation config/i }).click()
    expect((await saveCfg).ok()).toBe(true)

    // 核对源项目计算配置未被影响
    const token2 = await loginToken(apiCtx.request, username, password)
    const srcCfg = await requestJson(apiCtx.request, 'GET', `/api/projects/${sourceId}/config`, undefined, token2)
    expect(srcCfg.calculation_config.time_limit_seconds).toBe(3600)

    // 6. 工作台顶栏"克隆项目"按钮 -> 保留默认预填名(验证省略 name 交由后端命名)并克隆直达新项目
    await page.getByRole('button', { name: /克隆项目|Clone project/i }).click()
    const wbDialog = page.getByRole('dialog')
    await expect(wbDialog).toBeVisible({ timeout: 10_000 })
    const wbCloneReq = page.waitForRequest(
      (r) => r.method() === 'POST'
        && new URL(r.url()).pathname === `/api/projects/${clonedId}/clone`,
    )
    await wbDialog.getByRole('button', { name: /克隆并打开|Clone & open/i }).click()
    const wbBody = (await wbCloneReq).postDataJSON() as Record<string, unknown>
    expect('name' in wbBody).toBe(false)
    await expect(page).toHaveURL(new RegExp(`/projects/(?!${clonedId}\\b)\\d+`), { timeout: 30_000 })
    const wbClonedId = Number(page.url().match(/\/projects\/(\d+)/)![1])
    await expect(page.locator('.wb-header__title')).toHaveText(`${clonedName} (副本)`, { timeout: 30_000 })
    const wbClonedLayout = await page.evaluate((pid) => {
      const raw = window.localStorage.getItem(`pies.model.layout.${pid}`)
      return raw ? JSON.parse(raw) : null
    }, wbClonedId)
    expect(wbClonedLayout).toEqual({ '源热泵': { x: 420, y: 260 } })

    await apiCtx.close()
    session.assertNoErrors([
      { method: 'POST', path: `/api/projects/${sourceId}/clone`, status: 409 },
    ])
    await context.close()
  })
})
