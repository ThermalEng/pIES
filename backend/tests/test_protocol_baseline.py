"""HTTP 响应契约与静态门禁测试。

使用 SQLite 内存库与当前插件夹具准备项目，经 create_app() 的公开 HTTP
入口断言错误信封、各域成功响应包装键与请求体校验。业务行为回归分别由
test_auth_api、test_project_api、test_dataset_api、test_config_api、
test_tasks_api、test_results_api、test_package_api 覆盖。

错误响应固定为 {"error": {code, message_key, severity, blocking, params,
location, fix_hint_key, ref_ids}}；成功响应按各域公开契约保留命名包装键。
静态 AST 门禁检查同一端点的裸返回与包装返回是否混用。
"""

from __future__ import annotations

import ast
import os
from collections.abc import Iterator
from pathlib import Path

os.environ.setdefault("IESPLAN_DB_URL", "sqlite+pysqlite://")
os.environ.setdefault("IESPLAN_QUEUE", "memory")

import pytest  # noqa: E402
from auth_helpers import make_user  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.engine import Engine  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402

from iesplan.api.deps import get_request_db  # noqa: E402
from iesplan.dataset.persistence import DatasetVersion  # noqa: E402,F401
from iesplan.db import Base  # noqa: E402
from iesplan.identity.persistence import User  # noqa: E402,F401
from iesplan.main import create_app  # noqa: E402
from iesplan.storage.persistence import StoredObject  # noqa: E402,F401
from iesplan.tasks.persistence import Task  # noqa: E402,F401

PASSWORD = "Test12345"

#: 标准错误信封内层 8 字段精确集合(宪法 §8.3, core/errors.error_envelope 权威)
ERROR_FIELDS = {
    "code",
    "message_key",
    "severity",
    "blocking",
    "params",
    "location",
    "fix_hint_key",
    "ref_ids",
}


# ---------------------------------------------------------------------------
# 测试环境(与 test_security_regression 同构)
# ---------------------------------------------------------------------------


@pytest.fixture(scope="session")
def engine() -> Iterator[Engine]:
    """会话级 SQLite 内存引擎(StaticPool: 所有会话共享同一连接)。"""
    eng = create_engine(
        "sqlite+pysqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(eng)
    yield eng
    eng.dispose()


@pytest.fixture()
def db(engine: Engine) -> Iterator[Session]:
    """每个测试独立事务起点(共用同一连接, 测试间数据保留)。"""
    with Session(engine, expire_on_commit=False) as session:
        yield session


@pytest.fixture()
def client(db: Session) -> Iterator[TestClient]:
    """挂载全部业务路由的应用测试客户端(get_request_db 替换为内存 SQLite)。

    raise_server_exceptions=False: 500 未捕获异常路径以 HTTP 响应断言,
    不向上抛异常。
    """
    app = create_app()

    def _override_request_db() -> Iterator[Session]:
        yield db

    app.dependency_overrides[get_request_db] = _override_request_db

    with TestClient(app, raise_server_exceptions=False) as c:
        yield c


# ---------------------------------------------------------------------------
# 辅助
# ---------------------------------------------------------------------------


def _login(client: TestClient, username: str, password: str = PASSWORD) -> str:
    """真实登录返回窗口凭证(TestClient 同时持有会话 Cookie)。"""
    resp = client.post("/api/auth/login", json={"username": username, "password": password})
    assert resp.status_code == 200, resp.text
    return resp.json()["token"]


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _save_config(client: TestClient, token: str, pid: int) -> int:
    """保存一份计算配置, 返回 revision(计算任务提交绑定用)。"""
    resp = client.put(
        f"/api/projects/{pid}/config",
        json={"calculation_config": _CALC_PAYLOAD, "expected_revision": None},
        headers=_bearer(token),
    )
    assert resp.status_code == 200, resp.text
    return resp.json()["revision"]


def _create_project(client: TestClient, token: str, name: str) -> int:
    """通过 API 创建项目, 返回 project_id(显式携带默认基线)。"""
    resp = client.post(
        "/api/projects",
        json={
            "name": name,
            "baseline_resolution": "1h",
            "baseline_start_year": 2026,
            "baseline_scenario_mode": "single",
        },
        headers=_bearer(token),
    )
    assert resp.status_code == 201, resp.text
    return resp.json()["project"]["id"]


def _declare_explicit_calc(
    client: TestClient, db: Session, token: str, pid: int, user_id: int,
) -> None:
    """计算任务提交前置: 显式计算声明 + 显式财务引用 + 夹具设备/规划 + 显式装配两节。

    现行装配边界要求无静默默认: mode/generator/solver/time_axis 缺一即
    阻断(ASM-CONV-001), finance_binding/tariff_bindings 缺节即阻断；
    planning 为冻结规划修订的确定性投影(公共契约要求至少一个变量，
    故需一台夹具电池设备承载变量 device_ref；PV 无汇会被 ASM-SOLV-002
    拦截，此处不用)。与 test_tasks_api.EXPLICIT_CALC_PATCH 同值。
    仅需提交计算任务的用例调用; PUT /config(计算配置 revision)不推进草稿修订号。
    """
    resp = client.put(
        f"/api/projects/{pid}/draft",
        json={"expected_revision": 1, "commands": [{
            "id": "c-calc", "unit": "config", "type": "config.patch",
            "payload": {
                "mode": "fixed_operation",
                "generator": "ies.generator.highs_milp@1.1.0",
                "solver": "ies.solver.highs@1.16.1",
                "time_axis": {"resolution": "1h", "start": "2025-01-01T00:00:00Z"},
            },
        }]},
        headers=_bearer(token),
    )
    assert resp.status_code == 200, resp.text
    revision = resp.json()["revision"]

    from assembly_fixture import declare_compute_device, save_compute_planning
    from test_config_revisions import PROFILE_PAYLOAD

    from iesplan.application import configuration as config_cases

    config_cases.register_finance_profile(db, dict(PROFILE_PAYLOAD), user_id)
    config_cases.set_project_finance_profile(
        db, pid, PROFILE_PAYLOAD["profile"]["id"], user_id
    )
    device_ref, revision = declare_compute_device(client, pid, _bearer(token))
    save_compute_planning(db, pid, user_id, device_ref)
    # 无意图计算任务的装配声明占位(机械测试用；真实项目声明真实目标/绑定)。
    resp = client.put(
        f"/api/projects/{pid}/draft",
        json={"expected_revision": revision, "commands": [
            {
                "id": "c-finbind", "unit": "assembly",
                "type": "assembly.set_finance_binding",
                "payload": {"instances": {device_ref: {"type": "none"}}},
            },
            {
                "id": "c-tariff", "unit": "assembly",
                "type": "assembly.set_tariff_bindings",
                "payload": {"bindings": {}},
            },
        ]},
        headers=_bearer(token),
    )
    assert resp.status_code == 200, resp.text


def _add_device(client: TestClient, token: str, pid: int) -> None:
    """添加一台光伏设备(使默认配置产生可校验的容量变量)。

    2.0 唯一建模面: 经草稿语义命令写入名键设备。
    """
    view = client.get(f"/api/projects/{pid}", headers=_bearer(token)).json()
    revision = view["draft"]["revision"]
    resp = client.put(
        f"/api/projects/{pid}/draft",
        json={
            "expected_revision": revision,
            "commands": [
                {
                    "id": "proto-add-pv1",
                    "unit": "model",
                    "type": "model.upsert_device",
                    "payload": {
                        "name": "PV1",
                        "device_type": "ies.device.pv",
                        "kind": "new",
                        "params": {},
                    },
                }
            ],
        },
        headers=_bearer(token),
    )
    assert resp.status_code == 200, resp.text


def _make_small_csv(n: int = 10) -> bytes:
    """行数不足的标准 CSV(触发 DATA-META-003 阻断诊断 → DATA-VAL-001)。"""
    lines = [
        "timestamp,e_load,h_load,c_load,t_ambient,ghi,electricity_price,grid_emission_factor"
    ]
    for i in range(n):
        lines.append(
            f"2025-01-{(i % 28) + 1:02d} 00:{(i % 60):02d},"
            f"{100.0 + i},{50.0},{30.0},{15.0},{0.0},{0.6},{0.581}"
        )
    return ("\n".join(lines) + "\n").encode("utf-8")


def assert_error_envelope(
    resp, status: int, *, code: str | None = None, message_key: str | None = None
) -> dict:
    """断言非 2xx 响应为标准错误信封(字段集精确, 不多不少)。"""
    assert resp.status_code == status, f"{status} 期望, 实际 {resp.status_code}: {resp.text}"
    body = resp.json()
    # 顶层键集精确 == {"error"}(无 detail/ok 等杂键)
    assert set(body) == {"error"}, f"顶层键集漂移: {sorted(body)}"
    err = body["error"]
    # error 内层 8 字段精确集合(不多不少)
    assert set(err) == ERROR_FIELDS, f"错误信封字段集漂移: {sorted(err)}"
    assert isinstance(err["message_key"], str) and err["message_key"], "message_key 必须为非空字符串"
    if code is not None:
        assert err["code"] == code, f"code 期望 {code}, 实际 {err['code']}"
    if message_key is not None:
        assert err["message_key"] == message_key, (
            f"message_key 期望 {message_key}, 实际 {err['message_key']}"
        )
    return err


#: 合法 14 字段 CalculationConfig(与 test_config_api 同构的最小有效载荷)
_CALC_PAYLOAD: dict = {
    "schema": "ies.calculation-config",
    "schema_version": "1.0.0",
    "mode": "planning",
    "predictions": [],
    "generator": "ies.generator.highs_milp@1.1.0",
    "solver": "ies.solver.highs@1.16.1",
    "algorithm": None,
    "evaluators": [],
    "precision": "medium",
    "time_limit_seconds": 600,
    "options": {"generator": {}, "solver": {}},
    "seed": None,
    "outputs": ["solution"],
}


# ---------------------------------------------------------------------------
# 1. 错误信封形状: 全库错误路径
# ---------------------------------------------------------------------------


def test_error_envelope_shape_all_error_paths(
    client: TestClient, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """全库代表性错误路径均输出标准 8 字段信封, 字段集精确。"""
    make_user(db, "proto_owner")
    make_user(db, "proto_viewer")
    make_user(db, "proto_admin", role="admin")
    owner_tok = _login(client, "proto_owner")
    viewer_tok = _login(client, "proto_viewer")
    admin_tok = _login(client, "proto_admin")

    # config PUT 422: 不完整 CalculationConfig 触发输入校验失败。
    pid = _create_project(client, owner_tok, "协议项目")
    _add_device(client, owner_tok, pid)
    resp = client.put(
        f"/api/projects/{pid}/config",
        json={"calculation_config": {"mode": "planning"}, "expected_revision": None},
        headers=_bearer(owner_tok),
    )
    err = assert_error_envelope(resp, 422, code="CONFIG-VAL-001")
    assert err["blocking"] is True
    assert isinstance(err["params"].get("detail"), str)

    # --- 2) datasets 上传 400(DATA-VAL-001): 行数不足 → DATA-META-003 ---
    resp = client.post(
        f"/api/projects/{pid}/datasets",
        json={"name": "坏数据"},
        headers=_bearer(owner_tok),
    )
    assert resp.status_code == 201, resp.text
    ds_id = resp.json()["dataset"]["id"]
    resp = client.post(
        f"/api/projects/{pid}/datasets/{ds_id}/versions",
        data={"resolution": "1h", "utc_offset_minutes": "480"},
        files={"file": ("small.csv", _make_small_csv(n=10), "text/csv")},
        headers=_bearer(owner_tok),
    )
    err = assert_error_envelope(resp, 400, code="DATA-VAL-001")
    codes = [d["code"] for d in err["params"]["diagnostics"]]
    assert "DATA-META-003" in codes

    # --- 5) 404 路由未找到(API-NF-001) ---
    resp = client.get("/api/no-such-route")
    assert_error_envelope(resp, 404, code="API-NF-001", message_key="ies.error.route_not_found")

    # --- 6) 500 未捕获异常(API-500-001): 注入端点抛未捕获 RuntimeError ---
    # 列表端点经 application.projects 公开门面, 注入点跟随门面。
    monkeypatch.setattr(
        "iesplan.application.projects.list_visible_projects",
        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")),
    )
    resp = client.get("/api/projects", headers=_bearer(owner_tok))
    assert_error_envelope(resp, 500, code="API-500-001", message_key="ies.error.internal")

    # --- 7) 403 权限(PERM-DENIED-001): viewer 写项目(config PUT) ---
    resp = client.put(
        f"/api/projects/{pid}/config",
        json={"calculation_config": _CALC_PAYLOAD, "expected_revision": None},
        headers=_bearer(viewer_tok),
    )
    assert_error_envelope(resp, 403, code="PERM-DENIED-001", message_key="ies.diag.perm.denied")

    # --- 8) 401 未认证(AUTH-REQ-001): 匿名客户端(主 client 已带会话 Cookie) ---
    with TestClient(client.app, raise_server_exceptions=False) as anon:
        resp = anon.get("/api/projects")
    assert_error_envelope(resp, 401, code="AUTH-REQ-001", message_key="ies.diag.auth.required")

    # --- 9) 业务错误 A: 任务不存在 404(RES-MISS-003) ---
    resp = client.get(f"/api/projects/{pid}/tasks/999999", headers=_bearer(owner_tok))
    err = assert_error_envelope(resp, 404, code="RES-MISS-003")
    assert err["location"] == {"object_type": "task", "object_id": 999999}

    # --- 10) 业务错误 B: 数据集不存在 404(RES-MISS-003, 归属校验) ---
    resp = client.get(f"/api/projects/{pid}/datasets/999999", headers=_bearer(owner_tok))
    assert_error_envelope(resp, 404, code="RES-MISS-003")

    # --- 12) 业务错误 D: 登录失败 401(AUTH-LOGIN-001, 统一文案) ---
    resp = client.post("/api/auth/login", json={"username": "proto_owner", "password": "wrong-pass"})
    assert_error_envelope(resp, 401, code="AUTH-LOGIN-001", message_key="ies.diag.auth.login_failed")

    with TestClient(client.app, raise_server_exceptions=False) as anon:
        assert_error_envelope(anon.get("/api/auth/me"), 401, code="AUTH-REQ-001")

    # 注册重名冲突也必须使用标准信封。
    resp = client.put(
        "/api/auth/settings",
        json={"registration_enabled": True},
        headers=_bearer(admin_tok),
    )
    assert resp.status_code == 200, resp.text
    resp = client.post(
        "/api/auth/register", json={"username": "proto_owner", "password": PASSWORD},
    )
    assert_error_envelope(resp, 409, code="AUTH-USER-002")


# ---------------------------------------------------------------------------
# 2. 成功响应包装键锁定
# ---------------------------------------------------------------------------


def _assert_wrapper(resp, expected: set[str]) -> dict:
    """断言 2xx 响应顶层键集与期望精确一致。"""
    assert resp.status_code < 300, f"{resp.status_code}: {resp.text}"
    body = resp.json()
    assert set(body) == expected, f"包装键漂移: 期望 {sorted(expected)}, 实际 {sorted(body)}"
    return body


def test_success_wrappers_projects_domain(client: TestClient, db: Session) -> None:
    """projects 域: 创建、列表、详情与版本列表包装键锁定。"""
    make_user(db, "wrap_proj")
    tok = _login(client, "wrap_proj")
    resp = client.post(
        "/api/projects",
        json={
            "name": "包装项目",
            "baseline_resolution": "1h",
            "baseline_start_year": 2026,
            "baseline_scenario_mode": "single",
        },
        headers=_bearer(tok),
    )
    assert resp.status_code == 201, resp.text
    body = _assert_wrapper(resp, {"project", "my_role"})
    _assert_wrapper(client.get("/api/projects", headers=_bearer(tok)), {"projects"})
    pid = body["project"]["id"]
    view = _assert_wrapper(
        client.get(f"/api/projects/{pid}", headers=_bearer(tok)),
        {"project", "draft", "versions", "my_role"},
    )
    assert isinstance(view["draft"], dict) and "revision" in view["draft"]
    assert isinstance(view["my_role"], str)
    _assert_wrapper(client.get(f"/api/projects/{pid}/versions", headers=_bearer(tok)), {"versions"})


def test_success_wrappers_tasks_results_domain(client: TestClient, db: Session) -> None:
    """tasks/results 域: 当前任务列表与结果视图包装键锁定。"""
    from stage_testkit import seed_official_stage_plugins

    user = make_user(db, "wrap_task")
    seed_official_stage_plugins(db, [user])
    tok = _login(client, "wrap_task")
    pid = _create_project(client, tok, "任务包装项目")
    _declare_explicit_calc(client, db, tok, pid, user.id)
    rev = _save_config(client, tok, pid)
    resp = client.post(
        f"/api/projects/{pid}/tasks",
        json={"task_type": "calc", "config": {"config_revision": rev}, "evaluation": {
                "evaluation_years": 1, "construction_period": 0,
                "operation_years": 1, "discount_rate": 0.08,
                "construction_payments": [{"t": 0, "ratio": 1}],
                "maintenance_expenses": [],
            }, "idempotency_key": "wrap-task-1"}, headers=_bearer(tok),
    )
    assert resp.status_code == 201, resp.text
    body = _assert_wrapper(resp, {"hint", "replayed", "task"})
    assert body["replayed"] is False
    task_id = body["task"]["id"]
    _assert_wrapper(
        client.get(f"/api/projects/{pid}/tasks/{task_id}", headers=_bearer(tok)), {"task"},
    )
    _assert_wrapper(
        client.get(f"/api/projects/{pid}/planning-config", headers=_bearer(tok)),
        {"planning_config", "revision"},
    )
    listing = _assert_wrapper(
        client.get(f"/api/projects/{pid}/tasks", headers=_bearer(tok)),
        {"items", "next_cursor"},
    )
    assert isinstance(listing["items"], list)
    assert [task["id"] for task in listing["items"]] == [task_id]
    result = _assert_wrapper(
        client.get(f"/api/projects/{pid}/tasks/{task_id}/result", headers=_bearer(tok)),
        {"result"},
    )
    assert result["result"]["evidence_status"] == "no_evidence"
    assert client.get(
        f"/api/projects/{pid}/tasks/{task_id}/result/assessments", headers=_bearer(tok)
    ).status_code == 404


def test_success_wrappers_config_validation_model_domain(client: TestClient, db: Session) -> None:
    """配置、校验报告与设备目录的当前包装键。"""
    from stage_testkit import seed_official_stage_plugins

    user = make_user(db, "wrap_cfg")
    seed_official_stage_plugins(db, [user])
    tok = _login(client, "wrap_cfg")
    pid = _create_project(client, tok, "配置包装项目")
    _add_device(client, tok, pid)

    resp = client.get(f"/api/projects/{pid}/config", headers=_bearer(tok))
    assert resp.status_code == 404, resp.text
    resp = client.put(
        f"/api/projects/{pid}/config",
        json={"calculation_config": _CALC_PAYLOAD, "expected_revision": None},
        headers=_bearer(tok),
    )
    _assert_wrapper(resp, {"calculation_config", "revision"})
    cfg = _assert_wrapper(
        client.get(f"/api/projects/{pid}/config", headers=_bearer(tok)),
        {"calculation_config", "revision"},
    )
    assert cfg["revision"] == 1
    assert cfg["calculation_config"] == _CALC_PAYLOAD
    _assert_wrapper(client.get("/api/finance-profiles", headers=_bearer(tok)), {"items", "count"})
    _assert_wrapper(
        client.post(f"/api/projects/{pid}/validation/run", headers=_bearer(tok)),
        {"report", "stored"},
    )
    registry = _assert_wrapper(client.get("/api/registry/device-types", headers=_bearer(tok)), {"items"})
    assert isinstance(registry["items"], list)
    _assert_wrapper(client.get(f"/api/projects/{pid}/validation", headers=_bearer(tok)), {"report", "stored"})


def test_success_wrappers_datasets_auth_admin_domain(client: TestClient, db: Session) -> None:
    """数据集、认证与管理端点的当前包装键。"""
    make_user(db, "wrap_ds")
    make_user(db, "wrap_adm", role="admin")
    tok = _login(client, "wrap_ds")
    adm_tok = _login(client, "wrap_adm")
    pid = _create_project(client, tok, "数据集包装项目")

    # 数据集创建、列表与详情。
    resp = client.post(f"/api/projects/{pid}/datasets", json={"name": "D1"}, headers=_bearer(tok))
    assert resp.status_code == 201, resp.text
    dataset = _assert_wrapper(resp, {"dataset"})["dataset"]
    _assert_wrapper(client.get(f"/api/projects/{pid}/datasets", headers=_bearer(tok)), {"datasets"})
    _assert_wrapper(
        client.get(f"/api/projects/{pid}/datasets/{dataset['id']}", headers=_bearer(tok)),
        {"dataset", "versions"},
    )

    # auth(登录响应是 AuthResponse 模型; 登出为 {"ok"})
    resp = client.post("/api/auth/login", json={"username": "wrap_ds", "password": PASSWORD})
    _assert_wrapper(resp, {"token", "token_type", "user"})
    resp = client.post("/api/auth/logout", headers=_bearer(adm_tok))
    _assert_wrapper(resp, {"ok"})

    # admin / objects(重新登录被登出的管理员)
    adm_tok = _login(client, "wrap_adm")
    _assert_wrapper(client.get("/api/auth/users", headers=_bearer(adm_tok)), {"users"})
    _assert_wrapper(
        client.get("/api/admin/storage", headers=_bearer(adm_tok)),
        {"objects", "refs", "capacity", "cleanup_candidates", "healthy"},
    )
    _assert_wrapper(client.get("/api/admin/audit", headers=_bearer(adm_tok)), {"items", "next_cursor"})


# ---------------------------------------------------------------------------
# 3. 裸返回 vs 包装返回双重形状门禁(静态 AST 扫描)
# ---------------------------------------------------------------------------

API_DIR = Path(__file__).resolve().parent.parent / "iesplan" / "api"


def _route_handler_functions() -> Iterator[tuple[Path, ast.FunctionDef | ast.AsyncFunctionDef]]:
    """遍历 backend/iesplan/api/ 中带路由装饰器的端点函数。"""
    for path in sorted(API_DIR.glob("*.py")):
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except (OSError, SyntaxError):
            continue
        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for deco in node.decorator_list:
                if (
                    isinstance(deco, ast.Call)
                    and isinstance(deco.func, ast.Attribute)
                    and isinstance(deco.func.value, ast.Name)
                    and deco.func.value.id in ("router", "config_router", "registry_router", "model_router")
                ):
                    yield path, node
                    break


def _dict_literal_keys(node: ast.AST) -> set[str] | None:
    """dict 字面量顶层字符串键集合; 非 dict 字面量返回 None。"""
    if isinstance(node, ast.Dict):
        keys: set[str] = set()
        for k in node.keys:
            if isinstance(k, ast.Constant) and isinstance(k.value, str):
                keys.add(k.value)
        return keys
    return None


def _response_shape_keys(return_node: ast.Return) -> set[str] | None:
    """return 语句对应的 JSON 响应形状键集(dict 字面量 / JSONResponse(content={...})。

    间接返回(return 服务调用结果/变量)无法静态判定 → None(视为未约束)。
    """
    value = return_node.value
    if value is None:
        return None
    keys = _dict_literal_keys(value)
    if keys is not None:
        return keys
    # JSONResponse(content={...}) / Response 的 dict 字面量内容
    if isinstance(value, ast.Call) and isinstance(value.func, ast.Name) and value.func.id in (
        "JSONResponse",
        "Response",
    ):
        for kw in value.keywords:
            if kw.arg == "content":
                return _dict_literal_keys(kw.value)
        return None
    return None


def _collect_shapes(func: ast.FunctionDef | ast.AsyncFunctionDef) -> list[set[str]]:
    """函数内全部可静态判定的响应形状键集(去重)。"""
    shapes: list[set[str]] = []
    for node in ast.walk(func):
        if isinstance(node, ast.Return):
            keys = _response_shape_keys(node)
            if keys is not None and keys not in shapes:
                shapes.append(keys)
    return shapes


def test_no_bare_vs_wrapped_duplication() -> None:
    """门禁: 同一端点函数的所有响应形状键集必须相互可比较(子集/超集)。

    判定规则: 两个形状键集 A、B 违规 ⇔ 各自含有对方没有的键且互不为子集
    (即差集 A−B 与 B−A 均非空)。「互为子集」视为同一形状家族(分支仅附带/缺少
    可选项, 如 unlock-task 的 queued 分支多一个 message 键), 不构成
    「有时裸返回、有时包装返回」的两版响应。

    实现选型说明(为何 AST 而非运行时):
    - AST 覆盖 api 包内全部端点函数(含未被本套件调用的), 运行时只能覆盖
      实际调用的路径 —— 门禁要防的是「未来新增分支引入第二形状」, 静态扫描
      在 CI 中对整个包生效;
    - 对本套件实测过的端点, 精确键集断言(第 2 节)已锁形状, 两者互补。

    局限: 间接返回(return 服务调用结果)无法静态判定, 跳过(形状由服务层
    返回, 键集断言覆盖实测端点)。
    """
    violations: list[tuple[str, int, list[set[str]]]] = []
    scanned = 0
    for path, func in _route_handler_functions():
        shapes = _collect_shapes(func)
        if not shapes:
            continue
        scanned += 1
        for i, a in enumerate(shapes):
            for b in shapes[i + 1 :]:
                if a - b and b - a:  # 互不为子集 → 两版响应
                    violations.append((f"{path.name}:{func.name}", func.lineno, shapes))
                    break
            else:
                continue
            break
    assert scanned > 0, "AST 扫描未找到任何路由函数(api 包结构变化?)"
    assert not violations, f"裸/包装双重形状违规: {violations}"


# ---------------------------------------------------------------------------
# 4. FastAPI/Pydantic 请求体校验 422 → 标准 8 字段信封(0.3.0 收口)
# ---------------------------------------------------------------------------


def test_pydantic_request_validation_422_uses_envelope(
    client: TestClient, db: Session
) -> None:
    """FastAPI/Pydantic 请求体校验失败走标准 8 字段信封。

    main.py 注册 RequestValidationError 处理器: code=API-REQ-001,
    message_key=ies.error.invalid_request, params.errors 数组按字段
    定位(loc/msg/type), 当前端点进 params.location(经 envelope
    location 字段, 与 Diagnostic 字段同构)。
    """
    make_user(db, "wrap_pyd")
    tok = _login(client, "wrap_pyd")
    pid = _create_project(client, tok, "pydantic 422 项目")

    # config PUT 请求体本身非法(calculation_config 应为 dict)→ 422 标准信封
    resp = client.put(
        f"/api/projects/{pid}/config",
        json={"calculation_config": "not-a-dict"},
        headers=_bearer(tok),
    )
    assert resp.status_code == 422
    assert set(resp.json()) == {"error"}, f"期望标准信封, 实际 {sorted(resp.json())}"
    err = resp.json()["error"]
    assert err["code"] == "API-REQ-001"
    assert err["message_key"] == "ies.error.invalid_request"
    assert err["blocking"] is True
    assert err["severity"] == "error"
    assert err["params"]["count"] >= 1
    assert isinstance(err["params"]["errors"], list)
    assert any("calculation_config" in e["loc"] for e in err["params"]["errors"])
    assert err["location"]["path"].endswith("/config")
    assert err["location"]["method"] == "PUT"

    # 任务提交缺必填字段 → 422 同样走信封
    resp = client.post(f"/api/projects/{pid}/tasks", json={}, headers=_bearer(tok))
    assert resp.status_code == 422
    err = resp.json()["error"]
    assert err["code"] == "API-REQ-001"
    assert err["message_key"] == "ies.error.invalid_request"
    assert err["params"]["count"] >= 1
