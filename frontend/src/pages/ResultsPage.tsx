/**
 * 结果分析(ResultsPage)。
 *
 * 采用「顶层紧凑摘要栏（含一键 Excel 导出与导出中心入口）+ 动态分区 Tab + 一级图表可视化 / 二级分页明细页」架构：
 * - 总览(overview): 求解状态（封存）、核心财务 KPI 卡片与趋势预览、并联评价器状态与单项重试、自描述评价报告、建设决策、规划解预览与方案应用；
 * - 财务与现金流(financial): 评价现金流组合图、运营年度分量图、建设付款与净现金项、基准比较，支持下钻二级明细表；
 * - 过程与税务(tax): 需量账单、增值税、所得税与折旧、命名成本/金额、具名收付与资产图表，全部支持下钻二级筛选分页表；
 * - 工程与曲线(engineering): 计算步曲线(支持图例开关与窗口翻页)、步序列原始数据表及工程/环境指标；
 * - 动态评价器 Tab（eval:<evaluator>）: 每个自描述评价器报告独立展示。
 */

import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'

import { ComboChart } from '../components/charts'
import {
  Alert,
  Badge,
  Button,
  Card,
  Dialog,
  EmptyState,
  Select,
  Spinner,
  Table,
  Tabs,
  TaskOutcomeBadge,
  TaskStatusBadge,
  TBody,
  TD,
  TH,
  THead,
  TR,
} from '../components/ui'
import type { BadgeVariant, IconName, TabItem } from '../components/ui'
import { getStageCatalog, type StageCatalogEntryDto } from '../features/config'
import { listDatasets, listVersions as listDatasetVersions } from '../features/datasets'
import { applyScheme, listVersions } from '../features/project-versions'
import {
  getResultWithExtensions,
  type SolutionConstructionUnit,
  type SourcePlanningVariable,
} from '../features/results/api'
import {
  buildCashflowChartData,
  buildResultSearchParams,
  DEFAULT_HOURLY_WINDOW_DAYS,
  DETAIL_PARENT_TAB,
  EngineeringTabView,
  EvaluationReportSection,
  FinancialAbsenceAlert,
  FinancialTabView,
  formatEvaluatorDetail,
  HostEvidenceAndPostSolvePanel,
  isEvaluatorTab,
  parseResultNavigation,
  readHourly,
  resolveEvaluatorTabs,
  ResultDetailView,
  retryEvaluator,
  SealedFinancialCore,
  select as selectTaskResult,
  TaxDetailsTabView,
  windowDaysToSteps,
} from '../features/results'
import type {
  EvaluatorResultTab,
  FixedResultTab,
  HourlyRefGroup,
  HourlySeriesMeta,
  HourlyWindowDays,
  ResultDetail,
  ResultTab,
} from '../features/results'
import { exportTaskReport } from '../application/exportTaskReport'
import { translateError, useI18n } from '../i18n'
import type { Locale } from '../i18n'
import { formatDateTime, formatNumber, formatPercent } from '../lib/format'
import { downloadBlob } from '../shared/download'
import type {
  ApiError,
  Currency,
  EvaluationReportBlock,
  EvaluatorResultEntry,
  EvaluatorRunStatus,
  EvidencePackageSummary,
  ExcelExportInput,
  FinancialAbsence,
  FinancialEvaluationBlock,
  MetricValue,
  PlanningSolution,
  SnapshotRefs,
  SolverSummary,
  TaskOutcome,
} from '../types'
import { useEffectiveTaskContext, useWorkbench } from './workbench'

const EVAL_STATUS_META: Record<EvaluatorRunStatus, { variant: BadgeVariant; icon: IconName }> = {
  succeeded: { variant: 'success', icon: 'check' },
  failed: { variant: 'danger', icon: 'cross' },
  timed_out: { variant: 'danger', icon: 'cross' },
  cancelled: { variant: 'warning', icon: 'warning' },
  skipped: { variant: 'neutral', icon: 'info' },
}

const TAB_LABEL_KEYS: Record<FixedResultTab, string> = {
  overview: 'ies.result.tab_overview',
  financial: 'ies.result.tab_financial',
  tax: 'ies.result.tab_tax',
  engineering: 'ies.result.tab_engineering',
}

export default function ResultsPage() {
  const { t, locale } = useI18n()
  const [searchParams, setSearchParams] = useSearchParams()
  const { projectId, project, refreshDetailed, selectTaskWithDraft, draftLoadingTaskId } = useWorkbench()
  const currency: Currency = project?.currency ?? 'CNY'
  const baselineResolution = project?.project_baseline?.resolution
  const baselineStartYear = project?.project_baseline?.start_year

  // 一级 Tab 与二级明细页 URL 状态（唯一导航真相源）
  const nav = useMemo(() => parseResultNavigation(searchParams), [searchParams])
  const activeTab = nav.tab
  const activeDetail = nav.detail

  const handleTabChange = useCallback(
    (nextTab: ResultTab) => {
      setSearchParams((prev) => buildResultSearchParams(prev, { tab: nextTab, detail: null }))
    },
    [setSearchParams],
  )

  const handleOpenDetail = useCallback(
    (detail: ResultDetail) => {
      setSearchParams((prev) =>
        buildResultSearchParams(prev, { tab: DETAIL_PARENT_TAB[detail], detail }),
      )
    },
    [setSearchParams],
  )

  const handleBackFromDetail = useCallback(() => {
    const parentTab = activeDetail ? DETAIL_PARENT_TAB[activeDetail] : activeTab
    setSearchParams((prev) => buildResultSearchParams(prev, { tab: parentTab, detail: null }))
  }, [activeDetail, activeTab, setSearchParams])

  // URL ?package= 直达参数(仅首次读取)
  const [initialPkgParam] = useState<number | null>(() => {
    const v = Number(new URLSearchParams(window.location.search).get('package'))
    return Number.isFinite(v) && v > 0 ? v : null
  })
  const [linkTaskId, setLinkTaskId] = useState<number | null>(() => (initialPkgParam !== null ? -1 : null))
  const [linkDone, setLinkDone] = useState(false)

  const taskCtx = useEffectiveTaskContext(initialPkgParam !== null && !linkDone ? linkTaskId : undefined)
  const { loading, loadError } = { loading: taskCtx.loading, loadError: taskCtx.error }

  const options = useMemo(() => {
    const collected: Array<{
      packageId: number
      taskId: number
      status: EvidencePackageSummary['status']
      outcome: TaskOutcome | null
    }> = []
    for (const tk of taskCtx.history) {
      if (tk.latest_package_id === null || tk.latest_evidence_status === null) continue
      collected.push({
        packageId: tk.latest_package_id,
        taskId: tk.id as number,
        status: tk.latest_evidence_status as EvidencePackageSummary['status'],
        outcome: tk.business_outcome,
      })
    }
    collected.sort((a, b) => a.packageId - b.packageId)
    return collected
  }, [taskCtx.history])

  const selectedPkgId = taskCtx.picked ? taskCtx.picked.packageId : null
  const pickedTaskId = taskCtx.picked ? taskCtx.picked.taskId : 0
  const explicitNoResult = !taskCtx.loading && taskCtx.explicitBlocked

  // 选中证据包的结果数据
  const [metrics, setMetrics] = useState<Record<string, MetricValue> | null>(null)
  const [solverSummary, setSolverSummary] = useState<SolverSummary | null>(null)
  const [finEval, setFinEval] = useState<FinancialEvaluationBlock | null>(null)
  const [finAbsence, setFinAbsence] = useState<FinancialAbsence>(null)
  const [evaluatorResults, setEvaluatorResults] = useState<EvaluatorResultEntry[]>([])
  const [evaluationReports, setEvaluationReports] = useState<EvaluationReportBlock[]>([])
  const [retryingEvaluator, setRetryingEvaluator] = useState<string | null>(null)
  const [evalRetryOk, setEvalRetryOk] = useState<string | null>(null)
  const [evalRetryError, setEvalRetryError] = useState<string | null>(null)
  const [noEvidence, setNoEvidence] = useState(false)
  const [hourly, setHourly] = useState<{
    flows: Record<string, number[]>
    series: HourlySeriesMeta[]
    start: number
    end: number
    totalRows: number
  } | null>(null)
  const [hourlyJump, setHourlyJump] = useState('0')
  const [hourlyWindowDays, setHourlyWindowDays] = useState<HourlyWindowDays>(DEFAULT_HOURLY_WINDOW_DAYS)
  const [hourlyAbsent, setHourlyAbsent] = useState(false)
  const [hourlyError, setHourlyError] = useState<string | null>(null)
  const [hourlyLoading, setHourlyLoading] = useState(false)
  const [hourlyRefs, setHourlyRefs] = useState<HourlyRefGroup[] | null | undefined>(undefined)
  const [resultReadyPkgId, setResultReadyPkgId] = useState<number | null>(null)
  const [resultError, setResultError] = useState<string | null>(null)

  const resultErrorTaskRef = useRef<number | null>(null)
  const clearResultErrorFor = useCallback((incomingTaskId: number | null): void => {
    if (resultErrorTaskRef.current !== null && resultErrorTaskRef.current === incomingTaskId) return
    resultErrorTaskRef.current = null
    setResultError(null)
  }, [])

  const [planSolution, setPlanSolution] = useState<PlanningSolution | null>(null)
  const [solutionExtensions, setSolutionExtensions] = useState<Record<string, unknown> | null>(null)
  const [sourcePlanningVars, setSourcePlanningVars] = useState<Record<string, SourcePlanningVariable> | null>(null)
  const [solutionConstructionUnits, setSolutionConstructionUnits] = useState<SolutionConstructionUnit[] | null>(null)
  const [snapRefs, setSnapRefs] = useState<SnapshotRefs | null>(null)
  const [snapSources, setSnapSources] = useState<{
    projectVersion: string
    datasets: string[]
    error: string | null
  } | null>(null)

  // 方案应用
  const [schemeOpen, setSchemeOpen] = useState(false)
  const [schemeBusy, setSchemeBusy] = useState(false)
  const [schemeError, setSchemeError] = useState<string | null>(null)
  const [schemeOk, setSchemeOk] = useState<string | null>(null)
  const [schemeRefreshError, setSchemeRefreshError] = useState<string | null>(null)
  const [lockBuildAndBounds, setLockBuildAndBounds] = useState(false)
  const [evaluatorCatalog, setEvaluatorCatalog] = useState<StageCatalogEntryDto[]>([])
  const [evaluatorCatalogError, setEvaluatorCatalogError] = useState<string | null>(null)
  const schemeFlight = useRef(0)

  useEffect(() => {
    let cancelled = false
    getStageCatalog()
      .then((cat) => {
        if (!cancelled) {
          setEvaluatorCatalog(cat.evaluators ?? [])
          setEvaluatorCatalogError(null)
        }
      })
      .catch((err) => {
        if (!cancelled) {
          setEvaluatorCatalog([])
          setEvaluatorCatalogError(translateError(err as ApiError))
        }
      })
    return () => {
      cancelled = true
    }
  }, [])

  const postSolveTaskOptions = useMemo(
    () =>
      taskCtx.history
        .filter((tk) => typeof tk.id === 'number')
        .map((tk) => ({
          id: tk.id as number,
          label: `#${tk.id} · ${tk.status}${tk.latest_package_id ? ` (pkg #${tk.latest_package_id})` : ''}`,
        })),
    [taskCtx.history],
  )

  const postSolveEvaluatorOptions = useMemo(
    () =>
      evaluatorCatalog.map((ev) => ({
        ref: ev.ref,
        label: `${(locale === 'zh' ? ev.name?.zh_cn : ev.name?.en_us) || ev.name?.zh_cn || ev.name?.en_us || ev.ref} (${ev.ref})`,
      })),
    [evaluatorCatalog, locale],
  )

  const selectedPkgRef = useRef<number | null>(null)
  selectedPkgRef.current = selectedPkgId
  const hourlySeq = useRef(0)
  const hourlyAbort = useRef<AbortController | null>(null)

  // 导出
  const [exportLang, setExportLang] = useState<Locale>(locale)
  useEffect(() => {
    setExportLang(locale)
  }, [locale])
  const [exportBusy, setExportBusy] = useState(false)
  const [exportError, setExportError] = useState<string | null>(null)
  const [exportOk, setExportOk] = useState(false)

  // 结果选择（采纳 / 设为参考）
  const [selectBusy, setSelectBusy] = useState<'adopt' | 'reference' | null>(null)
  const [selectNotice, setSelectNotice] = useState<string | null>(null)
  const [selectError, setSelectError] = useState<string | null>(null)

  const handleSelectResult = useCallback(
    async (selectionType: 'adopt' | 'reference') => {
      if (!pickedTaskId || selectBusy) return
      setSelectBusy(selectionType)
      setSelectNotice(null)
      setSelectError(null)
      try {
        await selectTaskResult(projectId, pickedTaskId, {
          solution_id: 0,
          selection_type: selectionType,
        })
        setSelectNotice(
          selectionType === 'adopt'
            ? (locale === 'en' ? 'Result adopted and recorded in audit log.' : '已采纳当前结果并写入审计记录。')
            : (locale === 'en' ? 'Result marked as reference and recorded in audit log.' : '已设为参考结果并写入审计记录。'),
        )
      } catch (err) {
        setSelectError(translateError(err as ApiError))
      } finally {
        setSelectBusy(null)
      }
    },
    [locale, pickedTaskId, projectId, selectBusy],
  )

  // ?package= 直达初始化
  const linkAttemptRef = useRef<number | null>(null)
  useEffect(() => {
    if (initialPkgParam === null || linkDone || taskCtx.loading || taskCtx.error) return
    if (linkAttemptRef.current !== null) return
    const hit = taskCtx.history.find((tk) => tk.latest_package_id === initialPkgParam) ?? null
    if (hit === null) {
      setLinkTaskId(-1)
      return
    }
    const mappedId = hit.id as number
    setLinkTaskId(mappedId)
    linkAttemptRef.current = mappedId
    void selectTaskWithDraft(mappedId).then((res) => {
      if (res.error !== null) {
        resultErrorTaskRef.current = mappedId
        setResultError(res.error)
        return
      }
      resultErrorTaskRef.current = null
      setLinkDone(true)
      setSearchParams(
        (prev) => {
          const next = new URLSearchParams(prev)
          next.delete('package')
          return next
        },
        { replace: true },
      )
    })
  }, [initialPkgParam, linkDone, taskCtx.loading, taskCtx.error, taskCtx.history, selectTaskWithDraft, setSearchParams])

  // 加载选中证据包的结果与逐时曲线
  useEffect(() => {
    hourlyAbort.current?.abort()
    if (!selectedPkgId) {
      hourlySeq.current += 1
      setMetrics(null)
      setFinEval(null)
      setFinAbsence(null)
      setEvaluatorResults([])
      setEvaluationReports([])
      setRetryingEvaluator(null)
      setEvalRetryOk(null)
      setEvalRetryError(null)
      setNoEvidence(false)
      setHourly(null)
      setHourlyAbsent(false)
      setHourlyError(null)
      setHourlyLoading(false)
      setHourlyRefs(undefined)
      setResultReadyPkgId(null)
      clearResultErrorFor(null)
      setPlanSolution(null)
      setSolutionExtensions(null)
      setSourcePlanningVars(null)
      setSolutionConstructionUnits(null)
      setSolverSummary(null)
      setSnapRefs(null)
      setSnapSources(null)
      return
    }
    setMetrics(null)
    setFinEval(null)
    setFinAbsence(null)
    setEvaluatorResults([])
    setEvaluationReports([])
    setRetryingEvaluator(null)
    setEvalRetryOk(null)
    setEvalRetryError(null)
    setNoEvidence(false)
    setHourly(null)
    setHourlyAbsent(false)
    setHourlyError(null)
    setHourlyLoading(false)
    setHourlyRefs(undefined)
    setResultReadyPkgId(null)
    clearResultErrorFor(pickedTaskId === 0 ? null : pickedTaskId)
    setPlanSolution(null)
    setSolutionExtensions(null)
    setSourcePlanningVars(null)
    setSolutionConstructionUnits(null)
    setSolverSummary(null)
    setSnapRefs(null)
    setSnapSources(null)
    setSchemeOpen(false)
    setSchemeError(null)
    setSchemeOk(null)
    setSchemeRefreshError(null)
    hourlySeq.current += 1
    let cancelled = false
    const controller = new AbortController()
    const load = async () => {
      const taskId = pickedTaskId
      try {
        const {
          result: res,
          solutionExtensions: ext,
          sourcePlanningVariables: srcVars,
          solutionConstructionUnits: solUnits,
        } = await getResultWithExtensions(projectId, taskId, controller.signal)
        if (cancelled) return
        setMetrics(res.metrics)
        setFinEval(res.financial)
        setFinAbsence(res.financialAbsence)
        setEvaluatorResults(res.evaluatorResults)
        setEvaluationReports(res.evaluationReports)
        setNoEvidence(res.evidence_status === 'no_evidence')
        setPlanSolution(res.planningSolution)
        setSolutionExtensions(ext)
        setSourcePlanningVars(srcVars)
        setSolutionConstructionUnits(solUnits)
        setSolverSummary(res.solverSummary)
        setSnapRefs(res.snapshotRefs)
        setHourlyRefs(res.hourlyRefs)
        setResultReadyPkgId(selectedPkgId)
        clearResultErrorFor(taskId)
      } catch (err) {
        if (!cancelled) {
          setMetrics(null)
          setFinEval(null)
          setFinAbsence(null)
          setEvaluatorResults([])
          setEvaluationReports([])
          setPlanSolution(null)
          setSolutionExtensions(null)
          setSourcePlanningVars(null)
          setSolutionConstructionUnits(null)
          setSolverSummary(null)
          setSnapRefs(null)
          setHourlyRefs(undefined)
          setResultReadyPkgId(null)
          setSchemeOpen(false)
          setSchemeError(null)
          setSchemeOk(null)
          setSchemeRefreshError(null)
          resultErrorTaskRef.current = taskId
          setResultError(translateError(err as ApiError))
        }
      }
    }
    void load()
    return () => {
      cancelled = true
      controller.abort()
      hourlyAbort.current?.abort()
      hourlySeq.current += 1
    }
  }, [selectedPkgId])

  const retryHourly = useCallback(
    async (start = hourly?.start ?? 0, windowDaysOverride?: HourlyWindowDays) => {
      hourlyAbort.current?.abort()
      const controller = new AbortController()
      hourlyAbort.current = controller
      const taskId = pickedTaskId
      const mySeq = hourlySeq.current + 1
      hourlySeq.current = mySeq
      const limit = windowDaysToSteps(windowDaysOverride ?? hourlyWindowDays, baselineResolution)
      setHourlyError(null)
      setHourlyLoading(true)
      try {
        const hr = await readHourly(
          projectId,
          taskId,
          { start, limit },
          controller.signal,
          hourlyRefs,
        )
        if (hourlySeq.current !== mySeq) return
        if (hr.absent) {
          setHourly(null)
          setHourlyAbsent(true)
        } else {
          setHourly(hr)
          setHourlyJump(String(hr.start))
          setHourlyAbsent(false)
        }
      } catch (err) {
        if (hourlySeq.current !== mySeq) return
        setHourlyError(translateError(err as ApiError))
      } finally {
        if (hourlySeq.current === mySeq) setHourlyLoading(false)
      }
    },
    [pickedTaskId, projectId, selectedPkgId, hourly?.start, hourlyRefs, hourlyWindowDays, baselineResolution],
  )

  const handleHourlyWindowDaysChange = useCallback(
    (days: HourlyWindowDays) => {
      setHourlyWindowDays(days)
      void retryHourly(hourly?.start ?? 0, days)
    },
    [hourly?.start, retryHourly],
  )

  const needsHourly = activeTab === 'engineering' || activeDetail === 'hourly'
  useEffect(() => {
    if (
      !needsHourly ||
      !selectedPkgId ||
      resultReadyPkgId !== selectedPkgId ||
      hourly !== null ||
      hourlyAbsent ||
      hourlyError !== null ||
      hourlyLoading
    ) {
      return
    }
    void retryHourly(0)
  }, [
    needsHourly,
    selectedPkgId,
    resultReadyPkgId,
    hourly,
    hourlyAbsent,
    hourlyError,
    hourlyLoading,
    retryHourly,
  ])

  useEffect(() => {
    if (!snapRefs) {
      setSnapSources(null)
      return
    }
    let cancelled = false
    const load = async () => {
      try {
        const versions = await listVersions(projectId)
        const hit = versions.find((v) => v.id === snapRefs.project_version_id)
        const page = await listDatasets({ project_id: projectId })
        const matched = new Set<number>()
        const shown: string[] = []
        for (const ds of page.items) {
          const vs = await listDatasetVersions(projectId, ds.id)
          for (const v of vs) {
            if (snapRefs.dataset_version_ids.includes(v.id) && !matched.has(v.id)) {
              matched.add(v.id)
              shown.push(`${ds.name} v${v.version_no}`)
            }
          }
        }
        for (const id of snapRefs.dataset_version_ids) {
          if (!matched.has(id)) shown.push(`id:${id}`)
        }
        if (cancelled) return
        setSnapSources({
          projectVersion: hit ? `v${hit.version_no}` : `id:${snapRefs.project_version_id}`,
          datasets: shown,
          error: null,
        })
      } catch (err) {
        if (!cancelled) {
          setSnapSources({
            projectVersion: `id:${snapRefs.project_version_id}`,
            datasets: snapRefs.dataset_version_ids.map((id) => `id:${id}`),
            error: err instanceof Error ? err.message : String(err),
          })
        }
      }
    }
    void load()
    return () => {
      cancelled = true
    }
  }, [projectId, snapRefs])

  const selectedEntry = taskCtx.details.find((d) => d.id === (taskCtx.picked?.taskId ?? -1)) ?? null
  const outcome = selectedEntry?.business_outcome ?? null
  const snapshot = selectedEntry?.calc_snapshot ?? null
  const selectedPkgStatus =
    selectedEntry?.evidence.find((p) => p.package_id === selectedPkgId)?.status ?? null

  const openSchemeDialog = useCallback(() => {
    setSchemeError(null)
    setSchemeOk(null)
    setSchemeRefreshError(null)
    setLockBuildAndBounds(false)
    setSchemeOpen(true)
  }, [])

  const confirmScheme = useCallback(async () => {
    if (!planSolution || schemeBusy) return
    const pkgAtConfirm = selectedPkgId
    const flight = schemeFlight.current + 1
    schemeFlight.current = flight
    setSchemeError(null)
    setSchemeOk(null)
    setSchemeRefreshError(null)
    setSchemeBusy(true)
    try {
      const applied = await applyScheme(projectId, {
        task_id: pickedTaskId,
        solution_id: planSolution.solution_id,
        lock_build_and_bounds: lockBuildAndBounds,
      })
      const refreshed = await refreshDetailed()
      if (schemeFlight.current !== flight || selectedPkgRef.current !== pkgAtConfirm) return
      const errors = [refreshed.projectError, refreshed.versionsError].filter(
        (m): m is string => m !== null,
      )
      setSchemeOk(`v${applied.version.version_no} ${applied.version.name}`)
      setSchemeRefreshError(errors.length > 0 ? errors.join('\n') : null)
      setSchemeOpen(false)
    } catch (err) {
      if (schemeFlight.current !== flight || selectedPkgRef.current !== pkgAtConfirm) return
      setSchemeError(translateError(err as ApiError))
    } finally {
      if (schemeFlight.current === flight) setSchemeBusy(false)
    }
  }, [projectId, planSolution, schemeBusy, selectedPkgId, pickedTaskId, lockBuildAndBounds, refreshDetailed])

  const handleRetryEvaluator = useCallback(
    async (evaluatorRef: string) => {
      if (!pickedTaskId || retryingEvaluator !== null) return
      setEvalRetryOk(null)
      setEvalRetryError(null)
      setRetryingEvaluator(evaluatorRef)
      try {
        const res = await retryEvaluator(projectId, pickedTaskId, {
          evaluator: evaluatorRef,
        })
        setEvalRetryOk(res.hint ?? t('ies.result.evaluator_retry_ok', { evaluator: evaluatorRef }))
      } catch (err) {
        setEvalRetryError(translateError(err as ApiError))
      } finally {
        setRetryingEvaluator(null)
      }
    },
    [pickedTaskId, projectId, retryingEvaluator, t],
  )

  const exportExcel = useCallback(async () => {
    if (!selectedPkgId) return
    setExportError(null)
    setExportOk(false)
    setExportBusy(true)
    try {
      const input: ExcelExportInput = {
        project_id: projectId,
        task_id: pickedTaskId,
        evidence_package_id: selectedPkgId,
        lang: exportLang,
      }
      const { blob, filename } = await exportTaskReport(input)
      downloadBlob(blob, filename)
      setExportOk(true)
    } catch (err) {
      setExportError(translateError(err as ApiError))
    } finally {
      setExportBusy(false)
    }
  }, [projectId, selectedPkgId, pickedTaskId, exportLang])

  const hasFailedEvaluator = useMemo(
    () => evaluatorResults.some((ev) => ev.status === 'failed' || ev.status === 'timed_out'),
    [evaluatorResults],
  )

  const evaluatorTabs = useMemo(
    () => resolveEvaluatorTabs(evaluationReports, locale),
    [evaluationReports, locale],
  )

  const evaluatorTabByRef = useMemo(() => {
    const map = new Map<string, EvaluatorResultTab>()
    for (const entry of evaluatorTabs) {
      if (!map.has(entry.evaluator)) map.set(entry.evaluator, entry.id)
    }
    return map
  }, [evaluatorTabs])

  const evaluatorStatusByRef = useMemo(() => {
    const map = new Map<string, EvaluatorRunStatus>()
    for (const ev of evaluatorResults) {
      map.set(ev.evaluator, ev.status)
    }
    return map
  }, [evaluatorResults])

  const activeEvaluatorEntry = useMemo(
    () => (isEvaluatorTab(activeTab) ? evaluatorTabs.find((et) => et.id === activeTab) ?? null : null),
    [activeTab, evaluatorTabs],
  )

  const effectiveTab: ResultTab =
    isEvaluatorTab(activeTab) && activeEvaluatorEntry === null ? 'overview' : activeTab

  const tabItems: TabItem<ResultTab>[] = useMemo(
    () => [
      { id: 'overview', label: t(TAB_LABEL_KEYS.overview), alert: hasFailedEvaluator },
      { id: 'financial', label: t(TAB_LABEL_KEYS.financial) },
      { id: 'tax', label: t(TAB_LABEL_KEYS.tax) },
      { id: 'engineering', label: t(TAB_LABEL_KEYS.engineering) },
      ...evaluatorTabs.map((et) => {
        const status = evaluatorStatusByRef.get(et.evaluator)
        return {
          id: et.id,
          label: et.label,
          alert: status === 'failed' || status === 'timed_out',
        }
      }),
    ],
    [t, hasFailedEvaluator, evaluatorTabs, evaluatorStatusByRef],
  )

  const overviewCfChart = useMemo(() => (finEval ? buildCashflowChartData(finEval) : null), [finEval])
  const cfLabelMap: Record<string, string> = useMemo(
    () => ({
      net: t('ies.result.cf_net'),
      discounted: t('ies.result.cf_discounted'),
      cumulative: t('ies.result.cf_cumulative'),
      cumulative_discounted: t('ies.result.cf_cumulative_discounted'),
    }),
    [t],
  )

  if (loading) {
    return (
      <div className="ies-page-placeholder" role="status">
        <Spinner size="lg" />
      </div>
    )
  }

  const loadErrorBlock = loadError ? (
    <div className="ies-section">
      <Alert variant="error">{loadError}</Alert>
      <div style={{ marginTop: 'var(--ies-space-2)' }}>
        <Button onClick={() => taskCtx.retry()}>{t('ies.common.retry')}</Button>
      </div>
    </div>
  ) : null

  if (selectedEntry === null) {
    return (
      <div>
        {loadErrorBlock}
        {explicitNoResult && !loadError ? (
          <div className="ies-section">
            <Alert variant="warning">{t('ies.result.no_evidence')}</Alert>
          </div>
        ) : null}
        {loadError ? null : (
          <div className="ies-section">
            <HostEvidenceAndPostSolvePanel
              projectId={projectId}
              tasks={postSolveTaskOptions}
              evaluators={postSolveEvaluatorOptions}
              evaluatorsError={evaluatorCatalogError}
            />
          </div>
        )}
        {loadError ? null : (
          <div className="ies-section">
            <Card title={t('ies.result.summary')}>
              <EmptyState
                icon="info"
                title={t('ies.result.no_result_available')}
                description={t('ies.result.no_result_hint')}
                action={
                  <Link className="ies-btn ies-btn--primary ies-btn--md" to={`/projects/${projectId}/tasks`}>
                    {t('ies.nav.tasks')}
                  </Link>
                }
              />
            </Card>
          </div>
        )}
      </div>
    )
  }

  const evidenceBadgeVariant: BadgeVariant =
    selectedPkgStatus === 'complete' ? 'success' : selectedPkgStatus === 'partial' ? 'warning' : 'danger'

  const isNormalComplete =
    selectedEntry.status === 'completed'
    && outcome === 'normal_completion'
    && selectedPkgStatus === 'complete'

  return (
    <div className="ies-stack">
      <div className="ies-page-header" style={{ marginBottom: 0 }}>
        <div>
          <h2 className="ies-page-title">{t('ies.nav.results')}</h2>
        </div>
        <div className="ies-result-bar__actions">
          {options.length > 1 ? (
            <Select
              aria-label={t('ies.result.evidence_status')}
              value={selectedPkgId ?? ''}
              disabled={schemeBusy || draftLoadingTaskId !== null}
              onChange={(e) => {
                const pkgId = Number(e.target.value)
                const hit = options.find((x) => x.packageId === pkgId) ?? null
                setResultError(null)
                resultErrorTaskRef.current = null
                setLinkDone(true)
                void selectTaskWithDraft(hit ? hit.taskId : null).then((res) => {
                  if (res.error !== null) {
                    if (hit) resultErrorTaskRef.current = hit.taskId
                    setResultError(res.error)
                  }
                })
              }}
              className="ies-result-bar__select"
              style={{ maxWidth: 240 }}
            >
              {options.map((o) => (
                <option key={o.packageId} value={o.packageId}>
                  #{o.packageId} · {o.taskId} · {o.status}
                </option>
              ))}
            </Select>
          ) : null}
          <label className="ies-inline-field" htmlFor="export-lang">
            <span>{t('ies.result.export_lang')}</span>
            <Select
              id="export-lang"
              value={exportLang}
              onChange={(e) => setExportLang(e.target.value as Locale)}
              className="ies-result-bar__select"
            >
              <option value="zh">简体中文</option>
              <option value="en">English</option>
            </Select>
          </label>
          <Button
            size="sm"
            variant="primary"
            icon="download"
            loading={exportBusy}
            disabled={!selectedPkgId}
            onClick={() => void exportExcel()}
          >
            {t('ies.result.export_excel_btn')}
          </Button>
          {isNormalComplete ? (
            <>
              <Button
                size="sm"
                variant="secondary"
                data-testid="result-select-adopt"
                loading={selectBusy === 'adopt'}
                disabled={selectBusy !== null}
                onClick={() => void handleSelectResult('adopt')}
              >
                {locale === 'en' ? 'Adopt' : '采纳'}
              </Button>
              <Button
                size="sm"
                variant="secondary"
                data-testid="result-select-reference"
                loading={selectBusy === 'reference'}
                disabled={selectBusy !== null}
                onClick={() => void handleSelectResult('reference')}
              >
                {locale === 'en' ? 'Set as reference' : '设为参考'}
              </Button>
            </>
          ) : null}
          <Link
            className="ies-btn ies-btn--secondary ies-btn--sm"
            to={`/projects/${projectId}/export`}
          >
            {t('ies.result.open_export_center')}
          </Link>
        </div>
      </div>

      {selectNotice ? <Alert variant="success">{selectNotice}</Alert> : null}
      {selectError ? <Alert variant="error">{selectError}</Alert> : null}
      {loadErrorBlock}

      {/* 持久化结果紧凑摘要栏 */}
      <section className="ies-result-bar" aria-label={t('ies.result.summary')}>
        <dl className="ies-result-bar__meta">
          <div className="ies-result-bar__pair">
            <dt>{t('ies.common.id')}</dt>
            <dd className="ies-mono">
              {t('ies.result.task_package_ref', {
                task_id: selectedEntry.id,
                package_id: selectedPkgId ?? '—',
              })}
            </dd>
          </div>
          <div className="ies-result-bar__pair">
            <dt>{t('ies.result.project_version')}</dt>
            <dd className="ies-mono">{snapSources ? snapSources.projectVersion : '—'}</dd>
          </div>
          <div className="ies-result-bar__pair">
            <dt>{t('ies.result.data_versions')}</dt>
            <dd>{snapSources && snapSources.datasets.length > 0 ? snapSources.datasets.join(locale === 'zh' ? '、' : ', ') : '—'}</dd>
          </div>
          <div className="ies-result-bar__pair">
            <dt>{t('ies.result.calc_config')}</dt>
            <dd className="ies-mono">
              {snapshot ? `#${snapshot.id}` : '—'}
              {snapshot?.random_seed !== null && snapshot?.random_seed !== undefined
                ? ` · seed ${snapshot.random_seed}`
                : ''}
            </dd>
          </div>
          {snapSources?.error ? (
            <div className="ies-result-bar__pair">
              <dt>{t('ies.result.source_error')}</dt>
              <dd>{snapSources.error}</dd>
            </div>
          ) : null}
        </dl>
        <div className="ies-form-row">
          <TaskStatusBadge status={selectedEntry.status} />
          {!isNormalComplete ? (
            <>
              <TaskOutcomeBadge outcome={outcome} />
              <Badge
                variant={evidenceBadgeVariant}
                icon={evidenceBadgeVariant === 'success' ? 'check' : 'warning'}
                label={t(`ies.result.evidence_status_${selectedPkgStatus ?? 'invalid'}`)}
              />
            </>
          ) : null}
        </div>
      </section>

      {exportError ? (
        <Alert variant="error" closable onClose={() => setExportError(null)}>
          {exportError}
        </Alert>
      ) : null}
      {exportOk ? (
        <Alert variant="success" closable onClose={() => setExportOk(false)}>
          {t('ies.result.export_ok')}
        </Alert>
      ) : null}

      {resultError ? (
        <div className="ies-section">
          <Alert variant="error">{resultError}</Alert>
        </div>
      ) : null}

      {noEvidence || explicitNoResult ? (
        <div className="ies-section">
          <Alert variant="warning">{t('ies.result.no_evidence')}</Alert>
        </div>
      ) : null}

      {schemeOk ? (
        <div className="ies-section">
          <Alert variant="success" closable onClose={() => setSchemeOk(null)}>
            {t('ies.result.apply_scheme_ok', { version: schemeOk })}
          </Alert>
        </div>
      ) : null}
      {schemeRefreshError ? (
        <div className="ies-section">
          <Alert variant="error">{t('ies.result.apply_scheme_refresh_failed', { reason: schemeRefreshError })}</Alert>
        </div>
      ) : null}

      {/* 二级明细页 vs 一级 Tab 视图 */}
      {activeDetail !== null ? (
        <ResultDetailView
          detail={activeDetail}
          parentTab={DETAIL_PARENT_TAB[activeDetail]}
          parentTabLabel={t(TAB_LABEL_KEYS[DETAIL_PARENT_TAB[activeDetail]])}
          fin={finEval}
          hourly={hourly}
          hourlyLoading={hourlyLoading}
          hourlyJump={hourlyJump}
          windowDays={hourlyWindowDays}
          resolution={baselineResolution}
          startYear={baselineStartYear}
          onHourlyJumpChange={setHourlyJump}
          onWindowDaysChange={handleHourlyWindowDaysChange}
          onRetryHourly={(start) => void retryHourly(start)}
          onBack={handleBackFromDetail}
        />
      ) : (
        <>
          <Tabs
            items={tabItems}
            activeId={effectiveTab}
            onChange={handleTabChange}
            ariaLabel={t('ies.result.tabs_label')}
            idPrefix="results"
          />

          <div
            role="tabpanel"
            id={`results-panel-${effectiveTab}`}
            aria-labelledby={`results-tab-${effectiveTab}`}
          >
            {effectiveTab === 'overview' ? (
              <>
                {finEval ? (
                  <Card
                    title={t('ies.result.fin_sealed_title')}
                    actions={
                      <div className="ies-form-row">
                        <Button variant="secondary" size="sm" onClick={() => handleTabChange('financial')}>
                          {t('ies.result.open_financial_tab')}
                        </Button>
                        <Button variant="secondary" size="sm" onClick={() => handleTabChange('tax')}>
                          {t('ies.result.open_tax_tab')}
                        </Button>
                      </div>
                    }
                    className="ies-section"
                  >
                    <SealedFinancialCore fin={finEval} compact />
                    {overviewCfChart && overviewCfChart.categories.length > 0 ? (
                      <div className="ies-subblock">
                        <h3 className="ies-section-subtitle">
                          {t('ies.result.fin_overview_chart_title')}
                        </h3>
                        <ComboChart
                          categories={overviewCfChart.categories}
                          bars={overviewCfChart.bars.map((b) => ({ ...b, label: cfLabelMap[b.key] ?? b.label }))}
                          lines={overviewCfChart.lines.map((l) => ({ ...l, label: cfLabelMap[l.key] ?? l.label }))}
                          ariaLabel={t('ies.result.fin_overview_chart_title')}
                          yLabel={finEval.currency}
                          unit={finEval.currency}
                          height={200}
                          hoverHint={t('ies.result.chart_hover_hint')}
                        />
                      </div>
                    ) : null}
                  </Card>
                ) : finAbsence ? (
                  <FinancialAbsenceAlert finAbsence={finAbsence} outcome={outcome} />
                ) : null}

                {solverSummary ? (
                  <details className="ies-solver-strip ies-section">
                    <summary className="ies-solver-strip__summary">
                      <div className="ies-solver-strip__lead">
                        <Badge
                          variant={solverSummary.math_status === 'solved' ? 'success' : 'warning'}
                          icon={solverSummary.math_status === 'solved' ? 'check' : 'warning'}
                          label={t(`ies.result.termination_${solverSummary.termination_reason}`)}
                        />
                        <div className="ies-solver-strip__metrics">
                          <span>
                            {t('ies.result.solver_objective')}:{' '}
                            <strong>
                              {solverSummary.objective_value === null ? '—' : formatNumber(solverSummary.objective_value, { digits: 2 })}{' '}
                              {solverSummary.objective_unit}
                            </strong>
                          </span>
                          <span>
                            {t('ies.result.solver_bound')}:{' '}
                            <strong>
                              {solverSummary.best_bound === null ? '—' : formatNumber(solverSummary.best_bound, { digits: 2 })}{' '}
                              {solverSummary.objective_unit}
                            </strong>
                          </span>
                          <span>
                            {t('ies.result.solver_gap')}:{' '}
                            <strong>
                              {solverSummary.relative_gap === null ? '—' : formatPercent(solverSummary.relative_gap)}
                            </strong>
                          </span>
                        </div>
                      </div>
                      <span className="ies-solver-strip__toggle">{t('ies.result.solver_details_toggle')}</span>
                    </summary>
                    <div className="ies-solver-strip__body">
                      <Alert variant={solverSummary.math_status === 'solved' ? 'success' : 'warning'}>
                        {t(`ies.result.math_${solverSummary.math_status}`)}
                      </Alert>
                      <p className="ies-text-note" style={{ marginTop: 'var(--ies-space-2)' }}>
                        {t('ies.result.solver_vs_econ_note')}
                      </p>
                      <dl className="ies-kv" style={{ marginTop: 'var(--ies-space-3)' }}>
                        <dt>{t('ies.result.solver_termination')}</dt>
                        <dd>{t(`ies.result.termination_${solverSummary.termination_reason}`)}</dd>
                        <dt>{t('ies.result.solver_objective')}</dt>
                        <dd>
                          {solverSummary.objective_value === null ? '—' : formatNumber(solverSummary.objective_value, { digits: 2 })}{' '}
                          {solverSummary.objective_unit}
                        </dd>
                        <dt>{t('ies.result.solver_bound')}</dt>
                        <dd>
                          {solverSummary.best_bound === null ? '—' : formatNumber(solverSummary.best_bound, { digits: 2 })}{' '}
                          {solverSummary.objective_unit}
                        </dd>
                        <dt>{t('ies.result.solver_gap')}</dt>
                        <dd>{solverSummary.relative_gap === null ? '—' : formatPercent(solverSummary.relative_gap)}</dd>
                      </dl>
                    </div>
                  </details>
                ) : null}

                {evaluatorResults.length > 0 ? (
                  <Card title={t('ies.result.evaluators_title')} className="ies-section">
                    {evalRetryOk ? (
                      <div style={{ marginBottom: 'var(--ies-space-3)' }}>
                        <Alert variant="success" closable onClose={() => setEvalRetryOk(null)}>
                          {evalRetryOk}
                        </Alert>
                      </div>
                    ) : null}
                    {evalRetryError ? (
                      <div style={{ marginBottom: 'var(--ies-space-3)' }}>
                        <Alert variant="error" closable onClose={() => setEvalRetryError(null)}>
                          {evalRetryError}
                        </Alert>
                      </div>
                    ) : null}
                    <ul className="ies-eval-list">
                      {evaluatorResults.map((ev) => {
                        const meta = EVAL_STATUS_META[ev.status]
                        const canRetry =
                          ev.status === 'failed' || ev.status === 'timed_out' || ev.status === 'cancelled'
                        return (
                          <li key={ev.evaluator} className="ies-eval-item">
                            <div className="ies-diag__head">
                              <strong>{ev.evaluator}</strong>
                              <Badge
                                variant={meta.variant}
                                icon={meta.icon}
                                label={t(`ies.result.evaluator_status_${ev.status}`)}
                              />
                              {ev.contract ? (
                                <span className="ies-text-note">
                                  {t('ies.result.evaluator_contract')}: {ev.contract}
                                </span>
                              ) : null}
                              {ev.finished_at ? (
                                <time className="ies-diag__time">
                                  {t('ies.result.evaluator_finished_at')}: {formatDateTime(ev.finished_at)}
                                </time>
                              ) : null}
                            </div>
                            {ev.error ? (
                              <div style={{ marginTop: 'var(--ies-space-2)' }}>
                                <Alert variant={canRetry ? 'error' : 'warning'}>
                                  <div>
                                    <strong>
                                      {typeof ev.error.code === 'string'
                                        ? ev.error.code
                                        : JSON.stringify(ev.error.code ?? '')}
                                    </strong>
                                    :{' '}
                                    {typeof ev.error.message === 'string'
                                      ? ev.error.message
                                      : JSON.stringify(ev.error.message ?? '')}
                                  </div>
                                  {(() => {
                                    const detailText = formatEvaluatorDetail(ev.error.detail)
                                    return detailText ? (
                                      <div className="ies-text-note" style={{ marginTop: 'var(--ies-space-1)' }}>
                                        {detailText}
                                      </div>
                                    ) : null
                                  })()}
                                </Alert>
                              </div>
                            ) : null}
                            {canRetry || evaluatorTabByRef.has(ev.evaluator) ? (
                              <div className="ies-form-row" style={{ marginTop: 'var(--ies-space-2)' }}>
                                {evaluatorTabByRef.has(ev.evaluator) ? (
                                  <Button
                                    size="sm"
                                    variant="secondary"
                                    onClick={() => handleTabChange(evaluatorTabByRef.get(ev.evaluator)!)}
                                  >
                                    {t('ies.result.open_evaluator_report')}
                                  </Button>
                                ) : null}
                                {canRetry ? (
                                  <Button
                                    size="sm"
                                    variant="secondary"
                                    loading={retryingEvaluator === ev.evaluator}
                                    disabled={retryingEvaluator !== null}
                                    onClick={() => void handleRetryEvaluator(ev.evaluator)}
                                  >
                                    {t('ies.result.evaluator_retry_btn')}
                                  </Button>
                                ) : null}
                              </div>
                            ) : null}
                          </li>
                        )
                      })}
                    </ul>
                  </Card>
                ) : null}

                {!resultError && finEval && Array.isArray(finEval.construction_units) ? (
                  <Card title={t('ies.result.fin_construction_units')} className="ies-section">
                    {finEval.construction_units.length === 0 ? (
                      <p className="ies-text-secondary">{t('ies.result.fin_construction_none')}</p>
                    ) : (
                      <div className="ies-table-wrap">
                        <table className="ies-metric-table" aria-label={t('ies.result.fin_construction_units')}>
                          <thead>
                            <tr>
                              <th>{t('ies.result.fin_construction_unit')}</th>
                              <th>{t('ies.result.fin_construction_instance')}</th>
                              <th>{t('ies.result.fin_construction_mode')}</th>
                              <th>{t('ies.result.fin_construction_built')}</th>
                              <th>{t('ies.result.fin_construction_scales')}</th>
                            </tr>
                          </thead>
                          <tbody>
                            {finEval.construction_units
                              .filter(
                                (unit): unit is NonNullable<typeof unit> =>
                                  unit !== null && typeof unit === 'object' && !Array.isArray(unit),
                              )
                              .map((unit, unitIdx) => (
                              <tr key={unit.unit_id ?? unitIdx}>
                                <td>{unit.unit_id ?? '—'}</td>
                                <td>{unit.instance_id ?? '—'}</td>
                                <td>
                                  {unit.mode === 'mandatory' || unit.mode === 'optional' || unit.mode === 'excluded'
                                    ? t(`ies.result.fin_construction_${unit.mode}`)
                                    : (unit.mode ?? '—')}
                                </td>
                                <td>{t(unit.built ? 'ies.result.fin_construction_yes' : 'ies.result.fin_construction_no')}</td>
                                <td>
                                  {(Array.isArray(unit.scales) ? unit.scales : [])
                                    .filter(
                                      (scale): scale is NonNullable<typeof scale> =>
                                        scale !== null && typeof scale === 'object' && !Array.isArray(scale),
                                    )
                                    .map((scale, scaleIdx) => (
                                    <div key={scale.planning_variable_id ?? scaleIdx}>
                                      {scale.planning_variable_id ?? '—'}: {scale.value ?? '—'} {scale.unit ?? ''}
                                    </div>
                                  ))}
                                </td>
                              </tr>
                            ))}
                          </tbody>
                        </table>
                      </div>
                    )}
                  </Card>
                ) : null}

                {!resultError ? (
                  (() => {
                    type SharedConstraintRow = {
                      key: string
                      constraintId: string
                      scopeLabel: string
                      lhs: number | null
                      sense: string
                      rhs: number | null
                      slack: number | null
                      unit: string
                      binding: boolean
                    }
                    const rows: SharedConstraintRow[] = []
                    const senseSym = (s: unknown): string => {
                      if (s === 'le' || s === '<=') return '≤'
                      if (s === 'ge' || s === '>=') return '≥'
                      if (s === 'eq' || s === '==' || s === '=') return '='
                      return typeof s === 'string' ? s : '—'
                    }
                    const numOrNull = (v: unknown): number | null =>
                      typeof v === 'number' && Number.isFinite(v) ? v : null

                    const scalarExt = solutionExtensions?.['ies.scalar_constraints']
                    if (scalarExt && typeof scalarExt === 'object') {
                      const rawScalar = (scalarExt as Record<string, unknown>).constraints ?? scalarExt
                      const scalarEntries: unknown[] = Array.isArray(rawScalar)
                        ? rawScalar
                        : rawScalar && typeof rawScalar === 'object'
                          ? Object.values(rawScalar as Record<string, unknown>)
                          : []
                      scalarEntries.forEach((raw, idx) => {
                        if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return
                        const item = raw as Record<string, unknown>
                        const cid = typeof item.constraint_id === 'string' ? item.constraint_id : `scalar_${idx}`
                        rows.push({
                          key: `scalar:${cid}:${idx}`,
                          constraintId: cid,
                          scopeLabel: t('ies.result.shared_constraints_scope_scalar'),
                          lhs: numOrNull(item.lhs_value),
                          sense: senseSym(item.comparator ?? item.sense),
                          rhs: numOrNull(item.rhs_value),
                          slack: numOrNull(item.slack),
                          unit: typeof item.unit === 'string' ? item.unit : '',
                          binding: item.binding === true,
                        })
                      })
                    }

                    const periodExt = solutionExtensions?.['ies.period_constraints']
                    if (periodExt && typeof periodExt === 'object') {
                      const rawConstraints = (periodExt as Record<string, unknown>).constraints
                      const constraintEntries: unknown[] = Array.isArray(rawConstraints)
                        ? rawConstraints
                        : rawConstraints && typeof rawConstraints === 'object'
                          ? Object.values(rawConstraints as Record<string, unknown>)
                          : []
                      constraintEntries.forEach((raw, cIdx) => {
                        if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return
                        const c = raw as Record<string, unknown>
                        const cid = typeof c.constraint_id === 'string' ? c.constraint_id : `period_${cIdx}`
                        const scope = typeof c.scope === 'string' ? c.scope : ''
                        const sense = senseSym(c.sense ?? c.comparator)
                        const unit = typeof c.unit === 'string' ? c.unit : ''
                        const periods = Array.isArray(c.periods) ? c.periods : []
                        periods.forEach((pRaw, pIdx) => {
                          if (!pRaw || typeof pRaw !== 'object' || Array.isArray(pRaw)) return
                          const p = pRaw as Record<string, unknown>
                          const periodNo = p.period
                          const stepRange =
                            typeof p.start_step === 'number' && typeof p.end_step === 'number'
                              ? ` [${p.start_step}..${p.end_step}]`
                              : ''
                          const scopeLabel = `${scope}${periodNo !== null && periodNo !== undefined ? ` #${periodNo}` : ''}${stepRange}`
                          rows.push({
                            key: `period:${cid}:${periodNo ?? pIdx}`,
                            constraintId: cid,
                            scopeLabel,
                            lhs: numOrNull(p.lhs_value),
                            sense,
                            rhs: numOrNull(p.rhs_value),
                            slack: numOrNull(p.slack),
                            unit,
                            binding: p.binding === true,
                          })
                        })
                      })
                    }

                    if (rows.length === 0) return null
                    return (
                      <Card title={t('ies.result.shared_constraints_title')} className="ies-section">
                        <div className="ies-table-wrap" data-testid="shared-constraints-table">
                          <Table>
                            <THead>
                              <TR>
                                <TH>{t('ies.result.shared_constraints_id')}</TH>
                                <TH>{t('ies.result.shared_constraints_scope')}</TH>
                                <TH style={{ textAlign: 'right' }}>{t('ies.result.shared_constraints_lhs')}</TH>
                                <TH>{t('ies.result.shared_constraints_sense')}</TH>
                                <TH style={{ textAlign: 'right' }}>{t('ies.result.shared_constraints_rhs')}</TH>
                                <TH style={{ textAlign: 'right' }}>{t('ies.result.shared_constraints_slack')}</TH>
                                <TH>{t('ies.result.shared_constraints_status')}</TH>
                              </TR>
                            </THead>
                            <TBody>
                              {rows.map((row) => (
                                <TR key={row.key}>
                                  <TD className="ies-mono">{row.constraintId}</TD>
                                  <TD className="ies-mono">{row.scopeLabel}</TD>
                                  <TD className="ies-num">
                                    {row.lhs !== null ? `${formatNumber(row.lhs, { digits: 4 })} ${row.unit}`.trim() : '—'}
                                  </TD>
                                  <TD className="ies-mono">{row.sense}</TD>
                                  <TD className="ies-num">
                                    {row.rhs !== null ? `${formatNumber(row.rhs, { digits: 4 })} ${row.unit}`.trim() : '—'}
                                  </TD>
                                  <TD className="ies-num">
                                    {row.slack !== null ? `${formatNumber(row.slack, { digits: 4 })} ${row.unit}`.trim() : '—'}
                                  </TD>
                                  <TD>
                                    {row.binding ? (
                                      <Badge size="sm" variant="warning" label={t('ies.result.shared_constraints_binding')} />
                                    ) : (
                                      <Badge size="sm" variant="neutral" label={t('ies.result.shared_constraints_slack_ok')} />
                                    )}
                                  </TD>
                                </TR>
                              ))}
                            </TBody>
                          </Table>
                        </div>
                      </Card>
                    )
                  })()
                ) : null}

                {!resultError ? (
                  <Card
                    title={t('ies.result.plan_solution_title')}
                    className="ies-section"
                    actions={
                      planSolution && planSolution.params.length > 0 ? (
                        <Button variant="secondary" size="sm" onClick={() => void openSchemeDialog()}>
                          {t('ies.result.apply_scheme_btn')}
                        </Button>
                      ) : undefined
                    }
                  >
                    {planSolution ? (
                      <>
                        <Table>
                          <THead>
                            <TR>
                              <TH>{t('ies.result.plan_solution_variable')}</TH>
                              <TH>{t('ies.result.plan_solution_device')}</TH>
                              <TH>{t('ies.result.plan_solution_parameter')}</TH>
                              <TH style={{ textAlign: 'right' }}>{t('ies.result.plan_solution_value')}</TH>
                              <TH>{t('ies.result.plan_bound_type')}</TH>
                              <TH>{t('ies.result.plan_solve_status')}</TH>
                            </TR>
                          </THead>
                          <TBody>
                            {planSolution.params.map((p) => {
                              const varCfg = sourcePlanningVars?.[p.variable]
                              const rawLo = varCfg?.lower_bound
                              const rawHi = varCfg?.upper_bound
                              const lo = rawLo !== null && rawLo !== undefined && rawLo !== '' ? Number(rawLo) : null
                              const hi = rawHi !== null && rawHi !== undefined && rawHi !== '' ? Number(rawHi) : null
                              const unitMatch = (Array.isArray(solutionConstructionUnits) ? solutionConstructionUnits : []).find(
                                (u) => Array.isArray(u?.scales) && u.scales.some((s) => s?.planning_variable_id === p.variable),
                              )
                              const isOptionalUnit = unitMatch?.mode === 'optional'
                              const tol = 1e-6 * Math.max(1, Math.abs(p.value))
                              let boundKey = 'ies.result.plan_bound_unbounded'
                              if (isOptionalUnit) {
                                boundKey = 'ies.result.plan_bound_optional'
                              } else if (lo !== null && hi !== null && Math.abs(hi - lo) <= tol) {
                                boundKey = 'ies.result.plan_bound_fixed'
                              } else if (lo !== null && hi !== null) {
                                boundKey = 'ies.result.plan_bound_two_sided'
                              } else if (lo !== null) {
                                boundKey = 'ies.result.plan_bound_lower_only'
                              } else if (hi !== null) {
                                boundKey = 'ies.result.plan_bound_upper_only'
                              }
                              let statusKey = 'ies.result.plan_status_interior'
                              let statusVariant: BadgeVariant = 'neutral'
                              if (unitMatch && !unitMatch.built) {
                                statusKey = 'ies.result.plan_status_unbuilt'
                                statusVariant = 'neutral'
                              } else if (lo !== null && hi !== null && Math.abs(hi - lo) <= tol) {
                                statusKey = 'ies.result.plan_status_locked_fixed'
                                statusVariant = 'info'
                              } else if (lo !== null && Math.abs(p.value - lo) <= tol) {
                                statusKey = 'ies.result.plan_status_at_lower'
                                statusVariant = 'warning'
                              } else if (hi !== null && Math.abs(p.value - hi) <= tol) {
                                statusKey = 'ies.result.plan_status_at_upper'
                                statusVariant = 'warning'
                              }
                              return (
                                <TR key={p.variable}>
                                  <TD className="ies-mono">{p.variable}</TD>
                                  <TD className="ies-mono">{p.device_ref}</TD>
                                  <TD className="ies-mono">{p.parameter}</TD>
                                  <TD className="ies-num">{`${formatNumber(p.value, { digits: 4 })} ${p.unit}`}</TD>
                                  <TD>{t(boundKey)}</TD>
                                  <TD><Badge size="sm" variant={statusVariant} label={t(statusKey)} /></TD>
                                </TR>
                              )
                            })}
                          </TBody>
                        </Table>
                        <p className="ies-text-note">
                          {t('ies.result.plan_solution_refs', {
                            solution: planSolution.solution_id,
                            task: planSolution.refs.task_id,
                            snapshot: planSolution.refs.calc_snapshot_id,
                            version: planSolution.refs.project_version_id,
                            evidence: planSolution.refs.evidence_package_id,
                          })}
                        </p>
                      </>
                    ) : (
                      <EmptyState icon="info" title={t('ies.result.plan_solution_empty')} />
                    )}
                  </Card>
                ) : null}
              </>
            ) : null}

            {effectiveTab === 'financial' ? (
              <FinancialTabView
                fin={finEval}
                finAbsence={finAbsence}
                outcome={outcome}
                onOpenDetail={handleOpenDetail}
              />
            ) : null}

            {effectiveTab === 'tax' ? (
              <TaxDetailsTabView
                fin={finEval}
                finAbsence={finAbsence}
                outcome={outcome}
                onOpenDetail={handleOpenDetail}
              />
            ) : null}

            {effectiveTab === 'engineering' ? (
              <EngineeringTabView
                hourly={hourly}
                hourlyAbsent={hourlyAbsent}
                hourlyError={hourlyError}
                hourlyLoading={hourlyLoading}
                hourlyJump={hourlyJump}
                windowDays={hourlyWindowDays}
                resolution={baselineResolution}
                startYear={baselineStartYear}
                onHourlyJumpChange={setHourlyJump}
                onWindowDaysChange={handleHourlyWindowDaysChange}
                onRetryHourly={(start) => void retryHourly(start)}
                onOpenDetail={handleOpenDetail}
                metrics={metrics}
                currency={currency}
              />
            ) : null}

            {activeEvaluatorEntry ? (
              <Card title={activeEvaluatorEntry.label} className="ies-section">
                <EvaluationReportSection reports={[activeEvaluatorEntry.report]} />
              </Card>
            ) : null}
          </div>
        </>
      )}

      {/* 应用方案确认 */}
      <HostEvidenceAndPostSolvePanel
        projectId={projectId}
        taskId={selectedEntry.id}
        tasks={postSolveTaskOptions}
        evaluators={postSolveEvaluatorOptions}
        evaluatorsError={evaluatorCatalogError}
      />
      <Dialog
        open={schemeOpen}
        onClose={() => {
          if (!schemeBusy) setSchemeOpen(false)
        }}
        title={t('ies.result.apply_scheme_title')}
        size="md"
        footer={
          <>
            <Button
              variant="secondary"
              disabled={schemeBusy}
              onClick={() => setSchemeOpen(false)}
            >
              {t('ies.common.cancel')}
            </Button>
            <Button
              loading={schemeBusy}
              onClick={() => void confirmScheme()}
            >
              {t('ies.common.confirm')}
            </Button>
          </>
        }
      >
        {planSolution ? (
          <>
            <p className="ies-muted">
              {t('ies.result.apply_scheme_source')}:{' '}
              {snapSources?.projectVersion ?? `id:${planSolution.refs.project_version_id}`}
            </p>
            <p className="ies-text-note">
              {t('ies.result.plan_solution_refs', {
                solution: planSolution.solution_id,
                task: planSolution.refs.task_id,
                snapshot: planSolution.refs.calc_snapshot_id,
                version: planSolution.refs.project_version_id,
                evidence: planSolution.refs.evidence_package_id,
              })}
            </p>
            <p className="ies-muted">{t('ies.result.apply_scheme_params')}:</p>
            <ul className="ies-diag-list" style={{ marginTop: 'var(--ies-space-2)' }}>
              {planSolution.params.map((p) => (
                <li key={p.variable}>
                  {p.variable}: {p.device_ref}.{p.parameter} = {`${formatNumber(p.value, { digits: 4 })} ${p.unit}`}
                </li>
              ))}
            </ul>
            <label
              style={{
                display: 'flex',
                alignItems: 'flex-start',
                gap: 'var(--ies-space-2)',
                marginTop: 'var(--ies-space-3)',
                marginBottom: 'var(--ies-space-3)',
                cursor: 'pointer',
              }}
            >
              <input
                type="checkbox"
                checked={lockBuildAndBounds}
                disabled={schemeBusy}
                onChange={(e) => setLockBuildAndBounds(e.target.checked)}
              />
              <span>
                <strong>{t('ies.result.apply_scheme_lock_label')}</strong>
                <span className="ies-text-note" style={{ display: 'block', marginTop: 2 }}>
                  {t('ies.result.apply_scheme_lock_hint')}
                </span>
              </span>
            </label>
            {lockBuildAndBounds ? (
              <div
                className="ies-subblock"
                style={{ marginBottom: 'var(--ies-space-3)' }}
                data-testid="apply-scheme-lock-preview"
              >
                <p style={{ fontWeight: 600, marginBottom: 'var(--ies-space-2)' }}>
                  {t('ies.result.apply_scheme_lock_preview_title')}
                </p>
                <p className="ies-text-note" style={{ marginBottom: 'var(--ies-space-1)' }}>
                  {t('ies.result.apply_scheme_lock_preview_vars')}
                </p>
                <div className="ies-table-wrap" style={{ marginBottom: 'var(--ies-space-2)' }}>
                  <table className="ies-metric-table" aria-label={t('ies.result.apply_scheme_lock_preview_vars')}>
                    <thead>
                      <tr>
                        <th>{t('ies.result.apply_scheme_lock_col_id')}</th>
                        <th>{t('ies.result.apply_scheme_lock_col_before')}</th>
                        <th>{t('ies.result.apply_scheme_lock_col_after')}</th>
                      </tr>
                    </thead>
                    <tbody>
                      {planSolution.params.map((p) => {
                        const varCfg = sourcePlanningVars?.[p.variable]
                        const loStr = varCfg?.lower_bound !== null && varCfg?.lower_bound !== undefined && varCfg?.lower_bound !== '' ? String(varCfg.lower_bound) : '—'
                        const hiStr = varCfg?.upper_bound !== null && varCfg?.upper_bound !== undefined && varCfg?.upper_bound !== '' ? String(varCfg.upper_bound) : '—'
                        const unitMatch = (Array.isArray(solutionConstructionUnits) ? solutionConstructionUnits : []).find(
                          (u) => Array.isArray(u?.scales) && u.scales.some((s) => s?.planning_variable_id === p.variable),
                        )
                        const isUnbuiltOptional = unitMatch?.mode === 'optional' && !unitMatch.built
                        const lockedVal = isUnbuiltOptional ? 0 : p.value
                        const lockedFmt = formatNumber(lockedVal, { digits: 4 })
                        return (
                          <tr key={p.variable}>
                            <td className="ies-mono">{p.variable}</td>
                            <td className="ies-mono">{`${loStr} ~ ${hiStr} ${p.unit}`.trim()}</td>
                            <td className="ies-mono">
                              {`${lockedFmt} ~ ${lockedFmt} ${p.unit}`.trim()}
                              {isUnbuiltOptional ? (
                                <>
                                  {' '}
                                  <Badge size="sm" variant="warning" label={t('ies.result.apply_scheme_lock_unbuilt_zero')} />
                                </>
                              ) : null}
                            </td>
                          </tr>
                        )
                      })}
                    </tbody>
                  </table>
                </div>
                {(() => {
                  const optionalUnits = (Array.isArray(solutionConstructionUnits) ? solutionConstructionUnits : []).filter(
                    (u): u is NonNullable<typeof u> =>
                      u !== null && typeof u === 'object' && !Array.isArray(u) && u.mode === 'optional',
                  )
                  if (optionalUnits.length === 0) return null
                  return (
                    <>
                      <p className="ies-text-note" style={{ marginBottom: 'var(--ies-space-1)' }}>
                        {t('ies.result.apply_scheme_lock_preview_units')}
                      </p>
                      <div className="ies-table-wrap" style={{ marginBottom: 'var(--ies-space-2)' }}>
                        <table className="ies-metric-table" aria-label={t('ies.result.apply_scheme_lock_preview_units')}>
                          <thead>
                            <tr>
                              <th>{t('ies.result.apply_scheme_lock_col_id')}</th>
                              <th>{t('ies.result.apply_scheme_lock_col_before')}</th>
                              <th>{t('ies.result.apply_scheme_lock_col_after')}</th>
                            </tr>
                          </thead>
                          <tbody>
                            {optionalUnits.map((unit, idx) => (
                              <tr key={unit.unit_id ?? idx}>
                                <td className="ies-mono">{unit.unit_id ?? '—'}</td>
                                <td className="ies-mono">optional</td>
                                <td className="ies-mono">
                                  {unit.built ? (
                                    <Badge size="sm" variant="success" label="mandatory (z=1)" />
                                  ) : (
                                    <Badge size="sm" variant="neutral" label="excluded (z=0)" />
                                  )}
                                </td>
                              </tr>
                            ))}
                          </tbody>
                        </table>
                      </div>
                    </>
                  )
                })()}
                <p className="ies-text-note">{t('ies.result.apply_scheme_lock_preserve_note')}</p>
              </div>
            ) : null}
            <Alert variant="warning" title={t('ies.result.apply_scheme_impact_title')}>
              {t('ies.result.apply_scheme_impact', {
                version: snapSources?.projectVersion ?? `id:${planSolution.refs.project_version_id}`,
              })}
            </Alert>
          </>
        ) : null}
        {schemeError ? (
          <div style={{ marginTop: 'var(--ies-space-3)' }}>
            <Alert variant="error">{schemeError}</Alert>
          </div>
        ) : null}
      </Dialog>
    </div>
  )
}
