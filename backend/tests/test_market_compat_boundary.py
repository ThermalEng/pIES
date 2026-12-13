"""P2: 远端市场安装入口平台兼容范围校验测试。"""

from __future__ import annotations

import httpx
import pytest
from sqlalchemy.orm import Session

from iesplan.application import ecosystem as ecosystem_app
from iesplan.application.ecosystem import market_remote
from iesplan.application.ecosystem.compat import check_pies_compatibility
from iesplan.ecosystem import EcosystemValidationError
from tests.auth_helpers import make_user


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
