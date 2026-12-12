# 季节性联合多目标预测器（`ies.predictor.seasonal_joint@1.0.1`）

![结构与原理示意图](assets/overview.svg)

## 功能介绍

确定性季节性滑动平均多目标联合预测器：结合同相位历史周期均值与近期平滑趋势（由 `season_length`、`seasonal_weight`、`smoothing_window` 控制），支持单批联合处理电/热/冷多条序列。

## 阶段契约

- **插件类型**：`predictor`
- **消费契约**：`ies.stage-input@1.0.0`
- **产出契约**：`ies.prediction-output@1.0.0`
- **声明能力**：—

## 可配置参数

| 参数名 | 类型 | 默认值 |
|---|---|---|
| `season_length` | `integer` | `24` |
| `seasonal_weight` | `number` | `0.7` |
| `smoothing_window` | `integer` | `3` |
