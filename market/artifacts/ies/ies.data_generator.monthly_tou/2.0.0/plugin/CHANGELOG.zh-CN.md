# 更新日志

## 2.0.0

- 按 ADR-0024 B3 将输入（`data_raw`）与输出（`data_full`）格式由 `ies.price-series@1.0.0` 统一为 `ies.device-data@1.0.0`。
- 新增 `migration` 升级脚本（`migrate.py`，`>=1.0.0,<2.0.0`），支持将 1.x 数据集生成器配方自动迁移至 2.0.0。

## 1.0.0

- 首次发布：将 1～12 月单日 `ies.price-series` 典型日曲线按公历每月天数（含闰年 2 月 29 日）、同币种兼容单位换算及可选年均涨幅展开为全运营期 `data_full` 价格序列。
