# 按业务变更选测

本地和 GitHub Actions 共用 [选择器](select_tests.py)、Docker 脚本、用例和夹具。以下命令均在仓库根目录执行。开发提审时说明变更涉及的输入、动作、公开契约、失败语义和自检范围。审查方据此选测、维护测试和验收。依赖新接口的用例可以在接口实现后补齐，验收依据要先明确。

## 查看或运行计划

```bash
# 当前工作区相对 HEAD，含暂存、未暂存和未跟踪文件
bash .github/ci/plan.sh

# 与指定提交比较，复现首次打开 PR 的选测
EVENT_NAME=pull_request PR_ACTION=opened bash .github/ci/plan.sh "$PR_BASE"

# 按相同计划串行执行，省略基线时使用 HEAD
bash .github/ci/plan.sh --run master

# 仅查看显式全量，不执行全套
FULL_SUITE=true bash .github/ci/plan.sh
```

默认按 push 选测。复现 PR 更新用 `PR_ACTION=synchronize` 和相同基线、目标及事件。找不到基线时扩大到全量。CI 只负责传入事件、分片调度、缓存、报告与汇总。无关文档可不选业务用例。未知代码范围扩大选择。全量和重型分片优先交 CI。

## 复现单个文件或分片

把计划里同一分片的 `tests` 文件列表传给对应入口。每个入口也可以只接收其中一个文件。不要把计划文本当作 Shell 脚本执行。

| 关注的行为 | 定向运行示例 |
| --- | --- |
| 配置及求解文件的公开契约 | `bash .github/ci/test-backend.sh tests/test_calculation_config_schema.py tests/test_solver_bundle_schema.py` |
| 设备、经济输入、任务冻结 | `bash .github/ci/test-backend.sh tests/test_device_prototypes.py tests/test_device_economics_inputs.py` |
| 取消、重试及事务 | `bash .github/ci/test-backend.sh tests/test_tasks_api.py tests/test_task_transactions.py tests/test_task_retry_pg.py` |
| 前端状态和映射 | `bash .github/ci/test-frontend-logic.sh task_selection.test.mjs` |
| 真实页面与容器交接 | `bash .github/ci/test-stack.sh offline-demo-closure.spec.ts queued-task-cancel.spec.ts` |
| 独立空库启动 | `bash .github/ci/test-stack.sh` |
| 容器隔离及停止 | `bash .github/ci/test-job-runner.sh` |
| 官方插件 | `bash .github/ci/test-plugins.sh tests/official_suite/test_campus_project_chain.py` |
| 市场、投稿网关 | `bash .github/ci/test-market.sh` 和 `bash .github/ci/test-gateway.sh` |

后端支持 pytest 节点名。涉及 PostgreSQL 时入口自动启动独立数据库，每例使用独立 schema。JUnit 位于 `ci-artifacts/backend/pytest.xml`。市场自检默认使用官方基础镜像，排查运行环境差异时可显式设置 `PIES_PLUGIN_BASE_IMAGE`，须单独注明与默认环境的差异。已有同依赖版本的后端镜像可通过 `BACKEND_TEST_IMAGE` 复用，后端和官方套件均挂载当前工作树。涉及插件包或镜像内容的改动须重建。浏览器操作与报告见 [Playwright 说明](../../frontend/tests/e2e/README.md)。

## 取舍与验收

- 公开格式和拒绝条件由格式用例负责。任务测试关注权限、状态、事务、实际冻结与重试复用。只验证状态时直接准备最小前置状态。
- 平台计算链检查交给插件的实例、参数、单位、数据列、时间顺序和配置。输入预期来自用户设定、示范包或格式规范。禁止在测试里另写求解、计价或财务算法反推期望值。
- 交接后检查公开输出契约、状态、记录身份和封存。页面与导出核对同一任务的记录。
- 已有固定数值案例归入官方插件套件，复用平台交接测试的输入，直接比对原案例的预期值。
- 审查时优先复用现有用例。合并前确认前提、操作、观察点和失败原因等价。业务缺陷退回开发，测试问题由审查方根据规范修复。区分未选、跳过、失败和通过，记录实际验证范围。
