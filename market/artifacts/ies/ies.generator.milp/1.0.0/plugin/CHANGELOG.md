# Changelog — Full-Horizon MILP Model Generator

## 1.0.0

- Initial solver-agnostic official full-horizon MILP/LP mathematical model generator (`ies.generator.milp@1.0.0`), replacing solver-bound naming with mathematical modeling identity.
- Declares static `math_model` in `plugin.yaml` and emits exact instance `math_model` (`problem_type`, `required_capabilities`, `stats`) in `bundle.yaml` (classifying pure continuous non-SOS1 instances as `lp` and integer/binary/SOS1 instances as `milp`).
- Removes all solver-specific sidecar hint files and generator-side acceleration parameters (`parameters_schema` is a strict empty object `{}`), emitting pure standard SI `problem.mps` and `ies.variable-map@1.0.0`.
- Preserves all verified static modeling optimizations: conservative bound inference, deterministic algebraic presolve with affine substitution, monotone convex-envelope demand/tiered-tariff reformulation, and standard MPS `SOS1` fiscal complementarity.
