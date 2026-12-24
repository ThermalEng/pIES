"""Official device fixtures from the Market sources or the baked offline suite."""

from __future__ import annotations

import json
from functools import cache
from pathlib import Path
from typing import Any

from iesplan import assembly as assembly_domain
from iesplan import ecosystem
from iesplan.assembly.context import CheckContext as AssemblyCheckContext
from iesplan.devices import (
    DeviceModelDocument,
    build_device_summary,
    canonical_bytes,
    load_device_file,
    parse_device_zip,
    to_assembly_node_dict,
)
from iesplan.storage import attach, put_object

OFFICIAL_DEVICE_IDS = (
    "ies.device.battery",
    "ies.device.cooling_load",
    "ies.device.electric_chiller",
    "ies.device.electric_load",
    "ies.device.gas_boiler",
    "ies.device.grid_connection",
    "ies.device.heat_load",
    "ies.device.heat_pump",
    "ies.device.power_curve",
    "ies.device.pv",
    "ies.device.transport_pipe",
)


def official_device_path(type_id: str) -> Path:
    market = Path(__file__).resolve().parents[2] / "market" / "artifacts" / "ies"
    if market.is_dir():
        candidates = sorted(
            (market / type_id).glob(f"r*/{type_id}.device.yaml"),
            key=lambda p: int(p.parent.name.removeprefix("r")),
        )
        active = [
            p
            for p in candidates
            if not (p.parent / "meta.yaml").is_file()
            or "delisted: true" not in (p.parent / "meta.yaml").read_text(encoding="utf-8")
        ]
        if active:
            return active[-1]
        return candidates[-1]
    suite = Path("/app/official-suite")
    manifest = json.loads((suite / "manifest.json").read_text(encoding="utf-8"))
    return suite / next(item["file"] for item in manifest["artifacts"] if item["id"] == type_id)


def read_official_device_bundle(type_id: str) -> tuple[str, dict[str, bytes]]:
    """Read raw YAML text and bundled data CSVs from `.device.yaml` or baked `.device.zip`."""
    path = official_device_path(type_id)
    if path.suffix == ".zip":
        pkg, diags = parse_device_zip(path.read_bytes(), source_name=path.name)
        assert not diags and pkg is not None
        return pkg.yaml_bytes.decode("utf-8"), dict(pkg.bundled_data)
    bundled: dict[str, bytes] = {}
    data_dir = path.parent / "data"
    if data_dir.is_dir():
        for fp in sorted(data_dir.iterdir()):
            if fp.is_file():
                bundled[f"data/{fp.name}"] = fp.read_bytes()
    return path.read_text(encoding="utf-8"), bundled


def read_official_device_yaml(type_id: str) -> str:
    """Read raw UTF-8 YAML text from either `.device.yaml` or `.device.zip`."""
    yaml_text, _ = read_official_device_bundle(type_id)
    return yaml_text


@cache
def get_device(type_id: str) -> DeviceModelDocument:
    path = official_device_path(type_id)
    if path.suffix == ".zip":
        pkg, diags = parse_device_zip(path.read_bytes(), source_name=path.name)
        assert not diags and pkg is not None
        return pkg.document
    return load_device_file(path)


def list_devices() -> list[DeviceModelDocument]:
    return [get_device(type_id) for type_id in OFFICIAL_DEVICE_IDS]


def device_documents() -> dict[str, DeviceModelDocument]:
    return {type_id: get_device(type_id) for type_id in OFFICIAL_DEVICE_IDS}


def seed_official_devices(db, user_id: int) -> None:
    """Give a test member the same initial catalog as a normal Docker installation."""
    for type_id in OFFICIAL_DEVICE_IDS:
        record = ecosystem.get_artifact_by_identity(db, "device_model", type_id, "1")
        if record is None:
            document = get_device(type_id)
            assert document.device is not None
            obj = put_object(
                db, canonical_bytes(document), "application/json", "ecosystem_device_model"
            )
            summary = build_device_summary(document)
            record = ecosystem.create_artifact(
                db,
                kind="device_model",
                stable_id=type_id,
                version="1",
                source_origin="offline_import",
                approval_status="approved",
                install_status="ready",
                uploaded_by=user_id,
                object_id=obj.oid,
                metadata_json={
                    "names": dict(document.device.names),
                    "category": document.device.category,
                    "tier": document.device.tier,
                    "tags": list(document.device.tags),
                    "asset_origin": document.asset_origin,
                    "has_economics": bool(document.economics),
                    "device_summary": summary,
                    "seed_datasets": list(summary.get("seed_datasets") or []),
                    "revision": 1,
                },
            )
            attach(
                db, obj.id, "local_artifact", record.id,
                ref_entity_type="local_artifacts", purpose="生态设备模型规范文档",
            )
        ecosystem.upsert_member_install(db, user_id=user_id, artifact=record, enabled=True)


def _with_devices(function, value, documents, kwargs: dict[str, Any]):
    return function(value, device_documents={**device_documents(), **(documents or {})}, **kwargs)


def validate_assembly_text(text, *, device_documents=None, **kwargs):
    return _with_devices(assembly_domain.validate_assembly_text, text, device_documents, kwargs)


def validate_assembly_doc(doc, *, device_documents=None, **kwargs):
    return _with_devices(assembly_domain.validate_assembly_doc, doc, device_documents, kwargs)


def validate_project_export(content, *, device_documents=None, **kwargs):
    return _with_devices(assembly_domain.validate_project_export, content, device_documents, kwargs)


def build_assembly_doc_from_content(content, *, device_documents=None, **kwargs):
    return _with_devices(assembly_domain.build_assembly_doc_from_content, content, device_documents, kwargs)


def make_inline_device(
    type_id: str,
    *,
    name: str | None = None,
    asset_origin: str = "existing",
    property_values: dict[str, Any] | None = None,
    predefined_interfaces: dict[str, Any] | None = None,
    economics: dict[str, Any] | None = None,
    revision: int = 3,
) -> dict[str, Any]:
    """Build a 1.9.0 self-contained assembly node from an official prototype."""
    doc = get_device(type_id)
    node = to_assembly_node_dict(
        doc,
        revision=revision,
        asset_origin=asset_origin,
        predefined_interfaces=predefined_interfaces,
        economics=economics,
    )
    if name is not None:
        node["name"] = name
    for pid, val in (property_values or {}).items():
        if pid in node["properties"] and isinstance(node["properties"][pid], dict):
            node["properties"][pid]["value"] = val
        else:
            node["properties"][pid] = {"value": val, "unit": "1"}
    return node


def make_draft_device(
    name: str,
    type_id: str,
    *,
    asset_origin: str = "existing",
    params: dict[str, Any] | None = None,
    economics: dict[str, Any] | None = None,
    position: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build a 1.9.0 self-contained `model.upsert_device` payload from legacy-shaped test kwargs."""
    doc = get_device(type_id)
    predef: dict[str, Any] = {}
    prop_vals: dict[str, Any] = {}
    for k, v in (params or {}).items():
        iface = doc.interfaces.get(k)
        if iface is not None and iface.type == "predefined":
            if isinstance(v, dict):
                predef[k] = dict(v)
            else:
                predef[k] = {"mode": "constant", "value": v}
        else:
            prop_vals[k] = v
    node = make_inline_device(
        type_id,
        name=name,
        asset_origin=asset_origin,
        property_values=prop_vals,
        predefined_interfaces=predef,
        economics=economics,
    )
    if isinstance(node.get("economics"), dict):
        node["economics"].pop("quote_region", None)
        node["economics"].pop("price_basis", None)
    if position is not None:
        node["position"] = position
    return node


def CheckContext(*args, **kwargs):
    kwargs.setdefault("registry", device_documents())
    return AssemblyCheckContext(*args, **kwargs)
