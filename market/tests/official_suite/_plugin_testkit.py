"""Zero-SDK testkit for `market/tests/official_suite/`."""

from __future__ import annotations

import importlib
import json
import os
import subprocess
import sys
from collections.abc import Callable, Iterator, Mapping
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import yaml
from jsonschema import Draft202012Validator

from pies_market._contracts import (
    CURRENT_PIES_VERSION,
    MarketError,
    check_relative_path,
    check_version_constraint,
    load_contract_schema,
    load_safe_yaml,
    read_json_file,
    validate_stage_outputs,
    write_json_file,
)
from pies_market._contracts import (
    load_plugin_manifest as _contracts_load_plugin_manifest,
)

StageIOError = MarketError


def load_plugin_manifest(
    path: Path,
    *,
    check_compat: bool = True,
    pies_version: str = CURRENT_PIES_VERSION,
) -> _AttrDict:
    manifest = _contracts_load_plugin_manifest(path, check_compat=False)
    if check_compat:
        check_compatibility(manifest, pies_version=pies_version)
    return _wrap_attr(manifest)


def write_normalized_stage_input(work_in: Path, **kwargs: Any) -> dict[str, Any]:
    from iesplan.computation.stage_inputs import build_normalized_stage_input
    from iesplan.core.content import read_content

    req, files = build_normalized_stage_input(**kwargs)
    work_in.mkdir(parents=True, exist_ok=True)
    for rel, content in files.items():
        dest = work_in / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(content if isinstance(content, bytes) else read_content(content))
    write_json_file(work_in / "request.json", req)
    return req


def safe_work_in_subpath(work_in: Path, raw: object, field_name: str = "path") -> Path:
    if raw in ("", "."):
        raise MarketError(f"{field_name} must not be empty or '.': {raw!r}")
    return work_in / check_relative_path(raw, field_name)


def dump_safe_yaml(payload: Any) -> str:
    return yaml.safe_dump(payload, allow_unicode=True, sort_keys=False)


def check_compatibility(manifest: Mapping[str, Any], *, pies_version: str = CURRENT_PIES_VERSION) -> None:
    compat = manifest.get("compatibility") or {}
    constraint = compat.get("pies") or compat.get("pies_version")
    if isinstance(constraint, str) and constraint.strip():
        check_version_constraint(pies_version, constraint, target_name="pies_version")


def resolve_entrypoint(entrypoint: str | list[str] | tuple[str, ...], plugin_dir: Path) -> Callable[[Any], None]:
    if isinstance(entrypoint, (list, tuple)):
        if len(entrypoint) >= 2 and entrypoint[1].endswith(".py"):
            mod_name = Path(entrypoint[1]).stem
            func_name = "main"
        else:
            raise ValueError(f"Unsupported list entrypoint: {entrypoint!r}")
    else:
        mod_name, _, func_name = str(entrypoint).partition(":")
        func_name = func_name or "main"

    plugin_str = str(plugin_dir.resolve())
    if plugin_str not in sys.path:
        sys.path.insert(0, plugin_str)
    mod = importlib.import_module(mod_name)
    if not hasattr(mod, func_name) and hasattr(mod, "main"):
        func_name = "main"
    fn = getattr(mod, func_name)

    def _wrapper(ctx: Any) -> None:
        old_in = os.environ.get("PIES_WORK_IN")
        old_out = os.environ.get("PIES_WORK_OUT")
        os.environ["PIES_WORK_IN"] = str(ctx.work_in)
        os.environ["PIES_WORK_OUT"] = str(ctx.work_out)
        try:
            if func_name == "main":
                fn()
            else:
                fn(ctx)
        finally:
            if old_in is None:
                os.environ.pop("PIES_WORK_IN", None)
            else:
                os.environ["PIES_WORK_IN"] = old_in
            if old_out is None:
                os.environ.pop("PIES_WORK_OUT", None)
            else:
                os.environ["PIES_WORK_OUT"] = old_out

    return _wrapper


def run_plugin(
    *,
    manifest_path: Path,
    work_in: Path,
    work_out: Path,
    pies_version: str = CURRENT_PIES_VERSION,
) -> None:
    manifest = load_plugin_manifest(manifest_path, check_compat=True, pies_version=pies_version)
    runtime = manifest.get("runtime") or {}
    raw_ep = runtime.get("entrypoint")
    if isinstance(raw_ep, str):
        cmd = [sys.executable, f"{raw_ep.split(':', 1)[0]}.py"]
    elif isinstance(raw_ep, (list, tuple)) and raw_ep:
        cmd = [str(part) for part in raw_ep]
        if cmd[0] in ("python", "python3"):
            cmd[0] = sys.executable
    else:
        raise StageIOError(f"Invalid runtime.entrypoint in {manifest_path}: {raw_ep!r}")

    work_out.mkdir(parents=True, exist_ok=True)
    proc = subprocess.run(
        cmd,
        cwd=manifest_path.parent,
        env={
            **os.environ,
            "PIES_WORK_IN": str(work_in),
            "PIES_WORK_OUT": str(work_out),
        },
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        detail = proc.stderr or proc.stdout
        raise StageIOError(f"Plugin {manifest.get('plugin_id')} failed ({proc.returncode}): {detail}")


def validate_solver_bundle_dir(bundle_dir: Path) -> None:
    bundle_yaml = bundle_dir / "bundle.yaml"
    if not bundle_yaml.is_file():
        raise StageIOError(f"Missing bundle.yaml in {bundle_dir}")
    doc = load_safe_yaml(bundle_yaml.read_text(encoding="utf-8"))
    validator = Draft202012Validator(load_contract_schema("solver-bundle-1.0.0.schema.json"))
    errs = sorted(validator.iter_errors(doc), key=lambda e: list(e.absolute_path))
    if errs:
        raise StageIOError(f"Invalid bundle.yaml: {errs[0].message}")
    vmap = bundle_dir / "variable_map.jsonl"
    if vmap.is_file():
        header = read_variable_map_header(vmap)
        v_val = Draft202012Validator(load_contract_schema("variable-map-header-1.0.0.schema.json"))
        v_errs = sorted(v_val.iter_errors(header), key=lambda e: list(e.absolute_path))
        if v_errs:
            raise StageIOError(f"Invalid variable_map.jsonl header: {v_errs[0].message}")


class _AttrDict:
    def __init__(self, raw: dict[str, Any]) -> None:
        self._raw = raw

    def __getattr__(self, name: str) -> Any:
        try:
            return _wrap_attr(self._raw[name])
        except KeyError as exc:
            raise AttributeError(name) from exc

    def __getitem__(self, key: str) -> Any:
        return _wrap_attr(self._raw[key])

    def __contains__(self, key: object) -> bool:
        return key in self._raw

    def __iter__(self) -> Iterator[str]:
        return iter(self._raw)

    def __len__(self) -> int:
        return len(self._raw)

    def __eq__(self, other: object) -> bool:
        if isinstance(other, _AttrDict):
            return self._raw == other._raw
        if isinstance(other, Mapping):
            return self._raw == dict(other)
        return NotImplemented

    def __repr__(self) -> str:
        return repr(self._raw)

    def get(self, key: str, default: Any = None) -> Any:
        return _wrap_attr(self._raw[key]) if key in self._raw else default

    def keys(self) -> Any:
        return self._raw.keys()

    def items(self) -> Any:
        return [(k, _wrap_attr(v)) for k, v in self._raw.items()]

    def to_dict(self) -> dict[str, Any]:
        return dict(self._raw)


def _wrap_attr(val: Any) -> Any:
    if isinstance(val, _AttrDict):
        return val
    if isinstance(val, dict):
        return _AttrDict(val)
    if isinstance(val, list):
        return [_wrap_attr(v) for v in val]
    return val


def read_variable_map_header(path: Path) -> _AttrDict:
    with path.open("r", encoding="utf-8") as fh:
        first = fh.readline()
    if not first.strip():
        raise StageIOError(f"Empty variable_map.jsonl: {path}")
    return _wrap_attr(dict(json.loads(first)))


def iter_variable_map_records(path: Path) -> Iterator[_AttrDict]:
    with path.open("r", encoding="utf-8") as fh:
        next(fh, None)  # skip header
        for line in fh:
            if line.strip():
                yield _wrap_attr(dict(json.loads(line)))


def read_prediction_output(path: Path) -> _AttrDict:
    p = path / "prediction.json" if path.is_dir() else path
    return _wrap_attr(dict(read_json_file(p)))


def read_primal_solution(path: Path) -> _AttrDict:
    p = path / "primal_solution.json" if path.is_dir() else path
    return _wrap_attr(dict(read_json_file(p)))


def read_engineering_solution(path: Path) -> _AttrDict:
    p = path / "solution.json" if path.is_dir() else path
    return _wrap_attr(dict(read_json_file(p)))


def write_engineering_solution(path: Path, payload: Mapping[str, Any]) -> Path:
    return write_json_file(path, dict(payload))


def read_financial_evaluation(path: Path) -> _AttrDict:
    p = path / "financial_evaluation.json" if path.is_dir() else path
    return _wrap_attr(dict(read_json_file(p)))


StageContext = SimpleNamespace

__all__ = [
    "StageContext",
    "StageIOError",
    "check_compatibility",
    "check_relative_path",
    "dump_safe_yaml",
    "iter_variable_map_records",
    "load_plugin_manifest",
    "load_safe_yaml",
    "read_engineering_solution",
    "read_financial_evaluation",
    "read_json_file",
    "read_prediction_output",
    "read_primal_solution",
    "read_variable_map_header",
    "resolve_entrypoint",
    "run_plugin",
    "validate_solver_bundle_dir",
    "validate_stage_outputs",
    "write_engineering_solution",
    "write_json_file",
]
