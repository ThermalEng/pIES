# Changelog — HiGHS MILP Bundle Generator

## 1.2.0 (v1.8.0)

- Migrated to device-cohesive economics: multi-category `construction[]`, hybrid `maintenance[]`, port energy tariffs (`constant` / `time_series` / `monthly_daily` / `monthly_tiered`), and monthly peak demand charges.
- Added monotone-convex tiered certification and optional-build zero-flow proofs.
- Updated compatibility baseline to `>=1.8.0,<2.0.0`.

## 1.1.0

- Vectorized constraint assembly, sign elimination, and on-demand mutex hints.
