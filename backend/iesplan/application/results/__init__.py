"""结果用例族(application/results): 证据/索引/选中/视图/逐时/评价器重试。

结果编排的唯一实现(已收敛原 ``services.results`` 语义)。
顶层用例拥有事务提交/回滚, 内部步骤只 flush。
"""

from iesplan.application.results.content import index_evidence_projection, store_evidence_projection
from iesplan.application.results.endpoint_cases import (
    get_selection_diff,
    read_task_hourly,
    read_task_hourly_batch,
    retry_evaluator_case,
    select_task_result,
    select_task_result_case,
)
from iesplan.application.results.writes import (
    DEFAULT_HOURLY_LIMIT,
    EVIDENCE_COMPLETE,
    EVIDENCE_INVALID,
    EVIDENCE_PARTIAL,
    EVIDENCE_SCHEMA_VERSION,
    MAX_HOURLY_LIMIT,
    SELECTION_TYPES,
    ResultInvalidRequestError,
    build_diff_patch,
    current_selection,
    evidence_content,
    get_evidence,
    latest_evidence,
    latest_index,
    read_hourly,
    read_hourly_batch,
    refresh_result_index,
    result_view,
    select_result,
    selection_diff,
    update_result_index,
)
from iesplan.results import EvidenceInvalidError

__all__ = [
    "index_evidence_projection",
    "store_evidence_projection",
    "DEFAULT_HOURLY_LIMIT",
    "EVIDENCE_COMPLETE",
    "EVIDENCE_INVALID",
    "EVIDENCE_PARTIAL",
    "EVIDENCE_SCHEMA_VERSION",
    "MAX_HOURLY_LIMIT",
    "SELECTION_TYPES",
    "EvidenceInvalidError",
    "ResultInvalidRequestError",
    "build_diff_patch",
    "current_selection",
    "get_selection_diff",
    "evidence_content",
    "get_evidence",
    "latest_evidence",
    "latest_index",
    "read_hourly",
    "read_hourly_batch",
    "read_task_hourly",
    "read_task_hourly_batch",
    "refresh_result_index",
    "result_view",
    "retry_evaluator_case",
    "select_result",
    "select_task_result",
    "select_task_result_case",
    "selection_diff",
    "update_result_index",
]
