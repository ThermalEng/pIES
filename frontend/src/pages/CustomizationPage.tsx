/**
 * 统一单页「模型与算法」(/custom, 一级菜单):
 *
 * 双平级页签（单当前生效版本模型，无多版本切换）:
 * 1. 「我的创作/草稿」(默认打开，保持既有 /custom 与 model-new.spec.ts 选择器兼容):
 *    - 设备模型模板草稿列表/编辑/校验/保存/发布(可再次发布)/启停/删除;
 *    - 常用基础字段表单(device.id / names / properties / interfaces)与 YAML 双向同步(equations 保持 YAML);
 *    - 本地 .device.yaml 导入导出、.algorithm.zip 上传(可选 expected_sha256)与提交状态诊断;
 *    - 联网且配置投稿网关时提供「公共市场投稿向导」(发 OTP → 验 OTP → 上传投稿 → PR 链接)。
 * 2. 「市场与已安装」:
 *    - 分类筛选 + 搜索 + 混合展示本地目录与联网远端制品及三态(远端 / 本地未安装 / 本地已安装);
 *    - 支持远端下载安装、本地安装、启用/停用、个人卸载、导出 .device.yaml;
 *    - 联网读取失败显式报错，绝不伪装为空列表; 本地模式零市场出网请求。
 */

import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'

import { useI18n, translateDiagnostic, errorMessage } from '../i18n'
import { pt } from '../i18n/pageMessages'
import {
  Alert,
  Badge,
  Button,
  Card,
  Checkbox,
  Dialog,
  EmptyState,
  FileInput,
  FormField,
  Input,
  Select,
  Spinner,
  Table,
  Tabs,
  TBody,
  TD,
  Textarea,
  TH,
  THead,
  TR,
} from '../components/ui'
import {
  applyDeviceFormToText,
  diagnosticsFromApiError,
  editEngineeringText,
  exportDeviceModel,
  exportDeviceModelZip,
  formatArtifactDiagnostics,
  getEcosystemSettings,
  getMarketIndex,
  importDeviceModel,
  importDevicePackage,
  installEcosystemArtifact,
  installMarketArtifact,
  listEcosystemArtifacts,
  mergeCatalogEntries,
  parseDeviceFormFromText,
  requestMarketSubmitOtp,
  resolveArtifactLifecycleStatus,
  setArtifactPreferences,
  setEcosystemArtifactEnabled,
  submitMarketArtifact,
  uninstallMemberArtifact,
  uploadPluginZip,
  validateDeviceModel,
  validateDevicePackage,
  verifyMarketSubmitOtp,
} from '../features/customization'
import type {
  ArtifactKindDto,
  DeviceBasicFormState,
  DeviceModelValidateResponseDto,
  EcosystemSettingsDto,
  LocalArtifactDto,
  MarketIndexItemDto,
  MarketSubmitResponseDto,
  ModelDiagnosticDto,
  UnifiedCatalogEntry,
} from '../features/customization'
import { buildYamlSkeleton, isValidDeviceId } from '../features/modeling'
import { downloadBlob } from '../shared/download'
import type { DeviceCategory, DeviceTier } from '../types'

const INITIAL_DEVICE_SKELETON = buildYamlSkeleton()
const DEVICE_CATEGORIES: readonly DeviceCategory[] = ['generation', 'conversion', 'storage', 'boundary', 'load', 'network']

type MarketSection = 'models' | 'plugins'
type PluginKindFilter = 'all' | Exclude<ArtifactKindDto, 'device_model'>

const ARTIFACT_KINDS: readonly ArtifactKindDto[] = [
  'device_model',
  'predictor',
  'generator',
  'solver',
  'evaluator',
  'algorithm',
]

const PLUGIN_KINDS: readonly PluginKindFilter[] = [
  'all',
  'predictor',
  'generator',
  'solver',
  'evaluator',
  'algorithm',
]

type PageTab = 'mine' | 'market'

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

export default function CustomizationPage() {
  const { locale } = useI18n()
  const [searchParams, setSearchParams] = useSearchParams()
  const activeTab: PageTab = searchParams.get('tab') === 'market' ? 'market' : 'mine'
  const setActiveTab = (next: PageTab) => {
    const updated = new URLSearchParams(searchParams)
    if (next === 'market') {
      updated.set('tab', 'market')
    } else {
      updated.delete('tab')
      updated.delete('section')
    }
    setSearchParams(updated, { replace: true })
  }
  const marketSection: MarketSection = searchParams.get('section') === 'plugins' ? 'plugins' : 'models'
  const setMarketSection = (next: MarketSection) => {
    const updated = new URLSearchParams(searchParams)
    updated.set('tab', 'market')
    if (next === 'plugins') updated.set('section', 'plugins')
    else updated.delete('section')
    setSearchParams(updated, { replace: true })
  }

  // 生态设置、本地目录与远端市场状态
  const [settings, setSettings] = useState<EcosystemSettingsDto | null>(null)
  const [localArtifacts, setLocalArtifacts] = useState<LocalArtifactDto[]>([])
  const [marketItems, setMarketItems] = useState<MarketIndexItemDto[]>([])
  const [marketError, setMarketError] = useState<string | null>(null)
  const [ecoLoading, setEcoLoading] = useState(true)
  const [ecoActionError, setEcoActionError] = useState<string | null>(null)
  const [ecoActionOk, setEcoActionOk] = useState<string | null>(null)
  const [ecoBusyKey, setEcoBusyKey] = useState<string | null>(null)

  // 「市场与已安装」筛选
  const [pluginKindFilter, setPluginKindFilter] = useState<PluginKindFilter>('all')
  const [searchQuery, setSearchQuery] = useState('')
  const [modelCatFilter, setModelCatFilter] = useState<'all' | DeviceCategory>('all')
  const [modelTierFilter, setModelTierFilter] = useState<'all' | DeviceTier>('all')
  const [modelCarrierFilter, setModelCarrierFilter] = useState<string>('all')
  const [modelEconFilter, setModelEconFilter] = useState<'all' | 'yes' | 'no'>('all')
  const [modelStateFilter, setModelStateFilter] = useState<'all' | 'local_installed' | 'local_uninstalled' | 'remote'>('all')
  const [modelSeedFilter, setModelSeedFilter] = useState<'all' | 'yes' | 'no'>('all')

  // 1.9.0 设备原型编辑器与静态校验
  const [yamlText, setYamlText] = useState(INITIAL_DEVICE_SKELETON)
  const [editorRevision, setEditorRevision] = useState('1')
  const [diagnostics, setDiagnostics] = useState<ModelDiagnosticDto[]>([])
  const [validateInfo, setValidateInfo] = useState<DeviceModelValidateResponseDto | null>(null)
  const [busy, setBusy] = useState(false)
  const [actionError, setActionError] = useState<string | null>(null)
  const [showBasicForm, setShowBasicForm] = useState(false)

  // 本地 .device.yaml / .device.zip 导入 & .algorithm.zip 上传
  const [importYaml, setImportYaml] = useState('')
  const [importPackageFile, setImportPackageFile] = useState<File | null>(null)
  const [importFileName, setImportFileName] = useState<string | null>(null)
  const [importRevision, setImportRevision] = useState('')
  const [pluginFile, setPluginFile] = useState<File | null>(null)
  const [pluginSha, setPluginSha] = useState('')
  const [uploadBusy, setUploadBusy] = useState(false)

  // 公共市场投稿向导弹窗（仅 online + submission_gateway_url 可用）
  const [submitOpen, setSubmitOpen] = useState(false)
  const [submitEmail, setSubmitEmail] = useState('')
  const [publicEmailConsent, setPublicEmailConsent] = useState(false)
  const [challengeToken, setChallengeToken] = useState('')
  const [otpCode, setOtpCode] = useState('')
  const [submissionToken, setSubmissionToken] = useState('')
  const [verifiedEmail, setVerifiedEmail] = useState('')
  const submitAuthSeqRef = useRef(0)
  const [subKind, setSubKind] = useState<ArtifactKindDto>('device_model')
  const [subArtifactId, setSubArtifactId] = useState('')
  const [subVersion, setSubVersion] = useState('1')
  const [subPublisher, setSubPublisher] = useState('')
  const [subLicense, setSubLicense] = useState('MPL-2.0')
  const [subDesc, setSubDesc] = useState('')
  const [subReadme, setSubReadme] = useState('')
  const [subFile, setSubFile] = useState<File | null>(null)
  const [subBusy, setSubBusy] = useState(false)
  const [subError, setSubError] = useState<string | null>(null)
  const [subResult, setSubResult] = useState<MarketSubmitResponseDto | null>(null)

  const reloadEcosystem = useCallback(async () => {
    setEcoLoading(true)
    setMarketError(null)
    try {
      const [cfg, artifacts] = await Promise.all([
        getEcosystemSettings(),
        listEcosystemArtifacts(),
      ])
      setSettings(cfg)
      setLocalArtifacts(artifacts)
      if (cfg.market_mode === 'online') {
        try {
          const market = await getMarketIndex()
          setMarketItems(market.items)
        } catch (err) {
          setMarketItems([])
          setMarketError(errorMessage(err))
        }
      } else {
        setMarketItems([])
      }
    } catch (err) {
      setEcoActionError(errorMessage(err))
    } finally {
      setEcoLoading(false)
    }
  }, [])

  useEffect(() => {
    void reloadEcosystem()
  }, [reloadEcosystem])

  // 设备基础表单双向同步视图（从 YAML 实时派生）
  const deviceForm: DeviceBasicFormState = useMemo(
    () => parseDeviceFormFromText(yamlText),
    [yamlText],
  )

  const updateDeviceForm = useCallback(
    (patch: Partial<Omit<DeviceBasicFormState, 'valid'>>) => {
      const next = {
        deviceId: patch.deviceId ?? deviceForm.deviceId,
        nameZh: patch.nameZh ?? deviceForm.nameZh,
        nameEn: patch.nameEn ?? deviceForm.nameEn,
        properties: patch.properties ?? deviceForm.properties,
        interfaces: patch.interfaces ?? deviceForm.interfaces,
      }
      setYamlText(applyDeviceFormToText(yamlText, next))
    },
    [deviceForm, yamlText],
  )

  const handleValidateDeviceYaml = useCallback(async () => {
    setBusy(true)
    setActionError(null)
    setValidateInfo(null)
    setDiagnostics([])
    try {
      const res = await validateDeviceModel(yamlText)
      setValidateInfo(res)
      setDiagnostics(res.diagnostics ?? [])
      if (!res.valid) {
        setActionError(pt('ies.custom.validation_failed'))
      }
    } catch (err) {
      setActionError(errorMessage(err))
    } finally {
      setBusy(false)
    }
  }, [yamlText])

  const handleImportFromEditor = useCallback(async () => {
    setBusy(true)
    setActionError(null)
    setEcoActionError(null)
    setEcoActionOk(null)
    setDiagnostics([])
    try {
      const rev = Math.max(1, Number.parseInt(editorRevision, 10) || 1)
      const created = await importDeviceModel({
        yaml_text: yamlText,
        revision: rev,
        source_origin: 'local_upload',
      })
      setEcoActionOk(pt('ies.eco.import_ok', { id: created.stable_id, status: created.approval_status }))
      await reloadEcosystem()
    } catch (err) {
      const diags = diagnosticsFromApiError(err)
      if (diags.length > 0) setDiagnostics(diags)
      setActionError(errorMessage(err))
    } finally {
      setBusy(false)
    }
  }, [editorRevision, reloadEcosystem, yamlText])

  const yamlIdValid = useMemo(() => {
    const m = yamlText.match(/^\s{2}id:\s*["']?([^"'\s#]+)/m)
    return !m || isValidDeviceId(m[1])
  }, [yamlText])

  const handleValidateUploadFile = async () => {
    setUploadBusy(true)
    setEcoActionError(null)
    setEcoActionOk(null)
    setDiagnostics([])
    setValidateInfo(null)
    try {
      const res = importPackageFile
        ? await validateDevicePackage(importPackageFile)
        : await validateDeviceModel(importYaml)
      setValidateInfo(res)
      setDiagnostics(res.diagnostics ?? [])
      if (!res.valid) {
        setEcoActionError(pt('ies.custom.validation_failed'))
      } else {
        setEcoActionOk(
          pt('ies.eco.validate_device_ok', {
            id: res.device_id ?? String(res.summary?.stable_id ?? ''),
            category: res.category ?? 'conversion',
            tier: res.tier ?? 'generic',
          }),
        )
      }
    } catch (err) {
      setEcoActionError(errorMessage(err))
    } finally {
      setUploadBusy(false)
    }
  }

  // 本地导入与插件上传
  const handleImportDevice = async () => {
    if (!importPackageFile && !importYaml.trim()) return
    setUploadBusy(true)
    setEcoActionError(null)
    setEcoActionOk(null)
    try {
      const revTrim = importRevision.trim()
      if (revTrim && (!/^\d+$/.test(revTrim) || Number.parseInt(revTrim, 10) < 1)) {
        setEcoActionError(locale === 'zh' ? '修订号必须为正整数' : 'Revision must be a positive integer')
        return
      }
      const created = importPackageFile
        ? await importDevicePackage({
            file: importPackageFile,
            ...(revTrim ? { revision: Number.parseInt(revTrim, 10) } : {}),
            source_origin: 'local_upload',
          })
        : await importDeviceModel({
            yaml_text: importYaml,
            revision: revTrim ? Number.parseInt(revTrim, 10) : 1,
            source_origin: 'local_upload',
          })
      setEcoActionOk(pt('ies.eco.import_ok', { id: created.stable_id, status: created.approval_status }))
      setImportYaml('')
      setImportPackageFile(null)
      setImportFileName(null)
      setImportRevision('')
      await reloadEcosystem()
    } catch (err) {
      const diags = diagnosticsFromApiError(err)
      if (diags.length > 0) setDiagnostics(diags)
      setEcoActionError(errorMessage(err))
    } finally {
      setUploadBusy(false)
    }
  }

  const handleUploadPlugin = async () => {
    if (!pluginFile) return
    setUploadBusy(true)
    setEcoActionError(null)
    setEcoActionOk(null)
    try {
      const created = await uploadPluginZip({
        file: pluginFile,
        expected_sha256: pluginSha.trim() || null,
        source_origin: 'local_upload',
      })
      setEcoActionOk(pt('ies.eco.upload_ok', { id: created.stable_id, status: created.approval_status }))
      setPluginFile(null)
      setPluginSha('')
      await reloadEcosystem()
    } catch (err) {
      setEcoActionError(errorMessage(err))
    } finally {
      setUploadBusy(false)
    }
  }

  const handleExportDevice = async (artifactId: number) => {
    setEcoBusyKey(`export-${artifactId}`)
    setEcoActionError(null)
    try {
      const res = await exportDeviceModel(artifactId)
      downloadTextFile(res.filename, res.yaml_text)
    } catch (err) {
      setEcoActionError(errorMessage(err))
    } finally {
      setEcoBusyKey(null)
    }
  }

  const handleExportDeviceZip = async (artifactId: number, stableId: string, version: string) => {
    setEcoBusyKey(`export-zip-${artifactId}`)
    setEcoActionError(null)
    try {
      const blob = await exportDeviceModelZip(artifactId)
      downloadBlob(blob, `${stableId}-r${version}.device.zip`)
    } catch (err) {
      setEcoActionError(errorMessage(err))
    } finally {
      setEcoBusyKey(null)
    }
  }

  const handleTogglePreference = async (
    artifactId: number,
    patch: { in_palette?: boolean; pinned?: boolean },
  ) => {
    setEcoBusyKey(`pref-${artifactId}`)
    setEcoActionError(null)
    try {
      const updated = await setArtifactPreferences(artifactId, patch)
      setLocalArtifacts((prev) => prev.map((a) => (a.id === updated.id ? updated : a)))
    } catch (err) {
      setEcoActionError(errorMessage(err))
    } finally {
      setEcoBusyKey(null)
    }
  }

  const handleCatalogAction = async (entry: UnifiedCatalogEntry, action: 'remote_install' | 'local_install' | 'enable' | 'disable' | 'uninstall') => {
    setEcoBusyKey(`${action}-${entry.key}`)
    setEcoActionError(null)
    setEcoActionOk(null)
    try {
      if (action === 'remote_install') {
        await installMarketArtifact({
          artifact_id: entry.id,
          kind: entry.kind,
          version_or_revision: entry.kind === 'device_model'
            ? Number((entry.remoteVersionOrRevision ?? '').replace(/^r/, '')) || 1
            : entry.remoteVersionOrRevision,
        })
      } else if (action === 'local_install' && entry.localArtifact) {
        await installEcosystemArtifact(entry.localArtifact.id)
      } else if (action === 'enable' && entry.localArtifact) {
        await setEcosystemArtifactEnabled(entry.localArtifact.id, true)
      } else if (action === 'disable' && entry.localArtifact) {
        await setEcosystemArtifactEnabled(entry.localArtifact.id, false)
      } else if (action === 'uninstall' && entry.localArtifact) {
        await uninstallMemberArtifact(entry.localArtifact.id)
      }
      await reloadEcosystem()
    } catch (err) {
      setEcoActionError(errorMessage(err))
    } finally {
      setEcoBusyKey(null)
    }
  }

  // 投稿向导动作
  const canSubmitToMarket = Boolean(
    settings && settings.market_mode === 'online' && settings.submission_gateway_url,
  )

  const clearSubmitAuth = () => {
    submitAuthSeqRef.current += 1
    setSubBusy(false)
    setChallengeToken('')
    setOtpCode('')
    setSubmissionToken('')
    setVerifiedEmail('')
    setSubFile(null)
  }

  const handleSubmitEmailChange = (nextEmail: string) => {
    setSubmitEmail(nextEmail)
    setPublicEmailConsent(false)
    clearSubmitAuth()
    setSubResult(null)
    setSubError(null)
  }

  const handlePublicEmailConsentChange = (checked: boolean) => {
    setPublicEmailConsent(checked)
    if (!checked) {
      clearSubmitAuth()
      setSubResult(null)
    }
  }

  const isSubmitTokenValidForCurrentEmail = Boolean(
    submissionToken && publicEmailConsent && verifiedEmail && verifiedEmail === submitEmail.trim(),
  )

  const handleRequestOtp = async () => {
    const email = submitEmail.trim()
    if (!email || !publicEmailConsent) return
    const seq = submitAuthSeqRef.current
    setSubBusy(true)
    setSubError(null)
    try {
      const res = await requestMarketSubmitOtp(email, publicEmailConsent)
      if (submitAuthSeqRef.current !== seq) return
      setChallengeToken(res.challenge_token)
    } catch (err) {
      if (submitAuthSeqRef.current !== seq) return
      setSubError(errorMessage(err))
    } finally {
      if (submitAuthSeqRef.current === seq) {
        setSubBusy(false)
      }
    }
  }

  const handleVerifyOtp = async () => {
    const email = submitEmail.trim()
    if (!email || !publicEmailConsent || !otpCode.trim() || !challengeToken) return
    const seq = submitAuthSeqRef.current
    setSubBusy(true)
    setSubError(null)
    try {
      const res = await verifyMarketSubmitOtp({
        email,
        otp_code: otpCode.trim(),
        challenge_token: challengeToken,
      })
      if (submitAuthSeqRef.current !== seq) return
      setSubmissionToken(res.submission_token)
      setVerifiedEmail(email)
    } catch (err) {
      if (submitAuthSeqRef.current !== seq) return
      setSubError(errorMessage(err))
    } finally {
      if (submitAuthSeqRef.current === seq) {
        setSubBusy(false)
      }
    }
  }

  const handleSubmitMarketPr = async () => {
    if (!isSubmitTokenValidForCurrentEmail || !subFile) return
    const seq = submitAuthSeqRef.current
    setSubBusy(true)
    setSubError(null)
    setSubResult(null)
    try {
      const res = await submitMarketArtifact({
        submission_token: submissionToken,
        kind: subKind,
        artifact_id: subArtifactId.trim(),
        version_or_revision: subVersion.trim(),
        publisher: subPublisher.trim(),
        license: subLicense.trim(),
        description: subDesc.trim(),
        readme_markdown: subReadme,
        file: subFile,
      })
      if (submitAuthSeqRef.current !== seq) return
      setSubResult(res)
    } catch (err) {
      if (submitAuthSeqRef.current !== seq) return
      setSubError(errorMessage(err))
    } finally {
      if (submitAuthSeqRef.current === seq) {
        setSubBusy(false)
      }
    }
  }

  // 合并「市场与已安装」列表
  const mergedEntries = useMemo(
    () =>
      mergeCatalogEntries({
        localArtifacts,
        marketItems,
        marketMode: settings?.market_mode ?? 'local',
      }),
    [localArtifacts, marketItems, settings?.market_mode],
  )

  const searchedEntries = useMemo(() => {
    const q = searchQuery.trim().toLowerCase()
    if (!q) return mergedEntries
    return mergedEntries.filter((entry) =>
      [
        entry.id,
        entry.displayNameZh,
        entry.displayNameEn,
        entry.description,
        entry.publisher ?? '',
        entry.maintainerEmail ?? '',
        ...entry.tags,
      ].some((v) => v.toLowerCase().includes(q)),
    )
  }, [mergedEntries, searchQuery])

  const modelEntries = useMemo(
    () => searchedEntries.filter((entry) => entry.kind === 'device_model'),
    [searchedEntries],
  )

  const allModelCarriers = useMemo(() => {
    const s = new Set<string>()
    for (const e of modelEntries) {
      for (const c of e.deviceSummary?.carriers ?? []) s.add(c)
    }
    return [...s].sort()
  }, [modelEntries])

  const filteredModelEntries = useMemo(
    () =>
      modelEntries.filter((entry) => {
        const ds = entry.deviceSummary
        if (modelCatFilter !== 'all' && ds?.category !== modelCatFilter) return false
        if (modelTierFilter !== 'all' && ds?.tier !== modelTierFilter) return false
        if (modelCarrierFilter !== 'all' && !(ds?.carriers ?? []).includes(modelCarrierFilter)) return false
        if (modelEconFilter === 'yes' && !ds?.has_economics) return false
        if (modelEconFilter === 'no' && ds?.has_economics) return false
        if (modelStateFilter !== 'all' && entry.memberState !== modelStateFilter) return false
        const hasSeed = Boolean(ds?.seed_datasets && ds.seed_datasets.length > 0)
        if (modelSeedFilter === 'yes' && !hasSeed) return false
        if (modelSeedFilter === 'no' && hasSeed) return false
        return true
      }),
    [modelEntries, modelCatFilter, modelTierFilter, modelCarrierFilter, modelEconFilter, modelStateFilter, modelSeedFilter],
  )

  const pluginEntries = useMemo(
    () => searchedEntries.filter((entry) => entry.kind !== 'device_model'),
    [searchedEntries],
  )

  const visibleCatalogEntries = useMemo(() => {
    if (marketSection === 'models') return filteredModelEntries
    if (pluginKindFilter === 'all') return pluginEntries
    return pluginEntries.filter((entry) => entry.kind === pluginKindFilter)
  }, [marketSection, filteredModelEntries, pluginEntries, pluginKindFilter])

  return (
    <div className="ies-custom-page">
      <div className="ies-page-title-row">
        <div>
          <h1 className="ies-page-title">{pt('ies.eco.page_title')}</h1>
          <p className="ies-page-subtitle">{pt('ies.custom.desc')}</p>
        </div>
        {settings ? (
          <Badge
            variant={settings.market_mode === 'online' ? 'info' : 'neutral'}
            label={pt(settings.market_mode === 'online' ? 'ies.eco.mode_online' : 'ies.eco.mode_local')}
          />
        ) : null}
      </div>

      <Tabs<PageTab>
        activeId={activeTab}
        ariaLabel={pt('ies.eco.page_title')}
        onChange={(next) => {
          setActiveTab(next)
          setEcoActionError(null)
          setEcoActionOk(null)
        }}
        items={[
          { id: 'mine', label: pt('ies.eco.tab_mine') },
          { id: 'market', label: pt('ies.eco.tab_market') },
        ]}
      />

      {ecoActionError ? (
        <div className="ies-section">
          <Alert variant="error" title={ecoActionError} closable onClose={() => setEcoActionError(null)} />
        </div>
      ) : null}
      {ecoActionOk ? (
        <div className="ies-section">
          <Alert variant="success" title={ecoActionOk} closable onClose={() => setEcoActionOk(null)} />
        </div>
      ) : null}

      {activeTab === 'market' ? (
        <div className="ies-stack" style={{ marginTop: 'var(--ies-space-4)' }}>
          {settings?.market_mode === 'local' ? (
            <Alert variant="info" title={pt('ies.eco.local_mode_notice')} />
          ) : null}
          {marketError ? (
            <Alert variant="error" title={pt('ies.eco.market_load_error', { reason: marketError })}>
              <Button size="sm" variant="secondary" onClick={() => void reloadEcosystem()}>
                {pt('ies.eco.retry')}
              </Button>
            </Alert>
          ) : null}

          <Tabs<MarketSection>
            idPrefix="ies-eco-market-section"
            activeId={marketSection}
            ariaLabel={pt('ies.eco.market_section_label')}
            onChange={setMarketSection}
            items={[
              { id: 'models', label: pt('ies.eco.section_models'), badge: modelEntries.length },
              { id: 'plugins', label: pt('ies.eco.section_plugins'), badge: pluginEntries.length },
            ]}
          />

          <div
            id={`ies-eco-market-section-panel-${marketSection}`}
            role="tabpanel"
            aria-labelledby={`ies-eco-market-section-tab-${marketSection}`}
            data-market-section={marketSection}
            className="ies-stack"
          >
            <Card>
              <div className="ies-form-row" style={{ gap: 'var(--ies-space-3)' }}>
                <div style={{ flex: '1 1 220px', minWidth: '200px' }}>
                  <Input
                    value={searchQuery}
                    onChange={(e) => setSearchQuery(e.target.value)}
                    placeholder={pt('ies.eco.search_placeholder')}
                    aria-label={pt('ies.eco.search_placeholder')}
                  />
                </div>
                {marketSection === 'models' ? (
                  <div className="ies-form-row" style={{ gap: 'var(--ies-space-2)', flexWrap: 'wrap' }}>
                    <Select
                      aria-label={pt('ies.eco.filter_category')}
                      value={modelCatFilter}
                      onChange={(e) => setModelCatFilter(e.target.value as 'all' | DeviceCategory)}
                    >
                      <option value="all">{pt('ies.eco.filter_category')}: {pt('ies.eco.all')}</option>
                      {DEVICE_CATEGORIES.map((c) => (
                        <option key={c} value={c}>{c}</option>
                      ))}
                    </Select>
                    <Select
                      aria-label={pt('ies.eco.filter_tier')}
                      value={modelTierFilter}
                      onChange={(e) => setModelTierFilter(e.target.value as 'all' | DeviceTier)}
                    >
                      <option value="all">{pt('ies.eco.filter_tier')}: {pt('ies.eco.all')}</option>
                      <option value="generic">generic</option>
                      <option value="specialized">specialized</option>
                    </Select>
                    <Select
                      aria-label={pt('ies.eco.filter_carrier')}
                      value={modelCarrierFilter}
                      onChange={(e) => setModelCarrierFilter(e.target.value)}
                    >
                      <option value="all">{pt('ies.eco.filter_carrier')}: {pt('ies.eco.all')}</option>
                      {allModelCarriers.map((c) => (
                        <option key={c} value={c}>{c}</option>
                      ))}
                    </Select>
                    <Select
                      aria-label={pt('ies.eco.filter_has_econ')}
                      value={modelEconFilter}
                      onChange={(e) => setModelEconFilter(e.target.value as 'all' | 'yes' | 'no')}
                    >
                      <option value="all">{pt('ies.eco.filter_has_econ')}: {pt('ies.eco.all')}</option>
                      <option value="yes">{pt('ies.eco.yes')}</option>
                      <option value="no">{pt('ies.eco.no')}</option>
                    </Select>
                    <Select
                      aria-label={pt('ies.eco.filter_state')}
                      value={modelStateFilter}
                      onChange={(e) => setModelStateFilter(e.target.value as 'all' | 'local_installed' | 'local_uninstalled' | 'remote')}
                    >
                      <option value="all">{pt('ies.eco.filter_state')}: {pt('ies.eco.all')}</option>
                      <option value="local_installed">{pt('ies.eco.state_local_installed')}</option>
                      <option value="local_uninstalled">{pt('ies.eco.state_local_uninstalled')}</option>
                      <option value="remote">{pt('ies.eco.state_remote')}</option>
                    </Select>
                    <Select
                      aria-label={pt('ies.eco.filter_seed')}
                      value={modelSeedFilter}
                      onChange={(e) => setModelSeedFilter(e.target.value as 'all' | 'yes' | 'no')}
                    >
                      <option value="all">{pt('ies.eco.filter_seed')}: {pt('ies.eco.all')}</option>
                      <option value="yes">{pt('ies.eco.yes')}</option>
                      <option value="no">{pt('ies.eco.no')}</option>
                    </Select>
                  </div>
                ) : (
                  <div className="ies-segmented" role="group" aria-label={pt('ies.eco.filter_plugin_kind')}>
                    {PLUGIN_KINDS.map((kind) => (
                      <button
                        key={kind}
                        type="button"
                        className={`ies-segmented__btn${pluginKindFilter === kind ? ' is-active' : ''}`}
                        aria-pressed={pluginKindFilter === kind}
                        onClick={() => setPluginKindFilter(kind)}
                      >
                        {pt(`ies.eco.kind.${kind}`)}
                      </button>
                    ))}
                  </div>
                )}
                <Button size="sm" variant="secondary" onClick={() => void reloadEcosystem()} loading={ecoLoading}>
                  {pt('ies.eco.refresh')}
                </Button>
              </div>
            </Card>

            {ecoLoading ? (
              <div className="ies-page-placeholder"><Spinner size="lg" /></div>
            ) : visibleCatalogEntries.length === 0 && !marketError ? (
              <EmptyState
                icon="info"
                title={pt(marketSection === 'models' ? 'ies.eco.catalog_empty_models' : 'ies.eco.catalog_empty_plugins')}
              />
            ) : (
              <div className="ies-custom-list">
                {visibleCatalogEntries.map((entry) => {
                  const title = locale === 'en' ? entry.displayNameEn : entry.displayNameZh
                  const localLife = entry.localArtifact ? resolveArtifactLifecycleStatus(entry.localArtifact) : null
                  const isLocalReady = localLife === null || localLife === 'ready'
                  const stateLabel =
                    entry.memberState === 'remote'
                      ? pt('ies.eco.state_remote')
                      : entry.memberState === 'local_installed'
                        ? pt('ies.eco.state_local_installed')
                        : pt('ies.eco.state_local_uninstalled')
                  const stateVariant =
                    entry.memberState === 'local_installed'
                      ? 'success'
                      : entry.memberState === 'local_uninstalled'
                        ? 'info'
                        : 'neutral'
                  const lifeVariant =
                    localLife === 'build_failed' || localLife === 'rejected'
                      ? 'danger'
                      : localLife === 'building'
                        ? 'info'
                        : 'warning'
                  const detailHref = `/custom/artifacts/${entry.kind}/${encodeURIComponent(entry.id)}`
                  return (
                    <div key={entry.key} className="ies-custom-card ies-custom-card--compact" data-artifact-key={entry.key}>
                      <div className="ies-custom-card__row">
                        <div className="ies-custom-card__title-col">
                          <Link to={detailHref} className="ies-custom-card__title-link">
                            <strong>{title}</strong>
                          </Link>
                          <span className="ies-custom-card__id-line">
                            {entry.id}
                            {entry.publisher ? ` · ${entry.publisher}` : ''}
                            {entry.description ? ` — ${entry.description}` : ''}
                          </span>
                          {(entry.maintainerEmail || entry.license || entry.sha256) ? (
                            <div className="ies-custom-card__meta" style={{ marginTop: 2 }}>
                              {entry.maintainerEmail ? (
                                <span>
                                  {pt('ies.eco.maintainer')}：{' '}
                                  <a
                                    href={`mailto:${entry.maintainerEmail}`}
                                    className="ies-inline-link"
                                    title={pt('ies.eco.maintainer_hint')}
                                    data-testid="catalog-maintainer-email"
                                  >
                                    {entry.maintainerEmail}
                                  </a>
                                </span>
                              ) : null}
                              {entry.license ? <span>{pt('ies.eco.license')}：{entry.license}</span> : null}
                              {entry.sha256 ? <span>SHA-256：<code>{entry.sha256.slice(0, 12)}…</code></span> : null}
                            </div>
                          ) : null}
                          {entry.kind === 'device_model' && entry.deviceSummary ? (
                            <div className="ies-custom-card__meta" style={{ marginTop: 4, flexWrap: 'wrap', gap: '6px' }}>
                              {entry.deviceSummary.category ? (
                                <Badge variant="neutral" size="sm" label={entry.deviceSummary.category} />
                              ) : null}
                              {entry.deviceSummary.tier ? (
                                <Badge variant={entry.deviceSummary.tier === 'generic' ? 'primary' : 'neutral'} size="sm" label={entry.deviceSummary.tier} />
                              ) : null}
                              {entry.deviceSummary.asset_origin ? (
                                <Badge variant="neutral" size="sm" label={entry.deviceSummary.asset_origin} />
                              ) : null}
                              {entry.deviceSummary.ports && entry.deviceSummary.ports.length > 0 ? (
                                <span className="ies-text-note">
                                  {pt('ies.eco.summary_ports')}: {entry.deviceSummary.ports.map((p) => `${p.id}(${p.type}:${p.carrier})`).join(', ')}
                                </span>
                              ) : null}
                              {entry.deviceSummary.key_properties && entry.deviceSummary.key_properties.length > 0 ? (
                                <span className="ies-text-note">
                                  {pt('ies.eco.summary_props')}: {entry.deviceSummary.key_properties.map((p) => `${p.id}=${p.value ?? ''}${p.unit ? p.unit : ''}`).join(', ')}
                                </span>
                              ) : null}
                              {entry.deviceSummary.has_economics ? (
                                <>
                                  <Badge variant="info" size="sm" label={pt('ies.eco.summary_econ')} />
                                  {entry.deviceSummary.economics_summary ? (
                                    <span className="ies-text-note">
                                      {[
                                        ...(entry.deviceSummary.economics_summary.construction ?? []).flatMap((c) => [
                                          ...(c.fixed ? [`${c.id}:${c.fixed.value}${c.fixed.unit}`] : []),
                                          ...(c.linear ?? []).map((l) => `${l.property}:${l.unit_cost.value}${l.unit_cost.unit}`),
                                        ]),
                                        ...(entry.deviceSummary.economics_summary.maintenance ?? [])
                                          .filter((m) => m.unit_cost)
                                          .map((m) => `${m.id}:${m.unit_cost!.value}${m.unit_cost!.unit}`),
                                        ...(entry.deviceSummary.economics_summary.energy_tariffs ?? []).map(
                                          (tf) => `${tf.interface}:${tf.value ? `${tf.value.value}${tf.value.unit}` : tf.pricing_kind}`,
                                        ),
                                      ].join(' · ')}
                                    </span>
                                  ) : null}
                                </>
                              ) : null}
                              {entry.deviceSummary.seed_datasets && entry.deviceSummary.seed_datasets.length > 0 ? (
                                <Badge variant="info" size="sm" label={pt('ies.eco.summary_seeds', { count: entry.deviceSummary.seed_datasets.length })} />
                              ) : null}
                              {entry.tags.length > 0 ? (
                                <span className="ies-text-note">#{entry.tags.join(' #')}</span>
                              ) : null}
                            </div>
                          ) : null}
                        </div>
                        <div className="ies-custom-card__right">
                          <div className="ies-flex">
                            <Badge variant="neutral" size="sm" label={pt(`ies.eco.kind.${entry.kind}`)} />
                            <Badge variant="neutral" size="sm" label={entry.versionOrRevision} />
                            {localLife && localLife !== 'ready' ? (
                              <Badge
                                variant={lifeVariant}
                                size="sm"
                                icon={localLife === 'build_failed' || localLife === 'rejected' ? 'cross' : 'clock'}
                                label={pt(`ies.eco.life.${localLife}`)}
                              />
                            ) : (
                              <Badge
                                variant={stateVariant}
                                size="sm"
                                icon={entry.memberState === 'local_installed' ? 'check' : 'info'}
                                label={stateLabel}
                              />
                            )}
                            {entry.localArtifact && entry.memberState === 'local_installed' && !entry.localArtifact.enabled ? (
                              <Badge variant="warning" size="sm" icon="warning" label={pt('ies.custom.status.disabled')} />
                            ) : null}
                          </div>
                          <div className="ies-table__actions">
                            {isLocalReady && entry.memberState === 'remote' ? (
                              <Button
                                size="sm"
                                variant="secondary"
                                loading={ecoBusyKey === `remote_install-${entry.key}`}
                                disabled={ecoBusyKey !== null}
                                onClick={() => void handleCatalogAction(entry, 'remote_install')}
                              >
                                {pt('ies.eco.download_install')}
                              </Button>
                            ) : null}
                            {isLocalReady && entry.memberState === 'local_uninstalled' && entry.localArtifact ? (
                              <Button
                                size="sm"
                                variant="secondary"
                                loading={ecoBusyKey === `local_install-${entry.key}`}
                                disabled={ecoBusyKey !== null}
                                onClick={() => void handleCatalogAction(entry, 'local_install')}
                              >
                                {pt('ies.eco.install')}
                              </Button>
                            ) : null}
                            {isLocalReady && entry.memberState === 'local_installed' && entry.localArtifact ? (
                              <>
                                <Button
                                  size="sm"
                                  variant="secondary"
                                  loading={ecoBusyKey === `${entry.localArtifact.enabled ? 'disable' : 'enable'}-${entry.key}`}
                                  disabled={ecoBusyKey !== null}
                                  onClick={() =>
                                    void handleCatalogAction(
                                      entry,
                                      entry.localArtifact?.enabled ? 'disable' : 'enable',
                                    )
                                  }
                                >
                                  {entry.localArtifact.enabled ? pt('ies.custom.disable') : pt('ies.custom.enable')}
                                </Button>
                                <Button
                                  size="sm"
                                  variant="danger-outline"
                                  loading={ecoBusyKey === `uninstall-${entry.key}`}
                                  disabled={ecoBusyKey !== null}
                                  onClick={() => void handleCatalogAction(entry, 'uninstall')}
                                >
                                  {pt('ies.eco.uninstall')}
                                </Button>
                              </>
                            ) : null}
                            {isLocalReady && entry.updateAvailable ? (
                              <Button
                                size="sm"
                                variant="secondary"
                                loading={ecoBusyKey === `remote_install-${entry.key}`}
                                disabled={ecoBusyKey !== null}
                                onClick={() => void handleCatalogAction(entry, 'remote_install')}
                              >
                                {pt('ies.eco.upgrade_to', { ver: entry.remoteVersionOrRevision ?? '' })}
                              </Button>
                            ) : null}
                            {entry.kind === 'device_model' && entry.memberState === 'local_installed' && entry.localArtifact ? (
                              <>
                                <Button
                                  size="sm"
                                  variant={entry.localArtifact.pinned ? 'primary' : 'secondary'}
                                  disabled={ecoBusyKey !== null}
                                  onClick={() => void handleTogglePreference(entry.localArtifact!.id, { pinned: !entry.localArtifact!.pinned })}
                                >
                                  {entry.localArtifact.pinned ? `★ ${pt('ies.eco.unpin')}` : `☆ ${pt('ies.eco.pin')}`}
                                </Button>
                                <Button
                                  size="sm"
                                  variant={entry.localArtifact.in_palette ? 'primary' : 'secondary'}
                                  disabled={ecoBusyKey !== null}
                                  onClick={() => void handleTogglePreference(entry.localArtifact!.id, { in_palette: !entry.localArtifact!.in_palette })}
                                >
                                  {entry.localArtifact.in_palette ? pt('ies.eco.palette_remove') : pt('ies.eco.palette_add')}
                                </Button>
                              </>
                            ) : null}
                            {entry.kind === 'device_model' && entry.localArtifact ? (
                              <>
                                <Button
                                  size="sm"
                                  variant="secondary"
                                  loading={ecoBusyKey === `export-${entry.localArtifact.id}`}
                                  disabled={ecoBusyKey !== null}
                                  onClick={() => void handleExportDevice(entry.localArtifact!.id)}
                                >
                                  {pt('ies.eco.export_device')}
                                </Button>
                                <Button
                                  size="sm"
                                  variant="secondary"
                                  loading={ecoBusyKey === `export-zip-${entry.localArtifact.id}`}
                                  disabled={ecoBusyKey !== null}
                                  onClick={() => void handleExportDeviceZip(entry.localArtifact!.id, entry.id, entry.localArtifact!.version)}
                                >
                                  {pt('ies.eco.export_zip')}
                                </Button>
                              </>
                            ) : null}
                            <Link
                              to={detailHref}
                              className="ies-btn ies-btn--ghost ies-btn--sm"
                              data-testid="artifact-detail-link"
                            >
                              {pt('ies.eco.detail_btn')}
                            </Link>
                          </div>
                        </div>
                      </div>
                    </div>
                  )
                })}
              </div>
            )}
          </div>
        </div>
      ) : (
        <div className="ies-stack" style={{ marginTop: 'var(--ies-space-4)' }}>
          {/* 1. 1.9.0 自包含设备原型编辑器与静态校验（不依赖全局模板注册） */}
          <Card
            title={pt('ies.eco.device_editor_title')}
            actions={
              <div className="ies-flex">
                {canSubmitToMarket ? (
                  <Button
                    variant="secondary"
                    size="sm"
                    onClick={() => {
                      setPublicEmailConsent(false)
                      clearSubmitAuth()
                      setSubResult(null)
                      setSubError(null)
                      setSubmitOpen(true)
                    }}
                  >
                    {pt('ies.eco.submit_market_btn')}
                  </Button>
                ) : null}
                <Button variant="secondary" size="sm" onClick={() => setShowBasicForm((v) => !v)}>
                  {pt('ies.eco.toggle_basic_form')}
                </Button>
                <Button
                  variant="ghost"
                  size="sm"
                  onClick={() => {
                    setYamlText(buildYamlSkeleton())
                    setDiagnostics([])
                    setValidateInfo(null)
                    setActionError(null)
                  }}
                >
                  {pt('ies.modeling.yaml.reset')}
                </Button>
              </div>
            }
          >
            <div className="ies-custom-editor">
              {showBasicForm && deviceForm.valid ? (
                <div className="ies-subblock">
                  <h3>{pt('ies.eco.basic_form_title')}</h3>
                  <div className="ies-form-grid">
                    <FormField label="device.id" htmlFor="ies-device-form-id">
                      <Input
                        id="ies-device-form-id"
                        value={deviceForm.deviceId}
                        onChange={(e) => updateDeviceForm({ deviceId: e.target.value })}
                      />
                    </FormField>
                    <FormField label="names.zh-CN" htmlFor="ies-device-form-zh">
                      <Input
                        id="ies-device-form-zh"
                        value={deviceForm.nameZh}
                        onChange={(e) => updateDeviceForm({ nameZh: e.target.value })}
                      />
                    </FormField>
                    <FormField label="names.en-US" htmlFor="ies-device-form-en">
                      <Input
                        id="ies-device-form-en"
                        value={deviceForm.nameEn}
                        onChange={(e) => updateDeviceForm({ nameEn: e.target.value })}
                      />
                    </FormField>
                  </div>
                  <div style={{ marginTop: 'var(--ies-space-3)' }}>
                    <div className="ies-flex" style={{ justifyContent: 'space-between' }}>
                      <strong>properties ({deviceForm.properties.length})</strong>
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
                      <div key={idx} className="ies-form-row" style={{ marginTop: 'var(--ies-space-2)', flexWrap: 'wrap' }}>
                        <Input
                          value={row.name}
                          aria-label={`prop-name-${idx}`}
                          placeholder="name"
                          onChange={(e) => {
                            const next = [...deviceForm.properties]
                            next[idx] = { ...row, name: e.target.value }
                            updateDeviceForm({ properties: next })
                          }}
                        />
                        <Input
                          value={row.value}
                          aria-label={`prop-value-${idx}`}
                          placeholder="value"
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
                          onChange={(e) => {
                            const next = [...deviceForm.properties]
                            next[idx] = { ...row, unit: e.target.value }
                            updateDeviceForm({ properties: next })
                          }}
                        />
                        {(['label', 'description'] as const).map((field) => {
                          const language = locale === 'zh' ? 'zh-CN' : 'en-US'
                          const label = field === 'label'
                            ? (locale === 'zh' ? '显示名' : 'Display name')
                            : (locale === 'zh' ? '工程说明' : 'Engineering description')
                          return (
                            <Input
                              key={field}
                              aria-label={`${row.name} ${label}`}
                              placeholder={label}
                              value={row.engineeringSemantics?.[field]?.[language] ?? ''}
                              onChange={(e) => {
                                const next = [...deviceForm.properties]
                                next[idx] = { ...row, engineeringSemantics: editEngineeringText(row.engineeringSemantics, field, language, e.target.value) }
                                updateDeviceForm({ properties: next })
                              }}
                            />
                          )
                        })}
                      </div>
                    ))}
                  </div>
                  <div style={{ marginTop: 'var(--ies-space-3)' }}>
                    <div className="ies-flex" style={{ justifyContent: 'space-between' }}>
                      <strong>interfaces ({deviceForm.interfaces.length})</strong>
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
                      <div key={idx} className="ies-form-row" style={{ marginTop: 'var(--ies-space-2)', flexWrap: 'wrap' }}>
                        <Input
                          value={row.name}
                          aria-label={`iface-name-${idx}`}
                          placeholder="name"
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
                          onChange={(e) => {
                            const next = [...deviceForm.interfaces]
                            next[idx] = { ...row, carrier: e.target.value }
                            updateDeviceForm({ interfaces: next })
                          }}
                        />
                        {(['label', 'direction'] as const).map((field) => {
                          const language = locale === 'zh' ? 'zh-CN' : 'en-US'
                          const label = field === 'label'
                            ? (locale === 'zh' ? '显示名' : 'Display name')
                            : (locale === 'zh' ? '方向说明' : 'Direction guidance')
                          return (
                            <Input
                              key={field}
                              aria-label={`${row.name} ${label}`}
                              placeholder={label}
                              value={row.engineeringSemantics?.[field]?.[language] ?? ''}
                              onChange={(e) => {
                                const next = [...deviceForm.interfaces]
                                next[idx] = { ...row, engineeringSemantics: editEngineeringText(row.engineeringSemantics, field, language, e.target.value) }
                                updateDeviceForm({ interfaces: next })
                              }}
                            />
                          )
                        })}
                      </div>
                    ))}
                  </div>
                </div>
              ) : null}

              <label className="ies-form-label" htmlFor="ies-custom-yaml">
                {pt('ies.custom.yaml_label')}
              </label>
              <Textarea
                id="ies-custom-yaml"
                className="ies-custom-editor__yaml"
                value={yamlText}
                onChange={(e) => setYamlText(e.target.value)}
                rows={18}
                aria-label={pt('ies.custom.yaml_label')}
                spellCheck={false}
              />
              {!yamlIdValid ? <p className="ies-custom-warn">{pt('ies.custom.id_invalid')}</p> : null}

              <FormField label={locale === 'zh' ? '修订号 (revision)' : 'Revision'} htmlFor="ies-editor-rev">
                <Input
                  id="ies-editor-rev"
                  value={editorRevision}
                  onChange={(e) => setEditorRevision(e.target.value)}
                  inputMode="numeric"
                />
              </FormField>

              {actionError ? (
                <Alert variant="error" title={actionError} closable onClose={() => setActionError(null)}>
                  {diagnostics.length > 0 ? <DiagnosticList diagnostics={diagnostics} /> : null}
                </Alert>
              ) : null}
              {diagnostics.length > 0 && !actionError ? <DiagnosticList diagnostics={diagnostics} /> : null}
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

              <div className="ies-custom-editor__actions">
                <Button variant="secondary" disabled={busy || !yamlText.trim()} loading={busy} onClick={() => void handleValidateDeviceYaml()}>
                  {pt('ies.eco.validate_device_btn')}
                </Button>
                <Button variant="primary" disabled={busy || !yamlText.trim()} loading={busy} onClick={() => void handleImportFromEditor()}>
                  {pt('ies.eco.import_device_btn')}
                </Button>
              </div>
            </div>
          </Card>

          {/* 2. 本地 .device.yaml / .device.zip 导入与 .algorithm.zip 上传 */}
          <div className="ies-grid ies-grid--cols-2 ies-grid--equal">
            <Card title={pt('ies.eco.import_device_title')}>
              <FormField label={pt('ies.eco.yaml_file_or_text')} htmlFor="ies-eco-import-yaml">
                <div className="ies-stack--sm">
                  <FileInput
                    id="ies-eco-import-file"
                    accept=".yaml,.yml,.zip"
                    fileName={importFileName}
                    ariaLabel={pt('ies.eco.choose_device_file')}
                    onChange={(e) => {
                      const file = e.target.files?.[0] ?? null
                      setImportFileName(file?.name ?? null)
                      if (!file) {
                        setImportPackageFile(null)
                        return
                      }
                      if (file.name.toLowerCase().endsWith('.zip')) {
                        setImportPackageFile(file)
                        setImportYaml('')
                        setImportRevision('')
                      } else {
                        setImportPackageFile(null)
                        void file.text().then((txt) => setImportYaml(txt))
                      }
                    }}
                  />
                  <Textarea
                    id="ies-eco-import-yaml"
                    className="ies-code-textarea"
                    value={importYaml}
                    onChange={(e) => {
                      setImportPackageFile(null)
                      setImportYaml(e.target.value)
                    }}
                    rows={4}
                    placeholder="schema: ies.device-model"
                  />
                </div>
              </FormField>
              <FormField label={locale === 'zh' ? '修订号（可选）' : 'Revision (optional)'} htmlFor="ies-eco-import-rev">
                <Input
                  id="ies-eco-import-rev"
                  value={importRevision}
                  onChange={(e) => setImportRevision(e.target.value)}
                  inputMode="numeric"
                  placeholder={importPackageFile ? (locale === 'zh' ? '留空按 ZIP 清单修订号' : 'Blank uses ZIP manifest revision') : '1'}
                />
              </FormField>
              <div className="ies-card-footer-action ies-flex" style={{ gap: '8px' }}>
                <Button
                  variant="ghost"
                  size="md"
                  loading={uploadBusy}
                  disabled={uploadBusy || (!importPackageFile && !importYaml.trim())}
                  onClick={() => void handleValidateUploadFile()}
                >
                  {pt('ies.eco.validate_device_btn')}
                </Button>
                <Button
                  variant="secondary"
                  size="md"
                  loading={uploadBusy}
                  disabled={uploadBusy || (!importPackageFile && !importYaml.trim())}
                  onClick={() => void handleImportDevice()}
                >
                  {pt('ies.eco.import_device_btn')}
                </Button>
              </div>
            </Card>

            <Card title={pt('ies.eco.upload_plugin_title')}>
              <FormField label={pt('ies.eco.plugin_zip_file')} htmlFor="ies-eco-plugin-file">
                <FileInput
                  id="ies-eco-plugin-file"
                  accept=".zip"
                  fileName={pluginFile?.name ?? null}
                  onChange={(e) => setPluginFile(e.target.files?.[0] ?? null)}
                />
              </FormField>
              <FormField label={pt('ies.eco.expected_sha_optional')} htmlFor="ies-eco-plugin-sha">
                <Input
                  id="ies-eco-plugin-sha"
                  value={pluginSha}
                  onChange={(e) => setPluginSha(e.target.value)}
                  placeholder="64-hex sha256"
                />
              </FormField>
              <div className="ies-card-footer-action">
                <Button
                  variant="secondary"
                  size="md"
                  loading={uploadBusy}
                  disabled={uploadBusy || !pluginFile}
                  onClick={() => void handleUploadPlugin()}
                >
                  {pt('ies.eco.upload_plugin_btn')}
                </Button>
              </div>
            </Card>
          </div>

          {/* 3. 本地上传/导入提交状态与诊断 */}
          <Card title={pt('ies.eco.submissions_title')} flush={localArtifacts.length > 0}>
            {localArtifacts.length === 0 ? (
              <p className="ies-text-secondary" style={{ margin: 0 }}>{pt('ies.eco.submissions_empty')}</p>
            ) : (
              <Table>
                <THead>
                  <TR>
                    <TH>ID</TH>
                    <TH>{pt('ies.eco.col_kind')}</TH>
                    <TH>{pt('ies.eco.col_version')}</TH>
                    <TH>{pt('ies.eco.col_status')}</TH>
                    <TH>{pt('ies.eco.col_diag')}</TH>
                    <TH className="ies-th-right">{pt('ies.eco.col_actions')}</TH>
                  </TR>
                </THead>
                <TBody>
                  {localArtifacts.map((art) => {
                    const life = resolveArtifactLifecycleStatus(art)
                    const diagText = formatArtifactDiagnostics(art.diagnostics)
                    const badgeVariant =
                      life === 'ready'
                        ? 'success'
                        : life === 'build_failed' || life === 'rejected'
                          ? 'danger'
                          : life === 'pending_approval' || life === 'disabled'
                            ? 'warning'
                            : 'info'
                    return (
                      <TR key={art.id}>
                        <TD className="ies-col-nowrap"><code className="ies-mono">{art.stable_id}</code></TD>
                        <TD className="ies-col-nowrap">{pt(`ies.eco.kind.${art.kind}`)}</TD>
                        <TD className="ies-col-nowrap ies-mono">{art.kind === 'device_model' ? `r${art.version}` : art.version}</TD>
                        <TD className="ies-col-nowrap">
                          <Badge
                            variant={badgeVariant}
                            size="sm"
                            icon={
                              life === 'ready'
                                ? 'check'
                                : life === 'build_failed' || life === 'rejected'
                                  ? 'cross'
                                  : life === 'disabled'
                                    ? 'warning'
                                    : 'clock'
                            }
                            label={pt(`ies.eco.life.${life}`)}
                          />
                        </TD>
                        <TD className="ies-col-diag">
                          {diagText && diagText.length > 80 ? (
                            <details className="ies-diag-disclosure">
                              <summary>
                                {art.diagnostics?.selftest === 'passed'
                                  ? (locale === 'zh' ? '自检通过（查看构建日志）' : 'Selftest passed (view logs)')
                                  : `${diagText.slice(0, 56)}…`}
                              </summary>
                              <pre className="ies-diag-disclosure__pre">{diagText}</pre>
                            </details>
                          ) : (diagText ?? '—')}
                        </TD>
                        <TD align="right" className="ies-col-nowrap">
                          {art.kind === 'device_model' ? (
                            <div className="ies-table__actions">
                              <Button
                                size="sm"
                                variant="secondary"
                                loading={ecoBusyKey === `export-${art.id}`}
                                onClick={() => void handleExportDevice(art.id)}
                              >
                                {pt('ies.eco.export_device')}
                              </Button>
                              <Button
                                size="sm"
                                variant="secondary"
                                loading={ecoBusyKey === `export-zip-${art.id}`}
                                onClick={() => void handleExportDeviceZip(art.id, art.stable_id, art.version)}
                              >
                                {pt('ies.eco.export_zip')}
                              </Button>
                            </div>
                          ) : '—'}
                        </TD>
                      </TR>
                    )
                  })}
                </TBody>
              </Table>
            )}
          </Card>
        </div>
      )}

      {/* 公共市场投稿向导弹窗（仅 online + submission_gateway_url） */}
      <Dialog
        open={submitOpen}
        onClose={() => setSubmitOpen(false)}
        title={pt('ies.eco.submit_modal_title')}
        size="lg"
      >
        <div className="ies-stack">
          {subError ? <Alert variant="error" title={subError} /> : null}
          {subResult ? (
            <Alert
              variant="success"
              title={
                subResult.updated
                  ? pt('ies.eco.submit_pr_updated', { pr: subResult.pr_number })
                  : pt('ies.eco.submit_pr_ok', { pr: subResult.pr_number })
              }
            >
              <div>
                {subResult.duplicate ? <span>{pt('ies.eco.submit_duplicate')} · </span> : null}
                <a href={subResult.pr_url} target="_blank" rel="noopener noreferrer">
                  {subResult.pr_url}
                </a>
              </div>
            </Alert>
          ) : null}

          <Card title={pt('ies.eco.submit_step1')}>
            <div className="ies-stack">
              <div className="ies-form-row">
                <Input
                  value={submitEmail}
                  onChange={(e) => handleSubmitEmailChange(e.target.value)}
                  placeholder="author@example.com"
                  aria-label={pt('ies.eco.submit_email')}
                />
                <Button
                  size="sm"
                  variant="secondary"
                  loading={subBusy}
                  disabled={!submitEmail.trim() || !publicEmailConsent}
                  onClick={() => void handleRequestOtp()}
                >
                  {pt('ies.eco.send_otp')}
                </Button>
              </div>
              <p className="ies-text-secondary" style={{ margin: 0, fontSize: '0.85rem' }}>
                {pt('ies.eco.submit_email_notice')}
              </p>
              <Checkbox
                id="sub-email-consent"
                checked={publicEmailConsent}
                onChange={(e) => handlePublicEmailConsentChange(e.target.checked)}
                label={pt('ies.eco.submit_email_consent')}
              />
            </div>
          </Card>

          {challengeToken && publicEmailConsent ? (
            <Card title={pt('ies.eco.submit_step2')}>
              <div className="ies-form-row">
                <Input
                  value={otpCode}
                  onChange={(e) => setOtpCode(e.target.value)}
                  placeholder="6-digit OTP"
                  aria-label={pt('ies.eco.otp_code')}
                />
                <Button size="sm" variant="primary" loading={subBusy} onClick={() => void handleVerifyOtp()}>
                  {pt('ies.eco.verify_otp')}
                </Button>
              </div>
            </Card>
          ) : null}

          {isSubmitTokenValidForCurrentEmail ? (
            <Card title={pt('ies.eco.submit_step3')}>
              <div className="ies-form-grid">
                <FormField label={pt('ies.eco.col_kind')} htmlFor="sub-kind">
                  <Select id="sub-kind" value={subKind} onChange={(e) => setSubKind(e.target.value as ArtifactKindDto)}>
                    {ARTIFACT_KINDS.map((k) => (
                      <option key={k} value={k}>{k}</option>
                    ))}
                  </Select>
                </FormField>
                <FormField label="artifact_id" htmlFor="sub-id">
                  <Input id="sub-id" value={subArtifactId} onChange={(e) => setSubArtifactId(e.target.value)} placeholder="acme.device.sample" />
                </FormField>
                <FormField label="version / revision" htmlFor="sub-ver">
                  <Input id="sub-ver" value={subVersion} onChange={(e) => setSubVersion(e.target.value)} />
                </FormField>
                <FormField label="publisher" htmlFor="sub-pub">
                  <Input id="sub-pub" value={subPublisher} onChange={(e) => setSubPublisher(e.target.value)} placeholder="acme" />
                </FormField>
                <FormField label="license" htmlFor="sub-lic">
                  <Input id="sub-lic" value={subLicense} onChange={(e) => setSubLicense(e.target.value)} />
                </FormField>
                <FormField label="description" htmlFor="sub-desc">
                  <Input id="sub-desc" value={subDesc} onChange={(e) => setSubDesc(e.target.value)} />
                </FormField>
              </div>
              <FormField label="README Markdown" htmlFor="sub-readme">
                <Textarea id="sub-readme" value={subReadme} onChange={(e) => setSubReadme(e.target.value)} rows={4} />
              </FormField>
              <FormField label="Package File" htmlFor="sub-file">
                <FileInput
                  id="sub-file"
                  fileName={subFile?.name ?? null}
                  onChange={(e) => setSubFile(e.target.files?.[0] ?? null)}
                />
              </FormField>
              <Button variant="primary" size="sm" loading={subBusy} disabled={!subFile} onClick={() => void handleSubmitMarketPr()}>
                {pt('ies.eco.submit_pr_btn')}
              </Button>
            </Card>
          ) : null}
        </div>
      </Dialog>
    </div>
  )
}

function formatDiagValue(value: unknown): string {
  if (typeof value === 'object' && value !== null) {
    try {
      return JSON.stringify(value)
    } catch {
      return String(value)
    }
  }
  return String(value)
}

function DiagnosticList({ diagnostics }: { diagnostics: ModelDiagnosticDto[] }) {
  const { t } = useI18n()
  return (
    <ul className="ies-custom-diagnostics">
      {diagnostics.map((d, i) => {
        const loc = d.location
        const field = loc?.field ? `${loc.field}` : ''
        const line = typeof loc?.line === 'number' ? ` L${loc.line}` : ''
        return (
          <li key={`${d.code}-${i}`} className="ies-custom-diagnostics__item">
            <span className="ies-custom-diagnostics__code">{d.code}</span>
            <span className="ies-custom-diagnostics__msg">
              {translateDiagnostic(d as unknown as import('../types').Diagnostic)}
            </span>
            {field ? <span className="ies-custom-diagnostics__field">{field}{line}</span> : null}
            {typeof d.params?.expected !== 'undefined' ? (
              <span className="ies-custom-diagnostics__expected">
                {t('ies.diag.expected')}: {formatDiagValue(d.params.expected)} / {t('ies.diag.actual')}: {formatDiagValue(d.params.actual)}
              </span>
            ) : null}
          </li>
        )
      })}
    </ul>
  )
}
