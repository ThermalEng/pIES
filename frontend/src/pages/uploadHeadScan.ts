/** 上传文件头判定(读取前 4KB 判断是否为自描述 step 文件)。 */

export type HeadScanMode = 'generic' | 'device-data' | 'price-series'

export interface HeadScanDecision {
  mode: HeadScanMode
  resolution: string | null
}

/** 检测文件头 schema 标记(仅用于显示与组装请求, 后端仍权威校验)。 */
export function decideHeadMode(head: string): HeadScanDecision {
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
  if (schema === 'ies.price-series' && resolution) {
    return { mode: 'price-series', resolution }
  }
  return { mode: 'generic', resolution: null }
}

const HEAD_BYTES = 4096

export async function readAndDecideHead(file: File): Promise<HeadScanDecision> {
  const head = await file.slice(0, HEAD_BYTES).text()
  return decideHeadMode(head)
}
