# Changelog

## 3.0.0

- Unified output schema from `ies.price-series@1.0.0` to `ies.device-data@1.0.0` (`price` column with parameterized `unit`) following ADR-0024 B3.
- Updated `migration` entrypoint (`migrate.py`, `>=1.0.0,<3.0.0`) to upgrade 1.x and 2.x generator recipes.

## 2.0.0

- Retired `data_repeat` output mode and removed `output_mode` / `repeat_span` parameters; emits full-horizon `data_full` series only.
- Added `migration` entrypoint (`migrate.py`, `>=1.0.0,<2.0.0`) to automatically upgrade 1.x dataset generator recipes.

## 1.0.0
- Initial official release of `ies.data_generator.tou_tariff@1.0.0` for pIES 1.10.0.
