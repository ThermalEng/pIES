"""生态应用层共享校验与序列化辅助（非公开实现细节，由 __init__ 选择性重导出）。"""

from __future__ import annotations

import hashlib
import re
import xml.etree.ElementTree as ET
from collections.abc import Mapping, Sequence
from pathlib import PurePosixPath
from typing import Any
from urllib.parse import urlsplit

from contracts import public_format
from sqlalchemy.orm import Session

from iesplan import identity as identity_domain
from iesplan.core.errors import ForbiddenError
from iesplan.core.namespace import is_valid_namespace, is_valid_slug
from iesplan.ecosystem import (
    ARTIFACT_KINDS,
    EcosystemSettingsRecord,
    EcosystemValidationError,
    LocalArtifactRecord,
    MemberArtifactInstallRecord,
)

_KIND_TO_TYPE_SEGMENT: dict[str, str] = {
    "device_model": "device",
    "data_generator": "data_generator",
    "generator": "generator",
    "solver": "solver",
    "evaluator": "evaluator",
    "algorithm": "algorithm",
}
_RESERVED_PUBLISHERS: frozenset[str] = frozenset({"ies", "user", "admin", "system", "official"})
_SEGMENT_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
_SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")

MAX_DOC_BYTES = public_format.MAX_ARTIFACT_DOC_BYTES
MAX_MEDIA_FILES = public_format.MAX_ARTIFACT_MEDIA_FILES
MAX_MEDIA_FILE_BYTES = public_format.MAX_ARTIFACT_MEDIA_FILE_BYTES
ALLOWED_MEDIA_TYPES: dict[str, str] = {
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
}
_DOC_FILE_KEY_MAP: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("readme_en", ("README.md", "readme.md")),
    ("readme_zh", ("README.zh-CN.md",)),
    ("changelog_en", ("CHANGELOG.md",)),
    ("changelog_zh", ("CHANGELOG.zh-CN.md",)),
)
_SVG_PRE_PARSE_RE = re.compile(r"<!\s*(?:DOCTYPE|ENTITY)\b", re.IGNORECASE)
_SVG_UNSAFE_URI_RE = re.compile(r"(?:javascript:|data\s*:\s*text/html)", re.IGNORECASE)
_SVG_FORBIDDEN_TAGS = frozenset({"script", "foreignobject"})


def validate_safe_svg(raw_bytes: bytes, *, label: str = "svg") -> None:
    """校验 SVG 为良构 UTF-8 XML 矢量图，禁止脚本、事件处理器、foreignObject 与实体扩展。"""
    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise EcosystemValidationError(f"{label} 非合法 UTF-8 SVG: {exc}") from exc
    if _SVG_PRE_PARSE_RE.search(text):
        raise EcosystemValidationError(
            f"{label} 包含禁止的 SVG 脚本或活跃元素",
            code="ECO-SVG-UNSAFE",
            params={"path": label},
        )
    try:
        root = ET.fromstring(text)
    except ET.ParseError as exc:
        raise EcosystemValidationError(f"{label} SVG XML 解析失败: {exc}") from exc
    tag = root.tag.rsplit("}", 1)[-1].lower()
    if tag != "svg":
        raise EcosystemValidationError(f"{label} 根节点必须为 <svg> (实际为 {tag!r})")
    for elem in root.iter():
        local_tag = elem.tag.rsplit("}", 1)[-1].lower()
        if local_tag in _SVG_FORBIDDEN_TAGS:
            raise EcosystemValidationError(
                f"{label} 包含禁止的 SVG 脚本或活跃元素",
                code="ECO-SVG-UNSAFE",
                params={"path": label, "tag": local_tag},
            )
        for attr_name, attr_val in elem.attrib.items():
            local_attr = attr_name.rsplit("}", 1)[-1].lower()
            if local_attr.startswith("on"):
                raise EcosystemValidationError(
                    f"{label} 包含禁止的 SVG 脚本或活跃元素",
                    code="ECO-SVG-UNSAFE",
                    params={"path": label, "attr": local_attr},
                )
            cleaned_val = re.sub(r"[\s\x00-\x1f]+", "", attr_val)
            if _SVG_UNSAFE_URI_RE.search(cleaned_val):
                raise EcosystemValidationError(
                    f"{label} 包含禁止的 SVG 脚本或活跃元素",
                    code="ECO-SVG-UNSAFE",
                    params={"path": label, "attr": local_attr},
                )


def normalize_media_path(raw: str) -> tuple[str, str]:
    """校验并规范化 assets/ 下媒体文件相对路径与 MIME 类型。"""
    if not isinstance(raw, str) or not raw.strip() or "\\" in raw:
        raise EcosystemValidationError(f"媒体文件路径非法: {raw!r}")
    p = PurePosixPath(raw)
    if p.is_absolute() or any(part in ("", ".", "..") for part in p.parts):
        raise EcosystemValidationError(f"媒体文件路径禁止越界: {raw!r}")
    norm = p.as_posix()
    if not norm.startswith("assets/"):
        raise EcosystemValidationError(f"媒体文件须位于 assets/ 目录下: {norm!r}")
    media_type = ALLOWED_MEDIA_TYPES.get(p.suffix.lower())
    if media_type is None:
        raise EcosystemValidationError(f"不支持的媒体文件扩展名: {norm!r}")
    return norm, media_type


def default_media_caption(asset_path: str) -> dict[str, str]:
    stem = PurePosixPath(asset_path).stem.lower()
    if stem == "overview":
        return {"zh_cn": "结构与原理示意图", "en_us": "Overview Diagram"}
    readable = PurePosixPath(asset_path).stem.replace("_", " ").replace("-", " ").strip() or asset_path
    return {"zh_cn": f"配图：{readable}", "en_us": f"Illustration: {readable}"}


def validate_media_bytes(asset_path: str, raw_bytes: bytes) -> tuple[str, str]:
    norm, media_type = normalize_media_path(asset_path)
    if not raw_bytes or len(raw_bytes) > MAX_MEDIA_FILE_BYTES:
        raise EcosystemValidationError(
            f"媒体文件 {norm!r} 体积须在 1..{MAX_MEDIA_FILE_BYTES} 字节内",
            params={"path": norm},
        )
    if media_type == "image/svg+xml":
        validate_safe_svg(raw_bytes, label=norm)
    return norm, media_type


def extract_docs_and_media_from_files(
    files: Mapping[str, bytes],
) -> tuple[dict[str, str], list[dict[str, Any]]]:
    """从插件归档文件映射中提取并校验可选中英文文档与 assets/* 配图清单。"""
    docs: dict[str, str] = {}
    for key, candidates in _DOC_FILE_KEY_MAP:
        for cand in candidates:
            raw = files.get(cand)
            if raw is None:
                continue
            if len(raw) > MAX_DOC_BYTES:
                raise EcosystemValidationError(f"文档 {cand!r} 超出 {MAX_DOC_BYTES} 字节限制")
            try:
                text = raw.decode("utf-8")
            except UnicodeDecodeError as exc:
                raise EcosystemValidationError(f"文档 {cand!r} 非合法 UTF-8 文本: {exc}") from exc
            docs[key] = text
            break

    media: list[dict[str, Any]] = []
    for rel in sorted(files):
        if not rel.startswith("assets/"):
            continue
        if len(media) >= MAX_MEDIA_FILES:
            raise EcosystemValidationError(f"assets/ 下配图数量超出上限 ({MAX_MEDIA_FILES})")
        raw = files[rel]
        norm, media_type = validate_media_bytes(rel, raw)
        media.append(
            {
                "path": norm,
                "media_type": media_type,
                "size_bytes": len(raw),
                "caption": default_media_caption(norm),
            }
        )
    return docs, media


def store_artifact_media_objects(
    db: Session,
    artifact_id: int,
    media_files: Sequence[tuple[str, bytes, str, Mapping[str, str] | None]],
) -> list[dict[str, Any]]:
    """校验证件安全后将配图写入对象存储并挂载为制品媒体对象引用。"""
    from iesplan.storage import attach, put_object

    if len(media_files) > MAX_MEDIA_FILES:
        raise EcosystemValidationError(f"配图数量超出上限 ({MAX_MEDIA_FILES})")
    out: list[dict[str, Any]] = []
    for raw_path, raw_bytes, _declared_mt, caption in media_files:
        norm, media_type = validate_media_bytes(raw_path, raw_bytes)
        stored = put_object(db, raw_bytes, media_type, "ecosystem_artifact_media")
        attach(
            db,
            stored.id,
            "local_artifact",
            artifact_id,
            ref_entity_type="local_artifacts",
            purpose="生态制品配图",
        )
        out.append(
            {
                "path": norm,
                "object_id": stored.oid,
                "media_type": media_type,
                "size_bytes": len(raw_bytes),
                "caption": dict(caption) if isinstance(caption, Mapping) else default_media_caption(norm),
            }
        )
    return out


def is_admin_user(db: Session, user_id: int) -> bool:
    """检查用户是否拥有全局 admin 角色。"""
    return "admin" in identity_domain.user_roles(db, user_id)


def require_admin(db: Session, user_id: int) -> None:
    """要求全局 admin 角色；非管理员统一抛 403 ForbiddenError。"""
    if not is_admin_user(db, user_id):
        raise ForbiddenError("仅系统管理员可执行该生态管理操作")


def validate_single_http_url(
    raw: str | None,
    *,
    field_name: str,
) -> str | None:
    """校验单个 HTTP(S) URL；空串归一化为 None，禁止空白或控制字符。"""
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise EcosystemValidationError(f"{field_name} 须为字符串或 null", params={"field": field_name})
    if raw == "" or raw.strip() == "":
        return None
    if raw != raw.strip() or any(ch.isspace() or ord(ch) < 32 for ch in raw):
        raise EcosystemValidationError(
            f"{field_name} 不允许包含空白或控制字符",
            params={"field": field_name},
        )
    parsed = urlsplit(raw)
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
        raise EcosystemValidationError(
            f"{field_name} 须为合法 http:// 或 https:// URL",
            params={"field": field_name},
        )
    return raw


def verify_external_sha256(
    raw_bytes: bytes,
    expected_sha256: str | None,
    *,
    required: bool = False,
) -> None:
    """外部入口三分核对：市场远端下载(required=True)强制核对，离线入口可选核对，入库后永不保存/重算。"""
    if expected_sha256 is None or (isinstance(expected_sha256, str) and not expected_sha256.strip()):
        if required:
            raise EcosystemValidationError(
                "远端市场下载制品缺少必需的权威 sha256 摘要",
                code="ECO-SHA256-REQUIRED",
            )
        return
    if not isinstance(expected_sha256, str):
        raise EcosystemValidationError(
            "提供的 expected_sha256 不是合法 64 位十六进制摘要",
            code="ECO-SHA256-INVALID",
            params={"expected_sha256": str(expected_sha256)},
        )
    candidate = expected_sha256.strip().lower()
    if not _SHA256_RE.fullmatch(candidate):
        raise EcosystemValidationError(
            "提供的 expected_sha256 不是合法 64 位十六进制摘要",
            code="ECO-SHA256-INVALID",
            params={"expected_sha256": expected_sha256},
        )
    actual = hashlib.sha256(raw_bytes).hexdigest().lower()
    if actual != candidate:
        raise EcosystemValidationError(
            "外部制品字节与提供的 expected_sha256 不一致",
            code="ECO-SHA256-MISMATCH",
            params={"expected": candidate, "actual": actual},
        )


def validate_artifact_stable_id(stable_id: str, *, expected_kind: str) -> None:
    """校验稳定标识遵循 ies.<type>.<slug> / <publisher>.<type>.<slug> / user.<ns>.<type>.<slug>。"""
    if expected_kind not in ARTIFACT_KINDS:
        raise EcosystemValidationError(
            f"不支持的制品类型: {expected_kind!r}", params={"kind": expected_kind}
        )
    if not isinstance(stable_id, str) or not stable_id:
        raise EcosystemValidationError("制品稳定 ID 不能为空")
    expected_type = _KIND_TO_TYPE_SEGMENT[expected_kind]
    parts = stable_id.split(".")
    if len(parts) == 4 and parts[0] == "user":
        _, pub_ns, art_type, slug = parts
        if not is_valid_namespace(pub_ns):
            raise EcosystemValidationError(
                f"个人命名空间须为 12 位小写 Crockford Base32: {pub_ns!r}",
                params={"stable_id": stable_id},
            )
    elif len(parts) == 3:
        prefix, art_type, slug = parts
        if not _SEGMENT_RE.fullmatch(prefix):
            raise EcosystemValidationError(
                f"发布者前缀非法: {prefix!r}", params={"stable_id": stable_id}
            )
        if prefix != "ies" and prefix in _RESERVED_PUBLISHERS:
            raise EcosystemValidationError(
                f"发布者前缀保留不可用: {prefix!r}", params={"stable_id": stable_id}
            )
    else:
        raise EcosystemValidationError(
            f"稳定 ID 格式非法: {stable_id!r}"
            "（须为 ies.<type>.<slug>、<publisher>.<type>.<slug> 或 user.<ns>.<type>.<slug>）",
            params={"stable_id": stable_id},
        )
    if art_type != expected_type:
        raise EcosystemValidationError(
            f"稳定 ID 类型段 {art_type!r} 与制品 kind={expected_kind!r} 不匹配（期望 {expected_type!r}）",
            params={"stable_id": stable_id, "kind": expected_kind},
        )
    if not is_valid_slug(slug):
        raise EcosystemValidationError(
            f"制品 slug 格式非法: {slug!r}", params={"stable_id": stable_id}
        )


def initial_approval_status(
    settings_rec: EcosystemSettingsRecord,
    *,
    is_admin: bool,
    source_origin: str,
) -> str:
    """正交审批判定：公共市场下载与管理员直通审批；非管理员本地/离线按开关决定。"""
    if source_origin == "online_market":
        return "approved"
    if is_admin:
        return "approved"
    if settings_rec.local_upload_requires_approval:
        return "pending"
    return "approved"


def serialize_settings(record: EcosystemSettingsRecord) -> dict[str, Any]:
    return {
        "market_mode": record.market_mode,
        "local_upload_requires_approval": record.local_upload_requires_approval,
        "pip_index_url": record.pip_index_url,
        "market_index_url": record.market_index_url,
        "submission_gateway_url": record.submission_gateway_url,
        "updated_by": record.updated_by,
        "updated_at": record.updated_at,
    }


def serialize_artifact(
    record: LocalArtifactRecord,
    *,
    install: MemberArtifactInstallRecord | None = None,
) -> dict[str, Any]:
    return {
        "id": record.id,
        "kind": record.kind,
        "stable_id": record.stable_id,
        "version": record.version,
        "ref": record.ref,
        "source_origin": record.source_origin,
        "approval_status": record.approval_status,
        "install_status": record.install_status,
        "uploaded_by": record.uploaded_by,
        "approved_by": record.approved_by,
        "approved_at": record.approved_at,
        "object_id": record.object_id,
        "metadata": dict(record.metadata_json),
        "image_ref": record.image_ref,
        "diagnostics": record.diagnostics,
        "installed": install is not None,
        "enabled": install.enabled if install is not None else False,
        "in_palette": install.in_palette if install is not None else False,
        "pinned": install.pinned if install is not None else False,
        "created_at": record.created_at,
        "updated_at": record.updated_at,
    }
