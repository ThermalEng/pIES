/**
 * 原生 SVG 图表组件(不引入图表库)。
 *
 * - LineChart:多序列折线(计算步序列, 横轴为步序号),超出 maxPoints 自动抽稀, 支持可选图例开关。
 * - BarChart:分组柱状图(正/负值绕零轴展示),支持悬停/键盘聚焦读出精确封存字串。
 * - ComboChart:柱形 + 折线组合图(用于净现金流与累计现金流叠图)。
 * - CategoryLineChart:离散类目多序列折线图(用于月度/年度过程曲线),自适应抽稀横轴刻度。
 * - ScatterChart:通用二维散点图,支持键盘/鼠标交互查看。
 *
 * 颜色使用设计系统语义色变量,随 styles.css 主题令牌切换。
 */

import { useEffect, useMemo, useState } from 'react'

const W = 1160
const PAD = { top: 16, right: 24, bottom: 42, left: 76 }

export interface LineSeries {
  key: string
  label: string
  color: string
  values: (number | null)[]
}

export interface CategorySeries {
  key: string
  label: string
  color: string
  positiveColor?: string
  negativeColor?: string
  dashed?: boolean
  values: (number | null)[]
  rawValues?: (string | null)[]
}

export interface LineChartProps {
  series: LineSeries[]
  /** 无障碍描述。 */
  ariaLabel: string
  /** Y 轴标题(可选)。 */
  yLabel?: string
  /** X 轴标题(可选, 计算步序号说明)。 */
  xLabel?: string
  /** 当前窗口首点的原始计算步，不重编号。 */
  xOffset?: number
  /** 最多渲染点数(超出按步长抽稀)。 */
  maxPoints?: number
  /** 高度(px,viewBox 逻辑单位)。 */
  height?: number
  /** 允许点击图例开关单条曲线(仅隐藏折线，保留图例项以利重开)。 */
  toggleable?: boolean
  /** 全部恢复显示按钮文案。 */
  showAllLabel?: string
  /** 当检测到完全重合曲线时的提示模板（包含 {pairs} 占位）。 */
  overlapHintTemplate?: string
}

/** 将后端字符串/数字安全转换为用于 SVG 几何定位的有限数字；无效/缺失返回 null，永不伪造为 0。 */
export function parseChartNumber(raw: string | number | null | undefined): number | null {
  if (raw === null || raw === undefined) return null
  if (typeof raw === 'number') return Number.isFinite(raw) ? raw : null
  const trimmed = raw.trim()
  if (!trimmed) return null
  const parsed = Number(trimmed)
  return Number.isFinite(parsed) ? parsed : null
}

/** 计算规整步长（1 / 2 / 2.5 / 5 × 10^k），生成易读的工程坐标刻度。 */
function niceStep(rawStep: number): number {
  if (!Number.isFinite(rawStep) || rawStep <= 0) return 1
  const exp = Math.floor(Math.log10(rawStep))
  const mag = 10 ** exp
  const frac = rawStep / mag
  if (frac <= 1) return 1 * mag
  if (frac <= 2) return 2 * mag
  if (frac <= 2.5) return 2.5 * mag
  if (frac <= 5) return 5 * mag
  return 10 * mag
}

/** 根据非空有限数值计算规整 Y 轴上下界与优雅刻度（非负数据不产生无意义负刻度，跨零时必含 0）。 */
export function computeAxisRange(
  values: (number | null)[],
  includeZero = true,
): { yMin: number; yMax: number; ticks: number[] } {
  let min = Infinity
  let max = -Infinity
  for (const v of values) {
    if (v === null || v === undefined || !Number.isFinite(v)) continue
    if (v < min) min = v
    if (v > max) max = v
  }
  if (!Number.isFinite(min) || !Number.isFinite(max)) {
    return { yMin: 0, yMax: 1, ticks: [0, 0.25, 0.5, 0.75, 1] }
  }
  const allNonNegative = min >= 0
  if (includeZero) {
    min = Math.min(min, 0)
    max = Math.max(max, 0)
  }
  if (min === max) {
    if (min === 0) {
      return { yMin: 0, yMax: 1, ticks: [0, 0.25, 0.5, 0.75, 1] }
    }
    const pad = Math.abs(min) * 0.2
    min = allNonNegative ? Math.max(0, min - pad) : min - pad
    max = max + pad
  } else {
    const span = max - min
    min = allNonNegative ? Math.max(0, min - span * 0.05) : min - span * 0.06
    max = max + span * 0.06
  }
  const step = niceStep((max - min) / 4)
  let yMin = Math.floor(min / step) * step
  if (allNonNegative && yMin < 0) yMin = 0
  let yMax = Math.ceil(max / step) * step
  if (yMax <= yMin) yMax = yMin + step
  const ticks: number[] = []
  const tickCount = Math.min(8, Math.round((yMax - yMin) / step))
  for (let i = 0; i <= tickCount; i += 1) {
    const val = yMin + i * step
    ticks.push(Math.abs(val) < step * 1e-9 ? 0 : Number(val.toPrecision(12)))
  }
  return { yMin: ticks[0], yMax: ticks[ticks.length - 1], ticks }
}

/** 为密集离散横轴均匀挑选刻度下标，始终保留首末标签。 */
export function pickTickIndices(length: number, maxTicks = 8): number[] {
  if (length <= 0) return []
  if (length <= maxTicks || maxTicks <= 1) {
    return maxTicks <= 1 ? [0] : Array.from({ length }, (_, i) => i)
  }
  const seen = new Set<number>()
  const out: number[] = []
  for (let i = 0; i < maxTicks; i += 1) {
    const idx = Math.round((i * (length - 1)) / (maxTicks - 1))
    if (!seen.has(idx)) {
      seen.add(idx)
      out.push(idx)
    }
  }
  if (!seen.has(length - 1)) out.push(length - 1)
  return out
}

function downsample(values: (number | null)[], step: number): (number | null)[] {
  if (step <= 1) return values
  const out: (number | null)[] = []
  for (let i = 0; i < values.length; i += step) out.push(values[i])
  return out
}

/** 将序列转换为折线点串(null 断开为多段)。 */
function toPoints(
  values: (number | null)[],
  x: (i: number) => number,
  y: (v: number) => number,
): string {
  const parts: string[] = []
  let seg: string[] = []
  values.forEach((v, i) => {
    if (v === null || v === undefined || Number.isNaN(v)) {
      if (seg.length > 1) parts.push(seg.join(' '))
      seg = []
      return
    }
    seg.push(`${x(i).toFixed(1)},${y(v).toFixed(1)}`)
  })
  if (seg.length > 1) parts.push(seg.join(' '))
  return parts.join(' ')
}

function toPolylineSegments(
  values: (number | null)[],
  x: (i: number) => number,
  y: (v: number) => number,
): string[] {
  const segments: string[] = []
  let seg: string[] = []
  values.forEach((v, i) => {
    if (v === null || v === undefined || Number.isNaN(v)) {
      if (seg.length > 1) segments.push(seg.join(' '))
      seg = []
      return
    }
    seg.push(`${x(i).toFixed(1)},${y(v).toFixed(1)}`)
  })
  if (seg.length > 1) segments.push(seg.join(' '))
  return segments
}

function formatAxisValue(v: number, decimalPlaces?: number): string {
  const abs = Math.abs(v)
  if (abs >= 1e9 || (abs > 0 && abs < 0.01)) return v.toExponential(1).replace('e+', 'e')
  if (abs >= 1e6) return `${Number((v / 1e6).toFixed(2))}M`
  if (abs >= 1e4) return `${Number((v / 1e3).toFixed(1))}k`
  if (decimalPlaces !== undefined && decimalPlaces > 0) return v.toFixed(decimalPlaces)
  return String(Math.round(v * 100) / 100)
}

function tickDecimals(ticks: number[]): number {
  if (ticks.length < 2) return 0
  const step = Math.abs(ticks[1] - ticks[0])
  if (step >= 1 || step === 0) return 0
  if (step >= 0.1) return 1
  return 2
}

function formatReadoutValue(s: CategorySeries, idx: number, unit?: string): string {
  const raw = s.rawValues?.[idx]
  if (raw !== undefined && raw !== null && raw !== '') {
    return unit ? `${raw} ${unit}` : raw
  }
  const num = s.values[idx]
  if (num === null || num === undefined || !Number.isFinite(num)) return '—'
  const text = formatAxisValue(num)
  return unit ? `${text} ${unit}` : text
}

/** 格式化数值横轴刻度，仅在缩写不损失刻度区分度时使用 k/M，并保留足够小数/有效数字精度。 */
function formatNumericXTick(v: number, ticks: number[]): string {
  if (!Number.isFinite(v)) return ''
  let minGap = Infinity
  for (let i = 1; i < ticks.length; i += 1) {
    const gap = Math.abs(ticks[i] - ticks[i - 1])
    if (gap > 0 && gap < minGap) minGap = gap
  }
  const hasGap = ticks.length >= 2 && Number.isFinite(minGap)
  const abs = Math.abs(v)
  if (abs >= 1e9 || (abs > 0 && abs < 1e-4)) {
    const sig = hasGap
      ? Math.min(8, Math.max(2, Math.ceil(Math.log10(Math.max(abs, minGap) / minGap)) + 1))
      : 4
    return v
      .toExponential(Math.max(0, sig - 1))
      .replace(/(\.\d*?[1-9])0+e/, '$1e')
      .replace(/\.0+e/, 'e')
      .replace('e+', 'e')
  }
  if (abs >= 1e6) {
    const canAbbrevM = hasGap
      ? minGap >= 1e4 && Math.abs(v - Math.round(v / 1e4) * 1e4) < minGap * 1e-4
      : Math.abs(v - Math.round(v / 1e4) * 1e4) < 1e-6
    if (canAbbrevM) return `${Number((v / 1e6).toFixed(2))}M`
  } else if (abs >= 1e4) {
    const canAbbrevK = hasGap
      ? minGap >= 100 && Math.abs(v - Math.round(v / 100) * 100) < minGap * 1e-4
      : Math.abs(v - Math.round(v / 100) * 100) < 1e-6
    if (canAbbrevK) return `${Number((v / 1e3).toFixed(1))}k`
  }
  if (!hasGap) return String(Number(v.toPrecision(8)))
  let dp = minGap >= 1 ? 0 : Math.min(6, Math.max(0, Math.ceil(-Math.log10(minGap))))
  while (dp < 6 && Math.abs(Number(v.toFixed(dp)) - v) > minGap * 1e-4) {
    dp += 1
  }
  const rounded = Number(v.toFixed(dp))
  return String(Object.is(rounded, -0) ? 0 : rounded)
}

/** 为数值横轴生成覆盖 [xMin, xMax] 的规整刻度值，始终包含起止端点且避免邻近端点拥挤。 */
export function computeNumericXTicks(xMin: number, xMax: number, maxTicks = 6): number[] {
  if (!Number.isFinite(xMin) || !Number.isFinite(xMax)) return []
  if (xMax <= xMin || maxTicks <= 1) return [xMin]
  const span = xMax - xMin
  const step = niceStep(span / (maxTicks - 1))
  const out: number[] = [xMin]
  const firstInterior = Math.ceil(xMin / step) * step
  for (let k = 0; k <= 20; k += 1) {
    const v = firstInterior + k * step
    if (v >= xMax) break
    if (v - xMin >= step * 0.35 && xMax - v >= step * 0.35) {
      out.push(Math.abs(v) < step * 1e-9 ? 0 : Number(v.toPrecision(12)))
    }
  }
  out.push(xMax)
  return out
}

/** 为数值步序横轴生成规整刻度下标（如 0/200/400/600/800/999），始终含首末点。 */
function pickNiceStepIndices(length: number, maxTicks = 6): number[] {
  if (length <= 0) return []
  if (length <= maxTicks || maxTicks <= 1) return pickTickIndices(length, maxTicks)
  const last = length - 1
  const step = Math.max(1, Math.round(niceStep(last / (maxTicks - 1))))
  const out: number[] = [0]
  for (let v = step; v < last; v += step) {
    if (last - v >= step * 0.35) out.push(v)
  }
  out.push(last)
  return out
}

/** 检测数值完全重合的等价曲线组（按连通等价类合并，避免 O(k^2) 成对展开刷屏）。 */
function findOverlappingGroups(series: LineSeries[]): string[][] {
  const n = series.length
  const parent = Array.from({ length: n }, (_, i) => i)
  const find = (x: number): number => {
    let r = x
    while (parent[r] !== r) r = parent[r]
    while (parent[x] !== r) {
      const next = parent[x]
      parent[x] = r
      x = next
    }
    return r
  }
  const union = (a: number, b: number) => {
    const ra = find(a)
    const rb = find(b)
    if (ra !== rb) parent[rb] = ra
  }
  for (let i = 0; i < n; i += 1) {
    for (let j = i + 1; j < n; j += 1) {
      if (find(i) === find(j)) continue
      const a = series[i].values
      const b = series[j].values
      const len = Math.min(a.length, b.length)
      if (len === 0) continue
      let comparable = 0
      let identical = true
      for (let k = 0; k < len; k += 1) {
        const va = a[k]
        const vb = b[k]
        if (va === null && vb === null) continue
        if (va === null || vb === null) {
          identical = false
          break
        }
        comparable += 1
        if (Math.abs(va - vb) > 1e-9 * Math.max(1, Math.abs(va), Math.abs(vb))) {
          identical = false
          break
        }
      }
      if (identical && comparable > 0) {
        union(i, j)
      }
    }
  }
  const groups = new Map<number, string[]>()
  for (let i = 0; i < n; i += 1) {
    const r = find(i)
    const list = groups.get(r)
    if (list) list.push(series[i].label)
    else groups.set(r, [series[i].label])
  }
  return [...groups.values()].filter((g) => g.length >= 2)
}

/** 多序列折线图。 */
export function LineChart({
  series,
  ariaLabel,
  yLabel,
  xLabel,
  xOffset = 0,
  maxPoints = 1000,
  height = 280,
  toggleable = false,
  showAllLabel = '显示全部',
  overlapHintTemplate,
}: LineChartProps) {
  const seriesSignature = useMemo(() => series.map((s) => s.key).join('\0'), [series])
  const [hiddenKeys, setHiddenKeys] = useState<Set<string>>(() => new Set())
  useEffect(() => {
    setHiddenKeys(new Set())
  }, [seriesSignature])

  const activeSeries = useMemo(
    () => (toggleable ? series.filter((s) => !hiddenKeys.has(s.key)) : series),
    [series, toggleable, hiddenKeys],
  )

  const plot = useMemo(() => {
    const n = series.reduce((max, s) => Math.max(max, s.values.length), 0)
    const step = Math.max(1, Math.ceil(n / maxPoints))
    const sampledAll = series.map((s) => ({ ...s, values: downsample(s.values, step) }))
    const sampledVisible = activeSeries.map((s) => ({ ...s, values: downsample(s.values, step) }))
    const rangeSource = sampledVisible.length > 0 ? sampledVisible : sampledAll
    const flatValues: (number | null)[] = []
    let hasFinite = false
    let allNonNegative = true
    for (const s of rangeSource) {
      for (const v of s.values) {
        flatValues.push(v)
        if (v !== null && Number.isFinite(v)) {
          hasFinite = true
          if (v < 0) allNonNegative = false
        }
      }
    }
    const { yMin, yMax, ticks } = computeAxisRange(flatValues, hasFinite && allNonNegative)
    const count = sampledAll.reduce((m, s) => Math.max(m, s.values.length), 0)
    return { sampledAll, sampledVisible, step, yMin, yMax, ticks, count }
  }, [series, activeSeries, maxPoints])

  const { sampledAll, sampledVisible, step, yMin, yMax, ticks, count } = plot
  const innerW = W - PAD.left - PAD.right
  const innerH = height - PAD.top - PAD.bottom
  const x = (i: number) => PAD.left + (count <= 1 ? innerW / 2 : (i / (count - 1)) * innerW)
  const y = (v: number) => PAD.top + ((yMax - v) / (yMax - yMin)) * innerH

  const toggleKey = (key: string) => {
    setHiddenKeys((prev) => {
      const next = new Set(prev)
      if (next.has(key)) next.delete(key)
      else next.add(key)
      return next
    })
  }

  const isolateKey = (key: string) => {
    setHiddenKeys((prev) => {
      const allOthers = series.filter((s) => s.key !== key).map((s) => s.key)
      const alreadyIsolated = allOthers.length > 0 && allOthers.every((k) => prev.has(k)) && !prev.has(key)
      return alreadyIsolated ? new Set() : new Set(allOthers)
    })
  }

  const overlapGroups = useMemo(() => findOverlappingGroups(sampledAll), [sampledAll])
  const overlapTotalSeries = useMemo(
    () => overlapGroups.reduce((acc, g) => acc + g.length, 0),
    [overlapGroups],
  )
  const overlapCompact = overlapGroups.length > 0 && overlapTotalSeries <= 4

  return (
    <figure className="ies-chart">
      {overlapGroups.length > 0 && overlapHintTemplate ? (
        overlapCompact ? (
          <div className="ies-chart__overlap-note" role="status">
            {overlapHintTemplate.replace(
              '{pairs}',
              overlapGroups.map((g) => g.join(' = ')).join('；'),
            )}
          </div>
        ) : (
          <details className="ies-chart__overlap-note" role="status">
            <summary style={{ cursor: 'pointer' }}>
              {overlapHintTemplate.replace(
                '{pairs}',
                `${overlapGroups.length} × (${overlapTotalSeries})`,
              )}
            </summary>
            <div style={{ marginTop: 'var(--ies-space-1)' }}>
              {overlapGroups.map((g, idx) => (
                <div key={idx}>{g.join(' = ')}</div>
              ))}
            </div>
          </details>
        )
      ) : null}
      {sampledAll.length > 0 ? (
        <figcaption className="ies-chart__legend">
          {sampledAll.map((s) => {
            const hidden = toggleable && hiddenKeys.has(s.key)
            if (toggleable) {
              return (
                <button
                  key={s.key}
                  type="button"
                  className={`ies-chart__legend-item ies-chart__legend-btn${hidden ? ' ies-chart__legend-btn--hidden' : ''}`}
                  aria-pressed={!hidden}
                  title={s.label}
                  onClick={() => toggleKey(s.key)}
                  onDoubleClick={() => isolateKey(s.key)}
                >
                  <span className="ies-chart__swatch" style={{ background: s.color }} aria-hidden="true" />
                  {s.label}
                </button>
              )
            }
            return (
              <span key={s.key} className="ies-chart__legend-item">
                <span className="ies-chart__swatch" style={{ background: s.color }} aria-hidden="true" />
                {s.label}
              </span>
            )
          })}
          {toggleable && hiddenKeys.size > 0 ? (
            <button
              type="button"
              className="ies-chart__legend-reset"
              onClick={() => setHiddenKeys(new Set())}
            >
              {showAllLabel}
            </button>
          ) : null}
        </figcaption>
      ) : null}
      <svg viewBox={`0 0 ${W} ${height}`} className="ies-chart__svg" role="img" aria-label={ariaLabel}>
        {(() => {
          const dp = tickDecimals(ticks)
          return ticks.map((tv, i) => (
            <g key={i}>
              <line
                x1={PAD.left}
                x2={W - PAD.right}
                y1={y(tv)}
                y2={y(tv)}
                className="ies-chart__grid"
              />
              <text x={PAD.left - 6} y={y(tv) + 3} className="ies-chart__tick" textAnchor="end">
                {formatAxisValue(tv, dp)}
              </text>
            </g>
          ))
        })()}
        <line
          x1={PAD.left}
          x2={W - PAD.right}
          y1={PAD.top + innerH}
          y2={PAD.top + innerH}
          className="ies-chart__axis"
        />
        {count > 0
          ? pickNiceStepIndices(count, 6).map((i, idx, arr) => (
              <text
                key={i}
                x={x(i)}
                y={height - 17}
                className="ies-chart__tick"
                textAnchor={idx === 0 ? 'start' : idx === arr.length - 1 ? 'end' : 'middle'}
              >
                {xOffset + Math.round(i * step)}
              </text>
            ))
          : null}
        {xLabel ? (
          <text
            x={W / 2}
            y={height - 2}
            className="ies-chart__axis-title"
            textAnchor="middle"
          >
            {xLabel}
          </text>
        ) : null}
        {yLabel ? (
          <text
            x={9}
            y={height / 2}
            className="ies-chart__axis-title"
            transform={`rotate(-90 9 ${height / 2})`}
            textAnchor="middle"
          >
            {yLabel}
          </text>
        ) : null}
        {sampledVisible.map((s, idx) => (
          <polyline
            key={s.key}
            className="ies-chart__line"
            fill="none"
            stroke={s.color}
            strokeWidth={idx % 2 === 1 ? '1.8' : '2'}
            strokeDasharray={idx % 2 === 1 ? '6 3' : undefined}
            strokeLinejoin="round"
            strokeLinecap="round"
            points={toPoints(s.values, x, y)}
          />
        ))}
      </svg>
    </figure>
  )
}

export interface BarChartProps {
  categories: string[]
  series: CategorySeries[]
  ariaLabel: string
  yLabel?: string
  xLabel?: string
  unit?: string
  height?: number
  hoverHint?: string
}

/** 分组柱状图(支持正负双向绕零轴绘制与悬停/聚焦显示精确封存字串)。 */
export function BarChart({
  categories,
  series,
  ariaLabel,
  yLabel,
  xLabel,
  unit,
  height = 250,
  hoverHint,
}: BarChartProps) {
  return (
    <ComboChart
      categories={categories}
      bars={series}
      lines={[]}
      ariaLabel={ariaLabel}
      yLabel={yLabel}
      xLabel={xLabel}
      unit={unit}
      height={height}
      hoverHint={hoverHint}
    />
  )
}

export interface ComboChartProps {
  categories: string[]
  bars: CategorySeries[]
  lines: CategorySeries[]
  ariaLabel: string
  yLabel?: string
  xLabel?: string
  unit?: string
  height?: number
  hoverHint?: string
}

/** 柱线组合图(例如净现金流柱形 + 累计现金流折线)。 */
export function ComboChart({
  categories,
  bars,
  lines,
  ariaLabel,
  yLabel,
  xLabel,
  unit,
  height = 260,
  hoverHint,
}: ComboChartProps) {
  const [activeIdx, setActiveIdx] = useState<number | null>(null)
  const count = categories.length

  const plot = useMemo(() => {
    const flat: (number | null)[] = []
    for (const s of bars) {
      for (const v of s.values) flat.push(v)
    }
    for (const s of lines) {
      for (const v of s.values) flat.push(v)
    }
    return computeAxisRange(flat, true)
  }, [bars, lines])

  const allSeries = useMemo(() => [...bars, ...lines], [bars, lines])
  const tickIndices = useMemo(() => pickTickIndices(count, 8), [count])

  if (count === 0 || allSeries.length === 0) return null

  const { yMin, yMax, ticks } = plot
  const innerW = W - PAD.left - PAD.right
  const innerH = height - PAD.top - PAD.bottom
  const slotW = innerW / count
  const slotX = (cIdx: number) => PAD.left + cIdx * slotW
  const centerX = (i: number) => PAD.left + (i + 0.5) * slotW
  const y = (v: number) => PAD.top + ((yMax - v) / (yMax - yMin)) * innerH
  const zeroY = y(Math.min(Math.max(0, yMin), yMax))
  const seriesCount = bars.length
  const barGap = 2
  const groupW = slotW * 0.76
  const barW =
    seriesCount > 0
      ? Math.min(44, Math.max(4, (groupW - barGap * (seriesCount - 1)) / seriesCount))
      : 0
  const actualGroupW =
    seriesCount > 0 ? seriesCount * barW + Math.max(0, seriesCount - 1) * barGap : 0
  const groupStart = (cIdx: number) => slotX(cIdx) + (slotW - actualGroupW) / 2

  return (
    <figure className="ies-chart" onMouseLeave={() => setActiveIdx(null)}>
      <figcaption className="ies-chart__legend">
        {allSeries.map((s) => (
          <span key={s.key} className="ies-chart__legend-item">
            {s.positiveColor && s.negativeColor ? (
              <span
                className="ies-chart__swatch ies-chart__swatch--split"
                style={{ background: `linear-gradient(135deg, ${s.positiveColor} 50%, ${s.negativeColor} 50%)` }}
                aria-hidden="true"
              />
            ) : (
              <span className="ies-chart__swatch" style={{ background: s.color }} aria-hidden="true" />
            )}
            {s.label}
          </span>
        ))}
      </figcaption>
      <svg viewBox={`0 0 ${W} ${height}`} className="ies-chart__svg" role="img" aria-label={ariaLabel}>
        {ticks.map((tv, i) => (
          <g key={i}>
            <line x1={PAD.left} x2={W - PAD.right} y1={y(tv)} y2={y(tv)} className="ies-chart__grid" />
            <text x={PAD.left - 6} y={y(tv) + 3} className="ies-chart__tick" textAnchor="end">
              {formatAxisValue(tv)}
            </text>
          </g>
        ))}
        {yMin <= 0 && yMax >= 0 ? (
          <line x1={PAD.left} x2={W - PAD.right} y1={y(0)} y2={y(0)} className="ies-chart__zero" />
        ) : null}
        {tickIndices.map((idx) => (
          <text
            key={idx}
            x={centerX(idx)}
            y={height - 10}
            className="ies-chart__tick"
            textAnchor={idx === 0 ? 'start' : idx === count - 1 ? 'end' : 'middle'}
          >
            {categories[idx]}
          </text>
        ))}
        {xLabel ? (
          <text x={W / 2} y={height - 1} className="ies-chart__axis-title" textAnchor="middle">
            {xLabel}
          </text>
        ) : null}
        {yLabel ? (
          <text
            x={10}
            y={PAD.top + innerH / 2}
            className="ies-chart__axis-title"
            transform={`rotate(-90 10 ${PAD.top + innerH / 2})`}
            textAnchor="middle"
          >
            {yLabel}
          </text>
        ) : null}
        {categories.map((cat, idx) => (
          <rect
            key={`band-${idx}`}
            x={PAD.left + idx * slotW}
            y={PAD.top}
            width={slotW}
            height={innerH}
            className={`ies-chart__hover-band${activeIdx === idx ? ' ies-chart__hover-band--active' : ''}`}
            tabIndex={0}
            role="button"
            aria-label={`${cat}: ${allSeries.map((s) => `${s.label} ${formatReadoutValue(s, idx, unit)}`).join(', ')}`}
            onMouseEnter={() => setActiveIdx(idx)}
            onFocus={() => setActiveIdx(idx)}
          />
        ))}
        {bars.map((s, bIdx) =>
          s.values.map((v, idx) => {
            if (v === null || v === undefined || !Number.isFinite(v)) return null
            const yVal = y(v)
            const rectY = Math.min(yVal, zeroY)
            const rectH = Math.max(1.5, Math.abs(zeroY - yVal))
            const startX = groupStart(idx) + bIdx * (barW + barGap)
            const fill =
              v < 0 && s.negativeColor
                ? s.negativeColor
                : v >= 0 && s.positiveColor
                  ? s.positiveColor
                  : s.color
            return (
              <rect
                key={`${s.key}-${idx}`}
                x={startX}
                y={rectY}
                width={barW}
                height={rectH}
                rx={2}
                fill={fill}
                className="ies-chart__bar"
                opacity={activeIdx === null || activeIdx === idx ? 0.88 : 0.45}
                style={{ pointerEvents: 'none' }}
              >
                <title>{`${categories[idx]} · ${s.label}: ${formatReadoutValue(s, idx, unit)}`}</title>
              </rect>
            )
          }),
        )}
        {lines.map((s) => {
          const segs = toPolylineSegments(s.values, centerX, y)
          return (
            <g key={s.key} style={{ pointerEvents: 'none' }}>
              {segs.map((pts, segIdx) => (
                <polyline
                  key={segIdx}
                  className="ies-chart__line"
                  fill="none"
                  stroke={s.color}
                  strokeWidth="2"
                  strokeDasharray={s.dashed ? '5 3' : undefined}
                  strokeLinejoin="round"
                  strokeLinecap="round"
                  points={pts}
                />
              ))}
              {count <= 40
                ? s.values.map((v, idx) =>
                    v !== null && Number.isFinite(v) ? (
                      <circle
                        key={idx}
                        cx={centerX(idx)}
                        cy={y(v)}
                        r={activeIdx === idx ? 4.5 : 3}
                        fill={s.color}
                        stroke="var(--ies-color-surface)"
                        strokeWidth="1.2"
                      >
                        <title>{`${categories[idx]} · ${s.label}: ${formatReadoutValue(s, idx, unit)}`}</title>
                      </circle>
                    ) : null,
                  )
                : null}
            </g>
          )
        })}
      </svg>
      {activeIdx !== null && activeIdx < count ? (
        <div className="ies-chart__readout" aria-live="polite">
          <span className="ies-chart__readout-cat">{categories[activeIdx]}</span>
          {allSeries.map((s) => (
            <span key={s.key} className="ies-chart__readout-item">
              <span className="ies-chart__swatch" style={{ background: s.color }} aria-hidden="true" />
              {s.label}: {formatReadoutValue(s, activeIdx, unit)}
            </span>
          ))}
        </div>
      ) : hoverHint ? (
        <div className="ies-chart__readout">{hoverHint}</div>
      ) : null}
    </figure>
  )
}

export interface CategoryLineChartProps {
  categories: string[]
  /** 可选数值横轴坐标（长度与 categories 一致且全为有限数时按真实数值间距映射）。 */
  xValues?: number[]
  series: CategorySeries[]
  ariaLabel: string
  yLabel?: string
  xLabel?: string
  unit?: string
  height?: number
  includeZero?: boolean
  toggleable?: boolean
  fillArea?: boolean
  showAllLabel?: string
  hoverHint?: string
}

/** 类目/数值横轴多序列折线图(支持真实数值间距、离散类目自适应抽稀、图例开关与交互精确数值条)。 */
export function CategoryLineChart({
  categories,
  xValues,
  series,
  ariaLabel,
  yLabel,
  xLabel,
  unit,
  height = 240,
  includeZero = true,
  toggleable = true,
  fillArea = false,
  showAllLabel = '显示全部',
  hoverHint,
}: CategoryLineChartProps) {
  const seriesSignature = useMemo(() => series.map((s) => s.key).join('\0'), [series])
  const [hiddenKeys, setHiddenKeys] = useState<Set<string>>(() => new Set())
  const [activeIndices, setActiveIndices] = useState<number[] | null>(null)
  useEffect(() => {
    setHiddenKeys(new Set())
    setActiveIndices(null)
  }, [seriesSignature, categories.length])

  const activeSeries = useMemo(
    () => (toggleable ? series.filter((s) => !hiddenKeys.has(s.key)) : series),
    [series, toggleable, hiddenKeys],
  )
  const count = categories.length
  const isNumericX = useMemo(
    () =>
      Array.isArray(xValues) &&
      xValues.length === count &&
      count > 0 &&
      xValues.every((v) => typeof v === 'number' && Number.isFinite(v)),
    [xValues, count],
  )
  const numericXDomain = useMemo(() => {
    if (!isNumericX || !xValues) return null
    let xMin = Infinity
    let xMax = -Infinity
    for (const v of xValues) {
      if (v < xMin) xMin = v
      if (v > xMax) xMax = v
    }
    const xTicks = computeNumericXTicks(xMin, xMax, 6)
    return { xMin, xMax, xTicks }
  }, [isNumericX, xValues])

  const plot = useMemo(() => {
    const source = activeSeries.length > 0 ? activeSeries : series
    const flat: (number | null)[] = []
    for (const s of source) {
      for (const v of s.values) flat.push(v)
    }
    return computeAxisRange(flat, includeZero)
  }, [activeSeries, series, includeZero])

  const tickIndices = useMemo(() => pickTickIndices(count, 8), [count])

  if (count === 0 || series.length === 0) return null

  const { yMin, yMax, ticks } = plot
  const innerW = W - PAD.left - PAD.right
  const innerH = height - PAD.top - PAD.bottom
  const xForNumericValue = (v: number) => {
    if (!numericXDomain || numericXDomain.xMax <= numericXDomain.xMin) {
      return PAD.left + innerW / 2
    }
    return PAD.left + ((v - numericXDomain.xMin) / (numericXDomain.xMax - numericXDomain.xMin)) * innerW
  }
  const x = (i: number) => {
    if (isNumericX && xValues) return xForNumericValue(xValues[i])
    return PAD.left + (count <= 1 ? innerW / 2 : (i / (count - 1)) * innerW)
  }
  const y = (v: number) => PAD.top + ((yMax - v) / (yMax - yMin)) * innerH
  const bandW = count <= 1 ? innerW : innerW / count
  const hoverBands: Array<{ key: string; indices: number[]; x: number; width: number }> = (() => {
    if (!isNumericX || !xValues || !numericXDomain) {
      return categories.map((_, idx) => ({
        key: `cat-${idx}`,
        indices: [idx],
        x: count <= 1 ? PAD.left : Math.max(PAD.left, x(idx) - bandW / 2),
        width: bandW,
      }))
    }
    if (count <= 1 || numericXDomain.xMax <= numericXDomain.xMin) {
      return [
        {
          key: 'num-const',
          indices: Array.from({ length: count }, (_, idx) => idx),
          x: PAD.left,
          width: innerW,
        },
      ]
    }
    const groupsByX = new Map<number, { px: number; indices: number[] }>()
    for (let idx = 0; idx < count; idx += 1) {
      const xv = xValues[idx]
      const existing = groupsByX.get(xv)
      if (existing) {
        existing.indices.push(idx)
      } else {
        groupsByX.set(xv, { px: xForNumericValue(xv), indices: [idx] })
      }
    }
    const ordered = Array.from(groupsByX.entries())
      .map(([xv, group]) => ({ xv, px: group.px, indices: group.indices }))
      .sort((a, b) => a.px - b.px || a.xv - b.xv)
    return ordered.map((item, rank) => {
      const left = rank === 0 ? PAD.left : (ordered[rank - 1].px + item.px) / 2
      const right =
        rank === ordered.length - 1 ? PAD.left + innerW : (item.px + ordered[rank + 1].px) / 2
      return {
        key: `num-${rank}-${item.indices[0]}`,
        indices: item.indices,
        x: left,
        width: Math.max(1, right - left),
      }
    })
  })()
  const activeIndexSet = activeIndices ? new Set(activeIndices) : null
  const xTickY = xLabel ? height - 17 : height - 10

  const toggleKey = (key: string) => {
    setHiddenKeys((prev) => {
      const next = new Set(prev)
      if (next.has(key)) next.delete(key)
      else next.add(key)
      return next
    })
  }

  return (
    <figure className="ies-chart" onMouseLeave={() => setActiveIndices(null)}>
      <figcaption className="ies-chart__legend">
        {series.map((s) => {
          const hidden = toggleable && hiddenKeys.has(s.key)
          if (toggleable) {
            return (
              <button
                key={s.key}
                type="button"
                className={`ies-chart__legend-item ies-chart__legend-btn${hidden ? ' ies-chart__legend-btn--hidden' : ''}`}
                aria-pressed={!hidden}
                onClick={() => toggleKey(s.key)}
              >
                <span className="ies-chart__swatch" style={{ background: s.color }} aria-hidden="true" />
                {s.label}
              </button>
            )
          }
          return (
            <span key={s.key} className="ies-chart__legend-item">
              <span className="ies-chart__swatch" style={{ background: s.color }} aria-hidden="true" />
              {s.label}
            </span>
          )
        })}
        {toggleable && hiddenKeys.size > 0 ? (
          <button
            type="button"
            className="ies-chart__legend-reset"
            onClick={() => setHiddenKeys(new Set())}
          >
            {showAllLabel}
          </button>
        ) : null}
      </figcaption>
      <svg
        viewBox={`0 0 ${W} ${height}`}
        className="ies-chart__svg"
        role="img"
        aria-label={ariaLabel}
        data-x-axis-mode={isNumericX ? 'numeric' : 'category'}
      >
        {ticks.map((tv, i) => (
          <g key={i}>
            <line x1={PAD.left} x2={W - PAD.right} y1={y(tv)} y2={y(tv)} className="ies-chart__grid" />
            <text x={PAD.left - 6} y={y(tv) + 3} className="ies-chart__tick" textAnchor="end">
              {formatAxisValue(tv)}
            </text>
          </g>
        ))}
        {yMin <= 0 && yMax >= 0 ? (
          <line x1={PAD.left} x2={W - PAD.right} y1={y(0)} y2={y(0)} className="ies-chart__zero" />
        ) : null}
        {isNumericX && numericXDomain
          ? numericXDomain.xTicks.map((tv, idx, arr) => (
              <text
                key={`x-${idx}`}
                x={xForNumericValue(tv)}
                y={xTickY}
                className="ies-chart__tick"
                textAnchor={
                  idx === 0 && arr.length > 1
                    ? 'start'
                    : idx === arr.length - 1 && arr.length > 1
                      ? 'end'
                      : 'middle'
                }
              >
                {formatNumericXTick(tv, numericXDomain.xTicks)}
              </text>
            ))
          : tickIndices.map((idx) => (
              <text
                key={idx}
                x={x(idx)}
                y={xTickY}
                className="ies-chart__tick"
                textAnchor={idx === 0 && count > 1 ? 'start' : idx === count - 1 && count > 1 ? 'end' : 'middle'}
              >
                {categories[idx]}
              </text>
            ))}
        {xLabel ? (
          <text x={W / 2} y={height - 2} className="ies-chart__axis-title" textAnchor="middle">
            {xLabel}
          </text>
        ) : null}
        {yLabel ? (
          <text
            x={10}
            y={PAD.top + innerH / 2}
            className="ies-chart__axis-title"
            transform={`rotate(-90 10 ${PAD.top + innerH / 2})`}
            textAnchor="middle"
          >
            {yLabel}
          </text>
        ) : null}
        {hoverBands.map((band) => {
          const cat = categories[band.indices[0]]
          const isBandActive = Boolean(activeIndexSet && band.indices.some((idx) => activeIndexSet.has(idx)))
          const bandLabel = `${cat}: ${activeSeries
            .map(
              (s) =>
                `${s.label} ${band.indices.map((idx) => formatReadoutValue(s, idx, unit)).join(' / ')}`,
            )
            .join(', ')}`
          return (
            <rect
              key={band.key}
              x={band.x}
              y={PAD.top}
              width={band.width}
              height={innerH}
              className={`ies-chart__hover-band${isBandActive ? ' ies-chart__hover-band--active' : ''}`}
              tabIndex={0}
              role="button"
              aria-label={bandLabel}
              onMouseEnter={() => setActiveIndices(band.indices)}
              onFocus={() => setActiveIndices(band.indices)}
            />
          )
        })}
        {activeSeries.map((s) => {
          const segs = toPolylineSegments(s.values, x, y)
          const baselineY = y(Math.min(Math.max(0, yMin), yMax))
          return (
            <g key={s.key} style={{ pointerEvents: 'none' }}>
              {fillArea
                ? segs.map((pts, segIdx) => {
                    const tokens = pts.split(' ')
                    const firstX = tokens[0]?.split(',')[0]
                    const lastX = tokens[tokens.length - 1]?.split(',')[0]
                    if (!firstX || !lastX) return null
                    return (
                      <polygon
                        key={`area-${segIdx}`}
                        fill={s.color}
                        fillOpacity="0.18"
                        points={`${firstX},${baselineY.toFixed(1)} ${pts} ${lastX},${baselineY.toFixed(1)}`}
                      />
                    )
                  })
                : null}
              {segs.map((pts, segIdx) => (
                <polyline
                  key={segIdx}
                  className="ies-chart__line"
                  fill="none"
                  stroke={s.color}
                  strokeWidth="2"
                  strokeDasharray={s.dashed ? '5 3' : undefined}
                  strokeLinejoin="round"
                  strokeLinecap="round"
                  points={pts}
                />
              ))}
              {count <= 48
                ? s.values.map((v, idx) =>
                    v !== null && Number.isFinite(v) ? (
                      <circle
                        key={idx}
                        cx={x(idx)}
                        cy={y(v)}
                        r={activeIndexSet?.has(idx) ? 4.5 : 3}
                        fill={s.color}
                        stroke="var(--ies-color-surface)"
                        strokeWidth="1.2"
                      >
                        <title>{`${categories[idx]} · ${s.label}: ${formatReadoutValue(s, idx, unit)}`}</title>
                      </circle>
                    ) : null,
                  )
                : null}
            </g>
          )
        })}
      </svg>
      {activeIndices && activeIndices.length > 0 && activeIndices[0] < count ? (
        <div className="ies-chart__readout" aria-live="polite">
          <span className="ies-chart__readout-cat">{categories[activeIndices[0]]}</span>
          {activeSeries.map((s) => (
            <span key={s.key} className="ies-chart__readout-item">
              <span className="ies-chart__swatch" style={{ background: s.color }} aria-hidden="true" />
              {s.label}: {activeIndices.map((idx) => formatReadoutValue(s, idx, unit)).join(' / ')}
            </span>
          ))}
        </div>
      ) : hoverHint ? (
        <div className="ies-chart__readout">{hoverHint}</div>
      ) : null}
    </figure>
  )
}

export interface ScatterPoint {
  id: string
  x: number
  y: number
  label: string
  color?: string
}

export interface ScatterChartProps {
  points: ScatterPoint[]
  ariaLabel: string
  xLabel: string
  yLabel: string
  selectedId?: string | null
  onSelect?: (id: string) => void
  width?: number
  height?: number
}

/** 通用二维散点图(可选中点查看提示)。 */
export function ScatterChart({
  points,
  ariaLabel,
  xLabel,
  yLabel,
  selectedId,
  onSelect,
  width = W,
  height = 300,
}: ScatterChartProps) {
  const plot = useMemo(() => {
    let xMin = Infinity
    let xMax = -Infinity
    let yMin = Infinity
    let yMax = -Infinity
    for (const p of points) {
      if (p.x < xMin) xMin = p.x
      if (p.x > xMax) xMax = p.x
      if (p.y < yMin) yMin = p.y
      if (p.y > yMax) yMax = p.y
    }
    if (!Number.isFinite(xMin) || !Number.isFinite(xMax)) {
      xMin = 0
      xMax = 1
    }
    if (!Number.isFinite(yMin) || !Number.isFinite(yMax)) {
      yMin = 0
      yMax = 1
    }
    if (xMin === xMax) {
      xMin -= 1
      xMax += 1
    }
    if (yMin === yMax) {
      yMin -= 1
      yMax += 1
    }
    const padX = (xMax - xMin) * 0.08
    const padY = (yMax - yMin) * 0.08
    return { xMin: xMin - padX, xMax: xMax + padX, yMin: yMin - padY, yMax: yMax + padY }
  }, [points])

  const innerW = width - PAD.left - PAD.right
  const innerH = height - PAD.top - PAD.bottom
  const x = (v: number) => PAD.left + ((v - plot.xMin) / (plot.xMax - plot.xMin)) * innerW
  const y = (v: number) => PAD.top + ((plot.yMax - v) / (plot.yMax - plot.yMin)) * innerH

  if (points.length === 0) return null

  return (
    <svg
      viewBox={`0 0 ${width} ${height}`}
      className="ies-chart__svg"
      role="img"
      aria-label={ariaLabel}
    >
      <line
        x1={PAD.left}
        x2={PAD.left}
        y1={PAD.top}
        y2={PAD.top + innerH}
        className="ies-chart__axis"
      />
      <line
        x1={PAD.left}
        x2={PAD.left + innerW}
        y1={PAD.top + innerH}
        y2={PAD.top + innerH}
        className="ies-chart__axis"
      />
      <text
        x={PAD.left}
        y={PAD.top + innerH + 16}
        textAnchor="middle"
        className="ies-chart__tick"
      >
        {formatAxisValue(plot.xMin)}
      </text>
      <text
        x={PAD.left + innerW}
        y={PAD.top + innerH + 16}
        textAnchor="middle"
        className="ies-chart__tick"
      >
        {formatAxisValue(plot.xMax)}
      </text>
      <text x={PAD.left - 6} y={PAD.top + innerH} textAnchor="end" className="ies-chart__tick">
        {formatAxisValue(plot.yMin)}
      </text>
      <text x={PAD.left - 6} y={PAD.top} textAnchor="end" className="ies-chart__tick">
        {formatAxisValue(plot.yMax)}
      </text>
      <text
        x={PAD.left + innerW / 2}
        y={height - 2}
        textAnchor="middle"
        className="ies-chart__axis-title"
      >
        {xLabel}
      </text>
      <text
        x={9}
        y={PAD.top + innerH / 2}
        transform={`rotate(-90 9 ${PAD.top + innerH / 2})`}
        textAnchor="middle"
        className="ies-chart__axis-title"
      >
        {yLabel}
      </text>
      {points.map((p) => {
        const selected = p.id === selectedId
        return (
          <circle
            key={p.id}
            cx={x(p.x)}
            cy={y(p.y)}
            r={selected ? 6 : 4}
            style={!selected && p.color ? { fill: p.color } : undefined}
            className={
              selected
                ? 'ies-scatter__point ies-scatter__point--selected'
                : 'ies-scatter__point'
            }
            tabIndex={0}
            role="button"
            aria-label={p.label}
            aria-pressed={selected || undefined}
            onClick={() => onSelect?.(p.id)}
            onKeyDown={(event) => {
              if ((event.key === 'Enter' || event.key === ' ') && onSelect) {
                event.preventDefault()
                onSelect(p.id)
              }
            }}
          >
            <title>{p.label}</title>
          </circle>
        )
      })}
    </svg>
  )
}
