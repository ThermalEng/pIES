# 多户账单与绿电归属评价器（`ies.evaluator.multi_tenant_ledger@1.0.0`）

![结构示意图](assets/overview.svg)

## 概述

后置确定性多户分账、688 号文分时绿电归属与共享储能跨年结转复核评价器（输出 `ies.evaluation-report@1.0.0`）。

核心核算规则（严格遵循配方 6 与基准 A）：
- **期初零洗绿**：$t=0$ 之前的全部储能期初荷电量（`initial_soc * capacity_kwh`）100% 归入普通非绿网电库存，期初本地绿电与外购绿电库存严格为 `0.0 kWh`。
- **混合库存无偏池化（默认 `pro_rata`）**：混合储能默认按步初电芯各来源库存占比同比例出库，并并列对照 `green_priority`（单步最大可交付本地绿电上限）及可选的 `solution.system_series` 求解器线性分源结果。
- **688 号文对内分户归属**：每时间步到户交付的本地绿电、外购绿电与普通网电，严格按各法人租户当步实际用电量占比 $L_u[t] / \sum_v L_v[t]$ 分配。
- **物理能量闭合且零重复计量**：并列输出项目物理自发自用量、到户交付绿电量、储能充放往返损耗及年初/年末分源库存结转差 $\Delta E_{s,y}$。
- **逐年结转合规硬判据**：逐年达标严格按选定出库规则连续结转复核值判定；任一运营年低于目标红线即显式标红判当前方案未通过（`FAIL`），绝不以线性分源可行解冒充达标。
- **园区合并口径零差额抵销**：输出各法人租户明细账单与园区运营方内部应收/租户内部应付合并抵销表，内部结算合并净额严格恒等于 `0.00`。

## 阶段契约

- **类型**：`evaluator`
- **消费契约**：`ies.engineering-solution@1.0.0`
- **产出契约**：`ies.evaluation-report@1.0.0`
- **声明指标**：
  - `audit_compliance_status`（`1`）
  - `failed_years_count`（`1`）
  - `total_local_green_self_consumed_kwh`（`kWh`）
  - `total_delivered_local_green_kwh`（`kWh`）
  - `total_delivered_local_green_alt_rule_kwh`（`kWh`）
  - `total_storage_round_trip_loss_kwh`（`kWh`）
  - `final_local_green_carryover_kwh`（`kWh`）
  - `total_tenant_demand_kwh`（`kWh`）
  - `overall_delivered_green_share_pct`（`%`）
  - `overall_self_consumption_rate_pct`（`%`）
  - `total_tenant_bills`（`CNY`）
  - `consolidated_internal_settlement_net`（`CNY`）
