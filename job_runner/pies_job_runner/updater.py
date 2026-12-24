"""Ephemeral out-of-band system updater executed inside the detached ``pies-updater`` container.

Lifecycle phases persisted atomically to ``/data/system/upgrade-status.json``:
    pulling -> backing_up -> switching -> verifying -> succeeded | rolled_back | failed

Design notes:
- Runs in a detached container outside the Compose project so recreating ``job_runner``,
  ``backend``, and ``web`` never terminates the updater mid-flight.
- Pre-pulls and validates ``fun.maopao.pies.compose-schema`` and
  ``fun.maopao.pies.min-upgrade-from`` BEFORE stopping any service (zero downtime on failure).
- Creates a standard ``ies.ops-backup@1.0.0`` backup archive + ``backups/state/last-upgrade.json``
  compatible with ``scripts/pies-ops.{sh,ps1} rollback``.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

_SEMVER_RE = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)(?:-[A-Za-z0-9.-]+)?$")
_RELEASE_TAG_RE = re.compile(r"^v\d+\.\d+\.\d+(?:-[A-Za-z0-9.-]+)?$")
_APP_SERVICES = ("pies-backend", "pies-web", "pies-job-runner", "pies-plugin-base")
_MAX_LOG_LINES = 80

_TCR_PREFIX = "ccr.ccs.tencentyun.com/pies"
_ACR_PREFIX = "crpi-ty6fp8mdtqs2ifv2.cn-hangzhou.personal.cr.aliyuncs.com/pies"
_GHCR_PREFIX = "ghcr.io/thermaleng"
_DOCKERHUB_PREFIX = "docker.io/wcysylmc666"


def _pull_candidates(image_prefix: str, infra_prefix: str) -> list[tuple[str, str]]:
    """Build ordered (image_prefix, infra_prefix) fallback list starting with the requested one."""
    norm_img = image_prefix.strip().rstrip("/")
    norm_infra = infra_prefix.strip()
    if norm_infra and not norm_infra.endswith("/"):
        norm_infra = f"{norm_infra}/"
    candidates: list[tuple[str, str]] = [(norm_img, norm_infra)]
    if norm_img == _TCR_PREFIX:
        candidates.extend([(_ACR_PREFIX, f"{_ACR_PREFIX}/"), (_GHCR_PREFIX, "")])
    elif norm_img == _ACR_PREFIX:
        candidates.append((_GHCR_PREFIX, ""))
    elif norm_img == _GHCR_PREFIX:
        candidates.append((_DOCKERHUB_PREFIX, ""))
    return candidates


def _utc_now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_semver_tuple(raw: str | None) -> tuple[int, int, int] | None:
    if not raw:
        return None
    m = _SEMVER_RE.match(raw.strip())
    if not m:
        return None
    return (int(m.group(1)), int(m.group(2)), int(m.group(3)))


def semver_lt(a: str | None, b: str | None) -> bool:
    ta = parse_semver_tuple(a)
    tb = parse_semver_tuple(b)
    if ta is None or tb is None:
        return False
    return ta < tb


def read_env_map(env_path: Path) -> dict[str, str]:
    result: dict[str, str] = {}
    if not env_path.is_file():
        return result
    for line in env_path.read_text(encoding="utf-8", errors="replace").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        k, v = stripped.split("=", 1)
        result[k.strip()] = v.strip()
    return result


def upsert_env_vars(env_path: Path, updates: dict[str, str]) -> None:
    lines: list[str] = []
    seen: set[str] = set()
    if env_path.is_file():
        for raw_line in env_path.read_text(encoding="utf-8", errors="replace").splitlines():
            matched_key: str | None = None
            for key in updates:
                if raw_line.startswith(f"{key}=") and key not in seen:
                    matched_key = key
                    break
            if matched_key is not None:
                lines.append(f"{matched_key}={updates[matched_key]}")
                seen.add(matched_key)
            else:
                lines.append(raw_line)
    for key, val in updates.items():
        if key not in seen:
            lines.append(f"{key}={val}")
    tmp = env_path.with_suffix(env_path.suffix + f".tmp.{os.getpid()}")
    tmp.write_text("\n".join(lines) + "\n", encoding="utf-8")
    os.chmod(tmp, 0o600)
    os.replace(tmp, env_path)


class StatusTracker:
    """Atomically persists upgrade phase, logs, and outcome to ``upgrade-status.json``."""

    def __init__(self, status_file: Path, initial: dict[str, Any]) -> None:
        self.status_file = status_file
        self.state = dict(initial)
        self.state.setdefault("logs", [])
        self._flush()

    def log(self, message: str) -> None:
        line = f"[{_utc_now()}] {message}"
        logs: list[str] = list(self.state.get("logs") or [])
        logs.append(line)
        self.state["logs"] = logs[-_MAX_LOG_LINES:]
        self.state["updated_at"] = _utc_now()
        self._flush()

    def update(self, **fields: Any) -> None:
        self.state.update(fields)
        self.state["updated_at"] = _utc_now()
        self._flush()

    def _flush(self) -> None:
        self.status_file.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.status_file.with_suffix(f".tmp.{os.getpid()}")
        tmp.write_text(json.dumps(self.state, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, self.status_file)


def _run_cmd(
    args: list[str],
    *,
    cwd: Path | None = None,
    env: dict[str, str] | None = None,
    timeout: int = 600,
    check: bool = True,
) -> subprocess.CompletedProcess[str]:
    proc = subprocess.run(
        args,
        cwd=str(cwd) if cwd is not None else None,
        env=env,
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    if check and proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()
        raise RuntimeError(f"command failed ({' '.join(args[:4])}): {detail[-400:]}")
    return proc


def _compose_base(deploy_dir: Path) -> list[str]:
    cmd = ["docker", "compose", "-f", str(deploy_dir / "docker-compose.yml")]
    env_file = deploy_dir / ".env"
    if env_file.is_file():
        cmd.extend(["--env-file", str(env_file)])
    return cmd


def _inspect_image_labels(image_ref: str) -> dict[str, str]:
    proc = _run_cmd(
        ["docker", "inspect", image_ref, "--format", "{{json .Config.Labels}}"],
        check=False,
        timeout=20,
    )
    if proc.returncode != 0 or not proc.stdout.strip():
        return {}
    try:
        parsed = json.loads(proc.stdout.strip())
        if isinstance(parsed, dict):
            return {str(k): str(v) for k, v in parsed.items() if v is not None}
    except json.JSONDecodeError:
        pass
    return {}


def _strip_outer_quotes(raw: str) -> str:
    val = raw.strip()
    if len(val) >= 2 and val[0] == val[-1] and val[0] in ('"', "'"):
        return val[1:-1]
    return val


def _extract_image_tag(image_ref: str) -> str:
    """Return tag segment from an image ref (excluding registry port and digest), or ''."""
    ref = image_ref.strip().split("@", 1)[0]
    last_colon = ref.rfind(":")
    last_slash = ref.rfind("/")
    if last_colon > last_slash:
        return ref[last_colon + 1 :].strip()
    return ""


def _resolve_compose_meta(
    deploy_dir: Path,
    env: dict[str, str],
    env_map: dict[str, str],
) -> tuple[str, str, str]:
    """Resolve (db_name, db_user, prev_pies_version) via Compose's native .env parser."""
    db_name = ""
    db_user = ""
    prev_pies_version = ""
    proc = _run_cmd(
        [*_compose_base(deploy_dir), "config", "--format", "json"],
        cwd=deploy_dir,
        env=env,
        check=False,
        timeout=30,
    )
    if proc.returncode == 0 and proc.stdout.strip():
        try:
            cfg = json.loads(proc.stdout)
            services = (cfg or {}).get("services") or {}
            pg_env = ((services.get("postgres") or {}).get("environment")) or {}
            if isinstance(pg_env, dict):
                db_name = str(pg_env.get("POSTGRES_DB") or "").strip()
                db_user = str(pg_env.get("POSTGRES_USER") or "").strip()
            backend_img = str((services.get("backend") or {}).get("image") or "").strip()
            if backend_img:
                prev_pies_version = _extract_image_tag(backend_img)
        except json.JSONDecodeError:
            pass
    if not db_name:
        db_name = _strip_outer_quotes(env_map.get("PIES_DB_NAME") or "") or "pies"
    if not db_user:
        db_user = _strip_outer_quotes(env_map.get("PIES_DB_USER") or "") or "pies"
    if not prev_pies_version:
        prev_pies_version = _strip_outer_quotes(env_map.get("PIES_VERSION") or "") or "latest"
    return (db_name, db_user, prev_pies_version)


def _service_image_info(deploy_dir: Path, env: dict[str, str], service: str) -> tuple[str, str]:
    cid_proc = _run_cmd(
        [*_compose_base(deploy_dir), "ps", "-q", service],
        cwd=deploy_dir,
        env=env,
        check=False,
        timeout=20,
    )
    cid = (cid_proc.stdout or "").strip().splitlines()[0].strip() if cid_proc.stdout.strip() else ""
    if not cid:
        return ("", "")
    info_proc = _run_cmd(
        ["docker", "inspect", "--format", "{{.Config.Image}}|{{.Image}}", cid],
        check=False,
        timeout=20,
    )
    raw = (info_proc.stdout or "").strip()
    if "|" not in raw:
        return ("", "")
    name, img_id = raw.split("|", 1)
    return (name.strip(), img_id.strip())


def _wait_backend_ready(deploy_dir: Path, env: dict[str, str], timeout_seconds: int = 240) -> bool:
    deadline = time.monotonic() + timeout_seconds
    ready_probe = (
        "import urllib.request; "
        "urllib.request.urlopen('http://127.0.0.1:8000/api/readyz', timeout=3)"
    )
    while time.monotonic() < deadline:
        proc = _run_cmd(
            [
                *_compose_base(deploy_dir),
                "exec",
                "-T",
                "backend",
                "python3",
                "-c",
                ready_probe,
            ],
            cwd=deploy_dir,
            env=env,
            check=False,
            timeout=15,
        )
        if proc.returncode == 0:
            return True
        time.sleep(3)
    return False


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _create_pre_upgrade_backup(
    *,
    deploy_dir: Path,
    data_dir: Path,
    env: dict[str, str],
    db_user: str,
    db_name: str,
    from_version: str,
    ts: str,
) -> Path:
    backups_dir = deploy_dir / "backups"
    backups_dir.mkdir(parents=True, exist_ok=True)
    archive_path = backups_dir / f"pre-upgrade-{ts}-{from_version}.tar.gz"
    sha_path = Path(f"{archive_path}.sha256")

    with tempfile.TemporaryDirectory(prefix="pies-upd-bak-") as tmp_str:
        pkg_dir = Path(tmp_str) / "pies-backup"
        cfg_dir = pkg_dir / "config"
        cfg_dir.mkdir(parents=True, exist_ok=True)

        # 1. PostgreSQL pg_dump -Fc
        db_dump = pkg_dir / "db.dump"
        with db_dump.open("wb") as dump_fh:
            proc = subprocess.run(
                [
                    *_compose_base(deploy_dir),
                    "exec",
                    "-T",
                    "postgres",
                    "pg_dump",
                    "-U",
                    db_user,
                    "-d",
                    db_name,
                    "-Fc",
                    "--no-owner",
                    "--no-privileges",
                ],
                cwd=str(deploy_dir),
                env=env,
                stdout=dump_fh,
                stderr=subprocess.PIPE,
                timeout=300,
            )
            if proc.returncode != 0:
                raise RuntimeError(
                    f"pg_dump failed: {proc.stderr.decode('utf-8', 'replace')[-300:]}"
                )

        # 2. /data/objects archive (preserve objects/ root directory per ies.ops-backup@1.0.0)
        objects_tar = pkg_dir / "objects.tar.gz"
        objects_dir = data_dir / "objects"
        objects_dir.mkdir(parents=True, exist_ok=True)
        with tarfile.open(objects_tar, "w:gz") as tf:
            tf.add(objects_dir, arcname="objects")

        # 3. Copy .env
        env_file = deploy_dir / ".env"
        has_env = env_file.is_file()
        files_list = ["db.dump", "objects.tar.gz"]
        if has_env:
            shutil.copy2(env_file, cfg_dir / ".env")
            files_list.append("config/.env")

        # 4. Write ies.ops-backup@1.0.0 manifest (files is a list of relative paths)
        manifest = {
            "schema": "ies.ops-backup",
            "schema_version": "1.0.0",
            "created_at": _utc_now(),
            "pies_version": from_version,
            "db_name": db_name,
            "db_user": db_user,
            "files": files_list,
        }
        (pkg_dir / "manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
        )

        # 5. Pack final .tar.gz + .sha256
        tmp_archive = backups_dir / f".{archive_path.name}.tmp"
        with tarfile.open(tmp_archive, "w:gz") as tf:
            tf.add(pkg_dir, arcname="pies-backup")
        os.replace(tmp_archive, archive_path)
        sha_path.write_text(f"{_sha256_file(archive_path)}  {archive_path.name}\n", encoding="utf-8")

    return archive_path


def _restore_from_backup(
    *,
    deploy_dir: Path,
    data_dir: Path,
    env: dict[str, str],
    db_user: str,
    db_name: str,
    archive_path: Path,
) -> None:
    with tempfile.TemporaryDirectory(prefix="pies-upd-rst-") as tmp_str:
        extract_root = Path(tmp_str)
        with tarfile.open(archive_path, "r:gz") as tf:
            tf.extractall(extract_root, filter="data")
        pkg_dir = extract_root / "pies-backup"
        db_dump = pkg_dir / "db.dump"
        objects_tar = pkg_dir / "objects.tar.gz"

        # 1. Convert pg_dump -Fc -> SQL and restore in single transaction
        restore_sql_proc = subprocess.run(
            [
                *_compose_base(deploy_dir),
                "exec",
                "-T",
                "postgres",
                "pg_restore",
                "--no-owner",
                "--no-privileges",
                "-f",
                "-",
            ],
            cwd=str(deploy_dir),
            env=env,
            input=db_dump.read_bytes(),
            capture_output=True,
            timeout=300,
        )
        if restore_sql_proc.returncode != 0:
            raise RuntimeError(
                f"pg_restore failed: {restore_sql_proc.stderr.decode('utf-8', 'replace')[-300:]}"
            )
        sql_payload = (
            b"DROP SCHEMA IF EXISTS public CASCADE;\n"
            b"CREATE SCHEMA public;\n" + restore_sql_proc.stdout
        )
        psql_proc = subprocess.run(
            [
                *_compose_base(deploy_dir),
                "exec",
                "-T",
                "postgres",
                "psql",
                "-U",
                db_user,
                "-d",
                db_name,
                "--single-transaction",
                "-v",
                "ON_ERROR_STOP=1",
            ],
            cwd=str(deploy_dir),
            env=env,
            input=sql_payload,
            capture_output=True,
            timeout=300,
        )
        if psql_proc.returncode != 0:
            raise RuntimeError(
                f"psql restore failed: {psql_proc.stderr.decode('utf-8', 'replace')[-300:]}"
            )

        # 2. Atomically replace /data/objects
        objects_dir = data_dir / "objects"
        staging = data_dir / f".objects-rollback-{os.getpid()}"
        backup_old = data_dir / f".objects-prev-{os.getpid()}"
        if staging.exists():
            shutil.rmtree(staging)
        staging.mkdir(parents=True, exist_ok=True)
        with tarfile.open(objects_tar, "r:gz") as tf:
            tf.extractall(staging, filter="data")
        extracted_objects = staging / "objects"
        if not extracted_objects.is_dir():
            raise RuntimeError("objects.tar.gz missing objects/ root directory")
        if backup_old.exists():
            shutil.rmtree(backup_old)
        if objects_dir.exists():
            os.replace(objects_dir, backup_old)
        os.replace(extracted_objects, objects_dir)
        shutil.rmtree(staging, ignore_errors=True)
        if backup_old.exists():
            shutil.rmtree(backup_old, ignore_errors=True)


def run_upgrade(
    *,
    deploy_dir: Path,
    data_dir: Path,
    status_file: Path,
    job_id: str,
    target_tag: str,
    image_prefix: str,
    infra_prefix: str,
    from_version: str,
    compose_schema_version: int,
) -> int:
    started_at = _utc_now()
    tracker = StatusTracker(
        status_file,
        {
            "job_id": job_id,
            "status": "pulling",
            "target_tag": target_tag,
            "pinned_tag": None,
            "image_prefix": image_prefix,
            "infra_prefix": infra_prefix,
            "from_version": from_version,
            "started_at": started_at,
            "updated_at": started_at,
            "finished_at": None,
            "backup_path": None,
            "error": None,
            "logs": [],
        },
    )

    env_path = deploy_dir / ".env"
    original_env_bytes = env_path.read_bytes() if env_path.is_file() else None
    env_map = read_env_map(env_path)

    base_env = dict(os.environ)
    base_env["PWD"] = str(deploy_dir)
    # Never overlay raw .env text into Compose's process env; let Compose parse quotes/interpolation.
    cur_env = dict(base_env)
    for override_key in ("PIES_VERSION", "PIES_IMAGE_PREFIX", "PIES_INFRA_PREFIX"):
        cur_env.pop(override_key, None)
    db_name, db_user, prev_pies_version = _resolve_compose_meta(deploy_dir, cur_env, env_map)

    # Phase 1: Pre-pull online (with backup registry fallback) & verify compatibility labels
    try:
        candidates = _pull_candidates(image_prefix, infra_prefix)
        last_pull_err: Exception | None = None
        selected_pair: tuple[str, str] | None = None
        for idx, (cand_img, cand_infra) in enumerate(candidates):
            pull_env = dict(base_env)
            pull_env["PIES_IMAGE_PREFIX"] = cand_img
            pull_env["PIES_INFRA_PREFIX"] = cand_infra
            pull_env["PIES_VERSION"] = target_tag
            if idx == 0:
                tracker.log(f"开始预拉取目标版本镜像：{cand_img}/pies-*:{target_tag}")
            else:
                tracker.log(f"主镜像源拉取失败，自动切换备源重试：{cand_img}/pies-*:{target_tag}")
            try:
                _run_cmd(
                    [*_compose_base(deploy_dir), "pull"],
                    cwd=deploy_dir,
                    env=pull_env,
                    timeout=900,
                )
                selected_pair = (cand_img, cand_infra)
                break
            except Exception as pull_exc:
                last_pull_err = pull_exc
        if selected_pair is None:
            raise last_pull_err or RuntimeError("所有内置镜像源均拉取失败")
        image_prefix, infra_prefix = selected_pair
        tracker.update(image_prefix=image_prefix, infra_prefix=infra_prefix)

        backend_img = f"{image_prefix}/pies-backend:{target_tag}"
        labels = _inspect_image_labels(backend_img)

        target_schema_raw = (labels.get("fun.maopao.pies.compose-schema") or "").strip()
        if target_schema_raw.isdigit() and int(target_schema_raw) > compose_schema_version:
            raise RuntimeError(
                f"目标版本需要 Compose 编排版本 {target_schema_raw}（当前本地为 {compose_schema_version}），"
                "请先在终端按部署文档更新 docker-compose.yml 后再升级。"
            )

        min_upgrade_from = (labels.get("fun.maopao.pies.min-upgrade-from") or "").strip()
        if min_upgrade_from:
            cur_ver = from_version
            if parse_semver_tuple(cur_ver) is None and parse_semver_tuple(prev_pies_version):
                cur_ver = prev_pies_version
            if parse_semver_tuple(cur_ver) is None:
                raise RuntimeError(
                    f"无法识别当前运行版本，无法校验目标版本最低前置版本 ({min_upgrade_from})。"
                )
            if semver_lt(cur_ver, min_upgrade_from):
                raise RuntimeError(
                    f"当前版本 ({cur_ver}) 低于目标版本要求的最低前置版本 ({min_upgrade_from})，"
                    f"请先升级至 {min_upgrade_from} 后再继续。"
                )

        pinned_tag = target_tag
        if target_tag == "latest":
            release_tag = (labels.get("fun.maopao.pies.release-tag") or "").strip()
            if _RELEASE_TAG_RE.match(release_tag):
                for svc_img in _APP_SERVICES:
                    _run_cmd(
                        [
                            "docker",
                            "tag",
                            f"{image_prefix}/{svc_img}:latest",
                            f"{image_prefix}/{svc_img}:{release_tag}",
                        ],
                        check=False,
                        timeout=30,
                    )
                pinned_tag = release_tag
        tracker.update(pinned_tag=pinned_tag)
        tracker.log(f"目标镜像预拉取与兼容性校验通过（锁定版本：{pinned_tag}）")
    except Exception as exc:
        tracker.log(f"预拉取或兼容性校验失败（业务未受影响）：{exc}")
        tracker.update(status="failed", error=str(exc), finished_at=_utc_now())
        return 1

    # Phase 2: Tag rollback images + pause writes + consistent pre-upgrade backup
    ts = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    ts_tag = datetime.now(UTC).strftime("%Y%m%d%H%M%S")

    rollback_app_tags: list[tuple[str, str]] = []
    rollback_plugin_tags: list[tuple[str, str]] = []
    backup_path: Path | None = None

    try:
        tracker.update(status="backing_up")
        tracker.log("正在为当前应用与插件镜像打回滚标签...")
        rb_images_meta: dict[str, dict[str, str]] = {}
        for svc, rb_prefix in (
            ("backend", "pies-rollback-backend"),
            ("web", "pies-rollback-web"),
            ("job_runner", "pies-rollback-job-runner"),
        ):
            orig_name, img_id = _service_image_info(deploy_dir, cur_env, svc)
            rb_tag = f"{rb_prefix}:{ts_tag}" if img_id else ""
            if img_id:
                _run_cmd(["docker", "tag", img_id, rb_tag], timeout=30)
                if orig_name:
                    rollback_app_tags.append((rb_tag, orig_name))
            rb_images_meta[svc] = {"original": orig_name, "tag": rb_tag}

        p_proc = _run_cmd(
            [
                *_compose_base(deploy_dir),
                "exec",
                "-T",
                "postgres",
                "psql",
                "-U",
                db_user,
                "-d",
                db_name,
                "-Atc",
                "SELECT DISTINCT image_ref FROM local_artifacts WHERE install_status = 'ready' "
                "AND image_ref IS NOT NULL AND image_ref <> '' ORDER BY image_ref;",
            ],
            cwd=deploy_dir,
            env=cur_env,
            check=False,
            timeout=30,
        )
        rb_plugins_meta: list[dict[str, str]] = []
        if p_proc.returncode == 0:
            for idx, line in enumerate(
                [ln.strip() for ln in p_proc.stdout.splitlines() if ln.strip()], start=1
            ):
                chk = _run_cmd(["docker", "image", "inspect", line], check=False, timeout=15)
                if chk.returncode == 0:
                    ptag = f"pies-rollback-plugin-{idx}:{ts_tag}"
                    _run_cmd(["docker", "tag", line, ptag], timeout=30)
                    rollback_plugin_tags.append((ptag, line))
                    rb_plugins_meta.append({"original": line, "tag": ptag})

        tracker.log("短停 web + backend 冻结写入面，创建升级前一致性备份快照...")
        _run_cmd([*_compose_base(deploy_dir), "stop", "web", "backend"], cwd=deploy_dir, env=cur_env)
        backup_path = _create_pre_upgrade_backup(
            deploy_dir=deploy_dir,
            data_dir=data_dir,
            env=cur_env,
            db_user=db_user,
            db_name=db_name,
            from_version=from_version,
            ts=ts,
        )
        state_dir = deploy_dir / "backups" / "state"
        state_dir.mkdir(parents=True, exist_ok=True)
        state_file = state_dir / "last-upgrade.json"
        state_file.write_text(
            json.dumps(
                {
                    "schema": "ies.ops-upgrade-state",
                    "schema_version": "1.0.0",
                    "mode": "image",
                    "recorded_at": _utc_now(),
                    "prev_version": from_version,
                    "prev_pies_version": prev_pies_version,
                    "prev_git_ref": "",
                    "prev_git_commit": "",
                    "pre_upgrade_backup": str(backup_path),
                    "target_tag": pinned_tag,
                    "target_branch": "",
                    "rollback_images": rb_images_meta,
                    "rollback_plugin_images": rb_plugins_meta,
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        os.chmod(state_file, 0o600)
        tracker.update(backup_path=str(backup_path))
        tracker.log(f"一致性快照已生成：{backup_path.name}")
    except Exception as exc:
        tracker.log(f"备份阶段失败，正在恢复原有服务：{exc}")
        _run_cmd(
            [*_compose_base(deploy_dir), "up", "-d", "backend", "web"],
            cwd=deploy_dir,
            env=cur_env,
            check=False,
        )
        tracker.update(status="failed", error=f"升级前备份失败：{exc}", finished_at=_utc_now())
        return 1

    # Phase 3 & 4: Update .env, recreate stack, verify /api/readyz; rollback on any failure
    try:
        tracker.update(status="switching")
        tracker.log(f"正在更新 .env（PIES_VERSION={pinned_tag}）并切换容器栈...")
        upsert_env_vars(
            env_path,
            {
                "PIES_VERSION": pinned_tag,
                "PIES_IMAGE_PREFIX": image_prefix,
                "PIES_INFRA_PREFIX": infra_prefix,
            },
        )
        switch_env = dict(base_env)
        switch_env["PIES_VERSION"] = pinned_tag
        switch_env["PIES_IMAGE_PREFIX"] = image_prefix
        switch_env["PIES_INFRA_PREFIX"] = infra_prefix

        _run_cmd(
            [*_compose_base(deploy_dir), "up", "-d", "--remove-orphans"],
            cwd=deploy_dir,
            env=switch_env,
            timeout=300,
        )

        tracker.update(status="verifying")
        tracker.log("容器栈已启动，正在等待新版本 /api/readyz 就绪（含数据库迁移与官方套件收敛）...")
        if not _wait_backend_ready(deploy_dir, switch_env, timeout_seconds=240):
            raise RuntimeError("等待 240 秒后新版本 /api/readyz 仍未就绪")

        tracker.log(f"升级验证通过！当前版本已切换至 {pinned_tag}")
        tracker.update(status="succeeded", finished_at=_utc_now())
        return 0
    except Exception as upgrade_exc:
        tracker.log(f"新版本切换或就绪校验失败：{upgrade_exc}；开始自动回滚至升级前版本...")
        rollback_error: str | None = None
        try:
            if original_env_bytes is not None:
                tmp_env = env_path.with_suffix(".env.rb.tmp")
                tmp_env.write_bytes(original_env_bytes)
                os.chmod(tmp_env, 0o600)
                os.replace(tmp_env, env_path)
            for rb_tag, orig_name in (*rollback_app_tags, *rollback_plugin_tags):
                _run_cmd(["docker", "tag", rb_tag, orig_name], check=False, timeout=30)
            _run_cmd(
                [*_compose_base(deploy_dir), "stop", "web", "backend"],
                cwd=deploy_dir,
                env=cur_env,
                check=False,
            )
            if backup_path is not None and backup_path.is_file():
                _restore_from_backup(
                    deploy_dir=deploy_dir,
                    data_dir=data_dir,
                    env=cur_env,
                    db_user=db_user,
                    db_name=db_name,
                    archive_path=backup_path,
                )
            _run_cmd(
                [*_compose_base(deploy_dir), "up", "-d", "--remove-orphans"],
                cwd=deploy_dir,
                env=cur_env,
                timeout=300,
            )
            if not _wait_backend_ready(deploy_dir, cur_env, timeout_seconds=180):
                raise RuntimeError("回滚后等待 180 秒旧版本 /api/readyz 仍未就绪")
            tracker.log("自动回滚完成，已恢复升级前版本与数据快照。")
        except Exception as rb_exc:
            rollback_error = f"自动回滚异常：{rb_exc}"
            tracker.log(rollback_error)

        err_msg = str(upgrade_exc) if rollback_error is None else f"{upgrade_exc}；{rollback_error}"
        final_status = "rolled_back" if rollback_error is None else "failed"
        tracker.update(status=final_status, error=err_msg, finished_at=_utc_now())
        return 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="pIES ephemeral system updater")
    parser.add_argument("--deploy-dir", required=True)
    parser.add_argument("--data-dir", default="/data")
    parser.add_argument("--status-file", required=True)
    parser.add_argument("--job-id", required=True)
    parser.add_argument("--target-tag", required=True)
    parser.add_argument("--image-prefix", required=True)
    parser.add_argument("--infra-prefix", default="")
    parser.add_argument("--from-version", default="unknown")
    parser.add_argument("--compose-schema", type=int, default=1)
    args = parser.parse_args(argv)
    return run_upgrade(
        deploy_dir=Path(args.deploy_dir),
        data_dir=Path(args.data_dir),
        status_file=Path(args.status_file),
        job_id=args.job_id,
        target_tag=args.target_tag,
        image_prefix=args.image_prefix,
        infra_prefix=args.infra_prefix,
        from_version=args.from_version,
        compose_schema_version=args.compose_schema,
    )


if __name__ == "__main__":
    sys.exit(main())
