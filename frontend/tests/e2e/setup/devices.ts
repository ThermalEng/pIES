import type { APIRequestContext } from '@playwright/test'
import { requestJson } from './api'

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
  const defaultSizingByKeyword: Record<string, Record<string, number>> = {
    grid_connection: { max_import_power_kw: 5000, max_export_power_kw: 5000 },
    heat_pump: { rated_heat_kw: 1000 },
    electric_chiller: { rated_cooling_kw: 1000 },
  }
  const specs: ClonedDeviceSpec[] = keywords.map((kw) => ({
    id: `e2e-dev-${kw}`,
    prototypeId: `ies.device.${kw}`,
    name: nameOf(kw),
    ...(defaultSizingByKeyword[kw] ? { propertyValues: defaultSizingByKeyword[kw] } : {}),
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
