// QA-E2E-01 前置造数 API 客户端(13.2: 仅用于测试环境前置造数和结束清理,
// 与被测 UI 动作严格隔离; 每个场景使用独立用户/项目/幂等键)。

import type { APIRequestContext } from '@playwright/test'

export interface CreatedUser {
  id: number
  username: string
  password: string
}

export interface CreatedProject {
  id: number
  name: string
}

const BASE = process.env.E2E_APP_URL ?? 'http://web:80'

/** 通用 JSON 请求(带可选 bearer token)。 */
export async function requestJson(
  ctx: APIRequestContext,
  method: 'GET' | 'POST' | 'PUT' | 'DELETE',
  path: string,
  body?: unknown,
  token?: string,
): Promise<any> {
  const res = await ctx.fetch(`${BASE}${path}`, {
    method,
    headers: {
      'Content-Type': 'application/json',
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
    },
    data: body === undefined ? undefined : JSON.stringify(body),
  })
  const text = await res.text()
  let json: any = null
  try {
    json = text ? JSON.parse(text) : null
  } catch {
    json = null
  }
  if (!res.ok()) {
    throw new Error(
      `${method} ${path} -> ${res.status()}: ${text.slice(0, 500)}`,
    )
  }
  return json
}

/**
 * 登录获取 token(前置造数阶段使用; 被测 UI 流程不用)。
 */
export async function loginToken(ctx: APIRequestContext, username: string, password: string): Promise<string> {
  const res = await requestJson(ctx, 'POST', '/api/auth/login', { username, password })
  if (!res?.token) throw new Error(`login(${username}) 未返回 token`)
  return res.token
}

/**
 * 创建独立用户(engineer 角色; 默认可直接登录)。
 * 注册开关默认关闭: 先用管理员开启(幂等), 注册成功即视为造数完成。
 * @param opts.forceChange 为 true 时额外调用管理员重置密码(requires_change=True,
 *   首登强制改密), 返回密码为临时密码。
 */
export async function createEngineer(
  ctx: APIRequestContext,
  username: string,
  password: string,
  opts: { forceChange?: boolean } = {},
): Promise<CreatedUser> {
  const token = await adminToken(ctx)
  // 注册开关幂等开启(注册端点仅工程师, 不影响其他验收)
  await requestJson(ctx, 'PUT', '/api/auth/settings', { registration_enabled: true }, token)
  const res = await requestJson(ctx, 'POST', '/api/auth/register', {
    username,
    password,
    display_name: username,
  }, token)
  const created: CreatedUser = { id: res.id, username, password }
  if (opts.forceChange) {
    // 管理员重置密码 → requires_change=True(首登强制改密验收用)
    await requestJson(ctx, 'POST', `/api/auth/users/${res.id}/reset-password`, {
      new_password: password,
    }, token)
  }
  return created
}

/** 管理员登录(RR-P2-11: 每次实时登录, 不缓存模块级 token)。

 * 模块级缓存曾导致跨场景失效: 场景 7 在 UI 中登录同一管理员会顶掉
 * 先前 API 会话缓存的 token, 后续场景用旧 token 请求即 401。
 * 每次造数使用生命周期明确的独立会话(loginToken 已处理 takeover 确认),
 * UI 登录场景之前无需手动登出 —— 新会话确认接管即自然失效旧会话。
 */
export async function adminToken(ctx: APIRequestContext): Promise<string> {
  return loginToken(ctx, 'admin', process.env.E2E_ADMIN_PASSWORD ?? 'Iesplan-Admin-2026!')
}

/** 创建项目(所有者 = 指定用户)。 */
export async function createProject(
  ctx: APIRequestContext,
  userToken: string,
  name: string,
  description = 'QA-E2E 前置造数项目',
): Promise<CreatedProject> {
  const res = await requestJson(ctx, 'POST', '/api/projects', {
    name,
    description,
    baseline_resolution: '1h',
    baseline_start_year: 2026,
    baseline_scenario_mode: 'single',
  }, userToken)
  return { id: res.project.id, name: res.project.name }
}

/** 删除用户及其项目(管理员)。 */
export async function deleteUser(ctx: APIRequestContext, userId: number): Promise<void> {
  const adminTok = await adminToken(ctx)
  await requestJson(ctx, 'DELETE', `/api/auth/users/${userId}`, undefined, adminTok)
}

/** 删除项目(所有者或管理员)。 */
export async function deleteProject(
  ctx: APIRequestContext,
  projectId: number,
  userToken?: string,
): Promise<void> {
  await requestJson(ctx, 'DELETE', `/api/projects/${projectId}`, undefined, userToken ?? (await adminToken(ctx)))
}

export interface ClonedDeviceSpec {
  id?: string
  prototypeId: string
  name: string
  assetOrigin?: 'existing' | 'new'
  position?: { x: number; y: number }
  propertyValues?: Record<string, unknown>
  predefinedInterfaces?: Record<string, Record<string, unknown>>
  economics?: Record<string, unknown> | null
}

/** 从原型列表构造 Copy-on-Drop 克隆并合并字段覆盖（保留 unit/valid_range 等自包含元数据）。 */
export async function cloneAndConfigureDevices(
  ctx: APIRequestContext,
  projectId: number,
  userToken: string,
  specs: ClonedDeviceSpec[],
  buildExtraCommands?: (clonedDevicesByName: Record<string, Record<string, any>>) => Array<Record<string, any>>,
): Promise<number> {
  const view1 = await requestJson(ctx, 'GET', `/api/projects/${projectId}`, undefined, userToken)
  let rev: number = view1.draft.revision
  if (specs.length > 0) {
    const cloneCmds = specs.map((spec, idx) => ({
      id: spec.id ?? `e2e-clone-${spec.name}-${idx}`,
      unit: 'model',
      type: 'model.clone_prototype',
      payload: {
        prototype_id: spec.prototypeId,
        name: spec.name,
        ...(spec.assetOrigin ? { asset_origin: spec.assetOrigin } : {}),
        ...(spec.position ? { position: spec.position } : {}),
      },
    }))
    const put1 = await requestJson(ctx, 'PUT', `/api/projects/${projectId}/draft`, {
      expected_revision: rev,
      commands: cloneCmds,
    }, userToken)
    rev = put1.revision
  }
  const view2 = await requestJson(ctx, 'GET', `/api/projects/${projectId}`, undefined, userToken)
  const rawDevices = view2.draft?.content?.model?.devices ?? []
  const byName: Record<string, Record<string, any>> = {}
  for (const dev of Array.isArray(rawDevices) ? rawDevices : Object.values(rawDevices)) {
    if (dev && typeof dev.name === 'string') byName[dev.name] = dev as Record<string, any>
  }

  const updateCmds: Array<Record<string, any>> = []
  for (const spec of specs) {
    const existing = byName[spec.name]
    if (!existing) throw new Error(`克隆后未找到设备节点: ${spec.name}`)
    const payload: Record<string, any> = { name: spec.name }
    let changed = false
    if (spec.propertyValues && Object.keys(spec.propertyValues).length > 0) {
      const nextProps: Record<string, any> = { ...(existing.properties ?? {}) }
      for (const [key, val] of Object.entries(spec.propertyValues)) {
        const cur = nextProps[key]
        if (!cur || typeof cur !== 'object') {
          throw new Error(`设备 ${spec.name} 缺少属性 ${key}`)
        }
        nextProps[key] = { ...cur, value: val }
      }
      payload.properties = nextProps
      changed = true
    }
    if (spec.predefinedInterfaces && Object.keys(spec.predefinedInterfaces).length > 0) {
      payload.predefined_interfaces = {
        ...(existing.predefined_interfaces ?? {}),
        ...spec.predefinedInterfaces,
      }
      changed = true
    }
    if (spec.economics !== undefined) {
      payload.economics = spec.economics
      changed = true
    }
    if (changed) {
      updateCmds.push({
        id: `e2e-patch-${spec.name}`,
        unit: 'model',
        type: 'model.upsert_device',
        payload,
      })
    }
  }
  const extra = buildExtraCommands ? buildExtraCommands(byName) : []
  const allFollowUp = [...updateCmds, ...extra]
  if (allFollowUp.length > 0) {
    const put2 = await requestJson(ctx, 'PUT', `/api/projects/${projectId}/draft`, {
      expected_revision: view2.draft.revision,
      commands: allFollowUp,
    }, userToken)
    rev = put2.revision
  }
  return rev
}

/** 按设备名更新既有自包含节点字段（保留未修改的 properties/interfaces/equations）。 */
export async function patchDeviceNode(
  ctx: APIRequestContext,
  projectId: number,
  userToken: string,
  deviceName: string,
  patch: {
    assetOrigin?: 'existing' | 'new'
    propertyValues?: Record<string, unknown>
    predefinedInterfaces?: Record<string, Record<string, unknown>>
    economics?: Record<string, unknown> | null
    commandId?: string
  },
): Promise<number> {
  const view = await requestJson(ctx, 'GET', `/api/projects/${projectId}`, undefined, userToken)
  const rawDevices = view.draft?.content?.model?.devices ?? []
  const existing = (Array.isArray(rawDevices) ? rawDevices : Object.values(rawDevices)).find(
    (d: any) => d?.name === deviceName,
  ) as Record<string, any> | undefined
  if (!existing) throw new Error(`未找到设备节点: ${deviceName}`)
  const payload: Record<string, any> = { name: deviceName }
  if (patch.assetOrigin) payload.asset_origin = patch.assetOrigin
  if (patch.propertyValues) {
    const nextProps: Record<string, any> = { ...(existing.properties ?? {}) }
    for (const [key, val] of Object.entries(patch.propertyValues)) {
      const cur = nextProps[key]
      if (!cur || typeof cur !== 'object') throw new Error(`设备 ${deviceName} 缺少属性 ${key}`)
      nextProps[key] = { ...cur, value: val }
    }
    payload.properties = nextProps
  }
  if (patch.predefinedInterfaces) {
    payload.predefined_interfaces = {
      ...(existing.predefined_interfaces ?? {}),
      ...patch.predefinedInterfaces,
    }
  }
  if (patch.economics !== undefined) {
    payload.economics = patch.economics
  }
  const put = await requestJson(ctx, 'PUT', `/api/projects/${projectId}/draft`, {
    expected_revision: view.draft.revision,
    commands: [{
      id: patch.commandId ?? `e2e-patch-${deviceName}`,
      unit: 'model',
      type: 'model.upsert_device',
      payload,
    }],
  }, userToken)
  return put.revision
}

/**
 * 通过 API 构造最小可校验模型(电网→电负荷/热泵、热泵→热负荷):
 * 避开画布拖放/连线 UI(连线手势由建模专项验收覆盖),
 * 供任务提交/结果/导出流程场景使用。
 */
export async function buildMinimalModel(
  ctx: APIRequestContext,
  projectId: number,
  userToken: string,
): Promise<void> {
  const nameOf = (keyword: string) => `E2E ${keyword}`
  const keywords = [
    'grid_connection',
    'electric_load',
    'heat_pump',
    'heat_load',
    'electric_chiller',
    'cooling_load',
  ]
  const specs: ClonedDeviceSpec[] = keywords.map((kw) => ({
    id: `e2e-dev-${kw}`,
    prototypeId: `ies.device.${kw}`,
    name: nameOf(kw),
    economics: null,
  }))

  await cloneAndConfigureDevices(ctx, projectId, userToken, specs, (byName) => {
    const portNameOf = (keyword: string, carrier: string, direction: string): string => {
      const dev = byName[nameOf(keyword)]
      const interfaces = (dev?.interfaces ?? {}) as Record<string, Record<string, any>>
      const found = Object.entries(interfaces).find(
        ([, spec]) => spec?.carrier === carrier && spec?.type === direction,
      )
      if (!found) throw new Error(`未找到端口 ${keyword}/${carrier}/${direction}`)
      return found[0]
    }
    const connect = (fromKw: string, fromCarrier: string, toKw: string, toCarrier: string) => {
      const from = nameOf(fromKw)
      const to = nameOf(toKw)
      const fromPort = portNameOf(fromKw, fromCarrier, 'out')
      const toPort = portNameOf(toKw, toCarrier, 'in')
      return {
        id: `e2e-conn-${fromKw}-${toKw}`,
        unit: 'model',
        type: 'model.upsert_connection',
        payload: {
          name: `${from}.${fromPort}->${to}.${toPort}`,
          from_device: from,
          from_port: fromPort,
          to_device: to,
          to_port: toPort,
        },
      }
    }
    return [
      connect('grid_connection', 'electricity', 'electric_load', 'electricity'),
      connect('grid_connection', 'electricity', 'heat_pump', 'electricity'),
      connect('grid_connection', 'electricity', 'electric_chiller', 'electricity'),
      connect('heat_pump', 'heat', 'heat_load', 'heat'),
      connect('electric_chiller', 'cool', 'cooling_load', 'cool'),
    ]
  })
}

/** 会话可用性自检: 未登录访问公开页应可读, 受保护页应跳登录。 */
export async function probeSession(ctx: APIRequestContext): Promise<void> {
  const res = await ctx.fetch(`${BASE}/api/auth/public-settings`)
  if (!res.ok()) {
    throw new Error(`public-settings 不可用: ${res.status()} ${(await res.text()).slice(0, 300)}`)
  }
}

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
    finance_profile: financeProfile(profileId),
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
    generator: 'ies.generator.highs_milp@1.3.0',
    solver: 'ies.solver.highs@1.16.1',
    time_axis: { resolution: '1h', start: '2025-01-01T00:00:00Z' },
  },
}

/** 1.8.0 地区通用财务画像(与后端契约测试同构, id 按运行唯一)。 */
function financeProfile(profileId: string): Record<string, unknown> {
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
      op_maint: {
        kind: 'operating',
        display_name: '运维服务',
        vat_rate: { value: '0', unit: '1' },
        deductible_ratio: { value: '1', unit: '1' },
        credit_pool: null,
        cit_included: true,
      },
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

