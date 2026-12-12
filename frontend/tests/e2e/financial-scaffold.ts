// 1.8.0 E2E 共享脚手架: 项目/地区财税画像/模型(设备内聚 economics)/冻结/配置走公开 API,
// 评价确认/提交/结果查看走 UI。不注入前端状态, 不 mock 求解。

import type { APIRequestContext } from '@playwright/test'
import { cloneAndConfigureDevices, type ClonedDeviceSpec } from './setup/api'

export const APP = process.env.E2E_APP_URL ?? 'http://web:80'

/** 场景: 缺省热泵+热负荷; 'pv_export' 光伏上网+外购热。 */
export type ScaffoldScenario = 'heat_pump' | 'pv_export'

export interface ScaffoldOptions {
  /** 计算配置 outputs(默认 ['solution'])。 */
  outputs?: string[]
  /** planning.constraints 附加项(默认 {})。 */
  planningConstraints?: Record<string, { type: string; expression: string; enabled?: boolean }>
  /** 规划目标覆盖(默认按场景自动生成 1.8.0 表达式)。 */
  planningObjective?: { sense: 'minimize' | 'maximize'; expression: string }
  /** 是否创建电负荷 load1(默认 true); 售热正收益场景可关闭。 */
  includeElectricLoad?: boolean
  /** 场景(默认 'heat_pump'); 'pv_export' 用光伏上网+外购热拓扑。 */
  scenario?: ScaffoldScenario
  /** 覆盖特定设备实例的 economics(null 表示显式清空)。 */
  deviceEconomics?: Record<string, Record<string, unknown> | null>
  /** 覆盖特定设备实例的 kind('existing' | 'new')。 */
  deviceKinds?: Record<string, 'existing' | 'new'>
  /** 追加或覆盖地区 FinanceProfile 的 tax_categories 条目。 */
  extraTaxCategories?: Record<string, unknown>
}

export function financeProfile(
  profileId: string,
  extraTaxCategories: Record<string, unknown> = {},
): Record<string, unknown> {
  return {
    schema: 'ies.finance-profile',
    schema_version: '1.0.0',
    profile: {
      id: profileId,
      region: 'CN-North',
      currency: 'CNY',
      base_year: 2025,
      price_basis: 'tax_inclusive',
    },
    credit_pools: {},
    tax_categories: {
      cap_equip: {
        kind: 'capital',
        display_name: '设备购置',
        vat_rate: { value: '0', unit: '1' },
        deductible_ratio: { value: '1', unit: '1' },
        credit_pool: null,
        depreciation: {
          method: 'straight_line',
          life_years: 15,
          residual_ratio: { value: '0', unit: '1' },
          salvage_recovery: false,
        },
      },
      op_elec: {
        kind: 'operating',
        display_name: '电力购售',
        vat_rate: { value: '0', unit: '1' },
        deductible_ratio: { value: '1', unit: '1' },
        credit_pool: null,
        cit_included: true,
      },
      op_heat: {
        kind: 'operating',
        display_name: '热力购售',
        vat_rate: { value: '0', unit: '1' },
        deductible_ratio: { value: '1', unit: '1' },
        credit_pool: null,
        cit_included: true,
      },
      op_maint: {
        kind: 'operating',
        display_name: '运维服务',
        vat_rate: { value: '0', unit: '1' },
        deductible_ratio: { value: '1', unit: '1' },
        credit_pool: null,
        cit_included: true,
      },
      ...extraTaxCategories,
    },
    surtaxes: {},
    income_tax: {
      enabled: false,
      rate: { value: '0.25', unit: '1' },
      loss_carryforward_years: 5,
      opening_losses: [],
    },
    net_cashflows: {},
    amounts: {},
    cash_movements: {},
    assets: {},
  }
}

function applySpecOverrides(
  specs: ClonedDeviceSpec[],
  opts: ScaffoldOptions,
): ClonedDeviceSpec[] {
  const econOverrides = opts.deviceEconomics ?? {}
  const kindOverrides = opts.deviceKinds ?? {}
  return specs.map((spec) => {
    const next: ClonedDeviceSpec = { ...spec }
    if (spec.name in kindOverrides) next.assetOrigin = kindOverrides[spec.name]
    if (spec.name in econOverrides) next.economics = econOverrides[spec.name]
    return next
  })
}

function heatPumpSpecs(includeElectricLoad: boolean): ClonedDeviceSpec[] {
  return [
    {
      id: 'e2e-dev-grid1',
      prototypeId: 'ies.device.grid_connection',
      name: 'grid1',
      assetOrigin: 'existing',
      propertyValues: { max_import_power_kw: 800, max_export_power_kw: 200 },
      position: { x: 0.0, y: 0.0 },
      economics: {
        energy_tariffs: {
          electricity_import: {
            direction: 'purchase',
            tax_category: 'op_elec',
            aggregation: 'integrate_positive',
            pricing: { kind: 'constant', value: { value: '0.7', unit: 'CNY/kWh' } },
          },
        },
      },
    },
    ...(includeElectricLoad
      ? [
          {
            id: 'e2e-dev-load1',
            prototypeId: 'ies.device.electric_load',
            name: 'load1',
            assetOrigin: 'new' as const,
            propertyValues: { peak_power_kw: 200 },
            predefinedInterfaces: { electricity_demand: { mode: 'constant', value: 50 } },
            position: { x: 2.0, y: 0.0 },
          },
        ]
      : []),
    {
      id: 'e2e-dev-hp1',
      prototypeId: 'ies.device.heat_pump',
      name: 'hp1',
      assetOrigin: 'new',
      propertyValues: { rated_heat_kw: 600, cop: 3.5 },
      position: { x: 1.0, y: 1.0 },
      economics: {
        construction: [
          {
            id: 'heat_pump_unit',
            tax_category: 'cap_equip',
            linear: [
              { property: 'rated_heat_kw', unit_cost: { value: '2800', unit: 'CNY/kW' } },
            ],
          },
        ],
        maintenance: [
          {
            id: 'annual_om',
            kind: 'annual_constant',
            tax_category: 'op_maint',
            property: 'rated_heat_kw',
            unit_cost: { value: '28', unit: 'CNY/kW/a' },
          },
          {
            id: 'running_om',
            kind: 'interface_flow',
            tax_category: 'op_maint',
            interface: 'electricity_in',
            aggregation: 'integrate_positive',
            unit_cost: { value: '0.008', unit: 'CNY/kWh' },
          },
        ],
      },
    },
    {
      id: 'e2e-dev-heatload',
      prototypeId: 'ies.device.heat_load',
      name: 'heatload',
      assetOrigin: 'new',
      predefinedInterfaces: { heat_demand: { mode: 'constant', value: 30 } },
      position: { x: 3.0, y: 1.0 },
    },
  ]
}

function heatPumpExtraCommands(includeElectricLoad: boolean): Array<Record<string, any>> {
  return [
    ...(includeElectricLoad
      ? [
          {
            id: 'e2e-conn-grid-load1', unit: 'model', type: 'model.upsert_connection',
            payload: {
              name: 'c-grid-load1', from_device: 'grid1', from_port: 'electricity_import',
              to_device: 'load1', to_port: 'electricity_in',
            },
          },
        ]
      : []),
    {
      id: 'e2e-conn-grid-hp1', unit: 'model', type: 'model.upsert_connection',
      payload: {
        name: 'c-grid-hp1', from_device: 'grid1', from_port: 'electricity_import',
        to_device: 'hp1', to_port: 'electricity_in',
      },
    },
    {
      id: 'e2e-conn-hp-heat', unit: 'model', type: 'model.upsert_connection',
      payload: {
        name: 'c-hp-heat', from_device: 'hp1', from_port: 'heat_out',
        to_device: 'heatload', to_port: 'heat_in',
      },
    },
    {
      id: 'e2e-calc', unit: 'config', type: 'config.patch',
      payload: {
        mode: 'fixed_operation',
        generator: 'ies.generator.highs_milp@1.3.0',
        solver: 'ies.solver.highs@1.16.1',
        time_axis: { resolution: '1h', start: '2025-01-01T00:00:00Z' },
      },
    },
  ]
}

function pvExportSpecs(): ClonedDeviceSpec[] {
  return [
    {
      id: 'e2e-dev-grid1',
      prototypeId: 'ies.device.grid_connection',
      name: 'grid1',
      assetOrigin: 'existing',
      propertyValues: { max_import_power_kw: 800, max_export_power_kw: 200 },
      position: { x: 0.0, y: 0.0 },
      economics: {
        energy_tariffs: {
          electricity_export: {
            direction: 'sale',
            tax_category: 'op_elec',
            aggregation: 'integrate_positive',
            pricing: { kind: 'constant', value: { value: '0.6', unit: 'CNY/kWh' } },
          },
        },
      },
    },
    {
      id: 'e2e-dev-pv1',
      prototypeId: 'ies.device.pv',
      name: 'pv1',
      assetOrigin: 'new',
      propertyValues: { rated_capacity_kwp: 100 },
      predefinedInterfaces: {
        solar_irradiance: { mode: 'constant', value: 500 },
        ambient_temperature: { mode: 'constant', value: 25 },
      },
      position: { x: 1.0, y: 0.0 },
      economics: {
        construction: [
          {
            id: 'pv_array',
            tax_category: 'cap_equip',
            linear: [
              { property: 'rated_capacity_kwp', unit_cost: { value: '3000', unit: 'CNY/kWp' } },
            ],
          },
        ],
        maintenance: [
          {
            id: 'annual_om',
            kind: 'annual_constant',
            tax_category: 'op_maint',
            property: 'rated_capacity_kwp',
            unit_cost: { value: '30', unit: 'CNY/kWp/a' },
          },
        ],
      },
    },
    {
      id: 'e2e-dev-boiler1',
      prototypeId: 'ies.device.gas_boiler',
      name: 'boiler1',
      assetOrigin: 'existing',
      propertyValues: { rated_heat_kw: 50, thermal_efficiency: 0.9, lhv_kwh_per_m3: 9.97 },
      position: { x: 2.0, y: 1.0 },
      economics: {
        energy_tariffs: {
          heat_out: {
            direction: 'purchase',
            tax_category: 'op_heat',
            aggregation: 'integrate_positive',
            pricing: { kind: 'constant', value: { value: '0.15', unit: 'CNY/kWh' } },
          },
        },
      },
    },
    {
      id: 'e2e-dev-heatload',
      prototypeId: 'ies.device.heat_load',
      name: 'heatload',
      assetOrigin: 'existing',
      propertyValues: { peak_heat_kw: 10 },
      predefinedInterfaces: { heat_demand: { mode: 'constant', value: 10 } },
      position: { x: 3.0, y: 1.0 },
    },
  ]
}

function pvExportExtraCommands(opts: ScaffoldOptions): Array<Record<string, any>> {
  const econOverrides = opts.deviceEconomics ?? {}
  const kindOverrides = opts.deviceKinds ?? {}
  const gasPayload: Record<string, any> = {
    name: 'gassupply',
    asset_origin: kindOverrides.gassupply ?? 'existing',
    names: { 'zh-CN': '测试燃气供给', 'en-US': 'Test Gas Supply' },
    properties: {},
    interfaces: {
      gas_out: {
        type: 'out',
        carrier: 'gas',
        unit: 'm3/h',
        valid_range: { minimum: 0, maximum: 100 },
      },
    },
    equations: { variables: {}, relations: [] },
    predefined_interfaces: {},
    position: { x: 1.0, y: 1.0 },
  }
  if ('gassupply' in econOverrides && econOverrides.gassupply !== null) {
    gasPayload.economics = econOverrides.gassupply
  }
  return [
    { id: 'e2e-dev-gassupply', unit: 'model', type: 'model.upsert_device', payload: gasPayload },
    {
      id: 'e2e-conn-pv-grid', unit: 'model', type: 'model.upsert_connection',
      payload: {
        name: 'c-pv-grid', from_device: 'pv1', from_port: 'electric_out',
        to_device: 'grid1', to_port: 'electricity_export',
      },
    },
    {
      id: 'e2e-conn-gas-boiler', unit: 'model', type: 'model.upsert_connection',
      payload: {
        name: 'c-gas-boiler', from_device: 'gassupply', from_port: 'gas_out',
        to_device: 'boiler1', to_port: 'gas_in',
      },
    },
    {
      id: 'e2e-conn-boiler-heat', unit: 'model', type: 'model.upsert_connection',
      payload: {
        name: 'c-boiler-heat', from_device: 'boiler1', from_port: 'heat_out',
        to_device: 'heatload', to_port: 'heat_in',
      },
    },
    {
      id: 'e2e-calc', unit: 'config', type: 'config.patch',
      payload: {
        mode: 'fixed_operation',
        generator: 'ies.generator.highs_milp@1.3.0',
        solver: 'ies.solver.highs@1.16.1',
        time_axis: { resolution: '1h', start: '2025-01-01T00:00:00Z' },
      },
    },
  ]
}

export async function scaffoldProject(
  requestJson: (
    api: APIRequestContext,
    method: string,
    url: string,
    body: unknown,
    token: string,
  ) => Promise<any>,
  api: APIRequestContext,
  token: string,
  projectName: string,
  profileId: string,
  opts: ScaffoldOptions = {},
): Promise<number> {
  const scenario: ScaffoldScenario = opts.scenario ?? 'heat_pump'
  const created = await requestJson(api, 'POST', '/api/projects', {
    name: projectName,
    baseline_resolution: '1h',
    baseline_start_year: 2025,
    baseline_scenario_mode: 'single',
  }, token)
  const pid: number = created.project?.id ?? created.id
  const profile = financeProfile(profileId, opts.extraTaxCategories ?? {})
  await requestJson(api, 'POST', '/api/finance-profiles', {
    finance_profile: profile,
  }, token)
  await requestJson(api, 'PUT', `/api/projects/${pid}/finance-profile`, {
    profile_ref: { id: profileId },
  }, token)

  const includeElectricLoad = opts.includeElectricLoad !== false
  const baseSpecs = scenario === 'pv_export'
    ? pvExportSpecs()
    : heatPumpSpecs(includeElectricLoad)
  const specs = applySpecOverrides(baseSpecs, opts)
  const extraCmds = scenario === 'pv_export'
    ? pvExportExtraCommands(opts)
    : heatPumpExtraCommands(includeElectricLoad)
  const rev = await cloneAndConfigureDevices(api, pid, token, specs, () => extraCmds)

  await requestJson(api, 'PUT', `/api/projects/${pid}/planning-config`, {
    planning_config: scenario === 'pv_export'
      ? {
        objective: opts.planningObjective ?? { sense: 'maximize', expression: 'system.after_tax_npv' },
        variables: {
          pv_cap: {
            device_ref: 'pv1', parameter: 'rated_capacity_kwp',
            lower_bound: '50', upper_bound: '200', unit: 'kWp',
          },
        },
        constraints: opts.planningConstraints ?? {},
      }
      : {
        objective: opts.planningObjective ?? {
          sense: 'minimize',
          expression: 'grid1__electricity_import__energy_purchase + hp1__construction + hp1__maintenance',
        },
        variables: {
          hp_cap: {
            device_ref: 'hp1', parameter: 'rated_heat_kw',
            lower_bound: '50', upper_bound: '1000', unit: 'kW',
          },
        },
        constraints: opts.planningConstraints ?? {},
      },
    expected_revision: null,
  }, token)
  await requestJson(api, 'POST', `/api/projects/${pid}/versions`, {
    name: '计算基线', reason: 'snapshot_freeze', expected_revision: rev,
  }, token)
  const ds = await requestJson(api, 'POST', `/api/projects/${pid}/datasets`, {
    name: 'e2e-sample',
  }, token)
  const dsid: number = ds.dataset?.id ?? ds.id
  await requestJson(
    api, 'POST', `/api/projects/${pid}/datasets/${dsid}/sample?resolution=1h`, {}, token,
  )
  await requestJson(api, 'POST', `/api/projects/${pid}/validation/baseline-confirm`, {
    assumptions: {},
  }, token)
  const outputs = opts.outputs ?? ['solution']
  await requestJson(api, 'PUT', `/api/projects/${pid}/config`, {
    calculation_config: {
      schema: 'ies.calculation-config',
      schema_version: '1.0.0',
      mode: 'planning',
      predictions: [],
      generator: 'ies.generator.highs_milp@1.3.0',
      solver: 'ies.solver.highs@1.16.1',
      algorithm: null,
      evaluators: outputs.includes('solution')
        ? [{ evaluator: 'ies.evaluator.finance@1.2.0', parameters: {} }]
        : [],
      precision: 'medium',
      time_limit_seconds: 600,
      options: {},
      seed: null,
      outputs,
    },
    expected_revision: null,
  }, token)
  return pid
}
