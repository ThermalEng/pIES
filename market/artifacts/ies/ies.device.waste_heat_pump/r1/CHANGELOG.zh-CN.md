# 更新日志 — 余热源热泵

## 修订 r1

- 官方首次发布余热源热泵模型，显式声明 `waste_heat` 余热输入端口与热力学第一定律能量守恒关系（`waste_heat_in[t] = heat_out[t] - electricity_in[t]`）。
- 内置 `CN-Mainland` 默认地区经济参数（设备投资 `1800 CNY/kW`、常规运维 `35 CNY/kW/a`）。
