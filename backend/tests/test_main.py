"""应用入口测试: 健康检查、根路由、404 与全局异常处理。"""

import json
from collections.abc import Iterator

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from iesplan import __version__
from iesplan.main import _app_error_response, create_app


@pytest.fixture()
def client() -> Iterator[TestClient]:
    """独立应用实例的测试客户端 (带 lifespan)。

    raise_server_exceptions=False: 未捕获异常由应用内处理器生成 500 响应,
    不在客户端侧重抛 (ServerErrorMiddleware 处理后会重抛原异常)。
    """
    with TestClient(create_app(), raise_server_exceptions=False) as test_client:
        yield test_client


# ---------------------------------------------------------------------------
# 健康检查
# ---------------------------------------------------------------------------


def test_healthz_returns_200(client: TestClient) -> None:
    """存活探针应返回 200 与 status=ok。"""
    resp = client.get("/api/healthz")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ok"
    assert body["service"] == "iesplan"
    assert body["version"] == __version__


def test_readyz_shape(client: TestClient) -> None:
    """就绪探针: 数据库可用返回 200, 不可用返回 503, 响应体符合约定。"""
    resp = client.get("/api/readyz")
    assert resp.status_code in (200, 503)
    body = resp.json()
    if resp.status_code == 200:
        assert body["status"] == "ok"
    else:
        assert "error" in body
        assert body["error"]["code"]


class _StubContext:
    """组合根 ApplicationContext 替身: readiness() 公开结果决定 readyz。"""

    def __init__(self, health: dict[str, str]) -> None:
        self._health = dict(health)

    def health(self) -> dict[str, str]:
        """返回预设的依赖健康状态。"""
        return dict(self._health)

    def readiness(self) -> dict[str, object]:
        """返回公开就绪结果(与 ApplicationContext.readiness 同构)。"""
        health = self.health()
        return {"ready": bool(health) and all(v == "ok" for v in health.values()), "health": health}

    def ready(self) -> bool:
        """全部已上报依赖均为 ok 才就绪。"""
        return bool(self.readiness()["ready"])


def _stub_context(client: TestClient, health: dict[str, str]) -> None:
    """用替身替换已装配的组合根上下文(每个测试应用实例独立, 无跨测试泄漏)。"""
    client.app.state.bootstrap_context = _StubContext(health)


def test_readyz_503_when_db_unavailable(client: TestClient) -> None:
    """数据库不可用时就绪探针应返回 503 及标准错误体。"""
    _stub_context(client, {"db": "unavailable", "storage": "ok"})
    resp = client.get("/api/readyz")
    assert resp.status_code == 503
    body = resp.json()
    assert body["error"]["code"] == "API-RZ-001"
    assert body["error"]["message_key"] == "ies.error.db_unavailable"


def test_readyz_200_when_db_available(client: TestClient) -> None:
    """数据库、存储与设备注册表均可用时就绪探针应返回 200。"""
    _stub_context(client, {"db": "ok", "storage": "ok"})
    resp = client.get("/api/readyz")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ok"
    assert body["db"] == "ok"
    assert body["storage"] == "ok"


def test_readyz_503_when_storage_unavailable(client: TestClient) -> None:
    """存储能力不可用时就绪探针应返回 503(覆盖 API 实际必需的已装配能力)。"""
    _stub_context(client, {"db": "ok", "storage": "unavailable"})
    resp = client.get("/api/readyz")
    assert resp.status_code == 503
    body = resp.json()
    assert body["error"]["code"] == "API-RZ-003"
    assert body["error"]["message_key"] == "ies.error.storage_unavailable"


def test_readyz_503_when_storage_missing(client: TestClient) -> None:
    """已装配上下文缺存储能力键时就绪探针应返回 503(缺一即 503, 不 fallback)。"""
    _stub_context(client, {"db": "ok"})
    resp = client.get("/api/readyz")
    assert resp.status_code == 503
    assert resp.json()["error"]["code"] == "API-RZ-003"


def test_readyz_503_when_context_missing(client: TestClient) -> None:
    """未装配组合根上下文时就绪探针应返回 503(缺一即 503, 不 fallback)。"""
    if hasattr(client.app.state, "bootstrap_context"):
        del client.app.state.bootstrap_context
    resp = client.get("/api/readyz")
    assert resp.status_code == 503
    assert resp.json()["error"]["code"] == "API-RZ-001"


def test_startup_fails_when_assemble_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    """组合根装配失败即启动失败: lifespan 抛异常, 不发布半初始化状态。"""
    import iesplan.main as main_module

    def _boom() -> None:
        raise RuntimeError("db unreachable")

    monkeypatch.setattr(main_module, "assemble_api", _boom)
    with pytest.raises(RuntimeError, match="db unreachable"):
        with TestClient(create_app(), raise_server_exceptions=False):
            pass


def test_cors_allows_local_origin_with_credentials(client: TestClient) -> None:
    """本地开发来源应获得带凭据的 CORS 响应头。"""
    resp = client.get("/api/healthz", headers={"Origin": "http://localhost:3000"})
    assert resp.headers.get("access-control-allow-origin") == "http://localhost:3000"
    assert resp.headers.get("access-control-allow-credentials") == "true"


# ---------------------------------------------------------------------------
# 根路由与 404
# ---------------------------------------------------------------------------


def test_api_root_returns_meta(client: TestClient) -> None:
    """GET /api 应返回服务名称、版本与文档地址。"""
    resp = client.get("/api")
    assert resp.status_code == 200
    body = resp.json()
    assert body["name"] == "iesplan"
    assert body["version"] == __version__
    assert body["docs"] == "/docs"


def test_unknown_route_returns_404_json(client: TestClient) -> None:
    """未知路由应返回标准错误 JSON 结构 {error: {code, message_key, ...}}。"""
    for path in ("/api/does-not-exist", "/nope"):
        resp = client.get(path)
        assert resp.status_code == 404
        body = resp.json()
        assert "error" in body
        err = body["error"]
        assert isinstance(err["code"], str) and err["code"]
        assert isinstance(err["message_key"], str) and err["message_key"]
        assert "params" in err


def test_http_exception_mapping(client: TestClient) -> None:
    """路由内显式抛出的 HTTPException 应映射为标准错误体。"""
    application = client.app

    @application.get("/api/_test/http-418")
    def _teapot() -> None:
        raise HTTPException(status_code=418, detail="teapot")

    resp = client.get("/api/_test/http-418")
    assert resp.status_code == 418
    body = resp.json()
    assert body["error"]["code"] == "API-REQ-003"
    assert body["error"]["message_key"] == "ies.error.http_exception"
    assert body["error"]["params"]["status_code"] == 418
    assert body["error"]["params"]["detail"] == "teapot"


def test_method_not_allowed_uses_registered_envelope(client: TestClient) -> None:
    """真实路由的错误方法保留 405 与 Allow 头, 使用已登记的标准错误码。"""
    from iesplan.core.diagnostics import DIAG_MESSAGE_KEYS, NEW_DIAG_CODES

    resp = client.post("/api/healthz")
    assert resp.status_code == 405
    assert "GET" in resp.headers["allow"]
    err = resp.json()["error"]
    assert err["code"] == "API-REQ-003"
    assert err["code"] in NEW_DIAG_CODES
    assert err["message_key"] == DIAG_MESSAGE_KEYS[err["code"]]
    assert err["params"] == {"status_code": 405, "detail": "Method Not Allowed"}


# ---------------------------------------------------------------------------
# AppError 映射
# ---------------------------------------------------------------------------


class _FakeAppError(Exception):
    """契约形状的 AppError 替身 (core/errors 尚未就绪时使用)。"""

    code = "DATA-TS-001"
    severity = "blocking"
    blocking = True
    message_key = "ies.diag.data.ts_dup"
    params = {"row": 3}
    location = {"object_type": "timeseries", "field": "t0"}


def test_app_error_response_envelope() -> None:
    """AppError 应映射为 400 + 诊断 JSON (属性驱动, 与具体实现解耦)。"""
    resp = _app_error_response(_FakeAppError("boom"))
    assert resp.status_code == 400
    err = json.loads(resp.body)["error"]
    assert err["code"] == "DATA-TS-001"
    assert err["message_key"] == "ies.diag.data.ts_dup"
    assert err["severity"] == "blocking"
    assert err["blocking"] is True
    assert err["params"] == {"row": 3}
    assert err["location"] == {"object_type": "timeseries", "field": "t0"}
    # 信封字段集与契约固定: 8 字段同构(0.3.0 C1)
    assert set(err) == {
        "code",
        "message_key",
        "severity",
        "blocking",
        "params",
        "location",
        "fix_hint_key",
        "ref_ids",
    }
    assert json.loads(resp.body).keys() == {"error"}


def test_app_error_to_dict_envelope_isomorphic() -> None:
    """AppError.to_dict 与 _error_envelope 输出同一形状(权威源 core.errors)。"""
    from iesplan.core.errors import AppError, error_envelope

    class _Err(AppError):
        code = "DATA-TS-001"
        severity = "blocking"
        message_key = "ies.diag.data.ts_dup"
        http_status = 400

    exc = _Err(
        "boom",
        params={"row": 3},
        location={"object_type": "timeseries", "field": "t0"},
        fix_hint_key="ies.fix.data.ts_dup",
        ref_ids=["r1"],
    )
    assert exc.to_dict() == error_envelope(
        code="DATA-TS-001",
        message_key="ies.diag.data.ts_dup",
        severity="blocking",
        blocking=True,
        params={"row": 3},
        location={"object_type": "timeseries", "field": "t0"},
        fix_hint_key="ies.fix.data.ts_dup",
        ref_ids=["r1"],
    )
    err = exc.to_dict()["error"]
    assert err["fix_hint_key"] == "ies.fix.data.ts_dup"
    assert err["ref_ids"] == ["r1"]
    # 与 Diagnostic.to_dict 字段同构(信封 8 字段 ⊆ 诊断 14 字段)
    from iesplan.core.diagnostics import DATA_TS_DUP, make_diag

    diag_fields = set(make_diag(DATA_TS_DUP).to_dict())
    assert set(err) <= diag_fields
    json.dumps(exc.to_dict(), ensure_ascii=False)


def test_app_error_mapping_integration() -> None:
    """core/errors 就绪后, 路由抛出的 AppError 应按 http_status 映射为 400。"""
    errors = pytest.importorskip("iesplan.core.errors")

    class _BoomError(errors.AppError):
        http_status = 400

    application = create_app()
    boom = _BoomError("boom")

    @application.get("/api/_test/app-error")
    def _boom() -> None:
        raise boom

    with TestClient(application, raise_server_exceptions=False) as test_client:
        resp = test_client.get("/api/_test/app-error")
    assert resp.status_code == 400
    err = resp.json()["error"]
    # 异常自身的字段原样透出
    assert err["code"] == boom.code
    assert err["message_key"] == boom.message_key
    assert err["severity"] == boom.severity


def test_app_error_subclass_status_integration() -> None:
    """ForbiddenError 应映射为 403, 且透出契约字段 (core/errors 就绪后生效)。"""
    errors = pytest.importorskip("iesplan.core.errors")
    forbidden = getattr(errors, "ForbiddenError", None)
    if forbidden is None:
        pytest.skip("ForbiddenError 尚未实现")

    application = create_app()

    @application.get("/api/_test/forbidden")
    def _boom() -> None:
        raise forbidden("forbidden")

    with TestClient(application, raise_server_exceptions=False) as test_client:
        resp = test_client.get("/api/_test/forbidden")
    assert resp.status_code == 403
    err = resp.json()["error"]
    assert err["code"] == "PERM-DENIED-001"
    assert err["message_key"] == "ies.diag.perm.denied"


# ---------------------------------------------------------------------------
# 未捕获异常与模块级入口
# ---------------------------------------------------------------------------


def test_uncaught_exception_returns_500_without_stack(client: TestClient) -> None:
    """未捕获异常应返回 500 通用错误体, 响应不得泄露堆栈。"""
    application = client.app

    @application.get("/api/_test/uncaught")
    def _boom() -> None:
        raise RuntimeError("boom-secret-detail")

    resp = client.get("/api/_test/uncaught")
    assert resp.status_code == 500
    body = resp.json()
    assert body["error"]["code"] == "API-500-001"
    assert body["error"]["message_key"] == "ies.error.internal"
    # 堆栈只进日志, 响应不泄露
    assert "boom-secret-detail" not in resp.text
    assert "Traceback" not in resp.text


def test_module_level_app_created() -> None:
    """模块级 app 实例存在 (uvicorn 入口 iesplan.main:app)。"""
    from iesplan.main import app as module_app

    assert module_app.title == "pIES API"
    assert module_app.version == __version__


def test_deployment_defaults_public(client: TestClient) -> None:
    """部署公开初值：新建表单 time_limit 初值与统一配置一致（公开读取）。"""
    from iesplan.config import settings

    resp = client.get("/api/deployment/defaults")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body == {
        "calculation_defaults": {
            "time_limit_seconds": settings.calc_time_limit_seconds,
        },
    }
    assert body["calculation_defaults"]["time_limit_seconds"] == 43200


def test_deployment_semantics_public(client: TestClient) -> None:
    """平台自有工程参数语义：单源 JSON 经公开只读接口暴露，覆盖双层定义与枚举选项。"""
    resp = client.get("/api/deployment/semantics")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert set(body) == {"semantics"}
    semantics = body["semantics"]
    assert semantics["schema"] == "ies.platform-semantics"
    assert semantics["schema_version"] == "1.0.0"
    domains = semantics["domains"]
    assert set(domains) == {
        "finance",
        "economic_bindings",
        "planning",
        "calculation_config",
        "evaluation",
        "modeling",
    }
    for domain_name, fields in domains.items():
        assert fields, f"domain {domain_name} must not be empty"
        for field_name, item in fields.items():
            assert item["description"]["zh-CN"], f"{domain_name}.{field_name} missing zh description"
            assert item["description"]["en-US"], f"{domain_name}.{field_name} missing en description"
            assert item["impact"]["zh-CN"], f"{domain_name}.{field_name} missing zh impact"
            assert item["impact"]["en-US"], f"{domain_name}.{field_name} missing en impact"
    assert set(domains["economic_bindings"]["aggregation"]["options"]) == {
        "integrate_positive",
        "sum_positive",
    }
    assert set(domains["calculation_config"]["precision"]["options"]) == {"low", "medium", "high"}
    assert set(domains["evaluation"]["comparison"]["options"]) == {
        "absolute",
        "difference",
        "reference",
    }
