/**
 * 诊断列表组件(数据上传质量诊断 / 配置校验诊断共用)。
 *
 * - 按严重度分组展示:阻断/错误(红色)优先,随后警告,最后信息;
 * - 每条显示:严重度徽章 + 诊断代码 + 文案(message_key 渲染) + 位置
 *   (对象类型/字段/行,设计输入 §8.3"给出字段、位置、错误代码和修复建议")
 *   + 修复建议(fix_hint_key);
 * - 位置渲染可定位到配置项(ConfigPage)或数据集字段/行(DataPage)。
 */

import type { ReactNode } from 'react'
import { Link } from 'react-router-dom'

import { translate, translateDiagnostic, useI18n } from '../i18n'
import { pt } from '../i18n/pageMessages'
import type { Diagnostic, DiagnosticLocation, Severity } from '../types'
import { SeverityBadge } from './ui'

const SEVERITY_ORDER: readonly Severity[] = ['blocking', 'error', 'warning', 'info']

export interface DiagnosticDeviceSnapshot {
  construction?: Array<{ id?: string }>
  maintenance?: Array<{ id?: string; kind?: string }>
  equations?: { relations?: Array<{ id?: string }> }
}

export interface DiagnosticDisplayContext {
  planningVariables?: Array<{ name: string }>
  planningConstraints?: Array<{ name: string; label?: string; group?: string }>
  devicesById?: Record<string, DiagnosticDeviceSnapshot>
}

export interface DiagnosticsListProps {
  diagnostics: Diagnostic[]
  /** 空列表时的占位文案(缺省 ies.diag.no_diagnostics)。 */
  emptyText?: string
  /** 列表前附加说明(如来源标注)。 */
  note?: ReactNode
  /** 可选：根据诊断位置返回工作台定位跳转链接。 */
  locateHref?: (diag: Diagnostic) => string | null
  /** 可选：活跃草稿/设备快照，用于将内部 ID 或数组下标反查为界面动态显示编号。 */
  displayContext?: DiagnosticDisplayContext
}

/** 对象类型文案:优先本地化键,缺失回退原始键名。 */
function objectTypeLabel(objectType: string): string {
  const key = `ies.diag.loc.${objectType}`
  const label = pt(key)
  return label === key ? objectType : label
}

function maintenanceKindLabel(kind: string | undefined, isEn: boolean): string {
  if (kind === 'annual_constant') return isEn ? 'Annual Fixed O&M' : '年度固定维护'
  if (kind === 'annual_series') return isEn ? 'Scheduled Overhaul' : '指定年大修维护'
  if (kind === 'interface_flow') return isEn ? 'Flow-based O&M' : '按流量变动维护'
  return isEn ? 'Maintenance' : '维护费'
}

/** 将后端 location.field 反查为界面实际显示编号（保留旧 ID / 按维护费 kind 独立计数）。 */
export function formatDiagnosticFieldLabel(
  field: string,
  objectId: string | null | undefined,
  ctx?: DiagnosticDisplayContext,
  locale?: string,
): string {
  const isEn = locale === 'en' || locale === 'en-US'
  if (field === 'planning.objective' || field.startsWith('planning.objective.')) {
    return isEn ? 'Planning Objective' : '规划目标'
  }
  const varMatch = /^planning\.variables\.([^.\[]+)/.exec(field)
  if (varMatch) {
    const varId = varMatch[1]
    const idx = ctx?.planningVariables?.findIndex((v) => v.name === varId) ?? -1
    const base = isEn ? 'Optimization Scale' : '待优化规模'
    return idx >= 0 ? `${base} #${idx + 1}` : `${base} #${varId}`
  }
  const conMatch = /^planning\.constraints\.([^.\[]+)/.exec(field)
  if (conMatch) {
    const conId = conMatch[1]
    const list = ctx?.planningConstraints
    if (list) {
      const idx = list.findIndex((c) => c.name === conId)
      if (idx >= 0) {
        const target = list[idx]
        const groupKey = target.group ?? target.label ?? 'constraint'
        let seq = 0
        for (let i = 0; i <= idx; i += 1) {
          if ((list[i].group ?? list[i].label ?? 'constraint') === groupKey) seq += 1
        }
        const label = target.label || (isEn ? 'Constraint' : '规划约束')
        return `${label} #${seq}`
      }
    }
    return isEn ? `Constraint #${conId}` : `规划约束 #${conId}`
  }

  const devPrefixMatch = /(?:^|\.)devices\.([^.\[]+)\./.exec(field)
  const devId = devPrefixMatch?.[1] ?? (objectId ? String(objectId) : undefined)
  const devSnap = devId ? ctx?.devicesById?.[devId] : undefined

  const consMatch = /(?:^|\.)construction(?:\[(\d+)\]|\.([^.\[]+))/.exec(field)
  if (consMatch) {
    const label = isEn ? 'Construction Cost' : '建设费'
    if (consMatch[1] !== undefined) {
      const i = Number(consMatch[1])
      return `${label} #${i + 1}`
    }
    const itemId = consMatch[2]
    const idx = devSnap?.construction?.findIndex((item) => item.id === itemId) ?? -1
    return idx >= 0 ? `${label} #${idx + 1}` : `${label} #${itemId}`
  }

  const maintMatch = /(?:^|\.)maintenance(?:\[(\d+)\]|\.([^.\[]+))/.exec(field)
  if (maintMatch) {
    const items = devSnap?.maintenance
    let idx = -1
    if (maintMatch[1] !== undefined) {
      idx = Number(maintMatch[1])
    } else if (maintMatch[2] !== undefined && items) {
      idx = items.findIndex((item) => item.id === maintMatch[2])
    }
    if (items && idx >= 0 && idx < items.length) {
      const kind = items[idx].kind
      let seq = 0
      for (let i = 0; i <= idx; i += 1) {
        if (items[i].kind === kind) seq += 1
      }
      return `${maintenanceKindLabel(kind, isEn)} #${seq}`
    }
    const fallback = isEn ? 'Maintenance' : '维护费'
    if (maintMatch[1] !== undefined) return `${fallback} #${Number(maintMatch[1]) + 1}`
    return `${fallback} #${maintMatch[2]}`
  }

  const relMatch = /(?:^|\.)equations\.relations(?:\[(\d+)\]|\.([^.\[]+))/.exec(field)
  if (relMatch) {
    const label = isEn ? 'Equation' : '技术方程'
    if (relMatch[1] !== undefined) return `${label} #${Number(relMatch[1]) + 1}`
    const relId = relMatch[2]
    const idx = devSnap?.equations?.relations?.findIndex((r) => r.id === relId) ?? -1
    return idx >= 0 ? `${label} #${idx + 1}` : `${label} #${relId}`
  }

  return field
}

/** 位置文案:对象类型 · 字段 · 行(支持 number 或 number[])。 */
export function diagnosticLocationText(
  loc: DiagnosticLocation | null,
  ctx?: DiagnosticDisplayContext,
  locale?: string,
): string | null {
  if (!loc) return null
  const parts: string[] = []
  if (loc.object_type) parts.push(objectTypeLabel(loc.object_type))
  if (loc.object_id && loc.object_type !== 'config') parts.push(`#${loc.object_id}`)
  if (loc.field) {
    const displayField = formatDiagnosticFieldLabel(loc.field, loc.object_id, ctx, locale)
    parts.push(`${pt('ies.diag.field')}: ${displayField}`)
  }
  if (loc.row !== null && loc.row !== undefined) {
    const rows = Array.isArray(loc.row) ? loc.row.join(', ') : String(loc.row)
    parts.push(`${pt('ies.diag.rows')}: ${rows}`)
  }
  return parts.length > 0 ? `${pt('ies.diag.location')}: ${parts.join(' · ')}` : null
}

function DiagnosticItem({
  diag,
  href,
  displayContext,
  locale,
}: {
  diag: Diagnostic
  href: string | null
  displayContext?: DiagnosticDisplayContext
  locale?: string
}) {
  const loc = diagnosticLocationText(diag.location, displayContext, locale)
  return (
    <li className="ies-diagnostics__item">
      <div className="ies-diagnostics__head">
        <SeverityBadge severity={diag.severity} />
        <span className="ies-diagnostics__code">{diag.code}</span>
        {diag.source ? <span className="ies-diagnostics__source">{diag.source}</span> : null}
        {href ? (
          <Link to={href} className="ies-btn ies-btn--secondary ies-btn--sm ies-diagnostics__locate">
            {pt('ies.validation.locate_issue')}
          </Link>
        ) : null}
      </div>
      <p className="ies-diagnostics__message">{translateDiagnostic(diag)}</p>
      {loc ? <p className="ies-diagnostics__loc">{loc}</p> : null}
      {diag.fix_hint_key ? (
        <p className="ies-diagnostics__fix">
          {pt('ies.diag.fix_hint')}:{' '}
          {diag.code === 'CONN-NODE-001' && diag.location?.field === 'incoming'
            ? translate('ies.fix.conn.node_no_incoming', diag.params)
            : translate(diag.fix_hint_key, diag.params)}
        </p>
      ) : null}
    </li>
  )
}

/** 按严重度分组的诊断列表。 */
export function DiagnosticsList({
  diagnostics,
  emptyText,
  note,
  locateHref,
  displayContext,
}: DiagnosticsListProps) {
  const { t, locale } = useI18n()
  const active = diagnostics.filter((d) => !d.suppressed)
  if (active.length === 0) {
    return (
      <div className="ies-diagnostics">
        {note}
        <p className="ies-diagnostics__empty">{emptyText ?? pt('ies.diag.no_diagnostics')}</p>
      </div>
    )
  }
  const groups = SEVERITY_ORDER.map((severity) => ({
    severity,
    items: active.filter((d) => d.severity === severity),
  })).filter((g) => g.items.length > 0)
  return (
    <div className="ies-diagnostics">
      {note}
      {groups.map((group) => (
        <section
          key={group.severity}
          className={`ies-diagnostics__group ies-diagnostics__group--${group.severity}`}
          aria-label={`${t(`ies.severity.${group.severity}`)} (${group.items.length})`}
        >
          {groups.length > 1 ? (
            <h4 className="ies-diagnostics__group-title">
              <SeverityBadge severity={group.severity} />
              <span className="ies-diagnostics__count">{group.items.length}</span>
            </h4>
          ) : null}
          <ul className="ies-diagnostics__list">
            {group.items.map((diag, idx) => (
              <DiagnosticItem
                key={diag.trace_id ?? `${diag.code}-${diag.occurred_at}-${idx}`}
                diag={diag}
                href={locateHref ? locateHref(diag) : null}
                displayContext={displayContext}
                locale={locale}
              />
            ))}
          </ul>
        </section>
      ))}
    </div>
  )
}
