"""Migrate `ies.data_generator.naive` 1.x generator recipe parameters to 2.0.0 (cycle repeat + periodic growth)."""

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
    params.pop("method", None)

    raw_growth = params.pop("annual_growth_rate", None)
    if "enable_periodic_growth" not in params:
        growth_val = float(raw_growth) if isinstance(raw_growth, (int, float)) and not isinstance(raw_growth, bool) else 0.0
        if growth_val != 0.0:
            params["enable_periodic_growth"] = True
            params["growth_period"] = "year"
            params["period_multiplier"] = max(0.0, round(1.0 + growth_val, 8))
        else:
            params["enable_periodic_growth"] = False
            params.setdefault("growth_period", "year")
            params.setdefault("period_multiplier", 1.0)

    (work_out / "migration_result.json").write_text(
        json.dumps({"parameters": params}, ensure_ascii=False, separators=(",", ":")),
        encoding="utf-8",
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
