<div align="center">
  <img src="frontend/src/assets/brand/logo-lockup.svg" alt="pIES Logo" width="210" />

  <h1>pIES — 开箱即用的综合能源系统规划与经济测算工作台</h1>

  <p>
    <strong>拖拖拽拽搭系统 · 一键算清 8760 小时运行与全周期收益 · 配合 AI 助手直接出方案报告</strong><br />
    <em>免费开源 · 免写代码 · 本地运行保护数据 · 有 Docker 即可一条命令跑起来</em>
  </p>

  <p>
    <a href="LICENSE"><img src="https://img.shields.io/badge/License-MPL--2.0-0e5cad.svg?style=flat-square" alt="License: MPL-2.0" /></a>
    <img src="https://img.shields.io/badge/Install-Windows%20%7C%20Linux%20一键安装-2496ED?style=flat-square&logo=docker&logoColor=white" alt="Windows & Linux One-Click Install" />
    <img src="https://img.shields.io/badge/AI%20Ready-MCP%20直出报告-7c3aed?style=flat-square" alt="AI MCP Ready" />
    <img src="https://img.shields.io/badge/Solver-内置工业级%20HiGHS-1e7d32?style=flat-square" alt="Built-in HiGHS Solver" />
    <a href="manual/changelog/README.md#当前版本状态"><img src="https://img.shields.io/badge/Version-v1.11.0-0891b2?style=flat-square" alt="Version v1.11.0" /></a>
  </p>

  <p>
    <strong>简体中文</strong> · <a href="README.en.md">English</a> &nbsp;|&nbsp;
    <a href="#-实景效果演示一个-10-年期园区项目全流程实算">效果实拍</a> ·
    <a href="#-为什么用-pies-代替手工-excel-和黑盒软件">核心优势</a> ·
    <a href="#-配合-ai-助手从杂乱表格到方案报告一步到位">配 AI 出报告</a> ·
    <a href="#-一条命令安装windows--linux">一键安装</a> ·
    <a href="#-使用手册与文档">使用手册</a>
  </p>

  <br />

  <img src="frontend/src/assets/brand/pies-workbench-tour.gif" alt="pIES v1.10.0 实景工作流演示：多能拓扑画布 → 8760h 数据体检 → 11 年现金流与财务指标 → 全局最优装机方案 → 深色工程调度曲线 → AI 协同接入" width="94%" />
</div>

---

## 💡 为什么用 pIES 代替手工 Excel 和黑盒软件？

做园区或建筑的“光储热冷”综合能源方案时，工程师最头疼的往往不是不懂工艺，而是**工具不顺手**：商业软件动辄数万授权且像黑盒一样查不到算法；自己拿 Excel 拼表，电、热、冷、气、峰谷电价、折旧税费一联动就公式满天飞，改一个参数能核对半天。

**pIES 就是为一线能源、暖通、电气与咨询规划技术人员打造的免费本地计算工具**——不需要懂编程，装好就能在浏览器里打开即算：

| 你平时的痛点 | 用 pIES 怎么轻松解决 |
| :--- | :--- |
| **画图与算账两张皮** | 浏览器画布上**直接拖拖拽拽连线**（光伏、储能、热泵、燃气锅炉、电制冷机、电网与各类负荷一应俱全），设备造价、运维费与电价就在侧栏填写，单位换算和能量平衡自动把关 |
| **典型日估算不准、容量靠拍脑袋** | 内置工业级优化求解器，直接按 **8760 小时连续步长** 联合测算未来 10~25 年运行调度，**一次算出最赚钱的光伏 / 储能 / 热泵装机配比** |
| **财务测算和税费太繁琐** | 分时电价、两部制需量电费、增值税进项抵扣、直线折旧、企业所得税、期末残值回收以及**改造前后差额对比**全部自动联算，直接给出 **NPV、IRR、静态/动态回收期与逐年现金流** |
| **数据整理与写汇报占去大半时间** | 既可一键选择导出**中文或英文 Excel 测算表**（图表、台账、现金流完全同源不打架），又能**接上 AI 助手自动整理原始表格、跑多方案对比并直出可研/汇报文稿** |

---

## 📊 实景效果演示：一个 10 年期园区项目全流程实算

以下界面全部截取自 **pIES v1.10.0** 真实运行的 **「低碳示范园区光储热综合能源规划」** 算例（10 年运营期 / 87,648 小时逐时连续步长，完成了 **① 现状纯市电+燃气锅炉基准模拟** 与 **② 光储热联合容量优化 + 差额财务评价** 两次完整计算）：

> [!TIP]
> **本次实算结果一览**：推荐最优装机 **屋顶光伏 1,200 kWp + 电化学储能 1,000 kWh + 空气源热泵 269.9 kW**；建设总投资 **530.5 万元**，相对现状基准的 **税后净现值 NPV = +949.7 万元**，**内部收益率 IRR = 30.9%**，**动态回收期 3.94 年**（已证明全局最优，Gap = 0.0%）。

<table>
  <tr>
    <td width="50%" align="center">
      <img src="frontend/src/assets/brand/showcase-canvas.png" alt="系统建模多能网络画布：电网、光伏、储能、热泵、燃气锅炉、气源与电热负荷" width="100%" /><br />
      <sub><strong>1. 拖拽搭多能系统图</strong> — 常用设备即拖即用，电（蓝）/ 热（橙）/ 气（金）流向直观清晰，设备造价与电价直接内聚填写</sub>
    </td>
    <td width="50%" align="center">
      <img src="frontend/src/assets/brand/showcase-data-preview.png" alt="逐时电负荷数据质量概览与原步曲线预览" width="100%" /><br />
      <sub><strong>2. 逐时负荷与电价一键体检</strong> — 支持导入真实监测 CSV 或内置生成器合成负荷/分时电价，自动输出逐时曲线与峰谷均值统计</sub>
    </td>
  </tr>
  <tr>
    <td width="50%" align="center">
      <img src="frontend/src/assets/brand/showcase-results-light.png" alt="结果分析总览：NPV +949.7 万、IRR 30.9%、回收期 3.94 年与 11 年现金流趋势图" width="100%" /><br />
      <sub><strong>3. 核心财务指标与 11 年现金流</strong> — 自动算出 NPV、IRR、静态/动态回收期与逐年净现金流趋势，支持一键选择导出中文或英文 Excel 报告</sub>
    </td>
    <td width="50%" align="center">
      <img src="frontend/src/assets/brand/showcase-results-planning-sol.png" alt="全局最优解证明（Gap 0.0%）与最优装机容量推荐表" width="100%" /><br />
      <sub><strong>4. 自动给出最优装机配置</strong> — 告别人工反复试凑容量，直接给出光伏 / 储能 / 热泵最优装机与全局最优性证明（Gap 0.0%）</sub>
    </td>
  </tr>
  <tr>
    <td width="50%" align="center">
      <img src="frontend/src/assets/brand/showcase-results-dark.png" alt="深色模式 6 天原步长多能功率调度曲线" width="100%" /><br />
      <sub><strong>5. 小时级运行调度曲线（支持深色模式）</strong> — 直观检验白天光伏出力、储能低谷充电高峰放电、热泵供热与锅炉调峰的真实波形</sub>
    </td>
    <td width="50%" align="center">
      <img src="frontend/src/assets/brand/showcase-ai-mcp.png" alt="系统设置中的 MCP 协同凭证与官方 Skill 包下载" width="100%" /><br />
      <sub><strong>6. 一键对接 AI 助手（MCP + Skill）</strong> — 在设置页生成凭证并下载官方 Skill 包，即可让 AI 替你跑方案、读结果、直出报告</sub>
    </td>
  </tr>
</table>

<details>
<summary><strong>🧩 附：开箱预装的模块化设备库与插件生态（点此展开查看实景图）</strong></summary>
<br />
<p>pIES 采用模块化设计，出厂即预装 11 种常用能源设备原型（光伏、电池储能、空气源热泵、燃气锅炉、电制冷机、电网连接、管道及各类冷热电负荷）与 8 款数据生成/优化/财务评价插件，在「扩展中心」按需启用，未来需要特殊设备或自定义算法时也能平滑扩展。</p>
<p align="center">
  <img src="frontend/src/assets/brand/showcase-ecosystem.png" alt="扩展中心：内置设备模型与算法插件一览" width="88%" />
</p>
</details>

---

## 🤖 配合 AI 助手：从杂乱表格到方案报告一步到位

很多工程师最怕的不是算，而是**整理甲方给的非标 Excel、做七八组敏感性对比、最后通宵改汇报材料**。pIES 内置标准 **Streamable HTTP MCP 接口（`/api/mcp`）** 与 **官方工作流 Skill 包**，只要你的 AI 客户端支持配置 Streamable HTTP 地址与 `Authorization: Bearer` 请求头（如 Claude Desktop、Cursor、Antigravity 等），就能把繁琐操作交给 AI：

1. **原始表格自动清洗**：把现场电费单、零散的逐时负荷 Excel 直接丢给 AI，AI 会按规范整理成标准 CSV 并上传校验，不用再手工对齐时间戳和单位；
2. **自然语言驱动真实计算**：在 pIES「系统设置」生成一枚受控 MCP 凭证并填入 AI 客户端（如需让 AI 提交计算或选定方案，签发时勾选 **「允许提交计算任务与选定结果方案」**，默认凭证仅开放读写与草稿编辑），直接提需求（例如：*“帮我对比光伏装机 600 / 900 / 1200 kWp 和电价下浮 10% 时的 IRR 与回收期”*），AI 自动调用 pIES 求解器完成精确测算；
3. **同源数据直出方案报告**：所有计算指标、现金流与最优装机结果均来自 pIES 封存求解结果，AI 直接读取这些封存事实为你起草可研说明、方案比选表和汇报摘要（交付前建议由工程人员复核确认文字内容），再附上 pIES 导出的中文或英文 Excel 明细表，即可高效交稿！

---

## ⚡ 一条命令安装（Windows / Linux）

**唯一前提**：电脑已安装并启动 **Docker 与 Docker Compose v2**（Windows 用户安装 [Docker Desktop](https://www.docker.com/products/docker-desktop/) 并打开运行即可；Linux 用户安装 Docker Engine 与 Compose 插件即可），且**首次安装需联网**拉取基础镜像与依赖。  
**无需**在电脑上安装 Python、Node 或任何数学求解器，全部在容器内隔离运行，不污染系统环境。

### Windows 一键安装

- **方式 A（推荐，免装 Git）**：按 `Win + X` 打开 **终端 / PowerShell**，复制下面一行命令粘贴并回车：
  ```powershell
  (irm https://raw.githubusercontent.com/ThermalEng/pIES/master/scripts/install.ps1).TrimStart([char]0xFEFF) | iex
  ```
- **方式 B（双击运行）**：下载本仓库 ZIP 并解压后，直接双击 `scripts\install.bat` 即可自动完成配置与启动。

### Linux / macOS 一键安装

打开终端，复制下面一行命令粘贴并回车（无 `git` 时也会自动下载安装包）：

```bash
curl -fsSL https://raw.githubusercontent.com/ThermalEng/pIES/master/scripts/install.sh | bash
```

> [!NOTE]
> - 首次安装会自动联网构建基础运行环境与内置官方求解插件，通常需要 **2~5 分钟**，脚本会自动等待全部服务就绪；以后再次启动仅需几秒。
> - 如果本机 `8080` 端口已被占用，可在安装时指定其他端口：Linux 运行 `curl -fsSL https://raw.githubusercontent.com/ThermalEng/pIES/master/scripts/install.sh | PIES_PORT=8081 bash`，Windows 运行 `$env:PIES_PORT="8081"; (irm https://raw.githubusercontent.com/ThermalEng/pIES/master/scripts/install.ps1).TrimStart([char]0xFEFF) | iex`。

### 安装完成后立刻上手

- **浏览器访问工作台**：`http://localhost:8080`（Windows 一键脚本就绪后会自动帮你打开浏览器）
- **内置离线帮助中心**：`http://localhost:8080/help/`（断网也能随时查阅完整图文手册）
- **初始管理员登录**：用户名 `admin`，初始密码 `pies-admin-initial`（首次登录系统会引导设置你的新密码）
- **1 分钟跑通示例项目**：可直接下载内置离线示范包，在项目列表点击 **「导入项目包」** 即可立即体验计算：
  - [园区光伏与燃气供热（`campus-pv-gas.zip`）](frontend/public/examples/campus-pv-gas.zip)
  - [园区热泵供热（`campus-heat-pump.zip`）](frontend/public/examples/campus-heat-pump.zip)
- **日常启停（在安装目录 `pIES` 下执行）**：停止服务 `docker compose down`（项目数据安全保存在 `data/` 目录不会丢失）；再次启动 `docker compose up -d`。

> [!CAUTION]
> **团队部署安全提示**：若部署到局域网或服务器供多人使用，上线前请务必修改默认管理员密码，妥善保管安装脚本自动生成的 `.env` 密钥，并在反向代理层开启 HTTPS。详见[部署与运行指南](manual/developer-guide/zh-CN/deployment.md)。

---

## 📚 使用手册与文档

本仓库以 [`manual/`](manual/README.md) 作为唯一长期正式文档来源（与软件内置的离线「帮助中心」完全同步）：

| 文档入口 | 适合谁看 / 包含内容 |
| :--- | :--- |
| 📖 **[使用者指南](manual/user-guide/README.md)**（[中文](manual/user-guide/zh-CN/README.md) \| [English](manual/user-guide/en-US/README.md)） | **所有工程技术人员必看**：从登录建项目、画布拖放、CSV 数据准备、财务与规划配置、结果解读、Excel 导出到 AI/MCP 接入的完整步骤 |
| ⏱️ **[更新日志与路线图](manual/changelog/README.md)**（[中文 Roadmap](manual/changelog/roadmap.md) \| [EN Changelog](manual/changelog/en-US/README.md)） | 查看各版本新增功能与后续演进计划（当前仓库版本 **`1.11.0`**，最新正式发布版本 **`1.3.0`**，见[版本元数据](backend/pyproject.toml)） |
| 🛠️ **[开发者指南与项目规范](manual/developer-guide/README.md)**（[中文](manual/developer-guide/zh-CN/README.md) \| [EN](manual/developer-guide/en-US/README.md)） | 面向二次开发与插件作者：[架构宪法](manual/developer-guide/zh-CN/ARCHITECTURE_CONSTITUTION.md)、[系统架构](manual/developer-guide/zh-CN/architecture.md)、[部署运维](manual/developer-guide/zh-CN/deployment.md)与[评审/归档索引](docs/README.md) |

- **开源许可**：本项目基于 **[Mozilla Public License 2.0 (MPL-2.0)](LICENSE)** 开源发布，可免费用于工程方案测算、科研教学与企业内部部署。

<p align="center">
  <sub>Copyright © 2026 pIES Contributors · 让综合能源系统规划与经济测算透明、易用、可复现。</sub>
</p>
