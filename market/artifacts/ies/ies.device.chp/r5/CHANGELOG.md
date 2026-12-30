# Changelog — Gas CHP Unit

## Revision r5

- Upgraded from rigid cogeneration to an extraction/backpressure linear polygon feasible operating region (`power_loss_per_heat`, `min_heat_to_power`, `max_heat_to_power`).
- Added First-Law combined efficiency ceiling (`max_overall_efficiency`) and resolution-independent electric ramping constraints (`ramp_rate_per_hour`, `initial_output_ratio`).
- Preserved `CN-Mainland` default regional economics (`4800 CNY/kW` capex, `120 CNY/kW/a` routine O&M, year-10 `650 CNY/kW` overhaul).

## Revision r4

- Added `CN-Mainland` default regional economics and `asset_origin: new`.

## Revision r2

- Separated pure physical device equations from economic/pricing fields for v1.8.0 assembly modeling.
- Verified unit bounds, valid ranges, and bilingual engineering semantics metadata.

## Revision r1

- Initial official built-in device model release.
