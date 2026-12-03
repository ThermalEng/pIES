"""无状态 Streamable HTTP MCP 传输适配层（/api/mcp）。

遵循《架构宪法》§4.11、§8、§16 与《MCP 协同适配》规范：
- 与前端 HTTP REST 平级，直接调用现有 `application.<family>` 公开用例门面；
- 仅接受 `Authorization: Bearer <mcp_token>`，拒绝浏览器会话 Cookie；
- 纯无状态 JSON-RPC 2.0 POST 入口（Notification 返回 202 空体，GET/DELETE 返回 405）；
- 绝不导入 ORM、绝不执行事务提交、绝不回环调用 HTTP、绝不按客户端路径读服务端磁盘。
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from typing import Annotated, Any

from fastapi import APIRouter, Body, Depends, Request, Response
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from iesplan import __version__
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
    models as models_app,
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
from iesplan.core.errors import AppError, NotFoundError, error_envelope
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


def _stage_registries(request: Request) -> dict[str, Any]:
    bootstrap = getattr(request.app.state, "bootstrap_context", None)
    if bootstrap is None:
        return {
            "predictor_registry": None,
            "generator_registry": None,
            "solver_registry": None,
            "evaluator_registry": None,
            "algorithm_registry": None,
        }
    return {
        "predictor_registry": getattr(bootstrap, "predictor_registry", None),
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


def _require_int(args: dict[str, Any], key: str, *, minimum: int | None = None) -> int:
    raw = args.get(key)
    if isinstance(raw, bool) or not isinstance(raw, int):
        raise ValueError(f"Parameter '{key}' must be an integer")
    if minimum is not None and raw < minimum:
        raise ValueError(f"Parameter '{key}' must be >= {minimum}")
    return raw


def _optional_int(args: dict[str, Any], key: str, *, minimum: int | None = None) -> int | None:
    raw = args.get(key)
    if raw is None:
        return None
    return _require_int(args, key, minimum=minimum)


def _require_str(args: dict[str, Any], key: str) -> str:
    raw = args.get(key)
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError(f"Parameter '{key}' must be a non-empty string")
    return raw.strip()


def _optional_str(args: dict[str, Any], key: str) -> str | None:
    raw = args.get(key)
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise ValueError(f"Parameter '{key}' must be a string")
    return raw.strip() or None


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
        "created_by": ds.created_by,
        "created_at": ds.created_at,
        "updated_at": ds.updated_at,
    }


# ---------------------------------------------------------------------------
# S1 只读发现工具实现（全部委托 application 公开门面与 core.schemas）
# ---------------------------------------------------------------------------


def _tool_get_platform_semantics(
    _db: Session, _user: UserRecord, _tok: McpTokenRecord, _req: Request, args: dict[str, Any]
) -> dict[str, Any]:
    data = load_platform_semantics()
    domain = _optional_str(args, "domain")
    if domain is None:
        return {"semantics": data}
    domains = data.get("domains") or {}
    if domain not in domains:
        raise NotFoundError(
            f"Unknown semantics domain: {domain}",
            params={"domain": domain, "available": sorted(domains.keys())},
        )
    return {
        "schema": data.get("schema"),
        "schema_version": data.get("schema_version"),
        "domain": domain,
        "fields": domains[domain],
    }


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
    filename = _require_str(args, "filename")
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
    locale = _optional_str(args, "locale") or "zh-CN"
    docs = list_manual_docs(locale)
    return {"locale": locale, "items": docs, "total": len(docs)}


def _tool_get_help_doc(
    _db: Session, _user: UserRecord, _tok: McpTokenRecord, _req: Request, args: dict[str, Any]
) -> dict[str, Any]:
    doc_id = _require_str(args, "doc_id")
    locale = _optional_str(args, "locale") or "zh-CN"
    try:
        return read_manual_doc(doc_id, locale)
    except FileNotFoundError as exc:
        raise NotFoundError(str(exc), params={"doc_id": doc_id, "locale": locale}) from exc


def _tool_list_enabled_devices(
    db: Session, user: UserRecord, _tok: McpTokenRecord, _req: Request, args: dict[str, Any]
) -> dict[str, Any]:
    project_id = _optional_int(args, "project_id", minimum=1)
    if project_id is not None:
        return models_app.list_project_device_types(db, user, project_id)
    return models_app.list_device_types(db, user)


def _tool_list_available_plugins(
    db: Session, user: UserRecord, _tok: McpTokenRecord, req: Request, _args: dict[str, Any]
) -> dict[str, Any]:
    return ecosystem_app.get_stage_catalog_case(db, user, **_stage_registries(req))


def _tool_list_finance_profiles(
    db: Session, user: UserRecord, _tok: McpTokenRecord, _req: Request, _args: dict[str, Any]
) -> dict[str, Any]:
    return config_app.list_finance_profiles_case(db, user)


def _tool_get_finance_profile(
    db: Session, user: UserRecord, _tok: McpTokenRecord, _req: Request, args: dict[str, Any]
) -> dict[str, Any]:
    profile_id = _require_str(args, "profile_id")
    return config_app.get_finance_profile_case(db, user, profile_id)


def _tool_list_projects(
    db: Session, user: UserRecord, _tok: McpTokenRecord, _req: Request, args: dict[str, Any]
) -> dict[str, Any]:
    status = _optional_str(args, "status")
    if status is not None and status not in ("active", "archived"):
        raise ValueError("Parameter 'status' must be 'active' or 'archived'")
    items = projects_app.list_visible_projects(db, user, status=status)
    return {"projects": items, "total": len(items)}


def _tool_get_project(
    db: Session, user: UserRecord, _tok: McpTokenRecord, _req: Request, args: dict[str, Any]
) -> dict[str, Any]:
    project_id = _require_int(args, "project_id", minimum=1)
    view = projects_app.get_project_view(db, user, project_id)

    def _opt(fn: Callable[[], dict[str, Any]]) -> dict[str, Any] | None:
        try:
            return fn()
        except NotFoundError:
            return None

    return {
        **view,
        "configs": {
            "finance_profile": _opt(lambda: config_app.get_project_profile_case(db, user, project_id)),
            "effective_finance": _opt(lambda: config_app.get_effective_finance_case(db, user, project_id)),
            "planning_config": _opt(lambda: config_app.get_planning_config_case(db, user, project_id)),
            "calculation_config": _opt(
                lambda: config_app.get_calculation_config_case(db, user, project_id)
            ),
        },
    }


def _tool_list_project_datasets(
    db: Session, user: UserRecord, _tok: McpTokenRecord, _req: Request, args: dict[str, Any]
) -> dict[str, Any]:
    project_id = _require_int(args, "project_id", minimum=1)
    items = datasets_app.list_datasets_case(db, user, project_id=project_id)
    return {
        "datasets": [
            {
                "dataset": _dataset_summary(item["dataset"]),
                "latest_version": (
                    _dataset_version_summary(item["latest_version"])
                    if item["latest_version"] is not None
                    else None
                ),
            }
            for item in items
        ],
        "total": len(items),
    }


def _tool_get_dataset_profile(
    db: Session, user: UserRecord, _tok: McpTokenRecord, _req: Request, args: dict[str, Any]
) -> dict[str, Any]:
    project_id = _require_int(args, "project_id", minimum=1)
    dataset_id = _require_int(args, "dataset_id", minimum=1)
    version_no = _require_int(args, "version_no", minimum=1)
    column = _optional_str(args, "column")
    start = _optional_int(args, "start", minimum=0)
    window = _optional_str(args, "window") or "first_week"
    if window not in ("first_week", "peak_day", "peak_week", "valley_week"):
        raise ValueError("Parameter 'window' must be first_week|peak_day|peak_week|valley_week")
    return datasets_app.get_dataset_profile_case(
        db,
        user,
        project_id=project_id,
        dataset_id=dataset_id,
        version_no=version_no,
        column=column,
        start=start,
        window=window,
    )


def _tool_validate_project(
    db: Session, user: UserRecord, _tok: McpTokenRecord, _req: Request, args: dict[str, Any]
) -> dict[str, Any]:
    project_id = _require_int(args, "project_id", minimum=1)
    return validations_app.run_validation_case(db, user, project_id)


def _tool_list_project_tasks(
    db: Session, user: UserRecord, _tok: McpTokenRecord, _req: Request, args: dict[str, Any]
) -> dict[str, Any]:
    project_id = _require_int(args, "project_id", minimum=1)
    task_type = _optional_str(args, "task_type")
    status = _optional_str(args, "status")
    outcome = _optional_str(args, "outcome")
    cursor = _optional_int(args, "cursor", minimum=1)
    limit = _optional_int(args, "limit", minimum=1) or 20
    if limit > 100:
        limit = 100
    return tasks_app.list_tasks(
        db,
        user,
        project_id,
        task_type=task_type,
        status=status,
        outcome=outcome,
        cursor=cursor,
        limit=limit,
    )


def _tool_get_task_detail(
    db: Session, user: UserRecord, _tok: McpTokenRecord, _req: Request, args: dict[str, Any]
) -> dict[str, Any]:
    project_id = _require_int(args, "project_id", minimum=1)
    task_id = _require_int(args, "task_id", minimum=1)
    return {"task": tasks_app.task_detail(db, user, project_id, task_id)}


def _tool_get_task_result(
    db: Session, user: UserRecord, _tok: McpTokenRecord, _req: Request, args: dict[str, Any]
) -> dict[str, Any]:
    project_id = _require_int(args, "project_id", minimum=1)
    task_id = _require_int(args, "task_id", minimum=1)
    return {"result": results_app.result_view(db, user, project_id, task_id)}


def _tool_get_task_result_series(
    db: Session, user: UserRecord, _tok: McpTokenRecord, _req: Request, args: dict[str, Any]
) -> dict[str, Any]:
    project_id = _require_int(args, "project_id", minimum=1)
    task_id = _require_int(args, "task_id", minimum=1)
    field = _require_str(args, "field")
    start = _optional_int(args, "start", minimum=0)
    if start is None:
        start = 0
    end = _optional_int(args, "end", minimum=0)
    limit = _optional_int(args, "limit", minimum=1) or 1000
    if limit > 5000:
        limit = 5000
    solution_id = _optional_int(args, "solution_id", minimum=0)
    return results_app.read_task_hourly(
        db,
        user,
        project_id,
        task_id,
        field=field,
        start=start,
        end=end,
        limit=limit,
        solution_id=solution_id,
    )


ToolHandler = Callable[[Session, UserRecord, McpTokenRecord, Request, dict[str, Any]], dict[str, Any]]

_TOOLS: tuple[tuple[str, str, dict[str, Any], ToolHandler], ...] = (
    (
        "get_platform_semantics",
        "Read single-source platform engineering parameter semantics (units, definitions, "
        "engineering impacts, and option descriptions).",
        {
            "type": "object",
            "properties": {
                "domain": {
                    "type": "string",
                    "description": (
                        "Optional domain filter (finance, economic_bindings, planning, "
                        "calculation_config, evaluation, modeling)."
                    ),
                }
            },
            "additionalProperties": False,
        },
        _tool_get_platform_semantics,
    ),
    (
        "list_public_contracts",
        "List all single-source public contract JSON Schema filenames under contracts/schemas/.",
        {"type": "object", "properties": {}, "additionalProperties": False},
        _tool_list_public_contracts,
    ),
    (
        "get_public_contract",
        "Read a specific public contract JSON Schema by filename from contracts/schemas/.",
        {
            "type": "object",
            "required": ["filename"],
            "properties": {"filename": {"type": "string"}},
            "additionalProperties": False,
        },
        _tool_get_public_contract,
    ),
    (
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
    (
        "get_help_doc",
        "Read a published Help Center Markdown chapter by chapter id and locale.",
        {
            "type": "object",
            "required": ["doc_id"],
            "properties": {
                "doc_id": {"type": "string"},
                "locale": {"type": "string", "enum": ["zh-CN", "en-US"], "default": "zh-CN"},
            },
            "additionalProperties": False,
        },
        _tool_get_help_doc,
    ),
    (
        "list_enabled_devices",
        "List enabled device models, properties, ports (interfaces), and engineering semantics "
        "for the user (optionally including project-local saved models).",
        {
            "type": "object",
            "properties": {
                "project_id": {
                    "type": "integer",
                    "minimum": 1,
                    "description": "Optional project id to include project-scoped saved models.",
                }
            },
            "additionalProperties": False,
        },
        _tool_list_enabled_devices,
    ),
    (
        "list_available_plugins",
        "List enabled computation stage plugins (predictor, generator, solver, evaluator, "
        "algorithm), capabilities, consumes/produces contracts, and parameters_schema.",
        {"type": "object", "properties": {}, "additionalProperties": False},
        _tool_list_available_plugins,
    ),
    (
        "list_finance_profiles",
        "List registered regional FinanceProfile entries.",
        {"type": "object", "properties": {}, "additionalProperties": False},
        _tool_list_finance_profiles,
    ),
    (
        "get_finance_profile",
        "Read a registered regional FinanceProfile by profile_id.",
        {
            "type": "object",
            "required": ["profile_id"],
            "properties": {"profile_id": {"type": "string"}},
            "additionalProperties": False,
        },
        _tool_get_finance_profile,
    ),
    (
        "list_projects",
        "List projects visible to the credential owner.",
        {
            "type": "object",
            "properties": {"status": {"type": "string", "enum": ["active", "archived"]}},
            "additionalProperties": False,
        },
        _tool_list_projects,
    ),
    (
        "get_project",
        "Read project metadata, current working draft, version history, and saved "
        "finance/planning/calculation configurations.",
        {
            "type": "object",
            "required": ["project_id"],
            "properties": {"project_id": {"type": "integer", "minimum": 1}},
            "additionalProperties": False,
        },
        _tool_get_project,
    ),
    (
        "list_project_datasets",
        "List datasets in a project along with each dataset's latest version metadata and "
        "quality report.",
        {
            "type": "object",
            "required": ["project_id"],
            "properties": {"project_id": {"type": "integer", "minimum": 1}},
            "additionalProperties": False,
        },
        _tool_list_project_datasets,
    ),
    (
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
                "column": {"type": "string"},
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
    (
        "validate_project",
        "Run full-project assembly, data binding, finance, planning, and calculation config "
        "validation and return structured diagnostics.",
        {
            "type": "object",
            "required": ["project_id"],
            "properties": {"project_id": {"type": "integer", "minimum": 1}},
            "additionalProperties": False,
        },
        _tool_validate_project,
    ),
    (
        "list_project_tasks",
        "List computation and analysis tasks in a project with status and outcome filters.",
        {
            "type": "object",
            "required": ["project_id"],
            "properties": {
                "project_id": {"type": "integer", "minimum": 1},
                "task_type": {"type": "string"},
                "status": {"type": "string"},
                "outcome": {"type": "string"},
                "cursor": {"type": "integer", "minimum": 1},
                "limit": {"type": "integer", "minimum": 1, "maximum": 100, "default": 20},
            },
            "additionalProperties": False,
        },
        _tool_list_project_tasks,
    ),
    (
        "get_task_detail",
        "Read task status, outcome, attempts, diagnostics, and frozen snapshot summary.",
        {
            "type": "object",
            "required": ["project_id", "task_id"],
            "properties": {
                "project_id": {"type": "integer", "minimum": 1},
                "task_id": {"type": "integer", "minimum": 1},
            },
            "additionalProperties": False,
        },
        _tool_get_task_detail,
    ),
    (
        "get_task_result",
        "Read sealed task results including solver summary, financial evaluation, "
        "self-describing evaluation reports, and step series catalog.",
        {
            "type": "object",
            "required": ["project_id", "task_id"],
            "properties": {
                "project_id": {"type": "integer", "minimum": 1},
                "task_id": {"type": "integer", "minimum": 1},
            },
            "additionalProperties": False,
        },
        _tool_get_task_result,
    ),
    (
        "get_task_result_series",
        "Read a paginated step window [start, end) of a specific solved step series.",
        {
            "type": "object",
            "required": ["project_id", "task_id", "field"],
            "properties": {
                "project_id": {"type": "integer", "minimum": 1},
                "task_id": {"type": "integer", "minimum": 1},
                "field": {"type": "string", "description": "series_id from hourly_refs"},
                "start": {"type": "integer", "minimum": 0, "default": 0},
                "end": {"type": "integer", "minimum": 0},
                "limit": {"type": "integer", "minimum": 1, "maximum": 5000, "default": 1000},
                "solution_id": {"type": "integer", "minimum": 0},
            },
            "additionalProperties": False,
        },
        _tool_get_task_result_series,
    ),
)

_TOOL_MAP: dict[str, ToolHandler] = {name: handler for name, _, _, handler in _TOOLS}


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
            "Guided workflow for authoring a pure-technical device model (.device.yaml) "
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
                            "4. Record a concise `conversion_note` summarizing source workbook, "
                            "sheet, unit conversion, and any gap/leap-year handling.\n"
                            "5. After upload, inspect `get_dataset_profile` to verify integral "
                            "energy, peaks, and representative windows."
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
                            "2. Review datasets and dimensional profiles via `list_project_datasets` "
                            "and `get_dataset_profile`.\n"
                            "3. Review regional FinanceProfile options via `list_finance_profiles`.\n"
                            "4. Run `validate_project` and resolve every blocking diagnostic "
                            "before saving versions or submitting runs."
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
                            "2. Keep device models purely technical (no prices, costs, or code "
                            "paths) and plugins zero-SDK pure CLI processes reading `PIES_WORK_IN` "
                            "(/work/in) and writing `PIES_WORK_OUT` (/work/out).\n"
                            "3. Validate against public contracts before importing into the local "
                            "ecosystem catalog."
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


# ---------------------------------------------------------------------------
# FastAPI Streamable HTTP 路由 (/api/mcp)
# ---------------------------------------------------------------------------


@router.get("/mcp", include_in_schema=False)
@router.delete("/mcp", include_in_schema=False)
def mcp_method_not_allowed() -> Response:
    """无状态 Streamable HTTP 模式明确声明仅支持 POST（不建立 SSE 长连接）。"""
    return Response(status_code=405, headers={"Allow": "POST"})


def _require_mcp_auth(
    request: Request, db: DbSession
) -> tuple[UserRecord, McpTokenRecord]:
    token = _extract_mcp_bearer(request)
    return identity_app.resolve_mcp_auth_context(db, token=token)


McpAuth = Annotated[tuple[UserRecord, McpTokenRecord], Depends(_require_mcp_auth)]


@router.post("/mcp", summary="pIES 无状态 Streamable HTTP MCP 入口")
def mcp_endpoint(
    request: Request,
    db: DbSession,
    auth: McpAuth,
    raw_body: Annotated[Any, Body()] = None,
) -> Response:
    """处理 JSON-RPC 2.0 MCP 请求（仅接受专用 Bearer MCP 凭证，拒绝浏览器 Cookie）。"""
    user, mcp_token = auth

    if raw_body is None or not isinstance(raw_body, dict):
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
                "instructions": (
                    "pIES stateless MCP adapter. Discover engineering semantics, public schemas, "
                    "enabled devices/plugins, dataset profiles, validation diagnostics, and "
                    "sealed results directly from authoritative platform endpoints."
                ),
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
                        "name": name,
                        "description": desc,
                        "inputSchema": schema,
                    }
                    for name, desc, schema, _ in _TOOLS
                ]
            },
        )

    if method == "tools/call":
        tool_name = params.get("name")
        arguments = params.get("arguments") or {}
        if not isinstance(tool_name, str) or tool_name not in _TOOL_MAP:
            return _jsonrpc_err(req_id, -32602, f"Unknown tool: {tool_name!r}")
        if not isinstance(arguments, dict):
            return _jsonrpc_err(req_id, -32602, "Tool arguments must be an object")
        handler = _TOOL_MAP[tool_name]
        try:
            data = jsonable(handler(db, user, mcp_token, request, arguments))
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
        except ValueError as exc:
            err_body = error_envelope(
                code="API-REQ-001",
                message_key="ies.error.invalid_request",
                params={"detail": str(exc)},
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
        prompt_args = params.get("arguments") or {}
        if not isinstance(prompt_name, str) or not prompt_name.strip():
            return _jsonrpc_err(req_id, -32602, "Prompt name must be a non-empty string")
        if not isinstance(prompt_args, dict):
            return _jsonrpc_err(req_id, -32602, "Prompt arguments must be an object")
        try:
            return _jsonrpc_ok(req_id, _render_prompt(prompt_name.strip(), prompt_args))
        except NotFoundError as exc:
            return _jsonrpc_err(req_id, -32602, str(exc))

    return _jsonrpc_err(req_id, -32601, f"Method not found: {method}")
