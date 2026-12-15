# 分时电价参数化合成器（`ies.data_generator.tou_tariff@1.0.0`）

面向 pIES 数据管理的确定性分时电价序列合成插件，输出标准 `ies.price-series` CSV。

- **插件类型**：`data_generator`
- **输入契约**：`ies.data-generator-input@1.0.0`
- **输出契约**：`ies.price-series@1.0.0`（列 `price`，单位 `CNY/kWh` 或 `USD/kWh`）
- **输出模式**：支持 `data_repeat`（单日/单周/365 天平年周期）及支持逐年涨幅的 `data_full`
