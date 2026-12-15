# 扩展体系

> 文档状态：生效蓝图；规范版本：`1.2.0`；上位规范：[架构宪法](ARCHITECTURE_CONSTITUTION.md)

pIES 将“声明式业务内容”与“可执行计算能力”分开扩展：设备模型以纯数据文档接入，计算生成、受控执行、结果适配与存储则通过所属模块的公开 Protocol 注册。

## 扩展角色划分

| 扩展类型 | 所属模块 | 固定内容与版本机制 | 发现与运行方式 |
|---|---|---|---|
| 自包含设备原型 | `devices` | 稳定 `device.id` + 发布 `revision` + 统一 `ies.device-model` schema（单文件 `.device.yaml` 或 `.device.zip` 原型包，无单设备语义版本） | 声明式 YAML/ZIP 解析发布，支持携带分类分层、默认经济与自带序列，拖入项目即 Copy-on-Drop 克隆 |
| 计算环节与算法插件（`1.10.0` 生效） | `computation` / `customization` | 统一 `ies.algorithm-plugin@1.0.0`（`plugin.yaml`），覆盖 `data_generator`、`generator`、`solver`、`evaluator` 与 `algorithm` 五类，按 `(kind, stable_id)` 维护唯一当前生效语义版本 | 内置与第三方插件统一封装为计算镜像，由 `backend` 经 `job_runner` 拉起临时断网容器执行，永不热加载进控制面进程 |
| 存储适配器 | `storage` | 命名空间 ID + 三段式语义版本 | 组合根注入，仅负责字节级存取与健康状态 |

受信任的平台基础能力（如存储适配器、`job_runner` 容器执行桥接与内置还原层）在进程启动时由组合根完成静态发现、校验与原子发布；而设备模型与五类 `ies.algorithm-plugin` 容器插件作为受管数据库与对象存储中的不可变记录管理，支持免服务重启动态安装与启停，控制面进程永不热加载用户代码，亦不存在跨模块的全局注册表。

## 边界划分与运行时模块化验收门禁

- **按文件交接与不可变节点划分容器**：容器化仅用于需要隔离执行、资源控制或可替换的计算节点；设备方程解析、单位换算、装配校验与纯函数数学库保持为可复用 Python 库，避免为形式化拆分引入无谓容器通信。
- **四类运行时模块化门禁**：
  1. **独立构建**：计算插件与扩展包可完全脱离完整后端主程序独立构建与自检；
  2. **独立执行**：仅依靠公开 JSON/CSV/YAML 文件契约与标准 `/work/in` 输入即可作为独立 CLI 进程运行并输出合法产物；
  3. **可替换性**：更换符合契约的插件无需修改 `backend` 调度、API 路由或其他领域模块；
  4. **依赖隔离**：计算镜像不得依赖主程序内部库（零 `iesplan`）、数据库、ORM、Redis 或后端内部业务服务，并以“仅按公开文件契约编写的零依赖独立参考插件无需改动主程序业务逻辑即可跑通”作为核心验收门禁。

## 设备原型接入

设备描述符来源于[设备模型 YAML 与设备原型包](formats/device-model-yaml.md)，统一承载分类分层元数据（`category` / `tier` / `tags`）、标量技术参数（`properties`）、五类时序接口（`interfaces`）、受限声明式方程（`equations`）以及可选同构默认 `asset_origin`、`predefined_interfaces`、`economics` 与 `data/*.csv` 标准初始序列。

- 设备原型禁止内嵌地区税率、折旧制度、计算精度或代码执行路径；
- 原型拖入项目画布后即克隆为项目内自包含节点（Copy-on-Drop），对全局设备库零运行期卸载锁；
- 新增设备原型无需在前端、装配或生成器中编写设备 ID 特判分支。

## 方程能力扩展

`modeling` 维护统一的受限方程语法、公共 AST 与数学贡献契约，不设立“每设备一条命令”的扩展注册表。扩展方程操作符或函数时须满足：

1. 对全部设备保持统一语法、类型、量纲与时间索引规则；
2. 明确操作符的复杂度与确定性约束；
3. 输出与求解器无关的变量、约束与映射元数据；
4. 同步更新通用生成器降级能力与契约测试。

## 计算环节与插件体系

计算全流程通过清晰的容器阶段与平台还原层解耦数学构模、求解执行与多维评价（详见[算法插件包](formats/algorithm-plugin-package.md)与[模型与算法](customization-center.md)）：

- **数据生成插件（`data_generator`）**：归属「数据管理」阶段，通过 `output_contract` 静态声明或推导输出列与物理单位，按项目数据集逻辑列引用 DAG 的确定性拓扑序运行，直接产出标准单列/多列 `ies.device-data` 或 `ies.price-series` CSV 版本。
- **核心优化求解插件（`generator` / `solver` / `algorithm`）**：求解包生成器（`generator`）执行唯一业务单位到求解内部单位的正向转换并产出求解输入与 `variable_map`；`solver` 仅消费模型文件并输出求解器无关的标准原变量解；`algorithm` 跳过 `generator + solver` 拆分直接输出业务单位标准工程解。
- **`backend` 受限子进程结果还原（`ResultAdapter`）**：在分步模式 `solver` 结束后由 `backend` 在独立受限子进程中流式结合 `variable_map` 与执行回执完成唯一反向单位换算，忠实还原出与 `algorithm` 完全同构的业务单位标准工程解（退出即释放内存，不替第三方求解器做重新验算）。
- **并联评价插件（`evaluator`）**：`0..N` 个独立评价器并联只读标准工程解及框架零拷贝硬链接的冻结上下文；官方内置财务评价器输出标准财务评价事实，第三方评价器按自描述 `metrics` / `charts` / `tables` 协议输出报告块并由前端通用渲染。

各插件在 `plugin.yaml` 中显式声明 `consumes` / `produces` 公开数据契约标识、支持的模式/精度及专属 `parameters_schema`（Draft 2020-12），无需修改组合根代码或互相写死插件 ID 即可自由替换。

## 存储与外部数据源

- **存储适配器**：仅封装底层 Blob 字节读写、删除与存在性/大小查询；对象身份、Owner 引用清单、保留策略与中断恢复统一由 `storage` 领域服务管理。
- **外部时序数据**：气象、负荷或价格数据先经过格式与单位校验形成不可变数据版本或价格对象，再在装配或财务文件绑定；数据准备阶段保持来源原始分辨率与连续 `step`，不执行隐式插值或重采样。

## 开发新扩展的标准流程

1. 确定扩展类别（自包含 `ies.device-model` 设备原型 `.device.yaml`/`.device.zip`、五类 `ies.algorithm-plugin` 计算插件或内部存储适配器），分配带命名空间的稳定 ID（插件另配三段式语义版本）；
2. 对计算插件编写 `plugin.yaml`（声明 `consumes`/`produces`、`runtime.entrypoint`、`parameters_schema` 与无网络 `tests` 样例）并按公开文件契约实现独立 CLI 入口脚本；
3. 使用 `contracts/schemas/` 公开 Schema 与 `pies_market.check_pr --docker-selftest` 验证归档安全、输入输出契约、单位边界与离线确定性自检；
4. 在本地实例离线导入或上架公共市场（触发 `job_runner` 受控构建与 `--network=none` 自检门禁）；
5. 通过端到端任务验证在不修改后端调度、API 路由与前端页面代码的前提下完成替换或并联运行。
