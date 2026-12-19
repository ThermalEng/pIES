"""数据库引擎、会话管理与初始化。

- engine / SessionLocal: 全局单例(连接池 + 预检)。
- Base: 全部 ORM 模型的声明基类 + 共享列基元(JSONB/正则 CHECK/主键构造)。
- init_db(): 幂等建表(create_all) + 版本化迁移。

历史记录与审计日志的不可变性由只增不改（append-only）的 Repository
接口与架构测试保障（宪法 §11），不在启动期维护数据库触发器。
"""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy import create_engine
from sqlalchemy.dialects import postgresql
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import DeclarativeBase, MappedColumn, mapped_column, sessionmaker

from iesplan.config import settings

#: SQLAlchemy 引擎: pool_pre_ping 在取连接时先探活, 避免使用失效连接
engine = create_engine(settings.db_url, pool_pre_ping=True)

#: 会话工厂: autoflush=False(显式控制)、expire_on_commit=False(提交后可继续读取)
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


class Base(DeclarativeBase):
    """全部 ORM 模型的声明基类。"""


# ---------------------------------------------------------------------------
# 共享列基元(Wave2A 由 iesplan.models.common 迁入; Base 基础设施的一部分)。
#
# SQLite(测试)与 PostgreSQL(生产)之间的 DDL 差异在这里统一收口:
# ``JSONB`` / ``BIGINT[]`` / ``INET`` 等 PostgreSQL 专有类型在 SQLite 回退为通用类型;
# 正则 CHECK(``~`` 运算符)用 ``PgRegexCheck`` 包装: PostgreSQL 按文档原样输出,
# SQLite 编译为恒真 ``CHECK (1=1)``;正则语义校验由应用层保证。
# ---------------------------------------------------------------------------


class JSONB(sa.types.TypeDecorator):
    """JSONB 类型: PostgreSQL 原生 JSONB, SQLite 回退 JSON(仅测试)。"""

    impl = sa.JSON
    cache_ok = True

    def load_dialect_impl(self, dialect):
        if dialect.name == "postgresql":
            return dialect.type_descriptor(postgresql.JSONB())
        return dialect.type_descriptor(sa.JSON())


class BigIntArray(sa.types.TypeDecorator):
    """BIGINT[] 类型: PostgreSQL 原生数组, SQLite 回退 JSON 数组(仅测试)。"""

    impl = sa.JSON
    cache_ok = True

    def load_dialect_impl(self, dialect):
        if dialect.name == "postgresql":
            return dialect.type_descriptor(postgresql.ARRAY(sa.BigInteger()))
        return dialect.type_descriptor(sa.JSON())


class InetType(sa.types.TypeDecorator):
    """INET 类型: PostgreSQL 原生 INET, SQLite 回退 VARCHAR(仅测试)。"""

    impl = sa.String
    cache_ok = True

    def load_dialect_impl(self, dialect):
        if dialect.name == "postgresql":
            return dialect.type_descriptor(postgresql.INET())
        return dialect.type_descriptor(sa.String())


class IdentityBigInt(sa.types.TypeDecorator):
    """BIGINT 自增主键类型: PostgreSQL 用 BIGINT, SQLite 回退 INTEGER。

    SQLite 只有类型精确为 INTEGER 的列才是行号别名(自动自增),
    因此 SQLite 测试环境回退 INTEGER, PostgreSQL 保持文档要求的 BIGINT。
    """

    impl = sa.Integer
    cache_ok = True

    def load_dialect_impl(self, dialect):
        if dialect.name == "postgresql":
            return dialect.type_descriptor(sa.BigInteger())
        return dialect.type_descriptor(sa.Integer())


class PgRegexCheck(sa.CheckConstraint):
    """PostgreSQL 正则 CHECK 的跨方言包装。

    PostgreSQL 上按文档原样输出 ``col ~ 'regex'``;SQLite 无正则运算符,
    编译为恒真 ``CHECK (1=1)``, 仅保证建表可用。
    """


@compiles(PgRegexCheck, "sqlite")
def _compile_regex_check_sqlite(element: PgRegexCheck, compiler, **kw) -> str:
    """SQLite 下将正则 CHECK 编译为恒真表达式。"""
    name = element.name
    prefix = f"CONSTRAINT {name} " if name else ""
    return f"{prefix}CHECK (1=1)"


def regex_check(sql: str, name: str) -> PgRegexCheck:
    """构造带跨方言回退的正则 CHECK 约束。"""
    return PgRegexCheck(sql, name=name)


def bigint_pk() -> MappedColumn:
    """BIGINT GENERATED ALWAYS AS IDENTITY 主键列(01 第0节: BIGINT PK IDENTITY)。

    PostgreSQL 上按文档渲染 ``BIGINT GENERATED ALWAYS AS IDENTITY``;
    SQLite 上 SQLAlchemy 不渲染 Identity 子句, 且 BIGINT 不是行号别名,
    故通过 IdentityBigInt 回退 INTEGER 主键, 保证测试环境自增可用。
    """
    return mapped_column(IdentityBigInt(), sa.Identity(always=True), primary_key=True)

#: PostgreSQL 初始化阶段事务级咨询锁 ID（固定 64 位整数，防多进程冷启动建表/迁移竞态）。
_PIES_DB_INIT_LOCK_ID = 706965730200001


def init_db() -> None:
    """幂等初始化数据库: 建表 + 版本化迁移（PostgreSQL 使用事务级咨询锁串行化）。"""
    if engine.dialect.name != "postgresql":
        Base.metadata.create_all(bind=engine)
        return
    with engine.begin() as conn:
        conn.execute(
            sa.text("SELECT pg_advisory_xact_lock(:lock_id)"),
            {"lock_id": _PIES_DB_INIT_LOCK_ID},
        )
        Base.metadata.create_all(bind=conn)
        from iesplan.migrations.runner import apply_migrations

        apply_migrations(conn)
