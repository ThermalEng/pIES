"""结果域公开契约(证据/索引/选中/报告表，归属 results)。

- 证据包一经创建不可修改；结果索引只维护版本最新证据引用；
- 只含不可变值对象与领域错误；不导入 ORM、Session、services 或 application。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from iesplan.core.errors import AppError, ConflictError, NotFoundError


class ResultNotFoundError(NotFoundError):
    """证据/索引/选中/报告不存在（沿用基类诊断码，不新增码）。"""


class ResultConflictError(ConflictError):
    """结果索引/选中并发冲突（沿用基类诊断码，不新增码）。"""


class EvidenceInvalidError(AppError):
    """证据载荷结构非法(无法打包), HTTP 400。"""

    code = "EVID-DATA-001"
    http_status = 400
    severity = "error"
    message_key = "ies.diag.evidence.invalid"


class ResultInvalidRequestError(AppError):
    """结果域请求参数非法, HTTP 400。"""

    code = "RES-REQ-001"
    http_status = 400
    severity = "error"
    message_key = "ies.diag.param.invalid"


class PostSolveFinancialGateError(AppError):
    """跨任务财务评价五项强制数学门禁未通过, HTTP 400。"""

    code = "EVAL-GATE-001"
    http_status = 400
    severity = "error"
    message_key = "ies.diag.post_solve.financial_gate_failed"


POST_SOLVE_RUN_STATUSES: tuple[str, ...] = (
    "queued_waiting_upstream",
    "queued",
    "running",
    "completed",
    "failed",
    "skipped",
    "cancelled",
)


#: 单解证据的公开解身份(结果契约边界定义)。
#:
#: 当前真实求解链为单解封存, 证据无候选 ID 载体时规划解读取/预览统一用
#: 该身份, 不把数组位置或指标键正则包装成权威, 也不保留旧 candidates
#: 兼容双轨。metrics-only 或无解证据不得伪造该身份(无 solution 块即无解)。
SINGLE_SOLUTION_ID: int = 0


@dataclass(frozen=True, slots=True)
class EvidencePackageRecord:
    """证据包（evidence_packages 表公开视图，不可变）。"""

    id: int
    task_id: int | None
    calc_snapshot_id: int | None
    object_id: int
    status: str
    attempt_id: int | None = None
    created_by: int = 0
    created_at: str | None = None
    evidence_kind: str = "solve"
    project_id: int | None = None
    post_solve_eval_run_id: int | None = None


@dataclass(frozen=True, slots=True)
class PostSolveEvalConfigRecord:
    """宿主项目算后评价配置条目（post_solve_eval_configs 表公开视图）。"""

    id: int
    project_id: int
    name: str
    evaluator_ref: str
    parameters: dict[str, Any]
    slot_bindings: list[dict[str, Any]]
    revision: int
    is_deleted: bool
    created_by: int
    created_at: str | None = None
    updated_at: str | None = None


@dataclass(frozen=True, slots=True)
class PostSolveEvalRunRecord:
    """宿主项目算后评价运行记录（post_solve_eval_runs 表公开视图）。"""

    id: int
    project_id: int
    config_id: int
    config_revision: int
    evaluator_ref: str
    parameters_snapshot: dict[str, Any]
    status: str
    waiting_task_ids: list[int]
    resolved_inputs: dict[str, Any]
    termination_reason: dict[str, Any] | None
    created_by: int
    created_at: str | None = None
    started_at: str | None = None
    finished_at: str | None = None


@dataclass(frozen=True, slots=True)
class ResultIndexRecord:
    """结果索引（result_index 表公开视图，指向版本最新证据包）。"""

    id: int
    project_id: int
    project_version_id: int
    evidence_package_id: int
    is_latest: bool = True
    created_at: str | None = None


@dataclass(frozen=True, slots=True)
class ResultSelectionRecord:
    """结果选中（result_selections 表公开视图，追加式）。"""

    id: int
    project_id: int
    result_index_id: int
    selected_by: int
    reason: str | None = None
    is_current: bool = True
    selected_at: str | None = None


@dataclass(frozen=True, slots=True)
class ReportRecord:
    """报告（reports 表公开视图，正文在对象存储）。"""

    id: int
    project_id: int
    report_type: str
    object_id: int
    status: str
    generated_by_task_id: int | None = None
    generated_by: int = 0
