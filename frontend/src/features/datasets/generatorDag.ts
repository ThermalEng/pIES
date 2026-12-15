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

export interface DataReferenceSchemaConstraint {
  allowedModes: string[]
  unitCompatibleWith: string[]
}

export interface SelectableColumnOption {
  datasetId: number
  datasetName: string
  column: string
  unit: string | null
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

const UNIT_GROUPS: readonly (readonly string[])[] = [
  ['W', 'kW', 'MW', 'GW'],
  ['Wh', 'kWh', 'MWh', 'GWh', 'J', 'kJ', 'MJ', 'GJ'],
  ['W/m2', 'kW/m2', 'W/m^2', 'kW/m^2'],
  ['degC', 'C', 'K'],
  ['kg/s', 't/h', 'kg/h', 'Nm3/h', 'm3/h'],
  ['CNY/kWh', 'CNY/MWh', 'USD/kWh', 'USD/MWh'],
]

function unitsCompatible(actualUnit: string | null, expectedUnits: readonly string[]): boolean {
  if (expectedUnits.length === 0) return true
  if (!actualUnit) return false
  const norm = actualUnit.trim()
  for (const exp of expectedUnits) {
    if (norm === exp.trim()) return true
    for (const grp of UNIT_GROUPS) {
      if (grp.includes(norm) && grp.includes(exp.trim())) return true
    }
  }
  return false
}

function matchesAllowedModes(
  sourceMode: string | null,
  isPriceSeries: boolean,
  allowedModes: readonly string[],
): boolean {
  if (allowedModes.length === 0) return true
  const modeSubset = allowedModes.filter((m) => m !== 'price_series')
  if (isPriceSeries) {
    if (!allowedModes.includes('price_series')) return false
    if (modeSubset.length === 0) return true
    return Boolean(sourceMode && modeSubset.includes(sourceMode))
  }
  if (modeSubset.length === 0) return false
  return Boolean(sourceMode && modeSubset.includes(sourceMode))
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
    let cols: GeneratorDeclaredColumn[] = []

    if (ds.generator_recipe?.declared_output) {
      const decl = ds.generator_recipe.declared_output
      isPriceSeries = decl.schema === 'ies.price-series'
      sourceMode = decl.source_mode || null
      cols = Array.isArray(decl.columns) ? decl.columns : []
    } else if (latest) {
      isPriceSeries =
        Boolean(latest.quality_report?.price_object_id) ||
        latest.quality_report?.schema === 'ies.price-series'
      sourceMode = latest.quality_report?.source_mode ?? 'data_repeat'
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
  const unitCompatibleWith = Array.isArray(ref.unit_compatible_with)
    ? ref.unit_compatible_with.filter((x): x is string => typeof x === 'string')
    : []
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
