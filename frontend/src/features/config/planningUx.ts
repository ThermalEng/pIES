/**
 * 切片 1：规划配置（PlanningPage）工程易用性纯逻辑模块。
 *
 * - 严格保留既有内部 ID（仅新增条目分配唯一 `<prefix><n>`）；
 * - 规划目标预设仅扫描画布实际存在的经济分量，且回读时按精确集合匹配；
 * - 固定结构工程约束（模式 A）与高级自定义约束（模式 B）双向映射，无量纲 `"1"` 输出裸数字。
 */

import type { Device, DeviceInterfaceSpec, DevicePropertySpec } from '../../types'
import { parseUnitDims } from '../../shared/unitDimensions'
import type { PlanningConstraintDto } from './contracts'

export type ObjectivePreset = 'after_tax_npv' | 'total_cost' | 'initial_capex' | 'custom'

export type ConstraintUiKind =
  | 'capex_limit'
  | 'purchase_limit'
  | 'scale_sum'
  | 'scale_ratio'
  | 'port_limit'
  | 'custom_scalar'
  | 'custom_step'
  | 'custom_amount'
  | 'custom_period'

export interface CanvasCostTerm {
  term: string
  category: 'construction' | 'maintenance' | 'energy_purchase' | 'energy_sale' | 'max_capacity_charge'
  deviceRef: string
  deviceName: string
  portName?: string
  carrier?: string
}

/** 仅用于新建条目时分配集合内尚不冲突的唯一内部键，绝不改写既有键名。 */
export function allocateUniqueKey(prefix: string, existingKeys: Iterable<string>): string {
  const used = new Set(existingKeys)
  let n = 1
  while (used.has(`${prefix}${n}`)) n += 1
  return `${prefix}${n}`
}

/** 格式化带单位常量：无量纲 `"1"` 或空单位直接输出裸数字，禁止生成 `10 1`。 */
export function formatQuantityToken(amount: string, unit: string | null | undefined): string {
  const num = amount.trim()
  const u = (unit ?? '').trim()
  if (!u || u === '1') return num
  return `${num} ${u}`
}

/** 获取设备属性本地化标签。 */
export function propertyDisplayLabel(
  key: string,
  spec: DevicePropertySpec,
  zh: boolean,
): string {
  const loc = zh ? 'zh-CN' : 'en-US'
  const label = spec.engineering_semantics?.label?.[loc]
    ?? spec.engineering_semantics?.label?.[zh ? 'en-US' : 'zh-CN']
  const unitPart = spec.unit ? ` · ${spec.unit}` : ''
  return label ? `${label} (${key}${unitPart})` : `${key}${unitPart}`
}

/** 过滤设备中可作为待优化规模参数的标量数值属性（含值为 null 但具物理单位或数值有效域的属性）。 */
export function scalarNumericProperties(device: Device): Array<[string, DevicePropertySpec]> {
  return Object.entries(device.properties ?? {}).filter(([, spec]) => {
    if (!spec || typeof spec !== 'object') return false
    const v = spec.value
    if (typeof v === 'number' && Number.isFinite(v)) return true
    if (typeof v === 'string' && v.trim() !== '' && Number.isFinite(Number(v))) return true
    if (v === null) {
      const hasNumericRange =
        spec.valid_range !== null &&
        spec.valid_range !== undefined &&
        (typeof spec.valid_range.minimum === 'number' || typeof spec.valid_range.maximum === 'number')
      const hasUnit = typeof spec.unit === 'string' && spec.unit.trim() !== ''
      return hasNumericRange || hasUnit
    }
    return false
  })
}

/** 判断端口是否为可连接非标量端口（可用于端口实时流量限值 / step_relation）。 */
export function connectableFlowPorts(device: Device): Array<[string, DeviceInterfaceSpec]> {
  return Object.entries(device.interfaces ?? {}).filter(
    ([, spec]) => spec.type !== 'predefined' && spec.type !== 'blind',
  )
}

/** 量纲分类（复用 generatorDag.parseUnitDims 公开词表），用于装机配比（能量 vs 功率自动补 `h`）与合计装机限额兼容过滤。 */
export function roughUnitDimension(unit: string | null | undefined): string {
  const u = (unit ?? '').trim()
  if (!u || u === '1' || u === '%') return 'dimensionless'
  const dims = parseUnitDims(u)
  if (dims !== null) {
    const entries = Object.entries(dims).sort(([a], [b]) => a.localeCompare(b))
    if (entries.length === 0) return 'dimensionless'
    if (entries.length === 1 && entries[0][1] === 1) return entries[0][0]
    return entries.map(([k, v]) => (v === 1 ? k : `${k}^${v}`)).join('*')
  }
  return `raw:${u.toLowerCase()}`
}

/** 扫描画布中实际已配置经济分量的设备与端口，生成确定性分量列表。 */
export function collectCanvasCostComponents(devices: Device[]): CanvasCostTerm[] {
  const terms: CanvasCostTerm[] = []
  for (const dev of devices) {
    const econ = dev.economics
    if (!econ || typeof econ !== 'object') continue
    if (Array.isArray(econ.construction) && econ.construction.length > 0) {
      terms.push({
        term: `${dev.ref}__construction`,
        category: 'construction',
        deviceRef: dev.ref,
        deviceName: dev.display_name,
      })
    }
    if (Array.isArray(econ.maintenance) && econ.maintenance.length > 0) {
      terms.push({
        term: `${dev.ref}__maintenance`,
        category: 'maintenance',
        deviceRef: dev.ref,
        deviceName: dev.display_name,
      })
    }
    const tariffs = econ.energy_tariffs
    if (tariffs && typeof tariffs === 'object') {
      for (const [portName, entry] of Object.entries(tariffs)) {
        if (!entry || typeof entry !== 'object') continue
        const dir = entry.direction === 'sale' ? 'sale' : 'purchase'
        const carrier = dev.interfaces?.[portName]?.carrier ?? ''
        terms.push({
          term: `${dev.ref}__${portName}__${dir === 'sale' ? 'energy_sale' : 'energy_purchase'}`,
          category: dir === 'sale' ? 'energy_sale' : 'energy_purchase',
          deviceRef: dev.ref,
          deviceName: dev.display_name,
          portName,
          carrier,
        })
        if (entry.max_capacity_charge && typeof entry.max_capacity_charge === 'object') {
          terms.push({
            term: `${dev.ref}__${portName}__max_capacity_charge`,
            category: 'max_capacity_charge',
            deviceRef: dev.ref,
            deviceName: dev.display_name,
            portName,
            carrier,
          })
        }
      }
    }
  }
  return terms
}

/** 将纯 `+` 连接的标识符表达式拆为无重复项数组；若含系数、减号、括号或重复项返回 null。 */
export function parsePurePlusIdentifiers(expr: string): string[] | null {
  const trimmed = expr.trim()
  if (!trimmed) return null
  if (/[()\-*/]/.test(trimmed)) return null
  const parts = trimmed.split('+').map((p) => p.trim())
  if (parts.length === 0 || parts.some((p) => !/^[A-Za-z_][A-Za-z0-9_]*$/.test(p))) return null
  const unique = new Set(parts)
  if (unique.size !== parts.length) return null
  return parts
}

function sameStringSet(a: string[], b: string[]): boolean {
  if (a.length !== b.length) return false
  const setB = new Set(b)
  return a.every((x) => setB.has(x))
}

/** 按精确集合匹配识别规划目标预设，避免误判并展开用户自定义目标。 */
export function detectObjectivePreset(
  sense: string,
  expression: string,
  devices: Device[],
): ObjectivePreset {
  const trimmed = expression.trim()
  if (sense === 'maximize' && trimmed === 'system.after_tax_npv') {
    return 'after_tax_npv'
  }
  if (sense !== 'minimize') return 'custom'
  const exprTerms = parsePurePlusIdentifiers(trimmed)
  if (!exprTerms) return 'custom'

  const allTerms = collectCanvasCostComponents(devices)
  const totalCostTerms = allTerms.map((t) => t.term)
  const capexTerms = allTerms.filter((t) => t.category === 'construction').map((t) => t.term)

  if (capexTerms.length > 0 && sameStringSet(exprTerms, capexTerms)) {
    return 'initial_capex'
  }
  if (totalCostTerms.length > 0 && sameStringSet(exprTerms, totalCostTerms)) {
    return 'total_cost'
  }
  return 'custom'
}

export function buildObjectivePresetExpression(
  preset: ObjectivePreset,
  devices: Device[],
  selectedTerms?: Set<string>,
): { sense: 'minimize' | 'maximize'; expression: string } | null {
  if (preset === 'after_tax_npv') {
    return { sense: 'maximize', expression: 'system.after_tax_npv' }
  }
  const allTerms = collectCanvasCostComponents(devices)
  if (preset === 'total_cost') {
    const terms = allTerms
      .map((t) => t.term)
      .filter((t) => !selectedTerms || selectedTerms.has(t))
    if (terms.length === 0) return null
    return { sense: 'minimize', expression: terms.join(' + ') }
  }
  if (preset === 'initial_capex') {
    const terms = allTerms
      .filter((t) => t.category === 'construction')
      .map((t) => t.term)
      .filter((t) => !selectedTerms || selectedTerms.has(t))
    if (terms.length === 0) return null
    return { sense: 'minimize', expression: terms.join(' + ') }
  }
  return null
}

export function constraintUiLabel(kind: ConstraintUiKind, zh: boolean): string {
  const map: Record<ConstraintUiKind, [string, string]> = {
    capex_limit: ['建设投资预算上限', 'CAPEX Budget Limit'],
    purchase_limit: ['全期购能费用上限', 'Energy Purchase Limit'],
    scale_sum: ['合计装机限额', 'Combined Capacity Limit'],
    scale_ratio: ['设备装机配比', 'Capacity Ratio'],
    port_limit: ['端口实时限值', 'Port Real-time Limit'],
    custom_scalar: ['高级自定义约束（全局）', 'Advanced Custom (Global)'],
    custom_step: ['高级自定义约束（逐时刻）', 'Advanced Custom (Hourly/Step)'],
    custom_amount: ['高级自定义约束（期间金额）', 'Advanced Custom (Period Amount)'],
    custom_period: ['分期物理约束（全期/逐年/逐月）', 'Period Physical Constraint (Full/Year/Month)'],
  }
  return zh ? map[kind][0] : map[kind][1]
}

export function constraintKeyPrefix(kind: ConstraintUiKind): string {
  const map: Record<ConstraintUiKind, string> = {
    capex_limit: 'capex_limit_',
    purchase_limit: 'purchase_limit_',
    scale_sum: 'scale_sum_',
    scale_ratio: 'scale_ratio_',
    port_limit: 'port_limit_',
    custom_scalar: 'custom_scalar_',
    custom_step: 'custom_step_',
    custom_amount: 'custom_amount_',
    custom_period: 'period_',
  }
  return map[kind]
}

export function constraintBackendType(kind: ConstraintUiKind): string {
  switch (kind) {
    case 'capex_limit':
    case 'scale_sum':
    case 'purchase_limit':
    case 'scale_ratio':
    case 'custom_scalar':
      return 'scalar_relation'
    case 'port_limit':
    case 'custom_step':
      return 'step_relation'
    case 'custom_amount':
      return 'amount_relation'
    case 'custom_period':
      return 'period_relation'
  }
}

export interface ParsedConstraintUi {
  uiKind: ConstraintUiKind
  op?: '<=' | '>=' | '=='
  amount?: string
  selectedTerms?: string[]
  varA?: string
  varB?: string
  factor?: string
  deviceRef?: string
  portName?: string
}

/** 精确识别既有约束是否匹配模式 A 模板，不匹配时一律无损归入对应模式 B。 */
export function detectConstraintUi(
  type: string,
  expression: string,
  references: PlanningConstraintDto['references'],
  variableNames: Set<string>,
  currency: string,
  devices?: Device[],
  variableUnits?: Map<string, string>,
): ParsedConstraintUi {
  const normUnit = (u: string | null | undefined) => {
    const trimmed = (u ?? '').trim()
    return trimmed === '1' ? '' : trimmed
  }
  const expr = expression.trim()
  if (type === 'period_relation') {
    return { uiKind: 'custom_period' }
  }
  if (type === 'amount_relation') {
    return { uiKind: 'custom_amount' }
  }
  if (type === 'step_relation') {
    const refs = references && typeof references === 'object' ? Object.entries(references) : []
    if (refs.length === 1) {
      const [alias, refObj] = refs[0]
      const escapedAlias = alias.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
      const m = new RegExp(`^${escapedAlias}\\[t\\]\\s*(<=|>=)\\s*([0-9]+(?:\\.[0-9]+)?)(?:\\s+(\\S+))?$`).exec(expr)
      if (m && refObj && typeof refObj === 'object' && 'instance' in refObj && 'interface' in refObj) {
        const devRef = String((refObj as unknown as Record<string, unknown>).instance ?? '')
        const portName = String((refObj as unknown as Record<string, unknown>).interface ?? '')
        const exprUnit = normUnit(m[3])
        if (devices) {
          const dev = devices.find((d) => d.ref === devRef || d.name === devRef)
          const portUnit = normUnit(dev?.interfaces?.[portName]?.unit)
          if (!dev || exprUnit !== portUnit) {
            return { uiKind: 'custom_step' }
          }
        }
        return {
          uiKind: 'port_limit',
          op: m[1] as '<=' | '>=',
          amount: m[2],
          deviceRef: devRef,
          portName,
        }
      }
    }
    return { uiKind: 'custom_step' }
  }

  // 模式 A: 建设投资预算上限 (<d>__construction + ... <= <num> <currency>)
  const ineqMatch = /^(.+?)\s*(<=|>=|==)\s*([0-9]+(?:\.[0-9]+)?)(?:\s+(\S+))?$/.exec(expr)
  if (ineqMatch) {
    const lhs = ineqMatch[1].trim()
    const op = ineqMatch[2] as '<=' | '>=' | '=='
    const num = ineqMatch[3]
    const unit = normUnit(ineqMatch[4])
    const lhsTerms = parsePurePlusIdentifiers(lhs)
    if (lhsTerms) {
      if (
        type === 'scalar_relation'
        && op === '<='
        && unit === currency
        && lhsTerms.every((t) => t.endsWith('__construction'))
      ) {
        return { uiKind: 'capex_limit', op: '<=', amount: num, selectedTerms: lhsTerms }
      }
      if (
        type === 'scalar_relation'
        && op === '<='
        && unit === currency
        && lhsTerms.every((t) => t.endsWith('__energy_purchase'))
      ) {
        return { uiKind: 'purchase_limit', op: '<=', amount: num, selectedTerms: lhsTerms }
      }
      if (
        type === 'scalar_relation'
        && (op === '<=' || op === '>=')
        && lhsTerms.every((t) => variableNames.has(t))
      ) {
        if (variableUnits) {
          const expectedUnit = normUnit(variableUnits.get(lhsTerms[0]))
          if (unit !== expectedUnit) {
            return { uiKind: 'custom_scalar' }
          }
        }
        return { uiKind: 'scale_sum', op, amount: num, selectedTerms: lhsTerms }
      }
    }
  }

  // 模式 A: 两台设备装机配比 (vA >= k * vB 或 vA >= k h * vB)
  const ratioMatch = /^([A-Za-z_][A-Za-z0-9_]*)\s*(<=|>=|==)\s*([0-9]+(?:\.[0-9]+)?)(\s+h)?\s*\*\s*([A-Za-z_][A-Za-z0-9_]*)$/.exec(expr)
  if (
    type === 'scalar_relation'
    && ratioMatch
    && variableNames.has(ratioMatch[1])
    && variableNames.has(ratioMatch[5])
    && Number(ratioMatch[3]) > 0
  ) {
    const hasHour = Boolean(ratioMatch[4])
    if (variableUnits) {
      const dimA = roughUnitDimension(variableUnits.get(ratioMatch[1]))
      const dimB = roughUnitDimension(variableUnits.get(ratioMatch[5]))
      const needsHour = dimA === 'energy' && dimB === 'power'
      if (hasHour !== needsHour || (dimA !== dimB && !needsHour)) {
        return { uiKind: 'custom_scalar' }
      }
    }
    return {
      uiKind: 'scale_ratio',
      varA: ratioMatch[1],
      op: ratioMatch[2] as '<=' | '>=' | '==',
      factor: ratioMatch[3],
      varB: ratioMatch[5],
    }
  }

  return { uiKind: 'custom_scalar' }
}
