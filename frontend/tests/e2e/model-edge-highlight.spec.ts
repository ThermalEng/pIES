import { test, expect } from '@playwright/test'
import { createSession, uniqueName, strongPassword } from './fixtures'
import { createEngineer, loginToken, requestJson } from './setup/api'
import { APP } from './financial-scaffold'

test.describe('系统建模画布：选中设备卡片强调相连连线', () => {
  test('选中卡片时相连连线加粗发光流动、无关连线淡化，切换与取消选择状态同步', async ({ browser }) => {
    const username = uniqueName('edge-hl')
    const password = strongPassword('Init')
    const apiCtx = await browser.newContext({ baseURL: APP })
    await createEngineer(apiCtx.request, username, password)
    const token = await loginToken(apiCtx.request, username, password)
    const created = await requestJson(apiCtx.request, 'POST', '/api/projects', {
      name: uniqueName('连线强调项目'),
      baseline_resolution: '1h',
      baseline_start_year: 2025,
      baseline_scenario_mode: 'single',
    }, token)
    const pid: number = created.project?.id ?? created.id
    const view = await requestJson(apiCtx.request, 'GET', `/api/projects/${pid}`, undefined, token)
    await requestJson(apiCtx.request, 'PUT', `/api/projects/${pid}/draft`, {
      expected_revision: view.draft.revision,
      commands: [
        {
          id: 'hl-dev-grid1', unit: 'model', type: 'model.upsert_device',
          payload: {
            name: 'grid1', device_type: 'ies.device.grid_connection', kind: 'existing',
            params: { max_import_power_kw: 800, max_export_power_kw: 200 },
          },
        },
        {
          id: 'hl-dev-load1', unit: 'model', type: 'model.upsert_device',
          payload: {
            name: 'load1', device_type: 'ies.device.electric_load', kind: 'new',
            params: { peak_power_kw: 200, electricity_demand: 50 },
          },
        },
        {
          id: 'hl-dev-hp1', unit: 'model', type: 'model.upsert_device',
          payload: {
            name: 'hp1', device_type: 'ies.device.heat_pump', kind: 'new',
            params: { rated_heat_kw: 600, cop: 3.5 },
          },
        },
        {
          id: 'hl-dev-heatload', unit: 'model', type: 'model.upsert_device',
          payload: {
            name: 'heatload', device_type: 'ies.device.heat_load', kind: 'new',
            params: { heat_demand: 30 },
          },
        },
        {
          id: 'hl-conn-grid-load1', unit: 'model', type: 'model.upsert_connection',
          payload: {
            name: 'c-grid-load1', from_device: 'grid1', from_port: 'electricity_import',
            to_device: 'load1', to_port: 'electricity_in',
          },
        },
        {
          id: 'hl-conn-grid-hp1', unit: 'model', type: 'model.upsert_connection',
          payload: {
            name: 'c-grid-hp1', from_device: 'grid1', from_port: 'electricity_import',
            to_device: 'hp1', to_port: 'electricity_in',
          },
        },
        {
          id: 'hl-conn-hp-heat', unit: 'model', type: 'model.upsert_connection',
          payload: {
            name: 'c-hp-heat', from_device: 'hp1', from_port: 'heat_out',
            to_device: 'heatload', to_port: 'heat_in',
          },
        },
      ],
    }, token)
    await apiCtx.close()

    const context = await browser.newContext()
    const page = await context.newPage()
    const session = await createSession(page, username, password)

    // 预置清晰无重叠画布布局（拓扑语义仍在服务端草稿，坐标独立于 localStorage）
    await page.evaluate((projectId) => {
      localStorage.setItem(
        `iesplan.model.layout.${projectId}`,
        JSON.stringify({
          grid1: { x: 60, y: 140 },
          load1: { x: 420, y: 40 },
          hp1: { x: 420, y: 260 },
          heatload: { x: 780, y: 260 },
        }),
      )
    }, pid)

    await page.goto(`${APP}/projects/${pid}/model`)
    const edgeGridHp = page.locator('.react-flow__edge[data-id="c-grid-hp1"]')
    const edgeHpHeat = page.locator('.react-flow__edge[data-id="c-hp-heat"]')
    const edgeGridLoad = page.locator('.react-flow__edge[data-id="c-grid-load1"]')

    await expect(edgeGridHp).toBeVisible({ timeout: 30_000 })
    await expect(edgeHpHeat).toBeVisible()
    await expect(edgeGridLoad).toBeVisible()

    // 1. 初始未选中态：全部连线处于默认态（无高亮/无淡化/无发光流动层）
    await expect(page.locator('.react-flow__edge.mp-edge--highlighted')).toHaveCount(0)
    await expect(page.locator('.react-flow__edge.mp-edge--dimmed')).toHaveCount(0)
    await expect(page.locator('.mp-edge-glow')).toHaveCount(0)
    await expect(page.locator('.mp-edge-flow')).toHaveCount(0)
    await expect(edgeGridHp.locator('.react-flow__edge-path')).toHaveCSS('stroke-width', '1.8px')
    await expect(page.locator('.mp-edge-pill[data-edge-state="default"]')).toHaveCount(3)

    // 2. 选中中间设备 hp1：入边 c-grid-hp1 与出边 c-hp-heat 强调，无关边 c-grid-load1 淡化
    await page.locator('.react-flow__node[data-id="hp1"]').click()
    // 校验浅色模式下侧栏“删除设备”危险按钮保持高对比纯白文字（不被红底红字样式覆盖）
    const deleteDeviceBtn = page.getByRole('button', { name: /删除设备|Delete device/i })
    await expect(deleteDeviceBtn).toBeVisible()
    await expect(deleteDeviceBtn).toHaveCSS('color', 'rgb(255, 255, 255)')
    await expect(deleteDeviceBtn).toHaveCSS('background-color', 'rgb(185, 43, 39)')
    await expect(edgeGridHp).toHaveClass(/mp-edge--highlighted/)
    await expect(edgeHpHeat).toHaveClass(/mp-edge--highlighted/)
    await expect(edgeGridLoad).toHaveClass(/mp-edge--dimmed/)
    await expect(edgeGridHp.locator('.react-flow__edge-path')).toHaveCSS('stroke-width', '3px')
    await expect(edgeHpHeat.locator('.react-flow__edge-path')).toHaveCSS('stroke-width', '3px')
    await expect(edgeGridLoad.locator('.react-flow__edge-path')).toHaveCSS('stroke-width', '1.5px')
    await expect(edgeGridHp.locator('.mp-edge-glow')).toHaveCount(1)
    await expect(edgeGridHp.locator('.mp-edge-flow')).toHaveCount(1)
    await expect(edgeHpHeat.locator('.mp-edge-glow')).toHaveCount(1)
    await expect(edgeHpHeat.locator('.mp-edge-flow')).toHaveCount(1)
    await expect(edgeGridLoad.locator('.mp-edge-glow')).toHaveCount(0)
    await expect(edgeGridLoad.locator('.mp-edge-flow')).toHaveCount(0)
    await expect(page.locator('.mp-edge-pill[data-edge-id="c-grid-hp1"]')).toHaveAttribute('data-edge-state', 'highlighted')
    await expect(page.locator('.mp-edge-pill[data-edge-id="c-hp-heat"]')).toHaveAttribute('data-edge-state', 'highlighted')
    await expect(page.locator('.mp-edge-pill[data-edge-id="c-grid-load1"]')).toHaveAttribute('data-edge-state', 'dimmed')
    // 校验实际可见样式：无关边/标签淡化透明度、流动动画、以及 边(0) < 强调边(5) < 强调标签(6) < 卡片(10) < 选中卡片(20)
    await expect(edgeGridLoad).toHaveCSS('opacity', '0.28')
    await expect(page.locator('.mp-edge-pill[data-edge-id="c-grid-load1"]')).toHaveCSS('opacity', '0.32')
    await expect(edgeGridHp.locator('.mp-edge-flow')).toHaveCSS('animation-name', 'mp-edge-flow')
    const layers = await page.evaluate(() => {
      const z = (sel: string) => Number(getComputedStyle(document.querySelector(sel)!).zIndex)
      const edgeZ = (id: string) =>
        Number(getComputedStyle(document.querySelector(`.react-flow__edge[data-id="${id}"]`)!.closest('svg')!).zIndex)
      return {
        dimmedEdge: edgeZ('c-grid-load1'),
        highlightedEdge: edgeZ('c-grid-hp1'),
        highlightedPill: z('.mp-edge-pill[data-edge-id="c-grid-hp1"]'),
        normalNode: z('.react-flow__node[data-id="grid1"]'),
        selectedNode: z('.react-flow__node[data-id="hp1"]'),
      }
    })
    expect(layers.dimmedEdge).toBeLessThan(layers.highlightedEdge)
    expect(layers.highlightedEdge).toBeLessThan(layers.highlightedPill)
    expect(layers.highlightedPill).toBeLessThan(layers.normalNode)
    expect(layers.normalNode).toBeLessThan(layers.selectedNode)

    // 减弱动效降级：停用流动动画并隐藏流动层，保留加粗与柔光强调
    await page.emulateMedia({ reducedMotion: 'reduce' })
    await expect(edgeGridHp.locator('.mp-edge-flow')).toHaveCSS('animation-name', 'none')
    await expect(edgeGridHp.locator('.mp-edge-flow')).toHaveCSS('opacity', '0')
    await expect(edgeGridHp.locator('.react-flow__edge-path')).toHaveCSS('stroke-width', '3px')
    await expect(edgeGridHp.locator('.mp-edge-glow')).toHaveCount(1)
    await page.emulateMedia({ reducedMotion: 'no-preference' })

    // 3. 切换选中 heatload：仅 c-hp-heat 强调，另外两条边淡化
    await page.locator('.react-flow__node[data-id="heatload"]').click()
    await expect(edgeHpHeat).toHaveClass(/mp-edge--highlighted/)
    await expect(edgeGridHp).toHaveClass(/mp-edge--dimmed/)
    await expect(edgeGridLoad).toHaveClass(/mp-edge--dimmed/)
    await expect(page.locator('.mp-edge-glow')).toHaveCount(1)
    await expect(page.locator('.mp-edge-flow')).toHaveCount(1)

    // 4. 点击空白画布取消选择：全部连线恢复默认态
    const pane = page.locator('.react-flow__pane')
    const paneBox = await pane.boundingBox()
    expect(paneBox).toBeTruthy()
    await page.mouse.click(paneBox!.x + 12, paneBox!.y + 12)
    await expect(page.locator('.react-flow__edge.mp-edge--highlighted')).toHaveCount(0)
    await expect(page.locator('.react-flow__edge.mp-edge--dimmed')).toHaveCount(0)
    await expect(page.locator('.mp-edge-glow')).toHaveCount(0)
    await expect(page.locator('.mp-edge-flow')).toHaveCount(0)
    await expect(edgeHpHeat.locator('.react-flow__edge-path')).toHaveCSS('stroke-width', '1.8px')
    await expect(page.locator('.mp-edge-pill[data-edge-state="default"]')).toHaveCount(3)

    // 5. 直接点击单条连线（点击标签中点即落在实际路径上）：仅该连线强调，其余淡化
    const loadPillBox = await page.locator('.mp-edge-pill[data-edge-id="c-grid-load1"]').boundingBox()
    expect(loadPillBox).toBeTruthy()
    await page.mouse.click(loadPillBox!.x + loadPillBox!.width / 2, loadPillBox!.y + loadPillBox!.height / 2)
    await expect(edgeGridLoad).toHaveClass(/mp-edge--highlighted/)
    await expect(edgeGridHp).toHaveClass(/mp-edge--dimmed/)
    await expect(edgeHpHeat).toHaveClass(/mp-edge--dimmed/)
    await expect(page.locator('.mp-edge-glow')).toHaveCount(1)
    await expect(page.locator('.mp-edge-flow')).toHaveCount(1)

    session.assertNoErrors()
    await context.close()
  })
})
