# CalculationConfig

> 契约标识：`ies.calculation-config`；`schema_version`：`"1.0.0"`；消费者：任务提交校验、调度编排与选定计算插件容器

`CalculationConfig` 固定单次计算任务的全部求解与评价插件选择及运行参数。计算按项目基线（`project_baseline`）完整连续时间轴执行；时序合成与派生已在「数据管理」阶段由数据生成器（`data_generator`）物化为不可变数据集版本，本契约不包含序列生成/预测配置、典型日缩减、规划目标约束、设备参数、财务规则或装配连接内容，与 `ValidatedAssemblyArtifact` 独立冻结。

## 顶层字段

`1.10.0` 单向求解与评价流水线生效目标契约包含以下 **12 个必需顶层字段**（已将序列生成迁入「数据管理」数据集 DAG 并移除原 `predictions` 字段；`generator`、`solver`、`algorithm` 与 `seed` 无值时须显式传 `null`，禁止省略），拒绝未知字段与非有限数值：

| 字段 | 类型与格式 | 说明 |
|---|---|---|
| `schema` | 字符串 | 固定为 `ies.calculation-config` |
| `schema_version` | 字符串 | 固定为 `"1.0.0"` |
| `mode` | 非空字符串 | 计算模式，须在所选求解包生成器或一体化算法声明的 `modes` 中（内置为 `planning`） |
| `generator` | `<ID>@<版本>` 或 `null` | 所选求解包生成器（`kind: generator`）精确引用（分步模式必填；一体化模式固定为 `null`） |
| `solver` | `<ID>@<版本>` 或 `null` | 所选求解器精确引用（分步模式必填；一体化模式固定为 `null`） |
| `algorithm` | `<ID>@<版本>` 或 `null` | 所选一体化算法精确引用（一体化模式必填；分步模式固定为 `null`） |
| `evaluators` | 数组（可为 `[]`） | 并联后置评价器列表，每项为 `{evaluator: "<ID>@<版本>", parameters: {...}}`，`evaluator` 引用不可重复；`[]` 表示跳过评价环节直接交付已还原的标准工程解与逐时曲线 |
| `precision` | 枚举 | 计算精度：`low`、`medium`、`high` |
| `time_limit_seconds` | 正整数 | 请求求解时限（秒） |
| `options` | 对象（可为 `{}`） | 核心优化环节分槽参数：分步模式允许 `{generator, solver}` 子对象，一体化模式允许 `{algorithm}` 子对象（缺省子槽位视为空对象 `{}`），分别按对应插件的 `parameters_schema` 独立校验（评价参数已在 `evaluators[].parameters` 内携带，互不冲突） |
| `seed` | 整数或 `null` | 随机种子（禁止布尔值） |
| `outputs` | 非空字符串数组 | 请求发布的结果输出项（顺序保留，如 `["solution", "metrics"]`） |

### 两种核心求解组合规则

| 字段 | 分步模式（`generator + solver`） | 一体化模式（`algorithm`） |
|---|---|---|
| `generator` | 精确引用 | `null` |
| `solver` | 精确引用 | `null` |
| `algorithm` | `null` | 精确引用 |
| `evaluators` | `0..N` 个独立评价器（分步模式同样支持 `[]`，因原变量列号还原已由平台底座在 `solver` 后自动完成） | `0..N` 个独立评价器（支持 `[]`） |

保存与任务提交闸门严格校验上述互斥规则，禁止同时指定 `algorithm` 与 `generator`/`solver` 或全部置为 `null`。

## JSON 示例

```json
{
  "schema": "ies.calculation-config",
  "schema_version": "1.0.0",
  "mode": "planning",
  "generator": "ies.generator.milp@1.0.0",
  "solver": "ies.solver.highs@1.16.3",
  "algorithm": null,
  "evaluators": [
    {
      "evaluator": "ies.evaluator.finance@1.3.2",
      "parameters": {}
    }
  ],
  "precision": "medium",
  "time_limit_seconds": 43200,
  "options": {
    "generator": {},
    "solver": {
      "strategy": "auto"
    }
  },
  "seed": 42,
  "outputs": ["solution", "metrics"]
}
```

## 时限预算与校验边界

- **求解时限与外层监督**：Worker 调度框架通过只读 `/work/in/request.json` 将用户请求的 `time_limit_seconds` 原样传给所选 `solver` 容器插件（由求解器插件自行控制内部算法时限，如官方 HiGHS 的 `--time_limit`），并在外层容器监督预留 `+600` 秒有界宽限用于启停、MPS 读模与解写出；整体壁钟仍须在部署策略 `max_timeout_seconds` 允许范围内（超限在启动前拒绝）。
- **静态能力与可组合检查**：配置保存与任务提交阶段校验 `mode`、`precision`、`outputs`、上下游插件公开数据契约标识（`produces` / `consumes` 匹配及可选 `companions` 限制），并对同时声明 `math_model` 的生成器与求解器执行静态数学能力匹配（支持 `lp ⊆ milp` 等连续退化包容；条件求解能力如 `sos1` 缺失仅作非阻断提醒，不阻断配置保存，由求解启动前按实际模型包实例精准裁决），同时分别按各插件 `parameters_schema` 独立校验 `options` 子槽位与 `evaluators[].parameters`；不兼容组合在保存/提交闸门直接拒绝，不在执行期猜测转换。
- **跨实体/因子绑定、删除保护与克隆/项目包闭环**：当所选插件的 `parameters_schema` 为 `evaluators[].parameters` 或 `options.algorithm` 中的参数声明了 `project_reference`、`factor_reference` 或 `data_reference` 引用标注时，配置中仅填写具体的实体引用值、数据集列引用值或常数因子（不得将标注键本身写入配置），配置保存、运行前预检（precheck）与任务提交闸门统一核对所引用的画布设备/端口与项目数据集列存在、非 `data_raw` 且满足过滤条件与物理（乘积）量纲一致；选用插件 `factor_presets` / `parameter_presets` 仅执行 Copy-on-Pick 值拷贝，不写入运行期预设引用。仍被最新 `CalculationConfig` 引用的数据集禁止删除（`409 DATA-DAG-002`）；任务提交时将其物化版本一并冻结进 `CalcSnapshot` 并导出至 `/work/in/series/parameters/*.csv`；项目克隆与离线项目包导出/导入自动将其纳入数据集闭包并 1:1 重映射数据库实体 `dataset_id`。
- **一次性契约迁移与历史快照只读保护**：升级 `1.10.0` 时先收口未终结任务，由版本化数据库迁移将项目已保存的可编辑 `CalculationConfig` 修订一次性剥离原 `predictions` 字段收敛为 12 字段格式，运行期代码仅维护单一当前契约。历史已完成任务直接从已封存 `Evidence` 展示结果，历史冻结 `CalcSnapshot` 原样只读保留，严禁原地修改历史冻结数据。
