/**
 * 任务 feature 纯 mapper: 后端任务 DTO → 前端领域模型。
 *
 * 全部函数为纯函数: 不访问网络、缓存或 React 状态, 不导入 HTTP 层。
 * 可信响应直接消费具名键: 列表/详情/提交/取消/重试/冻结输入/载入均为
 * 唯一精确信封, 不做 {items}/{key}/裸数组并集猜测, 不以 ??0/'' 补任何
 * 列(与 application/tasks/views.py 同形); 后端可空事实原样透传为 null
 * (idempotency_key/progress.attempt_no/progress.updated_at 等)。
 * completed_at/latest_* 仅列表项携带(详情/提交一律 null, 不反查);
 * 无 project_id/deadline 键(后端未发布, 不猜测: project_id
 * 取请求作用域入参, deadline 恒为 null)。
 * 畸形体自然抛错可见, 不伪装成功。
 */

import type {
  Diagnostic,
  Severity,
  Task,
  TaskAttempt,
  TaskDetail,
  TaskInputs,
} from '../../types'
import type {
  TaskCancelResponseDto,
  TaskCreateResponseDto,
  TaskDetailResponseDto,
  TaskDiagDto,
  TaskEvidenceDto,
  TaskInputsResponseDto,
  TaskListItemDto,
  TaskListResponseDto,
  TaskRetryResponseDto,
  TaskSummaryDto,
} from './contracts'

/** 后端任务摘要(task_summary) → 前端 Task(列表项三项另见 taskFromListItem)。 */
export function taskFromSummary(s: TaskSummaryDto, projectId: number): Task {
  return {
    id: s.id,
    project_id: projectId,
    type: s.type,
    status: s.status,
    business_outcome: s.business_outcome,
    // idempotency_key 可空事实原样透传(比较处按缺席处理, 见 TasksPage 重复提示)。
    idempotency_key: s.idempotency_key,
    calc_snapshot_id: s.calc_snapshot_id,
    requested_by: s.requested_by,
    requested_at: s.requested_at,
    priority: s.priority,
    // 后端摘要/详情均无 deadline 键: 恒为 null, 不猜测。
    deadline: null,
    superseded_by_task_id: s.superseded_by_task_id,
    attempt_count: s.attempt_count,
    max_attempts: s.max_attempts,
    created_at: s.created_at,
    updated_at: s.updated_at,
    result_available: s.result_available === true,
    // 列表预取三项仅列表项携带: 摘要默认 null(详情/提交与旧行为一致)。
    completed_at: null,
    latest_package_id: null,
    latest_evidence_status: null,
    summary: s.summary,
  }
}

/** 后端任务列表项(含批量预取三项) → 前端 Task。 */
export function taskFromListItem(item: TaskListItemDto, projectId: number): Task {
  return {
    ...taskFromSummary(item, projectId),
    completed_at: item.completed_at,
    latest_package_id: item.latest_package_id,
    latest_evidence_status: item.latest_evidence_status,
  }
}

/** 后端任务列表信封 {items, next_cursor} → 列表项模型(直接消费具名键)。 */
export function taskListFromServer(body: TaskListResponseDto, projectId: number): Task[] {
  return body.items.map((t) => taskFromListItem(t, projectId))
}

const LEGACY_TASK_LIFECYCLE_MESSAGE_KEYS: Record<string, string> = {
  '任务已排队': 'ies.task.diag.queued',
  '手动重试已排队': 'ies.task.diag.retry_queued',
  '任务完成': 'ies.task.diag.completed',
  '任务已取消': 'ies.task.diag.cancelled',
  '数据集整体重新生成任务已入队': 'ies.task.diag.regen_queued',
  '数据集整体重新生成完成': 'ies.task.diag.regen_completed',
}

interface ResolvedTaskDiag {
  message_key: string
  params: Record<string, unknown>
  fix_hint_key: string | null
}

function extractReasonCode(ctx: Record<string, unknown>): string | null {
  if (typeof ctx.reason_code === 'string' && ctx.reason_code.trim()) {
    return ctx.reason_code.trim()
  }
  if (typeof ctx.reason === 'string' && ctx.reason.trim()) {
    return ctx.reason.trim()
  }
  return null
}

function resolveTaskDiag(
  code: string | null,
  rawMessage: string,
  context: Record<string, unknown> | null,
): ResolvedTaskDiag {
  const ctx = context && typeof context === 'object' ? context : {}
  const ctxMessageKey = typeof ctx.message_key === 'string' && ctx.message_key.trim() ? ctx.message_key.trim() : null
  const ctxFixHintKey = typeof ctx.fix_hint_key === 'string' && ctx.fix_hint_key.trim() ? ctx.fix_hint_key.trim() : null
  const event = typeof ctx.event === 'string' ? ctx.event.trim() : null
  const stage = typeof ctx.stage === 'string' && ctx.stage.trim() ? ctx.stage.trim() : null
  const reasonCode = extractReasonCode(ctx)

  if (
    code === 'TASK-RESOURCE-001'
    || ctxMessageKey === 'ies.diag.task.resource_exhausted'
    || ctxMessageKey === 'ies.diag.task.resource_exhausted_detail'
  ) {
    const messageKey = !reasonCode
      ? 'ies.diag.raw'
      : stage
        ? 'ies.diag.task.resource_exhausted_detail'
        : 'ies.diag.task.resource_exhausted'
    return {
      message_key: messageKey,
      params: {
        ...ctx,
        ...(stage ? { stage } : {}),
        ...(reasonCode ? { reason_code: reasonCode, reason: reasonCode } : {}),
        message: rawMessage,
      },
      fix_hint_key: ctxFixHintKey ?? 'ies.fix.task.resource_exhausted',
    }
  }

  if (
    code === 'TASK-TIMEOUT-001'
    || ctxMessageKey === 'ies.diag.task.timeout'
    || ctxMessageKey === 'ies.diag.task.timeout_generic'
  ) {
    const hasTaskId = ctx.task_id !== undefined && ctx.task_id !== null
    const hasSeconds = ctx.seconds !== undefined && ctx.seconds !== null
    const messageKey = hasTaskId && hasSeconds
      ? 'ies.diag.task.timeout'
      : hasTaskId
        ? 'ies.diag.task.timeout_generic'
        : 'ies.diag.raw'
    return {
      message_key: messageKey,
      params: { ...ctx, message: rawMessage },
      fix_hint_key: ctxFixHintKey ?? 'ies.fix.task.timeout',
    }
  }

  if (code === 'TASK-SOLVE-001' || ctxMessageKey === 'ies.diag.task.solve_failed_detail') {
    if (
      ctxMessageKey === 'ies.diag.task.exec_unavailable'
      || ctxMessageKey === 'ies.diag.task.solver_contract_incompatible'
      || ctxMessageKey === 'ies.diag.task.solver_bundle_contract_incompatible'
      || ctxMessageKey === 'ies.diag.task.solver_math_model_incompatible'
      || ctxMessageKey === 'ies.diag.task.solver_bundle_math_model_incompatible'
      || ctxMessageKey === 'ies.diag.task.bundle_validation_failed'
    ) {
      const defaultFix =
        ctxMessageKey === 'ies.diag.task.solver_contract_incompatible'
        || ctxMessageKey === 'ies.diag.task.solver_bundle_contract_incompatible'
        || ctxMessageKey === 'ies.diag.task.solver_math_model_incompatible'
        || ctxMessageKey === 'ies.diag.task.solver_bundle_math_model_incompatible'
          ? 'ies.fix.task.solver_math_incompatible'
          : 'ies.fix.task.exec_unavailable'
      return {
        message_key: ctxMessageKey,
        params: { ...ctx, message: rawMessage },
        fix_hint_key: ctxFixHintKey ?? defaultFix,
      }
    }
    const hasTaskId = ctx.task_id !== undefined && ctx.task_id !== null
    if (hasTaskId && stage && reasonCode) {
      return {
        message_key: 'ies.diag.task.solve_failed_detail',
        params: {
          ...ctx,
          stage,
          reason_code: reasonCode,
          reason: reasonCode,
          message: rawMessage,
        },
        fix_hint_key: ctxFixHintKey ?? 'ies.fix.task.solve_failed',
      }
    }
    if (hasTaskId && reasonCode) {
      return {
        message_key: 'ies.diag.task.solve_failed',
        params: {
          ...ctx,
          reason_code: reasonCode,
          reason: reasonCode,
          message: rawMessage,
        },
        fix_hint_key: ctxFixHintKey ?? 'ies.fix.task.solve_failed',
      }
    }
    return {
      message_key: 'ies.diag.raw',
      params: { ...ctx, message: rawMessage },
      fix_hint_key: ctxFixHintKey ?? 'ies.fix.task.solve_failed',
    }
  }

  if (ctxMessageKey) {
    return {
      message_key: ctxMessageKey,
      params: { ...ctx, message: rawMessage },
      fix_hint_key: ctxFixHintKey,
    }
  }

  if (code === 'TASK-COMPLETE-001' || code === 'TASK_COMPLETED') {
    return {
      message_key: event === 'dataset_regeneration_completed' ? 'ies.task.diag.regen_completed' : 'ies.task.diag.completed',
      params: { ...ctx, message: rawMessage },
      fix_hint_key: ctxFixHintKey,
    }
  }

  if (code === 'TASK-CANCEL-001' || code === 'TASK_CANCELLED') {
    return {
      message_key: 'ies.task.diag.cancelled',
      params: { ...ctx, message: rawMessage },
      fix_hint_key: ctxFixHintKey,
    }
  }

  if (code === 'TASK-QUEUE-001' || code === 'TASK_QUEUED') {
    if (event === 'retry_queued' || ctx.retry === true) {
      return { message_key: 'ies.task.diag.retry_queued', params: { ...ctx, message: rawMessage }, fix_hint_key: ctxFixHintKey }
    }
    if (event === 'queued') {
      return { message_key: 'ies.task.diag.queued', params: { ...ctx, message: rawMessage }, fix_hint_key: ctxFixHintKey }
    }
    if (event === 'regen_queued' || event === 'dataset_regeneration_queued') {
      return { message_key: 'ies.task.diag.regen_queued', params: { ...ctx, message: rawMessage }, fix_hint_key: ctxFixHintKey }
    }
    if (event === 'evaluator_retry_queued') {
      return { message_key: 'ies.task.diag.evaluator_retry_queued', params: { ...ctx, message: rawMessage }, fix_hint_key: ctxFixHintKey }
    }
    // Bounded legacy fallback for historical rows without context.event (and external emitters).
    const trimmed = rawMessage.trim()
    const exactKey = LEGACY_TASK_LIFECYCLE_MESSAGE_KEYS[trimmed]
    if (exactKey) {
      return { message_key: exactKey, params: { ...ctx, message: rawMessage }, fix_hint_key: ctxFixHintKey }
    }
    const evalRetry = trimmed.match(/^单项评价器重试已排队:\s*(.+)$/)
    if (evalRetry && evalRetry[1]) {
      return {
        message_key: 'ies.task.diag.evaluator_retry_queued',
        params: { ...ctx, message: rawMessage, evaluator: evalRetry[1].trim() },
        fix_hint_key: ctxFixHintKey,
      }
    }
  }

  return { message_key: 'ies.diag.raw', params: { ...ctx, message: rawMessage }, fix_hint_key: ctxFixHintKey }
}

/**
 * 后端任务诊断行 → 前端 Diagnostic(与生产者 task_diagnostics 表同口径:
 * level/message/created_at 非空直接消费; code 可空, 缺席用显式展示标签,
 * 不伪造服务端身份; 无 trace_id 键, 恒为 null)。
 */
export function taskDiagFromServer(d: TaskDiagDto): Diagnostic {
  const level = d.level
  const severity: Severity =
    level === 'blocking' ? 'blocking' : level === 'warning' ? 'warning' : level === 'info' ? 'info' : 'error'
  const resolved = resolveTaskDiag(d.code, d.message, d.context)
  return {
    code: d.code ?? 'TASK-DIAG',
    message_key: resolved.message_key,
    params: resolved.params,
    severity,
    blocking: level === 'blocking' || level === 'error',
    location: null,
    fix_hint_key: resolved.fix_hint_key,
    ref_ids: [],
    occurred_at: d.created_at,
    source: 'task',
    trace_id: null,
    project_id: null,
    task_id: null,
    suppressed: false,
  }
}

/** 后端任务详情 {task} → 前端 TaskDetail(直接消费具名键)。 */
export function taskDetailFromServer(body: TaskDetailResponseDto, projectId: number): TaskDetail {
  const d = body.task
  const base = taskFromSummary(d, projectId)
  const attempts: TaskAttempt[] = d.attempts.map((a) => ({
    attempt_no: a.attempt_no,
    worker_id: a.worker_id,
    status: a.status,
    stop_reason: a.stop_reason,
    started_at: a.started_at,
    finished_at: a.finished_at,
  }))
  const p = d.progress
  return {
    ...base,
    attempts,
    current_lease: d.current_lease,
    progress: {
      task_id: base.id,
      status: base.status,
      // 进度可空事实原样透传(界面不消费 attempt_no/updated_at, 见 TaskProgress)。
      attempt_no: p.attempt_no,
      percent: p.percent,
      stage: p.stage,
      detail: p.detail ?? {},
      updated_at: p.updated_at,
      source: p.source === 'redis' ? 'redis' : 'pg',
      retry: false,
    },
    diagnostics: d.diagnostics.map(taskDiagFromServer),
    // 详情体无 evidence 键: 空数组(补充读取见 api.get, 不在此探测)。
    evidence: [],
    calc_snapshot: d.calc_snapshot,
  }
}

/** 提交/取消/重试响应 {task, ...} → 前端 Task(只消费 task 具名键)。 */
export function taskFromCreateResponse(res: TaskCreateResponseDto, projectId: number): Task {
  return taskFromSummary(res.task, projectId)
}

/** 取消响应 {task, ...} → 前端 Task。 */
export function taskFromCancelResponse(res: TaskCancelResponseDto, projectId: number): Task {
  return taskFromSummary(res.task, projectId)
}

/** 重试响应 {task} → 前端 Task。 */
export function taskFromRetryResponse(res: TaskRetryResponseDto, projectId: number): Task {
  return taskFromSummary(res.task, projectId)
}

/** 冻结输入 {inputs} → 前端 TaskInputs(直接消费具名键, 无快照为 null)。 */
export function taskInputsFromServer(body: TaskInputsResponseDto): TaskInputs {
  const v = body.inputs
  const snap = v.snapshot
  return {
    task: {
      id: v.task.id,
      type: v.task.type,
      status: v.task.status,
      calc_snapshot_id: v.task.calc_snapshot_id,
    },
    snapshot:
      snap === null
        ? null
        : {
            id: snap.id,
            project_version_id: snap.project_version_id,
            dataset_version_ids: snap.dataset_version_ids,
            calc_config_snapshot: snap.calc_config_snapshot,
            device_models: snap.device_models,
            evaluation: snap.evaluation,
            schema_version: snap.schema_version,
            random_seed: snap.random_seed,
          },
    frozen_refs: {
      planning_revision: v.frozen_refs.planning_revision,
      finance_profile_id: v.frozen_refs.finance_profile_id,
      finance_revision: v.frozen_refs.finance_revision,
    },
  }
}

/** 载入响应 {draft, config_revision} → 新草稿 revision 与配置 revision。 */
export function loadDraftFromServer(body: { draft: { revision: number }; config_revision: number | null }): {
  draftRevision: number
  configRevision: number | null
} {
  return {
    draftRevision: body.draft.revision,
    configRevision: body.config_revision,
  }
}

/** 冻结数值 → 表单文本(有限 number 或数值字符串才映射, 其余返回 null 表缺席)。 */
export function frozenNumText(v: unknown): string | null {
  if (typeof v === 'number' && Number.isFinite(v)) return String(v)
  if (typeof v === 'string' && v.trim() !== '' && Number.isFinite(Number(v))) return v.trim()
  return null
}

/** 冻结字符串(非空字符串才采用, 其余返回 null 表缺席)。 */
export function frozenStr(v: unknown): string | null {
  return typeof v === 'string' && v !== '' ? v : null
}

/** 冻结评价确认块 → 单行摘要(缺席项以 — 占位, 不猜测; 默认中文兼容单测与契约)。 */
export function describeFrozenEvaluation(
  evaluation: Record<string, unknown>,
  locale: 'zh' | 'en' = 'zh',
): string {
  const parts: string[] = []
  const years = frozenNumText(evaluation.evaluation_years)
  const period = frozenNumText(evaluation.construction_period)
  const operation = frozenNumText(evaluation.operation_years)
  const rate = frozenNumText(evaluation.discount_rate)
  if (years !== null) parts.push(`E${years}`)
  if (period !== null) parts.push(`K${period}`)
  if (operation !== null) parts.push(`N${operation}`)
  if (rate !== null) parts.push(`r${rate}`)
  if (Array.isArray(evaluation.construction_payments)) {
    const n = evaluation.construction_payments.length
    parts.push(locale === 'en' ? `${n} payment${n === 1 ? '' : 's'}` : `付款${n}笔`)
  }
  const by = evaluation.confirmed_by
  if (typeof by === 'number' && Number.isFinite(by)) {
    parts.push(locale === 'en' ? `confirmed by #${by}` : `确认人#${by}`)
  }
  const at = frozenStr(evaluation.confirmed_at)
  if (at !== null) {
    if (locale === 'en') {
      const parsed = new Date(at)
      parts.push(Number.isNaN(parsed.getTime()) ? at : parsed.toISOString().slice(0, 16).replace('T', ' ') + ' UTC')
    } else {
      parts.push(at)
    }
  }
  return parts.length > 0 ? parts.join(' · ') : '—'
}

/** 冻结计算配置正文 → 单行摘要(缺席以 — 占位, 不猜测)。 */
export function describeFrozenConfig(body: Record<string, unknown>): string {
  const parts = [
    frozenStr(body.mode),
    frozenStr(body.generator),
    frozenStr(body.solver),
    frozenStr(body.algorithm),
  ].filter((x): x is string => x !== null)
  const ref = body.config_ref
  if (typeof ref === 'object' && ref !== null) {
    const rev = (ref as Record<string, unknown>).revision
    if (typeof rev === 'number' && Number.isFinite(rev)) parts.push(`revision v${rev}`)
  }
  return parts.length > 0 ? parts.join(' · ') : '—'
}

/** 冻结财务引用 → 单行摘要(缺席以 — 占位, 不猜测)。 */
export function describeFrozenFinance(profileId: string | null, revision: number | null): string {
  if (profileId === null && revision === null) return '—'
  const parts: string[] = []
  if (profileId !== null) parts.push(profileId)
  if (revision !== null) parts.push(`revision v${revision}`)
  return parts.join(' · ')
}

/** 证据身份 → 前端证据包摘要行(tasks.get 补充读取专用)。 */
export function evidenceFromServer(evidence: TaskEvidenceDto): {
  package_id: number
  object_id: number
  status: 'complete' | 'partial' | 'invalid'
} {
  return {
    package_id: evidence.id,
    object_id: evidence.object_id,
    status: evidence.status,
  }
}
