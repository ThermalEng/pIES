"""Trusted frozen stage I/O, streaming Content, and sequence materialization helpers."""

from __future__ import annotations

import codecs
import csv
import json
import math
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from types import MappingProxyType
from typing import Any, Protocol

from pies_sdk import StageIOError, check_relative_path

from .assembly_graph import ValidatedAssemblyArtifact, ValidationReceipt
from .finance_rules import expand_monthly_daily_prices, read_trusted_price_values
from .finance_types import EffectiveFinanceConfig, effective_finance_from_frozen
from .timeaxis import horizon_point_count

CHUNK_BYTES = 65_536
PRIMAL_SOLUTION_OUTPUT_PATH = "output/primal_solution.json"
SOLVER_BUNDLE_MPS_CONTRACT = "ies.solver-bundle.mps@1.0.0"
SOLVER_BUNDLE_SCHEMA = "ies.solver-bundle"
SOLVER_BUNDLE_VERSION = "1.0.0"

StopProbe = Callable[[], str | None]


def read_stop_reason(stop: StopProbe | None) -> str | None:
    if stop is None:
        return None
    reason = stop()
    if reason is not None and reason not in ("cancelled", "fenced"):
        raise ValueError(f"Invalid stop probe return value: {reason!r}")
    return reason


def _construct[T](cls: type[T], **attrs: Any) -> T:
    obj = object.__new__(cls)
    for key, value in attrs.items():
        object.__setattr__(obj, key, value)
    return obj


def _frozen_mapping(value: object) -> Mapping[str, Any]:
    if isinstance(value, Mapping):
        return MappingProxyType({str(k): _frozen_value(v) for k, v in value.items()})
    return MappingProxyType({})


def _frozen_value(value: object) -> object:
    if isinstance(value, Mapping):
        return MappingProxyType({str(k): _frozen_value(v) for k, v in value.items()})
    if isinstance(value, (list, tuple)):
        return tuple(_frozen_value(item) for item in value)
    return value


def thaw_json_value(value: object) -> Any:
    if isinstance(value, Mapping):
        return {str(k): thaw_json_value(v) for k, v in value.items()}
    if isinstance(value, tuple):
        return [thaw_json_value(v) for v in value]
    return value


class Content(Protocol):
    def iter_chunks(self) -> Iterator[bytes]: ...


@dataclass(frozen=True, slots=True)
class MemoryContent:
    data: bytes

    def iter_chunks(self) -> Iterator[bytes]:
        view = memoryview(self.data)
        for start in range(0, len(view), CHUNK_BYTES):
            yield bytes(view[start : start + CHUNK_BYTES])


@dataclass(frozen=True, slots=True)
class GeneratedContent:
    factory: Callable[[], Iterator[bytes]]

    def iter_chunks(self) -> Iterator[bytes]:
        return self.factory()


class FileContent:
    __slots__ = ("_path",)

    def __init__(self, path: Path) -> None:
        self._path = path

    def iter_chunks(self) -> Iterator[bytes]:
        with self._path.open("rb") as handle:
            while chunk := handle.read(CHUNK_BYTES):
                yield chunk


def text_lines(content: Content) -> Iterator[str]:
    decoder = codecs.getincrementaldecoder("utf-8")()
    pending = ""
    for chunk in content.iter_chunks():
        pending += decoder.decode(chunk)
        while "\n" in pending:
            line, pending = pending.split("\n", 1)
            yield line
    pending += decoder.decode(b"", final=True)
    if pending:
        yield pending


def stream_content_to_file(content: Content, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    with dest.open("wb") as handle:
        for chunk in content.iter_chunks():
            handle.write(chunk)


def project_csv_column(csv_path: Path, interface_id: str) -> tuple[float, ...]:
    lines = csv_path.read_bytes().decode("utf-8-sig").splitlines()
    header_index = next(
        index
        for index, line in enumerate(lines)
        if line.strip() and not line.strip().startswith("#")
    )
    rows = list(csv.reader(lines[header_index:]))
    header = [cell.strip().lower() for cell in rows[0]]
    column = header.index(interface_id.lower())
    return tuple(
        float(cells[column].strip())
        for cells in rows[1:]
        if any(cell.strip() for cell in cells)
    )


def _project_csv_bytes(data: bytes, interface_id: str) -> tuple[float, ...]:
    lines = data.decode("utf-8-sig").splitlines()
    header_index = next(
        index
        for index, line in enumerate(lines)
        if line.strip() and not line.strip().startswith("#")
    )
    rows = list(csv.reader(lines[header_index:]))
    header = [cell.strip().lower() for cell in rows[0]]
    column = header.index(interface_id.lower())
    return tuple(
        float(cells[column].strip())
        for cells in rows[1:]
        if any(cell.strip() for cell in cells)
    )


@dataclass(frozen=True, slots=True)
class MaterializedSeries:
    device: str
    interface: str
    mode: str
    resolution: str
    point_count: int
    values: tuple[float, ...] = ()
    source: Mapping[str, object] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "device": self.device,
            "interface": self.interface,
            "mode": self.mode,
            "resolution": self.resolution,
            "point_count": self.point_count,
            "values": list(self.values),
            "source": dict(self.source),
        }


@dataclass(frozen=True, slots=True)
class MaterializedPriceSeries:
    price_id: str
    point_count: int
    resolution: str
    unit: str
    values: tuple[float, ...] = ()
    source: Mapping[str, object] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "price_id": self.price_id,
            "point_count": self.point_count,
            "resolution": self.resolution,
            "unit": self.unit,
            "values": list(self.values),
            "source": dict(self.source),
        }


@dataclass(frozen=True, slots=True)
class MaterializedSet:
    operation_years: int
    series: tuple[MaterializedSeries, ...] = ()
    pending_predict: tuple[Mapping[str, object], ...] = ()
    prices: tuple[MaterializedPriceSeries, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "operation_years": self.operation_years,
            "series": [item.to_dict() for item in self.series],
            "pending_predict": [dict(item) for item in self.pending_predict],
            "prices": [item.to_dict() for item in self.prices],
        }


@dataclass(frozen=True, slots=True)
class CalculationConfig:
    schema: str
    schema_version: str
    mode: str
    predictions: tuple[Mapping[str, Any], ...]
    generator: str | None
    solver: str | None
    algorithm: str | None
    evaluators: tuple[Mapping[str, Any], ...]
    precision: str
    time_limit_seconds: float | int
    options: Mapping[str, Any]
    seed: int | None
    outputs: tuple[str, ...]

    @classmethod
    def from_frozen(cls, data: Mapping[str, Any]) -> CalculationConfig:
        return cls(
            schema=str(data["schema"]),
            schema_version=str(data["schema_version"]),
            mode=str(data["mode"]),
            predictions=tuple(_frozen_mapping(e) for e in (data.get("predictions") or ())),
            generator=data.get("generator"),
            solver=data.get("solver"),
            algorithm=data.get("algorithm"),
            evaluators=tuple(_frozen_mapping(e) for e in (data.get("evaluators") or ())),
            precision=str(data["precision"]),
            time_limit_seconds=data["time_limit_seconds"],
            options=_frozen_mapping(data.get("options") or {}),
            seed=data.get("seed"),
            outputs=tuple(data["outputs"]),
        )

    def slot_options(self, slot: str) -> dict[str, Any]:
        raw = self.options.get(slot)
        if not isinstance(raw, Mapping):
            return {}
        return dict(thaw_json_value(raw))


@dataclass(frozen=True, slots=True)
class SolverBundleManifest:
    schema: str = SOLVER_BUNDLE_SCHEMA
    schema_version: str = SOLVER_BUNDLE_VERSION
    bundle: Mapping[str, object] = field(default_factory=dict)
    inputs: tuple[Mapping[str, object], ...] = ()
    outputs: tuple[Mapping[str, object], ...] = ()
    extensions: Mapping[str, object] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": self.schema,
            "schema_version": self.schema_version,
            "bundle": thaw_json_value(self.bundle),
            "inputs": [thaw_json_value(e) for e in self.inputs],
            "outputs": [thaw_json_value(e) for e in self.outputs],
            "extensions": thaw_json_value(self.extensions),
        }


@dataclass(frozen=True, slots=True)
class SolverBundle:
    manifest: SolverBundleManifest
    files: Mapping[str, Content] = field(default_factory=dict)


def _dump_yaml_scalar(value: object) -> str:
    if value is None:
        return "null"
    if value is True:
        return "true"
    if value is False:
        return "false"
    if isinstance(value, int) and not isinstance(value, bool):
        return str(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError(f"Non-finite float not allowed in YAML: {value!r}")
        return repr(value)
    if isinstance(value, str):
        escaped = (
            value.replace("\\", "\\\\")
            .replace('"', '\\"')
            .replace("\n", "\\n")
            .replace("\t", "\\t")
        )
        return f'"{escaped}"'
    raise ValueError(f"Unsupported YAML scalar type: {type(value).__name__}")


def _dump_canonical_yaml(value: object) -> str:
    """Block-style canonical YAML (2-space indent, sorted keys, compatible with yamlmini & PyYAML)."""
    lines: list[str] = []

    def _write(item: object, indent: int) -> None:
        pad = " " * indent
        if isinstance(item, dict):
            if not item:
                lines.append(f"{pad}{{}}")
                return
            for key in sorted(item, key=str):
                child = item[key]
                if isinstance(child, (dict, list)) and child:
                    lines.append(f"{pad}{_dump_yaml_scalar(str(key))}:")
                    _write(child, indent + 2)
                elif isinstance(child, dict):
                    lines.append(f"{pad}{_dump_yaml_scalar(str(key))}: {{}}")
                elif isinstance(child, list):
                    lines.append(f"{pad}{_dump_yaml_scalar(str(key))}: []")
                else:
                    lines.append(f"{pad}{_dump_yaml_scalar(str(key))}: {_dump_yaml_scalar(child)}")
        elif isinstance(item, list):
            for child in item:
                if isinstance(child, dict) and child:
                    first = sorted(child, key=str)[0]
                    rest = {k: v for k, v in child.items() if k != first}
                    first_val = child[first]
                    if isinstance(first_val, (dict, list)) and first_val:
                        lines.append(f"{pad}- {_dump_yaml_scalar(str(first))}:")
                        _write(first_val, indent + 4)
                        if rest:
                            _write(rest, indent + 2)
                    elif isinstance(first_val, dict):
                        lines.append(f"{pad}- {_dump_yaml_scalar(str(first))}: {{}}")
                        if rest:
                            _write(rest, indent + 2)
                    elif isinstance(first_val, list):
                        lines.append(f"{pad}- {_dump_yaml_scalar(str(first))}: []")
                        if rest:
                            _write(rest, indent + 2)
                    else:
                        lines.append(
                            f"{pad}- {_dump_yaml_scalar(str(first))}: {_dump_yaml_scalar(first_val)}"
                        )
                        if rest:
                            _write(rest, indent + 2)
                elif isinstance(child, dict):
                    lines.append(f"{pad}- {{}}")
                elif isinstance(child, list) and child:
                    lines.append(f"{pad}- ")
                    _write(child, indent + 2)
                elif isinstance(child, list):
                    lines.append(f"{pad}- []")
                else:
                    lines.append(f"{pad}- {_dump_yaml_scalar(child)}")
        else:
            lines.append(f"{pad}{_dump_yaml_scalar(item)}")

    _write(value, 0)
    return "\n".join(lines) + "\n"


def manifest_to_yaml_bytes(manifest: SolverBundleManifest) -> bytes:
    return _dump_canonical_yaml(manifest.to_dict()).encode("utf-8")


def receipt_from_frozen(data: Mapping[str, Any]) -> ValidationReceipt:
    return _construct(
        ValidationReceipt,
        schema_id=data["schema"],
        schema_version=data["schema_version"],
        validator_id=data["validator"]["id"],
        validator_version=data["validator"]["version"],
        canonical_algorithm_id=data["canonical_algorithm"]["id"],
        canonical_algorithm_version=data["canonical_algorithm"]["version"],
        dependencies=_frozen_mapping(data["dependencies"]),
        resources=_frozen_mapping(data["resources"]),
        finance_snapshot=_frozen_mapping(data["finance_snapshot"]),
        planning=_frozen_mapping(data["planning"]),
        system_equations=_frozen_mapping(data["system_equations"]),
        diagnostics=tuple(data.get("diagnostics") or ()),
    )


def artifact_from_frozen(data: Mapping[str, Any]) -> ValidatedAssemblyArtifact:
    return ValidatedAssemblyArtifact(
        canonical_text=data["canonical_text"],
        receipt=receipt_from_frozen(data["receipt"]),
    )


def _materialized_series_from_frozen(entry: Mapping[str, Any]) -> MaterializedSeries:
    return _construct(
        MaterializedSeries,
        device=entry["device"],
        interface=entry["interface"],
        mode=entry["mode"],
        resolution=entry["resolution"],
        point_count=entry["point_count"],
        values=tuple(entry["values"]),
        source=MappingProxyType(dict(entry["source"])),
    )


def _predicted_series_from_prediction_payload(
    prediction_payload: Mapping[str, Any],
    *,
    resolution: str | None = None,
) -> tuple[MaterializedSeries, ...]:
    out: list[MaterializedSeries] = []
    for pred in prediction_payload["predictions"]:
        values = tuple(pred["values"])
        pred_res = str(pred.get("resolution") or resolution or "")
        out.append(
            _construct(
                MaterializedSeries,
                device=pred["instance"],
                interface=pred["interface"],
                mode="data_predict",
                resolution=pred_res,
                point_count=len(values),
                values=values,
                source=MappingProxyType(
                    {
                        "kind": "data_predict",
                        "object_id": str(pred.get("history_object_id") or ""),
                    }
                ),
            )
        )
    return tuple(out)


def safe_work_in_subpath(work_in: Path, rel_path: str, name: str = "path") -> Path:
    rel = check_relative_path(rel_path, name)
    parts = PurePosixPath(rel).parts
    if not parts or any(part in ("", ".", "..") for part in parts):
        raise StageIOError(f"{name} escapes stage directory {work_in}: {rel_path!r}")
    return work_in / rel


class _LazyObjectBytesMapping(Mapping[str, bytes]):
    __slots__ = ("_object_ids", "_id_set", "_read_object", "_cache")

    def __init__(
        self,
        object_ids: Sequence[str] | Mapping[str, Any],
        read_object: Callable[[str], bytes],
    ) -> None:
        self._object_ids = tuple(str(oid) for oid in object_ids)
        self._id_set = frozenset(self._object_ids)
        self._read_object = read_object
        self._cache: dict[str, bytes] = {}

    def __getitem__(self, key: str) -> bytes:
        oid = str(key)
        if oid not in self._id_set:
            raise KeyError(oid)
        if oid not in self._cache:
            self._cache[oid] = self._read_object(oid)
        return self._cache[oid]

    def __contains__(self, key: object) -> bool:
        return isinstance(key, str) and key in self._id_set

    def __iter__(self) -> Iterator[str]:
        return iter(self._object_ids)

    def __len__(self) -> int:
        return len(self._object_ids)


def materialize_non_predictive_series(
    artifact: ValidatedAssemblyArtifact,
    resources: Mapping[str, bytes],
    *,
    operation_years: int,
) -> MaterializedSet:
    doc = json.loads(artifact.canonical_text)
    baseline_data = doc["project_baseline"]
    resolution = baseline_data["resolution"]
    point_count = horizon_point_count(resolution, baseline_data["start_year"], operation_years)
    series: list[MaterializedSeries] = []
    pending: list[Mapping[str, object]] = []
    devices = doc.get("devices") or {}
    for device_id in sorted(devices):
        bindings = devices[device_id].get("predefined_interfaces") or {}
        for interface_id in sorted(bindings):
            binding = bindings[interface_id]
            mode = binding["mode"]
            if mode == "constant":
                series.append(
                    MaterializedSeries(
                        device=device_id,
                        interface=interface_id,
                        mode=mode,
                        resolution=resolution,
                        point_count=point_count,
                        values=tuple([float(binding["value"])] * point_count),
                        source=MappingProxyType({"kind": "constant"}),
                    )
                )
            elif mode == "data_repeat":
                object_id = str(binding["content"]["object_id"])
                if object_id not in resources:
                    raise ValueError(
                        f"固定资源缺失（必要输入不完整）: {device_id!r} x {interface_id!r} x object {object_id!r}"
                    )
                base_vals = _project_csv_bytes(resources[object_id], interface_id)
                repeats = (point_count + len(base_vals) - 1) // len(base_vals)
                values = (base_vals * repeats)[:point_count]
                series.append(
                    MaterializedSeries(
                        device=device_id,
                        interface=interface_id,
                        mode=mode,
                        resolution=resolution,
                        point_count=point_count,
                        values=values,
                        source=MappingProxyType({"kind": "data_repeat", "object_id": object_id}),
                    )
                )
            elif mode == "data_full":
                object_id = str(binding["content"]["object_id"])
                if object_id not in resources:
                    raise ValueError(
                        f"固定资源缺失（必要输入不完整）: {device_id!r} x {interface_id!r} x object {object_id!r}"
                    )
                values = _project_csv_bytes(resources[object_id], interface_id)
                series.append(
                    MaterializedSeries(
                        device=device_id,
                        interface=interface_id,
                        mode=mode,
                        resolution=resolution,
                        point_count=point_count,
                        values=values,
                        source=MappingProxyType({"kind": "data_full", "object_id": object_id}),
                    )
                )
            elif mode == "data_predict":
                object_id = str(binding["content"]["object_id"])
                if object_id not in resources:
                    raise ValueError(
                        f"固定资源缺失（必要输入不完整）: {device_id!r} x {interface_id!r} x object {object_id!r}"
                    )
                pending.append(
                    MappingProxyType(
                        {
                            "device": device_id,
                            "interface": interface_id,
                            "target_type": binding["target_type"],
                            "object_id": object_id,
                        }
                    )
                )
    return MaterializedSet(
        operation_years=operation_years,
        series=tuple(series),
        pending_predict=tuple(pending),
    )


def complete_materialized(
    base: MaterializedSet, predicted: Sequence[MaterializedSeries]
) -> MaterializedSet:
    return MaterializedSet(
        operation_years=base.operation_years,
        series=tuple(base.series) + tuple(predicted),
        pending_predict=(),
        prices=base.prices,
    )


def materialize_price_series_from_objects(
    artifact: ValidatedAssemblyArtifact,
    finance: EffectiveFinanceConfig,
    read_object: Callable[[str], bytes],
    *,
    operation_years: int,
) -> tuple[MaterializedPriceSeries, ...]:
    doc = json.loads(artifact.canonical_text)
    baseline = doc["project_baseline"]
    wanted: list[str] = []
    for binding_id in sorted(doc.get("tariff_bindings") or {}):
        price_id = (doc["tariff_bindings"][binding_id] or {}).get("price")
        price = (finance.energy_prices or {}).get(price_id)
        if (
            price is not None
            and price.kind in ("time_series", "monthly_daily")
            and price_id not in wanted
        ):
            wanted.append(price_id)
    if not wanted:
        return ()

    decoded: dict[str, tuple[float, ...]] = {}

    def read_oid(oid: str) -> tuple[float, ...]:
        if oid not in decoded:
            decoded[oid] = read_trusted_price_values(read_object(oid))
        return decoded[oid]

    out: list[MaterializedPriceSeries] = []
    for price_id in wanted:
        price = finance.energy_prices[price_id]
        if price.kind == "time_series":
            assert price.ref is not None and price.series_meta is not None
            values = read_oid(price.ref)
            meta = price.series_meta
            source: dict[str, Any] = {"kind": "price_series", "object_id": price.ref}
        else:
            assert price.months is not None
            month_sources = price.months
            curves = {
                month: read_oid(month_sources[str(month)].ref)
                for month in range(1, 13)
            }
            values = expand_monthly_daily_prices(
                curves,
                resolution=baseline["resolution"],
                start_year=baseline["start_year"],
                operation_years=operation_years,
            )
            meta = month_sources["1"].series_meta
            source = {
                "kind": "monthly_daily",
                "months": {str(month): month_sources[str(month)].ref for month in range(1, 13)},
            }
        out.append(
            MaterializedPriceSeries(
                price_id=price_id,
                point_count=len(values),
                resolution=meta.resolution,
                unit=meta.unit,
                values=values,
                source=MappingProxyType(source),
            )
        )
    return tuple(out)


def materialized_from_frozen_series_inputs(
    frozen_inputs: Mapping[str, Any],
    *,
    work_in: Path,
    artifact: ValidatedAssemblyArtifact,
    finance: EffectiveFinanceConfig,
    operation_years: int,
    prediction_payload: Mapping[str, Any] | None = None,
    resolution: str | None = None,
) -> MaterializedSet:
    raw_fixed = frozen_inputs.get("fixed_resources")
    if raw_fixed is None:
        raw_fixed = {}
    if not isinstance(raw_fixed, Mapping):
        raise TypeError("frozen_series_inputs.fixed_resources must be a mapping")

    object_paths: dict[str, Path] = {
        str(object_id): safe_work_in_subpath(
            work_in,
            rel_path,
            f"frozen_series_inputs.fixed_resources[{object_id!r}]",
        )
        for object_id, rel_path in raw_fixed.items()
    }

    def read_object(object_id: str) -> bytes:
        oid = str(object_id)
        if oid not in object_paths:
            raise ValueError(f"固定资源缺失（必要输入不完整）: object {oid!r}")
        return object_paths[oid].read_bytes()

    lazy_resources = _LazyObjectBytesMapping(object_paths, read_object)
    base_materialized = materialize_non_predictive_series(
        artifact,
        lazy_resources,
        operation_years=operation_years,
    )
    prices = materialize_price_series_from_objects(
        artifact,
        finance,
        read_object,
        operation_years=operation_years,
    )
    if prices:
        base_materialized = MaterializedSet(
            operation_years=base_materialized.operation_years,
            series=base_materialized.series,
            pending_predict=base_materialized.pending_predict,
            prices=prices,
        )

    if prediction_payload is not None:
        predicted_series = _predicted_series_from_prediction_payload(
            prediction_payload, resolution=resolution
        )
        return complete_materialized(base_materialized, predicted_series)

    raw_predicted = frozen_inputs.get("predicted_series") or ()
    if raw_predicted:
        predicted_series = tuple(_materialized_series_from_frozen(entry) for entry in raw_predicted)
        return complete_materialized(base_materialized, predicted_series)

    return base_materialized


def materialized_from_frozen(
    data: Mapping[str, Any],
    *,
    prediction_payload: Mapping[str, Any] | None = None,
    resolution: str | None = None,
) -> MaterializedSet:
    series = [_materialized_series_from_frozen(entry) for entry in data.get("series", ())]
    pending = tuple(MappingProxyType(dict(entry)) for entry in data.get("pending_predict", ()))
    if prediction_payload is not None:
        series.extend(
            _predicted_series_from_prediction_payload(prediction_payload, resolution=resolution)
        )
        pending = ()
    prices = tuple(
        _construct(
            MaterializedPriceSeries,
            price_id=entry["price_id"],
            point_count=entry["point_count"],
            resolution=entry["resolution"],
            unit=entry["unit"],
            values=tuple(entry["values"]),
            source=MappingProxyType(dict(entry["source"])),
        )
        for entry in data.get("prices", ())
    )
    return _construct(
        MaterializedSet,
        operation_years=data["operation_years"],
        series=tuple(series),
        pending_predict=pending,
        prices=prices,
    )


__all__ = [
    "CHUNK_BYTES",
    "PRIMAL_SOLUTION_OUTPUT_PATH",
    "SOLVER_BUNDLE_MPS_CONTRACT",
    "SOLVER_BUNDLE_SCHEMA",
    "SOLVER_BUNDLE_VERSION",
    "CalculationConfig",
    "Content",
    "FileContent",
    "GeneratedContent",
    "MaterializedPriceSeries",
    "MaterializedSeries",
    "MaterializedSet",
    "MemoryContent",
    "SolverBundle",
    "SolverBundleManifest",
    "StopProbe",
    "artifact_from_frozen",
    "complete_materialized",
    "effective_finance_from_frozen",
    "manifest_to_yaml_bytes",
    "materialize_non_predictive_series",
    "materialize_price_series_from_objects",
    "materialized_from_frozen",
    "materialized_from_frozen_series_inputs",
    "project_csv_column",
    "read_stop_reason",
    "receipt_from_frozen",
    "safe_work_in_subpath",
    "stream_content_to_file",
    "text_lines",
    "thaw_json_value",
]
