/**
 * 计算配置（CalculationConfig）纯 Schema 驱动参数绑定辅助函数（零 React / 网络依赖）。
 *
 * 严格遵循 ADR-0022 与通用评价器原则：
 * - 零插件 ID / 指标 ID / 业务字段名硬编码；
 * - 全部下拉过滤、乘积量纲校验与预设 Copy-on-Pick 均严格从 `parameters_schema`、
 *   `factor_presets`、`parameter_presets` 及当前项目草稿设备与数据集元数据推导；
 * - `evaluator` / `algorithm` 的 `factor_reference` 与 `data_reference` 严禁选择 `data_raw`。
 */

import type { Dataset, DatasetVersion, Device } from '../../types'
import {
  collectSelectableColumns,
  factorUnitCompatible,
  unitsCompatible,
} from '../datasets/generatorDag'
import type { SelectableColumnOption } from '../datasets/generatorDag'
import type { PluginFactorPresetDto } from './contracts'

export const COMPUTATION_ALLOWED_SERIES_MODES: readonly string[] = [
  'data_repeat',
  'data_full',
  'price_series',
]

export interface ProjectReferenceConstraint {
  kind: 'device' | 'device_interface'
  allowedCategories: string[]
  allowedAssetOrigins: string[]
  allowedInterfaceTypes: string[]
  allowedCarriers: string[]
  unitCompatibleWith: string | null
  uniqueTargets: boolean
}

export interface FactorReferenceConstraint {
  portField: string
  portAggregation: 'integrate_step' | 'sum_step'
  productUnitCompatibleWith: string
  allowedModes: string[]
}

export interface ComputationDataReferenceConstraint {
  allowedModes: string[]
  unitCompatibleWith: string[]
}

export interface ProjectDeviceOption {
  instanceId: string
  displayName: string
  category: string | null
  assetOrigin: string
}

export interface ProjectPortOption {
  instanceId: string
  deviceDisplayName: string
  interfaceId: string
  interfaceType: string
  carrier: string
  unit: string | null
  category: string | null
  assetOrigin: string
}

export interface BoundPortInfo {
  instanceId: string
  interfaceId: string
  carrier: string
  unit: string | null
  interfaceType: string
}

function isPlainObject(v: unknown): v is Record<string, unknown> {
  return v !== null && typeof v === 'object' && !Array.isArray(v)
}

/** 统一读取项目视图给出的装配实例引用 ref（回退 name 仅用于缺省 ref 的静态夹具）。 */
export function deviceAssemblyRef(dev: Pick<Device, 'name' | 'ref'>): string {
  return typeof dev.ref === 'string' && dev.ref.trim() ? dev.ref.trim() : dev.name
}

function stringList(raw: unknown): string[] {
  if (!Array.isArray(raw)) return []
  return raw.filter((x): x is string => typeof x === 'string' && x.trim().length > 0).map((x) => x.trim())
}

function resolveLocalRef(
  rootSchema: Record<string, unknown> | null | undefined,
  ref: string,
): Record<string, unknown> | null {
  if (!rootSchema || !ref.startsWith('#/')) return null
  let cur: unknown = rootSchema
  for (const rawSeg of ref.slice(2).split('/')) {
    const seg = rawSeg.replace(/~1/g, '/').replace(/~0/g, '~')
    if (!isPlainObject(cur) || !(seg in cur)) return null
    cur = cur[seg]
  }
  return isPlainObject(cur) ? cur : null
}

/** 解析本地 `$ref` 链并按 Draft 2020-12 语义合并同级关键字。 */
export function resolveSchemaNode(
  rootSchema: Record<string, unknown> | null | undefined,
  node: unknown,
  seenRefs: ReadonlySet<string> = new Set(),
): Record<string, unknown> | null {
  if (!isPlainObject(node)) return null
  const ref = node.$ref
  if (typeof ref !== 'string' || seenRefs.has(ref)) {
    return node
  }
  const target = resolveLocalRef(rootSchema, ref)
  if (!target) return node
  const nextSeen = new Set(seenRefs)
  nextSeen.add(ref)
  const resolvedTarget = resolveSchemaNode(rootSchema, target, nextSeen) ?? target
  const merged: Record<string, unknown> = { ...resolvedTarget }
  for (const [k, v] of Object.entries(node)) {
    if (k !== '$ref') merged[k] = v
  }
  return merged
}

/** 读取节点上的 `project_reference` 约束。 */
export function readProjectReference(
  rootSchema: Record<string, unknown> | null | undefined,
  node: unknown,
): ProjectReferenceConstraint | null {
  const resolved = resolveSchemaNode(rootSchema, node)
  if (!resolved || !isPlainObject(resolved.project_reference)) return null
  const pr = resolved.project_reference
  if (pr.kind !== 'device' && pr.kind !== 'device_interface') return null
  return {
    kind: pr.kind,
    allowedCategories: stringList(pr.allowed_categories),
    allowedAssetOrigins: stringList(pr.allowed_asset_origins),
    allowedInterfaceTypes: stringList(pr.allowed_interface_types),
    allowedCarriers: stringList(pr.allowed_carriers),
    unitCompatibleWith:
      typeof pr.unit_compatible_with === 'string' && pr.unit_compatible_with.trim()
        ? pr.unit_compatible_with.trim()
        : null,
    uniqueTargets: pr.unique_targets === true,
  }
}

/** 读取节点上的 `factor_reference` 约束（强制剔除 `data_raw`）。 */
export function readFactorReference(
  rootSchema: Record<string, unknown> | null | undefined,
  node: unknown,
): FactorReferenceConstraint | null {
  const resolved = resolveSchemaNode(rootSchema, node)
  if (!resolved || !isPlainObject(resolved.factor_reference)) return null
  const fr = resolved.factor_reference
  if (typeof fr.port_field !== 'string' || !fr.port_field.trim()) return null
  if (typeof fr.product_unit_compatible_with !== 'string' || !fr.product_unit_compatible_with.trim()) {
    return null
  }
  const rawModes = stringList(fr.allowed_modes).filter((m) =>
    COMPUTATION_ALLOWED_SERIES_MODES.includes(m),
  )
  return {
    portField: fr.port_field.trim(),
    portAggregation: fr.port_aggregation === 'sum_step' ? 'sum_step' : 'integrate_step',
    productUnitCompatibleWith: fr.product_unit_compatible_with.trim(),
    allowedModes: rawModes.length > 0 ? rawModes : [...COMPUTATION_ALLOWED_SERIES_MODES],
  }
}

/** 读取计算配置侧 `data_reference` 约束（强制剔除 `data_raw`）。 */
export function readComputationDataReference(
  rootSchema: Record<string, unknown> | null | undefined,
  node: unknown,
): ComputationDataReferenceConstraint | null {
  const resolved = resolveSchemaNode(rootSchema, node)
  if (!resolved || !isPlainObject(resolved.data_reference)) return null
  const dr = resolved.data_reference
  const rawModes = stringList(dr.allowed_modes).filter((m) =>
    COMPUTATION_ALLOWED_SERIES_MODES.includes(m),
  )
  let unitCompatibleWith: string[] = []
  if (typeof dr.unit_compatible_with === 'string' && dr.unit_compatible_with.trim()) {
    unitCompatibleWith = [dr.unit_compatible_with.trim()]
  } else if (Array.isArray(dr.unit_compatible_with)) {
    unitCompatibleWith = stringList(dr.unit_compatible_with)
  }
  return {
    allowedModes: rawModes.length > 0 ? rawModes : [...COMPUTATION_ALLOWED_SERIES_MODES],
    unitCompatibleWith,
  }
}

/** 检测某 schema 节点或其子结构是否包含任意 ADR-0022 结构化绑定标注。 */
export function hasBindingAnnotation(
  rootSchema: Record<string, unknown> | null | undefined,
  node: unknown,
  seen: ReadonlySet<unknown> = new Set(),
): boolean {
  const resolved = resolveSchemaNode(rootSchema, node)
  if (!resolved || seen.has(resolved)) return false
  if (
    isPlainObject(resolved.project_reference) ||
    isPlainObject(resolved.factor_reference) ||
    isPlainObject(resolved.data_reference)
  ) {
    return true
  }
  const nextSeen = new Set(seen)
  nextSeen.add(resolved)
  if (isPlainObject(resolved.properties)) {
    for (const child of Object.values(resolved.properties)) {
      if (hasBindingAnnotation(rootSchema, child, nextSeen)) return true
    }
  }
  if (resolved.items !== undefined && hasBindingAnnotation(rootSchema, resolved.items, nextSeen)) {
    return true
  }
  for (const key of ['oneOf', 'anyOf', 'allOf'] as const) {
    const branches = resolved[key]
    if (Array.isArray(branches)) {
      for (const b of branches) {
        if (hasBindingAnnotation(rootSchema, b, nextSeen)) return true
      }
    }
  }
  return false
}

/** 按 `project_reference` (`kind: "device"`) 约束筛选当前项目画布设备实例。 */
export function collectProjectDeviceOptions(
  devices: readonly Device[],
  constraint: ProjectReferenceConstraint,
): ProjectDeviceOption[] {
  const out: ProjectDeviceOption[] = []
  for (const dev of devices) {
    const category = typeof dev.category === 'string' && dev.category.trim() ? dev.category.trim() : null
    if (
      constraint.allowedCategories.length > 0 &&
      (!category || !constraint.allowedCategories.includes(category))
    ) {
      continue
    }
    if (
      constraint.allowedAssetOrigins.length > 0 &&
      !constraint.allowedAssetOrigins.includes(dev.asset_origin)
    ) {
      continue
    }
    const instanceId = deviceAssemblyRef(dev)
    out.push({
      instanceId,
      displayName: dev.display_name || dev.name || instanceId,
      category,
      assetOrigin: dev.asset_origin,
    })
  }
  return out
}

/** 按 `project_reference` (`kind: "device_interface"`) 约束筛选当前项目画布设备端口。 */
export function collectProjectPortOptions(
  devices: readonly Device[],
  constraint: ProjectReferenceConstraint,
): ProjectPortOption[] {
  const out: ProjectPortOption[] = []
  for (const dev of devices) {
    const category = typeof dev.category === 'string' && dev.category.trim() ? dev.category.trim() : null
    if (
      constraint.allowedCategories.length > 0 &&
      (!category || !constraint.allowedCategories.includes(category))
    ) {
      continue
    }
    if (
      constraint.allowedAssetOrigins.length > 0 &&
      !constraint.allowedAssetOrigins.includes(dev.asset_origin)
    ) {
      continue
    }
    const instanceId = deviceAssemblyRef(dev)
    const interfaces = dev.interfaces ?? {}
    for (const [ifaceId, iface] of Object.entries(interfaces)) {
      if (!iface) continue
      if (
        constraint.allowedInterfaceTypes.length > 0 &&
        !constraint.allowedInterfaceTypes.includes(iface.type)
      ) {
        continue
      }
      if (
        constraint.allowedCarriers.length > 0 &&
        !constraint.allowedCarriers.includes(iface.carrier)
      ) {
        continue
      }
      const unit = typeof iface.unit === 'string' && iface.unit.trim() ? iface.unit.trim() : null
      if (
        constraint.unitCompatibleWith &&
        !unitsCompatible(unit, [constraint.unitCompatibleWith])
      ) {
        continue
      }
      out.push({
        instanceId,
        deviceDisplayName: dev.display_name || dev.name || instanceId,
        interfaceId: ifaceId,
        interfaceType: iface.type,
        carrier: iface.carrier,
        unit,
        category,
        assetOrigin: dev.asset_origin,
      })
    }
  }
  return out
}

/** 从同级对象中按 `port_field` 解析当前已绑定的端口信息（用于因子预设与动态列量纲过滤）。 */
export function resolveBoundPortInfo(
  devices: readonly Device[],
  parentObject: Record<string, unknown> | null | undefined,
  portField: string,
): BoundPortInfo | null {
  if (!parentObject) return null
  const rawPort = parentObject[portField]
  if (!isPlainObject(rawPort)) return null
  const instanceId = typeof rawPort.instance_id === 'string' ? rawPort.instance_id.trim() : ''
  const interfaceId = typeof rawPort.interface === 'string' ? rawPort.interface.trim() : ''
  if (!instanceId || !interfaceId) return null
  const dev = devices.find((d) => deviceAssemblyRef(d) === instanceId)
  const iface = dev?.interfaces?.[interfaceId]
  if (!dev || !iface) return null
  return {
    instanceId,
    interfaceId,
    carrier: iface.carrier,
    unit: typeof iface.unit === 'string' && iface.unit.trim() ? iface.unit.trim() : null,
    interfaceType: iface.type,
  }
}

/** 按已绑定端口载体与乘积量纲筛选匹配的参考因子预设。 */
export function partitionFactorPresetsForPort(
  presets: readonly PluginFactorPresetDto[] | null | undefined,
  boundPort: BoundPortInfo | null,
  factorRef: FactorReferenceConstraint,
): { compatible: PluginFactorPresetDto[]; other: PluginFactorPresetDto[] } {
  if (!presets || presets.length === 0) return { compatible: [], other: [] }
  if (!boundPort) return { compatible: [...presets], other: [] }
  const compatible: PluginFactorPresetDto[] = []
  const other: PluginFactorPresetDto[] = []
  for (const preset of presets) {
    const carrierOk = !preset.carrier || preset.carrier === boundPort.carrier
    const dimsOk = boundPort.unit
      ? factorUnitCompatible(
          boundPort.unit,
          factorRef.portAggregation,
          preset.unit,
          factorRef.productUnitCompatibleWith,
        )
      : true
    if (carrierOk && dimsOk) compatible.push(preset)
    else other.push(preset)
  }
  return { compatible, other }
}

/** 收集满足 `factor_reference`（非 `data_raw` + 可选乘积量纲）的可选项目数据集列。 */
export function collectFactorColumnOptions(
  datasets: readonly Dataset[],
  latestVersionByDs: Readonly<Record<number, DatasetVersion | undefined>>,
  boundPort: BoundPortInfo | null,
  factorRef: FactorReferenceConstraint,
): SelectableColumnOption[] {
  const base = collectSelectableColumns(datasets, latestVersionByDs, new Set(), {
    allowedModes: factorRef.allowedModes,
    unitCompatibleWith: [],
  })
  if (!boundPort?.unit) return base
  return base.filter((col) =>
    factorUnitCompatible(
      boundPort.unit,
      factorRef.portAggregation,
      col.unit,
      factorRef.productUnitCompatibleWith,
    ),
  )
}

/** 收集满足计算配置 `data_reference`（非 `data_raw` + 可选 `unit_compatible_with`）的可选列。 */
export function collectComputationDataColumnOptions(
  datasets: readonly Dataset[],
  latestVersionByDs: Readonly<Record<number, DatasetVersion | undefined>>,
  constraint: ComputationDataReferenceConstraint,
): SelectableColumnOption[] {
  return collectSelectableColumns(datasets, latestVersionByDs, new Set(), {
    allowedModes: constraint.allowedModes,
    unitCompatibleWith: constraint.unitCompatibleWith,
  })
}

/** 编码/解码目标引用键，用于 `unique_targets` 去重与 `<select>` 值绑定。 */
export function encodeProjectRefValue(
  kind: 'device' | 'device_interface',
  value: unknown,
): string {
  if (!isPlainObject(value)) return ''
  const inst = typeof value.instance_id === 'string' ? value.instance_id.trim() : ''
  if (!inst) return ''
  if (kind === 'device') return inst
  const iface = typeof value.interface === 'string' ? value.interface.trim() : ''
  return iface ? `${inst}::${iface}` : ''
}

export function decodeProjectRefValue(
  kind: 'device' | 'device_interface',
  encoded: string,
): Record<string, string> | undefined {
  if (!encoded) return undefined
  if (kind === 'device') {
    return { instance_id: encoded }
  }
  const idx = encoded.indexOf('::')
  if (idx <= 0) return undefined
  const instanceId = encoded.slice(0, idx)
  const interfaceId = encoded.slice(idx + 2)
  if (!instanceId || !interfaceId) return undefined
  return { instance_id: instanceId, interface: interfaceId }
}

export function encodeDatasetColumnKey(value: unknown): string {
  if (!isPlainObject(value)) return ''
  const dsId = value.dataset_id
  const col = value.column
  if (
    (typeof dsId === 'number' || (typeof dsId === 'string' && dsId.trim())) &&
    typeof col === 'string' &&
    col.trim()
  ) {
    return `${dsId}::${col}`
  }
  return ''
}

export function decodeDatasetColumnKey(
  encoded: string,
): { dataset_id: number; column: string } | undefined {
  const idx = encoded.indexOf('::')
  if (idx <= 0) return undefined
  const idNum = Number(encoded.slice(0, idx))
  const col = encoded.slice(idx + 2)
  if (!Number.isInteger(idNum) || idNum < 1 || !col) return undefined
  return { dataset_id: idNum, column: col }
}

/** 从兄弟数组行沿嵌套属性路径提取已被占用的 `project_reference` 目标键集合（支持任意深度 `unique_targets`）。 */
export function collectUsedProjectKeysAtPath(
  siblingRows: readonly unknown[] | undefined,
  fieldPath: readonly string[],
  kind: 'device' | 'device_interface',
): Set<string> {
  const used = new Set<string>()
  if (!siblingRows || siblingRows.length === 0 || fieldPath.length === 0) return used
  for (const row of siblingRows) {
    let cur: unknown = row
    for (const seg of fieldPath) {
      if (!isPlainObject(cur)) {
        cur = undefined
        break
      }
      cur = cur[seg]
    }
    const key = encodeProjectRefValue(kind, cur)
    if (key) used.add(key)
  }
  return used
}

/** 为结构化数组「+ 添加一项」构造干净的初始条目（仅填充显式 default 与必填绑定，不写入可选字段空占位）。 */
export function buildDefaultStructuredItem(
  rootSchema: Record<string, unknown> | null | undefined,
  itemSchemaRaw: unknown,
): Record<string, unknown> {
  const itemSchema = resolveSchemaNode(rootSchema, itemSchemaRaw)
  if (!itemSchema) return {}
  const directPr = readProjectReference(rootSchema, itemSchema)
  if (directPr) {
    return directPr.kind === 'device' ? { instance_id: '' } : { instance_id: '', interface: '' }
  }
  if (readFactorReference(rootSchema, itemSchema)) {
    return { kind: 'constant', value: 0, unit: '' }
  }
  if (readComputationDataReference(rootSchema, itemSchema)) {
    return { dataset_id: '', column: '' }
  }
  const out: Record<string, unknown> = {}
  if (!isPlainObject(itemSchema.properties)) return out
  const requiredSet = new Set(
    Array.isArray(itemSchema.required)
      ? itemSchema.required.filter((x): x is string => typeof x === 'string')
      : [],
  )
  for (const [k, rawProp] of Object.entries(itemSchema.properties)) {
    const prop = resolveSchemaNode(rootSchema, rawProp)
    if (!prop) continue
    if (prop.default !== undefined) {
      out[k] = structuredClone(prop.default)
      continue
    }
    if (!requiredSet.has(k)) {
      continue
    }
    if (readFactorReference(rootSchema, prop)) {
      out[k] = { kind: 'constant', value: 0, unit: '' }
    } else {
      const pr = readProjectReference(rootSchema, prop)
      if (pr) {
        out[k] = pr.kind === 'device' ? { instance_id: '' } : { instance_id: '', interface: '' }
      } else if (readComputationDataReference(rootSchema, prop)) {
        out[k] = { dataset_id: '', column: '' }
      } else if (isPlainObject(prop.properties) && hasBindingAnnotation(rootSchema, prop)) {
        out[k] = buildDefaultStructuredItem(rootSchema, prop)
      }
    }
  }
  return out
}

/** Copy-on-Pick 应用因子预设：仅拷贝 `{kind, value, unit}`，绝不写入 preset ID。 */
export function copyFactorPresetValue(preset: PluginFactorPresetDto): {
  kind: 'constant'
  value: number
  unit: string
} {
  return {
    kind: 'constant',
    value: preset.value,
    unit: preset.unit,
  }
}

/** Copy-on-Pick 应用参数预设：深拷贝 `preset.values` 并合入当前参数对象，绝不写入 preset ID。 */
export function copyParameterPresetValues(
  currentParams: Record<string, unknown>,
  presetValues: Record<string, unknown>,
): Record<string, unknown> {
  return {
    ...currentParams,
    ...structuredClone(presetValues),
  }
}
