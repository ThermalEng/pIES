/**
 * 建模 feature 公开入口(页面组合真正需要的请求、类型与纯映射)。
 *
 * 草稿模型写经 features/projects 唯一公开草稿传输发送, 本家族只准备
 * 业务 payload; 模板目录和候选保存请求经 shared/http 发送。
 */

export {
  getModel,
  getTemplate,
  listDeviceTypes,
  listTemplates,
  removeConnection,
  removeDevice,
  saveCandidate,
  sendCommands,
  upsertConnection,
  upsertDevice,
  validateModel,
} from './api'
export * from './components'
export * from './hooks'
export * from './form'
export {
  connectionName,
  connFromDraft,
  deviceFromDraft,
  deviceTypeFromServer,
  deviceTypeListFromServer,
  diagFromServer,
  diagnosticsFromError,
  formValuesToInputsOrErrors,
  modelSectionFromView,
  buildYamlSkeleton,
  isValidDeviceId,
} from './mappers'
export type {
  CandidateSaveRequestDto,
  CandidateSaveResultDto,
  CatalogResponseDto,
  DeviceParameterSpecDto,
  DeviceTypeDto,
  DeviceTypeListResponseDto,
  DraftConnectionDto,
  DraftDeviceDto,
  ModelDiagnosticDto,
  ProjectModelDto,
  TemplateDetailDto,
  TemplateRevisionDetailDto,
  TemplateRevisionDto,
  TemplateSummaryDto,
} from './contracts'
export type {
  CandidateModel,
  ModelDiagnostic,
  SavedModelInfo,
  TemplateDetail,
  TemplateRevision,
  TemplateSummary,
} from './model'
export { CandidateSaveError } from './model'
