"""阶段目录汇总、在线公共市场索引/安装与无状态投稿代理用例。

核心规则：
- ``local`` 模式下禁止任何在线公共市场或投稿网关出站请求（统一 403 ECO-MARKET-LOCAL-MODE）。
- 远端下载严格校验一次 ``index.json`` 声明的 ``sha256``（``verify_external_sha256(..., required=True)``）。
- 无状态投稿代理绝不持久化、审计或打印任何明文邮箱。
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from typing import Any
from urllib.parse import urljoin, urlsplit

import httpx
from sqlalchemy.orm import Session

from iesplan import __version__
from iesplan import ecosystem as ecosystem_domain
from iesplan.application.ecosystem.common import MAX_DOC_BYTES, verify_external_sha256
from iesplan.application.ecosystem.compat import check_pies_compatibility
from iesplan.application.ecosystem.device_models import import_device_model_case
from iesplan.application.ecosystem.integration import augment_stage_registries_for_user
from iesplan.application.ecosystem.plugins import (
    install_artifact_for_user_case,
    upload_plugin_zip_case,
)
from iesplan.computation.config import build_stage_plugin_map
from iesplan.computation.protocols import thaw_json_value
from iesplan.core.errors import AppError, ForbiddenError, http_error
from iesplan.ecosystem import (
    ARTIFACT_KINDS,
    PLUGIN_KINDS,
    EcosystemArtifactNotFoundError,
    EcosystemSettingsRecord,
    EcosystemValidationError,
    LocalArtifactRecord,
)
from iesplan.identity.contracts import UserRecord

_MARKET_INDEX_SCHEMA = "ies.market-index"
_MARKET_INDEX_VERSION = "1.0.0"
_SEMVER_RE = re.compile(r"^[0-9]+\.[0-9]+\.[0-9]+$")


def build_http_client(*, timeout: float = 30.0) -> httpx.Client:
    """构建远端市场与投稿网关 HTTP 客户端（测试可注入替代）。"""
    return httpx.Client(timeout=timeout)


def _parse_semver_tuple(raw: Any, label: str) -> tuple[int, int, int]:
    if not isinstance(raw, str) or not _SEMVER_RE.fullmatch(raw):
        raise EcosystemValidationError(f"{label} 须为 X.Y.Z 语义化版本: {raw!r}")
    major, minor, patch = raw.split(".")
    return int(major), int(minor), int(patch)


def _require_online_settings(db: Session) -> EcosystemSettingsRecord:
    settings_rec = ecosystem_domain.get_settings(db)
    if settings_rec.market_mode != "online":
        raise ForbiddenError(
            "当前实例处于 local 离线模式，禁止访问在线公共市场或投稿网关",
            code="ECO-MARKET-LOCAL-MODE",
            message_key="ies.diag.ecosystem.market_local_mode",
            params={"market_mode": settings_rec.market_mode},
        )
    return settings_rec


def _require_market_index_url(settings_rec: EcosystemSettingsRecord) -> str:
    if not settings_rec.market_index_url:
        raise EcosystemValidationError(
            "在线模式下尚未配置公共市场索引地址 market_index_url",
            code="ECO-MARKET-URL-MISSING",
            params={"field": "market_index_url"},
        )
    return settings_rec.market_index_url


def _require_gateway_url(settings_rec: EcosystemSettingsRecord) -> str:
    if not settings_rec.submission_gateway_url:
        raise EcosystemValidationError(
            "在线模式下尚未配置无状态投稿网关地址 submission_gateway_url",
            code="ECO-SUBMISSION-GATEWAY-MISSING",
            params={"field": "submission_gateway_url"},
        )
    return settings_rec.submission_gateway_url


def _require_stage_registries(
    *,
    generator_registry: Any | None,
    solver_registry: Any | None,
    evaluator_registry: Any | None,
    algorithm_registry: Any | None,
) -> tuple[Any, Any, Any, Any]:
    missing = [
        name
        for name, val in (
            ("generator_registry", generator_registry),
            ("solver_registry", solver_registry),
            ("evaluator_registry", evaluator_registry),
            ("algorithm_registry", algorithm_registry),
        )
        if val is None
    ]
    if missing:
        raise AppError(
            f"阶段目录服务缺少组合根注入注册表: {', '.join(missing)}",
            code="SYS-BOOT-001",
            message_key="ies.diag.system.bootstrap_missing",
            params={"missing": missing},
        )
    return (
        generator_registry,
        solver_registry,
        evaluator_registry,
        algorithm_registry,
    )


def get_stage_catalog_case(
    db: Session,
    user: UserRecord,
    *,
    generator_registry: Any | None = None,
    solver_registry: Any | None = None,
    evaluator_registry: Any | None = None,
    algorithm_registry: Any | None = None,
) -> dict[str, Any]:
    """返回当前成员可见的动态阶段算法目录（所有已安装启用且 ready 的生态插件，含官方套件）。"""
    base_gen, base_solv, base_eval, base_algo = _require_stage_registries(
        generator_registry=generator_registry,
        solver_registry=solver_registry,
        evaluator_registry=evaluator_registry,
        algorithm_registry=algorithm_registry,
    )
    enabled_plugins = ecosystem_domain.list_enabled_artifacts_for_user(db, user.id, kinds=PLUGIN_KINDS)
    eco_by_ref: dict[str, LocalArtifactRecord] = {rec.ref: rec for rec in enabled_plugins}

    aug_gen, aug_solv, aug_eval, aug_algo = augment_stage_registries_for_user(
        db,
        user_id=user.id,
        generator_registry=base_gen,
        solver_registry=base_solv,
        evaluator_registry=base_eval,
        algorithm_registry=base_algo,
    )
    spec_map = build_stage_plugin_map(
        generator_registry=aug_gen,
        solver_registry=aug_solv,
        evaluator_registry=aug_eval,
        algorithm_registry=aug_algo,
    )

    buckets: dict[str, list[dict[str, Any]]] = {
        "data_generators": [],
        "generators": [],
        "solvers": [],
        "evaluators": [],
        "algorithms": [],
    }
    kind_to_bucket = {
        "generator": "generators",
        "solver": "solvers",
        "evaluator": "evaluators",
        "algorithm": "algorithms",
    }

    for rec in sorted(
        (r for r in enabled_plugins if r.kind == "data_generator"),
        key=lambda r: r.ref,
    ):
        meta = rec.metadata_json
        entry_dg: dict[str, Any] = {
            "ref": rec.ref,
            "stable_id": rec.stable_id,
            "version": rec.version,
            "name": dict(meta.get("name") or {}),
            "description": str(meta.get("description") or ""),
            "consumes": list(meta.get("consumes") or ()),
            "produces": list(meta.get("produces") or ()),
            "parameters_schema": dict(meta.get("parameters_schema") or {}),
            "output_contract": dict(meta.get("output_contract") or {}),
            "source": "ecosystem",
        }
        if "capabilities" in meta:
            entry_dg["capabilities"] = list(meta.get("capabilities") or ())
        buckets["data_generators"].append(entry_dg)

    for ref in sorted(spec_map):
        spec = spec_map[ref]
        bucket_key = kind_to_bucket.get(spec.kind)
        if bucket_key is None:
            continue
        eco_rec = eco_by_ref.get(ref)
        description = str(eco_rec.metadata_json.get("description") or "") if eco_rec is not None else ""
        entry: dict[str, Any] = {
            "ref": spec.ref,
            "stable_id": spec.plugin_id,
            "version": spec.version,
            "description": description,
            "consumes": list(spec.consumes),
            "produces": list(spec.produces),
            "parameters_schema": thaw_json_value(spec.parameters_schema),
            "source": "ecosystem",
        }
        if eco_rec is not None:
            meta = eco_rec.metadata_json
            if "capabilities" in meta:
                entry["capabilities"] = list(meta.get("capabilities") or ())
            if "modes" in meta:
                entry["modes"] = list(meta["modes"])
            if "precisions" in meta:
                entry["precisions"] = list(meta["precisions"])
            if "outputs" in meta:
                entry["outputs"] = list(meta["outputs"])
        if spec.kind in ("generator", "solver") and spec.math_model is not None:
            entry["math_model"] = thaw_json_value(spec.math_model)
        if spec.kind == "evaluator" and spec.indicators:
            entry["indicators"] = thaw_json_value(spec.indicators)
        if spec.kind in ("evaluator", "algorithm"):
            if spec.factor_presets:
                entry["factor_presets"] = thaw_json_value(spec.factor_presets)
            if spec.parameter_presets:
                entry["parameter_presets"] = thaw_json_value(spec.parameter_presets)
        buckets[bucket_key].append(entry)
    return buckets


def _validate_market_index_payload(raw_data: Any) -> dict[str, Any]:
    """仅校市场索引顶层结构、schema 标识与每个制品条目最小必需字段。"""
    if not isinstance(raw_data, Mapping):
        raise EcosystemValidationError("公共市场 index.json 顶层须为 JSON 对象")
    if (
        raw_data.get("schema") != _MARKET_INDEX_SCHEMA
        or raw_data.get("schema_version") != _MARKET_INDEX_VERSION
    ):
        raise EcosystemValidationError(
            f"公共市场 index.json schema 不匹配: "
            f"{raw_data.get('schema')!r}@{raw_data.get('schema_version')!r}"
        )
    artifacts = raw_data.get("artifacts")
    if not isinstance(artifacts, list):
        raise EcosystemValidationError("market index artifacts 须为数组")

    for idx, entry in enumerate(artifacts):
        if not isinstance(entry, Mapping):
            raise EcosystemValidationError(f"market index artifacts[{idx}] 须为对象")
        kind = entry.get("kind")
        if kind not in ARTIFACT_KINDS:
            raise EcosystemValidationError(f"market index artifacts[{idx}].kind 非法: {kind!r}")
        if not isinstance(entry.get("id"), str) or not str(entry["id"]).strip():
            raise EcosystemValidationError(f"market index artifacts[{idx}].id 须为非空字符串")
        if not isinstance(entry.get("url"), str) or not str(entry["url"]).strip():
            raise EcosystemValidationError(f"market index artifacts[{idx}].url 须为非空字符串")
        if not isinstance(entry.get("sha256"), str) or not str(entry["sha256"]).strip():
            raise EcosystemValidationError(f"market index artifacts[{idx}].sha256 须为非空字符串")
        if kind == "device_model":
            rev = entry.get("revision")
            if isinstance(rev, bool) or not isinstance(rev, int) or rev < 1:
                raise EcosystemValidationError(f"market index artifacts[{idx}].revision 须为正整数")
        else:
            ver = entry.get("version")
            if not isinstance(ver, str) or not ver.strip():
                raise EcosystemValidationError(f"market index artifacts[{idx}].version 须为非空字符串")
    return dict(raw_data)


def _fetch_market_index_doc(market_index_url: str, *, client: httpx.Client) -> dict[str, Any]:
    try:
        resp = client.get(market_index_url)
    except httpx.HTTPError as exc:
        raise http_error(
            502,
            "ECO-MARKET-FETCH-FAILED",
            "ies.diag.ecosystem.market_fetch_failed",
            detail=str(exc),
        ) from exc
    if resp.status_code >= 400:
        raise http_error(
            502,
            "ECO-MARKET-FETCH-FAILED",
            "ies.diag.ecosystem.market_fetch_failed",
            upstream_status=resp.status_code,
        )
    try:
        raw_doc = json.loads(resp.content.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise EcosystemValidationError(f"公共市场 index.json 解析失败: {exc}") from exc
    return _validate_market_index_payload(raw_doc)


def _is_entry_compatible(
    entry: Mapping[str, Any],
    *,
    pies_version: str = __version__,
) -> bool:
    raw_compat = entry.get("compatibility")
    if not isinstance(raw_compat, Mapping) or raw_compat.get("pies") is None:
        return True
    try:
        check_pies_compatibility(
            pies_version,
            str(raw_compat["pies"]),
            target_name="pies",
            artifact_label=f"制品 {entry.get('id', '')!r}",
        )
    except EcosystemValidationError:
        return False
    return True


def _is_update_available(entry: Mapping[str, Any], local: LocalArtifactRecord | None) -> bool:
    if local is None or not _is_entry_compatible(entry):
        return False
    if entry["kind"] == "device_model":
        if not local.version.isdigit():
            return False
        return int(entry["revision"]) > int(local.version)
    try:
        remote_t = _parse_semver_tuple(entry["version"], "remote_version")
        local_t = _parse_semver_tuple(local.version, "local_version")
    except EcosystemValidationError:
        return False
    return remote_t > local_t


def _resolve_market_item_url(index_url: str, raw_url: str) -> str:
    candidate = raw_url.strip()
    if not candidate:
        raise EcosystemValidationError("远端制品下载地址不能为空")
    resolved = urljoin(index_url, candidate)
    parsed = urlsplit(resolved)
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
        raise EcosystemValidationError(f"远端制品下载地址须为合法 HTTP(S) URL: {resolved!r}")
    return resolved


def get_market_index_case(
    db: Session,
    user: UserRecord,
    *,
    http_client: httpx.Client | None = None,
) -> dict[str, Any]:
    """在线模式下拉取远端公共市场 index.json，并叠加当前成员的三态视图。"""
    settings_rec = _require_online_settings(db)
    index_url = _require_market_index_url(settings_rec)

    if http_client is not None:
        index_doc = _fetch_market_index_doc(index_url, client=http_client)
    else:
        with build_http_client() as client:
            index_doc = _fetch_market_index_doc(index_url, client=client)

    local_artifacts = ecosystem_domain.list_artifacts(db)
    local_by_id: dict[tuple[str, str], LocalArtifactRecord] = {
        (rec.kind, rec.stable_id): rec for rec in local_artifacts
    }
    installs = {
        rec.artifact_id: rec for rec in ecosystem_domain.list_member_installs(db, user.id)
    }

    items: list[dict[str, Any]] = []
    for entry in index_doc["artifacts"]:
        kind = str(entry["kind"])
        art_id = str(entry["id"])
        local = local_by_id.get((kind, art_id))
        install = installs.get(local.id) if local is not None else None
        if local is not None and local.approval_status == "approved" and local.install_status == "ready":
            member_state = (
                "local_installed" if install is not None and install.enabled else "local_uninstalled"
            )
        else:
            member_state = "remote"
        readme_rel = entry.get("readme_url")
        readme_zh_rel = entry.get("readme_zh_url")
        changelog_rel = entry.get("changelog_url")
        changelog_zh_rel = entry.get("changelog_zh_url")
        resolved_media: list[dict[str, Any]] = []
        raw_media = entry.get("media")
        if isinstance(raw_media, list):
            for m in raw_media:
                if not isinstance(m, Mapping) or not isinstance(m.get("url"), str):
                    continue
                resolved_media.append(
                    {
                        "url": _resolve_market_item_url(index_url, str(m["url"])),
                        "media_type": str(m.get("media_type") or "application/octet-stream"),
                        "caption": dict(m.get("caption") or {})
                        if isinstance(m.get("caption"), Mapping)
                        else {},
                    }
                )
        raw_name = entry.get("name")
        raw_compat = entry.get("compatibility")
        raw_maintainer_email = entry.get("maintainer_email")
        maintainer_email = (
            raw_maintainer_email.strip().lower()
            if isinstance(raw_maintainer_email, str) and raw_maintainer_email.strip()
            else None
        )
        items.append(
            {
                "id": art_id,
                "kind": kind,
                "version": str(entry["revision"]) if kind == "device_model" else str(entry["version"]),
                "revision": int(entry["revision"]) if kind == "device_model" else None,
                "name": dict(raw_name) if isinstance(raw_name, Mapping) else {},
                "description": str(entry.get("description") or ""),
                "publisher": str(entry.get("publisher") or ""),
                "maintainer_email": maintainer_email,
                "license": str(entry.get("license") or ""),
                "compatibility": dict(raw_compat) if isinstance(raw_compat, Mapping) else {},
                "compatible": _is_entry_compatible(entry),
                "consumes": list(entry.get("consumes") or ()),
                "produces": list(entry.get("produces") or ()),
                **(
                    {
                        "device_summary": (
                            dict(entry["device_summary"])
                            if isinstance(entry.get("device_summary"), Mapping)
                            else None
                        ),
                    }
                    if kind == "device_model"
                    else {}
                ),
                **(
                    {"indicators": list(entry["indicators"])}
                    if kind == "evaluator" and isinstance(entry.get("indicators"), list)
                    else {}
                ),
                **(
                    {"math_model": dict(entry["math_model"])}
                    if kind in ("generator", "solver") and isinstance(entry.get("math_model"), Mapping)
                    else {}
                ),
                "sha256": str(entry["sha256"]),
                "size_bytes": int(entry.get("size_bytes") or 0),
                "readme_url": (
                    _resolve_market_item_url(index_url, str(readme_rel))
                    if readme_rel
                    else None
                ),
                "readme_zh_url": (
                    _resolve_market_item_url(index_url, str(readme_zh_rel))
                    if readme_zh_rel
                    else None
                ),
                "changelog_url": (
                    _resolve_market_item_url(index_url, str(changelog_rel))
                    if changelog_rel
                    else None
                ),
                "changelog_zh_url": (
                    _resolve_market_item_url(index_url, str(changelog_zh_rel))
                    if changelog_zh_rel
                    else None
                ),
                "media": resolved_media,
                "member_state": member_state,
                "local_artifact_id": local.id if local is not None else None,
                "local_version": local.version if local is not None else None,
                "update_available": _is_update_available(entry, local),
            }
        )

    return {
        "items": items,
        "generated_at": str(index_doc.get("generated_at") or ""),
        "market_index_url": index_url,
    }


def _select_market_entry(
    index_doc: Mapping[str, Any],
    *,
    artifact_id: str,
    kind: str,
    version_or_revision: str | int | None,
) -> Mapping[str, Any]:
    candidates = [
        entry
        for entry in index_doc["artifacts"]
        if entry["id"] == artifact_id and entry["kind"] == kind
    ]
    if not candidates:
        raise EcosystemArtifactNotFoundError(
            "公共市场索引中未找到指定制品",
            code="ECO-MARKET-ARTIFACT-NOT-FOUND",
            params={"artifact_id": artifact_id, "kind": kind},
        )
    if version_or_revision is not None:
        target = str(version_or_revision).strip()
        for entry in candidates:
            entry_ver = str(entry["revision"]) if kind == "device_model" else str(entry["version"])
            if entry_ver == target:
                return entry
        raise EcosystemArtifactNotFoundError(
            "公共市场索引中未找到指定版本或修订的制品",
            code="ECO-MARKET-ARTIFACT-NOT-FOUND",
            params={
                "artifact_id": artifact_id,
                "kind": kind,
                "version_or_revision": target,
            },
        )
    compatible_candidates = [e for e in candidates if _is_entry_compatible(e)]
    pool = compatible_candidates or candidates
    if kind == "device_model":
        return max(pool, key=lambda e: int(e["revision"]))
    return max(pool, key=lambda e: _parse_semver_tuple(e["version"], "market.version"))


def _fetch_optional_doc_text(client: httpx.Client, url: str) -> str | None:
    try:
        resp = client.get(url)
    except httpx.HTTPError:
        return None
    if resp.status_code >= 400:
        return None
    content = resp.content
    if len(content) > MAX_DOC_BYTES:
        return None
    try:
        return content.decode("utf-8")
    except UnicodeDecodeError:
        return None


def get_market_artifact_detail_case(
    db: Session,
    user: UserRecord,
    *,
    kind: str,
    artifact_id: str,
    version_or_revision: str | int | None = None,
    http_client: httpx.Client | None = None,
) -> dict[str, Any]:
    """在线模式下读取公共市场条目的远端说明文档、更新记录、配图清单与本地安装状态。"""
    settings_rec = _require_online_settings(db)
    index_url = _require_market_index_url(settings_rec)
    if kind not in ARTIFACT_KINDS:
        raise EcosystemValidationError(f"不支持的制品 kind: {kind!r}", params={"kind": kind})
    if not isinstance(artifact_id, str) or not artifact_id.strip():
        raise EcosystemValidationError("artifact_id 不能为空", params={"field": "artifact_id"})

    def _load(client: httpx.Client) -> tuple[Mapping[str, Any], dict[str, str]]:
        index_doc = _fetch_market_index_doc(index_url, client=client)
        selected = _select_market_entry(
            index_doc,
            artifact_id=artifact_id.strip(),
            kind=kind,
            version_or_revision=version_or_revision,
        )
        doc_urls = {
            "readme_en": selected.get("readme_url"),
            "readme_zh": selected.get("readme_zh_url"),
            "changelog_en": selected.get("changelog_url"),
            "changelog_zh": selected.get("changelog_zh_url"),
        }
        docs_out: dict[str, str] = {}
        for doc_key, raw_url in doc_urls.items():
            if not isinstance(raw_url, str) or not raw_url.strip():
                continue
            resolved = _resolve_market_item_url(index_url, raw_url)
            text = _fetch_optional_doc_text(client, resolved)
            if text is not None and text.strip():
                docs_out[doc_key] = text
        return selected, docs_out

    if http_client is not None:
        entry, docs = _load(http_client)
    else:
        with build_http_client() as client:
            entry, docs = _load(client)

    local = ecosystem_domain.get_artifact_by_stable_id(db, kind, str(entry["id"]))
    local_payload = None
    if local is not None:
        install = next(
            (
                rec
                for rec in ecosystem_domain.list_member_installs(db, user.id, kind=local.kind)
                if rec.artifact_id == local.id
            ),
            None,
        )
        from iesplan.application.ecosystem.common import serialize_artifact

        local_payload = serialize_artifact(local, install=install)

    media_out: list[dict[str, Any]] = []
    raw_media = entry.get("media")
    if isinstance(raw_media, list):
        for m in raw_media:
            if not isinstance(m, Mapping) or not isinstance(m.get("url"), str):
                continue
            raw_url = str(m["url"])
            rel_path = (
                "assets/" + raw_url.split(".assets/", 1)[1]
                if ".assets/" in raw_url
                else raw_url
            )
            media_out.append(
                {
                    "path": rel_path,
                    "url": _resolve_market_item_url(index_url, raw_url),
                    "media_type": str(m.get("media_type") or "application/octet-stream"),
                    "caption": dict(m.get("caption") or {})
                    if isinstance(m.get("caption"), Mapping)
                    else {},
                }
            )

    raw_name = entry.get("name")
    raw_compat = entry.get("compatibility")
    raw_maintainer_email = entry.get("maintainer_email")
    dev_extra: dict[str, Any] = {}
    if kind == "device_model":
        dev_summary = entry.get("device_summary")
        dev_extra = {
            "device_summary": dict(dev_summary) if isinstance(dev_summary, Mapping) else None,
        }
    elif kind == "evaluator" and isinstance(entry.get("indicators"), list):
        dev_extra = {
            "indicators": list(entry["indicators"]),
        }
    elif kind in ("generator", "solver") and isinstance(entry.get("math_model"), Mapping):
        dev_extra = {
            "math_model": dict(entry["math_model"]),
        }
    return {
        "source": "market",
        "item": {
            "id": str(entry["id"]),
            "kind": kind,
            "version": str(entry["revision"]) if kind == "device_model" else str(entry["version"]),
            "revision": int(entry["revision"]) if kind == "device_model" else None,
            "name": dict(raw_name) if isinstance(raw_name, Mapping) else {},
            "description": str(entry.get("description") or ""),
            "publisher": str(entry.get("publisher") or ""),
            "maintainer_email": (
                raw_maintainer_email.strip().lower()
                if isinstance(raw_maintainer_email, str) and raw_maintainer_email.strip()
                else None
            ),
            "license": str(entry.get("license") or ""),
            "compatibility": dict(raw_compat) if isinstance(raw_compat, Mapping) else {},
            "consumes": list(entry.get("consumes") or ()),
            "produces": list(entry.get("produces") or ()),
            **dev_extra,
            "sha256": str(entry["sha256"]),
            "size_bytes": int(entry.get("size_bytes") or 0),
        },
        "local_artifact": local_payload,
        "docs": docs,
        "media": media_out,
        "specs": {
            "kind": kind,
            "compatibility": dict(raw_compat) if isinstance(raw_compat, Mapping) else {},
            "consumes": list(entry.get("consumes") or ()),
            "produces": list(entry.get("produces") or ()),
            **dev_extra,
        },
    }


def install_from_market_case(
    db: Session,
    user: UserRecord,
    *,
    artifact_id: str,
    kind: str,
    version_or_revision: str | int | None = None,
    scheduler: Any | None = None,
    job_runner_client: Any | None = None,
    session_factory: Any | None = None,
    plugin_source_root: Any | None = None,
    stage_root: Any | None = None,
    wait_for_build: bool = True,
    http_client: httpx.Client | None = None,
) -> dict[str, Any]:
    """从在线公共市场下载制品、校验一次权威 SHA-256 并免审批入库安装。"""
    settings_rec = _require_online_settings(db)
    index_url = _require_market_index_url(settings_rec)
    if kind not in ARTIFACT_KINDS:
        raise EcosystemValidationError(f"不支持的制品 kind: {kind!r}", params={"kind": kind})
    if not isinstance(artifact_id, str) or not artifact_id.strip():
        raise EcosystemValidationError("artifact_id 不能为空", params={"field": "artifact_id"})

    def _download_from_client(client: httpx.Client) -> tuple[Mapping[str, Any], bytes]:
        index_doc = _fetch_market_index_doc(index_url, client=client)
        entry = _select_market_entry(
            index_doc,
            artifact_id=artifact_id.strip(),
            kind=kind,
            version_or_revision=version_or_revision,
        )
        raw_compat = entry.get("compatibility")
        if isinstance(raw_compat, Mapping) and raw_compat.get("pies") is not None:
            check_pies_compatibility(
                __version__,
                str(raw_compat["pies"]),
                target_name="pies",
                artifact_label=f"制品 {entry['id']!r}",
            )
        download_url = _resolve_market_item_url(index_url, str(entry["url"]))
        try:
            resp = client.get(download_url)
        except httpx.HTTPError as exc:
            raise http_error(
                502,
                "ECO-MARKET-FETCH-FAILED",
                "ies.diag.ecosystem.market_fetch_failed",
                detail=str(exc),
            ) from exc
        if resp.status_code >= 400:
            raise http_error(
                502,
                "ECO-MARKET-FETCH-FAILED",
                "ies.diag.ecosystem.market_fetch_failed",
                upstream_status=resp.status_code,
            )
        return entry, bytes(resp.content)

    if http_client is not None:
        entry, raw_bytes = _download_from_client(http_client)
    else:
        with build_http_client() as client:
            entry, raw_bytes = _download_from_client(client)

    expected_sha256 = str(entry["sha256"])
    verify_external_sha256(raw_bytes, expected_sha256, required=True)

    selected_id = str(entry["id"])
    if kind == "device_model":
        artifact_payload = import_device_model_case(
            db,
            user,
            yaml_text=raw_bytes,
            revision=int(entry["revision"]),
            source_origin="online_market",
            expected_device_id=selected_id,
        )
    else:
        artifact_payload = upload_plugin_zip_case(
            db,
            user,
            zip_bytes=raw_bytes,
            source_origin="online_market",
            scheduler=scheduler,
            job_runner_client=job_runner_client,
            session_factory=session_factory,
            plugin_source_root=plugin_source_root,
            stage_root=stage_root,
            wait_for_build=wait_for_build,
            expected_identity=(selected_id, kind, str(entry["version"])),
        )
        if artifact_payload.get("install_status") == "ready" and not artifact_payload.get("enabled"):
            artifact_payload = install_artifact_for_user_case(
                db,
                user,
                int(artifact_payload["id"]),
                enabled=True,
            )

    return {
        "artifact": artifact_payload,
        "installed": bool(artifact_payload.get("installed", False)),
    }


def _gateway_error(resp: httpx.Response, *, code: str) -> AppError:
    detail = f"submission gateway returned HTTP {resp.status_code}"
    try:
        payload = resp.json()
        if isinstance(payload, Mapping) and isinstance(payload.get("detail"), str):
            detail = payload["detail"]
    except ValueError:
        pass
    status = resp.status_code if 400 <= resp.status_code < 500 else 502
    return http_error(
        status,
        code,
        "ies.diag.ecosystem.gateway_error",
        upstream_status=resp.status_code,
        detail=detail,
    )


def _gateway_url(base_url: str, path: str) -> str:
    return urljoin(base_url.rstrip("/") + "/", path.lstrip("/"))


def request_market_otp_case(
    db: Session,
    user: UserRecord,
    *,
    email: str,
    public_email_consent: bool = False,
    http_client: httpx.Client | None = None,
) -> dict[str, Any]:
    """无状态代理：向投稿网关请求邮箱 OTP 挑战（主程序不存储、不记录投稿人邮箱）。"""
    del user
    settings_rec = _require_online_settings(db)
    gateway_url = _require_gateway_url(settings_rec)
    if public_email_consent is not True:
        raise http_error(
            422,
            "ECO-MARKET-CONSENT-REQUIRED",
            "ies.diag.ecosystem.gateway_error",
            detail="Public maintainer email consent is required before requesting a verification code",
        )
    if not isinstance(email, str) or not email.strip():
        raise EcosystemValidationError("email 不能为空", params={"field": "email"})

    endpoint = _gateway_url(gateway_url, "/v1/otp/request")
    payload = {"email": email, "public_email_consent": True}
    try:
        if http_client is not None:
            resp = http_client.post(endpoint, json=payload)
        else:
            with build_http_client() as client:
                resp = client.post(endpoint, json=payload)
    except httpx.HTTPError as exc:
        raise http_error(
            502,
            "ECO-MARKET-GATEWAY-ERROR",
            "ies.diag.ecosystem.gateway_error",
            detail=type(exc).__name__,
        ) from exc

    if resp.status_code >= 400:
        raise _gateway_error(resp, code="ECO-MARKET-OTP-REQUEST-FAILED")
    data = resp.json()
    return {
        "challenge_token": str(data["challenge_token"]),
        "expires_in": int(data["expires_in"]),
    }


def verify_market_otp_case(
    db: Session,
    user: UserRecord,
    *,
    email: str,
    otp_code: str,
    challenge_token: str,
    http_client: httpx.Client | None = None,
) -> dict[str, Any]:
    """无状态代理：向投稿网关校验 OTP 并换取短期投稿令牌（零明文邮箱留存）。"""
    del user
    settings_rec = _require_online_settings(db)
    gateway_url = _require_gateway_url(settings_rec)
    if not isinstance(email, str) or not email.strip():
        raise EcosystemValidationError("email 不能为空", params={"field": "email"})
    if not isinstance(otp_code, str) or not otp_code.strip():
        raise EcosystemValidationError("otp_code 不能为空", params={"field": "otp_code"})
    if not isinstance(challenge_token, str) or not challenge_token.strip():
        raise EcosystemValidationError("challenge_token 不能为空", params={"field": "challenge_token"})

    endpoint = _gateway_url(gateway_url, "/v1/otp/verify")
    payload = {"email": email, "otp_code": otp_code, "challenge_token": challenge_token}
    try:
        if http_client is not None:
            resp = http_client.post(endpoint, json=payload)
        else:
            with build_http_client() as client:
                resp = client.post(endpoint, json=payload)
    except httpx.HTTPError as exc:
        raise http_error(
            502,
            "ECO-MARKET-GATEWAY-ERROR",
            "ies.diag.ecosystem.gateway_error",
            detail=type(exc).__name__,
        ) from exc

    if resp.status_code >= 400:
        raise _gateway_error(resp, code="ECO-MARKET-OTP-VERIFY-FAILED")
    data = resp.json()
    return {
        "submission_token": str(data["submission_token"]),
        "expires_in": int(data["expires_in"]),
    }


def submit_to_market_case(
    db: Session,
    user: UserRecord,
    *,
    submission_token: str,
    kind: str,
    file_bytes: bytes,
    filename: str,
    version_or_revision: str | None = None,
    license_name: str | None = None,
    description: str | None = None,
    readme_markdown: str | None = None,
    http_client: httpx.Client | None = None,
) -> dict[str, Any]:
    """无状态代理：持 submission_token 向投稿网关转发制品包与元数据生成市场 PR。"""
    del user
    settings_rec = _require_online_settings(db)
    gateway_url = _require_gateway_url(settings_rec)
    if kind not in ARTIFACT_KINDS:
        raise EcosystemValidationError(f"不支持的制品 kind: {kind!r}", params={"kind": kind})
    if not isinstance(submission_token, str) or not submission_token.strip():
        raise EcosystemValidationError("submission_token 不能为空", params={"field": "submission_token"})
    if not file_bytes:
        raise EcosystemValidationError("投稿制品文件不能为空", params={"field": "file"})

    form_data: dict[str, str] = {"kind": kind}
    if kind == "device_model" and version_or_revision is not None and str(version_or_revision).strip():
        raw_rev = str(version_or_revision).strip()
        if raw_rev.startswith("r") and raw_rev[1:].isdigit():
            raw_rev = raw_rev[1:]
        form_data["revision"] = raw_rev
    if description is not None and description.strip():
        form_data["description"] = description.strip()
    if license_name is not None and license_name.strip():
        form_data["license"] = license_name.strip()
    if readme_markdown is not None and readme_markdown.strip():
        form_data["readme_markdown"] = readme_markdown.strip()

    submit_bytes = bytes(file_bytes)
    submit_filename = filename or ("artifact.device.zip" if kind == "device_model" else "plugin.zip")
    if kind == "device_model" and not submit_bytes.startswith((b"PK\x03\x04", b"PK\x05\x06")):
        from iesplan.core.yamlmini import YamlParseError
        from iesplan.core.yamlmini import load as _yaml_load
        from iesplan.devices import pack_device_zip, parse_device_model_v2

        try:
            raw_map = _yaml_load(submit_bytes.decode("utf-8"))
        except (UnicodeDecodeError, YamlParseError) as exc:
            raise EcosystemValidationError(f"投稿设备 YAML 解析失败: {exc}") from exc
        if not isinstance(raw_map, Mapping):
            raise EcosystemValidationError("投稿设备 YAML 顶层须为 mapping")
        parsed = parse_device_model_v2(raw_map)
        if not parsed.ok or parsed.document is None or parsed.document.device is None:
            raise EcosystemValidationError("投稿设备 YAML 未通过契约校验")
        rev_int = int(form_data.get("revision") or 1)
        meta_yaml = {
            "schema": "ies.market-artifact-meta",
            "schema_version": "1.0.0",
            "id": parsed.document.device.id,
            "kind": "device_model",
            "revision": rev_int,
            "description": (description or "").strip(),
            "license": (license_name or "MPL-2.0").strip(),
        }
        submit_bytes = pack_device_zip(
            parsed.document,
            raw_yaml_bytes=submit_bytes,
            meta_yaml=meta_yaml,
            readme_files=(
                {"README.md": readme_markdown.strip()}
                if readme_markdown and readme_markdown.strip()
                else None
            ),
        )
        submit_filename = f"{parsed.document.device.id}-r{rev_int}.device.zip"

    endpoint = _gateway_url(gateway_url, "/v1/submissions")
    headers = {"Authorization": f"Bearer {submission_token.strip()}"}
    files = {
        "file": (
            submit_filename,
            submit_bytes,
            "application/octet-stream",
        )
    }
    try:
        if http_client is not None:
            resp = http_client.post(endpoint, headers=headers, data=form_data, files=files)
        else:
            with build_http_client() as client:
                resp = client.post(endpoint, headers=headers, data=form_data, files=files)
    except httpx.HTTPError as exc:
        raise http_error(
            502,
            "ECO-MARKET-GATEWAY-ERROR",
            "ies.diag.ecosystem.gateway_error",
            detail=type(exc).__name__,
        ) from exc

    if resp.status_code >= 400:
        raise _gateway_error(resp, code="ECO-MARKET-SUBMIT-FAILED")
    data = resp.json()
    return {
        "updated": bool(data.get("updated", False)),
        "duplicate": bool(data.get("duplicate", False)),
        "pr_number": int(data["pr_number"]),
        "pr_url": str(data["pr_url"]),
        "branch": str(data["branch"]),
        "artifact_id": str(data.get("artifact_id") or ""),
        "kind": kind,
    }
