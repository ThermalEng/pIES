# pIES Market (`ThermalEng/pIES-Market`)

Standalone static public market for pIES device models (`ies.device-model@1.0.0`) and algorithm plugins (`ies.algorithm-plugin@1.0.0`).

- **Zero backend / database dependency**: uses only `PyYAML` and `jsonschema` against single-source `contracts/schemas/`.
- **Publisher registry (`publishers.yaml`)**: binds community/vendor prefixes to verified public maintainer email addresses; official `ies.*` artifacts live under `artifacts/ies/...` and may optionally register a public `ies` contact entry in `publishers.yaml`.
- **Read-only PR validation (`pies_market.check_pr`)**: validates `publishers.yaml`, artifact ownership, device YAML schemas, plugin packages (`require_market_fields=True`), and optional `--network=none --read-only` Docker container self-tests against `pies-plugin-base:latest`.
- **Deterministic static release (`pies_market.build_index`)**: builds `dist/index.json` (`ies.market-index@1.0.0`), deterministic packages under `dist/artifacts/`, and copies the zero-build static browse/download portal `site/` into `dist/`.

## Contract source and builds

The backend image and local Market tests import [the shared package](../contracts/README.md)
from this checkout. Run `bash .github/ci/test-market.sh` from the pIES root.
The standalone Market selects the same package by commit in `contracts.ref`.
Its [PR and Pages workflows](https://github.com/ThermalEng/pIES-Market/tree/main/.github/workflows)
are maintained in the standalone repository.

## Official Reference Catalog (`artifacts/ies/`)

### Device Models (`ies.device-model@1.0.0`, `r4` / `r5` / `r1`)
- `ies.device.pv` (`r4`): Photovoltaic array (`solar_irradiance`, `ambient_temperature` -> `electric_out`, default capex/O&M).
- `ies.device.wind_turbine` (`r4`): Wind turbine generator (`wind_capacity_factor` -> `electric_out`, default capex/O&M).
- `ies.device.solar_pv_sample` (`r4`): Minimal sample PV component (`solar_irradiance` -> `electric_out`).
- `ies.device.battery` (`r5`, supersedes `r4`): Dual-port battery energy storage (`charge_in` / `discharge_out`, single bidirectional PCS `rated_power_kw` + `charge_power_ratio`, predefined `capacity_retention`, non-negative `interface_flow` cycling wear, and `FinanceOverrides` `device_flow` discharge subsidies).
- `ies.device.thermal_storage` (`r5`, supersedes `r4`): Dual-port thermal energy storage tank (`heat_in` / `heat_out` with decoupled `max_charge_kw` / `max_discharge_kw`, preventing reverse temperature/pressure flow).
- `ies.device.chp` (`r5`, supersedes `r4`): Gas-fired combined heat and power unit (`gas_in` -> `electric_out` + `heat_out` with extraction/backpressure linear feasible polygon, First-Law combined efficiency cap, and hourly electric ramping).
- `ies.device.gas_boiler` (`r4`): Gas-fired boiler (`gas_in` -> `heat_out`).
- `ies.device.heat_pump` (`r4`): Air/ambient-source heat pump (`electricity_in` + predefined `cop` -> `heat_out`; assumes abundant ambient heat source).
- `ies.device.waste_heat_pump` (`r1`): Constrained waste-heat-source heat pump (`electricity_in` + `waste_heat_in` -> `heat_out`, enforcing $Q_{\text{out}} = P_{\text{el}} \cdot \text{COP}$ and $Q_{\text{out}} = P_{\text{el}} + Q_{\text{source}}$).
- `ies.device.electric_chiller` (`r4`): Electric vapor-compression chiller (`electricity_in` -> `cool_out`).
- `ies.device.absorption_chiller` (`r4`): Heat-driven absorption chiller (`heat_in` + `electricity_in` -> `cool_out`).
- `ies.device.ice_storage_chiller` (`r1`): Dual-mode ice-storage chiller (`electricity_in` -> `cool_out`, shared compressor envelope with ice-making derating, separate chiller/ice COPs, and ice charge/melt mutual exclusivity).
- `ies.device.steam_prv` (`r1`): Unidirectional steam pressure-reducing station (`steam_high_in` -> `steam_low_out`, enforcing pressure-grade irreversibility).
- `ies.device.grid_connection` (`r4`): Campus utility grid import/export boundary (`electricity_import` / `electricity_export` with default constant tariff & capacity charge).
- `ies.device.electric_load` / `heat_load` / `cooling_load` (`r4`): Predefined rigid multi-carrier demand sinks (decoupled from CSV seed data).
- `ies.device.ev_charging_load` (`r1`): Smart EV charging load with convex arrival/departure window energy envelope (`electricity_in`, `max_charging_power`, `max_buffer_energy`, `departure_demand`).
- `ies.device.buffered_process_load` (`r1`): Continuous industrial process / thermal-inertia load with buffer deadband, minimum turndown, and standby loss.
- `ies.device.curtailable_critical_load` (`r1`): Tiered curtailable critical load with non-curtailable firm floor (`min_served_ratio`) and explicit `unserved` deficit variable (compatible with `ies.evaluator.reliability@1.0.0`).
- `ies.device.power_curve` (`r4`): Specialized capacity-normalized power-curve electric source.
- `ies.device.transport_pipe` (`r5`, supersedes `r4`): Capacity-bounded pure thermal transport pipeline (`heat_in` -> `heat_out` with `rated_capacity_kw` and `loss_rate`, no electric port).
- `ies.device.pumped_pipe` (`r1`): Capacity-bounded thermal transport pipeline with circulation pump electricity (`heat_in` + `electricity_in` -> `heat_out`).

### Computation Plugins (`ies.algorithm-plugin@1.0.0`)
- `ies.data_generator.sample_load@2.0.0` (`data_generator`): Parametric synthetic load curve generator (`ies.data-generator-input@1.0.0` -> `ies.device-data@1.0.0`).
- `ies.data_generator.tou_tariff@3.0.0` (`data_generator`): Parametric time-of-use tariff series generator (`ies.data-generator-input@1.0.0` -> `ies.device-data@1.0.0`).
- `ies.data_generator.monthly_tou@2.0.0` (`data_generator`): 12-month typical-day time-of-use tariff expander (`ies.data-generator-input@1.0.0` -> `ies.device-data@1.0.0`).
- `ies.data_generator.naive@2.0.0` (`data_generator`): Single-column repeat/carry-forward & growth extrapolator (`ies.data-generator-input@1.0.0` -> `ies.device-data@1.0.0`).
- `ies.data_generator.seasonal_joint@2.0.0` (`data_generator`): Seasonal multi-column joint data generator (`ies.data-generator-input@1.0.0` -> `ies.device-data@1.0.0`).
- `ies.data_generator.resample@2.0.0` (`data_generator`): Cross-resolution time-series resampling generator (`ies.data-generator-input@1.0.0` -> `ies.device-data@1.0.0`).
- `ies.data_generator.formula@1.0.0` (`data_generator`): Element-wise multi-column formula synthesizer for equal-length `data_raw`/`data_full` series (`ies.data-generator-input@1.0.0` -> `ies.device-data@1.0.0`).
- `ies.data_generator.park_coldstart_load@1.0.0` (`data_generator`): Enterprise-roster cold-start multi-carrier hourly load synthesizer with optional 12-month bill deviation checks and `# note.*` metadata (`ies.data-generator-input@1.0.0` -> `ies.device-data@1.0.0`).
- `ies.data_generator.tmy_renewable_pu@1.0.0` (`data_generator`): Offline TMY/EPW PV & wind per-unit output generator with station matching and derating disclosures (`ies.data-generator-input@1.0.0` -> `ies.device-data@1.0.0`).
- `ies.generator.milp@1.0.0` (`generator`): Official solver-agnostic standard MILP solver-bundle generator (`ies.generator-input@1.0.0` -> `ies.solver-bundle.mps@1.0.0`, declaring `problem_type: milp` and conditional `sos1`), supporting device-bound economics, scheduled/MACRS depreciation (`finance.schedule_depreciation`), pool-less sales tax, CN VAT refund surtax base deduction, and US post-2017 NOL (80% cap / indefinite carryforward).
- `ies.solver.highs@1.16.3` (`solver`): Official HiGHS MILP/LP solver (`ies.solver-bundle.mps@1.0.0` -> `ies.primal-solution@1.0.0`, declaring `lp`/`milp` and `sos1` with `options.solver.strategy: "auto" | "off"`).
- `ies.solver.highspy_ref@1.2.0` (`solver`): Reference `highspy==1.16.1` MILP/LP solver (`ies.solver-bundle.mps@1.0.0` -> `ies.primal-solution@1.0.0`, declaring `lp`/`milp` without `sos1`).
- `ies.algorithm.economic_dispatch@1.1.1` (`algorithm`): Iterative Lagrangian dual-bisection dispatch (`ies.stage-input@1.0.0` -> `ies.engineering-solution@1.0.0` + `/work/out/iterations.jsonl`).
- `ies.evaluator.finance@1.4.0` (`evaluator`, supersedes `1.3.2`): Official primary financial evaluator (`ies.engineering-solution@1.0.0` -> `ies.financial-evaluation@1.0.0`), supporting scheduled/MACRS depreciation (`finance.schedule_depreciation`), multi-currency regional tax templates, CN VAT refund surtax base deduction, US post-2017 NOL (80% cap / indefinite carryforward), and `monthly_demand` `peak_step`/`peak_timestamp`/`peak_tie_count`.
- `ies.evaluator.carbon@1.0.0` (`evaluator`): Operational Scope 1+2 carbon emissions & three-way green-power evaluator (`ies.engineering-solution@1.0.0` -> `ies.evaluation-report@1.0.0`, zero-config external purchase collection with year-tagged factor presets).
- `ies.evaluator.reliability@1.0.0` (`evaluator`): Outage resilience & critical-load unserved-energy evaluator (`ies.engineering-solution@1.0.0` -> `ies.evaluation-report@1.0.0`, pre-outage SOC window scan with stepwise `capacity_retention[t]`, cross-midnight event clustering, and optional `emergency_min_soc`).
- `ies.evaluator.financial_sensitivity@1.0.0` (`evaluator`): Re-solve-free fixed-sizing/fixed-dispatch financial sensitivity evaluator (`ies.engineering-solution@1.0.0` -> `ies.evaluation-report@1.0.0`, bidirectional tornado ranking, 3-basis `%`/`pp`-isolated spider charts, breakeven scan with off-grid tangency detection, and 2D after-tax NPV/IRR heatmap).
- `ies.evaluator.multi_tenant_ledger@1.0.0` (`evaluator`): Deterministic multi-tenant billing, Document 688 per-step green-power attribution, shared-storage Pro-rata vs `green_priority` carryover audit, and park-consolidated zero-offset internal settlement evaluator (`ies.engineering-solution@1.0.0` -> `ies.evaluation-report@1.0.0`).
- `ies.evaluator.incremental_finance@1.0.0` (`evaluator`): Dual-task retrofit incremental financial evaluator (`input_tasks: 2..2`, `requires_tier1_contracts: [ies.financial-evaluation@1.0.0]`) computing standalone post-tax cashflow differences with strict original `discount_rate` parity (`ies.engineering-solution@1.0.0` -> `ies.evaluation-report@1.0.0`).
- `ies.evaluator.sample_carbon@1.3.0` (`evaluator`): Sample grid-import CO2 evaluator (`ies.engineering-solution@1.0.0` -> `ies.evaluation-report@1.0.0`).
