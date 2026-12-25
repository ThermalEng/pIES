"""Migrate `ies.data_generator.tou_tariff` <3.0.0 parameters to 3.0.0 (customizable daily periods)."""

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

    valley = params.pop("valley_price", None)
    flat = params.pop("flat_price", None)
    peak = params.pop("peak_price", None)

    if "periods" not in params:
        v_rate = float(valley) if isinstance(valley, (int, float)) and not isinstance(valley, bool) else 0.32
        f_rate = float(flat) if isinstance(flat, (int, float)) and not isinstance(flat, bool) else 0.68
        p_rate = float(peak) if isinstance(peak, (int, float)) and not isinstance(peak, bool) else 1.05
        params["periods"] = [
            {"label": "谷段", "start": "22:00", "end": "07:00", "price": v_rate},
            {"label": "平段", "start": "07:00", "end": "09:00", "price": f_rate},
            {"label": "峰段", "start": "09:00", "end": "12:00", "price": p_rate},
            {"label": "平段", "start": "12:00", "end": "14:00", "price": f_rate},
            {"label": "峰段", "start": "14:00", "end": "18:00", "price": p_rate},
            {"label": "平段", "start": "18:00", "end": "22:00", "price": f_rate},
        ]

    (work_out / "migration_result.json").write_text(
        json.dumps({"parameters": params}, ensure_ascii=False, separators=(",", ":")),
        encoding="utf-8",
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
