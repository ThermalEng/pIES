/**
 * 认证 feature 纯映射函数(DTO → FrontendModel)。
 *
 * 规范:
 * - 纯函数, 不访问网络、会话存储或 React 状态;
 * - 不做多余猜测或虚构字段; 后端权威数据直接类型化消费。
 */

import type {
  AuthResponseDto,
  McpTokenDto,
  PublicSettingsDto,
  UserOutDto,
} from './contracts'
import type {
  LoginResult,
  McpToken,
  McpTokenStatus,
  PublicAuthSettings,
  User,
  UserStatus,
} from './model'

/** 后端 UserOut DTO → 前端 User 模型。 */
export function mapUserDtoToModel(dto: UserOutDto): User {
  return {
    id: dto.id,
    username: dto.username,
    display_name: dto.display_name,
    role: dto.role,
    status: dto.status as UserStatus,
    force_password_change: dto.force_password_change,
    credential_version: dto.credential_version,
    last_login_at: dto.last_login_at,
  }
}

/** 后端 AuthResponse DTO → 前端 LoginResult 模型。 */
export function mapAuthResponseDtoToModel(dto: AuthResponseDto): LoginResult {
  return {
    token: dto.token,
    token_type: dto.token_type,
    user: mapUserDtoToModel(dto.user),
  }
}

/** 后端 PublicSettings DTO → 前端 PublicAuthSettings 模型。 */
export function mapPublicSettingsDtoToModel(dto: PublicSettingsDto): PublicAuthSettings {
  return {
    registration_enabled: dto.registration_enabled,
  }
}

/** 后端 McpTokenDto → 前端 McpToken 模型。 */
export function mapMcpTokenDtoToModel(dto: McpTokenDto): McpToken {
  return {
    id: dto.id,
    name: dto.name,
    token_prefix: dto.token_prefix,
    allow_task_submission: dto.allow_task_submission,
    status: dto.status as McpTokenStatus,
    created_at: dto.created_at,
    expires_at: dto.expires_at,
    revoked_at: dto.revoked_at,
  }
}

/** 生成标准 Streamable HTTP MCP 客户端配置 JSON 片段。 */
export function buildMcpClientConfigJson(origin: string, plaintextToken: string): string {
  const base = origin.replace(/\/+$/, '')
  return JSON.stringify(
    {
      mcpServers: {
        pies: {
          type: 'http',
          url: `${base}/api/mcp`,
          headers: {
            Authorization: `Bearer ${plaintextToken}`,
          },
        },
      },
    },
    null,
    2,
  )
}
