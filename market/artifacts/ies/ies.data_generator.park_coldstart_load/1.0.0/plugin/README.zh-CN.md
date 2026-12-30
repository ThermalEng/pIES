# 园区冷启动多能负荷合成器（`ies.data_generator.park_coldstart_load@1.0.0`）

面向前期缺乏 8,760 小时实测曲线的新建或滚动开发产业园区，基于企业清册、行业班次模板、同时使用系数与分年入驻率，确定性合成与项目公历基线对齐的电/热/冷逐时负荷序列（`electricity_demand`、`heat_demand`、`cooling_demand`，单位均为 `kW`）。

## 核心能力
- **企业清册与 6 类行业班次模板**：内置单班制造、两班制造、连续流程工业、办公研发、冷链物流、智算/数据中心 6 类标准日内班次与季节规律。
- **同时率与分期入驻爬坡**：支持园区级 `simultaneity_factor`、企业级 `entry_year` / `ramp_years`、园区级 `phased_occupancy_rates` 与 `annual_growth_rate`。
- **历史月账单偏差校核**：可选填入 12 个月历史电/热/冷电量或最大需量账单数组，自动在 `# note.*` 注释头中写出逐月偏差百分比、全年总偏差与最大绝对偏差摘要。
- **合成输入显式披露**：自动写入 `# note.synthetic: true`、首年各能种总量与峰值及核心假设说明。
