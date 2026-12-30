/**
 * ISSUE-05 & 2.0 切片 1：项目规划配置（PlanningPage）工程易用性编辑器。
 *
 * - 规划目标：4 种互斥预设卡片 + 精确集合回读 + 高级自定义作用域级联插入；
 * - 待优化设备规模：画布设备属性直选，界面动态编号「待优化规模 #<n>」，原样保留既有内部键名；
 * - 规划约束：模式 A（5 类固定结构工程约束）+ 模式 B（3 类高级自定义约束），按类型动态编号，原样保留既有内部键名；
 * - 底部跨设备系统方程默认折叠。
 */
import { useEffect, useMemo, useRef, useState } from 'react'
import { useParams } from 'react-router-dom'

import { Alert, Badge, Button, Card, EmptyState, FormField, Input, Select, Spinner, Textarea } from '../components/ui'
import { formatDiagnosticFieldLabel } from '../components/DiagnosticsList'
import type { DiagnosticDisplayContext } from '../components/DiagnosticsList'
import {
  EMPTY_PLANNING,
  getPlanningConfig,
  planningDraftToYaml,
  planningFromYaml,
  planningToYaml,
  savePlanningConfig,
} from '../features/config'
import type {
  PlanningConfigBody,
  PlanningConstraintDto,
  PlanningPeriodReferenceDto,
  PlanningPeriodScope,
  PlanningVariableDto,
} from '../features/config'
import { ExpressionVariablePicker } from '../features/config/ExpressionVariablePicker'
import { PlanningYamlError } from '../features/config/planningDocument'
import {
  allocateUniqueKey,
  buildObjectivePresetExpression,
  collectCanvasCostComponents,
  connectableFlowPorts,
  constraintBackendType,
  constraintKeyPrefix,
  constraintUiLabel,
  detectConstraintUi,
  detectObjectivePreset,
  formatQuantityToken,
  propertyDisplayLabel,
  roughUnitDimension,
  scalarNumericProperties,
} from '../features/config/planningUx'
import type { ConstraintUiKind, ObjectivePreset } from '../features/config/planningUx'
import { getModel } from '../features/modeling'
import { PlatformSemanticsAlert, domainSemantics, usePlatformSemantics } from '../features/semantics'
import { useWorkbench } from './workbench'
import { errorMessage, formatErrorTechnicalDetails, useI18n } from '../i18n'
import { pt } from '../i18n/pageMessages'
import { ApiError } from '../types'
import type { Device } from '../types'
import SystemEquationsEditor from './SystemEquationsEditor'

type Sense = '' | 'minimize' | 'maximize'

type VariableRow = {
  id: number
  /** 持久化的内部变量键名：既有条目原样保留，仅新增行自动分配 var_<n>。 */
  name: string
  device_ref: string
  parameter: string
  lower_bound: string
  upper_bound: string
  unit: string
}

type ConstraintRow = {
  id: number
  /** 持久化的内部约束键名：既有条目原样保留，仅新增行自动分配 <prefix><n>。 */
  name: string
  uiKind: ConstraintUiKind
  type: string
  expression: string
  enabled: boolean
  scope?: PlanningPeriodScope
  references?: PlanningConstraintDto['references']
  // 模式 A 结构化槽位状态
  op?: '<=' | '>=' | '=='
  amount?: string
  selectedTerms?: string[]
  varA?: string
  varB?: string
  factor?: string
  deviceRef?: string
  portName?: string
}

/** 在文本框光标位置插入文本，并按需防粘连自动补单空格。 */
function insertAtCursor(
  current: string,
  token: string,
  range: [number, number] | null,
): { next: string; caret: number } {
  const start = range ? Math.max(0, Math.min(range[0], current.length)) : current.length
  const end = range ? Math.max(start, Math.min(range[1], current.length)) : current.length
  const before = current.slice(0, start)
  const after = current.slice(end)
  const needSpaceBefore = before.length > 0 && !/[\s(]$/.test(before) && !/^[)]/.test(token)
  const needSpaceAfter = after.length > 0 && !/^[\s)]/.test(after) && !/^[(]$/.test(token)
  const inserted = `${needSpaceBefore ? ' ' : ''}${token}${needSpaceAfter ? ' ' : ''}`
  return {
    next: `${before}${inserted}${after}`,
    caret: before.length + inserted.length,
  }
}

export default function PlanningPage() {
  const { locale } = useI18n()
  const zh = locale === 'zh'
  const { domains: platformSemantics, error: semanticsError } = usePlatformSemantics()
  const { project } = useWorkbench()
  const currency = project?.currency || 'CNY'
  const { id } = useParams()
  const projectId = id === undefined ? undefined : Number(id)

  const nextRowId = useRef(0)
  const newId = () => ++nextRowId.current
  const [loading, setLoading] = useState(true)
  const [loadError, setLoadError] = useState<string | null>(null)
  const [revision, setRevision] = useState<number | null>(null)

  const [objectivePreset, setObjectivePreset] = useState<ObjectivePreset>('after_tax_npv')
  const [sense, setSense] = useState<Sense>('maximize')
  const [expression, setExpression] = useState('system.after_tax_npv')
  const [presetSelectedTerms, setPresetSelectedTerms] = useState<string[]>([])

  const [variables, setVariables] = useState<VariableRow[]>([])
  const [constraints, setConstraints] = useState<ConstraintRow[]>([])
  const [baseConfig, setBaseConfig] = useState<PlanningConfigBody | null>(null)
  const [view, setView] = useState<'form' | 'document'>('form')
  const [documentText, setDocumentText] = useState(planningToYaml(EMPTY_PLANNING))
  const [saving, setSaving] = useState(false)
  const [formError, setFormError] = useState<string | null>(null)
  const [formErrorDetail, setFormErrorDetail] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)

  const [devices, setDevices] = useState<Device[]>([])
  const [devicesError, setDevicesError] = useState<string | null>(null)
  const [pickerMode, setPickerMode] = useState<'common' | 'custom' | null>(null)

  // 光标选区记忆（objective + 每个自定义约束输入框）
  const objRangeRef = useRef<[number, number] | null>(null)
  const conRangesRef = useRef<Record<number, [number, number]>>({})

  const canvasCostTerms = useMemo(() => collectCanvasCostComponents(devices), [devices])
  const capexTerms = useMemo(
    () => canvasCostTerms.filter((t) => t.category === 'construction'),
    [canvasCostTerms],
  )
  const purchaseTerms = useMemo(
    () => canvasCostTerms.filter((t) => t.category === 'energy_purchase'),
    [canvasCostTerms],
  )
  const newDevices = useMemo(() => devices.filter((d) => d.asset_origin === 'new'), [devices])
  const existingDevices = useMemo(() => devices.filter((d) => d.asset_origin !== 'new'), [devices])
  const deviceByRef = useMemo(() => new Map(devices.map((d) => [d.ref, d])), [devices])
  const formatScaleVarLabel = (v: VariableRow, vIdx: number): string => {
    const devLabel = v.device_ref
      ? (deviceByRef.get(v.device_ref)?.display_name || v.device_ref)
      : ''
    const paramPart = `${v.parameter || v.name}${v.unit ? ` · ${v.unit}` : ''}`
    const prefix = zh ? `待优化规模 #${vIdx + 1}` : `Scale #${vIdx + 1}`
    return devLabel ? `${prefix} · ${devLabel} (${paramPart})` : `${prefix} (${paramPart})`
  }

  function applyConfig(body: PlanningConfigBody | null, rev: number | null, currentDevices: Device[] = devices) {
    setBaseConfig(body)
    setDocumentText(planningToYaml(body ?? EMPTY_PLANNING))
    populateForm(body, currentDevices)
    setRevision(rev)
    setFormError(null)
    setNotice(null)
  }

  function populateForm(body: PlanningConfigBody | null, currentDevices: Device[] = devices) {
    if (!body) {
      // 新建默认：全周期税后净现值最大
      setObjectivePreset('after_tax_npv')
      setSense('maximize')
      setExpression('system.after_tax_npv')
      setPresetSelectedTerms([])
      setVariables([])
      setConstraints([])
      return
    }
    const rawSense = body.objective.sense
    const normSense: Sense = rawSense === 'minimize' || rawSense === 'maximize' ? rawSense : ''
    const normExpr = body.objective.expression ?? ''
    setSense(normSense)
    setExpression(normExpr)
    const detected = detectObjectivePreset(normSense, normExpr, currentDevices)
    setObjectivePreset(detected)
    if (detected === 'total_cost') {
      setPresetSelectedTerms(collectCanvasCostComponents(currentDevices).map((t) => t.term))
    } else if (detected === 'initial_capex') {
      setPresetSelectedTerms(
        collectCanvasCostComponents(currentDevices)
          .filter((t) => t.category === 'construction')
          .map((t) => t.term),
      )
    } else {
      setPresetSelectedTerms([])
    }

    const loadedVars: VariableRow[] = Object.entries(body.variables ?? {}).map(([name, value]) => ({
      id: newId(),
      name,
      device_ref: value.device_ref,
      parameter: value.parameter,
      lower_bound: value.lower_bound ?? '',
      upper_bound: value.upper_bound ?? '',
      unit: value.unit ?? '',
    }))
    setVariables(loadedVars)

    const varSet = new Set(loadedVars.map((v) => v.name))
    const varUnits = new Map(loadedVars.map((v) => [v.name, v.unit]))
    setConstraints(
      Object.entries(body.constraints ?? {}).map(([name, value]) => {
        const parsed = detectConstraintUi(value.type, value.expression, value.references, varSet, currency, currentDevices, varUnits)
        return {
          id: newId(),
          name,
          uiKind: parsed.uiKind,
          type: value.type,
          expression: value.expression,
          enabled: value.enabled !== false,
          scope: value.scope,
          references: value.references,
          op: parsed.op,
          amount: parsed.amount,
          selectedTerms: parsed.selectedTerms,
          varA: parsed.varA,
          varB: parsed.varB,
          factor: parsed.factor,
          deviceRef: parsed.deviceRef,
          portName: parsed.portName,
        }
      }),
    )
  }

  useEffect(() => {
    if (projectId === undefined) {
      setLoading(false)
      return
    }
    let cancelled = false
    setLoading(true)
    setLoadError(null)
    void Promise.all([
      getPlanningConfig(projectId).then(
        (saved) => ({ ok: true as const, saved }),
        (err: unknown) => {
          if (err instanceof ApiError && err.status === 404) return { ok: true as const, saved: null }
          return { ok: false as const, err }
        },
      ),
      getModel(projectId).then(
        (res) => ({ ok: true as const, devices: res.model.devices }),
        (err: unknown) => ({ ok: false as const, err }),
      ),
    ]).then(([planRes, modelRes]) => {
      if (cancelled) return
      const loadedDevices = modelRes.ok ? modelRes.devices : []
      if (modelRes.ok) setDevices(loadedDevices)
      else setDevicesError(errorMessage(modelRes.err))

      if (planRes.ok) {
        applyConfig(planRes.saved?.planning_config ?? null, planRes.saved?.revision ?? null, loadedDevices)
      } else {
        setLoadError(errorMessage(planRes.err))
      }
    }).finally(() => {
      if (!cancelled) setLoading(false)
    })
    return () => { cancelled = true }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [projectId])

  function selectObjectivePreset(nextPreset: ObjectivePreset) {
    setObjectivePreset(nextPreset)
    if (nextPreset === 'after_tax_npv') {
      setSense('maximize')
      setExpression('system.after_tax_npv')
      return
    }
    if (nextPreset === 'total_cost') {
      const all = canvasCostTerms.map((t) => t.term)
      setPresetSelectedTerms(all)
      const built = buildObjectivePresetExpression('total_cost', devices)
      if (built) {
        setSense(built.sense)
        setExpression(built.expression)
      }
      return
    }
    if (nextPreset === 'initial_capex') {
      const allCapex = capexTerms.map((t) => t.term)
      setPresetSelectedTerms(allCapex)
      const built = buildObjectivePresetExpression('initial_capex', devices)
      if (built) {
        setSense(built.sense)
        setExpression(built.expression)
      }
      return
    }
    if (!sense) setSense('minimize')
  }

  function togglePresetTerm(term: string) {
    const next = presetSelectedTerms.includes(term)
      ? presetSelectedTerms.filter((t) => t !== term)
      : [...presetSelectedTerms, term]
    setPresetSelectedTerms(next)
    const built = buildObjectivePresetExpression(objectivePreset, devices, new Set(next))
    if (built) {
      setSense(built.sense)
      setExpression(built.expression)
    } else {
      setExpression('')
    }
  }

  function updateVariable(rowId: number, patch: Partial<VariableRow>) {
    setVariables((current) => {
      const nextVars = current.map((row) => (row.id === rowId ? { ...row, ...patch } : row))
      if (patch.unit !== undefined) {
        const changedVar = nextVars.find((r) => r.id === rowId)
        if (changedVar) {
          setConstraints((cons) =>
            cons.map((c) => {
              if (c.uiKind === 'scale_sum' && (c.selectedTerms ?? []).includes(changedVar.name)) {
                return syncModeAConstraintWithVars(c, nextVars)
              }
              if (c.uiKind === 'scale_ratio' && (c.varA === changedVar.name || c.varB === changedVar.name)) {
                return syncModeAConstraintWithVars(c, nextVars)
              }
              return c
            }),
          )
        }
      }
      return nextVars
    })
  }

  function addVariableRow() {
    const allocatedName = allocateUniqueKey('var_', variables.map((v) => v.name))
    setVariables((current) => [
      ...current,
      { id: newId(), name: allocatedName, device_ref: '', parameter: '', lower_bound: '', upper_bound: '', unit: '' },
    ])
  }

  /** 根据模式 A 结构化槽位重新拼装底层 expression 与 references。 */
  function syncModeAConstraint(row: ConstraintRow): ConstraintRow {
    return syncModeAConstraintWithVars(row, variables)
  }

  function syncModeAConstraintWithVars(row: ConstraintRow, varsList: VariableRow[]): ConstraintRow {
    if (row.uiKind === 'capex_limit') {
      const terms = row.selectedTerms ?? []
      const amt = (row.amount ?? '').trim()
      return {
        ...row,
        type: 'scalar_relation',
        expression: terms.length > 0 && amt ? `${terms.join(' + ')} <= ${formatQuantityToken(amt, currency)}` : '',
      }
    }
    if (row.uiKind === 'purchase_limit') {
      const terms = row.selectedTerms ?? []
      const amt = (row.amount ?? '').trim()
      return {
        ...row,
        type: 'scalar_relation',
        expression: terms.length > 0 && amt ? `${terms.join(' + ')} <= ${formatQuantityToken(amt, currency)}` : '',
      }
    }
    if (row.uiKind === 'scale_sum') {
      const terms = row.selectedTerms ?? []
      const op = row.op === '>=' ? '>=' : '<='
      const amt = (row.amount ?? '').trim()
      const firstVar = varsList.find((v) => v.name === terms[0])
      const unit = firstVar?.unit ?? ''
      return {
        ...row,
        type: 'scalar_relation',
        expression: terms.length > 0 && amt ? `${terms.join(' + ')} ${op} ${formatQuantityToken(amt, unit)}` : '',
      }
    }
    if (row.uiKind === 'scale_ratio') {
      const a = varsList.find((v) => v.name === row.varA)
      const b = varsList.find((v) => v.name === row.varB)
      const op = row.op ?? '>='
      const k = (row.factor ?? '').trim()
      const kNum = Number(k)
      if (!a || !b || !k || !Number.isFinite(kNum) || kNum <= 0) return { ...row, type: 'scalar_relation', expression: '' }
      const dimA = roughUnitDimension(a.unit)
      const dimB = roughUnitDimension(b.unit)
      const needsHour = dimA === 'energy' && dimB === 'power'
      if (dimA !== dimB && !needsHour) return { ...row, type: 'scalar_relation', expression: '' }
      return {
        ...row,
        type: 'scalar_relation',
        expression: `${a.name} ${op} ${needsHour ? `${k} h` : k} * ${b.name}`,
      }
    }
    if (row.uiKind === 'port_limit') {
      const dev = row.deviceRef ? deviceByRef.get(row.deviceRef) : undefined
      const portSpec = dev && row.portName ? dev.interfaces?.[row.portName] : undefined
      const op = row.op === '>=' ? '>=' : '<='
      const amt = (row.amount ?? '').trim()
      if (!row.deviceRef || !row.portName || !amt) {
        return { ...row, type: 'step_relation', expression: '', references: undefined }
      }
      const existingAlias = row.references ? Object.keys(row.references)[0] : undefined
      const reserved = new Set(varsList.map((v) => v.name))
      const alias = existingAlias && !reserved.has(existingAlias)
        ? existingAlias
        : allocateUniqueKey('p', [...reserved, ...Object.keys(row.references ?? {})])
      return {
        ...row,
        type: 'step_relation',
        references: { [alias]: { instance: row.deviceRef, interface: row.portName } },
        expression: `${alias}[t] ${op} ${formatQuantityToken(amt, portSpec?.unit)}`,
      }
    }
    return row
  }

  function updateConstraint(rowId: number, patch: Partial<ConstraintRow>) {
    const enabledOnly = Object.keys(patch).every((k) => k === 'enabled')
    setConstraints((current) =>
      current.map((row) => {
        if (row.id !== rowId) return row
        const merged = { ...row, ...patch }
        if (enabledOnly || merged.uiKind.startsWith('custom_')) return merged
        return syncModeAConstraint(merged)
      }),
    )
  }

  function addConstraintRow(uiKind: ConstraintUiKind) {
    const key = allocateUniqueKey(constraintKeyPrefix(uiKind), constraints.map((c) => c.name))
    const base: ConstraintRow = {
      id: newId(),
      name: key,
      uiKind,
      type: constraintBackendType(uiKind),
      expression: '',
      enabled: true,
      op: uiKind === 'scale_ratio' ? '>=' : '<=',
      amount: '',
      selectedTerms:
        uiKind === 'capex_limit'
          ? capexTerms.map((t) => t.term)
          : uiKind === 'purchase_limit'
            ? purchaseTerms.map((t) => t.term)
            : [],
      factor: uiKind === 'scale_ratio' ? '2' : undefined,
    }
    setConstraints((current) => [...current, uiKind.startsWith('custom_') ? base : syncModeAConstraint(base)])
  }

  function buildConfig(): PlanningConfigBody | null {
    if (!sense || !expression.trim() || variables.length === 0) {
      setFormError(pt('ies.planning.required'))
      return null
    }
    const variableMap: Record<string, PlanningVariableDto> = {}
    for (const row of variables) {
      const name = row.name.trim()
      if (!name || !row.device_ref.trim() || !row.parameter.trim() || Object.hasOwn(variableMap, name)) {
        setFormError(pt('ies.planning.variable_invalid'))
        return null
      }
      variableMap[name] = {
        device_ref: row.device_ref.trim(),
        parameter: row.parameter.trim(),
        lower_bound: row.lower_bound.trim() || null,
        upper_bound: row.upper_bound.trim() || null,
        unit: row.unit.trim() || null,
      }
    }
    const constraintMap: Record<string, PlanningConstraintDto> = {}
    for (const row of constraints) {
      const name = row.name.trim()
      if (row.uiKind === 'scale_ratio') {
        const kNum = Number((row.factor ?? '').trim())
        const a = variables.find((v) => v.name === row.varA)
        const b = variables.find((v) => v.name === row.varB)
        if (!Number.isFinite(kNum) || kNum <= 0) {
          setFormError(zh ? '设备装机配比系数必须大于 0。' : 'Capacity ratio factor must be greater than 0.')
          return null
        }
        if (a && b) {
          const dimA = roughUnitDimension(a.unit)
          const dimB = roughUnitDimension(b.unit)
          if (dimA !== dimB && !(dimA === 'energy' && dimB === 'power')) {
            setFormError(zh ? '设备装机配比的两台设备量纲不兼容。' : 'Incompatible dimensions in capacity ratio.')
            return null
          }
        }
      }
      if (!name || !row.type || !row.expression.trim() || Object.hasOwn(constraintMap, name)) {
        setFormError(pt('ies.planning.constraint_invalid'))
        return null
      }
      constraintMap[name] = {
        type: row.type,
        expression: row.expression.trim(),
        enabled: row.enabled,
        ...(row.type === 'period_relation' && row.scope ? { scope: row.scope } : {}),
        ...(row.references ? { references: row.references } : {}),
      }
    }
    setFormError(null)
    setFormErrorDetail(null)
    return {
      ...(baseConfig ?? EMPTY_PLANNING),
      objective: { ...(baseConfig?.objective ?? {}), sense, expression: expression.trim() },
      variables: variableMap,
      constraints: constraintMap,
    }
  }

  function switchView(target: 'form' | 'document') {
    if (target === view || saving) return
    if (target === 'document') {
      setDocumentText(planningDraftToYaml(
        {
          ...(baseConfig ?? EMPTY_PLANNING),
          objective: { ...(baseConfig?.objective ?? {}), sense, expression },
        },
        variables.map((row) => [row.name, {
          device_ref: row.device_ref,
          parameter: row.parameter,
          lower_bound: row.lower_bound || null,
          upper_bound: row.upper_bound || null,
          unit: row.unit || null,
        }]),
        constraints.map((row) => [row.name, {
          type: row.type,
          expression: row.expression,
          enabled: row.enabled,
          ...(row.type === 'period_relation' && row.scope ? { scope: row.scope } : {}),
          ...(row.references ? { references: row.references } : {}),
        }]),
      ))
    } else {
      try {
        const parsed = planningFromYaml(documentText)
        if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed) ||
            !parsed.objective || typeof parsed.objective !== 'object' || Array.isArray(parsed.objective) ||
            (parsed.variables !== undefined && (typeof parsed.variables !== 'object' || Array.isArray(parsed.variables))) ||
            (parsed.constraints !== undefined && (typeof parsed.constraints !== 'object' || Array.isArray(parsed.constraints)))) {
          throw new PlanningYamlError('missing_objective', 'Planning YAML root needs an objective mapping')
        }
        setBaseConfig(parsed)
        populateForm(parsed, devices)
      } catch (err) {
        applyPlanningYamlError(err)
        return
      }
    }
    setFormError(null)
    setFormErrorDetail(null)
    setView(target)
  }

  function applyPlanningYamlError(err: unknown): void {
    if (err instanceof PlanningYamlError) {
      if (err.kind === 'root_not_mapping') {
        setFormError(pt('ies.planning.yaml_root_not_mapping'))
        setFormErrorDetail(null)
        return
      }
      if (err.kind === 'missing_objective') {
        setFormError(pt('ies.planning.yaml_missing_objective'))
        setFormErrorDetail(null)
        return
      }
      if (err.kind === 'missing_decimal_source') {
        setFormError(pt('ies.planning.yaml_missing_decimal_source', { field: err.field ?? '' }))
        setFormErrorDetail(null)
        return
      }
      const header =
        err.line !== undefined && err.col !== undefined
          ? pt('ies.planning.yaml_syntax_error_at', { line: err.line, col: err.col })
          : pt('ies.planning.yaml_syntax_error')
      setFormError(header)
      setFormErrorDetail(err.detail ?? null)
      return
    }
    setFormError(pt('ies.planning.yaml_syntax_error'))
    setFormErrorDetail(String(err instanceof Error ? err.message : err))
  }

  async function handleSave() {
    if (projectId === undefined) return
    let body: PlanningConfigBody
    if (view === 'document') {
      try {
        body = planningFromYaml(documentText)
      } catch (err) {
        applyPlanningYamlError(err)
        return
      }
    } else {
      const form = buildConfig()
      if (!form) return
      body = form
    }
    setSaving(true)
    setNotice(null)
    setFormErrorDetail(null)
    try {
      const saved = await savePlanningConfig(projectId, body)
      applyConfig(saved.planning_config, saved.revision, devices)
      setNotice(pt('ies.planning.saved', { revision: saved.revision }))
    } catch (err) {
      const baseMsg = errorMessage(err)
      setFormErrorDetail(formatErrorTechnicalDetails(err))
      const rawDiags = err instanceof ApiError && Array.isArray(err.params?.diagnostics)
        ? (err.params.diagnostics as Array<Record<string, unknown>>)
        : []
      if (rawDiags.length > 0) {
        const ctx: DiagnosticDisplayContext = {
          planningVariables: variables.map((v) => ({ name: v.name })),
          planningConstraints: constraints.map((c) => ({
            name: c.name,
            group: c.uiKind,
            label: constraintUiLabel(c.uiKind, zh),
          })),
        }
        const located = rawDiags
          .map((d) => (typeof d?.field === 'string' ? formatDiagnosticFieldLabel(d.field, undefined, ctx, locale) : ''))
          .filter(Boolean)
        const uniqueLocated = Array.from(new Set(located))
        if (uniqueLocated.length > 0) {
          setFormError(
            zh
              ? `${baseMsg}（${uniqueLocated.join('、')}）`
              : `${baseMsg} (${uniqueLocated.join(', ')})`,
          )
          return
        }
      }
      setFormError(baseMsg)
    } finally {
      setSaving(false)
    }
  }

  if (projectId === undefined) return <EmptyState icon="info" title={pt('ies.planning.no_project')} />
  if (loading) return <div className="ies-page-placeholder"><Spinner size="lg" /></div>
  if (loadError) return <div className="ies-page-placeholder"><Alert variant="error">{loadError}</Alert></div>

  // 按 uiKind 独立计算同类显示序号
  const constraintSeqMap = new Map<number, number>()
  const kindCounter = new Map<ConstraintUiKind, number>()
  for (const row of constraints) {
    const nextSeq = (kindCounter.get(row.uiKind) ?? 0) + 1
    kindCounter.set(row.uiKind, nextSeq)
    constraintSeqMap.set(row.id, nextSeq)
  }

  return (
    <div className="ies-stack ies-reading-band">
      <div className="ies-page-header">
        <div>
          <h2 className="ies-page-title">{pt('ies.planning.title')}</h2>
          <p className="ies-page-subtitle">
            {revision === null ? pt('ies.planning.unsaved') : pt('ies.planning.revision', { revision })}
          </p>
        </div>
        <Button onClick={() => void handleSave()} loading={saving}>
          {pt('ies.planning.save')}
        </Button>
      </div>
      <p className="ies-text-secondary" style={{ margin: 0 }}>{pt('ies.planning.intro')}</p>
      <div className="ies-flex ies-flex--between ies-flex--wrap">
        <div className="ies-segmented" role="group" aria-label={pt('ies.planning.view_label')}>
          <button
            type="button"
            className={`ies-segmented__btn${view === 'form' ? ' is-active' : ''}`}
            aria-pressed={view === 'form'}
            disabled={saving}
            onClick={() => switchView('form')}
          >
            {pt('ies.planning.form_tab')}
          </button>
          <button
            type="button"
            className={`ies-segmented__btn${view === 'document' ? ' is-active' : ''}`}
            aria-pressed={view === 'document'}
            disabled={saving}
            onClick={() => switchView('document')}
          >
            {pt('ies.planning.document_tab')}
          </button>
        </div>
      </div>
      {notice && <Alert variant="success">{notice}</Alert>}
      {formError && (
        <Alert variant="error">
          <div>{formError}</div>
          {formErrorDetail && (
            <details style={{ marginTop: 8 }}>
              <summary style={{ cursor: 'pointer', fontSize: 12 }}>{pt('ies.common.tech_details')}</summary>
              <pre style={{ marginTop: 6, marginBottom: 0, whiteSpace: 'pre-wrap', fontSize: 12 }}>{formErrorDetail}</pre>
            </details>
          )}
        </Alert>
      )}
      <PlatformSemanticsAlert error={semanticsError} />

      <fieldset disabled={saving} className="ies-fieldset-reset">
        {view === 'document' ? (
          <Card title={pt('ies.planning.document_tab')}>
            <FormField
              label={pt('ies.planning.document_label')}
              htmlFor="planning-yaml"
              hint={pt('ies.planning.document_hint')}
            >
              <Textarea
                id="planning-yaml"
                className="ies-code-textarea"
                value={documentText}
                spellCheck={false}
                onChange={(e) => setDocumentText(e.target.value)}
                rows={18}
              />
            </FormField>
          </Card>
        ) : (
          <>
            {/* 3.1 规划目标预设卡片 */}
            <Card title={pt('ies.planning.objective')}>
              <div className="ies-form-grid--compact" style={{ marginBottom: 'var(--ies-space-3)' }}>
                {[
                  {
                    key: 'after_tax_npv' as const,
                    title: zh ? '全周期税后净现值（NPV）最大' : 'Maximize After-Tax NPV',
                    desc: zh ? '默认推荐：综合全寿命期投资、运维、购售能与财税折旧' : 'Default: maximize full-horizon after-tax net present value',
                    disabled: false,
                  },
                  {
                    key: 'total_cost' as const,
                    title: zh ? '全周期总成本最小' : 'Minimize Total Lifecycle Cost',
                    desc: canvasCostTerms.length === 0
                      ? (zh ? '请先在建模画布为设备配置经济参数' : 'Configure device economics on the canvas first')
                      : (zh ? `已扫描 ${canvasCostTerms.length} 项画布经济分量（建设+运维+购能−售能）` : `${canvasCostTerms.length} canvas cost terms detected`),
                    disabled: canvasCostTerms.length === 0,
                  },
                  {
                    key: 'initial_capex' as const,
                    title: zh ? '初始建设总投资最小' : 'Minimize Initial CAPEX',
                    desc: capexTerms.length === 0
                      ? (zh ? '画布中暂无配置建设费的新建设备' : 'No new devices with construction costs on canvas')
                      : (zh ? `已扫描 ${capexTerms.length} 台新建设备建设投资` : `${capexTerms.length} new device CAPEX terms detected`),
                    disabled: capexTerms.length === 0,
                  },
                  {
                    key: 'custom' as const,
                    title: zh ? '高级：自定义目标表达式' : 'Advanced: Custom Objective',
                    desc: zh ? '自由指定最大化/最小化方向与表达式' : 'Specify custom sense and declarative expression',
                    disabled: false,
                  },
                ].map((opt) => (
                  <button
                    key={opt.key}
                    type="button"
                    disabled={opt.disabled}
                    aria-pressed={objectivePreset === opt.key}
                    onClick={() => selectObjectivePreset(opt.key)}
                    className={`ies-card ${objectivePreset === opt.key ? 'ies-card--selected' : ''}`}
                    style={{
                      textAlign: 'left',
                      padding: 'var(--ies-space-3)',
                      cursor: opt.disabled ? 'not-allowed' : 'pointer',
                      opacity: opt.disabled ? 0.55 : 1,
                      border: objectivePreset === opt.key ? '2px solid var(--ies-color-primary, #2563eb)' : '1px solid var(--ies-color-border, #d1d5db)',
                      borderRadius: 'var(--ies-radius-md, 8px)',
                      background: 'var(--ies-color-surface, #fff)',
                    }}
                  >
                    <div style={{ fontWeight: 600, marginBottom: 4 }}>{opt.title}</div>
                    <div className="ies-text-note">{opt.desc}</div>
                  </button>
                ))}
              </div>

              {(objectivePreset === 'total_cost' || objectivePreset === 'initial_capex') ? (
                <div className="ies-subblock">
                  <div className="ies-text-note" style={{ marginBottom: 'var(--ies-space-2)' }}>
                    {zh ? '纳入目标的经济分量（可按需勾选）：' : 'Included economic terms:'}
                  </div>
                  <div className="ies-flex ies-flex--wrap" style={{ gap: 'var(--ies-space-2)' }}>
                    {(objectivePreset === 'total_cost' ? canvasCostTerms : capexTerms).map((item) => (
                      <label key={item.term} className="ies-flex" style={{ gap: 6, alignItems: 'center', fontSize: 13 }}>
                        <input
                          type="checkbox"
                          checked={presetSelectedTerms.includes(item.term)}
                          onChange={() => togglePresetTerm(item.term)}
                        />
                        <span>
                          {item.deviceName}
                          {item.portName ? `.${item.portName}` : ''}
                          {' · '}
                          {item.category === 'construction'
                            ? (zh ? '建设费' : 'CAPEX')
                            : item.category === 'maintenance'
                              ? (zh ? '维护费' : 'O&M')
                              : item.category === 'energy_purchase'
                                ? (zh ? '购能' : 'Purchase')
                                : item.category === 'energy_sale'
                                  ? (zh ? '售能(负值抵减)' : 'Sale')
                                  : (zh ? '最大需量费' : 'Demand')}
                        </span>
                      </label>
                    ))}
                  </div>
                </div>
              ) : null}

              {objectivePreset === 'custom' ? (
                <>
                  <div className="ies-form-grid--bounded">
                    <FormField
                      label={pt('ies.planning.sense')}
                      htmlFor="planning-sense"
                      required
                      semantics={domainSemantics(platformSemantics, 'planning', 'sense')}
                      activeOption={sense}
                    >
                      <Select id="planning-sense" value={sense} onChange={(e) => setSense(e.target.value as Sense)}>
                        <option value="">{pt('ies.planning.choose')}</option>
                        <option value="minimize">{pt('ies.planning.minimize')}</option>
                        <option value="maximize">{pt('ies.planning.maximize')}</option>
                      </Select>
                    </FormField>
                  </div>
                  <FormField
                    label={pt('ies.planning.expression')}
                    htmlFor="planning-expression"
                    required
                    hint={pt('ies.planning.expression_hint')}
                    semantics={domainSemantics(platformSemantics, 'planning', 'objective_expression')}
                  >
                    <Textarea
                      id="planning-expression"
                      className="ies-code-textarea ies-textarea--compact"
                      value={expression}
                      onChange={(e) => setExpression(e.target.value)}
                      onSelect={(e) => { objRangeRef.current = [e.currentTarget.selectionStart ?? 0, e.currentTarget.selectionEnd ?? 0] }}
                      onClick={(e) => { objRangeRef.current = [e.currentTarget.selectionStart ?? 0, e.currentTarget.selectionEnd ?? 0] }}
                      onKeyUp={(e) => { objRangeRef.current = [e.currentTarget.selectionStart ?? 0, e.currentTarget.selectionEnd ?? 0] }}
                      onBlur={(e) => { objRangeRef.current = [e.currentTarget.selectionStart ?? 0, e.currentTarget.selectionEnd ?? 0] }}
                      rows={2}
                    />
                  </FormField>
                  <ExpressionVariablePicker
                    scope="objective"
                    devices={devices}
                    variables={variables}
                    currency={currency}
                    zh={zh}
                    onInsert={(token) => {
                      const { next, caret } = insertAtCursor(expression, token, objRangeRef.current)
                      setExpression(next)
                      objRangeRef.current = [caret, caret]
                      requestAnimationFrame(() => {
                        const el = document.getElementById('planning-expression') as HTMLTextAreaElement | null
                        if (!el) return
                        el.focus()
                        try {
                          el.setSelectionRange(caret, caret)
                        } catch {
                          // ignore unsupported selection
                        }
                      })
                    }}
                  />
                </>
              ) : null}
            </Card>

            {/* 3.2 待优化设备规模 */}
            <Card title={zh ? '待优化设备规模' : pt('ies.planning.variables')}>
              <p className="ies-text-secondary ies-mb-2">
                {zh
                  ? '直接选择画布上的新建设备及对应标量规模参数，物理单位将自动带出；无需手动起变量名。'
                  : 'Select canvas devices and their scalar sizing parameters directly; physical units are filled automatically.'}
              </p>
              {devicesError ? <Alert variant="warning">{devicesError}</Alert> : null}
              {variables.map((row, index) => {
                const selectedDev = row.device_ref ? deviceByRef.get(row.device_ref) : undefined
                const propsList = selectedDev ? scalarNumericProperties(selectedDev) : []
                const occupiedByOthers = new Set(
                  variables
                    .filter((v) => v.id !== row.id && v.device_ref === row.device_ref && v.parameter)
                    .map((v) => v.parameter),
                )
                const selectedPropSpec = selectedDev && row.parameter ? selectedDev.properties?.[row.parameter] : undefined
                const missingDevice = Boolean(row.device_ref && !selectedDev && devices.length > 0)
                const missingProp = Boolean(selectedDev && row.parameter && !selectedPropSpec)
                const vr = selectedPropSpec?.valid_range
                const rangeHint = vr && (vr.minimum !== null || vr.maximum !== null)
                  ? (zh
                    ? `参数允许范围：${vr.minimum ?? '—'} ~ ${vr.maximum ?? '—'} ${selectedPropSpec?.unit ?? ''}`
                    : `Valid range: ${vr.minimum ?? '—'} to ${vr.maximum ?? '—'} ${selectedPropSpec?.unit ?? ''}`)
                  : undefined

                return (
                  <div key={row.id} className="ies-item-divider">
                    <div className="ies-flex ies-flex--between ies-mb-2">
                      <div className="ies-flex" style={{ gap: 'var(--ies-space-2)', alignItems: 'center' }}>
                        <strong>{zh ? `待优化规模 #${index + 1}` : `Optimization Scale #${index + 1}`}</strong>
                        {row.unit ? <Badge size="sm" variant="neutral" label={row.unit} /> : null}
                        {missingDevice || missingProp ? (
                          <Badge size="sm" variant="warning" label={zh ? '画布中未找到对应设备/属性' : 'Missing on canvas'} />
                        ) : null}
                      </div>
                      <Button
                        size="sm"
                        variant="danger-outline"
                        onClick={() => setVariables((current) => current.filter((x) => x.id !== row.id))}
                      >
                        {pt('ies.planning.remove')}
                      </Button>
                    </div>
                    <div className="ies-form-grid--compact">
                      <FormField label={pt('ies.planning.device_ref')} htmlFor={`planning-var-device-${row.id}`} required>
                        <Select
                          id={`planning-var-device-${row.id}`}
                          value={row.device_ref}
                          onChange={(e) => {
                            const nextRef = e.target.value
                            const nextDev = deviceByRef.get(nextRef)
                            const nextProps = nextDev ? scalarNumericProperties(nextDev) : []
                            const firstAvailable = nextProps.find(([k]) => !variables.some((v) => v.id !== row.id && v.device_ref === nextRef && v.parameter === k))
                            updateVariable(row.id, {
                              device_ref: nextRef,
                              parameter: firstAvailable ? firstAvailable[0] : '',
                              unit: firstAvailable ? (firstAvailable[1].unit ?? '') : '',
                            })
                          }}
                        >
                          <option value="">{pt('ies.planning.choose')}</option>
                          {missingDevice ? (
                            <option value={row.device_ref}>
                              {zh ? `${row.device_ref}（当前引用 · 画布不存在）` : `${row.device_ref} (missing)`}
                            </option>
                          ) : null}
                          {newDevices.length > 0 ? (
                            <optgroup label={zh ? '新建设备（推荐）' : 'New Devices (Recommended)'}>
                              {newDevices.map((d) => (
                                <option key={d.ref} value={d.ref}>
                                  {d.display_name === d.ref ? d.display_name : `${d.display_name} (${d.ref})`}
                                </option>
                              ))}
                            </optgroup>
                          ) : null}
                          {existingDevices.length > 0 ? (
                            <optgroup label={zh ? '存量设备' : 'Existing Devices'}>
                              {existingDevices.map((d) => (
                                <option key={d.ref} value={d.ref}>
                                  {d.display_name === d.ref ? d.display_name : `${d.display_name} (${d.ref})`}
                                </option>
                              ))}
                            </optgroup>
                          ) : null}
                        </Select>
                      </FormField>

                      <FormField
                        label={zh ? '待优化规模参数' : 'Sizing Parameter'}
                        htmlFor={`planning-var-param-${row.id}`}
                        required
                        hint={rangeHint}
                      >
                        <Select
                          id={`planning-var-param-${row.id}`}
                          value={row.parameter}
                          disabled={!row.device_ref}
                          onChange={(e) => {
                            const pKey = e.target.value
                            const spec = selectedDev?.properties?.[pKey]
                            updateVariable(row.id, { parameter: pKey, unit: spec?.unit ?? '' })
                          }}
                        >
                          <option value="">{pt('ies.planning.choose')}</option>
                          {missingProp || (missingDevice && row.parameter) ? (
                            <option value={row.parameter}>{`${row.parameter} (${zh ? '当前引用' : 'current'})`}</option>
                          ) : null}
                          {propsList
                            .filter(([k]) => k === row.parameter || !occupiedByOthers.has(k))
                            .map(([k, spec]) => (
                              <option key={k} value={k}>
                                {propertyDisplayLabel(k, spec, zh)}
                              </option>
                            ))}
                        </Select>
                      </FormField>

                      <FormField
                        label={zh ? '最小装机规模（留空默认 0）' : 'Min Capacity (default 0)'}
                        htmlFor={`planning-var-lower-${row.id}`}
                        semantics={domainSemantics(platformSemantics, 'planning', 'lower_bound')}
                      >
                        <Input
                          id={`planning-var-lower-${row.id}`}
                          value={row.lower_bound}
                          placeholder="0"
                          onChange={(e) => updateVariable(row.id, { lower_bound: e.target.value })}
                        />
                      </FormField>

                      <FormField
                        label={zh ? '最大允许规模（无上限可留空）' : 'Max Capacity (optional)'}
                        htmlFor={`planning-var-upper-${row.id}`}
                        semantics={domainSemantics(platformSemantics, 'planning', 'upper_bound')}
                      >
                        <Input
                          id={`planning-var-upper-${row.id}`}
                          value={row.upper_bound}
                          placeholder={zh ? '无上限可留空' : 'Leave blank if unbounded'}
                          onChange={(e) => updateVariable(row.id, { upper_bound: e.target.value })}
                        />
                      </FormField>
                    </div>
                  </div>
                )
              })}
              <div className="ies-mt-3">
                <Button variant="secondary" onClick={addVariableRow}>
                  {pt('ies.planning.add_variable')}
                </Button>
              </div>
            </Card>

            {/* 3.3 规划约束 */}
            <Card title={pt('ies.planning.constraints')}>
              <p className="ies-text-secondary ies-mb-2">
                {zh
                  ? '系统母线能量平衡、设备出力物理边界与财税折旧规则已自动生效；仅在存在额外投资预算、购能限额或装机配比红线时按需添加。'
                  : 'Energy balance, device physical limits, and tax/depreciation rules apply automatically; add constraints only for extra budget, purchase, or sizing limits.'}
              </p>

              {constraints.map((row) => {
                const seq = constraintSeqMap.get(row.id) ?? 1
                const title = `${constraintUiLabel(row.uiKind, zh)} #${seq}`
                const isCustom = row.uiKind.startsWith('custom_')

                return (
                  <div key={row.id} className="ies-item-divider">
                    <div className="ies-flex ies-flex--between ies-mb-2">
                      <div className="ies-flex" style={{ gap: 'var(--ies-space-2)', alignItems: 'center' }}>
                        <strong>{title}</strong>
                        <label className="ies-flex" style={{ gap: 4, alignItems: 'center', fontSize: 13 }}>
                          <input
                            type="checkbox"
                            checked={row.enabled}
                            onChange={(e) => updateConstraint(row.id, { enabled: e.target.checked })}
                          />
                          <span>{row.enabled ? pt('ies.planning.enabled') : pt('ies.planning.disabled')}</span>
                        </label>
                      </div>
                      <Button
                        size="sm"
                        variant="danger-outline"
                        onClick={() => setConstraints((current) => current.filter((x) => x.id !== row.id))}
                      >
                        {pt('ies.planning.remove')}
                      </Button>
                    </div>

                    {row.uiKind === 'capex_limit' || row.uiKind === 'purchase_limit' ? (
                      <div className="ies-stack" style={{ gap: 'var(--ies-space-2)' }}>
                        <div className="ies-flex ies-flex--wrap" style={{ gap: 'var(--ies-space-2)' }}>
                          {(row.uiKind === 'capex_limit' ? capexTerms : purchaseTerms).map((item) => {
                            const checked = (row.selectedTerms ?? []).includes(item.term)
                            return (
                              <label key={item.term} className="ies-flex" style={{ gap: 6, alignItems: 'center', fontSize: 13 }}>
                                <input
                                  type="checkbox"
                                  checked={checked}
                                  onChange={() => {
                                    const prev = row.selectedTerms ?? []
                                    const next = checked ? prev.filter((t) => t !== item.term) : [...prev, item.term]
                                    updateConstraint(row.id, { selectedTerms: next })
                                  }}
                                />
                                <span>{item.portName ? `${item.deviceName}.${item.portName}` : item.deviceName}</span>
                              </label>
                            )
                          })}
                        </div>
                        <div className="ies-flex" style={{ gap: 'var(--ies-space-2)', alignItems: 'center' }}>
                          <span>≤</span>
                          <Input
                            aria-label={zh ? '上限金额' : 'Limit amount'}
                            value={row.amount ?? ''}
                            placeholder={zh ? '输入上限金额' : 'Enter limit'}
                            style={{ width: 160 }}
                            onChange={(e) => updateConstraint(row.id, { amount: e.target.value })}
                          />
                          <Badge size="sm" variant="neutral" label={currency} />
                        </div>
                      </div>
                    ) : null}

                    {row.uiKind === 'scale_sum' ? (
                      <div className="ies-stack" style={{ gap: 'var(--ies-space-2)' }}>
                        <p className="ies-text-secondary" style={{ fontSize: 12, margin: 0 }}>
                          {zh
                            ? '勾选参与合计的待优化规模（来自上方「待优化规模」列表，同量纲可多选，勾选后限额自动沿用所选单位）：'
                            : 'Select scales to sum (from Optimization Scales above; same dimension, limit unit follows selection):'}
                        </p>
                        <div className="ies-flex ies-flex--wrap" style={{ gap: 'var(--ies-space-2)' }}>
                          {variables.map((v, vIdx) => {
                            const selected = row.selectedTerms ?? []
                            const checked = selected.includes(v.name)
                            const firstVar = selected.length > 0 ? variables.find((x) => x.name === selected[0]) : undefined
                            const incompatible = Boolean(
                              !checked
                              && firstVar
                              && roughUnitDimension(firstVar.unit) !== roughUnitDimension(v.unit),
                            )
                            return (
                              <label key={v.name} className="ies-flex" style={{ gap: 6, alignItems: 'center', fontSize: 13, opacity: incompatible ? 0.5 : 1 }}>
                                <input
                                  type="checkbox"
                                  checked={checked}
                                  disabled={incompatible}
                                  onChange={() => {
                                    const next = checked ? selected.filter((t) => t !== v.name) : [...selected, v.name]
                                    updateConstraint(row.id, { selectedTerms: next })
                                  }}
                                />
                                <span>{formatScaleVarLabel(v, vIdx)}</span>
                              </label>
                            )
                          })}
                        </div>
                        <div className="ies-flex" style={{ gap: 'var(--ies-space-2)', alignItems: 'center' }}>
                          <Select
                            aria-label={zh ? '比较符号' : 'Operator'}
                            value={row.op ?? '<='}
                            onChange={(e) => updateConstraint(row.id, { op: e.target.value as '<=' | '>=' })}
                          >
                            <option value="<=">≤</option>
                            <option value=">=">≥</option>
                          </Select>
                          <Input
                            aria-label={zh ? '限额数值' : 'Limit value'}
                            value={row.amount ?? ''}
                            placeholder={zh ? '输入限额数值' : 'Enter limit'}
                            style={{ width: 160 }}
                            onChange={(e) => updateConstraint(row.id, { amount: e.target.value })}
                          />
                          {(() => {
                            const firstVar = variables.find((v) => v.name === (row.selectedTerms ?? [])[0])
                            if (!firstVar) {
                              return (
                                <span className="ies-text-secondary" style={{ fontSize: 12 }}>
                                  {zh ? '（勾选规模后显示单位）' : '(unit follows selected scale)'}
                                </span>
                              )
                            }
                            return firstVar.unit && firstVar.unit !== '1' ? (
                              <Badge size="sm" variant="neutral" label={firstVar.unit} />
                            ) : null
                          })()}
                        </div>
                      </div>
                    ) : null}

                    {row.uiKind === 'scale_ratio' ? (
                      <div className="ies-stack" style={{ gap: 'var(--ies-space-2)' }}>
                        <p className="ies-text-secondary" style={{ fontSize: 12, margin: 0 }}>
                          {zh
                            ? '仅列出上方「待优化规模」中已添加的设备规模；如需约束其他设备，请先在上方添加规划变量。'
                            : 'Lists scales declared under Optimization Scales above; add more planning variables above if needed.'}
                        </p>
                        <div className="ies-flex ies-flex--wrap" style={{ gap: 'var(--ies-space-2)', alignItems: 'center' }}>
                          <Select
                            aria-label={zh ? '规模 A' : 'Scale A'}
                            value={row.varA ?? ''}
                            onChange={(e) => {
                              const nextA = e.target.value
                              const varAObj = variables.find((x) => x.name === nextA)
                              const varBObj = variables.find((x) => x.name === row.varB)
                              const keepB = !varAObj || !varBObj
                                || roughUnitDimension(varAObj.unit) === roughUnitDimension(varBObj.unit)
                                || (roughUnitDimension(varAObj.unit) === 'energy' && roughUnitDimension(varBObj.unit) === 'power')
                              updateConstraint(row.id, keepB ? { varA: nextA } : { varA: nextA, varB: '' })
                            }}
                          >
                            <option value="">{zh ? '选择规模 A' : 'Select Scale A'}</option>
                            {variables.map((v, vIdx) => (
                              <option key={v.name} value={v.name}>
                                {formatScaleVarLabel(v, vIdx)}
                              </option>
                            ))}
                          </Select>
                          <Select
                            aria-label={zh ? '比较符号' : 'Operator'}
                            value={row.op ?? '>='}
                            onChange={(e) => updateConstraint(row.id, { op: e.target.value as '<=' | '>=' | '==' })}
                          >
                            <option value=">=">≥</option>
                            <option value="<=">≤</option>
                            <option value="==">=</option>
                          </Select>
                          <Input
                            aria-label={zh ? '配比系数' : 'Ratio factor'}
                            value={row.factor ?? ''}
                            placeholder="2"
                            style={{ width: 90 }}
                            onChange={(e) => updateConstraint(row.id, { factor: e.target.value })}
                          />
                          <span>×</span>
                          <Select
                            aria-label={zh ? '规模 B' : 'Scale B'}
                            value={row.varB ?? ''}
                            onChange={(e) => updateConstraint(row.id, { varB: e.target.value })}
                          >
                            <option value="">{zh ? '选择规模 B' : 'Select Scale B'}</option>
                            {variables.map((v, vIdx) => {
                              const varAObj = variables.find((x) => x.name === row.varA)
                              const dimA = varAObj ? roughUnitDimension(varAObj.unit) : ''
                              const dimB = roughUnitDimension(v.unit)
                              const compatible = !varAObj || dimA === dimB || (dimA === 'energy' && dimB === 'power')
                              return (
                                <option key={v.name} value={v.name} disabled={!compatible}>
                                  {formatScaleVarLabel(v, vIdx)}
                                </option>
                              )
                            })}
                          </Select>
                        </div>
                      </div>
                    ) : null}

                    {row.uiKind === 'port_limit' ? (
                      <div className="ies-flex ies-flex--wrap" style={{ gap: 'var(--ies-space-2)', alignItems: 'center' }}>
                        <Select
                          aria-label={zh ? '选择设备' : 'Select device'}
                          value={row.deviceRef ?? ''}
                          onChange={(e) => updateConstraint(row.id, { deviceRef: e.target.value, portName: '' })}
                        >
                          <option value="">{zh ? '选择设备' : 'Select device'}</option>
                          {devices.filter((d) => connectableFlowPorts(d).length > 0).map((d) => (
                            <option key={d.ref} value={d.ref}>{d.display_name}</option>
                          ))}
                        </Select>
                        <Select
                          aria-label={zh ? '选择端口' : 'Select port'}
                          value={row.portName ?? ''}
                          disabled={!row.deviceRef}
                          onChange={(e) => updateConstraint(row.id, { portName: e.target.value })}
                        >
                          <option value="">{zh ? '选择端口' : 'Select port'}</option>
                          {(row.deviceRef && deviceByRef.get(row.deviceRef)
                            ? connectableFlowPorts(deviceByRef.get(row.deviceRef)!)
                            : []
                          ).map(([pName, spec]) => (
                            <option key={pName} value={pName}>
                              {`${pName}${spec.unit ? ` (${spec.unit})` : ''}`}
                            </option>
                          ))}
                        </Select>
                        <Select
                          aria-label={zh ? '比较符号' : 'Operator'}
                          value={row.op ?? '<='}
                          onChange={(e) => updateConstraint(row.id, { op: e.target.value as '<=' | '>=' })}
                        >
                          <option value="<=">≤</option>
                          <option value=">=">≥</option>
                        </Select>
                        <Input
                          aria-label={zh ? '限值' : 'Limit value'}
                          value={row.amount ?? ''}
                          placeholder={zh ? '输入实时限值' : 'Enter limit'}
                          style={{ width: 140 }}
                          onChange={(e) => updateConstraint(row.id, { amount: e.target.value })}
                        />
                        {(() => {
                          const pUnit = row.deviceRef && row.portName
                            ? deviceByRef.get(row.deviceRef)?.interfaces?.[row.portName]?.unit
                            : undefined
                          return pUnit && pUnit !== '1' ? <Badge size="sm" variant="neutral" label={pUnit} /> : null
                        })()}
                      </div>
                    ) : null}

                    {row.uiKind === 'custom_period' ? (
                      <div style={{ display: 'flex', flexDirection: 'column', gap: 'var(--ies-space-3)' }}>
                        <FormField
                          label={zh ? '分期作用域' : 'Period Scope'}
                          htmlFor={`planning-con-scope-${row.id}`}
                        >
                          <Select
                            id={`planning-con-scope-${row.id}`}
                            value={row.scope ?? ''}
                            onChange={(e) => {
                              const val = e.target.value as PlanningPeriodScope | ''
                              updateConstraint(row.id, { scope: val || undefined })
                            }}
                          >
                            <option value="">{zh ? '全运营期（单条标量）' : 'Full Horizon (Single Scalar)'}</option>
                            <option value="each_operation_year">{zh ? '逐运营年（each_operation_year）' : 'Each Operation Year (each_operation_year)'}</option>
                            <option value="each_tax_month">{zh ? '逐税务月（each_tax_month）' : 'Each Tax Month (each_tax_month)'}</option>
                          </Select>
                        </FormField>

                        <div style={{ display: 'flex', flexDirection: 'column', gap: 'var(--ies-space-2)' }}>
                          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                            <strong style={{ fontSize: '0.875rem' }}>
                              {zh ? '物理量引用（references）' : 'Physical References'}
                            </strong>
                            <Button
                              size="sm"
                              variant="secondary"
                              onClick={() => {
                                const existing = (row.references ?? {}) as Record<string, PlanningPeriodReferenceDto>
                                const alias = allocateUniqueKey('q', [...variables.map((v) => v.name), ...Object.keys(existing)])
                                const firstDev = devices[0]
                                const firstPort = firstDev
                                  ? Object.entries(firstDev.interfaces ?? {}).find(
                                      ([, spec]) => spec.type === 'in' || spec.type === 'out',
                                    )?.[0] ?? ''
                                  : ''
                                const newRef: PlanningPeriodReferenceDto = {
                                  kind: 'device_flow',
                                  instance: firstDev ? (firstDev.ref ?? firstDev.name) : '',
                                  interface: firstPort,
                                  aggregation: 'integrate',
                                }
                                updateConstraint(row.id, {
                                  references: { ...existing, [alias]: newRef },
                                })
                              }}
                            >
                              {zh ? '+ 添加引用' : '+ Add Reference'}
                            </Button>
                          </div>

                          {Object.entries((row.references ?? {}) as Record<string, PlanningPeriodReferenceDto>).map(
                            ([alias, ref]) => {
                              const refsMap = (row.references ?? {}) as Record<string, PlanningPeriodReferenceDto>
                              const replaceRef = (nextRef: PlanningPeriodReferenceDto) => {
                                updateConstraint(row.id, {
                                  references: { ...refsMap, [alias]: nextRef },
                                })
                              }
                              const renameAlias = (nextAlias: string) => {
                                const clean = nextAlias.trim()
                                if (!clean || clean === alias || Object.hasOwn(refsMap, clean)) return
                                const nextMap: Record<string, PlanningPeriodReferenceDto> = {}
                                for (const [k, v] of Object.entries(refsMap)) {
                                  nextMap[k === alias ? clean : k] = v
                                }
                                updateConstraint(row.id, { references: nextMap })
                              }
                              const removeRef = () => {
                                const nextMap = { ...refsMap }
                                delete nextMap[alias]
                                updateConstraint(row.id, {
                                  references: Object.keys(nextMap).length > 0 ? nextMap : undefined,
                                })
                              }
                              const targetDev =
                                'instance' in ref
                                  ? devices.find((d) => (d.ref ?? d.name) === ref.instance)
                                  : undefined
                              const unidirPorts = targetDev
                                ? Object.entries(targetDev.interfaces ?? {}).filter(
                                    ([, spec]) => spec.type === 'in' || spec.type === 'out',
                                  )
                                : []
                              const devVars = targetDev
                                ? Object.keys(
                                    ((targetDev as unknown as { equations?: { variables?: Record<string, unknown> } })
                                      .equations?.variables) ?? {},
                                  )
                                : []
                              const devProps = targetDev ? Object.keys(targetDev.properties ?? {}) : []
                              const factorKind =
                                'factor' in ref && ref.factor ? ref.factor.kind : 'none'

                              return (
                                <div
                                  key={alias}
                                  style={{
                                    border: '1px solid var(--ies-color-border)',
                                    borderRadius: 'var(--ies-radius-sm)',
                                    padding: 'var(--ies-space-2)',
                                    display: 'flex',
                                    flexDirection: 'column',
                                    gap: 'var(--ies-space-2)',
                                  }}
                                >
                                  <div style={{ display: 'flex', flexWrap: 'wrap', gap: 'var(--ies-space-2)', alignItems: 'center' }}>
                                    <Input
                                      aria-label={zh ? '引用别名' : 'Reference alias'}
                                      style={{ width: '110px' }}
                                      defaultValue={alias}
                                      onBlur={(e) => renameAlias(e.target.value)}
                                    />
                                    <Select
                                      aria-label={zh ? '引用类型' : 'Reference kind'}
                                      style={{ width: 'auto', minWidth: '150px' }}
                                      value={ref.kind}
                                      onChange={(e) => {
                                        const nextKind = e.target.value as PlanningPeriodReferenceDto['kind']
                                        const firstDev = devices[0]
                                        const inst = firstDev ? (firstDev.ref ?? firstDev.name) : ''
                                        if (nextKind === 'device_flow') {
                                          const p = firstDev
                                            ? Object.entries(firstDev.interfaces ?? {}).find(
                                                ([, s]) => s.type === 'in' || s.type === 'out',
                                              )?.[0] ?? ''
                                            : ''
                                          replaceRef({ kind: 'device_flow', instance: inst, interface: p, aggregation: 'integrate' })
                                        } else if (nextKind === 'device_variable') {
                                          replaceRef({ kind: 'device_variable', instance: inst, variable: '', aggregation: 'end' })
                                        } else if (nextKind === 'system_quantity') {
                                          replaceRef({ kind: 'system_quantity', block: '', variable: '', aggregation: 'integrate' })
                                        } else {
                                          const prop = firstDev ? Object.keys(firstDev.properties ?? {})[0] ?? '' : ''
                                          replaceRef({ kind: 'device_property', instance: inst, property: prop })
                                        }
                                      }}
                                    >
                                      <option value="device_flow">{zh ? '设备单向端口 (device_flow)' : 'Device Port (device_flow)'}</option>
                                      <option value="device_variable">{zh ? '设备内部/状态变量 (device_variable)' : 'Device Variable (device_variable)'}</option>
                                      <option value="system_quantity">{zh ? '系统方程变量 (system_quantity)' : 'System Quantity (system_quantity)'}</option>
                                      <option value="device_property">{zh ? '设备标量属性 (device_property)' : 'Device Property (device_property)'}</option>
                                    </Select>

                                    {'instance' in ref ? (
                                      <Select
                                        aria-label={zh ? '设备实例' : 'Device instance'}
                                        style={{ width: 'auto', minWidth: '140px' }}
                                        value={ref.instance}
                                        onChange={(e) => replaceRef({ ...ref, instance: e.target.value })}
                                      >
                                        <option value="">{zh ? '选择设备…' : 'Select device…'}</option>
                                        {devices.map((d) => {
                                          const dRef = d.ref ?? d.name
                                          return (
                                            <option key={dRef} value={dRef}>
                                              {d.name} ({dRef})
                                            </option>
                                          )
                                        })}
                                      </Select>
                                    ) : null}

                                    {ref.kind === 'device_flow' ? (
                                      <Select
                                        aria-label={zh ? '单向端口' : 'Port'}
                                        style={{ width: 'auto', minWidth: '130px' }}
                                        value={ref.interface}
                                        onChange={(e) => replaceRef({ ...ref, interface: e.target.value })}
                                      >
                                        <option value="">{zh ? '选择端口…' : 'Select port…'}</option>
                                        {unidirPorts.map(([pname, pspec]) => (
                                          <option key={pname} value={pname}>
                                            {pname} ({pspec.unit})
                                          </option>
                                        ))}
                                      </Select>
                                    ) : null}

                                    {ref.kind === 'device_variable' ? (
                                      devVars.length > 0 ? (
                                        <Select
                                          aria-label={zh ? '设备变量' : 'Device variable'}
                                          style={{ width: 'auto', minWidth: '140px' }}
                                          value={ref.variable}
                                          onChange={(e) => replaceRef({ ...ref, variable: e.target.value })}
                                        >
                                          <option value="">{zh ? '选择变量…' : 'Select variable…'}</option>
                                          {devVars.map((vn) => (
                                            <option key={vn} value={vn}>{vn}</option>
                                          ))}
                                        </Select>
                                      ) : (
                                        <Input
                                          aria-label={zh ? '设备变量' : 'Device variable'}
                                          style={{ width: '140px' }}
                                          placeholder={zh ? '变量名 (如 stored_energy)' : 'Variable (e.g. stored_energy)'}
                                          value={ref.variable}
                                          onChange={(e) => replaceRef({ ...ref, variable: e.target.value })}
                                        />
                                      )
                                    ) : null}

                                    {ref.kind === 'system_quantity' ? (
                                      <>
                                        <Input
                                          aria-label={zh ? '系统方程块' : 'System block'}
                                          style={{ width: '130px' }}
                                          placeholder={zh ? '方程块 ID' : 'Block ID'}
                                          value={ref.block}
                                          onChange={(e) => replaceRef({ ...ref, block: e.target.value })}
                                        />
                                        <Input
                                          aria-label={zh ? '系统变量' : 'System variable'}
                                          style={{ width: '130px' }}
                                          placeholder={zh ? '变量名' : 'Variable'}
                                          value={ref.variable}
                                          onChange={(e) => replaceRef({ ...ref, variable: e.target.value })}
                                        />
                                      </>
                                    ) : null}

                                    {ref.kind === 'device_property' ? (
                                      <Select
                                        aria-label={zh ? '设备属性' : 'Device property'}
                                        style={{ width: 'auto', minWidth: '140px' }}
                                        value={ref.property}
                                        onChange={(e) => replaceRef({ ...ref, property: e.target.value })}
                                      >
                                        <option value="">{zh ? '选择属性…' : 'Select property…'}</option>
                                        {devProps.map((pn) => (
                                          <option key={pn} value={pn}>{pn}</option>
                                        ))}
                                      </Select>
                                    ) : null}

                                    {ref.kind !== 'device_property' ? (
                                      <Select
                                        aria-label={zh ? '聚合方式' : 'Aggregation'}
                                        style={{ width: 'auto', minWidth: '120px' }}
                                        value={ref.aggregation ?? 'integrate'}
                                        onChange={(e) => {
                                          const agg = e.target.value as 'integrate' | 'sum' | 'initial' | 'end'
                                          if (ref.kind === 'device_flow') {
                                            replaceRef({ ...ref, aggregation: agg as 'integrate' | 'sum' })
                                          } else {
                                            const next = { ...ref, aggregation: agg }
                                            if (agg === 'initial' || agg === 'end') {
                                              delete next.factor
                                            }
                                            replaceRef(next)
                                          }
                                        }}
                                      >
                                        <option value="integrate">{zh ? '积分 (integrate)' : 'Integrate'}</option>
                                        <option value="sum">{zh ? '求和 (sum)' : 'Sum'}</option>
                                        {ref.kind !== 'device_flow' ? (
                                          <>
                                            <option value="initial">{zh ? '期初状态 (initial)' : 'Period Initial'}</option>
                                            <option value="end">{zh ? '期末状态 (end)' : 'Period End'}</option>
                                          </>
                                        ) : null}
                                      </Select>
                                    ) : null}

                                    <Button size="sm" variant="ghost" onClick={removeRef}>
                                      {zh ? '移除' : 'Remove'}
                                    </Button>
                                  </div>

                                  {ref.kind !== 'device_property' &&
                                  (ref.aggregation === undefined ||
                                    ref.aggregation === 'integrate' ||
                                    ref.aggregation === 'sum') ? (
                                    <div style={{ display: 'flex', flexWrap: 'wrap', gap: 'var(--ies-space-2)', alignItems: 'center' }}>
                                      <span style={{ fontSize: '0.8rem', color: 'var(--ies-color-text-muted)' }}>
                                        {zh ? '加权因子：' : 'Weight factor:'}
                                      </span>
                                      <Select
                                        aria-label={zh ? '加权因子类型' : 'Weight factor kind'}
                                        style={{ width: 'auto', minWidth: '140px' }}
                                        value={factorKind}
                                        onChange={(e) => {
                                          const fk = e.target.value
                                          if (fk === 'none') {
                                            const next = { ...ref }
                                            delete next.factor
                                            replaceRef(next)
                                          } else if (fk === 'constant') {
                                            replaceRef({
                                              ...ref,
                                              factor: { kind: 'constant', value: 1, unit: '1' },
                                            })
                                          } else if (fk === 'data_full') {
                                            replaceRef({
                                              ...ref,
                                              factor: { kind: 'data_full', dataset_id: 1, column: '' },
                                            })
                                          }
                                        }}
                                      >
                                        <option value="none">{zh ? '无因子（×1）' : 'None (×1)'}</option>
                                        <option value="constant">{zh ? '常值因子 (constant)' : 'Constant Factor'}</option>
                                        <option value="data_full">{zh ? '动态因子列 (data_full)' : 'Dynamic Column (data_full)'}</option>
                                      </Select>

                                      {'factor' in ref && ref.factor?.kind === 'constant' ? (
                                        <>
                                          <Input
                                            aria-label={zh ? '因子数值' : 'Factor value'}
                                            type="number"
                                            step="any"
                                            style={{ width: '110px' }}
                                            value={String(ref.factor.value)}
                                            onChange={(e) => {
                                              const num = Number(e.target.value)
                                              if (Number.isFinite(num)) {
                                                replaceRef({
                                                  ...ref,
                                                  factor: {
                                                    kind: 'constant',
                                                    value: num,
                                                    unit: ref.factor!.kind === 'constant' ? ref.factor!.unit : '1',
                                                  },
                                                })
                                              }
                                            }}
                                          />
                                          <Input
                                            aria-label={zh ? '因子单位' : 'Factor unit'}
                                            style={{ width: '130px' }}
                                            placeholder={zh ? '单位 (如 kgCO2/kWh)' : 'Unit (e.g. kgCO2/kWh)'}
                                            value={ref.factor.unit}
                                            onChange={(e) =>
                                              replaceRef({
                                                ...ref,
                                                factor: {
                                                  kind: 'constant',
                                                  value: ref.factor!.kind === 'constant' ? ref.factor!.value : 1,
                                                  unit: e.target.value,
                                                },
                                              })
                                            }
                                          />
                                        </>
                                      ) : null}

                                      {'factor' in ref && ref.factor?.kind === 'data_full' ? (
                                        <>
                                          <Input
                                            aria-label={zh ? '数据集 ID' : 'Dataset ID'}
                                            type="number"
                                            min={1}
                                            style={{ width: '110px' }}
                                            placeholder="dataset_id"
                                            value={ref.factor.dataset_id !== undefined ? String(ref.factor.dataset_id) : ''}
                                            onChange={(e) => {
                                              const num = Number.parseInt(e.target.value, 10)
                                              replaceRef({
                                                ...ref,
                                                factor: {
                                                  ...ref.factor!,
                                                  kind: 'data_full',
                                                  dataset_id: Number.isFinite(num) && num >= 1 ? num : undefined,
                                                },
                                              })
                                            }}
                                          />
                                          <Input
                                            aria-label={zh ? '列名' : 'Column'}
                                            style={{ width: '140px' }}
                                            placeholder={zh ? '列名 (column)' : 'Column name'}
                                            value={ref.factor.column ?? ''}
                                            onChange={(e) =>
                                              replaceRef({
                                                ...ref,
                                                factor: { ...ref.factor!, kind: 'data_full', column: e.target.value },
                                              })
                                            }
                                          />
                                        </>
                                      ) : null}
                                    </div>
                                  ) : null}
                                </div>
                              )
                            },
                          )}
                        </div>

                        <FormField label={pt('ies.planning.expression')} htmlFor={`planning-con-expression-${row.id}`} required>
                          <Textarea
                            id={`planning-con-expression-${row.id}`}
                            className="ies-code-textarea"
                            value={row.expression}
                            placeholder={zh ? '例：q1 <= 500 t 或 e_end >= e_init' : 'e.g. q1 <= 500 t or e_end >= e_init'}
                            onChange={(e) => updateConstraint(row.id, { expression: e.target.value })}
                            onSelect={(e) => { conRangesRef.current[row.id] = [e.currentTarget.selectionStart ?? 0, e.currentTarget.selectionEnd ?? 0] }}
                            onClick={(e) => { conRangesRef.current[row.id] = [e.currentTarget.selectionStart ?? 0, e.currentTarget.selectionEnd ?? 0] }}
                            onKeyUp={(e) => { conRangesRef.current[row.id] = [e.currentTarget.selectionStart ?? 0, e.currentTarget.selectionEnd ?? 0] }}
                            onBlur={(e) => { conRangesRef.current[row.id] = [e.currentTarget.selectionStart ?? 0, e.currentTarget.selectionEnd ?? 0] }}
                            rows={2}
                          />
                        </FormField>

                        <div style={{ display: 'flex', flexWrap: 'wrap', gap: 'var(--ies-space-1)', alignItems: 'center' }}>
                          <span style={{ fontSize: '0.8rem', color: 'var(--ies-color-text-muted)' }}>
                            {zh ? '点击插入别名：' : 'Insert alias:'}
                          </span>
                          {Object.keys(row.references ?? {}).map((alias) => (
                            <Button
                              key={alias}
                              size="sm"
                              variant="ghost"
                              onClick={() => {
                                const { next, caret } = insertAtCursor(
                                  row.expression,
                                  alias,
                                  conRangesRef.current[row.id] ?? null,
                                )
                                conRangesRef.current[row.id] = [caret, caret]
                                updateConstraint(row.id, { expression: next })
                              }}
                            >
                              {alias}
                            </Button>
                          ))}
                        </div>
                      </div>
                    ) : null}

                    {isCustom && row.uiKind !== 'custom_period' ? (
                      <>
                        <FormField label={pt('ies.planning.expression')} htmlFor={`planning-con-expression-${row.id}`} required>
                          <Textarea
                            id={`planning-con-expression-${row.id}`}
                            className="ies-code-textarea"
                            value={row.expression}
                            onChange={(e) => updateConstraint(row.id, { expression: e.target.value })}
                            onSelect={(e) => { conRangesRef.current[row.id] = [e.currentTarget.selectionStart ?? 0, e.currentTarget.selectionEnd ?? 0] }}
                            onClick={(e) => { conRangesRef.current[row.id] = [e.currentTarget.selectionStart ?? 0, e.currentTarget.selectionEnd ?? 0] }}
                            onKeyUp={(e) => { conRangesRef.current[row.id] = [e.currentTarget.selectionStart ?? 0, e.currentTarget.selectionEnd ?? 0] }}
                            onBlur={(e) => { conRangesRef.current[row.id] = [e.currentTarget.selectionStart ?? 0, e.currentTarget.selectionEnd ?? 0] }}
                            rows={2}
                          />
                        </FormField>
                        <ExpressionVariablePicker
                          scope={
                            row.uiKind === 'custom_step'
                              ? 'step_relation'
                              : row.uiKind === 'custom_amount'
                                ? 'amount_relation'
                                : 'scalar_constraint'
                          }
                          devices={devices}
                          variables={variables}
                          currency={currency}
                          zh={zh}
                          existingReferences={row.references as Record<string, unknown> | undefined}
                          onInsert={(token, addedRef) => {
                            const { next, caret } = insertAtCursor(
                              row.expression,
                              token,
                              conRangesRef.current[row.id] ?? null,
                            )
                            conRangesRef.current[row.id] = [caret, caret]
                            const nextRefs = addedRef
                              ? { ...(row.references ?? {}), [addedRef.alias]: { instance: addedRef.instance, interface: addedRef.iface } }
                              : row.references
                            updateConstraint(row.id, { expression: next, references: nextRefs })
                            requestAnimationFrame(() => {
                              const el = document.getElementById(`planning-con-expression-${row.id}`) as HTMLTextAreaElement | null
                              if (!el) return
                              el.focus()
                              try {
                                el.setSelectionRange(caret, caret)
                              } catch {
                                // ignore unsupported selection
                              }
                            })
                          }}
                        />
                        {row.uiKind === 'custom_amount' ? (
                          <p className="ies-text-note">{pt('ies.planning.amount_references_hint')}</p>
                        ) : null}
                      </>
                    ) : null}
                  </div>
                )
              })}

              <div
                style={{
                  marginTop: 'var(--ies-space-4)',
                  paddingTop: 'var(--ies-space-3)',
                  borderTop: '1px solid var(--ies-color-border)',
                  display: 'flex',
                  flexWrap: 'wrap',
                  gap: 'var(--ies-space-2)',
                  alignItems: 'center',
                }}
              >
                {pickerMode === 'common' ? (
                  <>
                    <Select
                      aria-label={zh ? '选择常用工程约束类型' : 'Common constraint type'}
                      style={{ width: 'auto', minWidth: '210px' }}
                      value=""
                      onChange={(e) => {
                        const kind = e.target.value as ConstraintUiKind | ''
                        if (!kind) return
                        addConstraintRow(kind)
                        setPickerMode(null)
                      }}
                    >
                      <option value="">{zh ? '请选择常用工程约束类型…' : 'Select engineering constraint type…'}</option>
                      <option value="capex_limit">{constraintUiLabel('capex_limit', zh)}</option>
                      <option value="purchase_limit">{constraintUiLabel('purchase_limit', zh)}</option>
                      <option value="scale_sum">{constraintUiLabel('scale_sum', zh)}</option>
                      <option value="scale_ratio">{constraintUiLabel('scale_ratio', zh)}</option>
                      <option value="port_limit">{constraintUiLabel('port_limit', zh)}</option>
                    </Select>
                    <Button size="sm" variant="ghost" onClick={() => setPickerMode(null)}>
                      {zh ? '取消' : 'Cancel'}
                    </Button>
                  </>
                ) : (
                  <Button variant="secondary" onClick={() => setPickerMode('common')}>
                    {zh ? '+ 添加常用工程约束' : '+ Add Engineering Constraint'}
                  </Button>
                )}

                {pickerMode === 'custom' ? (
                  <>
                    <Select
                      aria-label={zh ? '选择高级自定义约束作用域' : 'Advanced constraint scope'}
                      style={{ width: 'auto', minWidth: '210px' }}
                      value=""
                      onChange={(e) => {
                        const kind = e.target.value as ConstraintUiKind | ''
                        if (!kind) return
                        addConstraintRow(kind)
                        setPickerMode(null)
                      }}
                    >
                      <option value="">{zh ? '请选择高级自定义约束作用域…' : 'Select custom constraint scope…'}</option>
                      <option value="custom_scalar">{constraintUiLabel('custom_scalar', zh)}</option>
                      <option value="custom_step">{constraintUiLabel('custom_step', zh)}</option>
                      <option value="custom_amount">{constraintUiLabel('custom_amount', zh)}</option>
                      <option value="custom_period">{constraintUiLabel('custom_period', zh)}</option>
                    </Select>
                    <Button size="sm" variant="ghost" onClick={() => setPickerMode(null)}>
                      {zh ? '取消' : 'Cancel'}
                    </Button>
                  </>
                ) : (
                  <Button variant="secondary" onClick={() => setPickerMode('custom')}>
                    {zh ? '+ 添加高级自定义约束' : '+ Add Custom Constraint'}
                  </Button>
                )}
              </div>
            </Card>
          </>
        )}
      </fieldset>
      <SystemEquationsEditor key={projectId} projectId={projectId} />
    </div>
  )
}
