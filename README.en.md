<div align="center">
  <img src="frontend/src/assets/brand/logo-lockup.svg" alt="pIES Logo" width="210" />

  <h1>pIES — Ready-to-Use Integrated Energy System Planning &amp; Financial Workbench</h1>

  <p>
    <strong>Drag-and-Drop Multi-Energy Modeling · 8760-Hour Co-Optimization &amp; Lifecycle Finance · AI-Assisted Report Generation</strong><br />
    <em>Free &amp; Open Source · Zero Coding Required · Local Private Data · One-Command Docker Install</em>
  </p>

  <p>
    <a href="LICENSE"><img src="https://img.shields.io/badge/License-MPL--2.0-0e5cad.svg?style=flat-square" alt="License: MPL-2.0" /></a>
    <img src="https://img.shields.io/badge/Install-Windows%20%7C%20Linux%20One--Click-2496ED?style=flat-square&logo=docker&logoColor=white" alt="Windows & Linux One-Click Install" />
    <img src="https://img.shields.io/badge/AI%20Ready-MCP%20Report%20Workflow-7c3aed?style=flat-square" alt="AI MCP Ready" />
    <img src="https://img.shields.io/badge/Solver-Built--in%20HiGHS%20MILP-1e7d32?style=flat-square" alt="Built-in HiGHS Solver" />
    <a href="manual/changelog/en-US/README.md#current-version-status"><img src="https://img.shields.io/badge/Version-v1.11.0-0891b2?style=flat-square" alt="Version v1.11.0" /></a>
  </p>

  <p>
    <a href="README.md">简体中文</a> · <strong>English</strong> &nbsp;|&nbsp;
    <a href="#-live-case-study-10-year-campus-pv--storage--heat-pump-optimization">Live Case Study</a> ·
    <a href="#-why-engineers-switch-to-pies">Why pIES</a> ·
    <a href="#-pair-with-ai-assistants-for-ready-to-deliver-reports">AI Reports</a> ·
    <a href="#-one-command-install-windows--linux">One-Click Install</a> ·
    <a href="#-user-guide--documentation">Documentation</a>
  </p>

  <br />

  <img src="frontend/src/assets/brand/pies-workbench-tour.gif" alt="pIES v1.10.0 live workflow tour: multi-energy canvas -> 8760h data preview -> 11-year financial KPIs & cashflow -> optimal capacity sizing -> dark-mode dispatch curves -> AI MCP integration" width="94%" />
</div>

---

## 💡 Why Engineers Switch to pIES

Planning a solar + storage + heat pump + boiler campus energy system usually forces an uncomfortable choice: **expensive commercial black boxes you cannot audit, or fragile spreadsheets that break the moment hourly dispatch meets TOU tariffs, taxes, and depreciation**.

**pIES is a free, local, browser-based engineering workbench built for energy, HVAC, electrical, and consulting engineers**—no software development background required:

| Everyday Pain Point | How pIES Solves It Out of the Box |
| :--- | :--- |
| **Disconnected diagrams & cost sheets** | **Drag and wire equipment visually** (PV, battery storage, heat pump, gas boiler, chiller, grid, and loads). Enter CAPEX, O&M, and energy tariffs right on each device while unit consistency and energy balances are checked automatically |
| **Typical-day guesswork for sizing** | Built-in industrial **HiGHS** optimizer solves full **8760-hour continuous-step** dispatch across 10–25 operation years and automatically finds the most profitable capacity mix |
| **Tax & financial spreadsheets out of sync** | Time-of-use tariffs, monthly demand charges, VAT credit pools, depreciation, income tax, salvage recovery, and **before/after baseline difference evaluation** are computed in one pass—giving you **NPV, IRR, payback periods, and annual cash flows** |
| **Days spent cleaning data & writing reports** | Export **Excel workbooks in Chinese or English** directly from sealed results, or **connect your AI assistant via MCP** to clean raw spreadsheets, run multi-scenario comparisons, and draft engineering reports backed by real solver outputs |

---

## 📊 Live Case Study: 10-Year Campus PV + Storage + Heat Pump Optimization

Every screenshot below comes directly from a live **pIES v1.10.0** run of a **10-year industrial campus multi-energy study (87,648 continuous hourly steps)** comparing **① existing utility grid + gas boiler baseline** against **② jointly optimized PV + battery + air-source heat pump** with difference financial evaluation:

> [!TIP]
> **Verified Solve Highlights**: Optimal sizing **1,200 kWp PV + 1,000 kWh Battery + 269.9 kW Heat Pump** · Total CAPEX **5.31M CNY** · Incremental After-Tax **NPV = +9.50M CNY** · **FIRR = 30.9%** · **Dynamic Payback = 3.94 years** (proven global optimum, Gap = 0.0%).

<table>
  <tr>
    <td width="50%" align="center">
      <img src="frontend/src/assets/brand/showcase-canvas.png" alt="Multi-energy drag-and-drop canvas with electricity, heat, and gas equipment" width="100%" /><br />
      <sub><strong>1. Drag-and-Drop Multi-Energy Canvas</strong> — Carrier-coded electricity (blue), heat (vermilion), and gas (gold) connections with inline device economics</sub>
    </td>
    <td width="50%" align="center">
      <img src="frontend/src/assets/brand/showcase-data-preview.png" alt="Hourly load profile preview and quality statistics" width="100%" /><br />
      <sub><strong>2. Hourly Load &amp; Tariff Inspection</strong> — Upload measured CSVs or synthesize profiles with built-in generators, complete with interactive curves and summary statistics</sub>
    </td>
  </tr>
  <tr>
    <td width="50%" align="center">
      <img src="frontend/src/assets/brand/showcase-results-light.png" alt="Financial overview dashboard with NPV, IRR, payback, and 11-year cashflow chart" width="100%" /><br />
      <sub><strong>3. Financial KPIs &amp; 11-Year Cash Flow</strong> — Instant NPV, IRR, static/dynamic payback, and sealed cash-flow charts with one-click Chinese or English Excel export</sub>
    </td>
    <td width="50%" align="center">
      <img src="frontend/src/assets/brand/showcase-results-planning-sol.png" alt="Proven optimal sizing solution table with Gap 0.0%" width="100%" /><br />
      <sub><strong>4. Optimal Equipment Sizing</strong> — No manual trial-and-error: inspect proven optimal PV, storage, and heat pump capacities with Gap 0.0% certification</sub>
    </td>
  </tr>
  <tr>
    <td width="50%" align="center">
      <img src="frontend/src/assets/brand/showcase-results-dark.png" alt="Dark-mode 6-day hourly multi-energy power dispatch curves" width="100%" /><br />
      <sub><strong>5. Hourly Dispatch Curves (Dark Mode)</strong> — Verify real hourly PV generation, valley-charge/peak-discharge battery cycling, heat pump operation, and boiler peaking</sub>
    </td>
    <td width="50%" align="center">
      <img src="frontend/src/assets/brand/showcase-ai-mcp.png" alt="MCP credentials and official Skill package download in Settings" width="100%" /><br />
      <sub><strong>6. AI Assistant Integration (MCP + Skill)</strong> — Issue a scoped MCP credential and download the official Skill pack to let AI automate scenarios and draft reports</sub>
    </td>
  </tr>
</table>

<details>
<summary><strong>🧩 Bonus: Modular Built-in Equipment Catalog &amp; Plugin Ecosystem (click to expand)</strong></summary>
<br />
<p>pIES ships with 11 ready-to-use equipment prototypes (PV, battery storage, heat pump, gas boiler, electric chiller, utility grid, pipe, and multi-carrier loads) plus 8 data-generator, solver, and financial evaluator plugins—manageable visually in the Extension Center and cleanly extensible whenever specialized equipment or custom algorithms are needed.</p>
<p align="center">
  <img src="frontend/src/assets/brand/showcase-ecosystem.png" alt="Extension Center showing built-in device models and algorithm plugins" width="88%" />
</p>
</details>

---

## 🤖 Pair with AI Assistants for Ready-to-Deliver Reports

Skip the tedious data wrangling and late-night report formatting. pIES includes a built-in **Streamable HTTP MCP server (`/api/mcp`)** and a downloadable **official workflow Skill package** for MCP clients that support Streamable HTTP endpoints and `Authorization: Bearer` headers (such as Claude Desktop, Cursor, or Antigravity):

1. **Clean messy raw spreadsheets automatically**: Hand client utility bills or multi-sheet load Excel files to your AI assistant—guided by the official pIES Skill, it normalizes units and uploads clean hourly data straight into your project.
2. **Run sensitivity studies in plain language**: Generate a scoped MCP token in pIES **Settings** (check **"Allow task submission and result selection"** if you want AI to submit calculations; default credentials are read/draft-only) and ask your AI assistant (e.g., *"Compare 600 / 900 / 1,200 kWp PV and a 10% lower tariff on IRR and payback"*).
3. **Generate polished feasibility & proposal reports**: All numerical KPIs, cash flows, and sizing outputs come directly from pIES's sealed solver results; your AI reads those sealed outputs to draft executive summaries and comparison tables (engineers should still review the AI-drafted text before delivery), paired with pIES's Chinese or English Excel workbook for immediate handoff.

---

## ⚡ One-Command Install (Windows / Linux)

**Only prerequisite**: **Docker and Docker Compose v2** are installed and running ([Docker Desktop](https://www.docker.com/products/docker-desktop/) on Windows, or Docker Engine + Compose plugin on Linux), with **internet access on first install** to build base images and plugins. No Python, Node.js, or solver installation is needed on your host machine.

### Windows One-Click Install

- **Option A (Recommended, no Git needed)**: Open **PowerShell**, paste and press Enter:
  ```powershell
  (irm https://raw.githubusercontent.com/ThermalEng/pIES/master/scripts/install.ps1).TrimStart([char]0xFEFF) | iex
  ```
- **Option B (Double-click)**: Download & unzip this repository, then double-click `scripts\install.bat`.

### Linux / macOS One-Click Install

Open a terminal, paste and press Enter (automatically downloads the package even if `git` is not installed):

```bash
curl -fsSL https://raw.githubusercontent.com/ThermalEng/pIES/master/scripts/install.sh | bash
```

> [!NOTE]
> - First launch downloads and builds the local container environment and official calculation plugins (typically **2–5 minutes**); subsequent restarts take only a few seconds.
> - To use another port instead of `8080`, pass `PIES_PORT=8081` to the installer (Linux: `curl -fsSL https://raw.githubusercontent.com/ThermalEng/pIES/master/scripts/install.sh | PIES_PORT=8081 bash`; Windows: `$env:PIES_PORT="8081"; (irm https://raw.githubusercontent.com/ThermalEng/pIES/master/scripts/install.ps1).TrimStart([char]0xFEFF) | iex`).

### Start Calculating Immediately

- **Web Workbench**: `http://localhost:8080` (automatically opened by the Windows installer)
- **Offline Built-in Help Center**: `http://localhost:8080/help/`
- **Initial Admin Sign-In**: username `admin`, initial password `pies-admin-initial` (you will be prompted to set a new password on first login)
- **Try Ready-Made Offline Examples**: Download and click **Import Project Package** on the project list page:
  - [Campus PV and Gas Heating (`campus-pv-gas.zip`)](frontend/public/examples/campus-pv-gas.zip)
  - [Campus Heat Pump (`campus-heat-pump.zip`)](frontend/public/examples/campus-heat-pump.zip)
- **Daily Stop / Start** (inside the `pIES` folder): `docker compose down` (your projects stay safely in `data/`), `docker compose up -d` to resume.

> [!CAUTION]
> **Team / Server Security Notice**: Before exposing pIES on a shared network, change the default admin password, keep the generated `.env` secrets private, and enable HTTPS behind a reverse proxy. See the [Deployment & Operations Guide](manual/developer-guide/en-US/deployment.md).

---

## 📚 User Guide & Documentation

[`manual/`](manual/README.md) is the single authoritative documentation source (also bundled inside the in-app Help Center):

| Documentation | What You'll Find |
| :--- | :--- |
| 📖 **[User Guide](manual/user-guide/README.md)** ([EN](manual/user-guide/en-US/README.md) \| [中文](manual/user-guide/zh-CN/README.md)) | **Essential for all engineers**: step-by-step guides for modeling, CSV preparation, tariffs & finance, optimization results, Excel export, and AI/MCP setup |
| ⏱️ **[Changelog & Roadmap](manual/changelog/README.md)** ([EN Changelog](manual/changelog/en-US/README.md) \| [EN Roadmap](manual/changelog/en-US/roadmap.md)) | Verified release history and upcoming milestones (repo version **`1.11.0`**, latest published release **`1.3.0`**; see [version metadata](backend/pyproject.toml)) |
| 🛠️ **[Developer Guide & Specs](manual/developer-guide/README.md)** ([EN](manual/developer-guide/en-US/README.md) \| [中文](manual/developer-guide/zh-CN/README.md)) | For integrators & plugin authors: [Architecture Constitution](manual/developer-guide/en-US/ARCHITECTURE_CONSTITUTION.md), [System Architecture](manual/developer-guide/en-US/architecture.md), [Deployment](manual/developer-guide/en-US/deployment.md), and [Reviews / Archive](docs/README.md) |

- **License**: Released under the **[Mozilla Public License 2.0 (MPL-2.0)](LICENSE)**—free for engineering design, academic research, and internal enterprise deployment.

<p align="center">
  <sub>Copyright © 2026 pIES Contributors · Transparent, accessible, and reproducible Integrated Energy System planning.</sub>
</p>
