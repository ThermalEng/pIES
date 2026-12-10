"""Official `ies.generator.highs_milp@1.1.0` stage plugin CLI (zero SDK)."""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from milp.highs_milp import generate_highs_bundle_from_normalized
from milp.normalized_input import manifest_to_yaml_bytes, stream_content_to_file


def _read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def run(work_in: Path, work_out: Path) -> None:
    """Compile normalized `/work/in/request.json` into `/work/out/bundle/` (`ies.solver-bundle@1.0.0`)."""
    req = _read_json(work_in / "request.json")
    if not isinstance(req, Mapping):
        raise ValueError("generator /work/in/request.json must be a JSON object")

    params_path = work_in / "parameters.json"
    parameters: Mapping[str, Any] | None = None
    if params_path.is_file():
        loaded_params = _read_json(params_path)
        if isinstance(loaded_params, Mapping):
            parameters = loaded_params

    bundle = generate_highs_bundle_from_normalized(
        req,
        work_in=work_in,
        parameters=parameters,
    )

    bundle_dir = work_out / "bundle"
    bundle_dir.mkdir(parents=True, exist_ok=True)
    for rel_path in sorted(bundle.files):
        stream_content_to_file(bundle.files[rel_path], bundle_dir / rel_path)

    (bundle_dir / "bundle.yaml").write_bytes(manifest_to_yaml_bytes(bundle.manifest))


def main() -> None:
    work_in = Path(os.environ.get("PIES_WORK_IN", "/work/in"))
    work_out = Path(os.environ.get("PIES_WORK_OUT", "/work/out"))
    work_out.mkdir(parents=True, exist_ok=True)
    run(work_in, work_out)


if __name__ == "__main__":
    main()
