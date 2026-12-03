"""数据集域公开门面（datasets/dataset_versions/dataset_files 表，归属 dataset）。

外部只允许经本门面消费 contract、repository 协议与 repository 实现函数；
不得导入 `iesplan.models`、services 或其他域的内部模块。
"""

from __future__ import annotations

from iesplan.dataset import persistence
from iesplan.dataset.contracts import (
    DEFAULT_SOURCE_CATEGORY,
    SAMPLE_LICENSE,
    TIMELINE_MAP,
    DatasetConflictError,
    DatasetFileRecord,
    DatasetNotFoundError,
    DatasetRecord,
    DatasetVersionRecord,
    DataValidationError,
)
from iesplan.dataset.profiling import profile_series

add_file = persistence.add_file
create_dataset = persistence.create_dataset
create_version = persistence.create_version
get_dataset = persistence.get_dataset
get_latest_version = persistence.get_latest_version
get_version = persistence.get_version
get_version_by_no = persistence.get_version_by_no
get_version_by_object_id = persistence.get_version_by_object_id
list_dataset_ids = persistence.list_dataset_ids
list_datasets = persistence.list_datasets
list_files = persistence.list_files
list_versions = persistence.list_versions
list_versions_by_ids = persistence.list_versions_by_ids
set_dataset_status = persistence.set_dataset_status

#: 领域不可变表清单(唯一真相归 persistence 所有, 本门面只做引用重导出)。
IMMUTABLE_TABLES = persistence.IMMUTABLE_TABLES


__all__ = [
    "DEFAULT_SOURCE_CATEGORY",
    "SAMPLE_LICENSE",
    "TIMELINE_MAP",
    "DataValidationError",
    "DatasetConflictError",
    "DatasetFileRecord",
    "DatasetNotFoundError",
    "DatasetRecord",
    "DatasetVersionRecord",
    "add_file",
    "create_dataset",
    "create_version",
    "get_dataset",
    "get_latest_version",
    "get_version",
    "get_version_by_no",
    "list_dataset_ids",
    "list_datasets",
    "list_files",
    "list_versions",
    "list_versions_by_ids",
    "set_dataset_status",
    "profile_series",
    "IMMUTABLE_TABLES",
]
