/**
 * 建模页快捷生成数据序列后的任务轮询纯状态裁决（无 React / 网络依赖，便于确定性单测）。
 */

export interface QuickRegenTaskSnapshot {
  id: number
  status: string
}

export type QuickRegenPollAction =
  | { kind: 'keep_polling' }
  | { kind: 'completed'; refreshList: true }
  | { kind: 'failed'; status: string }
  | { kind: 'missing' }
  | { kind: 'superseded'; newerTaskId: number; refreshList: true }

export function resolveQuickRegenPollAction(
  targetTaskId: number,
  latestTask: QuickRegenTaskSnapshot | null | undefined,
): QuickRegenPollAction {
  if (!latestTask) {
    return { kind: 'missing' }
  }
  if (latestTask.id < targetTaskId) {
    return { kind: 'keep_polling' }
  }
  if (latestTask.id > targetTaskId) {
    return { kind: 'superseded', newerTaskId: latestTask.id, refreshList: true }
  }
  const st = latestTask.status
  if (st === 'queued' || st === 'running' || st === 'cancelling') {
    return { kind: 'keep_polling' }
  }
  if (st === 'completed') {
    return { kind: 'completed', refreshList: true }
  }
  return { kind: 'failed', status: st }
}
