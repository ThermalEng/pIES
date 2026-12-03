import { useI18n } from '../i18n'
import type { EngineeringLocale, EngineeringSemantics, LocalizedEngineeringText } from '../types'
import './engineering-help.css'

export function engineeringText(text: LocalizedEngineeringText | undefined, locale: 'zh' | 'en') {
  const key: EngineeringLocale = locale === 'zh' ? 'zh-CN' : 'en-US'
  return text?.[key] ?? text?.[key === 'zh-CN' ? 'en-US' : 'zh-CN']
}

export function engineeringDescription(zh: string, en: string): EngineeringSemantics {
  return { description: { 'zh-CN': zh, 'en-US': en } }
}

export function EngineeringHelp({ name, semantics }: { name: string; semantics?: EngineeringSemantics }) {
  const { locale } = useI18n()
  const lines = [semantics?.description, semantics?.direction, semantics?.basis, semantics?.example]
    .map((line) => engineeringText(line, locale))
    .filter((line): line is string => Boolean(line))
  if (lines.length === 0) return null
  return (
    <details className="ies-engineering-help">
      <summary aria-label={locale === 'zh' ? `${name} 的工程说明` : `Engineering guidance for ${name}`}>?</summary>
      <div className="ies-engineering-help__text">
        {[...new Set(lines)].map((line) => <p key={line}>{line}</p>)}
      </div>
    </details>
  )
}
