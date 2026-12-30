"""项目包传输编排用例(application/packages): 导出/导入/Excel 报告。

跨域编排（project/dataset/tasks/results/configuration/storage/audit）归属本层；
package 域仅保留包格式解析纯函数、下载授权签名、常量与行持久化。
"""

from __future__ import annotations

import copy
import io
import json
import re
import zipfile
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

from openpyxl import Workbook
from openpyxl.cell import WriteOnlyCell
from openpyxl.styles import Font
from sqlalchemy.orm import Session

from iesplan import __version__
from iesplan import audit as audit_domain
from iesplan import configuration as configuration_domain
from iesplan import dataset as dataset_domain
from iesplan import project as project_domain
from iesplan import results as results_domain
from iesplan import tasks as tasks_domain
from iesplan.application.configuration import (
    get_effective_finance_config as _get_effective_finance_config,
)
from iesplan.application.configuration import (
    get_finance_overrides as _get_finance_overrides,
)
from iesplan.application.configuration import (
    get_planning_config as _get_planning_config,
)
from iesplan.application.configuration import (
    publish_accepted_finance_state as _publish_accepted_finance_state,
)
from iesplan.application.datasets import (
    MAX_CONVERSION_NOTE_LENGTH,
    validate_conversion_note,
)
from iesplan.application.packages.archive import ArchiveBuilder, ArchiveContent
from iesplan.application.packages.report_series import (
    append_plain_row as _append_row,
)
from iesplan.application.packages.report_series import (
    excel_plain_cell as _excel_cell,
)
from iesplan.application.packages.report_series import write_hourly_sheets
from iesplan.application.projects import (
    ensure_access,
)
from iesplan.application.projects import (
    load_content_object as _load_content_object,
)
from iesplan.application.projects import (
    store_content_object as _store_content_object,
)
from iesplan.application.results import evidence_content as read_evidence_content
from iesplan.computation import (
    extract_calc_config_dataset_ids,
    parse_calculation_config_json,
    remap_calc_config_dataset_ids,
)
from iesplan.core.content import Content
from iesplan.core.contracts import (
    PlanningConfig,
    PlanningConfigError,
    ProjectBaseline,
    ProjectBaselineError,
)
from iesplan.core.diagnostics import SEVERITY_ERROR
from iesplan.core.errors import (
    AppError,
    ConflictError,
    ForbiddenError,
    NotFoundError,
    http_error,
)
from iesplan.core.jsonutil import jsonable
from iesplan.core.yamlmini import dump as yaml_dump
from iesplan.core.yamlmini import load as yaml_load
from iesplan.finance import (
    EffectiveFinanceConfig,
    FinanceOverrides,
    FinanceProfile,
    FinanceTripletError,
    merge_effective,
)
from iesplan.identity.contracts import UserRecord
from iesplan.migrations import (
    PENDING_RELEASE_VERSION,
    PackageMigrationError,
    has_unreleased_migrations,
    plan_package_import_migrations,
    run_package_import_migrations,
)
from iesplan.package import (
    PACKAGE_FORMAT_VERSION,
    PACKAGE_MEDIA_TYPE,
    ImportValidationError,
    PackageExport,
)
from iesplan.package import create_proposal as _create_proposal
from iesplan.package import get_proposal as _get_proposal
from iesplan.package import (
    media_file_kind as _media_file_kind,
)
from iesplan.package import parse_package as _parse_package
from iesplan.package import set_proposal_review as _set_proposal_review
from iesplan.package.contracts import ImportProposalRecord
from iesplan.planning.contracts import validate_planning_domain
from iesplan.project import (
    referenced_dataset_version_ids as _referenced_dataset_version_ids,
)
from iesplan.project.contracts import DraftRecord, ProjectRecord, ProjectVersionRecord
from iesplan.storage import attach, get_object, get_object_content, object_info, put_content, put_object

#: 审计动作常量唯一所有者为 ``iesplan.audit`` 域门面(下文经 ``audit_domain``
#: 引用, 本层不复制)。


def _audit_entry(
    db: Session,
    actor_id: int | None,
    action: str,
    entity_type: str,
    entity_id: int,
    *,
    revision: int | None = None,
    result: dict | None = None,
    extra: dict | None = None,
) -> None:
    """经 audit 域门面追加不可变审计行(与业务写入同事务,只 INSERT)。"""
    audit_domain.append_entry(
        db,
        actor_id=actor_id,
        action=action,
        entity_type=entity_type,
        entity_id=entity_id,
        revision=revision,
        result=result,
        extra=extra,
    )


def _collect_datasets(db: Session, dataset_version_ids: list[int]) -> list[dict]:
    """收集数据集版本(元数据 + 文件对象内容), 供打包使用。

    返回 [{"dataset": DatasetRecord, "version": DatasetVersionRecord,
            "files": [{"file": DatasetFileRecord, "obj": dict(元数据), "content": bytes}]}],
    经 dataset 域公开门面读取, 不直接访问数据集表。
    """
    out: list[dict] = []
    for dvid in dict.fromkeys(int(i) for i in dataset_version_ids):
        version = dataset_domain.get_version(db, dvid)
        if version is None:
            continue
        dataset = dataset_domain.get_dataset(db, version.dataset_id)
        files: list[dict] = []
        for f in dataset_domain.list_files(db, version.id):
            try:
                obj = object_info(db, f.object_id)
            except NotFoundError:
                continue
            files.append({"file": f, "obj": obj, "content": get_object_content(db, obj["id"])})
        out.append({"dataset": dataset, "version": version, "files": files})
    return out


def _collect_evidence(db: Session, project_id: int) -> list[dict]:
    """收集项目历史结果证据引用(经任务归属项目，domain-model §快照、任务和结果)。

    任务与快照经 tasks 域公开门面读取, 不直接访问任务表。
    """
    packages = results_domain.list_evidence_for_tasks(db, tasks_domain.list_task_ids(db, project_id))
    post_solve_packages = results_domain.list_post_solve_evidence_for_project(db, project_id)
    seen_ids: set[int] = set()
    all_packages = []
    for pkg in (*packages, *post_solve_packages):
        if pkg.id not in seen_ids:
            seen_ids.add(pkg.id)
            all_packages.append(pkg)
    out: list[dict] = []
    for pkg in all_packages:
        task = tasks_domain.get_task(db, pkg.task_id) if pkg.task_id is not None else None
        snapshot = tasks_domain.get_snapshot(db, pkg.calc_snapshot_id) if pkg.calc_snapshot_id else None
        index = results_domain.list_package_index(db, pkg.id)
        content: Content | None = None
        obj: dict | None = None
        try:
            obj = object_info(db, pkg.object_id)
            content = get_object_content(db, obj["id"])
        except NotFoundError:
            pass
        out.append(
            {
                "package": pkg,
                "task": task,
                "snapshot": snapshot,
                "index": index,
                "object": obj,
                "content": content,
            }
        )
    return out


def _expand_dataset_version_closure(
    db: Session,
    project_id: int,
    seed_version_ids: list[int],
) -> list[int]:
    """扩展导出数据集版本至完整上游依赖闭包：

    1. 已纳入数据集当前 ``generator_recipe`` 传递引用的上游数据集最新版本；
    2. 已纳入数据集版本 ``provenance.generator_generation.upstream_versions`` 传递引用的精确历史版本。
    """
    seen_vids: set[int] = set()
    ordered_vids: list[int] = []
    queue: list[int] = []

    def _enqueue_vid(vid: int) -> None:
        if vid not in seen_vids:
            seen_vids.add(vid)
            ordered_vids.append(vid)
            queue.append(vid)

    for raw_vid in seed_version_ids:
        _enqueue_vid(int(raw_vid))

    expanded_recipe_datasets: set[int] = set()
    while queue:
        vid = queue.pop(0)
        ver = dataset_domain.get_version(db, vid)
        if ver is None:
            continue
        # 1) 历史生成溯源精确上游版本闭包
        prov = ver.provenance
        if isinstance(prov, Mapping):
            gen = prov.get("generator_generation")
            if isinstance(gen, Mapping):
                up_vers = gen.get("upstream_versions")
                if isinstance(up_vers, Mapping):
                    for raw_up_vid in up_vers.values():
                        _enqueue_vid(int(raw_up_vid))
        # 2) 当前生成器最新物化版本及其配方上游最新版本闭包
        if ver.dataset_id not in expanded_recipe_datasets:
            expanded_recipe_datasets.add(ver.dataset_id)
            ds = dataset_domain.get_dataset(db, ver.dataset_id)
            if ds is not None and ds.project_id == project_id and ds.generator_recipe is not None:
                ds_latest = dataset_domain.get_latest_version(db, ds.id)
                if ds_latest is not None:
                    _enqueue_vid(ds_latest.id)
                for up_ds_id in dataset_domain.referenced_dataset_ids_from_recipe(ds.generator_recipe):
                    up_latest = dataset_domain.get_latest_version(db, up_ds_id)
                    if up_latest is not None:
                        _enqueue_vid(up_latest.id)

    return ordered_vids


def _build_package_zip(
    db: Session,
    project: ProjectRecord,
    draft: DraftRecord,
    draft_content: dict,
) -> tuple[ArchiveContent, dict]:
    """组装项目包内容引用与清单(流式写入; 不含账号/权限/会话/密钥)。

    版本经 project 域公开门面按 version_no 升序读取, 不直接访问版本表。
    """
    # 导出前门禁：要求项目内无尚未生成或待重新生成的数据生成器数据集
    active_datasets = [
        ds
        for ds in dataset_domain.list_datasets(db, project.id)
        if ds.project_id == project.id and ds.status != "deprecated"
    ]
    if any(ds.generator_recipe is not None for ds in active_datasets):
        latest_map = {
            ds.id: dataset_domain.get_latest_version(db, ds.id) for ds in active_datasets
        }
        staleness = dataset_domain.compute_dataset_staleness(active_datasets, latest_map)
        stale_ids = [
            ds.id
            for ds in active_datasets
            if staleness.get(ds.id) in ("not_generated", "stale")
        ]
        if stale_ids:
            raise ConflictError(
                "项目存在尚未生成或待重新生成的数据生成器数据集，请先执行整体重新生成后再导出项目包",
                params={"project_id": project.id, "stale_dataset_ids": stale_ids},
            )

    versions = sorted(project_domain.list_versions(db, project.id), key=lambda v: v.version_no)

    # 数据集版本 id 全集: 草稿/历史版本设备引用(含时变电价数据集) + 证据快照 + 两类生成器上游闭包
    dataset_ids: list[int] = list(_referenced_dataset_version_ids(draft_content))
    version_contents: dict[int, dict] = {}
    for version in versions:
        content = _load_content_object(db, version.content_object_id)
        version_contents[version.version_no] = content
        dataset_ids.extend(_referenced_dataset_version_ids(content))
    if dataset_ids:
        existing_vids = {
            v.id for v in dataset_domain.list_versions_by_ids(db, sorted(set(dataset_ids)))
        }
        missing_vids = sorted(set(dataset_ids) - existing_vids)
        if missing_vids:
            raise http_error(
                400,
                "PROJ-EXP-002",
                "ies.msg.err.generic",
                detail=(
                    "设备引用的数据集版本缺失，无法导出完整项目包: "
                    + ", ".join(str(v) for v in missing_vids)
                ),
                project_id=project.id,
                missing_dataset_version_ids=missing_vids,
            )
    evidence_list = _collect_evidence(db, project.id)
    for item in evidence_list:
        snapshot = item["snapshot"]
        if snapshot is not None:
            dataset_ids.extend(int(i) for i in (snapshot.dataset_version_ids or []))
    calculation = configuration_domain.get_latest_calculation_config(db, project.id)
    if calculation is not None:
        active_dataset_ids = {ds.id for ds in active_datasets}
        for ds_id in extract_calc_config_dataset_ids(calculation.content):
            if ds_id not in active_dataset_ids:
                continue
            latest_ver = dataset_domain.get_latest_version(db, ds_id)
            if latest_ver is not None:
                dataset_ids.append(latest_ver.id)
    dataset_ids = _expand_dataset_version_closure(db, project.id, dataset_ids)
    dataset_list = _collect_datasets(db, dataset_ids)

    objects_manifest: list[dict[str, Any]] = []
    files_meta: dict[str, Any] = {
        "draft": {"revision": draft.revision},
        "versions": [],
        "datasets": [],
        "evidence": [],
        "configs": {},
    }

    def _add(path: str, data: Content | bytes, media_type: str) -> None:
        """写入 zip 条目并登记对象清单(路径/大小/类型, 不登记内容摘要)。"""
        size = len(data) if isinstance(data, bytes) else data.size_bytes
        objects_manifest.append({"path": path, "size_bytes": size, "media_type": media_type})

    archive = ArchiveBuilder()
    with archive as zf:
        # 项目元数据(不导出所有者/创建者等账号信息)
        project_meta = {
            "id": project.id,
            "name": project.name,
            "description": project.description,
            "status": project.status,
            "currency": project.currency,
            "region": project.region,
            "project_baseline": {
                "resolution": project.baseline_resolution,
                "start_year": project.baseline_start_year,
                "operation_years": project.baseline_operation_years,
                "scenario_mode": project.baseline_scenario_mode,
            },
            "schema_version": project.schema_version,
            "created_at": project.created_at,
        }
        project_json = json.dumps(jsonable(project_meta), ensure_ascii=False, indent=2).encode()
        _add("project.json", project_json, "application/json")
        zf.writestr("project.json", project_json)

        # 当前草稿
        draft_json = json.dumps(
            {"revision": draft.revision, "content": draft_content},
            ensure_ascii=False,
            indent=2,
        ).encode()
        _add("draft.json", draft_json, "application/json")
        zf.writestr("draft.json", draft_json)

        # 当前生效财务三件套/规划配置(0.6.5 条目 1-2): 仅导出当前生效
        # 快照为四个 YAML(finance_profile.yaml / finance_overrides.yaml /
        # effective_finance.yaml / planning_config.yaml; revision 追加历史属
        # 服务端状态, 不入包)。经配置服务按精确指针读取(2.6: 不做本地内容
        # 重算比对)。Profile/Overrides 为 authoring 输入, Effective 为合并器
        # 产物, 导入时从精确来源重新合并(finance-yaml.md)。
        configs_meta: dict[str, str] = {}
        if project.finance_profile_id is not None:
            profile_row = configuration_domain.get_profile_row(db, project.finance_profile_id)
            if profile_row is None:
                raise AppError(
                    "项目 FinanceProfile 指针损坏",
                    code="PROJ-FIN-003",
                    params={"project_id": project.id},
                )
            # 精确恢复(禁止 latest 猜测漂移)
            profile = FinanceProfile.from_dict(profile_row.content)
            profile_raw = yaml_dump(profile.to_dict()).encode("utf-8")
            _add("finance_profile.yaml", profile_raw, "application/yaml")
            zf.writestr("finance_profile.yaml", profile_raw)
            configs_meta["finance_profile"] = "finance_profile.yaml"
            # Overrides: 无覆盖时导出显式空覆盖文档
            overrides, _ = _get_finance_overrides(db, project.id)
            if overrides is None:
                empty = FinanceOverrides.empty_for_profile(profile)
                overrides = empty
            overrides_raw = yaml_dump(overrides.to_dict()).encode("utf-8")
            _add("finance_overrides.yaml", overrides_raw, "application/yaml")
            zf.writestr("finance_overrides.yaml", overrides_raw)
            configs_meta["finance_overrides"] = "finance_overrides.yaml"
            effective, _, _ = _get_effective_finance_config(db, project.id)
            effective_raw = yaml_dump(effective.to_dict()).encode("utf-8")
            _add("effective_finance.yaml", effective_raw, "application/yaml")
            zf.writestr("effective_finance.yaml", effective_raw)
            configs_meta["effective_finance"] = "effective_finance.yaml"
        if project.planning_revision is not None:
            planning, _, _ = _get_planning_config(db, project.id)
            planning_raw = yaml_dump(planning.to_dict()).encode("utf-8")
            _add("planning_config.yaml", planning_raw, "application/yaml")
            zf.writestr("planning_config.yaml", planning_raw)
            configs_meta["planning_config"] = "planning_config.yaml"
        if calculation is not None:
            path = "calculation_config.json"
            calculation_raw = json.dumps(calculation.content, ensure_ascii=False, indent=2).encode("utf-8")
            _add(path, calculation_raw, "application/json")
            zf.writestr(path, calculation_raw)
            configs_meta["calculation_config"] = path
        if configs_meta:
            files_meta["configs"] = configs_meta

        # 项目版本(不可变, 版本内容 + 版本元数据; 不含创建者账号)
        for version in versions:
            path = f"versions/{version.version_no:04d}.json"
            version_doc = {
                "version": {
                    "version_no": version.version_no,
                    "name": version.name,
                    "description": version.description,
                    "reason": version.reason,
                    "project_baseline": {
                        "resolution": version.baseline_resolution,
                        "start_year": version.baseline_start_year,
                        "operation_years": version.baseline_operation_years,
                        "scenario_mode": version.baseline_scenario_mode,
                    },
                    "currency": version.currency,
                    "region": version.region,
                    "schema_version": version.schema_version,
                    "created_at": version.created_at,
                    "source_draft_revision": version.source_draft_revision,
                },
                "content": version_contents.get(version.version_no, {}),
            }
            raw = json.dumps(jsonable(version_doc), ensure_ascii=False, indent=2).encode()
            _add(path, raw, "application/json")
            zf.writestr(path, raw)
            files_meta["versions"].append(path)

        # 数据集版本与溯源(数据本体 + 元数据 + 溯源/许可证/质量报告;
        # 2.0: 每个数据版本独立目录, 元数据不再按数据集共用)
        for item in dataset_list:
            dataset = item["dataset"]
            version = item["version"]
            if dataset is None:
                continue
            base = f"datasets/{dataset.id}/v{version.version_no}"
            meta_doc = {
                "dataset_id": dataset.id,
                "dataset_version_id": version.id,
                "dataset": {
                    "name": dataset.name,
                    "description": dataset.description,
                    "status": dataset.status,
                    "default_license": dataset.default_license,
                    **(
                        {"generator_recipe": dataset.generator_recipe}
                        if dataset.generator_recipe is not None
                        else {}
                    ),
                },
                "version": {
                    "version_no": version.version_no,
                    "resolution": version.resolution,
                    "fields": version.fields,
                    "units": version.units,
                    "quality_report": version.quality_report,
                    "provenance": version.provenance,
                    "license": version.license,
                    "created_at": version.created_at,
                    "created_reason": version.created_reason,
                },
                "files": [
                    {
                        "file_kind": item["file"].file_kind,
                        "format": item["file"].format,
                        "row_count": item["file"].row_count,
                        "size_bytes": item["file"].size_bytes,
                        "media_type": item["obj"]["media_type"],
                    }
                    for item in item["files"]
                ],
            }
            meta_raw = json.dumps(jsonable(meta_doc), ensure_ascii=False, indent=2).encode()
            meta_path = f"{base}/dataset.json"
            _add(meta_path, meta_raw, "application/json")
            zf.writestr(meta_path, meta_raw)
            files_meta["datasets"].append(meta_path)
            for file_item in item["files"]:
                f, obj, content_bytes = file_item["file"], file_item["obj"], file_item["content"]
                ext = _media_file_kind(obj.get("media_type"))
                entry = f"{base}/{f.file_kind}.{ext}"
                _add(entry, content_bytes, obj.get("media_type") or "application/octet-stream")
                zf.writestr(entry, content_bytes)

        # 历史版本精确配置依赖(2.0 files.version_configs): 每个带引用块的
        # 版本快照其冻结 revision 行内容(只带包内版本所需, 不带无关历史/
        # 全库)。行缺失即 loudly 拒绝(指针损坏不静默); 当前工作状态组
        # (files.configs)不受影响, 缺席的依赖不建条目。
        version_configs_meta: dict[str, dict[str, str]] = {}
        for version in versions:
            content = version_contents.get(version.version_no, {})
            eff = content.get("effective_finance") or {}
            plan = content.get("planning_config") or {}
            if not eff and not plan:
                continue
            key = f"{version.version_no:04d}"
            dep_paths: dict[str, str] = {}
            if eff:
                prof_row = configuration_domain.get_profile(db, eff.get("profile_id"))
                ovr_row = configuration_domain.get_overrides_revision(
                    db, project.id, eff.get("overrides_revision")
                )
                eff_row = configuration_domain.get_effective_revision(
                    db, project.id, eff.get("revision")
                )
                if prof_row is None or ovr_row is None or eff_row is None:
                    raise AppError(
                        "版本冻结的财务依赖行缺失",
                        code="PROJ-FIN-003",
                        params={"project_id": project.id, "version_no": version.version_no},
                    )
                for fname, fcontent in (
                    ("finance_profile.yaml", prof_row.content),
                    ("finance_overrides.yaml", ovr_row.content),
                    ("effective_finance.yaml", eff_row.content),
                ):
                    path = f"version_configs/{key}/{fname}"
                    raw = yaml_dump(fcontent).encode("utf-8")
                    _add(path, raw, "application/yaml")
                    zf.writestr(path, raw)
                    dep_paths[fname.removesuffix(".yaml")] = path
            if plan:
                plan_row = configuration_domain.get_planning_revision(
                    db, project.id, plan.get("revision")
                )
                if plan_row is None:
                    raise AppError(
                        "版本冻结的规划配置行缺失",
                        code="PROJ-PLAN-004",
                        params={"project_id": project.id, "version_no": version.version_no},
                    )
                path = f"version_configs/{key}/planning_config.yaml"
                raw = yaml_dump(plan_row.content).encode("utf-8")
                _add(path, raw, "application/yaml")
                zf.writestr(path, raw)
                dep_paths["planning_config"] = path
            version_configs_meta[key] = dep_paths
        files_meta["version_configs"] = version_configs_meta

        # 历史结果证据引用(含密封计算与评价器输出; 不重新求解)
        written_evidence_paths: set[str] = set()
        for item in evidence_list:
            pkg = item["package"]
            task = item["task"]
            snapshot = item["snapshot"]
            base = f"evidence/{pkg.id}"
            evidence_doc = {
                "package": {
                    "id": pkg.id,
                    "status": pkg.status,
                    "evidence_kind": pkg.evidence_kind,
                    "created_at": pkg.created_at,
                },
                "task": {
                    "id": task.id if task else None,
                    "type": task.type if task else None,
                    "status": task.status if task else None,
                    "business_outcome": task.business_outcome if task else None,
                },
                "snapshot": {
                    "id": snapshot.id if snapshot else None,
                    "program_version": snapshot.program_version if snapshot else None,
                    "random_seed": snapshot.random_seed if snapshot else None,
                    "dataset_version_ids": (snapshot.dataset_version_ids if snapshot else []),
                    "canonical_assembly_text": (snapshot.canonical_assembly_text if snapshot else None),
                    "assembly_receipt": snapshot.assembly_receipt if snapshot else None,
                },
                "result_index": [
                    {
                        "id": r.id,
                        "is_latest": r.is_latest,
                        "created_at": r.created_at,
                    }
                    for r in item["index"]
                ],
            }
            evidence_raw = json.dumps(jsonable(evidence_doc), ensure_ascii=False, indent=2).encode()
            evidence_path = f"{base}.json"
            _add(evidence_path, evidence_raw, "application/json")
            zf.writestr(evidence_path, evidence_raw)
            files_meta["evidence"].append(evidence_path)
            written_evidence_paths.add(evidence_path)
            if item["content"] is not None:
                media = (
                    item["object"].get("media_type") if item["object"] else None
                ) or "application/octet-stream"
                ext = "json" if "json" in media else "bin"
                entry = f"{base}/result.{ext}"
                _add(entry, item["content"], media)
                zf.writestr(entry, item["content"])
                written_evidence_paths.add(entry)

        # 保留随项目包导入的历史证据来源（再次导出时不丢失 evidence 清单与对象）
        for imp_idx, imp in enumerate(draft_content.get("imported_evidence") or ()):
            if not isinstance(imp, Mapping):
                continue
            imp_objs = imp.get("objects")
            if not isinstance(imp_objs, list):
                continue
            valid_objs = [
                (str(obj_ref.get("path") or ""), obj_ref.get("object_id"))
                for obj_ref in imp_objs
                if isinstance(obj_ref, Mapping)
                and str(obj_ref.get("path") or "")
                and obj_ref.get("object_id") is not None
            ]
            if not valid_objs:
                continue
            needs_prefix = any(raw_path in written_evidence_paths for raw_path, _ in valid_objs)
            top_json_path: str | None = None
            for raw_path, oid in valid_objs:
                if needs_prefix:
                    # 整组统一加前缀，确保 manifest.files.evidence 与其子目录对象在多轮往返中保持前缀对齐
                    parts = raw_path.split("/", 1)
                    raw_path = (
                        f"evidence/imported_{imp_idx}_{parts[1]}"
                        if len(parts) == 2
                        else f"evidence/imported_{imp_idx}_{raw_path}"
                    )
                try:
                    info = object_info(db, int(oid))
                    content = get_object_content(db, info["id"])
                except NotFoundError:
                    continue
                media = info.get("media_type") or (
                    "application/json" if raw_path.endswith(".json") else "application/octet-stream"
                )
                _add(raw_path, content, media)
                zf.writestr(raw_path, content)
                written_evidence_paths.add(raw_path)
                if raw_path.endswith(".json") and raw_path.count("/") == 1:
                    top_json_path = raw_path
            if top_json_path is not None:
                files_meta["evidence"].append(top_json_path)

        # 清单最后写入(版本化清单: 格式版本/文件清单/对象清单)
        objects_manifest.sort(key=lambda e: e["path"])
        manifest: dict[str, Any] = {
            "format_version": PACKAGE_FORMAT_VERSION,
            "package_type": "project",
            "generated_at": datetime.now(UTC).isoformat(),
            "exporter": "pies",
            "exporter_version": __version__,
            **(
                {"exporter_migration_head": PENDING_RELEASE_VERSION}
                if has_unreleased_migrations()
                else {}
            ),
            "project": {k: v for k, v in project_meta.items() if k != "id"},
            "files": files_meta,
            "objects": objects_manifest,
        }
        manifest_raw = json.dumps(jsonable(manifest), ensure_ascii=False, indent=2).encode()
        zf.writestr("manifest.json", manifest_raw)
    return archive.content(), manifest


def export_package(db: Session, user: UserRecord, project_id: int) -> PackageExport:
    """导出完整项目包(仅所有者，架构宪法 §12/domain-model §对象生命周期)。

    流程: 权限校验 → 组装 zip(模型/配置/草稿/版本/数据集版本与溯源/历史结果
    证据引用) → 对象存储对象登记 →
    业务引用 + 审计 → 短期单对象下载授权。

    包内不含: 账号/权限与查看者名单/会话/全局系统配置/部署环境密钥。
    """
    ensure_access(db, user, project_id, "export_package")
    project = project_domain.require_project(db, project_id)
    draft = project_domain.require_current_draft(db, project)
    draft_content = _load_content_object(db, draft.content_object_id)
    archive, manifest = _build_package_zip(db, project, draft, draft_content)

    obj = put_content(
        db,
        archive,
        PACKAGE_MEDIA_TYPE,
        source_category="project_package",
    )
    attach(
        db,
        obj.id,
        "export_package",
        project.id,
        ref_entity_type="projects",
        purpose="项目包导出对象(23.2 保留)",
    )
    # ObjectHandle → 元数据 dict(公开门面统一形状)
    obj_info = object_info(db, obj.id)

    _audit_entry(
        db,
        user.id,
        audit_domain.AUDIT_PROJECT_EXPORTED,
        "project",
        project.id,
        revision=draft.revision,
        result={"kind": "package", "package_object_id": obj.id, "size_bytes": obj.size_bytes},
        extra={"file_name": f"project-package-{project.id}.zip"},
    )
    return PackageExport(
        object_id=obj.id,
        oid=obj_info["oid"],
        size_bytes=obj_info["size_bytes"],
        media_type=obj_info["media_type"],
        file_name=f"project-package-{project.id}.zip",
        manifest=manifest,
    )


def _unique_project_name(db: Session, base: str) -> str:
    """项目名称去重: 已存在同名项目时追加 " (导入 n)" 后缀(不静默覆盖)。

    经 project 域公开门面判定重名, 不直接访问项目表。
    """
    candidate = base
    index = 2
    while project_domain.project_name_exists(db, candidate):
        candidate = f"{base} (导入 {index})"
        index += 1
    return candidate


# ---------------------------------------------------------------------------
# 包内配置解析(财务三件套/规划配置; 归属 application.packages.transfers)
# ---------------------------------------------------------------------------
#
# 强类型财务/规划解析依赖 iesplan.finance 与 iesplan.planning.contracts,
# 不得下沉 package 域(域源码纯度门禁); 本函数行为与原 package 域实现一致。


def parse_config_files(
    entries: dict[str, bytes],
    manifest: dict,
    *,
    allow_legacy_migration: bool = False,
) -> dict:
    """解析包内财务、规划和可选计算配置，严格校验公开契约。

    返回 {"profile": FinanceProfile, "overrides": FinanceOverrides,
          "effective": EffectiveFinanceConfig, "planning": PlanningConfig,
          "calculation": CalculationConfig};
    包未携带配置时返回 {}(导入后项目无配置, 不静默默认)。

    校验(任一失败 → ImportValidationError, 拒绝整个导入):
    - files.configs 声明的路径必须存在且为合法安全 YAML(yamlmini 子集);
    - 三件套必须齐全(Profile + Overrides + Effective 一并导入, 缺一拒绝);
    - 内容严格恢复(FinanceProfile/FinanceOverrides/EffectiveFinanceConfig/
      PlanningConfig.from_dict: 拒未知/缺失字段);
    - Overrides 对 Profile 结构与合并校验(profile_ref 精确匹配、稀疏覆写
      财税参数或新增项目专属科目/公式后与 Profile 合并仍满足财务领域契约);
    - Effective 的 profile_id 必须等于组内 Profile 稳定 id(来源一致),
      且其内容必须等于精确来源合并结果(公开 merge_effective 确定);
    对象字节完整性由 _parse_package 的对象清单一一对应 + 大小校验承担
    (外部包入口边界); 领域层不做本地内容重算比对(2.6)。
    """
    files_meta = manifest.get("files") or {}
    configs_meta = files_meta.get("configs") or {}
    if not configs_meta:
        return {}
    if not isinstance(configs_meta, dict):
        raise ImportValidationError(["清单 files.configs 结构非法(期望映射)"])
    reasons: list[str] = []

    profile_path = configs_meta.get("finance_profile")
    overrides_path = configs_meta.get("finance_overrides")
    effective_path = configs_meta.get("effective_finance")
    planning_path = configs_meta.get("planning_config")
    required = {
        "finance_profile": profile_path,
        "finance_overrides": overrides_path,
        "effective_finance": effective_path,
    }
    if planning_path is not None or any(field in configs_meta for field in required):
        for field, path in required.items():
            if path is None:
                reasons.append(f"清单 files.configs 缺少 {field} 条目")
    if planning_path is not None and profile_path is None:
        reasons.append("包内携带规划配置但缺少财务三件套(规划必须引用已生成的有效财务快照)")
    if reasons:
        raise ImportValidationError(reasons)

    group = _parse_triplet_group(
        entries,
        profile_path,
        overrides_path,
        effective_path,
        planning_path,
        label="包内",
        allow_legacy_migration=allow_legacy_migration,
    )
    if "calculation_config" in configs_meta:
        path = configs_meta["calculation_config"]
        if not isinstance(path, str) or path not in entries:
            raise ImportValidationError(["清单 files.configs.calculation_config 指向的包内文件缺失"])
        try:
            group["calculation"] = parse_calculation_config_json(entries[path])
        except (ValueError, TypeError) as exc:
            raise ImportValidationError([f"包内计算配置 {path} 无效: {exc}"]) from exc
    if "effective" in group and "profile" in group:
        if group["effective"].profile_id != group["profile"].profile_id:
            raise ImportValidationError(["包内 Effective 与 Profile 来源不一致"])
        # 外部输入核心财务约束: 包内 Effective 必须等于精确来源合并结果。
        expected = merge_effective(group["profile"], group.get("overrides"))
        if expected.to_dict() != group["effective"].to_dict():
            raise ImportValidationError(["包内 Effective 与来源合并结果不一致"])
    return group


def _parse_triplet_group(
    entries: dict[str, bytes],
    profile_path: str | None,
    overrides_path: str | None,
    effective_path: str | None,
    planning_path: str | None,
    *,
    label: str,
    allow_legacy_migration: bool = False,
) -> dict:
    """解析一组财务三件套/规划配置(同一正式解析器, 当前组与历史组共用)。

    缺失路径、YAML 解码失败、正式 from_dict/领域校验失败一律记入原因并
    ImportValidationError; 返回 typed 对象映射(缺席键不出现)。
    """
    reasons: list[str] = []

    def _load_yaml(package_field: str, path: str | None) -> dict:
        if not isinstance(path, str) or path not in entries:
            raise ImportValidationError([f"{label} {package_field} 指向的包内文件缺失: {path}"])
        try:
            doc = yaml_load(entries[path].decode("utf-8"))
        except Exception as exc:
            raise ImportValidationError([f"{label} {path} 无法解析为安全 YAML: {exc}"]) from exc
        if not isinstance(doc, dict):
            raise ImportValidationError([f"{label} {path} 结构非法(期望对象)"])
        return doc

    profile: FinanceProfile | None = None
    overrides: FinanceOverrides | None = None
    effective: EffectiveFinanceConfig | None = None
    if profile_path is not None:
        try:
            profile = FinanceProfile.from_dict(_load_yaml("finance_profile", profile_path))
        except FinanceTripletError as exc:
            reasons.append(f"{label} FinanceProfile 非法: {exc}")
    if overrides_path is not None:
        try:
            overrides = FinanceOverrides.from_dict(
                _load_yaml("finance_overrides", overrides_path), profile=profile
            )
        except FinanceTripletError as exc:
            reasons.append(f"{label} FinanceOverrides 非法: {exc}")
    if effective_path is not None:
        try:
            effective = EffectiveFinanceConfig.from_dict(_load_yaml("effective_finance", effective_path))
        except FinanceTripletError as exc:
            reasons.append(f"{label} EffectiveFinanceConfig 非法: {exc}")

    planning: PlanningConfig | None = None
    planning_deferred = False
    if planning_path is not None:
        planning_doc = _load_yaml("planning_config", planning_path)
        try:
            planning = PlanningConfig.from_dict(planning_doc)
        except PlanningConfigError as exc:
            if not allow_legacy_migration:
                reasons.append(f"{label}规划配置非法: {exc}")
            else:
                planning_deferred = True
        else:
            for d in validate_planning_domain(planning):
                reasons.append(f"{label}规划配置领域校验失败: {d.params.get('detail') or d.code}")
            if effective is not None:
                from iesplan.assembly import check_amount_relations

                amount_diags = []
                check_amount_relations(planning.to_dict(), effective, amount_diags)
                reasons.extend(
                    f"{label}金额关系 {d.location.get('field')}: {d.params.get('detail')}"
                    for d in amount_diags
                )
    if reasons:
        raise ImportValidationError(reasons)
    result: dict = {}
    if profile is not None:
        result["profile"] = profile
    if overrides is not None:
        result["overrides"] = overrides
    if effective is not None:
        result["effective"] = effective
    if planning is not None:
        result["planning"] = planning
    if planning_deferred:
        result["planning_deferred"] = True
    return result


def _package_content_docs(entries: dict[str, bytes], manifest: dict) -> list[tuple[str, dict]]:
    """包内草稿与全部历史版本的内容文档(边界校验消费; 形状/解码非法即拒绝导入)。"""
    files_meta = manifest["files"]
    docs: list[tuple[str, dict]] = []

    def _content_of(raw: bytes, label: str) -> dict:
        try:
            doc = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise ImportValidationError([f"{label}无法解析"]) from exc
        if not isinstance(doc, dict):
            raise ImportValidationError([f"{label}结构非法(期望对象)"])
        content = doc.get("content")
        if content is None:
            return {}
        if not isinstance(content, dict):
            raise ImportValidationError([f"{label}内容结构非法(期望对象)"])
        return content

    if "draft.json" in entries:
        label = "包内草稿文件"
        docs.append((label, _content_of(entries["draft.json"], label)))
    for version_path in files_meta.get("versions") or []:
        if version_path not in entries:
            continue
        label = f"包内版本文件 {version_path}"
        docs.append((label, _content_of(entries[version_path], label)))
    return docs


def _check_content_structures(docs: list[tuple[str, dict]]) -> None:
    """内容文档消费结构校验(上传入口, 先于其他内容消费者)。"""
    reasons: list[str] = []
    for label, content in docs:
        _check_model_section(content, label, reasons)
    if reasons:
        raise ImportValidationError(reasons)


def _check_model_section(content: dict, label: str, reasons: list[str]) -> None:
    """内容 ``model`` 节形状与 1.9.0 自包含设备节点契约校验（上传边界）。"""
    from iesplan.devices import is_valid_id, parse_device_model_v2

    if "project_models" in content:
        reasons.append(f"{label}包含已退役的 project_models 节")
    if "model" not in content:
        reasons.append(f"{label}内容缺 model 节")
        return
    model = content["model"]
    if not isinstance(model, dict):
        reasons.append(f"{label}的 model 节结构非法(期望对象)")
        return
    for key in ("devices", "connections"):
        if key not in model:
            reasons.append(f"{label}的 model 节缺 {key}")
        elif not isinstance(model[key], list):
            reasons.append(f"{label}的 model.{key} 结构非法(期望列表)")
        elif key == "devices":
            for idx, entry in enumerate(model[key]):
                if not isinstance(entry, dict):
                    reasons.append(f"{label}的 model.{key} 条目结构非法(期望对象)")
                    continue
                if "device_type" in entry or "definition" in entry:
                    reasons.append(f"{label}的设备[{idx}] 包含已退役字段 device_type/definition")
                    continue
                if entry.get("asset_origin") not in ("existing", "new"):
                    reasons.append(
                        f"{label}的设备[{idx}] 缺少或非法 asset_origin（必须为 'existing' 或 'new'）"
                    )
                    continue
                raw_predef = entry.get("predefined_interfaces")
                if (
                    "predefined_interfaces" not in entry
                    or not isinstance(raw_predef, Mapping)
                    or any(not isinstance(v, Mapping) for v in raw_predef.values())
                ):
                    reasons.append(
                        f"{label}的设备[{idx}] 缺少或非法 predefined_interfaces（必须为映射）"
                    )
                    continue
                if (
                    "economics" in entry
                    and entry["economics"] is not None
                    and not isinstance(entry["economics"], Mapping)
                ):
                    reasons.append(f"{label}的设备[{idx}] economics 结构非法（期望映射）")
                    continue
                if (
                    "extensions" in entry
                    and entry["extensions"] is not None
                    and not isinstance(entry["extensions"], Mapping)
                ):
                    reasons.append(f"{label}的设备[{idx}] extensions 结构非法（期望映射）")
                    continue
                missing_inline = [
                    fld
                    for fld in ("properties", "interfaces", "equations")
                    if not isinstance(entry.get(fld), Mapping)
                ]
                if missing_inline:
                    reasons.append(
                        f"{label}的设备[{idx}] 缺少自包含内联字段 {', '.join(missing_inline)}"
                    )
                    continue
                raw_proto_id = (
                    (entry.get("source_prototype") or {}).get("id")
                    if isinstance(entry.get("source_prototype"), Mapping)
                    else None
                )
                proto_id = (
                    raw_proto_id
                    if isinstance(raw_proto_id, str) and is_valid_id(raw_proto_id)
                    else "pkg.device.inline"
                )
                raw_names = entry.get("names")
                names = (
                    {str(k): str(v) for k, v in raw_names.items() if str(v).strip()}
                    if isinstance(raw_names, Mapping)
                    else {}
                )
                if not names:
                    names = {"en-US": str(entry.get("name") or f"device_{idx}")}
                synth: dict[str, Any] = {
                    "schema": "ies.device-model",
                    "schema_version": "1.0.0",
                    "device": {
                        "id": proto_id,
                        "names": names,
                        "category": "conversion",
                        "tier": "generic",
                    },
                    "asset_origin": entry["asset_origin"],
                    "properties": entry["properties"],
                    "interfaces": entry["interfaces"],
                    "equations": entry["equations"],
                }
                if isinstance(entry.get("extensions"), Mapping):
                    synth["extensions"] = entry["extensions"]
                parsed = parse_device_model_v2(synth, file=f"{label}#devices[{idx}]")
                if not parsed.ok:
                    detail = "; ".join(
                        str(d.params.get("detail") or d.code) for d in parsed.diagnostics[:3]
                    )
                    reasons.append(f"{label}的设备[{idx}] 自包含结构/方程非法: {detail}")
        else:
            for entry in model[key]:
                if not isinstance(entry, dict):
                    reasons.append(f"{label}的 model.{key} 条目结构非法(期望对象)")


def _check_package_step_relations(
    planning: PlanningConfig | None,
    content: dict,
    *,
    label: str,
) -> None:
    """外部包上传边界：按自包含节点派生描述核对逐步端口引用。"""
    if planning is None or not any(
        constraint.type == "step_relation" for constraint in planning.constraints.values()
    ):
        return

    from iesplan.assembly import check_step_relations, device_instance_refs
    from iesplan.devices import document_from_assembly_node

    model = content.get("model") or {}
    devices = model.get("devices") or []
    instance_refs = device_instance_refs(devices)
    if len(set(instance_refs)) != len(instance_refs):
        raise ImportValidationError([f"{label}设备实例键重复，无法核对逐步引用"])
    instances: dict[str, Any] = {}
    registry: dict[str, Any] = {}
    for inst, device in zip(instance_refs, devices, strict=True):
        entry: dict[str, Any] = {
            "asset_origin": device.get("asset_origin"),
            "properties": device.get("properties") or {},
            "interfaces": device.get("interfaces") or {},
            "equations": device.get("equations") or {},
            "predefined_interfaces": device.get("predefined_interfaces") or {},
        }
        if isinstance(device.get("economics"), Mapping):
            entry["economics"] = dict(device["economics"])
        instances[inst] = entry
        try:
            registry[inst] = document_from_assembly_node(inst, device)
        except Exception as exc:
            raise ImportValidationError(
                [f"{label}设备节点 {inst} 结构无法解析: {exc}"]
            ) from exc

    diagnostics = []
    check_step_relations(planning.to_dict(), instances, registry, diagnostics)
    if diagnostics:
        raise ImportValidationError([
            f"{label}逐步技术约束 {d.location.get('field')}: "
            f"{d.params.get('reason')} ({d.params.get('detail') or d.params})"
            for d in diagnostics
        ])


def _legacy_pricing_refs(content: Mapping[str, Any]) -> list[str]:
    """提取旧版草稿/版本中 energy_tariffs.*.pricing.ref（供旧包导入提案核对引用闭包）。"""
    refs: list[str] = []
    model = content.get("model")
    if not isinstance(model, Mapping):
        return refs
    for dev in model.get("devices") or ():
        if not isinstance(dev, Mapping):
            continue
        econ = dev.get("economics")
        tariffs = econ.get("energy_tariffs") if isinstance(econ, Mapping) else None
        if not isinstance(tariffs, Mapping):
            continue
        for tariff in tariffs.values():
            if not isinstance(tariff, Mapping):
                continue
            pricing = tariff.get("pricing")
            if isinstance(pricing, Mapping) and pricing.get("kind") == "time_series":
                ref_val = pricing.get("ref")
                if isinstance(ref_val, str) and ref_val:
                    refs.append(ref_val)
    return refs


def _is_backfill_compatible_profile(old_doc: dict[str, Any], existing_doc: dict[str, Any]) -> bool:
    """判断既有已迁移 Profile 是否仅在可回填字段（usage / default_tax_categories）上扩展了旧包 Profile。"""
    normalized = copy.deepcopy(existing_doc)
    if "default_tax_categories" not in old_doc:
        normalized.pop("default_tax_categories", None)
    old_cats = old_doc.get("tax_categories")
    norm_cats = normalized.get("tax_categories")
    if isinstance(old_cats, dict) and isinstance(norm_cats, dict):
        for cid, entry in norm_cats.items():
            old_entry = old_cats.get(cid)
            if (
                isinstance(entry, dict)
                and isinstance(old_entry, dict)
                and entry.get("kind") == "operating"
                and entry.get("usage") == "general"
                and "usage" not in old_entry
            ):
                entry.pop("usage", None)
    return normalized == old_doc


def _check_version_dependencies(
    entries: dict[str, bytes],
    manifest: dict,
    baseline: ProjectBaseline,
    content_docs: list[tuple[str, dict]],
    calculation_config: Mapping[str, Any] | None = None,
    *,
    project_currency: str | None = None,
    allow_legacy_migration: bool = False,
) -> None:
    """2.0 历史依赖关系边界校验(上传入口一次校验, 任一失败 → 拒绝整个导入)。

    - 各历史版本基线合法且与项目基线一致(确认阶段不再重复校验);
    - 版本元数据按数据版本唯一: 同一数据集不同版本不得共用元数据条目;
    - 带引用块的版本必须有 version_configs 对应条目, 每组依赖经同一正式
      解析器(字头/结构/领域)校验, 版本冻结引用与组内来源一致(Effective 的
      profile_id 等于组内 Profile 稳定 id, 内容等于精确来源合并结果);
    - 数据集元数据的每个文件条目必须在同目录有唯一匹配的暂存文件。
    """
    files_meta = manifest.get("files") or {}
    vc_meta = files_meta.get("version_configs") or {}
    if not isinstance(vc_meta, dict):
        raise ImportValidationError(["清单 files.version_configs 结构非法(期望映射)"])
    version_paths = files_meta.get("versions") or []
    for key in vc_meta:
        if f"versions/{key}.json" not in version_paths:
            raise ImportValidationError([f"version_configs 引用了不存在的版本: {key}"])
    for version_path in version_paths:
        if version_path not in entries:
            continue
        try:
            doc = json.loads(entries[version_path].decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise ImportValidationError([f"包内版本文件无法解析: {version_path}"]) from exc
        if not isinstance(doc, dict):
            raise ImportValidationError([f"包内版本文件结构非法: {version_path}"])
        ver_meta = doc.get("version") or {}
        version_no = ver_meta.get("version_no", "?")
        try:
            version_baseline = ProjectBaseline.from_dict(ver_meta.get("project_baseline"))
        except ProjectBaselineError as exc:
            raise ImportValidationError(
                [f"包内版本 {version_no} 项目计算基线非法: {exc}"]
            ) from exc
        if (
            version_baseline.resolution != baseline.resolution
            or version_baseline.start_year != baseline.start_year
            or version_baseline.operation_years != baseline.operation_years
            or version_baseline.scenario_mode != baseline.scenario_mode
        ):
            raise ImportValidationError(
                [f"包内版本 {version_no} 项目计算基线与项目不一致(版本必须与项目共享同一基线)"]
            )
        if "region" in ver_meta:
            ver_region = ver_meta.get("region")
            if ver_region is not None and (not isinstance(ver_region, str) or not ver_region.strip()):
                raise ImportValidationError([f"包内版本 {version_no} 项目地区非法: {ver_region!r}"])
        key = version_path.removeprefix("versions/").removesuffix(".json")
        content = doc.get("content") or {}
        eff = content.get("effective_finance") or {}
        plan = content.get("planning_config") or {}
        if not eff and not plan:
            continue
        entry = vc_meta.get(key)
        if not isinstance(entry, dict):
            raise ImportValidationError([f"版本 {key} 带配置引用但缺 version_configs 条目"])
        label = f"版本 {key} 的历史依赖"
        group = _parse_triplet_group(
            entries,
            entry.get("finance_profile") if eff else None,
            entry.get("finance_overrides") if eff else None,
            entry.get("effective_finance") if eff else None,
            entry.get("planning_config") if plan else None,
            label=label,
            allow_legacy_migration=allow_legacy_migration,
        )
        if eff:
            for need in ("profile", "overrides", "effective"):
                if need not in group:
                    raise ImportValidationError([f"版本 {key} 的财务依赖文件缺失"])
            if group["effective"].profile_id != group["profile"].profile_id:
                raise ImportValidationError([f"版本 {key} 的 Effective 与 Profile 来源不一致"])
            if group["overrides"].profile_ref["id"] != group["profile"].profile_id:
                raise ImportValidationError([f"版本 {key} 的 Overrides 与 Profile 来源不一致"])
            if eff.get("profile_id") != group["profile"].profile_id:
                raise ImportValidationError(
                    [f"版本 {key} 的冻结 Effective 引用与历史依赖 Profile 来源不一致"]
                )
            if project_currency is not None and group["profile"].currency != project_currency:
                raise ImportValidationError(
                    [
                        f"版本 {key} 的财税预设币种 ({group['profile'].currency}) "
                        f"与项目结算币种 ({project_currency}) 不一致"
                    ]
                )
        if plan and "planning" not in group and not allow_legacy_migration:
            raise ImportValidationError([f"版本 {key} 的规划依赖文件缺失"])
        if group.get("planning") is not None:
            _check_package_step_relations(
                group.get("planning"), content, label=f"版本 {key}",
            )
    carried_dataset_version_ids: set[int] = set()
    carried_metas_by_vid: dict[int, dict[str, Any]] = {}
    carried_vids_by_ds: dict[int, list[tuple[int, int]]] = {}
    recipes_by_ds: dict[int, dict[str, Any]] = {}
    price_oid_to_vid: dict[str, int] = {}

    for meta_path in files_meta.get("datasets") or []:
        if meta_path not in entries:
            raise ImportValidationError([f"包内数据集元数据缺失: {meta_path}"])
        try:
            meta = json.loads(entries[meta_path].decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise ImportValidationError([f"包内数据集元数据无法解析: {meta_path}"]) from exc
        if not isinstance(meta, dict) or not isinstance(meta.get("dataset_version_id"), int):
            raise ImportValidationError([f"包内数据集元数据缺 dataset_version_id: {meta_path}"])
        ver_meta = meta.get("version") or {}
        if not isinstance(ver_meta, dict):
            raise ImportValidationError([f"包内数据集版本元数据格式非法: {meta_path}"])
        ds_meta = meta.get("dataset") or {}
        if not isinstance(ds_meta, dict):
            raise ImportValidationError([f"包内数据集元数据 dataset 须为对象: {meta_path}"])
        raw_recipe = ds_meta.get("generator_recipe")
        if raw_recipe is not None:
            if (
                not isinstance(raw_recipe, dict)
                or not isinstance(raw_recipe.get("plugin_ref"), str)
                or not raw_recipe["plugin_ref"].strip()
                or not isinstance(raw_recipe.get("parameters"), dict)
                or not isinstance(raw_recipe.get("reference_paths"), list)
                or not all(isinstance(p, str) and p for p in raw_recipe["reference_paths"])
                or not isinstance(raw_recipe.get("declared_output"), dict)
            ):
                raise ImportValidationError([f"包内数据集 generator_recipe 结构非法: {meta_path}"])
        prov = ver_meta.get("provenance")
        if prov is not None:
            if not isinstance(prov, dict):
                raise ImportValidationError([f"包内数据集溯源 provenance 须为对象: {meta_path}"])
            if "conversion_note" in prov and prov["conversion_note"] is not None:
                try:
                    validate_conversion_note(prov["conversion_note"])
                except AppError as exc:
                    raise ImportValidationError(
                        [
                            f"包内数据集 provenance.conversion_note 非法"
                            f"（须为不超过 {MAX_CONVERSION_NOTE_LENGTH} 字符的字符串）: {meta_path}"
                        ]
                    ) from exc
            gen_prov = prov.get("generator_generation")
            if gen_prov is not None:
                if (
                    not isinstance(gen_prov, dict)
                    or not isinstance(gen_prov.get("upstream_versions"), dict)
                    or not isinstance(gen_prov.get("reference_paths"), list)
                    or not isinstance(gen_prov.get("parameters"), dict)
                ):
                    raise ImportValidationError(
                        [f"包内数据集 provenance.generator_generation 结构非法: {meta_path}"]
                    )
        base = meta_path.removesuffix("/dataset.json")
        has_data_file = False
        for file_meta in meta.get("files") or []:
            kind = (file_meta or {}).get("file_kind")
            matches = [
                p for p in entries
                if p.startswith(base + "/") and p != meta_path
                and p.rsplit("/", 1)[-1].split(".", 1)[0] == kind
            ]
            if len(matches) != 1:
                raise ImportValidationError([f"数据集版本数据文件缺失或歧义: {meta_path} {kind}"])
            if kind == "data":
                has_data_file = True
        vid = int(meta["dataset_version_id"])
        ds_id_raw = meta.get("dataset_id")
        if has_data_file:
            carried_dataset_version_ids.add(vid)
            carried_metas_by_vid[vid] = meta
            if allow_legacy_migration:
                qr = ver_meta.get("quality_report")
                price_oid = qr.get("price_object_id") if isinstance(qr, dict) else None
                if isinstance(price_oid, str) and price_oid:
                    price_oid_to_vid[price_oid] = vid
            if isinstance(ds_id_raw, int) and not isinstance(ds_id_raw, bool):
                ver_no = int(ver_meta.get("version_no") or 0)
                carried_vids_by_ds.setdefault(ds_id_raw, []).append((ver_no, vid))
                if raw_recipe is not None:
                    recipes_by_ds[ds_id_raw] = raw_recipe

    # 校验配方 DAG 无环及非悬空引用
    if recipes_by_ds:
        synth_records = [
            dataset_domain.DatasetRecord(
                id=ds_id,
                name=f"pkg_{ds_id}",
                project_id=0,
                status="draft",
                generator_recipe=recipes_by_ds.get(ds_id),
            )
            for ds_id in carried_vids_by_ds
        ]
        try:
            dataset_domain.topological_sort_generators(synth_records)
        except dataset_domain.DatasetDagCycleError as exc:
            raise ImportValidationError([f"包内数据生成器配方存在环路依赖: {exc}"]) from exc
        for ds_id, recipe in recipes_by_ds.items():
            for up_ds_id in dataset_domain.referenced_dataset_ids_from_recipe(recipe):
                if up_ds_id not in carried_vids_by_ds:
                    raise ImportValidationError(
                        [f"包内数据集 #{ds_id} 的生成器配方引用了缺失的上游数据集 #{up_ds_id}"]
                    )

    # 校验草稿与全部历史版本引用的设备数据集版本(含时变电价)均在包内携带对应数据集数据文件，
    # 确认导入阶段只消费已校验映射，不静默跳过。
    reachable_vids: set[int] = set()
    for label, content in content_docs:
        direct_vids = _referenced_dataset_version_ids(content)
        missing_vids = [
            str(vid)
            for vid in direct_vids
            if vid not in carried_dataset_version_ids
        ]
        if missing_vids:
            raise ImportValidationError(
                [
                    f"{label}引用的设备数据集版本在项目包中缺失对应数据集文件: "
                    f"{', '.join(missing_vids)}"
                ]
            )
        reachable_vids.update(direct_vids)
        if allow_legacy_migration:
            direct_oids = _legacy_pricing_refs(content)
            missing_oids = [oid for oid in direct_oids if oid not in price_oid_to_vid]
            if missing_oids:
                raise ImportValidationError(
                    [
                        f"{label}引用的旧版价格序列对象在项目包中缺失对应数据集文件: "
                        f"{', '.join(missing_oids)}"
                    ]
                )
            for oid in direct_oids:
                reachable_vids.add(price_oid_to_vid[oid])

    for ev_path in files_meta.get("evidence") or []:
        if ev_path not in entries:
            continue
        try:
            ev_doc = json.loads(entries[ev_path].decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            continue
        snap_doc = ev_doc.get("snapshot") if isinstance(ev_doc, dict) else None
        if isinstance(snap_doc, dict):
            for raw_vid in snap_doc.get("dataset_version_ids") or []:
                if isinstance(raw_vid, int) and not isinstance(raw_vid, bool):
                    reachable_vids.add(raw_vid)

    # 按两类传递上游规则扩展引用闭包，并校验历史溯源 upstream_versions 完整性与无孤立条目
    latest_vid_by_ds = {
        ds_id: max(pairs, key=lambda pair: (pair[0], pair[1]))[1]
        for ds_id, pairs in carried_vids_by_ds.items()
    }
    if calculation_config is not None:
        for ds_id in extract_calc_config_dataset_ids(calculation_config):
            latest_vid = latest_vid_by_ds.get(ds_id)
            if latest_vid is None:
                raise ImportValidationError(
                    [f"calculation_config.json 引用的数据集 #{ds_id} 在项目包中缺失对应数据集文件"]
                )
            reachable_vids.add(latest_vid)
    closure_queue = list(reachable_vids)
    expanded_ds: set[int] = set()
    while closure_queue:
        vid = closure_queue.pop(0)
        meta = carried_metas_by_vid.get(vid)
        if meta is None:
            continue
        ver_meta = meta.get("version") or {}
        prov = ver_meta.get("provenance") if isinstance(ver_meta, dict) else None
        gen_prov = prov.get("generator_generation") if isinstance(prov, dict) else None
        if isinstance(gen_prov, dict):
            for up_ds_id in dataset_domain.referenced_dataset_ids_from_recipe(gen_prov):
                if up_ds_id not in carried_vids_by_ds:
                    raise ImportValidationError(
                        [f"包内数据集版本 #{vid} 历史溯源引用了缺失的上游数据集 #{up_ds_id}"]
                    )
            for raw_k, raw_v in (gen_prov.get("upstream_versions") or {}).items():
                try:
                    up_ds_id = int(raw_k)
                    up_vid = int(raw_v)
                except (TypeError, ValueError) as exc:
                    raise ImportValidationError(
                        [f"包内数据集版本 #{vid} 历史溯源 upstream_versions 格式非法"]
                    ) from exc
                if up_ds_id not in carried_vids_by_ds or up_vid not in carried_dataset_version_ids:
                    raise ImportValidationError(
                        [
                            f"包内数据集版本 #{vid} 历史溯源缺少精确上游版本 "
                            f"dataset={up_ds_id} version_id={up_vid}"
                        ]
                    )
                up_meta = carried_metas_by_vid.get(up_vid) or {}
                if up_meta.get("dataset_id") != up_ds_id:
                    raise ImportValidationError(
                        [
                            f"包内数据集版本 #{vid} 历史溯源 upstream_versions 归属不匹配: "
                            f"键声明 dataset={up_ds_id}, 但版本 #{up_vid} 属于 "
                            f"dataset={up_meta.get('dataset_id')}"
                        ]
                    )
                if up_vid not in reachable_vids:
                    reachable_vids.add(up_vid)
                    closure_queue.append(up_vid)
        ds_id_raw = meta.get("dataset_id")
        if isinstance(ds_id_raw, int) and ds_id_raw not in expanded_ds:
            expanded_ds.add(ds_id_raw)
            recipe = recipes_by_ds.get(ds_id_raw)
            if recipe is not None:
                ds_latest_vid = latest_vid_by_ds.get(ds_id_raw)
                if ds_latest_vid is not None and ds_latest_vid not in reachable_vids:
                    reachable_vids.add(ds_latest_vid)
                    closure_queue.append(ds_latest_vid)
                for up_ds_id in dataset_domain.referenced_dataset_ids_from_recipe(recipe):
                    up_latest_vid = latest_vid_by_ds.get(up_ds_id)
                    if up_latest_vid is None:
                        raise ImportValidationError(
                            [f"包内数据集 #{ds_id_raw} 配方引用了缺失的上游数据集 #{up_ds_id}"]
                        )
                    if up_latest_vid not in reachable_vids:
                        reachable_vids.add(up_latest_vid)
                        closure_queue.append(up_latest_vid)

    orphan_vids = sorted(carried_dataset_version_ids - reachable_vids)
    if orphan_vids:
        raise ImportValidationError(
            [
                "项目包包含引用闭包外的孤立数据集版本: "
                + ", ".join(str(v) for v in orphan_vids)
            ]
        )

    try:
        dataset_domain.topological_sort_versions(
            (
                vid,
                int(meta["dataset_id"]) if isinstance(meta.get("dataset_id"), int) else 0,
                int((meta.get("version") or {}).get("version_no") or 0),
                (meta.get("version") or {}).get("provenance")
                if isinstance(meta.get("version"), dict)
                else None,
            )
            for vid, meta in carried_metas_by_vid.items()
        )
    except ValueError as exc:
        raise ImportValidationError([f"项目包数据集历史版本依赖非法: {exc}"]) from exc


def import_proposal(
    db: Session,
    user: UserRecord,
    file_bytes: bytes,
) -> ImportProposalRecord:
    """创建导入提案: 校验 → 暂存对象 → 提案记录 → 校验报告(domain-model §对象生命周期)。

    - 校验失败(格式/兼容性/清单/完整性/历史依赖关系)抛 ImportValidationError,
      不创建任何记录;
    - 暂存: 包内全部对象按对象 id 落盘, 源包落盘为新对象;
    - 提案阶段不创建普通项目(无目标项目身份); 拟创建项目快照(名称/币种/
      基线)与校验报告写入 review_summary(review_errors 空);
    - 暂存对象与源包由提案登记存储引用, 提案存续期间不被当孤儿;
    - 确认导入见 confirm_import(确认时才创建新项目身份, 导入者成为所有者)。
    """
    manifest, entries = _parse_package(file_bytes)
    try:
        pending_migration_segments = plan_package_import_migrations(
            manifest.get("exporter_version"),
            current_version=__version__,
            exporter_migration_head=manifest.get("exporter_migration_head"),
        )
    except PackageMigrationError as exc:
        raise ImportValidationError([str(exc)]) from exc
    allow_legacy_migration = bool(pending_migration_segments)
    # 拟创建项目快照: 只做命名/币种/基线的输入校验与快照记录, 不创建
    # 普通项目(确认时才创建新项目身份, 导入者成为所有者, 原授权不迁移)。
    project_meta = manifest.get("project") or {}
    name = str(project_meta.get("name") or "导入项目")
    from iesplan.finance import CURRENCIES as _FIN_CURRENCIES

    currency = project_meta.get("currency") or "CNY"
    if currency not in _FIN_CURRENCIES:
        raise ImportValidationError([f"包内币种非法: {currency}"])
    region = project_meta.get("region")
    if region is not None and (not isinstance(region, str) or not region.strip()):
        raise ImportValidationError([f"包内项目地区非法: {region!r}"])
    try:
        # 基线为用户输入口径(不含内部派生摘要); 契约校验失败即拒绝导入。
        baseline = ProjectBaseline.from_dict(project_meta.get("project_baseline"))
    except ProjectBaselineError as exc:
        raise ImportValidationError([f"包内项目计算基线非法: {exc}"]) from exc
    content_docs = _package_content_docs(entries, manifest)
    _check_content_structures(content_docs)
    package_configs = parse_config_files(
        entries, manifest, allow_legacy_migration=allow_legacy_migration
    )
    if "profile" in package_configs and package_configs["profile"].currency != currency:
        raise ImportValidationError(
            [
                f"包内财税预设币种 ({package_configs['profile'].currency}) "
                f"与项目结算币种 ({currency}) 不一致"
            ]
        )
    calculation = package_configs.get("calculation")
    calc_dict = calculation.to_dict() if calculation is not None else None
    # 插件版本/存在性由确认导入后的入口 3 统一处理（官方插件自动升级、非官方逐项提示），
    # 提案阶段不再因插件版本差异阻断导入。
    # 历史规划按对应版本核对端口；当前规划只引用当前草稿；同时核对价格序列与计算配置数据集完整闭环。
    _check_version_dependencies(
        entries,
        manifest,
        baseline,
        content_docs,
        calculation_config=calc_dict,
        project_currency=currency,
        allow_legacy_migration=allow_legacy_migration,
    )
    if "planning" in package_configs:
        _check_package_step_relations(
            package_configs["planning"], content_docs[0][1], label="当前规划",
        )
    schema_version = int(project_meta.get("schema_version", 1) or 1)

    # 校验通过后写入暂存对象及源包。
    staged: dict[str, dict] = {}
    for entry in manifest.get("objects", []):
        path = entry["path"]
        staged[path] = put_object(
            db, entries[path], entry.get("media_type") or "application/octet-stream",
            source_category="project_package_import",
        )
    source_obj = put_object(db, file_bytes, PACKAGE_MEDIA_TYPE, source_category="import_package_source")

    # 3) 导入提案(校验报告 + 分区提交内容, 01 §10.4)
    # 不再写 source_path(该列可空且无任何消费点) —— storage_path 属
    # §11 内部路径, 不得进入审计记录; 可追溯性由 source_object_id
    # (对象存储对象外键)承担。提案行经 package 域 repository 创建,
    # 不直接访问提案表。提案阶段无目标项目(project_id 缺席)。
    proposal = _create_proposal(
        db,
        proposer_id=user.id,
        source_type="json",
        source_object_id=source_obj.id,
    )
    # 提案持有暂存对象引用: 源包与包内暂存对象在提案存续期间不被当孤儿;
    # 与提案同事务提交/回滚, 不新增校验。
    attach(
        db,
        source_obj.id,
        "import_proposal",
        proposal.id,
        ref_entity_type="import_proposals",
        purpose="proposal_source",
    )
    for _path, obj in sorted(staged.items()):
        attach(
            db,
            obj.id,
            "import_proposal",
            proposal.id,
            ref_entity_type="import_proposals",
            purpose="proposal_staging",
        )
    proposal = _set_proposal_review(
        db,
        proposal.id,
        status="proposed",
        review_summary={
            "package": {
                "format_version": manifest.get("format_version"),
                "generated_at": manifest.get("generated_at"),
                "exporter": manifest.get("exporter"),
                "exporter_version": manifest.get("exporter_version"),
            },
            "project_snapshot": {
                "name": name,
                "currency": currency,
                "region": region.strip() if isinstance(region, str) else None,
                "description": project_meta.get("description"),
                "project_baseline": baseline.to_dict(),
                "schema_version": schema_version,
            },
            "configs": {
                "finance_triplet": {
                    "present": "effective" in package_configs,
                    "profile_id": package_configs["profile"].profile_id
                    if "profile" in package_configs
                    else None,
                },
                # revision 追加历史属服务端状态、不入包(导出侧同), 提案摘要
                # 只陈述包内容有无; 导入确认时服务层生成 revision(测试头注)。
                "planning": {
                    "present": ("planning" in package_configs)
                    or bool(package_configs.get("planning_deferred")),
                },
                "calculation": {
                    "present": calculation is not None,
                },
            },
            "staging": {
                "object_count": len(staged),
                "objects": [{"path": path, "object_id": obj.id} for path, obj in sorted(staged.items())],
                "source_object_id": source_obj.id,
            },
            "checks": {
                "zip_ok": True,
                "manifest_ok": True,
            },
            **(
                {
                    "migration": {
                        "from_version": manifest.get("exporter_version"),
                        "to_version": __version__,
                        "pending_segments": list(pending_migration_segments),
                        **(
                            {"deferred_planning_validation": True}
                            if package_configs.get("planning_deferred")
                            else {}
                        ),
                    }
                }
                if pending_migration_segments
                else {}
            ),
        },
        review_errors={},
    )
    _audit_entry(
        db,
        user.id,
        audit_domain.AUDIT_PROJECT_IMPORT_PROPOSED,
        "import_proposals",
        proposal.id,
        result={"source_object_id": source_obj.id, "staged_objects": len(staged)},
    )
    return proposal


def _create_draft_row(db: Session, project_id: int, content: dict, user: UserRecord):
    """新项目身份创建初始草稿(revision=1, 经 project 域 repository)。"""
    content_object_id = _store_content_object(db, content)
    return project_domain.create_draft(
        db,
        project_id=project_id,
        content_object_id=content_object_id,
        updated_by=user.id,
    )


def _staged_object_id(staged_by_path: dict[str, int], path: str) -> int:
    """按包内路径取暂存对象 id(缺失 → 数据损坏, 明确报错不返回占位)。"""
    try:
        return staged_by_path[path]
    except KeyError as exc:
        raise AppError(
            "导入暂存对象缺失(数据损坏)",
            code="PKG-IMP-002",
            severity=SEVERITY_ERROR,
            message_key="ies.diag.store.corrupt",
            params={"path": path},
        ) from exc


def confirm_import(db: Session, user: UserRecord, proposal_id: int) -> ProjectRecord:
    """提交导入(U14, domain-model §对象生命周期): 创建新项目身份, 导入者成为所有者。

    分区提交内容(同一数据库事务: 新项目身份/所有权/草稿/历史版本/当前配置/
    对象引用/提案应用状态一并发布; 失败全回滚, 不留半成品, 提案可重试):
    - 新项目: 按提案快照创建项目身份(名称去重, 导入者即所有者);
    - 数据集: 重建 Dataset/DatasetVersion/DatasetFile(引用暂存对象, 原标识重映射);
    - 项目模型: 按包内携带的已冻结规范模型文本经权威保存路径重建本项目模型资产
      (新编号/新行 id, 源行身份不复用), 草稿与历史版本的引用与设备类型串
      映射到新身份;
    - 草稿: revision=1 领域内容(数据集绑定重映射, 证据来源登记);
    - 版本: 按包内版本顺序重建 ProjectVersion(新身份版本号, 不倒写原版本);
    - 配置: 消费提案已接受的包内规划/财务配置发布 revision 行(上传边界
      是唯一正式校验, 确认只消费及保存; 失败 → 整个事务回滚, 不落任何行);
    - 证据: 历史结果作为证据来源保留 — 登记对象引用(imported_evidence)与
      任务/快照摘要, 不创建本地任务(不伪造本地任务, domain-model §快照、任务和结果)。

    导入约束: 不得静默覆盖(名称去重 + 新项目身份); 账号/权限/会话不随包导入;
    导入者成为新项目所有者; 原授权关系不迁移。确认重放返回同一已应用项目。
    同一提案的并发确认经提案行锁串行化, 等候者返回同一项目。
    """
    proposal = _get_proposal(db, proposal_id)
    if proposal is None:
        raise NotFoundError(
            "导入提案不存在",
            params={"proposal_id": proposal_id},
            location={"object_type": "import_proposals", "object_id": proposal_id},
        )
    if proposal.proposer_id != user.id:
        raise ForbiddenError(
            "仅提案人可确认导入",
            params={"proposal_id": proposal_id},
            location={"object_type": "import_proposals", "object_id": proposal_id},
        )
    if proposal.status == "applied":
        project = project_domain.get_project(db, proposal.project_id)
        if project is None:
            raise NotFoundError("导入提案关联项目缺失", params={"proposal_id": proposal_id})
        return project  # 幂等重放: 已导入则返回同一导入结果项目
    if proposal.status == "rejected":
        raise ConflictError(
            "导入提案已被拒绝", params={"proposal_id": proposal_id, "status": proposal.status}
        )
    if proposal.status not in ("proposed", "validated", "approved"):
        raise ConflictError(
            "导入提案状态不允许确认", params={"proposal_id": proposal_id, "status": proposal.status}
        )
    # 取分区提交内容: 消费提案阶段已接受的源包与暂存(解码读取, 不重新
    # 跑上传边界的完整性/语义校验; 结构缺失则 loudly 拒绝)。快照各必备键
    # 由上传边界写入, 此处直接读取, 不做静默默认、不重新 from_dict 校验。
    summary = proposal.review_summary or {}
    migration_meta = summary.get("migration") or {}
    pending_migration_segments = tuple(migration_meta.get("pending_segments") or ())
    deferred_planning_validation = bool(migration_meta.get("deferred_planning_validation"))
    reused_backfilled_profile = False
    source_object_id = (summary.get("staging") or {}).get("source_object_id")
    file_bytes = get_object(db, int(source_object_id))
    manifest, entries = _read_staged_package(file_bytes)
    # 确认时创建新项目身份(每次导入新身份, 导入者成为所有者; 名称按快照去重)。
    snapshot = summary["project_snapshot"]
    snap_baseline = snapshot["project_baseline"]
    project = project_domain.create_project(
        db,
        name=_unique_project_name(db, snapshot["name"]),
        owner_id=user.id,
        created_by=user.id,
        description=snapshot.get("description"),
        currency=snapshot["currency"],
        region=snapshot.get("region"),
        baseline_resolution=snap_baseline["resolution"],
        baseline_start_year=snap_baseline["start_year"],
        baseline_operation_years=snap_baseline["operation_years"],
        baseline_scenario_mode=snap_baseline["scenario_mode"],
        schema_version=snapshot["schema_version"],
    )
    # 提案阶段暂存的对象 id 按包内路径索引(确认阶段不再按摘要查找对象)
    staged_by_path = {
        str(item.get("path")): int(item.get("object_id"))
        for item in (summary.get("staging") or {}).get("objects", [])
        if isinstance(item, dict) and item.get("path") is not None and item.get("object_id") is not None
    }

    # 1) 数据集(两阶段重建：先建齐全部目标数据集身份，再按版本上游依赖拓扑序写入重映射配方与版本)
    dataset_id_map: dict[int, int] = {}
    new_dataset_by_source: dict[Any, int] = {}
    source_int_ds_map: dict[int, int] = {}
    parsed_dataset_entries: list[tuple[str, dict[str, Any]]] = []
    recipes_by_source_ds: dict[int, dict[str, Any]] = {}

    for meta_path in manifest.get("files", {}).get("datasets", []):
        if meta_path not in entries:
            continue
        meta = json.loads(entries[meta_path].decode("utf-8"))
        parsed_dataset_entries.append((meta_path, meta))
        ds_meta = meta.get("dataset") or {}
        group_key = meta.get("dataset_id", meta_path)
        if group_key not in new_dataset_by_source:
            dataset = dataset_domain.create_dataset(
                db,
                name=str(ds_meta.get("name") or "导入数据集"),
                created_by=user.id,
                project_id=project.id,
                description=ds_meta.get("description"),
                default_license=ds_meta.get("default_license"),
            )
            if ds_meta.get("status") == "deprecated":
                dataset = dataset_domain.set_dataset_status(db, dataset.id, "deprecated")
            new_dataset_by_source[group_key] = dataset.id
            if isinstance(group_key, int) and not isinstance(group_key, bool):
                source_int_ds_map[group_key] = dataset.id
        if (
            isinstance(group_key, int)
            and not isinstance(group_key, bool)
            and isinstance(ds_meta.get("generator_recipe"), dict)
        ):
            recipes_by_source_ds[group_key] = ds_meta["generator_recipe"]

    # 重映射并写入每个数据集的 generator_recipe（不要求目标实例安装 data_generator 插件）
    for src_ds_id, raw_recipe in recipes_by_source_ds.items():
        remapped_recipe = dataset_domain.remap_generator_recipe(raw_recipe, source_int_ds_map)
        dataset_domain.update_dataset_recipe(db, source_int_ds_map[src_ds_id], remapped_recipe)

    # 按历史 upstream_versions 与同数据集 version_no 升序做版本级拓扑排序
    entry_by_vid: dict[int, tuple[str, dict[str, Any]]] = {}
    unkeyed_entries: list[tuple[str, dict[str, Any]]] = []
    for meta_path, meta in parsed_dataset_entries:
        src_vid = meta.get("dataset_version_id")
        if isinstance(src_vid, int) and not isinstance(src_vid, bool):
            entry_by_vid[src_vid] = (meta_path, meta)
        else:
            unkeyed_entries.append((meta_path, meta))

    ordered_vids = dataset_domain.topological_sort_versions(
        (
            vid,
            int(meta["dataset_id"]) if isinstance(meta.get("dataset_id"), int) else 0,
            int((meta.get("version") or {}).get("version_no") or 0),
            (meta.get("version") or {}).get("provenance")
            if isinstance(meta.get("version"), dict)
            else None,
        )
        for vid, (_mp, meta) in entry_by_vid.items()
    )
    ordered_entries: list[tuple[str, dict[str, Any]]] = [
        entry_by_vid[vid] for vid in ordered_vids
    ]
    ordered_entries.extend(unkeyed_entries)

    for meta_path, meta in ordered_entries:
        ver_meta = meta.get("version") or {}
        group_key = meta.get("dataset_id", meta_path)
        dataset_id = new_dataset_by_source[group_key]
        base = meta_path.removesuffix("/dataset.json")
        matched_files: list[tuple[dict[str, Any], str, int]] = []
        for file_meta in meta.get("files", []):
            kind = str(file_meta.get("file_kind") or "data")
            match = next(
                p for p in staged_by_path
                if p.startswith(base + "/") and p != meta_path
                and p.rsplit("/", 1)[-1].split(".", 1)[0] == kind
            )
            obj_id = staged_by_path[match]
            matched_files.append((file_meta, kind, obj_id))
        raw_qr = ver_meta.get("quality_report")
        quality_report = dict(raw_qr) if isinstance(raw_qr, dict) else raw_qr
        raw_prov = ver_meta.get("provenance")
        remapped_prov = (
            dataset_domain.remap_generation_provenance(
                raw_prov, source_int_ds_map, dataset_id_map
            )
            if isinstance(raw_prov, Mapping)
            else raw_prov
        )
        version = dataset_domain.create_version(
            db,
            dataset_id=dataset_id,
            fields=ver_meta.get("fields") or {},
            units=ver_meta.get("units") or {},
            created_by=user.id,
            resolution=ver_meta.get("resolution"),
            quality_report=quality_report,
            provenance=remapped_prov,
            license=ver_meta.get("license"),
            created_reason="imported",
        )
        dataset_id_map[int(meta.get("dataset_version_id") or 0)] = version.id
        for file_meta, kind, obj_id in matched_files:
            dataset_domain.add_file(
                db,
                dataset_version_id=version.id,
                object_id=obj_id,
                file_kind=kind,
                format=str(file_meta.get("format") or "csv"),
                row_count=int(file_meta.get("row_count", 0)),
                size_bytes=int(file_meta.get("size_bytes", 0)),
            )

    def _remap(content: dict) -> dict:
        """重映射设备数据集版本与设备计价价格序列引用到新项目身份(原授权/标识不迁移)。"""
        content.pop("dataset_bindings", None)
        # 设备实例显式来源声明(params[predefined] 字典形态)与设备内聚计价(economics.energy_tariffs)
        # 同样引用数据集版本或价格序列对象; 导入重建后按映射改写, 保持草稿/历史版本/导出一致事实。
        for device in (content.get("model") or {}).get("devices") or []:
            if not isinstance(device, dict):
                continue
            predef = device.get("predefined_interfaces")
            if isinstance(predef, dict):
                for decl in predef.values():
                    if isinstance(decl, dict):
                        original = decl.get("dataset_version_id")
                        if original in dataset_id_map:
                            decl["dataset_version_id"] = dataset_id_map[original]
            economics = device.get("economics")
            if not isinstance(economics, dict):
                continue
            tariffs = economics.get("energy_tariffs")
            if not isinstance(tariffs, dict):
                continue
            for entry in tariffs.values():
                if not isinstance(entry, dict):
                    continue
                pricing = entry.get("pricing")
                if not isinstance(pricing, dict):
                    continue
                pkind = pricing.get("kind")
                if pkind == "time_series":
                    old_vid = pricing.get("dataset_version_id")
                    if old_vid in dataset_id_map:
                        pricing["dataset_version_id"] = dataset_id_map[old_vid]
        return content

    def _ensure_profile(entry_bytes: bytes, label: str) -> configuration_domain.FinanceProfileRecord:
        """登记包内 Profile 来源并返回注册行(同 id 复用既有行)。

        上传边界已做唯一正式解析; 此处只解码消费, 不跑 from_dict。
        既有行内容与包内来源不一致即身份冲突, 明确拒绝, 不偷偷沿用。
        """
        doc = yaml_load(entry_bytes.decode("utf-8"))
        # 已接受内容的解码消费: 字段由上传边界保证, 此处直接取值, 不做形状设防。
        stable_id = doc["profile"]["id"]
        nonlocal reused_backfilled_profile
        existing = configuration_domain.get_profile(db, stable_id)
        if existing is not None:
            if existing.content != doc:
                if not (
                    pending_migration_segments
                    and _is_backfill_compatible_profile(doc, existing.content)
                ):
                    raise ImportValidationError(
                        [f"{label} 的 Profile 身份冲突: 稳定 id 在目标库已有不同内容, 拒绝导入"]
                    )
                reused_backfilled_profile = True
            return existing
        obj = put_object(
            db,
            entry_bytes,
            "application/yaml",
            source_category="finance_profile",
        )
        row = configuration_domain.register_profile(
            db,
            profile_id=stable_id,
            region=doc["profile"]["region"],
            content=doc,
            object_id=obj.id,
            created_by=user.id,
        )
        attach(
            db,
            obj.id,
            "finance_profile",
            row.id,
            ref_entity_type="finance_profiles",
            purpose="finance_profile_yaml",
        )
        db.flush()
        return row

    # 2) 历史配置依赖重建(来源 revision → 新 revision 映射; 新编号, 不复用
    # 来源数字; 同一来源只建一次。Profile 按 Effective 记录的稳定 id 解析,
    # 缺席即拒绝, 绝不用当前导出 Profile 冒充历史)
    config_rev_map: dict[tuple[str, Any], int] = {}
    vc_meta = manifest.get("files", {}).get("version_configs") or {}
    for version_path in sorted(manifest.get("files", {}).get("versions", [])):
        if version_path not in entries:
            continue
        doc = json.loads(entries[version_path].decode("utf-8"))
        key = version_path.removeprefix("versions/").removesuffix(".json")
        content = (doc.get("content") or {}) if isinstance(doc, dict) else {}
        eff = content.get("effective_finance") or {}
        plan = content.get("planning_config") or {}
        if not eff and not plan:
            continue
        # 上传边界已保证带引用块的版本必有 version_configs 字典条目; 此处直接消费。
        vc_entry = vc_meta[key]
        if eff:
            # 包内来源已在上传边界过正式解析; 此处只解码消费(普通读取)。
            # Profile 自包含: 注册包内来源(同 id 复用既有行), 内容不一致
            # 即身份冲突, 明确拒绝, 不偷偷沿用目标库内容。
            p_path = vc_entry.get("finance_profile")
            o_path = vc_entry.get("finance_overrides")
            e_path = vc_entry.get("effective_finance")
            o_doc = yaml_load(entries[o_path].decode("utf-8"))
            e_doc = yaml_load(entries[e_path].decode("utf-8"))
            _ensure_profile(entries[p_path], f"版本 {key}")
            src_ovr_rev = eff.get("overrides_revision")
            if ("overrides", src_ovr_rev) not in config_rev_map:
                new_ovr = configuration_domain.next_overrides_revision(db, project.id)
                configuration_domain.append_overrides(
                    db,
                    project_id=project.id,
                    revision=new_ovr,
                    content=o_doc,
                    profile_id=(o_doc.get("profile_ref") or {}).get("id"),
                    created_by=user.id,
                )
                config_rev_map[("overrides", src_ovr_rev)] = new_ovr
            src_eff_rev = eff.get("revision")
            if ("effective", src_eff_rev) not in config_rev_map:
                obj = put_object(
                    db, entries[e_path], "application/yaml",
                    source_category="project_package_history",
                )
                new_eff = configuration_domain.next_effective_revision(db, project.id)
                eff_row = configuration_domain.append_effective(
                    db,
                    project_id=project.id,
                    revision=new_eff,
                    content=e_doc,
                    profile_id=e_doc.get("profile_id"),
                    created_by=user.id,
                    content_object_id=obj.id,
                )
                # 历史 Effective 内容对象同样登记引用(与确认同事务回滚)。
                attach(
                    db,
                    obj.id,
                    "effective_finance_revision",
                    eff_row.id,
                    ref_entity_type="effective_finance_revisions",
                    purpose="effective_finance_content",
                )
                config_rev_map[("effective", src_eff_rev)] = new_eff
        if plan:
            p_doc = yaml_load(entries[vc_entry.get("planning_config")].decode("utf-8"))
            src_plan_rev = plan.get("revision")
            if ("planning", src_plan_rev) not in config_rev_map:
                new_plan = configuration_domain.next_planning_revision(db, project.id)
                configuration_domain.append_planning(
                    db,
                    project_id=project.id,
                    revision=new_plan,
                    content=p_doc,
                    created_by=user.id,
                )
                config_rev_map[("planning", src_plan_rev)] = new_plan

    # 3) 证据来源: 历史结果作为证据来源保留(不伪造本地任务, domain-model §快照、任务和结果)
    imported_evidence: list[dict[str, Any]] = []
    for evidence_path in manifest.get("files", {}).get("evidence", []):
        if evidence_path not in entries:
            continue
        doc = json.loads(entries[evidence_path].decode("utf-8"))
        pkg_meta = doc.get("package") or {}
        task_meta = doc.get("task") or {}
        snapshot_meta = doc.get("snapshot") or {}
        base = evidence_path.removesuffix(".json")
        ref_objects = [
            entry
            for entry in manifest.get("objects", [])
            if entry.get("path") == evidence_path or entry.get("path", "").startswith(f"{base}/")
        ]
        object_ids: list[int] = []
        for entry in ref_objects:
            object_id = _staged_object_id(staged_by_path, str(entry.get("path")))
            object_ids.append(object_id)
            attach(
                db,
                object_id,
                "imported_evidence",
                project.id,
                ref_entity_type="projects",
                purpose="导入的历史结果证据来源(不伪造本地任务)",
            )
        imported_evidence.append(
            {
                "package_id": pkg_meta.get("id"),
                "task": {k: task_meta.get(k) for k in ("type", "status", "business_outcome")},
                "snapshot_id": snapshot_meta.get("id"),
                "objects": [
                    {"path": e.get("path"), "object_id": oid}
                    for e, oid in zip(ref_objects, object_ids, strict=False)
                ],
            }
        )

    # 4) 草稿(revision=1): 领域内容 + 证据来源登记
    draft_doc = json.loads(entries["draft.json"].decode("utf-8"))
    raw_draft_content = draft_doc.get("content") or {}
    draft_content = _remap(
        copy.deepcopy(raw_draft_content)
        if pending_migration_segments
        else project_domain.strip_legacy_draft_keys(raw_draft_content)
    )
    draft_content["imported_evidence"] = imported_evidence
    _create_draft_row(db, project.id, draft_content, user)

    # 5) 版本: 按包内版本顺序重建(新身份版本号, parent 链按导入顺序)
    # 经 project 域 create_version 一次完成版本行 + 内容引用 + current 指针
    # 移动(基线/币种/schema 与项目一致, 由包内基线校验保证, 与旧直写等价;
    # 新身份下版本号自 1 起按包内顺序重新分配)。
    prev_version: ProjectVersionRecord | None = None
    version_paths = sorted(manifest.get("files", {}).get("versions", []))
    for version_path in version_paths:
        if version_path not in entries:
            continue
        doc = json.loads(entries[version_path].decode("utf-8"))
        ver_meta = doc.get("version") or {}
        # 基线已在上传边界校验(提案已接受); 此处只消费, 不重复语义校验。
        version_content = _remap(dict((doc.get("content") or {}) if isinstance(doc, dict) else {}))
        # 配置引用改写: 来源 revision → 新项目映射后 revision(映射与重建在
        # 同一遍构造, 缺席的块保持缺席; 暂存若被篡改则读取错误自然可见)。
        eff = version_content.get("effective_finance")
        if eff is not None:
            for kind, field in (("overrides", "overrides_revision"), ("effective", "revision")):
                eff[field] = config_rev_map[(kind, eff.get(field))]
        plan = version_content.get("planning_config")
        if plan is not None:
            plan["revision"] = config_rev_map[("planning", plan.get("revision"))]
        content_object_id = _store_content_object(db, version_content)
        version_kwargs: dict[str, Any] = {
            "project_id": project.id,
            "name": str(ver_meta.get("name") or f"导入版本 {ver_meta.get('version_no', 1)}"),
            "reason": "imported",
            "created_by": user.id,
            "content_object_id": content_object_id,
            "parent_version_id": prev_version.id if prev_version is not None else None,
            "description": ver_meta.get("description"),
        }
        if "region" in ver_meta:
            version_kwargs["region"] = ver_meta.get("region")
        version = project_domain.create_version(db, **version_kwargs)
        prev_version = version

    # 6) 当前工作状态配置: 上传边界已做唯一正式校验, 此处只解码消费,
    # 经 configuration 拥有者的公开 flush 能力一次发布(登记 Profile →
    # 追加 Overrides/Effective[/Planning] 行 + 移动项目指针), 与确认事务
    # 同提交, 不重跑作者输入校验/合并器; 无规划则当前规划保持缺席。
    # 失败 → 整个事务回滚, 不落任何行。
    configs_meta = manifest.get("files", {}).get("configs") or {}
    if all(configs_meta.get(k) for k in ("finance_profile", "finance_overrides", "effective_finance")):
        try:
            profile_row = _ensure_profile(entries[configs_meta["finance_profile"]], "当前工作状态")
            overrides_doc = yaml_load(entries[configs_meta["finance_overrides"]].decode("utf-8"))
            effective_doc = yaml_load(entries[configs_meta["effective_finance"]].decode("utf-8"))
            planning_doc = (
                yaml_load(entries[configs_meta["planning_config"]].decode("utf-8"))
                if configs_meta.get("planning_config") else None
            )
            _publish_accepted_finance_state(
                db,
                project.id,
                profile_row=profile_row,
                overrides_doc=overrides_doc,
                effective_doc=effective_doc,
                effective_bytes=entries[configs_meta["effective_finance"]],
                planning_doc=planning_doc,
                user_id=user.id,
            )
        except AppError as exc:
            raise ImportValidationError(
                [f"包内配置在确认阶段发布失败: {getattr(exc, 'code', 'PKG-IMP-001')} {exc}"]
            ) from exc
    if calculation_path := configs_meta.get("calculation_config"):
        calc_doc = json.loads(entries[calculation_path])
        if extract_calc_config_dataset_ids(calc_doc):
            try:
                calc_doc = remap_calc_config_dataset_ids(calc_doc, source_int_ds_map)
            except KeyError as exc:
                raise ImportValidationError(
                    [f"calculation_config.json 引用了包内缺失的数据集: {exc}"]
                ) from exc
        configuration_domain.create_calculation_config(
            db, project_id=project.id, content=calc_doc, created_by=user.id,
        )

    # 6.5) 旧版本包自动复用平台公开版本段迁移（同一事务内执行，失败整体回滚）
    migration_applied_versions: list[str] = []
    migration_notices: list[str] = []
    if pending_migration_segments:
        db.flush()
        mig_report = run_package_import_migrations(
            db.connection(),
            segment_versions=pending_migration_segments,
            project_id=project.id,
        )
        migration_applied_versions = list(mig_report.applied_versions)
        migration_notices = list(mig_report.notices)
        if mig_report.changed_count > 0 or reused_backfilled_profile or deferred_planning_validation:
            db.expire_all()
            _finalize_migrated_import_project(db, project_id=project.id, user_id=user.id)

    # 7) 提案收尾 + 审计(提案状态经 package 域状态机推进, 写入新项目关联)
    _set_proposal_review(
        db,
        proposal.id,
        status="applied",
        decided_by=user.id,
        project_id=project.id,
    )
    _audit_entry(
        db,
        user.id,
        audit_domain.AUDIT_PROJECT_IMPORTED,
        "project",
        project.id,
        revision=1,
        result={
            "source_object_id": proposal.source_object_id,
            "imported_versions": len(version_paths),
            "imported_datasets": len(dataset_id_map),
            "evidence_objects": len(imported_evidence),
            "imported_configs": len([v for v in configs_meta.values() if v]),
            "mapped_config_revisions": len(config_rev_map),
            **(
                {
                    "migration_segments": migration_applied_versions,
                    "migration_notices": migration_notices,
                }
                if migration_applied_versions or migration_notices
                else {}
            ),
        },
    )
    # 重读项目行: 版本/草稿创建及迁移已移动 current 指针, 入口快照已过期
    return project_domain.require_project(db, project.id)


def _finalize_migrated_import_project(db: Session, *, project_id: int, user_id: int) -> None:
    """项目包在确认事务内完成版本段迁移后，同步有效财务快照并按当前契约严格校验。"""
    project = project_domain.require_project(db, project_id)
    expected_eff: EffectiveFinanceConfig | None = None
    if project.finance_profile_id is not None:
        profile_row = configuration_domain.get_profile_row(db, project.finance_profile_id)
        if profile_row is None:
            raise ImportValidationError(
                [f"迁移后项目引用的 FinanceProfile 缺失: {project.finance_profile_id}"]
            )
        try:
            profile_obj = FinanceProfile.from_dict(profile_row.content)
        except FinanceTripletError as exc:
            raise ImportValidationError([f"迁移后 FinanceProfile 非法: {exc}"]) from exc
        overrides_obj: FinanceOverrides | None = None
        if project.overrides_revision is not None:
            ovr_row = configuration_domain.get_overrides_revision(
                db, project.id, project.overrides_revision
            )
            if ovr_row is not None:
                try:
                    overrides_obj = FinanceOverrides.from_dict(ovr_row.content, profile=profile_obj)
                except FinanceTripletError as exc:
                    raise ImportValidationError([f"迁移后 FinanceOverrides 非法: {exc}"]) from exc
        try:
            expected_eff = merge_effective(profile_obj, overrides_obj)
        except FinanceTripletError as exc:
            raise ImportValidationError([f"迁移后合并 EffectiveFinanceConfig 失败: {exc}"]) from exc
        eff_row = (
            configuration_domain.get_effective_revision(
                db, project.id, project.effective_finance_revision
            )
            if project.effective_finance_revision is not None
            else None
        )
        expected_dict = expected_eff.to_dict()
        if eff_row is None or eff_row.content != expected_dict:
            eff_bytes = yaml_dump(expected_dict).encode("utf-8")
            eff_obj = put_object(
                db,
                eff_bytes,
                "application/yaml",
                source_category="effective_finance",
            )
            next_eff = configuration_domain.next_effective_revision(db, project.id)
            new_eff_row = configuration_domain.append_effective(
                db,
                project_id=project.id,
                revision=next_eff,
                content=expected_dict,
                profile_id=expected_eff.profile_id,
                created_by=user_id,
                content_object_id=eff_obj.id,
            )
            attach(
                db,
                eff_obj.id,
                "effective_finance_revision",
                new_eff_row.id,
                ref_entity_type="effective_finance_revisions",
                purpose="effective_finance_content",
            )
            project = project_domain.update_revision_pointers(
                db,
                project.id,
                finance_profile_id=project.finance_profile_id,
                overrides_revision=project.overrides_revision,
                effective_finance_revision=next_eff,
                planning_revision=project.planning_revision,
            )
            db.flush()

    if project.planning_revision is not None:
        plan_row = configuration_domain.get_planning_revision(
            db, project.id, project.planning_revision
        )
        if plan_row is None:
            raise ImportValidationError(["迁移后当前规划配置修订缺失"])
        reasons: list[str] = []
        try:
            planning_obj = PlanningConfig.from_dict(plan_row.content)
        except PlanningConfigError as exc:
            raise ImportValidationError([f"迁移后规划配置非法: {exc}"]) from exc
        for diag in validate_planning_domain(planning_obj):
            reasons.append(f"迁移后规划配置领域校验失败: {diag.params.get('detail') or diag.code}")
        if expected_eff is not None:
            from iesplan.assembly import check_amount_relations

            amount_diags: list[Any] = []
            check_amount_relations(planning_obj.to_dict(), expected_eff, amount_diags)
            reasons.extend(
                f"迁移后金额关系 {d.location.get('field')}: {d.params.get('detail')}"
                for d in amount_diags
            )
        if reasons:
            raise ImportValidationError(reasons)
        cur_draft = project_domain.require_current_draft(db, project)
        draft_content = _load_content_object(db, cur_draft.content_object_id)
        _check_package_step_relations(planning_obj, draft_content, label="迁移后当前规划")


def _read_staged_package(file_bytes: bytes) -> tuple[dict, dict[str, bytes]]:
    """读取已接受提案的源包(普通 zip/JSON 解码, 不是重新校验)。

    上传边界已做完整校验; 此处只做读取, 暂存若被篡改则读取错误自然可见。
    """
    zf = zipfile.ZipFile(io.BytesIO(file_bytes))
    with zf:
        entries = {
            info.filename: zf.read(info) for info in zf.infolist() if not info.is_dir()
        }
    manifest = json.loads(entries["manifest.json"].decode("utf-8"))
    return manifest, entries


def _set_sheet_title(ws, title_zh: str, title_en: str) -> None:
    """写入双语节标题(加粗)。"""
    cell = _excel_cell(ws, f"{title_zh} / {title_en}")
    cell.font = Font(bold=True)
    ws.append((cell,))


def _write_kv(ws, rows: list[tuple[str, Any]], *, blank_row: bool = True) -> None:
    """逐行写键值(两列)，不在内存中累积单元格。"""
    if blank_row:
        ws.append(())
    for key, value in rows:
        if value is None:
            value = "—"
        elif isinstance(value, (dict, list)):
            value = json.dumps(value, ensure_ascii=False)[:500]
        _append_row(ws, (str(key), value))


def _is_sealed_evaluation(section: Any) -> bool:
    """是否为封存评价块(分发表单, 非兼容回退)。

    仅当节是 ``status == "evaluated"`` 的封存字典时走专用展平; 旧
    ``financial`` 等真实业务摘要仍走通用节渲染(原样保留, 不删除)。
    """
    return isinstance(section, dict) and section.get("status") == "evaluated"


def _sealed_tax_rows(
    fin: dict[str, Any],
    ccy: str,
    *,
    lang: str = "zh",
) -> list[tuple[str, Any]]:
    """同次解税务事实与税后现金流明细行（封存原样消费，不重算、不截断）。

    封存块 ``ies.financial-evaluation@1.0.0`` 的 ``tax_cash`` 与
    ``annual_net_flows`` 必填：直接消费字段，不为缺字段的旧块做静默
    兼容（缺字段即契约违例，按实际错误暴露，不补空税务）。合法空数组
    仍显式记“无适用规则”，不用空表掩盖。
    """
    tax = fin["tax_cash"]
    horizon = int(fin["evaluation_years"]) * 12
    rows: list[tuple[str, Any]] = []
    cashflows = fin["net_cashflows"]
    for item in cashflows:
        rows.append((
            f"显式净现金 {item['id']} t={item['t']} {item['direction']} / Explicit net cashflow",
            f"{item['amount']} {ccy}",
        ))
    if not cashflows:
        rows.append(("显式净现金 / Explicit net cashflows", "无项目 / None"))
    for index, amount in enumerate(fin["annual_net_flows"]):
        rows.append((f"税后现金流 CF[t={index}] / After-tax CF[t={index}]", f"{amount} {ccy}"))
    comparison = fin["comparison"]
    rows.append(("评价口径 / Comparison mode", comparison["mode"]))
    if comparison["mode"] != "absolute":
        rows.append((
            "冻结基准来源 / Frozen baseline source",
            json.dumps(comparison["baseline_source"], ensure_ascii=False),
        ))
        for key, value in comparison["comparability"].items():
            rows.append((f"比较确认 / {key}", value))
        for alias, fact in comparison["facts"].items():
            for index, value in enumerate(fact["values"]):
                period = index + 1 if fact["axis"] == "tax_month" else index
                label = f"冻结基准 / Baseline {alias} {fact['axis']}={period}"
                rows.append((label, f"{value} {fact['unit']}"))
        if comparison["mode"] == "difference":
            for index, (baseline, delta) in enumerate(zip(comparison["baseline_net_flows"],
                                                       comparison["evaluation_net_flows"], strict=True)):
                rows.append((f"基准税后现金流 / Baseline CF[t={index}]", f"{baseline} {ccy}"))
                rows.append((f"评价差额 / Difference CF[t={index}]", f"{delta} {ccy}"))
    vat = tax["vat"]
    if vat:
        for row in vat:
            head = f"增值税 {row['pool']} m={row['month']} / VAT {row['pool']} m={row['month']}"
            rows.append((f"{head} 实缴 / paid", f"{row['paid']} {ccy}"))
            rows.append((f"{head} 确认退款 / claimed", f"{row['refund_claimed']} {ccy}"))
            rows.append((f"{head} 到账退款 / arrived", f"{row['refund_arrived']} {ccy}"))
            rows.append((f"{head} 期末结转 / carry", f"{row['carry']} {ccy}"))
            rows.append((f"{head} 期末退款应收(非现金) / receivable", f"{row['receivable']} {ccy}"))
    else:
        rows.append(("增值税 / VAT", "无适用规则 / No applicable rules"))
    refunds = tax["refunds"]
    if refunds:
        for row in refunds:
            post = "(期后应收，非期内现金)" if int(row["arrival_period"]) > horizon else ""
            rows.append(
                (
                    f"退款 {row['pool']} 确认m={row['period']}→到账m={row['arrival_period']}{post} "
                    f"/ Refund {row['pool']} confirm m={row['period']}→arrive m={row['arrival_period']}",
                    f"{row['amount']} {ccy}",
                )
            )
    else:
        rows.append(("退款计划 / Refunds", "无适用规则 / No applicable rules"))
    income = tax["income"]
    if income:
        for row in income:
            head = f"所得税 y={row['year']} / Income y={row['year']}"
            rows.append((f"{head} 税基 / base", f"{row['taxable_base']} {ccy}"))
            rows.append((f"{head} 抵亏 / used", f"{row['loss_used']} {ccy}"))
            rows.append((f"{head} 新生亏损 / generated", f"{row['loss_generated']} {ccy}"))
            rows.append((f"{head} 到期核销 / expired", f"{row['loss_expired']} {ccy}"))
            rows.append((f"{head} 应计税额 / assessed", f"{row['assessed']} {ccy}"))
    else:
        rows.append(("所得税 / Income tax", "无适用规则 / No applicable rules"))
    depreciation = tax["depreciation"]
    if depreciation:
        for row in depreciation:
            source = row["base_from"]
            if isinstance(source, str):
                identity = source
            elif isinstance(source, Mapping):
                if source.get("kind") == "upfront_capex_net":
                    identity = f"{source['kind']}:{source.get('tax_category', '')}"
                elif source.get("kind") == "asset":
                    identity = f"asset:{source['id']}"
                else:
                    identity = f"{source.get('kind')}:y={source.get('year')},#{source.get('position')}"
            else:
                identity = str(source)
            cat_or_rule = row.get("tax_category") or ""
            rows.append(
                (
                    f"计税折旧 {cat_or_rule} {identity} y={row['year']} / "
                    f"Depreciation {cat_or_rule} {identity} y={row['year']}",
                    f"{row['amount']} {ccy}",
                )
            )
    else:
        rows.append(("计税折旧 / Depreciation", "无适用规则 / No applicable rules"))
    balances = tax["loss_balances"]
    if balances:
        for row in balances:
            last_year = row["last_usable_year"]
            if last_year is None:
                expiry_note = "Indefinite" if lang == "en" else "无限期"
            else:
                expiry_note = (
                    f"Usable through y={last_year}" if lang == "en" else f"可用至y={last_year}"
                )
            rows.append(
                (
                    f"亏损余额 {row['vintage_id']} y={row['year']} "
                    f"({expiry_note}) / Loss balance",
                    f"{row['amount']} {ccy}",
                )
            )
    else:
        rows.append(("亏损余额 / Loss balances", "无适用规则 / No applicable rules"))
    return rows


_PERSPECTIVE_LABELS: dict[str, tuple[str, str]] = {
    "project": ("项目全投资", "Project investment"),
    "equity": ("资本金投资", "Equity investment"),
}


def _format_perspective(fin: Mapping[str, Any]) -> str:
    """将封存财务评价的 perspective 原样格式化为中英双语展示文本。"""
    raw = fin.get("perspective")
    if not isinstance(raw, str) or not raw:
        return "—"
    pair = _PERSPECTIVE_LABELS.get(raw)
    base = f"{pair[0]} ({raw}) / {pair[1]}" if pair else raw
    desc = fin.get("perspective_description")
    if isinstance(desc, str) and desc:
        return f"{base} — {desc}"
    return base


def _sealed_evaluation_rows(fin: dict[str, Any], *, lang: str = "zh") -> list[tuple[str, Any]]:
    """已封存评价块 → 展示行(纯展示格式化, 不重算、不读最新配置)。

    必需字段直接消费, 缺件自然失败, 不跳行、不回退; 金额均为封存字符
    串原样展示, 不转浮点、不舍入。仅 IRR/回收期数值为领域允许 null
    (状态字段仍必需)。
    """
    evaluation = fin["evaluation"]
    ccy = fin["currency"]
    rows: list[tuple[str, Any]] = [
        ("评价年限 E / Evaluation years", fin["evaluation_years"]),
    ]
    if fin.get("perspective"):
        rows.append(("评价视角 / Evaluation perspective", _format_perspective(fin)))
    rows.extend(
        [
            ("建设期 K(财务时点 t=0..K) / Construction period", fin["construction_period"]),
            ("运营年限 N(第 j 年落 t=K+j) / Operation years", fin["operation_years"]),
            ("币种 / Currency", ccy),
            ("价格口径 / Price basis", fin["price_basis"]),
            ("基年 / Base year", fin["base_year"]),
            ("折现率(冻结) / Discount rate", fin["discount_rate"]),
            (
                "建设总额 C / Construction total",
                f"{fin['construction_total']} {fin['construction_total_unit']}",
            ),
        ]
    )
    for item in fin["payments_applied"]:
        rows.append(
            (
                f"建设付款 t={item['t']} / Payment t={item['t']}",
                f"{item['ratio']} × C = {item['amount']} {ccy}",
            )
        )
    for index, item in enumerate(fin["annual_operation"]):
        rows.append(
            (
                f"运营年第 {index + 1} 年(t={item['financial_year']}) / Year {index + 1}",
                f"能源 {item['energy_net']} − 可变 {item['variable_om']} "
                f"− 固定 {item['fixed_om']} − 维护 {item['maintenance']} "
                f"− 需量 {item['demand_charge']} "
                f"= 净额 {item['net']} {ccy}",
            )
        )
    for item in evaluation["rows"]:
        rows.append(
            (
                f"CF[t={item['year']}] 净额 / Net",
                f"{item['net']} {ccy}",
            )
        )
        rows.append(
            (
                f"CF[t={item['year']}] 贴现/累计/贴现累计",
                f"{item['discounted']} / {item['cumulative']} / "
                f"{item['cumulative_discounted']} {ccy}",
            )
        )
    rows.extend(_sealed_tax_rows(fin, ccy, lang=lang))
    rows.append(("净现值 NPV / NPV", f"{evaluation['npv']} {evaluation['npv_unit']}"))
    irr = evaluation["irr"]
    irr_text = (
        f"{irr} / {evaluation['irr_status']}"
        if irr is not None
        else f"— / {evaluation['irr_status']}"
    )
    rows.append(("内部收益率 IRR / IRR", irr_text))
    for key, label in (("static", "静态回收期"), ("dynamic", "动态回收期")):
        value = evaluation[f"{key}_payback"]
        if value is not None:
            rows.append(
                (
                    f"{label} / {key} payback",
                    f"{value} {evaluation[f'{key}_payback_unit']} / {evaluation[f'{key}_status']}",
                )
            )
        else:
            rows.append((f"{label} / {key} payback", f"— / {evaluation[f'{key}_status']}"))
    return rows


def _write_sealed_construction_units(ws, fin: dict[str, Any]) -> None:
    """原样导出同次解建设决策；状态不由规模推断，规模保留数值与业务单位。"""
    _set_sheet_title(ws, "建设决策（封存）", "Sealed Construction Decisions")
    headers = (
        "建设单元 / Unit ID", "实例 / Instance ID", "建设方式 / Mode",
        "建设状态 / Built", "规划变量 / Planning variable", "规模 / Value", "单位 / Unit",
    )
    _append_row(ws, headers)
    if not fin["construction_units"]:
        _append_row(ws, ("未声明建设单元 / No construction units declared",))
    for unit in fin["construction_units"]:
        for scale in unit["scales"]:
            values = (
                unit["unit_id"], unit["instance_id"], unit["mode"], unit["built"],
                scale["planning_variable_id"], scale["value"], scale["unit"],
            )
            _append_row(ws, values)


def _write_sealed_monthly_demand(ws, fin: dict[str, Any]) -> None:
    """只抄录同次解封存的月账单；不取 max、不乘费率或汇总年费。"""
    _set_sheet_title(ws, "自然月最大容量费账单", "Monthly Max Capacity Bills")
    headers = (
        "实例 / Instance ID", "接口 / Interface ID", "公历年 / Calendar year",
        "公历月 / Calendar month", "财务年 / Financial year",
        "月峰值 / Peak", "峰值单位 / Peak unit", "费率 / Rate",
        "费率单位 / Rate unit", "月费用(原始口径) / Charge (raw)", "币种 / Currency",
    )
    _append_row(ws, headers)
    if not fin["monthly_demand"]:
        _append_row(ws, ("无最大容量费声明 / No max capacity charges",))
    for item in fin["monthly_demand"]:
        values = (
            item.get("instance_id"),
            item.get("interface_id"),
            item["calendar_year"],
            item["calendar_month"], item["financial_year"], item["peak_power"],
            item["peak_unit"], item["rate"]["value"], item["rate"]["unit"],
            item["charge"], fin["currency"],
        )
        _append_row(ws, values)


def _write_sealed_monthly_tiered_bills(ws, fin: dict[str, Any]) -> None:
    """只抄录同次解封存的按月阶梯计价账单。"""
    _set_sheet_title(ws, "按月阶梯计价账单", "Monthly Tiered Bills")
    headers = (
        "实例 / Instance ID", "接口 / Interface ID", "方向 / Direction",
        "公历年 / Calendar year", "公历月 / Calendar month", "财务年 / Financial year",
        "档位 / Tier", "当档用量 / Tier qty", "用量单位 / Qty unit",
        "单价 / Rate", "单价单位 / Rate unit", "当档费用 / Tier charge",
        "月总用量 / Total qty", "月总费用(原始口径) / Total charge (raw)", "币种 / Currency",
    )
    _append_row(ws, headers)
    bills = fin.get("monthly_tiered_bills") or []
    if not bills:
        _append_row(ws, ("无按月阶梯计价账单 / No monthly tiered bills",))
    for bill in bills:
        for tier in bill.get("tiers") or ():
            _append_row(
                ws,
                (
                    bill["instance_id"], bill["interface_id"], bill["direction"],
                    bill["calendar_year"], bill["calendar_month"], bill["financial_year"],
                    tier["tier_index"], tier["quantity"], bill["quantity_unit"],
                    tier["rate"]["value"], tier["rate"]["unit"], tier["charge"],
                    bill["total_quantity"], bill["total_charge"], fin["currency"],
                ),
            )


def _write_sealed_salvage_recoveries(ws, fin: dict[str, Any]) -> None:
    """只抄录同次解封存的期末残值自动回收台账。"""
    _set_sheet_title(ws, "期末残值回收（封存）", "Sealed Salvage Recoveries")
    headers = (
        "资产 / Asset ID", "实例 / Instance ID", "来源分量 / Component",
        "费用项 / Item ID", "回收时点 / t", "回收金额 / Amount", "币种 / Currency",
    )
    _append_row(ws, headers)
    recoveries = fin.get("salvage_recoveries") or []
    if not recoveries:
        _append_row(ws, ("无期末残值回收 / No salvage recoveries",))
    for item in recoveries:
        _append_row(
            ws,
            (
                item["asset_id"], item.get("instance_id"), item["component"],
                item.get("item_id"), item["t"], item["amount"], fin["currency"],
            ),
        )


def _write_sealed_cost_items(ws, fin: dict[str, Any]) -> None:
    """Copy frozen device/port economic items, not another expense or recomputed tax basis."""
    _set_sheet_title(ws, "设备与端口经济明细（封存）", "Sealed Cost & Revenue Items")
    headers = (
        "实例 / Instance ID", "分量 / Component", "费用项 / Item ID", "端口 / Interface ID",
        "财税科目 / Tax category", "期间轴 / Axis", "期间 / Period", "原额 / Raw",
        "含税额 / Gross", "可抵进项 / Deductible input", "销项税额 / Output tax",
        "净基础 / Net basis", "净收入 / Net revenue", "单位 / Unit",
    )
    _append_row(ws, headers)
    if not fin["cost_items"]:
        _append_row(ws, ("无适用经济明细 / No applicable cost items",))
    for item in fin["cost_items"]:
        _append_row(
            ws,
            (
                item["instance_id"],
                item["component"],
                item.get("item_id"),
                item.get("interface_id"),
                item.get("tax_category"),
                item["axis"],
                item["period"],
                item["raw"],
                item["gross"],
                item.get("deductible_input", "0"),
                item.get("output_tax", "0"),
                item.get("net_basis", "0"),
                item.get("net_revenue", "0"),
                item["unit"],
            ),
        )


def _write_sealed_amounts(ws, fin: dict[str, Any]) -> None:
    """Copy each declared scalar/year/month value with its own unit, without totals."""
    _set_sheet_title(ws, "命名金额（封存）", "Sealed Named Amounts")
    headers = (
        "金额 / Amount ID", "期间轴 / Axis", "期间 / Period", "金额 / Value", "单位 / Unit",
    )
    _append_row(ws, headers)
    if not fin["amounts"]:
        _append_row(ws, ("无适用命名金额 / No applicable named amounts",))
    for item in fin["amounts"]:
        for period in item["values"]:
            values = (item["id"], item["axis"], period["period"], period["value"], item["unit"])
            _append_row(ws, values)


def _write_frozen_relation_table(ws, headers: tuple[str, ...], rows: list[tuple[Any, ...]]) -> None:
    """Display each frozen row verbatim; no amount parsing, totals or tax inference."""
    _append_row(ws, headers)
    if not rows:
        _append_row(ws, ("无适用项 / No applicable items",))
    for values in rows:
        _append_row(ws, values)


_SHEET_ILLEGAL_CHARS_RE = re.compile(r"[\\/:*?\[\]]")
_FINANCIAL_CONTRACT_REF = "ies.financial-evaluation@1.0.0"


def _make_unique_sheet_name(raw_title: str, used_lower: set[str]) -> str:
    """规范化工作表名：过滤非法字符、限制 31 字符并保持大小写不敏感唯一。"""
    cleaned = _SHEET_ILLEGAL_CHARS_RE.sub("_", str(raw_title or "")).strip().strip("'")
    if not cleaned:
        cleaned = "Evaluator"
    base = cleaned[:31].rstrip("'") or "Evaluator"
    candidate = base
    suffix_idx = 2
    while candidate.lower() in used_lower:
        suffix = f"_{suffix_idx}"
        prefix = base[: 31 - len(suffix)].rstrip("'") or "Eval"
        candidate = f"{prefix}{suffix}"
        suffix_idx += 1
    used_lower.add(candidate.lower())
    return candidate


def _resolve_report_display_text(value: Any, lang: str = "zh") -> str:
    """Resolve plain string or ``{"zh-CN"?, "en-US"?}`` localized text for Excel export."""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, Mapping):
        primary = "zh-CN" if lang == "zh" else "en-US"
        fallback = "en-US" if lang == "zh" else "zh-CN"
        for key in (primary, fallback):
            candidate = value.get(key)
            if isinstance(candidate, str) and candidate:
                return candidate
        return ""
    return str(value)


def _resolve_report_table_cell(cell: Any, lang: str = "zh") -> Any:
    """Preserve scalar numbers/booleans/None while localizing bilingual text cells."""
    if isinstance(cell, Mapping) and ("zh-CN" in cell or "en-US" in cell):
        return _resolve_report_display_text(cell, lang)
    return cell


def _extract_evaluator_sheet_items(
    evidence_content: Mapping[str, Any],
    *,
    lang: str = "zh",
) -> list[dict[str, Any]]:
    """收集非财务后置评价器结果（按产出契约过滤主财务评价器，禁止硬编码插件 ID）。"""
    reports_by_eval: dict[str, Mapping[str, Any]] = {}
    for rep in evidence_content.get("evaluation_reports") or ():
        if isinstance(rep, Mapping) and isinstance(rep.get("evaluator"), str):
            reports_by_eval[rep["evaluator"]] = rep

    items: list[dict[str, Any]] = []
    for entry in evidence_content.get("evaluator_results") or ():
        if not isinstance(entry, Mapping):
            continue
        evaluator_ref = str(entry.get("evaluator") or "")
        contract = entry.get("contract")
        produces = entry.get("produces") or ()
        if contract == _FINANCIAL_CONTRACT_REF or (
            isinstance(produces, (list, tuple)) and _FINANCIAL_CONTRACT_REF in produces
        ):
            reports_by_eval.pop(evaluator_ref, None)
            continue
        report = reports_by_eval.pop(evaluator_ref, None)
        resolved_title = (
            _resolve_report_display_text(report.get("title"), lang)
            if isinstance(report, Mapping) and report.get("title") is not None
            else ""
        )
        raw_summary = report.get("summary") if isinstance(report, Mapping) else None
        resolved_summary = (
            _resolve_report_display_text(raw_summary, lang) if raw_summary is not None else None
        )
        items.append(
            {
                "evaluator": evaluator_ref or "unknown",
                "status": entry.get("status") or "evaluated",
                "contract": contract,
                "error": entry.get("error"),
                "title": resolved_title or evaluator_ref or "第三方评价 / Evaluator",
                "summary": resolved_summary or None,
                "metrics": report.get("metrics") if isinstance(report, Mapping) else None,
                "tables": report.get("tables") if isinstance(report, Mapping) else None,
            }
        )

    for evaluator_ref, report in reports_by_eval.items():
        resolved_title = _resolve_report_display_text(report.get("title"), lang)
        raw_summary = report.get("summary")
        resolved_summary = (
            _resolve_report_display_text(raw_summary, lang) if raw_summary is not None else None
        )
        items.append(
            {
                "evaluator": evaluator_ref,
                "status": "succeeded",
                "contract": "ies.evaluation-report@1.0.0",
                "error": None,
                "title": resolved_title or evaluator_ref,
                "summary": resolved_summary or None,
                "metrics": report.get("metrics"),
                "tables": report.get("tables"),
            }
        )
    return items


def _write_non_financial_evaluator_sheets(
    wb: Workbook,
    evidence_content: Mapping[str, Any],
    *,
    lang: str = "zh",
) -> None:
    """为非财务规范评价报告生成独立工作表（保留官方财务表原样不变）。"""
    items = _extract_evaluator_sheet_items(evidence_content, lang=lang)
    if not items:
        return
    used_lower = {name.lower() for name in wb.sheetnames}
    for item in items:
        raw_name = str(item.get("title") or item["evaluator"])
        sheet_name = _make_unique_sheet_name(raw_name, used_lower)
        ws = wb.create_sheet(sheet_name)
        _set_sheet_title(ws, str(item["title"]), str(item["evaluator"]))
        meta_rows: list[tuple[str, Any]] = [
            ("评价器 / Evaluator", item["evaluator"]),
            ("状态 / Status", item["status"]),
            ("输出契约 / Contract", item.get("contract") or "—"),
        ]
        if item.get("summary"):
            meta_rows.append(("摘要 / Summary", item["summary"]))
        if item.get("error"):
            err = item["error"]
            err_msg = err.get("message") if isinstance(err, Mapping) and err.get("message") else err
            meta_rows.append(("错误信息 / Error", err_msg))
        _write_kv(ws, meta_rows, blank_row=False)

        metrics = item.get("metrics")
        if isinstance(metrics, list) and metrics:
            ws.append(())
            m_title = WriteOnlyCell(ws, value="指标明细 / Metrics")
            m_title.data_type = "s"
            m_title.font = Font(bold=True)
            ws.append((m_title,))
            _append_row(ws, ("指标 ID / ID", "指标 / Metric", "值 / Value", "单位 / Unit"))
            for m in metrics:
                if not isinstance(m, Mapping):
                    continue
                mval = m["value"]
                _append_row(
                    ws,
                    (
                        str(m["id"]),
                        _resolve_report_display_text(m["label"], lang),
                        "—" if mval is None else mval,
                        str(m["unit"]),
                    ),
                )

        tables = item.get("tables")
        if isinstance(tables, list):
            for tbl in tables:
                if not isinstance(tbl, Mapping):
                    continue
                cols = tbl.get("columns") or []
                headers: list[Any] = []
                for col in cols:
                    if not isinstance(col, Mapping):
                        continue
                    label = _resolve_report_display_text(col["label"], lang)
                    unit = col.get("unit")
                    headers.append(f"{label} ({unit})" if unit else label)
                if not headers:
                    continue
                ws.append(())
                raw_title = _resolve_report_display_text(tbl.get("title"), lang) or str(
                    tbl.get("id") or "Table"
                )
                t_title = WriteOnlyCell(ws, value=raw_title)
                t_title.data_type = "s"
                t_title.font = Font(bold=True)
                ws.append((t_title,))
                _append_row(ws, tuple(headers))
                for row in tbl.get("rows") or ():
                    if isinstance(row, (list, tuple)):
                        _append_row(
                            ws,
                            tuple(_resolve_report_table_cell(cell, lang) for cell in row),
                        )


def _excel_sheet_name(name_zh: str, name_en: str, lang: str) -> str:
    return name_en if lang == "en" else name_zh


def _write_sealed_transactions(wb, fin: dict[str, Any], *, lang: str = "zh") -> None:
    """Separate occurrence, payment, asset, book value and tax facts, including post-horizon records."""
    ccy = fin["currency"]
    movements = fin["cash_movements"]
    ws = wb.create_sheet(_excel_sheet_name("收付发生项", "Cash Movement Occurrences", lang))
    _set_sheet_title(ws, "收付发生项（封存）", "Sealed Cash Movement Occurrences")
    _write_frozen_relation_table(ws, (
        "发生项 / ID", "轴 / Axis", "发生期间 / Period", "方向 / Direction",
        "财税科目 / Tax category", "原额 / Raw", "含税额 / Gross",
        "可抵进项 / Deductible input", "净基础 / Net basis",
        "销项税额 / Output tax", "净收入 / Net revenue", "期末未收付 / End unpaid", "币种 / Currency",
    ), [
        (
            item["id"], item["axis"], item["period"], item["direction"],
            item.get("tax_category") or item.get("price_basis") or "",
            item["raw"], item["gross"], item["deductible_input"], item["net_basis"],
            item["output_tax"], item["net_revenue"], item["end_unpaid"], ccy,
        )
        for item in movements
    ])

    payment_rows = []
    for item in movements:
        for position, payment in enumerate(item["payments"], 1):
            at = payment["at"]
            period = at["year"] if at["kind"] == "financial_year" else at["month"]
            payment_rows.append((
                item["id"], item["axis"], item["period"], position, at["kind"], period,
                payment["ratio"], payment["amount"], ccy,
            ))
    ws = wb.create_sheet(_excel_sheet_name("收付支付计划", "Payment Schedule", lang))
    _set_sheet_title(ws, "收付支付计划（含期外）", "Sealed Payments Including Post-horizon")
    _write_frozen_relation_table(ws, (
        "发生项 / ID", "发生轴 / Occurrence axis", "发生期间 / Occurrence period", "顺序 / Position",
        "支付轴 / Payment axis", "支付期间 / Payment period", "比例 / Ratio", "金额 / Amount",
        "币种 / Currency",
    ), payment_rows)

    asset_rows = []
    book_rows = []
    for asset in fin["assets"]:
        at = asset["capitalized_at"]
        period = at["year"] if at["kind"] == "financial_year" else at["month"]
        asset_rows.append((
            asset["id"], asset.get("tax_category", ""), asset["basis"],
            at["kind"], period, asset["available_from"], ccy,
        ))
        book_rows.extend((asset["id"], value["year"], value["value"], ccy) for value in asset["book_values"])
    ws = wb.create_sheet(_excel_sheet_name("资产基础", "Asset Bases", lang))
    _set_sheet_title(ws, "资产基础（封存，非新增付款）", "Sealed Asset Bases, Not Additional Payments")
    _write_frozen_relation_table(ws, (
        "资产 / ID", "财税科目 / Tax category", "净基础 / Basis", "资本化轴 / Capitalization axis",
        "资本化期间 / Capitalization period", "可开始计提运营年 / First available operating year",
        "币种 / Currency",
    ), asset_rows)
    ws = wb.create_sheet(_excel_sheet_name("资产账面值", "Asset Book Values", lang))
    _set_sheet_title(ws, "资产账面值（非回收现金）", "Sealed Book Values, Not Cash Recoveries")
    _write_frozen_relation_table(ws, (
        "资产 / ID", "评价年 / Financial year", "账面值 / Book value", "币种 / Currency",
    ), book_rows)

    vat_cat_rows = fin["tax_cash"].get("vat_categories") or []
    ws = wb.create_sheet(_excel_sheet_name("科目级增值税", "Category VAT", lang))
    _set_sheet_title(ws, "科目级增值税确认（非池实缴）", "Category VAT Recognition, Not Pool Payments")
    _write_frozen_relation_table(ws, (
        "财税科目 / Tax category", "池 / Pool", "确认月 / Month", "销项税额 / Output tax",
        "可抵进项 / Deductible input", "币种 / Currency",
    ), [
        (
            row.get("tax_category"),
            row["pool"], row["month"], row["output_tax"], row["deductible_input"], ccy,
        )
        for row in vat_cat_rows
    ])
    ws = wb.create_sheet(_excel_sheet_name("派生税费", "Derived Taxes", lang))
    _set_sheet_title(ws, "派生税费（应计与支付）", "Sealed Derived Tax Accruals and Payments")
    _write_frozen_relation_table(ws, (
        "附加税 / Surtax", "轴 / Axis", "应计期间 / Accrual period", "应计税额 / Assessed",
        "支付期间 / Payment period", "支付税额 / Paid", "币种 / Currency",
    ), [
        (
            row.get("surtax_id"),
            row["axis"], row["period"], row["assessed"], row["payment_period"], row["paid"], ccy,
        )
        for row in fin["tax_cash"]["derived"]
    ])


def export_excel(
    db: Session,
    user: UserRecord,
    project_id: int,
    evidence_package_id: int,
    lang: str = "zh",
) -> bytes:
    """导出固定模板 Excel 报告(查看者可导出,
    domain-model §快照、任务和结果 / contracts §公共文件契约 / REQ-EXPORT-001)。

    - 固定引用给定证据包, 导出时不重新求解(11.2);
    - 标题中英双语(默认简体中文); 内容: 项目版本/计算快照/数据版本/计算配置/
      算法/结果状态/并联评价器结果与自描述评价报告/设备配置/财务摘要与封存明细;
    - 注明适用单位与数据来源(数据集版本/溯源/许可证)。
    """
    ensure_access(db, user, project_id, "export_excel")
    project = project_domain.require_project(db, project_id)
    evidence = results_domain.get_evidence(db, evidence_package_id)
    if evidence is None:
        raise NotFoundError(
            "证据包不存在",
            params={"evidence_package_id": evidence_package_id},
            location={"object_type": "evidence_packages", "object_id": evidence_package_id},
        )
    task = tasks_domain.get_task(db, evidence.task_id)
    if task is None or task.project_id != project_id:
        raise NotFoundError(
            "证据包不属于该项目",
            params={"evidence_package_id": evidence_package_id},
        )
    snapshot = tasks_domain.get_snapshot(db, evidence.calc_snapshot_id) if evidence.calc_snapshot_id else None
    # Equipment and version metadata belong to the exported task snapshot,
    # never the project's subsequently edited/current version.
    version = (
        project_domain.get_version(db, project_id, snapshot.project_version_id)
        if snapshot is not None
        else None
    )
    version_content: dict = {}
    if version is not None:
        version_content = _load_content_object(db, version.content_object_id)
    evidence_content = read_evidence_content(db, evidence)
    compute = results_domain.evidence_inner(evidence_content).get("compute_result")
    solver_summary = compute["outputs"].get("solver_summary") if compute is not None else None

    # 数据版本(计算快照绑定的数据集版本 + 溯源/许可证)
    dataset_rows: list[dict[str, Any]] = []
    dvid_list = (snapshot.dataset_version_ids if snapshot else None) or []
    for dvid in dvid_list:
        dver = dataset_domain.get_version(db, int(dvid))
        if dver is None:
            continue
        dset = dataset_domain.get_dataset(db, dver.dataset_id)
        dataset_rows.append(
            {
                "dataset": dset.name if dset else dver.dataset_id,
                "version_no": dver.version_no,
                "resolution": dver.resolution,
                "provenance": dver.provenance,
                "license": dver.license,
            }
        )

    wb = Workbook(write_only=True)
    ws = wb.create_sheet(_excel_sheet_name("报告总览", "Report Overview", lang))
    if solver_summary is not None:
        solver_sheet = wb.create_sheet(_excel_sheet_name("求解状态", "Solver Status", lang))
        _set_sheet_title(solver_sheet, "求解状态（封存）", "Sealed Solver Status")
        _write_kv(solver_sheet, [
            ("终止原因 / Termination", solver_summary["termination_reason"]),
            ("数学状态 / Mathematical status", solver_summary["math_status"]),
            ("有可行解 / Feasible solution", solver_summary["has_feasible_solution"]),
            ("目标值 / Objective", solver_summary["objective_value"]),
            ("目标单位 / Objective unit", solver_summary["objective_unit"]),
            ("最优界 / Best bound", solver_summary["best_bound"]),
            ("求解器相对间隙 / Solver relative gap", solver_summary["relative_gap"]),
            ("已证明最优 / Optimality proven", solver_summary["math_status"] == "solved"),
        ])
    # 固定标题: 中英双语(默认简体中文在前)
    title = WriteOnlyCell(ws, value="pIES 项目结果报告 / pIES Project Result Report")
    title.data_type = "s"
    title.font = Font(bold=True, size=14)
    ws.append((title,))
    lang_label = "简体中文" if lang != "en" else "English"
    _append_row(ws, (f"生成语言: {lang_label} / Language: {lang}",))

    overview: list[tuple[str, Any]] = []
    overview.append(("项目名称 / Project name", project.name))
    overview.append(("项目状态 / Project status", project.status))
    overview.append(("币种 / Currency", project.currency))
    if version is not None:
        overview.append(("项目版本 / Project version", f"#{version.version_no} {version.name}"))
        overview.append(("版本说明 / Version reason", version.reason))
        overview.append(("版本内容对象 / Version content object", f"#{version.content_object_id}"))
    else:
        overview.append(("项目版本 / Project version", "—"))
    if snapshot is not None:
        overview.append(("计算快照 / Calc snapshot", f"#{snapshot.id}"))
        overview.append(("程序版本 / Program version", snapshot.program_version))
        overview.append(("随机种子 / Random seed", snapshot.random_seed))
    else:
        overview.append(("计算快照 / Calc snapshot", "—"))
    overview.append(("数据版本 / Data versions", len(dataset_rows)))
    calc_config = snapshot.calc_config_snapshot if snapshot else {}
    algorithm = calc_config.get("algorithm") or calc_config.get("solver")
    overview.append(("算法 / Algorithm", algorithm or "—"))
    overview.append(("结果状态 / Result status", task.status))
    overview.append(("计算任务 / Task ID", task.id))
    overview.append(("业务结局 / Business outcome", task.business_outcome or "—"))
    overview.append(("证据包状态 / Evidence status", evidence.status))
    overview.append(("关联标识 / Reference", f"evidence_package={evidence.id}"))
    eval_entries = evidence_content.get("evaluator_results") or []
    if isinstance(eval_entries, list) and eval_entries:
        eval_summary = "; ".join(
            f"{entry.get('evaluator', '—')}: {entry.get('status', '—')}"
            for entry in eval_entries
            if isinstance(entry, Mapping)
        )
        overview.append(("评价器执行 / Evaluators", eval_summary or "—"))
    _write_kv(ws, overview, blank_row=False)
    ws.append(())
    note = WriteOnlyCell(ws,
        value="本报告固定引用不可变证据包, 导出时不重新求解 / "
        "This report references a fixed immutable evidence package; no re-solve on export.",
    )
    note.data_type = "s"
    note.font = Font(italic=True)
    ws.append((note,))
    if lang == "en":
        _append_row(
            ws,
            (
                "Units: Refer to each summary table note "
                "(e.g., kWh, MW, °C, currency/kWh, kgCO₂/kWh).",
            ),
        )
    else:
        _append_row(
            ws,
            ("适用单位 / Units: 指标单位以各摘要表注记为准(如 kWh、MW、°C、元/kWh、kgCO₂/kWh)。",),
        )

    def _format_dataset_source(item: Mapping[str, Any]) -> str:
        prov = item.get("provenance")
        note = prov.get("conversion_note") if isinstance(prov, Mapping) else None
        if lang == "en":
            note_part = f", note: {note}" if isinstance(note, str) and note else ""
            return (
                f"{item['dataset']} v{item['version_no']} "
                f"({item['resolution']}, license: {item['license'] or '—'}{note_part})"
            )
        note_part = f", 说明 {note}" if isinstance(note, str) and note else ""
        return (
            f"{item['dataset']} v{item['version_no']}"
            f"({item['resolution']}, 许可证 {item['license'] or '—'}{note_part})"
        )

    if lang == "en":
        _append_row(ws, ("Data sources: "
            + (
                "; ".join(_format_dataset_source(d) for d in dataset_rows)
                or "No bound dataset versions"
            ),))
    else:
        _append_row(ws, ("数据来源 / Data sources: "
            + (
                "; ".join(_format_dataset_source(d) for d in dataset_rows)
                or "无绑定数据版本"
            ),))
    if dataset_rows:
        ws.append(())
        ds_title = WriteOnlyCell(ws, value="绑定数据版本明细 / Bound Dataset Versions")
        ds_title.data_type = "s"
        ds_title.font = Font(bold=True)
        ws.append((ds_title,))
        _append_row(
            ws,
            (
                "数据集 / Dataset",
                "版本 / Version",
                "分辨率 / Resolution",
                "许可证 / License",
                "转换说明 / Conversion note",
            ),
        )
        for item in dataset_rows:
            prov = item.get("provenance")
            note_val = prov.get("conversion_note") if isinstance(prov, Mapping) else None
            _append_row(
                ws,
                (
                    str(item["dataset"]),
                    f"v{item['version_no']}",
                    str(item["resolution"]),
                    str(item["license"] or "—"),
                    note_val if isinstance(note_val, str) and note_val else "—",
                ),
            )

    # 设备配置(来自版本内容模型, 按确定性 ID 完整导出、零截断, Slice 3B.4)
    dev_sheet = wb.create_sheet(_excel_sheet_name("设备配置", "Equipment Config", lang))
    _set_sheet_title(dev_sheet, "设备配置", "Equipment Configuration")
    model_block = version_content.get("model") if isinstance(version_content.get("model"), Mapping) else {}
    raw_devices = model_block.get("devices") or []
    devices_sorted = sorted(
        (d for d in raw_devices if isinstance(d, Mapping)),
        key=lambda d: str(d.get("id") or d.get("name") or ""),
    )
    if devices_sorted:
        _append_row(
            dev_sheet,
            (
                "设备 ID / Instance ID",
                "名称 / Name",
                "类型 / Type",
                "资产属性 / Asset origin",
                "完整参数 / Full parameters",
                "声明式方程 / Equations",
                "完整经济配置 / Full economics",
            ),
        )
        for dev in devices_sorted:
            props = {
                k: v.get("value") if isinstance(v, dict) and "value" in v else v
                for k, v in (dev.get("properties") or {}).items()
            }
            proto = dev.get("source_prototype")
            type_name = (
                (proto.get("id") if isinstance(proto, dict) else None)
                or dev.get("asset_origin")
                or "—"
            )
            equations = dev.get("equations")
            economics = dev.get("economics")
            _append_row(
                dev_sheet,
                (
                    str(dev.get("id") or dev.get("name") or "—"),
                    str(dev.get("name") or "—"),
                    str(type_name),
                    str(dev.get("asset_origin") or "—"),
                    json.dumps(props, ensure_ascii=False, sort_keys=True),
                    json.dumps(equations, ensure_ascii=False, sort_keys=True) if equations else "—",
                    json.dumps(economics, ensure_ascii=False, sort_keys=True) if economics else "—",
                ),
            )
    else:
        dev_sheet.append(())
        _append_row(dev_sheet, ("无设备配置 / No equipment",))

    # 拓扑连线表(Slice 3B.4: 确定性顺序)
    conn_sheet = wb.create_sheet(_excel_sheet_name("拓扑连线", "Topology Links", lang))
    _set_sheet_title(conn_sheet, "拓扑连线", "Topology Connections")
    raw_conns = model_block.get("connections") or model_block.get("links") or []
    conns_sorted = sorted(
        (c for c in raw_conns if isinstance(c, Mapping)),
        key=lambda c: json.dumps(c, ensure_ascii=False, sort_keys=True),
    )
    if conns_sorted:
        _append_row(
            conn_sheet,
            ("源节点 / From", "源端口 / From port", "目标节点 / To", "目标端口 / To port", "载体 / Carrier"),
        )
        for conn_item in conns_sorted:
            src = conn_item.get("from") or conn_item.get("source")
            dst = conn_item.get("to") or conn_item.get("target")
            if isinstance(src, Mapping):
                src_dev, src_port = src.get("device") or src.get("instance_id"), src.get("interface")
            else:
                src_dev, src_port = src, conn_item.get("from_interface") or conn_item.get("source_port")
            if isinstance(dst, Mapping):
                dst_dev, dst_port = dst.get("device") or dst.get("instance_id"), dst.get("interface")
            else:
                dst_dev, dst_port = dst, conn_item.get("to_interface") or conn_item.get("target_port")
            _append_row(
                conn_sheet,
                (
                    str(src_dev or "—"),
                    str(src_port or "—"),
                    str(dst_dev or "—"),
                    str(dst_port or "—"),
                    str(conn_item.get("carrier") or "—"),
                ),
            )
    else:
        conn_sheet.append(())
        _append_row(conn_sheet, ("无拓扑连线 / No connections",))

    # 规划变量与分期约束实算值(Slice 3B.4: 区分 0 / — / infeasible / failed 四类语义)
    plan_sheet = wb.create_sheet(_excel_sheet_name("规划与约束", "Planning & Constraints", lang))
    _set_sheet_title(plan_sheet, "规划变量与约束（含 period_relation 实算值）", "Planning & Constraints")
    inner_outputs = (compute or {}).get("outputs") if isinstance(compute, Mapping) else {}
    solution_block = inner_outputs.get("solution") if isinstance(inner_outputs, Mapping) else {}
    sol_ext = solution_block.get("extensions") if isinstance(solution_block, Mapping) else {}
    period_ext = sol_ext.get("ies.period_constraints") if isinstance(sol_ext, Mapping) else None
    planning_cfg = (
        version_content.get("planning")
        if isinstance(version_content.get("planning"), Mapping)
        else {}
    )
    _append_row(
        plan_sheet,
        (
            "类型 / Category",
            "ID",
            "期间 / Period",
            "下界或左值 / Lower or LHS",
            "上界或右值 / Upper or RHS",
            "裕度 / Slack",
            "是否触顶 / Binding",
            "说明 / Detail",
        ),
    )
    if isinstance(planning_cfg.get("variables"), Mapping):
        for vid in sorted(planning_cfg["variables"]):
            vdef = planning_cfg["variables"][vid]
            if not isinstance(vdef, Mapping):
                continue
            lb = vdef.get("lower_bound")
            ub = vdef.get("upper_bound")
            _append_row(
                plan_sheet,
                (
                    "variable",
                    str(vid),
                    "—",
                    lb if lb is not None else "—",
                    ub if ub is not None else "—",
                    "—",
                    "—",
                    json.dumps(vdef, ensure_ascii=False, sort_keys=True),
                ),
            )
    if isinstance(period_ext, list):
        for row in period_ext:
            if not isinstance(row, Mapping):
                continue
            _append_row(
                plan_sheet,
                (
                    "period_relation",
                    str(row.get("constraint_id") or row.get("id") or "—"),
                    str(row.get("period") if row.get("period") is not None else "—"),
                    row.get("lhs_value") if row.get("lhs_value") is not None else "—",
                    row.get("rhs_value") if row.get("rhs_value") is not None else "—",
                    row.get("slack") if row.get("slack") is not None else "—",
                    row.get("binding") if row.get("binding") is not None else "—",
                    str(row.get("unit") or "—"),
                ),
            )
    # 语义图例与 Excel 单表物理行数上限提示
    plan_sheet.append(())
    _append_row(
        plan_sheet,
        (
            "语义说明 / Value Semantics",
            "真实零值 = 0; 未配置/不适用 = —; 数学无解/越界 = infeasible / out_of_domain; "
            "评价失败/超时/跳过 = failed / timed_out / skipped; "
            "Excel 单表上限 = 1,048,576 行",
        ),
    )

    # 数据集 # note.* 完整键值明细与评价器版本/参数台账(Slice 3B.4)
    meta_sheet = wb.create_sheet(_excel_sheet_name("溯源与评价器", "Provenance & Evaluators", lang))
    _set_sheet_title(meta_sheet, "数据集 # note.* 元数据与评价器冻结参数", "Dataset Notes & Evaluators")
    _append_row(meta_sheet, ("类别 / Category", "名称 / Name", "键 / Key", "值 / Value"))
    for item in dataset_rows:
        prov = item.get("provenance")
        notes = prov.get("notes") if isinstance(prov, Mapping) else None
        if isinstance(notes, Mapping):
            for nk in sorted(notes):
                _append_row(
                    meta_sheet,
                    ("dataset_note", f"{item['dataset']} v{item['version_no']}", str(nk), str(notes[nk])),
                )
    if isinstance(eval_entries, list):
        for entry in eval_entries:
            if not isinstance(entry, Mapping):
                continue
            ev_status = str(entry.get("status") or "—")
            _append_row(
                meta_sheet,
                (
                    "evaluator",
                    str(entry.get("evaluator") or "—"),
                    "status",
                    ev_status,
                ),
            )
            if entry.get("parameters") is not None:
                _append_row(
                    meta_sheet,
                    (
                        "evaluator_params",
                        str(entry.get("evaluator") or "—"),
                        "parameters",
                        json.dumps(entry["parameters"], ensure_ascii=False, sort_keys=True),
                    ),
                )
    _append_row(meta_sheet, ("reference", f"evidence_package={evidence.id}", "task_id", task.id))

    # 财务摘要(来自封存的 financial_evaluation 证据块, 固定引用, 不重新求解)
    fin_section = evidence_content.get("financial_evaluation")
    ws_s = wb.create_sheet(_excel_sheet_name("财务摘要", "Financial Summary", lang))
    _set_sheet_title(ws_s, "财务摘要", "Financial Summary")
    if _is_sealed_evaluation(fin_section):
        rows = _sealed_evaluation_rows(fin_section, lang=lang)
        _write_kv(ws_s, rows if rows else [("无摘要数据 / No summary data", "—")])
        construction_sheet = wb.create_sheet(_excel_sheet_name("建设决策", "Construction Decisions", lang))
        _write_sealed_construction_units(construction_sheet, fin_section)
        demand_sheet = wb.create_sheet(_excel_sheet_name("最大容量费账单", "Max Capacity Charges", lang))
        _write_sealed_monthly_demand(demand_sheet, fin_section)
        tiered_sheet = wb.create_sheet(_excel_sheet_name("阶梯计价账单", "Tiered Billing", lang))
        _write_sealed_monthly_tiered_bills(tiered_sheet, fin_section)
        salvage_sheet = wb.create_sheet(_excel_sheet_name("期末残值回收", "Salvage Recoveries", lang))
        _write_sealed_salvage_recoveries(salvage_sheet, fin_section)
        item_sheet = wb.create_sheet(_excel_sheet_name("经济明细", "Economic Line Items", lang))
        _write_sealed_cost_items(item_sheet, fin_section)
        amount_sheet = wb.create_sheet(_excel_sheet_name("命名金额", "Named Amounts", lang))
        _write_sealed_amounts(amount_sheet, fin_section)
        _write_sealed_transactions(wb, fin_section, lang=lang)
    else:
        _write_kv(ws_s, [("无摘要数据 / No summary data", "—")])

    _write_non_financial_evaluator_sheets(wb, evidence_content, lang=lang)

    refs = evidence_content.get("hourly_refs") or []
    if refs:
        write_hourly_sheets(db, wb, refs, lang=lang)

    buf = io.BytesIO()
    wb.save(buf)
    _audit_entry(
        db,
        user.id,
        audit_domain.AUDIT_PROJECT_EXPORTED,
        "project",
        project.id,
        result={"kind": "excel", "evidence_package_id": evidence.id},
        extra={"lang": lang},
    )
    return buf.getvalue()
