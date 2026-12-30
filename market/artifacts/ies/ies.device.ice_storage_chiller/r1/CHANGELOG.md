# Changelog — Dual-Mode Ice-Storage Chiller

## Revision r1

- Initial official release of the dual-mode ice-storage chiller combining shared compressor capacity derating (`ice_mode_derating`), separate chiller/ice COP interfaces (`cop_chiller`, `cop_ice`), ice charge/melt mutual exclusivity, and inter-temporal ice tank dynamics.
- Included `CN-Mainland` default regional economics (`1100 CNY/kW` chiller + `220 CNY/kWh` ice tank capex, `25 CNY/kW/a` routine O&M).
