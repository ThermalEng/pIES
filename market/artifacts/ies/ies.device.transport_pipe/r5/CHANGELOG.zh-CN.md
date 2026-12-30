# 更新日志 — 传输管道

## 修订 r5

- 新增 `rated_capacity_kw` 容量规划参数，显式约束管道首端最大输热功率（`heat_in <= rated_capacity_kw`）。
- 将 `CN-Mainland` 默认地区经济参数升级为按 `rated_capacity_kw` 线性计价的土建投资（`80 CNY/kW`）与年度运维费（`2 CNY/kW/a`）。
- 维持纯热网无电端口契约，避免纯热力系统出现未连接电端口被钳零的问题（含泵场景由独立 `ies.device.pumped_pipe` 承载）。

## 修订 r4

- 补充 `CN-Mainland` 默认地区经济参数与 `asset_origin: new`。

## 修订 r2

- 配合 v1.8.0 设备内聚经济架构，剥离纯技术模型与造价/电价参数，支持作为存量或新建实例复用。
- 补齐工程参数边界校验与中英文语义说明。

## 修订 r1

- 官方内置基础设备模型首次发布。
