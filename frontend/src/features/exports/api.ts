/** 导出与已认证的对象下载。 */

import { request, requestBlob } from '../../shared/http'
import type { PackageExportInput } from '../../types'
import type { ExportArtifactDto, ExportExcelRequestDto } from './contracts'

async function exportFile(
  projectId: number,
  kind: 'excel' | 'package',
  body?: ExportExcelRequestDto,
): Promise<{ blob: Blob; filename: string }> {
  const path = `/projects/${projectId}/exports/${kind}`
  // 长周期（如 25 年 438,288 步）Excel/项目包导出耗时超过默认 60s，与 nginx 300s 代理超时对齐。
  const timeoutMs = 300_000
  const artifact = await request<ExportArtifactDto>(path, { method: 'POST', body, timeoutMs })
  const blob = await requestBlob(`${path}/${artifact.object_id}/download`, { timeoutMs })
  return { blob, filename: artifact.file_name }
}

export function exportExcel(projectId: number, body: ExportExcelRequestDto) {
  return exportFile(projectId, 'excel', body)
}

export function exportPackage(input: PackageExportInput) {
  return exportFile(input.project_id, 'package')
}
