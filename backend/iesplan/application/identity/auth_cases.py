"""身份端点级完整用例(application/identity.auth_cases)。

路由层不直接依赖 services、不提交/回滚事务、不直接导入 ORM。
本模块拥有身份业务顺序与事务: 端点级完整用例(登录/注册/用户列表/
账号状态变更/删除预告确认/安全设置/会话校验)全部在此,
API 只留请求 DTO、凭证提取/Cookie 传输与错误/响应映射。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from sqlalchemy.orm import Session

from iesplan import audit as audit_domain
from iesplan import identity as identity_domain
from iesplan import project as project_domain
from iesplan.application.identity.service import (
    as_utc,
    authenticate,
    create_user,
    create_window_session,
    deactivate_user,
    delete_user,
    expire_session,
    get_session_by_token,
    get_user_by_id,
    list_users,
    preview_user_delete,
    reactivate_user,
    registration_enabled,
    reset_password,
    revoke_session_after_credential_change,
    set_registration_enabled,
    utcnow,
)
from iesplan.application.identity.views import UserView, user_view, user_views
from iesplan.core.errors import NotFoundError
from iesplan.core.security import new_session_token, token_hash
from iesplan.identity.contracts import (
    MCP_TOKEN_PREFIX,
    MCP_TOKEN_STATUS_ACTIVE,
    MCP_TOKEN_STATUS_EXPIRED,
    MCP_TOKEN_STATUS_REVOKED,
    AuthRequiredError,
    BadRequestError,
    LoginFailedError,
    McpTokenInvalidError,
    McpTokenRecord,
    RegistrationDisabledError,
    SessionInvalidError,
    UserRecord,
    WindowSessionRecord,
)

__all__ = [
    "UserWithProjectCount",
    "create_mcp_token_case",
    "deactivate_user_case",
    "delete_user_case",
    "get_public_auth_settings",
    "get_security_settings",
    "get_user_view_case",
    "list_mcp_tokens_case",
    "list_users_case",
    "login_case",
    "preview_user_delete_case",
    "project_counts_by_owner",
    "reactivate_user_case",
    "register_case",
    "reset_password_case",
    "resolve_auth_context",
    "resolve_mcp_auth_context",
    "revoke_mcp_token_case",
    "update_security_settings",
]


def get_public_auth_settings(db: Session) -> bool:
    """登录页公开设置(注册开关)。"""
    return registration_enabled(db)


def project_counts_by_owner(db: Session, owner_ids: Sequence[int]) -> dict[int, int]:
    """项目数量 read model: owner_id → 未删除项目数(管理员用户列表消费)。"""
    return project_domain.count_projects_by_owner(db, owner_ids)


def update_security_settings(
    db: Session,
    *,
    enabled: bool,
    updated_by: int | None,
    ip: str | None = None,
    user_agent: str | None = None,
) -> bool:
    """更新安全设置: 自助注册开关持久化 + 关键变更审计, 单事务提交。"""
    _ = ip, user_agent
    set_registration_enabled(db, enabled, updated_by=updated_by)
    if updated_by is not None:
        audit_domain.append_entry(
            db,
            actor_id=updated_by,
            action="auth.settings_updated",
            entity_type="app_settings",
            entity_id=0,
            actor_type="admin",
            extra={"registration_enabled": enabled},
        )
    db.commit()
    return registration_enabled(db)


# ---------------------------------------------------------------------------
# 端点级完整用例(API 只留请求 DTO、凭证提取/Cookie 传输与错误/响应映射)
# ---------------------------------------------------------------------------


def resolve_auth_context(
    db: Session, *, token: str | None
) -> tuple[UserRecord, WindowSessionRecord]:
    """解析会话并检查账号、有效期及凭证版本(只读, 不写库；拒绝 MCP 专用凭证)。"""
    if not token:
        raise AuthRequiredError()
    if token.startswith(MCP_TOKEN_PREFIX):
        raise SessionInvalidError()
    session = get_session_by_token(db, token)
    if session is None:
        raise SessionInvalidError()
    now = utcnow()
    if session.status != "active":
        raise SessionInvalidError()
    expires_at = as_utc(session.expires_at)
    if expires_at is not None and expires_at <= now:
        expire_session(db, session.id)
        raise SessionInvalidError()
    user = get_user_by_id(db, session.user_id)
    if user is None or user.status != "active":
        raise SessionInvalidError()
    if session.credential_version_at_issue != user.credential_version:
        revoke_session_after_credential_change(db, session.id, user.id)
        raise SessionInvalidError()
    return user, session


def login_case(
    db: Session,
    *,
    username: str,
    password: str,
    device: str | None = None,
    ip: str | None = None,
    user_agent: str | None = None,
) -> tuple[UserView, str]:
    """验证密码并签发独立会话。"""
    user = authenticate(db, username, password, ip=ip, user_agent=user_agent, device=device)
    if user is None:
        raise LoginFailedError()
    _session, token = create_window_session(db, user)
    return user_view(db, user), token


def register_case(
    db: Session,
    *,
    username: str,
    password: str,
    display_name: str | None = None,
    email: str | None = None,
    ip: str | None = None,
    user_agent: str | None = None,
) -> UserView:
    """自助注册完整用例: 注册开关 → 仅创建 engineer 角色。

    开关关闭时抛 RegistrationDisabledError(语义与原路由一致)。
    返回身份展示视图(用例内一次组装, API 只做纯 DTO 映射)。
    """
    if not registration_enabled(db):
        raise RegistrationDisabledError()
    user = create_user(
        db,
        username,
        password,
        role="engineer",
        force_password_change=False,
        display_name=display_name,
        email=email,
        ip=ip,
        user_agent=user_agent,
    )
    return user_view(db, user)


@dataclass(frozen=True)
class UserWithProjectCount:
    """管理员用户列表行: 身份展示视图 + 其拥有的未删除项目数。"""

    view: UserView
    project_count: int = 0


def list_users_case(db: Session) -> list[UserWithProjectCount]:
    """用户列表完整用例: 全部用户(含停用, 一次批量组装视图) + 项目计数一次聚合。

    展示视图经 user_views 一次公开调用组装(禁 API 逐用户回调用例);
    数据库故障沿用统一错误处理(异常向上传播, 不转为 0)。
    API 只做 view→DTO 纯映射与 project_count 拼装。
    """
    users = list_users(db)
    counts = project_counts_by_owner(db, [u.id for u in users])
    views = user_views(db, users)
    return [
        UserWithProjectCount(view=view, project_count=counts.get(user.id, 0))
        for user, view in zip(users, views, strict=True)
    ]


def get_user_view_case(db: Session, *, user_id: int) -> UserView:
    """本人视图完整用例(/me): 目标预检 → 身份展示视图(认证依赖链已确权)。"""
    return user_view(db, _require_target(db, user_id))


def _require_target(db: Session, target_id: int) -> UserRecord:
    """账号管理目标预检: 不存在 → 404(语义与原路由一致)。"""
    target = get_user_by_id(db, target_id)
    if target is None:
        raise NotFoundError("", params={"object_type": "user", "id": target_id})
    return target


def reset_password_case(
    db: Session,
    *,
    admin: UserRecord,
    target_id: int,
    new_password: str,
    ip: str | None = None,
    user_agent: str | None = None,
) -> None:
    """管理员重置密码完整用例: 目标预检 → 签发临时密码(强制改密, 旧会话失效)。"""
    target = _require_target(db, target_id)
    reset_password(db, admin, target, new_password, ip=ip, user_agent=user_agent)


def deactivate_user_case(
    db: Session,
    *,
    admin: UserRecord,
    target_id: int,
    ip: str | None = None,
    user_agent: str | None = None,
) -> None:
    """停用用户完整用例: 目标预检 → 状态置 disabled, 全部会话立即失效。"""
    target = _require_target(db, target_id)
    deactivate_user(db, admin, target, ip=ip, user_agent=user_agent)


def reactivate_user_case(
    db: Session,
    *,
    admin: UserRecord,
    target_id: int,
    ip: str | None = None,
    user_agent: str | None = None,
) -> None:
    """重新启用用户完整用例: 目标预检 → 状态置 active。"""
    target = _require_target(db, target_id)
    reactivate_user(db, admin, target, ip=ip, user_agent=user_agent)


def preview_user_delete_case(
    db: Session, *, admin: UserRecord, target_id: int
) -> dict:
    """删除账号预告完整用例: 目标预检 → 受影响项目清单。"""
    target = _require_target(db, target_id)
    return preview_user_delete(db, admin, target)


def delete_user_case(
    db: Session,
    *,
    admin: UserRecord,
    target_id: int,
    ip: str | None = None,
    user_agent: str | None = None,
) -> dict:
    """删除账号完整用例: 目标预检 → 级联软删其项目。

    目标拥有的项目一并软删(不可恢复); 不能删除自己/系统账号。
    """
    target = _require_target(db, target_id)
    return delete_user(db, admin, target, ip=ip, user_agent=user_agent)


def get_security_settings(db: Session) -> dict:
    """读取安全设置完整用例: 自助注册开关(数据库权威值)。"""
    return {"registration_enabled": registration_enabled(db)}


# ---------------------------------------------------------------------------
# 专用 MCP 凭证用例(与浏览器窗口会话双向隔离; 鉴权全程只读不写库)
# ---------------------------------------------------------------------------


def _serialize_mcp_token(rec: McpTokenRecord, *, user: UserRecord) -> dict[str, Any]:
    now = utcnow()
    expires_at = as_utc(rec.expires_at)
    if (
        rec.revoked_at is not None
        or rec.credential_version_at_issue != user.credential_version
        or user.status != "active"
    ):
        status = MCP_TOKEN_STATUS_REVOKED
    elif expires_at is not None and expires_at <= now:
        status = MCP_TOKEN_STATUS_EXPIRED
    else:
        status = MCP_TOKEN_STATUS_ACTIVE
    return {
        "id": rec.id,
        "name": rec.name,
        "token_prefix": rec.token_prefix,
        "allow_task_submission": rec.allow_task_submission,
        "status": status,
        "created_at": rec.created_at,
        "expires_at": rec.expires_at,
        "revoked_at": rec.revoked_at,
    }


def resolve_mcp_auth_context(
    db: Session, *, token: str | None
) -> tuple[UserRecord, McpTokenRecord]:
    """解析并校验专用 MCP Bearer 凭证（纯只读不写库；拒绝窗口会话令牌）。"""
    if not token or not token.startswith(MCP_TOKEN_PREFIX):
        raise McpTokenInvalidError()
    rec = identity_domain.get_mcp_token_by_hash(db, token_hash(token))
    if rec is None or rec.revoked_at is not None:
        raise McpTokenInvalidError()
    expires_at = as_utc(rec.expires_at)
    if expires_at is not None and expires_at <= utcnow():
        raise McpTokenInvalidError()
    user = get_user_by_id(db, rec.user_id)
    if user is None or user.status != "active":
        raise McpTokenInvalidError()
    if rec.credential_version_at_issue != user.credential_version:
        raise McpTokenInvalidError()
    return user, rec


def list_mcp_tokens_case(db: Session, user: UserRecord) -> list[dict[str, Any]]:
    """列出当前用户的全部 MCP 凭证（不含哈希与明文）。"""
    rows = identity_domain.list_mcp_tokens(db, user.id)
    return [_serialize_mcp_token(row, user=user) for row in rows]


def create_mcp_token_case(
    db: Session,
    user: UserRecord,
    *,
    name: str,
    expires_in_days: int | None = 90,
    allow_task_submission: bool = False,
) -> tuple[dict[str, Any], str]:
    """签发专用命名 MCP 凭证：仅存 SHA-256 哈希，明文仅本次返回一次，写脱敏审计。"""
    clean_name = (name or "").strip()
    if not clean_name or len(clean_name) > 100:
        raise BadRequestError("凭证名称须为 1-100 个字符", params={"field": "name"})
    if expires_in_days is not None and (
        isinstance(expires_in_days, bool)
        or not isinstance(expires_in_days, int)
        or expires_in_days < 1
        or expires_in_days > 3650
    ):
        raise BadRequestError(
            "凭证有效期天数须为 1-3650 之间的整数或 null（永不过期）",
            params={"field": "expires_in_days"},
        )
    expires_at = (
        (utcnow() + timedelta(days=expires_in_days)).isoformat()
        if expires_in_days is not None
        else None
    )
    plaintext = f"{MCP_TOKEN_PREFIX}{new_session_token()}"
    token_prefix = plaintext[:16]
    try:
        rec = identity_domain.create_mcp_token(
            db,
            user_id=user.id,
            name=clean_name,
            token_prefix=token_prefix,
            token_hash=token_hash(plaintext),
            allow_task_submission=bool(allow_task_submission),
            credential_version_at_issue=user.credential_version,
            expires_at=expires_at,
        )
        audit_domain.append_entry(
            db,
            actor_id=user.id,
            action=audit_domain.AUDIT_AUTH_MCP_TOKEN_CREATED,
            entity_type="mcp_token",
            entity_id=rec.id,
            actor_type="user",
            extra={
                "name": clean_name,
                "token_prefix": token_prefix,
                "allow_task_submission": bool(allow_task_submission),
                "expires_at": expires_at,
            },
        )
        db.commit()
    except Exception:
        db.rollback()
        raise
    return _serialize_mcp_token(rec, user=user), plaintext


def revoke_mcp_token_case(
    db: Session, user: UserRecord, *, token_id: int
) -> dict[str, Any]:
    """撤销当前用户拥有的指定 MCP 凭证（跨用户不可见，一律 404）。"""
    rec = identity_domain.get_mcp_token(db, token_id)
    if rec is None or rec.user_id != user.id:
        raise NotFoundError(params={"entity_type": "mcp_token", "entity_id": token_id})
    if rec.revoked_at is not None:
        return _serialize_mcp_token(rec, user=user)
    try:
        revoked = identity_domain.revoke_mcp_token(db, token_id, revoked_by=user.id)
        audit_domain.append_entry(
            db,
            actor_id=user.id,
            action=audit_domain.AUDIT_AUTH_MCP_TOKEN_REVOKED,
            entity_type="mcp_token",
            entity_id=revoked.id,
            actor_type="user",
            extra={"name": revoked.name, "token_prefix": revoked.token_prefix},
        )
        db.commit()
    except Exception:
        db.rollback()
        raise
    return _serialize_mcp_token(revoked, user=user)
