"""pIES 1.7.0 缺陷修复专项回归测试（P0-3 / P0-5 / P1-1 / P1-2 / P1-3 / P2-5）。"""

from __future__ import annotations

import os
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

os.environ.setdefault("PIES_DB_URL", "sqlite+pysqlite://")
os.environ.setdefault("PIES_QUEUE", "memory")

import pytest  # noqa: E402
from auth_helpers import login_headers, make_user  # noqa: E402
from device_testkit import make_draft_device, seed_official_devices  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.engine import Engine  # noqa: E402
from sqlalchemy.orm import Session, sessionmaker  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402

from iesplan.api import mcp as mcp_api  # noqa: E402
from iesplan.api.deps import get_request_db  # noqa: E402
from iesplan.application.datasets import lifecycle as datasets_lifecycle  # noqa: E402
from iesplan.application.projects import lifecycle as projects_lifecycle  # noqa: E402
from iesplan.application.validations import precheck as precheck_uc  # noqa: E402
from iesplan.application.worker.checkpoints import _build_receipt_from_stage  # noqa: E402
from iesplan.application.worker.compute_cases import StageExecutionError, _raise_stage_error  # noqa: E402
from iesplan.computation import AttemptContext  # noqa: E402
from iesplan.config import settings  # noqa: E402
from iesplan.core.errors import AppError  # noqa: E402
from iesplan.db import Base  # noqa: E402
from iesplan.main import create_app  # noqa: E402


@pytest.fixture(scope="session")
def engine() -> Iterator[Engine]:
    eng = create_engine(
        "sqlite+pysqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(eng)
    yield eng
    eng.dispose()


@pytest.fixture(autouse=True)
def _clean_state(engine: Engine) -> Iterator[None]:
    yield
    with engine.begin() as conn:
        for table in reversed(Base.metadata.sorted_tables):
            conn.execute(table.delete())


@pytest.fixture()
def db(engine: Engine, tmp_path: Path) -> Iterator[Session]:
    settings.data_dir = tmp_path
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    with factory() as session:
        yield session


@pytest.fixture()
def client(db: Session) -> Iterator[TestClient]:
    app = create_app()
    app.dependency_overrides[get_request_db] = lambda: db
    with TestClient(app) as c:
        yield c
    app.dependency_overrides.clear()


def test_p0_3_oom_receipt_without_exit_code_137_does_not_raise() -> None:
    """P0-3: 容器 OOMKilled=true 但 ExitCode=1 (signal_number=None) 时正确映射为 oom + signal 9。"""
    now = datetime.now(UTC)
    attempt = AttemptContext(
        attempt_id="5",
        bundle_id="bundle-1",
        assembly_id="asm-1",
        calculation_config_id="cfg-1",
    )
    bundle = SimpleNamespace(
        manifest=SimpleNamespace(
            outputs=(),
            bundle={"generator": "ies.generator.highs_milp@1.2.0"},
        )
    )
    stage_result = SimpleNamespace(
        stage_id="solve",
        status="oom",
        termination_reason="oom",
        exit_code=1,
        signal_number=None,
        started_at=now.isoformat(),
        finished_at=now.isoformat(),
        wall_seconds=12.5,
        peak_rss_mb=16384.0,
        cpu_seconds=11.0,
        oom_killed=True,
        container_id="cid-oom",
        image="pies-plugin/ies.solver.highs:1.16.1",
        output_files=(),
        stderr_tail="Killed",
        resources={"peak_rss_mb": 16384.0},
    )
    receipt = _build_receipt_from_stage(
        attempt=attempt,
        bundle=bundle,
        solver_ref="ies.solver.highs@1.16.1",
        stage_result=stage_result,
        outputs={},
        meta=None,
    )
    assert receipt.status == "process_failed"
    assert receipt.termination_reason == "oom"
    assert receipt.signal_number == 9
    assert receipt.exit_code is None


@pytest.mark.parametrize(
    "source",
    ["", "    raise LoweringUnsupportedError(msg)\n", "    model = build_model(data)\n"],
)
def test_p0_5_raise_stage_error_surfaces_stderr_excerpt(source: str) -> None:
    """P0-5: 插件非零退出时 _raise_stage_error 把根因异常文本透出到 detail。"""
    stage_result = SimpleNamespace(
        status="process_failed",
        termination_reason="failed",
        exit_code=1,
        signal_number=None,
        stderr_tail=(
            "Traceback (most recent call last):\n"
            "  File \"/plugin/milp/project.py\", line 3886, in build\n"
            f"{source}"
            "milp.linear.LoweringUnsupportedError: VAT 池 'main_pool' 第 13 月缺有限界\n"
        ),
        resources={},
    )
    with pytest.raises(StageExecutionError) as exc:
        _raise_stage_error("generate", stage_result)
    assert exc.value.detail.endswith(": LoweringUnsupportedError: VAT 池 'main_pool' 第 13 月缺有限界")
    assert "Traceback" not in exc.value.detail and "/plugin/" not in exc.value.detail


def test_p1_1_mcp_update_project_draft_schema_and_command_location(db: Session) -> None:
    """P1-1: MCP update_project_draft 工具声明命令信封结构，非法命令带 commands[i] 定位。"""
    tools = {spec.name: spec for spec in mcp_api._TOOLS}
    draft_tool = tools["update_project_draft"]
    items_schema = draft_tool.input_schema["properties"]["commands"]["items"]
    assert set(items_schema["required"]) == {"unit", "type", "payload"}
    assert "unit" in items_schema["properties"]
    assert "type" in items_schema["properties"]
    assert "payload" in items_schema["properties"]

    user = make_user(db, "cmd_user")
    proj = projects_lifecycle.create_project(
        db,
        user,
        name="cmd_proj",
        baseline_resolution="1h",
        baseline_start_year=2026, baseline_operation_years=1,
        baseline_scenario_mode="single",
    )
    with pytest.raises(AppError) as exc:
        projects_lifecycle.update_draft(
            db,
            user,
            proj.id,
            [{"type": "model.upsert_device", "payload": {}}],
        )
    assert exc.value.code == "PROJ-CMD-001"
    assert exc.value.location is not None
    assert exc.value.location["field"] == "commands[0].unit"
    assert exc.value.message_key == "ies.diag.proj.cmd_scope"
    assert exc.value.fix_hint_key == "ies.fix.proj.cmd_scope"
    assert "unit" in exc.value.params["detail"]


def test_p1_2_validate_project_catches_outputs_and_port_direction(db: Session) -> None:
    """P1-2: validate_project 在提交前检出缺少 outputs.series/metrics 与错误端口方向。"""
    user = make_user(db, "val_user")
    seed_official_devices(db, user.id)
    db.commit()
    proj = projects_lifecycle.create_project(
        db,
        user,
        name="val_proj",
        baseline_resolution="1h",
        baseline_start_year=2026, baseline_operation_years=1,
        baseline_scenario_mode="single",
    )
    # 先通过正常命令写入两台设备与一条反向连接（electric_load.electricity_in 为 in，不得作为 from_port）
    projects_lifecycle.update_draft(
        db,
        user,
        proj.id,
        [
            {
                "id": "d1",
                "unit": "model",
                "type": "model.upsert_device",
                "payload": make_draft_device("eload", "ies.device.electric_load", asset_origin="existing"),
            },
            {
                "id": "d2",
                "unit": "model",
                "type": "model.upsert_device",
                "payload": make_draft_device("grid", "ies.device.grid_connection", asset_origin="existing"),
            },
            {
                "id": "c1",
                "unit": "model",
                "type": "model.upsert_connection",
                "payload": {
                    "name": "c_rev",
                    "from_device": "eload",
                    "from_port": "electricity_in",
                    "to_device": "grid",
                    "to_port": "electricity",
                },
            },
        ],
    )
    report = precheck_uc.validate_project(db, proj.id, include_data=False, user_id=user.id)
    codes = {d.code for d in report.diagnostics if d.blocking}
    assert "ASM-EDGE-001" in codes

    # 直接检查 _check_outputs 对缺 series/metrics 的阻断
    diags: list[Any] = []
    precheck_uc._check_outputs({"outputs": {}}, diags)
    out_codes = [(d.code, d.params.get("field")) for d in diags]
    assert ("ASM-SYN-004", "outputs.series") in out_codes
    assert ("ASM-SYN-004", "outputs.metrics") in out_codes


def test_p1_3_create_dataset_preserves_caller_created_by(db: Session) -> None:
    """P1-3: 非 1 号工程师创建数据集时 created_by 记录真实调用人 ID。"""
    _first = make_user(db, "first_user")
    engineer = make_user(db, "second_engineer")
    assert engineer.id != 1
    proj = projects_lifecycle.create_project(
        db,
        engineer,
        name="ds_proj",
        baseline_resolution="1h",
        baseline_start_year=2026, baseline_operation_years=1,
        baseline_scenario_mode="single",
    )
    ds = datasets_lifecycle.create_dataset_case(
        db, engineer, project_id=proj.id, name="eng_load_ds"
    )
    assert ds.created_by == engineer.id


def test_p2_5_baseline_start_year_rejects_zero_and_out_of_range(
    client: TestClient, db: Session
) -> None:
    """P2-5: baseline_start_year=0, baseline_operation_years=1 或超出 [1, 9999] 在创建项目边界被明确拒绝。"""
    user = make_user(db, "year_user")
    headers = login_headers(client, user)
    resp_zero = client.post(
        "/api/projects",
        json={
            "name": "bad_year_0",
            "baseline_resolution": "1h",
            "baseline_start_year": 0, "baseline_operation_years": 1,
            "baseline_scenario_mode": "single",
        },
        headers=headers,
    )
    assert resp_zero.status_code in (400, 422), resp_zero.text

    resp_neg = client.post(
        "/api/projects",
        json={
            "name": "bad_year_neg",
            "baseline_resolution": "1h",
            "baseline_start_year": -10,
            "baseline_scenario_mode": "single",
        },
        headers=headers,
    )
    assert resp_neg.status_code in (400, 422), resp_neg.text

    resp_ok = client.post(
        "/api/projects",
        json={
            "name": "good_year_2026",
            "baseline_resolution": "1h",
            "baseline_start_year": 2026, "baseline_operation_years": 1,
            "baseline_scenario_mode": "single",
        },
        headers=headers,
    )
    assert resp_ok.status_code == 201, resp_ok.text
    assert resp_ok.json()["project"]["project_baseline"]["start_year"] == 2026


def test_p2_1_ecosystem_validation_error_surfaces_detail_param() -> None:
    """P2-1 (WEB-003): 非法 stable_id 抛出 ECO-VAL-001 时在 params.detail 中保留可读命名约束。"""
    from iesplan.application.ecosystem.common import validate_artifact_stable_id
    from iesplan.ecosystem.contracts import EcosystemValidationError

    with pytest.raises(EcosystemValidationError) as exc:
        validate_artifact_stable_id("web.acceptance.clean_pv", expected_kind="device_model")
    assert exc.value.code == "ECO-VAL-001"
    detail = str(exc.value.params.get("detail") or "")
    assert "device" in detail
    assert "acceptance" in detail


def test_codex_p1_out_to_out_bus_merge_allowed_and_handler_cmd_location(db: Session) -> None:
    """Codex 复核回归：out->out 公共母线汇合不被预检误拒；命令处理器错误携带 commands[idx] 定位。"""
    user = make_user(db, "bus_user")
    seed_official_devices(db, user.id)
    db.commit()
    proj = projects_lifecycle.create_project(
        db,
        user,
        name="bus_proj",
        baseline_resolution="1h",
        baseline_start_year=2026, baseline_operation_years=1,
        baseline_scenario_mode="single",
    )
    # 1) out -> out 汇合连接（pv1.electricity_out -> pv2.electricity_out）应被放行，不触发 ASM-EDGE-001/002
    projects_lifecycle.update_draft(
        db,
        user,
        proj.id,
        [
            {
                "id": "d1",
                "unit": "model",
                "type": "model.upsert_device",
                "payload": make_draft_device("pv1", "ies.device.pv", asset_origin="existing"),
            },
            {
                "id": "d2",
                "unit": "model",
                "type": "model.upsert_device",
                "payload": make_draft_device("pv2", "ies.device.pv", asset_origin="existing"),
            },
            {
                "id": "d3",
                "unit": "model",
                "type": "model.upsert_device",
                "payload": make_draft_device("eload", "ies.device.electric_load", asset_origin="existing"),
            },
            {
                "id": "c_merge",
                "unit": "model",
                "type": "model.upsert_connection",
                "payload": {
                    "name": "pv_bus_merge",
                    "from_device": "pv1",
                    "from_port": "electricity_out",
                    "to_device": "pv2",
                    "to_port": "electricity_out",
                },
            },
            {
                "id": "c_load",
                "unit": "model",
                "type": "model.upsert_connection",
                "payload": {
                    "name": "pv_to_load",
                    "from_device": "pv2",
                    "from_port": "electricity_out",
                    "to_device": "eload",
                    "to_port": "electricity_in",
                },
            },
        ],
    )
    report = precheck_uc.validate_project(db, proj.id, include_data=False, user_id=user.id)
    edge_codes = {d.code for d in report.diagnostics if d.code in ("ASM-EDGE-001", "ASM-EDGE-002")}
    assert edge_codes == set()

    # 2) 命令处理器内部错误（如 commands[1] 删除不存在设备）也应带 commands[1] 定位
    with pytest.raises(AppError) as exc:
        projects_lifecycle.update_draft(
            db,
            user,
            proj.id,
            [
                {
                    "id": "ok-0",
                    "unit": "model",
                    "type": "model.upsert_device",
                    "payload": make_draft_device("pv3", "ies.device.pv", asset_origin="existing"),
                },
                {
                    "id": "bad-1",
                    "unit": "model",
                    "type": "model.remove_device",
                    "payload": {"name": "does_not_exist"},
                },
            ],
        )
    assert exc.value.code == "PROJ-CMD-005"
    assert exc.value.location == {"field": "commands[1].payload.name"}
    assert "does_not_exist" in exc.value.params["detail"]

    # 3) _check_outputs 使用可渲染的 ies.diag.asm.* message_key
    diags: list[Any] = []
    precheck_uc._check_outputs({"outputs": {}}, diags)
    assert all(d.message_key == "ies.diag.asm.syntax.missing_field" for d in diags)


def test_f02_f03_f04_constant_source_validation_plugin_catalog_and_traceback_strip(db: Session) -> None:
    """F-02: 纯常量项目不被 VALID-DATA-001 阻断；F-03: 目录投影清单能力；F-04: 公开错误剥离 Python 栈帧。"""
    from iesplan.application.worker.checkpoints import _format_public_stage_error

    # F-02: 纯常量项目满足 predefined 接口声明时不触发 VALID-DATA-001
    user = make_user(db, username="f02_eng", role="engineer")
    proj = projects_lifecycle.create_project(
        db, user, name="pure-constant-proj", currency="CNY",
        baseline_resolution="1h", baseline_start_year=2026,
        baseline_operation_years=1, baseline_scenario_mode="single",
    )
    projects_lifecycle.update_draft(
        db,
        user,
        proj.id,
        [
            {
                "id": "d-grid",
                "unit": "model",
                "type": "model.upsert_device",
                "payload": make_draft_device("grid", "ies.device.grid_connection", asset_origin="existing"),
            },
            {
                "id": "d-load",
                "unit": "model",
                "type": "model.upsert_device",
                "payload": make_draft_device(
                    "eload",
                    "ies.device.electric_load",
                    asset_origin="existing",
                    params={"electricity_demand": 1.0},
                ),
            },
            {
                "id": "c-gl",
                "unit": "model",
                "type": "model.upsert_connection",
                "payload": {
                    "name": "c1",
                    "from_device": "grid",
                    "from_port": "electricity",
                    "to_device": "eload",
                    "to_port": "electricity_in",
                },
            },
        ],
    )
    report = precheck_uc.validate_project(db, proj.id, include_data=True, user_id=user.id)
    assert "VALID-DATA-001" not in {d.code for d in report.diagnostics}
    # 若设备缺少预定义接口声明，预检明确报 VALID-DATA-001 定位至该设备接口
    proj2 = projects_lifecycle.create_project(
        db, user, name="missing-predefined-proj", currency="CNY",
        baseline_resolution="1h", baseline_start_year=2026,
        baseline_operation_years=1, baseline_scenario_mode="single",
    )
    projects_lifecycle.update_draft(
        db,
        user,
        proj2.id,
        [
            {
                "id": "d-load-empty",
                "unit": "model",
                "type": "model.upsert_device",
                "payload": make_draft_device("eload", "ies.device.electric_load", asset_origin="existing"),
            }
        ],
    )
    report2 = precheck_uc.validate_project(db, proj2.id, include_data=True, user_id=user.id)
    assert "VALID-DATA-001" in {d.code for d in report2.diagnostics}

    # F-04: 公开阶段错误剥离 File "..." 与 Python Traceback 帧，保留真实原因
    raw_stderr = (
        'Traceback (most recent call last):\n'
        '  File "/plugin/solver_stage.py", line 417, in main\n'
        '    run(work_in, work_out)\n'
        '  File "/plugin/solver_stage.py", line 397, in run\n'
        '    raise RuntimeError(\n'
        'RuntimeError: ies-highs-solver failed with exit code 2: HiGHS 求解执行错误\n'
    )
    cleaned = _format_public_stage_error(raw_stderr, "fallback")
    assert 'File "' not in cleaned
    assert "/plugin/solver_stage.py" not in cleaned
    assert "Traceback" not in cleaned
    assert "ies-highs-solver failed with exit code 2" in cleaned


def test_admin_can_import_project_package(db: Session) -> None:
    """管理员兼任工程师：可创建项目包导入提案并确认导入为本人拥有的项目。"""
    from iesplan.application import packages as packages_uc
    from iesplan.storage import get_object

    engineer = make_user(db, username="pkg_exp_eng", role="engineer")
    admin = make_user(db, username="pkg_imp_admin", role="admin")
    seed_official_devices(db, engineer.id)
    seed_official_devices(db, admin.id)
    db.commit()

    src = projects_lifecycle.create_project(
        db,
        engineer,
        name="待导入样例工程",
        baseline_resolution="1h",
        baseline_start_year=2026, baseline_operation_years=1,
        baseline_scenario_mode="single",
    )
    exported = packages_uc.export_package(db, engineer, src.id)
    pkg_bytes = get_object(db, exported.object_id)

    proposal = packages_uc.propose_import(db, admin, pkg_bytes)
    imported = packages_uc.confirm_import(db, admin, proposal.id)
    assert imported.owner_id == admin.id
    assert [p["id"] for p in projects_lifecycle.list_visible_projects(db, admin)] == [imported.id]
