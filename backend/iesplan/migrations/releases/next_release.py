"""待发布版本段（滚动累加槽，与下一版本号解耦）。

本文件承载「上一公开正式版（当前为 v2.1.0）之后、下一公开正式版尚未打 Tag 前」
所有累积的数据库结构与可编辑草稿迁移步骤。

发版冻结流程（确定最终版本号 ``X.Y.Z`` 时）：
1. 汇总确认 ``STEPS`` 中的全部步骤（合并或剔除开发期自相抵消的中间变动）；
2. 将本文件复制并冻结为 ``releases/vX_Y_Z.py``（定义 ``RELEASE_VERSION = "X.Y.Z"``）；
3. 在 ``registry.py`` 的 ``FROZEN_RELEASE_MIGRATIONS`` 末尾追加该冻结版本段；
4. 将本文件的 ``STEPS`` 重置为空元组 ``()``，供下一轮开发重新累加。

注意：发版前执行 ``python -m iesplan.migrations --verify-release-ready`` 校验本文件已清空。
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from sqlalchemy.engine import Connection


@dataclass(frozen=True, slots=True)
class PendingMigrationStep:
    """待发布版本段中的单个幂等迁移步骤。"""

    name: str
    summary: str
    upgrade: Callable[[Connection], tuple[int, list[str]]]
    precheck: Callable[[Connection], list[str]] | None = None


#: 当前待发布版本段的有序幂等步骤清单（每次发版冻结后重置为空元组 ()）。
STEPS: tuple[PendingMigrationStep, ...] = ()


def precheck_next_release(conn: Connection) -> list[str]:
    """只读执行待发布版本段的全部预检钩子。"""
    notices: list[str] = []
    for step in STEPS:
        if step.precheck is not None:
            notices.extend(step.precheck(conn))
    return notices


def upgrade_next_release(conn: Connection) -> tuple[int, list[str]]:
    """按顺序执行待发布版本段的全部幂等步骤。"""
    total_changed = 0
    notices: list[str] = []
    for step in STEPS:
        changed, step_notices = step.upgrade(conn)
        total_changed += int(changed)
        notices.extend(step_notices)
    return total_changed, notices


__all__ = [
    "PendingMigrationStep",
    "STEPS",
    "precheck_next_release",
    "upgrade_next_release",
]
