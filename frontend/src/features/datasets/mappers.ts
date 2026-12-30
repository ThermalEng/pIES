/**
 * 数据集 feature 纯 mapper: 版本/质量 DTO → 前端领域模型。
 *
 * 全部函数为纯函数: 不访问网络、缓存或 React 状态, 不导入 HTTP 层。
 * 可信响应直接消费: id/dataset_id/version_no/created_by/created_at
 * 在后端均为非空列, 不补 0 等猜测值; 字段条目一律带 type,
 * 说明只取已发布的 description_zh(后端从不发布裸 description 键);
 * resolution 可空列保留空字符串缺席语义, quality/provenance/license/created_reason
 * 可空列保留 null。畸形体不做形状兼容, 自然抛错可见。
 */

import type { DatasetVersion, QualityReport } from '../../types'
import { computeProjectHorizonSteps } from '../../shared/units'
import type { DatasetVersionDto, QualityReportDto } from './contracts'

const STEP_MINUTES_BY_RESOLUTION: Readonly<Record<string, number>> = {
  '15min': 15,
  '30min': 30,
  '1h': 60,
}

export interface SeriesDurationFormatOptions {
  rowCount: number | null | undefined
  resolution: string | null | undefined
  locale: 'zh' | 'en'
  projectBaseline?: {
    resolution?: string | null
    start_year?: number | null
    operation_years?: number | null
  } | null
}

/**
 * 将 (rowCount, resolution) 格式化为可读时间长度（如 24h、365 天 / 365d、25 年 / 25y）。
 * 对多年项目（operation_years >= 2）优先匹配项目公历全运营期总步数（含闰年）；未知分辨率或无效步数返回 null。
 */
export function formatSeriesDuration({
  rowCount,
  resolution,
  locale,
  projectBaseline,
}: SeriesDurationFormatOptions): string | null {
  if (typeof rowCount !== 'number' || !Number.isInteger(rowCount) || rowCount <= 0) return null
  const stepMin = resolution ? STEP_MINUTES_BY_RESOLUTION[resolution] : undefined
  if (!stepMin) return null

  const zh = locale === 'zh'
  if (projectBaseline?.operation_years && projectBaseline.operation_years >= 2 && projectBaseline.start_year) {
    const horizonForRes = computeProjectHorizonSteps({
      resolution,
      start_year: projectBaseline.start_year,
      operation_years: projectBaseline.operation_years,
    })
    if (horizonForRes !== null && rowCount === horizonForRes) {
      return zh ? `${projectBaseline.operation_years} 年` : `${projectBaseline.operation_years}y`
    }
  }

  const totalMinutes = rowCount * stepMin
  if (totalMinutes % 60 !== 0) {
    return `${totalMinutes}min`
  }
  const totalHours = totalMinutes / 60
  if (totalHours <= 48 || totalHours % 24 !== 0) {
    return `${totalHours}h`
  }
  const days = totalHours / 24
  if (days <= 366) {
    return zh ? `${days} 天` : `${days}d`
  }
  const approxYears = Math.round(days / 365.2425)
  if (approxYears >= 2 && days >= approxYears * 365 && days <= approxYears * 366) {
    return zh ? `${approxYears} 年` : `${approxYears}y`
  }
  return zh ? `${days} 天` : `${days}d`
}

/**
 * 按数据集名称与版本号生成安全 CSV 文件名，与后端 lifecycle._safe_csv_filename 保持一致：
 * 仅将连续非法路径/控制字符折叠为单个 `_`，不改动名称中原有的合法下划线。
 */
export function buildDatasetCsvFilename(
  datasetName: string,
  datasetId: number,
  versionNo: number,
): string {
  let replaced = ''
  let prevUnsafe = false
  for (const ch of datasetName) {
    const code = ch.codePointAt(0) ?? 0
    const unsafe = code < 32 || code === 127 || '<>:"/\\|?*;'.includes(ch)
    if (unsafe) {
      if (!prevUnsafe) replaced += '_'
      prevUnsafe = true
    } else {
      replaced += ch
      prevUnsafe = false
    }
  }
  const trimmed = replaced.replace(/^[ ._]+|[ ._]+$/g, '')
  const cleaned = [...trimmed].slice(0, 80).join('').replace(/[ ._]+$/g, '')
  const stem = cleaned || `dataset_${datasetId}`
  return `${stem}_v${versionNo}.csv`
}

/** 后端质量报告 dict(checks 聚合形态) → 前端 QualityReport。 */
export function qualityFromServer(q: QualityReportDto): QualityReport {
  const checks = q.checks ?? {}
  const missing = checks.missing_values ?? {}
  const ranges = checks.ranges ?? {}
  const rowCount = Number(checks.row_count?.expected ?? 0)
  const explicitRows = typeof q.row_count === 'number' && Number.isFinite(q.row_count) ? q.row_count : (rowCount > 0 ? rowCount : null)
  const rawNotes = q.notes
  const notes =
    rawNotes && typeof rawNotes === 'object' && !Array.isArray(rawNotes)
      ? Object.fromEntries(Object.entries(rawNotes).map(([k, v]) => [k, String(v)]))
      : null
  return {
    missing_rate: rowCount > 0 ? Number(missing.total ?? 0) / rowCount : null,
    outlier_rate: rowCount > 0 ? Number(ranges.total ?? 0) / rowCount : null,
    row_count: explicitRows,
    unit: typeof q.unit === 'string' && q.unit ? q.unit : null,
    source_mode: typeof q.source_mode === 'string' && q.source_mode ? q.source_mode : null,
    schema: typeof q.schema === 'string' && q.schema ? q.schema : null,
    notes,
  }
}

/** 后端数据集版本 dict → 前端 DatasetVersion(与 api/datasets._version_dict 同形)。 */
export function datasetVersionFromServer(v: DatasetVersionDto): DatasetVersion {
  return {
    id: v.id,
    dataset_id: v.dataset_id,
    version_no: v.version_no,
    resolution: v.resolution ?? '',
    fields: Object.fromEntries(
      Object.entries(v.fields).map(([name, f]) => [
        name,
        {
          name,
          type: f.type,
          unit: f.unit,
          description: f.description_zh ?? '',
        },
      ]),
    ),
    units: v.units,
    quality_report: v.quality_report == null ? null : qualityFromServer(v.quality_report),
    provenance: v.provenance,
    license: v.license,
    created_by: v.created_by,
    created_at: v.created_at,
    created_reason: v.created_reason,
  }
}
