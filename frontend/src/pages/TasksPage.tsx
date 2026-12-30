/**
 * 任务中心(TasksPage):任务列表 / 提交新任务 / 任务详情。
 *
 * - 任务列表:类型、状态徽章、业务结局徽章(与技术状态正交展示)、进度条、
 *   创建时间、发起人。
 * - 提交新任务:方案评价(calc)/ 规划优化(optimization),
 *   展示配置摘要;相同配置任务存在时给出重复提交确认。
 * - 任务详情:技术状态与业务结局、进度、诊断列表(定位 + 修复建议)、取消/重试。
 * - 轮询:5 秒自动刷新(页面隐藏时暂停);浏览器关闭后重开可从 localStorage
 *   恢复上次查看的任务。
 */

import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { Link } from 'react-router-dom'

import { listDatasets, listVersions as listDatasetVersions } from '../features/datasets'
import {
  DEFAULT_FORM,
  SUBMITTABLE_TYPES,
  buildInput,
  cancelTask,
  createTask,
  deriveEvaluationYears,
  describeFrozenConfig,
  describeFrozenEvaluation,
  describeFrozenFinance,
  formFromWorking,
  evaluationFieldErrors,
  getTaskDetail,
  getTaskInputs,
  hasSavedConfig,
  listTasks,
  parseConstructionPaymentDrafts,
  parseEvaluation,
  retryTask,
  saveWorkingInputs,
  serializeConstructionPaymentDrafts,
  serializeConstructionPaymentDraftsRaw,
  workingOfForm,
  WorkerResourcesView,
} from '../features/tasks'
import { getCalcConfig } from '../features/config'
import { getResult } from '../features/results'
import { PlatformSemanticsAlert, domainSemantics, usePlatformSemantics } from '../features/semantics'
import { runValidation } from '../features/validation'
import type { CreateForm, EvaluationField } from '../features/tasks'
import { getMe } from '../features/auth'
import { errorMessage, formatErrorTechnicalDetails, translate, translateDiagnostic, translateError, useI18n } from '../i18n'
import {
  Alert,
  Badge,
  Button,
  Card,
  Dialog,
  EmptyState,
  FormField,
  Icon,
  Input,
  Select,
  SeverityBadge,
  Spinner,
  Table,
  TBody,
  TD,
  TH,
  THead,
  TR,
  TaskOutcomeBadge,
  TaskStatusBadge,
} from '../components/ui'
import { formatDateTime, formatRelativeTime } from '../lib/format'
import type {
  ApiError,
  CalcConfig,
  Dataset,
  Diagnostic,
  ProjectVersion,
  Task,
  TaskDetail,
  TaskInputs,
  TaskStatus,
  TaskType,
  User,
} from '../types'
import { useAutosave, useWorkbench } from './workbench'

const POLL_MS = 5000

/** 进行中的状态(不视为终结)。 */
const ACTIVE_STATUSES: TaskStatus[] = ['queued', 'running', 'cancelling']

// 表单状态类型与工作输入/提交装配纯映射归 features/tasks(form.ts) 所有,
// 本页只持有表单实例与时序协调(纯映射见 features/tasks/form.ts 与 mappers.ts)。

/** 冻结输入只读视图(快照投影; 版本/数据集名称按冻结 id 解析, 缺失显精确引用)。 */
function FrozenInputsView({
  inputs,
  versions,
  datasetNames,
  locale,
  labels,
}: {
  inputs: TaskInputs
  versions: ProjectVersion[]
  datasetNames: string[]
  locale: 'zh' | 'en'
  labels: {
    snapshot: string
    version: string
    datasets: string
    evaluation: string
    config: string
    planning: string
    finance: string
    models: string
  }
}) {
  const snap = inputs.snapshot
  if (!snap) return null
  const versionHit = versions.find((v) => v.id === snap.project_version_id)
  const modelIds = Object.keys(snap.device_models)
  const rawEval = describeFrozenEvaluation(snap.evaluation, locale)
  const displayEval = rawEval.replace(
    /\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})/,
    (iso) => formatDateTime(iso),
  )
  const sep = locale === 'zh' ? '、' : ', '
  return (
    <dl className="ies-kv">
      <dt>{labels.snapshot}</dt>
      <dd>
        #{snap.id}
        {snap.random_seed !== null ? ` · seed ${snap.random_seed}` : ''}
        {` · schema ${snap.schema_version}`}
      </dd>
      <dt>{labels.version}</dt>
      <dd>{versionHit ? `v${versionHit.version_no}` : `id:${snap.project_version_id}`}</dd>
      <dt>{labels.datasets}</dt>
      <dd>{datasetNames.length > 0 ? datasetNames.join(sep) : '—'}</dd>
      <dt>{labels.evaluation}</dt>
      <dd title={rawEval}>{displayEval}</dd>
      <dt>{labels.config}</dt>
      <dd>{describeFrozenConfig(snap.calc_config_snapshot)}</dd>
      <dt>{labels.planning}</dt>
      <dd>{inputs.frozen_refs.planning_revision !== null ? `revision v${inputs.frozen_refs.planning_revision}` : '—'}</dd>
      <dt>{labels.finance}</dt>
      <dd>{describeFrozenFinance(inputs.frozen_refs.finance_profile_id, inputs.frozen_refs.finance_revision)}</dd>
      <dt>{labels.models}</dt>
      <dd>{modelIds.length > 0 ? `${modelIds.length} · ${modelIds.join(sep)}` : '—'}</dd>
    </dl>
  )
}

function progressOf(task: Task): number {
  const p = task.summary?.percent
  if (p !== null && p !== undefined && Number.isFinite(p)) return p
  return task.status === 'completed' ? 100 : 0
}

/** 进度条(运行中且无百分比时显示不确定动画)。 */
function ProgressBar({ percent, running }: { percent: number; running: boolean }) {
  const { t } = useI18n()
  const clamped = Math.max(0, Math.min(100, percent))
  return (
    <div
      className="ies-progress"
      role="progressbar"
      aria-label={t('ies.task.percent')}
      aria-valuenow={Math.round(clamped)}
      aria-valuemin={0}
      aria-valuemax={100}
    >
      <div className="ies-progress__track">
        {running && clamped <= 0 ? (
          <div className="ies-progress__bar ies-progress__bar--indeterminate" />
        ) : (
          <div className="ies-progress__bar" style={{ width: `${Math.max(2, clamped)}%` }} />
        )}
      </div>
      <span className="ies-progress__label">{Math.round(clamped)}%</span>
    </div>
  )
}

/** 单条诊断(消息 + 定位 + 修复建议 + 可展开脱敏技术详情)。 */
function DiagnosticItem({ diag }: { diag: Diagnostic }) {
  const { t } = useI18n()
  const loc = diag.location
  const rowText = loc?.row
    ? Array.isArray(loc.row)
      ? loc.row.join(', ')
      : String(loc.row)
    : null
  const renderedMessage = translateDiagnostic(diag)
  const rawMessage = typeof diag.params?.message === 'string' && diag.params.message.trim()
    ? diag.params.message.trim()
    : null
  const isLifecycleDiag = diag.message_key.startsWith('ies.task.diag.')
  const techDetail = rawMessage && !isLifecycleDiag && rawMessage !== renderedMessage
    ? rawMessage
    : null
  return (
    <li className={`ies-diag ies-diag--${diag.severity}`}>
      <div className="ies-diag__head">
        <SeverityBadge severity={diag.severity} />
        <span className="ies-diag__code">{diag.code}</span>
        {diag.occurred_at ? (
          <time className="ies-diag__time">{formatDateTime(diag.occurred_at)}</time>
        ) : null}
      </div>
      <p className="ies-diag__msg">{renderedMessage}</p>
      {techDetail ? (
        <details className="ies-diag__detail">
          <summary style={{ cursor: 'pointer', fontSize: 12 }}>{t('ies.common.tech_details')}</summary>
          <pre style={{ marginTop: 6, marginBottom: 0, whiteSpace: 'pre-wrap', fontSize: 12 }}>{techDetail}</pre>
        </details>
      ) : null}
      {loc ? (
        <p className="ies-diag__loc">
          {t('ies.task.diagnostic_location')}: {loc.object_type}
          {loc.object_id ? ` #${loc.object_id}` : ''}
          {loc.field ? ` · ${loc.field}` : ''}
          {rowText ? ` · ${t('ies.data.row_count')} ${rowText}` : ''}
        </p>
      ) : null}
      {diag.fix_hint_key ? (
        <p className="ies-diag__fix">
          <Icon name="info" size={12} />
          {t('ies.task.fix_hint')}: {translate(diag.fix_hint_key, diag.params)}
        </p>
      ) : null}
    </li>
  )
}

export default function TasksPage() {
  const { t, locale } = useI18n()
  const { domains: platformSemantics, error: semanticsError } = usePlatformSemantics()
  // 全局任务选择(结果/导出页同选择; 仅记录选择, 打开表单/切换选择不创建任务)
  const {
    projectId,
    project,
    selectedTaskId: selectedId,
    setSelectedTaskId: setSelectedId,
    loadTaskIntoWorkspace,
    draftLoadingTaskId,
    versions,
    refreshDetailed,
  } = useWorkbench()
  const { setStatus: setAutosaveStatus } = useAutosave()

  // -------------------------------------------------------------------------
  // 数据状态
  // -------------------------------------------------------------------------
  const [tasks, setTasks] = useState<Task[] | null>(null)
  const [loadError, setLoadError] = useState<string | null>(null)
  const [me, setMe] = useState<User | null>(null)
  const [config, setConfig] = useState<CalcConfig | null>(null)
  // 数据集目录仅服务冻结输入视图的名称解析(只读); 提交对话框不再做数据集
  // 选择(清单由草稿设备引用唯一推导), 故无目录就绪/挂起/补解状态。
  const [datasets, setDatasets] = useState<Dataset[]>([])
  const [typeFilter, setTypeFilter] = useState<'all' | TaskType>('all')

  // 选中任务来自全局工作台上下文(持久化由 Provider 持有, 此处不另存)
  const [detail, setDetail] = useState<TaskDetail | null>(null)
  const [detailError, setDetailError] = useState<string | null>(null)
  const [detailLoading, setDetailLoading] = useState(false)
  // 冻结输入视图(所选任务快照的只读投影, 非当前草稿; 失败可见, 不回退草稿)
  const [frozenInputs, setFrozenInputs] = useState<TaskInputs | null>(null)
  const [frozenLoading, setFrozenLoading] = useState(false)
  const [frozenError, setFrozenError] = useState<string | null>(null)
  const [frozenDatasetNames, setFrozenDatasetNames] = useState<string[]>([])

  // 工作输入暂存(表单是草稿 task_working_inputs 的可编辑镜像;
  // 关闭/取消/提交时落定到草稿, 不做后台防抖与跨页互斥)。
  const [form, setForm] = useState<CreateForm>(DEFAULT_FORM)
  const formRef = useRef<CreateForm>(form)
  const dirtyRef = useRef(false)
  /** 工作输入是否已就绪(挂载水合已应用, 或用户已编辑)。 */
  const [workingReady, setWorkingReady] = useState(false)
  const [mountSynced, setMountSynced] = useState(false)

  // 提交表单
  const [createOpen, setCreateOpen] = useState(false)
  const [paymentDrafts, setPaymentDrafts] = useState<Record<number, string>>({ 0: '1' })
  const [comparisonJsonOpen, setComparisonJsonOpen] = useState(false)
  const [comparisonSectionOpen, setComparisonSectionOpen] = useState(false)
  const [formError, setFormError] = useState<string | null>(null)
  const [formErrorDetail, setFormErrorDetail] = useState<string | null>(null)
  const [evaluationAttempted, setEvaluationAttempted] = useState(false)
  const [evaluationServerError, setEvaluationServerError] = useState<{ field: string; message: string } | null>(null)
  const [submitting, setSubmitting] = useState(false)
  /** 校验门禁结果:提交前 validation.run 的阻断诊断(空数组 = 通过; null = 未检查/校验不可用)。 */
  const [blockers, setBlockers] = useState<Diagnostic[] | null>(null)
  const [checking, setChecking] = useState(false)
  const [cancelTarget, setCancelTarget] = useState<Task | null>(null)
  const [retryTarget, setRetryTarget] = useState<Task | null>(null)
  const [actionError, setActionError] = useState<string | null>(null)
  const [flash, setFlash] = useState<string | null>(null)

  // 派生:是否存在已保存配置(仅存在性, 不消费 revision 数值)
  const hasSavedConfigValue = useMemo(() => hasSavedConfig(config), [config])
  // 派生:当前已保存 revision(提交时如实引用并冻结进快照; 未保存为 null)
  const savedRevisionValue = useMemo(
    () => (config && typeof config.revision === 'number' && config.revision > 0 ? config.revision : null),
    [config],
  )

  // 计算配置摘要直接展示精确引用(无映射、无猜测)。
  const calcSummary = useMemo(() => {
    const body = config?.calculation_config
    if (!body) return null
    return {
      mode: body.mode,
      generator: body.generator,
      solver: body.solver,
      algorithm: body.algorithm,
      evaluators: body.evaluators,
      precision: body.precision,
    }
  }, [config])

  // -------------------------------------------------------------------------
  // 基础数据加载
  // -------------------------------------------------------------------------
  useEffect(() => {
    getMe()
      .then(setMe)
      .catch(() => setMe(null))
  }, [])

  useEffect(() => {
    getCalcConfig(projectId)
      .then(setConfig)
      .catch(() => setConfig(null))
  }, [projectId])

  useEffect(() => {
    listDatasets({ project_id: projectId })
      .then((page) => {
        setDatasets(page.items)
      })
      .catch(() => {
        setDatasets([])
      })
  }, [projectId])

  // -------------------------------------------------------------------------
  // 任务列表加载与按需轮询(仅存在活跃任务时 5s 刷新; 页面隐藏时暂停)
  // -------------------------------------------------------------------------
  const loadList = useCallback(async () => {
    try {
      const page = await listTasks({ project_id: projectId, limit: 100 })
      setTasks(page.items)
      setLoadError(null)
    } catch (err) {
      setLoadError(translateError(err as ApiError))
    }
  }, [projectId])

  const hasActiveTasks = useMemo(
    () => (tasks ?? []).some((tk) => ACTIVE_STATUSES.includes(tk.status)),
    [tasks],
  )

  useEffect(() => {
    void loadList()
  }, [loadList])

  useEffect(() => {
    if (!hasActiveTasks) return
    const timer = setInterval(() => {
      if (!document.hidden) void loadList()
    }, POLL_MS)
    const onVisible = () => {
      if (!document.hidden) void loadList()
    }
    document.addEventListener('visibilitychange', onVisible)
    return () => {
      clearInterval(timer)
      document.removeEventListener('visibilitychange', onVisible)
    }
  }, [hasActiveTasks, loadList])

  // 派生列表与只读检视目标(默认展示最新任务, 不自动修改全局 selectedTaskId 也不触发草稿载入)
  const visibleTasks = useMemo(() => {
    if (!tasks) return null
    return typeFilter === 'all' ? tasks : tasks.filter((tk) => tk.type === typeFilter)
  }, [tasks, typeFilter])

  const inspectedId = selectedId ?? (visibleTasks && visibleTasks.length > 0 ? visibleTasks[0].id : null)

  // -------------------------------------------------------------------------
  // 详情加载与按需轮询(仅当前检视任务处于活跃态时 5s 刷新)
  // -------------------------------------------------------------------------
  const loadDetail = useCallback(async () => {
    if (!inspectedId) return
    setDetailLoading(true)
    try {
      const d = await getTaskDetail(projectId, inspectedId)
      setDetail(d)
      setDetailError(null)
    } catch (err) {
      setDetailError(translateError(err as ApiError))
    } finally {
      setDetailLoading(false)
    }
  }, [projectId, inspectedId])

  useEffect(() => {
    if (!inspectedId) {
      setDetail(null)
      setDetailError(null)
      return
    }
    void loadDetail()
  }, [inspectedId, loadDetail])

  const detailActive =
    detail !== null && detail.id === inspectedId && ACTIVE_STATUSES.includes(detail.status)

  useEffect(() => {
    if (!detailActive) return
    const timer = setInterval(() => {
      if (!document.hidden) void loadDetail()
    }, POLL_MS)
    return () => {
      clearInterval(timer)
    }
  }, [detailActive, loadDetail])

  // -------------------------------------------------------------------------
  // 冻结输入视图(所选任务快照只读投影; 名称按冻结 id 解析, 缺失显精确引用)
  // -------------------------------------------------------------------------
  useEffect(() => {
    if (!inspectedId) {
      setFrozenInputs(null)
      setFrozenError(null)
      setFrozenDatasetNames([])
      return
    }
    let cancelled = false
    const load = async () => {
      setFrozenLoading(true)
      setFrozenError(null)
      try {
        const inputs = await getTaskInputs(projectId, inspectedId)
        if (cancelled) return
        setFrozenInputs(inputs)
        // 数据集名称按冻结版本 id 匹配现有数据集版本(只读查询, 不建任务);
        // 未匹配显精确引用 id, 不读当前绑定猜测。
        const vids = inputs.snapshot ? inputs.snapshot.dataset_version_ids : []
        const names: string[] = []
        const matched = new Set<number>()
        if (vids.length > 0) {
          for (const ds of datasets) {
            try {
              const vs = await listDatasetVersions(projectId, ds.id)
              if (cancelled) return
              for (const v of vs) {
                if (vids.includes(v.id) && !matched.has(v.id)) {
                  matched.add(v.id)
                  names.push(`${ds.name} v${v.version_no}`)
                }
              }
            } catch {
              // 单个数据集版本查询失败不遮蔽冻结引用(下方按 id 兜底展示)
            }
          }
          for (const vid of vids) {
            // 名称未解析: 精确引用 id(版本 id 全局唯一, 直接展示)
            if (!matched.has(vid)) names.push(`id:${vid}`)
          }
        }
        if (!cancelled) setFrozenDatasetNames(names)
      } catch (err) {
        if (!cancelled) {
          setFrozenInputs(null)
          setFrozenDatasetNames([])
          setFrozenError(translateError(err as ApiError))
        }
      } finally {
        if (!cancelled) setFrozenLoading(false)
      }
    }
    void load()
    return () => {
      cancelled = true
    }
    // datasets 就绪后重解名称(只读); 输入本身随检视目标变化重读。
  }, [inspectedId, projectId, datasets])

  // -------------------------------------------------------------------------
  // 工作输入暂存与水合: 表单是草稿 task_working_inputs 的可编辑镜像
  // -------------------------------------------------------------------------
  const persistWorking = useCallback(
    async (f: CreateForm): Promise<boolean> => {
      setAutosaveStatus('saving')
      try {
        await saveWorkingInputs(projectId, workingOfForm(f))
        dirtyRef.current = false
        setAutosaveStatus('saved')
        return true
      } catch {
        setAutosaveStatus('error')
        return false
      }
    },
    [projectId, setAutosaveStatus],
  )

  /** 表单写入口(本地即时 + 脏标记; 关闭对话框或提交时落定草稿)。 */
  const updateForm = useCallback(
    (next: CreateForm) => {
      formRef.current = next
      setForm(next)
      setEvaluationServerError(null)
      setFormError(null)
      setFormErrorDetail(null)
      dirtyRef.current = true
      setAutosaveStatus('dirty')
    },
    [setAutosaveStatus],
  )

  /** 脏输入落定(提交/关闭对话框时调用; 无脏即 true)。 */
  const flushWorking = useCallback(async (): Promise<boolean> => {
    if (!dirtyRef.current) return true
    return persistWorking(formRef.current)
  }, [persistWorking])

  // -------------------------------------------------------------------------
  // 提交新任务(装配纯函数见 features/tasks/form.ts, 本页只做时序与提交动作)
  // -------------------------------------------------------------------------

  const submit = useCallback(
    async () => {
      // 提交即冻结当时工作区: 先把对话框工作输入落到草稿(失败则中止并可见,
      // 不冻结与草稿不一致的值), 再按表单值提交(与刚落定的草稿一致)。
      const submittedForm = { ...formRef.current }
      setEvaluationAttempted(true)
      setEvaluationServerError(null)
      if (parseEvaluation(submittedForm) === null) {
        setFormError(t('ies.task.evaluation_invalid'))
        setFormErrorDetail(null)
        return
      }
      if (dirtyRef.current) {
        const flushed = await persistWorking(submittedForm)
        if (!flushed) {
          setFormError(t('ies.task.working_save_failed'))
          setFormErrorDetail(null)
          return
        }
      }
      const input = buildInput(submittedForm, projectId, savedRevisionValue)
      // 校验门禁:存在阻断问题禁止提交
      setChecking(true)
      setBlockers(null)
      try {
        const res = await runValidation(projectId)
        const blocking = res.diagnostics.filter((d) => d.blocking || d.severity === 'blocking')
        setBlockers(blocking)
        if (blocking.length > 0) {
          setFormError(null)
          setFormErrorDetail(null)
          return
        }
      } catch {
        // 校验接口暂不可用:不拦截提交(后端受理时仍会兜底校验)
      } finally {
        setChecking(false)
      }
      setFormError(null)
      setFormErrorDetail(null)
      setSubmitting(true)
      try {
        const created = await createTask(input)
        setCreateOpen(false)
        setSelectedId(created.id)
        setFlash(t('ies.task.create_ok'))
        await loadList()
      } catch (err) {
        const error = err as ApiError
        setFormErrorDetail(formatErrorTechnicalDetails(err))
        if (error.code === 'TASK-REQ-015') {
          const field = error.location?.field ?? 'evaluation'
          const message = t('ies.task.evaluation_rejected', { field, code: error.code })
          setEvaluationServerError({ field, message })
          setFormError(message)
        } else setFormError(errorMessage(err))
      } finally {
        setSubmitting(false)
      }
    },
    [loadList, persistWorking, projectId, savedRevisionValue, setSelectedId, t],
  )

  // 打开提交对话框时预检校验门禁
  useEffect(() => {
    if (!createOpen) return
    setEvaluationAttempted(false)
    setEvaluationServerError(null)
    let cancelled = false
    setBlockers(null)
    setChecking(true)
    runValidation(projectId)
      .then((res) => {
        if (cancelled) return
        setBlockers(
          res.valid ? [] : res.diagnostics.filter((d) => d.blocking || d.severity === 'blocking'),
        )
      })
      .catch(() => {
        if (!cancelled) setBlockers(null) // 校验不可用:提交时再兜底
      })
      .finally(() => {
        if (!cancelled) setChecking(false)
      })
    return () => {
      cancelled = true
    }
  }, [createOpen, projectId])

  // 弹窗打开或建设期变化时同步建设期分年付款草稿，并按需自动展开高级对比 JSON
  useEffect(() => {
    if (!createOpen) return
    const rawK = form.constructionPeriod.trim()
    const parsedK = rawK === '' ? NaN : Number(rawK)
    if (Number.isInteger(parsedK) && parsedK >= 0) {
      const nextDrafts = parseConstructionPaymentDrafts(form.constructionPayments, parsedK)
      setPaymentDrafts(nextDrafts)
      if (parsedK === 0) {
        if (form.constructionPayments.trim() !== '[{"t":0,"ratio":1}]') {
          updateForm({ ...formRef.current, constructionPayments: '[{"t":0,"ratio":1}]' })
        }
      } else if (form.constructionPayments.trim()) {
        const syncedValue = serializeConstructionPaymentDraftsRaw(nextDrafts, parsedK)
        if (form.constructionPayments !== syncedValue) {
          updateForm({ ...formRef.current, constructionPayments: syncedValue })
        }
      }
    }
    if (form.comparison.trim()) {
      setComparisonSectionOpen(true)
      try {
        const raw = JSON.parse(form.comparison) as Record<string, unknown>
        const baseObj = raw && typeof raw.baseline === 'object' && raw.baseline !== null
          ? (raw.baseline as Record<string, unknown>)
          : null
        const factsObj = raw && typeof raw.facts === 'object' && raw.facts !== null
          ? (raw.facts as Record<string, unknown>)
          : null
        const needsJson =
          raw?.mode === 'reference'
          || baseObj?.kind === 'declared'
          || (factsObj !== null && Object.keys(factsObj).length > 0)
        if (needsJson) setComparisonJsonOpen(true)
      } catch {
        setComparisonJsonOpen(true)
      }
    } else {
      setComparisonJsonOpen(false)
      setComparisonSectionOpen(false)
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [createOpen, form.constructionPeriod])

  // 将错误字段带入对话框滚动区域，提交后立即可见。
  useEffect(() => {
    if (!formError || !createOpen) return
    const fields = [
      ['constructionPeriod', 'construction_period', 'task-construction-period'],
      ['operationYears', 'operation_years', 'task-operation-years'],
      ['discountRate', 'discount_rate', 'task-discount-rate'],
      ['constructionPayments', 'construction_payments', 'task-construction-payments'],
      ['comparison', 'comparison', 'task-comparison'],
    ] as const
    const errors = evaluationFieldErrors(formRef.current)
    const target = fields.find(([key, server]) => errors[key] ||
      evaluationServerError?.field.startsWith(`evaluation.${server}`))
    if (target) {
      const input = target[0] === 'constructionPayments'
        ? (document.getElementById('task-construction-payment-0') ?? document.getElementById(target[2]))
        : document.getElementById(target[2])
      input?.focus()
      input?.closest('.ies-form-field')?.scrollIntoView({ block: 'center' })
    }
  }, [formError, evaluationServerError, createOpen])

  const draftWorking = project?.draft?.task_working_inputs ?? null
  const draftRevision = project?.draft?.revision ?? 0
  const baselineOperationYears = project?.project_baseline?.operation_years
  useEffect(() => {
    if (project === null || !mountSynced) {
      setWorkingReady(false)
      return
    }
    const baselineOpText =
      typeof baselineOperationYears === 'number' && Number.isInteger(baselineOperationYears)
        ? String(baselineOperationYears)
        : ''
    if (dirtyRef.current) {
      if (baselineOpText && formRef.current.operationYears !== baselineOpText) {
        const synced = { ...formRef.current, operationYears: baselineOpText }
        formRef.current = synced
        setForm(synced)
      }
      setWorkingReady(true)
      return
    }
    const baseNext =
      draftWorking !== null && typeof draftWorking === 'object' && !Array.isArray(draftWorking)
        ? formFromWorking(draftWorking as Record<string, unknown>)
        : formRef.current
    const next = baselineOpText ? { ...baseNext, operationYears: baselineOpText } : baseNext
    formRef.current = next
    setForm(next)
    setWorkingReady(true)
  }, [project, draftRevision, draftWorking, baselineOperationYears, mountSynced])

  // 挂载即重读项目视图(工作台 Provider 常驻, 子页重进不自动重读)
  useEffect(() => {
    let active = true
    setMountSynced(false)
    void refreshDetailed().finally(() => {
      if (active) setMountSynced(true)
    })
    return () => {
      active = false
    }
  }, [refreshDetailed])

  // -------------------------------------------------------------------------
  // 取消 / 重试
  // -------------------------------------------------------------------------
  const doCancel = useCallback(async () => {
    if (!cancelTarget) return
    const targetId = cancelTarget.id
    setActionError(null)
    try {
      await cancelTask(projectId, targetId)
      setCancelTarget(null)
      setFlash(t('ies.task.cancel_ok', { task_id: targetId }))
      await Promise.all([
        loadList(),
        targetId === inspectedId ? loadDetail() : Promise.resolve(),
      ])
    } catch (err) {
      setActionError(translateError(err as ApiError))
      setCancelTarget(null)
    }
  }, [cancelTarget, inspectedId, loadDetail, loadList, projectId, t])

  const doRetry = useCallback(async () => {
    if (!retryTarget) return
    const targetId = retryTarget.id
    setActionError(null)
    try {
      await retryTask(projectId, targetId)
      setRetryTarget(null)
      setFlash(t('ies.task.retry_ok'))
      await Promise.all([
        loadList(),
        targetId === inspectedId ? loadDetail() : Promise.resolve(),
      ])
    } catch (err) {
      setActionError(translateError(err as ApiError))
      setRetryTarget(null)
    }
  }, [inspectedId, loadDetail, loadList, projectId, retryTarget, t])

  const cancellable = detail && (detail.status === 'queued' || detail.status === 'running' || detail.status === 'cancelling')
  const retryable = detail && (detail.status === 'failed' || detail.status === 'timed_out' || detail.status === 'cancelled')

  // -------------------------------------------------------------------------
  // 渲染
  // -------------------------------------------------------------------------
  const evaluationErrors = evaluationAttempted ? evaluationFieldErrors(form) : {}
  const evaluationError = (key: EvaluationField, serverField: string): string | null => {
    const local = evaluationErrors[key]
    if (local) return t(local)
    return evaluationServerError?.field.startsWith(`evaluation.${serverField}`)
      ? evaluationServerError.message : null
  }

  return (
    <div className="ies-stack">
      <div className="ies-page-header" style={{ marginBottom: 0 }}>
        <div>
          <h2 className="ies-page-title">{t('ies.nav.tasks')}</h2>
        </div>
        <Button
          icon="plus"
          disabled={!mountSynced || (project !== null && !workingReady)}
          onClick={() => setCreateOpen(true)}
        >
          {t('ies.task.submit')}
        </Button>
      </div>

      <div className="ies-task-layout">
        {/* 列表 */}
        <section className="ies-section" style={{ marginBottom: 0 }}>
          <Card
            title={t('ies.task.task_list')}
            actions={
              <Select
                aria-label={t('ies.common.filter')}
                value={typeFilter}
                onChange={(e) => setTypeFilter(e.target.value as 'all' | TaskType)}
                style={{ width: 'auto', minWidth: 160 }}
              >
                <option value="all">{t('ies.task.filter_all')}</option>
                {SUBMITTABLE_TYPES.map((ty) => (
                  <option key={ty} value={ty}>
                    {t(`ies.task.type_${ty}`)}
                  </option>
                ))}
              </Select>
            }
            flush
          >
            {loadError ? (
              <div style={{ padding: 'var(--ies-space-4)' }}>
                <Alert variant="error">{loadError}</Alert>
              </div>
            ) : null}
            {visibleTasks === null ? (
              <div style={{ padding: 'var(--ies-space-8)' }}>
                <Spinner size="lg" />
              </div>
            ) : visibleTasks.length === 0 ? (
              <EmptyState
                icon="clock"
                title={t('ies.task.no_tasks')}
                description={t('ies.task.no_tasks_hint')}
              />
            ) : (
              <Table>
                <THead>
                  <TR>
                    <TH>{t('ies.common.id')}</TH>
                    <TH>{t('ies.common.type')}</TH>
                    <TH>{t('ies.common.status')}</TH>
                    <TH>{t('ies.task.percent')}</TH>
                    <TH>{t('ies.common.created_at')}</TH>
                    <TH>{t('ies.task.requester')}</TH>
                  </TR>
                </THead>
                <TBody>
                  {visibleTasks.map((tk) => (
                    <TR
                      key={tk.id}
                      clickable
                      className={inspectedId === tk.id ? 'ies-table__row--active' : undefined}
                      onClick={() => {
                        if (draftLoadingTaskId !== null) return
                        setActionError(null)
                        setSelectedId(tk.id)
                      }}
                    >
                      <TD className="ies-mono">#{tk.id}</TD>
                      <TD>{t(`ies.task.type_${tk.type}`)}</TD>
                      <TD>
                        <div className="ies-form-row">
                          <TaskStatusBadge status={tk.status} />
                          {!(tk.status === 'completed' && tk.business_outcome === 'normal_completion') ? (
                            <TaskOutcomeBadge outcome={tk.business_outcome} />
                          ) : null}
                        </div>
                      </TD>
                      <TD>
                        <ProgressBar
                          percent={progressOf(tk)}
                          running={tk.status === 'running' || tk.status === 'queued'}
                        />
                      </TD>
                      <TD title={formatDateTime(tk.requested_at)}>
                        {formatRelativeTime(tk.requested_at)}
                      </TD>
                      <TD>{tk.requested_by === me?.id ? t('ies.task.me') : `#${tk.requested_by}`}</TD>
                    </TR>
                  ))}
                </TBody>
              </Table>
            )}
          </Card>
        </section>

        {/* 详情 */}
        <section className="ies-task-detail">
          <Card
            title={t('ies.task.detail')}
            actions={detailLoading ? <Spinner size="sm" /> : null}
          >
            {!inspectedId ? (
              <EmptyState icon="info" title={t('ies.task.select_task_hint')} />
            ) : detailError ? (
              <Alert variant="error" title={t('ies.common.load_failed', { reason: '' })}>
                {detailError}
              </Alert>
            ) : !detail ? (
              <div style={{ padding: 'var(--ies-space-8)' }}>
                <Spinner size="lg" />
              </div>
            ) : (
              <>
                <div className="ies-flex ies-flex--between ies-flex--wrap" style={{ marginBottom: 'var(--ies-space-3)' }}>
                  <div className="ies-form-row">
                    <TaskStatusBadge status={detail.status} />
                    {!(detail.status === 'completed' && detail.business_outcome === 'normal_completion') ? (
                      <TaskOutcomeBadge outcome={detail.business_outcome} />
                    ) : null}
                    <span className="ies-badge ies-badge--neutral ies-badge--shape-square ies-mono">
                      <span className="ies-badge__label">#{detail.id}</span>
                    </span>
                  </div>
                  <div className="ies-form-row">
                    {detail.calc_snapshot ? (
                      <Button
                        id="task-load-snapshot-btn"
                        size="sm"
                        variant="secondary"
                        loading={draftLoadingTaskId === detail.id}
                        disabled={draftLoadingTaskId !== null}
                        onClick={() => {
                          setActionError(null)
                          dirtyRef.current = false
                          void loadTaskIntoWorkspace(detail.id).then(async (res) => {
                            if (res.error !== null) {
                              setActionError(res.error)
                              return
                            }
                            if (res.loaded) {
                              try {
                                const latestCfg = await getCalcConfig(projectId)
                                setConfig(latestCfg)
                              } catch {
                                setConfig(null)
                              }
                              setFlash(t('ies.task.draft_loaded', { task_id: detail.id }))
                            }
                          })
                        }}
                      >
                        {t('ies.task.load_snapshot')}
                      </Button>
                    ) : null}
                    {detail.evidence.length > 0 ? (
                      <Link
                        className="ies-btn ies-btn--secondary ies-btn--sm"
                        to={`/projects/${projectId}/results?package=${detail.evidence[0].package_id}`}
                      >
                        {t('ies.task.view_results')}
                      </Link>
                    ) : null}
                  </div>
                </div>

                {detail.status === 'running' || detail.status === 'queued' || detail.status === 'cancelling' ? (
                  <div style={{ marginBottom: 'var(--ies-space-3)' }}>
                    <ProgressBar
                      percent={progressOf(detail)}
                      running={detail.status === 'running' || detail.status === 'queued'}
                    />
                  </div>
                ) : null}

                <dl className="ies-kv">
                  <dt>{t('ies.common.type')}</dt>
                  <dd>{t(`ies.task.type_${detail.type}`)}</dd>
                  <dt>{t('ies.task.requester')}</dt>
                  <dd>{detail.requested_by === me?.id ? t('ies.task.me') : `#${detail.requested_by}`}</dd>
                  <dt>{t('ies.common.created_at')}</dt>
                  <dd className="ies-mono">{formatDateTime(detail.requested_at)}</dd>
                  {(() => {
                    const lastAttempt = detail.attempts[detail.attempts.length - 1]
                    if (!lastAttempt?.started_at || !lastAttempt?.finished_at) return null
                    const sec = Math.max(
                      0,
                      Math.round((new Date(lastAttempt.finished_at).getTime() - new Date(lastAttempt.started_at).getTime()) / 1000),
                    )
                    if (!Number.isFinite(sec)) return null
                    return (
                      <>
                        <dt>{t('ies.task.duration')}</dt>
                        <dd className="ies-mono">{sec < 60 ? `${sec}s` : `${Math.floor(sec / 60)}m ${sec % 60}s`}</dd>
                      </>
                    )
                  })()}
                  {detail.calc_snapshot ? (
                    <>
                      <dt>{t('ies.task.snapshot')}</dt>
                      <dd className="ies-mono">
                        #{detail.calc_snapshot.id}
                        {detail.calc_snapshot.random_seed !== null &&
                        detail.calc_snapshot.random_seed !== undefined
                          ? ` · seed ${detail.calc_snapshot.random_seed}`
                          : ''}
                        {detail.calc_snapshot.config_revision !== null &&
                        detail.calc_snapshot.config_revision !== undefined
                          ? ` · ${t('ies.task.snapshot_config_revision', { revision: detail.calc_snapshot.config_revision })}`
                          : ''}
                      </dd>
                    </>
                  ) : null}
                  {detail.progress?.stage && detail.status !== 'completed' ? (
                    <>
                      <dt>{t('ies.task.stage')}</dt>
                      <dd>{detail.progress.stage}</dd>
                    </>
                  ) : null}
                </dl>

                <div className="ies-subblock">
                  <h3>{t('ies.task.diagnostics')}</h3>
                  {detail.diagnostics.length > 0 ? (
                    <ul className="ies-diag-list">
                      {detail.diagnostics.map((d, i) => (
                        <DiagnosticItem key={`${d.code}-${i}`} diag={d} />
                      ))}
                    </ul>
                  ) : (
                    <p className="ies-text-secondary">
                      {t('ies.task.no_diagnostics')}
                    </p>
                  )}
                </div>

                {/* 冻结输入: 所选任务快照的只读投影(非当前草稿); 保持可见支持可追溯验证 */}
                <div className="ies-subblock">
                  <h3>{t('ies.task.frozen_inputs')}</h3>
                  {frozenLoading ? (
                    <div style={{ padding: 'var(--ies-space-2)' }}>
                      <Spinner size="sm" />
                    </div>
                  ) : frozenError ? (
                    <Alert variant="error">{frozenError}</Alert>
                  ) : !frozenInputs ? null : frozenInputs.snapshot === null ? (
                    <p className="ies-text-secondary">
                      {t('ies.task.frozen_no_snapshot')}
                    </p>
                  ) : (
                    <FrozenInputsView
                      inputs={frozenInputs}
                      versions={versions}
                      datasetNames={frozenDatasetNames}
                      locale={locale}
                      labels={{
                        snapshot: t('ies.task.frozen_snapshot'),
                        version: t('ies.task.frozen_version'),
                        datasets: t('ies.task.frozen_datasets'),
                        evaluation: t('ies.task.frozen_evaluation'),
                        config: t('ies.task.frozen_config'),
                        planning: t('ies.task.frozen_planning'),
                        finance: t('ies.task.frozen_finance'),
                        models: t('ies.task.frozen_models'),
                      }}
                    />
                  )}
                </div>

                {/* 次要技术信息(运行资源与尝试历史)默认折叠, 按需展开 */}
                {(detail.progress?.detail.worker_resources || detail.attempts.length > 0) ? (
                  <details className="ies-disclosure" style={{ marginTop: 'var(--ies-space-4)' }}>
                    <summary className="ies-disclosure__summary">{t('ies.task.tech_details')}</summary>
                    <div className="ies-disclosure__body">
                      <dl className="ies-kv">
                        <dt>{t('ies.task.attempt')}</dt>
                        <dd className="ies-mono">
                          {detail.attempt_count}/{detail.max_attempts}
                        </dd>
                      </dl>
                      <WorkerResourcesView resources={detail.progress?.detail.worker_resources} />
                      {detail.attempts.length > 1 ? (
                        <div style={{ marginTop: 'var(--ies-space-3)' }}>
                          <Table>
                            <THead>
                              <TR>
                                <TH>{t('ies.task.attempt')}</TH>
                                <TH>{t('ies.common.status')}</TH>
                                <TH>{t('ies.common.updated_at')}</TH>
                              </TR>
                            </THead>
                            <TBody>
                              {detail.attempts.map((a) => (
                                <TR key={a.attempt_no}>
                                  <TD className="ies-mono">{a.attempt_no}</TD>
                                  <TD>
                                    <Badge variant="neutral" label={a.status} />
                                  </TD>
                                  <TD className="ies-mono">{formatDateTime(a.finished_at ?? a.started_at)}</TD>
                                </TR>
                              ))}
                            </TBody>
                          </Table>
                        </div>
                      ) : null}
                    </div>
                  </details>
                ) : null}

                {actionError ? (
                  <div style={{ marginTop: 'var(--ies-space-3)' }}>
                    <Alert variant="error">{actionError}</Alert>
                  </div>
                ) : null}

                {cancellable || retryable ? (
                  <div className="ies-form-actions">
                    {cancellable ? (
                      <Button variant="danger" onClick={() => setCancelTarget(detail)}>
                        <Icon name="stop" size={14} />
                        {t('ies.task.cancel')}
                      </Button>
                    ) : null}
                    {retryable ? (
                      <Button variant="secondary" onClick={() => setRetryTarget(detail)}>
                        {t('ies.task.retry')}
                      </Button>
                    ) : null}
                  </div>
                ) : null}
            </>
          )}
        </Card>
      </section>
      </div>

      {/* 提交任务对话框(关闭即把脏工作输入后台落草稿, 不建任务;
          对话框立即关闭以便继续导航/选择, 不被网络停顿的保存卡住;
          落定失败经工作台自动保存指示可见, 不当成功静默丢编辑;
          提交按钮仍先落定再冻结, 与关闭路径不同) */}
      <Dialog
        open={createOpen}
        onClose={() => {
          setCreateOpen(false)
          setFormError(null)
          setFormErrorDetail(null)
          void flushWorking()
        }}
        title={t('ies.task.submit')}
        size="lg"
        footer={
          <>
            <Button
              variant="secondary"
              onClick={() => {
                // 与对话框 onClose 同语义: 立即关闭, 脏输入后台落定。
                setCreateOpen(false)
                setFormError(null)
                setFormErrorDetail(null)
                void flushWorking()
              }}
            >
              {t('ies.common.cancel')}
            </Button>
            <Button
              loading={submitting || checking}
              disabled={!hasSavedConfigValue || !workingReady}
              onClick={() => {
                void submit()
              }}
            >
              {t('ies.task.submit')}
            </Button>
          </>
        }
      >
        <div className="ies-section">
          <Alert variant="info">{t('ies.task.submit_hint')}</Alert>
        </div>
        {semanticsError ? (
          <div className="ies-section">
            <PlatformSemanticsAlert error={semanticsError} />
          </div>
        ) : null}
        {savedRevisionValue !== null ? (
          <div className="ies-section">
            <Alert variant="info">{t('ies.task.config_ref_note', { revision: savedRevisionValue })}</Alert>
          </div>
        ) : null}

        {checking ? (
          <div className="ies-section">
            <Spinner size="sm" />
            <span className="ies-form-message" style={{ marginLeft: 'var(--ies-space-2)' }}>
              {t('ies.task.validation_checking')}
            </span>
          </div>
        ) : null}
        {blockers !== null && blockers.length > 0 ? (
          <div className="ies-section">
            <Alert variant="error" title={t('ies.task.validation_blocked', { count: blockers.length })}>
              {t('ies.task.validation_blocked_note')}
            </Alert>
            <ul className="ies-diag-list">
              {blockers.map((d, i) => (
                <DiagnosticItem key={`${d.code}-${i}`} diag={d} />
              ))}
            </ul>
          </div>
        ) : null}

        <FormField label={t('ies.common.type')} htmlFor="task-type">
          <Select
            id="task-type"
            value={form.type}
            onChange={(e) => updateForm({ ...form, type: e.target.value as 'calc' | 'optimization' })}
          >
            {SUBMITTABLE_TYPES.map((ty) => (
              <option key={ty} value={ty}>
                {t(`ies.task.type_${ty}`)} — {t(`ies.task.type_${ty}_desc`)}
              </option>
            ))}
          </Select>
        </FormField>

        {config ? (
          <Card title={t('ies.task.config_summary')} className="ies-section">
            <dl className="ies-kv">
              <dt>{t('ies.config.mode')}</dt>
              <dd>{calcSummary?.mode || '—'}</dd>
              {calcSummary?.algorithm ? (
                <>
                  <dt>{t('ies.config.algorithm')}</dt>
                  <dd>{calcSummary.algorithm}</dd>
                </>
              ) : (
                <>
                  <dt>{t('ies.config.generator')}</dt>
                  <dd>{calcSummary?.generator || '—'}</dd>
                  <dt>{t('ies.config.solver')}</dt>
                  <dd>{calcSummary?.solver || '—'}</dd>
                </>
              )}
              {calcSummary?.evaluators && calcSummary.evaluators.length > 0 ? (
                <>
                  <dt>{t('ies.config.evaluators')}</dt>
                  <dd>{calcSummary.evaluators.map((e) => e.evaluator).join(', ')}</dd>
                </>
              ) : null}
              <dt>{t('ies.config.precision')}</dt>
              <dd>{calcSummary?.precision || '—'}</dd>
            </dl>
            {savedRevisionValue === null ? (
              <div style={{ marginTop: 'var(--ies-space-2)' }}>
                <Alert variant="error">{t('ies.task.config_required')}</Alert>
              </div>
            ) : null}
          </Card>
        ) : (
          <Alert variant="error" title={t('ies.common.load_failed', { reason: '' })}>
            {t('ies.task.submit_hint')}
          </Alert>
        )}

        <div className="ies-section">
          <Alert variant="info">{t('ies.task.datasets_note')}</Alert>
        </div>

        <fieldset className="ies-fieldset">
          <legend>{t('ies.task.evaluation')}</legend>
          <p className="ies-form-message" style={{ marginBottom: 'var(--ies-space-2)' }}>
            {t('ies.task.evaluation_hint')}
          </p>
          <FormField
            label={t('ies.task.construction_period')}
            htmlFor="task-construction-period"
            required
            error={evaluationError('constructionPeriod', 'construction_period')}
            semantics={domainSemantics(platformSemantics, 'evaluation', 'construction_period')}
          >
            <Input
              id="task-construction-period"
              invalid={Boolean(evaluationError('constructionPeriod', 'construction_period'))}
              aria-describedby={evaluationError('constructionPeriod', 'construction_period') ? 'task-construction-period-hint' : undefined}
              value={form.constructionPeriod}
              placeholder={t('ies.task.construction_period_example')}
              inputMode="numeric"
              onChange={(e) => updateForm({ ...form, constructionPeriod: e.target.value })}
            />
          </FormField>
          <FormField
            label={t('ies.task.operation_years')}
            htmlFor="task-operation-years"
            required
            hint={t('ies.task.operation_years_from_baseline')}
            error={evaluationError('operationYears', 'operation_years')}
            semantics={domainSemantics(platformSemantics, 'evaluation', 'operation_years')}
          >
            <Input
              id="task-operation-years"
              readOnly
              invalid={Boolean(evaluationError('operationYears', 'operation_years'))}
              aria-describedby={evaluationError('operationYears', 'operation_years') ? 'task-operation-years-hint' : undefined}
              value={form.operationYears}
              placeholder={t('ies.task.operation_years_example')}
              inputMode="numeric"
            />
          </FormField>
          <p className="ies-form-message" style={{ marginBottom: 'var(--ies-space-2)' }}>
            {t('ies.task.evaluation_years_derived', {
              years: deriveEvaluationYears(form) ?? '—',
            })}
          </p>
          <FormField
            label={t('ies.task.discount_rate')}
            htmlFor="task-discount-rate"
            required
            error={evaluationError('discountRate', 'discount_rate')}
            semantics={domainSemantics(platformSemantics, 'evaluation', 'discount_rate')}
          >
            <Input
              id="task-discount-rate"
              invalid={Boolean(evaluationError('discountRate', 'discount_rate'))}
              aria-describedby={evaluationError('discountRate', 'discount_rate') ? 'task-discount-rate-hint' : undefined}
              value={form.discountRate}
              placeholder={t('ies.task.discount_rate_example')}
              inputMode="decimal"
              onChange={(e) => updateForm({ ...form, discountRate: e.target.value })}
            />
          </FormField>
          <FormField
            label={t('ies.task.construction_payments')}
            htmlFor="task-construction-payments"
            required
            error={evaluationError('constructionPayments', 'construction_payments')}
            semantics={domainSemantics(platformSemantics, 'evaluation', 'construction_payments')}
          >
            {(() => {
              const rawK = form.constructionPeriod.trim()
              const parsedK = rawK === '' ? NaN : Number(rawK)
              const validK = Number.isInteger(parsedK) && parsedK >= 0
              const isEn = locale === 'en'
              if (!validK) {
                return (
                  <p id="task-construction-payments" className="ies-form-message">
                    {isEn
                      ? 'Enter a valid construction period (0 or positive integer) first.'
                      : '请先填写合法的建设期年限（0 或正整数）。'}
                  </p>
                )
              }
              if (parsedK === 0) {
                return (
                  <div id="task-construction-payments" className="ies-subblock">
                    <div className="ies-inline-row" style={{ alignItems: 'center', gap: 'var(--ies-space-2)' }}>
                      <span className="ies-muted" style={{ minWidth: 110 }}>
                        {isEn ? 'Year 0 (Start)' : '第 0 年（建设起点）'}
                      </span>
                      <Input
                        id="task-construction-payment-0"
                        value="1"
                        readOnly
                        invalid={Boolean(evaluationError('constructionPayments', 'construction_payments'))}
                        aria-describedby={[
                          evaluationError('constructionPayments', 'construction_payments') ? 'task-construction-payments-hint' : null,
                          'task-construction-payments-contract',
                        ].filter(Boolean).join(' ')}
                        aria-label={isEn ? 'Year 0 payment ratio' : '第 0 年付款比例'}
                      />
                      <Badge variant="success" label={isEn ? 'Sum = 1 (Locked)' : '合计 = 1（自动锁定）'} />
                    </div>
                  </div>
                )
              }
              const summary = serializeConstructionPaymentDrafts(paymentDrafts, parsedK)
              const years = Array.from({ length: parsedK + 1 }, (_, idx) => idx)
              const onPaymentRowChange = (yearIdx: number, rawVal: string) => {
                const nextDrafts = { ...paymentDrafts, [yearIdx]: rawVal }
                setPaymentDrafts(nextDrafts)
                updateForm({
                  ...formRef.current,
                  constructionPayments: serializeConstructionPaymentDraftsRaw(nextDrafts, parsedK),
                })
              }
              return (
                <div id="task-construction-payments" className="ies-subblock">
                  <div className="ies-stack" style={{ gap: 'var(--ies-space-2)' }}>
                    {years.map((yr) => (
                      <div key={yr} className="ies-inline-row" style={{ alignItems: 'center', gap: 'var(--ies-space-2)' }}>
                        <label
                          htmlFor={`task-construction-payment-${yr}`}
                          className="ies-muted"
                          style={{ minWidth: 110 }}
                        >
                          {isEn ? `Year ${yr} (t=${yr})` : `第 ${yr} 年 (t=${yr})`}
                        </label>
                        <Input
                          id={`task-construction-payment-${yr}`}
                          value={paymentDrafts[yr] ?? ''}
                          invalid={Boolean(evaluationError('constructionPayments', 'construction_payments'))}
                          aria-describedby={[
                            evaluationError('constructionPayments', 'construction_payments') ? 'task-construction-payments-hint' : null,
                            'task-construction-payments-contract',
                          ].filter(Boolean).join(' ')}
                          placeholder={yr === 0 ? '0.5' : '0'}
                          inputMode="decimal"
                          onChange={(e) => onPaymentRowChange(yr, e.target.value)}
                        />
                      </div>
                    ))}
                  </div>
                  <div style={{ marginTop: 'var(--ies-space-2)', display: 'flex', alignItems: 'center', gap: 'var(--ies-space-2)' }}>
                    <Badge
                      variant={summary.valid && summary.equalsOne ? 'success' : 'warning'}
                      label={isEn
                        ? `Exact sum: ${summary.totalDisplay} / 1`
                        : `精确合计：${summary.totalDisplay} / 1`}
                    />
                    {!summary.valid || !summary.equalsOne ? (
                      <span className="ies-form-message">
                        {isEn
                          ? 'Non-negative decimal ratios must sum to exactly 1.'
                          : '各年非负小数比例之和须精确等于 1（留空或填 0 的年份将自动忽略）。'}
                      </span>
                    ) : null}
                  </div>
                </div>
              )
            })()}
          </FormField>
          <p id="task-construction-payments-contract" className="ies-form-message" style={{ marginBottom: 'var(--ies-space-2)' }}>
            {t('ies.task.construction_payments_hint')}
          </p>
          {(() => {
            let parsedCmp: Record<string, unknown> | null = null
            if (form.comparison.trim()) {
              try {
                const raw = JSON.parse(form.comparison) as unknown
                if (raw && typeof raw === 'object' && !Array.isArray(raw)) {
                  parsedCmp = raw as Record<string, unknown>
                }
              } catch {
                parsedCmp = null
              }
            }
            const cmpMode =
              parsedCmp?.mode === 'difference' || parsedCmp?.mode === 'reference'
                ? parsedCmp.mode
                : 'absolute'
            const baselineObj =
              parsedCmp && typeof parsedCmp.baseline === 'object' && parsedCmp.baseline !== null
                ? (parsedCmp.baseline as Record<string, unknown>)
                : null
            const baselineTaskId =
              baselineObj?.kind === 'task_result' && typeof baselineObj.task_id === 'number'
                ? String(baselineObj.task_id)
                : ''
            const comparabilityObj =
              parsedCmp && typeof parsedCmp.comparability === 'object' && parsedCmp.comparability !== null
                ? (parsedCmp.comparability as Record<string, unknown>)
                : null
            const serviceBasis = typeof comparabilityObj?.service_basis === 'string' ? comparabilityObj.service_basis : ''
            const differences = typeof comparabilityObj?.differences === 'string' ? comparabilityObj.differences : ''
            const completedTasks = (tasks ?? []).filter((tk) => tk.status === 'completed')

            const applyComparisonObj = (nextObj: Record<string, unknown> | null) => {
              updateForm({
                ...formRef.current,
                comparison: nextObj ? JSON.stringify(nextObj, null, 2) : '',
              })
            }

            const onModeChange = (nextMode: string) => {
              if (nextMode === 'absolute') {
                applyComparisonObj(null)
                return
              }
              const base: Record<string, unknown> = parsedCmp ? { ...parsedCmp } : {}
              base.mode = nextMode
              if (!base.comparability || typeof base.comparability !== 'object') {
                base.comparability = { service_basis: '', differences: '' }
              }
              if (!base.facts || typeof base.facts !== 'object') {
                base.facts = {}
              }
              applyComparisonObj(base)
            }

            const onSelectBaselineTask = async (rawTaskId: string) => {
              const numId = Number(rawTaskId)
              if (!rawTaskId || !Number.isInteger(numId)) return
              let evidenceId = 0
              try {
                const res = await getResult(projectId, numId)
                evidenceId = res.evidence_package_id ?? 0
              } catch {
                evidenceId = 0
              }
              const base: Record<string, unknown> = parsedCmp ? { ...parsedCmp } : { mode: cmpMode }
              if (base.mode !== 'difference' && base.mode !== 'reference') base.mode = 'difference'
              base.baseline = {
                kind: 'task_result',
                task_id: numId,
                ...(evidenceId > 0 ? { evidence_id: evidenceId } : {}),
              }
              if (!base.comparability || typeof base.comparability !== 'object') {
                base.comparability = { service_basis: serviceBasis, differences }
              }
              if (!base.facts || typeof base.facts !== 'object') {
                base.facts = {}
              }
              applyComparisonObj(base)
            }

            const onComparabilityChange = (field: 'service_basis' | 'differences', value: string) => {
              const base: Record<string, unknown> = parsedCmp ? { ...parsedCmp } : { mode: cmpMode }
              const prevCmp =
                base.comparability && typeof base.comparability === 'object'
                  ? (base.comparability as Record<string, unknown>)
                  : {}
              base.comparability = { ...prevCmp, [field]: value }
              applyComparisonObj(base)
            }

            const hasComparisonError = Boolean(evaluationError('comparison', 'comparison'))
            const isComparisonExpanded = comparisonSectionOpen || Boolean(form.comparison.trim()) || hasComparisonError

            return (
              <details
                open={isComparisonExpanded}
                onToggle={(e) => setComparisonSectionOpen((e.currentTarget as HTMLDetailsElement).open)}
                className="ies-subblock"
                style={{ marginTop: 'var(--ies-space-2)' }}
                data-testid="task-comparison-disclosure"
              >
                <summary style={{ cursor: 'pointer', fontWeight: 500, padding: 'var(--ies-space-1) 0' }}>
                  {t('ies.task.comparison_advanced_toggle')}
                </summary>
                <div style={{ marginTop: 'var(--ies-space-2)' }}>
                  <FormField
                    label={t('ies.task.comparison')}
                    htmlFor="task-comparison-mode"
                    semantics={domainSemantics(platformSemantics, 'evaluation', 'comparison')}
                  >
                    <Select
                      id="task-comparison-mode"
                      value={cmpMode}
                      onChange={(e) => onModeChange(e.target.value)}
                    >
                      <option value="absolute">{t('ies.task.comparison_mode_absolute')}</option>
                      <option value="difference">{t('ies.task.comparison_mode_difference')}</option>
                      <option value="reference">{t('ies.task.comparison_mode_reference')}</option>
                    </Select>
                  </FormField>
                  {cmpMode !== 'absolute' ? (
                    <div className="ies-subblock" style={{ marginBottom: 'var(--ies-space-2)' }}>
                      <FormField
                        label={t('ies.task.comparison_baseline_task')}
                        htmlFor="task-comparison-baseline-task"
                      >
                        <Select
                          id="task-comparison-baseline-task"
                          value={baselineTaskId}
                          onChange={(e) => void onSelectBaselineTask(e.target.value)}
                        >
                          <option value="">{t('ies.task.comparison_baseline_choose')}</option>
                          {completedTasks.map((tk) => (
                            <option key={tk.id} value={String(tk.id)}>
                              #{tk.id} ({tk.type})
                            </option>
                          ))}
                        </Select>
                      </FormField>
                      <FormField
                        label={t('ies.task.comparison_service_basis')}
                        htmlFor="task-comparison-service-basis"
                      >
                        <Input
                          id="task-comparison-service-basis"
                          value={serviceBasis}
                          onChange={(e) => onComparabilityChange('service_basis', e.target.value)}
                        />
                      </FormField>
                      <FormField
                        label={t('ies.task.comparison_differences')}
                        htmlFor="task-comparison-differences"
                      >
                        <Input
                          id="task-comparison-differences"
                          value={differences}
                          onChange={(e) => onComparabilityChange('differences', e.target.value)}
                        />
                      </FormField>
                    </div>
                  ) : null}
                  <div style={{ marginTop: 'var(--ies-space-2)' }}>
                    <Button
                      type="button"
                      variant="secondary"
                      size="sm"
                      onClick={() => setComparisonJsonOpen((prev) => !prev)}
                    >
                      {comparisonJsonOpen
                        ? (locale === 'en' ? 'Hide advanced comparison JSON' : '收起高级对比原始 JSON')
                        : (locale === 'en' ? 'Advanced: edit comparison JSON' : '高级：查看 / 编辑对比原始 JSON')}
                    </Button>
                  </div>
                  {comparisonJsonOpen || hasComparisonError ? (
                    <>
                      <FormField
                        label={t('ies.task.comparison_json')}
                        htmlFor="task-comparison"
                        error={evaluationError('comparison', 'comparison')}
                      >
                        <textarea id="task-comparison" className="ies-input" rows={6}
                          value={form.comparison} aria-describedby="task-comparison-contract"
                          onChange={(e) => updateForm({ ...form, comparison: e.target.value })} />
                      </FormField>
                      <p id="task-comparison-contract" className="ies-form-message">{t('ies.task.comparison_hint')}</p>
                    </>
                  ) : null}
                </div>
              </details>
            )
          })()}
        </fieldset>

        {formError ? (
          <Alert variant="error" title={t('ies.task.create_failed_short', { reason: '' })}>
            <div>{formError}</div>
            {formErrorDetail ? (
              <details style={{ marginTop: 8 }}>
                <summary style={{ cursor: 'pointer', fontSize: 12 }}>{t('ies.common.tech_details')}</summary>
                <pre style={{ marginTop: 6, marginBottom: 0, whiteSpace: 'pre-wrap', fontSize: 12 }}>{formErrorDetail}</pre>
              </details>
            ) : null}
          </Alert>
        ) : null}
      </Dialog>

      {/* 取消确认 */}
      <Dialog
        open={cancelTarget !== null}
        onClose={() => setCancelTarget(null)}
        title={t('ies.task.cancel')}
        size="sm"
        footer={
          <>
            <Button variant="secondary" onClick={() => setCancelTarget(null)}>
              {t('ies.common.cancel')}
            </Button>
            <Button variant="danger" onClick={() => void doCancel()}>
              {t('ies.common.confirm')}
            </Button>
          </>
        }
      >
        {cancelTarget ? (
          <p style={{ fontSize: 'var(--ies-fs-sm)' }}>
            {t('ies.task.cancel_confirm', { task_id: cancelTarget.id })}
          </p>
        ) : null}
      </Dialog>

      {/* 重试确认 */}
      <Dialog
        open={retryTarget !== null}
        onClose={() => setRetryTarget(null)}
        title={t('ies.task.retry')}
        size="sm"
        footer={
          <>
            <Button variant="secondary" onClick={() => setRetryTarget(null)}>
              {t('ies.common.cancel')}
            </Button>
            <Button onClick={() => void doRetry()}>{t('ies.common.confirm')}</Button>
          </>
        }
      >
        {retryTarget ? (
          <p style={{ fontSize: 'var(--ies-fs-sm)' }}>
            {t('ies.task.retry_confirm', { id: retryTarget.id })}
          </p>
        ) : null}
      </Dialog>

      {/* 操作结果提示 */}
      {flash ? (
        <div
          role="status"
          style={{
            position: 'fixed',
            right: 'var(--ies-space-5)',
            bottom: 'var(--ies-space-5)',
            zIndex: 90,
          }}
        >
          <Alert variant="success" closable onClose={() => setFlash(null)}>
            {flash}
          </Alert>
        </div>
      ) : null}
    </div>
  )
}
