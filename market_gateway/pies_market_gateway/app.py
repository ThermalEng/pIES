"""Stateless FastAPI app for pIES Market OTP verification, PR submission, and GitHub webhooks."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import math
import secrets
import tempfile
import threading
import time
import zipfile
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any

import uvicorn
import yaml
from fastapi import FastAPI, File, Form, Header, HTTPException, Request, Response, UploadFile, status
from pydantic import BaseModel, ConfigDict

from pies_market_gateway.config import GatewaySettings, load_settings_from_env
from pies_market_gateway.contracts import (
    MARKET_SUBMISSION_SCHEMA,
    MARKET_SUBMISSION_VERSION,
    MAX_DEVICE_ZIP_ENTRIES,
    MAX_DEVICE_ZIP_UNCOMPRESSED_BYTES,
    MAX_PLUGIN_ZIP_ENTRIES,
    MAX_PLUGIN_ZIP_UNCOMPRESSED_BYTES,
    PLUGIN_KINDS,
    PUBLISHERS_SCHEMA,
    PUBLISHERS_VERSION,
    RESERVED_PUBLISHERS,
    GatewayValidationError,
    ParsedArtifactIdentity,
    normalize_email,
    parse_artifact_id,
    submission_version_label,
    validate_device_zip_preflight,
    validate_market_submission,
    validate_pies_compatibility_map,
    validate_plugin_zip_preflight,
    validate_publishers_registry,
)
from pies_market_gateway.github_client import (
    GitHubGatewayError,
    GitHubSubmissionClient,
    SubmissionConflictError,
)
from pies_market_gateway.mailer import (
    MailerDeliveryError,
    send_ci_failure_email,
    send_otp_email,
    send_pr_closed_email,
    send_pr_merged_email,
)
from pies_market_gateway.tokens import (
    issue_otp_challenge,
    issue_submission_token,
    verify_otp_challenge,
    verify_submission_token,
)


class OtpRequestBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    email: str
    public_email_consent: bool


class OtpVerifyBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    email: str
    otp_code: str
    challenge_token: str


def _extract_bearer_token(authorization: str | None) -> str:
    if not authorization:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Missing Authorization header")
    scheme, _, token = authorization.partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authorization header must use Bearer token",
        )
    return token.strip()


def _device_localized_names(raw_names: Mapping[str, Any]) -> dict[str, str]:
    out: dict[str, str] = {}
    if isinstance(raw_names.get("zh-CN"), str):
        out["zh_cn"] = raw_names["zh-CN"]
    if isinstance(raw_names.get("en-US"), str):
        out["en_us"] = raw_names["en-US"]
    if not out:
        first = next(iter(raw_names.values()))
        out["en_us"] = str(first)
    return out


def _validate_compat_override(raw_json: str) -> dict[str, str]:
    try:
        parsed = json.loads(raw_json)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Invalid compatibility_json: {exc}",
        ) from exc
    try:
        return validate_pies_compatibility_map(parsed, label="compatibility_json")
    except GatewayValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc


def _check_zip_bounds(
    zip_path: Path,
    *,
    max_expanded_bytes: int,
    max_entries: int,
    count_dirs: bool = True,
) -> None:
    """Enforce ZipSlip path safety, entry count, and uncompressed size bounds in one pass."""
    try:
        with zipfile.ZipFile(zip_path, "r") as zf:
            infos = zf.infolist()
            entry_count = len(infos) if count_dirs else sum(1 for info in infos if not info.is_dir())
            if entry_count > max_entries:
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                    detail=f"ZIP entry count exceeds limit ({entry_count} > {max_entries})",
                )
            total_uncompressed = 0
            for info in infos:
                name = info.filename
                if "\\" in name or name.startswith("/") or ".." in name.split("/"):
                    raise HTTPException(
                        status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                        detail=f"Unsafe path in ZIP archive: {name!r}",
                    )
                if info.file_size < 0:
                    raise HTTPException(
                        status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                        detail="ZIP entry has negative size metadata",
                    )
                if info.file_size > max_expanded_bytes:
                    raise HTTPException(
                        status_code=413,
                        detail=f"ZIP entry {name!r} expanded size exceeds limit",
                    )
                total_uncompressed += info.file_size
                if total_uncompressed > max_expanded_bytes:
                    raise HTTPException(
                        status_code=413,
                        detail=f"ZIP total uncompressed size exceeds limit ({max_expanded_bytes})",
                    )
    except zipfile.BadZipFile as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Invalid ZIP archive: {exc}",
        ) from exc


def _reject_reserved_or_user_id(artifact_id: str, kind: str) -> ParsedArtifactIdentity:
    try:
        parsed = parse_artifact_id(artifact_id, kind=kind, allow_user_namespace=False)
    except GatewayValidationError as exc:
        msg = str(exc).lower()
        if "forbidden in public market" in msg or "reserved" in msg:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from exc

    if parsed.scope == "official" or parsed.publisher in RESERVED_PUBLISHERS:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Reserved publisher namespace {parsed.publisher!r} cannot be submitted via gateway",
        )
    return parsed


def _verify_github_webhook_signature(secret: str, raw_body: bytes, signature_header: str | None) -> bool:
    if not signature_header or not signature_header.startswith("sha256="):
        return False
    provided_sig = signature_header.removeprefix("sha256=").strip().lower()
    expected_sig = hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(provided_sig, expected_sig)


def create_app(
    settings: GatewaySettings | None = None,
    *,
    github_client: GitHubSubmissionClient | None = None,
) -> FastAPI:
    """Create the stateless FastAPI submission & notification gateway application."""
    cfg = settings or load_settings_from_env()
    gh = github_client or GitHubSubmissionClient(cfg)
    otp_last_sent: dict[str, float] = {}
    otp_cooldown_lock = threading.Lock()

    app = FastAPI(title="pIES Market Submission Gateway", version="1.9.0")

    @app.get("/healthz")
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.post("/v1/otp/request")
    def request_otp(payload: OtpRequestBody) -> dict[str, Any]:
        if payload.public_email_consent is not True:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Public maintainer email consent is required before requesting a verification code",
            )
        try:
            normalized = normalize_email(payload.email)
        except GatewayValidationError as exc:
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from exc

        if cfg.otp_cooldown_seconds > 0:
            now_mono = time.monotonic()
            with otp_cooldown_lock:
                last_sent = otp_last_sent.get(normalized)
                if last_sent is not None:
                    remaining = cfg.otp_cooldown_seconds - (now_mono - last_sent)
                    if remaining > 0:
                        wait = max(1, math.ceil(remaining))
                        raise HTTPException(
                            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                            detail=f"OTP send cooldown active; retry after {wait}s",
                            headers={"Retry-After": str(wait)},
                        )

        otp_code = f"{secrets.randbelow(1_000_000):06d}"
        try:
            send_otp_email(
                settings=cfg,
                to_email=normalized,
                otp_code=otp_code,
                ttl_seconds=cfg.otp_ttl_seconds,
            )
        except MailerDeliveryError as exc:
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail="Verification email delivery failed",
            ) from exc

        if cfg.otp_cooldown_seconds > 0:
            with otp_cooldown_lock:
                otp_last_sent[normalized] = time.monotonic()

        challenge_token = issue_otp_challenge(
            email=normalized,
            otp_code=otp_code,
            hmac_secret=cfg.market_hmac_secret,
            ttl_seconds=cfg.otp_ttl_seconds,
        )
        return {
            "challenge_token": challenge_token,
            "expires_in": cfg.otp_ttl_seconds,
        }

    @app.post("/v1/otp/verify")
    def verify_otp(payload: OtpVerifyBody) -> dict[str, Any]:
        try:
            normalized = normalize_email(payload.email)
        except GatewayValidationError as exc:
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from exc

        try:
            verify_otp_challenge(
                payload.challenge_token,
                email=normalized,
                otp_code=payload.otp_code,
                hmac_secret=cfg.market_hmac_secret,
            )
        except GatewayValidationError as exc:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=str(exc)) from exc

        sub_token = issue_submission_token(
            email=normalized,
            hmac_secret=cfg.market_hmac_secret,
            ttl_seconds=cfg.submission_token_ttl_seconds,
        )
        return {
            "submission_token": sub_token,
            "expires_in": cfg.submission_token_ttl_seconds,
        }

    def _require_submission_claims(authorization: str | None) -> dict[str, Any]:
        token = _extract_bearer_token(authorization)
        try:
            return verify_submission_token(token, hmac_secret=cfg.market_hmac_secret)
        except GatewayValidationError as exc:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=str(exc)) from exc

    def _resolve_notification_recipient(
        submission: Mapping[str, Any], *, timeout: float | None = None
    ) -> str:
        publisher = str(submission["publisher"])
        try:
            publishers_doc = gh.fetch_publishers_registry(timeout=timeout)
        except (GitHubGatewayError, GatewayValidationError) as exc:
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail=f"Failed to resolve current maintainer email from registry: {exc}",
            ) from exc
        pub_entry = publishers_doc["publishers"].get(publisher)
        if isinstance(pub_entry, Mapping):
            raw_email = pub_entry.get("email")
            if isinstance(raw_email, str) and raw_email.strip():
                return normalize_email(raw_email)
        return normalize_email(str(submission["maintainer_email"]))

    def _matches_pr_check_workflow(wf: Mapping[str, Any]) -> bool:
        target = cfg.market_pr_check_workflow
        wf_name = str(wf.get("name") or "").strip()
        wf_path = str(wf.get("path") or "").strip()
        if wf_name == target or wf_path == target:
            return True
        return target == "Market PR Check" and wf_path == ".github/workflows/pr-check.yml"

    @app.post("/v1/submissions", status_code=status.HTTP_201_CREATED)
    async def submit_artifact(
        response: Response,
        kind: Annotated[str, Form()],
        file: Annotated[UploadFile, File()],
        authorization: Annotated[str | None, Header()] = None,
        revision: Annotated[int | None, Form()] = None,
        name_zh_cn: Annotated[str | None, Form()] = None,
        name_en_us: Annotated[str | None, Form()] = None,
        description: Annotated[str | None, Form()] = None,
        license: Annotated[str | None, Form()] = None,
        compatibility_json: Annotated[str | None, Form()] = None,
        readme_markdown: Annotated[str | None, Form()] = None,
        notes: Annotated[str | None, Form()] = None,
    ) -> dict[str, Any]:
        claims = _require_submission_claims(authorization)
        submitter_email = normalize_email(str(claims["email"]))

        if kind != "device_model" and kind not in PLUGIN_KINDS:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=f"Unsupported artifact kind: {kind!r}",
            )

        raw_bytes = await file.read()
        if not raw_bytes:
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Empty upload file")
        if len(raw_bytes) > cfg.max_upload_bytes:
            raise HTTPException(
                status_code=413,
                detail=f"Upload exceeds MAX_UPLOAD_BYTES ({cfg.max_upload_bytes})",
            )
        sha256 = hashlib.sha256(raw_bytes).hexdigest()

        compat_override: dict[str, str] | None = None
        if compatibility_json is not None and compatibility_json.strip():
            compat_override = _validate_compat_override(compatibility_json)

        files_to_commit: dict[str, bytes] = {}
        with tempfile.TemporaryDirectory(prefix="pies-gw-preflight-") as tmp_dir:
            tmp_root = Path(tmp_dir)
            if kind == "device_model":
                zip_path = tmp_root / "submission.device.zip"
                zip_path.write_bytes(raw_bytes)
                _check_zip_bounds(
                    zip_path,
                    max_expanded_bytes=min(cfg.max_upload_bytes * 4, MAX_DEVICE_ZIP_UNCOMPRESSED_BYTES),
                    max_entries=MAX_DEVICE_ZIP_ENTRIES,
                    count_dirs=False,
                )
                try:
                    dev_pkg = validate_device_zip_preflight(zip_path, allow_user_namespace=False)
                except GatewayValidationError as exc:
                    msg = str(exc).lower()
                    if "forbidden in public market" in msg or "reserved" in msg:
                        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
                    raise HTTPException(
                        status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                        detail=str(exc),
                    ) from exc

                meta_raw = dev_pkg.meta_raw or {}
                meta_rev = meta_raw.get("revision")
                if revision is None or isinstance(revision, bool) or revision < 1:
                    if isinstance(meta_rev, int) and not isinstance(meta_rev, bool) and meta_rev >= 1:
                        resolved_rev = meta_rev
                    else:
                        raise HTTPException(
                            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                            detail="device_model submission requires integer revision >= 1",
                        )
                else:
                    if meta_rev is not None and meta_rev != revision:
                        raise HTTPException(
                            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                            detail=(
                                f"Submitted revision {revision} conflicts with "
                                f"meta.yaml revision {meta_rev}"
                            ),
                        )
                    resolved_rev = revision

                artifact_id = dev_pkg.artifact_id
                parsed_id = _reject_reserved_or_user_id(artifact_id, kind)
                publisher = parsed_id.publisher
                if meta_raw.get("publisher") is not None and meta_raw.get("publisher") != publisher:
                    raise HTTPException(
                        status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                        detail=(
                            f"meta.yaml publisher {meta_raw.get('publisher')!r} "
                            f"conflicts with {publisher!r}"
                        ),
                    )
                meta_license = str(meta_raw.get("license") or "").strip()
                if (
                    license is not None
                    and license.strip()
                    and meta_license
                    and license.strip() != meta_license
                ):
                    raise HTTPException(
                        status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                        detail=(
                            f"Submitted license {license.strip()!r} conflicts with "
                            f"meta.yaml license {meta_license!r}"
                        ),
                    )

                ver_label = f"r{resolved_rev}"
                package_filename = f"{artifact_id}-{ver_label}.device.zip"
                names_map = _device_localized_names(dev_pkg.device_doc["device"]["names"])
                if isinstance(meta_raw.get("name"), Mapping):
                    for k, v in meta_raw["name"].items():
                        if k in ("zh_cn", "en_us") and isinstance(v, str) and v.strip():
                            names_map[k] = v.strip()
                if name_zh_cn and name_zh_cn.strip():
                    names_map["zh_cn"] = name_zh_cn.strip()
                if name_en_us and name_en_us.strip():
                    names_map["en_us"] = name_en_us.strip()
                desc_text = (
                    (description or "").strip()
                    or str(meta_raw.get("description") or "").strip()
                    or f"Device model {artifact_id}"
                )
                lic_text = (license or "").strip() or meta_license or "MPL-2.0"
                meta_compat = (
                    validate_pies_compatibility_map(
                        meta_raw["compatibility"], label="meta.yaml compatibility"
                    )
                    if isinstance(meta_raw.get("compatibility"), Mapping)
                    else None
                )
                compat_map = compat_override or meta_compat or {"pies": f">={app.version},<2.0.0"}
                title_label = names_map.get("en_us") or artifact_id
                meta_doc: dict[str, Any] = {
                    "schema": "ies.market-artifact-meta",
                    "schema_version": "1.0.0",
                    "id": artifact_id,
                    "kind": "device_model",
                    "revision": resolved_rev,
                    "name": names_map,
                    "description": desc_text,
                    "publisher": publisher,
                    "license": lic_text,
                    "compatibility": compat_map,
                    "delisted": False,
                }
                base_dir = f"artifacts/{publisher}/{artifact_id}/{ver_label}"
                files_to_commit[f"{base_dir}/meta.yaml"] = yaml.safe_dump(
                    meta_doc, sort_keys=False, allow_unicode=True
                ).encode("utf-8")
                files_to_commit[f"{base_dir}/{artifact_id}.device.yaml"] = dev_pkg.yaml_bytes
                for doc_name, doc_bytes in dev_pkg.docs.items():
                    files_to_commit[f"{base_dir}/{doc_name}"] = doc_bytes
                if readme_markdown and readme_markdown.strip():
                    files_to_commit[f"{base_dir}/README.md"] = readme_markdown.strip().encode("utf-8")
                elif "README.md" not in dev_pkg.docs:
                    files_to_commit[f"{base_dir}/README.md"] = (
                        f"# {title_label} (`{artifact_id}` {ver_label})\n\n{desc_text}\n"
                    ).encode()
                for asset_rel, asset_bytes in dev_pkg.assets.items():
                    files_to_commit[f"{base_dir}/{asset_rel}"] = asset_bytes
                for data_rel, data_bytes in dev_pkg.bundled_data.items():
                    files_to_commit[f"{base_dir}/{data_rel}"] = data_bytes
                submission_payload: dict[str, Any] = {
                    "schema": MARKET_SUBMISSION_SCHEMA,
                    "schema_version": MARKET_SUBMISSION_VERSION,
                    "artifact_id": artifact_id,
                    "kind": "device_model",
                    "revision": resolved_rev,
                    "publisher": publisher,
                    "maintainer_email": submitter_email,
                    "package_filename": package_filename,
                    "sha256": sha256,
                }
            else:
                if revision is not None:
                    raise HTTPException(
                        status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                        detail="Algorithm plugin submission must not specify revision",
                    )
                zip_path = tmp_root / "submission.algorithm.zip"
                zip_path.write_bytes(raw_bytes)
                _check_zip_bounds(
                    zip_path,
                    max_expanded_bytes=min(cfg.max_upload_bytes * 4, MAX_PLUGIN_ZIP_UNCOMPRESSED_BYTES),
                    max_entries=MAX_PLUGIN_ZIP_ENTRIES,
                    count_dirs=True,
                )
                try:
                    # Strictly read-only preflight: never import or execute plugin code in gateway.
                    manifest, readme_bytes = validate_plugin_zip_preflight(zip_path)
                except GatewayValidationError as exc:
                    msg = str(exc)
                    if "public market" in msg.lower() or "reserved" in msg.lower():
                        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=msg) from exc
                    raise HTTPException(
                        status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                        detail=msg,
                    ) from exc

                if manifest.kind != kind:
                    raise HTTPException(
                        status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                        detail=f"Uploaded plugin.yaml kind {manifest.kind!r} does not match {kind!r}",
                    )
                if license is not None and license.strip() and license.strip() != manifest.license:
                    raise HTTPException(
                        status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                        detail=(
                            f"Submitted license {license.strip()!r} conflicts with plugin.yaml "
                            f"license {manifest.license!r}"
                        ),
                    )
                artifact_id = manifest.plugin_id
                parsed_id = _reject_reserved_or_user_id(artifact_id, kind)
                publisher = parsed_id.publisher
                ver_label = manifest.version
                package_filename = f"{artifact_id}-{ver_label}.algorithm.zip"

                names_map = dict(manifest.name)
                if name_zh_cn and name_zh_cn.strip():
                    names_map["zh_cn"] = name_zh_cn.strip()
                if name_en_us and name_en_us.strip():
                    names_map["en_us"] = name_en_us.strip()
                desc_text = (description or "").strip() or manifest.description
                lic_text = manifest.license
                compat_map = compat_override or dict(manifest.compatibility)

                meta_doc = {
                    "schema": "ies.market-artifact-meta",
                    "schema_version": "1.0.0",
                    "id": artifact_id,
                    "kind": kind,
                    "version": ver_label,
                    "name": names_map,
                    "description": desc_text,
                    "publisher": publisher,
                    "license": lic_text,
                    "compatibility": compat_map,
                    "delisted": False,
                }
                base_dir = f"artifacts/{publisher}/{artifact_id}/{ver_label}"
                files_to_commit[f"{base_dir}/meta.yaml"] = yaml.safe_dump(
                    meta_doc, sort_keys=False, allow_unicode=True
                ).encode("utf-8")
                files_to_commit[f"{base_dir}/{package_filename}"] = raw_bytes
                if readme_markdown and readme_markdown.strip():
                    files_to_commit[f"{base_dir}/README.md"] = readme_markdown.strip().encode("utf-8")
                elif readme_bytes is not None:
                    files_to_commit[f"{base_dir}/README.md"] = readme_bytes

                submission_payload = {
                    "schema": MARKET_SUBMISSION_SCHEMA,
                    "schema_version": MARKET_SUBMISSION_VERSION,
                    "artifact_id": artifact_id,
                    "kind": kind,
                    "version": ver_label,
                    "publisher": publisher,
                    "maintainer_email": submitter_email,
                    "package_filename": package_filename,
                    "sha256": sha256,
                }

        if notes and notes.strip():
            submission_payload["notes"] = notes.strip()

        try:
            validated_submission = validate_market_submission(submission_payload)
        except GatewayValidationError as exc:
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from exc

        try:
            publishers_doc = gh.fetch_publishers_registry()
            version_published = gh.version_exists_on_base(base_dir)
            open_prs = gh.list_open_submission_prs()
        except (GitHubGatewayError, GatewayValidationError) as exc:
            raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc

        if version_published:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=(
                    f"Version {ver_label!r} of {artifact_id!r} already exists on "
                    f"{cfg.market_base_branch}; please bump revision or version"
                ),
            )

        existing_pub = publishers_doc["publishers"].get(publisher)
        if existing_pub is not None and existing_pub.get("status") != "active":
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Publisher {publisher!r} is suspended and cannot submit artifacts",
            )

        matching_open_pr = next(
            (
                pr
                for pr in open_prs
                if pr.submission["artifact_id"] == artifact_id
                and submission_version_label(pr.submission) == ver_label
            ),
            None,
        )

        if existing_pub is not None:
            authority_email = normalize_email(str(existing_pub["email"]))
            if not hmac.compare_digest(authority_email, submitter_email):
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail=f"Publisher namespace {publisher!r} is owned by another maintainer",
                )
        else:
            same_pub_open_prs = [pr for pr in open_prs if pr.submission["publisher"] == publisher]
            if same_pub_open_prs:
                for pending_pr in same_pub_open_prs:
                    pending_email = normalize_email(str(pending_pr.submission["maintainer_email"]))
                    if not hmac.compare_digest(pending_email, submitter_email):
                        raise HTTPException(
                            status_code=status.HTTP_403_FORBIDDEN,
                            detail=(
                                f"Publisher namespace {publisher!r} already has an open registration "
                                f"PR (#{pending_pr.pr_number}) owned by another maintainer"
                            ),
                        )
                if matching_open_pr is None:
                    first_pr = same_pub_open_prs[0]
                    raise HTTPException(
                        status_code=status.HTTP_409_CONFLICT,
                        detail=(
                            f"Initial registration PR (#{first_pr.pr_number}) for publisher "
                            f"{publisher!r} is still open; please wait until it is merged before "
                            "submitting other artifacts"
                        ),
                    )
            updated_publishers = dict(publishers_doc["publishers"])
            updated_publishers[publisher] = {
                "email": submitter_email,
                "created_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "status": "active",
            }
            new_pub_doc = validate_publishers_registry(
                {
                    "schema": PUBLISHERS_SCHEMA,
                    "schema_version": PUBLISHERS_VERSION,
                    "publishers": updated_publishers,
                }
            )
            files_to_commit["publishers.yaml"] = yaml.safe_dump(
                new_pub_doc, sort_keys=False, allow_unicode=True
            ).encode("utf-8")

        if matching_open_pr is not None:
            try:
                pr_result = gh.update_submission_pr(
                    pr_number=matching_open_pr.pr_number,
                    branch_name=matching_open_pr.branch,
                    base_dir=base_dir,
                    files=files_to_commit,
                    submission_metadata=validated_submission,
                    commit_message=f"market: update {artifact_id} {ver_label}",
                )
            except SubmissionConflictError as exc:
                raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
            except GitHubGatewayError as exc:
                raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc

            response.status_code = status.HTTP_200_OK
            return {
                "updated": True,
                "duplicate": False,
                "pr_number": pr_result.pr_number,
                "pr_url": pr_result.pr_url,
                "branch": pr_result.branch,
                "artifact_id": artifact_id,
                "publisher": publisher,
                "sha256": sha256,
            }

        try:
            closed_pr = gh.find_closed_submission_pr(artifact_id, ver_label)
        except GitHubGatewayError as exc:
            raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc

        if closed_pr is not None and existing_pub is None:
            prev_email = normalize_email(str(closed_pr.submission["maintainer_email"]))
            if not hmac.compare_digest(prev_email, submitter_email):
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail=(
                        f"Closed submission PR (#{closed_pr.pr_number}) for {artifact_id!r} "
                        f"({ver_label}) belongs to another maintainer"
                    ),
                )

        branch_name = f"submit/{artifact_id}-{ver_label}"
        if closed_pr is not None:
            try:
                if gh.branch_exists(branch_name):
                    candidate = f"{branch_name}-resubmit-{closed_pr.pr_number}"
                    if gh.branch_exists(candidate):
                        candidate = f"{candidate}-{secrets.token_hex(2)}"
                    branch_name = candidate
            except GitHubGatewayError as exc:
                raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc

        try:
            pr_result = gh.create_submission_pr(
                branch_name=branch_name,
                files=files_to_commit,
                submission_metadata=validated_submission,
                pr_title=f"market: submit {artifact_id} ({ver_label})",
                commit_message=f"market: submit {artifact_id} {ver_label}",
            )
        except SubmissionConflictError as exc:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
        except GitHubGatewayError as exc:
            raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc

        return {
            "updated": False,
            "duplicate": False,
            "pr_number": pr_result.pr_number,
            "pr_url": pr_result.pr_url,
            "branch": pr_result.branch,
            "artifact_id": artifact_id,
            "publisher": publisher,
            "sha256": sha256,
        }

    @app.post("/v1/webhooks/github")
    async def github_webhook(
        request: Request,
        x_github_event: Annotated[str | None, Header(alias="X-GitHub-Event")] = None,
        x_hub_signature_256: Annotated[str | None, Header(alias="X-Hub-Signature-256")] = None,
    ) -> dict[str, Any]:
        if not cfg.github_webhook_secret:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="GitHub webhook secret is not configured",
            )

        raw_body = await request.body()
        if not _verify_github_webhook_signature(
            cfg.github_webhook_secret, raw_body, x_hub_signature_256
        ):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid GitHub webhook signature",
            )

        try:
            payload = json.loads(raw_body.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Invalid JSON webhook payload",
            ) from exc
        if not isinstance(payload, dict):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Webhook payload must be a JSON object",
            )

        repo_obj = payload.get("repository")
        repo_full_name = str(repo_obj.get("full_name") or "") if isinstance(repo_obj, Mapping) else ""
        if repo_full_name and repo_full_name != cfg.market_repo:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Repository {repo_full_name!r} does not match configured MARKET_REPO",
            )

        event = (x_github_event or "").strip().lower()
        if event == "ping":
            return {"ok": True, "event": "ping"}

        if event not in ("workflow_run", "pull_request"):
            return {"ok": True, "ignored": True, "event": event}

        if repo_full_name != cfg.market_repo:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Webhook payload missing matching repository.full_name",
            )

        if event == "workflow_run":
            if payload.get("action") != "completed":
                return {"ok": True, "ignored": "workflow_action_ignored"}
            wf = payload.get("workflow_run")
            if not isinstance(wf, Mapping):
                return {"ok": True, "ignored": "missing_workflow_run"}
            if wf.get("event") != "pull_request":
                return {"ok": True, "ignored": "workflow_event_ignored"}
            if not _matches_pr_check_workflow(wf):
                return {"ok": True, "ignored": "workflow_name_ignored"}
            if wf.get("conclusion") != "failure":
                return {"ok": True, "ignored": "workflow_not_failure"}

            head_sha = str(wf.get("head_sha") or "")
            head_branch = str(wf.get("head_branch") or "") or None
            run_id = wf.get("id")
            run_url = str(wf.get("html_url") or "")
            if not head_sha:
                return {"ok": True, "ignored": "missing_head_sha"}

            deadline = time.monotonic() + cfg.webhook_budget_seconds
            smtp_reserve = 3.5

            def _remaining() -> float:
                return max(0.0, deadline - time.monotonic())

            def _gh_timeout() -> float:
                rem = _remaining()
                if rem <= 0.3:
                    raise HTTPException(
                        status_code=status.HTTP_502_BAD_GATEWAY,
                        detail="Webhook time budget exhausted before GitHub lookup",
                    )
                return min(2.5, rem)

            def _process_workflow_run() -> dict[str, Any]:
                live_pr: dict[str, Any] | None = None
                trusted_pr = None
                raw_prs = wf.get("pull_requests")
                if isinstance(raw_prs, list) and raw_prs:
                    for pr_ref in raw_prs:
                        if not isinstance(pr_ref, Mapping) or "number" not in pr_ref:
                            continue
                        try:
                            candidate_pr = gh.get_pull_request(
                                int(pr_ref["number"]),
                                timeout=_gh_timeout(),
                            )
                        except GitHubGatewayError as exc:
                            raise HTTPException(
                                status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)
                            ) from exc
                        live_pr = candidate_pr
                        trusted_pr = gh.parse_trusted_submission_pr(candidate_pr)
                        if trusted_pr is not None:
                            break
                if live_pr is None:
                    try:
                        live_pr = gh.find_open_pr_by_head_sha(
                            head_sha,
                            branch_name=head_branch,
                            timeout=_gh_timeout(),
                        )
                    except GitHubGatewayError as exc:
                        raise HTTPException(
                            status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)
                        ) from exc
                    if live_pr is not None:
                        trusted_pr = gh.parse_trusted_submission_pr(live_pr)
                if live_pr is None:
                    return {"ok": True, "ignored": "no_matching_pr"}
                if live_pr.get("state") != "open":
                    return {"ok": True, "ignored": "pr_not_open"}
                live_head = live_pr.get("head")
                live_head_sha = (
                    str(live_head.get("sha") or "") if isinstance(live_head, Mapping) else ""
                )
                if live_head_sha != head_sha:
                    return {"ok": True, "ignored": "stale_head_sha"}
                if trusted_pr is None:
                    return {"ok": True, "ignored": "not_submission_pr"}

                submission = trusted_pr.submission
                to_email = _resolve_notification_recipient(submission, timeout=_gh_timeout())
                diag_budget = max(0.0, _remaining() - smtp_reserve)
                diagnostics = (
                    gh.fetch_workflow_failure_diagnostics(int(run_id), budget_seconds=diag_budget)
                    if isinstance(run_id, int) and diag_budget >= 0.4
                    else None
                )
                try:
                    send_ci_failure_email(
                        settings=cfg,
                        to_email=to_email,
                        artifact_id=str(submission["artifact_id"]),
                        ver_label=submission_version_label(submission),
                        pr_number=trusted_pr.pr_number,
                        pr_url=trusted_pr.pr_url,
                        run_url=run_url,
                        failed_jobs=diagnostics.failed_jobs if diagnostics else (),
                        failed_steps=diagnostics.failed_steps if diagnostics else (),
                        diagnostic_lines=diagnostics.diagnostic_lines if diagnostics else (),
                        deadline=deadline,
                    )
                except MailerDeliveryError as exc:
                    raise HTTPException(
                        status_code=status.HTTP_502_BAD_GATEWAY,
                        detail="CI failure notification email delivery failed",
                    ) from exc
                return {
                    "ok": True,
                    "notified": "ci_failure",
                    "pr_number": trusted_pr.pr_number,
                }

            try:
                return await asyncio.wait_for(
                    asyncio.to_thread(_process_workflow_run),
                    timeout=cfg.webhook_budget_seconds,
                )
            except TimeoutError as exc:
                raise HTTPException(
                    status_code=status.HTTP_502_BAD_GATEWAY,
                    detail="Webhook notification exceeded time budget",
                ) from exc

        # event == "pull_request"
        if payload.get("action") != "closed":
            return {"ok": True, "ignored": "pr_action_ignored"}
        pr = payload.get("pull_request")
        if not isinstance(pr, Mapping):
            return {"ok": True, "ignored": "missing_pull_request"}
        trusted_pr = gh.parse_trusted_submission_pr(pr)
        if trusted_pr is None:
            return {"ok": True, "ignored": "not_submission_pr"}

        deadline = time.monotonic() + cfg.webhook_budget_seconds
        smtp_reserve = 3.5

        def _pr_remaining() -> float:
            return max(0.0, deadline - time.monotonic())

        def _pr_gh_timeout() -> float:
            rem = _pr_remaining()
            if rem <= 0.3:
                raise HTTPException(
                    status_code=status.HTTP_502_BAD_GATEWAY,
                    detail="Webhook time budget exhausted before GitHub lookup",
                )
            return min(2.5, rem)

        def _process_pull_request() -> dict[str, Any]:
            submission = trusted_pr.submission
            to_email = _resolve_notification_recipient(submission, timeout=_pr_gh_timeout())
            pr_number = trusted_pr.pr_number
            pr_url = trusted_pr.pr_url
            artifact_id = str(submission["artifact_id"])
            ver_label = submission_version_label(submission)

            if bool(pr.get("merged")):
                try:
                    send_pr_merged_email(
                        settings=cfg,
                        to_email=to_email,
                        artifact_id=artifact_id,
                        ver_label=ver_label,
                        pr_number=pr_number,
                        pr_url=pr_url,
                        market_public_url=cfg.market_public_url,
                        deadline=deadline,
                    )
                except MailerDeliveryError as exc:
                    raise HTTPException(
                        status_code=status.HTTP_502_BAD_GATEWAY,
                        detail="PR merge notification email delivery failed",
                    ) from exc
                return {"ok": True, "notified": "pr_merged", "pr_number": pr_number}

            feedback_budget = max(0.0, _pr_remaining() - smtp_reserve)
            feedback_summary = (
                gh.fetch_pr_feedback_summary(pr_number, budget_seconds=feedback_budget)
                if feedback_budget >= 0.4
                else None
            )
            try:
                send_pr_closed_email(
                    settings=cfg,
                    to_email=to_email,
                    artifact_id=artifact_id,
                    ver_label=ver_label,
                    pr_number=pr_number,
                    pr_url=pr_url,
                    feedback_summary=feedback_summary,
                    deadline=deadline,
                )
            except MailerDeliveryError as exc:
                raise HTTPException(
                    status_code=status.HTTP_502_BAD_GATEWAY,
                    detail="PR close notification email delivery failed",
                ) from exc
            return {"ok": True, "notified": "pr_closed", "pr_number": pr_number}

        try:
            return await asyncio.wait_for(
                asyncio.to_thread(_process_pull_request),
                timeout=cfg.webhook_budget_seconds,
            )
        except TimeoutError as exc:
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail="Webhook notification exceeded time budget",
            ) from exc

    return app


def main() -> None:
    uvicorn.run("pies_market_gateway.app:create_app", factory=True, host="0.0.0.0", port=8020)
