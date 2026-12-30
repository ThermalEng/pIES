"""Shared read-only flat-JSON input views for official forward financial evaluators.

Consumes the normalized `/work/in/request.json` + flat numeric `series/*.csv`
emitted by `backend/iesplan/computation/stage_inputs.py`.
Contains ZERO unit parsers, ZERO calendar/month algorithms, ZERO YAML parsers,
and ZERO dependency-graph builders.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any


def _check_relative_path(raw: object, field_name: str) -> str:
    if not isinstance(raw, str) or not raw.strip() or "\\" in raw:
        raise ValueError(f"{field_name} must be a safe relative POSIX path: {raw!r}")
    p = PurePosixPath(raw)
    if p.is_absolute() or any(part in ("", ".", "..") for part in p.parts):
        raise ValueError(f"{field_name} must not escape workspace: {raw!r}")
    return p.as_posix()


def read_numeric_csv(path: Path) -> list[float]:
    """Read a flat single-column numeric CSV (`value\\n...`) emitted by backend."""
    lines = path.read_text(encoding="utf-8").splitlines()
    return [float(line.strip()) for line in lines[1:] if line.strip()]


class UnitTable:
    """O(1) lookup over backend-resolved `unit_conversions` metadata."""

    __slots__ = ("_table",)

    def __init__(self, table: Mapping[str, Mapping[str, Any]]) -> None:
        self._table = table

    def has_unit(self, unit: str) -> bool:
        return unit in self._table

    def _spec(self, unit: str) -> Mapping[str, Any]:
        spec = self._table.get(unit)
        if spec is None:
            raise KeyError(f"normalized stage input missing unit_conversions[{unit!r}]")
        return spec

    def to_internal(self, value: float, unit: str) -> float:
        spec = self._spec(unit)
        return float(value) * float(spec["to_si"]) + float(spec.get("offset", 0.0))

    def to_internal_series(self, values: Sequence[float], unit: str) -> list[float]:
        """Convert a numeric sequence to SI with bit-exact scalar formula and O(1) spec lookup."""
        spec = self._spec(unit)
        scale = float(spec["to_si"])
        offset = float(spec.get("offset", 0.0))
        if offset == 0.0:
            return [float(v) * scale + 0.0 for v in values]
        return [float(v) * scale + offset for v in values]

    def unit_cost_to_internal(self, value: float, unit: str) -> float:
        spec = self._spec(unit)
        return float(value) * float(spec["to_si"])

    def from_internal(self, value: float, unit: str) -> float:
        spec = self._spec(unit)
        return float(value) * float(spec["from_si_scale"]) + float(spec.get("from_si_offset", 0.0))


def expand_amount_period(
    period: Any,
    current_axis: str = "scalar",
    current_period: int = 0,
) -> tuple[str, tuple[int, ...]]:
    """Expand a serialized AmountPeriod dict/view into `(axis, tuple[int, ...])`."""
    p = period._raw if isinstance(period, _AttrDict) else period
    if p is None:
        return "scalar", (0,)
    kind = p["kind"]
    if kind == "scalar":
        return "scalar", (0,)
    if kind == "current":
        return current_axis, (current_period,)
    if kind == "financial_year":
        return "financial_year", (int(p["year"]),)
    if kind == "tax_month":
        return "tax_month", (int(p["month"]),)
    if kind == "year_months":
        year = current_period if p["year"] == "current" else int(p["year"])
        return "tax_month", tuple(range(12 * (year - 1) + 1, 12 * year + 1))
    return str(p["axis"]), tuple(range(int(p["first"]), int(p["last"]) + 1))


@dataclass(frozen=True, slots=True)
class MoneyView:
    value: Any
    unit: str

    def to_dict(self) -> dict[str, Any]:
        return {"value": str(self.value), "unit": self.unit}


@dataclass(frozen=True, slots=True)
class TimePointView:
    kind: str
    year: int | None = None
    month: int | None = None

    @property
    def axis(self) -> str:
        return self.kind

    @property
    def period(self) -> int:
        return int(self.year) if self.kind == "financial_year" else int(self.month)  # type: ignore[arg-type]

    def to_dict(self) -> dict[str, Any]:
        return {"kind": self.kind, "year" if self.kind == "financial_year" else "month": self.period}


@dataclass(frozen=True, slots=True)
class _AttrDict:
    """Thin recursive dot-access view over a normalized JSON object."""

    _raw: Mapping[str, Any]

    def __getattr__(self, name: str) -> Any:
        if name.startswith("_"):
            raise AttributeError(name)
        raw = self._raw
        if name == "axis" and raw.get("kind") in ("financial_year", "tax_month") and "axis" not in raw:
            return raw["kind"]
        if name == "period" and raw.get("kind") in ("financial_year", "tax_month") and "period" not in raw:
            return int(raw["year"]) if raw["kind"] == "financial_year" else int(raw["month"])
        if name in raw:
            return _wrap(raw[name])
        if name in ("refunds", "opening_losses", "terms", "payments"):
            return ()
        if name in (
            "base_pool",
            "base_from",
            "tax_category",
            "credit_pool",
            "item_id",
            "interface_id",
            "unit_ref",
            "measure",
            "period",
        ):
            return None
        raise AttributeError(f"{name!r} not in {sorted(raw.keys())}")

    def get(self, key: str, default: Any = None) -> Any:
        return _wrap(self._raw[key]) if key in self._raw else default

    def keys(self) -> Any:
        return self._raw.keys()

    def values(self) -> list[Any]:
        return [_wrap(v) for v in self._raw.values()]

    def items(self) -> list[tuple[str, Any]]:
        return [(str(k), _wrap(v)) for k, v in self._raw.items()]

    def __getitem__(self, key: str) -> Any:
        return _wrap(self._raw[key])

    def __contains__(self, key: object) -> bool:
        return key in self._raw

    def __eq__(self, other: object) -> bool:
        if isinstance(other, _AttrDict):
            return dict(self._raw) == dict(other._raw)
        if isinstance(other, TimePointView):
            return (
                self._raw.get("kind") == other.kind
                and (
                    self._raw.get("year") == other.year
                    if other.kind == "financial_year"
                    else self._raw.get("month") == other.month
                )
            )
        return NotImplemented

    def to_dict(self) -> dict[str, Any]:
        return dict(self._raw)


def _wrap(value: Any) -> Any:
    if isinstance(value, Mapping):
        if set(value.keys()) == {"value", "unit"} and isinstance(value.get("unit"), str):
            return MoneyView(value=value["value"], unit=value["unit"])
        return _AttrDict(value)
    if isinstance(value, list):
        return tuple(_wrap(v) for v in value)
    return value


def _wrap_map(mapping: Mapping[str, Any] | None) -> dict[str, Any]:
    return {str(k): _wrap(v) for k, v in (mapping or {}).items()}


@dataclass(frozen=True, slots=True)
class FinanceView:
    currency: str
    price_basis: str
    base_year: int
    profile_id: str
    credit_pools: dict[str, Any]
    tax_categories: dict[str, Any]
    surtaxes: dict[str, Any]
    income_tax: Any
    net_cashflows: dict[str, Any]
    amounts: dict[str, Any]
    cash_movements: dict[str, Any]
    assets: dict[str, Any]


def build_finance_view(raw: Mapping[str, Any]) -> FinanceView:
    currency = str(raw.get("currency") or "")
    price_basis = str(raw.get("price_basis") or "")
    base_year = int(raw["base_year"])
    profile_id = str(raw.get("profile_id") or "")
    cit_raw = raw.get("income_tax") or {
        "enabled": False,
        "rate": {"value": "0", "unit": "1"},
        "loss_carryforward_years": 0,
        "opening_losses": [],
    }
    return FinanceView(
        currency=currency,
        price_basis=price_basis,
        base_year=base_year,
        profile_id=profile_id,
        credit_pools=_wrap_map(raw.get("credit_pools")),
        tax_categories=_wrap_map(raw.get("tax_categories")),
        surtaxes=_wrap_map(raw.get("surtaxes")),
        income_tax=_wrap(cit_raw),
        net_cashflows=_wrap_map(raw.get("net_cashflows")),
        amounts=_wrap_map(raw.get("amounts")),
        cash_movements=_wrap_map(raw.get("cash_movements")),
        assets=_wrap_map(raw.get("assets")),
    )


@dataclass(frozen=True, slots=True)
class BaselineFactView:
    unit: str
    axis: str
    values: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class ComparisonView:
    mode: str = "absolute"
    baseline_source: Mapping[str, Any] = field(default_factory=dict)
    comparability: Mapping[str, Any] | None = None
    facts: dict[str, Any] = field(default_factory=dict)
    baseline_net_flows: tuple[str, ...] | None = None
    _raw: Mapping[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return dict(self._raw) if self._raw else {"mode": self.mode}


@dataclass(frozen=True, slots=True)
class EvaluationView:
    evaluation_years: int
    construction_period: int
    operation_years: int
    discount_rate: float
    construction_payments: tuple[Any, ...]
    comparison: ComparisonView


def build_evaluation_view(raw: Mapping[str, Any]) -> EvaluationView:
    comp_raw = raw.get("comparison") or {"mode": "absolute"}
    bnf = comp_raw.get("baseline_net_flows")
    facts = {
        str(alias): BaselineFactView(
            unit=str(fact["unit"]),
            axis=str(fact["axis"]),
            values=tuple(str(v) for v in fact["values"]),
        )
        for alias, fact in (comp_raw.get("facts") or {}).items()
    }
    comp = ComparisonView(
        mode=str(comp_raw.get("mode", "absolute")),
        baseline_source=dict(comp_raw.get("baseline_source") or {}),
        comparability=dict(comp_raw["comparability"]) if comp_raw.get("comparability") else None,
        facts=facts,
        baseline_net_flows=tuple(str(v) for v in bnf) if bnf is not None else None,
        _raw=dict(comp_raw),
    )
    return EvaluationView(
        evaluation_years=int(raw["evaluation_years"]),
        construction_period=int(raw["construction_period"]),
        operation_years=int(raw["operation_years"]),
        discount_rate=float(raw["discount_rate"]),
        construction_payments=tuple(_wrap(p) for p in raw.get("construction_payments") or ()),
        comparison=comp,
    )


def load_series_from_manifest(
    series_manifest: Mapping[str, Any] | None,
    *,
    units: UnitTable,
    device_models: Mapping[str, Any],
    work_in: Path | None = None,
) -> tuple[dict[str, list[float]], dict[tuple[str, str], list[float]]]:
    """Load materialized price and predefined device series in SI units."""
    prices_si: dict[str, list[float]] = {}
    devices_si: dict[tuple[str, str], list[float]] = {}
    if not series_manifest:
        return prices_si, devices_si

    for entry in series_manifest.get("prices") or ():
        pid = str(entry["price_id"])
        unit = str(entry["unit"])
        if "values" in entry and entry["values"] is not None:
            vals: Sequence[float] = entry["values"]
        else:
            if work_in is None:
                raise ValueError(f"work_in required to read price series file for {pid!r}")
            rel = _check_relative_path(entry["file"], "series_manifest.prices.file")
            vals = read_numeric_csv(work_in / rel)
        prices_si[pid] = units.to_internal_series(vals, unit)

    for entry in series_manifest.get("devices") or ():
        inst = str(entry["device"])
        iface = str(entry["interface"])
        unit = str(entry.get("unit") or "")
        if not unit:
            unit = str(device_models[inst]["interfaces"][iface]["unit"])
        if "values" in entry and entry["values"] is not None:
            vals = entry["values"]
        else:
            if work_in is None:
                raise ValueError(f"work_in required to read device series file for {inst}.{iface}")
            rel = _check_relative_path(entry["file"], "series_manifest.devices.file")
            vals = read_numeric_csv(work_in / rel)
        devices_si[(inst, iface)] = units.to_internal_series(vals, unit)

    return prices_si, devices_si


def parse_artifact_doc(artifact: Mapping[str, Any]) -> Mapping[str, Any]:
    if "canonical_text" in artifact:
        return json.loads(str(artifact["canonical_text"]))
    return artifact
