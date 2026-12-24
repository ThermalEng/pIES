<div align="center">
  <img src="frontend/src/assets/brand/logo-lockup.svg" alt="pIES Logo" width="210" />

  <h1>pIES — 新一代通用综合能源计算平台</h1>

  <p>
    <strong>可视化建模 · 全周期寻优 · AI 助理报告直出</strong><br />
    <em>免费开源 · 免写代码 · 本地运行 · 一条命令启动</em>
  </p>

  <p>
    <a href="LICENSE"><img src="https://img.shields.io/badge/License-MPL--2.0-0e5cad.svg?style=flat-square" alt="License: MPL-2.0" /></a>
    <img src="https://img.shields.io/badge/Install-Windows%20%7C%20Linux%20%7C%20macOS%20一键安装-2496ED?style=flat-square&logo=docker&logoColor=white" alt="Windows, Linux & macOS One-Click Install" />
    <img src="https://img.shields.io/badge/AI%20助理-报告直出-165dcc?style=flat-square" alt="AI Assistant Direct Reporting" />
    <a href="#-社区生态"><img src="https://img.shields.io/badge/社区-最新的设备和计算模型-1b7a34?style=flat-square" alt="社区：最新的设备和计算模型" /></a>
    <a href="manual/changelog/README.md#当前版本状态"><img src="https://img.shields.io/badge/Version-v2.0.0-0891b2?style=flat-square" alt="Version v2.0.0" /></a>
  </p>

  <p>
    <strong>简体中文</strong> · <a href="README.en.md">English</a> &nbsp;|&nbsp;
    <a href="https://pies.maopao.fun/zh/">官网与文档</a> ·
    <a href="https://demo.pies.maopao.fun/">在线演示</a> ·
    <a href="https://market.pies.maopao.fun/">社区市场</a> &nbsp;|&nbsp;
    <a href="#-视频演示">视频演示</a> ·
    <a href="#-实景演示10-年期园区项目全流程实算">效果实拍</a> ·
    <a href="#-一键安装windows--linux--macos">一键安装</a>
  </p>

  <br />

  <img src="frontend/src/assets/brand/pies-workbench-tour.gif" alt="pIES 实景工作流演示：多能拓扑画布 → 8,760 小时数据体检 → 11 年现金流与财务指标 → 全局最优装机方案 → 深色工程调度曲线 → AI 协同接入" width="94%" />
</div>

---

## 💡 免费、易用、灵活

pIES 面向一线能源、暖通、电气与咨询规划工程师，将多能建模、长周期优化与项目财务测算整合在同一个本地浏览器工作台中：

- **免费**：基于 MPL-2.0 协议开源免费，无商业授权费用；核心模型、数据与求解留在本地容器，接入外部 AI 助理时通过受控权限令牌明确数据边界。
- **易用**：零代码可视化建模，内置工业级优化求解器与完整财税引擎；直连 AI 助理自动清洗原始数据、跑多方案比选，基于封存结果直出可研与汇报报告。
- **灵活**：设备模型、财税参数、数据生成器与求解算法全部模块化，按需组合、自由自定义，告别黑盒限制。

<table>
  <thead>
    <tr>
      <th align="center" width="24%">核心亮点</th>
      <th align="center" width="76%">能力说明</th>
    </tr>
  </thead>
  <tbody>
    <tr>
      <td align="left"><strong>可视化建模与内聚经济</strong></td>
      <td align="left">在画布中直接选用光伏、储能、热泵、燃气锅炉、电制冷机、电网及各类负荷连线组网；设备造价、运维费与能源价格就在节点侧栏同步填写，单位换算与能量平衡自动校验。</td>
    </tr>
    <tr>
      <td align="left"><strong>多年连续时序全周期寻优</strong></td>
      <td align="left">内置工业级 HiGHS 求解器，按小时或半小时连续步长联合优化 10–25 年运行调度与设备容量，支持自定义求解容差并输出可追溯的最优性 Gap 证明。</td>
    </tr>
    <tr>
      <td align="left"><strong>完整财税与差额评价</strong></td>
      <td align="left">一体化联算分时电价、自然月最大需量电费、增值税进项留抵、直线折旧、企业所得税、期末残值回收及改造前后差额对比，直接输出 NPV、IRR、静态/动态回收期与逐年现金流。</td>
    </tr>
    <tr>
      <td align="left"><strong>AI 直连与一键出表</strong></td>
      <td align="left">一键导出中/英文同源 Excel 测算表；直连 AI 助手自动清洗原始表格、批量跑多方案比选，并基于封存计算结果直接起草可研与汇报报告。</td>
    </tr>
  </tbody>
</table>

---

## 🎬 视频演示

<p align="center">
  <a href="https://www.youtube.com/watch?v=lQKBL9EkKzc" title="点击在 YouTube 观看 pIES 完整视频演示">
    <img src="https://img.youtube.com/vi/lQKBL9EkKzc/maxresdefault.jpg" alt="pIES 视频演示（点击观看 YouTube 视频）" width="84%" />
  </a>
  <br />
  <sub>▶ <a href="https://www.youtube.com/watch?v=lQKBL9EkKzc">点击封面在 YouTube 观看完整视频演示</a></sub>
</p>

---

## 📊 实景演示：10 年期园区项目全流程实算

以下界面截取自真实运行的 **「低碳示范园区光储热综合能源规划」** 算例（10 年运营期 / 87,648 小时逐时连续步长，包含 **① 现状纯市电 + 燃气锅炉基准模拟** 与 **② 光储热联合容量优化 + 差额财务评价**）：

> [!TIP]
> **实算结果摘要**：最优装机 **屋顶光伏 1,200 kWp + 电化学储能 1,000 kWh + 空气源热泵 269.9 kW**；建设总投资 **530.5 万元**，相对现状基准的 **税后净现值 NPV = +949.7 万元**，**内部收益率 IRR = 30.9%**，**动态回收期 3.94 年**（已证明全局最优，`Gap = 0.0%`）。

<table>
  <tr>
    <td width="50%" align="center">
      <img src="frontend/src/assets/brand/showcase-canvas.png" alt="系统建模多能网络画布：电网、光伏、储能、热泵、燃气锅炉、气源与电热负荷" width="100%" /><br />
      <sub><strong>1. 可视化多能系统建模</strong> — 常用设备即选即连，电（蓝）/ 热（橙）/ 气（金）流向清晰，设备造价与电价在侧栏内聚填写</sub>
    </td>
    <td width="50%" align="center">
      <img src="frontend/src/assets/brand/showcase-data-preview.png" alt="逐时电负荷数据质量概览与原步曲线预览" width="100%" /><br />
      <sub><strong>2. 逐时负荷与电价检查</strong> — 支持导入实测 CSV 或内置数据生成器合成负荷/分时电价，自动输出逐时曲线与峰谷统计</sub>
    </td>
  </tr>
  <tr>
    <td width="50%" align="center">
      <img src="frontend/src/assets/brand/showcase-results-light.png" alt="结果分析总览：NPV +949.7 万元、IRR 30.9%、回收期 3.94 年与 11 年现金流趋势图" width="100%" /><br />
      <sub><strong>3. 核心财务指标与 11 年现金流</strong> — 自动输出 NPV、IRR、回收期与逐年净现金流趋势，支持一键导出中文或英文 Excel 报告</sub>
    </td>
    <td width="50%" align="center">
      <img src="frontend/src/assets/brand/showcase-results-planning-sol.png" alt="全局最优解证明（Gap 0.0%）与最优装机容量推荐表" width="100%" /><br />
      <sub><strong>4. 最优装机配置推荐</strong> — 直接输出光伏、储能与热泵最优装机容量与全局最优性证明（Gap = 0.0%）</sub>
    </td>
  </tr>
  <tr>
    <td width="50%" align="center">
      <img src="frontend/src/assets/brand/showcase-results-dark.png" alt="深色模式 6 天原步长多能功率调度曲线" width="100%" /><br />
      <sub><strong>5. 小时级运行调度曲线（支持深色模式）</strong> — 直观检验光伏出力、储能峰谷充放、热泵供热与锅炉调峰的逐时波形</sub>
    </td>
    <td width="50%" align="center">
      <img src="frontend/src/assets/brand/showcase-ai-mcp.png" alt="系统设置中的 MCP 协同凭证与官方 Skill 包下载" width="100%" /><br />
      <sub><strong>6. AI 助手直连（MCP + Skill）</strong> — 在「系统设置」生成凭证即可连接 AI 助手，自动清洗数据、跑方案并生成报告</sub>
    </td>
  </tr>
</table>

---

## 🤖 AI 助理直连：从原始数据到报告直出

pIES 内置标准 **MCP 接口（`/api/mcp`）** 与 **官方工作流 Skill 包**（[`pies-mcp-workflow.zip`](https://github.com/ThermalEng/pIES/releases/latest/download/pies-mcp-workflow.zip)），开放 59 个工程工具、8 个内置引导流程与 5 份导览资源。连接支持 MCP 的 AI 客户端（如 Claude Desktop、Cursor、Antigravity 等），即可把清洗原始表格、多方案试算与起草报告交给 AI，基于只读封存证据直出完整方案报告。

### 如何连接 AI 助手

1. **生成 MCP 凭证**：登录 pIES，进入顶部 **「系统设置」→「MCP 协同凭证」**，填写凭证名称并选择有效期；如需让 AI 直接提交计算与选定方案，勾选 **「允许提交计算任务与选定结果方案」**，点击生成并复制以 `pies_mcp_` 开头的一次性凭证号（默认仅开放读写与建模，项目删除、`/admin` 治理与改密在 MCP 层永久屏蔽）。
2. **接入 AI 客户端**：
   - **本机使用（最省心）**：直接把凭证号与本地地址 `http://localhost:8080/api/mcp` 告诉你的 AI 助手（例如：*“帮我连接本地 pIES 的 MCP 服务，地址是 `http://localhost:8080/api/mcp`，Bearer 凭证是 `pies_mcp_...`”*），让 AI 助手自行完成连接配置；按需将官方 [Skill 包](https://github.com/ThermalEng/pIES/releases/latest/download/pies-mcp-workflow.zip) 一并导入客户端即可。
   - **公网或远程服务器部署**：为保护凭证安全，请勿直接把公网凭证明文发进云端对话，建议在 AI 客户端的 MCP 配置文件中**手动连接**：
     ```json
     {
       "mcpServers": {
         "pies": {
           "url": "https://<your-pies-domain>/api/mcp",
           "headers": {
             "Authorization": "Bearer pies_mcp_<your_token_here>"
           }
         }
       }
     }
     ```
3. **直接提工程需求**：把甲方原始电费单或负荷 Excel 交给 AI 自动整理上传，用自然语言下达多方案比选需求（如 *“对比光伏 600 / 900 / 1,200 kWp 和电价下浮 10% 时的 IRR 与回收期，并整理成汇报摘要”*）。所有关键指标与现金流均直接取自 pIES 只读封存结果，配合导出的 Excel 测算表即可高效交付（交付前请由工程人员复核文字结论）。

---

## 🌐 社区生态

pIES 采用彻底模块化的开放扩展架构，**既开箱即用，又支持全链路自由扩展与社区共享**：

- **开箱预装基础套件**：本地出厂即预装 **11 款通用设备模型**（光伏、单位装机出力、电池储能、热泵、燃气锅炉、电制冷机、电网连接、传输管道及电/热/冷负荷）与 **8 款官方核心插件**（5 款数据生成器、MILP 构模器、HiGHS 求解器与财务评价器）；[pIES-Market 社区市场](https://market.pies.maopao.fun/)另提供 9 款官方扩展制品（含热电联产 CHP、吸收式制冷机、风电、蓄热罐、碳排可靠性评价器等，共计 28 款官方制品）。
- **社区共享市场（持续共建）**：依托独立开源的 [pIES-Market](https://github.com/ThermalEng/pIES-Market) 生态，未来在「扩展中心」即可**一键下载全国各省分时电价与地方财会/税制预设，以及各行业常见综合能源设备模型**，减少重复查政策与建基础模型的工作量。
- **全环节自由自定义**：无需改动主程序源码，也不依赖任何私有 SDK，使用者可以按公开契约自由扩展并分享：
  - **自定义设备模型**（`.device.yaml` / `.device.zip`）：声明物理参数、端口、数学方程与默认造价运维；
  - **自定义地区财会与税制数据**（`FinanceProfile` / `FinanceOverrides`）：适配不同省市、园区或海外地区的税率、折旧与补贴规则；
  - **自定义数据序列生成器、评价器与求解器**（`.algorithm.zip`）：接入自有负荷/气象预测模型、碳排/可靠性评价器，乃至替换为商业或自研优化求解器。在「计算配置」支持选中前预览评价器声明输出指标、一键应用 Copy-on-Pick 参数与参考因子预设、下拉绑定画布设备/端口及常数或动态分时数据集列，并在结果页自动渲染中英文双语评价报告与同源 Excel 工作表。

<p align="center">
  <img src="frontend/src/assets/brand/showcase-ecosystem.png" alt="扩展中心：内置设备模型与算法插件一览" width="88%" />
</p>

---

## ⚡ 一键安装（Windows / Linux / macOS）

**唯一前提**：本机已安装并启动 **Docker 与 Docker Compose v2**。默认通过**预构建多架构镜像**（`linux/amd64` / `linux/arm64`）秒级拉取启动，无需安装 Git、Python、Node.js 或任何数学求解器，也无需在本地编译镜像。

> **还没安装 Docker？** 请按你的操作系统参考安装教程（安装完成并启动 Docker 后再执行下方命令）：
> - **Windows**：[Docker Desktop 官方安装教程](https://docs.docker.com/desktop/setup/install/windows-install/)
> - **macOS**：[Docker Desktop 官方安装教程](https://docs.docker.com/desktop/setup/install/mac-install/)
> - **Linux**：[Docker Engine 官方安装教程](https://docs.docker.com/engine/install/)
> - **中文图文指南**：[《Docker — 从入门到实践》全平台安装教程](https://yeasy.gitbook.io/docker_practice/install)

### Windows 一键安装

- **方式 A（推荐，预构建镜像，免装 Git / 免编译）**：按 `Win + X` 打开 **终端 / PowerShell**，按所在网络环境复制运行：

  **中国大陆（推荐，腾讯云 TCR 主镜像源 + 阿里云 ACR 自动回退）**：
  ```powershell
  $env:PIES_MIRROR="cn"; (irm https://pies.maopao.fun/scripts/install.ps1).TrimStart([char]0xFEFF) | iex
  ```

  **国际 / GitHub GHCR 官方镜像源（Docker Hub 自动回退）**：
  ```powershell
  (irm https://pies.maopao.fun/scripts/install.ps1).TrimStart([char]0xFEFF) | iex
  ```
- **方式 B（本地源码开发构建）**：克隆或下载解压本仓库后，双击 `scripts\install.bat`，或运行 `powershell -ExecutionPolicy Bypass -File .\scripts\install.ps1 -Source -Mirror cn`。

### Linux / macOS 一键安装

打开终端，按所在网络环境复制运行（默认拉取预构建镜像，无需安装 `git`）：

**中国大陆（推荐，腾讯云 TCR 主镜像源 + 阿里云 ACR 自动回退）**：

```bash
curl -fsSL https://pies.maopao.fun/scripts/install.sh | PIES_MIRROR=cn bash
```

**国际 / GitHub GHCR 官方镜像源（Docker Hub 自动回退）**：

```bash
curl -fsSL https://pies.maopao.fun/scripts/install.sh | bash
```

> [!NOTE]
> - **预构建镜像与版本锁定**：默认拉取 `latest` 预构建镜像后，安装脚本会自动读取镜像内嵌的正式发布标签并锁定到 `.env` 中的 `PIES_VERSION`（例如 `v2.0.0`），通常仅需 **30–60 秒** 即可启动就绪。
> - **源码构建模式**：如需从源码本地编译开发版本，可附加 `--source`（或 `--branch master`），Windows 对应 `-Source`（或 `-Branch master`）；在已克隆的源码仓库内直接运行脚本也会自动启用源码模式。**源码构建安装无法通过程序内一键升级，后续升级需重新拉取代码并重新构建**（如 `bash scripts/pies-ops.sh upgrade` 或 `git pull && docker compose up -d --build`；重启时会自动执行数据库迁移）。
> - 如本机 `8080` 端口已被占用，可指定其他端口：Linux / macOS 运行 `curl -fsSL https://pies.maopao.fun/scripts/install.sh | PIES_MIRROR=cn PIES_PORT=8081 bash`；Windows 运行 `$env:PIES_MIRROR="cn"; $env:PIES_PORT="8081"; (irm https://pies.maopao.fun/scripts/install.ps1).TrimStart([char]0xFEFF) | iex`。
> - 无论选择中国大陆源还是国际源，安装完成后访问的官方社区市场（`https://market.pies.maopao.fun/`）与投稿接口（`https://api.pies.maopao.fun`）完全一致。

### 安装完成后立刻上手

- **工作台地址**：`http://localhost:8080`（Windows 一键脚本就绪后自动打开浏览器）
- **内置离线帮助中心**：`http://localhost:8080/help/`
- **初始管理员账号**：用户名 `admin`，初始密码 `pies-admin-initial`（首次登录会引导修改密码）
- **1 分钟体验示例项目**：下载离线示范包，在「项目工作台」点击 **「导入项目包」** 即可运行：
  - [园区光伏与燃气供热（`campus-pv-gas.zip`）](frontend/public/examples/campus-pv-gas.zip)
  - [园区热泵供热（`campus-heat-pump.zip`）](frontend/public/examples/campus-heat-pump.zip)
- **日常启停与备份（在 `pIES` 目录执行）**：停止 `docker compose down`（项目数据保存在 `data/` 目录不丢失），启动 `docker compose up -d`；更多备份、校验与恢复命令请查看 `bash scripts/pies-ops.sh --help`（Windows：`powershell -ExecutionPolicy Bypass -File .\scripts\pies-ops.ps1 help`）。

### 版本升级与回滚（在 `pIES` 目录执行）

- **升级到指定发布版本**（镜像模式免 Git：先在线预拉取并校验最低前置版本契约，再停写备份、保留旧镜像标签、更新 `PIES_VERSION` 并验证 `/api/readyz`）：
  - **Linux / macOS**：
    ```bash
    bash scripts/pies-ops.sh upgrade --tag <新版本标签> --auto-rollback
    # 仅源码部署模式支持升级到 master 分支：
    bash scripts/pies-ops.sh upgrade --branch master --auto-rollback
    ```
  - **Windows（PowerShell）**：
    ```powershell
    powershell -ExecutionPolicy Bypass -File .\scripts\pies-ops.ps1 upgrade -Tag <新版本标签> -AutoRollback
    # 仅源码部署模式支持升级到 master 分支：
    powershell -ExecutionPolicy Bypass -File .\scripts\pies-ops.ps1 upgrade -Branch master -AutoRollback
    ```
- **手动回滚到升级前版本**（自动恢复 `PIES_VERSION`、本地 `pies-rollback-*` 镜像标签与升级前数据快照）：
  - **Linux / macOS**：`bash scripts/pies-ops.sh rollback`（跳过确认可加 `--yes`）
  - **Windows（PowerShell）**：`powershell -ExecutionPolicy Bypass -File .\scripts\pies-ops.ps1 rollback`（跳过确认可加 `-Yes`）

> [!CAUTION]
> **团队部署安全提示**：若部署到局域网或服务器供多人使用，上线前请务必修改默认管理员密码，妥善保管 `.env` 密钥，并在反向代理层开启 HTTPS。详见[部署与运行指南](manual/developer-guide/zh-CN/deployment.md)。

---

## 📚 使用手册与文档

<table>
  <thead>
    <tr>
      <th align="center" width="34%">文档入口</th>
      <th align="center" width="66%">包含内容</th>
    </tr>
  </thead>
  <tbody>
    <tr>
      <td align="left">📖 <strong><a href="manual/user-guide/README.md">使用者指南</a></strong>（<a href="manual/user-guide/zh-CN/README.md">中文</a> | <a href="manual/user-guide/en-US/README.md">English</a>）</td>
      <td align="left"><strong>工程技术人员必看</strong>：覆盖建项、可视化建模、CSV 与数据生成器、财税与规划配置、结果解读、Excel 导出与 AI/MCP 接入的完整操作步骤。</td>
    </tr>
    <tr>
      <td align="left">⏱️ <strong><a href="manual/changelog/README.md">更新日志与路线图</a></strong>（<a href="manual/changelog/README.md">中文更新日志</a> | <a href="manual/changelog/roadmap.md">中文路线图</a> | <a href="manual/changelog/en-US/README.md">EN Changelog</a> | <a href="manual/changelog/en-US/roadmap.md">EN Roadmap</a>）</td>
      <td align="left">查看版本变更记录、当前版本状态与后续演进规划（见<a href="backend/pyproject.toml">版本元数据</a>）。</td>
    </tr>
    <tr>
      <td align="left">🛠️ <strong><a href="manual/developer-guide/README.md">开发者指南与扩展规范</a></strong>（<a href="manual/developer-guide/zh-CN/README.md">中文</a> | <a href="manual/developer-guide/en-US/README.md">English</a>）</td>
      <td align="left">面向二次开发、设备模型与算法插件作者：<a href="manual/developer-guide/zh-CN/compatibility-and-migration.md">公开契约兼容与迁移政策</a>、<a href="manual/developer-guide/zh-CN/architecture.md">系统架构</a>与<a href="manual/developer-guide/zh-CN/deployment.md">部署运维</a>。</td>
    </tr>
  </tbody>
</table>

- **参与贡献与问题反馈**：欢迎通过 **[GitHub Issues](https://github.com/ThermalEng/pIES/issues/new/choose)** 提交缺陷报告、功能建议或建模咨询，代码与市场制品贡献流程见 **[CONTRIBUTING.md](CONTRIBUTING.md)**。
- **学术引用与第三方许可**：在论文、研究报告或工程项目中引用 pIES 请参见 **[CITATION.cff](CITATION.cff)**；主要直接依赖、构建工具与容器服务的第三方开源许可清单见 **[THIRD_PARTY_LICENSES.md](THIRD_PARTY_LICENSES.md)**。
- **开源许可与品牌声明**：软件基于 **[Mozilla Public License 2.0 (MPL-2.0)](LICENSE)** 开源发布，可免费用于工程方案测算、科研教学、商业集成与合法再分发；版权署名与项目来源见 **[NOTICE](NOTICE)**，名称及 Logo 品牌使用规范见 **[TRADEMARKS.md](TRADEMARKS.md)**（开源授权不等同于商标授权）。
- **联系作者**：`pies@team.maopao.fun`（合作交流、品牌授权、安全反馈或问题联系）。

<p align="center">
  <sub>Copyright © 2026 pIES Contributors · 让综合能源系统规划与经济测算透明、易用、可复现。</sub>
</p>
