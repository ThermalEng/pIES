/**
 * 数据集 feature 请求(传输层实现, 经 shared/http 直调)。
 *
 * 成功正文按 contracts 具名键直接消费后交 mappers 映射; 畸形体自然抛错可见。
 * 数据集版本是否被项目使用由模型设备实例的显式引用决定，不再存在项目级手动绑定命令。
 */

import { ApiError } from '../../types'
import type {
  Dataset,
  DatasetGenerationStatus,
  DatasetVersion,
  Diagnostic,
  GeneratorRecipe,
  PageResult,
} from '../../types'
import type { DatasetUploadInput } from '../../types'
import { request, requestBlob } from '../../shared/http'
import type {
  DatasetCreateResponseDto,
  DatasetDetailResponseDto,
  DatasetRegenerationStatusDto,
  DatasetRegenerationTriggerResponseDto,
  DatasetsListResponseDto,
  DatasetUploadResponseDto,
} from './contracts'
import { datasetVersionFromServer } from './mappers'

/** 数据集上传明细输入(与旧聚合器 DatasetUploadDetailedInput 同形)。 */
export interface DatasetUploadDetailedInput extends DatasetUploadInput {
  /** 分辨率说明(如 '1h'、'15min'),对齐 dataset_versions.resolution。 */
  resolution?: string
  /** 本版本许可证或授权信息。 */
  license?: string
  conversion_note?: string
}

/** 数据集列表(项目 ID 必填; 精确 {datasets: [{dataset, latest_version, generation_status}]} 信封)。 */
export async function listDatasets(params: {
  project_id: number
  status?: string
  cursor?: string
  limit?: number
}): Promise<PageResult<Dataset>> {
  const projectId = params.project_id
  const body = await request<DatasetsListResponseDto>(`/projects/${projectId}/datasets`)
  const entries = body.datasets
  return {
    items: entries.map((e) => ({
      ...e.dataset,
      generation_status: e.generation_status ?? (e.dataset.generator_recipe ? 'not_generated' : 'source'),
    })),
    next_cursor: null,
    limit: entries.length,
  }
}

export interface DatasetListItemWithMeta {
  dataset: Dataset
  latest_version: DatasetVersion | null
  generation_status: DatasetGenerationStatus
}

/** 读取项目数据集列表及最新版本摘要与实时 generation_status。 */
export async function listDatasetsWithMeta(projectId: number): Promise<DatasetListItemWithMeta[]> {
  const body = await request<DatasetsListResponseDto>(`/projects/${projectId}/datasets`)
  return body.datasets.map((entry) => {
    const status: DatasetGenerationStatus =
      entry.generation_status ?? (entry.dataset.generator_recipe ? 'not_generated' : 'source')
    return {
      dataset: { ...entry.dataset, generation_status: status },
      latest_version: entry.latest_version ? datasetVersionFromServer(entry.latest_version) : null,
      generation_status: status,
    }
  })
}

/** 数据集模板下载(后端模板失败不得本地回退伪成功, 由调用方显错)。 */
export async function downloadTemplate(resolution: string, kind: 'device' | 'price'): Promise<Blob> {
  return requestBlob(`/datasets/template?${new URLSearchParams({ resolution, kind })}`)
}

/**
 * 数据集上传(两步: 创建元数据 → 上传版本)。
 * 后端拆分为「创建数据集元数据」+「上传版本(multipart)」; project_id 缺席即 400。
 */
export async function uploadDataset(
  input: DatasetUploadDetailedInput,
): Promise<DatasetVersion & { diagnostics?: Diagnostic[] }> {
  const projectId = input.project_id
  if (projectId === undefined || projectId === null) {
    throw new ApiError(400, null, 'ies.error.unknown')
  }
  // 1) 创建数据集元数据
  const created = await request<DatasetCreateResponseDto>(`/projects/${projectId}/datasets`, {
    method: 'POST',
    body: {
      name: input.name,
      description: input.description ?? null,
      source_category: 'user_upload',
      license: input.license ?? null,
    },
  })
  const datasetId = created.dataset.id
  // 2) 上传自描述 step 序列
  const formData = new FormData()
  formData.append('file', input.file)
  formData.append('resolution', input.resolution ?? '1h')
  formData.append(
    'meta',
    JSON.stringify({
      source_category: 'user_upload',
      // 空许可证省略(后端 meta 白名单要求 license 为字符串, 显式 null 会阻断)
      ...(input.license ? { license: input.license } : {}),
      ...(input.conversion_note ? { provenance: { conversion_note: input.conversion_note } } : {}),
      created_reason: 'upload',
    }),
  )
  const uploaded = await request<DatasetUploadResponseDto>(
    `/projects/${projectId}/datasets/${datasetId}/versions`,
    {
      method: 'POST',
      formData,
      timeoutMs: 0,
    },
  )
  const version = datasetVersionFromServer(uploaded.dataset_version)
  const diagnostics = uploaded.diagnostics ?? []
  return { ...version, diagnostics }
}

/** 数据集版本列表(精确 {dataset, versions} 信封; 畸形体自然抛错)。 */
export async function listVersions(projectId: number, id: number): Promise<DatasetVersion[]> {
  const body = await request<DatasetDetailResponseDto>(`/projects/${projectId}/datasets/${id}`)
  return body.versions.map(datasetVersionFromServer)
}

/** 创建数据生成器数据集（仅存配方，不立即执行容器生成）。 */
export async function createGeneratorDataset(
  projectId: number,
  input: { name: string; description?: string | null; generator_recipe: GeneratorRecipe },
): Promise<Dataset> {
  const body = await request<DatasetCreateResponseDto>(`/projects/${projectId}/datasets`, {
    method: 'POST',
    body: {
      name: input.name,
      description: input.description ?? null,
      generator_recipe: input.generator_recipe,
    },
  })
  return { ...body.dataset, generation_status: 'not_generated' }
}

/** 更新数据生成器数据集的配方（含后端 DAG 反环与量纲校验）。 */
export async function updateGeneratorRecipe(
  projectId: number,
  datasetId: number,
  generatorRecipe: GeneratorRecipe,
): Promise<Dataset> {
  const body = await request<DatasetCreateResponseDto>(
    `/projects/${projectId}/datasets/${datasetId}/generator-recipe`,
    {
      method: 'PUT',
      body: { generator_recipe: generatorRecipe },
    },
  )
  return body.dataset
}

/** 删除数据集（被下游生成器配方引用时后端返回 409 DATA-DAG-002）。 */
export async function deleteDataset(projectId: number, datasetId: number): Promise<void> {
  await request<void>(`/projects/${projectId}/datasets/${datasetId}`, {
    method: 'DELETE',
  })
}

/** 触发项目全部数据生成器数据集的整体拓扑重新生成（202 Accepted）。 */
export async function regenerateDatasets(
  projectId: number,
): Promise<DatasetRegenerationTriggerResponseDto> {
  return request<DatasetRegenerationTriggerResponseDto>(
    `/projects/${projectId}/datasets/regenerate`,
    { method: 'POST' },
  )
}

/** 查询项目数据集整体重新生成任务状态与各数据集实时过期状态。 */
export async function getDatasetRegenerationStatus(
  projectId: number,
): Promise<DatasetRegenerationStatusDto> {
  return request<DatasetRegenerationStatusDto>(`/projects/${projectId}/datasets/regeneration`)
}

/** 从已登记设备原型包导入候选种子 CSV 到当前项目数据集。 */
export async function importProjectSeedDataset(
  projectId: number,
  input: { artifact_id: number; seed_path: string },
): Promise<DatasetVersion> {
  const body = await request<DatasetUploadResponseDto>(`/projects/${projectId}/datasets/import-seed`, {
    method: 'POST',
    body: input,
  })
  return datasetVersionFromServer(body.dataset_version)
}

export interface DatasetProfileResponse {
  columns: string[]
  column?: string
  profile: {
    unit: string
    summary: Record<string, number>
    monthly: { month: string; value: number }[]
    monthly_unit: string
    day_profile: number[]
    values: number[]
    row_count: number
    start_step: number
  } | null
}

export function datasetProfile(
  projectId: number, id: number, versionNo: number,
  opts: { column: string; window: string; start: string },
) {
  const query = new URLSearchParams({ window: opts.window })
  if (opts.column) query.set('column', opts.column)
  if (opts.start) query.set('start', opts.start)
  return request<DatasetProfileResponse>(`/projects/${projectId}/datasets/${id}/versions/${versionNo}/profile?${query}`)
}
