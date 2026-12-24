/**
 * 数据生成器 DAG 与参数引用纯函数辅助工具（无网络、无 React 依赖）。
 *
 * 职责：
 * - 提取生成器配方引用的上游 dataset_id；
 * - 计算给定数据集自身与全部传递下游依赖集合（用于在下拉框中阻止构造环路）；
 * - 汇总项目内可选上游列（同时支持源数据集最新版本与零版本数据生成器的静态声明输出列）；
 * - 按插件 output_contract 静态推导输出列与单位预览。
 */

import type {
  Dataset,
  DatasetVersion,
  GeneratorDeclaredColumn,
  GeneratorRecipe,
} from '../../types'
import type { StageCatalogEntryDto } from '../config'
import { CURRENCY_ALIAS_MAP, SUPPORTED_CURRENCIES } from '../../shared/units'

export interface DataReferenceSchemaConstraint {
  allowedModes: string[]
  unitCompatibleWith: string[]
}

export interface SelectableColumnOption {
  datasetId: number
  datasetName: string
  column: string
  unit: string | null
  resolution: string | null
  sourceMode: string | null
  isPriceSeries: boolean
  isGenerator: boolean
  hasVersions: boolean
}

export interface StaticOutputPreview {
  schema: string
  sourceMode: string
  columns: GeneratorDeclaredColumn[]
}

function isPlainObject(v: unknown): v is Record<string, unknown> {
  return v !== null && typeof v === 'object' && !Array.isArray(v)
}

function resolveParamPath(root: Record<string, unknown>, path: string): unknown {
  let cur: unknown = root
  for (const part of path.split('.')) {
    if (Array.isArray(cur)) {
      const idx = Number(part)
      if (!Number.isInteger(idx) || idx < 0 || idx >= cur.length) return undefined
      cur = cur[idx]
    } else if (isPlainObject(cur)) {
      cur = cur[part]
    } else {
      return undefined
    }
  }
  return cur
}

function parsePositiveInt(raw: unknown): number | null {
  if (typeof raw === 'number' && Number.isInteger(raw) && raw >= 1) return raw
  if (typeof raw === 'string' && /^[1-9]\d*$/.test(raw.trim())) return Number(raw.trim())
  return null
}

/** 提取单个生成器配方引用的上游 dataset_id（升序去重）。 */
export function extractRecipeReferencedDatasetIds(
  recipe: GeneratorRecipe | null | undefined,
): number[] {
  if (!recipe || !isPlainObject(recipe.parameters)) return []
  const ids = new Set<number>()
  if (Array.isArray(recipe.reference_paths) && recipe.reference_paths.length > 0) {
    for (const path of recipe.reference_paths) {
      if (typeof path !== 'string' || !path) continue
      const target = resolveParamPath(recipe.parameters, path)
      if (isPlainObject(target)) {
        const id = parsePositiveInt(target.dataset_id)
        if (id !== null) ids.add(id)
      }
    }
  } else {
    const walk = (node: unknown) => {
      if (Array.isArray(node)) {
        for (const item of node) walk(item)
      } else if (isPlainObject(node)) {
        if ('dataset_id' in node && 'column' in node) {
          const id = parsePositiveInt(node.dataset_id)
          if (id !== null) ids.add(id)
        } else {
          for (const val of Object.values(node)) walk(val)
        }
      }
    }
    walk(recipe.parameters)
  }
  return [...ids].sort((a, b) => a - b)
}

/** 计算给定数据集自身及其全部传递下游依赖 ID（用于 UI 防止选择成环上游）。 */
export function findDescendantDatasetIds(
  datasets: readonly Dataset[],
  targetDatasetId: number | null | undefined,
): Set<number> {
  const excluded = new Set<number>()
  if (targetDatasetId === null || targetDatasetId === undefined) return excluded
  const downstreamMap = new Map<number, number[]>()
  for (const ds of datasets) {
    if (ds.status === 'deprecated' || !ds.generator_recipe) continue
    for (const upId of extractRecipeReferencedDatasetIds(ds.generator_recipe)) {
      const list = downstreamMap.get(upId) ?? []
      list.push(ds.id)
      downstreamMap.set(upId, list)
    }
  }
  const queue = [targetDatasetId]
  excluded.add(targetDatasetId)
  while (queue.length > 0) {
    const cur = queue.shift()!
    for (const nextId of downstreamMap.get(cur) ?? []) {
      if (!excluded.has(nextId)) {
        excluded.add(nextId)
        queue.push(nextId)
      }
    }
  }
  return excluded
}

/**
 * 与 contracts.public_format.PUBLIC_UNIT_VOCABULARY 及 backend iesplan.core.units.units_compatible
 * 对齐的单位量纲表与复合单位解析器。注册顺序保留别名优先级（如“度”优先归属能量 kWh）。
 */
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

function matchesAllowedModes(
  sourceMode: string | null,
  isPriceSeries: boolean,
  allowedModes: readonly string[],
): boolean {
  if (allowedModes.length === 0) return true
  if (isPriceSeries) {
    return allowedModes.includes('price_series')
  }
  return Boolean(sourceMode && allowedModes.includes(sourceMode))
}

/** 收集项目中满足引用的可选 (dataset_id, column) 列表（含尚未执行的生成器静态声明列）。 */
export function collectSelectableColumns(
  datasets: readonly Dataset[],
  latestVersionByDs: Readonly<Record<number, DatasetVersion | undefined>>,
  excludedIds: ReadonlySet<number>,
  constraint?: DataReferenceSchemaConstraint,
): SelectableColumnOption[] {
  const allowedModes = constraint?.allowedModes ?? []
  const unitCompatibleWith = constraint?.unitCompatibleWith ?? []
  const options: SelectableColumnOption[] = []

  for (const ds of datasets) {
    if (ds.status === 'deprecated' || excludedIds.has(ds.id)) continue
    const latest = latestVersionByDs[ds.id]
    const isGenerator = Boolean(ds.generator_recipe)
    let isPriceSeries = false
    let sourceMode: string | null = null
    let resolution: string | null = null
    let cols: GeneratorDeclaredColumn[] = []

    if (ds.generator_recipe?.declared_output) {
      const decl = ds.generator_recipe.declared_output
      isPriceSeries = decl.schema === 'ies.price-series'
      sourceMode = decl.source_mode || null
      resolution = (typeof decl.resolution === 'string' && decl.resolution) || latest?.resolution || null
      cols = Array.isArray(decl.columns) ? decl.columns : []
    } else if (latest) {
      isPriceSeries =
        Boolean(latest.quality_report?.price_object_id) ||
        latest.quality_report?.schema === 'ies.price-series'
      sourceMode = latest.quality_report?.source_mode ?? 'data_repeat'
      resolution = latest.resolution || null
      const names = new Set<string>([
        ...Object.keys(latest.units ?? {}),
        ...Object.keys(latest.fields ?? {}),
      ])
      names.delete('step')
      names.delete('timestamp')
      cols = [...names].map((name) => ({
        name,
        unit: latest.units?.[name] ?? latest.fields?.[name]?.unit ?? latest.quality_report?.unit ?? null,
      }))
    } else {
      continue
    }

    if (!matchesAllowedModes(sourceMode, isPriceSeries, allowedModes)) continue

    for (const col of cols) {
      if (!unitsCompatible(col.unit, unitCompatibleWith)) continue
      options.push({
        datasetId: ds.id,
        datasetName: ds.name,
        column: col.name,
        unit: col.unit,
        resolution,
        sourceMode,
        isPriceSeries,
        isGenerator,
        hasVersions: Boolean(latest),
      })
    }
  }
  return options
}

/** 从插件 parameters_schema 提取单个标量或字段的默认参数值对象。 */
export function buildDefaultGeneratorParameters(
  schema: Record<string, unknown> | null | undefined,
): Record<string, unknown> {
  const out: Record<string, unknown> = {}
  if (!schema || !isPlainObject(schema.properties)) return out
  for (const [key, rawProp] of Object.entries(schema.properties)) {
    if (!isPlainObject(rawProp)) continue
    if (rawProp.default !== undefined) {
      out[key] = rawProp.default
    } else if (isPlainObject(rawProp.data_reference)) {
      out[key] = { dataset_id: '', column: '' }
    } else if (rawProp.type === 'array' && isPlainObject(rawProp.items)) {
      out[key] = [buildDefaultArrayItem(rawProp.items)]
    }
  }
  return out
}

export function buildDefaultArrayItem(itemSchema: Record<string, unknown>): Record<string, unknown> {
  if (isPlainObject(itemSchema.data_reference)) {
    return { dataset_id: '', column: '' }
  }
  const item: Record<string, unknown> = {}
  if (!isPlainObject(itemSchema.properties)) return item
  for (const [k, rawProp] of Object.entries(itemSchema.properties)) {
    if (!isPlainObject(rawProp)) continue
    if (rawProp.default !== undefined) {
      item[k] = rawProp.default
    } else if (isPlainObject(rawProp.data_reference)) {
      item[k] = { dataset_id: '', column: '' }
    }
  }
  return item
}

/** 从插件 parameters_schema 提取参数字段的 data_reference 约束。 */
export function readDataReferenceConstraint(
  propSchema: Record<string, unknown> | null | undefined,
): DataReferenceSchemaConstraint | null {
  if (!propSchema || !isPlainObject(propSchema.data_reference)) return null
  const ref = propSchema.data_reference
  const allowedModes = Array.isArray(ref.allowed_modes)
    ? ref.allowed_modes.filter((x): x is string => typeof x === 'string')
    : []
  let unitCompatibleWith: string[] = []
  if (typeof ref.unit_compatible_with === 'string' && ref.unit_compatible_with.trim()) {
    unitCompatibleWith = [ref.unit_compatible_with.trim()]
  } else if (Array.isArray(ref.unit_compatible_with)) {
    unitCompatibleWith = ref.unit_compatible_with
      .filter((x): x is string => typeof x === 'string' && Boolean(x.trim()))
      .map((x) => x.trim())
  }
  return { allowedModes, unitCompatibleWith }
}

function resolveContractField(
  spec: unknown,
  parameters: Record<string, unknown>,
  schema: Record<string, unknown> | null | undefined,
): string {
  if (typeof spec === 'string') return spec
  if (isPlainObject(spec) && typeof spec.from_param === 'string') {
    const paramName = spec.from_param
    const current = parameters[paramName]
    if (typeof current === 'string' && current.trim()) return current.trim()
    if (schema && isPlainObject(schema.properties)) {
      const p = schema.properties[paramName]
      if (isPlainObject(p) && typeof p.default === 'string') return p.default
    }
  }
  return ''
}

/** 依据插件 output_contract 与当前参数草稿实时推导静态输出预览。 */
export function deriveStaticOutputPreview(
  plugin: StageCatalogEntryDto | null | undefined,
  parameters: Record<string, unknown>,
  allColumns: readonly SelectableColumnOption[],
): StaticOutputPreview | null {
  if (!plugin || !isPlainObject(plugin.output_contract)) return null
  const contract = plugin.output_contract
  const schema = typeof contract.schema === 'string' ? contract.schema : 'ies.device-data'
  const sourceMode = resolveContractField(contract.source_mode, parameters, plugin.parameters_schema) || 'data_repeat'

  if (schema === 'ies.price-series') {
    const unit = resolveContractField(contract.unit, parameters, plugin.parameters_schema) || 'CNY/kWh'
    return { schema, sourceMode, columns: [{ name: 'price', unit }] }
  }

  const kind = typeof contract.kind === 'string' ? contract.kind : 'fixed_columns'
  if (kind === 'fixed_columns') {
    const rawCols = Array.isArray(contract.columns) ? contract.columns : []
    const columns: GeneratorDeclaredColumn[] = rawCols
      .filter((c): c is Record<string, unknown> => isPlainObject(c) && typeof c.name === 'string')
      .map((c) => ({
        name: String(c.name),
        unit: typeof c.unit === 'string' ? c.unit : null,
      }))
    return { schema, sourceMode, columns }
  }

  if (kind === 'from_references') {
    const sourceParam = typeof contract.source_param === 'string' ? contract.source_param : ''
    const rawSource = sourceParam ? parameters[sourceParam] : undefined
    const lookupUnit = (dsId: unknown, colName: unknown): string | null => {
      const id = parsePositiveInt(dsId)
      if (id === null || typeof colName !== 'string') return null
      return allColumns.find((c) => c.datasetId === id && c.column === colName)?.unit ?? null
    }
    const columns: GeneratorDeclaredColumn[] = []
    if (isPlainObject(rawSource) && typeof rawSource.column === 'string' && rawSource.column.trim()) {
      columns.push({
        name: rawSource.column.trim(),
        unit: lookupUnit(rawSource.dataset_id, rawSource.column.trim()),
      })
    } else if (Array.isArray(rawSource)) {
      for (const item of rawSource) {
        if (!isPlainObject(item)) continue
        const src = isPlainObject(item.source) ? item.source : item
        const srcCol = typeof src.column === 'string' ? src.column.trim() : ''
        if (!srcCol) continue
        const outCol =
          typeof item.output_column === 'string' && item.output_column.trim()
            ? item.output_column.trim()
            : srcCol
        columns.push({
          name: outCol,
          unit: lookupUnit(src.dataset_id, srcCol),
        })
      }
    }
    return { schema, sourceMode, columns }
  }

  return { schema, sourceMode, columns: [] }
}
