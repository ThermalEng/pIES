"""设备原型模块公开门面（ies.device-model 1.9.0）。

公开边界：
- 1.9.0 自包含原型值对象与规范化：``SCHEMA_ID`` / ``SCHEMA_VERSION`` / ``DeviceModelDocument``
  / ``build_device_summary`` / ``to_assembly_node_dict`` / ``canonical_bytes`` 来自 ``contracts2``；
- 五阶段原型校验与 `.device.zip` 归档门禁来自 ``parser2`` 与 ``package``；
- 设备数据 CSV 解析（无 ``device_id``、支持多列 ``column`` 绑定与量纲换算）来自 ``datacontract2``；
- 候选 YAML 文本入口门禁来自 ``candidate``。
"""

from iesplan.devices.candidate import (
    MAX_CANDIDATE_YAML_BYTES,
    CandidateTextFailure,
    parse_candidate_text,
)
from iesplan.devices.contracts2 import (
    CONNECTABLE_TYPES,
    DEVICE_CATEGORIES,
    DEVICE_TIERS,
    INTERFACE_TYPES,
    MAX_TAG_LEN,
    MAX_TAGS,
    SCHEMA_ID,
    SCHEMA_VERSION,
    CanonicalModel,
    DeviceInfo,
    DeviceModelDocument,
    PropertySpec,
    build_device_summary,
    canonical_bytes,
    canonical_receipt,
    document_from_assembly_node,
    from_dict,
    is_valid_id,
    thaw_json,
    to_assembly_node_dict,
    to_dict,
)
from iesplan.devices.datacontract2 import (
    DeviceData2Meta,
    DeviceData2Result,
    ParsedDataFile2,
    build_data_quality_report_v2,
    canonical_table_bytes_v2,
    canonicalize_device_data_v2,
    check_device_data_row_count,
    is_device_data_csv,
    parse_data_file_v2,
    read_schema_marker,
    repeat_cycle_lengths,
    resolve_device_data_column,
)
from iesplan.devices.loader import (
    discover_device_dirs,
    load_all_devices,
    load_device_file,
    validate_device_dir,
    validate_device_file,
)
from iesplan.devices.package import (
    DevicePackageContents,
    pack_device_zip,
    parse_device_zip,
)
from iesplan.devices.parser2 import (
    DeviceModelParseResult,
    ParseError,
    parse_device_model_v2,
)

__all__ = [
    "CONNECTABLE_TYPES",
    "DEVICE_CATEGORIES",
    "DEVICE_TIERS",
    "INTERFACE_TYPES",
    "MAX_TAGS",
    "MAX_TAG_LEN",
    "SCHEMA_ID",
    "SCHEMA_VERSION",
    "CandidateTextFailure",
    "DeviceInfo",
    "DeviceModelDocument",
    "DevicePackageContents",
    "PropertySpec",
    "MAX_CANDIDATE_YAML_BYTES",
    "CanonicalModel",
    "build_device_summary",
    "canonicalize_device_data_v2",
    "document_from_assembly_node",
    "parse_candidate_text",
    "ParsedDataFile2",
    "parse_data_file_v2",
    "pack_device_zip",
    "parse_device_zip",
    "repeat_cycle_lengths",
    "resolve_device_data_column",
    "DeviceData2Result",
    "DeviceData2Meta",
    "build_data_quality_report_v2",
    "canonical_table_bytes_v2",
    "check_device_data_row_count",
    "is_device_data_csv",
    "read_schema_marker",
    "discover_device_dirs",
    "load_all_devices",
    "load_device_file",
    "thaw_json",
    "to_assembly_node_dict",
    "validate_device_dir",
    "validate_device_file",
    "canonical_bytes",
    "canonical_receipt",
    "from_dict",
    "is_valid_id",
    "to_dict",
    "DeviceModelParseResult",
    "ParseError",
    "parse_device_model_v2",
]
