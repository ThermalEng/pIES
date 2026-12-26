/**
 * 1.8.0 设备实例内聚经济参数编辑器（表单 ↔ YAML 双视图，原生兼容粘贴 JSON）。
 *
 * - existing（存量设备）：仅配置端口能源计价 energy_tariffs（constant / time_series /
 *   monthly_tiered）及可选最大容量费 max_capacity_charge。
 * - new（新建设备）：仅配置多科目建设费 construction[] 与混合维护费 maintenance[]
 *   （annual_constant / annual_series / interface_flow）。
 */

import { useEffect, useMemo, useRef, useState } from 'react'

import { Alert, Badge, Button, Input, Select, Textarea } from '../../../components/ui'
import { useI18n } from '../../../i18n'
import {
  formatTaxCategorySummary,
  localizeTaxCategoryDisplayName,
  resolveDefaultTaxCategory,
} from '../../finance'
import type {
  DefaultTaxCategories,
  ResolvedTaxCategory,
  TaxCategoryOption,
} from '../../finance'
import {
  defaultEnergyVolumeUnit,
  deriveAnnualConstantUnitCostUnit,
  deriveInterfaceFlowUnitCostUnit,
  deriveLinearUnitCostUnit,
} from '../../../shared/units'
import { parseYamlOrJsonObject, serializeYamlDoc } from '../../../shared/yamlDoc'
import { formatRegionBadge } from '../quoteLocalization'
import type { RegionalReferenceQuote } from '../quoteLocalization'

export {
  defaultEnergyVolumeUnit,
  deriveAnnualConstantUnitCostUnit,
  deriveInterfaceFlowUnitCostUnit,
  deriveLinearUnitCostUnit,
}
export type { TaxCategoryOption }
import type {
  ConstructionItemSpec,
  DeviceEconomics,
  DeviceKind,
  DevicePropertyRole,
  EnergyTariffPricing,
  EnergyTariffSpec,
  MaintenanceItemSpec,
  MonetaryAmountAtom,
  MonthlyTierEntry,
  PriceSeriesMeta,
} from '../../../types'

export interface PriceSeriesOption {
  datasetVersionId: number
  column?: string
  label: string
  resolution: string
  point_count: number
  unit: string
  source_mode?: string | null
  isSeed?: boolean
}

function priceOptionKey(o: { datasetVersionId: number; column?: string }): string {
  return o.column ? `${o.datasetVersionId}:${o.column}` : String(o.datasetVersionId)
}

function findPriceOption(
  options: readonly PriceSeriesOption[],
  vid: number | null | undefined,
  column?: string,
): PriceSeriesOption | undefined {
  if (vid == null) return undefined
  if (column) {
    return (
      options.find((o) => o.datasetVersionId === vid && o.column === column) ??
      options.find((o) => o.datasetVersionId === vid)
    )
  }
  return options.find((o) => o.datasetVersionId === vid)
}

export interface DeviceEconomicsPortInfo {
  name: string
  direction: string
  carrier: string
  unit: string | null
  /** 该端口当前在画布上是否存在连线；省略时默认视为已连接。 */
  connected?: boolean
}

export interface DeviceEconomicsPropertyOption {
  name: string
  label?: string
  unit?: string
  role?: DevicePropertyRole
  /** 是否为数值属性（含 null 未设定的数值规模参数）；非数值（string/boolean）不可作为按规模乘算计费基准。 */
  isNumeric?: boolean
}

/**
 * 过滤可用于经济参数“按规模乘算”计费基准的属性名列表：
 * - 始终剔除明确标为非数值（`isNumeric === false`，如 string/boolean）的属性；
 * - 若设备任意属性声明了 `role`（`sizing` / `technical` / `constant`），则仅暴露 `role === 'sizing'` 的数值属性；
 * - 若设备未标注任何 `role`（兼容既有/第三方设备），回退暴露全部数值属性。
 */
export function filterSizingPropertyNames(
  propertyNames: readonly string[],
  propertyOptions?: readonly Pick<DeviceEconomicsPropertyOption, 'name' | 'role' | 'isNumeric'>[],
): string[] {
  const nonNumericSet = new Set(
    (propertyOptions ?? []).filter((opt) => opt.isNumeric === false).map((opt) => opt.name),
  )
  const numericNames = propertyNames.filter((name) => !nonNumericSet.has(name))
  const hasAnyRole = Boolean(
    propertyOptions?.some(
      (opt) => opt.role === 'sizing' || opt.role === 'technical' || opt.role === 'constant',
    ),
  )
  if (!hasAnyRole) return numericNames
  const sizingSet = new Set(
    (propertyOptions ?? [])
      .filter((opt) => opt.role === 'sizing' && opt.isNumeric !== false)
      .map((opt) => opt.name),
  )
  return numericNames.filter((name) => sizingSet.has(name))
}

export interface DeviceEconomicsEditorProps {
  deviceId: string
  deviceKind: DeviceKind
  currency: string
  ports: DeviceEconomicsPortInfo[]
  propertyNames: string[]
  propertyOptions?: DeviceEconomicsPropertyOption[]
  economics: DeviceEconomics | null | undefined
  taxCategories: TaxCategoryOption[]
  defaultTaxCategories?: DefaultTaxCategories
  taxCategoriesState?: 'idle' | 'loading' | 'ready' | 'error'
  taxCategoriesError?: string | null
  onRetryTaxCategories?: () => void
  priceSeriesOptions: PriceSeriesOption[]
  priceSeriesState?: 'loading' | 'ready' | 'error'
  onRetryPriceSeries?: () => void
  onAddPriceSeries?: () => void
  /** 项目基线全运营期总步数（用于校验全运营期 data_full 价格序列）。 */
  projectHorizonSteps?: number | null
  /** 只读「其他地区参考报价」（来源于本机仍安装的 source_prototype；缺失时静默不展示）。 */
  referenceQuotes?: RegionalReferenceQuote[]
  onDirtyChange?: (dirty: boolean) => void
  disabled?: boolean
  onSave: (next: DeviceEconomics | null) => Promise<void> | void
}

function isPlainObject(v: unknown): v is Record<string, unknown> {
  return typeof v === 'object' && v !== null && !Array.isArray(v)
}

function isAmountAtom(v: unknown): boolean {
  return isPlainObject(v) && typeof v.value === 'string' && typeof v.unit === 'string'
}

/**
 * 表单视图最小结构可表示性判定（不做领域财税校验，仅确保表单控件读取的嵌套字段完整，
 * 避免人工编写中合法 YAML 语法但结构未完成时切换或重新打开表单抛出渲染异常）。
 * 返回 null 表示可安全在表单中渲染；否则返回缺少/不完整字段路径。
 */
export function checkFormRepresentableEconomics(kind: DeviceKind, value: unknown): string | null {
  if (value === null || value === undefined) return null
  if (!isPlainObject(value)) return 'economics'

  if (kind === 'existing') {
    const tariffs = value.energy_tariffs
    if (tariffs === undefined) return null
    if (!isPlainObject(tariffs)) return 'energy_tariffs'
    for (const [portName, rawTariff] of Object.entries(tariffs)) {
      const pfx = `energy_tariffs.${portName}`
      if (!isPlainObject(rawTariff)) return pfx
      if (rawTariff.direction !== 'purchase' && rawTariff.direction !== 'sale') return `${pfx}.direction`
      if (typeof rawTariff.tax_category !== 'string') return `${pfx}.tax_category`
      const pricing = rawTariff.pricing
      if (!isPlainObject(pricing) || typeof pricing.kind !== 'string') return `${pfx}.pricing`
      if (pricing.kind === 'constant') {
        if (!isAmountAtom(pricing.value)) return `${pfx}.pricing.value`
      } else if (pricing.kind === 'time_series') {
        if (pricing.mode !== 'data_full') return `${pfx}.pricing.mode`
        const vid = pricing.dataset_version_id
        if (
          vid !== undefined
          && vid !== null
          && (typeof vid !== 'number' || !Number.isInteger(vid) || vid < 1)
        ) {
          return `${pfx}.pricing.dataset_version_id`
        }
        if (
          pricing.column !== undefined
          && pricing.column !== null
          && (typeof pricing.column !== 'string' || !pricing.column.trim())
        ) {
          return `${pfx}.pricing.column`
        }
      } else if (pricing.kind === 'monthly_tiered') {
        if (!Array.isArray(pricing.tiers)) return `${pfx}.pricing.tiers`
        for (let i = 0; i < pricing.tiers.length; i += 1) {
          const tier = pricing.tiers[i]
          if (!isPlainObject(tier) || !isAmountAtom(tier.price)) return `${pfx}.pricing.tiers[${i}].price`
          if (tier.up_to !== null && tier.up_to !== undefined && !isAmountAtom(tier.up_to)) {
            return `${pfx}.pricing.tiers[${i}].up_to`
          }
        }
      } else {
        return `${pfx}.pricing.kind`
      }
      if (rawTariff.max_capacity_charge !== undefined && rawTariff.max_capacity_charge !== null) {
        const mcc = rawTariff.max_capacity_charge
        if (
          !isPlainObject(mcc)
          || !isAmountAtom(mcc.rate)
          || (mcc.tax_category !== undefined && typeof mcc.tax_category !== 'string')
        ) {
          return `${pfx}.max_capacity_charge`
        }
      }
    }
    return null
  }

  const cons = value.construction
  if (cons !== undefined) {
    if (!Array.isArray(cons)) return 'construction'
    for (let i = 0; i < cons.length; i += 1) {
      const item = cons[i]
      if (!isPlainObject(item) || typeof item.id !== 'string' || typeof item.tax_category !== 'string') {
        return `construction[${i}]`
      }
      if (item.fixed !== undefined && !isAmountAtom(item.fixed)) return `construction[${i}].fixed`
      if (item.linear !== undefined) {
        if (!Array.isArray(item.linear)) return `construction[${i}].linear`
        for (let j = 0; j < item.linear.length; j += 1) {
          const ln = item.linear[j]
          if (!isPlainObject(ln) || typeof ln.property !== 'string' || !isAmountAtom(ln.unit_cost)) {
            return `construction[${i}].linear[${j}]`
          }
        }
      }
    }
  }

  const maint = value.maintenance
  if (maint !== undefined) {
    if (!Array.isArray(maint)) return 'maintenance'
    for (let i = 0; i < maint.length; i += 1) {
      const item = maint[i]
      if (!isPlainObject(item) || typeof item.id !== 'string' || typeof item.tax_category !== 'string') {
        return `maintenance[${i}]`
      }
      if (item.kind === 'annual_constant') {
        if (!isAmountAtom(item.unit_cost)) return `maintenance[${i}].unit_cost`
        if (item.property !== undefined && typeof item.property !== 'string') return `maintenance[${i}].property`
      } else if (item.kind === 'annual_series') {
        if (!isPlainObject(item.schedule)) return `maintenance[${i}].schedule`
        if (item.property !== undefined && typeof item.property !== 'string') return `maintenance[${i}].property`
        for (const [yr, atom] of Object.entries(item.schedule)) {
          if (!isAmountAtom(atom)) return `maintenance[${i}].schedule.${yr}`
        }
      } else if (item.kind === 'interface_flow') {
        if (typeof item.interface !== 'string') return `maintenance[${i}].interface`
        if (item.aggregation !== 'integrate_positive' && item.aggregation !== 'sum_positive') {
          return `maintenance[${i}].aggregation`
        }
        if (!isAmountAtom(item.unit_cost)) return `maintenance[${i}].unit_cost`
      } else {
        return `maintenance[${i}].kind`
      }
    }
  }
  return null
}

/**
 * 判断阶梯单价是否为非凸情形（购入递减或售出递增将引入二进制变量并显著降低 MILP 求解速度）。
 * 仅作为前端辅助提示：各档单位一致时按数值顺序判断；混用不同单位时不在前端做量纲换算，
 * 交由后端权威换算与认证，避免跨单位裸数值误判。
 */
export function isTieredPricingNonConvex(
  direction: 'purchase' | 'sale',
  tiers: readonly MonthlyTierEntry[],
): boolean {
  const units = new Set<string>()
  const prices: number[] = []
  for (const tier of tiers) {
    const unit = tier.price?.unit?.trim()
    if (unit) units.add(unit)
    const n = Number(tier.price?.value)
    if (!Number.isFinite(n)) return false
    prices.push(n)
  }
  if (units.size > 1) return false
  for (let i = 1; i < prices.length; i += 1) {
    if (direction === 'purchase' && prices[i] < prices[i - 1]) return true
    if (direction === 'sale' && prices[i] > prices[i - 1]) return true
  }
  return false
}

/**
 * 按边界设备端口物理流向推导表单默认合同交易方向：
 * - 设备 `out` 口（向园区系统输出能量 = 系统入口）→ `purchase`（购入）
 * - 设备 `in` 口（从园区系统吸收能量 = 系统出口）→ `sale`（外售）
 * 双向/预定义/盲口不支持端口计价，返回 null。
 */
export function defaultTariffDirectionForPort(portDirection: string): 'purchase' | 'sale' | null {
  if (portDirection === 'out') return 'purchase'
  if (portDirection === 'in') return 'sale'
  return null
}

/** 端口是否满足 1.8.0 单向端口经济计价资格（仅 in / out）。 */
export function isTariffEligiblePort(port: Pick<DeviceEconomicsPortInfo, 'direction'>): boolean {
  return port.direction === 'in' || port.direction === 'out'
}

function defaultEnergyUnit(currency: string, portUnit: string | null): string {
  return deriveInterfaceFlowUnitCostUnit(currency, portUnit, 'integrate_positive')
}

function defaultPowerRateUnit(currency: string, portUnit: string | null): string {
  return deriveLinearUnitCostUnit(currency, portUnit || 'kW')
}

function cloneEconomics(econ: DeviceEconomics | null | undefined): DeviceEconomics {
  if (!econ || typeof econ !== 'object') return {}
  return JSON.parse(JSON.stringify(econ)) as DeviceEconomics
}

/**
 * 严格区分“空经济配置”与“结构非法的经济配置”：
 * 仅空映射 `{}` 或仅含空集合字段（`energy_tariffs: {}` / `construction: []` / `maintenance: []`）
 * 视为空配置并可归一化为 `null`；任何非法值（如 `construction: 1000`）均返回 false，
 * 保存时原样交后端权威校验，避免静默清空原有配置。
 */
export function isEmptyEconomics(econ: unknown): boolean {
  if (!isPlainObject(econ)) return false
  for (const [k, v] of Object.entries(econ)) {
    if (k === 'energy_tariffs') {
      if (isPlainObject(v) && Object.keys(v).length === 0) continue
      return false
    }
    if (k === 'construction' || k === 'maintenance') {
      if (Array.isArray(v) && v.length === 0) continue
      return false
    }
    return false
  }
  return true
}

/** 逐年维护 schedule 重命名年份键：冲突年份拒绝合并覆盖，保留原有全部记录。 */
export function renameAnnualSeriesYear(
  schedule: Record<string, MonetaryAmountAtom>,
  oldYear: string,
  nextYearRaw: string,
):
  | { ok: true; schedule: Record<string, MonetaryAmountAtom> }
  | { ok: false; reason: 'empty' | 'duplicate'; conflictYear?: string } {
  const nextYear = nextYearRaw.trim()
  if (!nextYear) return { ok: false, reason: 'empty' }
  if (nextYear === oldYear) return { ok: true, schedule }
  if (Object.prototype.hasOwnProperty.call(schedule, nextYear)) {
    return { ok: false, reason: 'duplicate', conflictYear: nextYear }
  }
  const nextSched: Record<string, MonetaryAmountAtom> = {}
  for (const [k, v] of Object.entries(schedule)) {
    nextSched[k === oldYear ? nextYear : k] = v
  }
  return { ok: true, schedule: nextSched }
}

/** 逐年维护 schedule 删除单个运营年条目。 */
export function removeAnnualSeriesYear(
  schedule: Record<string, MonetaryAmountAtom>,
  year: string,
): Record<string, MonetaryAmountAtom> {
  const nextSched: Record<string, MonetaryAmountAtom> = {}
  for (const [k, v] of Object.entries(schedule)) {
    if (k !== year) nextSched[k] = v
  }
  return nextSched
}

function AnnualSeriesScheduleEditor({
  itemIdx,
  schedule,
  defaultUnit,
  disabled,
  zh,
  onChange,
}: {
  itemIdx: number
  schedule: Record<string, MonetaryAmountAtom>
  defaultUnit: string
  disabled: boolean
  zh: boolean
  onChange: (nextSchedule: Record<string, MonetaryAmountAtom>) => void
}) {
  const [yearDrafts, setYearDrafts] = useState<Record<string, string>>({})
  const [conflictYear, setConflictYear] = useState<string | null>(null)

  useEffect(() => {
    setYearDrafts((prev) => {
      const next: Record<string, string> = {}
      for (const k of Object.keys(prev)) {
        if (Object.prototype.hasOwnProperty.call(schedule, k)) next[k] = prev[k]
      }
      return next
    })
  }, [schedule])

  const commitYearRename = (yr: string) => {
    const raw = yearDrafts[yr]
    if (raw === undefined) return
    const result = renameAnnualSeriesYear(schedule, yr, raw)
    if (!result.ok) {
      if (result.reason === 'duplicate') {
        setConflictYear(result.conflictYear ?? raw.trim())
      } else {
        setYearDrafts((prev) => {
          const copy = { ...prev }
          delete copy[yr]
          return copy
        })
      }
      return
    }
    setConflictYear(null)
    setYearDrafts((prev) => {
      const copy = { ...prev }
      delete copy[yr]
      return copy
    })
    if (result.schedule !== schedule) onChange(result.schedule)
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
      {Object.keys(schedule).length > 0 ? (
        <div className="mp-econ-schedule-head" aria-hidden="true">
          <span>{zh ? '年份' : 'Year'}</span>
          <span>{zh ? '金额' : 'Amount'}</span>
          <span>{zh ? '单位' : 'Unit'}</span>
          <span />
        </div>
      ) : null}
      {Object.entries(schedule).map(([yr, atom]) => (
        <div key={yr} className="mp-econ-schedule-row">
          <Input
            aria-label={`maintenance[${itemIdx}].year[${yr}]`}
            value={yearDrafts[yr] ?? yr}
            disabled={disabled}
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
            disabled={disabled}
            onChange={(e) =>
              onChange({
                ...schedule,
                [yr]: { ...atom, value: e.target.value },
              })
            }
          />
          <Input
            className="mp-econ-unit-input"
            aria-label={`maintenance[${itemIdx}].schedule[${yr}].unit`}
            value={atom.unit}
            disabled={disabled}
            onChange={(e) =>
              onChange({
                ...schedule,
                [yr]: { ...atom, unit: e.target.value },
              })
            }
          />
          <Button
            size="sm"
            variant="ghost"
            aria-label={`remove maintenance[${itemIdx}].year[${yr}]`}
            disabled={disabled}
            onClick={() => {
              setConflictYear(null)
              onChange(removeAnnualSeriesYear(schedule, yr))
            }}
          >
            ×
          </Button>
        </div>
      ))}
      <Button
        className="mp-econ-add-term"
        size="sm"
        variant="ghost"
        disabled={disabled}
        onClick={() => {
          setConflictYear(null)
          const existingYears = Object.keys(schedule).map((y) => Number(y)).filter(Number.isFinite)
          const nextYear = String(existingYears.length > 0 ? Math.max(...existingYears) + 1 : 1)
          onChange({
            ...schedule,
            [nextYear]: { value: '0', unit: defaultUnit },
          })
        }}
      >
        + {zh ? '添加运营年' : 'Add year'}
      </Button>
    </div>
  )
}

function makeDefaultTariff(
  currency: string,
  portUnit: string | null,
  defaultCategoryId: string,
  direction: 'purchase' | 'sale' = 'purchase',
): EnergyTariffSpec {
  return {
    direction,
    tax_category: defaultCategoryId,
    pricing: {
      kind: 'constant',
      value: { value: '0', unit: defaultEnergyUnit(currency, portUnit) },
    },
  }
}

function allocateUniqueEconId(prefix: string, existingIds: Iterable<string>): string {
  const taken = new Set<string>()
  for (const id of existingIds) {
    if (id) taken.add(id)
  }
  let n = 1
  while (taken.has(`${prefix}${n}`)) n += 1
  return `${prefix}${n}`
}

function makeDefaultConstruction(
  existingIds: string[],
  currency: string,
  defaultCategoryId: string,
  propertyNames: string[],
  propUnitMap?: ReadonlyMap<string, string>,
): ConstructionItemSpec {
  const base: ConstructionItemSpec = {
    id: allocateUniqueEconId('capex_', existingIds),
    tax_category: defaultCategoryId,
  }
  if (propertyNames.length > 0) {
    const firstProp = propertyNames[0]
    base.linear = [
      {
        property: firstProp,
        unit_cost: {
          value: '0',
          unit: deriveLinearUnitCostUnit(currency, propUnitMap?.get(firstProp)),
        },
      },
    ]
  } else {
    base.fixed = { value: '0', unit: currency }
  }
  return base
}

function maintenanceIdPrefix(kind: MaintenanceItemSpec['kind']): string {
  if (kind === 'annual_series') return 'maint_series_'
  if (kind === 'interface_flow') return 'maint_flow_'
  return 'maint_const_'
}

export function inferPriceSeriesMode(
  _sourceMode?: string | null,
  _pointCount?: number | null,
  _resolution?: string | null,
  _projectHorizonSteps?: number | null,
  _fallbackMode?: string | null,
): 'data_full' {
  return 'data_full'
}

function makeDefaultMaintenance(
  existingIds: string[],
  currency: string,
  defaultCategoryId: string,
): MaintenanceItemSpec {
  return {
    id: allocateUniqueEconId(maintenanceIdPrefix('annual_constant'), existingIds),
    kind: 'annual_constant',
    tax_category: defaultCategoryId,
    unit_cost: { value: '0', unit: deriveAnnualConstantUnitCostUnit(currency) },
  }
}

function maintenanceKindDisplayLabel(kind: MaintenanceItemSpec['kind'], zh: boolean): string {
  if (kind === 'annual_constant') return zh ? '年度固定维护' : 'Annual fixed O&M'
  if (kind === 'annual_series') return zh ? '指定年大修维护' : 'Scheduled overhaul'
  return zh ? '按流量变动维护' : 'Flow-based O&M'
}

export function DeviceEconomicsEditor({
  deviceId,
  deviceKind,
  currency,
  ports,
  propertyNames,
  propertyOptions,
  economics,
  taxCategories,
  defaultTaxCategories,
  taxCategoriesState = 'idle',
  taxCategoriesError = null,
  onRetryTaxCategories,
  priceSeriesOptions,
  priceSeriesState = 'ready',
  onRetryPriceSeries,
  onAddPriceSeries,
  projectHorizonSteps = null,
  referenceQuotes = [],
  onDirtyChange,
  disabled = false,
  onSave,
}: DeviceEconomicsEditorProps) {
  const { locale } = useI18n()
  const zh = locale === 'zh'
  const autoCreatedMaintIdsRef = useRef<Set<string>>(new Set())

  const propLabelMap = useMemo(() => {
    const map = new Map<string, string>()
    for (const opt of propertyOptions ?? []) {
      const base = opt.label && opt.label.trim() ? opt.label.trim() : opt.name
      map.set(opt.name, opt.unit ? `${base} (${opt.unit})` : base)
    }
    return map
  }, [propertyOptions])
  const propUnitMap = useMemo(() => {
    const map = new Map<string, string>()
    for (const opt of propertyOptions ?? []) {
      if (typeof opt.unit === 'string') {
        map.set(opt.name, opt.unit)
      }
    }
    return map
  }, [propertyOptions])
  const billingPropertyNames = useMemo(
    () => filterSizingPropertyNames(propertyNames, propertyOptions),
    [propertyNames, propertyOptions],
  )
  const formatPropOption = (name: string): string => propLabelMap.get(name) ?? name

  const initialIncomplete = useMemo(
    () => (economics && !isEmptyEconomics(economics) ? checkFormRepresentableEconomics(deviceKind, economics) : null),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [],
  )
  const [mode, setMode] = useState<'form' | 'yaml'>(() => (initialIncomplete ? 'yaml' : 'form'))
  const [draft, setDraft] = useState<DeviceEconomics>(() => (initialIncomplete ? {} : cloneEconomics(economics)))
  const [yamlText, setYamlText] = useState<string>(() =>
    economics && !isEmptyEconomics(economics) ? serializeYamlDoc(economics) : '',
  )
  const [dirty, setDirty] = useState(false)
  const [saving, setSaving] = useState(false)
  const [incompleteField, setIncompleteField] = useState<string | null>(() => initialIncomplete)
  const [error, setError] = useState<string | null>(null)
  const [savedMsg, setSavedMsg] = useState<string | null>(null)
  const [newPortName, setNewPortName] = useState<string>('')
  const [expandedCatRows, setExpandedCatRows] = useState<Set<string>>(() => new Set())

  const setCatRowExpanded = (rowKey: string, expanded: boolean) => {
    setExpandedCatRows((prev) => {
      const next = new Set(prev)
      if (expanded) next.add(rowKey)
      else next.delete(rowKey)
      return next
    })
  }

  const connectablePorts = useMemo(
    () => ports.filter(isTariffEligiblePort),
    [ports],
  )
  const connectedTariffPorts = useMemo(
    () => connectablePorts.filter((p) => p.connected !== false),
    [connectablePorts],
  )

  useEffect(() => {
    onDirtyChange?.(dirty)
  }, [dirty, onDirtyChange])

  useEffect(() => {
    setError(null)
    setSavedMsg(null)
    setNewPortName('')
    setExpandedCatRows(new Set())
    autoCreatedMaintIdsRef.current.clear()
  }, [deviceId, deviceKind])

  // 仅随设备切换或服务端已保存 economics 事实变化重新水合，严禁依赖界面语言(zh)，
  // 避免用户编辑未保存参数时点击 EN/中文切换丢弃未保存输入。
  useEffect(() => {
    const cloned = cloneEconomics(economics)
    const empty = isEmptyEconomics(cloned)
    const incomplete = empty ? null : checkFormRepresentableEconomics(deviceKind, cloned)
    setYamlText(empty ? '' : serializeYamlDoc(cloned))
    setDirty(false)
    setIncompleteField(incomplete)
    if (incomplete) {
      setDraft({})
      setMode('yaml')
    } else {
      setDraft(cloned)
    }
  }, [deviceId, deviceKind, economics])

  const updateDraft = (updater: (prev: DeviceEconomics) => DeviceEconomics) => {
    setDraft((prev) => {
      const next = updater(prev)
      setYamlText(isEmptyEconomics(next) ? '' : serializeYamlDoc(next))
      return next
    })
    setDirty(true)
    setError(null)
    setIncompleteField(null)
    setSavedMsg(null)
  }

  const switchMode = (nextMode: 'form' | 'yaml') => {
    if (nextMode === mode) return
    if (nextMode === 'yaml') {
      setYamlText(isEmptyEconomics(draft) ? '' : serializeYamlDoc(draft))
      setError(null)
      setMode('yaml')
      return
    }
    if (!yamlText.trim()) {
      setDraft({})
      setError(null)
      setIncompleteField(null)
      setMode('form')
      return
    }
    const parsed = parseYamlOrJsonObject(yamlText)
    if (parsed.errorKind || !parsed.value) {
      setIncompleteField(null)
      setError(
        zh
          ? `YAML/JSON 解析失败，请先修正语法${parsed.detail ? `：${parsed.detail}` : ''}`
          : `Invalid YAML/JSON syntax${parsed.detail ? `: ${parsed.detail}` : ''}`,
      )
      return
    }
    const incomplete = checkFormRepresentableEconomics(deviceKind, parsed.value)
    if (incomplete) {
      setError(null)
      setIncompleteField(incomplete)
      return
    }
    setDraft(parsed.value as DeviceEconomics)
    setError(null)
    setIncompleteField(null)
    setMode('form')
  }

  const handleSave = async () => {
    let payload: DeviceEconomics | null
    if (mode === 'yaml') {
      if (!yamlText.trim()) {
        payload = null
      } else {
        const parsed = parseYamlOrJsonObject(yamlText)
        if (parsed.errorKind || !parsed.value) {
          setError(
            zh
              ? `YAML/JSON 解析失败${parsed.detail ? `：${parsed.detail}` : ''}`
              : `Invalid YAML/JSON${parsed.detail ? `: ${parsed.detail}` : ''}`,
          )
          return
        }
        payload = isEmptyEconomics(parsed.value as DeviceEconomics)
          ? null
          : (parsed.value as DeviceEconomics)
      }
    } else {
      payload = isEmptyEconomics(draft) ? null : draft
    }

    setSaving(true)
    setError(null)
    setSavedMsg(null)
    try {
      await onSave(payload)
      autoCreatedMaintIdsRef.current.clear()
      setDirty(false)
      setSavedMsg(zh ? '经济参数已保存' : 'Economics saved')
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    } finally {
      setSaving(false)
    }
  }

  const handleClear = async () => {
    setSaving(true)
    setError(null)
    setSavedMsg(null)
    try {
      await onSave(null)
      setDraft({})
      setYamlText('')
      setDirty(false)
      setSavedMsg(zh ? '已清空经济参数' : 'Economics cleared')
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    } finally {
      setSaving(false)
    }
  }

  // ---- Helper: Default summary + [Change] or filtered category select ----
  const renderCategoryField = (
    rowKey: string,
    id: string,
    value: string,
    resolved: ResolvedTaxCategory,
    onChange: (next: string) => void,
    ariaLabel: string,
    emptyLabel?: string,
  ) => {
    const pool = resolved.candidates
    const categoriesLoaded =
      taxCategoriesState === 'ready' || (taxCategoriesState === 'idle' && taxCategories.length > 0)
    const currentCat = value ? pool.find((c) => c.id === value) : undefined
    const rawCat = value ? taxCategories.find((c) => c.id === value) : undefined
    const catLabel = (c: TaxCategoryOption) => localizeTaxCategoryDisplayName(c.id, c.displayName, locale, c.profileId)
    const isInvalid = Boolean(categoriesLoaded && value && !currentCat)
    const hasValidCategory = Boolean(value && currentCat)
    const isExpanded =
      expandedCatRows.has(rowKey) || !hasValidCategory || isInvalid || (categoriesLoaded && pool.length === 0)
    const recommendedCat = resolved.categoryId
      ? pool.find((c) => c.id === resolved.categoryId)
      : undefined

    if (!isExpanded && currentCat) {
      const summary = formatTaxCategorySummary(currentCat, zh)
      return (
        <div
          className="mp-econ-tax"
          data-testid={`${id}-summary`}
        >
          <span className="mp-econ-tax__text">
            {zh ? `税制：${catLabel(currentCat)}` : `Tax: ${catLabel(currentCat)}`}
            {summary ? `（${summary}）` : ''}
          </span>
          <Button
            size="sm"
            variant="ghost"
            data-testid={`${id}-change`}
            disabled={disabled || saving}
            onClick={() => setCatRowExpanded(rowKey, true)}
          >
            {zh ? '更改' : 'Change'}
          </Button>
        </div>
      )
    }

    return (
      <div className="ies-stack" style={{ gap: '4px' }}>
        <div className={hasValidCategory ? 'mp-econ-select-row' : undefined}>
          <Select
            id={id}
            aria-label={ariaLabel}
            value={value}
            disabled={disabled || saving}
            onChange={(e) => {
              onChange(e.target.value)
              if (e.target.value && e.target.value === resolved.categoryId && resolved.source !== 'manual') {
                setCatRowExpanded(rowKey, false)
              }
            }}
          >
            <option value="">{emptyLabel ?? (zh ? '选择财税科目' : 'Select tax category')}</option>
            {value && !currentCat ? (
              <option value={value}>
                {rawCat ? catLabel(rawCat) : value}
                {isInvalid ? (zh ? '（当前不适用/未找到）' : ' (invalid / missing)') : ''}
              </option>
            ) : null}
            {pool.map((c) => (
              <option key={c.id} value={c.id}>
                {catLabel(c)}
              </option>
            ))}
          </Select>
          {hasValidCategory ? (
            <Button
              size="sm"
              variant="ghost"
              disabled={disabled || saving}
              onClick={() => setCatRowExpanded(rowKey, false)}
            >
              {zh ? '收起' : 'Hide'}
            </Button>
          ) : null}
        </div>
        {isInvalid ? (
          <Alert variant="warning">
            <div className="ies-flex" style={{ justifyContent: 'space-between', alignItems: 'center', gap: '6px', flexWrap: 'wrap' }}>
              <span>
                {zh
                  ? `当前科目「${rawCat ? catLabel(rawCat) : value}」在当前预设下缺失或不适用，请重新确认。`
                  : `Category "${rawCat ? catLabel(rawCat) : value}" is missing or invalid under the active profile.`}
              </span>
              {recommendedCat ? (
                <Button
                  size="sm"
                  variant="secondary"
                  disabled={disabled || saving}
                  onClick={() => {
                    onChange(recommendedCat.id)
                    setCatRowExpanded(rowKey, false)
                  }}
                >
                  {zh ? `改用推荐：${catLabel(recommendedCat)}` : `Use: ${catLabel(recommendedCat)}`}
                </Button>
              ) : null}
            </div>
          </Alert>
        ) : !value && pool.length > 1 ? (
          <p className="mp-sidebar__hint" style={{ margin: 0 }}>
            {zh
              ? '当前预设存在多个适用科目，请显式选择。'
              : 'Multiple matching categories exist in the active profile; please choose one.'}
          </p>
        ) : null}
      </div>
    )
  }

  // ---- EXISTING: energy_tariffs ----
  const tariffs = draft.energy_tariffs ?? {}
  const configuredPorts = Object.keys(tariffs)
  const availablePorts = connectedTariffPorts.filter((p) => !configuredPorts.includes(p.name))
  const effectiveNewPort =
    newPortName && availablePorts.some((p) => p.name === newPortName)
      ? newPortName
      : (availablePorts[0]?.name ?? '')

  const setPortTariff = (portName: string, next: EnergyTariffSpec | null) => {
    updateDraft((prev) => {
      const map = { ...(prev.energy_tariffs ?? {}) }
      if (next === null) delete map[portName]
      else map[portName] = next
      const copy = { ...prev }
      if (Object.keys(map).length === 0) delete copy.energy_tariffs
      else copy.energy_tariffs = map
      return copy
    })
  }

  const changePricingKind = (portName: string, tariff: EnergyTariffSpec, kind: EnergyTariffPricing['kind']) => {
    const portInfo = connectablePorts.find((p) => p.name === portName)
    const fallbackUnit = defaultEnergyUnit(currency, portInfo?.unit ?? null)
    const firstPrice = priceSeriesOptions[0]
    const defaultMeta: PriceSeriesMeta = firstPrice
      ? { resolution: firstPrice.resolution, point_count: firstPrice.point_count, unit: firstPrice.unit }
      : { resolution: '1h', point_count: 24, unit: fallbackUnit }

    let nextPricing: EnergyTariffPricing
    if (kind === 'constant') {
      nextPricing = { kind: 'constant', value: { value: '0', unit: fallbackUnit } }
    } else if (kind === 'time_series') {
      nextPricing = {
        kind: 'time_series',
        mode: inferPriceSeriesMode(
          firstPrice?.source_mode,
          firstPrice?.point_count,
          firstPrice?.resolution,
          projectHorizonSteps,
          tariff.pricing.kind === 'time_series' ? tariff.pricing.mode : null,
        ),
        dataset_version_id: firstPrice?.datasetVersionId ?? null,
        ...(firstPrice?.column ? { column: firstPrice.column } : {}),
        series_meta: defaultMeta,
      }
    } else {
      const volUnit = defaultEnergyVolumeUnit(portInfo?.unit ?? null)
      nextPricing = {
        kind: 'monthly_tiered',
        tiers: [
          { up_to: { value: '1000', unit: volUnit }, price: { value: '0.5', unit: fallbackUnit } },
          { up_to: null, price: { value: '0.8', unit: fallbackUnit } },
        ],
      }
    }
    setPortTariff(portName, { ...tariff, pricing: nextPricing })
  }

  // ---- NEW: construction[] & maintenance[] ----
  const constructionItems = Array.isArray(draft.construction) ? draft.construction : []
  const maintenanceItems = Array.isArray(draft.maintenance) ? draft.maintenance : []

  const setConstructionItems = (items: ConstructionItemSpec[]) => {
    updateDraft((prev) => {
      const copy = { ...prev }
      if (items.length === 0) delete copy.construction
      else copy.construction = items
      return copy
    })
  }

  const setMaintenanceItems = (items: MaintenanceItemSpec[]) => {
    updateDraft((prev) => {
      const copy = { ...prev }
      if (items.length === 0) delete copy.maintenance
      else copy.maintenance = items
      return copy
    })
  }

  return (
    <div
      className="mp-economics"
      data-testid="mp-device-economics"
    >
      {referenceQuotes.length > 0 ? (
        <details
          className="mp-econ-ref-quotes"
          data-testid="mp-reference-quotes-card"
        >
          <summary style={{ cursor: 'pointer', fontWeight: 600 }}>
            {zh ? '其他地区参考报价（只读）' : 'Other-region reference quotes (read-only)'}
          </summary>
          <div className="ies-stack" style={{ gap: '8px', marginTop: '8px' }}>
            {referenceQuotes.map((rq, idx) => (
              <div key={`${rq.regionCode ?? 'unknown'}-${idx}`} className="ies-stack" style={{ gap: '4px' }}>
                <div className="ies-flex" style={{ gap: '6px', flexWrap: 'wrap', alignItems: 'center' }}>
                  <Badge
                    variant="neutral"
                    label={rq.regionCode ? formatRegionBadge(rq.regionCode) : (zh ? '未标注地区' : 'Unspecified region')}
                  />
                  {rq.currency ? <span className="ies-mono">{rq.currency}</span> : null}
                  {rq.priceBasis ? (
                    <span className="ies-text-secondary">
                      {rq.priceBasis === 'tax_inclusive'
                        ? (zh ? '含税价' : 'Tax-incl.')
                        : (zh ? '不含税价' : 'Tax-excl.')}
                    </span>
                  ) : null}
                </div>
                <table className="ies-metric-table" style={{ fontSize: 'var(--ies-fs-xs)' }}>
                  <tbody>
                    {rq.rows.map((row, rIdx) => (
                      <tr key={rIdx}>
                        <td className="ies-mono">{row.label}</td>
                        <td className="ies-mono" style={{ textAlign: 'right' }}>
                          {row.value} {row.unit}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ))}
          </div>
        </details>
      ) : null}
      <div className="mp-econ-toolbar">
        <span className="mp-sidebar__section" style={{ margin: 0 }}>
          {deviceKind === 'existing'
            ? (zh ? '端口能源计价' : 'Port energy tariffs')
            : (zh ? '建设费与维护费' : 'Construction & maintenance')}
        </span>
        <div className="ies-flex" style={{ gap: '4px' }}>
          <Button
            size="sm"
            variant={mode === 'form' ? 'primary' : 'secondary'}
            data-testid="mp-econ-mode-form"
            onClick={() => switchMode('form')}
          >
            {zh ? '表单' : 'Form'}
          </Button>
          <Button
            size="sm"
            variant={mode === 'yaml' ? 'primary' : 'secondary'}
            data-testid="mp-econ-mode-yaml"
            onClick={() => switchMode('yaml')}
          >
            YAML
          </Button>
        </div>
      </div>

      {taxCategoriesState === 'error' ? (
        <Alert variant="error">
          <div className="ies-flex" style={{ justifyContent: 'space-between', alignItems: 'center', gap: '8px', flexWrap: 'wrap' }}>
            <span>
              {zh
                ? `财税科目读取失败${taxCategoriesError ? `：${taxCategoriesError}` : ''}`
                : `Failed to load tax categories${taxCategoriesError ? `: ${taxCategoriesError}` : ''}`}
            </span>
            {onRetryTaxCategories ? (
              <Button id="mp-econ-retry-cats" size="sm" variant="secondary" onClick={onRetryTaxCategories}>
                {zh ? '重试' : 'Retry'}
              </Button>
            ) : null}
          </div>
        </Alert>
      ) : null}

      {incompleteField ? (
        <Alert variant="error" closable onClose={() => setIncompleteField(null)}>
          {zh
            ? `当前 YAML 结构未完整（缺少或无效字段：${incompleteField}），已保留 YAML 视图，请补全后再切换表单。`
            : `Economics YAML is incomplete (${incompleteField}); staying in YAML view until completed.`}
        </Alert>
      ) : null}
      {error ? (
        <Alert variant="error" closable onClose={() => setError(null)}>
          {error}
        </Alert>
      ) : null}
      {savedMsg ? (
        <Alert variant="success" closable onClose={() => setSavedMsg(null)}>
          {savedMsg}
        </Alert>
      ) : null}

      {mode === 'yaml' ? (
        <div className="ies-form-field">
          <Textarea
            id="mp-econ-yaml"
            className="ies-code-textarea"
            rows={10}
            disabled={disabled || saving}
            value={yamlText}
            onChange={(e) => {
              setYamlText(e.target.value)
              setDirty(true)
              setError(null)
              setIncompleteField(null)
              setSavedMsg(null)
            }}
            placeholder={
              deviceKind === 'existing'
                ? 'energy_tariffs:\n  import_e:\n    direction: purchase\n    tax_category: op_elec\n    pricing:\n      kind: constant\n      value: { value: "0.65", unit: CNY/kWh }'
                : 'construction:\n  - id: equip\n    tax_category: cap_equip\n    linear:\n      - property: rated_power\n        unit_cost: { value: "3500", unit: CNY/kW }\nmaintenance: []'
            }
          />
        </div>
      ) : deviceKind === 'existing' ? (
        /* ==================== EXISTING: energy_tariffs ==================== */
        <div className="ies-stack" style={{ gap: 'var(--ies-space-2)' }}>
          {configuredPorts.length === 0 ? (
            <p className="mp-sidebar__hint">
              {connectedTariffPorts.length === 0
                ? (zh
                    ? '当前设备暂无已连接的单向端口，请先在画布连线后再配置能源计价。'
                    : 'No connected unidirectional ports on canvas yet. Connect a port before adding tariffs.')
                : (zh ? '尚未配置端口计价。' : 'No port tariffs configured yet.')}
            </p>
          ) : null}

          {configuredPorts.map((portName) => {
            const tariff = tariffs[portName]
            const portInfo = connectablePorts.find((p) => p.name === portName)
            const expectedDir = portInfo ? defaultTariffDirectionForPort(portInfo.direction) : null
            const isCustomDir = expectedDir !== null && tariff.direction !== expectedDir
            const isDisconnected = portInfo !== undefined && portInfo.connected === false
            const pricing = tariff.pricing
            const nonConvex =
              pricing.kind === 'monthly_tiered'
              && isTieredPricingNonConvex(tariff.direction, pricing.tiers)
            return (
              <div
                key={portName}
                className="mp-econ-card"
                data-testid={`mp-tariff-${portName}`}
              >
                <div className="mp-econ-card__head">
                  <strong className="mp-econ-card__title ies-mono">{portName}</strong>
                  <span
                    data-testid={`mp-tariff-dir-${portName}`}
                    className={`mp-tariff-badge mp-tariff-badge--${tariff.direction}`}
                  >
                    {tariff.direction === 'purchase'
                      ? (zh ? '购入' : 'Purchase')
                      : (zh ? '外售' : 'Sale')}
                    {isCustomDir ? (zh ? ' · YAML 自定义' : ' · YAML custom') : ''}
                  </span>
                  <Button
                    className="mp-econ-card__remove"
                    size="sm"
                    variant="ghost"
                    disabled={disabled || saving}
                    onClick={() => setPortTariff(portName, null)}
                  >
                    {zh ? '移除' : 'Remove'}
                  </Button>
                </div>

                {isDisconnected ? (
                  <Alert variant="warning">
                    {zh
                      ? '该端口当前未在画布连线，不产生能量流；建议移除或先完成连线。'
                      : 'This port is not connected on the canvas and carries zero flow; remove or connect it.'}
                  </Alert>
                ) : null}

                <div className="ies-stack" style={{ gap: '6px' }}>
                  <label className="ies-form-label" htmlFor={`mp-tariff-cat-${portName}`}>
                    {zh ? '财税科目' : 'Tax category'}
                  </label>
                  {renderCategoryField(
                    `tariff:${portName}`,
                    `mp-tariff-cat-${portName}`,
                    tariff.tax_category,
                    resolveDefaultTaxCategory(taxCategories, defaultTaxCategories, {
                      role: 'energy',
                      direction: tariff.direction,
                      carrier: portInfo?.carrier ?? '',
                    }),
                    (cat) => setPortTariff(portName, { ...tariff, tax_category: cat }),
                    `${portName} tax category`,
                  )}

                  <label className="ies-form-label" htmlFor={`mp-tariff-kind-${portName}`}>
                    {zh ? '计价方式' : 'Pricing kind'}
                  </label>
                  <Select
                    id={`mp-tariff-kind-${portName}`}
                    value={pricing.kind}
                    disabled={disabled || saving}
                    onChange={(e) =>
                      changePricingKind(portName, tariff, e.target.value as EnergyTariffPricing['kind'])
                    }
                  >
                    <option value="constant">{zh ? '固定单价' : 'Constant unit price'}</option>
                    <option value="time_series">{zh ? '分时价格序列（全运营期 CSV）' : 'Time-series CSV (full horizon)'}</option>
                    <option value="monthly_tiered">{zh ? '月度阶梯计价（按月累计用能分档）' : 'Monthly tiered (by monthly volume)'}</option>
                  </Select>
                  <p className="mp-sidebar__hint" style={{ margin: 0 }}>
                    {pricing.kind === 'time_series'
                      ? (zh
                          ? '绑定一条全运营期价格 CSV 序列（可由数据生成器按项目基线生成，如分时或分月典型日展开）。'
                          : 'Bind a full-horizon price CSV series (e.g., generated for the project horizon via TOU or monthly TOU expansion).')
                      : pricing.kind === 'monthly_tiered'
                        ? (zh
                            ? '按自然月累计购/售用能量分段计价，末档无上限。'
                            : 'Tiered pricing by monthly cumulative volume; last tier is open-ended.')
                        : (zh
                            ? '全运营期采用同一固定单价。'
                            : 'Single constant unit price for the full horizon.')}
                  </p>

                  {pricing.kind === 'constant' ? (
                    <div className="mp-econ-amount-row">
                      <Input
                        id={`mp-tariff-const-val-${portName}`}
                        aria-label={`${portName} constant price`}
                        value={pricing.value.value}
                        disabled={disabled || saving}
                        placeholder="0.65"
                        onChange={(e) =>
                          setPortTariff(portName, {
                            ...tariff,
                            pricing: { kind: 'constant', value: { ...pricing.value, value: e.target.value } },
                          })
                        }
                      />
                      <Input
                        id={`mp-tariff-const-unit-${portName}`}
                        className="mp-econ-unit-input"
                        aria-label={`${portName} constant unit`}
                        value={pricing.value.unit}
                        disabled={disabled || saving}
                        onChange={(e) =>
                          setPortTariff(portName, {
                            ...tariff,
                            pricing: { kind: 'constant', value: { ...pricing.value, unit: e.target.value } },
                          })
                        }
                      />
                    </div>
                  ) : null}

                  {pricing.kind === 'time_series' ? (() => {
                    const boundVid =
                      typeof pricing.dataset_version_id === 'number' && Number.isInteger(pricing.dataset_version_id) && pricing.dataset_version_id >= 1
                        ? pricing.dataset_version_id
                        : null
                    const selectedOpt = findPriceOption(priceSeriesOptions, boundVid, pricing.column)
                    const currentValue = selectedOpt
                      ? priceOptionKey(selectedOpt)
                      : boundVid !== null
                        ? priceOptionKey({ datasetVersionId: boundVid, column: pricing.column })
                        : ''
                    return (
                      <div className="ies-stack" style={{ gap: '6px' }}>
                        {priceSeriesState === 'loading' ? (
                          <p className="mp-sidebar__hint">
                            {zh ? '正在加载项目价格序列…' : 'Loading project price series…'}
                          </p>
                        ) : null}
                        {priceSeriesState === 'error' ? (
                          <div className="mp-sidebar__hint" role="alert">
                            <span>{zh ? '价格序列列表加载失败。' : 'Failed to load price series.'} </span>
                            {onRetryPriceSeries ? (
                              <Button size="sm" variant="ghost" onClick={onRetryPriceSeries}>
                                {zh ? '重试' : 'Retry'}
                              </Button>
                            ) : null}
                          </div>
                        ) : null}
                        <div
                          style={
                            onAddPriceSeries
                              ? {
                                  display: 'grid',
                                  gridTemplateColumns: 'minmax(0, 1fr) auto',
                                  gap: '6px',
                                  alignItems: 'center',
                                }
                              : undefined
                          }
                        >
                          <Select
                            id={`mp-tariff-ts-pick-${portName}`}
                            aria-label={`${portName} price dataset`}
                            value={currentValue}
                            disabled={disabled || saving || (priceSeriesOptions.length === 0 && boundVid === null)}
                            onChange={(e) => {
                              const val = e.target.value
                              if (!val) {
                                const nextP: EnergyTariffPricing = {
                                  kind: 'time_series',
                                  mode: 'data_full',
                                  dataset_version_id: null,
                                  ...(pricing.series_meta ? { series_meta: pricing.series_meta } : {}),
                                }
                                setPortTariff(portName, { ...tariff, pricing: nextP })
                                return
                              }
                              const opt = priceSeriesOptions.find((o) => priceOptionKey(o) === val)
                              if (!opt) return
                              const derivedMode = inferPriceSeriesMode(
                                opt.source_mode,
                                opt.point_count,
                                opt.resolution,
                                projectHorizonSteps,
                                boundVid === opt.datasetVersionId ? pricing.mode : null,
                              )
                              setPortTariff(portName, {
                                ...tariff,
                                pricing: {
                                  kind: 'time_series',
                                  mode: derivedMode,
                                  dataset_version_id: opt.datasetVersionId,
                                  ...(opt.column ? { column: opt.column } : {}),
                                  series_meta: {
                                    resolution: opt.resolution,
                                    point_count: opt.point_count,
                                    unit: opt.unit,
                                  },
                                },
                              })
                            }}
                          >
                            <option value="">
                              {priceSeriesOptions.length === 0
                                ? (zh ? '暂无价格序列（请先在「数据管理」上传）' : 'No price series yet (upload in Data)')
                                : (zh ? '请选择已上传价格序列…' : 'Select uploaded price series…')}
                            </option>
                            {boundVid !== null && !selectedOpt ? (
                              <option value={currentValue}>
                                {zh
                                  ? `已绑定数据集版本 #${boundVid}${pricing.column ? ` (${pricing.column})` : ''}`
                                  : `Bound dataset version #${boundVid}${pricing.column ? ` (${pricing.column})` : ''}`}
                              </option>
                            ) : null}
                            {priceSeriesOptions.map((o) => {
                              const k = priceOptionKey(o)
                              return <option key={k} value={k}>{o.label}</option>
                            })}
                          </Select>
                          {onAddPriceSeries ? (
                            <Button
                              size="sm"
                              variant="secondary"
                              data-testid={`mp-tariff-ts-add-${portName}`}
                              aria-label={zh ? '添加数据序列' : 'Add data series'}
                              title={zh ? '添加数据序列' : 'Add data series'}
                              disabled={disabled || saving}
                              onClick={onAddPriceSeries}
                            >
                              +
                            </Button>
                          ) : null}
                        </div>
                        {boundVid !== null ? (
                          <div className="ies-flex" style={{ gap: '6px', flexWrap: 'wrap' }}>
                            <Badge
                              variant="neutral"
                              size="sm"
                              label={zh ? '全周期' : 'Full horizon'}
                            />
                            {selectedOpt?.isSeed ? (
                              <Badge variant="warning" size="sm" label={zh ? '原型示例' : 'Seed'} />
                            ) : null}
                          </div>
                        ) : null}
                        {boundVid === null ? (
                          <p className="mp-sidebar__hint">
                            {zh
                              ? '当前价格引用待绑定（例如跨分辨率克隆或迁移后已清空原绑定），请从上方列表重选匹配的价格序列。'
                              : 'Price series binding is currently unbound (e.g., cleared after cross-resolution clone or migration); select a matching series above.'}
                          </p>
                        ) : null}
                        {priceSeriesState === 'ready' && priceSeriesOptions.length === 0 ? (
                          <p className="mp-sidebar__hint">
                            {zh
                              ? '请先在「数据管理」上传含价格列的 ies.device-data CSV 或通过数据生成器生成全运营期价格序列，即可在此下拉选择。'
                              : 'Upload an ies.device-data CSV with price column(s) or generate a full-horizon price series in Data to pick here.'}
                          </p>
                        ) : null}
                      </div>
                    )
                  })() : null}

                  {pricing.kind === 'monthly_tiered' ? (
                    <div className="ies-stack" style={{ gap: '6px' }}>
                      <Alert variant={nonConvex ? 'warning' : 'info'}>
                        {nonConvex
                          ? (zh
                              ? '检测到非凸阶梯单价（购入递减或售出递增）：将引入二进制分段变量并显著减慢 MILP 求解速度，长周期模型建议使用专用高性能求解器。'
                              : 'Non-convex tiered prices detected (decreasing purchase / increasing sale): requires binary variables and significantly slows MILP solving; consider a dedicated solver for long horizons.')
                          : (zh
                              ? '按自然月累计用量分档计价。注意：若配置递减购入单价（非凸），将引入二进制变量并显著减慢 MILP 求解速度，需使用专用求解器。'
                              : 'Billed by natural-month cumulative volume. Note: non-convex decreasing purchase prices introduce binary variables and significantly slow MILP solving, requiring a dedicated solver.')}
                      </Alert>
                      {pricing.tiers.map((tier, idx) => {
                        const isLast = idx === pricing.tiers.length - 1
                        return (
                          <div key={idx} className="ies-stack" style={{ gap: '4px', paddingLeft: '6px', borderLeft: '2px solid var(--ies-border)' }}>
                            <div className="mp-param__head">
                              <span className="ies-mono">#{idx + 1}</span>
                              {pricing.tiers.length > 1 ? (
                                <Button
                                  size="sm"
                                  variant="ghost"
                                  disabled={disabled || saving}
                                  onClick={() => {
                                    const nextTiers = pricing.tiers.filter((_, i) => i !== idx)
                                    if (nextTiers.length > 0) {
                                      nextTiers[nextTiers.length - 1] = {
                                        ...nextTiers[nextTiers.length - 1],
                                        up_to: null,
                                      }
                                    }
                                    setPortTariff(portName, {
                                      ...tariff,
                                      pricing: { kind: 'monthly_tiered', tiers: nextTiers },
                                    })
                                  }}
                                >
                                  ×
                                </Button>
                              ) : null}
                            </div>
                            <div className="ies-flex" style={{ gap: '4px' }}>
                              <Input
                                aria-label={`${portName} tier ${idx + 1} up_to`}
                                value={isLast && tier.up_to === null ? '' : (tier.up_to?.value ?? '')}
                                disabled={disabled || saving || isLast}
                                placeholder={isLast ? (zh ? '末档无上限' : 'Open-ended') : '1000'}
                                onChange={(e) => {
                                  const fallbackVolUnit = defaultEnergyVolumeUnit(portInfo?.unit ?? null)
                                  const nextTiers = pricing.tiers.map((tRow, i) =>
                                    i === idx
                                      ? {
                                          ...tRow,
                                          up_to: {
                                            value: e.target.value,
                                            unit: tRow.up_to?.unit ?? fallbackVolUnit,
                                          },
                                        }
                                      : tRow,
                                  )
                                  setPortTariff(portName, {
                                    ...tariff,
                                    pricing: { kind: 'monthly_tiered', tiers: nextTiers },
                                  })
                                }}
                              />
                              {!isLast ? (
                                <Input
                                  aria-label={`${portName} tier ${idx + 1} threshold unit`}
                                  value={tier.up_to?.unit ?? defaultEnergyVolumeUnit(portInfo?.unit ?? null)}
                                  disabled={disabled || saving}
                                  style={{ maxWidth: '82px' }}
                                  placeholder={defaultEnergyVolumeUnit(portInfo?.unit ?? null)}
                                  onChange={(e) => {
                                    const nextTiers = pricing.tiers.map((tRow, i) =>
                                      i === idx
                                        ? {
                                            ...tRow,
                                            up_to: { value: tRow.up_to?.value ?? '0', unit: e.target.value },
                                          }
                                        : tRow,
                                    )
                                    setPortTariff(portName, {
                                      ...tariff,
                                      pricing: { kind: 'monthly_tiered', tiers: nextTiers },
                                    })
                                  }}
                                />
                              ) : null}
                            </div>
                            <div className="ies-flex" style={{ gap: '4px' }}>
                              <Input
                                aria-label={`${portName} tier ${idx + 1} price`}
                                value={tier.price.value}
                                disabled={disabled || saving}
                                placeholder="0.5"
                                onChange={(e) => {
                                  const nextTiers = pricing.tiers.map((tRow, i) =>
                                    i === idx
                                      ? { ...tRow, price: { ...tRow.price, value: e.target.value } }
                                      : tRow,
                                  )
                                  setPortTariff(portName, {
                                    ...tariff,
                                    pricing: { kind: 'monthly_tiered', tiers: nextTiers },
                                  })
                                }}
                              />
                              <Input
                                aria-label={`${portName} tier ${idx + 1} unit`}
                                value={tier.price.unit}
                                disabled={disabled || saving}
                                style={{ maxWidth: '104px' }}
                                placeholder={defaultEnergyUnit(currency, portInfo?.unit ?? null)}
                                onChange={(e) => {
                                  const nextTiers = pricing.tiers.map((tRow, i) =>
                                    i === idx
                                      ? { ...tRow, price: { ...tRow.price, unit: e.target.value } }
                                      : tRow,
                                  )
                                  setPortTariff(portName, {
                                    ...tariff,
                                    pricing: { kind: 'monthly_tiered', tiers: nextTiers },
                                  })
                                }}
                              />
                            </div>
                          </div>
                        )
                      })}
                      <Button
                        size="sm"
                        variant="secondary"
                        disabled={disabled || saving}
                        onClick={() => {
                          const prevLast = pricing.tiers[pricing.tiers.length - 1]
                          const priceUnit = prevLast?.price.unit ?? defaultEnergyUnit(currency, portInfo?.unit ?? null)
                          const existingVolUnit =
                            pricing.tiers.find((tRow) => tRow.up_to?.unit)?.up_to?.unit
                            ?? defaultEnergyVolumeUnit(portInfo?.unit ?? null)
                          const updated = pricing.tiers.map((tRow, i) =>
                            i === pricing.tiers.length - 1 && tRow.up_to === null
                              ? { ...tRow, up_to: { value: '5000', unit: existingVolUnit } }
                              : tRow,
                          )
                          updated.push({ up_to: null, price: { value: '1.0', unit: priceUnit } })
                          setPortTariff(portName, {
                            ...tariff,
                            pricing: { kind: 'monthly_tiered', tiers: updated },
                          })
                        }}
                      >
                        + {zh ? '新增档位' : 'Add tier'}
                      </Button>
                    </div>
                  ) : null}

                  {/* Optional max_capacity_charge */}
                  <div style={{ marginTop: '4px', paddingTop: '6px', borderTop: '1px dashed var(--ies-border)' }}>
                    <label className="ies-flex" style={{ gap: '6px', alignItems: 'center', fontSize: 'var(--ies-fs-xs)' }}>
                      <input
                        id={`mp-tariff-mcc-toggle-${portName}`}
                        type="checkbox"
                        checked={Boolean(tariff.max_capacity_charge)}
                        disabled={disabled || saving}
                        onChange={(e) => {
                          if (e.target.checked) {
                            setPortTariff(portName, {
                              ...tariff,
                              max_capacity_charge: {
                                rate: { value: '30', unit: defaultPowerRateUnit(currency, portInfo?.unit ?? null) },
                              },
                            })
                          } else {
                            const next = { ...tariff }
                            delete next.max_capacity_charge
                            setPortTariff(portName, next)
                          }
                        }}
                      />
                      <span>{zh ? '按月最大容量收费 (max_capacity_charge)' : 'Monthly max capacity charge'}</span>
                    </label>
                    {tariff.max_capacity_charge ? (
                      <div className="ies-stack" style={{ gap: '6px', marginTop: '6px' }}>
                        <div className="mp-econ-amount-row">
                          <Input
                            id={`mp-tariff-mcc-rate-${portName}`}
                            aria-label={`${portName} max capacity rate`}
                            value={tariff.max_capacity_charge.rate.value}
                            disabled={disabled || saving}
                            onChange={(e) =>
                              setPortTariff(portName, {
                                ...tariff,
                                max_capacity_charge: {
                                  ...tariff.max_capacity_charge!,
                                  rate: { ...tariff.max_capacity_charge!.rate, value: e.target.value },
                                },
                              })
                            }
                          />
                          <Input
                            id={`mp-tariff-mcc-unit-${portName}`}
                            className="mp-econ-unit-input"
                            aria-label={`${portName} max capacity unit`}
                            value={tariff.max_capacity_charge.rate.unit}
                            disabled={disabled || saving}
                            onChange={(e) =>
                              setPortTariff(portName, {
                                ...tariff,
                                max_capacity_charge: {
                                  ...tariff.max_capacity_charge!,
                                  rate: { ...tariff.max_capacity_charge!.rate, unit: e.target.value },
                                },
                              })
                            }
                          />
                        </div>
                        {tariff.max_capacity_charge.tax_category
                        && tariff.max_capacity_charge.tax_category !== tariff.tax_category ? (
                          <p className="mp-sidebar__hint" data-testid={`mp-tariff-mcc-cat-readonly-${portName}`}>
                            {zh
                              ? `YAML 已指定独立财税科目：${tariff.max_capacity_charge.tax_category}（表单只读保留，如需更改请切至 YAML 视图）`
                              : `YAML overrides tax category: ${tariff.max_capacity_charge.tax_category} (preserved read-only; edit in YAML view)`}
                          </p>
                        ) : (
                          <p className="mp-sidebar__hint">
                            {zh
                              ? '默认自动继承上方端口财税科目。'
                              : 'Automatically inherits the port tax category above.'}
                          </p>
                        )}
                      </div>
                    ) : null}
                  </div>
                </div>
              </div>
            )
          })}

          {availablePorts.length > 0 ? (
            <div className="ies-flex" style={{ gap: '6px' }}>
              <Select
                id="mp-tariff-add-port"
                aria-label={zh ? '选择端口' : 'Choose port'}
                value={effectiveNewPort}
                disabled={disabled || saving}
                onChange={(e) => setNewPortName(e.target.value)}
              >
                {availablePorts.map((p) => (
                  <option key={p.name} value={p.name}>
                    {p.name} · {p.direction === 'out' ? (zh ? '购入' : 'Purchase') : (zh ? '外售' : 'Sale')} ({p.carrier})
                  </option>
                ))}
              </Select>
              <Button
                id="mp-tariff-add-btn"
                size="sm"
                variant="secondary"
                disabled={disabled || saving || !effectiveNewPort}
                onClick={() => {
                  const info = availablePorts.find((p) => p.name === effectiveNewPort)
                  const inferredDir = defaultTariffDirectionForPort(info?.direction ?? '') ?? 'purchase'
                  const resolved = resolveDefaultTaxCategory(taxCategories, defaultTaxCategories, {
                    role: 'energy',
                    direction: inferredDir,
                    carrier: info?.carrier ?? '',
                  })
                  setPortTariff(
                    effectiveNewPort,
                    makeDefaultTariff(currency, info?.unit ?? null, resolved.categoryId, inferredDir),
                  )
                  setNewPortName('')
                }}
              >
                + {zh ? '添加计价端口' : 'Add tariff'}
              </Button>
            </div>
          ) : null}
        </div>
      ) : (
        /* ==================== NEW: construction[] + maintenance[] ==================== */
        <div className="mp-econ-sections">
          {/* Construction[] */}
          <div className="mp-econ-section">
            <div className="mp-econ-section__head">
              <strong className="mp-econ-section__title">{zh ? '建设费' : 'Construction'}</strong>
              <Button
                id="mp-cons-add-btn"
                size="sm"
                variant="secondary"
                disabled={disabled || saving}
                onClick={() => {
                  const resolved = resolveDefaultTaxCategory(taxCategories, defaultTaxCategories, {
                    role: 'construction',
                  })
                  setConstructionItems([
                    ...constructionItems,
                    makeDefaultConstruction(
                      constructionItems.map((it) => it.id),
                      currency,
                      resolved.categoryId,
                      billingPropertyNames,
                      propUnitMap,
                    ),
                  ])
                }}
              >
                + {zh ? '新增科目' : 'Add item'}
              </Button>
            </div>
            {constructionItems.length === 0 ? (
              <div className="mp-econ-empty">
                {zh ? '暂未配置建设费' : 'No construction items configured'}
              </div>
            ) : null}
            {constructionItems.map((item, idx) => (
              <div
                key={item.id || idx}
                className="mp-econ-card"
                data-testid={`mp-cons-item-${idx}`}
              >
                <div className="mp-econ-card__head">
                  <strong className="mp-econ-card__title">{zh ? `建设费 #${idx + 1}` : `Construction #${idx + 1}`}</strong>
                  <Button
                    className="mp-econ-card__remove"
                    size="sm"
                    variant="ghost"
                    disabled={disabled || saving}
                    onClick={() => setConstructionItems(constructionItems.filter((_, i) => i !== idx))}
                  >
                    {zh ? '删除' : 'Remove'}
                  </Button>
                </div>
                {renderCategoryField(
                  `cons:${item.id || idx}`,
                  `mp-cons-cat-${idx}`,
                  item.tax_category,
                  resolveDefaultTaxCategory(taxCategories, defaultTaxCategories, {
                    role: 'construction',
                  }),
                  (cat) =>
                    setConstructionItems(
                      constructionItems.map((it, i) => (i === idx ? { ...it, tax_category: cat } : it)),
                    ),
                  `construction[${idx}].tax_category`,
                )}
                <div className="mp-econ-field">
                  <span className="mp-econ-label">
                    {zh ? '计费基准（固定造价 / 按规模乘算）' : 'Billing basis (fixed / scaled)'}
                  </span>
                  {item.fixed != null ? (
                    <div className="mp-econ-term">
                      <div className="mp-econ-select-row">
                        <Select
                          aria-label={`construction[${idx}].fixed.property`}
                          value=""
                          disabled={disabled || saving}
                          onChange={(e) => {
                            const nextProp = e.target.value
                            if (!nextProp) return
                            const nextUnit = deriveLinearUnitCostUnit(currency, propUnitMap.get(nextProp))
                            setConstructionItems(
                              constructionItems.map((it, i) => {
                                if (i !== idx || it.fixed == null) return it
                                const copy = { ...it }
                                const movedVal = it.fixed.value
                                delete copy.fixed
                                copy.linear = [
                                  { property: nextProp, unit_cost: { value: movedVal, unit: nextUnit } },
                                  ...(it.linear ?? []),
                                ]
                                return copy
                              }),
                            )
                          }}
                        >
                          <option value="">{zh ? '固定造价（不乘任何参数）' : 'Fixed cost (no scaling)'}</option>
                          {billingPropertyNames.map((p) => (
                            <option key={p} value={p}>{formatPropOption(p)}</option>
                          ))}
                        </Select>
                        <Button
                          size="sm"
                          variant="ghost"
                          aria-label={`remove construction[${idx}].fixed`}
                          disabled={disabled || saving}
                          onClick={() =>
                            setConstructionItems(
                              constructionItems.map((it, i) => {
                                if (i !== idx) return it
                                const copy = { ...it }
                                delete copy.fixed
                                return copy
                              }),
                            )
                          }
                        >
                          ×
                        </Button>
                      </div>
                      <div className="mp-econ-amount-row">
                        <Input
                          id={`mp-cons-fixed-${idx}`}
                          aria-label={`construction[${idx}].fixed.value`}
                          value={item.fixed.value}
                          disabled={disabled || saving}
                          placeholder="10000"
                          onChange={(e) =>
                            setConstructionItems(
                              constructionItems.map((it, i) =>
                                i === idx && it.fixed != null
                                  ? { ...it, fixed: { ...it.fixed, value: e.target.value } }
                                  : it,
                              ),
                            )
                          }
                        />
                        <Input
                          className="mp-econ-unit-input"
                          aria-label={`construction[${idx}].fixed.unit`}
                          value={item.fixed.unit}
                          disabled={disabled || saving}
                          placeholder={currency}
                          onChange={(e) =>
                            setConstructionItems(
                              constructionItems.map((it, i) =>
                                i === idx && it.fixed != null
                                  ? { ...it, fixed: { ...it.fixed, unit: e.target.value } }
                                  : it,
                              ),
                            )
                          }
                        />
                      </div>
                    </div>
                  ) : null}
                  {(item.linear ?? []).map((term, tIdx) => (
                    <div key={tIdx} className="mp-econ-term">
                      <div className="mp-econ-select-row">
                        <Select
                          aria-label={`construction[${idx}].linear[${tIdx}].property`}
                          value={term.property}
                          disabled={disabled || saving}
                          onChange={(e) => {
                            const nextProp = e.target.value
                            setConstructionItems(
                              constructionItems.map((it, i) => {
                                if (i !== idx) return it
                                if (!nextProp) {
                                  if (it.fixed != null) return it
                                  const nextLinear = (it.linear ?? []).filter((_, li) => li !== tIdx)
                                  const copy: ConstructionItemSpec = {
                                    ...it,
                                    fixed: { value: term.unit_cost.value, unit: currency },
                                  }
                                  if (nextLinear.length === 0) delete copy.linear
                                  else copy.linear = nextLinear
                                  return copy
                                }
                                const nextUnit = deriveLinearUnitCostUnit(currency, propUnitMap.get(nextProp))
                                return {
                                  ...it,
                                  linear: (it.linear ?? []).map((ln, li) =>
                                    li === tIdx
                                      ? {
                                          ...ln,
                                          property: nextProp,
                                          unit_cost: { ...ln.unit_cost, unit: nextUnit },
                                        }
                                      : ln,
                                  ),
                                }
                              }),
                            )
                          }}
                        >
                          {item.fixed == null ? (
                            <option value="">{zh ? '固定造价（不乘任何参数）' : 'Fixed cost (no scaling)'}</option>
                          ) : null}
                          {term.property && !billingPropertyNames.includes(term.property) ? (
                            <option value={term.property}>{formatPropOption(term.property)}</option>
                          ) : null}
                          {billingPropertyNames.map((p) => (
                            <option key={p} value={p}>{formatPropOption(p)}</option>
                          ))}
                        </Select>
                        <Button
                          size="sm"
                          variant="ghost"
                          aria-label={`remove construction[${idx}].linear[${tIdx}]`}
                          disabled={disabled || saving}
                          onClick={() =>
                            setConstructionItems(
                              constructionItems.map((it, i) => {
                                if (i !== idx) return it
                                const nextLinear = (it.linear ?? []).filter((_, li) => li !== tIdx)
                                const copy = { ...it }
                                if (nextLinear.length === 0) delete copy.linear
                                else copy.linear = nextLinear
                                return copy
                              }),
                            )
                          }
                        >
                          ×
                        </Button>
                      </div>
                      <div className="mp-econ-amount-row">
                        <Input
                          aria-label={`construction[${idx}].linear[${tIdx}].value`}
                          value={term.unit_cost.value}
                          disabled={disabled || saving}
                          placeholder="1360"
                          onChange={(e) =>
                            setConstructionItems(
                              constructionItems.map((it, i) =>
                                i === idx
                                  ? {
                                      ...it,
                                      linear: (it.linear ?? []).map((ln, li) =>
                                        li === tIdx
                                          ? { ...ln, unit_cost: { ...ln.unit_cost, value: e.target.value } }
                                          : ln,
                                      ),
                                    }
                                  : it,
                              ),
                            )
                          }
                        />
                        <Input
                          className="mp-econ-unit-input"
                          aria-label={`construction[${idx}].linear[${tIdx}].unit`}
                          value={term.unit_cost.unit}
                          disabled={disabled || saving}
                          placeholder={deriveLinearUnitCostUnit(currency, propUnitMap.get(term.property))}
                          onChange={(e) =>
                            setConstructionItems(
                              constructionItems.map((it, i) =>
                                i === idx
                                  ? {
                                      ...it,
                                      linear: (it.linear ?? []).map((ln, li) =>
                                        li === tIdx
                                          ? { ...ln, unit_cost: { ...ln.unit_cost, unit: e.target.value } }
                                          : ln,
                                      ),
                                    }
                                  : it,
                              ),
                            )
                          }
                        />
                      </div>
                    </div>
                  ))}
                  {billingPropertyNames.length > 0 || item.fixed == null ? (
                    <Button
                      className="mp-econ-add-term"
                      size="sm"
                      variant="ghost"
                      disabled={disabled || saving}
                      onClick={() =>
                        setConstructionItems(
                          constructionItems.map((it, i) => {
                            if (i !== idx) return it
                            if (billingPropertyNames.length === 0) {
                              return { ...it, fixed: { value: '0', unit: currency } }
                            }
                            const usedProps = new Set((it.linear ?? []).map((ln) => ln.property))
                            const nextProp = billingPropertyNames.find((p) => !usedProps.has(p)) ?? billingPropertyNames[0]
                            return {
                              ...it,
                              linear: [
                                ...(it.linear ?? []),
                                {
                                  property: nextProp,
                                  unit_cost: {
                                    value: '0',
                                    unit: deriveLinearUnitCostUnit(currency, propUnitMap.get(nextProp)),
                                  },
                                },
                              ],
                            }
                          }),
                        )
                      }
                    >
                      + {zh ? '添加计费项' : 'Add term'}
                    </Button>
                  ) : null}
                </div>
              </div>
            ))}
          </div>

          {/* Maintenance[] */}
          <div className="mp-econ-section">
            <div className="mp-econ-section__head">
              <strong className="mp-econ-section__title">{zh ? '维护费' : 'Maintenance'}</strong>
              <Button
                id="mp-maint-add-btn"
                size="sm"
                variant="secondary"
                disabled={disabled || saving}
                onClick={() => {
                  const resolved = resolveDefaultTaxCategory(taxCategories, defaultTaxCategories, {
                    role: 'maintenance',
                  })
                  const created = makeDefaultMaintenance(
                    maintenanceItems.map((it) => it.id),
                    currency,
                    resolved.categoryId,
                  )
                  autoCreatedMaintIdsRef.current.add(created.id)
                  setMaintenanceItems([...maintenanceItems, created])
                }}
              >
                + {zh ? '新增维护' : 'Add item'}
              </Button>
            </div>
            {maintenanceItems.length === 0 ? (
              <div className="mp-econ-empty">
                {zh ? '暂未配置维护费' : 'No maintenance items configured'}
              </div>
            ) : null}
            {(() => {
              const kindCounters: Record<MaintenanceItemSpec['kind'], number> = {
                annual_constant: 0,
                annual_series: 0,
                interface_flow: 0,
              }
              return maintenanceItems.map((item, idx) => {
                kindCounters[item.kind] += 1
                const kindOrdinal = kindCounters[item.kind]
                const resolvedMaint = resolveDefaultTaxCategory(taxCategories, defaultTaxCategories, {
                  role: item.kind === 'annual_series' ? 'overhaul' : 'maintenance',
                })
                return (
                  <div
                    key={item.id || idx}
                    className="mp-econ-card"
                    data-testid={`mp-maint-item-${idx}`}
                  >
                    <div className="mp-econ-card__head">
                      <strong className="mp-econ-card__title">{`${maintenanceKindDisplayLabel(item.kind, zh)} #${kindOrdinal}`}</strong>
                      <Button
                        className="mp-econ-card__remove"
                        size="sm"
                        variant="ghost"
                        disabled={disabled || saving}
                        onClick={() => setMaintenanceItems(maintenanceItems.filter((_, i) => i !== idx))}
                      >
                        {zh ? '删除' : 'Remove'}
                      </Button>
                    </div>
                    <div className="mp-econ-field">
                      <span className="mp-econ-label">{zh ? '维护类型' : 'Maintenance type'}</span>
                      <Select
                        id={`mp-maint-kind-${idx}`}
                        aria-label={`maintenance[${idx}].kind`}
                        value={item.kind}
                        disabled={disabled || saving}
                        onChange={(e) => {
                          const kind = e.target.value as MaintenanceItemSpec['kind']
                          let nextId = item.id
                          if (autoCreatedMaintIdsRef.current.has(item.id) && kind !== item.kind) {
                            autoCreatedMaintIdsRef.current.delete(item.id)
                            nextId = allocateUniqueEconId(
                              maintenanceIdPrefix(kind),
                              maintenanceItems.filter((_, i) => i !== idx).map((it) => it.id),
                            )
                            autoCreatedMaintIdsRef.current.add(nextId)
                          }
                          const prevRole = item.kind === 'annual_series' ? 'overhaul' : 'maintenance'
                          const nextRole = kind === 'annual_series' ? 'overhaul' : 'maintenance'
                          const nextResolved = resolveDefaultTaxCategory(taxCategories, defaultTaxCategories, {
                            role: nextRole,
                          })
                          const prevResolved =
                            prevRole !== nextRole
                              ? resolveDefaultTaxCategory(taxCategories, defaultTaxCategories, {
                                  role: prevRole,
                                })
                              : null
                          const isPrevDefault =
                            prevResolved !== null
                            && prevResolved.source !== 'manual'
                            && item.tax_category === prevResolved.categoryId
                          const keepExisting =
                            !isPrevDefault && nextResolved.candidates.some((c) => c.id === item.tax_category)
                          const nextTaxCategory = keepExisting ? item.tax_category : nextResolved.categoryId
                          let nextItem: MaintenanceItemSpec
                          if (kind === 'annual_constant') {
                            nextItem = {
                              id: nextId,
                              kind: 'annual_constant',
                              tax_category: nextTaxCategory,
                              unit_cost: { value: '0', unit: deriveAnnualConstantUnitCostUnit(currency) },
                            }
                          } else if (kind === 'annual_series') {
                            nextItem = {
                              id: nextId,
                              kind: 'annual_series',
                              tax_category: nextTaxCategory,
                              schedule: { '1': { value: '0', unit: currency } },
                            }
                          } else {
                            const firstPort = connectablePorts[0]
                            nextItem = {
                              id: nextId,
                              kind: 'interface_flow',
                              tax_category: nextTaxCategory,
                              interface: firstPort?.name ?? '',
                              aggregation: 'integrate_positive',
                              unit_cost: {
                                value: '0',
                                unit: deriveInterfaceFlowUnitCostUnit(
                                  currency,
                                  firstPort?.unit ?? null,
                                  'integrate_positive',
                                ),
                              },
                            }
                          }
                          setMaintenanceItems(maintenanceItems.map((it, i) => (i === idx ? nextItem : it)))
                        }}
                      >
                        <option value="annual_constant">{zh ? '年度固定维护' : 'Annual fixed O&M'}</option>
                        <option value="annual_series">{zh ? '指定运营年大修' : 'Scheduled overhaul'}</option>
                        <option value="interface_flow">{zh ? '按端口流量变动' : 'Flow-based O&M'}</option>
                      </Select>
                    </div>

                    {renderCategoryField(
                      `maint:${item.id || idx}`,
                      `mp-maint-cat-${idx}`,
                      item.tax_category,
                      resolvedMaint,
                      (cat) =>
                        setMaintenanceItems(
                          maintenanceItems.map((it, i) => (i === idx ? { ...it, tax_category: cat } : it)),
                        ),
                      `maintenance[${idx}].tax_category`,
                    )}

                    {item.kind === 'annual_constant' ? (
                      <div className="mp-econ-field">
                        <span className="mp-econ-label">
                          {zh ? '计费基准（固定年费 / 按规模乘算）' : 'Billing basis (fixed / scaled)'}
                        </span>
                        <Select
                          aria-label={`maintenance[${idx}].property`}
                          value={item.property ?? ''}
                          disabled={disabled || saving}
                          onChange={(e) => {
                            const prop = e.target.value
                            setMaintenanceItems(
                              maintenanceItems.map((it, i) => {
                                if (i !== idx || it.kind !== 'annual_constant') return it
                                if (!prop) {
                                  const copy = {
                                    ...it,
                                    unit_cost: {
                                      ...it.unit_cost,
                                      unit: deriveAnnualConstantUnitCostUnit(currency),
                                    },
                                  }
                                  delete copy.property
                                  return copy
                                }
                                const nextUnit = deriveAnnualConstantUnitCostUnit(
                                  currency,
                                  propUnitMap.get(prop),
                                )
                                return {
                                  ...it,
                                  property: prop,
                                  unit_cost: { ...it.unit_cost, unit: nextUnit },
                                }
                              }),
                            )
                          }}
                        >
                          <option value="">{zh ? '固定年费（不乘任何参数）' : 'Fixed per year (no scaling)'}</option>
                          {item.property && !billingPropertyNames.includes(item.property) ? (
                            <option value={item.property}>{formatPropOption(item.property)}</option>
                          ) : null}
                          {billingPropertyNames.map((p) => (
                            <option key={p} value={p}>{formatPropOption(p)}</option>
                          ))}
                        </Select>
                        <div className="mp-econ-amount-row">
                          <Input
                            aria-label={`maintenance[${idx}].unit_cost.value`}
                            value={item.unit_cost.value}
                            disabled={disabled || saving}
                            onChange={(e) =>
                              setMaintenanceItems(
                                maintenanceItems.map((it, i) =>
                                  i === idx && it.kind === 'annual_constant'
                                    ? { ...it, unit_cost: { ...it.unit_cost, value: e.target.value } }
                                    : it,
                                ),
                              )
                            }
                          />
                          <Input
                            className="mp-econ-unit-input"
                            aria-label={`maintenance[${idx}].unit_cost.unit`}
                            value={item.unit_cost.unit}
                            disabled={disabled || saving}
                            onChange={(e) =>
                              setMaintenanceItems(
                                maintenanceItems.map((it, i) =>
                                  i === idx && it.kind === 'annual_constant'
                                    ? { ...it, unit_cost: { ...it.unit_cost, unit: e.target.value } }
                                    : it,
                                ),
                              )
                            }
                          />
                        </div>
                      </div>
                    ) : null}

                    {item.kind === 'annual_series' ? (
                      <div className="mp-econ-field">
                        <span className="mp-econ-label">
                          {zh ? '计费基准（按年固定金额 / 按规模乘算）' : 'Billing basis (fixed / scaled)'}
                        </span>
                        <Select
                          aria-label={`maintenance[${idx}].property`}
                          value={item.property ?? ''}
                          disabled={disabled || saving}
                          onChange={(e) => {
                            const prop = e.target.value
                            const nextUnit = prop
                              ? deriveLinearUnitCostUnit(currency, propUnitMap.get(prop))
                              : currency
                            setMaintenanceItems(
                              maintenanceItems.map((it, i) => {
                                if (i !== idx || it.kind !== 'annual_series') return it
                                const nextSchedule: Record<string, MonetaryAmountAtom> = {}
                                for (const [yr, atom] of Object.entries(it.schedule)) {
                                  nextSchedule[yr] = { ...atom, unit: nextUnit }
                                }
                                if (!prop) {
                                  const copy = { ...it, schedule: nextSchedule }
                                  delete copy.property
                                  return copy
                                }
                                return { ...it, property: prop, schedule: nextSchedule }
                              }),
                            )
                          }}
                        >
                          <option value="">{zh ? '按年固定金额（不乘任何参数）' : 'Fixed per year (no scaling)'}</option>
                          {item.property && !billingPropertyNames.includes(item.property) ? (
                            <option value={item.property}>{formatPropOption(item.property)}</option>
                          ) : null}
                          {billingPropertyNames.map((p) => (
                            <option key={p} value={p}>{formatPropOption(p)}</option>
                          ))}
                        </Select>
                        <AnnualSeriesScheduleEditor
                          itemIdx={idx}
                          schedule={item.schedule}
                          defaultUnit={
                            item.property
                              ? deriveLinearUnitCostUnit(currency, propUnitMap.get(item.property))
                              : currency
                          }
                          disabled={disabled || saving}
                          zh={zh}
                          onChange={(nextSched) =>
                            setMaintenanceItems(
                              maintenanceItems.map((it, i) =>
                                i === idx && it.kind === 'annual_series' ? { ...it, schedule: nextSched } : it,
                              ),
                            )
                          }
                        />
                      </div>
                    ) : null}

                    {item.kind === 'interface_flow' ? (
                      <div className="mp-econ-field">
                        <span className="mp-econ-label">{zh ? '端口与计费方式' : 'Port & aggregation'}</span>
                        <Select
                          aria-label={`maintenance[${idx}].interface`}
                          value={item.interface}
                          disabled={disabled || saving}
                          onChange={(e) => {
                            const nextIface = e.target.value
                            const nextPort = connectablePorts.find((p) => p.name === nextIface)
                            setMaintenanceItems(
                              maintenanceItems.map((it, i) =>
                                i === idx && it.kind === 'interface_flow'
                                  ? {
                                      ...it,
                                      interface: nextIface,
                                      unit_cost: {
                                        ...it.unit_cost,
                                        unit: deriveInterfaceFlowUnitCostUnit(
                                          currency,
                                          nextPort?.unit ?? null,
                                          it.aggregation,
                                        ),
                                      },
                                    }
                                  : it,
                              ),
                            )
                          }}
                        >
                          {item.interface && !connectablePorts.some((p) => p.name === item.interface) ? (
                            <option value={item.interface}>{item.interface}</option>
                          ) : null}
                          {connectablePorts.map((p) => (
                            <option key={p.name} value={p.name}>{p.name}</option>
                          ))}
                        </Select>
                        <Select
                          aria-label={`maintenance[${idx}].aggregation`}
                          value={item.aggregation}
                          disabled={disabled || saving}
                          onChange={(e) => {
                            const nextAgg = e.target.value as 'integrate_positive' | 'sum_positive'
                            const curPort = connectablePorts.find((p) => p.name === item.interface)
                            setMaintenanceItems(
                              maintenanceItems.map((it, i) =>
                                i === idx && it.kind === 'interface_flow'
                                  ? {
                                      ...it,
                                      aggregation: nextAgg,
                                      unit_cost: {
                                        ...it.unit_cost,
                                        unit: deriveInterfaceFlowUnitCostUnit(
                                          currency,
                                          curPort?.unit ?? null,
                                          nextAgg,
                                        ),
                                      },
                                    }
                                  : it,
                              ),
                            )
                          }}
                        >
                          <option value="integrate_positive">{zh ? '按时间积分（如 kW → kWh）' : 'Integrate over time (e.g. kW → kWh)'}</option>
                          <option value="sum_positive">{zh ? '按步长求和' : 'Sum over steps'}</option>
                        </Select>
                        <div className="mp-econ-amount-row">
                          <Input
                            aria-label={`maintenance[${idx}].unit_cost.value`}
                            value={item.unit_cost.value}
                            disabled={disabled || saving}
                            onChange={(e) =>
                              setMaintenanceItems(
                                maintenanceItems.map((it, i) =>
                                  i === idx && it.kind === 'interface_flow'
                                    ? { ...it, unit_cost: { ...it.unit_cost, value: e.target.value } }
                                    : it,
                                ),
                              )
                            }
                          />
                          <Input
                            className="mp-econ-unit-input"
                            aria-label={`maintenance[${idx}].unit_cost.unit`}
                            value={item.unit_cost.unit}
                            disabled={disabled || saving}
                            onChange={(e) =>
                              setMaintenanceItems(
                                maintenanceItems.map((it, i) =>
                                  i === idx && it.kind === 'interface_flow'
                                    ? { ...it, unit_cost: { ...it.unit_cost, unit: e.target.value } }
                                    : it,
                                ),
                              )
                            }
                          />
                        </div>
                      </div>
                    ) : null}
                  </div>
                )
              })
            })()}
          </div>
        </div>
      )}

      <div className="mp-econ-footer">
        <Button
          id="mp-econ-save"
          size="sm"
          loading={saving}
          disabled={disabled || saving || !dirty}
          onClick={() => void handleSave()}
        >
          {zh ? '保存经济参数' : 'Save economics'}
        </Button>
        <Button
          id="mp-econ-clear"
          size="sm"
          variant="secondary"
          disabled={disabled || saving || (!dirty && !yamlText.trim() && isEmptyEconomics(draft))}
          onClick={() => void handleClear()}
        >
          {zh ? '清空' : 'Clear'}
        </Button>
      </div>
    </div>
  )
}
