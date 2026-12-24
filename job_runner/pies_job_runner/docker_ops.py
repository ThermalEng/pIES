"""Docker Engine operations for job_runner's 5 fixed business operations."""

from __future__ import annotations

import hashlib
import io
import json
import multiprocessing
import os
import shutil
import socket
import tarfile
import uuid
from datetime import UTC, datetime
from pathlib import Path
from time import monotonic as _monotonic
from typing import Any

import docker
from docker.errors import APIError, DockerException, ImageNotFound, NotFound
from docker.types import Mount

from pies_job_runner.config import JobRunnerSettings
from pies_job_runner.metrics import collect_stage_resources, read_iterations_summary
from pies_job_runner.models import (
    BuildPluginRequest,
    BuildPluginResponse,
    CleanupStageResponse,
    DeletePluginImageRequest,
    DeletePluginImageResponse,
    StageInspectResponse,
    StageListResponse,
    StartStageRequest,
    StopReason,
    SystemUpgradeRequest,
    SystemUpgradeStatusResponse,
    TerminationReason,
)
from pies_job_runner.paths import UnsafePathError, resolve_relative_subpath

LABEL_MANAGED = "pies.managed"
LABEL_PLUGIN_ID = "pies.plugin_id"
LABEL_PLUGIN_VERSION = "pies.plugin_version"
LABEL_ATTEMPT_ID = "pies.attempt_id"
LABEL_STAGE_ID = "pies.stage_id"
LABEL_STAGE_EXECUTION_ID = "pies.stage_execution_id"
LABEL_WORKSPACE_REL = "pies.workspace_rel"
LABEL_RUNNER_NAMESPACE = "pies.runner_namespace"


class JobRunnerError(Exception):
    """Base domain/proxy error mapped to HTTP status codes in app.py."""

    status_code: int = 500


class BadRequestError(JobRunnerError):
    status_code = 400


class StageNotFoundError(JobRunnerError):
    status_code = 404


class ConflictError(JobRunnerError):
    status_code = 409


class DockerUnavailableError(JobRunnerError):
    status_code = 503


class PluginBuildError(JobRunnerError):
    status_code = 400


def _utc_now_iso() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def _normalize_docker_timestamp(value: str | None) -> str | None:
    if not value or value.startswith("0001-01-01"):
        return None
    if value.endswith("Z"):
        # Trim sub-microsecond nanoseconds to standard ISO 8601 UTC Z if needed
        if "." in value:
            prefix, frac = value[:-1].split(".", 1)
            return f"{prefix}.{frac[:6]}Z"
        return value
    return value


def render_plugin_dockerfile(
    *,
    base_image: str,
    plugin_id: str,
    version: str,
    requirements_rel: str | None,
    pip_index_url: str | None = None,
    runtime_user: str = "10001:10001",
) -> str:
    """Render the controlled official Dockerfile template atop ``pies-plugin-base``."""
    lines = [
        f"FROM {base_image}",
        "USER root",
        "WORKDIR /plugin",
    ]
    if requirements_rel:
        target_req = f"/plugin/{requirements_rel}"
        pip_cmd = ["pip", "install", "--no-cache-dir"]
        if pip_index_url:
            pip_cmd.extend(["--index-url", pip_index_url])
        pip_cmd.extend(["-r", target_req])
        lines.extend(
            [
                f"COPY {json.dumps([requirements_rel, target_req])}",
                f"RUN {json.dumps(pip_cmd)}",
            ]
        )
    lines.extend(
        [
            "COPY . /plugin",
            "RUN chmod -R a+rX /plugin",
            "ENV PYTHONPATH=/plugin",
            (
                f'LABEL {LABEL_MANAGED}="true" '
                f'{LABEL_PLUGIN_ID}="{plugin_id}" '
                f'{LABEL_PLUGIN_VERSION}="{version}"'
            ),
            f"USER {runtime_user}",
        ]
    )
    return "\n".join(lines) + "\n"


def _build_plugin_tar_context(source_dir: Path, dockerfile_content: str) -> io.BytesIO:
    """Pack plugin directory into an in-memory tar stream with our controlled Dockerfile."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        for root_str, dirs, files in os.walk(source_dir, followlinks=False):
            dirs.sort()
            files.sort()
            root_path = Path(root_str)
            rel_root = root_path.relative_to(source_dir)
            for filename in files:
                file_path = root_path / filename
                if file_path.is_symlink():
                    raise BadRequestError(f"plugin build directory must not contain symlinks: {filename}")
                rel_path = (rel_root / filename).as_posix() if rel_root != Path(".") else filename
                # Never allow a plugin package to supply its own Dockerfile.
                if rel_path in ("Dockerfile", ".dockerignore"):
                    continue
                tar.add(file_path, arcname=rel_path, recursive=False)

        df_bytes = dockerfile_content.encode("utf-8")
        info = tarfile.TarInfo(name="Dockerfile")
        info.size = len(df_bytes)
        info.mode = 0o644
        tar.addfile(info, io.BytesIO(df_bytes))

    buf.seek(0)
    return buf


def _build_plugin_worker(
    docker_host: str | None,
    tar_bytes: bytes,
    build_kwargs: dict[str, Any],
    conn: Any,
) -> None:
    """Execute a Docker plugin image build in an isolated child process."""
    logs: list[str] = []
    try:
        client = docker.DockerClient(base_url=docker_host) if docker_host else docker.from_env()
        try:
            stream = client.api.build(fileobj=io.BytesIO(tar_bytes), **build_kwargs)
            try:
                for payload in stream:
                    if "error" in payload:
                        conn.send(("build_error", f"plugin image build failed: {payload['error']}"))
                        return
                    line = payload.get("stream")
                    if isinstance(line, str) and line.strip():
                        logs.append(line.strip())
            finally:
                close = getattr(stream, "close", None)
                if callable(close):
                    close()
            conn.send(("ok", logs[-50:]))
        finally:
            client.close()
    except TimeoutError as exc:
        conn.send(("timeout", str(exc)))
    except Exception as exc:  # noqa: BLE001
        conn.send(("docker_error", str(exc)))
    finally:
        conn.close()


def _run_build_subprocess(
    target: Any,
    args: tuple[Any, ...],
    *,
    timeout_seconds: float,
    display_timeout: int | float,
) -> list[str]:
    """Run ``target(*args, conn)`` in a spawned child process and terminate it on timeout."""
    ctx = multiprocessing.get_context("spawn")
    recv_conn, send_conn = ctx.Pipe(duplex=False)
    proc = ctx.Process(target=target, args=(*args, send_conn), daemon=True)
    proc.start()
    send_conn.close()
    try:
        if not recv_conn.poll(timeout_seconds):
            proc.terminate()
            proc.join(timeout=2.0)
            if proc.is_alive():
                proc.kill()
                proc.join(timeout=1.0)
            raise PluginBuildError(f"plugin image build timed out after {display_timeout}s")
        try:
            kind, payload = recv_conn.recv()
        except EOFError as exc:
            proc.join(timeout=2.0)
            raise DockerUnavailableError("docker build worker exited unexpectedly") from exc
        proc.join(timeout=2.0)
        if kind == "ok":
            return list(payload)
        if kind == "timeout":
            raise PluginBuildError(f"plugin image build timed out after {display_timeout}s")
        if kind == "build_error":
            raise PluginBuildError(str(payload))
        raise DockerUnavailableError(f"docker build failed: {payload}")
    finally:
        recv_conn.close()
        if proc.is_alive():
            proc.kill()
            proc.join(timeout=1.0)


class DockerJobRunnerService:
    """Stateless Docker container proxy implementing the 5 fixed pIES job_runner operations."""

    def __init__(self, settings: JobRunnerSettings, client: docker.DockerClient | None = None) -> None:
        self.settings = settings
        self._client = client

    def _get_client(self) -> docker.DockerClient:
        if self._client is None:
            try:
                if self.settings.docker_host:
                    self._client = docker.DockerClient(base_url=self.settings.docker_host)
                else:
                    self._client = docker.from_env()
            except DockerException as exc:
                raise DockerUnavailableError(f"failed to initialize Docker client: {exc}") from exc
        return self._client

    def check_ready(self) -> dict[str, Any]:
        """Verify Docker daemon ping, stage root, and required local images for ``GET /readyz``."""
        client = self._get_client()
        try:
            client.ping()
        except DockerException as exc:
            raise DockerUnavailableError(f"docker daemon unreachable: {exc}") from exc

        stage_root = self.settings.stage_root
        try:
            stage_root.mkdir(parents=True, exist_ok=True)
            if not stage_root.is_dir() or not os.access(stage_root, os.W_OK | os.X_OK):
                raise OSError(f"stage_root not writable: {stage_root}")
        except OSError as exc:
            raise DockerUnavailableError(f"stage_root unavailable: {exc}") from exc

        image_statuses: dict[str, str] = {}
        missing_images: list[str] = []
        for image_ref in self.settings.parsed_required_images():
            try:
                client.images.get(image_ref)
            except ImageNotFound:
                missing_images.append(image_ref)
            except DockerException as exc:
                raise DockerUnavailableError(
                    f"failed to inspect required image {image_ref}: {exc}"
                ) from exc
            else:
                image_statuses[image_ref] = "ok"

        if missing_images:
            raise DockerUnavailableError(
                f"required images missing locally: {', '.join(missing_images)}"
            )

        return {
            "status": "ready",
            "docker": "ok",
            "stage_root": str(stage_root),
            "required_images": image_statuses,
        }

    def _host_path_for(self, workspace_rel: str, subdir: str) -> str:
        host_root = self.settings.host_stage_root or self.settings.stage_root
        return str(host_root / workspace_rel / subdir)

    def _workspace_dir_for(self, workspace_rel: str | None) -> Path | None:
        if not workspace_rel:
            return None
        try:
            _, path = resolve_relative_subpath(
                self.settings.stage_root, workspace_rel, field_name="workspace_rel"
            )
            return path
        except UnsafePathError:
            return None

    def _runner_namespace(self) -> str:
        prefix = self.settings.container_name_prefix.strip()
        if prefix:
            return prefix
        root = str(self.settings.host_stage_root or self.settings.stage_root)
        return hashlib.sha256(root.encode("utf-8")).hexdigest()[:8]

    def _stage_container_name(self, stage_execution_id: str) -> str:
        prefix = self.settings.container_name_prefix.strip()
        if prefix:
            return f"{prefix}-{stage_execution_id}"
        return f"pies-stage-{self._runner_namespace()}-{stage_execution_id}"

    @staticmethod
    def _container_labels(container: Any) -> dict[str, Any]:
        attrs = getattr(container, "attrs", None) or {}
        labels = (attrs.get("Config") or {}).get("Labels") or getattr(container, "labels", None) or {}
        return dict(labels)

    def _find_container_by_execution_id(self, stage_execution_id: str) -> Any | None:
        client = self._get_client()
        ns = self._runner_namespace()
        try:
            matches = client.containers.list(
                all=True,
                filters={
                    "label": [
                        f"{LABEL_MANAGED}=true",
                        f"{LABEL_STAGE_EXECUTION_ID}={stage_execution_id}",
                        f"{LABEL_RUNNER_NAMESPACE}={ns}",
                    ]
                },
            )
        except DockerException as exc:
            raise DockerUnavailableError(f"docker list failed: {exc}") from exc
        return matches[0] if matches else None

    def _build_inspect_response(
        self,
        container: Any,
        *,
        reused: bool = False,
        iterations_tail: int = 20,
        stop_reason: StopReason | None = None,
    ) -> StageInspectResponse:
        try:
            container.reload()
        except DockerException as exc:
            raise DockerUnavailableError(f"docker inspect failed: {exc}") from exc

        attrs = container.attrs or {}
        config = attrs.get("Config") or {}
        labels = config.get("Labels") or {}
        state = attrs.get("State") or {}

        status = str(state.get("Status") or container.status or "unknown")
        running = bool(state.get("Running", False))
        raw_exit_code = state.get("ExitCode")
        exit_code: int | None = (
            int(raw_exit_code)
            if (not running and status in ("exited", "dead") and isinstance(raw_exit_code, int))
            else None
        )

        workspace_rel = str(labels.get(LABEL_WORKSPACE_REL) or labels.get(LABEL_STAGE_EXECUTION_ID) or "")
        workspace_dir = self._workspace_dir_for(workspace_rel)
        out_dir = workspace_dir / "out" if workspace_dir is not None else None

        resources = collect_stage_resources(attrs)

        termination_reason: TerminationReason | None = None
        if not running and status in ("exited", "dead"):
            if resources.oom_killed is True:
                termination_reason = "oom"
            elif stop_reason is not None:
                termination_reason = stop_reason
            elif exit_code == 0:
                termination_reason = "normal"
            else:
                termination_reason = "failed"

        if out_dir is not None and out_dir.is_dir() and not out_dir.is_symlink():
            iterations = read_iterations_summary(out_dir, tail_limit=iterations_tail)
            resolved_out = out_dir.resolve()
            discovered: list[str] = []
            for root_str, dirnames, filenames in os.walk(out_dir, followlinks=False):
                root_path = Path(root_str)
                dirnames[:] = [d for d in dirnames if not (root_path / d).is_symlink()]
                for fname in filenames:
                    fp = root_path / fname
                    if not fp.is_symlink() and fp.is_file() and fp.resolve().is_relative_to(resolved_out):
                        discovered.append(fp.relative_to(out_dir).as_posix())
            output_files = sorted(discovered)
        else:
            iterations = read_iterations_summary(Path("/nonexistent-out-dir"), tail_limit=0)
            output_files = []

        stderr_tail = ""
        if not running and status in ("exited", "dead") and (exit_code is None or exit_code != 0):
            try:
                raw_logs = container.logs(stdout=False, stderr=True, tail=25)
                if isinstance(raw_logs, bytes):
                    stderr_tail = raw_logs.decode("utf-8", errors="replace").strip()[-1200:]
                elif isinstance(raw_logs, str):
                    stderr_tail = raw_logs.strip()[-1200:]
            except Exception:
                stderr_tail = ""

        return StageInspectResponse(
            stage_execution_id=str(labels.get(LABEL_STAGE_EXECUTION_ID) or ""),
            attempt_id=str(labels.get(LABEL_ATTEMPT_ID) or ""),
            stage_id=str(labels.get(LABEL_STAGE_ID) or ""),
            container_id=str(container.id),
            container_name=str(container.name),
            image=str(config.get("Image") or ""),
            workspace_rel=workspace_rel,
            reused=reused,
            status=status,
            running=running,
            exit_code=exit_code,
            termination_reason=termination_reason,
            started_at=_normalize_docker_timestamp(state.get("StartedAt")),
            finished_at=_normalize_docker_timestamp(state.get("FinishedAt")),
            resources=resources,
            iterations=iterations,
            output_files=output_files,
            stderr_tail=stderr_tail,
        )

    def build_plugin(self, request: BuildPluginRequest) -> BuildPluginResponse:
        """Build ``pies-plugin/<plugin_id>:<version>`` from the official Dockerfile template."""
        try:
            _, source_dir = resolve_relative_subpath(
                self.settings.plugin_source_root,
                request.source_rel,
                field_name="source_rel",
            )
        except UnsafePathError as exc:
            raise BadRequestError(str(exc)) from exc

        if not source_dir.is_dir():
            raise BadRequestError(f"plugin source directory does not exist: {request.source_rel}")

        requirements_rel: str | None = None
        if request.requirements_rel is not None:
            try:
                requirements_rel, _ = resolve_relative_subpath(
                    source_dir,
                    request.requirements_rel,
                    field_name="requirements_rel",
                )
            except UnsafePathError as exc:
                raise BadRequestError(str(exc)) from exc

        effective_timeout = (
            request.timeout_seconds
            if "timeout_seconds" in request.model_fields_set
            else self.settings.default_build_timeout_seconds
        )
        dockerfile_content = render_plugin_dockerfile(
            base_image=self.settings.plugin_base_image,
            plugin_id=request.plugin_id,
            version=request.version,
            requirements_rel=requirements_rel,
            pip_index_url=request.pip_index_url,
            runtime_user=self.settings.container_user,
        )
        tar_ctx = _build_plugin_tar_context(source_dir, dockerfile_content)
        tar_bytes = tar_ctx.getvalue()
        image_tag = f"{self.settings.plugin_image_prefix}/{request.plugin_id}:{request.version}"

        client = self._get_client()
        build_kwargs: dict[str, Any] = {
            "custom_context": True,
            "tag": image_tag,
            "rm": True,
            "forcerm": True,
            "pull": False,
            "decode": True,
            "timeout": effective_timeout,
        }
        if not requirements_rel:
            build_kwargs["network_mode"] = "none"

        if self._client is None or isinstance(self._client, docker.DockerClient):
            logs = _run_build_subprocess(
                _build_plugin_worker,
                (self.settings.docker_host, tar_bytes, build_kwargs),
                timeout_seconds=float(effective_timeout),
                display_timeout=effective_timeout,
            )
        else:
            logs = self._build_plugin_mock(
                client,
                tar_bytes=tar_bytes,
                build_kwargs=build_kwargs,
                effective_timeout=effective_timeout,
            )

        return BuildPluginResponse(
            image=image_tag,
            plugin_id=request.plugin_id,
            version=request.version,
            built_at=_utc_now_iso(),
            logs=logs,
        )

    @staticmethod
    def _build_plugin_mock(
        client: Any,
        *,
        tar_bytes: bytes,
        build_kwargs: dict[str, Any],
        effective_timeout: int | float,
    ) -> list[str]:
        deadline = _monotonic() + float(effective_timeout)
        logs: list[str] = []
        try:
            stream = client.api.build(fileobj=io.BytesIO(tar_bytes), **build_kwargs)
            try:
                for payload in stream:
                    if _monotonic() > deadline:
                        raise PluginBuildError(
                            f"plugin image build timed out after {effective_timeout}s"
                        )
                    if "error" in payload:
                        raise PluginBuildError(f"plugin image build failed: {payload['error']}")
                    line = payload.get("stream")
                    if isinstance(line, str) and line.strip():
                        logs.append(line.strip())
            finally:
                close = getattr(stream, "close", None)
                if callable(close):
                    close()
        except TimeoutError as exc:
            raise PluginBuildError(
                f"plugin image build timed out after {effective_timeout}s"
            ) from exc
        except DockerException as exc:
            raise DockerUnavailableError(f"docker build failed: {exc}") from exc
        return logs[-50:]

    def delete_plugin_image(self, request: DeletePluginImageRequest) -> DeletePluginImageResponse:
        """Delete a managed plugin image strictly matching prefix and managed labels."""
        prefix = self.settings.plugin_image_prefix.strip("/")
        if not prefix or prefix.startswith("pies-plugin-base"):
            raise BadRequestError(f"invalid plugin image prefix: {self.settings.plugin_image_prefix!r}")
        image_tag = f"{prefix}/{request.plugin_id}:{request.version}"

        client = self._get_client()
        try:
            image = client.images.get(image_tag)
        except ImageNotFound:
            return DeletePluginImageResponse(
                image=image_tag,
                plugin_id=request.plugin_id,
                version=request.version,
                deleted=False,
                status="not_found",
            )
        except DockerException as exc:
            raise DockerUnavailableError(f"docker inspect image failed: {exc}") from exc

        attrs = getattr(image, "attrs", None)
        if not isinstance(attrs, dict):
            attrs = image if isinstance(image, dict) else {}
        labels = (attrs.get("Config") or {}).get("Labels") or getattr(image, "labels", None) or {}
        if (
            labels.get(LABEL_MANAGED) != "true"
            or labels.get(LABEL_PLUGIN_ID) != request.plugin_id
            or labels.get(LABEL_PLUGIN_VERSION) != request.version
        ):
            raise BadRequestError(
                f"refusing to delete unmanaged or label-mismatched image: {image_tag}"
            )

        try:
            client.images.remove(image=image_tag, force=bool(request.force))
        except ImageNotFound:
            return DeletePluginImageResponse(
                image=image_tag,
                plugin_id=request.plugin_id,
                version=request.version,
                deleted=False,
                status="not_found",
            )
        except APIError as exc:
            if getattr(exc, "status_code", None) == 409:
                raise ConflictError(f"plugin image is still in use: {image_tag}") from exc
            raise DockerUnavailableError(f"docker remove image failed: {exc}") from exc
        except DockerException as exc:
            raise DockerUnavailableError(f"docker remove image failed: {exc}") from exc

        return DeletePluginImageResponse(
            image=image_tag,
            plugin_id=request.plugin_id,
            version=request.version,
            deleted=True,
            status="deleted",
        )

    def start_stage(self, request: StartStageRequest) -> StageInspectResponse:
        """Start an isolated ephemeral stage container."""
        stage_execution_id = request.stage_execution_id or f"{request.attempt_id}--{request.stage_id}"
        raw_workspace_rel = request.workspace_rel or stage_execution_id
        try:
            workspace_rel, workspace_dir = resolve_relative_subpath(
                self.settings.stage_root,
                raw_workspace_rel,
                field_name="workspace_rel",
            )
        except UnsafePathError as exc:
            raise BadRequestError(str(exc)) from exc

        in_dir = workspace_dir / "in"
        out_dir = workspace_dir / "out"
        if not in_dir.is_dir():
            raise BadRequestError(
                f"stage input directory missing under stage_root: {workspace_rel}/in"
            )
        out_dir.mkdir(parents=True, exist_ok=True)
        self._chown_out_dir(out_dir)

        nano_cpus = int(request.cpu_cores * 1_000_000_000)
        if nano_cpus < 1_000_000:
            raise BadRequestError("cpu_cores must be at least 0.001")
        mem_spec = f"{request.memory_mb}m"

        ns = self._runner_namespace()
        container_name = self._stage_container_name(stage_execution_id)

        run_kwargs: dict[str, Any] = {
            "image": request.image,
            "name": container_name,
            "detach": True,
            "network_mode": "none",
            "user": self.settings.container_user,
            "mounts": [
                Mount(
                    target="/work/in",
                    source=self._host_path_for(workspace_rel, "in"),
                    type="bind",
                    read_only=True,
                ),
                Mount(
                    target="/work/out",
                    source=self._host_path_for(workspace_rel, "out"),
                    type="bind",
                    read_only=False,
                ),
            ],
            "nano_cpus": nano_cpus,
            "mem_limit": mem_spec,
            "memswap_limit": mem_spec,
            "environment": {
                "HOME": "/tmp",
                "PYTHONUNBUFFERED": "1",
                "PIES_WORK_IN": "/work/in",
                "PIES_WORK_OUT": "/work/out",
                **request.environment,
            },
            "labels": {
                LABEL_MANAGED: "true",
                LABEL_ATTEMPT_ID: request.attempt_id,
                LABEL_STAGE_ID: request.stage_id,
                LABEL_STAGE_EXECUTION_ID: stage_execution_id,
                LABEL_WORKSPACE_REL: workspace_rel,
                LABEL_RUNNER_NAMESPACE: ns,
            },
        }
        if request.command is not None:
            run_kwargs["command"] = request.command

        client = self._get_client()
        try:
            container = client.containers.run(**run_kwargs)
        except ImageNotFound as exc:
            raise BadRequestError(f"stage image not found locally: {request.image}") from exc
        except APIError as exc:
            if getattr(exc, "status_code", None) == 409:
                raise ConflictError(
                    f"container conflict for stage_execution_id={stage_execution_id}"
                ) from exc
            raise DockerUnavailableError(f"docker run failed: {exc}") from exc
        except DockerException as exc:
            raise DockerUnavailableError(f"docker run failed: {exc}") from exc

        return self._build_inspect_response(container, reused=False)

    def _chown_out_dir(self, out_dir: Path) -> None:
        if os.geteuid() != 0:
            return
        uid_part, _, gid_part = self.settings.container_user.partition(":")
        try:
            uid = int(uid_part)
            gid = int(gid_part) if gid_part else uid
            os.chown(out_dir, uid, gid)
        except (OSError, ValueError):
            pass

    def inspect_stage(
        self,
        stage_execution_id: str,
        *,
        iterations_tail: int = 20,
    ) -> StageInspectResponse:
        """Inspect a single managed stage container by ``stage_execution_id``."""
        container = self._find_container_by_execution_id(stage_execution_id)
        if container is None:
            raise StageNotFoundError(f"stage container not found: {stage_execution_id}")
        return self._build_inspect_response(
            container,
            reused=False,
            iterations_tail=iterations_tail,
        )

    def list_stages(
        self,
        *,
        attempt_id: str | None = None,
        stage_id: str | None = None,
        iterations_tail: int = 20,
    ) -> StageListResponse:
        """List managed stage containers, optionally filtered by labels."""
        ns = self._runner_namespace()
        label_filters = [
            f"{LABEL_MANAGED}=true",
            f"{LABEL_RUNNER_NAMESPACE}={ns}",
        ]
        if attempt_id is not None:
            label_filters.append(f"{LABEL_ATTEMPT_ID}={attempt_id}")
        if stage_id is not None:
            label_filters.append(f"{LABEL_STAGE_ID}={stage_id}")

        client = self._get_client()
        try:
            containers = client.containers.list(all=True, filters={"label": label_filters})
        except DockerException as exc:
            raise DockerUnavailableError(f"docker list failed: {exc}") from exc

        items = [
            self._build_inspect_response(
                container,
                reused=False,
                iterations_tail=iterations_tail,
            )
            for container in containers
        ]
        items.sort(key=lambda item: (item.started_at or "", item.stage_execution_id))
        return StageListResponse(items=items, total=len(items))

    def stop_stage(
        self,
        stage_execution_id: str,
        *,
        reason: StopReason = "cancelled",
        grace_seconds: int,
    ) -> StageInspectResponse:
        """Terminate a running stage container immediately WITHOUT deleting container or /work/out."""
        container = self._find_container_by_execution_id(stage_execution_id)
        if container is None:
            raise StageNotFoundError(f"stage container not found: {stage_execution_id}")

        try:
            container.reload()
        except DockerException as exc:
            raise DockerUnavailableError(f"docker inspect failed: {exc}") from exc

        attrs = container.attrs or {}
        state = attrs.get("State") or {}
        applied_reason: StopReason | None = None
        if state.get("Status") in ("created", "running", "paused", "restarting"):
            applied_reason = reason
            try:
                if grace_seconds == 0:
                    container.kill()
                else:
                    container.stop(timeout=grace_seconds)
            except DockerException as exc:
                raise DockerUnavailableError(f"docker stop failed: {exc}") from exc

        return self._build_inspect_response(container, reused=False, stop_reason=applied_reason)

    def cleanup_stage(
        self,
        stage_execution_id: str,
        *,
        force: bool = False,
    ) -> CleanupStageResponse:
        """Remove container and temporary workspace only after backend persists outputs."""
        container = self._find_container_by_execution_id(stage_execution_id)
        workspace_rel: str | None = stage_execution_id
        container_removed = False

        if container is not None:
            try:
                container.reload()
            except DockerException as exc:
                raise DockerUnavailableError(f"docker inspect failed: {exc}") from exc
            attrs = container.attrs or {}
            labels = (attrs.get("Config") or {}).get("Labels") or {}
            workspace_rel = str(labels.get(LABEL_WORKSPACE_REL) or stage_execution_id)
            state = attrs.get("State") or {}
            if state.get("Running") and not force:
                raise ConflictError(
                    "stage container is still running; stop_stage and persist outputs before cleanup_stage"
                )
            try:
                container.remove(force=True)
                container_removed = True
            except DockerException as exc:
                raise DockerUnavailableError(f"docker remove failed: {exc}") from exc

        workspace_dir = self._workspace_dir_for(workspace_rel)
        workspace_removed = False
        if workspace_dir is not None and workspace_dir.exists():
            shutil.rmtree(workspace_dir)
            workspace_removed = True

        return CleanupStageResponse(
            stage_execution_id=stage_execution_id,
            container_removed=container_removed,
            workspace_removed=workspace_removed,
        )

    # ------------------------------------------------------------------
    # System self-upgrade via ephemeral detached ``pies-updater`` container
    # ------------------------------------------------------------------

    def _updater_container_name(self) -> str:
        prefix = self.settings.container_name_prefix.strip().rstrip("-")
        return f"{prefix}-updater" if prefix else "pies-updater"

    def _upgrade_status_file(self) -> Path:
        return self.settings.system_status_dir / "upgrade-status.json"

    def _read_upgrade_status_file(self) -> dict[str, Any] | None:
        path = self._upgrade_status_file()
        if not path.is_file():
            return None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
        except (OSError, json.JSONDecodeError):
            return None
        return None

    def _write_upgrade_status_file(self, payload: dict[str, Any]) -> None:
        path = self._upgrade_status_file()
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(f".tmp.{os.getpid()}")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, path)

    def _resolve_updater_image(self, client: docker.DockerClient) -> str:
        if self.settings.updater_image.strip():
            return self.settings.updater_image.strip()
        hostname = socket.gethostname().strip()
        if hostname:
            try:
                self_container = client.containers.get(hostname)
                image = ((self_container.attrs or {}).get("Config") or {}).get("Image")
                if isinstance(image, str) and image.strip():
                    return image.strip()
            except DockerException:
                pass
        raise BadRequestError(
            "unable to determine updater image automatically; set PIES_JOB_RUNNER_UPDATER_IMAGE"
        )

    def _resolve_host_data_dir(self, host_deploy_dir: Path) -> Path:
        if self.settings.host_stage_root is not None:
            return self.settings.host_stage_root.parent
        return host_deploy_dir / "data"

    def start_system_upgrade(
        self,
        payload: SystemUpgradeRequest,
    ) -> SystemUpgradeStatusResponse:
        """Spawn a detached ephemeral ``pies-updater`` container outside Compose lifecycle."""
        host_deploy_dir = self.settings.host_deploy_dir
        if host_deploy_dir is None or not str(host_deploy_dir).strip():
            raise BadRequestError(
                "system auto-upgrade is not configured (PIES_JOB_RUNNER_HOST_DEPLOY_DIR missing)"
            )

        client = self._get_client()
        container_name = self._updater_container_name()
        try:
            existing = client.containers.get(container_name)
            existing.reload()
            if ((existing.attrs or {}).get("State") or {}).get("Running"):
                raise ConflictError("a system upgrade is already in progress")
            existing.remove(force=True)
        except NotFound:
            pass
        except ConflictError:
            raise
        except DockerException as exc:
            raise DockerUnavailableError(f"failed to inspect existing updater: {exc}") from exc

        updater_image = self._resolve_updater_image(client)
        host_data_dir = self._resolve_host_data_dir(host_deploy_dir)
        job_id = f"upg-{uuid.uuid4().hex[:12]}"
        now = _utc_now_iso()
        initial_state: dict[str, Any] = {
            "job_id": job_id,
            "status": "pulling",
            "target_tag": payload.target_tag,
            "pinned_tag": None,
            "image_prefix": payload.image_prefix,
            "infra_prefix": payload.infra_prefix,
            "from_version": payload.from_version,
            "started_at": now,
            "updated_at": now,
            "finished_at": None,
            "backup_path": None,
            "error": None,
            "logs": [f"[{now}] 已启动独立升级容器 ({container_name})，准备拉取 {payload.target_tag}"],
        }
        self._write_upgrade_status_file(initial_state)

        status_file_in_updater = "/data/system/upgrade-status.json"
        cmd = [
            "python3",
            "-m",
            "pies_job_runner.updater",
            "--deploy-dir",
            str(host_deploy_dir),
            "--data-dir",
            "/data",
            "--status-file",
            status_file_in_updater,
            "--job-id",
            job_id,
            "--target-tag",
            payload.target_tag,
            "--image-prefix",
            payload.image_prefix,
            "--infra-prefix",
            payload.infra_prefix,
            "--from-version",
            payload.from_version,
            "--compose-schema",
            str(payload.compose_schema_version),
        ]
        mounts = [
            Mount(target="/var/run/docker.sock", source="/var/run/docker.sock", type="bind"),
            Mount(target=str(host_deploy_dir), source=str(host_deploy_dir), type="bind"),
            Mount(target="/data", source=str(host_data_dir), type="bind"),
        ]
        try:
            container = client.containers.create(
                image=updater_image,
                command=cmd,
                name=container_name,
                working_dir=str(host_deploy_dir),
                mounts=mounts,
                auto_remove=True,
                labels={
                    LABEL_MANAGED: "true",
                    "pies.role": "system-updater",
                    "pies.upgrade_job_id": job_id,
                },
            )
            container.start()
        except DockerException as exc:
            initial_state["status"] = "failed"
            initial_state["error"] = f"启动升级容器失败：{exc}"
            initial_state["finished_at"] = _utc_now_iso()
            initial_state["updated_at"] = initial_state["finished_at"]
            self._write_upgrade_status_file(initial_state)
            raise DockerUnavailableError(f"failed to launch system updater container: {exc}") from exc

        return SystemUpgradeStatusResponse.model_validate(initial_state)

    def get_system_upgrade_status(self) -> SystemUpgradeStatusResponse:
        """Read current or most recent system upgrade status from shared /data/system."""
        data = self._read_upgrade_status_file()
        if data is None:
            return SystemUpgradeStatusResponse(status="idle")

        in_progress = {"pulling", "backing_up", "switching", "verifying"}
        if data.get("status") in in_progress:
            try:
                client = self._get_client()
                container = client.containers.get(self._updater_container_name())
                container.reload()
                running = bool(((container.attrs or {}).get("State") or {}).get("Running"))
            except NotFound:
                running = False
            except DockerException:
                running = True

            if not running:
                # Re-read once to avoid race where updater wrote terminal state right before exit
                fresh = self._read_upgrade_status_file()
                if fresh is not None:
                    data = fresh
                if data.get("status") in in_progress:
                    now = _utc_now_iso()
                    data["status"] = "failed"
                    data["error"] = data.get("error") or "升级容器异常退出，请检查宿主机容器与备份状态。"
                    data["finished_at"] = now
                    data["updated_at"] = now
                    self._write_upgrade_status_file(data)

        return SystemUpgradeStatusResponse.model_validate(data)
