# 分时电价参数化合成器（`ies.data_generator.tou_tariff@3.0.0`）

面向 pIES 数据管理的确定性分时电价序列合成插件，输出标准 `ies.device-data` CSV。

- **插件类型**：`data_generator`
- **输入契约**：`ies.data-generator-input@1.0.0`
- **输出契约**：`ies.device-data@1.0.0`（列 `price`，单位 `CNY/kWh`、`USD/kWh`、`EUR/kWh`、`JPY/kWh` 或 `GBP/kWh`）
- **输出模式**：支持逐年涨幅的全运营期 `data_full` 价格序列
