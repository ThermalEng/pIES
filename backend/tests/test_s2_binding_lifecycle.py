"""ADR-0022 — calculation-only dataset references across the project lifecycle."""

import csv
import io
import json
from pathlib import Path

import pytest
from auth_helpers import login_headers
from openpyxl import load_workbook
from stage_testkit import build_test_compute_plane
from task_testkit import submit_task
from test_dataset_api import make_csv
from test_f4_pipeline_switch import _save_and_submit, _setup_pipeline_env, _valid_12_config
from test_package_api import _download
from test_package_configs import _export_zip, _import_new_project, _rezip_mutate
from test_price_series_csv import _price_bytes
from test_worker_compute_chain import _claim, _run

from iesplan import configuration, dataset, tasks
from iesplan.api import datasets, exports, validation
from iesplan.application.datasets import create_dataset, upload_dataset_version
from iesplan.computation import (
    EVALUATION_REPORT_CONTRACT,
    StagePluginSpec,
    build_evaluator_registry,
)
from iesplan.computation.contracts.outputs import validate_evaluation_report_doc
from iesplan.computation.runtime.stage_runner import StageContainerDescriptor
from iesplan.core.schemas import load_diagnostic_messages
from iesplan.storage import list_refs

COLUMN = "electricity_demand"
DATA_COLUMN = {
    "type": "object",
    "additionalProperties": False,
    "required": ["dataset_id", "column"],
    "properties": {
        "dataset_id": {"type": ["integer", "string"]},
        "column": {"type": "string"},
    },
}
POWER_COLUMN = {
    **DATA_COLUMN,
    "data_reference": {"kind": "dataset_column", "unit_compatible_with": "MW"},
}
SPEC = StagePluginSpec(
    plugin_id="acme.evaluator.series",
    version="1.0.0",
    kind="evaluator",
    consumes=("ies.engineering-solution@1.0.0",),
    produces=(EVALUATION_REPORT_CONTRACT,),
    outputs=("solution", "metrics"),
    indicators=({"id": "peak", "label": {"zh-CN": "峰值", "en-US": "Peak"}, "unit": "kW"},),
    parameters_schema={
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "feed": DATA_COLUMN,
            "peak.rate": POWER_COLUMN,
            r"peak\rate": POWER_COLUMN,
            "peak": {
                "type": "object",
                "additionalProperties": False,
                "properties": {"rate": POWER_COLUMN},
            },
            "rate": {"type": "number", "unit": "kgCO2/kWh"},
            "extra": True,
            "items": {"type": "array"},
        },
        # The column structure and its binding annotation are intentionally separate.
        "allOf": [{"properties": {"feed": {"data_reference": {"kind": "dataset_column"}}}}],
    },
)


def _config(dataset_id, column=COLUMN, **extra):
    params = {"feed": {"dataset_id": dataset_id, "column": column}, "rate": 0.5, **extra}
    return _valid_12_config(evaluators=[{"evaluator": SPEC.ref, "parameters": params}])


@pytest.fixture
def project(tmp_path):
    env = _setup_pipeline_env(tmp_path, extra_evaluators=(SPEC,))
    client, db, user, pid = (env[k] for k in ("client", "db", "user", "pid"))
    try:
        for router in (datasets.router, exports.router, validation.router):
            client.app.include_router(router)
        env["headers"] = login_headers(client, user)
        env["url"] = f"/api/projects/{pid}"
        env["ds"] = create_dataset(db, pid, "Evaluator only", user_id=user.id)
        yield env
    finally:
        db.close()
        env["engine"].dispose()


def _upload(project, data, resolution="1h"):
    return upload_dataset_version(
        project["db"], project["ds"].id, resolution, data, {}, user_id=project["user"].id
    )


def _save(project, config):
    return project["client"].put(
        project["url"] + "/config",
        json={"calculation_config": config, "expected_revision": None},
        headers=project["headers"],
    )


def test_config_only_reference_delete_clone_and_package(project):
    """No canvas reference, task or evidence can bring this dataset into the package."""
    db, client, user, pid, ds, headers = (
        project[k] for k in ("db", "client", "user", "pid", "ds", "headers")
    )
    _upload(project, make_csv(n=8760, mode="data_full"))
    unbound = {"dataset_id": ds.id, "column": COLUMN}
    for extra in ({"extra": unbound}, {"items": [unbound]}):
        refused = _save(project, _config(ds.id, **extra))
        assert refused.status_code == 422
        assert refused.json()["error"]["params"]["reason"] == "unannotated_dataset_reference"
    saved = _save(project, _config(str(ds.id)))
    assert saved.status_code == 200, saved.text
    original = configuration.get_latest_calculation_config(db, pid).content
    assert original["evaluators"] == _config(ds.id)["evaluators"]
    blocked = client.delete(f"/api/projects/{pid}/datasets/{ds.id}", headers=headers)
    assert blocked.status_code == 409
    assert blocked.json()["error"]["code"] == "DATA-DAG-002"
    assert blocked.json()["error"]["params"]["referenced_by"] == "calculation_config"

    clone = client.post(f"/api/projects/{pid}/clone", json={"name": "Copy"}, headers=headers)
    assert clone.status_code == 201, clone.text
    archive = _export_zip(client, user, pid)
    imported, _ = _import_new_project(client, user, archive)
    for target in (clone.json()["project"]["id"], imported):
        (new_id,) = dataset.list_dataset_ids(db, target)
        assert new_id != ds.id
        assert dataset.get_latest_version(db, new_id) is not None
        copied = configuration.get_latest_calculation_config(db, target).content
        assert copied["evaluators"] == _config(new_id)["evaluators"]
    assert configuration.get_latest_calculation_config(db, pid).content == original

    for replacement, reason in (
        (_config(ds.id + 1000), "缺失对应数据集文件"),
        (_valid_12_config(evaluators=[]), "孤立数据集版本"),
    ):
        bad = _rezip_mutate(archive, {"calculation_config.json": json.dumps(replacement).encode()})
        resp = client.post(
            "/api/projects/import",
            files={"file": ("pkg.zip", bad, "application/zip")},
            headers=headers,
        )
        assert resp.status_code == 400, resp.text
        assert resp.json()["error"]["code"] == "PKG-IMP-001"
        assert reason in resp.json()["error"]["params"]["reasons"][0]


def test_changed_column_blocks_precheck_and_submission(project):
    _upload(project, make_csv(n=8760, mode="data_full"))
    saved = _save(project, _config(project["ds"].id))
    assert saved.status_code == 200, saved.text
    _upload(project, make_csv(n=8760, mode="data_full").replace(COLUMN.encode(), b"other"))
    resp = project["client"].post(project["url"] + "/validation/run", headers=project["headers"])
    assert resp.status_code == 200, resp.text
    report = resp.json()["report"]
    assert report["blocks_submit"]
    (diag,) = [d for d in report["diagnostics"] if d["code"] == "VALID-CONFIG-002"]
    assert diag["params"]["reason_code"] == "dataset_column_missing"
    status, body = submit_task(
        project["client"],
        project["pid"],
        project["user"],
        config={"config_revision": saved.json()["revision"]},
    )
    assert status == 400, body
    assert body["error"]["code"] == "TASK-REQ-007"
    assert body["error"]["params"]["reason"] == "dataset_column_missing"
    catalog = load_diagnostic_messages()
    missing = [
        key for section, key in (
            ("messages", diag["message_key"]),
            ("fix_hints", diag["fix_hint_key"]),
        ) if key not in catalog[section]
    ]
    assert not missing, missing


@pytest.mark.parametrize("column", [COLUMN, "price"])
def test_submit_checks_parameter_time_axis(project, column):
    from iesplan import dataset as dataset_domain
    from iesplan.storage import put_object

    if column == "price":
        raw_short = _price_bytes(["0,0.5", "1,0.7"], source_mode="data_full")
        obj_short = put_object(project["db"], raw_short, "text/csv", source_category="dataset")
        ver = dataset_domain.create_version(
            project["db"],
            dataset_id=project["ds"].id,
            fields={
                "step": {"type": "integer", "unit": "step"},
                "price": {"type": "float", "unit": "CNY/kWh"},
            },
            units={"step": "step", "price": "CNY/kWh"},
            created_by=project["user"].id,
            resolution="1h",
            quality_report={
                "schema": "ies.device-data",
                "schema_version": "1.0.0",
                "source_mode": "data_full",
                "resolution": "1h",
                "row_count": 2,
                "column_order": ["step", "price"],
                "ok": True,
                "diagnostics": [],
            },
            provenance={"source_category": "dataset"},
        )
        dataset_domain.add_file(
            project["db"],
            dataset_version_id=ver.id,
            object_id=obj_short.id,
            file_kind="data",
            format="csv",
            row_count=2,
            size_bytes=len(raw_short),
        )
        project["db"].commit()
        ds_id = project["ds"].id
    else:
        ds_30 = dataset_domain.create_dataset(
            project["db"],
            name="seed-30min",
            created_by=project["user"].id,
            project_id=project["pid"],
        )
        raw_30 = make_csv("30min", n=17520, mode="data_full")
        obj_30 = put_object(project["db"], raw_30, "text/csv", source_category="dataset")
        ver = dataset_domain.create_version(
            project["db"],
            dataset_id=ds_30.id,
            fields={"step": {"type": "integer", "unit": "step"}, COLUMN: {"type": "float", "unit": "kW"}},
            units={"step": "step", COLUMN: "kW"},
            created_by=project["user"].id,
            resolution="30min",
            quality_report={
                "schema": "ies.device-data",
                "schema_version": "1.0.0",
                "source_mode": "data_full",
                "resolution": "30min",
                "row_count": 17520,
                "ok": True,
                "diagnostics": [],
            },
            provenance={"source_category": "dataset"},
        )
        dataset_domain.add_file(
            project["db"],
            dataset_version_id=ver.id,
            object_id=obj_30.id,
            file_kind="data",
            format="csv",
            row_count=17520,
            size_bytes=len(raw_30),
        )
        project["db"].commit()
        ds_id = ds_30.id
    saved = _save(project, _config(ds_id, column))
    assert saved.status_code == 200, saved.text
    status, body = submit_task(
        project["client"],
        project["pid"],
        project["user"],
        config={"config_revision": saved.json()["revision"]},
    )
    assert status == 400, body
    assert body["error"]["code"] == "TASK-REQ-017", body
    assert body["error"]["params"]["param_path"] == "feed"
    if column == "price":
        assert body["error"]["params"]["series_point_count"] == 2
    else:
        assert body["error"]["params"]["dataset_resolution"] == "30min"


def _report():
    return {
        "schema": "ies.evaluation-report",
        "schema_version": "1.0.0",
        "evaluator": SPEC.ref,
        "title": {"zh-CN": "负荷报告", "en-US": "Load report"},
        "summary": {"zh-CN": "用电摘要", "en-US": "Demand summary"},
        "metrics": [{"id": "peak", "label": {"zh-CN": "峰值", "en-US": "Peak"}, "value": 12.5, "unit": "kW"}],
        "charts": [
            {
                "id": "trend",
                "title": {"zh-CN": "曲线"},
                "x_label": "step",
                "y_label": {"en-US": "Demand"},
                "y_unit": "kW",
                "series": [{"id": "load", "label": {"zh-CN": "负荷"}, "values": [12.5]}],
            }
        ],
        "tables": [
            {
                "id": "detail",
                "title": {"zh-CN": "逐项", "en-US": "Detail"},
                "columns": [
                    {"id": "source", "label": {"zh-CN": "来源", "en-US": "Source"}},
                    {"id": "count", "label": "N"},
                ],
                "rows": [[{"zh-CN": "电网", "en-US": "Grid"}, 2], [{"en-US": "Fallback"}, 1]],
            }
        ],
    }


@pytest.mark.parametrize("bad", [{}, {"fr": "Texte"}, {"zh-CN": 42}])
def test_report_rejects_invalid_localized_cells(bad):
    report = _report()
    report["tables"][0]["rows"][0][0] = bad
    with pytest.raises(ValueError, match="rows"):
        validate_evaluation_report_doc(report)


def _run_evaluator(project, tmp_path, tid, evaluate):
    descriptor = StageContainerDescriptor(
        plugin_id=SPEC.plugin_id,
        version=SPEC.version,
        kind=SPEC.kind,
        image="pies-plugin/acme.evaluator.series:1.0.0",
        entrypoint=("python3", "stage.py"),
    )
    plane = build_test_compute_plane(
        tmp_path / "stages",
        evaluator_registry=build_evaluator_registry((SPEC,)),
        extra_descriptors=(descriptor,),
        evaluator_handlers={f"test://{SPEC.ref}": evaluate},
    )
    assert _run(project["engine"], _claim(project["db"], tid), plane) == "completed"


def test_literal_and_nested_parameter_paths_reach_distinct_csv_files(project, tmp_path):
    db, ds, user = (project[k] for k in ("db", "ds", "user"))
    source = make_csv(n=8760, mode="data_full")
    first = _upload(project, source)
    other = create_dataset(db, project["pid"], "Second meter", user_id=user.id)
    second = upload_dataset_version(
        db, other.id, "1h", source.replace(b"0,100\n", b"0,900\n"), {}, user_id=user.id
    )
    first_ref = {"dataset_id": ds.id, "column": COLUMN}
    second_ref = {"dataset_id": other.id, "column": COLUMN}
    params = {"peak.rate": first_ref, "peak": {"rate": second_ref}, r"peak\rate": first_ref}
    config = _valid_12_config(evaluators=[{"evaluator": SPEC.ref, "parameters": params}])
    tid = _save_and_submit(project, config, idempotency_key="distinct-paths")
    snapshot = tasks.get_snapshot(db, tasks.get_task(db, tid).calc_snapshot_id)
    frozen = snapshot.extension_versions["parameter_series"]["evaluator:0"]
    assert set(snapshot.dataset_version_ids) == {first.id, second.id}
    assert {item["param_path"]: item["dataset_version_id"] for item in frozen} == {
        r"peak\.rate": first.id,
        "peak.rate": second.id,
        r"peak\\rate": first.id,
    }
    assert "MW" in snapshot.extension_versions["parameter_units"]["evaluator:0"]
    delivered = {}

    def evaluate(work_in, work_out):
        request = json.loads((work_in / "request.json").read_bytes())
        assert request["parameters"] == params
        assert request["unit_conversions"]["MW"]["to_si"] == 1e6
        entries = request["series_manifest"]["parameters"]
        assert len(entries) == len({e["slot"] for e in entries}) == 3
        for entry in entries:
            assert entry["path"] == f"series/parameters/{entry['slot']}.csv"
            with (work_in / entry["path"]).open() as f:
                rows = csv.DictReader(f)
                delivered[entry["param_path"]] = (entry["dataset_id"], float(next(rows)["value"]))
        (work_out / "evaluation_report.json").write_text(json.dumps(_report()), encoding="utf-8")

    _run_evaluator(project, tmp_path, tid, evaluate)
    assert delivered == {
        r"peak\.rate": (ds.id, 100),
        "peak.rate": (other.id, 900),
        r"peak\\rate": (ds.id, 100),
    }


def test_frozen_series_delivered_to_evaluator_and_localized_excel(project, tmp_path: Path):
    db, client, ds, headers = (project[k] for k in ("db", "client", "ds", "headers"))
    source = make_csv(n=8760, mode="data_full")
    v1 = _upload(project, source)
    tid = _save_and_submit(project, _config(ds.id), idempotency_key="frozen-series")
    snapshot = tasks.get_snapshot(db, tasks.get_task(db, tid).calc_snapshot_id)
    assert tuple(snapshot.dataset_version_ids) == (v1.id,)
    (binding,) = snapshot.extension_versions["parameter_series"]["evaluator:0"]
    assert binding["dataset_version_id"] == v1.id
    assert "kgCO2/kWh" in snapshot.extension_versions["parameter_units"]["evaluator:0"]
    refs = list_refs(db, int(binding["object_id"]))
    assert any(r.ref_type == "snapshot_ref" and r.ref_entity_id == str(snapshot.id) for r in refs)
    v2 = _upload(project, source.replace(b"0,100\n", b"0,900\n"))
    assert v2.id != v1.id
    seen = {}

    def evaluate(work_in, work_out):
        req = json.loads((work_in / "request.json").read_bytes())
        (entry,) = req["series_manifest"]["parameters"]
        seen["request"] = req
        with (work_in / entry["path"]).open() as f:
            seen["rows"] = list(csv.reader(f))
        (work_out / "evaluation_report.json").write_text(json.dumps(_report()), encoding="utf-8")

    _run_evaluator(project, tmp_path, tid, evaluate)
    req = seen["request"]
    (entry,) = req["series_manifest"]["parameters"]
    assert entry["path"] == f"series/parameters/{entry['slot']}.csv"
    assert (entry["param_path"], entry["dataset_id"], entry["column"], entry["unit"]) == (
        "feed",
        ds.id,
        COLUMN,
        "kW",
    )
    assert req["unit_conversions"]["kgCO2/kWh"]["to_si"] == pytest.approx(1 / 3_600_000)
    rows = seen["rows"]
    assert rows[0] == ["step", "value"]
    assert len(rows) == req["time_axis"]["point_count"] + 1
    assert [float(rows[i + 1][1]) for i in (0, 23, 24)] == [100, 123, 100]
    assert rows[-1][0] == str(len(rows) - 2)

    resp = client.get(project["url"] + f"/tasks/{tid}/result", headers=headers)
    assert resp.status_code == 200, resp.text
    result = resp.json()["result"]
    assert result["evaluation_reports"] == [_report()]
    url = project["url"] + "/exports/excel"
    for lang, labels in (
        ("zh", ("负荷报告", "用电摘要", "峰值", "逐项", "来源", "电网")),
        ("en", ("Load report", "Demand summary", "Peak", "Detail", "Source", "Grid")),
    ):
        export = client.post(
            url,
            json={"evidence_package_id": result["evidence"]["id"], "lang": lang},
            headers=headers,
        )
        assert export.status_code == 200, export.text
        status, content, _ = _download(client, url, export.json()["object_id"], headers)
        assert status == 200
        wb = load_workbook(io.BytesIO(content), read_only=True)
        sheet = wb[labels[0]]
        cells = {cell for row in sheet.values for cell in row}
        assert set(labels[1:]) | {12.5, 2, "Fallback", "N"} <= cells
        wb.close()
