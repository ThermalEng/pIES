# 多列公式合成生成器（`ies.data_generator.formula@1.0.0`）

引用 1..K 个等长、同分辨率的上游数据列（支持 `data_raw` 或 `data_full`，不允许不同长度混算），按自定义数学公式逐时间步求解目标数据列；支持内置日历时间变量（`step`、`hour_of_day`、`day_of_year`、`month`、`year`）与安全白名单数学/条件函数（`abs`、`min`、`max`、`clip`、`round`、`floor`、`ceil`、`sqrt`、`pow`、`exp`、`log`、`sin`、`cos`、`if_else`）。

- **插件类型**：`data_generator`
- **输入契约**：`ies.data-generator-input@1.0.0`
- **输出契约**：`ies.device-data@1.0.0`（输出列名与单位取自 `output_column` / `output_unit`，`source_mode` 按输入列自动推导）
