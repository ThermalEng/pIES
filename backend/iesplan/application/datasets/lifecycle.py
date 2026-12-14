"""Dataset lifecycle use cases for validated step series and immutable versions."""

from __future__ import annotations

import csv
import io
import math
import secrets
from collections.abc import Mapping
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import PurePosixPath

import numpy as np
from sqlalchemy.orm import Session

from iesplan import dataset as dataset_domain
from iesplan import identity as identity_domain
from iesplan import project as project_domain
from iesplan.application.projects import ensure_access
from iesplan.core.diagnostics import (
    RES_NUM_INVALID,
    SEVERITY_ERROR,
    Diagnostic,
    make_diag,
)
from iesplan.core.errors import ConflictError, NotFoundError, http_error
from iesplan.core.timeaxis import RESOLUTIONS, TimeAxis, build_axis
from iesplan.dataset import (
    DEFAULT_SOURCE_CATEGORY,
    SAMPLE_LICENSE,
    TIMELINE_MAP,
    DataValidationError,
)
from iesplan.dataset.contracts import (
    DatasetConflictError,
    DatasetRecord,
    DatasetVersionRecord,
)
from iesplan.devices import (
    DeviceData2Meta,
    DeviceData2Result,
    build_data_quality_report_v2,
    canonical_table_bytes_v2,
    check_device_data_row_count,
    is_device_data_csv,
    parse_data_file_v2,
    read_schema_marker,
)
from iesplan.identity.contracts import UserRecord
from iesplan.storage import (
    ObjectHandle,
    RefInfo,
    add_ref,
    get_object,
    object_info,
)
from iesplan.storage import (
    put_object as _storage_put_object,
)

#: 数据对象媒体类型
DATA_MEDIA_TYPE: str = "text/csv; charset=utf-8"
#: 来源与转换说明最大长度（自由文本原样保存，不做启发式字符拦截）
MAX_CONVERSION_NOTE_LENGTH: int = 2000

# ---------------------------------------------------------------------------
# 对象存储(薄封装, 委托 storage 公开门面)
# ---------------------------------------------------------------------------


def put_object(
    db: Session,
    data: bytes,
    media_type: str,
    *,
    source_category: str = "dataset",
) -> dict:
    """写入新对象(委托 storage 门面; 每次写入新建对象, 按对象 id 寻址)。"""
    return _storage_put_object(db, data, media_type, source_category=source_category)


def get_object_bytes(db: Session, object_id: int) -> bytes:
    """按公开对象 ID 读取对象字节(不做内容复核, 委托 storage 门面)。"""
    return get_object(db, object_id)


def add_object_ref(
    db: Session,
    obj: object,
    ref_type: str,
    ref_entity_type: str,
    ref_entity_id: int,
    purpose: str | None = None,
) -> RefInfo | None:
    """建立对象引用(接受 ObjectHandle 或元数据 dict, 委托门面)。"""
    object_id = obj["id"] if isinstance(obj, dict) else obj.id
    return add_ref(
        db, object_id, ref_type, ref_entity_id, ref_entity_type=ref_entity_type, purpose=purpose
    )


# ---------------------------------------------------------------------------
# 数据集 / 版本用例
# ---------------------------------------------------------------------------


def default_user(db: Session) -> UserRecord:
    """返回系统操作者(admin); 不存在则创建(认证接入前的占位实现, 经 identity 域)。"""
    user = identity_domain.get_user_by_username(db, "admin")
    if user is None or user.status != "active":
        user = identity_domain.create_user(
            db,
            username="admin",
            display_name="系统管理员",
            is_system=True,
            public_namespace=identity_domain.allocate_public_namespace(db),
        )
    return user


def _create_dataset(
    db: Session,
    project_id: int,
    name: str,
    source_category: str | None = None,
    license: str | None = None,
    provenance: dict | None = None,
    *,
    user_id: int | None = None,
    description: str | None = None,
) -> DatasetRecord:
    """创建数据集元数据(经 dataset 域 repository，只 flush，不提交)。

    注: source_category/provenance 按数据模型归属版本, 此处接受参数
    仅为接口完整与默认值透传; 实际入库发生在版本上传。
    """
    if project_domain.get_project(db, project_id) is None:
        raise NotFoundError(params={"entity_type": "project", "entity_id": project_id})
    actor_id = user_id if user_id is not None else default_user(db).id
    try:
        return dataset_domain.create_dataset(
            db,
            name=name,
            created_by=actor_id,
            project_id=project_id,
            description=description,
            default_license=license,
            # 透传默认溯源(版本创建时若未显式给出则继承)
            source_category=source_category if provenance else None,
            default_provenance=dict(provenance) if provenance else None,
        )
    except DatasetConflictError as exc:
        raise ConflictError(
            message_key="ies.error.duplicate_name",
            params={"entity_type": "dataset", "name": name, "project_id": project_id},
        ) from exc


def create_dataset(
    db: Session,
    project_id: int,
    name: str,
    source_category: str | None = None,
    license: str | None = None,
    provenance: dict | None = None,
    *,
    user_id: int | None = None,
    description: str | None = None,
) -> DatasetRecord:
    """事务型创建数据集；application 层统一提交或回滚。"""
    try:
        dataset = _create_dataset(
            db,
            project_id,
            name,
            source_category=source_category,
            license=license,
            provenance=provenance,
            user_id=user_id,
            description=description,
        )
        db.commit()
        return dataset
    except Exception:
        db.rollback()
        raise


def _field_location(field: str, rows: list[int] | None = None) -> dict:
    """构造字段定位字典（与 dataset 域 tables 同构，版本写入路径本地复用）。"""
    loc = {"object_type": "time_series", "object_id": "", "field": field}
    if rows:
        loc["row"] = rows[:5]
    return loc


def _upload_source_category(dataset: DatasetRecord, meta: dict) -> str:
    """上传对象来源类别（版本行 provenance 与对象行同一口径）。"""
    return (
        meta.get("source_category")
        or getattr(dataset, "source_category", None)
        or DEFAULT_SOURCE_CATEGORY
    )


def validate_conversion_note(note: object) -> str | None:
    """校验可选来源与转换说明（仅校类型与最大长度，原样保存不做字符黑名单拦截）。"""
    if note is None:
        return None
    if not isinstance(note, str):
        raise http_error(400, "API-REQ-001", "ies.error.invalid_json", field="conversion_note")
    if len(note) > MAX_CONVERSION_NOTE_LENGTH:
        raise http_error(
            400,
            "API-REQ-001",
            "ies.error.invalid_length",
            field="conversion_note",
            max_length=MAX_CONVERSION_NOTE_LENGTH,
        )
    return note


def _normalize_upload_provenance(dataset: DatasetRecord, meta: dict) -> tuple[str, dict]:
    """合并并校验上传版本溯源元数据：显式入参优先，数据集默认溯源仅补齐缺省键。"""
    source_category = _upload_source_category(dataset, meta)
    explicit: dict = {}
    raw_prov = meta.get("provenance")
    if raw_prov is not None:
        if not isinstance(raw_prov, dict):
            raise http_error(400, "API-REQ-001", "ies.error.invalid_json", field="provenance")
        explicit.update(raw_prov)
    if "conversion_note" in meta and meta["conversion_note"] is not None:
        validate_conversion_note(meta["conversion_note"])
        if explicit.get("conversion_note") is None:
            explicit["conversion_note"] = meta["conversion_note"]
    if "conversion_note" in explicit:
        validate_conversion_note(explicit["conversion_note"])

    base_prov = getattr(dataset, "default_provenance", None)
    provenance = dict(base_prov) if isinstance(base_prov, dict) else {}
    provenance.update(explicit)
    if "conversion_note" in provenance:
        validate_conversion_note(provenance["conversion_note"])
    provenance.setdefault("source_category", source_category)
    return source_category, provenance


def _commit_version(
    db: Session,
    dataset: DatasetRecord,
    resolution: str,
    canonical_csv: bytes,
    row_count: int,
    fields: dict,
    units: dict,
    quality_report: dict,
    meta: dict,
    actor_id: int | None,
    *,
    data_object: ObjectHandle | None = None,
) -> DatasetVersionRecord:
    """Persist a validated step file and its dataset version in the caller's transaction."""
    source_category, provenance = _normalize_upload_provenance(dataset, meta)
    license = meta.get("license") or dataset.default_license
    created_reason = meta.get("created_reason") or "upload"

    # 数据本体先落盘为对象存储对象; 版本行只持有不可变版本号,
    # 历史定位使用 (dataset_id, version_no), 规范字节经 dataset_files 对象引用读取。
    # version_no 由 dataset 域分配(单调递增, 并发冲突抛 DatasetConflictError)。
    if data_object is None:
        obj_data = put_object(db, canonical_csv, DATA_MEDIA_TYPE, source_category=source_category)
    else:
        obj_data = data_object
    version = dataset_domain.create_version(
        db,
        dataset_id=dataset.id,
        timeline=TIMELINE_MAP[resolution],
        fixed_utc_offset_minutes=0,
        fields=fields,
        units=units,
        created_by=actor_id if actor_id is not None else default_user(db).id,
        resolution=resolution,
        quality_report=quality_report,
        provenance=provenance,
        license=license,
        created_reason=created_reason,
    )
    file_data = dataset_domain.add_file(
        db,
        dataset_version_id=version.id,
        object_id=obj_data.id,
        file_kind="data",
        format="csv",
        row_count=row_count,
        size_bytes=len(canonical_csv),
    )
    add_object_ref(
        db, {"id": obj_data.id}, "dataset_file", "dataset_files", file_data.id,
        purpose="数据集版本数据本体",
    )
    db.flush()
    return version


def _validate_device_data_upload(
    data: bytes, resolution: str,
) -> tuple[bytes, dict, dict, dict, list[Diagnostic], int]:
    """校验 ies.device-data 上传字节，返回(规范字节, fields, units, 质量报告, 非阻断诊断, 行数)。

    在 ``parse_data_file_v2`` 的格式校验之上，只补上传边界必需规则：
    文件分辨率与上传参数一致、step 自 0 连续、每格非空有限数值、
    每数据列有 ``unit.<列>`` 声明，以及文件自身的点数和重复周期完整性。
    具体设备接口、来源模式和项目基线的匹配由装配核对；
    ``fields`` 表单声明因文件自描述而忽略。
    任一阻断即抛 DataValidationError（400 信封）。
    """
    parsed, parse_diags = parse_data_file_v2(data)
    diags = list(parse_diags)
    if parsed is None or any(d.blocking for d in diags):
        raise DataValidationError(diags)
    meta = parsed.meta
    if meta.resolution != resolution:
        diags.append(make_diag(
            "DATA-META-004",
            severity=SEVERITY_ERROR,
            blocking=True,
            params={"field": "resolution", "value": meta.resolution, "allowed": (resolution,)},
            location=_field_location("resolution"),
        ))
        raise DataValidationError(diags)
    columns = [name for name in parsed.header if name != "step"]
    if not columns:
        diags.append(make_diag(
            "DATA-DIAL-001",
            severity=SEVERITY_ERROR,
            blocking=True,
            params={"detail": "至少需要一个数据列"},
            location=_field_location("header"),
        ))
        raise DataValidationError(diags)
    for name in columns:
        unit = meta.units.get(name, "")
        if not unit.strip():
            diags.append(make_diag(
                "DATA-COL-007",
                severity=SEVERITY_ERROR,
                blocking=True,
                params={"column": name},
                location=_field_location(name),
            ))
    steps: list[int] = []
    numeric_rows: list[dict] = []
    for index, row in enumerate(parsed.rows):
        lineno = index + 1
        try:
            step = int(row[0].strip())
        except (TypeError, ValueError):
            step = -1
        if step != len(steps):
            code = "DATA-STEP-001" if step < 0 else "DATA-STEP-002"
            params: dict = {"value": row[0].strip()} if step < 0 else {}
            diags.append(make_diag(
                code,
                severity=SEVERITY_ERROR,
                blocking=True,
                params=params,
                location=_field_location("step", [lineno]),
            ))
            continue
        steps.append(step)
        record: dict = {}
        for position, name in enumerate(columns, start=1):
            raw = row[position].strip() if position < len(row) else ""
            if not raw:
                diags.append(make_diag(
                    "DATA-VAL-002",
                    severity=SEVERITY_ERROR,
                    blocking=True,
                    params={"column": name},
                    location=_field_location(name, [lineno]),
                ))
                continue
            try:
                number = float(raw)
            except ValueError:
                number = float("nan")
            if not math.isfinite(number):
                diags.append(make_diag(
                    RES_NUM_INVALID,
                    severity=SEVERITY_ERROR,
                    blocking=True,
                    params={"field": name, "row_no": lineno},
                    location=_field_location(name, [lineno]),
                ))
                continue
            record[name] = number
        numeric_rows.append(record)
    if any(d.blocking for d in diags):
        raise DataValidationError(diags)
    count_diag = check_device_data_row_count(meta, len(numeric_rows))
    if count_diag is not None:
        raise DataValidationError([*diags, count_diag])
    canonical = canonical_table_bytes_v2(
        steps, tuple(["step", *columns]), numeric_rows, meta=meta,
    )
    fields_info: dict = {
        "step": {
            "type": "integer", "unit": "step",
            "description_zh": "行序号", "description_en": "Row step index",
        }
    }
    units_map: dict = {"step": "step"}
    for name in columns:
        units_map[name] = meta.units[name]
        fields_info[name] = {
            "type": "float", "unit": meta.units[name],
            "description_zh": name, "description_en": name,
        }
    column_bounds: dict[str, dict[str, float]] = {}
    if numeric_rows:
        for name in columns:
            vals = [row[name] for row in numeric_rows]
            column_bounds[name] = {"min": min(vals), "max": max(vals)}
    report = build_data_quality_report_v2(DeviceData2Result(
        meta=meta, column_order=tuple(["step", *columns]), rows=numeric_rows,
        steps=steps, transformations=("upload-canonical",),
        diagnostics=[d for d in diags if not d.blocking],
    ))
    report["column_bounds"] = column_bounds
    return canonical, fields_info, units_map, report, diags, len(numeric_rows)


def _upload_device_data_version(
    db: Session,
    dataset: DatasetRecord,
    resolution: str,
    data: bytes,
    meta: dict,
    *,
    user_id: int | None = None,
) -> DatasetVersionRecord:
    """Validate and persist this file in the caller’s transaction."""
    canonical, fields_info, units_map, report, _, row_count = (
        _validate_device_data_upload(data, resolution)
    )
    return _commit_version(
        db, dataset, resolution, canonical, row_count, fields_info, units_map, report, meta, user_id,
    )


def _upload_price_series_version(
    db: Session,
    dataset: DatasetRecord,
    resolution: str,
    data: bytes,
    meta: dict,
    *,
    user_id: int | None = None,
) -> DatasetVersionRecord:
    """Validate and persist this file in the caller’s transaction."""
    from iesplan.finance import emit_price_series_csv, parse_price_series_file

    parsed, parse_diags = parse_price_series_file(data)
    diags = list(parse_diags)
    if parsed is None or any(d.blocking for d in diags):
        raise DataValidationError(diags)
    if parsed.meta.resolution != resolution:
        diags.append(make_diag(
            "PRICE-CSV-004",
            severity=SEVERITY_ERROR,
            blocking=True,
            params={"value": parsed.meta.resolution, "allowed": (resolution,)},
            location=_field_location("resolution"),
        ))
        raise DataValidationError(diags)
    canonical = emit_price_series_csv(parsed.meta, parsed.values)
    row_count = len(parsed.values)
    # 数据本体先落盘取 oid: 质量报告的 price_object_id 随版本行一并持久化,
    # 上传响应与版本详情同源可查(Profile time_series.ref 即填该值)。
    handle = put_object(
        db, canonical, DATA_MEDIA_TYPE,
        source_category=_upload_source_category(dataset, meta),
    )
    fields_info: dict = {
        "step": {
            "type": "integer", "unit": "step",
            "description_zh": "行序号", "description_en": "Row step index",
        },
        "price": {
            "type": "decimal", "unit": parsed.meta.unit,
            "description_zh": "能源价格", "description_en": "Energy price",
        },
    }
    units_map: dict = {"step": "step", "price": parsed.meta.unit}
    report = {
        "schema": "ies.price-series",
        "schema_version": "1.0.0",
        "resolution": parsed.meta.resolution,
        "unit": parsed.meta.unit,
        "row_count": row_count,
        "price_object_id": handle.oid,
        "diagnostics": [d.to_dict() for d in diags if not d.blocking],
    }
    return _commit_version(
        db, dataset, resolution, canonical, row_count, fields_info, units_map, report, meta, user_id,
        data_object=handle,
    )


def _upload_dataset_version(
    db: Session,
    dataset_id: int,
    resolution: str,
    data_bytes: bytes,
    meta: dict,
    *,
    user_id: int | None = None,
) -> DatasetVersionRecord:
    """Route the two public step file contracts to their validation boundaries."""
    dataset = dataset_domain.get_dataset(db, dataset_id)
    if dataset is None:
        raise NotFoundError(params={"entity_type": "dataset", "entity_id": dataset_id})
    if dataset.status == "deprecated":
        raise ConflictError(
            message_key="ies.error.dataset_deprecated",
            params={"dataset_id": dataset_id},
        )

    if is_device_data_csv(data_bytes):
        return _upload_device_data_version(
            db, dataset, resolution, data_bytes, meta,
            user_id=user_id,
        )
    from iesplan.finance import is_price_series_csv

    if is_price_series_csv(data_bytes):
        return _upload_price_series_version(
            db, dataset, resolution, data_bytes, meta,
            user_id=user_id,
        )
    schema, schema_version = read_schema_marker(data_bytes)
    raise DataValidationError([make_diag(
        "DATA-META-003",
        severity=SEVERITY_ERROR,
        blocking=True,
        params={
            "schema": schema or "expected ies.device-data or ies.price-series",
            "schema_version": schema_version or "",
        },
        location=_field_location("schema"),
    )])


def import_seed_dataset_in_transaction(
    db: Session,
    *,
    project_id: int,
    user_id: int,
    name: str,
    resolution: str,
    csv_bytes: bytes,
    conversion_note: str,
) -> DatasetVersionRecord:
    """Copy-on-Drop 原子导入设备原型示例序列（按 conversion_note 去重，只 flush 不提交）。"""
    for ds in dataset_domain.list_datasets(db, project_id):
        for ver in dataset_domain.list_versions(db, ds.id):
            prov = ver.provenance
            if isinstance(prov, dict) and prov.get("conversion_note") == conversion_note:
                return ver

    existing_names = {ds.name for ds in dataset_domain.list_datasets(db, project_id)}
    candidate_name = name
    idx = 2
    while candidate_name in existing_names:
        candidate_name = f"{name} ({idx})"
        idx += 1

    dataset = _create_dataset(
        db,
        project_id,
        candidate_name,
        source_category="prototype_seed",
        provenance={"conversion_note": conversion_note},
        user_id=user_id,
    )
    return _upload_dataset_version(
        db,
        dataset.id,
        resolution,
        csv_bytes,
        {"source_category": "prototype_seed", "conversion_note": conversion_note},
        user_id=user_id,
    )


def import_seed_dataset_case(
    db: Session,
    user: UserRecord,
    *,
    project_id: int,
    artifact_id: int,
    seed_path: str,
) -> DatasetVersionRecord:
    """将已登记设备原型包内的候选种子 CSV 显式导入当前项目（幂等去重并校验分辨率）。"""
    from iesplan import ecosystem as ecosystem_domain
    from iesplan.application import ecosystem as ecosystem_app
    from iesplan.ecosystem.contracts import EcosystemConflictError

    ensure_access(db, user, project_id, "edit")
    project = project_domain.get_project(db, project_id)
    if project is None:
        raise NotFoundError(params={"entity_type": "project", "entity_id": project_id})
    record = ecosystem_domain.get_artifact(db, artifact_id)
    if record is None or record.kind != "device_model":
        raise NotFoundError(params={"entity_type": "device_model", "entity_id": artifact_id})
    if record.approval_status != "approved" or record.install_status != "ready":
        raise EcosystemConflictError(
            "仅已审批且状态为 ready 的设备原型包允许导入示例数据",
            params={
                "artifact_id": artifact_id,
                "approval_status": record.approval_status,
                "install_status": record.install_status,
            },
        )

    cleaned = seed_path.strip().lstrip("/")
    rel_path = cleaned if cleaned.startswith("data/") else f"data/{cleaned}"
    csv_bytes, _media = ecosystem_app.get_device_seed_data_case(db, user, artifact_id, rel_path)
    seed_resolution = project.baseline_resolution
    for entry in (record.metadata_json or {}).get("bundled_data") or []:
        if isinstance(entry, Mapping) and entry.get("path") == rel_path:
            res_val = entry.get("resolution")
            if isinstance(res_val, str) and res_val.strip():
                seed_resolution = res_val.strip()
            break
    conversion_note = f"seed:{record.stable_id}@r{record.version}:{rel_path}"
    try:
        ver = import_seed_dataset_in_transaction(
            db,
            project_id=project.id,
            user_id=user.id,
            name=f"{record.stable_id}:{PurePosixPath(rel_path).name}",
            resolution=seed_resolution,
            csv_bytes=csv_bytes,
            conversion_note=conversion_note,
        )
        db.commit()
        return ver
    except Exception:
        db.rollback()
        raise


def upload_dataset_version(
    db: Session,
    dataset_id: int,
    resolution: str,
    data_bytes: bytes,
    meta: dict,
    *,
    user_id: int | None = None,
) -> DatasetVersionRecord:
    """事务型上传数据集版本；application 层统一提交或回滚。"""
    try:
        version = _upload_dataset_version(
            db, dataset_id, resolution, data_bytes, meta,
            user_id=user_id,
        )
        db.commit()
        return version
    except Exception:
        db.rollback()
        raise


def get_dataset(db: Session, dataset_id: int) -> DatasetRecord | None:
    """按 id 获取数据集(不存在返回 None)。"""
    return dataset_domain.get_dataset(db, dataset_id)


def require_project(db: Session, project_id: int) -> None:
    """校验项目存在且未删除, 否则 NotFoundError(与 project 域口径一致)。"""
    if project_domain.get_project(db, project_id) is None:
        raise NotFoundError(params={"entity_type": "project", "entity_id": project_id})


def version_files_summary(db: Session, version_id: int) -> list[dict]:
    """版本文件摘要(不含对象内容)。"""
    files: list[dict] = []
    for f in dataset_domain.list_files(db, version_id):
        files.append(
            {
                "file_kind": f.file_kind,
                "format": f.format,
                "row_count": f.row_count,
                "size_bytes": f.size_bytes,
            }
        )
    return files


def list_dataset_versions(db: Session, dataset_id: int) -> list[DatasetVersionRecord]:
    """数据集版本列表(新版本在前)。"""
    if dataset_domain.get_dataset(db, dataset_id) is None:
        raise NotFoundError(params={"entity_type": "dataset", "entity_id": dataset_id})
    return dataset_domain.list_versions(db, dataset_id)


def get_dataset_version(
    db: Session,
    dataset_id: int,
    version_no: int | None = None,
) -> dict:
    """获取版本及其数据引用(01 §5.2/5.3)。

    参数:
        dataset_id: 数据集 id。
        version_no: 版本号; None 取最新版本。
    返回:
        {"version": DatasetVersionRecord, "files": [{file_kind, format, row_count,
        size_bytes, media_type}], "data": 汇总引用}。
    """
    if version_no is None:
        version = dataset_domain.get_latest_version(db, dataset_id)
    else:
        version = dataset_domain.get_version_by_no(db, dataset_id, version_no)
    if version is None:
        raise NotFoundError(
            params={"entity_type": "dataset_version", "dataset_id": dataset_id, "version_no": version_no}
        )
    files: list[dict] = []
    for f in dataset_domain.list_files(db, version.id):
        obj = object_info(db, f.object_id)
        files.append(
            {
                "id": f.id,
                "object_id": f.object_id,
                "file_kind": f.file_kind,
                "format": f.format,
                "row_count": f.row_count,
                "size_bytes": f.size_bytes,
                "media_type": obj["media_type"],
            }
        )
    data_file = next((f for f in files if f["file_kind"] == "data"), None)
    return {
        "version": version,
        "files": files,
        "data": {
            **(
                {}
                if data_file is None
                else {"row_count": data_file["row_count"], "size_bytes": data_file["size_bytes"]}
            ),
        },
    }


def list_datasets_with_latest(db: Session, project_id: int) -> list[dict]:
    """项目数据集列表, 附带最新版本摘要(创建时间升序; 仅本项目, 不含共享集)。"""
    datasets = sorted(
        (d for d in dataset_domain.list_datasets(db, project_id) if d.project_id == project_id),
        key=lambda d: (d.created_at or "", d.id),
    )
    out: list[dict] = []
    for ds in datasets:
        out.append({"dataset": ds, "latest_version": dataset_domain.get_latest_version(db, ds.id)})
    return out


# ---------------------------------------------------------------------------
# 内置样例数据(REQ-DATA-003)
# ---------------------------------------------------------------------------


def _sample_params(region: str) -> dict:
    """内置样例区域参数(未知区域回退上海)。"""
    table: dict[str, dict] = {
        "shanghai": {
            "t_base": 17.0,
            "t_amp": 11.0,
            "ghi_summer": 1000.0,
            "ghi_winter": 550.0,
            "name": "上海",
        },
        "beijing": {"t_base": 12.5, "t_amp": 15.0, "ghi_summer": 1100.0, "ghi_winter": 420.0, "name": "北京"},
        "guangzhou": {
            "t_base": 22.0,
            "t_amp": 8.0,
            "ghi_summer": 1050.0,
            "ghi_winter": 700.0,
            "name": "广州",
        },
    }
    return table.get(region, table["shanghai"])


def _generate_sample_rows(axis: TimeAxis, region: str, rng: np.random.Generator) -> list[dict]:
    """确定性生成 365 天合成数据(季节 + 日模式, file-formats §设备数据 CSV + domain-model §数据集)。

    含: 电/热/冷负荷、环境温度、水平总辐照、分时电价、电网排放因子。
    全部计算只依赖 (hour_of_year, day_of_year, season) 与固定顺序的 rng 采样,
    同一种子结果完全一致。
    """
    p = _sample_params(region)
    n = axis.n
    hour = axis.hour_of_year % 24
    doy = axis.day_of_year
    season = axis.season
    weekday = (doy % 7) < 5  # 周一至周五
    wd = np.where(weekday, 1.08, 0.86)

    # 环境温度: 年周期 + 日周期 + 噪声
    t = (
        p["t_base"]
        - p["t_amp"] * np.cos(2 * np.pi * (doy - 15) / 365)
        + 3.2 * np.sin(2 * np.pi * (hour - 14) / 24)
        + rng.normal(0.0, 1.2, n)
    )
    # 水平总辐照: 日出日落包络 + 云系数(仅白天非零)
    daylight = np.maximum(0.0, np.sin(np.pi * np.clip((hour - 6.0) / 12.0, 0.0, 1.0))) ** 1.2
    gmax = np.where(
        season == 2,
        p["ghi_summer"],
        np.where(
            season == 3,
            p["ghi_summer"] * 0.85,
            np.where(season == 1, p["ghi_summer"] * 0.9, p["ghi_winter"]),
        ),
    )
    ghi = np.maximum(0.0, gmax * daylight * (0.75 + 0.25 * rng.uniform(size=n)))
    # 电负荷: 早晚双峰 + 季节(夏高冬中) + 周内差异
    hour_curve = (
        1.15 * np.exp(-((hour - 19.0) ** 2) / (2 * 3.5**2))
        + 0.90 * np.exp(-((hour - 9.0) ** 2) / (2 * 2.5**2))
        + 0.55 * np.exp(-((hour - 23.0) ** 2) / 8.0)
        + 0.45 * np.exp(-((hour - 4.0) ** 2) / 6.0)
    )
    season_elec = np.where(season == 2, 1.22, np.where(season == 0, 1.05, 0.90))
    e_load = np.maximum(0.0, 780.0 * wd * season_elec * hour_curve * (0.96 + 0.08 * rng.uniform(size=n)))
    # 热负荷: 冬季主导, 早晚高峰
    winter_w = np.clip(np.cos(2 * np.pi * (doy - 15) / 365) + 0.35, 0.0, 1.3)
    heat_curve = 0.75 + 0.6 * np.exp(-((hour - 21.0) ** 2) / 10.0) + 0.5 * np.exp(-((hour - 7.0) ** 2) / 8.0)
    h_load = np.maximum(0.0, 520.0 * winter_w * heat_curve * wd * (0.95 + 0.1 * rng.uniform(size=n)))
    # 冷负荷: 夏季主导, 午后峰值
    summer_w = np.clip(np.cos(2 * np.pi * (doy - 205) / 365) + 0.4, 0.0, 1.3)
    cool_curve = 0.5 + 0.9 * np.exp(-((hour - 15.0) ** 2) / (2 * 3.0**2))
    c_load = np.maximum(0.0, 460.0 * summer_w * cool_curve * wd * (0.95 + 0.1 * rng.uniform(size=n)))
    # 分时电价: 峰(10-12/18-21) 谷(23-7) 平; 夏季上浮
    peak = ((hour >= 10) & (hour < 12)) | ((hour >= 18) & (hour < 21))
    valley = (hour >= 23) | (hour < 7)
    price = np.where(valley, 0.30, np.where(peak, 0.95, 0.60))
    price = price * np.where(season == 2, 1.06, 1.0) * (0.99 + 0.02 * rng.uniform(size=n))
    # 电网排放因子: 基准 0.581 kgCO₂/kWh, 年周期微调
    emis = 0.581 * (1 + 0.04 * np.cos(2 * np.pi * (doy - 15) / 365))
    emis = np.maximum(0.4, emis * (0.99 + 0.02 * rng.uniform(size=n)))

    rows: list[dict] = []
    for i in range(n):
        rows.append(
            {
                "e_load": float(e_load[i]),
                "h_load": float(h_load[i]),
                "c_load": float(c_load[i]),
                "t_ambient": float(t[i]),
                "ghi": float(ghi[i]),
                "electricity_price": float(price[i]),
                "grid_emission_factor": float(emis[i]),
            }
        )
    return rows


def _sample_seed() -> int:
    """样例种子: 随机不透明数(不做内容摘要派生)。

    同一项目内样例数据集按名称复用, 种子只影响首次生成; 种子进入快照,
    运行可复现性由快照保证。
    """
    return secrets.randbits(64)


def _get_or_create_sample_dataset(
    db: Session, project_id: int, region: str, resolution: str, dataset_id: int | None = None
) -> DatasetRecord:
    """查找或创建样例数据集(按项目内唯一名称; 指定 dataset_id 时直接复用)。"""
    if dataset_id is not None:
        ds = dataset_domain.get_dataset(db, dataset_id)
        if ds is not None:
            return ds
    name = f"内置样例-{region}-{resolution}"
    ds = next(
        (
            d
            for d in dataset_domain.list_datasets(db, project_id)
            if d.project_id == project_id and d.name == name
        ),
        None,
    )
    if ds is None:
        ds = _create_dataset(
            db,
            project_id,
            name,
            source_category="builtin_sample",
            license=SAMPLE_LICENSE,
            provenance={"source_category": "builtin_sample", "region": region, "resolution": resolution},
            description=f"内置合成样例数据({_sample_params(region)['name']}, {resolution})",
        )
    return ds


def _sample_step_csv(resolution: str, values: list[float], *, kind: str) -> bytes:
    if kind == "price":
        from iesplan.finance import PriceSeriesMeta, emit_price_series_csv

        return emit_price_series_csv(
            PriceSeriesMeta(resolution, "CNY/kWh"),
            tuple(Decimal(f"{value:.4f}") for value in values),
        )
    column = "electricity_demand"
    return canonical_table_bytes_v2(
        list(range(len(values))), ("step", column), [{column: value} for value in values],
        meta=DeviceData2Meta(
            dataset_id="sample_electric_load",
            source_mode="data_repeat",
            resolution=resolution,
            units={column: "kW"},
        ),
    )


def get_template(resolution: str, kind: str = "device") -> bytes:
    per_day = 1440 // RESOLUTIONS[resolution][1]
    return _sample_step_csv(resolution, [0.5 if kind == "price" else 100.0] * per_day, kind=kind)


def _create_builtin_sample(
    db: Session,
    project_id: int,
    resolution: str,
    region: str = "shanghai",
    *,
    user_id: int | None = None,
    dataset_id: int | None = None,
    kind: str = "device",
) -> DatasetVersionRecord:
    """生成并保存内置样例数据版本(REQ-DATA-003, 只 flush，不提交)。

    与上传数据共用同一校验与存储路径; 记录地区/时间范围/分辨率/单位/许可证/溯源。
    每次新建写入新对象(无内容去重); 种子进入版本溯源, 运行可复现性由快照保证。

    参数:
        dataset_id: 目标数据集; 为 None 时按 "内置样例-{region}-{resolution}" 查找或创建。
    """
    if resolution not in RESOLUTIONS:
        raise ValueError(f"非法分辨率: {resolution!r},允许值 {sorted(RESOLUTIONS)}")
    seed = _sample_seed()
    rng = np.random.default_rng(seed)
    # 数据时间轴按项目本地年: 本地 2025-01-01 00:00 起点, 即 UTC 2024-12-31 16:00
    t0_utc = datetime(2024, 12, 31, 16, tzinfo=UTC)
    axis = build_axis(resolution, utc_offset_minutes=480, t0_utc=t0_utc)
    rows = _generate_sample_rows(axis, region, rng)
    column = "electricity_price" if kind == "price" else "e_load"
    per_day = 1440 // RESOLUTIONS[resolution][1]
    period = rows[:per_day] if kind == "price" else rows
    data = _sample_step_csv(resolution, [row[column] for row in period], kind=kind)
    dataset = _get_or_create_sample_dataset(db, project_id, region, resolution, dataset_id=dataset_id)
    provenance = {
        "source_category": "builtin_sample",
        "generator": "iesplan.application.datasets.lifecycle.create_builtin_sample",
        "region": region,
        "region_name": _sample_params(region)["name"],
        "resolution": resolution,
        "seed": seed,
        "description_zh": "内置合成样例数据, 仅用于演示/教学/测试",
    }
    meta = {
        "source_category": "builtin_sample",
        "license": SAMPLE_LICENSE,
        "provenance": provenance,
        "created_reason": "builtin_sample",
    }
    return _upload_dataset_version(db, dataset.id, resolution, data, meta, user_id=user_id)


def create_builtin_sample(
    db: Session,
    project_id: int,
    resolution: str,
    region: str = "shanghai",
    *,
    user_id: int | None = None,
    dataset_id: int | None = None,
    kind: str = "device",
) -> DatasetVersionRecord:
    """事务型生成内置样例数据版本；application 层统一提交或回滚。"""
    try:
        version = _create_builtin_sample(
            db, project_id, resolution, region, user_id=user_id, dataset_id=dataset_id, kind=kind
        )
        db.commit()
        return version
    except Exception:
        db.rollback()
        raise


__all__ = [
    "DATA_MEDIA_TYPE",
    "DataValidationError",
    "add_object_ref",
    "create_builtin_sample",
    "create_dataset",
    "create_dataset_case",
    "create_sample_case",
    "default_user",
    "get_dataset",
    "get_dataset_case",
    "get_dataset_version",
    "get_dataset_version_case",
    "get_object_bytes",
    "get_template",
    "list_dataset_versions",
    "list_datasets_case",
    "list_datasets_with_latest",
    "put_object",
    "require_project",
    "upload_dataset_version",
    "upload_dataset_version_case",
    "version_files_summary",
]


# ---------------------------------------------------------------------------
# HTTP 完整用例(第二轮纠偏 Wave 1 切片 3: 上传与 quota)
#
# 每个 HTTP 业务动作只转交其中一个完整用例; 用例内部按原路由顺序完成
# 授权 → 归属 → 保存/读取, 返回与 HTTP 无关的结果(API 只做 DTO、
# 一次调用和错误/响应映射)。传输适配(封顶读取、JSON 字段解析)与输入
# DTO 校验(分辨率/偏移/白名单/大小门禁)仍在 API 层, 本层不新增校验。
# 归因口径保持原调用一致: 创建数据集沿用默认操作者, 上传版本不指定
# 操作者, 样例版本沿用调用者(与原路由传参一致)。
# ---------------------------------------------------------------------------


def _require_project_dataset(db: Session, project_id: int, dataset_id: int) -> DatasetRecord:
    """项目下数据集归属校验(口径与原路由一致: 不存在或跨项目一律 404, 含 project_id)。"""
    ds = dataset_domain.get_dataset(db, dataset_id)
    if ds is None or ds.project_id != project_id:
        raise NotFoundError(
            params={"entity_type": "dataset", "entity_id": dataset_id, "project_id": project_id}
        )
    return ds


def create_dataset_case(
    db: Session,
    user: UserRecord,
    *,
    project_id: int,
    name: str,
    source_category: str | None = None,
    license: str | None = None,
    provenance: dict | None = None,
    description: str | None = None,
) -> DatasetRecord:
    """创建数据集完整用例: edit 授权 → 创建(提交/回滚由创建步骤拥有)。"""
    ensure_access(db, user, project_id, "edit")
    return create_dataset(
        db,
        project_id,
        name,
        source_category=source_category,
        license=license,
        provenance=provenance,
        description=description,
        user_id=user.id,
    )


def list_datasets_case(db: Session, user: UserRecord, *, project_id: int) -> list[dict]:
    """数据集列表完整用例: view 授权 → 项目存在 → 列表+最新版本。"""
    ensure_access(db, user, project_id, "view")
    require_project(db, project_id)
    return list_datasets_with_latest(db, project_id)


def get_dataset_case(
    db: Session, user: UserRecord, *, project_id: int, dataset_id: int
) -> dict:
    """数据集详情完整用例: view 授权 → 归属 → 版本列表+文件摘要(与 HTTP 无关)。"""
    ensure_access(db, user, project_id, "view")
    dataset = _require_project_dataset(db, project_id, dataset_id)
    return {
        "dataset": dataset,
        "versions": [
            {"version": v, "files": version_files_summary(db, v.id)}
            for v in list_dataset_versions(db, dataset_id)
        ],
    }


def upload_dataset_version_case(
    db: Session,
    user: UserRecord,
    *,
    project_id: int,
    dataset_id: int,
    resolution: str,
    data: bytes,
    meta: dict,
) -> DatasetVersionRecord:
    """上传版本完整用例: edit 授权 → 归属 → 校验保存(提交/回滚由保存步骤拥有)。

    异常:
        DataValidationError: 存在阻断性诊断(API 层转换为 400 信封响应)。
    """
    ensure_access(db, user, project_id, "edit")
    _require_project_dataset(db, project_id, dataset_id)
    return upload_dataset_version(
        db, dataset_id, resolution, data, meta, user_id=user.id
    )


def get_dataset_version_case(
    db: Session,
    user: UserRecord,
    *,
    project_id: int,
    dataset_id: int,
    version_no: int,
) -> dict:
    """版本详情完整用例: view 授权 → 归属 → 版本+文件+数据引用(与 HTTP 无关)。"""
    ensure_access(db, user, project_id, "view")
    _require_project_dataset(db, project_id, dataset_id)
    return get_dataset_version(db, dataset_id, version_no)


def create_sample_case(
    db: Session,
    user: UserRecord,
    *,
    project_id: int,
    dataset_id: int,
    resolution: str,
    region: str = "shanghai",
    kind: str = "device",
) -> DatasetVersionRecord:
    """内置样例完整用例: edit 授权 → 归属 → 生成保存(提交/回滚由保存步骤拥有)。"""
    ensure_access(db, user, project_id, "edit")
    _require_project_dataset(db, project_id, dataset_id)
    return create_builtin_sample(
        db, project_id, resolution, region=region, user_id=user.id, dataset_id=dataset_id, kind=kind
    )


def get_dataset_profile_case(
    db: Session,
    user: UserRecord,
    *,
    project_id: int,
    dataset_id: int,
    version_no: int,
    column: str | None,
    start: int | None,
    window: str,
) -> dict:
    detail = get_dataset_version_case(
        db, user, project_id=project_id, dataset_id=dataset_id, version_no=version_no
    )
    version = detail["version"]
    report = version.quality_report or {}
    schema = report.get("schema")
    if schema not in ("ies.device-data", "ies.price-series"):
        return {"columns": [], "profile": None}
    columns = [name for name in version.units if name != "step"]
    if column is None:
        column = columns[0]
    if column not in columns:
        raise NotFoundError(params={"entity_type": "dataset_column", "entity_id": column})
    source_mode = "price" if schema == "ies.price-series" else report["source_mode"]
    data = next(file for file in detail["files"] if file["file_kind"] == "data")
    table = csv.DictReader(
        line for line in io.StringIO(get_object_bytes(db, data["object_id"]).decode("utf-8"))
        if not line.startswith("#")
    )
    values = [float(row[column]) for row in table]
    quantity_kind = None
    project = project_domain.get_project(db, project_id)
    if source_mode != "price" and project.current_draft_id is not None:
        draft = project_domain.get_current_draft(db, project_id)
        if draft is not None:
            content = project_domain.parse_content_object(get_object(db, draft.content_object_id))
            for node in (content.get("model") or {}).get("devices") or ():
                if not isinstance(node, dict):
                    continue
                for iid, iface in (node.get("interfaces") or {}).items():
                    if iid == column and isinstance(iface, dict):
                        sem = iface.get("engineering_semantics") or {}
                        if isinstance(sem, dict) and sem.get("quantity_kind"):
                            quantity_kind = sem["quantity_kind"]
                            break
                if quantity_kind:
                    break
    start_year = project.baseline_start_year if project.baseline_resolution == version.resolution else None
    return {
        "columns": columns,
        "column": column,
        "profile": dataset_domain.profile_series(
            values, unit=version.units[column], resolution=version.resolution, source_mode=source_mode,
            start_year=start_year, capacity_factor=quantity_kind == "capacity_factor",
            start=start, window=window,
        ),
    }
