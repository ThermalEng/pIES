# TMY PV & Wind Per-Unit Output Generator (`ies.data_generator.tmy_renewable_pu@1.0.0`)

Generates calendar-aligned PV (`pv_unit_output`, `kW/kWp`) and wind (`wind_capacity_factor`, `1`) per-unit output series from site latitude/longitude coordinates or optional uploaded EPW weather columns.

## Features
- **Offline representative station matching**: Matches site `(latitude_deg, longitude_deg)` against an embedded offline catalog of representative climate stations via Haversine distance (zero network dependency).
- **Optional EPW weather inputs**: Accepts optional upstream `ghi_source`, `temp_source`, and `wind_speed_source` columns (e.g., from an uploaded `.epw` file pre-converted to `ies.device-data`).
- **Physical derating**: Applies tilt/azimuth POA solar transposition, NOCT cell temperature derating, Hellmann wind shear extrapolation, and barometric altitude air-density derating.
- **Transparent `# note.*` disclosure**: Records `# note.synthetic: true`, matched station, great-circle distance (km), altitude delta (m), TMY data year, derating basis, and Year-1 equivalent full-load hours.
