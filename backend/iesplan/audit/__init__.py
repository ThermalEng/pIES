"""审计域公开门面（audit_log，归属 audit）。

外部只允许经本门面消费 contract、repository 协议、repository 实现函数
与审计能力（事件清单、统一写入入口、查询）；不得导入 `iesplan.models`、
services 或其他域的内部模块。

审计能力由 services/audit.py 收敛至此（纠偏 Wave 1 切片 C）：
audit_log 不可变（只 INSERT，不提供任何修改/删除路径）；
审计事件与业务写入同事务提交，事务边界由调用方（用例层）控制。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy.orm import Session

from iesplan.audit import persistence
from iesplan.audit.contracts import AuditError, AuditRecord, RetentionRuleRecord

append_entry = persistence.append_entry
list_active_retention_rules = persistence.list_active_retention_rules
list_entries = persistence.list_entries

#: 领域不可变表清单(唯一真相归 persistence 所有, 本门面只做引用重导出)。
IMMUTABLE_TABLES = persistence.IMMUTABLE_TABLES

__all__ = [
    "AUDIT_AUTH_ACCOUNT_DISABLED",
    "AUDIT_AUTH_ACCOUNT_REACTIVATED",
    "AUDIT_AUTH_MCP_TOKEN_CREATED",
    "AUDIT_AUTH_MCP_TOKEN_REVOKED",
    "AUDIT_AUTH_PASSWORD_CHANGED",
    "AUDIT_AUTH_PASSWORD_RESET",
    "AUDIT_PROJECT_EXPORTED",
    "AUDIT_PROJECT_IMPORTED",
    "AUDIT_PROJECT_IMPORT_PROPOSED",
    "AuditError",
    "AuditRecord",
    "RetentionRuleRecord",
    "append_entry",
    "audit",
    "entry_to_dict",
    "list_active_retention_rules",
    "list_entries",
    "query_audit",
    "IMMUTABLE_TABLES",
]

# ---------------------------------------------------------------------------
# 审计事件常量(宪法 §16 关键变更)
# ---------------------------------------------------------------------------

AUDIT_AUTH_PASSWORD_CHANGED = "auth.password_changed"  # 修改密码
AUDIT_AUTH_PASSWORD_RESET = "auth.password_reset"  # 管理员重置密码
AUDIT_AUTH_ACCOUNT_DISABLED = "auth.account_disabled"  # 停用账号
AUDIT_AUTH_ACCOUNT_REACTIVATED = "auth.account_reactivated"  # 重新启用账号
AUDIT_AUTH_MCP_TOKEN_CREATED = "auth.mcp_token_created"  # 签发 MCP 专用凭证
AUDIT_AUTH_MCP_TOKEN_REVOKED = "auth.mcp_token_revoked"  # 撤销 MCP 专用凭证
AUDIT_PROJECT_IMPORTED = "project.imported"  # 导入完成(新项目身份)
AUDIT_PROJECT_IMPORT_PROPOSED = "import.proposal_created"  # 导入提案
AUDIT_PROJECT_EXPORTED = "project.exported"  # 项目包/Excel 导出


def audit(
    db: Session,
    actor_id: int | None,
    action: str,
    object_type: str,
    object_id: int,
    *,
    revision: int | None = None,
    result: dict[str, Any] | None = None,
    extra: dict[str, Any] | None = None,
    before: dict[str, Any] | None = None,
    actor_type: str = "user",
    ip: str | None = None,
    request_id: str | None = None,
    trace_id: str | None = None,
) -> AuditRecord:
    """统一审计入口(写不可变 audit_log, 只 INSERT, 宪法 §16)。"""
    return append_entry(
        db,
        actor_id=actor_id,
        action=action,
        entity_type=object_type,
        entity_id=object_id,
        revision=revision,
        result=result,
        extra=extra,
        before=before,
        actor_type=actor_type,
        ip=ip,
        request_id=request_id,
        trace_id=trace_id,
    )


def entry_to_dict(row: AuditRecord) -> dict[str, Any]:
    """审计记录序列化(管理端展示)。"""
    return {
        "id": row.id,
        "entity_type": row.entity_type,
        "entity_id": row.entity_id,
        "action": row.action,
        "actor_id": row.actor_id,
        "actor_type": row.actor_type,
        "occurred_at": row.occurred_at,
        "ip": row.ip,
        "before": row.before,
        "after": row.after,
        "request_id": row.request_id,
        "trace_id": row.trace_id,
    }


def query_audit(
    db: Session,
    *,
    entity_type: str | None = None,
    entity_id: int | None = None,
    action: str | None = None,
    actor_id: int | None = None,
    actor_type: str | None = None,
    since: datetime | None = None,
    until: datetime | None = None,
    cursor: int | None = None,
    limit: int = 50,
) -> dict[str, Any]:
    """审计查询(管理端, 过滤 + 游标分页, 按发生时间倒序)。"""
    limit = min(max(int(limit), 1), 200)
    rows = list_entries(
        db,
        entity_type=entity_type,
        entity_id=entity_id,
        action=action,
        actor_id=actor_id,
        actor_type=actor_type,
        since=since,
        until=until,
        cursor=cursor,
        limit=limit + 1,
    )
    items = [entry_to_dict(row) for row in rows[:limit]]
    next_cursor = rows[limit - 1].id if len(rows) > limit else None
    return {"items": items, "next_cursor": next_cursor}
