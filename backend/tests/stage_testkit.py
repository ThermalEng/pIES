"""Test-only JobRunnerClient MockTransport + ContainerStageRunner harness.

Used by backend `--no-deps` unit/integration tests that do not have a Docker
daemon or mounted `/var/run/docker.sock`. Production code in `iesplan/` runs
exclusively through `ContainerStageRunner` -> `JobRunnerClient` and has zero
built-in stage privileges or embedded solver implementations.

In unit tests, `MockJobRunnerBackend` unpacks the official stage plugins from
`/app/official-suite/*.algorithm.zip` (or assembles them from `market/artifacts/ies/`
when running against a source checkout) and executes their actual plugin entrypoints.
"""

from __future__ import annotations

import atexit
import csv
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import types
import zipfile
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from types import SimpleNamespace
from typing import Any

import httpx

from iesplan import ecosystem as ecosystem_domain
from iesplan import identity as identity_domain
from iesplan.application.worker import ComputeExecutionPlane
from iesplan.computation import (
    PRIMAL_SOLUTION_OUTPUT_PATH,
    CalculationConfig,
    GeneratorDescriptor,
    PredictorDescriptor,
    StagePluginSpec,
    build_algorithm_registry,
    build_evaluator_registry,
    build_predictor_registry,
    build_registry,
    build_solver_registry,
    thaw_json_value,
)
from iesplan.computation.bundle import manifest_to_yaml_bytes
from iesplan.computation.runtime.job_runner_client import JobRunnerClient
from iesplan.computation.runtime.stage_runner import (
    ContainerStagePolicy,
    ContainerStageRunner,
    StageContainerDescriptor,
)
from iesplan.core.content import Content
from iesplan.core.yamlmini import dump as yaml_dump
from iesplan.core.yamlmini import load as yaml_load
from iesplan.storage import put_object

OFFICIAL_NAIVE_PREDICTOR_REF = "ies.predictor.naive@1.0.0"
OFFICIAL_GENERATOR_REF = "ies.generator.highs_milp@1.0.0"
OFFICIAL_SOLVER_REF = "ies.solver.highs@1.7.2"
OFFICIAL_EVALUATOR_FINANCE_REF = "ies.evaluator.finance@1.0.0"

_OFFICIAL_SUITE_CACHE: dict[str, Path] | None = None
_OFFICIAL_SUITE_TMPDIR: Path | None = None
_OFFICIAL_LOCK = threading.Lock()


def _utc_now() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def _cleanup_official_cache() -> None:
    global _OFFICIAL_SUITE_TMPDIR
    if _OFFICIAL_SUITE_TMPDIR is not None and _OFFICIAL_SUITE_TMPDIR.exists():
        shutil.rmtree(_OFFICIAL_SUITE_TMPDIR, ignore_errors=True)
        _OFFICIAL_SUITE_TMPDIR = None


atexit.register(_cleanup_official_cache)


def _find_repo_root() -> Path | None:
    env_root = os.environ.get("PIES_REPO_ROOT")
    candidates = [Path(env_root)] if env_root else []
    candidates.extend([Path(__file__).resolve().parents[2], Path("/repo")])
    for root in candidates:
        if (root / "market" / "artifacts" / "ies").is_dir():
            return root
    return None


def _ensure_pies_sdk_for_tests() -> None:
    """Ensure `pies_sdk` is importable by unpacked official plugins in backend-only test containers."""
    if "pies_sdk" in sys.modules:
        return
    repo_root = _find_repo_root()
    if repo_root is not None and (repo_root / "sdk" / "pies_sdk").is_dir():
        sdk_str = str(repo_root / "sdk")
        if sdk_str not in sys.path:
            sys.path.insert(0, sdk_str)
        try:
            import pies_sdk  # noqa: F401

            return
        except Exception:
            pass

    mod = types.ModuleType("pies_sdk")

    class StageIOError(Exception):
        pass

    def check_relative_path(path: str, label: str = "path") -> str:
        if not isinstance(path, str) or not path or "\\" in path:
            raise StageIOError(f"Invalid {label}: {path!r}")
        p = PurePosixPath(path)
        if p.is_absolute() or any(part in ("", ".", "..") for part in p.parts):
            raise StageIOError(f"Invalid relative {label}: {path!r}")
        return p.as_posix()

    def load_safe_yaml(text: str) -> Any:
        return yaml_load(text)

    def dump_safe_yaml(data: Any) -> str:
        return yaml_dump(data)

    def read_json_file(path: Path) -> Any:
        return json.loads(Path(path).read_text(encoding="utf-8"))

    def write_json_file(path: Path, data: Any) -> None:
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(
            json.dumps(data, ensure_ascii=False, sort_keys=True, allow_nan=False) + "\n",
            encoding="utf-8",
        )

    @dataclass(frozen=True)
    class PredictionOutputPayload:
        predictions: tuple[Mapping[str, Any], ...]
        artifacts: tuple[str, ...] = ()

        def to_dict(self) -> dict[str, Any]:
            return {
                "schema": "ies.prediction-output",
                "schema_version": "1.0.0",
                "predictions": [dict(p) for p in self.predictions],
                "artifacts": list(self.artifacts),
            }

    @dataclass(frozen=True)
    class PrimalSolutionHeader:
        math_status: str
        termination_reason: str
        has_feasible_solution: bool
        column_count: int
        objective_value: float | None
        best_bound: float | None
        relative_gap: float | None
        receipt: Mapping[str, Any]
        schema: str = "ies.primal-solution"
        schema_version: str = "1.0.0"
        extensions: Mapping[str, Any] = field(default_factory=dict)

        def to_metadata_dict(self) -> dict[str, Any]:
            out: dict[str, Any] = {
                "schema": self.schema,
                "schema_version": self.schema_version,
                "math_status": self.math_status,
                "termination_reason": self.termination_reason,
                "has_feasible_solution": self.has_feasible_solution,
                "column_count": self.column_count,
                "objective_value": self.objective_value,
                "best_bound": self.best_bound,
                "relative_gap": self.relative_gap,
                "receipt": dict(self.receipt),
            }
            if self.extensions:
                out["extensions"] = dict(self.extensions)
            return out

    class _EngineeringSolutionView:
        def __init__(self, raw: dict[str, Any]) -> None:
            self._raw = raw
            self.solver_summary = SimpleNamespace(**dict(raw.get("solver_summary") or {}))

        def to_dict(self) -> dict[str, Any]:
            return dict(self._raw)

    def read_predictor_request(work_in: Path) -> dict[str, Any]:
        req = read_json_file(Path(work_in) / "request.json")
        if not isinstance(req, dict):
            raise StageIOError("predictor /work/in/request.json must be a JSON object")
        return req

    def read_solver_bundle(work_in: Path) -> tuple[dict[str, Any], Path]:
        bundle_dir = Path(work_in) / "bundle"
        manifest_path = bundle_dir / "bundle.yaml"
        if not manifest_path.is_file():
            raise StageIOError(f"Solver Bundle missing bundle.yaml: {manifest_path}")
        manifest = load_safe_yaml(manifest_path.read_text(encoding="utf-8"))
        if not isinstance(manifest, dict):
            raise StageIOError("bundle.yaml must be a YAML mapping")
        return manifest, bundle_dir

    def write_primal_solution_streaming(
        out_path: Path, header: PrimalSolutionHeader, values: Any
    ) -> Path:
        dest = Path(out_path)
        payload = header.to_metadata_dict()
        payload["values"] = [float(v) for v in values]
        write_json_file(dest, payload)
        return dest

    def read_engineering_solution(path: Path) -> _EngineeringSolutionView:
        target = Path(path)
        if target.is_dir():
            target = target / "solution.json"
        raw = read_json_file(target)
        if not isinstance(raw, dict):
            raise StageIOError("engineering solution must be a JSON object")
        return _EngineeringSolutionView(raw)

    class StageContext:
        def __init__(
            self,
            work_in: Path,
            work_out: Path,
            manifest: Any = None,
            parameters: Mapping[str, Any] | None = None,
        ) -> None:
            self.work_in = Path(work_in)
            self.work_out = Path(work_out)
            self.manifest = manifest
            self.parameters = dict(parameters or {})

        def write_json(self, rel_path: str, data: Any) -> Path:
            dest = self.work_out / check_relative_path(rel_path)
            write_json_file(dest, data)
            return dest

        def write_bytes(self, rel_path: str, data: bytes) -> Path:
            dest = self.work_out / check_relative_path(rel_path)
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(data)
            return dest

        def write_prediction(self, payload: Any) -> Path:
            data = payload.to_dict() if hasattr(payload, "to_dict") else dict(payload)
            return self.write_json("prediction.json", data)

        def write_prediction_output(self, payload: Any) -> Path:
            return self.write_prediction(payload)

        def write_financial_evaluation(self, payload: Mapping[str, Any]) -> Path:
            return self.write_json("financial_evaluation.json", dict(payload))

        def write_evaluation_report(self, payload: Any) -> Path:
            data = payload.to_dict() if hasattr(payload, "to_dict") else dict(payload)
            return self.write_json("evaluation_report.json", data)

        def read_engineering_solution(self) -> Any:
            return read_engineering_solution(self.work_in / "solution.json")

    mod.StageIOError = StageIOError  # type: ignore[attr-defined]
    mod.check_relative_path = check_relative_path  # type: ignore[attr-defined]
    mod.load_safe_yaml = load_safe_yaml  # type: ignore[attr-defined]
    mod.dump_safe_yaml = dump_safe_yaml  # type: ignore[attr-defined]
    mod.read_json_file = read_json_file  # type: ignore[attr-defined]
    mod.write_json_file = write_json_file  # type: ignore[attr-defined]
    mod.PredictionOutputPayload = PredictionOutputPayload  # type: ignore[attr-defined]
    mod.PrimalSolutionHeader = PrimalSolutionHeader  # type: ignore[attr-defined]
    mod.read_predictor_request = read_predictor_request  # type: ignore[attr-defined]
    mod.read_solver_bundle = read_solver_bundle  # type: ignore[attr-defined]
    mod.write_primal_solution_streaming = write_primal_solution_streaming  # type: ignore[attr-defined]
    mod.read_engineering_solution = read_engineering_solution  # type: ignore[attr-defined]
    mod.StageContext = StageContext  # type: ignore[attr-defined]
    sys.modules["pies_sdk"] = mod


def get_unpacked_official_plugins() -> dict[str, Path]:
    """Return `{ref: unpacked_plugin_dir}` for the 4 official stage plugins."""
    global _OFFICIAL_SUITE_CACHE, _OFFICIAL_SUITE_TMPDIR
    with _OFFICIAL_LOCK:
        if _OFFICIAL_SUITE_CACHE is not None:
            return dict(_OFFICIAL_SUITE_CACHE)

        tmp_root = Path(tempfile.mkdtemp(prefix="ies-test-official-suite-"))
        _OFFICIAL_SUITE_TMPDIR = tmp_root
        unpacked: dict[str, Path] = {}

        # When PIES_REPO_ROOT is explicitly mounted, assemble directly from live market sources
        # so edits in the working tree are always tested without stale baked zips.
        repo_root = _find_repo_root()
        if os.environ.get("PIES_REPO_ROOT") and repo_root is not None:
            sdk_str = str(repo_root / "sdk")
            mkt_str = str(repo_root / "market")
            for p in (sdk_str, mkt_str):
                if p not in sys.path:
                    sys.path.insert(0, p)
            from pies_market.official_suite import assemble_official_plugin

            ies_root = repo_root / "market" / "artifacts" / "ies"
            art_map = {
                OFFICIAL_NAIVE_PREDICTOR_REF: ies_root / "ies.predictor.naive/1.0.0",
                OFFICIAL_GENERATOR_REF: ies_root / "ies.generator.highs_milp/1.0.0",
                OFFICIAL_SOLVER_REF: ies_root / "ies.solver.highs/1.7.2",
                OFFICIAL_EVALUATOR_FINANCE_REF: ies_root / "ies.evaluator.finance/1.0.0",
            }
            for ref, art_dir in art_map.items():
                dest = tmp_root / ref.replace("@", "-")
                assemble_official_plugin(art_dir, dest, market_root=repo_root / "market")
                unpacked[ref] = dest
        else:
            # Prefer baked offline /app/official-suite zips when present
            suite_dir_candidates = []
            env_suite = os.environ.get("IESPLAN_OFFICIAL_SUITE_DIR")
            if env_suite:
                suite_dir_candidates.append(Path(env_suite))
            suite_dir_candidates.append(Path("/app/official-suite"))

            suite_dir = next(
                (d for d in suite_dir_candidates if (d / "manifest.json").is_file()),
                None,
            )
            if suite_dir is not None:
                manifest = json.loads((suite_dir / "manifest.json").read_text(encoding="utf-8"))
                for item in manifest["artifacts"]:
                    ref = f"{item['id']}@{item['version']}"
                    dest = tmp_root / f"{item['id']}-{item['version']}"
                    dest.mkdir(parents=True, exist_ok=True)
                    with zipfile.ZipFile(suite_dir / item["file"], "r") as zf:
                        zf.extractall(dest)
                    unpacked[ref] = dest
            else:
                if repo_root is None:
                    raise RuntimeError(
                        "Official suite not found at /app/official-suite or market/artifacts/ies"
                    )
                sdk_str = str(repo_root / "sdk")
                mkt_str = str(repo_root / "market")
                for p in (sdk_str, mkt_str):
                    if p not in sys.path:
                        sys.path.insert(0, p)
                from pies_market.official_suite import assemble_official_plugin

                ies_root = repo_root / "market" / "artifacts" / "ies"
                art_map = {
                    OFFICIAL_NAIVE_PREDICTOR_REF: ies_root / "ies.predictor.naive/1.0.0",
                    OFFICIAL_GENERATOR_REF: ies_root / "ies.generator.highs_milp/1.0.0",
                    OFFICIAL_SOLVER_REF: ies_root / "ies.solver.highs/1.7.2",
                    OFFICIAL_EVALUATOR_FINANCE_REF: ies_root / "ies.evaluator.finance/1.0.0",
                }
                for ref, art_dir in art_map.items():
                    dest = tmp_root / ref.replace("@", "-")
                    assemble_official_plugin(art_dir, dest, market_root=repo_root / "market")
                    unpacked[ref] = dest

        _OFFICIAL_SUITE_CACHE = unpacked
        return dict(unpacked)


def _load_official_manifest(ref: str) -> dict[str, Any]:
    plugin_dir = get_unpacked_official_plugins()[ref]
    data = yaml_load((plugin_dir / "plugin.yaml").read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


def _build_stage_spec_from_manifest(manifest: Mapping[str, Any]) -> StagePluginSpec:
    comp = manifest.get("composition") or {}
    return StagePluginSpec(
        plugin_id=str(manifest["plugin_id"]),
        version=str(manifest["version"]),
        kind=str(manifest["kind"]),
        consumes=tuple(manifest.get("consumes") or ()),
        produces=tuple(manifest.get("produces") or ()),
        capabilities=tuple(manifest.get("capabilities") or ()),
        modes=tuple(manifest.get("modes") or ()),
        precisions=tuple(manifest.get("precisions") or ()),
        outputs=tuple(manifest.get("outputs") or ()),
        parameters_schema=dict(
            manifest.get("parameters_schema")
            or {"type": "object", "properties": {}, "additionalProperties": False}
        ),
        companions=dict(comp.get("companions") or {}),
    )


def get_official_stage_specs() -> dict[str, StagePluginSpec]:
    return {
        ref: _build_stage_spec_from_manifest(_load_official_manifest(ref))
        for ref in (
            OFFICIAL_NAIVE_PREDICTOR_REF,
            OFFICIAL_GENERATOR_REF,
            OFFICIAL_SOLVER_REF,
            OFFICIAL_EVALUATOR_FINANCE_REF,
        )
    }


def get_official_generator_descriptor() -> GeneratorDescriptor:
    manifest = _load_official_manifest(OFFICIAL_GENERATOR_REF)
    spec = _build_stage_spec_from_manifest(manifest)
    comp = manifest.get("composition") or {}
    ext = manifest.get("extensions") or {}
    return GeneratorDescriptor(
        generator_id=spec.plugin_id,
        version=spec.version,
        options_schema=spec.parameters_schema,
        outputs=spec.outputs,
        assembly_schema_version="1.0.0",
        modes=spec.modes,
        precisions=spec.precisions,
        capabilities=spec.capabilities,
        solvers=tuple(comp.get("solvers") or ()),
        executors=("ies.executor.container@1.0.0",),
        equation_contracts=("ies.equation.ast@1.0.0",),
        evaluators=tuple(comp.get("evaluators") or ()),
        deterministic=True,
        resource_limits=dict(manifest.get("resources") or {}),
        unit_system="SI",
        media_types=spec.produces,
        seed_semantics=str(ext.get("seed_semantics") or "seed forwarded to container"),
        consumes=spec.consumes,
        produces=spec.produces,
        companions=spec.companions,
    )


class _TestOfficialGeneratorProvider:
    """Metadata-only generator provider for unit tests (actual execution runs unpacked plugin)."""

    @property
    def descriptor(self) -> GeneratorDescriptor:
        return get_official_generator_descriptor()

    @property
    def ref(self) -> str:
        return OFFICIAL_GENERATOR_REF

    def available(self) -> bool:
        return True

    def generate(self, *args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("official generator runs via stage container harness")


class _TestOfficialNaivePredictor:
    """Metadata-only predictor provider for unit tests (actual execution runs unpacked plugin)."""

    @property
    def descriptor(self) -> PredictorDescriptor:
        spec = get_official_stage_specs()[OFFICIAL_NAIVE_PREDICTOR_REF]
        return PredictorDescriptor(
            ref=OFFICIAL_NAIVE_PREDICTOR_REF,
            depends_on_solve_result=False,
            accepts_any_target_type=True,
            needs_history=True,
            description="末值携载(全确定性, 种子只追溯不参与计算)",
            parameters_schema=spec.parameters_schema,
        )

    @property
    def stage_spec(self) -> StagePluginSpec:
        return get_official_stage_specs()[OFFICIAL_NAIVE_PREDICTOR_REF]

    def validate_parameters(self, parameters: Mapping[str, object]) -> None:
        if not isinstance(parameters, Mapping):
            raise ValueError("parameters must be a mapping")

    def predict(
        self,
        *,
        device: str,
        interface: str,
        target_type: str,
        history: tuple[float, ...],
        history_object_id: str,
        parameters: Mapping[str, object],
        seed: int | None,
        point_count: int,
    ) -> Any:
        from iesplan.computation import PredictedTarget

        plugin_dir = get_unpacked_official_plugins()[OFFICIAL_NAIVE_PREDICTOR_REF]
        with tempfile.TemporaryDirectory(prefix="ies-test-naive-") as td:
            tdp = Path(td)
            w_in = tdp / "in"
            w_out = tdp / "out"
            w_in.mkdir()
            w_out.mkdir()
            csv_lines = [f"step,{interface}"] + [f"{i},{v}" for i, v in enumerate(history)]
            (w_in / "history.csv").write_text("\n".join(csv_lines) + "\n", encoding="utf-8")
            (w_in / "request.json").write_text(
                json.dumps(
                    {
                        "point_count": point_count,
                        "seed": seed,
                        "targets": [
                            {
                                "instance": device,
                                "interface": interface,
                                "target_type": target_type,
                                "history_csv_rel": "history.csv",
                                "history_object_id": history_object_id,
                                "parameters": dict(parameters),
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )
            _run_unpacked_entrypoint(plugin_dir, "predictor_stage:predict", w_in, w_out)
            out = json.loads((w_out / "prediction.json").read_text(encoding="utf-8"))
            entry = out["predictions"][0]
            art_bytes = (w_out / entry["artifact_path"]).read_bytes()
            return PredictedTarget(
                device=entry["instance"],
                interface=entry["interface"],
                target_type=entry["target_type"],
                values=tuple(entry["values"]),
                history_object_id=entry["history_object_id"],
                artifact=art_bytes,
                artifact_media_type=entry["artifact_media_type"],
                receipt=dict(entry["receipt"]),
            )


OFFICIAL_HIGHS_MILP_PROVIDER = _TestOfficialGeneratorProvider()
OFFICIAL_NAIVE_PREDICTOR = _TestOfficialNaivePredictor()


def seed_official_stage_plugins(
    db: Any,
    users: list[Any] | tuple[Any, ...] | None = None,
    *,
    image_prefix: str = "pies-plugin",
) -> dict[str, Any]:
    """Register the 4 official stage plugins into `local_artifacts` as approved+ready and enable them.

    Idempotent: safe to call multiple times in fixtures after creating users.
    """
    from iesplan.application.ecosystem.plugins import _extract_metadata_from_manifest

    if users is None:
        target_users = list(identity_domain.list_users(db))
    else:
        target_users = list(users)
    uploader_id = target_users[0].id if target_users else 1

    artifacts: dict[str, Any] = {}
    for ref in (
        OFFICIAL_NAIVE_PREDICTOR_REF,
        OFFICIAL_GENERATOR_REF,
        OFFICIAL_SOLVER_REF,
        OFFICIAL_EVALUATOR_FINANCE_REF,
    ):
        manifest = _load_official_manifest(ref)
        kind = str(manifest["kind"])
        stable_id = str(manifest["plugin_id"])
        version = str(manifest["version"])
        rec = ecosystem_domain.get_artifact_by_identity(db, kind, stable_id, version)
        if rec is None:
            meta = _extract_metadata_from_manifest(manifest)
            stored = put_object(
                db,
                json.dumps({"official_test_plugin": ref}).encode("utf-8"),
                "application/zip",
                "ecosystem_plugin_archive",
            )
            rec = ecosystem_domain.create_artifact(
                db,
                kind=kind,
                stable_id=stable_id,
                version=version,
                source_origin="offline_import",
                approval_status="approved",
                install_status="ready",
                uploaded_by=uploader_id,
                approved_by=uploader_id,
                approved_at=datetime.now(UTC),
                object_id=stored.oid,
                metadata_json=meta,
            )
            rec = ecosystem_domain.update_artifact(
                db,
                rec.id,
                image_ref=f"{image_prefix}/{stable_id}:{version}",
            )
            assert rec is not None
        for user in target_users:
            uid = user.id if hasattr(user, "id") else int(user)
            ecosystem_domain.upsert_member_install(db, user_id=uid, artifact=rec, enabled=True)
        artifacts[ref] = rec
    db.commit()
    return artifacts


def seed_test_stage_plugin(
    db: Any,
    users: list[Any] | tuple[Any, ...] | None = None,
    *,
    kind: str,
    plugin_id: str,
    version: str,
    consumes: tuple[str, ...] = (),
    produces: tuple[str, ...] = (),
    capabilities: tuple[str, ...] = (),
    modes: tuple[str, ...] = ("planning",),
    precisions: tuple[str, ...] = ("low", "medium", "high"),
    outputs: tuple[str, ...] = ("solution", "metrics"),
    parameters_schema: Mapping[str, Any] | None = None,
    entrypoint: str = "stage:run",
    image_ref: str | None = None,
    companions: Mapping[str, str] | None = None,
    solvers: tuple[str, ...] = (),
    evaluators: tuple[str, ...] = (),
) -> Any:
    """Register a synthetic test stage plugin into `local_artifacts` as approved+ready and enable it."""
    if users is None:
        target_users = list(identity_domain.list_users(db))
    else:
        target_users = list(users)
    uploader_id = target_users[0].id if target_users else 1
    rec = ecosystem_domain.get_artifact_by_identity(db, kind, plugin_id, version)
    if rec is None:
        def _plain(val: Any) -> Any:
            if isinstance(val, Mapping):
                return {str(k): _plain(v) for k, v in val.items()}
            if isinstance(val, (list, tuple)):
                return [_plain(v) for v in val]
            return val

        meta: dict[str, Any] = _plain(
            {
                "description": f"Test plugin {plugin_id}@{version}",
                "entrypoint": entrypoint,
                "consumes": list(consumes),
                "produces": list(produces),
                "capabilities": list(capabilities),
                "modes": list(modes),
                "precisions": list(precisions),
                "outputs": list(outputs),
                "parameters_schema": (
                    parameters_schema
                    or {"type": "object", "properties": {}, "additionalProperties": False}
                ),
                "composition": {
                    "companions": dict(companions or {}),
                    "solvers": list(solvers),
                    "evaluators": list(evaluators),
                },
            }
        )
        stored = put_object(
            db,
            json.dumps({"test_plugin": f"{plugin_id}@{version}"}).encode("utf-8"),
            "application/zip",
            "ecosystem_plugin_archive",
        )
        rec = ecosystem_domain.create_artifact(
            db,
            kind=kind,
            stable_id=plugin_id,
            version=version,
            source_origin="local_upload",
            approval_status="approved",
            install_status="ready",
            uploaded_by=uploader_id,
            approved_by=uploader_id,
            approved_at=datetime.now(UTC),
            object_id=stored.oid,
            metadata_json=meta,
        )
        rec = ecosystem_domain.update_artifact(
            db,
            rec.id,
            image_ref=image_ref or f"pies-plugin/{plugin_id}:{version}",
        )
        assert rec is not None
    for user in target_users:
        uid = user.id if hasattr(user, "id") else int(user)
        ecosystem_domain.upsert_member_install(db, user_id=uid, artifact=rec, enabled=True)
    db.commit()
    return rec


def run_official_finance_evaluator(work_in: Path, work_out: Path) -> None:
    """Execute the unpacked official `ies.evaluator.finance@1.0.0` stage plugin."""
    plugin_dir = get_unpacked_official_plugins()[OFFICIAL_EVALUATOR_FINANCE_REF]
    _run_unpacked_entrypoint(
        plugin_dir, "finance_evaluator_stage:evaluate", work_in, work_out
    )


def stored_parameters(db: Any, files: Mapping[str, Any]) -> dict[str, Any]:
    """Read `input/parameters.json` and unpack `parameters.jsonl` records for test assertions."""
    from iesplan.core.content import read_content, text_lines
    from iesplan.storage import get_object_content

    doc = json.loads(read_content(get_object_content(db, files["input/parameters.json"]["object_id"])))
    if "records" not in doc or doc["records"] not in files:
        return doc
    names: list[str] = []
    row_names: list[str] = []
    if "input/problem.mps" in files:
        in_rows = False
        in_cols = False
        for line in text_lines(get_object_content(db, files["input/problem.mps"]["object_id"])):
            if line == "ROWS":
                in_rows, in_cols = True, False
                continue
            if line == "COLUMNS":
                in_rows, in_cols = False, True
                continue
            if line == "RHS":
                break
            if in_rows:
                parts = line.split()
                if len(parts) >= 2 and parts[0] != "N":
                    row_names.append(parts[1])
            elif in_cols:
                parts = line.split()
                if len(parts) >= 2 and parts[0] not in ("INTORG", "INTEND"):
                    if not names or names[-1] != parts[0]:
                        names.append(parts[0])
    doc.setdefault("step_series", [])
    doc.setdefault("system_series", [])
    entry: dict[str, Any] | None = None
    group: dict[str, Any] | None = None
    rec_content = get_object_content(db, files[doc["records"]]["object_id"])
    for raw_line in text_lines(rec_content):
        if not raw_line.strip():
            continue
        record = json.loads(raw_line)
        kind = record[0]
        if kind == "series":
            entry = dict(record[1], columns=[])
        elif kind == "positions" and entry is not None:
            entry["columns"].extend(names[index] for index in record[1] if index < len(names))
        elif kind == "series_end" and entry is not None:
            doc["system_series" if "block" in entry else "step_series"].append(entry)
            entry = None
        elif kind == "sources":
            doc["model_sources"] = dict(record[1], groups=[])
        elif kind == "source_group":
            group = dict(record[1], targets=[], indices=[] if record[2] is None else record[2])
        elif kind == "targets" and group is not None:
            pool = names if group["role"].startswith("column:") else row_names
            group["targets"].extend(pool[pos] for pos in record[1] if pos < len(pool))
        elif kind == "indices" and group is not None:
            group["indices"].extend(record[1])
        elif kind == "source_group_end" and group is not None:
            doc["model_sources"]["groups"].append(group)
            group = None
    doc.pop("records", None)
    return doc


def _run_unpacked_entrypoint(plugin_dir: Path, entrypoint: str, work_in: Path, work_out: Path) -> None:
    """Execute an unpacked official plugin entrypoint in-process with isolated sys.path."""
    _ensure_pies_sdk_for_tests()
    import pies_sdk

    StageContext = pies_sdk.StageContext
    load_manifest = getattr(pies_sdk, "load_plugin_manifest", None)
    manifest_obj = (
        load_manifest(plugin_dir / "plugin.yaml", check_compat=False)
        if callable(load_manifest)
        else None
    )

    mod_name, func_name = entrypoint.split(":", 1)
    mod_file = plugin_dir / f"{mod_name}.py"

    with _OFFICIAL_LOCK:
        # Clear colliding local module caches (`_ies_shared`, `milp`, `forward_evaluator`, etc.)
        old_path = list(sys.path)
        saved_mods: dict[str, Any] = {}
        prefixes = ("_ies_shared", "milp", "forward_evaluator", mod_name)
        for name in list(sys.modules):
            if any(name == p or name.startswith(p + ".") for p in prefixes):
                saved_mods[name] = sys.modules.pop(name)
        sys.path.insert(0, str(plugin_dir))
        try:
            spec = importlib.util.spec_from_file_location(mod_name, mod_file)
            assert spec is not None and spec.loader is not None
            module = importlib.util.module_from_spec(spec)
            sys.modules[mod_name] = module
            spec.loader.exec_module(module)
            fn = getattr(module, func_name)
            fn(StageContext(work_in=work_in, work_out=work_out, manifest=manifest_obj, parameters={}))
        finally:
            sys.path[:] = old_path
            for name in list(sys.modules):
                if any(name == p or name.startswith(p + ".") for p in prefixes):
                    sys.modules.pop(name, None)
            sys.modules.update(saved_mods)


def v1_sol_to_primal_json(sol_text: str) -> dict[str, Any]:
    """Convert `HIGHS_SOLUTION_V1` text via the real official `ies.solver.highs` converter."""
    solver_dir = get_unpacked_official_plugins()[OFFICIAL_SOLVER_REF]
    _ensure_pies_sdk_for_tests()
    mod_name = "_stage_testkit_solver_stage"
    mod = sys.modules.get(mod_name)
    if mod is None:
        spec = importlib.util.spec_from_file_location(mod_name, solver_dir / "solver_stage.py")
        assert spec is not None and spec.loader is not None
        mod = importlib.util.module_from_spec(spec)
        sys.modules[mod_name] = mod
        spec.loader.exec_module(mod)
    with tempfile.TemporaryDirectory(prefix="ies-v1-sol-") as td:
        sol_path = Path(td) / "solution.sol"
        out_path = Path(td) / "primal_solution.json"
        sol_path.write_text(sol_text, encoding="utf-8")
        mod._stream_v1_solution_to_primal_json(sol_path, out_path)
        return json.loads(out_path.read_text(encoding="utf-8"))


def _project_csv_column(csv_path: Path, interface_id: str) -> tuple[float, ...]:
    lines = csv_path.read_text(encoding="utf-8-sig").splitlines()
    header_idx = next(
        idx for idx, line in enumerate(lines) if line.strip() and not line.strip().startswith("#")
    )
    rows = list(csv.reader(lines[header_idx:]))
    header = [cell.strip().lower() for cell in rows[0]]
    col = header.index(interface_id.lower())
    return tuple(
        float(cells[col].strip())
        for cells in rows[1:]
        if any(cell.strip() for cell in cells)
    )


def _stream_content_to_file(content: Content, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    with open(dest, "wb") as fh:
        for chunk in content.iter_chunks():
            fh.write(chunk)


class MockJobRunnerBackend:
    """In-memory job_runner HTTP transport executing stage workspaces on disk."""

    def __init__(
        self,
        *,
        stage_root: Path,
        generator_registry: Any,
        predictor_registry: Any,
        stage_overrides: Mapping[str, str] | None = None,
        solver_argv_override: list[str] | None = None,
        evaluator_handlers: Mapping[str, Any] | None = None,
        on_start: Any = None,
    ) -> None:
        self.stage_root = Path(stage_root)
        self.generator_registry = generator_registry
        self.predictor_registry = predictor_registry
        self.stage_overrides = dict(stage_overrides or {})
        self.solver_argv_override = list(solver_argv_override) if solver_argv_override else None
        self.evaluator_handlers = dict(evaluator_handlers or {})
        self.on_start = on_start
        self._lock = threading.Lock()
        self._stages: dict[str, dict[str, Any]] = {}
        self._procs: dict[str, subprocess.Popen[str]] = {}
        self._stop_events: dict[str, threading.Event] = {}

    def _override_for_stage(self, stage_id: str) -> str | None:
        if stage_id in self.stage_overrides:
            return self.stage_overrides[stage_id]
        prefix = stage_id.split("-", 1)[0]
        return self.stage_overrides.get(prefix)

    def _discover_outputs(self, out_dir: Path) -> list[str]:
        if not out_dir.is_dir():
            return []
        return sorted(
            str(path.relative_to(out_dir)).replace("\\", "/")
            for path in out_dir.rglob("*")
            if path.is_file()
        )

    def _run_stage_worker(self, stage_execution_id: str, body: dict[str, Any]) -> None:
        stage_id = str(body["stage_id"])
        workspace_rel = str(body["workspace_rel"])
        work_in = self.stage_root / workspace_rel / "in"
        work_out = self.stage_root / workspace_rel / "out"
        work_out.mkdir(parents=True, exist_ok=True)
        stop_ev = self._stop_events[stage_execution_id]

        override = self._override_for_stage(stage_id)
        if override is not None:
            with self._lock:
                st = self._stages[stage_execution_id]
                st["running"] = False
                st["status"] = "exited"
                st["exit_code"] = 137 if override in ("cancelled", "fenced", "timed_out", "oom") else 1
                st["termination_reason"] = override
                st["finished_at"] = _utc_now()
            return

        kind = stage_id.split("-", 1)[0]
        try:
            if kind == "predict":
                self._exec_predict(work_in, work_out, body)
            elif kind == "generate":
                self._exec_generate(work_in, work_out, stop_ev)
            elif kind == "solve":
                self._exec_solve(stage_execution_id, work_in, work_out, stop_ev)
            elif kind in ("eval", "evaluate", "algorithm"):
                self._exec_evaluate(work_in, work_out, body)
            else:
                raise RuntimeError(f"Unknown mock stage kind: {kind!r}")
        except Exception:
            with self._lock:
                st = self._stages[stage_execution_id]
                if st["termination_reason"] is None:
                    st["running"] = False
                    st["status"] = "exited"
                    st["exit_code"] = 1
                    st["termination_reason"] = "process_failed"
                    st["finished_at"] = _utc_now()
            return

        with self._lock:
            st = self._stages[stage_execution_id]
            if st["termination_reason"] is None:
                st["running"] = False
                st["status"] = "exited"
                st["exit_code"] = 0
                st["termination_reason"] = "normal"
                st["finished_at"] = _utc_now()

    def _exec_predict(self, work_in: Path, work_out: Path, body: Mapping[str, Any]) -> None:
        manifest_path = ""
        cmd = body.get("command") or []
        if "--manifest" in cmd:
            manifest_path = str(cmd[cmd.index("--manifest") + 1])
        algo_ref = OFFICIAL_NAIVE_PREDICTOR_REF
        if manifest_path.startswith("test://"):
            algo_ref = manifest_path.removeprefix("test://")

        if algo_ref == OFFICIAL_NAIVE_PREDICTOR_REF:
            plugin_dir = get_unpacked_official_plugins()[OFFICIAL_NAIVE_PREDICTOR_REF]
            _run_unpacked_entrypoint(plugin_dir, "predictor_stage:predict", work_in, work_out)
            return

        req = json.loads((work_in / "request.json").read_text(encoding="utf-8"))
        point_count = int(req["point_count"])
        seed = req.get("seed")
        predictor = self.predictor_registry.get(algo_ref)
        artifacts_dir = work_out / "artifacts"
        artifacts_dir.mkdir(parents=True, exist_ok=True)
        predictions = []
        artifact_paths = []
        for target in sorted(req["targets"], key=lambda item: (item["instance"], item["interface"])):
            instance = str(target["instance"])
            interface = str(target["interface"])
            history = _project_csv_column(work_in / str(target["history_csv_rel"]), interface)
            predicted = predictor.predict(
                device=instance,
                interface=interface,
                target_type=str(target["target_type"]),
                history=history,
                history_object_id=str(target.get("history_object_id") or ""),
                parameters=dict(target.get("parameters") or {}),
                seed=seed,
                point_count=point_count,
            )
            art_rel = f"artifacts/{instance}__{interface}.json"
            (work_out / art_rel).write_bytes(predicted.artifact)
            artifact_paths.append(art_rel)
            predictions.append(
                {
                    "instance": predicted.device,
                    "interface": predicted.interface,
                    "target_type": predicted.target_type,
                    "history_object_id": predicted.history_object_id,
                    "values": list(predicted.values),
                    "artifact_path": art_rel,
                    "artifact_media_type": predicted.artifact_media_type,
                    "receipt": thaw_json_value(predicted.receipt),
                }
            )
        (work_out / "prediction.json").write_text(
            json.dumps(
                {
                    "schema": "ies.prediction-output",
                    "schema_version": "1.0.0",
                    "predictions": predictions,
                    "artifacts": artifact_paths,
                }
            ),
            encoding="utf-8",
        )

    def _exec_generate(
        self,
        work_in: Path,
        work_out: Path,
        stop_ev: threading.Event,
    ) -> None:
        req = json.loads((work_in / "request.json").read_text(encoding="utf-8"))
        config = CalculationConfig.from_frozen(req["calculation_config"])
        provider = None
        if self.generator_registry is not None and config.generator is not None:
            try:
                provider = self.generator_registry.get(config.generator)
            except Exception:
                provider = None

        # Custom stub generator providers in tests implement `.generate(...)` directly.
        if provider is not None and not isinstance(provider, _TestOfficialGeneratorProvider):
            from iesplan.assembly import ValidatedAssemblyArtifact, ValidationReceipt
            from iesplan.computation import MaterializedPriceSeries, MaterializedSeries, MaterializedSet
            from iesplan.core.diagnostics import Diagnostic
            from iesplan.finance import EffectiveFinanceConfig, EvaluationInput
            from iesplan.modeling import contribution_from_dict

            r = req["artifact"]["receipt"]
            artifact = ValidatedAssemblyArtifact(
                canonical_text=req["artifact"]["canonical_text"],
                receipt=ValidationReceipt(
                    schema_id=r["schema"],
                    schema_version=r["schema_version"],
                    validator_id=r["validator"]["id"],
                    validator_version=r["validator"]["version"],
                    canonical_algorithm_id=r["canonical_algorithm"]["id"],
                    canonical_algorithm_version=r["canonical_algorithm"]["version"],
                    dependencies=dict(r["dependencies"]),
                    resources=dict(r["resources"]),
                    finance_snapshot=dict(r["finance_snapshot"]),
                    planning=dict(r["planning"]),
                    system_equations=dict(r["system_equations"]),
                    diagnostics=tuple(Diagnostic(**dict(entry)) for entry in r["diagnostics"]),
                ),
            )
            models = {inst: contribution_from_dict(c) for inst, c in req["device_models"].items()}
            finance = EffectiveFinanceConfig.from_dict(req["finance"])
            evaluation = EvaluationInput.from_frozen(req["evaluation"])
            raw_mat = req.get("materialized") or {"operation_years": evaluation.operation_years}
            materialized = MaterializedSet(
                operation_years=int(raw_mat["operation_years"]),
                series=tuple(
                    MaterializedSeries(
                        device=e["device"],
                        interface=e["interface"],
                        mode=e["mode"],
                        resolution=e["resolution"],
                        point_count=e["point_count"],
                        values=tuple(e["values"]),
                        source=dict(e["source"]),
                    )
                    for e in raw_mat.get("series", ())
                ),
                pending_predict=tuple(dict(e) for e in raw_mat.get("pending_predict", ())),
                prices=tuple(
                    MaterializedPriceSeries(
                        price_id=e["price_id"],
                        point_count=e["point_count"],
                        resolution=e["resolution"],
                        unit=e["unit"],
                        values=tuple(e["values"]),
                        source=dict(e["source"]),
                    )
                    for e in raw_mat.get("prices", ())
                ),
            )
            gen_with_stop = getattr(provider, "generate_with_stop", None)
            if callable(gen_with_stop):
                bundle = gen_with_stop(
                    artifact,
                    models,
                    materialized,
                    finance,
                    config,
                    evaluation,
                    stop=lambda: "cancelled" if stop_ev.is_set() else None,
                )
            else:
                bundle = provider.generate(artifact, models, materialized, finance, config, evaluation)
            bundle_dir = work_out / "bundle"
            bundle_dir.mkdir(parents=True, exist_ok=True)
            for rel_path in sorted(bundle.files):
                _stream_content_to_file(bundle.files[rel_path], bundle_dir / rel_path)
            (bundle_dir / "bundle.yaml").write_bytes(manifest_to_yaml_bytes(bundle.manifest))
            return

        # Default: run the real unpacked official `ies.generator.highs_milp@1.0.0` plugin!
        plugin_dir = get_unpacked_official_plugins()[OFFICIAL_GENERATOR_REF]
        _run_unpacked_entrypoint(plugin_dir, "generator_stage:generate", work_in, work_out)

    def _exec_solve(
        self,
        stage_execution_id: str,
        work_in: Path,
        work_out: Path,
        stop_ev: threading.Event,
    ) -> None:
        bundle_dir = work_in / "bundle"
        manifest = yaml_load((bundle_dir / "bundle.yaml").read_text(encoding="utf-8"))
        outputs = manifest.get("outputs") or []
        primal_rel = str(outputs[0]["path"]) if outputs else PRIMAL_SOLUTION_OUTPUT_PATH
        req_path = work_in / "request.json"
        req = json.loads(req_path.read_text(encoding="utf-8")) if req_path.is_file() else {}
        time_limit = str(int(req.get("time_limit_seconds", 60)))
        seed = str(int(req.get("seed", 0)))

        if self.solver_argv_override is not None:
            argv = list(self.solver_argv_override)
        else:
            solver_script = get_unpacked_official_plugins()[OFFICIAL_SOLVER_REF] / "ies_highs_solver.py"
            argv = [
                sys.executable,
                str(solver_script),
                "input/problem.mps",
                "--solution_file",
                "output/solution.sol",
                "--time_limit",
                time_limit,
                "--random_seed",
                seed,
            ]
            if (bundle_dir / "input" / "acceleration.json").is_file():
                argv.extend(
                    [
                        "--acceleration_mode",
                        "on_demand_mutex",
                        "--acceleration_file",
                        "input/acceleration.json",
                    ]
                )

        run_dir = Path(tempfile.mkdtemp(prefix="ies-test-solve-"))
        started_at = _utc_now()
        try:
            in_dir = bundle_dir / "input"
            if in_dir.is_dir():
                (run_dir / "input").symlink_to(in_dir.resolve())
            (run_dir / "output").symlink_to(work_out.resolve())

            proc = subprocess.Popen(
                argv,
                cwd=run_dir,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                start_new_session=True,
            )
            with self._lock:
                self._procs[stage_execution_id] = proc
            stdout, stderr = proc.communicate()
            ended_at = _utc_now()
        finally:
            shutil.rmtree(run_dir, ignore_errors=True)
            with self._lock:
                self._procs.pop(stage_execution_id, None)

        if stop_ev.is_set():
            return
        (work_out / "solver_meta.json").write_text(
            json.dumps(
                {
                    "exit_code": proc.returncode,
                    "termination_reason": "exited",
                    "started_at": started_at,
                    "ended_at": ended_at,
                    "stdout": stdout,
                    "stderr": stderr,
                    "executable": OFFICIAL_SOLVER_REF,
                }
            ),
            encoding="utf-8",
        )
        if proc.returncode != 0:
            raise RuntimeError(f"solver exited with code {proc.returncode}: {stderr}")
        primal_out = work_out / Path(primal_rel).name
        if not primal_out.is_file():
            sol_file = work_out / "solution.sol"
            if not sol_file.is_file():
                raise RuntimeError("mock solver did not produce solution.sol or primal_solution.json")
            primal_doc = v1_sol_to_primal_json(sol_file.read_text(encoding="utf-8"))
            primal_out.write_text(json.dumps(primal_doc), encoding="utf-8")

    def _exec_evaluate(self, work_in: Path, work_out: Path, body: Mapping[str, Any]) -> None:
        cmd = body.get("command") or []
        manifest_path = str(cmd[cmd.index("--manifest") + 1]) if "--manifest" in cmd else ""
        image = str(body.get("image") or "")
        handler = (
            self.evaluator_handlers.get(image)
            or self.evaluator_handlers.get(manifest_path)
            or self.evaluator_handlers.get(str(body.get("stage_id") or ""))
        )
        if handler is not None:
            handler(work_in, work_out)
            return

        # Default: run the real unpacked official `ies.evaluator.finance@1.0.0` plugin!
        run_official_finance_evaluator(work_in, work_out)

    def handle(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode()) if request.content else None
        path = request.url.path
        if path == "/readyz":
            return httpx.Response(200, json={"status": "ready"})
        if request.method == "GET" and path == "/v1/stages":
            aid = request.url.params.get("attempt_id")
            sid = request.url.params.get("stage_id")
            with self._lock:
                items = [
                    self._payload(st)
                    for st in self._stages.values()
                    if (aid is None or st["attempt_id"] == aid)
                    and (sid is None or st["stage_id"] == sid)
                ]
            return httpx.Response(200, json={"items": items, "total": len(items)})
        if request.method == "POST" and path == "/v1/stages/start":
            seid = str(body["stage_execution_id"])
            if self.on_start is not None:
                self.on_start(body)
            with self._lock:
                if seid in self._stages:
                    payload = self._payload(self._stages[seid], reused=True)
                    return httpx.Response(200, json=payload)
                self._stop_events[seid] = threading.Event()
                st = {
                    "stage_execution_id": seid,
                    "attempt_id": str(body["attempt_id"]),
                    "stage_id": str(body["stage_id"]),
                    "fencing_token": str(body.get("fencing_token", "")),
                    "container_id": f"cid-{seid}",
                    "container_name": f"pies-stage-{seid}",
                    "workspace_rel": str(body["workspace_rel"]),
                    "image": str(body["image"]),
                    "status": "running",
                    "running": True,
                    "exit_code": None,
                    "termination_reason": None,
                    "started_at": _utc_now(),
                    "finished_at": None,
                    "reused": False,
                }
                self._stages[seid] = st
            t = threading.Thread(target=self._run_stage_worker, args=(seid, body), daemon=True)
            t.start()
            t.join(timeout=0.05)
            with self._lock:
                return httpx.Response(200, json=self._payload(self._stages[seid]))
        if request.method == "GET" and path.startswith("/v1/stages/"):
            seid = path.split("/")[-1]
            with self._lock:
                st = self._stages.get(seid)
                if st is None:
                    return httpx.Response(404, json={"detail": "not found"})
                return httpx.Response(200, json=self._payload(st))
        if request.method == "POST" and path.endswith("/stop"):
            seid = path.split("/")[-2]
            reason = str((body or {}).get("reason") or "cancelled")
            with self._lock:
                proc = self._procs.get(seid)
                ev = self._stop_events.get(seid)
                st = self._stages.get(seid)
            if st is None:
                return httpx.Response(404, json={"detail": "not found"})
            if ev is not None:
                ev.set()
            if proc is not None and proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=1.0)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=1.0)
            with self._lock:
                st["running"] = False
                st["status"] = "exited"
                st["exit_code"] = 137
                st["termination_reason"] = reason
                st["finished_at"] = _utc_now()
                return httpx.Response(200, json=self._payload(st))
        if request.method == "POST" and path.endswith("/cleanup"):
            seid = path.split("/")[-2]
            with self._lock:
                st = self._stages.pop(seid, None)
            if st is not None:
                shutil.rmtree(self.stage_root / st["workspace_rel"], ignore_errors=True)
            return httpx.Response(
                200,
                json={
                    "stage_execution_id": seid,
                    "status": "cleaned",
                    "container_removed": True,
                    "workspace_removed": True,
                },
            )
        return httpx.Response(404, json={"detail": f"Unhandled path: {path}"})

    def _payload(self, st: Mapping[str, Any], *, reused: bool | None = None) -> dict[str, Any]:
        out_dir = self.stage_root / st["workspace_rel"] / "out"
        is_oom = st["termination_reason"] == "oom"
        return {
            **st,
            "reused": st["reused"] if reused is None else reused,
            "resources": {
                "source": "docker_and_cgroup_v2",
                "stage_execution_id": st["stage_execution_id"],
                "memory_peak_bytes": {"status": "known", "value": 8_388_608},
                "oom_killed": {"status": "known", "value": is_oom},
                "oom_kill_count": {"status": "known", "value": 1 if is_oom else 0},
            },
            "iterations": {"present": False, "count": 0, "tail": []},
            "output_files": self._discover_outputs(out_dir),
        }


def build_test_stage_descriptor_resolver(
    *,
    image_prefix: str = "pies-plugin",
    predictor_registry: Any | None = None,
    generator_registry: Any | None = None,
    extra_descriptors: tuple[StageContainerDescriptor, ...] = (),
) -> Callable[[str, str], StageContainerDescriptor | None]:
    """Return a stage_descriptor_resolver mapping test/official refs to StageContainerDescriptors."""
    by_ref: dict[str, StageContainerDescriptor] = {
        OFFICIAL_NAIVE_PREDICTOR_REF: StageContainerDescriptor(
            plugin_id="ies.predictor.naive",
            version="1.0.0",
            kind="predictor",
            image=f"{image_prefix}/ies.predictor.naive:1.0.0",
            entrypoint="predictor_stage:predict",
            manifest_path="/plugin/plugin.yaml",
        ),
        OFFICIAL_GENERATOR_REF: StageContainerDescriptor(
            plugin_id="ies.generator.highs_milp",
            version="1.0.0",
            kind="generator",
            image=f"{image_prefix}/ies.generator.highs_milp:1.0.0",
            entrypoint="generator_stage:generate",
            manifest_path="/plugin/plugin.yaml",
        ),
        OFFICIAL_SOLVER_REF: StageContainerDescriptor(
            plugin_id="ies.solver.highs",
            version="1.7.2",
            kind="solver",
            image=f"{image_prefix}/ies.solver.highs:1.7.2",
            entrypoint="solver_stage:solve",
            manifest_path="/plugin/plugin.yaml",
        ),
        OFFICIAL_EVALUATOR_FINANCE_REF: StageContainerDescriptor(
            plugin_id="ies.evaluator.finance",
            version="1.0.0",
            kind="evaluator",
            image=f"{image_prefix}/ies.evaluator.finance:1.0.0",
            entrypoint="finance_evaluator_stage:evaluate",
            manifest_path="/plugin/plugin.yaml",
        ),
    }
    for desc in extra_descriptors:
        by_ref[desc.ref] = desc
    if predictor_registry is not None:
        for d in predictor_registry.snapshot():
            if d.ref not in by_ref:
                pid, _, ver = d.ref.rpartition("@")
                by_ref[d.ref] = StageContainerDescriptor(
                    plugin_id=pid,
                    version=ver,
                    kind="predictor",
                    image=f"{image_prefix}/{pid}:{ver}",
                    entrypoint="predictor_stage:predict",
                    manifest_path=f"test://{d.ref}",
                )
    if generator_registry is not None:
        for d in generator_registry.snapshot():
            if d.ref not in by_ref:
                gid, _, ver = d.ref.rpartition("@")
                by_ref[d.ref] = StageContainerDescriptor(
                    plugin_id=gid,
                    version=ver,
                    kind="generator",
                    image=f"{image_prefix}/{gid}:{ver}",
                    entrypoint="generator_stage:generate",
                    manifest_path=f"test://{d.ref}",
                )

    def _resolve(ref: str, _kind_label: str) -> StageContainerDescriptor | None:
        return by_ref.get(ref)

    return _resolve


def build_test_compute_plane(
    stage_root: Path,
    *,
    generator_registry: Any | None = None,
    predictor_registry: Any | None = None,
    solver_registry: Any | None = None,
    evaluator_registry: Any | None = None,
    algorithm_registry: Any | None = None,
    stage_descriptor_resolver: Callable[[str, str], StageContainerDescriptor | None] | None = None,
    extra_descriptors: tuple[StageContainerDescriptor, ...] = (),
    stage_overrides: Mapping[str, str] | None = None,
    solver_argv_override: list[str] | None = None,
    evaluator_handlers: Mapping[str, Any] | None = None,
    policy: ContainerStagePolicy | None = None,
    poll_interval: float = 0.01,
    on_start: Any = None,
    session_factory: Any | None = None,
) -> ComputeExecutionPlane:
    specs = get_official_stage_specs()
    gen_reg = generator_registry or build_registry((OFFICIAL_HIGHS_MILP_PROVIDER,))
    pred_reg = predictor_registry or build_predictor_registry((OFFICIAL_NAIVE_PREDICTOR,))
    sol_reg = solver_registry or build_solver_registry((specs[OFFICIAL_SOLVER_REF],))
    eval_reg = evaluator_registry or build_evaluator_registry((specs[OFFICIAL_EVALUATOR_FINANCE_REF],))
    algo_reg = algorithm_registry if algorithm_registry is not None else build_algorithm_registry(())
    resolver = stage_descriptor_resolver or build_test_stage_descriptor_resolver(
        predictor_registry=pred_reg,
        generator_registry=gen_reg,
        extra_descriptors=extra_descriptors,
    )
    resolved_policy = policy or ContainerStagePolicy(
        cpu_cores=8.0,
        memory_mb=16384,
        stop_grace_seconds=2,
        max_timeout_seconds=172800.0,
        allowed_environment_vars=(),
    )
    backend = MockJobRunnerBackend(
        stage_root=stage_root,
        generator_registry=gen_reg,
        predictor_registry=pred_reg,
        stage_overrides=stage_overrides,
        solver_argv_override=solver_argv_override,
        evaluator_handlers=evaluator_handlers,
        on_start=on_start,
    )
    http_client = httpx.Client(
        base_url="http://job_runner.test:8090",
        transport=httpx.MockTransport(backend.handle),
    )
    client = JobRunnerClient("http://job_runner.test:8090", client=http_client)
    runner = ContainerStageRunner(
        client,
        stage_root=stage_root,
        policy=resolved_policy,
        poll_interval=poll_interval,
    )
    return ComputeExecutionPlane(
        generator_registry=gen_reg,
        predictor_registry=pred_reg,
        stage_runner=runner,
        solver_registry=sol_reg,
        evaluator_registry=eval_reg,
        algorithm_registry=algo_reg,
        session_factory=session_factory,
        stage_descriptor_resolver=resolver,
    )


def serve_mock_job_runner(stage_root: Path):
    """Context manager exposing MockJobRunnerBackend over localhost HTTP for subprocess tests."""
    from contextlib import contextmanager
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from urllib.parse import parse_qs, urlparse

    gen_reg = build_registry((OFFICIAL_HIGHS_MILP_PROVIDER,))
    pred_reg = build_predictor_registry((OFFICIAL_NAIVE_PREDICTOR,))
    backend = MockJobRunnerBackend(
        stage_root=stage_root,
        generator_registry=gen_reg,
        predictor_registry=pred_reg,
    )

    class _Handler(BaseHTTPRequestHandler):
        def _dispatch(self, method: str) -> None:
            length = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(length) if length > 0 else b""
            parsed = urlparse(self.path)
            params = {k: v[0] for k, v in parse_qs(parsed.query).items()}
            req = httpx.Request(
                method,
                httpx.URL(f"http://127.0.0.1{parsed.path}", params=params),
                content=body,
            )
            resp = backend.handle(req)
            self.send_response(resp.status_code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(resp.content)))
            self.end_headers()
            self.wfile.write(resp.content)

        def do_GET(self) -> None:  # noqa: N802
            self._dispatch("GET")

        def do_POST(self) -> None:  # noqa: N802
            self._dispatch("POST")

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return None

    @contextmanager
    def _ctx():
        server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_address[1]}"
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)

    return _ctx()
