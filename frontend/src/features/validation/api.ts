/**
 * 校验 feature 请求(传输层实现, 供页面与应用用例调用)。
 *
 * 成功正文按 contracts 具名键直接消费后交 mappers 映射; 畸形体自然抛错
 * 可见。预检消费服务端当前草稿，本层只提交项目 ID。
 */

import type { ValidationResult } from '../../types'
import { request } from '../../shared/http'
import type { ValidationRunResponseDto } from './contracts'
import { validationResultFromServer } from './mappers'

/** 运行完整预检(报告含 status/blocks_submit/diagnostics)。 */
export async function runValidation(projectId: number): Promise<ValidationResult> {
  const body = await request<ValidationRunResponseDto>(`/projects/${projectId}/validation/run`, { method: 'POST' })
  return validationResultFromServer(body)
}
