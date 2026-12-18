/**
 * 通用双语本地化文本解析辅助（零 React 依赖，供评价报告、插件指标/预设与市场目录共用）。
 *
 * 兼容：
 * - 纯字符串（既有 1.0.0 单语文本）；
 * - `{"zh-CN"?: string, "en-US"?: string}`（plugin.yaml / ies.evaluation-report@1.0.0）；
 * - `{"zh_cn"?: string, "en_us"?: string}`（ies.market-index@1.0.0）。
 */

export type LocalizedTextMap = {
  'zh-CN'?: string
  'en-US'?: string
  zh_cn?: string
  en_us?: string
}

export type LocalizedTextValue = string | LocalizedTextMap

const LOCALIZED_KEYS = new Set(['zh-CN', 'en-US', 'zh_cn', 'en_us'])

/** 判断任意值是否为纯双语本地化映射对象（所有键均属于中英语言键且至少含一条非空字符串）。 */
export function isLocalizedTextMap(value: unknown): value is LocalizedTextMap {
  if (value === null || typeof value !== 'object' || Array.isArray(value)) return false
  const entries = Object.entries(value as Record<string, unknown>)
  if (entries.length === 0) return false
  let hasNonEmptyString = false
  for (const [k, v] of entries) {
    if (!LOCALIZED_KEYS.has(k)) return false
    if (v !== undefined && v !== null && typeof v !== 'string') return false
    if (typeof v === 'string' && v.trim() !== '') hasNonEmptyString = true
  }
  return hasNonEmptyString
}

/** 按当前界面语言解析纯字符串或双语本地化对象，缺失首选语种时显式回退至另一可用语种。 */
export function resolveLocalizedText(
  value: unknown,
  locale: 'zh' | 'en',
  fallback = '',
): string {
  if (typeof value === 'string') return value
  if (value !== null && typeof value === 'object' && !Array.isArray(value)) {
    const rec = value as Record<string, unknown>
    const zhVal =
      typeof rec['zh-CN'] === 'string' && rec['zh-CN'].trim()
        ? rec['zh-CN']
        : typeof rec.zh_cn === 'string' && rec.zh_cn.trim()
          ? rec.zh_cn
          : ''
    const enVal =
      typeof rec['en-US'] === 'string' && rec['en-US'].trim()
        ? rec['en-US']
        : typeof rec.en_us === 'string' && rec.en_us.trim()
          ? rec.en_us
          : ''
    const primary = locale === 'en' ? enVal : zhVal
    const secondary = locale === 'en' ? zhVal : enVal
    if (primary) return primary
    if (secondary) return secondary
  }
  return fallback
}
