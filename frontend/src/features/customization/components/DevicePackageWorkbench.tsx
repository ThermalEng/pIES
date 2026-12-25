/**
 * 1.9.0 设备包编辑器工作台：将设备定义、发布信息、数据序列 CSV、配图与双语文档整合为单一 `.device.zip` 工程制品。
 */

import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import type { CSSProperties, ReactNode } from 'react'
import { parse as parseYaml, stringify as stringifyYaml } from 'yaml'

import { SafeMarkdown } from '../../../components/SafeMarkdown'
import {
  Alert,
  Badge,
  Button,
  Card,
  Dialog,
  EmptyState,
  FormField,
  Input,
  Select,
  Tabs,
  Textarea,
} from '../../../components/ui'
import { errorMessage, useI18n } from '../../../i18n'
import { pt } from '../../../i18n/pageMessages'
import { buildYamlSkeleton, isValidDeviceId } from '../../modeling'
import {
  filterSizingPropertyNames,
  renameAnnualSeriesYear,
} from '../../modeling/components/DeviceEconomicsEditor'
import { downloadBlob } from '../../../shared/download'
import {
  deriveAnnualConstantUnitCostUnit,
  deriveInterfaceFlowUnitCostUnit,
  deriveLinearUnitCostUnit,
} from '../../../shared/units'
import type { DeviceCategory, DeviceKind, DevicePropertyRole, DeviceTier } from '../../../types'
import {
  diagnosticsFromApiError,
  exportDeviceModelZip,
  importDevicePackage,
  validateDevicePackage,
} from '../api'
import type {
  DeviceModelValidateResponseDto,
  LocalArtifactDto,
  ModelDiagnosticDto,
} from '../contracts'
import {
  MAX_PACKAGE_MEDIA_FILES,
  buildDevicePackageZip,
  createEmptyDevicePackageDraft,
  derivePublicPublisherFromDeviceId,
  inferMediaType,
  normalizeAssetPath,
  readDevicePackageZip,
} from '../devicePackageZip'
import type { DevicePackageDraft } from '../devicePackageZip'
import {
  editEngineeringText,
  parseDeviceFormFromText,
  patchDeviceFormInText,
} from '../mappers'
import type { DeviceBasicFormState } from '../mappers'

export interface DevicePackageWorkbenchProps {
  draft: DevicePackageDraft
  onChangeDraft: (updater: (prev: DevicePackageDraft) => DevicePackageDraft) => void
  localDevices: LocalArtifactDto[]
  canSubmitToMarket: boolean
  onImportedLocal: (created: LocalArtifactDto) => Promise<void> | void
  onOpenSubmitMarket: () => void
  renderDiagnostics: (diagnostics: ModelDiagnosticDto[]) => ReactNode
}

type WorkbenchSection = 'device' | 'meta' | 'media' | 'docs' | 'changelog'
type DeviceSubTab = 'params' | 'ports' | 'equations' | 'economics'
type DocLangTab = 'zh' | 'en'

const DEVICE_CATEGORIES: readonly DeviceCategory[] = [
  'generation',
  'conversion',
  'storage',
  'boundary',
  'load',
  'network',
]

const SUPPORTED_ECON_CURRENCIES = ['CNY', 'USD', 'EUR', 'JPY', 'GBP'] as const
const COMMON_ECON_REGIONS = ['CN-Mainland', 'US', 'EU', 'JP', 'GB'] as const
const REGION_CODE_RE = /^[A-Z]{2}(?:-[A-Za-z0-9]+)?$/

function isValidRegionCode(code: string): boolean {
  return REGION_CODE_RE.test(code) && code !== 'CUSTOM'
}

function isPriceBasis(value: unknown): value is 'tax_inclusive' | 'tax_exclusive' {
  return value === 'tax_inclusive' || value === 'tax_exclusive'
}

function extractCurrencyFromUnit(unit: unknown): string | null {
  if (typeof unit !== 'string') return null
  const m = unit.trim().match(/^(CNY|USD|EUR|JPY|GBP)\b/)
  return m ? m[1] : null
}

function inferCurrencyFromEconomics(econ: Record<string, unknown>): string | null {
  const construction = Array.isArray(econ.construction) ? econ.construction : []
  for (const item of construction) {
    if (!item || typeof item !== 'object') continue
    const rec = item as Record<string, unknown>
    const fixed = rec.fixed && typeof rec.fixed === 'object' ? (rec.fixed as Record<string, unknown>) : null
    const fixedCur = extractCurrencyFromUnit(fixed?.unit)
    if (fixedCur) return fixedCur
    const linear = Array.isArray(rec.linear) ? rec.linear : []
    for (const fac of linear) {
      if (!fac || typeof fac !== 'object') continue
      const uc = (fac as Record<string, unknown>).unit_cost
      const ucCur = uc && typeof uc === 'object' ? extractCurrencyFromUnit((uc as Record<string, unknown>).unit) : null
      if (ucCur) return ucCur
    }
  }
  const maintenance = Array.isArray(econ.maintenance) ? econ.maintenance : []
  for (const m of maintenance) {
    if (!m || typeof m !== 'object') continue
    const rec = m as Record<string, unknown>
    const uc = rec.unit_cost
    const ucCur = uc && typeof uc === 'object' ? extractCurrencyFromUnit((uc as Record<string, unknown>).unit) : null
    if (ucCur) return ucCur
    const sched = rec.schedule
    if (sched && typeof sched === 'object' && !Array.isArray(sched)) {
      for (const atom of Object.values(sched as Record<string, unknown>)) {
        if (!atom || typeof atom !== 'object') continue
        const sCur = extractCurrencyFromUnit((atom as Record<string, unknown>).unit)
        if (sCur) return sCur
      }
    }
  }
  if (econ.energy_tariffs && typeof econ.energy_tariffs === 'object' && !Array.isArray(econ.energy_tariffs)) {
    for (const tf of Object.values(econ.energy_tariffs as Record<string, unknown>)) {
      if (!tf || typeof tf !== 'object') continue
      const pricing = (tf as Record<string, unknown>).pricing
      if (!pricing || typeof pricing !== 'object') continue
      const val = (pricing as Record<string, unknown>).value
      const valCur = val && typeof val === 'object' ? extractCurrencyFromUnit((val as Record<string, unknown>).unit) : null
      if (valCur) return valCur
    }
  }
  return null
}

function categoryLabel(cat: DeviceCategory, zh: boolean): string {
  const map: Record<DeviceCategory, [string, string]> = {
    generation: ['能量生产 (generation)', 'Generation'],
    conversion: ['能量转换 (conversion)', 'Conversion'],
    storage: ['能量存储 (storage)', 'Storage'],
    boundary: ['外部边界 (boundary)', 'Boundary'],
    load: ['终端负荷 (load)', 'Load'],
    network: ['传输网络 (network)', 'Network'],
  }
  return zh ? map[cat][0] : map[cat][1]
}

function parseDocRecord(yamlText: string): Record<string, unknown> | null {
  try {
    const parsed = parseYaml(yamlText) as unknown
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) return null
    return { ...(parsed as Record<string, unknown>) }
  } catch {
    return null
  }
}

function WorkbenchAnnualSeriesSchedule({
  itemIdx,
  schedule,
  defaultUnit,
  zh,
  onChange,
}: {
  itemIdx: number
  schedule: Record<string, unknown>
  defaultUnit: string
  zh: boolean
  onChange: (nextSchedule: Record<string, { value: string; unit: string }>) => void
}) {
  const [yearDrafts, setYearDrafts] = useState<Record<string, string>>({})
  const [conflictYear, setConflictYear] = useState<string | null>(null)

  const normalizedSchedule = useMemo(() => {
    const out: Record<string, { value: string; unit: string }> = {}
    for (const [yr, rawAtom] of Object.entries(schedule)) {
      const atom =
        rawAtom && typeof rawAtom === 'object' && !Array.isArray(rawAtom)
          ? (rawAtom as Record<string, unknown>)
          : {}
      out[yr] = {
        value: String(atom.value ?? ''),
        unit: String(atom.unit ?? defaultUnit),
      }
    }
    return out
  }, [schedule, defaultUnit])

  useEffect(() => {
    setYearDrafts((prev) => {
      const next: Record<string, string> = {}
      for (const k of Object.keys(prev)) {
        if (Object.prototype.hasOwnProperty.call(normalizedSchedule, k)) next[k] = prev[k]
      }
      return next
    })
  }, [normalizedSchedule])

  const commitYearRename = (yr: string) => {
    const raw = yearDrafts[yr]
    if (raw === undefined) return
    const result = renameAnnualSeriesYear(normalizedSchedule, yr, raw)
    if (!result.ok) {
      if (result.reason === 'duplicate') {
        setConflictYear(result.conflictYear ?? raw.trim())
      }
      setYearDrafts((prev) => {
        const copy = { ...prev }
        delete copy[yr]
        return copy
      })
      return
    }
    setConflictYear(null)
    setYearDrafts((prev) => {
      const copy = { ...prev }
      delete copy[yr]
      return copy
    })
    if (result.schedule !== normalizedSchedule) onChange(result.schedule)
  }

  return (
    <div className="ies-stack" style={{ gap: '6px' }}>
      {conflictYear ? (
        <Alert variant="error" closable onClose={() => setConflictYear(null)}>
          {zh
            ? `运营年 ${conflictYear} 已存在，已保留原记录，请修改为其他年份或先删除冲突年份。`
            : `Operating year ${conflictYear} already exists; existing entry preserved. Use another year or remove the conflicting entry first.`}
        </Alert>
      ) : null}
      {Object.entries(normalizedSchedule).map(([yr, atom]) => (
        <div key={yr} className="ies-form-row" style={{ gap: '8px', alignItems: 'center' }}>
          <Input
            aria-label={`maintenance[${itemIdx}].year[${yr}]`}
            value={yearDrafts[yr] ?? yr}
            style={{ width: '64px' }}
            onChange={(e) => {
              setConflictYear(null)
              setYearDrafts((prev) => ({ ...prev, [yr]: e.target.value }))
            }}
            onBlur={() => commitYearRename(yr)}
            onKeyDown={(e) => {
              if (e.key === 'Enter') {
                e.preventDefault()
                commitYearRename(yr)
              }
            }}
          />
          <Input
            aria-label={`maintenance[${itemIdx}].schedule[${yr}].value`}
            value={atom.value}
            style={{ width: '100px' }}
            onChange={(e) =>
              onChange({
                ...normalizedSchedule,
                [yr]: { ...atom, value: e.target.value },
              })
            }
          />
          <Input
            aria-label={`maintenance[${itemIdx}].schedule[${yr}].unit`}
            value={atom.unit}
            placeholder={defaultUnit}
            style={{ width: '120px' }}
            onChange={(e) =>
              onChange({
                ...normalizedSchedule,
                [yr]: { ...atom, unit: e.target.value },
              })
            }
          />
          <Button
            size="sm"
            variant="ghost"
            aria-label={`remove maintenance[${itemIdx}].year[${yr}]`}
            onClick={() => {
              setConflictYear(null)
              const next = { ...normalizedSchedule }
              delete next[yr]
              onChange(next)
            }}
          >
            ×
          </Button>
        </div>
      ))}
      <div>
        <Button
          size="sm"
          variant="ghost"
          onClick={() => {
            setConflictYear(null)
            const yrs = Object.keys(normalizedSchedule).map(Number).filter(Number.isFinite)
            const nextYr = String(yrs.length > 0 ? Math.max(...yrs) + 1 : 1)
            onChange({
              ...normalizedSchedule,
              [nextYr]: { value: '0', unit: defaultUnit },
            })
          }}
        >
          + {zh ? '添加运营年' : 'Add year'}
        </Button>
      </div>
    </div>
  )
}

export function DevicePackageWorkbench({
  draft,
  onChangeDraft,
  localDevices,
  canSubmitToMarket,
  onImportedLocal,
  onOpenSubmitMarket,
  renderDiagnostics,
}: DevicePackageWorkbenchProps) {
  const { locale } = useI18n()
  const zh = locale === 'zh'

  const [section, setSection] = useState<WorkbenchSection>('device')
  const [yamlMode, setYamlMode] = useState(false)
  const [subTab, setSubTab] = useState<DeviceSubTab>('params')
  const [docLang, setDocLang] = useState<DocLangTab>(zh ? 'zh' : 'en')
  const [docPreview, setDocPreview] = useState(false)
  const [changelogLang, setChangelogLang] = useState<DocLangTab>(zh ? 'zh' : 'en')
  const [changelogPreview, setChangelogPreview] = useState(false)

  const [libraryOpen, setLibraryOpen] = useState(false)
  const [librarySearch, setLibrarySearch] = useState('')
  const [libraryLoadingId, setLibraryLoadingId] = useState<number | null>(null)
  const [econRawOpen, setEconRawOpen] = useState(false)
  const [econRawText, setEconRawText] = useState('')
  const [econRawErr, setEconRawErr] = useState<string | null>(null)

  const [busy, setBusy] = useState(false)
  const [actionError, setActionError] = useState<string | null>(null)
  const [actionOk, setActionOk] = useState<string | null>(null)
  const [validateInfo, setValidateInfo] = useState<DeviceModelValidateResponseDto | null>(null)
  const [diagnostics, setDiagnostics] = useState<ModelDiagnosticDto[]>([])

  const importInputRef = useRef<HTMLInputElement | null>(null)
  const mediaInputRef = useRef<HTMLInputElement | null>(null)
  const draftRef = useRef(draft)
  draftRef.current = draft

  const clearValidationState = useCallback(() => {
    setValidateInfo(null)
    setDiagnostics([])
    setActionError(null)
    setActionOk(null)
  }, [])

  const deviceForm: DeviceBasicFormState = useMemo(
    () => parseDeviceFormFromText(draft.yamlText),
    [draft.yamlText],
  )

  const docRecord = useMemo(() => parseDocRecord(draft.yamlText), [draft.yamlText])

  const mutateYamlDoc = useCallback(
    (mutator: (doc: Record<string, unknown>) => void) => {
      onChangeDraft((prev) => {
        const parsed = parseDocRecord(prev.yamlText)
        if (!parsed) return prev
        mutator(parsed)
        return { ...prev, yamlText: stringifyYaml(parsed, { lineWidth: 0 }) }
      })
      clearValidationState()
    },
    [clearValidationState, onChangeDraft],
  )

  const updateDeviceForm = useCallback(
    (patch: Partial<Omit<DeviceBasicFormState, 'valid'>>) => {
      onChangeDraft((prev) => ({ ...prev, yamlText: patchDeviceFormInText(prev.yamlText, patch) }))
      clearValidationState()
    },
    [clearValidationState, onChangeDraft],
  )

  // Managed Object URLs for media thumbnails and SafeMarkdown image preview
  const [mediaUrls, setMediaUrls] = useState<Record<string, string>>({})
  useEffect(() => {
    const next: Record<string, string> = {}
    for (const mf of draft.mediaFiles) {
      const copy = new Uint8Array(mf.bytes.byteLength)
      copy.set(mf.bytes)
      const blob = new Blob([copy], { type: mf.mediaType || inferMediaType(mf.path) })
      next[mf.path] = URL.createObjectURL(blob)
    }
    setMediaUrls(next)
    return () => {
      for (const u of Object.values(next)) URL.revokeObjectURL(u)
    }
  }, [draft.mediaFiles])

  const resolveLocalMarkdownImage = useCallback(
    (rawSrc: string): string | null => {
      const cleaned = rawSrc.trim().replace(/^\.\//, '')
      if (mediaUrls[cleaned]) return mediaUrls[cleaned]!
      const withPrefix = cleaned.startsWith('assets/') ? cleaned : `assets/${cleaned}`
      if (mediaUrls[withPrefix]) return mediaUrls[withPrefix]!
      if (/^https?:\/\//i.test(cleaned)) return cleaned
      return null
    },
    [mediaUrls],
  )

  const [activeRelIdx, setActiveRelIdx] = useState<number | null>(null)
  const relInputRefs = useRef<Record<number, HTMLInputElement | null>>({})

  const allocateUniquePkgId = (prefix: string, existing: Array<unknown>): string => {
    const taken = new Set<string>()
    for (const v of existing) {
      if (typeof v === 'string' && v.trim()) taken.add(v.trim())
    }
    let n = 1
    while (taken.has(`${prefix}${n}`)) n += 1
    return `${prefix}${n}`
  }

  const maintenanceKindLabel = (kind: unknown): string => {
    if (kind === 'annual_constant') return zh ? '年度固定维护' : 'Annual fixed O&M'
    if (kind === 'annual_series') return zh ? '指定年大修维护' : 'Scheduled overhaul'
    if (kind === 'interface_flow') return zh ? '按流量变动维护' : 'Flow-based O&M'
    return zh ? '维护费' : 'Maintenance'
  }

  const insertTokenIntoRelation = (token: string) => {
    if (eqRelations.length === 0) return
    const targetIdx =
      activeRelIdx !== null && activeRelIdx >= 0 && activeRelIdx < eqRelations.length
        ? activeRelIdx
        : eqRelations.length - 1
    const curExpr = typeof eqRelations[targetIdx]?.expression === 'string'
      ? String(eqRelations[targetIdx].expression)
      : ''
    const el = relInputRefs.current[targetIdx]
    const start = el && typeof el.selectionStart === 'number' ? el.selectionStart : curExpr.length
    const end = el && typeof el.selectionEnd === 'number' ? el.selectionEnd : curExpr.length
    const before = curExpr.slice(0, start)
    const after = curExpr.slice(end)
    const needLeftSpace = before.length > 0 && !/[\s(+\-*/=<>]$/.test(before)
    const needRightSpace = after.length > 0 && !/^[\s)+\-*/=<>]/.test(after)
    const inserted = `${needLeftSpace ? ' ' : ''}${token}${needRightSpace ? ' ' : ''}`
    const nextExpr = `${before}${inserted}${after}`
    const nextCaret = before.length + inserted.length
    mutateYamlDoc((doc) => {
      const eq = { ...((doc.equations as Record<string, unknown>) ?? {}) }
      const rels = [...((eq.relations as Array<Record<string, unknown>>) ?? [])]
      if (!rels[targetIdx]) return
      rels[targetIdx] = { ...rels[targetIdx], expression: nextExpr }
      eq.relations = rels
      doc.equations = eq
    })
    requestAnimationFrame(() => {
      const input = relInputRefs.current[targetIdx]
      if (input) {
        input.focus()
        try {
          input.setSelectionRange(nextCaret, nextCaret)
        } catch {
          // ignore selection error on unsupported input
        }
      }
    })
  }

  // Equations & predefined & economics projections from docRecord
  const eqSection = (docRecord?.equations && typeof docRecord.equations === 'object' && !Array.isArray(docRecord.equations))
    ? (docRecord.equations as Record<string, unknown>)
    : {}
  const eqVarsObj = (eqSection.variables && typeof eqSection.variables === 'object' && !Array.isArray(eqSection.variables))
    ? (eqSection.variables as Record<string, Record<string, unknown>>)
    : {}
  const eqRelations = Array.isArray(eqSection.relations)
    ? (eqSection.relations as Array<Record<string, unknown>>)
    : []
  const predefinedObj = (docRecord?.predefined_interfaces && typeof docRecord.predefined_interfaces === 'object' && !Array.isArray(docRecord.predefined_interfaces))
    ? (docRecord.predefined_interfaces as Record<string, Record<string, unknown>>)
    : {}
  const regionalEconomicsMap = (docRecord?.regional_economics && typeof docRecord.regional_economics === 'object' && !Array.isArray(docRecord.regional_economics))
    ? (docRecord.regional_economics as Record<string, Record<string, unknown>>)
    : null
  const regionalRegionKeys = regionalEconomicsMap ? Object.keys(regionalEconomicsMap) : []
  const isRegionalEcon = true
  const [activeEconRegion, setActiveEconRegion] = useState<string>('')
  const [newEconRegion, setNewEconRegion] = useState<string>('')
  const [newEconRegionErr, setNewEconRegionErr] = useState<string | null>(null)
  const [econCurrencyOverride, setEconCurrencyOverride] = useState<string | null>(null)
  const effectiveEconRegion =
    activeEconRegion && regionalEconomicsMap && Object.prototype.hasOwnProperty.call(regionalEconomicsMap, activeEconRegion)
      ? activeEconRegion
      : (regionalRegionKeys[0] ?? 'CN-Mainland')
  const activeEconObj: Record<string, unknown> =
    effectiveEconRegion && regionalEconomicsMap?.[effectiveEconRegion] && typeof regionalEconomicsMap[effectiveEconRegion] === 'object' && !Array.isArray(regionalEconomicsMap[effectiveEconRegion])
      ? regionalEconomicsMap[effectiveEconRegion]
      : {}
  const activeCurrency = econCurrencyOverride ?? inferCurrencyFromEconomics(activeEconObj) ?? 'CNY'

  const predefinedPorts = useMemo(
    () => deviceForm.interfaces.filter((row) => row.type === 'predefined'),
    [deviceForm.interfaces],
  )
  const tariffPorts = useMemo(
    () => deviceForm.interfaces.filter((row) => row.type === 'in' || row.type === 'out'),
    [deviceForm.interfaces],
  )
  const billingProperties = useMemo(() => {
    const rawProps =
      docRecord?.properties && typeof docRecord.properties === 'object' && !Array.isArray(docRecord.properties)
        ? (docRecord.properties as Record<string, Record<string, unknown>>)
        : null
    const options = deviceForm.properties.map((p) => {
      const hasRaw = rawProps !== null && Object.prototype.hasOwnProperty.call(rawProps, p.name)
      const rawVal = hasRaw ? rawProps[p.name]?.value : undefined
      const isNumeric = hasRaw
        ? rawVal === null || rawVal === undefined || typeof rawVal === 'number'
        : p.value.trim() === '' || Number.isFinite(Number(p.value.trim()))
      return { name: p.name, role: p.role, isNumeric }
    })
    const allowed = new Set(
      filterSizingPropertyNames(
        deviceForm.properties.map((p) => p.name),
        options,
      ),
    )
    return deviceForm.properties.filter((p) => allowed.has(p.name))
  }, [deviceForm.properties, docRecord])

  useEffect(() => {
    if (econRawOpen) {
      setEconRawText(
        regionalEconomicsMap && Object.keys(regionalEconomicsMap).length > 0
          ? stringifyYaml(regionalEconomicsMap, { lineWidth: 0 })
          : '',
      )
      setEconRawErr(null)
    }
  }, [econRawOpen]) // eslint-disable-line react-hooks/exhaustive-deps

  // Source handlers
  const handleNewPrototype = () => {
    onChangeDraft(() => createEmptyDevicePackageDraft(buildYamlSkeleton()))
    clearValidationState()
    setSection('device')
  }

  const handleImportFileChange = async (file: File | null) => {
    if (!file) return
    clearValidationState()
    if (file.name.toLowerCase().endsWith('.zip')) {
      setBusy(true)
      try {
        const valRes = await validateDevicePackage(file)
        if (!valRes.valid) {
          setValidateInfo(valRes)
          setDiagnostics(valRes.diagnostics ?? [])
          setActionError(pt('ies.custom.validation_failed'))
          return
        }
        const buf = await file.arrayBuffer()
        const loaded = await readDevicePackageZip(buf)
        onChangeDraft(() => loaded)
        setValidateInfo(valRes)
        setDiagnostics(valRes.diagnostics ?? [])
        setActionOk(zh ? `已载入设备包：${file.name}` : `Loaded package: ${file.name}`)
      } catch (err) {
        const diags = diagnosticsFromApiError(err)
        if (diags.length > 0) setDiagnostics(diags)
        setActionError(errorMessage(err))
      } finally {
        setBusy(false)
      }
      return
    }
    try {
      const txt = await file.text()
      const empty = createEmptyDevicePackageDraft(txt)
      onChangeDraft(() => empty)
      setActionOk(zh ? `已载入 YAML 定义：${file.name}` : `Loaded YAML: ${file.name}`)
    } catch (err) {
      setActionError(errorMessage(err))
    }
  }

  const handlePickFromLibrary = async (art: LocalArtifactDto) => {
    setLibraryLoadingId(art.id)
    clearValidationState()
    try {
      const blob = await exportDeviceModelZip(art.id)
      const loaded = await readDevicePackageZip(await blob.arrayBuffer())
      const nextRev = (Number.parseInt(art.version, 10) || 1) + 1
      onChangeDraft(() => ({
        ...loaded,
        meta: { ...loaded.meta, revision: nextRev },
      }))
      setLibraryOpen(false)
      setActionOk(
        zh
          ? `已从设备库载入 ${art.stable_id}（建议修订 r${nextRev}）`
          : `Loaded ${art.stable_id} from library (suggested r${nextRev})`,
      )
    } catch (err) {
      setActionError(errorMessage(err))
    } finally {
      setLibraryLoadingId(null)
    }
  }

  const buildCurrentZipFile = useCallback(() => {
    const packed = buildDevicePackageZip(draft)
    const copy = new Uint8Array(packed.zipBytes.byteLength)
    copy.set(packed.zipBytes)
    const file = new File([copy], packed.filename, { type: 'application/zip' })
    return { packed, file }
  }, [draft])

  const handleValidatePackage = async () => {
    setBusy(true)
    setActionError(null)
    setActionOk(null)
    setValidateInfo(null)
    setDiagnostics([])
    try {
      const { file } = buildCurrentZipFile()
      const res = await validateDevicePackage(file)
      setValidateInfo(res)
      setDiagnostics(res.diagnostics ?? [])
      if (!res.valid) {
        setActionError(pt('ies.custom.validation_failed'))
      }
    } catch (err) {
      const diags = diagnosticsFromApiError(err)
      if (diags.length > 0) setDiagnostics(diags)
      setActionError(errorMessage(err))
    } finally {
      setBusy(false)
    }
  }

  const handleSaveToLibrary = async () => {
    setBusy(true)
    setActionError(null)
    setActionOk(null)
    setDiagnostics([])
    try {
      const { file } = buildCurrentZipFile()
      const created = await importDevicePackage({
        file,
        source_origin: 'local_upload',
      })
      setActionOk(pt('ies.eco.import_ok', { id: created.stable_id, status: created.approval_status }))
      await onImportedLocal(created)
    } catch (err) {
      const diags = diagnosticsFromApiError(err)
      if (diags.length > 0) setDiagnostics(diags)
      setActionError(errorMessage(err))
    } finally {
      setBusy(false)
    }
  }

  const handleExportZip = () => {
    clearValidationState()
    const { packed } = buildCurrentZipFile()
    const copy = new Uint8Array(packed.zipBytes.byteLength)
    copy.set(packed.zipBytes)
    downloadBlob(new Blob([copy], { type: 'application/zip' }), packed.filename)
  }

  const handleUploadMediaFiles = async (files: FileList | null) => {
    if (!files || files.length === 0) return
    clearValidationState()
    const existingPaths = new Set(draftRef.current.mediaFiles.map((m) => m.path))
    const currentCount = draftRef.current.mediaFiles.length
    const accepted: Array<{ path: string; bytes: Uint8Array; mediaType: string }> = []
    const duplicates: string[] = []
    const overflowed: string[] = []
    for (const f of Array.from(files)) {
      const path = normalizeAssetPath(f.name)
      if (existingPaths.has(path)) {
        duplicates.push(path)
        continue
      }
      if (currentCount + accepted.length >= MAX_PACKAGE_MEDIA_FILES) {
        overflowed.push(path)
        continue
      }
      existingPaths.add(path)
      const bytes = new Uint8Array(await f.arrayBuffer())
      accepted.push({ path, bytes, mediaType: inferMediaType(path) })
    }
    if (accepted.length > 0) {
      onChangeDraft((prev) => ({
        ...prev,
        mediaFiles: [...prev.mediaFiles, ...accepted].sort((a, b) => a.path.localeCompare(b.path)),
      }))
    }
    const notices: string[] = []
    if (duplicates.length > 0) {
      notices.push(
        zh
          ? `存在同名配图，已跳过（如需替换请先移除原图）：${duplicates.join('、')}`
          : `Skipped duplicate media path(s): ${duplicates.join(', ')}`,
      )
    }
    if (overflowed.length > 0) {
      notices.push(
        zh
          ? `配图数量已达上限（最多 ${MAX_PACKAGE_MEDIA_FILES} 张），已忽略超出文件：${overflowed.join('、')}`
          : `Media limit reached (max ${MAX_PACKAGE_MEDIA_FILES}); ignored excess file(s): ${overflowed.join(', ')}`,
      )
    }
    if (notices.length > 0) {
      setActionError(notices.join(zh ? '；' : '; '))
    }
  }

  const yamlIdValid = !deviceForm.deviceId || isValidDeviceId(deviceForm.deviceId)
  const isUserNamespace = deviceForm.deviceId.startsWith('user.')
  const derivedPublisher = useMemo(
    () => derivePublicPublisherFromDeviceId(deviceForm.deviceId),
    [deviceForm.deviceId],
  )

  const filteredLibraryDevices = useMemo(() => {
    const q = librarySearch.trim().toLowerCase()
    return localDevices.filter((d) => {
      if (d.kind !== 'device_model') return false
      if (!q) return true
      const names = d.metadata?.names ?? {}
      return [d.stable_id, names['zh-CN'] ?? '', names['en-US'] ?? '', d.metadata?.category ?? '']
        .some((v) => String(v).toLowerCase().includes(q))
    })
  }, [librarySearch, localDevices])

  const navItems: Array<{ id: WorkbenchSection; label: string }> = [
    { id: 'device', label: pt('ies.eco.pkg_sec_device') },
    { id: 'meta', label: pt('ies.eco.pkg_sec_meta') },
    { id: 'media', label: `${pt('ies.eco.pkg_sec_media')} (${draft.mediaFiles.length})` },
    { id: 'docs', label: pt('ies.eco.pkg_sec_docs') },
    { id: 'changelog', label: pt('ies.eco.pkg_sec_changelog') },
  ]

  // Economics helpers for new vs existing (regional_economics only)
  const constructionItems = Array.isArray(activeEconObj.construction)
    ? (activeEconObj.construction as Array<Record<string, unknown>>)
    : []
  const maintenanceItems = Array.isArray(activeEconObj.maintenance)
    ? (activeEconObj.maintenance as Array<Record<string, unknown>>)
    : []
  const tariffsMap =
    activeEconObj.energy_tariffs && typeof activeEconObj.energy_tariffs === 'object' && !Array.isArray(activeEconObj.energy_tariffs)
      ? (activeEconObj.energy_tariffs as Record<string, Record<string, unknown>>)
      : {}

  const mutateActiveEcon = (mutator: (econ: Record<string, unknown>) => void) => {
    mutateYamlDoc((doc) => {
      const regMap =
        doc.regional_economics && typeof doc.regional_economics === 'object' && !Array.isArray(doc.regional_economics)
          ? { ...(doc.regional_economics as Record<string, Record<string, unknown>>) }
          : {}
      const regionKey = effectiveEconRegion || Object.keys(regMap)[0] || 'CN-Mainland'
      const econ = (regMap[regionKey] && typeof regMap[regionKey] === 'object' && !Array.isArray(regMap[regionKey]))
        ? { ...regMap[regionKey] }
        : { price_basis: 'tax_inclusive' }
      mutator(econ)
      if (!isPriceBasis(econ.price_basis)) {
        econ.price_basis = 'tax_inclusive'
      }
      regMap[regionKey] = econ
      doc.regional_economics = regMap
      delete doc.economics
    })
  }

  const applyRawEconomicsYaml = () => {
    setEconRawErr(null)
    if (!econRawText.trim()) {
      mutateYamlDoc((doc) => {
        delete doc.economics
        delete doc.regional_economics
      })
      return
    }
    try {
      const parsed = parseYaml(econRawText) as unknown
      if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
        setEconRawErr(
          zh ? 'regional_economics 必须是 YAML mapping 对象' : 'regional_economics must be a YAML mapping',
        )
        return
      }
      mutateYamlDoc((doc) => {
        doc.regional_economics = parsed
        delete doc.economics
      })
    } catch (err) {
      setEconRawErr(errorMessage(err))
    }
  }

  return (
    <Card
      title={pt('ies.eco.pkg_workbench_title')}
      actions={
        <div className="ies-flex ies-flex--wrap" style={{ gap: '8px' }}>
          <Button size="sm" variant="secondary" icon="plus" onClick={handleNewPrototype}>
            {pt('ies.eco.pkg_new')}
          </Button>
          <input
            ref={importInputRef}
            id="ies-eco-import-file"
            type="file"
            accept=".zip,.yaml,.yml"
            style={{ position: 'absolute', width: '1px', height: '1px', opacity: 0, pointerEvents: 'none' }}
            aria-label={pt('ies.eco.pkg_import')}
            onChange={(e) => {
              void handleImportFileChange(e.target.files?.[0] ?? null)
              e.target.value = ''
            }}
          />
          <Button
            size="sm"
            variant="secondary"
            icon="upload"
            onClick={() => importInputRef.current?.click()}
          >
            {pt('ies.eco.pkg_import')}
          </Button>
          <Button size="sm" variant="secondary" onClick={() => setLibraryOpen(true)}>
            {pt('ies.eco.pkg_pick_library')}
          </Button>
        </div>
      }
    >
      <div className="ies-pkg-workbench">
        <nav className="ies-pkg-workbench__nav" aria-label={pt('ies.eco.pkg_contents')}>
          <div className="ies-pkg-workbench__nav-title">{pt('ies.eco.pkg_contents')}</div>
          {navItems.map((item) => (
            <button
              key={item.id}
              type="button"
              data-pkg-section={item.id}
              className={`ies-pkg-workbench__nav-item${section === item.id ? ' is-active' : ''}`}
              aria-current={section === item.id ? 'page' : undefined}
              onClick={() => setSection(item.id)}
            >
              {item.label}
            </button>
          ))}
        </nav>

        <div className="ies-pkg-workbench__body">
          {/* 1. 设备定义 */}
          {section === 'device' ? (
            <div className="ies-stack">
              <div className="ies-flex" style={{ justifyContent: 'space-between' }}>
                <strong>{pt('ies.eco.pkg_sec_device')}</strong>
                <div className="ies-flex" style={{ gap: '8px' }}>
                  <Button
                    size="sm"
                    variant="secondary"
                    data-testid="pkg-toggle-yaml"
                    onClick={() => setYamlMode((v) => !v)}
                  >
                    {yamlMode ? pt('ies.eco.pkg_switch_form') : pt('ies.eco.pkg_switch_yaml')}
                  </Button>
                </div>
              </div>

              {yamlMode ? (
                <div className="ies-stack">
                  <Textarea
                    id="ies-custom-yaml"
                    className="ies-custom-editor__yaml"
                    value={draft.yamlText}
                    onChange={(e) => {
                      const val = e.target.value
                      onChangeDraft((prev) => ({ ...prev, yamlText: val }))
                      clearValidationState()
                    }}
                    rows={18}
                    aria-label={pt('ies.custom.yaml_label')}
                    spellCheck={false}
                  />
                  {!yamlIdValid ? <p className="ies-custom-warn">{pt('ies.custom.id_invalid')}</p> : null}
                </div>
              ) : !deviceForm.valid ? (
                <Alert variant="warning" title={zh ? '当前 YAML 语法不完整，请切到 YAML 模式修复' : 'Invalid YAML syntax; switch to YAML mode to fix'}>
                  <Button size="sm" variant="secondary" onClick={() => setYamlMode(true)}>
                    {pt('ies.eco.pkg_switch_yaml')}
                  </Button>
                </Alert>
              ) : (
                <div className="ies-stack">
                  {/* 设备基本信息 */}
                  <div className="ies-subblock">
                    <div className="ies-form-grid">
                      <FormField
                        label="device.id"
                        htmlFor="ies-device-form-id"
                        hint={
                          isUserNamespace
                            ? (zh ? '个人命名空间可本地使用，投稿公共市场时可一键转为公共发布包' : 'Personal namespace; rewritable at market submit time')
                            : (zh ? '格式：<publisher>.device.<slug>' : 'Format: <publisher>.device.<slug>')
                        }
                      >
                        <Input
                          id="ies-device-form-id"
                          value={deviceForm.deviceId}
                          invalid={!yamlIdValid}
                          onChange={(e) => updateDeviceForm({ deviceId: e.target.value })}
                        />
                      </FormField>
                      <FormField label={zh ? '中文名称 (names.zh-CN)' : 'Name (zh-CN)'} htmlFor="ies-device-form-zh">
                        <Input
                          id="ies-device-form-zh"
                          value={deviceForm.nameZh}
                          onChange={(e) => updateDeviceForm({ nameZh: e.target.value })}
                        />
                      </FormField>
                      <FormField label={zh ? '英文名称 (names.en-US)' : 'Name (en-US)'} htmlFor="ies-device-form-en">
                        <Input
                          id="ies-device-form-en"
                          value={deviceForm.nameEn}
                          onChange={(e) => updateDeviceForm({ nameEn: e.target.value })}
                        />
                      </FormField>
                      <FormField label={zh ? '设备分类 (category)' : 'Category'} htmlFor="ies-device-form-category">
                        <Select
                          id="ies-device-form-category"
                          value={deviceForm.category ?? 'conversion'}
                          onChange={(e) => updateDeviceForm({ category: e.target.value as DeviceCategory })}
                        >
                          {DEVICE_CATEGORIES.map((c) => (
                            <option key={c} value={c}>{categoryLabel(c, zh)}</option>
                          ))}
                        </Select>
                      </FormField>
                      <FormField label={zh ? '设备分层 (tier)' : 'Tier'} htmlFor="ies-device-form-tier">
                        <Select
                          id="ies-device-form-tier"
                          value={deviceForm.tier ?? 'generic'}
                          onChange={(e) => updateDeviceForm({ tier: e.target.value as DeviceTier })}
                        >
                          <option value="generic">{zh ? '通用基础 (generic)' : 'Generic (palette default)'}</option>
                          <option value="specialized">{zh ? '专有预制 (specialized)' : 'Specialized (library)'}</option>
                        </Select>
                      </FormField>
                      <FormField label={zh ? '默认资产属性 (asset_origin)' : 'Asset Origin'} htmlFor="ies-device-form-origin">
                        <Select
                          id="ies-device-form-origin"
                          value={deviceForm.assetOrigin ?? 'new'}
                          onChange={(e) => {
                            const nextOrigin = e.target.value as DeviceKind
                            mutateYamlDoc((doc) => {
                              doc.asset_origin = nextOrigin
                              delete doc.economics
                              delete doc.regional_economics
                            })
                          }}
                        >
                          <option value="new">{zh ? '新建设备 (new)' : 'New (capex/O&M)'}</option>
                          <option value="existing">{zh ? '存量/边界设备 (existing)' : 'Existing / Boundary (tariffs)'}</option>
                        </Select>
                      </FormField>
                      <FormField label={zh ? '标签 (tags，逗号分隔)' : 'Tags (comma-separated)'} htmlFor="ies-device-form-tags">
                        <Input
                          id="ies-device-form-tags"
                          value={(deviceForm.tags ?? []).join(', ')}
                          placeholder="heat_pump, hvac"
                          onChange={(e) =>
                            updateDeviceForm({
                              tags: e.target.value.split(',').map((t) => t.trim()).filter(Boolean),
                            })
                          }
                        />
                      </FormField>
                    </div>
                  </div>

                  {/* 设备细节子选项卡 */}
                  <Tabs<DeviceSubTab>
                    activeId={subTab}
                    ariaLabel={pt('ies.eco.pkg_sec_device')}
                    onChange={setSubTab}
                    items={[
                      { id: 'params', label: zh ? '物理参数' : 'Properties', badge: deviceForm.properties.length },
                      { id: 'ports', label: zh ? '端口定义' : 'Interfaces', badge: deviceForm.interfaces.length },
                      { id: 'equations', label: zh ? '技术方程' : 'Equations', badge: eqRelations.length },
                      { id: 'economics', label: zh ? '默认经济参数' : 'Economics' },
                    ]}
                  />

                  {/* 子选项卡 1: 物理参数 */}
                  {subTab === 'params' ? (
                    <div className="ies-stack--sm">
                      <div className="ies-flex" style={{ justifyContent: 'space-between' }}>
                        <span className="ies-text-secondary">
                          {zh ? '静态物理/铭牌参数（可留空）' : 'Static technical properties'}
                        </span>
                        <Button
                          size="sm"
                          variant="secondary"
                          onClick={() =>
                            updateDeviceForm({
                              properties: [
                                ...deviceForm.properties,
                                { name: `prop_${deviceForm.properties.length + 1}`, value: '1', unit: '1', min: '0', max: '' },
                              ],
                            })
                          }
                        >
                          + {pt('ies.eco.add_property')}
                        </Button>
                      </div>
                      {deviceForm.properties.map((row, idx) => (
                        <div key={idx} className="ies-form-row" style={{ flexWrap: 'wrap', gap: '6px', padding: '8px', border: '1px solid var(--ies-color-border)', borderRadius: '6px' }}>
                          <Input
                            value={row.name}
                            aria-label={`prop-name-${idx}`}
                            placeholder="id"
                            style={{ width: '130px' }}
                            onChange={(e) => {
                              const next = [...deviceForm.properties]
                              next[idx] = { ...row, name: e.target.value, previousName: row.name }
                              updateDeviceForm({ properties: next })
                            }}
                          />
                          <Input
                            value={row.value}
                            aria-label={`prop-value-${idx}`}
                            placeholder={zh ? '未设置(null)' : 'unset (null)'}
                            style={{ width: '96px' }}
                            onChange={(e) => {
                              const next = [...deviceForm.properties]
                              next[idx] = { ...row, value: e.target.value }
                              updateDeviceForm({ properties: next })
                            }}
                          />
                          <Input
                            value={row.unit}
                            aria-label={`prop-unit-${idx}`}
                            placeholder="unit"
                            style={{ width: '80px' }}
                            onChange={(e) => {
                              const next = [...deviceForm.properties]
                              next[idx] = { ...row, unit: e.target.value }
                              updateDeviceForm({ properties: next })
                            }}
                          />
                          <Input
                            value={row.min}
                            aria-label={`prop-min-${idx}`}
                            placeholder="min"
                            style={{ width: '72px' }}
                            onChange={(e) => {
                              const next = [...deviceForm.properties]
                              next[idx] = { ...row, min: e.target.value }
                              updateDeviceForm({ properties: next })
                            }}
                          />
                          <Input
                            value={row.max}
                            aria-label={`prop-max-${idx}`}
                            placeholder="max"
                            style={{ width: '72px' }}
                            onChange={(e) => {
                              const next = [...deviceForm.properties]
                              next[idx] = { ...row, max: e.target.value }
                              updateDeviceForm({ properties: next })
                            }}
                          />
                          <Select
                            value={row.role ?? ''}
                            aria-label={`prop-role-${idx}`}
                            style={{ width: '110px' }}
                            onChange={(e) => {
                              const next = [...deviceForm.properties]
                              const nextRole = e.target.value as DevicePropertyRole | ''
                              next[idx] = { ...row, role: nextRole || undefined }
                              updateDeviceForm({ properties: next })
                            }}
                          >
                            <option value="">{zh ? '角色: 未设' : 'Role: auto'}</option>
                            <option value="sizing">{zh ? 'sizing (规模)' : 'sizing'}</option>
                            <option value="technical">{zh ? 'technical (技术)' : 'technical'}</option>
                            <option value="constant">{zh ? 'constant (常数)' : 'constant'}</option>
                          </Select>
                          {(['label', 'description'] as const).map((field) => {
                            const language = zh ? 'zh-CN' : 'en-US'
                            const label = field === 'label'
                              ? (zh ? '显示名' : 'Display name')
                              : (zh ? '工程说明' : 'Description')
                            return (
                              <Input
                                key={field}
                                aria-label={`${row.name} ${label}`}
                                placeholder={label}
                                style={{ flex: '1 1 130px' }}
                                value={row.engineeringSemantics?.[field]?.[language] ?? ''}
                                onChange={(e) => {
                                  const next = [...deviceForm.properties]
                                  next[idx] = { ...row, engineeringSemantics: editEngineeringText(row.engineeringSemantics, field, language, e.target.value) }
                                  updateDeviceForm({ properties: next })
                                }}
                              />
                            )
                          })}
                          <Button
                            size="sm"
                            variant="danger-outline"
                            onClick={() => updateDeviceForm({ properties: deviceForm.properties.filter((_, i) => i !== idx) })}
                          >
                            {zh ? '删除' : 'Remove'}
                          </Button>
                        </div>
                      ))}
                    </div>
                  ) : null}

                  {/* 子选项卡 2: 端口定义 + 预定义数据绑定 */}
                  {subTab === 'ports' ? (
                    <div className="ies-stack">
                      <div className="ies-flex" style={{ justifyContent: 'space-between' }}>
                        <span className="ies-text-secondary">
                          {zh ? '五类端口定义（in / out / bidirectional / predefined / blind）' : 'Device interface ports'}
                        </span>
                        <Button
                          size="sm"
                          variant="secondary"
                          onClick={() =>
                            updateDeviceForm({
                              interfaces: [
                                ...deviceForm.interfaces,
                                { name: `port_${deviceForm.interfaces.length + 1}`, type: 'in', carrier: 'electricity', unit: 'kW' },
                              ],
                            })
                          }
                        >
                          + {pt('ies.eco.add_interface')}
                        </Button>
                      </div>
                      {deviceForm.interfaces.map((row, idx) => (
                        <div key={idx} className="ies-form-row" style={{ flexWrap: 'wrap', gap: '6px', padding: '8px', border: '1px solid var(--ies-color-border)', borderRadius: '6px' }}>
                          <Input
                            value={row.name}
                            aria-label={`iface-name-${idx}`}
                            placeholder="id"
                            style={{ width: '130px' }}
                            onChange={(e) => {
                              const next = [...deviceForm.interfaces]
                              next[idx] = { ...row, name: e.target.value }
                              updateDeviceForm({ interfaces: next })
                            }}
                          />
                          <Select
                            value={row.type}
                            aria-label={`iface-type-${idx}`}
                            onChange={(e) => {
                              const next = [...deviceForm.interfaces]
                              next[idx] = { ...row, type: e.target.value }
                              updateDeviceForm({ interfaces: next })
                            }}
                          >
                            <option value="in">in</option>
                            <option value="out">out</option>
                            <option value="bidirectional">bidirectional</option>
                            <option value="predefined">predefined</option>
                            <option value="blind">blind</option>
                          </Select>
                          <Input
                            value={row.carrier}
                            aria-label={`iface-carrier-${idx}`}
                            placeholder="carrier"
                            style={{ width: '110px' }}
                            onChange={(e) => {
                              const next = [...deviceForm.interfaces]
                              next[idx] = { ...row, carrier: e.target.value }
                              updateDeviceForm({ interfaces: next })
                            }}
                          />
                          <Input
                            value={row.unit}
                            aria-label={`iface-unit-${idx}`}
                            placeholder="unit"
                            style={{ width: '80px' }}
                            onChange={(e) => {
                              const next = [...deviceForm.interfaces]
                              next[idx] = { ...row, unit: e.target.value }
                              updateDeviceForm({ interfaces: next })
                            }}
                          />
                          {(['label', 'direction'] as const).map((field) => {
                            const language = zh ? 'zh-CN' : 'en-US'
                            const label = field === 'label'
                              ? (zh ? '显示名' : 'Display name')
                              : (zh ? '方向说明' : 'Direction guidance')
                            return (
                              <Input
                                key={field}
                                aria-label={`${row.name} ${label}`}
                                placeholder={label}
                                style={{ flex: '1 1 130px' }}
                                value={row.engineeringSemantics?.[field]?.[language] ?? ''}
                                onChange={(e) => {
                                  const next = [...deviceForm.interfaces]
                                  next[idx] = { ...row, engineeringSemantics: editEngineeringText(row.engineeringSemantics, field, language, e.target.value) }
                                  updateDeviceForm({ interfaces: next })
                                }}
                              />
                            )
                          })}
                          <Button
                            size="sm"
                            variant="danger-outline"
                            onClick={() => updateDeviceForm({ interfaces: deviceForm.interfaces.filter((_, i) => i !== idx) })}
                          >
                            {zh ? '删除' : 'Remove'}
                          </Button>
                        </div>
                      ))}

                      {predefinedPorts.length > 0 ? (
                        <div className="ies-subblock">
                          <h4 style={{ margin: '0 0 8px' }}>
                            {zh ? 'predefined 接口默认来源绑定 (predefined_interfaces)' : 'Default Predefined Source Bindings'}
                          </h4>
                          {predefinedPorts.map((port) => {
                            const cur = predefinedObj[port.name] ?? {}
                            const mode = typeof cur.mode === 'string' ? cur.mode : ''
                            const val = cur.value != null ? String(cur.value) : ''
                            const monthlyArr = Array.isArray(cur.values)
                              ? Array.from({ length: 12 }, (_, mIdx) =>
                                  cur.values && (cur.values as unknown[])[mIdx] != null
                                    ? String((cur.values as unknown[])[mIdx])
                                    : '0',
                                )
                              : Array.from({ length: 12 }, () => '0')
                            return (
                              <div key={port.name} className="ies-stack--sm" style={{ marginTop: '6px' }}>
                                <div className="ies-form-row" style={{ flexWrap: 'wrap', gap: '8px' }}>
                                  <strong className="ies-mono" style={{ minWidth: '140px' }}>{port.name}</strong>
                                  <Select
                                    value={mode}
                                    onChange={(e) => {
                                      const nextMode = e.target.value
                                      mutateYamlDoc((doc) => {
                                        const map = (doc.predefined_interfaces && typeof doc.predefined_interfaces === 'object')
                                          ? ({ ...(doc.predefined_interfaces as Record<string, unknown>) })
                                          : {}
                                        if (!nextMode) {
                                          delete map[port.name]
                                        } else if (nextMode === 'constant') {
                                          const firstVal = mode === 'monthly' ? Number(monthlyArr[0]) : 0
                                          map[port.name] = { mode: 'constant', value: Number.isFinite(firstVal) ? firstVal : 0 }
                                        } else if (nextMode === 'monthly') {
                                          const seed = mode === 'constant' ? Number(val) : 0
                                          const fill = Number.isFinite(seed) ? seed : 0
                                          map[port.name] = { mode: 'monthly', values: Array.from({ length: 12 }, () => fill) }
                                        }
                                        if (Object.keys(map).length === 0) delete doc.predefined_interfaces
                                        else doc.predefined_interfaces = map
                                      })
                                    }}
                                  >
                                    <option value="">{zh ? '不预设来源' : 'Unbound'}</option>
                                    <option value="constant">constant</option>
                                    <option value="monthly">{zh ? 'monthly (1–12月)' : 'monthly (1–12)'}</option>
                                  </Select>
                                  {mode === 'constant' ? (
                                    <WorkbenchNumericInput
                                      value={val}
                                      placeholder="0"
                                      style={{ width: '110px' }}
                                      onCommit={(num) => {
                                        mutateYamlDoc((doc) => {
                                          const map = { ...((doc.predefined_interfaces as Record<string, unknown>) ?? {}) }
                                          map[port.name] = { mode: 'constant', value: num }
                                          doc.predefined_interfaces = map
                                        })
                                      }}
                                    />
                                  ) : null}
                                </div>
                                {mode === 'monthly' ? (
                                  <div
                                    style={{
                                      display: 'grid',
                                      gridTemplateColumns: 'repeat(6, minmax(0, 1fr))',
                                      gap: '6px',
                                      marginTop: '4px',
                                    }}
                                  >
                                    {monthlyArr.map((mVal, mIdx) => (
                                      <WorkbenchNumericInput
                                        key={mIdx}
                                        ariaLabel={`${port.name} month ${mIdx + 1}`}
                                        value={mVal}
                                        placeholder={`${mIdx + 1}`}
                                        onCommit={(num) => {
                                          mutateYamlDoc((doc) => {
                                            const map = { ...((doc.predefined_interfaces as Record<string, unknown>) ?? {}) }
                                            const prevVals = Array.isArray((map[port.name] as Record<string, unknown> | undefined)?.values)
                                              ? [...((map[port.name] as Record<string, unknown>).values as number[])]
                                              : Array.from({ length: 12 }, () => 0)
                                            while (prevVals.length < 12) prevVals.push(0)
                                            prevVals[mIdx] = num
                                            map[port.name] = { mode: 'monthly', values: prevVals.slice(0, 12) }
                                            doc.predefined_interfaces = map
                                          })
                                        }}
                                      />
                                    ))}
                                  </div>
                                ) : null}
                              </div>
                            )
                          })}
                        </div>
                      ) : null}
                    </div>
                  ) : null}

                  {/* 子选项卡 3: 技术方程 */}
                  {subTab === 'equations' ? (
                    <div className="ies-stack">
                      <div className="ies-flex" style={{ justifyContent: 'space-between' }}>
                        <strong>{zh ? `中间变量 (${Object.keys(eqVarsObj).length})` : `Variables (${Object.keys(eqVarsObj).length})`}</strong>
                        <Button
                          size="sm"
                          variant="secondary"
                          onClick={() =>
                            mutateYamlDoc((doc) => {
                              const eq: Record<string, unknown> = (doc.equations && typeof doc.equations === 'object')
                                ? ({ ...(doc.equations as Record<string, unknown>) })
                                : { variables: {}, relations: [] as Array<Record<string, unknown>> }
                              const vars = (eq.variables && typeof eq.variables === 'object')
                                ? ({ ...(eq.variables as Record<string, unknown>) })
                                : {}
                              let idx = Object.keys(vars).length + 1
                              while (`var_${idx}` in vars) idx += 1
                              vars[`var_${idx}`] = { unit: 'kW', valid_range: { minimum: 0, maximum: null } }
                              eq.variables = vars
                              doc.equations = eq
                            })
                          }
                        >
                          + {zh ? '添加变量' : 'Add variable'}
                        </Button>
                      </div>
                      {Object.entries(eqVarsObj).map(([vname, vspec]) => (
                        <div key={vname} className="ies-form-row" style={{ gap: '6px', flexWrap: 'wrap' }}>
                          <Input
                            value={vname}
                            aria-label={`eq-var-${vname}`}
                            style={{ width: '140px' }}
                            onChange={(e) => {
                              const renamed = e.target.value.trim()
                              if (!renamed || renamed === vname) return
                              mutateYamlDoc((doc) => {
                                const eq = { ...((doc.equations as Record<string, unknown>) ?? {}) }
                                const vars = { ...((eq.variables as Record<string, unknown>) ?? {}) }
                                const val = vars[vname]
                                delete vars[vname]
                                vars[renamed] = val
                                eq.variables = vars
                                doc.equations = eq
                              })
                            }}
                          />
                          <Input
                            value={typeof vspec?.unit === 'string' ? vspec.unit : ''}
                            placeholder="unit"
                            style={{ width: '90px' }}
                            onChange={(e) =>
                              mutateYamlDoc((doc) => {
                                const eq = { ...((doc.equations as Record<string, unknown>) ?? {}) }
                                const vars = { ...((eq.variables as Record<string, Record<string, unknown>>) ?? {}) }
                                vars[vname] = { ...(vars[vname] ?? {}), unit: e.target.value }
                                eq.variables = vars
                                doc.equations = eq
                              })
                            }
                          />
                          <Button
                            size="sm"
                            variant="danger-outline"
                            onClick={() =>
                              mutateYamlDoc((doc) => {
                                const eq = { ...((doc.equations as Record<string, unknown>) ?? {}) }
                                const vars = { ...((eq.variables as Record<string, unknown>) ?? {}) }
                                delete vars[vname]
                                eq.variables = vars
                                doc.equations = eq
                              })
                            }
                          >
                            {zh ? '删除' : 'Remove'}
                          </Button>
                        </div>
                      ))}

                      <div className="ies-flex" style={{ justifyContent: 'space-between', marginTop: '8px' }}>
                        <strong>{zh ? `方程关系 (${eqRelations.length})` : `Relations (${eqRelations.length})`}</strong>
                        <Button
                          size="sm"
                          variant="secondary"
                          onClick={() =>
                            mutateYamlDoc((doc) => {
                              const eq: Record<string, unknown> = (doc.equations && typeof doc.equations === 'object')
                                ? ({ ...(doc.equations as Record<string, unknown>) })
                                : { variables: {}, relations: [] as Array<Record<string, unknown>> }
                              const rels: Array<Record<string, unknown>> = Array.isArray(eq.relations)
                                ? [...(eq.relations as Array<Record<string, unknown>>)]
                                : []
                              const nextId = allocateUniquePkgId('rel_', rels.map((r) => r.id))
                              rels.push({ id: nextId, expression: '' })
                              eq.relations = rels
                              doc.equations = eq
                            })
                          }
                        >
                          + {zh ? '添加关系' : 'Add relation'}
                        </Button>
                      </div>
                      {eqRelations.length > 0 ? (
                        <div
                          className="ies-subblock"
                          data-testid="pkg-equation-symbol-pills"
                          style={{ display: 'flex', flexDirection: 'column', gap: '6px' }}
                        >
                          <span className="ies-text-note">
                            {zh
                              ? '点击下方变量胶囊，将符号插入当前聚焦的方程光标处：'
                              : 'Click a symbol pill to insert it at the cursor of the focused equation:'}
                          </span>
                          <div className="ies-flex ies-flex--wrap" style={{ gap: '6px' }}>
                            {deviceForm.interfaces
                              .filter((iface) => iface.name.trim())
                              .map((iface) => (
                                <Button
                                  key={`iface-${iface.name}`}
                                  size="sm"
                                  variant="ghost"
                                  type="button"
                                  onClick={() => insertTokenIntoRelation(`${iface.name}[t]`)}
                                >
                                  <span className="ies-mono">{`${iface.name}[t]`}</span>
                                </Button>
                              ))}
                            {deviceForm.properties
                              .filter((prop) => prop.name.trim())
                              .map((prop) => (
                                <Button
                                  key={`prop-${prop.name}`}
                                  size="sm"
                                  variant="ghost"
                                  type="button"
                                  onClick={() => insertTokenIntoRelation(prop.name)}
                                >
                                  <span className="ies-mono">{prop.name}</span>
                                </Button>
                              ))}
                            {Object.keys(eqVarsObj)
                              .filter((vname) => vname.trim())
                              .map((vname) => (
                                <Button
                                  key={`var-${vname}`}
                                  size="sm"
                                  variant="ghost"
                                  type="button"
                                  onClick={() => insertTokenIntoRelation(`${vname}[t]`)}
                                >
                                  <span className="ies-mono">{`${vname}[t]`}</span>
                                </Button>
                              ))}
                          </div>
                        </div>
                      ) : null}
                      {eqRelations.map((rel, idx) => (
                        <div key={typeof rel.id === 'string' && rel.id ? rel.id : idx} className="ies-form-row" style={{ gap: '6px', flexWrap: 'wrap', alignItems: 'center' }}>
                          <strong style={{ minWidth: '76px' }}>
                            {zh ? `方程 #${idx + 1}` : `Relation #${idx + 1}`}
                          </strong>
                          <input
                            className="ies-input"
                            ref={(el) => {
                              relInputRefs.current[idx] = el
                            }}
                            aria-label={zh ? `方程 #${idx + 1} 表达式` : `Relation #${idx + 1} expression`}
                            value={typeof rel.expression === 'string' ? rel.expression : ''}
                            placeholder="heat_out[t] = cop * electricity_in[t]"
                            style={{ flex: '1 1 280px', fontFamily: 'var(--ies-font-mono)' }}
                            onFocus={() => setActiveRelIdx(idx)}
                            onChange={(e) =>
                              mutateYamlDoc((doc) => {
                                const eq = { ...((doc.equations as Record<string, unknown>) ?? {}) }
                                const rels = [...((eq.relations as Array<Record<string, unknown>>) ?? [])]
                                rels[idx] = { ...rels[idx], expression: e.target.value }
                                eq.relations = rels
                                doc.equations = eq
                              })
                            }
                          />
                          <Button
                            size="sm"
                            variant="danger-outline"
                            onClick={() =>
                              mutateYamlDoc((doc) => {
                                const eq = { ...((doc.equations as Record<string, unknown>) ?? {}) }
                                const rels = [...((eq.relations as Array<Record<string, unknown>>) ?? [])]
                                rels.splice(idx, 1)
                                eq.relations = rels
                                doc.equations = eq
                              })
                            }
                          >
                            {zh ? '删除' : 'Remove'}
                          </Button>
                        </div>
                      ))}
                    </div>
                  ) : null}

                  {/* 子选项卡 4: 默认经济参数 */}
                  {subTab === 'economics' ? (
                    <div className="ies-stack">
                      <div className="ies-flex ies-flex--wrap" style={{ justifyContent: 'space-between', gap: '8px', alignItems: 'center' }}>
                        <span className="ies-text-secondary">
                          {deviceForm.assetOrigin === 'existing'
                            ? (zh ? '存量/边界设备仅配置端口能源价格 (energy_tariffs)' : 'Existing device: energy_tariffs')
                            : (zh ? '新建设备配置建设费 (construction[]) 与运维费 (maintenance[])' : 'New device: construction[] & maintenance[]')}
                        </span>
                        <div className="ies-flex ies-flex--wrap" style={{ gap: '6px', alignItems: 'center' }}>
                          <Select
                            aria-label={zh ? '默认货币' : 'Default currency'}
                            value={activeCurrency}
                            style={{ width: '92px' }}
                            onChange={(e) => setEconCurrencyOverride(e.target.value)}
                          >
                            {SUPPORTED_ECON_CURRENCIES.map((cur) => (
                              <option key={cur} value={cur}>{cur}</option>
                            ))}
                          </Select>
                          <Button size="sm" variant="ghost" onClick={() => setEconRawOpen((v) => !v)}>
                            {econRawOpen ? (zh ? '收起 YAML 片段' : 'Hide YAML') : (zh ? '直接编辑 YAML 片段' : 'Edit YAML snippet')}
                          </Button>
                        </div>
                      </div>

                      {isRegionalEcon && !econRawOpen ? (
                        <div className="ies-subblock">
                          <div className="ies-form-row" style={{ gap: '8px', flexWrap: 'wrap', alignItems: 'center' }}>
                            <strong style={{ fontSize: 'var(--ies-fs-xs)' }}>
                              {zh ? '当前报价区域:' : 'Active region:'}
                            </strong>
                            <Select
                              aria-label={zh ? '当前报价区域' : 'Active region'}
                              value={effectiveEconRegion}
                              style={{ width: '150px' }}
                              onChange={(e) => {
                                setActiveEconRegion(e.target.value)
                                setEconCurrencyOverride(null)
                                setNewEconRegionErr(null)
                              }}
                            >
                              {regionalRegionKeys.map((rk) => (
                                <option key={rk} value={rk}>{rk}</option>
                              ))}
                            </Select>
                            <strong style={{ fontSize: 'var(--ies-fs-xs)' }}>
                              {zh ? '含税口径:' : 'Price basis:'}
                            </strong>
                            <Select
                              aria-label={zh ? '价格含税口径' : 'Price basis'}
                              value={isPriceBasis(activeEconObj.price_basis) ? activeEconObj.price_basis : 'tax_inclusive'}
                              style={{ width: '155px' }}
                              onChange={(e) => {
                                const nextBasis = e.target.value === 'tax_exclusive' ? 'tax_exclusive' : 'tax_inclusive'
                                mutateActiveEcon((econ) => {
                                  econ.price_basis = nextBasis
                                })
                              }}
                            >
                              <option value="tax_inclusive">{zh ? '含税 (tax_inclusive)' : 'Tax inclusive'}</option>
                              <option value="tax_exclusive">{zh ? '不含税 (tax_exclusive)' : 'Tax exclusive'}</option>
                            </Select>
                            <Input
                              value={newEconRegion}
                              placeholder={zh ? '新增区域 (如 US, EU, JP)' : 'Add region (e.g. US, EU)'}
                              list="ies-common-econ-regions"
                              style={{ width: '165px' }}
                              onChange={(e) => {
                                setNewEconRegion(e.target.value)
                                if (newEconRegionErr) setNewEconRegionErr(null)
                              }}
                            />
                            <datalist id="ies-common-econ-regions">
                              {COMMON_ECON_REGIONS.filter((r) => !regionalRegionKeys.includes(r)).map((r) => (
                                <option key={r} value={r} />
                              ))}
                            </datalist>
                            <Button
                              size="sm"
                              variant="secondary"
                              onClick={() => {
                                const code = newEconRegion.trim()
                                if (!code) return
                                if (!isValidRegionCode(code)) {
                                  setNewEconRegionErr(
                                    zh
                                      ? `区域码 "${code}" 不合法，须符合 ISO2 或 ISO2-Subregion（如 US、CN-Mainland）且禁止 CUSTOM`
                                      : `Invalid region code "${code}": use ISO2 or ISO2-Subregion (e.g. US, CN-Mainland), not CUSTOM`,
                                  )
                                  return
                                }
                                setNewEconRegionErr(null)
                                mutateYamlDoc((doc) => {
                                  const regMap = (doc.regional_economics && typeof doc.regional_economics === 'object' && !Array.isArray(doc.regional_economics))
                                    ? { ...(doc.regional_economics as Record<string, Record<string, unknown>>) }
                                    : {}
                                  if (!Object.prototype.hasOwnProperty.call(regMap, code)) {
                                    regMap[code] = { price_basis: 'tax_inclusive' }
                                  }
                                  doc.regional_economics = regMap
                                  delete doc.economics
                                })
                                setActiveEconRegion(code)
                                setEconCurrencyOverride(null)
                                setNewEconRegion('')
                              }}
                            >
                              + {zh ? '添加区域' : 'Add region'}
                            </Button>
                            {regionalRegionKeys.length > 1 && effectiveEconRegion ? (
                              <Button
                                size="sm"
                                variant="danger-outline"
                                onClick={() => {
                                  const removing = effectiveEconRegion
                                  mutateYamlDoc((doc) => {
                                    if (!doc.regional_economics || typeof doc.regional_economics !== 'object') return
                                    const regMap = { ...(doc.regional_economics as Record<string, Record<string, unknown>>) }
                                    delete regMap[removing]
                                    doc.regional_economics = regMap
                                  })
                                  setActiveEconRegion('')
                                  setEconCurrencyOverride(null)
                                }}
                              >
                                {zh ? '删除当前区域' : 'Remove region'}
                              </Button>
                            ) : null}
                          </div>
                          {newEconRegionErr ? (
                            <p className="ies-custom-warn" style={{ marginTop: '4px' }}>{newEconRegionErr}</p>
                          ) : null}
                        </div>
                      ) : null}

                      {econRawOpen ? (
                        <div className="ies-subblock">
                          <Textarea
                            className="ies-custom-editor__yaml"
                            rows={10}
                            value={econRawText}
                            onChange={(e) => setEconRawText(e.target.value)}
                            spellCheck={false}
                          />
                          {econRawErr ? <p className="ies-custom-warn">{econRawErr}</p> : null}
                          <div style={{ marginTop: '6px' }}>
                            <Button size="sm" variant="secondary" onClick={applyRawEconomicsYaml}>
                              {isRegionalEcon
                                ? (zh ? '应用 regional_economics 片段' : 'Apply regional_economics YAML')
                                : (zh ? '应用 economics 片段' : 'Apply economics YAML')}
                            </Button>
                          </div>
                        </div>
                      ) : deviceForm.assetOrigin === 'new' ? (
                        <div className="ies-stack">
                          {/* Construction items */}
                          <div className="ies-flex" style={{ justifyContent: 'space-between' }}>
                            <strong>{zh ? `建设费 (${constructionItems.length})` : `Construction (${constructionItems.length})`}</strong>
                            <Button
                              size="sm"
                              variant="secondary"
                              onClick={() =>
                                mutateActiveEcon((econ) => {
                                  const list: Array<Record<string, unknown>> = Array.isArray(econ.construction)
                                    ? [...(econ.construction as Array<Record<string, unknown>>)]
                                    : []
                                  const firstProp = billingProperties[0]
                                  const nextId = allocateUniquePkgId('capex_', list.map((it) => it.id))
                                  list.push({
                                    id: nextId,
                                    tax_category: 'equip_10y',
                                    ...(firstProp
                                      ? {
                                          linear: [
                                            {
                                              property: firstProp.name,
                                              unit_cost: {
                                                value: '1000',
                                                unit: deriveLinearUnitCostUnit(activeCurrency, firstProp.unit),
                                              },
                                            },
                                          ],
                                        }
                                      : { fixed: { value: '10000', unit: activeCurrency } }),
                                  })
                                  econ.construction = list
                                })
                              }
                            >
                              + {zh ? '添加建设费项' : 'Add construction item'}
                            </Button>
                          </div>
                          {constructionItems.map((item, idx) => {
                            const fixed = item.fixed && typeof item.fixed === 'object' && !Array.isArray(item.fixed)
                              ? (item.fixed as Record<string, unknown>)
                              : null
                            const linear = Array.isArray(item.linear) ? (item.linear as Array<Record<string, unknown>>) : []
                            return (
                              <div key={typeof item.id === 'string' && item.id ? item.id : idx} className="ies-subblock">
                                <div className="ies-form-row" style={{ gap: '8px', flexWrap: 'wrap', alignItems: 'center' }}>
                                  <strong style={{ minWidth: '88px' }}>
                                    {zh ? `建设费 #${idx + 1}` : `Construction #${idx + 1}`}
                                  </strong>
                                  <Input
                                    value={typeof item.tax_category === 'string' ? item.tax_category : ''}
                                    placeholder="tax_category (equip_10y)"
                                    style={{ width: '150px' }}
                                    onChange={(e) =>
                                      mutateActiveEcon((econ) => {
                                        const list = [...((econ.construction as Array<Record<string, unknown>>) ?? [])]
                                        list[idx] = { ...list[idx], tax_category: e.target.value }
                                        econ.construction = list
                                      })
                                    }
                                  />
                                  <Button
                                    size="sm"
                                    variant="danger-outline"
                                    onClick={() =>
                                      mutateActiveEcon((econ) => {
                                        const list = [...((econ.construction as Array<Record<string, unknown>>) ?? [])]
                                        list.splice(idx, 1)
                                        if (list.length === 0) delete econ.construction
                                        else econ.construction = list
                                      })
                                    }
                                  >
                                    {zh ? '删除' : 'Remove'}
                                  </Button>
                                </div>
                                <span className="ies-text-note" style={{ display: 'block', marginTop: '6px' }}>
                                  {zh
                                    ? '计费基准（固定造价，或按选定规模参数乘算）'
                                    : 'Billing basis (fixed cost, or scaled by a parameter)'}
                                </span>
                                {fixed ? (
                                  <div className="ies-form-row" style={{ gap: '8px', marginTop: '6px' }}>
                                    <Select
                                      aria-label={`construction[${idx}].fixed.property`}
                                      value=""
                                      onChange={(e) => {
                                        const nextProp = e.target.value
                                        if (!nextProp) return
                                        const nextPropSpec = deviceForm.properties.find((p) => p.name === nextProp)
                                        const nextUnit = deriveLinearUnitCostUnit(activeCurrency, nextPropSpec?.unit)
                                        mutateActiveEcon((econ) => {
                                          const list = [...((econ.construction as Array<Record<string, unknown>>) ?? [])]
                                          const cur = { ...(list[idx] ?? {}) }
                                          const curFixed = cur.fixed && typeof cur.fixed === 'object' ? (cur.fixed as Record<string, unknown>) : {}
                                          const prevLins = Array.isArray(cur.linear) ? [...(cur.linear as Array<Record<string, unknown>>)] : []
                                          delete cur.fixed
                                          cur.linear = [
                                            {
                                              property: nextProp,
                                              unit_cost: { value: String(curFixed.value ?? '0'), unit: nextUnit },
                                            },
                                            ...prevLins,
                                          ]
                                          list[idx] = cur
                                          econ.construction = list
                                        })
                                      }}
                                    >
                                      <option value="">{zh ? '固定造价（不乘任何参数）' : 'Fixed cost (no scaling)'}</option>
                                      {billingProperties.map((p) => (
                                        <option key={p.name} value={p.name}>
                                          {p.unit ? `${p.name} (${p.unit})` : p.name}
                                        </option>
                                      ))}
                                    </Select>
                                    <Input
                                      aria-label={`construction[${idx}].fixed.value`}
                                      value={String(fixed.value ?? '')}
                                      placeholder="10000"
                                      style={{ width: '100px' }}
                                      onChange={(e) =>
                                        mutateActiveEcon((econ) => {
                                          const list = [...((econ.construction as Array<Record<string, unknown>>) ?? [])]
                                          const curFixed = list[idx]?.fixed && typeof list[idx]?.fixed === 'object'
                                            ? (list[idx].fixed as Record<string, unknown>)
                                            : { unit: activeCurrency }
                                          list[idx] = {
                                            ...list[idx],
                                            fixed: { ...curFixed, value: e.target.value },
                                          }
                                          econ.construction = list
                                        })
                                      }
                                    />
                                    <Input
                                      aria-label={`construction[${idx}].fixed.unit`}
                                      value={String(fixed.unit ?? activeCurrency)}
                                      placeholder={activeCurrency}
                                      style={{ width: '110px' }}
                                      onChange={(e) =>
                                        mutateActiveEcon((econ) => {
                                          const list = [...((econ.construction as Array<Record<string, unknown>>) ?? [])]
                                          const curFixed = list[idx]?.fixed && typeof list[idx]?.fixed === 'object'
                                            ? (list[idx].fixed as Record<string, unknown>)
                                            : { value: '0' }
                                          list[idx] = {
                                            ...list[idx],
                                            fixed: { ...curFixed, unit: e.target.value },
                                          }
                                          econ.construction = list
                                        })
                                      }
                                    />
                                    <Button
                                      size="sm"
                                      variant="ghost"
                                      aria-label={`remove construction[${idx}].fixed`}
                                      onClick={() =>
                                        mutateActiveEcon((econ) => {
                                          const list = [...((econ.construction as Array<Record<string, unknown>>) ?? [])]
                                          const next = { ...list[idx] }
                                          delete next.fixed
                                          list[idx] = next
                                          econ.construction = list
                                        })
                                      }
                                    >
                                      ×
                                    </Button>
                                  </div>
                                ) : null}
                                {linear.map((fac, lidx) => {
                                  const uc = fac.unit_cost && typeof fac.unit_cost === 'object' ? (fac.unit_cost as Record<string, unknown>) : {}
                                  const propName = typeof fac.property === 'string' ? fac.property : ''
                                  const propSpec = deviceForm.properties.find((p) => p.name === propName)
                                  const derivedUnit = deriveLinearUnitCostUnit(activeCurrency, propSpec?.unit)
                                  return (
                                    <div key={lidx} className="ies-form-row" style={{ gap: '8px', marginTop: '6px' }}>
                                      <Select
                                        aria-label={`construction[${idx}].linear[${lidx}].property`}
                                        value={propName}
                                        onChange={(e) => {
                                          const nextProp = e.target.value
                                          mutateActiveEcon((econ) => {
                                            const list = [...((econ.construction as Array<Record<string, unknown>>) ?? [])]
                                            const cur = { ...(list[idx] ?? {}) }
                                            const lins = [...((cur.linear as Array<Record<string, unknown>>) ?? [])]
                                            if (!nextProp) {
                                              if (cur.fixed != null) return
                                              const moving = lins[lidx]
                                              const movingUc = moving?.unit_cost && typeof moving.unit_cost === 'object'
                                                ? (moving.unit_cost as Record<string, unknown>)
                                                : {}
                                              lins.splice(lidx, 1)
                                              cur.fixed = { value: String(movingUc.value ?? '0'), unit: activeCurrency }
                                              if (lins.length === 0) delete cur.linear
                                              else cur.linear = lins
                                              list[idx] = cur
                                              econ.construction = list
                                              return
                                            }
                                            const nextPropSpec = deviceForm.properties.find((p) => p.name === nextProp)
                                            const nextUnit = deriveLinearUnitCostUnit(activeCurrency, nextPropSpec?.unit)
                                            lins[lidx] = {
                                              ...lins[lidx],
                                              property: nextProp,
                                              unit_cost: {
                                                ...(lins[lidx]?.unit_cost as Record<string, unknown>),
                                                unit: nextUnit,
                                              },
                                            }
                                            cur.linear = lins
                                            list[idx] = cur
                                            econ.construction = list
                                          })
                                        }}
                                      >
                                        {!fixed ? (
                                          <option value="">{zh ? '固定造价（不乘任何参数）' : 'Fixed cost (no scaling)'}</option>
                                        ) : null}
                                        {propName && !billingProperties.some((p) => p.name === propName) ? (
                                          <option value={propName}>{propSpec?.unit ? `${propName} (${propSpec.unit})` : propName}</option>
                                        ) : null}
                                        {billingProperties.map((p) => (
                                          <option key={p.name} value={p.name}>
                                            {p.unit ? `${p.name} (${p.unit})` : p.name}
                                          </option>
                                        ))}
                                      </Select>
                                      <Input
                                        aria-label={`construction[${idx}].linear[${lidx}].value`}
                                        value={String(uc.value ?? '')}
                                        placeholder="unit_cost value"
                                        style={{ width: '100px' }}
                                        onChange={(e) =>
                                          mutateActiveEcon((econ) => {
                                            const list = [...((econ.construction as Array<Record<string, unknown>>) ?? [])]
                                            const lins = [...((list[idx]?.linear as Array<Record<string, unknown>>) ?? [])]
                                            lins[lidx] = {
                                              ...lins[lidx],
                                              unit_cost: { ...(lins[lidx]?.unit_cost as Record<string, unknown>), value: e.target.value },
                                            }
                                            list[idx] = { ...list[idx], linear: lins }
                                            econ.construction = list
                                          })
                                        }
                                      />
                                      <Input
                                        aria-label={`construction[${idx}].linear[${lidx}].unit`}
                                        value={String(uc.unit ?? derivedUnit)}
                                        placeholder={derivedUnit}
                                        style={{ width: '110px' }}
                                        onChange={(e) =>
                                          mutateActiveEcon((econ) => {
                                            const list = [...((econ.construction as Array<Record<string, unknown>>) ?? [])]
                                            const lins = [...((list[idx]?.linear as Array<Record<string, unknown>>) ?? [])]
                                            lins[lidx] = {
                                              ...lins[lidx],
                                              unit_cost: { ...(lins[lidx]?.unit_cost as Record<string, unknown>), unit: e.target.value },
                                            }
                                            list[idx] = { ...list[idx], linear: lins }
                                            econ.construction = list
                                          })
                                        }
                                      />
                                      <Button
                                        size="sm"
                                        variant="ghost"
                                        aria-label={`remove construction[${idx}].linear[${lidx}]`}
                                        onClick={() =>
                                          mutateActiveEcon((econ) => {
                                            const list = [...((econ.construction as Array<Record<string, unknown>>) ?? [])]
                                            const cur = { ...(list[idx] ?? {}) }
                                            const lins = [...((cur.linear as Array<Record<string, unknown>>) ?? [])]
                                            lins.splice(lidx, 1)
                                            if (lins.length === 0) delete cur.linear
                                            else cur.linear = lins
                                            list[idx] = cur
                                            econ.construction = list
                                          })
                                        }
                                      >
                                        ×
                                      </Button>
                                    </div>
                                  )
                                })}
                                {billingProperties.length > 0 || !fixed ? (
                                  <div style={{ marginTop: '6px' }}>
                                    <Button
                                      size="sm"
                                      variant="ghost"
                                      onClick={() =>
                                        mutateActiveEcon((econ) => {
                                          const list = [...((econ.construction as Array<Record<string, unknown>>) ?? [])]
                                          const cur = { ...(list[idx] ?? {}) }
                                          if (billingProperties.length === 0) {
                                            cur.fixed = { value: '0', unit: activeCurrency }
                                          } else {
                                            const prevLins = Array.isArray(cur.linear) ? [...(cur.linear as Array<Record<string, unknown>>)] : []
                                            const used = new Set(prevLins.map((ln) => String(ln.property ?? '')))
                                            const nextProp = billingProperties.find((p) => !used.has(p.name)) ?? billingProperties[0]
                                            prevLins.push({
                                              property: nextProp.name,
                                              unit_cost: {
                                                value: '0',
                                                unit: deriveLinearUnitCostUnit(activeCurrency, nextProp.unit),
                                              },
                                            })
                                            cur.linear = prevLins
                                          }
                                          list[idx] = cur
                                          econ.construction = list
                                        })
                                      }
                                    >
                                      + {zh ? '添加计费项' : 'Add term'}
                                    </Button>
                                  </div>
                                ) : null}
                              </div>
                            )
                          })}

                          {/* Maintenance items */}
                          <div className="ies-flex" style={{ justifyContent: 'space-between', marginTop: '6px' }}>
                            <strong>{zh ? `年度/运行维护费 (${maintenanceItems.length})` : `Maintenance (${maintenanceItems.length})`}</strong>
                            <Button
                              size="sm"
                              variant="secondary"
                              onClick={() =>
                                mutateActiveEcon((econ) => {
                                  const list: Array<Record<string, unknown>> = Array.isArray(econ.maintenance)
                                    ? [...(econ.maintenance as Array<Record<string, unknown>>)]
                                    : []
                                  const firstProp = billingProperties[0]
                                  const nextId = allocateUniquePkgId('maint_const_', list.map((it) => it.id))
                                  list.push({
                                    id: nextId,
                                    kind: 'annual_constant',
                                    tax_category: 'om_service',
                                    ...(firstProp ? { property: firstProp.name } : {}),
                                    unit_cost: {
                                      value: '25',
                                      unit: firstProp
                                        ? deriveAnnualConstantUnitCostUnit(activeCurrency, firstProp.unit)
                                        : deriveAnnualConstantUnitCostUnit(activeCurrency),
                                    },
                                  })
                                  econ.maintenance = list
                                })
                              }
                            >
                              + {zh ? '添加维护费' : 'Add maintenance item'}
                            </Button>
                          </div>
                          {(() => {
                            const kindCounts: Record<string, number> = {}
                            return maintenanceItems.map((m, idx) => {
                              const k = typeof m.kind === 'string' ? m.kind : 'other'
                              kindCounts[k] = (kindCounts[k] ?? 0) + 1
                              const ordinal = kindCounts[k]
                              const uc = m.unit_cost && typeof m.unit_cost === 'object' ? (m.unit_cost as Record<string, unknown>) : {}
                              const mPropName = typeof m.property === 'string' ? m.property : ''
                              const mPropSpec = deviceForm.properties.find((p) => p.name === mPropName)
                              const derivedMaintUnit = mPropName
                                ? deriveAnnualConstantUnitCostUnit(activeCurrency, mPropSpec?.unit)
                                : deriveAnnualConstantUnitCostUnit(activeCurrency)
                              const derivedSeriesUnit = mPropName
                                ? deriveLinearUnitCostUnit(activeCurrency, mPropSpec?.unit)
                                : activeCurrency
                              const rawSchedule =
                                m.schedule && typeof m.schedule === 'object' && !Array.isArray(m.schedule)
                                  ? (m.schedule as Record<string, unknown>)
                                  : {}
                              const mIfaceName = typeof m.interface === 'string' ? m.interface : ''
                              const mIfacePort = tariffPorts.find((p) => p.name === mIfaceName)
                              const mAgg: 'integrate_positive' | 'sum_positive' =
                                m.aggregation === 'sum_positive' ? 'sum_positive' : 'integrate_positive'
                              const derivedFlowUnit = deriveInterfaceFlowUnitCostUnit(
                                activeCurrency,
                                mIfacePort?.unit ?? null,
                                mAgg,
                              )
                              return (
                                <div key={typeof m.id === 'string' && m.id ? m.id : idx} className="ies-subblock">
                                  <div className="ies-form-row" style={{ gap: '8px', flexWrap: 'wrap', alignItems: 'center' }}>
                                    <strong style={{ minWidth: '112px' }}>
                                      {`${maintenanceKindLabel(m.kind)} #${ordinal}`}
                                    </strong>
                                    <Select
                                      aria-label={`maintenance[${idx}].kind`}
                                      value={typeof m.kind === 'string' ? m.kind : 'annual_constant'}
                                      onChange={(e) => {
                                        const nextKind = e.target.value
                                        mutateActiveEcon((econ) => {
                                          const list = [...((econ.maintenance as Array<Record<string, unknown>>) ?? [])]
                                          const cur = list[idx] ?? {}
                                          const curId = typeof cur.id === 'string' && cur.id
                                            ? cur.id
                                            : allocateUniquePkgId('maint_', list.map((it) => it.id))
                                          const curCat = typeof cur.tax_category === 'string' && cur.tax_category.trim()
                                            ? cur.tax_category
                                            : (nextKind === 'annual_series' ? 'overhaul_10y' : 'om_service')
                                          if (nextKind === 'annual_constant') {
                                            const firstProp = billingProperties[0]
                                            list[idx] = {
                                              id: curId,
                                              kind: 'annual_constant',
                                              tax_category: curCat,
                                              ...(firstProp ? { property: firstProp.name } : {}),
                                              unit_cost: {
                                                value: '25',
                                                unit: firstProp
                                                  ? deriveAnnualConstantUnitCostUnit(activeCurrency, firstProp.unit)
                                                  : deriveAnnualConstantUnitCostUnit(activeCurrency),
                                              },
                                            }
                                          } else if (nextKind === 'annual_series') {
                                            const firstProp = billingProperties[0]
                                            list[idx] = {
                                              id: curId,
                                              kind: 'annual_series',
                                              tax_category: curCat,
                                              ...(firstProp ? { property: firstProp.name } : {}),
                                              schedule: {
                                                '1': {
                                                  value: '0',
                                                  unit: firstProp
                                                    ? deriveLinearUnitCostUnit(activeCurrency, firstProp.unit)
                                                    : activeCurrency,
                                                },
                                              },
                                            }
                                          } else if (nextKind === 'interface_flow') {
                                            const firstPort = tariffPorts[0]
                                            list[idx] = {
                                              id: curId,
                                              kind: 'interface_flow',
                                              tax_category: curCat,
                                              interface: firstPort?.name ?? '',
                                              aggregation: 'integrate_positive',
                                              unit_cost: {
                                                value: '0',
                                                unit: deriveInterfaceFlowUnitCostUnit(
                                                  activeCurrency,
                                                  firstPort?.unit ?? null,
                                                  'integrate_positive',
                                                ),
                                              },
                                            }
                                          }
                                          econ.maintenance = list
                                        })
                                      }}
                                    >
                                      <option value="annual_constant">{zh ? '年度固定维护' : 'Annual fixed O&M'}</option>
                                      <option value="annual_series">{zh ? '指定运营年大修' : 'Scheduled overhaul'}</option>
                                      <option value="interface_flow">{zh ? '按端口流量变动' : 'Flow-based O&M'}</option>
                                    </Select>
                                    <Input
                                      aria-label={`maintenance[${idx}].tax_category`}
                                      value={typeof m.tax_category === 'string' ? m.tax_category : ''}
                                      placeholder="om_service"
                                      style={{ width: '120px' }}
                                      onChange={(e) =>
                                        mutateActiveEcon((econ) => {
                                          const list = [...((econ.maintenance as Array<Record<string, unknown>>) ?? [])]
                                          list[idx] = { ...list[idx], tax_category: e.target.value }
                                          econ.maintenance = list
                                        })
                                      }
                                    />
                                    <Button
                                      size="sm"
                                      variant="danger-outline"
                                      onClick={() =>
                                        mutateActiveEcon((econ) => {
                                          const list = [...((econ.maintenance as Array<Record<string, unknown>>) ?? [])]
                                          list.splice(idx, 1)
                                          if (list.length === 0) delete econ.maintenance
                                          else econ.maintenance = list
                                        })
                                      }
                                    >
                                      {zh ? '删除' : 'Remove'}
                                    </Button>
                                  </div>

                                  {m.kind === 'annual_constant' ? (
                                    <div className="ies-form-row" style={{ gap: '8px', flexWrap: 'wrap', alignItems: 'center', marginTop: '6px' }}>
                                      <Select
                                        aria-label={`maintenance[${idx}].property`}
                                        value={mPropName}
                                        onChange={(e) => {
                                          const nextProp = e.target.value
                                          const nextPropSpec = deviceForm.properties.find((p) => p.name === nextProp)
                                          const nextUnit = nextProp
                                            ? deriveAnnualConstantUnitCostUnit(activeCurrency, nextPropSpec?.unit)
                                            : deriveAnnualConstantUnitCostUnit(activeCurrency)
                                          mutateActiveEcon((econ) => {
                                            const list = [...((econ.maintenance as Array<Record<string, unknown>>) ?? [])]
                                            const cur = { ...(list[idx] ?? {}) }
                                            if (!nextProp) {
                                              delete cur.property
                                            } else {
                                              cur.property = nextProp
                                            }
                                            cur.unit_cost = {
                                              ...(cur.unit_cost as Record<string, unknown>),
                                              unit: nextUnit,
                                            }
                                            list[idx] = cur
                                            econ.maintenance = list
                                          })
                                        }}
                                      >
                                        <option value="">{zh ? '固定年费（不乘任何参数）' : 'Fixed per year (no scaling)'}</option>
                                        {mPropName && !billingProperties.some((p) => p.name === mPropName) ? (
                                          <option value={mPropName}>{mPropSpec?.unit ? `${mPropName} (${mPropSpec.unit})` : mPropName}</option>
                                        ) : null}
                                        {billingProperties.map((p) => (
                                          <option key={p.name} value={p.name}>
                                            {p.unit ? `${p.name} (${p.unit})` : p.name}
                                          </option>
                                        ))}
                                      </Select>
                                      <Input
                                        aria-label={`maintenance[${idx}].unit_cost.value`}
                                        value={String(uc.value ?? '')}
                                        placeholder="25"
                                        style={{ width: '90px' }}
                                        onChange={(e) =>
                                          mutateActiveEcon((econ) => {
                                            const list = [...((econ.maintenance as Array<Record<string, unknown>>) ?? [])]
                                            list[idx] = {
                                              ...list[idx],
                                              unit_cost: { ...(list[idx]?.unit_cost as Record<string, unknown>), value: e.target.value },
                                            }
                                            econ.maintenance = list
                                          })
                                        }
                                      />
                                      <Input
                                        aria-label={`maintenance[${idx}].unit_cost.unit`}
                                        value={String(uc.unit ?? derivedMaintUnit)}
                                        placeholder={derivedMaintUnit}
                                        style={{ width: '120px' }}
                                        onChange={(e) =>
                                          mutateActiveEcon((econ) => {
                                            const list = [...((econ.maintenance as Array<Record<string, unknown>>) ?? [])]
                                            list[idx] = {
                                              ...list[idx],
                                              unit_cost: { ...(list[idx]?.unit_cost as Record<string, unknown>), unit: e.target.value },
                                            }
                                            econ.maintenance = list
                                          })
                                        }
                                      />
                                    </div>
                                  ) : m.kind === 'annual_series' ? (
                                    <div className="ies-stack" style={{ gap: '6px', marginTop: '6px' }}>
                                      <Select
                                        aria-label={`maintenance[${idx}].property`}
                                        value={mPropName}
                                        onChange={(e) => {
                                          const nextProp = e.target.value
                                          const nextPropSpec = deviceForm.properties.find((p) => p.name === nextProp)
                                          const nextUnit = nextProp
                                            ? deriveLinearUnitCostUnit(activeCurrency, nextPropSpec?.unit)
                                            : activeCurrency
                                          mutateActiveEcon((econ) => {
                                            const list = [...((econ.maintenance as Array<Record<string, unknown>>) ?? [])]
                                            const cur = { ...(list[idx] ?? {}) }
                                            const prevSched =
                                              cur.schedule && typeof cur.schedule === 'object' && !Array.isArray(cur.schedule)
                                                ? (cur.schedule as Record<string, unknown>)
                                                : {}
                                            const nextSched: Record<string, unknown> = {}
                                            for (const [yr, rawAtom] of Object.entries(prevSched)) {
                                              const atomObj =
                                                rawAtom && typeof rawAtom === 'object' && !Array.isArray(rawAtom)
                                                  ? (rawAtom as Record<string, unknown>)
                                                  : { value: '0' }
                                              nextSched[yr] = { ...atomObj, unit: nextUnit }
                                            }
                                            if (!nextProp) delete cur.property
                                            else cur.property = nextProp
                                            cur.schedule = nextSched
                                            list[idx] = cur
                                            econ.maintenance = list
                                          })
                                        }}
                                      >
                                        <option value="">{zh ? '按年固定金额（不乘任何参数）' : 'Fixed per year (no scaling)'}</option>
                                        {mPropName && !billingProperties.some((p) => p.name === mPropName) ? (
                                          <option value={mPropName}>{mPropSpec?.unit ? `${mPropName} (${mPropSpec.unit})` : mPropName}</option>
                                        ) : null}
                                        {billingProperties.map((p) => (
                                          <option key={p.name} value={p.name}>
                                            {p.unit ? `${p.name} (${p.unit})` : p.name}
                                          </option>
                                        ))}
                                      </Select>
                                      <WorkbenchAnnualSeriesSchedule
                                        itemIdx={idx}
                                        schedule={rawSchedule}
                                        defaultUnit={derivedSeriesUnit}
                                        zh={zh}
                                        onChange={(nextSched) =>
                                          mutateActiveEcon((econ) => {
                                            const list = [...((econ.maintenance as Array<Record<string, unknown>>) ?? [])]
                                            list[idx] = { ...list[idx], schedule: nextSched }
                                            econ.maintenance = list
                                          })
                                        }
                                      />
                                    </div>
                                  ) : m.kind === 'interface_flow' ? (
                                    <div className="ies-form-row" style={{ gap: '8px', flexWrap: 'wrap', alignItems: 'center', marginTop: '6px' }}>
                                      <Select
                                        aria-label={`maintenance[${idx}].interface`}
                                        value={mIfaceName}
                                        onChange={(e) => {
                                          const nextIface = e.target.value
                                          const nextPort = tariffPorts.find((p) => p.name === nextIface)
                                          const nextUnit = deriveInterfaceFlowUnitCostUnit(
                                            activeCurrency,
                                            nextPort?.unit ?? null,
                                            mAgg,
                                          )
                                          mutateActiveEcon((econ) => {
                                            const list = [...((econ.maintenance as Array<Record<string, unknown>>) ?? [])]
                                            list[idx] = {
                                              ...list[idx],
                                              interface: nextIface,
                                              unit_cost: {
                                                ...(list[idx]?.unit_cost as Record<string, unknown>),
                                                unit: nextUnit,
                                              },
                                            }
                                            econ.maintenance = list
                                          })
                                        }}
                                      >
                                        {mIfaceName && !tariffPorts.some((p) => p.name === mIfaceName) ? (
                                          <option value={mIfaceName}>{mIfaceName}</option>
                                        ) : null}
                                        {tariffPorts.length === 0 && !mIfaceName ? (
                                          <option value="">{zh ? '无可用单向端口' : 'No unidirectional ports'}</option>
                                        ) : null}
                                        {tariffPorts.map((p) => (
                                          <option key={p.name} value={p.name}>
                                            {p.unit ? `${p.name} (${p.unit})` : p.name}
                                          </option>
                                        ))}
                                      </Select>
                                      <Select
                                        aria-label={`maintenance[${idx}].aggregation`}
                                        value={mAgg}
                                        onChange={(e) => {
                                          const nextAgg = e.target.value as 'integrate_positive' | 'sum_positive'
                                          const nextUnit = deriveInterfaceFlowUnitCostUnit(
                                            activeCurrency,
                                            mIfacePort?.unit ?? null,
                                            nextAgg,
                                          )
                                          mutateActiveEcon((econ) => {
                                            const list = [...((econ.maintenance as Array<Record<string, unknown>>) ?? [])]
                                            list[idx] = {
                                              ...list[idx],
                                              aggregation: nextAgg,
                                              unit_cost: {
                                                ...(list[idx]?.unit_cost as Record<string, unknown>),
                                                unit: nextUnit,
                                              },
                                            }
                                            econ.maintenance = list
                                          })
                                        }}
                                      >
                                        <option value="integrate_positive">{zh ? '按时间积分（如 kW → kWh）' : 'Integrate over time (e.g. kW → kWh)'}</option>
                                        <option value="sum_positive">{zh ? '按步长求和' : 'Sum over steps'}</option>
                                      </Select>
                                      <Input
                                        aria-label={`maintenance[${idx}].unit_cost.value`}
                                        value={String(uc.value ?? '')}
                                        placeholder="0.01"
                                        style={{ width: '90px' }}
                                        onChange={(e) =>
                                          mutateActiveEcon((econ) => {
                                            const list = [...((econ.maintenance as Array<Record<string, unknown>>) ?? [])]
                                            list[idx] = {
                                              ...list[idx],
                                              unit_cost: { ...(list[idx]?.unit_cost as Record<string, unknown>), value: e.target.value },
                                            }
                                            econ.maintenance = list
                                          })
                                        }
                                      />
                                      <Input
                                        aria-label={`maintenance[${idx}].unit_cost.unit`}
                                        value={String(uc.unit ?? derivedFlowUnit)}
                                        placeholder={derivedFlowUnit}
                                        style={{ width: '120px' }}
                                        onChange={(e) =>
                                          mutateActiveEcon((econ) => {
                                            const list = [...((econ.maintenance as Array<Record<string, unknown>>) ?? [])]
                                            list[idx] = {
                                              ...list[idx],
                                              unit_cost: { ...(list[idx]?.unit_cost as Record<string, unknown>), unit: e.target.value },
                                            }
                                            econ.maintenance = list
                                          })
                                        }
                                      />
                                    </div>
                                  ) : (
                                    <span className="ies-text-note">{String(m.kind)}</span>
                                  )}
                                </div>
                              )
                          })
                          })()}
                        </div>
                      ) : (
                        <div className="ies-stack">
                          {tariffPorts.length === 0 ? (
                            <p className="ies-text-secondary">
                              {zh ? '请先在「端口定义」添加单向 in / out 端口后再配置默认能源计价' : 'Add in/out ports first to configure energy tariffs.'}
                            </p>
                          ) : (
                            tariffPorts.map((port) => {
                              const t = tariffsMap[port.name]
                              const defaultDir = port.type === 'out' ? 'purchase' : 'sale'
                              const activeDir = t?.direction === 'purchase' || t?.direction === 'sale' ? t.direction : defaultDir
                              const activeTaxCat = typeof t?.tax_category === 'string' && t.tax_category.trim() ? t.tax_category : 'power_trade'
                              const pricing = t?.pricing && typeof t.pricing === 'object' ? (t.pricing as Record<string, unknown>) : null
                              const pkind = typeof pricing?.kind === 'string' ? pricing.kind : ''
                              const isAdvancedPricing = Boolean(pkind && pkind !== 'constant')
                              const valObj = pricing?.value && typeof pricing.value === 'object' ? (pricing.value as Record<string, unknown>) : null
                              return (
                                <div key={port.name} className="ies-subblock">
                                  <div className="ies-form-row" style={{ gap: '8px', flexWrap: 'wrap' }}>
                                    <strong className="ies-mono">{port.name}</strong>
                                    <Badge size="sm" variant="neutral" label={activeDir === 'purchase' ? (zh ? '购入' : 'purchase') : (zh ? '外售' : 'sale')} />
                                    {isAdvancedPricing ? (
                                      <>
                                        <Badge size="sm" variant="info" label={pkind} />
                                        <span className="ies-text-note">
                                          {zh
                                            ? '高阶计价请在右上角「直接编辑 YAML 片段」中修改'
                                            : 'Use "Edit YAML snippet" above to modify advanced pricing'}
                                        </span>
                                      </>
                                    ) : (
                                      <Select
                                        value={pkind}
                                        onChange={(e) => {
                                          const nextKind = e.target.value
                                          mutateActiveEcon((econ) => {
                                            const map = (econ.energy_tariffs && typeof econ.energy_tariffs === 'object')
                                              ? ({ ...(econ.energy_tariffs as Record<string, unknown>) })
                                              : {}
                                            const prevPortTariff: Record<string, unknown> =
                                              map[port.name] && typeof map[port.name] === 'object' && !Array.isArray(map[port.name])
                                                ? (map[port.name] as Record<string, unknown>)
                                                : {}
                                            if (!nextKind) {
                                              delete map[port.name]
                                            } else if (nextKind === 'constant') {
                                              map[port.name] = {
                                                ...prevPortTariff,
                                                direction: activeDir,
                                                tax_category: activeTaxCat,
                                                pricing: {
                                                  kind: 'constant',
                                                  value: {
                                                    value: '0.65',
                                                    unit: deriveInterfaceFlowUnitCostUnit(
                                                      activeCurrency,
                                                      port.unit,
                                                      'integrate_positive',
                                                    ),
                                                  },
                                                },
                                              }
                                            }
                                            if (Object.keys(map).length === 0) delete econ.energy_tariffs
                                            else econ.energy_tariffs = map
                                          })
                                        }}
                                      >
                                        <option value="">{zh ? '不预设价格' : 'No default tariff'}</option>
                                        <option value="constant">{zh ? '固定单价 (constant)' : 'constant'}</option>
                                      </Select>
                                    )}
                                    {pkind === 'constant' && valObj ? (
                                      <>
                                        <Input
                                          value={String(valObj.value ?? '')}
                                          style={{ width: '90px' }}
                                          onChange={(e) =>
                                            mutateActiveEcon((econ) => {
                                              const map = { ...((econ.energy_tariffs as Record<string, Record<string, unknown>>) ?? {}) }
                                              const cur = { ...(map[port.name] ?? {}) }
                                              const pr = { ...((cur.pricing as Record<string, unknown>) ?? {}) }
                                              pr.value = { ...((pr.value as Record<string, unknown>) ?? {}), value: e.target.value }
                                              cur.pricing = pr
                                              map[port.name] = cur
                                              econ.energy_tariffs = map
                                            })
                                          }
                                        />
                                        <Input
                                          value={String(valObj.unit ?? '')}
                                          style={{ width: '110px' }}
                                          onChange={(e) =>
                                            mutateActiveEcon((econ) => {
                                              const map = { ...((econ.energy_tariffs as Record<string, Record<string, unknown>>) ?? {}) }
                                              const cur = { ...(map[port.name] ?? {}) }
                                              const pr = { ...((cur.pricing as Record<string, unknown>) ?? {}) }
                                              pr.value = { ...((pr.value as Record<string, unknown>) ?? {}), unit: e.target.value }
                                              cur.pricing = pr
                                              map[port.name] = cur
                                              econ.energy_tariffs = map
                                            })
                                          }
                                        />
                                      </>
                                    ) : null}
                                  </div>
                                </div>
                              )
                            })
                          )}
                        </div>
                      )}
                    </div>
                  ) : null}
                </div>
              )}
            </div>
          ) : null}

          {/* 2. 发布信息 */}
          {section === 'meta' ? (
            <div className="ies-stack">
              <strong>{pt('ies.eco.pkg_sec_meta')}</strong>
              <div className="ies-form-grid">
                <FormField label={zh ? '修订号 (revision)' : 'Revision'} htmlFor="ies-editor-rev">
                  <Input
                    id="ies-editor-rev"
                    inputMode="numeric"
                    value={String(draft.meta.revision)}
                    onChange={(e) => {
                      const n = Number.parseInt(e.target.value, 10)
                      onChangeDraft((prev) => ({
                        ...prev,
                        meta: { ...prev.meta, revision: Number.isFinite(n) && n >= 1 ? n : 1 },
                      }))
                      clearValidationState()
                    }}
                  />
                </FormField>
                <FormField label={zh ? '开源许可证 (license)' : 'License'} htmlFor="ies-pkg-meta-license">
                  <Input
                    id="ies-pkg-meta-license"
                    list="ies-pkg-license-list"
                    value={draft.meta.license}
                    onChange={(e) => {
                      const val = e.target.value
                      onChangeDraft((prev) => ({ ...prev, meta: { ...prev.meta, license: val } }))
                      clearValidationState()
                    }}
                  />
                  <datalist id="ies-pkg-license-list">
                    <option value="MPL-2.0" />
                    <option value="MIT" />
                    <option value="Apache-2.0" />
                    <option value="BSD-3-Clause" />
                    <option value="CC-BY-4.0" />
                  </datalist>
                </FormField>
                <FormField label={zh ? '平台兼容范围 (compatibility.pies)' : 'Compatibility (pies)'} htmlFor="ies-pkg-meta-compat">
                  <Input
                    id="ies-pkg-meta-compat"
                    value={draft.meta.compatibilityPies}
                    placeholder=">=2.0.0,<3.0.0"
                    onChange={(e) => {
                      const val = e.target.value
                      onChangeDraft((prev) => ({ ...prev, meta: { ...prev.meta, compatibilityPies: val } }))
                      clearValidationState()
                    }}
                  />
                </FormField>
                <FormField label={zh ? '发布者命名空间 (publisher)' : 'Publisher Namespace'}>
                  <Input
                    readOnly
                    value={
                      isUserNamespace
                        ? (zh ? '个人空间（投稿时生成公开发布包）' : 'Personal namespace (rewrite on publish)')
                        : (derivedPublisher || '—')
                    }
                  />
                </FormField>
              </div>
              <FormField label={zh ? '一句话工程简介 (description)' : 'Description'} htmlFor="ies-pkg-meta-desc">
                <Textarea
                  id="ies-pkg-meta-desc"
                  rows={3}
                  value={draft.meta.description}
                  placeholder={zh ? '简要描述设备物理特性、典型工况与适用范围' : 'Concise summary of operating range and purpose'}
                  onChange={(e) => {
                    const val = e.target.value
                    onChangeDraft((prev) => ({ ...prev, meta: { ...prev.meta, description: val } }))
                    clearValidationState()
                  }}
                />
              </FormField>
            </div>
          ) : null}

          {/* 3. 设备配图 */}
          {section === 'media' ? (
            <div className="ies-stack">
              <div className="ies-flex" style={{ justifyContent: 'space-between' }}>
                <strong>{`${pt('ies.eco.pkg_sec_media')} (${draft.mediaFiles.length}/${MAX_PACKAGE_MEDIA_FILES})`}</strong>
                <div>
                  <input
                    ref={mediaInputRef}
                    id="ies-pkg-media-upload"
                    type="file"
                    accept=".svg,.png,.jpg,.jpeg,.webp"
                    multiple
                    style={{ position: 'absolute', width: '1px', height: '1px', opacity: 0, pointerEvents: 'none' }}
                    onChange={(e) => {
                      void handleUploadMediaFiles(e.target.files)
                      e.target.value = ''
                    }}
                  />
                  <Button size="sm" variant="primary" icon="upload" onClick={() => mediaInputRef.current?.click()}>
                    {zh ? '上传原理图/照片' : 'Add Media Image'}
                  </Button>
                </div>
              </div>
              {draft.mediaFiles.length === 0 ? (
                <EmptyState icon="info" title={zh ? '尚未上传设备配图（支持 SVG / PNG / JPG / WebP）' : 'No media files yet (SVG / PNG / JPG / WebP)'} />
              ) : (
                <div className="ies-eco-media-grid">
                  {draft.mediaFiles.map((mf) => (
                    <div key={mf.path} className="ies-eco-media-card" style={{ cursor: 'default' }}>
                      <div className="ies-eco-media-frame">
                        {mediaUrls[mf.path] ? (
                          <img src={mediaUrls[mf.path]} alt={mf.path} className="ies-eco-media-img" />
                        ) : null}
                      </div>
                      <div className="ies-eco-media-footer">
                        <span className="ies-mono" style={{ fontSize: '0.75rem' }}>{mf.path}</span>
                        <Button
                          size="sm"
                          variant="danger-outline"
                          onClick={() => {
                            onChangeDraft((prev) => ({
                              ...prev,
                              mediaFiles: prev.mediaFiles.filter((m) => m.path !== mf.path),
                            }))
                            clearValidationState()
                          }}
                        >
                          {zh ? '移除' : 'Remove'}
                        </Button>
                      </div>
                    </div>
                  ))}
                </div>
              )}
            </div>
          ) : null}

          {/* 5. 说明文档 */}
          {section === 'docs' ? (
            <div className="ies-stack">
              <div className="ies-flex" style={{ justifyContent: 'space-between' }}>
                <div className="ies-segmented">
                  <button
                    type="button"
                    className={`ies-segmented__btn${docLang === 'zh' ? ' is-active' : ''}`}
                    onClick={() => setDocLang('zh')}
                  >
                    README.zh-CN.md
                  </button>
                  <button
                    type="button"
                    className={`ies-segmented__btn${docLang === 'en' ? ' is-active' : ''}`}
                    onClick={() => setDocLang('en')}
                  >
                    README.md (EN)
                  </button>
                </div>
                <Button size="sm" variant="secondary" onClick={() => setDocPreview((v) => !v)}>
                  {docPreview ? (zh ? '返回编辑' : 'Edit') : (zh ? '预览效果' : 'Preview')}
                </Button>
              </div>
              {docPreview ? (
                <div className="ies-subblock">
                  <SafeMarkdown
                    content={docLang === 'zh' ? draft.docs.readmeZh : draft.docs.readmeEn}
                    resolveImageSrc={resolveLocalMarkdownImage}
                  />
                </div>
              ) : (
                <Textarea
                  id="ies-pkg-readme-editor"
                  rows={14}
                  value={docLang === 'zh' ? draft.docs.readmeZh : draft.docs.readmeEn}
                  placeholder={docLang === 'zh' ? '# 设备原理与适用场景说明\n\n![原理图](./assets/overview.svg)' : '# Overview & Engineering Notes'}
                  onChange={(e) => {
                    const val = e.target.value
                    onChangeDraft((prev) => ({
                      ...prev,
                      docs: docLang === 'zh'
                        ? { ...prev.docs, readmeZh: val }
                        : { ...prev.docs, readmeEn: val },
                    }))
                    clearValidationState()
                  }}
                />
              )}
            </div>
          ) : null}

          {/* 6. 更新日志 */}
          {section === 'changelog' ? (
            <div className="ies-stack">
              <div className="ies-flex" style={{ justifyContent: 'space-between' }}>
                <div className="ies-segmented">
                  <button
                    type="button"
                    className={`ies-segmented__btn${changelogLang === 'zh' ? ' is-active' : ''}`}
                    onClick={() => setChangelogLang('zh')}
                  >
                    CHANGELOG.zh-CN.md
                  </button>
                  <button
                    type="button"
                    className={`ies-segmented__btn${changelogLang === 'en' ? ' is-active' : ''}`}
                    onClick={() => setChangelogLang('en')}
                  >
                    CHANGELOG.md (EN)
                  </button>
                </div>
                <Button size="sm" variant="secondary" onClick={() => setChangelogPreview((v) => !v)}>
                  {changelogPreview ? (zh ? '返回编辑' : 'Edit') : (zh ? '预览效果' : 'Preview')}
                </Button>
              </div>
              {changelogPreview ? (
                <div className="ies-subblock">
                  <SafeMarkdown
                    content={changelogLang === 'zh' ? draft.docs.changelogZh : draft.docs.changelogEn}
                    resolveImageSrc={resolveLocalMarkdownImage}
                  />
                </div>
              ) : (
                <Textarea
                  id="ies-pkg-changelog-editor"
                  rows={12}
                  value={changelogLang === 'zh' ? draft.docs.changelogZh : draft.docs.changelogEn}
                  placeholder={changelogLang === 'zh' ? '## r1\n- 初版发布，含典型工况与默认经济参数。' : '## r1\n- Initial release.'}
                  onChange={(e) => {
                    const val = e.target.value
                    onChangeDraft((prev) => ({
                      ...prev,
                      docs: changelogLang === 'zh'
                        ? { ...prev.docs, changelogZh: val }
                        : { ...prev.docs, changelogEn: val },
                    }))
                    clearValidationState()
                  }}
                />
              )}
            </div>
          ) : null}
        </div>
      </div>

      {/* 底部诊断与统一交付动作栏 */}
      <div className="ies-stack" style={{ marginTop: 'var(--ies-space-3)' }}>
        {actionError ? (
          <Alert variant="error" title={actionError} closable onClose={() => setActionError(null)}>
            {diagnostics.length > 0 ? renderDiagnostics(diagnostics) : null}
          </Alert>
        ) : null}
        {diagnostics.length > 0 && !actionError ? renderDiagnostics(diagnostics) : null}
        {actionOk ? (
          <Alert variant="success" title={actionOk} closable onClose={() => setActionOk(null)} />
        ) : null}
        {validateInfo?.valid ? (
          <Alert
            variant="success"
            title={pt('ies.eco.validate_device_ok', {
              id: validateInfo.device_id ?? String(validateInfo.summary?.stable_id ?? ''),
              category: validateInfo.category ?? 'conversion',
              tier: validateInfo.tier ?? 'generic',
            })}
          />
        ) : null}

        <div className="ies-custom-editor__actions" style={{ justifyContent: 'space-between', alignItems: 'center' }}>
          <div className="ies-flex" style={{ gap: '8px' }}>
            {validateInfo?.valid ? (
              <Badge variant="success" size="sm" icon="check" label={zh ? '契约校验通过' : 'Valid Package'} />
            ) : diagnostics.length > 0 ? (
              <Badge variant="danger" size="sm" icon="cross" label={zh ? '契约校验未通过' : 'Validation failed'} />
            ) : (
              <Badge variant="neutral" size="sm" label={zh ? '待校验' : 'Unchecked'} />
            )}
            <span className="ies-text-note">
              {`${deviceForm.deviceId || '—'} · r${draft.meta.revision}`}
            </span>
          </div>

          <div className="ies-flex ies-flex--wrap" style={{ gap: '8px' }}>
            <Button
              variant="secondary"
              loading={busy}
              disabled={busy || !draft.yamlText.trim()}
              onClick={() => void handleValidatePackage()}
            >
              {pt('ies.eco.validate_device_btn')}
            </Button>
            <Button
              variant="primary"
              loading={busy}
              disabled={busy || !draft.yamlText.trim()}
              onClick={() => void handleSaveToLibrary()}
            >
              {pt('ies.eco.pkg_save_library')}
            </Button>
            <Button
              variant="secondary"
              disabled={busy || !draft.yamlText.trim()}
              onClick={handleExportZip}
            >
              {pt('ies.eco.pkg_export_zip')}
            </Button>
            {canSubmitToMarket ? (
              <Button
                variant="secondary"
                disabled={busy || !draft.yamlText.trim()}
                onClick={onOpenSubmitMarket}
              >
                {pt('ies.eco.pkg_submit_market')}
              </Button>
            ) : null}
          </div>
        </div>
      </div>

      {/* 从设备库选择已有原型弹窗 */}
      <Dialog
        open={libraryOpen}
        onClose={() => setLibraryOpen(false)}
        title={pt('ies.eco.pkg_pick_library')}
        size="md"
      >
        <div className="ies-stack">
          <Input
            value={librarySearch}
            onChange={(e) => setLibrarySearch(e.target.value)}
            placeholder={pt('ies.eco.search_placeholder')}
          />
          {filteredLibraryDevices.length === 0 ? (
            <EmptyState icon="info" title={pt('ies.eco.catalog_empty_models')} />
          ) : (
            <div className="ies-stack--sm" style={{ maxHeight: '340px', overflowY: 'auto' }}>
              {filteredLibraryDevices.map((art) => {
                const name = zh
                  ? art.metadata?.names?.['zh-CN'] || art.stable_id
                  : art.metadata?.names?.['en-US'] || art.stable_id
                return (
                  <div
                    key={art.id}
                    className="ies-flex"
                    style={{
                      justifyContent: 'space-between',
                      padding: '8px 10px',
                      border: '1px solid var(--ies-color-border)',
                      borderRadius: '6px',
                    }}
                  >
                    <div>
                      <strong>{name}</strong>
                      <div className="ies-mono" style={{ fontSize: '0.78rem', color: 'var(--ies-color-text-secondary)' }}>
                        {`${art.stable_id} · r${art.version}`}
                      </div>
                    </div>
                    <Button
                      size="sm"
                      variant="secondary"
                      loading={libraryLoadingId === art.id}
                      disabled={libraryLoadingId !== null}
                      onClick={() => void handlePickFromLibrary(art)}
                    >
                      {zh ? '载入编辑' : 'Load'}
                    </Button>
                  </div>
                )
              })}
            </div>
          )}
        </div>
      </Dialog>
    </Card>
  )
}

/**
 * 本地文本草稿数值输入：允许在聚焦期间自由输入负号、小数点或科学计数法中间态，
 * 失焦或进入合法完整数值时提交，避免同步 Number() 覆盖导致无法键入 `-5` 或 `0.85`。
 */
function WorkbenchNumericInput({
  value,
  onCommit,
  placeholder,
  ariaLabel,
  style,
}: {
  value: string
  onCommit: (num: number) => void
  placeholder?: string
  ariaLabel?: string
  style?: CSSProperties
}) {
  const [draft, setDraft] = useState(value)
  const [focused, setFocused] = useState(false)

  useEffect(() => {
    if (!focused) setDraft(value)
  }, [value, focused])

  const commitText = (raw: string) => {
    const trimmed = raw.trim()
    if (trimmed === '') {
      setDraft(value)
      return
    }
    const parsed = Number(trimmed)
    if (Number.isFinite(parsed)) {
      onCommit(parsed)
      setDraft(String(parsed))
    } else {
      setDraft(value)
    }
  }

  return (
    <Input
      aria-label={ariaLabel}
      placeholder={placeholder}
      style={style}
      value={focused ? draft : value}
      onFocus={() => {
        setDraft(value)
        setFocused(true)
      }}
      onChange={(e) => {
        const next = e.target.value
        setDraft(next)
        const trimmed = next.trim()
        if (
          trimmed !== '' &&
          !trimmed.endsWith('.') &&
          !/^-?\d*\.\d*0$/.test(trimmed) &&
          !/[eE][+-]?$/.test(trimmed) &&
          trimmed !== '-0'
        ) {
          const parsed = Number(trimmed)
          if (Number.isFinite(parsed)) {
            onCommit(parsed)
          }
        }
      }}
      onBlur={() => {
        setFocused(false)
        commitText(draft)
      }}
    />
  )
}
