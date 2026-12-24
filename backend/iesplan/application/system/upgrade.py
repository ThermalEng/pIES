"""Application use cases for in-app update detection and one-click auto-upgrade."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

import iesplan
from iesplan import audit as audit_domain
from iesplan import tasks as tasks_domain
from iesplan.application.system.registry import fetch_latest_backend_meta
from iesplan.computation.runtime.job_runner_client import (
    JobRunnerBadRequestError,
    JobRunnerClientError,
    JobRunnerConflictError,
    JobRunnerUnavailableError,
)
from iesplan.config import settings

_SEMVER_RE = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)(?:-[A-Za-z0-9.-]+)?$")
_TAG_RE = re.compile(r"^v\d+\.\d+\.\d+(?:-[A-Za-z0-9.-]+)?$")
_REGISTRY_RE = re.compile(r"^[A-Za-z0-9._:/-]+$")

AUDIT_SYSTEM_UPGRADE_TRIGGERED = "system.upgrade_triggered"

REGISTRY_PRESETS: tuple[dict[str, str], ...] = (
    {
        "id": "tcr",
        "region": "cn",
        "label_zh": "腾讯云 TCR（中国大陆主源）",
        "label_en": "Tencent Cloud TCR (China Primary)",
        "image_prefix": "ccr.ccs.tencentyun.com/pies",
        "infra_prefix": "ccr.ccs.tencentyun.com/pies/",
    },
    {
        "id": "acr",
        "region": "cn",
        "label_zh": "阿里云 ACR（中国大陆备源）",
        "label_en": "Alibaba Cloud ACR (China Backup)",
        "image_prefix": "crpi-ty6fp8mdtqs2ifv2.cn-hangzhou.personal.cr.aliyuncs.com/pies",
        "infra_prefix": "crpi-ty6fp8mdtqs2ifv2.cn-hangzhou.personal.cr.aliyuncs.com/pies/",
    },
    {
        "id": "ghcr",
        "region": "global",
        "label_zh": "GitHub GHCR（国际主源）",
        "label_en": "GitHub GHCR (Global Primary)",
        "image_prefix": "ghcr.io/thermaleng",
        "infra_prefix": "",
    },
    {
        "id": "dockerhub",
        "region": "global",
        "label_zh": "Docker Hub（国际备源）",
        "label_en": "Docker Hub (Global Backup)",
        "image_prefix": "docker.io/wcysylmc666",
        "infra_prefix": "",
    },
)


class SystemUpgradeError(ValueError):
    """Invalid upgrade request or blocked by compatibility / deployment mode."""


class SystemUpgradeConflictError(RuntimeError):
    """Upgrade blocked by active tasks or another upgrade already running."""


class SystemUpgradeUnavailableError(RuntimeError):
    """job_runner proxy is unavailable."""


def _parse_semver(raw: str | None) -> tuple[int, int, int] | None:
    if not raw:
        return None
    m = _SEMVER_RE.match(raw.strip())
    if not m:
        return None
    return (int(m.group(1)), int(m.group(2)), int(m.group(3)))


def _is_newer_version(latest: str | None, current: str | None) -> bool:
    t_latest = _parse_semver(latest)
    t_current = _parse_semver(current)
    if t_latest is None or t_current is None:
        return False
    return t_latest > t_current


def _is_version_at_least(current: str | None, minimum: str | None) -> bool:
    if not minimum:
        return True
    t_current = _parse_semver(current)
    t_min = _parse_semver(minimum)
    if t_current is None or t_min is None:
        return True
    return t_current >= t_min


def _default_image_prefix() -> str:
    if settings.image_prefix.strip():
        return settings.image_prefix.strip().rstrip("/")
    if settings.mirror.strip().lower() in ("cn", "china", "zh", "mainland"):
        return REGISTRY_PRESETS[0]["image_prefix"]
    return REGISTRY_PRESETS[2]["image_prefix"]


def _resolve_infra_prefix(image_prefix: str, explicit_infra: str | None = None) -> str:
    if explicit_infra is not None:
        cleaned = explicit_infra.strip()
        if not cleaned:
            return ""
        return cleaned if cleaned.endswith("/") else f"{cleaned}/"
    for preset in REGISTRY_PRESETS:
        if preset["image_prefix"] == image_prefix:
            return preset["infra_prefix"]
    if image_prefix == settings.image_prefix.strip().rstrip("/"):
        cleaned = settings.infra_prefix.strip()
        return cleaned if (not cleaned or cleaned.endswith("/")) else f"{cleaned}/"
    return ""


def _changelog_url(tag: str | None, mirror: str) -> str:
    is_cn = mirror.strip().lower() in ("cn", "china", "zh", "mainland")
    if tag:
        if is_cn:
            return f"https://gitee.com/ThermalEng/pIES/releases/tag/{tag}"
        return f"https://github.com/ThermalEng/pIES/releases/tag/{tag}"
    if is_cn:
        return "https://gitee.com/ThermalEng/pIES/releases"
    return "https://github.com/ThermalEng/pIES/releases"


def _active_tasks_count(db: Session) -> int:
    by_status = tasks_domain.count_tasks_by_status(db)
    return int(by_status.get("queued", 0)) + int(by_status.get("running", 0))


def _read_local_upgrade_status_file() -> dict[str, Any]:
    path = Path(settings.data_dir) / "system" / "upgrade-status.json"
    if not path.is_file():
        return {"status": "idle", "logs": []}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            data.setdefault("status", "idle")
            data.setdefault("logs", [])
            return data
    except (OSError, json.JSONDecodeError):
        pass
    return {"status": "idle", "logs": []}


def get_upgrade_status(*, job_runner_client: Any | None = None) -> dict[str, Any]:
    """Read current/latest system upgrade status via job_runner, falling back to shared status file."""
    if job_runner_client is not None:
        try:
            return job_runner_client.get_system_upgrade_status().to_dict()
        except JobRunnerClientError:
            pass
    return _read_local_upgrade_status_file()


def get_update_status(
    db: Session,
    *,
    force_refresh: bool = False,
    image_prefix_override: str | None = None,
    job_runner_client: Any | None = None,
) -> dict[str, Any]:
    """Check latest release from OCI registry and compute upgrade eligibility for admin UI."""
    current_version = iesplan.__version__
    deployment_mode = "image" if settings.image_prefix.strip() else "source"
    selected_prefix = (
        image_prefix_override.strip().rstrip("/")
        if image_prefix_override and image_prefix_override.strip()
        else _default_image_prefix()
    )
    if ".." in selected_prefix or not _REGISTRY_RE.fullmatch(selected_prefix):
        raise SystemUpgradeError("无效的镜像仓库前缀格式")

    selected_infra = _resolve_infra_prefix(selected_prefix)
    meta = fetch_latest_backend_meta(selected_prefix, force_refresh=force_refresh)

    update_available = bool(meta.reachable and _is_newer_version(meta.version, current_version))
    local_schema = int(settings.compose_schema_version)
    target_schema = meta.compose_schema if meta.compose_schema is not None else local_schema
    compose_schema_compatible = target_schema <= local_schema
    min_upgrade_satisfied = _is_version_at_least(current_version, meta.min_upgrade_from)
    active_tasks = _active_tasks_count(db)
    upgrade_job = get_upgrade_status(job_runner_client=job_runner_client)
    upgrade_in_progress = upgrade_job.get("status") in (
        "pulling",
        "backing_up",
        "switching",
        "verifying",
    )

    can_auto_upgrade = (
        deployment_mode == "image"
        and bool(settings.auto_upgrade_enabled)
        and job_runner_client is not None
        and compose_schema_compatible
        and min_upgrade_satisfied
        and active_tasks == 0
        and not upgrade_in_progress
    )

    return {
        "current_version": current_version,
        "latest_version": meta.version,
        "latest_tag": meta.release_tag,
        "update_available": update_available,
        "release_created_at": meta.created_at,
        "changelog_url": _changelog_url(meta.release_tag, settings.mirror),
        "mirror": settings.mirror,
        "image_prefix": selected_prefix,
        "infra_prefix": selected_infra,
        "available_registries": [dict(item) for item in REGISTRY_PRESETS],
        "deployment_mode": deployment_mode,
        "auto_upgrade_enabled": bool(settings.auto_upgrade_enabled),
        "can_auto_upgrade": can_auto_upgrade,
        "compose_schema_compatible": compose_schema_compatible,
        "local_compose_schema": local_schema,
        "target_compose_schema": target_schema,
        "min_upgrade_from": meta.min_upgrade_from,
        "min_upgrade_satisfied": min_upgrade_satisfied,
        "active_tasks_count": active_tasks,
        "registry_reachable": meta.reachable,
        "registry_error": meta.error,
        "checked_at": meta.checked_at,
        "upgrade_job": upgrade_job,
    }


def trigger_system_upgrade(
    db: Session,
    *,
    admin: Any,
    target_tag: str,
    image_prefix: str | None = None,
    infra_prefix: str | None = None,
    job_runner_client: Any | None = None,
    request_id: str | None = None,
    ip: str | None = None,
) -> dict[str, Any]:
    """Validate pre-conditions, invoke job_runner to launch ``pies-updater``, and write audit log."""
    deployment_mode = "image" if settings.image_prefix.strip() else "source"
    if deployment_mode != "image" or not settings.auto_upgrade_enabled:
        raise SystemUpgradeError(
            "当前为源码部署或未启用应用内自动升级（PIES_AUTO_UPGRADE_ENABLED=true），"
            "请在终端使用 pies-ops 升级。"
        )
    if job_runner_client is None:
        raise SystemUpgradeUnavailableError("容器代理服务 job_runner 未配置或不可用")

    cleaned_tag = target_tag.strip()
    if cleaned_tag != "latest" and not _TAG_RE.fullmatch(cleaned_tag):
        raise SystemUpgradeError("目标版本标签格式无效（应为 vX.Y.Z 或 latest）")

    selected_prefix = (
        image_prefix.strip().rstrip("/")
        if image_prefix and image_prefix.strip()
        else _default_image_prefix()
    )
    if ".." in selected_prefix or not _REGISTRY_RE.fullmatch(selected_prefix):
        raise SystemUpgradeError("无效的镜像仓库前缀格式")
    selected_infra = _resolve_infra_prefix(selected_prefix, explicit_infra=infra_prefix)
    if selected_infra and (".." in selected_infra or not _REGISTRY_RE.fullmatch(selected_infra)):
        raise SystemUpgradeError("无效的基础镜像前缀格式")

    active_tasks = _active_tasks_count(db)
    if active_tasks > 0:
        raise SystemUpgradeConflictError(
            f"当前仍有 {active_tasks} 个排队或运行中的计算任务，请等待任务完成后再执行系统升级。"
        )

    current_version = iesplan.__version__
    meta = fetch_latest_backend_meta(selected_prefix, force_refresh=False)
    if meta.reachable and (cleaned_tag == "latest" or cleaned_tag == meta.release_tag):
        if meta.compose_schema is not None and meta.compose_schema > int(
            settings.compose_schema_version
        ):
            raise SystemUpgradeError(
                f"目标版本要求 Compose 编排版本 {meta.compose_schema}"
                f"（当前本地为 {settings.compose_schema_version}），"
                "请在终端更新 docker-compose.yml 后升级。"
            )
        if not _is_version_at_least(current_version, meta.min_upgrade_from):
            raise SystemUpgradeError(
                f"当前版本 ({current_version}) 低于目标版本最低前置版本 ({meta.min_upgrade_from})，"
                f"请先升级至 {meta.min_upgrade_from} 后再继续。"
            )

    try:
        result = job_runner_client.start_system_upgrade(
            target_tag=cleaned_tag,
            image_prefix=selected_prefix,
            infra_prefix=selected_infra,
            from_version=current_version,
            compose_schema_version=int(settings.compose_schema_version),
        )
    except JobRunnerConflictError as exc:
        raise SystemUpgradeConflictError(str(exc)) from exc
    except JobRunnerBadRequestError as exc:
        raise SystemUpgradeError(str(exc)) from exc
    except (JobRunnerUnavailableError, JobRunnerClientError) as exc:
        raise SystemUpgradeUnavailableError(str(exc)) from exc

    audit_domain.audit(
        db,
        actor_id=getattr(admin, "id", None),
        action=AUDIT_SYSTEM_UPGRADE_TRIGGERED,
        object_type="system",
        object_id=0,
        actor_type="admin",
        result={
            "job_id": result.job_id,
            "from_version": current_version,
            "target_tag": cleaned_tag,
            "image_prefix": selected_prefix,
            "infra_prefix": selected_infra,
        },
        ip=ip,
        request_id=request_id,
    )
    db.commit()
    return result.to_dict()
