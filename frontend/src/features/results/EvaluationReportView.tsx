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

interface ReferenceLineSpec {
  axis: 'x' | 'y'
  value: number | string
  label?: LocalizedTextValue
  style?: 'solid' | 'dashed' | 'dotted'
}

interface BaselinePointSpec {
  x: number | string
  y: number | string
  label?: LocalizedTextValue
}

interface RawReportChart {
  id: string
  title: LocalizedTextValue
  x_label: LocalizedTextValue
  y_label: LocalizedTextValue
  y_unit: string
  x_unit?: string | null
  chart_type?: 'line' | 'bar' | 'area' | 'scatter' | 'tornado' | 'heatmap'
  x_values?: Array<string | number>
  y_values?: Array<string | number>
  reference_lines?: ReferenceLineSpec[]
  baseline_point?: BaselinePointSpec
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

              if (chartType === 'tornado') {
                const lowSeries = rawSeries[0]
                const highSeries = rawSeries[1]
                const lowVals = Array.isArray(lowSeries?.values) ? lowSeries.values : []
                const highVals = Array.isArray(highSeries?.values) ? highSeries.values : []
                const allNums = [...lowVals, ...highVals].filter(
                  (v): v is number => typeof v === 'number' && Number.isFinite(v),
                )
                const maxAbs = Math.max(1, ...allNums.map((v) => Math.abs(v)))
                const lowLabel = lowSeries
                  ? resolveLocalizedText(lowSeries.label, locale, lowSeries.id)
                  : 'Low'
                const highLabel = highSeries
                  ? resolveLocalizedText(highSeries.label, locale, highSeries.id)
                  : 'High'
                return (
                  <div key={`${chart.id ?? cIdx}`} className="ies-section" data-chart-type="tornado">
                    <h4 className="ies-section-subtitle">{chartTitle}</h4>
                    <div className="ies-stack" style={{ gap: 'var(--ies-space-2)' }}>
                      {categories.map((cat, i) => {
                        const lv = typeof lowVals[i] === 'number' ? lowVals[i] : null
                        const hv = typeof highVals[i] === 'number' ? highVals[i] : null
                        const barSvg = (val: number | null, color: string) => {
                          if (val === null || !Number.isFinite(val)) return null
                          const pct = Math.min(50, (Math.abs(val) / maxAbs) * 50)
                          const left = val >= 0 ? 50 : 50 - pct
                          return (
                            <rect
                              x={`${left}%`}
                              y={4}
                              width={`${Math.max(pct, 0.5)}%`}
                              height={14}
                              rx={2}
                              fill={color}
                              opacity={0.85}
                            />
                          )
                        }
                        return (
                          <div
                            key={`${cat}-${i}`}
                            style={{
                              display: 'grid',
                              gridTemplateColumns: '160px 1fr 130px',
                              alignItems: 'center',
                              gap: 'var(--ies-space-2)',
                              fontSize: '0.85rem',
                            }}
                          >
                            <span>{cat}</span>
                            <svg width="100%" height="22" aria-label={`${cat} ${chartTitle}`}>
                              <line x1="50%" y1="0" x2="50%" y2="22" stroke="var(--ies-border)" strokeWidth="1" />
                              {barSvg(lv, REPORT_COLORS[0])}
                              {barSvg(hv, REPORT_COLORS[1])}
                            </svg>
                            <span className="ies-text-note">
                              {lv === null ? '—' : lv.toFixed(2)} / {hv === null ? '—' : hv.toFixed(2)}
                            </span>
                          </div>
                        )
                      })}
                      <div className="ies-text-note">
                        <span style={{ color: REPORT_COLORS[0] }}>■</span> {lowLabel}{' '}
                        <span style={{ color: REPORT_COLORS[1], marginLeft: 'var(--ies-space-3)' }}>■</span>{' '}
                        {highLabel} ({chart.y_unit})
                      </div>
                    </div>
                  </div>
                )
              }

              if (chartType === 'heatmap') {
                const xCols = Array.isArray(chart.x_values) ? chart.x_values : []
                const yRows = Array.isArray(chart.y_values)
                  ? chart.y_values
                  : rawSeries.map((s, idx) => resolveLocalizedText(s.label, locale, String(s.id ?? idx)))
                const matrix: Array<Array<number | null>> =
                  rawSeries.length === yRows.length && rawSeries.length > 1
                    ? rawSeries.map((s) => (Array.isArray(s.values) ? s.values : []))
                    : (() => {
                        const flat = Array.isArray(rawSeries[0]?.values) ? rawSeries[0].values : []
                        const colsCount = Math.max(1, xCols.length)
                        const rowsOut: Array<Array<number | null>> = []
                        for (let r = 0; r < flat.length; r += colsCount) {
                          rowsOut.push(flat.slice(r, r + colsCount))
                        }
                        return rowsOut
                      })()
                const allVals = matrix
                  .flat()
                  .filter((v): v is number => typeof v === 'number' && Number.isFinite(v))
                const maxAbs = Math.max(1, ...allVals.map((v) => Math.abs(v)))
                const bp = chart.baseline_point
                return (
                  <div key={`${chart.id ?? cIdx}`} className="ies-section" data-chart-type="heatmap">
                    <h4 className="ies-section-subtitle">{chartTitle}</h4>
                    <Table aria-label={chartTitle}>
                      <THead>
                        <TR>
                          <TH>{yAxisLabel} \ {xAxisLabel}</TH>
                          {xCols.map((xc, xi) => (
                            <TH key={`${xi}-${String(xc)}`}>{String(xc)}</TH>
                          ))}
                        </TR>
                      </THead>
                      <TBody>
                        {matrix.map((row, ri) => {
                          const yLabel = yRows[ri] !== undefined ? String(yRows[ri]) : String(ri)
                          return (
                            <TR key={`${ri}-${yLabel}`}>
                              <TH>{yLabel}</TH>
                              {xCols.map((xc, ci) => {
                                const val = row[ci]
                                const isBase =
                                  bp !== undefined &&
                                  String(bp.x) === String(xc) &&
                                  String(bp.y) === yLabel
                                const intensity =
                                  typeof val === 'number' && Number.isFinite(val)
                                    ? Math.min(0.65, 0.1 + (Math.abs(val) / maxAbs) * 0.55)
                                    : 0
                                const bg =
                                  typeof val !== 'number' || !Number.isFinite(val)
                                    ? 'var(--ies-surface-muted, #f1f5f9)'
                                    : val >= 0
                                      ? `rgba(22, 163, 74, ${intensity.toFixed(2)})`
                                      : `rgba(220, 38, 38, ${intensity.toFixed(2)})`
                                return (
                                  <TD
                                    key={`${ri}-${ci}`}
                                    style={{
                                      backgroundColor: bg,
                                      outline: isBase ? '2px solid var(--ies-primary, #2563eb)' : undefined,
                                      fontWeight: isBase ? 600 : undefined,
                                    }}
                                  >
                                    {typeof val === 'number' && Number.isFinite(val)
                                      ? val.toLocaleString(undefined, { maximumFractionDigits: 2 })
                                      : '—'}
                                    {isBase ? ' ★' : ''}
                                  </TD>
                                )
                              })}
                            </TR>
                          )
                        })}
                      </TBody>
                    </Table>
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

              const refLines = Array.isArray(chart.reference_lines) ? chart.reference_lines : []
              return (
                <div key={`${chart.id ?? cIdx}`} className="ies-section">
                  <h4 className="ies-section-subtitle">{chartTitle}</h4>
                  {refLines.length > 0 ? (
                    <div className="ies-text-note" style={{ marginBottom: 'var(--ies-space-1)' }}>
                      {refLines
                        .map((rl) => {
                          const lbl = rl.label ? resolveLocalizedText(rl.label, locale, '') : ''
                          return `${rl.axis.toUpperCase()} = ${String(rl.value)}${lbl ? ` (${lbl})` : ''}`
                        })
                        .join(' · ')}
                    </div>
                  ) : null}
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
