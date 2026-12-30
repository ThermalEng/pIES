# Changelog — Multi-Tenant Billing & Green Attribution Evaluator

## 1.0.0

- Initial official release implementing Recipe 6 and Benchmark A deterministic multi-tenant billing and green-power attribution.
- Enforces zero-greenwashing initialization (all pre-horizon `initial_soc * capacity_kwh` assigned to non-green grid electricity), unbiased `pro_rata` SOC proportional discharge pooling by default with side-by-side `green_priority` single-step max deliverable comparison, and optional solver linear source-split comparison from `system_series`.
- Attributes delivered green electricity to tenants strictly by Document 688 per-step actual consumption share, reconciles physical self-consumption, storage round-trip losses, and annual carryover delta $\Delta E_{s,y}$, and emits per-tenant bills plus a park-consolidated zero-offset internal settlement table (`net == 0.00`).
- Flags any operation year falling below configured annual carryover audit thresholds as `FAIL` with prominent red warning, never disguising a linear feasible split as passing.
