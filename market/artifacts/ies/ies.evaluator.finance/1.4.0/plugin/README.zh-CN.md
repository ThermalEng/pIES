# 官方财务评价器（`ies.evaluator.finance@1.4.0`）

![结构与原理示意图](assets/overview.svg)

## 功能介绍

官方项目视角正向财务评价器（v1.4.0）：直接消费冻结标准工程解与设备/财税事实，独立正向核算增值税抵扣池、无池销售税、企业所得税、直线与比例表/MACRS 加速折旧及期末残值回收，输出 NPV、IRR、静态/动态回收期与完整分年现金流（`ies.financial-evaluation@1.0.0`），并在 `monthly_demand` 中输出可选首次达峰步号（`peak_step`）、公历时间（`peak_timestamp`）及容差内并列达峰步数（`peak_tie_count`）。

## 阶段契约

- **插件类型**：`evaluator`
- **消费契约**：`ies.engineering-solution@1.0.0`
- **产出契约**：`ies.financial-evaluation@1.0.0`
- **声明能力**：`evaluator.engineering_solution`, `evaluator.financial_evaluation`, `evaluator.project_investment`, `finance.schedule_depreciation`

## 可配置参数

本插件无需额外配置调优参数。
