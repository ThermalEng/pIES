"""管理端任务运维用例(application/tasks/maintenance.py)。

队列可重建视图与任务执行基础设施健康的透传装配(组合
tasks 域队列视图与 ``storage`` 公开门面；队列本身无 DB 事务，
storage_stats 为只读诊断):

- ``queue_status``：队列后端/降级标记/各池深度(运维诊断与 healthy 判定输入)；
- ``clear_task_cancel`` / ``enqueue_task``：解锁任务的取消信号清除与重排队；
- ``storage_stats``：对象存储健康与用量(运维诊断 healthy 判定输入；
  submissions 已复用 storage 门面做容量决策，此处仅补健康视图)。

管理端收尾(``iesplan.api.admin`` 全部取数与解锁事务上收):

- ``get_diagnostics``：运维诊断视图(任务分组计数/最近失败/保留规则/
  维护记录/存储/队列；只读，不提交事务)；
- ``unlock_task_case``：解锁完整用例(存在性 → 危险确认 → 终态/已排队
  预检 → 解锁执行；返回 UnlockDecision，错误/响应映射归 API)。

数据访问只经领域公开门面(tasks 域、application.audits、storage)，
不新增校验/hash/完整性复核/防御分支。

调用方向：``api → application.tasks.maintenance → {tasks/audit/project 域门面,
application.audits, storage}``；不导入 ORM、不导入领域内部模块。
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from sqlalchemy.orm import Session

from iesplan import audit as audit_domain
from iesplan import dataset as dataset_domain
from iesplan import project as project_domain
from iesplan import tasks as tasks_domain
from iesplan.storage import storage_stats as _storage_stats


def queue_status() -> dict[str, Any]:
    """队列服务状态(后端类型/降级标记/各池深度；无 DB 写)。"""
    return tasks_domain.queue_status()


def clear_task_cancel(task_id: int) -> None:
    """清除任务取消信号(解锁重排队前；无 DB 写)。"""
    tasks_domain.clear_cancel(task_id)


def enqueue_task(
    task_id: int,
    pool: str,
    *,
    task_type: str | None = None,
    snapshot_id: int | None = None,
) -> None:
    """任务重排队(解锁后回到 queued；无 DB 写)。"""
    tasks_domain.enqueue(task_id, pool, task_type=task_type, snapshot_id=snapshot_id)


def count_inflight_artifact_refs(
    db: Session,
    *,
    kind: str,
    stable_id: str,
    version: str,
) -> int:
    """跨领域统计在途任务对指定生态制品版本的引用数（只经公开门面组合，不直连他域 ORM）。"""
    count = tasks_domain.count_inflight_artifact_refs(
        db, kind=kind, stable_id=stable_id, version=version
    )
    if kind == "data_generator":
        ref = f"{stable_id}@{version}"
        regen_project_ids = tasks_domain.list_inflight_regeneration_project_ids(db)
        if regen_project_ids:
            projects_using: set[int] = set()
            for pid in set(regen_project_ids):
                for ds in dataset_domain.list_datasets(db, pid):
                    if (
                        ds.project_id == pid
                        and ds.status != "deprecated"
                        and isinstance(ds.generator_recipe, Mapping)
                        and ds.generator_recipe.get("plugin_ref") == ref
                    ):
                        projects_using.add(pid)
                        break
            count += sum(1 for pid in regen_project_ids if pid in projects_using)
    return count


def storage_stats(db: Session) -> dict[str, Any]:
    """对象存储健康与用量(只读诊断，不提交事务)。"""
    return _storage_stats(db)


def get_diagnostics(db: Session) -> dict[str, Any]:
    """运维诊断视图：任务/队列/存储/保留策略/维护记录/最近失败任务(只读，不提交事务)。"""
    tasks_by_status = tasks_domain.count_tasks_by_status(db)
    tasks_by_type = tasks_domain.count_tasks_by_type(db)
    recent_failed = tasks_domain.list_recent_failed_tasks(db, limit=5)
    rules = audit_domain.list_active_retention_rules(db)
    actions = project_domain.list_maintenance_actions(db, limit=10)
    storage = storage_stats(db)
    queue_view = queue_status()
    return {
        "tasks": {
            "by_status": {str(k): int(v) for k, v in tasks_by_status.items()},
            "by_type": {str(k): int(v) for k, v in tasks_by_type.items()},
            "recent_failed": [
                {"id": row.id, "type": row.type, "business_outcome": row.business_outcome,
                 "updated_at": row.updated_at}
                for row in recent_failed
            ],
        },
        "queue": queue_view,
        "storage": storage,
        "retention_rules": [
            {"id": row.id, "entity_type": row.entity_type, "object_kind": row.object_kind,
             "retention_days": row.retention_days, "apply_to": row.apply_to}
            for row in rules
        ],
        "maintenance_actions": [
            {"id": row.id, "action_type": row.action_type, "status": row.status,
             "performed_by": row.performed_by, "started_at": row.started_at,
             "params": row.params, "result": row.result}
            for row in actions
        ],
        "healthy": storage["healthy"],
    }


__all__ = [
    "clear_task_cancel",
    "count_inflight_artifact_refs",
    "enqueue_task",
    "get_diagnostics",
    "queue_status",
    "storage_stats",
]
