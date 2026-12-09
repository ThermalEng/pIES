/**
 * 结果 feature 前后端契约(与后端 HTTP JSON 字段一一对应, snake_case)。
 *
 * 端点(与后端 iesplan/api/results.py 一致):
 *   GET  /api/projects/{pid}/tasks/{tid}/result                  结果视图 → {result: {...}}
 *   POST /api/projects/{pid}/tasks/{tid}/result/select           选择结果 → {selection: {...}, diff: ...}
 *   GET  /api/projects/{pid}/tasks/{tid}/result/diff             选中差异预览 → {diff: ...}
 *   GET  /api/projects/{pid}/tasks/{tid}/result/hourly           逐时结果查询 → 裸对象
 *   POST /api/projects/{pid}/tasks/{tid}/result/evaluators/retry 单项评价器重试
 */

import type {
  EvaluationReportBlock,
  EvaluatorResultEntry,
  FinancialAbsence,
  FinancialEvaluationBlock,
  MetricValue,
  PlanningSolution,
  SnapshotRefs,
  SolverSummary,
} from '../../types'
import type { TaskSummaryDto } from '../tasks/contracts'

export type {
  EvaluationReportBlock,
  EvaluatorResultEntry,
  FinancialAbsence,
  FinancialEvaluationBlock,
  MetricValue,
  PlanningSolution,
  SnapshotRefs,
}

/** 选择结果请求体(POST .../result/select)。 */
export interface SelectResultRequestDto {
  solution_id: number
  selection_type: 'adopt' | 'reference'
  reference_rule?: string | null
  reason?: string | null
}

/** 结果选择记录 DTO。 */
export interface ResultSelectionDto {
  id: number
  project_id: number
  result_index_id: number
  selected_by: number
  selected_at: string
  reason: string | null
  is_current: boolean
}

/** 选择结果响应 DTO(POST .../result/select)。 */
export interface SelectResultEnvelopeDto {
  selection: ResultSelectionDto
  diff: unknown | null
}

/** 逐时序列元数据 DTO(封存在结果视图 hourly_refs[].series)。 */
export type HourlySeriesMetaDto = { series_id: string; unit: string } & (
  | { kind: 'device'; instance_id: string; variable_id: string }
  | { kind: 'system'; block: string; variable: string }
)

/** 逐时引用组 DTO。 */
export interface HourlyRefGroupDto {
  series: HourlySeriesMetaDto[]
  rows: number
}

/** 结果视图主体 DTO(后端 results_app.result_view 输出)。 */
export interface TaskResultViewDto {
  task: {
    id: number
    type: string
    status: string
    business_outcome: string | null
    calc_snapshot_id: number | null
  }
  evidence_status: 'no_evidence' | 'available'
  evidence: {
    id: number
    status: string
    object_id: number | null
    attempt_id: number | null
    created_at: string
  } | null
  metrics_summary: Record<string, MetricValue> | null
  solver_summary: SolverSummary | null
  financial_evaluation: FinancialEvaluationBlock | null
  financial_absence: FinancialAbsence
  planning_solution: PlanningSolution | null
  snapshot_refs: SnapshotRefs | null
  hourly_refs: HourlyRefGroupDto[] | null
  selection: Omit<ResultSelectionDto, 'project_id' | 'is_current'> | null
  evaluator_results?: EvaluatorResultEntry[]
  evaluation_reports?: EvaluationReportBlock[]
}

/** 单评价器重试请求体(POST .../result/evaluators/retry)。 */
export interface RetryEvaluatorRequestDto {
  evaluator: string
  idempotency_key?: string | null
}

/** 单评价器重试响应 DTO(POST .../result/evaluators/retry)。 */
export interface RetryEvaluatorResponseDto {
  task: TaskSummaryDto
  source_task_id: number
  evaluator: string
  replayed: boolean
  hint: string | null
}

/** 结果视图响应 DTO(GET .../result)。 */
export interface ResultViewEnvelopeDto {
  result: TaskResultViewDto
}

/** 逐时分页响应 DTO(GET .../result/hourly?field=...)。 */
export type HourlyResponseDto = (
  | { kind: 'device'; instance_id: string; variable_id: string }
  | { kind: 'system'; block: string; variable: string }
) & {
  field: string
  unit: string
  start: number
  end: number
  values: number[]
  next_start: number | null
  total_rows: number
}

/** 逐时单遍批量分页响应 DTO(GET .../result/hourly?fields=...&fields=...)。 */
export type HourlyBatchSeriesEntryDto = (
  | { kind: 'device'; instance_id: string; variable_id: string }
  | { kind: 'system'; block: string; variable: string }
) & {
  field: string
  unit: string
  values: number[]
}

export interface HourlyBatchResponseDto {
  start: number
  end: number
  next_start: number | null
  total_rows: number
  series: Record<string, HourlyBatchSeriesEntryDto>
}
