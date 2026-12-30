"""数据集域公开门面（datasets/dataset_versions/dataset_files 表，归属 dataset）。

外部只允许经本门面消费 contract、repository 协议与 repository 实现函数；
不得导入 `iesplan.models`、services 或其他域的内部模块。
"""

from __future__ import annotations

from iesplan.dataset import persistence
from iesplan.dataset.contracts import (
    DATA_MEDIA_TYPE,
    DEFAULT_SOURCE_CATEGORY,
    SAMPLE_LICENSE,
    DatasetConflictError,
    DatasetDagCycleError,
    DatasetDeleteBlockedError,
    DatasetFileRecord,
    DatasetNotFoundError,
    DatasetRecord,
    DatasetVersionRecord,
    DataValidationError,
)
from iesplan.dataset.dag import (
    DataReferenceSpec,
    DatasetColumnDescriptor,
    ExtractedDataReference,
    compute_dataset_staleness,
    derive_declared_output,
    describe_dataset_columns,
    extract_data_reference_specs,
    extract_references_from_recipe,
    normalize_and_extract_references,
    referenced_dataset_ids_from_recipe,
    remap_generation_provenance,
    remap_generator_recipe,
    remap_parameters_by_reference_paths,
    topological_sort_generators,
    topological_sort_versions,
    validate_reference_compatibility,
)
from iesplan.dataset.epw import convert_epw_to_device_data_csv, is_epw_file
from iesplan.dataset.profiling import profile_series

add_file = persistence.add_file
create_dataset = persistence.create_dataset
create_version = persistence.create_version
delete_or_deprecate_dataset = persistence.delete_or_deprecate_dataset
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
update_dataset_recipe = persistence.update_dataset_recipe

#: 领域不可变表清单(唯一真相归 persistence 所有, 本门面只做引用重导出)。
IMMUTABLE_TABLES = persistence.IMMUTABLE_TABLES


__all__ = [
    "DATA_MEDIA_TYPE",
    "DEFAULT_SOURCE_CATEGORY",
    "SAMPLE_LICENSE",
    "DataReferenceSpec",
    "DataValidationError",
    "DatasetColumnDescriptor",
    "DatasetConflictError",
    "DatasetDagCycleError",
    "DatasetDeleteBlockedError",
    "DatasetFileRecord",
    "DatasetNotFoundError",
    "DatasetRecord",
    "DatasetVersionRecord",
    "ExtractedDataReference",
    "add_file",
    "compute_dataset_staleness",
    "convert_epw_to_device_data_csv",
    "create_dataset",
    "create_version",
    "delete_or_deprecate_dataset",
    "derive_declared_output",
    "describe_dataset_columns",
    "extract_data_reference_specs",
    "extract_references_from_recipe",
    "get_dataset",
    "get_latest_version",
    "get_version",
    "get_version_by_no",
    "get_version_by_object_id",
    "is_epw_file",
    "list_dataset_ids",
    "list_datasets",
    "list_files",
    "list_versions",
    "list_versions_by_ids",
    "normalize_and_extract_references",
    "referenced_dataset_ids_from_recipe",
    "remap_generation_provenance",
    "remap_generator_recipe",
    "remap_parameters_by_reference_paths",
    "set_dataset_status",
    "topological_sort_generators",
    "topological_sort_versions",
    "update_dataset_recipe",
    "validate_reference_compatibility",
    "profile_series",
    "IMMUTABLE_TABLES",
]
