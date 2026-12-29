"""PostgreSQL project import confirmation & legacy package migration tests through the public API."""

from __future__ import annotations

import copy
import io
import json
import zipfile
from typing import Any

import pytest
from auth_helpers import login_headers, make_user
from device_testkit import make_draft_device
from sqlalchemy import select, text
from stage_testkit import seed_official_stage_plugins
from test_package_configs import (
    _create_hist_version,
    _create_project,
    _export_zip,
    _save_planning,
    _setup_finance,
    client,  # noqa: F401
    db,  # noqa: F401
)

from iesplan import configuration as configuration_domain
from iesplan import dataset as dataset_domain
from iesplan import project as project_domain
from iesplan.application.projects import load_content_object
from iesplan.core.contracts import ProjectBaseline
from iesplan.core.yamlmini import dump as yaml_dump
from iesplan.finance import (
    SCHEMA_VERSION,
    FinanceOverrides,
    FinanceProfile,
    merge_effective,
)
from iesplan.package.persistence import ImportProposal
from iesplan.project.persistence import Project


@pytest.fixture()
def engine(pg_engine):
    return pg_engine


def _repack_zip(
    entries: dict[str, bytes],
    manifest: dict[str, Any],
) -> bytes:
    """Assemble a valid `.pies.zip` with synchronized `objects` sizes and `manifest.json`."""
    objects = []
    for path, raw in sorted(entries.items()):
        if path.endswith(".yaml"):
            media = "application/yaml"
        elif path.endswith(".csv"):
            media = "text/csv"
        else:
            media = "application/json"
        objects.append({"path": path, "size_bytes": len(raw), "media_type": media})
    final_manifest = copy.deepcopy(manifest)
    final_manifest["objects"] = objects
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for path, raw in sorted(entries.items()):
            zf.writestr(path, raw)
        zf.writestr(
            "manifest.json",
            json.dumps(final_manifest, ensure_ascii=False, indent=2).encode("utf-8"),
        )
    return buf.getvalue()


def _legacy_profile_doc(
    profile_id: str = "cn-legacy-v200",
    *,
    income_tax_rate: str = "0.25",
) -> dict[str, Any]:
    """v2.0.0-style FinanceProfile missing `usage` and `default_tax_categories`."""
    return {
        "schema": "ies.finance-profile",
        "schema_version": SCHEMA_VERSION,
        "profile": {
            "id": profile_id,
            "region": "CN-North",
            "currency": "CNY",
            "base_year": 2025,
            "price_basis": "tax_inclusive",
        },
        "credit_pools": {},
        "tax_categories": {
            "cap_equip": {
                "kind": "capital",
                "display_name": "设备购置",
                "vat_rate": {"value": "0", "unit": "1"},
                "deductible_ratio": {"value": "1", "unit": "1"},
                "credit_pool": None,
                "depreciation": {
                    "method": "straight_line",
                    "life_years": 20,
                    "residual_ratio": {"value": "0.05", "unit": "1"},
                    "salvage_recovery": True,
                },
            },
            "op_elec": {
                "kind": "operating",
                "display_name": "电力能源",
                "vat_rate": {"value": "0", "unit": "1"},
                "deductible_ratio": {"value": "1", "unit": "1"},
                "credit_pool": None,
                "cit_included": True,
            },
        },
        "surtaxes": {},
        "income_tax": {
            "enabled": False,
            "rate": {"value": income_tax_rate, "unit": "1"},
            "loss_carryforward_years": 5,
            "opening_losses": [],
        },
        "net_cashflows": {},
        "amounts": {},
        "cash_movements": {},
        "assets": {},
    }


def _build_legacy_v200_package(
    *,
    name: str = "v200-legacy-project",
    exporter_version: str = "2.0.0",
    profile_doc: dict[str, Any] | None = None,
    planning_doc: dict[str, Any] | None = None,
    calculation_doc: dict[str, Any] | None = None,
    include_legacy_devices_and_datasets: bool = True,
) -> bytes:
    """Build a realistic v2.0.0 `.pies.zip` exercising legacy datasets, tariffs, planning & finance."""
    baseline = ProjectBaseline(
        resolution="1h",
        start_year=2026,
        operation_years=1,
        scenario_mode="single",
    )
    project_meta = {
        "name": name,
        "description": "legacy v2.0.0 export",
        "status": "draft",
        "currency": "CNY",
        "region": None,
        "project_baseline": baseline.to_dict(),
        "schema_version": 1,
    }

    devices: list[dict[str, Any]] = []
    entries: dict[str, bytes] = {
        "project.json": json.dumps(project_meta, ensure_ascii=False, indent=2).encode("utf-8"),
    }
    dataset_manifest_paths: list[str] = []

    if include_legacy_devices_and_datasets:
        legacy_price_oid = "oid-legacy-price-24h"
        short_price_csv = (
            "# schema: ies.price-series\n"
            "# schema_version: 1.0.0\n"
            "# resolution: 1h\n"
            "# unit: CNY/kWh\n"
            "step,price\n"
            + "".join(f"{h},{0.45 + 0.01 * (h % 6):.2f}\n" for h in range(24))
        ).encode("utf-8")
        repeat_load_csv = (
            "# schema: ies.device-data\n"
            "# schema_version: 1.0.0\n"
            "# dataset_id: legacy_repeat_load\n"
            "# source_mode: data_repeat\n"
            "# resolution: 1h\n"
            "# unit.elec_load: kW\n"
            "step,elec_load\n"
            + "".join(f"{h},{100.0 + h:.1f}\n" for h in range(24))
        ).encode("utf-8")

        # Dataset 101 / version 1001: legacy ies.price-series (24h short)
        ds_price_meta = {
            "dataset_id": 101,
            "dataset_version_id": 1001,
            "dataset": {
                "name": "legacy_price_24h",
                "description": "v2.0.0 price series",
                "status": "draft",
                "default_license": "CC-BY-4.0",
            },
            "version": {
                "version_no": 1,
                "resolution": "1h",
                "fields": {"price": "number"},
                "units": {"price": "CNY/kWh"},
                "quality_report": {
                    "schema": "ies.price-series",
                    "schema_version": "1.0.0",
                    "price_object_id": legacy_price_oid,
                    "unit": "CNY/kWh",
                    "row_count": 24,
                },
                "provenance": {"source_category": "dataset"},
                "license": "CC-BY-4.0",
                "created_reason": "upload",
            },
            "files": [
                {
                    "file_kind": "data",
                    "format": "csv",
                    "row_count": 24,
                    "size_bytes": len(short_price_csv),
                    "media_type": "text/csv",
                }
            ],
        }
        entries["datasets/101/v1/dataset.json"] = json.dumps(
            ds_price_meta, ensure_ascii=False, indent=2
        ).encode("utf-8")
        entries["datasets/101/v1/data.csv"] = short_price_csv
        dataset_manifest_paths.append("datasets/101/v1/dataset.json")

        # Dataset 102 / version 1002: legacy data_repeat load (24h)
        ds_load_meta = {
            "dataset_id": 102,
            "dataset_version_id": 1002,
            "dataset": {
                "name": "legacy_load_24h",
                "description": "v2.0.0 data_repeat load",
                "status": "draft",
                "default_license": "CC-BY-4.0",
            },
            "version": {
                "version_no": 1,
                "resolution": "1h",
                "fields": {"elec_load": "number"},
                "units": {"elec_load": "kW"},
                "quality_report": {
                    "schema": "ies.device-data",
                    "schema_version": "1.0.0",
                    "source_mode": "data_repeat",
                    "columns": ["elec_load"],
                    "column_order": ["step", "elec_load"],
                    "units": {"elec_load": "kW"},
                    "row_count": 24,
                },
                "provenance": {"source_category": "dataset"},
                "license": "CC-BY-4.0",
                "created_reason": "upload",
            },
            "files": [
                {
                    "file_kind": "data",
                    "format": "csv",
                    "row_count": 24,
                    "size_bytes": len(repeat_load_csv),
                    "media_type": "text/csv",
                }
            ],
        }
        entries["datasets/102/v1/dataset.json"] = json.dumps(
            ds_load_meta, ensure_ascii=False, indent=2
        ).encode("utf-8")
        entries["datasets/102/v1/data.csv"] = repeat_load_csv
        dataset_manifest_paths.append("datasets/102/v1/dataset.json")

        grid_price_dev = make_draft_device(
            "grid_buy",
            "ies.device.grid_connection",
            asset_origin="existing",
        )
        grid_price_dev["economics"] = {
            "energy_tariffs": {
                "electricity_import": {
                    "direction": "purchase",
                    "tax_category": "op_elec",
                    "aggregation": "integrate_positive",
                    "pricing": {
                        "kind": "time_series",
                        "ref": legacy_price_oid,
                    },
                }
            }
        }
        grid_monthly_dev = make_draft_device(
            "grid_monthly",
            "ies.device.grid_connection",
            asset_origin="existing",
        )
        grid_monthly_dev["economics"] = {
            "energy_tariffs": {
                "electricity_import": {
                    "direction": "purchase",
                    "tax_category": "op_elec",
                    "aggregation": "integrate_positive",
                    "pricing": {
                        "kind": "monthly_daily",
                        "months": {
                            "1": {
                                "series_meta": {
                                    "resolution": "1h",
                                    "point_count": 24,
                                    "unit": "CNY/kWh",
                                }
                            }
                        },
                    },
                }
            }
        }
        load_dev = make_draft_device(
            "el_load",
            "ies.device.electric_load",
            asset_origin="existing",
        )
        load_dev["predefined_interfaces"]["electricity_demand"] = {
            "mode": "data_repeat",
            "dataset_version_id": 1002,
            "column": "elec_load",
        }
        devices = [grid_price_dev, grid_monthly_dev, load_dev]

    entries["draft.json"] = json.dumps(
        {"revision": 1, "content": {"model": {"devices": devices, "connections": []}}},
        ensure_ascii=False,
        indent=2,
    ).encode("utf-8")

    configs_meta: dict[str, str] = {}
    if profile_doc is not None:
        profile_obj = FinanceProfile.from_dict(profile_doc)
        overrides_obj = FinanceOverrides.empty_for_profile(profile_obj)
        effective_obj = merge_effective(profile_obj, overrides_obj)
        entries["finance_profile.yaml"] = yaml_dump(profile_doc).encode("utf-8")
        entries["finance_overrides.yaml"] = yaml_dump(overrides_obj.to_dict()).encode("utf-8")
        entries["effective_finance.yaml"] = yaml_dump(effective_obj.to_dict()).encode("utf-8")
        configs_meta["finance_profile"] = "finance_profile.yaml"
        configs_meta["finance_overrides"] = "finance_overrides.yaml"
        configs_meta["effective_finance"] = "effective_finance.yaml"

    if planning_doc is not None:
        entries["planning_config.yaml"] = yaml_dump(planning_doc).encode("utf-8")
        configs_meta["planning_config"] = "planning_config.yaml"

    if calculation_doc is not None:
        entries["calculation_config.json"] = json.dumps(
            calculation_doc, ensure_ascii=False, indent=2
        ).encode("utf-8")
        configs_meta["calculation_config"] = "calculation_config.json"

    manifest = {
        "format_version": "1.0.0",
        "package_type": "project",
        "exporter": "pies",
        "exporter_version": exporter_version,
        "project": project_meta,
        "files": {
            "draft": {"revision": 1},
            "versions": [],
            "datasets": dataset_manifest_paths,
            "evidence": [],
            "configs": configs_meta,
        },
    }
    return _repack_zip(entries, manifest)


def test_import_confirm_uses_postgres_transaction(client, db):  # noqa: F811
    owner = make_user(db, "iso_owner")
    importer = make_user(db, "iso_importer")
    pid = _create_project(client, owner)
    _create_hist_version(client, owner, pid, "iso-a")
    package = _export_zip(client, owner, pid)
    headers = login_headers(client, importer)
    upload = client.post(
        "/api/projects/import",
        files={"file": ("pkg.zip", package, "application/zip")},
        headers=headers,
    )
    assert upload.status_code == 201, upload.text
    proposal_id = upload.json()["proposal"]["id"]
    result = client.post(f"/api/projects/import/{proposal_id}/confirm", headers=headers)
    assert result.status_code == 201, result.text
    assert result.json()["project"]["id"] != pid


@pytest.mark.parametrize(
    ("bad_version", "expected_fragment", "username"),
    [
        ("1.9.0", "低于当前最低支持升级基线", "guard_imp_190"),
        ("9.9.0", "不支持降级导入", "guard_imp_990"),
        ("not-a-semver", "版本格式非法", "guard_imp_bad"),
    ],
)
def test_import_proposal_rejects_out_of_range_and_malformed_exporter_version(
    client, db, bad_version: str, expected_fragment: str, username: str  # noqa: F811
) -> None:
    importer = make_user(db, username)
    headers = login_headers(client, importer)
    pkg = _build_legacy_v200_package(
        name=f"bad-ver-{bad_version}",
        exporter_version=bad_version,
        include_legacy_devices_and_datasets=False,
    )
    resp = client.post(
        "/api/projects/import",
        files={"file": ("bad.pies.zip", pkg, "application/zip")},
        headers=headers,
    )
    assert resp.status_code == 400, resp.text
    err = resp.json()["error"]
    assert err["code"] == "PKG-IMP-001"
    reasons = err["params"]["reasons"]
    assert any(expected_fragment in r for r in reasons), reasons
    assert db.execute(select(ImportProposal)).scalars().all() == []


def test_v200_legacy_package_import_end_to_end_migration_and_isolation(
    client, db, engine  # noqa: F811
) -> None:
    """Real PG end-to-end import of a v2.0.0 package migrates all legacy constructs atomically
    without touching `schema_migrations` or other existing projects in the database."""
    owner = make_user(db, "e2e_other_owner")
    importer = make_user(db, "e2e_legacy_importer")

    # 1) Pre-seed schema_migrations sentinel + an unrelated existing project to verify isolation.
    with engine.begin() as conn:
        conn.execute(
            text(
                "CREATE TABLE IF NOT EXISTS schema_migrations ("
                "version TEXT PRIMARY KEY, applied_at TEXT NOT NULL)"
            )
        )
        conn.execute(text("DELETE FROM schema_migrations"))
        conn.execute(
            text(
                "INSERT INTO schema_migrations (version, applied_at) "
                "VALUES ('2.0.0', '2026-12-20T00:00:00+00:00')"
            )
        )

    other_pid = _create_project(client, owner, name="unrelated-existing-project")
    _setup_finance(client, owner, other_pid)
    _save_planning(client, owner, other_pid)
    other_before = project_domain.require_project(db, other_pid)
    other_draft_before = project_domain.require_current_draft(db, other_before)

    # 2) Build & propose a full v2.0.0 legacy package.
    legacy_planning = {
        "objective": {"sense": "minimize", "expression": "system.total_financial_cost"},
        "variables": {
            "hp_cap": {
                "device_ref": "grid_buy",
                "parameter": "max_import_power_kw",
                "lower_bound": "0",
                "upper_bound": "1000",
                "unit": "kW",
            }
        },
        "constraints": {
            "legacy_ratio_limit": {
                "type": "ratio",
                "expression": "hp_cap <= 500",
            }
        },
    }
    pkg = _build_legacy_v200_package(
        name="legacy-v200-full",
        exporter_version="2.0.0",
        profile_doc=_legacy_profile_doc("cn-legacy-e2e"),
        planning_doc=legacy_planning,
        include_legacy_devices_and_datasets=True,
    )

    headers = login_headers(client, importer)
    prop_resp = client.post(
        "/api/projects/import",
        files={"file": ("legacy-v200.pies.zip", pkg, "application/zip")},
        headers=headers,
    )
    assert prop_resp.status_code == 201, prop_resp.text
    proposal = prop_resp.json()["proposal"]
    summary = proposal["review_summary"]
    assert summary["configs"]["planning"]["present"] is True
    assert summary["migration"]["from_version"] == "2.0.0"
    assert summary["migration"]["pending_segments"] == ["2.1.0", "next"]
    assert summary["migration"]["deferred_planning_validation"] is True

    # 3) Confirm import -> triggers same-transaction release-segment migration + finalization.
    conf_resp = client.post(
        f"/api/projects/import/{proposal['id']}/confirm",
        headers=headers,
    )
    assert conf_resp.status_code == 201, conf_resp.text
    new_pid = conf_resp.json()["project"]["id"]
    assert new_pid != other_pid

    # 4) Verify migrated draft devices & datasets.
    db.expire_all()
    new_proj = project_domain.require_project(db, new_pid)
    new_draft = project_domain.require_current_draft(db, new_proj)
    draft_content = load_content_object(db, new_draft.content_object_id)
    devs_by_name = {d["name"]: d for d in draft_content["model"]["devices"]}

    # 4a) ies.price-series + pricing.ref -> ies.device-data (data_raw) + auto naive generator (data_full)
    grid_buy_pricing = devs_by_name["grid_buy"]["economics"]["energy_tariffs"][
        "electricity_import"
    ]["pricing"]
    assert "ref" not in grid_buy_pricing
    assert grid_buy_pricing["kind"] == "time_series"
    assert grid_buy_pricing["mode"] == "data_full"
    price_gen_vid = grid_buy_pricing["dataset_version_id"]
    assert isinstance(price_gen_vid, int)
    price_gen_ver = dataset_domain.get_version(db, price_gen_vid)
    assert price_gen_ver is not None
    price_gen_ds = dataset_domain.get_dataset(db, price_gen_ver.dataset_id)
    assert price_gen_ds is not None
    assert price_gen_ds.generator_recipe is not None
    assert price_gen_ds.generator_recipe["plugin_ref"] == "ies.data_generator.naive@2.0.0"
    assert price_gen_ver.quality_report["source_mode"] == "data_full"
    assert price_gen_ver.quality_report["row_count"] == 8760

    # Original price dataset was converted from ies.price-series -> ies.device-data (data_raw)
    all_proj_datasets = dataset_domain.list_datasets(db, new_pid)
    raw_price_ds = next(ds for ds in all_proj_datasets if ds.name == "legacy_price_24h")
    raw_price_ver = dataset_domain.get_latest_version(db, raw_price_ds.id)
    assert raw_price_ver is not None
    assert raw_price_ver.quality_report["schema"] == "ies.device-data"
    assert raw_price_ver.quality_report["source_mode"] == "data_raw"
    assert "price_object_id" not in raw_price_ver.quality_report

    # 4b) data_repeat load -> upgraded data_raw version + auto naive generator (data_full)
    load_binding = devs_by_name["el_load"]["predefined_interfaces"]["electricity_demand"]
    assert load_binding["mode"] == "data_full"
    load_gen_vid = load_binding["dataset_version_id"]
    assert isinstance(load_gen_vid, int)
    load_gen_ver = dataset_domain.get_version(db, load_gen_vid)
    assert load_gen_ver is not None
    load_gen_ds = dataset_domain.get_dataset(db, load_gen_ver.dataset_id)
    assert load_gen_ds is not None
    assert load_gen_ds.generator_recipe is not None
    assert load_gen_ds.generator_recipe["plugin_ref"] == "ies.data_generator.naive@2.0.0"
    assert load_gen_ver.quality_report["source_mode"] == "data_full"
    assert load_gen_ver.quality_report["row_count"] == 8760

    raw_load_ds = next(ds for ds in all_proj_datasets if ds.name == "legacy_load_24h")
    raw_load_latest = dataset_domain.get_latest_version(db, raw_load_ds.id)
    assert raw_load_latest is not None
    assert raw_load_latest.quality_report["source_mode"] == "data_raw"

    # 4c) monthly_daily -> unbound time_series
    monthly_pricing = devs_by_name["grid_monthly"]["economics"]["energy_tariffs"][
        "electricity_import"
    ]["pricing"]
    assert monthly_pricing["kind"] == "time_series"
    assert monthly_pricing["mode"] == "data_full"
    assert monthly_pricing["dataset_version_id"] is None

    # 4d) Legacy planning constraint `ratio` -> `scalar_relation`
    plan_resp = client.get(f"/api/projects/{new_pid}/planning-config", headers=headers)
    assert plan_resp.status_code == 200, plan_resp.text
    assert (
        plan_resp.json()["planning_config"]["constraints"]["legacy_ratio_limit"]["type"]
        == "scalar_relation"
    )

    # 4e) FinanceProfile backfilled (`usage` + `default_tax_categories`) & EffectiveFinance synced
    profile_row = configuration_domain.get_profile_row(db, new_proj.finance_profile_id)
    assert profile_row is not None
    assert profile_row.content["tax_categories"]["op_elec"]["usage"] == "general"
    assert profile_row.content["default_tax_categories"] == {
        "construction": "cap_equip",
        "energy_default": "op_elec",
    }
    eff_resp = client.get(f"/api/projects/{new_pid}/effective-finance", headers=headers)
    assert eff_resp.status_code == 200, eff_resp.text
    assert eff_resp.json()["effective_finance_config"]["default_tax_categories"] == {
        "construction": "cap_equip",
        "energy_default": "op_elec",
    }

    # 5) Verify schema_migrations watermark & existing unrelated project were NOT touched.
    with engine.connect() as conn:
        mig_rows = conn.execute(
            text("SELECT version, applied_at FROM schema_migrations ORDER BY version")
        ).fetchall()
    assert mig_rows == [("2.0.0", "2026-12-20T00:00:00+00:00")]

    other_after = project_domain.require_project(db, other_pid)
    other_draft_after = project_domain.require_current_draft(db, other_after)
    assert other_after.current_draft_id == other_before.current_draft_id
    assert other_after.effective_finance_revision == other_before.effective_finance_revision
    assert other_after.planning_revision == other_before.planning_revision
    assert other_draft_after.id == other_draft_before.id


def test_legacy_package_reuses_backfilled_profile_and_rejects_tampered_profile(
    client, db  # noqa: F811
) -> None:
    """Reusing an already-migrated profile in target DB succeeds and re-syncs effective_finance,
    while a same-id profile with tampered tax rates still fails with identity conflict."""
    admin = make_user(db, "prof_admin")
    importer = make_user(db, "prof_importer")

    # Pre-register an already-backfilled FinanceProfile in target DB.
    migrated_profile = _legacy_profile_doc("cn-shared-backfill")
    migrated_profile["tax_categories"]["op_elec"]["usage"] = "general"
    migrated_profile["default_tax_categories"] = {
        "construction": "cap_equip",
        "energy_default": "op_elec",
    }
    reg_resp = client.post(
        "/api/finance-profiles",
        json={"finance_profile": migrated_profile},
        headers=login_headers(client, admin),
    )
    assert reg_resp.status_code == 200, reg_resp.text
    existing_profile_row = configuration_domain.get_profile(db, "cn-shared-backfill")
    assert existing_profile_row is not None

    headers = login_headers(client, importer)

    # Part A: v2.0.0 package with pre-backfill profile (no other legacy items -> changed_count == 0)
    # must reuse existing_profile_row AND still re-sync effective_finance with default_tax_categories.
    compat_pkg = _build_legacy_v200_package(
        name="reuse-backfilled-profile",
        exporter_version="2.0.0",
        profile_doc=_legacy_profile_doc("cn-shared-backfill"),
        include_legacy_devices_and_datasets=False,
    )
    prop_a = client.post(
        "/api/projects/import",
        files={"file": ("compat.pies.zip", compat_pkg, "application/zip")},
        headers=headers,
    )
    assert prop_a.status_code == 201, prop_a.text
    conf_a = client.post(
        f"/api/projects/import/{prop_a.json()['proposal']['id']}/confirm",
        headers=headers,
    )
    assert conf_a.status_code == 201, conf_a.text
    pid_a = conf_a.json()["project"]["id"]

    db.expire_all()
    proj_a = project_domain.require_project(db, pid_a)
    assert proj_a.finance_profile_id == existing_profile_row.id
    eff_a = client.get(f"/api/projects/{pid_a}/effective-finance", headers=headers)
    assert eff_a.status_code == 200, eff_a.text
    assert eff_a.json()["effective_finance_config"]["default_tax_categories"] == {
        "construction": "cap_equip",
        "energy_default": "op_elec",
    }

    # Part B: v2.0.0 package with same profile_id but tampered income_tax.rate must fail identity conflict.
    projects_before_b = len(db.execute(select(Project)).scalars().all())
    tampered_pkg = _build_legacy_v200_package(
        name="tampered-profile-pkg",
        exporter_version="2.0.0",
        profile_doc=_legacy_profile_doc("cn-shared-backfill", income_tax_rate="0.20"),
        include_legacy_devices_and_datasets=False,
    )
    prop_b = client.post(
        "/api/projects/import",
        files={"file": ("tampered.pies.zip", tampered_pkg, "application/zip")},
        headers=headers,
    )
    assert prop_b.status_code == 201, prop_b.text
    conf_b = client.post(
        f"/api/projects/import/{prop_b.json()['proposal']['id']}/confirm",
        headers=headers,
    )
    assert conf_b.status_code == 400, conf_b.text
    reasons_b = conf_b.json()["error"]["params"]["reasons"]
    assert any("Profile 身份冲突" in r for r in reasons_b), reasons_b
    db.expire_all()
    assert len(db.execute(select(Project)).scalars().all()) == projects_before_b


def test_legacy_package_unmigratable_invalid_planning_rolls_back_atomically(
    client, db  # noqa: F811
) -> None:
    """A v2.0.0 package with a genuinely invalid planning config fails post-migration validation
    at `confirm_import` and rolls back the entire PG transaction cleanly (no dirty project row)."""
    importer = make_user(db, "rollback_legacy_importer")
    headers = login_headers(client, importer)

    broken_planning = {
        "objective": {"sense": "minimize", "expression": "system.total_financial_cost"},
        "variables": {},
        "constraints": {
            "bad_constraint": {
                "type": "totally_unknown_constraint_type",
                "lhs": "1",
                "operator": "<=",
                "rhs": "2",
            }
        },
    }
    pkg = _build_legacy_v200_package(
        name="broken-legacy-planning",
        exporter_version="2.0.0",
        profile_doc=_legacy_profile_doc("cn-legacy-broken"),
        planning_doc=broken_planning,
        include_legacy_devices_and_datasets=True,
    )
    prop_resp = client.post(
        "/api/projects/import",
        files={"file": ("broken.pies.zip", pkg, "application/zip")},
        headers=headers,
    )
    assert prop_resp.status_code == 201, prop_resp.text
    proposal_id = prop_resp.json()["proposal"]["id"]
    assert prop_resp.json()["proposal"]["review_summary"]["migration"][
        "deferred_planning_validation"
    ] is True

    projects_before = len(db.execute(select(Project)).scalars().all())
    conf_resp = client.post(f"/api/projects/import/{proposal_id}/confirm", headers=headers)
    assert conf_resp.status_code == 400, conf_resp.text
    err = conf_resp.json()["error"]
    assert err["code"] == "PKG-IMP-001"
    assert any("迁移后规划配置非法" in r for r in err["params"]["reasons"]), err["params"]["reasons"]

    # Verify full transactional rollback: no dirty project row, proposal stays proposed.
    db.expire_all()
    assert len(db.execute(select(Project)).scalars().all()) == projects_before
    prop_row = db.get(ImportProposal, proposal_id)
    assert prop_row is not None
    assert prop_row.status == "proposed"
    assert prop_row.project_id is None


@pytest.mark.parametrize(
    ("gen_options", "label"),
    [
        ({}, "no-accel-key"),
        ({"acceleration": {"mode": "on_demand_mutex"}}, "on-demand-mutex"),
    ],
)
def test_legacy_package_import_default_accel_calc_config_resolves_generator_and_solver(
    client, db, gen_options: dict[str, Any], label: str  # noqa: F811
) -> None:
    """End-to-end PG import of a legacy package with default acceleration aligns both
    ies.generator.milp@1.0.0 and ies.solver.highs@1.16.3 so both resolve cleanly without strategy."""
    importer = make_user(db, f"calc_mig_imp_{label.replace('-', '_')}")
    seed_official_stage_plugins(
        db,
        [importer],
        refs=("ies.generator.milp@1.0.0", "ies.solver.highs@1.16.3"),
    )
    headers = login_headers(client, importer)

    legacy_calc = {
        "schema": "ies.calculation-config",
        "schema_version": "1.0.0",
        "mode": "planning",
        "generator": "ies.generator.highs_milp@1.4.2",
        "solver": "ies.solver.highs@1.16.2",
        "algorithm": None,
        "evaluators": [],
        "precision": "medium",
        "time_limit_seconds": 600,
        "options": {
            "generator": dict(gen_options),
            "solver": {"threads": 2},
        },
        "seed": 7,
        "outputs": ["solution"],
    }
    pkg = _build_legacy_v200_package(
        name=f"legacy-calc-{label}",
        exporter_version="2.1.0",
        calculation_doc=legacy_calc,
        include_legacy_devices_and_datasets=False,
    )

    prop_resp = client.post(
        "/api/projects/import",
        files={"file": (f"legacy-{label}.pies.zip", pkg, "application/zip")},
        headers=headers,
    )
    assert prop_resp.status_code == 201, prop_resp.text
    proposal = prop_resp.json()["proposal"]
    assert proposal["review_summary"]["migration"]["pending_segments"] == ["next"]

    conf_resp = client.post(
        f"/api/projects/import/{proposal['id']}/confirm",
        headers=headers,
    )
    assert conf_resp.status_code == 201, conf_resp.text
    body = conf_resp.json()
    new_pid = body["project"]["id"]

    # Both migrated generator & solver resolve cleanly in plugin_compatibility
    pc = body["plugin_compatibility"]
    assert pc["failed_official"] == []
    assert pc["pending_items"] == []
    assert pc["report"]["compatible"] is True
    by_slot = {item["instance_key"]: item for item in pc["report"]["items"]}
    assert by_slot["calc_config:generator"]["stable_id"] == "ies.generator.milp"
    assert by_slot["calc_config:generator"]["instance_version"] == "1.0.0"
    assert by_slot["calc_config:generator"]["status"] == "compatible"
    assert by_slot["calc_config:solver"]["stable_id"] == "ies.solver.highs"
    assert by_slot["calc_config:solver"]["instance_version"] == "1.16.3"
    assert by_slot["calc_config:solver"]["status"] == "compatible"

    cfg_resp = client.get(f"/api/projects/{new_pid}/config", headers=headers)
    assert cfg_resp.status_code == 200, cfg_resp.text
    cfg = cfg_resp.json()["calculation_config"]
    assert cfg["generator"] == "ies.generator.milp@1.0.0"
    assert cfg["solver"] == "ies.solver.highs@1.16.3"
    assert cfg["options"]["generator"] == {}
    assert cfg["options"]["solver"] == {"threads": 2}
    assert "strategy" not in cfg["options"]["solver"]

    compat_resp = client.get(f"/api/projects/{new_pid}/plugin-compatibility", headers=headers)
    assert compat_resp.status_code == 200, compat_resp.text
    assert compat_resp.json()["compatible"] is True
