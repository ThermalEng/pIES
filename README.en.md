<div align="center">
  <img src="frontend/src/assets/brand/logo-lockup.svg" alt="pIES Logo" width="210" />

  <h1>pIES — Next-Gen General IES Computing Platform</h1>

  <p>
    <strong>Visual Modeling · Lifecycle Optimization · Direct AI-Assisted Reporting</strong><br />
    <em>Free &amp; Open Source · Zero Coding Required · Local Execution · One-Command Startup</em>
  </p>

  <p>
    <a href="LICENSE"><img src="https://img.shields.io/badge/License-MPL--2.0-0e5cad.svg?style=flat-square" alt="License: MPL-2.0" /></a>
    <img src="https://img.shields.io/badge/Install-Windows%20%7C%20Linux%20%7C%20macOS%20One--Click-2496ED?style=flat-square&logo=docker&logoColor=white" alt="Windows, Linux & macOS One-Click Install" />
    <img src="https://img.shields.io/badge/AI%20Assistant-Direct%20Reporting-165dcc?style=flat-square" alt="AI Assistant Direct Reporting" />
    <a href="#-community-ecosystem"><img src="https://img.shields.io/badge/Community-Latest%20Devices%20%26%20Compute%20Models-1b7a34?style=flat-square" alt="Community: Latest Devices & Compute Models" /></a>
    <a href="manual/changelog/en-US/README.md#current-version-status"><img src="https://img.shields.io/badge/Version-v2.0.0-0891b2?style=flat-square" alt="Version v2.0.0" /></a>
  </p>

  <p>
    <a href="README.md">简体中文</a> · <strong>English</strong> &nbsp;|&nbsp;
    <a href="https://pies.maopao.fun/en/">Website &amp; Docs</a> ·
    <a href="https://demo.pies.maopao.fun/">Live Demo</a> ·
    <a href="https://market.pies.maopao.fun/">Market</a> &nbsp;|&nbsp;
    <a href="#-video-walkthrough">Video Demo</a> ·
    <a href="#-live-case-study-10-year-campus-optimization">Live Case</a> ·
    <a href="#-one-command-install-windows--linux--macos">Install</a>
  </p>

  <br />

  <img src="frontend/src/assets/brand/pies-workbench-tour-en.gif" alt="pIES live workflow tour: multi-energy canvas -> 8,760-hour data preview -> 11-year financial KPIs & cashflow -> optimal capacity sizing -> dark-mode dispatch curves -> AI MCP integration" width="94%" />
</div>

---

## 💡 Free, Easy to Use, and Flexible

Built for frontline energy, HVAC, electrical, and consulting engineers, pIES brings multi-energy modeling, long-horizon optimization, and lifecycle financial analysis into one local browser workbench:

- **Free**: Open-source under MPL-2.0 with zero commercial license fees; core models, datasets, and solver runs stay inside local containers, with explicit scoped-token boundaries when connecting external AI assistants.
- **Easy to Use**: Zero-code visual modeling with a built-in industrial solver and full tax-finance engine; connect your AI assistant to clean raw spreadsheets, run multi-scenario studies, and draft reports directly from sealed results.
- **Flexible**: Equipment models, regional tax/finance presets, data generators, and solvers are completely modular—combine or customize any component without black-box lock-in.

<table>
  <thead>
    <tr>
      <th align="center" width="26%">Key Highlights</th>
      <th align="center" width="74%">What pIES Delivers</th>
    </tr>
  </thead>
  <tbody>
    <tr>
      <td align="left"><strong>Visual Modeling &amp; Inline Economics</strong></td>
      <td align="left">Wire PV, battery storage, heat pumps, gas boilers, electric chillers, utility grids, and loads directly on the canvas; configure CAPEX, O&amp;M, and energy tariffs in the side inspector with automatic unit and energy-balance checks.</td>
    </tr>
    <tr>
      <td align="left"><strong>Multi-Year Lifecycle Optimization</strong></td>
      <td align="left">Built-in industrial HiGHS solver co-optimizes continuous hourly or half-hourly dispatch and equipment capacities across 10–25 operation years, with configurable optimality tolerances and auditable Gap certificates.</td>
    </tr>
    <tr>
      <td align="left"><strong>Full Tax &amp; Difference Evaluation</strong></td>
      <td align="left">Computes TOU tariffs, monthly peak demand charges, VAT credit pools, straight-line depreciation, income tax, terminal salvage recovery, and before/after baseline difference evaluation—outputting NPV, IRR, static/dynamic payback, and annual cash flows.</td>
    </tr>
    <tr>
      <td align="left"><strong>Direct AI Connection &amp; One-Click Excel</strong></td>
      <td align="left">Export Chinese or English Excel workbooks directly from sealed results, or connect an AI assistant to clean messy spreadsheets, run multi-scenario comparisons, and draft feasibility reports grounded in real solver outputs.</td>
    </tr>
  </tbody>
</table>

---

## 🎬 Video Walkthrough

<p align="center">
  <a href="https://www.youtube.com/watch?v=lQKBL9EkKzc" title="Watch the full pIES video walkthrough on YouTube">
    <img src="https://img.youtube.com/vi/lQKBL9EkKzc/maxresdefault.jpg" alt="pIES Video Walkthrough (click to watch on YouTube)" width="84%" />
  </a>
  <br />
  <sub>▶ <a href="https://www.youtube.com/watch?v=lQKBL9EkKzc">Click to watch the full video walkthrough on YouTube</a></sub>
</p>

---

## 📊 Live Case Study: 10-Year Campus Optimization

Every screenshot below comes from a live run of our **10-year industrial campus multi-energy study (87,648 continuous hourly steps)**, comparing **① existing grid + gas boiler baseline** against **② jointly optimized PV + battery + air-source heat pump** with difference financial evaluation:

> [!TIP]
> **Verified Results**: Optimal sizing **1,200 kWp PV + 1,000 kWh Battery + 269.9 kW Heat Pump** · Total CAPEX **5.305M CNY** · Incremental After-Tax **NPV = +9.497M CNY** · **IRR = 30.9%** · **Dynamic Payback = 3.94 years** (proven global optimum, `Gap = 0.0%`).

<table>
  <tr>
    <td width="50%" align="center">
      <img src="frontend/src/assets/brand/showcase-canvas-en.png" alt="Multi-energy visual canvas with electricity, heat, and gas equipment" width="100%" /><br />
      <sub><strong>1. Visual Multi-Energy Modeling</strong> — Carrier-coded electricity (blue), heat (orange-red), and gas (gold) wiring with inline device-bound economics</sub>
    </td>
    <td width="50%" align="center">
      <img src="frontend/src/assets/brand/showcase-data-preview-en.png" alt="Hourly load profile preview and quality statistics" width="100%" /><br />
      <sub><strong>2. Hourly Load &amp; Tariff Inspection</strong> — Upload measured CSVs or synthesize profiles with built-in data generators, complete with interactive curves and summary statistics</sub>
    </td>
  </tr>
  <tr>
    <td width="50%" align="center">
      <img src="frontend/src/assets/brand/showcase-results-light-en.png" alt="Financial overview dashboard with NPV +9.497M CNY, IRR 30.9%, payback 3.94 years, and 11-year cashflow chart" width="100%" /><br />
      <sub><strong>3. Financial KPIs &amp; 11-Year Cash Flow</strong> — Instant NPV, IRR, payback periods, and annual cash-flow charts with one-click Chinese or English Excel export</sub>
    </td>
    <td width="50%" align="center">
      <img src="frontend/src/assets/brand/showcase-results-planning-sol-en.png" alt="Proven optimal sizing solution table with Gap 0.0%" width="100%" /><br />
      <sub><strong>4. Optimal Equipment Sizing</strong> — Inspect solver-certified PV, battery, and heat pump capacities with global optimality proof (Gap = 0.0%)</sub>
    </td>
  </tr>
  <tr>
    <td width="50%" align="center">
      <img src="frontend/src/assets/brand/showcase-results-dark-en.png" alt="Dark-mode 6-day hourly multi-energy power dispatch curves" width="100%" /><br />
      <sub><strong>5. Hourly Dispatch Curves (Dark Mode)</strong> — Verify solar generation, valley-charge/peak-discharge battery cycling, heat pump output, and boiler peaking</sub>
    </td>
    <td width="50%" align="center">
      <img src="frontend/src/assets/brand/showcase-ai-mcp-en.png" alt="MCP credentials and official Skill package download in Settings" width="100%" /><br />
      <sub><strong>6. Direct AI Connection (MCP + Skill)</strong> — Issue a scoped MCP credential in Settings to let AI clean data, run scenarios, and draft reports</sub>
    </td>
  </tr>
</table>

---

## 🤖 Direct AI Assistant: From Raw Data to Report

pIES includes a built-in **MCP server (`/api/mcp`)** and a downloadable **official workflow Skill package** ([`pies-mcp-workflow.zip`](https://github.com/ThermalEng/pIES/releases/latest/download/pies-mcp-workflow.zip)), exposing 59 engineering tools, 8 guided prompts, and 5 navigation resources. Connect any MCP-compatible AI client (Claude Desktop, Cursor, Antigravity, etc.) to handle raw data cleaning, sensitivity studies, and report drafting grounded directly in sealed solver outputs.

### How to Connect Your AI Assistant

1. **Generate an MCP Credential**: Open **Settings → MCP Credentials** in pIES, enter a credential name, and pick an expiration period. Check **"Allow compute task submission & scheme selection"** if you want AI to submit calculations (default tokens are read/draft-only, and project deletion, `/admin`, password changes, and credential management are permanently blocked in MCP). Copy the one-time `pies_mcp_...` token.
2. **Connect Your AI Client**:
   - **Local Deployment (Fastest)**: Simply share the token and local endpoint `http://localhost:8080/api/mcp` with your AI assistant (for example: *"Connect to my local pIES MCP server at `http://localhost:8080/api/mcp` using Bearer token `pies_mcp_...`"*), and let the assistant configure the connection automatically. Optionally load the official [Skill package](https://github.com/ThermalEng/pIES/releases/latest/download/pies-mcp-workflow.zip).
   - **Public or Remote Server Deployment**: To protect your credentials, avoid pasting live production tokens into cloud chat prompts—configure the Streamable HTTP endpoint and Bearer header **manually** in your AI client's MCP settings:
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
3. **Run Workflows in Plain Language**: Hand raw utility bills or load spreadsheets to your AI to clean and upload, then ask for scenario sweeps (e.g., *"Compare 600 / 900 / 1,200 kWp PV and a 10% lower tariff on IRR and payback, then draft an executive summary"*). All KPIs and cash flows are read directly from pIES's immutable sealed evidence, ready to deliver alongside the exported Excel workbook (engineers should review AI-drafted prose before final handoff).

---

## 🌐 Community Ecosystem

pIES is built on a clean, open extension architecture that is **ready out of the box and customizable at every layer**:

- **Preinstalled Official Suite**: Ships locally with **11 generic device prototypes** (PV, Capacity-normalized Electric Output, Battery Storage, Heat Pump, Gas Boiler, Electric Chiller, Grid Connection, Transport Pipeline, and Electric / Heat / Cooling Loads) plus **8 core plugins** (5 data generators, MILP bundle generator, HiGHS solver, and financial evaluator). Another 9 official reference artifacts—including Gas CHP, Absorption Chiller, Wind Turbine, Thermal Storage, and Carbon/Reliability Evaluators—are available in [pIES-Market](https://market.pies.maopao.fun/) (28 official artifacts total).
- **Community Market & Shared Presets**: Through the open [pIES-Market](https://github.com/ThermalEng/pIES-Market) ecosystem, **Extensions** is designed to let engineers **download regional financial/tax presets, provincial TOU tariffs, and common industry energy equipment models in one click**, eliminating repetitive baseline setup.
- **Customize Every Component**: Without modifying core source code or depending on any private SDK, users can build and share extensions against open file contracts:
  - **Custom Device Models** (`.device.yaml` / `.device.zip`): Define parameters, ports, physical equations, and default CAPEX/O&M;
  - **Custom Regional Finance & Tax Rules** (`FinanceProfile` / `FinanceOverrides`): Adapt VAT, surtaxes, depreciation, and local subsidies for any province or country;
  - **Custom Data Generators, Evaluators & Solvers** (`.algorithm.zip`): Plug in custom load/weather forecasters, carbon/reliability evaluators, or your preferred optimization solver. In **Calc Config**, engineers can preview declared evaluator indicators before running, apply Copy-on-Pick parameter/factor presets, bind canvas devices/ports and constant or time-series factor columns, and review bilingual evaluation reports in both the UI and Excel exports.

<p align="center">
  <img src="frontend/src/assets/brand/showcase-ecosystem-en.png" alt="Extensions page showing built-in device models and algorithm plugins" width="88%" />
</p>

---

## ⚡ One-Command Install (Windows / Linux / macOS)

**Only prerequisite**: **Docker and Docker Compose v2** installed and running locally, with internet access on first install to build base images and plugins. No Python, Node.js, or external solver setup is required on your host machine.

> **Need to install Docker first?** Follow the official installation guide for your OS, start Docker, then run the command below:
> - **Windows**: [Install Docker Desktop on Windows](https://docs.docker.com/desktop/setup/install/windows-install/)
> - **macOS**: [Install Docker Desktop on macOS](https://docs.docker.com/desktop/setup/install/mac-install/)
> - **Linux**: [Install Docker Engine on Linux](https://docs.docker.com/engine/install/)
> - **All Platforms Overview**: [Get Docker (Official Guide)](https://docs.docker.com/get-started/get-docker/)

### Windows One-Click Install

- **Option A (Recommended, no Git needed)**: Open **PowerShell**, paste and run for your region:

  **International (GitHub + official upstream registries)**:
  ```powershell
  (irm https://pies.maopao.fun/scripts/install.ps1).TrimStart([char]0xFEFF) | iex
  ```

  **China Mainland (Gitee + China Docker/PyPI/npm/Debian mirrors)**:
  ```powershell
  $env:PIES_MIRROR="cn"; (irm https://pies.maopao.fun/scripts/install.ps1).TrimStart([char]0xFEFF) | iex
  ```
- **Option B (Double-click)**: Download and unzip this repository, then double-click `scripts\install.bat` (or run `powershell -ExecutionPolicy Bypass -File .\scripts\install.ps1 -Mirror cn` for China mirrors).

### Linux / macOS One-Click Install

Open a terminal and run (automatically downloads an archive even if `git` is not installed):

**International (GitHub + official upstream registries)**:

```bash
curl -fsSL https://pies.maopao.fun/scripts/install.sh | bash
```

**China Mainland (Gitee + China mirrors)**:

```bash
curl -fsSL https://pies.maopao.fun/scripts/install.sh | PIES_MIRROR=cn bash
```

> [!NOTE]
> - **Version Selection**: On a fresh download, the installer prompts you to choose **[1] Stable (latest official Release, recommended)** or **[2] Latest (`master` branch source)** (running inside an already extracted/cloned repository folder—such as double-clicking `install.bat`—reuses the local directory directly); you can also preselect via `PIES_CHANNEL=stable|latest` or `--channel` / `--tag` / `--branch` (Windows: `-Channel` / `-Tag` / `-Branch`), and non-interactive runs default to Stable.
> - First launch downloads and builds the container environment and official calculation plugins (typically **2–5 minutes**); subsequent restarts take only a few seconds.
> - To use another port instead of `8080`, pass `PIES_PORT=8081` (Linux / macOS: `curl -fsSL https://pies.maopao.fun/scripts/install.sh | PIES_PORT=8081 bash`; Windows: `$env:PIES_PORT="8081"; (irm https://pies.maopao.fun/scripts/install.ps1).TrimStart([char]0xFEFF) | iex`).
> - Both installation profiles connect to the same unified public market (`https://market.pies.maopao.fun/`) and submission gateway (`https://api.pies.maopao.fun`).

### Start Calculating Immediately

- **Web Workbench**: `http://localhost:8080` (automatically opened by the Windows installer)
- **Offline Built-In Help Center**: `http://localhost:8080/help/`
- **Initial Admin Sign-In**: username `admin`, initial password `pies-admin-initial` (you will be prompted to set a new password on first login)
- **Try Ready-Made Offline Examples**: Download and click **Import project package** in **Project Workspace**:
  - [Campus PV and Gas Heating (`campus-pv-gas.zip`)](frontend/public/examples/campus-pv-gas.zip)
  - [Campus Heat Pump (`campus-heat-pump.zip`)](frontend/public/examples/campus-heat-pump.zip)
- **Daily Stop / Start & Backup** (inside the `pIES` folder): `docker compose down` (your projects stay safely in `data/`), `docker compose up -d` to resume; for consistent backup, verification, and restore commands, see `bash scripts/pies-ops.sh --help` (Windows: `powershell -ExecutionPolicy Bypass -File .\scripts\pies-ops.ps1 help`).

### Version Upgrade & Rollback (Inside the `pIES` Folder)

- **Upgrade to a release tag or the latest `master` branch** (pauses writes & backs up automatically + tags rollback images + rebuilds & verifies `/api/readyz`):
  - **Linux / macOS**:
    ```bash
    bash scripts/pies-ops.sh upgrade --tag <new-version-tag> --auto-rollback
    # Or upgrade to the latest master branch:
    bash scripts/pies-ops.sh upgrade --branch master --auto-rollback
    ```
  - **Windows (PowerShell)**:
    ```powershell
    powershell -ExecutionPolicy Bypass -File .\scripts\pies-ops.ps1 upgrade -Tag <new-version-tag> -AutoRollback
    # Or upgrade to the latest master branch:
    powershell -ExecutionPolicy Bypass -File .\scripts\pies-ops.ps1 upgrade -Branch master -AutoRollback
    ```
- **Manual rollback to the pre-upgrade version**:
  - **Linux / macOS**: `bash scripts/pies-ops.sh rollback` (add `--yes` to skip confirmation)
  - **Windows (PowerShell)**: `powershell -ExecutionPolicy Bypass -File .\scripts\pies-ops.ps1 rollback` (add `-Yes` to skip confirmation)

> [!NOTE]
> **Archive-Installed Instance Notice**: `pies-ops upgrade` requires a Git repository. If `git` was not installed on your machine during initial setup and the installer extracted a source archive instead, back up your data first (via `bash scripts/pies-ops.sh backup` / `.\scripts\pies-ops.ps1 backup`, or by preserving `data/` and `.env`), then re-clone the repository or replace the code directory and run `docker compose up -d --build`.

> [!CAUTION]
> **Team / Server Security Notice**: Before exposing pIES on a shared network, change the default admin password, keep the generated `.env` secrets private, and enable HTTPS behind a reverse proxy. See the [Deployment &amp; Operations Guide](manual/developer-guide/en-US/deployment.md).

---

## 📚 User Guide &amp; Documentation

<table>
  <thead>
    <tr>
      <th align="center" width="38%">Documentation</th>
      <th align="center" width="62%">What You'll Find</th>
    </tr>
  </thead>
  <tbody>
    <tr>
      <td align="left">📖 <strong><a href="manual/user-guide/README.md">User Guide</a></strong> (<a href="manual/user-guide/en-US/README.md">English</a> | <a href="manual/user-guide/zh-CN/README.md">中文</a>)</td>
      <td align="left"><strong>Essential for all engineers</strong>: step-by-step guides for visual modeling, CSV &amp; Data Generators, tariffs &amp; finance, optimization results, Excel export, and AI/MCP setup.</td>
    </tr>
    <tr>
      <td align="left">⏱️ <strong><a href="manual/changelog/README.md">Changelog &amp; Roadmap</a></strong> (<a href="manual/changelog/en-US/README.md">EN Changelog</a> | <a href="manual/changelog/en-US/roadmap.md">EN Roadmap</a> | <a href="manual/changelog/README.md">中文更新日志</a> | <a href="manual/changelog/roadmap.md">中文路线图</a>)</td>
      <td align="left">Release history, current version status, and upcoming roadmap (see <a href="backend/pyproject.toml">version metadata</a>).</td>
    </tr>
    <tr>
      <td align="left">🛠️ <strong><a href="manual/developer-guide/README.md">Developer &amp; Extension Guide</a></strong> (<a href="manual/developer-guide/en-US/README.md">English</a> | <a href="manual/developer-guide/zh-CN/README.md">中文</a>)</td>
      <td align="left">For integrators, device modelers, and plugin authors: <a href="manual/developer-guide/en-US/compatibility-and-migration.md">Compatibility &amp; Migration Policy</a>, <a href="manual/developer-guide/en-US/architecture.md">System Architecture</a>, and <a href="manual/developer-guide/en-US/deployment.md">Deployment</a>.</td>
    </tr>
  </tbody>
</table>

- **Contributing &amp; Feedback**: Report bugs, request features, or ask modeling questions via **[GitHub Issues](https://github.com/ThermalEng/pIES/issues/new/choose)**, and read **[CONTRIBUTING.md](CONTRIBUTING.md)** for code and `pIES-Market` contribution guidelines.
- **Citation &amp; Third-Party Licenses**: Cite pIES in papers or engineering studies using **[CITATION.cff](CITATION.cff)**, and review direct dependencies, build tooling, and container service licenses in **[THIRD_PARTY_LICENSES.md](THIRD_PARTY_LICENSES.md)**.
- **License &amp; Trademarks**: Released under the **[Mozilla Public License 2.0 (MPL-2.0)](LICENSE)**—free for engineering design, academic research, commercial integration, and lawful redistribution. See **[NOTICE](NOTICE)** for copyright and origin attribution, and **[TRADEMARKS.md](TRADEMARKS.md)** for brand and logo guidelines (open-source licensing does not automatically grant trademark rights).
- **Contact**: `pies@team.maopao.fun` (inquiries, security reports, trademark permission, or collaboration).

<p align="center">
  <sub>Copyright © 2026 pIES Contributors · Transparent, accessible, and reproducible Integrated Energy System planning.</sub>
</p>
