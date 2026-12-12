# HiGHS 求解器（`ies.solver.highs@1.16.1`）

![结构与原理示意图](assets/overview.svg)

## 功能介绍

官方 HiGHS 1.16.1 高性能 MILP/LP 求解器插件：结合直接稀疏 Cholesky 内点法（`hipo`）根节点松弛与 `on_demand_mutex` 结构加速，并在墙钟时间预算内保障仅输出经过原模型验算的可行解。

## 阶段契约

- **插件类型**：`solver`
- **消费契约**：`ies.solver-bundle.mps@1.0.0`
- **产出契约**：`ies.primal-solution@1.0.0`
- **声明能力**：`solver.milp`, `solver.lp`, `solver.primal_solution`, `solver.on_demand_mutex`

## 可配置参数

| 参数名 | 类型 | 默认值 |
|---|---|---|
| `threads` | `integer` | `—` |
