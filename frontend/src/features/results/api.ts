/**
 * 结果 feature API 客户端(直接消费唯一后端 DTO 契约)。
 */

import { request } from '../../shared/http'
import type { Task } from '../../types'
import { taskFromSummary } from '../tasks/mappers'
import type {
  HourlyBatchResponseDto,
  ResultViewEnvelopeDto,
  RetryEvaluatorRequestDto,
  RetryEvaluatorResponseDto,
  SelectResultEnvelopeDto,
  SelectResultRequestDto,
} from './contracts'
import type {
  HourlyRead,
  HourlyRefGroup,
  HourlySeriesMeta,
  ResultSelection,
  TaskResult,
} from './model'
import {
  mapResultViewDtoToModel,
  mapSelectionDtoToModel,
} from './mappers'

/**
 * 获取任务结果视图(求解摘要、并联评价器输出、财务评价与快照引用)。
 */
export async function getResult(projectId: number, taskId: number, signal?: AbortSignal): Promise<TaskResult> {
  const envelope = await request<ResultViewEnvelopeDto>(
    `/projects/${projectId}/tasks/${taskId}/result`,
    { signal },
  )
  return mapResultViewDtoToModel(envelope.result)
}

export interface SourcePlanningVariable {
  lower_bound: string | null
  upper_bound: string | null
  unit: string | null
  device_ref: string | null
  parameter: string | null
}

export interface SolutionConstructionUnitScale {
  planning_variable_id: string
  value: number
  unit: string
}

export interface SolutionConstructionUnit {
  unit_id: string
  instance_id: string | null
  mode: string | null
  built: boolean
  scales: SolutionConstructionUnitScale[]
}

/**
 * 获取任务结果视图及可选的 solution_extensions、source_planning_variables 与 solution_construction_units。
 */
export async function getResultWithExtensions(
  projectId: number,
  taskId: number,
  signal?: AbortSignal,
): Promise<{
  result: TaskResult
  solutionExtensions: Record<string, unknown> | null
  sourcePlanningVariables: Record<string, SourcePlanningVariable> | null
  solutionConstructionUnits: SolutionConstructionUnit[] | null
}> {
  const envelope = await request<
    ResultViewEnvelopeDto & {
      result: ResultViewEnvelopeDto['result'] & {
        solution_extensions?: Record<string, unknown> | null
        source_planning_variables?: Record<string, SourcePlanningVariable> | null
        solution_construction_units?: SolutionConstructionUnit[] | null
      }
    }
  >(`/projects/${projectId}/tasks/${taskId}/result`, { signal })
  const rawExt = envelope.result.solution_extensions
  const solutionExtensions =
    rawExt !== null && rawExt !== undefined && typeof rawExt === 'object' && !Array.isArray(rawExt)
      ? rawExt
      : null
  const rawSourceVars = envelope.result.source_planning_variables
  const sourcePlanningVariables =
    rawSourceVars !== null && rawSourceVars !== undefined && typeof rawSourceVars === 'object' && !Array.isArray(rawSourceVars)
      ? rawSourceVars
      : null
  const rawUnits = envelope.result.solution_construction_units
  const solutionConstructionUnits = Array.isArray(rawUnits) ? rawUnits : null
  return {
    result: mapResultViewDtoToModel(envelope.result),
    solutionExtensions,
    sourcePlanningVariables,
    solutionConstructionUnits,
  }
}

/**
 * 选择结果(保存所选解标识)。
 */
export async function select(
  projectId: number,
  taskId: number,
  input: {
    solution_id?: number
    selection_type?: 'adopt' | 'reference'
    reference_rule?: string | null
    reason?: string
  },
): Promise<ResultSelection> {
  const body: SelectResultRequestDto = {
    solution_id: input.solution_id ?? 0,
    selection_type: input.selection_type ?? 'adopt',
    reference_rule: input.reference_rule ?? null,
    reason: input.reason ?? null,
  }
  const envelope = await request<SelectResultEnvelopeDto>(
    `/projects/${projectId}/tasks/${taskId}/result/select`,
    {
      method: 'POST',
      body,
    },
  )
  return mapSelectionDtoToModel(envelope.selection)
}

/**
 * 逐时结果读取(单遍批量分页查询, 声明列表全量消费; 支持复用结果视图已获取的 hourlyRefs)。
 */
export async function readHourly(
  projectId: number,
  taskId: number,
  window?: { start: number; limit: number },
  signal?: AbortSignal,
  prefetchedRefs?: HourlyRefGroup[] | null,
): Promise<HourlyRead> {
  const rawRefs = prefetchedRefs !== undefined
    ? prefetchedRefs
    : (await request<ResultViewEnvelopeDto>(
        `/projects/${projectId}/tasks/${taskId}/result`,
        { signal },
      )).result.hourly_refs
  if (rawRefs === null || rawRefs.length === 0) return { absent: true }
  const ref = rawRefs[0]
  if (ref.series.length === 0) return { absent: true }

  const series: HourlySeriesMeta[] = ref.series.map((s) => ({ ...s }))
  const rows = ref.rows
  const first = Math.min(Math.max(window?.start ?? 0, 0), Math.max(rows - 1, 0))
  const end = Math.min(rows, first + (window?.limit ?? rows))

  const fieldIds = series.map((s) => s.series_id)
  const flows: Record<string, number[]> = {}
  for (const id of fieldIds) flows[id] = []

  const span = Math.max(end - first, 1)
  let offset = 0
  for (;;) {
    signal?.throwIfAborted()
    const page = await request<HourlyBatchResponseDto>(
      `/projects/${projectId}/tasks/${taskId}/result/hourly`,
      {
        query: {
          fields: fieldIds,
          start: first + offset,
          end,
          limit: Math.max(span - offset, 1),
        },
        signal,
      },
    )
    for (const id of fieldIds) {
      const entry = page.series[id]
      if (!entry) throw new Error(`Missing hourly series ${id} in batch response`)
      for (const v of entry.values) flows[id].push(v)
    }
    if (page.next_start === null) break
    offset = page.next_start - first
  }
  return { absent: false, flows, series, start: first, end, totalRows: rows }
}

/**
 * 单独重试失败的并联评价器(复用同一冻结快照与已封存标准工程解)。
 */
export async function retryEvaluator(
  projectId: number,
  taskId: number,
  input: { evaluator: string; idempotency_key?: string | null },
): Promise<{
  task: Task
  source_task_id: number
  evaluator: string
  replayed: boolean
  hint: string | null
}> {
  const body: RetryEvaluatorRequestDto = {
    evaluator: input.evaluator,
    ...(input.idempotency_key !== undefined ? { idempotency_key: input.idempotency_key } : {}),
  }
  const res = await request<RetryEvaluatorResponseDto>(
    `/projects/${projectId}/tasks/${taskId}/result/evaluators/retry`,
    {
      method: 'POST',
      body,
    },
  )
  return {
    task: taskFromSummary(res.task, projectId),
    source_task_id: res.source_task_id,
    evaluator: res.evaluator,
    replayed: res.replayed,
    hint: res.hint,
  }
}

export interface ImportedEvidenceSummary {
  package_id: number | null
  evidence_kind: string
  evaluator_refs: string[]
  task_summary: Record<string, unknown> | null
  bound_slots_summary: Array<Record<string, unknown>> | null
  created_at: string | null
  read_only: boolean
}

export interface ImportedEvidenceDetail {
  package_id: number
  evidence_kind: string
  read_only: boolean
  package: Record<string, unknown>
  task: Record<string, unknown> | null
  bound_slots: Array<Record<string, unknown>> | null
  evaluator_ref: string | null
  parameters: Record<string, unknown> | null
  solver_summary: Record<string, unknown> | null
  financial_evaluation: Record<string, unknown> | null
  evaluation_reports: Array<Record<string, unknown>>
  evaluator_results: Array<Record<string, unknown>>
}

export interface PostSolveConfigListItem {
  config: {
    id: number
    project_id: number
    name: string
    evaluator_ref: string
    parameters: Record<string, unknown>
    slot_bindings: Array<{ task_id: number; role?: string | null; evidence_package_id?: number | null }>
    revision: number
    created_at: string | null
    updated_at: string | null
  }
  latest_run: {
    id: number
    status: string
    waiting_task_ids: number[]
    termination_reason: Record<string, unknown> | null
    created_at: string | null
    finished_at: string | null
  } | null
  latest_evidence_package_id: number | null
  external_update_available: boolean
  external_updates: Array<{
    task_id: number
    sealed_evidence_package_id: number
    latest_evidence_package_id: number
  }>
}

/**
 * 列出宿主项目已导入的只读历史封存证据（不依赖本地 Task 记录，ADR-0026）。
 */
export async function listImportedEvidence(
  projectId: number,
  signal?: AbortSignal,
): Promise<ImportedEvidenceSummary[]> {
  const res = await request<{ items: ImportedEvidenceSummary[] }>(
    `/projects/${projectId}/imported-evidence`,
    { signal },
  )
  return res.items ?? []
}

/**
 * 直接打开宿主项目某条已导入只读历史封存证据（涵盖单任务与跨项目报告）。
 */
export async function getImportedEvidence(
  projectId: number,
  packageId: number,
  signal?: AbortSignal,
): Promise<ImportedEvidenceDetail> {
  const res = await request<{ evidence: ImportedEvidenceDetail }>(
    `/projects/${projectId}/imported-evidence/${packageId}`,
    { signal },
  )
  return res.evidence
}

/**
 * 列出宿主项目算后评价配置与最新运行/修订状态。
 */
export async function listPostSolveEvaluations(
  projectId: number,
  taskId?: number,
  signal?: AbortSignal,
): Promise<PostSolveConfigListItem[]> {
  const res = await request<{ items: PostSolveConfigListItem[] }>(
    `/projects/${projectId}/post-solve-evaluations`,
    {
      query: taskId !== undefined ? { task_id: taskId } : undefined,
      signal,
    },
  )
  return res.items ?? []
}

export interface PostSolveRevisionItem {
  evidence_package_id: number
  post_solve_eval_run_id: number
  config_revision: number
  evaluator_ref: string
  status: string
  created_at: string | null
}

export interface PostSolveEvidenceDetail {
  evidence_package_id: number
  evidence_kind: string
  status: string
  created_at: string | null
  content: {
    schema?: string
    schema_version?: string
    evidence_kind?: string
    evaluator_ref?: string
    config_id?: number
    config_revision?: number
    post_solve_eval_run_id?: number
    parameters?: Record<string, unknown>
    bound_slots?: Array<Record<string, unknown>>
    compute_result?: {
      outputs?: {
        evaluation_reports?: Array<Record<string, unknown>>
        financial_evaluation?: Record<string, unknown> | null
        evaluator_results?: Array<Record<string, unknown>>
      }
    }
  }
}

/**
 * 保存宿主项目算后评价配置并按结构化等价比对触发反应式增量重算。
 */
export async function savePostSolveEvaluation(
  projectId: number,
  input: {
    config_id?: number | null
    name: string
    evaluator_ref: string
    parameters: Record<string, unknown>
    slot_bindings: Array<{ task_id: number; role?: string | null; evidence_package_id?: number | null }>
  },
): Promise<{ config: PostSolveConfigListItem['config']; run: PostSolveConfigListItem['latest_run']; reused: boolean }> {
  return request(`/projects/${projectId}/post-solve-evaluations`, {
    method: 'POST',
    body: input,
  })
}

/**
 * 列出指定算后评价配置的全部追加式不可变证据修订。
 */
export async function listPostSolveRevisions(
  projectId: number,
  configId: number,
  signal?: AbortSignal,
): Promise<PostSolveRevisionItem[]> {
  const res = await request<{ revisions: PostSolveRevisionItem[] }>(
    `/projects/${projectId}/post-solve-evaluations/${configId}/revisions`,
    { signal },
  )
  return res.revisions ?? []
}

/**
 * 读取宿主项目值封存的算后评价证据载荷。
 */
export async function getPostSolveEvidence(
  projectId: number,
  packageId: number,
  signal?: AbortSignal,
): Promise<PostSolveEvidenceDetail> {
  const res = await request<{ evidence: PostSolveEvidenceDetail }>(
    `/projects/${projectId}/post-solve-evaluations/evidence/${packageId}`,
    { signal },
  )
  return res.evidence
}

export interface SelectablePostSolveTask {
  task_id: number
  project_id: number
  project_name: string
  is_current_project: boolean
  status: string
  has_feasible_solution: boolean | null
  created_at: string | null
  discount_rate: string | number | null
  currency: string | null
  label: string
}

/**
 * 列出当前用户可访问的跨项目算后评价可选任务（含 completed / running / queued）。
 */
export async function listSelectablePostSolveTasks(
  projectId: number,
  signal?: AbortSignal,
): Promise<SelectablePostSolveTask[]> {
  const res = await request<{ items: SelectablePostSolveTask[] }>(
    `/projects/${projectId}/post-solve-evaluations/selectable-tasks`,
    { signal },
  )
  return res.items ?? []
}

export interface SensitivityTargetItem {
  item_id: string
  properties: string[]
}

export interface SensitivityTargetPort {
  port_id: string
  carrier: string | null
  components: string[]
}

export interface SensitivityTargetDevice {
  device_id: string
  model_ref: string | null
  construction_items: SensitivityTargetItem[]
  maintenance_items: SensitivityTargetItem[]
  ports: SensitivityTargetPort[]
}

export interface SensitivityTargetsResponse {
  task_id: number
  project_id: number
  carriers: string[]
  devices: SensitivityTargetDevice[]
}

/**
 * 从指定任务的冻结快照中发现细粒度财务敏感性扰动目标（能源载体、设备费用项与端口分量）。
 */
export async function getSensitivityTargets(
  projectId: number,
  taskId: number,
  signal?: AbortSignal,
): Promise<SensitivityTargetsResponse> {
  return request<SensitivityTargetsResponse>(
    `/projects/${projectId}/post-solve-evaluations/sensitivity-targets`,
    { query: { task_id: taskId }, signal },
  )
}
