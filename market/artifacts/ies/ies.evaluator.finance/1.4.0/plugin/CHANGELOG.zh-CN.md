# 更新日志 — 官方财务评价器

## 1.4.0 (v2.2.0)

- 在 `monthly_demand` 行元素中新增可选 `peak_step`（首次达峰步号）、`peak_timestamp`（公历 UTC 时间戳）与 `peak_tie_count`（容差内并列达峰步数）。
- 保持 `ies.financial-evaluation@1.0.0` 向后兼容，并与同版 `ies.evaluator.financial_sensitivity@1.0.0` 零扰动档保持精确一致。

## 1.3.2 (v2.1.x)

- 新增按增值税抵扣池共享的中国留抵退税次期抵减附加税计税依据逻辑（`deduct_credit_refunds`，财政部/税务总局公告 2021 年第 28 号）。
- 新增美国 2017 年后一般公司普通 NOL 年度 80% 应税所得抵扣上限（`loss_deduction_limit_ratio`）与无限期结转（`loss_carryforward_indefinite`、可空 `last_usable_year`，26 USC §172）。

## 1.3.1 (v2.0.0)

- 退役 `ies.financial-evaluation@1.0.0` 中已废弃的 `tax_cash.income[].tax` 冗余别名，统一输出 `assessed`。
- 兼容平台版本更新为 `>=2.0.0,<3.0.0`。

## 1.3.0 (v2.0.0)

- 支持比例表 / MACRS 加速折旧（`finance.schedule_depreciation`），复用共享内核 `schedule_period_amount`。
- 兼容平台版本更新为 `>=1.9.0,<3.0.0`。

## 1.2.0 (v1.9.0)

- 适配 1.9.0 自包含设备节点（`source_prototype` 溯源，无旧版 `definition` 字段）。
- 对齐 `ies.evaluator.finance@1.2.0` 与平台 `>=1.9.0,<2.0.0` 契约。

## 1.1.0 (v1.8.0)

- 适配 1.8.0 标准财务事实：按设备端口核算电价/阶梯账单/需量费、按资产 `construction[]`/`maintenance[]` 独立折旧与残值回收，严格隔离账面折旧与所得税开启状态。
- 对齐 `ies.evaluator.finance@1.1.0` 与平台 `>=1.8.0,<2.0.0` 契约。

## 1.0.0

- 首个正式财务正向评价器，确立与求解解耦的独立核算职责。
