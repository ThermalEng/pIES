/**
 * 任务 feature 公开入口定向测试(无浏览器依赖)。
 *
 * 覆盖 `src/features/tasks` 公开入口的纯映射与表单装配:
 * 1. 摘要/列表/详情/冻结输入/载入/证据的精确信封消费(具名键直读, 无并集猜测);
 * 2. 真实可空语义透传(idempotency_key null/completed 三项缺席 null/
 *    progress 可空 null/诊断 code 可空展示标签, 无快照为 null);
 * 3. 表单↔工作输入往返与提交装配(评价顶层字段、幂等键形态、空串不静默变 0);
 * 4. 冻结摘要文本与缺席占位。
 * 不测试畸形信封: 可信内部交接无运行时守卫, 缺席自然抛错, 不设重复校验。
 *
 * 纯 Node 环境(无浏览器/无 React): 用 esbuild 把公开入口打包为 CJS 后
 * 直接调用(与 tests/modeling_mappers.test.mjs 同一模式)。
 *
 * 运行(在 frontend 目录, Docker 内):
 *   npx esbuild src/features/tasks/index.ts --bundle --format=cjs \
 *     --outfile=/tmp/b1-tasks.cjs
 *   node tests/tasks_mappers.test.mjs
 */

import { createRequire } from 'node:module'

const require = createRequire(import.meta.url)

let failures = 0
function check(name, cond, detail = '') {
  if (!cond) failures++
  console.log(`[${cond ? 'PASS' : 'FAIL'}] ${name}${detail ? ` — ${detail}` : ''}`)
}

const tk = require('/tmp/b1-tasks.cjs')
const i18n = require('/tmp/b1-i18n.cjs')

function withLocale(locale, fn) {
  const prevLocale = i18n.getLocale()
  const prevDoc = globalThis.document
  const prevWin = globalThis.window
  globalThis.document = { documentElement: { lang: '' } }
  globalThis.window = { localStorage: { getItem: () => locale } }
  try {
    i18n.initializeLocale()
    return fn()
  } finally {
    globalThis.window = { localStorage: { getItem: () => prevLocale } }
    i18n.initializeLocale()
    if (prevDoc === undefined) delete globalThis.document
    else globalThis.document = prevDoc
    if (prevWin === undefined) delete globalThis.window
    else globalThis.window = prevWin
  }
}

{
  const comparison = { mode: 'reference', baseline: { kind: 'declared', currency: 'CNY', evaluation_years: 1,
    annual_net_flows: null, facts: { cap: { axis: 'scalar', unit: 'CNY', values: ['1.00000000000000001'] } } },
    facts: { limit: { kind: 'declared_fact', id: 'cap' } }, comparability: { service_basis: 'same', differences: 'none' } }
  const form = { ...tk.DEFAULT_FORM, constructionPeriod: '0', operationYears: '1', discountRate: '0.08',
    constructionPayments: '[{"t":0,"ratio":1}]', comparison: JSON.stringify(comparison) }
  check('F3 comparison document submitted unchanged', JSON.stringify(tk.parseEvaluation(form)?.comparison) === JSON.stringify(comparison))
  check('F3 comparison working roundtrip', tk.formFromWorking(tk.workingOfForm(form)).comparison === form.comparison)
  check('F3 frozen object restores to document without loss', JSON.stringify(JSON.parse(tk.formFromWorking({
    ...tk.workingOfForm(form), comparison,
  }).comparison)) === JSON.stringify(comparison))
  check('F3 malformed document stays in editable working input', tk.workingOfForm({ ...form, comparison: '{bad' }).comparison === '{bad')
  check('F3 malformed document has field error', tk.evaluationFieldErrors({ ...form, comparison: '{bad' }).comparison === 'ies.task.comparison_invalid')
}

// ---------------------------------------------------------------------------
// 后端形态桩(与 application/tasks/views.py 同形)
// ---------------------------------------------------------------------------

function summary(over = {}) {
  return {
    id: 7,
    type: 'optimization',
    status: 'completed',
    business_outcome: 'normal_completion',
    priority: 0,
    calc_snapshot_id: 41,
    requested_by: 3,
    requested_at: '2026-10-16T10:00:00Z',
    attempt_count: 1,
    max_attempts: 3,
    idempotency_key: 'sub-optimization-r2-abc',
    superseded_by_task_id: null,
    created_at: '2026-10-16T10:00:01Z',
    updated_at: '2026-10-16T10:05:00Z',
    result_available: true,
    summary: { attempt_no: 1, percent: 100, stage: 'done', queue_position: null },
    ...over,
  }
}

// 1. 摘要直读
{
  const t = tk.taskFromSummary(summary(), 4)
  check('summary 直读 id/type/status', t.id === 7 && t.type === 'optimization' && t.status === 'completed')
  check('summary project_id 取请求作用域', t.project_id === 4)
  check('summary 进度块透传', t.summary !== undefined && t.summary.percent === 100)
  check('summary deadline 无键恒 null', t.deadline === null)
  check('summary completed_at 缺席 null', t.completed_at === null && t.latest_package_id === null)
  check('summary result_available 直读', t.result_available === true)
}
// 1b. idempotency_key 可空事实透传(历史行真实 null)
{
  const t = tk.taskFromSummary(summary({ idempotency_key: null }), 4)
  check('idempotency null 透传', t.idempotency_key === null)
}
// 2. 列表项三项
{
  const t = tk.taskFromListItem(
    { ...summary(), completed_at: '2026-10-16T10:05:00Z', latest_package_id: 9, latest_evidence_status: 'complete' },
    4,
  )
  check('列表三项透传', t.completed_at === '2026-10-16T10:05:00Z' && t.latest_package_id === 9 && t.latest_evidence_status === 'complete')
  const u = tk.taskFromListItem({ ...summary(), status: 'running', completed_at: null, latest_package_id: null, latest_evidence_status: null }, 4)
  check('非完成三项恒 null', u.completed_at === null && u.latest_package_id === null)
}
// 3. 列表信封精确 {items, next_cursor}
{
  const items = tk.taskListFromServer({ items: [summary(), summary({ id: 8 })], next_cursor: 8 }, 4)
  check('列表信封直读', items.length === 2 && items[1].id === 8 && items[1].project_id === 4)
}
// 4. 详情全量
{
  const d = tk.taskDetailFromServer(
    {
      task: {
        ...summary(),
        calc_snapshot: { id: 41, random_seed: 7, config_revision: 2, config_project_id: 4 },
        attempts: [{ id: 11, attempt_no: 1, status: 'succeeded', worker_id: 'w1', stop_reason: null, started_at: '2026-10-16T10:00:02Z', finished_at: '2026-10-16T10:05:00Z' }],
        current_lease: null,
        progress: { attempt_no: 1, percent: 100, stage: 'done', detail: {}, updated_at: '2026-10-16T10:05:00Z', source: 'pg' },
        diagnostics: [{ id: 1, level: 'error', code: 'TASK-DATA-001', message: 'boom', stack_trace: null, context: null, attempt_id: 11, created_at: '2026-10-16T10:05:01Z' }],
      },
    },
    4,
  )
  check('详情尝试映射', d.attempts.length === 1 && d.attempts[0].status === 'succeeded' && d.attempts[0].worker_id === 'w1')
  check('详情进度合成 task/status', d.progress.task_id === 7 && d.progress.status === 'completed' && d.progress.source === 'pg')
  check('详情诊断映射', d.diagnostics.length === 1 && d.diagnostics[0].code === 'TASK-DATA-001' && d.diagnostics[0].source === 'task')
  check('详情 evidence 缺席为空数组', Array.isArray(d.evidence) && d.evidence.length === 0)
  check('详情不含已移除 outcome_note 键', !('outcome_note' in d))
  check('详情快照透传', d.calc_snapshot !== null && d.calc_snapshot.config_revision === 2)
}
// 4b. 进度可空事实透传
{
  const d = tk.taskDetailFromServer(
    {
      task: {
        ...summary(),
        calc_snapshot: null,
        attempts: [],
        current_lease: null,
        progress: { attempt_no: null, percent: null, stage: null, detail: null, updated_at: null, source: 'pg' },
        diagnostics: [],
      },
    },
    4,
  )
  check('进度 attempt_no null 透传', d.progress.attempt_no === null)
  check('进度 updated_at null 透传', d.progress.updated_at === null)
}
// 5. 诊断生产者口径(level/message/created_at 非空直读, code 可空展示标签)
{
  const b = tk.taskDiagFromServer({ id: 1, level: 'blocking', code: null, message: 'm', stack_trace: null, context: null, attempt_id: null, created_at: '2026-10-16T10:00:00Z' })
  check('blocking 口径', b.severity === 'blocking' && b.blocking === true)
  check('code 可空展示标签', b.code === 'TASK-DIAG')
  check('created_at 直读', b.occurred_at === '2026-10-16T10:00:00Z')
  check('message 直读', b.params.message === 'm')
  const w = tk.taskDiagFromServer({ id: 2, level: 'warning', code: 'X', message: 'n', stack_trace: null, context: null, attempt_id: null, created_at: '2026-10-16T10:00:00Z' })
  check('warning 口径', w.severity === 'warning' && w.blocking === false && w.code === 'X')
}
// 5b. 任务生命周期诊断双语映射与 translateDiagnostic 渲染
{
  const diagRow = (code, message) => ({
    id: 10,
    level: 'info',
    code,
    message,
    stack_trace: null,
    context: null,
    attempt_id: 1,
    created_at: '2026-10-16T10:00:00Z',
  })
  const lifecycleCases = [
    ['TASK-QUEUE-001', '任务已排队', 'ies.task.diag.queued', '任务已排队', 'Task queued'],
    ['TASK-QUEUE-001', '手动重试已排队', 'ies.task.diag.retry_queued', '手动重试已排队', 'Manual retry queued'],
    ['TASK-QUEUE-001', '任务完成', 'ies.task.diag.completed', '任务完成', 'Task completed'],
    ['TASK-QUEUE-001', '任务已取消', 'ies.task.diag.cancelled', '任务已取消', 'Task cancelled'],
    ['TASK-QUEUE-001', '数据集整体重新生成任务已入队', 'ies.task.diag.regen_queued', '数据集整体重新生成任务已入队', 'Dataset regeneration queued'],
    ['TASK-QUEUE-001', '数据集整体重新生成完成', 'ies.task.diag.regen_completed', '数据集整体重新生成完成', 'Dataset regeneration completed'],
    ['TASK_QUEUED', '任务已排队', 'ies.task.diag.queued', '任务已排队', 'Task queued'],
  ]
  for (const [code, raw, expectedKey, expectedZh, expectedEn] of lifecycleCases) {
    const d = tk.taskDiagFromServer(diagRow(code, raw))
    const zhText = withLocale('zh', () => i18n.translateDiagnostic(d))
    const enText = withLocale('en', () => i18n.translateDiagnostic(d))
    check(
      `生命周期诊断映射 ${code}/${raw}`,
      d.message_key === expectedKey && d.params.message === raw && zhText === expectedZh && enText === expectedEn,
      `key=${d.message_key}, zh=${zhText}, en=${enText}`,
    )
  }

  const evalRaw = '单项评价器重试已排队: ies.evaluator.carbon'
  const evalDiag = tk.taskDiagFromServer(diagRow('TASK_QUEUED', evalRaw))
  const evalZh = withLocale('zh', () => i18n.translateDiagnostic(evalDiag))
  const evalEn = withLocale('en', () => i18n.translateDiagnostic(evalDiag))
  check(
    '单项评价器重试诊断映射与双语插值',
    evalDiag.message_key === 'ies.task.diag.evaluator_retry_queued'
      && evalDiag.params.message === evalRaw
      && evalDiag.params.evaluator === 'ies.evaluator.carbon'
      && evalZh === '单项评价器重试已排队：ies.evaluator.carbon'
      && evalEn === 'Evaluator retry queued: ies.evaluator.carbon',
    `key=${evalDiag.message_key}, zh=${evalZh}, en=${evalEn}`,
  )

  const unknownQueue = tk.taskDiagFromServer(diagRow('TASK-QUEUE-001', '自定义排队说明'))
  check(
    '队列码下未知消息保持 ies.diag.raw',
    unknownQueue.message_key === 'ies.diag.raw'
      && unknownQueue.params.message === '自定义排队说明'
      && withLocale('en', () => i18n.translateDiagnostic(unknownQueue)) === 'Diagnostic: 自定义排队说明'
      && withLocale('zh', () => i18n.translateDiagnostic(unknownQueue)) === '诊断: 自定义排队说明',
  )

  const nonQueueCode = tk.taskDiagFromServer(diagRow('TASK-DATA-001', '任务完成'))
  check(
    '非队列诊断码不误映射到生命周期键',
    nonQueueCode.message_key === 'ies.diag.raw'
      && nonQueueCode.params.message === '任务完成'
      && withLocale('en', () => i18n.translateDiagnostic(nonQueueCode)) === 'Diagnostic: 任务完成',
  )

  const emptyEvaluator = tk.taskDiagFromServer(diagRow('TASK_QUEUED', '单项评价器重试已排队:   '))
  check(
    '空评价器名回退 ies.diag.raw',
    emptyEvaluator.message_key === 'ies.diag.raw' && emptyEvaluator.params.message === '单项评价器重试已排队:   ',
  )
}
// 6. 提交/取消/重试只消费 task 键
{
  check('提交映射', tk.taskFromCreateResponse({ task: summary(), replayed: false, hint: null }, 4).id === 7)
  check('取消映射', tk.taskFromCancelResponse({ task: summary(), cancel_status: 'cancelled', diagnostic: 'cancel_ok' }, 4).id === 7)
  check('重试映射', tk.taskFromRetryResponse({ task: summary() }, 4).id === 7)
}
// 7. 冻结输入
{
  const snap = {
    id: 41,
    project_version_id: 3,
    dataset_version_ids: [5, 6],
    calc_config_snapshot: { mode: 'planning' },
    device_models: { hp1: {} },
    evaluation: { evaluation_years: 2 },
    schema_version: '1.0.0',
    random_seed: null,
  }
  const full = tk.taskInputsFromServer({
    inputs: {
      task: { id: 7, type: 'optimization', status: 'completed', calc_snapshot_id: 41 },
      snapshot: snap,
      frozen_refs: { planning_revision: 9, finance_profile_id: 'rg', finance_revision: 2 },
    },
  })
  check('冻结快照透传', full.snapshot !== null && full.snapshot.schema_version === '1.0.0' && full.snapshot.dataset_version_ids.length === 2)
  check('冻结引用透传', full.frozen_refs.planning_revision === 9 && full.frozen_refs.finance_profile_id === 'rg')
  const none = tk.taskInputsFromServer({
    inputs: {
      task: { id: 8, type: 'report', status: 'completed', calc_snapshot_id: null },
      snapshot: null,
      frozen_refs: { planning_revision: null, finance_profile_id: null, finance_revision: null },
    },
  })
  check('无快照为 null', none.snapshot === null)
}
// 8. 载入
{
  const r = tk.loadDraftFromServer({ draft: { revision: 12 }, config_revision: 3 })
  check('载入双 revision', r.draftRevision === 12 && r.configRevision === 3)
  const n = tk.loadDraftFromServer({ draft: { revision: 13 }, config_revision: null })
  check('载入配置缺席 null', n.configRevision === null)
}
// 9. 证据身份
{
  const e = tk.evidenceFromServer({ id: 9, status: 'complete', object_id: 77 })
  check('证据身份三键', e.package_id === 9 && e.object_id === 77 && e.status === 'complete')
}

// ---------------------------------------------------------------------------
// 表单↔工作输入与提交装配
// ---------------------------------------------------------------------------
const PAYMENTS = JSON.stringify([{ t: 0, ratio: '0.6' }, { t: 1, ratio: '0.4' }])

// 10. working 往返(calc)
{
  const f = { ...tk.DEFAULT_FORM, constructionPeriod: '1', operationYears: '1', discountRate: '0.08', constructionPayments: PAYMENTS }
  const w = tk.workingOfForm(f)
  check('working 键 snake_case 且不含 maintenance_expenses/operation_years', w.task_type === 'calc' && w.construction_period === '1' && !('dataset_ids' in w) && !('maintenance_expenses' in w) && !('operation_years' in w))
  const back = tk.formFromWorking(w)
  check('working 往返文本', back.constructionPeriod === '1' && back.discountRate === '0.08')
  check('付款文本原文往返', back.constructionPayments === PAYMENTS)
  const frozenBack = tk.formFromWorking({ ...w, construction_payments: [{ t: 0, ratio: '0.6' }] })
  check('冻结 ratio 定点串转 JSON 数', frozenBack.constructionPayments.includes('"ratio":0.6'))
}
// 11. 空串不静默变 0(解析前判空)
{
  const f = { ...tk.DEFAULT_FORM, constructionPeriod: '', operationYears: '1', discountRate: '0.08', constructionPayments: PAYMENTS }
  check('起始年空值拒绝', tk.parseEvaluation(f) === null)
  const g = { ...f, constructionPeriod: '0', discountRate: '' }
  check('折现率空值拒绝', tk.parseEvaluation(g) === null)
}
// 12. 评价解析口径
{
  const f = { ...tk.DEFAULT_FORM, constructionPeriod: '1', operationYears: '2', discountRate: '0.080', constructionPayments: PAYMENTS }
  const p = tk.parseEvaluation(f)
  check('E=K+N 派生且提交体不重复上传 operation_years', p !== null && p.evaluation_years === 3 && p.construction_period === 1 && !('operation_years' in p))
  check('1.8.0 解析不含 maintenance_expenses', p !== null && !('maintenance_expenses' in p))
  check('折现率 0..1 接受', p !== null && p.discount_rate === 0.08)
  const bad = { ...f, discountRate: '1.5' }
  check('折现率越界拒绝', tk.parseEvaluation(bad) === null)
  const badN = { ...f, operationYears: '0' }
  check('运营年限 <1 拒绝', tk.parseEvaluation(badN) === null)
  const badJ = { ...f, constructionPayments: 'not-json' }
  check('付款非 JSON 拒绝', tk.parseEvaluation(badJ) === null)
}
// 年限展示不依赖尚未填写或非法的其他评价字段，提交校验不变。
{
  const f = { ...tk.DEFAULT_FORM, constructionPeriod: ' +2 ', operationYears: '3' }
  check('独立年限展示接受规范数值写法', tk.deriveEvaluationYears(f) === 5)
  check('其他字段未填仍禁止提交', tk.parseEvaluation(f) === null)
  const badOther = { ...f, discountRate: '2', constructionPayments: 'bad' }
  check('其他字段非法不影响 E', tk.deriveEvaluationYears(badOther) === 5 && tk.parseEvaluation(badOther) === null)
  for (const [key, value] of [['constructionPeriod', ''], ['constructionPeriod', '-1'], ['constructionPeriod', '0.5'], ['operationYears', '0'], ['operationYears', 'no']]) {
    check(`非法年限不展示 E: ${key}=${value}`, tk.deriveEvaluationYears({ ...f, [key]: value }) === null)
  }
}
// 13. 提交装配
{
  const f = { ...tk.DEFAULT_FORM, constructionPeriod: '1', operationYears: '1', discountRate: '0.08', constructionPayments: PAYMENTS }
  const input = tk.buildInput(f, 4, 2)
  check('提交顶层 evaluation', input.evaluation !== undefined && input.evaluation.evaluation_years === 2)
  check('提交 config_revision', input.config_revision === 2)
  check('calc 无 params', input.params === undefined)
  check('默认人工提交不强制生成幂等键', input.idempotency_key === undefined)
  const noCfg = tk.buildInput(f, 4, null)
  check('无配置不带 revision', noCfg.config_revision === undefined)
  const opt = tk.buildInput({ ...f, type: 'optimization' }, 4, 2)
  check('optimization 无遗留 params', opt.type === 'optimization' && opt.params === undefined)
}
// 14. 冻结摘要
{
  check(
    '评价摘要',
    tk.describeFrozenEvaluation({ evaluation_years: 2, construction_period: 1, operation_years: 1, discount_rate: 0.08, construction_payments: [{}, {}], confirmed_by: 3, confirmed_at: '2026-10-16T10:00:00Z' }) ===
      'E2 · K1 · N1 · r0.08 · 付款2笔 · 确认人#3 · 2026-10-16T10:00:00Z',
  )
  check('评价缺席占位', tk.describeFrozenEvaluation({}) === '—')
  check('配置摘要', tk.describeFrozenConfig({ mode: 'planning', generator: 'g', solver: 'highs', config_ref: { revision: 2 } }) === 'planning · g · highs · revision v2')
  check('一体化算法配置摘要', tk.describeFrozenConfig({ mode: 'planning', generator: null, solver: null, algorithm: 'acme.alg@1.0.0', config_ref: { revision: 3 } }) === 'planning · acme.alg@1.0.0 · revision v3')
  check('财务摘要', tk.describeFrozenFinance('rg', 2) === 'rg · revision v2' && tk.describeFrozenFinance(null, null) === '—')
}
// 15. hasSavedConfig
{
  check('配置存在性', tk.hasSavedConfig({ project_id: 4, calculation_config: {}, revision: 2 }) === true)
  check('配置缺席', tk.hasSavedConfig(null) === false)
}
// 16. 旧任务类型载入收敛为 calc
{
  const legacy = tk.formFromWorking({ task_type: 'uncertainty', construction_period: '1' })
  check('旧 task_type 收敛为 calc', legacy.type === 'calc' && legacy.constructionPeriod === '1')
}

// Field diagnostics and submission parsing share one basic input boundary (4 required fields in 1.8.0).
{
  const valid = { ...tk.DEFAULT_FORM, constructionPeriod: '0', operationYears: '1',
    discountRate: '0.08', constructionPayments: '[{"t":0,"ratio":1}]' }
  check('empty form identifies all four required fields', Object.keys(tk.evaluationFieldErrors(tk.DEFAULT_FORM)).length === 4)
  check('valid fields have no diagnostics', Object.keys(tk.evaluationFieldErrors(valid)).length === 0)
  for (const [field, value] of [['constructionPeriod', '-1'], ['operationYears', '1.5'],
    ['discountRate', 'Infinity'], ['constructionPayments', '{}']]) {
    const form = { ...valid, [field]: value }
    const errors = tk.evaluationFieldErrors(form)
    check(`invalid ${field} is located and blocks parsing`, Object.keys(errors).length === 1 && !!errors[field] && tk.parseEvaluation(form) === null)
  }
}

{
  const precise = tk.sumDecimalStringsExact(['0.1', '0.2', '0.700', '', '0'])
  check('分年付款按十进制精确对齐', precise.valid && precise.equalsOne && precise.totalDisplay === '1')
  const over = tk.sumDecimalStringsExact(['0.1', '0.2', '0.70000000000000001'])
  check('不将超过 1 的小数舍入为 1', !over.equalsOne && over.totalDisplay === '1.00000000000000001')
  check('拒绝负数', !tk.sumDecimalStringsExact(['-1', '2']).valid)
  const saved = tk.serializeConstructionPaymentDrafts({ 0: '0.2', 1: '0', 2: '', 3: '0.80' }, 3)
  check('付款清单只交付非零数字项', saved.equalsOne &&
    saved.json === JSON.stringify([{ t: 0, ratio: 0.2 }, { t: 3, ratio: 0.8 }]))
  check('K=0 锁定唯一付款项', tk.serializeConstructionPaymentDrafts({}, 0).json === '[{"t":0,"ratio":1}]')
  const form = { ...tk.DEFAULT_FORM, constructionPeriod: '1', operationYears: '1', discountRate: '0.08',
    constructionPayments: saved.json }
  check('K 缩短后不可提交已隐藏的超期付款项', tk.parseEvaluation(form) === null)
}

// M1 / I4: distinct completion/cancel codes & structured resource_exhausted / timeout diagnostics
{
  const comp = tk.taskDiagFromServer({
    id: 101,
    attempt_id: 2,
    level: 'info',
    code: 'TASK-COMPLETE-001',
    message: '任务完成',
    context: { event: 'completed', message_key: 'ies.task.diag.completed', business_outcome: 'normal_completion' },
    created_at: '2026-12-26T00:00:00Z',
  })
  check('M1 TASK-COMPLETE-001 maps to ies.task.diag.completed', comp.message_key === 'ies.task.diag.completed')

  const cancel = tk.taskDiagFromServer({
    id: 102,
    attempt_id: 2,
    level: 'info',
    code: 'TASK-CANCEL-001',
    message: '任务已取消',
    context: { event: 'cancelled', message_key: 'ies.task.diag.cancelled' },
    created_at: '2026-12-26T00:00:00Z',
  })
  check('M1 TASK-CANCEL-001 maps to ies.task.diag.cancelled', cancel.message_key === 'ies.task.diag.cancelled')

  function failure(code, context) {
    return tk.taskDiagFromServer({
      id: 103, attempt_id: 2, level: 'error', code,
      message: '执行器返回的技术详情', context,
      created_at: '2026-12-26T00:00:00Z',
    })
  }

  const oom = failure('TASK-RESOURCE-001', {
    task_id: 7, stage: 'solve', reason_code: 'oom_killed', cause: '执行器确认 OOM',
    message_key: 'ies.diag.task.resource_exhausted_detail', fix_hint_key: 'ies.fix.task.resource_exhausted',
  })
  const solve = failure('TASK-SOLVE-001', {
    task_id: 7, stage: 'solve', reason_code: 'engine_run_error',
    message_key: 'ies.diag.task.solve_failed_detail', fix_hint_key: 'ies.fix.task.solve_failed',
  })
  for (const [diag, key, hint, reason] of [
    [oom, 'resource_exhausted_detail', 'resource_exhausted', 'oom_killed'],
    [solve, 'solve_failed_detail', 'solve_failed', 'engine_run_error'],
  ]) {
    check(`I4 ${key} preserves structured context and separate technical message`,
      diag.message_key === `ies.diag.task.${key}` && diag.fix_hint_key === `ies.fix.task.${hint}` &&
      diag.params.stage === 'solve' && diag.params.reason_code === reason && diag.params.reason === reason &&
      diag.params.message === '执行器返回的技术详情')
    // A terminal task is fetched once. Changing the UI language reuses this diagnostic.
    for (const [locale, expectedStage] of [['zh', '求解'], ['en', 'Solve'], ['zh', '求解']]) {
      withLocale(locale, () => {
        const text = i18n.translateDiagnostic(diag)
        const expected = i18n.translate(`ies.task.reason.${reason}`)
        check(`I4/R4 ${key} switches to ${locale}`,
          text.includes(expected) && text.includes(expectedStage) && !text.includes('技术详情') &&
          diag.params.reason === reason && diag.params.stage === 'solve', text)
      })
    }
  }

  for (const [stage, zh, en] of [
    ['start', '启动', 'Start'],
    ['materialize', '输入准备', 'Materialize'],
    ['restore_round', '恢复断点', 'Restore checkpoint'],
    ['execute', '执行计算', 'Execute'],
    ['evaluate_retry', '评价器重试', 'Evaluator retry'],
    ['publish', '结果发布', 'Publish'],
    ['submit', '提交结果', 'Submit'],
  ]) {
    const diag = failure('TASK-RESOURCE-001', { task_id: 7, stage, reason_code: 'cgroup_oom' })
    for (const [locale, label] of [['zh', zh], ['en', en]]) {
      const text = withLocale(locale, () => i18n.translateDiagnostic(diag))
      check(`R4 resource failure at ${stage} in ${locale}`,
        text.includes(label) && diag.params.stage === stage, text)
    }
  }

  // R4: same-stage engine failures keep localized stage + distinct sanitized params.message
  const solverErrA = tk.taskDiagFromServer({
    id: 104,
    attempt_id: 2,
    level: 'error',
    code: 'TASK-SOLVE-001',
    message: 'Invalid input',
    context: {
      task_id: 4,
      stage: 'solver',
      reason_code: 'engine_run_error',
      message_key: 'ies.diag.task.solve_failed_detail',
      fix_hint_key: 'ies.fix.task.solve_failed',
    },
    created_at: '2026-12-26T00:00:00Z',
  })
  const solverErrB = tk.taskDiagFromServer({
    id: 105,
    attempt_id: 2,
    level: 'error',
    code: 'TASK-SOLVE-001',
    message: 'Solver exit 1',
    context: {
      task_id: 4,
      stage: 'solver',
      reason_code: 'engine_run_error',
      message_key: 'ies.diag.task.solve_failed_detail',
      fix_hint_key: 'ies.fix.task.solve_failed',
    },
    created_at: '2026-12-26T00:00:00Z',
  })
  check('R4 distinct sanitized params.message preserved separately',
    solverErrA.params.message === 'Invalid input' && solverErrB.params.message === 'Solver exit 1')
  withLocale('en', () => {
    const enText = i18n.translateDiagnostic(solverErrA)
    check('R4 English solver stage localized', enText.includes('Solver') && !enText.includes('Invalid input'), enText)
  })
  withLocale('zh', () => {
    const zhText = i18n.translateDiagnostic(solverErrA)
    check('R4 Chinese solver stage localized', zhText.includes('求解') && !zhText.includes('solver'), zhText)
  })

  // R4: prefixed data_generator:<dataset_id> & algorithm stages localize cleanly
  const dgErr = tk.taskDiagFromServer({
    id: 106,
    attempt_id: 2,
    level: 'error',
    code: 'TASK-SOLVE-001',
    message: 'Generator crash',
    context: {
      task_id: 5,
      stage: 'data_generator:ds_42',
      reason_code: 'engine_run_error',
      message_key: 'ies.diag.task.solve_failed_detail',
      fix_hint_key: 'ies.fix.task.solve_failed',
    },
    created_at: '2026-12-26T00:00:00Z',
  })
  const algErr = tk.taskDiagFromServer({
    id: 107,
    attempt_id: 2,
    level: 'error',
    code: 'TASK-SOLVE-001',
    message: 'Algo crash',
    context: {
      task_id: 6,
      stage: 'algorithm',
      reason_code: 'engine_run_error',
      message_key: 'ies.diag.task.solve_failed_detail',
      fix_hint_key: 'ies.fix.task.solve_failed',
    },
    created_at: '2026-12-26T00:00:00Z',
  })
  withLocale('en', () => {
    const dgEn = i18n.translateDiagnostic(dgErr)
    const algEn = i18n.translateDiagnostic(algErr)
    check('R4 English data_generator:ds_42 localized', dgEn.includes('Data generator (ds_42)'), dgEn)
    check('R4 English algorithm stage localized', algEn.includes('Algorithm'), algEn)
  })
  withLocale('zh', () => {
    const dgZh = i18n.translateDiagnostic(dgErr)
    const algZh = i18n.translateDiagnostic(algErr)
    check('R4 Chinese data_generator:ds_42 localized', dgZh.includes('数据生成 (ds_42)'), dgZh)
    check('R4 Chinese algorithm stage localized', algZh.includes('一体化算法'), algZh)
  })

  for (const seconds of [undefined, 45]) {
    const diag = failure('TASK-TIMEOUT-001', { task_id: 7, reason_code: 'timeout', ...(seconds ? { seconds } : {}) })
    const en = withLocale('en', () => i18n.translateDiagnostic(diag))
    check('I4 timeout renders only available parameters', en === (
      seconds ? 'Task 7 exceeded the solve time limit of 45 seconds.' : 'Task 7 timed out.'
    ), en)
  }
  const old = failure('TASK-SOLVE-001', { outcome: null })
  const oldText = withLocale('en', () => i18n.translateDiagnostic(old))
  check('I4 historical solver failures have no unresolved placeholders',
    old.message_key === 'ies.diag.raw' && oldText === 'Diagnostic: 执行器返回的技术详情', oldText)

  // Slice 1: dedicated generator/solver contract & math_model diagnostic keys are preserved (not rewritten to solve_failed_detail).
  const mathCases = [
    [
      'ies.diag.task.solver_contract_incompatible',
      'ies.fix.task.solver_math_incompatible',
      {
        task_id: 7,
        stage: 'generate',
        reason_code: 'incompatible-solver-contract',
        generator: 'acme.gen@1.0.0',
        solver: 'acme.sol@1.0.0',
        generator_produces: 'ies.solver-bundle.mps@1.0.0',
        solver_consumes: 'acme.solver-bundle.nl@1.0.0',
      },
    ],
    [
      'ies.diag.task.solver_bundle_contract_incompatible',
      'ies.fix.task.solver_math_incompatible',
      {
        task_id: 7,
        stage: 'solve',
        reason_code: 'incompatible-solver-contract',
        contract: 'acme.solver-bundle.nl@1.0.0',
        solver: 'acme.sol@1.0.0',
        solver_consumes: 'ies.solver-bundle.mps@1.0.0',
      },
    ],
    [
      'ies.diag.task.solver_math_model_incompatible',
      'ies.fix.task.solver_math_incompatible',
      {
        task_id: 7,
        stage: 'generate',
        reason_code: 'incompatible-math-model',
        generator: 'acme.gen@1.0.0',
        solver: 'acme.sol@1.0.0',
        problem_type: 'milp',
        supported_problem_types: 'lp',
        missing_capabilities: 'integer_vars, binary_vars',
      },
    ],
    [
      'ies.diag.task.solver_bundle_math_model_incompatible',
      'ies.fix.task.solver_math_incompatible',
      {
        task_id: 7,
        stage: 'solve',
        reason_code: 'incompatible-math-model',
        solver: 'acme.sol@1.0.0',
        problem_type: 'milp',
        supported_problem_types: 'milp',
        missing_capabilities: 'sos1',
      },
    ],
    [
      'ies.diag.task.bundle_validation_failed',
      'ies.fix.task.exec_unavailable',
      {
        task_id: 7,
        stage: 'generate',
        reason_code: 'bundle-validation-failed',
        generator: 'acme.gen@1.0.0',
        bundle_error: 'solver bundle failed contract validation',
      },
    ],
  ]
  for (const [msgKey, expectedFix, extraCtx] of mathCases) {
    const diag = failure('TASK-SOLVE-001', {
      ...extraCtx, message_key: msgKey, fix_hint_key: expectedFix,
    })
    check(
      `Slice1 ${msgKey} preserves the worker's fix_hint_key`,
      diag.message_key === msgKey && diag.fix_hint_key === expectedFix,
      `got key=${diag.message_key}, fix=${diag.fix_hint_key}`,
    )
    for (const locale of ['zh', 'en']) {
      const rendered = withLocale(locale, () => i18n.translateDiagnostic(diag))
      check(
        `Slice1 ${msgKey} renders cleanly in ${locale}`,
        rendered !== msgKey && !/\{[a-zA-Z0-9_]+\}/.test(rendered)
          && (!extraCtx.bundle_error || rendered.includes(extraCtx.bundle_error)),
        rendered,
      )
    }
  }
}

if (failures > 0) {
  console.error(`FAILURES: ${failures}`)
  process.exit(1)
}
console.log('ALL TASK MAPPER CHECKS PASSED')
