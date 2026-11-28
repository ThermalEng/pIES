"""文件系统 BlobStore 适配器(字节可靠存取 + 可替换 provider)。

- 直接按块写入最终对象路径(寻址键为对象 id, 不做内容摘要; 失败清理未完成文件);
- 本适配器不读数据库、不理解业务引用; 生命周期与元数据由 storage.service 编排。
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

from iesplan.config import settings
from iesplan.core.content import CHUNK_BYTES, Content
from iesplan.storage.contracts import BlobMissingError


@dataclass(frozen=True, slots=True)
class _BlobContent:
    storage_path: str

    @property
    def path(self) -> Path:
        """Local filesystem path to the immutable stored blob."""
        return _path_of(self.storage_path)

    def iter_chunks(self) -> Iterator[bytes]:
        try:
            with _path_of(self.storage_path).open("rb") as source:
                while chunk := source.read(CHUNK_BYTES):
                    yield chunk
        except OSError as exc:
            raise BlobMissingError("", params={"reason": "missing"}) from exc


def _objects_root() -> Path:
    """对象存储根目录(settings.data_dir/objects), 不存在则自动创建。"""
    root = settings.data_dir / "objects"
    root.mkdir(parents=True, exist_ok=True)
    return root


def _path_of(storage_path: str) -> Path:
    """storage_path(相对 data_dir 的路径)→ 磁盘绝对路径。

    STO-01: storage_path 的解释只在本适配器发生, 全仓库唯一。
    """
    return settings.data_dir / storage_path


class FileSystemBlobStore:
    """本地文件系统字节存储(STO-07: 可被测试内存适配器替换)。"""

    def put_blob(self, content: Content, oid: str) -> tuple[str, int]:
        """按块写入 data_dir/objects/{oid} → (storage_path, size_bytes)。

        文件名即对象 id(调用方保证唯一); 失败时清理未完成文件。
        """
        final_path = _objects_root() / oid
        size = 0
        try:
            with final_path.open("wb") as fh:
                for chunk in content.iter_chunks():
                    fh.write(chunk)
                    size += len(chunk)
                os.fchmod(fh.fileno(), 0o644)
        except BaseException:
            final_path.unlink(missing_ok=True)
            raise
        return f"objects/{oid}", size

    def get_content(self, storage_path: str) -> Content:
        return _BlobContent(storage_path)

    def blob_size(self, storage_path: str) -> int:
        """Only metadata query; never read asset contents."""
        try:
            return _path_of(storage_path).stat().st_size
        except OSError as exc:
            raise BlobMissingError("", params={"reason": "missing"}) from exc

    def delete_blob(self, storage_path: str) -> None:
        """删除字节(不存在幂等)。"""
        try:
            _path_of(storage_path).unlink()
        except FileNotFoundError:
            pass

    def exists(self, storage_path: str) -> bool:
        return _path_of(storage_path).is_file()
