# 更新日志 — HiGHS 求解器

## 1.16.3

- 在 `plugin.yaml` 声明 `math_model`（`lp`/`milp` 及 `linear_objective`、`linear_constraints`、`integer_vars`、`binary_vars`、`sos1`），支持与任意生成器按数学能力多对多匹配。
- 彻底移除对生成器侧车 `input/acceleration.json` 的依赖，改为读入标准 `problem.mps` 后以 $O(\text{nnz})$ 自主识别互补互斥对、非互斥整数列与纯 LP 结构。
- 新增求解器参数 `strategy`（默认 `auto`，可设 `off` 关闭动态策略直通原生 HiGHS 求解，仍保留精确 `SOS1` 分支）。
- 将 Benders 稠密列识别与 Ruiz `needs_scaling` 解耦，数值已良好的大规模 LP 亦可触发 Benders 分解。
