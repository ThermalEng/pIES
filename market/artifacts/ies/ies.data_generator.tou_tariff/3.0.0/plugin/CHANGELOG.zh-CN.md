# 更新日志

## 3.0.0

- 按 ADR-0024 B3 将输出格式由 `ies.price-series@1.0.0` 统一为 `ies.device-data@1.0.0`（`price` 列，支持参数化 `unit`）。
- 扩展 `migration` 升级脚本（`migrate.py`，`>=1.0.0,<3.0.0`），支持将 1.x/2.x 数据集生成器配方自动迁移至 3.0.0。

## 2.0.0

- 退役 `data_repeat` 输出模式，移除 `output_mode` 与 `repeat_span` 参数，统一产出全运营期 `data_full` 序列。
- 新增 `migration` 升级脚本（`migrate.py`，`>=1.0.0,<2.0.0`），支持将 1.x 数据集生成器配方自动迁移至 2.0.0。

## 1.0.0
- 随 pIES 1.10.0 首次正式发布 `ies.data_generator.tou_tariff@1.0.0`。
