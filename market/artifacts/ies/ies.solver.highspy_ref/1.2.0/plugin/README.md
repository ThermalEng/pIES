# HiGHSpy Reference Solver (`ies.solver.highspy_ref@1.2.0`)

![Overview Diagram](assets/overview.svg)

## Overview

Minimal official reference MILP/LP solver plugin (v1.2.0) directly invoking `highspy==1.16.1` without custom dynamic decomposition or `SOS1` branching. Serves both as a minimal reference template for community solver plugin authors and as a non-`sos1` comparison baseline for many-to-many generator/solver capability matching.

## Stage Contracts

- **Kind**: `solver`
- **Consumes**: `ies.solver-bundle.mps@1.0.0`
- **Produces**: `ies.primal-solution@1.0.0`
- **Math Model**: `supported_problem_types: [lp, milp]`, `supported_capabilities: [linear_objective, linear_constraints, integer_vars, binary_vars]` (does **not** support `sos1`)

## Configurable Parameters

| Key | Type | Default | Description |
|---|---|---|---|
| `threads` | `integer` (`>= 1`) | auto | Worker thread count capped by container CPU quota. |
