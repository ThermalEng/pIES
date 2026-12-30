# Standard Modeling Recipes (Zero-Code)

This chapter documents 6 **zero-code standard modeling recipes** (Recipes 0, 1, 3, 4, 5, and 6) that can be built directly in the current GUI and YAML editors without modifying platform source code. Each recipe respects the strict `existing` / `new` device economics split, frozen finance contracts (`ies.finance-overrides@1.0.0`), and public planning constraint schemas.

> **Note on Recipe 2 (Commercial Two-Part Demand Grace Band & Document 1192 Capacity Conversion)**: Recipe 2 (modeling Document 1583's 105% contract demand grace band with a fixed monthly base fee plus parallel double-penalty grid channels, alongside Document 1192 capacity-conversion comparisons) ships directly inside **Demo Package 1** (`park-demand-15min-tariff.zip`). Demo Package 1 includes switchable project versions for the tariff modes (105% grace band, zero-grace contract demand, actual max demand, and transformer/Document 1192 capacity conversion). Because time resolution is immutable per project, compare `15min` vs `1h` demand-charge distortion by creating a separate `1h` project.

---

## Recipe Quick-Reference

| Recipe | Typical Engineering Scenario | Core Mechanism & Entry Point | Key Guardrail |
|---|---|---|---|
| **Recipe 0** | Existing equipment retained for operation with variable O&M | `FinanceOverrides` (`axis: tax_month` `amounts` + `om_service` `cash_movements`) | Keep `existing` device `maintenance[]` empty; never break the `existing`/`new` split |
| **Recipe 1** | Locked-capacity stress re-evaluation and capex-preserving N-1 outage check | Apply scheme with **Also lock planning capacities and build states** + outage `available[t] = 0` + tiered curtailable load | Never clear `planning.variables`, delete cost/unit entries, or zero out failed-unit capacity |
| **Recipe 2** | 105% contract demand grace band, transformer capacity fee, and Document 1192 comparison | Shipped with Demo Package 1 (fixed monthly base + parallel zero/double-penalty channels) | Never leave overflow channel `max_import_power_kw` as `null`; avoid charging penalties inside 100%–105% |
| **Recipe 3** | Known phased commissioning year aligned with tax/depreciation timing | `predefined` `available` + `headroom[t]` + `FinanceOverrides` (`assets.available_from`) | Clear node-level `construction[]`; keep `cit_included: false` and `salvage_recovery: true` under `tax_categories` |
| **Recipe 4** | PV annual degradation and DC/AC inverter clipping | `naive@2.0.0` periodic growth or `formula@1.0.0` (mutually exclusive) + node `ac_inverter_kw` cap | Choose strictly one degradation method to avoid double-discounting; clipping goes to `curtailment[t]` |
| **Recipe 5** | Shared roof/land area, fixed-spec discrete units, and full-horizon totals | `scalar_relation` (explicit compound units) + `optional` `construction_units` + `system_equations` | Always attach compound unit literals to `scalar_relation` coefficients to prevent `ASM-PLAN-002` |
| **Recipe 6** | Multi-tenant green power direct connection, shared storage zero-greenwashing, and Document 688 billing | `system_equations` source ledger + `ies.evaluator.multi_tenant_ledger@1.0.0` | Assign initial SOC strictly to non-green grid stock; judge annual compliance by carryover audit |

---

## Recipe 0: Existing Equipment Retained for Operation (Variable O&M)

### Prerequisites
- An `asset_origin: existing` boiler, chiller, or engine is retained for base or backup service and incurs variable consumables/water-treatment O&M proportional to output (e.g., `0.015 CNY/kWh`).
- A regional finance profile (e.g., `cn-general-industrial`) is referenced with an `om_service` operating tax category.

### Steps
1. In **System Modeling**, keep the retained device as `asset_origin: existing` and **keep `maintenance[]` empty** (never declare `construction[]` or `maintenance[]` on an `existing` device).
2. Open **Finance → Project overrides (YAML)** and declare a tax-month named amount (`amounts`) integrating positive output flow, plus an `outflow` cash movement referencing `om_service`:

```yaml
amounts:
  existing_boiler_var_om:
    unit: CNY
    axis: tax_month
    constant: {value: "0", unit: CNY}
    terms:
      heat_flow:
        coefficient: {value: "0.015", unit: CNY/kWh}
        source:
          kind: device_flow
          instance: boiler_existing
          interface: heat_out
          aggregation: integrate_positive
          period: {kind: current}

cash_movements:
  existing_boiler_om_cf:
    amount: {kind: amount, id: existing_boiler_var_om, period: {kind: current}}
    direction: outflow
    tax_category: om_service
    # For N=10 operating years with construction period K=0 (tax months 1..120); if K=1, use 13..132
    recognition: {kind: each, axis: tax_month, first: 1, last: 120}
    payments:
      - {offset: 0, ratio: "1"}
```

3. Save the overrides and inspect the read-only **Effective Finance Config**.
4. In **Planning config**, maximize `system.after_tax_npv` and submit the task.

### Expected Results
- Variable O&M enters the single MILP objective, VAT input credit pool, and CIT deduction chain simultaneously on a monthly basis.
- Under **Results → Process & Tax**, inspect monthly `amounts` and `cash_movements` tables to verify the accrued variable O&M.
- Preserves the strict `existing` / `new` device economics boundary without modifying device models or historical versions.

---

## Recipe 1: Locked-Capacity Stress Re-Evaluation and Capex-Preserving N-1 Check

### Prerequisites
- A completed baseline sizing task with a feasible solution (for example, three `5.0 MW` boilers serving a `12.0 MW` steam load).
- Need to stress-test the same invested assets under **slow ramp-up / low load, extreme weather**, or a **largest-single-unit outage (N-1)**.

### Steps
1. On the baseline task's **Results** page, click **Apply scheme** next to the planning solution preview.
2. In the confirmation dialog, check **Also lock planning capacities and build states** and confirm. The platform derives a new project version from the baseline snapshot while **preserving all devices, `construction[]` / `maintenance[]` entries, and existing `amount_relation` / `amounts` references**:
   - Every `planning.variables.<id>` has both `lower_bound` and `upper_bound` locked to the baseline value (`0` for unbuilt optional candidates).
   - Built `optional` construction units are locked to `mode: mandatory` ($z = 1$), and unbuilt `optional` units are locked to `mode: excluded` ($z = 0$).
3. **Clone the project** (or edit the derived version) to set up the stress scenario:
   - **Slow ramp-up / extreme weather**: Replace only the load or weather dataset with the stress series while leaving locked capacities and build states untouched.
   - **N-1 outage check**: **Keep the failed unit's capacity, capex, and fixed annual O&M intact.** Restrict only its `available[t]` mask (or output port upper bound) to `0` during the outage window (or full horizon). To quantify shortfall power and unserved energy instead of returning `infeasible`, use a tiered curtailable load prototype with `unserved` slack (set the shortfall penalty well above normal supply marginal cost so economic curtailment does not mask physical shortfall).
4. Re-submit the task and compare cash flows and shortfall metrics against the baseline.

### Expected Results & Guardrails
- Standard N-1 example (three `5.0 MW` boilers serving `12.0 MW` load, one boiler out): hard load returns `infeasible`; tiered curtailable load reports an exact **`2.0 MW`** shortfall while total capital investment matches the baseline exactly.
- **Avoid these mistakes**:
  - Do not clear all `planning.variables` (triggers `ASM-SYN-004` / `empty_variables`).
  - Do not lock only `construction_units` activity bounds while leaving variable lower bounds at `0` (under low load, the solver may flip $z = 0$ and undo the build).
  - Do not delete `construction_units` or set failed-unit capacity to `0` (erases investment bills or breaks budget constraint references).

---

## Recipe 3: Known Phased Commissioning Year Aligned with FinanceOverrides

### Prerequisites
- A Phase 2 station or expansion unit is scheduled to commission in a known operating year $m$ (e.g., Year 4, 1-indexed).
- Project operating horizon $N$ and construction period $K$ are fixed (e.g., $N = 10$, $K = 1$).

### Steps
1. On the Phase 2 self-contained device node in **System Modeling**, add an inline `predefined` interface `available` (unit `"1"`, set to `0` for operating years $1 \dots m-1$ and `1` for years $m \dots N$) together with a non-negative headroom equation to prevent pre-commissioning output:

```text
headroom[t] = rated_capacity * available[t] - output[t]
```

2. **Clear the node's inline `economics.construction: []` and pre-commissioning `maintenance[]`** so depreciation and fixed O&M do not start prematurely in Year 1.
3. Open **Finance → Project overrides (YAML)** to align payment timing, depreciation start year (`available_from: m`), and operating-period O&M:
   - **Payment category (`operating`)**: Define a dedicated category under `tax_categories` with `cit_included: false` to prevent double CIT deduction alongside depreciation (**note: `cit_included` lives under `tax_categories.<cat_id>`, never directly on `cash_movements.<id>`**).
   - **Capital depreciation category (`capital`)**: Set straight-line depreciation fields and `salvage_recovery: true` under `tax_categories.<cat_id>.depreciation` (**note: `salvage_recovery` lives under `tax_categories.<cat_id>.depreciation`, never directly on `assets.<asset_id>`**).
   - **Composite asset `assets.<asset_id>`**: Set `available_from: m` pointing to the capital category.

```yaml
tax_categories:
  capex_non_cit:
    kind: operating
    display_name: "Phased capex outflow (capitalized, non-CIT-deductible)"
    vat_rate: {value: "0.13", unit: "1"}
    deductible_ratio: {value: "1", unit: "1"}
    credit_pool: main_pool
    cit_included: false
  equip_capex:
    kind: capital
    display_name: "Equipment 10-year straight-line (salvage recovery)"
    vat_rate: {value: "0.13", unit: "1"}
    deductible_ratio: {value: "1", unit: "1"}
    credit_pool: main_pool
    depreciation:
      method: straight_line
      life_years: 10
      residual_ratio: {value: "0.05", unit: "1"}
      salvage_recovery: true

amounts:
  p2_boiler_capex:
    unit: CNY
    axis: scalar
    constant: {value: "0", unit: CNY}
    terms:
      rated_capex:
        coefficient: {value: "226", unit: CNY/kW}
        source:
          kind: device_property
          instance: boiler_p2
          property: rated_heat_kw
  p2_boiler_fixed_om:
    unit: CNY
    axis: financial_year
    constant: {value: "60000", unit: CNY}
    terms: {}

cash_movements:
  p2_boiler_capex_cf:
    amount: {kind: amount, id: p2_boiler_capex, period: {kind: scalar}}
    direction: outflow
    tax_category: capex_non_cit
    recognition: {kind: at, at: {kind: financial_year, year: 4}}
    payments:
      - {offset: 0, ratio: "1"}
  p2_boiler_fixed_om_cf:
    amount: {kind: amount, id: p2_boiler_fixed_om, period: {kind: current}}
    direction: outflow
    tax_category: om_service
    # With construction period K=1 and N=10 operating years, operating year j maps to financial year K+j (Years 4..10 -> 5..11)
    recognition: {kind: each, axis: financial_year, first: 5, last: 11}
    payments:
      - {offset: 0, ratio: "1"}

assets:
  boiler_p2_asset:
    tax_category: equip_capex
    basis_from:
      kind: movement
      id: p2_boiler_capex_cf
      basis: net_basis
      period: {kind: financial_year, year: 4}
    capitalized_at: {kind: financial_year, year: 4}
    available_from: 4
```

*(This snippet follows the executable `ies.finance-overrides@1.0.0` contract matching Demo Package 2 `park-phased-steam-n1.zip`; see [Named Amounts, Payments, and Assets](../../developer-guide/en-US/formats/finance-relations.md) for full details. Supported `axis` values are `scalar`, `financial_year`, and `tax_month`; `assets` reference a `cash_movements` entry's `net_basis` via `basis_from` with explicit `capitalized_at` and `available_from`.)*

### Expected Results & Hand-Check Reference
For a 10-year operating horizon ($K=1$, where operating year $j$ maps to financial year $K+j$), net capitalized base `1,000,000 CNY`, commissioning in operating Year 4 (`available_from: 4`, capex payment/capitalization at financial year `4`, fixed O&M across financial years `5..11`), and `equip_capex` (10-year straight-line, `5%` residual ratio, `salvage_recovery: true`):
- Years 1–3: Phase 2 output is strictly `0` on every step; fixed O&M and depreciation are `0`.
- Years 4–10 (7 depreciation years): Annual depreciation equals $(1{,}000{,}000 - 50{,}000) / 10 = \mathbf{95{,}000\text{ CNY/a}}$.
- End of Year 10 (`CF[E]`): Automatic terminal salvage recovery equals remaining book value $1{,}000{,}000 - 7 \times 95{,}000 = \mathbf{335{,}000\text{ CNY}}$.

---

## Recipe 4: PV Annual Degradation and DC/AC Inverter Clipping

### Prerequisites
- A raw per-unit PV irradiance/generation profile (either 365-day / 8,760-step `data_raw` or an undegraded full-horizon series).
- Need to capture 20–25 year module degradation and a `1.2–1.4` DC/AC ratio (`installed_capacity_kwp` vs `ac_inverter_kw`).

### Steps
1. **Pick strictly one degradation method (mutually exclusive—never stack both)**:
   - **Option A — 365-day (8,760-step) typical-year `data_raw`**: In **Data Management → Generate data series**, pick `ies.data_generator.naive@2.0.0`, enable `enable_periodic_growth: true`, set `growth_period: "year"`, and set `period_multiplier: 0.996` (0.4%/year degradation) to emit the full-horizon `data_full` series in one step.
   - **Option B — Already full-horizon undegraded series**: Use `ies.data_generator.formula@1.0.0` to multiply by the annual degradation factor formula.
2. **Add the AC inverter cap in System Modeling**:
   - Add a planning property `ac_inverter_kw` (unit `kW`) on the PV device node (with optional inverter cost in `economics.construction[]`).
   - Set `electric_out`'s `valid_range.maximum` to `{property_ref: ac_inverter_kw}`.
3. Register both `installed_capacity_kwp` and `ac_inverter_kw` as optimization variables in **Planning config**.

### Expected Results
- AC output is capped by `ac_inverter_kw`; excess DC generation automatically routes into the PV device's `curtailment[t]` variable.
- Inspect the degraded generation and clipping curve under **Results → Engineering & Curves**.

---

## Recipe 5: Shared Roof/Land Area, Fixed-Spec Unit Selection, and Full-Horizon Totals

### Prerequisites
- Multiple technologies share limited roof or site area, 2–4 discrete standard equipment ratings are compared, or a full-horizon cumulative fuel/subsidy cap applies.

### Steps
1. **Cross-device shared area (`scalar_relation`)**:
   - Add a `type: scalar_relation` constraint in **Planning config**. **Every coefficient must include an explicit compound unit literal** so dimensional validation passes (omitting units causes power and energy to be added directly and triggers `ASM-PLAN-002`):

```yaml
constraints:
  shared_roof_area:
    type: scalar_relation
    enabled: true
    expression: "pv_kwp * 8.5 m²/kW + ess_kwh * 1.2 m²/kWh <= 20000 m²"
```

2. **Discrete selection of 2–4 standard equipment specs**:
   - Duplicate candidate instances, configure them as `mode: optional` in `planning.construction_units`, and lock each candidate's `active_lower_bound == active_upper_bound == rated_capacity`.
3. **Full-horizon cumulative cap**:
   - Use a state variable initialized to `0` in `system_equations` to accumulate the flow or amount across all steps.
   - **Tip**: When limits must reset independently for **each operating year or tax month** (annual CO2 cap, annual green-power ratio, annual take-or-pay gas floor), use `period_relation` instead (see [Calculation Configuration](calculation-configuration.md#2-planning-configuration-and-system-technical-equations)).

### Expected Results
- Shared area, discrete unit selection, and cumulative totals optimize jointly within the single MILP; review each unit's `built` status and binding bounds under **Results → Overview**.

---

## Recipe 6: Multi-Tenant Green Power Direct Connection, Shared Storage, and Document 688 Billing

### Prerequisites
- Two or more campus tenants share local PV, the public grid (plus optional external green power), and a common battery (recommended: dual unidirectional-port `ies.device.battery@r5`).
- Compliance targets follow Document 1192 / Document 688: self-consumption $\ge 60\%$ of total available generation and grid export $\le 20\%$ of total available generation. For **local green power share of total electricity consumption**, distinguish the **30% baseline tier** (Doc 1192 / Doc 688 base threshold) from the **35% pre-2030 enhanced target** (**Demo Package 3** `park-multi-tenant-green.zip` selects `35%` as its modeling target).

### Accounting Rules & Steps
1. **Initial SOC attribution (zero-greenwashing init)**:
   - Attribute all pre-horizon stored energy $E_{\text{init}} = \text{initial\_soc} \cdot E_{\text{nom}}$ strictly to **non-green grid stock** ($E_{\text{grid,init}} = E_{\text{init}}$).
   - Set local PV initial stock to $E_{\text{pv,init}} = 0$ (if external green power is also modeled, track it in a separate account with $E_{\text{ext\_green,init}} = 0$).
2. **Linear source-tracked stock equations (`system_equations`)**:
   - Split charging and discharging power by source ($\sum_s P_{\text{ch},s}[t] = P_{\text{ch}}[t]$, $\sum_s P_{\text{dis},s}[t] = P_{\text{dis}}[t]$) and define non-negative cell-level stock balances:
     $$E_s[t] = E_s[t-1] + \left(\eta_c P_{\text{ch},s}[t] - P_{\text{dis},s}[t] / \eta_d\right)\Delta t \ge 0,\quad \sum_s E_s[t] = E[t]$$
   - Export source stocks and flows via `outputs.system_series`.
   - **Important scope note**: The linear model defines the feasible attribution space (the solver may shift sources across steps), not Pro-rata pooling or greedy green-priority dispatch.
3. **Apply annual Document 688 ratios with `period_relation`**:
   - Add `scope: each_operation_year` `period_relation` constraints in **Planning config** for self-consumption, green demand share, and export cap.
4. **Run deterministic billing and carryover audit via `ies.evaluator.multi_tenant_ledger@1.0.0`**:
   - Add `ies.evaluator.multi_tenant_ledger@1.0.0` to `evaluators[]` in **Calc Config**, binding tenant loads, PV, grid, and shared storage.
   - **Optional `solver_source_split` mapping**: To compare the linear MILP `system_equations` source-split outputs side by side in the annual reconciliation table, specify `solution.system_series` keys (key name or `block.variable`) under `parameters.solver_source_split` (default `{}`, each field defaults to `null`):
     - `direct_green_series`: Direct local green supply series
     - `storage_green_discharge_series`: Shared storage green discharge series
     - `storage_green_charge_series`: Shared storage green charge series
     - `storage_green_soc_series`: Shared storage green SOC / stored-energy series
     - When omitted, solver comparison columns report `null` without affecting deterministic billing or annual compliance audit; explicitly specified missing keys fail fast.
   - **Default discharge rule (`Pro-rata` SOC pooling)**: Draws each source proportionally to its beginning-of-step cell stock share. An optional `green_priority` mode shows the single-step maximum deliverable local green energy given the fixed beginning-of-step stock (not guaranteed to match multi-year LP attributions).
   - **Tenant allocation**: Following Document 688, allocates self-consumed local green power in proportion to each tenant's actual load share $L_u[t] / \sum_v L_v[t]$ on each step.

### Expected Results & Verification Checks
- **Side-by-side reconciliation**: Reports both the **solver linear attribution** and the **continuous carryover audit under the selected discharge rule (default Pro-rata)**, alongside physical self-consumption, delivered tenant green energy, storage round-trip losses, and beginning/ending source stock carryover deltas $\Delta E_{s,y}$ (never double-counting charge + discharge).
- **Benchmark hand-check figures**:
  - Half-full initial SOC (non-green grid stock) charged solely from the grid delivers exactly **`0.0 MWh`** of local PV green power.
  - Pure-PV subcase (`initial_soc = 0`, `min_soc = 0`, drained at end): `10.0 MWh` PV charged at `90%` one-way charge and discharge efficiency delivers exactly **`8.1 MWh`** (`1.9 MWh` loss).
  - Mixed stock before the final discharge step (`1.0 MWh` PV + `1.0 MWh` grid, `min_soc = 0`, $\eta_d = 90\%$), discharging `0.90 MWh` AC to loads `0.60 / 0.30 MWh`: default Pro-rata delivers **`0.45 MWh`** green (`0.30 MWh` / `0.15 MWh`) with **`0.50 MWh`** PV carryover; `green_priority` comparison yields `0.90 MWh` single-step max (`0.00 MWh` carryover).
- **Pass/fail rule**: Annual compliance is judged strictly by the **selected discharge rule's continuous carryover audit**. If a solution fails under that rule, the report explicitly flags the plan as failed (never masking non-compliance with a feasible linear attribution; failure applies to that plan only, not the entire problem).
- Tenant totals sum exactly to campus totals with **`0.00`** net internal settlement residual.

Return to the [User Guide Index](README.md) or continue to [Calculation Configuration](calculation-configuration.md).
