# 季节性多列联合数据生成器（`ies.data_generator.seasonal_joint@2.0.0`）

引用 `1..K` 个上游数据列（支持源数据集与上游生成器列），按同相位季节均值与近期平滑趋势联合生成多列标准 `ies.device-data` CSV，静态继承各列物理单位并支持可选输出列重命名。

- **插件类型**：`data_generator`
- **输入契约**：`ies.data-generator-input@1.0.0`
- **输出契约**：`ies.device-data@1.0.0`（`from_references` 静态推导 `series_list` 多列与单位）
