# 算法插件包

> 契约标识：`ies.algorithm-plugin`；`schema_version`：`"1.0.0"`；清单文件：`plugin.yaml`；文件后缀：`*.algorithm.zip`；生效产品版本：`2.0.0`（公开契约冻结于 `1.0.0` 基线；数据生成器 `data_generator` 归口数据管理 DAG、底座自动工程解还原、评价器自声明指标与参考因子预设、实体/因子绑定及双语自描述评价）

算法插件包是 pIES 全部可计算扩展的统一打包与运行契约。**官方内置计算环节与本地/市场第三方插件均遵循本同一契约**，由 `backend` 经白名单代理 `job_runner` 拉起断网临时计算容器执行，确保控制面永不加载或执行用户 Python 源码。

## 五类插件种类（`kind`）与两阶段单向交接协议

五类插件按业务生命周期分为两段独立单向执行链：

- **数据管理阶段（项目级数据集 DAG 整体拓扑生成）**：`源数据集 / 参数 → [data_generator: 按 Kahn 拓扑序依次执行] → 不可变 DatasetVersion（标准 ies.device-data CSV，统一承载物理序列与时变价格列）`；
- **计算任务阶段（纯净单趟求解与评价流水线）**：`冻结输入 → (generator → solver → backend 极简子进程自动还原工程解 | algorithm) → [evaluators[]: 0..N 个评价器并联执行] → 最终封存结果`。

**单进单出纯进程容器、后端扁平标准化与零拷贝交接**：插件不依赖任何 pIES 私有 SDK，在容器工作目录 `/plugin` 下直接以 `plugin.yaml` 中 `runtime.entrypoint` 声明的命令参数数组启动，只读消费 `/work/in`（支持环境变量 `PIES_WORK_IN` 覆盖，默认 `/work/in`）并向 `/work/out`（支持 `PIES_WORK_OUT` 覆盖，默认 `/work/out`）写出公开契约产物，**绝不承担搬运无关上游文件的职责**。`backend` 在准备阶段输入时统一完成平台级扁平标准化（单位已换算为标准 SI 数值或显式线性系数 `scale` / `offset`、声明式方程与规划表达式已解析为标准 JSON 表达式 AST、拓扑网络与有效财务/评价事实已扁平化为标准 JSON、全部时间序列与价格曲线已物化为标准数值 CSV/数组、当前插件参数写入 `/work/in/parameters.json`），跨环节只读上下文经硬链接（`os.link`）零拷贝组装进目标 `/work/in`，阶段退出后由 `backend` 依据 `contracts/schemas/` 及 CSV 契约权威校验 `/work/out`，并在分步模式下由极简子进程（`spawn` 流式文件读写，退出立即释放内存）完成原变量工程解还原：

| `kind` | `/work/in` 框架组装的只读输入 | `/work/out` 插件自身唯一产物 | 组合与契约标识（`consumes` / `produces`） |
|---|---|---|---|
| `data_generator` | `context.json`（含项目基线 `resolution`/`start_year`/`operation_years`/总步数、`expected_output` 与 `resolved_references`）、`parameters.json` 及所引用的上游标准 CSV（`/work/in/inputs/*.csv`） | `/work/out/output.csv`（标准 `ies.device-data` 单列/多列 CSV，同时承载物理与价格列） | 消费 `ies.data-generator-input@1.0.0`，产出 `ies.device-data@1.0.0`；归属「数据管理」按项目数据集依赖 DAG 整体拓扑执行，退出后经权威 `ies.device-data` 解析器校验并由 `application` 单事务原子落盘为不可变 `DatasetVersion` |
| `generator` | 冻结规范装配、完整物化序列、冻结财务/评价上下文与 `options.generator` | 求解模型文件（如 `problem.mps`）与通用公开映射表 `variable_map`（声明 0-based 列位置、目标变量身份与线性单位换算关系） | **求解包生成器**：消费 `ies.stage-input@1.0.0`，产出公开求解包契约（如 `ies.solver-bundle.mps@1.0.0`），执行唯一业务单位到求解内部单位的正向转换 |
| `solver` | `generator` 产出的求解模型文件与 `options.solver`（无需传入财务或装配文件） | 求解器无关标准原变量解（`primal_solution.json`：统一状态枚举、目标值、严格按输入模型 **0-based 原始列序**排列的列值序列与回执元数据），**禁止输出内部重排后的列序，不搬运 `variable_map` 或财务文件** | 消费匹配 `generator` 契约并产出 `ies.primal-solution@1.0.0`；退出后由 `backend` 极简子进程结合 `variable_map` 忠实还原为标准工程解（不替第三方求解器重验算），通吃任意兼容 `generator × solver` 组合 |
| `algorithm` | 冻结规范装配、完整物化序列/价格、冻结财务/评价上下文与 `options.algorithm` | 业务单位标准工程解（`solution.json`：`ies.engineering-solution@1.0.0`） | 严格等价替代 `generator + solver`；产出与分步模式还原后**完全同构的标准工程解**（两种模式均支持 `evaluators: []`） |
| `evaluator` | 已取得可行解的标准工程解（`ies.engineering-solution@1.0.0`）+ 框架硬链接的完整只读冻结上下文（规范装配 `ValidatedAssemblyArtifact`、时间轴 `time_axis`、含参数/因子单位的 `unit_conversions`、物化 `prices`、参数引用的动态序列 `/work/in/series/parameters/*.csv` 与 `series_manifest.parameters`、`EffectiveFinanceConfig`、`EvaluationInput`）+ 本评价器 `parameters` | 按 `produces` 声明输出：产出 `ies.financial-evaluation@1.0.0` 的主财务评价器写 `financial_evaluation.json`（含显式评价视角 `perspective`）；产出 `ies.evaluation-report@1.0.0` 的评价器写支持中英本地化文本的自描述报告块 `evaluation_report.json`（`metrics` / `charts` / `tables`） | 支持 `0..N` 个评价器并联独立运行与独立检查点，单次任务最多启用 **1 个**产出 `ies.financial-evaluation@1.0.0` 的主财务评价器，通用 `ies.evaluation-report@1.0.0` 评价器数量不限；单个评价器失败不破坏已封存工程解与其他成功评价块，并支持单独重试 |

### 数据生成器（`data_generator`）静态输出列声明与数据列引用契约

为支持配置保存与实际生成解耦（在尚未运行容器前，下游数据生成器即可在下拉框中按量纲绑定上游生成器的输出列引用），`kind: data_generator` 的 `plugin.yaml` 必须声明顶层 **`output_contract`**，并通过 `parameters_schema` 中的 **`data_reference`** 标注上游序列列引用参数：

1. **静态输出契约 `output_contract`**：
   - **统一产出设备与价格数据序列（`produces: ["ies.device-data@1.0.0"]`）**：声明 `schema: ies.device-data`、`source_mode`（`data_full`、`data_raw`、`{from_param: "<参数名>"}` 或 `{from_references: "<引用参数名>"}`——当所有引用上游均为 `data_full` 且长度等于项目全运营期步数时推导为 `data_full`，否则推导为 `data_raw`），并按以下二选一形态静态推导输出列清单 `[{name, unit}]`：
     - **`kind: fixed_columns`（固定输出列，适用于参数化合成、价格或自定义公式合成）**：显式列出 `columns: [{name: "<lower_snake_case>" | {from_param: "<参数名>"}, unit: "<纯单位串>" | {from_param: "<参数名>"}}]`；
     - **`kind: from_references`（从所引用的输入列继承，适用于单列外推或多列联合变换）**：通过 `source_param: "<参数名>"` 指向 `parameters_schema` 中的单个列引用参数或列引用数组参数（数组项支持 `{source: {dataset_id, column}, output_column?: "<col>"}`），保存配方时直接从被引用上游列（源数据集列或上游生成器的静态声明列）一对一推导输出列名与物理单位（推导列名重复时以 `400 DATA-VAL-001` 拒绝）。
2. **输入数据列引用 `data_reference` 与数据集双标识语义**：
   - 在 `parameters_schema` 的属性（或数组 `items`）中标注 `data_reference: {kind: "dataset_column", unit_compatible_with?: "<纯单位串>", allowed_modes?: ["data_raw" | "data_full"]}`；
   - **`allowed_modes` 过滤语义**：`"data_raw"` / `"data_full"` 匹配 `ies.device-data` 数据集的对应 `source_mode`（可选其 `1..K` 个物理或价格数据列）；省略 `allowed_modes` 时默认允许上述两类；`unit_compatible_with` 独立按物理/价格量纲过滤候选列（省略时接受任意量纲）；
   - **区分数据库实体 ID 与 CSV 文件头 `# dataset_id`**：运行时参数值固定为逻辑列引用对象 `{"dataset_id": <正整数>, "column": "<列名>"}`，不绑定具体历史 `version_no`。其中 `dataset_id` 为项目内**数据库实体正整数 ID**（同 `provenance.generator_generation.upstream_versions` 的键，项目克隆与项目包导入时 1:1 重映射为目标库新 ID）；而 `ies.device-data` 文件内的 `# dataset_id` 为**文件级稳定小写字符串标识**（`^[a-z0-9]+([._-][a-z0-9]+)*$`）。克隆与导入原样保留既有不可变 CSV 对象字节，不要求历史 CSV 内的 `# dataset_id` 与目标库实体整数 ID 一致。
3. **容器输入 `context.json`（`ies.data-generator-input@1.0.0`）与输出核对**：
   - `backend` 向 `/work/in/context.json` 写入 `target_dataset_id`（目标数据集的数据库实体正整数 ID）、`output_csv_dataset_id`（由 `backend` 为本次生成确定性派生的合法小写字符串标识，如 `dataset_<id>`，用于 `ies.device-data` 的 `# dataset_id` 写入与核对）、`project_baseline`（`{resolution, start_year, operation_years, scenario_mode, step_duration_hours, horizon_point_count}`）、`expected_output`（本次配方静态推导出的 `{schema: "ies.device-data", resolution, source_mode, columns}`，其中 `resolution` 固定等于 `project_baseline.resolution`）以及 `resolved_references`（每项含上游数据库实体正整数 `dataset_id`、`column`、单位、行数、`/work/in/inputs/<slot>.csv` 只读路径及消费来源标记：引用既有已发布版本时提供整数 `dataset_version_id` 与 `"source_stage": "persisted"`，引用**本批拓扑中前序节点刚产出的暂存产物**时 `"source_stage": "current_batch"` 且 `"dataset_version_id": null`；插件直接按只读文件路径与 `column` 取数，不依赖上游 CSV 内的 `# dataset_id` 与数据库 ID 匹配）；
   - 容器退出后，`backend` 经[设备数据 CSV](device-data-csv.md) 权威解析器校验 `/work/out/output.csv`，任一不符即整批拓扑生成中止回滚：要求 `# dataset_id` 等于 `context.output_csv_dataset_id`、`# resolution` 等于 `expected_output.resolution`、`# source_mode` 等于 `expected_output.source_mode`，且表头列与 `# unit.<col>` 严格匹配 `expected_output.columns`（`data_full` 行数严格等于 `horizon_point_count`，`data_raw` 至少 1 行）。

价格序列生成器 `/work/out/output.csv` 完整输出示例（对应 `expected_output: {schema: "ies.device-data", resolution: "1h", source_mode: "data_full", columns: [{name: "price", unit: "CNY/kWh"}]}`）：

```csv
# schema: ies.device-data
# schema_version: 1.0.0
# dataset_id: dataset_2
# source_mode: data_full
# resolution: 1h
# unit.price: CNY/kWh
step,price
0,0.3200
1,0.3200
2,0.3200
3,0.3200
4,0.3200
5,0.3200
6,0.3200
7,0.6800
8,0.6800
9,1.0500
10,1.0500
11,1.0500
12,0.6800
13,0.6800
14,1.0500
15,1.0500
16,1.0500
17,1.0500
18,0.6800
19,0.6800
20,0.6800
21,0.6800
22,0.3200
23,0.3200
```

### 标准工程解（`ies.engineering-solution@1.0.0`）、无解豁免与并联评价发布规则

- **有可行解与无可行解双态规则**：
  - 当核心求解取得可用解（`math_status` 为 `solved` 或 `feasible`，即 `has_feasible_solution: true`）时，必须完整提供：① `construction_units`（装配中全部规划建设单元的 `built` 布尔值与各 `planning_variable_id` 业务单位数值）；② `series` / `system_series`（覆盖所有电表计费绑定、变动运维及命名金额引用的完整连续 `step` 业务单位序列）；③ `solver_summary` 及可选 `metrics`（缺失必需项时明确报错，严禁静默补零）。
  - 当核心求解无可用解（`infeasible` / `unbounded` / `not_solved` / `numeric_failure`，即 `has_feasible_solution: false`）时，仅要求提供 `solver_summary`（`construction_units` 与 `series` 缺省或为空，绝不将合法无解误判为缺字段协议错误），且调度器**直接跳过所有依赖可行工程解的下游 `evaluators[]`**。
- **并联评价局部失败隔离与单点重试**：当核心工程解成功产出时，顶层任务的 `business_outcome` 仅反映核心求解状态（如 `solved → normal_completion`、`feasible → restricted_results`）；各 `evaluator` 拥有独立检查点与资源配额，任一附加评价器失败时保留已封存工程解与其余成功评价块，在结果页对应评价卡片标红展示结构化错误诊断，并提供**单评价器重试入口**（直接复用同一冻结 `CalcSnapshot` 与已封存标准工程解重新运行该失败评价器，无需重跑主求解）。
- **主财务评价（`ies.financial-evaluation@1.0.0`）与自描述报告块（`ies.evaluation-report@1.0.0`）**：平台严格按 `produces` 契约识别评价器角色，不按插件身份区分官方或第三方。单次任务最多启用 1 个产出 `ies.financial-evaluation@1.0.0` 的主财务评价器，必须显式声明 `perspective`（如 `"project"` / `"equity"` 或插件自定义视角说明）；其余 `evaluator`（如碳排放、供电可靠性、㶲效率或自定义指标评价）产出 `ies.evaluation-report@1.0.0`（`metrics` / `charts` / `tables`），数量不限且与固定财务页签彻底解耦。

### 评价器自声明指标、参考因子预设、实体/因子绑定与双语评价报告

遵循 `ADR-0022`，画布设备模型与装配保持纯技术+财务，不承载下游评价器因子；由评价器（以及复用同一 `parameters_schema` 标注机制的 `algorithm`）在清单与参数 Schema 中自声明指标、预设与项目实体/因子绑定：

1. **静态输出指标目录 `indicators`（仅限 `kind: evaluator`）**：
   - 可选顶层数组，每项为 `{id, label: {zh-CN?, en-US?}, unit, description?: {zh-CN?, en-US?}}`（`id` 在数组内唯一，`unit` 为单源公共纯单位串，如 `tCO2`、`%`、`kWh`、`tCO2/MWh`）。
   - 仅用于「模型与算法」扩展中心、公共市场索引（`ies.market-index@1.0.0`）、计算配置页与 MCP 工具在运行前透明展示本评价器将产出的核心指标，**不引入逐指标运行期启停开关或合格阈值控制面**。
2. **参考因子预设 `factor_presets` 与参数预设 `parameter_presets`（仅限 `kind` 为 `evaluator` 或 `algorithm`，Copy-on-Pick）**：
   - `factor_presets[]`：每项为 `{id, label: localized_text, carrier?, value: number, unit, basis?: localized_text}`（`id` 唯一、`value` 为有限数、`unit` 为合法公共纯单位串），用于分发领域常用参考因子（如电网平均排放因子 `0.5703 kgCO2/kWh`、管道天然气燃烧排放因子 `2.162 kgCO2/m³`）；
   - `parameter_presets[]`：每项为 `{id, label: localized_text, description?: localized_text, values: object}`（`id` 唯一、`values` 须能独立通过自身 `parameters_schema` 校验且不含项目特定实体/数据集 ID）；
   - 选用任一预设均采用严格 **Copy-on-Pick** 语义，直接将具体数值与单位写入当前项目的 `CalculationConfig`，绝不在配置中保留指向插件预设 ID 的运行期反向引用。
3. **`parameters_schema` 物理单位与实体/因子绑定标注**：
   - **`unit`**：标注标量数值字段的正式物理单位（纯公共单位串，如 `kgCO2/kWh`、`tCO2`）；
   - **`project_reference`（仅限 `evaluator` / `algorithm`）**：标注指向当前项目画布实体的引用字段，支持 `kind: "device"`（运行值 `{"instance_id": "<id>"}`）与 `kind: "device_interface"`（运行值 `{"instance_id": "<id>", "interface": "<port_id>"}`），并可选声明 `allowed_categories`、`allowed_asset_origins`、`allowed_interface_types`、`allowed_carriers`、`unit_compatible_with` 与 `unique_targets` 过滤与校验规则；
   - **`factor_reference`（仅限 `evaluator` / `algorithm`）**：标注与同级端口字段（`port_field`，须指向 `project_reference.kind == "device_interface"` 字段）配对的领域因子字段，运行值为判别联合：常数 `{"kind": "constant", "value": <number>, "unit": "<纯单位串>"}` 或动态项目数据集列 `{"kind": "dataset_column", "dataset_id": <正整数>, "column": "<列名>"}`。标注声明 `port_aggregation`（默认 `"integrate_step"`，功率/流量端口按步长积分后再与因子相乘；可选 `"sum_step"` 直接按端口步单位相乘）、`product_unit_compatible_with`（如 `"tCO2"`，由后端按平台量纲代数校验 $\text{dim}(\text{port 聚合后单位}) \times \text{dim}(\text{factor 单位}) = \text{dim}(\text{product\_unit\_compatible\_with})$）及 `allowed_modes`（仅限 `data_full`，严禁引用 `data_raw`）；
   - **`data_reference`**：用于 `evaluator` / `algorithm` 时复用 `{"dataset_id": <正整数>, "column": "<列名>"}` 结构，同样禁止引用 `data_raw`（省略 `allowed_modes` 时默认允许 `data_full`）。
4. **运行期单位换算与动态参数序列物化**：
   - 平台准备 `/work/in/request.json` 时，自动将 `parameters` 中携带的单位、绑定数据集列单位、`parameters_schema` 中声明的 `unit` / `unit_compatible_with` / `product_unit_compatible_with` 以及 `indicators[].unit` 对应的线性换算系数统一写入 `unit_conversions`；
   - 对 `evaluators[].parameters` 与 `options.algorithm` 中引用的动态数据集列（来自 `factor_reference` 或 `data_reference`），平台统一按项目全运营期步长物化为只读 `/work/in/series/parameters/<slot>.csv`（`step,value`），并在 `request.json` 的 `series_manifest.parameters` 中记录 `dataset_id`、`column`、`unit`、`path` 与绑定路径 `param_path`（各层路径段以 `.` 连接，数组元素用 0 起始下标如 `emission_bindings.0.factor`；若字段键名自身含 `.` 或 `\`，按 `\.` / `\\` 转义，例如顶层键 `"peak.rate"` 记为 `peak\.rate`，与嵌套键 `peak.rate` 明确区分）；
   - 评价器直接读取 `request.json` 中的 `time_axis.step_hours` 与 `unit_conversions`，无需再要求用户手工输入 `step_hours`。
5. **双语自描述评价报告（`ies.evaluation-report@1.0.0`）**：
   - `title`、`summary`、`metrics[].label`、`charts[].{title, x_label, y_label}`、`charts[].series[].label`、`tables[].title`、`tables[].columns[].label` 及 `tables[].rows[][]` 文本单元格同时接受纯字符串与 `{"zh-CN"?: string, "en-US"?: string}` 本地化对象（权威 Schema 见 `contracts/schemas/evaluation-report-1.0.0.schema.json`）；前端结果页与后端 Excel 导出按当前/请求语言统一解析，单语缺失时回退至另一可用语言。

## ZIP 目录布局与双形态自检样例

归档根目录不得嵌套额外顶层目录，只允许普通文件和目录（禁止绝对路径、`..` 路径逃逸及自带 `Dockerfile`）。向公共市场投稿必填 `README.md`、`LICENSE` 及至少一个无网络依赖的 `tests` 样例，同时支持**单文件 JSON 简写**与**完整 `/work/in → /work/out` 目录样例**（适配 `generator` / `solver` 多文件交接）：

```text
plugin.yaml
requirements.txt       # 可选；仅用基础内置库时省略（强制 --network=none 构建）
solve.py
tests/
  minimal_dir/         # 目录形态：in/ 映射为 /work/in/，expected/ 核对 /work/out/
    in/
      parameters.json
      problem.mps
    expected/
      primal_solution.json
  simple_json/         # 单文件简写：input.json 映射为 /work/in/request.json
    input.json
    expected.json
LICENSE
README.md
```

## `plugin.yaml` 清单

Manifest 采用标准 YAML 书写，通过 `consumes` 与 `produces` 声明所消费与产出的公开数据契约标识（权威 Schema 见 `contracts/schemas/plugin-1.0.0.schema.json`）：

```yaml
schema: ies.algorithm-plugin
schema_version: "1.0.0"
plugin_id: acme.algorithm.capacity_search
version: "1.3.0"
kind: algorithm
name:
  zh_cn: 容量搜索算法
  en_us: Capacity search
description: 用于连续与整数容量变量的受限启发式搜索。
license: MPL-2.0
compatibility:
  pies: ">=2.0.0,<3.0.0"
consumes:
  - ies.stage-input@1.0.0
produces:
  - ies.engineering-solution@1.0.0
modes:
  - planning
precisions:
  - low
  - medium
  - high
outputs:
  - solution
  - metrics
runtime:
  entrypoint: ["python3", "solve.py"]
  language: python
  python: "3.12"
  requirements: requirements.txt
parameters_schema:
  type: object
  additionalProperties: false
  properties:
    max_steps:
      type: integer
      minimum: 1
      default: 100
resources:
  default:
    cpu: 1
    memory_mb: 512
    timeout_seconds: 300
    process_limit: 8
  maximum:
    cpu: 2
    memory_mb: 2048
    timeout_seconds: 3600
    process_limit: 32
tests:
  - id: minimal
    in: tests/minimal/in
    expected: tests/minimal/expected
extensions: {}
```

### 清单核心与扩展字段

| 字段 | 说明与约束 |
|---|---|
| `plugin_id` / `version` | 稳定命名空间 ID（`ies.*` / `<publisher>.*` / 本地 `user.<public_namespace>.*`）与三段式语义版本；插件自身版本（如 `ies.solver.highs@1.16.2`）与契约 `schema_version`（`1.0.0`）严格独立 |
| `kind` | 封闭枚举：`data_generator` / `generator` / `solver` / `evaluator` / `algorithm` |
| `compatibility` | 兼容的 `pies` 平台版本范围（如 `pies: ">=2.0.0,<3.0.0"`），不满足时在安装与任务提交/数据生成闸门明确报错拒绝 |
| `consumes` / `produces` | 公开输入/输出数据契约标识列表，作为校验上下游可组合性、数据生成器产出格式及评价器角色（主财务 vs 报告块）的权威依据 |
| `output_contract` | **`data_generator` 必填**（其他 `kind` 禁止声明）：静态声明产出契约（`ies.device-data` 的 `fixed_columns` / `from_references`，`source_mode` 支持常量、`{from_param}` 或 `{from_references}`，`fixed_columns` 列名与单位均支持常量或 `{from_param}`），使未运行容器前即可静态推导出输出列与物理/价格单位 |
| `capabilities` | 公开能力标识列表（唯一字符串数组，如 `finance.vat`、`finance.frozen_baseline` 等）；任务提交与对比门禁只读取本清单声明，禁止按插件 ID 推断能力；能力声明仅表示插件自称支持范围，不构成平台正确性认证 |
| `math_model` | **仅限 `generator` 与 `solver` 可选**（其他 `kind` 禁止声明）：专用于生成器 ↔ 求解器的多对多数学模型匹配，与工程/财税业务能力 `capabilities` 严格分离。`generator` 声明 `{problem_type, required_capabilities, conditional_capabilities?, structure_hints?}`；`solver` 声明 `{supported_problem_types, supported_capabilities, supported_structure_hints?}`。支持混合整数类型天然包容对应连续特例（`lp ⊆ milp`、`qp ⊆ miqp`、`socp ⊆ misocp`、`nlp ⊆ minlp`）。未声明的存量 `1.0.0` 插件继续按 `consumes`/`produces` 兼容 |
| `modes` / `precisions` / `outputs` | 插件支持的计算模式（如 `planning`）、计算精度（`low` / `medium` / `high`）与输出类型（如 `solution`、`metrics`）；其中 `generator` / `algorithm` 必须显式声明三项，`evaluator` 必须显式声明 `outputs`，`data_generator` 不要求 |
| `indicators` | **仅限 `evaluator` 可选**：静态输出指标目录 `[{id, label, unit, description?}]`，仅用于扩展中心、市场索引、计算配置与 MCP 运行前透明展示（不含启停开关或阈值） |
| `factor_presets` / `parameter_presets` | **仅限 `evaluator` / `algorithm` 可选**：插件内建参考因子预设（`[{id, label, carrier?, value, unit, basis?}]`）与整体参数预设（`[{id, label, description?, values}]`），选用时执行 Copy-on-Pick 值拷贝 |
| `composition` | **可选组合约束段**：声明 `companions`（`generator` / `solver` / `evaluator`）及 `solvers` / `evaluators` 兼容白名单 |
| `runtime` | 必填 `entrypoint` 非空字符串命令数组（如 `["python3", "solve.py"]`，容器工作目录固定为 `/plugin`，不经 shell 解析，读写 `PIES_WORK_IN` 默认 `/work/in` 与 `PIES_WORK_OUT` 默认 `/work/out`），及可选 `language`、`python`、`requirements` 相对路径；`pies-plugin-base`（`docker/Dockerfile.plugin-base`）仅提供通用基础运行时（`python:3.12-slim` + `numpy` + `highspy==1.16.1` + `highspy-extras==1.16.1` + `pyyaml`），零 pIES 私有包且无预设 runner `ENTRYPOINT`，未声明额外依赖时直接以 `--network=none` 构建 |
| `parameters_schema` | 内联 Draft 2020-12 JSON Schema，对应本插件在数据生成器配方 `generator_recipe.parameters`、`options.<kind>` 或 `evaluators[].parameters` 中的专属参数槽（支持在属性、数组项及组合分支上标注 `engineering_semantics`、`unit`、`project_reference`、`factor_reference` 与 `data_reference`；另仅支持在顶层 `parameters_schema` 根对象标注 `period_multiple_of_source` 与 `equal_length_inputs`，及在顶层 `parameters_schema.properties.<name>` 标注 `daily_schedule` 与 `formula_expression`；运行期由 `backend` 写入 `/work/in/parameters.json`） |
| `resources` | 默认与上限资源建议，最终受部署策略上限强制裁决 |
| `migration` | **可选实例参数迁移脚本声明**：`{entrypoint: string[], from_versions: string}`（`additionalProperties: false`）。当新版 `parameters_schema` 对旧实例存在破坏性变更时，平台经 `job_runner` 在插件自身隔离容器内执行 `entrypoint`（输入 `/work/in/migration_request.json`，输出 `/work/out/migration_result.json`） |
| `iteration` | **可选内部循环专用接口**：单容器内自闭环迭代进度上报（追加 NDJSON 至 `/work/out/iterations.jsonl`） |
| `tests` | 无网络自检样例列表（统一使用 `in/` + `expected/` 目录形态；公共市场投稿必填） |

## 构建信任边界、断网自检与执行生命周期

- **三阶段网络隔离与单一指定源规则**：
  - ① 基础镜像 `pies-plugin-base` 构建阶段与声明了 `requirements` 的插件受控构建阶段允许按配置拉取依赖（零宿主机业务目录挂载、零业务凭证注入；`pip_index_url` 留空时使用默认公网 PyPI，**非空时仅传 `--index-url <pip_index_url>`**，不拼接 `--extra-index-url`）；镜像构建与长时 Docker 调用在独立执行单元中进行以避免阻塞 HTTP 请求与计算调度，依赖安装失败时标记 `build_failed` 并明确提示联系管理员处理；
  - ② 未声明 `requirements` 的插件镜像构建阶段强制 `--network=none`，直接复用 `pies-plugin-base`；
  - ③ 所有插件断网自检（`tests`）与运行期任务计算阶段一律强制 `--network=none`，全部自检及 `contracts/schemas/` 输出契约校验通过后才转入 `ready`。`backend` 安装链路与 `pies_market.check_pr` 统一覆盖全部五类插件。
- **运行期隔离、同源财务评价与直接卸载**：
  - 所有计算环节均以 `--network=none`、只读挂载 `/work/in` 与独立 CPU/内存限额的临时容器运行；内置财务评价器复用同源财务领域规则对标准工程解做正向全量评价（与内置生成器优化目标数学口径严格一致），**平台与自检门禁仅校验公开契约结构合法性，不复核插件物理最优性，也不为任何第三方插件的计算正确性背书**；
  - 仅公共市场远端下载入库前核对 `index.json` 声明的 `sha256`，入库后内部永不存储或重算 `sha256`；
  - 插件停用/卸载直接将其置为 `disabled`，并尽最大努力经 `delete_plugin_image` 物理清理 `pies-plugin/*` 镜像（清理失败仅记告警，不维护后台重试或阻断状态机）。

## 参数工程语义

`parameters_schema` 的参数子 Schema 可用 `engineering_semantics` 提供 `label`、`description`（精确定义）、`impact`（工程影响与选用说明）、`direction`、`basis`、`example` 注释及枚举项 `options`。每项声明 `zh-CN`、`en-US` 或两者。注释随公开目录供表单悬停浮层读取，参数值仍按原 JSON Schema 校验。

## 实例参数迁移脚本契约（`migration`）

插件在 `plugin.yaml` 声明 `migration: {entrypoint, from_versions}`（`from_versions` 为 SemVer 约束子句，如 `">=1.0.0,<2.0.0"`；`entrypoint` 为非空命令数组，不经 shell 解析）后，当已安装版本高于实例版本且 `instance_version` 命中 `migration.from_versions` 时，平台会优先选用 `upgrade_mode: "plugin_script"`（优先于免脚本的 `auto_compatible` Schema 兼容校验），在插件自身隔离 Docker 容器内（`1 CPU / 512 MiB`、超时中止、严禁热加载进宿主进程）执行该命令；仅在未命中 `migration` 时才回退校验旧参数是否直接兼容新版 `parameters_schema`：

- **输入 `/work/in/migration_request.json`**：`{kind, stable_id, scope, slot, from_version, to_version, parameters}`
- **输出 `/work/out/migration_result.json`**：必须为 JSON 对象且包含对象字段 `parameters`（全部数值须有限），随后由平台再次对照新版 `parameters_schema` 与阶段契约权威校验；失败时在升级接口 `failed[].reason_code` 返回 `migration_script_failed`（封装内部 `ECO-MIG-001`）、`migration_output_invalid` 或 `stage_contract_incompatible`，不覆盖原实例。
