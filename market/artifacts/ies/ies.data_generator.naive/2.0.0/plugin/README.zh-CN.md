# 末值携载与趋势展开生成器（`ies.data_generator.naive@2.0.0`）

引用单个上游数据列（`data_raw` / `data_full`），按循环展开或末值携载、比例系数与可选年均增长率生成全运营期 `data_full` 目标设备数据序列（继承上游列名与物理单位）。

- **插件类型**：`data_generator`
- **输入契约**：`ies.data-generator-input@1.0.0`
- **输出契约**：`ies.device-data@1.0.0`（`from_references` 静态继承 `source` 列名与单位）
