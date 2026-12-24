# 更新日志 — 经济调度迭代算法

## 1.1.1

- 要求 `/work/in` 提供 `series_manifest.devices`，移除已退役的 `materialized` / `sequences.json` 回退。
- 将内置 `dispatch_loop` 自测输入夹具从 `materialized` 迁移至 `series_manifest`。

## 1.1.0

- 适配 1.9.0 自包含设备节点（依据内联 `interfaces` 识别设备角色，脱离 `source_prototype` 依赖）及平台物化序列输入。

## 1.0.1

- 补充参数工程语义与收敛残差流式进度上报。

## 1.0.0

- 初始参考单段经济调度算法。
