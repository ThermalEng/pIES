/**
 * 自定义 feature(用户模型模板管理)公开入口。
 *
 * 页面经由此桶文件统一导入请求方法与 DTO 契约类型，不跨 feature 导入内部文件。
 */

export {
  adminUninstallArtifactImage,
  approveEcosystemArtifact,
  createTemplate,
  deleteTemplate,
  diagnosticsFromApiError,
  exportDeviceModel,
  getEcosystemSettings,
  getMarketIndex,
  getPublishedTemplate,
  getTemplateDetail,
  importDeviceModel,
  installEcosystemArtifact,
  installMarketArtifact,
  listEcosystemArtifacts,
  listMyTemplates,
  publishTemplate,
  rejectEcosystemArtifact,
  requestMarketSubmitOtp,
  saveTemplateDraft,
  setEcosystemArtifactEnabled,
  setTemplateEnabled,
  submitMarketArtifact,
  uninstallMemberArtifact,
  updateEcosystemSettings,
  uploadPluginZip,
  validateTemplateYaml,
  verifyMarketSubmitOtp,
} from './api'

export {
  applyDeviceFormToText,
  formatArtifactDiagnostics,
  mergeCatalogEntries,
  parseDeviceFormFromText,
  editEngineeringText,
  resolveArtifactLifecycleStatus,
} from './mappers'

export type {
  ArtifactLifecycleStatus,
  DeviceBasicFormState,
  DeviceFormInterfaceRow,
  DeviceFormPropertyRow,
  UnifiedCatalogEntry,
} from './mappers'

export type {
  AdminUninstallImageResponseDto,
  ApprovalStatusDto,
  ArtifactKindDto,
  ArtifactListResponseDto,
  DeviceModelExportResponseDto,
  DeviceModelImportRequestDto,
  EcosystemSettingsDto,
  EcosystemSettingsUpdateRequestDto,
  InstallStatusDto,
  LocalArtifactDto,
  MarketIndexItemDto,
  MarketIndexResponseDto,
  MarketInstallRequestDto,
  MarketInstallResponseDto,
  MarketModeDto,
  MarketOtpRequestResponseDto,
  MarketOtpVerifyResponseDto,
  MarketSubmitResponseDto,
  MemberArtifactStateDto,
  MemberUninstallResponseDto,
  ModelDiagnosticDto,
  TemplateDeleteResponseDto,
  TemplateDetailDto,
  TemplateDetailResponseDto,
  TemplateDto,
  TemplateListResponseDto,
  TemplateMutationResponseDto,
  TemplatePublishResponseDto,
  TemplateRevisionDetailResponseDto,
  TemplateRevisionDto,
  TemplateStatusDto,
  TemplateValidateResponseDto,
} from './contracts'
