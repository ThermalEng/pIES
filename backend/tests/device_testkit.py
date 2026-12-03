"""Official device fixtures from the Market sources or the baked offline suite."""

from __future__ import annotations

import json
from functools import cache
from pathlib import Path
from typing import Any

from iesplan import assembly as assembly_domain
from iesplan import ecosystem
from iesplan.assembly.context import CheckContext as AssemblyCheckContext
from iesplan.devices import DeviceModelDocument, canonical_bytes, load_device_file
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
        path, = (market / type_id).glob(f"r*/{type_id}.device.yaml")
        return path
    suite = Path("/app/official-suite")
    manifest = json.loads((suite / "manifest.json").read_text(encoding="utf-8"))
    return suite / next(item["file"] for item in manifest["artifacts"] if item["id"] == type_id)


@cache
def get_device(type_id: str) -> DeviceModelDocument:
    return load_device_file(official_device_path(type_id))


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
            obj = put_object(db, canonical_bytes(document), "application/json", "ecosystem_device_model")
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
                metadata_json={"names": dict(document.device.names), "revision": 1},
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


def CheckContext(*args, **kwargs):
    kwargs.setdefault("registry", device_documents())
    return AssemblyCheckContext(*args, **kwargs)
