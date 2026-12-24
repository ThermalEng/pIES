"""Migrate `ies.data_generator.seasonal_joint` 1.x generator recipe parameters to 2.0.0 (retire data_repeat)."""

from __future__ import annotations

import json
import os
from pathlib import Path


def main() -> int:
    work_in = Path(os.environ.get("PIES_WORK_IN", "/work/in"))
    work_out = Path(os.environ.get("PIES_WORK_OUT", "/work/out"))
    work_out.mkdir(parents=True, exist_ok=True)

    req = json.loads((work_in / "migration_request.json").read_text(encoding="utf-8"))
    params = dict(req.get("parameters") or {})
    params.pop("output_mode", None)
    params.pop("repeat_span", None)

    (work_out / "migration_result.json").write_text(
        json.dumps({"parameters": params}, ensure_ascii=False, separators=(",", ":")),
        encoding="utf-8",
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
