"""生态制品二级详情页后端 API、SVG 安全校验、资产读取与非破坏性文档同步测试。"""

from __future__ import annotations

import json
import sys
import zipfile
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
import yaml
from auth_helpers import login_headers, make_user
from device_testkit import read_official_device_yaml
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

import iesplan.audit.persistence  # noqa: F401
import iesplan.ecosystem.persistence  # noqa: F401
import iesplan.identity.persistence  # noqa: F401
import iesplan.storage.persistence  # noqa: F401
from iesplan import ecosystem as ecosystem_domain
from iesplan import identity as identity_domain
from iesplan.api.deps import get_request_db
from iesplan.application import ecosystem as ecosystem_app
from iesplan.application import identity as identity_app
from iesplan.application.ecosystem.bootstrap_suite import (
    KEY_OFFICIAL_SUITE_DOCS_SYNCED,
    bootstrap_official_suite,
)
from iesplan.config import settings as app_settings
from iesplan.db import Base
from iesplan.ecosystem import EcosystemValidationError
from iesplan.main import create_app
from iesplan.storage import service as storage_service
from iesplan.storage.adapters.filesystem import FileSystemBlobStore

MARKET_ROOT = Path(__file__).resolve().parents[2] / "market"


def _resolve_suite_dir(tmp_path: Path) -> Path:
    if MARKET_ROOT.is_dir():
        mkt_str = str(MARKET_ROOT)
        if mkt_str not in sys.path:
            sys.path.insert(0, mkt_str)
        from pies_market.official_suite import build_official_suite_bundle

        suite_dir = tmp_path / "official-suite"
        build_official_suite_bundle(MARKET_ROOT, suite_dir)
        return suite_dir
    baked = Path(app_settings.official_suite_dir or "/app/official-suite")
    assert (baked / "manifest.json").is_file(), f"Missing official suite manifest at {baked}"
    return baked


@pytest.fixture(scope="module")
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
def _clean_state(
    engine: Engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[None]:
    monkeypatch.setattr(app_settings, "data_dir", tmp_path / "data")
    monkeypatch.setattr(app_settings, "stage_root", tmp_path / "stages")
    storage_service._blob_store = FileSystemBlobStore()
    yield
    with engine.begin() as conn:
        for table in reversed(Base.metadata.sorted_tables):
            conn.execute(table.delete())


@pytest.fixture()
def db(engine: Engine) -> Iterator[Session]:
    with Session(engine, expire_on_commit=False) as session:
        yield session


@pytest.fixture()
def client(db: Session) -> Iterator[TestClient]:
    app = create_app()

    def _override_db() -> Iterator[Session]:
        yield db

    app.dependency_overrides[get_request_db] = _override_db
    with TestClient(app, raise_server_exceptions=False) as tc:
        yield tc


def _make_fake_job_runner() -> Any:
    return SimpleNamespace(
        build_plugin=lambda pid, ver, src, **kw: SimpleNamespace(
            image=f"pies-plugin/{pid}:{ver}",
            logs=["built"],
        ),
        start_stage=lambda spec: None,
        inspect_stage=lambda eid: SimpleNamespace(running=False, status="exited", exit_code=0),
        stop_stage=lambda *a, **kw: None,
        cleanup_stage=lambda *a, **kw: None,
        delete_plugin_image=lambda *a, **kw: SimpleNamespace(deleted=True, status="deleted"),
    )


def _minimal_plugin_files(*, svg_content: str | None = None) -> dict[str, str | bytes]:
    manifest = "\n".join(
        [
            "schema: ies.algorithm-plugin",
            'schema_version: "1.0.0"',
            "plugin_id: acme.evaluator.detail_demo",
            'version: "1.0.0"',
            "kind: evaluator",
            "name:",
            "  zh_cn: 演示评价器",
            "  en_us: Demo Evaluator",
            "description: Demo evaluator with docs and SVG diagram",
            "license: MIT",
            "compatibility:",
            '  pies: ">=1.8.0,<3.0.0"',
            "consumes: [ies.engineering-solution@1.0.0]",
            "produces: [ies.evaluation-report@1.0.0]",
            "outputs: [metrics]",
            "runtime:",
            "  language: python",
            '  python: "3.12"',
            "  entrypoint: [python3, eval.py]",
            "parameters_schema:",
            "  type: object",
            "  additionalProperties: false",
            "  properties: {}",
            "resources:",
            "  default: {cpu: 1, memory_mb: 128, timeout_seconds: 30, process_limit: 8}",
            "  maximum: {cpu: 2, memory_mb: 512, timeout_seconds: 60, process_limit: 16}",
            "tests:",
            "  - id: smoke",
            "    in: tests/smoke/in",
            "    expected: tests/smoke/expected",
            "extensions: {}",
            "",
        ]
    )
    report = {
        "schema": "ies.evaluation-report",
        "schema_version": "1.0.0",
        "evaluator_id": "acme.evaluator.detail_demo",
        "evaluator_version": "1.0.0",
        "title": "Demo",
        "kpis": [],
        "charts": [],
        "tables": [],
        "diagnostics": [],
    }
    files: dict[str, str | bytes] = {
        "plugin.yaml": manifest,
        "LICENSE": "MIT\n",
        "eval.py": "print('ok')\n",
        "README.md": "# Demo EN\n\n![Diagram](assets/overview.svg)\n",
        "README.zh-CN.md": "# 演示中文\n\n![示意图](assets/overview.svg)\n",
        "CHANGELOG.md": "## 1.0.0\n\n- Initial release.\n",
        "CHANGELOG.zh-CN.md": "## 1.0.0\n\n- 首次发布。\n",
        "tests/smoke/in/request.json": "{}",
        "tests/smoke/expected/evaluation_report.json": json.dumps(report),
    }
    if svg_content is not None:
        files["assets/overview.svg"] = svg_content
    return files


@pytest.fixture
def initialized_suite(
    engine: Engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[Path, sessionmaker]:
    suite_dir = _resolve_suite_dir(tmp_path)
    monkeypatch.setattr(app_settings, "official_suite_dir", suite_dir)
    suite_artifacts = json.loads((suite_dir / "manifest.json").read_text(encoding="utf-8"))["artifacts"]

    sf = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    with sf() as s:
        identity_app.seed_builtin_admin(s)
        s.commit()

    def _run_stage_write_expected(spec: Any) -> None:
        work_dir = Path(app_settings.stage_root) / spec.stage_execution_id
        out_dir = work_dir / "out"
        out_dir.mkdir(parents=True, exist_ok=True)
        stage_id = spec.stage_id
        plugin_id = spec.attempt_id.removeprefix("selftest-")
        zip_rel = next(str(item["file"]) for item in suite_artifacts if item["id"] == plugin_id)
        with zipfile.ZipFile(suite_dir / zip_rel) as zf:
            manifest = yaml.safe_load(zf.read("plugin.yaml").decode("utf-8"))
            case_name = stage_id.removeprefix("test-")
            for c in manifest["tests"]:
                if c["id"] == case_name:
                    prefix = str(c["expected"]).rstrip("/") + "/"
                    for member in zf.namelist():
                        if member.startswith(prefix) and not member.endswith("/"):
                            dest = out_dir / member[len(prefix) :]
                            dest.parent.mkdir(parents=True, exist_ok=True)
                            dest.write_bytes(zf.read(member))
                    break

    fake_jr = _make_fake_job_runner()
    fake_jr.start_stage = _run_stage_write_expected
    res = bootstrap_official_suite(
        sf,
        job_runner_client=fake_jr,
        official_suite_dir=suite_dir,
        stage_root=Path(app_settings.stage_root),
        plugin_source_root=tmp_path / "plugin_builds",
    )
    assert res["status"] == "initialized"
    with sf() as db:
        for item in suite_artifacts:
            record = ecosystem_domain.get_artifact_by_stable_id(db, item["kind"], item["id"])
            assert record.metadata_json["compatibility"]["pies"] == item["compatibility"]["pies"]
    return suite_dir, sf


def test_official_suite_cold_start_and_detail_asset_endpoints(
    initialized_suite: tuple[Path, sessionmaker], db: Session, client: TestClient
) -> None:
    eng_rec = identity_app.create_user(
        db, "eng_detail", "Test12345", role="engineer", force_password_change=False
    )
    db.commit()
    eng = SimpleNamespace(id=eng_rec.id, username=eng_rec.username, _test_password="Test12345")
    eng_headers = login_headers(client, eng)
    hp = ecosystem_domain.get_artifact_by_stable_id(db, "device_model", "ies.device.heat_pump")
    assert hp is not None
    detail_resp = client.get(f"/api/ecosystem/artifacts/{hp.id}/detail", headers=eng_headers)
    assert detail_resp.status_code == 200
    detail = detail_resp.json()
    assert detail["source"] == "local"
    assert "热泵" in detail["docs"]["readme_zh"]
    assert "Heat Pump" in detail["docs"]["readme_en"]
    assert "修订 r2" in detail["docs"]["changelog_zh"]
    assert len(detail["media"]) == 1
    assert detail["media"][0]["url"] == f"/api/ecosystem/artifacts/{hp.id}/assets/overview.svg"
    assert "rated_heat_kw" in detail["specs"]["properties"]
    assert "cop" in detail["specs"]["interfaces"]
    assert "heat_out" in detail["specs"]["interfaces"]

    svg_resp = client.get(detail["media"][0]["url"], headers=eng_headers)
    assert svg_resp.status_code == 200
    assert svg_resp.headers["content-type"].startswith("image/svg+xml")
    assert svg_resp.headers["x-content-type-options"] == "nosniff"
    assert "sandbox" in svg_resp.headers["content-security-policy"]
    assert b"<svg" in svg_resp.content

    # Undeclared / traversal asset path must return 404
    assert (
        client.get(f"/api/ecosystem/artifacts/{hp.id}/assets/../plugin.yaml", headers=eng_headers).status_code
        == 404
    )
    assert (
        client.get(f"/api/ecosystem/artifacts/{hp.id}/assets/missing.svg", headers=eng_headers).status_code
        == 404
    )

    gen = ecosystem_domain.get_artifact_by_stable_id(db, "generator", "ies.generator.highs_milp")
    assert gen is not None
    gen_detail = client.get(f"/api/ecosystem/artifacts/{gen.id}/detail", headers=eng_headers)
    assert gen_detail.status_code == 200
    gd = gen_detail.json()
    assert "1.3.0" in gd["docs"]["changelog_en"]
    assert gd["media"][0]["path"] == "assets/overview.svg"
    gen_svg = client.get(gd["media"][0]["url"], headers=eng_headers)
    assert gen_svg.status_code == 200 and b"<svg" in gen_svg.content


def test_malicious_svg_rejected_on_plugin_and_device_import(db: Session) -> None:
    identity_app.seed_builtin_admin(db)
    admin = identity_domain.get_user_by_username(db, "admin")
    assert admin is not None
    db.commit()

    unsafe_files = _minimal_plugin_files(
        svg_content='<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>'
    )
    with pytest.raises(EcosystemValidationError, match="禁止的 SVG 脚本"):
        ecosystem_app.upload_plugin_zip_case(
            db,
            admin,
            files=unsafe_files,
            source_origin="local_upload",
            job_runner_client=_make_fake_job_runner(),
        )

    dev_yaml = read_official_device_yaml("ies.device.heat_pump")
    with pytest.raises(EcosystemValidationError, match="禁止的 SVG 脚本"):
        ecosystem_app.import_device_model_case(
            db,
            admin,
            yaml_text=dev_yaml,
            revision=2,
            source_origin="offline_import",
            media_files=[
                (
                    "assets/overview.svg",
                    b'<svg xmlns="http://www.w3.org/2000/svg" onload="evil()"/>',
                    "image/svg+xml",
                    None,
                )
            ],
        )

    for ns_svg in (
        (
            b'<svg xmlns="http://www.w3.org/2000/svg" xmlns:s="http://www.w3.org/2000/svg">'
            b"<s:script>alert(1)</s:script></svg>"
        ),
        (
            b'<svg xmlns="http://www.w3.org/2000/svg" xmlns:x="http://www.w3.org/2000/svg">'
            b"<x:foreignObject/></svg>"
        ),
        (
            b'<svg xmlns="http://www.w3.org/2000/svg" xmlns:a="http://www.w3.org/1999/xlink">'
            b'<a a:href="&#106;avascript:alert(1)"><rect width="10" height="10"/></a></svg>'
        ),
    ):
        with pytest.raises(EcosystemValidationError, match="禁止的 SVG 脚本"):
            ecosystem_app.import_device_model_case(
                db,
                admin,
                yaml_text=dev_yaml,
                revision=2,
                source_origin="offline_import",
                media_files=[("assets/overview.svg", ns_svg, "image/svg+xml", None)],
            )


def test_changed_compatibility_refreshes_same_device_revision(
    initialized_suite: tuple[Path, sessionmaker], tmp_path: Path
) -> None:
    suite_dir, sf = initialized_suite
    with sf() as db:
        hp = ecosystem_domain.get_artifact_by_stable_id(db, "device_model", "ies.device.heat_pump")
        expected = hp.metadata_json["compatibility"]["pies"]
        old = {**hp.metadata_json, "compatibility": {"pies": "<1.0.0"}}
        ecosystem_domain.update_artifact(db, hp.id, metadata_json=old)
        admin = identity_domain.get_user_by_username(db, "admin")
        identity_app.set_app_setting(db, ecosystem_app.KEY_OFFICIAL_SUITE_SYNC_STATE, None, admin.id)
        db.commit()

    out = bootstrap_official_suite(
        sf,
        job_runner_client=_make_fake_job_runner(),
        official_suite_dir=suite_dir,
        stage_root=Path(app_settings.stage_root),
        plugin_source_root=tmp_path / "plugin_builds",
    )
    assert out == {"status": "converged", "installed": [f"{hp.stable_id}@r{hp.version}"]}
    with sf() as db:
        updated = ecosystem_domain.get_artifact(db, hp.id)
        assert updated.version == hp.version
        assert updated.metadata_json["compatibility"]["pies"] == expected


def test_non_disruptive_docs_sync_preserves_disabled_artifacts(
    initialized_suite: tuple[Path, sessionmaker], tmp_path: Path
) -> None:
    """When already initialized, one-time sync adds docs without rebuilding or re-enabling disabled items."""
    suite_dir, sf = initialized_suite
    build_calls: list[str] = []
    with sf() as db:
        admin = identity_domain.get_user_by_username(db, "admin")
        assert admin is not None
        eng = identity_app.create_user(
            db, "eng_sync", "Test12345", role="engineer", force_password_change=False
        )
        # Only the documentation is missing. Missing packages must now be installed.
        hp = ecosystem_domain.get_artifact_by_stable_id(db, "device_model", "ies.device.heat_pump")
        metadata = dict(hp.metadata_json)
        del metadata["docs"], metadata["media"]
        ecosystem_domain.update_artifact(db, hp.id, install_status="disabled", metadata_json=metadata)
        identity_app.set_app_setting(
            db, KEY_OFFICIAL_SUITE_DOCS_SYNCED, False, updated_by=admin.id
        )
        db.commit()

    def _fail_if_build_called(*args: Any, **kwargs: Any) -> Any:
        build_calls.append("called")
        raise AssertionError("Plugin build must NOT run during docs sync")

    fake_jr = _make_fake_job_runner()
    fake_jr.build_plugin = _fail_if_build_called
    out = bootstrap_official_suite(
        sf,
        job_runner_client=fake_jr,
        official_suite_dir=suite_dir,
        stage_root=Path(app_settings.stage_root),
        plugin_source_root=tmp_path / "plugin_builds",
    )
    assert out == {"status": "already_initialized", "installed": []}
    assert build_calls == []

    with sf() as db:
        assert identity_app.get_app_setting(db, KEY_OFFICIAL_SUITE_DOCS_SYNCED, False) is True
        hp = ecosystem_domain.get_artifact_by_stable_id(db, "device_model", "ies.device.heat_pump")
        assert hp is not None
        assert hp.install_status == "disabled"  # Not resurrected!
        detail = ecosystem_app.get_artifact_detail_case(db, eng, hp.id)
        assert "热泵" in detail["docs"]["readme_zh"]
        assert len(detail["media"]) == 1


def test_market_and_backend_require_pure_device_units(monkeypatch: pytest.MonkeyPatch) -> None:
    """同一热泵属性分别走发布和导入入口，字段不接受带数值的数量文本。"""
    monkeypatch.syspath_prepend(str(MARKET_ROOT))
    from pies_market import MarketValidationError, validate_device_model_mapping

    doc = yaml.safe_load(read_official_device_yaml("ies.device.heat_pump"))
    field = "properties.heat_transfer_coefficient.unit"
    for unit in ("kW/K", "kW" + "*1" * 31, "°C", "万元/kWh"):
        doc["properties"]["heat_transfer_coefficient"] = {"value": 35, "unit": unit}
        validate_device_model_mapping(doc, allow_user_namespace=False)
        result = ecosystem_app.validate_device_model_case(yaml_text=yaml.safe_dump(doc))
        assert result["valid"], (unit, result["diagnostics"])

    for unit in ("kW/°C", "℃/h", "kW/F", "25 °C", "0.35元/kWh", "kWh" + "*1" * 31):
        doc["properties"]["heat_transfer_coefficient"]["unit"] = unit
        with pytest.raises(MarketValidationError) as err:
            validate_device_model_mapping(doc, allow_user_namespace=False)
        assert field in str(err.value), unit
        result = ecosystem_app.validate_device_model_case(yaml_text=yaml.safe_dump(doc))
        assert not result["valid"], unit
        assert any(field in str(d["params"]) for d in result["diagnostics"]), unit


def test_device_unit_cost_rejects_quantity_in_unit_field(monkeypatch: pytest.MonkeyPatch) -> None:
    """单价数值在 value 中，unit 中的第二个数值不能被静默丢弃。"""
    monkeypatch.syspath_prepend(str(MARKET_ROOT))
    from pies_market import MarketValidationError, validate_device_model_mapping

    doc = yaml.safe_load(read_official_device_yaml("ies.device.heat_pump"))
    cost = doc["regional_economics"]["CN-Mainland"]["construction"][0]["linear"][0]["unit_cost"]
    cost.update(value="1450", unit="元/kW")
    validate_device_model_mapping(doc, allow_user_namespace=False)
    assert ecosystem_app.validate_device_model_case(yaml_text=yaml.safe_dump(doc))["valid"]

    cost["unit"] = "0.35元/kW"
    with pytest.raises(MarketValidationError):
        validate_device_model_mapping(doc, allow_user_namespace=False)
    result = ecosystem_app.validate_device_model_case(yaml_text=yaml.safe_dump(doc))
    assert not result["valid"], cost
    assert any("unit_cost" in str(d["params"]) for d in result["diagnostics"])


def test_published_official_devices_install_from_market(
    db: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """验收实际发布包，覆盖默认离线套件未收录的官方设备。"""
    monkeypatch.syspath_prepend(str(MARKET_ROOT))
    monkeypatch.syspath_prepend(str(MARKET_ROOT.parent / "market_gateway"))
    from pies_market.build_index import build_market_index
    from pies_market_gateway.contracts import validate_device_zip_preflight

    dist = tmp_path / "dist"
    index = build_market_index(MARKET_ROOT, dist)
    admin = make_user(db, "catalog_admin", role="admin")
    member = make_user(db, "catalog_member", role="engineer")
    db.commit()
    ecosystem_app.update_ecosystem_settings_case(
        db,
        admin,
        market_mode="online",
        local_upload_requires_approval=True,
        market_index_url="https://market.example.test/index.json",
    )

    def fetch(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=(dist / request.url.path.lstrip("/")).read_bytes())

    with httpx.Client(transport=httpx.MockTransport(fetch)) as client:
        catalog = ecosystem_app.get_market_index_case(db, member, http_client=client)
        compatible = {(e["id"], e["revision"]) for e in catalog["items"] if e["compatible"]}
        devices = [
            e for e in index["artifacts"]
            if e["kind"] == "device_model" and e["publisher"] == "ies"
            and (e["id"], e["revision"]) in compatible
        ]
        assert devices
        for entry in devices:
            device_id, revision = entry["id"], entry["revision"]
            validate_device_zip_preflight(dist / entry["url"])
            result = ecosystem_app.install_from_market_case(
                db,
                member,
                artifact_id=device_id,
                kind="device_model",
                version_or_revision=revision,
                http_client=client,
            )
            assert result["installed"], device_id
            assert result["artifact"]["version"] == str(revision), device_id


def test_online_market_detail_endpoint(
    db: Session, client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    identity_app.seed_builtin_admin(db)
    admin = identity_domain.get_user_by_username(db, "admin")
    assert admin is not None
    eng = make_user(db, "eng_mkt_detail", role="engineer")
    db.commit()
    eng_headers = login_headers(client, eng)

    # Local mode must return 403 ECO-MARKET-LOCAL-MODE
    resp_local = client.get(
        "/api/ecosystem/market/detail",
        params={"kind": "device_model", "artifact_id": "ies.device.heat_pump"},
        headers=eng_headers,
    )
    assert resp_local.status_code == 403
    assert resp_local.json()["error"]["code"] == "ECO-MARKET-LOCAL-MODE"

    # Online mode resolves index + optional docs + media URLs
    indicators = [
        {"id": "water", "label": {"zh-CN": "用水量", "en-US": "Water use"}, "unit": "m³"}
    ]
    ecosystem_app.update_ecosystem_settings_case(
        db,
        admin,
        market_mode="online",
        local_upload_requires_approval=False,
        market_index_url="https://market.example.test/index.json",
    )

    def _mock_handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url == "https://market.example.test/index.json":
            return httpx.Response(
                200,
                json={
                    "schema": "ies.market-index",
                    "schema_version": "1.0.0",
                    "generated_at": "2026-12-12T00:00:00Z",
                    "artifacts": [
                        {
                            "id": "acme.device.chiller",
                            "kind": "device_model",
                            "revision": 1,
                            "name": {"zh_cn": "在线冷水机", "en_us": "Online Chiller"},
                            "description": "Remote chiller model",
                            "publisher": "acme",
                            "license": "MIT",
                            "compatibility": {"pies": ">=1.8.0,<3.0.0"},
                            "url": "artifacts/acme.device.chiller-r1.device.yaml",
                            "readme_url": "artifacts/acme.device.chiller-r1.README.md",
                            "readme_zh_url": "artifacts/acme.device.chiller-r1.README.zh-CN.md",
                            "changelog_url": "artifacts/acme.device.chiller-r1.CHANGELOG.md",
                            "media": [
                                {
                                    "url": "artifacts/acme.device.chiller-r1.assets/overview.svg",
                                    "media_type": "image/svg+xml",
                                    "caption": {"zh_cn": "原理图", "en_us": "Schematic"},
                                }
                            ],
                            "sha256": "a" * 64,
                            "size_bytes": 512,
                        },
                        {
                            "id": "acme.evaluator.water",
                            "kind": "evaluator",
                            "version": "1.0.0",
                            "name": {"zh_cn": "用水评价", "en_us": "Water"},
                            "description": "Water demand",
                            "publisher": "acme",
                            "license": "MIT",
                            "compatibility": {"pies": ">=1.12.0,<3.0.0"},
                            "url": "artifacts/water.zip",
                            "sha256": "b" * 64,
                            "size_bytes": 1024,
                            "indicators": indicators,
                        }
                    ],
                },
            )
        if url.endswith("README.zh-CN.md"):
            return httpx.Response(200, text="# 在线冷水机\n")
        if url.endswith("README.md"):
            return httpx.Response(200, text="# Online Chiller\n")
        if url.endswith("CHANGELOG.md"):
            return httpx.Response(200, text="## r1\n- First remote release.\n")
        return httpx.Response(404)

    transport = httpx.MockTransport(_mock_handler)
    monkeypatch.setattr(
        "iesplan.application.ecosystem.market_remote.build_http_client",
        lambda timeout=30.0: httpx.Client(transport=transport, timeout=timeout),
    )

    resp_online = client.get(
        "/api/ecosystem/market/detail",
        params={"kind": "device_model", "artifact_id": "acme.device.chiller"},
        headers=eng_headers,
    )
    assert resp_online.status_code == 200
    payload = resp_online.json()
    assert payload["source"] == "market"
    assert payload["docs"]["readme_zh"] == "# 在线冷水机\n"
    assert payload["docs"]["changelog_en"].startswith("## r1")
    assert payload["media"][0]["url"] == "https://market.example.test/artifacts/acme.device.chiller-r1.assets/overview.svg"
    assert "indicators" not in payload["item"]

    evaluator = client.get(
        "/api/ecosystem/market/detail",
        params={"kind": "evaluator", "artifact_id": "acme.evaluator.water"},
        headers=eng_headers,
    )
    assert evaluator.status_code == 200, evaluator.text
    assert evaluator.json()["item"]["indicators"] == indicators
