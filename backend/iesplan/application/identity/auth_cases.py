"""身份端点级完整用例(application/identity.auth_cases)。

路由层不直接依赖 services、不提交/回滚事务、不直接导入 ORM。
本模块拥有身份业务顺序与事务: 端点级完整用例(登录/注册/用户列表/
账号状态变更/删除预告确认/安全设置/会话校验)全部在此,
API 只留请求 DTO、凭证提取/Cookie 传输与错误/响应映射。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from sqlalchemy.orm import Session

from iesplan import audit as audit_domain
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
from iesplan.identity.contracts import (
    AuthRequiredError,
    LoginFailedError,
    RegistrationDisabledError,
    SessionInvalidError,
    UserRecord,
    WindowSessionRecord,
)

__all__ = [
    "UserWithProjectCount",
    "deactivate_user_case",
    "delete_user_case",
    "get_public_auth_settings",
    "get_security_settings",
    "get_user_view_case",
    "list_users_case",
    "login_case",
    "preview_user_delete_case",
    "project_counts_by_owner",
    "reactivate_user_case",
    "register_case",
    "reset_password_case",
    "resolve_auth_context",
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
    """解析会话并检查账号、有效期及凭证版本(只读, 不写库)。"""
    if not token:
        raise AuthRequiredError()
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
