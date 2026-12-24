/**
 * 建模 feature API 客户端（1.9.0 Copy-on-Drop + 自包含节点编辑 + 另存到设备库）。
 */

import { putDraftCommands } from '../projects'
import type { DraftCommandResultDto, ProjectViewResponseDto } from '../projects'
import type { LocalArtifactDto } from '../customization'
import { runValidation } from '../validation'
import { request } from '../../shared/http'
import type {
  ConnectionInput,
  DeviceEconomics,
  DeviceInput,
  DeviceKind,
  DraftModelSection,
  SourcePrototypeRef,
  ValidationResult,
} from '../../types'
import type {
  ClonePrototypePayloadDto,
  QuoteMatchInfoDto,
  SaveDeviceToLibraryRequestDto,
  TaxCategoryRemappingDto,
  UnboundSeedNoticeDto,
} from './contracts'
import { connectionName, modelSectionFromView } from './mappers'

/** 读项目视图草稿内容 model 节(1.9.0 自包含节点与名键连接, 附带草稿与生效财务修订号)。 */
export async function getModel(
  projectId: number,
): Promise<{ revision: number; model: DraftModelSection; effectiveFinanceRevision: number | null }> {
  const body = await request<ProjectViewResponseDto>(`/projects/${projectId}`)
  return modelSectionFromView(body)
}

/** 发送模型语义命令。 */
export async function sendCommands(
  projectId: number,
  commands: Array<{ type: string; payload: Record<string, unknown> }>,
): Promise<{ revision: number; results?: DraftCommandResultDto[] }> {
  return putDraftCommands(projectId, commands)
}

/** Copy-on-Drop: 从本地设备库原型克隆自包含节点到项目草稿（model.clone_prototype）。 */
export async function clonePrototype(
  projectId: number,
  input: {
    artifactId?: number
    prototypeId?: string
    name: string
    assetOrigin?: DeviceKind
    position?: { x: number; y: number }
    economics?: DeviceEconomics
  },
): Promise<{
  revision: number
  deviceName: string
  sourcePrototype: SourcePrototypeRef | null
  unboundNotices: UnboundSeedNoticeDto[]
  quoteMatch: QuoteMatchInfoDto | null
  taxCategoryRemappings: TaxCategoryRemappingDto[]
}> {
  const payload: ClonePrototypePayloadDto = {
    name: input.name,
    ...(input.artifactId !== undefined ? { artifact_id: input.artifactId } : {}),
    ...(input.prototypeId !== undefined ? { prototype_id: input.prototypeId } : {}),
    ...(input.assetOrigin !== undefined ? { asset_origin: input.assetOrigin } : {}),
    ...(input.position !== undefined ? { position: input.position } : {}),
    ...(input.economics !== undefined ? { economics: input.economics } : {}),
  }
  const { revision, results } = await sendCommands(projectId, [
    { type: 'model.clone_prototype', payload: payload as unknown as Record<string, unknown> },
  ])
  const cmdResult = results?.[0]?.result ?? {}
  const notices = Array.isArray(cmdResult.unbound_notices)
    ? (cmdResult.unbound_notices as UnboundSeedNoticeDto[])
    : []
  const remappings = Array.isArray(cmdResult.tax_category_remappings)
    ? (cmdResult.tax_category_remappings as TaxCategoryRemappingDto[])
    : []
  const quoteMatch =
    cmdResult.quote_match && typeof cmdResult.quote_match === 'object'
      ? (cmdResult.quote_match as QuoteMatchInfoDto)
      : null
  const sourceProto =
    cmdResult.source_prototype && typeof cmdResult.source_prototype === 'object'
      ? (cmdResult.source_prototype as SourcePrototypeRef)
      : null
  const deviceName = typeof cmdResult.device === 'string' && cmdResult.device ? cmdResult.device : input.name
  return { revision, deviceName, sourcePrototype: sourceProto, unboundNotices: notices, quoteMatch, taxCategoryRemappings: remappings }
}

/** 画布节点深拷贝（model.duplicate_device）。 */
export async function duplicateDevice(
  projectId: number,
  input: {
    sourceName: string
    name: string
    position?: { x: number; y: number }
  },
): Promise<{ revision: number }> {
  return sendCommands(projectId, [
    {
      type: 'model.duplicate_device',
      payload: {
        source_name: input.sourceName,
        name: input.name,
        ...(input.position !== undefined ? { position: input.position } : {}),
      },
    },
  ])
}

/** 设备原地改名（model.rename_device）。 */
export async function renameDevice(
  projectId: number,
  name: string,
  newName: string,
): Promise<{ revision: number }> {
  return sendCommands(projectId, [
    { type: 'model.rename_device', payload: { name, new_name: newName } },
  ])
}

/** 新增/更新自包含设备实例(model.upsert_device)。 */
export async function upsertDevice(
  projectId: number,
  input: Partial<DeviceInput> & { name: string },
): Promise<{ revision: number }> {
  const payload: Record<string, unknown> = { name: input.name }
  if (input.asset_origin !== undefined) payload.asset_origin = input.asset_origin
  else if (input.kind !== undefined) payload.asset_origin = input.kind
  if (input.names !== undefined) payload.names = input.names
  if (input.source_prototype !== undefined) payload.source_prototype = input.source_prototype
  if (input.properties !== undefined) payload.properties = input.properties
  if (input.interfaces !== undefined) payload.interfaces = input.interfaces
  if (input.equations !== undefined) payload.equations = input.equations
  if (input.predefined_interfaces !== undefined) payload.predefined_interfaces = input.predefined_interfaces
  if (input.economics !== undefined) payload.economics = input.economics
  if (input.extensions !== undefined) payload.extensions = input.extensions
  if (input.position !== undefined) payload.position = input.position
  return sendCommands(projectId, [{ type: 'model.upsert_device', payload }])
}

/** 删除设备实例(model.remove_device)。 */
export async function removeDevice(projectId: number, name: string): Promise<{ revision: number }> {
  return sendCommands(projectId, [{ type: 'model.remove_device', payload: { name } }])
}

/** 新增/更新连接(model.upsert_connection; 缺省名与后端公式一致)。 */
export async function upsertConnection(
  projectId: number,
  input: ConnectionInput,
): Promise<{ revision: number; name: string }> {
  const name =
    input.name ?? connectionName(input.from_device, input.from_port, input.to_device, input.to_port)
  const { revision } = await sendCommands(projectId, [
    {
      type: 'model.upsert_connection',
      payload: {
        name,
        from_device: input.from_device,
        from_port: input.from_port,
        to_device: input.to_device,
        to_port: input.to_port,
      },
    },
  ])
  return { revision, name }
}

/** 删除连接(model.remove_connection)。 */
export async function removeConnection(projectId: number, name: string): Promise<{ revision: number }> {
  return sendCommands(projectId, [{ type: 'model.remove_connection', payload: { name } }])
}

/** 运行项目模型校验(复用 validation feature 公开能力)。 */
export async function validateModel(projectId: number): Promise<ValidationResult> {
  return runValidation(projectId)
}

/** 将项目画布自包含设备节点另存为我的设备库原型（POST /api/projects/{pid}/devices/{name}/save-to-library）。 */
export async function saveDeviceToLibrary(
  projectId: number,
  deviceName: string,
  body: SaveDeviceToLibraryRequestDto,
): Promise<LocalArtifactDto> {
  const payload: Record<string, unknown> = {
    slug: body.slug,
    category: body.category,
    tier: body.tier,
    tags: body.tags,
    include_economics: body.include_economics,
    include_seed_data: body.include_seed_data,
  }
  if (body.revision !== undefined) {
    payload.revision = body.revision
  }
  return request<LocalArtifactDto>(
    `/projects/${projectId}/devices/${encodeURIComponent(deviceName)}/save-to-library`,
    {
      method: 'POST',
      body: payload,
    },
  )
}
