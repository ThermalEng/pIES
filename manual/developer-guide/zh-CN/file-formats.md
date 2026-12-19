# 文件格式标准

> 文档状态：生效契约；规范版本：`1.2.0`；上位规范：[架构宪法](ARCHITECTURE_CONSTITUTION.md)

pIES 的核心业务文档与离线交换包使用独立、可验证的公共格式，字段级定义以 `formats/` 下对应权威章节为准。

## 公共文件契约总览

| 格式契约 | 推荐文件名 / 后缀 | 职责 | 主要消费者 |
|---|---|---|---|
| [设备模型 YAML 与设备原型包](formats/device-model-yaml.md) | `*.device.yaml` / `*.device.zip` | 自包含设备原型身份与分类分层、物理参数、五类端口、声明式方程、同构默认经济参数与可选自带初始序列 | 设备库中心、设备市场选型卡片、建模画布 Copy-on-Drop 克隆 |
| [设备数据 CSV](formats/device-data-csv.md) | `*.data.csv` | 无 `device_id` 耦合、带连续 `step`、分辨率与逐列物理单位的通用时序输入（可上传、原型导入或由数据生成器产出） | 数据导入、数据生成器 DAG、装配端口量纲列绑定、序列物化 |
| [价格序列 CSV](formats/price-series-csv.md) | `*.price.csv` | 直接绑定到已建设备端口的能源全期、循环或日内价格曲线（可上传、原型导入或由数据生成器产出） | 数据导入、数据生成器 DAG、装配端口计费核对、价格物化 |
| [财务 YAML 契约](formats/finance-yaml.md) | `finance_profile.yaml` / `finance_overrides.yaml` / `effective_finance.yaml` | 地区通用财税规则、标准财税/折旧科目字典与项目级稀疏覆盖快照 | 财务合并器、装配财税科目校验、生成与评价 |
| [装配 YAML](formats/assembly-yaml.md) | `*.assembly.yaml` | 四字段项目基线（含 `operation_years`）、自包含设备节点（内联参数/端口/方程/来源绑定与 `economics`）、连接拓扑与规划配置 | 装配校验器 |
| [网络边界与系统方程](formats/network-relations.md) | 装配内的 `system_equations` | 跨实例分配、辅助技术变量与未连接端口关闭语义 | 装配校验、公共技术贡献、求解包生成器 |
| [命名金额、支付与资产](formats/finance-relations.md) | 财务三件套内可选全局扩展节 | 项目级全局金额公式、具名收付、组合资产与派生税 | 财务合并器、求解包生成器、结果适配 |
| [Solver Bundle](formats/solver-bundle.md) | `bundle.yaml` + 输入输出目录 | 求解器输入文件、结构化命令、输出清单与结果映射 | 求解运行时、结果适配器 |
| [计算配置](formats/calculation-config.md) | 计算配置映射 | 计算模式、求解包生成器/求解器/一体化算法版本、并联评价器、精度、时限与输出请求（12 字段） | 提交校验、求解包生成器 |
| [项目包](formats/project-package.md) | `*.zip`（根含 `manifest.json`） | 项目工作区、历史版本、数据集版本与数据生成器配方闭包的离线导出导入 | 项目包导入导出器 |
| [算法插件包](formats/algorithm-plugin-package.md) | `plugin.yaml` + `*.algorithm.zip` | 统一计算插件（数据生成/求解包生成/求解/评价/一体化算法）与插件包契约（`1.10.0` 生效） | `backend` 调度器、`job_runner` 与临时计算容器 |

**可人工编写与不可人工编写的界线**：设备模型 YAML、数据 CSV、`FinanceProfile`、`FinanceOverrides` 与装配 YAML 支持人工编写；`EffectiveFinanceConfig` 必须由确定性合并器生成（导入时从来源重新合并验证）；Solver Bundle 只能由生成器产出。

## 从手写文件到计算结果

```text
FinanceProfile（地区基准） + FinanceOverrides（项目覆盖）
        │
        ▼ 确定性合并
EffectiveFinanceConfig（不可变快照）
        │ 精确引用
        ▼
自包含装配 YAML（可由设备原型克隆生成） + 数据/价格 CSV ──→ ValidatedAssemblyArtifact
                                                              │
                                     计算配置 + 评价确认 ─────┼→ 序列物化 → GeneratorProvider → Solver Bundle
                                                                                                      │
                                                                ComputeResult ← ExecutionReceipt ← SolverRuntime
```

装配 YAML 聚焦系统结构、绑定与规划意图，不包含计算配置选项（生成器、求解器、精度等）或进程/路径信息。

## 通用书写规则与 YAML 安全子集

所有公开文本格式共同遵守以下规则：

- **编码与换行**：UTF-8 编码，规范输出采用 LF 换行。
- **命名与标识**：扩展 ID 使用 ASCII 小写命名空间字符串（如 `ies.device.pv`）；局部标识使用 `lower_snake_case` 或短横线并保持文件内一致。
- **版本号**：`schema_version`、插件版本与依赖版本采用带引号的 `MAJOR.MINOR.PATCH`；单个设备模型不设语义版本。
- **数值与金额**：禁止 `NaN`、`Infinity` 或依赖语言实现的特殊标量；财务金额使用 `{value, unit}` 十进制定点字符串原子。
- **时间与单位**：计算与数据序列统一使用从 `0` 开始连续递增的 `step` 与显式 `resolution`，不携带时区；单位必须来自公共单位词汇。
- **路径与安全边界**：文件内路径必须为相对路径，禁止绝对路径、`..`、符号链接逃逸、宿主机路径、密钥凭证及实现模块路径。
- **严格校验**：未知核心字段默认拒绝；扩展字段须放在命名空间化的 `extensions` 下且不得修改核心语义。

YAML 统一使用 **YAML 1.2 安全子集**：两空格缩进，禁止 Tab、自定义 tag、anchor、alias、合并键与重复键。

### 冻结契约基线与项目包依赖

自 `2.0.0` 公众正式版起，自有公开文件契约冻结于 `1.0.0` 基线（完整规则见[公开契约兼容与数据迁移政策](compatibility-and-migration.md)）：

- 同主版本内仅允许向后兼容的可选字段与扩展演进，不维护多版本兼容矩阵、旧字头隐式分发或运行期自动降级。
- 历史冻结快照与已封存结果按原记录保留，不强制用当前程序重新求解历史格式。
- 项目包可移植依赖要求：
  - 每个数据集版本在包内拥有独立元数据与文件目录；
  - 当前草稿、历史版本与证据快照所需的精确财务三件套、规划配置、数据集/价格序列文件、数据生成器配方及历史溯源传递依赖闭包，以及确认导入时的身份重建与引用重映射规则，统一以[项目包](formats/project-package.md#数据集数据生成器配方闭包与价格对象引用完整性)为唯一权威契约。

## 前端表单与规范化

1. **统一入口**：对于以文件契约为权威输入的配置（如设备模型、财务文档、规划完整文档），前端结构化表单提交前必须序列化为完整文档并送入同一后端正式解析入口，避免前后端各自维护第二套解析逻辑。
2. **唯一规范形态**：进入装配产物前，校验器执行安全解析、依赖解析、稳定键排序与注释剥离，形成唯一规范字节与校验回执；两者共同构成进入生成器的唯一凭证 `ValidatedAssemblyArtifact`。

## 设备原型与离线交付最小集

交付一套新的工程设备原型内容时，应提供可独立通过校验的最小闭环：

1. `*.device.yaml` 或包含 `meta.yaml`、`data/*.csv` 与原理图的 `*.device.zip` 设备原型包；
2. 最小合法与典型无 `# device_id` 的 `*.data.csv` / `*.price.csv` 样例；
3. 克隆或内联该设备节点的最小自包含 `*.assembly.yaml`；
4. 正向及常见非法样例的契约测试与可复核计算基线。
