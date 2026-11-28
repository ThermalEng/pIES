"""不可变表登记与 init_db 安全性测试(宪法 §11 append-only 仓库接口守卫)。"""

from __future__ import annotations

import os

os.environ.setdefault("IESPLAN_DB_URL", "sqlite+pysqlite://")

from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402

from iesplan.bootstrap import collect_immutable_tables  # noqa: E402


def test_immutable_tables_registered() -> None:
    """不可变表清单覆盖关键追加表。"""
    tables = set(collect_immutable_tables())
    assert {"audit_log", "task_diagnostics", "project_versions", "calc_snapshots"}.issubset(tables)


def test_init_db_on_sqlite_is_safe() -> None:
    """init_db 在 SQLite 下可安全幂等执行。"""
    import iesplan.db as db_mod

    saved_engine, saved_factory = db_mod.engine, db_mod.SessionLocal
    try:
        eng = create_engine(
            "sqlite+pysqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        db_mod.engine = eng
        db_mod.SessionLocal = sessionmaker(bind=eng, autoflush=False, expire_on_commit=False)
        db_mod.init_db()
        db_mod.init_db()
    finally:
        db_mod.engine = saved_engine
        db_mod.SessionLocal = saved_factory
