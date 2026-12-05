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
  EvaluationMaintenanceExpense,
  EvaluationComparison,
  TaskCreateInput,
} from '../../types'

/** 可提交的计算任务类型(方案评价 / 规划优化)。 */
export const SUBMITTABLE_TYPES: Array<'calc' | 'optimization'> = ['calc', 'optimization']

/**
 * 提交对话框工作表单(草稿 task_working_inputs 的可编辑镜像; 数据集版本
 * 清单唯一权威是草稿 dataset_bindings, 不在此选择)。
 */
export interface CreateForm {
  type: 'calc' | 'optimization'
  constructionPeriod: string
  operationYears: string
  discountRate: string
  constructionPayments: string
  maintenanceExpenses: string
  comparison: string
}

export const DEFAULT_FORM: CreateForm = {
  type: 'calc',
  constructionPeriod: '',
  operationYears: '',
  discountRate: '',
  constructionPayments: '',
  maintenanceExpenses: '',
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
    maintenance_expenses: f.maintenanceExpenses,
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
  next.maintenanceExpenses = text(working.maintenance_expenses)
  const comparison = working.comparison
  next.comparison = comparison !== null && typeof comparison === 'object' && !Array.isArray(comparison)
    ? JSON.stringify(comparison, null, 2) : text(comparison)
  return next
}

/** 已保存计算配置存在性判定。 */
export function hasSavedConfig(cfg: CalcConfig | null): boolean {
  return cfg !== null && typeof cfg.revision === 'number' && cfg.revision > 0
}

/** 评价确认解析结果(提交边界必填形态)。 */
export interface ParsedEvaluation {
  evaluation_years: number
  construction_period: number
  operation_years: number
  discount_rate: number
  construction_payments: EvaluationConstructionPayment[]
  maintenance_expenses: EvaluationMaintenanceExpense[]
  comparison?: EvaluationComparison
}

/** 评价确认解析(提交边界必填; 空值/非法返回 null 由调用方提示, 后端仍为权威校验)。
 * 空字符串经 Number() 会静默变为 0, 必须先判空, 不得直接转数字。
 * 折现率为宪法 §7.3 比例口径(0..1), 与后端 TASK-REQ-015 同口径。
 * 评价年限不手填: 由建设期 K + 运营年限 N 自动派生 E=K+N 并随提交
 * 明确发送(关系成立由后端核对)。付款与维护为显式 JSON(无默认值;
 * 无维护支出填 []), 形态由后端边界核对。合法的数值写法(如 '+1'、
 * 首尾空格、'0.080')按 Number() 接受, 展示 E 与提交采用同一数值口径。 */
export type EvaluationField = 'constructionPeriod' | 'operationYears' | 'discountRate' | 'constructionPayments' | 'maintenanceExpenses' | 'comparison'

const validConstructionPeriod = (value: number) => Number.isInteger(value) && value >= 0
const validOperationYears = (value: number) => Number.isInteger(value) && value >= 1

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
  for (const key of ['constructionPayments', 'maintenanceExpenses'] as const) {
    if (!f[key].trim()) errors[key] = 'ies.task.field_required'
    else {
      try {
        if (!Array.isArray(JSON.parse(f[key]))) errors[key] = 'ies.task.json_array_invalid'
      } catch {
        errors[key] = 'ies.task.json_array_invalid'
      }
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
  return {
    evaluation_years: period + operation,
    construction_period: period,
    operation_years: operation,
    discount_rate: Number(f.discountRate.trim()),
    construction_payments: JSON.parse(f.constructionPayments) as EvaluationConstructionPayment[],
    maintenance_expenses: JSON.parse(f.maintenanceExpenses) as EvaluationMaintenanceExpense[],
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
