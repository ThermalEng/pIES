/**
 * 项目 feature 纯 mapper: 后端项目 DTO → 前端领域模型。
 *
 * 纯函数, 不访问网络、缓存或 React 状态, 不导入 HTTP 层与聚合器。
 * 可信响应直接消费具名键; 列表/视图的既有缺席语义与旧聚合器实现一致
 * (搬迁, 不重设计); 畸形体自然抛错可见。
 * PUT draft 返回修订号直接消费后端返回的新修订号(见 api, 冲突由 409 表达)。
 */

import type {
  DatasetUsageRef,
  DraftDatasetUsage,
  Project,
  ProjectCloneInput,
  ProjectCreateInput,
  ProjectDraft,
  ProjectListParams,
} from '../../types'
import type {
  DraftContentDeviceDto,
  DraftViewDto,
  ProjectCloneRequestDto,
  ProjectCreateRequestDto,
  ProjectDto,
  ProjectListResponseDto,
  ProjectMutationResponseDto,
  ProjectViewResponseDto,
} from './contracts'
import { roleOf } from './contracts'

/** 列表信封 {projects} → 项目模型(行内 my_role 提升为 role)。 */
export function projectListFromServer(body: ProjectListResponseDto, params?: ProjectListParams): Project[] {
  void params
  return body.projects.map((p) => projectFromDto(p, p.my_role))
}

/** 项目主体 DTO → 前端 Project(草稿缺席时无 draft 键, 不猜测)。 */
export function projectFromDto(p: ProjectDto, myRole: unknown): Project {
  return {
    id: p.id,
    name: p.name,
    description: p.description,
    status: p.status,
    owner_id: p.owner_id,
    currency: p.currency,
    region: p.region ?? null,
    exchange_rates: p.exchange_rates ?? {},
    project_baseline: p.project_baseline,
    schema_version: p.schema_version,
    current_draft_id: p.current_draft_id,
    current_version_id: p.current_version_id,
    created_at: p.created_at,
    updated_at: p.updated_at,
    created_by: p.created_by,
    role: roleOf(myRole),
  }
}

/** 项目视图 {project, draft, my_role} → 前端 Project(含草稿摘要)。 */
export function projectFromView(body: ProjectViewResponseDto): Project {
  const out = projectFromDto(body.project, body.my_role)
  out.draft = draftFromView(body.draft)
  return out
}

/**
 * 从草稿模型设备收集全部显式数据集与价格序列引用（支持一份数据被多台设备/端口复用）。
 */
export function collectDraftDatasetUsage(
  devices: readonly DraftContentDeviceDto[] | null | undefined,
): DraftDatasetUsage {
  const byVersionId: Record<number, DatasetUsageRef[]> = {}
  const byPriceOid: Record<string, DatasetUsageRef[]> = {}
  const seenVersionKeys = new Set<string>()
  const seenPriceKeys = new Set<string>()

  for (const device of devices ?? []) {
    const devName = device?.name
    if (!devName) continue

    const predef = device.predefined_interfaces
    if (predef && typeof predef === 'object') {
      for (const [iface, raw] of Object.entries(predef)) {
        if (!raw || typeof raw !== 'object' || Array.isArray(raw)) continue
        const rec = raw as Record<string, unknown>
        const vid = rec.dataset_version_id
        if (typeof vid === 'number' && Number.isInteger(vid)) {
          const column = typeof rec.column === 'string' && rec.column.trim() ? rec.column.trim() : undefined
          const dedupeKey = `${vid}:${devName}.${iface}:${column ?? ''}`
          if (!seenVersionKeys.has(dedupeKey)) {
            seenVersionKeys.add(dedupeKey)
            ;(byVersionId[vid] ??= []).push({
              device: devName,
              target: iface,
              kind: 'device',
              ...(column ? { column } : {}),
            })
          }
        }
      }
    }

    const tariffs = device.economics?.energy_tariffs
    if (tariffs && typeof tariffs === 'object') {
      for (const [port, tariff] of Object.entries(tariffs)) {
        const pricing = tariff?.pricing
        if (!pricing || typeof pricing !== 'object') continue
        const refs: string[] = []
        if (pricing.kind === 'time_series' && typeof pricing.ref === 'string' && pricing.ref) {
          refs.push(pricing.ref)
        } else if (pricing.kind === 'monthly_daily' && pricing.months && typeof pricing.months === 'object') {
          for (const entry of Object.values(pricing.months)) {
            if (entry && typeof entry.ref === 'string' && entry.ref) refs.push(entry.ref)
          }
        }
        for (const oid of refs) {
          const dedupeKey = `${oid}:${devName}.${port}`
          if (!seenPriceKeys.has(dedupeKey)) {
            seenPriceKeys.add(dedupeKey)
            ;(byPriceOid[oid] ??= []).push({ device: devName, target: port, kind: 'price' })
          }
        }
      }
    }
  }
  return { byVersionId, byPriceOid }
}

/** 视图草稿 → 前端 ProjectDraft。 */
export function draftFromView(draft: DraftViewDto): ProjectDraft {
  const working = draft.content?.task_working_inputs ?? undefined
  const datasetUsage = collectDraftDatasetUsage(draft.content?.model?.devices)
  return {
    id: draft.id,
    project_id: draft.project_id,
    revision: draft.revision,
    content_object_id: draft.content_object_id,
    is_current: draft.is_current,
    updated_by: draft.updated_by,
    updated_at: draft.updated_at,
    created_at: draft.created_at,
    dataset_usage: datasetUsage,
    task_working_inputs: working,
    system_equations: draft.content.system_equations,
    outputs: draft.content.outputs,
  }
}

/** 创建输入 → 后端请求体(与后端 ProjectCreateRequest 同形)。 */
export function createRequestFromInput(input: ProjectCreateInput): ProjectCreateRequestDto {
  return {
    name: input.name,
    description: input.description ?? null,
    currency: input.currency,
    baseline_resolution: input.baseline_resolution,
    baseline_start_year: input.baseline_start_year,
    baseline_operation_years: input.baseline_operation_years,
    baseline_scenario_mode: input.baseline_scenario_mode,
    ...(input.region ? { region: input.region } : {}),
    ...(input.finance_template_id ? { finance_template_id: input.finance_template_id } : {}),
  }
}

/** 克隆输入 → 后端请求体(仅透传显式提供的字段)。 */
export function cloneRequestFromInput(input?: ProjectCloneInput): ProjectCloneRequestDto {
  const out: ProjectCloneRequestDto = {}
  if (input?.name !== undefined) out.name = input.name
  if (input?.description !== undefined) out.description = input.description
  return out
}

/**
 * 克隆弹窗提交载荷解析：
 * - 用户未修改默认预填名称时省略 name，交由后端 `_default_clone_name()`
 *   统一处理 200 字符截断与重名递增后缀；
 * - 用户显式修改名称时原样透传裁剪后的 name。
 */
export function resolveCloneSubmitInput(
  currentName: string,
  defaultPrefillName: string,
): ProjectCloneInput | undefined {
  const trimmed = currentName.trim()
  if (trimmed === defaultPrefillName.trim()) {
    return undefined
  }
  return { name: trimmed }
}

/** 创建/克隆/归档响应 {project, my_role} → 前端 Project。 */
export function projectFromMutation(res: ProjectMutationResponseDto): Project {
  return projectFromDto(res.project, res.my_role)
}
