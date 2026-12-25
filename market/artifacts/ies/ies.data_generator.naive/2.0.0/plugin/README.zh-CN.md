# 周期循环展开生成器（`ies.data_generator.naive@2.0.0`）

引用单个上游数据列（`data_raw` / `data_full`），按周期循环铺满项目全运营期（`data_full`），支持全局比例系数与可选逐周期增长（周期可选天、周、年并设置每周期倍数；启用时要求增长周期为原始输入数据长度的整数倍）。

- **插件类型**：`data_generator`
- **输入契约**：`ies.data-generator-input@1.0.0`
- **输出契约**：`ies.device-data@1.0.0`（`from_references` 静态继承 `source` 列名与单位）
