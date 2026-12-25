/**
 * 前端公共币种常量、币种别名映射与分辨率步数工具（单源真值）。
 */

export const SUPPORTED_CURRENCIES = ['CNY', 'USD', 'EUR', 'JPY', 'GBP'] as const
export type SupportedCurrency = (typeof SUPPORTED_CURRENCIES)[number]

/** 币种别名 → ISO 4217 规范代码（与 contracts/public_format.py 保持一致）。 */
export const CURRENCY_ALIAS_MAP: Readonly<Record<string, SupportedCurrency>> = {
  CNY: 'CNY',
  cny: 'CNY',
  元: 'CNY',
  人民币: 'CNY',
  USD: 'USD',
  usd: 'USD',
  美元: 'USD',
  EUR: 'EUR',
  eur: 'EUR',
  欧元: 'EUR',
  JPY: 'JPY',
  jpy: 'JPY',
  日元: 'JPY',
  GBP: 'GBP',
  gbp: 'GBP',
  英镑: 'GBP',
}

/** 按时间分辨率返回每日步数（单源）。 */
export function stepsPerDayForResolution(resolution: string | null | undefined): number {
  if (resolution === '15min') return 96
  if (resolution === '30min') return 48
  return 24
}

/** 计算项目基线全运营期总步数（含闰年）。 */
export function computeProjectHorizonSteps(
  baseline: { resolution?: string | null; start_year?: number | null; operation_years?: number | null } | null | undefined,
): number | null {
  if (!baseline || !baseline.start_year || !baseline.operation_years) return null
  const stepsPerDay = stepsPerDayForResolution(baseline.resolution)
  let total = 0
  for (let i = 0; i < baseline.operation_years; i += 1) {
    const y = baseline.start_year + i
    const isLeap = (y % 4 === 0 && y % 100 !== 0) || y % 400 === 0
    total += (isLeap ? 366 : 365) * stepsPerDay
  }
  return total
}

const REGION_CODE_RE = /^[A-Z]{2}(?:-[A-Za-z0-9]+)?$/

/**
 * 按 ISO 3166-1 alpha-2 前两位通过 Unicode Regional Indicator 算法通用派生国旗/地区旗帜 Emoji。
 * 非 ISO-2 或 CUSTOM 代码返回 null（调用方优雅降级为纯文本徽标）。
 */
export function regionCodeToFlagEmoji(code: string | null | undefined): string | null {
  if (!code) return null
  const trimmed = code.trim()
  if (!trimmed || trimmed === 'CUSTOM' || !REGION_CODE_RE.test(trimmed)) return null
  const iso2 = trimmed.slice(0, 2)
  const a = iso2.charCodeAt(0)
  const b = iso2.charCodeAt(1)
  if (a < 65 || a > 90 || b < 65 || b > 90) return null
  return String.fromCodePoint(0x1f1e6 + (a - 65), 0x1f1e6 + (b - 65))
}

const UNITY_DIMENSIONLESS_TOKENS = new Set([
  '1',
  '-',
  '无量纲',
  'dimensionless',
])

const AFFINE_TEMPERATURE_TOKENS = new Set([
  'c',
  '℃',
  '°c',
  '摄氏度',
  'f',
  '华氏度',
])

function normalizeReciprocalUnitToken(rawToken: string): string | null {
  const token = rawToken.trim()
  if (!token) return null
  const low = token.toLowerCase()
  if (UNITY_DIMENSIONLESS_TOKENS.has(low)) return null
  if (AFFINE_TEMPERATURE_TOKENS.has(low)) return 'K'
  return token
}

/**
 * 由结算币种与设备参数单位推导按规模乘算单价的合法单位串（`currency / propUnit`）。
 *
 * 严格遵循 `contracts/public_format.py` 公开单位文法：
 * - 无参数或无量纲单位（`""` / `"1"` / `"-"` / `"无量纲"` / `"dimensionless"`）→ `currency`（如 `CNY`）
 * - 简单单位（`kWp` / `kW` / `kWh` / `K` / `m²` / `%`）→ `${currency}/${propUnit}`（如 `CNY/kWp`）
 * - 含 `/` 复合单位（如 `W/m2`、`kWh/m3`、`kg/m2/h`）：禁止括号且连续 `/` 按 `a/(b·c)` 解析，
 *   倒数归一为 `${currency}·${den}/${num}`（如 `CNY·m2/W`、`CNY·m3/kWh`）；若分子无量纲（如 `1/K`）→ `CNY·K`
 * - 仿射温度单位（`C` / `°C` / `℃` / `F`）禁止进入复合/分母，替换为同量纲线性温标 `K`（如 `CNY/K`）
 */
export function deriveLinearUnitCostUnit(
  currency: string,
  propUnit?: string | null,
): string {
  const cur = (currency || 'CNY').trim() || 'CNY'
  const raw = (propUnit ?? '').trim()
  if (!raw || raw.includes('(') || raw.includes(')')) return cur

  const parts = raw.split('/')
  if (parts.some((seg) => !seg.trim())) return cur

  const parseSide = (part: string): string[] | null => {
    const rawTokens = part.split(/[·*]/)
    const out: string[] = []
    for (const tok of rawTokens) {
      const trimmed = tok.trim()
      if (!trimmed) return null
      const norm = normalizeReciprocalUnitToken(trimmed)
      if (norm !== null) out.push(norm)
    }
    return out
  }

  const propNum = parseSide(parts[0])
  if (propNum === null) return cur

  const propDen: string[] = []
  for (const seg of parts.slice(1)) {
    const parsed = parseSide(seg)
    if (parsed === null) return cur
    propDen.push(...parsed)
  }

  const numStr = propDen.length > 0 ? `${cur}·${propDen.join('·')}` : cur
  if (propNum.length === 0) return numStr
  return `${numStr}/${propNum.join('·')}`
}

/**
 * 由结算币种与可选规模参数单位推导年度固定维护费（`annual_constant`）单价单位串（`currency / propUnit / a`）：
 * - 固定年费（无参数）或无量纲参数 → `${currency}/a`（如 `CNY/a`）
 * - 简单参数单位（如 `kWp`）→ `${currency}/kWp/a`
 * - 含 `/` 复合参数单位（如 `W/m2`）→ `${currency}·m2/W/a`
 */
export function deriveAnnualConstantUnitCostUnit(
  currency: string,
  propUnit?: string | null,
): string {
  return `${deriveLinearUnitCostUnit(currency, propUnit)}/a`
}

/** 由端口流量单位推导月累计量/积分量默认单位（功率默认 kWh；体积/质量流量去 `/h` 后缀）。 */
export function defaultEnergyVolumeUnit(portUnit: string | null | undefined): string {
  const trimmed = (portUnit ?? '').trim()
  if (
    !trimmed
    || trimmed === 'kW'
    || trimmed === 'MW'
    || trimmed === 'W'
    || trimmed === 'GW'
    || trimmed === 'kWp'
    || trimmed === 'MWp'
  ) {
    return 'kWh'
  }
  if (trimmed.endsWith('/h') && trimmed.length > 2) {
    return trimmed.slice(0, -2)
  }
  return trimmed
}

/** 由结算币种、端口物理单位与聚合方式推导端口流量维护费（`interface_flow`）默认单价单位。 */
export function deriveInterfaceFlowUnitCostUnit(
  currency: string,
  portUnit: string | null | undefined,
  aggregation: 'integrate_positive' | 'sum_positive' = 'integrate_positive',
): string {
  const cur = (currency || 'CNY').trim() || 'CNY'
  if (aggregation === 'sum_positive') {
    const raw = (portUnit ?? '').trim()
    return raw ? deriveLinearUnitCostUnit(cur, raw) : `${cur}/kW`
  }
  return deriveLinearUnitCostUnit(cur, defaultEnergyVolumeUnit(portUnit))
}
