# HiGHS MILP/LP Solver (`ies.solver.highs@1.16.3`)

![Overview Diagram](assets/overview.svg)

## Overview

Official isolated HiGHS 1.16.1 mathematical solver stage plugin (v1.16.3). Consumes any standard `ies.solver-bundle.mps@1.0.0` bundle (`problem.mps`) with zero generator-specific sidecar hint files, autonomously detects complementarity mutex pairs and non-mutex integer columns directly from the MPS matrix, and executes HiGHS dynamic strategies (power-of-2 Ruiz equilibration, Round-0 convex-hull cuts, on-demand mutex relaxation/recovery, Benders decomposition, HiPO sparse IPM, and exact native `SOS1` branching).

## Stage Contracts

- **Kind**: `solver`
- **Consumes**: `ies.solver-bundle.mps@1.0.0`
- **Produces**: `ies.primal-solution@1.0.0`
- **Math Model**: `supported_problem_types: [lp, milp]`, `supported_capabilities: [linear_objective, linear_constraints, integer_vars, binary_vars, sos1]`

## Configurable Parameters

| Key | Type | Default | Description |
|---|---|---|---|
| `strategy` | `string` (`auto` \| `off`) | `auto` | Enables autonomous MPS structure detection and dynamic solving strategies (`auto`) or direct native HiGHS solving (`off`). |
| `threads` | `integer` (`>= 1`) | auto | Worker thread count clamped to container CPU quota. |
