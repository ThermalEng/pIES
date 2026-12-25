import { test, expect } from '@playwright/test'
import { parse as parseYaml } from 'yaml'
import { baseFinanceProfile } from './setup/finance'
import { createSession, uniqueName, strongPassword } from './fixtures'
import { adminToken, createEngineer, loginToken, requestJson } from './setup/api'
import { APP_URL as APP } from './fixtures/env'

const MONTHLY_VALUES = [
  -1.25, 2.5, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12,
]

test('monthly predefined values and sizing roles persist in model and package workbench', async ({ browser }) => {
  const username = uniqueName('monthly-role')
  const password = strongPassword('Init')
  const setup = await browser.newContext({ baseURL: APP })
  await createEngineer(setup.request, username, password)
  const token = await loginToken(setup.request, username, password)
  const { project } = await requestJson(setup.request, 'POST', '/api/projects', {
    name: uniqueName('Monthly source'), region: 'CN-Mainland', currency: 'CNY',
    baseline_resolution: '1h', baseline_start_year: 2026,
    baseline_operation_years: 1, baseline_scenario_mode: 'single',
  }, token)
  const profileId = uniqueName('monthly-role-finance')
  await requestJson(setup.request, 'POST', '/api/finance-profiles', {
    finance_profile: {
      ...baseFinanceProfile(profileId),
      profile: {
        id: profileId, region: 'CN-Mainland', currency: 'CNY',
        base_year: 2025, price_basis: 'tax_inclusive',
      },
    },
  }, token)
  await requestJson(setup.request, 'PUT', `/api/projects/${project.id}/finance-profile`, {
    profile_ref: { id: profileId },
  }, token)
  const context = await browser.newContext({ baseURL: APP })
  const page = await context.newPage()
  const session = await createSession(page, username, password)
  await page.goto('/custom')
  const deviceId = `acme.device.${uniqueName('monthly_role')}`
  const yaml = `schema: ies.device-model
schema_version: "1.0.0"
device:
  id: ${deviceId}
  names: { zh-CN: 月度角色测试设备, en-US: Monthly Role Test Device }
  category: conversion
  tier: specialized
asset_origin: new
properties:
  rated_kw: { value: 100, unit: kW }
  cop: { value: 3.5, unit: "1" }
  standby_hours: { value: 4, unit: h }
  label: { value: pump, unit: "1" }
  enabled: { value: true, unit: "1" }
interfaces:
  electricity_demand:
    type: predefined
    carrier: electricity
    unit: kW
    valid_range: { minimum: -40, maximum: { property_ref: rated_kw } }
  electric_out:
    type: out
    carrier: electricity
    unit: kW
    valid_range: { minimum: 0, maximum: { property_ref: rated_kw } }
equations: { variables: {}, relations: [] }
predefined_interfaces:
  electricity_demand: { mode: constant, value: 20 }
regional_economics:
  CN-Mainland:
    price_basis: tax_inclusive
    construction:
      - id: capex_existing
        tax_category: cap_equip
        linear:
          - property: cop
            unit_cost: { value: "10", unit: CNY }
`
  await page.getByTestId('pkg-toggle-yaml').click()
  await page.locator('#ies-custom-yaml').fill(yaml)
  await page.getByTestId('pkg-toggle-yaml').click()
  // 无 role 的旧设备仅提供数值参数；角色通过实际表单编辑。
  await page.getByRole('tab', { name: /默认经济参数|Economics/i }).click()
  const priorBinding = page.getByLabel('construction[0].linear[0].property')
  expect(await priorBinding.locator('option').evaluateAll((options) => options.map((option) => (option as HTMLOptionElement).value)))
    .toEqual(['', 'rated_kw', 'cop', 'standby_hours'])
  await page.getByRole('tab', { name: /物理参数|Properties/i }).click()
  await page.getByLabel('prop-role-0', { exact: true }).selectOption('sizing')
  await page.getByLabel('prop-role-1', { exact: true }).selectOption('technical')
  await page.getByLabel('prop-role-2', { exact: true }).selectOption('technical')
  await page.getByRole('tab', { name: /端口定义|Interfaces/i }).click()
  const modeSelect = page.locator('.ies-subblock', { hasText: 'predefined_interfaces' }).locator('select').first()
  await expect(modeSelect).toHaveValue('constant')
  await modeSelect.selectOption('')
  await modeSelect.selectOption('constant')
  await modeSelect.selectOption('monthly')
  await expect(page.getByLabel('electricity_demand month 12', { exact: true })).toHaveValue('0')
  const month1 = page.getByLabel('electricity_demand month 1', { exact: true })
  await month1.fill('')
  await month1.pressSequentially('-0.75')
  await month1.press('Enter')
  const month2 = page.getByLabel('electricity_demand month 2', { exact: true })
  await month2.fill('')
  await month2.pressSequentially('1.25')
  await month2.press('Enter')
  await page.getByRole('tab', { name: /默认经济参数|Economics/i }).click()
  await expect(priorBinding.locator('option', { hasText: 'cop' })).toHaveCount(1)
  await expect(priorBinding.locator('option', { hasText: 'standby_hours' })).toHaveCount(0)
  await expect(priorBinding).toHaveValue('cop')
  await expect(priorBinding.locator('option', { hasText: 'rated_kw' })).toHaveCount(1)
  await page.getByTestId('pkg-toggle-yaml').click()
  const packageValues = [-0.75, 1.25, ...Array(10).fill(0)]
  const editedDoc = parseYaml(await page.locator('#ies-custom-yaml').inputValue())
  expect(editedDoc.predefined_interfaces.electricity_demand).toEqual({ mode: 'monthly', values: packageValues })
  expect(editedDoc.properties.rated_kw.role).toBe('sizing')
  expect(editedDoc.regional_economics['CN-Mainland'].construction[0].linear[0].property).toBe('cop')
  await page.getByTestId('pkg-toggle-yaml').click()
  const savedPackage = page.waitForResponse(
    (response) => response.request().method() === 'POST'
      && response.url().endsWith('/api/ecosystem/device-models/import-package'),
  )
  await page.getByRole('button', { name: /保存到设备库|Save to Library/i }).click()
  const savedPackageResponse = await savedPackage
  expect(savedPackageResponse.status(), await savedPackageResponse.text()).toBe(201)
  await page.getByRole('button', { name: /新建原型|New Prototype/i }).click()
  await page.getByRole('button', { name: /从设备库选择|Pick from Library/i }).click()
  const picker = page.getByRole('dialog')
  await picker.getByRole('textbox').fill(deviceId)
  await picker.getByRole('button', { name: /载入编辑|Load/i }).click()
  await page.getByRole('button', { name: /设备定义|Device Definition/i }).click()
  await page.getByRole('tab', { name: /端口定义|Interfaces/i }).click()
  await expect(modeSelect).toHaveValue('monthly')
  for (let month = 1; month <= 12; month += 1) {
    await expect(page.getByLabel(`electricity_demand month ${month}`, { exact: true }))
      .toHaveValue(String(packageValues[month - 1]))
  }
  await page.getByRole('tab', { name: /默认经济参数|Economics/i }).click()
  await expect(priorBinding).toHaveValue('cop')
  expect(await priorBinding.locator('option').evaluateAll((options) => options.map((option) => (option as HTMLOptionElement).value)))
    .toEqual(['', 'cop', 'rated_kw'])

  const savedArtifact = await savedPackageResponse.json()
  if (savedArtifact.approval_status === 'pending') {
    const administrator = await adminToken(setup.request)
    await requestJson(setup.request, 'POST', `/api/ecosystem/artifacts/${savedArtifact.id}/approve`, {}, administrator)
  }
  await requestJson(page.request, 'POST', `/api/ecosystem/artifacts/${savedArtifact.id}/install`)
  // 设置阶段只克隆经 GUI 保存的原型；模式、月值及经济绑定均操作真实控件。
  await requestJson(page.request, 'PUT', `/api/projects/${project.id}/draft`, {
    commands: [{
      id: uniqueName('clone-monthly'), unit: 'model', type: 'model.clone_prototype',
      payload: { prototype_id: deviceId, name: 'monthly_load' },
    }],
  })
  await page.goto(`/projects/${project.id}/model`)
  await page.getByText('monthly_load', { exact: true }).first().click()
  const mode = page.locator('#mp-source-mode-electricity_demand')
  await expect(mode).toHaveValue('monthly')
  for (let month = 1; month <= 12; month += 1) {
    await expect(page.locator(`#mp-source-monthly-electricity_demand-${month}`))
      .toHaveValue(String(packageValues[month - 1]))
  }
  await mode.selectOption('constant')
  await expect(page.locator('#mp-source-value-electricity_demand')).toHaveValue('-0.75')
  await mode.selectOption('monthly')
  await expect(page.locator('#mp-source-monthly-electricity_demand-12')).toHaveValue('-0.75')
  await mode.selectOption('data')
  await expect(page.getByTestId('mp-source-monthly-electricity_demand')).toHaveCount(0)
  await mode.selectOption('monthly')
  for (let month = 1; month <= 12; month += 1) {
    const input = page.locator(`#mp-source-monthly-electricity_demand-${month}`)
    await input.fill('')
    await input.pressSequentially(String(MONTHLY_VALUES[month - 1]))
    await input.press('Tab')
  }
  await expect.poll(async () => {
    const result = await page.request.get(`/api/projects/${project.id}`)
    const view = await result.json()
    return view.draft.content.model.devices.find((d: any) => d.name === 'monthly_load')
      ?.predefined_interfaces?.electricity_demand
  }).toEqual({ mode: 'monthly', values: MONTHLY_VALUES })
  await page.locator('#mp-device-sidebar-tab-economics').click()
  await expect(priorBinding).toHaveValue('cop')
  expect(await priorBinding.locator('option').evaluateAll((options) => options.map((option) => (option as HTMLOptionElement).value)))
    .toEqual(['', 'cop', 'rated_kw'])
  await priorBinding.selectOption('rated_kw')
  await page.locator('#mp-econ-save').click()
  await expect(page.getByTestId('mp-device-economics')).toContainText(/经济参数已保存|Economics saved/)
  await page.reload({ waitUntil: 'networkidle' })
  await page.getByText('monthly_load', { exact: true }).first().click()
  await expect(mode).toHaveValue('monthly')
  for (let month = 1; month <= 12; month += 1) {
    await expect(page.locator(`#mp-source-monthly-electricity_demand-${month}`))
      .toHaveValue(String(MONTHLY_VALUES[month - 1]))
  }
  await page.locator('#mp-device-sidebar-tab-economics').click()
  await expect(priorBinding).toHaveValue('rated_kw')
  expect(await priorBinding.locator('option').evaluateAll((options) => options.map((option) => (option as HTMLOptionElement).value)))
    .toEqual(['', 'rated_kw'])
  session.assertNoErrors()
  await context.close()
  await setup.close()
})
