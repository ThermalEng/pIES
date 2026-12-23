/**
 * 项目校验(ValidationPage):完整预检。
 *
 * - 运行校验:调 features/validation.runValidation(projectId) → {valid, diagnostics};
 *   由诊断严重度推导展示状态(ok / warnings / blocked),阻断时给出
 *   "禁止提交"提示;诊断列表复用 DiagnosticsList(严重度分组、代码、
 *   定位、修复建议),与数据/配置页展示一致。
 * - 财务基准确认入口已随旧形态经济参数移除而暂停(0.12-A1): 确认假设须由
 *   后续独立评价输入流程显式提供, 不再由计算配置派生默认值; 后端
 *   baseline-confirm 接口保留, 待评价输入切片恢复显式确认 UI。
 * - 错误处理:API 错误经 translateError 渲染为诊断文案(Alert)。
 * - 可访问性:所有操作均为原生 button/select,Tab+Enter 可达,
 *   状态徽章同时以文字 + 图标 + 形状编码。
 *
 * 挂载方式:工作台子路由 /projects/:id/validation(见 WorkbenchPage)。
 */

import { useCallback, useState } from 'react'
import { Link } from 'react-router-dom'

import { getPlanningConfig } from '../features/config'
import { constraintUiLabel, detectConstraintUi } from '../features/config/planningUx'
import { getModel } from '../features/modeling'
import { runValidation as runValidationRequest } from '../features/validation'
import { DiagnosticsList } from '../components/DiagnosticsList'
import type { DiagnosticDeviceSnapshot, DiagnosticDisplayContext } from '../components/DiagnosticsList'
import { Alert, Badge, Button, Card, EmptyState } from '../components/ui'
import type { BadgeVariant, IconName } from '../components/ui'
import { translateError, useI18n } from '../i18n'
import { pt } from '../i18n/pageMessages'
import { formatDateTime } from '../lib/format'
import type { ApiError, Diagnostic, ValidationResult } from '../types'
import { useWorkbench } from './workbench'

/** 校验状态(由诊断严重度推导,与后端 report.status 的 ok/warnings/blocked 对齐)。 */
type ValidationStatus = 'ok' | 'warnings' | 'blocked'

/** 从诊断列表推导校验状态:存在阻断/错误 → blocked;仅警告 → warnings;否则 ok。 */
function deriveStatus(diagnostics: Diagnostic[]): ValidationStatus {
  if (diagnostics.some((d) => d.blocking || d.severity === 'blocking')) return 'blocked'
  if (diagnostics.some((d) => d.severity === 'warning')) return 'warnings'
  return 'ok'
}

/** 校验状态徽章(文字 + 图标双重编码)。 */
function ValidationStatusBadge({ status }: { status: ValidationStatus }) {
  useI18n() // 订阅语言切换,pt() 随全局表联动
  const map: Record<ValidationStatus, { variant: BadgeVariant; icon: IconName }> = {
    ok: { variant: 'success', icon: 'check' },
    warnings: { variant: 'warning', icon: 'warning' },
    blocked: { variant: 'danger', icon: 'stop' },
  }
  const cfg = map[status]
  return <Badge label={pt(`ies.validation.status_${status}`)} variant={cfg.variant} icon={cfg.icon} />
}

export default function ValidationPage() {
  const { locale } = useI18n() // 订阅语言切换,pt() 随全局表联动
  const zh = locale === 'zh'
  const { projectId, project, currentVersion } = useWorkbench()

  // -------------------------------------------------------------------------
  // 数据状态
  // -------------------------------------------------------------------------
  const [result, setResult] = useState<ValidationResult | null>(null)
  const [displayContext, setDisplayContext] = useState<DiagnosticDisplayContext | undefined>(undefined)
  const [status, setStatus] = useState<ValidationStatus | null>(null)
  const [checkedAt, setCheckedAt] = useState<string | null>(null)
  const [running, setRunning] = useState(false)
  const [runError, setRunError] = useState<string | null>(null)

  // -------------------------------------------------------------------------
  // 动作
  // -------------------------------------------------------------------------

  /** 运行完整预检(模型/数据/配置/就绪)。 */
  const runValidation = useCallback(async () => {
    setRunning(true)
    setRunError(null)
    try {
      const [res, modelRes, planningRes] = await Promise.all([
        runValidationRequest(projectId),
        getModel(projectId).catch(() => null),
        getPlanningConfig(projectId).catch(() => null),
      ])
      const devicesById: Record<string, DiagnosticDeviceSnapshot> = {}
      if (modelRes?.model?.devices) {
        for (const dev of modelRes.model.devices) {
          const rawRels = Array.isArray(dev.equations?.relations) ? dev.equations.relations : undefined
          const snap: DiagnosticDeviceSnapshot = {
            construction: dev.economics?.construction,
            maintenance: dev.economics?.maintenance,
            equations: rawRels
              ? {
                  relations: rawRels.map((r) => ({
                    id: r && typeof r === 'object' && typeof (r as Record<string, unknown>).id === 'string'
                      ? String((r as Record<string, unknown>).id)
                      : undefined,
                  })),
                }
              : undefined,
          }
          if (dev.ref) devicesById[dev.ref] = snap
          if (dev.name) devicesById[dev.name] = snap
        }
      }
      const planningConfig = planningRes?.planning_config
      const varNames = Object.keys(planningConfig?.variables ?? {})
      const varSet = new Set(varNames)
      const varUnits = new Map(
        Object.entries(planningConfig?.variables ?? {}).map(([k, v]) => [k, v.unit ?? '']),
      )
      const projectCurrency = project?.currency || 'CNY'
      const nextCtx: DiagnosticDisplayContext = {
        devicesById,
        planningVariables: varNames.map((name) => ({ name })),
        planningConstraints: Object.entries(planningConfig?.constraints ?? {}).map(([name, c]) => {
          const parsed = detectConstraintUi(
            c.type,
            c.expression,
            c.references,
            varSet,
            projectCurrency,
            modelRes?.model?.devices,
            varUnits,
          )
          return {
            name,
            group: parsed.uiKind,
            label: constraintUiLabel(parsed.uiKind, zh),
          }
        }),
      }
      setDisplayContext(nextCtx)
      setResult(res)
      setStatus(deriveStatus(res.diagnostics))
      setCheckedAt(new Date().toISOString())
    } catch (err) {
      setRunError(translateError(err as ApiError))
    } finally {
      setRunning(false)
    }
  }, [projectId, project?.currency, zh])

  const locateDiagnosticHref = useCallback(
    (diag: Diagnostic): string | null => {
      const objType = diag.location?.object_type
      if (!objType) return null
      if (objType === 'device' || objType === 'connection' || objType === 'model' || objType === 'tariff' || objType === 'binding' || objType === 'economic_binding' || objType === 'economics') {
        return `/projects/${projectId}/model`
      }
      if (objType === 'dataset' || objType === 'timeseries' || objType === 'data') {
        return `/projects/${projectId}/data`
      }
      if (objType === 'config' || objType === 'calc_config') {
        return `/projects/${projectId}/config`
      }
      if (objType === 'planning') return `/projects/${projectId}/planning`
      if (objType === 'finance') return `/projects/${projectId}/finance`
      return null
    },
    [projectId],
  )

  const blocked = status === 'blocked'
  const canProceed = status === 'ok' || status === 'warnings'
  const blockingCount = result ? result.diagnostics.filter((d) => d.blocking || d.severity === 'blocking').length : 0

  // -------------------------------------------------------------------------
  // 渲染
  // -------------------------------------------------------------------------
  return (
    <div className="ies-stack ies-reading-band">
      <div className="ies-page-header" style={{ marginBottom: 0 }}>
        <div>
          <h2 className="ies-page-title">{pt('ies.validation.title')}</h2>
          <p className="ies-page-subtitle">{pt('ies.validation.subtitle')}</p>
        </div>
        <div className="ies-flex">
          <Button
            variant={canProceed ? 'secondary' : 'primary'}
            icon="check"
            onClick={() => void runValidation()}
            loading={running}
          >
            {running ? pt('ies.validation.running') : pt('ies.validation.run')}
          </Button>
          {canProceed ? (
            <Link className="ies-btn ies-btn--primary ies-btn--md" to={`/projects/${projectId}/tasks`}>
              {pt('ies.validation.goto_tasks')}
            </Link>
          ) : null}
        </div>
      </div>

      {/* 校验结果 */}
      <Card title={pt('ies.validation.result')}>
        {runError ? (
          <Alert variant="error" title={pt('ies.validation.run_failed', { reason: '' })}>
            {runError}
          </Alert>
        ) : result === null || status === null ? (
          <EmptyState
            icon="info"
            title={pt('ies.validation.not_run')}
            description={pt('ies.validation.not_run_hint')}
            action={
              <Button icon="check" onClick={() => void runValidation()} loading={running}>
                {running ? pt('ies.validation.running') : pt('ies.validation.run')}
              </Button>
            }
          />
        ) : (
          <>
            <div className="ies-flex ies-flex--between ies-flex--wrap" style={{ gap: 'var(--ies-space-3)' }}>
              <div className="ies-form-row">
                <ValidationStatusBadge status={status} />
                <span className="ies-badge ies-badge--neutral ies-badge--shape-square ies-mono">
                  <span className="ies-badge__label">
                    {result.diagnostics.length} {pt('ies.validation.diag_count_suffix')}
                  </span>
                </span>
                {currentVersion ? (
                  <span className="ies-text-note ies-mono">
                    {pt('ies.validation.checked_version')}: v{currentVersion.version_no}
                  </span>
                ) : null}
                {checkedAt ? (
                  <span className="ies-text-note ies-mono">
                    {pt('ies.validation.checked_at')}: {formatDateTime(checkedAt)}
                  </span>
                ) : null}
              </div>
            </div>

            {blocked ? (
              <div style={{ marginTop: 'var(--ies-space-3)' }}>
                <Alert variant="error" title={pt('ies.validation.blocked_title', { count: blockingCount })}>
                  {pt('ies.validation.blocked_note')}
                </Alert>
              </div>
            ) : null}
            {status === 'warnings' ? (
              <p className="ies-text-secondary" style={{ marginTop: 'var(--ies-space-2)' }}>
                {pt('ies.validation.warnings_note')}
              </p>
            ) : null}

            <div style={{ marginTop: 'var(--ies-space-3)' }}>
              <DiagnosticsList
                diagnostics={result.diagnostics}
                locateHref={locateDiagnosticHref}
                displayContext={displayContext}
              />
            </div>
          </>
        )}
      </Card>

    </div>
  )
}
