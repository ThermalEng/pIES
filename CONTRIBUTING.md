# Contributing to pIES / 参与 pIES 贡献指南

*Official Website: https://pies.maopao.fun/ · Repository: https://github.com/ThermalEng/pIES · Community Market: https://market.pies.maopao.fun/*

Thank you for your interest in contributing to **pIES**! Whether you are an energy engineer reporting a modeling edge case, a researcher sharing a case study, a plugin author publishing new equipment or solvers, or a software developer improving the platform, your contributions are welcome.

感谢你关注并参与 **pIES** 开源社区！无论你是一线能源工程师、高校科研人员、设备模型与算法插件作者，还是全栈/算法开发者，都欢迎以适合自己的方式参与共建。

---

## English

### 1. Ways to Contribute

- **Report Bugs**: Use the [Bug Report](https://github.com/ThermalEng/pIES/issues/new?template=bug_report.yml) form with your pIES version, OS/Docker info, minimal reproduction steps, and redacted logs.
- **Request Features**: Use the [Feature Request](https://github.com/ThermalEng/pIES/issues/new?template=feature_request.yml) form to explain the engineering use case and desired workflow.
- **Ask Questions & Share Cases**: Use the [Question & Modeling Case](https://github.com/ThermalEng/pIES/issues/new?template=question_and_case.yml) form for deployment, modeling, tariff/finance, or case-study discussions.
- **Improve Documentation**: Fix typos, clarify engineering steps, or expand bilingual manuals under `manual/` or the website repository (`ThermalEng/pIES-Web`).
- **Submit Code Pull Requests**: Fix issues or implement approved enhancements in `ThermalEng/pIES`.
- **Publish Devices, Plugins & Regional Presets**: Share reusable equipment models (`.device.yaml` / `.device.zip`), algorithm plugins (`.algorithm.zip`), and regional tariff/finance presets via **[ThermalEng/pIES-Market](https://github.com/ThermalEng/pIES-Market)**.

### 2. Local Development & Testing (Docker-First)

pIES runs and tests entirely inside **Docker & Docker Compose v2** so host machines stay clean and reproducible across platforms:

1. **Prerequisites**: Install Docker and Docker Compose v2 (`docker compose version`).
2. **Clone and branch from `master`**:
   ```bash
   git clone https://github.com/ThermalEng/pIES.git
   cd pIES
   git checkout -b feat/your-change master
   ```
3. **Start the local development stack**:
   ```bash
   docker compose up -d --build
   ```
   The workbench is served at `http://localhost:8080` (built-in help at `http://localhost:8080/help/`).
4. **Run targeted Docker verification**:
   - Inspect `.github/ci/` for the shared Docker test entrypoints used by GitHub Actions (`test-backend.sh`, `test-frontend-logic.sh`, `test-stack.sh`, `test-plugins.sh`, `test-job-runner.sh`, `test-market.sh`, `test-gateway.sh`).
   - Clean up temporary test containers/images when finished (`docker compose down --remove-orphans`).
   - Never commit `.env`, database volumes (`data/`), real `pies_mcp_*` tokens, host-specific absolute paths, or proprietary datasets.

### 3. Architecture & Pull Request Workflow

Before opening a non-trivial PR, please read:
- [Architecture Constitution](manual/developer-guide/en-US/ARCHITECTURE_CONSTITUTION.md) (module boundaries, container-isolated plugins, zero runtime hot-loading into API/Worker processes)
- [Public Contract Compatibility and Migration Policy](manual/developer-guide/en-US/compatibility-and-migration.md) (frozen `1.0.0` contract schemas under `contracts/schemas/` and `2.x` compatibility rules)

**PR Guidelines**:
1. Fork `ThermalEng/pIES` and create a focused branch from `master`.
2. Keep changes minimal, clear, and aligned with the affected module boundary; update bilingual docs/UI strings if user-facing behavior changes.
3. Fill out the PR template (`.github/PULL_REQUEST_TEMPLATE.md`) with clear summary, related issue, and Docker verification notes.
4. Wait for GitHub Actions Docker CI and maintainer review before merge.

### 4. Contributing Devices, Algorithm Plugins & Presets (`pIES-Market`)

You do **not** need to modify pIES core source code to add new energy equipment, data generators, solvers, or evaluators:
- Device models use open `.device.yaml` / `.device.zip` contracts; algorithm plugins use open `.algorithm.zip` zero-SDK container contracts (see [Developer Guide](manual/developer-guide/en-US/README.md)).
- Submit community artifacts to **[ThermalEng/pIES-Market](https://github.com/ThermalEng/pIES-Market)** (or through the built-in Extensions submission workflow pointing to `https://market.pies.maopao.fun/`).

### 5. Licensing & Brand Policy

- **MPL-2.0**: By submitting a contribution to `ThermalEng/pIES`, you agree that your contribution is licensed under the **[Mozilla Public License 2.0 (MPL-2.0)](LICENSE)**, and that you have the right to grant those rights under Section 2.5 of MPL-2.0.
- **Attribution & Third-Party Dependencies**: See **[NOTICE](NOTICE)** and **[THIRD_PARTY_LICENSES.md](THIRD_PARTY_LICENSES.md)**.
- **Trademarks**: Use of the pIES name and official logos is governed separately by **[TRADEMARKS.md](TRADEMARKS.md)**.

### 6. Contact & Private Reporting

- **Public Issues & Feedback**: [GitHub Issues](https://github.com/ThermalEng/pIES/issues/new/choose)
- **Maintainer Email (Security, Trademark Permission, or Collaboration)**: `minchao_li@126.com`
  *(Please do not disclose unpatched security vulnerabilities in public issues; report them privately by email first.)*

---

## 简体中文

### 一、参与贡献的方式

- **反馈缺陷（Bug）**：通过 [缺陷反馈表单](https://github.com/ThermalEng/pIES/issues/new?template=bug_report.yml) 提供 pIES 版本号、操作系统/Docker 环境、最小复现步骤及脱敏日志。
- **提出功能建议**：通过 [功能建议表单](https://github.com/ThermalEng/pIES/issues/new?template=feature_request.yml) 说明实际工程场景与期望方案。
- **使用咨询与案例交流**：通过 [使用咨询与案例交流表单](https://github.com/ThermalEng/pIES/issues/new?template=question_and_case.yml) 探讨安装部署、多能建模、财税参数或工程算例。
- **完善文档与案例**：补充或修正 `manual/` 下的双语手册，或在官网文档仓库（`ThermalEng/pIES-Web`）改进教程与 FAQ。
- **提交代码 PR**：在 `ThermalEng/pIES` 修复缺陷或实现已讨论确认的功能。
- **贡献设备模型、算法插件与地区预设**：通过 **[ThermalEng/pIES-Market](https://github.com/ThermalEng/pIES-Market)** 分享通用设备模型（`.device.yaml` / `.device.zip`）、算法插件（`.algorithm.zip`）以及各省市分时电价与财税预设。

### 二、本地 Docker 开发与验证

pIES 坚持 **Docker 化构建与测试**，无需在宿主机配置复杂的 Python/Node.js/求解器环境：

1. **前置条件**：已安装并启动 Docker 与 Docker Compose v2（`docker compose version`）。
2. **克隆仓库并从 `master` 切出特性分支**：
   ```bash
   git clone https://github.com/ThermalEng/pIES.git
   cd pIES
   git checkout -b feat/your-change master
   ```
3. **启动本地完整服务栈**：
   ```bash
   docker compose up -d --build
   ```
   启动后访问 `http://localhost:8080`（内置离线帮助中心 `http://localhost:8080/help/`）。
4. **按变更范围执行 Docker 验证**：
   - 可参考 `.github/ci/` 下与 GitHub Actions 共用的 Docker 测试脚本（如 `test-backend.sh`、`test-frontend-logic.sh`、`test-stack.sh`、`test-plugins.sh`、`test-job-runner.sh`、`test-market.sh`、`test-gateway.sh`）。
   - 验证完成后注意清理临时测试容器（`docker compose down --remove-orphans`）。
   - 切勿提交 `.env`、`data/` 数据目录、真实 `pies_mcp_*` 凭证、宿主机绝对路径或涉密商业算例。

### 三、架构约束与 PR 协作流程

在提交功能性或跨模块 PR 前，请先阅读：
- [架构宪法](manual/developer-guide/zh-CN/ARCHITECTURE_CONSTITUTION.md)（模块边界、第三方插件容器隔离、严禁在 API/Worker 进程热加载外部代码）
- [公开契约兼容与迁移政策](manual/developer-guide/zh-CN/compatibility-and-migration.md)（`contracts/schemas/` 冻结的 `1.0.0` 公开契约基线与 `2.x` 演进规则）

**PR 提交建议**：
1. Fork `ThermalEng/pIES` 并基于 `master` 创建单一主题的分支。
2. 保持改动精简聚焦；如涉及界面或用户行为变更，请同步更新中英文文档或文案。
3. 按 `.github/PULL_REQUEST_TEMPLATE.md` 填写变更摘要、关联 Issue 与 Docker 验证记录。
4. 等待 GitHub Actions Docker CI 通过及维护者审查合入。

### 四、向社区市场投稿设备与插件（`pIES-Market`）

新增综合能源设备模型、数据生成器、求解器或评价器**无需修改 pIES 主程序源码**：
- 设备模型遵循公开 `.device.yaml` / `.device.zip` 契约，算法插件遵循零私有 SDK 的 `.algorithm.zip` 容器契约（详见[开发者指南](manual/developer-guide/zh-CN/README.md)）。
- 欢迎将可复用的行业设备、评价插件与地区预设投稿至 **[ThermalEng/pIES-Market](https://github.com/ThermalEng/pIES-Market)**（或在本地 pIES「扩展中心」按向导投稿至 `https://market.pies.maopao.fun/`）。

### 五、开源许可与商标规范

- **MPL-2.0 协议**：向 `ThermalEng/pIES` 提交代码或文档贡献，即表示你同意所提交内容依据 **[Mozilla Public License 2.0 (MPL-2.0)](LICENSE)** 授权发布，并确认你有权作出该等授权（见 MPL-2.0 第 2.5 条）。
- **版权署名与第三方许可**：详见 **[NOTICE](NOTICE)** 与 **[THIRD_PARTY_LICENSES.md](THIRD_PARTY_LICENSES.md)**。
- **品牌与商标**：pIES 名称与官方 Logo 的使用规范独立见 **[TRADEMARKS.md](TRADEMARKS.md)**。

### 六、联系方式与私密安全反馈

- **公开问题反馈与交流**：[GitHub Issues](https://github.com/ThermalEng/pIES/issues/new/choose)
- **维护者邮箱（安全漏洞、商标授权、合作交流）**：`minchao_li@126.com`
  *（如发现未公开的安全漏洞，请先通过邮件私密联系维护者，暂勿在公开 Issue 中披露细节。）*
