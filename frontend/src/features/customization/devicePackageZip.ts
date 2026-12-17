/**
 * 1.9.0 自包含设备原型包（`.device.zip`）浏览器端打包、解包、发布重命名与轻量 CSV 摘要（零外部依赖）。
 *
 * 与后端 `iesplan/devices/package.py` 与 `market/pies_market/device_validate.py` 布局对齐：
 * - `<device.id>.device.yaml`
 * - `meta.yaml` (`ies.market-artifact-meta@1.0.0`)
 * - 可选 `README.md` / `README.zh-CN.md` / `CHANGELOG.md` / `CHANGELOG.zh-CN.md`
 * - 可选 `data/*.csv`
 * - 可选 `assets/*`
 */

import { parse as parseYaml, stringify as stringifyYaml } from 'yaml'

export interface DevicePackageDataFile {
  path: string
  bytes: Uint8Array
}

export interface DevicePackageMediaFile {
  path: string
  bytes: Uint8Array
  mediaType: string
}

export interface DevicePackageMetaDraft {
  revision: number
  description: string
  license: string
  publisher: string
  compatibilityPies: string
}

export interface DevicePackageDocsDraft {
  readmeEn: string
  readmeZh: string
  changelogEn: string
  changelogZh: string
}

export interface DevicePackageDraft {
  yamlText: string
  meta: DevicePackageMetaDraft
  docs: DevicePackageDocsDraft
  dataFiles: DevicePackageDataFile[]
  mediaFiles: DevicePackageMediaFile[]
}

export interface CsvEntrySummary {
  path: string
  kind: 'device_data' | 'price_series' | 'unknown'
  resolution: string | null
  rowCount: number
  columns: string[]
  unit: string | null
  sizeBytes: number
  previewLines: string[]
}

export const MAX_PACKAGE_MEDIA_FILES = 10

const DEFAULT_COMPAT_PIES = '>=1.9.0,<2.0.0'

const MEDIA_MIME_BY_EXT: Record<string, string> = {
  '.svg': 'image/svg+xml',
  '.png': 'image/png',
  '.jpg': 'image/jpeg',
  '.jpeg': 'image/jpeg',
  '.webp': 'image/webp',
}

export function inferMediaType(path: string): string {
  const clean = path.trim().toLowerCase()
  const dot = clean.lastIndexOf('.')
  if (dot < 0) return 'application/octet-stream'
  return MEDIA_MIME_BY_EXT[clean.slice(dot)] ?? 'application/octet-stream'
}

export function derivePublicPublisherFromDeviceId(deviceId: string): string {
  const parts = deviceId.trim().split('.')
  if (parts.length === 3 && parts[0] && parts[0] !== 'user') {
    return parts[0]
  }
  return ''
}

export function sanitizeArchiveFilename(rawName: string): string {
  const base = (rawName.split(/[/\\]/).pop() ?? '')
    .replace(/[\u0000-\u001f\u007f]/g, '')
    .replace(/[<>:"|?*]/g, '_')
    .trim()
  if (!base || base === '.' || base === '..') return 'file'
  return base
}

function normalizePackageSubpath(nameOrPath: string, rootPrefix: 'data/' | 'assets/'): string {
  const normalized = nameOrPath.replace(/\\/g, '/').trim().replace(/^\/+/, '')
  const rel = normalized.startsWith(rootPrefix) ? normalized.slice(rootPrefix.length) : normalized
  const rawSegments = rel
    .split('/')
    .map((seg) => seg.trim())
    .filter((seg) => seg && seg !== '.' && seg !== '..')
  const safeSegments = (rawSegments.length > 0 ? rawSegments : ['file']).map(sanitizeArchiveFilename)
  return `${rootPrefix}${safeSegments.join('/')}`
}

export function normalizeDataPath(nameOrPath: string): string {
  const joined = normalizePackageSubpath(nameOrPath, 'data/')
  return joined.toLowerCase().endsWith('.csv') ? joined : `${joined}.csv`
}

export function normalizeAssetPath(nameOrPath: string): string {
  return normalizePackageSubpath(nameOrPath, 'assets/')
}

export function extractDeviceIdentityFromYaml(yamlText: string): {
  deviceId: string
  nameZh: string
  nameEn: string
} {
  try {
    const parsed = parseYaml(yamlText) as unknown
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
      return { deviceId: '', nameZh: '', nameEn: '' }
    }
    const doc = parsed as Record<string, unknown>
    const dev = doc.device && typeof doc.device === 'object' && !Array.isArray(doc.device)
      ? (doc.device as Record<string, unknown>)
      : {}
    const names = dev.names && typeof dev.names === 'object' && !Array.isArray(dev.names)
      ? (dev.names as Record<string, unknown>)
      : {}
    return {
      deviceId: typeof dev.id === 'string' ? dev.id.trim() : '',
      nameZh: typeof names['zh-CN'] === 'string' ? names['zh-CN'].trim() : '',
      nameEn: typeof names['en-US'] === 'string' ? names['en-US'].trim() : '',
    }
  } catch {
    return { deviceId: '', nameZh: '', nameEn: '' }
  }
}

export function createEmptyDevicePackageDraft(initialYaml: string): DevicePackageDraft {
  const { deviceId } = extractDeviceIdentityFromYaml(initialYaml)
  const inferredPub = derivePublicPublisherFromDeviceId(deviceId)
  return {
    yamlText: initialYaml,
    meta: {
      revision: 1,
      description: '',
      license: 'MPL-2.0',
      publisher: inferredPub,
      compatibilityPies: DEFAULT_COMPAT_PIES,
    },
    docs: {
      readmeEn: '',
      readmeZh: '',
      changelogEn: '',
      changelogZh: '',
    },
    dataFiles: [],
    mediaFiles: [],
  }
}

// ---------------------------------------------------------------------------
// 确定性 ZIP 打包 / 解包（STORED + DEFLATE）
// ---------------------------------------------------------------------------

const CRC_TABLE = (() => {
  const table = new Uint32Array(256)
  for (let i = 0; i < 256; i += 1) {
    let c = i
    for (let bit = 0; bit < 8; bit += 1) {
      c = c & 1 ? (0xedb88320 ^ (c >>> 1)) : (c >>> 1)
    }
    table[i] = c >>> 0
  }
  return table
})()

function crc32Bytes(buf: Uint8Array): number {
  let crc = 0xffffffff
  for (let i = 0; i < buf.length; i += 1) {
    crc = CRC_TABLE[(crc ^ buf[i]!) & 0xff]! ^ (crc >>> 8)
  }
  return (crc ^ 0xffffffff) >>> 0
}

function encodeStoredZip(entries: Map<string, Uint8Array>): Uint8Array {
  const enc = new TextEncoder()
  const sortedNames = [...entries.keys()].sort()
  const localParts: Uint8Array[] = []
  const centralParts: Uint8Array[] = []
  let offset = 0

  // Fixed MS-DOS timestamp: 2026-01-01 00:00:00
  const dosTime = 0
  const dosDate = ((2026 - 1980) << 9) | (1 << 5) | 1
  const utf8Flag = 0x0800

  for (const name of sortedNames) {
    const data = entries.get(name)!
    const nameBytes = enc.encode(name)
    const crc = crc32Bytes(data)

    const local = new Uint8Array(30 + nameBytes.length)
    const lv = new DataView(local.buffer)
    lv.setUint32(0, 0x04034b50, true)
    lv.setUint16(4, 20, true)
    lv.setUint16(6, utf8Flag, true)
    lv.setUint16(8, 0, true)
    lv.setUint16(10, dosTime, true)
    lv.setUint16(12, dosDate, true)
    lv.setUint32(14, crc, true)
    lv.setUint32(18, data.length, true)
    lv.setUint32(22, data.length, true)
    lv.setUint16(26, nameBytes.length, true)
    lv.setUint16(28, 0, true)
    local.set(nameBytes, 30)
    localParts.push(local, data)

    const central = new Uint8Array(46 + nameBytes.length)
    const cv = new DataView(central.buffer)
    cv.setUint32(0, 0x02014b50, true)
    cv.setUint16(4, 20, true)
    cv.setUint16(6, 20, true)
    cv.setUint16(8, utf8Flag, true)
    cv.setUint16(10, 0, true)
    cv.setUint16(12, dosTime, true)
    cv.setUint16(14, dosDate, true)
    cv.setUint32(16, crc, true)
    cv.setUint32(20, data.length, true)
    cv.setUint32(24, data.length, true)
    cv.setUint16(28, nameBytes.length, true)
    cv.setUint16(30, 0, true)
    cv.setUint16(32, 0, true)
    cv.setUint16(34, 0, true)
    cv.setUint16(36, 0, true)
    cv.setUint32(38, 0o100644 << 16, true)
    cv.setUint32(42, offset, true)
    central.set(nameBytes, 46)
    centralParts.push(central)

    offset += local.length + data.length
  }

  let cdSize = 0
  for (const part of centralParts) cdSize += part.length

  const eocd = new Uint8Array(22)
  const ev = new DataView(eocd.buffer)
  ev.setUint32(0, 0x06054b50, true)
  ev.setUint16(4, 0, true)
  ev.setUint16(6, 0, true)
  ev.setUint16(8, sortedNames.length, true)
  ev.setUint16(10, sortedNames.length, true)
  ev.setUint32(12, cdSize, true)
  ev.setUint32(16, offset, true)
  ev.setUint16(20, 0, true)

  const totalSize = offset + cdSize + eocd.length
  const out = new Uint8Array(totalSize)
  let pos = 0
  for (const part of localParts) {
    out.set(part, pos)
    pos += part.length
  }
  for (const part of centralParts) {
    out.set(part, pos)
    pos += part.length
  }
  out.set(eocd, pos)
  return out
}

async function inflateRawBytes(compressed: Uint8Array): Promise<Uint8Array> {
  if (typeof DecompressionStream === 'undefined') {
    throw new Error('Current runtime does not support deflate decompression')
  }
  const copy = new Uint8Array(compressed.byteLength)
  copy.set(compressed)
  const stream = new Blob([copy]).stream().pipeThrough(new DecompressionStream('deflate-raw'))
  const ab = await new Response(stream).arrayBuffer()
  return new Uint8Array(ab)
}

function isSafeRelativeZipPath(name: string): boolean {
  if (!name || name.startsWith('/') || name.includes('\\')) return false
  const parts = name.split('/')
  if (parts.some((p) => p === '' || p === '.' || p === '..')) return false
  return true
}

export function listZipEntryNames(input: ArrayBuffer | Uint8Array): string[] {
  const raw = input instanceof Uint8Array ? input : new Uint8Array(input)
  if (raw.length < 22) {
    throw new Error('Invalid ZIP archive: file too small')
  }
  const view = new DataView(raw.buffer, raw.byteOffset, raw.byteLength)

  let eocdPos = -1
  const minPos = Math.max(0, raw.length - 65557)
  for (let pos = raw.length - 22; pos >= minPos; pos -= 1) {
    if (view.getUint32(pos, true) === 0x06054b50) {
      eocdPos = pos
      break
    }
  }
  if (eocdPos < 0) {
    throw new Error('Invalid ZIP archive: EOCD header not found')
  }

  const cdCount = view.getUint16(eocdPos + 10, true)
  const cdOffset = view.getUint32(eocdPos + 16, true)
  const dec = new TextDecoder('utf-8')
  const names: string[] = []

  let ptr = cdOffset
  for (let i = 0; i < cdCount; i += 1) {
    if (ptr + 46 > raw.length || view.getUint32(ptr, true) !== 0x02014b50) {
      throw new Error('Invalid ZIP central directory')
    }
    const nameLen = view.getUint16(ptr + 28, true)
    const extraLen = view.getUint16(ptr + 30, true)
    const commentLen = view.getUint16(ptr + 32, true)
    const name = dec.decode(raw.subarray(ptr + 46, ptr + 46 + nameLen))
    ptr += 46 + nameLen + extraLen + commentLen
    if (name && !name.endsWith('/')) {
      names.push(name)
    }
  }
  return names
}

export async function detectOfflinePackageType(
  file: File,
): Promise<'device_model' | 'plugin' | null> {
  const lower = file.name.trim().toLowerCase()
  if (lower.endsWith('.yaml') || lower.endsWith('.yml')) {
    return 'device_model'
  }
  try {
    const buf = await file.arrayBuffer()
    const bytes = new Uint8Array(buf)
    if (bytes.length >= 2 && bytes[0] === 0x50 && bytes[1] === 0x4b) {
      const names = listZipEntryNames(bytes)
      const rootNames = names.filter((n) => !n.includes('/'))
      if (rootNames.includes('plugin.yaml')) {
        return 'plugin'
      }
      if (rootNames.some((n) => n.endsWith('.device.yaml'))) {
        return 'device_model'
      }
    }
  } catch {
    // 回退至文件名后缀识别；最终权威校验由后端完成
  }
  if (lower.endsWith('.device.zip')) return 'device_model'
  if (lower.endsWith('.algorithm.zip')) return 'plugin'
  return null
}

export async function unzipBytes(input: ArrayBuffer | Uint8Array): Promise<Map<string, Uint8Array>> {
  const raw = input instanceof Uint8Array ? input : new Uint8Array(input)
  const view = new DataView(raw.buffer, raw.byteOffset, raw.byteLength)

  let eocdPos = -1
  const minPos = Math.max(0, raw.length - 65557)
  for (let pos = raw.length - 22; pos >= minPos; pos -= 1) {
    if (view.getUint32(pos, true) === 0x06054b50) {
      eocdPos = pos
      break
    }
  }
  if (eocdPos < 0) {
    throw new Error('Invalid ZIP archive: EOCD header not found')
  }

  const cdCount = view.getUint16(eocdPos + 10, true)
  const cdOffset = view.getUint32(eocdPos + 16, true)
  const dec = new TextDecoder('utf-8')
  const files = new Map<string, Uint8Array>()

  let ptr = cdOffset
  for (let i = 0; i < cdCount; i += 1) {
    if (ptr + 46 > raw.length || view.getUint32(ptr, true) !== 0x02014b50) {
      throw new Error('Invalid ZIP central directory')
    }
    const method = view.getUint16(ptr + 10, true)
    const compSize = view.getUint32(ptr + 20, true)
    const nameLen = view.getUint16(ptr + 28, true)
    const extraLen = view.getUint16(ptr + 30, true)
    const commentLen = view.getUint16(ptr + 32, true)
    const localOffset = view.getUint32(ptr + 42, true)
    const name = dec.decode(raw.subarray(ptr + 46, ptr + 46 + nameLen))
    ptr += 46 + nameLen + extraLen + commentLen

    if (name.endsWith('/')) continue
    if (!isSafeRelativeZipPath(name)) {
      throw new Error(`Unsafe ZIP entry path: ${name}`)
    }
    if (localOffset + 30 > raw.length || view.getUint32(localOffset, true) !== 0x04034b50) {
      throw new Error(`Invalid ZIP local header for ${name}`)
    }
    const localNameLen = view.getUint16(localOffset + 26, true)
    const localExtraLen = view.getUint16(localOffset + 28, true)
    const dataStart = localOffset + 30 + localNameLen + localExtraLen
    const dataEnd = dataStart + compSize
    if (dataEnd > raw.length) {
      throw new Error(`Corrupted ZIP entry data for ${name}`)
    }
    const compressedSlice = raw.subarray(dataStart, dataEnd)
    let content: Uint8Array
    if (method === 0) {
      content = new Uint8Array(compressedSlice)
    } else if (method === 8) {
      content = await inflateRawBytes(compressedSlice)
    } else {
      throw new Error(`Unsupported ZIP compression method ${method} for ${name}`)
    }
    files.set(name, content)
  }

  return files
}

export function buildDevicePackageZip(draft: DevicePackageDraft): {
  zipBytes: Uint8Array
  filename: string
  deviceId: string
  revision: number
  fileCount: number
} {
  const enc = new TextEncoder()
  const { deviceId, nameZh, nameEn } = extractDeviceIdentityFromYaml(draft.yamlText)
  const resolvedId = deviceId || 'acme.device.custom_unit'
  const rev =
    Number.isInteger(draft.meta.revision) && draft.meta.revision >= 1 ? draft.meta.revision : 1

  const metaObj: Record<string, unknown> = {
    schema: 'ies.market-artifact-meta',
    schema_version: '1.0.0',
    kind: 'device_model',
    id: resolvedId,
    revision: rev,
  }
  const localizedName: Record<string, string> = {}
  if (nameZh) localizedName.zh_cn = nameZh
  if (nameEn) localizedName.en_us = nameEn
  if (Object.keys(localizedName).length > 0) metaObj.name = localizedName
  if (draft.meta.description.trim()) metaObj.description = draft.meta.description.trim()
  if (draft.meta.license.trim()) metaObj.license = draft.meta.license.trim()
  if (draft.meta.compatibilityPies.trim()) {
    metaObj.compatibility = { pies: draft.meta.compatibilityPies.trim() }
  }
  const derivedPub = derivePublicPublisherFromDeviceId(resolvedId)
  if (derivedPub) {
    metaObj.publisher = derivedPub
  }

  const entries = new Map<string, Uint8Array>()
  entries.set(`${resolvedId}.device.yaml`, enc.encode(draft.yamlText))
  entries.set('meta.yaml', enc.encode(stringifyYaml(metaObj, { lineWidth: 0 })))

  const docMap: Array<[string, string]> = [
    ['README.md', draft.docs.readmeEn],
    ['README.zh-CN.md', draft.docs.readmeZh],
    ['CHANGELOG.md', draft.docs.changelogEn],
    ['CHANGELOG.zh-CN.md', draft.docs.changelogZh],
  ]
  for (const [docName, body] of docMap) {
    if (body.trim()) entries.set(docName, enc.encode(body))
  }

  for (const df of draft.dataFiles) {
    entries.set(normalizeDataPath(df.path), df.bytes)
  }
  for (const mf of draft.mediaFiles) {
    entries.set(normalizeAssetPath(mf.path), mf.bytes)
  }

  const zipBytes = encodeStoredZip(entries)
  return {
    zipBytes,
    filename: `${resolvedId}-r${rev}.device.zip`,
    deviceId: resolvedId,
    revision: rev,
    fileCount: entries.size,
  }
}

export async function readDevicePackageZip(
  input: ArrayBuffer | Uint8Array,
): Promise<DevicePackageDraft> {
  const entries = await unzipBytes(input)
  const dec = new TextDecoder('utf-8')
  const yamlCandidates = [...entries.keys()].filter(
    (name) => !name.includes('/') && name.endsWith('.device.yaml'),
  )
  if (yamlCandidates.length !== 1) {
    throw new Error(`Device ZIP must contain exactly 1 root *.device.yaml (found ${yamlCandidates.length})`)
  }
  const yamlText = dec.decode(entries.get(yamlCandidates[0]!)!)
  const { deviceId } = extractDeviceIdentityFromYaml(yamlText)

  let metaRaw: Record<string, unknown> = {}
  const rawMetaBytes = entries.get('meta.yaml')
  if (rawMetaBytes) {
    const parsedMeta = parseYaml(dec.decode(rawMetaBytes)) as unknown
    if (parsedMeta && typeof parsedMeta === 'object' && !Array.isArray(parsedMeta)) {
      metaRaw = parsedMeta as Record<string, unknown>
    }
  }

  const revNum =
    typeof metaRaw.revision === 'number' && Number.isInteger(metaRaw.revision) && metaRaw.revision >= 1
      ? metaRaw.revision
      : 1
  const compatObj =
    metaRaw.compatibility && typeof metaRaw.compatibility === 'object' && !Array.isArray(metaRaw.compatibility)
      ? (metaRaw.compatibility as Record<string, unknown>)
      : {}
  const compatPies =
    typeof compatObj.pies === 'string' && compatObj.pies.trim()
      ? compatObj.pies.trim()
      : DEFAULT_COMPAT_PIES
  const inferredPub = derivePublicPublisherFromDeviceId(deviceId)

  const dataFiles: DevicePackageDataFile[] = []
  const mediaFiles: DevicePackageMediaFile[] = []
  for (const [path, bytes] of [...entries.entries()].sort((a, b) => a[0].localeCompare(b[0]))) {
    if (path.startsWith('data/') && path.toLowerCase().endsWith('.csv')) {
      dataFiles.push({ path, bytes })
    } else if (path.startsWith('assets/')) {
      mediaFiles.push({ path, bytes, mediaType: inferMediaType(path) })
    }
  }

  const decodeOpt = (name: string): string => {
    const b = entries.get(name)
    return b ? dec.decode(b) : ''
  }

  return {
    yamlText,
    meta: {
      revision: revNum,
      description: typeof metaRaw.description === 'string' ? metaRaw.description : '',
      license: typeof metaRaw.license === 'string' && metaRaw.license.trim() ? metaRaw.license.trim() : 'MPL-2.0',
      publisher: inferredPub,
      compatibilityPies: compatPies,
    },
    docs: {
      readmeEn: decodeOpt('README.md'),
      readmeZh: decodeOpt('README.zh-CN.md'),
      changelogEn: decodeOpt('CHANGELOG.md'),
      changelogZh: decodeOpt('CHANGELOG.zh-CN.md'),
    },
    dataFiles,
    mediaFiles,
  }
}

export function rewritePackageForPublicRelease(
  draft: DevicePackageDraft,
  params: {
    publisher: string
    slug: string
    revision: number
    license: string
    description: string
  },
): DevicePackageDraft {
  const pub = params.publisher.trim()
  const slug = params.slug.trim()
  const nextId = `${pub}.device.${slug}`
  let nextYaml = draft.yamlText
  const parsed = parseYaml(draft.yamlText) as unknown
  if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) {
    const doc = { ...(parsed as Record<string, unknown>) }
    const dev = doc.device && typeof doc.device === 'object' && !Array.isArray(doc.device)
      ? { ...(doc.device as Record<string, unknown>) }
      : {}
    dev.id = nextId
    doc.device = dev
    nextYaml = stringifyYaml(doc, { lineWidth: 0 })
  }

  return {
    yamlText: nextYaml,
    meta: {
      revision: params.revision >= 1 ? params.revision : 1,
      description: params.description.trim(),
      license: params.license.trim() || 'MPL-2.0',
      publisher: pub,
      compatibilityPies: draft.meta.compatibilityPies.trim() || DEFAULT_COMPAT_PIES,
    },
    docs: { ...draft.docs },
    dataFiles: draft.dataFiles.map((df) => ({ path: df.path, bytes: new Uint8Array(df.bytes) })),
    mediaFiles: draft.mediaFiles.map((mf) => ({
      path: mf.path,
      bytes: new Uint8Array(mf.bytes),
      mediaType: mf.mediaType,
    })),
  }
}

export function summarizeCsvEntry(path: string, bytes: Uint8Array): CsvEntrySummary {
  const text = new TextDecoder('utf-8').decode(bytes).replace(/^\ufeff/, '')
  const lines = text.split(/\r?\n/)
  let kind: CsvEntrySummary['kind'] = 'unknown'
  let resolution: string | null = null
  let unit: string | null = null
  let headerCols: string[] = []
  let rowCount = 0

  for (const raw of lines) {
    const trimmed = raw.trim()
    if (!trimmed) continue
    if (trimmed.startsWith('#')) {
      const body = trimmed.slice(1).trim()
      const sep = body.indexOf(':')
      if (sep > 0) {
        const key = body.slice(0, sep).trim()
        const val = body.slice(sep + 1).trim()
        if (key === 'schema') {
          if (val === 'ies.device-data') kind = 'device_data'
          else if (val === 'ies.price-series') kind = 'price_series'
        } else if (key === 'resolution') {
          resolution = val
        } else if (key === 'unit') {
          unit = val
        }
      }
      continue
    }
    if (headerCols.length === 0) {
      headerCols = trimmed.split(',').map((c) => c.trim())
    } else {
      rowCount += 1
    }
  }

  const columns = headerCols.filter((c) => c && c.toLowerCase() !== 'step')
  return {
    path,
    kind,
    resolution,
    rowCount,
    columns,
    unit,
    sizeBytes: bytes.length,
    previewLines: lines.slice(0, 15),
  }
}
