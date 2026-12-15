# 项目包

> 契约标识：`ies.project-package`；目标 `format_version`：`"1.0.0"`（`1.10.0` 生效目标契约）；文件格式：`*.zip`（根含 `manifest.json`）

项目包是项目的离线交换与归档载体，包含项目元数据（含四字段不可变 `project_baseline`：`resolution`、`start_year`、`operation_years`、`scenario_mode`）、当前工作状态（内联自包含设备节点）、历史版本、财务与规划配置、当前计算配置、数据集与价格序列版本（含可选数据生成器配方 `generator_recipe` 及其上游依赖闭包）以及历史结果证据。包内不包含账号、密码、会话、权限或宿主机路径。源库内部 ID 仅作为包内映射键，导入确认时在目标库分配新身份。

## ZIP 目录布局

```text
manifest.json
project.json
draft.json                      # 当前草稿（设备节点均为 Copy-on-Drop 自包含定义）
finance_profile.yaml            # 当前工作状态财务 Profile
finance_overrides.yaml          # 当前工作状态财务 Overrides（无覆盖时为空覆盖文档）
effective_finance.yaml          # 当前工作状态 Effective 快照（由来源合并验证）
planning_config.yaml            # 当前工作状态规划配置（当前无规划时缺席）
calculation_config.json        # 当前计算配置（已保存时携带）
versions/0001.json …            # 包内历史版本快照（设备节点同样自包含内联）
datasets/{dataset_id}/v{version_no}/dataset.json    # 数据/价格序列版本元数据
datasets/{dataset_id}/v{version_no}/{file_kind}.csv # 对应版本数据或价格序列 CSV
evidence/{package_id}.json …    # 历史结果证据（保留来源记录，不伪造本地任务）
version_configs/{NNNN}/*.yaml   # 各历史版本对应的独立财务与规划依赖文件
```

*(注：自 `1.9.0` 起，项目草稿与历史版本中的所有设备节点均已完整内联 `properties`、`interfaces`、`equations`、`asset_origin`、`predefined_interfaces` 与 `economics`，已退役旧版 `models/*.json` 与 `manifest.files.models` 项目私有模型目录。)*

## `manifest.json` 关键结构

`manifest.json` 顶层包含 `format_version`、`package_type: "project"`、`objects: [{path, size_bytes, media_type}]` 与 `files: {project, draft, configs, versions[], datasets[], evidence[], version_configs}`。所有路径必须与 `objects` 清单及包内实际文件一一对应且大小一致，拒绝重复路径、未知字段（含已退役的 `files.models`）或越界路径。

```json
{
  "format_version": "1.0.0",
  "package_type": "project",
  "objects": [
    {"path": "project.json", "size_bytes": 412, "media_type": "application/json"},
    {"path": "draft.json", "size_bytes": 1840, "media_type": "application/json"},
    {"path": "finance_profile.yaml", "size_bytes": 190, "media_type": "application/yaml"},
    {"path": "finance_overrides.yaml", "size_bytes": 96, "media_type": "application/yaml"},
    {"path": "effective_finance.yaml", "size_bytes": 280, "media_type": "application/yaml"},
    {"path": "versions/0001.json", "size_bytes": 1820, "media_type": "application/json"},
    {"path": "datasets/7/v2/dataset.json", "size_bytes": 388, "media_type": "application/json"},
    {"path": "datasets/7/v2/data.csv", "size_bytes": 1024, "media_type": "text/csv"},
    {"path": "version_configs/0001/finance_profile.yaml", "size_bytes": 190, "media_type": "application/yaml"},
    {"path": "version_configs/0001/finance_overrides.yaml", "size_bytes": 96, "media_type": "application/yaml"}
  ],
  "files": {
    "project": "project.json",
    "draft": "draft.json",
    "configs": {
      "finance_profile": "finance_profile.yaml",
      "finance_overrides": "finance_overrides.yaml",
      "effective_finance": "effective_finance.yaml"
    },
    "versions": ["versions/0001.json"],
    "datasets": ["datasets/7/v2/dataset.json"],
    "evidence": [],
    "version_configs": {
      "0001": {
        "finance_profile": "version_configs/0001/finance_profile.yaml",
        "finance_overrides": "version_configs/0001/finance_overrides.yaml"
      }
    }
  }
}
```

### `files.version_configs`

每个带有 `effective_finance` 或 `planning_config` 引用的历史版本 `versions/NNNN.json`，必须在 `files.version_configs["NNNN"]` 携带对应 YAML 文件（`finance_profile`、`finance_overrides`、`effective_finance`、`planning_config`，无对应配置时保持缺席）。导入时必须依据包内原始 `FinanceProfile` 与 `FinanceOverrides` 重新合并校验财务快照（若目标库已存在同 ID Profile 但内容冲突则拒绝导入），绝不用当前配置或目标库最新 Profile 替代历史版本依赖。

### 数据集、数据生成器配方闭包与价格对象引用完整性

- 导出项目包前要求项目内无尚未生成（`0` 版本）或待重新生成的数据生成器数据集，确保导出的离线归档始终携带完整已物化的标准 CSV。
- 当前草稿、历史版本与证据快照中，凡被设备节点 `predefined_interfaces` 或 `economics.energy_tariffs`（`time_series` 与 `monthly_daily`）引用的数据集版本与价格序列对象，**以及两类传递上游依赖**：① 已纳入闭包的活跃生成器数据集自身的最新物化版本，及其当前 `generator_recipe` 传递引用的上游数据集最新版本（含未被画布直接绑定的 `data_raw` 原始参考序列与中间生成器数据集，确保即便当前草稿绑定了历史旧版本，导入后全部生成器仍直接为已同步且可立即提交计算）；② 被已导出（含历史项目版本引用的）已物化数据集版本 `provenance.generator_generation.upstream_versions` 传递引用的**精确历史 `dataset_version_id`**（例如历史版本绑定 `B@1`，而 `B@1` 由已退居历史的 `A@1` 生成，则 `A@1` 亦须一并随包携带）——上述全部版本均须在 `files.datasets` 中完整携带对应元数据（`dataset.json` 保留自描述 `generator_recipe: {plugin_ref, parameters, seed, reference_paths, declared_output}`，使导入校验与重映射无需读取插件清单即可按 `reference_paths` 精确识别全部列引用路径，不与同形普通参数混淆）与 CSV 文件及各版本自身的 `provenance.generator_generation`（均计入合法引用闭包，不被孤立条目检查拒绝；缺少任一被引用或递归上游数据/价格版本、配方引用悬空或包含闭包外孤立条目时均在上传校验边界明确拒绝，严禁静默跳过或保留悬空源库引用）。
- 确认导入时在目标库按拓扑依赖顺序重建数据集、版本、对象存储记录与 `generator_recipe`，并将草稿、历史版本、`generator_recipe.parameters`（按 `generator_recipe.reference_paths`）以及各已物化版本自身的 `provenance.generator_generation`（`parameters` 按该版本快照自身的 `reference_paths` 重写 `dataset_id`，`upstream_versions` 的键重映射为目标 `dataset_id`、值一对一重映射为目标库对应的精确 `dataset_version_id`）全部重映射为目标库新身份，确保导入后纯函数直接判定为已同步、历史版本与当前版本溯源各自准确，无需重新生成即可直接查看曲线或求解。

### 当前计算配置与生态插件依赖（零全局设备库与数据生成器运行锁）

- `files.configs.calculation_config` 可指向包内 `calculation_config.json`，正文遵循 12 字段 `ies.calculation-config@1.0.0`。确认导入后成为新项目的首个计算配置修订；未携带此文件时计算配置留空。
- **设备节点自包含免依赖**：由于项目内所有设备节点的物理方程、端口与经济定义均已随 `draft.json` 和 `versions/NNNN.json` 自包含携带（节点上的 `source_prototype` 仅为只读溯源标签），**导入项目包不再要求目标实例安装或启用任何全局设备库原型**。
- **求解与评价插件精确依赖检查（数据生成器免预装锁）**：上传提案阶段仅核对 `calculation_config.json` 中显式引用的求解与评价插件精确版本（`generator` / `solver` / `evaluator` / `algorithm` 的 `ID@版本`）。若目标成员尚未安装并启用所需计算插件，`params.reasons` 列出缺失插件 `ID@版本` 并提示前往「模型与算法」页面安装启用后重试；因生成数据集的静态 CSV 已随包完整携带，**导入项目包并查看曲线或直接提交优化求解不强制目标实例预装 `data_generator` 插件**（仅在编辑生成器配方或触发整体重新生成时核对当前成员已安装启用对应 `data_generator` 的 `ID@版本`）；仅出现于历史结果证据中的插件引用不要求安装。

## 两阶段导入语义

1. **上传与提案**：校验归档完整性、Manifest 结构、自包含设备节点结构与方程契约、数据与价格引用闭环、财务合并一致性及计算插件可用性，失败时通过 `params.reasons` 返回完整诊断；校验通过则生成暂存提案（不创建项目）。
2. **确认发布**：在单一数据库事务内新建目标项目、重建配置修订、数据集与价格序列版本以及草稿与历史版本引用映射并发布提案，任一步骤失败整事务回滚，不产生半成品项目，已接受提案仍可重试。
