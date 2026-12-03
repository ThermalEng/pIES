"""1.3.0 生态默认市场索引与投稿网关地址回填迁移。"""

from __future__ import annotations

from sqlalchemy import inspect, text
from sqlalchemy.engine import Connection

from iesplan.ecosystem import DEFAULT_MARKET_INDEX_URL, DEFAULT_SUBMISSION_GATEWAY_URL

MIGRATION_VERSION = "20261203_130_ecosystem_default_urls"


def upgrade_ecosystem_default_urls(conn: Connection) -> int:
    """为尚未被管理员修改过的默认生态设置行回填官方市场索引与投稿网关 URL。"""
    if not inspect(conn).has_table("ecosystem_settings"):
        return 0
    result = conn.execute(
        text(
            "UPDATE ecosystem_settings "
            "SET market_index_url = COALESCE(market_index_url, :market_index_url), "
            "submission_gateway_url = COALESCE(submission_gateway_url, :submission_gateway_url) "
            "WHERE id = 1 AND updated_by IS NULL "
            "AND (market_index_url IS NULL OR submission_gateway_url IS NULL)"
        ),
        {
            "market_index_url": DEFAULT_MARKET_INDEX_URL,
            "submission_gateway_url": DEFAULT_SUBMISSION_GATEWAY_URL,
        },
    )
    return int(result.rowcount or 0)


__all__ = ["MIGRATION_VERSION", "upgrade_ecosystem_default_urls"]
