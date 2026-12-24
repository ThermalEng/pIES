# 更新日志

## 2.0.0

- 退役 `data_repeat` 输出模式，移除 `output_mode` 与 `repeat_span` 参数，统一产出全运营期 `data_full` 序列。
- 新增 `migration` 升级脚本（`migrate.py`，`>=1.0.0,<2.0.0`），支持将 1.x 数据集生成器配方自动迁移至 2.0.0。

## 1.0.0
- 随 pIES 1.10.0 发布 `ies.data_generator.seasonal_joint@1.0.0`，替代已退役的 `ies.predictor.seasonal_joint`。
