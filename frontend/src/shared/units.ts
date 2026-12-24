/**
 * 前端公共币种常量、币种别名规范化与分辨率步数工具（单源真值）。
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

/** 从完整单位字符串（如 "元/kWh"、"USD/kW"）或币种别名提取规范 ISO 币种代码。 */
export function normalizeCurrencyUnitHead(unit: string | null | undefined): string | null {
  if (!unit) return null
  const trimmed = unit.trim()
  if (!trimmed) return null
  const slashIdx = trimmed.indexOf('/')
  const head = (slashIdx >= 0 ? trimmed.slice(0, slashIdx) : trimmed).trim()
  if (!head) return null
  return CURRENCY_ALIAS_MAP[head] ?? CURRENCY_ALIAS_MAP[head.toLowerCase()] ?? head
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
