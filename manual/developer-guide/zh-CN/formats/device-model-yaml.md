# 设备模型 YAML 与设备原型包

> 契约标识：`ies.device-model`；目标 `schema_version`：`"1.0.0"`（`1.9.0` 生效目标契约）；推荐文件名：单文件 `<device-id>.device.yaml`，完整原型包 `<device-id>-r<revision>.device.zip`

`ies.device-model` 定义可复用的**自包含工程设备原型**，与项目装配中的设备节点（`assembly.devices.<instance_id>`）结构同构：除稳定身份与分类元数据（`device`）、非时变技术参数（`properties`）、五类序列接口（`interfaces`）和受限声明式技术方程（`equations`）外，允许可选携带默认资产属性（`asset_origin`）、按地区分键的经济预设（`regional_economics`）与无时间轴耦合的默认预定义接口绑定（`predefined_interfaces`，支持 `constant` 常数或 `monthly` 12 月历表），并可通过 `.device.zip` 原型包附带双语说明文档与原理示意图（设备原型与项目时序数据彻底解耦，禁止在 `.device.zip` 中捆绑 `data/*.csv`）。

设备原型不设单设备语义版本（由稳定命名空间 ID 与正整数发布 `revision` 标识），退役未实例化模板 `inputs` 与项目私有 `_N` 模型表。原型文件中**严禁**内嵌地区具体增值税率、折旧制度、评价期/折现率假设、求解精度、算法选择或任何可执行代码路径。

## 完整自包含原型示例

```yaml
schema: ies.device-model
schema_version: "1.0.0"

device:
  id: acme.device.heat_pump
  names:
    zh-CN: 工业空气源热泵
    en-US: Industrial Air-Source Heat Pump
  category: conversion
  tier: specialized
  tags:
    - heat-pump
    - electrification

asset_origin: new

properties:
  rated_heat_kw:
    value: 1000
    unit: kW
    valid_range:
      minimum: 0
      maximum: 10000
  cop:
    value: 3.2
    unit: "1"
    valid_range:
      minimum: 1
      maximum: 10

interfaces:
  electricity_in:
    type: in
    carrier: electricity
    unit: kW
    valid_range:
      minimum: 0
      maximum: null
  heat_out:
    type: out
    carrier: heat
    unit: kW
    valid_range:
      minimum: 0
      maximum:
        property_ref: rated_heat_kw

equations:
  variables: {}
  relations:
    - id: heat_conversion
      expression: "heat_out[t] = electricity_in[t] * cop"

predefined_interfaces: {}

regional_economics:
  CN-Mainland:
    price_basis: tax_inclusive
    construction:
      - id: equipment
        tax_category: equip_10y
        linear:
          - property: rated_heat_kw
            unit_cost: {value: "1450", unit: CNY/kW}
    maintenance:
      - id: routine_om
        kind: annual_constant
        tax_category: om_service
        property: rated_heat_kw
        unit_cost: {value: "28", unit: CNY/kW/a}

extensions: {}
```

## 顶层字段

顶层采用闭合 Schema（拒绝未知核心字段及已退役的 `inputs`）：前六项为必填字段（无内容时写 `{}` 或 `[]`），后四项为可选同构预设与扩展字段。

| 字段 | 必填 | 作用与约束 |
|---|---|---|
| `schema` | 是 | 固定为 `ies.device-model` |
| `schema_version` | 是 | 固定为 `"1.0.0"` |
| `device` | 是 | 设备身份与设备库分类元数据 `{id, names, category, tier?, tags?}` |
| `properties` | 是 | 不随时间变化的标量技术参数定义 |
| `interfaces` | 是 | 随计算步变化的五类序列端口定义 |
| `equations` | 是 | `properties`、接口序列与内部状态变量之间的受限声明式关系 |
| `asset_origin` | 否 | 默认资产属性：`existing`（已建/虚拟边界）或 `new`（新建）；省略时规范化为 `new`，**当 `regional_economics` 非空时必须显式声明** |
| `predefined_interfaces` | 否 | 对部分或全部 `predefined` 端口的默认来源绑定（允许 `{mode: constant, value}` 或 `{mode: monthly, values: [12 个有限数值]}`；省略等价于 `{}`；时序序列在项目数据管理中绑定） |
| `regional_economics` | 否 | 按地区分键的多地区默认经济预设 `{<region_code>: {price_basis, construction?, maintenance?, energy_tariffs?}}`（已退役旧单块 `economics`），严格遵守 `existing` / `new` 二分规则 |
| `extensions` | 否 | 命名空间化扩展区（省略等价于 `{}`，不得改变核心计算或安全语义） |

## `device` 身份与设备库分类元数据

| 子字段 | 必填 | 取值规则与语义 |
|---|---|---|
| `id` | 是 | 稳定小写命名空间字符串 `^[a-z0-9]+([._-][a-z0-9]+)*$`（遵循[稳定命名空间与所有权规则](../customization-center.md#稳定命名空间与所有权规则)：本地入库与离线导入同时接受四段式个人原型 `user.<public_namespace>.device.<slug>` 与三段式 `<publisher>.device.<slug>`，公共市场投稿与发布仅接受三段式 `<publisher>.device.<slug>`；不含单设备语义版本或项目实例后缀） |
| `names` | 是 | 本地化显示名 `{zh-CN?, en-US?}`，至少提供一个非空语种，不参与方程引用 |
| `category` | 是 | 6 大固定工程功能分类闭合枚举（单文件 `.device.yaml` 与 `.device.zip` / 市场投稿统一必填，不设静默默认值或第七类）：<br>• `boundary`：外部边界与交易（电网、气网、热网及虚拟购售边界）<br>• `generation`：发电与可再生能源（光伏、风机、出力曲线电源）<br>• `conversion`：能量转换与耦合（热泵、热电联产、燃气/电锅炉、制冷机）<br>• `storage`：储能与蓄能（电化学储能、蓄热、蓄冷、储氢）<br>• `load`：终端负荷（电、热、冷、蒸汽负荷）<br>• `network`：传输与网络（管道、母线联络、变压与输配环节） |
| `tier` | 否 | 设备通用度分层（省略默认为 `generic`）：<br>• `generic`：**基础通用原型**（标准物理方程与通用边界，适合作为跨项目基础建模积木）<br>• `specialized`：**专有预制原型**（带特定厂家型号、园区/地区分时电价、项目询价造价或地方典型年序列的预制件；从项目画布「另存为设备库原型」时默认置为 `specialized`） |
| `tags` | 否 | 自由检索标签列表 `string[]`（省略默认为 `[]`；最多 16 项去首尾空白的非空短字符串，单项不超过 32 个字符，禁止重复） |

能源介质集合（`carriers`）、默认资产属性、是否含默认经济参数以及支持地区列表（`supported_regions`）由平台从 `interfaces` 与 `regional_economics` 自动派生，不在 `device` 内手工重复维护。

## `properties`

`properties` 的键为稳定属性 ID（不含 `__` 的小写标识符），每项包含 `value`、`unit` 及可选 `role`、`valid_range`、`engineering_semantics`：

```yaml
properties:
  rated_heat_kw:
    value: 1000
    unit: kW
    role: sizing
    valid_range:
      minimum: 0
      maximum: 10000
  efficiency:
    value: 0.9
    unit: "1"
    role: technical
    valid_range:
      minimum: 0
      maximum: 1
```

- `value` 必须为有限 JSON 标量（`number` / `boolean` / `string`，由值本身确定类型，无额外类型标签字段）或 `null`（表示**未设置**）：
  - 通用设备原型（`tier: generic`）只预设本征/物理/效率常量，规模与容量类属性统一置为 `value: null`，不猜测项目级装机规模；专有/厂商型号原型（`tier: specialized`）仍可填写具体额定容量。
  - 当 `value` 为 `null` 时，设备原型入库阶段跳过数值范围越界校验，`valid_range` 继续表达物理有效域，且 `interfaces`/`equations.variables` 中的 `valid_range.*.property_ref` 与 `regional_economics` 线性属性引用保持符号有效；拖入项目画布后，若该属性在装配中被引用，须在项目节点填写具体数值或由 `planning.variables` 接管（见[装配 YAML](assembly-yaml.md#自包含设备节点与预定义来源)）。
- `unit` 必须显式声明且为**纯单位串**（来自公开单位词汇，去首尾空白后 1–64 字符，无量纲填 `"1"`）：允许连乘分隔符 `·`/`*`、中文乘数前缀（`百`/`千`/`万`/`亿`）与连续除法（`a/b/c` 按 `a/(b·c)` 归一），别名按公开词表优先级归一（例如 `度` 指 `kWh`），禁止括号、空段、未知符号或夹带数值前缀（如 `25 °C`、`0.35元/kWh` 属于数量文本，不可直接填入 `unit` 字段）。带偏移的仿射温度单位（`°C`/`℃`/`C`/`F`）仅允许独立出现，温差相关复合单位须使用绝对温标 `K`（如 `kW/K` 合法，`kW/°C`、`°C/h`、`kW/F` 均拒绝）。
- `role`（可选）：属性角色分类枚举 `sizing` / `technical` / `constant`，用于向画布与经济编辑器传达参数工程角色（完全向后兼容，未标注时行为与既有模型一致）：
  - `sizing`：规模/容量参数（如额定功率、装机容量、储能量）。当设备任意属性声明了 `role` 时，建设费与维护费的「按规模乘算」计费基准下拉框仅列出 `role: sizing` 属性，画布节点主容量展示亦优先选用首个 `sizing` 属性；
  - `technical`：可调技术性能参数（如效率、COP、爬坡率、初始荷电状态）；
  - `constant`：物理或参考常数（如标准测试辐照度 `reference_irradiance`、参考温度、燃料低位热值等，不参与经济规模乘算）。
- `valid_range` 定义可选闭区间上下限 `{minimum, maximum}`（省略等价于 `null`，单侧 `null` 表示该侧无有限界）。
- 禁止在 `properties` 内声明优化开关（如 `optimizable`）、内联单价或环境变量引用。

### 规划接管时的有效域目标语义

`valid_range` 表达设备自身物理有效域，而非表单默认建议。当项目规划配置（`planning.variables`）接管某属性时，该属性的 `valid_range` 依然生效并与规划上下界取交集（详见[统一上下界](../modules/generators.md#统一上下界)）；原型中的默认 `value` 不充当规划上界，设备方程与 `valid_range.property_ref` 中对该属性的引用保持符号关联，不提前代入常量默认值。

## `interfaces`

所有随计算步变化的序列定义为 `interfaces`，每项需声明 `carrier`、`unit`、`valid_range` 与 `type`（省略 `type` 时规范化为 `blind`）：

| `type` | 语义与连接规则 |
|---|---|
| `in` | 从外部设备兼容输出端口接收序列 |
| `out` | 向外部设备兼容输入端口输出序列 |
| `bidirectional` | 在同一端口双向交换序列；以有符号净供给（供给为正、吸收为负）参与母线平衡 |
| `predefined` | 不参与母线连线，由 `predefined_interfaces` 绑定外部数据序列或常量来源 |
| `blind` | 既不对外连线也不接收外部数据，完全由本设备的 `equations` 确定 |

- **`carrier` 开放命名与连接规则**：`carrier` 为小写 `snake_case` 标识符（正则 `^[a-z][a-z0-9_]*$`），不设封闭白名单；除常见官方载体（`electricity`、`heat`、`cool`、`gas`、`solar`、`environment` 等）外，可直接声明 `steam_high`、`steam_low`、`waste_heat`、`hydrogen`、`electricity_dc` 等任意自定义载体。端口是否可连线完全取决于 `type` 是否属于 `in` / `out` / `bidirectional` 以及连线两端载体一致且物理单位量纲兼容；`predefined` 与 `blind` 端口永不进入母线连线或源汇平衡检查。
- 接口与内部变量的 `valid_range` 边界支持有限数值、`null` 或 `{property_ref: <property_id>}`（按节点 `property` 实际值或规划变量动态解析，规范化保存与克隆必须原样保留该引用，不得展开或置为 `null`）。
- `interfaces` 条目自身只定义物理端口规格，数据文件路径与计费规则分别放在顶层 `predefined_interfaces` 与 `economics` 中。

## `equations`

```yaml
equations:
  variables:
    stored_energy:
      unit: kWh
      valid_range:
        minimum: 0
        maximum: null
      initial:
        expression: "initial_soc * capacity_kwh"
  relations:
    - id: energy_transition
      expression: "stored_energy[t] = stored_energy[t-1] + (charge_in[t] * charge_efficiency - discharge_out[t] / discharge_efficiency) * step_duration"
```

- **作用域与单位**：表达式仅可引用本设备声明的 `properties`、`interfaces`、`equations.variables`、项目基线公开步长 `step_duration` 及允许的数学运算；所有量按 SI 基准换算求值，裸数字视为 SI 常量（含偏置的仿射温度单位如 `°C` 的参考点应通过带单位 `property` 声明）。
- **时间索引**：仅支持 `[t]` 与 `[t-1]`（`[t-k]` 当 `k > 1` 时拒绝）。`t=0` 处的 `[t-1]` 由对应状态变量的 `initial` 替代。
- **互斥表达**：支持 `a[t] * b[t] = 0` 形式的非负变量互斥等式。
- **禁止行为**：禁止任何代码/模块路径、动态函数调用、反射、环境变量及 `eval`。

### 状态初值

状态变量通过 `initial` 声明 `t=0` 的前驱值，支持两种互斥形态：

- `{property_ref: <property-id>}`：直接引用标量技术属性；
- `{expression: "<表达式>"}`：使用四则运算与括号组合本设备未带时间索引的数值 `properties`（不得引用接口、内部变量或 `step_duration`），结果量纲须与状态变量一致。

当所引用属性被规划变量接管时，初值保留对该规划变量的符号关联（是否可求解取决于所选生成器对线性或双线性表达式的支持能力）。

## 同构默认地区经济预设与预定义常值绑定

为实现“选型即见各地区成本、拖入画布即具备匹配初值”，设备原型在 `regional_economics` 下直接复用项目装配节点的经济结构，并仅在 `predefined_interfaces` 允许无时间轴耦合的常数默认值：

1. **严格遵循 `existing` / `new` 二分与装配同源量纲规则**：
   - `asset_origin: new` 仅允许声明 `construction[]` 与 `maintenance[]`；
   - `asset_origin: existing` 仅允许在本设备非负单向 `in`/`out` 端口声明 `energy_tariffs`（含可选 `max_capacity_charge`）；
   - 原型统一使用按地区分键的 `regional_economics: { <region_code>: { price_basis, construction?, maintenance?, energy_tariffs? } }`（已退役旧单块 `economics`；每个地区块**必填** `price_basis`，且**禁止**再重复嵌套 `quote_region`）：
     - **`<region_code>` 语法规范**：采用 ISO 3166-1 alpha-2 或 `<ISO2>-<Subregion>`（正则 `^[A-Z]{2}(?:-[A-Za-z0-9]+)?$`，如 `CN-Mainland`、`US`、`EU`、`US-CA`）；禁止将占位符 `CUSTOM` 作为原型经济预设键；
     - **同预设内单一币种与量纲校验**：**同一地区预设内**的所有金额、费率与单价原子必须共享**单一一致币种**（不同地区预设可各自采用当地币种，如 `CN-Mainland` 用 `CNY`、`US` 用 `USD`、`EU` 用 `EUR`）；各费用项严格按[装配 YAML](assembly-yaml.md#设备节点内聚经济配置-economics) 对应种类的量纲公式校验；
   - 各费用项的 `tax_category` 为 `lower_snake_case` 财税科目槽位 ID：设备库入库边界仅校验标识符语法与字段完整性；拖入命中地区预设时，缺失或不适用科目按项目当前 `default_tax_categories` 自动初始化；项目装配第 4 阶段依据 `EffectiveFinanceConfig` 核对科目是否存在及其 `kind` 是否匹配费用用途。
2. **设备原型与项目时序数据彻底解耦**：
   - 无论单文件 `<id>.device.yaml` 还是原型包 `<id>-r<revision>.device.zip`，`predefined_interfaces` 允许 `{mode: "constant", value}` 与 `{mode: "monthly", values: [v1, ..., v12]}`（其中 `monthly` 的 `values` 为恰好 12 个有限数值，依次对应公历 1–12 月，采用接口声明单位并逐月校验接口 `valid_range`，适用于供暖季启停、月度效率或月均环境参数等无分辨率耦合的周期配置），`energy_tariffs.*.pricing` 仅允许 `constant` 与 `monthly_tiered`（禁止 `time_series`、`path`、`ref`、`data_full`、`data_repeat` 或任何包内 `data/*.csv`）；
   - 时序负荷、气象与分时电价统一在项目「数据管理」通过上传真实数据或运行数据生成器（如 `ies.data_generator.tou_tariff`、`ies.data_generator.monthly_tou`）按项目基线生成后绑定。

## `.device.zip` 设备原型包结构

公共市场统一以 `<id>-r<revision>.device.zip` 原子分发并计算整包 `sha256`；本地上传、离线导入与 MCP 入库同时支持单文件 `.device.yaml` 与 `.device.zip`：

```text
<id>-r<revision>.device.zip
├── <id>.device.yaml          # 必需：根目录唯一 *.device.yaml 原型主文件
├── meta.yaml                 # 市场发布/投稿必需，本地离线包可选（ies.market-artifact-meta@1.0.0）
├── README.md                 # 可选：英文或通用功能与工况说明
├── README.zh-CN.md           # 可选：中文功能与工况说明
├── CHANGELOG.md              # 可选：英文修订说明
├── CHANGELOG.zh-CN.md        # 可选：中文修订说明
└── assets/                   # 可选：设备原理图与配图（经消毒的 .svg / .png / .jpg / .webp，最多 10 张）
    └── schematic.svg
```

- **清单一致性**：携带 `meta.yaml` 时，`meta.id` 必须与 `<id>.device.yaml` 的 `device.id` 完全一致，`meta.kind` 固定为 `"device_model"`，`meta.revision` 为正整数。无 `meta.yaml` 的本地导入从 `<id>.device.yaml` 提取身份，默认记 `revision = 1`（或按显式导入参数指定）。
- **归档安全边界**：拒绝绝对路径、`..` 路径穿越、符号链接、重复条目、超限解压体积、任何 `data/*.csv` 数据目录及上述目录白名单之外的未知文件类型。

## 校验、Copy-on-Drop 原型克隆与另存入库

### 1. 统一五步入库校验

无论来自在线双模编辑器、单文件 `.device.yaml`、`.device.zip` 离线包还是公共市场下载，候选设备原型均经后端唯一正式解析器执行五步校验：

1. 归档边界（ZIP 形态）与 YAML 1.2 安全子集解析、重复键、`schema` 及未知字段拦截；
2. `device` 稳定 ID、本地化名称与 `category` / `tier` / `tags` 枚举及长度检查；
3. `properties` 标量/单位/值域与五类 `interfaces` 载体/量纲/引用检查；
4. `equations` 变量、符号引用、量纲约简与 `[t]`/`[t-1]` 一阶时间索引检查；
5. 可选 `asset_origin`、`predefined_interfaces`（`constant` 或 `monthly`）、`regional_economics` 二分结构、按费用种类的量纲公式与同地区单一币种一致性检查。

### 2. Copy-on-Drop 纯原型克隆与项目零引用锁

从设备库将原型拖入项目画布（或经 MCP 添加设备节点）时，执行**纯原型克隆（Copy-on-Drop）**：

- 将原型的 `names`、`properties`、`interfaces`、`equations`、`asset_origin`、`predefined_interfaces`（常值默认）、匹配的地区经济参数（若有）与 `extensions` 克隆为项目 `assembly.devices.<instance_id>` 下的**自包含设备节点**，并写入只读非语义溯源字段 `source_prototype: {id, revision}`（不触碰项目数据集表，不导入任何 CSV，不返回 `unbound_notices`）。
- **按地区解耦的多地区经济预设与无汇率初始化（GUI 与 MCP 同一语义）**：平台**不设汇率换算**，禁止跨币种除算、替换币种字符串或伪造地区归属。设备原型元数据（同步纳入 `device-model-1.0.0.schema.json` 与 `market-index-1.0.0.schema.json` 的 `device_summary`）汇总 `supported_regions` 与 `regional_economics_summary`：
  1. **无任何经济参数**：直接克隆物理节点；
  2. **命中项目地区且币种匹配**（`regional_economics[project.region]` 存在且预设币种等于 `project.currency`；若项目已绑定 `EffectiveFinanceConfig`，预设 `price_basis` 还须与 `effective_finance.price_basis` 一致）：直接将该地区预设克隆为节点 `economics`（剥离 `price_basis`），并将当前项目 `EffectiveFinanceConfig` 中缺失或不适用该角色/介质的 `tax_category` 按 `default_tax_categories` 一次性初始化映射；
  3. **未命中地区，或币种 / `price_basis` 不一致**：**不弹窗阻断**，节点直接上画布且 **`economics` 初始化为空（省略 / `null`）**（除非调用方在 `clone_prototype` 中显式传入符合 `project.currency` 的 `economics` 覆盖）；前端设备侧栏「经济参数」面板通过 `source_prototype` 读取原型已有的其他地区预设以只读卡片展示参考报价。**严守项目零引用锁**：当源原型已在本机卸载/停用或缺失时，侧栏静默不展示参考报价卡片。
- **「另存为设备库原型」规则**：用户从画布勾选携带 `economics` 另存为设备库原型时，仅允许在具备合法 ISO2/子地区代码（非 `CUSTOM`）的项目中导出，并自动包装为 `regional_economics.<project.region>`（回填 `price_basis`，剥离时序价格项）；`CUSTOM` 或未设地区的项目携带经济参数另存将被显式拒绝（不伪造地区）。
- 当切换已有项目的 `FinanceProfile` 导致画布既有设备节点的 `tax_category` 失效时，绝不静默改写既有用户假设，由界面展示待确认科目清单供用户映射或调整。
- 项目一旦完成节点克隆即与全局设备库彻底解耦：设备库原型的覆盖升级、停用或卸载**绝不破坏或静默篡改**任何既有项目草稿与历史快照。

### 工程语义

`properties` 与 `interfaces` 的 `engineering_semantics` 可省略，并在 Copy-on-Drop 克隆与另存入库时随节点无损保留。`label`、`description`（精确学术/规范定义）、`impact`（面向能源工程人员的实际影响与选用说明）、`direction`、`basis` 和 `example` 各自使用 `zh-CN`、`en-US` 或两种语种；枚举型参数可另用 `options` 声明各选项的 `label`、`description` 与 `impact`。单位与有效范围继续取 `unit` 和 `valid_range`。`predefined` 接口可声明 `quantity_kind: capacity_factor`，表示每步出力占额定功率的比例。
