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
