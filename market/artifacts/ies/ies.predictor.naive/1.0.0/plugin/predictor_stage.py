"""Official `ies.predictor.naive@1.0.0` stage plugin entrypoint (self-contained)."""

from __future__ import annotations

import csv
import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from pies_sdk import (
    PredictionOutputPayload,
    StageContext,
    check_relative_path,
    read_predictor_request,
)

NAIVE_PREDICTOR_REF = "ies.predictor.naive@1.0.0"
TRAINING_ARTIFACT_MEDIA_TYPE = "application/json"


def _project_csv_column(csv_path: Path, interface_id: str) -> tuple[float, ...]:
    """Deterministically extract a single column from a trusted device data CSV."""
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


def _artifact_bytes(
    *,
    algorithm: str,
    parameters: Mapping[str, object],
    seed: int | None,
    device: str,
    interface: str,
    target_type: str,
    history_object_id: str,
    history_points: int,
    learned: Mapping[str, object],
) -> bytes:
    """Deterministic JSON training artifact bytes."""
    return json.dumps(
        {
            "schema": "ies.prediction-artifact",
            "algorithm": algorithm,
            "parameters": dict(parameters),
            "seed": seed,
            "target": {"device": device, "interface": interface, "target_type": target_type},
            "history": {"object_id": history_object_id, "points": history_points},
            "learned": dict(learned),
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")


def _naive_predict_target(
    *,
    device: str,
    interface: str,
    target_type: str,
    history: tuple[float, ...],
    history_object_id: str,
    parameters: Mapping[str, object],
    seed: int | None,
    point_count: int,
) -> tuple[list[float], bytes, dict[str, Any]]:
    if not history:
        raise ValueError(f"Naive predictor requires non-empty history: {device!r} x {interface!r}")
    last = history[-1]
    if not isinstance(last, (int, float)) or isinstance(last, bool):
        raise ValueError(
            f"Naive predictor last history value must be numeric: {device!r} x {interface!r} x {last!r}"
        )
    last_val = float(last)
    values = [last_val for _ in range(point_count)]
    artifact = _artifact_bytes(
        algorithm=NAIVE_PREDICTOR_REF,
        parameters=parameters,
        seed=seed,
        device=device,
        interface=interface,
        target_type=target_type,
        history_object_id=history_object_id,
        history_points=len(history),
        learned={"method": "naive_carry", "last_value": last_val},
    )
    receipt: dict[str, Any] = {
        "target_type": target_type,
        "algorithm": NAIVE_PREDICTOR_REF,
        "parameters": dict(parameters),
        "feature_order": ["history_value"],
        "target_order": [interface],
        "training_input_refs": {"history": history_object_id},
        "training_target_refs": {interface: history_object_id},
        "covariate_refs": {},
        "seed": seed,
        "output_series": {
            "device": device,
            "interface": interface,
            "mode": "data_predict",
            "point_count": point_count,
        },
    }
    return values, artifact, receipt


def predict(ctx: StageContext) -> None:
    """Run deterministic naive carry-forward prediction from `/work/in/request.json`."""
    request = read_predictor_request(ctx.work_in)
    point_count = int(request["point_count"])
    seed = request.get("seed")
    raw_targets = request["targets"]

    ordered_targets = sorted(
        raw_targets,
        key=lambda item: (str(item["instance"]), str(item["interface"])),
    )

    predictions: list[dict[str, Any]] = []
    artifacts: list[str] = []
    artifacts_dir = ctx.work_out / "artifacts"
    artifacts_dir.mkdir(parents=True, exist_ok=True)

    for target in ordered_targets:
        instance = str(target["instance"])
        interface = str(target["interface"])
        target_type = str(target["target_type"])
        history_object_id = str(target.get("history_object_id") or "")
        parameters = dict(target.get("parameters") or ctx.parameters or {})

        if "history" in target and target["history"] is not None:
            history = tuple(float(v) for v in target["history"])
        else:
            csv_rel = check_relative_path(target["history_csv_rel"], "targets.history_csv_rel")
            history = _project_csv_column(ctx.work_in / csv_rel, interface)

        values, artifact_bytes, receipt = _naive_predict_target(
            device=instance,
            interface=interface,
            target_type=target_type,
            history=history,
            history_object_id=history_object_id,
            parameters=parameters,
            seed=seed,
            point_count=point_count,
        )

        artifact_rel = f"artifacts/{instance}__{interface}.json"
        (ctx.work_out / artifact_rel).write_bytes(artifact_bytes)
        artifacts.append(artifact_rel)

        predictions.append(
            {
                "instance": instance,
                "interface": interface,
                "target_type": target_type,
                "history_object_id": history_object_id,
                "values": values,
                "artifact_path": artifact_rel,
                "artifact_media_type": TRAINING_ARTIFACT_MEDIA_TYPE,
                "receipt": receipt,
            }
        )

    ctx.write_prediction(
        PredictionOutputPayload(
            predictions=predictions,
            artifacts=artifacts,
        )
    )
