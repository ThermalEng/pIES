"""Lightweight OCI Distribution v2 anonymous Registry Label inspector.

Queries ``<image_prefix>/pies-backend:latest`` manifest + config blob labels (< 5 KB total,
zero layer downloads) to detect newly published releases directly from the user's configured
Docker registry. Silently degrades when offline or when the registry is unreachable.
"""

from __future__ import annotations

import platform
import re
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlencode

import httpx

_MANIFEST_ACCEPT = ", ".join(
    (
        "application/vnd.oci.image.index.v1+json",
        "application/vnd.docker.distribution.manifest.list.v2+json",
        "application/vnd.oci.image.manifest.v1+json",
        "application/vnd.docker.distribution.manifest.v2+json",
    )
)
_WWW_AUTH_PARAM_RE = re.compile(r'([a-zA-Z_]+)="([^"]*)"')
_CACHE_TTL_SECONDS = 12 * 3600
_ERROR_CACHE_TTL_SECONDS = 300
_REQUEST_TIMEOUT_SECONDS = 5.0


@dataclass(frozen=True, slots=True)
class RegistryImageMeta:
    """OCI labels extracted from ``<image_prefix>/pies-backend:latest``."""

    image_prefix: str
    reachable: bool
    version: str | None = None
    release_tag: str | None = None
    created_at: str | None = None
    compose_schema: int | None = None
    min_upgrade_from: str | None = None
    checked_at: str = ""
    error: str | None = None


_CACHE: dict[str, tuple[float, RegistryImageMeta]] = {}


def clear_registry_cache() -> None:
    """Clear in-memory registry metadata cache (used by tests and manual refresh)."""
    _CACHE.clear()


def _utc_now_iso() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _host_arch() -> str:
    machine = platform.machine().lower()
    if machine in ("aarch64", "arm64"):
        return "arm64"
    return "amd64"


def parse_image_prefix(image_prefix: str) -> tuple[str, str]:
    """Split ``<registry>/<namespace>`` into ``(registry_host, repository_path)`` for pies-backend."""
    cleaned = image_prefix.strip().strip("/")
    parts = cleaned.split("/", 1)
    if len(parts) == 1:
        return ("registry-1.docker.io", f"{parts[0]}/pies-backend")
    host, namespace = parts[0], parts[1]
    if host in ("docker.io", "index.docker.io"):
        host = "registry-1.docker.io"
    return (host, f"{namespace}/pies-backend")


def _parse_bearer_challenge(header_val: str) -> tuple[str, dict[str, str]] | None:
    if not header_val.lower().startswith("bearer "):
        return None
    params = dict(_WWW_AUTH_PARAM_RE.findall(header_val))
    realm = params.pop("realm", "")
    if not realm:
        return None
    return (realm, params)


def _fetch_bearer_token(client: httpx.Client, challenge_header: str) -> str | None:
    parsed = _parse_bearer_challenge(challenge_header)
    if parsed is None:
        return None
    realm, params = parsed
    query = urlencode(params)
    token_url = f"{realm}?{query}" if query else realm
    resp = client.get(token_url)
    if resp.status_code != 200:
        return None
    body = resp.json()
    token = body.get("token") or body.get("access_token")
    return str(token) if token else None


def _registry_get(
    client: httpx.Client,
    url: str,
    *,
    headers: dict[str, str],
    token_holder: dict[str, str],
) -> httpx.Response:
    req_headers = dict(headers)
    if token_holder.get("token"):
        req_headers["Authorization"] = f"Bearer {token_holder['token']}"
    resp = client.get(url, headers=req_headers)
    if resp.status_code == 401:
        www_auth = resp.headers.get("www-authenticate", "")
        new_token = _fetch_bearer_token(client, www_auth)
        if new_token:
            token_holder["token"] = new_token
            req_headers["Authorization"] = f"Bearer {new_token}"
            resp = client.get(url, headers=req_headers)
    return resp


def _select_platform_manifest_digest(manifests: list[dict[str, Any]], arch: str) -> str | None:
    for item in manifests:
        plat = item.get("platform") or {}
        if plat.get("os") == "linux" and plat.get("architecture") == arch:
            digest = item.get("digest")
            if isinstance(digest, str) and digest:
                return digest
    for item in manifests:
        plat = item.get("platform") or {}
        if plat.get("os") == "linux" and plat.get("architecture") != "unknown":
            digest = item.get("digest")
            if isinstance(digest, str) and digest:
                return digest
    return None


def fetch_latest_backend_meta(
    image_prefix: str,
    *,
    force_refresh: bool = False,
    http_client: httpx.Client | None = None,
) -> RegistryImageMeta:
    """Query ``<image_prefix>/pies-backend:latest`` OCI config labels with 12h TTL cache."""
    normalized = image_prefix.strip().rstrip("/")
    now_mono = time.monotonic()
    if not force_refresh and normalized in _CACHE:
        cached_at, cached_meta = _CACHE[normalized]
        ttl = _CACHE_TTL_SECONDS if cached_meta.reachable else _ERROR_CACHE_TTL_SECONDS
        if (now_mono - cached_at) < ttl:
            return cached_meta

    checked_at = _utc_now_iso()
    if not normalized:
        return RegistryImageMeta(
            image_prefix=normalized,
            reachable=False,
            checked_at=checked_at,
            error="image_prefix is empty",
        )

    host, repo = parse_image_prefix(normalized)
    base_url = f"https://{host}/v2/{repo}"
    token_holder: dict[str, str] = {}

    close_client = http_client is None
    client = http_client or httpx.Client(
        timeout=_REQUEST_TIMEOUT_SECONDS,
        follow_redirects=True,
    )
    try:
        manifest_resp = _registry_get(
            client,
            f"{base_url}/manifests/latest",
            headers={"Accept": _MANIFEST_ACCEPT},
            token_holder=token_holder,
        )
        if manifest_resp.status_code != 200:
            meta = RegistryImageMeta(
                image_prefix=normalized,
                reachable=False,
                checked_at=checked_at,
                error=f"manifest HTTP {manifest_resp.status_code}",
            )
            _CACHE[normalized] = (now_mono, meta)
            return meta

        manifest_data = manifest_resp.json()
        # Resolve multi-arch OCI Image Index / Docker Manifest List
        if isinstance(manifest_data.get("manifests"), list):
            digest = _select_platform_manifest_digest(manifest_data["manifests"], _host_arch())
            if not digest:
                meta = RegistryImageMeta(
                    image_prefix=normalized,
                    reachable=False,
                    checked_at=checked_at,
                    error="no compatible linux manifest in index",
                )
                _CACHE[normalized] = (now_mono, meta)
                return meta
            manifest_resp = _registry_get(
                client,
                f"{base_url}/manifests/{digest}",
                headers={"Accept": _MANIFEST_ACCEPT},
                token_holder=token_holder,
            )
            if manifest_resp.status_code != 200:
                meta = RegistryImageMeta(
                    image_prefix=normalized,
                    reachable=False,
                    checked_at=checked_at,
                    error=f"platform manifest HTTP {manifest_resp.status_code}",
                )
                _CACHE[normalized] = (now_mono, meta)
                return meta
            manifest_data = manifest_resp.json()

        config_digest = (manifest_data.get("config") or {}).get("digest")
        if not isinstance(config_digest, str) or not config_digest:
            meta = RegistryImageMeta(
                image_prefix=normalized,
                reachable=False,
                checked_at=checked_at,
                error="manifest missing config digest",
            )
            _CACHE[normalized] = (now_mono, meta)
            return meta

        blob_resp = _registry_get(
            client,
            f"{base_url}/blobs/{config_digest}",
            headers={"Accept": "application/vnd.oci.image.config.v1+json, application/json"},
            token_holder=token_holder,
        )
        if blob_resp.status_code != 200:
            meta = RegistryImageMeta(
                image_prefix=normalized,
                reachable=False,
                checked_at=checked_at,
                error=f"config blob HTTP {blob_resp.status_code}",
            )
            _CACHE[normalized] = (now_mono, meta)
            return meta

        config_data = blob_resp.json()
        labels = (config_data.get("config") or {}).get("Labels") or {}
        raw_version = (labels.get("org.opencontainers.image.version") or "").strip() or None
        raw_tag = (labels.get("fun.maopao.pies.release-tag") or "").strip() or None
        if raw_tag is None and raw_version:
            raw_tag = f"v{raw_version.lstrip('v')}"
        if raw_version is None and raw_tag:
            raw_version = raw_tag.lstrip("v")
        raw_created = (labels.get("org.opencontainers.image.created") or "").strip() or None
        raw_schema = (labels.get("fun.maopao.pies.compose-schema") or "").strip()
        compose_schema = int(raw_schema) if raw_schema.isdigit() else 1
        min_upgrade_from = (labels.get("fun.maopao.pies.min-upgrade-from") or "").strip() or None

        meta = RegistryImageMeta(
            image_prefix=normalized,
            reachable=True,
            version=raw_version,
            release_tag=raw_tag,
            created_at=raw_created,
            compose_schema=compose_schema,
            min_upgrade_from=min_upgrade_from,
            checked_at=checked_at,
        )
        _CACHE[normalized] = (now_mono, meta)
        return meta
    except Exception as exc:
        meta = RegistryImageMeta(
            image_prefix=normalized,
            reachable=False,
            checked_at=checked_at,
            error=str(exc),
        )
        _CACHE[normalized] = (now_mono, meta)
        return meta
    finally:
        if close_client:
            client.close()
