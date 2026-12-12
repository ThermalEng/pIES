# 朴素末值携载预测器（`ies.predictor.naive@1.0.0`）

![结构与原理示意图](assets/overview.svg)

## 功能介绍

官方向前延伸预测器：读取历史时序窗口末端有限数值，将其作为未来预测时域的确定性基线序列输出（`ies.prediction-output@1.0.0`），适用于稳态演示或作为多模型精度对照基准。

## 阶段契约

- **插件类型**：`predictor`
- **消费契约**：`ies.stage-input@1.0.0`
- **产出契约**：`ies.prediction-output@1.0.0`
- **声明能力**：`prediction.independent`, `prediction.any_target_type`, `prediction.requires_history`

## 可配置参数

本插件无需额外配置调优参数。
