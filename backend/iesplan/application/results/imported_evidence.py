"""宿主项目已导入只读历史封存证据查看用例（ADR-0026 §3.3）。

项目包导入时仅将历史证据恢复为只读对象引用（draft_content["imported_evidence"]），
绝不伪造本地 Task 记录；本模块提供结果分析页直达宿主只读历史证据的查询与投影入口，
覆盖单任务求解证据与跨项目算后评价证据。
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

from sqlalchemy.orm import Session

from iesplan import project as project_domain
from iesplan.application.projects import ensure_access
from iesplan.core.errors import NotFoundError
from iesplan.identity.contracts import UserRecord
from iesplan.results import evidence_inner
from iesplan.storage import get_object


def _load_imported_evidence_entries(db: Session, project_id: int) -> list[dict[str, Any]]:
    draft = project_domain.get_current_draft(db, project_id)
    if draft is None or draft.content_object_id is None:
        return []
    try:
        content = project_domain.parse_content_object(get_object(db, draft.content_object_id))
    except (NotFoundError, ValueError):
        return []
    if not isinstance(content, Mapping):
        return []
    raw = content.get("imported_evidence")
    if not isinstance(raw, list):
        return []
    return [dict(item) for item in raw if isinstance(item, Mapping)]


def _read_entry_json_object(
    db: Session,
    entry: Mapping[str, Any],
    *,
    suffix: str,
) -> dict[str, Any] | None:
    for obj_ref in entry.get("objects") or ():
        if not isinstance(obj_ref, Mapping):
            continue
        path = str(obj_ref.get("path") or "")
        oid = obj_ref.get("object_id")
        if path.endswith(suffix) and isinstance(oid, int):
            try:
                return json.loads(get_object(db, oid).decode("utf-8"))
            except (NotFoundError, ValueError, UnicodeDecodeError):
                return None
    return None


def list_imported_evidence_case(
    db: Session,
    user: UserRecord,
    project_id: int,
) -> list[dict[str, Any]]:
    """列出宿主项目全部已导入只读历史封存证据（不依赖本地 Task 记录）。"""
    ensure_access(db, user, project_id, "view")
    entries = _load_imported_evidence_entries(db, project_id)
    out: list[dict[str, Any]] = []
    for entry in entries:
        pkg_id = entry.get("package_id")
        meta_doc = _read_entry_json_object(db, entry, suffix=".json")
        result_doc = _read_entry_json_object(db, entry, suffix="/result.json")
        inner = evidence_inner(result_doc) if isinstance(result_doc, Mapping) else {}

        pkg_meta = meta_doc.get("package") if isinstance(meta_doc, Mapping) else {}
        if not isinstance(pkg_meta, Mapping):
            pkg_meta = {}
        evidence_kind = str(
            pkg_meta.get("evidence_kind")
            or inner.get("evidence_kind")
            or ("post_solve_evaluation" if inner.get("schema") == "ies.post-solve-evidence" else "solve")
        )

        compute = inner.get("compute_result") if isinstance(inner, Mapping) else None
        outputs = compute.get("outputs") if isinstance(compute, Mapping) else None
        evaluator_refs: list[str] = []
        if isinstance(inner.get("evaluator_ref"), str) and inner["evaluator_ref"]:
            evaluator_refs.append(inner["evaluator_ref"])
        elif isinstance(outputs, Mapping):
            for ev in outputs.get("evaluator_results") or ():
                if isinstance(ev, Mapping) and isinstance(ev.get("evaluator"), str):
                    evaluator_refs.append(ev["evaluator"])

        out.append(
            {
                "package_id": pkg_id,
                "evidence_kind": evidence_kind,
                "evaluator_refs": evaluator_refs,
                "task_summary": entry.get("task") or (
                    meta_doc.get("task") if isinstance(meta_doc, Mapping) else None
                ),
                "bound_slots_summary": inner.get("bound_slots") if isinstance(inner, Mapping) else None,
                "created_at": pkg_meta.get("created_at"),
                "read_only": True,
            }
        )
    return out


def get_imported_evidence_case(
    db: Session,
    user: UserRecord,
    project_id: int,
    package_id: int,
) -> dict[str, Any]:
    """直接打开宿主项目某条已导入只读历史封存证据（涵盖单任务与跨项目评价报告）。"""
    ensure_access(db, user, project_id, "view")
    entries = _load_imported_evidence_entries(db, project_id)
    matched = next(
        (e for e in entries if e.get("package_id") == package_id),
        None,
    )
    if matched is None:
        raise NotFoundError(f"项目 #{project_id} 下不存在已导入的历史封存证据 #{package_id}")

    meta_doc = _read_entry_json_object(db, matched, suffix=".json") or {}
    result_doc = _read_entry_json_object(db, matched, suffix="/result.json") or {}
    inner = evidence_inner(result_doc) if isinstance(result_doc, Mapping) else {}
    pkg_meta = meta_doc.get("package") if isinstance(meta_doc, Mapping) else {}
    if not isinstance(pkg_meta, Mapping):
        pkg_meta = {}

    evidence_kind = str(
        pkg_meta.get("evidence_kind")
        or inner.get("evidence_kind")
        or ("post_solve_evaluation" if inner.get("schema") == "ies.post-solve-evidence" else "solve")
    )
    compute = inner.get("compute_result") if isinstance(inner, Mapping) else None
    outputs = compute.get("outputs") if isinstance(compute, Mapping) else {}
    if not isinstance(outputs, Mapping):
        outputs = {}

    return {
        "package_id": package_id,
        "evidence_kind": evidence_kind,
        "read_only": True,
        "package": dict(pkg_meta),
        "task": matched.get("task") or (meta_doc.get("task") if isinstance(meta_doc, Mapping) else None),
        "bound_slots": inner.get("bound_slots") if isinstance(inner, Mapping) else None,
        "evaluator_ref": inner.get("evaluator_ref") if isinstance(inner, Mapping) else None,
        "parameters": inner.get("parameters") if isinstance(inner, Mapping) else None,
        "solver_summary": outputs.get("solver_summary"),
        "financial_evaluation": outputs.get("financial_evaluation"),
        "evaluation_reports": outputs.get("evaluation_reports") or [],
        "evaluator_results": outputs.get("evaluator_results") or [],
    }
