"""结果域公开门面（证据/索引/选中/报告表，归属 results）。

外部只允许经本门面消费 contract、领域规则与 repository 实现函数；
不得导入 `iesplan.models`、services 或其他域的内部模块。
"""

from __future__ import annotations

from iesplan.results import persistence, rules
from iesplan.results.contracts import (
    EvidenceInvalidError,
    EvidencePackageRecord,
    ReportRecord,
    ResultConflictError,
    ResultIndexRecord,
    ResultInvalidRequestError,
    ResultNotFoundError,
    ResultSelectionRecord,
)

count_reports = persistence.count_reports
create_evidence = persistence.create_evidence
create_report = persistence.create_report
current_selection = persistence.current_selection
evidence_statuses_for_tasks = persistence.evidence_statuses_for_tasks
get_evidence = persistence.get_evidence
get_index = persistence.get_index
latest_evidence_for_tasks = persistence.latest_evidence_for_tasks
latest_evidence_for_task = persistence.latest_evidence_for_task
latest_index_for_version = persistence.latest_index_for_version
list_evidence_for_tasks = persistence.list_evidence_for_tasks
list_package_index = persistence.list_package_index
list_reports = persistence.list_reports
planning_solution_params = rules.planning_solution_params
point_index_latest = persistence.point_index_latest
publish_result_index = persistence.publish_result_index
select_result = persistence.select_result

EVIDENCE_COMPLETE = rules.EVIDENCE_COMPLETE
EVIDENCE_INVALID = rules.EVIDENCE_INVALID
EVIDENCE_PARTIAL = rules.EVIDENCE_PARTIAL
EVIDENCE_SCHEMA_VERSION = rules.EVIDENCE_SCHEMA_VERSION
REQUIRED_EVIDENCE_KEYS = rules.REQUIRED_EVIDENCE_KEYS
SELECTION_TYPES = rules.SELECTION_TYPES
evidence_inner = rules.evidence_inner

#: 领域不可变表清单(唯一真相归 persistence 所有, 本门面只做引用重导出)。
IMMUTABLE_TABLES = persistence.IMMUTABLE_TABLES


__all__ = [
    "EVIDENCE_COMPLETE",
    "EVIDENCE_INVALID",
    "EVIDENCE_PARTIAL",
    "EVIDENCE_SCHEMA_VERSION",
    "REQUIRED_EVIDENCE_KEYS",
    "SELECTION_TYPES",
    "EvidenceInvalidError",
    "EvidencePackageRecord",
    "ReportRecord",
    "ResultConflictError",
    "ResultIndexRecord",
    "ResultInvalidRequestError",
    "ResultNotFoundError",
    "ResultSelectionRecord",
    "count_reports",
    "create_evidence",
    "create_report",
    "current_selection",
    "evidence_inner",
    "evidence_statuses_for_tasks",
    "get_evidence",
    "get_index",
    "latest_evidence_for_tasks",
    "latest_evidence_for_task",
    "latest_index_for_version",
    "list_evidence_for_tasks",
    "list_package_index",
    "list_reports",
    "planning_solution_params",
    "point_index_latest",
    "publish_result_index",
    "select_result",
    "IMMUTABLE_TABLES",
]
