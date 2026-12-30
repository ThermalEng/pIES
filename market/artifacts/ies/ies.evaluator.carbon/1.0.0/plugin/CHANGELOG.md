# Changelog — Carbon & Green Electricity Evaluator

## 1.0.0

- Initial release replacing the delisted mixed `ies.evaluator.carbon_reliability` evaluator with a single-responsibility operational Scope 1 + Scope 2 CO2 and green electricity evaluator.
- Added zero-config external purchase boundary auto-collection with 8 frozen reference factor presets (2023 China MEE/NBS electricity factors, CN NDRC 1722 & 2006 IPCC natural gas factors, NDRC 910 fossil heat default, and zero-carbon override) and explicit fail-fast validation on unknown external purchase carriers.
- Added strict 3-way green electricity KPIs (`renewable_supply_share_pct`, `green_self_consumption_rate_pct` including curtailment, and `green_demand_share_pct`) with automatic device detection and explicit overrides.
- Added annual emissions breakdown table and `extensions["ies.annual_co2_tonnes"]` based on `time_axis.annual_boundaries`, plus frozen factor disclosure per source.
