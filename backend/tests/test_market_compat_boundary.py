"""P2: 远端市场安装入口平台兼容范围校验测试。"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest
from auth_helpers import make_user
from sqlalchemy import create_engine
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

import iesplan.audit.persistence  # noqa: F401
import iesplan.ecosystem.persistence  # noqa: F401
import iesplan.identity.persistence  # noqa: F401
import iesplan.storage.persistence  # noqa: F401
from iesplan.application import ecosystem as ecosystem_app
from iesplan.application.ecosystem import market_remote
from iesplan.application.ecosystem.compat import check_pies_compatibility
from iesplan.config import settings as app_settings
from iesplan.db import Base
from iesplan.ecosystem import EcosystemValidationError
from iesplan.storage import service as storage_service
from iesplan.storage.adapters.filesystem import FileSystemBlobStore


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


def test_check_pies_compatibility_accepts_and_rejects_ranges() -> None:
    check_pies_compatibility("1.9.0", ">=1.9.0,<2.0.0")
    check_pies_compatibility("1.9.0", "==1.9.0")
    with pytest.raises(EcosystemValidationError) as exc_info:
        check_pies_compatibility("1.9.0", ">=2.0.0,<3.0.0", artifact_label="制品 'acme.device.future'")
    assert exc_info.value.code == "ECO-COMPAT-001"


def test_market_install_rejects_incompatible_pies_version_before_download(
    db: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """远端市场安装入口在下载前即校验 compatibility.pies 平台兼容范围。"""
    admin = make_user(db, "compat_admin", role="admin")
    member = make_user(db, "compat_member", role="engineer")
    db.commit()

    ecosystem_app.update_ecosystem_settings_case(
        db,
        admin,
        market_mode="online",
        local_upload_requires_approval=True,
        market_index_url="https://market.example.test/index.json",
    )
    download_called = False
    index_doc = {
        "schema": "ies.market-index",
        "schema_version": "1.0.0",
        "generated_at": "2026-12-13T00:00:00Z",
        "artifacts": [
            {
                "id": "acme.device.future_only",
                "kind": "device_model",
                "revision": 1,
                "compatibility": {"pies": ">=2.0.0,<3.0.0"},
                "url": "https://cdn.example.test/future.device.zip",
                "sha256": "b" * 64,
                "size_bytes": 128,
            },
        ],
    }

    def handler(req: httpx.Request) -> httpx.Response:
        nonlocal download_called
        if req.url.path == "/index.json":
            return httpx.Response(200, json=index_doc)
        download_called = True
        return httpx.Response(200, content=b"should-not-download")

    monkeypatch.setattr(
        market_remote,
        "build_http_client",
        lambda *, timeout=30.0: httpx.Client(transport=httpx.MockTransport(handler), timeout=timeout),
    )

    with pytest.raises(EcosystemValidationError) as exc_info:
        ecosystem_app.install_from_market_case(
            db,
            member,
            artifact_id="acme.device.future_only",
            kind="device_model",
        )
    assert exc_info.value.code == "ECO-COMPAT-001"
    assert download_called is False


def test_equation_grammar_accepts_decimal_and_rejects_malformed_number() -> None:
    from iesplan.core.equation_grammar import EquationSyntaxError, reference_atoms

    atoms, _ = reference_atoms("0.5 * p_in + 1.25", "r_dec")
    assert atoms == ("p_in",)

    with pytest.raises(EquationSyntaxError):
        reference_atoms("0.5.3 * p_in", "r_bad_dec")
    with pytest.raises(EquationSyntaxError):
        reference_atoms("obj.attr", "r_attr")


def test_select_market_entry_prefers_highest_compatible_version() -> None:
    index_doc = {
        "artifacts": [
            {
                "id": "acme.device.pump",
                "kind": "device_model",
                "revision": 1,
                "compatibility": {"pies": ">=1.0.0,<1.8.0"},
            },
            {
                "id": "acme.device.pump",
                "kind": "device_model",
                "revision": 2,
                "compatibility": {"pies": ">=1.9.0,<2.0.0"},
            },
            {
                "id": "acme.device.pump",
                "kind": "device_model",
                "revision": 3,
                "compatibility": {"pies": ">=2.0.0,<3.0.0"},
            },
        ]
    }
    selected = market_remote._select_market_entry(
        index_doc,
        artifact_id="acme.device.pump",
        kind="device_model",
        version_or_revision=None,
    )
    assert selected["revision"] == 2

    # Incompatible higher revision is not advertised as an available update.
    class _StubLocal:
        version = "2"

    assert market_remote._is_update_available(index_doc["artifacts"][2], _StubLocal()) is False


def test_yamlmini_yaml12_integer_bases_and_unquoted_on_off() -> None:
    from iesplan.core import yamlmini

    parsed = yamlmini.load("tags: [on, off, yes, no]\ndec: 012\noct: 0o12\nhex: 0x10\n")
    assert parsed == {
        "tags": ["on", "off", "yes", "no"],
        "dec": 12,
        "oct": 10,
        "hex": 16,
    }


def test_yamlmini_rejects_anchors_aliases_and_merge_keys() -> None:
    from iesplan.core import yamlmini

    with pytest.raises(yamlmini.YamlParseError):
        yamlmini.load("ref: *alias\n")
    with pytest.raises(yamlmini.YamlParseError):
        yamlmini.load("items: [*alias]\n")
    with pytest.raises(yamlmini.YamlParseError):
        yamlmini.load("base: &anchor\n  a: 1\n")
    with pytest.raises(yamlmini.YamlParseError):
        yamlmini.load("<<: {a: 1}\n")
    # Quoted literals and inline multiplication expressions remain valid strings.
    parsed = yamlmini.load("quoted_alias: '*alias'\nquoted_anchor: '&anchor'\nexpr: 0.5 * p_in\n")
    assert parsed == {
        "quoted_alias": "*alias",
        "quoted_anchor": "&anchor",
        "expr": "0.5 * p_in",
    }


def test_backend_units_match_single_source_public_vocabulary() -> None:
    from contracts import public_format as pub

    from iesplan.core import units

    assert set(units.UNITS) == {key for key, _, _ in pub.PUBLIC_UNIT_VOCABULARY}
    for key, category, aliases in pub.PUBLIC_UNIT_VOCABULARY:
        spec = units.UNITS[key]
        assert (spec.category, spec.aliases) == (category, aliases), key
        assert units.dim_key_of(category) == pub.PUBLIC_UNIT_DIM_BY_CATEGORY[category]
    assert set(units.MULTIPLIERS) == set(pub.PUBLIC_UNIT_MULTIPLIERS)
    assert units.ALIAS_MAP == dict(pub.PUBLIC_UNIT_ALIAS_MAP)
    assert units.lookup("°C").id == "ies.unit.c"
    with pytest.raises(units.UnitError):
        units.lookup("degC")
