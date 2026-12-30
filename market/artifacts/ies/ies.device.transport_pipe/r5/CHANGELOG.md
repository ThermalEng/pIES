# Changelog — Transport Pipeline

## Revision r5

- Added `rated_capacity_kw` sizing property to bound `heat_in` flow capacity (`[0, rated_capacity_kw]`).
- Updated `CN-Mainland` regional economics to linear capacity-based civil works (`80 CNY/kW`) and routine O&M (`2 CNY/kW/a`).
- Kept the model purely thermal with no electric port (circulation pump power moved to dedicated `ies.device.pumped_pipe`).

## Revision r4

- Added `CN-Mainland` default regional economics and `asset_origin: new`.

## Revision r2

- Separated pure physical device equations from economic/pricing fields for v1.8.0 assembly modeling.
- Verified unit bounds, valid ranges, and bilingual engineering semantics metadata.

## Revision r1

- Initial official built-in device model release.
