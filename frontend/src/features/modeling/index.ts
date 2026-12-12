/**
 * 建模 feature 公开入口（1.9.0 自包含原型节点与 Copy-on-Drop 协议）。
 */

export {
  clonePrototype,
  duplicateDevice,
  getModel,
  removeConnection,
  removeDevice,
  renameDevice,
  saveDeviceToLibrary,
  sendCommands,
  upsertConnection,
  upsertDevice,
  validateModel,
} from './api'
export * from './components'
export {
  buildYamlSkeleton,
  connectionName,
  connFromDraft,
  deviceFromDraft,
  isValidDeviceId,
  modelSectionFromView,
  numberInRange,
  parseFiniteNumber,
  validRangeFromServer,
} from './mappers'
export type {
  ClonePrototypePayloadDto,
  ClonePrototypeResultDto,
  DraftConnectionDto,
  DraftDeviceDto,
  DuplicateDevicePayloadDto,
  SaveDeviceToLibraryRequestDto,
  UnboundSeedNoticeDto,
  ValidRangeDto,
} from './contracts'
