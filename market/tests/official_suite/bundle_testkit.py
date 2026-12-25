"""Small-model inspection/fixtures only; production never materializes these documents."""
from __future__ import annotations

import json
from collections.abc import Mapping
from types import SimpleNamespace

from iesplan.computation.stage_inputs import resolve_unit_spec
from iesplan.core.content import MemoryContent, read_content, text_lines
from milp.highs_milp import RECORDS_PATH


def content_bytes(files):
    """Explicit small-fixture inspection, including every actual emitted file."""
    return {path: read_content(content) for path, content in files.items()}


def stored_parameters(db, files):
    from iesplan.storage import get_object_content

    bundle = SimpleNamespace(files={
        name: get_object_content(db, entry["object_id"]) for name, entry in files.items()
    })
    return json.loads(materialized_file(bundle, "input/parameters.json"))


def evaluate_fact_expressions(node, values):
    """Independent small-fixture affine evaluator, before scalar financial publication."""
    if isinstance(node, Mapping):
        if "constant" in node and "terms" in node:
            total = float(node["constant"])
            for name, coefficient in node["terms"].items():
                total += float(coefficient) * values[name]
            return total
        return {key: evaluate_fact_expressions(value, values) for key, value in node.items()}
    if isinstance(node, (tuple, list)):
        return [evaluate_fact_expressions(value, values) for value in node]
    return node


def mps_columns(raw):
    if isinstance(raw, bytes):
        raw = MemoryContent(raw)
    lines = iter(text_lines(raw))
    for line in lines:
        if line == "COLUMNS":
            break
    names = []
    for line in lines:
        parts = line.split()
        if parts[0] == "RHS":
            break
        if parts[0] not in ("INTORG", "INTEND") and (not names or names[-1] != parts[0]):
            names.append(parts[0])
    return names


def fixture_files(files):
    """Compile small hand-written mathematical test declarations into current records."""
    files = dict(files)
    head = json.loads(files["input/parameters.json"])
    if "records" in head:
        return files
    names = mps_columns(files["input/problem.mps"])
    raw = files["input/problem.mps"]
    if isinstance(raw, bytes):
        raw = MemoryContent(raw)
    rows = []
    in_rows = False
    for line in text_lines(raw):
        if line == "COLUMNS":
            break
        if line == "ROWS":
            in_rows = True
        elif in_rows and line.split()[0] != "N":
            rows.append(line.split()[1])

    column_positions = {name: index for index, name in enumerate(names)}
    row_positions = {name: index for index, name in enumerate(rows)}

    unit_map = head.pop("unit_map")
    head.pop("components", None)
    head.pop("epigraphs", None)
    series = head.pop("step_series") + head.pop("system_series")
    facts = head.pop("financial_facts")
    sources = head.pop("model_sources")

    def _unit_conv(unit_name: str) -> tuple[float, float]:
        try:
            spec = resolve_unit_spec(unit_name)
            return float(spec["from_si_scale"]), float(spec["from_si_offset"])
        except Exception:
            return 1.0, 0.0

    expressions: list[dict] = []
    identities: dict[tuple[int, str], int] = {}

    def _expr_refs(node):
        if isinstance(node, Mapping):
            if "constant" in node and "terms" in node:
                key = (id(node["terms"]), float(node["constant"]).hex())
                if key not in identities:
                    identities[key] = len(expressions)
                    expressions.append(dict(node))
                return {"expression": identities[key]}
            return {k: _expr_refs(v) for k, v in node.items()}
        if isinstance(node, (tuple, list)):
            return [_expr_refs(v) for v in node]
        return node

    fact_refs = _expr_refs(facts)
    records: list[list] = []
    if names:
        records.append(["column_names", names])
    if rows:
        records.append(["row_names", rows])
    for eid, expr in enumerate(expressions):
        records.append(["expression", eid, float(expr["constant"])])
        if expr["terms"]:
            records.append([
                "terms",
                [[column_positions[n], float(c)] for n, c in expr["terms"].items()],
            ])
        records.append(["expression_end"])
    if unit_map:
        records.append([
            "units",
            [
                [column_positions[n], u, *_unit_conv(u)]
                for n, u in sorted(unit_map.items())
                if n in column_positions
            ],
        ])
    records.append(["facts", fact_refs])
    for entry in series:
        meta = {k: v for k, v in entry.items() if k != "columns"}
        if "scale" not in meta or "offset" not in meta:
            sc, off = _unit_conv(str(meta.get("unit", "1")))
            meta.setdefault("scale", sc)
            meta.setdefault("offset", off)
        records.append(["series", meta])
        if entry.get("columns"):
            records.append(["positions", [column_positions[n] for n in entry["columns"]]])
        records.append(["series_end"])
    records.append(["sources", {k: v for k, v in sources.items() if k != "groups"}])
    for group in sources.get("groups", ()):
        indices = group["indices"]
        records.append([
            "source_group",
            {k: v for k, v in group.items() if k not in ("targets", "indices")},
            indices if isinstance(indices, Mapping) else None,
        ])
        pos_map = column_positions if str(group["role"]).startswith("column:") else row_positions
        if group["targets"]:
            records.append(["targets", [pos_map[t] for t in group["targets"]]])
        if not isinstance(indices, Mapping) and indices:
            records.append(["indices", list(indices)])
        records.append(["source_group_end"])

    jsonl = "".join(
        json.dumps(r, ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(",", ":")) + "\n"
        for r in records
    ).encode("utf-8")
    files[RECORDS_PATH] = MemoryContent(jsonl)
    head["records"] = RECORDS_PATH
    head["column_count"] = len(names)
    files["input/parameters.json"] = MemoryContent(json.dumps(head).encode())
    return files


def materialized_file(bundle, path):
    raw = read_content(bundle.files[path])
    if path != "input/parameters.json":
        return raw
    head = json.loads(raw)
    if "records" not in head:
        return raw
    names = []
    row_names = []
    expressions = []
    doc = dict(head, unit_map={}, components={}, step_series=[], system_series=[])
    group = None
    entry = None
    epigraphs = []
    epigraph_entry = None

    def refs(node):
        if isinstance(node, dict):
            if "expression" in node:
                return expressions[node["expression"]]
            return {key: refs(value) for key, value in node.items()}
        if isinstance(node, list):
            return [refs(value) for value in node]
        return node

    for line in text_lines(bundle.files[head["records"]]):
        record = json.loads(line)
        kind = record[0]
        if kind == "column_names":
            names.extend(record[1])
        elif kind == "row_names":
            row_names.extend(record[1])
        elif kind == "epigraph":
            epigraph_entry = [names[record[1]], []]
        elif kind == "epigraph_flows":
            epigraph_entry[1].extend(names[index] for index in record[1])
        elif kind == "epigraph_end":
            epigraphs.append(epigraph_entry)
            epigraph_entry = None
        elif kind == "expression":
            entry = {"constant": record[2], "terms": {}}
        elif kind == "terms":
            entry["terms"].update((names[index], value) for index, value in record[1])
        elif kind == "expression_end":
            expressions.append(entry)
        elif kind == "units":
            doc["unit_map"].update((names[item[0]], item[1]) for item in record[1])
        elif kind == "component":
            doc["components"][record[1]] = dict(expressions[record[4]], unit=record[2], caliber=record[3])
        elif kind == "facts":
            doc["financial_facts"] = refs(record[1])
        elif kind == "series":
            entry = dict(record[1], columns=[], fixed_count=0, affine_count=0)
        elif kind == "positions":
            entry["columns"].extend(names[index] for index in record[1])
        elif kind == "fixed_values":
            entry["fixed_count"] += len(record[1])
        elif kind == "affine_values":
            entry["affine_count"] += len(record[1])
        elif kind == "series_end":
            doc["system_series" if "block" in entry else "step_series"].append(entry)
        elif kind == "sources":
            doc["model_sources"] = dict(record[1], groups=[])
        elif kind == "source_group":
            group = dict(record[1], targets=[], indices=[] if record[2] is None else record[2])
        elif kind == "targets":
            entries = names if group["role"].startswith("column:") else row_names
            group["targets"].extend(entries[position] for position in record[1])
        elif kind == "indices":
            group["indices"].extend(record[1])
        elif kind == "source_group_end":
            doc["model_sources"]["groups"].append(group)
    if epigraphs:
        doc["epigraphs"] = epigraphs
    doc.pop("records")
    return json.dumps(doc).encode()
