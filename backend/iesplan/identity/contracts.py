"""身份域公开契约(用户/角色/授权/凭证/会话/设置，归属 identity)。

- 绝不携带密钥材料：无 secret_hash、无 session_token_hash；
  凭证只暴露元数据，token 只以哈希形态进入 repository（见 persistence.py）；
- 只含不可变值对象与领域错误；不导入 ORM、Session、services 或 application。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from iesplan.core.errors import AppError, ConflictError, NotFoundError

#: 用户名格式(小写字母/数字/下划线, 3-32 位)。身份域唯一权威:
#: 用户输入边界校验与 DDL 均引用此处, 不得各自复述字面量, 不得上提 core。
USERNAME_RE: str = "^[a-z0-9_]{3,32}$"
#: 邮箱格式。身份域唯一权威(用户输入边界校验与 DDL 引用)。
EMAIL_RE: str = r"^[^@\s]+@[^@\s]+$"


class UserNotFoundError(NotFoundError):
    """用户/角色/会话/设置不存在（沿用基类诊断码，不新增码）。"""


class IdentityConflictError(ConflictError):
    """身份唯一冲突或状态冲突（沿用基类诊断码，不新增码）。"""


@dataclass(frozen=True, slots=True)
class UserRecord:
    """用户账号公开视图（users 表；软删以 status 表达）。"""

    id: int
    username: str
    display_name: str
    email: str | None = None
    status: str = "active"
    locale: str = "zh-CN"
    timezone: str = "Asia/Shanghai"
    fixed_utc_offset_minutes: int = 480
    credential_version: int = 0
    is_system: bool = False
    public_namespace: str | None = None
    last_login_at: str | None = None


@dataclass(frozen=True, slots=True)
class CredentialRecord:
    """凭证元数据（credentials 表；绝不含 secret_hash）。"""

    id: int
    user_id: int
    credential_type: str
    algorithm: str | None = None
    requires_change: bool = True
    expires_at: str | None = None
    revoked_at: str | None = None


@dataclass(frozen=True, slots=True)
class RoleRecord:
    """全局角色（roles 表公开视图）。"""

    id: int
    code: str
    name: str
    description: str | None = None
    is_system: bool = False


@dataclass(frozen=True, slots=True)
class UserRoleRecord:
    """用户-角色授权行（user_roles 表公开视图，追加式历史）。"""

    id: int
    user_id: int
    role_id: int
    granted_by: int
    revoked_at: str | None = None
    revoked_by: int | None = None


@dataclass(frozen=True, slots=True)
class WindowSessionRecord:
    """浏览器会话公开视图（window_sessions 表；绝不含 token 哈希）。"""

    id: int
    user_id: int
    status: str
    credential_version_at_issue: int
    expires_at: str | None = None
    revoked_at: str | None = None
    revoked_by: int | None = None


@dataclass(frozen=True, slots=True)
class McpTokenRecord:
    """专用 MCP 凭证公开视图（mcp_tokens 表；绝不含 token 哈希或明文）。"""

    id: int
    user_id: int
    name: str
    token_prefix: str
    allow_task_submission: bool
    credential_version_at_issue: int
    created_at: str
    expires_at: str | None = None
    revoked_at: str | None = None
    revoked_by: int | None = None


@dataclass(frozen=True, slots=True)
class AppSettingRecord:
    """应用级键值设置（app_settings 表公开视图）。"""

    key: str
    value: dict[str, Any]
    updated_by: int | None = None


#: 用户状态取值唯一权威(users.status; 应用层与 persistence 经此复用, 不各自写字面量)。
USER_STATUS_ACTIVE = "active"
USER_STATUS_DISABLED = "disabled"

#: 会话状态取值唯一权威(window_sessions.status)。
SESSION_STATUS_ACTIVE = "active"
SESSION_STATUS_REVOKED = "revoked"
SESSION_STATUS_EXPIRED = "expired"

#: 专用 MCP 凭证前缀与计算态枚举(mcp_tokens 域唯一权威)。
MCP_TOKEN_PREFIX = "pies_mcp_"
MCP_TOKEN_STATUS_ACTIVE = "active"
MCP_TOKEN_STATUS_REVOKED = "revoked"
MCP_TOKEN_STATUS_EXPIRED = "expired"


# ---------------------------------------------------------------------------
# 认证业务异常(message_key 前缀 ies.diag.auth.*; http_status 供全局处理器映射)
#
# 身份错误归 identity 域所有(后端解耦 Wave 3-A: 由 application.identity 搬入,
# 行为与诊断码不变; 应用层经本模块或应用门面复用, 不重定义)。
# ---------------------------------------------------------------------------


class AuthError(AppError):
    """认证/授权错误基类: 默认 401。"""

    http_status = 401
    code = "AUTH-REQ-001"
    message_key = "ies.diag.auth.required"


class AuthRequiredError(AuthError):
    """缺少窗口凭证。"""

    code = "AUTH-REQ-001"
    message_key = "ies.diag.auth.required"


class SessionInvalidError(AuthError):
    """窗口凭证无效(未找到/过期/已撤销/凭证版本不匹配)。"""

    code = "AUTH-SESS-001"
    message_key = "ies.diag.auth.session_invalid"


class LoginFailedError(AuthError):
    """登录失败(统一文案: 不区分用户不存在/密码错误/账号停用)。"""

    code = "AUTH-LOGIN-001"
    message_key = "ies.diag.auth.login_failed"


class UserDisabledError(AuthError):
    """账号停用(403)。"""

    http_status = 403
    code = "AUTH-USER-001"
    message_key = "ies.diag.auth.user_disabled"


class WeakPasswordError(AuthError):
    """新密码强度不足(400)。"""

    http_status = 400
    code = "AUTH-PWD-002"
    message_key = "ies.diag.auth.weak_password"


class BadOldPasswordError(AuthError):
    """旧密码不正确(400)。"""

    http_status = 400
    code = "AUTH-PWD-001"
    message_key = "ies.diag.auth.bad_old_password"


class SamePasswordError(AuthError):
    """新旧密码相同(400)。"""

    http_status = 400
    code = "AUTH-PWD-003"
    message_key = "ies.diag.auth.same_password"


class RegistrationDisabledError(AuthError):
    """自助注册未开启(403)。"""

    http_status = 403
    code = "AUTH-REG-001"
    message_key = "ies.diag.auth.registration_disabled"


class BadRequestError(AuthError):
    """请求参数非法(400)。"""

    http_status = 400
    code = "AUTH-BAD-001"
    message_key = "ies.diag.auth.bad_request"


class McpTokenInvalidError(AuthError):
    """MCP 凭证缺失、无效、已过期、已撤销或所属账号/凭证版本已失效(401)。"""

    http_status = 401
    code = "AUTH-MCP-001"
    message_key = "ies.diag.auth.mcp_token_invalid"


class McpTokenScopeError(AuthError):
    """MCP 凭证未开启对应能力授权(403)。"""

    http_status = 403
    code = "PERM-MCP-001"
    message_key = "ies.diag.auth.mcp_scope_denied"
