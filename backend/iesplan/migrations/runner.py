"""版本化数据库迁移运行器（按公开版本段向前推进，独立于 Base.metadata）。"""

from __future__ import annotations

import inspect
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import inspect as sa_inspect
from sqlalchemy import text
from sqlalchemy.engine import Connection, Engine

from iesplan.migrations.guards import (
    FutureMigrationError,
    MigrationGuardError,
    PackageMigrationError,
    UnsupportedUpgradePathError,
    UpgradeDrainError,
    assert_no_inflight_tasks,
    list_inflight_tasks,
)
from iesplan.migrations.registry import (
    MIGRATIONS,
    MIN_UPGRADE_FROM,
    PENDING_RELEASE_VERSION,
    PREREQUISITE_EQUIVALENTS,
    REQUIRED_PREREQUISITE_VERSIONS,
    RETIRED_MIGRATION_VERSIONS,
    ReleaseMigration,
    active_release_migrations,
)

_CORE_BUSINESS_TABLES: tuple[str, ...] = ("users", "projects", "local_artifacts")

MigrationEntry = ReleaseMigration | tuple[str, Callable[[Connection], int | tuple[int, list[str]]]]


@dataclass(frozen=True, slots=True)
class MigrationReport:
    """一次迁移执行的只读摘要（供 CLI、升级脚本与运维审计输出）。"""

    applied_versions: tuple[str, ...] = ()
    notices: tuple[str, ...] = ()
    changed_count: int = 0
    fresh_stamped: bool = False
    min_upgrade_from: str = MIN_UPGRADE_FROM
    details: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "min_upgrade_from": self.min_upgrade_from,
            "fresh_stamped": self.fresh_stamped,
            "applied_versions": list(self.applied_versions),
            "changed_count": self.changed_count,
            "notices": list(self.notices),
        }


def _normalize_entries(
    migrations: Sequence[MigrationEntry] | None,
) -> tuple[ReleaseMigration, ...]:
    if migrations is None:
        return active_release_migrations()
    out: list[ReleaseMigration] = []
    for item in migrations:
        if isinstance(item, ReleaseMigration):
            out.append(item)
        else:
            version, fn = item
            out.append(ReleaseMigration(version=version, summary=version, upgrade=fn))
    return tuple(out)


def _ensure_migrations_table(conn: Connection) -> None:
    conn.execute(
        text(
            "CREATE TABLE IF NOT EXISTS schema_migrations ("
            "version TEXT PRIMARY KEY, "
            "applied_at TEXT NOT NULL"
            ")"
        )
    )


def _has_migrations_table(conn: Connection) -> bool:
    return bool(sa_inspect(conn).has_table("schema_migrations"))


def is_fresh_database(conn: Connection) -> bool:
    """判断当前库是否为尚未建表的全新空库（须在 Base.metadata.create_all 前调用）。"""
    tables = set(sa_inspect(conn).get_table_names())
    return "schema_migrations" not in tables and not any(t in tables for t in _CORE_BUSINESS_TABLES)


def _is_existing_nonempty_database(conn: Connection) -> bool:
    """判断当前库是否为已有业务数据的既有实例（用于区分空库与待升级旧库）。"""
    inspector = sa_inspect(conn)
    for table_name in _CORE_BUSINESS_TABLES:
        if inspector.has_table(table_name):
            row = conn.execute(text(f"SELECT 1 FROM {table_name} LIMIT 1")).first()
            if row is not None:
                return True
    return False


def _read_applied_versions_readonly(conn: Connection) -> set[str]:
    if not _has_migrations_table(conn):
        return set()
    rows = conn.execute(text("SELECT version FROM schema_migrations")).fetchall()
    return {str(row[0]) for row in rows}


def applied_versions(conn: Connection) -> set[str]:
    """返回已应用的迁移版本号集合（确保 schema_migrations 表存在）。"""
    _ensure_migrations_table(conn)
    rows = conn.execute(text("SELECT version FROM schema_migrations")).fetchall()
    return {str(row[0]) for row in rows}


def _validate_migration_guards(
    conn: Connection,
    done: set[str],
    *,
    entries: Sequence[ReleaseMigration],
    retired: frozenset[str] = RETIRED_MIGRATION_VERSIONS,
    prerequisites: frozenset[str] = REQUIRED_PREREQUISITE_VERSIONS,
    prerequisite_equivalents: Mapping[str, frozenset[str]] = PREREQUISITE_EQUIVALENTS,
) -> None:
    known = {seg.version for seg in entries} | set(retired)
    unknown = sorted(done - known)
    if unknown:
        raise FutureMigrationError(unknown)
    if prerequisites and (done or _is_existing_nonempty_database(conn)):
        missing: list[str] = []
        for req in sorted(prerequisites):
            accepted = prerequisite_equivalents.get(req, frozenset({req}))
            if not (done & accepted):
                missing.append(req)
        if missing:
            raise UnsupportedUpgradePathError(missing)


def _invoke_upgrade(
    seg: ReleaseMigration,
    conn: Connection,
    *,
    project_id: int | None = None,
) -> tuple[int, list[str]]:
    if project_id is not None and "project_id" in inspect.signature(seg.upgrade).parameters:
        res = seg.upgrade(conn, project_id=project_id)
    else:
        res = seg.upgrade(conn)
    if isinstance(res, tuple):
        return int(res[0]), list(res[1])
    return int(res), []


def _stamp_on_connection(
    conn: Connection,
    *,
    entries: Sequence[ReleaseMigration],
) -> MigrationReport:
    done = applied_versions(conn)
    stamped: list[str] = []
    now = datetime.now(UTC).isoformat()
    for seg in entries:
        if seg.version in done:
            continue
        conn.execute(
            text("INSERT INTO schema_migrations (version, applied_at) VALUES (:v, :at)"),
            {"v": seg.version, "at": now},
        )
        stamped.append(seg.version)
    return MigrationReport(
        applied_versions=tuple(stamped),
        notices=(),
        changed_count=0,
        fresh_stamped=True,
    )


def _apply_on_connection(
    conn: Connection,
    *,
    entries: Sequence[ReleaseMigration],
    retired: frozenset[str] = RETIRED_MIGRATION_VERSIONS,
    prerequisites: frozenset[str] = REQUIRED_PREREQUISITE_VERSIONS,
    prerequisite_equivalents: Mapping[str, frozenset[str]] = PREREQUISITE_EQUIVALENTS,
    fresh_database: bool = False,
    reapply_next: bool = False,
) -> MigrationReport:
    if fresh_database:
        return _stamp_on_connection(conn, entries=entries)

    done = applied_versions(conn)
    _validate_migration_guards(
        conn,
        done,
        entries=entries,
        retired=retired,
        prerequisites=prerequisites,
        prerequisite_equivalents=prerequisite_equivalents,
    )

    to_run = [
        seg
        for seg in entries
        if seg.version not in done
        or (reapply_next and seg.version == PENDING_RELEASE_VERSION)
    ]
    if not to_run:
        return MigrationReport()

    assert_no_inflight_tasks(conn)

    applied_now: list[str] = []
    all_notices: list[str] = []
    total_changed = 0
    for seg in to_run:
        changed, notices = _invoke_upgrade(seg, conn)
        total_changed += changed
        all_notices.extend(notices)
        now = datetime.now(UTC).isoformat()
        if seg.version in done:
            if changed > 0:
                conn.execute(
                    text("UPDATE schema_migrations SET applied_at = :at WHERE version = :v"),
                    {"v": seg.version, "at": now},
                )
                applied_now.append(seg.version)
        else:
            conn.execute(
                text("INSERT INTO schema_migrations (version, applied_at) VALUES (:v, :at)"),
                {"v": seg.version, "at": now},
            )
            applied_now.append(seg.version)

    return MigrationReport(
        applied_versions=tuple(applied_now),
        notices=tuple(all_notices),
        changed_count=total_changed,
        fresh_stamped=False,
    )


def _resolve_target(target: Engine | Connection | None) -> Engine | Connection:
    if target is not None:
        return target
    from iesplan.db import engine as default_engine

    return default_engine


def stamp_current_migrations(
    target: Engine | Connection | None = None,
    *,
    migrations: Sequence[MigrationEntry] | None = None,
) -> list[str]:
    """全新空库建表后直接登记当前全部有效版本段水位，不空跑历史数据转换脚本。"""
    entries = _normalize_entries(migrations)
    resolved = _resolve_target(target)
    if isinstance(resolved, Connection):
        return list(_stamp_on_connection(resolved, entries=entries).applied_versions)
    with resolved.begin() as conn:
        return list(_stamp_on_connection(conn, entries=entries).applied_versions)


def precheck_migrations(
    target: Engine | Connection | None = None,
    *,
    migrations: Sequence[MigrationEntry] | None = None,
    retired: frozenset[str] = RETIRED_MIGRATION_VERSIONS,
    prerequisites: frozenset[str] = REQUIRED_PREREQUISITE_VERSIONS,
    prerequisite_equivalents: Mapping[str, frozenset[str]] = PREREQUISITE_EQUIVALENTS,
    reapply_next: bool = False,
) -> dict[str, Any]:
    """只读预检：不创建表、不提交事务；校验护栏、在途任务排空并收集待迁移提示。"""
    entries = _normalize_entries(migrations)
    resolved = _resolve_target(target)

    def _run_precheck(conn: Connection) -> dict[str, Any]:
        done = _read_applied_versions_readonly(conn)
        _validate_migration_guards(
            conn,
            done,
            entries=entries,
            retired=retired,
            prerequisites=prerequisites,
            prerequisite_equivalents=prerequisite_equivalents,
        )
        pending = [
            seg
            for seg in entries
            if seg.version not in done
            or (reapply_next and seg.version == PENDING_RELEASE_VERSION)
        ]
        if pending:
            assert_no_inflight_tasks(conn)
        notices: list[str] = []
        for seg in pending:
            if seg.precheck is not None:
                notices.extend(seg.precheck(conn))
        return {
            "ok": True,
            "min_upgrade_from": MIN_UPGRADE_FROM,
            "applied_versions": sorted(done),
            "pending_versions": [seg.version for seg in pending],
            "notices": notices,
        }

    if isinstance(resolved, Connection):
        return _run_precheck(resolved)
    with resolved.connect() as conn:
        return _run_precheck(conn)


def run_migrations(
    target: Engine | Connection | None = None,
    *,
    migrations: Sequence[MigrationEntry] | None = None,
    retired: frozenset[str] = RETIRED_MIGRATION_VERSIONS,
    prerequisites: frozenset[str] = REQUIRED_PREREQUISITE_VERSIONS,
    prerequisite_equivalents: Mapping[str, frozenset[str]] = PREREQUISITE_EQUIVALENTS,
    fresh_database: bool = False,
    reapply_next: bool = False,
) -> MigrationReport:
    """按公开版本段顺序幂等执行未应用的迁移，返回完整 ``MigrationReport``。"""
    entries = _normalize_entries(migrations)
    resolved = _resolve_target(target)
    if isinstance(resolved, Connection):
        return _apply_on_connection(
            resolved,
            entries=entries,
            retired=retired,
            prerequisites=prerequisites,
            prerequisite_equivalents=prerequisite_equivalents,
            fresh_database=fresh_database,
            reapply_next=reapply_next,
        )
    with resolved.begin() as conn:
        return _apply_on_connection(
            conn,
            entries=entries,
            retired=retired,
            prerequisites=prerequisites,
            prerequisite_equivalents=prerequisite_equivalents,
            fresh_database=fresh_database,
            reapply_next=reapply_next,
        )


def apply_migrations(
    target: Engine | Connection | None = None,
    *,
    migrations: Sequence[MigrationEntry] | None = None,
    retired: frozenset[str] = RETIRED_MIGRATION_VERSIONS,
    prerequisites: frozenset[str] = REQUIRED_PREREQUISITE_VERSIONS,
    prerequisite_equivalents: Mapping[str, frozenset[str]] = PREREQUISITE_EQUIVALENTS,
    fresh_database: bool = False,
    reapply_next: bool = False,
) -> list[str]:
    """按顺序幂等执行未应用的版本化迁移，返回本次落盘的版本号列表。"""
    return list(
        run_migrations(
            target,
            migrations=migrations,
            retired=retired,
            prerequisites=prerequisites,
            prerequisite_equivalents=prerequisite_equivalents,
            fresh_database=fresh_database,
            reapply_next=reapply_next,
        ).applied_versions
    )


def migration_status(
    conn: Connection,
    *,
    migrations: Sequence[MigrationEntry] | None = None,
    retired: frozenset[str] = RETIRED_MIGRATION_VERSIONS,
) -> dict[str, Any]:
    """只读返回当前数据库迁移状态（不创建表、不提交事务），供管理健康视图消费。"""
    entries = _normalize_entries(migrations)
    if not _has_migrations_table(conn):
        applied_ordered: list[str] = []
    else:
        rows = conn.execute(
            text("SELECT version FROM schema_migrations ORDER BY applied_at ASC, version ASC")
        ).fetchall()
        applied_ordered = [str(row[0]) for row in rows]
    applied_set = set(applied_ordered)
    known_versions = [seg.version for seg in entries]
    pending = [version for version in known_versions if version not in applied_set]
    unknown = sorted(applied_set - set(known_versions) - set(retired))
    return {
        "latest_version": applied_ordered[-1] if applied_ordered else None,
        "applied_count": len(applied_ordered),
        "applied_versions": applied_ordered,
        "pending_versions": pending,
        "unknown_versions": unknown,
    }


def _parse_semver_core(raw: str) -> tuple[int, int, int] | None:
    text_val = raw.strip()
    if text_val.startswith("v"):
        text_val = text_val[1:]
    core = text_val.split("+", 1)[0].split("-", 1)[0]
    parts = core.split(".")
    if len(parts) != 3 or not all(p.isdigit() for p in parts):
        return None
    return int(parts[0]), int(parts[1]), int(parts[2])


def plan_package_import_migrations(
    exporter_version: str | None,
    *,
    current_version: str,
    exporter_migration_head: str | None = None,
    migrations: Sequence[MigrationEntry] | None = None,
    min_upgrade_from: str = MIN_UPGRADE_FROM,
) -> tuple[str, ...]:
    """根据项目包 ``exporter_version`` 校验版本护栏并计算确认导入后需执行的公开版本段清单。

    - ``exporter_version`` 缺席（如最小合成包）时按当前版本处理，返回空元组；
    - 低于 ``min_upgrade_from`` 或高于 ``current_version`` 或格式非法时抛 ``PackageMigrationError``；
    - 返回高于 ``exporter_version`` 的已冻结版本段以及（如非空且导出方尚未处于当前开发滚动段水位）
      幂等开发滚动段 ``next``。
    """
    if exporter_version is None or (
        isinstance(exporter_version, str) and not exporter_version.strip()
    ):
        return ()
    if not isinstance(exporter_version, str):
        raise PackageMigrationError(
            f"项目包 exporter_version 字段非法: {exporter_version!r}",
            exporter_version=str(exporter_version),
        )
    exporter_ver = exporter_version.strip()
    exporter_tuple = _parse_semver_core(exporter_ver)
    min_tuple = _parse_semver_core(min_upgrade_from)
    current_tuple = _parse_semver_core(current_version)
    if exporter_tuple is None:
        raise PackageMigrationError(
            f"项目包 exporter_version 版本格式非法: {exporter_ver!r}",
            exporter_version=exporter_ver,
        )
    if min_tuple is not None and exporter_tuple < min_tuple:
        raise PackageMigrationError(
            f"项目包导出版本 ({exporter_ver}) 低于当前最低支持升级基线 ({min_upgrade_from})，拒绝导入",
            exporter_version=exporter_ver,
        )
    if current_tuple is not None and exporter_tuple > current_tuple:
        raise PackageMigrationError(
            f"项目包由更高版本 ({exporter_ver}) 导出，"
            f"当前版本 ({current_version}) 不支持降级导入，请先升级 pIES",
            exporter_version=exporter_ver,
        )

    entries = _normalize_entries(migrations)
    at_current_pending = (
        current_tuple is not None
        and exporter_tuple == current_tuple
        and exporter_migration_head == PENDING_RELEASE_VERSION
    )
    planned: list[str] = []
    for seg in entries:
        if seg.version == PENDING_RELEASE_VERSION:
            if not at_current_pending:
                planned.append(seg.version)
            continue
        seg_tuple = _parse_semver_core(seg.version)
        if seg_tuple is not None and exporter_tuple < seg_tuple:
            planned.append(seg.version)
    return tuple(planned)


def run_package_import_migrations(
    conn: Connection,
    *,
    segment_versions: Sequence[str],
    migrations: Sequence[MigrationEntry] | None = None,
    project_id: int | None = None,
) -> MigrationReport:
    """在项目包确认导入同一数据库事务内直接复用既有公开版本段迁移函数。

    不读写 ``schema_migrations`` 水位表，也不检查全站无关在途任务；所有变更随调用方事务原子提交或回滚。
    当提供 ``project_id`` 时，支持项目作用域隔离的步骤仅迁移该导入项目，不触碰库内其他项目。
    """
    wanted = set(segment_versions)
    if not wanted:
        return MigrationReport()
    entries = _normalize_entries(migrations)
    applied: list[str] = []
    all_notices: list[str] = []
    total_changed = 0
    for seg in entries:
        if seg.version not in wanted:
            continue
        changed, notices = _invoke_upgrade(seg, conn, project_id=project_id)
        total_changed += changed
        all_notices.extend(notices)
        applied.append(seg.version)
    return MigrationReport(
        applied_versions=tuple(applied),
        notices=tuple(all_notices),
        changed_count=total_changed,
        fresh_stamped=False,
    )


__all__ = [
    "FutureMigrationError",
    "MIGRATIONS",
    "MigrationGuardError",
    "MigrationReport",
    "PackageMigrationError",
    "REQUIRED_PREREQUISITE_VERSIONS",
    "RETIRED_MIGRATION_VERSIONS",
    "UnsupportedUpgradePathError",
    "UpgradeDrainError",
    "applied_versions",
    "apply_migrations",
    "assert_no_inflight_tasks",
    "is_fresh_database",
    "list_inflight_tasks",
    "migration_status",
    "plan_package_import_migrations",
    "precheck_migrations",
    "run_migrations",
    "run_package_import_migrations",
    "stamp_current_migrations",
]
