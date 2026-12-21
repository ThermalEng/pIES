/**
 * 结果页「工程与曲线」Tab（计算步曲线图 + 图例过滤 + 二级原始步序列数据表入口 + 工程指标）。
 */

import { LineChart } from '../../components/charts'
import type { LineSeries } from '../../components/charts'
import { Alert, Button, Card, EmptyState, Input, Select } from '../../components/ui'
import { useI18n } from '../../i18n'
import type { Currency, MetricValue } from '../../types'
import type { ResultDetail } from './chartMappers'
import type { HourlySeriesMeta } from './model'
import { MetricTable, pickMetrics } from './resultHelpers'

export type HourlyWindowDays = 1 | 3 | 7 | 30

export const HOURLY_WINDOW_DAY_OPTIONS: readonly HourlyWindowDays[] = [1, 3, 7, 30]

export const DEFAULT_HOURLY_WINDOW_DAYS: HourlyWindowDays = 7

/** 解析项目时间分辨率为单步分钟数（支持 15min / 30min / 1h 等分辨率）。 */
export function resolutionStepMinutes(resolution?: string): number {
  if (!resolution) return 60
  const m = /^(\d+)\s*(min|m|h|d)$/i.exec(resolution.trim())
  if (!m) return 60
  const n = Number(m[1])
  if (!Number.isFinite(n) || n <= 0) return 60
  const unit = m[2].toLowerCase()
  if (unit === 'min' || unit === 'm') return n
  if (unit === 'h') return n * 60
  if (unit === 'd') return n * 1440
  return 60
}

/** 按项目时间分辨率将时长（天）换算为计算步数。 */
export function windowDaysToSteps(days: HourlyWindowDays, resolution?: string): number {
  return Math.max(1, Math.round((days * 1440) / resolutionStepMinutes(resolution)))
}

/** 根据项目起始年与分辨率，将步号格式化为公历时间戳（YYYY-MM-DD HH:mm）。 */
export function formatStepTimestamp(
  step: number,
  startYear?: number,
  resolution?: string,
): string | null {
  if (!startYear || !Number.isInteger(startYear)) return null
  const ms = Date.UTC(startYear, 0, 1, 0, 0, 0) + step * resolutionStepMinutes(resolution) * 60_000
  const d = new Date(ms)
  const pad = (v: number) => String(v).padStart(2, '0')
  return `${d.getUTCFullYear()}-${pad(d.getUTCMonth() + 1)}-${pad(d.getUTCDate())} ${pad(d.getUTCHours())}:${pad(d.getUTCMinutes())}`
}

export interface HourlyWindowState {
  flows: Record<string, number[]>
  series: HourlySeriesMeta[]
  start: number
  end: number
  totalRows: number
}

export interface EngineeringTabViewProps {
  hourly: HourlyWindowState | null
  hourlyAbsent: boolean
  hourlyError: string | null
  hourlyLoading: boolean
  hourlyJump: string
  windowDays?: HourlyWindowDays
  resolution?: string
  startYear?: number
  onHourlyJumpChange: (value: string) => void
  onWindowDaysChange?: (days: HourlyWindowDays) => void
  onRetryHourly: (start?: number) => void
  onOpenDetail: (detail: ResultDetail) => void
  metrics: Record<string, MetricValue> | null
  currency: Currency
}

/** 仅美化常见工程单位上标（不改变原始单位语义）。 */
function formatDisplayUnit(unit: string): string {
  return unit.replace(/\bm3\b/g, 'm³').replace(/\bm2\b/g, 'm²')
}

export function EngineeringTabView({
  hourly,
  hourlyAbsent,
  hourlyError,
  hourlyLoading,
  hourlyJump,
  windowDays = DEFAULT_HOURLY_WINDOW_DAYS,
  resolution,
  startYear,
  onHourlyJumpChange,
  onWindowDaysChange,
  onRetryHourly,
  onOpenDetail,
  metrics,
  currency,
}: EngineeringTabViewProps) {
  const { t } = useI18n()
  const windowSteps = windowDaysToSteps(windowDays, resolution)
  const startTs = hourly ? formatStepTimestamp(hourly.start, startYear, resolution) : null
  const endTs = hourly && hourly.end > hourly.start
    ? formatStepTimestamp(hourly.end - 1, startYear, resolution)
    : null

  const fallbackPalette = [
    'var(--ies-viz-1)',
    'var(--ies-viz-3)',
    'var(--ies-viz-6)',
    'var(--ies-viz-5)',
    'var(--ies-viz-4)',
    'var(--ies-viz-2)',
  ]
  const carrierRamps: Record<'electric' | 'heat' | 'cool' | 'gas', string[]> = {
    electric: ['var(--ies-carrier-electricity)', 'var(--ies-viz-2)', 'var(--ies-viz-4)', 'var(--ies-viz-5)'],
    heat: ['var(--ies-carrier-heat)', 'var(--ies-viz-3)', 'var(--ies-viz-6)'],
    cool: ['var(--ies-carrier-cool)', 'var(--ies-viz-5)', 'var(--ies-viz-2)'],
    gas: ['var(--ies-carrier-gas)', 'var(--ies-viz-1)', 'var(--ies-viz-4)'],
  }
  const inferCarrierFamily = (meta: HourlySeriesMeta): 'electric' | 'heat' | 'cool' | 'gas' | null => {
    const unitLower = meta.unit.toLowerCase()
    if (unitLower.includes('m3') || unitLower.includes('m³')) return 'gas'
    const token = (
      meta.kind === 'device' ? `${meta.instance_id}.${meta.variable_id}` : `${meta.block}.${meta.variable}`
    ).toLowerCase()
    if (/gas|fuel|ng_|ch4/.test(token)) return 'gas'
    if (/heat|thermal|steam|boiler|dhw/.test(token)) return 'heat'
    if (/cool|chill|cold/.test(token)) return 'cool'
    if (/elec|power|grid|pv|battery|wind|soc/.test(token)) return 'electric'
    return null
  }

  const hourlyGroups: { unit: string; series: LineSeries[] }[] = []
  if (hourly) {
    const groups = new Map<string, { unit: string; series: LineSeries[]; used: Record<string, number> }>()
    for (const meta of hourly.series) {
      const values = hourly.flows[meta.series_id]
      if (!values?.length) continue
      const label =
        meta.kind === 'device'
          ? `${meta.instance_id}.${meta.variable_id}`
          : `${t('ies.result.system_series')} ${meta.block}.${meta.variable}`
      let group = groups.get(meta.unit)
      if (!group) {
        group = { unit: meta.unit, series: [], used: {} }
        groups.set(meta.unit, group)
      }
      const family = inferCarrierFamily(meta)
      let color: string
      if (family) {
        const count = group.used[family] ?? 0
        group.used[family] = count + 1
        const ramp = carrierRamps[family]
        color = ramp[count % ramp.length]
      } else {
        color = fallbackPalette[group.series.length % fallbackPalette.length]
      }
      group.series.push({
        key: meta.series_id,
        label,
        color,
        values,
      })
    }
    hourlyGroups.push(...Array.from(groups.values(), ({ unit, series }) => ({ unit, series })))
  }

  let hourlyPointCount = 0
  for (const group of hourlyGroups) {
    for (const s of group.series) {
      if (s.values.length > hourlyPointCount) hourlyPointCount = s.values.length
    }
  }

  const balanceMetrics = pickMetrics(metrics, [/balance|^energy\.|^eng\.balance/i])
  const capacityMetrics = pickMetrics(metrics, [/capacity|^dev\.|^eng\.device/i])
  const peakMetrics = pickMetrics(metrics, [/peak/i])
  const gridMetrics = pickMetrics(metrics, [/grid|p_grid|purchase|sell/i])
  const demandMetrics = pickMetrics(metrics, [/demand/i])

  const hasHourlyBlock = Boolean(hourly || hourlyAbsent || hourlyError || hourlyLoading)
  const hasEng =
    balanceMetrics.length > 0 ||
    capacityMetrics.length > 0 ||
    peakMetrics.length > 0 ||
    gridMetrics.length > 0 ||
    demandMetrics.length > 0

  if (!hasHourlyBlock && !hasEng) {
    return (
      <Card title={t('ies.result.tab_engineering')} className="ies-section">
        <EmptyState icon="info" title={t('ies.result.no_engineering_data')} />
      </Card>
    )
  }

  return (
    <>
      {hasHourlyBlock ? (
        hourlyGroups.length > 0 ? (
          <Card
            title={t('ies.result.hourly_chart')}
            actions={
              <Button variant="secondary" size="sm" onClick={() => onOpenDetail('hourly')}>
                {t('ies.result.hourly_table_btn')}
              </Button>
            }
            className="ies-section"
          >
            <p className="ies-text-note" style={{ marginBottom: 'var(--ies-space-2)' }}>
              {t('ies.result.hourly_note', {
                n: hourlyPointCount,
                start: hourly?.start ?? 0,
                end: (hourly?.end ?? 1) - 1,
                total: hourly?.totalRows ?? 0,
              })}
              {startTs && endTs ? (
                <span className="ies-mono"> · {startTs} – {endTs}</span>
              ) : null}
            </p>
            {hourly ? (
              <div className="ies-form-row" style={{ marginBottom: 'var(--ies-space-3)' }}>
                <Button
                  variant="secondary"
                  size="sm"
                  disabled={hourlyLoading || hourly.start === 0}
                  onClick={() => onRetryHourly(Math.max(0, hourly.start - windowSteps))}
                >
                  {t('ies.result.hourly_previous')}
                </Button>
                <Button
                  variant="secondary"
                  size="sm"
                  disabled={hourlyLoading || hourly.end >= hourly.totalRows}
                  onClick={() => onRetryHourly(hourly.end)}
                >
                  {t('ies.result.hourly_next')}
                </Button>
                {onWindowDaysChange ? (
                  <label className="ies-inline-field">
                    <span>{t('ies.result.hourly_window')}</span>
                    <Select
                      className="ies-result-bar__select"
                      value={String(windowDays)}
                      disabled={hourlyLoading}
                      onChange={(e) => onWindowDaysChange(Number(e.target.value) as HourlyWindowDays)}
                    >
                      {HOURLY_WINDOW_DAY_OPTIONS.map((days) => (
                        <option key={days} value={days}>
                          {t(`ies.result.hourly_window_${days}d`)}
                        </option>
                      ))}
                    </Select>
                  </label>
                ) : null}
                <label className="ies-inline-field">
                  <span>{t('ies.result.hourly_start')}</span>
                  <Input
                    type="number"
                    min={0}
                    max={hourly.totalRows - 1}
                    step={1}
                    value={hourlyJump}
                    onChange={(e) => onHourlyJumpChange(e.target.value)}
                  />
                </label>
                <Button
                  variant="secondary"
                  size="sm"
                  disabled={
                    hourlyLoading ||
                    hourlyJump === '' ||
                    !Number.isInteger(Number(hourlyJump)) ||
                    Number(hourlyJump) < 0 ||
                    Number(hourlyJump) >= hourly.totalRows
                  }
                  onClick={() => onRetryHourly(Number(hourlyJump))}
                >
                  {t('ies.result.hourly_go')}
                </Button>
                {hourlyLoading ? <span role="status">{t('ies.common.loading')}</span> : null}
                {hourlyError ? <Alert variant="error">{hourlyError}</Alert> : null}
              </div>
            ) : null}
            {hourlyGroups.map((group) => {
              const displayUnit = formatDisplayUnit(group.unit)
              return (
                <div className="ies-chart__group" key={group.unit}>
                  <h3 className="ies-chart__group-title">
                    <span className="ies-chart__group-unit">{displayUnit}</span>
                  </h3>
                  <LineChart
                    series={group.series}
                    ariaLabel={`${t('ies.result.hourly_chart')} (${displayUnit})`}
                    yLabel={displayUnit}
                    xLabel={t('ies.result.hourly_step_axis')}
                    xOffset={hourly?.start ?? 0}
                    maxPoints={Math.max(hourlyPointCount, 1000)}
                    toggleable
                    showAllLabel={t('ies.result.show_all_series')}
                    overlapHintTemplate={t('ies.result.overlap_curves_hint')}
                  />
                </div>
              )
            })}
          </Card>
        ) : (
          <Card title={t('ies.result.hourly_chart')} className="ies-section">
            {hourlyError ? (
              <>
                <Alert variant="error">{hourlyError}</Alert>
                <p className="ies-text-secondary" style={{ marginTop: 'var(--ies-space-2)' }}>
                  {t('ies.result.hourly_failed')}
                </p>
                <div style={{ marginTop: 'var(--ies-space-2)' }}>
                  <Button onClick={() => onRetryHourly()} disabled={hourlyLoading}>
                    {t('ies.common.retry')}
                  </Button>
                </div>
              </>
            ) : hourlyAbsent || (hourly && !hourlyLoading) ? (
              <p className="ies-text-secondary">
                {t('ies.result.hourly_absent')}
              </p>
            ) : (
              <p className="ies-text-secondary">
                {t('ies.result.hourly_loading')}
              </p>
            )}
          </Card>
        )
      ) : null}

      {hasEng ? (
        <Card title={t('ies.result.eng_card')} className="ies-section">
          {balanceMetrics.length > 0 ? (
            <div style={{ marginBottom: 'var(--ies-space-3)' }}>
              <h3 className="ies-section-subtitle">
                {t('ies.result.energy_balance_table')}
              </h3>
              <MetricTable metrics={balanceMetrics} currency={currency} />
            </div>
          ) : null}
          <div className="ies-grid ies-grid--cols-3">
            {capacityMetrics.length > 0 ? (
              <div className="ies-section">
                <h3 className="ies-section-subtitle">
                  {t('ies.result.device_capacity')}
                </h3>
                <MetricTable metrics={capacityMetrics} currency={currency} />
              </div>
            ) : null}
            {peakMetrics.length > 0 ? (
              <div className="ies-section">
                <h3 className="ies-section-subtitle">
                  {t('ies.result.peak')}
                </h3>
                <MetricTable metrics={peakMetrics} currency={currency} />
              </div>
            ) : null}
            {gridMetrics.length > 0 ? (
              <div className="ies-section">
                <h3 className="ies-section-subtitle">
                  {t('ies.result.grid_purchase_sale')}
                </h3>
                <MetricTable metrics={gridMetrics} currency={currency} />
              </div>
            ) : null}
          </div>
          {demandMetrics.length > 0 ? (
            <div>
              <h3 className="ies-section-subtitle">
                {t('ies.result.demand_charge')}
              </h3>
              <MetricTable metrics={demandMetrics} currency={currency} />
            </div>
          ) : null}
        </Card>
      ) : null}
    </>
  )
}
