# API 适配

> 代码边界：`backend/iesplan/api/`；传输规范：[公共契约](../contracts.md)、[MCP 协同适配](../mcp.md)

`api` 是纯粹的传输适配层，同时承载面向前端的 HTTP REST 路由与面向外部 AI 客户端的同进程无状态 Streamable HTTP MCP 入口（`/api/mcp`），负责把路由或 JSON-RPC 参数、隔离认证上下文与请求载荷翻译为应用用例命令，并将应用结果或异常映射为符合公共契约的响应。判断适配层职责是否干净的标准是：**将同一用例切换为 REST、MCP、CLI 或后台命令调用时，无需从适配层抽离任何业务逻辑，且禁止在后端内部通过回环 HTTP 互调**。

## 职责与边界

- **负责**：FastAPI 路由与无状态 `/api/mcp` 协议解包、媒体类型/大小限制；按入口用途严格隔离的认证依赖解析（窗口会话 Cookie/Bearer 仅服务常规 REST，专用 MCP 凭证仅服务 `/api/mcp`，统一生成不携带原始密钥材料的调用者上下文）；Pydantic 请求/响应 DTO 校验；统一顶层命名包装、MCP 工具结果与标准错误信封转换；按会话与项目权限校验归属后的受控流式下载响应。
- **不负责**：直接导入或查询 ORM 模型、拼接对象存储路径、在路由内执行 `commit`/`rollback`、串联多个应用用例、或返回新旧兼容并集响应。

## 请求处理流

```text
HTTP 请求
  ↓ Pydantic DTO 结构校验（类型、必填项、禁止未声明字段）
  ↓ 认证依赖 → 构建 ActorContext（不把原始凭证传入业务层）
  ↓ 构造命令并调用单个 application 用例
ApplicationResult / AppError
  ↓ 顶层命名包装序列化（OpenAPI / response_model）或标准错误信封映射
HTTP 响应（200 / 201 / 202 / 204 / 4xx / 500）
```

## 开发与校验规范

- **统一包装与状态码**：成功 JSON 响应使用语义化顶层键（列表使用 `{items, total}` 或 `{items, next_cursor}`），禁止 `{data, meta}` 通用包装，具体结构由 FastAPI `response_model` 与端点契约测试保障；`400` 用于业务规则失败，`422` 用于请求结构或 Schema 不可处理，`409` 用于资源重名或同版本冲突等业务状态冲突（完整定义见[公共契约](../contracts.md#http-语义)）。
- **字段与精度安全**：统一 `snake_case`，ID 为不透明字符串，精确金额采用十进制字符串，禁止暴露内部路径、堆栈或 SQL 细节。
- **OpenAPI 为唯一字段源**：新增或修改端点时先对齐应用用例与 Pydantic `response_model`，由运行程序自动生成 OpenAPI 文档并补充权限、状态码、错误信封与关键数值往返测试。

## 插件兼容性与实例升级接口

面向项目进入前检测与项目内插件实例升级（机制与政策见[公开契约兼容与数据迁移政策](../compatibility-and-migration.md#52-插件--项目实例三入口实例升级机制)）：

- **`GET /api/projects/{project_id}/plugin-compatibility`**（需项目 `view` 权限）
  - 响应体：`{project_id, compatible, upgradeable_count, incompatible_count, items}`
  - `items[]` 字段：`instance_key`、`scope`（`calc_config` / `data_generator`）、`slot`（`generator` / `solver` / `algorithm` / `evaluator` / `null`，`data_generator` 为 `null`）、`dataset_id`、`dataset_name`、`kind`、`stable_id`、`is_official`、`instance_version`、`installed_version`、`status`（`compatible` / `upgradeable` / `incompatible`）、`upgrade_mode`（`auto_compatible` / `plugin_script` / `null`）、`reason_code`、`message`、`via_deprecated_wrapper`。
- **`POST /api/projects/{project_id}/plugin-compatibility/upgrade`**（需项目 `edit` 权限）
  - 请求体（可选，禁止未知字段）：`{target_keys?: string[] | null}`（省略或为 `null` 时升级项目内全部可升级实例；传入 `instance_key` 列表时仅升级指定项）。
  - 响应体：`{project_id, upgraded, failed, calculation_config_revision, report}`
    - `upgraded[]`：`instance_key`、`scope`、`slot`、`dataset_id`、`dataset_name`、`kind`、`stable_id`、`is_official`、`from_version`、`to_version`、`upgrade_mode`；
    - `failed[]`：`instance_key`、`stable_id`、`from_version`、`to_version`、`reason_code`、`message`；
    - `calculation_config_revision`：生成的新计算配置修订号（未改动时为 `null`）；`report` 为升级后重新计算的 `plugin-compatibility` 报告。

## 数据集接口

- **`GET /api/projects/{project_id}/datasets/{dataset_id}/versions/{version_no}/download`**（需项目 `view` 权限）
  - 校验项目访问权限、数据集项目归属及指定版本号存在后，返回该版本 `file_kind="data"` 的原始 CSV 字节流（`Content-Type: text/csv; charset=utf-8`）。
  - 响应头 `Content-Disposition` 按 `attachment` 格式提供安全 ASCII `filename` 回退与 RFC 5987 UTF-8 `filename*`（由数据集名称与 `_v{version_no}.csv` 派生）；跨项目访问或数据集/版本/数据文件不存在返回 `404`。
