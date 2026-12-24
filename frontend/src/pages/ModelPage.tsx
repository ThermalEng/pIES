/**
 * 建模画布页面（/projects/:id/model，1.9.0 自包含设备原型与 Copy-on-Drop）。
 *
 * - 左侧分层选框（pinned 置顶 + in_palette 按六大物理分类展示），并提供
 *   「+ 从设备库挑选更多…」抽屉（筛选 category/tier/carrier/tag/search + pinned/in_palette 偏好切换）。
 * - Copy-on-Drop（model.clone_prototype）将原型无损深拷贝进项目草稿为自包含节点；
 *   内置示例分辨率与项目不一致时展示可关闭 unbound_notices 提示条。
 * - 画布端口完全由节点自身 interfaces 派生，脱离原型库外键依赖。
 * - 右侧三选项卡检查器：物理参数 & 多列共享数据绑定（含复制节点、另存为我的原型）、
 *   经济参数（DeviceEconomicsEditor）、高级：端口与方程（默认只读锁定，显式解锁编辑）。
 */

import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import type { DragEvent as ReactDragEvent, MouseEvent as ReactMouseEvent } from 'react'
import { Link } from 'react-router-dom'
import {
  Background,
  BackgroundVariant,
  BaseEdge,
  Controls,
  EdgeLabelRenderer,
  getSmoothStepPath,
  MarkerType,
  ReactFlow,
  ReactFlowProvider,
  useReactFlow,
} from '@xyflow/react'
import type {
  Edge as RFEdge,
  EdgeProps as RFEdgeProps,
  Connection as RFConnection,
  Node as RFNode,
} from '@xyflow/react'
import '@xyflow/react/dist/style.css'

import {
  clonePrototype,
  duplicateDevice,
  getModel,
  removeConnection,
  removeDevice,
  renameDevice,
  saveDeviceToLibrary,
  upsertConnection,
  upsertDevice,
  validateModel,
} from '../features/modeling'
import type { UnboundSeedNoticeDto } from '../features/modeling'
import {
  DeviceEconomicsEditor,
  inferPriceSeriesMode,
} from '../features/modeling/components/DeviceEconomicsEditor'
import type { PriceSeriesOption } from '../features/modeling/components/DeviceEconomicsEditor'
import {
  buildManualLocalizedEconomics,
  computeFxPreviewRows,
  computeFxPreviewRowsFromEconomics,
  evaluatePrototypeQuoteLocalization,
  extractManualQuoteFields,
  isValidNonNegativeDecimal,
  isValidPositiveDecimalRate,
  isValidSignedDecimal,
} from '../features/modeling/quoteLocalization'
import type { ManualQuoteField, QuoteLocalizationDecision } from '../features/modeling/quoteLocalization'
import { getEcosystemArtifactDetail, listEcosystemArtifacts, setArtifactPreferences } from '../features/customization'
import type { LocalArtifactDto } from '../features/customization'
import {
  getEffectiveFinance,
  parseDefaultTaxCategories,
  parseTaxCategoryOptions,
} from '../features/finance'
import type { DefaultTaxCategories, TaxCategoryOption } from '../features/finance'
import { importProjectSeedDataset, listDatasets, listVersions } from '../features/datasets'
import { PlatformSemanticsAlert, domainSemantics, usePlatformSemantics } from '../features/semantics'
import type {
  DeviceCategory,
  DeviceEconomics,
  DeviceEquationsSpec,
  DeviceInterfaceSpec,
  DevicePropertySpec,
  DeviceTier,
  Diagnostic,
} from '../types'
import { useI18n, translateDiagnostic, errorMessage } from '../i18n'
import { EngineeringHelp, engineeringText } from '../components/EngineeringHelp'
import { parseYamlOrJsonObject, serializeYamlDoc } from '../shared/yamlDoc'
import {
  Alert,
  Badge,
  Button,
  Checkbox,
  Dialog,
  FormField,
  Icon,
  IconButton,
  Input,
  Select,
  SeverityBadge,
  Spinner,
  Tabs,
  Textarea,
} from '../components/ui'
import { useWorkbench } from './workbench'
import { DeviceNode } from './model/DeviceNode'
import type { DeviceNodeData } from './model/DeviceNode'
import {
  carrierLabelKey,
  checkConnection,
  connectionFromDraft,
  derivePorts,
  DEVICE_CATEGORIES,
  deviceFromDraft,
  loadLayout,
  localId,
  parseHandle,
  saveLayout,
} from './model/canvasModel'
import type { LocalConnection, LocalDevice, PortDef } from './model/canvasModel'
import { lt } from './model/text'
import './model/model.css'

type SaveState = 'idle' | 'dirty' | 'saving' | 'saved' | 'error'

type DevicePatchObject = Partial<
  Pick<
    LocalDevice,
    'name' | 'kind' | 'properties' | 'interfaces' | 'equations' | 'predefinedInterfaces' | 'economics'
  >
>
type DevicePatchInput = DevicePatchObject | ((current: LocalDevice) => DevicePatchObject)

interface IssueItem {
  id: string
  severity: 'error' | 'warning'
  message: string
  deviceId?: string
}

const CARRIER_COLOR: Record<string, string> = {
  electricity: 'var(--ies-carrier-electricity)',
  heat: 'var(--ies-carrier-heat)',
  cool: 'var(--ies-carrier-cool)',
  gas: 'var(--ies-carrier-gas)',
}

const CARRIER_OFFSET: Record<string, number> = {
  electricity: 24,
  heat: 52,
  cool: 36,
  gas: 18,
}

function protoName(item: LocalArtifactDto, locale: 'zh' | 'en'): string {
  const names = item.metadata?.names
  if (names) {
    const val = locale === 'zh' ? names['zh-CN'] ?? names['en-US'] : names['en-US'] ?? names['zh-CN']
    if (typeof val === 'string' && val.trim()) return val.trim()
  }
  return item.stable_id
}

function protoCategory(item: LocalArtifactDto): DeviceCategory {
  const raw = item.metadata?.device_summary?.category ?? item.metadata?.category
  if (typeof raw === 'string' && (DEVICE_CATEGORIES as readonly string[]).includes(raw)) {
    return raw as DeviceCategory
  }
  return 'conversion'
}

function protoTier(item: LocalArtifactDto): DeviceTier {
  const raw = item.metadata?.device_summary?.tier ?? item.metadata?.tier
  return raw === 'generic' ? 'generic' : 'specialized'
}

function protoCarriers(item: LocalArtifactDto): string[] {
  const fromSummary = item.metadata?.device_summary?.carriers
  if (Array.isArray(fromSummary)) return fromSummary.filter((c): c is string => typeof c === 'string')
  return []
}

function protoTags(item: LocalArtifactDto): string[] {
  const fromSummary = item.metadata?.device_summary?.tags
  if (Array.isArray(fromSummary)) return fromSummary.filter((t): t is string => typeof t === 'string')
  const fromMeta = item.metadata?.tags
  if (Array.isArray(fromMeta)) return fromMeta.filter((t): t is string => typeof t === 'string')
  return []
}

function sanitizeSlugCandidate(name: string): string {
  const cleaned = name.toLowerCase().replace(/[^a-z0-9_-]+/g, '_').replace(/^[^a-z]+/, '')
  return cleaned.slice(0, 48) || 'custom_device'
}

function CarrierEdge({
  id,
  sourceX,
  sourceY,
  targetX,
  targetY,
  sourcePosition,
  targetPosition,
  style,
  markerEnd,
  label,
  data,
}: RFEdgeProps) {
  const carrier = typeof data?.carrier === 'string' ? data.carrier : ''
  const highlighted = data?.highlighted === true
  const dimmed = data?.dimmed === true
  const offset = CARRIER_OFFSET[carrier] ?? 28
  const [edgePath, labelX, labelY] = getSmoothStepPath({
    sourceX,
    sourceY,
    sourcePosition,
    targetX,
    targetY,
    targetPosition,
    offset,
    borderRadius: 8,
  })
  const color = typeof data?.color === 'string' ? data.color : 'var(--ies-color-text-secondary)'
  const nudgeY = carrier === 'gas' ? -20 : 0
  const pillClass = highlighted
    ? 'mp-edge-pill mp-edge-pill--highlighted nodrag nopan'
    : dimmed
      ? 'mp-edge-pill mp-edge-pill--dimmed nodrag nopan'
      : 'mp-edge-pill nodrag nopan'
  return (
    <>
      {highlighted ? (
        <path
          d={edgePath}
          className="mp-edge-glow"
          stroke={color}
          fill="none"
          pointerEvents="none"
        />
      ) : null}
      <BaseEdge id={id} path={edgePath} style={style} markerEnd={markerEnd} />
      {highlighted ? (
        <path
          d={edgePath}
          className="mp-edge-flow"
          fill="none"
          pointerEvents="none"
        />
      ) : null}
      <rect x={labelX - 1} y={labelY - 1} width={2} height={2} fill="transparent" pointerEvents="none" />
      {label ? (
        <EdgeLabelRenderer>
          <div
            className={pillClass}
            data-edge-id={id}
            data-edge-state={highlighted ? 'highlighted' : dimmed ? 'dimmed' : 'default'}
            style={{
              color,
              transform: `translate(-50%, -50%) translate(${labelX}px, ${labelY + nudgeY}px)`,
            }}
          >
            {label}
          </div>
        </EdgeLabelRenderer>
      ) : null}
    </>
  )
}

const edgeTypes = { carrier: CarrierEdge }

export default function ModelPage() {
  const { projectId } = useWorkbench()
  return (
    <ReactFlowProvider>
      <ModelCanvas key={projectId} projectId={projectId} />
    </ReactFlowProvider>
  )
}

function ModelCanvas({ projectId }: { projectId: number }) {
  const { t, locale } = useI18n()
  const { project, setAutosave } = useWorkbench()
  const { screenToFlowPosition, fitView, getViewport, setViewport } = useReactFlow()
  const canvasWrapRef = useRef<HTMLDivElement | null>(null)

  // -- 1.9.0 设备原型目录（与草稿拓扑加载彻底解耦） --
  const [prototypes, setPrototypes] = useState<LocalArtifactDto[]>([])
  const [protoLoading, setProtoLoading] = useState(true)
  const [protoError, setProtoError] = useState(false)
  const [drawerOpen, setDrawerOpen] = useState(false)
  const [cloneRefreshSeq, setCloneRefreshSeq] = useState(0)

  // -- 草稿模型与财务状态 --
  const [devices, setDevices] = useState<LocalDevice[]>([])
  const [connections, setConnections] = useState<LocalConnection[]>([])
  const [effectiveFinanceRevision, setEffectiveFinanceRevision] = useState<number | null>(null)
  const [taxCategories, setTaxCategories] = useState<TaxCategoryOption[]>([])
  const [defaultTaxCategories, setDefaultTaxCategories] = useState<DefaultTaxCategories>({})
  const [effectivePriceBasis, setEffectivePriceBasis] = useState<string | null>(null)
  const [sessionExchangeRates, setSessionExchangeRates] = useState<Record<string, string>>({})
  const [pendingQuoteDrop, setPendingQuoteDrop] = useState<{
    proto: LocalArtifactDto
    position: { x: number; y: number }
    decision: QuoteLocalizationDecision
  } | null>(null)
  const [quoteFxRate, setQuoteFxRate] = useState('')
  const [quoteMode, setQuoteMode] = useState<'fx' | 'manual'>('fx')
  const [quoteSaveRate, setQuoteSaveRate] = useState(false)
  const [quoteConvertCsv, setQuoteConvertCsv] = useState(false)
  const [quoteSubmitting, setQuoteSubmitting] = useState(false)
  const [quoteError, setQuoteError] = useState<string | null>(null)
  const [manualBaseEcon, setManualBaseEcon] = useState<Record<string, unknown> | null>(null)
  const [manualContextReady, setManualContextReady] = useState(false)
  const [manualFields, setManualFields] = useState<ManualQuoteField[]>([])
  const [manualValues, setManualValues] = useState<Record<string, string>>({})
  const [manualLoading, setManualLoading] = useState(false)
  const [manualLoadError, setManualLoadError] = useState<string | null>(null)
  const [manualPriceOptions, setManualPriceOptions] = useState<PriceSeriesOption[]>([])
  const [manualSelectedPrices, setManualSelectedPrices] = useState<Record<string, string>>({})
  const [taxCategoriesState, setTaxCategoriesState] = useState<'idle' | 'loading' | 'ready' | 'error'>('idle')
  const [taxCategoriesError, setTaxCategoriesError] = useState<string | null>(null)
  const [taxCategoriesReload, setTaxCategoriesReload] = useState(0)
  const [loading, setLoading] = useState(true)
  const [loadError, setLoadError] = useState<string | null>(null)
  const [graphReady, setGraphReady] = useState(false)
  const graphReadyRef = useRef(false)
  const loadInflightRef = useRef(false)
  const cancelledRef = useRef(false)

  useEffect(() => {
    cancelledRef.current = false
    return () => {
      cancelledRef.current = true
    }
  }, [])

  const readBlocked = !graphReady || loading || loadError !== null

  const AUTO_FIT_OPTIONS = useMemo(() => ({ padding: 0.14, maxZoom: 1 }) as const, [])
  const initialFittedRef = useRef(false)
  const previousDeviceCount = useRef(0)
  useEffect(() => {
    initialFittedRef.current = false
  }, [projectId])
  useEffect(() => {
    const previous = previousDeviceCount.current
    const current = devices.length
    if (current > 0 && (!initialFittedRef.current || (previous > 0 && current > previous))) {
      initialFittedRef.current = true
      const raf = window.requestAnimationFrame(() => {
        void fitView({ ...AUTO_FIT_OPTIONS, duration: 0 })
      })
      previousDeviceCount.current = current
      return () => window.cancelAnimationFrame(raf)
    }
    previousDeviceCount.current = current
    return undefined
  }, [devices.length, fitView, AUTO_FIT_OPTIONS])

  const [selectedDeviceId, setSelectedDeviceId] = useState<string | null>(null)
  const [selectedConnId, setSelectedConnId] = useState<string | null>(null)
  const prevSelectedDeviceIdRef = useRef<string | null>(null)

  useEffect(() => {
    const prevSelected = prevSelectedDeviceIdRef.current
    prevSelectedDeviceIdRef.current = selectedDeviceId
    if (!selectedDeviceId) return undefined
    const sidebarJustOpened = prevSelected === null
    const raf = window.requestAnimationFrame(() => {
      const wrap = canvasWrapRef.current
      if (!wrap) return
      const allNodeEls = Array.from(wrap.querySelectorAll<HTMLElement>('.react-flow__node'))
      const nodeEl = allNodeEls.find((el) => el.getAttribute('data-id') === selectedDeviceId)
      if (!nodeEl) return
      const wrapRect = wrap.getBoundingClientRect()
      const nodeRect = nodeEl.getBoundingClientRect()
      const sideEl = wrap.parentElement?.querySelector<HTMLElement>('.mp-side-stack') ?? null
      const sideRect = sideEl ? sideEl.getBoundingClientRect() : null
      const visibleRight =
        sideRect && sideRect.width > 0 && sideRect.left < wrapRect.right
          ? sideRect.left
          : wrapRect.right
      const pad = 16
      const selectedOutOfBounds =
        nodeRect.right > visibleRight - pad || nodeRect.left < wrapRect.left + pad

      let allLeft = Infinity
      let allRight = -Infinity
      let allTop = Infinity
      let allBottom = -Infinity
      for (const el of allNodeEls) {
        const r = el.getBoundingClientRect()
        if (r.width <= 0 || r.height <= 0) continue
        if (r.left < allLeft) allLeft = r.left
        if (r.right > allRight) allRight = r.right
        if (r.top < allTop) allTop = r.top
        if (r.bottom > allBottom) allBottom = r.bottom
      }
      const hasBounds = Number.isFinite(allLeft) && allRight > allLeft && allBottom > allTop
      const anyNodeClipped =
        hasBounds && (allLeft < wrapRect.left + 8 || allRight > visibleRight - 8)

      if (!selectedOutOfBounds && !(sidebarJustOpened && anyNodeClipped)) return

      const vp = getViewport()
      let dx = 0
      if (nodeRect.right > visibleRight - pad) {
        dx = -(nodeRect.right - (visibleRight - pad))
      } else if (nodeRect.left < wrapRect.left + pad) {
        dx = wrapRect.left + pad - nodeRect.left
      }

      // 优先平移保持原缩放；若平移会把左侧节点挤出画布遮挡在选框后，则按可见画布区域整体适配缩放。
      const purePanKeepsAllVisible =
        hasBounds &&
        Math.abs(dx) > 4 &&
        allLeft + dx >= wrapRect.left + 8 &&
        allRight + dx <= visibleRight - 8

      if (purePanKeepsAllVisible) {
        void setViewport({ x: vp.x + dx, y: vp.y, zoom: vp.zoom }, { duration: 150 })
        return
      }

      if (hasBounds) {
        const visW = visibleRight - wrapRect.left
        const visH = wrapRect.height
        const availW = Math.max(120, visW - pad * 2)
        const availH = Math.max(120, visH - pad * 2)
        const graphFlowW = (allRight - allLeft) / vp.zoom
        const graphFlowH = (allBottom - allTop) / vp.zoom
        const fitZoom = Math.min(vp.zoom, availW / graphFlowW, availH / graphFlowH)
        if (fitZoom >= 0.25 && (fitZoom < vp.zoom - 0.01 || anyNodeClipped)) {
          const minFlowX = (allLeft - wrapRect.left - vp.x) / vp.zoom
          const minFlowY = (allTop - wrapRect.top - vp.y) / vp.zoom
          const nextX = (visW - graphFlowW * fitZoom) / 2 - minFlowX * fitZoom
          const nextY = (visH - graphFlowH * fitZoom) / 2 - minFlowY * fitZoom
          void setViewport({ x: nextX, y: nextY, zoom: fitZoom }, { duration: 150 })
          return
        }
      }

      if (Math.abs(dx) > 4) {
        void setViewport({ x: vp.x + dx, y: vp.y, zoom: vp.zoom }, { duration: 150 })
      }
    })
    return () => window.cancelAnimationFrame(raf)
  }, [selectedDeviceId, getViewport, setViewport])

  const [saveState, setSaveState] = useState<SaveState>('idle')
  const [lastError, setLastError] = useState<string | null>(null)
  const devicesRef = useRef(devices)
  devicesRef.current = devices
  const devicePatchQueue = useRef<Promise<LocalDevice | undefined>>(Promise.resolve(undefined))

  const [issues, setIssues] = useState<IssueItem[]>([])
  const [unboundNotices, setUnboundNotices] = useState<UnboundSeedNoticeDto[]>([])
  const [validateResult, setValidateResult] = useState<Diagnostic[] | null>(null)
  const [validating, setValidating] = useState(false)
  const validatingRef = useRef(false)
  const [validateError, setValidateError] = useState<string | null>(null)
  const [flash, setFlash] = useState<string | null>(null)
  const [saveLibDevice, setSaveLibDevice] = useState<LocalDevice | null>(null)

  const showFlash = useCallback((msg: string) => {
    setFlash(msg)
    window.setTimeout(() => setFlash(null), 2400)
  }, [])

  const loadPrototypes = useCallback(async () => {
    setProtoLoading(true)
    setProtoError(false)
    try {
      const items = await listEcosystemArtifacts({ kind: 'device_model' })
      if (!cancelledRef.current) {
        setPrototypes(items.filter((a) => a.installed && a.enabled && a.approval_status === 'approved'))
      }
    } catch {
      if (!cancelledRef.current) setProtoError(true)
    } finally {
      if (!cancelledRef.current) setProtoLoading(false)
    }
  }, [])

  useEffect(() => {
    void loadPrototypes()
  }, [loadPrototypes])

  const reloadGraph = useCallback(async () => {
    if (loadInflightRef.current) return
    loadInflightRef.current = true
    setLoading(true)
    if (!graphReadyRef.current) setLoadError(null)
    try {
      const { model, effectiveFinanceRevision: effFinanceRev } = await getModel(projectId)
      if (cancelledRef.current) return
      setEffectiveFinanceRevision(effFinanceRev)
      setTaxCategoriesReload((n) => n + 1)
      const layout = loadLayout(projectId)
      const deviceList = model.devices.map((d, i) =>
        deviceFromDraft(d, layout[d.name] ?? { x: 80 + (i % 4) * 260, y: 80 + Math.floor(i / 4) * 180 }),
      )
      const deviceByName = new Map(deviceList.map((d) => [d.name, d]))
      const connectionList = model.connections
        .map((c) => connectionFromDraft(c, deviceByName))
        .filter((c): c is LocalConnection => c !== null)
      setDevices(deviceList)
      setConnections(connectionList)
      setLoadError(null)
      setGraphReady(true)
      graphReadyRef.current = true
      setSelectedDeviceId((cur) => (cur && deviceByName.has(cur) ? cur : null))
      setSelectedConnId(null)
      setValidateResult(null)
      setSaveState('saved')
      setAutosave('saved')
    } catch (err) {
      setLoadError(errorMessage(err))
    } finally {
      setLoading(false)
      loadInflightRef.current = false
    }
  }, [projectId, setAutosave])

  useEffect(() => {
    void reloadGraph()
  }, [reloadGraph])

  useEffect(() => {
    if (effectiveFinanceRevision === null) {
      setTaxCategories([])
      setDefaultTaxCategories({})
      setEffectivePriceBasis(null)
      setTaxCategoriesState('idle')
      setTaxCategoriesError(null)
      return
    }
    let cancelled = false
    setTaxCategoriesState('loading')
    setTaxCategoriesError(null)
    void (async () => {
      try {
        const eff = await getEffectiveFinance(projectId)
        if (cancelled) return
        const effConfig = (eff.effective_finance_config ?? null) as Record<string, unknown> | null
        setTaxCategories(parseTaxCategoryOptions(effConfig))
        setDefaultTaxCategories(parseDefaultTaxCategories(effConfig))
        setEffectivePriceBasis(typeof effConfig?.price_basis === 'string' ? effConfig.price_basis : null)
        setTaxCategoriesState('ready')
      } catch (err) {
        if (!cancelled) {
          setTaxCategoriesState('error')
          setTaxCategoriesError(errorMessage(err))
        }
      }
    })()
    return () => {
      cancelled = true
    }
  }, [projectId, effectiveFinanceRevision, taxCategoriesReload])

  const uniqueDeviceName = useCallback(
    (base: string, exceptId: string | null = null): string => {
      const taken = new Set(devicesRef.current.filter((d) => d.id !== exceptId).map((d) => d.name))
      if (!taken.has(base)) return base
      let i = 2
      while (taken.has(`${base} ${i}`)) i += 1
      return `${base} ${i}`
    },
    [],
  )

  const handleTogglePreference = useCallback(
    async (artifact: LocalArtifactDto, patch: { in_palette?: boolean; pinned?: boolean }) => {
      try {
        const updated = await setArtifactPreferences(artifact.id, patch)
        setPrototypes((prev) => prev.map((a) => (a.id === updated.id ? updated : a)))
      } catch (err) {
        setLastError(errorMessage(err))
      }
    },
    [],
  )

  const mergedExchangeRates = useMemo(
    () => ({ ...(project?.exchange_rates ?? {}), ...sessionExchangeRates }),
    [project?.exchange_rates, sessionExchangeRates],
  )

  const loadManualQuoteContext = useCallback(
    async (proto: LocalArtifactDto, decision: QuoteLocalizationDecision) => {
      setManualLoading(true)
      setManualLoadError(null)
      try {
        const [detail, datasets] = await Promise.all([
          getEcosystemArtifactDetail(proto.id),
          listDatasets({ project_id: projectId }),
        ])
        const specs = (detail.specs ?? {}) as Record<string, unknown>
        const rawEcon =
          specs.economics && typeof specs.economics === 'object'
            ? (specs.economics as Record<string, unknown>)
            : null
        const fields = extractManualQuoteFields(
          rawEcon,
          decision.quoteCurrency,
          decision.projectCurrency,
        )
        const initialVals: Record<string, string> = {}
        for (const f of fields) {
          const origNum = f.original.split(' ', 1)[0] ?? ''
          initialVals[f.path.join('.')] = decision.currencyMismatch ? '' : origNum
        }
        const projectRes = project?.project_baseline?.resolution ?? null
        const priceOpts: PriceSeriesOption[] = []
        const seenOids = new Set<string>()
        for (const ds of datasets.items) {
          const vers = await listVersions(projectId, ds.id)
          for (const ver of vers) {
            if (projectRes && ver.resolution && ver.resolution !== projectRes) continue
            const qr = ver.quality_report as Record<string, unknown> | null
            const oid = typeof qr?.price_object_id === 'string' ? qr.price_object_id : null
            const unit = typeof qr?.unit === 'string' ? qr.unit : ''
            const count = typeof qr?.row_count === 'number' ? qr.row_count : 0
            if (!oid || seenOids.has(oid)) continue
            const unitHead = unit.split('/', 1)[0]?.trim()
            if (unitHead && unitHead !== decision.projectCurrency) continue
            seenOids.add(oid)
            priceOpts.push({
              oid,
              label: `${ds.name} v${ver.version_no} (${unit || decision.projectCurrency})`,
              resolution: ver.resolution ?? projectRes ?? '',
              point_count: count,
              unit,
              source_mode: typeof qr?.source_mode === 'string' ? qr.source_mode : null,
            })
          }
        }
        setManualBaseEcon(rawEcon)
        setManualContextReady(true)
        setManualFields(fields)
        setManualValues(initialVals)
        setManualPriceOptions(priceOpts)
        setManualSelectedPrices({})
      } catch (err) {
        setManualLoadError(errorMessage(err))
      } finally {
        setManualLoading(false)
      }
    },
    [project?.project_baseline?.resolution, projectId],
  )

  const clonePrototypeToCanvas = useCallback(
    async (
      proto: LocalArtifactDto,
      position: { x: number; y: number },
      quoteOpts?: {
        fxRate?: string
        saveExchangeRate?: boolean
        confirmQuote?: boolean
        convertPriceSeries?: boolean
        economics?: DeviceEconomics
        autoFxApplied?: boolean
      },
    ) => {
      if (!quoteOpts) {
        const decision = evaluatePrototypeQuoteLocalization(proto, {
          projectCurrency: project?.currency ?? 'CNY',
          projectRegion: project?.region ?? null,
          projectPriceBasis: effectivePriceBasis,
          projectExchangeRates: mergedExchangeRates,
        })
        if (
          decision.action === 'confirm_local_tariff'
          || decision.action === 'confirm_basis'
          || decision.action === 'confirm_fx'
        ) {
          setQuoteFxRate(decision.savedExchangeRate ?? '')
          setQuoteMode(decision.currencyMismatch ? 'fx' : 'fx')
          setQuoteSaveRate(false)
          setQuoteConvertCsv(false)
          setQuoteError(null)
          setManualBaseEcon(null)
          setManualContextReady(false)
          setManualFields([])
          setManualValues({})
          setManualLoadError(null)
          setManualSelectedPrices({})
          setPendingQuoteDrop({ proto, position, decision })
          void getEcosystemArtifactDetail(proto.id)
            .then((detail) => {
              const specs = (detail.specs ?? {}) as Record<string, unknown>
              const rawEcon =
                specs.economics && typeof specs.economics === 'object'
                  ? (specs.economics as Record<string, unknown>)
                  : null
              setManualBaseEcon((prev) => prev ?? rawEcon)
            })
            .catch(() => {
              // FX 预览仍可回退至 device_summary.economics_summary；切至手填模式时展示错误与重试
            })
          return
        }
        if (decision.action === 'auto_fx' && decision.savedExchangeRate) {
          await clonePrototypeToCanvas(proto, position, {
            fxRate: decision.savedExchangeRate,
            confirmQuote: true,
            convertPriceSeries: decision.hasPriceSeries,
            autoFxApplied: true,
          })
          return
        }
      }
      try {
        setSaveState('saving')
        const baseName = protoName(proto, locale)
        const name = uniqueDeviceName(baseName)
        const cloneRes = await clonePrototype(projectId, {
          artifactId: proto.id,
          name,
          position,
          fxRate: quoteOpts?.fxRate,
          saveExchangeRate: quoteOpts?.saveExchangeRate,
          confirmQuote: quoteOpts?.confirmQuote,
          convertPriceSeries: quoteOpts?.convertPriceSeries,
          economics: quoteOpts?.economics,
        })
        if (quoteOpts?.saveExchangeRate && quoteOpts.fxRate) {
          const qCur = proto.metadata?.device_summary?.economics_summary?.currency
          if (qCur) {
            setSessionExchangeRates((prev) => ({ ...prev, [qCur]: quoteOpts.fxRate! }))
          }
        }
        if (cloneRes.unboundNotices.length > 0) {
          setUnboundNotices(cloneRes.unboundNotices)
        }
        const view = await getModel(projectId)
        const saved = (view.model.devices ?? []).find((d) => d.name === name)
        if (!saved) throw new Error(lt('load.created_missing'))
        const localDev = deviceFromDraft(saved, position)
        const nextLayout = loadLayout(projectId)
        nextLayout[name] = position
        saveLayout(projectId, nextLayout)
        setDevices((prev) => [...prev, localDev])
        setSelectedDeviceId(localDev.id)
        setSelectedConnId(null)
        setCloneRefreshSeq((n) => n + 1)
        setSaveState('saved')
        setAutosave('saved')
        const hasAutoSeedPredef = Object.values(saved.predefined_interfaces ?? {}).some(
          (b) => b && typeof b === 'object' && 'dataset_version_id' in b,
        )
        const hasAutoSeedTariff = Object.values((saved.economics as { energy_tariffs?: Record<string, { pricing?: Record<string, unknown> }> } | undefined)?.energy_tariffs ?? {}).some(
          (tf) => tf?.pricing && ('ref' in tf.pricing || (tf.pricing.months && typeof tf.pricing.months === 'object')),
        )
        if (quoteOpts?.autoFxApplied && quoteOpts.fxRate) {
          const qCur = proto.metadata?.device_summary?.economics_summary?.currency ?? ''
          showFlash(
            locale === 'zh'
              ? `已按项目汇率 1 ${project?.currency ?? 'CNY'} = ${quoteOpts.fxRate} ${qCur} 自动换算并添加「${name}」`
              : `Auto-converted at 1 ${project?.currency ?? 'CNY'} = ${quoteOpts.fxRate} ${qCur} and added ${name}`,
          )
        } else if ((hasAutoSeedPredef || hasAutoSeedTariff) && cloneRes.unboundNotices.length === 0) {
          showFlash(
            locale === 'zh'
              ? `已添加「${name}」并自动导入原型示例数据`
              : `Added ${name} with prototype seed data`,
          )
        } else {
          showFlash(t('ies.modeling.device_added', { name }))
        }
      } catch (err) {
        setLastError(errorMessage(err))
        setSaveState('error')
        setAutosave('error')
      }
    },
    [effectivePriceBasis, locale, mergedExchangeRates, project?.currency, project?.region, projectId, setAutosave, showFlash, t, uniqueDeviceName],
  )

  const duplicateNode = useCallback(
    async (source: LocalDevice) => {
      try {
        setSaveState('saving')
        const newName = uniqueDeviceName(`${source.name}_copy`)
        const pos = { x: source.position.x + 240, y: source.position.y + 40 }
        await duplicateDevice(projectId, {
          sourceName: source.name,
          name: newName,
          position: pos,
        })
        const view = await getModel(projectId)
        const saved = (view.model.devices ?? []).find((d) => d.name === newName)
        if (!saved) throw new Error(lt('load.created_missing'))
        const nextDev = deviceFromDraft(saved, pos)
        const nextLayout = loadLayout(projectId)
        nextLayout[newName] = pos
        saveLayout(projectId, nextLayout)
        setDevices((prev) => [...prev, nextDev])
        setSelectedDeviceId(nextDev.id)
        setSelectedConnId(null)
        setSaveState('saved')
        setAutosave('saved')
        showFlash(lt('sidebar.duplicate_ok', { name: newName }))
      } catch (err) {
        setLastError(errorMessage(err))
        setSaveState('error')
        setAutosave('error')
      }
    },
    [projectId, setAutosave, showFlash, uniqueDeviceName],
  )

  const lastPatchErrorRef = useRef<string | null>(null)

  const patchDevice = useCallback(
    async (selectedId: string, patchInput: DevicePatchInput) => {
      const original = devicesRef.current.find((d) => d.id === selectedId)
      if (!original) return
      const execute = async () => {
        if (cancelledRef.current) return
        const current = devicesRef.current.find((d) => d.editorId === original.editorId)
        if (!current) return
        const patch = typeof patchInput === 'function' ? patchInput(current) : patchInput
        const hasEconomicsPatch = 'economics' in patch
        const deviceId = current.id
        const nextName = patch.name !== undefined ? patch.name.trim() : current.name
        if (!nextName) return
        const renamed = nextName !== current.name
        const finalName = renamed ? uniqueDeviceName(nextName, deviceId) : current.name
        const nextEconomics = hasEconomicsPatch ? patch.economics : current.economics
        const next: LocalDevice = {
          ...current,
          ...patch,
          id: finalName,
          name: finalName,
          kind: patch.kind ?? current.kind,
          properties: patch.properties ?? current.properties,
          interfaces: patch.interfaces ?? current.interfaces,
          equations: patch.equations ?? current.equations,
          predefinedInterfaces: patch.predefinedInterfaces ?? current.predefinedInterfaces,
          ...(nextEconomics !== undefined ? { economics: nextEconomics } : {}),
        }
        try {
          lastPatchErrorRef.current = null
          setSaveState('saving')
          if (renamed) {
            await renameDevice(projectId, current.name, finalName)
          }
          const upsertPayload: Parameters<typeof upsertDevice>[1] = { name: finalName }
          let hasUpsertFields = false
          if (patch.kind !== undefined) {
            upsertPayload.asset_origin = patch.kind
            hasUpsertFields = true
          }
          if (patch.properties !== undefined) {
            upsertPayload.properties = patch.properties
            hasUpsertFields = true
          }
          if (patch.interfaces !== undefined) {
            upsertPayload.interfaces = patch.interfaces
            hasUpsertFields = true
          }
          if (patch.equations !== undefined) {
            upsertPayload.equations = patch.equations
            hasUpsertFields = true
          }
          if (patch.predefinedInterfaces !== undefined) {
            upsertPayload.predefined_interfaces = patch.predefinedInterfaces
            hasUpsertFields = true
          }
          if (hasEconomicsPatch) {
            upsertPayload.economics = nextEconomics
            hasUpsertFields = true
          }
          if (hasUpsertFields || !renamed) {
            await upsertDevice(projectId, upsertPayload)
          }

          devicesRef.current = devicesRef.current.map((d) => (d.id === deviceId ? next : d))
          setDevices(devicesRef.current)
          if (renamed) {
            setConnections((prev) =>
              prev.map((c) =>
                c.fromDeviceId === deviceId || c.toDeviceId === deviceId
                  ? {
                      ...c,
                      fromDeviceId: c.fromDeviceId === deviceId ? finalName : c.fromDeviceId,
                      toDeviceId: c.toDeviceId === deviceId ? finalName : c.toDeviceId,
                    }
                  : c,
              ),
            )
            const layout = loadLayout(projectId)
            if (layout[deviceId] !== undefined) {
              layout[finalName] = layout[deviceId]
              delete layout[deviceId]
              saveLayout(projectId, layout)
            }
            setSelectedDeviceId((selected) => (selected === deviceId ? finalName : selected))
          }
          setSaveState('saved')
          setAutosave('saved')
          return next
        } catch (err) {
          const msg = errorMessage(err)
          lastPatchErrorRef.current = msg
          setLastError(msg)
          setSaveState('error')
          setAutosave('error')
        }
      }
      const pending = devicePatchQueue.current.then(execute)
      devicePatchQueue.current = pending
      return pending
    },
    [projectId, setAutosave, uniqueDeviceName],
  )

  const deleteDevice = useCallback(
    async (deviceId: string) => {
      const current = devices.find((d) => d.id === deviceId)
      if (!current) return
      try {
        setSaveState('saving')
        await removeDevice(projectId, current.name)
        setDevices((prev) => prev.filter((d) => d.id !== deviceId))
        setConnections((prev) => prev.filter((c) => c.fromDeviceId !== deviceId && c.toDeviceId !== deviceId))
        setSelectedDeviceId((cur) => (cur === deviceId ? null : cur))
        setSelectedConnId(null)
        setSaveState('saved')
        setAutosave('saved')
      } catch (err) {
        setLastError(errorMessage(err))
        setSaveState('error')
        setAutosave('error')
      }
    },
    [devices, projectId, setAutosave],
  )

  const connectionLabel = useCallback(
    (carrier: LocalConnection['carrier']): string => {
      const key = carrierLabelKey(carrier)
      if (key === null) return carrier
      return key.startsWith('port.') ? lt(key) : t(key)
    },
    [t],
  )

  const findNodePort = useCallback(
    (
      device: LocalDevice,
      wantDirection: 'in' | 'out',
      portName: string,
    ): { carrier: LocalConnection['carrier']; name: string } | null => {
      if (!portName) return null
      const hit = derivePorts(device).find(
        (p) => p.name === portName && p.direction === wantDirection,
      )
      return hit ? { carrier: hit.carrier, name: hit.name } : null
    },
    [],
  )

  const handleConnect = useCallback(
    async (conn: RFConnection) => {
      if (!conn.source || !conn.target || !conn.sourceHandle || !conn.targetHandle) return
      const fromDevice = devices.find((d) => d.id === conn.source)
      const toDevice = devices.find((d) => d.id === conn.target)
      if (!fromDevice || !toDevice) return
      const fromPort = parseHandle(conn.sourceHandle)
      const toPort = parseHandle(conn.targetHandle)
      if (!fromPort || !toPort) return
      const result = checkConnection(fromDevice, fromPort, toDevice, toPort, connections)
      if (!result.ok) {
        const message = incompatMessage(result.reason, fromDevice, fromPort, toDevice, toPort, connectionLabel)
        const item: IssueItem = {
          id: localId(),
          severity: 'error',
          message,
          deviceId: result.reason === 'type' || result.reason === 'direction' ? fromDevice.id : toDevice.id,
        }
        setIssues((prev) => [...prev.slice(-3), item])
        return
      }
      const fromReg = findNodePort(fromDevice, 'out', fromPort.name)
      const toReg = findNodePort(toDevice, 'in', toPort.name)
      if (!fromReg || !toReg) {
        setIssues((prev) => [
          ...prev.slice(-3),
          { id: localId(), severity: 'error', message: lt('conn.port_missing'), deviceId: fromDevice.id },
        ])
        return
      }
      try {
        setSaveState('saving')
        const { name } = await upsertConnection(projectId, {
          from_device: fromDevice.name,
          from_port: fromReg.name,
          to_device: toDevice.name,
          to_port: toReg.name,
        })
        const newConn: LocalConnection = {
          id: name,
          fromDeviceId: fromDevice.id,
          fromHandle: conn.sourceHandle,
          toDeviceId: toDevice.id,
          toHandle: conn.targetHandle,
          carrier: fromPort.carrier,
        }
        setConnections((prev) => [...prev, newConn])
        setSelectedConnId(newConn.id)
        setSelectedDeviceId(null)
        setIssues((prev) => prev.filter((i) => i.deviceId !== fromDevice.id && i.deviceId !== toDevice.id))
        setSaveState('saved')
        setAutosave('saved')
      } catch (err) {
        setIssues((prev) => [
          ...prev.slice(-3),
          { id: localId(), severity: 'error', message: errorMessage(err), deviceId: fromDevice.id },
        ])
        setSaveState('error')
        setAutosave('error')
      }
    },
    [devices, connections, projectId, connectionLabel, findNodePort, setAutosave],
  )

  const disconnectConn = useCallback(
    async (connId: string) => {
      try {
        setSaveState('saving')
        await removeConnection(projectId, connId)
        setConnections((prev) => prev.filter((c) => c.id !== connId))
        setSelectedConnId((cur) => (cur === connId ? null : cur))
        setSaveState('saved')
        setAutosave('saved')
      } catch (err) {
        setLastError(errorMessage(err))
        setSaveState('error')
        setAutosave('error')
      }
    },
    [projectId, setAutosave],
  )

  const handleNodeDragStop = useCallback(
    (_: MouseEvent | TouchEvent, node: RFNode) => {
      const device = devices.find((d) => d.id === node.id)
      if (!device) return
      setDevices((prev) => prev.map((d) => (d.id === node.id ? { ...d, position: node.position } : d)))
      const next = loadLayout(projectId)
      next[device.name] = node.position
      saveLayout(projectId, next)
    },
    [devices, projectId],
  )

  const locateDevice = useCallback(
    (deviceId: string) => {
      setSelectedDeviceId(deviceId)
      setSelectedConnId(null)
      void fitView({ nodes: [{ id: deviceId }], padding: 0.4, duration: 300 })
    },
    [fitView],
  )

  const dismissIssue = useCallback((id: string) => {
    setIssues((prev) => prev.filter((i) => i.id !== id))
  }, [])

  const runValidate = useCallback(async (event?: ReactMouseEvent<HTMLButtonElement>) => {
    if (validatingRef.current) return
    if (event && event.detail > 1) return
    validatingRef.current = true
    setValidating(true)
    setValidateError(null)
    try {
      const result = await validateModel(projectId)
      setValidateResult(result.diagnostics)
    } catch (err) {
      setValidateError(errorMessage(err))
      setValidateResult([])
    } finally {
      validatingRef.current = false
      setValidating(false)
    }
  }, [projectId])

  const locateDiagnostic = useCallback(
    (diag: Diagnostic) => {
      const loc = diag.location
      if (!loc || loc.object_id === null) return
      if (loc.object_type === 'connection') {
        const conn = connections.find((c) => c.id === loc.object_id)
        if (conn) {
          setSelectedConnId(conn.id)
          setSelectedDeviceId(null)
          void fitView({
            nodes: [conn.fromDeviceId, conn.toDeviceId].map((id) => ({ id })),
            padding: 0.4,
            duration: 300,
          })
        }
        return
      }
      if (loc.object_type === 'device') {
        const dev = devices.find((d) => d.name === loc.object_id || d.id === loc.object_id)
        if (dev) locateDevice(dev.id)
      }
    },
    [connections, devices, fitView, locateDevice],
  )

  const handleDragOver = useCallback((event: ReactDragEvent) => {
    event.preventDefault()
    event.dataTransfer.dropEffect = 'copy'
  }, [])

  const handleDrop = useCallback(
    (event: ReactDragEvent) => {
      event.preventDefault()
      if (readBlocked) return
      const rawId = event.dataTransfer.getData('application/ies-device-prototype-id')
      if (!rawId) return
      const artifactId = Number(rawId)
      const proto = prototypes.find((p) => p.id === artifactId || p.stable_id === rawId)
      if (!proto) return
      void clonePrototypeToCanvas(proto, screenToFlowPosition({ x: event.clientX, y: event.clientY }))
    },
    [clonePrototypeToCanvas, prototypes, readBlocked, screenToFlowPosition],
  )

  const clearSelection = useCallback(() => {
    setSelectedDeviceId(null)
    setSelectedConnId(null)
  }, [])

  const nodeTypes = useMemo(() => ({ device: DeviceNode }), [])

  const nodes: RFNode<DeviceNodeData, 'device'>[] = useMemo(
    () =>
      devices.map((d) => ({
        id: d.id,
        type: 'device' as const,
        position: d.position,
        selected: d.id === selectedDeviceId,
        zIndex: d.id === selectedDeviceId ? 20 : 10,
        data: {
          device: d,
          locale,
          onSelect: (deviceId: string) => {
            setSelectedDeviceId(deviceId)
            setSelectedConnId(null)
          },
        },
      })),
    [devices, selectedDeviceId, locale],
  )

  const edges: RFEdge[] = useMemo(() => {
    const hasSelection = selectedDeviceId !== null || selectedConnId !== null
    return connections.map((c) => {
      const color = CARRIER_COLOR[c.carrier] ?? 'var(--ies-color-text-secondary)'
      const isSelected = c.id === selectedConnId
      const isConnected =
        selectedDeviceId !== null &&
        (c.fromDeviceId === selectedDeviceId || c.toDeviceId === selectedDeviceId)
      const highlighted = isSelected || isConnected
      const dimmed = hasSelection && !highlighted
      return {
        id: c.id,
        source: c.fromDeviceId,
        sourceHandle: c.fromHandle,
        target: c.toDeviceId,
        targetHandle: c.toHandle,
        label: connectionLabel(c.carrier),
        type: 'carrier',
        zIndex: highlighted ? 5 : 0,
        className: highlighted
          ? 'mp-edge mp-edge--highlighted'
          : dimmed
            ? 'mp-edge mp-edge--dimmed'
            : 'mp-edge',
        data: { color, carrier: c.carrier, highlighted, dimmed },
        markerEnd: highlighted
          ? { type: MarkerType.ArrowClosed, color, width: 9, height: 9 }
          : dimmed
            ? { type: MarkerType.ArrowClosed, color, width: 14, height: 14 }
            : { type: MarkerType.ArrowClosed, color },
        style: { stroke: color, strokeWidth: highlighted ? 3 : dimmed ? 1.5 : 1.8 },
        selected: isSelected,
      }
    })
  }, [connections, selectedDeviceId, selectedConnId, connectionLabel])

  const selectedDevice = selectedDeviceId ? devices.find((d) => d.id === selectedDeviceId) ?? null : null
  const selectedConnectedPorts = useMemo(() => {
    const set = new Set<string>()
    if (!selectedDeviceId) return set
    for (const c of connections) {
      if (c.fromDeviceId === selectedDeviceId) {
        const parsed = parseHandle(c.fromHandle)
        if (parsed) set.add(parsed.name)
      }
      if (c.toDeviceId === selectedDeviceId) {
        const parsed = parseHandle(c.toHandle)
        if (parsed) set.add(parsed.name)
      }
    }
    return set
  }, [connections, selectedDeviceId])
  const selectedConn = selectedConnId ? connections.find((c) => c.id === selectedConnId) ?? null : null
  const hasDevices = devices.length > 0

  return (
    <div className="mp-page">
      <div className="mp-topbar">
        <div className="mp-topbar__left">
          <h2 className="ies-page-title">{t('ies.modeling.title')}</h2>
          {saveState !== 'idle' ? <SaveStateChip state={saveState} /> : null}
        </div>
        <div className="mp-toolbar">
          <Button
            variant="secondary"
            size="sm"
            aria-label={lt('toolbar.fit')}
            title={lt('toolbar.fit')}
            onClick={() => void fitView({ padding: 0.2, duration: 300 })}
          >
            <Icon name="fit" size={14} />
          </Button>
          <Button
            variant="secondary"
            size="sm"
            onClick={() => void reloadGraph()}
            disabled={loading || saveState === 'saving'}
          >
            {t('ies.common.refresh')}
          </Button>
          <Button
            variant="primary"
            size="sm"
            icon={validating ? undefined : 'check'}
            loading={validating}
            onClick={(event) => void runValidate(event)}
            disabled={validating || readBlocked}
          >
            {t('ies.modeling.graph_validate')}
          </Button>
        </div>
      </div>

      {saveState === 'error' && lastError ? (
        <Alert variant="error" closable onClose={() => setLastError(null)}>
          {lastError}
        </Alert>
      ) : null}

      {unboundNotices.length > 0 ? (() => {
        const hasCurrency = unboundNotices.some((n) => n.reason === 'currency_mismatch')
        const hasResolution = unboundNotices.some((n) => n.reason !== 'currency_mismatch')
        const titleKey = hasCurrency && hasResolution
          ? 'clone.unbound_title_mixed'
          : hasCurrency
            ? 'clone.unbound_title_currency'
            : 'clone.unbound_title'
        return (
          <Alert variant="warning" closable onClose={() => setUnboundNotices([])}>
            <div>{lt(titleKey)}</div>
            <ul style={{ margin: '4px 0 0', paddingLeft: '18px' }}>
              {unboundNotices.map((n, idx) => (
                <li key={`${n.slot}-${idx}`}>
                  {n.reason === 'currency_mismatch'
                    ? lt('clone.unbound_item_currency', {
                      slot: n.slot,
                      quoteCur: n.quote_currency ?? '?',
                      projCur: n.project_currency ?? project?.currency ?? '?',
                    })
                    : lt('clone.unbound_item', {
                      slot: n.slot,
                      csvRes: n.csv_resolution ?? '?',
                      projRes: n.project_resolution ?? '?',
                    })}
                </li>
              ))}
            </ul>
          </Alert>
        )
      })() : null}

      {loadError && graphReady ? (
        <Alert variant="warning" title={lt('load.error', { reason: loadError })}>
          <Button variant="secondary" size="sm" onClick={() => void reloadGraph()} disabled={loading}>
            {t('ies.common.retry')}
          </Button>
        </Alert>
      ) : null}

      {!graphReady ? (
        <div className="mp-body">
          <div className="mp-load-state" role="status">
            {loadError ? (
              <Alert variant="error" title={lt('load.error', { reason: loadError })}>
                <Button variant="secondary" size="sm" onClick={() => void reloadGraph()}>
                  {t('ies.common.retry')}
                </Button>
              </Alert>
            ) : (
              <>
                <Spinner size="md" />
                <p>{lt('load.loading')}</p>
              </>
            )}
          </div>
        </div>
      ) : (
        <div className="mp-body">
          <Palette
            prototypes={prototypes}
            disabled={readBlocked}
            loading={protoLoading}
            error={protoError}
            onRetry={() => void loadPrototypes()}
            onOpenDrawer={() => setDrawerOpen(true)}
            onTogglePin={(item) => void handleTogglePreference(item, { pinned: !item.pinned })}
          />

          <div className="mp-canvas-wrap" ref={canvasWrapRef} onDragOver={handleDragOver} onDrop={handleDrop}>
            <div className={`mp-canvas ${hasDevices ? 'mp-canvas--has-devices' : ''}`}>
              <ReactFlow
                nodes={nodes}
                edges={edges}
                nodeTypes={nodeTypes}
                edgeTypes={edgeTypes}
                nodesDraggable={!readBlocked}
                nodesConnectable={!readBlocked}
                elementsSelectable={!readBlocked}
                onConnect={handleConnect}
                onNodeDragStop={handleNodeDragStop}
                onNodeClick={(_, node) => {
                  setSelectedDeviceId(node.id)
                  setSelectedConnId(null)
                }}
                onEdgeClick={(_, edge) => {
                  setSelectedConnId(edge.id)
                  setSelectedDeviceId(null)
                }}
                onPaneClick={clearSelection}
                fitView={hasDevices}
                fitViewOptions={AUTO_FIT_OPTIONS}
                minZoom={0.2}
                maxZoom={2.5}
                deleteKeyCode={null}
                proOptions={{ hideAttribution: true }}
                defaultEdgeOptions={{ type: 'smoothstep' }}
              >
                <Background variant={BackgroundVariant.Dots} gap={18} size={1} />
                <Controls showInteractive={false} showFitView={false} />
              </ReactFlow>
            </div>
            {!hasDevices && !loading ? <div className="mp-canvas-empty">{lt('canvas.placeholder')}</div> : null}
            {issues.length > 0 ? (
              <div className="mp-issues" role="status" aria-live="polite">
                {issues.map((item) => (
                  <div key={item.id} className={`mp-issues__item mp-issues__item--${item.severity}`}>
                    <Icon name={item.severity === 'error' ? 'warning' : 'info'} size={14} />
                    <span>{item.message}</span>
                    {item.deviceId ? (
                      <Button variant="ghost" size="sm" className="mp-issues__locate" onClick={() => locateDevice(item.deviceId!)}>
                        {lt('diag.locate')}
                      </Button>
                    ) : null}
                    <IconButton aria-label={lt('diag.close')} size="sm" onClick={() => dismissIssue(item.id)}>
                      <Icon name="cross" size={12} />
                    </IconButton>
                  </div>
                ))}
              </div>
            ) : null}
          </div>

          <div className="mp-side-stack">
            {selectedConn && !readBlocked ? (
              <ConnectionPanel
                conn={selectedConn}
                devices={devices}
                labelOf={connectionLabel}
                onDisconnect={() => void disconnectConn(selectedConn.id)}
                onClose={() => setSelectedConnId(null)}
              />
            ) : null}
            {selectedDevice && !readBlocked ? (
              <DeviceSidebar
                projectId={projectId}
                projectResolution={project?.project_baseline?.resolution ?? null}
                projectHorizonSteps={(() => {
                  const b = project?.project_baseline
                  if (!b || !b.start_year || !b.operation_years) return null
                  const stepsPerDay = b.resolution === '15min' ? 96 : b.resolution === '30min' ? 48 : 24
                  let total = 0
                  for (let i = 0; i < b.operation_years; i += 1) {
                    const y = b.start_year + i
                    const isLeap = (y % 4 === 0 && y % 100 !== 0) || y % 400 === 0
                    total += (isLeap ? 366 : 365) * stepsPerDay
                  }
                  return total
                })()}
                currency={project?.currency ?? 'CNY'}
                device={selectedDevice}
                prototypes={prototypes}
                connections={connections}
                connectedPorts={selectedConnectedPorts}
                cloneRefreshSeq={cloneRefreshSeq}
                taxCategories={taxCategories}
                defaultTaxCategories={defaultTaxCategories}
                taxCategoriesState={taxCategoriesState}
                taxCategoriesError={taxCategoriesError}
                onRetryTaxCategories={() => setTaxCategoriesReload((n) => n + 1)}
                onPatch={(patch) => patchDevice(selectedDevice.id, patch)}
                onSaveEconomics={async (nextEconomics) => {
                  const saved = await patchDevice(selectedDevice.id, { economics: nextEconomics })
                  if (!saved) {
                    throw new Error(
                      lastPatchErrorRef.current
                        ?? (locale === 'zh' ? '保存经济参数失败，请稍后重试' : 'Failed to save economics; please retry'),
                    )
                  }
                }}
                onDuplicate={() => void duplicateNode(selectedDevice)}
                onSaveToLibrary={() => setSaveLibDevice(selectedDevice)}
                onDelete={() => void deleteDevice(selectedDevice.id)}
                onClose={() => setSelectedDeviceId(null)}
              />
            ) : null}
            {validateResult !== null ? (
              <DiagnosticsPanel
                diagnostics={validateResult}
                error={validateError}
                busy={validating}
                onRun={() => void runValidate()}
                onLocate={locateDiagnostic}
                onClose={() => setValidateResult(null)}
              />
            ) : null}
          </div>
        </div>
      )}

      <PrototypeLibraryDrawer
        open={drawerOpen}
        prototypes={prototypes}
        disabled={readBlocked}
        onClose={() => setDrawerOpen(false)}
        onTogglePreference={(item, patch) => void handleTogglePreference(item, patch)}
        onCloneToCanvas={(item) => {
          const idx = devices.length
          setDrawerOpen(false)
          void clonePrototypeToCanvas(item, {
            x: 120 + (idx % 4) * 240,
            y: 120 + Math.floor(idx / 4) * 160,
          })
        }}
      />

      <SaveToLibraryDialog
        open={saveLibDevice !== null}
        projectId={projectId}
        device={saveLibDevice}
        prototypes={prototypes}
        onClose={() => setSaveLibDevice(null)}
        onSaved={(art) => {
          setSaveLibDevice(null)
          showFlash(lt('sidebar.save_lib_ok', { id: art.stable_id, rev: art.version }))
          void loadPrototypes()
        }}
      />

      <Dialog
        open={pendingQuoteDrop !== null}
        onClose={() => {
          if (!quoteSubmitting) setPendingQuoteDrop(null)
        }}
        title={locale === 'zh' ? '设备报价与地区确认' : 'Confirm device quote localization'}
        size="md"
        footer={
          <>
            <Button
              variant="secondary"
              disabled={quoteSubmitting}
              onClick={() => setPendingQuoteDrop(null)}
            >
              {t('ies.common.cancel')}
            </Button>
            <Button
              variant="primary"
              loading={quoteSubmitting}
              disabled={quoteMode === 'manual' && (manualLoading || !manualContextReady || !manualBaseEcon)}
              onClick={async () => {
                if (!pendingQuoteDrop) return
                const { proto, position, decision } = pendingQuoteDrop
                if (quoteMode === 'manual') {
                  if (!manualBaseEcon) {
                    setQuoteError(locale === 'zh' ? '尚未加载原型报价结构，请重试' : 'Prototype economics not loaded yet; retry')
                    return
                  }
                  const invalidField = manualFields.find((f) => {
                    const val = manualValues[f.path.join('.')] ?? ''
                    return f.allowNegative ? !isValidSignedDecimal(val) : !isValidNonNegativeDecimal(val)
                  })
                  if (invalidField) {
                    setQuoteError(
                      locale === 'zh'
                        ? invalidField.allowNegative
                          ? `请为「${invalidField.label}」填写有效的本地单价（${invalidField.unit}，可为负数）`
                          : `请为「${invalidField.label}」填写有效的非负本地报价（${invalidField.unit}）`
                        : invalidField.allowNegative
                          ? `Enter a valid local price for ${invalidField.label} (${invalidField.unit}; negatives allowed)`
                          : `Enter a valid non-negative local quote for ${invalidField.label} (${invalidField.unit})`,
                    )
                    return
                  }
                  const baseline = project?.project_baseline
                  const stepsPerDay = baseline?.resolution === '15min' ? 96 : baseline?.resolution === '30min' ? 48 : 24
                  let horizonSteps: number | null = null
                  if (baseline?.start_year && baseline?.operation_years) {
                    let total = 0
                    for (let i = 0; i < baseline.operation_years; i += 1) {
                      const y = baseline.start_year + i
                      const isLeap = (y % 4 === 0 && y % 100 !== 0) || y % 400 === 0
                      total += (isLeap ? 366 : 365) * stepsPerDay
                    }
                    horizonSteps = total
                  }
                  const priceMap: Record<
                    string,
                    { oid: string; mode: 'data_repeat' | 'data_full'; resolution: string; point_count: number; unit: string } | null
                  > = {}
                  for (const [iface, oid] of Object.entries(manualSelectedPrices)) {
                    const found = manualPriceOptions.find((o) => o.oid === oid)
                    priceMap[iface] = found
                      ? {
                          oid: found.oid,
                          mode: inferPriceSeriesMode(found.source_mode, found.point_count, found.resolution, horizonSteps),
                          resolution: found.resolution,
                          point_count: found.point_count,
                          unit: found.unit,
                        }
                      : null
                  }
                  const localizedEcon = buildManualLocalizedEconomics(
                    manualBaseEcon,
                    manualFields,
                    manualValues,
                    priceMap,
                  )
                  setQuoteSubmitting(true)
                  setQuoteError(null)
                  try {
                    await clonePrototypeToCanvas(proto, position, {
                      confirmQuote: true,
                      economics: localizedEcon as unknown as DeviceEconomics,
                    })
                    setPendingQuoteDrop(null)
                  } finally {
                    setQuoteSubmitting(false)
                  }
                  return
                }
                if (decision.currencyMismatch && !isValidPositiveDecimalRate(quoteFxRate)) {
                  setQuoteError(
                    locale === 'zh'
                      ? `请输入有效的正数汇率（1 ${decision.projectCurrency} = X ${decision.quoteCurrency}）`
                      : `Enter a positive exchange rate (1 ${decision.projectCurrency} = X ${decision.quoteCurrency})`,
                  )
                  return
                }
                setQuoteSubmitting(true)
                setQuoteError(null)
                try {
                  await clonePrototypeToCanvas(proto, position, {
                    fxRate: decision.currencyMismatch ? quoteFxRate.trim() : undefined,
                    saveExchangeRate: decision.currencyMismatch ? quoteSaveRate : false,
                    confirmQuote: true,
                    convertPriceSeries: decision.currencyMismatch && decision.hasPriceSeries ? quoteConvertCsv : false,
                  })
                  setPendingQuoteDrop(null)
                } finally {
                  setQuoteSubmitting(false)
                }
              }}
            >
              {locale === 'zh' ? '确认并添加设备' : 'Confirm and add'}
            </Button>
          </>
        }
      >
        {pendingQuoteDrop ? (() => {
          const { proto, decision } = pendingQuoteDrop
          const zh = locale === 'zh'
          const previewRows = manualBaseEcon
            ? computeFxPreviewRowsFromEconomics(
                manualBaseEcon,
                decision.quoteCurrency,
                decision.projectCurrency,
                quoteFxRate,
              )
            : computeFxPreviewRows(
                proto.metadata?.device_summary?.economics_summary,
                decision.quoteCurrency,
                decision.projectCurrency,
                quoteFxRate,
              )
          const manualTariffs =
            manualBaseEcon?.energy_tariffs && typeof manualBaseEcon.energy_tariffs === 'object'
              ? Object.entries(manualBaseEcon.energy_tariffs as Record<string, Record<string, unknown>>)
              : []
          const manualSeriesTariffs = manualTariffs.filter(([, tf]) => {
            const pkind = (tf?.pricing as Record<string, unknown> | undefined)?.kind
            return pkind === 'time_series' || pkind === 'monthly_daily'
          })
          return (
            <div className="ies-stack" style={{ gap: 'var(--ies-space-3)' }} data-testid="mp-quote-confirm-dialog">
              <p style={{ margin: 0 }}>
                <strong>{protoName(proto, locale)}</strong>
              </p>
              {decision.action === 'confirm_local_tariff' ? (
                <Alert variant="warning">
                  {zh
                    ? `该设备携带 ${decision.quoteRegion ?? '其他地区'} 示例电价/气价，当前项目位于 ${decision.projectRegion ?? '未指定地区'}（${decision.projectCurrency} 结算）。添加后请核对当地计费规则或替换为本地价格数据。`
                    : `This device carries example tariffs from ${decision.quoteRegion ?? 'another region'}, while the project is in ${decision.projectRegion ?? 'unspecified region'} (${decision.projectCurrency}). Verify local tariffs or replace with local price data after adding.`}
                </Alert>
              ) : null}
              {decision.crossRegion && decision.action !== 'confirm_local_tariff' ? (
                <Alert variant="info">
                  {zh
                    ? `该设备报价适用地区为 ${decision.quoteRegion ?? '未声明'}，当前项目位于 ${decision.projectRegion ?? '未指定地区'}。请核对当地设备造价与运维费用。`
                    : `This device quote is for ${decision.quoteRegion ?? 'unspecified region'}, while the project is in ${decision.projectRegion ?? 'unspecified region'}. Verify local CAPEX and O&M costs.`}
                </Alert>
              ) : null}
              {decision.basisMismatch ? (
                <Alert variant="warning">
                  {zh
                    ? `报价含税口径（${decision.quotePriceBasis ?? '未知'}）与项目财税口径（${decision.projectPriceBasis ?? '未绑定'}）不一致或未知，请确认原价口径或切换为手动填写本地报价。`
                    : `Quote tax basis (${decision.quotePriceBasis ?? 'unknown'}) differs from or is missing relative to project basis (${decision.projectPriceBasis ?? 'unbound'}). Confirm or switch to manual local quotes.`}
                </Alert>
              ) : null}
              <div className="ies-flex" style={{ gap: '16px', flexWrap: 'wrap', fontSize: 'var(--ies-fs-sm)' }} role="radiogroup">
                <label className="ies-flex" style={{ gap: '6px', alignItems: 'center' }}>
                  <input
                    id="mp-quote-mode-fx"
                    type="radio"
                    name="mp-quote-mode"
                    checked={quoteMode === 'fx'}
                    onChange={() => {
                      setQuoteMode('fx')
                      setQuoteError(null)
                    }}
                  />
                  <span>
                    {decision.currencyMismatch
                      ? (zh ? '按指定汇率换算' : 'Convert by FX rate')
                      : (zh ? '确认并沿用当前报价' : 'Confirm prototype quotes')}
                  </span>
                </label>
                <label className="ies-flex" style={{ gap: '6px', alignItems: 'center' }}>
                  <input
                    id="mp-quote-mode-manual"
                    type="radio"
                    name="mp-quote-mode"
                    checked={quoteMode === 'manual'}
                    onChange={() => {
                      setQuoteMode('manual')
                      setQuoteError(null)
                      if (!manualContextReady && !manualLoading) {
                        void loadManualQuoteContext(proto, decision)
                      }
                    }}
                  />
                  <span>{zh ? '手动填写本地报价（无需汇率）' : 'Enter local quotes manually'}</span>
                </label>
              </div>
              {quoteMode === 'fx' ? (
                <div className="ies-stack" style={{ gap: 'var(--ies-space-2)' }}>
                  {decision.currencyMismatch ? (
                    <>
                      <FormField
                        label={zh
                          ? `手动换算汇率（1 ${decision.projectCurrency} = X ${decision.quoteCurrency}）`
                          : `Manual FX rate (1 ${decision.projectCurrency} = X ${decision.quoteCurrency})`}
                        htmlFor="mp-quote-fx-rate"
                        error={quoteError}
                      >
                        <Input
                          id="mp-quote-fx-rate"
                          value={quoteFxRate}
                          placeholder="7.20"
                          inputMode="decimal"
                          onChange={(e) => {
                            setQuoteFxRate(e.target.value)
                            setQuoteError(null)
                          }}
                        />
                      </FormField>
                      <label className="ies-flex" style={{ gap: '6px', alignItems: 'center', fontSize: 'var(--ies-fs-sm)' }}>
                        <input
                          id="mp-quote-save-rate"
                          type="checkbox"
                          checked={quoteSaveRate}
                          onChange={(e) => setQuoteSaveRate(e.target.checked)}
                        />
                        <span>
                          {zh
                            ? `本项目后续 ${decision.quoteCurrency} 报价复用此汇率`
                            : `Reuse this rate for subsequent ${decision.quoteCurrency} quotes in this project`}
                        </span>
                      </label>
                      {decision.hasPriceSeries ? (
                        <label className="ies-flex" style={{ gap: '6px', alignItems: 'center', fontSize: 'var(--ies-fs-sm)' }}>
                          <input
                            id="mp-quote-convert-csv"
                            type="checkbox"
                            checked={quoteConvertCsv}
                            onChange={(e) => setQuoteConvertCsv(e.target.checked)}
                          />
                          <span>
                            {zh
                              ? '按上述汇率换算原型示例价格 CSV 并保存为新的项目价格版本'
                              : 'Convert bundled price CSV using this rate into a new project price version'}
                          </span>
                        </label>
                      ) : null}
                    </>
                  ) : null}
                  {previewRows.length > 0 ? (
                    <div className="ies-table-wrap" data-testid="mp-quote-preview-table">
                      <table className="ies-metric-table" aria-label={zh ? '报价换算预览' : 'Quote preview'}>
                        <thead>
                          <tr>
                            <th>{zh ? '费用项目' : 'Fee item'}</th>
                            <th>{zh ? '原始报价' : 'Original'}</th>
                            <th>{zh ? `项目报价 (${decision.projectCurrency})` : `Project quote (${decision.projectCurrency})`}</th>
                          </tr>
                        </thead>
                        <tbody>
                          {previewRows.map((row) => (
                            <tr key={row.key}>
                              <td className="ies-mono">{row.label}</td>
                              <td className="ies-mono">{row.original}</td>
                              <td className="ies-mono">{row.converted ?? '—'}</td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  ) : null}
                </div>
              ) : (
                <div className="ies-stack" style={{ gap: 'var(--ies-space-2)' }} data-testid="mp-quote-manual-panel">
                  {manualLoading ? <Spinner size="sm" label={t('ies.common.loading')} /> : null}
                  {manualLoadError ? (
                    <Alert variant="error" title={manualLoadError}>
                      <Button size="sm" variant="secondary" onClick={() => void loadManualQuoteContext(proto, decision)}>
                        {t('ies.common.retry')}
                      </Button>
                    </Alert>
                  ) : null}
                  {quoteError ? <Alert variant="error">{quoteError}</Alert> : null}
                  {!manualLoading && !manualLoadError ? (
                    <>
                      {manualFields.map((field) => {
                        const key = field.path.join('.')
                        return (
                          <FormField
                            key={key}
                            label={`${field.label} (${field.unit})`}
                            htmlFor={`mp-quote-manual-${key}`}
                            hint={zh ? `原型参考：${field.original}` : `Prototype ref: ${field.original}`}
                          >
                            <Input
                              id={`mp-quote-manual-${key}`}
                              value={manualValues[key] ?? ''}
                              inputMode="decimal"
                              placeholder="0"
                              onChange={(e) => {
                                setManualValues((prev) => ({ ...prev, [key]: e.target.value }))
                                setQuoteError(null)
                              }}
                            />
                          </FormField>
                        )
                      })}
                      {manualSeriesTariffs.map(([iface, tf]) => {
                        const pkind = String((tf?.pricing as Record<string, unknown> | undefined)?.kind ?? '')
                        return (
                          <FormField
                            key={`series-${iface}`}
                            label={zh ? `${iface} 本地价格序列（${decision.projectCurrency}）` : `${iface} local price series (${decision.projectCurrency})`}
                            htmlFor={`mp-quote-price-series-${iface}`}
                            hint={
                              pkind === 'monthly_daily'
                                ? (zh ? '选择本地价格序列将替代原型月度分时价格；留空则保持待绑定。' : 'Select a local price series to replace monthly tariffs, or leave unbound.')
                                : (zh ? '选择本地价格序列替代原型示例；留空则保持待绑定。' : 'Select a local price series, or leave unbound.')
                            }
                          >
                            <Select
                              id={`mp-quote-price-series-${iface}`}
                              value={manualSelectedPrices[iface] ?? ''}
                              onChange={(e) =>
                                setManualSelectedPrices((prev) => ({ ...prev, [iface]: e.target.value }))
                              }
                            >
                              <option value="">{zh ? '暂不绑定（稍后在侧栏或数据管理补充）' : 'Leave unbound for now'}</option>
                              {manualPriceOptions.map((opt) => (
                                <option key={opt.oid} value={opt.oid}>
                                  {opt.label}
                                </option>
                              ))}
                            </Select>
                          </FormField>
                        )
                      })}
                    </>
                  ) : null}
                </div>
              )}
            </div>
          )
        })() : null}
      </Dialog>

      {flash ? (
        <div
          role="status"
          style={{
            position: 'fixed',
            right: 'var(--ies-space-5)',
            bottom: 'var(--ies-space-5)',
            zIndex: 90,
          }}
        >
          <Alert variant="success" closable onClose={() => setFlash(null)}>
            {flash}
          </Alert>
        </div>
      ) : null}
    </div>
  )
}

const SAVE_STATE_TEXT: Record<SaveState, { cls: string; label: string }> = {
  idle: { cls: 'mp-save-state', label: 'save.auto' },
  dirty: { cls: 'mp-save-state mp-save-state--dirty', label: 'save.dirty' },
  saving: { cls: 'mp-save-state mp-save-state--saving', label: 'save.saving' },
  saved: { cls: 'mp-save-state mp-save-state--saved', label: 'save.saved' },
  error: { cls: 'mp-save-state mp-save-state--error', label: 'save.error' },
}

function SaveStateChip({ state }: { state: SaveState }) {
  const cfg = SAVE_STATE_TEXT[state]
  return (
    <span className={cfg.cls} role="status" aria-live="polite">
      <span className="mp-save-state__dot" aria-hidden="true" />
      {lt(cfg.label)}
    </span>
  )
}

// ===========================================================================
// 分层设备原型选框 & 设备库抽屉
// ===========================================================================

function Palette({
  prototypes,
  disabled = false,
  loading,
  error,
  onRetry,
  onOpenDrawer,
  onTogglePin,
}: {
  prototypes: LocalArtifactDto[]
  disabled?: boolean
  loading: boolean
  error: boolean
  onRetry: () => void
  onOpenDrawer: () => void
  onTogglePin: (item: LocalArtifactDto) => void
}) {
  const { t, locale } = useI18n()
  const [query, setQuery] = useState('')
  const carrierDisplay = (carrier: string): string => {
    const key = carrierLabelKey(carrier)
    if (key === null) return carrier
    return key.startsWith('port.') ? lt(key) : t(key)
  }

  const visiblePrototypes = useMemo(() => {
    const palettePool = prototypes.filter((p) => p.in_palette)
    const q = query.trim().toLowerCase()
    if (!q) return palettePool
    return palettePool.filter((p) => {
      const label = protoName(p, locale).toLowerCase()
      return (
        label.includes(q) ||
        p.stable_id.toLowerCase().includes(q) ||
        protoCarriers(p).some((c) => c.toLowerCase().includes(q)) ||
        protoTags(p).some((tg) => tg.toLowerCase().includes(q))
      )
    })
  }, [prototypes, query, locale])

  const pinnedItems = useMemo(() => visiblePrototypes.filter((p) => p.pinned), [visiblePrototypes])
  const categorized = useMemo(() => {
    const map = new Map<DeviceCategory, LocalArtifactDto[]>()
    for (const cat of DEVICE_CATEGORIES) map.set(cat, [])
    for (const item of visiblePrototypes) {
      if (item.pinned) continue
      const cat = protoCategory(item)
      map.get(cat)?.push(item)
    }
    return map
  }, [visiblePrototypes])

  const renderItem = (item: LocalArtifactDto) => {
    const label = protoName(item, locale)
    const carriers = protoCarriers(item)
    const carrierText = carriers.map(carrierDisplay).join(' / ')
    return (
      <div
        key={item.id}
        className="mp-palette-item"
        draggable={!disabled}
        aria-disabled={disabled}
        data-prototype-id={item.stable_id}
        data-artifact-id={String(item.id)}
        onDragStart={(event) => {
          event.dataTransfer.setData('application/ies-device-prototype-id', String(item.id))
          event.dataTransfer.effectAllowed = 'copy'
        }}
        aria-label={`${lt('canvas.drop_new', { type: label })} [${item.stable_id}]`}
        title={`${lt('canvas.drop_new', { type: label })} [${item.stable_id}]`}
      >
        <div className="mp-palette-item__row">
          <span className="mp-palette-item__name">{label}</span>
          <div className="ies-flex" style={{ gap: '4px', alignItems: 'center' }}>
            <span className="mp-palette-item__dots" aria-hidden="true">
              {carriers.map((c) => (
                <span
                  key={c}
                  className="mp-palette-item__dot"
                  style={{ background: CARRIER_COLOR[c] ?? 'var(--ies-color-text-muted)' }}
                />
              ))}
            </span>
            <button
              type="button"
              className={`mp-palette__pin-btn ${item.pinned ? 'mp-palette__pin-btn--active' : ''}`}
              title={item.pinned ? lt('panel.unpin_toggle') : lt('panel.pin_toggle')}
              aria-label={`${item.pinned ? lt('panel.unpin_toggle') : lt('panel.pin_toggle')} ${item.stable_id}`}
              onClick={(e) => {
                e.stopPropagation()
                onTogglePin(item)
              }}
            >
              {item.pinned ? '★' : '☆'}
            </button>
          </div>
        </div>
        <div className="mp-palette-item__sub">
          <span className="mp-palette-item__meta">{carrierText || '—'}</span>
          <code className="mp-palette-item__id">{item.stable_id.replace(/^ies\.device\./, '')}</code>
        </div>
      </div>
    )
  }

  return (
    <aside className="mp-palette" aria-label={lt('panel.title')}>
      <div className="mp-palette__head">
        <h2 className="mp-palette__title">{lt('panel.title')}</h2>
        <p className="mp-palette__hint">{lt('panel.hint')}</p>
        <input
          type="search"
          className="ies-input mp-palette__search"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          placeholder={locale === 'zh' ? '筛选选框设备…' : 'Filter palette…'}
          aria-label={locale === 'zh' ? '筛选设备' : 'Filter devices'}
        />
      </div>
      <div className="mp-palette__list">
        {loading ? (
          <Spinner size="md" />
        ) : error ? (
          <div>
            <p>{lt('panel.load_failed')}</p>
            <Button variant="secondary" size="sm" onClick={onRetry}>
              {lt('panel.retry')}
            </Button>
          </div>
        ) : visiblePrototypes.length === 0 ? (
          <p className="ies-text-note">{lt('panel.none')}</p>
        ) : (
          <>
            {pinnedItems.length > 0 ? (
              <div className="mp-palette__group">
                <div className="mp-palette__group-title">
                  <span>{lt('panel.pinned_group')}</span>
                  <span>{pinnedItems.length}</span>
                </div>
                {pinnedItems.map(renderItem)}
              </div>
            ) : null}
            {DEVICE_CATEGORIES.map((cat) => {
              const items = categorized.get(cat) ?? []
              if (items.length === 0) return null
              return (
                <div className="mp-palette__group" key={cat}>
                  <div className="mp-palette__group-title">
                    <span>{lt(`panel.cat.${cat}`)}</span>
                    <span>{items.length}</span>
                  </div>
                  {items.map(renderItem)}
                </div>
              )
            })}
          </>
        )}
      </div>
      <div className="mp-palette__foot">
        <Button
          variant="secondary"
          size="sm"
          style={{ width: '100%' }}
          data-testid="mp-browse-library"
          onClick={onOpenDrawer}
        >
          {lt('panel.browse_more')}
        </Button>
      </div>
    </aside>
  )
}

function PrototypeLibraryDrawer({
  open,
  prototypes,
  disabled,
  onClose,
  onTogglePreference,
  onCloneToCanvas,
}: {
  open: boolean
  prototypes: LocalArtifactDto[]
  disabled: boolean
  onClose: () => void
  onTogglePreference: (item: LocalArtifactDto, patch: { in_palette?: boolean; pinned?: boolean }) => void
  onCloneToCanvas: (item: LocalArtifactDto) => void
}) {
  const { locale } = useI18n()
  const [q, setQ] = useState('')
  const [catFilter, setCatFilter] = useState<'all' | DeviceCategory>('all')
  const [tierFilter, setTierFilter] = useState<'all' | DeviceTier>('all')
  const [carrierFilter, setCarrierFilter] = useState<string>('all')

  const allCarriers = useMemo(() => {
    const s = new Set<string>()
    for (const p of prototypes) for (const c of protoCarriers(p)) s.add(c)
    return [...s].sort()
  }, [prototypes])

  const filtered = useMemo(() => {
    const query = q.trim().toLowerCase()
    return prototypes.filter((p) => {
      if (catFilter !== 'all' && protoCategory(p) !== catFilter) return false
      if (tierFilter !== 'all' && protoTier(p) !== tierFilter) return false
      if (carrierFilter !== 'all' && !protoCarriers(p).includes(carrierFilter)) return false
      if (!query) return true
      const name = protoName(p, locale).toLowerCase()
      return (
        name.includes(query) ||
        p.stable_id.toLowerCase().includes(query) ||
        protoTags(p).some((tg) => tg.toLowerCase().includes(query))
      )
    })
  }, [prototypes, catFilter, tierFilter, carrierFilter, q, locale])

  return (
    <Dialog open={open} onClose={onClose} title={lt('panel.drawer_title')} size="lg">
      <div className="mp-drawer-filters">
        <Input
          type="search"
          value={q}
          onChange={(e) => setQ(e.target.value)}
          placeholder={locale === 'zh' ? '按名称 / ID / 标签搜索…' : 'Search name / ID / tag…'}
          aria-label="Search library"
        />
        <Select value={catFilter} onChange={(e) => setCatFilter(e.target.value as 'all' | DeviceCategory)} aria-label={lt('sidebar.save_lib_cat')}>
          <option value="all">{lt('panel.drawer_all')}</option>
          {DEVICE_CATEGORIES.map((c) => (
            <option key={c} value={c}>{lt(`panel.cat.${c}`)}</option>
          ))}
        </Select>
        <Select value={tierFilter} onChange={(e) => setTierFilter(e.target.value as 'all' | DeviceTier)} aria-label={lt('sidebar.save_lib_tier')}>
          <option value="all">{lt('panel.drawer_all_tiers')}</option>
          <option value="generic">{lt('panel.tier_generic')}</option>
          <option value="specialized">{lt('panel.tier_specialized')}</option>
        </Select>
        <Select value={carrierFilter} onChange={(e) => setCarrierFilter(e.target.value)} aria-label="Carrier filter">
          <option value="all">{locale === 'zh' ? '全部介质' : 'All carriers'}</option>
          {allCarriers.map((c) => (
            <option key={c} value={c}>{c}</option>
          ))}
        </Select>
      </div>
      <div className="mp-drawer-list">
        {filtered.length === 0 ? <p className="ies-text-note">{lt('panel.no_matches')}</p> : null}
        {filtered.map((item) => {
          const cat = protoCategory(item)
          const tier = protoTier(item)
          const tags = protoTags(item)
          return (
            <div key={item.id} className="mp-drawer-item" data-testid={`drawer-proto-${item.stable_id}`}>
              <div style={{ minWidth: 0 }}>
                <div className="ies-flex" style={{ gap: '8px', flexWrap: 'wrap', alignItems: 'center' }}>
                  <strong>{protoName(item, locale)}</strong>
                  <code className="ies-mono" style={{ fontSize: 'var(--ies-fs-xs)' }}>{item.stable_id}</code>
                  <Badge label={`r${item.version}`} variant="neutral" size="sm" />
                  <Badge label={lt(`panel.cat.${cat}`)} variant="neutral" size="sm" />
                  <Badge label={tier} variant={tier === 'generic' ? 'primary' : 'neutral'} size="sm" />
                </div>
                {tags.length > 0 ? (
                  <div className="ies-text-note" style={{ fontSize: 'var(--ies-fs-xs)', marginTop: '2px' }}>
                    {tags.join(' · ')}
                  </div>
                ) : null}
              </div>
              <div className="ies-flex" style={{ gap: '6px', flexShrink: 0 }}>
                <Button
                  size="sm"
                  variant="secondary"
                  aria-pressed={item.pinned}
                  onClick={() => onTogglePreference(item, { pinned: !item.pinned })}
                >
                  {item.pinned ? `★ ${lt('panel.unpin_toggle')}` : `☆ ${lt('panel.pin_toggle')}`}
                </Button>
                <Button
                  size="sm"
                  variant="secondary"
                  aria-pressed={item.in_palette}
                  onClick={() => onTogglePreference(item, { in_palette: !item.in_palette })}
                >
                  {item.in_palette ? lt('panel.in_palette_off') : lt('panel.in_palette_on')}
                </Button>
                <Button
                  size="sm"
                  variant="primary"
                  disabled={disabled}
                  onClick={() => onCloneToCanvas(item)}
                >
                  {lt('panel.add_to_canvas')}
                </Button>
              </div>
            </div>
          )
        })}
      </div>
    </Dialog>
  )
}

// ===========================================================================
// 连接详情面板
// ===========================================================================

function ConnectionPanel({
  conn,
  devices,
  labelOf,
  onDisconnect,
  onClose,
}: {
  conn: LocalConnection
  devices: LocalDevice[]
  labelOf: (carrier: LocalConnection['carrier']) => string
  onDisconnect: () => void
  onClose: () => void
}) {
  const { t } = useI18n()
  const from = devices.find((d) => d.id === conn.fromDeviceId)
  const to = devices.find((d) => d.id === conn.toDeviceId)
  const fromHandle = parseHandle(conn.fromHandle)
  const toHandle = parseHandle(conn.toHandle)
  return (
    <section className="mp-sidebar" aria-label={t('ies.modeling.connection')}>
      <header className="mp-sidebar__head">
        <h3 className="mp-sidebar__title">{t('ies.modeling.connection')}</h3>
        <IconButton aria-label={t('ies.common.close')} onClick={onClose}>
          <Icon name="cross" size={14} />
        </IconButton>
      </header>
      <div className="mp-sidebar__body">
        <div className="ies-form-field">
          <span className="ies-form-label">{lt('conn.from')}</span>
          <div>
            {from?.name ?? '—'} · {labelOf(conn.carrier)} · {fromHandle ? lt(`port.direction_${fromHandle.direction}`) : '—'}
          </div>
        </div>
        <div className="ies-form-field">
          <span className="ies-form-label">{lt('conn.to')}</span>
          <div>
            {to?.name ?? '—'} · {labelOf(conn.carrier)} · {toHandle ? lt(`port.direction_${toHandle.direction}`) : '—'}
          </div>
        </div>
      </div>
      <footer className="mp-sidebar__footer">
        <Button variant="danger" size="sm" onClick={onDisconnect}>
          <Icon name="cross" size={13} />
          {t('ies.modeling.disconnect')}
        </Button>
      </footer>
    </section>
  )
}

// ===========================================================================
// 另存为我的原型弹窗
// ===========================================================================

function SaveToLibraryDialog({
  open,
  projectId,
  device,
  prototypes,
  onClose,
  onSaved,
}: {
  open: boolean
  projectId: number
  device: LocalDevice | null
  prototypes: LocalArtifactDto[]
  onClose: () => void
  onSaved: (art: LocalArtifactDto) => void
}) {
  const { t } = useI18n()
  const [slug, setSlug] = useState('')
  const [category, setCategory] = useState<DeviceCategory>('conversion')
  const [tier, setTier] = useState<DeviceTier>('specialized')
  const [tagsText, setTagsText] = useState('')
  const [revisionText, setRevisionText] = useState('')
  const [includeEcon, setIncludeEcon] = useState(true)
  const [includeSeed, setIncludeSeed] = useState(false)
  const [busy, setBusy] = useState(false)
  const [errMsg, setErrMsg] = useState<string | null>(null)

  useEffect(() => {
    if (!open || !device) return
    setSlug(sanitizeSlugCandidate(device.name))
    const srcProto = device.sourcePrototype?.id
      ? prototypes.find((p) => p.stable_id === device.sourcePrototype!.id)
      : undefined
    const rawCat = srcProto?.metadata?.device_summary?.category ?? srcProto?.metadata?.category
    const inheritedCat: DeviceCategory =
      typeof rawCat === 'string' && DEVICE_CATEGORIES.includes(rawCat as DeviceCategory)
        ? (rawCat as DeviceCategory)
        : 'conversion'
    setCategory(inheritedCat)
    setTier('specialized')
    setTagsText('')
    setRevisionText('')
    setIncludeEcon(Boolean(device.economics && Object.keys(device.economics).length > 0))
    setIncludeSeed(false)
    setErrMsg(null)
    setBusy(false)
  }, [open, device, prototypes])

  const submit = async () => {
    if (!device) return
    const cleanSlug = slug.trim()
    if (!cleanSlug) {
      setErrMsg(t('ies.common.required_field'))
      return
    }
    const revTrim = revisionText.trim()
    let parsedRev: number | undefined
    if (revTrim) {
      if (!/^\d+$/.test(revTrim) || Number.parseInt(revTrim, 10) < 1) {
        setErrMsg(lt('sidebar.save_lib_rev_invalid'))
        return
      }
      parsedRev = Number.parseInt(revTrim, 10)
    }
    setBusy(true)
    setErrMsg(null)
    try {
      const tags = tagsText
        .split(',')
        .map((s) => s.trim())
        .filter((s) => s.length > 0)
      const res = await saveDeviceToLibrary(projectId, device.name, {
        slug: cleanSlug,
        category,
        tier,
        tags,
        include_economics: includeEcon,
        include_seed_data: includeSeed,
        ...(parsedRev !== undefined ? { revision: parsedRev } : {}),
      })
      onSaved(res)
    } catch (err) {
      setErrMsg(errorMessage(err))
    } finally {
      setBusy(false)
    }
  }

  return (
    <Dialog
      open={open}
      onClose={onClose}
      title={lt('sidebar.save_lib_title')}
      footer={
        <>
          <Button variant="secondary" onClick={onClose} disabled={busy}>
            {t('ies.common.cancel')}
          </Button>
          <Button variant="primary" onClick={() => void submit()} loading={busy}>
            {lt('sidebar.save_lib')}
          </Button>
        </>
      }
    >
      {errMsg ? (
        <div style={{ marginBottom: '12px' }}>
          <Alert variant="error">{errMsg}</Alert>
        </div>
      ) : null}
      <FormField label={lt('sidebar.save_lib_slug')} htmlFor="mp-save-lib-slug">
        <Input
          id="mp-save-lib-slug"
          value={slug}
          onChange={(e) => setSlug(e.target.value)}
          placeholder="my_custom_device"
        />
      </FormField>
      <FormField label={lt('sidebar.save_lib_cat')} htmlFor="mp-save-lib-cat">
        <Select
          id="mp-save-lib-cat"
          value={category}
          onChange={(e) => setCategory(e.target.value as DeviceCategory)}
        >
          {DEVICE_CATEGORIES.map((c) => (
            <option key={c} value={c}>{lt(`panel.cat.${c}`)}</option>
          ))}
        </Select>
      </FormField>
      <FormField label={lt('sidebar.save_lib_tier')} htmlFor="mp-save-lib-tier">
        <Select
          id="mp-save-lib-tier"
          value={tier}
          onChange={(e) => setTier(e.target.value as DeviceTier)}
        >
          <option value="specialized">{lt('panel.tier_specialized')}</option>
          <option value="generic">{lt('panel.tier_generic')}</option>
        </Select>
      </FormField>
      <FormField label={lt('sidebar.save_lib_tags')} htmlFor="mp-save-lib-tags">
        <Input
          id="mp-save-lib-tags"
          value={tagsText}
          onChange={(e) => setTagsText(e.target.value)}
          placeholder="custom, chp"
        />
      </FormField>
      <FormField label={lt('sidebar.save_lib_rev')} htmlFor="mp-save-lib-rev">
        <Input
          id="mp-save-lib-rev"
          inputMode="numeric"
          value={revisionText}
          onChange={(e) => setRevisionText(e.target.value)}
          placeholder={lt('sidebar.save_lib_rev_placeholder')}
        />
      </FormField>
      <div className="ies-stack" style={{ gap: '8px', marginTop: '8px' }}>
        <Checkbox
          id="mp-save-lib-econ"
          checked={includeEcon}
          onChange={(e) => setIncludeEcon(e.target.checked)}
          label={lt('sidebar.save_lib_econ')}
        />
        <Checkbox
          id="mp-save-lib-seed"
          checked={includeSeed}
          onChange={(e) => setIncludeSeed(e.target.checked)}
          label={lt('sidebar.save_lib_seed')}
        />
      </div>
    </Dialog>
  )
}

// ===========================================================================
// 右侧三选项卡检查器（物理参数 & 数据绑定 / 经济参数 / 高级：端口与方程）
// ===========================================================================

type DatasetVersionOption = {
  id: number
  label: string
  columns: string[]
  isSeed: boolean
  seedNote: string | null
  sourceMode: string | null
  pointCount: number | null
}

function DeviceSidebar({
  projectId,
  projectResolution,
  projectHorizonSteps,
  currency,
  device,
  prototypes,
  connections,
  connectedPorts,
  cloneRefreshSeq,
  taxCategories,
  defaultTaxCategories,
  taxCategoriesState,
  taxCategoriesError,
  onRetryTaxCategories,
  onPatch,
  onSaveEconomics,
  onDuplicate,
  onSaveToLibrary,
  onDelete,
  onClose,
}: {
  projectId: number
  projectResolution: string | null
  projectHorizonSteps: number | null
  currency: string
  device: LocalDevice
  prototypes: LocalArtifactDto[]
  connections: LocalConnection[]
  connectedPorts: ReadonlySet<string>
  cloneRefreshSeq: number
  taxCategories: TaxCategoryOption[]
  defaultTaxCategories: DefaultTaxCategories
  taxCategoriesState: 'idle' | 'loading' | 'ready' | 'error'
  taxCategoriesError: string | null
  onRetryTaxCategories: () => void
  onPatch: (patch: DevicePatchInput) => Promise<LocalDevice | undefined>
  onSaveEconomics: (next: LocalDevice['economics']) => Promise<void>
  onDuplicate: () => void
  onSaveToLibrary: () => void
  onDelete: () => void
  onClose: () => void
}) {
  const { t, locale } = useI18n()
  const { domains: platformSemantics, error: semanticsError } = usePlatformSemantics()
  const [nameDraft, setNameDraft] = useState(device.name)
  const currentEditor = useRef({ id: device.editorId })
  if (currentEditor.current.id !== device.editorId) currentEditor.current = { id: device.editorId }
  const pendingNameSaves = useRef(0)
  const editSequence = useRef(0)
  const nameEdit = useRef<number | null>(null)
  const propEdits = useRef(new Map<string, number>())
  const sourceEdits = useRef(new Map<string, number>())
  const previousDevice = useRef(device)

  const [propDrafts, setPropDrafts] = useState<Record<string, string>>(() => propertyDraftsOf(device.properties))
  const [errors, setErrors] = useState<Record<string, string | null>>({})
  const [armed, setArmed] = useState(false)
  const [activeTab, setActiveTab] = useState<'physical' | 'economics' | 'advanced'>('physical')
  const [econDirty, setEconDirty] = useState(false)

  // -- 高级：端口与方程（默认只读锁定） --
  const [advUnlocked, setAdvUnlocked] = useState(false)
  const [advInterfacesText, setAdvInterfacesText] = useState(() => serializeYamlDoc(device.interfaces))
  const [advEquationsText, setAdvEquationsText] = useState(() => serializeYamlDoc(device.equations))
  const [advError, setAdvError] = useState<string | null>(null)
  const [advSaving, setAdvSaving] = useState(false)
  const [advSavedFlash, setAdvSavedFlash] = useState(false)

  // -- 数据集版本 & 多列选项 --
  const [datasetVersions, setDatasetVersions] = useState<DatasetVersionOption[]>([])
  const [priceSeriesOptions, setPriceSeriesOptions] = useState<PriceSeriesOption[]>([])
  const [importedSeedNotes, setImportedSeedNotes] = useState<Set<string>>(() => new Set())
  const [datasetVersionsState, setDatasetVersionsState] = useState<'loading' | 'ready' | 'error'>('loading')
  const [datasetVersionsReload, setDatasetVersionsReload] = useState(0)
  const [seedImportBusyPath, setSeedImportBusyPath] = useState<string | null>(null)
  const [seedImportErr, setSeedImportErr] = useState<string | null>(null)

  useEffect(() => {
    let cancelled = false
    setDatasetVersionsState('loading')
    void (async () => {
      try {
        const datasets = await listDatasets({ project_id: projectId })
        const items: DatasetVersionOption[] = []
        const priceOpts: PriceSeriesOption[] = []
        const seenPriceOids = new Set<string>()
        const seedNotes = new Set<string>()
        for (const dataset of datasets.items) {
          const versions = await listVersions(projectId, dataset.id)
          for (const version of versions) {
            const prov = version.provenance as Record<string, unknown> | null
            const seedNote =
              typeof prov?.conversion_note === 'string' && prov.conversion_note.startsWith('seed:')
                ? prov.conversion_note
                : null
            if (seedNote) {
              seedNotes.add(seedNote)
            }
            if (projectResolution && version.resolution && version.resolution !== projectResolution) {
              continue
            }
            const sourceMode = version.quality_report?.source_mode
            const isSeed = prov?.source_category === 'prototype_seed' || Boolean(seedNote)
            const seedSuffix = isSeed ? (locale === 'zh' ? ' [原型示例]' : ' [Seed]') : ''
            const verLabel = `${dataset.name} v${version.version_no}${version.resolution ? ` (${version.resolution})` : ''}${seedSuffix}`
            const colSet = new Set<string>([
              ...Object.keys(version.units ?? {}),
              ...Object.keys(version.fields ?? {}),
            ])
            colSet.delete('step')
            // data_raw 仅作数据生成器上游，禁止直接绑定到设备 predefined_interfaces
            if (sourceMode !== 'data_raw') {
              items.push({
                id: version.id,
                label: verLabel,
                columns: [...colSet],
                isSeed,
                seedNote,
                sourceMode: sourceMode ?? null,
                pointCount: version.quality_report?.row_count ?? null,
              })
            }

            const oid = version.quality_report?.price_object_id
            if (oid && !seenPriceOids.has(oid)) {
              seenPriceOids.add(oid)
              const unit = version.quality_report?.unit || version.units?.price || version.fields?.price?.unit || `${currency}/kWh`
              const ptCount = version.quality_report?.row_count ?? 24
              priceOpts.push({
                oid,
                label: `${verLabel} · ${ptCount}pt · ${unit}`,
                resolution: version.resolution || '1h',
                point_count: ptCount,
                unit,
                source_mode: sourceMode ?? null,
                isSeed,
              })
            }
          }
        }
        if (!cancelled) {
          setImportedSeedNotes(seedNotes)
          setDatasetVersions(items)
          setPriceSeriesOptions(priceOpts)
          setDatasetVersionsState('ready')
        }
      } catch {
        if (!cancelled) setDatasetVersionsState('error')
      }
    })()
    return () => {
      cancelled = true
    }
  }, [projectId, projectResolution, currency, locale, datasetVersionsReload, cloneRefreshSeq])

  const sourceProto = useMemo(() => {
    if (!device.sourcePrototype?.id) return null
    return prototypes.find((p) => p.stable_id === device.sourcePrototype!.id) ?? null
  }, [device.sourcePrototype?.id, prototypes])

  const candidateSeeds = useMemo(() => {
    const raw = sourceProto?.metadata?.seed_datasets ?? sourceProto?.metadata?.device_summary?.seed_datasets
    return Array.isArray(raw) ? raw : []
  }, [sourceProto])

  const unimportedMatchingDeviceSeeds = useMemo(() => {
    if (!sourceProto) return []
    return candidateSeeds.filter((ds) => {
      if (ds.kind === 'price_series') return false
      const expectedNote = `seed:${sourceProto.stable_id}@r${sourceProto.version}:${ds.path}`
      if (importedSeedNotes.has(expectedNote)) return false
      if (projectResolution && ds.resolution && ds.resolution !== projectResolution) return false
      return true
    })
  }, [candidateSeeds, importedSeedNotes, projectResolution, sourceProto])

  const unimportedMatchingPriceSeeds = useMemo(() => {
    if (!sourceProto) return []
    return candidateSeeds.filter((ds) => {
      if (ds.kind !== 'price_series') return false
      const expectedNote = `seed:${sourceProto.stable_id}@r${sourceProto.version}:${ds.path}`
      if (importedSeedNotes.has(expectedNote)) return false
      if (projectResolution && ds.resolution && ds.resolution !== projectResolution) return false
      return true
    })
  }, [candidateSeeds, importedSeedNotes, projectResolution, sourceProto])

  const handleImportCandidateSeedsBatch = async (seeds: Array<{ path: string }>, key: string) => {
    if (!sourceProto || seeds.length === 0) return
    setSeedImportBusyPath(key)
    setSeedImportErr(null)
    try {
      for (const ds of seeds) {
        await importProjectSeedDataset(projectId, {
          artifact_id: sourceProto.id,
          seed_path: ds.path,
        })
      }
      setDatasetVersionsReload((n) => n + 1)
    } catch (err) {
      setSeedImportErr(errorMessage(err))
    } finally {
      setSeedImportBusyPath(null)
    }
  }

  useEffect(() => {
    const switched = previousDevice.current.editorId !== device.editorId
    previousDevice.current = device
    if (switched) {
      pendingNameSaves.current = 0
      nameEdit.current = null
      propEdits.current.clear()
      sourceEdits.current.clear()
      setErrors({})
      setArmed(false)
      setAdvUnlocked(false)
      setAdvError(null)
      setAdvSavedFlash(false)
    }
    if (nameEdit.current === null) setNameDraft(device.name)
    if (switched || !advUnlocked) {
      setAdvInterfacesText(serializeYamlDoc(device.interfaces))
      setAdvEquationsText(serializeYamlDoc(device.equations))
    }
    const saved = propertyDraftsOf(device.properties)
    setPropDrafts((drafts) => {
      const next = { ...drafts }
      for (const key of new Set([...Object.keys(drafts), ...Object.keys(saved)])) {
        if (propEdits.current.has(key)) continue
        if (key in saved) next[key] = saved[key]
        else delete next[key]
      }
      return next
    })
  }, [device, advUnlocked])

  const propEntries = useMemo(() => Object.entries(device.properties), [device.properties])
  const propertyNames = useMemo(() => Object.keys(device.properties), [device.properties])
  const interfaceEntries = useMemo(() => Object.entries(device.interfaces), [device.interfaces])
  const predefinedEntries = useMemo(
    () => interfaceEntries.filter(([, spec]) => spec?.type === 'predefined'),
    [interfaceEntries],
  )

  const commitProperty = (key: string, spec: DevicePropertySpec) => {
    if (!propEdits.current.has(key)) return
    const raw = (propDrafts[key] ?? '').trim()
    let nextValue: unknown
    if (typeof spec.value === 'boolean') {
      nextValue = raw === 'true'
    } else if (typeof spec.value === 'string') {
      nextValue = raw
    } else {
      if (raw === '') {
        setErrors((prev) => ({
          ...prev,
          [key]: lt('sidebar.param_invalid', {
            min: spec.valid_range?.minimum ?? '—',
            max: spec.valid_range?.maximum ?? '—',
          }),
        }))
        return
      }
      const num = Number(raw)
      if (!Number.isFinite(num)) {
        setErrors((prev) => ({
          ...prev,
          [key]: lt('sidebar.param_invalid', {
            min: spec.valid_range?.minimum ?? '—',
            max: spec.valid_range?.maximum ?? '—',
          }),
        }))
        return
      }
      if (spec.valid_range?.minimum !== null && spec.valid_range?.minimum !== undefined && num < spec.valid_range.minimum) {
        setErrors((prev) => ({
          ...prev,
          [key]: lt('sidebar.param_invalid', {
            min: spec.valid_range?.minimum ?? '—',
            max: spec.valid_range?.maximum ?? '—',
          }),
        }))
        return
      }
      if (spec.valid_range?.maximum !== null && spec.valid_range?.maximum !== undefined && num > spec.valid_range.maximum) {
        setErrors((prev) => ({
          ...prev,
          [key]: lt('sidebar.param_invalid', {
            min: spec.valid_range?.minimum ?? '—',
            max: spec.valid_range?.maximum ?? '—',
          }),
        }))
        return
      }
      nextValue = num
    }
    const editSeq = propEdits.current.get(key)
    const editor = currentEditor.current
    void onPatch((cur) => ({
      properties: {
        ...cur.properties,
        [key]: { ...(cur.properties[key] ?? spec), value: nextValue },
      },
    })).then((saved) => {
      if (!saved || currentEditor.current !== editor) return
      if (propEdits.current.get(key) === editSeq) propEdits.current.delete(key)
    })
    setErrors((prev) => ({ ...prev, [key]: null }))
  }

  const switchKind = (kind: LocalDevice['kind']) => {
    if (kind === device.kind) return
    void onPatch((cur) => ({
      kind,
      ...(cur.economics != null ? { economics: null } : {}),
    }))
  }

  // ---- 预定义接口来源（多列共享数据集按 column 精确绑定） ----
  type SourceDraft = { mode: string; value: string; datasetVersionId: string; column: string }
  const draftFromPredefined = (iface: string, predef = device.predefinedInterfaces): SourceDraft => {
    const raw = predef[iface]
    if (typeof raw === 'number') {
      return { mode: 'constant', value: String(raw), datasetVersionId: '', column: '' }
    }
    if (raw !== null && typeof raw === 'object') {
      const obj = raw as Record<string, unknown>
      if (obj.mode === 'constant') {
        return {
          mode: 'constant',
          value: obj.value != null ? String(obj.value) : '',
          datasetVersionId: '',
          column: '',
        }
      }
      return {
        mode: typeof obj.mode === 'string' ? obj.mode : '',
        value: '',
        datasetVersionId: obj.dataset_version_id != null ? String(obj.dataset_version_id) : '',
        column: typeof obj.column === 'string' ? obj.column : '',
      }
    }
    return { mode: '', value: '', datasetVersionId: '', column: '' }
  }

  const [sourceDrafts, setSourceDrafts] = useState<Record<string, SourceDraft>>({})
  const [sourceErrors, setSourceErrors] = useState<Record<string, string | null>>({})

  useEffect(() => {
    setSourceDrafts((drafts) => {
      const next = { ...drafts }
      for (const [portName] of predefinedEntries) {
        if (!sourceEdits.current.has(portName)) next[portName] = draftFromPredefined(portName)
      }
      return next
    })
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [device.editorId, device.predefinedInterfaces, predefinedEntries])

  const patchSource = (iface: string, patch: Partial<SourceDraft>) => {
    sourceEdits.current.set(iface, ++editSequence.current)
    setSourceDrafts((prev) => {
      const current = prev[iface] ?? draftFromPredefined(iface)
      return { ...prev, [iface]: { ...current, ...patch } }
    })
  }

  const persistSource = (iface: string, draft: SourceDraft): boolean => {
    const editor = currentEditor.current
    const editSeq = sourceEdits.current.get(iface)
    const finish = (saved: LocalDevice | undefined) => {
      if (!saved || currentEditor.current !== editor) return
      if (sourceEdits.current.get(iface) === editSeq) sourceEdits.current.delete(iface)
    }

    if (!draft.mode) {
      void onPatch((cur) => {
        const nextPredef = { ...cur.predefinedInterfaces }
        delete nextPredef[iface]
        return { predefinedInterfaces: nextPredef }
      }).then(finish)
      return true
    }
    if (draft.mode === 'constant') {
      const num = Number(draft.value)
      if (draft.value.trim() === '' || !Number.isFinite(num)) return false
      void onPatch((cur) => ({
        predefinedInterfaces: { ...cur.predefinedInterfaces, [iface]: { mode: 'constant', value: num } },
      })).then(finish)
      return true
    }
    if (!draft.datasetVersionId) return false
    const decl: Record<string, unknown> = {
      mode: draft.mode,
      dataset_version_id: Number(draft.datasetVersionId),
    }
    if (draft.column.trim()) decl.column = draft.column.trim()
    void onPatch((cur) => ({
      predefinedInterfaces: { ...cur.predefinedInterfaces, [iface]: decl },
    })).then(finish)
    return true
  }

  const commitSource = (iface: string) => {
    if (!sourceEdits.current.has(iface)) return
    const draft = sourceDrafts[iface] ?? draftFromPredefined(iface)
    const ok = persistSource(iface, draft)
    setSourceErrors((prev) => ({
      ...prev,
      [iface]: ok ? null : lt('source.value_required'),
    }))
  }

  const saveAdvanced = async () => {
    setAdvError(null)
    setAdvSavedFlash(false)
    const parsedIface = parseYamlOrJsonObject(advInterfacesText)
    if (parsedIface.errorKind !== null || !parsedIface.value) {
      setAdvError(`interfaces YAML: ${parsedIface.detail ?? parsedIface.errorKind}`)
      return
    }
    for (const [ifaceKey, ifaceVal] of Object.entries(parsedIface.value)) {
      if (!ifaceVal || typeof ifaceVal !== 'object' || Array.isArray(ifaceVal)) {
        setAdvError(lt('sidebar.adv_iface_entry_invalid', { key: ifaceKey }))
        return
      }
    }
    const parsedEq = parseYamlOrJsonObject(advEquationsText)
    if (parsedEq.errorKind !== null || !parsedEq.value) {
      setAdvError(`equations YAML: ${parsedEq.detail ?? parsedEq.errorKind}`)
      return
    }
    const nextIfaces = parsedIface.value as unknown as Record<string, DeviceInterfaceSpec>
    const nextPorts = derivePorts({ ...device, interfaces: nextIfaces })
    const brokenPorts: string[] = []
    for (const c of connections) {
      if (c.fromDeviceId === device.id) {
        const fp = parseHandle(c.fromHandle)
        if (!fp || !nextPorts.some((p) => p.name === fp.name && p.direction === 'out' && p.carrier === fp.carrier)) {
          brokenPorts.push(fp?.name ?? c.fromHandle)
        }
      }
      if (c.toDeviceId === device.id) {
        const tp = parseHandle(c.toHandle)
        if (!tp || !nextPorts.some((p) => p.name === tp.name && p.direction === 'in' && p.carrier === tp.carrier)) {
          brokenPorts.push(tp?.name ?? c.toHandle)
        }
      }
    }
    if (brokenPorts.length > 0) {
      setAdvError(lt('sidebar.adv_connected_port_blocked', { ports: [...new Set(brokenPorts)].join(', ') }))
      return
    }
    setAdvSaving(true)
    const saved = await onPatch({
      interfaces: nextIfaces,
      equations: parsedEq.value as unknown as DeviceEquationsSpec,
    })
    setAdvSaving(false)
    if (!saved) {
      setAdvError(lastErrorHint(locale))
      return
    }
    setAdvSavedFlash(true)
  }

  const econBadgeCount = useMemo(() => {
    const econ = device.economics
    if (!econ) return 0
    if (device.kind === 'existing') {
      return Object.keys(econ.energy_tariffs ?? {}).length
    }
    return (econ.construction?.length ?? 0) + (econ.maintenance?.length ?? 0)
  }, [device.economics, device.kind])

  const sidebarTabs = useMemo(
    () => [
      { id: 'physical' as const, label: lt('sidebar.tab_physical') },
      {
        id: 'economics' as const,
        label: lt('sidebar.tab_economics'),
        badge: econBadgeCount > 0 ? econBadgeCount : undefined,
        alert: econDirty,
      },
      { id: 'advanced' as const, label: lt('sidebar.tab_advanced') },
    ],
    [econBadgeCount, econDirty],
  )

  return (
    <section className="mp-sidebar" aria-label={t('ies.modeling.edit_device')}>
      <header className="mp-sidebar__head" data-kind={device.kind}>
        <h3 className="mp-sidebar__title">{t('ies.modeling.edit_device')}</h3>
        <IconButton aria-label={t('ies.common.close')} onClick={onClose}>
          <Icon name="cross" size={14} />
        </IconButton>
      </header>
      <div className="mp-sidebar__identity">
        <div className="mp-origin-badge" title={lt('sidebar.source_proto')}>
          {device.sourcePrototype?.id
            ? `${lt('sidebar.source_proto')}: ${device.sourcePrototype.id} (r${device.sourcePrototype.revision})`
            : lt('sidebar.origin_custom')}
        </div>

        <div className="ies-form-field">
          <label className="ies-form-label" htmlFor="mp-device-name">
            {t('ies.modeling.device_name')}
          </label>
          <Input
            id="mp-device-name"
            value={nameDraft}
            onChange={(event) => {
              nameEdit.current = ++editSequence.current
              setNameDraft(event.target.value)
            }}
            onBlur={() => {
              const name = nameDraft.trim()
              if (name && (name !== device.name || nameEdit.current !== null || pendingNameSaves.current > 0)) {
                const submitted = nameDraft
                const editor = currentEditor.current
                const edit = nameEdit.current
                pendingNameSaves.current += 1
                void onPatch({ name }).then((saved) => {
                  if (currentEditor.current !== editor) return
                  pendingNameSaves.current -= 1
                  if (saved && nameEdit.current === edit) {
                    nameEdit.current = null
                    setNameDraft((draft) => (draft === submitted ? saved.name : draft))
                  }
                })
              }
            }}
          />
        </div>

        <div className="ies-form-field" style={{ marginBottom: 0 }}>
          <span className="ies-form-label" id="mp-kind-label">
            {t('ies.modeling.kind')}
          </span>
          <div className="mp-kind-switch" role="radiogroup" aria-labelledby="mp-kind-label">
            <button
              type="button"
              role="radio"
              aria-checked={device.kind === 'existing'}
              className={`mp-kind-option ${device.kind === 'existing' ? 'mp-kind-option--active mp-kind-option--existing' : ''}`}
              onClick={() => switchKind('existing')}
            >
              <Icon name="lock" size={13} />
              {t('ies.modeling.kind_existing')}
            </button>
            <button
              type="button"
              role="radio"
              aria-checked={device.kind === 'new'}
              className={`mp-kind-option ${device.kind === 'new' ? 'mp-kind-option--active' : ''}`}
              onClick={() => switchKind('new')}
            >
              <Icon name="plus" size={13} />
              {t('ies.modeling.kind_new')}
            </button>
          </div>
          <p className={`mp-kind-hint mp-kind-hint--${device.kind}`}>
            {device.kind === 'existing'
              ? locale === 'zh'
                ? '既有设施 · 容量既定（不计新建投资，仅配置能源计价）'
                : 'Existing asset · Fixed capacity (no CAPEX; energy tariffs only)'
              : locale === 'zh'
                ? '待建规划 · 参与选型（可配置建设费、维护费与规划上下限）'
                : 'New build · Plannable (CAPEX, O&M & sizing bounds)'}
          </p>
        </div>
      </div>

      <div className="mp-sidebar__tabs">
        <Tabs
          idPrefix="mp-device-sidebar"
          ariaLabel={locale === 'zh' ? '设备参数分类' : 'Device parameter sections'}
          items={sidebarTabs}
          activeId={activeTab}
          onChange={setActiveTab}
        />
      </div>

      <div className="mp-sidebar__body">
        {/* 选项卡 1: 物理参数与端口数据 */}
        <div
          id="mp-device-sidebar-panel-physical"
          role="tabpanel"
          aria-labelledby="mp-device-sidebar-tab-physical"
          hidden={activeTab !== 'physical'}
        >
          <p className="mp-sidebar__section">{t('ies.modeling.params')}</p>
          {propEntries.length === 0 ? <p>{lt('sidebar.params_none')}</p> : null}
          {propEntries.map(([key, propSpec]) => {
            const isBool = typeof propSpec.value === 'boolean'
            const isStr = typeof propSpec.value === 'string'
            const rangeText =
              propSpec.valid_range && (propSpec.valid_range.minimum != null || propSpec.valid_range.maximum != null)
                ? `${propSpec.valid_range.minimum ?? '—'} ~ ${propSpec.valid_range.maximum ?? '—'}`
                : ''
            return (
              <div className="mp-param" key={key}>
                <div className="mp-param__head">
                  <span className="mp-param__name">
                    <EngineeringHelp name={key} semantics={propSpec.engineering_semantics}>
                      {engineeringText(propSpec.engineering_semantics?.label, locale) ?? key}
                    </EngineeringHelp>
                  </span>
                  {propSpec.unit ? <span className="mp-param__unit">{propSpec.unit}</span> : null}
                </div>
                <div className="mp-param__input-wrap">
                  {isBool ? (
                    <Select
                      className="mp-param__input"
                      aria-label={key}
                      value={propDrafts[key] ?? String(propSpec.value)}
                      onChange={(e) => {
                        const nextBool = e.target.value === 'true'
                        propEdits.current.set(key, ++editSequence.current)
                        setPropDrafts((prev) => ({ ...prev, [key]: e.target.value }))
                        void onPatch((cur) => ({
                          properties: {
                            ...cur.properties,
                            [key]: { ...(cur.properties[key] ?? propSpec), value: nextBool },
                          },
                        }))
                      }}
                    >
                      <option value="true">true</option>
                      <option value="false">false</option>
                    </Select>
                  ) : (
                    <Input
                      className="mp-param__input"
                      type={isStr ? 'text' : 'number'}
                      value={propDrafts[key] ?? ''}
                      aria-label={`${key}${propSpec.unit ? ` (${propSpec.unit})` : ''}`}
                      aria-describedby={errors[key] ? `mp-param-err-${key}` : undefined}
                      invalid={Boolean(errors[key])}
                      onChange={(event) => {
                        propEdits.current.set(key, ++editSequence.current)
                        setPropDrafts((prev) => ({ ...prev, [key]: event.target.value }))
                      }}
                      onBlur={() => commitProperty(key, propSpec)}
                    />
                  )}
                  {rangeText ? <span className="mp-param__range">{rangeText}</span> : null}
                </div>
                {errors[key] ? (
                  <div id={`mp-param-err-${key}`} className="mp-param__range" role="alert" style={{ color: 'var(--ies-danger-text)' }}>
                    {errors[key]}
                  </div>
                ) : null}
              </div>
            )
          })}

          {interfaceEntries
            .filter(([, spec]) => Boolean(spec && typeof spec === 'object') && spec.type !== 'predefined' && spec.engineering_semantics)
            .map(([portName, spec]) => (
              <div className="mp-param__head" key={portName}>
                <span>
                  <EngineeringHelp name={portName} semantics={spec.engineering_semantics}>
                    {engineeringText(spec.engineering_semantics?.label, locale) ?? portName}
                  </EngineeringHelp>
                </span>
                <span className="mp-param__unit">{spec.unit}</span>
              </div>
            ))}

          {predefinedEntries.length > 0 ? (
            <>
              <p className="mp-sidebar__section">
                <EngineeringHelp
                  name="predefined_source_mode"
                  semantics={domainSemantics(platformSemantics, 'modeling', 'predefined_source_mode')}
                >
                  {lt('source.section')}
                </EngineeringHelp>
              </p>
              <p className="mp-sidebar__hint">{lt('source.hint')}</p>
              <PlatformSemanticsAlert error={semanticsError} />
              {predefinedEntries.map(([portName, portSpec]) => {
                const draft = sourceDrafts[portName] ?? draftFromPredefined(portName)
                const selectedVersion = datasetVersions.find((v) => String(v.id) === draft.datasetVersionId)
                const colOptions = selectedVersion?.columns ?? []
                const uiMode = draft.mode.startsWith('data_') ? 'data' : draft.mode
                const effectiveDataMode =
                  selectedVersion?.sourceMode === 'data_full' || draft.mode === 'data_full'
                    ? 'data_full'
                    : 'data_repeat'
                const showColumnSelect =
                  Boolean(draft.datasetVersionId)
                  && (colOptions.length > 1 || (Boolean(draft.column) && !colOptions.includes(draft.column)))
                return (
                  <div className="mp-source" key={portName} data-testid={`mp-source-${portName}`}>
                    <div className="mp-param__head">
                      <span className="mp-param__name">
                        <EngineeringHelp name={portName} semantics={portSpec.engineering_semantics}>
                          {engineeringText(portSpec.engineering_semantics?.label, locale) ?? portName}
                        </EngineeringHelp>
                      </span>
                      <span className="mp-param__unit">{portSpec.unit ?? portSpec.carrier}</span>
                    </div>
                    <Select
                      id={`mp-source-mode-${portName}`}
                      value={uiMode}
                      onChange={(event) => {
                        const picked = event.target.value
                        if (picked === '') {
                          const next = { ...draft, mode: '' }
                          patchSource(portName, { mode: '' })
                          persistSource(portName, next)
                          setSourceErrors((prev) => ({ ...prev, [portName]: null }))
                          return
                        }
                        if (picked === 'constant') {
                          const next = { ...draft, mode: 'constant' }
                          patchSource(portName, { mode: 'constant' })
                          persistSource(portName, next)
                          setSourceErrors((prev) => ({ ...prev, [portName]: null }))
                          return
                        }
                        const derivedMode =
                          selectedVersion?.sourceMode === 'data_full' || selectedVersion?.sourceMode === 'data_repeat'
                            ? selectedVersion.sourceMode
                            : draft.mode === 'data_full'
                              ? 'data_full'
                              : 'data_repeat'
                        const next = { ...draft, mode: derivedMode }
                        patchSource(portName, { mode: derivedMode })
                        persistSource(portName, next)
                        setSourceErrors((prev) => ({ ...prev, [portName]: null }))
                      }}
                    >
                      <option value="">{lt('source.mode_none')}</option>
                      <option value="data">{locale === 'zh' ? '项目数据序列' : 'Project dataset series'}</option>
                      <option value="constant">{locale === 'zh' ? '固定常数' : 'Fixed constant'}</option>
                    </Select>
                    {uiMode === 'constant' ? (
                      <Input
                        id={`mp-source-value-${portName}`}
                        type="text"
                        inputMode="decimal"
                        aria-label={`${portName} ${lt('source.constant_value')}`}
                        value={draft.value}
                        invalid={Boolean(sourceErrors[portName])}
                        onChange={(event) => {
                          patchSource(portName, { value: event.target.value })
                          setSourceErrors((prev) => ({ ...prev, [portName]: null }))
                        }}
                        onBlur={() => commitSource(portName)}
                      />
                    ) : null}
                    {uiMode === 'data' ? (
                      <>
                        {datasetVersionsState === 'loading' ? (
                          <p className="mp-sidebar__hint">{lt('source.loading')}</p>
                        ) : null}
                        {datasetVersionsState === 'error' ? (
                          <div className="mp-sidebar__hint" role="alert">
                            <span>{lt('source.load_failed')} </span>
                            <Button
                              size="sm"
                              variant="ghost"
                              id={`mp-source-versions-retry-${portName}`}
                              onClick={() => setDatasetVersionsReload((n) => n + 1)}
                            >
                              {lt('source.retry')}
                            </Button>
                          </div>
                        ) : null}
                        <Select
                          id={`mp-source-version-${portName}`}
                          value={draft.datasetVersionId}
                          onChange={(event) => {
                            const vidStr = event.target.value
                            const ver = datasetVersions.find((v) => String(v.id) === vidStr)
                            const cols = ver?.columns ?? []
                            const nextCol = cols.includes(portName)
                              ? portName
                              : cols.length === 1
                                ? cols[0]
                                : ''
                            const nextMode = (() => {
                              if (ver?.sourceMode === 'data_full' || ver?.sourceMode === 'data_repeat') return ver.sourceMode
                              if (projectHorizonSteps && ver?.pointCount === projectHorizonSteps) return 'data_full'
                              if (ver?.pointCount) {
                                const stepsPerDay = projectResolution === '15min' ? 96 : projectResolution === '30min' ? 48 : 24
                                if (ver.pointCount === stepsPerDay || ver.pointCount === 7 * stepsPerDay || ver.pointCount === 365 * stepsPerDay) {
                                  return 'data_repeat'
                                }
                              }
                              return draft.mode === 'data_full' && draft.datasetVersionId === vidStr ? 'data_full' : 'data_repeat'
                            })()
                            const next = { ...draft, mode: nextMode, datasetVersionId: vidStr, column: nextCol }
                            patchSource(portName, { mode: nextMode, datasetVersionId: vidStr, column: nextCol })
                            persistSource(portName, next)
                          }}
                        >
                          <option value="">
                            {datasetVersionsState === 'ready' && datasetVersions.length === 0
                              ? lt('source.version_empty')
                              : lt('source.version_choose')}
                          </option>
                          {draft.datasetVersionId
                            && !datasetVersions.some((version) => String(version.id) === draft.datasetVersionId) ? (
                              <option value={draft.datasetVersionId}>
                                {lt('source.version_saved', { id: draft.datasetVersionId })}
                              </option>
                            ) : null}
                          {datasetVersions.map((version) => (
                            <option key={version.id} value={String(version.id)}>{version.label}</option>
                          ))}
                        </Select>
                        {showColumnSelect ? (
                          <Select
                            id={`mp-source-column-${portName}`}
                            aria-label={`${portName} ${lt('source.column')}`}
                            value={draft.column}
                            onChange={(event) => {
                              const column = event.target.value
                              const next = { ...draft, column }
                              patchSource(portName, { column })
                              persistSource(portName, next)
                            }}
                          >
                            <option value="">
                              {colOptions.length > 1 ? lt('source.column_choose') : lt('source.column_auto')}
                            </option>
                            {draft.column && !colOptions.includes(draft.column) ? (
                              <option value={draft.column}>{draft.column}</option>
                            ) : null}
                            {colOptions.map((col) => (
                              <option key={col} value={col}>{col}</option>
                            ))}
                          </Select>
                        ) : null}
                        {draft.datasetVersionId && colOptions.length > 1 && !draft.column ? (
                          <p className="mp-sidebar__hint" data-testid={`mp-source-column-hint-${portName}`}>
                            {lt('source.column_pick_hint')}
                          </p>
                        ) : null}
                        {draft.datasetVersionId ? (
                          <div className="ies-flex" style={{ marginTop: '4px', gap: '6px', flexWrap: 'wrap' }}>
                            <Badge
                              variant="neutral"
                              size="sm"
                              label={
                                effectiveDataMode === 'data_full'
                                  ? (locale === 'zh' ? '全周期' : 'Full horizon')
                                  : (locale === 'zh' ? '周期循环' : 'Cyclic repeat')
                              }
                            />
                            {selectedVersion?.isSeed ? (
                              <Badge
                                variant="warning"
                                size="sm"
                                label={locale === 'zh' ? '原型示例' : 'Seed'}
                              />
                            ) : null}
                          </div>
                        ) : null}
                      </>
                    ) : null}
                    {sourceErrors[portName] ? (
                      <p className="mp-sidebar__hint" role="alert">{sourceErrors[portName]}</p>
                    ) : null}
                  </div>
                )
              })}
              <div className="mp-source" style={{ display: 'flex', flexDirection: 'column', gap: '6px' }}>
                {seedImportErr ? <Alert variant="error" title={seedImportErr} /> : null}
                <div className="ies-flex" style={{ gap: '8px', flexWrap: 'wrap', alignItems: 'center' }}>
                  <Link className="ies-link" to={`/projects/${projectId}/data`} style={{ fontSize: 'var(--ies-fs-xs)' }}>
                    {locale === 'zh' ? '去数据管理生成 / 上传数据 →' : 'Generate or upload datasets in Data →'}
                  </Link>
                  {unimportedMatchingDeviceSeeds.length > 0 ? (
                    <Button
                      size="sm"
                      variant="secondary"
                      loading={seedImportBusyPath === '__device_seeds__'}
                      disabled={seedImportBusyPath !== null}
                      onClick={() => void handleImportCandidateSeedsBatch(unimportedMatchingDeviceSeeds, '__device_seeds__')}
                    >
                      {locale === 'zh' ? '导入本设备默认示例数据' : 'Import default seed data'}
                    </Button>
                  ) : null}
                </div>
              </div>
            </>
          ) : null}
        </div>

        {/* 选项卡 2: 经济参数 */}
        <div
          id="mp-device-sidebar-panel-economics"
          role="tabpanel"
          aria-labelledby="mp-device-sidebar-tab-economics"
          hidden={activeTab !== 'economics'}
        >
          {device.kind === 'existing' ? (
            <div className="mp-source" style={{ marginBottom: '10px', display: 'flex', flexDirection: 'column', gap: '6px' }}>
              {seedImportErr ? <Alert variant="error" title={seedImportErr} /> : null}
              <div className="ies-flex" style={{ gap: '8px', flexWrap: 'wrap', alignItems: 'center' }}>
                <Link className="ies-link" to={`/projects/${projectId}/data`} style={{ fontSize: 'var(--ies-fs-xs)' }}>
                  {locale === 'zh' ? '去数据管理生成 / 上传价格数据 →' : 'Generate or upload price series in Data →'}
                </Link>
                {unimportedMatchingPriceSeeds.length > 0 ? (
                  <Button
                    size="sm"
                    variant="secondary"
                    loading={seedImportBusyPath === '__price_seeds__'}
                    disabled={seedImportBusyPath !== null}
                    onClick={() => void handleImportCandidateSeedsBatch(unimportedMatchingPriceSeeds, '__price_seeds__')}
                  >
                    {locale === 'zh' ? '导入默认示例电价/气价' : 'Import default price seeds'}
                  </Button>
                ) : null}
              </div>
            </div>
          ) : null}
          <DeviceEconomicsEditor
            deviceId={device.id}
            deviceKind={device.kind}
            currency={currency}
            projectHorizonSteps={projectHorizonSteps}
            ports={interfaceEntries.map(([name, spec]) => ({
              name,
              direction: spec.type,
              carrier: spec.carrier,
              unit: spec.unit ?? null,
              connected: connectedPorts.has(name),
            }))}
            propertyNames={propertyNames}
            economics={device.economics}
            taxCategories={taxCategories}
            defaultTaxCategories={defaultTaxCategories}
            taxCategoriesState={taxCategoriesState}
            taxCategoriesError={taxCategoriesError}
            onRetryTaxCategories={onRetryTaxCategories}
            priceSeriesOptions={priceSeriesOptions}
            priceSeriesState={datasetVersionsState}
            onRetryPriceSeries={() => setDatasetVersionsReload((n) => n + 1)}
            embeddedInTab
            onDirtyChange={setEconDirty}
            onSave={onSaveEconomics}
          />
        </div>

        {/* 选项卡 3: 高级（端口与方程，默认只读锁定） */}
        <div
          id="mp-device-sidebar-panel-advanced"
          role="tabpanel"
          aria-labelledby="mp-device-sidebar-tab-advanced"
          hidden={activeTab !== 'advanced'}
        >
          <div style={{ marginBottom: '12px' }}>
            <Alert variant={advUnlocked ? 'warning' : 'info'}>
              <div className="ies-flex" style={{ justifyContent: 'space-between', alignItems: 'center', gap: '8px' }}>
                <span>{lt('sidebar.adv_locked_note')}</span>
                <Button
                  size="sm"
                  variant={advUnlocked ? 'secondary' : 'primary'}
                  data-testid="mp-advanced-unlock"
                  onClick={() => setAdvUnlocked((v) => !v)}
                >
                  {advUnlocked ? lt('sidebar.adv_lock') : lt('sidebar.adv_unlock')}
                </Button>
              </div>
            </Alert>
          </div>
          {advError ? (
            <div style={{ marginBottom: '12px' }}>
              <Alert variant="error" closable onClose={() => setAdvError(null)}>
                {advError}
              </Alert>
            </div>
          ) : null}
          {advSavedFlash ? (
            <div style={{ marginBottom: '12px' }}>
              <Alert variant="success" closable onClose={() => setAdvSavedFlash(false)}>
                {lt('sidebar.adv_saved')}
              </Alert>
            </div>
          ) : null}
          <FormField label={lt('sidebar.adv_interfaces_label')} htmlFor="mp-adv-interfaces">
            <Textarea
              id="mp-adv-interfaces"
              className="mp-adv-textarea"
              readOnly={!advUnlocked}
              value={advInterfacesText}
              onChange={(e) => setAdvInterfacesText(e.target.value)}
            />
          </FormField>
          <FormField label={lt('sidebar.adv_equations_label')} htmlFor="mp-adv-equations">
            <Textarea
              id="mp-adv-equations"
              className="mp-adv-textarea"
              readOnly={!advUnlocked}
              value={advEquationsText}
              onChange={(e) => setAdvEquationsText(e.target.value)}
            />
          </FormField>
          {advUnlocked ? (
            <Button variant="primary" size="sm" loading={advSaving} onClick={() => void saveAdvanced()}>
              {lt('sidebar.adv_save')}
            </Button>
          ) : null}
        </div>
      </div>

      <footer className="mp-sidebar__footer">
        <div className="ies-flex" style={{ gap: '6px', flexWrap: 'wrap' }}>
          <Button variant="secondary" size="sm" data-testid="mp-duplicate-device" onClick={onDuplicate}>
            {lt('sidebar.duplicate')}
          </Button>
          <Button variant="secondary" size="sm" data-testid="mp-save-to-library" onClick={onSaveToLibrary}>
            {lt('sidebar.save_lib')}
          </Button>
        </div>
        <Button
          variant="danger"
          size="sm"
          onClick={() => {
            if (!armed) {
              setArmed(true)
              window.setTimeout(() => setArmed(false), 3000)
              return
            }
            onDelete()
          }}
        >
          <Icon name="trash" size={13} />
          {armed ? `${t('ies.common.confirm')}?` : t('ies.modeling.delete_device')}
        </Button>
      </footer>
    </section>
  )
}

function lastErrorHint(locale: 'zh' | 'en'): string {
  return locale === 'zh' ? '后端校验未通过，请检查顶部错误提示。' : 'Save failed; see error banner above.'
}

function propertyDraftsOf(properties: Record<string, DevicePropertySpec>): Record<string, string> {
  const out: Record<string, string> = {}
  for (const [key, spec] of Object.entries(properties)) {
    if (!spec || spec.value === null || spec.value === undefined) continue
    out[key] = String(spec.value)
  }
  return out
}

function DiagnosticsPanel({
  diagnostics,
  error,
  busy,
  onRun,
  onLocate,
  onClose,
}: {
  diagnostics: Diagnostic[]
  error: string | null
  busy: boolean
  onRun: () => void
  onLocate: (diag: Diagnostic) => void
  onClose: () => void
}) {
  const { t } = useI18n()
  return (
    <section className="mp-diagnostics" aria-label={lt('diag.title')}>
      <header className="mp-diagnostics__head">
        <h3 className="mp-diagnostics__title">
          {lt('diag.title')} {diagnostics.length > 0 ? `(${lt('diag.count', { count: diagnostics.length })})` : ''}
        </h3>
        <div className="ies-flex" style={{ gap: 'var(--ies-space-1)' }}>
          <IconButton aria-label={lt('diag.locate')} size="sm" onClick={onRun} disabled={busy} title={t('ies.modeling.graph_validate')}>
            <Icon name="check" size={13} />
          </IconButton>
          <IconButton aria-label={t('ies.common.close')} size="sm" onClick={onClose}>
            <Icon name="cross" size={13} />
          </IconButton>
        </div>
      </header>
      <div className="mp-diagnostics__list">
        {busy ? <Spinner size="md" /> : null}
        {!busy && error ? <p className="mp-diagnostics__empty">{error}</p> : null}
        {!busy && !error && diagnostics.length === 0 ? <p className="mp-diagnostics__empty">{lt('diag.empty')}</p> : null}
        {!busy &&
          diagnostics.map((diag, index) => (
            <div key={diag.code + index} className="mp-diagnostic">
              <div className="mp-diagnostic__head">
                <SeverityBadge severity={diag.severity} />
                <span className="mp-diagnostic__code">{diag.code}</span>
              </div>
              <div className="mp-diagnostic__msg">{translateDiagnostic(diag)}</div>
              {diag.location && diag.location.object_id !== null ? (
                <div className="mp-diagnostic__head" style={{ marginTop: 'var(--ies-space-1)' }}>
                  <Button variant="ghost" size="sm" onClick={() => onLocate(diag)}>
                    {lt('diag.locate')}
                  </Button>
                </div>
              ) : null}
            </div>
          ))}
      </div>
    </section>
  )
}

function incompatMessage(
  reason: ReturnType<typeof checkConnection>['reason'],
  fromDevice: LocalDevice,
  fromPort: PortDef,
  toDevice: LocalDevice,
  toPort: PortDef,
  labelOf: (carrier: LocalConnection['carrier']) => string,
): string {
  switch (reason) {
    case 'type':
      return lt('conn.incompatible_type', { a: labelOf(fromPort.carrier), b: labelOf(toPort.carrier) })
    case 'direction':
      return lt('conn.incompatible_direction', {
        a: `${fromDevice.name}(${lt(`port.direction_${fromPort.direction}`)})`,
        b: `${toDevice.name}(${lt(`port.direction_${toPort.direction}`)})`,
      })
    case 'same_device':
      return lt('conn.incompatible_same_device')
    case 'duplicate':
      return lt('conn.incompatible_duplicate')
    default:
      return lt('conn.incompatible_direction', { a: '?', b: '?' })
  }
}
