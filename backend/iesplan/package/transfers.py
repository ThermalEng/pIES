"""项目包域纯内容（包格式解析/下载授权签名/常量，归属 package）。

跨域传输编排（导出/导入提案与确认、Excel 报告）已上移
``application.packages.transfers``；本模块仅保留无 IO 的包格式解析纯函数、
HMAC 下载授权与格式常量。财务/规划配置读经 configuration 域，内容对象
读写经 application 层 content_objects 用例。

依据架构宪法 §10/§12 与 domain-model §快照、任务和结果/§对象生命周期 及 contracts §公共文件契约：

- export_package: 仅所有者；版本化清单(格式版本/清单/对象清单)，流式导出
  模型/配置/版本/数据集版本与溯源/历史结果证据与评估引用；
  含当前生效规划/财务配置 revision 快照(0.6.5 事项 3)；
  不含账号/权限/会话/全局配置/密钥（domain-model §对象生命周期、架构宪法 §16）；
  对象清单只登记路径/大小/类型(不登记内容摘要)；
- import_proposal: 导入前校验(格式/兼容性/清单/完整性，对象清单与包内文件
  一一对应 + 大小一致；包内规划/财务配置严格恢复 + 领域校验，缺失 = 导入后
  无配置，不静默默认)；暂存对象 + 拟创建项目快照 + 分区提交内容 + 校验报告；
- confirm_import: 提交导入 — 每次导入创建新项目身份(不覆盖已有)，导入者成为
  所有者，原授权关系不迁移，历史结果作为证据来源保留(不伪造本地任务)；
- export_excel: 固定模板(标题中英双语，默认中文)，固定引用证据包与评估，
  不重新求解；查看者可导出 Excel，仅所有者可导出项目包；
- 下载授权: 短期单对象授权(HMAC 签名 token 含 object_id + 过期，过期 5 分钟)。

本层服务不主动 commit，事务边界由 application 用例层拥有。
"""

from __future__ import annotations

import io
import json
import zipfile
from typing import Any

from iesplan.core.diagnostics import SEVERITY_ERROR
from iesplan.core.errors import AppError

# ---------------------------------------------------------------------------
# 常量
# ---------------------------------------------------------------------------

#: 当前唯一项目包格式标记。
PACKAGE_FORMAT_VERSION = "1.0.0"
#: 项目包媒体类型
PACKAGE_MEDIA_TYPE = "application/zip"
#: Excel 报告媒体类型
EXCEL_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
#: 包内禁止出现的清单键(账号/权限/会话/全局配置/密钥不得随包导出，见 domain-model §对象生命周期)
FORBIDDEN_MANIFEST_KEYS: frozenset[str] = frozenset(
    {"accounts", "permissions", "sessions", "global_config", "secrets"}
)
#: 项目包必需文件
REQUIRED_PACKAGE_FILES: tuple[str, ...] = ("manifest.json", "project.json", "draft.json")
#: 数据集版本内容媒体类型映射(format 校验)
_FORMAT_BY_MEDIA: dict[str, str] = {
    "text/csv; charset=utf-8": "csv",
    "text/csv": "csv",
    "application/json": "json",
}


def media_file_kind(media_type: str | None) -> str:
    """媒体类型 → 包内文件扩展名 kind(csv 或 json)，供导出装配使用。"""
    return "csv" if _FORMAT_BY_MEDIA.get(media_type or "", "") == "csv" else "json"

# ---------------------------------------------------------------------------
# 异常
# ---------------------------------------------------------------------------


class ImportValidationError(AppError):
    """项目包校验失败(格式/兼容性/清单/完整性, HTTP 400)。

    携带 params.reasons 逐项说明失败原因; 校验失败即拒绝, 不创建任何记录。
    """

    code = "PKG-IMP-001"
    http_status = 400
    severity = SEVERITY_ERROR
    message_key = "ies.diag.pkg.invalid"

    def __init__(
        self, reasons: list[str], message: str = "", *, message_key: str | None = None
    ) -> None:
        self.reasons = list(reasons)
        super().__init__(
            message or f"项目包校验失败: {'; '.join(reasons)}",
            params={"reasons": list(reasons)},
            message_key=message_key,
        )


# ---------------------------------------------------------------------------
# 域门面组合(本服务只经公开域接口访问数据,不直接导入 ORM 或跨服务调用)
# ---------------------------------------------------------------------------

#: 包字节上限常量(保留给上层 API 读取上限)
MAX_PACKAGE_BYTES: int = 2 * 1024 * 1024 * 1024


class PackageExport:
    """项目包导出结果（对象与清单）。"""

    __slots__ = (
        "object_id",
        "oid",
        "size_bytes",
        "media_type",
        "file_name",
        "manifest",
    )

    def __init__(
        self,
        *,
        object_id: int,
        oid: str,
        size_bytes: int,
        media_type: str,
        file_name: str,
        manifest: dict,
    ) -> None:
        self.object_id = object_id
        self.oid = oid
        self.size_bytes = size_bytes
        self.media_type = media_type
        self.file_name = file_name
        self.manifest = manifest

    def to_dict(self) -> dict[str, Any]:
        """API 序列化(不含包内容)。"""
        return {
            "object_id": self.object_id,
            "oid": self.oid,
            "size_bytes": self.size_bytes,
            "media_type": self.media_type,
            "file_name": self.file_name,
            "manifest": self.manifest,
        }


def bound_dataset_ids(content: dict) -> list[int]:
    """从项目内容取出绑定的数据集版本 id 清单。"""
    return [
        int(binding["dataset_version_id"])
        for binding in content.get("dataset_bindings", [])
        if binding.get("dataset_version_id") is not None
    ]


def referenced_price_oids(content: dict) -> list[str]:
    """从项目内容取出设备内聚计价引用的价格序列对象 oid 清单(去重保序)。"""
    oids: list[str] = []
    seen: set[str] = set()
    for device in (content.get("model") or {}).get("devices") or []:
        if not isinstance(device, dict):
            continue
        economics = device.get("economics")
        if not isinstance(economics, dict):
            continue
        tariffs = economics.get("energy_tariffs")
        if not isinstance(tariffs, dict):
            continue
        for entry in tariffs.values():
            if not isinstance(entry, dict):
                continue
            pricing = entry.get("pricing")
            if not isinstance(pricing, dict):
                continue
            pkind = pricing.get("kind")
            if pkind == "time_series":
                refs: tuple[Any, ...] = (pricing.get("ref"),)
            elif pkind == "monthly_daily":
                months = pricing.get("months")
                refs = (
                    tuple(
                        month_entry.get("ref")
                        for month_entry in months.values()
                        if isinstance(month_entry, dict)
                    )
                    if isinstance(months, dict)
                    else ()
                )
            else:
                continue
            for ref in refs:
                if isinstance(ref, str) and ref and ref not in seen:
                    seen.add(ref)
                    oids.append(ref)
    return oids










# ---------------------------------------------------------------------------
# 项目包导入(校验 → 提案 → 确认; 每次导入创建新项目身份，domain-model §对象生命周期/§快照、任务和结果)
# ---------------------------------------------------------------------------


def parse_package(data: bytes) -> tuple[dict, dict[str, bytes]]:
    """解析项目包 zip: (manifest, {entry_path: bytes}); 校验失败抛 ImportValidationError。"""
    reasons: list[str] = []
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except (zipfile.BadZipFile, OSError) as exc:
        raise ImportValidationError(["文件不是合法的 zip 项目包"]) from exc
    with zf:
        entries: dict[str, bytes] = {}
        for info in zf.infolist():
            if info.is_dir():
                continue
            name = info.filename
            if name.startswith("/") or ".." in name.split("/"):
                reasons.append(f"条目路径非法(路径穿越): {name}")
                continue
            entries[name] = zf.read(info)
    if reasons:
        raise ImportValidationError(reasons)
    if "manifest.json" not in entries:
        raise ImportValidationError(["包内缺少 manifest.json 清单"])
    try:
        manifest = json.loads(entries["manifest.json"].decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise ImportValidationError(["manifest.json 无法解析"]) from exc
    if not isinstance(manifest, dict):
        raise ImportValidationError(["manifest.json 结构非法"])

    # Only the current package contract is interpreted.
    format_version = manifest.get("format_version")
    if format_version != PACKAGE_FORMAT_VERSION:
        reasons.append(f"格式标记非法: {format_version!r}, 期望 {PACKAGE_FORMAT_VERSION}")
    if manifest.get("package_type") != "project":
        reasons.append(f"包类型非法: {manifest.get('package_type')!r}, 期望 project")
    # 禁止携带账号/权限/会话/全局配置/密钥
    forbidden = FORBIDDEN_MANIFEST_KEYS & set(manifest)
    if forbidden:
        reasons.append(f"包包含禁止内容({', '.join(sorted(forbidden))}), 拒绝导入")

    # 结构: files 为路径/元数据映射; objects 为对象条目清单
    if not isinstance(manifest.get("files"), dict):
        reasons.append("清单缺少 files 文件映射")
    objects_manifest = manifest.get("objects")
    if not isinstance(objects_manifest, list):
        reasons.append("清单缺少 objects 对象清单")
    else:
        seen_paths: set[str] = set()
        for entry in objects_manifest:
            if not isinstance(entry, dict):
                reasons.append("对象清单条目非法")
                continue
            path = entry.get("path")
            if not isinstance(path, str) or path not in entries:
                reasons.append(f"对象清单条目缺失文件: {path}")
                continue
            if path in seen_paths:
                reasons.append(f"对象清单重复条目: {path}")
                continue
            seen_paths.add(path)

    for required in REQUIRED_PACKAGE_FILES:
        if required not in entries:
            reasons.append(f"缺少必需文件: {required}")
    if reasons:
        raise ImportValidationError(reasons)
    return manifest, entries


# ---------------------------------------------------------------------------
# Excel 报告导出(U15/U14, domain-model §快照、任务和结果 /
# contracts §公共文件契约 / REQ-EXPORT-001: 固定模板, 固定引用, 不重新求解)
# ---------------------------------------------------------------------------


def parse_evidence_content(raw: bytes | None) -> dict | None:
    """解析证据对象内容(JSON 字典), 解析失败返回 None。"""
    if not raw:
        return None
    try:
        parsed = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None
    return parsed if isinstance(parsed, dict) else None














__all__ = [
    "ImportValidationError",
    "PackageExport",
    "PACKAGE_FORMAT_VERSION",
    "parse_package",
    "parse_evidence_content",
    "bound_dataset_ids",
    "referenced_price_oids",
    "media_file_kind",
]
