/**
 * 项目 feature 前后端契约(与后端 api/projects.py + application/projects 同形, snake_case)。
 *
 * 端点(与后端 /api 路由一致):
 *   GET    /api/projects                          项目列表 {projects: [...]}
 *   POST   /api/projects                          创建项目 {project, my_role}
 *   GET    /api/projects/{pid}                    项目视图 {project, draft, versions, my_role}
 *   PUT    /api/projects/{pid}/draft              草稿语义命令 {commands} → {revision}
 *   POST   /api/projects/{id}/clone               轻量克隆项目 {project, my_role}
 *   POST   /api/projects/{id}/archive             归档 {project, my_role}
 *   POST   /api/projects/{id}/unarchive           撤销归档 {project, my_role}
 *   DELETE /api/projects/{id}                     删除(须 name 精确匹配)
 *
 * 版本/导入/应用方案端点归 project-versions / project-import feature 所有, 见各自契约。
 * 草稿命令 DTO/ID 构造与 PUT 传输是项目业务协议, 由本 feature 公开;
 * modeling/dataset/task 各自准备业务 payload, 共用同一传输, 不复制。
 */

import type {
  Currency,
  DeviceCategory,
  DeviceEconomics,
  DeviceEquationsSpec,
  DeviceInterfaceSpec,
  DeviceKind,
  DevicePropertySpec,
  ProjectRole,
  ProjectStatus,
  SourcePrototypeRef,
} from '../../types'

// ---------------------------------------------------------------------------
// 项目主体(project_to_dict + 行内 my_role)
// ---------------------------------------------------------------------------

/** 项目基线(与 project_to_dict.project_baseline 同形)。 */
export interface ProjectBaselineDto {
  resolution: string
  start_year: number
  operation_years: number
  scenario_mode: string
}

/** 项目主体(与 project_to_dict 键一一对应; 无 draft 键, 草稿见视图)。 */
export interface ProjectDto {
  id: number
  name: string
  description: string | null
  status: ProjectStatus
  owner_id: number
  currency: Currency
  region?: string | null
  exchange_rates?: Record<string, string>
  project_baseline: ProjectBaselineDto
  schema_version: number
  current_draft_id: number | null
  current_version_id: number | null
  effective_finance_revision?: number | null
  created_at: string
  updated_at: string | null
  created_by: number
}

/** 列表项(主体 + 行内 my_role; 映射提升为 role)。 */
export interface ProjectListItemDto extends ProjectDto {
  my_role: unknown
}

/** 列表响应: 精确 {projects: [...]} 信封。 */
export interface ProjectListResponseDto {
  projects: ProjectListItemDto[]
}

/** 创建请求(与后端 ProjectCreateRequest 同形)。 */
export interface ProjectCreateRequestDto {
  name: string
  description: string | null
  currency: string
  region?: string | null
  finance_template_id?: string | null
  baseline_resolution: string
  baseline_start_year: number
  baseline_operation_years: number
  baseline_scenario_mode: string
}

/** 克隆请求(与后端 ProjectCloneRequest 同形)。 */
export interface ProjectCloneRequestDto {
  name?: string | null
  description?: string | null
}

/** 创建/归档响应: {project, my_role}。 */
export interface ProjectMutationResponseDto {
  project: ProjectDto
  my_role: unknown
}

// ---------------------------------------------------------------------------
// 项目视图(含草稿摘要与内容)
// ---------------------------------------------------------------------------

/** 草稿内容自包含设备条目(1.9.0 自包含原型节点)。 */
export interface DraftContentDeviceDto {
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

/** 草稿内容模型连接条目。 */
export interface DraftContentConnectionDto {
  name: string
  from_device: string
  from_port: string
  to_device: string
  to_port: string
}

/** 草稿内容 model 节。 */
export interface DraftContentModelDto {
  devices: DraftContentDeviceDto[]
  connections: DraftContentConnectionDto[]
}

/** 草稿内容文档(初始骨架见 backend project/content.py: schema_version, model, calc_config 等)。 */
export interface DraftContentDto {
  model: DraftContentModelDto
  task_working_inputs?: Record<string, unknown> | null
  system_equations?: Record<string, unknown>
  outputs?: Record<string, unknown>
  [key: string]: unknown
}

/** 视图草稿(draft_to_dict + 内容文档)。 */
export interface DraftViewDto {
  id: number
  project_id: number
  revision: number
  content_object_id: number
  is_current: boolean
  updated_by: number
  updated_at: string
  created_at: string
  content: DraftContentDto
}

/** 项目视图响应: 精确 {project, draft, versions, my_role}(versions 由版本特性消费, 此处不消费)。 */
export interface ProjectViewResponseDto {
  project: ProjectDto
  draft: DraftViewDto
  my_role: unknown
}

// ---------------------------------------------------------------------------
// 草稿语义命令(项目业务协议, 各家族共用传输)
// ---------------------------------------------------------------------------

/** 草稿命令(与后端 update_draft 命令形态同形: id/project_id/session/unit/type/payload)。 */
export interface DraftCommandDto {
  id: string
  project_id: number
  session: string
  unit: string
  type: string
  payload: Record<string, unknown>
}

/** 草稿命令调用方载荷(业务 type + payload; id/unit 由传输层构造)。 */
export interface DraftCommandInput {
  type: string
  payload: Record<string, unknown>
}

/** 单条草稿命令执行结果。 */
export interface DraftCommandResultDto {
  command_id?: string
  status?: string
  revision?: number
  result?: Record<string, unknown>
}

/** PUT draft 响应: {revision, results?}(后端恒返新修订号, 缺席即抛错, 不回显期望值)。 */
export interface DraftUpdateResponseDto {
  revision: number
  results?: DraftCommandResultDto[]
}

/** 角色提升(列表/视图行内 my_role → role; 非 owner 字符串原样保留由调用方判定)。 */
export function roleOf(myRole: unknown): ProjectRole | undefined {
  return (myRole as ProjectRole) ?? undefined
}
