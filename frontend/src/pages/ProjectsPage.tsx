/**
 * 项目列表页(/):展示当前用户拥有的项目(0.8.0 起无共享成员)及其状态,
 * 支持新建、打开、归档/撤销归档、删除(明确确认)。
 *
 * 权限规则(后端仍会权威校验,此处仅为可用性提示):
 * - 工程师与管理员均可创建并持有自己的业务项目(仅所有者可执行编辑/克隆/归档/删除等操作);
 *   跨用户共享通过项目包导出/导入完成。
 *
 * 键盘可达性:
 * - 列表行可 Tab 聚焦,Enter / Space 打开项目(行内按钮独立聚焦)。
 * - 全部操作按钮为原生 button,天然可聚焦;对话框支持 Esc 关闭与焦点圈定。
 */

import { useEffect, useMemo, useRef, useState } from 'react'
import type { KeyboardEvent as ReactKeyboardEvent, MouseEvent as ReactMouseEvent } from 'react'
import { useNavigate } from 'react-router-dom'

import {
  CloneProjectDialog,
  archiveProject,
  createProject,
  deleteProject,
  listProjects,
  unarchiveProject,
} from '../features/projects'
import { listFinanceTemplates } from '../features/finance'
import type { RegionFinanceTemplateDto, RegionInfoDto } from '../features/finance'
import { ImportProposalDialog } from '../features/project-import'
import { listTasks } from '../features/tasks'
import { translateError, useI18n } from '../i18n'
import { formatDateTime, formatRelativeTime } from '../lib/format'
import { copyLayout } from './model/canvasModel'
import {
  Alert,
  Badge,
  Button,
  Card,
  Dialog,
  EmptyState,
  FormField,
  Input,
  ProjectStatusBadge,
  Select,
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
import { SUPPORTED_CURRENCIES, regionCodeToFlagEmoji } from '../shared/units'
import { ApiError } from '../types'
import type { BaselineResolution, Currency, Project, ProjectListParams, Task } from '../types'

type StatusFilter = 'all' | 'active' | 'archived'
type RowOp = 'archive' | 'unarchive' | 'delete'

interface Notice {
  kind: 'success' | 'error'
  text: string
}

const PAGE_SIZE = 50

/** 项目计算基线分辨率候选(创建后不可修改);默认 1h。 */
const BASELINE_RESOLUTIONS: BaselineResolution[] = ['15min', '30min', '1h']

export default function ProjectsPage() {
  const { t, locale } = useI18n()
  const zh = locale === 'zh'
  const navigate = useNavigate()

  // 列表
  const [projects, setProjects] = useState<Project[]>([])
  const [nextCursor, setNextCursor] = useState<string | null>(null)
  const [loading, setLoading] = useState(true)
  const [loadingMore, setLoadingMore] = useState(false)
  const [loadError, setLoadError] = useState<string | null>(null)
  const [notice, setNotice] = useState<Notice | null>(null)
  const [statusFilter, setStatusFilter] = useState<StatusFilter>('all')
  const [latestTasks, setLatestTasks] = useState<Record<number, Task | null>>({})
  const [busy, setBusy] = useState<{ id: number; op: RowOp } | null>(null)

  // 新建项目对话框
  const [createOpen, setCreateOpen] = useState(false)
  const [createName, setCreateName] = useState('')
  const [createRegion, setCreateRegion] = useState<string>('CN-Mainland')
  const [createCurrency, setCreateCurrency] = useState<Currency>('CNY')
  const [createTemplateId, setCreateTemplateId] = useState<string>('cn-general-industrial')
  const [regionCatalog, setRegionCatalog] = useState<RegionInfoDto[]>([])
  const [templateCatalog, setTemplateCatalog] = useState<RegionFinanceTemplateDto[]>([])
  const [catalogLoading, setCatalogLoading] = useState(false)
  const [catalogError, setCatalogError] = useState<string | null>(null)
  const [catalogReload, setCatalogReload] = useState(0)
  const [createResolution, setCreateResolution] = useState<BaselineResolution>('1h')
  const [createStartYear, setCreateStartYear] = useState('')
  const [createStartYearError, setCreateStartYearError] = useState<string | null>(null)
  const [createOperationYears, setCreateOperationYears] = useState('')
  const [createOperationYearsError, setCreateOperationYearsError] = useState<string | null>(null)
  const [createNameError, setCreateNameError] = useState<string | null>(null)
  const [creating, setCreating] = useState(false)

  // 归档 / 删除 / 克隆确认对话框
  const [archiveTarget, setArchiveTarget] = useState<Project | null>(null)
  const [deleteTarget, setDeleteTarget] = useState<Project | null>(null)
  const [cloneTarget, setCloneTarget] = useState<Project | null>(null)

  // 项目包导入对话框(打开即全新流程; 确认成功后刷新列表)
  const [importOpen, setImportOpen] = useState(false)

  /** 请求序号:丢弃过期响应(切换筛选/并发刷新时)。 */
  const seqRef = useRef(0)

  // -------------------------------------------------------------------------
  // 列表加载
  // -------------------------------------------------------------------------

  const loadLatestTasks = async (items: Project[]) => {
    if (items.length === 0) return
    const results = await Promise.allSettled(items.map((p) => listTasks({ project_id: p.id, limit: 1 })))
    setLatestTasks((prev) => {
      const next = { ...prev }
      items.forEach((p, i) => {
        const r = results[i]
        if (r.status === 'fulfilled') next[p.id] = r.value.items[0] ?? null
      })
      return next
    })
  }

  /**
   * 加载项目列表; 返回本次读取是否成功应用(调用方据此展示刷新状态,
   * 如导入对话框的 done.refresh)。过期丢弃与失败均返回 false。
   */
  const loadProjects = async (append = false, silent = false): Promise<boolean> => {
    if (!silent) setLoading(true)
    if (append) setLoadingMore(true)
    setLoadError(null)
    const seq = ++seqRef.current
    try {
      const params: ProjectListParams = { limit: PAGE_SIZE }
      if (statusFilter !== 'all') params.status = statusFilter
      if (append && nextCursor) params.cursor = nextCursor
      const page = await listProjects(params)
      if (seq !== seqRef.current) return false
      setProjects((prev) => {
        const merged = append ? [...prev, ...page.items] : page.items
        const seen = new Map<number, Project>()
        for (const item of merged) seen.set(item.id, item)
        return Array.from(seen.values())
      })
      setNextCursor(page.next_cursor)
      void loadLatestTasks(page.items)
      return true
    } catch (err) {
      if (seq !== seqRef.current) return false
      setLoadError(translateError(err as ApiError))
      return false
    } finally {
      if (seq === seqRef.current) {
        setLoading(false)
        setLoadingMore(false)
      }
    }
  }

  useEffect(() => {
    void loadProjects(false)
  }, [statusFilter])

  useEffect(() => {
    if (!createOpen || regionCatalog.length > 0) return
    let cancelled = false
    setCatalogLoading(true)
    setCatalogError(null)
    void (async () => {
      try {
        const res = await listFinanceTemplates()
        if (cancelled) return
        setRegionCatalog(res.regions)
        setTemplateCatalog(res.templates)
        setCatalogError(null)
        if (!createRegion && res.regions.length > 0) {
          const def = res.regions.find((r) => r.code === 'CN-Mainland') ?? res.regions[0]
          setCreateRegion(def.code)
          setCreateTemplateId(def.default_template_id)
        }
      } catch (err) {
        if (cancelled) return
        setCatalogError(translateError(err as ApiError))
        setCreateRegion('')
        setCreateTemplateId('')
      } finally {
        if (!cancelled) setCatalogLoading(false)
      }
    })()
    return () => {
      cancelled = true
    }
  }, [createOpen, regionCatalog.length, catalogReload])

  // 成功/失败提示自动消失
  useEffect(() => {
    if (!notice) return
    const timer = window.setTimeout(() => setNotice(null), 5000)
    return () => window.clearTimeout(timer)
  }, [notice])

  // -------------------------------------------------------------------------
  // 行操作(每个操作成功后刷新列表)
  // -------------------------------------------------------------------------

  const runOp = async (
    op: RowOp,
    project: Project,
    fn: () => Promise<unknown>,
    okKey: string,
  ): Promise<boolean> => {
    setBusy({ id: project.id, op })
    try {
      await fn()
      setNotice({ kind: 'success', text: t(okKey) })
      await loadProjects(false, true)
      return true
    } catch (err) {
      setNotice({ kind: 'error', text: translateError(err as ApiError) })
      return false
    } finally {
      setBusy(null)
    }
  }

  const openProject = (project: Project) => {
    void navigate(`/projects/${project.id}`)
  }

  const handleArchiveConfirm = async () => {
    const target = archiveTarget
    if (!target) return
    const ok = await runOp('archive', target, () => archiveProject(target.id), 'ies.project.archive_ok')
    if (ok) setArchiveTarget(null)
  }

  const handleDeleteConfirm = async () => {
    const target = deleteTarget
    if (!target) return
    const ok = await runOp(
      'delete',
      target,
      () => deleteProject(target.id),
      'ies.project.delete_ok',
    )
    if (ok) {
      setDeleteTarget(null)
    }
  }

  // -------------------------------------------------------------------------
  // 新建项目
  // -------------------------------------------------------------------------

  const handleCreateSubmit = async () => {
    const name = createName.trim()
    if (!name) {
      setCreateNameError(t('ies.project.name_required'))
      return
    }
    setCreateNameError(null)
    // 空字符串经 Number() 会静默变为 0, 必须先判空, 不得直接转数字。
    const startYearRaw = createStartYear.trim()
    if (startYearRaw === '') {
      setCreateStartYearError(t('ies.project.start_year_invalid'))
      return
    }
    const startYear = Number(startYearRaw)
    if (!Number.isInteger(startYear)) {
      setCreateStartYearError(t('ies.project.start_year_invalid'))
      return
    }
    setCreateStartYearError(null)
    const opYearsRaw = createOperationYears.trim()
    if (opYearsRaw === '') {
      setCreateOperationYearsError(t('ies.project.operation_years_invalid'))
      return
    }
    const operationYears = Number(opYearsRaw)
    if (!Number.isInteger(operationYears) || operationYears < 1) {
      setCreateOperationYearsError(t('ies.project.operation_years_invalid'))
      return
    }
    setCreateOperationYearsError(null)
    setCreating(true)
    try {
      const catalogUnavailable = Boolean(catalogError) || regionCatalog.length === 0
      await createProject({
        name,
        currency: createCurrency,
        region: catalogUnavailable ? null : (createRegion || null),
        finance_template_id: catalogUnavailable ? null : (createTemplateId || null),
        baseline_resolution: createResolution,
        baseline_start_year: startYear,
        baseline_operation_years: operationYears,
        baseline_scenario_mode: 'single',
      })
      setCreateOpen(false)
      setCreateName('')
      const defaultRegion = regionCatalog.find((r) => r.code === createRegion) ?? regionCatalog[0] ?? null
      setCreateRegion(defaultRegion?.code ?? '')
      setCreateCurrency((defaultRegion?.default_currency as Currency | null) ?? 'CNY')
      setCreateTemplateId(defaultRegion?.default_template_id ?? '')
      setCreateResolution('1h')
      setCreateStartYear('')
      setCreateStartYearError(null)
      setCreateOperationYears('')
      setCreateOperationYearsError(null)
      setNotice({ kind: 'success', text: t('ies.project.create_ok') })
      await loadProjects(false, true)
    } catch (err) {
      setNotice({ kind: 'error', text: translateError(err as ApiError) })
    } finally {
      setCreating(false)
    }
  }

  // -------------------------------------------------------------------------
  // 键盘可达性
  // -------------------------------------------------------------------------

  /** 行内 Enter / Space 打开项目(忽略行内按钮上冒泡的键盘事件)。 */
  const handleRowKeyDown = (event: ReactKeyboardEvent<HTMLTableRowElement>, project: Project) => {
    if (event.target !== event.currentTarget) return
    if (event.key === 'Enter' || event.key === ' ') {
      event.preventDefault()
      openProject(project)
    }
  }

  /** 阻止行内按钮点击冒泡触发整行打开。 */
  const stopRow = (event: ReactMouseEvent) => {
    event.stopPropagation()
  }

  const sortedProjects = useMemo(() => {
    return [...projects].sort((a, b) => {
      const at = a.updated_at ?? a.created_at
      const bt = b.updated_at ?? b.created_at
      return bt.localeCompare(at)
    })
  }, [projects])

  // -------------------------------------------------------------------------
  // 渲染
  // -------------------------------------------------------------------------

  return (
    <div className="ies-content--wide">
      <div className="ies-page-header">
        <h1 className="ies-page-title">{t('ies.nav.projects')}</h1>
        <div className="ies-flex ies-flex--wrap">
          <Button variant="primary" icon="plus" onClick={() => setCreateOpen(true)}>
            {t('ies.project.new')}
          </Button>
          <Button variant="secondary" icon="upload" onClick={() => setImportOpen(true)}>
            {t('ies.import.open_button')}
          </Button>
        </div>
      </div>

      {notice ? (
        <div className="ies-projects__notice">
          <Alert variant={notice.kind} closable onClose={() => setNotice(null)}>
            {notice.text}
          </Alert>
        </div>
      ) : null}

      {loadError ? (
        <div className="ies-projects__notice">
          <Alert
            variant="error"
            title={t('ies.common.load_failed', { reason: loadError })}
            closable
            onClose={() => setLoadError(null)}
          >
            <Button variant="secondary" size="sm" onClick={() => void loadProjects(false)}>
              {t('ies.common.retry')}
            </Button>
          </Alert>
        </div>
      ) : null}

      <div className="ies-projects__toolbar">
        <div className="ies-segmented" role="group" aria-label={t('ies.common.filter')}>
          {(
            [
              ['all', t('ies.common.all')],
              ['active', t('ies.project.status_active')],
              ['archived', t('ies.project.status_archived')],
            ] as const
          ).map(([value, label]) => (
            <button
              key={value}
              type="button"
              className={`ies-segmented__btn${statusFilter === value ? ' is-active' : ''}`}
              aria-pressed={statusFilter === value}
              onClick={() => setStatusFilter(value)}
            >
              {label}
            </button>
          ))}
        </div>
      </div>

      {loading ? (
        <div className="ies-projects__loading" role="status">
          <Spinner label={t('ies.common.loading')} />
        </div>
      ) : sortedProjects.length === 0 ? (
        <EmptyState
          icon="info"
          title={t('ies.project.empty')}
          action={
            <Button variant="primary" icon="plus" onClick={() => setCreateOpen(true)}>
              {t('ies.project.new')}
            </Button>
          }
        />
      ) : (
        <Card flush>
          <Table>
            <THead>
              <TR>
                <TH>{t('ies.common.name')}</TH>
                <TH>{t('ies.project.role')}</TH>
                <TH>{t('ies.common.status')}</TH>
                <TH>{t('ies.common.updated_at')}</TH>
                <TH>{t('ies.project.latest_task')}</TH>
                <TH>{t('ies.common.actions')}</TH>
              </TR>
            </THead>
            <TBody>
              {sortedProjects.map((project) => {
                const archived = project.status === 'archived'
                const rowBusy = busy?.id === project.id
                const latest = latestTasks[project.id]
                const showOutcome =
                  latest &&
                  latest.business_outcome &&
                  !(latest.status === 'completed' && latest.business_outcome === 'normal_completion')
                return (
                  <TR
                    key={project.id}
                    className="ies-projects__row"
                    tabIndex={0}
                    onClick={() => openProject(project)}
                    onKeyDown={(event) => handleRowKeyDown(event, project)}
                    aria-label={t('ies.project.open_project', { name: project.name })}
                  >
                    <TD>
                      <div className="ies-projects__name">{project.name}</div>
                      {project.description ? (
                        <div className="ies-projects__desc">{project.description}</div>
                      ) : null}
                    </TD>
                    <TD>
                      <Badge label={t('ies.project.owner_role')} variant="neutral" />
                    </TD>
                    <TD>
                      <ProjectStatusBadge status={project.status} />
                    </TD>
                    <TD>
                      <span title={formatDateTime(project.updated_at ?? project.created_at)}>
                        {formatRelativeTime(project.updated_at ?? project.created_at)}
                      </span>
                    </TD>
                    <TD>
                      {latest === undefined ? (
                        '—'
                      ) : latest === null ? (
                        <span className="ies-projects__muted">{t('ies.project.no_tasks')}</span>
                      ) : (
                        <div className="ies-projects__task-cell">
                          <TaskStatusBadge status={latest.status} />
                          {showOutcome ? <TaskOutcomeBadge outcome={latest.business_outcome} /> : null}
                        </div>
                      )}
                    </TD>
                    <TD>
                      <div className="ies-projects__actions" onClick={stopRow}>
                        <Button size="sm" variant="secondary" onClick={() => openProject(project)}>
                          {t('ies.project.open')}
                        </Button>
                        <Button
                          size="sm"
                          variant="ghost"
                          disabled={rowBusy}
                          onClick={() => setCloneTarget(project)}
                        >
                          {t('ies.project.clone')}
                        </Button>
                        {archived ? (
                          <Button
                            size="sm"
                            variant="ghost"
                            disabled={rowBusy}
                            loading={rowBusy && busy?.op === 'unarchive'}
                            onClick={() =>
                              void runOp('unarchive', project, () => unarchiveProject(project.id), 'ies.project.unarchive_ok')
                            }
                          >
                            {t('ies.project.unarchive')}
                          </Button>
                        ) : (
                          <Button
                            size="sm"
                            variant="ghost"
                            disabled={rowBusy}
                            loading={rowBusy && busy?.op === 'archive'}
                            onClick={() => setArchiveTarget(project)}
                          >
                            {t('ies.project.archive')}
                          </Button>
                        )}
                        <Button
                          size="sm"
                          variant="danger"
                          disabled={rowBusy}
                          loading={rowBusy && busy?.op === 'delete'}
                          onClick={() => {
                            setDeleteTarget(project)
                          }}
                        >
                          {t('ies.project.delete')}
                        </Button>
                      </div>
                    </TD>
                  </TR>
                )
              })}
            </TBody>
          </Table>
        </Card>
      )}

      {nextCursor && !loading ? (
        <div className="ies-projects__loadmore">
          <Button variant="secondary" loading={loadingMore} onClick={() => void loadProjects(true)}>
            {t('ies.common.more')}
          </Button>
        </div>
      ) : null}

      {/* 新建项目 */}
      <Dialog
        open={createOpen}
        onClose={() => setCreateOpen(false)}
        title={t('ies.project.new')}
        size="sm"
        footer={
          <>
            <Button variant="secondary" onClick={() => setCreateOpen(false)} disabled={creating}>
              {t('ies.common.cancel')}
            </Button>
            <Button variant="primary" loading={creating} onClick={() => void handleCreateSubmit()}>
              {t('ies.common.confirm')}
            </Button>
          </>
        }
      >
        <FormField label={t('ies.common.name')} htmlFor="pp-create-name" required error={createNameError}>
          <Input
            id="pp-create-name"
            value={createName}
            placeholder={t('ies.project.name_placeholder')}
            invalid={!!createNameError}
            onChange={(event) => setCreateName(event.target.value)}
            onKeyDown={(event) => {
              if (event.key === 'Enter') void handleCreateSubmit()
            }}
          />
        </FormField>
        {catalogError ? (
          <Alert variant="error" title={zh ? '地区与财税模板目录加载失败' : 'Failed to load region and tax templates'}>
            <div className="ies-stack" style={{ gap: 'var(--ies-space-2)' }}>
              <span>{catalogError}</span>
              <div className="ies-flex" style={{ gap: 'var(--ies-space-2)', alignItems: 'center' }}>
                <Button
                  size="sm"
                  variant="secondary"
                  loading={catalogLoading}
                  onClick={() => setCatalogReload((n) => n + 1)}
                >
                  {t('ies.common.retry')}
                </Button>
                <span className="ies-text-secondary" style={{ fontSize: 'var(--ies-fs-xs)' }}>
                  {zh ? '当前未自动绑定默认财税模板，可重试或创建后再配置。' : 'No default tax template will be attached unless you retry or configure later.'}
                </span>
              </div>
            </div>
          </Alert>
        ) : null}
        {regionCatalog.length > 0 ? (
          <FormField label={t('ies.project.region')} htmlFor="pp-create-region">
            <Select
              id="pp-create-region"
              value={createRegion}
              onChange={(event) => {
                const nextRegion = event.target.value
                setCreateRegion(nextRegion)
                const info = regionCatalog.find((r) => r.code === nextRegion)
                if (info) {
                  if (info.default_currency) {
                    setCreateCurrency(info.default_currency as Currency)
                  }
                  setCreateTemplateId(info.default_template_id)
                }
              }}
            >
              {regionCatalog.map((r) => {
                const flag = regionCodeToFlagEmoji(r.code)
                const label = zh ? r.name_zh : r.name_en
                return (
                  <option key={r.code} value={r.code}>
                    {flag ? `${flag} ${label}` : r.code === 'CUSTOM' ? `🌐 ${label}` : label}
                  </option>
                )
              })}
            </Select>
          </FormField>
        ) : null}
        <FormField label={t('ies.project.currency')} htmlFor="pp-create-currency">
          <Select
            id="pp-create-currency"
            value={createCurrency}
            onChange={(event) => setCreateCurrency(event.target.value as Currency)}
          >
            {SUPPORTED_CURRENCIES.map((code) => (
              <option key={code} value={code}>
                {t(`ies.project.currency_${code.toLowerCase()}`)}
              </option>
            ))}
          </Select>
        </FormField>
        <FormField
          label={t('ies.project.baseline_start_year')}
          htmlFor="pp-create-start-year"
          required
          hint={t('ies.project.immutable_after_create')}
          error={createStartYearError}
        >
          <Input
            id="pp-create-start-year"
            value={createStartYear}
            placeholder="2026"
            inputMode="numeric"
            invalid={!!createStartYearError}
            onChange={(event) => setCreateStartYear(event.target.value)}
            onKeyDown={(event) => {
              if (event.key === 'Enter') void handleCreateSubmit()
            }}
          />
        </FormField>
        <FormField
          label={t('ies.project.baseline_operation_years')}
          htmlFor="pp-create-operation-years"
          required
          hint={t('ies.project.immutable_after_create')}
          error={createOperationYearsError}
        >
          <Input
            id="pp-create-operation-years"
            value={createOperationYears}
            placeholder="20"
            inputMode="numeric"
            invalid={!!createOperationYearsError}
            onChange={(event) => setCreateOperationYears(event.target.value)}
            onKeyDown={(event) => {
              if (event.key === 'Enter') void handleCreateSubmit()
            }}
          />
        </FormField>
        <FormField
          label={t('ies.project.baseline_resolution')}
          htmlFor="pp-create-resolution"
          hint={t('ies.project.immutable_after_create')}
        >
          <Select
            id="pp-create-resolution"
            value={createResolution}
            onChange={(event) => setCreateResolution(event.target.value as BaselineResolution)}
          >
            {BASELINE_RESOLUTIONS.map((r) => (
              <option key={r} value={r}>
                {r}
              </option>
            ))}
          </Select>
        </FormField>
        {templateCatalog.length > 0 ? (
          <details className="ies-disclosure" style={{ marginTop: 'var(--ies-space-2)' }}>
            <summary className="ies-disclosure__summary">
              <span>
                {t('ies.project.finance_template_advanced')}
                {(() => {
                  const chosen = templateCatalog.find((tpl) => tpl.template_id === createTemplateId)
                  if (!chosen) return ''
                  return zh ? `：${chosen.name_zh}` : `: ${chosen.name_en}`
                })()}
              </span>
            </summary>
            <div className="ies-disclosure__body" style={{ paddingTop: 'var(--ies-space-2)' }}>
              <FormField label={zh ? '默认财税模板（币种无关）' : 'Default tax template'} htmlFor="pp-create-template">
                <Select
                  id="pp-create-template"
                  value={createTemplateId}
                  onChange={(event) => setCreateTemplateId(event.target.value)}
                >
                  {templateCatalog.map((tpl) => (
                    <option key={tpl.template_id} value={tpl.template_id}>
                      {zh ? `${tpl.name_zh}（${tpl.summary_zh}）` : `${tpl.name_en} (${tpl.summary_en})`}
                    </option>
                  ))}
                </Select>
              </FormField>
            </div>
          </details>
        ) : null}
      </Dialog>

      {/* 归档确认 */}
      <Dialog
        open={archiveTarget !== null}
        onClose={() => setArchiveTarget(null)}
        title={t('ies.project.archive')}
        size="sm"
        footer={
          <>
            <Button variant="secondary" onClick={() => setArchiveTarget(null)} disabled={busy?.op === 'archive'}>
              {t('ies.common.cancel')}
            </Button>
            <Button variant="primary" loading={busy?.op === 'archive'} onClick={() => void handleArchiveConfirm()}>
              {t('ies.common.confirm')}
            </Button>
          </>
        }
      >
        <Alert variant="warning">
          {t('ies.project.archive_confirm', { name: archiveTarget?.name ?? '' })}
        </Alert>
      </Dialog>

      {/* 删除确认(不可恢复) */}
      <Dialog
        open={deleteTarget !== null}
        onClose={() => setDeleteTarget(null)}
        title={t('ies.project.delete')}
        size="sm"
        footer={
          <>
            <Button variant="secondary" onClick={() => setDeleteTarget(null)} disabled={busy?.op === 'delete'}>
              {t('ies.common.cancel')}
            </Button>
            <Button variant="danger" loading={busy?.op === 'delete'} onClick={() => void handleDeleteConfirm()}>
              {t('ies.common.delete')}
            </Button>
          </>
        }
      >
        <Alert variant="error">
          {t('ies.project.delete_confirm', { name: deleteTarget?.name ?? '' })}
        </Alert>
      </Dialog>

      {/* 轻量克隆项目(复制可编辑工作状态、本地画布布局与当前数据集引用) */}
      <CloneProjectDialog
        project={cloneTarget}
        onClose={() => setCloneTarget(null)}
        onCloned={async (cloned, sourceProjectId) => {
          copyLayout(sourceProjectId, cloned.id)
          setNotice({ kind: 'success', text: t('ies.project.clone_ok', { name: cloned.name }) })
          await loadProjects(false, true)
        }}
        onOpenProject={(projectId, sourceProjectId) => {
          copyLayout(sourceProjectId, projectId)
          setCloneTarget(null)
          void navigate(`/projects/${projectId}`)
        }}
      />

      {/* 项目包导入(确认成功后刷新列表, 结果只决定对话框 done.refresh 展示;
          打开新项目与关闭统一重置对话框本地状态) */}
      <ImportProposalDialog
        open={importOpen}
        onClose={() => setImportOpen(false)}
        onImported={() => loadProjects(false, true)}
        onOpenProject={(projectId) => {
          setImportOpen(false)
          void navigate(`/projects/${projectId}`)
        }}
      />
    </div>
  )
}
