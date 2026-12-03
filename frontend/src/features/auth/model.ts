/**
 * 认证 feature 前端领域模型。
 */

import type { User, UserStatus } from '../../types'

export type { User, UserStatus }

/** 登录结果(与后端 AuthResponse 对齐)。 */
export interface LoginResult {
  token: string
  token_type: string
  user: User
}

/** 登录页公开设置。 */
export interface PublicAuthSettings {
  registration_enabled: boolean
}

export type McpTokenStatus = 'active' | 'expired' | 'revoked'

/** 专用 MCP 凭证前端模型。 */
export interface McpToken {
  id: number
  name: string
  token_prefix: string
  allow_task_submission: boolean
  status: McpTokenStatus
  created_at: string
  expires_at: string | null
  revoked_at: string | null
}

/** 签发 MCP 凭证结果（含一次性明文）。 */
export interface McpTokenCreateResult {
  token: McpToken
  plaintext_token: string
}
