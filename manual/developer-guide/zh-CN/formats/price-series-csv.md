# 价格序列 CSV

> 契约标识：`ies.price-series`；目标 `schema_version`：`"1.0.0"`；推荐文件名：`<price-id>.price.csv`

价格序列 CSV 专用于交付能源全运营期价格序列、循环价格基线或作为数据生成器（如 `ies.data_generator.monthly_tou`）输入的单日分时价格曲线。文件可由人工上传、设备原型包导入或由「数据管理」中的数据生成器（`data_generator`，声明产出 `ies.price-series@1.0.0`）生成，经统一格式校验后写入不可变对象引用；序列点数与项目不可变基线（`start_year`、`operation_years`、`resolution`）或整天点数的对应关系在装配、生成器与提交边界核对。

## 文件结构示例

```csv
# schema: ies.price-series
# schema_version: 1.0.0
# resolution: 1h
# unit: CNY/kWh
step,price
0,0.7
1,0.7
2,0.35
```

*(注：示例仅节选片段，正式文件必须包含对应用途所需的完整数据行。)*

## 元数据与表头规范

文件由 `# ` 元数据区、表头与至少一行数据组成（数据区禁止穿插注释，未知或缺失元数据键一律拒绝）：

| 位置 | 规范要求 |
|---|---|
| `schema` | 固定为 `ies.price-series` |
| `schema_version` | 固定为 `"1.0.0"` |
| `resolution` | 采样间隔：`15min` / `30min` / `1h`，须与上传表单一致 |
| `unit` | 价格**纯单位串**（如 `CNY/kWh`；遵循公开单位语法，1–64 字符，禁止携带数值前缀如 `0.35元/kWh`、括号或复合仿射温度单位），须与财务配置引用条目的币种与载体单位一致 |
| 表头 | 严格两列 `step,price`（大小写敏感） |
| `step` 列 | 从 `0` 开始严格 `+1` 连续递增整数 |
| `price` 列 | 有限十进制定点字符串（允许正、零、负值，禁止 `NaN`/`Infinity`），保留原始精度 |

## 上传、引用与物化衔接

1. 上传入口根据 `# schema: ies.price-series` 识别文件，校验合格后写入对象存储并在质量报告返回不透明对象标识 `price_object_id`。
2. 已建设备端口的 `devices.<id>.economics.energy_tariffs.<port>.pricing` 直接通过相对路径 `path` 或对象引用 `ref`（及 `series_meta`：`resolution`、`point_count`、`unit`）绑定价格序列（详见[三类能源定价方式](assembly-yaml.md#三类能源定价方式-pricing)）：
   - 用于端口分时序列（`time_series`）时，`data_repeat` 须为完整单日、单周或 365 天平年固定周期基线，物化时从 `step=0` 起按固定周期纯取模循环展开（$y[t] = b[t \bmod L]$），不做隐式插值、2 月 29 日补点或删点；凡需按 1～12 月分月典型日展开、精确公历跨闰年对齐或逐年涨跌的价格序列，须在「数据管理」通过数据生成器（如 `ies.data_generator.monthly_tou`）显式产出 `data_full`，其实长须严格等于项目计算基线（`start_year`、`operation_years`、`resolution`）确定的全运营期总步数。
3. 计价时按已物化序列与同轴能量逐点相乘求和（`Σ price[t] * e[t]`），正/零/负价按价格条目的 `direction`（`purchase` / `sale`）统一决定会计记账符号。
