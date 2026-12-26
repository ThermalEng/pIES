/**
 * 财税科目适用域过滤、默认税目路由与切换预设待确认清单（纯函数，前后端契约一致）。
 *
 * 原则：
 * 1. default_tax_categories 仅负责默认填充 tax_category，不改动价格币种或含税口径。
 * 2. 购入方向：energy_by_carrier -> energy_default；
 *    外售方向：energy_sale_by_carrier -> energy_by_carrier -> energy_default，
 *    且外售候选排除 vat_rate > 0 && credit_pool === null 的纯采购科目。
 * 3. overhaul 省略时不回退至 maintenance 或 construction：仅唯一合法候选时自动选用，
 *    多候选时返回 manual 由工程师显式选择。
 * 4. 切换预设导致已有科目失效时，只产出待处理清单，禁止静默改写已有工程假设。
 */

import type {
  Device,
  DeviceEconomics,
  MaintenanceItemSpec,
} from '../../types'

export type TaxCategoryUsage = 'energy' | 'maintenance' | 'general'

export interface TaxCategoryOption {
  id: string
  kind: 'operating' | 'capital'
  displayName: string
  profileId?: string
  usage?: TaxCategoryUsage
  carriers?: string[]
  vatRate?: string
  deductibleRatio?: string
  creditPool?: string | null
  depreciationMethod?: string
  lifeYears?: number
}

interface BuiltinCategoryLabel {
  zhDefaults: readonly string[]
  zh: string
  en: string
}

const BUILTIN_TAX_CATEGORY_LABELS: Record<string, Record<string, BuiltinCategoryLabel>> = {
  cn_general_industrial: {
    general_energy_trade: {
      zhDefaults: ['通用能源与货物交易 (13%)', '通用能源与货物交易'],
      zh: '通用能源与货物交易',
      en: 'General Energy & Goods Trade',
    },
    power_trade: {
      zhDefaults: ['电力购售交易 (13%)', '电力购售'],
      zh: '电力购售',
      en: 'Electricity Trade',
    },
    gas_heat_trade: {
      zhDefaults: ['燃气与热力购售 (9%)', '燃气与冷热购售 (9%)', '燃气与冷热力购售 (9%)', '燃气与热力购售'],
      zh: '燃气与热力购售',
      en: 'Gas, Heat & Cooling Trade',
    },
    om_service: {
      zhDefaults: ['日常运维服务 (6%)', '日常运维服务'],
      zh: '日常运维服务',
      en: 'Routine O&M Service',
    },
    equip_capex: {
      zhDefaults: ['设备投资折旧 (13%, 20年)', '设备投资折旧'],
      zh: '设备投资折旧',
      en: 'Equipment CAPEX Depreciation',
    },
    overhaul_10y: {
      zhDefaults: ['设备大修更换 (13%, 10年)', '设备大修更换'],
      zh: '设备大修更换',
      en: 'Major Overhaul / Replacement',
    },
  },
  us_commercial_macrs: {
    energy_purchase_tax: {
      zhDefaults: ['能源采购销售税 (7%)', '能源采购销售税'],
      zh: '能源采购销售税',
      en: 'Energy Purchase Sales Tax',
    },
    energy_sale_exempt: {
      zhDefaults: ['能源外售免税 (0%)', '能源外售 (0%)', '能源外售'],
      zh: '能源外售',
      en: 'Energy Sale',
    },
    om_expense: {
      zhDefaults: ['日常运维费用 (0%)', '日常运维费用'],
      zh: '日常运维费用',
      en: 'Routine O&M Expense',
    },
    macrs_5y: {
      zhDefaults: ['设备投资 MACRS 5年 (7%销售税)', '设备投资 MACRS 5年'],
      zh: '设备投资 MACRS 5年',
      en: 'Equipment CAPEX MACRS 5y',
    },
    macrs_7y: {
      zhDefaults: ['设备投资 MACRS 7年 (7%销售税)', '设备投资 MACRS 7年'],
      zh: '设备投资 MACRS 7年',
      en: 'Equipment CAPEX MACRS 7y',
    },
  },
  eu_commercial_vat: {
    energy_vat: {
      zhDefaults: ['能源购售增值税 (19%)', '能源购售增值税'],
      zh: '能源购售增值税',
      en: 'Energy Trade VAT',
    },
    om_vat: {
      zhDefaults: ['日常运维增值税 (19%)', '日常运维增值税'],
      zh: '日常运维增值税',
      en: 'Routine O&M VAT',
    },
    equip_capex: {
      zhDefaults: ['设备投资折旧 (19%, 20年)', '设备投资折旧'],
      zh: '设备投资折旧',
      en: 'Equipment CAPEX Depreciation',
    },
    overhaul_capex: {
      zhDefaults: ['设备大修折旧 (19%, 10年)', '设备大修折旧'],
      zh: '设备大修折旧',
      en: 'Major Overhaul Depreciation',
    },
  },
  intl_pre_tax_benchmark: {
    energy_pretax: {
      zhDefaults: ['能源购售（税前）'],
      zh: '能源购售（税前）',
      en: 'Energy Trade (Pre-Tax)',
    },
    om_pretax: {
      zhDefaults: ['运维费用（税前）'],
      zh: '运维费用（税前）',
      en: 'O&M Expense (Pre-Tax)',
    },
    capex_pretax: {
      zhDefaults: ['建设投资（税前, 20年）', '建设投资（税前）'],
      zh: '建设投资（税前）',
      en: 'CAPEX (Pre-Tax)',
    },
  },
}

const BUILTIN_TEMPLATE_ID_PATTERN = /^tpl\.([a-z0-9_]+)(?:\.v[2-9]\d*)?\.[a-z]{3}$/

function extractBuiltinTemplateSlug(profileId: string | null | undefined): string | null {
  if (!profileId) return null
  const match = BUILTIN_TEMPLATE_ID_PATTERN.exec(profileId)
  if (!match) return null
  const slug = match[1]
  return Object.prototype.hasOwnProperty.call(BUILTIN_TAX_CATEGORY_LABELS, slug) ? slug : null
}

/**
 * 为内置模板财税科目提供双语无硬编码税率显示名，同时完整保留用户自定义 display_name。
 * 仅当 profileId 命中内置模板且 display_name 精确匹配已知内置默认值时返回对应语言名称。
 */
export function localizeTaxCategoryDisplayName(
  categoryId: string,
  rawDisplayName: string,
  locale: 'zh' | 'en',
  profileId?: string | null,
): string {
  const trimmed = rawDisplayName.trim()
  if (!trimmed) return categoryId

  const slug = extractBuiltinTemplateSlug(profileId)
  if (!slug) return trimmed
  const entry = BUILTIN_TAX_CATEGORY_LABELS[slug]?.[categoryId]
  if (entry && entry.zhDefaults.includes(trimmed)) {
    return locale === 'zh' ? entry.zh : entry.en
  }
  return trimmed
}

export interface DefaultTaxCategories {
  energy_default?: string
  energy_by_carrier?: Record<string, string>
  energy_sale_by_carrier?: Record<string, string>
  maintenance?: string
  overhaul?: string
  construction?: string
}

export type TaxRoutingQuery =
  | { role: 'energy'; direction: 'purchase' | 'sale'; carrier: string }
  | { role: 'construction' }
  | { role: 'maintenance' }
  | { role: 'overhaul' }

export interface ResolvedTaxCategory {
  categoryId: string
  source: 'route' | 'single_candidate' | 'manual'
  candidates: TaxCategoryOption[]
}

export type InvalidTaxCategoryReason =
  | 'missing'
  | 'wrong_kind'
  | 'wrong_usage'
  | 'carrier_mismatch'
  | 'purchase_only_on_sale'

export interface InvalidTaxCategoryIssue {
  key: string
  deviceName: string
  feeKind: 'energy_tariff' | 'max_capacity_charge' | 'construction' | 'maintenance'
  feeLabel: string
  portName?: string
  itemIndex?: number
  currentCategory: string
  reason: InvalidTaxCategoryReason
  recommendedCategoryId: string
  recommendedDisplayName: string
  candidates: TaxCategoryOption[]
}

function isPlainObject(v: unknown): v is Record<string, unknown> {
  return typeof v === 'object' && v !== null && !Array.isArray(v)
}

function isPositiveDecimal(raw: string | undefined): boolean {
  if (!raw) return false
  const trimmed = raw.trim()
  if (!/^\+?\d+(?:\.\d+)?$/.test(trimmed)) return false
  return /[1-9]/.test(trimmed)
}

function decimalPercentLabel(raw: string | undefined): string | null {
  if (!raw) return null
  const trimmed = raw.trim()
  const n = Number(trimmed)
  if (!Number.isFinite(n)) return raw
  const pct = n * 100
  const formatted = Number.isInteger(pct) ? String(pct) : pct.toFixed(2).replace(/\.?0+$/, '')
  return `${formatted}%`
}

export function isPurchaseOnlyCategory(cat: TaxCategoryOption): boolean {
  return cat.kind === 'operating' && isPositiveDecimal(cat.vatRate) && (cat.creditPool === null || cat.creditPool === undefined)
}

/** 从 EffectiveFinanceConfig 解析完整科目选项（保留 usage / carriers / 税率 / 折旧摘要字段）。 */
export function parseTaxCategoryOptions(effectiveConfig: Record<string, unknown> | null | undefined): TaxCategoryOption[] {
  const rawCats = isPlainObject(effectiveConfig?.tax_categories)
    ? effectiveConfig.tax_categories
    : {}
  const profileObj = isPlainObject(effectiveConfig?.profile) ? effectiveConfig.profile : null
  const topLevelProfileId = typeof effectiveConfig?.profile_id === 'string' && effectiveConfig.profile_id.trim()
    ? effectiveConfig.profile_id.trim()
    : undefined
  const profileId = topLevelProfileId ?? (
    typeof profileObj?.id === 'string' && profileObj.id.trim()
      ? profileObj.id.trim()
      : undefined
  )
  const opts: TaxCategoryOption[] = []
  for (const [id, rawEntry] of Object.entries(rawCats)) {
    const entry = isPlainObject(rawEntry) ? rawEntry : {}
    const kind: 'operating' | 'capital' = entry.kind === 'capital' ? 'capital' : 'operating'
    const displayName =
      typeof entry.display_name === 'string' && entry.display_name.trim()
        ? entry.display_name
        : id
    const vatObj = isPlainObject(entry.vat_rate) ? entry.vat_rate : null
    const dedObj = isPlainObject(entry.deductible_ratio) ? entry.deductible_ratio : null
    const depObj = isPlainObject(entry.depreciation) ? entry.depreciation : null
    const rawUsage = entry.usage
    const usage: TaxCategoryUsage | undefined =
      rawUsage === 'energy' || rawUsage === 'maintenance' || rawUsage === 'general'
        ? rawUsage
        : undefined
    const carriers = Array.isArray(entry.carriers)
      ? entry.carriers.filter((c): c is string => typeof c === 'string' && c.trim().length > 0)
      : undefined
    const opt: TaxCategoryOption = {
      id,
      kind,
      displayName,
      ...(profileId ? { profileId } : {}),
      ...(kind === 'operating' ? { usage: usage ?? 'general' } : {}),
      ...(carriers && carriers.length > 0 ? { carriers } : {}),
      ...(typeof vatObj?.value === 'string' ? { vatRate: vatObj.value } : {}),
      ...(typeof dedObj?.value === 'string' ? { deductibleRatio: dedObj.value } : {}),
      ...('credit_pool' in entry
        ? { creditPool: typeof entry.credit_pool === 'string' ? entry.credit_pool : null }
        : {}),
      ...(typeof depObj?.method === 'string' ? { depreciationMethod: depObj.method } : {}),
      ...(typeof depObj?.life_years === 'number' ? { lifeYears: depObj.life_years } : {}),
    }
    opts.push(opt)
  }
  return opts
}

/** 从 EffectiveFinanceConfig 解析可选 default_tax_categories 路由表。 */
export function parseDefaultTaxCategories(
  effectiveConfig: Record<string, unknown> | null | undefined,
): DefaultTaxCategories {
  const raw = effectiveConfig?.default_tax_categories
  if (!isPlainObject(raw)) return {}
  const out: DefaultTaxCategories = {}
  if (typeof raw.energy_default === 'string' && raw.energy_default) {
    out.energy_default = raw.energy_default
  }
  if (typeof raw.maintenance === 'string' && raw.maintenance) {
    out.maintenance = raw.maintenance
  }
  if (typeof raw.overhaul === 'string' && raw.overhaul) {
    out.overhaul = raw.overhaul
  }
  if (typeof raw.construction === 'string' && raw.construction) {
    out.construction = raw.construction
  }
  if (isPlainObject(raw.energy_by_carrier)) {
    const map: Record<string, string> = {}
    for (const [k, v] of Object.entries(raw.energy_by_carrier)) {
      if (k && typeof v === 'string' && v) map[k] = v
    }
    if (Object.keys(map).length > 0) out.energy_by_carrier = map
  }
  if (isPlainObject(raw.energy_sale_by_carrier)) {
    const map: Record<string, string> = {}
    for (const [k, v] of Object.entries(raw.energy_sale_by_carrier)) {
      if (k && typeof v === 'string' && v) map[k] = v
    }
    if (Object.keys(map).length > 0) out.energy_sale_by_carrier = map
  }
  return out
}

export function filterEnergyTaxCategories(
  categories: readonly TaxCategoryOption[],
  direction: 'purchase' | 'sale',
  carrier: string,
): TaxCategoryOption[] {
  return categories.filter((cat) => {
    if (cat.kind !== 'operating') return false
    if ((cat.usage ?? 'general') === 'maintenance') return false
    if (cat.carriers && cat.carriers.length > 0 && carrier && !cat.carriers.includes(carrier)) {
      return false
    }
    if (direction === 'sale' && isPurchaseOnlyCategory(cat)) return false
    return true
  })
}

export function filterMaintenanceTaxCategories(
  categories: readonly TaxCategoryOption[],
  kind: MaintenanceItemSpec['kind'],
): TaxCategoryOption[] {
  if (kind === 'annual_series') {
    return categories.filter(
      (cat) => cat.kind === 'capital' || (cat.kind === 'operating' && (cat.usage ?? 'general') !== 'energy'),
    )
  }
  return categories.filter(
    (cat) => cat.kind === 'operating' && (cat.usage ?? 'general') !== 'energy',
  )
}

export function filterConstructionTaxCategories(
  categories: readonly TaxCategoryOption[],
): TaxCategoryOption[] {
  return categories.filter((cat) => cat.kind === 'capital')
}

export function resolveDefaultTaxCategory(
  categories: readonly TaxCategoryOption[],
  defaults: DefaultTaxCategories | null | undefined,
  query: TaxRoutingQuery,
): ResolvedTaxCategory {
  const routes = defaults ?? {}
  let candidates: TaxCategoryOption[]
  let routeOrder: Array<string | undefined>

  if (query.role === 'energy') {
    candidates = filterEnergyTaxCategories(categories, query.direction, query.carrier)
    routeOrder =
      query.direction === 'sale'
        ? [
            query.carrier ? routes.energy_sale_by_carrier?.[query.carrier] : undefined,
            query.carrier ? routes.energy_by_carrier?.[query.carrier] : undefined,
            routes.energy_default,
          ]
        : [
            query.carrier ? routes.energy_by_carrier?.[query.carrier] : undefined,
            routes.energy_default,
          ]
  } else if (query.role === 'construction') {
    candidates = filterConstructionTaxCategories(categories)
    routeOrder = [routes.construction]
  } else if (query.role === 'overhaul') {
    candidates = filterMaintenanceTaxCategories(categories, 'annual_series')
    // 明确取消回退至 maintenance 或 construction：未声明时仅唯一合法候选自动选用
    routeOrder = [routes.overhaul]
  } else {
    candidates = filterMaintenanceTaxCategories(categories, 'annual_constant')
    routeOrder = [routes.maintenance]
  }

  const candidateIds = new Set(candidates.map((c) => c.id))
  for (const id of routeOrder) {
    if (id && candidateIds.has(id)) {
      return { categoryId: id, source: 'route', candidates }
    }
  }
  if (candidates.length === 1) {
    return { categoryId: candidates[0].id, source: 'single_candidate', candidates }
  }
  return { categoryId: '', source: 'manual', candidates }
}

export function formatTaxCategorySummary(cat: TaxCategoryOption, zh: boolean): string {
  const parts: string[] = []
  const pct = decimalPercentLabel(cat.vatRate)
  if (pct !== null) {
    if (pct === '0%') {
      parts.push(zh ? '税率 0%' : '0% tax rate')
    } else {
      parts.push(zh ? `税率 ${pct}` : `${pct} tax rate`)
    }
  }
  if (cat.kind === 'capital') {
    if (cat.depreciationMethod === 'schedule') {
      parts.push(zh ? '比例表折旧' : 'schedule depr.')
    } else if (typeof cat.lifeYears === 'number') {
      parts.push(zh ? `${cat.lifeYears}年直线折旧` : `${cat.lifeYears}y straight-line`)
    }
  }
  return parts.join(' · ')
}

export function invalidTaxReasonText(reason: InvalidTaxCategoryReason, zh: boolean): string {
  switch (reason) {
    case 'missing':
      return zh ? '当前财税预设中不存在该科目' : 'Category not found in active profile'
    case 'wrong_kind':
      return zh ? '科目类型（经营/资本）与该费用不匹配' : 'Category kind does not match this fee'
    case 'wrong_usage':
      return zh ? '科目适用域与该费用不匹配' : 'Category usage does not match this fee'
    case 'carrier_mismatch':
      return zh ? '科目限定能源介质不包含当前端口介质' : 'Category carrier whitelist excludes this port'
    case 'purchase_only_on_sale':
      return zh ? '外售端口禁止绑定无抵扣池的纯采购科目' : 'Sale port forbids purchase-only category without credit pool'
  }
}

function diagnoseCategoryForQuery(
  catId: string,
  allCats: readonly TaxCategoryOption[],
  query: TaxRoutingQuery,
): InvalidTaxCategoryReason | null {
  const cat = allCats.find((c) => c.id === catId)
  if (!cat) return 'missing'
  if (query.role === 'energy') {
    if (cat.kind !== 'operating') return 'wrong_kind'
    if ((cat.usage ?? 'general') === 'maintenance') return 'wrong_usage'
    if (cat.carriers && cat.carriers.length > 0 && query.carrier && !cat.carriers.includes(query.carrier)) {
      return 'carrier_mismatch'
    }
    if (query.direction === 'sale' && isPurchaseOnlyCategory(cat)) return 'purchase_only_on_sale'
    return null
  }
  if (query.role === 'construction') {
    return cat.kind === 'capital' ? null : 'wrong_kind'
  }
  if (query.role === 'overhaul') {
    if (cat.kind === 'operating' && (cat.usage ?? 'general') === 'energy') return 'wrong_usage'
    return null
  }
  if (cat.kind !== 'operating') return 'wrong_kind'
  if ((cat.usage ?? 'general') === 'energy') return 'wrong_usage'
  return null
}

/** 扫描项目画布设备在当前 EffectiveFinanceConfig 下失效或不合规的 tax_category 引用。 */
export function findInvalidDeviceTaxCategories(
  devices: readonly Device[],
  effectiveConfig: Record<string, unknown> | null | undefined,
  zh: boolean,
): InvalidTaxCategoryIssue[] {
  if (!effectiveConfig) return []
  const cats = parseTaxCategoryOptions(effectiveConfig)
  const defaults = parseDefaultTaxCategories(effectiveConfig)
  const issues: InvalidTaxCategoryIssue[] = []

  const makeIssue = (
    params: Omit<InvalidTaxCategoryIssue, 'recommendedCategoryId' | 'recommendedDisplayName' | 'candidates'>,
    query: TaxRoutingQuery,
  ): InvalidTaxCategoryIssue => {
    const resolved = resolveDefaultTaxCategory(cats, defaults, query)
    const recCat = resolved.categoryId
      ? resolved.candidates.find((c) => c.id === resolved.categoryId)
      : undefined
    return {
      ...params,
      recommendedCategoryId: resolved.categoryId,
      recommendedDisplayName: recCat?.displayName ?? '',
      candidates: resolved.candidates,
    }
  }

  for (const dev of devices) {
    const econ = dev.economics
    if (!econ || !isPlainObject(econ)) continue
    if (dev.asset_origin === 'existing') {
      const tariffs = isPlainObject(econ.energy_tariffs) ? econ.energy_tariffs : {}
      for (const [portName, rawTariff] of Object.entries(tariffs)) {
        if (!isPlainObject(rawTariff)) continue
        const direction: 'purchase' | 'sale' = rawTariff.direction === 'sale' ? 'sale' : 'purchase'
        const carrier = dev.interfaces?.[portName]?.carrier ?? ''
        const query: TaxRoutingQuery = { role: 'energy', direction, carrier }
        const catId = typeof rawTariff.tax_category === 'string' ? rawTariff.tax_category : ''
        if (catId) {
          const reason = diagnoseCategoryForQuery(catId, cats, query)
          if (reason) {
            issues.push(
              makeIssue(
                {
                  key: `${dev.name}:tariff:${portName}`,
                  deviceName: dev.name,
                  feeKind: 'energy_tariff',
                  feeLabel: zh ? `端口计价 (${portName})` : `Port tariff (${portName})`,
                  portName,
                  currentCategory: catId,
                  reason,
                },
                query,
              ),
            )
          }
        }
        const mcc = isPlainObject(rawTariff.max_capacity_charge) ? rawTariff.max_capacity_charge : null
        const mccCat = typeof mcc?.tax_category === 'string' ? mcc.tax_category : ''
        if (mccCat) {
          const mccQuery: TaxRoutingQuery = { role: 'energy', direction: 'purchase', carrier }
          const mccReason = diagnoseCategoryForQuery(mccCat, cats, mccQuery)
          if (mccReason) {
            issues.push(
              makeIssue(
                {
                  key: `${dev.name}:mcc:${portName}`,
                  deviceName: dev.name,
                  feeKind: 'max_capacity_charge',
                  feeLabel: zh ? `最大容量费 (${portName})` : `Max capacity charge (${portName})`,
                  portName,
                  currentCategory: mccCat,
                  reason: mccReason,
                },
                mccQuery,
              ),
            )
          }
        }
      }
    } else {
      const construction = Array.isArray(econ.construction) ? econ.construction : []
      construction.forEach((rawItem, idx) => {
        if (!isPlainObject(rawItem)) return
        const catId = typeof rawItem.tax_category === 'string' ? rawItem.tax_category : ''
        if (!catId) return
        const query: TaxRoutingQuery = { role: 'construction' }
        const reason = diagnoseCategoryForQuery(catId, cats, query)
        if (reason) {
          issues.push(
            makeIssue(
              {
                key: `${dev.name}:cons:${idx}`,
                deviceName: dev.name,
                feeKind: 'construction',
                feeLabel: zh ? `建设费 #${idx + 1}` : `Construction #${idx + 1}`,
                itemIndex: idx,
                currentCategory: catId,
                reason,
              },
              query,
            ),
          )
        }
      })
      const maintenance = Array.isArray(econ.maintenance) ? econ.maintenance : []
      const kindCounts: Record<string, number> = {
        annual_constant: 0,
        annual_series: 0,
        interface_flow: 0,
      }
      maintenance.forEach((rawItem, idx) => {
        if (!isPlainObject(rawItem)) return
        const kind = typeof rawItem.kind === 'string' ? rawItem.kind : 'annual_constant'
        kindCounts[kind] = (kindCounts[kind] ?? 0) + 1
        const ordinal = kindCounts[kind]
        const catId = typeof rawItem.tax_category === 'string' ? rawItem.tax_category : ''
        if (!catId) return
        const query: TaxRoutingQuery = {
          role: kind === 'annual_series' ? 'overhaul' : 'maintenance',
        }
        const reason = diagnoseCategoryForQuery(catId, cats, query)
        if (reason) {
          const kindLabel =
            kind === 'annual_series'
              ? (zh ? `指定年大修维护 #${ordinal}` : `Scheduled overhaul #${ordinal}`)
              : kind === 'interface_flow'
                ? (zh ? `按流量变动维护 #${ordinal}` : `Flow-based O&M #${ordinal}`)
                : (zh ? `年度固定维护 #${ordinal}` : `Annual fixed O&M #${ordinal}`)
          issues.push(
            makeIssue(
              {
                key: `${dev.name}:maint:${idx}`,
                deviceName: dev.name,
                feeKind: 'maintenance',
                feeLabel: kindLabel,
                itemIndex: idx,
                currentCategory: catId,
                reason,
              },
              query,
            ),
          )
        }
      })
    }
  }
  return issues
}

/** 将用户确认的新税目映射写入设备 economics 深拷贝，保留全部价格与 ID 原样不变。 */
export function applyCategoryMappingsToEconomics(
  economics: DeviceEconomics,
  updates: ReadonlyArray<{ issue: InvalidTaxCategoryIssue; categoryId: string }>,
): DeviceEconomics {
  const next = JSON.parse(JSON.stringify(economics)) as DeviceEconomics
  for (const { issue, categoryId } of updates) {
    if (!categoryId) continue
    if (issue.feeKind === 'energy_tariff' && issue.portName && next.energy_tariffs?.[issue.portName]) {
      next.energy_tariffs[issue.portName].tax_category = categoryId
    } else if (
      issue.feeKind === 'max_capacity_charge'
      && issue.portName
      && next.energy_tariffs?.[issue.portName]?.max_capacity_charge
    ) {
      next.energy_tariffs[issue.portName].max_capacity_charge!.tax_category = categoryId
    } else if (
      issue.feeKind === 'construction'
      && typeof issue.itemIndex === 'number'
      && Array.isArray(next.construction)
      && next.construction[issue.itemIndex]
    ) {
      next.construction[issue.itemIndex].tax_category = categoryId
    } else if (
      issue.feeKind === 'maintenance'
      && typeof issue.itemIndex === 'number'
      && Array.isArray(next.maintenance)
      && next.maintenance[issue.itemIndex]
    ) {
      next.maintenance[issue.itemIndex].tax_category = categoryId
    }
  }
  return next
}
