"""Reference deterministic multi-target seasonal predictor CLI (`ies.predictor.seasonal_joint@1.0.0`)."""

from __future__ import annotations

import csv
import json
import math
import os
from collections.abc import Mapping
from pathlib import Path, PurePosixPath
from typing import Any

ALGORITHM_REF = "ies.predictor.seasonal_joint@1.0.0"


def _read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _check_relative_path(raw: object, field_name: str) -> str:
    if not isinstance(raw, str) or not raw.strip() or "\\" in raw:
        raise ValueError(f"{field_name} must be a safe relative POSIX path: {raw!r}")
    rel = PurePosixPath(raw)
    if rel.is_absolute() or any(part in ("", ".", "..") for part in rel.parts):
        raise ValueError(f"{field_name} must not escape workspace: {raw!r}")
    return rel.as_posix()


def _load_stage_parameters(work_in: Path, request: Mapping[str, Any]) -> dict[str, Any]:
    params: dict[str, Any] = {}
    if isinstance(request.get("parameters"), Mapping):
        params.update(request["parameters"])
    params_path = work_in / "parameters.json"
    if params_path.is_file():
        raw_params = _read_json(params_path)
        if isinstance(raw_params, Mapping):
            if set(raw_params.keys()) == {"parameters"} and isinstance(raw_params["parameters"], Mapping):
                params.update(raw_params["parameters"])
            else:
                params.update(raw_params)
    return params


def _read_csv_column(csv_path: Path, column_name: str) -> tuple[float, ...]:
    if not csv_path.is_file():
        raise ValueError(f"Missing history CSV file: {csv_path}")
    lines = csv_path.read_text(encoding="utf-8-sig").splitlines()
    header_idx = next(
        (idx for idx, line in enumerate(lines) if line.strip() and not line.strip().startswith("#")),
        None,
    )
    if header_idx is None:
        raise ValueError(f"Empty history CSV file: {csv_path}")
    rows = list(csv.reader(lines[header_idx:]))
    header = [cell.strip().lower() for cell in rows[0]]
    target_key = column_name.lower()
    if target_key not in header:
        raise ValueError(f"History CSV {csv_path} missing column {column_name!r}")
    col_idx = header.index(target_key)
    values: list[float] = []
    for cells in rows[1:]:
        if not any(cell.strip() for cell in cells):
            continue
        val = float(cells[col_idx].strip())
        if not math.isfinite(val):
            raise ValueError(f"Non-finite CSV value for {column_name!r}: {val!r}")
        values.append(val)
    return tuple(values)


def _extract_history(work_in: Path, target: Mapping[str, Any], interface: str) -> tuple[float, ...]:
    if "history" in target and target["history"] is not None:
        raw_hist = target["history"]
        if not isinstance(raw_hist, list) or not raw_hist:
            raise ValueError(f"Target {interface!r} inline history must be a non-empty list")
        vals = tuple(float(v) for v in raw_hist)
    else:
        csv_rel = _check_relative_path(target.get("history_csv_rel"), "targets.history_csv_rel")
        vals = _read_csv_column(work_in / csv_rel, interface)
    if not vals:
        raise ValueError(f"Empty history series for {interface!r}")
    for val in vals:
        if not math.isfinite(val):
            raise ValueError(f"Non-finite history value for {interface!r}: {val!r}")
    return vals


def predict(work_in: Path, work_out: Path) -> None:
    """Run deterministic seasonal moving-average forecast across all requested targets."""
    request = _read_json(work_in / "request.json")
    if not isinstance(request, Mapping):
        raise TypeError("predictor /work/in/request.json must be a JSON object")
    stage_params = _load_stage_parameters(work_in, request)

    point_count = int(request["point_count"])
    if point_count < 1:
        raise ValueError(f"point_count must be >= 1, got {point_count!r}")
    seed = request.get("seed")
    raw_targets = request["targets"]
    if not isinstance(raw_targets, list) or not raw_targets:
        raise ValueError("predictor request requires non-empty 'targets'")

    ordered_targets = sorted(
        raw_targets,
        key=lambda item: (str(item["instance"]), str(item["interface"])),
    )

    loaded: list[tuple[Mapping[str, Any], tuple[float, ...], float]] = []
    for target in ordered_targets:
        interface = str(target["interface"])
        history = _extract_history(work_in, target, interface)
        mean_val = round(sum(history) / len(history), 6)
        loaded.append((target, history, mean_val))

    peer_targets = [f"{item['instance']}.{item['interface']}" for item, _, _ in loaded]
    peer_means = {
        f"{item['instance']}.{item['interface']}": mean_val for item, _, mean_val in loaded
    }

    predictions: list[dict[str, Any]] = []
    artifacts: list[str] = []
    artifacts_dir = work_out / "artifacts"
    artifacts_dir.mkdir(parents=True, exist_ok=True)

    for target, history, mean_val in loaded:
        instance = str(target["instance"])
        interface = str(target["interface"])
        target_type = str(target["target_type"])
        history_object_id = str(target.get("history_object_id") or "")
        params = dict(target.get("parameters") or stage_params or {})

        season_length = int(params.get("season_length", 24))
        seasonal_weight = float(params.get("seasonal_weight", 0.7))
        smoothing_window = int(params.get("smoothing_window", 3))
        if season_length < 1:
            raise ValueError(f"season_length must be >= 1, got {season_length!r}")
        if not (0.0 <= seasonal_weight <= 1.0):
            raise ValueError(f"seasonal_weight must be within [0, 1], got {seasonal_weight!r}")
        if smoothing_window < 1:
            raise ValueError(f"smoothing_window must be >= 1, got {smoothing_window!r}")

        slots: list[float] = []
        for slot in range(season_length):
            bucket = [history[idx] for idx in range(slot, len(history), season_length)]
            slots.append(sum(bucket) / len(bucket) if bucket else mean_val)

        tail = history[-min(smoothing_window, len(history)) :]
        recent_ma = sum(tail) / len(tail)
        forecast_values = [
            round(
                seasonal_weight * slots[(len(history) + step) % season_length]
                + (1.0 - seasonal_weight) * recent_ma,
                6,
            )
            for step in range(point_count)
        ]

        joint_summary = {
            "joint_target_count": len(loaded),
            "peer_means": peer_means,
            "peer_targets": peer_targets,
        }
        learned = {
            "method": "seasonal_moving_average_joint",
            "season_length": season_length,
            "seasonal_weight": seasonal_weight,
            "smoothing_window": smoothing_window,
            "history_mean": mean_val,
            "recent_ma": round(recent_ma, 6),
            "seasonal_profile": [round(s, 6) for s in slots],
            "joint_summary": joint_summary,
        }

        artifact_rel = f"artifacts/{instance}__{interface}.json"
        artifact_bytes = json.dumps(
            {
                "schema": "ies.prediction-artifact",
                "algorithm": ALGORITHM_REF,
                "parameters": params,
                "seed": seed,
                "target": {"device": instance, "interface": interface, "target_type": target_type},
                "history": {"object_id": history_object_id, "points": len(history)},
                "learned": learned,
            },
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        (work_out / artifact_rel).write_bytes(artifact_bytes)
        artifacts.append(artifact_rel)

        receipt = {
            "target_type": target_type,
            "algorithm": ALGORITHM_REF,
            "parameters": params,
            "feature_order": ["seasonal_profile", "recent_moving_average", "joint_peers"],
            "target_order": [f"{item['instance']}.{item['interface']}" for item, _, _ in loaded],
            "training_input_refs": {"history": history_object_id},
            "training_target_refs": {interface: history_object_id},
            "covariate_refs": {},
            "seed": seed,
            "joint_summary": joint_summary,
            "output_series": {
                "device": instance,
                "interface": interface,
                "mode": "data_predict",
                "point_count": point_count,
            },
        }
        predictions.append(
            {
                "instance": instance,
                "interface": interface,
                "target_type": target_type,
                "history_object_id": history_object_id,
                "values": forecast_values,
                "artifact_path": artifact_rel,
                "artifact_media_type": "application/json",
                "receipt": receipt,
            }
        )

    payload = {
        "schema": "ies.prediction-output",
        "schema_version": "1.0.0",
        "predictions": predictions,
        "artifacts": artifacts,
    }
    (work_out / "prediction.json").write_text(
        json.dumps(payload, ensure_ascii=False, sort_keys=True, allow_nan=False, indent=2) + "\n",
        encoding="utf-8",
    )


def main() -> None:
    work_in = Path(os.environ.get("PIES_WORK_IN", "/work/in"))
    work_out = Path(os.environ.get("PIES_WORK_OUT", "/work/out"))
    work_out.mkdir(parents=True, exist_ok=True)
    predict(work_in, work_out)


if __name__ == "__main__":
    main()
