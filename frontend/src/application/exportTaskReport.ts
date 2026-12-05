/** 所选任务报告用例：固定引用同一任务的不可变证据包导出 Excel，不重新求解。 */
import type { ExcelExportInput } from '../types'
import { exportExcel } from '../features/exports'

export async function exportTaskReport(input: ExcelExportInput): Promise<{ blob: Blob; filename: string }> {
  return exportExcel(input.project_id, {
    evidence_package_id: input.evidence_package_id,
    lang: input.lang ?? 'zh',
  })
}
