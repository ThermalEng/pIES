# ADR-0022 评价器自声明指标目录、插件内建参考因子预设与计算配置实体/因子绑定契约

> 状态：用户批准并已归档（`1.12.0-S1` 契约修订）
> 日期：2026-12-18
> 适用范围：架构宪法 §4.5 / §4.7、单源公共单位词表（`contracts/public_format.py` 与 `backend/iesplan/core/units.py`）、算法插件包契约（`ies.algorithm-plugin`）、自描述评价报告契约（`ies.evaluation-report`）、公共市场索引契约（`ies.market-index`）、计算配置（`ies.calculation-config`）、任务输入物化与快照/克隆/项目包闭环、官方碳排放评价器、MCP 协同适配与前端「计算配置 / 扩展中心 / 结果页」
> 所有者：pIES 项目
> 上游依据：`1.12.0` 评价器自带指标与领域因子配置架构讨论及用户批准结论（`G1 + G2 + G3 + G4 选项 A`）
> 规范正文：[架构宪法](../../../manual/developer-guide/zh-CN/ARCHITECTURE_CONSTITUTION.md)（`1.29.0`）、[算法插件包](../../../manual/developer-guide/zh-CN/formats/algorithm-plugin-package.md)、[计算配置](../../../manual/developer-guide/zh-CN/formats/calculation-config.md)、[模型与算法扩展指南](../../../manual/developer-guide/zh-CN/customization-center.md)

## 1. 要解决的问题与证据

`1.11.0` 已在设备原型（`.device.yaml` / `.device.zip`）、装配（`ies.assembly`）、财务配置（`FinanceProfile` / `FinanceOverrides`）、规划目标/系统方程（`PlanningConfig`）、数据生成器（`data_generator`）与求解器/生成器槽位提供了完整的 YAML/表单参数配置，但专项评价器（`evaluator`，典型如碳排放与供能可靠性评价器）在实际工程使用中仍存在四项结构性缺口：

1. **评价器无法以类型化方式绑定画布实体与动态时序因子（G1）**：例如 `ies.evaluator.carbon_reliability@1.0.1` 只能退回要求用户手填字符串数组（`grid_import_variable_ids`、`renewable_instance_ids`、`demand_instance_ids`）和单一常数因子，既容易拼错设备或端口 ID，也无法为不同能源端口分别指定独立常数因子或项目内的逐时动态因子数据集列（如逐时电网边际碳排放因子）。
2. **缺少可随插件分发的参考因子预设与参数预设（G2）**：工程常用参考因子（如区域电网平均排放因子、管道天然气燃烧排放因子、蒸汽/热力折算因子）目前只能散落在文档说明或单个硬编码 `default` 中，用户配置时无法一键按载体选用并留痕到当前项目配置。
3. **参数/因子缺少正式物理单位与乘积量纲校验，且手工填写 `step_hours` 易漂移（G3）**：公共单位词表已包含 `tCO2` 却缺 `kgCO2`，评价器只能把单位写进参数名（如 `grid_emission_factor_kg_per_kwh`）或注释里，无法做端口量纲 × 因子量纲 = 目标产物量纲（如 `kW` 步长积分 `kWh` × `kgCO2/kWh` → `tCO2`）的静态校验与平台级 `unit_conversions` 线性换算；同时官方碳评价器还要求用户手工填写 `step_hours`，与冻结 `time_axis.step_hours` 重复且易错配。
4. **评价器产出指标在运行前黑盒不可见，且评价报告仅支持单语字符串（G4）**：用户在「模型与算法」扩展中心、公共市场或「计算配置」挑选评价器时，无法在运行前看到该评价器会产出哪些指标及单位；`ies.evaluation-report@1.0.0` 的标题、摘要、指标名、图表与表格标签只允许纯字符串，无法随中英文界面自适应切换；此外结果页仍残留 `0.x` 时期的 `env.co2` / `factor_version` / `rel.*` 死占位卡片。

## 2. 被修改的宪法条款与核心裁决

修订 [架构宪法](../../../manual/developer-guide/zh-CN/ARCHITECTURE_CONSTITUTION.md) 至 **`1.29.0`**（覆盖 **§4.5 `computation`** 与 **§4.7 `results`**），确立以下核心架构裁决，并维持 `2.0` 正式发布前自有契约 `schema_version` 固定为 `"1.0.0"`：

1. **严格单向依赖边界——画布与设备模型保持纯技术+财务，不承载评价器因子（G1）**：
   - `ies.device-model`、`ies.assembly`（建模画布）、`FinanceProfile` / `FinanceOverrides`、`PlanningConfig`、`data_generator`、`generator`、`solver` 保持不变，严禁把碳因子等下游评价参数提前耦合进建模画布或设备原型。
   - 反过来，在计算配置（`CalculationConfig` 的 `evaluators[].parameters`，以及复用同一 `parameters_schema` 标注机制的 `options.algorithm`）内部，由插件通过 `parameters_schema` 的类型化标注声明对当前项目画布实体与数据集列的引用：
     - **`project_reference`**：标注指向当前项目装配中设备实例（`kind: "device"`，运行值 `{"instance_id": "<id>"}`）或设备端口（`kind: "device_interface"`，运行值 `{"instance_id": "<id>", "interface": "<port_id>"}`），支持按 `allowed_categories`、`allowed_asset_origins`、`allowed_interface_types`、`allowed_carriers`、`unit_compatible_with`、`unique_targets` 过滤与校验；
     - **`factor_reference`**：标注成对绑定同级端口字段（`port_field`）的因子值，支持常数（`{"kind": "constant", "value": <number>, "unit": "<纯单位串>"}`）与动态项目数据集列（`{"kind": "dataset_column", "dataset_id": <正整数>, "column": "<列名>"}`）二选一判别联合，并声明 `port_aggregation`（默认 `"integrate_step"`，可选 `"sum_step"`）、`product_unit_compatible_with` 与 `allowed_modes`（仅限 `data_repeat` / `data_full` / `price_series`，严禁引用 `data_raw`）；
     - **`data_reference`**：延续既有 `{"dataset_id": <正整数>, "column": "<列名>"}` 逻辑列引用；用于 `evaluator` / `algorithm` 时同样禁止引用 `data_raw`（`data_raw` 仍专供 `data_generator` 上游）。
   - `CalculationConfig` 保存、预检（precheck）与任务提交闸门统一校验上述实体/端口存在性、数据集列存在性及量纲/乘积量纲合法性；仍被最新 `CalculationConfig` 引用的数据集受 `409 DATA-DAG-002` 删除保护；项目克隆与离线项目包导出/导入将 `CalculationConfig` 引用的数据集并入闭包并 1:1 重映射 `dataset_id`。
2. **插件自带参考因子预设与参数预设——Copy-on-Pick 值拷贝（G2）**：
   - `plugin.yaml` 在 `kind` 为 `evaluator` 或 `algorithm` 时可选声明静态 `factor_presets[]`（`{id, label, carrier?, value, unit, basis?}`）与 `parameter_presets[]`（`{id, label, description?, values}`）；其他插件 `kind` 禁止声明。
   - 选用预设采用严格 **Copy-on-Pick** 语义：将具体数值与单位直接写入当前项目的 `CalculationConfig`（如 `{"kind": "constant", "value": ..., "unit": ...}`），不在配置中保留指向插件内部预设 ID 的运行期反向引用，也不新增插件附件表或跨版本预设解析层；插件覆盖升级不影响已保存项目配置与已封存快照。
3. **单源物理单位扩展（`kgCO2`）、乘积量纲代数与后端输入物化（G3）**：
   - 在单源公共单位词表 `contracts/public_format.py`（`PUBLIC_UNIT_VOCABULARY`）及 `backend/iesplan/core/units.py`（`UNITS`）同步增补质量类碳排放单位 `kgCO2`（`to_si = 1.0`，别名 `kgco2` / `千克二氧化碳` / `kgCO₂` / `kgCO2e`），原生支持 `kgCO2/kWh`、`kgCO2/m³`、`tCO2/MWh`、`tCO2/GJ` 等复合单位。
   - `parameters_schema` 支持在标量数值字段标注 `unit`（纯公共单位串）；`factor_reference` 在校验边界复用平台量纲代数核对 $\text{dim}(\text{port 聚合后单位}) \times \text{dim}(\text{factor 单位}) = \text{dim}(\text{product\_unit\_compatible\_with})$。
   - 平台冻结与输入物化阶段（`stage_inputs`）自动将 `parameters` 中声明或携带的全部单位注入 `/work/in/request.json` 的 `unit_conversions`，并将 `evaluators[].parameters` / `options.algorithm` 引用的动态数据集列物化为只读 `/work/in/series/parameters/<slot>.csv`（经 `request.json` 的 `series_manifest.parameters` 显式映射）；官方碳排放评价器直接读取 `request.json` 中的 `time_axis.step_hours` 与 `unit_conversions`，移除手工 `step_hours` 参数。
4. **评价器静态输出指标目录与双语自描述评价报告（G4 选项 A）**：
   - `plugin.yaml` 仅在 `kind: evaluator` 时可选声明顶层静态 `indicators[]`（`{id, label, unit, description?}`），用于扩展中心、公共市场索引（`ies.market-index@1.0.0` 新增可选 `indicators` 摘要投影，字段 `label` 遵循市场索引统一的 `{zh_cn, en_us}` 约定）、计算配置页与 MCP 工具在运行前透明展示评价器将产出的核心指标。
   - **明确采用选项 A（只读透明展示，不含控制面开关或合格阈值）**：`indicators` 仅为静态声明元数据，不引入逐指标启停开关或合格阈值判定输入；各评价器仍按其固定算法完整产出报告块，结果页按报告内容统一展示。
   - `ies.evaluation-report@1.0.0` 升级为双语兼容契约：在完全向后兼容既有纯字符串的同时，允许 `title`、`summary`、`metrics[].label`、`charts[].{title, x_label, y_label}`、`charts[].series[].label`、`tables[].title`、`tables[].columns[].label` 及 `tables[].rows[][]` 文本单元格使用 `{"zh-CN"?: string, "en-US"?: string}` 本地化对象；前端结果页与后端 Excel 导出按当前/请求语言统一解析渲染。
   - 清理 `frontend/src/features/results/EngineeringTabView.tsx` 中已无数据来源的 `0.x` 遗留 `env.co2` / `factor_version` / `rel.*` 占位卡片与冗余文案。

## 3. 被否决的替代方案

- **在系统建模画布（设备节点）上提前绑定碳排放因子**：会将特定下游评价视角（碳核算、生命周期评价、水足迹等）反向侵入纯技术+财务的设备模型与装配契约，违背模块自治原则，且每增加一种评价器就需要改动设备原型与画布表单，予以否决。
- **在 `CalculationConfig` 中仅保存 `preset_id` 并在运行期回查插件包预设**：违背不可变快照与单当前生效版本原则（插件升级或调整预设数值会静默改变既有项目配置语义），予以否决；改用 Copy-on-Pick 直接落盘具体 `{value, unit}`。
- **为评价器引入独立插件数据文件表与附件管理 API**：针对 `factor_presets` 等静态参考表增加数据库表与运行期附件生命周期属于过度设计，违背 `ADR-0018` 适度防御与最小必要实现原则，予以否决；大尺度自定义动态因子序列复用现有「数据管理」数据集（`data_repeat` / `data_full` / `price_series`）即可闭环。
- **选项 B（给 `indicators` 增加逐指标启停开关与阈值合格线输入）**：会在所有评价器上强加额外的运行时过滤协议与阈值判定 UI，而多数指标彼此存在计算依赖（如总排放依赖电/气分项），且阈值判定可通过专用评价器参数或后续需求独立引入，现阶段予以否决。

## 4. 切片推进与回滚方案

- 按 `S1`（`ADR-0022`、架构宪法 `1.29.0`、单源单位 `kgCO2`、`plugin` / `evaluation-report` / `market-index` 公开 Schema 与中英文开发者规范及 Roadmap 封板）→ `S2`（后端 `parameter_bindings` 校验/重映射模块、目录暴露、配置/预检/提交闸门、删除保护、克隆/项目包闭环、阶段输入 `unit_conversions` 与参数序列物化、双语报告校验与导出）→ `S3`（官方 `ies.evaluator.carbon_reliability@1.1.0` 与 `ies.evaluator.sample_carbon@1.1.0` 升级、Market 索引/站点/网关与 MCP 适配）→ `S4`（前端计算配置评价器结构化绑定表单与 Copy-on-Pick 预设、扩展中心指标/预设展示、双语结果渲染与 `0.x` 死卡片清理、双语使用者指南及 Docker Playwright 端到端验收）顺序推进。
- 各切片在 `worktrees/` 独立分支经 Docker 验证与 Codex 审查通过后提交合入，必要时可按切片提交回退。
