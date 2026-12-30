/** 上传文件头判定(读取前 4KB 判断是否为自描述 step CSV 或 EPW 气象文件)。 */

export type HeadScanMode = 'generic' | 'device-data' | 'epw'

export interface HeadScanDecision {
  mode: HeadScanMode
  resolution: string | null
  stationSummary?: string | null
}

const EPW_RECORDS_PER_HOUR_TO_RES: Record<number, string> = {
  1: '1h',
  2: '30min',
  4: '15min',
}

function tryDecideEpw(head: string, fileName?: string): HeadScanDecision | null {
  const lines = head.split(/\r?\n/).filter((l) => l.trim().length > 0)
  const first = lines[0]?.trim() ?? ''
  const isEpwByName = Boolean(fileName && fileName.trim().toLowerCase().endsWith('.epw'))
  const isEpwByHeader = first.toUpperCase().startsWith('LOCATION,')
  if (!isEpwByName && !isEpwByHeader) return null

  let stationSummary: string | null = null
  if (isEpwByHeader) {
    const parts = first.split(',').map((s) => s.trim())
    const cityParts = [parts[1], parts[2], parts[3]].filter(Boolean)
    const lat = parts[6]
    const lon = parts[7]
    const tz = parts[8]
    const base = cityParts.join(', ') || 'EPW'
    stationSummary = lat && lon ? `${base} (${lat}°, ${lon}°, UTC${Number(tz) >= 0 ? '+' : ''}${tz ?? ''})` : base
  }

  let resolution: string | null = '1h'
  for (const line of lines.slice(0, 12)) {
    if (line.trim().toUpperCase().startsWith('DATA PERIODS,')) {
      const parts = line.split(',').map((s) => s.trim())
      const rph = Number(parts[2])
      resolution = EPW_RECORDS_PER_HOUR_TO_RES[rph] ?? null
      break
    }
  }
  return { mode: 'epw', resolution, stationSummary }
}

/** 检测文件头 schema 标记(仅用于显示与组装请求, 后端仍权威校验)。 */
export function decideHeadMode(head: string, fileName?: string): HeadScanDecision {
  const epwDecision = tryDecideEpw(head, fileName)
  if (epwDecision) return epwDecision

  let schema: string | null = null
  let resolution: string | null = null
  for (const line of head.split('\n')) {
    const stripped = line.trim()
    if (!stripped) continue
    if (!stripped.startsWith('#')) break
    const body = stripped.slice(1).trim()
    const idx = body.indexOf(':')
    if (idx < 0) continue
    const key = body.slice(0, idx).trim()
    const value = body.slice(idx + 1).trim()
    if (key === 'schema' && schema === null) schema = value
    if (key === 'resolution' && resolution === null) resolution = value
  }
  if (schema === 'ies.device-data' && resolution) {
    return { mode: 'device-data', resolution }
  }
  return { mode: 'generic', resolution: null }
}

const HEAD_BYTES = 4096

export async function readAndDecideHead(file: File): Promise<HeadScanDecision> {
  const head = await file.slice(0, HEAD_BYTES).text()
  return decideHeadMode(head, file.name)
}
