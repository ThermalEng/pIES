"""pytest 全局测试环境配置。

- 固定 SQLite 内存数据库与内存队列/限速(单进程), 避免测试误连部署的
  Postgres/Redis, 并防止登录限速键在共享 Redis 中跨测试文件污染;
- 强制覆盖(非 setdefault): docker compose 会注入 IESPLAN_DB_URL 指向
  Postgres, setdefault 不生效会导致测试连到部署库(脏数据/约束差异)。
"""

from __future__ import annotations

import os
import uuid

import pytest
from sqlalchemy import create_engine, text

# TestClient 的后台线程退出后，连接池可能在另一线程回收该线程的内存连接。
os.environ["IESPLAN_DB_URL"] = "sqlite+pysqlite://?check_same_thread=false"
os.environ["IESPLAN_QUEUE"] = "memory"
os.environ.pop("IESPLAN_OFFICIAL_SUITE_DIR", None)


@pytest.fixture()
def pg_engine():
    """Use one isolated schema per real PostgreSQL case."""
    from iesplan.db import Base

    url = os.environ.get("IESPLAN_TEST_PG_URL")
    if not url:
        pytest.skip("Run .github/ci/test-backend.sh with the PostgreSQL test file")
    schema = f"pies_test_{uuid.uuid4().hex}"
    engine = create_engine(url, connect_args={"options": f"-csearch_path={schema}"})
    with engine.begin() as conn:
        conn.execute(text(f"CREATE SCHEMA {schema}"))
    try:
        Base.metadata.create_all(engine)
        yield engine
    finally:
        with engine.begin() as conn:
            conn.execute(text(f"DROP SCHEMA {schema} CASCADE"))
        engine.dispose()
