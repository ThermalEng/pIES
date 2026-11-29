/**
 * 结果与评估 feature API 客户端(直接消费唯一后端 DTO 契约)。
 *
 * 规范:
 * - 消费对应 contracts 中定义的具体响应 DTO, 不做 oneOf/asList/asRecord 形状猜测;
 * - 错误由底层 request 统一直达标准 ApiError 信封;
 * - 不设立模块级业务缓存, 遵循 0.14 退出标准。
 */

import { request } from '../../shared/http'
import { collectHourlyValues } from '../../api/hourlyPages'
import type { Task } from '../../types'
import { taskFromSummary } from '../tasks/mappers'
import type {
  AssessEnvelopeDto,
  AssessRequestDto,
  AssessmentListEnvelopeDto,
  HourlyResponseDto,
  ResultViewEnvelopeDto,
  RetryEvaluatorRequestDto,
  RetryEvaluatorResponseDto,
  SelectResultEnvelopeDto,
  SelectResultRequestDto,
} from './contracts'
import type {
  AssessmentType,
  HourlyRead,
  HourlySeriesMeta,
  ResultAssessment,
  ResultSelection,
  TaskResult,
} from './model'
import {
  mapAssessmentDtoToModel,
  mapResultViewDtoToModel,
  mapSelectionDtoToModel,
} from './mappers'

/**
 * 获取任务结果视图(四维结论、指标摘要、财务评价与快照引用)。
 */
export async function getResult(projectId: number, taskId: number, signal?: AbortSignal): Promise<TaskResult> {
  const envelope = await request<ResultViewEnvelopeDto>(
    `/projects/${projectId}/tasks/${taskId}/result`,
    { signal },
  )
  return mapResultViewDtoToModel(envelope.result)
}

/**
 * 获取任务评估历史(不可变追加式, 时间倒序)。
 */
export async function listAssessments(
  projectId: number,
  taskId: number,
  signal?: AbortSignal,
): Promise<ResultAssessment[]> {
  const envelope = await request<AssessmentListEnvelopeDto>(
    `/projects/${projectId}/tasks/${taskId}/result/assessments`,
    { signal },
  )
  return envelope.items.map(mapAssessmentDtoToModel)
}

/**
 * 触发系统四维检查(创建新评估记录)。
 */
export async function assess(
  projectId: number,
  taskId: number,
  assessmentType: AssessmentType = 'full',
): Promise<ResultAssessment> {
  const body: AssessRequestDto = { assessment_type: assessmentType }
  const envelope = await request<AssessEnvelopeDto>(
    `/projects/${projectId}/tasks/${taskId}/result/assess`,
    {
      method: 'POST',
      body,
    },
  )
  return mapAssessmentDtoToModel(envelope.assessment)
}

/**
 * 选择结果(保存所选解标识)。
 */
export async function select(
  projectId: number,
  taskId: number,
  input: { result_index_id: number; reason?: string },
): Promise<ResultSelection> {
  const body: SelectResultRequestDto = {
    solution_id: input.result_index_id,
    selection_type: 'adopt',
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
 * 逐时结果读取(序列和分页串行查询, 声明列表全量消费)。
 */
export async function readHourly(
  projectId: number, taskId: number, window?: { start: number; limit: number },
  signal?: AbortSignal,
): Promise<HourlyRead> {
  const envelope = await request<ResultViewEnvelopeDto>(
    `/projects/${projectId}/tasks/${taskId}/result`,
    { signal },
  )
  const rawRefs = envelope.result.hourly_refs
  if (rawRefs === null || rawRefs.length === 0) return { absent: true }
  const ref = rawRefs[0]
  if (ref.series.length === 0) return { absent: true }

  const series: HourlySeriesMeta[] = ref.series.map((s) => ({ ...s }))
  const rows = ref.rows
  const first = Math.min(Math.max(window?.start ?? 0, 0), Math.max(rows - 1, 0))
  const end = Math.min(rows, first + (window?.limit ?? rows))

  const flows: Record<string, number[]> = {}
  for (const meta of series) {
    const values = await collectHourlyValues(
      async (start, limit) => {
        signal?.throwIfAborted()
        const page = await request<HourlyResponseDto>(
          `/projects/${projectId}/tasks/${taskId}/result/hourly`,
          {
            query: { field: meta.series_id, start: first + start, end, limit },
            signal,
          },
        )
        return { values: page.values, next_start: page.next_start === null ? null : page.next_start - first }
      },
      end - first,
    )
    flows[meta.series_id] = values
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
