import { expect, type Page } from '@playwright/test'

export async function addGenerator(page: Page, name: string, plugin: string, upstream?: string) {
  await page.getByRole('button', { name: '生成数据序列' }).click()
  const dialog = page.getByRole('dialog')
  await dialog.getByLabel('名称').fill(name)
  const version = plugin === 'tou_tariff' ? '3.0.0' : '2.0.0'
  await dialog.getByLabel('数据生成器插件').selectOption('ies.data_generator.' + plugin + '@' + version)
  if (upstream) {
    const source = dialog.getByRole('combobox').filter({ has: page.getByRole('option', { name: /待生成/ }) })
    const option = source.getByRole('option').filter({ hasText: upstream })
    await expect(option).toHaveText(/electricity_demand.*kW.*待生成/)
    await source.selectOption(await option.getAttribute('value') as string)
  }
  await expect(dialog.getByTestId('dg-output-preview')).toContainText(
    plugin === 'tou_tariff' ? 'price' : 'electricity_demand (kW)')
  await dialog.getByRole('button', { name: /保存生成数据序列/ }).click()
  await expect(dialog).toBeHidden()
  await expect(page.getByRole('row').filter({ hasText: name }).first()).toContainText('未生成')
}

export async function regenerate(page: Page, count: number) {
  const completed = page.waitForResponse(async r => {
    if (!r.url().endsWith('/datasets/regeneration') || !r.ok()) return false
    const data = await r.json()
    const generators = data.datasets.filter((d: { is_generator: boolean }) => d.is_generator)
    return generators.length === count && generators.every((d: { generation_status: string, latest_version_id: number }) =>
      d.generation_status === 'up_to_date' && d.latest_version_id > 0)
  }, { timeout: 120_000 })
  await page.getByRole('button', { name: '重新生成全部' }).first().click()
  await completed
  await expect(page.getByRole('row').filter({ hasText: '已同步' })).toHaveCount(count)
}
