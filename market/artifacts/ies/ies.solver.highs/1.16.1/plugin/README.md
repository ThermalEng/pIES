# HiGHS MILP/LP Solver (`ies.solver.highs@1.16.1`)

![Overview Diagram](assets/overview.svg)

## Overview

Official HiGHS 1.16.1 solver plugin featuring multi-threaded `hipo` interior-point root LP solves, `on_demand_mutex` acceleration, strict wall-clock budgeting, and verified original-model primal solution streaming.

## Stage Contracts

- **Kind**: `solver`
- **Consumes**: `ies.solver-bundle.mps@1.0.0`
- **Produces**: `ies.primal-solution@1.0.0`
- **Capabilities**: `solver.milp`, `solver.lp`, `solver.primal_solution`, `solver.on_demand_mutex`

## Configurable Parameters

| Key | Type | Default |
|---|---|---|
| `threads` | `integer` | `—` |
