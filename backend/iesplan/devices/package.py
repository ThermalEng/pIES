"""`ies.device-model` 1.9.0 `.device.zip` 原子原型包解包、安全性校验与确定性打包。"""

from __future__ import annotations

import io
import re
import stat
import xml.etree.ElementTree as ET
import zipfile
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from types import MappingProxyType
from typing import Any

from contracts import public_format

from iesplan.core.diagnostics import SEVERITY_ERROR, Diagnostic, make_diag
from iesplan.core.yamlmini import YamlParseError
from iesplan.core.yamlmini import dump as yaml_dump
from iesplan.core.yamlmini import load as yaml_load
from iesplan.devices.contracts2 import DeviceModelDocument, thaw_json, to_dict
from iesplan.devices.parser2 import parse_device_model_v2

MAX_ZIP_ENTRIES = public_format.MAX_DEVICE_ZIP_ENTRIES
MAX_ZIP_UNCOMPRESSED_BYTES = public_format.MAX_DEVICE_ZIP_UNCOMPRESSED_BYTES
MAX_MEDIA_FILES = public_format.MAX_ARTIFACT_MEDIA_FILES
MAX_MEDIA_FILE_BYTES = public_format.MAX_ARTIFACT_MEDIA_FILE_BYTES
_FIXED_ZIP_DT = (1980, 1, 1, 0, 0, 0)

_ALLOWLIST_DOC_NAMES = frozenset(
    {"README.md", "README.zh-CN.md", "CHANGELOG.md", "CHANGELOG.zh-CN.md"}
)
_MEDIA_EXTS = frozenset({".svg", ".png", ".jpg", ".jpeg", ".webp"})
_SVG_PRE_PARSE_RE = re.compile(r"<!\s*(?:DOCTYPE|ENTITY)\b", re.IGNORECASE)
_SVG_UNSAFE_URI_RE = re.compile(r"(?:javascript:|data\s*:\s*text/html)", re.IGNORECASE)
_SVG_FORBIDDEN_TAGS = frozenset({"script", "foreignobject"})


@dataclass(frozen=True, slots=True)
class DevicePackageContents:
    """校验通过后的 `.device.zip` 自包含原型包内存载体。"""

    yaml_filename: str
    raw_yaml: Mapping[str, Any]
    yaml_bytes: bytes
    document: DeviceModelDocument
    meta_raw: Mapping[str, Any] | None = None
    bundled_data: Mapping[str, bytes] = field(default_factory=lambda: MappingProxyType({}))
    docs: Mapping[str, str] = field(default_factory=lambda: MappingProxyType({}))
    media: Mapping[str, bytes] = field(default_factory=lambda: MappingProxyType({}))


def _diag(detail: str, *, file: str, field_name: str | None = None) -> Diagnostic:
    loc: dict[str, Any] = {"object_type": "device-package"}
    if field_name:
        loc["field"] = field_name
    return make_diag(
        "SYS-CFG-001",
        severity=SEVERITY_ERROR,
        blocking=True,
        params={"file": file, "detail": detail},
        location=loc,
    )


def _check_safe_svg(raw_bytes: bytes, *, path: str) -> str | None:
    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        return f"{path}: 非合法 UTF-8 SVG ({exc})"
    if _SVG_PRE_PARSE_RE.search(text):
        return f"{path}: SVG 包含禁止的 DOCTYPE/ENTITY"
    try:
        root = ET.fromstring(text)
    except ET.ParseError as exc:
        return f"{path}: SVG XML 解析失败 ({exc})"
    if root.tag.rsplit("}", 1)[-1].lower() != "svg":
        return f"{path}: SVG 根节点必须为 <svg>"
    for elem in root.iter():
        if elem.tag.rsplit("}", 1)[-1].lower() in _SVG_FORBIDDEN_TAGS:
            return f"{path}: SVG 包含禁止元素"
        for attr_name, attr_val in elem.attrib.items():
            if attr_name.rsplit("}", 1)[-1].lower().startswith("on"):
                return f"{path}: SVG 包含禁止事件处理器"
            cleaned = re.sub(r"[\s\x00-\x1f]+", "", attr_val)
            if _SVG_UNSAFE_URI_RE.search(cleaned):
                return f"{path}: SVG 包含不安全 URI"
    return None


def _normalize_zip_entry(name: str) -> str | None:
    if not name or "\\" in name or name.startswith("/"):
        return None
    p = PurePosixPath(name)
    if p.is_absolute() or any(part in ("", ".", "..") for part in p.parts):
        return None
    return p.as_posix()


def parse_device_zip(
    zip_bytes: bytes,
    *,
    source_name: str = "<device.zip>",
    require_meta: bool = False,
) -> tuple[DevicePackageContents | None, list[Diagnostic]]:
    """安全解包并按五阶段门禁校验 `.device.zip` 原型包。"""
    try:
        zf = zipfile.ZipFile(io.BytesIO(zip_bytes), mode="r")
    except (zipfile.BadZipFile, OSError) as exc:
        return None, [_diag(f"无效 ZIP 归档: {exc}", file=source_name)]

    diags: list[Diagnostic] = []
    entries: dict[str, bytes] = {}
    total_size = 0

    with zf:
        infos = [info for info in zf.infolist() if not info.is_dir()]
        if len(infos) > MAX_ZIP_ENTRIES:
            return None, [_diag(f"归档文件数量超限 (>{MAX_ZIP_ENTRIES})", file=source_name)]
        for info in infos:
            mode = (info.external_attr >> 16) & 0o170000
            if mode == stat.S_IFLNK:
                return None, [_diag(f"归档禁止符号链接: {info.filename!r}", file=source_name)]
            norm = _normalize_zip_entry(info.filename)
            if norm is None:
                return None, [_diag(f"归档包含非法路径: {info.filename!r}", file=source_name)]
            if norm in entries:
                return None, [_diag(f"归档包含重复路径: {norm!r}", file=source_name)]
            total_size += info.file_size
            if total_size > MAX_ZIP_UNCOMPRESSED_BYTES:
                return None, [_diag("归档解压总大小超过上限", file=source_name)]
            entries[norm] = zf.read(info.filename)

    device_yamls = [name for name in entries if "/" not in name and name.endswith(".device.yaml")]
    if len(device_yamls) != 1:
        diags.append(_diag(
            f".device.zip 根目录必须恰好包含 1 个 <id>.device.yaml（实际 {device_yamls}）",
            file=source_name,
        ))
        return None, diags

    yaml_filename = device_yamls[0]
    bundled_data: dict[str, bytes] = {}
    docs: dict[str, str] = {}
    media: dict[str, bytes] = {}
    meta_raw: Mapping[str, Any] | None = None

    for rel_path, content in sorted(entries.items()):
        if rel_path == yaml_filename:
            continue
        if rel_path == "meta.yaml":
            try:
                parsed_meta = yaml_load(content.decode("utf-8"))
            except (UnicodeDecodeError, YamlParseError) as exc:
                diags.append(_diag(f"meta.yaml 解析失败: {exc}", file=source_name, field_name="meta.yaml"))
                continue
            if not isinstance(parsed_meta, Mapping):
                diags.append(_diag("meta.yaml 顶层必须是 mapping", file=source_name, field_name="meta.yaml"))
                continue
            meta_raw = parsed_meta
        elif rel_path in _ALLOWLIST_DOC_NAMES:
            try:
                docs[rel_path] = content.decode("utf-8")
            except UnicodeDecodeError as exc:
                diags.append(_diag(
                    f"{rel_path} 必须为 UTF-8 文本: {exc}",
                    file=source_name,
                    field_name=rel_path,
                ))
        elif rel_path.startswith("data/") and rel_path.endswith(".csv"):
            bundled_data[rel_path] = content
        elif rel_path.startswith("assets/") and PurePosixPath(rel_path).suffix.lower() in _MEDIA_EXTS:
            if not content or len(content) > MAX_MEDIA_FILE_BYTES:
                diags.append(_diag(f"媒体文件 {rel_path!r} 大小越界", file=source_name, field_name=rel_path))
                continue
            if rel_path.lower().endswith(".svg"):
                svg_err = _check_safe_svg(content, path=rel_path)
                if svg_err:
                    diags.append(_diag(svg_err, file=source_name, field_name=rel_path))
                    continue
            media[rel_path] = content
        else:
            diags.append(_diag(
                f"归档包含未授权文件或目录布局: {rel_path!r}",
                file=source_name,
                field_name=rel_path,
            ))

    if len(media) > MAX_MEDIA_FILES:
        diags.append(_diag(
            f"assets/ 媒体文件最多允许 {MAX_MEDIA_FILES} 个",
            file=source_name,
            field_name="assets",
        ))

    if require_meta and meta_raw is None:
        diags.append(_diag("缺少必需的 meta.yaml", file=source_name, field_name="meta.yaml"))

    yaml_bytes = entries[yaml_filename]
    try:
        raw_yaml = yaml_load(yaml_bytes.decode("utf-8"))
    except (UnicodeDecodeError, YamlParseError) as exc:
        diags.append(_diag(f"{yaml_filename} 解析失败: {exc}", file=source_name, field_name=yaml_filename))
        return None, diags

    if not isinstance(raw_yaml, Mapping):
        diags.append(_diag(f"{yaml_filename} 顶层必须是 mapping", file=source_name, field_name=yaml_filename))
        return None, diags

    if diags:
        return None, diags

    parsed = parse_device_model_v2(
        raw_yaml,
        file=yaml_filename,
        bundled_files=bundled_data,
    )
    if not parsed.ok or parsed.document is None:
        return None, parsed.diagnostics

    doc = parsed.document
    assert doc.device is not None
    expected_yaml_name = f"{doc.device.id}.device.yaml"
    if yaml_filename != expected_yaml_name:
        return None, [
            _diag(
                f"主 YAML 文件名 {yaml_filename!r} 与 device.id 不匹配（预期 {expected_yaml_name!r}）",
                file=source_name,
                field_name=yaml_filename,
            )
        ]

    if meta_raw is not None:
        if meta_raw.get("id") != doc.device.id:
            return None, [_diag(
                f"meta.yaml id={meta_raw.get('id')!r} 与 device.id={doc.device.id!r} 不一致",
                file=source_name,
                field_name="meta.yaml",
            )]
        if meta_raw.get("kind") != "device_model":
            return None, [_diag(
                f"meta.yaml kind 必须为 device_model（实际 {meta_raw.get('kind')!r}）",
                file=source_name,
                field_name="meta.yaml",
            )]
        rev = meta_raw.get("revision")
        if isinstance(rev, bool) or not isinstance(rev, int) or rev < 1:
            return None, [_diag(
                f"meta.yaml revision 必须为正整数（实际 {rev!r}）",
                file=source_name,
                field_name="meta.yaml",
            )]

    return (
        DevicePackageContents(
            yaml_filename=yaml_filename,
            raw_yaml=raw_yaml,
            yaml_bytes=yaml_bytes,
            document=doc,
            meta_raw=meta_raw,
            bundled_data=MappingProxyType(bundled_data),
            docs=MappingProxyType(docs),
            media=MappingProxyType(media),
        ),
        [],
    )


def _dump_simple_yaml(obj: Mapping[str, Any]) -> bytes:
    """确定性 YAML 1.2 子集文本（复用 core.yamlmini.dump，零外部依赖）。"""
    return yaml_dump(thaw_json(obj)).encode("utf-8")


def pack_device_zip(
    document: DeviceModelDocument,
    *,
    raw_yaml_bytes: bytes | None = None,
    bundled_data: Mapping[str, bytes] | None = None,
    meta_yaml: Mapping[str, Any] | bytes | None = None,
    readme_files: Mapping[str, bytes | str] | None = None,
    changelog_files: Mapping[str, bytes | str] | None = None,
    media_files: Mapping[str, bytes] | None = None,
) -> bytes:
    """按确定性字节序与固定时间戳打包 `.device.zip` 原型包。"""
    assert document.device is not None
    files: dict[str, bytes] = {}
    yaml_name = f"{document.device.id}.device.yaml"
    files[yaml_name] = (
        raw_yaml_bytes if raw_yaml_bytes is not None else _dump_simple_yaml(to_dict(document))
    )

    if meta_yaml is not None:
        files["meta.yaml"] = (
            meta_yaml
            if isinstance(meta_yaml, (bytes, bytearray))
            else _dump_simple_yaml(meta_yaml)
        )
    for bucket in (readme_files, changelog_files):
        if not bucket:
            continue
        for rel, body in bucket.items():
            files[rel] = body.encode("utf-8") if isinstance(body, str) else bytes(body)
    if bundled_data:
        for rel, raw_csv in bundled_data.items():
            norm = rel if rel.startswith("data/") else f"data/{rel.lstrip('/')}"
            files[norm] = bytes(raw_csv)
    if media_files:
        for rel, img in media_files.items():
            norm = rel if rel.startswith("assets/") else f"assets/{rel.lstrip('/')}"
            files[norm] = bytes(img)

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        for rel_path in sorted(files):
            zi = zipfile.ZipInfo(filename=rel_path, date_time=_FIXED_ZIP_DT)
            zi.compress_type = zipfile.ZIP_DEFLATED
            zi.external_attr = 0o644 << 16
            zf.writestr(zi, files[rel_path])
    return buf.getvalue()


__all__ = [
    "MAX_MEDIA_FILES",
    "MAX_MEDIA_FILE_BYTES",
    "MAX_ZIP_ENTRIES",
    "MAX_ZIP_UNCOMPRESSED_BYTES",
    "DevicePackageContents",
    "pack_device_zip",
    "parse_device_zip",
]
