/**
 * 认证 feature 前后端契约(与后端 HTTP JSON 字段一一对应, snake_case)。
 *
 * 端点(与后端 iesplan/api/auth.py 一致):
 *   POST /api/auth/login            登录 → AuthResponse
 *   POST /api/auth/logout           登出 → {ok: true}
 *   POST /api/auth/change-password  修改密码 → {ok: true, message_key: string}
 *   POST /api/auth/refresh          会话续期 → {ok: true, expires_at: string}
 *   GET  /api/auth/me               当前用户 → UserOut
 *   POST /api/auth/register         自助注册 → UserOut
 *   GET  /api/auth/public-settings  公开设置(无需认证) → PublicSettings
 */

/** 后端 UserOut DTO(普通用户响应语义, 不含任何敏感/虚构字段)。 */
export interface UserOutDto {
  id: number
  username: string
  display_name: string
  role: string
  status: string
  force_password_change: boolean
  credential_version: number
  last_login_at: string | null
}

/** 登录请求体(POST /api/auth/login)。 */
export interface LoginRequestDto {
  username: string
  password: string
  device?: string
}

/** 登录响应 DTO(AuthResponse)。 */
export interface AuthResponseDto {
  token: string
  token_type: string
  user: UserOutDto
}

/** 登出响应 DTO(POST /api/auth/logout)。 */
export interface LogoutResponseDto {
  ok: boolean
}

/** 用户活动续期；Cookie 由服务端同步刷新，过期会话返回 401。 */
export interface RefreshResponseDto {
  ok: boolean
  expires_at: string
}

/** 修改密码请求体(POST /api/auth/change-password)。 */
export interface ChangePasswordRequestDto {
  old_password: string
  new_password: string
}

/** 修改密码响应 DTO。 */
export interface ChangePasswordResponseDto {
  ok: boolean
  message_key: string
}

/** 自助注册请求体(POST /api/auth/register)。 */
export interface RegisterRequestDto {
  username: string
  password: string
  display_name?: string | null
  email?: string | null
}

/** 公开设置响应 DTO(GET /api/auth/public-settings)。 */
export interface PublicSettingsDto {
  registration_enabled: boolean
}

/** MCP 专用凭证公开 DTO（不含哈希与明文）。 */
export interface McpTokenDto {
  id: number
  name: string
  token_prefix: string
  allow_task_submission: boolean
  status: string
  created_at: string
  expires_at: string | null
  revoked_at: string | null
}

/** 列出当前用户 MCP 凭证响应 DTO（GET /api/auth/mcp-tokens）。 */
export interface McpTokensListResponseDto {
  items: McpTokenDto[]
  total: number
}

/** 签发 MCP 凭证请求 DTO（POST /api/auth/mcp-tokens）。 */
export interface McpTokenCreateRequestDto {
  name: string
  expires_in_days: number | null
  allow_task_submission: boolean
}

/** 签发 MCP 凭证响应 DTO（plaintext_token 仅本次返回一次）。 */
export interface McpTokenCreateResponseDto {
  token: McpTokenDto
  plaintext_token: string
}

/** 撤销 MCP 凭证响应 DTO（POST /api/auth/mcp-tokens/{id}/revoke）。 */
export interface McpTokenRevokeResponseDto {
  token: McpTokenDto
}
