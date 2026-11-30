"""Pure equation AST and device math contribution deserializers for official plugins."""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from typing import Any

CONTRACT_SCHEMA_ID = "ies.modeling.contribution"
CONTRACT_SCHEMA_VERSION = "1.0.0"
EQUATION_AST_ID = "ies.equation.ast"
EQUATION_AST_VERSION = "1.0.0"

_CANONICAL_KWARGS: dict[str, Any] = {
    "ensure_ascii": False,
    "sort_keys": True,
    "separators": (",", ":"),
    "allow_nan": False,
}


@dataclass(frozen=True, slots=True)
class TimeIndexedRef:
    name: str
    offset: int = 0


@dataclass(frozen=True, slots=True)
class NumberNode:
    value: float


@dataclass(frozen=True, slots=True)
class RefNode:
    name: str
    offset: int = 0


@dataclass(frozen=True, slots=True)
class UnaryNode:
    op: str
    operand: object


@dataclass(frozen=True, slots=True)
class BinaryNode:
    op: str
    left: object
    right: object


@dataclass(frozen=True, slots=True)
class RelationAst:
    id: str
    output: str | None
    lhs_root: object | None
    rhs_root: object | None
    lhs_refs: tuple[TimeIndexedRef, ...]
    rhs_refs: tuple[TimeIndexedRef, ...]


@dataclass(frozen=True, slots=True)
class MathVariable:
    name: str
    kind: str
    unit: str
    valid_range: tuple[float | None, float | None] | None = None
    value: Any = None
    is_state: bool = False
    initial_property_ref: str | None = None
    initial_ast: object | None = None
    minimum_property_ref: str | None = None
    maximum_property_ref: str | None = None


@dataclass(frozen=True, slots=True)
class InterfaceFlow:
    id: str
    type: str
    carrier: str
    unit: str
    valid_range: tuple[float | None, float | None] = (None, None)
    minimum_property_ref: str | None = None
    maximum_property_ref: str | None = None


@dataclass(frozen=True, slots=True)
class MathRelation:
    id: str
    output: str | None
    ast: RelationAst
    is_state_transition: bool = False


@dataclass(frozen=True, slots=True)
class ResultMappingEntry:
    variable: str
    unit: str
    kind: str


@dataclass(frozen=True, slots=True)
class DeviceMathContribution:
    device_id: str
    equation_ast_id: str = EQUATION_AST_ID
    equation_ast_version: str = EQUATION_AST_VERSION
    contract_schema_id: str = CONTRACT_SCHEMA_ID
    contract_schema_version: str = CONTRACT_SCHEMA_VERSION
    variables: Mapping[str, MathVariable] = field(default_factory=dict)
    interfaces: Mapping[str, InterfaceFlow] = field(default_factory=dict)
    relations: tuple[MathRelation, ...] = ()
    states: tuple[str, ...] = ()
    results: tuple[ResultMappingEntry, ...] = ()
    canonical_text: str = ""


def ast_to_dict(node: object | None) -> dict[str, Any] | None:
    if node is None:
        return None
    if isinstance(node, NumberNode):
        return {"number": node.value}
    if isinstance(node, RefNode):
        return {"ref": node.name, "offset": node.offset}
    if isinstance(node, UnaryNode):
        return {"unary": node.op, "operand": ast_to_dict(node.operand)}
    if isinstance(node, BinaryNode):
        return {
            "binary": node.op,
            "left": ast_to_dict(node.left),
            "right": ast_to_dict(node.right),
        }
    raise TypeError(f"Unsupported AST node: {type(node).__name__}")


def ast_from_dict(data: Mapping[str, Any] | None) -> object | None:
    if data is None:
        return None
    if "number" in data:
        return NumberNode(value=data["number"])
    if "ref" in data:
        return RefNode(name=data["ref"], offset=data["offset"])
    if "unary" in data:
        return UnaryNode(op=data["unary"], operand=ast_from_dict(data["operand"]))
    if "binary" in data:
        return BinaryNode(
            op=data["binary"],
            left=ast_from_dict(data["left"]),
            right=ast_from_dict(data["right"]),
        )
    raise ValueError(f"Unknown AST node shape: {sorted(data)!r}")


def contribution_to_dict(contribution: DeviceMathContribution) -> dict[str, Any]:
    return {
        "schema": contribution.contract_schema_id,
        "schema_version": contribution.contract_schema_version,
        "device_id": contribution.device_id,
        "equation_ast": {
            "id": contribution.equation_ast_id,
            "version": contribution.equation_ast_version,
        },
        "variables": {
            name: {
                "kind": v.kind,
                "unit": v.unit,
                "valid_range": (
                    {"minimum": v.valid_range[0], "maximum": v.valid_range[1]}
                    if v.valid_range is not None
                    else None
                ),
                **({"value": v.value} if v.kind == "property" and v.value is not None else {}),
                "is_state": v.is_state,
                **(
                    {"initial_property_ref": v.initial_property_ref}
                    if v.is_state and v.initial_property_ref is not None
                    else {}
                ),
                **(
                    {"initial_ast": ast_to_dict(v.initial_ast)}
                    if v.is_state and v.initial_ast is not None
                    else {}
                ),
                **(
                    {"minimum_property_ref": v.minimum_property_ref}
                    if v.minimum_property_ref is not None
                    else {}
                ),
                **(
                    {"maximum_property_ref": v.maximum_property_ref}
                    if v.maximum_property_ref is not None
                    else {}
                ),
            }
            for name, v in sorted(contribution.variables.items())
        },
        "interfaces": {
            iid: {
                "type": flow.type,
                "carrier": flow.carrier,
                "unit": flow.unit,
                "valid_range": {"minimum": flow.valid_range[0], "maximum": flow.valid_range[1]},
                **(
                    {"minimum_property_ref": flow.minimum_property_ref}
                    if flow.minimum_property_ref is not None
                    else {}
                ),
                **(
                    {"maximum_property_ref": flow.maximum_property_ref}
                    if flow.maximum_property_ref is not None
                    else {}
                ),
            }
            for iid, flow in sorted(contribution.interfaces.items())
        },
        "relations": [
            {
                "id": rel.id,
                "output": rel.output,
                "is_state_transition": rel.is_state_transition,
                "lhs_refs": [{"name": r.name, "offset": r.offset} for r in rel.ast.lhs_refs],
                "rhs_refs": [{"name": r.name, "offset": r.offset} for r in rel.ast.rhs_refs],
                "lhs": ast_to_dict(rel.ast.lhs_root),
                "rhs": ast_to_dict(rel.ast.rhs_root),
            }
            for rel in sorted(contribution.relations, key=lambda r: r.id)
        ],
        "states": list(contribution.states),
        "results": [
            {"variable": r.variable, "unit": r.unit, "kind": r.kind}
            for r in sorted(contribution.results, key=lambda r: r.variable)
        ],
    }


def contribution_from_dict(data: Mapping[str, Any]) -> DeviceMathContribution:
    equation_ast = data["equation_ast"]
    variables: dict[str, MathVariable] = {}
    for name, entry in data["variables"].items():
        valid_range = entry["valid_range"]
        variables[name] = MathVariable(
            name=name,
            kind=entry["kind"],
            unit=entry["unit"],
            valid_range=(
                (valid_range["minimum"], valid_range["maximum"])
                if valid_range is not None
                else None
            ),
            **({"value": entry["value"]} if "value" in entry else {}),
            is_state=entry["is_state"],
            **(
                {"initial_property_ref": entry["initial_property_ref"]}
                if "initial_property_ref" in entry
                else {}
            ),
            **(
                {"initial_ast": ast_from_dict(entry["initial_ast"])}
                if "initial_ast" in entry
                else {}
            ),
            **(
                {"minimum_property_ref": entry["minimum_property_ref"]}
                if "minimum_property_ref" in entry
                else {}
            ),
            **(
                {"maximum_property_ref": entry["maximum_property_ref"]}
                if "maximum_property_ref" in entry
                else {}
            ),
        )
    interfaces: dict[str, InterfaceFlow] = {}
    for iid, entry in data["interfaces"].items():
        valid_range = entry["valid_range"]
        interfaces[iid] = InterfaceFlow(
            id=iid,
            type=entry["type"],
            carrier=entry["carrier"],
            unit=entry["unit"],
            valid_range=(valid_range["minimum"], valid_range["maximum"]),
            **(
                {"minimum_property_ref": entry["minimum_property_ref"]}
                if "minimum_property_ref" in entry
                else {}
            ),
            **(
                {"maximum_property_ref": entry["maximum_property_ref"]}
                if "maximum_property_ref" in entry
                else {}
            ),
        )
    relations = tuple(
        MathRelation(
            id=entry["id"],
            output=entry["output"],
            is_state_transition=entry["is_state_transition"],
            ast=RelationAst(
                id=entry["id"],
                output=entry["output"],
                lhs_root=ast_from_dict(entry["lhs"]),
                rhs_root=ast_from_dict(entry["rhs"]),
                lhs_refs=tuple(TimeIndexedRef(**ref) for ref in entry["lhs_refs"]),
                rhs_refs=tuple(TimeIndexedRef(**ref) for ref in entry["rhs_refs"]),
            ),
        )
        for entry in data["relations"]
    )
    results = tuple(
        ResultMappingEntry(
            variable=entry["variable"],
            unit=entry["unit"],
            kind=entry["kind"],
        )
        for entry in data["results"]
    )
    contribution = DeviceMathContribution(
        device_id=data["device_id"],
        equation_ast_id=equation_ast["id"],
        equation_ast_version=equation_ast["version"],
        contract_schema_id=data["schema"],
        contract_schema_version=data["schema_version"],
        variables=variables,
        interfaces=interfaces,
        relations=relations,
        states=tuple(data["states"]),
        results=results,
    )
    canonical_text = json.dumps(contribution_to_dict(contribution), **_CANONICAL_KWARGS)
    return replace(contribution, canonical_text=canonical_text)
