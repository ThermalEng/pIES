"""Device YAML discovery rejects duplicate stable IDs."""

from __future__ import annotations

from pathlib import Path

import pytest  # type: ignore[import-untyped]

from iesplan.core.errors import AppError
from iesplan.devices.loader import load_all_devices

_DEVICE_TMPL = """\
schema: ies.device-model
schema_version: "1.0.0"
device:
  id: {device_id}
  category: load
  names:
    zh-CN: 探针负荷
    en-US: Probe Load
properties:
  rated_demand_kw:
    value: 40
    unit: kW
    valid_range: {{minimum: 0, maximum: 1000}}
interfaces:
  electricity_in:
    type: in
    carrier: electricity
    unit: kW
    valid_range: {{minimum: 0, maximum: null}}
equations:
  variables: {{}}
  relations:
    - id: serve
      expression: "electricity_in[t] = rated_demand_kw"
"""


def _write_device(path: Path, device_id: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(_DEVICE_TMPL.format(device_id=device_id), encoding="utf-8")
    return path


def _diagnostics(exc: AppError) -> list[dict]:
    return [d for d in (exc.params.get("diagnostics") or []) if isinstance(d, dict)]


class TestDuplicateStableIdRejected:
    def test_flat_layout_duplicate_rejected_whole_set(self, tmp_path: Path):
        _write_device(tmp_path / "a.yaml", "acme.device.probe_load")
        _write_device(tmp_path / "b.yaml", "acme.device.probe_load")

        with pytest.raises(AppError) as excinfo:
            load_all_devices(tmp_path)
        err = excinfo.value
        assert err.code == "SYS-CFG-001"
        details = [str(d.get("params", {}).get("detail", "")) for d in _diagnostics(err)]
        assert any(
            "acme.device.probe_load" in d and "a.yaml" in d for d in details
        ), f"重复 ID 诊断应引用先定义文件: {details}"
        files = [str(d.get("params", {}).get("file", "")) for d in _diagnostics(err)]
        assert any(f.endswith("b.yaml") for f in files), files

    def test_subdir_layout_duplicate_rejected(self, tmp_path: Path):
        _write_device(tmp_path / "a.yaml", "acme.device.probe_load")
        _write_device(tmp_path / "vendor" / "b.yaml", "acme.device.probe_load")

        with pytest.raises(AppError) as excinfo:
            load_all_devices(tmp_path)
        assert excinfo.value.code == "SYS-CFG-001"
