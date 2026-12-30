# 更新日志 — 蓄热储能罐

## 修订 r5

- 将双向 `heat` 端口拆分为独立的非负蓄热端口 `heat_in`（`in`）与放热端口 `heat_out`（`out`），支持跨温级/跨压级热母线单向隔离防倒流，并移除冗余内部变量 `charge`/`discharge` 及 `thermal_balance` 方程。
- 将单一 `rated_power_kw` 拆分为独立的 `max_charge_kw` 与 `max_discharge_kw` 规模参数（默认值 `null`，`role: sizing`），支持蓄热与放热换热器及水泵的非对称选型与规划优化。
- 更新 `regional_economics.CN-Mainland` 建设费，将功率造价拆分为 `max_charge_kw`（`75 CNY/kW`）与 `max_discharge_kw`（`75 CNY/kW`），同时保留 `capacity_kwh`（`120 CNY/kWh`）与 `routine_om`（`3 CNY/kWh/a`）。
- 同步更新 `assets/overview.svg` 示意图、中英文 `README` 及完整修订记录。

## 修订 r4

- 将依赖步长的 `standby_retention` 替换为分辨率无关的 `hourly_loss_rate`（`1/h`），规模参数默认值改为 `null` 并显式声明属性角色，参考经济参数迁移至 `regional_economics.CN-Mainland`。

## 修订 r3

- 升级为自包含设备原型契约（`ies.device-model` `1.0.0`），新增 `asset_origin: new` 与默认 `CN-Mainland` 参考经济参数。

## 修订 r2

- 配合 v1.8.0 设备内聚经济架构，剥离纯技术模型与造价/电价参数，支持作为存量或新建实例复用。
- 补齐工程参数边界校验与中英文语义说明。

## 修订 r1

- 官方内置基础设备模型首次发布。
