/**
 * 无汇率多地区报价展示与参考报价辅助（纯函数，无汇率换算）。
 */

import type { DeviceSummaryDto, DeviceSummaryEconomicsDto } from '../customization'
import { regionCodeToFlagEmoji } from '../../shared/units'

export interface ReferenceQuoteRow {
  label: string
  value: string
  unit: string
}

export interface RegionalReferenceQuote {
  regionCode: string | null
  currency: string | null
  priceBasis: string | null
  rows: ReferenceQuoteRow[]
}

/** 渲染地区徽标文本（可派生 ISO-2 旗帜 Emoji 时前置，否则优雅降级为纯文本）。 */
export function formatRegionBadge(code: string): string {
  const flag = regionCodeToFlagEmoji(code)
  return flag ? `${flag} ${code}` : code
}

function extractSummaryRows(summary: DeviceSummaryEconomicsDto): ReferenceQuoteRow[] {
  const rows: ReferenceQuoteRow[] = []
  for (const item of summary.construction ?? []) {
    if (item.fixed && typeof item.fixed === 'object') {
      const f = item.fixed as { value?: string; unit?: string }
      if (f.value !== undefined) {
        rows.push({ label: `${item.id} (fixed)`, value: String(f.value), unit: String(f.unit ?? '') })
      }
    }
    for (const lin of item.linear ?? []) {
      const uc = lin.unit_cost as { value?: string; unit?: string } | undefined
      if (uc?.value !== undefined) {
        rows.push({ label: `${item.id}.${lin.property}`, value: String(uc.value), unit: String(uc.unit ?? '') })
      }
    }
  }
  for (const item of summary.maintenance ?? []) {
    if (item.unit_cost && typeof item.unit_cost === 'object') {
      const uc = item.unit_cost as { value?: string; unit?: string }
      if (uc.value !== undefined) {
        rows.push({ label: `${item.id}`, value: String(uc.value), unit: String(uc.unit ?? '') })
      }
    } else if (item.kind === 'annual_series') {
      const count = (item as { schedule_count?: number }).schedule_count
      rows.push({
        label: `${item.id}`,
        value: typeof count === 'number' ? `annual_series (${count})` : 'annual_series',
        unit: summary.currency ?? '',
      })
    }
  }
  for (const tariff of summary.energy_tariffs ?? []) {
    const capSuffix = tariff.has_max_capacity_charge ? ' + max_capacity_charge' : ''
    if (tariff.pricing_kind === 'constant' && tariff.value && typeof tariff.value === 'object') {
      const v = tariff.value as { value?: string; unit?: string }
      if (v.value !== undefined) {
        rows.push({
          label: `${tariff.interface} (${tariff.direction})${capSuffix}`,
          value: String(v.value),
          unit: String(v.unit ?? ''),
        })
      }
    } else if (tariff.pricing_kind) {
      rows.push({
        label: `${tariff.interface} (${tariff.direction})${capSuffix}`,
        value: tariff.pricing_kind,
        unit: summary.currency ?? '',
      })
    }
  }
  return rows
}

/**
 * 从设备原型摘要提取只读「其他地区参考报价」列表。
 * 若排除当前已匹配地区后为空，返回空数组（侧栏静默不展示）。
 */
export function buildReferenceQuotes(
  summary: DeviceSummaryDto | null | undefined,
  excludeRegion?: string | null,
): RegionalReferenceQuote[] {
  if (!summary) return []
  const out: RegionalReferenceQuote[] = []
  if (summary.regional_economics_summary && typeof summary.regional_economics_summary === 'object') {
    for (const [rCode, block] of Object.entries(summary.regional_economics_summary)) {
      if (excludeRegion && rCode === excludeRegion) continue
      if (!block) continue
      const rows = extractSummaryRows(block)
      if (rows.length === 0) continue
      out.push({
        regionCode: rCode,
        currency: block.currency ?? null,
        priceBasis: block.price_basis ?? null,
        rows,
      })
    }
    return out
  }
  if (summary.economics_summary) {
    const block = summary.economics_summary
    const qr = block.quote_region ?? null
    if (excludeRegion && qr === excludeRegion) return []
    const rows = extractSummaryRows(block)
    if (rows.length > 0) {
      out.push({
        regionCode: qr,
        currency: block.currency ?? null,
        priceBasis: block.price_basis ?? null,
        rows,
      })
    }
  }
  return out
}
