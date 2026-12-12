/**
 * 计算配置（CalculationConfig）表单草稿与 YAML 文档双向编解码器。
 *
 * - YAML 1.2 原生兼容直接粘贴 JSON 文本；不引入第二套后端协议。
 * - 默认序列化省略固定协议常量 schema / schema_version，保存与解析时自动补齐；
 *   若用户在 YAML 中显式写出或附带额外顶层键，均按原样校验/保留，绝不静默丢弃。
 */

import { isMap, parseDocument, stringify } from 'yaml'
import type { CalculationConfigBody } from '../../types'

export const CALC_CONFIG_SCHEMA = 'ies.calculation-config'
export const CALC_CONFIG_SCHEMA_VERSION = '1.0.0'

export interface CalcConfigFormDraft {
  mode: string
  generator: string
  solver: string
  algorithm: string
  precision: string
  timeLimit: string
  seed: string
  outputs: string[]
  predictions: CalculationConfigBody['predictions']
  evaluators: CalculationConfigBody['evaluators']
  options: Record<string, unknown>
}

export const KNOWN_CALC_CONFIG_KEYS = new Set([
  'schema',
  'schema_version',
  'mode',
  'precision',
  'time_limit_seconds',
  'seed',
  'outputs',
  'generator',
  'solver',
  'algorithm',
  'predictions',
  'evaluators',
  'options',
])

export function emptyCalcConfigDraft(timeLimitSeconds?: number): CalcConfigFormDraft {
  return {
    mode: '',
    generator: '',
    solver: '',
    algorithm: '',
    precision: '',
    timeLimit: timeLimitSeconds !== undefined && Number.isFinite(timeLimitSeconds) ? String(timeLimitSeconds) : '',
    seed: '',
    outputs: [],
    predictions: [],
    evaluators: [],
    options: {},
  }
}

export function calcConfigDraftFromBody(body: CalculationConfigBody): CalcConfigFormDraft {
  return {
    mode: body.mode ?? '',
    generator: body.generator ?? '',
    solver: body.solver ?? '',
    algorithm: body.algorithm ?? '',
    precision: body.precision ?? '',
    timeLimit: Number.isFinite(body.time_limit_seconds) ? String(body.time_limit_seconds) : '',
    seed: typeof body.seed === 'number' && Number.isFinite(body.seed) ? String(body.seed) : '',
    outputs: Array.isArray(body.outputs) ? [...body.outputs] : [],
    predictions: Array.isArray(body.predictions) ? body.predictions : [],
    evaluators: Array.isArray(body.evaluators) ? body.evaluators : [],
    options: body.options && typeof body.options === 'object' && !Array.isArray(body.options) ? body.options : {},
  }
}

function parseIntOrRaw(text: string): number | string | null {
  const trimmed = text.trim()
  if (!trimmed) return null
  if (/^-?\d+$/.test(trimmed)) {
    const n = Number(trimmed)
    if (Number.isSafeInteger(n)) return n
  }
  return trimmed
}

/** 表单草稿 → YAML 1.2 文本（省略固定协议常量 schema/schema_version）。 */
export function calcConfigToYaml(draft: CalcConfigFormDraft): string {
  const doc: Record<string, unknown> = {
    mode: draft.mode.trim(),
    precision: draft.precision.trim(),
    time_limit_seconds: parseIntOrRaw(draft.timeLimit),
    seed: parseIntOrRaw(draft.seed),
    outputs: draft.outputs,
    generator: draft.generator.trim() || null,
    solver: draft.solver.trim() || null,
    algorithm: draft.algorithm.trim() || null,
    predictions: draft.predictions,
    evaluators: draft.evaluators,
    options: draft.options,
  }
  return stringify(doc, { lineWidth: 0 })
}

function isPlainObject(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === 'object' && !Array.isArray(value)
}

function isOptionalString(value: unknown): value is string | null | undefined {
  return value === undefined || value === null || typeof value === 'string'
}

function scalarToText(value: unknown, field: string): { ok: true; text: string } | { ok: false; field: string } {
  if (value === undefined || value === null) return { ok: true, text: '' }
  if (typeof value === 'number' && Number.isFinite(value)) return { ok: true, text: String(value) }
  if (typeof value === 'string') return { ok: true, text: value }
  return { ok: false, field }
}

export type CalcConfigYamlParseResult =
  | {
      ok: true
      draft: CalcConfigFormDraft
      raw: Record<string, unknown>
      unknownKeys: string[]
    }
  | {
      ok: false
      errorKind: 'empty' | 'syntax' | 'not_object' | 'invalid_field' | 'invalid_protocol'
      detail?: string
    }

/** YAML 1.2 / JSON 文本 → 结构化草稿与原始对象（保留插件参数原始 JSON 类型，不做财务十进制转换）。 */
export function calcConfigFromYaml(source: string): CalcConfigYamlParseResult {
  const trimmed = source.trim()
  if (!trimmed) return { ok: false, errorKind: 'empty' }
  const doc = parseDocument(trimmed, { uniqueKeys: true, strict: true })
  if (doc.errors.length > 0) {
    return {
      ok: false,
      errorKind: 'syntax',
      detail: doc.errors.map((e) => e.message).join('; '),
    }
  }
  if (!isMap(doc.contents)) {
    return { ok: false, errorKind: 'not_object' }
  }
  const parsed = doc.toJS({ maxAliasCount: 0 }) as unknown
  if (!isPlainObject(parsed)) {
    return { ok: false, errorKind: 'not_object' }
  }
  const obj = parsed

  for (const key of ['mode', 'precision', 'generator', 'solver', 'algorithm', 'schema', 'schema_version'] as const) {
    if (!isOptionalString(obj[key])) {
      return { ok: false, errorKind: 'invalid_field', detail: key }
    }
  }

  // 协议头缺省时由保存入口补齐当前常量；若用户显式写出非当前协议头，必须明确报错而非切回表单时静默改写。
  if (typeof obj.schema === 'string' && obj.schema !== CALC_CONFIG_SCHEMA) {
    return { ok: false, errorKind: 'invalid_protocol', detail: `schema (${CALC_CONFIG_SCHEMA})` }
  }
  if (typeof obj.schema_version === 'string' && obj.schema_version !== CALC_CONFIG_SCHEMA_VERSION) {
    return { ok: false, errorKind: 'invalid_protocol', detail: `schema_version (${CALC_CONFIG_SCHEMA_VERSION})` }
  }

  const timeRes = scalarToText(obj.time_limit_seconds, 'time_limit_seconds')
  if (!timeRes.ok) return { ok: false, errorKind: 'invalid_field', detail: timeRes.field }

  const seedRes = scalarToText(obj.seed, 'seed')
  if (!seedRes.ok) return { ok: false, errorKind: 'invalid_field', detail: seedRes.field }

  let outputs: string[] = []
  if (obj.outputs !== undefined && obj.outputs !== null) {
    if (!Array.isArray(obj.outputs) || !obj.outputs.every((item) => typeof item === 'string')) {
      return { ok: false, errorKind: 'invalid_field', detail: 'outputs' }
    }
    outputs = obj.outputs
  }

  let predictions: CalculationConfigBody['predictions'] = []
  if (obj.predictions !== undefined && obj.predictions !== null) {
    if (!Array.isArray(obj.predictions) || !obj.predictions.every((item) => isPlainObject(item))) {
      return { ok: false, errorKind: 'invalid_field', detail: 'predictions' }
    }
    predictions = obj.predictions as unknown as CalculationConfigBody['predictions']
  }

  let evaluators: CalculationConfigBody['evaluators'] = []
  if (obj.evaluators !== undefined && obj.evaluators !== null) {
    if (!Array.isArray(obj.evaluators) || !obj.evaluators.every((item) => isPlainObject(item))) {
      return { ok: false, errorKind: 'invalid_field', detail: 'evaluators' }
    }
    evaluators = obj.evaluators as unknown as CalculationConfigBody['evaluators']
  }

  let options: Record<string, unknown> = {}
  if (obj.options !== undefined && obj.options !== null) {
    if (!isPlainObject(obj.options)) {
      return { ok: false, errorKind: 'invalid_field', detail: 'options' }
    }
    options = obj.options
  }

  const unknownKeys = Object.keys(obj).filter((k) => !KNOWN_CALC_CONFIG_KEYS.has(k))
  return {
    ok: true,
    draft: {
      mode: (obj.mode as string | null | undefined) ?? '',
      generator: (obj.generator as string | null | undefined) ?? '',
      solver: (obj.solver as string | null | undefined) ?? '',
      algorithm: (obj.algorithm as string | null | undefined) ?? '',
      precision: (obj.precision as string | null | undefined) ?? '',
      timeLimit: timeRes.text,
      seed: seedRes.text,
      outputs,
      predictions,
      evaluators,
      options,
    },
    raw: obj,
    unknownKeys,
  }
}
