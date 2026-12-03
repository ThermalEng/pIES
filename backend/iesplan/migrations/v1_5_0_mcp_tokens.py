"""1.5.0 专用 MCP 凭证表迁移（mcp_tokens）。"""

from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.engine import Connection

MIGRATION_VERSION = "20261203_150_mcp_tokens"


def upgrade_mcp_tokens(conn: Connection) -> int:
    """幂等创建 mcp_tokens 表及索引。"""
    is_pg = conn.dialect.name == "postgresql"
    pk_col = (
        "BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY"
        if is_pg
        else "INTEGER PRIMARY KEY AUTOINCREMENT"
    )
    ts_col = "TIMESTAMPTZ" if is_pg else "TIMESTAMP"

    conn.execute(
        text(
            f"""
            CREATE TABLE IF NOT EXISTS mcp_tokens (
                id {pk_col},
                user_id BIGINT NOT NULL REFERENCES users(id),
                name TEXT NOT NULL,
                token_prefix TEXT NOT NULL,
                token_hash TEXT NOT NULL,
                allow_task_submission BOOLEAN NOT NULL DEFAULT FALSE,
                credential_version_at_issue INTEGER NOT NULL,
                created_at {ts_col} NOT NULL DEFAULT CURRENT_TIMESTAMP,
                expires_at {ts_col},
                revoked_at {ts_col},
                revoked_by BIGINT REFERENCES users(id),
                CONSTRAINT uq_mcp_tokens_hash UNIQUE (token_hash)
            )
            """
        )
    )
    conn.execute(
        text(
            "CREATE INDEX IF NOT EXISTS idx_mcp_tokens_user "
            "ON mcp_tokens (user_id, revoked_at)"
        )
    )
    return 1


__all__ = ["MIGRATION_VERSION", "upgrade_mcp_tokens"]
