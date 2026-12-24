/**
 * Copy-on-Drop 设备报价本地化 5 步确定性判定（与后端 quote_localization.py 一致）。
 *
 * 优先级：
 *   1. 无经济参数 → direct
 *   2. 跨地区能源价格 → confirm_local_tariff
 *   3. 含税口径不同或未知 → confirm_basis
 *   4. 币种不同 → 同地区且已有手动汇率时 auto_fx，否则 confirm_fx
 *   5. 其余情况 → direct
 */

import type { DeviceSummaryEconomicsDto, LocalArtifactDto } from '../customization'

export type QuoteLocalizationAction =
  | 'direct'
  | 'auto_fx'
  | 'confirm_fx'
  | 'confirm_basis'
  | 'confirm_local_tariff'

export interface QuoteLocalizationDecision {
  action: QuoteLocalizationAction
  quoteCurrency: string | null
  projectCurrency: string
  quoteRegion: string | null
  projectRegion: string | null
  quotePriceBasis: string | null
  projectPriceBasis: string | null
  savedExchangeRate: string | null
  hasEnergyTariffs: boolean
  hasPriceSeries: boolean
  crossRegion: boolean
  basisMismatch: boolean
  currencyMismatch: boolean
}

export function evaluatePrototypeQuoteLocalization(
  proto: LocalArtifactDto,
  ctx: {
    projectCurrency: string
    projectRegion: string | null
    projectPriceBasis: string | null
    projectExchangeRates: Record<string, string>
  },
): QuoteLocalizationDecision {
  const summary = proto.metadata?.device_summary?.economics_summary
  const hasEcon = Boolean(proto.metadata?.device_summary?.has_economics && summary)
  if (!hasEcon || !summary) {
    return {
      action: 'direct',
      quoteCurrency: null,
      projectCurrency: ctx.projectCurrency,
      quoteRegion: null,
      projectRegion: ctx.projectRegion,
      quotePriceBasis: null,
      projectPriceBasis: ctx.projectPriceBasis,
      savedExchangeRate: null,
      hasEnergyTariffs: false,
      hasPriceSeries: false,
      crossRegion: false,
      basisMismatch: false,
      currencyMismatch: false,
    }
  }

  const quoteCurrency = summary.currency ?? null
  const quoteRegion = summary.quote_region ?? null
  const quotePriceBasis = summary.price_basis ?? null
  const tariffs = Array.isArray(summary.energy_tariffs) ? summary.energy_tariffs : []
  const hasEnergyTariffs = tariffs.length > 0
  const hasPriceSeries = tariffs.some(
    (tf) => tf.pricing_kind === 'time_series' || tf.pricing_kind === 'monthly_daily',
  )
  const crossRegion =
    Boolean(quoteRegion || ctx.projectRegion) && quoteRegion !== ctx.projectRegion
  const basisMismatch =
    !quotePriceBasis || (ctx.projectPriceBasis !== null && quotePriceBasis !== ctx.projectPriceBasis)
  const currencyMismatch = Boolean(quoteCurrency && quoteCurrency !== ctx.projectCurrency)
  const savedExchangeRate =
    quoteCurrency && ctx.projectExchangeRates[quoteCurrency]
      ? ctx.projectExchangeRates[quoteCurrency]
      : null

  const base: Omit<QuoteLocalizationDecision, 'action'> = {
    quoteCurrency,
    projectCurrency: ctx.projectCurrency,
    quoteRegion,
    projectRegion: ctx.projectRegion,
    quotePriceBasis,
    projectPriceBasis: ctx.projectPriceBasis,
    savedExchangeRate,
    hasEnergyTariffs,
    hasPriceSeries,
    crossRegion,
    basisMismatch,
    currencyMismatch,
  }

  if (hasEnergyTariffs && crossRegion) {
    return { ...base, action: 'confirm_local_tariff' }
  }
  if (basisMismatch) {
    return { ...base, action: 'confirm_basis' }
  }
  if (currencyMismatch) {
    if (savedExchangeRate && !crossRegion) {
      return { ...base, action: 'auto_fx' }
    }
    return { ...base, action: 'confirm_fx' }
  }
  return { ...base, action: 'direct' }
}

/** 校验用户输入的手动汇率是否为有限正十进制字符串。 */
export function isValidPositiveDecimalRate(raw: string): boolean {
  const trimmed = raw.trim()
  if (!/^\d+(?:\.\d+)?$/.test(trimmed)) return false
  return /[1-9]/.test(trimmed)
}

/** 校验非负有限十进制报价字符串。 */
export function isValidNonNegativeDecimal(raw: string): boolean {
  const trimmed = raw.trim()
  return /^\d+(?:\.\d+)?$/.test(trimmed)
}

/** 校验有符号有限十进制电价/气价字符串（允许负电价）。 */
export function isValidSignedDecimal(raw: string): boolean {
  const trimmed = raw.trim()
  return /^[+-]?\d+(?:\.\d+)?$/.test(trimmed)
}

function parseScaledDecimal(raw: string): { negative: boolean; value: bigint; scale: number } | null {
  const trimmed = raw.trim()
  const match = /^([+-]?)(\d+)(?:\.(\d+))?$/.exec(trimmed)
  if (!match) return null
  const negative = match[1] === '-'
  const intPart = match[2]
  const fracPart = match[3] ?? ''
  return {
    negative,
    value: BigInt(`${intPart}${fracPart}`),
    scale: fracPart.length,
  }
}

function formatScaled4(q: bigint): string {
  const neg = q < 0n
  const abs = neg ? -q : q
  const intPart = abs / 10000n
  const fracPart = (abs % 10000n).toString().padStart(4, '0').replace(/0+$/, '')
  const body = fracPart ? `${intPart}.${fracPart}` : `${intPart}`
  return neg ? `-${body}` : body
}

/** 按 1 targetCurrency = rateStr sourceCurrency 做四位小数 HALF_UP 除法预览（支持负电价）。 */
export function divideDecimalByRate(rawValue: string, rateStr: string): string | null {
  const num = parseScaledDecimal(rawValue)
  const den = parseScaledDecimal(rateStr)
  if (!num || !den || den.negative || den.value === 0n) return null
  const exp = 4 + den.scale - num.scale
  let scaledNum = num.value
  let scaledDen = den.value
  if (exp >= 0) {
    scaledNum *= 10n ** BigInt(exp)
  } else {
    scaledDen *= 10n ** BigInt(-exp)
  }
  const quotient = scaledNum / scaledDen
  const remainder = scaledNum % scaledDen
  const rounded = remainder * 2n >= scaledDen ? quotient + 1n : quotient
  const signed = num.negative && rounded !== 0n ? -rounded : rounded
  return formatScaled4(signed)
}

/** 将单位字符串中的币种头替换为目标币种（兼容常见中文别名）。 */
export function replaceCurrencyUnitPrefix(
  unit: string,
  sourceCurrency: string | null,
  targetCurrency: string,
): string {
  const raw = unit.trim()
  const slashIdx = raw.indexOf('/')
  const head = (slashIdx >= 0 ? raw.slice(0, slashIdx) : raw).trim()
  const tail = slashIdx >= 0 ? raw.slice(slashIdx) : ''
  const aliasMap: Record<string, string> = {
    元: 'CNY',
    人民币: 'CNY',
    美元: 'USD',
    欧元: 'EUR',
    日元: 'JPY',
    英镑: 'GBP',
  }
  const normHead = aliasMap[head] ?? head
  if (sourceCurrency && normHead !== sourceCurrency && head !== sourceCurrency) {
    return raw
  }
  return `${targetCurrency}${tail}`
}

export interface FxPreviewRow {
  key: string
  label: string
  original: string
  converted: string | null
}

/** 基于设备摘要生成拖入汇率换算预览行。 */
export function computeFxPreviewRows(
  summary: DeviceSummaryEconomicsDto | null | undefined,
  sourceCurrency: string | null,
  targetCurrency: string,
  rateStr: string,
): FxPreviewRow[] {
  if (!summary) return []
  const validRate = Boolean(sourceCurrency && sourceCurrency !== targetCurrency && isValidPositiveDecimalRate(rateStr))
  const rows: FxPreviewRow[] = []
  const pushRow = (key: string, label: string, atom: { value: string; unit: string }) => {
    const convertedVal =
      sourceCurrency && sourceCurrency !== targetCurrency
        ? (validRate ? divideDecimalByRate(atom.value, rateStr) : null)
        : atom.value
    const nextUnit =
      sourceCurrency && sourceCurrency !== targetCurrency
        ? replaceCurrencyUnitPrefix(atom.unit, sourceCurrency, targetCurrency)
        : atom.unit
    rows.push({
      key,
      label,
      original: `${atom.value} ${atom.unit}`,
      converted: convertedVal !== null ? `${convertedVal} ${nextUnit}` : null,
    })
  }
  for (const item of summary.construction ?? []) {
    if (item.fixed) {
      pushRow(`cap-${item.id}-fixed`, `${item.id} (fixed)`, item.fixed)
    }
    for (const term of item.linear ?? []) {
      pushRow(`cap-${item.id}-${term.property}`, `${item.id} · ${term.property}`, term.unit_cost)
    }
  }
  for (const item of summary.maintenance ?? []) {
    if (item.unit_cost) {
      const target = item.property ?? item.interface ?? item.kind
      pushRow(`maint-${item.id}`, `${item.id} · ${target}`, item.unit_cost)
    }
  }
  for (const tf of summary.energy_tariffs ?? []) {
    if (tf.value) {
      pushRow(`tariff-${tf.interface}`, `${tf.interface} (${tf.direction})`, tf.value)
    }
  }
  return rows
}

export interface ManualQuoteField {
  path: string[]
  label: string
  unit: string
  original: string
  allowNegative?: boolean
}

/** 基于完整 economics 字段列表生成汇率换算预览行（覆盖年度维护计划、最大容量费与阶梯单价）。 */
export function computeFxPreviewRowsFromEconomics(
  economics: Record<string, unknown> | null | undefined,
  sourceCurrency: string | null,
  targetCurrency: string,
  rateStr: string,
): FxPreviewRow[] {
  const fields = extractManualQuoteFields(economics, sourceCurrency, targetCurrency)
  const sameCurrency = !sourceCurrency || sourceCurrency === targetCurrency
  const validRate = !sameCurrency && isValidPositiveDecimalRate(rateStr)
  return fields.map((field) => {
    const rawVal = field.original.split(' ', 1)[0] ?? ''
    const convertedVal = sameCurrency
      ? rawVal
      : (validRate ? divideDecimalByRate(rawVal, rateStr) : null)
    return {
      key: field.path.join('.'),
      label: field.label,
      original: field.original,
      converted: convertedVal !== null ? `${convertedVal} ${field.unit}` : null,
    }
  })
}

/** 从完整 prototype economics 提取可手工填写的本地报价字段列表。 */
export function extractManualQuoteFields(
  economics: Record<string, unknown> | null | undefined,
  sourceCurrency: string | null,
  targetCurrency: string,
): ManualQuoteField[] {
  if (!economics || typeof economics !== 'object') return []
  const fields: ManualQuoteField[] = []
  const pushAtom = (
    path: string[],
    label: string,
    atom: unknown,
    allowNegative = false,
  ) => {
    if (!atom || typeof atom !== 'object') return
    const rec = atom as Record<string, unknown>
    if (typeof rec.value !== 'string' || typeof rec.unit !== 'string') return
    fields.push({
      path,
      label,
      unit: replaceCurrencyUnitPrefix(rec.unit, sourceCurrency, targetCurrency),
      original: `${rec.value} ${rec.unit}`,
      ...(allowNegative ? { allowNegative: true } : {}),
    })
  }
  const construction = Array.isArray(economics.construction) ? economics.construction : []
  construction.forEach((item, i) => {
    if (!item || typeof item !== 'object') return
    const rec = item as Record<string, unknown>
    const id = typeof rec.id === 'string' ? rec.id : `cap_${i + 1}`
    pushAtom(['construction', String(i), 'fixed'], `${id} (fixed)`, rec.fixed)
    const linear = Array.isArray(rec.linear) ? rec.linear : []
    linear.forEach((term, j) => {
      if (!term || typeof term !== 'object') return
      const tr = term as Record<string, unknown>
      const prop = typeof tr.property === 'string' ? tr.property : `term_${j + 1}`
      pushAtom(['construction', String(i), 'linear', String(j), 'unit_cost'], `${id} · ${prop}`, tr.unit_cost)
    })
  })
  const maintenance = Array.isArray(economics.maintenance) ? economics.maintenance : []
  maintenance.forEach((item, i) => {
    if (!item || typeof item !== 'object') return
    const rec = item as Record<string, unknown>
    const id = typeof rec.id === 'string' ? rec.id : `maint_${i + 1}`
    pushAtom(['maintenance', String(i), 'unit_cost'], `${id}`, rec.unit_cost)
    if (rec.schedule && typeof rec.schedule === 'object') {
      for (const [yr, atom] of Object.entries(rec.schedule as Record<string, unknown>)) {
        pushAtom(['maintenance', String(i), 'schedule', yr], `${id} · Y${yr}`, atom)
      }
    }
  })
  const tariffs =
    economics.energy_tariffs && typeof economics.energy_tariffs === 'object'
      ? (economics.energy_tariffs as Record<string, unknown>)
      : {}
  for (const [iface, tf] of Object.entries(tariffs)) {
    if (!tf || typeof tf !== 'object') continue
    const tfRec = tf as Record<string, unknown>
    const pricing = tfRec.pricing as Record<string, unknown> | undefined
    if (pricing?.kind === 'constant') {
      pushAtom(
        ['energy_tariffs', iface, 'pricing', 'value'],
        `${iface} (${String(tfRec.direction ?? '')})`,
        pricing.value,
        true,
      )
    } else if (pricing?.kind === 'monthly_tiered' && Array.isArray(pricing.tiers)) {
      pricing.tiers.forEach((tier, j) => {
        if (!tier || typeof tier !== 'object') return
        pushAtom(
          ['energy_tariffs', iface, 'pricing', 'tiers', String(j), 'price'],
          `${iface} tier #${j + 1}`,
          (tier as Record<string, unknown>).price,
          true,
        )
      })
    }
    const mcc = tfRec.max_capacity_charge as Record<string, unknown> | undefined
    if (mcc) {
      pushAtom(['energy_tariffs', iface, 'max_capacity_charge', 'rate'], `${iface} max_capacity_charge`, mcc.rate)
    }
  }
  return fields
}

/** 根据用户填写的本地报价与本地价格序列构造提交给 clone_prototype 的 economics 覆盖。 */
export function buildManualLocalizedEconomics(
  baseEconomics: Record<string, unknown>,
  fields: ReadonlyArray<ManualQuoteField>,
  valuesByPath: Record<string, string>,
  selectedPriceSeriesByIface: Record<
    string,
    { oid: string; mode: 'data_repeat' | 'data_full'; resolution: string; point_count: number; unit: string } | null
  >,
): Record<string, unknown> {
  const clone = JSON.parse(JSON.stringify(baseEconomics)) as Record<string, unknown>
  delete clone.quote_region
  delete clone.price_basis
  for (const field of fields) {
    const key = field.path.join('.')
    const val = (valuesByPath[key] ?? '').trim()
    let cur: unknown = clone
    for (let i = 0; i < field.path.length; i += 1) {
      const seg = field.path[i]
      if (i === field.path.length - 1) {
        if (cur && typeof cur === 'object') {
          ;(cur as Record<string, unknown>)[seg] = { value: val, unit: field.unit }
        }
      } else if (Array.isArray(cur)) {
        cur = cur[Number(seg)]
      } else if (cur && typeof cur === 'object') {
        cur = (cur as Record<string, unknown>)[seg]
      }
    }
  }
  const tariffs = clone.energy_tariffs as Record<string, Record<string, unknown>> | undefined
  if (tariffs && typeof tariffs === 'object') {
    for (const [iface, tf] of Object.entries(tariffs)) {
      const pricing = tf?.pricing as Record<string, unknown> | undefined
      if (!pricing) continue
      const chosen = selectedPriceSeriesByIface[iface]
      if (chosen) {
        tf.pricing = {
          kind: 'time_series',
          mode: chosen.mode,
          ref: chosen.oid,
          series_meta: {
            resolution: chosen.resolution,
            point_count: chosen.point_count,
            unit: chosen.unit,
          },
        }
      } else if (pricing.kind === 'time_series') {
        // 未选本地序列则清除原型外币路径与元数据，保留 kind/mode 待后续绑定
        delete pricing.path
        delete pricing.ref
        delete pricing.series_meta
      } else if (pricing.kind === 'monthly_daily') {
        pricing.months = {}
      }
    }
  }
  return clone
}
