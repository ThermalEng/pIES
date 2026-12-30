/**
 * 纯单位量纲词表与复合单位解析器（无业务/feature 依赖）。
 *
 * 与 contracts.public_format.PUBLIC_UNIT_VOCABULARY 及
 * backend iesplan.core.units.units_compatible 对齐。
 * 注册顺序保留别名优先级（如“度”优先归属能量 kWh）。
 */

import { CURRENCY_ALIAS_MAP, SUPPORTED_CURRENCIES } from './units'

const PUBLIC_UNIT_VOCABULARY: readonly (readonly [string, string | null, readonly string[]])[] = [
  // Energy
  ['J', 'energy', ['j', 'J', '焦耳']],
  ['kJ', 'energy', ['kj', '千焦']],
  ['MJ', 'energy', ['mj', '兆焦']],
  ['GJ', 'energy', ['gj', '吉焦']],
  ['kWh', 'energy', ['kwh', '度', '千瓦时']],
  ['MWh', 'energy', ['mwh']],
  ['GWh', 'energy', ['gwh']],
  ['kcal', 'energy', ['kcal']],
  ['kgce', 'energy', ['kgce', '千克标准煤']],
  ['tce', 'energy', ['tce', '吨标准煤']],
  // Power
  ['W', 'power', ['w', '瓦']],
  ['kW', 'power', ['kw', 'kwp', 'kWp', '千瓦']],
  ['MW', 'power', ['mw', 'mwp', 'MWp', '兆瓦']],
  ['GW', 'power', ['gw', '吉瓦']],
  // Temperature
  ['K', 'temperature', ['k', '开尔文']],
  ['C', 'temperature', ['c', '℃', '摄氏度', '°c']],
  ['F', 'temperature', ['f', '华氏度']],
  // Currency (distinct currencies are not linearly convertible; single-source from shared/units)
  ...SUPPORTED_CURRENCIES.map((code): [string, string, string[]] => [
    code,
    `currency:${code}`,
    Object.entries(CURRENCY_ALIAS_MAP)
      .filter(([alias, target]) => target === code && alias !== code)
      .map(([alias]) => alias),
  ]),
  // Duration -> time
  ['s', 'time', ['s', 'sec', '秒']],
  ['min', 'time', ['分钟', 'minute', '分']],
  ['h', 'time', ['时', 'hour', 'hr', '小时']],
  ['a', 'time', ['年', 'yr', 'year']],
  // Angle
  ['rad', 'angle', ['rad', '弧度']],
  ['deg', 'angle', ['°', '度', 'degree']],
  // Mass
  ['kg', 'mass', ['kg', '公斤', '千克']],
  ['t', 'mass', ['t', '吨']],
  ['kgCO2', 'mass', ['kgco2', '千克二氧化碳', 'kgCO₂', 'kgCO2e']],
  ['tCO2', 'mass', ['tco2', '吨二氧化碳', 'tCO₂', 'tCO2e']],
  // Volume
  ['m³', 'volume', ['m3', '立方米', '方']],
  ['千m³', 'volume', ['千立方米']],
  // Voltage
  ['V', 'voltage', ['v', '伏']],
  ['kV', 'voltage', ['kv', '千伏']],
  ['MV', 'voltage', ['mv']],
  // Area
  ['m²', 'area', ['m2', '平方米', '平米']],
  // Dimensionless
  ['-', null, ['-', '无量纲', 'dimensionless', '1']],
  ['%', null, ['%', '百分比', 'percent', 'pct']],
  // Extended duration -> time
  ['d', 'time', ['d', '天', '日', 'day']],
  ['月', 'time', ['月', 'month', 'mo']],
]

const UNIT_MULTIPLIER_PREFIXES: readonly string[] = ['百', '千', '万', '亿']
const AFFINE_UNIT_IDS = new Set<string>(['C', 'F'])

interface UnitTokenInfo {
  uid: string
  dim: string | null
}

const UNIT_ALIAS_TABLE = new Map<string, UnitTokenInfo>()
for (const [uid, dim, aliases] of PUBLIC_UNIT_VOCABULARY) {
  for (const tok of [uid, ...aliases]) {
    const key = tok.toLowerCase()
    if (!UNIT_ALIAS_TABLE.has(key)) {
      UNIT_ALIAS_TABLE.set(key, { uid, dim })
    }
  }
}

function matchUnitToken(rawToken: string): UnitTokenInfo | null {
  const token = rawToken.trim()
  if (!token) return null
  const direct = UNIT_ALIAS_TABLE.get(token.toLowerCase())
  if (direct) return direct
  for (const prefix of UNIT_MULTIPLIER_PREFIXES) {
    if (token.startsWith(prefix) && token.length > prefix.length) {
      const rest = UNIT_ALIAS_TABLE.get(token.slice(prefix.length).toLowerCase())
      if (rest) return rest
    }
  }
  return null
}

export function parseUnitDims(rawUnit: string): Record<string, number> | null {
  const s = rawUnit.trim()
  if (!s || s.length > 64 || s.includes('(') || s.includes(')')) return null
  const parts = s.split('/')
  if (parts.some((seg) => !seg.trim())) return null

  const parseSide = (part: string): UnitTokenInfo[] | null => {
    const rawTokens = part.split(/[·*]/)
    const out: UnitTokenInfo[] = []
    for (const tok of rawTokens) {
      const matched = matchUnitToken(tok)
      if (!matched) return null
      out.push(matched)
    }
    return out.length > 0 ? out : null
  }

  const numerator = parseSide(parts[0])
  if (!numerator) return null
  const denominator: UnitTokenInfo[] = []
  for (const seg of parts.slice(1)) {
    const parsed = parseSide(seg)
    if (!parsed) return null
    denominator.push(...parsed)
  }

  const totalTokens = numerator.length + denominator.length
  if (totalTokens > 1) {
    for (const tok of [...numerator, ...denominator]) {
      if (AFFINE_UNIT_IDS.has(tok.uid)) return null
    }
  }

  const dims: Record<string, number> = {}
  for (const tok of numerator) {
    if (tok.dim !== null) dims[tok.dim] = (dims[tok.dim] ?? 0) + 1
  }
  for (const tok of denominator) {
    if (tok.dim !== null) dims[tok.dim] = (dims[tok.dim] ?? 0) - 1
  }
  for (const [k, v] of Object.entries(dims)) {
    if (v === 0) delete dims[k]
  }
  return dims
}

function sameDims(a: Record<string, number>, b: Record<string, number>): boolean {
  const keysA = Object.keys(a)
  const keysB = Object.keys(b)
  if (keysA.length !== keysB.length) return false
  return keysA.every((k) => a[k] === b[k])
}

function normalizeFallbackUnit(unit: string): string {
  return unit.trim().toLowerCase().split(/\s+/).join(' ')
}

export function unitsCompatible(actualUnit: string | null, expectedUnits: readonly string[]): boolean {
  if (expectedUnits.length === 0) return true
  if (!actualUnit) return false
  const actualDims = parseUnitDims(actualUnit)
  const actualFallback = normalizeFallbackUnit(actualUnit)
  for (const exp of expectedUnits) {
    const expDims = parseUnitDims(exp)
    if (actualDims !== null && expDims !== null) {
      if (sameDims(actualDims, expDims)) return true
    } else if (actualFallback === normalizeFallbackUnit(exp)) {
      return true
    }
  }
  return false
}

export function addUnitDims(
  left: Readonly<Record<string, number>>,
  right: Readonly<Record<string, number>>,
): Record<string, number> {
  const out: Record<string, number> = { ...left }
  for (const [k, v] of Object.entries(right)) {
    const next = (out[k] ?? 0) + v
    if (next === 0) delete out[k]
    else out[k] = next
  }
  return out
}

/** 计算端口按 port_aggregation（默认 integrate_step）聚合后的物理量纲。 */
export function driverUnitDims(
  portUnit: string,
  portAggregation: 'integrate_step' | 'sum_step' | string | null | undefined,
): Record<string, number> | null {
  const dims = parseUnitDims(portUnit)
  if (!dims) return null
  const agg = portAggregation || 'integrate_step'
  if (agg === 'integrate_step') {
    if (Object.keys(dims).length === 1 && dims.power === 1) {
      return { energy: 1 }
    }
    return addUnitDims(dims, { time: 1 })
  }
  return dims
}

/** 校验「端口聚合量纲 × 因子量纲」是否与 product_unit_compatible_with 兼容。 */
export function factorUnitCompatible(
  portUnit: string | null | undefined,
  portAggregation: 'integrate_step' | 'sum_step' | string | null | undefined,
  factorUnit: string | null | undefined,
  productUnitCompatibleWith: string | null | undefined,
): boolean {
  if (!productUnitCompatibleWith || !productUnitCompatibleWith.trim()) return true
  if (!portUnit || !factorUnit) return false
  const portDims = driverUnitDims(portUnit, portAggregation)
  const factorDims = parseUnitDims(factorUnit)
  const targetDims = parseUnitDims(productUnitCompatibleWith)
  if (!portDims || !factorDims || !targetDims) return false
  return sameDims(addUnitDims(portDims, factorDims), targetDims)
}
