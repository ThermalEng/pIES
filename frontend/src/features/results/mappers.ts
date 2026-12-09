/** 结果 DTO 的纯展示映射；null 按公开缺席语义保留，不补业务值。 */
import type { ResultSelectionDto, TaskResultViewDto } from './contracts'
import type { ResultSelection, TaskResult } from './model'

export function mapSelectionDtoToModel(dto: ResultSelectionDto): ResultSelection {
  return { ...dto }
}

export function mapResultViewDtoToModel(dto: TaskResultViewDto): TaskResult {
  return {
    evidence_status: dto.evidence_status,
    evidence_package_id: dto.evidence === null ? null : dto.evidence.id,
    metrics: dto.metrics_summary,
    solverSummary: dto.solver_summary,
    financial: dto.financial_evaluation,
    financialAbsence: dto.financial_absence,
    planningSolution: dto.planning_solution,
    snapshotRefs: dto.snapshot_refs,
    hourlyRefs: dto.hourly_refs,
    evaluatorResults: dto.evaluator_results ?? [],
    evaluationReports: dto.evaluation_reports ?? [],
  }
}
