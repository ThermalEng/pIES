"""设备模块公开门面（ies.device-model 2.0.0）。

公开边界：
- 外部模块仅允许消费 ``list_devices`` / ``get_device`` / ``DeviceModelDocument``
  /  ``init_registry`` / ``get_registry``；
- 2.0 合同类型与规范化：``SCHEMA_ID`` / ``SCHEMA_VERSION`` / ``canonical_bytes``
  等来自 ``contracts2``；
- 发现/加载通过 ``loader`` 公开函数完成，不暴露 pricing/csv/1.0 spec 路径；
- 设备数据 CSV 解析(``parse_data_file_v2``)与重复基线长度
  (``repeat_cycle_lengths``)经本门面消费，不直引 ``datacontract2``；
- 候选 YAML 文本入口门禁（``parse_candidate_text``）归属 ``candidate``，
  供项目模型候选与模板草稿共用；
- 不保留旧 registry/兼容层，不暴露 migration；未注册设备经 ``get_device``
  抛 ``NotFoundError``，不返回占位描述。
"""

from iesplan.devices.candidate import (
    MAX_CANDIDATE_YAML_BYTES,
    CandidateTextFailure,
    parse_candidate_text,
)
from iesplan.devices.contracts2 import (
    SCHEMA_ID,
    SCHEMA_VERSION,
    CanonicalModel,
    DeviceModelDocument,
    PropertySpec,
    canonical_bytes,
    canonical_receipt,
    from_dict,
    is_valid_id,
    to_dict,
)
from iesplan.devices.datacontract2 import (
    DeviceData2Result,
    ParsedDataFile2,
    build_data_quality_report_v2,
    canonical_table_bytes_v2,
    is_device_data_csv,
    parse_data_file_v2,
    read_schema_marker,
    repeat_cycle_lengths,
)
from iesplan.devices.loader import (
    DEFAULT_CATALOG_DIR,
    discover_device_dirs,
    load_all_devices,
    load_device_file,
    validate_device_dir,
    validate_device_file,
)
from iesplan.devices.parser2 import (
    DeviceModelParseResult,
    ParseError,
    parse_device_model_v2,
    parse_template_inputs,
)
from iesplan.devices.registry import DeviceRegistry, get_registry, init_registry
from iesplan.devices.template2 import InstantiateResult, instantiate_template


def list_devices() -> list[DeviceModelDocument]:
    """列出已注册的 2.0 设备文档（需先 init_registry）。"""
    return get_registry().list()


def get_device(type_id: str) -> DeviceModelDocument:
    """按 type_id 取 2.0 设备文档；未注册抛 NotFoundError。"""
    return get_registry().get(type_id)


__all__ = [
    "SCHEMA_ID",
    "SCHEMA_VERSION",
    "CandidateTextFailure",
    "DeviceModelDocument",
    "PropertySpec",
    "MAX_CANDIDATE_YAML_BYTES",
    "CanonicalModel",
    "parse_candidate_text",
    "ParsedDataFile2",
    "parse_data_file_v2",
    "repeat_cycle_lengths",
    "DeviceRegistry",
    "DeviceData2Result",
    "build_data_quality_report_v2",
    "canonical_table_bytes_v2",
    "is_device_data_csv",
    "read_schema_marker",
    "DEFAULT_CATALOG_DIR",
    "discover_device_dirs",
    "load_all_devices",
    "load_device_file",
    "validate_device_dir",
    "validate_device_file",
    "init_registry",
    "get_registry",
    "list_devices",
    "get_device",
    "canonical_bytes",
    "canonical_receipt",
    "from_dict",
    "is_valid_id",
    "to_dict",
    "DeviceModelParseResult",
    "ParseError",
    "parse_device_model_v2",
    "parse_template_inputs",
    "InstantiateResult",
    "instantiate_template",
]
