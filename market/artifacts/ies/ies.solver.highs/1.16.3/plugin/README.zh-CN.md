# HiGHS 求解器（`ies.solver.highs@1.16.3`）

![结构与原理示意图](assets/overview.svg)

## 功能介绍

官方容器隔离 HiGHS 1.16.1 数学求解器插件（v1.16.3）：消费任意标准 `ies.solver-bundle.mps@1.0.0` 求解包（仅需 `problem.mps`，无需任何生成器侧车提示文件），读入矩阵后自主识别互补互斥对与非互斥整数列，并调度 HiGHS 内部动态策略（2 次幂 Ruiz 数值平衡、Round-0 凸包割、按需互斥松弛与迭代恢复、Benders 分解、HiPO 稀疏内点法与原生 `SOS1` 精确分支），输出 0-based `ies.primal-solution@1.0.0`。

## 阶段契约

- **插件类型**：`solver`
- **消费契约**：`ies.solver-bundle.mps@1.0.0`
- **产出契约**：`ies.primal-solution@1.0.0`
- **数学能力声明**：`supported_problem_types: [lp, milp]`、`supported_capabilities: [linear_objective, linear_constraints, integer_vars, binary_vars, sos1]`

## 可配置参数

| 参数名 | 类型 | 默认值 | 说明 |
|---|---|---|---|
| `strategy` | `string`（`auto` \| `off`） | `auto` | 自动启用 MPS 自主结构识别与动态加速策略（`auto`），或关闭动态策略直接原生求解（`off`）。 |
| `threads` | `integer`（`>= 1`） | 自动 | 求解工作线程数，受容器 CPU 配额钳位。 |
