/**
 * 财务配置页(1.8.0 地区通用财税规则 FinanceProfile / FinanceOverrides YAML 编辑器)。
 *
 * - 地区通用财税预设: GET 列表 → 选择已登记 → PUT 引用/切换; 登记与覆盖均采用
 *   YAML 编辑器(原生兼容粘贴 JSON 文本, 保留十进制金额/税率原文)。
 * - 1.8.0 起设备建设费、维护费与能源/容量计价归属「系统建模」设备实例侧栏,
 *   本页聚焦地区通用财税规则(tax_categories / credit_pools / surtaxes / income_tax)
 *   及项目级财税覆盖/扩展关系(net_cashflows / amounts / cash_movements / assets)。
 * - Effective 只读展示(404 即未生成); 保存失败保留输入并展示后端字段诊断。
 *
 * 挂载方式:路由 /projects/:id/finance 由 useParams 取项目 id;
 * 也可由工作台以 <FinancePage projectId={id} /> 方式嵌入。
 */

import { useEffect, useState } from 'react'
import { useParams } from 'react-router-dom'

import {
  applyCategoryMappingsToEconomics,
  applyFinanceTemplate,
  deleteFinanceOverrides,
  findInvalidDeviceTaxCategories,
  getEffectiveFinance,
  getFinanceOverrides,
  getProjectFinanceProfile,
  invalidTaxReasonText,
  listFinanceProfiles,
  listFinanceTemplates,
  localizeTaxCategoryDisplayName,
  mapProfileRowsToOptions,
  parseYamlOrJsonObject,
  registerFinanceProfile,
  saveFinanceOverrides,
  serializeFinanceYaml,
  setProjectFinanceProfile,
} from '../features/finance'
import type {
  FinanceProfileOption,
  InvalidTaxCategoryIssue,
  RegionFinanceTemplateDto,
} from '../features/finance'
import { getModel, upsertDevice } from '../features/modeling'
import { getProject } from '../features/projects'
import { PlatformSemanticsAlert, domainSemantics, usePlatformSemantics } from '../features/semantics'
import { Alert, Badge, Button, Card, FormField, Select, Spinner, Textarea } from '../components/ui'
import { translate, translateError, useI18n } from '../i18n'
import { pt } from '../i18n/pageMessages'
import { ApiError } from '../types'
import type { Device } from '../types'

export interface FinancePageProps {
  projectId?: number
}

/** 解析 YAML / JSON 文本域: 保留十进制金额与比例原文；语法错误分离本地化摘要与原始解析细节。 */
function parseFinanceDoc(text: string): {
  value: Record<string, unknown> | null
  error: string | null
  detail: string | null
} {
  if (!text.trim()) return { value: null, error: pt('ies.finance.doc_required'), detail: null }
  const parsed = parseYamlOrJsonObject(text)
  if (parsed.errorKind === 'empty') return { value: null, error: pt('ies.finance.doc_required'), detail: null }
  if (parsed.errorKind === 'not_object') return { value: null, error: pt('ies.finance.doc_must_be_object'), detail: null }
  if (parsed.errorKind === 'syntax') {
    const hasPos = typeof parsed.line === 'number' && typeof parsed.col === 'number'
    const summary = hasPos
      ? translate('ies.finance.syntax_error_at', { line: parsed.line, col: parsed.col })
      : pt('ies.finance.invalid_json')
    return {
      value: null,
      error: summary,
      detail: parsed.detail?.trim() || null,
    }
  }
  return { value: parsed.value, error: null, detail: null }
}

function hasResolvedTranslation(rendered: string, key: string): boolean {
  return Boolean(rendered) && rendered !== key && !/\{[a-zA-Z0-9_]+\}/.test(rendered)
}

/** 财务错误主文案：优先使用本地化 message_key 与 params，避免裸 detail/raw_detail 覆盖翻译。 */
function formatFinanceError(err: unknown): string {
  if (!(err instanceof ApiError)) {
    return err instanceof Error ? err.message : String(err)
  }
  if (Array.isArray(err.params?.diagnostics) && err.params.diagnostics.length > 0) {
    const formatted = err.params.diagnostics.map((item) => {
      if (typeof item === 'object' && item !== null) {
        const diag = item as Record<string, unknown>
        if (typeof diag.message_key === 'string' && diag.message_key) {
          const rendered = translate(diag.message_key, diag.params as Record<string, unknown> | undefined)
          if (hasResolvedTranslation(rendered, diag.message_key)) {
            return typeof diag.code === 'string' && diag.code ? `${diag.code}: ${rendered}` : rendered
          }
        }
        if (typeof diag.code === 'string' && diag.code) return diag.code
        if (typeof diag.detail === 'string' && diag.detail.trim()) return diag.detail.trim()
      }
      return String(item)
    }).filter(Boolean)
    if (formatted.length > 0) return formatted.join('; ')
  }
  if (err.message_key) {
    const rawDetail = typeof err.params?.detail === 'string' ? err.params.detail.trim() : ''
    const rawTechDetail = typeof err.params?.raw_detail === 'string' ? err.params.raw_detail.trim() : ''
    const rendered = translate(err.message_key, err.params)
    if (
      hasResolvedTranslation(rendered, err.message_key)
      && (!rawDetail || rendered !== rawDetail)
      && (!rawTechDetail || rendered !== rawTechDetail)
    ) {
      return rendered
    }
  }
  if (err.code && err.code !== 'API-UNKNOWN') {
    return translate('ies.error.operation_failed_with_code', { code: err.code })
  }
  return translate('ies.error.operation_failed')
}

/** 后端诊断技术详情(错误码/位置/原始 detail/raw_detail/参数): 单独展示供排查。 */
function diagnosticDetail(err: unknown): string | null {
  if (!(err instanceof ApiError)) return null
  const parts: string[] = []
  if (err.code && err.code !== 'API-UNKNOWN') parts.push(`code=${err.code}`)
  if (err.location) parts.push(`location=${JSON.stringify(err.location)}`)
  if (typeof err.params?.detail === 'string' && err.params.detail.trim()) {
    parts.push(`detail=${err.params.detail.trim()}`)
  }
  if (typeof err.params?.raw_detail === 'string' && err.params.raw_detail.trim()) {
    parts.push(`raw_detail=${err.params.raw_detail.trim()}`)
  }
  if (err.params && Object.keys(err.params).length > 0) {
    parts.push(`params=${JSON.stringify(err.params)}`)
  }
  return parts.length > 0 ? parts.join('\n') : null
}

export default function FinancePage(props: FinancePageProps) {
  const { t, locale } = useI18n()
  const zh = locale === 'zh'
  const { domains: platformSemantics, error: semanticsError } = usePlatformSemantics()
  const { id } = useParams()
  const pid = props.projectId ?? (id === undefined ? undefined : Number(id))

  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [options, setOptions] = useState<FinanceProfileOption[]>([])
  const [templates, setTemplates] = useState<RegionFinanceTemplateDto[]>([])
  const [templatesError, setTemplatesError] = useState<string | null>(null)
  const [templatesReload, setTemplatesReload] = useState(0)
  const [selectedTemplateId, setSelectedTemplateId] = useState('')
  const [applyingTemplate, setApplyingTemplate] = useState(false)
  const [projectCurrency, setProjectCurrency] = useState<string | null>(null)
  const [projectCurrencyError, setProjectCurrencyError] = useState<string | null>(null)
  const [boundId, setBoundId] = useState<string | null>(null)
  const [boundRegion, setBoundRegion] = useState('')
  const [boundProfile, setBoundProfile] = useState<Record<string, unknown> | null>(null)
  const [selectedId, setSelectedId] = useState('')
  const [binding, setBinding] = useState(false)
  const [registerText, setRegisterText] = useState('')
  const [registering, setRegistering] = useState(false)
  const [overridesText, setOverridesText] = useState('')
  const [overridesRevision, setOverridesRevision] = useState<number | null>(null)
  const [overridesAbsent, setOverridesAbsent] = useState(false)
  const [savingOverrides, setSavingOverrides] = useState(false)
  const [effectiveText, setEffectiveText] = useState<string | null>(null)
  const [effectiveConfig, setEffectiveConfig] = useState<Record<string, unknown> | null>(null)
  const [projectDevices, setProjectDevices] = useState<Device[]>([])
  const [deviceScanError, setDeviceScanError] = useState<string | null>(null)
  const [pendingPicks, setPendingPicks] = useState<Record<string, string>>({})
  const [applyingIssueKey, setApplyingIssueKey] = useState<string | null>(null)
  const [priceBasisChanged, setPriceBasisChanged] = useState<{ from: string; to: string } | null>(null)
  const [fieldError, setFieldError] = useState<string | null>(null)
  const [fieldDetail, setFieldDetail] = useState<string | null>(null)
  const [notice, setNotice] = useState<{ kind: 'success' | 'error'; text: string } | null>(null)
  const [planningHint, setPlanningHint] = useState(false)

  function resolvePendingPick(issue: InvalidTaxCategoryIssue): string {
    const picked = pendingPicks[issue.key]
    if (picked && issue.candidates.some((c) => c.id === picked)) {
      return picked
    }
    return issue.recommendedCategoryId
  }

  async function refreshProjectDevices(projectIdNum: number): Promise<Device[] | null> {
    try {
      const view = await getModel(projectIdNum)
      const list = Array.isArray(view.model.devices) ? view.model.devices : []
      setProjectDevices(list)
      setDeviceScanError(null)
      return list
    } catch (err) {
      setProjectDevices([])
      setDeviceScanError(
        err instanceof ApiError
          ? translateError(err)
          : (err instanceof Error ? err.message : String(err)),
      )
      return null
    }
  }

  async function refreshOverlays(projectIdNum: number): Promise<void> {
    try {
      const ov = await getFinanceOverrides(projectIdNum)
      setOverridesText(serializeFinanceYaml(ov.finance_overrides))
      setOverridesRevision(ov.revision)
      setOverridesAbsent(false)
    } catch (err) {
      if (err instanceof ApiError && err.status === 404) {
        setOverridesText('')
        setOverridesRevision(null)
        setOverridesAbsent(true)
      } else {
        throw err
      }
    }
    let nextEff: Record<string, unknown> | null = null
    try {
      const eff = await getEffectiveFinance(projectIdNum)
      nextEff = eff.effective_finance_config ?? null
      setEffectiveConfig(nextEff)
      setEffectiveText(serializeFinanceYaml(eff.effective_finance_config))
    } catch (err) {
      if (err instanceof ApiError && err.status === 404) {
        nextEff = null
        setEffectiveConfig(null)
        setEffectiveText(null)
      } else {
        throw err
      }
    }
    const nextDevices = await refreshProjectDevices(projectIdNum)
    if (nextDevices !== null) {
      const nextIssues = findInvalidDeviceTaxCategories(nextDevices, nextEff, zh)
      setPendingPicks((prev) => {
        const next: Record<string, string> = {}
        for (const issue of nextIssues) {
          const picked = prev[issue.key]
          if (picked && issue.candidates.some((c) => c.id === picked)) {
            next[issue.key] = picked
          }
        }
        return next
      })
    }
  }

  useEffect(() => {
    if (pid === undefined) {
      setLoading(false)
      return
    }
    const projectIdNum: number = pid
    let cancelled = false
    setPriceBasisChanged(null)
    setPendingPicks({})
    setDeviceScanError(null)
    void (async () => {
      setLoading(true)
      setError(null)
      setTemplatesError(null)
      setProjectCurrencyError(null)
      try {
        const [listed, tplResult, projResult] = await Promise.all([
          listFinanceProfiles(),
          listFinanceTemplates()
            .then((value) => ({ ok: true as const, value }))
            .catch((err) => ({ ok: false as const, err })),
          getProject(projectIdNum)
            .then((value) => ({ ok: true as const, value }))
            .catch((err) => ({ ok: false as const, err })),
        ])
        if (cancelled) return
        setOptions(mapProfileRowsToOptions(listed.items))
        if (tplResult.ok) {
          setTemplates(tplResult.value.templates)
        } else {
          setTemplates([])
          setTemplatesError(translateError(tplResult.err as ApiError))
        }
        if (projResult.ok) {
          setProjectCurrency(projResult.value.currency)
        } else {
          setProjectCurrency(null)
          setProjectCurrencyError(translateError(projResult.err as ApiError))
        }
        try {
          const bound = await getProjectFinanceProfile(projectIdNum)
          if (cancelled) return
          const doc = bound.finance_profile as Record<string, unknown>
          const profile = doc.profile as Record<string, unknown> | undefined
          const row = bound.row as Record<string, unknown>
          const current = typeof profile?.id === 'string' ? (profile.id as string) : ''
          setBoundId(current || null)
          setBoundRegion(typeof row.region === 'string' ? (row.region as string) : '')
          setBoundProfile(doc)
          setSelectedId(current)
        } catch (err) {
          if (cancelled) return
          if (err instanceof ApiError && err.status === 404) {
            setBoundId(null)
            setBoundRegion('')
            setBoundProfile(null)
          } else {
            throw err
          }
        }
        if (cancelled) return
        await refreshOverlays(projectIdNum)
      } catch (err) {
        if (!cancelled) setError(translateError(err as ApiError))
      } finally {
        if (!cancelled) setLoading(false)
      }
    })()
    return () => {
      cancelled = true
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [pid])

  useEffect(() => {
    if (templatesReload === 0) return
    let cancelled = false
    void (async () => {
      try {
        const tplRes = await listFinanceTemplates()
        if (cancelled) return
        setTemplates(tplRes.templates)
        setTemplatesError(null)
      } catch (err) {
        if (cancelled) return
        setTemplatesError(translateError(err as ApiError))
      }
    })()
    return () => {
      cancelled = true
    }
  }, [templatesReload])

  if (pid === undefined) return null
  const projectIdNum: number = pid
  // Any operation which re-reads the same Overrides document must lock both
  // JSON and structured inputs until the entire save/delete/bind + GET settles.
  const overridesLocked = savingOverrides || binding || applyingTemplate || loading || applyingIssueKey !== null
  const currencyReady = projectCurrency !== null
  const compatibleOptions = currencyReady
    ? options.filter((opt) => !opt.currency || opt.currency === projectCurrency)
    : []
  const hiddenCrossCurrencyCount = currencyReady ? options.length - compatibleOptions.length : 0

  async function applyTemplateSelected(): Promise<void> {
    if (overridesLocked || !selectedTemplateId) return
    setApplyingTemplate(true)
    setFieldError(null)
    setFieldDetail(null)
    setNotice(null)
    try {
      const prevBasis =
        typeof (boundProfile?.profile as Record<string, unknown> | undefined)?.price_basis === 'string'
          ? String((boundProfile?.profile as Record<string, unknown>).price_basis)
          : null
      const res = await applyFinanceTemplate(projectIdNum, selectedTemplateId)
      const doc = res.finance_profile as Record<string, unknown>
      const profile = doc.profile as Record<string, unknown> | undefined
      const nextBasis = typeof profile?.price_basis === 'string' ? String(profile.price_basis) : null
      const nextId = typeof profile?.id === 'string' ? String(profile.id) : ''
      setBoundId(nextId || null)
      setBoundRegion(typeof profile?.region === 'string' ? String(profile.region) : '')
      setBoundProfile(doc)
      setSelectedId(nextId)
      const listed = await listFinanceProfiles()
      setOptions(mapProfileRowsToOptions(listed.items))
      await refreshOverlays(projectIdNum)
      const hasDeviceEconomics = projectDevices.some((d) => Boolean(d.economics && Object.keys(d.economics).length > 0))
      if (prevBasis && nextBasis && prevBasis !== nextBasis) {
        setPriceBasisChanged({ from: prevBasis, to: nextBasis })
      } else if (!prevBasis && nextBasis && hasDeviceEconomics) {
        setPriceBasisChanged({ from: 'unknown', to: nextBasis })
      } else {
        setPriceBasisChanged(null)
      }
      setPendingPicks({})
      setPlanningHint(true)
      setNotice({
        kind: 'success',
        text: zh
          ? `已按项目结算币种（${projectCurrency ?? ''}）实例化并绑定模板 ${selectedTemplateId}。`
          : `Instantiated and bound template ${selectedTemplateId} for project currency ${projectCurrency ?? ''}.`,
      })
    } catch (err) {
      setFieldError(formatFinanceError(err))
      setFieldDetail(diagnosticDetail(err))
    } finally {
      setApplyingTemplate(false)
    }
  }

  /** 引用/切换财税预设: 成功提示规划失效(不重建), 失败保留选择。 */
  async function bindSelected(): Promise<void> {
    if (overridesLocked) return
    if (!selectedId) {
      setFieldError(pt('ies.finance.profile_required'))
      setFieldDetail(null)
      return
    }
    setBinding(true)
    setFieldError(null)
    setFieldDetail(null)
    setNotice(null)
    try {
      const prevBasis =
        typeof (boundProfile?.profile as Record<string, unknown> | undefined)?.price_basis === 'string'
          ? String((boundProfile?.profile as Record<string, unknown>).price_basis)
          : null
      const res = await setProjectFinanceProfile(projectIdNum, selectedId)
      const doc = res.finance_profile as Record<string, unknown>
      const profile = doc.profile as Record<string, unknown> | undefined
      const nextBasis = typeof profile?.price_basis === 'string' ? String(profile.price_basis) : null
      setBoundId(typeof profile?.id === 'string' ? (profile.id as string) : selectedId)
      setBoundRegion(typeof profile?.region === 'string' ? String(profile.region) : '')
      setBoundProfile(doc)
      await refreshOverlays(projectIdNum)
      const hasDeviceEconomics = projectDevices.some((d) => Boolean(d.economics && Object.keys(d.economics).length > 0))
      if (prevBasis && nextBasis && prevBasis !== nextBasis) {
        setPriceBasisChanged({ from: prevBasis, to: nextBasis })
      } else if (!prevBasis && nextBasis && hasDeviceEconomics) {
        setPriceBasisChanged({ from: 'unknown', to: nextBasis })
      } else {
        setPriceBasisChanged(null)
      }
      setPendingPicks({})
      setPlanningHint(true)
      setNotice({ kind: 'success', text: pt('ies.finance.bound_ok', { id: selectedId }) })
    } catch (err) {
      setFieldError(formatFinanceError(err))
      setFieldDetail(diagnosticDetail(err))
    } finally {
      setBinding(false)
    }
  }

  /** 登记财税预设: 全文 YAML(兼容 JSON), 失败保留输入并展示后端诊断。 */
  async function registerDoc(): Promise<void> {
    const parsed = parseFinanceDoc(registerText)
    if (parsed.error || parsed.value === null) {
      setFieldError(parsed.error ?? pt('ies.finance.invalid_json'))
      setFieldDetail(parsed.detail)
      return
    }
    setRegistering(true)
    setFieldError(null)
    setFieldDetail(null)
    setNotice(null)
    try {
      const res = await registerFinanceProfile(parsed.value)
      const listed = await listFinanceProfiles()
      setOptions(mapProfileRowsToOptions(listed.items))
      const doc = res.finance_profile as Record<string, unknown>
      const profile = doc.profile as Record<string, unknown> | undefined
      if (typeof profile?.id === 'string') setSelectedId(profile.id as string)
      setNotice({ kind: 'success', text: pt('ies.finance.registered_ok') })
    } catch (err) {
      setFieldError(formatFinanceError(err))
      setFieldDetail(diagnosticDetail(err))
    } finally {
      setRegistering(false)
    }
  }

  /** 保存覆盖: 全文 YAML(兼容 JSON), 失败保留输入。 */
  async function saveOverridesDoc(): Promise<void> {
    if (overridesLocked) return
    const parsed = parseFinanceDoc(overridesText)
    if (parsed.error || parsed.value === null) {
      setFieldError(parsed.error ?? pt('ies.finance.invalid_json'))
      setFieldDetail(parsed.detail)
      return
    }
    setSavingOverrides(true)
    setFieldError(null)
    setFieldDetail(null)
    setNotice(null)
    try {
      await saveFinanceOverrides(projectIdNum, parsed.value)
      // 后端保存响应同名 revision 只保留 Effective 侧: 重读覆盖取真实 revision。
      await refreshOverlays(projectIdNum)
      setPlanningHint(true)
      setNotice({ kind: 'success', text: pt('ies.finance.overrides_saved') })
    } catch (err) {
      setFieldError(formatFinanceError(err))
      setFieldDetail(diagnosticDetail(err))
    } finally {
      setSavingOverrides(false)
    }
  }

  /** 清空覆盖: 回退 Profile 裸合并; 无覆盖时禁用。 */
  async function clearOverrides(): Promise<void> {
    if (overridesLocked || overridesRevision === null) return
    setSavingOverrides(true)
    setFieldError(null)
    setFieldDetail(null)
    setNotice(null)
    try {
      await deleteFinanceOverrides(projectIdNum)
      await refreshOverlays(projectIdNum)
      setPlanningHint(true)
      setNotice({ kind: 'success', text: pt('ies.finance.overrides_cleared') })
    } catch (err) {
      setFieldError(formatFinanceError(err))
      setFieldDetail(diagnosticDetail(err))
    } finally {
      setSavingOverrides(false)
    }
  }

  if (loading) {
    return (
      <div className="ies-section">
        <Spinner label={t('ies.common.loading')} />
      </div>
    )
  }

  const pendingCategoryIssues = findInvalidDeviceTaxCategories(projectDevices, effectiveConfig, zh)
  const recommendedIssues = pendingCategoryIssues.filter((it) => Boolean(it.recommendedCategoryId))

  async function applyCategoryIssues(
    items: ReadonlyArray<{ issue: InvalidTaxCategoryIssue; categoryId: string }>,
    busyKey: string,
  ): Promise<void> {
    if (items.length === 0) return
    setApplyingIssueKey(busyKey)
    setFieldError(null)
    setFieldDetail(null)
    setNotice(null)
    try {
      const byDevice = new Map<string, Array<{ issue: InvalidTaxCategoryIssue; categoryId: string }>>()
      for (const entry of items) {
        const list = byDevice.get(entry.issue.deviceName) ?? []
        list.push(entry)
        byDevice.set(entry.issue.deviceName, list)
      }
      for (const [devName, updates] of byDevice.entries()) {
        const dev = projectDevices.find((d) => d.name === devName)
        if (!dev?.economics) continue
        const nextEcon = applyCategoryMappingsToEconomics(dev.economics, updates)
        await upsertDevice(projectIdNum, { name: devName, economics: nextEcon })
      }
      await refreshProjectDevices(projectIdNum)
      setPendingPicks((prev) => {
        const next = { ...prev }
        for (const entry of items) {
          delete next[entry.issue.key]
        }
        return next
      })
      setPlanningHint(true)
      setNotice({
        kind: 'success',
        text: zh
          ? `已更新 ${items.length} 项设备财税科目映射。`
          : `Updated ${items.length} device tax category binding(s).`,
      })
    } catch (err) {
      setFieldError(formatFinanceError(err))
      setFieldDetail(diagnosticDetail(err))
    } finally {
      setApplyingIssueKey(null)
    }
  }

  return (
    <div className="ies-stack ies-reading-band">
      <div className="ies-page-header" style={{ marginBottom: 0 }}>
        <div>
          <h2 className="ies-page-title">{pt('ies.finance.title')}</h2>
          <p className="ies-page-subtitle">{pt('ies.finance.subtitle')}</p>
        </div>
      </div>

      <Alert variant="info">{t('ies.finance.manual_save_note')}</Alert>

      {error ? (
        <Alert variant="error" closable onClose={() => setError(null)}>
          {error}
        </Alert>
      ) : null}
      {notice ? (
        <Alert variant={notice.kind === 'success' ? 'success' : 'error'} closable onClose={() => setNotice(null)}>
          {notice.text}
        </Alert>
      ) : null}
      {fieldError ? (
        <Alert variant="error" title={fieldError} closable onClose={() => { setFieldError(null); setFieldDetail(null) }}>
          {fieldDetail ? (
            <details>
              <summary className="ies-text-secondary" style={{ cursor: 'pointer', fontSize: 'var(--ies-fs-xs)' }}>
                {t('ies.finance.tech_details')}
              </summary>
              <pre className="ies-mono" style={{ fontSize: 'var(--ies-fs-xs)', margin: '6px 0 0', whiteSpace: 'pre-wrap' }}>
                {fieldDetail}
              </pre>
            </details>
          ) : pt('ies.finance.see_diagnostics')}
        </Alert>
      ) : null}
      {planningHint ? (
        <Alert variant="warning" closable onClose={() => setPlanningHint(false)}>
          {pt('ies.finance.planning_invalidated')}
        </Alert>
      ) : null}
      {priceBasisChanged ? (
        <Alert variant="warning" closable onClose={() => setPriceBasisChanged(null)}>
          {zh
            ? priceBasisChanged.from === 'unknown'
              ? `首次绑定财税预设（${priceBasisChanged.to === 'tax_inclusive' ? '含税价' : '不含税价'}），当前画布已有设备携带经济参数。系统不会静默改写设备价格，请在「系统建模」中核对价格口径。`
              : `含税口径已从 ${priceBasisChanged.from === 'tax_inclusive' ? '含税价' : '不含税价'} 切换为 ${priceBasisChanged.to === 'tax_inclusive' ? '含税价' : '不含税价'}。系统不会静默改写设备价格，请在「系统建模」中重新核对各设备报价与电价。`
            : priceBasisChanged.from === 'unknown'
              ? `Bound finance profile (${priceBasisChanged.to}) while canvas devices already carry economics. Please review price basis in System Modeling.`
              : `Price basis changed from ${priceBasisChanged.from} to ${priceBasisChanged.to}. Existing device prices were not rewritten; please review device costs and tariffs in System Modeling.`}
        </Alert>
      ) : null}
      {deviceScanError ? (
        <Alert variant="warning" closable onClose={() => setDeviceScanError(null)}>
          {zh
            ? `设备模型读取失败，暂无法扫描失效财税科目（${deviceScanError}）。您仍可编辑财税配置，稍后可前往「系统建模」核对。`
            : `Failed to load project devices to scan tax category bindings (${deviceScanError}). Finance editing remains available; review bindings in System Modeling later.`}
        </Alert>
      ) : null}
      {pendingCategoryIssues.length > 0 ? (
        <Card title={zh ? '待确认财税科目清单' : 'Pending tax category review'}>
          <div className="ies-stack" style={{ gap: 'var(--ies-space-2)' }} data-testid="finance-pending-categories">
            <Alert variant="warning">
              {zh
                ? `有 ${pendingCategoryIssues.length} 项设备费用的原财税科目在当前预设中不存在，或无法用于该费用项（详见各行原因）。请核对右侧推荐科目后点击「应用」或下方一键应用（系统不会未经确认自动修改）。`
                : `${pendingCategoryIssues.length} device fee binding(s) still reference tax categories not valid in the active profile. Review the suggested replacements on the right and click Apply (or apply all below); nothing is overwritten automatically.`}
            </Alert>
            <div className="ies-table-wrap">
              <table className="ies-metric-table" aria-label={zh ? '待确认财税科目清单' : 'Pending tax category review'}>
                <thead>
                  <tr>
                    <th>{zh ? '设备' : 'Device'}</th>
                    <th>{zh ? '费用项' : 'Fee item'}</th>
                    <th>{zh ? '设备原科目 / 原因' : 'Device category / Reason'}</th>
                    <th>{zh ? '替换为（当前预设）' : 'Replace with (active profile)'}</th>
                    <th>{zh ? '操作' : 'Action'}</th>
                  </tr>
                </thead>
                <tbody>
                  {pendingCategoryIssues.map((issue) => {
                    const pick = resolvePendingPick(issue)
                    return (
                      <tr key={issue.key} data-testid={`finance-pending-row-${issue.key}`}>
                        <td className="ies-mono">{issue.deviceName}</td>
                        <td>{issue.feeLabel}</td>
                        <td>
                          <span className="ies-mono">{issue.currentCategory}</span>
                          <div className="ies-text-secondary" style={{ fontSize: 'var(--ies-fs-xs)' }}>
                            {invalidTaxReasonText(issue.reason, zh)}
                          </div>
                        </td>
                        <td>
                          <Select
                            aria-label={`${issue.deviceName} ${issue.feeLabel} target category`}
                            value={pick}
                            disabled={applyingIssueKey !== null}
                            onChange={(e) =>
                              setPendingPicks((prev) => ({ ...prev, [issue.key]: e.target.value }))
                            }
                          >
                            <option value="">{zh ? '请选择适用科目' : 'Select category'}</option>
                            {issue.candidates.map((c) => (
                              <option key={c.id} value={c.id}>
                                {localizeTaxCategoryDisplayName(c.id, c.displayName, locale, c.profileId)}
                              </option>
                            ))}
                          </Select>
                        </td>
                        <td>
                          <Button
                            size="sm"
                            variant="secondary"
                            loading={applyingIssueKey === issue.key}
                            disabled={overridesLocked || !pick}
                            onClick={() => void applyCategoryIssues([{ issue, categoryId: pick }], issue.key)}
                          >
                            {zh ? '应用' : 'Apply'}
                          </Button>
                        </td>
                      </tr>
                    )
                  })}
                </tbody>
              </table>
            </div>
            {recommendedIssues.length > 0 ? (
              <div className="ies-form-actions">
                <Button
                  size="sm"
                  data-testid="finance-apply-all-recommended"
                  loading={applyingIssueKey === '__all__'}
                  disabled={overridesLocked}
                  onClick={() =>
                    void applyCategoryIssues(
                      recommendedIssues.map((issue) => ({
                        issue,
                        categoryId: resolvePendingPick(issue),
                      })),
                      '__all__',
                    )
                  }
                >
                  {zh
                    ? `一键应用推荐映射（${recommendedIssues.length} 项）`
                    : `Apply recommended mappings (${recommendedIssues.length})`}
                </Button>
              </div>
            ) : null}
          </div>
        </Card>
      ) : null}
      <PlatformSemanticsAlert error={semanticsError} />

      <Card title={pt('ies.finance.profile_section')}>
        <dl className="ies-kv">
          <dt>{pt('ies.finance.profile_current')}</dt>
          <dd className="ies-mono">{boundId ? `${boundId}${boundRegion ? ` (${boundRegion})` : ''}` : pt('ies.finance.profile_unbound')}</dd>
        </dl>
        {projectCurrencyError ? (
          <Alert variant="error" title={zh ? '项目结算币种读取失败，已暂停自定义预设绑定' : 'Failed to load project currency; custom profile binding is disabled'}>
            {projectCurrencyError}
          </Alert>
        ) : null}
        <div className="ies-flex" style={{ marginTop: 'var(--ies-space-3)', alignItems: 'flex-end', flexWrap: 'wrap' }}>
          <FormField
            label={pt('ies.finance.profile_select')}
            htmlFor="finance-profile-select"
            semantics={domainSemantics(platformSemantics, 'finance', 'profile_select')}
          >
            <Select
              id="finance-profile-select"
              disabled={overridesLocked || !currencyReady}
              value={selectedId}
              onChange={(e) => setSelectedId(e.target.value)}
              style={{ minWidth: 280 }}
            >
              <option value="">{pt('ies.finance.profile_choose')}</option>
              {compatibleOptions.map((opt) => (
                <option key={opt.profileId} value={opt.profileId}>
                  {opt.profileId}{opt.region ? ` (${opt.region})` : ''}{opt.currency ? ` · ${opt.currency}` : ''}
                </option>
              ))}
            </Select>
          </FormField>
          <Button variant="secondary" onClick={() => void bindSelected()} loading={binding} disabled={overridesLocked || !currencyReady || !selectedId}>
            {pt('ies.finance.profile_bind')}
          </Button>
        </div>
        {hiddenCrossCurrencyCount > 0 ? (
          <p className="ies-text-secondary" style={{ marginTop: '6px', fontSize: 'var(--ies-fs-xs)' }}>
            {zh
              ? `已隐藏 ${hiddenCrossCurrencyCount} 个与当前项目结算币种（${projectCurrency}）不同的自定义预设；如需复用地区税制请选用下方内置币种无关模板。`
              : `Hidden ${hiddenCrossCurrencyCount} custom profile(s) with a different currency than ${projectCurrency}. Use a currency-agnostic built-in template below to reuse regional tax rules.`}
          </p>
        ) : null}
        {templatesError ? (
          <Alert variant="warning" title={zh ? '内置地区财税模板加载失败' : 'Failed to load built-in regional templates'}>
            <div className="ies-flex" style={{ gap: 'var(--ies-space-2)', alignItems: 'center', flexWrap: 'wrap' }}>
              <span>{templatesError}</span>
              <Button size="sm" variant="secondary" onClick={() => setTemplatesReload((n) => n + 1)}>
                {t('ies.common.retry')}
              </Button>
            </div>
          </Alert>
        ) : null}
        {templates.length > 0 ? (
          <div className="ies-flex" style={{ marginTop: 'var(--ies-space-3)', alignItems: 'flex-end', flexWrap: 'wrap' }}>
            <FormField
              label={zh ? '或选用内置地区财税模板（按项目币种实例化）' : 'Or apply a built-in regional template'}
              htmlFor="finance-template-select"
            >
              <Select
                id="finance-template-select"
                disabled={overridesLocked}
                value={selectedTemplateId}
                onChange={(e) => setSelectedTemplateId(e.target.value)}
                style={{ minWidth: 280 }}
              >
                <option value="">{zh ? '选择内置地区财税模板…' : 'Choose regional template…'}</option>
                {templates.map((tpl) => (
                  <option key={tpl.template_id} value={tpl.template_id}>
                    {zh ? `${tpl.name_zh}（${tpl.summary_zh}）` : `${tpl.name_en} (${tpl.summary_en})`}
                  </option>
                ))}
              </Select>
            </FormField>
            <Button
              variant="secondary"
              onClick={() => void applyTemplateSelected()}
              loading={applyingTemplate}
              disabled={overridesLocked || !selectedTemplateId}
            >
              {zh ? '实例化并应用' : 'Apply template'}
            </Button>
          </div>
        ) : null}
        {boundProfile ? (() => {
          const cats = (boundProfile.tax_categories ?? {}) as Record<string, Record<string, unknown>>
          const pools = Object.keys((boundProfile.credit_pools ?? {}) as Record<string, unknown>)
          const surtaxes = Object.keys((boundProfile.surtaxes ?? {}) as Record<string, unknown>)
          const cit = (boundProfile.income_tax ?? {}) as Record<string, unknown>
          const catEntries = Object.entries(cats)
          return (
            <div className="ies-subblock">
              <div className="ies-form-row" style={{ flexWrap: 'wrap', gap: 'var(--ies-space-2)' }}>
                <Badge variant="neutral" label={`${pt('ies.finance.summary_tax_categories')}: ${catEntries.length}`} />
                <Badge variant="neutral" label={`${pt('ies.finance.summary_credit_pools')}: ${pools.length}`} />
                <Badge variant="neutral" label={`${pt('ies.finance.summary_surtaxes')}: ${surtaxes.length}`} />
                <Badge
                  variant={cit.enabled ? 'info' : 'neutral'}
                  label={`${pt('ies.finance.summary_income_tax')}: ${cit.enabled ? pt('ies.finance.enabled') : pt('ies.finance.disabled')}`}
                />
              </div>
              {catEntries.length > 0 ? (
                <div className="ies-table-wrap" style={{ marginTop: 'var(--ies-space-2)' }}>
                  <table className="ies-metric-table" aria-label={pt('ies.finance.summary_tax_categories')}>
                    <thead>
                      <tr>
                        <th>{pt('ies.finance.cat_id')}</th>
                        <th>{pt('ies.finance.cat_kind')}</th>
                        <th>{pt('ies.finance.cat_name')}</th>
                        <th>{pt('ies.finance.cat_vat_rate')}</th>
                      </tr>
                    </thead>
                    <tbody>
                      {catEntries.map(([cid, entry]) => {
                        const vatObj = entry.vat_rate as { value?: string } | undefined
                        const rawKind = String(entry.kind ?? '')
                        const kindLabel =
                          rawKind === 'operating'
                            ? pt('ies.finance.cat_kind_operating')
                            : rawKind === 'capital'
                              ? pt('ies.finance.cat_kind_capital')
                              : rawKind || '—'
                        return (
                          <tr key={cid}>
                            <td className="ies-mono">{cid}</td>
                            <td>{kindLabel}</td>
                            <td>{localizeTaxCategoryDisplayName(cid, String(entry.display_name ?? ''), locale, boundId)}</td>
                            <td className="ies-mono">{vatObj?.value ?? '—'}</td>
                          </tr>
                        )
                      })}
                    </tbody>
                  </table>
                </div>
              ) : null}
            </div>
          )
        })() : null}
      </Card>

      {/* 2. 修改本项目财税覆盖（YAML 编辑，兼容粘贴 JSON） */}
      <Card title={pt('ies.finance.overrides_section')}>
        {overridesAbsent ? (
          <p className="ies-text-secondary">
            {pt('ies.finance.overrides_none')}
          </p>
        ) : (
          <dl className="ies-kv">
            <dt>{pt('ies.finance.overrides_revision')}</dt>
            <dd className="ies-mono">r{overridesRevision ?? '—'}</dd>
          </dl>
        )}
        <div className="ies-subblock">
          <FormField
            label={pt('ies.finance.overrides_doc')}
            htmlFor="finance-overrides-doc"
            semantics={domainSemantics(platformSemantics, 'finance', 'overrides_doc')}
          >
            <Textarea
              id="finance-overrides-doc"
              className="ies-code-textarea"
              disabled={overridesLocked}
              rows={10}
              value={overridesText}
              onChange={(e) => setOverridesText(e.target.value)}
              placeholder={pt('ies.finance.overrides_doc_placeholder')}
            />
          </FormField>
        </div>
        <div className="ies-form-actions">
          <Button onClick={() => void saveOverridesDoc()} loading={savingOverrides} disabled={overridesLocked}>
            {pt('ies.finance.save_btn')}
          </Button>
          <Button
            variant="secondary"
            onClick={() => void clearOverrides()}
            loading={savingOverrides}
            disabled={overridesLocked || overridesRevision === null}
          >
            {pt('ies.finance.clear_btn')}
          </Button>
        </div>
      </Card>

      {/* 3. 当前生效配置（只读，顶层折叠卡去套卡） */}
      {effectiveText === null ? (
        <Card title={pt('ies.finance.effective_section')}>
          <p className="ies-text-secondary">
            {pt('ies.finance.effective_absent')}
          </p>
        </Card>
      ) : (
        <details className="ies-disclosure ies-disclosure--card">
          <summary className="ies-disclosure__summary">
            <span>{pt('ies.finance.effective_section')}</span>
          </summary>
          <div className="ies-disclosure__body">
            <pre className="ies-pre">{effectiveText}</pre>
          </div>
        </details>
      )}

      {/* 4. 高级：登记新地区财务模板（YAML 编辑，兼容粘贴 JSON） */}
      <Card title={pt('ies.finance.register_section')}>
        <p className="ies-text-secondary">
          {pt('ies.finance.register_desc')}
        </p>
        <div style={{ marginTop: 'var(--ies-space-3)' }}>
          <FormField
            label={pt('ies.finance.profile_doc')}
            htmlFor="finance-profile-doc"
            semantics={domainSemantics(platformSemantics, 'finance', 'profile_doc')}
          >
            <Textarea
              id="finance-profile-doc"
              className="ies-code-textarea"
              disabled={registering}
              rows={10}
              value={registerText}
              onChange={(e) => setRegisterText(e.target.value)}
              placeholder={pt('ies.finance.profile_doc_placeholder')}
            />
          </FormField>
        </div>
        <div className="ies-form-actions">
          <Button variant="secondary" onClick={() => void registerDoc()} loading={registering} disabled={registering}>
            {pt('ies.finance.register_btn')}
          </Button>
        </div>
      </Card>
    </div>
  )
}
