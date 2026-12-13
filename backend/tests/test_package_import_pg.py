"""PostgreSQL project import confirmation through the public API."""

import pytest
from auth_helpers import login_headers, make_user
from test_package_configs import _create_hist_version, _create_project, _export_zip, client, db  # noqa: F401


@pytest.fixture()
def engine(pg_engine):
    return pg_engine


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
