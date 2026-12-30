# Changelog — Thermal Energy Storage Tank

## Revision r5

- Split the bidirectional `heat` interface into separate non-negative `heat_in` (`in`) and `heat_out` (`out`) ports, enabling cross-temperature/pressure bus isolation without reverse flow and removing redundant internal `charge`/`discharge` variables and `thermal_balance`.
- Replaced single `rated_power_kw` with independent `max_charge_kw` and `max_discharge_kw` sizing properties (`value: null`, `role: sizing`) to support asymmetric charge/discharge heat-exchanger and pump sizing.
- Updated `regional_economics.CN-Mainland` linear construction cost to split power capex evenly across `max_charge_kw` (`75 CNY/kW`) and `max_discharge_kw` (`75 CNY/kW`) alongside `capacity_kwh` (`120 CNY/kWh`) and `routine_om` (`3 CNY/kWh/a`).
- Updated `assets/overview.svg`, bilingual `README`, and changelog history.

## Revision r4

- Replaced step-dependent `standby_retention` with resolution-independent `hourly_loss_rate` (`1/h`), set sizing properties to `null` with explicit property roles, and migrated reference economics to `regional_economics.CN-Mainland`.

## Revision r3

- Upgraded to self-contained prototype contract (`ies.device-model` `1.0.0`) with `asset_origin: new` and default `CN-Mainland` economics.

## Revision r2

- Separated pure physical device equations from economic/pricing fields for v1.8.0 assembly modeling.
- Verified unit bounds, valid ranges, and bilingual engineering semantics metadata.

## Revision r1

- Initial official built-in device model release.
