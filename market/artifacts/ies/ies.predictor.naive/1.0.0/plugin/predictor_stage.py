"""Official `ies.predictor.naive@1.0.0` stage plugin CLI (zero SDK dependency)."""

from __future__ import annotations

import csv
import json
import os
from collections.abc import Mapping
from pathlib import Path, PurePosixPath
from typing import Any

NAIVE_PREDICTOR_REF = "ies.predictor.naive@1.0.0"
TRAINING_ARTIFACT_MEDIA_TYPE = "application/json"


def _check_relative_path(raw: object, field_name: str) -> str:
    if not isinstance(raw, str) or not raw.strip() or "\\" in raw:
        raise ValueError(f"{field_name} must be a safe relative POSIX path: {raw!r}")
    p = PurePosixPath(raw)
    if p.is_absolute() or any(part in ("", ".", "..") for part in p.parts):
        raise ValueError(f"{field_name} must not escape workspace: {raw!r}")
    return p.as_posix()


def _read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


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


def run(work_in: Path, work_out: Path) -> None:
    """Run deterministic naive carry-forward prediction from `/work/in` to `/work/out`."""
    request = _read_json(work_in / "request.json")
    params_path = work_in / "parameters.json"
    stage_params = _read_json(params_path) if params_path.is_file() else {}
    point_count = int(request["point_count"])
    seed = request.get("seed")
    raw_targets = request["targets"]

    ordered_targets = sorted(
        raw_targets,
        key=lambda item: (str(item["instance"]), str(item["interface"])),
    )

    predictions: list[dict[str, Any]] = []
    artifacts: list[str] = []
    artifacts_dir = work_out / "artifacts"
    artifacts_dir.mkdir(parents=True, exist_ok=True)

    for target in ordered_targets:
        instance = str(target["instance"])
        interface = str(target["interface"])
        target_type = str(target["target_type"])
        history_object_id = str(target.get("history_object_id") or "")
        parameters = dict(target.get("parameters") or stage_params or {})

        if "history" in target and target["history"] is not None:
            history = tuple(float(v) for v in target["history"])
        else:
            csv_rel = _check_relative_path(target["history_csv_rel"], "targets.history_csv_rel")
            history = _project_csv_column(work_in / csv_rel, interface)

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
        (work_out / artifact_rel).write_bytes(artifact_bytes)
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
    run(work_in, work_out)


if __name__ == "__main__":
    main()
