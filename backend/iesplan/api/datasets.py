"""数据集 API(U05): /api/datasets 与 /api/projects/{id}/datasets 路由。

- GET    /api/datasets/template?resolution=1h          标准 CSV 模板下载(公开);
- POST   /api/projects/{project_id}/datasets           创建数据集;
- POST   /api/projects/{project_id}/datasets/{dataset_id}/versions
                                                       multipart 上传版本(校验通过→版本+质量报告+诊断);
- GET    /api/projects/{project_id}/datasets           数据集列表+最新版本;
- GET    /api/projects/{project_id}/datasets/{dataset_id}  版本列表+质量报告;
- POST   /api/projects/{project_id}/datasets/{dataset_id}/sample  生成内置样例数据;
- GET    /api/projects/{project_id}/datasets/{dataset_id}/versions/{version_no}
                                                       版本元数据+溯源(不返回数据文件);
- GET    /api/projects/{project_id}/datasets/{dataset_id}/versions/{version_no}/download
                                                       下载版本原始 CSV 数据文件。

错误统一 AppError + 标准错误信封(宪法 §8.3); 数据校验失败返回
400 + 信封, 诊断明细入 params.diagnostics(字段/行号定位, file-formats §设备数据 CSV)。

认证与权限: 除模板下载(公开)外, 全部端点要求窗口会话认证
(iesplan.api.auth.CurrentUser, 未认证 401); 读接口要求项目 view,
写接口(创建/上传/样例)要求项目 edit(查看者只读, 所有者可上传, 403)。

挂载方式(由 main.py 后续阶段追加):
    from iesplan.api.datasets import router
    application.include_router(router)
"""

from __future__ import annotations

import json
import re
from typing import Annotated, Literal
from urllib.parse import quote

from fastapi import APIRouter, Depends, File, Form, Query, Request, Response, UploadFile
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from iesplan.api.auth import CurrentUser
from iesplan.api.deps import get_request_db
from iesplan.application import datasets as dataset_ops
from iesplan.application.datasets import DataValidationError
from iesplan.core.contracts.baseline import RESOLUTIONS
from iesplan.core.errors import error_envelope, http_error

#: 路由: 统一前缀 /api, 各端点自带路径
router = APIRouter(prefix="/api", tags=["datasets"])

#: 上传文件大小上限(512 MB, 防御性限制，与 MCP 纯载荷上传共享)
MAX_UPLOAD_BYTES: int = 512 * 1024 * 1024
_MAX_UPLOAD_BYTES: int = MAX_UPLOAD_BYTES

#: 会话依赖(Annotated 风格, 规避 B008)
DbSession = Annotated[Session, Depends(get_request_db)]

# ---------------------------------------------------------------------------
# 请求模型
# ---------------------------------------------------------------------------


class DatasetCreate(BaseModel):
    """创建数据集请求(source_category/provenance 归属版本, 见服务文档)。"""

    name: str = Field(min_length=1, max_length=200, description="数据集名称")
    description: str | None = Field(default=None, max_length=2000, description="说明")
    source_category: str | None = Field(default=None, description="数据来源类别(默认 user_upload)")
    license: str | None = Field(default=None, description="默认许可证")
    provenance: dict | None = Field(default=None, description="默认溯源(版本未显式给出时继承)")
    generator_recipe: dict | None = Field(
        default=None, description="可选数据生成器配方(仅存配方，不立即执行)"
    )


class GeneratorRecipeUpdate(BaseModel):
    """更新数据生成器配方请求。"""

    generator_recipe: dict = Field(description="数据生成器配方")


# ---------------------------------------------------------------------------
# 工具
# ---------------------------------------------------------------------------


def _version_dict(v, *, with_report: bool = True) -> dict:
    """DatasetVersion → JSON 字典。"""
    out = {
        "id": v.id,
        "dataset_id": v.dataset_id,
        "version_no": v.version_no,
        "resolution": v.resolution,
        "fields": v.fields,
        "units": v.units,
        "provenance": v.provenance,
        "license": v.license,
        "created_by": v.created_by,
        "created_at": v.created_at,
        "created_reason": v.created_reason,
    }
    if with_report:
        out["quality_report"] = v.quality_report
    return out


def _dataset_dict(ds) -> dict:
    """Dataset → JSON 字典。"""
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


def _validation_response(exc: DataValidationError) -> JSONResponse:
    """校验失败响应: 400 + 标准错误信封, 诊断明细入 params.diagnostics(宪法 §8.3)。"""
    return JSONResponse(
        status_code=400,
        content=error_envelope(
            code=exc.code,
            message_key=exc.message_key,
            severity=exc.severity,
            blocking=exc.blocking,
            params={
                "diagnostics": [d.to_dict() for d in exc.diagnostics],
                "count": len(exc.diagnostics),
            },
        ),
    )


def _content_disposition_attachment(filename: str, *, fallback_filename: str) -> str:
    """构造 RFC 5987 兼容的 attachment Content-Disposition（ASCII fallback + UTF-8 filename*）。"""
    stem, ext = filename.rsplit(".", 1) if "." in filename else (filename, "")
    ascii_stem = re.sub(r"[^A-Za-z0-9._-]+", "_", stem).strip("._-")
    if not ascii_stem or re.fullmatch(r"v\d+", ascii_stem):
        ascii_name = fallback_filename
    else:
        ascii_name = f"{ascii_stem}.{ext}" if ext else ascii_stem
    encoded = quote(filename, safe="")
    return f'attachment; filename="{ascii_name}"; filename*=UTF-8\'\'{encoded}'


def _parse_json_field(raw: str | None, name: str) -> dict:
    """解析 multipart JSON 字段; 非法 JSON 返回 400 错误。"""
    if not raw:
        return {}
    try:
        value = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise http_error(400, "API-REQ-001", "ies.error.invalid_json", field=name) from exc
    if not isinstance(value, dict):
        raise http_error(400, "API-REQ-001", "ies.error.invalid_json", field=name)
    return value


# ---------------------------------------------------------------------------
# 模板(公开)
# ---------------------------------------------------------------------------


@router.get("/datasets/template", summary="标准 CSV 模板下载")
def download_template(
    resolution: str = Query(default="1h"), kind: Literal["device", "price"] = "device",
) -> Response:
    """下载标准 CSV 模板(字段说明/单位/示例, 双语注释行, REQ-DATA-002)。"""
    if resolution not in RESOLUTIONS:
        raise http_error(400, "API-REQ-001", "ies.error.invalid_resolution", resolution=resolution)
    content = dataset_ops.get_template(resolution, kind)
    headers = {"Content-Disposition": f'attachment; filename="pies_{kind}_template_{resolution}.csv"'}
    return Response(content=content, media_type="text/csv; charset=utf-8", headers=headers)


# ---------------------------------------------------------------------------
# 数据集 CRUD
# ---------------------------------------------------------------------------


@router.post("/projects/{project_id}/datasets", status_code=201, summary="创建数据集")
def create_dataset(
    project_id: int,
    body: DatasetCreate,
    db: DbSession,
    user: CurrentUser,
):
    """创建数据集元数据(名称在项目内唯一, 冲突返回 409; 需项目 edit 能力)。"""
    try:
        ds = dataset_ops.create_dataset_case(
            db,
            user,
            project_id=project_id,
            name=body.name,
            source_category=body.source_category,
            license=body.license,
            provenance=body.provenance,
            description=body.description,
            generator_recipe=body.generator_recipe,
        )
    except DataValidationError as exc:
        return _validation_response(exc)
    return {"dataset": _dataset_dict(ds)}


@router.get("/projects/{project_id}/datasets", summary="数据集列表+最新版本")
def list_datasets(project_id: int, db: DbSession, user: CurrentUser) -> dict:
    """项目数据集列表, 每个附带最新版本摘要与实时过期状态(含质量报告; 需项目 view 能力)。"""
    items = dataset_ops.list_datasets_case(db, user, project_id=project_id)
    return {
        "datasets": [
            {
                "dataset": _dataset_dict(item["dataset"]),
                "latest_version": (_version_dict(item["latest_version"]) if item["latest_version"] else None),
                "generation_status": item.get("generation_status", "source"),
            }
            for item in items
        ]
    }


@router.post(
    "/projects/{project_id}/datasets/regenerate",
    status_code=202,
    summary="整体拓扑重新生成项目全部数据生成器数据集",
)
def regenerate_datasets(project_id: int, db: DbSession, user: CurrentUser):
    """按 DAG 拓扑序异步重新生成项目内全部数据生成器数据集并原子发布（202 Accepted）。"""
    try:
        return dataset_ops.trigger_dataset_regeneration_case(db, user, project_id=project_id)
    except DataValidationError as exc:
        return _validation_response(exc)


@router.get(
    "/projects/{project_id}/datasets/regeneration",
    summary="查询项目数据集整体重新生成任务与实时过期状态",
)
def get_dataset_regeneration_status(project_id: int, db: DbSession, user: CurrentUser) -> dict:
    """查询最近一次重新生成任务状态与各活跃数据集的实时 generation_status。"""
    return dataset_ops.get_dataset_regeneration_status_case(db, user, project_id=project_id)


@router.get("/projects/{project_id}/datasets/{dataset_id}", summary="数据集详情(版本列表+质量报告)")
def get_dataset(project_id: int, dataset_id: int, db: DbSession, user: CurrentUser) -> dict:
    """数据集详情: 元数据 + 全部版本(含质量报告与文件摘要; 需项目 view 能力)。"""
    result = dataset_ops.get_dataset_case(db, user, project_id=project_id, dataset_id=dataset_id)
    return {
        "dataset": _dataset_dict(result["dataset"]),
        "generation_status": result.get("generation_status", "source"),
        "versions": [
            {**_version_dict(item["version"]), "files": item["files"]}
            for item in result["versions"]
        ],
    }


@router.put(
    "/projects/{project_id}/datasets/{dataset_id}/generator-recipe",
    summary="更新数据生成器配方",
)
def update_generator_recipe(
    project_id: int,
    dataset_id: int,
    body: GeneratorRecipeUpdate,
    db: DbSession,
    user: CurrentUser,
):
    """更新指定数据集的生成器配方（含 DAG 反环校验与下游静态输出级联核对）。"""
    try:
        ds = dataset_ops.update_dataset_generator_recipe_case(
            db,
            user,
            project_id=project_id,
            dataset_id=dataset_id,
            generator_recipe=body.generator_recipe,
        )
    except DataValidationError as exc:
        return _validation_response(exc)
    return {"dataset": _dataset_dict(ds)}


@router.delete(
    "/projects/{project_id}/datasets/{dataset_id}",
    status_code=204,
    summary="删除数据集",
)
def delete_dataset(
    project_id: int,
    dataset_id: int,
    db: DbSession,
    user: CurrentUser,
) -> Response:
    """删除数据集（被下游生成器引用时返回 409 DATA-DAG-002）。"""
    dataset_ops.delete_dataset_case(db, user, project_id=project_id, dataset_id=dataset_id)
    return Response(status_code=204)


# ---------------------------------------------------------------------------
# 版本上传
# ---------------------------------------------------------------------------


@router.post(
    "/projects/{project_id}/datasets/{dataset_id}/versions",
    status_code=201,
    summary="上传数据集版本(multipart)",
)
def upload_version(
    project_id: int,
    dataset_id: int,
    request: Request,
    db: DbSession,
    user: CurrentUser,
    file: Annotated[UploadFile, File(description="CSV 数据文件")],
    resolution: Annotated[str, Form(description="分辨率: 15min | 30min | 1h")],
    meta: Annotated[
        str | None, Form(description="元信息 JSON: {source_category, license, provenance, created_reason}")
    ] = None,
):
    """Upload a standard ies.device-data CSV version."""
    if resolution not in RESOLUTIONS:
        raise http_error(400, "API-REQ-001", "ies.error.invalid_resolution", resolution=resolution)

    # Content-Length 预检(存在时; multipart 包含其他字段, 仅作快速拒绝)
    try:
        raw_len = int(request.headers.get("content-length", "0"))
    except ValueError:
        raw_len = 0
    if raw_len > _MAX_UPLOAD_BYTES:
        raise http_error(400, "API-REQ-001", "ies.error.file_too_large", max_bytes=_MAX_UPLOAD_BYTES)

    # 封顶流式读取: 最多读 (上限+1) 字节, 超出即拒绝(内存占用有界)
    data = file.file.read(_MAX_UPLOAD_BYTES + 1)
    if not data:
        raise http_error(400, "API-REQ-001", "ies.error.empty_file", filename=file.filename or "")
    if len(data) > _MAX_UPLOAD_BYTES:
        raise http_error(400, "API-REQ-001", "ies.error.file_too_large", max_bytes=_MAX_UPLOAD_BYTES)

    meta_dict = _parse_json_field(meta, "meta")

    try:
        version = dataset_ops.upload_dataset_version_case(
            db, user,
            project_id=project_id, dataset_id=dataset_id,
            resolution=resolution, data=data, meta=meta_dict,
            filename=file.filename,
        )
    except DataValidationError as exc:
        return _validation_response(exc)
    return {
        "dataset_version": _version_dict(version),
        "quality_report": version.quality_report,
        "diagnostics": (version.quality_report or {}).get("diagnostics", []),
    }


# ---------------------------------------------------------------------------
# 版本查询(元数据+溯源, 数据文件不直接返回)
# ---------------------------------------------------------------------------


@router.get(
    "/projects/{project_id}/datasets/{dataset_id}/versions/{version_no}",
    summary="版本元数据+溯源",
)
def get_version(project_id: int, dataset_id: int, version_no: int, db: DbSession, user: CurrentUser) -> dict:
    """版本详情: 元数据 + 溯源 + 许可证 + 文件引用(对象哈希/大小), 不返回数据本体。"""
    result = dataset_ops.get_dataset_version_case(
        db, user, project_id=project_id, dataset_id=dataset_id, version_no=version_no
    )
    version = result["version"]
    return {
        "dataset_version": _version_dict(version),
        "provenance": version.provenance,
        "license": version.license,
        "files": result["files"],
        "data": result["data"],
    }


@router.get(
    "/projects/{project_id}/datasets/{dataset_id}/versions/{version_no}/download",
    summary="下载数据集版本 CSV",
)
def download_version_csv(
    project_id: int,
    dataset_id: int,
    version_no: int,
    db: DbSession,
    user: CurrentUser,
) -> Response:
    """下载指定数据集版本的原始 CSV 数据文件（需项目 view 权限）。"""
    csv_bytes, filename = dataset_ops.download_dataset_version_csv_case(
        db, user, project_id=project_id, dataset_id=dataset_id, version_no=version_no
    )
    headers = {
        "Content-Disposition": _content_disposition_attachment(
            filename,
            fallback_filename=f"dataset_{dataset_id}_v{version_no}.csv",
        )
    }
    return Response(content=csv_bytes, media_type="text/csv; charset=utf-8", headers=headers)


@router.get("/projects/{project_id}/datasets/{dataset_id}/versions/{version_no}/profile")
def get_profile(
    project_id: int, dataset_id: int, version_no: int, db: DbSession, user: CurrentUser,
    column: str | None = None, start: Annotated[int | None, Query(ge=0)] = None,
    window: Literal["first_week", "peak_day", "peak_week", "valley_week"] = "first_week",
) -> dict:
    return dataset_ops.get_dataset_profile_case(
        db, user, project_id=project_id, dataset_id=dataset_id, version_no=version_no,
        column=column, start=start, window=window,
    )



