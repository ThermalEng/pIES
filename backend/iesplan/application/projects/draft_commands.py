"""草稿语义命令单一权威规格源（application/projects.draft_commands）。

由本模块唯一声明全部 14 种草稿命令的写入单元、payload 结构、必填字段、字段来源、
更新语义与最小有效示例，同时派生 MCP `update_project_draft` 枚举与只读发现工具
`get_draft_command_schema` 的投影，确保命令契约与 `lifecycle.py` 处理器集合严格一致。
"""

from __future__ import annotations

import copy
from collections.abc import Mapping
from typing import Any

from jsonschema import Draft202012Validator, validators

from iesplan.core.errors import NotFoundError
from iesplan.project import InvalidRequestError

DRAFT_COMMAND_UNITS: tuple[str, ...] = (
    "model",
    "assembly",
    "layout",
    "config",
    "project",
    "task",
)

_DRAFT_COMMAND_SPECS_RAW: tuple[dict[str, Any], ...] = (
    {
        "type": "model.clone_prototype",
        "unit": "model",
        "summary": (
            "Copy-on-Drop clone an installed & enabled device prototype from the library "
            "into a self-contained project device node."
        ),
        "required_fields": ["name"],
        "payload_schema": {
            "type": "object",
            "required": ["name"],
            "properties": {
                "artifact_id": {
                    "type": "integer",
                    "minimum": 1,
                    "description": (
                        "Numeric device artifact id from list_enabled_devices "
                        "(mutually exclusive with prototype_id)."
                    ),
                },
                "prototype_id": {
                    "type": "string",
                    "minLength": 1,
                    "description": (
                        "Device prototype stable_id from list_enabled_devices "
                        "(mutually exclusive with artifact_id)."
                    ),
                },
                "name": {
                    "type": "string",
                    "minLength": 1,
                    "description": "Unique device instance name inside the project draft.",
                },
                "asset_origin": {
                    "type": "string",
                    "enum": ["existing", "new"],
                    "description": "Optional override of the prototype default asset_origin.",
                },
                "position": {
                    "type": "object",
                    "description": "Optional canvas layout coordinates (e.g. {x, y}).",
                },
                "fx_rate": {
                    "type": "string",
                    "description": (
                        "Optional manual FX rate (1 project_currency = X quote_currency) "
                        "used for one-time quote localization."
                    ),
                },
                "save_exchange_rate": {
                    "type": "boolean",
                    "description": "When true, persist fx_rate into project.exchange_rates.",
                },
                "confirm_quote": {
                    "type": "boolean",
                    "description": "Explicitly confirm quote basis / cross-region energy pricing.",
                },
                "economics": {
                    "type": "object",
                    "description": "Optional localized economics overrides applied on drop.",
                },
                "convert_price_series": {
                    "type": "boolean",
                    "description": (
                        "When true with fx_rate, convert bundled price CSV into a new "
                        "project price version recording conversion_note."
                    ),
                },
            },
            "oneOf": [
                {"required": ["artifact_id"]},
                {"required": ["prototype_id"]},
            ],
            "additionalProperties": False,
        },
        "field_sources": {
            "artifact_id": {
                "tool": "list_enabled_devices",
                "field": "devices[].id",
                "note": "Use exactly one of artifact_id or prototype_id (XOR).",
            },
            "prototype_id": {
                "tool": "list_enabled_devices",
                "field": "devices[].stable_id",
                "note": "Use exactly one of artifact_id or prototype_id (XOR).",
            },
        },
        "update_semantics": (
            "Appends a new self-contained device node named `name` (fails if `name` already "
            "exists). Bundled seed CSVs are imported at their native resolution first; slots "
            "are auto-bound ONLY when native resolution matches project.baseline_resolution, "
            "otherwise slots stay unbound and are reported in unbound_notices while imported "
            "dataset versions remain available."
        ),
        "minimal_example": {
            "unit": "model",
            "type": "model.clone_prototype",
            "payload": {"prototype_id": "ies.device.grid_connection", "name": "grid_1"},
        },
        "related_tools": [
            "list_enabled_devices",
            "get_local_artifact",
            "get_project",
            "update_project_draft",
        ],
    },
    {
        "type": "model.upsert_device",
        "unit": "model",
        "summary": (
            "Create or update a self-contained project device node (properties, interfaces, "
            "equations, predefined_interfaces, economics, or layout position)."
        ),
        "required_fields": ["name"],
        "payload_schema": {
            "type": "object",
            "required": ["name"],
            "properties": {
                "name": {"type": "string", "minLength": 1},
                "asset_origin": {
                    "type": "string",
                    "enum": ["existing", "new"],
                    "description": "Required when creating a brand-new inline device node.",
                },
                "names": {"type": "object", "description": "Optional bilingual display names."},
                "category": {
                    "type": ["string", "null"],
                    "enum": ["boundary", "generation", "conversion", "storage", "load", "network", None],
                    "description": "Optional self-contained device technical category (pass null to clear).",
                },
                "source_prototype": {
                    "type": "object",
                    "description": "Optional read-only provenance metadata.",
                },
                "properties": {
                    "type": "object",
                    "additionalProperties": {"type": "object"},
                    "description": "Required when creating a new device; replaces full section.",
                },
                "interfaces": {
                    "type": "object",
                    "additionalProperties": {"type": "object"},
                    "description": "Required when creating a new device; replaces full section.",
                },
                "equations": {
                    "type": "object",
                    "description": "Required when creating a new device; replaces full section.",
                },
                "predefined_interfaces": {
                    "type": "object",
                    "description": (
                        "Map of predefined interface id to {mode: 'constant', value} or "
                        "{mode: 'data_repeat'|'data_full', dataset_version_id, column?}."
                    ),
                },
                "economics": {
                    "type": ["object", "null"],
                    "description": (
                        "Device-bound economics (existing: energy_tariffs; new: construction[] / "
                        "maintenance[]). Pass null to clear economics."
                    ),
                },
                "extensions": {"type": "object"},
                "position": {"type": "object"},
            },
            "additionalProperties": False,
        },
        "field_sources": {
            "name": {
                "tool": "get_project",
                "field": "draft.devices_summary[].name",
                "note": "Existing device name to update, or new unique name to create.",
            },
            "predefined_interfaces.<iface>.dataset_version_id": {
                "tool": "list_project_datasets",
                "field": "datasets[].latest_version.id",
                "note": "Must belong to the same project.",
            },
            "economics.energy_tariffs.<iface>.pricing.ref": {
                "tool": "upload_dataset_version",
                "field": "quality_report.price_object_id",
                "note": "Opaque price_object_id for ies.price-series time_series/monthly_daily.",
            },
            "economics.*.*.tax_category": {
                "tool": "get_project_effective_finance",
                "field": "effective_finance_config.tax_categories",
                "note": "Must reference a valid tax_category key in EffectiveFinanceConfig.",
            },
        },
        "update_semantics": (
            "Creates a new self-contained node (conditionally requiring asset_origin, properties, "
            "interfaces, and equations) or updates an existing node by `name`. Any dictionary "
            "section provided replaces that whole section on the device; omitted sections stay "
            "unchanged. Pass `economics: null` to remove economics."
        ),
        "minimal_example": {
            "unit": "model",
            "type": "model.upsert_device",
            "payload": {
                "name": "load_1",
                "predefined_interfaces": {
                    "p_el": {"mode": "data_repeat", "dataset_version_id": 5, "column": "p_el"}
                },
            },
        },
        "related_tools": [
            "get_project",
            "list_project_datasets",
            "get_project_effective_finance",
            "update_project_draft",
        ],
    },
    {
        "type": "model.duplicate_device",
        "unit": "model",
        "summary": "Deep-copy an existing draft device node into an independent new node.",
        "required_fields": ["source_name", "name"],
        "payload_schema": {
            "type": "object",
            "required": ["source_name", "name"],
            "properties": {
                "source_name": {"type": "string", "minLength": 1},
                "name": {"type": "string", "minLength": 1},
                "position": {"type": "object"},
            },
            "additionalProperties": False,
        },
        "field_sources": {
            "source_name": {
                "tool": "get_project",
                "field": "draft.devices_summary[].name",
                "note": "Existing device name in the current draft.",
            }
        },
        "update_semantics": (
            "Deep-clones `source_name` into a new independent device named `name`; subsequent "
            "edits to either node do not affect the other."
        ),
        "minimal_example": {
            "unit": "model",
            "type": "model.duplicate_device",
            "payload": {"source_name": "pv_1", "name": "pv_2"},
        },
        "related_tools": ["get_project", "update_project_draft"],
    },
    {
        "type": "model.rename_device",
        "unit": "model",
        "summary": "Rename an existing device in place and update all connections and layout.",
        "required_fields": ["name", "new_name"],
        "payload_schema": {
            "type": "object",
            "required": ["name", "new_name"],
            "properties": {
                "name": {"type": "string", "minLength": 1},
                "new_name": {"type": "string", "minLength": 1},
            },
            "additionalProperties": False,
        },
        "field_sources": {
            "name": {
                "tool": "get_project",
                "field": "draft.devices_summary[].name",
                "note": "Existing device name in the current draft.",
            }
        },
        "update_semantics": (
            "Renames device `name` to `new_name` in place, cascading updates to connections "
            "(from_device/to_device) and layout.positions without re-instantiating the device."
        ),
        "minimal_example": {
            "unit": "model",
            "type": "model.rename_device",
            "payload": {"name": "pv_1", "new_name": "rooftop_pv"},
        },
        "related_tools": ["get_project", "update_project_draft"],
    },
    {
        "type": "model.remove_device",
        "unit": "model",
        "summary": "Remove a device from the draft and cascade-delete its connections and layout.",
        "required_fields": ["name"],
        "payload_schema": {
            "type": "object",
            "required": ["name"],
            "properties": {"name": {"type": "string", "minLength": 1}},
            "additionalProperties": False,
        },
        "field_sources": {
            "name": {
                "tool": "get_project",
                "field": "draft.devices_summary[].name",
                "note": "Existing device name in the current draft.",
            }
        },
        "update_semantics": (
            "Deletes device `name` along with all incident connections and its layout position."
        ),
        "minimal_example": {
            "unit": "model",
            "type": "model.remove_device",
            "payload": {"name": "pv_2"},
        },
        "related_tools": ["get_project", "update_project_draft"],
    },
    {
        "type": "model.upsert_connection",
        "unit": "model",
        "summary": "Create or update a directed connection between two connectable device ports.",
        "required_fields": ["from_device", "from_port", "to_device", "to_port"],
        "payload_schema": {
            "type": "object",
            "required": ["from_device", "from_port", "to_device", "to_port"],
            "properties": {
                "name": {
                    "type": "string",
                    "minLength": 1,
                    "description": (
                        "Optional connection identifier; defaults to "
                        "`<from_device>.<from_port>-><to_device>.<to_port>`."
                    ),
                },
                "from_device": {"type": "string", "minLength": 1},
                "from_port": {"type": "string", "minLength": 1},
                "to_device": {"type": "string", "minLength": 1},
                "to_port": {"type": "string", "minLength": 1},
            },
            "additionalProperties": False,
        },
        "field_sources": {
            "from_device": {
                "tool": "get_project",
                "field": "draft.devices_summary[].name",
                "note": "Source device name (not planning ref).",
            },
            "from_port": {
                "tool": "get_project",
                "field": "draft.devices_summary[].ports[].id",
                "note": "Connectable output or bidirectional port id on from_device.",
            },
            "to_device": {
                "tool": "get_project",
                "field": "draft.devices_summary[].name",
                "note": "Target device name (not planning ref).",
            },
            "to_port": {
                "tool": "get_project",
                "field": "draft.devices_summary[].ports[].id",
                "note": "Connectable input or bidirectional port id on to_device.",
            },
        },
        "update_semantics": (
            "Creates or replaces a connection keyed by `name`. Rejects unknown fields."
        ),
        "minimal_example": {
            "unit": "model",
            "type": "model.upsert_connection",
            "payload": {
                "from_device": "grid_1",
                "from_port": "p_out",
                "to_device": "bus_el",
                "to_port": "p_in",
            },
        },
        "related_tools": ["get_project", "validate_project", "update_project_draft"],
    },
    {
        "type": "model.remove_connection",
        "unit": "model",
        "summary": "Remove an existing connection by exact connection name.",
        "required_fields": ["name"],
        "payload_schema": {
            "type": "object",
            "required": ["name"],
            "properties": {"name": {"type": "string", "minLength": 1}},
            "additionalProperties": False,
        },
        "field_sources": {
            "name": {
                "tool": "get_project",
                "field": "draft.connections[].name",
                "note": "Exact connection name in the current draft.",
            }
        },
        "update_semantics": "Removes the single connection matching `name`.",
        "minimal_example": {
            "unit": "model",
            "type": "model.remove_connection",
            "payload": {"name": "grid_1.p_out->bus_el.p_in"},
        },
        "related_tools": ["get_project", "update_project_draft"],
    },
    {
        "type": "assembly.set_system_equations",
        "unit": "assembly",
        "summary": "Replace the draft's system_equations and outputs declarations in full.",
        "required_fields": ["system_equations", "outputs"],
        "payload_schema": {
            "type": "object",
            "required": ["system_equations", "outputs"],
            "properties": {
                "system_equations": {"type": "object"},
                "outputs": {"type": "object"},
            },
            "additionalProperties": False,
        },
        "field_sources": {
            "system_equations": {
                "tool": "get_help_doc",
                "field": "doc_id='assembly-yaml'",
                "note": "Follow the assembly YAML system_equations block syntax.",
            },
            "outputs": {
                "tool": "get_help_doc",
                "field": "doc_id='assembly-yaml'",
                "note": "Follow the assembly YAML outputs (series/metrics) syntax.",
            },
        },
        "update_semantics": (
            "Full replacement of both `system_equations` and `outputs` on the draft; "
            "both keys are required and no extra keys are accepted."
        ),
        "minimal_example": {
            "unit": "assembly",
            "type": "assembly.set_system_equations",
            "payload": {"system_equations": {}, "outputs": {"series": [], "metrics": []}},
        },
        "related_tools": ["get_help_doc", "get_project", "validate_project", "update_project_draft"],
    },
    {
        "type": "layout.patch",
        "unit": "layout",
        "summary": "Merge-patch canvas display layout metadata (positions, viewport).",
        "required_fields": [],
        "payload_schema": {
            "type": "object",
            "properties": {"positions": {"type": ["object", "null"]}},
            "additionalProperties": True,
        },
        "field_sources": {
            "positions.<device_name>": {
                "tool": "get_project",
                "field": "draft.devices_summary[].name",
                "note": "Device name keys in the current draft.",
            }
        },
        "update_semantics": (
            "Applies RFC 7396 JSON Merge Patch onto draft `layout`; display metadata only, "
            "does not change engineering semantics."
        ),
        "minimal_example": {
            "unit": "layout",
            "type": "layout.patch",
            "payload": {"positions": {"grid_1": {"x": 120, "y": 200}}},
        },
        "related_tools": ["get_project", "update_project_draft"],
    },
    {
        "type": "config.patch",
        "unit": "config",
        "summary": "Merge-patch the draft's working calc_config scratchpad.",
        "required_fields": [],
        "payload_schema": {"type": "object", "additionalProperties": True},
        "field_sources": {},
        "update_semantics": (
            "Applies RFC 7396 JSON Merge Patch onto draft `calc_config`. Authoritative "
            "CalculationConfig revisions for task submission are saved via "
            "save_project_calculation_config."
        ),
        "minimal_example": {
            "unit": "config",
            "type": "config.patch",
            "payload": {"precision": "medium"},
        },
        "related_tools": [
            "save_project_calculation_config",
            "get_project_calculation_config",
            "update_project_draft",
        ],
    },
    {
        "type": "config.set_variable",
        "unit": "config",
        "summary": "Upsert a variable entry in draft calc_config.variables by name.",
        "required_fields": ["name"],
        "payload_schema": {
            "type": "object",
            "required": ["name"],
            "properties": {"name": {"type": "string", "minLength": 1}},
            "additionalProperties": True,
        },
        "field_sources": {},
        "update_semantics": (
            "Updates existing attributes of the named entry in draft `calc_config.variables` "
            "(or appends a new entry if absent). Authoritative planning variables are saved "
            "via save_project_planning_config."
        ),
        "minimal_example": {
            "unit": "config",
            "type": "config.set_variable",
            "payload": {"name": "pv_cap", "lower": 0, "upper": 500},
        },
        "related_tools": ["save_project_planning_config", "update_project_draft"],
    },
    {
        "type": "project.set_language",
        "unit": "project",
        "summary": "Set the project draft language (zh-CN or en).",
        "required_fields": ["language"],
        "payload_schema": {
            "type": "object",
            "required": ["language"],
            "properties": {"language": {"type": "string", "enum": ["zh-CN", "en"]}},
            "additionalProperties": False,
        },
        "field_sources": {},
        "update_semantics": (
            "Replaces draft `language` (`zh-CN` or `en`), frozen into subsequent versions."
        ),
        "minimal_example": {
            "unit": "project",
            "type": "project.set_language",
            "payload": {"language": "zh-CN"},
        },
        "related_tools": ["get_project", "update_project_draft"],
    },
    {
        "type": "project.set_extensions",
        "unit": "project",
        "summary": "Merge-patch namespaced extension declarations on the project draft.",
        "required_fields": ["extensions"],
        "payload_schema": {
            "type": "object",
            "required": ["extensions"],
            "properties": {"extensions": {"type": "object"}},
            "additionalProperties": False,
        },
        "field_sources": {},
        "update_semantics": "Applies RFC 7396 JSON Merge Patch onto draft `extensions`.",
        "minimal_example": {
            "unit": "project",
            "type": "project.set_extensions",
            "payload": {"extensions": {"vendor.custom": {"note": "pilot"}}},
        },
        "related_tools": ["get_project", "update_project_draft"],
    },
    {
        "type": "task.set_working_inputs",
        "unit": "task",
        "summary": "Stage editable task-submission working inputs on the draft.",
        "required_fields": ["working"],
        "payload_schema": {
            "type": "object",
            "required": ["working"],
            "properties": {"working": {"type": "object"}},
            "additionalProperties": False,
        },
        "field_sources": {},
        "update_semantics": (
            "Replaces draft `task_working_inputs` as a staging object; incomplete editing "
            "states are permitted here while authoritative submission checks run in submit_task."
        ),
        "minimal_example": {
            "unit": "task",
            "type": "task.set_working_inputs",
            "payload": {"working": {"task_type": "optimization", "discount_rate": 0.08}},
        },
        "related_tools": ["submit_task", "get_project", "update_project_draft"],
    },
)

DRAFT_COMMAND_SPECS_BY_TYPE: dict[str, dict[str, Any]] = {
    spec["type"]: spec for spec in _DRAFT_COMMAND_SPECS_RAW
}

DRAFT_COMMAND_TYPES: tuple[str, ...] = tuple(spec["type"] for spec in _DRAFT_COMMAND_SPECS_RAW)

_STRICT_INT_TYPE_CHECKER = Draft202012Validator.TYPE_CHECKER.redefine(
    "integer",
    lambda _checker, instance: isinstance(instance, int) and not isinstance(instance, bool),
)
_StrictDraftCommandValidator = validators.extend(
    Draft202012Validator,
    type_checker=_STRICT_INT_TYPE_CHECKER,
)

_DRAFT_COMMAND_VALIDATORS: dict[str, Draft202012Validator] = {
    ctype: _StrictDraftCommandValidator(spec["payload_schema"])
    for ctype, spec in DRAFT_COMMAND_SPECS_BY_TYPE.items()
}


def validate_draft_command_payload(command_type: str, payload: Mapping[str, Any]) -> None:
    """按单一权威 payload_schema 校验草稿命令结构约束，非法负载统一抛出 PROJ-CMD-005。"""
    validator = _DRAFT_COMMAND_VALIDATORS.get(command_type)
    if validator is None:
        return
    errors = sorted(validator.iter_errors(payload), key=lambda e: list(e.path))
    if not errors:
        return
    first = errors[0]
    loc = ".".join(str(part) for part in first.path)
    detail = f"{loc}: {first.message}" if loc else first.message
    params: dict[str, Any] = {"command_type": command_type, "detail": detail}
    location_field = f"payload.{loc}" if loc else "payload"
    if first.validator == "required":
        req_fields = first.validator_value if isinstance(first.validator_value, list) else []
        target_obj = first.instance if isinstance(first.instance, Mapping) else payload
        missing = [
            str(k)
            for k in req_fields
            if isinstance(k, str) and k not in target_obj
        ]
        if missing:
            params["missing"] = missing
            location_field = f"payload.{loc}.{missing[0]}" if loc else f"payload.{missing[0]}"
    elif first.validator == "additionalProperties":
        allowed = set(
            (DRAFT_COMMAND_SPECS_BY_TYPE[command_type]["payload_schema"].get("properties") or {})
            .keys()
        )
        extra = sorted(k for k in payload if k not in allowed)
        if extra:
            params["extra"] = extra
            if not loc:
                location_field = f"payload.{extra[0]}"
    raise InvalidRequestError(
        f"{command_type} payload invalid: {detail}",
        code="PROJ-CMD-005",
        message_key="ies.diag.proj.cmd_payload",
        fix_hint_key="ies.fix.proj.cmd_payload",
        params=params,
        location={"field": location_field},
    )


def list_draft_command_schemas() -> dict[str, Any]:
    """返回全部 14 种草稿命令的精简索引目录。"""
    return {
        "commands": [
            {
                "type": spec["type"],
                "unit": spec["unit"],
                "summary": spec["summary"],
                "required_fields": list(spec["required_fields"]),
            }
            for spec in _DRAFT_COMMAND_SPECS_RAW
        ],
        "total": len(_DRAFT_COMMAND_SPECS_RAW),
    }


def get_draft_command_schema(command_type: str) -> dict[str, Any]:
    """按命令类型返回单条草稿命令的完整权威规格副本。"""
    spec = DRAFT_COMMAND_SPECS_BY_TYPE.get(command_type)
    if spec is None:
        raise NotFoundError(
            f"Unknown draft command type: {command_type}",
            params={
                "reason": f"Unknown draft command type: {command_type}",
                "command_type": command_type,
                "available": list(DRAFT_COMMAND_TYPES),
            },
        )
    return copy.deepcopy(spec)


__all__ = [
    "DRAFT_COMMAND_SPECS_BY_TYPE",
    "DRAFT_COMMAND_TYPES",
    "DRAFT_COMMAND_UNITS",
    "get_draft_command_schema",
    "list_draft_command_schemas",
    "validate_draft_command_payload",
]
