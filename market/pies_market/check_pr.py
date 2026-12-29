"""Read-only PR validation and `--network=none` container self-test for pIES Market."""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import uuid
import zipfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pies_market._common import MarketValidationError, load_strict_yaml
from pies_market._contracts import (
    MAX_DEVICE_PACKAGE_ENTRIES,
    MAX_DEVICE_ZIP_UNCOMPRESSED_BYTES,
    OPTIONAL_DOC_FILENAMES,
    PLUGIN_KINDS,
    MarketError,
    collect_dir_docs_and_media,
    extract_submission_metadata_from_pr_body,
    load_plugin_manifest,
    load_safe_yaml,
    normalize_email,
    package_market_artifact,
    parse_artifact_id,
    parse_semver,
    read_json_file,
    submission_version_label,
    validate_plugin_package,
    validate_publishers_registry,
    validate_stage_outputs,
    validate_version_constraint_syntax,
)
from pies_market.device_validate import build_device_summary, validate_device_model_file
from pies_market.official_suite import assemble_official_plugin, has_official_inject

META_SCHEMA = "ies.market-artifact-meta"
META_VERSION = "1.0.0"

_META_COMMON_KEYS = frozenset(
    {
        "schema",
        "schema_version",
        "id",
        "kind",
        "name",
        "description",
        "publisher",
        "license",
        "compatibility",
        "delisted",
    }
)
_DEFAULT_DOCKER_SELFTEST_IMAGE = "pies-plugin-base:latest"
_MAX_SELFTEST_CPU = 4
_MAX_SELFTEST_MEMORY_MB = 2048
_MAX_SELFTEST_TIMEOUT_SECONDS = 300
_MAX_SELFTEST_PIDS_LIMIT = 64
_MAINTAINER_ASSOCIATIONS = frozenset({"OWNER", "MEMBER", "COLLABORATOR"})


def _default_docker_image() -> str:
    return os.environ.get("PIES_PLUGIN_BASE_IMAGE") or _DEFAULT_DOCKER_SELFTEST_IMAGE


@dataclass(frozen=True, slots=True)
class MarketArtifactEntry:
    """Validated market artifact record discovered under `artifacts/`."""

    id: str
    kind: str
    publisher: str
    scope: str
    revision: int | None
    version: str | None
    name: Mapping[str, str]
    description: str
    license: str
    compatibility: Mapping[str, str]
    delisted: bool
    artifact_dir: Path
    source_path: Path
    readme_path: Path | None
    consumes: tuple[str, ...] = ()
    produces: tuple[str, ...] = ()
    readme_zh_path: Path | None = None
    changelog_path: Path | None = None
    changelog_zh_path: Path | None = None
    media_paths: tuple[tuple[str, Path, str], ...] = ()
    device_summary: Mapping[str, Any] | None = None
    indicators: tuple[dict[str, Any], ...] = ()
    math_model: Mapping[str, Any] | None = None


def _validate_compatibility(compat: object) -> dict[str, str]:
    if not isinstance(compat, Mapping) or not compat:
        raise MarketValidationError("meta.yaml compatibility must be a non-empty mapping")
    extra = sorted(set(compat) - {"pies"})
    if extra:
        raise MarketValidationError(f"meta.yaml compatibility contains unknown keys: {extra!r}")
    if "pies" not in compat:
        raise MarketValidationError("meta.yaml compatibility must declare 'pies'")
    out: dict[str, str] = {}
    for key, expr in compat.items():
        if not isinstance(expr, str) or not expr.strip():
            raise MarketValidationError(f"meta.yaml compatibility.{key} must be a non-empty string")
        try:
            validate_version_constraint_syntax(expr, target_name=str(key))
        except MarketError as exc:
            raise MarketValidationError(f"Invalid compatibility.{key} constraint: {exc}") from exc
        out[str(key)] = expr
    return out


def _validate_localized_name(name: object) -> dict[str, str]:
    if not isinstance(name, Mapping) or not name:
        raise MarketValidationError("meta.yaml name must be a non-empty mapping")
    extra = sorted(set(name) - {"zh_cn", "en_us"})
    if extra:
        raise MarketValidationError(f"meta.yaml name contains unsupported locales: {extra!r}")
    out: dict[str, str] = {}
    for loc, text in name.items():
        if not isinstance(text, str) or not text.strip():
            raise MarketValidationError(f"meta.yaml name.{loc} must be a non-empty string")
        out[str(loc)] = text
    return out


def _load_and_check_publishers(market_root: Path) -> dict[str, Any]:
    pub_path = market_root / "publishers.yaml"
    if not pub_path.is_file():
        raise MarketValidationError(f"Missing required publishers.yaml at {pub_path}")
    pub_data = load_strict_yaml(pub_path, label="publishers.yaml")
    return validate_publishers_registry(pub_data)


def _check_publisher_ownership(
    *,
    scope: str,
    publisher: str,
    publishers_doc: Mapping[str, Any],
    require_active: bool = False,
) -> None:
    if scope == "official":
        return
    if scope != "publisher":
        raise MarketValidationError(f"Forbidden artifact scope in public market: {scope!r}")
    reg = publishers_doc["publishers"].get(publisher)
    if reg is None:
        raise MarketValidationError(
            f"Unregistered publisher {publisher!r} in publishers.yaml"
        )
    status = reg.get("status")
    if status not in ("active", "suspended"):
        raise MarketValidationError(
            f"Publisher {publisher!r} must have explicit status 'active' or 'suspended' "
            f"(got {status!r})"
        )
    if require_active and status != "active":
        raise MarketValidationError(
            f"Publisher {publisher!r} must have explicit status='active' for new or modified "
            f"artifacts (got {status!r})"
        )


def _parse_git_diff_name_status(raw: bytes) -> list[tuple[str, str]]:
    tokens = [tok.decode("utf-8", errors="replace") for tok in raw.split(b"\x00") if tok]
    if len(tokens) % 2 != 0:
        raise MarketValidationError("Unexpected git diff --name-status -z output format")
    return [(tokens[i], tokens[i + 1]) for i in range(0, len(tokens), 2)]


def _is_delist_only_meta_change(root: Path, base_ref: str, rel_meta_path: str) -> bool:
    proc = subprocess.run(
        ["git", "-C", str(root), "show", f"{base_ref}:{rel_meta_path}"],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        return False
    try:
        base_meta = load_safe_yaml(proc.stdout)
        head_meta = load_strict_yaml(root / rel_meta_path, label=rel_meta_path)
    except MarketError:
        return False
    if not isinstance(base_meta, Mapping) or not isinstance(head_meta, Mapping):
        return False
    base_rest = {k: v for k, v in base_meta.items() if k != "delisted"}
    head_rest = {k: v for k, v in head_meta.items() if k != "delisted"}
    return base_rest == head_rest and head_meta.get("delisted") is True


def _path_exists_on_ref(root: Path, base_ref: str, rel_path: str) -> bool:
    proc = subprocess.run(
        ["git", "-C", str(root), "ls-tree", "--name-only", base_ref, "--", rel_path],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        detail = proc.stderr.strip()
        raise MarketValidationError(
            f"Failed to inspect {rel_path!r} on {base_ref!r}: {detail}"
        )
    return bool(proc.stdout.strip())


def _load_publishers_on_ref(root: Path, base_ref: str) -> dict[str, Any]:
    proc = subprocess.run(
        ["git", "-C", str(root), "show", f"{base_ref}:publishers.yaml"],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        detail = proc.stderr.strip()
        raise MarketValidationError(
            f"Failed to read publishers.yaml from {base_ref!r}: {detail}"
        )
    raw = load_safe_yaml(proc.stdout)
    if not isinstance(raw, Mapping):
        raise MarketValidationError(f"publishers.yaml on {base_ref!r} must be a YAML mapping")
    return validate_publishers_registry(raw)


def _normalize_trusted_actors(raw: Sequence[str] | str | None) -> frozenset[str]:
    if raw is None:
        return frozenset()
    if isinstance(raw, str):
        parts = raw.split(",")
    else:
        parts = list(raw)
    return frozenset(part.strip().lower() for part in parts if part and part.strip())


def _is_external_fork_pr(pr_head_repo: str | None, pr_base_repo: str | None) -> bool:
    if not pr_head_repo or not pr_base_repo:
        return False
    return pr_head_repo.strip().lower() != pr_base_repo.strip().lower()


def _validate_submission_pr_diff(
    *,
    root: Path,
    base_ref: str,
    diff_entries: list[tuple[str, str]],
    head_publishers_doc: Mapping[str, Any],
    pr_head_ref: str | None,
    pr_body: str | None,
    pr_head_repo: str | None = None,
    pr_base_repo: str | None = None,
    pr_author: str | None = None,
    pr_author_association: str | None = None,
    trusted_gateway_actors: Sequence[str] | str | None = None,
) -> str:
    is_submit_branch = bool(pr_head_ref and pr_head_ref.strip().startswith("submit/"))
    submission = extract_submission_metadata_from_pr_body(pr_body)
    if not is_submit_branch and submission is None:
        touches_governed = any(
            rel_path == "publishers.yaml" or rel_path.startswith("artifacts/")
            for _, rel_path in diff_entries
        )
        if touches_governed:
            if _is_external_fork_pr(pr_head_repo, pr_base_repo):
                raise MarketValidationError(
                    "External fork PRs cannot modify publishers.yaml or artifacts/ directly; "
                    "community submissions must go through the verified submission gateway"
                )
            if (
                pr_author_association
                and pr_author_association.strip().upper() not in _MAINTAINER_ASSOCIATIONS
            ):
                raise MarketValidationError(
                    "Direct PR modifying publishers.yaml or artifacts/ requires repository "
                    f"maintainer association ({', '.join(sorted(_MAINTAINER_ASSOCIATIONS))}), "
                    f"got {pr_author_association!r}; community submissions must go through the "
                    "verified submission gateway"
                )
        return "maintainer_direct"

    if _is_external_fork_pr(pr_head_repo, pr_base_repo):
        raise MarketValidationError(
            "Submission PR must originate from the same repository "
            "(external fork PRs cannot spoof gateway submissions)"
        )
    trusted_actors = _normalize_trusted_actors(trusted_gateway_actors)
    if trusted_actors:
        author_norm = (pr_author or "").strip().lower()
        if not author_norm or author_norm not in trusted_actors:
            raise MarketValidationError(
                f"Submission PR author {pr_author!r} is not in trusted gateway actors "
                f"{sorted(trusted_actors)!r}"
            )
    if submission is None:
        raise MarketValidationError(
            f"Submission PR on branch {pr_head_ref!r} is missing valid "
            "ies.market-submission@1.0.0 metadata in PR body"
        )

    sub_pub = str(submission["publisher"])
    if sub_pub == "ies":
        raise MarketValidationError("Official 'ies' namespace cannot be submitted via submission PR")
    sub_id = str(submission["artifact_id"])
    sub_ver = submission_version_label(submission)
    if pr_head_ref and pr_head_ref.strip():
        expected_branch = f"submit/{sub_id}-{sub_ver}"
        if not re.fullmatch(
            rf"{re.escape(expected_branch)}(?:-resubmit-\d+(?:-[0-9a-f]{{4}})?)?",
            pr_head_ref.strip(),
        ):
            raise MarketValidationError(
                f"Submission PR branch {pr_head_ref!r} does not match canonical pattern "
                f"{expected_branch!r}"
            )
    sub_email = normalize_email(str(submission["maintainer_email"]))
    expected_dir = f"artifacts/{sub_pub}/{sub_id}/{sub_ver}"
    expected_prefix = f"{expected_dir}/"

    if _path_exists_on_ref(root, base_ref, expected_dir):
        raise MarketValidationError(
            f"Published artifact version {expected_dir!r} already exists on {base_ref!r} and is "
            "immutable; bump the version/revision instead"
        )

    artifact_additions = 0
    publishers_touched = False
    for status, rel_path in diff_entries:
        if rel_path == "publishers.yaml":
            publishers_touched = True
            continue
        if not rel_path.startswith(expected_prefix):
            raise MarketValidationError(
                f"Submission PR for {sub_id!r} ({sub_ver}) may only add files under "
                f"{expected_prefix!r} (and publishers.yaml on first registration), "
                f"found {status} {rel_path!r}"
            )
        if status != "A":
            raise MarketValidationError(
                f"Submission PR may only add new files under {expected_prefix!r}, "
                f"found {status} {rel_path!r}"
            )
        artifact_additions += 1

    if artifact_additions == 0:
        raise MarketValidationError(
            f"Submission PR for {sub_id!r} ({sub_ver}) added no files under {expected_prefix!r}"
        )

    base_publishers_doc = _load_publishers_on_ref(root, base_ref)
    base_pubs = base_publishers_doc["publishers"]
    head_pubs = head_publishers_doc["publishers"]

    if sub_pub in base_pubs:
        if publishers_touched or head_pubs != base_pubs:
            raise MarketValidationError(
                f"Registered publisher {sub_pub!r} cannot modify publishers.yaml in a submission PR"
            )
        base_reg = base_pubs[sub_pub]
        if base_reg.get("status") != "active":
            raise MarketValidationError(
                f"Publisher {sub_pub!r} has status={base_reg.get('status')!r} on {base_ref!r} "
                "and cannot merge pending submissions"
            )
        base_email = normalize_email(str(base_reg.get("email", "")))
        if base_email != sub_email:
            raise MarketValidationError(
                f"Submission maintainer_email for {sub_pub!r} does not match current maintainer "
                f"on {base_ref!r}; the current maintainer must resubmit to update this PR"
            )
    else:
        added_pubs = set(head_pubs) - set(base_pubs)
        removed_pubs = set(base_pubs) - set(head_pubs)
        if added_pubs != {sub_pub} or removed_pubs:
            raise MarketValidationError(
                f"Initial registration PR for {sub_pub!r} may only add {sub_pub!r} to "
                "publishers.yaml without adding or removing other publishers"
            )
        for existing_pub, existing_reg in base_pubs.items():
            if head_pubs.get(existing_pub) != existing_reg:
                raise MarketValidationError(
                    f"Initial registration PR for {sub_pub!r} cannot modify existing publisher "
                    f"{existing_pub!r} in publishers.yaml"
                )
        new_reg = head_pubs[sub_pub]
        if new_reg.get("status") != "active":
            raise MarketValidationError(
                f"Initial registration for {sub_pub!r} must set status='active'"
            )
        if normalize_email(str(new_reg.get("email", ""))) != sub_email:
            raise MarketValidationError(
                f"Initial registration email for {sub_pub!r} in publishers.yaml does not match "
                "submission maintainer_email"
            )
    return "gateway_submission"


def _analyze_pr_diff(
    root: Path,
    base_ref: str,
    *,
    head_publishers_doc: Mapping[str, Any],
    pr_head_ref: str | None = None,
    pr_body: str | None = None,
    pr_head_repo: str | None = None,
    pr_base_repo: str | None = None,
    pr_author: str | None = None,
    pr_author_association: str | None = None,
    trusted_gateway_actors: Sequence[str] | str | None = None,
) -> tuple[set[Path], str]:
    proc = subprocess.run(
        ["git", "-C", str(root), "diff", "--name-status", "--no-renames", "-z", f"{base_ref}...HEAD"],
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0:
        detail = proc.stderr.decode("utf-8", errors="replace").strip()
        raise MarketValidationError(f"Failed to compute git diff against {base_ref!r}: {detail}")

    diff_entries = _parse_git_diff_name_status(proc.stdout)

    grouped: dict[str, list[tuple[str, str]]] = {}
    for status, rel_path in diff_entries:
        parts = rel_path.split("/")
        if len(parts) < 5 or parts[0] != "artifacts":
            continue
        rel_ver_dir = "/".join(parts[:4])
        grouped.setdefault(rel_ver_dir, []).append((status, rel_path))

    active_required: set[Path] = set()
    for rel_ver_dir, changes in grouped.items():
        publisher = rel_ver_dir.split("/")[1]
        rel_meta = f"{rel_ver_dir}/meta.yaml"
        is_delist_only = (
            len(changes) == 1
            and changes[0][0] == "M"
            and changes[0][1] == rel_meta
            and _is_delist_only_meta_change(root, base_ref, rel_meta)
        )
        if _path_exists_on_ref(root, base_ref, rel_ver_dir):
            if is_delist_only:
                continue
            raise MarketValidationError(
                f"Published artifact version {rel_ver_dir!r} is immutable and cannot be modified "
                "or deleted (use delisted: true in meta.yaml to delist)"
            )
        ver_dir = (root / rel_ver_dir).resolve()
        if publisher != "ies" and ver_dir.is_dir():
            active_required.add(ver_dir)

    pr_lane = _validate_submission_pr_diff(
        root=root,
        base_ref=base_ref,
        diff_entries=diff_entries,
        head_publishers_doc=head_publishers_doc,
        pr_head_ref=pr_head_ref,
        pr_body=pr_body,
        pr_head_repo=pr_head_repo,
        pr_base_repo=pr_base_repo,
        pr_author=pr_author,
        pr_author_association=pr_author_association,
        trusted_gateway_actors=trusted_gateway_actors,
    )
    return active_required, pr_lane


def _resolve_plugin_source(artifact_dir: Path, art_id: str, version: str) -> Path:
    plugin_dir = artifact_dir / "plugin"
    zip_path = artifact_dir / f"{art_id}-{version}.algorithm.zip"
    if plugin_dir.is_dir() and zip_path.is_file():
        raise MarketValidationError(
            f"Artifact {artifact_dir} cannot provide both plugin/ and {zip_path.name}"
        )
    if plugin_dir.is_dir():
        return plugin_dir
    if zip_path.is_file():
        return zip_path
    raise MarketValidationError(
        f"Plugin artifact {artifact_dir} missing plugin/ directory or {zip_path.name}"
    )


def _compare_json_files(expected_path: Path, actual_path: Path, label: str) -> None:
    exp = read_json_file(expected_path)
    act = read_json_file(actual_path)
    if exp != act:
        raise MarketValidationError(f"Docker self-test output mismatch for {label}")


def _compare_dir_outputs(expected_dir: Path, actual_dir: Path, test_id: str) -> None:
    expected_files = sorted(p for p in expected_dir.rglob("*") if p.is_file())
    if not expected_files:
        raise MarketValidationError(f"Docker self-test {test_id!r} expected directory has no files")
    for exp_file in expected_files:
        rel = exp_file.relative_to(expected_dir)
        act_file = actual_dir / rel
        if not act_file.is_file():
            raise MarketValidationError(
                f"Docker self-test {test_id!r} missing expected output file: {rel.as_posix()}"
            )
        if exp_file.suffix.lower() == ".json":
            _compare_json_files(exp_file, act_file, f"{test_id}:{rel.as_posix()}")
        elif exp_file.read_bytes() != act_file.read_bytes():
            raise MarketValidationError(
                f"Docker self-test {test_id!r} byte mismatch on output {rel.as_posix()}"
            )


def _make_world_readable(root: Path) -> None:
    os.chmod(root, 0o755)
    for item in root.rglob("*"):
        os.chmod(item, 0o755 if item.is_dir() else 0o644)


def _build_requirements_image(
    *,
    base_image: str,
    requirements_file: Path,
    tag: str,
) -> None:
    pip_args = ["pip", "install", "--no-cache-dir"]
    pip_index = os.environ.get("PIES_PIP_INDEX_URL", "").strip()
    if pip_index:
        pip_args.extend(["--index-url", pip_index])
    pip_args.extend(["-r", "/tmp/plugin-requirements.txt"])

    with tempfile.TemporaryDirectory(prefix="pies-mkt-buildctx-") as ctx_tmp:
        ctx_dir = Path(ctx_tmp)
        shutil.copy2(requirements_file, ctx_dir / "requirements.txt")
        dockerfile = "\n".join(
            [
                f"FROM {base_image}",
                "USER 0",
                "COPY requirements.txt /tmp/plugin-requirements.txt",
                f"RUN {json.dumps(pip_args)}",
                "USER 10001:10001",
                "",
            ]
        )
        (ctx_dir / "Dockerfile").write_text(dockerfile, encoding="utf-8")
        proc = subprocess.run(
            ["docker", "build", "--rm", "-t", tag, str(ctx_dir)],
            capture_output=True,
            text=True,
            timeout=_MAX_SELFTEST_TIMEOUT_SECONDS,
            check=False,
        )
        if proc.returncode != 0:
            raise MarketValidationError(
                f"Failed to build ephemeral self-test image for {requirements_file.name}: "
                f"{proc.stderr or proc.stdout}"
            )


def _run_docker_plugin_selftest(
    entry: MarketArtifactEntry,
    *,
    docker_image: str,
    market_root: Path,
) -> int:
    container_shared = os.environ.get("PIES_TEST_CONTAINER_ROOT")
    host_shared = os.environ.get("PIES_TEST_HOST_ROOT")
    run_id = uuid.uuid4().hex[:8]
    if container_shared:
        container_run_dir = Path(container_shared) / f"mkt-selftest-{run_id}"
        host_run_dir = Path(host_shared or container_shared) / f"mkt-selftest-{run_id}"
        container_run_dir.mkdir(parents=True, exist_ok=True)
        cleanup_dir: Path | None = container_run_dir
    else:
        container_run_dir = Path(tempfile.mkdtemp(prefix="pies-market-selftest-"))
        host_run_dir = container_run_dir
        cleanup_dir = container_run_dir

    ephemeral_image: str | None = None
    try:
        plugin_dir = container_run_dir / "plugin"
        host_plugin_dir = host_run_dir / "plugin"
        if entry.source_path.is_dir():
            if has_official_inject(entry.artifact_dir):
                assemble_official_plugin(entry.artifact_dir, plugin_dir, market_root=market_root)
            else:
                shutil.copytree(entry.source_path, plugin_dir)
        else:
            plugin_dir.mkdir(parents=True, exist_ok=True)
            with zipfile.ZipFile(entry.source_path, "r") as zf:
                zf.extractall(plugin_dir)
        _make_world_readable(plugin_dir)

        manifest = load_plugin_manifest(plugin_dir / "plugin.yaml", check_compat=False)
        run_image = docker_image
        req_rel = manifest["runtime"].get("requirements")
        if req_rel:
            req_path = plugin_dir / req_rel
            ephemeral_image = f"pies-market-st-{run_id}:local"
            _build_requirements_image(
                base_image=docker_image,
                requirements_file=req_path,
                tag=ephemeral_image,
            )
            run_image = ephemeral_image

        res_default = manifest["resources"]["default"]
        cpus = max(1, min(int(res_default["cpu"]), _MAX_SELFTEST_CPU))
        memory_mb = max(64, min(int(res_default["memory_mb"]), _MAX_SELFTEST_MEMORY_MB))
        pids_limit = max(4, min(int(res_default["process_limit"]), _MAX_SELFTEST_PIDS_LIMIT))
        timeout_seconds = max(1, min(int(res_default["timeout_seconds"]), _MAX_SELFTEST_TIMEOUT_SECONDS))
        entrypoint_cmd = [str(tok) for tok in manifest["runtime"]["entrypoint"]]

        tests = manifest.get("tests") or ()
        for idx, test_spec in enumerate(tests):
            case_id = str(test_spec["id"])
            case_in = container_run_dir / f"case_{idx}" / "in"
            case_out = container_run_dir / f"case_{idx}" / "out"
            host_case_in = host_run_dir / f"case_{idx}" / "in"
            host_case_out = host_run_dir / f"case_{idx}" / "out"
            case_out.mkdir(parents=True, exist_ok=True)
            os.chmod(case_out, 0o777)

            src_in = plugin_dir / test_spec["in"]
            src_exp = plugin_dir / test_spec["expected"]
            shutil.copytree(src_in, case_in)
            params_path = case_in / "parameters.json"
            if not params_path.is_file():
                params_payload: dict[str, Any] = {}
                req_file = case_in / "request.json"
                if req_file.is_file():
                    try:
                        req_obj = json.loads(req_file.read_text(encoding="utf-8"))
                        if isinstance(req_obj, dict) and isinstance(req_obj.get("parameters"), dict):
                            params_payload = req_obj["parameters"]
                    except (UnicodeDecodeError, json.JSONDecodeError):
                        pass
                params_path.write_text(
                    json.dumps(params_payload, ensure_ascii=False, separators=(",", ":")),
                    encoding="utf-8",
                )
            _make_world_readable(case_in)

            container_name = f"pies-mkt-st-{run_id}-{idx}"
            cmd = [
                "docker",
                "run",
                "--rm",
                "--name",
                container_name,
                "--network=none",
                "--read-only",
                "--cap-drop=ALL",
                "--security-opt=no-new-privileges",
                "--cpus",
                str(cpus),
                "--memory",
                f"{memory_mb}m",
                "--pids-limit",
                str(pids_limit),
                "--tmpfs",
                "/tmp:rw,noexec,nosuid,size=64m",
                "-e",
                "PYTHONDONTWRITEBYTECODE=1",
                "-e",
                "PIES_WORK_IN=/work/in",
                "-e",
                "PIES_WORK_OUT=/work/out",
                "-w",
                "/plugin",
                "-v",
                f"{host_plugin_dir.resolve()}:/plugin:ro",
                "-v",
                f"{host_case_in.resolve()}:/work/in:ro",
                "-v",
                f"{host_case_out.resolve()}:/work/out:rw",
                run_image,
                *entrypoint_cmd,
            ]
            try:
                proc = subprocess.run(
                    cmd,
                    capture_output=True,
                    text=True,
                    timeout=timeout_seconds,
                    check=False,
                )
            except subprocess.TimeoutExpired as exc:
                subprocess.run(
                    ["docker", "rm", "-f", container_name],
                    capture_output=True,
                    check=False,
                )
                raise MarketValidationError(
                    f"Docker --network=none self-test timed out after {timeout_seconds}s for "
                    f"{entry.id}@{entry.version} case {case_id!r}"
                ) from exc
            if proc.returncode != 0:
                raise MarketValidationError(
                    f"Docker --network=none self-test failed for {entry.id}@{entry.version} "
                    f"case {case_id!r}: {proc.stderr or proc.stdout}"
                )

            validate_stage_outputs(
                manifest["kind"],
                case_out,
                produces=manifest["produces"],
                generator_has_math_model=isinstance(manifest.get("math_model"), Mapping),
            )
            _compare_dir_outputs(src_exp, case_out, case_id)
        return len(tests)
    finally:
        if ephemeral_image is not None:
            subprocess.run(
                ["docker", "rmi", "-f", ephemeral_image],
                capture_output=True,
                check=False,
            )
        if cleanup_dir is not None:
            shutil.rmtree(cleanup_dir, ignore_errors=True)


def scan_and_validate_artifacts(
    market_root: Path,
    *,
    publishers_doc: Mapping[str, Any],
    active_required_artifact_dirs: set[Path] | None = None,
) -> list[MarketArtifactEntry]:
    """Scan `artifacts/<publisher>/<id>/<ver_or_rev>/` and validate every artifact."""
    artifacts_root = market_root / "artifacts"
    if not artifacts_root.is_dir():
        raise MarketValidationError(f"Missing required artifacts directory: {artifacts_root}")

    entries: list[MarketArtifactEntry] = []
    seen_versions: set[tuple[str, str, int | str]] = set()
    seen_ids_versions: set[tuple[str, int | str]] = set()

    for pub_dir in sorted(p for p in artifacts_root.iterdir() if not p.name.startswith(".")):
        if not pub_dir.is_dir():
            continue
        for id_dir in sorted(p for p in pub_dir.iterdir() if not p.name.startswith(".")):
            if not id_dir.is_dir():
                continue
            ver_dirs = sorted(p for p in id_dir.iterdir() if p.is_dir() and not p.name.startswith("."))
            if not ver_dirs:
                raise MarketValidationError(f"Empty artifact directory: {id_dir}")
            for ver_dir in ver_dirs:
                meta_path = ver_dir / "meta.yaml"
                meta = load_strict_yaml(meta_path, label=f"{ver_dir.name}/meta.yaml")

                kind = meta.get("kind")
                if kind == "device_model":
                    expected_keys = _META_COMMON_KEYS | {"revision"}
                elif kind in PLUGIN_KINDS:
                    expected_keys = _META_COMMON_KEYS | {"version"}
                else:
                    raise MarketValidationError(f"Unsupported artifact kind in {meta_path}: {kind!r}")

                required_keys = expected_keys - {"delisted"}
                missing = sorted(required_keys - set(meta))
                extra = sorted(set(meta) - expected_keys)
                if missing or extra:
                    raise MarketValidationError(
                        f"Invalid keys in {meta_path}: missing={missing!r}, extra={extra!r}"
                    )
                if meta["schema"] != META_SCHEMA or meta["schema_version"] != META_VERSION:
                    raise MarketValidationError(f"Invalid meta.yaml schema header in {meta_path}")

                delisted = meta.get("delisted", False)
                if not isinstance(delisted, bool):
                    raise MarketValidationError(f"meta.yaml delisted must be a boolean in {meta_path}")

                art_id = meta["id"]
                publisher = meta["publisher"]
                parsed = parse_artifact_id(art_id, kind=kind, allow_user_namespace=False)
                if publisher != parsed.publisher:
                    raise MarketValidationError(
                        f"meta.yaml publisher {publisher!r} mismatches id {art_id!r}"
                    )
                if pub_dir.name != publisher or id_dir.name != art_id:
                    raise MarketValidationError(
                        f"Artifact directory {ver_dir} does not match publisher={publisher!r}, "
                        f"id={art_id!r}"
                    )

                _check_publisher_ownership(
                    scope=parsed.scope,
                    publisher=publisher,
                    publishers_doc=publishers_doc,
                    require_active=bool(
                        active_required_artifact_dirs is not None
                        and ver_dir.resolve() in active_required_artifact_dirs
                    ),
                )

                localized_name = _validate_localized_name(meta["name"])
                description = meta["description"]
                if not isinstance(description, str) or not description.strip():
                    raise MarketValidationError(f"meta.yaml description must be non-empty in {meta_path}")
                lic = meta["license"]
                if not isinstance(lic, str) or not lic.strip():
                    raise MarketValidationError(f"meta.yaml license must be non-empty in {meta_path}")
                compat = _validate_compatibility(meta["compatibility"])

                revision: int | None = None
                version: str | None = None
                ver_key: int | str
                if kind == "device_model":
                    rev = meta["revision"]
                    if isinstance(rev, bool) or not isinstance(rev, int) or rev < 1:
                        raise MarketValidationError(f"device_model revision must be int >= 1: {rev!r}")
                    if ver_dir.name != f"r{rev}":
                        raise MarketValidationError(
                            f"device_model folder {ver_dir.name!r} must equal 'r{rev}'"
                        )
                    revision = rev
                    ver_key = rev
                else:
                    ver = meta["version"]
                    if not isinstance(ver, str):
                        raise MarketValidationError(f"plugin version must be string: {ver!r}")
                    parse_semver(ver)
                    if ver_dir.name != ver:
                        raise MarketValidationError(
                            f"plugin folder {ver_dir.name!r} must equal version {ver!r}"
                        )
                    version = ver
                    ver_key = ver

                if (kind, art_id, ver_key) in seen_versions or (art_id, ver_key) in seen_ids_versions:
                    raise MarketValidationError(f"Duplicate artifact entry ({art_id!r}, {ver_key!r})")
                seen_versions.add((kind, art_id, ver_key))
                seen_ids_versions.add((art_id, ver_key))

                if delisted:
                    # Delisted versions are immutable historical archives skipped by build_index,
                    # packaging, and Docker self-tests; validate meta.yaml & source presence only
                    # instead of re-validating frozen payloads against tightened current schemas.
                    source_path = (
                        ver_dir / f"{art_id}.device.yaml"
                        if kind == "device_model"
                        else _resolve_plugin_source(ver_dir, art_id, version or "")
                    )
                    if kind == "device_model" and not source_path.is_file():
                        raise MarketValidationError(
                            f"Delisted device model missing YAML source: {source_path}"
                        )
                    entries.append(
                        MarketArtifactEntry(
                            id=art_id,
                            kind=kind,
                            publisher=publisher,
                            scope=parsed.scope,
                            revision=revision,
                            version=version,
                            name=localized_name,
                            description=description,
                            license=lic,
                            compatibility=compat,
                            delisted=True,
                            artifact_dir=ver_dir,
                            source_path=source_path,
                            readme_path=None,
                        )
                    )
                    continue

                if kind == "device_model":
                    source_path = ver_dir / f"{art_id}.device.yaml"
                    allowed_root_names = {
                        "meta.yaml",
                        f"{art_id}.device.yaml",
                        "assets",
                        *OPTIONAL_DOC_FILENAMES.values(),
                    }
                    for child in sorted(ver_dir.iterdir()):
                        if child.is_symlink():
                            raise MarketValidationError(f"Symlink forbidden in device directory: {child}")
                        if child.name not in allowed_root_names:
                            raise MarketValidationError(
                                f"Unauthorized entry in device directory {ver_dir}: {child.name!r}"
                            )
                    dev_file_count = 0
                    dev_total_bytes = 0
                    for fp in sorted(ver_dir.rglob("*")):
                        if fp.is_symlink():
                            raise MarketValidationError(f"Symlink forbidden in device directory: {fp}")
                        if fp.is_file():
                            dev_file_count += 1
                            if dev_file_count > MAX_DEVICE_PACKAGE_ENTRIES:
                                raise MarketValidationError(
                                    f"Device directory {ver_dir} exceeds max entries "
                                    f"({MAX_DEVICE_PACKAGE_ENTRIES})"
                                )
                            dev_total_bytes += fp.stat().st_size
                            if dev_total_bytes > MAX_DEVICE_ZIP_UNCOMPRESSED_BYTES:
                                raise MarketValidationError(
                                    f"Device directory {ver_dir} exceeds max uncompressed size "
                                    f"({MAX_DEVICE_ZIP_UNCOMPRESSED_BYTES} bytes)"
                                )
                    device_doc = validate_device_model_file(
                        source_path, allow_user_namespace=False
                    )
                    if device_doc["device"]["id"] != art_id:
                        raise MarketValidationError(
                            f"Device YAML id {device_doc['device']['id']!r} mismatches meta {art_id!r}"
                        )
                    readme_candidate = ver_dir / "README.md"
                    if (
                        not readme_candidate.is_file()
                        or not readme_candidate.read_text(encoding="utf-8").strip()
                    ):
                        raise MarketValidationError(
                            f"Device model artifact missing non-empty README.md: {ver_dir}"
                        )
                    docs_map, media_paths = collect_dir_docs_and_media(ver_dir)
                    device_summary = build_device_summary(device_doc)
                    entries.append(
                        MarketArtifactEntry(
                            id=art_id,
                            kind=kind,
                            publisher=publisher,
                            scope=parsed.scope,
                            revision=revision,
                            version=None,
                            name=localized_name,
                            description=description,
                            license=lic,
                            compatibility=compat,
                            delisted=delisted,
                            artifact_dir=ver_dir,
                            source_path=source_path,
                            readme_path=readme_candidate,
                            readme_zh_path=docs_map.get("readme_zh"),
                            changelog_path=docs_map.get("changelog_en"),
                            changelog_zh_path=docs_map.get("changelog_zh"),
                            media_paths=media_paths,
                            device_summary=device_summary,
                        )
                    )
                else:
                    assert version is not None
                    if has_official_inject(ver_dir):
                        if parsed.scope != "official":
                            raise MarketValidationError(
                                "official_inject.yaml is only permitted for official ies.* "
                                f"artifacts: {ver_dir}"
                            )
                        source_path = _resolve_plugin_source(ver_dir, art_id, version)
                        with tempfile.TemporaryDirectory(prefix="pies-mkt-val-") as tmp_val:
                            assembled = assemble_official_plugin(
                                ver_dir, Path(tmp_val) / "plugin", market_root=market_root
                            )
                            pkg_info = validate_plugin_package(
                                assembled,
                                run_tests=False,
                                require_market_fields=True,
                            )
                    else:
                        source_path = _resolve_plugin_source(ver_dir, art_id, version)
                        pkg_info = validate_plugin_package(
                            source_path,
                            run_tests=False,
                            require_market_fields=True,
                        )
                    if source_path.is_dir():
                        docs_map, media_paths = collect_dir_docs_and_media(
                            source_path, fallback_dir=ver_dir
                        )
                        readme_candidate = docs_map.get("readme_en")
                        readme_zh_candidate = docs_map.get("readme_zh")
                        changelog_candidate = docs_map.get("changelog_en")
                        changelog_zh_candidate = docs_map.get("changelog_zh")
                    else:
                        docs_map, media_paths = collect_dir_docs_and_media(ver_dir)
                        readme_candidate = docs_map.get("readme_en")
                        readme_zh_candidate = docs_map.get("readme_zh")
                        changelog_candidate = docs_map.get("changelog_en")
                        changelog_zh_candidate = docs_map.get("changelog_zh")
                    if pkg_info["plugin_id"] != art_id:
                        raise MarketValidationError(
                            f"plugin.yaml plugin_id {pkg_info['plugin_id']!r} mismatches meta {art_id!r}"
                        )
                    if pkg_info["version"] != version:
                        raise MarketValidationError(
                            f"plugin.yaml version {pkg_info['version']!r} mismatches meta {version!r}"
                        )
                    if pkg_info["kind"] != kind:
                        raise MarketValidationError(
                            f"plugin.yaml kind {pkg_info['kind']!r} mismatches meta {kind!r}"
                        )
                    if pkg_info["license"] != lic:
                        raise MarketValidationError(
                            f"plugin.yaml license {pkg_info['license']!r} mismatches meta {lic!r}"
                        )
                    if not delisted and parsed.scope == "official" and kind in ("generator", "solver"):
                        if not isinstance(pkg_info["manifest"].get("math_model"), Mapping):
                            raise MarketValidationError(
                                f"Active official {kind} {art_id}@{version} "
                                "must declare math_model in plugin.yaml"
                            )
                    indicators_summary: list[dict[str, Any]] = []
                    if kind == "evaluator":
                        for raw_ind in pkg_info["manifest"].get("indicators") or ():
                            if not isinstance(raw_ind, Mapping):
                                continue
                            raw_label = raw_ind.get("label")
                            idx_label: dict[str, str] = {}
                            if isinstance(raw_label, Mapping):
                                if isinstance(raw_label.get("zh-CN"), str):
                                    idx_label["zh_cn"] = raw_label["zh-CN"]
                                if isinstance(raw_label.get("en-US"), str):
                                    idx_label["en_us"] = raw_label["en-US"]
                            indicators_summary.append(
                                {
                                    "id": str(raw_ind["id"]),
                                    "label": idx_label,
                                    "unit": str(raw_ind["unit"]),
                                }
                            )
                    entries.append(
                        MarketArtifactEntry(
                            id=art_id,
                            kind=kind,
                            publisher=publisher,
                            scope=parsed.scope,
                            revision=None,
                            version=version,
                            name=localized_name,
                            description=description,
                            license=lic,
                            compatibility=compat,
                            delisted=delisted,
                            artifact_dir=ver_dir,
                            source_path=source_path,
                            readme_path=readme_candidate,
                            consumes=tuple(pkg_info["consumes"]),
                            produces=tuple(pkg_info["produces"]),
                            readme_zh_path=readme_zh_candidate,
                            changelog_path=changelog_candidate,
                            changelog_zh_path=changelog_zh_candidate,
                            media_paths=media_paths,
                            indicators=tuple(indicators_summary),
                            math_model=(
                                dict(pkg_info["manifest"]["math_model"])
                                if kind in ("generator", "solver")
                                and isinstance(pkg_info["manifest"].get("math_model"), Mapping)
                                else None
                            ),
                        )
                    )
    return entries


def check_market_pr(
    market_root: str | Path,
    *,
    docker_selftest: bool = False,
    docker_image: str | None = None,
    base_ref: str | None = None,
    pr_head_ref: str | None = None,
    pr_body: str | None = None,
    pr_head_repo: str | None = None,
    pr_base_repo: str | None = None,
    pr_author: str | None = None,
    pr_author_association: str | None = None,
    trusted_gateway_actors: Sequence[str] | str | None = None,
) -> dict[str, Any]:
    """Validate an entire market checkout and optionally run `--network=none` Docker self-tests."""
    root = Path(market_root)
    if not root.is_dir():
        raise MarketValidationError(f"Market root does not exist: {root}")
    publishers_doc = _load_and_check_publishers(root)
    if base_ref:
        active_required_dirs, pr_lane = _analyze_pr_diff(
            root,
            base_ref,
            head_publishers_doc=publishers_doc,
            pr_head_ref=pr_head_ref,
            pr_body=pr_body,
            pr_head_repo=pr_head_repo,
            pr_base_repo=pr_base_repo,
            pr_author=pr_author,
            pr_author_association=pr_author_association,
            trusted_gateway_actors=trusted_gateway_actors,
        )
    else:
        active_required_dirs = None
        pr_lane = "local_scan"
    entries = scan_and_validate_artifacts(
        root,
        publishers_doc=publishers_doc,
        active_required_artifact_dirs=active_required_dirs,
    )

    with tempfile.TemporaryDirectory(prefix="pies-mkt-pr-pack-") as tmp_delivery:
        delivery_root = Path(tmp_delivery)
        for entry in entries:
            if entry.delisted:
                continue
            if entry.kind == "device_model" or entry.source_path.is_dir():
                out_name = (
                    f"{entry.id}-r{entry.revision}.device.zip"
                    if entry.kind == "device_model"
                    else f"{entry.id}-{entry.version}.algorithm.zip"
                )
                assemble_fn = (
                    (lambda adir, dest: assemble_official_plugin(adir, dest, market_root=root))
                    if entry.kind != "device_model" and has_official_inject(entry.artifact_dir)
                    else None
                )
                try:
                    package_market_artifact(
                        kind=entry.kind,
                        artifact_id=entry.id,
                        artifact_dir=entry.artifact_dir,
                        source_path=entry.source_path,
                        output_path=delivery_root / out_name,
                        assemble_official_fn=assemble_fn,
                    )
                except MarketError as exc:
                    raise MarketValidationError(str(exc)) from exc

    resolved_image = docker_image or _default_docker_image()
    docker_tests_run = 0
    if docker_selftest:
        for entry in entries:
            if entry.kind != "device_model" and not entry.delisted:
                docker_tests_run += _run_docker_plugin_selftest(
                    entry, docker_image=resolved_image, market_root=root
                )

    return {
        "ok": True,
        "publishers_count": len(publishers_doc["publishers"]),
        "artifacts_checked": len(entries),
        "active_artifacts": sum(1 for item in entries if not item.delisted),
        "delisted_artifacts": sum(1 for item in entries if item.delisted),
        "docker_tests_run": docker_tests_run,
        "pr_lane": pr_lane,
    }


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m pies_market.check_pr",
        description="Validate pIES Market registry and artifacts for read-only PR CI.",
    )
    parser.add_argument("--market-root", type=Path, default=Path("."))
    parser.add_argument("--docker-selftest", action="store_true")
    parser.add_argument("--docker-image", default=None)
    parser.add_argument("--base-ref", default=None)
    parser.add_argument("--pr-head-ref", default=None)
    parser.add_argument("--pr-body-file", type=Path, default=None)
    parser.add_argument("--pr-head-repo", default=None)
    parser.add_argument("--pr-base-repo", default=None)
    parser.add_argument("--pr-author", default=None)
    parser.add_argument("--pr-author-association", default=None)
    parser.add_argument("--trusted-gateway-actors", default=None)
    parser.add_argument("--json", action="store_true")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    try:
        pr_body = (
            args.pr_body_file.read_text(encoding="utf-8")
            if args.pr_body_file is not None and args.pr_body_file.is_file()
            else None
        )
        summary = check_market_pr(
            args.market_root,
            docker_selftest=args.docker_selftest,
            docker_image=args.docker_image,
            base_ref=args.base_ref,
            pr_head_ref=args.pr_head_ref,
            pr_body=pr_body,
            pr_head_repo=args.pr_head_repo,
            pr_base_repo=args.pr_base_repo,
            pr_author=args.pr_author,
            pr_author_association=args.pr_author_association,
            trusted_gateway_actors=args.trusted_gateway_actors,
        )
        if args.json:
            print(json.dumps(summary, ensure_ascii=False, indent=2, sort_keys=True))
        else:
            print(
                f"OK artifacts={summary['artifacts_checked']} "
                f"(active={summary['active_artifacts']}, delisted={summary['delisted_artifacts']}, "
                f"docker_tests={summary['docker_tests_run']})"
            )
        return 0
    except MarketError as exc:
        if args.json:
            print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False, indent=2))
        else:
            print(f"market check failed: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
