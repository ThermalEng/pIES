# 典型负荷参数化合成器（`ies.data_generator.sample_load@1.0.0`）

面向 pIES 数据管理的确定性参数化电负荷合成插件，替代旧版硬编码内置样例入口。

- **插件类型**：`data_generator`
- **输入契约**：`ies.data-generator-input@1.0.0`
- **输出契约**：`ies.device-data@1.0.0`（单列 `electricity_demand`，单位 `kW`）
- **输出模式**：支持 `data_repeat`（单日/单周/365 天平年周期）及按项目基线公历对齐并支持年增长率的 `data_full`
