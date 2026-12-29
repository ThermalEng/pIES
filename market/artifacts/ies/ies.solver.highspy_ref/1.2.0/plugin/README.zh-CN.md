# HiGHSpy 参考求解器（`ies.solver.highspy_ref@1.2.0`）

![结构与原理示意图](assets/overview.svg)

## 功能介绍

官方极简参考 MILP/LP 求解器插件（v1.2.0）：裸调 `highspy==1.16.1` 读取标准 `problem.mps` 并流式写出 `ies.primal-solution@1.0.0`，不含自定义动态策略与 `SOS1` 分支；既作为第三方求解器开发示范模板，也作为多对多数学能力匹配的不含 `sos1` 对照基线。

## 阶段契约

- **插件类型**：`solver`
- **消费契约**：`ies.solver-bundle.mps@1.0.0`
- **产出契约**：`ies.primal-solution@1.0.0`
- **数学能力声明**：`supported_problem_types: [lp, milp]`、`supported_capabilities: [linear_objective, linear_constraints, integer_vars, binary_vars]`（**不含 `sos1`**）

## 可配置参数

| 参数名 | 类型 | 默认值 | 说明 |
|---|---|---|---|
| `threads` | `integer`（`>= 1`） | 自动 | 求解工作线程数，受容器 CPU 配额约束。 |
