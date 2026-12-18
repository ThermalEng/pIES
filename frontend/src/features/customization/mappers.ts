/**
 * 定制化 / 开放生态纯映射与 YAML 双向表单辅助（无网络、无 React 依赖）。
 */

import { parse as parseYaml, stringify as stringifyYaml } from 'yaml'
import type { PluginIndicatorDto } from '../config/contracts'
import type { DeviceCategory, DeviceKind, DeviceTier, EngineeringLocale, EngineeringSemantics } from '../../types'
import type {
  ArtifactDocsDto,
  ArtifactKindDto,
  ArtifactMediaItemDto,
  DeviceSummaryDto,
  LocalArtifactDto,
  MarketIndexItemDto,
  MarketModeDto,
  MemberArtifactStateDto,
} from './contracts'

export type ArtifactLifecycleStatus =
  | 'pending_approval'
  | 'rejected'
  | 'building'
  | 'ready'
  | 'build_failed'
  | 'disabled'

export interface UnifiedCatalogEntry {
  key: string
  id: string
  kind: ArtifactKindDto
  versionOrRevision: string
  displayNameZh: string
  displayNameEn: string
  description: string
  publisher: string | null
  maintainerEmail: string | null
  license: string | null
  compatibility: Record<string, string>
  compatible: boolean
  consumes: string[]
  produces: string[]
  sha256: string | null
  sizeBytes: number | null
  readmeUrl: string | null
  readmeZhUrl: string | null
  changelogUrl: string | null
  changelogZhUrl: string | null
  media: ArtifactMediaItemDto[]
  memberState: MemberArtifactStateDto
  localArtifact: LocalArtifactDto | null
  updateAvailable: boolean
  remoteVersionOrRevision: string | null
  deviceSummary: DeviceSummaryDto | null
  indicators: PluginIndicatorDto[]
  tags: string[]
  inPalette: boolean
  pinned: boolean
}

export interface DeviceFormPropertyRow {
  name: string
  value: string
  unit: string
  min: string
  max: string
  engineeringSemantics?: EngineeringSemantics
  /** 表单内重命名属性 ID 时的原 ID，用于沿用原 YAML 标量类型与附加字段 */
  previousName?: string
}

export interface DeviceFormInterfaceRow {
  name: string
  type: string
  carrier: string
  unit: string
  engineeringSemantics?: EngineeringSemantics
}

export interface DeviceBasicFormState {
  deviceId: string
  nameZh: string
  nameEn: string
  category?: DeviceCategory
  tier?: DeviceTier
  assetOrigin?: DeviceKind
  tags?: string[]
  properties: DeviceFormPropertyRow[]
  interfaces: DeviceFormInterfaceRow[]
  valid: boolean
}

/** 统一本地制品后台生命周期状态映射（approval_status × install_status）。 */
export function resolveArtifactLifecycleStatus(
  item: Pick<LocalArtifactDto, 'approval_status' | 'install_status'>,
): ArtifactLifecycleStatus {
  if (item.approval_status === 'pending') return 'pending_approval'
  if (item.approval_status === 'rejected') return 'rejected'
  if (item.install_status === 'building' || item.install_status === 'testing') return 'building'
  if (item.install_status === 'build_failed') return 'build_failed'
  if (item.install_status === 'disabled') return 'disabled'
  if (item.install_status === 'ready') return 'ready'
  return 'building'
}

function localizedFromMetadata(meta: Record<string, unknown>, fallbackId: string): { zh: string; en: string } {
  const names = meta.names && typeof meta.names === 'object' ? (meta.names as Record<string, unknown>) : null
  const zh = typeof names?.['zh-CN'] === 'string' && names['zh-CN']
    ? names['zh-CN']
    : typeof names?.zh_cn === 'string' && names.zh_cn
      ? names.zh_cn
      : fallbackId
  const en = typeof names?.['en-US'] === 'string' && names['en-US']
    ? names['en-US']
    : typeof names?.en_us === 'string' && names.en_us
      ? names.en_us
      : fallbackId
  return { zh, en }
}

function versionDisplayForLocal(item: LocalArtifactDto): string {
  return item.kind === 'device_model' ? `r${item.version}` : item.version
}

function versionDisplayForMarket(item: MarketIndexItemDto): string {
  if (item.kind === 'device_model') {
    return item.revision !== undefined && item.revision !== null ? `r${item.revision}` : 'r1'
  }
  return item.version ?? ''
}

function compareSemverStrings(a: string, b: string): number {
  const [aMain, aPre = ''] = a.split('-', 2)
  const [bMain, bPre = ''] = b.split('-', 2)
  const aParts = aMain.split('.').map((p) => Number.parseInt(p, 10))
  const bParts = bMain.split('.').map((p) => Number.parseInt(p, 10))
  const maxLen = Math.max(aParts.length, bParts.length)
  for (let i = 0; i < maxLen; i += 1) {
    const av = Number.isFinite(aParts[i]) ? aParts[i] : 0
    const bv = Number.isFinite(bParts[i]) ? bParts[i] : 0
    if (av !== bv) return av - bv
  }
  if (aPre === bPre) return a.localeCompare(b)
  if (!aPre) return 1
  if (!bPre) return -1
  return aPre.localeCompare(bPre)
}

function isNewerMarketEntry(candidate: MarketIndexItemDto, existing: MarketIndexItemDto): boolean {
  if (candidate.kind === 'device_model') {
    return Number(candidate.revision ?? 0) > Number(existing.revision ?? 0)
  }
  return compareSemverStrings(candidate.version ?? '', existing.version ?? '') > 0
}

function isMarketEntryCompatible(item: MarketIndexItemDto): boolean {
  return item.compatible !== false
}

function isPreferredMarketEntry(candidate: MarketIndexItemDto, existing: MarketIndexItemDto): boolean {
  const candCompat = isMarketEntryCompatible(candidate)
  const prevCompat = isMarketEntryCompatible(existing)
  if (candCompat !== prevCompat) {
    return candCompat
  }
  return isNewerMarketEntry(candidate, existing)
}

/**
 * 合并本地生态目录与远端市场索引为单一「市场与已安装」列表：
 * - local 模式不消费远端条目，仅展示已审批就绪的本地制品及成员状态；
 * - online 模式先将远端索引按 (kind, id) 折叠为最新一条版本/修订，再保留权威三态
 *   （remote / local_uninstalled / local_installed），并将仅存于本地的 ready/installed
 *   条目合并展示而不重复列出。
 */
export function mergeCatalogEntries(params: {
  localArtifacts: LocalArtifactDto[]
  marketItems: MarketIndexItemDto[]
  marketMode: MarketModeDto
}): UnifiedCatalogEntry[] {
  const { localArtifacts, marketItems, marketMode } = params
  const localByKey = new Map<string, LocalArtifactDto>()
  for (const art of localArtifacts) {
    localByKey.set(`${art.kind}:${art.stable_id}`, art)
  }

  const out: UnifiedCatalogEntry[] = []
  const seenKeys = new Set<string>()

  if (marketMode === 'online') {
    const latestRemoteByKey = new Map<string, MarketIndexItemDto>()
    const exactRemoteByKeyVer = new Map<string, MarketIndexItemDto>()
    for (const m of marketItems) {
      const key = `${m.kind}:${m.id}`
      const mVer = m.kind === 'device_model' ? String(m.revision ?? '') : (m.version ?? '')
      if (mVer) {
        exactRemoteByKeyVer.set(`${key}@${mVer}`, m)
      }
      const prev = latestRemoteByKey.get(key)
      if (!prev || isPreferredMarketEntry(m, prev)) {
        latestRemoteByKey.set(key, m)
      }
    }
    for (const m of latestRemoteByKey.values()) {
      const key = `${m.kind}:${m.id}`
      seenKeys.add(key)
      const local = localByKey.get(key) ?? null
      const meta = local?.metadata ?? {}
      const localReady = Boolean(local && local.approval_status === 'approved' && local.install_status === 'ready')
      const memberState: MemberArtifactStateDto = localReady
        ? local!.installed
          ? 'local_installed'
          : 'local_uninstalled'
        : m.member_state
      const remoteVer = versionDisplayForMarket(m)
      const exactMatch = localReady && local ? exactRemoteByKeyVer.get(`${key}@${local.version}`) ?? null : null
      const activeRemote = localReady && local ? exactMatch : m
      const localNames = localReady && local ? localizedFromMetadata(meta, m.id) : null
      const displayNameZh = localReady
        ? (localNames && localNames.zh !== m.id ? localNames.zh : '') || activeRemote?.name?.zh_cn || activeRemote?.name?.en_us || m.id
        : m.name?.zh_cn || m.name?.en_us || m.id
      const displayNameEn = localReady
        ? (localNames && localNames.en !== m.id ? localNames.en : '') || activeRemote?.name?.en_us || activeRemote?.name?.zh_cn || m.id
        : m.name?.en_us || m.name?.zh_cn || m.id
      const localPublisher = typeof meta.publisher === 'string' && meta.publisher.trim() ? meta.publisher.trim() : null
      const localMaintainerEmail =
        typeof meta.maintainer_email === 'string' && meta.maintainer_email.trim() ? meta.maintainer_email.trim() : null
      const remoteMaintainerEmail =
        typeof activeRemote?.maintainer_email === 'string' && activeRemote.maintainer_email.trim()
          ? activeRemote.maintainer_email.trim()
          : null
      const deviceSummary = (localReady
        ? (meta.device_summary ?? activeRemote?.device_summary ?? m.device_summary)
        : m.device_summary) ?? null
      const rawIndicators = localReady
        ? (Array.isArray(meta.indicators) ? meta.indicators : activeRemote?.indicators ?? m.indicators)
        : m.indicators
      const indicators = Array.isArray(rawIndicators) ? (rawIndicators as PluginIndicatorDto[]) : []
      const rawTags = localReady
        ? (Array.isArray(meta.device_summary?.tags) ? meta.device_summary?.tags : Array.isArray(meta.tags) ? meta.tags : activeRemote?.device_summary?.tags ?? m.device_summary?.tags)
        : m.device_summary?.tags
      const tags = Array.isArray(rawTags) ? rawTags.filter((t): t is string => typeof t === 'string' && t.trim().length > 0) : []
      out.push({
        key,
        id: m.id,
        kind: m.kind,
        versionOrRevision: localReady && local ? versionDisplayForLocal(local) : remoteVer,
        displayNameZh,
        displayNameEn,
        description: localReady
          ? (typeof meta.description === 'string' && meta.description ? meta.description : activeRemote?.description ?? '')
          : m.description,
        publisher: localReady ? (localPublisher ?? activeRemote?.publisher ?? null) : (m.publisher ?? null),
        maintainerEmail: localReady ? (localMaintainerEmail ?? remoteMaintainerEmail) : remoteMaintainerEmail,
        license: localReady
          ? (typeof meta.license === 'string' && meta.license ? meta.license : activeRemote?.license ?? null)
          : m.license,
        compatibility: localReady
          ? (meta.compatibility && typeof meta.compatibility === 'object' && !Array.isArray(meta.compatibility)
            ? (meta.compatibility as Record<string, string>)
            : activeRemote?.compatibility ?? {})
          : (m.compatibility ?? {}),
        compatible: isMarketEntryCompatible(m),
        consumes: localReady
          ? (Array.isArray(meta.consumes) ? (meta.consumes as string[]) : Array.isArray(activeRemote?.consumes) ? activeRemote!.consumes! : [])
          : (Array.isArray(m.consumes) ? m.consumes : []),
        produces: localReady
          ? (Array.isArray(meta.produces) ? (meta.produces as string[]) : Array.isArray(activeRemote?.produces) ? activeRemote!.produces! : [])
          : (Array.isArray(m.produces) ? m.produces : []),
        sha256: activeRemote?.sha256 ?? null,
        sizeBytes: activeRemote?.size_bytes ?? null,
        readmeUrl: activeRemote?.readme_url ?? null,
        readmeZhUrl: activeRemote?.readme_zh_url ?? null,
        changelogUrl: activeRemote?.changelog_url ?? null,
        changelogZhUrl: activeRemote?.changelog_zh_url ?? null,
        media: Array.isArray(activeRemote?.media) ? activeRemote!.media! : [],
        memberState,
        localArtifact: local,
        updateAvailable: Boolean(m.update_available),
        remoteVersionOrRevision: remoteVer,
        deviceSummary,
        indicators,
        tags,
        inPalette: Boolean(local?.in_palette),
        pinned: Boolean(local?.pinned),
      })
    }
  }

  for (const art of localArtifacts) {
    if (art.approval_status !== 'approved' || art.install_status !== 'ready') continue
    const key = `${art.kind}:${art.stable_id}`
    if (seenKeys.has(key)) continue
    seenKeys.add(key)
    const meta = art.metadata ?? {}
    const names = localizedFromMetadata(meta, art.stable_id)
    out.push({
      key,
      id: art.stable_id,
      kind: art.kind,
      versionOrRevision: versionDisplayForLocal(art),
      displayNameZh: names.zh,
      displayNameEn: names.en,
      description: typeof meta.description === 'string' ? meta.description : '',
      publisher: typeof meta.publisher === 'string' && meta.publisher.trim() ? meta.publisher.trim() : null,
      maintainerEmail:
        typeof meta.maintainer_email === 'string' && meta.maintainer_email.trim() ? meta.maintainer_email.trim() : null,
      license: typeof meta.license === 'string' ? meta.license : null,
      compatibility:
        meta.compatibility && typeof meta.compatibility === 'object' && !Array.isArray(meta.compatibility)
          ? (meta.compatibility as Record<string, string>)
          : {},
      compatible: true,
      consumes: Array.isArray(meta.consumes) ? (meta.consumes as string[]) : [],
      produces: Array.isArray(meta.produces) ? (meta.produces as string[]) : [],
      sha256: null,
      sizeBytes: null,
      readmeUrl: null,
      readmeZhUrl: null,
      changelogUrl: null,
      changelogZhUrl: null,
      media: [],
      memberState: art.installed ? 'local_installed' : 'local_uninstalled',
      localArtifact: art,
      updateAvailable: false,
      remoteVersionOrRevision: null,
      deviceSummary: meta.device_summary ?? null,
      indicators: Array.isArray(meta.indicators) ? (meta.indicators as PluginIndicatorDto[]) : [],
      tags: Array.isArray(meta.device_summary?.tags)
        ? meta.device_summary!.tags!.filter((t): t is string => typeof t === 'string' && t.trim().length > 0)
        : Array.isArray(meta.tags)
          ? (meta.tags as unknown[]).filter((t): t is string => typeof t === 'string' && t.trim().length > 0)
          : [],
      inPalette: Boolean(art.in_palette),
      pinned: Boolean(art.pinned),
    })
  }

  return out
}

/** 从 device-model YAML/JSON 文本解析常用基础字段表单。 */
export function parseDeviceFormFromText(rawText: string): DeviceBasicFormState {
  try {
    const parsed = parseYaml(rawText) as unknown
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
      return { deviceId: '', nameZh: '', nameEn: '', properties: [], interfaces: [], valid: false }
    }
    const doc = parsed as Record<string, unknown>
    const device = doc.device && typeof doc.device === 'object' && !Array.isArray(doc.device)
      ? (doc.device as Record<string, unknown>)
      : {}
    const names = device.names && typeof device.names === 'object' && !Array.isArray(device.names)
      ? (device.names as Record<string, unknown>)
      : {}
    const propsObj = doc.properties && typeof doc.properties === 'object' && !Array.isArray(doc.properties)
      ? (doc.properties as Record<string, unknown>)
      : {}
    const ifacesObj = doc.interfaces && typeof doc.interfaces === 'object' && !Array.isArray(doc.interfaces)
      ? (doc.interfaces as Record<string, unknown>)
      : {}

    const properties: DeviceFormPropertyRow[] = Object.entries(propsObj).map(([name, val]) => {
      const obj = val && typeof val === 'object' && !Array.isArray(val) ? (val as Record<string, unknown>) : {}
      const vr = obj.valid_range && typeof obj.valid_range === 'object' && !Array.isArray(obj.valid_range)
        ? (obj.valid_range as Record<string, unknown>)
        : {}
      return {
        name,
        value: obj.value === null || obj.value === undefined ? '' : String(obj.value),
        unit: typeof obj.unit === 'string' ? obj.unit : '',
        min: vr.minimum === null || vr.minimum === undefined ? '' : String(vr.minimum),
        max: vr.maximum === null || vr.maximum === undefined ? '' : String(vr.maximum),
        ...(obj.engineering_semantics ? { engineeringSemantics: obj.engineering_semantics as EngineeringSemantics } : {}),
      }
    })

    const interfaces: DeviceFormInterfaceRow[] = Object.entries(ifacesObj).map(([name, val]) => {
      const obj = val && typeof val === 'object' && !Array.isArray(val) ? (val as Record<string, unknown>) : {}
      return {
        name,
        type: typeof obj.type === 'string' && obj.type.trim() ? obj.type.trim() : 'blind',
        carrier: typeof obj.carrier === 'string' ? obj.carrier : 'electricity',
        unit: typeof obj.unit === 'string' ? obj.unit : 'kW',
        ...(obj.engineering_semantics ? { engineeringSemantics: obj.engineering_semantics as EngineeringSemantics } : {}),
      }
    })

    const parsedCategory =
      typeof device.category === 'string' &&
      ['generation', 'conversion', 'storage', 'boundary', 'load', 'network'].includes(device.category)
        ? (device.category as DeviceCategory)
        : 'conversion'
    const parsedTier =
      device.tier === 'generic' || device.tier === 'specialized'
        ? (device.tier as DeviceTier)
        : 'generic'
    const parsedOrigin: DeviceKind =
      doc.asset_origin === 'existing' || doc.asset_origin === 'new' ? doc.asset_origin : 'new'
    const parsedTags = Array.isArray(device.tags)
      ? device.tags.filter((t): t is string => typeof t === 'string' && t.trim().length > 0).map((t) => t.trim())
      : []

    return {
      deviceId: typeof device.id === 'string' ? device.id : '',
      nameZh: typeof names['zh-CN'] === 'string' ? names['zh-CN'] : '',
      nameEn: typeof names['en-US'] === 'string' ? names['en-US'] : '',
      category: parsedCategory,
      tier: parsedTier,
      assetOrigin: parsedOrigin,
      tags: parsedTags,
      properties,
      interfaces,
      valid: true,
    }
  } catch {
    return { deviceId: '', nameZh: '', nameEn: '', properties: [], interfaces: [], valid: false }
  }
}

function parseScalarForYaml(text: string): unknown {
  const trimmed = text.trim()
  if (trimmed === '') return ''
  if (trimmed === 'true') return true
  if (trimmed === 'false') return false
  const num = Number(trimmed)
  if (Number.isFinite(num) && /^-?\d+(\.\d+)?([eE][+-]?\d+)?$/.test(trimmed)) {
    return num
  }
  return text
}

export function editEngineeringText(
  semantics: EngineeringSemantics | undefined,
  field: 'label' | 'description' | 'direction',
  locale: EngineeringLocale,
  value: string,
): EngineeringSemantics | undefined {
  const next = { ...semantics }
  const translations = { ...next[field] }
  if (value.trim()) translations[locale] = value
  else delete translations[locale]
  if (Object.keys(translations).length) next[field] = translations
  else delete next[field]
  return Object.keys(next).length ? next : undefined
}

function mergePropertiesToYaml(
  prevProps: Record<string, unknown>,
  rows: DeviceFormPropertyRow[],
): Record<string, unknown> {
  const nextProps: Record<string, unknown> = {}
  for (const row of rows) {
    const key = row.name.trim()
    if (!key) continue
    const prevKey = row.previousName?.trim()
    const sourceKey = prevKey && prevKey !== key && prevProps[prevKey] !== undefined && prevProps[key] === undefined ? prevKey : key
    const existing = prevProps[sourceKey] && typeof prevProps[sourceKey] === 'object' && !Array.isArray(prevProps[sourceKey])
      ? ({ ...(prevProps[sourceKey] as Record<string, unknown>) })
      : {}
    const hadValue = 'value' in existing && existing.value !== undefined && existing.value !== null
    // 未改动原值时保留原类型（如 "001"、"true"），避免无意义的标量重推断
    if (!(hadValue && String(existing.value) === row.value)) {
      existing.value = parseScalarForYaml(row.value)
    }
    const existingUnit = typeof existing.unit === 'string' ? existing.unit : ''
    if (row.unit !== existingUnit || !('unit' in existing)) {
      existing.unit = row.unit.trim() || '1'
    }
    if (row.engineeringSemantics) existing.engineering_semantics = row.engineeringSemantics
    else if ('engineeringSemantics' in row) delete existing.engineering_semantics

    const prevVr = existing.valid_range && typeof existing.valid_range === 'object' && !Array.isArray(existing.valid_range)
      ? (existing.valid_range as Record<string, unknown>)
      : null
    const prevMin = prevVr?.minimum === null || prevVr?.minimum === undefined ? '' : String(prevVr.minimum)
    const prevMax = prevVr?.maximum === null || prevVr?.maximum === undefined ? '' : String(prevVr.maximum)
    if (row.min.trim() !== prevMin || row.max.trim() !== prevMax) {
      if (row.min.trim() !== '' || row.max.trim() !== '') {
        existing.valid_range = {
          minimum: row.min.trim() === '' ? null : Number(row.min),
          maximum: row.max.trim() === '' ? null : Number(row.max),
        }
      } else {
        delete existing.valid_range
      }
    }
    nextProps[key] = existing
  }
  return nextProps
}

function mergeInterfacesToYaml(
  prevIfaces: Record<string, unknown>,
  rows: DeviceFormInterfaceRow[],
): Record<string, unknown> {
  const nextIfaces: Record<string, unknown> = {}
  for (const row of rows) {
    const key = row.name.trim()
    if (!key) continue
    const existing = prevIfaces[key] && typeof prevIfaces[key] === 'object' && !Array.isArray(prevIfaces[key])
      ? ({ ...(prevIfaces[key] as Record<string, unknown>) })
      : {}
    existing.type = row.type.trim() || 'blind'
    existing.carrier = row.carrier.trim() || 'electricity'
    existing.unit = row.unit.trim() || 'kW'
    if (row.engineeringSemantics) existing.engineering_semantics = row.engineeringSemantics
    else if ('engineeringSemantics' in row) delete existing.engineering_semantics
    if (!existing.valid_range) {
      existing.valid_range = { minimum: 0, maximum: null }
    }
    nextIfaces[key] = existing
  }
  return nextIfaces
}

function parseDocForFormEdit(rawText: string): Record<string, unknown> {
  let doc: Record<string, unknown> = {}
  try {
    const parsed = parseYaml(rawText) as unknown
    if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) {
      doc = { ...(parsed as Record<string, unknown>) }
    }
  } catch {
    doc = {}
  }
  if (!doc.schema) doc.schema = 'ies.device-model'
  if (!doc.schema_version) doc.schema_version = '1.0.0'
  return doc
}

/** 仅按补丁改动 device-model YAML 中用户实际编辑的字段，保持未编辑字段原样不动。 */
export function patchDeviceFormInText(
  rawText: string,
  patch: Partial<Omit<DeviceBasicFormState, 'valid'>>,
): string {
  const doc = parseDocForFormEdit(rawText)
  const prevDevice = doc.device && typeof doc.device === 'object' && !Array.isArray(doc.device)
    ? ({ ...(doc.device as Record<string, unknown>) })
    : {}

  if ('nameZh' in patch || 'nameEn' in patch) {
    const prevNames = prevDevice.names && typeof prevDevice.names === 'object' && !Array.isArray(prevDevice.names)
      ? ({ ...(prevDevice.names as Record<string, unknown>) })
      : {}
    if ('nameZh' in patch && patch.nameZh !== undefined) {
      if (patch.nameZh.trim()) prevNames['zh-CN'] = patch.nameZh
      else delete prevNames['zh-CN']
    }
    if ('nameEn' in patch && patch.nameEn !== undefined) {
      if (patch.nameEn.trim()) prevNames['en-US'] = patch.nameEn
      else delete prevNames['en-US']
    }
    prevDevice.names = prevNames
  }
  if ('deviceId' in patch && patch.deviceId !== undefined) prevDevice.id = patch.deviceId.trim()
  if ('category' in patch && patch.category !== undefined) prevDevice.category = patch.category
  if ('tier' in patch && patch.tier !== undefined) prevDevice.tier = patch.tier
  if ('tags' in patch && patch.tags !== undefined) prevDevice.tags = patch.tags
  if (
    'deviceId' in patch ||
    'nameZh' in patch ||
    'nameEn' in patch ||
    'category' in patch ||
    'tier' in patch ||
    'tags' in patch
  ) {
    doc.device = prevDevice
  }

  if ('assetOrigin' in patch && patch.assetOrigin !== undefined) {
    doc.asset_origin = patch.assetOrigin
  }
  if ('properties' in patch && patch.properties !== undefined) {
    const prevProps = doc.properties && typeof doc.properties === 'object' && !Array.isArray(doc.properties)
      ? (doc.properties as Record<string, unknown>)
      : {}
    doc.properties = mergePropertiesToYaml(prevProps, patch.properties)
  }
  if ('interfaces' in patch && patch.interfaces !== undefined) {
    const prevIfaces = doc.interfaces && typeof doc.interfaces === 'object' && !Array.isArray(doc.interfaces)
      ? (doc.interfaces as Record<string, unknown>)
      : {}
    doc.interfaces = mergeInterfacesToYaml(prevIfaces, patch.interfaces)
  }

  return stringifyYaml(doc, { lineWidth: 0 })
}

/** 将常用基础字段表单回写至 device-model YAML，保留 equations 与 inputs 等其余顶层节。 */
export function applyDeviceFormToText(rawText: string, form: Omit<DeviceBasicFormState, 'valid'>): string {
  const doc = parseDocForFormEdit(rawText)

  const prevDevice = doc.device && typeof doc.device === 'object' && !Array.isArray(doc.device)
    ? (doc.device as Record<string, unknown>)
    : {}
  const prevNames = prevDevice.names && typeof prevDevice.names === 'object' && !Array.isArray(prevDevice.names)
    ? (prevDevice.names as Record<string, unknown>)
    : {}
  const nextNames: Record<string, unknown> = { ...prevNames }
  if (form.nameZh.trim()) nextNames['zh-CN'] = form.nameZh
  else delete nextNames['zh-CN']
  if (form.nameEn.trim()) nextNames['en-US'] = form.nameEn
  else delete nextNames['en-US']

  doc.device = {
    ...prevDevice,
    id: form.deviceId.trim(),
    names: nextNames,
    ...(form.category !== undefined ? { category: form.category } : {}),
    ...(form.tier !== undefined ? { tier: form.tier } : {}),
    ...(form.tags !== undefined ? { tags: form.tags } : {}),
  }
  if (form.assetOrigin !== undefined) {
    doc.asset_origin = form.assetOrigin
  }

  const prevProps = doc.properties && typeof doc.properties === 'object' && !Array.isArray(doc.properties)
    ? (doc.properties as Record<string, unknown>)
    : {}
  doc.properties = mergePropertiesToYaml(prevProps, form.properties)

  const prevIfaces = doc.interfaces && typeof doc.interfaces === 'object' && !Array.isArray(doc.interfaces)
    ? (doc.interfaces as Record<string, unknown>)
    : {}
  doc.interfaces = mergeInterfacesToYaml(prevIfaces, form.interfaces)

  if (!doc.equations || typeof doc.equations !== 'object') {
    doc.equations = { variables: {}, relations: [] }
  }

  return stringifyYaml(doc, { lineWidth: 0 })
}

/** 提取本地制品诊断摘要文本（拒绝原因/构建报错等）。 */
export function formatArtifactDiagnostics(diagnostics: Record<string, unknown> | null): string | null {
  if (!diagnostics || typeof diagnostics !== 'object') return null
  if (typeof diagnostics.rejected_reason === 'string' && diagnostics.rejected_reason) {
    return diagnostics.rejected_reason
  }
  if (typeof diagnostics.error === 'string' && diagnostics.error) {
    return diagnostics.error
  }
  if (typeof diagnostics.message === 'string' && diagnostics.message) {
    return diagnostics.message
  }
  const keys = Object.keys(diagnostics)
  return keys.length > 0 ? JSON.stringify(diagnostics) : null
}

/** 按当前界面语言选择说明或更新记录文本，缺失时显式回退至另一可用语言。 */
export function pickLocalizedDoc(
  docs: ArtifactDocsDto | null | undefined,
  docKind: 'readme' | 'changelog',
  locale: 'zh' | 'en',
): { content: string | null; fallbackLocale: 'zh' | 'en' | null } {
  if (!docs) return { content: null, fallbackLocale: null }
  const zhKey = docKind === 'readme' ? 'readme_zh' : 'changelog_zh'
  const enKey = docKind === 'readme' ? 'readme_en' : 'changelog_en'
  const zhVal = typeof docs[zhKey] === 'string' && docs[zhKey]?.trim() ? docs[zhKey]! : null
  const enVal = typeof docs[enKey] === 'string' && docs[enKey]?.trim() ? docs[enKey]! : null
  if (locale === 'zh') {
    if (zhVal) return { content: zhVal, fallbackLocale: null }
    if (enVal) return { content: enVal, fallbackLocale: 'en' }
    return { content: null, fallbackLocale: null }
  }
  if (enVal) return { content: enVal, fallbackLocale: null }
  if (zhVal) return { content: zhVal, fallbackLocale: 'zh' }
  return { content: null, fallbackLocale: null }
}
