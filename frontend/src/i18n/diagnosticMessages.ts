/**
 * 单源诊断与修复建议文案适配层（1.11.0-S2）。
 *
 * 直接导入仓库根 `contracts/diagnostics/messages-1.0.0.json`（Docker 构建镜像中位于
 * `/contracts/diagnostics/messages-1.0.0.json`，相对路径 `../../../contracts/...` 在
 * 本地源码与容器 `/app/src/i18n/` 中完全一致），将 `zh-CN` / `en-US` 映射到前端既有
 * `zh` / `en` 语言键，不改变全站 `Locale` 类型。
 */

import diagnosticCatalog from '../../../contracts/diagnostics/messages-1.0.0.json'

interface DiagnosticMessageEntry {
  'zh-CN': string
  'en-US': string
  agent?: string
}

interface DiagnosticCatalog {
  messages: Record<string, DiagnosticMessageEntry>
  fix_hints: Record<string, DiagnosticMessageEntry>
}

const catalog = diagnosticCatalog as DiagnosticCatalog

function projectLocale(lang: 'zh-CN' | 'en-US'): Record<string, string> {
  const out: Record<string, string> = {}
  for (const [key, entry] of Object.entries(catalog.messages)) {
    out[key] = entry[lang]
  }
  for (const [key, entry] of Object.entries(catalog.fix_hints)) {
    out[key] = entry[lang]
  }
  return out
}

export const diagnosticMessagesZh: Record<string, string> = projectLocale('zh-CN')
export const diagnosticMessagesEn: Record<string, string> = projectLocale('en-US')
