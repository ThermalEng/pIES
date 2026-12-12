/**
 * 建模画布领域逻辑（1.9.0 自包含原型节点，纯函数无 React 依赖）。
 *
 * - 画布端口句柄直接从节点自身 `interfaces` 派生，彻底摆脱外部设备目录/类型注册表；
 * - 删除或卸载设备库中的原型，不影响项目草稿内既有节点与连线；
 * - 连接兼容校验：载能一致且 out → in，禁止自连接与重复连接；
 * - 布局坐标与拓扑分离（localStorage + 命令 position）。
 */

import type {
  Connection,
  Device,
  DeviceCategory,
  DeviceEconomics,
  DeviceEquationsSpec,
  DeviceInterfaceSpec,
  DeviceKind,
  DevicePropertySpec,
  EnergyCarrier,
  SourcePrototypeRef,
} from '../../types'

export const DEVICE_CATEGORIES: readonly DeviceCategory[] = [
  'generation',
  'conversion',
  'storage',
  'boundary',
  'load',
  'network',
] as const

export interface LocalDevice {
  /** 本地 id 即设备名(2.0 名键唯一事实; 改名即换键, 调用方同步连接引用与布局)。 */
  id: string
  /** 仅用于编辑会话，重命名时保持不变。 */
  editorId: symbol
  kind: DeviceKind
  name: string
  names?: Record<string, string>
  sourcePrototype?: SourcePrototypeRef | null
  properties: Record<string, DevicePropertySpec>
  interfaces: Record<string, DeviceInterfaceSpec>
  equations: DeviceEquationsSpec
  predefinedInterfaces: Record<string, unknown>
  economics?: DeviceEconomics | null
  extensions?: Record<string, unknown>
  position: { x: number; y: number }
}

export interface PortDef {
  /** 节点自包含接口名；同载能多端口按 name 区分。 */
  name: string
  carrier: EnergyCarrier
  direction: 'in' | 'out'
}

export interface LocalConnection {
  /** 本地 id 即服务端连接名(2.0 名键)。 */
  id: string
  fromDeviceId: string
  /** 端口句柄 id, 形如 `{carrier}:{direction}:{name}`。 */
  fromHandle: string
  toDeviceId: string
  toHandle: string
  carrier: EnergyCarrier
}

const LOCAL_PREFIX = 'd_'
let idCounter = 0

/** 生成本地临时 ID。 */
export function localId(): string {
  idCounter += 1
  return `${LOCAL_PREFIX}${Date.now().toString(36)}_${idCounter.toString(36)}`
}

export function handleId(name: string, carrier: EnergyCarrier, direction: 'in' | 'out'): string {
  return `${carrier}:${direction}:${name}`
}

export function parseHandle(
  handle: string,
): { carrier: EnergyCarrier; direction: 'in' | 'out'; name: string } | null {
  const parts = handle.split(':')
  if (parts.length < 3) return null
  const carrier = parts[0]
  const direction = parts[1] as 'in' | 'out'
  if (!carrier) return null
  if (direction !== 'in' && direction !== 'out') return null
  const name = parts.slice(2).join(':')
  if (!name) return null
  return { carrier, direction, name }
}

/**
 * 从节点自包含 `interfaces` 派生画布连接句柄（in / out / bidirectional；
 * predefined 与 blind 严禁暴露为连接句柄）。
 */
export function derivePorts(
  source:
    | Pick<LocalDevice, 'interfaces' | 'properties' | 'sourcePrototype'>
    | Pick<Device, 'interfaces' | 'properties' | 'source_prototype'>
    | Record<string, DeviceInterfaceSpec>,
): PortDef[] {
  const isNodeLike =
    typeof source === 'object' &&
    source !== null &&
    'interfaces' in source &&
    typeof (source as { interfaces?: unknown }).interfaces === 'object' &&
    !('type' in (source as { interfaces: Record<string, unknown> }).interfaces)

  const interfaces: Record<string, DeviceInterfaceSpec> = isNodeLike
    ? ((source as { interfaces: Record<string, DeviceInterfaceSpec> }).interfaces ?? {})
    : (source as Record<string, DeviceInterfaceSpec>)
  const properties = isNodeLike
    ? ((source as { properties?: Record<string, DevicePropertySpec> }).properties ?? {})
    : {}
  const nodeRef = source as {
    sourcePrototype?: { id?: string } | null
    source_prototype?: { id?: string } | null
  }
  const protoId = isNodeLike
    ? (nodeRef.sourcePrototype?.id ?? nodeRef.source_prototype?.id)
    : undefined
  const modeVal = properties?.mode?.value
  const mode = typeof modeVal === 'string' ? modeVal : ''

  const ports: PortDef[] = []
  for (const [name, spec] of Object.entries(interfaces)) {
    if (!spec || typeof spec !== 'object') continue
    if (protoId === 'ies.device.heat_pump') {
      if (mode === 'heating' && spec.carrier === 'cool') continue
      if (mode === 'cooling' && spec.carrier === 'heat') continue
    }
    if (spec.type === 'bidirectional') {
      ports.push({ name, carrier: spec.carrier, direction: 'in' })
      ports.push({ name, carrier: spec.carrier, direction: 'out' })
    } else if (spec.type === 'in') {
      ports.push({ name, carrier: spec.carrier, direction: 'in' })
    } else if (spec.type === 'out') {
      ports.push({ name, carrier: spec.carrier, direction: 'out' })
    }
  }
  return ports
}

export type IncompatReason = 'type' | 'direction' | 'same_device' | 'duplicate'

export interface Compatibility {
  ok: boolean
  reason: IncompatReason | null
}

export function checkConnection(
  fromDevice: LocalDevice,
  fromPort: PortDef,
  toDevice: LocalDevice,
  toPort: PortDef,
  existing: LocalConnection[],
): Compatibility {
  if (fromDevice.id === toDevice.id) {
    return { ok: false, reason: 'same_device' }
  }
  if (fromPort.carrier !== toPort.carrier) {
    return { ok: false, reason: 'type' }
  }
  if (fromPort.direction !== 'out' || toPort.direction !== 'in') {
    return { ok: false, reason: 'direction' }
  }
  const fromHandle = handleId(fromPort.name, fromPort.carrier, fromPort.direction)
  const toHandle = handleId(toPort.name, toPort.carrier, toPort.direction)
  const dup = existing.some(
    (c) =>
      (c.fromDeviceId === fromDevice.id && c.fromHandle === fromHandle && c.toDeviceId === toDevice.id && c.toHandle === toHandle) ||
      (c.fromDeviceId === toDevice.id && c.fromHandle === toHandle && c.toDeviceId === fromDevice.id && c.toHandle === fromHandle),
  )
  if (dup) {
    return { ok: false, reason: 'duplicate' }
  }
  return { ok: true, reason: null }
}

export function carrierLabelKey(carrier: EnergyCarrier): string | null {
  switch (carrier) {
    case 'electricity':
      return 'ies.modeling.port_electric'
    case 'heat':
      return 'ies.modeling.port_thermal'
    case 'cool':
      return 'ies.modeling.port_cooling'
    case 'gas':
      return 'ies.modeling.port_fuel'
    case 'solar':
      return 'port.solar'
    case 'environment':
      return 'port.environment'
    default:
      return null
  }
}

/** 容量展示参数键: 优先 rated_ > installed_ > max_ > peak_ > capacity_ 前缀。 */
export function capacityPropertyKey(properties: Record<string, DevicePropertySpec>): string | null {
  const keys = Object.keys(properties)
  const pref = ['rated_', 'installed_', 'max_', 'peak_', 'capacity_']
  for (const p of pref) {
    const hit = keys.find((k) => k.startsWith(p))
    if (hit) return hit
  }
  return keys.length > 0 ? keys[0] : null
}

/** 从自包含属性映射取有限数值。 */
export function propertyNumber(properties: Record<string, DevicePropertySpec>, key: string): number | null {
  const spec = properties[key]
  const value = spec?.value
  if (typeof value === 'number' && Number.isFinite(value)) return value
  if (typeof value === 'string' && value.trim() !== '') {
    const n = Number(value)
    if (Number.isFinite(n)) return n
  }
  return null
}

export function localizedNodeTitle(
  device: Pick<LocalDevice, 'name' | 'names' | 'sourcePrototype'>,
  locale: 'zh' | 'en',
): string {
  const names = device.names
  if (names) {
    const picked = locale === 'zh' ? names['zh-CN'] ?? names['en-US'] : names['en-US'] ?? names['zh-CN']
    if (typeof picked === 'string' && picked.trim()) return picked.trim()
  }
  if (device.sourcePrototype?.id) {
    return device.sourcePrototype.id
  }
  return device.name
}

/** 1.9.0 草稿自包含设备条目 → 本地设备节点。 */
export function deviceFromDraft(
  device: Device,
  fallbackPosition: { x: number; y: number },
): LocalDevice {
  return {
    id: device.name,
    editorId: Symbol(),
    kind: device.asset_origin ?? device.kind ?? 'new',
    name: device.name,
    ...(device.names !== undefined ? { names: device.names } : {}),
    ...(device.source_prototype !== undefined ? { sourcePrototype: device.source_prototype } : {}),
    properties: device.properties ?? {},
    interfaces: device.interfaces ?? {},
    equations: device.equations ?? { variables: {}, relations: [] },
    predefinedInterfaces: device.predefined_interfaces ?? {},
    ...(device.economics !== undefined ? { economics: device.economics } : {}),
    ...(device.extensions !== undefined ? { extensions: device.extensions } : {}),
    position: fallbackPosition,
  }
}

function findNodePortDef(device: LocalDevice, portName: string, direction: 'in' | 'out'): PortDef | null {
  return derivePorts(device).find((p) => p.name === portName && p.direction === direction) ?? null
}

/** 草稿连接条目 → 本地连接(端点名直接从节点自包含 interfaces 解析; 不依赖全局目录)。 */
export function connectionFromDraft(
  conn: Connection,
  deviceByName: Map<string, LocalDevice>,
): LocalConnection | null {
  const fromDevice = deviceByName.get(conn.from_device)
  const toDevice = deviceByName.get(conn.to_device)
  if (!fromDevice || !toDevice) return null
  const fromDef = findNodePortDef(fromDevice, conn.from_port, 'out')
  const toDef = findNodePortDef(toDevice, conn.to_port, 'in')
  if (!fromDef || !toDef || fromDef.carrier !== toDef.carrier) return null
  return {
    id: conn.name,
    fromDeviceId: fromDevice.id,
    fromHandle: handleId(fromDef.name, fromDef.carrier, 'out'),
    toDeviceId: toDevice.id,
    toHandle: handleId(toDef.name, toDef.carrier, 'in'),
    carrier: fromDef.carrier,
  }
}

const LAYOUT_KEY_PREFIX = 'iesplan.model.layout.'

export function layoutStorageKey(projectId: number): string {
  return `${LAYOUT_KEY_PREFIX}${projectId}`
}

export function loadLayout(projectId: number): Record<string, { x: number; y: number }> {
  try {
    const raw = window.localStorage.getItem(layoutStorageKey(projectId))
    if (!raw) return {}
    const parsed = JSON.parse(raw) as Record<string, { x: number; y: number }>
    if (typeof parsed !== 'object' || parsed === null) return {}
    const out: Record<string, { x: number; y: number }> = {}
    for (const [key, pos] of Object.entries(parsed)) {
      if (pos && typeof pos.x === 'number' && typeof pos.y === 'number' && Number.isFinite(pos.x) && Number.isFinite(pos.y)) {
        out[key] = { x: pos.x, y: pos.y }
      }
    }
    return out
  } catch {
    return {}
  }
}

export function saveLayout(projectId: number, layout: Record<string, { x: number; y: number }>): void {
  try {
    window.localStorage.setItem(layoutStorageKey(projectId), JSON.stringify(layout))
  } catch {
    // 隐私模式忽略
  }
}

export function copyLayout(sourceProjectId: number, targetProjectId: number): void {
  const layout = loadLayout(sourceProjectId)
  if (Object.keys(layout).length > 0) {
    saveLayout(targetProjectId, layout)
  }
}
