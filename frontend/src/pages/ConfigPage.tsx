/**
 * 计算配置页(0.12-A1 起 CalculationConfig revision 编辑器)。
 *
 * - 读取:GET /config → 最新 revision 全文填表; 404 即空白表单(时间限制取
 *   GET /deployment/defaults 公开初值并同一次原子填入, 其余字段留空不预填;
 *   初值加载失败即明确报错);
 * - 保存:PUT {calculation_config, expected_revision}(自有链乐观锁, 首次为 null);
 *   成功提示 revision; 409 保留表单仅提示冲突, 由用户主动重载; 422 展示错误信息;
 * - predictions/evaluators/options/outputs 为 JSON 文本域, 本地解析失败即
 *   阻断保存; 空 seed 按契约以 null 提交, 空 evaluators/predictions 为 [],
 *   空 options 为 {}。
 *
 * 挂载方式:路由 /projects/:id/config 由 useParams 取项目 id;
 * 也可由工作台以 <ConfigPage projectId={id} /> 方式嵌入。
 */

import { useCallback, useEffect, useRef, useState } from 'react'
import { useParams } from 'react-router-dom'

import {
  addPredictionEntry,
  coerceSchemaFieldValue,
  extractSchemaFields,
  getCalcConfig,
  getDeploymentDefaults,
  getStageCatalog,
  saveCalcConfig,
} from '../features/config'
import type { PredictionEntry, SchemaFieldSpec, StageCatalogDto, StageCatalogEntryDto, StructuredSchemaFieldSpec } from '../features/config'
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

/**
 * 空白新建表单: 除时间限制取统一部署配置公开初值外全部留空, 不冒充已填写
 * (mode/generator/solver/precision 等均须用户明确选择; schema/schema_version
 * 为协议常量, 由提交时固定填入, 不在表单呈现)。
 */
function emptyFormState(): {
  mode: string
  generator: string
  solver: string
  algorithm: string
  evaluatorsText: string
  precision: '' | 'low' | 'medium' | 'high'
  timeLimit: string
  seed: string
  outputsText: string
  predictionsText: string
  optionsText: string
} {
  return {
    mode: '',
    generator: '',
    solver: '',
    algorithm: '',
    evaluatorsText: '',
    precision: '',
    timeLimit: '',
    seed: '',
    outputsText: '',
    predictionsText: '',
    optionsText: '',
  }
}

/** 解析 JSON 文本域: 空字符串按缺省处理, 解析失败返回错误信息。 */
function parseJsonField(text: string, emptyValue: unknown): { value: unknown; error: string | null } {
  const trimmed = text.trim()
  if (!trimmed) return { value: emptyValue, error: null }
  try {
    return { value: JSON.parse(trimmed) as unknown, error: null }
  } catch {
    return { value: null, error: pt('ies.config.invalid_json') }
  }
}

function pretty(value: unknown): string {
  if (value === null || value === undefined) return ''
  if (Array.isArray(value) && value.length === 0) return ''
  if (typeof value === 'object' && Object.keys(value as Record<string, unknown>).length === 0) return ''
  return JSON.stringify(value, null, 2)
}

export default function ConfigPage(props: ConfigPageProps) {
  const { t, locale } = useI18n()
  const { domains: platformSemantics, error: semanticsError } = usePlatformSemantics()
  const { id } = useParams()
  const pid = props.projectId ?? (id === undefined ? undefined : Number(id))

  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [revision, setRevision] = useState<number | null>(null)
  const [mode, setMode] = useState('')
  const [generator, setGenerator] = useState('')
  const [solver, setSolver] = useState('')
  const [algorithm, setAlgorithm] = useState('')
  const [evaluatorsText, setEvaluatorsText] = useState('')
  const [precision, setPrecision] = useState<'' | 'low' | 'medium' | 'high'>('')
  const [timeLimit, setTimeLimit] = useState('')
  const [seed, setSeed] = useState('')
  const [outputsText, setOutputsText] = useState('')
  const [predictionsText, setPredictionsText] = useState('')
  const [optionsText, setOptionsText] = useState('')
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

  function applyBody(body: CalculationConfigBody, rev: number | null) {
    setMode(body.mode ?? '')
    setGenerator(body.generator ?? '')
    setSolver(body.solver ?? '')
    setAlgorithm(body.algorithm ?? '')
    setEvaluatorsText(pretty(body.evaluators))
    setPrecision(body.precision === 'low' || body.precision === 'medium' || body.precision === 'high' ? body.precision : '')
    setTimeLimit(Number.isFinite(body.time_limit_seconds) ? String(body.time_limit_seconds) : '')
    setSeed(typeof body.seed === 'number' ? String(body.seed) : '')
    setOutputsText(pretty(body.outputs))
    setPredictionsText(pretty(body.predictions))
    setOptionsText(pretty(body.options))
    setRevision(rev)
    setFieldErrors({})
    setInlineJsonErrors({})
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
            const e = emptyFormState()
            setMode(e.mode)
            setGenerator(e.generator)
            setSolver(e.solver)
            setAlgorithm(e.algorithm)
            setEvaluatorsText(e.evaluatorsText)
            setPrecision(e.precision)
            setTimeLimit(String(d.calculation_defaults.time_limit_seconds))
            setSeed(e.seed)
            setOutputsText(e.outputsText)
            setPredictionsText(e.predictionsText)
            setOptionsText(e.optionsText)
            setRevision(null)
            setFieldErrors({})
            setInlineJsonErrors({})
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

  /** 组装提交体: 返回 body 或字段错误表(13 字段 CalculationConfig 契约)。 */
  function buildBody(): { body: CalculationConfigBody | null; errors: Record<string, string> } {
    const errors: Record<string, string> = {}
    if (!mode.trim()) errors.mode = t('ies.config.required')
    const generatorVal = generator.trim() || null
    const solverVal = solver.trim() || null
    const algorithmVal = algorithm.trim() || null
    if (algorithmVal) {
      if (generatorVal) errors.generator = t('ies.config.mode_conflict')
      if (solverVal) errors.solver = t('ies.config.mode_conflict')
    } else {
      if (!generatorVal) errors.generator = t('ies.config.required')
      if (!solverVal) errors.solver = t('ies.config.required')
    }
    if (!precision) errors.precision = t('ies.config.required')
    const limit = Number(timeLimit)
    if (!timeLimit.trim() || !Number.isInteger(limit) || limit <= 0) {
      errors.time_limit_seconds = t('ies.config.time_limit_invalid')
    }
    let seedValue: number | null = null
    if (seed.trim()) {
      const s = Number(seed)
      if (!Number.isInteger(s)) {
        errors.seed = t('ies.config.time_limit_invalid')
      } else {
        seedValue = s
      }
    }
    const outputs = parseJsonField(outputsText, [])
    if (outputs.error) {
      errors.outputs = outputs.error
    } else if (!Array.isArray(outputs.value) || outputs.value.length === 0) {
      errors.outputs = t('ies.config.outputs_required')
    }
    const predictions = parseJsonField(predictionsText, [])
    if (predictions.error) {
      errors.predictions = predictions.error
    } else if (!Array.isArray(predictions.value)) {
      errors.predictions = t('ies.config.invalid_json_array')
    }
    const evaluators = parseJsonField(evaluatorsText, [])
    if (evaluators.error) {
      errors.evaluators = evaluators.error
    } else if (!Array.isArray(evaluators.value)) {
      errors.evaluators = t('ies.config.invalid_json_array')
    }
    const options = parseJsonField(optionsText, {})
    if (options.error) {
      errors.options = options.error
    } else if (options.value === null || typeof options.value !== 'object' || Array.isArray(options.value)) {
      errors.options = t('ies.config.invalid_json_object')
    }
    if (Object.keys(errors).length > 0) return { body: null, errors }
    return {
      body: {
        schema: 'ies.calculation-config',
        schema_version: '1.0.0',
        mode: mode.trim(),
        predictions: predictions.value as CalculationConfigBody['predictions'],
        generator: generatorVal,
        solver: solverVal,
        algorithm: algorithmVal,
        evaluators: evaluators.value as CalculationConfigBody['evaluators'],
        precision: precision as 'low' | 'medium' | 'high',
        time_limit_seconds: limit,
        options: options.value as Record<string, unknown>,
        seed: seedValue,
        outputs: outputs.value as string[],
      },
      errors,
    }
  }

  async function handleSave() {
    if (pid === undefined) return
    const { body, errors } = buildBody()
    setFieldErrors(errors)
    const inlineErrs = Object.values(inlineJsonErrors)
    if (inlineErrs.length > 0) {
      setNotice({
        kind: 'error',
        text: locale === 'zh'
          ? `请先修正行内 JSON 参数错误后再保存：${inlineErrs[0]}`
          : `Fix inline JSON parameter errors before saving: ${inlineErrs[0]}`,
      })
      return
    }
    if (!body) return
    setSaving(true)
    setNotice(null)
    try {
      const saved = await saveCalcConfig(pid, { calculation_config: body })
      applyBody(saved.calculation_config, saved.revision)
      setNotice({ kind: 'success', text: pt('ies.config.saved_ok', { revision: saved.revision }) })
    } catch (err) {
      // 后端按已选生成器公开 descriptor 返回字段定位。保留整份编辑态，
      // 总览与字段旁同时展示，不把静态不相容留到任务运行后才发现。
      if (err instanceof ApiError && err.status === 422 && err.location?.field) {
        const field = err.location.field.split('.')[0].split('[')[0].split('/')[0]
        if (['generator', 'solver', 'algorithm', 'evaluators', 'mode', 'precision', 'outputs', 'options', 'predictions', 'seed', 'time_limit_seconds'].includes(field)) {
          setFieldErrors({ [field]: errorMessage(err) })
        }
      }
      setNotice({ kind: 'error', text: errorMessage(err) })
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

      {notice ? (
        <Alert variant={notice.kind === 'success' ? 'success' : 'error'}>{notice.text}</Alert>
      ) : null}
      <PlatformSemanticsAlert error={semanticsError} />

      <Card title={locale === 'zh' ? '基础计算参数' : 'Core calculation parameters'}>
        <div className="ies-form-grid">
          <FormField
            label={t('ies.config.mode')}
            htmlFor="calc-mode"
            required
            error={fieldErrors.mode}
            semantics={domainSemantics(platformSemantics, 'calculation_config', 'mode')}
          >
            <Input id="calc-mode" value={mode} onChange={(e) => setMode(e.target.value)} placeholder="planning" invalid={!!fieldErrors.mode} />
          </FormField>
          <FormField
            label={t('ies.config.precision')}
            htmlFor="calc-precision"
            required
            error={fieldErrors.precision}
            semantics={domainSemantics(platformSemantics, 'calculation_config', 'precision')}
            activeOption={precision}
          >
            <Select id="calc-precision" value={precision} onChange={(e) => setPrecision(e.target.value as '' | 'low' | 'medium' | 'high')} invalid={!!fieldErrors.precision}>
              <option value="">—</option>
              <option value="low">{locale === 'zh' ? '低（low）' : 'Low'}</option>
              <option value="medium">{locale === 'zh' ? '中（medium）' : 'Medium'}</option>
              <option value="high">{locale === 'zh' ? '高（high）' : 'High'}</option>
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
            <Input id="calc-seed" value={seed} onChange={(e) => setSeed(e.target.value)} inputMode="numeric" invalid={!!fieldErrors.seed} />
          </FormField>
        </div>
      </Card>

      <Card title={pt('ies.config_eco.title')}>
        {catalogError ? (
          <Alert variant="warning" title={pt('ies.config_eco.load_failed', { reason: catalogError })} />
        ) : null}
        {stageCatalog ? (
          <StageCatalogPanel
            catalog={stageCatalog}
            generator={generator}
            solver={solver}
            algorithm={algorithm}
            predictionsText={predictionsText}
            evaluatorsText={evaluatorsText}
            optionsText={optionsText}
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
            onChangePredictionsText={setPredictionsText}
            onSelectEvaluator={setSelectedEvaluator}
            onChangeEvaluatorsText={setEvaluatorsText}
            onChangeOptionsText={setOptionsText}
            onInlineJsonError={handleInlineJsonError}
          />
        ) : null}
      </Card>

      <Card title={locale === 'zh' ? '插件精确引用与高级 JSON 参数' : 'Exact plugin references & advanced JSON'}>
        <div className="ies-form-grid">
          <FormField
            label={t('ies.config.generator')}
            htmlFor="calc-generator"
            required={!algorithm.trim()}
            error={fieldErrors.generator}
            hint={t('ies.config.hint_refs')}
            semantics={domainSemantics(platformSemantics, 'calculation_config', 'generator')}
          >
            <Input
              id="calc-generator"
              value={generator}
              onChange={(e) => setGenerator(e.target.value)}
              placeholder="ies.generator.highs_milp@1.2.0"
              invalid={!!fieldErrors.generator}
            />
          </FormField>
          <FormField
            label={t('ies.config.solver')}
            htmlFor="calc-solver"
            required={!algorithm.trim()}
            error={fieldErrors.solver}
            hint={t('ies.config.hint_refs')}
            semantics={domainSemantics(platformSemantics, 'calculation_config', 'solver')}
          >
            <Input
              id="calc-solver"
              value={solver}
              onChange={(e) => setSolver(e.target.value)}
              placeholder="ies.solver.highs@1.16.1"
              invalid={!!fieldErrors.solver}
            />
          </FormField>
          <FormField
            label={t('ies.config.algorithm')}
            htmlFor="calc-algorithm"
            error={fieldErrors.algorithm}
            hint={t('ies.config.hint_refs')}
            semantics={domainSemantics(platformSemantics, 'calculation_config', 'algorithm')}
          >
            <Input
              id="calc-algorithm"
              value={algorithm}
              onChange={(e) => setAlgorithm(e.target.value)}
              placeholder="acme.algorithm.capacity_search@1.2.0"
              invalid={!!fieldErrors.algorithm}
            />
          </FormField>
        </div>
        <FormField
          label={t('ies.config.outputs')}
          htmlFor="calc-outputs"
          required
          error={fieldErrors.outputs}
          semantics={domainSemantics(platformSemantics, 'calculation_config', 'outputs')}
        >
          <Textarea id="calc-outputs" className="ies-code-textarea" value={outputsText} onChange={(e) => setOutputsText(e.target.value)} rows={2} invalid={!!fieldErrors.outputs} />
        </FormField>
        <FormField
          label={t('ies.config.predictions')}
          htmlFor="calc-predictions"
          error={fieldErrors.predictions}
          semantics={domainSemantics(platformSemantics, 'calculation_config', 'predictions')}
        >
          <Textarea
            id="calc-predictions"
            className="ies-code-textarea"
            value={predictionsText}
            onChange={(e) => setPredictionsText(e.target.value)}
            rows={3}
            invalid={!!fieldErrors.predictions}
          />
        </FormField>
        <FormField
          label={t('ies.config.evaluators')}
          htmlFor="calc-evaluators"
          error={fieldErrors.evaluators}
          hint={t('ies.config.hint_evaluators')}
          semantics={domainSemantics(platformSemantics, 'calculation_config', 'evaluators')}
        >
          <Textarea
            id="calc-evaluators"
            className="ies-code-textarea"
            value={evaluatorsText}
            onChange={(e) => setEvaluatorsText(e.target.value)}
            rows={evaluatorsText.trim() ? Math.min(8, Math.max(4, evaluatorsText.split('\n').length + 1)) : 3}
            placeholder='[{"evaluator": "ies.evaluator.finance@1.1.0", "parameters": {}}]'
            invalid={!!fieldErrors.evaluators}
          />
        </FormField>
        <FormField
          label={t('ies.config.options')}
          htmlFor="calc-options"
          error={fieldErrors.options}
          hint={t('ies.config.hint_options')}
          semantics={domainSemantics(platformSemantics, 'calculation_config', 'options')}
        >
          <Textarea
            id="calc-options"
            className="ies-code-textarea"
            value={optionsText}
            onChange={(e) => setOptionsText(e.target.value)}
            rows={3}
            placeholder='{"generator": {}, "solver": {}}'
            invalid={!!fieldErrors.options}
          />
        </FormField>
      </Card>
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
  jsonFieldId,
  spec,
  rawPropSchema,
  value,
  onChangeField,
  onInlineError,
}: {
  idPrefix: string
  jsonFieldId: string
  spec: StructuredSchemaFieldSpec
  rawPropSchema: Record<string, unknown> | null
  value: unknown
  onChangeField: (spec: StructuredSchemaFieldSpec, nextVal: unknown) => void
  onInlineError: (fieldKey: string, error: string | null) => void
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
          href={`#${jsonFieldId}`}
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
                ? '编辑内容实时同步至下方完整 JSON；清空可恢复默认。'
                : 'Changes sync live to full JSON below; clear to restore default.'}
            </span>
            <a
              href={`#${jsonFieldId}`}
              className="ies-inline-link"
              onClick={(e) => {
                e.preventDefault()
                const target = document.getElementById(jsonFieldId)
                if (target) {
                  target.scrollIntoView({ behavior: 'smooth', block: 'center' })
                  target.focus()
                }
              }}
            >
              {locale === 'zh' ? '定位到下方完整 JSON' : 'Jump to full JSON'}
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
  jsonFieldId,
  schema,
  values,
  onChangeField,
  onInlineJsonError,
}: {
  idPrefix: string
  jsonFieldId: string
  schema: Record<string, unknown> | null
  values: Record<string, unknown>
  onChangeField: (spec: SchemaFieldSpec | StructuredSchemaFieldSpec, nextVal: unknown) => void
  onInlineJsonError: (fieldKey: string, error: string | null) => void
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
              jsonFieldId={jsonFieldId}
              spec={spec}
              rawPropSchema={getRawPropertySchema(schema, spec.name)}
              value={values[spec.name]}
              onChangeField={onChangeField}
              onInlineError={onInlineJsonError}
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
  generator: string
  solver: string
  algorithm: string
  predictionsText: string
  evaluatorsText: string
  optionsText: string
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
  onChangePredictionsText: (next: string) => void
  onSelectEvaluator: (ref: string) => void
  onChangeEvaluatorsText: (next: string) => void
  onChangeOptionsText: (next: string) => void
  onInlineJsonError: (fieldKey: string, error: string | null) => void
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
    generator,
    solver,
    algorithm,
    predictionsText,
    evaluatorsText,
    optionsText,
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
    onChangePredictionsText,
    onSelectEvaluator,
    onChangeEvaluatorsText,
    onChangeOptionsText,
    onInlineJsonError,
  } = props

  const parsedOptions = (() => {
    const p = parseJsonField(optionsText, {})
    return p.value && typeof p.value === 'object' && !Array.isArray(p.value)
      ? (p.value as Record<string, Record<string, unknown>>)
      : {}
  })()

  const parsedEvaluators = (() => {
    const p = parseJsonField(evaluatorsText, [])
    return Array.isArray(p.value)
      ? (p.value as Array<{ evaluator?: string; parameters?: Record<string, unknown> }>)
      : []
  })()

  const parsedPredictions = (() => {
    const p = parseJsonField(predictionsText, [])
    return Array.isArray(p.value)
      ? (p.value as PredictionEntry[])
      : []
  })()

  const updateSlotOption = (slot: 'generator' | 'solver' | 'algorithm', spec: SchemaFieldSpec | StructuredSchemaFieldSpec, nextVal: unknown) => {
    const nextOptions: Record<string, Record<string, unknown>> = { ...parsedOptions }
    const slotObj = { ...(nextOptions[slot] ?? {}) }
    if (nextVal === undefined) delete slotObj[spec.name]
    else slotObj[spec.name] = nextVal
    nextOptions[slot] = slotObj
    onChangeOptionsText(JSON.stringify(nextOptions, null, 2))
  }

  const entryFor = (list: StageCatalogEntryDto[], ref: string) => list.find((e) => e.ref === ref) ?? null
  const activeSlots: Array<{ slot: 'generator' | 'solver' | 'algorithm'; entry: StageCatalogEntryDto }> = []
  const genEntry = generator ? entryFor(catalog.generators, generator) : null
  const solEntry = solver ? entryFor(catalog.solvers, solver) : null
  const algEntry = algorithm ? entryFor(catalog.algorithms, algorithm) : null
  if (genEntry) activeSlots.push({ slot: 'generator', entry: genEntry })
  if (solEntry) activeSlots.push({ slot: 'solver', entry: solEntry })
  if (algEntry) activeSlots.push({ slot: 'algorithm', entry: algEntry })

  const handleAddPredictor = () => {
    const predRef = selectedPredictor || catalog.predictors[0]?.ref || ''
    const next = addPredictionEntry(parsedPredictions, {
      instance: predictorInstance,
      interfaceName: predictorInterface,
      algorithm: predRef,
    })
    if (next === parsedPredictions) return
    onChangePredictionsText(JSON.stringify(next, null, 2))
    onChangePredictorInstance('')
    onChangePredictorInterface('')
  }

  const handleRemovePrediction = (idx: number) => {
    const next = parsedPredictions.filter((_, i) => i !== idx)
    onChangePredictionsText(next.length === 0 ? '' : JSON.stringify(next, null, 2))
  }

  const handleUpdatePredictionParam = (idx: number, spec: SchemaFieldSpec | StructuredSchemaFieldSpec, nextVal: unknown) => {
    const next = parsedPredictions.map((item, i) => {
      if (i !== idx) return item
      const params = { ...(item.parameters ?? {}) }
      if (nextVal === undefined) delete params[spec.name]
      else params[spec.name] = nextVal
      return { ...item, parameters: params }
    })
    onChangePredictionsText(JSON.stringify(next, null, 2))
  }

  const handleAddEvaluator = () => {
    const evalRef = selectedEvaluator || catalog.evaluators[0]?.ref || ''
    if (!evalRef) return
    if (parsedEvaluators.some((item) => item?.evaluator === evalRef)) return
    const next = [...parsedEvaluators, { evaluator: evalRef, parameters: {} }]
    onChangeEvaluatorsText(JSON.stringify(next, null, 2))
  }

  const handleRemoveEvaluator = (idx: number) => {
    const next = parsedEvaluators.filter((_, i) => i !== idx)
    onChangeEvaluatorsText(next.length === 0 ? '' : JSON.stringify(next, null, 2))
  }

  const handleUpdateEvaluatorParam = (idx: number, spec: SchemaFieldSpec | StructuredSchemaFieldSpec, nextVal: unknown) => {
    const next = parsedEvaluators.map((item, i) => {
      if (i !== idx) return item
      const params = { ...(item.parameters ?? {}) }
      if (nextVal === undefined) delete params[spec.name]
      else params[spec.name] = nextVal
      return { ...item, parameters: params }
    })
    onChangeEvaluatorsText(JSON.stringify(next, null, 2))
  }

  return (
    <div className="ies-stack--sm">
      <div className="ies-form-grid">
        <FormField label={pt('ies.config_eco.pick_generator')} htmlFor="calc-catalog-generator">
          <Select id="calc-catalog-generator" value={generator} onChange={(e) => onSelectGenerator(e.target.value)}>
            <option value="">—</option>
            {catalog.generators.map((g) => (
              <option key={g.ref} value={g.ref}>
                {g.ref}
              </option>
            ))}
          </Select>
        </FormField>
        <FormField label={pt('ies.config_eco.pick_solver')} htmlFor="calc-catalog-solver">
          <Select id="calc-catalog-solver" value={solver} onChange={(e) => onSelectSolver(e.target.value)}>
            <option value="">—</option>
            {catalog.solvers.map((s) => (
              <option key={s.ref} value={s.ref}>
                {s.ref}
              </option>
            ))}
          </Select>
        </FormField>
        <FormField label={pt('ies.config_eco.pick_algorithm')} htmlFor="calc-catalog-algorithm">
          <Select id="calc-catalog-algorithm" value={algorithm} onChange={(e) => onSelectAlgorithm(e.target.value)}>
            <option value="">—</option>
            {catalog.algorithms.map((a) => (
              <option key={a.ref} value={a.ref}>
                {a.ref}
              </option>
            ))}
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
              jsonFieldId="calc-options"
              schema={entry.parameters_schema}
              values={parsedOptions[slot] ?? {}}
              onChangeField={(spec, val) => updateSlotOption(slot, spec, val)}
              onInlineJsonError={onInlineJsonError}
            />
          </div>
        )
      })}

      {catalog.predictors.length > 0 ? (
        <div className="ies-subblock--tight">
          <div className="ies-form-row--end">
            <FormField label={pt('ies.config_eco.pick_predictor')} htmlFor="calc-catalog-predictor">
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
                          jsonFieldId="calc-predictions"
                          schema={predSpec.parameters_schema}
                          values={predRow.parameters ?? {}}
                          onChangeField={(spec, val) => handleUpdatePredictionParam(idx, spec, val)}
                          onInlineJsonError={onInlineJsonError}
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
            <FormField label={pt('ies.config_eco.pick_evaluator')} htmlFor="calc-catalog-evaluator">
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
                          jsonFieldId="calc-evaluators"
                          schema={evSpec.parameters_schema}
                          values={evRow.parameters ?? {}}
                          onChangeField={(spec, val) => handleUpdateEvaluatorParam(idx, spec, val)}
                          onInlineJsonError={onInlineJsonError}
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
