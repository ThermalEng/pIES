/**
 * 开放生态制品二级详情页 (/custom/artifacts/:kind/:artifactId)。
 *
 * 展示：
 * 1. 制品身份头卡（名称、ID、类型、版本/修订、状态、发布者、许可证、兼容性、安装/启停/升级/导出操作）；
 * 2. 「功能介绍」：配图画廊（支持点击放大灯箱） + 本地化 README.md（SafeMarkdown 零 HTML 注入）；
 * 3. 「近期更新」：本地化 CHANGELOG.md；
 * 4. 「技术规格」：设备端口/属性/方程统计或插件阶段契约/资源配额/参数 Schema 明细。
 */

import { useCallback, useEffect, useMemo, useState } from 'react'
import { Link, useParams, useSearchParams } from 'react-router-dom'

import { SafeMarkdown } from '../components/SafeMarkdown'
import {
  Alert,
  Badge,
  Button,
  Card,
  Dialog,
  EmptyState,
  Spinner,
  Table,
  Tabs,
  TBody,
  TD,
  TH,
  THead,
  TR,
} from '../components/ui'
import {
  downloadDeviceSeedData,
  exportDeviceModel,
  exportDeviceModelZip,
  getEcosystemArtifactDetail,
  getEcosystemSettings,
  getMarketArtifactDetail,
  getMarketIndex,
  installEcosystemArtifact,
  installMarketArtifact,
  listEcosystemArtifacts,
  mergeCatalogEntries,
  pickLocalizedDoc,
  resolveArtifactLifecycleStatus,
  setEcosystemArtifactEnabled,
  uninstallMemberArtifact,
} from '../features/customization'
import type {
  ArtifactDetailResponseDto,
  ArtifactDocsDto,
  ArtifactKindDto,
  ArtifactMediaItemDto,
  DeviceSummarySeedDatasetDto,
  EcosystemSettingsDto,
  LocalArtifactDto,
  MarketArtifactDetailResponseDto,
  MarketIndexItemDto,
  UnifiedCatalogEntry,
} from '../features/customization'
import type {
  PluginFactorPresetDto,
  PluginIndicatorDto,
  PluginParameterPresetDto,
} from '../features/config'
import { downloadBlob } from '../shared/download'
import { resolveLocalizedText } from '../shared/localizedText'
import { regionCodeToFlagEmoji } from '../shared/units'
import { errorMessage, useI18n } from '../i18n'
import { pt } from '../i18n/pageMessages'

const VALID_KINDS = new Set<ArtifactKindDto>([
  'device_model',
  'data_generator',
  'generator',
  'solver',
  'evaluator',
  'algorithm',
])

type DetailTab = 'overview' | 'changelog' | 'specs'

function downloadTextFile(filename: string, text: string) {
  const blob = new Blob([text], { type: 'text/yaml;charset=utf-8' })
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = filename
  document.body.appendChild(a)
  a.click()
  document.body.removeChild(a)
  URL.revokeObjectURL(url)
}

function localizedSemanticsText(obj: unknown, locale: 'zh' | 'en', field: 'label' | 'description' | 'impact'): string {
  if (!obj || typeof obj !== 'object') return ''
  const sem = (obj as Record<string, unknown>).engineering_semantics
  if (!sem || typeof sem !== 'object') return ''
  const block = (sem as Record<string, unknown>)[field]
  if (!block || typeof block !== 'object') return ''
  const rec = block as Record<string, unknown>
  const primary = locale === 'zh' ? rec['zh-CN'] : rec['en-US']
  const fallback = locale === 'zh' ? rec['en-US'] : rec['zh-CN']
  if (typeof primary === 'string' && primary.trim()) return primary
  if (typeof fallback === 'string' && fallback.trim()) return fallback
  return ''
}

function formatRangeBound(bound: unknown, unlimitedLabel: string): string {
  if (bound === undefined || bound === null) return unlimitedLabel
  if (typeof bound === 'object') {
    const rec = bound as Record<string, unknown>
    if (typeof rec.property_ref === 'string' && rec.property_ref.trim()) {
      return rec.property_ref.trim()
    }
    return JSON.stringify(bound)
  }
  return String(bound)
}

function formatValidRange(vr: unknown): string {
  if (!vr || typeof vr !== 'object') return '—'
  const rec = vr as Record<string, unknown>
  const minVal = formatRangeBound(rec.minimum, '-∞')
  const maxVal = formatRangeBound(rec.maximum, '+∞')
  return `${minVal} ~ ${maxVal}`
}

function summarizeParamBinding(schema: Record<string, unknown>): string {
  const tags: string[] = []
  if (typeof schema.unit === 'string' && schema.unit.trim()) {
    tags.push(`unit: ${schema.unit.trim()}`)
  }
  const inspectNode = (node: Record<string, unknown>, prefix = '') => {
    if (node.project_reference && typeof node.project_reference === 'object') {
      const pr = node.project_reference as Record<string, unknown>
      tags.push(`${prefix}project_reference(${String(pr.kind ?? '')})`)
    }
    if (node.factor_reference && typeof node.factor_reference === 'object') {
      const fr = node.factor_reference as Record<string, unknown>
      tags.push(`${prefix}factor_reference(→ ${String(fr.product_unit_compatible_with ?? '')})`)
    }
    if (node.data_reference && typeof node.data_reference === 'object') {
      tags.push(`${prefix}data_reference`)
    }
  }
  inspectNode(schema)
  if (schema.items && typeof schema.items === 'object' && !Array.isArray(schema.items)) {
    const items = schema.items as Record<string, unknown>
    inspectNode(items, '[].')
    if (items.properties && typeof items.properties === 'object' && !Array.isArray(items.properties)) {
      for (const [k, v] of Object.entries(items.properties as Record<string, unknown>)) {
        if (v && typeof v === 'object' && !Array.isArray(v)) {
          inspectNode(v as Record<string, unknown>, `[].${k}: `)
        }
      }
    }
  }
  return tags.length > 0 ? tags.join(' · ') : '—'
}

export default function ArtifactDetailPage() {
  const { locale } = useI18n()
  const { kind: rawKind, artifactId: rawArtifactId } = useParams<{ kind: string; artifactId: string }>()
  const [searchParams] = useSearchParams()
  const fromAdmin = searchParams.get('from') === 'admin'
  const localIdRaw = searchParams.get('local_id')
  const localIdParam = localIdRaw && /^\d+$/.test(localIdRaw) ? Number.parseInt(localIdRaw, 10) : null
  const decodedId = rawArtifactId ? decodeURIComponent(rawArtifactId) : ''
  const validKind = rawKind && VALID_KINDS.has(rawKind as ArtifactKindDto) ? (rawKind as ArtifactKindDto) : null
  const marketBackHref = fromAdmin
    ? '/custom?tab=admin'
    : validKind && validKind !== 'device_model'
      ? '/custom?tab=market&section=plugins'
      : '/custom?tab=market'
  const backLabel = fromAdmin
    ? (locale === 'zh' ? '返回源与审批' : 'Back to Sources & Approval')
    : pt('ies.eco.detail_back')

  const [activeTab, setActiveTab] = useState<DetailTab>('overview')
  const [loading, setLoading] = useState(true)
  const [loadError, setLoadError] = useState<string | null>(null)
  const [actionError, setActionError] = useState<string | null>(null)
  const [busyAction, setBusyAction] = useState<string | null>(null)

  const [settings, setSettings] = useState<EcosystemSettingsDto | null>(null)
  const [localArtifacts, setLocalArtifacts] = useState<LocalArtifactDto[]>([])
  const [marketItems, setMarketItems] = useState<MarketIndexItemDto[]>([])
  const [localDetail, setLocalDetail] = useState<ArtifactDetailResponseDto | null>(null)
  const [marketDetail, setMarketDetail] = useState<MarketArtifactDetailResponseDto | null>(null)
  const [lightboxMedia, setLightboxMedia] = useState<{ src: string; caption: string } | null>(null)

  const loadDetail = useCallback(async () => {
    if (!validKind || !decodedId) {
      setLoading(false)
      return
    }
    setLoading(true)
    setLoadError(null)
    try {
      const [cfg, artifacts] = await Promise.all([
        getEcosystemSettings(),
        listEcosystemArtifacts(),
      ])
      setSettings(cfg)
      setLocalArtifacts(artifacts)

      let mItems: MarketIndexItemDto[] = []
      if (!fromAdmin && cfg.market_mode === 'online') {
        try {
          const market = await getMarketIndex()
          mItems = market.items
        } catch {
          mItems = []
        }
      }
      setMarketItems(mItems)

      const matchedLocal = (localIdParam !== null
        ? artifacts.find((a) => a.kind === validKind && a.id === localIdParam)
        : undefined)
        ?? artifacts.find(
          (a) => a.kind === validKind && (a.stable_id === decodedId || String(a.id) === decodedId),
        )
        ?? null
      const stableId = matchedLocal?.stable_id ?? decodedId

      if (fromAdmin) {
        const lDet = matchedLocal ? await getEcosystemArtifactDetail(matchedLocal.id) : null
        setLocalDetail(lDet)
        setMarketDetail(null)
        return
      }

      const localReady = Boolean(
        matchedLocal && matchedLocal.approval_status === 'approved' && matchedLocal.install_status === 'ready',
      )
      const hasRemoteEntry = mItems.some((m) => m.kind === validKind && m.id === stableId)
      const useLocal = Boolean(matchedLocal && (localReady || cfg.market_mode !== 'online' || !hasRemoteEntry))

      let lDet: ArtifactDetailResponseDto | null = null
      let mDet: MarketArtifactDetailResponseDto | null = null

      if (useLocal && matchedLocal) {
        lDet = await getEcosystemArtifactDetail(matchedLocal.id)
      }
      if (
        cfg.market_mode === 'online' &&
        (!lDet || (Object.keys(lDet.docs || {}).length === 0 && (lDet.media || []).length === 0))
      ) {
        try {
          mDet = await getMarketArtifactDetail({
            kind: validKind,
            artifact_id: stableId,
            ...(useLocal && matchedLocal ? { version_or_revision: matchedLocal.version } : {}),
          })
        } catch {
          mDet = null
        }
      }
      setLocalDetail(lDet)
      setMarketDetail(mDet)
    } catch (err) {
      setLoadError(errorMessage(err))
    } finally {
      setLoading(false)
    }
  }, [validKind, decodedId, fromAdmin, localIdParam])

  useEffect(() => {
    void loadDetail()
  }, [loadDetail])

  const entry: UnifiedCatalogEntry | null = useMemo(() => {
    if (fromAdmin || !validKind || !decodedId) return null
    const merged = mergeCatalogEntries({
      localArtifacts,
      marketItems,
      marketMode: settings?.market_mode ?? 'local',
    })
    return (
      merged.find(
        (e) =>
          e.kind === validKind &&
          (e.id === decodedId || (e.localArtifact && String(e.localArtifact.id) === decodedId)),
      ) ?? null
    )
  }, [fromAdmin, localArtifacts, marketItems, settings?.market_mode, validKind, decodedId])

  const mergedDocs: ArtifactDocsDto = useMemo(() => {
    if (fromAdmin) {
      return { ...(localDetail?.docs ?? {}) }
    }
    return {
      ...(marketDetail?.docs ?? {}),
      ...(localDetail?.docs ?? {}),
    }
  }, [fromAdmin, localDetail?.docs, marketDetail?.docs])

  const mediaList: ArtifactMediaItemDto[] = useMemo(() => {
    if (fromAdmin) {
      return localDetail?.media ?? []
    }
    if (localDetail?.media && localDetail.media.length > 0) return localDetail.media
    if (marketDetail?.media && marketDetail.media.length > 0) return marketDetail.media
    return localDetail ? [] : (entry?.media ?? [])
  }, [fromAdmin, localDetail, marketDetail?.media, entry?.media])

  const specs: Record<string, unknown> = useMemo(() => {
    if (fromAdmin) {
      return localDetail?.specs ?? {}
    }
    if (localDetail?.specs) return localDetail.specs
    if (marketDetail?.specs) return marketDetail.specs
    return {}
  }, [fromAdmin, localDetail?.specs, marketDetail?.specs])

  const resolveMarkdownImageSrc = useCallback(
    (rawSrc: string): string | null => {
      const cleaned = rawSrc.trim().replace(/^\.\//, '')
      const matched = mediaList.find(
        (m) => m.path === cleaned || m.path.replace(/^assets\//, '') === cleaned || m.url === rawSrc,
      )
      if (matched) return matched.url
      if (/^https?:\/\//i.test(cleaned) || cleaned.startsWith('/api/ecosystem/')) return cleaned
      return null
    },
    [mediaList],
  )

  const handleAction = async (
    action: 'remote_install' | 'local_install' | 'enable' | 'disable' | 'uninstall' | 'export' | 'export_zip',
  ) => {
    const targetLocal = entry?.localArtifact ?? localDetail?.artifact ?? null
    if (!entry && !targetLocal) return
    setBusyAction(action)
    setActionError(null)
    try {
      if (action === 'remote_install' && entry) {
        await installMarketArtifact({
          artifact_id: entry.id,
          kind: entry.kind,
          version_or_revision:
            entry.kind === 'device_model'
              ? Number((entry.remoteVersionOrRevision ?? '').replace(/^r/, '')) || 1
              : entry.remoteVersionOrRevision,
        })
      } else if (action === 'local_install' && targetLocal) {
        await installEcosystemArtifact(targetLocal.id)
      } else if (action === 'enable' && targetLocal) {
        await setEcosystemArtifactEnabled(targetLocal.id, true)
      } else if (action === 'disable' && targetLocal) {
        await setEcosystemArtifactEnabled(targetLocal.id, false)
      } else if (action === 'uninstall' && targetLocal) {
        await uninstallMemberArtifact(targetLocal.id)
      } else if (action === 'export' && targetLocal) {
        const res = await exportDeviceModel(targetLocal.id)
        downloadTextFile(res.filename, res.yaml_text)
        return
      } else if (action === 'export_zip' && targetLocal) {
        const blob = await exportDeviceModelZip(targetLocal.id)
        downloadBlob(blob, `${targetLocal.stable_id}-r${targetLocal.version}.device.zip`)
        return
      }
      await loadDetail()
    } catch (err) {
      setActionError(errorMessage(err))
    } finally {
      setBusyAction(null)
    }
  }

  if (!validKind || !decodedId) {
    return (
      <div className="ies-stack">
        <EmptyState
          icon="warning"
          title={pt('ies.eco.detail_not_found')}
          action={
            <Link to={marketBackHref} className="ies-btn ies-btn--secondary">
              ← {backLabel}
            </Link>
          }
        />
      </div>
    )
  }

  if (loading) {
    return (
      <div className="ies-page-placeholder">
        <Spinner size="lg" />
      </div>
    )
  }

  if (loadError) {
    return (
      <div className="ies-stack">
        <div>
          <Link to={marketBackHref} className="ies-btn ies-btn--ghost ies-btn--sm">
            ← {backLabel}
          </Link>
        </div>
        <Alert variant="error" title={loadError}>
          <Button size="sm" variant="secondary" onClick={() => void loadDetail()}>
            {pt('ies.eco.retry')}
          </Button>
        </Alert>
      </div>
    )
  }

  if (!entry && !localDetail && !marketDetail) {
    return (
      <div className="ies-stack">
        <EmptyState
          icon="info"
          title={pt('ies.eco.detail_not_found')}
          action={
            <Link to={marketBackHref} className="ies-btn ies-btn--secondary">
              ← {backLabel}
            </Link>
          }
        />
      </div>
    )
  }

  const fallbackLocalMeta = (localDetail?.artifact.metadata ?? {}) as Record<string, unknown>
  const fallbackNames =
    fallbackLocalMeta.names && typeof fallbackLocalMeta.names === 'object' && !Array.isArray(fallbackLocalMeta.names)
      ? (fallbackLocalMeta.names as Record<string, unknown>)
      : {}
  const fallbackZh =
    (typeof fallbackNames['zh-CN'] === 'string' && fallbackNames['zh-CN']) ||
    (typeof fallbackNames.zh_cn === 'string' && fallbackNames.zh_cn) ||
    ''
  const fallbackEn =
    (typeof fallbackNames['en-US'] === 'string' && fallbackNames['en-US']) ||
    (typeof fallbackNames.en_us === 'string' && fallbackNames.en_us) ||
    ''
  const title = entry
    ? locale === 'en'
      ? entry.displayNameEn
      : entry.displayNameZh
    : (locale === 'en' ? fallbackEn || fallbackZh : fallbackZh || fallbackEn) ||
      localDetail?.artifact.stable_id ||
      marketDetail?.item.id ||
      decodedId
  const stableId = entry?.id ?? localDetail?.artifact.stable_id ?? marketDetail?.item.id ?? decodedId
  const verDisplay = entry?.versionOrRevision
    ?? (localDetail?.artifact
        ? localDetail.artifact.kind === 'device_model'
          ? `r${localDetail.artifact.version}`
          : localDetail.artifact.version
        : null)
    ?? marketDetail?.item.version
    ?? '—'
  const description = entry?.description
    ?? (typeof fallbackLocalMeta.description === 'string' ? fallbackLocalMeta.description : '')
    ?? marketDetail?.item.description
    ?? ''
  const publisher = entry?.publisher
    ?? (typeof fallbackLocalMeta.publisher === 'string' && fallbackLocalMeta.publisher.trim() ? fallbackLocalMeta.publisher.trim() : null)
    ?? marketDetail?.item.publisher
    ?? null
  const maintainerEmail = entry?.maintainerEmail
    ?? (typeof fallbackLocalMeta.maintainer_email === 'string' && fallbackLocalMeta.maintainer_email.trim() ? fallbackLocalMeta.maintainer_email.trim() : null)
    ?? marketDetail?.item.maintainer_email
    ?? null
  const license = entry?.license
    ?? (typeof fallbackLocalMeta.license === 'string' && fallbackLocalMeta.license.trim() ? fallbackLocalMeta.license.trim() : null)
    ?? marketDetail?.item.license
    ?? null
  const compat = entry?.compatibility
    ?? (fallbackLocalMeta.compatibility && typeof fallbackLocalMeta.compatibility === 'object' && !Array.isArray(fallbackLocalMeta.compatibility)
        ? (fallbackLocalMeta.compatibility as Record<string, string>)
        : marketDetail?.item.compatibility ?? {})

  const localArt = entry?.localArtifact ?? localDetail?.artifact ?? null
  const localLife = localArt ? resolveArtifactLifecycleStatus(localArt) : null
  const isLocalReady = localLife === null || localLife === 'ready'
  const memberState = entry?.memberState ?? (localArt?.installed ? 'local_installed' : 'local_uninstalled')
  const stateLabel =
    memberState === 'remote'
      ? pt('ies.eco.state_remote')
      : memberState === 'local_installed'
        ? pt('ies.eco.state_local_installed')
        : pt('ies.eco.state_local_uninstalled')
  const stateVariant =
    memberState === 'local_installed'
      ? 'success'
      : memberState === 'local_uninstalled'
        ? 'info'
        : 'neutral'

  const readmePick = pickLocalizedDoc(mergedDocs, 'readme', locale)
  const changelogPick = pickLocalizedDoc(mergedDocs, 'changelog', locale)

  const deviceInterfaces = specs.interfaces && typeof specs.interfaces === 'object'
    ? Object.entries(specs.interfaces as Record<string, Record<string, unknown>>)
    : []
  const deviceProperties = specs.properties && typeof specs.properties === 'object'
    ? Object.entries(specs.properties as Record<string, Record<string, unknown>>)
    : []
  const equationsSummary = specs.equations_summary && typeof specs.equations_summary === 'object'
    ? (specs.equations_summary as { variable_count?: number; relation_count?: number })
    : null
  const equationsSpec = specs.equations && typeof specs.equations === 'object'
    ? (specs.equations as {
        variables?: Record<string, Record<string, unknown>>
        relations?: Array<Record<string, unknown>>
      })
    : null
  const equationRelations = Array.isArray(equationsSpec?.relations) ? equationsSpec.relations : []
  const equationVariables = equationsSpec?.variables && typeof equationsSpec.variables === 'object'
    ? Object.entries(equationsSpec.variables)
    : []
  const deviceSummary = entry?.deviceSummary ?? localArt?.metadata?.device_summary ?? null
  const economicsSummary = deviceSummary?.economics_summary ?? null
  const regionalEconomicsSummary = deviceSummary?.regional_economics_summary ?? null
  const regionalEconomicsEntries = regionalEconomicsSummary
    ? Object.entries(regionalEconomicsSummary).filter(([, v]) => Boolean(v && typeof v === 'object'))
    : []
  const rawEconomics =
    specs.economics && typeof specs.economics === 'object' && !Array.isArray(specs.economics)
      && Object.keys(specs.economics as Record<string, unknown>).length > 0
      ? (specs.economics as Record<string, unknown>)
      : null
  const rawRegionalEconomics =
    specs.regional_economics && typeof specs.regional_economics === 'object' && !Array.isArray(specs.regional_economics)
      && Object.keys(specs.regional_economics as Record<string, unknown>).length > 0
      ? (specs.regional_economics as Record<string, unknown>)
      : null
  const rawEconData = rawRegionalEconomics ?? rawEconomics
  const rawEconKey = rawRegionalEconomics ? 'regional_economics' : 'economics'
  const seedDatasets: DeviceSummarySeedDatasetDto[] =
    (localArt?.metadata?.seed_datasets && Array.isArray(localArt.metadata.seed_datasets)
      ? localArt.metadata.seed_datasets
      : deviceSummary?.seed_datasets) ?? []
  const pluginParamSchema = specs.parameters_schema && typeof specs.parameters_schema === 'object'
    ? ((specs.parameters_schema as Record<string, unknown>).properties as Record<string, Record<string, unknown>> | undefined)
    : undefined
  const pluginParamEntries = pluginParamSchema ? Object.entries(pluginParamSchema) : []
  const pluginIndicators: PluginIndicatorDto[] = Array.isArray(specs.indicators)
    ? (specs.indicators as PluginIndicatorDto[])
    : (entry?.indicators ?? [])
  const pluginFactorPresets: PluginFactorPresetDto[] = Array.isArray(specs.factor_presets)
    ? (specs.factor_presets as PluginFactorPresetDto[])
    : []
  const pluginParamPresets: PluginParameterPresetDto[] = Array.isArray(specs.parameter_presets)
    ? (specs.parameter_presets as PluginParameterPresetDto[])
    : []
  const pluginResources = specs.resources && typeof specs.resources === 'object'
    ? (specs.resources as { default?: Record<string, unknown>; maximum?: Record<string, unknown> })
    : null

  return (
    <div className="ies-stack ies-eco-detail">
      <div>
        <Link to={marketBackHref} className="ies-btn ies-btn--ghost ies-btn--sm" data-testid="artifact-detail-back">
          ← {backLabel}
        </Link>
      </div>

      {actionError ? (
        <Alert variant="error" title={actionError} closable onClose={() => setActionError(null)} />
      ) : null}

      <Card>
        <div className="ies-eco-detail__header">
          <div className="ies-eco-detail__title-block">
            <div className="ies-flex" style={{ gap: 'var(--ies-space-2)' }}>
              <Badge variant="neutral" size="sm" label={pt(`ies.eco.kind.${validKind}`)} />
              <Badge variant="neutral" size="sm" label={verDisplay} />
              {validKind === 'device_model' && deviceSummary?.category ? (
                <Badge variant="neutral" size="sm" label={deviceSummary.category} />
              ) : null}
              {validKind === 'device_model' && deviceSummary?.tier ? (
                <Badge variant={deviceSummary.tier === 'generic' ? 'primary' : 'neutral'} size="sm" label={deviceSummary.tier} />
              ) : null}
              {validKind === 'device_model' && deviceSummary?.asset_origin ? (
                <Badge variant="neutral" size="sm" label={deviceSummary.asset_origin} />
              ) : null}
              {localLife && localLife !== 'ready' ? (
                <Badge
                  variant={localLife === 'build_failed' || localLife === 'rejected' ? 'danger' : 'info'}
                  size="sm"
                  label={pt(`ies.eco.life.${localLife}`)}
                />
              ) : (
                <Badge variant={stateVariant} size="sm" label={stateLabel} />
              )}
            </div>
            <h1 className="ies-page-title" style={{ marginTop: 'var(--ies-space-2)' }}>{title}</h1>
            <div className="ies-mono ies-eco-detail__id">{stableId}</div>
            {description ? <p className="ies-page-subtitle" style={{ marginTop: 'var(--ies-space-1)' }}>{description}</p> : null}
            <div className="ies-custom-card__meta" style={{ marginTop: 'var(--ies-space-2)' }}>
              {publisher ? <span>{pt('ies.eco.publisher')}：{publisher}</span> : null}
              {license ? <span>{pt('ies.eco.license')}：{license}</span> : null}
              {Object.keys(compat).length > 0 ? (
                <span>
                  {pt('ies.eco.detail_compat')}：
                  {Object.entries(compat).map(([k, v]) => `${k} ${v}`).join(' · ')}
                </span>
              ) : null}
              {maintainerEmail ? (
                <span>
                  {pt('ies.eco.maintainer')}：{' '}
                  <a href={`mailto:${maintainerEmail}`} className="ies-inline-link">
                    {maintainerEmail}
                  </a>
                </span>
              ) : null}
            </div>
          </div>

          {(entry || localArt) ? (
            <div className="ies-table__actions" style={{ alignSelf: 'flex-start' }}>
              {entry && isLocalReady && memberState === 'remote' ? (() => {
                const incompatibleReason = !entry.compatible
                  ? (entry.compatibility.pies
                      ? pt('ies.eco.incompatible_platform', { ver: entry.compatibility.pies })
                      : pt('ies.eco.incompatible_platform_generic'))
                  : undefined
                return (
                  <Button
                    size="sm"
                    variant="primary"
                    loading={busyAction === 'remote_install'}
                    disabled={busyAction !== null || !entry.compatible}
                    title={incompatibleReason}
                    onClick={() => void handleAction('remote_install')}
                  >
                    {entry.compatible ? pt('ies.eco.download_install') : incompatibleReason}
                  </Button>
                )
              })() : null}
              {entry && isLocalReady && memberState === 'local_uninstalled' && localArt ? (
                <Button
                  size="sm"
                  variant="primary"
                  loading={busyAction === 'local_install'}
                  disabled={busyAction !== null}
                  onClick={() => void handleAction('local_install')}
                >
                  {pt('ies.eco.install')}
                </Button>
              ) : null}
              {entry && isLocalReady && memberState === 'local_installed' && localArt ? (
                <>
                  <Button
                    size="sm"
                    variant="secondary"
                    loading={busyAction === (localArt.enabled ? 'disable' : 'enable')}
                    disabled={busyAction !== null}
                    onClick={() => void handleAction(localArt.enabled ? 'disable' : 'enable')}
                  >
                    {localArt.enabled ? pt('ies.custom.disable') : pt('ies.custom.enable')}
                  </Button>
                  <Button
                    size="sm"
                    variant="danger-outline"
                    loading={busyAction === 'uninstall'}
                    disabled={busyAction !== null}
                    onClick={() => void handleAction('uninstall')}
                  >
                    {pt('ies.eco.uninstall')}
                  </Button>
                </>
              ) : null}
              {entry && isLocalReady && entry.updateAvailable ? (
                <Button
                  size="sm"
                  variant="secondary"
                  loading={busyAction === 'remote_install'}
                  disabled={busyAction !== null}
                  onClick={() => void handleAction('remote_install')}
                >
                  {pt('ies.eco.upgrade_to', { ver: entry.remoteVersionOrRevision ?? '' })}
                </Button>
              ) : null}
              {validKind === 'device_model' && localArt ? (
                <>
                  <Button
                    size="sm"
                    variant="secondary"
                    loading={busyAction === 'export'}
                    disabled={busyAction !== null}
                    onClick={() => void handleAction('export')}
                  >
                    {pt('ies.eco.export_device')}
                  </Button>
                  <Button
                    size="sm"
                    variant="secondary"
                    loading={busyAction === 'export_zip'}
                    disabled={busyAction !== null}
                    onClick={() => void handleAction('export_zip')}
                  >
                    {pt('ies.eco.export_zip')}
                  </Button>
                </>
              ) : null}
            </div>
          ) : null}
        </div>
      </Card>

      <Tabs<DetailTab>
        activeId={activeTab}
        ariaLabel={title}
        onChange={setActiveTab}
        items={[
          { id: 'overview', label: pt('ies.eco.detail_tab_overview') },
          { id: 'changelog', label: pt('ies.eco.detail_tab_changelog') },
          { id: 'specs', label: pt('ies.eco.detail_tab_specs') },
        ]}
      />

      {activeTab === 'overview' ? (
        <div className="ies-stack">
          {mediaList.length > 0 ? (
            <Card title={pt('ies.eco.detail_media_title')}>
              <div className="ies-eco-media-grid">
                {mediaList.map((item, idx) => {
                  const captionText = locale === 'en'
                    ? item.caption?.en_us || item.caption?.zh_cn || item.path
                    : item.caption?.zh_cn || item.caption?.en_us || item.path
                  return (
                    <button
                      key={`${item.path}-${idx}`}
                      type="button"
                      className="ies-eco-media-card"
                      onClick={() => setLightboxMedia({ src: item.url, caption: captionText })}
                    >
                      <div className="ies-eco-media-frame">
                        <img
                          src={item.url}
                          alt={captionText}
                          className="ies-eco-media-img"
                        />
                      </div>
                      <div className="ies-eco-media-footer">
                        <span>{captionText}</span>
                        <span className="ies-eco-media-zoom">{pt('ies.eco.detail_media_zoom')}</span>
                      </div>
                    </button>
                  )
                })}
              </div>
            </Card>
          ) : null}

          <Card title={pt('ies.eco.detail_tab_overview')}>
            {readmePick.content ? (
              <div className="ies-stack">
                {readmePick.fallbackLocale ? (
                  <Alert variant="info" title={pt('ies.eco.detail_doc_fallback')} />
                ) : null}
                <SafeMarkdown
                  content={readmePick.content}
                  resolveImageSrc={resolveMarkdownImageSrc}
                  onImageClick={(src, alt) => setLightboxMedia({ src, caption: alt || title })}
                />
              </div>
            ) : (
              <EmptyState icon="info" title={pt('ies.eco.detail_no_readme')} />
            )}
          </Card>
        </div>
      ) : null}

      {activeTab === 'changelog' ? (
        <Card title={pt('ies.eco.detail_tab_changelog')}>
          {changelogPick.content ? (
            <div className="ies-stack">
              {changelogPick.fallbackLocale ? (
                <Alert variant="info" title={pt('ies.eco.detail_doc_fallback')} />
              ) : null}
              <SafeMarkdown
                content={changelogPick.content}
                resolveImageSrc={resolveMarkdownImageSrc}
                onImageClick={(src, alt) => setLightboxMedia({ src, caption: alt || title })}
              />
            </div>
          ) : (
            <EmptyState icon="info" title={pt('ies.eco.detail_no_changelog')} />
          )}
        </Card>
      ) : null}

      {activeTab === 'specs' ? (
        <div className="ies-stack">
          {validKind === 'device_model' ? (
            <>
              <Card title={pt('ies.eco.detail_specs_interfaces')}>
                {deviceInterfaces.length > 0 ? (
                  <Table>
                    <THead>
                      <TR>
                        <TH>{pt('ies.eco.detail_col_name')}</TH>
                        <TH>{pt('ies.eco.detail_col_direction')}</TH>
                        <TH>{pt('ies.eco.detail_col_carrier')}</TH>
                        <TH>{pt('ies.eco.detail_col_unit')}</TH>
                        <TH>{pt('ies.eco.detail_col_range')}</TH>
                        <TH>{pt('ies.eco.detail_col_desc')}</TH>
                      </TR>
                    </THead>
                    <TBody>
                      {deviceInterfaces.map(([name, info]) => (
                        <TR key={name}>
                          <TD className="ies-mono">{name}</TD>
                          <TD className="ies-mono">{String(info.type ?? '—')}</TD>
                          <TD className="ies-mono">{String(info.carrier ?? '—')}</TD>
                          <TD className="ies-mono">{String(info.unit ?? '—')}</TD>
                          <TD className="ies-mono">{formatValidRange(info.valid_range)}</TD>
                          <TD>{localizedSemanticsText(info, locale, 'description') || localizedSemanticsText(info, locale, 'label') || '—'}</TD>
                        </TR>
                      ))}
                    </TBody>
                  </Table>
                ) : (
                  <EmptyState icon="info" title="—" />
                )}
              </Card>

              <Card title={pt('ies.eco.detail_specs_properties')}>
                {deviceProperties.length > 0 ? (
                  <Table>
                    <THead>
                      <TR>
                        <TH>{pt('ies.eco.detail_col_name')}</TH>
                        <TH>{pt('ies.eco.detail_col_default')}</TH>
                        <TH>{pt('ies.eco.detail_col_unit')}</TH>
                        <TH>{pt('ies.eco.detail_col_range')}</TH>
                        <TH>{pt('ies.eco.detail_col_desc')}</TH>
                      </TR>
                    </THead>
                    <TBody>
                      {deviceProperties.map(([name, info]) => (
                        <TR key={name}>
                          <TD className="ies-mono">{name}</TD>
                          <TD className="ies-mono">{info.value !== undefined && info.value !== null ? String(info.value) : '—'}</TD>
                          <TD className="ies-mono">{String(info.unit ?? '—')}</TD>
                          <TD className="ies-mono">{formatValidRange(info.valid_range)}</TD>
                          <TD>{localizedSemanticsText(info, locale, 'description') || localizedSemanticsText(info, locale, 'label') || '—'}</TD>
                        </TR>
                      ))}
                    </TBody>
                  </Table>
                ) : (
                  <EmptyState icon="info" title="—" />
                )}
              </Card>

              {(equationsSummary || equationRelations.length > 0 || equationVariables.length > 0) ? (
                <Card title={pt('ies.eco.detail_specs_equations')}>
                  <div className="ies-stack">
                    {equationsSummary ? (
                      <div className="ies-flex" style={{ gap: 'var(--ies-space-4)' }}>
                        <span>
                          {pt('ies.eco.detail_eq_vars')}：<strong>{equationsSummary.variable_count ?? equationVariables.length}</strong>
                        </span>
                        <span>
                          {pt('ies.eco.detail_eq_rels')}：<strong>{equationsSummary.relation_count ?? equationRelations.length}</strong>
                        </span>
                      </div>
                    ) : null}
                    {equationVariables.length > 0 ? (
                      <Table>
                        <THead>
                          <TR>
                            <TH>{pt('ies.eco.detail_col_name')}</TH>
                            <TH>{pt('ies.eco.detail_col_unit')}</TH>
                            <TH>{pt('ies.eco.detail_col_range')}</TH>
                            <TH>{pt('ies.eco.detail_col_desc')}</TH>
                          </TR>
                        </THead>
                        <TBody>
                          {equationVariables.map(([name, info]) => (
                            <TR key={name}>
                              <TD className="ies-mono">{name}</TD>
                              <TD className="ies-mono">{String(info.unit ?? '—')}</TD>
                              <TD className="ies-mono">{formatValidRange(info.valid_range)}</TD>
                              <TD>{localizedSemanticsText(info, locale, 'description') || localizedSemanticsText(info, locale, 'label') || '—'}</TD>
                            </TR>
                          ))}
                        </TBody>
                      </Table>
                    ) : null}
                    {equationRelations.length > 0 ? (
                      <Table>
                        <THead>
                          <TR>
                            <TH>{pt('ies.eco.detail_col_name')}</TH>
                            <TH>{pt('ies.eco.detail_eq_domain')}</TH>
                            <TH>{pt('ies.eco.detail_eq_expr')}</TH>
                            <TH>{pt('ies.eco.detail_eq_desc')}</TH>
                          </TR>
                        </THead>
                        <TBody>
                          {equationRelations.map((rel, idx) => (
                            <TR key={String(rel.id ?? idx)}>
                              <TD className="ies-mono">{String(rel.id ?? `rel_${idx + 1}`)}</TD>
                              <TD className="ies-mono">{String(rel.domain ?? 't')}</TD>
                              <TD className="ies-mono">{String(rel.expression ?? '—')}</TD>
                              <TD>{localizedSemanticsText(rel, locale, 'description') || localizedSemanticsText(rel, locale, 'label') || '—'}</TD>
                            </TR>
                          ))}
                        </TBody>
                      </Table>
                    ) : null}
                  </div>
                </Card>
              ) : null}

              {(regionalEconomicsEntries.length > 0 || economicsSummary || (deviceSummary?.has_economics && rawEconData)) ? (
                <Card title={pt('ies.eco.detail_specs_economics')}>
                  <div className="ies-stack--sm">
                    {regionalEconomicsEntries.length > 0 ? (
                      regionalEconomicsEntries.map(([regionCode, regionEcon]) => {
                        const flag = regionCodeToFlagEmoji(regionCode)
                        return (
                          <div
                            key={regionCode}
                            className="ies-stack--xs"
                            style={
                              regionalEconomicsEntries.length > 1
                                ? {
                                    padding: 'var(--ies-space-2)',
                                    border: '1px solid var(--ies-color-border)',
                                    borderRadius: '6px',
                                  }
                                : undefined
                            }
                          >
                            <div className="ies-text-note">
                              <strong>{flag ? `${flag} ` : ''}{regionCode}</strong>
                              {' · '}Currency: {regionEcon.currency ?? '—'}
                              {regionEcon.price_basis ? ` · ${regionEcon.price_basis}` : ''}
                            </div>
                            {regionEcon.construction?.map((c) => (
                              <div key={c.id} className="ies-mono" style={{ fontSize: 'var(--ies-fs-xs)' }}>
                                construction.{c.id}
                                {c.fixed ? `: fixed=${c.fixed.value} ${c.fixed.unit}` : ''}
                                {c.linear?.length ? ` linear=[${c.linear.map((l) => `${l.property}*${l.unit_cost.value} ${l.unit_cost.unit}`).join(', ')}]` : ''}
                              </div>
                            ))}
                            {regionEcon.maintenance?.map((m) => (
                              <div key={m.id} className="ies-mono" style={{ fontSize: 'var(--ies-fs-xs)' }}>
                                maintenance.{m.id} ({m.kind})
                                {m.unit_cost ? `: ${m.unit_cost.value} ${m.unit_cost.unit}` : ''}
                              </div>
                            ))}
                            {regionEcon.energy_tariffs?.map((tf) => (
                              <div key={tf.interface} className="ies-mono" style={{ fontSize: 'var(--ies-fs-xs)' }}>
                                tariff.{tf.interface} ({tf.direction} · {tf.pricing_kind})
                                {tf.value ? `: ${tf.value.value} ${tf.value.unit}` : ''}
                              </div>
                            ))}
                          </div>
                        )
                      })
                    ) : economicsSummary ? (
                      <>
                        <div className="ies-text-note">
                          Currency: {economicsSummary.currency ?? '—'}
                          {economicsSummary.price_basis ? ` · ${economicsSummary.price_basis}` : ''}
                        </div>
                        {economicsSummary.construction?.map((c) => (
                          <div key={c.id} className="ies-mono" style={{ fontSize: 'var(--ies-fs-xs)' }}>
                            construction.{c.id}
                            {c.fixed ? `: fixed=${c.fixed.value} ${c.fixed.unit}` : ''}
                            {c.linear?.length ? ` linear=[${c.linear.map((l) => `${l.property}*${l.unit_cost.value} ${l.unit_cost.unit}`).join(', ')}]` : ''}
                          </div>
                        ))}
                        {economicsSummary.maintenance?.map((m) => (
                          <div key={m.id} className="ies-mono" style={{ fontSize: 'var(--ies-fs-xs)' }}>
                            maintenance.{m.id} ({m.kind})
                            {m.unit_cost ? `: ${m.unit_cost.value} ${m.unit_cost.unit}` : ''}
                          </div>
                        ))}
                        {economicsSummary.energy_tariffs?.map((tf) => (
                          <div key={tf.interface} className="ies-mono" style={{ fontSize: 'var(--ies-fs-xs)' }}>
                            tariff.{tf.interface} ({tf.direction} · {tf.pricing_kind})
                            {tf.value ? `: ${tf.value.value} ${tf.value.unit}` : ''}
                          </div>
                        ))}
                      </>
                    ) : null}
                    {rawEconData ? (
                      (regionalEconomicsEntries.length > 0 || economicsSummary) ? (
                        <details style={{ marginTop: 'var(--ies-space-2)' }}>
                          <summary className="ies-text-note" style={{ cursor: 'pointer' }}>
                            {locale === 'zh'
                              ? `展开完整原始经济配置 (${rawEconKey})`
                              : `Show full raw ${rawEconKey} spec`}
                          </summary>
                          <pre className="ies-mono" style={{ fontSize: 'var(--ies-fs-xs)', margin: '6px 0 0', whiteSpace: 'pre-wrap' }}>
                            {JSON.stringify(rawEconData, null, 2)}
                          </pre>
                        </details>
                      ) : (
                        <pre className="ies-mono" style={{ fontSize: 'var(--ies-fs-xs)', margin: 0, whiteSpace: 'pre-wrap' }}>
                          {JSON.stringify(rawEconData, null, 2)}
                        </pre>
                      )
                    ) : null}
                  </div>
                </Card>
              ) : null}

              {seedDatasets.length > 0 ? (
                <Card title={pt('ies.eco.detail_seed_datasets')}>
                  <Table>
                    <THead>
                      <TR>
                        <TH>Path</TH>
                        <TH>{pt('ies.eco.detail_col_type')}</TH>
                        <TH>Resolution</TH>
                        <TH>Rows / Columns</TH>
                        <TH className="ies-th-right">{pt('ies.eco.col_actions')}</TH>
                      </TR>
                    </THead>
                    <TBody>
                      {seedDatasets.map((ds) => (
                        <TR key={ds.path}>
                          <TD className="ies-mono">{ds.path}</TD>
                          <TD className="ies-mono">{ds.kind ?? '—'}</TD>
                          <TD className="ies-mono">{ds.resolution ?? '—'}</TD>
                          <TD className="ies-mono">
                            {ds.point_count ?? '—'}
                            {ds.columns?.length ? ` · [${ds.columns.map((c) => `${c.name}${c.unit ? `(${c.unit})` : ''}`).join(', ')}]` : ''}
                            {ds.unit ? ` · ${ds.unit}` : ''}
                          </TD>
                          <TD align="right">
                            {localArt ? (
                              <Button
                                size="sm"
                                variant="secondary"
                                onClick={async () => {
                                  const blob = await downloadDeviceSeedData(localArt.id, ds.path)
                                  const fname = ds.path.split('/').pop() || 'seed.csv'
                                  downloadBlob(blob, fname)
                                }}
                              >
                                {pt('ies.eco.detail_download_seed')}
                              </Button>
                            ) : '—'}
                          </TD>
                        </TR>
                      ))}
                    </TBody>
                  </Table>
                </Card>
              ) : null}
            </>
          ) : (
            <>
              <Card title={pt('ies.eco.detail_specs_contracts')}>
                <div className="ies-stack">
                  <div>
                    <strong>{pt('ies.eco.detail_consumes')}：</strong>
                    <span className="ies-mono">{(entry?.consumes ?? (specs.consumes as string[] | undefined) ?? []).join(', ') || '—'}</span>
                  </div>
                  <div>
                    <strong>{pt('ies.eco.detail_produces')}：</strong>
                    <span className="ies-mono">{(entry?.produces ?? (specs.produces as string[] | undefined) ?? []).join(', ') || '—'}</span>
                  </div>
                  {Array.isArray(specs.capabilities) && specs.capabilities.length > 0 ? (
                    <div>
                      <strong>{pt('ies.eco.detail_capabilities')}：</strong>
                      <span className="ies-mono">{(specs.capabilities as string[]).join(', ')}</span>
                    </div>
                  ) : null}
                </div>
              </Card>

              {pluginIndicators.length > 0 ? (
                <Card title={pt('ies.eco.detail_specs_indicators')}>
                  <div data-testid="artifact-detail-indicators">
                    <Table>
                      <THead>
                        <TR>
                          <TH>ID</TH>
                          <TH>{pt('ies.eco.detail_col_name')}</TH>
                          <TH>{pt('ies.eco.detail_col_unit')}</TH>
                          <TH>{pt('ies.eco.detail_col_desc')}</TH>
                        </TR>
                      </THead>
                      <TBody>
                        {pluginIndicators.map((ind) => (
                          <TR key={ind.id}>
                            <TD className="ies-mono">{ind.id}</TD>
                            <TD>{resolveLocalizedText(ind.label, locale, ind.id)}</TD>
                            <TD className="ies-mono">{ind.unit || '—'}</TD>
                            <TD>{ind.description ? resolveLocalizedText(ind.description, locale, '—') : '—'}</TD>
                          </TR>
                        ))}
                      </TBody>
                    </Table>
                  </div>
                </Card>
              ) : null}

              {pluginFactorPresets.length > 0 ? (
                <Card title={pt('ies.eco.detail_specs_factor_presets')}>
                  <div data-testid="artifact-detail-factor-presets">
                    <Table>
                      <THead>
                        <TR>
                          <TH>ID</TH>
                          <TH>{pt('ies.eco.detail_col_name')}</TH>
                          <TH>{pt('ies.eco.detail_col_carrier')}</TH>
                          <TH>{pt('ies.eco.detail_col_value')}</TH>
                          <TH>{pt('ies.eco.detail_col_unit')}</TH>
                          <TH>{pt('ies.eco.detail_col_basis')}</TH>
                        </TR>
                      </THead>
                      <TBody>
                        {pluginFactorPresets.map((fp) => (
                          <TR key={fp.id}>
                            <TD className="ies-mono">{fp.id}</TD>
                            <TD>{resolveLocalizedText(fp.label, locale, fp.id)}</TD>
                            <TD className="ies-mono">{fp.carrier || '—'}</TD>
                            <TD className="ies-mono">{String(fp.value)}</TD>
                            <TD className="ies-mono">{fp.unit}</TD>
                            <TD>{fp.basis ? resolveLocalizedText(fp.basis, locale, '—') : '—'}</TD>
                          </TR>
                        ))}
                      </TBody>
                    </Table>
                  </div>
                </Card>
              ) : null}

              {pluginParamPresets.length > 0 ? (
                <Card title={pt('ies.eco.detail_specs_param_presets')}>
                  <div className="ies-stack--sm" data-testid="artifact-detail-param-presets">
                    {pluginParamPresets.map((pp) => (
                      <div key={pp.id} className="ies-item-divider">
                        <div className="ies-flex ies-flex--wrap" style={{ gap: '8px' }}>
                          <strong>{resolveLocalizedText(pp.label, locale, pp.id)}</strong>
                          <code className="ies-mono">{pp.id}</code>
                        </div>
                        {pp.description ? (
                          <p className="ies-text-note" style={{ margin: '4px 0 0' }}>
                            {resolveLocalizedText(pp.description, locale)}
                          </p>
                        ) : null}
                        <pre className="ies-mono" style={{ fontSize: 'var(--ies-fs-xs)', margin: '6px 0 0', whiteSpace: 'pre-wrap' }}>
                          {JSON.stringify(pp.values, null, 2)}
                        </pre>
                      </div>
                    ))}
                  </div>
                </Card>
              ) : null}

              {pluginParamEntries.length > 0 ? (
                <Card title={pt('ies.eco.detail_specs_params')}>
                  <Table>
                    <THead>
                      <TR>
                        <TH>{pt('ies.eco.detail_col_name')}</TH>
                        <TH>{pt('ies.eco.detail_col_type')}</TH>
                        <TH>{pt('ies.eco.detail_col_binding')}</TH>
                        <TH>{pt('ies.eco.detail_col_default')}</TH>
                        <TH>{pt('ies.eco.detail_col_desc')}</TH>
                      </TR>
                    </THead>
                    <TBody>
                      {pluginParamEntries.map(([key, schema]) => (
                        <TR key={key}>
                          <TD className="ies-mono">{key}</TD>
                          <TD className="ies-mono">{String(schema.type ?? (Array.isArray(schema.oneOf) ? 'oneOf' : '—'))}</TD>
                          <TD className="ies-mono">{summarizeParamBinding(schema)}</TD>
                          <TD className="ies-mono">
                            {schema.default !== undefined ? JSON.stringify(schema.default) : '—'}
                          </TD>
                          <TD>
                            {localizedSemanticsText(schema, locale, 'description')
                              || localizedSemanticsText(schema, locale, 'label')
                              || (typeof schema.description === 'string' ? schema.description : '—')}
                          </TD>
                        </TR>
                      ))}
                    </TBody>
                  </Table>
                </Card>
              ) : null}

              {pluginResources && pluginResources.default ? (
                <Card title={pt('ies.eco.detail_specs_resources')}>
                  <Table>
                    <THead>
                      <TR>
                        <TH>CPU</TH>
                        <TH>Memory (MB)</TH>
                        <TH>Timeout (s)</TH>
                        <TH>Process Limit</TH>
                      </TR>
                    </THead>
                    <TBody>
                      <TR>
                        <TD className="ies-mono">
                          {String(pluginResources.default.cpu ?? '—')} / {String(pluginResources.maximum?.cpu ?? '—')}
                        </TD>
                        <TD className="ies-mono">
                          {String(pluginResources.default.memory_mb ?? '—')} / {String(pluginResources.maximum?.memory_mb ?? '—')}
                        </TD>
                        <TD className="ies-mono">
                          {String(pluginResources.default.timeout_seconds ?? '—')} / {String(pluginResources.maximum?.timeout_seconds ?? '—')}
                        </TD>
                        <TD className="ies-mono">
                          {String(pluginResources.default.process_limit ?? '—')} / {String(pluginResources.maximum?.process_limit ?? '—')}
                        </TD>
                      </TR>
                    </TBody>
                  </Table>
                </Card>
              ) : null}
            </>
          )}
        </div>
      ) : null}

      <Dialog
        open={lightboxMedia !== null}
        onClose={() => setLightboxMedia(null)}
        title={lightboxMedia?.caption ?? title}
        size="lg"
      >
        {lightboxMedia ? (
          <div className="ies-eco-media-frame ies-eco-media-frame--lightbox">
            <img src={lightboxMedia.src} alt={lightboxMedia.caption} className="ies-eco-media-img--lightbox" />
          </div>
        ) : null}
      </Dialog>
    </div>
  )
}
