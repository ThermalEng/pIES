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
from iesplan.results import EvidencePackageRecord

__all__ = [
    "get_evidence_record",
    "load_retry_base_evidence",
]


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
