"""设备原型模块公开门面（ies.device-model 1.9.0）。

公开边界：
- 1.9.0 自包含原型值对象与规范化：``SCHEMA_ID`` / ``SCHEMA_VERSION`` / ``DeviceModelDocument``
  / ``build_device_summary`` / ``to_assembly_node_dict`` / ``canonical_bytes`` 来自 ``contracts``；
- 五阶段原型校验与 `.device.zip` 归档门禁来自 ``parser`` 与 ``package``；
- 设备数据 CSV 解析（无 ``device_id``、支持多列 ``column`` 绑定与量纲换算）来自 ``datacontract``。
"""

from iesplan.devices.contracts import (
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
from iesplan.devices.datacontract import (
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
    resolve_device_data_column,
)
from iesplan.devices.package import (
    DevicePackageContents,
    pack_device_zip,
    parse_device_zip,
)
from iesplan.devices.parser import (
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
    "DeviceInfo",
    "DeviceModelDocument",
    "DevicePackageContents",
    "PropertySpec",
    "CanonicalModel",
    "build_device_summary",
    "canonicalize_device_data_v2",
    "document_from_assembly_node",
    "ParsedDataFile2",
    "parse_data_file_v2",
    "pack_device_zip",
    "parse_device_zip",
    "resolve_device_data_column",
    "DeviceData2Result",
    "DeviceData2Meta",
    "build_data_quality_report_v2",
    "canonical_table_bytes_v2",
    "check_device_data_row_count",
    "is_device_data_csv",
    "read_schema_marker",
    "thaw_json",
    "to_assembly_node_dict",
    "canonical_bytes",
    "canonical_receipt",
    "from_dict",
    "is_valid_id",
    "to_dict",
    "DeviceModelParseResult",
    "ParseError",
    "parse_device_model_v2",
]
