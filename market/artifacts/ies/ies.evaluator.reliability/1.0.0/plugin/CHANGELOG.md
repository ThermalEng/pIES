# Changelog — Outage Backup & Reliability Evaluator

## 1.0.0

- Initial release replacing the legacy supply-ratio reliability metric from `ies.evaluator.carbon_reliability`.
- Scans all candidate outage start steps using true pre-outage cell energy (`initial_soc * capacity_kwh` at step `0`, end-of-step `stored_energy[k-1]` at `k >= 1`), respecting PCS rated power, discharge efficiency, optional `emergency_min_soc` override, island generation offset, and routine unserved load recovery.
- Emits bilingual `ies.evaluation-report@1.0.0` with 6 declared indicators, downsampled worst-preserving trend chart, storage effective SOC disclosure table, scope summary table, and top-10 worst outage windows table.
