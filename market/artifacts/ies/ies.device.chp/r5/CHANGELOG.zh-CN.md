# 更新日志 — 燃气热电联产机组

## 修订 r5

- 由刚性定热电比升级为抽凝/背压线性多边形热电可行域模型（新增 `power_loss_per_heat`、`min_heat_to_power`、`max_heat_to_power`）。
- 新增热力学第一定律综合效率上限约束（`max_overall_efficiency`）与时间步长自适应发电爬坡约束（`ramp_rate_per_hour`、`initial_output_ratio`）。
- 延续 `CN-Mainland` 默认地区经济参数（设备投资 `4800 CNY/kW`、常规运维 `120 CNY/kW/a`、第 10 年大修 `650 CNY/kW`）。

## 修订 r4

- 补充 `CN-Mainland` 默认地区经济参数与 `asset_origin: new`。

## 修订 r2

- 配合 v1.8.0 设备内聚经济架构，剥离纯技术模型与造价/电价参数，支持作为存量或新建实例复用。
- 补齐工程参数边界校验与中英文语义说明。

## 修订 r1

- 官方内置基础设备模型首次发布。
