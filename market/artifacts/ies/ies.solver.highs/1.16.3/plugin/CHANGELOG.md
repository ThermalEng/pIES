# Changelog — HiGHS MILP/LP Solver

## 1.16.3

- Declares `math_model` (`lp`, `milp`, `linear_objective`, `linear_constraints`, `integer_vars`, `binary_vars`, `sos1`) for solver-agnostic mathematical capability matching.
- Replaces generator-provided `input/acceleration.json` dependency with $O(\text{nnz})$ autonomous MPS complementarity and non-mutex integer structure detection directly inside the solver.
- Adds solver parameter `strategy` (`auto` default, or `off` for direct native solving with exact `SOS1` branching preserved).
- Decouples Benders `dense_free_cols` detection from Ruiz `needs_scaling` so well-scaled large LPs also benefit from Benders decomposition.
