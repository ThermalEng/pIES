# 更新日志 — HiGHS 求解器

## 1.16.2

- 移除已退役的清单字段 `advanced.streaming_bundle`，兼容平台版本更新为 `>=2.0.0,<3.0.0`。

## 1.16.1

- 升级至 HiGHS 1.16.1 与 `hipo` 稀疏内点引擎；优化 Crossover 后选解封存口径与长周期内存控制。
- 支持两成员 MPS SOS1 精确零界分支与 `acceleration: off` 对照路径。

## 1.7.3

- 初始官方 HiGHS 容器求解阶段实现。
