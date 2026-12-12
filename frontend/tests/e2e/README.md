# Playwright 浏览器验收

在仓库根目录调用与 CI 共用的 [测试入口](../../../.github/ci/README.md)。每次运行启动独立 Compose 项目、空数据库和临时数据目录，结束时清理。应用端口由 Docker 分配，浏览器从测试网络访问 Web。

```bash
# 项目、设备和导入
bash .github/ci/test-stack.sh device-prototypes-v190.spec.ts device-yaml-extension.spec.ts device-data-csv-gui-submit.spec.ts

# 示例工程、反向代理和排队取消
bash .github/ci/test-stack.sh offline-demo-closure.spec.ts finance-entry-port.spec.ts queued-task-cancel.spec.ts
```

每个分片使用一个 Chromium worker。普通场景先执行。选中反向代理用例时，浏览器使用测试网络中的 8081 端口。排队取消在同一栈内单独执行一次，临时关闭后端内嵌调度器，保留 Job Runner 和已安装的套件，结束后恢复。外部设备通过公开接口安装，随普通用例收集。

报告保存在 `test-results/main/` 和 `test-results/queued/`，包含 HTML、失败截图和 trace。验收规则见[浏览器探索与自动回归](../../../manual/developer-guide/zh-CN/frontend.md)。

## 用例边界

- 每个场景使用独立用户和项目。从公开入口登录，优先用角色、标签和可见名称定位。通过真实拖放、连线、编辑、上传和提交完成被验收动作。检查页面错误和异常请求。
- 非被测前置数据可通过公开 API 准备。通用会话和地址来自 `fixtures/`。按需从 `setup/api.ts`、`setup/devices.ts`、`setup/assembly.ts`、`setup/finance.ts` 引用准备函数。需要完整财务工程时才用 `financial-scaffold.ts`。
- 重新打开项目后检查节点、参数和绑定是否保留。任务提交后核对实际冻结的版本。历史页面和 Excel 对照该任务的封存记录，禁止从当前草稿推算历史结果或在浏览器中复算财务指标。
