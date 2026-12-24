# 更新日志

## 2.0.0

- 退役 `data_repeat` 输出模式，移除 `output_mode` 与 `repeat_span` 参数，统一产出全运营期 `data_full` 序列。
- 新增 `migration` 升级脚本（`migrate.py`，`>=1.0.0,<2.0.0`），支持将 1.x 数据集生成器配方自动迁移至 2.0.0。

## 1.0.0

- 首次发布 `ies.data_generator.resample@1.0.0`，支持 `15min`、`30min` 与 `1h` 之间的显式升采样（`step_hold`、`linear`、`split_equal`）与降采样（`mean`、`sum`、`max`、`min`）。
