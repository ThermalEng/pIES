import type { APIRequestContext } from '@playwright/test'
import { requestJson } from './api'
import { cloneAndConfigureDevices } from './devices'
import { baseFinanceProfile } from './finance'

export const OFFICIAL_GENERATOR = 'ies.generator.highs_milp@1.4.0'
export const OFFICIAL_FINANCE_EVALUATOR = 'ies.evaluator.finance@1.3.0'

/** 装配就绪(API 造数): 显式计算声明 + 储能设备 + 财务画像引用 + 规划配置(1.9.0 自包含原型节点)。 */
export async function seedAssembly(
  request: APIRequestContext, projectId: number, token: string, profileId: string,
): Promise<void> {
  await cloneAndConfigureDevices(
    request,
    projectId,
    token,
    [
      {
        id: 'c-bat1',
        prototypeId: 'ies.device.battery',
        name: 'bat1',
        assetOrigin: 'new',
        propertyValues: { capacity_kwh: 200, rated_power_kw: 100 },
        position: { x: 1, y: 1 },
        economics: null,
      },
    ],
    (byName) => [
      EXPLICIT_CALC_PATCH,
      {
        id: 'c-dem-electric',
        unit: 'model',
        type: 'model.upsert_device',
        payload: {
          name: 'E2E electric_load',
          predefined_interfaces: {
            ...(byName['E2E electric_load']?.predefined_interfaces ?? {}),
            electricity_demand: { mode: 'constant', value: 50 },
          },
        },
      },
      {
        id: 'c-dem-heat',
        unit: 'model',
        type: 'model.upsert_device',
        payload: {
          name: 'E2E heat_load',
          predefined_interfaces: {
            ...(byName['E2E heat_load']?.predefined_interfaces ?? {}),
            heat_demand: { mode: 'constant', value: 30 },
          },
        },
      },
      {
        id: 'c-dem-cool',
        unit: 'model',
        type: 'model.upsert_device',
        payload: {
          name: 'E2E cooling_load',
          predefined_interfaces: {
            ...(byName['E2E cooling_load']?.predefined_interfaces ?? {}),
            cool_demand: { mode: 'constant', value: 20 },
          },
        },
      },
    ],
  )
  await requestJson(request, 'POST', '/api/finance-profiles', {
    finance_profile: baseFinanceProfile(profileId),
  }, token)
  await requestJson(request, 'PUT', `/api/projects/${projectId}/finance-profile`, {
    profile_ref: { id: profileId },
  }, token)
  await requestJson(request, 'PUT', `/api/projects/${projectId}/planning-config`, {
    planning_config: PLANNING_PAYLOAD,
    expected_revision: null,
  }, token)
}

/** 现行装配边界要求的显式计算声明(与后端契约测试同值, 经 draft 命令声明)。 */
const EXPLICIT_CALC_PATCH = {
  id: 'c-calc',
  unit: 'config',
  type: 'config.patch',
  payload: {
    mode: 'fixed_operation',
    generator: OFFICIAL_GENERATOR,
    solver: 'ies.solver.highs@1.16.1',
    time_axis: { resolution: '1h', start: '2025-01-01T00:00:00Z' },
  },
}

/** 规划配置(单变量, 与后端契约测试同构)。 */
const PLANNING_PAYLOAD = {
  objective: { sense: 'minimize', expression: '0' },
  variables: {
    cap: {
      device_ref: 'bat1',
      parameter: 'capacity_kwh',
      lower_bound: '0',
      upper_bound: '1000',
      unit: 'kWh',
    },
  },
  constraints: {},
}
