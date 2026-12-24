"""校验用例族(application/validations)。

U07 项目校验流程（完整预检；直接消费草稿内容 2.0 名键设备，
载体/端口映射由装配构造器按设备名派生）。
"""

from __future__ import annotations

from iesplan.application.validations.cases import (
    get_validation_report as get_validation_report_case,
)
from iesplan.application.validations.cases import (
    preview_validation as preview_validation_case,
)
from iesplan.application.validations.cases import (
    run_validation as run_validation_case,
)
from iesplan.application.validations.precheck import (
    ValidationReport,
    get_latest_validation_report,
    store_validation_report,
    validate_project,
)

__all__ = [
    "ValidationReport",
    "get_latest_validation_report",
    "get_validation_report_case",
    "preview_validation_case",
    "run_validation_case",
    "store_validation_report",
    "validate_project",
]
