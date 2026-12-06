/**
 * 校验 feature 前后端契约(与后端 application/validations/cases.py 同形)。
 *
 * 端点(与后端 /api 路由一致):
 *   POST /api/projects/{pid}/validation/run               完整预检 {report, stored}
 *
 * 报告诊断条目即 core/diagnostics.Diagnostic.to_dict 形态, 与前端
 * Diagnostic 同形, 直接消费(见 mappers)。
 *
 * 依赖方向: features/validation/contracts → ../../types(共享领域类型);
 * mappers/api 只依赖 contracts/types/shared, 不依赖旧业务聚合层。
 */

import type { Diagnostic } from '../../types'

/** 校验报告体(与 ValidationReport.to_dict 同形; 只消费三键)。 */
export interface ValidationReportDto {
  status: string
  blocks_submit: boolean
  diagnostics: Diagnostic[]
}

/** 完整预检响应: 精确 {report, stored} 信封。 */
export interface ValidationRunResponseDto {
  report: ValidationReportDto
  stored: boolean
}
