/**
 * 项目 feature 公开入口(页面组合真正需要的请求、类型与纯映射)。
 *
 * 草稿语义命令传输(sendDraftCommand/putDraftCommands)是项目业务协议,
 * modeling/dataset/task 各自准备业务 payload 后共用, 不在各家族复制。
 */

export {
  archiveProject,
  cloneProject,
  createProject,
  deleteProject,
  getProject,
  getProjectPluginCompatibility,
  listProjects,
  putDraftCommands,
  sendDraftCommand,
  unarchiveProject,
  upgradeProjectPluginInstances,
} from './api'
export { CloneProjectDialog } from './CloneProjectDialog'
export type { CloneProjectDialogProps } from './CloneProjectDialog'
export {
  ProjectPluginCompatibilityDialog,
  SequentialPluginCompatDialog,
  consumeImportCompatHandled,
  markImportCompatHandled,
} from './PluginCompatibilityDialog'
export type {
  ProjectPluginCompatibilityDialogProps,
  SequentialPluginCompatDialogProps,
} from './PluginCompatibilityDialog'
export {
  cloneRequestFromInput,
  collectDraftDatasetUsage,
  createRequestFromInput,
  draftFromView,
  projectFromDto,
  projectFromMutation,
  projectFromView,
  projectListFromServer,
  resolveCloneSubmitInput,
} from './mappers'
export type {
  DraftCommandDto,
  DraftCommandInput,
  DraftCommandResultDto,
  DraftContentConnectionDto,
  DraftContentDeviceDto,
  DraftContentDto,
  DraftContentModelDto,
  DraftUpdateResponseDto,
  DraftViewDto,
  ProjectBaselineDto,
  ProjectCloneRequestDto,
  ProjectCreateRequestDto,
  ProjectDto,
  ProjectListItemDto,
  ProjectListResponseDto,
  ProjectMutationResponseDto,
  ProjectViewResponseDto,
} from './contracts'
export { roleOf } from './contracts'
