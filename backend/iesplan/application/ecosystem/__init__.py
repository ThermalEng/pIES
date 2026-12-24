"""本地模型与算法生态应用用例门面（application/ecosystem）。

外部 API、Worker 及其他应用用例族只经本公开门面消费生态能力。
"""

# ruff: noqa: I001
from __future__ import annotations

# 注: compat/integration/settings/device_models/plugins/market_remote 为无
# application.configuration 依赖的叶模块，须置于 instance_upgrades 与
# bootstrap_suite 之前，避免先导入 bootstrap_suite/instance_upgrades 经
# application.configuration.calc_config 回引 augment_stage_registries_for_user 时成环。
from iesplan.application.ecosystem.compat import (
    assess_artifact_platform_compatibility,
    check_artifact_pies_compatibility,
    check_plugin_contracts_compatibility,
)
from iesplan.application.ecosystem.integration import (
    augment_stage_registries_for_user,
    configured_plugin_identities,
    resolve_local_evaluator_produces,
    resolve_local_stage_descriptor,
    resolve_local_stage_plugin_spec,
    resolve_stage_specs_for_user,
    verify_submission_ecosystem_artifacts,
)
from iesplan.application.ecosystem.settings import (
    get_ecosystem_settings_case,
    update_ecosystem_settings_case,
)
from iesplan.application.ecosystem.device_models import (
    MAX_DEVICE_PACKAGE_BYTES,
    MAX_DEVICE_YAML_BYTES,
    export_device_model_case,
    get_device_seed_data_case,
    get_enabled_device_prototype,
    import_device_model_case,
    validate_device_model_case,
)
from iesplan.application.ecosystem.plugins import (
    MAX_PLUGIN_ZIP_BYTES,
    approve_artifact_case,
    get_artifact_asset_case,
    get_artifact_detail_case,
    get_catalog_artifact_case,
    install_artifact_for_user_case,
    list_catalog_artifacts_case,
    reject_artifact_case,
    set_member_artifact_enabled_case,
    set_member_artifact_preferences_case,
    uninstall_artifact_image_case,
    uninstall_member_artifact_case,
    upload_plugin_zip_case,
    validate_plugin_package_case,
)
from iesplan.application.ecosystem.market_remote import (
    get_market_artifact_detail_case,
    get_market_index_case,
    get_stage_catalog_case,
    install_from_market_case,
    request_market_otp_case,
    submit_to_market_case,
    verify_market_otp_case,
)
from iesplan.application.ecosystem.instance_upgrades import (
    assess_project_plugin_compatibility,
    is_official_plugin,
    upgrade_all_projects_for_official_plugins,
    upgrade_project_plugin_instances,
)
from iesplan.application.ecosystem.bootstrap_suite import (
    KEY_OFFICIAL_SUITE_INITIALIZED,
    KEY_OFFICIAL_SUITE_SYNC_STATE,
    OFFICIAL_STAGE_PLUGIN_IDS,
    bootstrap_official_suite,
    enable_official_suite_for_user,
    official_suite_status,
)

__all__ = [
    "KEY_OFFICIAL_SUITE_INITIALIZED",
    "KEY_OFFICIAL_SUITE_SYNC_STATE",
    "MAX_DEVICE_PACKAGE_BYTES",
    "MAX_DEVICE_YAML_BYTES",
    "MAX_PLUGIN_ZIP_BYTES",
    "OFFICIAL_STAGE_PLUGIN_IDS",
    "approve_artifact_case",
    "assess_artifact_platform_compatibility",
    "assess_project_plugin_compatibility",
    "augment_stage_registries_for_user",
    "bootstrap_official_suite",
    "check_artifact_pies_compatibility",
    "check_plugin_contracts_compatibility",
    "configured_plugin_identities",
    "enable_official_suite_for_user",
    "export_device_model_case",
    "get_artifact_asset_case",
    "get_artifact_detail_case",
    "get_catalog_artifact_case",
    "get_device_seed_data_case",
    "get_ecosystem_settings_case",
    "get_enabled_device_prototype",
    "get_market_artifact_detail_case",
    "get_market_index_case",
    "get_stage_catalog_case",
    "import_device_model_case",
    "install_artifact_for_user_case",
    "install_from_market_case",
    "is_official_plugin",
    "list_catalog_artifacts_case",
    "official_suite_status",
    "reject_artifact_case",
    "request_market_otp_case",
    "resolve_local_evaluator_produces",
    "resolve_local_stage_descriptor",
    "resolve_local_stage_plugin_spec",
    "resolve_stage_specs_for_user",
    "set_member_artifact_enabled_case",
    "set_member_artifact_preferences_case",
    "submit_to_market_case",
    "uninstall_artifact_image_case",
    "uninstall_member_artifact_case",
    "update_ecosystem_settings_case",
    "upgrade_all_projects_for_official_plugins",
    "upgrade_project_plugin_instances",
    "upload_plugin_zip_case",
    "validate_device_model_case",
    "validate_plugin_package_case",
    "verify_market_otp_case",
    "verify_submission_ecosystem_artifacts",
]
