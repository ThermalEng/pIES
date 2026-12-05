/**
 * 结果分析页共享只读展示组件与纯辅助函数（不重算业务值）。
 */

import { Alert, Badge } from '../../components/ui'
import { translate, useI18n } from '../../i18n'
import { formatCo2, formatMoney, formatNumber, formatPercent } from '../../lib/format'
import type {
  Currency,
  FinancialAbsence,
  FinancialEvaluationBlock,
  MetricValue,
  TaskOutcome,
} from '../../types'
import { paginateItems } from './chartMappers'

export type IrrStatusKey =
  | 'unique'
  | 'no_solution'
  | 'multiple'
  | 'degenerate'
  | 'out_of_domain'
  | 'numeric_failure'

export const DEFAULT_PAGE_SIZE = 20

/** 封存 evaluation.irr_status → 徽章键(唯一权威映射, 摘要与封存卡共用)。 */
export function irrStatusToKey(irrStatus: string): IrrStatusKey | null {
  return irrStatus === 'normal'
    ? 'unique'
    : irrStatus === 'no_solution' ||
        irrStatus === 'multiple' ||
        irrStatus === 'degenerate' ||
        irrStatus === 'out_of_domain' ||
        irrStatus === 'numeric_failure'
      ? (irrStatus as IrrStatusKey)
      : null
}

export function pickMetrics(
  metrics: Record<string, MetricValue> | null,
  patterns: RegExp[],
): MetricValue[] {
  if (!metrics) return []
  return Object.entries(metrics)
    .filter(([id]) => patterns.some((re) => re.test(id)))
    .map(([, m]) => m)
}

export function findMetric(
  metrics: Record<string, MetricValue> | null,
  patterns: RegExp[],
): MetricValue | null {
  if (!metrics) return null
  const hit = Object.entries(metrics).find(([id]) => patterns.some((re) => re.test(id)))
  return hit ? hit[1] : null
}

/** 指标数值格式化(金额/CO2/百分比特殊处理,其余按数值 + 单位)。 */
export function formatMetricValue(m: MetricValue, currency: Currency): string {
  if (m.value === null || m.value === undefined || Number.isNaN(m.value)) return '—'
  const unit = (m.unit ?? '').toLowerCase()
  if (unit.includes('cny') || unit.includes('usd') || unit.includes('¥') || unit.includes('$')) {
    return formatMoney(m.value, currency)
  }
  if (unit.includes('co2') || unit.includes('co₂') || unit.includes('tco2')) {
    return formatCo2(m.value)
  }
  if (unit === '%' || unit === 'percent' || unit === 'pct') {
    return formatPercent(m.value / 100)
  }
  return `${formatNumber(m.value, { digits: 2 })}${m.unit ? ` ${m.unit}` : ''}`
}

/** 指标表(名称 / 数值)。 */
export function MetricTable({ metrics, currency }: { metrics: MetricValue[]; currency: Currency }) {
  return (
    <table className="ies-metric-table">
      <tbody>
        {metrics.map((m) => (
          <tr key={m.id}>
            <td>{translate(m.label_key)}</td>
            <td>{formatMetricValue(m, currency)}</td>
          </tr>
        ))}
      </tbody>
    </table>
  )
}

/** 财务指标组:IRR 状态 + 关键指标。 */
export function MetricGroup({
  metrics,
  currency,
  labels,
  irrKey,
}: {
  metrics: MetricValue[]
  currency: Currency
  labels: { irr: string; irrStatus: string }
  irrKey: IrrStatusKey | null
}) {
  const { t } = useI18n()
  const irrMetric = metrics.find((m) => /irr/i.test(m.id) && !/status/i.test(m.id)) ?? null
  const others = metrics.filter((m) => m !== irrMetric)
  return (
    <>
      <dl className="ies-kv">
        <dt>{labels.irr}</dt>
        <dd>{irrMetric ? formatMetricValue(irrMetric, currency) : '—'}</dd>
        {irrKey ? (
          <>
            <dt>{labels.irrStatus}</dt>
            <dd>
              <Badge
                variant={irrKey === 'unique' ? 'success' : 'warning'}
                icon={irrKey === 'unique' ? 'check' : 'warning'}
                label={t(`ies.result.irr_${irrKey}`)}
              />
            </dd>
          </>
        ) : null}
      </dl>
      {others.length > 0 ? (
        <div style={{ marginTop: 'var(--ies-space-3)' }}>
          <MetricTable metrics={others} currency={currency} />
        </div>
      ) : null}
    </>
  )
}

/** 格式化封存财务十进制字符串（展示用千分位与合理精度，绝不修改原始封存值）。 */
export function formatSealedDecimal(
  raw: string | number | null | undefined,
  maxDigits = 2,
): string {
  if (raw === null || raw === undefined || raw === '') return '—'
  const n = typeof raw === 'number' ? raw : Number(String(raw).trim())
  if (!Number.isFinite(n)) return String(raw)
  return formatNumber(n, { digits: maxDigits })
}

/** 格式化封存财务价格口径。 */
export function formatPriceBasis(
  basis: string | null | undefined,
  t: (key: string) => string,
): string {
  if (basis === 'tax_inclusive') return t('ies.result.price_basis_tax_inclusive')
  if (basis === 'tax_exclusive') return t('ies.result.price_basis_tax_exclusive')
  return basis ?? '—'
}

/** 格式化封存财务评价视角（原样尊重插件声明，不写死为“项目投资收益”）。 */
export function formatFinancialPerspective(
  perspective: string | null | undefined,
  description: string | null | undefined,
  t: (key: string) => string,
): string {
  if (!perspective) return '—'
  const base =
    perspective === 'project'
      ? `${t('ies.result.fin_perspective_project')} (project)`
      : perspective === 'equity'
        ? `${t('ies.result.fin_perspective_equity')} (equity)`
        : perspective
  return description ? `${base} — ${description}` : base
}

/** 按声明评价视角生成 IRR 指标标签（project/equity/插件自定义视角）。 */
export function financialIrrLabel(
  perspective: string | null | undefined,
  t: (key: string) => string,
): string {
  if (perspective === 'project') return t('ies.result.irr_project')
  if (perspective === 'equity') return t('ies.result.irr_equity')
  if (perspective) return `${perspective} IRR`
  return t('ies.result.irr_generic')
}

/** 已封存财务评价头与核心四指标（核心 KPI 采用 4 列网格卡片，仍保持 <dl>/<dt>/<dd> 语义结构）。 */
export function SealedFinancialCore({
  fin,
  compact = false,
}: {
  fin: FinancialEvaluationBlock
  /** 总览页精简模式：仅呈现 4 列核心 KPI 卡片与精简口径条，完整明细留给财务标签页。 */
  compact?: boolean
}) {
  const { t } = useI18n()
  const ev = fin?.evaluation
  if (!ev) return null
  const irrKey = irrStatusToKey(ev.irr_status)
  const staticPb = { value: ev.static_payback, status: ev.static_status }
  const dynamicPb = { value: ev.dynamic_payback, status: ev.dynamic_status }
  const perspectiveLabel = formatFinancialPerspective(
    fin.perspective,
    fin.perspective_description,
    t,
  )
  const irrLabel = financialIrrLabel(fin.perspective, t)
  const discountDisplay =
    fin.discount_rate === null || fin.discount_rate === undefined
      ? '—'
      : Number.isFinite(fin.discount_rate)
        ? formatPercent(fin.discount_rate)
        : String(fin.discount_rate)
  const npvRaw = ev.npv === null || ev.npv === undefined ? '' : `${ev.npv} ${ev.npv_unit ?? ''}`.trim()
  const constructionRaw =
    fin.construction_total === null || fin.construction_total === undefined
      ? ''
      : `${fin.construction_total} ${fin.construction_total_unit ?? ''}`.trim()
  const irrDisplay =
    ev.irr === null || ev.irr === undefined
      ? '—'
      : Number.isFinite(ev.irr)
        ? formatPercent(ev.irr)
        : String(ev.irr)

  return (
    <>
      <div className="ies-kpi-grid" role="region" aria-label={t('ies.result.fin_metrics')}>
        <dl className="ies-kpi">
          <dt>NPV</dt>
          <dd title={npvRaw}>
            {formatSealedDecimal(ev.npv, 2)}
            {ev.npv_unit ? <span className="ies-kpi__unit">{ev.npv_unit}</span> : null}
          </dd>
        </dl>
        <dl className="ies-kpi">
          <dt>{irrLabel}</dt>
          <dd title={ev.irr === null || ev.irr === undefined ? '' : String(ev.irr)}>{irrDisplay}</dd>
          <div style={{ marginTop: 2 }}>
            {irrKey ? (
              <Badge
                variant={irrKey === 'unique' ? 'success' : 'warning'}
                icon={irrKey === 'unique' ? 'check' : 'warning'}
                label={t(`ies.result.irr_${irrKey}`)}
              />
            ) : (
              <span className="ies-kpi__sub">—</span>
            )}
          </div>
          {irrKey && irrKey !== 'unique' ? (
            <p className="ies-kpi__explain">{t(`ies.result.irr_explain_${irrKey}`)}</p>
          ) : null}
        </dl>
        <dl className="ies-kpi">
          <dt>{t('ies.result.fin_payback_static')}</dt>
          <dd title={staticPb.value === null || staticPb.value === undefined ? '' : String(staticPb.value)}>
            {staticPb.value !== null && staticPb.value !== undefined ? (
              <>
                {formatSealedDecimal(staticPb.value, 2)}
                <span className="ies-kpi__unit">{t('ies.result.fin_year_unit')}</span>
              </>
            ) : (
              '—'
            )}
          </dd>
          <span className="ies-kpi__sub">
            {staticPb.status ? t(`ies.result.fin_pb_${staticPb.status}`) : '—'}
          </span>
        </dl>
        <dl className="ies-kpi">
          <dt>{t('ies.result.fin_payback_dynamic')}</dt>
          <dd title={dynamicPb.value === null || dynamicPb.value === undefined ? '' : String(dynamicPb.value)}>
            {dynamicPb.value !== null && dynamicPb.value !== undefined ? (
              <>
                {formatSealedDecimal(dynamicPb.value, 2)}
                <span className="ies-kpi__unit">{t('ies.result.fin_year_unit')}</span>
              </>
            ) : (
              '—'
            )}
          </dd>
          <span className="ies-kpi__sub">
            {dynamicPb.status ? t(`ies.result.fin_pb_${dynamicPb.status}`) : '—'}
          </span>
        </dl>
      </div>

      <dl className="ies-fin-meta">
        {fin.perspective ? (
          <div className="ies-fin-meta__item">
            <dt>{t('ies.result.fin_perspective')}</dt>
            <dd>{perspectiveLabel}</dd>
          </div>
        ) : null}
        <div className="ies-fin-meta__item">
          <dt>{t('ies.result.fin_construction_total')}</dt>
          <dd title={constructionRaw}>
            {formatSealedDecimal(fin.construction_total, 2)} {fin.construction_total_unit}
          </dd>
        </div>
        <div className="ies-fin-meta__item">
          <dt>{t('ies.result.fin_discount')}</dt>
          <dd title={fin.discount_rate === null || fin.discount_rate === undefined ? '' : String(fin.discount_rate)}>
            {discountDisplay}
          </dd>
        </div>
        <div className="ies-fin-meta__item">
          <dt>{t('ies.result.fin_basis')}</dt>
          <dd title={`${fin.price_basis} / ${t('ies.result.fin_base_year')}: ${fin.base_year}`}>
            {formatPriceBasis(fin.price_basis, t)} · {t('ies.result.fin_base_year')}: {fin.base_year}
          </dd>
        </div>
        {!compact ? (
          <>
            <div className="ies-fin-meta__item">
              <dt>{t('ies.result.fin_e')}</dt>
              <dd>{fin.evaluation_years}</dd>
            </div>
            <div className="ies-fin-meta__item">
              <dt>{t('ies.result.fin_k')}</dt>
              <dd>{fin.construction_period}</dd>
            </div>
            <div className="ies-fin-meta__item">
              <dt>{t('ies.result.fin_n')}</dt>
              <dd>{fin.operation_years}</dd>
            </div>
          </>
        ) : null}
      </dl>

      {!compact ? (
        <p className="ies-text-note" style={{ marginTop: 'var(--ies-space-2)' }}>
          {t('ies.result.fin_axis_note')}
        </p>
      ) : null}
    </>
  )
}

/** 财务评价缺块统一提示组件(供总览/财务/税务共享, 不重算、不猜测)。 */
export function FinancialAbsenceAlert({
  finAbsence,
  outcome,
}: {
  finAbsence: FinancialAbsence
  outcome: TaskOutcome | null
}) {
  const { t } = useI18n()
  if (!finAbsence) return null
  const text =
    finAbsence === 'outcome_not_normal'
      ? t('ies.result.fin_absence_outcome_not_normal', { outcome: outcome ?? '—' })
      : finAbsence === 'evaluators_empty'
        ? t('ies.result.fin_absence_evaluators_empty')
        : finAbsence === 'evaluator_failed'
          ? t('ies.result.fin_absence_evaluator_failed')
          : finAbsence === 'solution_not_requested'
            ? t('ies.result.fin_absence_solution_not_requested')
            : t('ies.result.fin_absence_missing_unknown')
  return (
    <div className="ies-section">
      <Alert variant={finAbsence === 'evaluator_failed' ? 'error' : 'warning'}>{text}</Alert>
    </div>
  )
}

/** 格式化评价器错误诊断详情(兼容字符串与结构化对象，避免 React 渲染对象崩溃)。 */
export function formatEvaluatorDetail(detail: unknown): string | null {
  if (detail === undefined || detail === null || detail === '') return null
  return typeof detail === 'string' ? detail : JSON.stringify(detail)
}

/** 通用静态数组分页辅助，确保所有组件共用一致默认页大小与边界裁剪。 */
export function slicePage<T>(items: readonly T[], page: number, pageSize = DEFAULT_PAGE_SIZE) {
  return paginateItems(items, page, pageSize)
}
