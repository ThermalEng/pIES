/**
 * 建模 feature 前后端契约（1.9.0 自包含设备原型节点与 Copy-on-Drop 协议）。
 *
 * 依赖方向: features/modeling → ../../types / ../projects / ../customization / ../../shared/http。
 */

import type {
  DeviceCategory,
  DeviceEconomics,
  DeviceEquationsSpec,
  DeviceInterfaceSpec,
  DeviceKind,
  DevicePropertySpec,
  DeviceTier,
  SourcePrototypeRef,
} from '../../types'

/** 闭区间有效范围; null 表示该侧无有限边界(宪法 §7.4 / 格式标准)。 */
export interface ValidRangeDto {
  minimum: number | null
  maximum: number | null
}

/** 1.9.0 草稿自包含设备条目(2.0 名键, 脱离全局原型库运行期外键)。 */
export interface DraftDeviceDto {
  name: string
  ref?: string
  display_name?: string
  category?: DeviceCategory | string | null
  asset_origin?: DeviceKind
  kind?: DeviceKind
  names?: Record<string, string>
  source_prototype?: SourcePrototypeRef | null
  properties?: Record<string, DevicePropertySpec>
  interfaces?: Record<string, DeviceInterfaceSpec>
  equations?: DeviceEquationsSpec
  predefined_interfaces?: Record<string, unknown>
  economics?: DeviceEconomics | null
  extensions?: Record<string, unknown>
}

/** 草稿连接条目(2.0 名键端点, 无类型/容量/损耗)。 */
export interface DraftConnectionDto {
  name: string
  from_device: string
  from_port: string
  to_device: string
  to_port: string
}

/** Copy-on-Drop 克隆请求载荷（model.clone_prototype，严格拒绝额外字段）。 */
export interface ClonePrototypePayloadDto {
  artifact_id?: number
  prototype_id?: string
  name: string
  asset_origin?: DeviceKind
  position?: { x: number; y: number }
  economics?: DeviceEconomics
}

/** Copy-on-Drop 报价地区匹配回执。 */
export interface QuoteMatchInfoDto {
  action: 'no_economics' | 'matched' | 'unmatched_empty' | 'override'
  reason: string
  matched_region?: string | null
  supported_regions: string[]
}

/** Copy-on-Drop 种子数据未绑定提示（分辨率不匹配或外币价格未换算）。 */
export interface UnboundSeedNoticeDto {
  slot: string
  path?: string | null
  csv_resolution?: string | null
  project_resolution?: string | null
  quote_currency?: string | null
  project_currency?: string | null
  reason: string
}

/** Copy-on-Drop 拖入全新原型时自动按项目地区默认路由初始化财税科目的记录。 */
export interface TaxCategoryRemappingDto {
  slot: string
  from_category: string
  to_category: string
  source: string
}

/** Copy-on-Drop 单条命令执行回执(result)。 */
export interface ClonePrototypeResultDto {
  device: string
  stored: boolean
  source_prototype?: SourcePrototypeRef | null
  unbound_notices: UnboundSeedNoticeDto[]
  quote_match?: QuoteMatchInfoDto
  tax_category_remappings?: TaxCategoryRemappingDto[]
}

/** 画布节点深拷贝请求载荷（model.duplicate_device）。 */
export interface DuplicateDevicePayloadDto {
  source_name: string
  name: string
  position?: { x: number; y: number }
}

/** 节点另存为我的设备原型请求体（POST /api/projects/{pid}/devices/{device_name}/save-to-library）。 */
export interface SaveDeviceToLibraryRequestDto {
  slug: string
  category: DeviceCategory
  tier: DeviceTier
  tags: string[]
  include_economics: boolean
  include_seed_data: boolean
  revision?: number
}
