"""身份域公开门面（用户/角色/授权/凭证/会话/设置，归属 identity）。

外部只允许经本门面消费 contract、repository 协议与 repository 实现函数；
不得导入 `iesplan.models`、services 或其他域的内部模块。
本门面不导出任何密钥材料（无 secret_hash/token 明文）。
"""

from __future__ import annotations

import logging
import re
from datetime import UTC, datetime, timedelta
from typing import Any, Final

from sqlalchemy.orm import Session

from iesplan.config import settings
from iesplan.core.namespace import generate_namespace
from iesplan.core.security import check_password_strength
from iesplan.identity import persistence as _persistence  # noqa: F401 - 注册本域 ORM metadata
from iesplan.identity.contracts import (
    EMAIL_RE,
    MCP_TOKEN_PREFIX,
    MCP_TOKEN_STATUS_ACTIVE,
    MCP_TOKEN_STATUS_EXPIRED,
    MCP_TOKEN_STATUS_REVOKED,
    SESSION_STATUS_ACTIVE,
    SESSION_STATUS_EXPIRED,
    SESSION_STATUS_REVOKED,
    USER_STATUS_ACTIVE,
    USER_STATUS_DISABLED,
    USERNAME_RE,
    AppSettingRecord,
    AuthError,
    AuthRequiredError,
    BadOldPasswordError,
    BadRequestError,
    CredentialRecord,
    IdentityConflictError,
    LoginFailedError,
    McpTokenInvalidError,
    McpTokenRecord,
    McpTokenScopeError,
    RegistrationDisabledError,
    RoleRecord,
    SamePasswordError,
    SessionInvalidError,
    UserDisabledError,
    UserNotFoundError,
    UserRecord,
    UserRoleRecord,
    WeakPasswordError,
    WindowSessionRecord,
)

#: persistence 延迟导出名: 本包 __init__ 不得在导入期装载 persistence
_PERSISTENCE_EXPORTS: frozenset[str] = frozenset({
    "active_credentials_by_user",
    "add_credential",
    "bump_credential_version",
    "create_mcp_token",
    "create_session",
    "create_user",
    "ensure_role",
    "expire_sessions",
    "extend_session",
    "get_active_credential",
    "get_active_password_auth",
    "get_app_setting",
    "get_mcp_token",
    "get_mcp_token_by_hash",
    "get_session",
    "get_session_by_token_hash",
    "get_user",
    "get_user_by_namespace",
    "get_user_by_email",
    "get_user_by_username",
    "grant_role",
    "list_active_sessions",
    "list_mcp_tokens",
    "list_users",
    "revoke_all_user_mcp_tokens",
    "revoke_credentials",
    "revoke_mcp_token",
    "revoke_role",
    "roles_by_user",
    "set_app_setting",
    "set_public_namespace",
    "set_session_status",
    "set_user_status",
    "touch_login",
    "user_roles",
    "IMMUTABLE_TABLES",
})


def __getattr__(name: str) -> Any:
    """延迟导出 persistence 函数(首次访问时装载, 打破 models 初始化循环)。"""
    if name in _PERSISTENCE_EXPORTS:
        from iesplan.identity import persistence
        return getattr(persistence, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = [
    "AppSettingRecord",
    "AuthError",
    "AuthRequiredError",
    "BadOldPasswordError",
    "BadRequestError",
    "CredentialRecord",
    "IdentityConflictError",
    "LoginFailedError",
    "MCP_TOKEN_PREFIX",
    "MCP_TOKEN_STATUS_ACTIVE",
    "MCP_TOKEN_STATUS_EXPIRED",
    "MCP_TOKEN_STATUS_REVOKED",
    "McpTokenInvalidError",
    "McpTokenRecord",
    "McpTokenScopeError",
    "ROLE_ADMIN",
    "ROLE_ENGINEER",
    "RegistrationDisabledError",
    "RoleRecord",
    "SESSION_STATUS_ACTIVE",
    "SESSION_STATUS_EXPIRED",
    "SESSION_STATUS_REVOKED",
    "SamePasswordError",
    "SessionInvalidError",
    "USER_STATUS_ACTIVE",
    "USER_STATUS_DISABLED",
    "UserDisabledError",
    "UserNotFoundError",
    "UserRecord",
    "UserRoleRecord",
    "WeakPasswordError",
    "WindowSessionRecord",
    "active_credentials_by_user",
    "add_credential",
    "allocate_public_namespace",
    "bump_credential_version",
    "create_mcp_token",
    "create_session",
    "create_user",
    "ensure_role",
    "expire_sessions",
    "extend_session",
    "get_active_credential",
    "get_active_password_auth",
    "get_app_setting",
    "get_mcp_token",
    "get_mcp_token_by_hash",
    "get_session",
    "get_session_by_token_hash",
    "get_user",
    "get_user_by_namespace",
    "get_user_by_email",
    "get_user_by_username",
    "grant_role",
    "list_active_sessions",
    "list_mcp_tokens",
    "list_users",
    "login_block_reason",
    "new_session_expiry",
    "revoke_all_user_mcp_tokens",
    "revoke_credentials",
    "revoke_mcp_token",
    "revoke_role",
    "roles_by_user",
    "set_app_setting",
    "set_public_namespace",
    "set_session_status",
    "set_user_status",
    "touch_login",
    "user_roles",
    "validate_email",
    "validate_new_password",
    "validate_username",
    "IMMUTABLE_TABLES",
]

logger = logging.getLogger(__name__)


def allocate_public_namespace(_db: Session | None = None) -> str:
    """为新账号分配公开命名空间(60-bit CSPRNG, 唯一约束兜底)。"""
    return generate_namespace()


# ---------------------------------------------------------------------------
# 输入规则(用户名/邮箱/密码; 唯一权威, 应用层经此复用)
# ---------------------------------------------------------------------------

#: 内置角色(管理员、工程师; 宪法 §16 + 领域模型 §身份、权限和审计)
ROLE_ADMIN: Final[str] = "admin"
ROLE_ENGINEER: Final[str] = "engineer"


def validate_username(username: str) -> str:
    """用户名输入规则: 去空格转小写后须匹配 ^[a-z0-9_]{3,32}$(identity.contracts 权威)。

    不满足抛 BadRequestError(AUTH-USER-003); 返回规范化后的用户名。
    """
    username = (username or "").strip().lower()
    if not re.fullmatch(USERNAME_RE, username):
        raise BadRequestError(
            "",
            code="AUTH-USER-003",
            message_key="ies.diag.auth.username_invalid",
            params={"username": username, "pattern": USERNAME_RE},
        )
    return username


def validate_email(email: str | None) -> str | None:
    """邮箱输入规则: 去空格转小写后须匹配邮箱格式(identity.contracts 权威)。

    为空(None/空串)保持原样返回(调用方按可选字段处理); 非法抛
    BadRequestError(AUTH-USER-004)。
    """
    if not email:
        return email
    email = email.strip().lower()
    if not re.fullmatch(EMAIL_RE, email):
        raise BadRequestError(
            "",
            code="AUTH-USER-004",
            message_key="ies.diag.auth.email_invalid",
            params={"email": email},
        )
    return email


def validate_new_password(password: str) -> tuple[bool, str]:
    """新密码规则: 强度规则(core.security) + bcrypt 72 字节上限, 返回 (ok, reason)。"""
    ok, reason = check_password_strength(password)
    if ok and len(password.encode("utf-8")) > 72:
        return False, "密码过长(UTF-8 编码后不能超过 72 字节)"
    return ok, reason


# ---------------------------------------------------------------------------
# 会话与账号状态规则(唯一权威; 应用层编排经此判定, 状态写入与事务归调用方)
# ---------------------------------------------------------------------------


def new_session_expiry(now: datetime | None = None) -> datetime:
    """按配置的会话 TTL 计算过期时刻(会话存续规则归 identity)。"""
    return (now or datetime.now(UTC)) + timedelta(minutes=settings.session_ttl_minutes)


def login_block_reason(user: UserRecord) -> str | None:
    """账号状态门禁: 停用返回 "user_disabled", 系统账号返回 "system_account"。

    可登录返回 None。判定顺序与旧应用层一致(先状态, 后系统账号)。
    """
    if user.status != USER_STATUS_ACTIVE:
        return "user_disabled"
    if user.is_system:
        return "system_account"
    return None
