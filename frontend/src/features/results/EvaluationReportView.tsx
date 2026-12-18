/**
 * 自描述第三方评价器报告块（ies.evaluation-report@1.0.0）通用渲染组件。
 * 严格消费后端/插件声明的 metrics / charts / tables，不重算业务指标。
 */

import { BarChart, CategoryLineChart, ScatterChart } from '../../components/charts'
import type { CategorySeries, ScatterPoint } from '../../components/charts'
import { Alert, Table, TBody, TD, TH, THead, TR } from '../../components/ui'
import { useI18n } from '../../i18n'
import { isLocalizedTextMap, resolveLocalizedText } from '../../shared/localizedText'
import type { LocalizedTextValue } from '../../shared/localizedText'
import type { EvaluationReportBlock } from '../../types'

const REPORT_COLORS = [
  'var(--ies-viz-1)',
  'var(--ies-viz-2)',
  'var(--ies-viz-3)',
  'var(--ies-viz-4)',
  'var(--ies-viz-5)',
  'var(--ies-viz-6)',
]

interface RawReportChart {
  id: string
  title: LocalizedTextValue
  x_label: LocalizedTextValue
  y_label: LocalizedTextValue
  y_unit: string
  x_unit?: string | null
  chart_type?: 'line' | 'bar' | 'area' | 'scatter'
  x_values?: Array<string | number>
  series: Array<{
    id: string
    label: LocalizedTextValue
    unit?: string | null
    values: Array<number | null>
  }>
}

interface RawReportTable {
  id: string
  title: LocalizedTextValue
  columns: Array<{ id: string; label: LocalizedTextValue; unit?: string | null }>
  rows: Array<Array<string | number | boolean | null | LocalizedTextValue>>
}

function formatCell(val: unknown, locale: 'zh' | 'en'): string {
  if (val === null || val === undefined) return '—'
  if (isLocalizedTextMap(val)) return resolveLocalizedText(val, locale, '—')
  if (typeof val === 'object') return JSON.stringify(val)
  return String(val)
}

export function EvaluationReportSection({ reports }: { reports: EvaluationReportBlock[] }) {
  const { t, locale } = useI18n()
  const validReports = reports ?? []
  if (validReports.length === 0) return null

  return (
    <div className="ies-stack">
      {validReports.map((rep, repIdx) => {
        const repMetrics = (rep.metrics ?? []) as Array<Record<string, unknown>>
        const repCharts = (rep.charts ?? []) as unknown as RawReportChart[]
        const repTables = (rep.tables ?? []) as unknown as RawReportTable[]
        const titleText = resolveLocalizedText(rep.title, locale, rep.evaluator)
        const resolvedSummary = resolveLocalizedText(rep.summary, locale)
        const summaryText = resolvedSummary || null

        return (
          <div
            key={`${String(rep.evaluator ?? repIdx)}-${repIdx}`}
            className="ies-stack"
            data-eval-report={rep.evaluator}
          >
            <div>
              <h3 className="ies-section-subtitle">
                {titleText}{' '}
                <span className="ies-text-note">
                  ({rep.evaluator} · {rep.schema}@{rep.schema_version})
                </span>
              </h3>
              {summaryText ? (
                <p className="ies-text-secondary" style={{ marginTop: 'var(--ies-space-1)' }}>
                  {summaryText}
                </p>
              ) : null}
            </div>

            {repMetrics.length > 0 ? (
              <dl className="ies-kv">
                {repMetrics.map((m, idx) => {
                  const fallbackLabel = String(m.id ?? idx)
                  const labelText = resolveLocalizedText(m.label, locale, fallbackLabel)
                  return (
                    <span key={`${idx}-${String(m.id ?? '')}`} style={{ display: 'contents' }}>
                      <dt>{labelText}</dt>
                      <dd>
                        {formatCell(m.value, locale)}
                        {m.unit ? ` ${String(m.unit)}` : ''}
                      </dd>
                    </span>
                  )
                })}
              </dl>
            ) : null}

            {repCharts.map((chart, cIdx) => {
              const rawSeries = chart.series ?? []
              if (rawSeries.length === 0) return null
              const chartTitle = resolveLocalizedText(chart.title, locale, String(chart.id ?? cIdx))
              const rawXLabel = resolveLocalizedText(chart.x_label, locale)
              const rawYLabel = resolveLocalizedText(chart.y_label, locale)
              const maxLen = Math.max(
                Array.isArray(chart.x_values) ? chart.x_values.length : 0,
                ...rawSeries.map((s) => (Array.isArray(s.values) ? s.values.length : 0)),
              )
              if (maxLen === 0) return null
              const categories =
                Array.isArray(chart.x_values) && chart.x_values.length > 0
                  ? chart.x_values.map((v) => String(v))
                  : Array.from({ length: maxLen }, (_, i) => String(i))
              const numericXValues =
                Array.isArray(chart.x_values) &&
                chart.x_values.length === maxLen &&
                chart.x_values.every((v) => typeof v === 'number' && Number.isFinite(v))
                  ? (chart.x_values as number[])
                  : undefined
              const series: CategorySeries[] = rawSeries.map((s, sIdx) => {
                const vals = Array.isArray(s.values)
                  ? s.values.map((v) => (typeof v === 'number' && Number.isFinite(v) ? v : null))
                  : []
                const seriesLabel = resolveLocalizedText(s.label, locale, String(s.id ?? sIdx))
                return {
                  key: String(s.id ?? sIdx),
                  label: s.unit ? `${seriesLabel} (${s.unit})` : seriesLabel,
                  color: REPORT_COLORS[sIdx % REPORT_COLORS.length],
                  values: vals,
                  rawValues: vals.map((v) => (v === null ? null : String(v))),
                }
              })
              const xAxisLabel = chart.x_unit ? `${rawXLabel} (${chart.x_unit})` : rawXLabel
              const yAxisLabel = chart.y_unit ? `${rawYLabel} (${chart.y_unit})` : rawYLabel
              const chartType = chart.chart_type ?? 'line'

              if (chartType === 'scatter') {
                const points: ScatterPoint[] = []
                for (let sIdx = 0; sIdx < rawSeries.length; sIdx += 1) {
                  const s = rawSeries[sIdx]
                  const seriesLabel = resolveLocalizedText(s.label, locale, String(s.id ?? sIdx))
                  const vals = Array.isArray(s.values) ? s.values : []
                  for (let i = 0; i < vals.length; i += 1) {
                    const yVal = vals[i]
                    if (typeof yVal !== 'number' || !Number.isFinite(yVal)) continue
                    const rawX = Array.isArray(chart.x_values) ? chart.x_values[i] : i
                    const parsedX = typeof rawX === 'number' ? rawX : Number(rawX)
                    const xVal = Number.isFinite(parsedX) ? parsedX : i
                    points.push({
                      id: `${String(s.id ?? sIdx)}-${i}`,
                      x: xVal,
                      y: yVal,
                      label: `${seriesLabel} (${xVal}, ${yVal})`,
                      color: REPORT_COLORS[sIdx % REPORT_COLORS.length],
                    })
                  }
                }
                return (
                  <div key={`${chart.id ?? cIdx}`} className="ies-section">
                    <h4 className="ies-section-subtitle">{chartTitle}</h4>
                    <ScatterChart
                      points={points}
                      ariaLabel={chartTitle}
                      xLabel={xAxisLabel}
                      yLabel={yAxisLabel}
                    />
                  </div>
                )
              }

              if (chartType !== 'bar' && chartType !== 'line' && chartType !== 'area') {
                return (
                  <div key={`${chart.id ?? cIdx}`} className="ies-section">
                    <h4 className="ies-section-subtitle">{chartTitle}</h4>
                    <Alert variant="info" title={`Unsupported chart_type: ${String(chartType)}`} />
                  </div>
                )
              }

              return (
                <div key={`${chart.id ?? cIdx}`} className="ies-section">
                  <h4 className="ies-section-subtitle">{chartTitle}</h4>
                  {chartType === 'bar' ? (
                    <BarChart
                      categories={categories}
                      series={series}
                      ariaLabel={chartTitle}
                      xLabel={xAxisLabel}
                      yLabel={yAxisLabel}
                      unit={chart.y_unit}
                      hoverHint={t('ies.result.chart_hover_hint')}
                    />
                  ) : (
                    <CategoryLineChart
                      categories={categories}
                      xValues={numericXValues}
                      series={series}
                      ariaLabel={chartTitle}
                      xLabel={xAxisLabel}
                      yLabel={yAxisLabel}
                      unit={chart.y_unit}
                      fillArea={chartType === 'area'}
                      showAllLabel={t('ies.result.show_all_series')}
                      hoverHint={t('ies.result.chart_hover_hint')}
                    />
                  )}
                </div>
              )
            })}

            {repTables.map((tbl, tIdx) => {
              const cols = tbl.columns ?? []
              const rows = Array.isArray(tbl.rows) ? tbl.rows : []
              if (cols.length === 0) return null
              const tableTitle = resolveLocalizedText(tbl.title, locale, String(tbl.id ?? tIdx))
              return (
                <div key={`${tbl.id ?? tIdx}`} className="ies-section">
                  <h4 className="ies-section-subtitle">{tableTitle}</h4>
                  <Table aria-label={tableTitle}>
                    <THead>
                      <TR>
                        {cols.map((col, colIdx) => {
                          const colLabel = resolveLocalizedText(col.label, locale, String(col.id ?? colIdx))
                          return (
                            <TH key={col.id ?? colIdx}>
                              {colLabel}
                              {col.unit ? ` (${col.unit})` : ''}
                            </TH>
                          )
                        })}
                      </TR>
                    </THead>
                    <TBody>
                      {rows.map((row, rIdx) => {
                        const cells = Array.isArray(row) ? row : []
                        return (
                          <TR key={rIdx}>
                            {cols.map((col, colIdx) => (
                              <TD key={`${rIdx}-${col.id ?? colIdx}`}>{formatCell(cells[colIdx], locale)}</TD>
                            ))}
                          </TR>
                        )
                      })}
                    </TBody>
                  </Table>
                </div>
              )
            })}
          </div>
        )
      })}
    </div>
  )
}
