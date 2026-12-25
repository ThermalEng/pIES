"""公开版本段迁移注册表（唯一事实源：基线版本、最低前置版本、退役集合与发布段链）。

- ``BASELINE_RELEASE`` / ``MIN_UPGRADE_FROM`` 为迁移护栏的唯一事实源，并经
  ``python -m iesplan.migrations --print-min-upgrade-from`` 向外暴露供构建与升级脚本读取；
- 历史未公开 ``1.x`` 迁移脚本已整体退役；``v2.0.0`` 生产库最后一条记录 ``20261215_1100_data_generators``
  等价满足 ``2.0.0`` 前置基线要求；
- 开发期间的累积迁移位于 ``releases/next_release.py``（版本标识 ``"next"``），与下一公开版本号解耦；
  发版冻结时重命名为 ``releases/vX_Y_Z.py`` 并追加到 ``FROZEN_RELEASE_MIGRATIONS``，再将
  ``next_release.STEPS`` 重置为空元组 ``()``。
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from types import MappingProxyType

from sqlalchemy.engine import Connection

from iesplan.migrations.releases import next_release, v2_1_0

#: 首个面向公众发布的基线版本。
BASELINE_RELEASE: str = "2.0.0"

#: 既有生产实例允许直接升级至当前版本的最低公开版本号。
MIN_UPGRADE_FROM: str = BASELINE_RELEASE

#: 开发期未冻结滚动迁移段的固定版本键（正式发版前必须汇总冻结并清空）。
PENDING_RELEASE_VERSION: str = "next"

#: 真实 v2.0.0 生产库在 schema_migrations 中落盘的末条迁移哨兵。
V2_0_0_LEGACY_SENTINEL: str = "20261215_1100_data_generators"

#: 已退役的未公开 1.x 过渡迁移与开发期中间标识（确保真实 v2.0.0 升级不触发 FutureMigrationError）。
RETIRED_MIGRATION_VERSIONS: frozenset[str] = frozenset(
    {
        "20261126_120_calc_config",
        "20261127_120_ecosystem",
        "20261203_130_ecosystem_default_urls",
        "20261203_150_mcp_tokens",
        "20261205_150_retire_legacy_batch",
        "20261205_150_retire_builtin_assessment",
        "20261211_180_device_bound_economics",
        "20261212_190_device_prototypes",
        V2_0_0_LEGACY_SENTINEL,
        "20261223_200_multicurrency_and_region",
    }
)

#: 既有非空库直升当前版本所必需的前置公开版本基线。
REQUIRED_PREREQUISITE_VERSIONS: frozenset[str] = frozenset({BASELINE_RELEASE})

#: 前置版本的等价历史水印映射（真实 v2.0.0 生产库以哨兵记录等价满足 2.0.0 基线）。
PREREQUISITE_EQUIVALENTS: MappingProxyType[str, frozenset[str]] = MappingProxyType(
    {
        BASELINE_RELEASE: frozenset({BASELINE_RELEASE, V2_0_0_LEGACY_SENTINEL}),
    }
)


@dataclass(frozen=True, slots=True)
class ReleaseMigration:
    """单个公开版本段（或开发期滚动段）的迁移描述符。"""

    version: str
    summary: str
    upgrade: Callable[[Connection], int | tuple[int, list[str]]]
    precheck: Callable[[Connection], list[str]] | None = None


def _noop_baseline(conn: Connection) -> int:
    """v2.0.0 公开基线锚点（无表结构改动，仅在 schema_migrations 落盘公开版本水位）。"""
    return 0


#: 已冻结的公开版本段迁移链（按公开版本先后顺序严格追加，发版后永不修改既有段）。
FROZEN_RELEASE_MIGRATIONS: tuple[ReleaseMigration, ...] = (
    ReleaseMigration(
        version=BASELINE_RELEASE,
        summary="Public baseline release v2.0.0",
        upgrade=_noop_baseline,
    ),
    ReleaseMigration(
        version=v2_1_0.RELEASE_VERSION,
        summary=(
            "Public release v2.1.0: multi-region/5 currencies, ADR-0024 cleanups, "
            "retire monthly_daily/data_repeat/ies.price-series, B7/B9 convergence"
        ),
        upgrade=v2_1_0.upgrade_v2_1_0,
        precheck=v2_1_0.precheck_v2_1_0,
    ),
)


def has_unreleased_migrations() -> bool:
    """返回开发期滚动段是否仍包含尚未冻结为正式版本号的迁移步骤。"""
    return bool(next_release.STEPS)


def active_release_migrations() -> tuple[ReleaseMigration, ...]:
    """返回当前生效的完整有序版本段链（已冻结公开段 + 非空开发滚动段）。"""
    if not next_release.STEPS:
        return FROZEN_RELEASE_MIGRATIONS
    pending = ReleaseMigration(
        version=PENDING_RELEASE_VERSION,
        summary="Unreleased rolling migration steps accumulated since latest release",
        upgrade=next_release.upgrade_next_release,
        precheck=next_release.precheck_next_release,
    )
    return (*FROZEN_RELEASE_MIGRATIONS, pending)


def _wrap_upgrade_count(
    fn: Callable[[Connection], int | tuple[int, list[str]]],
) -> Callable[[Connection], int]:
    def _runner(conn: Connection) -> int:
        res = fn(conn)
        return int(res[0]) if isinstance(res, tuple) else int(res)

    return _runner


#: 兼容旧调用方的扁平 (version, fn) 元组视图。
MIGRATIONS: tuple[tuple[str, Callable[[Connection], int]], ...] = tuple(
    (seg.version, _wrap_upgrade_count(seg.upgrade)) for seg in active_release_migrations()
)


__all__ = [
    "BASELINE_RELEASE",
    "FROZEN_RELEASE_MIGRATIONS",
    "MIGRATIONS",
    "MIN_UPGRADE_FROM",
    "PENDING_RELEASE_VERSION",
    "PREREQUISITE_EQUIVALENTS",
    "REQUIRED_PREREQUISITE_VERSIONS",
    "RETIRED_MIGRATION_VERSIONS",
    "ReleaseMigration",
    "V2_0_0_LEGACY_SENTINEL",
    "active_release_migrations",
    "has_unreleased_migrations",
]
