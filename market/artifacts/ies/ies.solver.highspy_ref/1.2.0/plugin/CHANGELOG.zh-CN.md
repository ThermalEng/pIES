# 更新日志 — HiGHSpy 参考求解器

## 1.2.0

- 在 `plugin.yaml` 声明 `math_model`（`lp`/`milp` 与 `linear_objective`、`linear_constraints`、`integer_vars`、`binary_vars`，明确不含 `sos1`），适配 `>=2.2.0,<3.0.0` 数学能力匹配。
- 保持裸调 `highspy==1.16.1` 极简实现，作为官方参考范例与无 `sos1` 对照基线。
