# 更新日志 — 全时序 MILP 数学模型生成器

## 1.0.0

- 发布首个求解器无关的官方全时序 MILP/LP 数学模型生成器（`ies.generator.milp@1.0.0`），以数学建模方法定义生成器身份。
- 在 `plugin.yaml` 声明静态 `math_model`，并在产出的 `bundle.yaml` 中精确写出实例 `math_model`（`problem_type`、`required_capabilities`、`stats`；纯连续且无 `SOS1` 实例标为 `lp`，含整数/二元或 `SOS1` 实例标为 `milp`）。
- 彻底移除求解器私有提示侧车文件与生成器侧加速参数（`parameters_schema` 为严格空对象 `{}`），仅输出纯标准 SI `problem.mps` 与 `ies.variable-map@1.0.0`。
- 完整保留既有静态建模优化：关系界推导与 Big-M 收紧、确定性代数预解与仿射代换、月需量/凸阶梯单调连续包络重构及标准 MPS `SOS1` 财税互补建模。
