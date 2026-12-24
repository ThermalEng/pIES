/**
 * 定制化 / 开放生态前后端契约（1.9.0 自包含设备原型与插件市场）。
 *
 * 依赖方向: features/customization → ../../types / ../../shared/http。
 */

import type {
  PluginFactorPresetDto,
  PluginIndicatorDto,
  PluginParameterPresetDto,
} from '../config/contracts'

/** 后端诊断条目(与 backend/core/diagnostics 对应)。 */
export interface ModelDiagnosticDto {
  code: string
  message_key: string
  severity: 'blocking' | 'error' | 'warning' | 'info'
  blocking: boolean
  params: Record<string, unknown>
  location: { object_type: string; field?: string | null; line?: number | null; column?: number | null } | null
  fix_hint_key: string | null
  ref_ids: string[]
}

// ---------------------------------------------------------------------------
// 开放生态与 pIES-Market 契约(/api/ecosystem)
// ---------------------------------------------------------------------------

export type ArtifactKindDto =
  | 'device_model'
  | 'data_generator'
  | 'generator'
  | 'solver'
  | 'evaluator'
  | 'algorithm'

export type MarketModeDto = 'local' | 'online'
export type ApprovalStatusDto = 'pending' | 'approved' | 'rejected'
export type InstallStatusDto =
  | 'pending'
  | 'building'
  | 'testing'
  | 'ready'
  | 'build_failed'
  | 'disabled'
export type MemberArtifactStateDto = 'remote' | 'local_uninstalled' | 'local_installed'

/** 实例级正交生态设置(GET/PUT /api/ecosystem/settings)。 */
export interface EcosystemSettingsDto {
  market_mode: MarketModeDto
  local_upload_requires_approval: boolean
  pip_index_url: string | null
  market_index_url: string | null
  submission_gateway_url: string | null
  updated_by?: number | null
  updated_at?: string | null
}

/** 管理员更新生态设置请求体(PUT /api/ecosystem/settings)。 */
export interface EcosystemSettingsUpdateRequestDto {
  market_mode: MarketModeDto
  local_upload_requires_approval: boolean
  pip_index_url?: string | null
  market_index_url?: string | null
  submission_gateway_url?: string | null
}

/** 1.9.0 设备原型市场选型摘要（对齐 backend build_device_summary）。 */
export interface DeviceSummaryPortDto {
  id: string
  type: string
  carrier: string
  unit?: string | null
  label?: string | Record<string, string> | null
}

export interface DeviceSummaryPropertyDto {
  id: string
  value: unknown
  unit?: string | null
  label?: string | Record<string, string> | null
}

export interface DeviceSummarySeedDatasetDto {
  path: string
  kind?: 'price_series' | 'device_data'
  resolution?: string | null
  point_count?: number | null
  unit?: string | null
  columns?: Array<{ name: string; unit?: string | null }>
}

export interface DeviceSummaryEconomicsDto {
  currency?: string
  quote_region?: string | null
  price_basis?: string | null
  construction?: Array<{
    id: string
    fixed?: { value: string; unit: string } | null
    linear?: Array<{ property: string; unit_cost: { value: string; unit: string } }>
  }>
  maintenance?: Array<{
    id: string
    kind: string
    property?: string | null
    interface?: string | null
    unit_cost?: { value: string; unit: string } | null
    schedule_count?: number
  }>
  energy_tariffs?: Array<{
    interface: string
    direction: string
    pricing_kind: string
    has_max_capacity_charge?: boolean
    value?: { value: string; unit: string }
  }>
}

export interface DeviceSummaryDto {
  category?: 'generation' | 'conversion' | 'storage' | 'boundary' | 'load' | 'network' | string
  tier?: 'generic' | 'specialized' | string
  tags?: string[]
  asset_origin?: 'existing' | 'new' | string
  carriers?: string[]
  ports?: DeviceSummaryPortDto[]
  key_properties?: DeviceSummaryPropertyDto[]
  has_economics?: boolean
  economics_summary?: DeviceSummaryEconomicsDto | null
  supported_regions?: string[]
  regional_economics_summary?: Record<string, DeviceSummaryEconomicsDto> | null
  seed_datasets?: DeviceSummarySeedDatasetDto[]
}

/** 本地生态制品条目(对应 backend serialize_artifact)。 */
export interface LocalArtifactDto {
  id: number
  kind: ArtifactKindDto
  stable_id: string
  version: string
  ref: string
  source_origin: string
  approval_status: ApprovalStatusDto
  install_status: InstallStatusDto
  uploaded_by: number | null
  approved_by: number | null
  approved_at: string | null
  object_id: string
  metadata: Record<string, unknown> & {
    category?: string
    tier?: string
    tags?: string[]
    asset_origin?: string
    has_economics?: boolean
    names?: Record<string, string>
    device_summary?: DeviceSummaryDto
    seed_datasets?: DeviceSummarySeedDatasetDto[]
    indicators?: PluginIndicatorDto[]
    factor_presets?: PluginFactorPresetDto[]
    parameter_presets?: PluginParameterPresetDto[]
  }
  image_ref: string | null
  diagnostics: Record<string, unknown> | null
  installed: boolean
  enabled: boolean
  in_palette: boolean
  pinned: boolean
  created_at: string | null
  updated_at: string | null
  idempotent?: boolean
  duplicate?: boolean
  upgraded_from?: string
}

/** 1.9.0 静态校验设备原型 YAML / .device.zip 响应。 */
export interface DeviceModelValidateResponseDto {
  valid: boolean
  diagnostics: ModelDiagnosticDto[]
  summary: Record<string, unknown> | null
  schema?: string
  schema_version?: string
  device_id?: string
  category?: string
  tier?: string
  asset_origin?: string
  has_economics?: boolean
  receipt?: Record<string, unknown>
  device_summary?: DeviceSummaryDto
  seed_datasets?: DeviceSummarySeedDatasetDto[]
}

/** 本地生态列表响应(GET /api/ecosystem/artifacts)。 */
export interface ArtifactListResponseDto {
  items: LocalArtifactDto[]
}

/** 本地设备模型导入请求(POST /api/ecosystem/device-models/import)。 */
export interface DeviceModelImportRequestDto {
  yaml_text: string
  revision?: number
  source_origin?: 'local_upload' | 'offline_import'
}

/** 本地设备模型导出响应(GET /api/ecosystem/device-models/{id}/export)。 */
export interface DeviceModelExportResponseDto {
  artifact_id: number
  kind: 'device_model'
  stable_id: string
  revision: number
  filename: string
  yaml_text: string
  metadata: Record<string, unknown>
}

/** 管理员卸载镜像响应(POST /api/ecosystem/admin/artifacts/{id}/uninstall-image)。 */
export interface AdminUninstallImageResponseDto {
  artifact: LocalArtifactDto
  image_deleted: boolean
  image_status: string
}

export interface ArtifactMediaItemDto {
  path: string
  url: string
  media_type: string
  caption?: { zh_cn?: string; en_us?: string }
}

export interface ArtifactDocsDto {
  readme_en?: string
  readme_zh?: string
  changelog_en?: string
  changelog_zh?: string
}

/** 远端市场目录条目(GET /api/ecosystem/market/index)。 */
export interface MarketIndexItemDto {
  id: string
  kind: ArtifactKindDto
  version?: string | null
  revision?: number | null
  name: { zh_cn?: string; en_us?: string }
  description: string
  publisher: string
  maintainer_email?: string | null
  license: string
  compatibility: Record<string, string>
  compatible?: boolean
  consumes?: string[]
  produces?: string[]
  sha256: string
  size_bytes: number
  readme_url?: string | null
  readme_zh_url?: string | null
  changelog_url?: string | null
  changelog_zh_url?: string | null
  media?: ArtifactMediaItemDto[]
  member_state: MemberArtifactStateDto
  local_artifact_id: number | null
  local_version: string | null
  update_available: boolean
  device_summary?: DeviceSummaryDto | null
  indicators?: PluginIndicatorDto[]
}

export interface ArtifactDetailResponseDto {
  source: 'local'
  artifact: LocalArtifactDto
  docs: ArtifactDocsDto
  media: ArtifactMediaItemDto[]
  specs: Record<string, unknown>
}

export interface MarketArtifactDetailResponseDto {
  source: 'market'
  item: {
    id: string
    kind: ArtifactKindDto
    version: string
    revision: number | null
    name: { zh_cn?: string; en_us?: string }
    description: string
    publisher: string
    maintainer_email?: string | null
    license: string
    compatibility: Record<string, string>
    consumes: string[]
    produces: string[]
    indicators?: PluginIndicatorDto[]
    sha256: string
    size_bytes: number
  }
  local_artifact: LocalArtifactDto | null
  docs: ArtifactDocsDto
  media: ArtifactMediaItemDto[]
  specs: Record<string, unknown>
}

/** 远端市场目录响应(GET /api/ecosystem/market/index)。 */
export interface MarketIndexResponseDto {
  items: MarketIndexItemDto[]
  generated_at: string
  market_index_url: string
}

/** 从远端市场安装请求(POST /api/ecosystem/market/install)。 */
export interface MarketInstallRequestDto {
  artifact_id: string
  kind: ArtifactKindDto
  version_or_revision?: string | number | null
}

/** 从远端市场安装响应(POST /api/ecosystem/market/install)。 */
export interface MarketInstallResponseDto {
  artifact: LocalArtifactDto
  installed: boolean
}

/** 成员个人卸载响应(POST /api/ecosystem/artifacts/{id}/uninstall)。 */
export interface MemberUninstallResponseDto {
  artifact_id: number
  uninstalled: boolean
}

/** 投稿网关 OTP 请求/校验/投稿响应。 */
export interface MarketOtpRequestResponseDto {
  challenge_token: string
  expires_in: number
}

export interface MarketOtpVerifyResponseDto {
  submission_token: string
  expires_in: number
}

export interface MarketSubmitResponseDto {
  updated?: boolean
  duplicate: boolean
  pr_number: number
  pr_url: string
  branch: string
  artifact_id: string
  kind: ArtifactKindDto
}
