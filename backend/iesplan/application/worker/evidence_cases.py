"""Worker 证据查询用例(application/worker.evidence_cases)。

本模块收拢 Worker 对证据包的只读访问，不新增校验/hash/回退：
- 证据包查询 → results 域门面（任务最新/项目最新/主键）；
- 单项评价器重试基线证据载荷加载 → storage.get_object。

依赖方向: worker → application → (results/tasks/storage 领域门面)。
"""

from __future__ import annotations

import json
from typing import Any

from sqlalchemy.orm import Session

from iesplan import results as results_domain
from iesplan import tasks as tasks_domain
from iesplan.results import EvidencePackageRecord

__all__ = [
    "get_evidence_record",
    "get_latest_evidence_for_project",
    "get_latest_evidence_for_task",
    "load_retry_base_evidence",
]


def get_latest_evidence_for_task(db: Session, task_id: int) -> EvidencePackageRecord | None:
    """取任务最新证据包(id 倒序首个); 无返回 None。"""
    return results_domain.latest_evidence_for_task(db, task_id)


def get_latest_evidence_for_project(db: Session, project_id: int) -> EvidencePackageRecord | None:
    """取项目最新证据包(项目任务 id 升序枚举后取 id 最大者); 无返回 None。"""
    task_ids = tasks_domain.list_task_ids(db, project_id)
    if not task_ids:
        return None
    packages = results_domain.list_evidence_for_tasks(db, task_ids)
    if not packages:
        return None
    return max(packages, key=lambda package: package.id)


def get_evidence_record(db: Session, evidence_package_id: int) -> EvidencePackageRecord | None:
    """按主键取证据包公开视图; 不存在返回 None。"""
    return results_domain.get_evidence(db, evidence_package_id)


def load_retry_base_evidence(db: Session, evidence_package_id: int) -> dict[str, Any]:
    """Load the full immutable base evidence JSON payload for a single-evaluator retry."""
    from iesplan.storage import get_object

    package = get_evidence_record(db, evidence_package_id)
    if package is None:
        raise RuntimeError(f"基线证据包不存在: {evidence_package_id}")
    return json.loads(get_object(db, package.object_id))
