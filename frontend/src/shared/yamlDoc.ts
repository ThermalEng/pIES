/**
 * 通用 YAML 1.2 / JSON 文档纯解析与序列化工具（供财务规则与设备经济参数共享）。
 *
 * - YAML 1.2 原生兼容粘贴的 JSON 文本。
 * - 保留十进制金额/单价/比例原文（{ value, unit } 原子及 payments[].ratio），
 *   避免经 JS Number 丢失精度或触碰后端严格字符串校验。
 */
import { isMap, isScalar, isSeq, parseDocument, stringify } from 'yaml'
import type { ParsedNode } from 'yaml'

function preserveDecimalAtoms(ast: ParsedNode | null, jsVal: unknown): void {
  if (!ast || jsVal === null || typeof jsVal !== 'object') return
  if (isMap(ast) && !Array.isArray(jsVal)) {
    const obj = jsVal as Record<string, unknown>
    const hasUnit = ast.has('unit')
    for (const pair of ast.items) {
      if (!isScalar(pair.key)) continue
      const key = String(pair.key.value)
      const valNode = pair.value
      if (!valNode) continue
      if (isScalar(valNode) && typeof valNode.value === 'number') {
        if ((key === 'value' && hasUnit) || key === 'ratio') {
          if (valNode.source) obj[key] = valNode.source
        }
      } else {
        preserveDecimalAtoms(valNode as ParsedNode, obj[key])
      }
    }
    return
  }
  if (isSeq(ast) && Array.isArray(jsVal)) {
    for (let i = 0; i < ast.items.length && i < jsVal.length; i += 1) {
      preserveDecimalAtoms(ast.items[i] as ParsedNode, jsVal[i])
    }
  }
}

export function parseYamlOrJsonObject(
  text: string,
): {
  value: Record<string, unknown> | null
  errorKind: 'empty' | 'not_object' | 'syntax' | null
  detail?: string
  line?: number
  col?: number
} {
  if (!text.trim()) return { value: null, errorKind: 'empty' }
  const doc = parseDocument(text, { uniqueKeys: true, strict: true })
  if (doc.errors.length > 0) {
    const firstPos = doc.errors[0]?.linePos?.[0]
    return {
      value: null,
      errorKind: 'syntax',
      detail: doc.errors.map((e) => e.message).join('; '),
      ...(firstPos ? { line: firstPos.line, col: firstPos.col } : {}),
    }
  }
  if (!isMap(doc.contents)) {
    return { value: null, errorKind: 'not_object' }
  }
  const parsed = doc.toJS({ maxAliasCount: 0 }) as unknown
  if (typeof parsed !== 'object' || parsed === null || Array.isArray(parsed)) {
    return { value: null, errorKind: 'not_object' }
  }
  preserveDecimalAtoms(doc.contents, parsed)
  return { value: parsed as Record<string, unknown>, errorKind: null }
}

export function serializeYamlDoc(value: unknown): string {
  if (value === null || value === undefined) return ''
  return stringify(value, { lineWidth: 0 })
}
