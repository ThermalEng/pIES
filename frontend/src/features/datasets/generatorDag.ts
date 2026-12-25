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
import { CURRENCY_ALIAS_MAP, SUPPORTED_CURRENCIES, computeProjectHorizonSteps, stepsPerDayForResolution } from '../../shared/units'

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
  rowCount?: number | null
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
  allowedModes: readonly string[],
): boolean {
  if (allowedModes.length === 0) return true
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
    let sourceMode: string | null = null
    let resolution: string | null = null
    let cols: GeneratorDeclaredColumn[] = []

    if (ds.generator_recipe?.declared_output) {
      const decl = ds.generator_recipe.declared_output
      sourceMode = decl.source_mode || null
      resolution = (typeof decl.resolution === 'string' && decl.resolution) || latest?.resolution || null
      cols = Array.isArray(decl.columns) ? decl.columns : []
    } else if (latest) {
      sourceMode = latest.quality_report?.source_mode ?? 'data_full'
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

    if (!matchesAllowedModes(sourceMode, allowedModes)) continue

    for (const col of cols) {
      if (!unitsCompatible(col.unit, unitCompatibleWith)) continue
      options.push({
        datasetId: ds.id,
        datasetName: ds.name,
        column: col.name,
        unit: col.unit,
        resolution,
        rowCount: latest?.quality_report?.row_count ?? null,
        sourceMode,
        isPriceSeries: false,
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
      out[key] = Array.isArray(rawProp.default)
        ? rawProp.default.map((item) => (isPlainObject(item) ? { ...item } : item))
        : isPlainObject(rawProp.default)
          ? { ...rawProp.default }
          : rawProp.default
    } else if (isPlainObject(rawProp.data_reference)) {
      out[key] = { dataset_id: '', column: '' }
    } else if (rawProp.type === 'array' && isPlainObject(rawProp.items)) {
      out[key] = [buildDefaultArrayItem(rawProp.items)]
    }
  }
  // If any top-level property carries formula_expression, pre-fill a clean default alias on empty first row
  for (const rawProp of Object.values(schema.properties)) {
    if (!isPlainObject(rawProp) || !isPlainObject(rawProp.formula_expression)) continue
    const rule = rawProp.formula_expression
    const inputsField = typeof rule.inputs_field === 'string' ? rule.inputs_field : ''
    const aliasField = typeof rule.alias_field === 'string' ? rule.alias_field : ''
    if (!inputsField || !aliasField) continue
    const rows = out[inputsField]
    if (Array.isArray(rows)) {
      const reserved = new Set<string>([
        ...(Array.isArray(rule.allowed_functions)
          ? rule.allowed_functions.filter((x): x is string => typeof x === 'string')
          : DEFAULT_FORMULA_FUNCTIONS),
        ...(Array.isArray(rule.builtin_vars)
          ? rule.builtin_vars.filter((x): x is string => typeof x === 'string')
          : DEFAULT_FORMULA_BUILTIN_VARS),
      ])
      const existing = new Set<string>()
      for (const row of rows) {
        if (!isPlainObject(row)) continue
        const cur = typeof row[aliasField] === 'string' ? row[aliasField].trim() : ''
        if (cur) {
          existing.add(cur)
        } else {
          const suggested = suggestFormulaAlias(existing, reserved)
          row[aliasField] = suggested
          existing.add(suggested)
        }
      }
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

function resolveSourceModeFromReferences(
  sourceParam: string,
  parameters: Record<string, unknown>,
  allColumns: readonly SelectableColumnOption[],
  projectBaseline?: { resolution?: string | null; start_year?: number | null; operation_years?: number | null } | null,
): string {
  const rawSource = sourceParam ? parameters[sourceParam] : undefined
  const matched: SelectableColumnOption[] = []
  const collectRef = (candidate: unknown) => {
    if (!isPlainObject(candidate)) return
    const src = isPlainObject(candidate.source) ? candidate.source : candidate
    const id = parsePositiveInt(src.dataset_id)
    const col = typeof src.column === 'string' ? src.column.trim() : ''
    if (id === null || !col) return
    const opt = allColumns.find((c) => c.datasetId === id && c.column === col)
    if (opt) matched.push(opt)
  }
  if (Array.isArray(rawSource)) {
    for (const item of rawSource) collectRef(item)
  } else {
    collectRef(rawSource)
  }
  if (matched.length === 0) return ''
  const horizonPoints = computeProjectHorizonSteps(projectBaseline)
  const allFull = matched.every((opt) => {
    if (opt.sourceMode !== 'data_full') return false
    if (
      horizonPoints !== null &&
      opt.rowCount !== null &&
      opt.rowCount !== undefined &&
      opt.rowCount !== horizonPoints
    ) {
      return false
    }
    return true
  })
  return allFull ? 'data_full' : 'data_raw'
}

/** 依据插件 output_contract 与当前参数草稿实时推导静态输出预览。 */
export function deriveStaticOutputPreview(
  plugin: StageCatalogEntryDto | null | undefined,
  parameters: Record<string, unknown>,
  allColumns: readonly SelectableColumnOption[],
  projectBaseline?: { resolution?: string | null; start_year?: number | null; operation_years?: number | null } | null,
): StaticOutputPreview | null {
  if (!plugin || !isPlainObject(plugin.output_contract)) return null
  const contract = plugin.output_contract
  const schema = typeof contract.schema === 'string' ? contract.schema : 'ies.device-data'
  let sourceMode = ''
  if (isPlainObject(contract.source_mode) && typeof contract.source_mode.from_references === 'string') {
    sourceMode = resolveSourceModeFromReferences(
      contract.source_mode.from_references,
      parameters,
      allColumns,
      projectBaseline,
    )
  } else {
    sourceMode = resolveContractField(contract.source_mode, parameters, plugin.parameters_schema) || 'data_full'
  }

  const kind = typeof contract.kind === 'string' ? contract.kind : 'fixed_columns'
  if (kind === 'fixed_columns') {
    const rawCols = Array.isArray(contract.columns) ? contract.columns : []
    const columns: GeneratorDeclaredColumn[] = rawCols
      .filter((c): c is Record<string, unknown> => isPlainObject(c))
      .map((c) => ({
        name: resolveContractField(c.name, parameters, plugin.parameters_schema),
        unit: resolveContractField(c.unit, parameters, plugin.parameters_schema),
      }))
      .filter((c) => Boolean(c.name))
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

const DAILY_SLOTS = 48
const GROWTH_PERIOD_DAYS: Readonly<Record<string, number>> = {
  day: 1,
  week: 7,
  year: 365,
}

function slotToHhmm(slot: number): string {
  const hh = String(Math.floor(slot / 2)).padStart(2, '0')
  const mm = slot % 2 === 1 ? '30' : '00'
  return `${hh}:${mm}`
}

function parseHalfHourSlot(raw: unknown, allow24: boolean): number | null {
  if (typeof raw !== 'string') return null
  const text = raw.trim()
  if (!/^\d{2}:\d{2}$/.test(text)) return null
  const hh = Number(text.slice(0, 2))
  const mm = Number(text.slice(3, 5))
  if (mm !== 0 && mm !== 30) return null
  if (hh === 24 && mm === 0 && allow24) return DAILY_SLOTS
  if (hh >= 0 && hh <= 23) return hh * 2 + (mm === 30 ? 1 : 0)
  return null
}

function compressSlotRanges(slots: number[]): string[] {
  if (slots.length === 0) return []
  const ordered = [...new Set(slots)].sort((a, b) => a - b)
  const out: string[] = []
  let start = ordered[0]
  let prev = ordered[0]
  for (let i = 1; i < ordered.length; i++) {
    const s = ordered[i]
    if (s === prev + 1) {
      prev = s
    } else {
      out.push(`${slotToHhmm(start)}-${slotToHhmm(prev + 1)}`)
      start = prev = s
    }
  }
  out.push(`${slotToHhmm(start)}-${slotToHhmm(prev + 1)}`)
  return out
}

export interface DailyScheduleCheckResult {
  ok: boolean
  coveredSlots: number
  error: string | null
}

/** 校验带 daily_schedule 标注的 24 小时半小时粒度时段表（前端保存前预检，与后端 dag.py 保持一致）。 */
export function validateDailySchedulePeriods(
  periods: unknown,
  resolution: string | null | undefined,
  locale: 'zh' | 'en',
  options?: { requireExactCoverage?: boolean; rejectSubResolutionBoundaries?: boolean },
): DailyScheduleCheckResult {
  const zh = locale === 'zh'
  const requireExact = options?.requireExactCoverage ?? true
  const rejectSubRes = options?.rejectSubResolutionBoundaries ?? true
  if (!Array.isArray(periods) || periods.length === 0) {
    return {
      ok: false,
      coveredSlots: 0,
      error: zh ? '至少需要配置 1 个时段' : 'At least 1 period is required',
    }
  }

  const counts = new Array<number>(DAILY_SLOTS).fill(0)
  for (let i = 0; i < periods.length; i++) {
    const row = periods[i]
    if (!isPlainObject(row)) {
      return {
        ok: false,
        coveredSlots: 0,
        error: zh ? `时段 #${i + 1} 格式无效` : `Period #${i + 1} is invalid`,
      }
    }
    const startSlot = parseHalfHourSlot(row.start, false)
    const endSlot = parseHalfHourSlot(row.end, true)
    if (startSlot === null) {
      return {
        ok: false,
        coveredSlots: 0,
        error: zh
          ? `时段 #${i + 1} 起始时间无效（须为 00:00–23:30 的半小时整点）`
          : `Period #${i + 1} start time must be 00:00–23:30 at 30-min granularity`,
      }
    }
    if (endSlot === null || endSlot === 0) {
      return {
        ok: false,
        coveredSlots: 0,
        error: zh
          ? `时段 #${i + 1} 结束时间无效（须为 00:30–24:00 的半小时整点）`
          : `Period #${i + 1} end time must be 00:30–24:00 at 30-min granularity`,
      }
    }
    if (startSlot === endSlot) {
      return {
        ok: false,
        coveredSlots: 0,
        error: zh
          ? `时段 #${i + 1} 起始与结束时间不能相同（${String(row.start)}）`
          : `Period #${i + 1} start and end cannot be identical (${String(row.start)})`,
      }
    }
    if (rejectSubRes && resolution === '1h' && (startSlot % 2 !== 0 || endSlot % 2 !== 0)) {
      return {
        ok: false,
        coveredSlots: 0,
        error: zh
          ? `当前项目分辨率为 1h，时段 #${i + 1}（${String(row.start)}-${String(row.end)}）不允许半小时（:30）边界`
          : `1h project resolution does not allow :30 boundaries in period #${i + 1} (${String(row.start)}-${String(row.end)})`,
      }
    }
    if (startSlot < endSlot) {
      for (let s = startSlot; s < endSlot; s++) counts[s] += 1
    } else {
      for (let s = startSlot; s < DAILY_SLOTS; s++) counts[s] += 1
      for (let s = 0; s < endSlot; s++) counts[s] += 1
    }
  }

  const coveredSlots = counts.filter((c) => c > 0).length
  if (requireExact) {
    const overlaps: number[] = []
    const missing: number[] = []
    for (let s = 0; s < DAILY_SLOTS; s++) {
      if (counts[s] > 1) overlaps.push(s)
      else if (counts[s] === 0) missing.push(s)
    }
    if (overlaps.length > 0) {
      const text = compressSlotRanges(overlaps).join(', ')
      return {
        ok: false,
        coveredSlots,
        error: zh ? `时段存在重叠：${text}` : `Overlapping periods: ${text}`,
      }
    }
    if (missing.length > 0) {
      const text = compressSlotRanges(missing).join(', ')
      return {
        ok: false,
        coveredSlots,
        error: zh ? `未覆盖全天 24 小时，缺失时段：${text}` : `Incomplete 24h coverage; missing: ${text}`,
      }
    }
  }
  return { ok: true, coveredSlots, error: null }
}

/** 校验带 period_multiple_of_source 标注的增长周期是否为原始输入数据长度的整数倍。 */
export function validatePeriodMultipleOfSource(
  params: Record<string, unknown>,
  rule: Record<string, unknown>,
  propertiesSchema: Record<string, unknown> | null | undefined,
  columns: readonly SelectableColumnOption[],
  projectBaseline: { resolution?: string | null; start_year?: number | null; operation_years?: number | null } | null | undefined,
  locale: 'zh' | 'en',
): string | null {
  const zh = locale === 'zh'
  const enabledField = typeof rule.enabled_field === 'string' ? rule.enabled_field : ''
  const periodField = typeof rule.period_field === 'string' ? rule.period_field : ''
  const sourceField = typeof rule.source_field === 'string' ? rule.source_field : ''
  if (!enabledField || !periodField || !sourceField) return null
  if (!params[enabledField]) return null

  let period = typeof params[periodField] === 'string' ? params[periodField] : ''
  if (!period && propertiesSchema && isPlainObject(propertiesSchema[periodField])) {
    const def = (propertiesSchema[periodField] as Record<string, unknown>).default
    if (typeof def === 'string') period = def
  }
  const days = GROWTH_PERIOD_DAYS[period]
  if (!days || !projectBaseline?.resolution) return null
  if (!['15min', '30min', '1h'].includes(projectBaseline.resolution)) return null
  const stepsPerDay = stepsPerDayForResolution(projectBaseline.resolution)
  const periodSteps = days * stepsPerDay

  const srcVal = params[sourceField]
  if (!isPlainObject(srcVal)) return null
  const dsId = parsePositiveInt(srcVal.dataset_id)
  if (dsId === null) return null
  const colOpt = columns.find((c) => c.datasetId === dsId)
  if (!colOpt) return null

  let sourceRows = colOpt.rowCount ?? null
  if (sourceRows === null && colOpt.sourceMode === 'data_full') {
    sourceRows = computeProjectHorizonSteps(projectBaseline)
  }
  if (!sourceRows || sourceRows <= 0) return null

  if (periodSteps % sourceRows !== 0) {
    return zh
      ? `增长周期（${period} = ${periodSteps} 步）不是原始输入数据长度（${sourceRows} 步）的整数倍`
      : `Growth period (${period} = ${periodSteps} steps) must be an integer multiple of source length (${sourceRows} steps)`
  }
  return null
}

export const DEFAULT_FORMULA_FUNCTIONS: readonly string[] = [
  'abs',
  'min',
  'max',
  'clip',
  'round',
  'floor',
  'ceil',
  'sqrt',
  'pow',
  'exp',
  'log',
  'sin',
  'cos',
  'if_else',
]

export const DEFAULT_FORMULA_BUILTIN_VARS: readonly string[] = [
  'step',
  'hour_of_day',
  'day_of_year',
  'month',
  'year',
]

const FORMULA_FUNC_ARITY: Readonly<Record<string, readonly [number, number | null]>> = {
  abs: [1, 1],
  min: [2, null],
  max: [2, null],
  clip: [3, 3],
  round: [1, 2],
  floor: [1, 1],
  ceil: [1, 1],
  sqrt: [1, 1],
  pow: [2, 2],
  exp: [1, 1],
  log: [1, 1],
  sin: [1, 1],
  cos: [1, 1],
  if_else: [3, 3],
}

const PYTHON_KEYWORDS = new Set<string>([
  'False', 'None', 'True', 'and', 'as', 'assert', 'async', 'await', 'break',
  'class', 'continue', 'def', 'del', 'elif', 'else', 'except', 'finally',
  'for', 'from', 'global', 'if', 'import', 'in', 'is', 'lambda', 'nonlocal',
  'not', 'or', 'pass', 'raise', 'return', 'try', 'while', 'with', 'yield',
])

const FORMULA_ALIAS_RE = /^[a-zA-Z_][a-zA-Z0-9_]*$/

/** 为多列公式输入行建议唯一合法变量代码（优先清理后的列名，否则 x1/x2/...）。 */
export function suggestFormulaAlias(
  existingAliases: Iterable<string>,
  reservedNames?: Iterable<string>,
  preferredColumn?: string | null,
): string {
  const taken = new Set<string>()
  for (const a of existingAliases) {
    if (a.trim()) taken.add(a.trim())
  }
  if (reservedNames) {
    for (const r of reservedNames) {
      if (r.trim()) taken.add(r.trim())
    }
  }
  if (preferredColumn && preferredColumn.trim()) {
    let cleaned = preferredColumn.trim().replace(/[^a-zA-Z0-9_]/g, '_')
    if (/^[0-9]/.test(cleaned)) cleaned = `_${cleaned}`
    if (
      FORMULA_ALIAS_RE.test(cleaned) &&
      !PYTHON_KEYWORDS.has(cleaned) &&
      !taken.has(cleaned)
    ) {
      return cleaned
    }
  }
  for (let i = 1; i < 10000; i++) {
    const candidate = `x${i}`
    if (!taken.has(candidate) && !PYTHON_KEYWORDS.has(candidate)) {
      return candidate
    }
  }
  return 'x_col'
}

/** 校验带 equal_length_inputs 标注的输入列具有一致的时间分辨率与完全相同的数据长度。 */
export function validateEqualLengthInputs(
  params: Record<string, unknown>,
  rule: Record<string, unknown>,
  columns: readonly SelectableColumnOption[],
  projectBaseline: { resolution?: string | null; start_year?: number | null; operation_years?: number | null } | null | undefined,
  locale: 'zh' | 'en',
): string | null {
  const zh = locale === 'zh'
  const inputsField = typeof rule.inputs_field === 'string' ? rule.inputs_field : ''
  const sourceField = typeof rule.source_field === 'string' ? rule.source_field : ''
  if (!inputsField) return null
  const rawInputs = params[inputsField]
  if (!Array.isArray(rawInputs) || rawInputs.length === 0) return null

  let firstRes: { label: string; res: string } | null = null
  let firstLen: { label: string; rows: number } | null = null

  for (const item of rawInputs) {
    if (!isPlainObject(item)) continue
    const src = sourceField ? item[sourceField] : item
    if (!isPlainObject(src)) continue
    const dsId = parsePositiveInt(src.dataset_id)
    const colName = typeof src.column === 'string' ? src.column.trim() : ''
    if (dsId === null || !colName) continue
    const opt = columns.find((c) => c.datasetId === dsId && c.column === colName)
    if (!opt) continue
    const alias = typeof item.alias === 'string' && item.alias.trim() ? item.alias.trim() : ''
    const label = alias ? `${alias} (#${dsId}.${colName})` : `#${dsId}.${colName}`

    if (opt.resolution) {
      if (projectBaseline?.resolution && opt.resolution !== projectBaseline.resolution) {
        return zh
          ? `输入列 ${label} 的时间分辨率（${opt.resolution}）与当前项目基线分辨率（${projectBaseline.resolution}）不一致`
          : `Input ${label} resolution (${opt.resolution}) does not match project baseline (${projectBaseline.resolution})`
      }
      if (!firstRes) {
        firstRes = { label, res: opt.resolution }
      } else if (opt.resolution !== firstRes.res) {
        return zh
          ? `输入列时间分辨率不一致：${firstRes.label} 为 ${firstRes.res}，而 ${label} 为 ${opt.resolution}`
          : `Input resolutions differ: ${firstRes.label} (${firstRes.res}) vs ${label} (${opt.resolution})`
      }
    }

    let rows = opt.rowCount ?? null
    if (rows === null && opt.sourceMode === 'data_full') {
      rows = computeProjectHorizonSteps(projectBaseline)
    }
    if (rows !== null && rows > 0) {
      if (!firstLen) {
        firstLen = { label, rows }
      } else if (rows !== firstLen.rows) {
        return zh
          ? `输入数据列长度不一致（${firstLen.label}: ${firstLen.rows} 步 vs ${label}: ${rows} 步），不允许不同长度混算`
          : `Input lengths differ (${firstLen.label}: ${firstLen.rows} steps vs ${label}: ${rows} steps); mixed-length synthesis is not allowed`
      }
    }
  }
  return null
}

type FormulaTokenKind = 'NUMBER' | 'IDENT' | 'OP' | 'LPAREN' | 'RPAREN' | 'COMMA' | 'EOF'
interface FormulaToken {
  kind: FormulaTokenKind
  value: string
}

function tokenizeFormula(expr: string, zh: boolean): { tokens: FormulaToken[]; error: string | null } {
  const tokens: FormulaToken[] = []
  let i = 0
  const n = expr.length
  while (i < n) {
    const ch = expr[i]
    if (/\s/.test(ch)) {
      i++
      continue
    }
    if (ch === '(') {
      tokens.push({ kind: 'LPAREN', value: '(' })
      i++
      continue
    }
    if (ch === ')') {
      tokens.push({ kind: 'RPAREN', value: ')' })
      i++
      continue
    }
    if (ch === ',') {
      tokens.push({ kind: 'COMMA', value: ',' })
      i++
      continue
    }
    const two = expr.slice(i, i + 2)
    if (two === '**' || two === '<=' || two === '>=' || two === '==' || two === '!=') {
      tokens.push({ kind: 'OP', value: two })
      i += 2
      continue
    }
    if ('+-*/<>'.includes(ch)) {
      tokens.push({ kind: 'OP', value: ch })
      i++
      continue
    }
    // Number literal (int, float, scientific notation like 1e-5, .5)
    if (/[0-9]/.test(ch) || (ch === '.' && i + 1 < n && /[0-9]/.test(expr[i + 1]))) {
      const match = /^(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?/.exec(expr.slice(i))
      if (!match) {
        return {
          tokens: [],
          error: zh ? `位置 ${i + 1} 处数字字面量无效` : `Invalid numeric literal at position ${i + 1}`,
        }
      }
      const numVal = Number(match[0])
      if (!Number.isFinite(numVal)) {
        return {
          tokens: [],
          error: zh ? `数值常量超出有限范围：${match[0]}` : `Non-finite numeric literal: ${match[0]}`,
        }
      }
      tokens.push({ kind: 'NUMBER', value: match[0] })
      i += match[0].length
      continue
    }
    if (/[a-zA-Z_]/.test(ch)) {
      const match = /^[a-zA-Z_][a-zA-Z0-9_]*/.exec(expr.slice(i))!
      tokens.push({ kind: 'IDENT', value: match[0] })
      i += match[0].length
      continue
    }
    return {
      tokens: [],
      error: zh ? `公式包含不支持的字符：${ch}` : `Unsupported character in formula: ${ch}`,
    }
  }
  tokens.push({ kind: 'EOF', value: '' })
  return { tokens, error: null }
}

/** 校验带 formula_expression 标注的公式语法、变量代码、白名单函数与参数个数（与后端 dag.py AST 规则对齐）。 */
export function validateFormulaExpression(
  params: Record<string, unknown>,
  fieldKey: string,
  rule: Record<string, unknown>,
  locale: 'zh' | 'en',
): string | null {
  const zh = locale === 'zh'
  const inputsField = typeof rule.inputs_field === 'string' ? rule.inputs_field : ''
  const aliasField = typeof rule.alias_field === 'string' ? rule.alias_field : ''
  const allowedFuncs = new Set<string>(
    Array.isArray(rule.allowed_functions) && rule.allowed_functions.length > 0
      ? rule.allowed_functions.filter((x): x is string => typeof x === 'string')
      : DEFAULT_FORMULA_FUNCTIONS,
  )
  const builtinVars = new Set<string>(
    Array.isArray(rule.builtin_vars) && rule.builtin_vars.length > 0
      ? rule.builtin_vars.filter((x): x is string => typeof x === 'string')
      : DEFAULT_FORMULA_BUILTIN_VARS,
  )

  const rawInputs = params[inputsField]
  if (!Array.isArray(rawInputs) || rawInputs.length === 0) {
    return zh ? '至少需要配置 1 个输入数据列' : 'At least 1 input column is required'
  }
  const declaredAliases = new Set<string>()
  for (let i = 0; i < rawInputs.length; i++) {
    const item = rawInputs[i]
    if (!isPlainObject(item)) {
      return zh ? `输入列 #${i + 1} 格式无效` : `Input item #${i + 1} is invalid`
    }
    const rawAlias = typeof item[aliasField] === 'string' ? item[aliasField].trim() : ''
    if (!rawAlias) {
      return zh ? `输入列 #${i + 1} 缺少变量代码` : `Input #${i + 1} is missing an alias`
    }
    if (!FORMULA_ALIAS_RE.test(rawAlias)) {
      return zh
        ? `输入列 #${i + 1} 变量代码 "${rawAlias}" 非法（须为字母/下划线开头的标识符）`
        : `Input #${i + 1} alias "${rawAlias}" must match ^[a-zA-Z_][a-zA-Z0-9_]*$`
    }
    if (PYTHON_KEYWORDS.has(rawAlias)) {
      return zh
        ? `输入列 #${i + 1} 变量代码 "${rawAlias}" 不能使用保留关键字`
        : `Input #${i + 1} alias "${rawAlias}" cannot be a reserved keyword`
    }
    if (allowedFuncs.has(rawAlias) || builtinVars.has(rawAlias)) {
      return zh
        ? `输入列 #${i + 1} 变量代码 "${rawAlias}" 与内置变量或函数重名`
        : `Input #${i + 1} alias "${rawAlias}" shadows a built-in variable or function`
    }
    if (declaredAliases.has(rawAlias)) {
      return zh ? `输入列变量代码重复："${rawAlias}"` : `Duplicate input alias "${rawAlias}"`
    }
    declaredAliases.add(rawAlias)
  }

  const rawExpr = params[fieldKey]
  const expr = typeof rawExpr === 'string' ? rawExpr.trim() : ''
  if (!expr) {
    return zh ? '请填写合成公式' : 'Formula expression cannot be empty'
  }

  const lexed = tokenizeFormula(expr, zh)
  if (lexed.error) return lexed.error
  const tokens = lexed.tokens
  let pos = 0
  const peek = () => tokens[pos]
  const consume = () => tokens[pos++]
  const allowedNames = new Set<string>([...declaredAliases, ...builtinVars])

  const parseExpr = (): string | null => {
    const err = parseOr()
    if (err) return err
    if (peek().kind === 'IDENT' && peek().value === 'if') {
      consume()
      const condErr = parseOr()
      if (condErr) return condErr
      if (peek().kind !== 'IDENT' || peek().value !== 'else') {
        return zh ? '条件表达式缺少 else 分支' : 'Conditional expression missing "else"'
      }
      consume()
      return parseExpr()
    }
    return null
  }

  const parseOr = (): string | null => {
    let err = parseAnd()
    if (err) return err
    while (peek().kind === 'IDENT' && peek().value === 'or') {
      consume()
      err = parseAnd()
      if (err) return err
    }
    return null
  }

  const parseAnd = (): string | null => {
    let err = parseNot()
    if (err) return err
    while (peek().kind === 'IDENT' && peek().value === 'and') {
      consume()
      err = parseNot()
      if (err) return err
    }
    return null
  }

  const parseNot = (): string | null => {
    if (peek().kind === 'IDENT' && peek().value === 'not') {
      consume()
      return parseNot()
    }
    return parseCompare()
  }

  const parseCompare = (): string | null => {
    let err = parseAdd()
    if (err) return err
    while (
      peek().kind === 'OP' &&
      ['<', '<=', '>', '>=', '==', '!='].includes(peek().value)
    ) {
      consume()
      err = parseAdd()
      if (err) return err
    }
    return null
  }

  const parseAdd = (): string | null => {
    let err = parseMul()
    if (err) return err
    while (peek().kind === 'OP' && (peek().value === '+' || peek().value === '-')) {
      consume()
      err = parseMul()
      if (err) return err
    }
    return null
  }

  const parseMul = (): string | null => {
    let err = parseUnary()
    if (err) return err
    while (peek().kind === 'OP' && (peek().value === '*' || peek().value === '/')) {
      consume()
      err = parseUnary()
      if (err) return err
    }
    return null
  }

  const parseUnary = (): string | null => {
    if (peek().kind === 'OP' && (peek().value === '+' || peek().value === '-')) {
      consume()
      return parseUnary()
    }
    return parsePower()
  }

  const parsePower = (): string | null => {
    const err = parsePrimary()
    if (err) return err
    if (peek().kind === 'OP' && peek().value === '**') {
      consume()
      return parseUnary()
    }
    return null
  }

  const parsePrimary = (): string | null => {
    const tok = peek()
    if (tok.kind === 'NUMBER') {
      consume()
      return null
    }
    if (tok.kind === 'LPAREN') {
      consume()
      const err = parseExpr()
      if (err) return err
      if (peek().kind !== 'RPAREN') {
        return zh ? '公式括号未闭合，缺少 ")"' : 'Unmatched parenthesis: missing ")"'
      }
      consume()
      return null
    }
    if (tok.kind === 'IDENT') {
      const name = tok.value
      consume()
      if (peek().kind === 'LPAREN') {
        if (!allowedFuncs.has(name)) {
          return zh
            ? `公式调用了未允许的函数 "${name}"`
            : `Function "${name}" is not allowed`
        }
        consume() // '('
        let argCount = 0
        if (peek().kind !== 'RPAREN') {
          while (true) {
            const argErr = parseExpr()
            if (argErr) return argErr
            argCount++
            if (peek().kind === 'COMMA') {
              consume()
              continue
            }
            break
          }
        }
        if (peek().kind !== 'RPAREN') {
          return zh ? `函数 ${name}(...) 缺少闭合括号 ")"` : `Missing ")" in call to ${name}(...)`
        }
        consume() // ')'
        const arity = FORMULA_FUNC_ARITY[name]
        if (arity) {
          const [minArgs, maxArgs] = arity
          if (argCount < minArgs || (maxArgs !== null && argCount > maxArgs)) {
            const expStr =
              maxArgs === null
                ? (zh ? `至少 ${minArgs} 个` : `at least ${minArgs}`)
                : minArgs === maxArgs
                  ? `${minArgs}`
                  : `${minArgs}-${maxArgs}`
            return zh
              ? `函数 ${name} 参数数量错误：需要 ${expStr} 个参数，实际提供了 ${argCount} 个`
              : `Function ${name} expects ${expStr} argument(s), got ${argCount}`
          }
        }
        return null
      }
      if (PYTHON_KEYWORDS.has(name)) {
        return zh ? `公式语法错误：意外的关键字 "${name}"` : `Syntax error: unexpected keyword "${name}"`
      }
      if (!allowedNames.has(name)) {
        if (allowedFuncs.has(name)) {
          return zh
            ? `函数 "${name}" 须以调用形式 ${name}(...) 使用`
            : `Function "${name}" must be called as ${name}(...)`
        }
        return zh
          ? `公式包含未声明的标识符 "${name}"`
          : `Unknown identifier "${name}" in formula`
      }
      return null
    }
    return zh
      ? `公式语法错误：意外的符号 "${tok.value || '结尾'}"`
      : `Formula syntax error near "${tok.value || 'end of expression'}"`
  }

  const parseErr = parseExpr()
  if (parseErr) return parseErr
  if (peek().kind !== 'EOF') {
    const extra = peek().value
    if (extra === ')') {
      return zh ? '公式存在多余的右括号 ")"' : 'Unmatched closing parenthesis ")"'
    }
    return zh
      ? `公式语法错误：多余的符号 "${extra}"`
      : `Unexpected token "${extra}" in formula`
  }
  return null
}

/** 统一运行 parameters_schema 上的通用业务标注预检（daily_schedule、period_multiple_of_source、equal_length_inputs、formula_expression）。 */
export function validateGeneratorParameterSemantics(
  schema: Record<string, unknown> | null | undefined,
  params: Record<string, unknown>,
  columns: readonly SelectableColumnOption[],
  projectBaseline: { resolution?: string | null; start_year?: number | null; operation_years?: number | null } | null | undefined,
  locale: 'zh' | 'en',
): string | null {
  if (!schema) return null
  const props = isPlainObject(schema.properties) ? schema.properties : null

  if (isPlainObject(schema.period_multiple_of_source)) {
    const err = validatePeriodMultipleOfSource(
      params,
      schema.period_multiple_of_source,
      props,
      columns,
      projectBaseline,
      locale,
    )
    if (err) return err
  }
  if (isPlainObject(schema.equal_length_inputs)) {
    const err = validateEqualLengthInputs(
      params,
      schema.equal_length_inputs,
      columns,
      projectBaseline,
      locale,
    )
    if (err) return err
  }
  if (!props) return null
  for (const [key, rawProp] of Object.entries(props)) {
    if (!isPlainObject(rawProp)) continue
    if (isPlainObject(rawProp.daily_schedule) && key in params) {
      const check = validateDailySchedulePeriods(params[key], projectBaseline?.resolution, locale, {
        requireExactCoverage: rawProp.daily_schedule.require_exact_coverage !== false,
        rejectSubResolutionBoundaries: rawProp.daily_schedule.reject_sub_resolution_boundaries !== false,
      })
      if (!check.ok && check.error) return check.error
    }
    if (isPlainObject(rawProp.formula_expression)) {
      const err = validateFormulaExpression(
        params,
        key,
        rawProp.formula_expression,
        locale,
      )
      if (err) return err
    }
    if (isPlainObject(rawProp.period_multiple_of_source)) {
      const err = validatePeriodMultipleOfSource(
        params,
        rawProp.period_multiple_of_source,
        props,
        columns,
        projectBaseline,
        locale,
      )
      if (err) return err
    }
  }
  return null
}
