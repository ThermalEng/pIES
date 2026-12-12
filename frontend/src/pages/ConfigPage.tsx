/**
 * 计算配置页（CalculationConfig revision 编辑器，表单编辑 ↔ 完整 YAML 文档双视图）。
 *
 * - 读取: GET /config → 最新 revision 全文填表并同步 YAML; 404 即空白表单
 *   (仅时间限制取 GET /deployment/defaults 公开初值并同一次原子填入, 其余留空不预填;
 *   初值加载失败即明确报错);
 * - 视图: 顶部切换「表单编辑」（基础计算参数 + 阶段插件目录，无重复字段）与
 *   「完整 YAML 文档」（YAML 1.2 兼容粘贴 JSON，双向同步，可编写自定义插件引用与原始参数）;
 * - 保存: PUT {calculation_config}（单所有者最后写胜出）; 422 保留完整编辑态并定位错误。
 *
 * 挂载方式: 路由 /projects/:id/config 由 useParams 取项目 id;
 * 也可由工作台以 <ConfigPage projectId={id} /> 方式嵌入。
 */

import { useCallback, useEffect, useRef, useState } from 'react'
import { useParams } from 'react-router-dom'

import {
  addPredictionEntry,
  calcConfigDraftFromBody,
  calcConfigFromYaml,
  calcConfigToYaml,
  coerceSchemaFieldValue,
  emptyCalcConfigDraft,
  extractSchemaFields,
  getCalcConfig,
  getDeploymentDefaults,
  getStageCatalog,
  saveCalcConfig,
} from '../features/config'
import type {
  CalcConfigFormDraft,
  PredictionEntry,
  SchemaFieldSpec,
  StageCatalogDto,
  StageCatalogEntryDto,
  StructuredSchemaFieldSpec,
} from '../features/config'
import { PlatformSemanticsAlert, domainSemantics, usePlatformSemantics } from '../features/semantics'
import { Alert, Badge, Button, Card, Checkbox, EmptyState, FormField, Input, Select, Spinner, Textarea } from '../components/ui'
import { EngineeringHelp, engineeringText } from '../components/EngineeringHelp'
import { errorMessage, useI18n } from '../i18n'
import { pt } from '../i18n/pageMessages'
import { ApiError } from '../types'
import type { CalculationConfigBody } from '../types'

export interface ConfigPageProps {
  projectId?: number
}

const STANDARD_OUTPUTS: ReadonlyArray<{ value: string; zh: string; en: string }> = [
  { value: 'solution', zh: 'solution（工程与财务解）', en: 'solution (Engineering & financial solution)' },
  { value: 'metrics', zh: 'metrics（汇总指标）', en: 'metrics (Summary metrics)' },
]

const STANDARD_PRECISIONS = new Set(['', 'low', 'medium', 'high'])

function formatYamlParseError(
  errorKind: 'empty' | 'syntax' | 'not_object' | 'invalid_field' | 'invalid_protocol',
  detail?: string,
): string {
  if (errorKind === 'not_object' || errorKind === 'empty') {
    return pt('ies.config.yaml_not_object')
  }
  if (errorKind === 'invalid_field') {
    return pt('ies.config.yaml_invalid_field', { field: detail ?? '' })
  }
  if (errorKind === 'invalid_protocol') {
    return pt('ies.config.yaml_invalid_protocol', { detail: detail ?? '' })
  }
  const base = pt('ies.config.yaml_invalid')
  return detail ? `${base}：${detail}` : base
}

export default function ConfigPage(props: ConfigPageProps) {
  const { t, locale } = useI18n()
  const zh = locale === 'zh'
  const { domains: platformSemantics, error: semanticsError } = usePlatformSemantics()
  const { id } = useParams()
  const pid = props.projectId ?? (id === undefined ? undefined : Number(id))

  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [revision, setRevision] = useState<number | null>(null)
  const [view, setView] = useState<'form' | 'document'>('form')
  const [yamlText, setYamlText] = useState(() => calcConfigToYaml(emptyCalcConfigDraft()))
  const [yamlError, setYamlError] = useState<string | null>(null)

  const [mode, setMode] = useState('')
  const [generator, setGenerator] = useState('')
  const [solver, setSolver] = useState('')
  const [algorithm, setAlgorithm] = useState('')
  const [precision, setPrecision] = useState('')
  const [timeLimit, setTimeLimit] = useState('')
  const [seed, setSeed] = useState('')
  const [outputs, setOutputs] = useState<string[]>([])
  const [predictions, setPredictions] = useState<CalculationConfigBody['predictions']>([])
  const [evaluators, setEvaluators] = useState<CalculationConfigBody['evaluators']>([])
  const [options, setOptions] = useState<Record<string, unknown>>({})

  const [fieldErrors, setFieldErrors] = useState<Record<string, string>>({})
  const [inlineJsonErrors, setInlineJsonErrors] = useState<Record<string, string>>({})
  const [saving, setSaving] = useState(false)
  const [notice, setNotice] = useState<{ kind: 'success' | 'error'; text: string } | null>(null)
  const [stageCatalog, setStageCatalog] = useState<StageCatalogDto | null>(null)
  const [catalogError, setCatalogError] = useState<string | null>(null)
  const [selectedPredictor, setSelectedPredictor] = useState('')
  const [predictorInstance, setPredictorInstance] = useState('')
  const [predictorInterface, setPredictorInterface] = useState('')
  const [selectedEvaluator, setSelectedEvaluator] = useState('')
  const focusYamlRef = useRef(false)

  function currentDraft(): CalcConfigFormDraft {
    return {
      mode,
      generator,
      solver,
      algorithm,
      precision,
      timeLimit,
      seed,
      outputs,
      predictions,
      evaluators,
      options,
    }
  }

  function applyDraft(draft: CalcConfigFormDraft) {
    setMode(draft.mode)
    setGenerator(draft.generator)
    setSolver(draft.solver)
    setAlgorithm(draft.algorithm)
    setPrecision(draft.precision)
    setTimeLimit(draft.timeLimit)
    setSeed(draft.seed)
    setOutputs(draft.outputs)
    setPredictions(draft.predictions)
    setEvaluators(draft.evaluators)
    setOptions(draft.options)
  }

  function applyBody(body: CalculationConfigBody, rev: number | null) {
    const draft = calcConfigDraftFromBody(body)
    applyDraft(draft)
    setYamlText(calcConfigToYaml(draft))
    setRevision(rev)
    setFieldErrors({})
    setInlineJsonErrors({})
    setYamlError(null)
    setNotice(null)
  }

  const handleInlineJsonError = useCallback((fieldKey: string, err: string | null) => {
    setInlineJsonErrors((prev) => {
      if (err === null) {
        if (!(fieldKey in prev)) return prev
        const next = { ...prev }
        delete next[fieldKey]
        return next
      }
      if (prev[fieldKey] === err) return prev
      return { ...prev, [fieldKey]: err }
    })
  }, [])

  useEffect(() => {
    if (view === 'document' && focusYamlRef.current) {
      focusYamlRef.current = false
      document.getElementById('calc-yaml')?.focus()
    }
  }, [view])

  useEffect(() => {
    if (pid === undefined) {
      setLoading(false)
      return
    }
    const projectIdNum: number = pid
    let cancelled = false
    async function load() {
      setLoading(true)
      setError(null)
      try {
        const cfg = await getCalcConfig(projectIdNum)
        if (!cancelled) applyBody(cfg.calculation_config, cfg.revision)
      } catch (err) {
        if (cancelled) return
        if (err instanceof ApiError && err.status === 404) {
          // 空白新建: 时间初值必须取统一部署配置公开值, 与其余字段同一次原子填入;
          // 取不到即明确报错, 不得静默留空冒充正常初值, 迟到响应不得覆盖用户已编辑值
          try {
            const d = await getDeploymentDefaults()
            if (cancelled) return
            const draft = emptyCalcConfigDraft(d.calculation_defaults.time_limit_seconds)
            applyDraft(draft)
            setYamlText(calcConfigToYaml(draft))
            setRevision(null)
            setFieldErrors({})
            setInlineJsonErrors({})
            setYamlError(null)
            setNotice(null)
          } catch (depErr) {
            if (!cancelled) setError(errorMessage(depErr))
          }
        } else {
          setError(errorMessage(err))
        }
      } finally {
        if (!cancelled) setLoading(false)
      }
    }
    void load()
    getStageCatalog()
      .then((cat) => {
        if (!cancelled) {
          setStageCatalog(cat)
          setCatalogError(null)
        }
      })
      .catch((catErr) => {
        if (!cancelled) setCatalogError(errorMessage(catErr))
      })
    return () => {
      cancelled = true
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [pid])

  /** 组装提交体: 返回 body 或字段错误表（13 字段 CalculationConfig 契约）。 */
  function buildBodyFromDraft(
    draft: CalcConfigFormDraft,
    extraRaw?: Record<string, unknown>,
  ): { body: CalculationConfigBody | null; errors: Record<string, string> } {
    const errors: Record<string, string> = {}
    if (!draft.mode.trim()) errors.mode = t('ies.config.required')
    const generatorVal = draft.generator.trim() || null
    const solverVal = draft.solver.trim() || null
    const algorithmVal = draft.algorithm.trim() || null
    if (algorithmVal) {
      if (generatorVal) errors.generator = t('ies.config.mode_conflict')
      if (solverVal) errors.solver = t('ies.config.mode_conflict')
    } else {
      if (!generatorVal) errors.generator = t('ies.config.required')
      if (!solverVal) errors.solver = t('ies.config.required')
    }
    if (!draft.precision.trim()) errors.precision = t('ies.config.required')
    const limit = Number(draft.timeLimit)
    if (!draft.timeLimit.trim() || !Number.isInteger(limit) || limit <= 0) {
      errors.time_limit_seconds = t('ies.config.time_limit_invalid')
    }
    let seedValue: number | null = null
    if (draft.seed.trim()) {
      const s = Number(draft.seed)
      if (!Number.isInteger(s)) {
        errors.seed = t('ies.config.time_limit_invalid')
      } else {
        seedValue = s
      }
    }
    if (!Array.isArray(draft.outputs) || draft.outputs.length === 0) {
      errors.outputs = t('ies.config.outputs_required')
    }
    if (Object.keys(errors).length > 0) return { body: null, errors }
    const base: Record<string, unknown> = {
      ...(extraRaw ?? {}),
      schema: typeof extraRaw?.schema === 'string' && extraRaw.schema.trim() ? extraRaw.schema : 'ies.calculation-config',
      schema_version:
        typeof extraRaw?.schema_version === 'string' && extraRaw.schema_version.trim()
          ? extraRaw.schema_version
          : '1.0.0',
      mode: draft.mode.trim(),
      predictions: draft.predictions,
      generator: generatorVal,
      solver: solverVal,
      algorithm: algorithmVal,
      evaluators: draft.evaluators,
      precision: draft.precision.trim(),
      time_limit_seconds: limit,
      options: draft.options,
      seed: seedValue,
      outputs: draft.outputs,
    }
    return {
      body: base as unknown as CalculationConfigBody,
      errors,
    }
  }

  function switchView(target: 'form' | 'document', focusYaml = false) {
    if (target === view || saving) return
    if (target === 'document') {
      const inlineErrs = Object.values(inlineJsonErrors)
      if (inlineErrs.length > 0) {
        setNotice({
          kind: 'error',
          text: zh
            ? `请先修正行内 JSON 参数错误后再切换视图：${inlineErrs[0]}`
            : `Fix inline JSON parameter errors before switching views: ${inlineErrs[0]}`,
        })
        return
      }
      setYamlText(calcConfigToYaml(currentDraft()))
      setYamlError(null)
      setNotice(null)
      if (focusYaml) focusYamlRef.current = true
      setView('document')
      return
    }
    const parsed = calcConfigFromYaml(yamlText)
    if (!parsed.ok) {
      setYamlError(formatYamlParseError(parsed.errorKind, parsed.detail))
      return
    }
    if (parsed.unknownKeys.length > 0) {
      setYamlError(pt('ies.config.yaml_unknown_keys', { keys: parsed.unknownKeys.join(', ') }))
      return
    }
    applyDraft(parsed.draft)
    setFieldErrors({})
    setInlineJsonErrors({})
    setYamlError(null)
    setNotice(null)
    setView('form')
  }

  function toggleOutput(key: string, checked: boolean) {
    setOutputs((prev) => {
      if (checked) return prev.includes(key) ? prev : [...prev, key]
      return prev.filter((item) => item !== key)
    })
  }

  async function handleSave() {
    if (pid === undefined) return
    let body: CalculationConfigBody | null = null
    if (view === 'document') {
      const parsed = calcConfigFromYaml(yamlText)
      if (!parsed.ok) {
        const msg = formatYamlParseError(parsed.errorKind, parsed.detail)
        setYamlError(msg)
        setNotice({ kind: 'error', text: msg })
        return
      }
      const built = buildBodyFromDraft(parsed.draft, parsed.raw)
      if (!built.body) {
        const firstEntry = Object.entries(built.errors)[0]
        const msg = firstEntry ? `${firstEntry[0]}: ${firstEntry[1]}` : pt('ies.config.yaml_invalid')
        setYamlError(msg)
        setNotice({ kind: 'error', text: msg })
        return
      }
      setYamlError(null)
      body = built.body
    } else {
      const built = buildBodyFromDraft(currentDraft())
      setFieldErrors(built.errors)
      const inlineErrs = Object.values(inlineJsonErrors)
      if (inlineErrs.length > 0) {
        setNotice({
          kind: 'error',
          text: zh
            ? `请先修正行内 JSON 参数错误后再保存：${inlineErrs[0]}`
            : `Fix inline JSON parameter errors before saving: ${inlineErrs[0]}`,
        })
        return
      }
      if (!built.body) return
      body = built.body
    }

    setSaving(true)
    setNotice(null)
    try {
      const saved = await saveCalcConfig(pid, { calculation_config: body })
      applyBody(saved.calculation_config, saved.revision)
      setNotice({ kind: 'success', text: pt('ies.config.saved_ok', { revision: saved.revision }) })
    } catch (err) {
      // 后端按已选生成器公开 descriptor 返回字段定位。保留整份编辑态，
      // 表单视图在总览与字段旁同时展示，YAML 视图保留原文并显示错误。
      const msg = errorMessage(err)
      if (view === 'document') {
        setYamlError(msg)
      } else if (err instanceof ApiError && err.status === 422 && err.location?.field) {
        const field = err.location.field.split('.')[0].split('[')[0].split('/')[0]
        if (['generator', 'solver', 'algorithm', 'evaluators', 'mode', 'precision', 'outputs', 'options', 'predictions', 'seed', 'time_limit_seconds'].includes(field)) {
          setFieldErrors({ [field]: msg })
        }
      }
      setNotice({ kind: 'error', text: msg })
    } finally {
      setSaving(false)
    }
  }

  if (pid === undefined) {
    return <EmptyState icon="info" title={pt('ies.config.no_project')} />
  }

  if (loading) {
    return (
      <div className="ies-page-placeholder">
        <Spinner size="lg" />
      </div>
    )
  }

  if (error) {
    return (
      <div className="ies-page-placeholder">
        <Alert variant="error" title={t('ies.common.load_failed', { reason: error })} />
      </div>
    )
  }

  const customOutputs = outputs.filter((o) => !STANDARD_OUTPUTS.some((s) => s.value === o))
  const hasCustomPrecision = precision !== '' && !STANDARD_PRECISIONS.has(precision)

  return (
    <div className="ies-stack ies-reading-band">
      <div className="ies-page-header">
        <div>
          <h2 className="ies-page-title">{t('ies.config.title')}</h2>
          <p className="ies-page-subtitle">
            {revision === null ? t('ies.config.unsaved') : `${t('ies.config.revision')}: v${revision}`}
          </p>
        </div>
        <div className="ies-flex">
          <Button onClick={() => void handleSave()} loading={saving}>
            {t('ies.config.save')}
          </Button>
        </div>
      </div>

      <div className="ies-flex ies-flex--between ies-flex--wrap">
        <div className="ies-segmented" role="group" aria-label={pt('ies.config.view_label')}>
          <button
            id="calc-view-form"
            type="button"
            className={`ies-segmented__btn${view === 'form' ? ' is-active' : ''}`}
            aria-pressed={view === 'form'}
            disabled={saving}
            onClick={() => switchView('form')}
          >
            {pt('ies.config.form_tab')}
          </button>
          <button
            id="calc-view-yaml"
            type="button"
            className={`ies-segmented__btn${view === 'document' ? ' is-active' : ''}`}
            aria-pressed={view === 'document'}
            disabled={saving}
            onClick={() => switchView('document')}
          >
            {pt('ies.config.document_tab')}
          </button>
        </div>
      </div>

      {notice ? (
        <Alert variant={notice.kind === 'success' ? 'success' : 'error'}>{notice.text}</Alert>
      ) : null}
      {view === 'document' && yamlError && (!notice || notice.text !== yamlError) ? (
        <Alert variant="error">{yamlError}</Alert>
      ) : null}
      <PlatformSemanticsAlert error={semanticsError} />

      <fieldset disabled={saving} className="ies-fieldset-reset">
        {view === 'document' ? (
          <Card title={pt('ies.config.document_tab')}>
            <FormField
              label={pt('ies.config.document_label')}
              htmlFor="calc-yaml"
              hint={pt('ies.config.document_hint')}
              error={yamlError ?? undefined}
            >
              <Textarea
                id="calc-yaml"
                className="ies-code-textarea"
                value={yamlText}
                spellCheck={false}
                onChange={(e) => {
                  setYamlText(e.target.value)
                  if (yamlError) setYamlError(null)
                }}
                rows={22}
                invalid={!!yamlError}
              />
            </FormField>
          </Card>
        ) : (
          <div className="ies-stack">
            <Card title={zh ? '基础计算参数' : 'Core calculation parameters'}>
              <div className="ies-form-grid">
                <FormField
                  label={t('ies.config.mode')}
                  htmlFor="calc-mode"
                  required
                  error={fieldErrors.mode}
                  semantics={domainSemantics(platformSemantics, 'calculation_config', 'mode')}
                >
                  <Input
                    id="calc-mode"
                    value={mode}
                    onChange={(e) => setMode(e.target.value)}
                    placeholder="planning"
                    invalid={!!fieldErrors.mode}
                  />
                </FormField>
                <FormField
                  label={t('ies.config.precision')}
                  htmlFor="calc-precision"
                  required
                  error={fieldErrors.precision}
                  semantics={domainSemantics(platformSemantics, 'calculation_config', 'precision')}
                  activeOption={precision}
                >
                  <Select
                    id="calc-precision"
                    value={precision}
                    onChange={(e) => setPrecision(e.target.value)}
                    invalid={!!fieldErrors.precision}
                  >
                    <option value="">—</option>
                    <option value="low">{zh ? '低（low）' : 'Low'}</option>
                    <option value="medium">{zh ? '中（medium）' : 'Medium'}</option>
                    <option value="high">{zh ? '高（high）' : 'High'}</option>
                    {hasCustomPrecision ? <option value={precision}>{precision}</option> : null}
                  </Select>
                </FormField>
                <FormField
                  label={t('ies.config.time_limit')}
                  htmlFor="calc-time-limit"
                  required
                  error={fieldErrors.time_limit_seconds}
                  semantics={domainSemantics(platformSemantics, 'calculation_config', 'time_limit_seconds')}
                >
                  <Input
                    id="calc-time-limit"
                    value={timeLimit}
                    onChange={(e) => setTimeLimit(e.target.value)}
                    inputMode="numeric"
                    invalid={!!fieldErrors.time_limit_seconds}
                  />
                </FormField>
                <FormField
                  label={t('ies.config.seed_optional')}
                  htmlFor="calc-seed"
                  error={fieldErrors.seed}
                  semantics={domainSemantics(platformSemantics, 'calculation_config', 'seed')}
                >
                  <Input
                    id="calc-seed"
                    value={seed}
                    onChange={(e) => setSeed(e.target.value)}
                    inputMode="numeric"
                    invalid={!!fieldErrors.seed}
                  />
                </FormField>
              </div>
              <div className="ies-mt-3">
                <FormField
                  label={pt('ies.config.outputs_label')}
                  required
                  error={fieldErrors.outputs}
                  hint={pt('ies.config.outputs_hint')}
                  semantics={domainSemantics(platformSemantics, 'calculation_config', 'outputs')}
                >
                  <div className="ies-flex ies-flex--wrap" style={{ gap: 'var(--ies-space-4)' }}>
                    {STANDARD_OUTPUTS.map((item) => (
                      <Checkbox
                        key={item.value}
                        id={`calc-output-${item.value}`}
                        checked={outputs.includes(item.value)}
                        onChange={(e) => toggleOutput(item.value, e.target.checked)}
                        label={zh ? item.zh : item.en}
                      />
                    ))}
                    {customOutputs.map((val) => (
                      <Checkbox
                        key={val}
                        id={`calc-output-${val}`}
                        checked
                        onChange={(e) => toggleOutput(val, e.target.checked)}
                        label={val}
                      />
                    ))}
                  </div>
                </FormField>
              </div>
            </Card>

            <Card title={pt('ies.config_eco.title')}>
              {catalogError ? (
                <div className="ies-stack--sm">
                  <Alert variant="warning" title={pt('ies.config_eco.load_failed', { reason: catalogError })} />
                  <div>
                    <Button variant="secondary" size="sm" onClick={() => switchView('document', true)}>
                      {pt('ies.config.document_tab')}
                    </Button>
                  </div>
                </div>
              ) : null}
              {stageCatalog ? (
                <StageCatalogPanel
                  catalog={stageCatalog}
                  platformSemantics={platformSemantics}
                  fieldErrors={fieldErrors}
                  generator={generator}
                  solver={solver}
                  algorithm={algorithm}
                  predictions={predictions}
                  evaluators={evaluators}
                  options={options}
                  selectedPredictor={selectedPredictor}
                  predictorInstance={predictorInstance}
                  predictorInterface={predictorInterface}
                  selectedEvaluator={selectedEvaluator}
                  onSelectGenerator={(ref) => {
                    setGenerator(ref)
                    if (ref) setAlgorithm('')
                  }}
                  onSelectSolver={(ref) => {
                    setSolver(ref)
                    if (ref) setAlgorithm('')
                  }}
                  onSelectAlgorithm={(ref) => {
                    setAlgorithm(ref)
                    if (ref) {
                      setGenerator('')
                      setSolver('')
                    }
                  }}
                  onChangePredictor={setSelectedPredictor}
                  onChangePredictorInstance={setPredictorInstance}
                  onChangePredictorInterface={setPredictorInterface}
                  onChangePredictions={setPredictions}
                  onSelectEvaluator={setSelectedEvaluator}
                  onChangeEvaluators={setEvaluators}
                  onChangeOptions={setOptions}
                  onInlineJsonError={handleInlineJsonError}
                  onOpenYaml={() => switchView('document', true)}
                />
              ) : null}
            </Card>
          </div>
        )}
      </fieldset>
    </div>
  )
}

function isPlainObject(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === 'object' && !Array.isArray(value)
}

function getRawPropertySchema(schema: Record<string, unknown> | null, name: string): Record<string, unknown> | null {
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

function SlotSchemaFields({
  idPrefix,
  schema,
  values,
  onChangeField,
  onInlineJsonError,
  onOpenYaml,
}: {
  idPrefix: string
  schema: Record<string, unknown> | null
  values: Record<string, unknown>
  onChangeField: (spec: SchemaFieldSpec | StructuredSchemaFieldSpec, nextVal: unknown) => void
  onInlineJsonError: (fieldKey: string, error: string | null) => void
  onOpenYaml: () => void
}) {
  const { locale } = useI18n()
  const fields = extractSchemaFields(schema)
  if (fields.length === 0) return null
  const isCompactSingle = fields.length <= 2 && fields.every((f) => f.type !== 'json')
  return (
    <div className={isCompactSingle ? 'ies-form-grid--bounded' : 'ies-form-grid'}>
      {fields.map((spec) => {
        if (spec.type === 'json') {
          return (
            <InlineJsonSchemaField
              key={spec.name}
              idPrefix={idPrefix}
              spec={spec}
              rawPropSchema={getRawPropertySchema(schema, spec.name)}
              value={values[spec.name]}
              onChangeField={onChangeField}
              onInlineError={onInlineJsonError}
              onOpenYaml={onOpenYaml}
            />
          )
        }
        const current = values[spec.name]
        const inputId = `${idPrefix}-${spec.name}`
        const title = engineeringText(spec.engineeringSemantics?.label, locale) ?? spec.title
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
              inputMode={spec.type === 'number' || spec.type === 'integer' ? 'decimal' : undefined}
              onChange={(e) => onChangeField(spec, coerceSchemaFieldValue(spec, e.target.value))}
            />
          </FormField>
        )
      })}
    </div>
  )
}

function StageCatalogPanel(props: {
  catalog: StageCatalogDto
  platformSemantics: ReturnType<typeof usePlatformSemantics>['domains']
  fieldErrors: Record<string, string>
  generator: string
  solver: string
  algorithm: string
  predictions: CalculationConfigBody['predictions']
  evaluators: CalculationConfigBody['evaluators']
  options: Record<string, unknown>
  selectedPredictor: string
  predictorInstance: string
  predictorInterface: string
  selectedEvaluator: string
  onSelectGenerator: (ref: string) => void
  onSelectSolver: (ref: string) => void
  onSelectAlgorithm: (ref: string) => void
  onChangePredictor: (ref: string) => void
  onChangePredictorInstance: (instance: string) => void
  onChangePredictorInterface: (iface: string) => void
  onChangePredictions: (next: CalculationConfigBody['predictions']) => void
  onSelectEvaluator: (ref: string) => void
  onChangeEvaluators: (next: CalculationConfigBody['evaluators']) => void
  onChangeOptions: (next: Record<string, unknown>) => void
  onInlineJsonError: (fieldKey: string, error: string | null) => void
  onOpenYaml: () => void
}) {
  const { locale } = useI18n()
  const sourceLabel = (src: string) => {
    if (src === 'builtin') return locale === 'zh' ? '内置' : 'Built-in'
    if (src === 'ecosystem') return locale === 'zh' ? '生态插件' : 'Ecosystem'
    if (src === 'local') return locale === 'zh' ? '本地插件' : 'Local'
    return src
  }
  const {
    catalog,
    platformSemantics,
    fieldErrors,
    generator,
    solver,
    algorithm,
    predictions,
    evaluators,
    options,
    selectedPredictor,
    predictorInstance,
    predictorInterface,
    selectedEvaluator,
    onSelectGenerator,
    onSelectSolver,
    onSelectAlgorithm,
    onChangePredictor,
    onChangePredictorInstance,
    onChangePredictorInterface,
    onChangePredictions,
    onSelectEvaluator,
    onChangeEvaluators,
    onChangeOptions,
    onInlineJsonError,
    onOpenYaml,
  } = props

  const parsedOptions: Record<string, Record<string, unknown>> = {}
  for (const [k, v] of Object.entries(options)) {
    if (isPlainObject(v)) parsedOptions[k] = v
  }
  const parsedEvaluators = Array.isArray(evaluators) ? evaluators : []
  const parsedPredictions = (Array.isArray(predictions) ? predictions : []) as PredictionEntry[]

  const updateSlotOption = (
    slot: 'generator' | 'solver' | 'algorithm',
    spec: SchemaFieldSpec | StructuredSchemaFieldSpec,
    nextVal: unknown,
  ) => {
    const nextOptions: Record<string, unknown> = { ...options }
    const slotObj = { ...(parsedOptions[slot] ?? {}) }
    if (nextVal === undefined) delete slotObj[spec.name]
    else slotObj[spec.name] = nextVal
    nextOptions[slot] = slotObj
    onChangeOptions(nextOptions)
  }

  const entryFor = (list: StageCatalogEntryDto[], ref: string) => list.find((e) => e.ref === ref) ?? null
  const activeSlots: Array<{ slot: 'generator' | 'solver' | 'algorithm'; entry: StageCatalogEntryDto }> = []
  const genEntry = generator ? entryFor(catalog.generators, generator) : null
  const solEntry = solver ? entryFor(catalog.solvers, solver) : null
  const algEntry = algorithm ? entryFor(catalog.algorithms, algorithm) : null
  if (genEntry) activeSlots.push({ slot: 'generator', entry: genEntry })
  if (solEntry) activeSlots.push({ slot: 'solver', entry: solEntry })
  if (algEntry) activeSlots.push({ slot: 'algorithm', entry: algEntry })

  const hasCustomGenerator = Boolean(generator && !genEntry)
  const hasCustomSolver = Boolean(solver && !solEntry)
  const hasCustomAlgorithm = Boolean(algorithm && !algEntry)

  const handleAddPredictor = () => {
    const predRef = selectedPredictor || catalog.predictors[0]?.ref || ''
    const next = addPredictionEntry(parsedPredictions, {
      instance: predictorInstance,
      interfaceName: predictorInterface,
      algorithm: predRef,
    })
    if (next === parsedPredictions) return
    onChangePredictions(next as CalculationConfigBody['predictions'])
    onChangePredictorInstance('')
    onChangePredictorInterface('')
  }

  const handleRemovePrediction = (idx: number) => {
    onChangePredictions(parsedPredictions.filter((_, i) => i !== idx) as CalculationConfigBody['predictions'])
  }

  const handleUpdatePredictionParam = (
    idx: number,
    spec: SchemaFieldSpec | StructuredSchemaFieldSpec,
    nextVal: unknown,
  ) => {
    const next = parsedPredictions.map((item, i) => {
      if (i !== idx) return item
      const params = { ...(item.parameters ?? {}) }
      if (nextVal === undefined) delete params[spec.name]
      else params[spec.name] = nextVal
      return { ...item, parameters: params }
    })
    onChangePredictions(next as CalculationConfigBody['predictions'])
  }

  const handleAddEvaluator = () => {
    const evalRef = selectedEvaluator || catalog.evaluators[0]?.ref || ''
    if (!evalRef) return
    if (parsedEvaluators.some((item) => item?.evaluator === evalRef)) return
    onChangeEvaluators([...parsedEvaluators, { evaluator: evalRef, parameters: {} }])
  }

  const handleRemoveEvaluator = (idx: number) => {
    onChangeEvaluators(parsedEvaluators.filter((_, i) => i !== idx))
  }

  const handleUpdateEvaluatorParam = (
    idx: number,
    spec: SchemaFieldSpec | StructuredSchemaFieldSpec,
    nextVal: unknown,
  ) => {
    const next = parsedEvaluators.map((item, i) => {
      if (i !== idx) return item
      const params = { ...(item.parameters ?? {}) }
      if (nextVal === undefined) delete params[spec.name]
      else params[spec.name] = nextVal
      return { ...item, parameters: params }
    })
    onChangeEvaluators(next)
  }

  return (
    <div className="ies-stack--sm">
      <div className="ies-form-grid">
        <FormField
          label={pt('ies.config_eco.pick_generator')}
          htmlFor="calc-catalog-generator"
          required={!algorithm.trim()}
          error={fieldErrors.generator}
          semantics={domainSemantics(platformSemantics, 'calculation_config', 'generator')}
        >
          <Select
            id="calc-catalog-generator"
            value={generator}
            onChange={(e) => onSelectGenerator(e.target.value)}
            invalid={!!fieldErrors.generator}
          >
            <option value="">—</option>
            {catalog.generators.map((g) => (
              <option key={g.ref} value={g.ref}>
                {g.ref}
              </option>
            ))}
            {hasCustomGenerator ? <option value={generator}>{generator}</option> : null}
          </Select>
        </FormField>
        <FormField
          label={pt('ies.config_eco.pick_solver')}
          htmlFor="calc-catalog-solver"
          required={!algorithm.trim()}
          error={fieldErrors.solver}
          semantics={domainSemantics(platformSemantics, 'calculation_config', 'solver')}
        >
          <Select
            id="calc-catalog-solver"
            value={solver}
            onChange={(e) => onSelectSolver(e.target.value)}
            invalid={!!fieldErrors.solver}
          >
            <option value="">—</option>
            {catalog.solvers.map((s) => (
              <option key={s.ref} value={s.ref}>
                {s.ref}
              </option>
            ))}
            {hasCustomSolver ? <option value={solver}>{solver}</option> : null}
          </Select>
        </FormField>
        <FormField
          label={pt('ies.config_eco.pick_algorithm')}
          htmlFor="calc-catalog-algorithm"
          error={fieldErrors.algorithm}
          semantics={domainSemantics(platformSemantics, 'calculation_config', 'algorithm')}
        >
          <Select
            id="calc-catalog-algorithm"
            value={algorithm}
            onChange={(e) => onSelectAlgorithm(e.target.value)}
            invalid={!!fieldErrors.algorithm}
          >
            <option value="">—</option>
            {catalog.algorithms.map((a) => (
              <option key={a.ref} value={a.ref}>
                {a.ref}
              </option>
            ))}
            {hasCustomAlgorithm ? <option value={algorithm}>{algorithm}</option> : null}
          </Select>
        </FormField>
      </div>

      {activeSlots.map(({ slot, entry }) => {
        if (extractSchemaFields(entry.parameters_schema).length === 0) return null
        return (
          <div key={slot} className="ies-subblock--tight">
            <h3 className="ies-section-subtitle">
              {pt('ies.config_eco.slot_params', { slot, ref: entry.ref })}
            </h3>
            <SlotSchemaFields
              idPrefix={`calc-slot-${slot}`}
              schema={entry.parameters_schema}
              values={parsedOptions[slot] ?? {}}
              onChangeField={(spec, val) => updateSlotOption(slot, spec, val)}
              onInlineJsonError={onInlineJsonError}
              onOpenYaml={onOpenYaml}
            />
          </div>
        )
      })}
      {fieldErrors.options ? (
        <Alert variant="error">{fieldErrors.options}</Alert>
      ) : null}

      {catalog.predictors.length > 0 ? (
        <div className="ies-subblock--tight">
          <div className="ies-form-row--end">
            <FormField
              label={pt('ies.config_eco.pick_predictor')}
              htmlFor="calc-catalog-predictor"
              semantics={domainSemantics(platformSemantics, 'calculation_config', 'predictions')}
            >
              <Select
                id="calc-catalog-predictor"
                value={selectedPredictor || catalog.predictors[0]?.ref || ''}
                onChange={(e) => onChangePredictor(e.target.value)}
              >
                {catalog.predictors.map((p) => (
                  <option key={p.ref} value={p.ref}>
                    {p.ref}
                  </option>
                ))}
              </Select>
            </FormField>
            <FormField label={pt('ies.config_eco.predictor_instance')} htmlFor="calc-catalog-predictor-instance">
              <Input
                id="calc-catalog-predictor-instance"
                value={predictorInstance}
                onChange={(e) => onChangePredictorInstance(e.target.value)}
                placeholder="pv1"
              />
            </FormField>
            <FormField label={pt('ies.config_eco.predictor_interface')} htmlFor="calc-catalog-predictor-interface">
              <Input
                id="calc-catalog-predictor-interface"
                value={predictorInterface}
                onChange={(e) => onChangePredictorInterface(e.target.value)}
                placeholder="power_out"
              />
            </FormField>
            <Button size="md" variant="secondary" onClick={handleAddPredictor}>
              {pt('ies.config_eco.add_predictor')}
            </Button>
          </div>
          {fieldErrors.predictions ? (
            <div className="ies-mt-2">
              <Alert variant="error">{fieldErrors.predictions}</Alert>
            </div>
          ) : null}
          {parsedPredictions.length > 0 ? (
            <div className="ies-mt-3">
              <h3 className="ies-section-subtitle">
                {pt('ies.config_eco.predictions_list', { count: parsedPredictions.length })}
              </h3>
              {parsedPredictions.map((predRow, idx) => {
                const ref = predRow?.algorithm ?? ''
                const predSpec = ref ? entryFor(catalog.predictors, ref) : null
                const targetLabel = predRow?.target
                  ? `${predRow.target.instance}.${predRow.target.interface}`
                  : `#${idx + 1}`
                return (
                  <div key={`${targetLabel}-${idx}`} className="ies-item-divider">
                    <div className="ies-flex ies-flex--between ies-flex--wrap">
                      <div className="ies-flex">
                        <strong className="ies-mono">{targetLabel}</strong>
                        <Badge size="sm" variant="neutral" label={ref} />
                      </div>
                      <Button size="sm" variant="danger-outline" onClick={() => handleRemovePrediction(idx)}>
                        {pt('ies.config_eco.remove')}
                      </Button>
                    </div>
                    {predSpec ? (
                      <div className="ies-mt-2">
                        <SlotSchemaFields
                          idPrefix={`calc-pred-${idx}`}
                          schema={predSpec.parameters_schema}
                          values={predRow.parameters ?? {}}
                          onChangeField={(spec, val) => handleUpdatePredictionParam(idx, spec, val)}
                          onInlineJsonError={onInlineJsonError}
                          onOpenYaml={onOpenYaml}
                        />
                      </div>
                    ) : null}
                  </div>
                )
              })}
            </div>
          ) : null}
        </div>
      ) : null}

      {catalog.evaluators.length > 0 ? (
        <div className="ies-subblock--tight">
          <div className="ies-form-row--end">
            <FormField
              label={pt('ies.config_eco.pick_evaluator')}
              htmlFor="calc-catalog-evaluator"
              semantics={domainSemantics(platformSemantics, 'calculation_config', 'evaluators')}
            >
              <Select
                id="calc-catalog-evaluator"
                value={selectedEvaluator || catalog.evaluators[0]?.ref || ''}
                onChange={(e) => onSelectEvaluator(e.target.value)}
              >
                {catalog.evaluators.map((ev) => (
                  <option key={ev.ref} value={ev.ref}>
                    {ev.ref}
                  </option>
                ))}
              </Select>
            </FormField>
            <Button size="md" variant="secondary" onClick={handleAddEvaluator}>
              {pt('ies.config_eco.add_evaluator')}
            </Button>
          </div>
          {fieldErrors.evaluators ? (
            <div className="ies-mt-2">
              <Alert variant="error">{fieldErrors.evaluators}</Alert>
            </div>
          ) : null}
          {parsedEvaluators.length > 0 ? (
            <div className="ies-mt-3">
              <h3 className="ies-section-subtitle">
                {pt('ies.config_eco.evaluators_list', { count: parsedEvaluators.length })}
              </h3>
              {parsedEvaluators.map((evRow, idx) => {
                const ref = evRow?.evaluator ?? ''
                const evSpec = ref ? entryFor(catalog.evaluators, ref) : null
                return (
                  <div key={`${ref}-${idx}`} className="ies-item-divider">
                    <div className="ies-flex ies-flex--between ies-flex--wrap">
                      <div className="ies-flex">
                        <strong className="ies-mono">{ref}</strong>
                        {evSpec ? <Badge size="sm" variant="neutral" label={sourceLabel(evSpec.source)} /> : null}
                      </div>
                      <Button size="sm" variant="danger-outline" onClick={() => handleRemoveEvaluator(idx)}>
                        {pt('ies.config_eco.remove')}
                      </Button>
                    </div>
                    {evSpec ? (
                      <div className="ies-mt-2">
                        <SlotSchemaFields
                          idPrefix={`calc-eval-${idx}`}
                          schema={evSpec.parameters_schema}
                          values={evRow.parameters ?? {}}
                          onChangeField={(spec, val) => handleUpdateEvaluatorParam(idx, spec, val)}
                          onInlineJsonError={onInlineJsonError}
                          onOpenYaml={onOpenYaml}
                        />
                      </div>
                    ) : null}
                  </div>
                )
              })}
            </div>
          ) : null}
        </div>
      ) : null}
    </div>
  )
}
