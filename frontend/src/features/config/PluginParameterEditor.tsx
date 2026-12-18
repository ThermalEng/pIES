/**
 * 计算配置（CalculationConfig）纯 Schema 驱动插件参数与预设编辑器（ADR-0022）。
 *
 * 严格遵循通用化原则：
 * - 零插件 ID、指标 ID 或业务字段名硬编码；
 * - 完全依据 `parameters_schema`、`indicators`、`factor_presets`、`parameter_presets`
 *   及当前项目草稿设备与数据集动态渲染；
 * - 未标注绑定语义的复杂 object/array 字段沿用既有 InlineJsonSchemaField（保留 `#${idPrefix}-${name}-json`）。
 */

import { useEffect, useMemo, useRef, useState } from 'react'

import { EngineeringHelp, engineeringText } from '../../components/EngineeringHelp'
import { Badge, Button, Checkbox, FormField, Input, Select, Textarea } from '../../components/ui'
import { useI18n } from '../../i18n'
import { pt } from '../../i18n/pageMessages'
import { resolveLocalizedText } from '../../shared/localizedText'
import type { Dataset, DatasetVersion, Device, EngineeringSemantics } from '../../types'
import type { SelectableColumnOption } from '../datasets/generatorDag'
import type {
  PluginFactorPresetDto,
  PluginIndicatorDto,
  PluginParameterPresetDto,
} from './contracts'
import { coerceSchemaFieldValue, extractSchemaFields } from './mappers'
import type { SchemaFieldSpec, StructuredSchemaFieldSpec } from './mappers'
import {
  buildDefaultStructuredItem,
  collectComputationDataColumnOptions,
  collectFactorColumnOptions,
  collectProjectDeviceOptions,
  collectProjectPortOptions,
  copyFactorPresetValue,
  copyParameterPresetValues,
  decodeDatasetColumnKey,
  decodeProjectRefValue,
  encodeDatasetColumnKey,
  encodeProjectRefValue,
  hasBindingAnnotation,
  partitionFactorPresetsForPort,
  readComputationDataReference,
  readFactorReference,
  readProjectReference,
  resolveBoundPortInfo,
  resolveSchemaNode,
} from './parameterBindings'
import type {
  ComputationDataReferenceConstraint,
  FactorReferenceConstraint,
  ProjectReferenceConstraint,
} from './parameterBindings'

export interface ProjectBindingContext {
  devices: readonly Device[]
  datasets: readonly Dataset[]
  latestVersionByDs: Readonly<Record<number, DatasetVersion | undefined>>
}

function isPlainObject(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === 'object' && !Array.isArray(value)
}

function getRawPropertySchema(
  schema: Record<string, unknown> | null,
  name: string,
): Record<string, unknown> | null {
  if (!schema || !isPlainObject(schema.properties)) return null
  const prop = schema.properties[name]
  return isPlainObject(prop) ? prop : null
}

function placeholderFromSchema(rawPropSchema: Record<string, unknown> | null): string {
  if (!rawPropSchema) return '{}'
  if (rawPropSchema.default !== undefined) return JSON.stringify(rawPropSchema.default, null, 2)
  if (rawPropSchema.type === 'array' || rawPropSchema.items !== undefined) return '[]'
  if (isPlainObject(rawPropSchema.properties)) {
    const sample: Record<string, unknown> = {}
    for (const [key, child] of Object.entries(rawPropSchema.properties)) {
      if (isPlainObject(child) && child.default !== undefined) {
        sample[key] = child.default
      }
    }
    if (Object.keys(sample).length > 0) return JSON.stringify(sample, null, 2)
  }
  return '{}'
}

function propTitle(
  name: string,
  schema: Record<string, unknown> | null,
  locale: 'zh' | 'en',
): string {
  const sem = schema && isPlainObject(schema.engineering_semantics)
    ? (schema.engineering_semantics as EngineeringSemantics)
    : undefined
  const semLabel = engineeringText(sem?.label, locale)
  if (semLabel) return semLabel
  if (schema && typeof schema.title === 'string' && schema.title.trim()) return schema.title.trim()
  return name
}

function propSemantics(schema: Record<string, unknown> | null): EngineeringSemantics | undefined {
  return schema && isPlainObject(schema.engineering_semantics)
    ? (schema.engineering_semantics as EngineeringSemantics)
    : undefined
}

function propUnit(schema: Record<string, unknown> | null): string | undefined {
  if (!schema || typeof schema.unit !== 'string') return undefined
  const trimmed = schema.unit.trim()
  return trimmed || undefined
}

function propPlainHint(schema: Record<string, unknown> | null): string | undefined {
  if (!schema || isPlainObject(schema.engineering_semantics)) return undefined
  return typeof schema.description === 'string' && schema.description.trim()
    ? schema.description.trim()
    : undefined
}

function formatColumnOptionLabel(opt: SelectableColumnOption, zh: boolean): string {
  const unitPart = opt.unit ? ` [${opt.unit}]` : ''
  const resPart = opt.resolution ? ` · ${opt.resolution}` : ''
  const modePart = opt.sourceMode ? ` · ${opt.sourceMode}` : ''
  const pendingPart = !opt.hasVersions ? (zh ? ' (待生成)' : ' (pending)') : ''
  return `${opt.datasetName} (#${opt.datasetId}) · ${opt.column}${unitPart}${resPart}${modePart}${pendingPart}`
}

/** 评价器静态声明指标只读预览条（ADR-0022 G4 选项 A：仅透明展示，无开关或阈值）。 */
export function PluginIndicatorsPreview({
  indicators,
  compact = false,
}: {
  indicators?: readonly PluginIndicatorDto[] | null
  compact?: boolean
}) {
  const { locale } = useI18n()
  if (!indicators || indicators.length === 0) return null
  return (
    <div
      className="ies-mt-2"
      data-testid="plugin-indicators-preview"
      style={{ display: 'flex', flexWrap: 'wrap', gap: '6px', alignItems: 'center' }}
    >
      <span className="ies-text-note" style={{ fontWeight: 500 }}>
        {pt('ies.config_eco.indicators_label')} ({indicators.length}):
      </span>
      {indicators.map((ind) => {
        const labelText = resolveLocalizedText(ind.label, locale, ind.id)
        const descText = ind.description ? resolveLocalizedText(ind.description, locale) : ''
        const badgeLabel = ind.unit ? `${labelText} (${ind.unit})` : labelText
        return (
          <span key={ind.id} title={descText || `${ind.id}${ind.unit ? ` [${ind.unit}]` : ''}`}>
            <Badge size="sm" variant={compact ? 'neutral' : 'info'} label={badgeLabel} />
          </span>
        )
      })}
    </div>
  )
}

/** 插件内建参数预设 Copy-on-Pick 选用条（值拷贝进当前配置，不写 preset ID）。 */
export function PluginParameterPresetsBar({
  idPrefix,
  presets,
  currentValues,
  onApplyValues,
}: {
  idPrefix: string
  presets?: readonly PluginParameterPresetDto[] | null
  currentValues: Record<string, unknown>
  onApplyValues: (nextValues: Record<string, unknown>) => void
}) {
  const { locale } = useI18n()
  const [selectedId, setSelectedId] = useState('')
  if (!presets || presets.length === 0) return null
  const activePreset = presets.find((p) => p.id === selectedId) ?? presets[0]
  const desc = activePreset?.description ? resolveLocalizedText(activePreset.description, locale) : ''

  return (
    <div
      className="ies-subblock ies-mt-2"
      data-testid="parameter-presets-bar"
      style={{ padding: 'var(--ies-space-2) var(--ies-space-3)' }}
    >
      <div className="ies-form-row--end">
        <FormField
          label={pt('ies.config_eco.param_presets_label')}
          htmlFor={`${idPrefix}-param-preset`}
          hint={desc || pt('ies.config_eco.param_presets_hint')}
        >
          <Select
            id={`${idPrefix}-param-preset`}
            data-testid="parameter-preset-select"
            value={activePreset?.id ?? ''}
            onChange={(e) => setSelectedId(e.target.value)}
          >
            {presets.map((p) => (
              <option key={p.id} value={p.id}>
                {resolveLocalizedText(p.label, locale, p.id)}
              </option>
            ))}
          </Select>
        </FormField>
        <Button
          size="sm"
          variant="secondary"
          data-testid="parameter-preset-apply"
          onClick={() => {
            if (!activePreset) return
            onApplyValues(copyParameterPresetValues(currentValues, activePreset.values))
          }}
        >
          {pt('ies.config_eco.param_presets_apply')}
        </Button>
      </div>
    </div>
  )
}

function NumericSchemaInput({
  id,
  value,
  integer = false,
  placeholder,
  onChangeNumber,
}: {
  id: string
  value: unknown
  integer?: boolean
  placeholder?: string
  onChangeNumber: (next: unknown) => void
}) {
  const externalText =
    value !== undefined && value !== null ? String(value) : ''
  const [draft, setDraft] = useState(externalText)
  const lastCommittedRef = useRef(externalText)

  useEffect(() => {
    if (externalText !== lastCommittedRef.current) {
      lastCommittedRef.current = externalText
      setDraft(externalText)
    }
  }, [externalText])

  return (
    <Input
      id={id}
      value={draft}
      inputMode="decimal"
      placeholder={placeholder}
      onChange={(e) => {
        const text = e.target.value
        setDraft(text)
        const trimmed = text.trim()
        if (trimmed === '') {
          lastCommittedRef.current = ''
          onChangeNumber(undefined)
          return
        }
        if (integer) {
          if (/^-?\d+$/.test(trimmed)) {
            const n = Number(trimmed)
            if (Number.isSafeInteger(n)) {
              lastCommittedRef.current = String(n)
              onChangeNumber(n)
              return
            }
          }
          if (trimmed === '-') return
          lastCommittedRef.current = trimmed
          onChangeNumber(trimmed)
          return
        }
        if (/^-?\d+(\.\d+)?([eE][+-]?\d+)?$/.test(trimmed)) {
          const n = Number(trimmed)
          if (Number.isFinite(n)) {
            lastCommittedRef.current = String(n)
            onChangeNumber(n)
            return
          }
        }
        // 允许键入小数中间态（如 "0."、"."、"-"、"1e-"），不打断光标
        if (/^-?(\d+\.?|\.\d*)([eE][+-]?)?$/.test(trimmed)) {
          return
        }
        lastCommittedRef.current = trimmed
        onChangeNumber(trimmed)
      }}
    />
  )
}

function ProjectReferenceInput({
  id,
  constraint,
  devices,
  value,
  usedKeysByOthers,
  onChange,
}: {
  id: string
  constraint: ProjectReferenceConstraint
  devices: readonly Device[]
  value: unknown
  usedKeysByOthers?: ReadonlySet<string>
  onChange: (next: unknown) => void
}) {
  const { locale } = useI18n()
  const zh = locale === 'zh'
  const currentKey = encodeProjectRefValue(constraint.kind, value)

  if (constraint.kind === 'device') {
    const options = collectProjectDeviceOptions(devices, constraint)
    const hasCurrent = Boolean(currentKey && options.some((o) => o.instanceId === currentKey))
    return (
      <Select
        id={id}
        value={currentKey}
        onChange={(e) => onChange(decodeProjectRefValue('device', e.target.value))}
      >
        <option value="">
          {options.length === 0
            ? (zh ? '当前画布暂无符合条件的设备实例' : 'No matching devices on canvas')
            : (zh ? '请选择画布设备实例…' : 'Select canvas device…')}
        </option>
        {currentKey && !hasCurrent ? (
          <option value={currentKey}>
            {currentKey} {zh ? '(当前草稿未找到)' : '(not in draft)'}
          </option>
        ) : null}
        {options.map((opt) => {
          const taken = Boolean(
            constraint.uniqueTargets && usedKeysByOthers?.has(opt.instanceId),
          )
          const metaParts = [opt.category, opt.assetOrigin].filter(Boolean).join(' · ')
          const label =
            opt.displayName !== opt.instanceId
              ? `${opt.displayName} (${opt.instanceId})${metaParts ? ` · ${metaParts}` : ''}`
              : `${opt.instanceId}${metaParts ? ` · ${metaParts}` : ''}`
          return (
            <option key={opt.instanceId} value={opt.instanceId} disabled={taken}>
              {label}{taken ? (zh ? ' (已选)' : ' (selected)') : ''}
            </option>
          )
        })}
      </Select>
    )
  }

  const options = collectProjectPortOptions(devices, constraint)
  const hasCurrent = Boolean(
    currentKey && options.some((o) => `${o.instanceId}::${o.interfaceId}` === currentKey),
  )
  return (
    <Select
      id={id}
      value={currentKey}
      onChange={(e) => onChange(decodeProjectRefValue('device_interface', e.target.value))}
    >
      <option value="">
        {options.length === 0
          ? (zh ? '当前画布暂无符合条件的设备端口' : 'No matching device ports on canvas')
          : (zh ? '请选择设备与端口…' : 'Select device & port…')}
      </option>
      {currentKey && !hasCurrent ? (
        <option value={currentKey}>
          {currentKey.replace('::', '.')} {zh ? '(当前草稿未找到)' : '(not in draft)'}
        </option>
      ) : null}
      {options.map((opt) => {
        const key = `${opt.instanceId}::${opt.interfaceId}`
        const taken = Boolean(constraint.uniqueTargets && usedKeysByOthers?.has(key))
        const unitPart = opt.unit ? ` [${opt.unit}]` : ''
        const label = `${opt.instanceId}.${opt.interfaceId} (${opt.carrier}, ${opt.interfaceType})${unitPart}`
        return (
          <option key={key} value={key} disabled={taken}>
            {label}{taken ? (zh ? ' (已选)' : ' (selected)') : ''}
          </option>
        )
      })}
    </Select>
  )
}

function ComputationDataReferenceInput({
  id,
  constraint,
  context,
  value,
  onChange,
}: {
  id: string
  constraint: ComputationDataReferenceConstraint
  context: ProjectBindingContext
  value: unknown
  onChange: (next: unknown) => void
}) {
  const { locale } = useI18n()
  const zh = locale === 'zh'
  const options = useMemo(
    () =>
      collectComputationDataColumnOptions(
        context.datasets,
        context.latestVersionByDs,
        constraint,
      ),
    [context.datasets, context.latestVersionByDs, constraint],
  )
  const currentKey = encodeDatasetColumnKey(value)
  const hasCurrent = Boolean(
    currentKey && options.some((o) => `${o.datasetId}::${o.column}` === currentKey),
  )
  return (
    <Select
      id={id}
      value={currentKey}
      onChange={(e) => onChange(decodeDatasetColumnKey(e.target.value))}
    >
      <option value="">
        {options.length === 0
          ? (zh ? '暂无满足条件的项目数据集列（不可选 data_raw）' : 'No eligible dataset columns (data_raw excluded)')
          : (zh ? '请选择数据集与列…' : 'Select dataset & column…')}
      </option>
      {currentKey && !hasCurrent ? (
        <option value={currentKey}>
          #{currentKey.replace('::', ' · ')} {zh ? '(当前未匹配)' : '(unmatched)'}
        </option>
      ) : null}
      {options.map((opt) => {
        const key = `${opt.datasetId}::${opt.column}`
        return (
          <option key={key} value={key}>
            {formatColumnOptionLabel(opt, zh)}
          </option>
        )
      })}
    </Select>
  )
}

function FactorReferenceInput({
  id,
  constraint,
  context,
  parentObject,
  factorPresets,
  value,
  onChange,
}: {
  id: string
  constraint: FactorReferenceConstraint
  context: ProjectBindingContext
  parentObject: Record<string, unknown>
  factorPresets?: readonly PluginFactorPresetDto[] | null
  value: unknown
  onChange: (next: unknown) => void
}) {
  const { locale } = useI18n()
  const zh = locale === 'zh'
  const [pickedBasis, setPickedBasis] = useState<string | null>(null)

  const obj = isPlainObject(value) ? value : {}
  const mode: 'constant' | 'dataset_column' =
    obj.kind === 'dataset_column' ? 'dataset_column' : 'constant'

  const boundPort = useMemo(
    () => resolveBoundPortInfo(context.devices, parentObject, constraint.portField),
    [context.devices, parentObject, constraint.portField],
  )

  const { compatible: compatiblePresets, other: otherPresets } = useMemo(
    () => partitionFactorPresetsForPort(factorPresets, boundPort, constraint),
    [factorPresets, boundPort, constraint],
  )

  const columnOptions = useMemo(
    () =>
      collectFactorColumnOptions(
        context.datasets,
        context.latestVersionByDs,
        boundPort,
        constraint,
      ),
    [context.datasets, context.latestVersionByDs, boundPort, constraint],
  )

  const currentColKey = encodeDatasetColumnKey(obj)
  const hasCurrentCol = Boolean(
    currentColKey && columnOptions.some((o) => `${o.datasetId}::${o.column}` === currentColKey),
  )

  return (
    <div className="ies-stack--sm" data-testid={`${id}-factor-control`}>
      <div className="ies-flex ies-flex--wrap" style={{ gap: '8px', alignItems: 'center' }}>
        <div className="ies-segmented" role="group" aria-label={pt('ies.config_eco.factor_mode')}>
          <button
            type="button"
            id={`${id}-mode-constant`}
            data-testid="factor-mode-constant"
            className={`ies-segmented__btn${mode === 'constant' ? ' is-active' : ''}`}
            aria-pressed={mode === 'constant'}
            onClick={() => {
              if (mode === 'constant') return
              setPickedBasis(null)
              onChange({ kind: 'constant', value: 0, unit: '' })
            }}
          >
            {pt('ies.config_eco.factor_mode_constant')}
          </button>
          <button
            type="button"
            id={`${id}-mode-dataset`}
            data-testid="factor-mode-dataset"
            className={`ies-segmented__btn${mode === 'dataset_column' ? ' is-active' : ''}`}
            aria-pressed={mode === 'dataset_column'}
            onClick={() => {
              if (mode === 'dataset_column') return
              setPickedBasis(null)
              onChange({ kind: 'dataset_column', dataset_id: '', column: '' })
            }}
          >
            {pt('ies.config_eco.factor_mode_dataset')}
          </button>
        </div>
        <span className="ies-text-note">
          {zh
            ? `目标乘积量纲：${constraint.productUnitCompatibleWith}`
            : `Target product unit: ${constraint.productUnitCompatibleWith}`}
        </span>
      </div>

      {mode === 'constant' ? (
        <div className="ies-stack--sm">
          {compatiblePresets.length > 0 || otherPresets.length > 0 ? (
            <Select
              id={`${id}-preset`}
              data-testid="factor-preset-select"
              aria-label={pt('ies.config_eco.factor_preset_pick')}
              value=""
              onChange={(e) => {
                const chosenId = e.target.value
                if (!chosenId) return
                const preset = [...compatiblePresets, ...otherPresets].find((p) => p.id === chosenId)
                if (!preset) return
                onChange(copyFactorPresetValue(preset))
                const basis = preset.basis ? resolveLocalizedText(preset.basis, locale) : ''
                setPickedBasis(basis || null)
              }}
            >
              <option value="">{pt('ies.config_eco.factor_preset_pick')}</option>
              {compatiblePresets.map((p) => (
                <option key={p.id} value={p.id}>
                  {resolveLocalizedText(p.label, locale, p.id)} — {p.value} {p.unit}
                  {p.carrier ? ` (${p.carrier})` : ''}
                </option>
              ))}
              {otherPresets.length > 0 ? (
                <optgroup label={zh ? '其他参考预设（载能/量纲不匹配当前端口）' : 'Other presets (carrier/dimension mismatch)'}>
                  {otherPresets.map((p) => (
                    <option key={p.id} value={p.id}>
                      {resolveLocalizedText(p.label, locale, p.id)} — {p.value} {p.unit}
                      {p.carrier ? ` (${p.carrier})` : ''}
                    </option>
                  ))}
                </optgroup>
              ) : null}
            </Select>
          ) : null}
          <div className="ies-form-grid">
            <FormField label={pt('ies.config_eco.factor_value')} htmlFor={`${id}-value`} required>
              <NumericSchemaInput
                id={`${id}-value`}
                value={obj.value}
                placeholder="0"
                onChangeNumber={(nextVal) => {
                  setPickedBasis(null)
                  onChange({
                    kind: 'constant',
                    value: nextVal === undefined ? '' : nextVal,
                    unit: typeof obj.unit === 'string' ? obj.unit : '',
                  })
                }}
              />
            </FormField>
            <FormField label={pt('ies.config_eco.factor_unit')} htmlFor={`${id}-unit`} required>
              <Input
                id={`${id}-unit`}
                value={typeof obj.unit === 'string' ? obj.unit : ''}
                placeholder={
                  boundPort?.unit
                    ? `${constraint.productUnitCompatibleWith}/${boundPort.unit === 'kW' && constraint.portAggregation === 'integrate_step' ? 'kWh' : boundPort.unit}`
                    : constraint.productUnitCompatibleWith
                }
                onChange={(e) => {
                  setPickedBasis(null)
                  onChange({
                    kind: 'constant',
                    value: obj.value ?? '',
                    unit: e.target.value,
                  })
                }}
              />
            </FormField>
          </div>
          {pickedBasis ? <p className="ies-text-note" style={{ margin: 0 }}>{pickedBasis}</p> : null}
        </div>
      ) : (
        <Select
          id={`${id}-dataset-col`}
          data-testid="factor-dataset-select"
          value={currentColKey}
          onChange={(e) => {
            const decoded = decodeDatasetColumnKey(e.target.value)
            if (!decoded) {
              onChange({ kind: 'dataset_column', dataset_id: '', column: '' })
              return
            }
            onChange({ kind: 'dataset_column', dataset_id: decoded.dataset_id, column: decoded.column })
          }}
        >
          <option value="">
            {columnOptions.length === 0
              ? (zh
                  ? '暂无量纲匹配的项目动态数据集列（请确认已上传非 data_raw 数据集）'
                  : 'No dimension-compatible dataset columns available (data_raw excluded)')
              : (zh ? '请选择动态因子数据集与列…' : 'Select dynamic factor dataset & column…')}
          </option>
          {currentColKey && !hasCurrentCol ? (
            <option value={currentColKey}>
              #{currentColKey.replace('::', ' · ')} {zh ? '(当前未匹配)' : '(unmatched)'}
            </option>
          ) : null}
          {columnOptions.map((opt) => {
            const key = `${opt.datasetId}::${opt.column}`
            return (
              <option key={key} value={key}>
                {formatColumnOptionLabel(opt, zh)}
              </option>
            )
          })}
        </Select>
      )}
    </div>
  )
}

function InlineJsonSchemaField({
  idPrefix,
  spec,
  rawPropSchema,
  value,
  onChangeField,
  onInlineError,
  onOpenYaml,
}: {
  idPrefix: string
  spec: StructuredSchemaFieldSpec
  rawPropSchema: Record<string, unknown> | null
  value: unknown
  onChangeField: (spec: StructuredSchemaFieldSpec, nextVal: unknown) => void
  onInlineError: (fieldKey: string, error: string | null) => void
  onOpenYaml: () => void
}) {
  const { t, locale } = useI18n()
  const fieldKey = `${idPrefix}-${spec.name}`
  const editorId = `${fieldKey}-json`
  const externalSerialized = value === undefined ? '' : JSON.stringify(value, null, 2)
  const [open, setOpen] = useState(false)
  const [draft, setDraft] = useState(externalSerialized)
  const [parseError, setParseError] = useState<string | null>(null)
  const lastExternalRef = useRef(externalSerialized)

  useEffect(() => {
    if (externalSerialized !== lastExternalRef.current) {
      lastExternalRef.current = externalSerialized
      setDraft(externalSerialized)
      setParseError(null)
      onInlineError(fieldKey, null)
    }
  }, [externalSerialized, fieldKey, onInlineError])

  useEffect(() => () => onInlineError(fieldKey, null), [fieldKey, onInlineError])

  useEffect(() => {
    if (open) {
      document.getElementById(editorId)?.focus()
    }
  }, [open, editorId])

  const rootGuide = spec.guidance.find((g) => g.path === spec.name)
  const subGuides = spec.guidance.filter((g) => g.path !== spec.name)
  const rootLabel = rootGuide ? engineeringText(rootGuide.semantics.label, locale) : undefined
  const ariaLabel = rootLabel ? `${spec.name} (${rootLabel}) JSON` : `${spec.name} JSON`
  const placeholder = placeholderFromSchema(rawPropSchema)

  const handleDraftChange = (nextText: string) => {
    setDraft(nextText)
    const trimmed = nextText.trim()
    if (!trimmed) {
      lastExternalRef.current = ''
      setParseError(null)
      onInlineError(fieldKey, null)
      onChangeField(spec, undefined)
      return
    }
    let parsed: unknown
    try {
      parsed = JSON.parse(trimmed) as unknown
    } catch {
      const msg = pt('ies.config.invalid_json')
      setParseError(msg)
      onInlineError(fieldKey, `${spec.name}: ${msg}`)
      return
    }
    if (rawPropSchema?.type === 'object' && !isPlainObject(parsed)) {
      const msg = t('ies.config.invalid_json_object')
      setParseError(msg)
      onInlineError(fieldKey, `${spec.name}: ${msg}`)
      return
    }
    if (rawPropSchema?.type === 'array' && !Array.isArray(parsed)) {
      const msg = t('ies.config.invalid_json_array')
      setParseError(msg)
      onInlineError(fieldKey, `${spec.name}: ${msg}`)
      return
    }
    lastExternalRef.current = JSON.stringify(parsed, null, 2)
    setParseError(null)
    onInlineError(fieldKey, null)
    onChangeField(spec, parsed)
  }

  return (
    <div className="ies-json-field-inline">
      <div className="ies-json-field-inline__head">
        {rootGuide ? (
          <EngineeringHelp name={spec.name} semantics={rootGuide.semantics}>
            <code className="ies-mono">{spec.name}</code>
            {rootLabel ? ` · ${rootLabel}` : ''}
          </EngineeringHelp>
        ) : (
          <code className="ies-mono">{spec.name}</code>
        )}
        <a
          href="#calc-yaml"
          className="ies-inline-link"
          aria-expanded={open}
          aria-controls={open ? editorId : undefined}
          onClick={(e) => {
            e.preventDefault()
            setOpen((prev) => {
              const next = !prev
              if (next && !parseError) setDraft(externalSerialized)
              return next
            })
          }}
        >
          {open
            ? (locale === 'zh' ? '收起 JSON 编辑' : 'Hide JSON editor')
            : (locale === 'zh' ? '在 JSON 中编辑' : 'Edit in JSON')}
        </a>
      </div>
      {subGuides.map(({ path, semantics }) => {
        const textLabel = engineeringText(semantics.label, locale)
        return (
          <div className="ies-flex ies-text-note" key={path}>
            <EngineeringHelp name={path} semantics={semantics}>
              <code className="ies-mono">{path}</code>
              {textLabel ? ` · ${textLabel}` : ''}
            </EngineeringHelp>
          </div>
        )
      })}
      {open ? (
        <div className="ies-json-field-inline__editor">
          <Textarea
            id={editorId}
            className="ies-code-textarea"
            aria-label={ariaLabel}
            value={draft}
            onChange={(e) => handleDraftChange(e.target.value)}
            rows={Math.min(10, Math.max(3, draft ? draft.split('\n').length + 1 : 3))}
            placeholder={placeholder}
            invalid={!!parseError}
          />
          <div className="ies-json-field-inline__footer">
            <span className="ies-form-message">
              {locale === 'zh'
                ? '编辑内容实时同步至完整 YAML 配置；清空可恢复默认。'
                : 'Changes sync live to full YAML config; clear to restore default.'}
            </span>
            <a
              href="#calc-yaml"
              className="ies-inline-link"
              onClick={(e) => {
                e.preventDefault()
                onOpenYaml()
              }}
            >
              {locale === 'zh' ? '在 YAML 文档中查看' : 'View in YAML document'}
            </a>
          </div>
        </div>
      ) : null}
      {parseError ? (
        <p className="ies-form-message ies-form-message--error" role="alert">
          {parseError}
        </p>
      ) : null}
    </div>
  )
}

function ScalarPropertyControl({
  id,
  name,
  propSchema,
  required,
  value,
  onChange,
}: {
  id: string
  name: string
  propSchema: Record<string, unknown>
  required: boolean
  value: unknown
  onChange: (next: unknown) => void
}) {
  const { locale } = useI18n()
  const sem = propSemantics(propSchema)
  const unit = propUnit(propSchema)
  const baseTitle = propTitle(name, propSchema, locale)
  const title = unit ? `${baseTitle} (${unit})` : baseTitle
  const plainHint = propPlainHint(propSchema)
  const rawType = propSchema.type
  const enumValues = Array.isArray(propSchema.enum) ? propSchema.enum.map((v) => String(v)) : null

  if (rawType === 'boolean') {
    const checked = typeof value === 'boolean' ? value : Boolean(propSchema.default)
    return (
      <FormField label={title} htmlFor={id} hint={plainHint} semantics={sem}>
        <Checkbox
          id={id}
          checked={checked}
          onChange={(e) => onChange(e.target.checked)}
          label={title}
        />
      </FormField>
    )
  }

  if (enumValues) {
    const textVal =
      value !== undefined && value !== null
        ? String(value)
        : propSchema.default !== undefined && propSchema.default !== null
          ? String(propSchema.default)
          : ''
    return (
      <FormField
        label={title}
        htmlFor={id}
        required={required}
        hint={plainHint}
        semantics={sem}
        activeOption={textVal}
      >
        <Select
          id={id}
          value={textVal}
          onChange={(e) => onChange(e.target.value === '' ? undefined : e.target.value)}
        >
          <option value="">—</option>
          {enumValues.map((opt) => (
            <option key={opt} value={opt}>
              {opt}
            </option>
          ))}
        </Select>
      </FormField>
    )
  }

  if (rawType === 'number' || rawType === 'integer') {
    const displayVal =
      value !== undefined && value !== null ? value : propSchema.default
    return (
      <FormField label={title} htmlFor={id} required={required} hint={plainHint} semantics={sem}>
        <NumericSchemaInput
          id={id}
          value={displayVal}
          integer={rawType === 'integer'}
          onChangeNumber={onChange}
        />
      </FormField>
    )
  }

  const textVal =
    value !== undefined && value !== null
      ? String(value)
      : propSchema.default !== undefined && propSchema.default !== null
        ? String(propSchema.default)
        : ''
  return (
    <FormField label={title} htmlFor={id} required={required} hint={plainHint} semantics={sem}>
      <Input
        id={id}
        value={textVal}
        onChange={(e) => onChange(e.target.value.trim() === '' ? undefined : e.target.value)}
      />
    </FormField>
  )
}

function StructuredBindingArrayField({
  idPrefix,
  name,
  rootSchema,
  propSchema,
  required,
  value,
  context,
  factorPresets,
  onChange,
}: {
  idPrefix: string
  name: string
  rootSchema: Record<string, unknown>
  propSchema: Record<string, unknown>
  required: boolean
  value: unknown
  context: ProjectBindingContext
  factorPresets?: readonly PluginFactorPresetDto[] | null
  onChange: (next: unknown) => void
}) {
  const { locale } = useI18n()
  const zh = locale === 'zh'
  const itemSchema = resolveSchemaNode(rootSchema, propSchema.items)
  if (!itemSchema) return null

  const rows = Array.isArray(value) ? value : []
  const minItems = typeof propSchema.minItems === 'number' ? propSchema.minItems : 0
  const maxItems = typeof propSchema.maxItems === 'number' ? propSchema.maxItems : Infinity
  const sem = propSemantics(propSchema)
  const title = propTitle(name, propSchema, locale)
  const plainHint = propPlainHint(propSchema)

  const directPr = readProjectReference(rootSchema, itemSchema)
  const directDr = readComputationDataReference(rootSchema, itemSchema)
  const itemProps = isPlainObject(itemSchema.properties) ? itemSchema.properties : {}
  const itemRequired = new Set(
    Array.isArray(itemSchema.required)
      ? itemSchema.required.filter((x): x is string => typeof x === 'string')
      : [],
  )

  const usedKeysForDirectPr = (skipIdx: number): Set<string> => {
    const used = new Set<string>()
    if (!directPr?.uniqueTargets) return used
    rows.forEach((r, i) => {
      if (i === skipIdx) return
      const key = encodeProjectRefValue(directPr.kind, r)
      if (key) used.add(key)
    })
    return used
  }

  const usedKeysForSubPr = (
    subKey: string,
    pr: ProjectReferenceConstraint,
    skipIdx: number,
  ): Set<string> => {
    const used = new Set<string>()
    if (!pr.uniqueTargets) return used
    rows.forEach((r, i) => {
      if (i === skipIdx || !isPlainObject(r)) return
      const key = encodeProjectRefValue(pr.kind, r[subKey])
      if (key) used.add(key)
    })
    return used
  }

  return (
    <div
      className="ies-subblock"
      style={{ gridColumn: '1 / -1' }}
      data-testid={`${idPrefix}-${name}-array`}
    >
      <div className="ies-flex ies-flex--between ies-flex--wrap" style={{ marginBottom: '8px', gap: '8px' }}>
        <div>
          {sem ? (
            <EngineeringHelp name={name} semantics={sem}>
              <strong>{title}</strong>
              {required ? ' *' : ''}
            </EngineeringHelp>
          ) : (
            <strong>
              {title}
              {required ? ' *' : ''}
            </strong>
          )}
          {plainHint ? <div className="ies-text-note">{plainHint}</div> : null}
        </div>
        <Button
          size="sm"
          variant="secondary"
          data-testid="binding-array-add"
          disabled={rows.length >= maxItems}
          onClick={() => {
            const nextItem = buildDefaultStructuredItem(rootSchema, itemSchema)
            onChange([...rows, nextItem])
          }}
        >
          {pt('ies.config_eco.binding_add_row')}
        </Button>
      </div>

      {rows.length === 0 ? (
        <p className="ies-text-note" style={{ margin: 0 }}>
          {pt('ies.config_eco.binding_empty')}
        </p>
      ) : (
        <div className="ies-stack--sm">
          {rows.map((rawRow, idx) => {
            const rowObj = isPlainObject(rawRow) ? rawRow : {}
            return (
              <div key={idx} className="ies-item-divider" style={{ paddingTop: '8px' }}>
                <div className="ies-flex ies-flex--between" style={{ marginBottom: '6px' }}>
                  <span className="ies-mono" style={{ fontSize: '0.8rem' }}>
                    #{idx + 1}
                  </span>
                  {rows.length > minItems ? (
                    <Button
                      size="sm"
                      variant="danger-outline"
                      data-testid="binding-array-remove"
                      onClick={() => onChange(rows.filter((_, i) => i !== idx))}
                    >
                      {pt('ies.config_eco.remove')}
                    </Button>
                  ) : null}
                </div>

                {directPr ? (
                  <FormField
                    label={propTitle(zh ? '绑定目标' : 'Bound target', itemSchema, locale)}
                    htmlFor={`${idPrefix}-${name}-${idx}`}
                    required
                  >
                    <ProjectReferenceInput
                      id={`${idPrefix}-${name}-${idx}`}
                      constraint={directPr}
                      devices={context.devices}
                      value={rawRow}
                      usedKeysByOthers={usedKeysForDirectPr(idx)}
                      onChange={(nextVal) => {
                        const nextRows = rows.map((r, i) => (i === idx ? (nextVal ?? {}) : r))
                        onChange(nextRows)
                      }}
                    />
                  </FormField>
                ) : directDr ? (
                  <FormField
                    label={propTitle(zh ? '数据列' : 'Dataset column', itemSchema, locale)}
                    htmlFor={`${idPrefix}-${name}-${idx}`}
                    required
                  >
                    <ComputationDataReferenceInput
                      id={`${idPrefix}-${name}-${idx}`}
                      constraint={directDr}
                      context={context}
                      value={rawRow}
                      onChange={(nextVal) => {
                        const nextRows = rows.map((r, i) => (i === idx ? (nextVal ?? {}) : r))
                        onChange(nextRows)
                      }}
                    />
                  </FormField>
                ) : (
                  <div className="ies-form-grid">
                    {Object.entries(itemProps).map(([subKey, rawSub]) => {
                      const subSchema = resolveSchemaNode(rootSchema, rawSub)
                      if (!subSchema) return null
                      const subId = `${idPrefix}-${name}-${idx}-${subKey}`
                      const subReq = itemRequired.has(subKey)
                      const subLabel = propTitle(subKey, subSchema, locale)
                      const subSem = propSemantics(subSchema)
                      const subHint = propPlainHint(subSchema)
                      const patchRow = (nextVal: unknown) => {
                        const nextRows = rows.map((r, i) => {
                          if (i !== idx) return r
                          const copy = isPlainObject(r) ? { ...r } : {}
                          if (nextVal === undefined) delete copy[subKey]
                          else copy[subKey] = nextVal
                          return copy
                        })
                        onChange(nextRows)
                      }

                      const subPr = readProjectReference(rootSchema, subSchema)
                      if (subPr) {
                        return (
                          <div key={subKey} style={{ gridColumn: '1 / -1' }}>
                            <FormField
                              label={subLabel}
                              htmlFor={subId}
                              required={subReq}
                              hint={subHint}
                              semantics={subSem}
                            >
                              <ProjectReferenceInput
                                id={subId}
                                constraint={subPr}
                                devices={context.devices}
                                value={rowObj[subKey]}
                                usedKeysByOthers={usedKeysForSubPr(subKey, subPr, idx)}
                                onChange={patchRow}
                              />
                            </FormField>
                          </div>
                        )
                      }

                      const subFr = readFactorReference(rootSchema, subSchema)
                      if (subFr) {
                        return (
                          <div key={subKey} style={{ gridColumn: '1 / -1' }}>
                            <FormField
                              label={subLabel}
                              htmlFor={subId}
                              required={subReq}
                              hint={subHint}
                              semantics={subSem}
                            >
                              <FactorReferenceInput
                                id={subId}
                                constraint={subFr}
                                context={context}
                                parentObject={rowObj}
                                factorPresets={factorPresets}
                                value={rowObj[subKey]}
                                onChange={patchRow}
                              />
                            </FormField>
                          </div>
                        )
                      }

                      const subDr = readComputationDataReference(rootSchema, subSchema)
                      if (subDr) {
                        return (
                          <div key={subKey} style={{ gridColumn: '1 / -1' }}>
                            <FormField
                              label={subLabel}
                              htmlFor={subId}
                              required={subReq}
                              hint={subHint}
                              semantics={subSem}
                            >
                              <ComputationDataReferenceInput
                                id={subId}
                                constraint={subDr}
                                context={context}
                                value={rowObj[subKey]}
                                onChange={patchRow}
                              />
                            </FormField>
                          </div>
                        )
                      }

                      return (
                        <ScalarPropertyControl
                          key={subKey}
                          id={subId}
                          name={subKey}
                          propSchema={subSchema}
                          required={subReq}
                          value={rowObj[subKey]}
                          onChange={patchRow}
                        />
                      )
                    })}
                  </div>
                )}
              </div>
            )
          })}
        </div>
      )}
    </div>
  )
}

/** 渲染单个插件（generator / solver / algorithm / evaluator）的完整参数表单。 */
export function PluginParameterFields({
  idPrefix,
  schema,
  values,
  projectContext,
  factorPresets,
  onChangeField,
  onInlineJsonError,
  onOpenYaml,
}: {
  idPrefix: string
  schema: Record<string, unknown> | null
  values: Record<string, unknown>
  projectContext?: ProjectBindingContext
  factorPresets?: readonly PluginFactorPresetDto[] | null
  onChangeField: (spec: SchemaFieldSpec | StructuredSchemaFieldSpec, nextVal: unknown) => void
  onInlineJsonError: (fieldKey: string, error: string | null) => void
  onOpenYaml: () => void
}) {
  const { locale } = useI18n()
  const fields = extractSchemaFields(schema)
  if (fields.length === 0 || !schema) return null
  const requiredSet = new Set(
    Array.isArray(schema.required)
      ? schema.required.filter((x): x is string => typeof x === 'string')
      : [],
  )
  const ctx: ProjectBindingContext = projectContext ?? {
    devices: [],
    datasets: [],
    latestVersionByDs: {},
  }
  const hasAnyStructured = fields.some((f) => f.type === 'json')
  const isCompactSingle = fields.length <= 2 && !hasAnyStructured

  return (
    <div className={isCompactSingle ? 'ies-form-grid--bounded' : 'ies-form-grid'}>
      {fields.map((spec) => {
        const rawProp = getRawPropertySchema(schema, spec.name)
        const resolvedProp = resolveSchemaNode(schema, rawProp)
        const fieldId = `${idPrefix}-${spec.name}`
        const isReq = requiredSet.has(spec.name)

        if (spec.type === 'json' && resolvedProp && hasBindingAnnotation(schema, resolvedProp)) {
          const title = propTitle(spec.name, resolvedProp, locale)
          const sem = propSemantics(resolvedProp)
          const plainHint = propPlainHint(resolvedProp)

          const pr = readProjectReference(schema, resolvedProp)
          if (pr) {
            return (
              <div key={spec.name} style={{ gridColumn: '1 / -1' }}>
                <FormField label={title} htmlFor={fieldId} required={isReq} hint={plainHint} semantics={sem}>
                  <ProjectReferenceInput
                    id={fieldId}
                    constraint={pr}
                    devices={ctx.devices}
                    value={values[spec.name]}
                    onChange={(nextVal) => onChangeField(spec, nextVal)}
                  />
                </FormField>
              </div>
            )
          }

          const fr = readFactorReference(schema, resolvedProp)
          if (fr) {
            return (
              <div key={spec.name} style={{ gridColumn: '1 / -1' }}>
                <FormField label={title} htmlFor={fieldId} required={isReq} hint={plainHint} semantics={sem}>
                  <FactorReferenceInput
                    id={fieldId}
                    constraint={fr}
                    context={ctx}
                    parentObject={values}
                    factorPresets={factorPresets}
                    value={values[spec.name]}
                    onChange={(nextVal) => onChangeField(spec, nextVal)}
                  />
                </FormField>
              </div>
            )
          }

          const dr = readComputationDataReference(schema, resolvedProp)
          if (dr) {
            return (
              <div key={spec.name} style={{ gridColumn: '1 / -1' }}>
                <FormField label={title} htmlFor={fieldId} required={isReq} hint={plainHint} semantics={sem}>
                  <ComputationDataReferenceInput
                    id={fieldId}
                    constraint={dr}
                    context={ctx}
                    value={values[spec.name]}
                    onChange={(nextVal) => onChangeField(spec, nextVal)}
                  />
                </FormField>
              </div>
            )
          }

          if (resolvedProp.type === 'array' && resolvedProp.items !== undefined) {
            return (
              <StructuredBindingArrayField
                key={spec.name}
                idPrefix={idPrefix}
                name={spec.name}
                rootSchema={schema}
                propSchema={resolvedProp}
                required={isReq}
                value={values[spec.name]}
                context={ctx}
                factorPresets={factorPresets}
                onChange={(nextVal) => onChangeField(spec, nextVal)}
              />
            )
          }

          // 嵌套 object 内含绑定字段（递归使用同一渲染器）
          if (isPlainObject(resolvedProp.properties)) {
            const nestedObj = isPlainObject(values[spec.name])
              ? (values[spec.name] as Record<string, unknown>)
              : {}
            const nestedSchema: Record<string, unknown> = {
              ...resolvedProp,
              ...(schema.$defs ? { $defs: schema.$defs } : {}),
              ...(schema.definitions ? { definitions: schema.definitions } : {}),
            }
            return (
              <div key={spec.name} className="ies-subblock" style={{ gridColumn: '1 / -1' }}>
                <div style={{ marginBottom: '8px' }}>
                  {sem ? (
                    <EngineeringHelp name={spec.name} semantics={sem}>
                      <strong>{title}</strong>
                    </EngineeringHelp>
                  ) : (
                    <strong>{title}</strong>
                  )}
                  {plainHint ? <div className="ies-text-note">{plainHint}</div> : null}
                </div>
                <PluginParameterFields
                  idPrefix={fieldId}
                  schema={nestedSchema}
                  values={nestedObj}
                  projectContext={ctx}
                  factorPresets={factorPresets}
                  onChangeField={(childSpec, nextChildVal) => {
                    const nextNested = { ...nestedObj }
                    if (nextChildVal === undefined) delete nextNested[childSpec.name]
                    else nextNested[childSpec.name] = nextChildVal
                    onChangeField(spec, nextNested)
                  }}
                  onInlineJsonError={onInlineJsonError}
                  onOpenYaml={onOpenYaml}
                />
              </div>
            )
          }
        }

        if (spec.type === 'json') {
          return (
            <InlineJsonSchemaField
              key={spec.name}
              idPrefix={idPrefix}
              spec={spec}
              rawPropSchema={rawProp}
              value={values[spec.name]}
              onChangeField={onChangeField}
              onInlineError={onInlineJsonError}
              onOpenYaml={onOpenYaml}
            />
          )
        }

        const current = values[spec.name]
        const inputId = `${idPrefix}-${spec.name}`
        const baseTitle = engineeringText(spec.engineeringSemantics?.label, locale) ?? spec.title
        const title = spec.unit ? `${baseTitle} (${spec.unit})` : baseTitle
        const plainHint = spec.engineeringSemantics ? undefined : (spec.description || undefined)

        if (spec.type === 'boolean') {
          const checked = typeof current === 'boolean' ? current : Boolean(spec.defaultValue)
          return (
            <FormField key={spec.name} label={title} htmlFor={inputId} hint={plainHint} semantics={spec.engineeringSemantics}>
              <Checkbox
                id={inputId}
                checked={checked}
                onChange={(e) => onChangeField(spec, e.target.checked)}
                label={title}
              />
            </FormField>
          )
        }
        const textVal = current !== undefined && current !== null
          ? String(current)
          : spec.defaultValue !== undefined && spec.defaultValue !== null
            ? String(spec.defaultValue)
            : ''
        if (spec.enumValues) {
          return (
            <FormField
              key={spec.name}
              label={title}
              htmlFor={inputId}
              required={spec.required}
              hint={plainHint}
              semantics={spec.engineeringSemantics}
              activeOption={textVal}
            >
              <Select
                id={inputId}
                value={textVal}
                onChange={(e) => onChangeField(spec, coerceSchemaFieldValue(spec, e.target.value))}
              >
                <option value="">—</option>
                {spec.enumValues.map((opt) => (
                  <option key={opt} value={opt}>{opt}</option>
                ))}
              </Select>
            </FormField>
          )
        }
        if (spec.type === 'number' || spec.type === 'integer') {
          return (
            <FormField
              key={spec.name}
              label={title}
              htmlFor={inputId}
              required={spec.required}
              hint={plainHint}
              semantics={spec.engineeringSemantics}
            >
              <NumericSchemaInput
                id={inputId}
                value={current !== undefined && current !== null ? current : spec.defaultValue}
                integer={spec.type === 'integer'}
                onChangeNumber={(nextVal) => onChangeField(spec, nextVal)}
              />
            </FormField>
          )
        }
        return (
          <FormField
            key={spec.name}
            label={title}
            htmlFor={inputId}
            required={spec.required}
            hint={plainHint}
            semantics={spec.engineeringSemantics}
          >
            <Input
              id={inputId}
              value={textVal}
              onChange={(e) => onChangeField(spec, coerceSchemaFieldValue(spec, e.target.value))}
            />
          </FormField>
        )
      })}
    </div>
  )
}
