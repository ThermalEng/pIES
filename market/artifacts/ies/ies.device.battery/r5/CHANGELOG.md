# Changelog — Battery Storage

## Revision r5

- Split the bidirectional `electricity` interface into separate non-negative `charge_in` (`in`) and `discharge_out` (`out`) ports, enabling direct `interface_flow` cycling wear charges, discharge subsidies, and cross-bus AC/DC coupling while removing redundant internal `charge`/`discharge` variables and `power_balance`.
- Added `charge_power_ratio` (`[0.1, 1.0]`, default `1.0`) and `charge_power_limit` (`charge_power_margin[t] = rated_power_kw * charge_power_ratio - charge_in[t]`) to model asymmetric charge C-rates under a single bidirectional PCS rating.
- Added predefined interface `capacity_retention` (`environment`, unit `1`, default `constant: 1.0`) scaling `minimum_energy` and `maximum_energy` bounds for multi-year capacity fade modeling.
- Corrected r4 documentation errata: aligned `README` parameter defaults (`capacity_kwh: null`, `rated_power_kw: null`), documented `regional_economics.CN-Mainland` with explicit guidance not to double-count `interface_flow` cycling wear alongside year-10 `cell_replacement`, and updated `assets/overview.svg` and changelog history.

## Revision r4

- Set `capacity_kwh` and `rated_power_kw` defaults to `null` with explicit property roles (`sizing` / `technical`) and migrated reference economics to `regional_economics.CN-Mainland`.

## Revision r3

- Upgraded to self-contained prototype contract (`ies.device-model` `1.0.0`) with `asset_origin: new` and default `CN-Mainland` economics.

## Revision r2

- Separated pure physical device equations from economic/pricing fields for v1.8.0 assembly modeling.
- Verified unit bounds, valid ranges, and bilingual engineering semantics metadata.

## Revision r1

- Initial official built-in device model release.
