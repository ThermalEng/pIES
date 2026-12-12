# HiGHSpy 参考求解器（`ies.solver.highspy_ref@1.1.0`）

![结构与原理示意图](assets/overview.svg)

## 功能介绍

基于 `highspy==1.16.1` 的轻量 Python 参考求解器，直观展示如何在独立容器内消费 `ies.solver-bundle.mps@1.0.0` 并按 0-based 列索引流式写出 `ies.primal-solution@1.0.0`，适合第三方求解器插件开发参考与交叉验证。

## 阶段契约

- **插件类型**：`solver`
- **消费契约**：`ies.solver-bundle.mps@1.0.0`
- **产出契约**：`ies.primal-solution@1.0.0`
- **声明能力**：—

## 可配置参数

| 参数名 | 类型 | 默认值 |
|---|---|---|
| `threads` | `integer` | `—` |
