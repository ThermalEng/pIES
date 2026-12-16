"""无状态 Streamable HTTP MCP 传输适配层（/api/mcp）。

遵循《架构宪法》§4.11、§8、§16 与《MCP 协同适配》规范：
- 与前端 HTTP REST 平级，每个工具仅转交单一 `application.<family>` 公开用例门面；
- 仅接受 `Authorization: Bearer <mcp_token>`，拒绝浏览器会话 Cookie；
- 纯无状态 JSON-RPC 2.0 POST 入口（畸形 JSON 返回 -32700，Notification 返回 202 空体，GET/DELETE 返回 405）；
- 工具入参统一按公开 `inputSchema`（Draft 2020-12）校验；
- 绝不导入 ORM、绝不执行事务提交、绝不回环调用 HTTP、绝不按客户端路径读服务端磁盘。
"""

from __future__ import annotations

import base64
import binascii
import json
import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import JSONResponse
from jsonschema import Draft202012Validator
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from iesplan import __version__
from iesplan.api.datasets import MAX_UPLOAD_BYTES
from iesplan.api.deps import get_request_db
from iesplan.application import (
    configuration as config_app,
)
from iesplan.application import (
    datasets as datasets_app,
)
from iesplan.application import (
    ecosystem as ecosystem_app,
)
from iesplan.application import (
    identity as identity_app,
)
from iesplan.application import (
    projects as projects_app,
)
from iesplan.application import (
    results as results_app,
)
from iesplan.application import (
    tasks as tasks_app,
)
from iesplan.application import (
    validations as validations_app,
)
from iesplan.core.errors import AppError, ForbiddenError, NotFoundError, error_envelope, http_error
from iesplan.core.jsonutil import jsonable
from iesplan.core.schemas import (
    list_contract_schemas,
    list_manual_docs,
    load_contract_schema,
    load_platform_semantics,
    read_manual_doc,
)
from iesplan.dataset.contracts import DataValidationError
from iesplan.identity.contracts import McpTokenRecord, UserRecord
from iesplan.tasks.contracts import IDEMPOTENCY_KEY_RE

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api", tags=["mcp"])

SUPPORTED_PROTOCOL_VERSIONS: tuple[str, ...] = (
    "2025-06-18",
    "2025-03-26",
    "2024-11-05",
)
DEFAULT_PROTOCOL_VERSION = "2025-03-26"

DbSession = Annotated[Session, Depends(get_request_db)]


def _extract_mcp_bearer(request: Request) -> str | None:
    """仅从 Authorization: Bearer 头提取 MCP 凭证（明确忽略浏览器 Cookie）。"""
    auth = request.headers.get("authorization", "")
    if auth[:7].lower() == "bearer ":
        return auth[7:].strip() or None
    return None


def _require_mcp_auth(
    request: Request, db: DbSession
) -> tuple[UserRecord, McpTokenRecord]:
    token = _extract_mcp_bearer(request)
    return identity_app.resolve_mcp_auth_context(db, token=token)


McpAuth = Annotated[tuple[UserRecord, McpTokenRecord], Depends(_require_mcp_auth)]


def _runtime_handles(request: Request) -> tuple[Any, Any, Any]:
    bootstrap = getattr(request.app.state, "bootstrap_context", None)
    scheduler = getattr(request.app.state, "scheduler", None)
    job_runner_client = getattr(bootstrap, "job_runner_client", None) if bootstrap is not None else None
    session_factory = getattr(bootstrap, "session_factory", None) if bootstrap is not None else None
    return scheduler, job_runner_client, session_factory


def _stage_registries(request: Request) -> dict[str, Any]:
    bootstrap = getattr(request.app.state, "bootstrap_context", None)
    if bootstrap is None:
        return {
            "generator_registry": None,
            "solver_registry": None,
            "evaluator_registry": None,
            "algorithm_registry": None,
        }
    return {
        "generator_registry": getattr(bootstrap, "generator_registry", None),
        "solver_registry": getattr(bootstrap, "solver_registry", None),
        "evaluator_registry": getattr(bootstrap, "evaluator_registry", None),
        "algorithm_registry": getattr(bootstrap, "algorithm_registry", None),
    }


def _jsonrpc_ok(req_id: Any, result: dict[str, Any]) -> JSONResponse:
    return JSONResponse(
        status_code=200,
        content={"jsonrpc": "2.0", "id": req_id, "result": jsonable(result)},
    )


def _jsonrpc_err(
    req_id: Any,
    code: int,
    message: str,
    *,
    data: Any = None,
    http_status: int = 200,
) -> JSONResponse:
    err: dict[str, Any] = {"code": code, "message": message}
    if data is not None:
        err["data"] = jsonable(data)
    return JSONResponse(
        status_code=http_status,
        content={"jsonrpc": "2.0", "id": req_id, "error": err},
    )


def _dataset_version_summary(v: Any) -> dict[str, Any]:
    return {
        "id": v.id,
        "dataset_id": v.dataset_id,
        "version_no": v.version_no,
        "timeline": v.timeline,
        "resolution": v.resolution,
        "fields": v.fields,
        "units": v.units,
        "provenance": v.provenance,
        "license": v.license,
        "created_by": v.created_by,
        "created_at": v.created_at,
        "created_reason": v.created_reason,
        "quality_report": v.quality_report,
    }


def _dataset_summary(ds: Any) -> dict[str, Any]:
    return {
        "id": ds.id,
        "project_id": ds.project_id,
        "name": ds.name,
        "description": ds.description,
        "status": ds.status,
        "default_license": ds.default_license,
        "generator_recipe": ds.generator_recipe,
        "created_by": ds.created_by,
        "created_at": ds.created_at,
        "updated_at": ds.updated_at,
    }


_SEMANTICS_DOMAINS: tuple[str, ...] = (
    "finance",
    "planning",
    "calculation_config",
    "evaluation",
    "modeling",
)
_DETAIL_ENUM: tuple[str, ...] = ("summary", "full")
_PLUGIN_KINDS: tuple[str, ...] = (
    "data_generator",
    "generator",
    "solver",
    "evaluator",
    "algorithm",
)
_PLUGIN_KIND_TO_BUCKET: dict[str, str] = {
    "data_generator": "data_generators",
    "generator": "generators",
    "solver": "solvers",
    "evaluator": "evaluators",
    "algorithm": "algorithms",
}
_PROJECT_SECTIONS: tuple[str, ...] = (
    "project",
    "draft_summary",
    "draft_full",
    "configs_status",
    "versions",
)
_TASK_RESULT_SECTIONS: tuple[str, ...] = (
    "solver_summary",
    "metrics_summary",
    "planning_solution",
    "financial_summary",
    "financial_evaluation",
    "evaluator_results",
    "evaluation_reports",
    "hourly_refs",
    "selection",
    "snapshot_refs",
)
_FINANCIAL_SECTIONS: tuple[str, ...] = (
    "evaluation",
    "comparison",
    "annual_net_flows",
    "annual_operation",
    "cost_items",
    "monthly_demand",
    "monthly_tiered_bills",
    "tax_cash",
    "salvage_recoveries",
    "payments_applied",
    "assets",
    "cash_movements",
    "amounts",
    "net_cashflows",
    "construction_units",
)
_ARTIFACT_BASE_KEYS: tuple[str, ...] = (
    "id",
    "kind",
    "stable_id",
    "version",
    "ref",
    "source_origin",
    "approval_status",
    "install_status",
    "uploaded_by",
    "approved_by",
    "approved_at",
    "image_ref",
    "diagnostics",
    "installed",
    "enabled",
    "in_palette",
    "pinned",
    "created_at",
    "updated_at",
)


def _summarize_enabled_device(item: Mapping[str, Any]) -> dict[str, Any]:
    """压缩已启用设备原型卡片，剔除冗长 README/Changelog 与冗余元数据。"""
    meta = item.get("metadata") if isinstance(item.get("metadata"), Mapping) else {}
    dev_sum = (
        meta.get("device_summary")
        if isinstance(meta.get("device_summary"), Mapping)
        else {}
    )
    raw_names = meta.get("names")
    if not isinstance(raw_names, Mapping):
        dev_block = meta.get("device") if isinstance(meta.get("device"), Mapping) else {}
        raw_names = dev_block.get("names") if isinstance(dev_block.get("names"), Mapping) else {}
    ports = [
        {
            "id": p.get("id"),
            "type": p.get("type"),
            "carrier": p.get("carrier"),
            "unit": p.get("unit"),
        }
        for p in (dev_sum.get("ports") or ())
        if isinstance(p, Mapping)
    ]
    key_property_names = [
        str(p["id"])
        for p in (dev_sum.get("key_properties") or ())
        if isinstance(p, Mapping) and p.get("id")
    ]
    raw_seeds = dev_sum.get("seed_datasets")
    if not isinstance(raw_seeds, list):
        raw_seeds = meta.get("seed_datasets") if isinstance(meta.get("seed_datasets"), list) else []
    has_econ = (
        bool(dev_sum["has_economics"])
        if "has_economics" in dev_sum
        else bool(meta.get("has_economics"))
    )
    return {
        "id": item.get("id"),
        "stable_id": item.get("stable_id"),
        "version": item.get("version"),
        "ref": item.get("ref"),
        "names": dict(raw_names),
        "category": dev_sum.get("category") or meta.get("category"),
        "tier": dev_sum.get("tier") or meta.get("tier"),
        "tags": list(dev_sum.get("tags") or meta.get("tags") or ()),
        "asset_origin": dev_sum.get("asset_origin") or meta.get("asset_origin"),
        "carriers": list(dev_sum.get("carriers") or ()),
        "ports": ports,
        "key_property_names": key_property_names,
        "has_economics": has_econ,
        "seed_dataset_count": len(raw_seeds),
        "in_palette": bool(item.get("in_palette")),
        "pinned": bool(item.get("pinned")),
    }


def _summarize_plugin_entry(entry: Mapping[str, Any]) -> dict[str, Any]:
    """压缩阶段插件摘要（省略长 description、parameters_schema 与适用 output_contract）。"""
    params_schema = (
        entry.get("parameters_schema")
        if isinstance(entry.get("parameters_schema"), Mapping)
        else {}
    )
    props = (
        params_schema.get("properties")
        if isinstance(params_schema.get("properties"), Mapping)
        else {}
    )
    summary: dict[str, Any] = {
        "ref": entry.get("ref"),
        "stable_id": entry.get("stable_id"),
        "version": entry.get("version"),
        "consumes": list(entry.get("consumes") or ()),
        "produces": list(entry.get("produces") or ()),
        "parameter_names": sorted(str(k) for k in props.keys()),
    }
    if "name" in entry:
        summary["name"] = entry["name"]
    for opt in ("capabilities", "modes", "precisions", "outputs"):
        if opt in entry:
            summary[opt] = list(entry[opt]) if isinstance(entry[opt], (list, tuple)) else entry[opt]
    return summary


def _build_financial_summary(fin: Any) -> dict[str, Any] | None:
    """从封存 financial_evaluation 原样投影核心经济指标摘要（不复算、保留精度）。"""
    if not isinstance(fin, Mapping):
        return None
    eval_block = fin.get("evaluation") if isinstance(fin.get("evaluation"), Mapping) else {}
    comp = fin.get("comparison") if isinstance(fin.get("comparison"), Mapping) else {}
    available = [key for key in _FINANCIAL_SECTIONS if key in fin]
    return {
        "status": fin.get("status"),
        "perspective": fin.get("perspective"),
        "perspective_description": fin.get("perspective_description", None),
        "currency": fin.get("currency"),
        "price_basis": fin.get("price_basis"),
        "base_year": fin.get("base_year"),
        "profile_id": fin.get("profile_id"),
        "evaluation_years": fin.get("evaluation_years"),
        "construction_period": fin.get("construction_period"),
        "operation_years": fin.get("operation_years"),
        "discount_rate": fin.get("discount_rate"),
        "construction_total": fin.get("construction_total"),
        "construction_total_unit": fin.get("construction_total_unit"),
        "annual_fixed_om": fin.get("annual_fixed_om"),
        "npv": eval_block.get("npv"),
        "npv_unit": eval_block.get("npv_unit"),
        "irr": eval_block.get("irr"),
        "irr_status": eval_block.get("irr_status"),
        "static_payback": eval_block.get("static_payback"),
        "static_payback_unit": eval_block.get("static_payback_unit", None),
        "static_status": eval_block.get("static_status"),
        "dynamic_payback": eval_block.get("dynamic_payback"),
        "dynamic_payback_unit": eval_block.get("dynamic_payback_unit", None),
        "dynamic_status": eval_block.get("dynamic_status"),
        "comparison_mode": comp.get("mode"),
        "available_financial_sections": available,
    }


def _build_evaluation_reports_catalog(reports: Any) -> list[dict[str, Any]]:
    """提取自描述评价报告目录（空集合固定 []）。"""
    if not isinstance(reports, list):
        return []
    catalog: list[dict[str, Any]] = []
    for report in reports:
        if not isinstance(report, Mapping):
            continue
        metrics = report.get("metrics")
        charts = report.get("charts")
        tables = report.get("tables")
        catalog.append(
            {
                "evaluator": report.get("evaluator"),
                "title": report.get("title"),
                "summary": report.get("summary", None),
                "metrics_count": len(metrics) if isinstance(metrics, list) else 0,
                "charts_count": len(charts) if isinstance(charts, list) else 0,
                "tables_count": len(tables) if isinstance(tables, list) else 0,
            }
        )
    return catalog


def _build_hourly_refs_summary(hourly_refs: Any) -> dict[str, Any] | None:
    """提取求解步序列目录摘要（缺失步序列固定返回 None）。"""
    if not isinstance(hourly_refs, list) or not hourly_refs:
        return None
    first = hourly_refs[0]
    if not isinstance(first, Mapping):
        return None
    raw_fields = first.get("fields")
    if isinstance(raw_fields, list):
        series_ids = [str(item) for item in raw_fields]
    elif isinstance(first.get("series"), list):
        series_ids = [
            str(item["series_id"])
            for item in first["series"]
            if isinstance(item, Mapping) and item.get("series_id")
        ]
    else:
        series_ids = []
    rows = first.get("rows")
    return {
        "rows": rows if isinstance(rows, int) and not isinstance(rows, bool) else 0,
        "series_count": len(series_ids),
        "series_ids": series_ids,
    }


def _artifact_base_fields(art: Mapping[str, Any]) -> dict[str, Any]:
    return {key: art.get(key) for key in _ARTIFACT_BASE_KEYS}


def _build_initialize_instructions(mcp_token: McpTokenRecord) -> str:
    """生成紧凑操作指南型 initialize.instructions（S1 增量版，<= 2,000 字符）。"""
    compute_scope = (
        "ENABLED (submit/cancel/retry/select tasks permitted with user authorization)"
        if mcp_token.allow_task_submission
        else "DISABLED (read, modeling, datasets, configs, validation, apply_task_result, "
        "and artifact tools allowed; compute submission & scheme selection blocked)"
    )
    return (
        "pIES is an integrated energy system planning platform.\n\n"
        "Core concepts:\n"
        "- Project: immutable 4-field baseline (resolution, start_year, operation_years, "
        "scenario_mode) + editable draft.\n"
        "- Device prototype vs instance: library templates cloned Copy-on-Drop into a "
        "project (`name` for draft commands/connections; `ref` for planning/assembly).\n"
        "- Dataset: 0-based step CSV or data_generator DAG.\n"
        "- Project version -> CalcSnapshot & Task -> sealed results.\n\n"
        f"Credential compute scope: {compute_scope}.\n\n"
        "Start here:\n"
        "- Inspect projects: list_projects -> get_project (summary includes "
        "devices_summary.ref and configs_status; expand via detail='full' or selectors)\n"
        "- Discover catalog: list_enabled_devices & list_available_plugins (summaries by "
        "default; expand via detail='full' / plugin_ref / get_local_artifact); "
        "list_finance_profiles -> get_finance_profile(profile_id)\n"
        "- Draft commands: call get_draft_command_schema(command_type=...) before "
        "update_project_draft\n"
        "- Semantics & docs: get_platform_semantics(domain=...), list_public_contracts / "
        "get_public_contract, list_help_docs / get_help_doc\n"
        "- Workflows: prompts model_energy_project / clean_excel_to_dataset / "
        "author_device_or_plugin\n"
        "- Results: list_project_tasks -> get_task_result (summary; expand via "
        "financial_sections / sections / detail='full') & get_task_result_series\n\n"
        "Domains (11): Discover, Catalog, Project, Dataset, Modeling, Finance, "
        "Planning & Calc Config, Validation, Computation, Results, Extensions.\n\n"
        "Rules: prefer default summaries; inspect existing state before writing; confirm "
        "material assumptions with the user; submit compute only when user-authorized."
    )


# ---------------------------------------------------------------------------
# S1 只读发现工具实现（每个工具仅委托单一 application 公开门面或 core.schemas）
# ---------------------------------------------------------------------------


def _tool_get_platform_semantics(
    _db: Session, _user: UserRecord, _tok: McpTokenRecord, _req: Request, args: dict[str, Any]
) -> dict[str, Any]:
    data = load_platform_semantics()
    domains = data.get("domains") or {}
    domain = args.get("domain")
    field = args.get("field")
    detail = args.get("detail")

    if domain is None:
        if detail == "full":
            return {"detail": "full", "semantics": data}
        summary_domains: dict[str, Any] = {}
        for dkey, dfields in domains.items():
            entries: list[dict[str, Any]] = []
            if isinstance(dfields, Mapping):
                for fkey, fdef in dfields.items():
                    entry: dict[str, Any] = {"key": fkey}
                    if isinstance(fdef, Mapping) and "label" in fdef:
                        entry["label"] = fdef["label"]
                    entries.append(entry)
            summary_domains[dkey] = {"field_count": len(entries), "fields": entries}
        return {
            "schema": data.get("schema"),
            "schema_version": data.get("schema_version"),
            "detail": "summary",
            "domains": summary_domains,
        }

    if domain not in domains:
        raise NotFoundError(
            f"Unknown semantics domain: {domain}",
            params={"domain": domain, "available": sorted(domains.keys())},
        )
    domain_fields = domains[domain]
    if field is not None:
        if not isinstance(domain_fields, Mapping) or field not in domain_fields:
            raise NotFoundError(
                f"Unknown semantics field: {domain}.{field}",
                params={
                    "domain": domain,
                    "field": field,
                    "available": sorted(domain_fields.keys())
                    if isinstance(domain_fields, Mapping)
                    else [],
                },
            )
        return {
            "schema": data.get("schema"),
            "schema_version": data.get("schema_version"),
            "domain": domain,
            "field": field,
            "definition": domain_fields[field],
        }

    if detail == "summary":
        compact_fields = {
            fkey: {k: v for k, v in fdef.items() if k in ("label", "description")}
            if isinstance(fdef, Mapping)
            else fdef
            for fkey, fdef in domain_fields.items()
        }
        return {
            "schema": data.get("schema"),
            "schema_version": data.get("schema_version"),
            "domain": domain,
            "detail": "summary",
            "fields": compact_fields,
        }
    return {
        "schema": data.get("schema"),
        "schema_version": data.get("schema_version"),
        "domain": domain,
        "detail": "full",
        "fields": domain_fields,
    }


def _tool_get_draft_command_schema(
    _db: Session, _user: UserRecord, _tok: McpTokenRecord, _req: Request, args: dict[str, Any]
) -> dict[str, Any]:
    command_type = args.get("command_type")
    if command_type is None:
        return projects_app.list_draft_command_schemas()
    return projects_app.get_draft_command_schema(command_type)


def _tool_list_public_contracts(
    _db: Session, _user: UserRecord, _tok: McpTokenRecord, _req: Request, _args: dict[str, Any]
) -> dict[str, Any]:
    files = list_contract_schemas()
    return {
        "items": [{"filename": name, "uri": f"pies://contracts/{name}"} for name in files],
        "total": len(files),
    }


def _tool_get_public_contract(
    _db: Session, _user: UserRecord, _tok: McpTokenRecord, _req: Request, args: dict[str, Any]
) -> dict[str, Any]:
    filename = args["filename"].strip()
    allowed = set(list_contract_schemas())
    if filename not in allowed:
        raise NotFoundError(
            f"Public contract schema not found: {filename}",
            params={"filename": filename, "available": sorted(allowed)},
        )
    return {"filename": filename, "content": load_contract_schema(filename)}


def _tool_list_help_docs(
    _db: Session, _user: UserRecord, _tok: McpTokenRecord, _req: Request, args: dict[str, Any]
) -> dict[str, Any]:
    locale = args.get("locale", "zh-CN")
    docs = list_manual_docs(locale)
    return {"locale": locale, "items": docs, "total": len(docs)}


def _tool_get_help_doc(
    _db: Session, _user: UserRecord, _tok: McpTokenRecord, _req: Request, args: dict[str, Any]
) -> dict[str, Any]:
    doc_id = args["doc_id"].strip()
    locale = args.get("locale", "zh-CN")
    try:
        return read_manual_doc(doc_id, locale)
    except FileNotFoundError as exc:
        raise NotFoundError(str(exc), params={"doc_id": doc_id, "locale": locale}) from exc


def _tool_list_enabled_devices(
    db: Session, user: UserRecord, _tok: McpTokenRecord, _req: Request, args: dict[str, Any]
) -> dict[str, Any]:
    catalog = ecosystem_app.list_catalog_artifacts_case(
        db,
        user,
        kind="device_model",
        approval_status="approved",
        category=args.get("category"),
        tier=args.get("tier"),
        carrier=args.get("carrier"),
        has_economics=args.get("has_economics"),
        tag=args.get("tag"),
        in_palette=args.get("in_palette"),
        pinned=args.get("pinned"),
        q=args.get("q"),
    )
    devices = [
        item for item in catalog["items"] if item.get("installed") and item.get("enabled")
    ]
    detail = args.get("detail", "summary")
    if detail == "full":
        return {"devices": devices, "count": len(devices), "detail": "full"}
    summarized = [_summarize_enabled_device(item) for item in devices]
    return {"devices": summarized, "count": len(summarized), "detail": "summary"}


def _tool_list_available_plugins(
    db: Session, user: UserRecord, _tok: McpTokenRecord, req: Request, args: dict[str, Any]
) -> dict[str, Any]:
    buckets = ecosystem_app.get_stage_catalog_case(db, user, **_stage_registries(req))
    kind = args.get("kind")
    plugin_ref = args.get("plugin_ref")
    detail = args.get("detail")

    if plugin_ref is not None:
        search_kinds = (kind,) if kind is not None else _PLUGIN_KINDS
        for pkind in search_kinds:
            bkey = _PLUGIN_KIND_TO_BUCKET[pkind]
            for entry in buckets.get(bkey) or ():
                if isinstance(entry, Mapping) and entry.get("ref") == plugin_ref:
                    return {"kind": pkind, "plugin": entry}
        raise NotFoundError(
            f"Plugin not found: {plugin_ref}",
            params={
                "plugin_ref": plugin_ref,
                **({"kind": kind} if kind is not None else {}),
            },
        )

    resolved_detail = detail or "summary"
    out: dict[str, Any] = {"detail": resolved_detail}
    for pkind, bkey in _PLUGIN_KIND_TO_BUCKET.items():
        raw_items = list(buckets.get(bkey) or ()) if (kind is None or kind == pkind) else []
        if resolved_detail == "full":
            out[bkey] = raw_items
        else:
            out[bkey] = [
                _summarize_plugin_entry(entry)
                for entry in raw_items
                if isinstance(entry, Mapping)
            ]
    return out


def _tool_list_finance_profiles(
    db: Session, user: UserRecord, _tok: McpTokenRecord, _req: Request, _args: dict[str, Any]
) -> dict[str, Any]:
    return config_app.list_finance_profiles_case(db, user)


def _tool_get_finance_profile(
    db: Session, user: UserRecord, _tok: McpTokenRecord, _req: Request, args: dict[str, Any]
) -> dict[str, Any]:
    return config_app.get_finance_profile_case(db, user, args["profile_id"].strip())


def _tool_list_projects(
    db: Session, user: UserRecord, _tok: McpTokenRecord, _req: Request, args: dict[str, Any]
) -> dict[str, Any]:
    items = projects_app.list_visible_projects(db, user, status=args.get("status"))
    return {"projects": items, "total": len(items)}


def _tool_get_project(
    db: Session, user: UserRecord, _tok: McpTokenRecord, _req: Request, args: dict[str, Any]
) -> dict[str, Any]:
    project_id = args["project_id"]
    device_name = args.get("device_name")
    sections = args.get("sections")
    detail = args.get("detail")

    if device_name is not None:
        return projects_app.get_project_summary_view(
            db, user, project_id, device_name=device_name
        )
    if sections is not None:
        want = set(sections)
        view = projects_app.get_project_summary_view(
            db,
            user,
            project_id,
            include_full_draft="draft_full" in want,
            include_versions="versions" in want,
        )
        out: dict[str, Any] = {"project_id": project_id, "sections": list(sections)}
        for sec in sections:
            out[sec] = view[sec]
        return out
    if detail == "full":
        view = projects_app.get_project_summary_view(
            db, user, project_id, include_full_draft=True, include_versions=True
        )
        return {
            "detail": "full",
            "project": view["project"],
            "draft": view["draft_full"],
            "versions": view["versions"],
            "configs_status": view["configs_status"],
            "my_role": view["my_role"],
        }
    view = projects_app.get_project_summary_view(db, user, project_id)
    return {
        "detail": "summary",
        "project": view["project"],
        "my_role": view["my_role"],
        "draft": view["draft_summary"],
        "configs_status": view["configs_status"],
        "versions_summary": view["versions_summary"],
    }


def _tool_get_project_finance_profile(
    db: Session, user: UserRecord, _tok: McpTokenRecord, _req: Request, args: dict[str, Any]
) -> dict[str, Any]:
    return config_app.get_project_profile_case(db, user, args["project_id"])


def _tool_get_project_effective_finance(
    db: Session, user: UserRecord, _tok: McpTokenRecord, _req: Request, args: dict[str, Any]
) -> dict[str, Any]:
    return config_app.get_effective_finance_case(db, user, args["project_id"])


def _tool_get_project_planning_config(
    db: Session, user: UserRecord, _tok: McpTokenRecord, _req: Request, args: dict[str, Any]
) -> dict[str, Any]:
    return config_app.get_planning_config_case(db, user, args["project_id"])


def _tool_get_project_calculation_config(
    db: Session, user: UserRecord, _tok: McpTokenRecord, _req: Request, args: dict[str, Any]
) -> dict[str, Any]:
    return config_app.get_calculation_config_case(db, user, args["project_id"])


def _tool_list_project_datasets(
    db: Session, user: UserRecord, _tok: McpTokenRecord, _req: Request, args: dict[str, Any]
) -> dict[str, Any]:
    items = datasets_app.list_datasets_case(db, user, project_id=args["project_id"])
    return {
        "datasets": [
            {
                "dataset": _dataset_summary(item["dataset"]),
                "latest_version": (
                    _dataset_version_summary(item["latest_version"])
                    if item["latest_version"] is not None
                    else None
                ),
                "generation_status": item.get("generation_status", "source"),
            }
            for item in items
        ],
        "total": len(items),
    }


def _tool_get_dataset_regeneration_status(
    db: Session, user: UserRecord, _tok: McpTokenRecord, _req: Request, args: dict[str, Any]
) -> dict[str, Any]:
    return datasets_app.get_dataset_regeneration_status_case(
        db, user, project_id=args["project_id"]
    )


def _tool_get_dataset_profile(
    db: Session, user: UserRecord, _tok: McpTokenRecord, _req: Request, args: dict[str, Any]
) -> dict[str, Any]:
    return datasets_app.get_dataset_profile_case(
        db,
        user,
        project_id=args["project_id"],
        dataset_id=args["dataset_id"],
        version_no=args["version_no"],
        column=args.get("column"),
        start=args.get("start"),
        window=args.get("window", "first_week"),
    )


def _tool_validate_project(
    db: Session, user: UserRecord, _tok: McpTokenRecord, _req: Request, args: dict[str, Any]
) -> dict[str, Any]:
    return validations_app.preview_validation_case(db, user, args["project_id"])


def _tool_list_project_tasks(
    db: Session, user: UserRecord, _tok: McpTokenRecord, _req: Request, args: dict[str, Any]
) -> dict[str, Any]:
    return tasks_app.list_tasks(
        db,
        user,
        args["project_id"],
        task_type=args.get("task_type"),
        status=args.get("status"),
        outcome=args.get("outcome"),
        cursor=args.get("cursor"),
        limit=args.get("limit", 20),
    )


def _tool_get_task_detail(
    db: Session, user: UserRecord, _tok: McpTokenRecord, _req: Request, args: dict[str, Any]
) -> dict[str, Any]:
    return {"task": tasks_app.task_detail(db, user, args["project_id"], args["task_id"])}


def _tool_get_task_result(
    db: Session, user: UserRecord, _tok: McpTokenRecord, _req: Request, args: dict[str, Any]
) -> dict[str, Any]:
    full = results_app.result_view(db, user, args["project_id"], args["task_id"])
    detail = args.get("detail")
    sections = args.get("sections")
    financial_sections = args.get("financial_sections")

    if detail == "full":
        return {"detail": "full", "result": full}

    if sections is not None or financial_sections is not None:
        out: dict[str, Any] = {
            "project_id": args["project_id"],
            "task_id": args["task_id"],
            "task": full["task"],
            "evidence_status": full["evidence_status"],
        }
        if sections is not None:
            out["sections"] = list(sections)
            for sec in sections:
                if sec == "financial_summary":
                    out["financial_summary"] = _build_financial_summary(
                        full.get("financial_evaluation")
                    )
                    out["financial_absence"] = full.get("financial_absence")
                elif sec == "financial_evaluation":
                    out["financial_evaluation"] = full.get("financial_evaluation")
                    out["financial_absence"] = full.get("financial_absence")
                else:
                    out[sec] = full.get(sec)
        if financial_sections is not None:
            fin = full.get("financial_evaluation")
            out["financial_absence"] = full.get("financial_absence")
            if isinstance(fin, Mapping):
                out["financial_sections"] = {key: fin.get(key) for key in financial_sections}
            else:
                out["financial_sections"] = None
        return out

    return {
        "detail": "summary",
        "result": {
            "task": full["task"],
            "evidence_status": full["evidence_status"],
            "evidence": full["evidence"],
            "snapshot_refs": full["snapshot_refs"],
            "selection": full["selection"],
            "solver_summary": full["solver_summary"],
            "metrics_summary": full["metrics_summary"],
            "planning_solution": full["planning_solution"],
            "financial_absence": full["financial_absence"],
            "financial_summary": _build_financial_summary(full.get("financial_evaluation")),
            "evaluator_results": full["evaluator_results"],
            "evaluation_reports_catalog": _build_evaluation_reports_catalog(
                full.get("evaluation_reports")
            ),
            "hourly_refs_summary": _build_hourly_refs_summary(full.get("hourly_refs")),
        },
    }


def _tool_get_task_result_series(
    db: Session, user: UserRecord, _tok: McpTokenRecord, _req: Request, args: dict[str, Any]
) -> dict[str, Any]:
    return results_app.read_task_hourly(
        db,
        user,
        args["project_id"],
        args["task_id"],
        field=args["field"].strip(),
        start=args.get("start", 0),
        end=args.get("end"),
        limit=args.get("limit", 1000),
    )


def _tool_get_task_inputs(
    db: Session, user: UserRecord, _tok: McpTokenRecord, _req: Request, args: dict[str, Any]
) -> dict[str, Any]:
    return {"inputs": tasks_app.task_inputs(db, user, args["project_id"], args["task_id"])}


# ---------------------------------------------------------------------------
# S2 项目建模、数据上传、配置与后处理编排工具（默认 MCP 凭证允许）
# ---------------------------------------------------------------------------


def _decode_csv_payload(args: dict[str, Any]) -> bytes:
    """将纯载荷 UTF-8 文本或 Base64 字节流解码为 CSV 字节，复用上传大小上限（严禁服务端路径）。"""
    csv_text = args.get("csv_text")
    csv_base64 = args.get("csv_base64")
    if csv_text is not None:
        raw = csv_text.encode("utf-8")
    else:
        assert isinstance(csv_base64, str)
        max_b64_chars = ((MAX_UPLOAD_BYTES + 2) // 3) * 4 + 16
        if len(csv_base64) > max_b64_chars:
            raise http_error(413, "API-REQ-001", "ies.error.file_too_large", max_bytes=MAX_UPLOAD_BYTES)
        try:
            raw = base64.b64decode(csv_base64, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise http_error(
                400, "API-REQ-001", "ies.error.invalid_base64", field="csv_base64"
            ) from exc
    if not raw:
        raise http_error(400, "API-REQ-001", "ies.error.empty_file")
    if len(raw) > MAX_UPLOAD_BYTES:
        raise http_error(413, "API-REQ-001", "ies.error.file_too_large", max_bytes=MAX_UPLOAD_BYTES)
    return raw


def _tool_create_project(
    db: Session, user: UserRecord, _tok: McpTokenRecord, _req: Request, args: dict[str, Any]
) -> dict[str, Any]:
    project = projects_app.create_project(
        db,
        user,
        name=args["name"],
        currency=args.get("currency", "CNY"),
        baseline_resolution=args["baseline_resolution"],
        baseline_start_year=args["baseline_start_year"],
        baseline_operation_years=args["baseline_operation_years"],
        baseline_scenario_mode=args.get("baseline_scenario_mode", "single"),
        description=args.get("description"),
    )
    return {"project": projects_app.project_to_dict(project), "my_role": "owner"}


def _tool_clone_project(
    db: Session, user: UserRecord, _tok: McpTokenRecord, _req: Request, args: dict[str, Any]
) -> dict[str, Any]:
    return projects_app.clone_project_case(
        db,
        user,
        args["project_id"],
        name=args.get("name"),
        description=args.get("description"),
    )


def _tool_archive_project(
    db: Session, user: UserRecord, _tok: McpTokenRecord, _req: Request, args: dict[str, Any]
) -> dict[str, Any]:
    return projects_app.archive_project_case(db, user, args["project_id"])


def _tool_unarchive_project(
    db: Session, user: UserRecord, _tok: McpTokenRecord, _req: Request, args: dict[str, Any]
) -> dict[str, Any]:
    return projects_app.unarchive_project_case(db, user, args["project_id"])


def _tool_create_dataset(
    db: Session, user: UserRecord, _tok: McpTokenRecord, _req: Request, args: dict[str, Any]
) -> dict[str, Any]:
    ds = datasets_app.create_dataset_case(
        db,
        user,
        project_id=args["project_id"],
        name=args["name"],
        source_category=args.get("source_category"),
        license=args.get("license"),
        provenance=args.get("provenance"),
        description=args.get("description"),
        generator_recipe=args.get("generator_recipe"),
    )
    return {"dataset": _dataset_summary(ds)}


def _tool_update_dataset_generator_recipe(
    db: Session, user: UserRecord, _tok: McpTokenRecord, _req: Request, args: dict[str, Any]
) -> dict[str, Any]:
    ds = datasets_app.update_dataset_generator_recipe_case(
        db,
        user,
        project_id=args["project_id"],
        dataset_id=args["dataset_id"],
        generator_recipe=args["generator_recipe"],
    )
    return {"dataset": _dataset_summary(ds)}


def _tool_delete_dataset(
    db: Session, user: UserRecord, _tok: McpTokenRecord, _req: Request, args: dict[str, Any]
) -> dict[str, Any]:
    outcome = datasets_app.delete_dataset_case(
        db,
        user,
        project_id=args["project_id"],
        dataset_id=args["dataset_id"],
    )
    return {"dataset_id": args["dataset_id"], "outcome": outcome}


def _tool_regenerate_project_datasets(
    db: Session, user: UserRecord, _tok: McpTokenRecord, _req: Request, args: dict[str, Any]
) -> dict[str, Any]:
    return datasets_app.trigger_dataset_regeneration_case(
        db, user, project_id=args["project_id"]
    )


def _tool_upload_dataset_version(
    db: Session, user: UserRecord, _tok: McpTokenRecord, _req: Request, args: dict[str, Any]
) -> dict[str, Any]:
    data_bytes = _decode_csv_payload(args)
    meta: dict[str, Any] = {}
    if args.get("source_category") is not None:
        meta["source_category"] = args["source_category"]
    if args.get("license") is not None:
        meta["license"] = args["license"]
    if args.get("created_reason") is not None:
        meta["created_reason"] = args["created_reason"]
    if args.get("provenance") is not None:
        meta["provenance"] = args["provenance"]
    if args.get("conversion_note") is not None:
        meta["conversion_note"] = args["conversion_note"]

    version = datasets_app.upload_dataset_version_case(
        db,
        user,
        project_id=args["project_id"],
        dataset_id=args["dataset_id"],
        resolution=args["resolution"],
        data=data_bytes,
        meta=meta,
    )
    return {
        "dataset_version": _dataset_version_summary(version),
        "quality_report": version.quality_report,
        "diagnostics": (version.quality_report or {}).get("diagnostics", []),
    }


def _tool_update_project_draft(
    db: Session, user: UserRecord, _tok: McpTokenRecord, _req: Request, args: dict[str, Any]
) -> dict[str, Any]:
    return projects_app.update_draft(db, user, args["project_id"], args["commands"])


def _tool_register_finance_profile(
    db: Session, user: UserRecord, _tok: McpTokenRecord, _req: Request, args: dict[str, Any]
) -> dict[str, Any]:
    return config_app.register_finance_profile_case(db, user, args["finance_profile"])


def _tool_set_project_finance_profile(
    db: Session, user: UserRecord, _tok: McpTokenRecord, _req: Request, args: dict[str, Any]
) -> dict[str, Any]:
    return config_app.set_project_profile_case(db, user, args["project_id"], args["profile_ref"])


def _tool_get_project_finance_overrides(
    db: Session, user: UserRecord, _tok: McpTokenRecord, _req: Request, args: dict[str, Any]
) -> dict[str, Any]:
    return config_app.get_finance_overrides_case(db, user, args["project_id"])


def _tool_save_project_finance_overrides(
    db: Session, user: UserRecord, _tok: McpTokenRecord, _req: Request, args: dict[str, Any]
) -> dict[str, Any]:
    return config_app.save_finance_overrides_case(
        db, user, args["project_id"], args["finance_overrides"]
    )


def _tool_clear_project_finance_overrides(
    db: Session, user: UserRecord, _tok: McpTokenRecord, _req: Request, args: dict[str, Any]
) -> dict[str, Any]:
    return config_app.delete_finance_overrides_case(db, user, args["project_id"])


def _tool_save_project_planning_config(
    db: Session, user: UserRecord, _tok: McpTokenRecord, _req: Request, args: dict[str, Any]
) -> dict[str, Any]:
    return config_app.save_planning_config_case(
        db, user, args["project_id"], args["planning_config"]
    )


def _tool_save_project_calculation_config(
    db: Session, user: UserRecord, _tok: McpTokenRecord, req: Request, args: dict[str, Any]
) -> dict[str, Any]:
    return config_app.save_calculation_config_case(
        db,
        user,
        args["project_id"],
        args["calculation_config"],
        **_stage_registries(req),
    )


def _tool_create_project_version(
    db: Session, user: UserRecord, _tok: McpTokenRecord, _req: Request, args: dict[str, Any]
) -> dict[str, Any]:
    version = projects_app.create_version(
        db,
        user,
        args["project_id"],
        args["name"],
        args.get("description"),
        args.get("reason", "manual_save"),
    )
    return {"version": projects_app.version_to_dict(version)}


def _tool_restore_project_version(
    db: Session, user: UserRecord, _tok: McpTokenRecord, _req: Request, args: dict[str, Any]
) -> dict[str, Any]:
    return projects_app.restore_version(
        db,
        user,
        args["project_id"],
        args["version_id"],
        name=args.get("name"),
        description=args.get("description"),
    )


def _tool_apply_task_result(
    db: Session, user: UserRecord, _tok: McpTokenRecord, _req: Request, args: dict[str, Any]
) -> dict[str, Any]:
    return projects_app.apply_scheme(
        db,
        user,
        args["project_id"],
        args["task_id"],
        solution_id=args["solution_id"],
        name=args.get("name"),
        description=args.get("description"),
    )


# ---------------------------------------------------------------------------
# S2 受控计算调度与方案决策工具（必须 allow_task_submission=True）
# ---------------------------------------------------------------------------


def _tool_submit_task(
    db: Session, user: UserRecord, tok: McpTokenRecord, req: Request, args: dict[str, Any]
) -> dict[str, Any]:
    return tasks_app.submit_task_case(
        db,
        user,
        args["project_id"],
        args["task_type"],
        config=args["config"],
        idempotency_key=args.get("idempotency_key"),
        evaluation=args["evaluation"],
        confirmation_channel="mcp_token",
        mcp_token_id=tok.id,
        **_stage_registries(req),
    )


def _tool_cancel_task(
    db: Session, user: UserRecord, _tok: McpTokenRecord, _req: Request, args: dict[str, Any]
) -> dict[str, Any]:
    reason = args.get("reason") or "user_cancel"
    result = tasks_app.cancel_user_task(db, user, args["project_id"], args["task_id"], reason)
    task = result["task"]
    return {"task": task, "cancel_status": task["status"], "diagnostic": "cancel_ok"}


def _tool_retry_task(
    db: Session, user: UserRecord, tok: McpTokenRecord, _req: Request, args: dict[str, Any]
) -> dict[str, Any]:
    return tasks_app.retry_user_task(
        db,
        user,
        args["project_id"],
        args["task_id"],
        channel="mcp_token",
        mcp_token_id=tok.id,
    )


def _tool_retry_task_evaluator(
    db: Session, user: UserRecord, tok: McpTokenRecord, _req: Request, args: dict[str, Any]
) -> dict[str, Any]:
    return results_app.retry_evaluator_case(
        db,
        user,
        args["project_id"],
        args["task_id"],
        evaluator=args["evaluator"].strip(),
        idempotency_key=args.get("idempotency_key"),
        channel="mcp_token",
        mcp_token_id=tok.id,
    )


def _tool_select_task_result(
    db: Session, user: UserRecord, tok: McpTokenRecord, _req: Request, args: dict[str, Any]
) -> dict[str, Any]:
    return results_app.select_task_result_case(
        db,
        user,
        args["project_id"],
        args["task_id"],
        args["solution_id"],
        args.get("selection_type", "adopt"),
        reference_rule=args.get("reference_rule"),
        reason=args.get("reason"),
        channel="mcp_token",
        mcp_token_id=tok.id,
    )


# ---------------------------------------------------------------------------
# S3 制品开发静态校验、本地目录标准入库与自检诊断查询工具（默认 MCP 凭证允许）
# ---------------------------------------------------------------------------


def _decode_device_payload(args: dict[str, Any]) -> tuple[bytes, bool]:
    """将 UTF-8 YAML 文本或 Base64 `.device.yaml` / `.device.zip` 解码为字节流与是否 ZIP 标志。"""
    zip_b64 = args.get("zip_base64")
    if zip_b64 is not None:
        max_bytes = ecosystem_app.MAX_DEVICE_PACKAGE_BYTES
        max_b64_chars = ((max_bytes + 2) // 3) * 4 + 16
        if len(zip_b64) > max_b64_chars:
            raise http_error(413, "API-REQ-001", "ies.error.file_too_large", max_bytes=max_bytes)
        try:
            raw = base64.b64decode(zip_b64, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise http_error(
                400, "API-REQ-001", "ies.error.invalid_base64", field="zip_base64"
            ) from exc
        if not raw:
            raise http_error(400, "API-REQ-001", "ies.error.empty_file")
        if len(raw) > max_bytes:
            raise http_error(413, "API-REQ-001", "ies.error.file_too_large", max_bytes=max_bytes)
        return raw, True

    max_bytes = ecosystem_app.MAX_DEVICE_YAML_BYTES
    yaml_text = args.get("yaml_text")
    yaml_base64 = args.get("yaml_base64")
    if yaml_text is not None:
        raw = yaml_text.encode("utf-8")
    else:
        assert isinstance(yaml_base64, str)
        max_b64_chars = ((max_bytes + 2) // 3) * 4 + 16
        if len(yaml_base64) > max_b64_chars:
            raise http_error(413, "API-REQ-001", "ies.error.file_too_large", max_bytes=max_bytes)
        try:
            raw = base64.b64decode(yaml_base64, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise http_error(
                400, "API-REQ-001", "ies.error.invalid_base64", field="yaml_base64"
            ) from exc
    if not raw:
        raise http_error(400, "API-REQ-001", "ies.error.empty_file")
    if len(raw) > max_bytes:
        raise http_error(413, "API-REQ-001", "ies.error.file_too_large", max_bytes=max_bytes)
    return raw, False


def _decode_plugin_zip_base64(raw_b64: str) -> bytes:
    """将纯载荷 Base64 字符串解码为插件 ZIP 字节，复用插件归档大小上限（严禁服务端路径）。"""
    max_bytes = ecosystem_app.MAX_PLUGIN_ZIP_BYTES
    max_b64_chars = ((max_bytes + 2) // 3) * 4 + 16
    if len(raw_b64) > max_b64_chars:
        raise http_error(413, "API-REQ-001", "ies.error.file_too_large", max_bytes=max_bytes)
    try:
        raw = base64.b64decode(raw_b64, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise http_error(
            400, "API-REQ-001", "ies.error.invalid_base64", field="zip_base64"
        ) from exc
    if not raw:
        raise http_error(400, "API-REQ-001", "ies.error.empty_file")
    if len(raw) > max_bytes:
        raise http_error(413, "API-REQ-001", "ies.error.file_too_large", max_bytes=max_bytes)
    return raw


def _tool_validate_device_model(
    _db: Session, _user: UserRecord, _tok: McpTokenRecord, _req: Request, args: dict[str, Any]
) -> dict[str, Any]:
    raw, is_zip = _decode_device_payload(args)
    if is_zip:
        return ecosystem_app.validate_device_model_case(zip_bytes=raw)
    return ecosystem_app.validate_device_model_case(yaml_text=raw)


def _tool_validate_plugin_package(
    _db: Session, _user: UserRecord, _tok: McpTokenRecord, _req: Request, args: dict[str, Any]
) -> dict[str, Any]:
    if "zip_base64" in args:
        return ecosystem_app.validate_plugin_package_case(
            zip_bytes=_decode_plugin_zip_base64(args["zip_base64"])
        )
    return ecosystem_app.validate_plugin_package_case(files=args["files"])


def _tool_import_device_model(
    db: Session, user: UserRecord, _tok: McpTokenRecord, _req: Request, args: dict[str, Any]
) -> dict[str, Any]:
    raw, is_zip = _decode_device_payload(args)
    return ecosystem_app.import_device_model_case(
        db,
        user,
        yaml_text=b"" if is_zip else raw,
        zip_bytes=raw if is_zip else None,
        revision=args.get("revision"),
        source_origin=args.get("source_origin", "local_upload"),
    )


def _tool_import_plugin_package(
    db: Session, user: UserRecord, _tok: McpTokenRecord, request: Request, args: dict[str, Any]
) -> dict[str, Any]:
    scheduler, job_runner_client, session_factory = _runtime_handles(request)
    wait_for_build = True if scheduler is None else bool(args.get("wait_for_build", True))
    zip_bytes = (
        _decode_plugin_zip_base64(args["zip_base64"]) if "zip_base64" in args else None
    )
    files = None if zip_bytes is not None else args["files"]
    return ecosystem_app.upload_plugin_zip_case(
        db,
        user,
        zip_bytes=zip_bytes,
        files=files,
        source_origin=args.get("source_origin", "local_upload"),
        scheduler=scheduler,
        job_runner_client=job_runner_client,
        session_factory=session_factory,
        wait_for_build=wait_for_build,
        allow_replace_build_failed=True,
    )


def _tool_list_local_artifacts(
    db: Session, user: UserRecord, _tok: McpTokenRecord, _req: Request, args: dict[str, Any]
) -> dict[str, Any]:
    return ecosystem_app.list_catalog_artifacts_case(
        db,
        user,
        kind=args.get("kind"),
        approval_status=args.get("approval_status"),
    )


def _tool_get_local_artifact(
    db: Session, user: UserRecord, _tok: McpTokenRecord, _req: Request, args: dict[str, Any]
) -> dict[str, Any]:
    detail = args.get("detail", "summary")
    if detail == "full":
        full_view = ecosystem_app.get_artifact_detail_case(db, user, args["artifact_id"])
        return {
            "detail": "full",
            "artifact": _artifact_base_fields(full_view["artifact"]),
            "specs": full_view["specs"],
        }
    art = ecosystem_app.get_catalog_artifact_case(db, user, args["artifact_id"])
    base = _artifact_base_fields(art)
    meta = art.get("metadata") if isinstance(art.get("metadata"), Mapping) else {}
    if art.get("kind") == "device_model":
        base["device_summary"] = (
            dict(meta.get("device_summary"))
            if isinstance(meta.get("device_summary"), Mapping)
            else {}
        )
    else:
        params_schema = (
            meta.get("parameters_schema")
            if isinstance(meta.get("parameters_schema"), Mapping)
            else {}
        )
        props = (
            params_schema.get("properties")
            if isinstance(params_schema.get("properties"), Mapping)
            else {}
        )
        plugin_summary: dict[str, Any] = {
            "consumes": list(meta.get("consumes") or ()),
            "produces": list(meta.get("produces") or ()),
            "parameter_names": sorted(str(k) for k in props.keys()),
        }
        for opt in ("capabilities", "modes", "precisions", "outputs"):
            if opt in meta and meta[opt] is not None:
                plugin_summary[opt] = (
                    list(meta[opt]) if isinstance(meta[opt], (list, tuple)) else meta[opt]
                )
        base["plugin_summary"] = plugin_summary
    return {"detail": "summary", "artifact": base}


def _tool_install_local_artifact(
    db: Session, user: UserRecord, _tok: McpTokenRecord, _req: Request, args: dict[str, Any]
) -> dict[str, Any]:
    return {
        "artifact": ecosystem_app.install_artifact_for_user_case(
            db,
            user,
            args["artifact_id"],
            enabled=bool(args.get("enabled", True)),
        )
    }


def _tool_set_artifact_preferences(
    db: Session, user: UserRecord, _tok: McpTokenRecord, _req: Request, args: dict[str, Any]
) -> dict[str, Any]:
    return {
        "artifact": ecosystem_app.set_member_artifact_preferences_case(
            db,
            user,
            args["artifact_id"],
            in_palette=args.get("in_palette"),
            pinned=args.get("pinned"),
        )
    }


def _tool_save_device_to_library(
    db: Session, user: UserRecord, _tok: McpTokenRecord, _req: Request, args: dict[str, Any]
) -> dict[str, Any]:
    return {
        "artifact": projects_app.save_device_to_library_case(
            db,
            user,
            args["project_id"],
            args["device_name"],
            slug=args["slug"],
            category=args["category"],
            tier=args.get("tier", "specialized"),
            tags=tuple(args.get("tags") or ()),
            include_economics=bool(args.get("include_economics", False)),
            include_seed_data=bool(args.get("include_seed_data", False)),
            revision=int(args.get("revision", 1)),
        )
    }


ToolHandler = Callable[[Session, UserRecord, McpTokenRecord, Request, dict[str, Any]], dict[str, Any]]


@dataclass(frozen=True)
class _ToolSpec:
    name: str
    description: str
    input_schema: dict[str, Any]
    handler: ToolHandler
    requires_task_submission: bool = False


_PROJECT_ID_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["project_id"],
    "properties": {"project_id": {"type": "integer", "minimum": 1}},
    "additionalProperties": False,
}

_TASK_REF_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["project_id", "task_id"],
    "properties": {
        "project_id": {"type": "integer", "minimum": 1},
        "task_id": {"type": "integer", "minimum": 1},
    },
    "additionalProperties": False,
}

_IDEMPOTENCY_KEY_SCHEMA: dict[str, Any] = {
    "type": "string",
    "minLength": 1,
    "maxLength": 128,
    "pattern": IDEMPOTENCY_KEY_RE,
}

_PROFILE_REF_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["id"],
    "properties": {
        "id": {
            "type": "string",
            "minLength": 1,
            "description": (
                "Regional business profile_id string returned by list_finance_profiles "
                "(e.g. 'cn_industrial_park_2026'), NOT the numeric database row id."
            ),
        }
    },
    "additionalProperties": False,
}

_GENERATOR_RECIPE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["plugin_ref"],
    "properties": {
        "plugin_ref": {
            "type": "string",
            "minLength": 1,
            "description": (
                "Enabled data_generator plugin ref (<id>@<version>) from "
                "list_available_plugins(kind='data_generator')."
            ),
        },
        "parameters": {
            "type": "object",
            "description": (
                "Plugin parameters matching the plugin's parameters_schema; upstream "
                "dataset column references use {dataset_id, column}."
            ),
        },
        "seed": {
            "type": ["integer", "null"],
            "description": "Optional integer RNG seed (booleans rejected).",
        },
    },
    "additionalProperties": False,
}

_COMPARISON_COMPARABILITY_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["service_basis", "differences"],
    "properties": {
        "service_basis": {"type": "string", "minLength": 1},
        "differences": {"type": "string", "minLength": 1},
    },
    "additionalProperties": False,
}

_COMPARISON_TASK_RESULT_BASELINE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["kind", "task_id", "evidence_id"],
    "properties": {
        "kind": {"const": "task_result"},
        "task_id": {"type": "integer", "minimum": 1},
        "evidence_id": {"type": "integer", "minimum": 1},
    },
    "additionalProperties": False,
}

_COMPARISON_DECLARED_REFERENCE_BASELINE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["kind", "currency", "evaluation_years", "annual_net_flows", "facts"],
    "properties": {
        "kind": {"const": "declared"},
        "currency": {"type": "string", "enum": ["CNY", "USD"]},
        "evaluation_years": {"type": "integer", "minimum": 1},
        "annual_net_flows": {"type": "null"},
        "facts": {"type": "object"},
    },
    "additionalProperties": False,
}

_COMPARISON_DECLARED_DIFFERENCE_BASELINE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["kind", "currency", "evaluation_years", "annual_net_flows", "facts"],
    "properties": {
        "kind": {"const": "declared"},
        "currency": {"type": "string", "enum": ["CNY", "USD"]},
        "evaluation_years": {"type": "integer", "minimum": 1},
        "annual_net_flows": {
            "type": "array",
            "items": {"type": "string", "minLength": 1},
            "description": (
                "Array of E + 1 signed decimal fixed-point amount strings matching "
                "candidate currency and evaluation_years."
            ),
        },
        "facts": {"type": "object"},
    },
    "additionalProperties": False,
}

_EVALUATION_INPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": [
        "evaluation_years",
        "construction_period",
        "operation_years",
        "discount_rate",
        "construction_payments",
    ],
    "properties": {
        "evaluation_years": {
            "type": "integer",
            "minimum": 1,
            "description": "Total evaluation horizon (must equal construction_period + operation_years).",
        },
        "construction_period": {
            "type": "integer",
            "minimum": 0,
            "description": "Non-negative integer construction period in years (0 allowed explicitly).",
        },
        "operation_years": {
            "type": "integer",
            "minimum": 1,
            "description": "Positive integer operating horizon matching project_baseline.operation_years.",
        },
        "discount_rate": {
            "type": "number",
            "minimum": 0,
            "maximum": 1,
            "description": "Canonical discount rate in [0, 1].",
        },
        "construction_payments": {
            "type": "array",
            "minItems": 1,
            "items": {
                "type": "object",
                "required": ["t", "ratio"],
                "properties": {
                    "t": {
                        "type": "integer",
                        "minimum": 0,
                        "description": "Integer payment year in 0..construction_period.",
                    },
                    "ratio": {
                        "type": "number",
                        "minimum": 0,
                        "maximum": 1,
                        "description": "Payment share as a JSON number in [0, 1]; all ratios must sum to 1.",
                    },
                },
                "additionalProperties": False,
            },
        },
        "comparison": {
            "oneOf": [
                {
                    "type": "object",
                    "required": ["mode"],
                    "properties": {"mode": {"const": "absolute"}},
                    "additionalProperties": False,
                },
                {
                    "type": "object",
                    "required": ["mode", "baseline", "facts", "comparability"],
                    "properties": {
                        "mode": {"const": "reference"},
                        "baseline": {
                            "oneOf": [
                                _COMPARISON_TASK_RESULT_BASELINE_SCHEMA,
                                _COMPARISON_DECLARED_REFERENCE_BASELINE_SCHEMA,
                            ]
                        },
                        "facts": {"type": "object"},
                        "comparability": _COMPARISON_COMPARABILITY_SCHEMA,
                    },
                    "additionalProperties": False,
                },
                {
                    "type": "object",
                    "required": ["mode", "baseline", "facts", "comparability"],
                    "properties": {
                        "mode": {"const": "difference"},
                        "baseline": {
                            "oneOf": [
                                _COMPARISON_TASK_RESULT_BASELINE_SCHEMA,
                                _COMPARISON_DECLARED_DIFFERENCE_BASELINE_SCHEMA,
                            ]
                        },
                        "facts": {"type": "object"},
                        "comparability": _COMPARISON_COMPARABILITY_SCHEMA,
                    },
                    "additionalProperties": False,
                },
            ],
            "description": (
                "Optional financial comparison mode (absolute, reference, or difference). "
                "Omission defaults to absolute."
            ),
        },
    },
    "additionalProperties": False,
    "description": (
        "Mandatory top-level evaluation confirmation inputs (evaluation_years, "
        "construction_period, operation_years, discount_rate, construction_payments, "
        "optional comparison; does NOT accept maintenance_expenses, which belongs in "
        "new devices' economics.maintenance[])."
    ),
}

_FINANCE_PROFILE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": [
        "schema",
        "schema_version",
        "profile",
        "credit_pools",
        "tax_categories",
        "surtaxes",
        "income_tax",
        "net_cashflows",
    ],
    "properties": {
        "schema": {"const": "ies.finance-profile"},
        "schema_version": {"const": "1.0.0"},
        "profile": {
            "type": "object",
            "required": ["id", "region", "currency", "base_year", "price_basis"],
            "properties": {
                "id": {"type": "string", "minLength": 1},
                "region": {"type": "string", "minLength": 1},
                "currency": {"type": "string", "enum": ["CNY", "USD"]},
                "base_year": {"type": "integer", "minimum": 1900, "maximum": 2999},
                "price_basis": {"type": "string", "enum": ["tax_inclusive", "tax_exclusive"]},
            },
            "additionalProperties": False,
        },
        "credit_pools": {"type": "object"},
        "tax_categories": {"type": "object"},
        "surtaxes": {"type": "object"},
        "income_tax": {"type": "object"},
        "net_cashflows": {"type": "object"},
        "amounts": {"type": "object"},
        "cash_movements": {"type": "object"},
        "assets": {"type": "object"},
    },
    "additionalProperties": False,
    "description": (
        "Regional generic ies.finance-profile@1.0.0 document. "
        "See get_help_doc(doc_id='finance-yaml') for detailed section rules."
    ),
}

_FINANCE_OVERRIDES_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["schema", "schema_version", "profile_ref"],
    "properties": {
        "schema": {"const": "ies.finance-overrides"},
        "schema_version": {"const": "1.0.0"},
        "profile_ref": _PROFILE_REF_SCHEMA,
        "credit_pools": {"type": "object"},
        "tax_categories": {"type": "object"},
        "surtaxes": {"type": "object"},
        "income_tax": {"type": "object"},
        "net_cashflows": {"type": "object"},
        "amounts": {"type": "object"},
        "cash_movements": {"type": "object"},
        "assets": {"type": "object"},
    },
    "additionalProperties": False,
    "description": (
        "Project-level sparse ies.finance-overrides@1.0.0 document. "
        "See get_help_doc(doc_id='finance-yaml') for override rules."
    ),
}

_PLANNING_CONFIG_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["objective", "variables"],
    "properties": {
        "objective": {"type": "object"},
        "variables": {"type": "object", "minProperties": 1},
        "constraints": {"type": "object"},
        "construction_units": {"type": "object"},
    },
    "additionalProperties": False,
    "description": (
        "PlanningConfig object (NO schema/schema_version headers). Declares objective, "
        "non-empty variables, and optional constraints/construction_units; see "
        "get_help_doc(doc_id='assembly-yaml')."
    ),
}

_CALCULATION_CONFIG_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": [
        "schema",
        "schema_version",
        "mode",
        "generator",
        "solver",
        "algorithm",
        "evaluators",
        "precision",
        "time_limit_seconds",
        "options",
        "seed",
        "outputs",
    ],
    "properties": {
        "schema": {"const": "ies.calculation-config"},
        "schema_version": {"const": "1.0.0"},
        "mode": {"type": "string", "minLength": 1},
        "generator": {"type": ["string", "null"]},
        "solver": {"type": ["string", "null"]},
        "algorithm": {"type": ["string", "null"]},
        "evaluators": {"type": "array", "items": {"type": "object"}},
        "precision": {"type": "string", "enum": ["low", "medium", "high"]},
        "time_limit_seconds": {"type": "integer", "exclusiveMinimum": 0},
        "options": {"type": "object"},
        "seed": {"type": ["integer", "null"]},
        "outputs": {"type": "array", "minItems": 1, "items": {"type": "string", "minLength": 1}},
    },
    "additionalProperties": False,
    "description": (
        "Canonical 12-field ies.calculation-config@1.0.0 object; call "
        "get_public_contract(filename='calculation-config-1.0.0.schema.json') for full constraints."
    ),
}

_TOOLS: tuple[_ToolSpec, ...] = (
    # --- S1 只读发现与查询 ---
    _ToolSpec(
        "get_platform_semantics",
        "Read single-source platform engineering parameter semantics. Without `domain`, "
        "returns a compact domain/field index by default; pass `domain`, `field`, or "
        "`detail='full'` to expand full bilingual definitions, impacts, and options.",
        {
            "type": "object",
            "properties": {
                "domain": {
                    "type": "string",
                    "enum": list(_SEMANTICS_DOMAINS),
                    "description": "Optional domain filter.",
                },
                "field": {
                    "type": "string",
                    "minLength": 1,
                    "description": (
                        "Optional parameter key within `domain` (requires `domain`; "
                        "mutually exclusive with `detail`)."
                    ),
                },
                "detail": {
                    "type": "string",
                    "enum": list(_DETAIL_ENUM),
                    "description": (
                        "Detail level (`summary` default when `domain` is omitted; "
                        "`full` default when `domain` is specified)."
                    ),
                },
            },
            "dependentRequired": {"field": ["domain"]},
            "not": {"required": ["field", "detail"]},
            "additionalProperties": False,
        },
        _tool_get_platform_semantics,
    ),
    _ToolSpec(
        "list_public_contracts",
        "List all single-source public contract JSON Schema filenames under contracts/schemas/.",
        {"type": "object", "properties": {}, "additionalProperties": False},
        _tool_list_public_contracts,
    ),
    _ToolSpec(
        "get_public_contract",
        "Read a specific public contract JSON Schema by filename from contracts/schemas/.",
        {
            "type": "object",
            "required": ["filename"],
            "properties": {"filename": {"type": "string", "minLength": 1}},
            "additionalProperties": False,
        },
        _tool_get_public_contract,
    ),
    _ToolSpec(
        "list_help_docs",
        "List published Help Center documentation chapters for zh-CN or en-US.",
        {
            "type": "object",
            "properties": {
                "locale": {"type": "string", "enum": ["zh-CN", "en-US"], "default": "zh-CN"}
            },
            "additionalProperties": False,
        },
        _tool_list_help_docs,
    ),
    _ToolSpec(
        "get_help_doc",
        "Read a published Help Center Markdown chapter by chapter id and locale.",
        {
            "type": "object",
            "required": ["doc_id"],
            "properties": {
                "doc_id": {"type": "string", "minLength": 1},
                "locale": {"type": "string", "enum": ["zh-CN", "en-US"], "default": "zh-CN"},
            },
            "additionalProperties": False,
        },
        _tool_get_help_doc,
    ),
    _ToolSpec(
        "get_draft_command_schema",
        "Inspect authoritative draft command schemas for update_project_draft. Without "
        "`command_type`, lists all 14 supported commands; with `command_type`, returns its "
        "payload_schema, required_fields, field_sources, update_semantics, minimal_example, "
        "and related_tools.",
        {
            "type": "object",
            "properties": {
                "command_type": {
                    "type": "string",
                    "enum": list(projects_app.DRAFT_COMMAND_TYPES),
                    "description": "Optional draft command type to inspect in full.",
                }
            },
            "additionalProperties": False,
        },
        _tool_get_draft_command_schema,
    ),
    _ToolSpec(
        "list_enabled_devices",
        "List installed & enabled self-contained device prototypes for the user. Returns compact "
        "device cards by default (detail='summary'); pass detail='full' for full catalog metadata "
        "or call get_local_artifact(artifact_id, detail='full') for a single device's full specs.",
        {
            "type": "object",
            "properties": {
                "category": {
                    "type": "string",
                    "enum": [
                        "boundary",
                        "generation",
                        "conversion",
                        "storage",
                        "load",
                        "network",
                    ],
                },
                "tier": {"type": "string", "enum": ["generic", "specialized"]},
                "carrier": {"type": "string"},
                "has_economics": {"type": "boolean"},
                "tag": {"type": "string"},
                "in_palette": {"type": "boolean"},
                "pinned": {"type": "boolean"},
                "q": {"type": "string"},
                "detail": {
                    "type": "string",
                    "enum": list(_DETAIL_ENUM),
                    "default": "summary",
                },
            },
            "additionalProperties": False,
        },
        _tool_list_enabled_devices,
    ),
    _ToolSpec(
        "list_available_plugins",
        "List enabled computation stage plugins (data_generator, generator, solver, evaluator, "
        "algorithm). Returns compact summaries by default (detail='summary'); pass detail='full' "
        "or `plugin_ref` for full parameters_schema and applicable output_contract.",
        {
            "type": "object",
            "properties": {
                "kind": {
                    "type": "string",
                    "enum": list(_PLUGIN_KINDS),
                    "description": "Optional stage kind filter.",
                },
                "plugin_ref": {
                    "type": "string",
                    "minLength": 1,
                    "description": (
                        "Optional exact plugin ref (<id>@<version>) to fetch that single "
                        "plugin's full entry directly (mutually exclusive with detail='summary')."
                    ),
                },
                "detail": {
                    "type": "string",
                    "enum": list(_DETAIL_ENUM),
                    "description": "Detail level (`summary` default when `plugin_ref` is omitted).",
                },
            },
            "not": {
                "required": ["plugin_ref", "detail"],
                "properties": {"detail": {"const": "summary"}},
            },
            "additionalProperties": False,
        },
        _tool_list_available_plugins,
    ),
    _ToolSpec(
        "list_finance_profiles",
        "List registered regional FinanceProfile entries.",
        {"type": "object", "properties": {}, "additionalProperties": False},
        _tool_list_finance_profiles,
    ),
    _ToolSpec(
        "get_finance_profile",
        "Read a registered regional FinanceProfile by profile_id.",
        {
            "type": "object",
            "required": ["profile_id"],
            "properties": {"profile_id": {"type": "string", "minLength": 1}},
            "additionalProperties": False,
        },
        _tool_get_finance_profile,
    ),
    _ToolSpec(
        "list_projects",
        "List projects visible to the credential owner.",
        {
            "type": "object",
            "properties": {"status": {"type": "string", "enum": ["active", "archived"]}},
            "additionalProperties": False,
        },
        _tool_list_projects,
    ),
    _ToolSpec(
        "get_project",
        "Read project metadata, draft summary (including devices_summary with planning ref), "
        "configs_status, and version summary by default (detail='summary'). Pass detail='full', "
        "`sections`, or `device_name` (mutually exclusive) to expand full draft/versions or "
        "inspect one self-contained device node.",
        {
            "type": "object",
            "required": ["project_id"],
            "properties": {
                "project_id": {"type": "integer", "minimum": 1},
                "detail": {
                    "type": "string",
                    "enum": list(_DETAIL_ENUM),
                    "description": "Summary (default) or full project view.",
                },
                "sections": {
                    "type": "array",
                    "minItems": 1,
                    "uniqueItems": True,
                    "items": {"type": "string", "enum": list(_PROJECT_SECTIONS)},
                    "description": (
                        "Optional explicit subset of sections (mutually exclusive with detail "
                        "and device_name; draft_summary and draft_full cannot both be requested)."
                    ),
                },
                "device_name": {
                    "type": "string",
                    "minLength": 1,
                    "description": (
                        "Optional exact draft device name to fetch that single self-contained "
                        "device node in full (mutually exclusive with detail and sections)."
                    ),
                },
            },
            "allOf": [
                {"not": {"required": ["detail", "sections"]}},
                {"not": {"required": ["detail", "device_name"]}},
                {"not": {"required": ["sections", "device_name"]}},
                {
                    "not": {
                        "required": ["sections"],
                        "properties": {
                            "sections": {
                                "allOf": [
                                    {"contains": {"const": "draft_summary"}},
                                    {"contains": {"const": "draft_full"}},
                                ]
                            }
                        },
                    }
                },
            ],
            "additionalProperties": False,
        },
        _tool_get_project,
    ),
    _ToolSpec(
        "get_project_finance_profile",
        "Read the regional FinanceProfile currently referenced by a project.",
        _PROJECT_ID_SCHEMA,
        _tool_get_project_finance_profile,
    ),
    _ToolSpec(
        "get_project_finance_overrides",
        "Read the current project-level FinanceOverrides revision for a project.",
        _PROJECT_ID_SCHEMA,
        _tool_get_project_finance_overrides,
    ),
    _ToolSpec(
        "get_project_effective_finance",
        "Read the merged EffectiveFinanceConfig for a project.",
        _PROJECT_ID_SCHEMA,
        _tool_get_project_effective_finance,
    ),
    _ToolSpec(
        "get_project_planning_config",
        "Read the current saved planning configuration revision for a project.",
        _PROJECT_ID_SCHEMA,
        _tool_get_project_planning_config,
    ),
    _ToolSpec(
        "get_project_calculation_config",
        "Read the current saved calculation configuration revision for a project.",
        _PROJECT_ID_SCHEMA,
        _tool_get_project_calculation_config,
    ),
    _ToolSpec(
        "list_project_datasets",
        "List datasets in a project along with each dataset's latest version metadata, "
        "generator_recipe, generation_status, and quality report.",
        _PROJECT_ID_SCHEMA,
        _tool_list_project_datasets,
    ),
    _ToolSpec(
        "get_dataset_regeneration_status",
        "Read the latest dataset_regeneration task summary and real-time generation_status "
        "(source / not_generated / stale / up_to_date) for all active project datasets.",
        _PROJECT_ID_SCHEMA,
        _tool_get_dataset_regeneration_status,
    ),
    _ToolSpec(
        "get_dataset_profile",
        "Read dimension-aware engineering statistics, calendar monthly distribution (when "
        "anchored), and native-resolution representative window series for a dataset version.",
        {
            "type": "object",
            "required": ["project_id", "dataset_id", "version_no"],
            "properties": {
                "project_id": {"type": "integer", "minimum": 1},
                "dataset_id": {"type": "integer", "minimum": 1},
                "version_no": {"type": "integer", "minimum": 1},
                "column": {"type": "string", "minLength": 1},
                "start": {"type": "integer", "minimum": 0},
                "window": {
                    "type": "string",
                    "enum": ["first_week", "peak_day", "peak_week", "valley_week"],
                    "default": "first_week",
                },
            },
            "additionalProperties": False,
        },
        _tool_get_dataset_profile,
    ),
    _ToolSpec(
        "validate_project",
        "Run read-only full-project assembly, data binding, finance, planning, and calculation "
        "config validation and return structured diagnostics.",
        _PROJECT_ID_SCHEMA,
        _tool_validate_project,
    ),
    _ToolSpec(
        "list_project_tasks",
        "List project tasks (calc, optimization, and evaluator_retry) "
        "with status and outcome filters.",
        {
            "type": "object",
            "required": ["project_id"],
            "properties": {
                "project_id": {"type": "integer", "minimum": 1},
                "task_type": {"type": "string", "minLength": 1},
                "status": {"type": "string", "minLength": 1},
                "outcome": {"type": "string", "minLength": 1},
                "cursor": {"type": "integer", "minimum": 1},
                "limit": {"type": "integer", "minimum": 1, "maximum": 100, "default": 20},
            },
            "additionalProperties": False,
        },
        _tool_list_project_tasks,
    ),
    _ToolSpec(
        "get_task_detail",
        "Read task status, outcome, attempts, diagnostics, and frozen snapshot summary.",
        _TASK_REF_SCHEMA,
        _tool_get_task_detail,
    ),
    _ToolSpec(
        "get_task_inputs",
        "Read frozen snapshot inputs of a task (including evaluation confirmation block and "
        "confirmation channel provenance).",
        _TASK_REF_SCHEMA,
        _tool_get_task_inputs,
    ),
    _ToolSpec(
        "get_task_result",
        "Read sealed task results. Returns a compact summary by default (solver_summary, "
        "metrics_summary, planning_solution, financial_summary, evaluator_results, "
        "evaluation_reports_catalog, hourly_refs_summary, and project-level selection); pass "
        "`financial_sections`, `sections`, or `detail='full'` to expand detailed tables/reports.",
        {
            "type": "object",
            "required": ["project_id", "task_id"],
            "properties": {
                "project_id": {"type": "integer", "minimum": 1},
                "task_id": {"type": "integer", "minimum": 1},
                "detail": {
                    "type": "string",
                    "enum": list(_DETAIL_ENUM),
                    "description": "Summary (default) or full sealed result view.",
                },
                "sections": {
                    "type": "array",
                    "minItems": 1,
                    "uniqueItems": True,
                    "items": {"type": "string", "enum": list(_TASK_RESULT_SECTIONS)},
                    "description": (
                        "Optional explicit result sections (mutually exclusive with detail; "
                        "cannot include financial_evaluation together with financial_sections)."
                    ),
                },
                "financial_sections": {
                    "type": "array",
                    "minItems": 1,
                    "uniqueItems": True,
                    "items": {"type": "string", "enum": list(_FINANCIAL_SECTIONS)},
                    "description": (
                        "Optional subset of financial_evaluation detail schedules "
                        "(mutually exclusive with detail and sections:['financial_evaluation'])."
                    ),
                },
            },
            "allOf": [
                {"not": {"required": ["detail", "sections"]}},
                {"not": {"required": ["detail", "financial_sections"]}},
                {
                    "not": {
                        "required": ["sections", "financial_sections"],
                        "properties": {
                            "sections": {"contains": {"const": "financial_evaluation"}}
                        },
                    }
                },
            ],
            "additionalProperties": False,
        },
        _tool_get_task_result,
    ),
    _ToolSpec(
        "get_task_result_series",
        "Read a paginated step window [start, end) of a specific solved step series.",
        {
            "type": "object",
            "required": ["project_id", "task_id", "field"],
            "properties": {
                "project_id": {"type": "integer", "minimum": 1},
                "task_id": {"type": "integer", "minimum": 1},
                "field": {
                    "type": "string",
                    "minLength": 1,
                    "description": "series_id from hourly_refs",
                },
                "start": {"type": "integer", "minimum": 0, "default": 0},
                "end": {"type": "integer", "minimum": 0},
                "limit": {"type": "integer", "minimum": 1, "maximum": 5000, "default": 1000},
            },
            "additionalProperties": False,
        },
        _tool_get_task_result_series,
    ),
    # --- S2 项目建模、数据上传、配置与版本编排（默认凭证可用） ---
    _ToolSpec(
        "create_project",
        "Create a new project with fixed calculation baseline (resolution, start_year, "
        "operation_years, scenario_mode) and initial working draft.",
        {
            "type": "object",
            "required": [
                "name",
                "baseline_resolution",
                "baseline_start_year",
                "baseline_operation_years",
            ],
            "properties": {
                "name": {"type": "string", "minLength": 1, "maxLength": 200},
                "currency": {"type": "string", "enum": ["CNY", "USD"], "default": "CNY"},
                "baseline_resolution": {"type": "string", "enum": ["15min", "30min", "1h"]},
                "baseline_start_year": {"type": "integer", "minimum": 1, "maximum": 9999},
                "baseline_operation_years": {"type": "integer", "minimum": 1},
                "baseline_scenario_mode": {"type": "string", "enum": ["single"], "default": "single"},
                "description": {"type": "string", "maxLength": 2000},
            },
            "additionalProperties": False,
        },
        _tool_create_project,
    ),
    _ToolSpec(
        "clone_project",
        "Lightweight-clone a project's editable working state and current dataset version "
        "references without copying historical tasks or result evidence.",
        {
            "type": "object",
            "required": ["project_id"],
            "properties": {
                "project_id": {"type": "integer", "minimum": 1},
                "name": {"type": "string", "minLength": 1, "maxLength": 200},
                "description": {"type": "string", "maxLength": 2000},
            },
            "additionalProperties": False,
        },
        _tool_clone_project,
    ),
    _ToolSpec(
        "archive_project",
        "Archive an active project (read-only until unarchived; does not delete).",
        _PROJECT_ID_SCHEMA,
        _tool_archive_project,
    ),
    _ToolSpec(
        "unarchive_project",
        "Restore an archived project back to active status.",
        _PROJECT_ID_SCHEMA,
        _tool_unarchive_project,
    ),
    _ToolSpec(
        "create_dataset",
        "Create a dataset metadata container inside a project (optionally configured with a "
        "data_generator generator_recipe without executing containers yet).",
        {
            "type": "object",
            "required": ["project_id", "name"],
            "properties": {
                "project_id": {"type": "integer", "minimum": 1},
                "name": {"type": "string", "minLength": 1, "maxLength": 200},
                "description": {"type": "string", "maxLength": 2000},
                "source_category": {"type": "string", "minLength": 1, "maxLength": 100},
                "license": {"type": "string", "minLength": 1, "maxLength": 200},
                "provenance": {"type": "object"},
                "generator_recipe": _GENERATOR_RECIPE_SCHEMA,
            },
            "additionalProperties": False,
        },
        _tool_create_dataset,
    ),
    _ToolSpec(
        "update_dataset_generator_recipe",
        "Update a dataset's data_generator recipe with static output derivation and DAG "
        "anti-cycle validation (DATA-DAG-001).",
        {
            "type": "object",
            "required": ["project_id", "dataset_id", "generator_recipe"],
            "properties": {
                "project_id": {"type": "integer", "minimum": 1},
                "dataset_id": {"type": "integer", "minimum": 1},
                "generator_recipe": _GENERATOR_RECIPE_SCHEMA,
            },
            "additionalProperties": False,
        },
        _tool_update_dataset_generator_recipe,
    ),
    _ToolSpec(
        "delete_dataset",
        "Delete an unreferenced dataset (hard-delete if 0 versions, soft-deprecate otherwise; "
        "rejected with 409 DATA-DAG-002 if referenced by downstream generator recipes).",
        {
            "type": "object",
            "required": ["project_id", "dataset_id"],
            "properties": {
                "project_id": {"type": "integer", "minimum": 1},
                "dataset_id": {"type": "integer", "minimum": 1},
            },
            "additionalProperties": False,
        },
        _tool_delete_dataset,
    ),
    _ToolSpec(
        "regenerate_project_datasets",
        "Trigger asynchronous project-wide topological regeneration of all active "
        "data_generator datasets (atomic single-transaction publication).",
        _PROJECT_ID_SCHEMA,
        _tool_regenerate_project_datasets,
    ),
    _ToolSpec(
        "upload_dataset_version",
        "Upload a canonical ies.device-data or ies.price-series step CSV version via in-payload "
        "UTF-8 text (csv_text) or Base64 bytes (csv_base64), optionally recording verbatim "
        "provenance.conversion_note. Never accepts server file paths.",
        {
            "type": "object",
            "required": ["project_id", "dataset_id", "resolution"],
            "properties": {
                "project_id": {"type": "integer", "minimum": 1},
                "dataset_id": {"type": "integer", "minimum": 1},
                "resolution": {"type": "string", "enum": ["15min", "30min", "1h"]},
                "csv_text": {
                    "type": "string",
                    "minLength": 1,
                    "description": "UTF-8 canonical step CSV text (mutually exclusive with csv_base64).",
                },
                "csv_base64": {
                    "type": "string",
                    "minLength": 1,
                    "description": (
                        "Base64-encoded canonical step CSV bytes "
                        "(mutually exclusive with csv_text)."
                    ),
                },
                "source_category": {"type": "string", "minLength": 1, "maxLength": 100},
                "license": {"type": "string", "minLength": 1, "maxLength": 200},
                "conversion_note": {
                    "type": "string",
                    "maxLength": 2000,
                    "description": (
                        "Optional verbatim provenance note describing source workbook "
                        "and conversion."
                    ),
                },
                "provenance": {"type": "object"},
                "created_reason": {"type": "string", "minLength": 1, "maxLength": 200},
            },
            "oneOf": [{"required": ["csv_text"]}, {"required": ["csv_base64"]}],
            "additionalProperties": False,
        },
        _tool_upload_dataset_version,
    ),
    _ToolSpec(
        "update_project_draft",
        "Apply semantic draft commands to the project's working draft. Each command envelope "
        "requires {unit, type, payload} where `unit` matches the prefix of `type` before `.` "
        "(e.g. unit='model' for model.clone_prototype / model.duplicate_device / "
        "model.upsert_device / model.remove_device / model.upsert_connection / "
        "model.remove_connection; unit='assembly' for assembly.set_system_equations; "
        "unit='config' for config.patch). Device nodes are self-contained (`asset_origin`, "
        "`properties`, `interfaces`, `equations`, `predefined_interfaces` supporting "
        "`{mode: 'constant', value}` / `{mode: 'data_repeat'|'data_full', dataset_version_id, column?}`, "
        "and optional `economics`; pass economics=null to clear).",
        {
            "type": "object",
            "required": ["project_id", "commands"],
            "properties": {
                "project_id": {"type": "integer", "minimum": 1},
                "commands": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "required": ["unit", "type", "payload"],
                        "properties": {
                            "id": {"type": "string"},
                            "project_id": {"type": "integer", "minimum": 1},
                            "unit": {
                                "type": "string",
                                "enum": list(projects_app.DRAFT_COMMAND_UNITS),
                                "description": (
                                    "Write unit matching the prefix of `type` before `.`."
                                ),
                            },
                            "type": {
                                "type": "string",
                                "enum": list(projects_app.DRAFT_COMMAND_TYPES),
                                "description": (
                                    "Semantic draft command type. Call "
                                    "get_draft_command_schema(command_type=...) to inspect "
                                    "payload structure and minimal examples."
                                ),
                            },
                            "payload": {
                                "type": "object",
                                "description": (
                                    "Command-specific JSON payload object. Call "
                                    "get_draft_command_schema(command_type=...) before "
                                    "constructing unfamiliar payloads."
                                ),
                            },
                        },
                    },
                    "description": (
                        "Ordered list of semantic draft command envelopes ({unit, type, payload})."
                    ),
                },
            },
            "additionalProperties": False,
        },
        _tool_update_project_draft,
    ),
    _ToolSpec(
        "save_device_to_library",
        "Extract a self-contained device node from a project's working draft and save it as a "
        "reusable device prototype (`user.<public_namespace>.device.<slug>`) in the device library.",
        {
            "type": "object",
            "required": ["project_id", "device_name", "slug", "category"],
            "properties": {
                "project_id": {"type": "integer", "minimum": 1},
                "device_name": {"type": "string", "minLength": 1},
                "slug": {"type": "string", "pattern": "^[a-z0-9][a-z0-9_-]{0,63}$"},
                "category": {
                    "type": "string",
                    "enum": [
                        "boundary",
                        "generation",
                        "conversion",
                        "storage",
                        "load",
                        "network",
                    ],
                },
                "tier": {"type": "string", "enum": ["generic", "specialized"], "default": "specialized"},
                "tags": {"type": "array", "items": {"type": "string"}},
                "include_economics": {"type": "boolean", "default": False},
                "include_seed_data": {"type": "boolean", "default": False},
                "revision": {"type": "integer", "minimum": 1, "default": 1},
            },
            "additionalProperties": False,
        },
        _tool_save_device_to_library,
    ),
    _ToolSpec(
        "register_finance_profile",
        "Register a regional generic ies.finance-profile@1.0.0 document in the global profile "
        "registry. Call get_help_doc(doc_id='finance-yaml') for detailed tax/cashflow rules.",
        {
            "type": "object",
            "required": ["finance_profile"],
            "properties": {"finance_profile": _FINANCE_PROFILE_SCHEMA},
            "additionalProperties": False,
        },
        _tool_register_finance_profile,
    ),
    _ToolSpec(
        "set_project_finance_profile",
        "Bind or switch a project's regional FinanceProfile by profile_ref ({id}) where `id` "
        "is the business profile_id string from list_finance_profiles (NOT numeric row id), "
        "and atomically regenerate EffectiveFinanceConfig.",
        {
            "type": "object",
            "required": ["project_id", "profile_ref"],
            "properties": {
                "project_id": {"type": "integer", "minimum": 1},
                "profile_ref": _PROFILE_REF_SCHEMA,
            },
            "additionalProperties": False,
        },
        _tool_set_project_finance_profile,
    ),
    _ToolSpec(
        "save_project_finance_overrides",
        "Save project-level ies.finance-overrides@1.0.0 and deterministically re-merge "
        "EffectiveFinanceConfig (invalidates saved planning config).",
        {
            "type": "object",
            "required": ["project_id", "finance_overrides"],
            "properties": {
                "project_id": {"type": "integer", "minimum": 1},
                "finance_overrides": _FINANCE_OVERRIDES_SCHEMA,
            },
            "additionalProperties": False,
        },
        _tool_save_project_finance_overrides,
    ),
    _ToolSpec(
        "clear_project_finance_overrides",
        "Clear project-level FinanceOverrides and revert EffectiveFinanceConfig to the bare profile.",
        _PROJECT_ID_SCHEMA,
        _tool_clear_project_finance_overrides,
    ),
    _ToolSpec(
        "save_project_planning_config",
        "Save an immutable PlanningConfig revision for a project (objective, non-empty variables, "
        "optional constraints/construction_units; NO schema/schema_version headers).",
        {
            "type": "object",
            "required": ["project_id", "planning_config"],
            "properties": {
                "project_id": {"type": "integer", "minimum": 1},
                "planning_config": _PLANNING_CONFIG_SCHEMA,
            },
            "additionalProperties": False,
        },
        _tool_save_project_planning_config,
    ),
    _ToolSpec(
        "save_project_calculation_config",
        "Validate and save an immutable 12-field ies.calculation-config@1.0.0 revision for a "
        "project. Call get_public_contract(filename='calculation-config-1.0.0.schema.json') "
        "for full constraints.",
        {
            "type": "object",
            "required": ["project_id", "calculation_config"],
            "properties": {
                "project_id": {"type": "integer", "minimum": 1},
                "calculation_config": _CALCULATION_CONFIG_SCHEMA,
            },
            "additionalProperties": False,
        },
        _tool_save_project_calculation_config,
    ),
    _ToolSpec(
        "create_project_version",
        "Create an immutable project version snapshot from the current working draft.",
        {
            "type": "object",
            "required": ["project_id", "name"],
            "properties": {
                "project_id": {"type": "integer", "minimum": 1},
                "name": {"type": "string", "minLength": 1, "maxLength": 200},
                "description": {"type": "string", "maxLength": 2000},
                "reason": {"type": "string", "maxLength": 500, "default": "manual_save"},
            },
            "additionalProperties": False,
        },
        _tool_create_project_version,
    ),
    _ToolSpec(
        "restore_project_version",
        "Restore a historical project version by deriving a new version and updating the draft.",
        {
            "type": "object",
            "required": ["project_id", "version_id"],
            "properties": {
                "project_id": {"type": "integer", "minimum": 1},
                "version_id": {"type": "integer", "minimum": 1},
                "name": {"type": "string", "minLength": 1, "maxLength": 200},
                "description": {"type": "string", "maxLength": 2000},
            },
            "additionalProperties": False,
        },
        _tool_restore_project_version,
    ),
    _ToolSpec(
        "apply_task_result",
        "Apply sealed planning solution parameters from a completed task back onto its source "
        "version and derive a new project version and working draft.",
        {
            "type": "object",
            "required": ["project_id", "task_id", "solution_id"],
            "properties": {
                "project_id": {"type": "integer", "minimum": 1},
                "task_id": {"type": "integer", "minimum": 1},
                "solution_id": {"type": "integer", "minimum": 0},
                "name": {"type": "string", "minLength": 1, "maxLength": 200},
                "description": {"type": "string", "maxLength": 2000},
            },
            "additionalProperties": False,
        },
        _tool_apply_task_result,
    ),
    # --- S2 计算调度与方案选定（须 allow_task_submission=True） ---
    _ToolSpec(
        "submit_task",
        "[Requires allow_task_submission] Submit a formal calc or optimization task. "
        "Enforces full evaluation confirmation inputs, config_revision pinning, project "
        "permissions, and snapshot freezing with MCP channel provenance.",
        {
            "type": "object",
            "required": ["project_id", "task_type", "config", "evaluation"],
            "properties": {
                "project_id": {"type": "integer", "minimum": 1},
                "task_type": {"type": "string", "enum": ["calc", "optimization"]},
                "config": {
                    "type": "object",
                    "required": ["config_revision"],
                    "properties": {
                        "config_revision": {"type": "integer", "minimum": 1},
                        "priority": {"type": "integer"},
                        "deadline": {"type": "string"},
                    },
                    "additionalProperties": False,
                    "description": (
                        "Task config with required saved config_revision and optional "
                        "scheduling fields (priority, deadline)."
                    ),
                },
                "evaluation": _EVALUATION_INPUT_SCHEMA,
                "idempotency_key": _IDEMPOTENCY_KEY_SCHEMA,
            },
            "additionalProperties": False,
        },
        _tool_submit_task,
        requires_task_submission=True,
    ),
    _ToolSpec(
        "cancel_task",
        "[Requires allow_task_submission] Cancel a queued or running task.",
        {
            "type": "object",
            "required": ["project_id", "task_id"],
            "properties": {
                "project_id": {"type": "integer", "minimum": 1},
                "task_id": {"type": "integer", "minimum": 1},
                "reason": {"type": "string", "maxLength": 200},
            },
            "additionalProperties": False,
        },
        _tool_cancel_task,
        requires_task_submission=True,
    ),
    _ToolSpec(
        "retry_task",
        "[Requires allow_task_submission] Manually retry a failed, timed-out, or cancelled task "
        "reusing its frozen snapshot.",
        _TASK_REF_SCHEMA,
        _tool_retry_task,
        requires_task_submission=True,
    ),
    _ToolSpec(
        "retry_task_evaluator",
        "[Requires allow_task_submission] Retry a single failed/timed-out/cancelled evaluator "
        "plugin against a completed task's frozen solution.",
        {
            "type": "object",
            "required": ["project_id", "task_id", "evaluator"],
            "properties": {
                "project_id": {"type": "integer", "minimum": 1},
                "task_id": {"type": "integer", "minimum": 1},
                "evaluator": {"type": "string", "minLength": 1},
                "idempotency_key": _IDEMPOTENCY_KEY_SCHEMA,
            },
            "additionalProperties": False,
        },
        _tool_retry_task_evaluator,
        requires_task_submission=True,
    ),
    _ToolSpec(
        "select_task_result",
        "[Requires allow_task_submission] Record a formal scheme selection (adopt or reference) "
        "for a completed task's candidate solution with MCP channel audit provenance.",
        {
            "type": "object",
            "required": ["project_id", "task_id", "solution_id"],
            "properties": {
                "project_id": {"type": "integer", "minimum": 1},
                "task_id": {"type": "integer", "minimum": 1},
                "solution_id": {"type": "integer", "minimum": 0},
                "selection_type": {
                    "type": "string",
                    "enum": ["adopt", "reference"],
                    "default": "adopt",
                },
                "reference_rule": {"type": "string", "maxLength": 200},
                "reason": {"type": "string", "maxLength": 2000},
            },
            "additionalProperties": False,
        },
        _tool_select_task_result,
        requires_task_submission=True,
    ),
    # --- S3 制品静态校验、标准本地入库与自检诊断工具（默认 MCP 凭证允许） ---
    _ToolSpec(
        "validate_device_model",
        "Statelessly validate an ies.device-model@1.0.0 YAML payload (yaml_text / yaml_base64) "
        "or .device.zip package (zip_base64) against public contracts with zero database writes.",
        {
            "type": "object",
            "properties": {
                "yaml_text": {
                    "type": "string",
                    "minLength": 1,
                    "description": (
                        "UTF-8 .device.yaml text (mutually exclusive with yaml_base64/zip_base64)."
                    ),
                },
                "yaml_base64": {
                    "type": "string",
                    "minLength": 1,
                    "description": (
                        "Base64-encoded .device.yaml bytes (mutually exclusive with yaml_text/zip_base64)."
                    ),
                },
                "zip_base64": {
                    "type": "string",
                    "minLength": 1,
                    "description": (
                        "Base64-encoded .device.zip prototype package bytes "
                        "(mutually exclusive with yaml_text/yaml_base64)."
                    ),
                },
            },
            "oneOf": [
                {"required": ["yaml_text"]},
                {"required": ["yaml_base64"]},
                {"required": ["zip_base64"]},
            ],
            "additionalProperties": False,
        },
        _tool_validate_device_model,
    ),
    _ToolSpec(
        "validate_plugin_package",
        "Statelessly validate an ies.algorithm-plugin@1.0.0 package from Base64 ZIP (zip_base64) "
        "or relative file tree map (files) with zero database writes or image builds.",
        {
            "type": "object",
            "properties": {
                "zip_base64": {
                    "type": "string",
                    "minLength": 1,
                    "description": "Base64-encoded .algorithm.zip bytes (mutually exclusive with files).",
                },
                "files": {
                    "type": "object",
                    "minProperties": 1,
                    "additionalProperties": {"type": "string"},
                    "description": (
                        "Relative POSIX path to UTF-8 text mapping including plugin.yaml "
                        "(mutually exclusive with zip_base64; server paths forbidden)."
                    ),
                },
            },
            "oneOf": [{"required": ["zip_base64"]}, {"required": ["files"]}],
            "additionalProperties": False,
        },
        _tool_validate_plugin_package,
    ),
    _ToolSpec(
        "import_device_model",
        "Import an ies.device-model@1.0.0 YAML payload or .device.zip package into the standard "
        "local ecosystem catalog. Inherits local_upload_requires_approval, single active revision "
        "upgrades, and 409 conflict on duplicate/older stable_id+revision.",
        {
            "type": "object",
            "properties": {
                "yaml_text": {
                    "type": "string",
                    "minLength": 1,
                    "description": (
                        "UTF-8 .device.yaml text (mutually exclusive with yaml_base64/zip_base64)."
                    ),
                },
                "yaml_base64": {
                    "type": "string",
                    "minLength": 1,
                    "description": (
                        "Base64-encoded .device.yaml bytes (mutually exclusive with yaml_text/zip_base64)."
                    ),
                },
                "zip_base64": {
                    "type": "string",
                    "minLength": 1,
                    "description": (
                        "Base64-encoded .device.zip prototype package bytes "
                        "(mutually exclusive with yaml_text/yaml_base64)."
                    ),
                },
                "revision": {"type": "integer", "minimum": 1},
                "source_origin": {
                    "type": "string",
                    "enum": ["local_upload", "offline_import"],
                    "default": "local_upload",
                },
            },
            "oneOf": [
                {"required": ["yaml_text"]},
                {"required": ["yaml_base64"]},
                {"required": ["zip_base64"]},
            ],
            "additionalProperties": False,
        },
        _tool_import_device_model,
    ),
    _ToolSpec(
        "import_plugin_package",
        "Upload an algorithm plugin package (zip_base64 or relative files map) via the standard "
        "local ecosystem pipeline. Inherits local_upload_requires_approval (non-admin enters pending "
        "without building), controlled image build, --network=none offline self-test, 409 conflict "
        "on duplicate ready version, and same-version re-upload after build_failed.",
        {
            "type": "object",
            "properties": {
                "zip_base64": {
                    "type": "string",
                    "minLength": 1,
                    "description": "Base64-encoded .algorithm.zip bytes (mutually exclusive with files).",
                },
                "files": {
                    "type": "object",
                    "minProperties": 1,
                    "additionalProperties": {"type": "string"},
                    "description": (
                        "Relative POSIX path to UTF-8 text mapping including plugin.yaml "
                        "(mutually exclusive with zip_base64; server paths forbidden)."
                    ),
                },
                "source_origin": {
                    "type": "string",
                    "enum": ["local_upload", "offline_import"],
                    "default": "local_upload",
                },
                "wait_for_build": {
                    "type": "boolean",
                    "default": True,
                    "description": "Wait for controlled build and offline self-test when approved.",
                },
            },
            "oneOf": [{"required": ["zip_base64"]}, {"required": ["files"]}],
            "additionalProperties": False,
        },
        _tool_import_plugin_package,
    ),
    _ToolSpec(
        "list_local_artifacts",
        "List local ecosystem catalog artifacts with approval_status, install_status, diagnostics, "
        "and current member installation state.",
        {
            "type": "object",
            "properties": {
                "kind": {
                    "type": "string",
                    "enum": [
                        "device_model",
                        "data_generator",
                        "generator",
                        "solver",
                        "evaluator",
                        "algorithm",
                    ],
                },
                "approval_status": {
                    "type": "string",
                    "enum": ["pending", "approved", "rejected"],
                },
            },
            "additionalProperties": False,
        },
        _tool_list_local_artifacts,
    ),
    _ToolSpec(
        "get_local_artifact",
        "Inspect a single local ecosystem artifact by artifact_id. Returns status, member "
        "install state, diagnostics, and compact device_summary/plugin_summary by default "
        "(detail='summary'); pass detail='full' for full technical specs.",
        {
            "type": "object",
            "required": ["artifact_id"],
            "properties": {
                "artifact_id": {"type": "integer", "minimum": 1},
                "detail": {
                    "type": "string",
                    "enum": list(_DETAIL_ENUM),
                    "default": "summary",
                },
            },
            "additionalProperties": False,
        },
        _tool_get_local_artifact,
    ),
    _ToolSpec(
        "install_local_artifact",
        "Install and enable an approved, ready local ecosystem artifact for the current member "
        "(e.g. after administrator approval or asynchronous wait_for_build=false completion); "
        "pass enabled=false to disable an existing installation for the current member.",
        {
            "type": "object",
            "required": ["artifact_id"],
            "properties": {
                "artifact_id": {"type": "integer", "minimum": 1},
                "enabled": {"type": "boolean", "default": True},
            },
            "additionalProperties": False,
        },
        _tool_install_local_artifact,
    ),
    _ToolSpec(
        "set_artifact_preferences",
        "Update member-level canvas palette pinning preferences (`in_palette` and `pinned`) "
        "for an installed local ecosystem artifact.",
        {
            "type": "object",
            "required": ["artifact_id"],
            "properties": {
                "artifact_id": {"type": "integer", "minimum": 1},
                "in_palette": {"type": "boolean"},
                "pinned": {"type": "boolean"},
            },
            "additionalProperties": False,
        },
        _tool_set_artifact_preferences,
    ),
)

_TOOL_ENTRIES: dict[str, tuple[Draft202012Validator, _ToolSpec]] = {
    spec.name: (Draft202012Validator(spec.input_schema), spec)
    for spec in _TOOLS
}


# ---------------------------------------------------------------------------
# 内置 MCP Prompts 与 Resources
# ---------------------------------------------------------------------------

_PROMPTS: tuple[dict[str, Any], ...] = (
    {
        "name": "clean_excel_to_dataset",
        "description": (
            "Guided workflow for transforming a local non-standard Excel workbook into a "
            "contract-compliant pIES step CSV (ies.device-data or ies.price-series)."
        ),
        "arguments": [
            {
                "name": "project_id",
                "description": "Target pIES project id (optional).",
                "required": False,
            },
            {
                "name": "dataset_kind",
                "description": "device or price (default: device).",
                "required": False,
            },
        ],
    },
    {
        "name": "model_energy_project",
        "description": (
            "Guided workflow for discovering enabled devices, plugins, semantics, and "
            "validating an integrated energy system project in pIES."
        ),
        "arguments": [
            {
                "name": "project_id",
                "description": "Existing pIES project id (optional).",
                "required": False,
            }
        ],
    },
    {
        "name": "author_device_or_plugin",
        "description": (
            "Guided workflow for authoring a self-contained device prototype (.device.yaml / .device.zip) "
            "or a zero-SDK process-based algorithm plugin package for pIES."
        ),
        "arguments": [
            {
                "name": "artifact_kind",
                "description": "device_model or plugin (default: device_model).",
                "required": False,
            }
        ],
    },
)


def _render_prompt(name: str, args: dict[str, Any]) -> dict[str, Any]:
    if name == "clean_excel_to_dataset":
        pid = args.get("project_id")
        kind = args.get("dataset_kind") or "device"
        target_hint = f"Target project_id={pid}. " if pid is not None else ""
        doc_id = "price-series-csv" if kind == "price" else "device-data-csv"
        return {
            "description": "Step-by-step Excel cleaning workflow for pIES step CSV contracts.",
            "messages": [
                {
                    "role": "user",
                    "content": {
                        "type": "text",
                        "text": (
                            f"{target_hint}Clean the local Excel workbook into a canonical pIES "
                            f"step CSV (`{kind}`):\n"
                            f"1. Call `get_help_doc(doc_id='{doc_id}')` and `get_project` (if "
                            "project_id is known) to confirm `baseline_resolution`, "
                            "`baseline_start_year`, required step count, and units.\n"
                            "2. Call `list_enabled_devices` to verify target interface names, "
                            "physical units, and sign conventions.\n"
                            "3. Transform the local workbook into contiguous 0-based `step` rows "
                            "with explicit `# schema` / `# schema_version: 1.0.0` / unit headers; "
                            "preserve legitimate negative values (e.g., negative temperatures or "
                            "bidirectional power).\n"
                            "4. Call `create_dataset` and `upload_dataset_version` (passing `csv_text` "
                            "or `csv_base64` with a concise verbatim `conversion_note` summarizing "
                            "source workbook, sheet, unit conversion, and gap/leap-year handling), "
                            "then reference the returned `dataset_version_id` (and optional `column`) or "
                            "`price_object_id` directly on self-contained devices via "
                            "`update_project_draft` (`model.upsert_device` `predefined_interfaces` / "
                            "`economics`).\n"
                            "5. Inspect `get_dataset_profile` to verify integral energy, peaks, "
                            "and representative windows."
                        ),
                    },
                }
            ],
        }
    if name == "model_energy_project":
        pid = args.get("project_id")
        prefix = f"Inspect project_id={pid} first via `get_project`. " if pid is not None else ""
        return {
            "description": "Integrated energy system discovery and validation workflow.",
            "messages": [
                {
                    "role": "user",
                    "content": {
                        "type": "text",
                        "text": (
                            f"{prefix}Follow pIES engineering modeling order:\n"
                            "1. Discover available devices & ports via `list_enabled_devices`, "
                            "plugins & parameter schemas via `list_available_plugins`, and "
                            "platform parameter semantics via `get_platform_semantics`.\n"
                            "2. Create or clone a project (`create_project` / `clone_project`), "
                            "clone enabled prototypes into the draft (`update_project_draft` with "
                            "`model.clone_prototype`), upload and bind canonical datasets "
                            "(`create_dataset`, `upload_dataset_version`, `model.upsert_device` "
                            "`predefined_interfaces`), and inspect dimensional profiles via "
                            "`get_dataset_profile`.\n"
                            "3. Author topology and device-bound `economics` via `update_project_draft` "
                            "(`model.upsert_device` accepts `economics`: `existing` devices take "
                            "`energy_tariffs` with `constant`/`time_series`/`monthly_daily`/`monthly_tiered` "
                            "pricing and optional `max_capacity_charge`; `new` devices take "
                            "`construction[]` and `maintenance[]`). Bind a regional FinanceProfile "
                            "(`set_project_finance_profile`), save `save_project_finance_overrides`, "
                            "`save_project_planning_config`, `save_project_calculation_config`, "
                            "and snapshot a version via `create_project_version`.\n"
                            "4. Run `validate_project` and resolve every blocking diagnostic. "
                            "If your MCP credential has compute authorization enabled "
                            "(`allow_task_submission=true`), submit via `submit_task` with full "
                            "explicit `evaluation` confirmation inputs (`evaluation_years`, "
                            "`construction_period`, `operation_years`, `discount_rate`, "
                            "`construction_payments`, optional `comparison`; note `evaluation` does "
                            "NOT accept `maintenance_expenses`), then inspect `get_task_result` "
                            "and `get_task_result_series`."
                        ),
                    },
                }
            ],
        }
    if name == "author_device_or_plugin":
        kind = args.get("artifact_kind") or "device_model"
        schema_file = (
            "device-model-1.0.0.schema.json"
            if kind == "device_model"
            else "plugin-1.0.0.schema.json"
        )
        doc_id = "device-model-yaml" if kind == "device_model" else "algorithm-plugin-package"
        return {
            "description": "Contract-first authoring workflow for pIES device models and plugins.",
            "messages": [
                {
                    "role": "user",
                    "content": {
                        "type": "text",
                        "text": (
                            f"Author a pIES `{kind}` strictly from live public contracts:\n"
                            f"1. Read `get_public_contract(filename='{schema_file}')` and "
                            f"`get_help_doc(doc_id='{doc_id}')`.\n"
                            "2. Declare device prototype `category`/`tier`/`tags`, optional "
                            "`asset_origin`/`economics`/`predefined_interfaces` (with `.device.zip` "
                            "seed `data/*.csv`), and keep plugins zero-SDK pure CLI processes "
                            "reading `PIES_WORK_IN` (/work/in) and writing `PIES_WORK_OUT` (/work/out).\n"
                            "3. First run side-effect-free static validation "
                            "(`validate_device_model` or `validate_plugin_package`) until "
                            "`valid=true`.\n"
                            "4. When ready, import into the standard local ecosystem catalog via "
                            "`import_device_model` or `import_plugin_package` (which inherits "
                            "`local_upload_requires_approval`, controlled image builds, and "
                            "`--network=none` offline self-tests), inspect status or build/self-test "
                            "diagnostics via `list_local_artifacts` / `get_local_artifact`, and "
                            "install/enable approved `ready` artifacts for the current member via "
                            "`install_local_artifact` when needed."
                        ),
                    },
                }
            ],
        }
    raise NotFoundError(f"Unknown MCP prompt: {name}", params={"prompt": name})


def _list_resources() -> list[dict[str, Any]]:
    resources: list[dict[str, Any]] = [
        {
            "uri": "pies://semantics/platform",
            "name": "Platform Engineering Semantics",
            "description": "Single-source bilingual platform engineering parameter semantics.",
            "mimeType": "application/json",
        }
    ]
    for filename in list_contract_schemas():
        resources.append(
            {
                "uri": f"pies://contracts/{filename}",
                "name": filename,
                "description": f"Public pIES contract JSON Schema ({filename}).",
                "mimeType": "application/json",
            }
        )
    return resources


def _read_resource(uri: str) -> dict[str, Any]:
    if uri == "pies://semantics/platform":
        text = json.dumps(load_platform_semantics(), ensure_ascii=False, indent=2)
        return {"contents": [{"uri": uri, "mimeType": "application/json", "text": text}]}
    if uri.startswith("pies://contracts/"):
        filename = uri[len("pies://contracts/") :]
        if filename not in set(list_contract_schemas()):
            raise NotFoundError(f"Resource not found: {uri}", params={"uri": uri})
        text = json.dumps(load_contract_schema(filename), ensure_ascii=False, indent=2)
        return {"contents": [{"uri": uri, "mimeType": "application/json", "text": text}]}
    if uri.startswith("pies://manual/"):
        tail = uri[len("pies://manual/") :]
        parts = tail.split("/", 1)
        if len(parts) != 2 or not parts[0] or not parts[1]:
            raise NotFoundError(f"Resource not found: {uri}", params={"uri": uri})
        locale, doc_id = parts
        try:
            doc = read_manual_doc(doc_id, locale)
        except (FileNotFoundError, ValueError) as exc:
            raise NotFoundError(f"Resource not found: {uri}", params={"uri": uri}) from exc
        return {"contents": [{"uri": uri, "mimeType": "text/markdown", "text": doc["content"]}]}
    raise NotFoundError(f"Unknown MCP resource URI: {uri}", params={"uri": uri})


def _dispatch_rpc(
    request: Request,
    db: Session,
    user: UserRecord,
    mcp_token: McpTokenRecord,
    raw_body: Any,
) -> Response:
    if not isinstance(raw_body, dict):
        return _jsonrpc_err(None, -32600, "Invalid Request", http_status=400)
    if raw_body.get("jsonrpc") != "2.0" or not isinstance(raw_body.get("method"), str):
        return _jsonrpc_err(raw_body.get("id"), -32600, "Invalid JSON-RPC 2.0 request", http_status=400)

    method = raw_body["method"]
    params = raw_body.get("params")
    if params is None:
        params = {}
    if not isinstance(params, dict):
        return _jsonrpc_err(raw_body.get("id"), -32602, "params must be an object")

    # JSON-RPC Notification（无 id 字段）按 Streamable HTTP 规范返回 202 空响应体
    if "id" not in raw_body:
        return Response(status_code=202)
    req_id = raw_body["id"]

    if method == "initialize":
        requested = params.get("protocolVersion")
        negotiated = (
            requested
            if isinstance(requested, str) and requested in SUPPORTED_PROTOCOL_VERSIONS
            else DEFAULT_PROTOCOL_VERSION
        )
        return _jsonrpc_ok(
            req_id,
            {
                "protocolVersion": negotiated,
                "capabilities": {
                    "tools": {"listChanged": False},
                    "resources": {"subscribe": False, "listChanged": False},
                    "prompts": {"listChanged": False},
                },
                "serverInfo": {"name": "pIES", "version": __version__},
                "instructions": _build_initialize_instructions(mcp_token),
            },
        )

    if method == "ping":
        return _jsonrpc_ok(req_id, {})

    if method == "tools/list":
        return _jsonrpc_ok(
            req_id,
            {
                "tools": [
                    {
                        "name": spec.name,
                        "description": spec.description,
                        "inputSchema": spec.input_schema,
                    }
                    for spec in _TOOLS
                ]
            },
        )

    if method == "tools/call":
        tool_name = params.get("name")
        if not isinstance(tool_name, str) or tool_name not in _TOOL_ENTRIES:
            return _jsonrpc_err(req_id, -32602, f"Unknown tool: {tool_name!r}")
        if "arguments" not in params:
            arguments: dict[str, Any] = {}
        elif not isinstance(params["arguments"], dict):
            return _jsonrpc_err(req_id, -32602, "Tool arguments must be an object")
        else:
            arguments = params["arguments"]

        validator, spec = _TOOL_ENTRIES[tool_name]
        schema_errors = sorted(validator.iter_errors(arguments), key=lambda e: list(e.path))
        if schema_errors:
            first = schema_errors[0]
            loc = ".".join(str(p) for p in first.path)
            detail = f"{loc}: {first.message}" if loc else first.message
            return _jsonrpc_err(
                req_id,
                -32602,
                f"Invalid tool arguments: {detail}",
                data={
                    "errors": [
                        {
                            "path": ".".join(str(p) for p in err.path),
                            "message": err.message,
                        }
                        for err in schema_errors
                    ]
                },
            )

        try:
            if spec.requires_task_submission and not mcp_token.allow_task_submission:
                raise ForbiddenError(
                    "Current MCP credential does not have compute submission and scheme "
                    "selection authorization enabled.",
                    message_key="ies.diag.perm.mcp_task_submission_required",
                    fix_hint_key="ies.fix.perm.denied",
                    params={
                        "tool": tool_name,
                        "mcp_token_id": mcp_token.id,
                        "required_capability": "allow_task_submission",
                    },
                )
            data = jsonable(spec.handler(db, user, mcp_token, request, arguments))
            return _jsonrpc_ok(
                req_id,
                {
                    "content": [
                        {"type": "text", "text": json.dumps(data, ensure_ascii=False)}
                    ],
                    "structuredContent": data,
                    "isError": False,
                },
            )
        except DataValidationError as exc:
            err_body = error_envelope(
                code=exc.code,
                message_key=exc.message_key,
                severity=exc.severity,
                blocking=exc.blocking,
                params={
                    "diagnostics": [d.to_dict() for d in exc.diagnostics],
                    "count": len(exc.diagnostics),
                },
            )
            return _jsonrpc_ok(
                req_id,
                {
                    "content": [
                        {"type": "text", "text": json.dumps(jsonable(err_body), ensure_ascii=False)}
                    ],
                    "isError": True,
                },
            )
        except AppError as exc:
            err_body = error_envelope(
                code=str(getattr(exc, "code", "API-APP-001")),
                message_key=str(getattr(exc, "message_key", "ies.error.app")),
                severity=str(getattr(exc, "severity", "error")),
                blocking=bool(getattr(exc, "blocking", True)),
                params=getattr(exc, "params", None),
                location=getattr(exc, "location", None),
                fix_hint_key=str(getattr(exc, "fix_hint_key", "") or ""),
                ref_ids=list(getattr(exc, "ref_ids", ()) or ()),
            )
            return _jsonrpc_ok(
                req_id,
                {
                    "content": [
                        {"type": "text", "text": json.dumps(jsonable(err_body), ensure_ascii=False)}
                    ],
                    "isError": True,
                },
            )
        except Exception:
            logger.exception("MCP tool unhandled error: tool=%s user_id=%s", tool_name, user.id)
            err_body = error_envelope(
                code="API-500-001",
                message_key="ies.error.internal",
            )
            return _jsonrpc_ok(
                req_id,
                {
                    "content": [
                        {"type": "text", "text": json.dumps(err_body, ensure_ascii=False)}
                    ],
                    "isError": True,
                },
            )

    if method == "resources/list":
        return _jsonrpc_ok(req_id, {"resources": _list_resources()})

    if method == "resources/read":
        uri = params.get("uri")
        if not isinstance(uri, str) or not uri.strip():
            return _jsonrpc_err(req_id, -32602, "Resource uri must be a non-empty string")
        try:
            return _jsonrpc_ok(req_id, _read_resource(uri.strip()))
        except NotFoundError as exc:
            return _jsonrpc_err(req_id, -32002, str(exc), data={"uri": uri.strip()})

    if method == "prompts/list":
        return _jsonrpc_ok(req_id, {"prompts": list(_PROMPTS)})

    if method == "prompts/get":
        prompt_name = params.get("name")
        if not isinstance(prompt_name, str) or not prompt_name.strip():
            return _jsonrpc_err(req_id, -32602, "Prompt name must be a non-empty string")
        if "arguments" not in params:
            prompt_args: dict[str, Any] = {}
        elif not isinstance(params["arguments"], dict):
            return _jsonrpc_err(req_id, -32602, "Prompt arguments must be an object")
        else:
            prompt_args = params["arguments"]
        try:
            return _jsonrpc_ok(req_id, _render_prompt(prompt_name.strip(), prompt_args))
        except NotFoundError as exc:
            return _jsonrpc_err(req_id, -32602, str(exc))

    return _jsonrpc_err(req_id, -32601, f"Method not found: {method}")


# ---------------------------------------------------------------------------
# FastAPI Streamable HTTP 路由 (/api/mcp)
# ---------------------------------------------------------------------------


@router.get("/mcp", include_in_schema=False)
@router.delete("/mcp", include_in_schema=False)
def mcp_method_not_allowed() -> Response:
    """无状态 Streamable HTTP 模式明确声明仅支持 POST（不建立 SSE 长连接）。"""
    return Response(status_code=405, headers={"Allow": "POST"})


@router.post("/mcp", summary="pIES 无状态 Streamable HTTP MCP 入口")
async def mcp_endpoint(
    request: Request,
    db: DbSession,
    auth: McpAuth,
) -> Response:
    """处理 JSON-RPC 2.0 MCP 请求（仅接受专用 Bearer MCP 凭证，拒绝浏览器 Cookie）。"""
    user, mcp_token = auth
    body_bytes = await request.body()
    if not body_bytes:
        return _jsonrpc_err(None, -32700, "Parse error: empty request body", http_status=400)
    try:
        raw_body = json.loads(body_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return _jsonrpc_err(None, -32700, "Parse error", http_status=400)
    return await run_in_threadpool(_dispatch_rpc, request, db, user, mcp_token, raw_body)
