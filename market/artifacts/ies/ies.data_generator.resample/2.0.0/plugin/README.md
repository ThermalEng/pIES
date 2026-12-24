# ies.data_generator.resample

Official deterministic cross-resolution time-series resampling data generator for pIES (`1.10.0`).

## Capabilities

- Resamples any supported upstream resolution (`15min`, `30min`, `1h`) to the project baseline resolution (`expected_output.resolution`).
- Explicit physical upsampling (`step_hold`, `linear`, `split_equal`) and downsampling (`mean`, `sum`, `max`, `min`) semantics chosen by the engineer.
- Preserves original upstream column name and unit (`from_references`).
- Zero proprietary SDK dependencies; runs under `--network=none`.
