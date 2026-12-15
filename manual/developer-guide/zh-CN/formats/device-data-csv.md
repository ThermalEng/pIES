# 设备数据 CSV

> 契约标识：`ies.device-data`；目标 `schema_version`：`"1.0.0"`（`1.10.0` 生效目标契约）；推荐文件名：`<dataset-id>.data.csv`

设备数据 CSV 用于向兼容设备的 `predefined` 接口或「数据管理」内的数据生成器（`data_generator`）提供带采样间隔、显式列单位与连续 `step` 的设备无关时序输入（**不绑定特定设备类型 ID**，已退役 `# device_id` 元数据键）。文件可由人工上传、设备原型包（`.device.zip`）导入或由数据生成器产出；平台在导入、生成校验与装配边界仅做严格校验与显式物理单位量纲换算，不做隐式插值、重采样或自动补点。

## 文件结构示例

```csv
# schema: ies.device-data
# schema_version: 1.0.0
# dataset_id: deyang_campus_weather_load_2025
# source_mode: data_repeat
# resolution: 1h
# unit.solar_irradiance: W/m2
# unit.ambient_temp: °C
step,solar_irradiance,ambient_temp
0,0.0,8.4
1,0.0,7.9
2,0.0,7.5
```

*(注：示例仅节选前 3 行，正式文件必须满足对应 `source_mode` 的完整行数要求；单列与多列数据集采用同一契约。)*

## 文件布局与元数据

文件自上而下依次为：`# ` 开头的元数据区（每个键最多出现一次）、一行 CSV 表头、以及数据区（数据区不允许穿插注释；普通备注可使用 `# note.<name>:` 置于元数据区）。

| 元数据键 | 必填 | 说明 |
|---|---|---|
| `schema` | 是 | 固定为 `ies.device-data` |
| `schema_version` | 是 | 固定为 `"1.0.0"` |
| `dataset_id` | 是 | 稳定数据集标识 |
| `source_mode` | 是 | 数据来源模式：`data_repeat`、`data_full` 或 `data_raw`（已退役 `data_predict`；`constant` 直接在节点绑定内填标量值，无 CSV） |
| `resolution` | 是 | 采样间隔（`15min`、`30min` 或 `1h`），绑定项目时必须与 `project_baseline.resolution` 一致 |
| `unit.<column>` | 是 | 每个数据列 `<column>` 的显式**纯单位串**（遵循设备模型公开单位语法：1–64 字符、禁括号与数值前缀、`°C`/`F` 仅独立使用、温差复合单位使用 `K`），绑定时须与目标 `predefined` 接口 `unit` 量纲兼容 |
| `prepared` | 否 | 可选，`true` 表示已组装的步序列，同时须声明 `point_count` |
| `point_count` | 条件必填 | 仅用于 `prepared: true`，须与实际数据行数相等 |

*(注：旧版 `# device_id` 已彻底退役，出现未知核心元数据键包括 `# device_id` 时按契约未知字段直接拒绝。)*

## CSV 方言、多列表头与端口量纲列匹配

- **编码与格式**：UTF-8（无 BOM）、LF 换行、英文逗号分隔（RFC 4180 转义）、英文句点小数点；布尔值写 `true`/`false`。
- **严禁缺失与非有限值**：禁止空单元格、`NaN`、`Inf`/`Infinity`、区域化千分位分隔符及电子表格公式。
- **表头与序列连续性**：第一列固定为 `step`，必须从 `0` 开始严格以步长 `+1` 连续递增；其后包含 `1..K` 个互不重复的数据列名（小写标识符 `^[a-z][a-z0-9_]*$`，且不得与 `step` 重名），每个数据列必须在元数据区恰好声明一次 `# unit.<column>`（拒绝未声明单位的数据列或指向不存在列的 `# unit.*`）。
- **无 `device_id` 耦合的端口列匹配与单位换算规则**：同一份数据集可同时绑定到项目内任意多个设备节点的兼容 `predefined` 接口，通过 `predefined_interfaces.<iface>` 的可选 `column` 字段确定目标数据列：
  1. **显式指定 `column`**：读取 CSV 中名为 `<column>` 的数据列（不存在时阻断报错）；
  2. **省略 `column` 且 CSV 仅含 1 个数据列**：自动绑定该唯一数据列（**不要求 CSV 列名与目标接口 ID `<iface>` 同名**，例如 `step,power` 的 `MW` 负荷文件可直接绑定到名为 `electricity_demand` 且单位为 `kW` 的任意负荷接口）；
  3. **省略 `column` 且 CSV 含 2 个及以上数据列**：默认按与接口同名的列 `<iface>` 匹配；若 CSV 不含同名列，装配校验直接返回缺列诊断，提示显式指定 `column`；
  4. **量纲兼容与自动单位换算**：装配边界核对 `# resolution == project_baseline.resolution`、`# source_mode == mode` 且所选列 `# unit.<column>` 与目标接口 `interfaces.<iface>.unit` **物理量纲兼容**（如 `MW` 与 `kW`、`°C` 与 `K`）；物化阶段将序列精确换算至目标接口单位（及内部 SI 单位），并在换算后核对目标接口的 `valid_range`。

## 来源模式覆盖与物化对齐

不同来源在装配与物化阶段分别满足以下覆盖约定：

| 模式 | 文件输入覆盖要求 | 装配绑定与计算阶段物化行为 |
|---|---|---|
| `constant` | 无 CSV 文件，在节点 `predefined_interfaces` 绑定中直接给标量值 | 展开为全周期等值连续序列 |
| `data_repeat` | 完整连续的 1 日、1 周或 365 天平年固定周期序列（不设独立周期字段，整份文件即重复基线；366 天闰年实测文件可作单年闰年项目的 `data_full` 或作 `data_raw` 交由数据生成器加工） | 从 `step=0` 起按固定周期纯取模循环展开（$y[t] = b[t \bmod L]$）至项目基线全运营期总步数；平台不做隐式插值、2 月 29 日补点或删点，需精确公历跨闰年对齐、季节变化或逐年增长的序列须由数据生成器显式产出 `data_full` |
| `data_full` | 必须从 `step=0` 起原样覆盖由项目不可变基线 `start_year`、`operation_years` 与 `resolution` 唯一推导的全运营期总步数（项目上传、数据生成及装配边界直接核对） | 原样直接消费，不循环、不截断、不外推 |
| `data_raw` | 从 `step=0` 起连续递增的任意正整数长度（行数 $\ge 1$）原始或中间参考序列 | **仅允许在「数据管理」作为数据生成器（`data_generator`）的上游列引用输入或中间生成产物，禁止直接绑定至装配设备 `predefined_interfaces` 参与优化求解** |

不同设备的原始来源在物化前不要求文件行数相同；进入计算阶段物化后，所有序列统一对齐至项目基线分辨率与全运营期连续 `step`。

## 上传入口识别（`POST …/datasets/{id}/versions`）

数据集上传依据 `# schema:` 分派校验 `ies.device-data` 或 `ies.price-series`（缺失或未知的标记返回 `DATA-META-003`）：

- 当 `# schema: ies.device-data` 时，按本页规范校验 `# resolution` 与上传请求一致、`# source_mode` 合法、`step` 自 `0` 连续、数据单元格非空且有限、包含 `1..K` 个数据列且每列一对一声明合法 `unit.<列>`（违规返回 400 `DATA-VAL-001`）；当 `# schema: ies.price-series` 时，按[价格序列 CSV](price-series-csv.md) 独立契约校验（使用 `# unit` 单一价格单位与 `step,price` 双列表头，不套用本页的 `unit.<列>`、`source_mode` 或 `column` 规则）。
- 上传时检查原始 `data_repeat` 是否覆盖完整 1 日、1 周或 365 天平年固定周期（与[价格序列 CSV](price-series-csv.md) 统一，不按项目起始年切换 366 天）；`data_full` 直接按当前项目不可变基线 `(start_year, operation_years, resolution)` 核对总步数；`data_raw` 仅要求至少 1 行连续有效数据（含 366 天闰年原始实测文件）。
- `prepared: true` 文件在上传时核对 `point_count` 与实际数据行数。
- 可在版本 `provenance.conversion_note` 记录来源和转换说明；由数据生成器整体拓扑生成产出的版本则在 `provenance.generator_generation` 固化 `{plugin_ref, parameters, upstream_versions}`。复制项目、从设备原型导入初始序列以及导入导出项目包均完整保留来源溯源。
- 具体节点端口、`column` 量纲与 `source_mode`（限 `data_repeat` 与 `data_full`，拒绝 `data_raw`）的匹配关系在项目装配节点绑定入口核对；单个数据集可被同一项目内多个设备节点及下游数据生成器共享引用。

质量概览读取已保存的原始步序列。对齐项目起始年的完整 `data_full` 按公历自然月统计。标准 365 天 `data_repeat` 使用平年月界，`data_raw` 原始参考序列以相对步展示。质量概览中的零值和恒定段用于提示，结构和计算绑定按各自契约校验。

## 常见拒绝原因与处理

| 问题 | 处理方式 |
|---|---|
| `step` 缺口、重复或倒序 | 阻断并定位行号，须修复源文件后重新上传版本 |
| 携带已退役的 `# device_id` 或其他未知元数据键 | 阻断，移除 `# device_id`，备注信息改用 `# note.*:` |
| `data_repeat` 非完整 1 日/1 周/365 天固定周期长度，或 `data_full` 不等于项目基线全运营期总步数 | 阻断，补齐完整固定周期长度，或以 `data_raw` 上传并经数据生成器显式产出目标 `data_full` / `data_repeat` |
| 将 `data_raw` 原始参考序列直接绑定到设备 `predefined_interfaces` | 阻断，`data_raw` 仅可作为数据生成器输入，须经数据生成器产出 `data_repeat` 或 `data_full` 后再绑定设备 |
| 分辨率与项目基线不匹配、或换算后数值超出端口 `valid_range` | 阻断，在外部预处理修正后形成新数据版本 |
| 所选列单位与目标端口量纲不兼容（如需要功率 `kW` 却提供能量 `kWh`） | 阻断，核对所选 `column` 与设备接口物理量纲 |
| 多列 CSV 省略 `column` 且无与端口同名的列 | 阻断，在 `predefined_interfaces.<iface>.column` 显式选择数据列 |
