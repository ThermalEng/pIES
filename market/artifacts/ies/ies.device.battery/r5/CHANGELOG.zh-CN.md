# 更新日志 — 电池储能

## 修订 r5

- 将双向 `electricity` 端口拆分为独立的非负充电端口 `charge_in`（`in`）与放电端口 `discharge_out`（`out`），直接支持按端口电量计费（`interface_flow` 循环磨损、放电补贴）与跨交直流母线耦合，并移除冗余内部变量 `charge`/`discharge` 及 `power_balance` 方程。
- 新增 `charge_power_ratio`（范围 `[0.1, 1.0]`，默认 `1.0`）与 `charge_power_limit` 方程（`charge_power_margin[t] = rated_power_kw * charge_power_ratio - charge_in[t]`），在单一双向 PCS 功率下支持非对称充放倍率。
- 新增预定义接口 `capacity_retention`（`environment`，单位 `1`，默认 `constant: 1.0`），按 `min_soc/max_soc * capacity_kwh * capacity_retention[t]` 缩放可用能量边界以支持多年容量衰减建模。
- 修正 r4 文档勘误：同步 `README` 中 `capacity_kwh` 与 `rated_power_kw` 默认值为 `null`、补充 `regional_economics.CN-Mainland` 及禁止叠加计提 `interface_flow` 循环磨损与第 10 年整包换芯的说明，并更新示意图与完整修订记录。

## 修订 r4

- 将 `capacity_kwh` 与 `rated_power_kw` 默认值调整为 `null`，补全属性角色（`sizing` / `technical`），并将参考经济参数迁移至 `regional_economics.CN-Mainland`。

## 修订 r3

- 升级为自包含设备原型契约（`ies.device-model` `1.0.0`），新增 `asset_origin: new` 与默认 `CN-Mainland` 参考经济参数。

## 修订 r2

- 配合 v1.8.0 设备内聚经济架构，剥离纯技术模型与造价/电价参数，支持作为存量或新建实例复用。
- 补齐工程参数边界校验与中英文语义说明。

## 修订 r1

- 官方内置基础设备模型首次发布。
