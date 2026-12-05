/**
 * 导出(ExportPage):Excel 报告导出 + 完整项目包导出。
 *
 * - Excel 报告:语言选择(中文/English,默认中文)+ 导出按钮;
 *   固定引用全局所选任务的不可变证据包(无显式选择时默认最新完成;
 *   所选任务未完成/无结果时禁用导出且不回退他任务),
 *   通过当前会话下载生成的文件。
 * - 完整项目包:仅项目所有者可导出(后端 403);非所有者时按钮禁用并提示。
 *   包内容为模型/版本/数据/历史结果,不含账号/权限/会话。
 * - 错误处理:API 错误经 translateError 渲染为诊断文案(Alert)。
 * - 可访问性:原生 button/select 控件,Tab+Enter 可达。
 *
 * 挂载方式:工作台子路由 /projects/:id/export(见 WorkbenchPage)。
 */

import { useCallback, useState } from 'react'

import { downloadBlob } from '../shared/download'
import { exportTaskReport } from '../application/exportTaskReport'
import { exportPackage as createPackageExport } from '../features/exports'
import { Alert, Button, Card, FormField, Select, Spinner } from '../components/ui'
import { translateError, useI18n } from '../i18n'
import { pt } from '../i18n/pageMessages'
import type { ApiError, ExcelExportInput } from '../types'
import { useEffectiveTaskContext, useWorkbench } from './workbench'

/** 报告语言(与后端 ExcelExportRequest.lang 的 zh/en 对齐)。 */
type ExportLang = 'zh' | 'en'

export default function ExportPage() {
  const { t } = useI18n() // 订阅语言切换,pt() 随全局表联动
  const { projectId, project, selectTaskWithDraft, draftLoadingTaskId } = useWorkbench()
  // 有效任务上下文(与结果页同一规则、同一来源)。Excel 固定引用所选任务的证据包;
  // 项目包导出与任务选择无关。
  const taskCtx = useEffectiveTaskContext()

  // -------------------------------------------------------------------------
  // 数据状态
  // -------------------------------------------------------------------------
  const [lang, setLang] = useState<ExportLang>('zh')
  /** 证据包 id:null = 无可导出结果,undefined = 解析中。 */
  const evidence = taskCtx.loading ? undefined : taskCtx.picked ? taskCtx.picked.packageId : null
  /** 所选任务 id(与证据同源)。 */
  const pickedTaskId = taskCtx.picked ? taskCtx.picked.taskId : 0
  const resolving = taskCtx.loading
  /** 显式选择无可用结果(未完成/无证据): Excel 禁用, 不回退他任务。 */
  const explicitBlocked = !taskCtx.loading && taskCtx.explicitBlocked
  /** 解析失败(列表/任一详情失败): 明确加载失败并可重试, 不当无结果。 */
  const resolveError = taskCtx.error

  const [exportError, setExportError] = useState<string | null>(null)
  /** 当前进行中的导出动作(excel / package / null)。 */
  const [exportBusy, setExportBusy] = useState<'excel' | 'package' | null>(null)
  const [okMsg, setOkMsg] = useState<string | null>(null)

  // -------------------------------------------------------------------------
  // 动作
  // -------------------------------------------------------------------------

  /** Excel 报告导出(固定引用不可变证据包,报告语言可选)。 */
  const exportExcel = useCallback(async () => {
    if (evidence === null || evidence === undefined) return
    setExportError(null)
    setOkMsg(null)
    setExportBusy('excel')
    try {
      const input: ExcelExportInput = {
        project_id: projectId,
        task_id: pickedTaskId,
        evidence_package_id: evidence,
        include_hourly: true,
        include_diagnostics: true,
        lang,
      }
      const { blob, filename } = await exportTaskReport(input)
      downloadBlob(blob, filename)
      setOkMsg(pt('ies.export.download_ok', { filename }))
    } catch (err) {
      setExportError(translateError(err as ApiError))
    } finally {
      setExportBusy(null)
    }
  }, [projectId, evidence, pickedTaskId, lang])

  /** 完整项目包导出(仅所有者;后端对查看者返回 403)。 */
  const exportPackage = useCallback(async () => {
    if (project?.role !== 'owner') return
    setExportError(null)
    setOkMsg(null)
    setExportBusy('package')
    try {
      const { blob, filename } = await createPackageExport({ project_id: projectId, include_versions: true })
      downloadBlob(blob, filename)
      setOkMsg(pt('ies.export.package_ok', { filename }))
    } catch (err) {
      setExportError(translateError(err as ApiError))
    } finally {
      setExportBusy(null)
    }
  }, [projectId, project?.role])

  const isOwner = project?.role === 'owner'
  const excelReady = evidence !== undefined && evidence !== null
  const excelDisabled = resolving || !excelReady || exportBusy !== null

  // -------------------------------------------------------------------------
  // 渲染
  // -------------------------------------------------------------------------
  return (
    <div className="ies-stack ies-reading-band">
      <div className="ies-page-header" style={{ marginBottom: 0 }}>
        <div>
          <h2 className="ies-page-title">{pt('ies.export.title')}</h2>
          <p className="ies-page-subtitle">{pt('ies.export.subtitle')}</p>
        </div>
      </div>

      {okMsg ? (
        <Alert variant="success" closable onClose={() => setOkMsg(null)}>
          {okMsg}
        </Alert>
      ) : null}
      {exportError ? (
        <Alert
          variant="error"
          title={pt('ies.export.export_failed', { reason: '' })}
          closable
          onClose={() => setExportError(null)}
        >
          {exportError}
        </Alert>
      ) : null}
      {resolveError ? (
        <div className="ies-section">
          <Alert variant="error">{resolveError}</Alert>
          <div style={{ marginTop: 'var(--ies-space-2)' }}>
            <Button onClick={() => taskCtx.retry()}>{pt('ies.common.retry')}</Button>
          </div>
        </div>
      ) : null}

      <div className="ies-grid ies-grid--cols-2">
      {/* Excel 报告导出 */}
      <Card title={pt('ies.export.excel')}>
        <p className="ies-text-secondary">
          {pt('ies.export.excel_desc')}
        </p>
        <div className="ies-flex" style={{ marginTop: 'var(--ies-space-3)', flexWrap: 'wrap', gap: 'var(--ies-space-3)', alignItems: 'flex-end' }}>
          {taskCtx.history.length > 0 ? (
            <FormField label={pt('ies.export.target_task')} htmlFor="export-task">
              <Select
                id="export-task"
                value={pickedTaskId || ''}
                disabled={resolving || draftLoadingTaskId !== null || exportBusy !== null}
                onChange={(e) => {
                  const nextId = Number(e.target.value)
                  if (Number.isFinite(nextId) && nextId > 0) {
                    setExportError(null)
                    void selectTaskWithDraft(nextId).then((res) => {
                      if (res.error) setExportError(res.error)
                    })
                  }
                }}
                style={{ minWidth: 220 }}
              >
                {taskCtx.history.map((tk) => (
                  <option key={tk.id} value={tk.id}>
                    #{tk.id} · {t(`ies.task.type_${tk.type}`)}
                  </option>
                ))}
              </Select>
            </FormField>
          ) : null}
          <FormField label={pt('ies.export.lang')} htmlFor="export-lang">
            <Select id="export-lang" value={lang} onChange={(e) => setLang(e.target.value as ExportLang)} style={{ minWidth: 140 }}>
              <option value="zh">{pt('ies.export.lang_zh')}</option>
              <option value="en">{pt('ies.export.lang_en')}</option>
            </Select>
          </FormField>
          <Button
            icon="download"
            onClick={() => void exportExcel()}
            loading={exportBusy === 'excel'}
            disabled={excelDisabled}
          >
            {pt('ies.export.excel_btn')}
          </Button>
          {resolving ? <Spinner size="sm" /> : null}
        </div>
        {excelReady ? (
          <p className="ies-text-note ies-mono" style={{ marginTop: 'var(--ies-space-2)' }}>
            {pt('ies.export.target_task_option', { task_id: pickedTaskId, package_id: evidence })}
          </p>
        ) : null}
        {!resolving && !excelReady && !resolveError ? (
          <div style={{ marginTop: 'var(--ies-space-3)' }}>
            <Alert variant="warning">
              {explicitBlocked ? pt('ies.export.selected_unfinished') : pt('ies.export.no_result')}
            </Alert>
          </div>
        ) : null}
      </Card>

      {/* 完整项目包导出 */}
      <Card title={pt('ies.export.package')}>
        <p style={{ fontSize: 'var(--ies-fs-sm)', color: 'var(--ies-color-text-secondary)' }}>
          {pt('ies.export.package_desc')}
        </p>
        {!isOwner ? (
          <div style={{ marginTop: 'var(--ies-space-3)' }}>
            <Alert variant="warning">{pt('ies.export.package_owner_only')}</Alert>
          </div>
        ) : null}
        <div className="ies-flex" style={{ marginTop: 'var(--ies-space-3)' }}>
          <Button
            icon="download"
            variant="secondary"
            onClick={() => void exportPackage()}
            loading={exportBusy === 'package'}
            disabled={!isOwner || exportBusy !== null}
          >
            {pt('ies.export.package_btn')}
          </Button>
        </div>
      </Card>
      </div>
    </div>
  )
}
