/**
 * 任务 feature 表单状态与提交装配(纯函数; 原 TasksPage 内联实现逐字迁移)。
 *
 * CreateForm 是草稿 task_working_inputs 的可编辑镜像; workingOfForm /
 * formFromWorking 只做形态转换(未完成编辑态原文保留, 缺席取显式空态),
 * 不做领域校验(提交边界与后端为权威); buildParams/parseEvaluation/
 * buildInput 组装提交输入(评价确认顶层字段与提交结构)。
 * 全部函数为纯函数: 不访问网络、缓存或 React 状态。
 * 脏标记/防抖/切换序列等时序协调仍归页面, 不在此层。
 */

import type {
  CalcConfig,
  EvaluationConstructionPayment,
  EvaluationComparison,
  TaskCreateInput,
} from '../../types'

/** 可提交的计算任务类型(方案评价 / 规划优化)。 */
export const SUBMITTABLE_TYPES: Array<'calc' | 'optimization'> = ['calc', 'optimization']

/**
 * 提交对话框工作表单(草稿 task_working_inputs 的可编辑镜像; 数据集版本
 * 清单由草稿设备引用唯一推导, 不在此选择)。
 */
export interface CreateForm {
  type: 'calc' | 'optimization'
  constructionPeriod: string
  operationYears: string
  discountRate: string
  constructionPayments: string
  comparison: string
}

export const DEFAULT_FORM: CreateForm = {
  type: 'calc',
  constructionPeriod: '',
  operationYears: '',
  discountRate: '',
  constructionPayments: '',
  comparison: '',
}

/**
 * 表单 → 草稿工作输入(键为 snake_case 业务名, 值是用户所填原文; 不含数据集选择)。
 *
 * 后端只做容器级存放、不解析: 未完成的编辑态(空串/非法 JSON)如实存放,
 * 提交时由边界严格解析, 不在此预判。
 */
export function workingOfForm(f: CreateForm): Record<string, unknown> {
  return {
    task_type: f.type,
    construction_period: f.constructionPeriod,
    operation_years: f.operationYears,
    discount_rate: f.discountRate,
    construction_payments: f.constructionPayments,
    comparison: f.comparison,
  }
}

/**
 * 草稿工作输入 → 表单(整体替换; 未知/缺席取显式空态, 不混入他任务字段)。
 *
 * 后端存的是业务值原样(数字/清单/定点字符串)或用户编辑原文, 显示形态由
 * 此处统一负责: 文本直用, 有限数转文本, 清单转 JSON 文本(付款 ratio 定点
 * 字符串转 JSON number, 与提交边界口径一致); 其余形态记空文本, 由提交
 * 边界明确拒绝, 不猜测。
 */
export function formFromWorking(working: Record<string, unknown>): CreateForm {
  const text = (v: unknown): string => {
    if (typeof v === 'string') return v
    if (typeof v === 'number' && Number.isFinite(v)) return String(v)
    if (Array.isArray(v)) return JSON.stringify(v)
    return ''
  }
  const paymentsText = (v: unknown): string => {
    if (typeof v === 'string') return v
    if (!Array.isArray(v)) return ''
    const rows = v.map((row) => {
      if (typeof row !== 'object' || row === null) return row
      const r = { ...(row as Record<string, unknown>) }
      const ratio = (row as Record<string, unknown>).ratio
      if (typeof ratio === 'string' && ratio.trim() !== '') {
        const n = Number(ratio)
        if (Number.isFinite(n)) r.ratio = n
      }
      return r
    })
    return JSON.stringify(rows)
  }
  const next: CreateForm = { ...DEFAULT_FORM }
  if ((SUBMITTABLE_TYPES as string[]).includes(working.task_type as string)) {
    next.type = working.task_type as 'calc' | 'optimization'
  }
  next.constructionPeriod = text(working.construction_period)
  next.operationYears = text(working.operation_years)
  next.discountRate = text(working.discount_rate)
  next.constructionPayments = paymentsText(working.construction_payments)
  const comparison = working.comparison
  next.comparison = comparison !== null && typeof comparison === 'object' && !Array.isArray(comparison)
    ? JSON.stringify(comparison, null, 2) : text(comparison)
  return next
}

/** 已保存计算配置存在性判定。 */
export function hasSavedConfig(cfg: CalcConfig | null): boolean {
  return cfg !== null && typeof cfg.revision === 'number' && cfg.revision > 0
}

/** 评价确认解析结果(1.8.0 提交边界必填形态; 维护费已归属新建设备 economics.maintenance[])。 */
export interface ParsedEvaluation {
  evaluation_years: number
  construction_period: number
  operation_years: number
  discount_rate: number
  construction_payments: EvaluationConstructionPayment[]
  comparison?: EvaluationComparison
}

/** 评价确认解析(提交边界必填; 空值/非法返回 null 由调用方提示, 后端仍为权威校验)。 */
export type EvaluationField = 'constructionPeriod' | 'operationYears' | 'discountRate' | 'constructionPayments' | 'comparison'

const validConstructionPeriod = (value: number) => Number.isInteger(value) && value >= 0
const validOperationYears = (value: number) => Number.isInteger(value) && value >= 1

export interface ScaledDecimal {
  scaled: bigint
  scale: number
}

/** 严格解析非负十进制小数原文为 BigInt 缩放整数，杜绝浮点累加误差。 */
export function parseDecimalScaled(raw: string): ScaledDecimal | null {
  const s = raw.trim()
  if (!/^\d+(?:\.\d+)?$/.test(s)) return null
  const dot = s.indexOf('.')
  if (dot < 0) return { scaled: BigInt(s), scale: 0 }
  const intPart = s.slice(0, dot)
  const fracPart = s.slice(dot + 1)
  return { scaled: BigInt(`${intPart}${fracPart}`), scale: fracPart.length }
}

function formatScaledDecimal(scaled: bigint, scale: number): string {
  if (scale === 0) return scaled.toString()
  const raw = scaled.toString().padStart(scale + 1, '0')
  const intPart = raw.slice(0, raw.length - scale)
  const fracPart = raw.slice(raw.length - scale).replace(/0+$/, '')
  return fracPart ? `${intPart}.${fracPart}` : intPart
}

/** 对十进制字符串列表执行纯 BigInt 精确求和并校验是否精确等于 1。 */
export function sumDecimalStringsExact(values: string[]): {
  valid: boolean
  equalsOne: boolean
  totalDisplay: string
} {
  const parsed: ScaledDecimal[] = []
  for (const raw of values) {
    const trimmed = raw.trim()
    if (!trimmed) {
      parsed.push({ scaled: 0n, scale: 0 })
      continue
    }
    const dec = parseDecimalScaled(trimmed)
    if (!dec) return { valid: false, equalsOne: false, totalDisplay: '—' }
    parsed.push(dec)
  }
  const maxScale = parsed.reduce((acc, item) => Math.max(acc, item.scale), 0)
  let total = 0n
  for (const item of parsed) {
    const factor = 10n ** BigInt(maxScale - item.scale)
    total += item.scaled * factor
  }
  const one = 10n ** BigInt(maxScale)
  return {
    valid: true,
    equalsOne: total === one,
    totalDisplay: formatScaledDecimal(total, maxScale),
  }
}

/** 从 JSON 文本解析各年付款比例原文映射（t -> string）。 */
export function parseConstructionPaymentDrafts(
  rawJson: string,
  constructionPeriod: number,
): Record<number, string> {
  const drafts: Record<number, string> = {}
  const maxT = Math.max(0, constructionPeriod)
  for (let t = 0; t <= maxT; t += 1) drafts[t] = ''
  if (maxT === 0) {
    drafts[0] = '1'
    return drafts
  }
  if (!rawJson.trim()) return drafts
  try {
    const parsed = JSON.parse(rawJson) as unknown
    if (!Array.isArray(parsed)) return drafts
    for (const item of parsed) {
      if (!item || typeof item !== 'object') continue
      const rec = item as Record<string, unknown>
      const tVal = Number(rec.t)
      if (!Number.isInteger(tVal) || tVal < 0 || tVal > maxT) continue
      if (typeof rec.ratio === 'string') drafts[tVal] = rec.ratio.trim()
      else if (typeof rec.ratio === 'number' && Number.isFinite(rec.ratio)) drafts[tVal] = String(rec.ratio)
    }
  } catch {
    // 保留空草稿，等待用户输入
  }
  return drafts
}

/** 将各年付款比例原文保留为草稿 JSON 字符串数组（不过滤小数精度，供输入中与刷新重载无损恢复）。 */
export function serializeConstructionPaymentDraftsRaw(
  drafts: Record<number, string>,
  constructionPeriod: number,
): string {
  const maxT = Math.max(0, constructionPeriod)
  if (maxT === 0) return '[{"t":0,"ratio":1}]'
  const items: Array<{ t: number; ratio: string }> = []
  for (let t = 0; t <= maxT; t += 1) {
    const raw = (drafts[t] ?? '').trim()
    if (raw) items.push({ t, ratio: raw })
  }
  return items.length > 0 ? JSON.stringify(items) : ''
}

/** 将各年付款比例原文序列化为 submit_task.evaluation 契约 JSON 数组（仅输出非零项）。 */
export function serializeConstructionPaymentDrafts(
  drafts: Record<number, string>,
  constructionPeriod: number,
): { json: string; valid: boolean; equalsOne: boolean; totalDisplay: string } {
  const maxT = Math.max(0, constructionPeriod)
  if (maxT === 0) {
    return {
      json: JSON.stringify([{ t: 0, ratio: 1 }]),
      valid: true,
      equalsOne: true,
      totalDisplay: '1',
    }
  }
  const values: string[] = []
  const items: Array<{ t: number; ratio: number }> = []
  let allValid = true
  for (let t = 0; t <= maxT; t += 1) {
    const raw = (drafts[t] ?? '').trim()
    values.push(raw)
    if (!raw) continue
    const dec = parseDecimalScaled(raw)
    if (!dec) {
      allValid = false
      continue
    }
    if (dec.scaled > 0n) {
      items.push({ t, ratio: Number(raw) })
    }
  }
  const summary = sumDecimalStringsExact(values)
  if (!allValid || !summary.valid) {
    return { json: '', valid: false, equalsOne: false, totalDisplay: '—' }
  }
  if (!summary.equalsOne) {
    return { json: '', valid: true, equalsOne: false, totalDisplay: summary.totalDisplay }
  }
  return {
    json: items.length > 0 ? JSON.stringify(items) : '',
    valid: true,
    equalsOne: true,
    totalDisplay: summary.totalDisplay,
  }
}

/** 年限展示只取决于 K/N；其他评价字段仍由提交解析核对。 */
export function deriveEvaluationYears(f: Pick<CreateForm, 'constructionPeriod' | 'operationYears'>): number | null {
  if (!f.constructionPeriod.trim() || !f.operationYears.trim()) return null
  const period = Number(f.constructionPeriod.trim())
  const operation = Number(f.operationYears.trim())
  return validConstructionPeriod(period) && validOperationYears(operation) ? period + operation : null
}

/** 即时输入诊断；付款条目等领域约束仍由后端核对。 */
export function evaluationFieldErrors(f: CreateForm): Partial<Record<EvaluationField, string>> {
  const errors: Partial<Record<EvaluationField, string>> = {}
  const numeric = (key: EvaluationField, valid: (value: number) => boolean, message: string) => {
    const raw = String(f[key]).trim()
    if (!raw) errors[key] = 'ies.task.field_required'
    else if (!valid(Number(raw))) errors[key] = message
  }
  numeric('constructionPeriod', validConstructionPeriod, 'ies.task.construction_period_invalid')
  numeric('operationYears', validOperationYears, 'ies.task.operation_years_invalid')
  numeric('discountRate', (v) => Number.isFinite(v) && v >= 0 && v <= 1, 'ies.task.discount_rate_invalid')
  if (!f.constructionPayments.trim()) errors.constructionPayments = 'ies.task.field_required'
  else {
    try {
      const parsed = JSON.parse(f.constructionPayments)
      if (!Array.isArray(parsed) || parsed.length === 0) {
        errors.constructionPayments = 'ies.task.json_array_invalid'
      } else {
        const ratios: string[] = []
        const seenYears = new Set<number>()
        const rawK = f.constructionPeriod.trim()
        const maxK = rawK !== '' && validConstructionPeriod(Number(rawK)) ? Number(rawK) : null
        let ok = true
        for (const item of parsed) {
          if (!item || typeof item !== 'object') {
            ok = false
            break
          }
          const rec = item as Record<string, unknown>
          const tVal = typeof rec.t === 'number' ? rec.t : NaN
          if (!Number.isInteger(tVal) || tVal < 0 || seenYears.has(tVal) || (maxK !== null && tVal > maxK)) {
            ok = false
            break
          }
          seenYears.add(tVal)
          const rawRatio = typeof rec.ratio === 'string' ? rec.ratio : typeof rec.ratio === 'number' && Number.isFinite(rec.ratio) ? String(rec.ratio) : ''
          if (!parseDecimalScaled(rawRatio)) {
            ok = false
            break
          }
          ratios.push(rawRatio)
        }
        if (!ok || !sumDecimalStringsExact(ratios).equalsOne) {
          errors.constructionPayments = 'ies.task.json_array_invalid'
        }
      }
    } catch {
      errors.constructionPayments = 'ies.task.json_array_invalid'
    }
  }
  if (f.comparison?.trim()) {
    try {
      const value = JSON.parse(f.comparison)
      if (value === null || typeof value !== 'object' || Array.isArray(value)) errors.comparison = 'ies.task.comparison_invalid'
    } catch {
      errors.comparison = 'ies.task.comparison_invalid'
    }
  }
  return errors
}

export function parseEvaluation(f: CreateForm): ParsedEvaluation | null {
  if (Object.keys(evaluationFieldErrors(f)).length > 0) return null
  const period = Number(f.constructionPeriod.trim())
  const operation = Number(f.operationYears.trim())
  const rawPayments = JSON.parse(f.constructionPayments) as Array<{ t: number; ratio: string | number }>
  const constructionPayments: EvaluationConstructionPayment[] = []
  for (const item of rawPayments) {
    const rawRatio = typeof item.ratio === 'string' ? item.ratio.trim() : String(item.ratio)
    const dec = parseDecimalScaled(rawRatio)
    if (dec && dec.scaled > 0n) {
      constructionPayments.push({ t: item.t, ratio: Number(rawRatio) })
    }
  }
  return {
    evaluation_years: period + operation,
    construction_period: period,
    operation_years: operation,
    discount_rate: Number(f.discountRate.trim()),
    construction_payments: constructionPayments,
    ...(f.comparison?.trim() ? { comparison: JSON.parse(f.comparison) as EvaluationComparison } : {}),
  }
}

/** 表单 → 提交输入。 */
export function buildInput(
  f: CreateForm,
  projectId: number,
  savedRevision: number | null,
): TaskCreateInput {
  const evaluation = parseEvaluation(f)
  return {
    project_id: projectId,
    type: f.type,
    ...(savedRevision !== null ? { config_revision: savedRevision } : {}),
    ...(evaluation ? { evaluation } : {}),
  }
}
