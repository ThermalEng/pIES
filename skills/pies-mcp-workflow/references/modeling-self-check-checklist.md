# Pre-Submission & Post-Solve Modeling Self-Check Checklist

Use this methodology before `submit_task` (paired with `review_before_submission`) and immediately after reading sealed results via `get_task_result` / `get_task_result_series` (paired with `analyze_task_results`). Always confirm live device equations and platform rules via `get_platform_semantics`, `list_enabled_devices`, and `get_local_artifact`.

## 1. Pre-Submission Modeling Self-Check

### 1.1 Platform Physics & Market Boundary Guard
Verify before building the model that the engineering question matches pIES's mathematical kernel:
- **Network balance**: pIES aggregates connected ports by carrier into nodal KCL conservation buses (`electricity`, `heat`, `cooling`, `gas`, `hydrogen`), i.e., net-transfer-capacity (NTC) transport balance. Do **not** represent a pIES run as meshed AC/DC-OPF with Kirchhoff's Voltage Law (KVL), line reactance, voltage phase angles, or PTDF loop flows.
- **Price-taker market scope**: pIES solves primal planning/dispatch against exogenous tariffs and exports primal series and financial/evaluation reports—not endogenous nodal energy-balance duals (shadow prices / LMP) or congestion-driven negative nodal prices. Exogenous negative spot prices are valid inputs for price-taker arbitrage (e.g., standalone storage), not endogenously cleared nodal prices.

### 1.2 Lossy Bidirectional Devices & Corridors Must Declare Mutual Exclusivity
- Any custom lossy bidirectional component—such as an inter-regional electric corridor, bidirectional converter, or custom storage device—modeled with two non-negative directional variables (`flow_ab[t] >= 0`, `flow_ba[t] >= 0`) **must** declare a bilinear exclusivity relation (`flow_ab[t] * flow_ba[t] = 0`). The generator encodes exact complementarity into the standard MILP, which any compatible MILP solver (or `ies.solver.highs` with `options.solver.strategy = "off"`) can solve directly; enabling `options.solver.strategy = "auto"` on official `ies.solver.highs` is an optional dynamic performance optimization (inspect live `math_model` and solver options via `list_available_plugins`).
- **Why**: Without mutual exclusivity (and with zero variable wheeling cost), LP degeneracy during zero-marginal-cost renewable surplus or negative-price hours can burn excess free energy through simultaneous bidirectional loop losses (`flow_ab[t] > 0` and `flow_ba[t] > 0` at the same step). This silently hides real curtailment and fabricates false congestion hours.

### 1.3 Renewable Curtailment Slack Verification
- Check the live equations of renewable prototypes (`list_enabled_devices` → `get_local_artifact(..., detail="full")`): official `ies.device.pv` (`r4`) and `ies.device.wind_turbine` (`r4`) already include an explicit non-negative curtailment slack variable (`curtailment[t] >= 0`, `electric_out[t] + curtailment[t] = available[t]`), while older revisions or custom prototypes may enforce a hard equality (`electric_out[t] = available[t]`).
- For islanded systems, zero-export / export-capped sites, or corridor-constrained multi-region models, verify that every renewable prototype in the model provides curtailment slack (or author one with `curtailment[t] >= 0`) rather than forcing infeasibility or unintended dump flows, and inspect `curtailment` series post-solve.

### 1.4 Full-Horizon Operating Span & Hard Mass Constraints
- **Post-solve evaluators vs. hard optimization constraints**: Evaluators (such as carbon and reliability plugins) run **after** optimization and never constrain the solver. To enforce a hard annual or horizon emission cap (e.g., `tCO2/a`) or transmission volume cap (`CAP_trans`), declare it explicitly in `assembly.set_system_equations` or `planning.constraints`.
- **Full Gregorian operating horizon (no manual re-weighting)**: pIES solves over the full Gregorian calendar operating horizon defined by `baseline_start_year` and `baseline_operation_years`, and all bound time-series (`data_full`) already span every step of that horizon before solving. Do **not** manually compress periods and re-weight variable operating costs or mass caps inside the platform model (doing so double-counts costs and emissions). When evaluating a shorter custom-span study (e.g., 1 month or 1 week), compare against the matching actual span totals rather than rescaling expanded inputs.
- **Currency unit boundary**: Project `FinanceOverrides.amounts` accept currency-denominated items only; physical mass quantities (`tCO2`, `kg`) belong in `system_equations` or carbon evaluator bindings.

### 1.5 Calendar Span, Leap Years & Financial / Cost-Boundary Consistency
- Verify exact step counts across `baseline_start_year` and `baseline_operation_years`: multi-year horizons include leap years (`8,784 h` vs. `8,760 h`), which slightly shift cumulative multi-year generation, NPV, IRR, and payback compared with constant-year textbook approximations.
- Keep `new` devices' fixed and variable O&M inside device `economics.maintenance[]` (never in retired `evaluation.maintenance_expenses`, and never double-count the same cost in both construction and maintenance).
- Confirm the project's single settlement currency (`CNY`, `USD`, `EUR`, `JPY`, or `GBP`) and regional finance template (`list_finance_templates`); if modeling a currency outside those five via a 1:1 numerical proxy, document the proxy explicitly in project notes and reports.
- Verify tariff arbitrage sanity: unless wholesale spot arbitrage is intended, check whether retail valley import tariffs sit below export feed-in tariffs, which can create artificial grid-to-grid arbitrage loops.

## 2. Post-Solve Conservation & Sanity Self-Check

Always inspect `get_task_result` and targeted series via `get_task_result_series` before presenting numbers or adopting a solution:

### 2.1 Zero Simultaneous Bidirectional Flow Audit
- For every lossy bidirectional storage unit, converter, or corridor, verify across the solved horizon that simultaneous opposite-direction flow count is zero (`flow_ab[t] > ε && flow_ba[t] > ε` or `charge[t] > ε && discharge[t] > ε`).
- Verify that every reported "congested hour" (`flow[t] >= capacity - ε`) occurs without simultaneous opposite flow.

### 2.2 Full Nodal & Multi-Carrier Energy Closure
- For every bus and energy carrier (`electricity`, `heat`, `cooling`, `gas`, `hydrogen`), verify that the annual/horizon balance closes to numerical tolerance:
  $$\sum \text{Supply} + \sum \text{Inflow (after losses)} - \sum \text{Demand} - \sum \text{Outflow (before losses)} \approx 0$$
- Explicitly account for **every** non-zero term before reporting tables:
  - **Economic reverse flows**: A bidirectional corridor may legitimately reverse-feed during low-renewable hours whenever downstream marginal cost after line losses is below upstream local generation cost (e.g., $c_{\text{down}} / (1 - \text{loss}) < c_{\text{up}}$). Always report forward flow, reverse flow, line losses, and both one-way and bidirectional utilization formulas.
  - **Sector-coupling cross-links**: Include grid exports, heat-pump / electrolyzer electricity inputs, and thermal/electric storage charge, discharge, conversion loss, standby loss, and $\Delta E_{\text{SOC}}$ so readers can verify every carrier balance directly from the summary table.

### 2.3 Storage SOC Boundary & Efficiency Accounting
- Inspect `stored_energy` at `t = 0` and `t = T - 1` (and at each year boundary). Remember that the configured initial state `E_init = initial_soc * capacity` corresponds to the **pre-step-0 predecessor state** (before step `0`); `stored_energy[0]` already includes step `0`'s charge/discharge change (`stored_energy[0] = E_init + (charge[0] * η_c - discharge[0] / η_d) * Δt`, less any standby loss). Do **not** compare `stored_energy[0]` directly to `E_init` as if they should be equal.
- Built-in storage prototypes typically default to `initial_soc = 50%` and `min_soc = 10%` with an **open terminal boundary** (no built-in cyclic `E_end == E_init` constraint). Consequently, Year 1—and especially short horizons—can rationally discharge initial stored energy down to `min_soc`, making empirical `discharge / charge` exceed nominal round-trip efficiency ($\eta_c \cdot \eta_d$).
- Always:
  1. Report model round-trip efficiency ($\eta_c \cdot \eta_d$) separately from empirical period `discharge / charge`;
  2. Report `E_init`, `E_end`, and net boundary release $\Delta E_{\text{SOC}} = E_{\text{end}} - E_{\text{init}}$ (and verify steady-state Year 2+ ratios match $\eta_c \cdot \eta_d$);
  3. Define cycle metrics explicitly (e.g., AC-side discharge divided by nominal energy capacity vs. usable DOD window);
  4. Add an explicit terminal/cyclic SOC relation in `system_equations` whenever a short horizon is materially sensitive to initial stored energy.

### 2.4 Hard Mass Cap & Horizon Closure Check
- When modeling a cumulative mass state in `system_equations`, verify feasibility directly against the actual operating-horizon cap (`cum_co2[T - 1] <= horizon_cap`) and check per-year totals against calendar-year limits (do **not** apply representative-period weights $w_t$ to an already expanded full Gregorian horizon, which double-counts).
- Verify and report how storage SOC carries over across year boundaries (continuous carry-over across the full operating horizon unless an explicit cyclic constraint is added) and quantify any net terminal SOC release relative to total horizon demand.

### 2.5 Cost-Boundary & Provenance Transparency
- Explicitly distinguish **operational / fuel-only savings** (e.g., corridor expansion fuel savings excluding transmission line CAPEX) from **full-cycle CAPEX-inclusive NPV / LCOE / LCOS**.
- For synthetic or calibrated input series (e.g., spot-price curves, weather profiles), document calibration targets, random seed, and exogenous price-taker assumptions (such as perfect foresight and omitted cycling degradation costs) alongside solver status and relative MIP gap.
