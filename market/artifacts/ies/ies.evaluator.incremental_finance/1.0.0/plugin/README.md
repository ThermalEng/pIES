# Retrofit Incremental Financial Evaluator (`ies.evaluator.incremental_finance@1.0.0`)

Dual-task post-solve evaluator comparing a retrofit candidate task (`tasks/0`) against an independent baseline task (`tasks/1`).

## Key Capabilities
- Enforces currency parity, evaluation horizon parity, and strict original `discount_rate` decimal equality.
- Extracts standalone after-tax cashflows for both tasks, bypassing any legacy `difference` wrapper to prevent double-differencing.
- Outputs incremental after-tax NPV, 6-state IRR, static/dynamic payback, incremental CAPEX, and optional net CO2 reduction as bilingual `ies.evaluation-report@1.0.0`.
