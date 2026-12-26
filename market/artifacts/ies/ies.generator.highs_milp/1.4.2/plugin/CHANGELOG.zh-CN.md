# 更新日志 — HiGHS MILP 求解包生成器

## 1.4.2 (v2.1.x)

- 新增按增值税抵扣池共享的中国留抵退税次期抵减附加税计税依据逻辑（`deduct_credit_refunds`，财政部/税务总局公告 2021 年第 28 号）。
- 新增美国 2017 年后一般公司普通 NOL 年度 80% 应税所得抵扣上限（`loss_deduction_limit_ratio`）与无限期结转（`loss_carryforward_indefinite`、可空 `last_usable_year`，26 USC §172）。

## 1.4.1 (v2.0.0)

- 移除已退役的清单字段 `advanced.streaming_bundle` 与所得税事实冗余别名 `tax_cash.income[].tax`。
- 默认财务评价器引用更新为 `ies.evaluator.finance@1.3.1`，兼容平台版本更新为 `>=2.0.0,<3.0.0`。

## 1.4.0 (v2.0.0)

- 支持比例表 / MACRS 加速折旧（`finance.schedule_depreciation`）与无抵扣池销售税科目。
- 默认财务评价器引用更新为 `ies.evaluator.finance@1.3.0`。
- 兼容平台版本更新为 `>=1.9.0,<3.0.0`。

## 1.3.1 (v1.9.0)

- 优化按月阶梯电价分段变量与上界缩放策略，改善不同计费单位（如 kWh 与 GWh）下的 MPS 矩阵数值条件并保障 `on_demand_mutex` 加速路径可行性。

## 1.3.0 (v1.9.0)

- 适配 1.9.0 自包含设备节点（`source_prototype` 溯源，无旧版 `definition` 字段）。
- 统一使用 `compatibility.pies: >=1.9.0,<2.0.0` 契约并更新默认财务评价器为 `ies.evaluator.finance@1.2.0`。

## 1.2.0 (v1.8.0)

- 全面切换至设备内聚经济模型：多科目 `construction[]`、三态混合 `maintenance[]`、已建端口分时/阶梯电价与按月需量费。
- 新增严格凸阶梯单调压紧认证与可选建零流量证明；非凸或未认证阶梯自动回退精确分段编码。
- 统一使用 `compatibility.pies: >=1.8.0,<2.0.0` 契约。

## 1.1.0

- 增强符号消元、直接数组化构模与按需互斥结构提示。
