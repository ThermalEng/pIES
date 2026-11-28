"""Universal variable_map (input/parameters.json + streaming input/parameters.jsonl)."""

from __future__ import annotations

import json
import math
import re
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, NoReturn

from pies_sdk.contracts import check_finite_json, check_relative_path, read_json_file, write_json_file
from pies_sdk.errors import StageIOError

VARIABLE_MAP_SCHEMA = "ies.variable-map"
VARIABLE_MAP_VERSION = "1.0.0"
VARIABLE_MAP_HEADER_FILENAME = "parameters.json"
VARIABLE_MAP_RECORDS_PATH = "input/parameters.jsonl"

VARIABLE_MAP_RECORD_TAGS = (
    "column_names",
    "row_names",
    "epigraph",
    "epigraph_flows",
    "epigraph_end",
    "expression",
    "terms",
    "expression_end",
    "units",
    "component",
    "facts",
    "series",
    "positions",
    "series_end",
    "sources",
    "source_group",
    "targets",
    "indices",
    "source_group_end",
)

_HEADER_SCHEMA_PATH = Path(__file__).parent / "schema" / "variable-map-header-1.0.0.schema.json"
_PROVIDER_REF_RE = re.compile(r"^[A-Za-z0-9_-]+(\.[A-Za-z0-9_-]+)*@[0-9]+\.[0-9]+\.[0-9]+$")
_PRECISIONS = frozenset(("low", "medium", "high"))
_HEADER_REQUIRED_KEYS = frozenset(
    (
        "schema",
        "schema_version",
        "assembly",
        "generator",
        "records",
        "column_count",
        "objective_offset",
        "objective_scale",
        "objective_unit",
        "outputs",
        "precision",
        "seed",
    )
)


def load_variable_map_header_schema() -> dict[str, Any]:
    """Load the bundled Draft 2020-12 JSON Schema for ies.variable-map header."""
    return json.loads(_HEADER_SCHEMA_PATH.read_text(encoding="utf-8"))


def _reject_json_constant(token: str) -> NoReturn:
    raise StageIOError(f"Non-finite JSON constant in variable_map: {token!r}")


def _require_non_bool_int(value: object, name: str, *, minimum: int | None = None) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise StageIOError(f"{name} must be an integer, got {value!r}")
    if minimum is not None and value < minimum:
        raise StageIOError(f"{name} must be >= {minimum}, got {value!r}")
    return value


def _require_finite_number(value: object, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise StageIOError(f"{name} must be a finite number, got {value!r}")
    result = float(value)
    if not math.isfinite(result):
        raise StageIOError(f"{name} forbids non-finite numeric value: {value!r}")
    return result


def _require_nonzero_finite_scale(value: object, name: str) -> float:
    scale = _require_finite_number(value, name)
    if scale == 0.0:
        raise StageIOError(f"{name} must be non-zero, got {value!r}")
    return scale


def apply_linear_conversion(raw_value: float, *, scale: float, offset: float = 0.0) -> float:
    """Apply explicit affine unit conversion: business_value = scale * raw_value + offset."""
    raw = _require_finite_number(raw_value, "raw_value")
    sc = _require_nonzero_finite_scale(scale, "scale")
    off = _require_finite_number(offset, "offset")
    converted = sc * raw + off
    if not math.isfinite(converted):
        raise StageIOError("Linear unit conversion produced non-finite value")
    return converted


@dataclass(frozen=True, slots=True)
class VariableMapHeader:
    """Metadata header (input/parameters.json) for universal variable_map.

    Linear objective conversion semantics:
    ``business_objective = objective_scale * raw_objective + objective_offset``.
    """

    assembly: Mapping[str, Any]
    generator: str
    column_count: int
    objective_offset: float
    objective_unit: str
    outputs: tuple[str, ...]
    precision: str
    seed: int | None
    objective_scale: float = 1.0
    records: str = VARIABLE_MAP_RECORDS_PATH
    schema: str = VARIABLE_MAP_SCHEMA
    schema_version: str = VARIABLE_MAP_VERSION
    extensions: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.schema != VARIABLE_MAP_SCHEMA:
            raise StageIOError(f"Invalid variable_map schema: {self.schema!r}")
        if self.schema_version != VARIABLE_MAP_VERSION:
            raise StageIOError(f"Invalid variable_map schema_version: {self.schema_version!r}")
        if not isinstance(self.assembly, Mapping):
            raise StageIOError("variable_map 'assembly' must be a JSON object")
        asm_keys = set(self.assembly)
        if asm_keys != {"id", "schema_version"}:
            raise StageIOError(
                "variable_map.assembly must have exact keys ['id', 'schema_version'], "
                f"got {sorted(asm_keys)!r}"
            )
        asm_id = self.assembly["id"]
        if asm_id is not None and (not isinstance(asm_id, str) or not asm_id):
            raise StageIOError("variable_map.assembly.id must be a non-empty string or null")
        asm_ver = self.assembly["schema_version"]
        if not isinstance(asm_ver, str) or not asm_ver:
            raise StageIOError("variable_map.assembly.schema_version must be a non-empty string")
        object.__setattr__(self, "assembly", {"id": asm_id, "schema_version": asm_ver})

        if not isinstance(self.generator, str) or not _PROVIDER_REF_RE.fullmatch(self.generator):
            raise StageIOError(
                f"variable_map.generator must match '<id>@<semver>', got {self.generator!r}"
            )
        check_relative_path(self.records, "variable_map.records")
        _require_non_bool_int(self.column_count, "variable_map.column_count", minimum=0)
        offset = _require_finite_number(self.objective_offset, "variable_map.objective_offset")
        scale = _require_nonzero_finite_scale(self.objective_scale, "variable_map.objective_scale")
        object.__setattr__(self, "objective_offset", offset)
        object.__setattr__(self, "objective_scale", scale)
        if not isinstance(self.objective_unit, str) or not self.objective_unit:
            raise StageIOError("variable_map requires non-empty 'objective_unit'")

        if (
            isinstance(self.outputs, str)
            or not isinstance(self.outputs, (list, tuple))
            or not self.outputs
        ):
            raise StageIOError("variable_map requires non-empty 'outputs' list")
        norm_outputs: list[str] = []
        for idx, item in enumerate(self.outputs):
            if not isinstance(item, str) or not item:
                raise StageIOError(f"variable_map.outputs[{idx}] must be a non-empty string")
            norm_outputs.append(item)
        object.__setattr__(self, "outputs", tuple(norm_outputs))

        if self.precision not in _PRECISIONS:
            raise StageIOError(f"Invalid variable_map.precision: {self.precision!r}")
        if self.seed is not None:
            _require_non_bool_int(self.seed, "variable_map.seed")

        if not isinstance(self.extensions, Mapping):
            raise StageIOError("variable_map.extensions must be a JSON object")
        check_finite_json(self.extensions, "variable_map.extensions")
        object.__setattr__(self, "extensions", dict(self.extensions))

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "schema": self.schema,
            "schema_version": self.schema_version,
            "assembly": dict(self.assembly),
            "generator": self.generator,
            "records": self.records,
            "column_count": self.column_count,
            "objective_offset": self.objective_offset,
            "objective_scale": self.objective_scale,
            "objective_unit": self.objective_unit,
            "outputs": list(self.outputs),
            "precision": self.precision,
            "seed": self.seed,
        }
        if self.extensions:
            out["extensions"] = dict(self.extensions)
        return out

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> VariableMapHeader:
        if not isinstance(data, Mapping):
            raise StageIOError("variable_map header must be a JSON object")
        missing = sorted(k for k in _HEADER_REQUIRED_KEYS if k not in data)
        if missing:
            raise StageIOError(f"variable_map header missing required fields: {missing!r}")
        return cls(
            schema=data["schema"],
            schema_version=data["schema_version"],
            assembly=data["assembly"],
            generator=data["generator"],
            records=data["records"],
            column_count=data["column_count"],
            objective_offset=data["objective_offset"],
            objective_scale=data["objective_scale"],
            objective_unit=data["objective_unit"],
            outputs=data["outputs"],
            precision=data["precision"],
            seed=data["seed"],
            extensions=data.get("extensions", {}),
        )


def _validate_record_shape(record: Any) -> list[Any]:
    if not isinstance(record, (list, tuple)) or not record:
        raise StageIOError("variable_map record must be a non-empty JSON array")
    tag = record[0]
    if not isinstance(tag, str) or tag not in VARIABLE_MAP_RECORD_TAGS:
        raise StageIOError(f"Unknown variable_map record tag: {tag!r}")
    return list(record)


class VariableMapWriter:
    """Streaming NDJSON writer for variable_map (input/parameters.jsonl)."""

    def __init__(
        self,
        path: Path,
        *,
        column_count: int | None = None,
        truncate: bool = True,
    ) -> None:
        del column_count
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        mode = "w" if truncate else "a"
        self._handle = self.path.open(mode, encoding="utf-8", newline="\n")
        self._closed = False

    def write_record(self, record: Sequence[Any]) -> None:
        if self._closed:
            raise StageIOError("Cannot write to closed VariableMapWriter")
        validated = _validate_record_shape(record)
        try:
            line = json.dumps(
                validated, ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(",", ":")
            )
        except ValueError as exc:
            raise StageIOError(f"variable_map record contains invalid value: {exc}") from exc
        self._handle.write(line + "\n")

    def write_records(self, records: Iterable[Sequence[Any]]) -> None:
        for record in records:
            self.write_record(record)

    def close(self) -> None:
        if not self._closed:
            self._closed = True
            try:
                self._handle.flush()
            finally:
                self._handle.close()

    def __enter__(self) -> VariableMapWriter:
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        self.close()


def iter_variable_map_records(
    path: Path,
    *,
    column_count: int | None = None,
) -> Iterator[list[Any]]:
    """Stream variable_map NDJSON records (input/parameters.jsonl)."""
    del column_count
    target = Path(path)
    if not target.is_file():
        raise StageIOError(f"variable_map records file does not exist: {target}")
    with target.open("r", encoding="utf-8") as handle:
        for lineno, raw_line in enumerate(handle, start=1):
            stripped = raw_line.strip()
            if not stripped:
                continue
            try:
                parsed = json.loads(stripped, parse_constant=_reject_json_constant)
            except json.JSONDecodeError as exc:
                raise StageIOError(f"Malformed JSON in {target}:{lineno}: {exc}") from exc
            yield _validate_record_shape(parsed)


def read_variable_map_header(path: Path) -> VariableMapHeader:
    """Read and validate input/parameters.json metadata header."""
    return VariableMapHeader.from_dict(read_json_file(Path(path)))


def write_variable_map_header(
    path: Path,
    header: VariableMapHeader | Mapping[str, Any],
) -> Path:
    """Validate and write input/parameters.json metadata header."""
    model = header if isinstance(header, VariableMapHeader) else VariableMapHeader.from_dict(header)
    return write_json_file(Path(path), model.to_dict())


def read_variable_map(bundle_dir: Path) -> tuple[VariableMapHeader, list[list[Any]]]:
    """Read canonical variable_map header (input/parameters.json) and declared records."""
    root = Path(bundle_dir).resolve()
    header_path = root / "input" / VARIABLE_MAP_HEADER_FILENAME
    header = read_variable_map_header(header_path)
    records_path = (root / header.records).resolve()
    if records_path != root and root not in records_path.parents:
        raise StageIOError(f"variable_map.records escapes bundle directory: {header.records!r}")
    records = list(iter_variable_map_records(records_path, column_count=header.column_count))
    return header, records


def write_variable_map(
    bundle_dir: Path,
    header: VariableMapHeader | Mapping[str, Any],
    records: Iterable[Sequence[Any]],
) -> tuple[Path, Path]:
    """Write variable_map header (input/parameters.json) and stream NDJSON records."""
    root = Path(bundle_dir).resolve()
    model = header if isinstance(header, VariableMapHeader) else VariableMapHeader.from_dict(header)
    header_path = write_variable_map_header(root / "input" / VARIABLE_MAP_HEADER_FILENAME, model)
    records_path = (root / model.records).resolve()
    if records_path != root and root not in records_path.parents:
        raise StageIOError(f"variable_map.records escapes bundle directory: {model.records!r}")
    with VariableMapWriter(records_path, column_count=model.column_count) as writer:
        writer.write_records(records)
    return header_path, records_path
