/**
 * 国际化:双语消息表 + I18nProvider + useI18n()。
 *
 * - 键结构统一为 "ies.<域>.<...>",默认语言 zh。
 * - t(key, params) 负责 {name} 占位插值;缺失键回退返回键本身(开发期 console.warn)。
 * - 诊断/错误渲染:translateDiagnostic / translateError 直接消费后端
 *   Diagnostic 与 ApiError 的 message_key + params + fix_hint_key(契约 P3:
 *   后端只输出消息键与参数,文案仅存在于前端 locale 资源)。
 */

import { createContext, createElement, useCallback, useContext, useMemo, useState } from 'react'
import type { ReactNode } from 'react'
import { readBrowserPreference, writeBrowserPreference } from '../shared/browserPreferences'

import type { Diagnostic } from '../types'
import { ApiError } from '../types'
import { messagesEn } from './messages_en'
import { messagesZh } from './messages_zh'
import { PAGE_MESSAGES_EN, PAGE_MESSAGES_ZH } from './pageMessages'

export type Locale = 'zh' | 'en'

export type MessageKey = string

/** 语言偏好存储键。 */
const LOCALE_STORAGE_KEY = 'pies.locale'

/** 消息表注册表:语言 -> 统一键表(惰性合并全局表与页面分文件资源，规避循环导入求值顺序问题)。 */
let mergedMessages: Record<Locale, Record<string, string>> | null = null

function getMessages(lang: Locale): Record<string, string> {
  if (!mergedMessages) {
    mergedMessages = {
      zh: { ...messagesZh, ...PAGE_MESSAGES_ZH },
      en: { ...messagesEn, ...PAGE_MESSAGES_EN },
    }
  }
  return mergedMessages[lang]
}

/** 当前语言(模块级,供非 React 环境如 lib/format 使用)。 */
let currentLocale: Locale = 'zh'

/** 根据浏览器语言偏好列表推导默认语言: 命中 zh* -> zh, en* -> en, 其他非中文语言 -> en, 无浏览器语言信息 -> zh。 */
export function detectBrowserLocale(
  languages?: readonly string[] | null,
  fallbackLanguage?: string | null,
): Locale {
  const candidates: string[] = []
  if (Array.isArray(languages)) {
    for (const item of languages) {
      if (typeof item === 'string' && item.trim()) candidates.push(item.trim().toLowerCase())
    }
  }
  if (candidates.length === 0 && typeof fallbackLanguage === 'string' && fallbackLanguage.trim()) {
    candidates.push(fallbackLanguage.trim().toLowerCase())
  }
  for (const tag of candidates) {
    if (tag.startsWith('zh')) return 'zh'
    if (tag.startsWith('en')) return 'en'
  }
  return candidates.length > 0 ? 'en' : 'zh'
}

export function resolveLocale(
  preferred: string | null,
  languages?: readonly string[] | null,
  fallbackLanguage?: string | null,
): Locale {
  if (preferred === 'zh' || preferred === 'en') return preferred
  const nav = typeof navigator !== 'undefined' ? navigator : undefined
  return detectBrowserLocale(
    languages !== undefined ? languages : nav?.languages,
    fallbackLanguage !== undefined ? fallbackLanguage : nav?.language,
  )
}

/** 读取持久化的语言偏好(缺省 zh)。 */
export function getLocale(): Locale {
  return currentLocale
}

/** 渲染插值参数:文案内 {name} 占位符替换为 params 中的值。 */
export function interpolate(template: string, params?: Record<string, unknown> | null): string {
  if (!params) return template
  return template.replace(/\{(\w+)\}/g, (match, name: string) => {
    const value = params[name]
    if (value === undefined || value === null) return match
    return Array.isArray(value) ? value.join(', ') : String(value)
  })
}

/**
 * 模块级翻译函数(可在 hook 之外使用,如 lib/format)。
 * @param key      消息键(如 ies.diag.data.ts_dup)
 * @param params   插值参数(与后端 params 字段一致)
 * @param locale   指定语言(缺省用当前语言)
 */
export function translate(
  key: MessageKey,
  params?: Record<string, unknown> | null,
  locale?: Locale,
): string {
  const lang = locale ?? currentLocale
  const table = getMessages(lang)
  const template = table[key]
  if (template === undefined) {
    // 缺失键:开发期提示,运行期回退键名(便于排查后端新增键)。
    if (import.meta.env?.DEV) {
      console.warn(`[i18n] 缺失消息键: ${key} (${lang})`)
    }
    return key
  }
  return interpolate(template, params)
}

function hasResolvedTranslation(rendered: string, key: string): boolean {
  return Boolean(rendered) && rendered !== key && !/\{[a-zA-Z0-9_]+\}/.test(rendered)
}

/** 将后端诊断对象渲染为文案(消息 + 可选修复建议)。 */
export function translateDiagnostic(diag: Diagnostic): string {
  let params = diag.params
  if (diag.source === 'task') {
    const reasonCode =
      typeof params?.reason_code === 'string' && params.reason_code.trim()
        ? params.reason_code.trim()
        : null
    if (reasonCode) {
      const reasonKey = `ies.task.reason.${reasonCode}`
      const reasonText = translate(reasonKey)
      if (reasonText !== reasonKey) {
        params = { ...params, reason: reasonText }
      }
    }
    const stageCode =
      typeof params?.stage === 'string' && params.stage.trim()
        ? params.stage.trim()
        : null
    if (stageCode) {
      const stageKey = `ies.task.stage.${stageCode}`
      const stageText = translate(stageKey)
      if (stageText !== stageKey) {
        params = { ...params, stage: stageText }
      } else {
        const colonIdx = stageCode.indexOf(':')
        if (colonIdx > 0) {
          const prefix = stageCode.slice(0, colonIdx)
          const suffix = stageCode.slice(colonIdx + 1)
          const prefixKey = `ies.task.stage.${prefix}`
          const prefixText = translate(prefixKey)
          if (prefixText !== prefixKey && suffix) {
            params = { ...params, stage: `${prefixText} (${suffix})` }
          }
        }
      }
    }
  }
  const rendered = translate(diag.message_key, params)
  const detail = typeof diag.params?.detail === 'string' && diag.params.detail.trim()
    ? diag.params.detail.trim()
    : null
  if (detail && (rendered === diag.message_key || /\{[a-zA-Z0-9_]+\}/.test(rendered))) {
    return detail
  }
  return rendered
}

function localizeErrorParams(params?: Record<string, unknown> | null): Record<string, unknown> | undefined {
  if (!params) return undefined
  const expectedType = params.expected_type
  if (typeof expectedType !== 'string' || !expectedType.trim()) return params
  const typeKey = `ies.finance.type.${expectedType.trim()}`
  const translated = translate(typeKey)
  return translated !== typeKey ? { ...params, expected_type: translated } : params
}

/** 将后端错误信封(ApiError)渲染为文案。 */
export function translateError(err: ApiError): string {
  // 405 等 HTTP 信封的 status_code 是权威可诊断内容；通用英文
  // detail (如 Method Not Allowed) 不应掩盖本地化的精确状态码。
  if (err.message_key === 'ies.error.http_exception'
    && typeof err.params?.status_code === 'number') {
    return translate(err.message_key, err.params)
  }

  // 1. 聚合诊断(params.diagnostics): 优先翻译每项 message_key + params，完整保留所有项
  if (Array.isArray(err.params?.diagnostics) && err.params.diagnostics.length > 0) {
    const formatted = err.params.diagnostics.map((d) => {
      if (typeof d === 'object' && d !== null) {
        const diag = d as Record<string, unknown>
        if (typeof diag.message_key === 'string' && diag.message_key) {
          const rendered = translate(
            diag.message_key as MessageKey,
            localizeErrorParams(diag.params as Record<string, unknown> | undefined),
          )
          if (hasResolvedTranslation(rendered, diag.message_key)) {
            return typeof diag.code === 'string' && diag.code ? `${diag.code}: ${rendered}` : rendered
          }
        }
        if (typeof diag.detail === 'string' && diag.detail.trim()) {
          return diag.detail.trim()
        }
        if (diag.code) return String(diag.code)
      }
      return String(d)
    }).filter(Boolean)
    if (formatted.length > 0) {
      return formatted.join('; ')
    }
  }

  // 2. 尝试顶层国际化消息键（优先于裸 params.detail）
  if (err.message_key) {
    const rendered = translate(err.message_key, localizeErrorParams(err.params))
    if (hasResolvedTranslation(rendered, err.message_key)) {
      return rendered
    }
  }

  // 3. 消息键缺失或未完全插值时，回退至公开详情(params.detail)
  const detail = typeof err.params?.detail === 'string' && err.params.detail.trim()
    ? err.params.detail.trim()
    : null
  if (detail) return detail

  // 4. 无详情/未匹配/含未替换占位符时：显示本地化通用提示及错误码，不显示原始键或未替换占位符
  if (err.code && err.code !== 'API-UNKNOWN') {
    return translate('ies.error.operation_failed_with_code', { code: err.code })
  }
  return translate('ies.error.operation_failed')
}

/** 提取后端诊断技术详情(错误码/位置/原始 detail/raw_detail/参数), 供页面可折叠排查。 */
export function formatErrorTechnicalDetails(err: unknown): string | null {
  if (!(err instanceof ApiError)) return null
  const parts: string[] = []
  if (err.code && err.code !== 'API-UNKNOWN') parts.push(`code=${err.code}`)
  if (err.location) parts.push(`location=${JSON.stringify(err.location)}`)
  if (typeof err.params?.detail === 'string' && err.params.detail.trim()) {
    parts.push(`detail=${err.params.detail.trim()}`)
  }
  if (typeof err.params?.raw_detail === 'string' && err.params.raw_detail.trim()) {
    parts.push(`raw_detail=${err.params.raw_detail.trim()}`)
  }
  if (err.params && Object.keys(err.params).length > 0) {
    parts.push(`params=${JSON.stringify(err.params)}`)
  }
  return parts.length > 0 ? parts.join('\n') : null
}

/** 任意异常 → 用户可读文案:ApiError 走 translateError,其余统一"未知错误"兜底。 */
export function errorMessage(err: unknown): string {
  if (err instanceof ApiError) return translateError(err)
  return translate('ies.error.unknown', { reason: String(err) })
}

interface I18nContextValue {
  /** 当前语言。 */
  locale: Locale
  /** 切换语言(持久化并更新 document.lang)。 */
  setLocale: (locale: Locale) => void
  /** 翻译(基于当前语言)。 */
  t: (key: MessageKey, params?: Record<string, unknown>) => string
  /** 同 t,但可显式指定语言。 */
  translate: (key: MessageKey, params?: Record<string, unknown>, locale?: Locale) => string
}

const I18nContext = createContext<I18nContextValue | null>(null)

/** Restore the browser preference before React mounts, like the theme. */
export function initializeLocale(): Locale {
  const locale = resolveLocale(readBrowserPreference(LOCALE_STORAGE_KEY))
  applyLocale(locale)
  return locale
}

/** Keep non-React formatters and document language current before rendering. */
function applyLocale(locale: Locale): void {
  currentLocale = locale
  document.documentElement.lang = locale === 'zh' ? 'zh-CN' : 'en'
}

/** 国际化 Provider:包裹应用根节点。 */
export function I18nProvider({ children }: { children: ReactNode }) {
  const [locale, setLocaleState] = useState<Locale>(getLocale)

  const setLocale = useCallback((next: Locale) => {
    applyLocale(next)
    setLocaleState(next)
    writeBrowserPreference(LOCALE_STORAGE_KEY, next)
  }, [])

  const value = useMemo<I18nContextValue>(
    () => ({
      locale,
      setLocale,
      t: (key, params) => translate(key, params, locale),
      translate: (key, params, lang) => translate(key, params, lang ?? locale),
    }),
    [locale, setLocale],
  )

  // 本文件为 .ts(非 .tsx),故用 createElement 而非 JSX 渲染 Provider
  return createElement(I18nContext.Provider, { value }, children)
}

/**
 * 使用国际化:t(key, params) 翻译当前语言文案。
 * 必须在 <I18nProvider> 内调用。
 */
export function useI18n(): I18nContextValue {
  const ctx = useContext(I18nContext)
  if (!ctx) {
    throw new Error('useI18n 必须在 <I18nProvider> 内使用')
  }
  return ctx
}
