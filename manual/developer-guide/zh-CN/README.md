# pIES 开发者指南

本指南面向项目维护者、扩展开发者与贡献者，说明系统架构边界、公共数据契约、文件格式标准、模块职责及部署验收方式。

进行具体设计与实现前，应先阅读[架构宪法](ARCHITECTURE_CONSTITUTION.md)了解全局约束，再按需查阅对应格式标准或模块文档；模块文档与对应模块的公开接口及测试共同构成开发依据。

## 指南目录

1. [架构宪法](ARCHITECTURE_CONSTITUTION.md)：全局强制原则与冲突裁决顺序。
2. [系统架构蓝图](architecture.md)：系统分层、端到端业务链、模块边界与依赖方向。
3. [文件格式标准](file-formats.md)：自包含设备原型（`.device.yaml` / `.device.zip`）、无 `device_id` 数据 CSV、财务 YAML、自包含装配 YAML、计算配置、Solver Bundle 与项目包规范。
4. [模块开发手册](module-development.md)：后端各业务模块的职责总览与跨模块协作规范。
5. [领域模型与追溯链](domain-model.md)：草稿、版本、快照、任务与证据的生命周期及不可变追溯关系。
6. [公共契约](contracts.md)：HTTP/JSON 规范、错误信封、单位与时间基准、异步任务与结果读取契约。
7. [扩展体系](extensions.md)：设备内容、方程能力、计算 Provider 与存储适配器的扩展机制。
8. [模型与算法](customization-center.md)：分层设备原型库、算法插件与独立公共市场 pIES Market 规范。
9. [MCP 协同适配](mcp.md)：同进程 Streamable HTTP MCP 适配边界、专用受限凭证、操作权限矩阵、文件交接与官方 Skill 规范。
10. [前端与帮助中心](frontend.md)：前端分层架构、状态管理、GUI 与后端契约边界、帮助中心机制。
11. [部署与运行](deployment.md)：Docker 容器化部署、统一配置、Worker 并发与求解隔离、健康排查及备份恢复。
12. [规范索引与文档边界](normative-index.md)：各文档权威归属与维护约定。

## 按开发任务索引

| 开发任务 | 对应参考文档 |
|---|---|
| 启动装配、Provider 注册与就绪检查 | [组合根与启动](modules/bootstrap.md) |
| 公共基础类型、诊断码、单位换算与时间轴 | [Core 基础能力](modules/core.md) |
| 新增设备原型或维护分层设备库目录 | [设备目录](modules/devices.md)、[设备模型 YAML 与设备原型包](formats/device-model-yaml.md) |
| 编写、校验通用设备/价格时序 CSV 或开发数据生成器插件 | [设备数据 CSV](formats/device-data-csv.md)、[价格序列 CSV](formats/price-series-csv.md)、[算法插件包](formats/algorithm-plugin-package.md) |
| 受限技术方程解析与数学贡献转换 | [技术方程建模](modules/modeling.md) |
| 自包含装配图校验、设备内聚经济配置、端口网络边界与系统方程 | [装配与检查](modules/assembly.md)、[装配 YAML](formats/assembly-yaml.md)、[网络边界与系统方程](formats/network-relations.md) |
| 地区通用财税规则、标准财税科目、命名金额与项目评价 | [财务计算](modules/finance.md)、[财务 YAML](formats/finance-yaml.md)、[命名金额、支付与资产](formats/finance-relations.md) |
| 评估范围、冻结基准与维护费归口说明 | [公共契约](contracts.md#评价范围与冻结基准)、[年度维护金额来源](contracts.md#年度维护金额来源) |
| 数学问题构建与 Solver Bundle 求解包生成 | [计算生成器](modules/generators.md)、[Solver Bundle](formats/solver-bundle.md) |
| 隔离执行求解命令与回执采集 | [求解运行时](modules/solver-runtime.md) |
| 计算全链路、序列物化与结果适配 | [计算生成与求解](modules/engines.md) |
| 封存证据、单解采纳与并联评价输出 | [领域模型与追溯链](domain-model.md)、[公共契约](contracts.md) |
| 不可变对象存储、引用生命周期与孤儿对象清理 | [对象存储](modules/storage.md) |
| 跨模块业务编排与事务边界 | [应用用例](modules/application.md) |
| HTTP 路由、DTO 映射与错误响应 | [API 适配](modules/api.md) |
| 控制面调度、阶段检查点与任务状态 | [Worker](modules/worker.md) |
| 领域表归属、Repository 与数据库迁移 | [持久化](modules/persistence.md) |
| 前端页面、Feature 分层、浏览器验收与帮助中心 | [前端与帮助中心](frontend.md) |
| 分层设备原型库、算法插件与 pIES Market | [模型与算法](customization-center.md) |
| 外部 AI 客户端 MCP 接入、专用凭证与协同知识边界 | [MCP 协同适配](mcp.md)、[API 适配](modules/api.md) |

返回[正式文档入口](../../README.md)或[项目入口](../../../README.md)。
