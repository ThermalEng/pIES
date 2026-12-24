# Changelog

## 2.0.0

- Unified inputs (`data_raw`) and output (`data_full`) from `ies.price-series@1.0.0` to `ies.device-data@1.0.0` following ADR-0024 B3.
- Added `migration` entrypoint (`migrate.py`, `>=1.0.0,<2.0.0`) to upgrade 1.x generator recipes.

## 1.0.0

- Initial release: expand 12 monthly daily `ies.price-series` curves into full-horizon `data_full` `ies.price-series@1.0.0` with calendar-month lengths, leap-year support, same-currency unit conversion, and optional annual escalation.
