"""项目 API 路由(U02 权限 / U03 项目写入单元, prefix /api/projects)。

认证说明: 统一使用 U01 身份单元提供的窗口会话认证
(iesplan.api.auth.CurrentUser, 校验窗口凭证; 未认证 401, 权限不足 403)。

路由清单:
- POST   /api/projects                         创建项目(创建者=所有者)
- GET    /api/projects                         我可见的项目列表(所有者+查看者)
- GET    /api/projects/{id}                    项目视图(项目+草稿摘要+版本列表)
- PUT    /api/projects/{id}/draft              草稿语义命令批量(乐观锁)
- POST   /api/projects/{id}/versions           从当前草稿创建不可变版本
- GET    /api/projects/{id}/versions           版本列表
- GET    /api/projects/{id}/versions/{vid}     版本详情
- POST   /api/projects/{id}/versions/{vid}/restore   恢复版本(新版本+新草稿)
- POST   /api/projects/{id}/apply-result       应用方案(任务引用+解标识+确认时修订→来源版本基线派生新版本)
- POST   /api/projects/{id}/clone              轻量克隆项目(复制可编辑工作状态与数据集版本引用)
- POST   /api/projects/{id}/archive|unarchive  归档/撤销归档
- DELETE /api/projects/{id}                    删除项目（仅所有者）
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, File, Request, UploadFile
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from iesplan.api.auth import CurrentUser
from iesplan.api.deps import get_request_db
from iesplan.application import ecosystem as ecosystem_app
from iesplan.application import packages as package_ops
from iesplan.application import projects as project_ops
from iesplan.core.errors import http_error

router = APIRouter(prefix="/api/projects", tags=["projects"])


# ---------------------------------------------------------------------------
# 请求/响应模型
# ---------------------------------------------------------------------------


class ProjectCreateRequest(BaseModel):
    """创建项目请求体。

    项目计算基线为创建时必填四字段, 缺失或非法一律 422:
    - baseline_resolution: '15min' | '30min' | '1h'(全项目统一计算分辨率);
    - baseline_start_year: 运行起始年(公历整数年);
    - baseline_operation_years: 投产后运营年限(正整数年);
    - baseline_scenario_mode: 当前仅 'single'。
    基线创建后不可修改(无任何更新入口); 新项目创建必须显式提供。
    """

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=200)
    currency: Literal["CNY", "USD", "EUR", "JPY", "GBP"] = "CNY"
    region: str | None = Field(default=None, max_length=64)
    finance_template_id: str | None = Field(default=None, max_length=100)
    baseline_resolution: Literal["15min", "30min", "1h"]
    baseline_start_year: int = Field(ge=1, le=9999)
    baseline_operation_years: int = Field(ge=1)
    baseline_scenario_mode: Literal["single"]
    description: str | None = Field(default=None, max_length=2000)


class ProjectCloneRequest(BaseModel):
    """轻量项目克隆请求体（名称可选，省略时默认 "<原名> (副本)"）。"""

    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, max_length=200)
    description: str | None = Field(default=None, max_length=2000)


class DraftUpdateRequest(BaseModel):
    """草稿语义命令批量请求体(宪法 §4.4 assembly、§12 快照 + domain-model §项目聚合)。"""

    commands: list[dict[str, Any]] = Field(default_factory=list)


class VersionCreateRequest(BaseModel):
    """创建版本请求体。"""

    name: str = Field(min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=2000)
    reason: str = Field(default="manual_save", max_length=500)


class RestoreRequest(BaseModel):
    """恢复版本请求体。"""

    name: str | None = Field(default=None, max_length=200)
    description: str | None = Field(default=None, max_length=2000)


class ApplyResultRequest(BaseModel):
    """应用方案请求体(domain-model §项目聚合: 任务引用 + 解标识 + 可选命名/并发期望)。

    参数与来源基线由服务端从权威任务/快照/证据解析, 不接受浏览器侧
    diff_patch(旧补丁语义已收敛删除, 无兼容双轨)。
    """

    task_id: int
    solution_id: int
    name: str | None = Field(default=None, max_length=200)
    description: str | None = Field(default=None, max_length=2000)


class SaveDeviceToLibraryRequest(BaseModel):
    """画布设备节点另存为设备库原型请求体（1.9.0）。"""

    model_config = ConfigDict(extra="forbid")

    slug: str = Field(min_length=1, max_length=64)
    category: Literal[
        "boundary",
        "generation",
        "conversion",
        "storage",
        "load",
        "network",
    ]
    tier: Literal["generic", "specialized"] = "specialized"
    tags: list[str] = Field(default_factory=list)
    include_economics: bool = False
    include_seed_data: bool = False
    revision: int = Field(default=1, ge=1)


# ---------------------------------------------------------------------------
# 路由
# ---------------------------------------------------------------------------


@router.post("", status_code=201, summary="创建项目")
def create_project_endpoint(
    payload: ProjectCreateRequest,
    db: Annotated[Session, Depends(get_request_db)],
    user: CurrentUser,
) -> dict:
    """创建项目: 创建者即所有者, 并创建初始草稿(revision=1)。

    项目计算基线三字段(baseline_resolution/baseline_start_year/
    baseline_scenario_mode)为必填, 创建时一次性固定且创建后不可修改。
    """
    project = project_ops.create_project(
        db, user,
        name=payload.name,
        currency=payload.currency,
        region=payload.region,
        finance_template_id=payload.finance_template_id,
        baseline_resolution=payload.baseline_resolution,
        baseline_start_year=payload.baseline_start_year,
        baseline_operation_years=payload.baseline_operation_years,
        baseline_scenario_mode=payload.baseline_scenario_mode,
        description=payload.description,
    )
    return {"project": project_ops.project_to_dict(project), "my_role": "owner"}


@router.get("", summary="我可见的项目列表")
def list_projects_endpoint(
    db: Annotated[Session, Depends(get_request_db)],
    user: CurrentUser,
    status: Literal["active", "archived"] | None = None,
) -> dict:
    """我可见的项目列表(仅所有者, 不含已删除; 支持按 status 筛选)。

    参数契约: status 仅接受 'active' / 'archived'; 不传返回全部未删除项目。
    非法 status 由参数校验返回标准 422 错误信封(API-REQ-001)。
    工程师与管理员均返回本人拥有的项目；全站项目整体视图见 ``GET /projects/admin-visible``。
    """
    return {"projects": project_ops.list_visible_projects(db, user, status=status)}


@router.get("/admin-visible", summary="全部项目整体视图(管理员)")
def list_all_projects_endpoint(
    db: Annotated[Session, Depends(get_request_db)],
    admin: CurrentUser,
) -> dict:
    """管理员整体管理入口: 全部项目(含已删除), 不含项目内容细节(草稿/版本)。

    未获项目所有者授权的项目只暴露整体管理字段(name/status/owner), 供删除管理;
    细节(草稿内容)与管理员隔离, 经 GET /projects/{id} 访问未授权项目返回 403。
    """
    return project_ops.list_all_projects_case(db, admin)


@router.get("/{project_id}", summary="项目视图")
def get_project_endpoint(
    project_id: int,
    db: Annotated[Session, Depends(get_request_db)],
    user: CurrentUser,
) -> dict:
    """项目视图: 项目 + 草稿摘要(含内容) + 版本列表。"""
    return project_ops.get_project_view(db, user, project_id)


@router.put("/{project_id}/draft", summary="草稿语义命令批量")
def update_draft_endpoint(
    project_id: int,
    payload: DraftUpdateRequest,
    db: Annotated[Session, Depends(get_request_db)],
    user: CurrentUser,
) -> dict:
    """应用草稿语义命令(乐观锁: 预期修订不符 → 409; 整批重试幂等)。"""
    result = project_ops.update_draft(
        db, user, project_id, payload.commands
    )
    return result


@router.post("/{project_id}/versions", status_code=201, summary="从当前草稿创建版本")
def create_version_endpoint(
    project_id: int,
    payload: VersionCreateRequest,
    db: Annotated[Session, Depends(get_request_db)],
    user: CurrentUser,
) -> dict:
    """从当前草稿创建不可变项目版本。"""
    version = project_ops.create_version(
        db, user, project_id, payload.name, payload.description, payload.reason
    )
    return {"version": project_ops.version_to_dict(version)}


@router.get("/{project_id}/versions", summary="版本列表")
def list_versions_endpoint(
    project_id: int,
    db: Annotated[Session, Depends(get_request_db)],
    user: CurrentUser,
) -> dict:
    """版本列表(新版本在前)。"""
    versions = project_ops.list_versions(db, user, project_id)
    return {"versions": [project_ops.version_to_dict(v) for v in versions]}


@router.get("/{project_id}/versions/{version_id}", summary="版本详情")
def get_version_endpoint(
    project_id: int,
    version_id: int,
    db: Annotated[Session, Depends(get_request_db)],
    user: CurrentUser,
) -> dict:
    """版本详情。"""
    version = project_ops.get_version(db, user, project_id, version_id)
    return {"version": project_ops.version_to_dict(version)}


@router.post("/{project_id}/versions/{version_id}/restore", summary="恢复历史版本")
def restore_version_endpoint(
    project_id: int,
    version_id: int,
    db: Annotated[Session, Depends(get_request_db)],
    user: CurrentUser,
    payload: RestoreRequest | None = None,
) -> dict:
    """恢复历史版本: 创建新版本 + 新草稿, 不倒写历史(REQ-PROJ-002)。"""
    result = project_ops.restore_version(
        db, user, project_id, version_id,
        name=payload.name if payload else None,
        description=payload.description if payload else None,
    )
    return result


@router.post("/{project_id}/apply-result", summary="应用方案")
def apply_result_endpoint(
    project_id: int,
    payload: ApplyResultRequest,
    db: Annotated[Session, Depends(get_request_db)],
    user: CurrentUser,
) -> dict:
    """应用方案: 服务端从任务快照解析来源版本与封存规划参数, 在来源版本
    工作状态上写回并派生新版本(切换为当前), 不叠加当前草稿。"""
    result = project_ops.apply_scheme(
        db, user, project_id, payload.task_id,
        solution_id=payload.solution_id,
        name=payload.name,
        description=payload.description,
    )
    return result


@router.post("/{project_id}/clone", status_code=201, summary="轻量克隆项目")
def clone_project_endpoint(
    project_id: int,
    db: Annotated[Session, Depends(get_request_db)],
    user: CurrentUser,
    payload: ProjectCloneRequest | None = None,
) -> dict:
    """轻量克隆项目：直接复制可编辑工作状态与当前数据集版本引用，不复制历史任务与结果证据。"""
    return project_ops.clone_project_case(
        db,
        user,
        project_id,
        name=payload.name if payload else None,
        description=payload.description if payload else None,
    )


@router.post("/{project_id}/archive", summary="归档项目")
def archive_project_endpoint(
    project_id: int,
    db: Annotated[Session, Depends(get_request_db)],
    user: CurrentUser,
) -> dict:
    """归档项目(归档后只读, 不能编辑/提交计算)。"""
    return project_ops.archive_project_case(db, user, project_id)


@router.post("/{project_id}/unarchive", summary="撤销归档")
def unarchive_project_endpoint(
    project_id: int,
    db: Annotated[Session, Depends(get_request_db)],
    user: CurrentUser,
) -> dict:
    """撤销归档(恢复为 active)。"""
    return project_ops.unarchive_project_case(db, user, project_id)


@router.delete("/{project_id}", status_code=204, summary="删除项目")
def delete_project_endpoint(
    project_id: int,
    db: Annotated[Session, Depends(get_request_db)],
    user: CurrentUser,
) -> None:
    project_ops.delete_project(db, user, project_id)


@router.post(
    "/{project_id}/devices/{device_name}/save-to-library",
    status_code=201,
    summary="将画布自包含设备节点另存为设备库原型",
)
def save_device_to_library_endpoint(
    project_id: int,
    device_name: str,
    payload: SaveDeviceToLibraryRequest,
    db: Annotated[Session, Depends(get_request_db)],
    user: CurrentUser,
) -> dict[str, Any]:
    return project_ops.save_device_to_library_case(
        db,
        user,
        project_id,
        device_name,
        slug=payload.slug,
        category=payload.category,
        tier=payload.tier,
        tags=payload.tags,
        include_economics=payload.include_economics,
        include_seed_data=payload.include_seed_data,
        revision=payload.revision,
    )

# ---------------------------------------------------------------------------
# 项目包导入(校验提案 → 确认导入, 每次新项目身份)
# ---------------------------------------------------------------------------


@router.post("/import", status_code=201, summary="导入项目包(创建导入提案)")
def import_package_endpoint(
    db: Annotated[Session, Depends(get_request_db)],
    user: CurrentUser,
    file: Annotated[UploadFile, File(description="项目包 zip")],
) -> dict:
    """上传项目包并创建导入提案(校验 → 暂存对象 → 提案记录, 不创建普通项目)。

    大小门禁(H-07): 以 (上限+1) 字节封顶流式读取, 超限立即拒绝
    (压缩包字节上限 MAX_PACKAGE_BYTES, 与 Nginx client_max_body_size 对齐),
    完整解压前的条目/单文件/总解压大小预检在 application/packages 编排内完成。
    相同源文件同一提议人幂等返回既有提案; 校验失败 400 + 校验报告。

    导入提案的业务步骤由完整用例拥有。 本路由只做传输适配(封顶读取)、
    大小门禁与错误/响应映射。
    """
    # 封顶流式读取: 最多读 (上限+1) 字节, 超出即拒绝(内存占用有界)
    data = file.file.read(package_ops.MAX_PACKAGE_BYTES + 1)
    if not data:
        raise http_error(400, "API-REQ-001", "ies.error.empty_file", filename=file.filename or "")
    if len(data) > package_ops.MAX_PACKAGE_BYTES:
        raise http_error(
            413, "PKG-SIZE-001", "ies.diag.pkg.too_large",
            reason="package_too_large", max_bytes=package_ops.MAX_PACKAGE_BYTES,
        )
    proposal = package_ops.propose_import_case(db, user, file_bytes=data)
    return {"proposal": _proposal_to_dict(proposal)}


class PluginCompatibilityUpgradeRequest(BaseModel):
    """项目插件实例升级请求体（可选按 instance_key 列表逐项升级）。"""

    model_config = ConfigDict(extra="forbid")

    target_keys: list[str] | None = Field(default=None)


def _job_runner_from_request(request: Request) -> Any | None:
    bootstrap = getattr(request.app.state, "bootstrap_context", None)
    return getattr(bootstrap, "job_runner_client", None) if bootstrap is not None else None


@router.get("/{project_id}/plugin-compatibility", summary="检查项目插件实例与本地插件的兼容性")
def get_project_plugin_compatibility_endpoint(
    project_id: int,
    db: Annotated[Session, Depends(get_request_db)],
    user: CurrentUser,
) -> dict:
    """进入项目时比对项目全部可编辑插件实例与本地已安装插件版本。"""
    project_ops.ensure_access(db, user, project_id, "view")
    return ecosystem_app.assess_project_plugin_compatibility(
        db,
        project_id=project_id,
        user_id=user.id,
    )


@router.post("/{project_id}/plugin-compatibility/upgrade", summary="升级项目内兼容/带迁移脚本的插件实例")
def upgrade_project_plugin_compatibility_endpoint(
    project_id: int,
    request: Request,
    db: Annotated[Session, Depends(get_request_db)],
    user: CurrentUser,
    payload: PluginCompatibilityUpgradeRequest | None = None,
) -> dict:
    """对项目内选定（或全部可升级）的插件实例执行版本迁移。"""
    project_ops.ensure_access(db, user, project_id, "edit")
    return ecosystem_app.upgrade_project_plugin_instances(
        db,
        project_id=project_id,
        actor_user_id=user.id,
        user_id_for_enablement=user.id,
        target_keys=payload.target_keys if payload is not None else None,
        job_runner_client=_job_runner_from_request(request),
        require_active_project=True,
        commit=True,
    )


@router.post("/import/{proposal_id}/confirm", status_code=201, summary="确认导入提案")
def confirm_import_endpoint(
    proposal_id: int,
    request: Request,
    db: Annotated[Session, Depends(get_request_db)],
    user: CurrentUser,
) -> dict:
    """确认导入: 创建新项目身份(导入者即所有者), 自动升级官方插件实例并返回非官方兼容检查清单。"""
    return package_ops.confirm_import_case_result(
        db,
        user,
        proposal_id=proposal_id,
        job_runner_client=_job_runner_from_request(request),
    )


def _proposal_to_dict(proposal) -> dict:
    """导入提案序列化(API 展示; 提案为 package 域记录时时间为 ISO 字符串)。

    project_id 缺席语义: 确认前为 null(提案阶段不创建普通项目); 确认成功后
    为新项目 id。
    """
    created_at = proposal.created_at
    if created_at is not None and hasattr(created_at, "isoformat"):
        created_at = created_at.isoformat()
    return {
        "id": proposal.id,
        "project_id": proposal.project_id,
        "proposer_id": proposal.proposer_id,
        "status": proposal.status,
        "source_object_id": proposal.source_object_id,
        "review_summary": proposal.review_summary,
        "review_errors": proposal.review_errors,
        "created_at": created_at,
    }
