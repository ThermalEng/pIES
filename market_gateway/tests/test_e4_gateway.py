"""Unit and local sandbox E2E tests for stateless `pies_market_gateway`."""

from __future__ import annotations

import ast
import base64
import email as email_stdlib
import hashlib
import hmac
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
from email.header import decode_header
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.metadata import version
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import pytest
from fastapi.testclient import TestClient

from pies_market_gateway import GatewaySettings, __version__, create_app
from pies_market_gateway.contracts import (
    GatewayValidationError,
    extract_submission_metadata_from_pr_body,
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
WEBHOOK_SECRET = "e4-gateway-test-webhook-secret"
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


def _decode_mime_header(raw_val: str | None) -> str:
    if not raw_val:
        return ""
    parts = decode_header(raw_val)
    out: list[str] = []
    for chunk, charset in parts:
        if isinstance(chunk, bytes):
            out.append(chunk.decode(charset or "utf-8", errors="replace"))
        else:
            out.append(str(chunk))
    return "".join(out)


class _LocalSmtpServer:
    """Minimal real TCP SMTP server capturing messages for E2E verification."""

    def __init__(self) -> None:
        outer = self
        self.messages: list[str] = []
        self.parsed_messages: list[dict[str, str]] = []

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
                            raw_bytes = b"".join(lines)
                            raw_text = raw_bytes.decode("utf-8", errors="replace")
                            outer.messages.append(raw_text)
                            msg = email_stdlib.message_from_bytes(raw_bytes)
                            payload = msg.get_payload(decode=True)
                            body = (
                                payload.decode(msg.get_content_charset() or "utf-8", errors="replace")
                                if isinstance(payload, bytes)
                                else str(msg.get_payload() or "")
                            )
                            outer.parsed_messages.append(
                                {
                                    "to": str(msg.get("To") or ""),
                                    "from": str(msg.get("From") or ""),
                                    "subject": _decode_mime_header(msg.get("Subject")),
                                    "body": body,
                                }
                            )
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
        assert self.parsed_messages, "No SMTP OTP message captured"
        body = self.parsed_messages[-1]["body"]
        match = re.search(r"verification code is:\s*(\d{6})", body)
        assert match is not None, f"OTP not found in SMTP body: {body}"
        return match.group(1)


class _MockGitHubServer:
    """Real local HTTP mock GitHub REST API supporting Git Data API, Pulls, and Actions."""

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
        self.run_jobs: dict[int, list[dict[str, Any]]] = {}
        self.job_logs: dict[int, str] = {}
        self.issue_comments: dict[int, list[dict[str, Any]]] = {}
        self.pr_reviews: dict[int, list[dict[str, Any]]] = {}
        self.write_calls: list[tuple[str, str]] = []
        self.fail_next_tree: bool = False
        self.fail_next_pull: bool = False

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

    def close_pr(self, pr_number: int, *, merged: bool = False) -> dict[str, Any]:
        for pr in self.pulls:
            if pr["number"] == pr_number:
                pr["state"] = "closed"
                pr["merged"] = merged
                pr["merged_at"] = "2026-12-04T00:00:00Z" if merged else None
                if merged:
                    branch = pr["head"]["ref"]
                    self.advance_main(self.branches[branch])
                return pr
        raise KeyError(pr_number)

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

            def _send_text(self, code: int, text: str) -> None:
                body = text.encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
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
                    file_path = path.removeprefix("/repos/ThermalEng/pIES-Market/contents/").strip("/")
                    ref = qs.get("ref", ["main"])[0]
                    if ref in outer.commits:
                        tree = outer.trees[outer.commits[ref]["tree"]["sha"]]
                    else:
                        tree = outer.branches.get(ref, {})
                    if file_path in tree:
                        raw = tree[file_path]
                        self._send(
                            200,
                            {
                                "type": "file",
                                "path": file_path,
                                "sha": outer.register_blob(raw),
                                "content": base64.b64encode(raw).decode("ascii"),
                            },
                        )
                        return
                    dir_prefix = file_path + "/"
                    children = [
                        {"type": "file", "path": p}
                        for p in sorted(tree)
                        if p.startswith(dir_prefix)
                    ]
                    if children:
                        self._send(200, children)
                        return
                    self._send(404, {"message": "Not Found"})
                    return
                if path == "/repos/ThermalEng/pIES-Market/pulls":
                    state = qs.get("state", ["open"])[0]
                    head = qs.get("head", [""])[0]
                    matches = [
                        pr
                        for pr in outer.pulls
                        if (state == "all" or pr["state"] == state)
                        and (not head or pr["head_label"] == head)
                    ]
                    self._send(200, matches)
                    return
                if m := re.fullmatch(r"/repos/ThermalEng/pIES-Market/pulls/(\d+)", path):
                    num = int(m.group(1))
                    for pr in outer.pulls:
                        if pr["number"] == num:
                            self._send(200, pr)
                            return
                    self._send(404, {"message": "PR not found"})
                    return
                if m := re.fullmatch(r"/repos/ThermalEng/pIES-Market/pulls/(\d+)/reviews", path):
                    num = int(m.group(1))
                    self._send(200, outer.pr_reviews.get(num, []))
                    return
                if m := re.fullmatch(r"/repos/ThermalEng/pIES-Market/issues/(\d+)/comments", path):
                    num = int(m.group(1))
                    self._send(200, outer.issue_comments.get(num, []))
                    return
                if m := re.fullmatch(r"/repos/ThermalEng/pIES-Market/actions/runs/(\d+)/jobs", path):
                    run_id = int(m.group(1))
                    self._send(200, {"jobs": outer.run_jobs.get(run_id, [])})
                    return
                if m := re.fullmatch(r"/repos/ThermalEng/pIES-Market/actions/jobs/(\d+)/logs", path):
                    job_id = int(m.group(1))
                    if job_id not in outer.job_logs:
                        self._send(404, {"message": "Log not found"})
                        return
                    self._send_text(200, outer.job_logs[job_id])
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
                        if entry.get("sha") is None:
                            base_tree.pop(entry["path"], None)
                        else:
                            base_tree[entry["path"]] = outer.blobs[entry["sha"]]
                    tsha = f"tree-{len(outer.trees) + 1}"
                    outer.trees[tsha] = base_tree
                    self._send(201, {"sha": tsha})
                    return
                if path == "/repos/ThermalEng/pIES-Market/git/commits":
                    csha = f"commit-{len(outer.commits) + 1}"
                    outer.commits[csha] = {
                        "message": str(data.get("message") or ""),
                        "tree": {"sha": str(data["tree"])},
                        "parents": list(data["parents"]),
                    }
                    self._send(201, {"sha": csha})
                    return
                if path == "/repos/ThermalEng/pIES-Market/git/refs":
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
                    head_branch = str(data["head"])
                    pr = {
                        "number": num,
                        "html_url": f"https://github.com/ThermalEng/pIES-Market/pull/{num}",
                        "state": "open",
                        "merged": False,
                        "merged_at": None,
                        "head": {
                            "ref": head_branch,
                            "sha": outer.branch_heads[head_branch],
                            "repo": {"full_name": "ThermalEng/pIES-Market"},
                        },
                        "head_label": f"ThermalEng:{head_branch}",
                        "base": {
                            "ref": str(data["base"]),
                            "repo": {"full_name": "ThermalEng/pIES-Market"},
                        },
                        "title": data["title"],
                        "body": data["body"],
                    }
                    outer.pulls.append(pr)
                    self._send(201, pr)
                    return
                self._send(404, {"message": f"Unhandled POST {path}"})

            def do_PATCH(self) -> None:
                path = urlparse(self.path).path
                data = self._read_json()
                outer.write_calls.append(("PATCH", path))
                ref_prefix = "/repos/ThermalEng/pIES-Market/git/refs/heads/"
                if path.startswith(ref_prefix):
                    branch = path.removeprefix(ref_prefix)
                    if branch not in outer.branch_heads:
                        self._send(404, {"message": "Branch not found"})
                        return
                    new_sha = str(data["sha"])
                    force = bool(data.get("force", False))
                    old_sha = outer.branch_heads[branch]
                    if not force and old_sha not in outer.commits[new_sha]["parents"]:
                        self._send(422, {"message": "Update is not a fast forward"})
                        return
                    outer.branch_heads[branch] = new_sha
                    outer.branches[branch] = dict(outer.trees[outer.commits[new_sha]["tree"]["sha"]])
                    for pr in outer.pulls:
                        if pr["state"] == "open" and pr["head"]["ref"] == branch:
                            pr["head"]["sha"] = new_sha
                    self._send(200, {"ref": f"refs/heads/{branch}", "object": {"sha": new_sha}})
                    return
                if m := re.fullmatch(r"/repos/ThermalEng/pIES-Market/pulls/(\d+)", path):
                    num = int(m.group(1))
                    for pr in outer.pulls:
                        if pr["number"] == num:
                            if "body" in data:
                                pr["body"] = data["body"]
                            self._send(200, pr)
                            return
                    self._send(404, {"message": "PR not found"})
                    return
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
        "  category: conversion\n"
        "  tier: generic\n"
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


def _sample_device_zip(
    device_id: str = "acme.device.chp_unit",
    *,
    yaml_bytes: bytes | None = None,
    extra_files: dict[str, bytes] | None = None,
) -> bytes:
    import io

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            f"{device_id}.device.yaml",
            yaml_bytes if yaml_bytes is not None else _sample_device_yaml(device_id).encode("utf-8"),
        )
        for rel_path, content in sorted((extra_files or {}).items()):
            zf.writestr(rel_path, content)
    return buf.getvalue()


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
            '  pies: ">=1.3.0,<3.0.0"\n'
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


def test_gateway_domain_agnostic_passthrough_and_envelope_guards(tmp_path: Path) -> None:
    """Gateway passes through unknown/future domain fields while enforcing minimal routing envelopes."""
    initial_pub = (
        'schema: ies.publishers\nschema_version: "1.0.0"\n'
        "publishers:\n"
        "  acme:\n"
        '    email: "owner@acme.org"\n'
        '    created_at: "2026-12-01T00:00:00Z"\n'
        "    status: active\n"
    )
    future_device_yaml = (
        b"schema: ies.device-model\n"
        b'schema_version: "1.0.0"\n'
        b"device:\n"
        b"  id: acme.device.future_unit\n"
        b"inputs:\n"
        b"  legacy_field: true\n"
        b"regional_economics:\n"
        b"  currency: FUTURE_CUR\n"
        b"  capex_unit: FUTURE_CUR/kW\n"
        b"migration:\n"
        b'  from_version: "1.9.0"\n'
    )
    custom_csv = b"\xef\xbb\xbfcustom_col,value\n0,42.5\n"
    future_device_zip = _sample_device_zip(
        "acme.device.future_unit",
        yaml_bytes=future_device_yaml,
        extra_files={"data/custom_future.csv": custom_csv},
    )

    # Plugin with unknown/future domain fields and NO tests/, LICENSE, README.md, runtime, or resources
    minimal_plugin_zip = tmp_path / "acme.evaluator.future-1.0.0.algorithm.zip"
    future_plugin_yaml = (
        b"schema: ies.algorithm-plugin\n"
        b'schema_version: "1.0.0"\n'
        b"plugin_id: acme.evaluator.future\n"
        b'version: "1.0.0"\n'
        b"kind: evaluator\n"
        b"name:\n"
        b"  en_us: Future Evaluator\n"
        b"description: Future domain schema passthrough.\n"
        b"license: MPL-2.0\n"
        b"compatibility:\n"
        b'  pies: ">=2.0.0,<3.0.0"\n'
        b"regional_economics:\n"
        b"  currency: FUTURE_CUR\n"
        b"migration:\n"
        b"  notes: future-only\n"
        b"indicators:\n"
        b"  - id: dup\n"
        b"    unit: kgCO2/unknown_future_unit\n"
        b"  - id: dup\n"
        b"    unit: 1 kgCO2/kWh\n"
    )
    with zipfile.ZipFile(minimal_plugin_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("plugin.yaml", future_plugin_yaml)
        zf.writestr("run.py", b"print('ok')\n")

    parsed_manifest, readme_bytes = validate_plugin_zip_preflight(minimal_plugin_zip)
    assert parsed_manifest.plugin_id == "acme.evaluator.future"
    assert parsed_manifest.version == "1.0.0"
    assert parsed_manifest.consumes == ()
    assert parsed_manifest.produces == ()
    assert readme_bytes is None

    # End-to-end submission for both future device (missing device.names fallback) and minimal plugin
    with _LocalSmtpServer() as smtp, _MockGitHubServer(initial_pub) as gh:
        client = TestClient(create_app(_make_settings(smtp.port, gh.base_url)))
        owner_token = issue_submission_token(email="owner@acme.org", hmac_secret=SECRET)

        r_dev = client.post(
            "/v1/submissions",
            headers={"Authorization": f"Bearer {owner_token}"},
            data={"kind": "device_model", "revision": "1"},
            files={"file": ("acme.device.future_unit-r1.device.zip", future_device_zip)},
        )
        assert r_dev.status_code == 201, r_dev.text
        dev_branch = r_dev.json()["branch"]
        dev_meta = load_safe_yaml(
            gh.branches[dev_branch]["artifacts/acme/acme.device.future_unit/r1/meta.yaml"].decode("utf-8")
        )
        assert dev_meta["name"] == {"en_us": "acme.device.future_unit"}
        assert (
            gh.branches[dev_branch]["artifacts/acme/acme.device.future_unit/r1/data/custom_future.csv"]
            == custom_csv
        )

        r_plug = client.post(
            "/v1/submissions",
            headers={"Authorization": f"Bearer {owner_token}"},
            data={"kind": "evaluator"},
            files={"file": ("acme.evaluator.future-1.0.0.algorithm.zip", minimal_plugin_zip.read_bytes())},
        )
        assert r_plug.status_code == 201, r_plug.text
        plug_branch = r_plug.json()["branch"]
        assert (
            "artifacts/acme/acme.evaluator.future/1.0.0/README.md"
            not in gh.branches[plug_branch]
        )
        assert (
            "artifacts/acme/acme.evaluator.future/1.0.0/acme.evaluator.future-1.0.0.algorithm.zip"
            in gh.branches[plug_branch]
        )

    # Device envelope guards: missing device.id or non-mapping device.names rejected
    with pytest.raises(GatewayValidationError, match="device.id"):
        validate_device_model_mapping({"device": {"names": {"en-US": "Missing ID"}}})
    with pytest.raises(GatewayValidationError, match="device.names"):
        validate_device_model_mapping({"device": {"id": "acme.device.badnames", "names": ["bad"]}})

    # Plugin envelope guards: invalid README encoding/size, duplicate entry, missing required routing fields
    bad_readme_zip = tmp_path / "bad_readme.algorithm.zip"
    with zipfile.ZipFile(bad_readme_zip, "w") as zf:
        zf.writestr("plugin.yaml", future_plugin_yaml)
        zf.writestr("README.md", b"\xff\xfeinvalid-utf8")
    with pytest.raises(GatewayValidationError, match="README.md must be valid UTF-8"):
        validate_plugin_zip_preflight(bad_readme_zip)

    dup_entry_zip = tmp_path / "dup.algorithm.zip"
    with zipfile.ZipFile(dup_entry_zip, "w") as zf:
        zf.writestr("plugin.yaml", future_plugin_yaml)
        zf.writestr("plugin.yaml", future_plugin_yaml)
    with pytest.raises(GatewayValidationError, match="Duplicate entry"):
        validate_plugin_zip_preflight(dup_entry_zip)

    missing_name_zip = tmp_path / "missing_name.algorithm.zip"
    with zipfile.ZipFile(missing_name_zip, "w") as zf:
        zf.writestr(
            "plugin.yaml",
            (
                "schema: ies.algorithm-plugin\n"
                'schema_version: "1.0.0"\n'
                "plugin_id: acme.evaluator.noname\n"
                'version: "1.0.0"\n'
                "kind: evaluator\n"
                "name: {}\n"
                "description: Missing name.\n"
                "license: MPL-2.0\n"
                "compatibility:\n"
                '  pies: ">=2.0.0,<3.0.0"\n'
            ),
        )
    with pytest.raises(GatewayValidationError, match="name"):
        validate_plugin_zip_preflight(missing_name_zip)


def _make_settings(smtp_port: int, github_url: str, **overrides: Any) -> GatewaySettings:
    kwargs: dict[str, Any] = {
        "market_hmac_secret": SECRET,
        "market_repo": "ThermalEng/pIES-Market",
        "market_base_branch": "main",
        "github_token": "ghp_test_minimal_token",
        "github_api_base": github_url,
        "github_webhook_secret": WEBHOOK_SECRET,
        "market_public_url": "https://thermaleng.github.io/pIES-Market/",
        "smtp_host": "127.0.0.1",
        "smtp_port": smtp_port,
        "smtp_from": "noreply@pies-market.local",
        "otp_cooldown_seconds": 0,
        **overrides,
    }
    return GatewaySettings(**kwargs)


def _authenticate_email(client: TestClient, smtp: _LocalSmtpServer, email: str) -> str:
    req_resp = client.post(
        "/v1/otp/request",
        json={"email": email, "public_email_consent": True},
    )
    assert req_resp.status_code == 200, req_resp.text
    challenge = req_resp.json()["challenge_token"]
    otp = smtp.last_otp()
    assert otp not in req_resp.text
    assert "公开联系方式" in smtp.parsed_messages[-1]["body"]
    ver_resp = client.post(
        "/v1/otp/verify",
        json={"email": email, "otp_code": otp, "challenge_token": challenge},
    )
    assert ver_resp.status_code == 200, ver_resp.text
    return str(ver_resp.json()["submission_token"])


def _sign_webhook(body_bytes: bytes, secret: str = WEBHOOK_SECRET) -> str:
    return "sha256=" + hmac.new(secret.encode("utf-8"), body_bytes, hashlib.sha256).hexdigest()


def test_stateless_otp_challenge_and_submission_token_roundtrip() -> None:
    challenge = issue_otp_challenge(
        email="Maintainer@Acme.org",
        otp_code="482910",
        hmac_secret=SECRET,
        ttl_seconds=300,
        now=1000,
    )
    assert "482910" not in challenge
    claims = verify_otp_challenge(
        challenge,
        email="maintainer@acme.org",
        otp_code="482910",
        hmac_secret=SECRET,
        now=1100,
    )
    assert claims["email"] == "maintainer@acme.org"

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
    sub_claims = verify_submission_token(
        sub_token,
        hmac_secret=SECRET,
        expected_email="Maintainer@Acme.org",
        now=2200,
    )
    assert sub_claims["email"] == "maintainer@acme.org"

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


def test_otp_requires_explicit_public_email_consent() -> None:
    initial_pub = 'schema: ies.publishers\nschema_version: "1.0.0"\npublishers: {}\n'
    with _LocalSmtpServer() as smtp, _MockGitHubServer(initial_pub) as gh:
        client = TestClient(create_app(_make_settings(smtp.port, gh.base_url)))

        r_missing = client.post("/v1/otp/request", json={"email": "dev@acme.org"})
        assert r_missing.status_code == 422

        r_false = client.post(
            "/v1/otp/request",
            json={"email": "dev@acme.org", "public_email_consent": False},
        )
        assert r_false.status_code == 422
        assert smtp.parsed_messages == []

        r_ok = client.post(
            "/v1/otp/request",
            json={"email": "dev@acme.org", "public_email_consent": True},
        )
        assert r_ok.status_code == 200
        assert len(smtp.parsed_messages) == 1
        assert smtp.parsed_messages[0]["to"] == "dev@acme.org"
        otp_body = smtp.parsed_messages[0]["body"]
        assert "系统自动发送验证码" in otp_body
        assert "请勿直接回复" in otp_body
        assert "sent automatically by pIES Market" in otp_body
        assert "Please do not reply directly" in otp_body
        assert "pies@team.maopao.fun" in otp_body


def test_e2e_submission_update_stale_cleanup_first_pr_guard_immutability_and_resubmit(
    tmp_path: Path,
) -> None:
    initial_pub = 'schema: ies.publishers\nschema_version: "1.0.0"\npublishers: {}\n'
    author_email = "Maintainer@Acme.Example"
    sentinel = tmp_path / "untrusted_plugin_executed.flag"
    plugin_zip = _build_plugin_zip(tmp_path, sentinel=sentinel)

    with _LocalSmtpServer() as smtp, _MockGitHubServer(initial_pub) as gh:
        app = create_app(_make_settings(smtp.port, gh.base_url))
        client = TestClient(app)

        assert client.get("/healthz").json() == {"status": "ok"}
        assert app.version == __version__ == version("pies-market-gateway") == "2.0.0"
        token = _authenticate_email(client, smtp, author_email)
        other_token = issue_submission_token(email="other@rival.example", hmac_secret=SECRET)

        # 1) First submission claims unregistered publisher 'acme' -> 201 PR #1 (updated=False)
        dev_resp = client.post(
            "/v1/submissions",
            headers={"Authorization": f"Bearer {token}"},
            data={
                "kind": "device_model",
                "revision": "1",
                "license": "MPL-2.0",
                "notes": "Initial submission",
            },
            files={"file": ("acme.device.chp_unit-r1.device.zip", _sample_device_zip())},
        )
        assert dev_resp.status_code == 201, dev_resp.text
        dev_body = dev_resp.json()
        assert dev_body["updated"] is False
        assert dev_body["pr_number"] == 1
        assert dev_body["branch"] == "submit/acme.device.chp_unit-r1"
        pr1_first_head = gh.branch_heads[dev_body["branch"]]
        meta_path = "artifacts/acme/acme.device.chp_unit/r1/meta.yaml"
        meta = load_safe_yaml(gh.branches[dev_body["branch"]][meta_path].decode())
        assert meta["compatibility"] == {"pies": ">=2.0.0,<3.0.0"}

        # Verify PR #1 metadata includes normalized public maintainer_email
        pr1_meta = extract_submission_metadata_from_pr_body(gh.pulls[0]["body"])
        assert pr1_meta is not None
        assert pr1_meta["maintainer_email"] == "maintainer@acme.example"

        # 2) Single-Open-PR rule for unregistered namespace:
        # 2a) Another email trying to claim 'acme' -> 403
        r_squat = client.post(
            "/v1/submissions",
            headers={"Authorization": f"Bearer {other_token}"},
            data={"kind": "device_model", "revision": "1"},
            files={
                "file": (
                    "acme.device.chp_unit-r1.device.zip",
                    _sample_device_zip(),
                )
            },
        )
        assert r_squat.status_code == 403, r_squat.text

        # 2b) Same email submitting a second artifact before initial registration PR #1 merges -> 409
        r_second_before_merge = client.post(
            "/v1/submissions",
            headers={"Authorization": f"Bearer {token}"},
            data={"kind": "device_model", "revision": "1"},
            files={
                "file": (
                    "acme.device.boiler-r1.device.zip",
                    _sample_device_zip("acme.device.boiler"),
                )
            },
        )
        assert r_second_before_merge.status_code == 409, r_second_before_merge.text
        assert "#1" in r_second_before_merge.text

        # 3) Same-version update on Open PR #1 replaces version dir, deletes stale files, appends commit
        # Inject a stale file in PR #1 branch head tree to verify sha:null cleanup
        stale_path = "artifacts/acme/acme.device.chp_unit/r1/stale_extra.txt"
        head_tree_sha = gh.commits[pr1_first_head]["tree"]["sha"]
        gh.trees[head_tree_sha][stale_path] = b"stale"
        gh.branches[dev_body["branch"]][stale_path] = b"stale"

        updated_yaml = _sample_device_yaml().replace("value: 0.4", "value: 0.42").encode()
        updated_zip = _sample_device_zip(
            yaml_bytes=updated_yaml,
            extra_files={
                "data/typical.data.csv": (
                    b"# schema: ies.device-data\n"
                    b"# schema_version: 1.0.0\n"
                    b"# dataset_id: typical_chp\n"
                    b"# source_mode: data_full\n"
                    b"# resolution: 1h\n"
                    b"# unit.power: kW\n"
                    b"step,power\n"
                    + b"".join(f"{i},{100.0 + i}\n".encode() for i in range(24))
                ),
                "assets/overview.svg": b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10"/>',
            },
        )
        # A subsequent major must derive both bounds from the running application.
        app.version = "3.4.5"
        upd_resp = client.post(
            "/v1/submissions",
            headers={"Authorization": f"Bearer {token}"},
            data={
                "kind": "device_model",
                "revision": "1",
                "license": "MPL-2.0",
                "notes": "Fixed efficiency value",
            },
            files={"file": ("acme.device.chp_unit-r1.device.zip", updated_zip)},
        )
        assert upd_resp.status_code == 200, upd_resp.text
        meta = load_safe_yaml(gh.branches[dev_body["branch"]][meta_path].decode())
        assert meta["compatibility"] == {"pies": ">=3.4.5,<4.0.0"}
        app.version = __version__
        upd_body = upd_resp.json()
        assert upd_body["updated"] is True
        assert upd_body["pr_number"] == 1
        assert upd_body["sha256"] == hashlib.sha256(updated_zip).hexdigest()
        pr1_second_head = gh.branch_heads[dev_body["branch"]]
        assert pr1_second_head != pr1_first_head
        assert gh.commits[pr1_second_head]["parents"] == [pr1_first_head]
        assert stale_path not in gh.branches[dev_body["branch"]]
        assert (
            "artifacts/acme/acme.device.chp_unit/r1/data/typical.data.csv"
            in gh.branches[dev_body["branch"]]
        )
        assert "artifacts/acme/acme.device.chp_unit/r1/assets/overview.svg" in gh.branches[dev_body["branch"]]
        assert len(gh.pulls) == 1
        pr1_updated_meta = extract_submission_metadata_from_pr_body(gh.pulls[0]["body"])
        assert pr1_updated_meta is not None
        assert pr1_updated_meta["sha256"] == upd_body["sha256"]
        assert pr1_updated_meta["package_filename"] == "acme.device.chp_unit-r1.device.zip"
        assert pr1_updated_meta["notes"] == "Fixed efficiency value"

        # 4) Merge PR #1 to main -> exact version r1 is now immutable (409 even for owner)
        gh.close_pr(1, merged=True)
        r_immut = client.post(
            "/v1/submissions",
            headers={"Authorization": f"Bearer {token}"},
            data={"kind": "device_model", "revision": "1"},
            files={"file": ("acme.device.chp_unit-r1.device.zip", updated_zip)},
        )
        assert r_immut.status_code == 409, r_immut.text
        assert "already exists" in r_immut.text

        # 5) Submit algorithm plugin ZIP -> 201 PR #2
        plug_resp = client.post(
            "/v1/submissions",
            headers={"Authorization": f"Bearer {token}"},
            data={"kind": "evaluator", "license": "MPL-2.0"},
            files={"file": ("acme.evaluator.carbon-1.0.0.algorithm.zip", plugin_zip.read_bytes())},
        )
        assert plug_resp.status_code == 201, plug_resp.text
        plug_body = plug_resp.json()
        assert plug_body["updated"] is False
        assert plug_body["pr_number"] == 2
        assert plug_body["branch"] == "submit/acme.evaluator.carbon-1.0.0"
        assert not sentinel.exists()

        # Verify materialized tree conforms to schemas
        checkout = tmp_path / "pr_checkout"
        for rel_path, content in gh.branches[plug_body["branch"]].items():
            dest = checkout / rel_path
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(content)
        pub_doc = validate_publishers_registry(
            load_safe_yaml((checkout / "publishers.yaml").read_text(encoding="utf-8"))
        )
        assert pub_doc["publishers"]["acme"]["email"] == "maintainer@acme.example"
        dev_yaml_path = (
            checkout / "artifacts/acme/acme.device.chp_unit/r1/acme.device.chp_unit.device.yaml"
        )
        validate_device_model_mapping(load_safe_yaml(dev_yaml_path.read_text(encoding="utf-8")))
        parsed_manifest, _ = validate_plugin_zip_preflight(
            checkout / "artifacts/acme/acme.evaluator.carbon/1.0.0/acme.evaluator.carbon-1.0.0.algorithm.zip"
        )
        assert parsed_manifest.plugin_id == "acme.evaluator.carbon"

        # 6) Close PR #2 unmerged while old branch lingers -> resubmit creates PR #3 on fallback branch
        gh.close_pr(2, merged=False)
        resub_resp = client.post(
            "/v1/submissions",
            headers={"Authorization": f"Bearer {token}"},
            data={"kind": "evaluator", "license": "MPL-2.0"},
            files={"file": ("acme.evaluator.carbon-1.0.0.algorithm.zip", plugin_zip.read_bytes())},
        )
        assert resub_resp.status_code == 201, resub_resp.text
        resub_body = resub_resp.json()
        assert resub_body["updated"] is False
        assert resub_body["pr_number"] == 3
        assert resub_body["branch"] == "submit/acme.evaluator.carbon-1.0.0-resubmit-2"


def test_maintainer_handoff_follows_live_main_publishers_yaml() -> None:
    initial_pub = (
        'schema: ies.publishers\nschema_version: "1.0.0"\n'
        "publishers:\n"
        "  acme:\n"
        '    email: "old@acme.org"\n'
        '    created_at: "2026-12-01T00:00:00Z"\n'
        "    status: active\n"
    )
    with _LocalSmtpServer() as smtp, _MockGitHubServer(initial_pub) as gh:
        client = TestClient(create_app(_make_settings(smtp.port, gh.base_url)))
        old_token = issue_submission_token(email="old@acme.org", hmac_secret=SECRET)
        new_token = issue_submission_token(email="new@acme.org", hmac_secret=SECRET)

        # Old maintainer opens PR #1
        r1 = client.post(
            "/v1/submissions",
            headers={"Authorization": f"Bearer {old_token}"},
            data={"kind": "device_model", "revision": "1"},
            files={"file": ("acme.device.chp_unit-r1.device.zip", _sample_device_zip())},
        )
        assert r1.status_code == 201

        # Admin updates main publishers.yaml to hand off acme -> new@acme.org
        handed_off = initial_pub.replace("old@acme.org", "new@acme.org")
        gh.advance_main({"publishers.yaml": handed_off.encode("utf-8")})

        # Old maintainer is immediately rejected even with an unexpired token
        r_old_denied = client.post(
            "/v1/submissions",
            headers={"Authorization": f"Bearer {old_token}"},
            data={"kind": "device_model", "revision": "1"},
            files={"file": ("acme.device.chp_unit-r1.device.zip", _sample_device_zip())},
        )
        assert r_old_denied.status_code == 403

        # New maintainer can take over and update the open PR in place
        r_new_ok = client.post(
            "/v1/submissions",
            headers={"Authorization": f"Bearer {new_token}"},
            data={"kind": "device_model", "revision": "1", "notes": "Updated by new maintainer"},
            files={"file": ("acme.device.chp_unit-r1.device.zip", _sample_device_zip())},
        )
        assert r_new_ok.status_code == 200, r_new_ok.text
        assert r_new_ok.json()["updated"] is True
        assert r_new_ok.json()["pr_number"] == 1
        meta = extract_submission_metadata_from_pr_body(gh.pulls[0]["body"])
        assert meta is not None and meta["maintainer_email"] == "new@acme.org"


def test_github_webhook_verification_filtering_and_three_notifications(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    initial_pub = (
        'schema: ies.publishers\nschema_version: "1.0.0"\n'
        "publishers:\n"
        "  acme:\n"
        '    email: "current@acme.org"\n'
        '    created_at: "2026-12-01T00:00:00Z"\n'
        "    status: active\n"
    )
    with _LocalSmtpServer() as smtp, _MockGitHubServer(initial_pub) as gh:
        # 1) Unconfigured webhook secret -> 503
        no_secret_client = TestClient(
            create_app(_make_settings(smtp.port, gh.base_url, github_webhook_secret=""))
        )
        assert no_secret_client.post("/v1/webhooks/github", content=b"{}").status_code == 503

        client = TestClient(create_app(_make_settings(smtp.port, gh.base_url)))

        # Seed open PR #1 (pretend PR body still has old email to verify main publishers.yaml wins)
        owner_token = issue_submission_token(email="current@acme.org", hmac_secret=SECRET)
        sub_resp = client.post(
            "/v1/submissions",
            headers={"Authorization": f"Bearer {owner_token}"},
            data={"kind": "device_model", "revision": "1"},
            files={"file": ("acme.device.chp_unit-r1.device.zip", _sample_device_zip())},
        )
        assert sub_resp.status_code == 201
        pr1 = gh.pulls[0]
        pr1["body"] = pr1["body"].replace("current@acme.org", "previous@acme.org")
        live_sha = pr1["head"]["sha"]

        def post_webhook(event: str, payload: dict[str, Any], *, sig: str | None = None) -> Any:
            raw = json.dumps(payload).encode("utf-8")
            return client.post(
                "/v1/webhooks/github",
                content=raw,
                headers={
                    "Content-Type": "application/json",
                    "X-GitHub-Event": event,
                    "X-Hub-Signature-256": _sign_webhook(raw) if sig is None else sig,
                },
            )

        # 2) Signature & repo validation + ping
        r_bad_sig = post_webhook(
            "ping", {"repository": {"full_name": "ThermalEng/pIES-Market"}}, sig="sha256=bad"
        )
        assert r_bad_sig.status_code == 401
        assert post_webhook("ping", {"repository": {"full_name": "Other/Repo"}}).status_code == 403
        assert post_webhook("ping", {"repository": {"full_name": "ThermalEng/pIES-Market"}}).json() == {
            "ok": True,
            "event": "ping",
        }
        r_other_ev = post_webhook(
            "issues", {"repository": {"full_name": "ThermalEng/pIES-Market"}}
        )
        assert r_other_ev.json()["ignored"] is True

        # 3) workflow_run ignores cancelled, success, stale head_sha, non-PR events, and other workflows
        for wf_override, expected_reason in (
            ({"conclusion": "cancelled"}, "workflow_not_failure"),
            ({"conclusion": "success"}, "workflow_not_failure"),
            ({"head_sha": "old-stale-sha"}, "stale_head_sha"),
            ({"event": "push"}, "workflow_event_ignored"),
            (
                {"name": "Publish Static Market Pages", "path": ".github/workflows/publish.yml"},
                "workflow_name_ignored",
            ),
        ):
            r_ign = post_webhook(
                "workflow_run",
                {
                    "action": "completed",
                    "repository": {"full_name": "ThermalEng/pIES-Market"},
                    "workflow_run": {
                        "id": 9001,
                        "name": "Market PR Check",
                        "path": ".github/workflows/pr-check.yml",
                        "event": "pull_request",
                        "conclusion": "failure",
                        "head_sha": live_sha,
                        "head_branch": pr1["head"]["ref"],
                        "html_url": "https://github.com/ThermalEng/pIES-Market/actions/runs/9001",
                        "pull_requests": [{"number": 1}],
                        **wf_override,
                    },
                },
            )
            assert r_ign.status_code == 200
            assert r_ign.json()["ignored"] == expected_reason
        assert smtp.parsed_messages == []

        # 4) workflow_run failure on live head_sha sends diagnostic email to current@acme.org
        #    Test REAL `python -m pies_market.check_pr --json` multiline JSON error output!
        gh.run_jobs[9002] = [
            {
                "id": 701,
                "name": "Market PR Check",
                "conclusion": "failure",
                "steps": [
                    {"name": "Checkout", "conclusion": "success"},
                    {"name": "Run offline self-test", "conclusion": "failure"},
                ],
            }
        ]
        gh.job_logs[701] = (
            "2026-12-04T01:02:03.123456Z info line\n"
            "2026-12-04T01:02:04.100000Z {\n"
            '2026-12-04T01:02:04.100001Z   "ok": false,\n'
            '2026-12-04T01:02:04.100002Z   "error": "Docker --network=none self-test failed '
            'for acme.device.chp_unit"\n'
            "2026-12-04T01:02:04.100003Z }\n"
        )
        r_fail = post_webhook(
            "workflow_run",
            {
                "action": "completed",
                "repository": {"full_name": "ThermalEng/pIES-Market"},
                "workflow_run": {
                    "id": 9002,
                    "name": "Market PR Check",
                    "path": ".github/workflows/pr-check.yml",
                    "event": "pull_request",
                    "conclusion": "failure",
                    "head_sha": live_sha,
                    "head_branch": pr1["head"]["ref"],
                    "html_url": "https://github.com/ThermalEng/pIES-Market/actions/runs/9002",
                    "pull_requests": [{"number": 1}],
                },
            },
        )
        assert r_fail.status_code == 200, r_fail.text
        assert r_fail.json()["notified"] == "ci_failure"
        assert len(smtp.parsed_messages) == 1
        fail_mail = smtp.parsed_messages[-1]
        assert fail_mail["to"] == "current@acme.org"
        assert "Market PR Check" in fail_mail["body"]
        assert "Run offline self-test" in fail_mail["body"]
        assert "Docker --network=none self-test failed for acme.device.chp_unit" in fail_mail["body"]
        assert "无需升级版本号" in fail_mail["body"]

        # 4b) Forged fork PR containing valid submission JSON in body MUST be ignored by webhooks
        forged_fork_pr = {
            **pr1,
            "number": 88,
            "head": {
                "ref": pr1["head"]["ref"],
                "sha": "fork-sha-999",
                "repo": {"full_name": "attacker/pIES-Market"},
            },
        }
        gh.pulls.append(forged_fork_pr)
        r_fork_closed = post_webhook(
            "pull_request",
            {
                "action": "closed",
                "repository": {"full_name": "ThermalEng/pIES-Market"},
                "pull_request": {**forged_fork_pr, "state": "closed", "merged": False},
            },
        )
        assert r_fork_closed.status_code == 200
        assert r_fork_closed.json()["ignored"] == "not_submission_pr"
        assert len(smtp.parsed_messages) == 1

        # 5) pull_request closed (not merged) sends reviewer notes (filtering bots)
        gh.issue_comments[1] = [
            {
                "user": {"login": "github-actions[bot]", "type": "Bot"},
                "body": "Automated bot noise",
                "created_at": "2026-12-04T02:00:00Z",
            },
            {
                "user": {"login": "maintainer-admin", "type": "User"},
                "body": "Please clarify the rated power unit in README.md.",
                "created_at": "2026-12-04T02:05:00Z",
            },
        ]
        r_closed = post_webhook(
            "pull_request",
            {
                "action": "closed",
                "repository": {"full_name": "ThermalEng/pIES-Market"},
                "pull_request": {**pr1, "state": "closed", "merged": False},
            },
        )
        assert r_closed.status_code == 200, r_closed.text
        assert r_closed.json()["notified"] == "pr_closed"
        closed_mail = smtp.parsed_messages[-1]
        assert closed_mail["to"] == "current@acme.org"
        assert "Please clarify the rated power unit" in closed_mail["body"]
        assert "Automated bot noise" not in closed_mail["body"]

        # 6) pull_request closed + merged sends merged notification with market URL
        r_merged = post_webhook(
            "pull_request",
            {
                "action": "closed",
                "repository": {"full_name": "ThermalEng/pIES-Market"},
                "pull_request": {**pr1, "state": "closed", "merged": True},
            },
        )
        assert r_merged.status_code == 200, r_merged.text
        assert r_merged.json()["notified"] == "pr_merged"
        merged_mail = smtp.parsed_messages[-1]
        assert merged_mail["to"] == "current@acme.org"
        assert "https://thermaleng.github.io/pIES-Market/" in merged_mail["body"]

        # 7) Non-submission admin PR is ignored cleanly
        r_admin = post_webhook(
            "pull_request",
            {
                "action": "closed",
                "repository": {"full_name": "ThermalEng/pIES-Market"},
                "pull_request": {
                    "number": 99,
                    "html_url": "https://github.com/ThermalEng/pIES-Market/pull/99",
                    "state": "closed",
                    "merged": True,
                    "body": "Admin maintenance PR updating README",
                },
            },
        )
        assert r_admin.status_code == 200
        assert r_admin.json()["ignored"] == "not_submission_pr"

        # 8) Closed PR ignores late workflow_run failure
        gh.close_pr(1, merged=False)
        r_late = post_webhook(
            "workflow_run",
            {
                "action": "completed",
                "repository": {"full_name": "ThermalEng/pIES-Market"},
                "workflow_run": {
                    "id": 9003,
                    "name": "Market PR Check",
                    "path": ".github/workflows/pr-check.yml",
                    "event": "pull_request",
                    "conclusion": "failure",
                    "head_sha": live_sha,
                    "head_branch": pr1["head"]["ref"],
                    "html_url": "https://github.com/ThermalEng/pIES-Market/actions/runs/9003",
                    "pull_requests": [{"number": 1}],
                },
            },
        )
        assert r_late.status_code == 200
        assert r_late.json()["ignored"] == "pr_not_open"

        # 8b) Registry lookup failure returns 502 instead of silently falling back to stale PR email
        saved_pub_bytes = gh.branches["main"]["publishers.yaml"]
        gh.advance_main({})
        before_count = len(smtp.parsed_messages)
        r_reg_err = post_webhook(
            "pull_request",
            {
                "action": "closed",
                "repository": {"full_name": "ThermalEng/pIES-Market"},
                "pull_request": {**pr1, "state": "closed", "merged": True},
            },
        )
        assert r_reg_err.status_code == 502
        assert len(smtp.parsed_messages) == before_count

        # 8c) Unregistered publisher (first-time submission PR) still falls back to submission email
        gh.advance_main(
            {"publishers.yaml": b'schema: ies.publishers\nschema_version: "1.0.0"\npublishers: {}\n'}
        )
        r_first_pub = post_webhook(
            "pull_request",
            {
                "action": "closed",
                "repository": {"full_name": "ThermalEng/pIES-Market"},
                "pull_request": {**pr1, "state": "closed", "merged": True},
            },
        )
        assert r_first_pub.status_code == 200
        assert smtp.parsed_messages[-1]["to"] == "previous@acme.org"
        gh.advance_main({"publishers.yaml": saved_pub_bytes})

        # 9) SMTP outage returns 502 so GitHub Deliveries allows Redeliver
        class BrokenSmtp:
            def __init__(self, *args: object, **kwargs: object) -> None:
                del args, kwargs

            def __enter__(self) -> BrokenSmtp:
                return self

            def __exit__(self, *args: object) -> None:
                del args

            def send_message(self, msg: object) -> None:
                del msg
                raise smtplib.SMTPConnectError(421, b"Service unavailable")

        monkeypatch.setattr(smtplib, "SMTP", BrokenSmtp)
        r_smtp_err = post_webhook(
            "pull_request",
            {
                "action": "closed",
                "repository": {"full_name": "ThermalEng/pIES-Market"},
                "pull_request": {**pr1, "state": "closed", "merged": True},
            },
        )
        assert r_smtp_err.status_code == 502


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
            files={"file": ("acme.device.chp_unit-r1.device.zip", _sample_device_zip())},
        )

        assert response.status_code == 502, response.text
        assert response.json() == {
            "detail": "Failed to read publishers.yaml from GitHub: HTTP 404"
        }
        assert gh.write_calls == []
        assert set(gh.branches) == {"main"}
        assert gh.pulls == []


def test_git_failure_and_orphan_branch_conflict_409() -> None:
    initial_pub = (
        'schema: ies.publishers\nschema_version: "1.0.0"\n'
        "publishers:\n"
        "  acme:\n"
        '    email: "dev@acme.org"\n'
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
            files={"file": ("acme.device.chp_unit-r1.device.zip", _sample_device_zip())},
        )
        assert r1.status_code == 502
        assert branch not in gh.branches

        # 2) Existing orphan branch without any open or closed PR -> explicit 409 without overwriting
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
            files={"file": ("acme.device.chp_unit-r2.device.zip", _sample_device_zip())},
        )
        assert r_conflict.status_code == 409, r_conflict.text
        assert gh.branch_heads[branch_r2] == "commit-existing-r2"
        assert all(method != "PATCH" for method, _ in gh.write_calls)


def test_zip_entries_and_zipslip(tmp_path: Path) -> None:
    pub_yaml = (
        'schema: ies.publishers\nschema_version: "1.0.0"\n'
        "publishers:\n"
        "  acme:\n"
        '    email: "owner@acme.org"\n'
        '    created_at: "2026-11-28T00:00:00Z"\n'
        "    status: active\n"
    )
    with _LocalSmtpServer() as smtp, _MockGitHubServer(pub_yaml) as gh:
        client = TestClient(create_app(_make_settings(smtp.port, gh.base_url)))
        owner_token = issue_submission_token(email="owner@acme.org", hmac_secret=SECRET)

        plugin_zip = _build_plugin_zip(
            tmp_path / "ext_ok",
            plugin_id="acme.evaluator.extok",
            readme_extra="\nContact: support@acme.org\n",
        )
        with zipfile.ZipFile(plugin_zip, "a") as zf:
            # 插件限额包含显式目录项。用非媒体文件隔离 assets 数量限制。
            for idx in range(1000 - len(zf.infolist())):
                zf.writestr(f"tables/item_{idx:03d}.txt", b"ok")

        def submit_plugin():
            return client.post(
                "/v1/submissions",
                headers={"Authorization": f"Bearer {owner_token}"},
                data={"kind": "evaluator"},
                files={"file": ("acme.evaluator.extok-1.0.0.algorithm.zip", plugin_zip.read_bytes())},
            )

        r_ok = submit_plugin()
        assert r_ok.status_code == 201, r_ok.text
        with zipfile.ZipFile(plugin_zip, "a") as zf:
            zf.writestr("tables/", b"")
        over = submit_plugin()
        assert over.status_code == 422, over.text
        assert "1001" in over.json()["detail"] and "1000" in over.json()["detail"]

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
                files={"file": ("dev.device.zip", _sample_device_zip())},
            )
            assert resp.status_code == 401

        assert (
            client.post(
                "/v1/submissions",
                data={"kind": "device_model", "revision": "1"},
                files={"file": ("dev.device.zip", _sample_device_zip())},
            ).status_code
            == 401
        )

        # Simple per-email OTP send cooldown
        assert (
            client.post(
                "/v1/otp/request",
                json={"email": "u1@acme.org", "public_email_consent": True},
            ).status_code
            == 200
        )
        limited = client.post(
            "/v1/otp/request",
            json={"email": " U1@acme.org ", "public_email_consent": True},
        )
        assert limited.status_code == 429
        assert "Retry-After" in limited.headers
        assert (
            client.post(
                "/v1/otp/request",
                json={"email": "u2@acme.org", "public_email_consent": True},
            ).status_code
            == 200
        )

        verify_payload = {"email": "u2@acme.org", "otp_code": "000000", "challenge_token": "bad.tok"}
        for _ in range(3):
            assert client.post("/v1/otp/verify", json=verify_payload).status_code == 401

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
        smtp_err = smtp_client.post(
            "/v1/otp/request",
            json={"email": "secret_user@private.org", "public_email_consent": True},
        )
        assert smtp_err.status_code == 502
        assert "secret_user@private.org" not in smtp_err.text
        assert "secret_user@private.org" not in caplog.text


def test_publisher_conflicts_overrides_and_size_bounds(tmp_path: Path) -> None:
    pub_yaml = (
        'schema: ies.publishers\nschema_version: "1.0.0"\n'
        "publishers:\n"
        "  ies:\n"
        '    email: "official@ies.org"\n'
        "    status: active\n"
        "  acme:\n"
        '    email: "owner@acme.org"\n'
        '    created_at: "2026-11-28T00:00:00Z"\n'
        "    status: active\n"
        "  beta:\n"
        '    email: "frozen@beta.org"\n'
        '    created_at: "2026-11-28T00:00:00Z"\n'
        "    status: suspended\n"
    )
    with _LocalSmtpServer() as smtp, _MockGitHubServer(pub_yaml) as gh:
        cfg = _make_settings(smtp.port, gh.base_url, max_upload_bytes=16384)
        client = TestClient(create_app(cfg))

        owner_token = issue_submission_token(email="owner@acme.org", hmac_secret=SECRET)
        intruder_token = issue_submission_token(email="intruder@evil.org", hmac_secret=SECRET)
        suspended_token = issue_submission_token(email="frozen@beta.org", hmac_secret=SECRET)
        ies_email_token = issue_submission_token(email="official@ies.org", hmac_secret=SECRET)
        ns = _generate_public_namespace()

        # 1) Wrong publisher email -> 403
        assert (
            client.post(
                "/v1/submissions",
                headers={"Authorization": f"Bearer {intruder_token}"},
                data={"kind": "device_model", "revision": "1"},
                files={"file": ("acme.device.chp.device.zip", _sample_device_zip())},
            ).status_code
            == 403
        )

        # 2) Suspended publisher submitting new version -> 403;
        #    overwriting an already-published version on main -> 409 (immutability precedes suspended)
        beta_zip = _sample_device_zip("beta.device.chp")
        assert (
            client.post(
                "/v1/submissions",
                headers={"Authorization": f"Bearer {suspended_token}"},
                data={"kind": "device_model", "revision": "1"},
                files={"file": ("beta.device.chp.device.zip", beta_zip)},
            ).status_code
            == 403
        )
        gh.advance_main(
            {
                **gh.branches["main"],
                "artifacts/beta/beta.device.chp/r1/meta.yaml": b"delisted: true\n",
            }
        )
        assert (
            client.post(
                "/v1/submissions",
                headers={"Authorization": f"Bearer {suspended_token}"},
                data={"kind": "device_model", "revision": "1"},
                files={"file": ("beta.device.chp.device.zip", beta_zip)},
            ).status_code
            == 409
        )

        # 2b) Forged fork PR with valid submission metadata cannot hijack unregistered publisher 'gamma'
        gh.pulls.append(
            {
                "number": 999,
                "html_url": "https://github.com/ThermalEng/pIES-Market/pull/999",
                "state": "open",
                "merged": False,
                "merged_at": None,
                "head": {
                    "ref": "submit/gamma.device.chp-r1",
                    "sha": "fork-sha",
                    "repo": {"full_name": "evil/pIES-Market"},
                },
                "head_label": "evil:submit/gamma.device.chp-r1",
                "base": {"ref": "main", "repo": {"full_name": "ThermalEng/pIES-Market"}},
                "title": "Spoofed fork PR",
                "body": (
                    "```json\n"
                    + json.dumps(
                        {
                            "schema": "ies.market-submission",
                            "schema_version": "1.0.0",
                            "artifact_id": "gamma.device.chp",
                            "kind": "device_model",
                            "revision": 1,
                            "publisher": "gamma",
                            "maintainer_email": "evil@attacker.org",
                            "package_filename": "gamma.device.chp-r1.device.zip",
                            "sha256": "0" * 64,
                        }
                    )
                    + "\n```\n"
                ),
            }
        )
        gamma_token = issue_submission_token(email="real@gamma.org", hmac_secret=SECRET)
        r_gamma = client.post(
            "/v1/submissions",
            headers={"Authorization": f"Bearer {gamma_token}"},
            data={"kind": "device_model", "revision": "1"},
            files={
                "file": (
                    "gamma.device.chp-r1.device.zip",
                    _sample_device_zip("gamma.device.chp"),
                )
            },
        )
        assert r_gamma.status_code == 201, r_gamma.text
        assert r_gamma.json()["updated"] is False
        gh.write_calls.clear()

        # 3) Reserved ies.* (even if ies has email in publishers.yaml!), admin.*, user.<ns>.* -> 403
        for tok, forbidden_id in (
            (ies_email_token, "ies.device.chp"),
            (intruder_token, "admin.device.chp"),
            (intruder_token, f"user.{ns}.device.chp"),
        ):
            forb_zip = _sample_device_zip(forbidden_id)
            r_forb = client.post(
                "/v1/submissions",
                headers={"Authorization": f"Bearer {tok}"},
                data={"kind": "device_model", "revision": "1"},
                files={"file": (f"{forbidden_id}.device.zip", forb_zip)},
            )
            assert r_forb.status_code == 403

        # 4) Malformed YAML, missing device.id, or non-UTF-8 CSV in .device.zip -> sanitized 422 (never 500)
        assert (
            client.post(
                "/v1/submissions",
                headers={"Authorization": f"Bearer {intruder_token}"},
                data={"kind": "device_model", "revision": "1"},
                files={
                    "file": (
                        "bad.device.zip",
                        _sample_device_zip("acme.device.bad", yaml_bytes=b"schema: [unclosed"),
                    )
                },
            ).status_code
            == 422
        )
        assert (
            client.post(
                "/v1/submissions",
                headers={"Authorization": f"Bearer {owner_token}"},
                data={"kind": "device_model", "revision": "1"},
                files={
                    "file": (
                        "noid.device.zip",
                        _sample_device_zip(
                            "acme.device.noid",
                            yaml_bytes=b"schema: ies.device-model\ndevice:\n  names:\n    en-US: No ID\n",
                        ),
                    )
                },
            ).status_code
            == 422
        )
        assert (
            client.post(
                "/v1/submissions",
                headers={"Authorization": f"Bearer {owner_token}"},
                data={"kind": "device_model", "revision": "1"},
                files={
                    "file": (
                        "badcsv.device.zip",
                        _sample_device_zip(
                            "acme.device.legcsv",
                            extra_files={
                                "data/invalid_utf8.data.csv": b"\xff\xfeinvalid-utf8-csv\n",
                            },
                        ),
                    )
                },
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
            '{"pies": ">=1.3.0,<3.0.0", "sdk": ">=1.2.0"}',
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
                files={"file": ("big.device.zip", b"x" * 20000)},
            ).status_code
            == 413
        )
        assert gh.write_calls == []


def test_webhook_diagnostics_degrades_gracefully_within_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When diagnostics budget is exhausted (e.g. tight webhook budget), SMTP still receives its
    reserved budget and sends the CI failure notice with run URL without timing out."""
    initial_pub = (
        'schema: ies.publishers\nschema_version: "1.0.0"\n'
        'publishers:\n  acme:\n    email: "owner@acme.org"\n    status: active\n'
    )
    with _LocalSmtpServer() as smtp, _MockGitHubServer(initial_pub) as gh:
        cfg = GatewaySettings(
            market_hmac_secret=SECRET,
            market_repo="ThermalEng/pIES-Market",
            market_base_branch="main",
            github_token="ghp_test_token",
            github_api_base=gh.base_url,
            github_webhook_secret=WEBHOOK_SECRET,
            smtp_host="127.0.0.1",
            smtp_port=smtp.port,
            smtp_use_tls=False,
            smtp_from="noreply@pies.local",
            webhook_budget_seconds=3.5,
        )
        client = TestClient(create_app(cfg))
        owner_token = issue_submission_token(email="owner@acme.org", hmac_secret=SECRET)
        sub_resp = client.post(
            "/v1/submissions",
            headers={"Authorization": f"Bearer {owner_token}"},
            data={"kind": "device_model", "revision": "1"},
            files={"file": ("acme.device.chp_unit-r1.device.zip", _sample_device_zip())},
        )
        assert sub_resp.status_code == 201
        pr1 = gh.pulls[0]
        live_sha = pr1["head"]["sha"]

        from pies_market_gateway.github_client import GitHubSubmissionClient

        def _should_not_fetch_diag(*args: object, **kwargs: object) -> object:
            raise AssertionError("Diagnostics should be skipped when only SMTP reserve remains")

        monkeypatch.setattr(
            GitHubSubmissionClient, "fetch_workflow_failure_diagnostics", _should_not_fetch_diag
        )

        payload = {
            "action": "completed",
            "repository": {"full_name": "ThermalEng/pIES-Market"},
            "workflow_run": {
                "id": 9100,
                "name": "Market PR Check",
                "path": ".github/workflows/pr-check.yml",
                "event": "pull_request",
                "conclusion": "failure",
                "head_sha": live_sha,
                "head_branch": pr1["head"]["ref"],
                "html_url": "https://github.com/ThermalEng/pIES-Market/actions/runs/9100",
                "pull_requests": [{"number": 1}],
            },
        }
        raw = json.dumps(payload).encode("utf-8")
        resp = client.post(
            "/v1/webhooks/github",
            content=raw,
            headers={
                "Content-Type": "application/json",
                "X-GitHub-Event": "workflow_run",
                "X-Hub-Signature-256": _sign_webhook(raw),
            },
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["notified"] == "ci_failure"
        assert len(smtp.parsed_messages) == 1
        assert (
            "https://github.com/ThermalEng/pIES-Market/actions/runs/9100"
            in smtp.parsed_messages[0]["body"]
        )

        # Also verify mailer enforces an absolute monotonic deadline before opening SMTP socket
        from pies_market_gateway.mailer import MailerDeliveryError, send_pr_merged_email

        with pytest.raises(MailerDeliveryError, match="deadline exceeded"):
            send_pr_merged_email(
                settings=cfg,
                to_email="owner@acme.org",
                artifact_id="acme.device.chp_unit",
                ver_label="r1",
                pr_number=1,
                pr_url="https://github.com/ThermalEng/pIES-Market/pull/1",
                market_public_url=cfg.market_public_url,
                deadline=time.monotonic() - 1.0,
            )

        # Verify update_submission_pr updates PR body BEFORE advancing branch ref
        gh.write_calls.clear()
        upd_resp = client.post(
            "/v1/submissions",
            headers={"Authorization": f"Bearer {owner_token}"},
            data={"kind": "device_model", "revision": "1", "notes": "Updated notes"},
            files={"file": ("acme.device.chp_unit-r1.device.zip", _sample_device_zip())},
        )
        assert upd_resp.status_code == 200
        patch_paths = [path for method, path in gh.write_calls if method == "PATCH"]
        pr_patch_idx = next(i for i, p in enumerate(patch_paths) if p.endswith("/pulls/1"))
        ref_patch_idx = next(i for i, p in enumerate(patch_paths) if "/git/refs/heads/" in p)
        assert pr_patch_idx < ref_patch_idx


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


def test_gateway_preflight_csv_utf8_and_symlink_guards(tmp_path: Path) -> None:
    """Gateway accepts any valid UTF-8 bundled CSV (no domain header check) and blocks symlinks."""
    import io

    from pies_market_gateway.contracts import validate_device_zip_preflight

    def _build_device_zip_with_csv(csv_bytes: bytes, name: str) -> Path:
        zip_path = tmp_path / name
        with zipfile.ZipFile(zip_path, "w") as zf:
            with zipfile.ZipFile(io.BytesIO(_sample_device_zip()), "r") as base:
                for info in base.infolist():
                    zf.writestr(info, base.read(info.filename))
            zf.writestr("data/sample.csv", csv_bytes)
        return zip_path

    # Arbitrary valid UTF-8 CSVs (no # schema:, unknown future schema, or UTF-8 BOM) pass through
    for name, payload in (
        ("no_header.device.zip", b"step,value\n0,1.0\n"),
        ("future_schema.device.zip", b"# schema: ies.future-series\n# schema_version: 2.0.0\nx,y\n1,2\n"),
        ("bom_utf8.device.zip", b"\xef\xbb\xbf# schema: ies.device-data\nstep,p\n0,1.0\n"),
    ):
        pkg = validate_device_zip_preflight(_build_device_zip_with_csv(payload, name))
        assert pkg.bundled_data["data/sample.csv"] == payload

    # Non-UTF-8 bundled CSV is rejected
    bad_utf8_zip = _build_device_zip_with_csv(b"\xff\xfe\x00\x01", "bad_utf8.device.zip")
    with pytest.raises(GatewayValidationError, match="valid UTF-8"):
        validate_device_zip_preflight(bad_utf8_zip)

    # Symlinks are rejected in both plugin ZIPs and device ZIPs
    plugin_symlink_zip = _build_plugin_zip(tmp_path / "plug_sym")
    with zipfile.ZipFile(plugin_symlink_zip, "a") as zf:
        sym_info = zipfile.ZipInfo("link.py")
        sym_info.create_system = 3
        sym_info.external_attr = (stat.S_IFLNK | 0o777) << 16
        zf.writestr(sym_info, b"/etc/passwd")
    with pytest.raises(GatewayValidationError, match="Symlink forbidden"):
        validate_plugin_zip_preflight(plugin_symlink_zip)

    device_symlink_zip = tmp_path / "dev_sym.device.zip"
    with zipfile.ZipFile(device_symlink_zip, "w") as zf:
        with zipfile.ZipFile(io.BytesIO(_sample_device_zip()), "r") as base:
            for info in base.infolist():
                zf.writestr(info, base.read(info.filename))
        sym_info = zipfile.ZipInfo("data/link.csv")
        sym_info.create_system = 3
        sym_info.external_attr = (stat.S_IFLNK | 0o777) << 16
        zf.writestr(sym_info, b"/etc/passwd")
    with pytest.raises(GatewayValidationError, match="Symlink forbidden"):
        validate_device_zip_preflight(device_symlink_zip)


@pytest.mark.parametrize(
    ("slug", "expected_version"),
    [
        ("sample_load", "2.0.0"),
        ("tou_tariff", "3.0.0"),
        ("monthly_tou", "2.0.0"),
        ("naive", "2.0.0"),
        ("seasonal_joint", "2.0.0"),
        ("resample", "2.0.0"),
    ],
)
def test_data_generator_preflight(tmp_path, slug, expected_version):
    import shutil

    from pies_market_gateway.contracts import validate_plugin_zip_preflight

    pid = f"ies.data_generator.{slug}"
    root = Path(__file__).resolve().parents[2]
    plugin = root / "market/artifacts/ies" / pid / expected_version / "plugin"
    archive = shutil.make_archive(str(tmp_path / pid), "zip", plugin)
    manifest, _ = validate_plugin_zip_preflight(Path(archive))
    assert (manifest.kind, manifest.plugin_id, manifest.version) == (
        "data_generator",
        pid,
        expected_version,
    )
    assert manifest.consumes == ("ies.data-generator-input@1.0.0",)
    assert manifest.produces == ("ies.device-data@1.0.0",)


@pytest.mark.parametrize("forbidden_name", ["Dockerfile", "sub/dockerfile", ".dockerignore"])
def test_gateway_preflight_rejects_forbidden_docker_files(
    tmp_path: Path, forbidden_name: str
) -> None:
    """Gateway archive preflight rejects Dockerfile / .dockerignore in both plugin and device ZIPs."""
    import io

    from pies_market_gateway.contracts import validate_device_zip_preflight

    plugin_zip = _build_plugin_zip(tmp_path / "plug")
    with zipfile.ZipFile(plugin_zip, "a") as zf:
        zf.writestr(forbidden_name, b"FROM scratch\n")
    with pytest.raises(GatewayValidationError, match="Forbidden file"):
        validate_plugin_zip_preflight(plugin_zip)

    device_zip = tmp_path / "dev_forbidden.device.zip"
    with zipfile.ZipFile(device_zip, "w") as zf:
        with zipfile.ZipFile(io.BytesIO(_sample_device_zip()), "r") as base:
            for info in base.infolist():
                zf.writestr(info, base.read(info.filename))
        zf.writestr(forbidden_name, b"FROM scratch\n")
    with pytest.raises(GatewayValidationError, match="Forbidden file"):
        validate_device_zip_preflight(device_zip)
