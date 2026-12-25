/**
 * 数据集 feature 公开入口(页面组合真正需要的请求、类型与纯映射)。
 */

export { DataGeneratorDialog } from './DataGeneratorDialog'
export type { DataGeneratorDialogProps } from './DataGeneratorDialog'
export { DatasetUploadDialog } from './DatasetUploadDialog'
export type { DatasetUploadDialogProps, UploadDialogProps } from './DatasetUploadDialog'
export { QuickDataSeriesDialog } from './QuickDataSeriesDialog'
export type { QuickDataSeriesDialogProps } from './QuickDataSeriesDialog'
export { resolveQuickRegenPollAction } from './quickRegenPoll'
export type { QuickRegenPollAction, QuickRegenTaskSnapshot } from './quickRegenPoll'
export { decideHeadMode, readAndDecideHead } from './uploadHeadScan'
export type { HeadScanDecision, HeadScanMode } from './uploadHeadScan'
export {
  downloadDatasetVersionCsv,
  downloadTemplate,
  listDatasets,
  listDatasetsWithMeta,
  listVersions,
  uploadDataset,
  createGeneratorDataset,
  updateGeneratorRecipe,
  deleteDataset,
  regenerateDatasets,
  getDatasetRegenerationStatus,
  datasetProfile,
} from './api'
export type {
  DatasetListItemWithMeta,
  DatasetProfileResponse,
  DatasetUploadDetailedInput,
} from './api'
export {
  buildDatasetCsvFilename,
  datasetVersionFromServer,
  formatSeriesDuration,
  qualityFromServer,
} from './mappers'
export type { SeriesDurationFormatOptions } from './mappers'
export {
  buildDefaultArrayItem,
  buildDefaultGeneratorParameters,
  collectSelectableColumns,
  deriveStaticOutputPreview,
  extractRecipeReferencedDatasetIds,
  findDescendantDatasetIds,
  readDataReferenceConstraint,
  validateDailySchedulePeriods,
  validateGeneratorParameterSemantics,
  validatePeriodMultipleOfSource,
} from './generatorDag'
export type {
  DailyScheduleCheckResult,
  DataReferenceSchemaConstraint,
  SelectableColumnOption,
  StaticOutputPreview,
} from './generatorDag'
export type {
  DatasetCreateResponseDto,
  DatasetDetailResponseDto,
  DatasetFieldDto,
  DatasetListEntryDto,
  DatasetRegenerationStatusDto,
  DatasetRegenerationTaskSummaryDto,
  DatasetRegenerationTriggerResponseDto,
  DatasetUploadResponseDto,
  DatasetsListResponseDto,
  DatasetVersionDto,
  GeneratorDatasetCreateRequestDto,
  GeneratorRecipeUpdateRequestDto,
  QualityReportDto,
} from './contracts'
