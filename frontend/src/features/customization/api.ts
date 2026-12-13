/**
 * 开放生态与设备原型库 API 客户端（/api/ecosystem）。
 */

import { request, requestBlob } from '../../shared/http'
import { ApiError } from '../../types'
import type {
  AdminUninstallImageResponseDto,
  ArtifactDetailResponseDto,
  ArtifactKindDto,
  ArtifactListResponseDto,
  DeviceModelExportResponseDto,
  DeviceModelImportRequestDto,
  DeviceModelValidateResponseDto,
  EcosystemSettingsDto,
  EcosystemSettingsUpdateRequestDto,
  LocalArtifactDto,
  MarketArtifactDetailResponseDto,
  MarketIndexResponseDto,
  MarketInstallRequestDto,
  MarketInstallResponseDto,
  MarketOtpRequestResponseDto,
  MarketOtpVerifyResponseDto,
  MarketSubmitResponseDto,
  MemberUninstallResponseDto,
  ModelDiagnosticDto,
} from './contracts'

/** 从 ApiError 信封 params.diagnostics 提取诊断列表。 */
export function diagnosticsFromApiError(err: unknown): ModelDiagnosticDto[] {
  if (err instanceof ApiError) {
    const list = err.params?.diagnostics
    if (Array.isArray(list)) {
      return list as ModelDiagnosticDto[]
    }
  }
  return []
}

// ---------------------------------------------------------------------------
// 开放生态与 pIES-Market API(/api/ecosystem)
// ---------------------------------------------------------------------------

/** 读取实例级正交生态设置。 */
export async function getEcosystemSettings(): Promise<EcosystemSettingsDto> {
  return request<EcosystemSettingsDto>('/ecosystem/settings')
}

/** 管理员更新正交生态开关与市场/依赖源地址。 */
export async function updateEcosystemSettings(
  body: EcosystemSettingsUpdateRequestDto,
): Promise<EcosystemSettingsDto> {
  return request<EcosystemSettingsDto>('/ecosystem/settings', {
    method: 'PUT',
    body,
  })
}

/** 列出本地生态目录条目（含成员安装态与 1.9.0 多维筛选）。 */
export async function listEcosystemArtifacts(params?: {
  kind?: ArtifactKindDto
  approval_status?: string
  category?: string
  tier?: string
  carrier?: string
  has_economics?: boolean
  tag?: string
  in_palette?: boolean
  pinned?: boolean
  q?: string
}): Promise<LocalArtifactDto[]> {
  const res = await request<ArtifactListResponseDto>('/ecosystem/artifacts', {
    query: params,
  })
  return res.items
}

/** 更新成员已安装设备原型的画布选框常驻（in_palette）与星标置顶（pinned）偏好。 */
export async function setArtifactPreferences(
  artifactId: number,
  body: { in_palette?: boolean; pinned?: boolean },
): Promise<LocalArtifactDto> {
  return request<LocalArtifactDto>(`/ecosystem/artifacts/${artifactId}/preferences`, {
    method: 'PATCH',
    body,
  })
}

/** 1.9.0 纯静态校验设备原型 YAML（不写库）。 */
export async function validateDeviceModel(yamlText: string): Promise<DeviceModelValidateResponseDto> {
  return request<DeviceModelValidateResponseDto>('/ecosystem/device-models/validate', {
    method: 'POST',
    body: { yaml_text: yamlText },
  })
}

/** 1.9.0 纯静态校验 `.device.zip` 或 `.device.yaml` 文件（不写库）。 */
export async function validateDevicePackage(file: File): Promise<DeviceModelValidateResponseDto> {
  const formData = new FormData()
  formData.append('file', file)
  return request<DeviceModelValidateResponseDto>('/ecosystem/device-models/validate-package', {
    method: 'POST',
    formData,
  })
}

/** 导入或上传 `.device.zip` / `.device.yaml` 文件。 */
export async function importDevicePackage(input: {
  file: File
  revision?: number
  source_origin?: 'local_upload' | 'offline_import'
}): Promise<LocalArtifactDto> {
  const formData = new FormData()
  formData.append('file', input.file)
  if (input.revision !== undefined) formData.append('revision', String(input.revision))
  formData.append('source_origin', input.source_origin ?? 'local_upload')
  return request<LocalArtifactDto>('/ecosystem/device-models/import-package', {
    method: 'POST',
    formData,
  })
}

/** 设备原型内置种子 CSV 下载路径（带认证由 fetch/download 消费）。 */
export function seedDataDownloadUrl(artifactId: number, seedPath: string): string {
  const clean = seedPath.replace(/^\/+/, '')
  return `/api/ecosystem/device-models/${artifactId}/seed-data/${clean}`
}

/** 设备原型 `.device.zip` 导出下载地址。 */
export function exportDeviceModelZipUrl(artifactId: number): string {
  return `/api/ecosystem/device-models/${artifactId}/export?format=zip`
}

/** 导入或上传本地 ies.device-model@1.0.0 YAML。 */
export async function importDeviceModel(
  body: DeviceModelImportRequestDto,
): Promise<LocalArtifactDto> {
  return request<LocalArtifactDto>('/ecosystem/device-models/import', {
    method: 'POST',
    body,
  })
}

/** 读取本地生态制品二级详情、中英文说明、配图与规格。 */
export async function getEcosystemArtifactDetail(
  artifactId: number,
): Promise<ArtifactDetailResponseDto> {
  return request<ArtifactDetailResponseDto>(`/ecosystem/artifacts/${artifactId}/detail`)
}

/** 在线模式下读取远端公共市场制品二级详情与文档。 */
export async function getMarketArtifactDetail(params: {
  kind: ArtifactKindDto
  artifact_id: string
  version_or_revision?: string | number | null
}): Promise<MarketArtifactDetailResponseDto> {
  return request<MarketArtifactDetailResponseDto>('/ecosystem/market/detail', {
    query: params,
  })
}

/** 导出纯技术设备模型 YAML。 */
export async function exportDeviceModel(
  artifactId: number,
): Promise<DeviceModelExportResponseDto> {
  return request<DeviceModelExportResponseDto>(`/ecosystem/device-models/${artifactId}/export`)
}

/** 导出 `.device.zip` 完整原型包字节流。 */
export async function exportDeviceModelZip(artifactId: number): Promise<Blob> {
  return requestBlob(`/ecosystem/device-models/${artifactId}/export?format=zip`)
}

/** 下载设备原型内置种子数据 CSV 字节流。 */
export async function downloadDeviceSeedData(artifactId: number, seedPath: string): Promise<Blob> {
  return requestBlob(seedDataDownloadUrl(artifactId, seedPath).replace(/^\/api/, ''))
}

/** 上传算法插件 ZIP。 */
export async function uploadPluginZip(input: {
  file: File
  expected_sha256?: string | null
  source_origin?: 'local_upload' | 'offline_import'
}): Promise<LocalArtifactDto> {
  const formData = new FormData()
  formData.append('file', input.file)
  if (input.expected_sha256?.trim()) {
    formData.append('expected_sha256', input.expected_sha256.trim())
  }
  formData.append('source_origin', input.source_origin ?? 'local_upload')
  return request<LocalArtifactDto>('/ecosystem/plugins/upload', {
    method: 'POST',
    formData,
    timeoutMs: 120_000,
  })
}

/** 管理员审批通过生态制品（插件将触发构建自检）。 */
export async function approveEcosystemArtifact(artifactId: number): Promise<LocalArtifactDto> {
  return request<LocalArtifactDto>(`/ecosystem/artifacts/${artifactId}/approve`, {
    method: 'POST',
    timeoutMs: 120_000,
  })
}

/** 管理员拒绝生态制品。 */
export async function rejectEcosystemArtifact(
  artifactId: number,
  reason = '',
): Promise<LocalArtifactDto> {
  return request<LocalArtifactDto>(`/ecosystem/artifacts/${artifactId}/reject`, {
    method: 'POST',
    body: { reason },
  })
}

/** 当前成员安装并启用本地 ready 制品。 */
export async function installEcosystemArtifact(artifactId: number): Promise<LocalArtifactDto> {
  return request<LocalArtifactDto>(`/ecosystem/artifacts/${artifactId}/install`, {
    method: 'POST',
  })
}

/** 当前成员启用/停用已安装制品。 */
export async function setEcosystemArtifactEnabled(
  artifactId: number,
  enabled: boolean,
): Promise<LocalArtifactDto> {
  return request<LocalArtifactDto>(
    `/ecosystem/artifacts/${artifactId}/${enabled ? 'enable' : 'disable'}`,
    { method: 'POST' },
  )
}

/** 当前成员卸载个人安装记录。 */
export async function uninstallMemberArtifact(
  artifactId: number,
): Promise<MemberUninstallResponseDto> {
  return request<MemberUninstallResponseDto>(`/ecosystem/artifacts/${artifactId}/uninstall`, {
    method: 'POST',
  })
}

/** 管理员停用下架并清理插件镜像（若存在在途 CalcSnapshot 返回 409 ECO-UNINSTALL-IN-USE）。 */
export async function adminUninstallArtifactImage(
  artifactId: number,
  force = false,
): Promise<AdminUninstallImageResponseDto> {
  return request<AdminUninstallImageResponseDto>(
    `/ecosystem/admin/artifacts/${artifactId}/uninstall-image`,
    {
      method: 'POST',
      body: { force },
    },
  )
}

/** 读取联网远端市场索引（local 模式返回 403 ECO-MARKET-LOCAL-MODE）。 */
export async function getMarketIndex(): Promise<MarketIndexResponseDto> {
  return request<MarketIndexResponseDto>('/ecosystem/market/index')
}

/** 从联网远端市场强校验下载并安装启用制品。 */
export async function installMarketArtifact(
  body: MarketInstallRequestDto,
): Promise<MarketInstallResponseDto> {
  return request<MarketInstallResponseDto>('/ecosystem/market/install', {
    method: 'POST',
    body,
    timeoutMs: 120_000,
  })
}

/** 投稿网关第 1 步：请求邮箱一次性验证码（需明确同意公开维护者联系邮箱）。 */
export async function requestMarketSubmitOtp(
  email: string,
  publicEmailConsent: boolean,
): Promise<MarketOtpRequestResponseDto> {
  return request<MarketOtpRequestResponseDto>('/ecosystem/market/submit/otp-request', {
    method: 'POST',
    body: { email, public_email_consent: publicEmailConsent },
  })
}

/** 投稿网关第 2 步：校验验证码换取短期无状态投稿凭证。 */
export async function verifyMarketSubmitOtp(input: {
  email: string
  otp_code: string
  challenge_token: string
}): Promise<MarketOtpVerifyResponseDto> {
  return request<MarketOtpVerifyResponseDto>('/ecosystem/market/submit/otp-verify', {
    method: 'POST',
    body: input,
  })
}

/** 投稿网关第 3 步：上传制品并发起公共市场 PR（打包与投稿解耦，仅传有效字段）。 */
export async function submitMarketArtifact(input: {
  submission_token: string
  kind: ArtifactKindDto
  file: File
  version_or_revision?: string
  license?: string
  description?: string
  readme_markdown?: string
}): Promise<MarketSubmitResponseDto> {
  const formData = new FormData()
  formData.append('submission_token', input.submission_token)
  formData.append('kind', input.kind)
  if (input.version_or_revision?.trim()) {
    formData.append('version_or_revision', input.version_or_revision.trim())
  }
  if (input.license?.trim()) {
    formData.append('license', input.license.trim())
  }
  if (input.description?.trim()) {
    formData.append('description', input.description.trim())
  }
  if (input.readme_markdown?.trim()) {
    formData.append('readme_markdown', input.readme_markdown.trim())
  }
  formData.append('file', input.file)
  return request<MarketSubmitResponseDto>('/ecosystem/market/submit', {
    method: 'POST',
    formData,
    timeoutMs: 120_000,
  })
}
