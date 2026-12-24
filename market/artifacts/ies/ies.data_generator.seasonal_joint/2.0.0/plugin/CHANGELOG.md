# Changelog

## 2.0.0

- Retired `data_repeat` output mode and removed `output_mode` / `repeat_span` parameters; emits full-horizon `data_full` series only.
- Added `migration` entrypoint (`migrate.py`, `>=1.0.0,<2.0.0`) to automatically upgrade 1.x dataset generator recipes.

## 1.0.0
- Initial official release of `ies.data_generator.seasonal_joint@1.0.0` replacing retired `ies.predictor.seasonal_joint`.
