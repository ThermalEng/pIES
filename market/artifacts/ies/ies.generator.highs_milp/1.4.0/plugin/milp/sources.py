"""Per-build source references. No model reconstruction or global registry."""
from __future__ import annotations

from array import array
from collections.abc import Sequence
from dataclasses import asdict

import numpy as np


class _TargetNames(Sequence):
    """Read-only projection over numeric source slots; no second target-name list."""

    def __init__(self, names, slots):
        self.names = names
        self.slots = slots

    def __len__(self):
        return len(self.slots)

    def __getitem__(self, index):
        if isinstance(index, slice):
            return [self.names[slot] for slot in self.slots[index]]
        return self.names[self.slots[index]]

    def __eq__(self, other):
        return len(self) == len(other) and all(a == b for a, b in zip(self, other, strict=True))

    def solver_positions(self, model, kind):
        if kind == "column":
            return (model.column_positions[model.columns.declaration(slot)] for slot in self.slots)
        return (model.row_positions[slot] for slot in self.slots)


class SourceTrace:
    def __init__(self):
        self.sources = {}
        self.groups = {}
        self.active = None
        self.targets = {}

    def register(self, identity, kind, location, domain, inputs=(), depends_on=(), outputs=()):
        self.sources[identity] = {
            "kind": kind,
            "location": {k: list(v) if isinstance(v, tuple) else v
                         for k, v in asdict(location).items() if v is not None},
            "domain": asdict(domain),
            "inputs": list(inputs), "depends_on": list(depends_on),
            "outputs": list(outputs),
        }

    def activate(self, identity, role, axis="scalar", index=0):
        self.active = (identity, role, axis, index)

    def record(self, target, kind):
        if self.active is None:
            return
        source, role, axis, index = self.active
        key = (source, f"{kind}:{role}", axis)
        group = self.groups.get(key)
        if group is None:
            group = self.groups[key] = {"targets": array("I"), "indices": array("q")}
        group["targets"].append(target)
        group["indices"].append(index)

    def record_batch(self, source, role, axis, kind, targets_arr, indices_arr):
        """Bulk-append numeric targets and indices for a repeated domain family."""
        n = len(targets_arr)
        if n == 0:
            return
        key = (source, f"{kind}:{role}", axis)
        group = self.groups.get(key)
        if group is None:
            group = self.groups[key] = {"targets": array("I"), "indices": array("q")}
        t_bytes = (
            targets_arr.tobytes()
            if isinstance(targets_arr, array) and targets_arr.typecode == "I"
            else np.ascontiguousarray(targets_arr, dtype=np.uint32).tobytes()
        )
        i_bytes = (
            indices_arr.tobytes()
            if isinstance(indices_arr, array) and indices_arr.typecode == "q"
            else np.ascontiguousarray(indices_arr, dtype=np.int64).tobytes()
        )
        group["targets"].frombytes(t_bytes)
        group["indices"].frombytes(i_bytes)

    def location(self):
        if self.active is None:
            return None
        source, role, axis, index = self.active
        entry = self.sources[source]
        coefficients = {
            identity: dict(self.sources[f"coefficient:{identity}"]["location"])
            for identity in entry["inputs"] if f"coefficient:{identity}" in self.sources
        }
        return {"source": source, "role": role, "axis": axis, "index": index,
                "location": dict(entry["location"]), "coefficients": coefficients}

    @staticmethod
    def _indices(values):
        n = len(values)
        if n == 0:
            return values
        if n == 1:
            return {"start": int(values[0]), "stride": 0, "count": 1}
        if isinstance(values, array) and values.typecode == "q":
            arr = np.frombuffer(values, dtype=np.int64)
            stride = int(arr[1] - arr[0])
            if bool(np.all(arr[1:] - arr[:-1] == stride)):
                return {"start": int(arr[0]), "stride": stride, "count": n}
            return values
        stride = values[1] - values[0]
        if all(value == values[0] + i * stride for i, value in enumerate(values)):
            return {"start": values[0], "stride": stride, "count": n}
        return values

    def export(self, outputs):
        return {
            "schema": "ies.model-sources", "schema_version": "1.0.0",
            "sources": dict(sorted(self.sources.items())),
            "groups": [
                {"source": source, "role": role, "axis": axis,
                 "targets": _TargetNames(self.targets[role.partition(":")[0]], group["targets"]),
                 "indices": self._indices(group["indices"])}
                for (source, role, axis), group in sorted(self.groups.items())
            ],
            "outputs": outputs,
        }
