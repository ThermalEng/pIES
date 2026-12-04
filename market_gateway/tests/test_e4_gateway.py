"""Unit and local sandbox E2E tests for stateless `pies_market_gateway`."""

from __future__ import annotations

import ast
import base64
import hashlib
import json
import logging
import re
import secrets
import smtplib
import socketserver
import stat
import threading
import time
import zipfile
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import pytest
from fastapi.testclient import TestClient

from pies_market_gateway import GatewaySettings, create_app
from pies_market_gateway.contracts import (
    GatewayValidationError,
    compute_publisher_email_digest,
    load_safe_yaml,
    validate_device_model_mapping,
    validate_plugin_zip_preflight,
    validate_publishers_registry,
)
from pies_market_gateway.tokens import (
    issue_otp_challenge,
    issue_submission_token,
    verify_otp_challenge,
    verify_submission_token,
)

GATEWAY_SRC_DIR = Path(__file__).resolve().parents[1] / "pies_market_gateway"
SECRET = "e4-gateway-test-hmac-secret"
_CROCKFORD_BASE32_ALPHABET = "0123456789abcdefghjkmnpqrstvwxyz"
_DETERMINISTIC_ZIP_TIME = (2026, 1, 1, 0, 0, 0)

_FORBIDDEN_MODULE_PREFIXES = (
    "pies_sdk",
    "iesplan",
    "sqlalchemy",
    "psycopg",
    "sqlite3",
    "redis",
    "celery",
    "pies_job_runner",
)


def _generate_public_namespace() -> str:
    return "".join(secrets.choice(_CROCKFORD_BASE32_ALPHABET) for _ in range(12))


def _write_json_file(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    path.write_text(text, encoding="utf-8")


def _pack_plugin_dir(src_dir: Path, out_zip: Path) -> Path:
    out_zip.parent.mkdir(parents=True, exist_ok=True)
    files = sorted(p for p in src_dir.rglob("*") if p.is_file())
    with zipfile.ZipFile(out_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for file_path in files:
            rel_posix = file_path.relative_to(src_dir).as_posix()
            info = zipfile.ZipInfo(filename=rel_posix, date_time=_DETERMINISTIC_ZIP_TIME)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = (stat.S_IFREG | 0o644) << 16
            zf.writestr(info, file_path.read_bytes())
    return out_zip


class _LocalSmtpServer:
    """Minimal real TCP SMTP server capturing OTP messages for E2E verification."""

    def __init__(self) -> None:
        outer = self
        self.messages: list[str] = []

        class Handler(socketserver.StreamRequestHandler):
            def handle(self) -> None:
                self.wfile.write(b"220 localhost ESMTP Ready\r\n")
                self.wfile.flush()
                in_data = False
                lines: list[bytes] = []
                while True:
                    raw = self.rfile.readline()
                    if not raw:
                        break
                    if in_data:
                        if raw.rstrip(b"\r\n") == b".":
                            outer.messages.append(b"".join(lines).decode("utf-8", errors="replace"))
                            lines.clear()
                            in_data = False
                            self.wfile.write(b"250 OK\r\n")
                            self.wfile.flush()
                        else:
                            lines.append(raw)
                        continue
                    cmd = raw.decode("utf-8", errors="replace").strip()
                    upper = cmd.upper()
                    if upper.startswith(("EHLO", "HELO")):
                        self.wfile.write(b"250-localhost\r\n250 OK\r\n")
                    elif upper.startswith(("MAIL FROM:", "RCPT TO:")):
                        self.wfile.write(b"250 OK\r\n")
                    elif upper == "DATA":
                        in_data = True
                        self.wfile.write(b"354 End data with <CR><LF>.<CR><LF>\r\n")
                    elif upper == "QUIT":
                        self.wfile.write(b"221 Bye\r\n")
                        self.wfile.flush()
                        break
                    else:
                        self.wfile.write(b"250 OK\r\n")
                    self.wfile.flush()

        self._server = socketserver.ThreadingTCPServer(("127.0.0.1", 0), Handler)
        self._server.daemon_threads = True
        self.port = int(self._server.server_address[1])
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    def __enter__(self) -> _LocalSmtpServer:
        self._thread.start()
        return self

    def __exit__(self, *args: object) -> None:
        self._server.shutdown()
        self._server.server_close()

    def last_otp(self) -> str:
        assert self.messages, "No SMTP OTP message captured"
        match = re.search(r"verification code is:\s*(\d{6})", self.messages[-1])
        assert match is not None, f"OTP not found in SMTP payload: {self.messages[-1]}"
        return match.group(1)


class _MockGitHubServer:
    """Real local HTTP mock GitHub REST API supporting Git Data API + Pulls API."""

    def __init__(self, initial_publishers_yaml: str) -> None:
        self.branches: dict[str, dict[str, bytes]] = {
            "main": {"publishers.yaml": initial_publishers_yaml.encode("utf-8")}
        }
        self.branch_heads: dict[str, str] = {"main": "base-sha-001"}
        self.blobs: dict[str, bytes] = {}
        self.trees: dict[str, dict[str, bytes]] = {"base-tree-001": dict(self.branches["main"])}
        self.commits: dict[str, dict[str, Any]] = {
            "base-sha-001": {"tree": {"sha": "base-tree-001"}, "parents": []}
        }
        self.pulls: list[dict[str, Any]] = []
        self.write_calls: list[tuple[str, str]] = []
        self.fail_next_tree: bool = False
        self.fail_next_pull: bool = False
        self.on_read_publishers_done: Callable[[], None] | None = None
        self.on_before_create_ref: Callable[[], None] | None = None

    def register_blob(self, content: bytes) -> str:
        bsha = f"blob-{hashlib.sha256(content).hexdigest()[:16]}"
        self.blobs[bsha] = content
        return bsha

    def advance_main(self, new_files: dict[str, bytes]) -> str:
        tsha = f"tree-{len(self.trees) + 1}"
        self.trees[tsha] = dict(new_files)
        csha = f"commit-{len(self.commits) + 1}"
        self.commits[csha] = {
            "tree": {"sha": tsha},
            "parents": [self.branch_heads["main"]],
        }
        self.branches["main"] = dict(new_files)
        self.branch_heads["main"] = csha
        return csha

    def _start_server(self) -> None:
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: object) -> None:
                del format, args

            def _send(self, code: int, payload: Any) -> None:
                body = json.dumps(payload).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def _read_json(self) -> dict[str, Any]:
                length = int(self.headers.get("Content-Length", "0"))
                return json.loads(self.rfile.read(length).decode("utf-8"))

            def do_GET(self) -> None:
                parsed = urlparse(self.path)
                path = parsed.path
                qs = parse_qs(parsed.query)
                ref_prefix = "/repos/ThermalEng/pIES-Market/git/ref/heads/"
                if path.startswith(ref_prefix):
                    branch = path.removeprefix(ref_prefix)
                    csha = outer.branch_heads.get(branch)
                    if csha is None:
                        self._send(404, {"message": "Branch not found"})
                        return
                    self._send(200, {"ref": f"refs/heads/{branch}", "object": {"sha": csha}})
                    return
                if path.startswith("/repos/ThermalEng/pIES-Market/git/commits/"):
                    csha = path.rsplit("/", 1)[-1]
                    commit = outer.commits.get(csha)
                    if commit is None:
                        self._send(404, {"message": "Commit not found"})
                        return
                    self._send(200, {"sha": csha, **commit})
                    return
                if path.startswith("/repos/ThermalEng/pIES-Market/git/trees/"):
                    tsha = path.removeprefix("/repos/ThermalEng/pIES-Market/git/trees/")
                    tree = outer.trees.get(tsha)
                    if tree is None:
                        self._send(404, {"message": "Tree not found"})
                        return
                    entries = [
                        {
                            "path": rel_path,
                            "mode": "100644",
                            "type": "blob",
                            "sha": outer.register_blob(content),
                        }
                        for rel_path, content in sorted(tree.items())
                    ]
                    self._send(200, {"sha": tsha, "tree": entries})
                    return
                if path.startswith("/repos/ThermalEng/pIES-Market/git/blobs/"):
                    bsha = path.removeprefix("/repos/ThermalEng/pIES-Market/git/blobs/")
                    raw = outer.blobs.get(bsha)
                    if raw is None:
                        self._send(404, {"message": "Blob not found"})
                        return
                    self._send(
                        200,
                        {
                            "sha": bsha,
                            "encoding": "base64",
                            "content": base64.b64encode(raw).decode("ascii"),
                        },
                    )
                    return
                if path.startswith("/repos/ThermalEng/pIES-Market/contents/"):
                    file_path = path.removeprefix("/repos/ThermalEng/pIES-Market/contents/")
                    ref = qs.get("ref", ["main"])[0]
                    if ref in outer.commits:
                        tree = outer.trees[outer.commits[ref]["tree"]["sha"]]
                    else:
                        tree = outer.branches.get(ref, {})
                    if file_path not in tree:
                        self._send(404, {"message": "Not Found"})
                        return
                    raw = tree[file_path]
                    self._send(
                        200,
                        {
                            "path": file_path,
                            "sha": outer.register_blob(raw),
                            "content": base64.b64encode(raw).decode("ascii"),
                        },
                    )
                    if file_path == "publishers.yaml" and outer.on_read_publishers_done is not None:
                        cb = outer.on_read_publishers_done
                        outer.on_read_publishers_done = None
                        cb()
                    return
                if path == "/repos/ThermalEng/pIES-Market/pulls":
                    state = qs.get("state", ["open"])[0]
                    head = qs.get("head", [""])[0]
                    matches = [
                        pr
                        for pr in outer.pulls
                        if pr["state"] == state and (not head or pr["head_label"] == head)
                    ]
                    self._send(200, matches)
                    return
                self._send(404, {"message": f"Unhandled GET {path}"})

            def do_POST(self) -> None:
                path = urlparse(self.path).path
                data = self._read_json()
                outer.write_calls.append(("POST", path))
                if path == "/repos/ThermalEng/pIES-Market/git/blobs":
                    bsha = outer.register_blob(base64.b64decode(data["content"]))
                    self._send(201, {"sha": bsha})
                    return
                if path == "/repos/ThermalEng/pIES-Market/git/trees":
                    if outer.fail_next_tree:
                        outer.fail_next_tree = False
                        self._send(500, {"message": "Simulated tree write failure"})
                        return
                    base_tree = dict(outer.trees[str(data["base_tree"])])
                    for entry in data["tree"]:
                        base_tree[entry["path"]] = outer.blobs[entry["sha"]]
                    tsha = f"tree-{len(outer.trees) + 1}"
                    outer.trees[tsha] = base_tree
                    self._send(201, {"sha": tsha})
                    return
                if path == "/repos/ThermalEng/pIES-Market/git/commits":
                    csha = f"commit-{len(outer.commits) + 1}"
                    outer.commits[csha] = {
                        "tree": {"sha": str(data["tree"])},
                        "parents": list(data["parents"]),
                    }
                    self._send(201, {"sha": csha})
                    return
                if path == "/repos/ThermalEng/pIES-Market/git/refs":
                    if outer.on_before_create_ref is not None:
                        cb = outer.on_before_create_ref
                        outer.on_before_create_ref = None
                        cb()
                    branch = str(data["ref"]).removeprefix("refs/heads/")
                    if branch in outer.branches:
                        self._send(422, {"message": "Reference already exists"})
                        return
                    csha = str(data["sha"])
                    outer.branches[branch] = dict(outer.trees[outer.commits[csha]["tree"]["sha"]])
                    outer.branch_heads[branch] = csha
                    self._send(201, {"ref": data["ref"], "object": {"sha": csha}})
                    return
                if path == "/repos/ThermalEng/pIES-Market/pulls":
                    if outer.fail_next_pull:
                        outer.fail_next_pull = False
                        self._send(502, {"message": "Simulated PR creation failure"})
                        return
                    num = len(outer.pulls) + 1
                    pr = {
                        "number": num,
                        "html_url": f"https://github.com/ThermalEng/pIES-Market/pull/{num}",
                        "state": "open",
                        "head": data["head"],
                        "head_label": f"ThermalEng:{data['head']}",
                        "base": data["base"],
                        "title": data["title"],
                        "body": data["body"],
                    }
                    outer.pulls.append(pr)
                    self._send(201, pr)
                    return
                self._send(404, {"message": f"Unhandled POST {path}"})

            def do_PATCH(self) -> None:
                path = urlparse(self.path).path
                self._read_json()
                outer.write_calls.append(("PATCH", path))
                self._send(404, {"message": f"Unexpected PATCH {path}"})

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = int(self._server.server_address[1])
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def __enter__(self) -> _MockGitHubServer:
        self._start_server()
        self._thread.start()
        return self

    def __exit__(self, *args: object) -> None:
        self._server.shutdown()
        self._server.server_close()


def _sample_device_yaml(device_id: str = "acme.device.chp_unit") -> str:
    return (
        "schema: ies.device-model\n"
        'schema_version: "1.0.0"\n'
        "device:\n"
        f"  id: {device_id}\n"
        "  names:\n"
        "    zh-CN: 热电联产机组\n"
        "    en-US: CHP Unit\n"
        "properties:\n"
        "  elec_eff:\n"
        "    value: 0.4\n"
        '    unit: "1"\n'
        "interfaces:\n"
        "  fuel_in:\n"
        "    type: in\n"
        "    carrier: gas\n"
        "    unit: kW\n"
        "    valid_range: {minimum: 0, maximum: null}\n"
        "  electric_out:\n"
        "    type: out\n"
        "    carrier: electricity\n"
        "    unit: kW\n"
        "    valid_range: {minimum: 0, maximum: null}\n"
        "equations:\n"
        "  variables: {}\n"
        "  relations:\n"
        "    - id: gen\n"
        '      expression: "electric_out[t] = fuel_in[t] * elec_eff"\n'
    )


def _build_plugin_zip(
    tmp_path: Path,
    *,
    plugin_id: str = "acme.evaluator.carbon",
    version: str = "1.0.0",
    sentinel: Path | None = None,
    readme_extra: str = "",
) -> Path:
    src = tmp_path / f"{plugin_id}-{version}-src"
    src.mkdir(parents=True, exist_ok=True)
    (src / "plugin.yaml").write_text(
        (
            "schema: ies.algorithm-plugin\n"
            'schema_version: "1.0.0"\n'
            f"plugin_id: {plugin_id}\n"
            f'version: "{version}"\n'
            "kind: evaluator\n"
            "name:\n"
            "  zh_cn: ACME 碳排放评价器\n"
            "  en_us: ACME Carbon Evaluator\n"
            "description: ACME evaluator plugin.\n"
            "license: MPL-2.0\n"
            "compatibility:\n"
            '  pies: ">=1.3.0,<2.0.0"\n'
            "consumes:\n"
            "  - ies.engineering-solution@1.0.0\n"
            "produces:\n"
            "  - ies.evaluation-report@1.0.0\n"
            "outputs:\n"
            "  - metrics\n"
            "runtime:\n"
            '  entrypoint: ["python3", "evaluate.py"]\n'
            "  language: python\n"
            '  python: "3.12"\n'
            "parameters_schema:\n"
            "  type: object\n"
            "  additionalProperties: false\n"
            "  properties: {}\n"
            "resources:\n"
            "  default: {cpu: 1, memory_mb: 128, timeout_seconds: 60, process_limit: 8}\n"
            "  maximum: {cpu: 2, memory_mb: 256, timeout_seconds: 120, process_limit: 16}\n"
            "tests:\n"
            "  - id: minimal\n"
            "    in: tests/minimal/in\n"
            "    expected: tests/minimal/expected\n"
        ),
        encoding="utf-8",
    )
    import_side_effect = (
        f"from pathlib import Path\nPath({str(sentinel)!r}).write_text('executed', encoding='utf-8')\n"
        if sentinel is not None
        else ""
    )
    (src / "evaluate.py").write_text(
        f"{import_side_effect}if __name__ == '__main__':\n    pass\n",
        encoding="utf-8",
    )
    (src / "README.md").write_text(
        f"# {plugin_id}\n\nContract `ies.evaluation-report@1.0.0`.\n{readme_extra}",
        encoding="utf-8",
    )
    (src / "LICENSE").write_text("MPL-2.0\n", encoding="utf-8")
    _write_json_file(src / "tests/minimal/in/parameters.json", {})
    _write_json_file(
        src / "tests/minimal/expected/evaluation_report.json",
        {
            "schema": "ies.evaluation-report",
            "schema_version": "1.0.0",
            "title": "Stub",
            "evaluator": f"{plugin_id}@{version}",
            "metrics": [],
            "charts": [],
            "tables": [],
        },
    )
    out_zip = tmp_path / f"{plugin_id}-{version}.algorithm.zip"
    return _pack_plugin_dir(src, out_zip)


def _make_settings(smtp_port: int, github_url: str, **overrides: Any) -> GatewaySettings:
    kwargs: dict[str, Any] = {
        "market_hmac_secret": SECRET,
        "market_repo": "ThermalEng/pIES-Market",
        "market_base_branch": "main",
        "github_token": "ghp_test_minimal_token",
        "github_api_base": github_url,
        "smtp_host": "127.0.0.1",
        "smtp_port": smtp_port,
        "smtp_from": "noreply@pies-market.local",
        "otp_cooldown_seconds": 0,
        **overrides,
    }
    return GatewaySettings(**kwargs)


def _authenticate_email(client: TestClient, smtp: _LocalSmtpServer, email: str) -> str:
    req_resp = client.post("/v1/otp/request", json={"email": email})
    assert req_resp.status_code == 200, req_resp.text
    challenge = req_resp.json()["challenge_token"]
    otp = smtp.last_otp()
    assert otp not in req_resp.text
    assert email.lower() not in req_resp.text
    ver_resp = client.post(
        "/v1/otp/verify",
        json={"email": email, "otp_code": otp, "challenge_token": challenge},
    )
    assert ver_resp.status_code == 200, ver_resp.text
    return str(ver_resp.json()["submission_token"])


def test_stateless_otp_challenge_and_submission_token_roundtrip() -> None:
    challenge = issue_otp_challenge(
        email="Maintainer@Acme.org",
        otp_code="482910",
        hmac_secret=SECRET,
        ttl_seconds=300,
        now=1000,
    )
    assert "maintainer" not in challenge.lower()
    claims = verify_otp_challenge(
        challenge,
        email="maintainer@acme.org",
        otp_code="482910",
        hmac_secret=SECRET,
        now=1100,
    )
    assert claims["email_digest"] == compute_publisher_email_digest(
        "maintainer@acme.org", hmac_secret=SECRET
    )

    with pytest.raises(GatewayValidationError, match="Invalid OTP code"):
        verify_otp_challenge(
            challenge,
            email="maintainer@acme.org",
            otp_code="000000",
            hmac_secret=SECRET,
            now=1100,
        )
    with pytest.raises(GatewayValidationError, match="email mismatch"):
        verify_otp_challenge(
            challenge,
            email="other@acme.org",
            otp_code="482910",
            hmac_secret=SECRET,
            now=1100,
        )
    with pytest.raises(GatewayValidationError, match="expired"):
        verify_otp_challenge(
            challenge,
            email="maintainer@acme.org",
            otp_code="482910",
            hmac_secret=SECRET,
            now=1301,
        )

    sub_token = issue_submission_token(
        email="maintainer@acme.org",
        hmac_secret=SECRET,
        ttl_seconds=600,
        now=2000,
    )
    assert "maintainer" not in sub_token.lower()
    sub_claims = verify_submission_token(
        sub_token,
        hmac_secret=SECRET,
        expected_email="Maintainer@Acme.org",
        now=2200,
    )
    assert sub_claims["email_digest"] == claims["email_digest"]

    with pytest.raises(GatewayValidationError, match="purpose"):
        verify_submission_token(challenge, hmac_secret=SECRET, now=1100)
    with pytest.raises(GatewayValidationError, match="purpose"):
        verify_otp_challenge(
            sub_token,
            email="maintainer@acme.org",
            otp_code="482910",
            hmac_secret=SECRET,
            now=2200,
        )
    with pytest.raises(GatewayValidationError, match="signature"):
        verify_submission_token(sub_token + "x", hmac_secret=SECRET, now=2200)
    with pytest.raises(GatewayValidationError, match="expired"):
        verify_submission_token(sub_token, hmac_secret=SECRET, now=2601)


def test_e2e_device_and_plugin_submissions_and_conflict(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    initial_pub = 'schema: ies.publishers\nschema_version: "1.0.0"\npublishers: {}\n'
    author_email = "Maintainer@Acme.Example"
    sentinel = tmp_path / "untrusted_plugin_executed.flag"
    plugin_zip = _build_plugin_zip(tmp_path, sentinel=sentinel)

    with _LocalSmtpServer() as smtp, _MockGitHubServer(initial_pub) as gh:
        app = create_app(_make_settings(smtp.port, gh.base_url))
        client = TestClient(app)

        assert client.get("/healthz").json() == {"status": "ok"}
        token = _authenticate_email(client, smtp, author_email)

        # 1) Submit device model -> 201 PR #1 claiming publisher 'acme'
        dev_resp = client.post(
            "/v1/submissions",
            headers={"Authorization": f"Bearer {token}"},
            data={
                "kind": "device_model",
                "revision": "1",
                "license": "MPL-2.0",
                "notes": "Compatible with ies.device-model@1.0.0",
            },
            files={"file": ("acme.device.chp_unit-r1.device.yaml", _sample_device_yaml().encode())},
        )
        assert dev_resp.status_code == 201, dev_resp.text
        dev_body = dev_resp.json()
        assert dev_body["duplicate"] is False
        assert dev_body["pr_number"] == 1
        assert dev_body["branch"] == "submit/acme.device.chp_unit-r1"

        # 2) Repeat device submission while PR #1 is open -> 409 explicit conflict
        dup_resp = client.post(
            "/v1/submissions",
            headers={"Authorization": f"Bearer {token}"},
            data={"kind": "device_model", "revision": "1"},
            files={"file": ("acme.device.chp_unit-r1.device.yaml", _sample_device_yaml().encode())},
        )
        assert dup_resp.status_code == 409, dup_resp.text
        assert len(gh.pulls) == 1

        # Simulate PR #1 merged to main (so acme is now in main publishers.yaml)
        gh.advance_main(gh.branches[dev_body["branch"]])

        # 3) Submit algorithm plugin ZIP (with matching license & contract@semver) -> 201 PR #2
        plug_resp = client.post(
            "/v1/submissions",
            headers={"Authorization": f"Bearer {token}"},
            data={"kind": "evaluator", "license": "MPL-2.0"},
            files={"file": ("acme.evaluator.carbon-1.0.0.algorithm.zip", plugin_zip.read_bytes())},
        )
        assert plug_resp.status_code == 201, plug_resp.text
        plug_body = plug_resp.json()
        assert plug_body["duplicate"] is False
        assert plug_body["pr_number"] == 2
        assert plug_body["branch"] == "submit/acme.evaluator.carbon-1.0.0"
        assert not sentinel.exists()

        # Materialize the PR #2 tree on disk and verify committed market layout & schemas!
        checkout = tmp_path / "pr_checkout"
        for rel_path, content in gh.branches[plug_body["branch"]].items():
            dest = checkout / rel_path
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(content)

        pub_doc = validate_publishers_registry(
            load_safe_yaml((checkout / "publishers.yaml").read_text(encoding="utf-8"))
        )
        assert list(pub_doc["publishers"]) == ["acme"]
        dev_dir = checkout / "artifacts/acme/acme.device.chp_unit/r1"
        dev_meta = load_safe_yaml((dev_dir / "meta.yaml").read_text(encoding="utf-8"))
        assert dev_meta["compatibility"] == {"pies": ">=1.5.0,<2.0.0"}
        validate_device_model_mapping(
            load_safe_yaml((dev_dir / "acme.device.chp_unit.device.yaml").read_text(encoding="utf-8"))
        )
        plug_dir = checkout / "artifacts/acme/acme.evaluator.carbon/1.0.0"
        plug_meta = load_safe_yaml((plug_dir / "meta.yaml").read_text(encoding="utf-8"))
        assert plug_meta["compatibility"] == {"pies": ">=1.3.0,<2.0.0"}
        parsed_manifest, _ = validate_plugin_zip_preflight(
            plug_dir / "acme.evaluator.carbon-1.0.0.algorithm.zip"
        )
        assert parsed_manifest.plugin_id == "acme.evaluator.carbon"

        for pr in gh.pulls:
            assert "maintainer" not in pr["body"].lower()
            assert "acme.example" not in pr["body"].lower()
        assert "maintainer" not in caplog.text.lower()
        assert "acme.example" not in caplog.text.lower()


def test_missing_publishers_registry_returns_502_without_github_writes() -> None:
    initial_pub = 'schema: ies.publishers\nschema_version: "1.0.0"\npublishers: {}\n'
    with _LocalSmtpServer() as smtp, _MockGitHubServer(initial_pub) as gh:
        gh.advance_main({})
        client = TestClient(create_app(_make_settings(smtp.port, gh.base_url)))
        token = issue_submission_token(email="dev@acme.org", hmac_secret=SECRET)

        response = client.post(
            "/v1/submissions",
            headers={"Authorization": f"Bearer {token}"},
            data={"kind": "device_model", "revision": "1"},
            files={"file": ("acme.device.chp_unit-r1.device.yaml", _sample_device_yaml().encode())},
        )

        assert response.status_code == 502, response.text
        assert response.json() == {
            "detail": "Failed to read publishers.yaml from GitHub: HTTP 404"
        }
        assert gh.write_calls == []
        assert set(gh.branches) == {"main"}
        assert gh.pulls == []


def test_git_failure_and_branch_conflict_409(tmp_path: Path) -> None:
    del tmp_path
    owner_digest = compute_publisher_email_digest("dev@acme.org", hmac_secret=SECRET)
    initial_pub = (
        'schema: ies.publishers\nschema_version: "1.0.0"\n'
        "publishers:\n"
        "  acme:\n"
        f'    email_digest: "{owner_digest}"\n'
        '    created_at: "2026-11-28T00:00:00Z"\n'
        "    status: active\n"
    )
    with _LocalSmtpServer() as smtp, _MockGitHubServer(initial_pub) as gh:
        client = TestClient(create_app(_make_settings(smtp.port, gh.base_url)))
        token = issue_submission_token(email="dev@acme.org", hmac_secret=SECRET)
        branch = "submit/acme.device.chp_unit-r1"

        # 1) Tree failure must NOT create an orphaned branch ref
        gh.fail_next_tree = True
        r1 = client.post(
            "/v1/submissions",
            headers={"Authorization": f"Bearer {token}"},
            data={"kind": "device_model", "revision": "1"},
            files={"file": ("acme.device.chp_unit-r1.device.yaml", _sample_device_yaml().encode())},
        )
        assert r1.status_code == 502
        assert branch not in gh.branches

        # 2) Existing branch without an open PR -> explicit 409 without overwriting
        branch_r2 = "submit/acme.device.chp_unit-r2"
        existing_yaml = _sample_device_yaml().replace("0.4", "0.45").encode("utf-8")
        gh.trees["tree-existing-r2"] = {
            **gh.branches["main"],
            "artifacts/acme/acme.device.chp_unit/r2/acme.device.chp_unit.device.yaml": existing_yaml,
        }
        gh.commits["commit-existing-r2"] = {
            "tree": {"sha": "tree-existing-r2"},
            "parents": [gh.branch_heads["main"]],
        }
        gh.branches[branch_r2] = dict(gh.trees["tree-existing-r2"])
        gh.branch_heads[branch_r2] = "commit-existing-r2"
        r_conflict = client.post(
            "/v1/submissions",
            headers={"Authorization": f"Bearer {token}"},
            data={"kind": "device_model", "revision": "2"},
            files={"file": ("acme.device.chp_unit-r2.device.yaml", _sample_device_yaml().encode())},
        )
        assert r_conflict.status_code == 409, r_conflict.text
        assert gh.branch_heads[branch_r2] == "commit-existing-r2"
        assert all(method != "PATCH" for method, _ in gh.write_calls)


def test_zip_entries_and_zipslip_without_email_scan_or_entry_cap(tmp_path: Path) -> None:
    owner_digest = compute_publisher_email_digest("owner@acme.org", hmac_secret=SECRET)
    pub_yaml = (
        'schema: ies.publishers\nschema_version: "1.0.0"\n'
        "publishers:\n"
        "  acme:\n"
        f'    email_digest: "{owner_digest}"\n'
        '    created_at: "2026-11-28T00:00:00Z"\n'
        "    status: active\n"
    )
    with _LocalSmtpServer() as smtp, _MockGitHubServer(pub_yaml) as gh:
        client = TestClient(create_app(_make_settings(smtp.port, gh.base_url)))
        owner_token = issue_submission_token(email="owner@acme.org", hmac_secret=SECRET)

        # >256 entries and normal text files containing '@' are allowed
        plugin_zip = _build_plugin_zip(
            tmp_path / "ext_ok",
            plugin_id="acme.evaluator.extok",
            readme_extra="\nContact: support@acme.org\n",
        )
        with zipfile.ZipFile(plugin_zip, "a") as zf:
            for idx in range(260):
                zf.writestr(f"assets/item_{idx:03d}.txt", b"ok")
        r_ok = client.post(
            "/v1/submissions",
            headers={"Authorization": f"Bearer {owner_token}"},
            data={"kind": "evaluator"},
            files={"file": ("acme.evaluator.extok-1.0.0.algorithm.zip", plugin_zip.read_bytes())},
        )
        assert r_ok.status_code == 201, r_ok.text

        # ZipSlip path traversal is still rejected with 422 before extraction
        zipslip = tmp_path / "zipslip.algorithm.zip"
        with zipfile.ZipFile(zipslip, "w") as zf:
            zf.writestr("../escape.txt", b"evil")
        r_slip = client.post(
            "/v1/submissions",
            headers={"Authorization": f"Bearer {owner_token}"},
            data={"kind": "evaluator"},
            files={"file": ("zipslip.algorithm.zip", zipslip.read_bytes())},
        )
        assert r_slip.status_code == 422


def test_auth_token_failures_smtp_sanitization_and_otp_cooldown(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    with _LocalSmtpServer() as smtp, _MockGitHubServer(
        'schema: ies.publishers\nschema_version: "1.0.0"\npublishers: {}\n'
    ) as gh:
        cfg = _make_settings(smtp.port, gh.base_url, otp_cooldown_seconds=60)
        client = TestClient(create_app(cfg))

        # Invalid/expired/tampered OTP & submission tokens -> 401
        expired_challenge = issue_otp_challenge(
            email="dev@acme.org",
            otp_code="123456",
            hmac_secret=SECRET,
            ttl_seconds=1,
            now=int(time.time()) - 10,
        )
        assert (
            client.post(
                "/v1/otp/verify",
                json={"email": "dev@acme.org", "otp_code": "123456", "challenge_token": expired_challenge},
            ).status_code
            == 401
        )
        assert (
            client.post(
                "/v1/otp/verify",
                json={
                    "email": "dev@acme.org",
                    "otp_code": "123456",
                    "challenge_token": f"{expired_challenge}x",
                },
            ).status_code
            == 401
        )

        expired_sub = issue_submission_token(
            email="dev@acme.org",
            hmac_secret=SECRET,
            ttl_seconds=1,
            now=int(time.time()) - 10,
        )
        for bad_bearer in (expired_challenge, expired_sub, "bad.token"):
            resp = client.post(
                "/v1/submissions",
                headers={"Authorization": f"Bearer {bad_bearer}"},
                data={"kind": "device_model", "revision": "1"},
                files={"file": ("dev.device.yaml", _sample_device_yaml().encode())},
            )
            assert resp.status_code == 401

        assert (
            client.post(
                "/v1/submissions",
                data={"kind": "device_model", "revision": "1"},
                files={"file": ("dev.device.yaml", _sample_device_yaml().encode())},
            ).status_code
            == 401
        )

        # Simple per-email OTP send cooldown -> 429 on immediate resend for same email,
        # while a different email still succeeds and /v1/otp/verify is not throttled.
        assert client.post("/v1/otp/request", json={"email": "u1@acme.org"}).status_code == 200
        limited = client.post("/v1/otp/request", json={"email": " U1@acme.org "})
        assert limited.status_code == 429
        assert "Retry-After" in limited.headers
        assert client.post("/v1/otp/request", json={"email": "u2@acme.org"}).status_code == 200

        verify_payload = {"email": "u2@acme.org", "otp_code": "000000", "challenge_token": "bad.tok"}
        for _ in range(3):
            assert client.post("/v1/otp/verify", json=verify_payload).status_code == 401

        # SMTPRecipientsRefused must be sanitized (zero plaintext email in HTTP response or logs)
        class BrokenSmtp:
            def __init__(self, *args: object, **kwargs: object) -> None:
                del args, kwargs

            def __enter__(self) -> BrokenSmtp:
                return self

            def __exit__(self, *args: object) -> None:
                del args

            def send_message(self, msg: object) -> None:
                del msg
                raise smtplib.SMTPRecipientsRefused({"secret_user@private.org": (550, b"5.1.1 Refused")})

        monkeypatch.setattr(smtplib, "SMTP", BrokenSmtp)
        smtp_client = TestClient(create_app(cfg))
        caplog.clear()
        smtp_err = smtp_client.post("/v1/otp/request", json={"email": "secret_user@private.org"})
        assert smtp_err.status_code == 502
        assert "secret_user@private.org" not in smtp_err.text
        assert "secret_user@private.org" not in caplog.text


def test_publisher_conflicts_overrides_and_size_bounds(tmp_path: Path) -> None:
    owner_digest = compute_publisher_email_digest("owner@acme.org", hmac_secret=SECRET)
    other_digest = compute_publisher_email_digest("frozen@beta.org", hmac_secret=SECRET)
    pub_yaml = (
        'schema: ies.publishers\nschema_version: "1.0.0"\n'
        "publishers:\n"
        "  acme:\n"
        f'    email_digest: "{owner_digest}"\n'
        '    created_at: "2026-11-28T00:00:00Z"\n'
        "    status: active\n"
        "  beta:\n"
        f'    email_digest: "{other_digest}"\n'
        '    created_at: "2026-11-28T00:00:00Z"\n'
        "    status: suspended\n"
    )
    with _LocalSmtpServer() as smtp, _MockGitHubServer(pub_yaml) as gh:
        cfg = _make_settings(smtp.port, gh.base_url, max_upload_bytes=16384)
        client = TestClient(create_app(cfg))

        owner_token = issue_submission_token(email="owner@acme.org", hmac_secret=SECRET)
        intruder_token = issue_submission_token(email="intruder@evil.org", hmac_secret=SECRET)
        suspended_token = issue_submission_token(email="frozen@beta.org", hmac_secret=SECRET)
        ns = _generate_public_namespace()

        # 1) Wrong publisher digest -> 403
        assert (
            client.post(
                "/v1/submissions",
                headers={"Authorization": f"Bearer {intruder_token}"},
                data={"kind": "device_model", "revision": "1"},
                files={"file": ("acme.device.chp.device.yaml", _sample_device_yaml().encode())},
            ).status_code
            == 403
        )

        # 2) Suspended publisher -> 403
        beta_yaml = _sample_device_yaml("beta.device.chp").encode()
        assert (
            client.post(
                "/v1/submissions",
                headers={"Authorization": f"Bearer {suspended_token}"},
                data={"kind": "device_model", "revision": "1"},
                files={"file": ("beta.device.chp.device.yaml", beta_yaml)},
            ).status_code
            == 403
        )

        # 3) Reserved ies.*, admin.*, user.<ns>.* -> 403
        for forbidden_id in ("ies.device.chp", "admin.device.chp", f"user.{ns}.device.chp"):
            forb_yaml = _sample_device_yaml(forbidden_id).encode()
            r_forb = client.post(
                "/v1/submissions",
                headers={"Authorization": f"Bearer {intruder_token}"},
                data={"kind": "device_model", "revision": "1"},
                files={"file": (f"{forbidden_id}.device.yaml", forb_yaml)},
            )
            assert r_forb.status_code == 403

        # 4) Malformed YAML -> sanitized 422 (never 500)
        assert (
            client.post(
                "/v1/submissions",
                headers={"Authorization": f"Bearer {intruder_token}"},
                data={"kind": "device_model", "revision": "1"},
                files={"file": ("bad.device.yaml", b"schema: [unclosed")},
            ).status_code
            == 422
        )

        # 5) Conflicting license, invalid compatibility_json, & retired sdk keys rejected (422)
        clean_zip = _build_plugin_zip(tmp_path / "clean", plugin_id="acme.evaluator.clean")
        assert (
            client.post(
                "/v1/submissions",
                headers={"Authorization": f"Bearer {owner_token}"},
                data={"kind": "evaluator", "license": "MIT"},
                files={"file": ("acme.evaluator.clean-1.0.0.algorithm.zip", clean_zip.read_bytes())},
            ).status_code
            == 422
        )
        for bad_compat in (
            '{"pies": 123}',
            '{"pies": ">=1.3.0,<2.0.0", "sdk": ">=1.2.0"}',
            '{"pies/sdk": ">=1.2.0"}',
        ):
            assert (
                client.post(
                    "/v1/submissions",
                    headers={"Authorization": f"Bearer {owner_token}"},
                    data={"kind": "evaluator", "compatibility_json": bad_compat},
                    files={"file": ("acme.evaluator.clean-1.0.0.algorithm.zip", clean_zip.read_bytes())},
                ).status_code
                == 422
            )

        # 6) ZIP-bomb expanded size check rejects BEFORE extraction -> 413
        bomb_zip = tmp_path / "bomb.algorithm.zip"
        with zipfile.ZipFile(bomb_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("huge.txt", b"A" * (cfg.max_upload_bytes * 5))
        assert bomb_zip.stat().st_size < cfg.max_upload_bytes
        assert (
            client.post(
                "/v1/submissions",
                headers={"Authorization": f"Bearer {owner_token}"},
                data={"kind": "evaluator"},
                files={"file": ("bomb.algorithm.zip", bomb_zip.read_bytes())},
            ).status_code
            == 413
        )

        # 7) Upload exceeding max_upload_bytes returns 413
        assert (
            client.post(
                "/v1/submissions",
                headers={"Authorization": f"Bearer {owner_token}"},
                data={"kind": "device_model", "revision": "1"},
                files={"file": ("big.device.yaml", b"x" * 20000)},
            ).status_code
            == 413
        )
        assert gh.write_calls == []


def test_zero_iesplan_and_database_imports() -> None:
    py_files = sorted(GATEWAY_SRC_DIR.rglob("*.py"))
    assert py_files
    for py_file in py_files:
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    root = alias.name.split(".", 1)[0]
                    assert root not in _FORBIDDEN_MODULE_PREFIXES, f"{py_file} imports {alias.name}"
            elif isinstance(node, ast.ImportFrom) and node.module:
                root = node.module.split(".", 1)[0]
                assert root not in _FORBIDDEN_MODULE_PREFIXES, f"{py_file} imports {node.module}"
