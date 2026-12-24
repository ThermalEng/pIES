# ies.data_generator.resample（跨分辨率时间序列重采样生成器）

pIES `1.10.0` 官方确定性跨分辨率数据生成器插件，零私有 SDK 依赖，断网隔离执行。

## 功能特性

- 接受任意合法分辨率（`15min` / `30min` / `1h`）的上游设备数据列（`data_raw` / `data_full`），显式重采样为项目基线分辨率并产出全运营期 `data_full` 序列；
- **升采样（粗→细）**支持 `step_hold`（阶跃保持，适用功率/温度）、`linear`（线性插值）与 `split_equal`（等分守恒，适用步长累计能量）；
- **降采样（细→粗）**支持 `mean`（算术均值，适用功率/温度）、`sum`（求和守恒，适用步长累计能量）、`max` / `min`（极值）；
- 输出列与物理单位自动继承上游声明（`from_references`），可直接作为下游 `naive` / `seasonal_joint` 的上游节点串联使用。
