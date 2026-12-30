/**
 * 数据生成器插入 / 配方编辑弹窗（1.10.0）。
 *
 * - 支持新建数据生成器数据集（POST /projects/{pid}/datasets，仅存配方不执行）
 *   与编辑已有数据生成器配方（PUT /projects/{pid}/datasets/{id}/generator-recipe）；
 * - 按选中插件的 parameters_schema 动态渲染标量参数、单列 data_reference 下拉选择、
 *   以及多列数组（如 seasonal_joint.series_list[]）增删行；
 * - 下拉引用同时包含源数据集最新版本与上游零版本数据生成器的静态声明输出列，
 *   按 allowed_modes / unit_compatible_with 过滤，并排除自身与传递下游以防止构造环路；
 * - 实时展示依据 output_contract 静态推导的输出列与量纲预览。
 */

import { useEffect, useMemo, useRef, useState } from 'react'

import {
  Alert,
  Badge,
  Button,
  Checkbox,
  Dialog,
  FormField,
  Input,
  Select,
} from '../../components/ui'
import { engineeringText } from '../../components/EngineeringHelp'
import { DiagnosticsList } from '../../components/DiagnosticsList'
import { errorMessage, useI18n } from '../../i18n'
import { ApiError } from '../../types'
import type {
  Dataset,
  DatasetVersion,
  Diagnostic,
  EngineeringSemantics,
  GeneratorRecipe,
} from '../../types'
import type { StageCatalogEntryDto } from '../config'
import { createGeneratorDataset, updateGeneratorRecipe } from './api'
import { OfflineCoordPicker } from './OfflineCoordPicker'
import { formatSeriesDuration } from './mappers'
import {
  DEFAULT_FORMULA_BUILTIN_VARS,
  DEFAULT_FORMULA_FUNCTIONS,
  buildDefaultArrayItem,
  buildDefaultGeneratorParameters,
  collectSelectableColumns,
  deriveStaticOutputPreview,
  findDescendantDatasetIds,
  readDataReferenceConstraint,
  suggestFormulaAlias,
  validateDailySchedulePeriods,
  validateEqualLengthInputs,
  validateFormulaExpression,
  validateGeneratorParameterSemantics,
} from './generatorDag'
import type { SelectableColumnOption } from './generatorDag'

export interface DataGeneratorDialogProps {
  projectId: number
  open: boolean
  plugins: StageCatalogEntryDto[]
  datasets: Dataset[]
  latestVersionByDs: Record<number, DatasetVersion | undefined>
  editingDataset: Dataset | null
  /** 若为 true，提示保存后将自动触发数据序列生成（用于建模页快速入口）。 */
  autoRegenerate?: boolean
  projectBaseline?: {
    resolution?: string | null
    start_year?: number | null
    operation_years?: number | null
  } | null
  onClose: () => void
  onSaved: (dataset: Dataset, isEdit: boolean) => void
}

function isPlainObject(v: unknown): v is Record<string, unknown> {
  return v !== null && typeof v === 'object' && !Array.isArray(v)
}

/** 在公式输入框光标处插入代码片段，按需防粘连自动补单空格。 */
function insertFormulaTokenAtCursor(
  current: string,
  token: string,
  range: [number, number] | null,
): { next: string; caret: number } {
  const start = range ? Math.max(0, Math.min(range[0], current.length)) : current.length
  const end = range ? Math.max(start, Math.min(range[1], current.length)) : current.length
  const before = current.slice(0, start)
  const after = current.slice(end)
  const needSpaceBefore = before.length > 0 && !/[\s(,]$/.test(before) && !/^[),]/.test(token)
  const needSpaceAfter = after.length > 0 && !/^[\s),]/.test(after) && !/^[(]$/.test(token)
  const inserted = `${needSpaceBefore ? ' ' : ''}${token}${needSpaceAfter ? ' ' : ''}`
  return {
    next: `${before}${inserted}${after}`,
    caret: before.length + inserted.length,
  }
}

const FORMULA_FUNC_CHIPS: readonly { name: string; snippet: string }[] = [
  { name: 'max', snippet: 'max(a, b)' },
  { name: 'min', snippet: 'min(a, b)' },
  { name: 'clip', snippet: 'clip(x, lo, hi)' },
  { name: 'if_else', snippet: 'if_else(cond, a, b)' },
  { name: 'abs', snippet: 'abs(x)' },
  { name: 'sqrt', snippet: 'sqrt(x)' },
  { name: 'round', snippet: 'round(x, 2)' },
  { name: 'pow', snippet: 'pow(a, b)' },
  { name: 'floor', snippet: 'floor(x)' },
  { name: 'ceil', snippet: 'ceil(x)' },
  { name: 'exp', snippet: 'exp(x)' },
  { name: 'log', snippet: 'log(x)' },
  { name: 'sin', snippet: 'sin(x)' },
  { name: 'cos', snippet: 'cos(x)' },
]

const FORMULA_BUILTIN_HINTS: Readonly<Record<string, { zh: string; en: string }>> = {
  step: { zh: '时间步序号 (0..N-1)', en: 'Step index (0..N-1)' },
  hour_of_day: { zh: '日内小时 (0..23.75)', en: 'Hour of day (0..23.75)' },
  day_of_year: { zh: '年内第几天 (1..366)', en: 'Day of year (1..366)' },
  month: { zh: '月份 (1..12)', en: 'Month (1..12)' },
  year: { zh: '年份', en: 'Calendar year' },
}

function localizedPluginTitle(plugin: StageCatalogEntryDto, zh: boolean): string {
  const n = plugin.name
  const primary = zh ? n?.zh_cn : n?.en_us
  const fallback = zh ? n?.en_us : n?.zh_cn
  return primary || fallback || plugin.stable_id
}

function propLabel(name: string, prop: Record<string, unknown>, locale: 'zh' | 'en'): string {
  const sem = isPlainObject(prop.engineering_semantics)
    ? (prop.engineering_semantics as EngineeringSemantics)
    : undefined
  return engineeringText(sem?.label, locale) ?? (typeof prop.title === 'string' && prop.title ? prop.title : name)
}

function propHint(prop: Record<string, unknown>, locale: 'zh' | 'en'): string | undefined {
  const sem = isPlainObject(prop.engineering_semantics)
    ? (prop.engineering_semantics as EngineeringSemantics)
    : undefined
  const semDesc = engineeringText(sem?.description, locale)
  if (semDesc) return semDesc
  return typeof prop.description === 'string' && prop.description.trim() ? prop.description : undefined
}

function refOptionKey(opt: SelectableColumnOption): string {
  return `${opt.datasetId}::${opt.column}`
}

function encodeRefValue(val: unknown): string {
  if (!isPlainObject(val)) return ''
  const dsId = val.dataset_id
  const col = val.column
  if ((typeof dsId === 'number' || (typeof dsId === 'string' && dsId.trim())) && typeof col === 'string' && col.trim()) {
    return `${dsId}::${col}`
  }
  return ''
}

function decodeRefValue(encoded: string): { dataset_id: number | ''; column: string } {
  const idx = encoded.indexOf('::')
  if (idx < 0) return { dataset_id: '', column: '' }
  const idNum = Number(encoded.slice(0, idx))
  const col = encoded.slice(idx + 2)
  return { dataset_id: Number.isInteger(idNum) && idNum >= 1 ? idNum : '', column: col }
}

function formatRefOptionLabel(
  opt: SelectableColumnOption,
  zh: boolean,
  projectBaseline?: DataGeneratorDialogProps['projectBaseline'],
): string {
  const unitPart = opt.unit ? ` [${opt.unit}]` : ''
  const resPart = opt.resolution ? ` · ${opt.resolution}` : ''
  const duration = formatSeriesDuration({
    rowCount: opt.rowCount,
    resolution: opt.resolution,
    locale: zh ? 'zh' : 'en',
    projectBaseline,
  })
  const durPart = duration ? ` · ${duration}` : ''
  const modePart = opt.sourceMode ? ` · ${opt.sourceMode}` : ''
  const pendingPart = !opt.hasVersions ? (zh ? ' (待生成)' : ' (pending)') : ''
  return `${opt.datasetName} (#${opt.datasetId}) · ${opt.column}${unitPart}${resPart}${durPart}${modePart}${pendingPart}`
}

function parseDatasetColumnRef(
  rawVal: unknown,
  required: boolean,
  missingError: string,
  invalidError: string,
): { value: { dataset_id: number; column: string } | undefined; error: string | null } {
  if (!isPlainObject(rawVal) || !rawVal.dataset_id || !rawVal.column) {
    if (required) {
      return { value: undefined, error: missingError }
    }
    return { value: undefined, error: null }
  }
  const dsId = Number(rawVal.dataset_id)
  const col = String(rawVal.column).trim()
  if (!Number.isInteger(dsId) || dsId < 1 || !col) {
    return { value: undefined, error: invalidError }
  }
  return { value: { dataset_id: dsId, column: col }, error: null }
}

/** 根据插件 schema 将表单草稿清洗为合法提交参数（转数字/去空可选字符串/校验引用）。 */
function buildSubmittedParameters(
  schema: Record<string, unknown> | null | undefined,
  rawParams: Record<string, unknown>,
  zh: boolean,
): { parameters: Record<string, unknown> | null; error: string | null } {
  if (!schema || !isPlainObject(schema.properties)) {
    return { parameters: {}, error: null }
  }
  const required = new Set(
    Array.isArray(schema.required) ? schema.required.filter((x): x is string => typeof x === 'string') : [],
  )
  const out: Record<string, unknown> = {}

  for (const [key, rawProp] of Object.entries(schema.properties)) {
    if (!isPlainObject(rawProp)) continue
    const val = rawParams[key]
    const label = propLabel(key, rawProp, zh ? 'zh' : 'en')

    if (isPlainObject(rawProp.data_reference)) {
      const parsed = parseDatasetColumnRef(
        val,
        required.has(key),
        zh ? `请为「${label}」选择上游数据列` : `Select an upstream column for "${label}"`,
        zh ? `「${label}」引用的数据列无效` : `Invalid dataset column reference for "${label}"`,
      )
      if (parsed.error) return { parameters: null, error: parsed.error }
      if (parsed.value !== undefined) out[key] = parsed.value
      continue
    }

    if (rawProp.type === 'array' && isPlainObject(rawProp.items)) {
      const minItems = typeof rawProp.minItems === 'number' ? rawProp.minItems : 0
      const itemSchema = rawProp.items
      if (
        itemSchema.type === 'number' ||
        itemSchema.type === 'integer' ||
        itemSchema.type === 'string'
      ) {
        const rawTokens = Array.isArray(val)
          ? val.map((x) => String(x))
          : typeof val === 'string'
            ? val
                .split(/[\s,，;；]+/)
                .map((s) => s.trim())
                .filter(Boolean)
            : []
        if (rawTokens.length === 0) {
          if (required.has(key)) {
            return {
              parameters: null,
              error: zh
                ? `「${label}」至少需要 ${Math.max(1, minItems)} 项`
                : `"${label}" requires at least ${Math.max(1, minItems)} item(s)`,
            }
          }
          continue
        }
        const maxItems = typeof rawProp.maxItems === 'number' ? rawProp.maxItems : null
        if (rawTokens.length < minItems) {
          return {
            parameters: null,
            error: zh
              ? `「${label}」至少需要 ${minItems} 项（当前 ${rawTokens.length} 项）`
              : `"${label}" requires at least ${minItems} item(s) (got ${rawTokens.length})`,
          }
        }
        if (maxItems !== null && rawTokens.length > maxItems) {
          return {
            parameters: null,
            error: zh
              ? `「${label}」最多允许 ${maxItems} 项（当前 ${rawTokens.length} 项）`
              : `"${label}" allows at most ${maxItems} item(s) (got ${rawTokens.length})`,
          }
        }
        const cleanedPrimitives: unknown[] = []
        for (let i = 0; i < rawTokens.length; i++) {
          const parsed = coerceScalar(itemSchema, rawTokens[i], `${label}[${i + 1}]`, true, zh)
          if (parsed.error) return { parameters: null, error: parsed.error }
          cleanedPrimitives.push(parsed.value)
        }
        out[key] = cleanedPrimitives
        continue
      }
      const arr = Array.isArray(val) ? val : []
      if (arr.length < minItems) {
        return {
          parameters: null,
          error: zh
            ? `「${label}」至少需要 ${minItems} 项`
            : `"${label}" requires at least ${minItems} item(s)`,
        }
      }
      if (isPlainObject(itemSchema.data_reference)) {
        const cleanedRefs: { dataset_id: number; column: string }[] = []
        for (let i = 0; i < arr.length; i++) {
          const parsed = parseDatasetColumnRef(
            arr[i],
            true,
            zh
              ? `请为「${label}」第 ${i + 1} 项选择上游数据列`
              : `Select an upstream column for item #${i + 1} in "${label}"`,
            zh
              ? `「${label}」第 ${i + 1} 项数据引用无效`
              : `Invalid column reference for item #${i + 1} in "${label}"`,
          )
          if (parsed.error || !parsed.value) {
            return { parameters: null, error: parsed.error ?? (zh ? '数据引用无效' : 'Invalid column reference') }
          }
          cleanedRefs.push(parsed.value)
        }
        out[key] = cleanedRefs
        continue
      }
      const itemProps = isPlainObject(itemSchema.properties) ? itemSchema.properties : {}
      const itemReq = new Set(
        Array.isArray(itemSchema.required)
          ? itemSchema.required.filter((x): x is string => typeof x === 'string')
          : [],
      )
      const cleanedItems: Record<string, unknown>[] = []
      for (let i = 0; i < arr.length; i++) {
        const rawItem = isPlainObject(arr[i]) ? arr[i] : {}
        const cleanedItem: Record<string, unknown> = {}
        for (const [subKey, subProp] of Object.entries(itemProps)) {
          if (!isPlainObject(subProp)) continue
          const subVal = rawItem[subKey]
          if (isPlainObject(subProp.data_reference)) {
            const parsed = parseDatasetColumnRef(
              subVal,
              itemReq.has(subKey),
              zh
                ? `请为「${label}」第 ${i + 1} 项选择上游数据列`
                : `Select an upstream column for item #${i + 1} in "${label}"`,
              zh
                ? `「${label}」第 ${i + 1} 项数据引用无效`
                : `Invalid column reference for item #${i + 1} in "${label}"`,
            )
            if (parsed.error) return { parameters: null, error: parsed.error }
            if (parsed.value !== undefined) cleanedItem[subKey] = parsed.value
          } else {
            const parsed = coerceScalar(subProp, subVal, `${label}[${i + 1}].${subKey}`, itemReq.has(subKey), zh)
            if (parsed.error) return { parameters: null, error: parsed.error }
            if (parsed.value !== undefined) cleanedItem[subKey] = parsed.value
          }
        }
        cleanedItems.push(cleanedItem)
      }
      out[key] = cleanedItems
      continue
    }

    const parsed = coerceScalar(rawProp, val, label, required.has(key), zh)
    if (parsed.error) return { parameters: null, error: parsed.error }
    if (parsed.value !== undefined) out[key] = parsed.value
  }
  return { parameters: out, error: null }
}

function coerceScalar(
  prop: Record<string, unknown>,
  raw: unknown,
  label: string,
  required: boolean,
  zh: boolean,
): { value: unknown; error: string | null } {
  const t = prop.type
  if (t === 'boolean') {
    if (raw === undefined || raw === null) {
      return { value: prop.default !== undefined ? Boolean(prop.default) : undefined, error: null }
    }
    return { value: Boolean(raw), error: null }
  }
  if (raw === undefined || raw === null || String(raw).trim() === '') {
    if (required) {
      return {
        value: undefined,
        error: zh ? `请填写「${label}」` : `Please fill in "${label}"`,
      }
    }
    return { value: undefined, error: null }
  }
  if (t === 'integer') {
    const n = Number(String(raw).trim())
    if (!Number.isInteger(n)) {
      return {
        value: undefined,
        error: zh ? `「${label}」必须为整数` : `"${label}" must be an integer`,
      }
    }
    return { value: n, error: null }
  }
  if (t === 'number') {
    const n = Number(String(raw).trim())
    if (!Number.isFinite(n)) {
      return {
        value: undefined,
        error: zh ? `「${label}」必须为有限数值` : `"${label}" must be a finite number`,
      }
    }
    return { value: n, error: null }
  }
  return { value: String(raw).trim(), error: null }
}

export function DataGeneratorDialog({
  projectId,
  open,
  plugins,
  datasets,
  latestVersionByDs,
  editingDataset,
  autoRegenerate = false,
  projectBaseline,
  onClose,
  onSaved,
}: DataGeneratorDialogProps) {
  const { t, locale } = useI18n()
  const zh = locale === 'zh'
  const isEdit = editingDataset !== null

  const [name, setName] = useState('')
  const [description, setDescription] = useState('')
  const [pluginRef, setPluginRef] = useState('')
  const [params, setParams] = useState<Record<string, unknown>>({})
  const [seedText, setSeedText] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [diagnostics, setDiagnostics] = useState<Diagnostic[]>([])
  const formulaInputRefs = useRef<Record<string, HTMLTextAreaElement | null>>({})
  const formulaRangesRef = useRef<Record<string, [number, number] | null>>({})

  const selectedPlugin = useMemo(
    () => plugins.find((p) => p.ref === pluginRef) ?? null,
    [plugins, pluginRef],
  )

  useEffect(() => {
    if (!open) return
    setError(null)
    setDiagnostics([])
    setBusy(false)
    if (editingDataset && editingDataset.generator_recipe) {
      const recipe = editingDataset.generator_recipe
      setName(editingDataset.name)
      setDescription(editingDataset.description ?? '')
      setPluginRef(recipe.plugin_ref)
      setParams(structuredClone(recipe.parameters ?? {}))
      setSeedText(recipe.seed !== undefined && recipe.seed !== null ? String(recipe.seed) : '')
    } else {
      const firstPlugin = plugins[0] ?? null
      setName('')
      setDescription('')
      setPluginRef(firstPlugin?.ref ?? '')
      setParams(firstPlugin ? buildDefaultGeneratorParameters(firstPlugin.parameters_schema) : {})
      setSeedText('')
    }
  }, [open, editingDataset, plugins])

  const excludedDatasetIds = useMemo(
    () => findDescendantDatasetIds(datasets, editingDataset?.id ?? null),
    [datasets, editingDataset?.id],
  )

  const allUnfilteredColumns = useMemo(
    () => collectSelectableColumns(datasets, latestVersionByDs, excludedDatasetIds),
    [datasets, latestVersionByDs, excludedDatasetIds],
  )

  const outputPreview = useMemo(
    () => deriveStaticOutputPreview(selectedPlugin, params, allUnfilteredColumns, projectBaseline),
    [selectedPlugin, params, allUnfilteredColumns, projectBaseline],
  )

  const handlePluginChange = (nextRef: string) => {
    setPluginRef(nextRef)
    setError(null)
    setDiagnostics([])
    const nextPlugin = plugins.find((p) => p.ref === nextRef)
    setParams(nextPlugin ? buildDefaultGeneratorParameters(nextPlugin.parameters_schema) : {})
  }

  const updateParam = (key: string, value: unknown) => {
    setParams((prev) => ({ ...prev, [key]: value }))
  }

  const handleSubmit = async () => {
    setError(null)
    setDiagnostics([])

    if (!isEdit && !name.trim()) {
      setError(zh ? '请输入数据集名称' : 'Please enter a dataset name')
      return
    }
    if (!pluginRef) {
      setError(zh ? '请选择数据生成器插件' : 'Please select a data generator plugin')
      return
    }
    let seedValue: number | null = null
    if (seedText.trim() !== '') {
      const parsedSeed = Number(seedText.trim())
      if (!Number.isInteger(parsedSeed)) {
        setError(zh ? '随机种子必须为整数' : 'Seed must be an integer')
        return
      }
      seedValue = parsedSeed
    }

    const built = buildSubmittedParameters(selectedPlugin?.parameters_schema, params, zh)
    if (built.error || built.parameters === null) {
      setError(built.error ?? (zh ? '参数校验失败' : 'Parameter validation failed'))
      return
    }

    const semanticError = validateGeneratorParameterSemantics(
      selectedPlugin?.parameters_schema,
      built.parameters,
      allUnfilteredColumns,
      projectBaseline,
      locale,
    )
    if (semanticError) {
      setError(semanticError)
      return
    }

    const recipe: GeneratorRecipe = {
      plugin_ref: pluginRef,
      parameters: built.parameters,
      ...(seedValue !== null ? { seed: seedValue } : {}),
    }

    setBusy(true)
    try {
      const saved = isEdit && editingDataset
        ? await updateGeneratorRecipe(projectId, editingDataset.id, recipe)
        : await createGeneratorDataset(projectId, {
            name: name.trim(),
            description: description.trim() || null,
            generator_recipe: recipe,
          })
      onSaved(saved, isEdit)
      onClose()
    } catch (err) {
      if (err instanceof ApiError) {
        const rawDiags = err.params?.diagnostics
        if (Array.isArray(rawDiags) && rawDiags.length > 0) {
          setDiagnostics(rawDiags as Diagnostic[])
        }
      }
      setError(errorMessage(err))
    } finally {
      setBusy(false)
    }
  }

  const schemaProps = useMemo(() => {
    const schema = selectedPlugin?.parameters_schema
    if (!schema || !isPlainObject(schema.properties)) return []
    const reqSet = new Set(
      Array.isArray(schema.required) ? schema.required.filter((x): x is string => typeof x === 'string') : [],
    )
    return Object.entries(schema.properties)
      .filter((entry): entry is [string, Record<string, unknown>] => isPlainObject(entry[1]))
      .map(([key, prop]) => ({ key, prop, required: reqSet.has(key) }))
  }, [selectedPlugin])

  const formulaInputsMetaByField = useMemo(() => {
    const map: Record<
      string,
      { aliasField: string; sourceField: string; reserved: string[] }
    > = {}
    for (const { prop } of schemaProps) {
      if (!isPlainObject(prop.formula_expression)) continue
      const rule = prop.formula_expression
      const inputsField = typeof rule.inputs_field === 'string' ? rule.inputs_field : ''
      const aliasField = typeof rule.alias_field === 'string' ? rule.alias_field : ''
      const sourceField = typeof rule.source_field === 'string' ? rule.source_field : ''
      if (!inputsField || !aliasField) continue
      const funcs =
        Array.isArray(rule.allowed_functions) && rule.allowed_functions.length > 0
          ? rule.allowed_functions.filter((x): x is string => typeof x === 'string')
          : [...DEFAULT_FORMULA_FUNCTIONS]
      const builtins =
        Array.isArray(rule.builtin_vars) && rule.builtin_vars.length > 0
          ? rule.builtin_vars.filter((x): x is string => typeof x === 'string')
          : [...DEFAULT_FORMULA_BUILTIN_VARS]
      map[inputsField] = {
        aliasField,
        sourceField,
        reserved: [...funcs, ...builtins],
      }
    }
    return map
  }, [schemaProps])

  const insertFormulaToken = (fieldKey: string, token: string) => {
    const curVal = typeof params[fieldKey] === 'string' ? (params[fieldKey] as string) : ''
    const { next, caret } = insertFormulaTokenAtCursor(
      curVal,
      token,
      formulaRangesRef.current[fieldKey] ?? null,
    )
    updateParam(fieldKey, next)
    formulaRangesRef.current[fieldKey] = [caret, caret]
    requestAnimationFrame(() => {
      const el = formulaInputRefs.current[fieldKey]
      if (el) {
        el.focus()
        el.setSelectionRange(caret, caret)
      }
    })
  }

  const renderScalarInput = (
    inputId: string,
    prop: Record<string, unknown>,
    value: unknown,
    onChange: (next: unknown) => void,
    label: string,
  ) => {
    if (prop.type === 'boolean') {
      const checked = typeof value === 'boolean' ? value : Boolean(prop.default)
      return (
        <Checkbox
          id={inputId}
          checked={checked}
          onChange={(e) => onChange(e.target.checked)}
          label={label}
        />
      )
    }
    const textVal =
      value !== undefined && value !== null
        ? String(value)
        : prop.default !== undefined && prop.default !== null
          ? String(prop.default)
          : ''
    if (Array.isArray(prop.enum)) {
      const semOpts =
        isPlainObject(prop.engineering_semantics) && isPlainObject(prop.engineering_semantics.options)
          ? (prop.engineering_semantics.options as Record<string, unknown>)
          : null
      return (
        <Select id={inputId} value={textVal} onChange={(e) => onChange(e.target.value)}>
          <option value="">—</option>
          {prop.enum.map((opt) => {
            const optKey = String(opt)
            const rawOptSem = semOpts && isPlainObject(semOpts[optKey]) ? semOpts[optKey] : null
            const optLabel =
              rawOptSem && isPlainObject(rawOptSem.label)
                ? engineeringText(rawOptSem.label as EngineeringSemantics['label'], locale) ?? optKey
                : optKey
            return (
              <option key={optKey} value={optKey}>
                {optLabel}
              </option>
            )
          })}
        </Select>
      )
    }
    return (
      <Input
        id={inputId}
        value={textVal}
        inputMode={prop.type === 'number' || prop.type === 'integer' ? 'decimal' : undefined}
        onChange={(e) => onChange(e.target.value)}
      />
    )
  }

  const renderDataReferenceSelect = (
    inputId: string,
    prop: Record<string, unknown>,
    value: unknown,
    onChange: (next: { dataset_id: number | ''; column: string }) => void,
  ) => {
    const constraint = readDataReferenceConstraint(prop) ?? undefined
    const options = collectSelectableColumns(datasets, latestVersionByDs, excludedDatasetIds, constraint)
    const currentKey = encodeRefValue(value)
    const hasCurrentInOptions = options.some((opt) => refOptionKey(opt) === currentKey)
    return (
      <>
        <Select
          id={inputId}
          value={currentKey}
          onChange={(e) => onChange(decodeRefValue(e.target.value))}
        >
          <option value="">
            {options.length === 0
              ? (zh ? '暂无满足条件的上游数据列（请先上传数据或生成上游数据序列）' : 'No eligible upstream columns available')
              : (zh ? '请选择上游数据集与列…' : 'Select upstream dataset & column…')}
          </option>
          {currentKey && !hasCurrentInOptions ? (
            <option value={currentKey}>{currentKey}</option>
          ) : null}
          {options.map((opt) => (
            <option key={refOptionKey(opt)} value={refOptionKey(opt)}>
              {formatRefOptionLabel(opt, zh, projectBaseline)}
            </option>
          ))}
        </Select>
      </>
    )
  }

  return (
    <Dialog
      open={open}
      onClose={onClose}
      title={
        isEdit
          ? (zh ? `编辑数据生成器配方 · ${editingDataset?.name ?? ''}` : `Edit Data Generator Recipe · ${editingDataset?.name ?? ''}`)
          : (zh ? '生成数据序列' : 'Generate data series')
      }
      size="lg"
      footer={
        <>
          <Button variant="secondary" onClick={onClose} disabled={busy}>
            {t('ies.common.cancel')}
          </Button>
          <Button
            id="dg-submit-btn"
            variant="primary"
            loading={busy}
            disabled={busy || plugins.length === 0}
            onClick={() => void handleSubmit()}
          >
            {isEdit
              ? (zh ? '保存配方' : 'Save recipe')
              : autoRegenerate
                ? (zh ? '生成数据序列' : 'Generate data series')
                : (zh ? '保存生成数据序列（不立即执行）' : 'Save data series (recipe only)')}
          </Button>
        </>
      }
    >
      <div className="ies-stack">
        <Alert variant="info">
          {autoRegenerate
            ? (zh
                ? '保存生成数据序列配方后将自动触发生成，完成后新序列会直接出现在下拉选项中。'
                : 'Saving this data series recipe automatically triggers generation; once complete, the new series appears in the dropdown.')
            : (zh
                ? '保存配方仅登记生成数据序列及其上游依赖关系，不立即启动容器生成。完成配置后请点击顶部「重新生成全部」按依赖拓扑序统一生成不可变版本。'
                : 'Saving registers the data series recipe and DAG dependencies without running containers immediately. Click "Regenerate All" to execute all generators in topological order.')}
        </Alert>

        {plugins.length === 0 ? (
          <Alert variant="warning">
            {zh
              ? '当前尚无已启用且就绪的数据生成器插件。请前往「模型与算法」页面安装并启用 data_generator 插件。'
              : 'No ready and enabled data_generator plugins found. Install and enable one in Models & Algorithms.'}
          </Alert>
        ) : (
          <>
            <div className="ies-form-grid">
              {!isEdit ? (
                <FormField label={t('ies.common.name')} htmlFor="dg-name" required>
                  <Input
                    id="dg-name"
                    value={name}
                    onChange={(e) => setName(e.target.value)}
                    placeholder={zh ? '例如：典型电负荷 / 趋势展开负荷' : 'e.g. Base electric load'}
                  />
                </FormField>
              ) : null}
              <FormField label={zh ? '数据生成器插件' : 'Data generator plugin'} htmlFor="dg-plugin" required>
                <Select
                  id="dg-plugin"
                  value={pluginRef}
                  onChange={(e) => handlePluginChange(e.target.value)}
                >
                  {plugins.map((p) => (
                    <option key={p.ref} value={p.ref}>
                      {localizedPluginTitle(p, zh)} ({p.ref})
                    </option>
                  ))}
                </Select>
              </FormField>
              {!isEdit ? (
                <FormField label={t('ies.common.description')} htmlFor="dg-desc">
                  <Input
                    id="dg-desc"
                    value={description}
                    onChange={(e) => setDescription(e.target.value)}
                    placeholder={zh ? '可选说明' : 'Optional description'}
                  />
                </FormField>
              ) : null}
              <FormField
                label={zh ? '随机种子（可选）' : 'Random seed (optional)'}
                htmlFor="dg-seed"
                hint={zh ? '留空按确定性默认执行' : 'Leave empty for default deterministic execution'}
              >
                <Input
                  id="dg-seed"
                  value={seedText}
                  inputMode="numeric"
                  onChange={(e) => setSeedText(e.target.value)}
                  placeholder="42"
                />
              </FormField>
            </div>

            {selectedPlugin?.description ? (
              <p className="ies-text-note" style={{ margin: 0 }}>{selectedPlugin.description}</p>
            ) : null}

            {schemaProps.length > 0 ? (
              <div className="ies-stack--sm">
                <h3 className="ies-section-subtitle" style={{ margin: 0 }}>
                  {zh ? '生成器参数' : 'Generator parameters'}
                </h3>
                <div className="ies-form-grid">
                  {schemaProps.some((p) => p.key === 'latitude_deg') &&
                  schemaProps.some((p) => p.key === 'longitude_deg') ? (
                    <OfflineCoordPicker
                      latitude={Number(params.latitude_deg ?? 31.23)}
                      longitude={Number(params.longitude_deg ?? 121.47)}
                      locale={locale}
                      onPick={(coords) => {
                        setParams((prev) => ({
                          ...prev,
                          latitude_deg: coords.latitude_deg,
                          longitude_deg: coords.longitude_deg,
                          ...(coords.site_elevation_m !== undefined &&
                          schemaProps.some((p) => p.key === 'site_elevation_m')
                            ? { site_elevation_m: coords.site_elevation_m }
                            : {}),
                        }))
                      }}
                    />
                  ) : null}
                  {schemaProps.map(({ key, prop, required }) => {
                    const label = propLabel(key, prop, locale)
                    const hint = propHint(prop, locale)

                    if (isPlainObject(prop.data_reference)) {
                      return (
                        <div key={key} style={{ gridColumn: '1 / -1' }}>
                          <FormField label={label} htmlFor={`dg-param-${key}`} required={required} hint={hint}>
                            {renderDataReferenceSelect(
                              `dg-param-${key}`,
                              prop,
                              params[key],
                              (next) => updateParam(key, next),
                            )}
                          </FormField>
                        </div>
                      )
                    }

                    if (prop.type === 'array' && isPlainObject(prop.items)) {
                      const itemSchema = prop.items
                      if (
                        itemSchema.type === 'number' ||
                        itemSchema.type === 'integer' ||
                        itemSchema.type === 'string'
                      ) {
                        const rawVal = params[key]
                        const textVal = Array.isArray(rawVal)
                          ? rawVal.map((x) => String(x)).join(', ')
                          : typeof rawVal === 'string'
                            ? rawVal
                            : ''
                        const parsedCount = textVal
                          .split(/[\s,，;；]+/)
                          .map((s) => s.trim())
                          .filter(Boolean).length
                        const exactLen =
                          typeof prop.minItems === 'number' &&
                          typeof prop.maxItems === 'number' &&
                          prop.minItems === prop.maxItems
                            ? prop.minItems
                            : null
                        return (
                          <div key={key} style={{ gridColumn: '1 / -1' }}>
                            <FormField
                              label={
                                exactLen
                                  ? `${label} (${parsedCount}/${exactLen})`
                                  : label
                              }
                              htmlFor={`dg-param-${key}`}
                              required={required}
                              hint={
                                hint ??
                                (zh
                                  ? '使用英文逗号分隔多项数值'
                                  : 'Enter comma-separated values')
                              }
                            >
                              <Input
                                id={`dg-param-${key}`}
                                value={textVal}
                                placeholder={
                                  exactLen === 12
                                    ? '15000, 14000, 15000, ... (12 values)'
                                    : '0.5, 0.75, 1.0'
                                }
                                onChange={(e) => updateParam(key, e.target.value)}
                              />
                            </FormField>
                          </div>
                        )
                      }
                      const isDirectRefArray = isPlainObject(itemSchema.data_reference)
                      const itemProps = isPlainObject(itemSchema.properties) ? itemSchema.properties : {}
                      const itemReq = new Set(
                        Array.isArray(itemSchema.required)
                          ? itemSchema.required.filter((x): x is string => typeof x === 'string')
                          : [],
                      )
                      const rows = Array.isArray(params[key]) ? (params[key] as Record<string, unknown>[]) : []
                      const minItems = typeof prop.minItems === 'number' ? prop.minItems : 0
                      const scheduleCheck = isPlainObject(prop.daily_schedule)
                        ? validateDailySchedulePeriods(rows, projectBaseline?.resolution, locale, {
                            requireExactCoverage: prop.daily_schedule.require_exact_coverage !== false,
                            rejectSubResolutionBoundaries:
                              prop.daily_schedule.reject_sub_resolution_boundaries !== false,
                          })
                        : null
                      const formulaInputMeta = formulaInputsMetaByField[key]
                      const rootEqualLenRule =
                        selectedPlugin?.parameters_schema &&
                        isPlainObject(selectedPlugin.parameters_schema.equal_length_inputs) &&
                        selectedPlugin.parameters_schema.equal_length_inputs.inputs_field === key
                          ? selectedPlugin.parameters_schema.equal_length_inputs
                          : null
                      const equalLengthError = rootEqualLenRule
                        ? validateEqualLengthInputs(
                            params,
                            rootEqualLenRule,
                            allUnfilteredColumns,
                            projectBaseline,
                            locale,
                          )
                        : null

                      return (
                        <div key={key} className="ies-subblock" style={{ gridColumn: '1 / -1' }}>
                          <div className="ies-flex ies-flex--between" style={{ marginBottom: '8px' }}>
                            <div>
                              <div className="ies-flex ies-flex--wrap" style={{ gap: '6px', alignItems: 'center' }}>
                                <strong>{label}</strong>
                                {scheduleCheck ? (
                                  <Badge
                                    size="sm"
                                    variant={scheduleCheck.ok ? 'success' : 'warning'}
                                    label={
                                      scheduleCheck.ok
                                        ? (zh ? '24h 覆盖完整 (48/48)' : '24h complete (48/48)')
                                        : (zh
                                            ? `已覆盖 ${scheduleCheck.coveredSlots}/48`
                                            : `Covered ${scheduleCheck.coveredSlots}/48`)
                                    }
                                  />
                                ) : null}
                                {rootEqualLenRule ? (
                                  <Badge
                                    size="sm"
                                    variant={equalLengthError ? 'warning' : 'success'}
                                    label={
                                      equalLengthError
                                        ? (zh ? '长度/分辨率不一致' : 'Length/resolution mismatch')
                                        : (zh ? '等长校验通过' : 'Equal-length OK')
                                    }
                                  />
                                ) : null}
                              </div>
                              {hint ? <div className="ies-text-note">{hint}</div> : null}
                              {scheduleCheck && !scheduleCheck.ok && scheduleCheck.error ? (
                                <div style={{ color: 'var(--ies-color-danger, #c62828)', fontSize: '0.82rem', marginTop: '4px' }}>
                                  {scheduleCheck.error}
                                </div>
                              ) : null}
                              {equalLengthError ? (
                                <div style={{ color: 'var(--ies-color-danger, #c62828)', fontSize: '0.82rem', marginTop: '4px' }}>
                                  {equalLengthError}
                                </div>
                              ) : null}
                            </div>
                            <Button
                              size="sm"
                              variant="secondary"
                              onClick={() => {
                                const newItem = buildDefaultArrayItem(itemSchema)
                                if (formulaInputMeta) {
                                  const existingAliases = rows
                                    .map((r) => (isPlainObject(r) && typeof r[formulaInputMeta.aliasField] === 'string'
                                      ? String(r[formulaInputMeta.aliasField]).trim()
                                      : ''))
                                    .filter(Boolean)
                                  newItem[formulaInputMeta.aliasField] = suggestFormulaAlias(
                                    existingAliases,
                                    formulaInputMeta.reserved,
                                  )
                                }
                                updateParam(key, [...rows, newItem])
                              }}
                            >
                              {zh ? '+ 添加一项' : '+ Add item'}
                            </Button>
                          </div>
                          <div className="ies-stack--sm">
                            {rows.map((row, idx) => (
                              <div key={idx} className="ies-item-divider" style={{ paddingTop: '8px' }}>
                                <div className="ies-flex ies-flex--between" style={{ marginBottom: '6px' }}>
                                  <span className="ies-mono" style={{ fontSize: '0.8rem' }}>#{idx + 1}</span>
                                  {rows.length > minItems ? (
                                    <Button
                                      size="sm"
                                      variant="danger-outline"
                                      onClick={() => updateParam(key, rows.filter((_, i) => i !== idx))}
                                    >
                                      {zh ? '移除' : 'Remove'}
                                    </Button>
                                  ) : null}
                                </div>
                                <div className="ies-form-grid">
                                  {isDirectRefArray ? (
                                    <div style={{ gridColumn: '1 / -1' }}>
                                      <FormField
                                        label={propLabel(zh ? '上游数据列' : 'Upstream column', itemSchema, locale)}
                                        htmlFor={`dg-param-${key}-${idx}`}
                                        required
                                      >
                                        {renderDataReferenceSelect(
                                          `dg-param-${key}-${idx}`,
                                          itemSchema,
                                          row,
                                          (nextVal) => {
                                            const nextRows = rows.map((r, i) => (i === idx ? nextVal : r))
                                            updateParam(key, nextRows)
                                          },
                                        )}
                                      </FormField>
                                    </div>
                                  ) : (
                                    Object.entries(itemProps).map(([subKey, rawSub]) => {
                                      if (!isPlainObject(rawSub)) return null
                                      const subId = `dg-param-${key}-${idx}-${subKey}`
                                      const subLabel = propLabel(subKey, rawSub, locale)
                                      const patchRow = (nextVal: unknown) => {
                                        const nextRows = rows.map((r, i) => {
                                          if (i !== idx) return r
                                          const updated: Record<string, unknown> = { ...r, [subKey]: nextVal }
                                          if (
                                            formulaInputMeta &&
                                            subKey === formulaInputMeta.sourceField &&
                                            isPlainObject(nextVal) &&
                                            typeof nextVal.column === 'string' &&
                                            nextVal.column.trim()
                                          ) {
                                            const curAlias =
                                              typeof updated[formulaInputMeta.aliasField] === 'string'
                                                ? String(updated[formulaInputMeta.aliasField]).trim()
                                                : ''
                                            if (!curAlias) {
                                              const otherAliases = rows
                                                .filter((_, j) => j !== idx)
                                                .map((other) =>
                                                  isPlainObject(other) &&
                                                  typeof other[formulaInputMeta.aliasField] === 'string'
                                                    ? String(other[formulaInputMeta.aliasField]).trim()
                                                    : '',
                                                )
                                                .filter(Boolean)
                                              updated[formulaInputMeta.aliasField] = suggestFormulaAlias(
                                                otherAliases,
                                                formulaInputMeta.reserved,
                                                nextVal.column.trim(),
                                              )
                                            }
                                          }
                                          return updated
                                        })
                                        updateParam(key, nextRows)
                                      }
                                      if (isPlainObject(rawSub.data_reference)) {
                                        return (
                                          <div key={subKey} style={{ gridColumn: '1 / -1' }}>
                                            <FormField label={subLabel} htmlFor={subId} required={itemReq.has(subKey)}>
                                              {renderDataReferenceSelect(subId, rawSub, row[subKey], patchRow)}
                                            </FormField>
                                          </div>
                                        )
                                      }
                                      return (
                                        <FormField key={subKey} label={subLabel} htmlFor={subId} required={itemReq.has(subKey)}>
                                          {renderScalarInput(subId, rawSub, row[subKey], patchRow, subLabel)}
                                        </FormField>
                                      )
                                    })
                                  )}
                                </div>
                              </div>
                            ))}
                          </div>
                        </div>
                      )
                    }

                    if (isPlainObject(prop.formula_expression)) {
                      const rule = prop.formula_expression
                      const inputsField = typeof rule.inputs_field === 'string' ? rule.inputs_field : ''
                      const aliasField = typeof rule.alias_field === 'string' ? rule.alias_field : ''
                      const sourceField = typeof rule.source_field === 'string' ? rule.source_field : ''
                      const allowedFuncs =
                        Array.isArray(rule.allowed_functions) && rule.allowed_functions.length > 0
                          ? rule.allowed_functions.filter((x): x is string => typeof x === 'string')
                          : [...DEFAULT_FORMULA_FUNCTIONS]
                      const allowedFuncSet = new Set(allowedFuncs)
                      const builtinVars =
                        Array.isArray(rule.builtin_vars) && rule.builtin_vars.length > 0
                          ? rule.builtin_vars.filter((x): x is string => typeof x === 'string')
                          : [...DEFAULT_FORMULA_BUILTIN_VARS]

                      const rawInputs = Array.isArray(params[inputsField])
                        ? (params[inputsField] as Record<string, unknown>[])
                        : []
                      const aliasChips = rawInputs
                        .map((item) => {
                          if (!isPlainObject(item)) return null
                          const alias =
                            typeof item[aliasField] === 'string' ? item[aliasField].trim() : ''
                          if (!alias) return null
                          const src = sourceField && isPlainObject(item[sourceField]) ? item[sourceField] : null
                          const dsId = src ? Number(src.dataset_id) : NaN
                          const col = src && typeof src.column === 'string' ? src.column.trim() : ''
                          const opt =
                            Number.isInteger(dsId) && dsId >= 1 && col
                              ? allUnfilteredColumns.find(
                                  (c) => c.datasetId === dsId && c.column === col,
                                )
                              : undefined
                          return { alias, opt }
                        })
                        .filter((x): x is { alias: string; opt: SelectableColumnOption | undefined } => x !== null)

                      const exprVal =
                        typeof params[key] === 'string'
                          ? (params[key] as string)
                          : typeof prop.default === 'string'
                            ? prop.default
                            : ''
                      const liveFormulaErr = exprVal.trim()
                        ? validateFormulaExpression(params, key, rule, locale)
                        : null

                      return (
                        <div
                          key={key}
                          className="ies-subblock"
                          data-testid={`dg-formula-editor-${key}`}
                          style={{ gridColumn: '1 / -1' }}
                        >
                          <div className="ies-flex ies-flex--between" style={{ marginBottom: '6px' }}>
                            <div className="ies-flex ies-flex--wrap" style={{ gap: '6px', alignItems: 'center' }}>
                              <label htmlFor={`dg-param-${key}`} style={{ fontWeight: 600 }}>
                                {label}
                                {required ? <span style={{ color: 'var(--ies-color-danger, #c62828)' }}> *</span> : null}
                              </label>
                              {exprVal.trim() ? (
                                <Badge
                                  size="sm"
                                  variant={liveFormulaErr ? 'warning' : 'success'}
                                  label={
                                    liveFormulaErr
                                      ? (zh ? '公式有误' : 'Check formula')
                                      : (zh ? '公式有效' : 'Formula valid')
                                  }
                                />
                              ) : null}
                            </div>
                          </div>
                          {hint ? (
                            <div className="ies-text-note" style={{ marginBottom: '8px' }}>
                              {hint}
                            </div>
                          ) : null}

                          <div className="ies-stack--sm" style={{ marginBottom: '8px' }}>
                            <div className="ies-flex ies-flex--wrap" style={{ gap: '6px', alignItems: 'center' }}>
                              <span className="ies-text-note" style={{ fontWeight: 500 }}>
                                {zh ? '插入数据列代码：' : 'Insert column alias:'}
                              </span>
                              {aliasChips.length > 0 ? (
                                aliasChips.map(({ alias, opt }, chipIdx) => (
                                  <Button
                                    key={`${alias}-${chipIdx}`}
                                    type="button"
                                    size="sm"
                                    variant="secondary"
                                    title={
                                      opt
                                        ? `${opt.datasetName} (#${opt.datasetId}) · ${opt.column}${opt.unit ? ` [${opt.unit}]` : ''}`
                                        : alias
                                    }
                                    onClick={() => insertFormulaToken(key, alias)}
                                  >
                                    <span className="ies-mono">{alias}</span>
                                    {opt ? (
                                      <span style={{ opacity: 0.75, marginLeft: '4px', fontSize: '0.78rem' }}>
                                        ({opt.column}{opt.unit ? ` · ${opt.unit}` : ''})
                                      </span>
                                    ) : null}
                                  </Button>
                                ))
                              ) : (
                                <span className="ies-text-note">
                                  {zh ? '请先在上方添加输入列并设置变量代码' : 'Add input columns with aliases above'}
                                </span>
                              )}
                            </div>

                            <div className="ies-flex ies-flex--wrap" style={{ gap: '6px', alignItems: 'center' }}>
                              <span className="ies-text-note" style={{ fontWeight: 500 }}>
                                {zh ? '内置时间变量：' : 'Time vars:'}
                              </span>
                              {builtinVars.map((v) => {
                                const vHint = FORMULA_BUILTIN_HINTS[v]
                                return (
                                  <Button
                                    key={v}
                                    type="button"
                                    size="sm"
                                    variant="secondary"
                                    title={vHint ? (zh ? vHint.zh : vHint.en) : v}
                                    onClick={() => insertFormulaToken(key, v)}
                                  >
                                    <span className="ies-mono">{v}</span>
                                  </Button>
                                )
                              })}
                            </div>

                            <div className="ies-flex ies-flex--wrap" style={{ gap: '6px', alignItems: 'center' }}>
                              <span className="ies-text-note" style={{ fontWeight: 500 }}>
                                {zh ? '函数与运算符：' : 'Functions & ops:'}
                              </span>
                              {FORMULA_FUNC_CHIPS.filter((c) => allowedFuncSet.has(c.name)).map((chip) => (
                                <Button
                                  key={chip.name}
                                  type="button"
                                  size="sm"
                                  variant="secondary"
                                  onClick={() => insertFormulaToken(key, chip.snippet)}
                                >
                                  <span className="ies-mono">{chip.snippet}</span>
                                </Button>
                              ))}
                              {['+', '-', '*', '/', '(', ')'].map((op) => (
                                <Button
                                  key={op}
                                  type="button"
                                  size="sm"
                                  variant="secondary"
                                  onClick={() => insertFormulaToken(key, op)}
                                >
                                  <span className="ies-mono">{op}</span>
                                </Button>
                              ))}
                            </div>
                          </div>

                          <textarea
                            id={`dg-param-${key}`}
                            ref={(el) => {
                              formulaInputRefs.current[key] = el
                            }}
                            className={`ies-input ies-textarea ies-mono ${liveFormulaErr ? 'ies-input--invalid' : ''}`.trim()}
                            rows={3}
                            value={exprVal}
                            placeholder={zh ? '例如：max(x1 - x2, 0)' : 'e.g. max(x1 - x2, 0)'}
                            aria-invalid={Boolean(liveFormulaErr) || undefined}
                            onChange={(e) => {
                              formulaRangesRef.current[key] = [
                                e.target.selectionStart ?? e.target.value.length,
                                e.target.selectionEnd ?? e.target.value.length,
                              ]
                              updateParam(key, e.target.value)
                            }}
                            onSelect={(e) => {
                              const target = e.currentTarget
                              formulaRangesRef.current[key] = [
                                target.selectionStart ?? target.value.length,
                                target.selectionEnd ?? target.value.length,
                              ]
                            }}
                            onKeyUp={(e) => {
                              const target = e.currentTarget
                              formulaRangesRef.current[key] = [
                                target.selectionStart ?? target.value.length,
                                target.selectionEnd ?? target.value.length,
                              ]
                            }}
                            onClick={(e) => {
                              const target = e.currentTarget
                              formulaRangesRef.current[key] = [
                                target.selectionStart ?? target.value.length,
                                target.selectionEnd ?? target.value.length,
                              ]
                            }}
                          />
                          {liveFormulaErr ? (
                            <div style={{ color: 'var(--ies-color-danger, #c62828)', fontSize: '0.82rem', marginTop: '4px' }}>
                              {liveFormulaErr}
                            </div>
                          ) : null}
                        </div>
                      )
                    }

                    return (
                      <FormField key={key} label={label} htmlFor={`dg-param-${key}`} required={required} hint={hint}>
                        {renderScalarInput(`dg-param-${key}`, prop, params[key], (v) => updateParam(key, v), label)}
                      </FormField>
                    )
                  })}
                </div>
              </div>
            ) : null}

            {outputPreview ? (
              <div className="ies-subblock" data-testid="dg-output-preview">
                <div className="ies-flex ies-flex--wrap" style={{ gap: '8px', alignItems: 'center' }}>
                  <strong>{zh ? '静态输出预览' : 'Static output preview'}</strong>
                  <Badge size="sm" variant="neutral" label={outputPreview.schema} />
                  <Badge
                    size="sm"
                    variant={outputPreview.sourceMode ? 'info' : 'neutral'}
                    label={
                      outputPreview.sourceMode ||
                      (zh ? '随输入自动推导' : 'Derived from inputs')
                    }
                  />
                </div>
                <div className="ies-flex ies-flex--wrap" style={{ gap: '6px', marginTop: '8px' }}>
                  {outputPreview.columns.length > 0 ? (
                    outputPreview.columns.map((col, i) => (
                      <Badge
                        key={`${col.name}-${i}`}
                        size="sm"
                        variant="primary"
                        label={col.unit ? `${col.name} (${col.unit})` : col.name}
                      />
                    ))
                  ) : (
                    <span className="ies-text-note">
                      {zh ? '选择上游数据列后自动推导输出列与量纲' : 'Select upstream column(s) to derive output columns'}
                    </span>
                  )}
                </div>
              </div>
            ) : null}
          </>
        )}

        {error ? <Alert variant="error">{error}</Alert> : null}
        {diagnostics.length > 0 ? <DiagnosticsList diagnostics={diagnostics} /> : null}
      </div>
    </Dialog>
  )
}
