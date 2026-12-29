"""本地生态算法插件包上传、安全解压、受控构建、断网双模式自检、审批与并发安全卸载用例。"""

from __future__ import annotations

import io
import json
import logging
import shutil
import stat
import time
import uuid
import zipfile
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from functools import lru_cache
from pathlib import Path, PurePosixPath
from typing import Any

from contracts import public_format
from jsonschema import Draft202012Validator
from sqlalchemy.orm import Session

from iesplan import __version__
from iesplan import audit as audit_domain
from iesplan import ecosystem as ecosystem_domain
from iesplan.application.ecosystem.common import (
    extract_docs_and_media_from_files,
    initial_approval_status,
    is_admin_user,
    require_admin,
    serialize_artifact,
    validate_artifact_stable_id,
)
from iesplan.application.ecosystem.compat import (
    check_pies_compatibility,
    check_plugin_contracts_compatibility,
)
from iesplan.computation.contracts.common import check_finite_json, validate_parameters_schema
from iesplan.computation.contracts.compatibility import (
    FINANCIAL_EVALUATION_CONTRACT,
    StagePluginSpec,
)
from iesplan.computation.parameter_bindings import (
    ParameterBindingError,
    validate_plugin_manifest_semantics,
)
from iesplan.computation.runtime.job_runner_client import (
    JobRunnerClientError,
    StartStageSpec,
)
from iesplan.config import settings as app_settings
from iesplan.core.errors import AppError
from iesplan.core.schemas import load_contract_schema
from iesplan.core.yamlmini import load as _yaml_load
from iesplan.devices import from_dict as device_from_dict
from iesplan.devices import to_dict as device_to_dict
from iesplan.ecosystem import (
    PLUGIN_KINDS,
    SOURCE_ORIGINS,
    EcosystemArtifactNotFoundError,
    EcosystemConflictError,
    EcosystemValidationError,
    LocalArtifactRecord,
)
from iesplan.identity.contracts import UserRecord
from iesplan.storage import attach, detach, find_refs_by_owner, get_object, put_object

logger = logging.getLogger(__name__)

PLUGIN_ARCHIVE_MEDIA_TYPE = "application/zip"
_MAX_ZIP_BYTES = public_format.MAX_PLUGIN_ZIP_COMPRESSED_BYTES
MAX_PLUGIN_ZIP_BYTES = _MAX_ZIP_BYTES
_MAX_UNZIPPED_BYTES = public_format.MAX_PLUGIN_ZIP_UNCOMPRESSED_BYTES
_MAX_ZIP_ENTRIES = public_format.MAX_PLUGIN_ZIP_ENTRIES
_FIXED_ZIP_DATE_TIME = (2020, 1, 1, 0, 0, 0)
_FORBIDDEN_FILES = frozenset({"Dockerfile", ".dockerignore"})
_TERMINAL_STAGE_STATUSES = frozenset({"exited", "dead"})

_DEFAULT_SINGLE_OUTPUT_FILES: dict[str, str] = {
    "data_generator": "output.csv",
    "solver": "primal_solution.json",
    "algorithm": "solution.json",
}


@lru_cache(maxsize=1)
def _load_plugin_schema() -> dict[str, Any]:
    return load_contract_schema("plugin-1.0.0.schema.json")


def _default_plugin_source_root() -> Path:
    return Path(app_settings.data_dir) / "plugin_builds"


def _default_stage_root() -> Path:
    return Path(app_settings.stage_root)


def _normalize_zip_rel(raw_name: str, *, is_dir: bool) -> str | None:
    if not raw_name or "\\" in raw_name or raw_name.startswith("/"):
        raise EcosystemValidationError(
            f"ZIP 条目路径非法: {raw_name!r}", params={"entry": raw_name}
        )
    trimmed = raw_name.rstrip("/") if is_dir else raw_name
    if trimmed in ("", "."):
        if is_dir:
            return None
        raise EcosystemValidationError(f"ZIP 条目路径非法: {raw_name!r}")
    parts = [p for p in trimmed.split("/") if p != "."]
    if not parts or any(p in ("", "..") for p in parts):
        raise EcosystemValidationError(
            f"ZIP 条目路径越权: {raw_name!r}", params={"entry": raw_name}
        )
    rel = "/".join(parts)
    if rel in _FORBIDDEN_FILES or parts[-1] in _FORBIDDEN_FILES:
        raise EcosystemValidationError(
            f"插件包禁止自带 {parts[-1]}", params={"entry": raw_name}
        )
    return rel


def _check_archive_tree_conflicts(files: Mapping[str, Any], dirs: set[str]) -> None:
    """拒绝归档内同一路径既作为文件又作为目录（含父目录前缀与大小写冲突）。"""
    dir_lower: dict[str, str] = {}
    for d in sorted(dirs):
        parts = d.split("/")
        for i in range(1, len(parts) + 1):
            prefix = "/".join(parts[:i])
            dir_lower.setdefault(prefix.lower(), prefix)
    for rel in sorted(files.keys()):
        parts = rel.split("/")
        for i in range(1, len(parts)):
            prefix = "/".join(parts[:i])
            dir_lower.setdefault(prefix.lower(), prefix)
    for rel in sorted(files.keys()):
        conflict = dir_lower.get(rel.lower())
        if conflict is not None:
            raise EcosystemValidationError(
                f"插件归档存在文件与目录路径冲突: {rel!r} vs {conflict!r}",
                params={"file": rel, "directory": conflict},
            )


def _sanitize_build_error_detail(exc: Exception, *, roots: Sequence[Path | None]) -> str:
    """避免本地暂存或运行异常将服务端绝对路径暴露到持久化诊断或对外响应。"""
    if isinstance(exc, OSError):
        reason = exc.strerror or "filesystem error"
        return f"{type(exc).__name__}: {reason}"
    text = str(exc)
    for root in roots:
        if root is None:
            continue
        for candidate in {str(root), str(root.resolve())}:
            if candidate and candidate in text:
                text = text.replace(candidate, "<workspace>")
    return text


def _extract_zip_entries_unchecked(zip_bytes: bytes) -> tuple[dict[str, bytes], set[str]]:
    """从已通过入口校验的归档读取文件与目录集合，供延迟构建路径复原源码树（不重复规则校验）。"""
    files: dict[str, bytes] = {}
    dirs: set[str] = set()
    with zipfile.ZipFile(io.BytesIO(zip_bytes), mode="r") as zf:
        for info in zf.infolist():
            is_dir = info.is_dir() or info.filename.endswith("/")
            raw = info.filename.rstrip("/") if is_dir else info.filename
            if raw in ("", "."):
                continue
            rel = "/".join(p for p in raw.split("/") if p != ".")
            if is_dir:
                dirs.add(rel)
            else:
                files[rel] = zf.read(info.filename)
    return files, dirs


def inspect_plugin_zip(zip_bytes: bytes) -> tuple[dict[str, Any], dict[str, bytes], set[str]]:
    """入口唯一安全解压检查与完整 ies.algorithm-plugin@1.0.0 清单校验。"""
    if not zip_bytes:
        raise EcosystemValidationError("插件 ZIP 文件为空")
    if len(zip_bytes) > _MAX_ZIP_BYTES:
        raise EcosystemValidationError("插件 ZIP 超出最大体积限制")
    try:
        zf = zipfile.ZipFile(io.BytesIO(zip_bytes), mode="r")
    except zipfile.BadZipFile as exc:
        raise EcosystemValidationError(f"无效的插件 ZIP 归档: {exc}") from exc

    files: dict[str, bytes] = {}
    dirs: set[str] = set()
    seen_lower: dict[str, str] = {}
    total_uncompressed = 0

    with zf:
        infos = zf.infolist()
        if len(infos) > _MAX_ZIP_ENTRIES:
            raise EcosystemValidationError("插件 ZIP 条目数超出上限")
        for info in infos:
            if info.flag_bits & 0x1:
                raise EcosystemValidationError(f"禁止加密 ZIP 条目: {info.filename!r}")
            unix_mode = info.external_attr >> 16
            if stat.S_ISLNK(unix_mode):
                raise EcosystemValidationError(f"插件 ZIP 禁止包含符号链接: {info.filename!r}")
            file_fmt = stat.S_IFMT(unix_mode)
            if file_fmt != 0 and not (info.is_dir() or stat.S_ISREG(unix_mode)):
                raise EcosystemValidationError(f"插件 ZIP 禁止包含非常规文件条目: {info.filename!r}")
            is_dir = info.is_dir() or info.filename.endswith("/")
            rel = _normalize_zip_rel(info.filename, is_dir=is_dir)
            if rel is None:
                continue
            low = rel.lower()
            prev = seen_lower.get(low)
            if prev is not None and not (is_dir and prev == rel):
                raise EcosystemValidationError(
                    f"插件 ZIP 存在路径或大小写碰撞: {prev!r} vs {rel!r}"
                )
            seen_lower[low] = rel
            if is_dir:
                dirs.add(rel)
                continue
            if (
                info.file_size > _MAX_UNZIPPED_BYTES
                or total_uncompressed + info.file_size > _MAX_UNZIPPED_BYTES
            ):
                raise EcosystemValidationError("插件 ZIP 解压总大小超出上限")
            data = zf.read(info.filename)
            total_uncompressed += len(data)
            if total_uncompressed > _MAX_UNZIPPED_BYTES:
                raise EcosystemValidationError("插件 ZIP 解压总大小超出上限")
            files[rel] = data

    _check_archive_tree_conflicts(files, dirs)

    if "plugin.yaml" not in files:
        raise EcosystemValidationError("插件 ZIP 根目录缺少 plugin.yaml")
    try:
        manifest = _yaml_load(files["plugin.yaml"].decode("utf-8"))
    except Exception as exc:
        raise EcosystemValidationError(f"plugin.yaml 解析失败: {exc}") from exc
    if not isinstance(manifest, dict):
        raise EcosystemValidationError("plugin.yaml 顶层须为对象")

    _validate_manifest_dict(manifest, files=files, dirs=dirs)
    return manifest, files, dirs


def build_plugin_zip_from_files(files: Mapping[str, str | bytes]) -> bytes:
    """将结构化相对路径文件树确定性打包为内存插件 ZIP（严禁路径穿越、禁用文件或超限载荷）。"""
    if not isinstance(files, Mapping) or not files:
        raise EcosystemValidationError("插件文件树不能为空")
    if len(files) > _MAX_ZIP_ENTRIES:
        raise EcosystemValidationError("插件文件条目数超出上限")

    normalized: list[tuple[str, bytes]] = []
    seen_lower: dict[str, str] = {}
    total_uncompressed = 0
    for raw_path, raw_content in files.items():
        if not isinstance(raw_path, str):
            raise EcosystemValidationError("插件文件路径必须为字符串")
        rel = _normalize_zip_rel(raw_path, is_dir=False)
        assert rel is not None
        low = rel.lower()
        prev = seen_lower.get(low)
        if prev is not None:
            raise EcosystemValidationError(f"插件文件树存在路径或大小写碰撞: {prev!r} vs {rel!r}")
        seen_lower[low] = rel
        if isinstance(raw_content, str):
            data = raw_content.encode("utf-8")
        elif isinstance(raw_content, (bytes, bytearray)):
            data = bytes(raw_content)
        else:
            raise EcosystemValidationError(
                f"插件文件内容必须为 UTF-8 字符串或字节: {raw_path!r}",
                params={"entry": raw_path},
            )
        total_uncompressed += len(data)
        if total_uncompressed > _MAX_UNZIPPED_BYTES:
            raise EcosystemValidationError("插件文件总大小超出上限")
        normalized.append((rel, data))

    _check_archive_tree_conflicts(dict(normalized), set())
    normalized.sort(key=lambda item: item[0])
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        for rel, data in normalized:
            info = zipfile.ZipInfo(filename=rel, date_time=_FIXED_ZIP_DATE_TIME)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = (stat.S_IFREG | 0o644) << 16
            zf.writestr(info, data)
    zip_bytes = buf.getvalue()
    if len(zip_bytes) > _MAX_ZIP_BYTES:
        raise EcosystemValidationError("插件 ZIP 超出最大体积限制")
    return zip_bytes


def validate_plugin_package_case(
    *,
    zip_bytes: bytes | None = None,
    files: Mapping[str, str | bytes] | None = None,
) -> dict[str, Any]:
    """无副作用静态校验算法插件 ZIP 或结构化文件树（不写入数据库、不构建镜像、不改生效目录）。"""
    try:
        if (zip_bytes is None) == (files is None):
            raise EcosystemValidationError("必须且只能提供 zip_bytes 或 files 之一")
        raw_bytes = (
            build_plugin_zip_from_files(files) if files is not None else bytes(zip_bytes or b"")
        )
        manifest, extracted_files, _ = inspect_plugin_zip(raw_bytes)
        meta = _extract_metadata_from_manifest(manifest)
        extract_docs_and_media_from_files(extracted_files)
    except EcosystemValidationError as exc:
        return {
            "valid": False,
            "diagnostics": [
                {
                    "code": exc.code,
                    "message": str(exc),
                    "params": dict(exc.params) if isinstance(exc.params, dict) else {},
                }
            ],
            "summary": None,
        }
    return {
        "valid": True,
        "diagnostics": [],
        "summary": {
            "schema": meta["schema"],
            "schema_version": meta["schema_version"],
            "plugin_id": meta["plugin_id"],
            "version": meta["version"],
            "kind": meta["kind"],
            "consumes": meta["consumes"],
            "produces": meta["produces"],
            "capabilities": meta["capabilities"],
            "entrypoint": meta["entrypoint"],
            "requirements_rel": meta["requirements_rel"],
            "test_count": len(meta["tests"]),
            "file_count": len(extracted_files),
        },
    }


def _check_nested_object_schemas(node: Mapping[str, Any], path: str) -> None:
    if node.get("type") == "object" and node.get("additionalProperties") is not False:
        raise EcosystemValidationError(
            f"{path} 必须显式声明 additionalProperties: false",
            params={"path": path},
        )
    properties = node.get("properties")
    if isinstance(properties, Mapping):
        for prop_name, prop_schema in properties.items():
            if isinstance(prop_schema, Mapping):
                _check_nested_object_schemas(prop_schema, f"{path}.properties.{prop_name}")
    for key in ("$defs", "definitions"):
        defs = node.get(key)
        if isinstance(defs, Mapping):
            for def_name, def_schema in defs.items():
                if isinstance(def_schema, Mapping):
                    _check_nested_object_schemas(def_schema, f"{path}.{key}.{def_name}")
    items = node.get("items")
    if isinstance(items, Mapping):
        _check_nested_object_schemas(items, f"{path}.items")
    for comb in ("allOf", "anyOf", "oneOf"):
        branches = node.get(comb)
        if isinstance(branches, list):
            for idx, branch in enumerate(branches):
                if isinstance(branch, Mapping):
                    _check_nested_object_schemas(branch, f"{path}.{comb}[{idx}]")


def _validate_manifest_dict(
    manifest: Mapping[str, Any],
    *,
    files: Mapping[str, bytes],
    dirs: set[str],
) -> None:
    """严格校验完整 ies.algorithm-plugin@1.0.0 契约与兼容性（不 import 用户代码）。"""
    try:
        check_finite_json(dict(manifest), "plugin.yaml")
    except (TypeError, ValueError) as exc:
        raise EcosystemValidationError(f"plugin.yaml 含非有限或非法数值: {exc}") from exc

    if manifest.get("schema") != "ies.algorithm-plugin" or manifest.get("schema_version") != "1.0.0":
        raise EcosystemValidationError(
            "plugin.yaml 须声明 schema: ies.algorithm-plugin 与 schema_version: '1.0.0'",
            code="ECO-COMPAT-001",
        )

    schema_validator = Draft202012Validator(_load_plugin_schema())
    errors = sorted(schema_validator.iter_errors(dict(manifest)), key=lambda e: list(e.absolute_path))
    if errors:
        first = errors[0]
        loc = "/".join(str(p) for p in first.absolute_path) or "<root>"
        raise EcosystemValidationError(
            f"plugin.yaml 不符合 ies.algorithm-plugin@1.0.0 契约 [{loc}]: {first.message}",
            params={"location": loc, "detail": first.message},
        )

    kind = str(manifest["kind"])
    if kind not in PLUGIN_KINDS:
        raise EcosystemValidationError(f"plugin.yaml kind 非法: {kind!r}")
    plugin_id = str(manifest["plugin_id"])
    validate_artifact_stable_id(plugin_id, expected_kind=kind)

    compat = manifest["compatibility"]
    check_pies_compatibility(
        __version__,
        str(compat["pies"]),
        target_name="pies",
        artifact_label="插件",
    )
    check_plugin_contracts_compatibility(
        consumes=list(manifest.get("consumes") or ()),
        produces=list(manifest.get("produces") or ()),
        kind=kind,
        schema_version=str(manifest.get("schema_version") or "1.0.0"),
        artifact_label=f"{plugin_id}@{manifest.get('version', '')}",
    )

    migration = manifest.get("migration")
    if isinstance(migration, Mapping):
        mig_entry = migration.get("entrypoint")
        if (
            not isinstance(mig_entry, list)
            or not mig_entry
            or any(
                not isinstance(tok, str) or not tok.strip() or "\x00" in tok or "\\" in tok
                for tok in mig_entry
            )
        ):
            raise EcosystemValidationError(
                f"plugin.yaml migration.entrypoint 须为非空命令数组: {mig_entry!r}"
            )
        first_name = PurePosixPath(mig_entry[0]).name
        interpreters = {"python", "python3", "sh", "bash", "node"}
        script_tok: str | None = None
        if first_name in interpreters:
            for tok in mig_entry[1:]:
                if tok in ("-c", "-m", "-e"):
                    raise EcosystemValidationError(
                        f"migration.entrypoint 不允许使用内联/模块参数 {tok!r}，须指向包内脚本文件"
                    )
                if tok.startswith("-"):
                    continue
                script_tok = tok
                break
            if script_tok is None:
                raise EcosystemValidationError(
                    f"migration.entrypoint 须指定插件包内的相对路径迁移脚本: {mig_entry!r}"
                )
        else:
            script_tok = mig_entry[0]
        norm_tok = _normalize_zip_rel(script_tok, is_dir=False)
        if norm_tok is None or norm_tok not in files:
            raise EcosystemValidationError(
                f"migration.entrypoint 引用的脚本文件不存在于插件包内或路径非法: {script_tok!r}"
            )
        raw_from = str(migration.get("from_versions") or "").strip()
        try:
            public_format.parse_version_constraint_clauses(raw_from, target_name="migration.from_versions")
        except public_format.PublicFormatError as exc:
            raise EcosystemValidationError(
                f"plugin.yaml migration.from_versions 语法非法: {exc}",
                params={"clause": raw_from},
            ) from exc

    runtime = manifest["runtime"]
    raw_entrypoint = runtime.get("entrypoint")
    if (
        not isinstance(raw_entrypoint, list)
        or not raw_entrypoint
        or any(
            not isinstance(tok, str) or not tok.strip() or "\x00" in tok
            for tok in raw_entrypoint
        )
    ):
        raise EcosystemValidationError(
            f"plugin.yaml runtime.entrypoint 须为非空命令数组: {raw_entrypoint!r}"
        )
    for tok in raw_entrypoint:
        if tok.startswith(("-", "/")) or "\\" in tok:
            continue
        if tok.startswith("./") or tok.endswith((".py", ".sh")):
            norm_tok = _normalize_zip_rel(tok, is_dir=False)
            if norm_tok not in files:
                raise EcosystemValidationError(
                    f"runtime.entrypoint 引用的脚本文件不存在于插件包内: {tok!r}"
                )

    params_schema = manifest["parameters_schema"]
    try:
        validate_parameters_schema(params_schema, "parameters_schema")
    except (TypeError, ValueError) as exc:
        raise EcosystemValidationError(f"parameters_schema 非法: {exc}") from exc
    _check_nested_object_schemas(params_schema, "parameters_schema")

    try:
        validate_plugin_manifest_semantics(manifest)
    except ParameterBindingError as exc:
        raise EcosystemValidationError(
            str(exc),
            params={"field": exc.field, "reason": exc.reason, **exc.params},
        ) from exc
    except (TypeError, ValueError) as exc:
        raise EcosystemValidationError(f"插件语义与预设校验失败: {exc}") from exc

    try:
        StagePluginSpec.from_manifest(manifest)
    except (TypeError, ValueError) as exc:
        raise EcosystemValidationError(f"插件阶段能力契约投影失败: {exc}") from exc

    resources = manifest["resources"]
    default_res = resources["default"]
    max_res = resources["maximum"]
    for key in ("cpu", "memory_mb", "timeout_seconds", "process_limit"):
        dval = default_res[key]
        mval = max_res[key]
        if isinstance(dval, bool) or isinstance(mval, bool):
            raise EcosystemValidationError(f"resources.{key} 禁止布尔值")
        if dval > mval:
            raise EcosystemValidationError(
                f"resources.default.{key} ({dval}) 不得大于 resources.maximum.{key} ({mval})"
            )

    iteration = manifest.get("iteration")
    if isinstance(iteration, Mapping) and iteration.get("enabled"):
        if "max_iterations_default" not in iteration or "convergence_metric" not in iteration:
            raise EcosystemValidationError(
                "iteration.enabled=true 时必须声明 max_iterations_default 与 convergence_metric"
            )

    runtime = manifest["runtime"]
    req_rel = runtime.get("requirements")
    if req_rel is not None:
        norm_req = _normalize_zip_rel(str(req_rel), is_dir=False)
        if norm_req not in files:
            raise EcosystemValidationError(f"runtime.requirements 指定文件不存在: {req_rel!r}")
        try:
            files[norm_req].decode("utf-8")
        except UnicodeDecodeError as exc:
            raise EcosystemValidationError(f"runtime.requirements 非合法 UTF-8 文本: {exc}") from exc

    tests = manifest.get("tests") or ()
    seen_test_ids: set[str] = set()
    for idx, case in enumerate(tests):
        case_id = str(case["id"])
        if case_id in seen_test_ids:
            raise EcosystemValidationError(f"tests[{idx}] 存在重复用例 id: {case_id!r}")
        seen_test_ids.add(case_id)
        norm_in = _normalize_zip_rel(str(case["in"]).rstrip("/"), is_dir=False)
        norm_exp = _normalize_zip_rel(str(case["expected"]).rstrip("/"), is_dir=False)
        assert norm_in is not None and norm_exp is not None
        in_has_dir = norm_in in dirs or any(f.startswith(f"{norm_in}/") for f in files)
        exp_files = [f for f in files if f.startswith(f"{norm_exp}/")]
        if not in_has_dir or not exp_files:
            raise EcosystemValidationError(
                f"tests[{idx}] 目录测试样例缺失或 expected 目录为空"
            )


def _extract_metadata_from_manifest(manifest: Mapping[str, Any]) -> dict[str, Any]:
    runtime = dict(manifest["runtime"])
    req_rel = runtime.get("requirements")
    norm_req = (
        _normalize_zip_rel(str(req_rel), is_dir=False)
        if isinstance(req_rel, str) and req_rel.strip()
        else None
    )
    meta: dict[str, Any] = {
        "schema": manifest["schema"],
        "schema_version": manifest["schema_version"],
        "plugin_id": manifest["plugin_id"],
        "version": manifest["version"],
        "kind": manifest["kind"],
        "name": dict(manifest["name"]),
        "description": str(manifest["description"]),
        "compatibility": dict(manifest["compatibility"]),
        "consumes": list(manifest["consumes"]),
        "produces": list(manifest["produces"]),
        "capabilities": list(manifest.get("capabilities") or ()),
        "runtime": runtime,
        "entrypoint": [str(tok) for tok in runtime["entrypoint"]],
        "parameters_schema": dict(manifest["parameters_schema"]),
        "resources": dict(manifest["resources"]),
        "requirements_rel": norm_req,
        "tests": list(manifest.get("tests") or []),
        "extensions": dict(manifest.get("extensions") or {}),
    }
    if isinstance(manifest.get("migration"), Mapping):
        meta["migration"] = {
            "entrypoint": [str(tok) for tok in manifest["migration"]["entrypoint"]],
            "from_versions": str(manifest["migration"]["from_versions"]).strip(),
        }
    if manifest.get("output_contract") is not None:
        meta["output_contract"] = dict(manifest["output_contract"])
    if manifest.get("modes") is not None:
        meta["modes"] = list(manifest["modes"])
    if manifest.get("precisions") is not None:
        meta["precisions"] = list(manifest["precisions"])
    if manifest.get("outputs") is not None:
        meta["outputs"] = list(manifest["outputs"])
    if manifest.get("composition") is not None:
        meta["composition"] = dict(manifest["composition"])
    if manifest.get("license") is not None:
        meta["license"] = str(manifest["license"])
    if manifest.get("iteration") is not None:
        meta["iteration"] = dict(manifest["iteration"])
    if manifest.get("indicators") is not None:
        meta["indicators"] = [dict(item) for item in manifest["indicators"]]
    if manifest.get("factor_presets") is not None:
        meta["factor_presets"] = [dict(item) for item in manifest["factor_presets"]]
    if manifest.get("parameter_presets") is not None:
        meta["parameter_presets"] = [dict(item) for item in manifest["parameter_presets"]]
    if isinstance(manifest.get("math_model"), Mapping):
        meta["math_model"] = dict(manifest["math_model"])
    return meta


def _stage_zip_to_build_dir(
    files: Mapping[str, bytes],
    dirs: set[str],
    *,
    build_root: Path,
    plugin_id: str,
    version: str,
) -> tuple[Path, str]:
    build_root.mkdir(parents=True, exist_ok=True)
    rel_name = f"{plugin_id}-{version}-{uuid.uuid4().hex[:8]}"
    dest_dir = (build_root / rel_name).resolve()
    dest_dir.mkdir(parents=True, exist_ok=True)
    for d in sorted(dirs):
        (dest_dir / d).mkdir(parents=True, exist_ok=True)
    for rel, content in sorted(files.items()):
        target = dest_dir / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
    return dest_dir, rel_name


def _compare_expected_bytes(actual_bytes: bytes, expected_bytes: bytes, rel_path: str) -> None:
    if rel_path.endswith(".json"):
        try:
            actual_obj = json.loads(actual_bytes.decode("utf-8"))
            expected_obj = json.loads(expected_bytes.decode("utf-8"))
        except Exception as exc:
            raise EcosystemValidationError(f"自检输出 JSON 解析失败 ({rel_path}): {exc}") from exc
        if actual_obj != expected_obj:
            raise EcosystemValidationError(
                f"插件断网自检输出与预期不一致 ({rel_path})",
                params={"path": rel_path, "expected": expected_obj, "actual": actual_obj},
            )
        return
    if rel_path.endswith((".yaml", ".yml")):
        import yaml

        try:
            actual_obj = yaml.safe_load(actual_bytes.decode("utf-8"))
            expected_obj = yaml.safe_load(expected_bytes.decode("utf-8"))
        except Exception as exc:
            raise EcosystemValidationError(f"自检输出 YAML 解析失败 ({rel_path}): {exc}") from exc
        if actual_obj != expected_obj:
            raise EcosystemValidationError(
                f"插件断网自检 YAML 输出与预期不一致 ({rel_path})",
                params={"path": rel_path},
            )
        return
    if actual_bytes != expected_bytes:
        raise EcosystemValidationError(
            f"插件断网自检产物字节不一致 ({rel_path})",
            params={"path": rel_path},
        )


def _resolve_single_output_filename(kind: str, produces: list[str] | tuple[str, ...]) -> str:
    if kind == "evaluator":
        if FINANCIAL_EVALUATION_CONTRACT in produces:
            return "financial_evaluation.json"
        return "evaluation_report.json"
    if kind in _DEFAULT_SINGLE_OUTPUT_FILES:
        return _DEFAULT_SINGLE_OUTPUT_FILES[kind]
    return "bundle/bundle.yaml"


_SELFTEST_SCHEMA_BY_KIND: dict[str, tuple[str, str]] = {
    "generator": ("bundle/bundle.yaml", "solver-bundle-1.0.0.schema.json"),
    "solver": ("primal_solution.json", "primal-solution-1.0.0.schema.json"),
    "algorithm": ("solution.json", "engineering-solution-1.0.0.schema.json"),
}


def _resolve_selftest_output_schema(
    kind: str, produces: list[str] | tuple[str, ...]
) -> tuple[str, str] | None:
    if kind == "evaluator":
        if FINANCIAL_EVALUATION_CONTRACT in produces:
            return ("financial_evaluation.json", "financial-evaluation-1.0.0.schema.json")
        return ("evaluation_report.json", "evaluation-report-1.0.0.schema.json")
    return _SELFTEST_SCHEMA_BY_KIND.get(kind)


def _validate_selftest_output_schema(
    *,
    kind: str,
    produces: list[str] | tuple[str, ...],
    rel_out: str,
    actual_bytes: bytes,
    case_id: str,
    generator_has_math_model: bool = False,
) -> dict[str, Any] | None:
    if kind == "data_generator" and rel_out == "output.csv":
        if "ies.device-data@1.0.0" in produces:
            from iesplan.devices.datacontract import canonicalize_device_data_v2

            res = canonicalize_device_data_v2(actual_bytes)
            blocking = [d for d in res.diagnostics if d.blocking]
            if blocking:
                raise EcosystemValidationError(
                    f"数据生成器断网自检输出 {rel_out!r} 未通过 ies.device-data 校验 "
                    f"(用例 {case_id!r}, {blocking[0].code})",
                    params={"case_id": case_id, "path": rel_out, "code": blocking[0].code},
                )
        return None
    target = _resolve_selftest_output_schema(kind, produces)
    if target is None:
        return None
    expected_name, schema_file = target
    if rel_out != expected_name:
        return None
    try:
        text = actual_bytes.decode("utf-8")
        if expected_name.endswith(".yaml"):
            from iesplan.core import yamlmini

            doc = yamlmini.load(text)
        else:
            doc = json.loads(text)
    except Exception as exc:
        raise EcosystemValidationError(
            f"插件断网自检输出 {rel_out!r} 解析失败 (用例 {case_id!r}): {exc}",
            params={"case_id": case_id, "path": rel_out},
        ) from exc
    if not isinstance(doc, dict):
        raise EcosystemValidationError(
            f"插件断网自检输出 {rel_out!r} 顶层须为对象 (用例 {case_id!r})",
            params={"case_id": case_id, "path": rel_out},
        )
    validator = Draft202012Validator(load_contract_schema(schema_file))
    errors = sorted(validator.iter_errors(doc), key=lambda e: list(e.absolute_path))
    if errors:
        first = errors[0]
        loc = ".".join(str(p) for p in first.absolute_path) or "<root>"
        raise EcosystemValidationError(
            f"插件断网自检输出 {rel_out!r} 未通过契约 {schema_file} 校验 ({loc}: {first.message})",
            params={"case_id": case_id, "path": rel_out, "schema": schema_file},
        )
    if kind == "generator" and rel_out == "bundle/bundle.yaml":
        if generator_has_math_model and not isinstance(doc.get("math_model"), Mapping):
            raise EcosystemValidationError(
                "生成器已在 plugin.yaml 声明 math_model，"
                f"断网自检 bundle/bundle.yaml 必须提供实例 math_model (用例 {case_id!r})",
                params={"case_id": case_id, "path": rel_out},
            )
    return doc


def _run_selftest_case_via_job_runner(
    *,
    job_runner_client: Any,
    stage_root: Path,
    image: str,
    entrypoint: Sequence[str],
    kind: str,
    produces: list[str] | tuple[str, ...],
    plugin_id: str,
    case: Mapping[str, Any],
    files: Mapping[str, bytes],
    generator_has_math_model: bool = False,
    poll_interval: float = 0.05,
    timeout_seconds: float = 120.0,
) -> None:
    case_id = str(case.get("id") or uuid.uuid4().hex[:8])
    exec_id = f"selftest-{uuid.uuid4().hex[:12]}"
    work_dir = stage_root / exec_id
    in_dir = work_dir / "in"
    out_dir = work_dir / "out"
    in_dir.mkdir(parents=True, exist_ok=True)
    out_dir.mkdir(parents=True, exist_ok=True)

    raw_inp = str(case["in"]).rstrip("/")
    raw_exp = str(case["expected"]).rstrip("/")
    norm_in = "/".join(p for p in raw_inp.split("/") if p != ".")
    norm_exp = "/".join(p for p in raw_exp.split("/") if p != ".")

    required_output = _resolve_single_output_filename(kind, produces)
    expected_map: dict[str, bytes] = {}
    in_prefix = f"{norm_in}/"
    for fpath, content in files.items():
        if fpath.startswith(in_prefix):
            rel_sub = fpath[len(in_prefix) :]
            dst = in_dir / rel_sub
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_bytes(content)
    exp_prefix = f"{norm_exp}/"
    for fpath, content in files.items():
        if fpath.startswith(exp_prefix):
            expected_map[fpath[len(exp_prefix) :]] = content

    params_path = in_dir / "parameters.json"
    if not params_path.is_file():
        params_payload: dict[str, Any] = {}
        req_path = in_dir / "request.json"
        if req_path.is_file():
            try:
                req_obj = json.loads(req_path.read_text(encoding="utf-8"))
                if isinstance(req_obj, dict) and isinstance(req_obj.get("parameters"), dict):
                    params_payload = req_obj["parameters"]
            except (UnicodeDecodeError, json.JSONDecodeError):
                pass
        params_path.write_text(
            json.dumps(params_payload, ensure_ascii=False, separators=(",", ":")),
            encoding="utf-8",
        )

    spec = StartStageSpec(
        attempt_id=f"selftest-{plugin_id}",
        stage_id=f"test-{case_id}",
        stage_execution_id=exec_id,
        image=image,
        command=tuple(entrypoint),
        cpu_cores=1.0,
        memory_mb=512,
    )

    started = False
    try:
        job_runner_client.start_stage(spec)
        started = True
        deadline = time.monotonic() + timeout_seconds
        while True:
            inspection = job_runner_client.inspect_stage(exec_id)
            if not inspection.running and inspection.status in _TERMINAL_STAGE_STATUSES:
                break
            if time.monotonic() >= deadline:
                job_runner_client.stop_stage(exec_id, reason="timed_out", grace_seconds=2)
                raise EcosystemValidationError(
                    f"插件断网自检用例 {case_id!r} 执行超时",
                    params={"case_id": case_id},
                )
            time.sleep(poll_interval)
        if inspection.exit_code != 0:
            raise EcosystemValidationError(
                f"插件断网自检用例 {case_id!r} 退出码非零 ({inspection.exit_code})",
                params={"case_id": case_id, "exit_code": inspection.exit_code},
            )
        resolved_out = out_dir.resolve()
        for rel_out in sorted(expected_map.keys() | {required_output}):
            rel_posix = PurePosixPath(rel_out)
            candidate_path: Path | None = None
            if (
                not rel_posix.is_absolute()
                and "\\" not in rel_out
                and not any(part in ("", ".", "..") for part in rel_posix.parts)
            ):
                cur = out_dir
                safe = True
                for part in rel_posix.parts:
                    cur = cur / part
                    if cur.is_symlink():
                        safe = False
                        break
                if safe and cur.is_file() and cur.resolve().is_relative_to(resolved_out):
                    candidate_path = cur
            if candidate_path is None or not candidate_path.is_file():
                raise EcosystemValidationError(
                    f"插件断网自检缺少预期输出文件 {rel_out!r} (用例 {case_id!r})",
                    params={"case_id": case_id, "missing_output": rel_out},
                )
            actual_bytes = candidate_path.read_bytes()
            bundle_doc = _validate_selftest_output_schema(
                kind=kind,
                produces=produces,
                rel_out=rel_out,
                actual_bytes=actual_bytes,
                case_id=case_id,
                generator_has_math_model=generator_has_math_model,
            )
            if (
                kind == "generator"
                and rel_out == "bundle/bundle.yaml"
                and isinstance(bundle_doc, Mapping)
                and isinstance(bundle_doc.get("math_model"), Mapping)
            ):
                hints_path = bundle_doc["math_model"].get("structure_hints_path")
                if isinstance(hints_path, str):
                    declared = {
                        str(e.get("path"))
                        for e in (bundle_doc.get("inputs") or ())
                        if isinstance(e, Mapping)
                    }
                    if hints_path not in declared:
                        raise EcosystemValidationError(
                            f"插件断网自检 bundle/bundle.yaml 声明的 structure_hints_path "
                            f"{hints_path!r} 未列入 bundle.inputs",
                            params={"case_id": case_id, "path": hints_path},
                        )
                    hints_rel = PurePosixPath("bundle") / hints_path
                    hints_file = out_dir / hints_rel
                    if (
                        not hints_file.is_file()
                        or hints_file.is_symlink()
                        or not hints_file.resolve().is_relative_to(resolved_out)
                    ):
                        raise EcosystemValidationError(
                            f"插件断网自检缺少声明的结构提示文件 {hints_rel.as_posix()!r}",
                            params={"case_id": case_id, "missing_output": hints_rel.as_posix()},
                        )
                    try:
                        hints_obj = json.loads(hints_file.read_bytes().decode("utf-8"))
                    except Exception as exc:
                        raise EcosystemValidationError(
                            f"插件断网自检结构提示文件 {hints_rel.as_posix()!r} JSON 解析失败: {exc}",
                            params={"case_id": case_id, "path": hints_rel.as_posix()},
                        ) from exc
                    if not isinstance(hints_obj, Mapping):
                        raise EcosystemValidationError(
                            f"插件断网自检结构提示文件 {hints_rel.as_posix()!r} 顶层须为 JSON 对象",
                            params={"case_id": case_id, "path": hints_rel.as_posix()},
                        )
                    ms_validator = Draft202012Validator(
                        load_contract_schema("model-structure-1.0.0.schema.json")
                    )
                    ms_errs = sorted(
                        ms_validator.iter_errors(hints_obj),
                        key=lambda e: list(e.absolute_path),
                    )
                    if ms_errs:
                        first = ms_errs[0]
                        loc = ".".join(str(p) for p in first.absolute_path) or "<root>"
                        raise EcosystemValidationError(
                            f"插件断网自检结构提示文件 {hints_rel.as_posix()!r} 未通过 "
                            f"model-structure-1.0.0.schema.json 校验 ({loc}: {first.message})",
                            params={"case_id": case_id, "path": hints_rel.as_posix()},
                        )
                    from iesplan.computation.bundle import validate_model_structure_invariants

                    try:
                        validate_model_structure_invariants(hints_obj, hints_rel.as_posix())
                    except ValueError as exc:
                        raise EcosystemValidationError(
                            str(exc),
                            params={"case_id": case_id, "path": hints_rel.as_posix()},
                        ) from exc
            if rel_out in expected_map:
                _compare_expected_bytes(actual_bytes, expected_map[rel_out], rel_out)
    finally:
        if started:
            try:
                job_runner_client.cleanup_stage(exec_id, force=True)
            except Exception as exc:
                logger.warning("插件断网自检清理容器失败 (%s): %s", case_id, exc)
        if work_dir.exists():
            try:
                shutil.rmtree(work_dir)
            except Exception as exc:
                logger.warning("插件断网自检清理工作目录失败 (%s): %s", work_dir, exc)


def _attempt_delete_built_image(
    job_runner_client: Any, *, plugin_id: str, version: str, force: bool = True
) -> str | None:
    """best-effort 尝试删除构建镜像；成功返回 None，失败返回错误信息字符串。"""
    try:
        del_res = job_runner_client.delete_plugin_image(plugin_id, version, force=force)
        if not (del_res.deleted or del_res.status == "not_found"):
            return f"delete_plugin_image 未完成清理 (status={del_res.status!r})"
        return None
    except Exception as exc:
        return str(exc)


def _execute_plugin_build_and_selftest(
    *,
    session_factory: Callable[[], Session],
    artifact_id: int,
    zip_bytes: bytes | None,
    job_runner_client: Any,
    plugin_source_root: Path,
    stage_root: Path,
    pip_index_url: str | None,
    preextracted: tuple[dict[str, bytes], set[str]] | None = None,
    metadata: Mapping[str, Any] | None = None,
    enable_for_user_id: int | None = None,
) -> LocalArtifactRecord:
    """推进构建与断网自检门禁。"""
    with session_factory() as db:
        rec = ecosystem_domain.get_artifact(db, artifact_id)
        if rec is None:
            raise EcosystemArtifactNotFoundError("生态制品不存在", params={"artifact_id": artifact_id})
        if rec.approval_status != "approved" or rec.install_status != "building":
            raise EcosystemConflictError(
                "制品当前状态不允许继续构建",
                params={
                    "artifact_id": artifact_id,
                    "approval_status": rec.approval_status,
                    "install_status": rec.install_status,
                },
            )
        meta = dict(metadata or rec.metadata_json)
        plugin_id = rec.stable_id
        version = rec.version
        kind = rec.kind

    if preextracted is not None:
        files, dirs = preextracted
    else:
        assert zip_bytes is not None
        files, dirs = _extract_zip_entries_unchecked(zip_bytes)

    req_rel = meta.get("requirements_rel")
    produces = list(meta.get("produces") or ())
    build_dir: Path | None = None
    built_image: str | None = None

    try:
        build_dir, source_rel = _stage_zip_to_build_dir(
            files, dirs, build_root=plugin_source_root, plugin_id=plugin_id, version=version
        )
        build_result = job_runner_client.build_plugin(
            plugin_id,
            version,
            source_rel,
            requirements_rel=req_rel,
            pip_index_url=pip_index_url if req_rel else None,
        )
        built_image = build_result.image

        with session_factory() as db:
            ecosystem_domain.update_artifact(
                db,
                artifact_id,
                install_status="testing",
                image_ref=built_image,
                diagnostics={"build_logs": list(build_result.logs)},
            )
            db.commit()

        entrypoint = list(
            meta.get("entrypoint") or (meta.get("runtime") or {}).get("entrypoint") or ()
        )
        for case in meta.get("tests") or ():
            _run_selftest_case_via_job_runner(
                job_runner_client=job_runner_client,
                stage_root=stage_root,
                image=built_image,
                entrypoint=entrypoint,
                kind=kind,
                produces=produces,
                plugin_id=plugin_id,
                case=case,
                files=files,
                generator_has_math_model=isinstance(meta.get("math_model"), Mapping),
            )

        with session_factory() as db:
            ready_rec = ecosystem_domain.update_artifact(
                db,
                artifact_id,
                install_status="ready",
                image_ref=built_image,
                diagnostics={"build_logs": list(build_result.logs), "selftest": "passed"},
            )
            assert ready_rec is not None
            if enable_for_user_id is not None:
                ecosystem_domain.upsert_member_install(
                    db, user_id=enable_for_user_id, artifact=ready_rec, enabled=True
                )
            db.commit()
            return ready_rec
    except Exception as exc:
        if built_image is not None:
            del_err = _attempt_delete_built_image(
                job_runner_client, plugin_id=plugin_id, version=version
            )
            if del_err is not None:
                logger.warning(
                    "清理失败插件构建镜像告警 (%s@%s): %s", plugin_id, version, del_err
                )
        safe_detail = _sanitize_build_error_detail(
            exc, roots=(build_dir, plugin_source_root, stage_root)
        )
        hint = (
            f"插件 {plugin_id}@{version} 构建或依赖安装失败（{safe_detail}）。请联系管理员安装或配置依赖源"
            if isinstance(exc, JobRunnerClientError)
            else f"插件 {plugin_id}@{version} 断网自检失败（{safe_detail}）"
        )
        diag: dict[str, Any] = {"error": hint, "detail": safe_detail}
        with session_factory() as db:
            cur = ecosystem_domain.get_artifact(db, artifact_id)
            if cur is not None:
                ecosystem_domain.update_artifact(
                    db,
                    artifact_id,
                    install_status="build_failed",
                    image_ref=None,
                    diagnostics=diag,
                )
                db.commit()
        if isinstance(exc, EcosystemValidationError):
            raise
        raise EcosystemValidationError(
            hint, code="ECO-BUILD-001", params={"detail": safe_detail}
        ) from exc
    finally:
        if build_dir is not None and build_dir.exists():
            try:
                shutil.rmtree(build_dir)
            except Exception as exc:
                logger.warning("清理插件构建临时目录失败 (%s): %s", build_dir, exc)


def upload_plugin_zip_case(
    db: Session,
    user: UserRecord,
    *,
    zip_bytes: bytes | None = None,
    files: Mapping[str, str | bytes] | None = None,
    source_origin: str = "local_upload",
    scheduler: Any | None = None,
    job_runner_client: Any | None = None,
    session_factory: Callable[[], Session] | None = None,
    plugin_source_root: Path | None = None,
    stage_root: Path | None = None,
    wait_for_build: bool = True,
    expected_identity: tuple[str, str, str] | None = None,
    allow_replace_build_failed: bool = False,
    allow_refresh_same_version: bool = False,
) -> dict[str, Any]:
    """上传算法插件 ZIP 或文件树：归档/清单校验、正交审批拦截、受控构建与断网自检。"""
    if source_origin not in SOURCE_ORIGINS:
        raise EcosystemValidationError(
            f"source_origin 非法: {source_origin!r}", params={"source_origin": source_origin}
        )
    if (zip_bytes is None) == (files is None):
        raise EcosystemValidationError("必须且只能提供 zip_bytes 或 files 之一")
    raw_bytes = build_plugin_zip_from_files(files) if files is not None else bytes(zip_bytes or b"")

    manifest, files, dirs = inspect_plugin_zip(raw_bytes)
    kind = str(manifest["kind"])
    stable_id = str(manifest["plugin_id"])
    version = str(manifest["version"])
    if expected_identity is not None:
        actual_triplet = (stable_id, kind, version)
        if actual_triplet != expected_identity:
            raise EcosystemValidationError(
                f"下载的插件身份 {actual_triplet!r} 与所选市场条目 {expected_identity!r} 不一致",
                code="ECO-MARKET-IDENTITY-MISMATCH",
                params={"expected": expected_identity, "actual": actual_triplet},
            )
    meta = _extract_metadata_from_manifest(manifest)
    docs_map, media_list = extract_docs_and_media_from_files(files)
    if docs_map:
        meta["docs"] = docs_map
    if media_list:
        meta["media"] = media_list

    settings_rec = ecosystem_domain.get_settings(db)
    admin_flag = is_admin_user(db, user.id)
    approval = (
        "approved"
        if source_origin == "online_market"
        else initial_approval_status(settings_rec, is_admin=admin_flag, source_origin=source_origin)
    )
    initial_install = "building" if approval == "approved" else "pending"

    prev_image_ref: str | None = None
    prev_version: str | None = None
    existing = ecosystem_domain.get_artifact_by_stable_id(db, kind, stable_id)
    if existing is not None:
        try:
            can_refresh_same = (
                allow_refresh_same_version
                and source_origin == "offline_import"
                and existing.source_origin == "offline_import"
                and existing.install_status != "disabled"
            )
            if existing.version == version and not (
                (allow_replace_build_failed and existing.install_status == "build_failed")
                or can_refresh_same
            ):
                raise EcosystemConflictError(
                    "同稳定标识与精确版本的算法插件已存在，禁止静默覆盖",
                    params={"kind": kind, "stable_id": stable_id, "version": version},
                )

            # 不同版本覆盖升级或官方套件受控同版本刷新：先落库提交替换再 best-effort 清理旧镜像
            same_version_refresh = existing.version == version and can_refresh_same
            prev_version = existing.version
            prev_image_ref = existing.image_ref
            stored_obj = put_object(
                db,
                raw_bytes,
                PLUGIN_ARCHIVE_MEDIA_TYPE,
                "ecosystem_plugin_archive",
            )
            for ref in find_refs_by_owner(db, "local_artifact", existing.id, "local_artifacts"):
                detach(
                    db,
                    ref["object_id"],
                    "local_artifact",
                    existing.id,
                    ref_entity_type="local_artifacts",
                )
            artifact = ecosystem_domain.update_artifact(
                db,
                existing.id,
                version=version,
                source_origin=source_origin,
                uploaded_by=user.id,
                object_id=stored_obj.oid,
                approval_status=approval,
                install_status=initial_install,
                approved_by=user.id if approval == "approved" else None,
                approved_at=datetime.now(UTC) if approval == "approved" else None,
                image_ref=None,
                diagnostics=None,
                metadata_json=meta,
            )
            assert artifact is not None
            attach(
                db,
                stored_obj.id,
                "local_artifact",
                artifact.id,
                ref_entity_type="local_artifacts",
                purpose="生态算法插件压缩包",
            )
            audit_domain.audit(
                db,
                user.id,
                "ecosystem.plugin_refreshed" if same_version_refresh else "ecosystem.plugin_upgraded",
                "local_artifact",
                artifact.id,
                actor_type="admin" if admin_flag else "user",
                result={
                    "kind": kind,
                    "stable_id": stable_id,
                    "from_version": prev_version,
                    "version": version,
                    "approval_status": approval,
                },
            )
            db.commit()
        except Exception:
            db.rollback()
            raise
    else:
        try:
            stored_obj = put_object(
                db,
                raw_bytes,
                PLUGIN_ARCHIVE_MEDIA_TYPE,
                "ecosystem_plugin_archive",
            )
            artifact = ecosystem_domain.create_artifact(
                db,
                kind=kind,
                stable_id=stable_id,
                version=version,
                source_origin=source_origin,
                approval_status=approval,
                install_status=initial_install,
                uploaded_by=user.id,
                approved_by=user.id if approval == "approved" else None,
                approved_at=datetime.now(UTC) if approval == "approved" else None,
                object_id=stored_obj.oid,
                metadata_json=meta,
            )
            attach(
                db,
                stored_obj.id,
                "local_artifact",
                artifact.id,
                ref_entity_type="local_artifacts",
                purpose="生态算法插件压缩包",
            )
            audit_domain.audit(
                db,
                user.id,
                "ecosystem.plugin_uploaded",
                "local_artifact",
                artifact.id,
                actor_type="admin" if admin_flag else "user",
                result={
                    "kind": kind,
                    "stable_id": stable_id,
                    "version": version,
                    "approval_status": approval,
                },
            )
            db.commit()
        except Exception:
            db.rollback()
            raise

    if prev_image_ref and prev_version is not None:
        if job_runner_client is not None:
            del_err = _attempt_delete_built_image(
                job_runner_client, plugin_id=stable_id, version=prev_version
            )
            if del_err is not None:
                logger.warning(
                    "升级覆盖清理旧版本插件镜像告警 (%s@%s): %s",
                    stable_id,
                    prev_version,
                    del_err,
                )
        else:
            logger.warning(
                "job_runner 未装配，跳过清理旧版本插件镜像 (%s@%s)", stable_id, prev_version
            )

    if approval == "pending":
        return serialize_artifact(artifact)

    if job_runner_client is None:
        raise AppError(
            "job_runner 未装配，无法构建算法插件镜像",
            code="ECO-JR-UNAVAILABLE",
        )

    sf = session_factory or _session_factory_from_db(db)
    src_root = plugin_source_root or _default_plugin_source_root()
    stg_root = stage_root or _default_stage_root()

    def _run_job() -> LocalArtifactRecord:
        return _execute_plugin_build_and_selftest(
            session_factory=sf,
            artifact_id=artifact.id,
            zip_bytes=None,
            job_runner_client=job_runner_client,
            plugin_source_root=src_root,
            stage_root=stg_root,
            pip_index_url=settings_rec.pip_index_url,
            preextracted=(files, dirs),
            metadata=meta,
            enable_for_user_id=user.id if source_origin == "online_market" else None,
        )

    if scheduler is not None:
        fut = scheduler.submit_plugin_build(_run_job)
        if not wait_for_build:
            return serialize_artifact(artifact)
        built = fut.result()
    else:
        built = _run_job()

    db.expire_all()
    install = None
    if built.install_status == "ready":
        install = ecosystem_domain.upsert_member_install(
            db, user_id=user.id, artifact=built, enabled=True
        )
        db.commit()
    payload = serialize_artifact(built, install=install)
    payload["idempotent"] = False
    payload["duplicate"] = False
    return payload


def _session_factory_from_db(db: Session) -> Callable[[], Session]:
    from sqlalchemy.orm import sessionmaker

    bind = db.get_bind()
    factory = sessionmaker(bind=bind, autoflush=False, expire_on_commit=False)
    return factory


def approve_artifact_case(
    db: Session,
    admin_user: UserRecord,
    artifact_id: int,
    *,
    scheduler: Any | None = None,
    job_runner_client: Any | None = None,
    session_factory: Callable[[], Session] | None = None,
    plugin_source_root: Path | None = None,
    stage_root: Path | None = None,
    wait_for_build: bool = True,
) -> dict[str, Any]:
    """管理员审批通过待审生态制品；防止构建中并发重复触发及已下架制品回流。"""
    require_admin(db, admin_user.id)
    try:
        artifact = ecosystem_domain.get_artifact(db, artifact_id)
        if artifact is None:
            raise EcosystemArtifactNotFoundError("生态制品不存在", params={"artifact_id": artifact_id})
        if artifact.approval_status == "rejected":
            raise EcosystemConflictError("已拒绝制品不可直接审批通过", params={"artifact_id": artifact_id})
        if artifact.install_status == "disabled":
            raise EcosystemConflictError(
                "已下架制品不可直接重新审批发布", params={"artifact_id": artifact_id}
            )
        if artifact.install_status in ("building", "testing"):
            raise EcosystemConflictError(
                "制品正在构建或断网自检中，禁止并发重复触发构建",
                params={"artifact_id": artifact_id, "install_status": artifact.install_status},
            )
        if artifact.approval_status == "approved" and artifact.install_status == "ready":
            db.commit()
            return serialize_artifact(artifact)

        settings_rec = ecosystem_domain.get_settings(db)
        next_install = "ready" if artifact.kind == "device_model" else "building"
        updated = ecosystem_domain.update_artifact(
            db,
            artifact_id,
            approval_status="approved",
            install_status=next_install,
            approved_by=admin_user.id,
            approved_at=datetime.now(UTC),
            diagnostics=None,
        )
        assert updated is not None
        audit_domain.audit(
            db,
            admin_user.id,
            "ecosystem.artifact_approved",
            "local_artifact",
            artifact_id,
            actor_type="admin",
            result={"kind": updated.kind, "stable_id": updated.stable_id, "version": updated.version},
        )
        db.commit()
    except Exception:
        db.rollback()
        raise

    if updated.kind == "device_model":
        return serialize_artifact(updated)

    if job_runner_client is None:
        raise AppError("job_runner 未装配，无法构建算法插件镜像", code="ECO-JR-UNAVAILABLE")

    raw_bytes = get_object(db, updated.object_id)
    sf = session_factory or _session_factory_from_db(db)
    src_root = plugin_source_root or _default_plugin_source_root()
    stg_root = stage_root or _default_stage_root()

    def _run_job() -> LocalArtifactRecord:
        return _execute_plugin_build_and_selftest(
            session_factory=sf,
            artifact_id=updated.id,
            zip_bytes=raw_bytes,
            job_runner_client=job_runner_client,
            plugin_source_root=src_root,
            stage_root=stg_root,
            pip_index_url=settings_rec.pip_index_url,
            metadata=updated.metadata_json,
        )

    if scheduler is not None:
        fut = scheduler.submit_plugin_build(_run_job)
        if not wait_for_build:
            return serialize_artifact(updated)
        built = fut.result()
    else:
        built = _run_job()

    db.expire_all()
    return serialize_artifact(built)


def reject_artifact_case(
    db: Session,
    admin_user: UserRecord,
    artifact_id: int,
    *,
    reason: str = "",
) -> dict[str, Any]:
    """管理员仅可拒绝未发布制品（pending / build_failed）；已下架或已就绪制品须保留审批血缘。"""
    require_admin(db, admin_user.id)
    try:
        artifact = ecosystem_domain.get_artifact(db, artifact_id)
        if artifact is None:
            raise EcosystemArtifactNotFoundError("生态制品不存在", params={"artifact_id": artifact_id})
        if artifact.approval_status == "rejected":
            db.commit()
            return serialize_artifact(artifact)
        if artifact.install_status not in ("pending", "build_failed"):
            raise EcosystemConflictError(
                "仅待审批或构建失败的未发布制品允许 reject；已就绪、构建中或已下架制品须保留审批记录",
                params={
                    "artifact_id": artifact_id,
                    "approval_status": artifact.approval_status,
                    "install_status": artifact.install_status,
                },
            )
        reject_diag = {"rejected_reason": reason} if reason else None
        updated = ecosystem_domain.update_artifact(
            db,
            artifact_id,
            approval_status="rejected",
            install_status="disabled",
            approved_by=admin_user.id,
            approved_at=datetime.now(UTC),
            diagnostics=reject_diag,
        )
        assert updated is not None
        audit_domain.audit(
            db,
            admin_user.id,
            "ecosystem.artifact_rejected",
            "local_artifact",
            artifact_id,
            actor_type="admin",
            result={"reason": reason},
        )
        db.commit()
    except Exception:
        db.rollback()
        raise
    return serialize_artifact(updated)


def uninstall_artifact_image_case(
    db: Session,
    admin_user: UserRecord,
    artifact_id: int,
    *,
    job_runner_client: Any | None = None,
    force: bool = False,
) -> dict[str, Any]:
    """直接停用下架并 best-effort 清理插件镜像（失败仅记录日志告警，不阻塞状态）。"""
    require_admin(db, admin_user.id)
    artifact = ecosystem_domain.get_artifact(db, artifact_id)
    if artifact is None:
        raise EcosystemArtifactNotFoundError(
            "生态制品不存在", params={"artifact_id": artifact_id}
        )

    image_deleted = False
    image_status = "not_applicable"
    if artifact.kind != "device_model" and artifact.image_ref:
        if job_runner_client is None:
            logger.warning(
                "job_runner 未装配，跳过清理插件镜像 (%s@%s)",
                artifact.stable_id,
                artifact.version,
            )
            image_status = "cleanup_skipped"
        else:
            try:
                del_res = job_runner_client.delete_plugin_image(
                    artifact.stable_id, artifact.version, force=bool(force)
                )
                image_deleted = bool(del_res.deleted)
                image_status = str(del_res.status)
                if not (del_res.deleted or del_res.status == "not_found"):
                    logger.warning(
                        "卸载清理插件镜像未完成 (%s@%s): status=%s",
                        artifact.stable_id,
                        artifact.version,
                        del_res.status,
                    )
            except Exception as exc:
                logger.warning(
                    "卸载清理插件镜像失败 (%s@%s): %s",
                    artifact.stable_id,
                    artifact.version,
                    exc,
                )
                image_status = "cleanup_failed"

    try:
        final_rec = ecosystem_domain.update_artifact(
            db,
            artifact_id,
            install_status="disabled",
            image_ref=None,
        )
        assert final_rec is not None
        audit_domain.audit(
            db,
            admin_user.id,
            "ecosystem.artifact_uninstalled",
            "local_artifact",
            artifact_id,
            actor_type="admin",
            result={"image_deleted": image_deleted, "image_status": image_status},
        )
        db.commit()
    except Exception:
        db.rollback()
        raise

    return {
        "artifact": serialize_artifact(final_rec),
        "image_deleted": image_deleted,
        "image_status": image_status,
    }


def list_catalog_artifacts_case(
    db: Session,
    user: UserRecord,
    *,
    kind: str | None = None,
    approval_status: str | None = None,
    category: str | None = None,
    tier: str | None = None,
    carrier: str | None = None,
    has_economics: bool | None = None,
    tag: str | None = None,
    in_palette: bool | None = None,
    pinned: bool | None = None,
    q: str | None = None,
) -> dict[str, Any]:
    """列出本地生态目录条目，并附带当前成员的安装/启用/选框/置顶态与多维筛选。"""
    if kind is not None and kind not in ("device_model",) + PLUGIN_KINDS:
        raise EcosystemValidationError(f"不支持的制品 kind: {kind!r}")
    artifacts = ecosystem_domain.list_artifacts(
        db, kind=kind, approval_status=approval_status
    )
    installs = {
        rec.artifact_id: rec
        for rec in ecosystem_domain.list_member_installs(db, user.id, kind=kind)
    }
    q_norm = q.strip().lower() if isinstance(q, str) and q.strip() else None
    items: list[dict[str, Any]] = []
    for item in artifacts:
        meta = item.metadata_json or {}
        install = installs.get(item.id)
        if category is not None and meta.get("category") != category:
            continue
        if tier is not None and meta.get("tier") != tier:
            continue
        if has_economics is not None and bool(meta.get("has_economics")) is not has_economics:
            continue
        tags_list = [str(t) for t in (meta.get("tags") or ())]
        if tag is not None and tag not in tags_list:
            continue
        if carrier is not None:
            carriers = (meta.get("device_summary") or {}).get("carriers") or ()
            if carrier not in carriers:
                continue
        if in_palette is not None and (
            install.in_palette if install is not None else False
        ) is not in_palette:
            continue
        if pinned is not None and (install.pinned if install is not None else False) is not pinned:
            continue
        if q_norm is not None:
            names = meta.get("names") or (meta.get("device") or {}).get("names") or {}
            haystack = " ".join(
                [
                    item.stable_id,
                    str(names.get("zh-CN") or ""),
                    str(names.get("en-US") or ""),
                    str(meta.get("description") or ""),
                    *tags_list,
                ]
            ).lower()
            if q_norm not in haystack:
                continue
        items.append(serialize_artifact(item, install=install))
    return {"items": items}


def get_catalog_artifact_case(
    db: Session,
    user: UserRecord,
    artifact_id: int,
) -> dict[str, Any]:
    """读取单个本地生态目录条目的审批态、构建自检态、诊断日志与成员安装态。"""
    artifact = ecosystem_domain.get_artifact(db, artifact_id)
    if artifact is None:
        raise EcosystemArtifactNotFoundError(
            "生态制品不存在", params={"artifact_id": artifact_id}
        )
    install = next(
        (
            rec
            for rec in ecosystem_domain.list_member_installs(db, user.id, kind=artifact.kind)
            if rec.artifact_id == artifact.id
        ),
        None,
    )
    return serialize_artifact(artifact, install=install)


def _build_device_detail_specs(db: Session, record: LocalArtifactRecord) -> dict[str, Any]:
    canon = json.loads(get_object(db, record.object_id).decode("utf-8"))
    doc_dict = device_to_dict(device_from_dict(canon))
    eq = doc_dict.get("equations") or {}
    meta = record.metadata_json or {}
    return {
        "kind": "device_model",
        "device": dict(doc_dict.get("device") or {}),
        "asset_origin": doc_dict.get("asset_origin"),
        "properties": dict(doc_dict.get("properties") or {}),
        "interfaces": dict(doc_dict.get("interfaces") or {}),
        "predefined_interfaces": dict(doc_dict.get("predefined_interfaces") or {}),
        **(
            {"regional_economics": dict(doc_dict["regional_economics"])}
            if doc_dict.get("regional_economics")
            else {}
        ),
        "equations": eq,
        "equations_summary": {
            "variable_count": len(eq.get("variables") or {}),
            "relation_count": len(eq.get("relations") or []),
        },
        "device_summary": dict(meta.get("device_summary") or {}),
    }


def _build_plugin_detail_specs(record: LocalArtifactRecord) -> dict[str, Any]:
    meta = dict(record.metadata_json)
    return {
        "kind": record.kind,
        "plugin_id": record.stable_id,
        "version": record.version,
        "license": meta.get("license"),
        "compatibility": dict(meta.get("compatibility") or {}),
        "consumes": list(meta.get("consumes") or ()),
        "produces": list(meta.get("produces") or ()),
        "capabilities": list(meta.get("capabilities") or ()),
        "modes": list(meta["modes"]) if meta.get("modes") is not None else None,
        "precisions": list(meta["precisions"]) if meta.get("precisions") is not None else None,
        "outputs": list(meta["outputs"]) if meta.get("outputs") is not None else None,
        **(
            {"indicators": list(meta["indicators"])}
            if isinstance(meta.get("indicators"), list) and meta["indicators"]
            else {}
        ),
        **(
            {"factor_presets": list(meta["factor_presets"])}
            if isinstance(meta.get("factor_presets"), list) and meta["factor_presets"]
            else {}
        ),
        **(
            {"parameter_presets": list(meta["parameter_presets"])}
            if isinstance(meta.get("parameter_presets"), list) and meta["parameter_presets"]
            else {}
        ),
        **(
            {"math_model": dict(meta["math_model"])}
            if record.kind in ("generator", "solver") and isinstance(meta.get("math_model"), Mapping)
            else {}
        ),
        "parameters_schema": dict(meta.get("parameters_schema") or {}),
        "output_contract": (
            dict(meta["output_contract"])
            if isinstance(meta.get("output_contract"), Mapping)
            else None
        ),
        "resources": dict(meta.get("resources") or {}),
        "test_count": len(meta.get("tests") or ()),
    }


def get_artifact_detail_case(
    db: Session,
    user: UserRecord,
    artifact_id: int,
) -> dict[str, Any]:
    """返回本地生态制品完整二级详情：基本信息、中英简介/更新记录、配图清单与技术规格。"""
    artifact = ecosystem_domain.get_artifact(db, artifact_id)
    if artifact is None:
        raise EcosystemArtifactNotFoundError("生态制品不存在", params={"artifact_id": artifact_id})
    install = next(
        (
            rec
            for rec in ecosystem_domain.list_member_installs(db, user.id, kind=artifact.kind)
            if rec.artifact_id == artifact.id
        ),
        None,
    )
    serialized = serialize_artifact(artifact, install=install)
    meta = artifact.metadata_json or {}
    raw_docs = meta.get("docs") if isinstance(meta.get("docs"), Mapping) else {}
    docs = {
        key: raw_docs[key]
        for key in ("readme_en", "readme_zh", "changelog_en", "changelog_zh")
        if isinstance(raw_docs.get(key), str) and raw_docs[key].strip()
    }
    raw_media = meta.get("media") if isinstance(meta.get("media"), list) else []
    media: list[dict[str, Any]] = []
    for item in raw_media:
        if not isinstance(item, Mapping):
            continue
        raw_path = str(item.get("path") or "").strip()
        if not raw_path.startswith("assets/"):
            continue
        sub_rel = raw_path[len("assets/") :]
        media.append(
            {
                "path": raw_path,
                "url": f"/api/ecosystem/artifacts/{artifact.id}/assets/{sub_rel}",
                "media_type": str(item.get("media_type") or "application/octet-stream"),
                "caption": dict(item.get("caption") or {})
                if isinstance(item.get("caption"), Mapping)
                else {},
            }
        )
    specs = (
        _build_device_detail_specs(db, artifact)
        if artifact.kind == "device_model"
        else _build_plugin_detail_specs(artifact)
    )
    return {
        "source": "local",
        "artifact": serialized,
        "docs": docs,
        "media": media,
        "specs": specs,
    }


def get_artifact_asset_case(
    db: Session,
    user: UserRecord,
    artifact_id: int,
    asset_path: str,
) -> tuple[bytes, str]:
    """按已登记媒体清单安全读取制品配图字节与 MIME 类型（禁止任意归档路径遍历）。"""
    del user
    artifact = ecosystem_domain.get_artifact(db, artifact_id)
    if artifact is None:
        raise EcosystemArtifactNotFoundError("生态制品不存在", params={"artifact_id": artifact_id})
    cleaned = asset_path.strip().lstrip("/")
    if not cleaned or "\\" in cleaned:
        raise EcosystemArtifactNotFoundError("制品配图不存在", params={"path": asset_path})
    expected_path = cleaned if cleaned.startswith("assets/") else f"assets/{cleaned}"
    raw_media = (artifact.metadata_json or {}).get("media")
    if not isinstance(raw_media, list):
        raise EcosystemArtifactNotFoundError("制品配图不存在", params={"path": asset_path})

    matched: Mapping[str, Any] | None = None
    for item in raw_media:
        if isinstance(item, Mapping) and item.get("path") == expected_path:
            matched = item
            break
    if matched is None:
        raise EcosystemArtifactNotFoundError("制品配图不存在", params={"path": asset_path})

    media_type = str(matched.get("media_type") or "application/octet-stream")
    oid = matched.get("object_id")
    if isinstance(oid, str) and oid.strip():
        return get_object(db, oid), media_type

    if artifact.kind != "device_model":
        archive_bytes = get_object(db, artifact.object_id)
        with zipfile.ZipFile(io.BytesIO(archive_bytes), mode="r") as zf:
            if expected_path in zf.namelist():
                return zf.read(expected_path), media_type
    raise EcosystemArtifactNotFoundError("制品配图内容缺失", params={"path": asset_path})


def install_artifact_for_user_case(
    db: Session,
    user: UserRecord,
    artifact_id: int,
    *,
    enabled: bool = True,
) -> dict[str, Any]:
    """当前成员安装/启用指定精确版本（同 ID 多版本可并存）。"""
    artifact = ecosystem_domain.get_artifact(db, artifact_id)
    if artifact is None:
        raise EcosystemArtifactNotFoundError("生态制品不存在", params={"artifact_id": artifact_id})
    if artifact.approval_status != "approved" or artifact.install_status != "ready":
        raise EcosystemConflictError(
            "仅已审批且状态为 ready 的制品允许成员安装启用",
            params={
                "artifact_id": artifact_id,
                "approval_status": artifact.approval_status,
                "install_status": artifact.install_status,
            },
        )
    try:
        install = ecosystem_domain.upsert_member_install(
            db, user_id=user.id, artifact=artifact, enabled=enabled
        )
        db.commit()
    except Exception:
        db.rollback()
        raise
    return serialize_artifact(artifact, install=install)


def set_member_artifact_enabled_case(
    db: Session,
    user: UserRecord,
    artifact_id: int,
    *,
    enabled: bool,
) -> dict[str, Any]:
    """当前成员停用/重启用已安装的精确版本。"""
    artifact = ecosystem_domain.get_artifact(db, artifact_id)
    if artifact is None:
        raise EcosystemArtifactNotFoundError("生态制品不存在", params={"artifact_id": artifact_id})
    try:
        install = ecosystem_domain.set_member_install_enabled(
            db, user.id, artifact_id, enabled=enabled
        )
        if install is None:
            raise EcosystemArtifactNotFoundError(
                "当前成员尚未安装该制品版本", params={"artifact_id": artifact_id}
            )
        db.commit()
    except Exception:
        db.rollback()
        raise
    return serialize_artifact(artifact, install=install)


def set_member_artifact_preferences_case(
    db: Session,
    user: UserRecord,
    artifact_id: int,
    *,
    in_palette: bool | None = None,
    pinned: bool | None = None,
) -> dict[str, Any]:
    """更新成员已安装制品的画布选框常驻（in_palette）与星标置顶（pinned）偏好。"""
    if in_palette is None and pinned is None:
        raise EcosystemValidationError("至少提供 in_palette 或 pinned 之一")
    artifact = ecosystem_domain.get_artifact(db, artifact_id)
    if artifact is None:
        raise EcosystemArtifactNotFoundError("生态制品不存在", params={"artifact_id": artifact_id})
    try:
        install = ecosystem_domain.set_member_install_preferences(
            db, user.id, artifact_id, in_palette=in_palette, pinned=pinned
        )
        if install is None:
            raise EcosystemArtifactNotFoundError(
                "当前成员尚未安装该制品版本", params={"artifact_id": artifact_id}
            )
        db.commit()
    except Exception:
        db.rollback()
        raise
    return serialize_artifact(artifact, install=install)


def uninstall_member_artifact_case(
    db: Session,
    user: UserRecord,
    artifact_id: int,
) -> dict[str, Any]:
    """成员卸载自身安装记录（不删除共享目录记录与容器镜像）。"""
    try:
        removed = ecosystem_domain.delete_member_install(db, user.id, artifact_id)
        if not removed:
            raise EcosystemArtifactNotFoundError(
                "当前成员尚未安装该制品版本", params={"artifact_id": artifact_id}
            )
        db.commit()
    except Exception:
        db.rollback()
        raise
    return {"artifact_id": artifact_id, "uninstalled": True}
