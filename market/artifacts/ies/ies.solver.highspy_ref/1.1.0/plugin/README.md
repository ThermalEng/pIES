# HiGHSpy Reference Solver (`ies.solver.highspy_ref@1.1.0`)

![Overview Diagram](assets/overview.svg)

## Overview

Lightweight Python reference solver powered by `highspy==1.16.1`, demonstrating how standalone solver plugins read `ies.solver-bundle.mps@1.0.0` and stream `ies.primal-solution@1.0.0`.

## Stage Contracts

- **Kind**: `solver`
- **Consumes**: `ies.solver-bundle.mps@1.0.0`
- **Produces**: `ies.primal-solution@1.0.0`
- **Capabilities**: —

## Configurable Parameters

| Key | Type | Default |
|---|---|---|
| `threads` | `integer` | `—` |
