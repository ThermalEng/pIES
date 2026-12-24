/**
 * 自定义 feature(1.9.0 设备原型库与算法插件市场)公开入口。
 */

export {
  adminUninstallArtifactImage,
  approveEcosystemArtifact,
  diagnosticsFromApiError,
  exportDeviceModel,
  exportDeviceModelZip,
  exportDeviceModelZipUrl,
  getEcosystemArtifactDetail,
  getEcosystemSettings,
  getMarketArtifactDetail,
  getMarketIndex,
  importDevicePackage,
  installEcosystemArtifact,
  installMarketArtifact,
  listEcosystemArtifacts,
  rejectEcosystemArtifact,
  requestMarketSubmitOtp,
  setArtifactPreferences,
  setEcosystemArtifactEnabled,
  submitMarketArtifact,
  uninstallMemberArtifact,
  updateEcosystemSettings,
  uploadPluginZip,
  validateDevicePackage,
  verifyMarketSubmitOtp,
} from './api'

export {
  applyDeviceFormToText,
  editEngineeringText,
  formatArtifactDiagnostics,
  mergeCatalogEntries,
  parseDeviceFormFromText,
  patchDeviceFormInText,
  pickLocalizedDoc,
  resolveArtifactLifecycleStatus,
} from './mappers'

export {
  MAX_PACKAGE_MEDIA_FILES,
  buildDevicePackageZip,
  createEmptyDevicePackageDraft,
  derivePublicPublisherFromDeviceId,
  detectOfflinePackageType,
  extractDeviceIdentityFromYaml,
  inferMediaType,
  listZipEntryNames,
  normalizeAssetPath,
  readDevicePackageZip,
  rewritePackageForPublicRelease,
  sanitizeArchiveFilename,
  unzipBytes,
} from './devicePackageZip'

export type {
  DevicePackageDocsDraft,
  DevicePackageDraft,
  DevicePackageMediaFile,
  DevicePackageMetaDraft,
} from './devicePackageZip'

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
  ArtifactDetailResponseDto,
  ArtifactDocsDto,
  ArtifactKindDto,
  ArtifactListResponseDto,
  ArtifactMediaItemDto,
  DeviceModelExportResponseDto,
  DeviceModelValidateResponseDto,
  DeviceSummaryDto,
  DeviceSummaryEconomicsDto,
  DeviceSummaryPortDto,
  DeviceSummaryPropertyDto,
  EcosystemSettingsDto,
  EcosystemSettingsUpdateRequestDto,
  InstallStatusDto,
  LocalArtifactDto,
  MarketArtifactDetailResponseDto,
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
} from './contracts'
