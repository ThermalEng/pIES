/**
 * 宿主项目只读历史封存证据与算后评价配置面板（ADR-0026 / Slice 3B.1）。
 *
 * - 当项目包导入干净实例（无本地 Task 记录）时，可直接从此面板打开并查看
 *   全部已封存的单任务与跨项目增量评价报告（只读，不伪造本地 Task）。
 * - 同步支持创建/编辑宿主项目算后评价配置、触发反应式增量重算、切换历史修订，
 *   并通过 EvaluationReportSection 查看值封存算后评价报告。
 */

import { useCallback, useEffect, useMemo, useState } from 'react'
import {
  Alert,
  Badge,
  Button,
  Card,
  FormField,
  Input,
  Select,
  Table,
  TBody,
  TD,
  Textarea,
  TH,
  THead,
  TR,
} from '../../components/ui'
import { useI18n } from '../../i18n'
import type { EvaluationReportBlock } from '../../types'
import {
  getImportedEvidence,
  getPostSolveEvidence,
  getSensitivityTargets,
  listImportedEvidence,
  listPostSolveEvaluations,
  listPostSolveRevisions,
  listSelectablePostSolveTasks,
  savePostSolveEvaluation,
} from './api'
import type {
  ImportedEvidenceDetail,
  ImportedEvidenceSummary,
  PostSolveConfigListItem,
  PostSolveEvidenceDetail,
  PostSolveRevisionItem,
  SelectablePostSolveTask,
  SensitivityTargetsResponse,
} from './api'
import { EvaluationReportSection } from './EvaluationReportView'

export interface HostEvidencePanelTaskOption {
  id: number
  label: string
}

export interface HostEvidencePanelEvaluatorOption {
  ref: string
  label: string
}

interface ConfigFormState {
  configId: number | null
  name: string
  evaluatorRef: string
  candidateTaskId: string
  baselineTaskId: string
  candidateOriginalTaskId: string | null
  candidateEvidencePackageId: number | null
  baselineOriginalTaskId: string | null
  baselineEvidencePackageId: number | null
  parametersText: string
}

interface CarrierPerturbationDraft {
  carrier: string
  deltasText: string
  raw?: Record<string, unknown>
}

interface ItemPerturbationDraft {
  slot: 'candidate' | 'baseline'
  kind: 'construction' | 'maintenance' | 'energy_tariff' | 'max_capacity' | 'port'
  instanceId: string
  itemOrInterfaceId: string
  property: string
  deltasText: string
  raw?: Record<string, unknown>
}

interface BreakevenTargetDraft {
  kind: 'unit_price' | 'total_price' | 'subsidy' | 'peak_valley_spread'
  slot: 'candidate' | 'baseline'
  instanceId: string
  itemId: string
  interfaceId: string
  property: string
  raw?: Record<string, unknown>
}

interface SensitivityDraft {
  targetIrrPct: string
  carrierRows: CarrierPerturbationDraft[]
  itemRows: ItemPerturbationDraft[]
  breakevenEnabled: boolean
  breakevenMode: 'npv_zero' | 'irr_non_negative'
  breakevenTargetIrrPct: string
  breakevenTargets: BreakevenTargetDraft[]
}

const DEFAULT_DELTAS_TEXT = '-20, -10, 0, 10, 20'

function emptySensitivityDraft(): SensitivityDraft {
  return {
    targetIrrPct: '0',
    carrierRows: [],
    itemRows: [],
    breakevenEnabled: false,
    breakevenMode: 'npv_zero',
    breakevenTargetIrrPct: '',
    breakevenTargets: [],
  }
}

function parseDeltasCsv(raw: string): number[] | null {
  const parts = raw
    .split(',')
    .map((s) => s.trim())
    .filter(Boolean)
  if (parts.length < 2) return null
  const nums: number[] = []
  for (const p of parts) {
    const n = Number(p)
    if (!Number.isFinite(n)) return null
    nums.push(n)
  }
  return nums
}

function portComponentToKind(component: string): 'energy_tariff' | 'max_capacity' | 'port' {
  if (component === 'energy_tariff') return 'energy_tariff'
  if (component === 'max_capacity_charge') return 'max_capacity'
  return 'port'
}

function kindToPortComponent(kind: ItemPerturbationDraft['kind']): '' | 'energy_tariff' | 'max_capacity_charge' {
  if (kind === 'energy_tariff') return 'energy_tariff'
  if (kind === 'max_capacity') return 'max_capacity_charge'
  return ''
}

function parseSensitivityDraftFromJson(rawText: string): SensitivityDraft {
  const draft = emptySensitivityDraft()
  let obj: Record<string, unknown>
  try {
    const parsed: unknown = JSON.parse(rawText.trim() || '{}')
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) return draft
    obj = parsed as Record<string, unknown>
  } catch {
    return draft
  }

  if (typeof obj.target_irr_pct === 'number' && Number.isFinite(obj.target_irr_pct)) {
    draft.targetIrrPct = String(obj.target_irr_pct)
  }

  if (Array.isArray(obj.carrier_deltas_pct)) {
    draft.carrierRows = obj.carrier_deltas_pct
      .filter((r): r is Record<string, unknown> => Boolean(r && typeof r === 'object' && !Array.isArray(r)))
      .map((r) => ({
        carrier: typeof r.carrier === 'string' ? r.carrier : '',
        deltasText: Array.isArray(r.deltas_pct) ? r.deltas_pct.join(', ') : '',
        raw: { ...r },
      }))
  }

  if (Array.isArray(obj.item_perturbations)) {
    draft.itemRows = obj.item_perturbations
      .filter((r): r is Record<string, unknown> => Boolean(r && typeof r === 'object' && !Array.isArray(r)))
      .map((r) => {
        const kind: ItemPerturbationDraft['kind'] =
          r.kind === 'construction' ||
          r.kind === 'maintenance' ||
          r.kind === 'energy_tariff' ||
          r.kind === 'max_capacity'
            ? r.kind
            : r.kind === 'port'
              ? 'port'
              : 'construction'
        const isPort = kind === 'energy_tariff' || kind === 'max_capacity' || kind === 'port'
        return {
          slot: r.slot === 'baseline' ? 'baseline' : 'candidate',
          kind,
          instanceId: typeof r.instance_id === 'string' ? r.instance_id : '',
          itemOrInterfaceId: isPort
            ? (typeof r.interface_id === 'string' ? r.interface_id : '')
            : (typeof r.item_id === 'string' ? r.item_id : ''),
          property: isPort ? '' : (typeof r.property === 'string' ? r.property : ''),
          deltasText: Array.isArray(r.deltas_pct) ? r.deltas_pct.join(', ') : '',
          raw: { ...r },
        }
      })
  }

  if (obj.breakeven && typeof obj.breakeven === 'object' && !Array.isArray(obj.breakeven)) {
    const be = obj.breakeven as Record<string, unknown>
    draft.breakevenEnabled = true
    draft.breakevenMode = be.target_mode === 'irr_non_negative' ? 'irr_non_negative' : 'npv_zero'
    if (typeof be.target_irr_pct === 'number' && Number.isFinite(be.target_irr_pct)) {
      draft.breakevenTargetIrrPct = String(be.target_irr_pct)
    }
    if (Array.isArray(be.targets)) {
      draft.breakevenTargets = be.targets
        .filter((t): t is Record<string, unknown> => Boolean(t && typeof t === 'object' && !Array.isArray(t)))
        .map((t) => ({
          kind:
            t.kind === 'unit_price' ||
            t.kind === 'total_price' ||
            t.kind === 'subsidy' ||
            t.kind === 'peak_valley_spread'
              ? t.kind
              : 'unit_price',
          slot: t.slot === 'baseline' ? 'baseline' : 'candidate',
          instanceId: typeof t.instance_id === 'string' ? t.instance_id : '',
          itemId: typeof t.item_id === 'string' ? t.item_id : '',
          interfaceId: typeof t.interface_id === 'string' ? t.interface_id : '',
          property: typeof t.property === 'string' ? t.property : '',
          raw: { ...t },
        }))
    }
  }
  return draft
}

function mergeSensitivityDraftIntoJson(baseJsonText: string, draft: SensitivityDraft): string {
  let obj: Record<string, unknown> = {}
  try {
    const parsed: unknown = JSON.parse(baseJsonText.trim() || '{}')
    if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) {
      obj = { ...(parsed as Record<string, unknown>) }
    }
  } catch {
    obj = {}
  }

  const targetIrr = Number(draft.targetIrrPct)
  const hasTargetIrr = draft.targetIrrPct.trim() !== '' && Number.isFinite(targetIrr) && targetIrr >= 0

  if (draft.carrierRows.length > 0) {
    obj.carrier_deltas_pct = draft.carrierRows.map((row) => {
      const entry: Record<string, unknown> = { ...(row.raw ?? {}) }
      entry.carrier = row.carrier.trim()
      const deltas = parseDeltasCsv(row.deltasText)
      if (deltas !== null) {
        entry.deltas_pct = deltas
      } else {
        delete entry.deltas_pct
      }
      return entry
    })
  } else {
    delete obj.carrier_deltas_pct
  }

  if (draft.itemRows.length > 0) {
    obj.item_perturbations = draft.itemRows.map((row) => {
      const entry: Record<string, unknown> = { ...(row.raw ?? {}) }
      entry.slot = row.slot
      entry.kind = row.kind
      entry.instance_id = row.instanceId.trim()
      const deltas = parseDeltasCsv(row.deltasText)
      if (deltas !== null) {
        entry.deltas_pct = deltas
      } else {
        delete entry.deltas_pct
      }
      const isPort = row.kind === 'energy_tariff' || row.kind === 'max_capacity' || row.kind === 'port'
      if (isPort) {
        delete entry.item_id
        delete entry.property
        if (row.itemOrInterfaceId.trim()) {
          entry.interface_id = row.itemOrInterfaceId.trim()
        } else {
          delete entry.interface_id
        }
      } else {
        delete entry.interface_id
        if (row.itemOrInterfaceId.trim()) {
          entry.item_id = row.itemOrInterfaceId.trim()
        } else {
          delete entry.item_id
        }
        if (row.property.trim()) {
          entry.property = row.property.trim()
        } else {
          delete entry.property
        }
      }
      return entry
    })
  } else {
    delete obj.item_perturbations
  }

  if (draft.breakevenEnabled) {
    const existingBe =
      obj.breakeven && typeof obj.breakeven === 'object' && !Array.isArray(obj.breakeven)
        ? { ...(obj.breakeven as Record<string, unknown>) }
        : {}
    existingBe.target_mode = draft.breakevenMode
    const beIrr = Number(draft.breakevenTargetIrrPct)
    if (draft.breakevenTargetIrrPct.trim() !== '' && Number.isFinite(beIrr) && beIrr >= 0) {
      existingBe.target_irr_pct = beIrr
    } else if (draft.breakevenTargetIrrPct.trim() === '') {
      delete existingBe.target_irr_pct
    }
    if (draft.breakevenTargets.length > 0) {
      existingBe.targets = draft.breakevenTargets.map((t) => {
        const entry: Record<string, unknown> = { ...(t.raw ?? {}) }
        entry.kind = t.kind
        entry.slot = t.slot
        if (t.instanceId.trim()) entry.instance_id = t.instanceId.trim()
        else delete entry.instance_id
        if (t.itemId.trim()) entry.item_id = t.itemId.trim()
        else delete entry.item_id
        if (t.interfaceId.trim()) entry.interface_id = t.interfaceId.trim()
        else delete entry.interface_id
        if (t.property.trim()) entry.property = t.property.trim()
        else delete entry.property
        return entry
      })
    } else {
      delete existingBe.targets
    }
    obj.breakeven = existingBe
  } else {
    delete obj.breakeven
  }

  if (hasTargetIrr && (targetIrr > 0 || 'target_irr_pct' in obj)) {
    obj.target_irr_pct = targetIrr
  } else {
    delete obj.target_irr_pct
  }

  return JSON.stringify(obj, null, 2)
}

function validateSensitivityDraft(draft: SensitivityDraft, zh: boolean): string | null {
  if (draft.targetIrrPct.trim() !== '') {
    const irr = Number(draft.targetIrrPct)
    if (!Number.isFinite(irr) || irr < 0) {
      return zh
        ? '目标 IRR (%) 必须为大于或等于 0 的有限数字。'
        : 'Target IRR (%) must be a finite number >= 0.'
    }
  }

  for (let i = 0; i < draft.carrierRows.length; i += 1) {
    const row = draft.carrierRows[i]
    if (!row.carrier.trim()) {
      return zh
        ? `载体扰动第 ${i + 1} 行缺少能源载体，请补全或移除该行。`
        : `Carrier perturbation row ${i + 1} is missing a carrier; complete or remove it.`
    }
    if (parseDeltasCsv(row.deltasText) === null) {
      return zh
        ? `载体扰动第 ${i + 1} 行的档位无效，请填写至少 2 个以逗号分隔的有限数字。`
        : `Carrier perturbation row ${i + 1} has invalid deltas; provide at least 2 comma-separated finite numbers.`
    }
  }

  for (let i = 0; i < draft.itemRows.length; i += 1) {
    const row = draft.itemRows[i]
    if (!row.instanceId.trim()) {
      return zh
        ? `分项扰动第 ${i + 1} 行缺少设备，请补全或移除该行。`
        : `Item perturbation row ${i + 1} is missing a device; complete or remove it.`
    }
    if (row.kind === 'port') {
      return zh
        ? `分项扰动第 ${i + 1} 行缺少端口分量（energy_tariff / max_capacity_charge），请补全或移除该行。`
        : `Item perturbation row ${i + 1} is missing a port component; complete or remove it.`
    }
    if (!row.itemOrInterfaceId.trim()) {
      const isPort = row.kind === 'energy_tariff' || row.kind === 'max_capacity'
      return zh
        ? `分项扰动第 ${i + 1} 行缺少${isPort ? '端口' : '条目'}，请补全或移除该行。`
        : `Item perturbation row ${i + 1} is missing a ${isPort ? 'port' : 'target item'}; complete or remove it.`
    }
    if (parseDeltasCsv(row.deltasText) === null) {
      return zh
        ? `分项扰动第 ${i + 1} 行的档位无效，请填写至少 2 个以逗号分隔的有限数字。`
        : `Item perturbation row ${i + 1} has invalid deltas; provide at least 2 comma-separated finite numbers.`
    }
  }

  if (draft.breakevenEnabled) {
    for (let i = 0; i < draft.breakevenTargets.length; i += 1) {
      const bt = draft.breakevenTargets[i]
      const raw = bt.raw
      if (raw) {
        for (const numKey of ['min_value', 'max_value', 'step', 'tolerance', 'target_irr_pct'] as const) {
          const val = raw[numKey]
          if (val !== undefined && (typeof val !== 'number' || !Number.isFinite(val))) {
            return zh
              ? `临界值反求目标第 ${i + 1} 行的 ${numKey} 必须为有限数字。`
              : `Breakeven target row ${i + 1} has invalid numeric field "${numKey}".`
          }
        }
      }
    }
  }

  return null
}

function emptyFormState(defaultTaskId?: number, tasks: HostEvidencePanelTaskOption[] = []): ConfigFormState {
  const candidate = defaultTaskId ?? tasks[0]?.id
  return {
    configId: null,
    name: '',
    evaluatorRef: '',
    candidateTaskId: candidate !== undefined ? String(candidate) : '',
    baselineTaskId: '',
    candidateOriginalTaskId: null,
    candidateEvidencePackageId: null,
    baselineOriginalTaskId: null,
    baselineEvidencePackageId: null,
    parametersText: '{}',
  }
}

export function HostEvidenceAndPostSolvePanel({
  projectId,
  taskId,
  tasks = [],
  evaluators = [],
  evaluatorsError = null,
}: {
  projectId: number
  taskId?: number
  tasks?: HostEvidencePanelTaskOption[]
  evaluators?: HostEvidencePanelEvaluatorOption[]
  evaluatorsError?: string | null
}) {
  const { locale } = useI18n()
  const zh = locale === 'zh'

  const [imported, setImported] = useState<ImportedEvidenceSummary[]>([])
  const [postSolve, setPostSolve] = useState<PostSolveConfigListItem[]>([])
  const [importedError, setImportedError] = useState<string | null>(null)
  const [postSolveError, setPostSolveError] = useState<string | null>(null)

  // 只读导入历史证据查看状态
  const [selectedPkgId, setSelectedPkgId] = useState<number | null>(null)
  const [detail, setDetail] = useState<ImportedEvidenceDetail | null>(null)
  const [importedDetailError, setImportedDetailError] = useState<string | null>(null)

  // 算后评价修订与值封存报告查看状态
  const [selectedConfigId, setSelectedConfigId] = useState<number | null>(null)
  const [revisions, setRevisions] = useState<PostSolveRevisionItem[]>([])
  const [revisionsError, setRevisionsError] = useState<string | null>(null)
  const [selectedPostSolvePkgId, setSelectedPostSolvePkgId] = useState<number | null>(null)
  const [postSolveDetail, setPostSolveDetail] = useState<PostSolveEvidenceDetail | null>(null)
  const [postSolveDetailError, setPostSolveDetailError] = useState<string | null>(null)

  // 跨项目及在途任务列表
  const [selectableTasks, setSelectableTasks] = useState<SelectablePostSolveTask[]>([])
  const [selectableTasksError, setSelectableTasksError] = useState<string | null>(null)

  // 细粒度敏感性目标发现与点选状态
  const [candidateTargets, setCandidateTargets] = useState<SensitivityTargetsResponse | null>(null)
  const [baselineTargets, setBaselineTargets] = useState<SensitivityTargetsResponse | null>(null)
  const [targetsError, setTargetsError] = useState<string | null>(null)
  const [targetsLoading, setTargetsLoading] = useState(false)
  const [sensitivityDraft, setSensitivityDraft] = useState<SensitivityDraft>(() => emptySensitivityDraft())
  const [rawJsonOpen, setRawJsonOpen] = useState(false)

  // 算后评价新建/编辑表单状态
  const [formOpen, setFormOpen] = useState(false)
  const [form, setForm] = useState<ConfigFormState>(() => emptyFormState(taskId, tasks))
  const [saveBusy, setSaveBusy] = useState(false)
  const [saveError, setSaveError] = useState<string | null>(null)
  const [saveSuccess, setSaveSuccess] = useState<string | null>(null)

  const isSensitivityEvaluator = form.evaluatorRef.trim().startsWith('ies.evaluator.financial_sensitivity')

  const refreshPostSolveList = useCallback(
    async (signal?: AbortSignal) => {
      try {
        const items = await listPostSolveEvaluations(projectId, taskId, signal)
        if (!signal?.aborted) {
          setPostSolve(items)
          setPostSolveError(null)
        }
      } catch (err) {
        if (!signal?.aborted) setPostSolveError(String(err))
      }
    },
    [projectId, taskId],
  )

  useEffect(() => {
    const ctrl = new AbortController()
    setImportedError(null)
    setPostSolveError(null)
    Promise.allSettled([
      listImportedEvidence(projectId, ctrl.signal),
      listPostSolveEvaluations(projectId, taskId, ctrl.signal),
      listSelectablePostSolveTasks(projectId, ctrl.signal),
    ]).then(([impResult, psResult, selResult]) => {
      if (ctrl.signal.aborted) return
      if (impResult.status === 'fulfilled') {
        const impItems = impResult.value
        setImported(impItems)
        setImportedError(null)
        if (taskId === undefined && impItems.length > 0 && impItems[0].package_id !== null) {
          setSelectedPkgId(impItems[0].package_id)
        }
      } else {
        setImported([])
        setImportedError(String(impResult.reason))
      }
      if (psResult.status === 'fulfilled') {
        setPostSolve(psResult.value)
        setPostSolveError(null)
      } else {
        setPostSolve([])
        setPostSolveError(String(psResult.reason))
      }
      if (selResult.status === 'fulfilled') {
        setSelectableTasks(selResult.value)
        setSelectableTasksError(null)
      } else {
        setSelectableTasks([])
        setSelectableTasksError(String(selResult.reason))
      }
    })
    return () => ctrl.abort()
  }, [projectId, taskId])

  useEffect(() => {
    if (!formOpen || !isSensitivityEvaluator) {
      setCandidateTargets(null)
      setBaselineTargets(null)
      setTargetsError(null)
      setTargetsLoading(false)
      return
    }
    const candId = Number(form.candidateTaskId)
    const baseId = form.baselineTaskId ? Number(form.baselineTaskId) : null
    if (!Number.isInteger(candId) || candId <= 0) {
      setCandidateTargets(null)
      setBaselineTargets(null)
      setTargetsError(null)
      return
    }
    const ctrl = new AbortController()
    setTargetsLoading(true)
    setTargetsError(null)
    Promise.allSettled([
      getSensitivityTargets(projectId, candId, ctrl.signal),
      baseId !== null && Number.isInteger(baseId) && baseId > 0
        ? getSensitivityTargets(projectId, baseId, ctrl.signal)
        : Promise.resolve(null),
    ]).then(([candRes, baseRes]) => {
      if (ctrl.signal.aborted) return
      setTargetsLoading(false)
      if (candRes.status === 'fulfilled') {
        setCandidateTargets(candRes.value)
      } else {
        setCandidateTargets(null)
        setTargetsError(String(candRes.reason))
      }
      if (baseRes.status === 'fulfilled') {
        setBaselineTargets(baseRes.value)
      } else {
        setBaselineTargets(null)
      }
    })
    return () => ctrl.abort()
  }, [formOpen, isSensitivityEvaluator, projectId, form.candidateTaskId, form.baselineTaskId])

  useEffect(() => {
    if (selectedPkgId === null) {
      setDetail(null)
      setImportedDetailError(null)
      return
    }
    const ctrl = new AbortController()
    setImportedDetailError(null)
    getImportedEvidence(projectId, selectedPkgId, ctrl.signal)
      .then((res) => {
        if (!ctrl.signal.aborted) setDetail(res)
      })
      .catch((err) => {
        if (!ctrl.signal.aborted) {
          setDetail(null)
          setImportedDetailError(String(err))
        }
      })
    return () => ctrl.abort()
  }, [projectId, selectedPkgId])

  useEffect(() => {
    if (selectedConfigId === null) {
      setRevisions([])
      setRevisionsError(null)
      setSelectedPostSolvePkgId(null)
      return
    }
    const ctrl = new AbortController()
    setRevisionsError(null)
    listPostSolveRevisions(projectId, selectedConfigId, ctrl.signal)
      .then((items) => {
        if (ctrl.signal.aborted) return
        setRevisions(items)
        if (items.length > 0) {
          setSelectedPostSolvePkgId((prev) =>
            prev !== null && items.some((r) => r.evidence_package_id === prev)
              ? prev
              : items[items.length - 1].evidence_package_id,
          )
        } else {
          setSelectedPostSolvePkgId(null)
        }
      })
      .catch((err) => {
        if (!ctrl.signal.aborted) {
          setRevisions([])
          setSelectedPostSolvePkgId(null)
          setRevisionsError(String(err))
        }
      })
    return () => ctrl.abort()
  }, [projectId, selectedConfigId])

  useEffect(() => {
    if (selectedPostSolvePkgId === null) {
      setPostSolveDetail(null)
      setPostSolveDetailError(null)
      return
    }
    const ctrl = new AbortController()
    setPostSolveDetailError(null)
    getPostSolveEvidence(projectId, selectedPostSolvePkgId, ctrl.signal)
      .then((res) => {
        if (!ctrl.signal.aborted) setPostSolveDetail(res)
      })
      .catch((err) => {
        if (!ctrl.signal.aborted) {
          setPostSolveDetail(null)
          setPostSolveDetailError(String(err))
        }
      })
    return () => ctrl.abort()
  }, [projectId, selectedPostSolvePkgId])

  const mergedTaskOptions = useMemo(() => {
    if (selectableTasks.length > 0) {
      return selectableTasks.map((tk) => ({
        id: tk.task_id,
        status: tk.status,
        label: `[${tk.project_name}] #${tk.task_id} — ${tk.status}${tk.is_current_project ? (zh ? '（当前项目）' : ' (current)') : ''}`,
      }))
    }
    return tasks.map((tk) => ({
      id: tk.id,
      status: '',
      label: tk.label,
    }))
  }, [selectableTasks, tasks, zh])

  const selectedCandidateTask = mergedTaskOptions.find((tk) => String(tk.id) === form.candidateTaskId) ?? null
  const selectedBaselineTask = mergedTaskOptions.find((tk) => String(tk.id) === form.baselineTaskId) ?? null
  const hasInFlightSelection =
    selectedCandidateTask?.status === 'running' ||
    selectedCandidateTask?.status === 'queued' ||
    selectedBaselineTask?.status === 'running' ||
    selectedBaselineTask?.status === 'queued'

  const allDiscoveredCarriers = useMemo(() => {
    const set = new Set<string>()
    for (const c of candidateTargets?.carriers ?? []) set.add(c)
    for (const c of baselineTargets?.carriers ?? []) set.add(c)
    return Array.from(set).sort()
  }, [candidateTargets, baselineTargets])

  const updateSensitivityDraft = (updater: (prev: SensitivityDraft) => SensitivityDraft) => {
    setSensitivityDraft((prev) => {
      const next = updater(prev)
      setForm((f) => ({
        ...f,
        parametersText: mergeSensitivityDraftIntoJson(f.parametersText, next),
      }))
      return next
    })
  }

  const openCreateForm = () => {
    setSaveError(null)
    setSaveSuccess(null)
    const next = emptyFormState(taskId, mergedTaskOptions)
    setForm(next)
    setSensitivityDraft(emptySensitivityDraft())
    setRawJsonOpen(false)
    setFormOpen(true)
  }

  const openEditForm = (item: PostSolveConfigListItem) => {
    setSaveError(null)
    setSaveSuccess(null)
    const bindings = item.config.slot_bindings ?? []
    const candidate = bindings.find((b) => b.role === 'candidate') ?? bindings[0]
    const baseline = bindings.find((b) => b.role === 'baseline') ?? (bindings.length > 1 ? bindings[1] : undefined)
    const paramsText = JSON.stringify(item.config.parameters ?? {}, null, 2)
    setForm({
      configId: item.config.id,
      name: item.config.name,
      evaluatorRef: item.config.evaluator_ref,
      candidateTaskId: candidate ? String(candidate.task_id) : '',
      baselineTaskId: baseline ? String(baseline.task_id) : '',
      candidateOriginalTaskId: candidate ? String(candidate.task_id) : null,
      candidateEvidencePackageId: candidate?.evidence_package_id ?? null,
      baselineOriginalTaskId: baseline ? String(baseline.task_id) : null,
      baselineEvidencePackageId: baseline?.evidence_package_id ?? null,
      parametersText: paramsText,
    })
    setSensitivityDraft(parseSensitivityDraftFromJson(paramsText))
    setRawJsonOpen(false)
    setFormOpen(true)
  }

  const handleSave = async () => {
    setSaveError(null)
    setSaveSuccess(null)

    const trimmedName = form.name.trim()
    const trimmedRef = form.evaluatorRef.trim()
    const candidateId = Number(form.candidateTaskId)
    const baselineId = form.baselineTaskId ? Number(form.baselineTaskId) : null

    if (!trimmedName) {
      setSaveError(zh ? '请填写配置名称。' : 'Please enter a configuration name.')
      return
    }
    if (!trimmedRef) {
      setSaveError(zh ? '请选择或输入评价器引用（evaluator_ref）。' : 'Please select or enter an evaluator_ref.')
      return
    }
    if (!Number.isInteger(candidateId) || candidateId <= 0) {
      setSaveError(zh ? '请选择候选任务。' : 'Please select a candidate task.')
      return
    }
    if (baselineId !== null && (!Number.isInteger(baselineId) || baselineId <= 0)) {
      setSaveError(zh ? '基准任务无效。' : 'Invalid baseline task.')
      return
    }

    let parsedParams: Record<string, unknown>
    try {
      const raw: unknown = JSON.parse(form.parametersText.trim() || '{}')
      if (raw === null || typeof raw !== 'object' || Array.isArray(raw)) {
        setSaveError(zh ? '参数必须为 JSON 对象。' : 'Parameters must be a JSON object.')
        return
      }
      parsedParams = raw as Record<string, unknown>
    } catch (err) {
      setSaveError(zh ? `参数 JSON 格式错误：${String(err)}` : `Invalid parameters JSON: ${String(err)}`)
      return
    }

    if (isSensitivityEvaluator) {
      const sensError = validateSensitivityDraft(sensitivityDraft, zh)
      if (sensError !== null) {
        setSaveError(sensError)
        return
      }
      if (!sensitivityDraft.breakevenEnabled) {
        delete parsedParams.breakeven
      }
    }

    const candidateEvPkgId =
      form.configId !== null &&
      form.candidateOriginalTaskId === form.candidateTaskId &&
      form.candidateEvidencePackageId !== null
        ? form.candidateEvidencePackageId
        : undefined
    const baselineEvPkgId =
      form.configId !== null &&
      form.baselineOriginalTaskId === form.baselineTaskId &&
      form.baselineEvidencePackageId !== null
        ? form.baselineEvidencePackageId
        : undefined

    const slotBindings: Array<{ task_id: number; role?: string | null; evidence_package_id?: number | null }> = [
      {
        task_id: candidateId,
        role: 'candidate',
        ...(candidateEvPkgId !== undefined ? { evidence_package_id: candidateEvPkgId } : {}),
      },
    ]
    if (baselineId !== null) {
      slotBindings.push({
        task_id: baselineId,
        role: 'baseline',
        ...(baselineEvPkgId !== undefined ? { evidence_package_id: baselineEvPkgId } : {}),
      })
    }

    setSaveBusy(true)
    try {
      const res = await savePostSolveEvaluation(projectId, {
        ...(form.configId !== null ? { config_id: form.configId } : {}),
        name: trimmedName,
        evaluator_ref: trimmedRef,
        parameters: parsedParams,
        slot_bindings: slotBindings,
      })
      setSaveSuccess(
        res.reused
          ? (zh ? '配置已保存（未变更，复用既有运行结果）。' : 'Configuration saved (unchanged, reused existing run).')
          : (zh ? '配置已保存并已触发反应式增量评价。' : 'Configuration saved and incremental evaluation triggered.'),
      )
      setFormOpen(false)
      await refreshPostSolveList()
      if (selectedConfigId === res.config.id) {
        const revItems = await listPostSolveRevisions(projectId, res.config.id)
        setRevisions(revItems)
        if (revItems.length > 0) {
          setSelectedPostSolvePkgId(revItems[revItems.length - 1].evidence_package_id)
        }
      }
    } catch (err) {
      setSaveError(String(err))
    } finally {
      setSaveBusy(false)
    }
  }

  const hasAnyError = Boolean(
    importedError || postSolveError || importedDetailError || revisionsError || postSolveDetailError || evaluatorsError,
  )
  const shouldShowPostSolveSection =
    postSolve.length > 0 || mergedTaskOptions.length > 0 || Boolean(postSolveError) || Boolean(evaluatorsError)

  if (imported.length === 0 && !shouldShowPostSolveSection && !hasAnyError) return null

  const postSolveReports = (postSolveDetail?.content?.compute_result?.outputs?.evaluation_reports ?? []) as unknown as EvaluationReportBlock[]
  const selectedConfigItem = postSolve.find((p) => p.config.id === selectedConfigId) ?? null

  return (
    <div className="ies-stack" data-host-evidence-panel={projectId}>
      {shouldShowPostSolveSection ? (
        <div className="ies-section" data-post-solve-section="true">
          <div className="ies-form-row" style={{ justifyContent: 'space-between', alignItems: 'center' }}>
            <h3 className="ies-section-subtitle">
              {zh ? '算后评价配置与状态' : 'Post-Solve Evaluations'}
            </h3>
            {mergedTaskOptions.length > 0 ? (
              <Button size="sm" variant="primary" onClick={openCreateForm} data-testid="post-solve-new-btn">
                {zh ? '新建算后评价' : 'New Post-Solve Evaluation'}
              </Button>
            ) : null}
          </div>

          {postSolveError ? (
            <Alert
              variant="error"
              title={zh ? '算后评价配置加载失败' : 'Failed to load post-solve evaluations'}
            >
              {postSolveError}
            </Alert>
          ) : null}
          {evaluatorsError ? (
            <Alert
              variant="warning"
              title={zh ? '评价器目录加载失败（仍可手动输入 evaluator_ref）' : 'Failed to load evaluator catalog (you can still enter evaluator_ref manually)'}
            >
              {evaluatorsError}
            </Alert>
          ) : null}
          {saveSuccess ? (
            <Alert variant="success" closable onClose={() => setSaveSuccess(null)}>
              {saveSuccess}
            </Alert>
          ) : null}
          {saveError ? (
            <Alert variant="error" closable onClose={() => setSaveError(null)}>
              {saveError}
            </Alert>
          ) : null}

          {formOpen ? (
            <Card
              title={
                form.configId !== null
                  ? (zh ? `编辑算后评价配置 #${form.configId}` : `Edit Post-Solve Evaluation #${form.configId}`)
                  : (zh ? '新建算后评价配置' : 'New Post-Solve Evaluation')
              }
              className="ies-section"
            >
              <div className="ies-stack" data-post-solve-form="true">
                <FormField label={zh ? '配置名称' : 'Configuration Name'} required htmlFor="ps-name">
                  <Input
                    id="ps-name"
                    value={form.name}
                    onChange={(e) => setForm((f) => ({ ...f, name: e.target.value }))}
                    placeholder={zh ? '例如：技改有无对比' : 'e.g. Incremental Finance Comparison'}
                  />
                </FormField>

                {evaluators.length > 0 ? (
                  <FormField label={zh ? '选择评价器插件' : 'Select Evaluator Plugin'} htmlFor="ps-eval-select">
                    <Select
                      id="ps-eval-select"
                      value={evaluators.some((ev) => ev.ref === form.evaluatorRef) ? form.evaluatorRef : ''}
                      onChange={(e) => {
                        if (e.target.value) setForm((f) => ({ ...f, evaluatorRef: e.target.value }))
                      }}
                    >
                      <option value="">{zh ? '— 从目录选择或下方手动输入 —' : '— Select from catalog or enter below —'}</option>
                      {evaluators.map((ev) => (
                        <option key={ev.ref} value={ev.ref}>
                          {ev.label}
                        </option>
                      ))}
                    </Select>
                  </FormField>
                ) : null}

                <FormField label={zh ? '评价器引用 (evaluator_ref)' : 'Evaluator Reference (evaluator_ref)'} required htmlFor="ps-eval-ref">
                  <Input
                    id="ps-eval-ref"
                    value={form.evaluatorRef}
                    onChange={(e) => setForm((f) => ({ ...f, evaluatorRef: e.target.value }))}
                    placeholder="ies.evaluator.incremental_finance@1.0.0"
                  />
                </FormField>

                <FormField label={zh ? '候选任务（槽位 candidate）' : 'Candidate Task (slot: candidate)'} required htmlFor="ps-candidate-task">
                  <Select
                    id="ps-candidate-task"
                    value={form.candidateTaskId}
                    onChange={(e) => {
                      const nextId = e.target.value
                      setForm((f) => ({ ...f, candidateTaskId: nextId }))
                      if (isSensitivityEvaluator && nextId !== form.candidateTaskId) {
                        updateSensitivityDraft((prev) => ({
                          ...prev,
                          itemRows: prev.itemRows.filter((r) => r.slot !== 'candidate'),
                          breakevenTargets: prev.breakevenTargets.filter((t) => t.slot !== 'candidate'),
                        }))
                      }
                    }}
                  >
                    <option value="">{zh ? '— 请选择任务 —' : '— Select task —'}</option>
                    {mergedTaskOptions.map((tk) => (
                      <option key={tk.id} value={tk.id}>
                        {tk.label}
                      </option>
                    ))}
                  </Select>
                </FormField>

                <FormField label={zh ? '基准任务（槽位 baseline，可选）' : 'Baseline Task (slot: baseline, optional)'} htmlFor="ps-baseline-task">
                  <Select
                    id="ps-baseline-task"
                    value={form.baselineTaskId}
                    onChange={(e) => {
                      const nextId = e.target.value
                      setForm((f) => ({ ...f, baselineTaskId: nextId }))
                      if (isSensitivityEvaluator && nextId !== form.baselineTaskId) {
                        updateSensitivityDraft((prev) => ({
                          ...prev,
                          itemRows: prev.itemRows.filter((r) => r.slot !== 'baseline'),
                          breakevenTargets: prev.breakevenTargets.filter((t) => t.slot !== 'baseline'),
                        }))
                      }
                    }}
                  >
                    <option value="">{zh ? '无（单任务评价）' : 'None (single-task evaluation)'}</option>
                    {mergedTaskOptions.map((tk) => (
                      <option key={tk.id} value={tk.id}>
                        {tk.label}
                      </option>
                    ))}
                  </Select>
                </FormField>

                {selectableTasksError ? (
                  <p className="ies-text-note">
                    {zh
                      ? `跨项目任务列表加载失败，已回退为当前项目任务：${selectableTasksError}`
                      : `Failed to load cross-project tasks; showing current project tasks: ${selectableTasksError}`}
                  </p>
                ) : null}

                {hasInFlightSelection ? (
                  <Alert
                    variant="info"
                    title={
                      zh
                        ? '所选任务正在排队或求解中：保存后算后评价将自动进入等待状态，待上游任务封存后触发执行。'
                        : 'Selected task is queued/running: this post-solve evaluation will wait until the upstream solve seals.'
                    }
                  />
                ) : null}

                {isSensitivityEvaluator ? (
                  <div className="ies-subblock ies-stack" data-testid="sensitivity-picker-ui">
                    <h4 className="ies-section-subtitle" style={{ margin: 0 }}>
                      {zh ? '财务敏感性点选配置' : 'Financial Sensitivity Builder'}
                    </h4>
                    {targetsLoading ? (
                      <p className="ies-text-note">{zh ? '正在从冻结快照加载载体与设备目标…' : 'Loading carriers and device targets from snapshot…'}</p>
                    ) : null}
                    {targetsError ? (
                      <p className="ies-text-note">
                        {zh ? `目标发现失败（仍可通过下方 JSON 编辑）：${targetsError}` : `Target discovery failed (you can still edit JSON below): ${targetsError}`}
                      </p>
                    ) : null}

                    <FormField label={zh ? '目标 IRR (%)' : 'Target IRR (%)'} htmlFor="ps-sens-target-irr">
                      <Input
                        id="ps-sens-target-irr"
                        type="number"
                        step="0.1"
                        min="0"
                        value={sensitivityDraft.targetIrrPct}
                        onChange={(e) =>
                          updateSensitivityDraft((prev) => ({ ...prev, targetIrrPct: e.target.value }))
                        }
                      />
                    </FormField>

                    {/* 载体级扰动 */}
                    <div className="ies-stack" style={{ gap: 'var(--ies-space-1)' }}>
                      <div className="ies-form-row" style={{ justifyContent: 'space-between', alignItems: 'center' }}>
                        <strong>{zh ? '按能源载体调价 (%)' : 'Carrier-Level Perturbations (%)'}</strong>
                        <Button
                          size="sm"
                          variant="secondary"
                          onClick={() =>
                            updateSensitivityDraft((prev) => ({
                              ...prev,
                              carrierRows: [
                                ...prev.carrierRows,
                                { carrier: allDiscoveredCarriers[0] ?? '', deltasText: DEFAULT_DELTAS_TEXT },
                              ],
                            }))
                          }
                        >
                          {zh ? '+ 添加载体扰动' : '+ Add carrier'}
                        </Button>
                      </div>
                      {sensitivityDraft.carrierRows.map((row, idx) => (
                        <div key={idx} className="ies-form-row" style={{ gap: 'var(--ies-space-2)', alignItems: 'center' }}>
                          <Select
                            aria-label={zh ? `载体 ${idx + 1}` : `Carrier ${idx + 1}`}
                            value={row.carrier}
                            onChange={(e) =>
                              updateSensitivityDraft((prev) => {
                                const nextRows = [...prev.carrierRows]
                                nextRows[idx] = { ...nextRows[idx], carrier: e.target.value }
                                return { ...prev, carrierRows: nextRows }
                              })
                            }
                          >
                            <option value="">{zh ? '— 选择载体 —' : '— Select carrier —'}</option>
                            {allDiscoveredCarriers.map((c) => (
                              <option key={c} value={c}>{c}</option>
                            ))}
                            {row.carrier && !allDiscoveredCarriers.includes(row.carrier) ? (
                              <option value={row.carrier}>{row.carrier}</option>
                            ) : null}
                          </Select>
                          <Input
                            aria-label={zh ? `载体扰动档位 ${idx + 1}` : `Carrier deltas ${idx + 1}`}
                            value={row.deltasText}
                            placeholder="-20, -10, 0, 10, 20"
                            onChange={(e) =>
                              updateSensitivityDraft((prev) => {
                                const nextRows = [...prev.carrierRows]
                                nextRows[idx] = { ...nextRows[idx], deltasText: e.target.value }
                                return { ...prev, carrierRows: nextRows }
                              })
                            }
                          />
                          <Button
                            size="sm"
                            variant="secondary"
                            onClick={() =>
                              updateSensitivityDraft((prev) => ({
                                ...prev,
                                carrierRows: prev.carrierRows.filter((_, i) => i !== idx),
                              }))
                            }
                          >
                            {zh ? '移除' : 'Remove'}
                          </Button>
                        </div>
                      ))}
                    </div>

                    {/* 细粒度分项扰动 */}
                    <div className="ies-stack" style={{ gap: 'var(--ies-space-1)' }}>
                      <div className="ies-form-row" style={{ justifyContent: 'space-between', alignItems: 'center' }}>
                        <strong>{zh ? '细粒度分项扰动 (item_perturbations)' : 'Fine-Grained Item Perturbations'}</strong>
                        <Button
                          size="sm"
                          variant="secondary"
                          onClick={() =>
                            updateSensitivityDraft((prev) => ({
                              ...prev,
                              itemRows: [
                                ...prev.itemRows,
                                {
                                  slot: 'candidate',
                                  kind: 'construction',
                                  instanceId: candidateTargets?.devices[0]?.device_id ?? '',
                                  itemOrInterfaceId: candidateTargets?.devices[0]?.construction_items[0]?.item_id ?? '',
                                  property: candidateTargets?.devices[0]?.construction_items[0]?.properties[0] ?? '',
                                  deltasText: DEFAULT_DELTAS_TEXT,
                                },
                              ],
                            }))
                          }
                        >
                          {zh ? '+ 添加分项扰动' : '+ Add item'}
                        </Button>
                      </div>
                      {sensitivityDraft.itemRows.map((row, idx) => {
                        const slotDevices = (row.slot === 'baseline' ? baselineTargets : candidateTargets)?.devices ?? []
                        const activeDev = slotDevices.find((d) => d.device_id === row.instanceId) ?? null
                        const isPortKind = row.kind === 'energy_tariff' || row.kind === 'max_capacity' || row.kind === 'port'
                        const itemChoices = activeDev
                          ? row.kind === 'construction'
                            ? activeDev.construction_items.map((it) => it.item_id)
                            : row.kind === 'maintenance'
                              ? activeDev.maintenance_items.map((it) => it.item_id)
                              : activeDev.ports.map((p) => p.port_id)
                          : []
                        const portComponents = activeDev && isPortKind
                          ? (activeDev.ports.find((p) => p.port_id === row.itemOrInterfaceId)?.components ?? [])
                          : []
                        const portComponentValue = kindToPortComponent(row.kind)
                        const propChoices = activeDev && !isPortKind
                          ? (
                              (row.kind === 'construction' ? activeDev.construction_items : activeDev.maintenance_items)
                                .find((it) => it.item_id === row.itemOrInterfaceId)?.properties ?? []
                            )
                          : []

                        return (
                          <div key={idx} className="ies-form-row" style={{ gap: 'var(--ies-space-1)', flexWrap: 'wrap', alignItems: 'center' }}>
                            <Select
                              aria-label={`item-slot-${idx}`}
                              value={row.slot}
                              onChange={(e) =>
                                updateSensitivityDraft((prev) => {
                                  const nextRows = [...prev.itemRows]
                                  nextRows[idx] = {
                                    ...nextRows[idx],
                                    slot: e.target.value === 'baseline' ? 'baseline' : 'candidate',
                                    instanceId: '',
                                    itemOrInterfaceId: '',
                                    property: '',
                                  }
                                  return { ...prev, itemRows: nextRows }
                                })
                              }
                            >
                              <option value="candidate">candidate</option>
                              <option value="baseline">baseline</option>
                            </Select>
                            <Select
                              aria-label={`item-device-${idx}`}
                              value={row.instanceId}
                              onChange={(e) =>
                                updateSensitivityDraft((prev) => {
                                  const nextRows = [...prev.itemRows]
                                  nextRows[idx] = {
                                    ...nextRows[idx],
                                    instanceId: e.target.value,
                                    itemOrInterfaceId: '',
                                    property: '',
                                    ...(isPortKind ? { kind: 'port' } : {}),
                                  }
                                  return { ...prev, itemRows: nextRows }
                                })
                              }
                            >
                              <option value="">{zh ? '— 设备 —' : '— Device —'}</option>
                              {slotDevices.map((d) => (
                                <option key={d.device_id} value={d.device_id}>{d.device_id}</option>
                              ))}
                              {row.instanceId && !slotDevices.some((d) => d.device_id === row.instanceId) ? (
                                <option value={row.instanceId}>{row.instanceId}</option>
                              ) : null}
                            </Select>
                            <Select
                              aria-label={`item-kind-${idx}`}
                              value={isPortKind ? 'port' : row.kind}
                              onChange={(e) =>
                                updateSensitivityDraft((prev) => {
                                  const nextRows = [...prev.itemRows]
                                  const nextKind = e.target.value === 'port'
                                    ? 'port'
                                    : (e.target.value === 'maintenance' ? 'maintenance' : 'construction')
                                  nextRows[idx] = {
                                    ...nextRows[idx],
                                    kind: nextKind,
                                    itemOrInterfaceId: '',
                                    property: '',
                                  }
                                  return { ...prev, itemRows: nextRows }
                                })
                              }
                            >
                              <option value="construction">construction</option>
                              <option value="maintenance">maintenance</option>
                              <option value="port">{zh ? 'port (端口)' : 'port'}</option>
                            </Select>
                            <Select
                              aria-label={`item-target-${idx}`}
                              value={row.itemOrInterfaceId}
                              onChange={(e) =>
                                updateSensitivityDraft((prev) => {
                                  const nextRows = [...prev.itemRows]
                                  const nextTarget = e.target.value
                                  if (isPortKind) {
                                    const nextPort = activeDev?.ports.find((p) => p.port_id === nextTarget)
                                    const nextComps = nextPort?.components ?? []
                                    const currentComp = kindToPortComponent(nextRows[idx].kind)
                                    const nextKind: ItemPerturbationDraft['kind'] =
                                      nextComps.length === 1
                                        ? portComponentToKind(nextComps[0])
                                        : currentComp && nextComps.includes(currentComp)
                                          ? nextRows[idx].kind
                                          : 'port'
                                    nextRows[idx] = {
                                      ...nextRows[idx],
                                      kind: nextKind,
                                      itemOrInterfaceId: nextTarget,
                                      property: '',
                                    }
                                  } else {
                                    nextRows[idx] = { ...nextRows[idx], itemOrInterfaceId: nextTarget, property: '' }
                                  }
                                  return { ...prev, itemRows: nextRows }
                                })
                              }
                            >
                              <option value="">{isPortKind ? (zh ? '— 端口 —' : '— Port —') : (zh ? '— 条目 —' : '— Item —')}</option>
                              {itemChoices.map((id) => (
                                <option key={id} value={id}>{id}</option>
                              ))}
                              {row.itemOrInterfaceId && !itemChoices.includes(row.itemOrInterfaceId) ? (
                                <option value={row.itemOrInterfaceId}>{row.itemOrInterfaceId}</option>
                              ) : null}
                            </Select>
                            {isPortKind ? (
                              <Select
                                aria-label={`item-port-component-${idx}`}
                                value={portComponentValue}
                                onChange={(e) =>
                                  updateSensitivityDraft((prev) => {
                                    const nextRows = [...prev.itemRows]
                                    nextRows[idx] = {
                                      ...nextRows[idx],
                                      kind: portComponentToKind(e.target.value),
                                      property: '',
                                    }
                                    return { ...prev, itemRows: nextRows }
                                  })
                                }
                              >
                                <option value="">{zh ? '— 端口分量 —' : '— Component —'}</option>
                                {portComponents.map((comp) => (
                                  <option key={comp} value={comp}>{comp}</option>
                                ))}
                              </Select>
                            ) : (
                              <Select
                                aria-label={`item-prop-${idx}`}
                                value={row.property}
                                onChange={(e) =>
                                  updateSensitivityDraft((prev) => {
                                    const nextRows = [...prev.itemRows]
                                    nextRows[idx] = { ...nextRows[idx], property: e.target.value }
                                    return { ...prev, itemRows: nextRows }
                                  })
                                }
                              >
                                <option value="">{zh ? '— 属性 —' : '— Property —'}</option>
                                {propChoices.map((p) => (
                                  <option key={p} value={p}>{p}</option>
                                ))}
                                {row.property && !propChoices.includes(row.property) ? (
                                  <option value={row.property}>{row.property}</option>
                                ) : null}
                              </Select>
                            )}
                            <Input
                              aria-label={`item-deltas-${idx}`}
                              value={row.deltasText}
                              placeholder="-20, -10, 0, 10, 20"
                              onChange={(e) =>
                                updateSensitivityDraft((prev) => {
                                  const nextRows = [...prev.itemRows]
                                  nextRows[idx] = { ...nextRows[idx], deltasText: e.target.value }
                                  return { ...prev, itemRows: nextRows }
                                })
                              }
                            />
                            <Button
                              size="sm"
                              variant="secondary"
                              onClick={() =>
                                updateSensitivityDraft((prev) => ({
                                  ...prev,
                                  itemRows: prev.itemRows.filter((_, i) => i !== idx),
                                }))
                              }
                            >
                              {zh ? '移除' : 'Remove'}
                            </Button>
                          </div>
                        )
                      })}
                    </div>

                    {/* 临界值反求 */}
                    <div className="ies-stack" style={{ gap: 'var(--ies-space-1)' }}>
                      <label style={{ display: 'flex', alignItems: 'center', gap: 'var(--ies-space-2)', cursor: 'pointer' }}>
                        <input
                          type="checkbox"
                          checked={sensitivityDraft.breakevenEnabled}
                          onChange={(e) =>
                            updateSensitivityDraft((prev) => ({ ...prev, breakevenEnabled: e.target.checked }))
                          }
                        />
                        <strong>{zh ? '启用临界值反求 (breakeven)' : 'Enable Breakeven Solver'}</strong>
                      </label>
                      {sensitivityDraft.breakevenEnabled ? (
                        <>
                          <div className="ies-form-row" style={{ gap: 'var(--ies-space-2)', alignItems: 'center' }}>
                            <Select
                              aria-label="breakeven-mode"
                              value={sensitivityDraft.breakevenMode}
                              onChange={(e) =>
                                updateSensitivityDraft((prev) => ({
                                  ...prev,
                                  breakevenMode: e.target.value === 'irr_non_negative' ? 'irr_non_negative' : 'npv_zero',
                                }))
                              }
                            >
                              <option value="npv_zero">NPV = 0</option>
                              <option value="irr_non_negative">
                                {(() => {
                                  const displayIrr =
                                    sensitivityDraft.breakevenTargetIrrPct.trim() ||
                                    sensitivityDraft.targetIrrPct.trim() ||
                                    '0'
                                  return zh ? `IRR ≥ 目标 IRR (${displayIrr}%)` : `IRR ≥ Target IRR (${displayIrr}%)`
                                })()}
                              </option>
                            </Select>
                            <Button
                              size="sm"
                              variant="secondary"
                              onClick={() =>
                                updateSensitivityDraft((prev) => ({
                                  ...prev,
                                  breakevenTargets: [
                                    ...prev.breakevenTargets,
                                    { kind: 'unit_price', slot: 'candidate', instanceId: '', itemId: '', interfaceId: '', property: '' },
                                  ],
                                }))
                              }
                            >
                              {zh ? '+ 添加反求目标' : '+ Add breakeven target'}
                            </Button>
                          </div>
                          {sensitivityDraft.breakevenTargets.map((bt, idx) => (
                            <div key={idx} className="ies-form-row" style={{ gap: 'var(--ies-space-1)', flexWrap: 'wrap', alignItems: 'center' }}>
                              <Select
                                aria-label={`breakeven-kind-${idx}`}
                                value={bt.kind}
                                onChange={(e) =>
                                  updateSensitivityDraft((prev) => {
                                    const next = [...prev.breakevenTargets]
                                    next[idx] = { ...next[idx], kind: e.target.value as BreakevenTargetDraft['kind'] }
                                    return { ...prev, breakevenTargets: next }
                                  })
                                }
                              >
                                <option value="unit_price">{zh ? '单价上限 (unit_price)' : 'Unit price cap (unit_price)'}</option>
                                <option value="total_price">{zh ? '总价上限 (total_price)' : 'Total price cap (total_price)'}</option>
                                <option value="subsidy">{zh ? '最低补贴 (subsidy)' : 'Min subsidy (subsidy)'}</option>
                                <option value="peak_valley_spread">{zh ? '最低峰谷价差 (peak_valley_spread)' : 'Min peak-valley spread (peak_valley_spread)'}</option>
                              </Select>
                              <Select
                                aria-label={`breakeven-slot-${idx}`}
                                value={bt.slot}
                                onChange={(e) =>
                                  updateSensitivityDraft((prev) => {
                                    const next = [...prev.breakevenTargets]
                                    next[idx] = { ...next[idx], slot: e.target.value === 'baseline' ? 'baseline' : 'candidate' }
                                    return { ...prev, breakevenTargets: next }
                                  })
                                }
                              >
                                <option value="candidate">candidate</option>
                                <option value="baseline">baseline</option>
                              </Select>
                              <Input
                                aria-label={`breakeven-instance-${idx}`}
                                value={bt.instanceId}
                                placeholder={zh ? '设备 ID (可选)' : 'device_id (optional)'}
                                onChange={(e) =>
                                  updateSensitivityDraft((prev) => {
                                    const next = [...prev.breakevenTargets]
                                    next[idx] = { ...next[idx], instanceId: e.target.value }
                                    return { ...prev, breakevenTargets: next }
                                  })
                                }
                              />
                              <Button
                                size="sm"
                                variant="secondary"
                                onClick={() =>
                                  updateSensitivityDraft((prev) => ({
                                    ...prev,
                                    breakevenTargets: prev.breakevenTargets.filter((_, i) => i !== idx),
                                  }))
                                }
                              >
                                {zh ? '移除' : 'Remove'}
                              </Button>
                            </div>
                          ))}
                        </>
                      ) : null}
                    </div>
                  </div>
                ) : null}

                {isSensitivityEvaluator ? (
                  <details
                    open={rawJsonOpen}
                    onToggle={(e) => setRawJsonOpen((e.currentTarget as HTMLDetailsElement).open)}
                  >
                    <summary style={{ cursor: 'pointer', fontSize: 13 }}>
                      {zh ? '高级：查看 / 编辑原始参数 JSON' : 'Advanced: View / Edit Raw Parameters JSON'}
                    </summary>
                    <div style={{ marginTop: 'var(--ies-space-2)' }}>
                      <FormField label={zh ? '参数 (JSON 对象)' : 'Parameters (JSON object)'} htmlFor="ps-params">
                        <Textarea
                          id="ps-params"
                          rows={6}
                          value={form.parametersText}
                          onChange={(e) => {
                            const val = e.target.value
                            setForm((f) => ({ ...f, parametersText: val }))
                            setSensitivityDraft(parseSensitivityDraftFromJson(val))
                          }}
                          className="ies-mono"
                        />
                      </FormField>
                    </div>
                  </details>
                ) : (
                  <FormField label={zh ? '参数 (JSON 对象)' : 'Parameters (JSON object)'} htmlFor="ps-params">
                    <Textarea
                      id="ps-params"
                      rows={5}
                      value={form.parametersText}
                      onChange={(e) => setForm((f) => ({ ...f, parametersText: e.target.value }))}
                      className="ies-mono"
                    />
                  </FormField>
                )}

                <div className="ies-form-row">
                  <Button variant="primary" size="sm" loading={saveBusy} onClick={() => void handleSave()} data-testid="post-solve-save-btn">
                    {zh ? '保存并运行' : 'Save & Run'}
                  </Button>
                  <Button variant="secondary" size="sm" disabled={saveBusy} onClick={() => setFormOpen(false)}>
                    {zh ? '取消' : 'Cancel'}
                  </Button>
                </div>
              </div>
            </Card>
          ) : null}

          {postSolve.length > 0 ? (
            <Table aria-label={zh ? '算后评价配置' : 'Post-Solve Evaluations'}>
              <THead>
                <TR>
                  <TH>{zh ? '配置名称' : 'Name'}</TH>
                  <TH>{zh ? '评价器' : 'Evaluator'}</TH>
                  <TH>{zh ? '状态' : 'Status'}</TH>
                  <TH>{zh ? '证据 ID' : 'Evidence ID'}</TH>
                  <TH>{zh ? '说明' : 'Notes'}</TH>
                  <TH>{zh ? '操作' : 'Actions'}</TH>
                </TR>
              </THead>
              <TBody>
                {postSolve.map((item) => {
                  const status = item.latest_run?.status ?? '—'
                  const termMsg = item.latest_run?.termination_reason?.message
                  const hasEvidence = item.latest_evidence_package_id !== null
                  return (
                    <TR key={item.config.id}>
                      <TD>{item.config.name}</TD>
                      <TD className="ies-mono">{item.config.evaluator_ref}</TD>
                      <TD>
                        <Badge label={status} />
                      </TD>
                      <TD className="ies-mono">{item.latest_evidence_package_id ?? '—'}</TD>
                      <TD>
                        {typeof termMsg === 'string' ? termMsg : null}
                        {item.external_update_available ? (
                          <span className="ies-text-note">
                            {zh
                              ? ' 外部绑定任务存在新修订（只读提示，未自动重算）'
                              : ' Newer revision available on external task (read-only notice)'}
                          </span>
                        ) : null}
                      </TD>
                      <TD>
                        <div className="ies-form-row">
                          {mergedTaskOptions.length > 0 ? (
                            <Button size="sm" variant="secondary" onClick={() => openEditForm(item)}>
                              {zh ? '编辑' : 'Edit'}
                            </Button>
                          ) : null}
                          <Button
                            size="sm"
                            variant={selectedConfigId === item.config.id ? 'primary' : 'secondary'}
                            disabled={!hasEvidence}
                            onClick={() => setSelectedConfigId(item.config.id)}
                          >
                            {zh ? '查看报告' : 'View Report'}
                          </Button>
                        </div>
                      </TD>
                    </TR>
                  )
                })}
              </TBody>
            </Table>
          ) : null}

          {selectedConfigId !== null ? (
            <Card
              title={
                selectedConfigItem
                  ? (zh ? `算后评价报告：${selectedConfigItem.config.name}` : `Post-Solve Report: ${selectedConfigItem.config.name}`)
                  : (zh ? `算后评价报告 #${selectedConfigId}` : `Post-Solve Report #${selectedConfigId}`)
              }
              actions={
                <Button size="sm" variant="secondary" onClick={() => setSelectedConfigId(null)}>
                  {zh ? '关闭' : 'Close'}
                </Button>
              }
              className="ies-section"
            >
              <div className="ies-stack" data-post-solve-report-viewer={selectedConfigId}>
                {revisionsError ? (
                  <Alert variant="error" title={zh ? '历史修订加载失败' : 'Failed to load revisions'}>
                    {revisionsError}
                  </Alert>
                ) : null}

                {revisions.length > 0 ? (
                  <FormField label={zh ? '选择历史修订' : 'Select Revision'} htmlFor="ps-revision-select">
                    <Select
                      id="ps-revision-select"
                      value={selectedPostSolvePkgId ?? ''}
                      onChange={(e) => {
                        const v = Number(e.target.value)
                        setSelectedPostSolvePkgId(Number.isFinite(v) && v > 0 ? v : null)
                      }}
                    >
                      {revisions.map((rev) => (
                        <option key={rev.evidence_package_id} value={rev.evidence_package_id}>
                          #{rev.evidence_package_id} · rev {rev.config_revision} · {rev.status}
                          {rev.created_at ? ` · ${rev.created_at}` : ''}
                        </option>
                      ))}
                    </Select>
                  </FormField>
                ) : !revisionsError ? (
                  <Alert variant="info" title={zh ? '暂无已封存的评价修订。' : 'No sealed revisions yet.'} />
                ) : null}

                {postSolveDetailError ? (
                  <Alert variant="error" title={zh ? '算后评价证据加载失败' : 'Failed to load post-solve evidence'}>
                    {postSolveDetailError}
                  </Alert>
                ) : null}

                {postSolveDetail ? (
                  postSolveReports.length > 0 ? (
                    <EvaluationReportSection reports={postSolveReports} />
                  ) : (
                    <Alert
                      variant="info"
                      title={
                        zh
                          ? `证据包 #${postSolveDetail.evidence_package_id} 已封存（${postSolveDetail.status}），不包含 evaluation_reports 报告块。`
                          : `Evidence package #${postSolveDetail.evidence_package_id} is sealed (${postSolveDetail.status}) without evaluation_reports blocks.`
                      }
                    />
                  )
                ) : null}
              </div>
            </Card>
          ) : null}
        </div>
      ) : null}

      {importedError ? (
        <div className="ies-section">
          <Alert
            variant="error"
            title={zh ? '已导入的历史封存证据加载失败' : 'Failed to load imported historical evidence'}
          >
            {importedError}
          </Alert>
        </div>
      ) : null}

      {imported.length > 0 ? (
        <div className="ies-section" data-imported-evidence-list="true">
          <h3 className="ies-section-subtitle">
            {zh ? '已导入的历史封存证据（只读）' : 'Imported Sealed Historical Evidence (Read-Only)'}
          </h3>
          <Alert
            variant="info"
            title={
              zh
                ? '此列表来自导入的项目包历史封存证据，不伪造本地任务；仅供只读查看。'
                : 'Loaded from imported project package sealed evidence without fabricating local tasks (read-only).'
            }
          />
          <Table aria-label={zh ? '已导入的历史封存证据' : 'Imported Sealed Evidence'}>
            <THead>
              <TR>
                <TH>{zh ? '证据 ID' : 'Package ID'}</TH>
                <TH>{zh ? '类型' : 'Kind'}</TH>
                <TH>{zh ? '评价器' : 'Evaluators'}</TH>
                <TH>{zh ? '操作' : 'Action'}</TH>
              </TR>
            </THead>
            <TBody>
              {imported.map((item, idx) => (
                <TR key={`${item.package_id ?? idx}`}>
                  <TD>{item.package_id ?? '—'}</TD>
                  <TD>{item.evidence_kind}</TD>
                  <TD>{item.evaluator_refs.join(', ') || '—'}</TD>
                  <TD>
                    {item.package_id !== null ? (
                      <Button
                        size="sm"
                        variant={selectedPkgId === item.package_id ? 'primary' : 'secondary'}
                        onClick={() => setSelectedPkgId(item.package_id)}
                      >
                        {zh ? '查看报告' : 'Open Report'}
                      </Button>
                    ) : (
                      '—'
                    )}
                  </TD>
                </TR>
              ))}
            </TBody>
          </Table>

          {importedDetailError ? (
            <Alert variant="error" title={zh ? '历史证据报告加载失败' : 'Failed to load historical evidence report'}>
              {importedDetailError}
            </Alert>
          ) : null}

          {detail ? (
            <div className="ies-section" data-imported-evidence-detail={detail.package_id}>
              <EvaluationReportSection
                reports={(detail.evaluation_reports ?? []) as unknown as EvaluationReportBlock[]}
              />
            </div>
          ) : null}
        </div>
      ) : null}
    </div>
  )
}
