"""本地生态设备原型入库、五步校验、`.device.zip` 原型包导入/导出与示例序列读取用例。"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import PurePosixPath
from typing import Any

from contracts import public_format
from sqlalchemy.orm import Session

from iesplan import __version__
from iesplan import audit as audit_domain
from iesplan import ecosystem as ecosystem_domain
from iesplan.application.ecosystem.common import (
    ALLOWED_MEDIA_TYPES,
    MAX_DOC_BYTES,
    default_media_caption,
    initial_approval_status,
    is_admin_user,
    serialize_artifact,
    store_artifact_media_objects,
    validate_artifact_stable_id,
)
from iesplan.application.ecosystem.compat import check_pies_compatibility
from iesplan.core.yamlmini import YamlParseError
from iesplan.core.yamlmini import dump as yaml_dump
from iesplan.core.yamlmini import load as yaml_load
from iesplan.devices import (
    DeviceModelDocument,
    build_device_summary,
    canonical_receipt,
    from_dict,
    pack_device_zip,
    parse_device_model_v2,
    parse_device_zip,
    thaw_json,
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

MAX_DEVICE_YAML_BYTES = 2 * 1024 * 1024
MAX_DEVICE_PACKAGE_BYTES = public_format.MAX_DEVICE_ZIP_COMPRESSED_BYTES
_DOC_KEYS = frozenset({"readme_en", "readme_zh", "changelog_en", "changelog_zh"})
_DOC_FILENAME_TO_KEY = {
    "README.md": "readme_en",
    "README.zh-CN.md": "readme_zh",
    "CHANGELOG.md": "changelog_en",
    "CHANGELOG.zh-CN.md": "changelog_zh",
}
_DOC_KEY_TO_FILENAME = {v: k for k, v in _DOC_FILENAME_TO_KEY.items()}


def _is_zip_bytes(raw_bytes: bytes) -> bool:
    return raw_bytes.startswith((b"PK\x03\x04", b"PK\x05\x06"))


def _infer_media_type(rel_path: str) -> str:
    ext = PurePosixPath(rel_path).suffix.lower()
    return ALLOWED_MEDIA_TYPES.get(ext, "application/octet-stream")


def _normalize_docs_mapping(docs: Mapping[str, str] | None) -> dict[str, str]:
    if not docs:
        return {}
    clean: dict[str, str] = {}
    for k, v in docs.items():
        if k not in _DOC_KEYS:
            raise EcosystemValidationError(f"不支持的文档键: {k!r}", params={"doc_key": k})
        if not isinstance(v, str):
            raise EcosystemValidationError(f"文档 {k} 必须为 UTF-8 字符串", params={"doc_key": k})
        raw = v.encode("utf-8")
        if len(raw) > MAX_DOC_BYTES:
            raise EcosystemValidationError(f"文档 {k} 超过大小上限", params={"doc_key": k})
        if v.strip():
            clean[k] = v
    return clean


def _parse_and_validate_payload(
    raw_input: str | bytes,
    *,
    force_zip: bool = False,
) -> tuple[
    DeviceModelDocument,
    dict[str, Any],
    bytes,
    Mapping[str, bytes],
    dict[str, str],
    list[tuple[str, bytes, str, dict[str, str] | None]],
    Mapping[str, Any] | None,
]:
    raw_bytes = raw_input.encode("utf-8") if isinstance(raw_input, str) else bytes(raw_input)
    if not raw_bytes.strip():
        raise EcosystemValidationError("设备原型载荷不能为空", params={"field": "payload"})

    if force_zip or _is_zip_bytes(raw_bytes):
        if len(raw_bytes) > MAX_DEVICE_PACKAGE_BYTES:
            raise EcosystemValidationError(
                "设备原型包超过上传大小上限",
                params={"max_bytes": MAX_DEVICE_PACKAGE_BYTES},
            )
        pkg, diags = parse_device_zip(raw_bytes, source_name="<device.zip>", require_meta=False)
        if diags or pkg is None:
            details = "; ".join(
                str(d.params.get("detail") or d.code) for d in diags[:5]
            )
            raise EcosystemValidationError(
                f"设备原型包校验失败: {details}",
                params={"diagnostics": [d.to_dict() for d in diags]},
            )
        doc = pkg.document
        assert doc.device is not None
        validate_artifact_stable_id(doc.device.id, expected_kind="device_model")
        summary = build_device_summary(doc, bundled_data=pkg.bundled_data)
        zip_docs = {
            _DOC_FILENAME_TO_KEY[fname]: text
            for fname, text in pkg.docs.items()
            if fname in _DOC_FILENAME_TO_KEY and text.strip()
        }
        zip_media = [
            (path, content, _infer_media_type(path), default_media_caption(path))
            for path, content in sorted(pkg.media.items())
        ]
        return doc, summary, raw_bytes, pkg.bundled_data, zip_docs, zip_media, pkg.meta_raw

    if len(raw_bytes) > MAX_DEVICE_YAML_BYTES:
        raise EcosystemValidationError(
            "设备原型 YAML 超过大小上限",
            params={"max_bytes": MAX_DEVICE_YAML_BYTES},
        )
    try:
        yaml_text = raw_bytes.decode("utf-8")
        raw_mapping = yaml_load(yaml_text)
    except (UnicodeDecodeError, YamlParseError) as exc:
        raise EcosystemValidationError(f"设备原型 YAML 解析失败: {exc}") from exc
    if not isinstance(raw_mapping, Mapping):
        raise EcosystemValidationError("设备原型 YAML 顶层必须为 mapping")

    parsed = parse_device_model_v2(raw_mapping)
    if not parsed.ok or parsed.document is None:
        details = "; ".join(
            str(d.params.get("detail") or d.code) for d in parsed.diagnostics[:5]
        )
        raise EcosystemValidationError(
            f"设备原型校验失败: {details}",
            params={"diagnostics": [d.to_dict() for d in parsed.diagnostics]},
        )
    doc = parsed.document
    assert doc.device is not None
    validate_artifact_stable_id(doc.device.id, expected_kind="device_model")
    summary = build_device_summary(doc)
    return doc, summary, raw_bytes, {}, {}, [], None


def validate_device_model_case(
    *,
    yaml_text: str | bytes | None = None,
    zip_bytes: bytes | None = None,
) -> dict[str, Any]:
    """纯静态校验设备原型 YAML 或 `.device.zip` 原型包（不写库、不改变实例目录）。"""
    payload: str | bytes = zip_bytes if zip_bytes is not None else (yaml_text or b"")
    try:
        doc, summary, _, _, _, _, _ = _parse_and_validate_payload(
            payload, force_zip=zip_bytes is not None
        )
    except EcosystemValidationError as exc:
        raw_diags = exc.params.get("diagnostics") if isinstance(exc.params, dict) else None
        diagnostics = (
            list(raw_diags)
            if isinstance(raw_diags, list) and raw_diags
            else [
                {
                    "code": exc.code,
                    "message": str(exc),
                    "params": dict(exc.params) if isinstance(exc.params, dict) else {},
                }
            ]
        )
        return {
            "valid": False,
            "diagnostics": diagnostics,
            "summary": None,
        }
    receipt = canonical_receipt(doc)
    return {
        "valid": True,
        "diagnostics": [],
        "summary": {
            "stable_id": receipt["device_id"],
            "schema": receipt["schema"],
            "schema_version": receipt["schema_version"],
            "category": receipt["category"],
            "tier": receipt["tier"],
            "asset_origin": receipt["asset_origin"],
            "has_economics": receipt["has_economics"],
        },
        "schema": receipt["schema"],
        "schema_version": receipt["schema_version"],
        "device_id": receipt["device_id"],
        "category": receipt["category"],
        "tier": receipt["tier"],
        "asset_origin": receipt["asset_origin"],
        "has_economics": receipt["has_economics"],
        "receipt": receipt,
        "device_summary": summary,
        "seed_datasets": list(summary.get("seed_datasets") or []),
    }


def _store_bundled_seed_data(
    db: Session,
    *,
    artifact_id: int,
    user_id: int,
    bundled_data: Mapping[str, bytes],
    seed_summaries: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    by_path = {str(item["path"]): dict(item) for item in seed_summaries if item.get("path")}
    records: list[dict[str, Any]] = []
    for rel_path, csv_bytes in sorted(bundled_data.items()):
        obj = put_object(
            db,
            csv_bytes,
            "text/csv",
            source_category="ecosystem_device_seed_data",
        )
        attach(
            db,
            obj.id,
            "local_artifact",
            artifact_id,
            ref_entity_type="local_artifacts",
            purpose=f"设备原型示例序列:{rel_path}",
        )
        meta_entry = by_path.get(rel_path, {"path": rel_path})
        meta_entry["object_id"] = obj.oid
        meta_entry["size_bytes"] = len(csv_bytes)
        records.append(meta_entry)
    return records


def _detach_artifact_seed_and_media(db: Session, artifact_id: int) -> None:
    for ref in find_refs_by_owner(db, "local_artifact", artifact_id, "local_artifacts"):
        purpose = str(ref.get("purpose") or "")
        if purpose == "生态制品配图" or purpose.startswith("设备原型示例序列:"):
            detach(
                db,
                ref["object_id"],
                "local_artifact",
                artifact_id,
                ref_entity_type="local_artifacts",
            )


def import_device_model_case(
    db: Session,
    user: UserRecord,
    *,
    yaml_text: str | bytes = b"",
    zip_bytes: bytes | None = None,
    revision: int | None = None,
    source_origin: str = "local_upload",
    expected_device_id: str | None = None,
    docs: Mapping[str, str] | None = None,
    media_files: Sequence[tuple[str, bytes, str, dict[str, str] | None]] | None = None,
    allow_refresh_same_revision: bool = False,
) -> dict[str, Any]:
    """导入/上传设备原型（支持 `.device.yaml` 与 `.device.zip`；同 stable_id 维护唯一生效 revision）。"""
    if source_origin not in SOURCE_ORIGINS:
        raise EcosystemValidationError(f"不支持的来源: {source_origin!r}")

    payload: str | bytes = zip_bytes if zip_bytes is not None else yaml_text
    doc, summary, _raw_bytes, bundled_data, zip_docs, zip_media, meta_raw = _parse_and_validate_payload(
        payload, force_zip=zip_bytes is not None
    )
    assert doc.device is not None

    if meta_raw is not None and isinstance(meta_raw.get("revision"), int):
        meta_rev = int(meta_raw["revision"])
        if revision is not None and int(revision) != meta_rev:
            raise EcosystemValidationError(
                f"传入修订 r{int(revision)} 与设备包 meta.yaml 声明修订 r{meta_rev} 不一致",
                code="ECO-MARKET-IDENTITY-MISMATCH",
                params={"expected_revision": meta_rev, "actual_revision": int(revision)},
            )
        rev_num = meta_rev
    elif revision is not None:
        rev_num = int(revision)
    else:
        rev_num = 1
    if isinstance(rev_num, bool) or rev_num < 1:
        raise EcosystemValidationError("设备原型 revision 须为正整数", params={"revision": rev_num})

    stable_id = doc.device.id
    if expected_device_id is not None and stable_id != expected_device_id:
        raise EcosystemValidationError(
            f"设备原型 ID {stable_id!r} 与目标 {expected_device_id!r} 不一致",
            code="ECO-MARKET-IDENTITY-MISMATCH",
            params={"expected_id": expected_device_id, "actual_id": stable_id, "kind": "device_model"},
        )

    merged_docs = {**zip_docs, **_normalize_docs_mapping(docs)}
    merged_media = list(media_files) if media_files is not None else zip_media

    canon_bytes = json.dumps(thaw_json(to_dict(doc)), ensure_ascii=False, sort_keys=True).encode("utf-8")

    settings_rec = ecosystem_domain.get_settings(db)
    admin = is_admin_user(db, user.id)
    approval_status = initial_approval_status(settings_rec, source_origin=source_origin, is_admin=admin)
    install_status = "ready" if approval_status == "approved" else "pending"
    ver_str = str(rev_num)

    approved_at = datetime.now(UTC) if approval_status == "approved" else None
    upgraded_from: str | None = None

    metadata: dict[str, Any] = {
        "schema": doc.schema_version and "ies.device-model",
        "schema_version": doc.schema_version,
        "revision": rev_num,
        "category": doc.device.category,
        "tier": doc.device.tier,
        "tags": list(doc.device.tags),
        "asset_origin": doc.asset_origin,
        "has_economics": bool(doc.economics) or bool(doc.regional_economics),
        "device": canonical_receipt(doc),
        "names": dict(doc.device.names),
        "device_summary": summary,
        "seed_datasets": list(summary.get("seed_datasets") or []),
    }
    if merged_docs:
        metadata["docs"] = merged_docs
    if isinstance(meta_raw, Mapping):
        if isinstance(meta_raw.get("description"), str) and meta_raw["description"].strip():
            metadata["description"] = meta_raw["description"].strip()
        if isinstance(meta_raw.get("license"), str) and meta_raw["license"].strip():
            metadata["license"] = meta_raw["license"].strip()
        if isinstance(meta_raw.get("publisher"), str) and meta_raw["publisher"].strip():
            metadata["publisher"] = meta_raw["publisher"].strip()
        raw_compat = meta_raw.get("compatibility")
        if isinstance(raw_compat, Mapping) and raw_compat:
            unknown_compat_keys = sorted(str(k) for k in raw_compat if k != "pies")
            if unknown_compat_keys:
                raise EcosystemValidationError(
                    f"设备原型 {stable_id!r} compatibility 包含不支持的字段: "
                    f"{unknown_compat_keys!r}（仅允许 pies）",
                    params={"stable_id": stable_id, "keys": unknown_compat_keys},
                )
            pies_spec = raw_compat.get("pies")
            if isinstance(pies_spec, str) and pies_spec.strip():
                check_pies_compatibility(
                    __version__,
                    pies_spec,
                    target_name="pies",
                    artifact_label=f"设备原型 {stable_id!r}",
                )
                metadata["compatibility"] = {"pies": pies_spec}

    try:
        existing = ecosystem_domain.get_artifact_by_stable_id(db, "device_model", stable_id)
        if existing is not None:
            can_refresh_same = (
                allow_refresh_same_revision
                and source_origin == "offline_import"
                and existing.source_origin == "offline_import"
                and existing.install_status != "disabled"
            )
            if existing.version == ver_str and not can_refresh_same:
                raise EcosystemConflictError(
                    f"设备原型 {stable_id} 修订 r{rev_num} 已存在，请递增修订号或卸载后重试",
                    params={"stable_id": stable_id, "revision": rev_num},
                )
            if existing.version.isdigit() and rev_num < int(existing.version):
                raise EcosystemConflictError(
                    f"设备原型 {stable_id} 当前生效修订为 r{existing.version}，不能回退到 r{rev_num}",
                    params={
                        "stable_id": stable_id,
                        "current_revision": int(existing.version),
                        "requested_revision": rev_num,
                    },
                )
            same_revision_refresh = existing.version == ver_str and can_refresh_same
            upgraded_from = existing.version
            obj = put_object(
                db,
                canon_bytes,
                "application/json",
                source_category="ecosystem_device_model",
            )
            _detach_artifact_seed_and_media(db, existing.id)
            if bundled_data:
                metadata["bundled_data"] = _store_bundled_seed_data(
                    db,
                    artifact_id=existing.id,
                    user_id=user.id,
                    bundled_data=bundled_data,
                    seed_summaries=summary.get("seed_datasets") or [],
                )
            if merged_media:
                metadata["media"] = store_artifact_media_objects(db, existing.id, merged_media)
            record = ecosystem_domain.update_artifact(
                db,
                existing.id,
                version=ver_str,
                source_origin=source_origin,
                approval_status=approval_status,
                install_status=install_status,
                uploaded_by=user.id,
                approved_by=user.id if approval_status == "approved" else None,
                approved_at=approved_at,
                object_id=obj.oid,
                metadata_json=metadata,
            )
            attach(
                db,
                obj.id,
                "local_artifact",
                record.id,
                ref_entity_type="local_artifacts",
                purpose="设备原型规范文档",
            )
            audit_domain.append_entry(
                db,
                actor_id=user.id,
                entity_type="ecosystem_device_model",
                entity_id=record.id,
                action=(
                    "ecosystem.device_model_refreshed"
                    if same_revision_refresh
                    else "ecosystem.device_model_upgraded"
                ),
                extra={"stable_id": stable_id, "revision": rev_num, "source_origin": source_origin},
            )
        else:
            obj = put_object(
                db,
                canon_bytes,
                "application/json",
                source_category="ecosystem_device_model",
            )
            record = ecosystem_domain.create_artifact(
                db,
                kind="device_model",
                stable_id=stable_id,
                version=ver_str,
                source_origin=source_origin,
                approval_status=approval_status,
                install_status=install_status,
                uploaded_by=user.id,
                approved_by=user.id if approval_status == "approved" else None,
                approved_at=approved_at,
                object_id=obj.oid,
                metadata_json=metadata,
            )
            attach(
                db,
                obj.id,
                "local_artifact",
                record.id,
                ref_entity_type="local_artifacts",
                purpose="设备原型规范文档",
            )
            if bundled_data or merged_media:
                updated_meta = dict(record.metadata_json)
                if bundled_data:
                    updated_meta["bundled_data"] = _store_bundled_seed_data(
                        db,
                        artifact_id=record.id,
                        user_id=user.id,
                        bundled_data=bundled_data,
                        seed_summaries=summary.get("seed_datasets") or [],
                    )
                if merged_media:
                    updated_meta["media"] = store_artifact_media_objects(
                        db, record.id, merged_media
                    )
                record = ecosystem_domain.update_artifact(
                    db, record.id, metadata_json=updated_meta
                )
            audit_domain.append_entry(
                db,
                actor_id=user.id,
                entity_type="ecosystem_device_model",
                entity_id=record.id,
                action="ecosystem.device_model_imported",
                extra={"stable_id": stable_id, "revision": rev_num, "source_origin": source_origin},
            )

        install = None
        if record.approval_status == "approved" and record.install_status == "ready":
            install = ecosystem_domain.upsert_member_install(
                db, user_id=user.id, artifact=record, enabled=True
            )
        db.commit()
    except Exception:
        db.rollback()
        raise

    out = serialize_artifact(record, install=install)
    out["idempotent"] = False
    if upgraded_from is not None:
        out["upgraded_from"] = upgraded_from
    return out


def export_device_model_case(
    db: Session,
    user: UserRecord,
    *,
    artifact_id: int | None = None,
    stable_id: str | None = None,
    version: str | None = None,
    export_format: str = "yaml",
) -> dict[str, Any]:
    """导出已登记设备原型为 `.device.yaml` 文本或 `.device.zip` 原型包。"""
    del user
    if artifact_id is not None:
        record = ecosystem_domain.get_artifact(db, artifact_id)
        if record is not None and record.kind != "device_model":
            record = None
    elif stable_id is not None and version is not None:
        record = ecosystem_domain.get_artifact_by_identity(db, "device_model", stable_id, str(version))
    elif stable_id is not None:
        record = ecosystem_domain.get_artifact_by_stable_id(db, "device_model", stable_id)
    else:
        raise EcosystemValidationError("export_device_model_case 需要 artifact_id 或 stable_id")

    if record is None:
        raise EcosystemArtifactNotFoundError(
            "设备原型不存在",
            params={"artifact_id": artifact_id, "stable_id": stable_id},
        )

    canon = json.loads(get_object(db, record.object_id).decode("utf-8"))
    doc = from_dict(canon)
    rev_num = int(record.version) if record.version.isdigit() else 1

    meta = record.metadata_json or {}
    has_path_refs = any(
        isinstance(b, Mapping) and isinstance(b.get("path"), str)
        for b in doc.predefined_interfaces.values()
    ) or any(
        isinstance(t, Mapping)
        and isinstance(t.get("pricing"), Mapping)
        and isinstance(t["pricing"].get("path"), str)
        for block in (doc.economics, *(doc.regional_economics or {}).values())
        if isinstance(block, Mapping)
        for t in (block.get("energy_tariffs") or {}).values()
    )
    if export_format == "yaml":
        if (meta.get("bundled_data") or has_path_refs):
            raise EcosystemValidationError(
                "该设备原型包含包内示例数据或路径引用，请使用 format='zip' 导出 .device.zip 原型包",
                params={"artifact_id": record.id, "stable_id": record.stable_id, "suggested_format": "zip"},
            )
        return {
            "artifact_id": record.id,
            "stable_id": record.stable_id,
            "revision": rev_num,
            "format": "yaml",
            "yaml_text": yaml_dump(thaw_json(to_dict(doc))),
        }

    if export_format != "zip":
        raise EcosystemValidationError(f"不支持的导出格式: {export_format!r}")

    bundled_data: dict[str, bytes] = {}
    for entry in meta.get("bundled_data") or []:
        if isinstance(entry, Mapping) and isinstance(entry.get("path"), str) and entry.get("object_id"):
            bundled_data[entry["path"]] = get_object(db, str(entry["object_id"]))

    readme_files: dict[str, str] = {}
    raw_docs = meta.get("docs")
    if isinstance(raw_docs, Mapping):
        for key, fname in _DOC_KEY_TO_FILENAME.items():
            txt = raw_docs.get(key)
            if isinstance(txt, str) and txt.strip():
                readme_files[fname] = txt

    media_files: dict[str, bytes] = {}
    raw_media = meta.get("media")
    if isinstance(raw_media, list):
        for m in raw_media:
            if isinstance(m, Mapping) and isinstance(m.get("path"), str) and m.get("object_id"):
                media_files[m["path"]] = get_object(db, str(m["object_id"]))

    meta_yaml: dict[str, Any] = {
        "schema": "ies.market-artifact-meta",
        "schema_version": "1.0.0",
        "kind": "device_model",
        "id": record.stable_id,
        "revision": rev_num,
    }
    names_out: dict[str, str] = {}
    if isinstance(doc.device.names.get("zh-CN"), str) and doc.device.names["zh-CN"].strip():
        names_out["zh_cn"] = doc.device.names["zh-CN"].strip()
    if isinstance(doc.device.names.get("en-US"), str) and doc.device.names["en-US"].strip():
        names_out["en_us"] = doc.device.names["en-US"].strip()
    if names_out:
        meta_yaml["name"] = names_out
    if isinstance(meta.get("description"), str) and meta["description"].strip():
        meta_yaml["description"] = meta["description"].strip()
    if isinstance(meta.get("license"), str) and meta["license"].strip():
        meta_yaml["license"] = meta["license"].strip()
    raw_compat = meta.get("compatibility")
    if isinstance(raw_compat, Mapping) and raw_compat:
        compat_out = {
            str(k): str(v)
            for k, v in raw_compat.items()
            if isinstance(k, str) and isinstance(v, str) and v.strip()
        }
        if compat_out:
            meta_yaml["compatibility"] = compat_out
    if (
        not record.stable_id.startswith("user.")
        and isinstance(meta.get("publisher"), str)
        and meta["publisher"].strip()
    ):
        meta_yaml["publisher"] = meta["publisher"].strip()

    zip_bytes = pack_device_zip(
        doc,
        meta_yaml=meta_yaml,
        bundled_data=bundled_data or None,
        readme_files=readme_files or None,
        media_files=media_files or None,
    )
    return {
        "artifact_id": record.id,
        "stable_id": record.stable_id,
        "revision": rev_num,
        "format": "zip",
        "filename": f"{record.stable_id}-r{rev_num}.device.zip",
        "zip_bytes": zip_bytes,
    }


def get_enabled_device_prototype(
    db: Session,
    user_id: int,
    *,
    artifact_id: int | None = None,
    prototype_id: str | None = None,
) -> tuple[ecosystem_domain.LocalArtifactRecord, DeviceModelDocument]:
    """解析当前成员已安装启用的设备原型与其规范化文档（仅用于 Copy-on-Drop / 另存检验）。"""
    record: ecosystem_domain.LocalArtifactRecord | None = None
    if artifact_id is not None:
        record = ecosystem_domain.get_artifact(db, int(artifact_id))
        if record is not None and record.kind != "device_model":
            record = None
    elif isinstance(prototype_id, str) and prototype_id.strip():
        record = ecosystem_domain.get_artifact_by_stable_id(
            db, "device_model", prototype_id.strip()
        )
    if record is None or record.approval_status != "approved" or record.install_status != "ready":
        raise EcosystemArtifactNotFoundError(
            "请求的设备原型不存在或未审批就绪",
            params={"artifact_id": artifact_id, "prototype_id": prototype_id},
        )
    install = ecosystem_domain.get_member_install(db, user_id, record.id)
    if install is None or not install.enabled:
        raise EcosystemArtifactNotFoundError(
            "当前成员尚未安装或启用该设备原型",
            params={"artifact_id": record.id, "prototype_id": record.stable_id},
        )
    canon = json.loads(get_object(db, record.object_id).decode("utf-8"))
    return record, from_dict(canon)


def get_device_seed_data_case(
    db: Session,
    user: UserRecord,
    artifact_id: int,
    seed_path: str,
) -> tuple[bytes, str]:
    """安全读取设备原型包内已登记 `data/*.csv` 初始序列内容。"""
    del user
    record = ecosystem_domain.get_artifact(db, artifact_id)
    if record is None or record.kind != "device_model":
        raise EcosystemArtifactNotFoundError("设备原型不存在", params={"artifact_id": artifact_id})

    cleaned = seed_path.strip().lstrip("/")
    if not cleaned or "\\" in cleaned or ".." in PurePosixPath(cleaned).parts:
        raise EcosystemArtifactNotFoundError("设备初始序列不存在", params={"path": seed_path})
    expected_path = cleaned if cleaned.startswith("data/") else f"data/{cleaned}"

    for entry in (record.metadata_json or {}).get("bundled_data") or []:
        if isinstance(entry, Mapping) and entry.get("path") == expected_path:
            oid = entry.get("object_id")
            if isinstance(oid, str) and oid.strip():
                return get_object(db, oid), "text/csv; charset=utf-8"

    raise EcosystemArtifactNotFoundError("设备初始序列不存在", params={"path": seed_path})
