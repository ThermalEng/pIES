import { test, expect } from '@playwright/test'
import { createSession, uniqueName, strongPassword } from './fixtures'
import { createEngineer } from './setup/api'
import { addGenerator, regenerate } from './generator-ui'

test('零版本配方 DAG → 防环与删除冲突 → 生成并绑定负荷', async ({ page, request }) => {
  test.setTimeout(210_000)
  const user = uniqueName('dag')
  const password = strongPassword('Init')
  await createEngineer(request, user, password)
  const session = await createSession(page, user, password)
  const name = uniqueName('baseline')
  await page.getByRole('button', { name: /新建项目/ }).first().click()
  const dialog = page.getByRole('dialog')
  await dialog.getByLabel(/名称/).fill(name)
  await dialog.getByLabel(/起始年/).fill('2026')
  await dialog.getByLabel(/运营年限/).fill('2')
  await dialog.getByRole('button', { name: /确认/ }).click()
  await page.getByText(name, { exact: true }).click()
  const nav = page.getByRole('navigation', { name: /工作台/ })
  await nav.getByText('数据管理').click()
  await expect(page.getByRole('button', { name: /内置样例数据/ })).toHaveCount(0)
  await addGenerator(page, 'load-base', 'sample_load')
  await addGenerator(page, 'load-future', 'naive', 'load-base')
  const base = page.getByRole('row').filter({ has: page.getByText('load-base', { exact: true }) }).first()
  await base.getByRole('button', { name: '编辑配方' }).click()
  await dialog.getByLabel('数据生成器插件').selectOption('ies.data_generator.naive@1.0.0')
  await expect(dialog.getByText(/暂无满足条件/)).toBeAttached()
  await expect(dialog.getByRole('option', { name: /load-base|load-future/ })).toHaveCount(0)
  await dialog.getByRole('button', { name: '取消' }).click()
  await base.getByRole('button', { name: '删除' }).click()
  const deletion = page.waitForResponse(r => r.request().method() === 'DELETE' && r.url().includes('/datasets/'))
  await dialog.getByRole('button', { name: '删除' }).click()
  const conflict = await deletion
  expect(conflict.status()).toBe(409)
  expect(await conflict.text()).toContain('DATA-DAG-002')
  await expect(page.getByText(/被.*引用|下游.*依赖/).first()).toBeVisible()
  const downstream = page.getByRole('row', { name: /load-future/ })
  await downstream.getByRole('button', { name: '编辑配方' }).click()
  await dialog.getByLabel(/比例系数/).fill('1.1')
  await dialog.getByRole('button', { name: '保存配方' }).click()
  await expect(dialog).toBeHidden()
  await expect(downstream).toContainText('未生成')
  await expect(downstream).toContainText('声明列：electricity_demand (kW)')
  await page.getByRole('button', { name: /上传数据/ }).first().click()
  await dialog.locator('#dset-name').fill('raw-history')
  await dialog.locator('#dset-file').setInputFiles({
    name: 'raw.csv', mimeType: 'text/csv',
    buffer: Buffer.from(`# schema: ies.device-data
# schema_version: 1.0.0
# dataset_id: raw_history
# source_mode: data_raw
# resolution: 1h
# unit.electricity_demand: kW
step,electricity_demand
0,20
1,30
`),
  })
  await dialog.getByRole('button', { name: /上传数据/ }).click()
  await expect(dialog.getByText(/已通过校验/).first()).toBeVisible()
  await dialog.getByRole('button', { name: '确定' }).click()
  await expect(page.getByRole('row', { name: /raw-history/ })).toContainText('data_raw')
  await regenerate(page, 2)
  await expect(downstream).toContainText('v1')
  await base.getByRole('button', { name: '编辑配方' }).click()
  await dialog.getByLabel(/随机种子/).fill('42')
  await dialog.getByRole('button', { name: '保存配方' }).click()
  await expect(dialog).toBeHidden()
  await expect(base).toContainText('待重新生成')
  await expect(downstream).toContainText('待重新生成')
  await expect(page.getByText(/存在尚未生成或上游已变更/)).toBeVisible()
  await regenerate(page, 2)
  await expect(downstream).toContainText('v2')
  await nav.getByText('系统建模').click()
  const palette = page.locator('.mp-palette').getByLabel(/电负荷/).first()
  const canvas = page.locator('.mp-canvas-wrap')
  const saved = () => page.waitForResponse(r => r.url().endsWith('/draft') && r.request().method() === 'PUT' && r.ok())
  await Promise.all([saved(), palette.dragTo(canvas)])
  await page.locator('.react-flow__node').filter({ hasText: '电负荷' }).click()
  await page.locator('#mp-device-sidebar-tab-physical').click()
  const mode = page.locator('#mp-source-mode-electricity_demand')
  await expect(mode.getByRole('option', { name: /data_raw|data_predict/ })).toHaveCount(0)
  await mode.selectOption('data')
  const version = page.locator('#mp-source-version-electricity_demand')
  const choice = version.getByRole('option').filter({ hasText: 'load-future' }).first()
  await expect(choice).toBeAttached()
  await expect(version.getByRole('option', { name: /raw-history/ })).toHaveCount(0)
  const value = await choice.getAttribute('value') as string
  await Promise.all([saved(), version.selectOption(value)])
  await expect(version).toHaveValue(value)
  await expect(page.locator('#mp-source-column-electricity_demand')).toHaveCount(0)
  await expect(page.getByTestId('mp-source-electricity_demand')).toContainText(/全周期|Full horizon/)
  const draft = await page.request.get(new URL(page.url()).pathname.replace('/projects/', '/api/projects/').replace('/model', ''))
  expect((await draft.json()).draft.content.model.devices).toContainEqual(expect.objectContaining({
    predefined_interfaces: expect.objectContaining({
      electricity_demand: expect.objectContaining({ column: 'electricity_demand', mode: 'data_full', dataset_version_id: Number(value) }),
    }),
  }))
  session.assertNoErrors([
    { method: 'GET', path: new URL(conflict.url()).pathname.split('/datasets/')[0] + '/config', status: 404 },
    { method: 'DELETE', path: new URL(conflict.url()).pathname, status: 409 },
  ])
})
