"""2.0.0 多币种（CNY/USD/EUR/JPY/GBP）、项目所在地区与手动报价汇率迁移。

变更范围：
1. 在途任务排空门禁（存在 queued/running/cancelling 任务即阻断）；
2. ``projects`` 与 ``project_versions`` 新增可空 ``region`` 列（历史项目默认 NULL）
   与 ``exchange_rates`` JSON/JSONB 列（默认 ``{}``，值存原始十进制字符串）；
3. 放宽 PostgreSQL 上 ``ck_projects_currency`` 与 ``ck_project_versions_currency``
   固定枚举约束，扩展至首批内置币种 ``('CNY','USD','EUR','JPY','GBP')``。
"""

from __future__ import annotations

from sqlalchemy import inspect, text
from sqlalchemy.engine import Connection

from iesplan.migrations.v1_2_0_calc_config import assert_no_inflight_tasks

MIGRATION_VERSION = "20261223_200_multicurrency_and_region"
_CURRENCY_CHECK_SQL = "('CNY','USD','EUR','JPY','GBP')"


def upgrade_multicurrency_and_region(conn: Connection) -> int:
    """幂等执行 2.0.0 多币种、地区与手动汇率列迁移。"""
    inspector = inspect(conn)
    tables = set(inspector.get_table_names())
    if "tasks" in tables:
        assert_no_inflight_tasks(conn)

    is_pg = conn.dialect.name == "postgresql"
    json_type = "JSONB" if is_pg else "JSON"
    default_json = "'{}'::jsonb" if is_pg else "'{}'"
    changed = 0

    for table_name, constraint_name, nullable_currency in (
        ("projects", "ck_projects_currency", False),
        ("project_versions", "ck_project_versions_currency", True),
    ):
        if table_name not in tables:
            continue
        cols = {col["name"] for col in inspector.get_columns(table_name)}
        if "region" not in cols:
            conn.execute(text(f"ALTER TABLE {table_name} ADD COLUMN region TEXT"))
            changed += 1
        if "exchange_rates" not in cols:
            conn.execute(
                text(
                    f"ALTER TABLE {table_name} "
                    f"ADD COLUMN exchange_rates {json_type} NOT NULL DEFAULT {default_json}"
                )
            )
            changed += 1
        if is_pg:
            conn.execute(
                text(f"ALTER TABLE {table_name} DROP CONSTRAINT IF EXISTS {constraint_name}")
            )
            expr = (
                f"currency IS NULL OR currency IN {_CURRENCY_CHECK_SQL}"
                if nullable_currency
                else f"currency IN {_CURRENCY_CHECK_SQL}"
            )
            conn.execute(
                text(
                    f"ALTER TABLE {table_name} "
                    f"ADD CONSTRAINT {constraint_name} CHECK ({expr})"
                )
            )
            changed += 1
    return changed
