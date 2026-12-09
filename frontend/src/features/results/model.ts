/**
 * 结果 feature 前端领域模型。
 */

import type {
  EvaluationReportBlock,
  EvaluatorResultEntry,
  FinancialAbsence,
  FinancialEvaluationBlock,
  MetricValue,
  PlanningSolution,
  ResultSelection,
  SnapshotRefs,
  SolverSummary,
} from '../../types'

export type {
  EvaluationReportBlock,
  EvaluatorResultEntry,
  FinancialAbsence,
  FinancialEvaluationBlock,
  MetricValue,
  PlanningSolution,
  ResultSelection,
  SnapshotRefs,
}

/** 逐时序列公开元数据(与后端已封存 series 同一身份)。 */
export type HourlySeriesMeta = { series_id: string; unit: string } & (
  | { kind: 'device'; instance_id: string; variable_id: string }
  | { kind: 'system'; block: string; variable: string }
)

/** 逐时引用组模型(与结果视图 hourly_refs 同源)。 */
export interface HourlyRefGroup {
  series: HourlySeriesMeta[]
  rows: number
}

/** 任务计算结果前端模型。 */
export interface TaskResult {
  /** available=已提交证据包; no_evidence=任务尚无证据包(未完成), 内容字段为 null。 */
  evidence_status: 'available' | 'no_evidence'
  evidence_package_id: number | null
  metrics: Record<string, MetricValue> | null
  solverSummary: SolverSummary | null
  /** 已封存财务评价(同一证据内容原样投影, 无块为 null)。 */
  financial: FinancialEvaluationBlock | null
  /** 缺块原因(有块为 null; 后端按可观察事实判定)。 */
  financialAbsence: FinancialAbsence
  /** 规划解读取(无可用解为 null)。 */
  planningSolution: PlanningSolution | null
  /** 原快照资源引用。 */
  snapshotRefs: SnapshotRefs | null
  /** 逐时结果引用(供按需批量加载，避免重复拉取结果视图)。 */
  hourlyRefs: HourlyRefGroup[] | null
  /** 并联评价器运行状态与结构化错误诊断(1.2.0)。 */
  evaluatorResults: EvaluatorResultEntry[]
  /** 第三方自描述评价报告块(1.2.0)。 */
  evaluationReports: EvaluationReportBlock[]
}

/** 逐时序列读取模型。 */
export type HourlyRead =
  | { absent: true }
  | { absent: false; flows: Record<string, number[]>; series: HourlySeriesMeta[];
      start: number; end: number; totalRows: number }
