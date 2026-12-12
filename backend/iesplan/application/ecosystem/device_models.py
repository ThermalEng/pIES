"""本地生态设备模型导入与导出用例（ies.device-model@1.0.0）。"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Any

from sqlalchemy.orm import Session

from iesplan import audit as audit_domain
from iesplan import ecosystem as ecosystem_domain
from iesplan.application.ecosystem.common import (
    MAX_DOC_BYTES,
    initial_approval_status,
    is_admin_user,
    serialize_artifact,
    store_artifact_media_objects,
    validate_artifact_stable_id,
)
from iesplan.core.yamlmini import dump as _yaml_dump
from iesplan.devices import (
    SCHEMA_ID,
    SCHEMA_VERSION,
    canonical_bytes,
    from_dict,
    parse_candidate_text,
    parse_device_model_v2,
    to_dict,
)
from iesplan.ecosystem import (
    SOURCE_ORIGINS,
    EcosystemArtifactNotFoundError,
    EcosystemConflictError,
    EcosystemValidationError,
)
from iesplan.identity.contracts import UserRecord
from iesplan.storage import attach, detach, find_refs_by_owner, get_object, put_object

DEVICE_MODEL_MEDIA_TYPE = "application/json"
MAX_DEVICE_YAML_BYTES = 2 * 1024 * 1024


def _parse_and_validate_device_model(yaml_text: str | bytes) -> tuple[Any, dict[str, Any]]:
    """纯静态解析与校验 ies.device-model@1.0.0（零数据库与存储副作用）。"""
    raw_bytes = yaml_text.encode("utf-8") if isinstance(yaml_text, str) else bytes(yaml_text)
    if not raw_bytes:
        raise EcosystemValidationError("设备模型 YAML 不能为空")
    if len(raw_bytes) > MAX_DEVICE_YAML_BYTES:
        raise EcosystemValidationError(
            "设备模型 YAML 超出最大体积限制",
            params={"max_bytes": MAX_DEVICE_YAML_BYTES},
        )
    try:
        text_str = raw_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise EcosystemValidationError(f"设备模型 YAML 非合法 UTF-8 文本: {exc}") from exc

    raw_mapping, failure = parse_candidate_text(text_str)
    if failure is not None or raw_mapping is None:
        raise EcosystemValidationError(
            "设备模型 YAML 解析失败",
            params={"detail": getattr(failure, "detail", "YAML 解析失败")},
        )

    parsed = parse_device_model_v2(raw_mapping)
    if not parsed.ok or parsed.document is None:
        raise EcosystemValidationError(
            "设备模型不满足 ies.device-model@1.0.0 契约",
            params={"diagnostics": [d.to_dict() for d in parsed.diagnostics]},
        )

    doc = parsed.document
    validate_artifact_stable_id(doc.device.id, expected_kind="device_model")
    summary = {
        "schema": SCHEMA_ID,
        "schema_version": SCHEMA_VERSION,
        "stable_id": doc.device.id,
        "names": dict(doc.device.names),
        "properties": sorted(doc.properties.keys()),
        "interfaces": [
            {"name": name, "type": iface.type, "carrier": iface.carrier, "unit": iface.unit}
            for name, iface in doc.interfaces.items()
        ],
    }
    return doc, summary


def validate_device_model_case(*, yaml_text: str | bytes) -> dict[str, Any]:
    """无副作用静态校验 ies.device-model@1.0.0 YAML（不写入数据库、不改变实例生效目录）。"""
    try:
        _, summary = _parse_and_validate_device_model(yaml_text)
    except EcosystemValidationError as exc:
        raw_diags = exc.params.get("diagnostics") if isinstance(exc.params, dict) else None
        if isinstance(raw_diags, list) and raw_diags:
            diagnostics = raw_diags
        else:
            diagnostics = [
                {
                    "code": exc.code,
                    "message": str(exc),
                    "params": dict(exc.params) if isinstance(exc.params, dict) else {},
                }
            ]
        return {"valid": False, "diagnostics": diagnostics, "summary": None}
    return {"valid": True, "diagnostics": [], "summary": summary}


def _sanitize_docs_mapping(docs: Mapping[str, str] | None) -> dict[str, str]:
    if not docs:
        return {}
    clean: dict[str, str] = {}
    for key in ("readme_en", "readme_zh", "changelog_en", "changelog_zh"):
        val = docs.get(key)
        if isinstance(val, str) and val.strip():
            encoded = val.encode("utf-8")
            if len(encoded) > MAX_DOC_BYTES:
                raise EcosystemValidationError(f"文档 {key!r} 超出 {MAX_DOC_BYTES} 字节限制")
            clean[key] = val
    return clean


def import_device_model_case(
    db: Session,
    user: UserRecord,
    *,
    yaml_text: str | bytes,
    revision: int = 1,
    source_origin: str = "local_upload",
    expected_device_id: str | None = None,
    docs: Mapping[str, str] | None = None,
    media_files: Sequence[tuple[str, bytes, str, Mapping[str, str] | None]] | None = None,
) -> dict[str, Any]:
    """导入/上传 ies.device-model@1.0.0：严格保留 ID 与 revision，同版本 409 拒绝，异版本覆盖升级。"""
    if source_origin not in SOURCE_ORIGINS:
        raise EcosystemValidationError(
            f"source_origin 非法: {source_origin!r}", params={"source_origin": source_origin}
        )
    rev = int(revision)
    if rev < 1:
        raise EcosystemValidationError(
            f"设备模型 revision 须为正整数: {rev!r}", params={"revision": rev}
        )

    doc, _ = _parse_and_validate_device_model(yaml_text)
    stable_id = doc.device.id
    if expected_device_id is not None and stable_id != expected_device_id:
        raise EcosystemValidationError(
            f"下载的设备模型身份 {stable_id!r} 与所选市场条目 {expected_device_id!r} 不一致",
            code="ECO-MARKET-IDENTITY-MISMATCH",
            params={"expected_id": expected_device_id, "actual_id": stable_id, "kind": "device_model"},
        )
    canon_bytes = canonical_bytes(doc)
    version_str = str(rev)

    clean_docs = _sanitize_docs_mapping(docs)
    metadata: dict[str, Any] = {
        "schema": SCHEMA_ID,
        "schema_version": SCHEMA_VERSION,
        "revision": rev,
        "names": dict(doc.device.names),
        "interfaces": [
            {"name": name, "type": iface.type, "carrier": iface.carrier, "unit": iface.unit}
            for name, iface in doc.interfaces.items()
        ],
    }
    if clean_docs:
        metadata["docs"] = clean_docs

    settings_rec = ecosystem_domain.get_settings(db)
    admin_flag = is_admin_user(db, user.id)
    approval = (
        "approved"
        if source_origin == "online_market"
        else initial_approval_status(settings_rec, is_admin=admin_flag, source_origin=source_origin)
    )
    install_status = "ready" if approval == "approved" else "pending"

    try:
        existing = ecosystem_domain.get_artifact_by_stable_id(db, "device_model", stable_id)
        if existing is not None:
            if existing.version == version_str:
                raise EcosystemConflictError(
                    "同稳定标识与修订号的设备模型已存在，禁止静默覆盖",
                    params={"stable_id": stable_id, "revision": rev},
                )

            # 不同版本覆盖升级：原地替换为唯一当前生效版本
            prev_version = existing.version
            stored_obj = put_object(
                db,
                canon_bytes,
                DEVICE_MODEL_MEDIA_TYPE,
                "ecosystem_device_model",
            )
            for ref in find_refs_by_owner(db, "local_artifact", existing.id, "local_artifacts"):
                detach(
                    db,
                    ref["object_id"],
                    "local_artifact",
                    existing.id,
                    ref_entity_type="local_artifacts",
                )
            upgraded = ecosystem_domain.update_artifact(
                db,
                existing.id,
                version=version_str,
                source_origin=source_origin,
                uploaded_by=user.id,
                object_id=stored_obj.oid,
                approval_status=approval,
                install_status=install_status,
                approved_by=user.id if approval == "approved" else None,
                approved_at=datetime.now(UTC) if approval == "approved" else None,
                metadata_json=metadata,
                diagnostics=None,
            )
            assert upgraded is not None
            attach(
                db,
                stored_obj.id,
                "local_artifact",
                upgraded.id,
                ref_entity_type="local_artifacts",
                purpose="生态设备模型规范文档",
            )
            if media_files:
                media_meta = store_artifact_media_objects(db, upgraded.id, media_files)
                next_meta = dict(upgraded.metadata_json)
                next_meta["media"] = media_meta
                upgraded = ecosystem_domain.update_artifact(
                    db, upgraded.id, metadata_json=next_meta
                )
                assert upgraded is not None
            install = None
            if install_status == "ready":
                install = ecosystem_domain.upsert_member_install(
                    db, user_id=user.id, artifact=upgraded, enabled=True
                )
            audit_domain.audit(
                db,
                user.id,
                "ecosystem.device_model_upgraded",
                "local_artifact",
                upgraded.id,
                actor_type="admin" if admin_flag else "user",
                result={
                    "stable_id": stable_id,
                    "from_revision": prev_version,
                    "revision": rev,
                    "approval_status": approval,
                },
            )
            db.commit()
            payload = serialize_artifact(upgraded, install=install)
            payload["idempotent"] = False
            payload["duplicate"] = False
            payload["upgraded_from"] = prev_version
            return payload

        stored_obj = put_object(
            db,
            canon_bytes,
            DEVICE_MODEL_MEDIA_TYPE,
            "ecosystem_device_model",
        )
        artifact = ecosystem_domain.create_artifact(
            db,
            kind="device_model",
            stable_id=stable_id,
            version=version_str,
            source_origin=source_origin,
            approval_status=approval,
            install_status=install_status,
            uploaded_by=user.id,
            approved_by=user.id if approval == "approved" else None,
            approved_at=datetime.now(UTC) if approval == "approved" else None,
            object_id=stored_obj.oid,
            metadata_json=metadata,
        )
        attach(
            db,
            stored_obj.id,
            "local_artifact",
            artifact.id,
            ref_entity_type="local_artifacts",
            purpose="生态设备模型规范文档",
        )
        if media_files:
            media_meta = store_artifact_media_objects(db, artifact.id, media_files)
            next_meta = dict(artifact.metadata_json)
            next_meta["media"] = media_meta
            artifact = ecosystem_domain.update_artifact(
                db, artifact.id, metadata_json=next_meta
            )
            assert artifact is not None
        install = None
        if install_status == "ready":
            install = ecosystem_domain.upsert_member_install(
                db, user_id=user.id, artifact=artifact, enabled=True
            )
        audit_domain.audit(
            db,
            user.id,
            "ecosystem.device_model_imported",
            "local_artifact",
            artifact.id,
            actor_type="admin" if admin_flag else "user",
            result={"stable_id": stable_id, "revision": rev, "approval_status": approval},
        )
        db.commit()
    except Exception:
        db.rollback()
        raise
    payload = serialize_artifact(artifact, install=install)
    payload["idempotent"] = False
    payload["duplicate"] = False
    return payload


def export_device_model_case(
    db: Session,
    user: UserRecord,
    *,
    artifact_id: int | None = None,
    stable_id: str | None = None,
    revision: int | None = None,
) -> dict[str, Any]:
    """导出纯技术 .device.yaml 正文及发布 revision 元数据（YAML 正文不内嵌版本）。"""
    del user
    record = None
    if artifact_id is not None:
        record = ecosystem_domain.get_artifact(db, artifact_id)
        if record is not None and record.kind != "device_model":
            record = None
    elif stable_id is not None:
        ver_str = str(revision if revision is not None else 1)
        record = ecosystem_domain.get_artifact_by_identity(
            db, "device_model", stable_id, ver_str
        )
    if record is None:
        raise EcosystemArtifactNotFoundError(
            "本地生态设备模型不存在",
            params={"artifact_id": artifact_id, "stable_id": stable_id, "revision": revision},
        )
    try:
        canon = json.loads(get_object(db, record.object_id).decode("utf-8"))
        doc = from_dict(canon)
    except Exception as exc:
        raise EcosystemValidationError("已存储设备模型反序列化失败") from exc
    doc_dict = to_dict(doc)
    yaml_text = _yaml_dump(doc_dict)
    return {
        "artifact_id": record.id,
        "kind": "device_model",
        "stable_id": record.stable_id,
        "revision": int(record.version),
        "filename": f"{record.stable_id}-r{record.version}.device.yaml",
        "yaml_text": yaml_text,
        "metadata": dict(record.metadata_json),
    }
