# Changelog — Iterative Economic Dispatch Algorithm

## 1.1.1

- Require `series_manifest.devices` in `/work/in` and remove retired `materialized` / `sequences.json` fallback.
- Migrate bundled `dispatch_loop` self-test input from `materialized` to `series_manifest`.

## 1.1.0

- Support 1.9.0 self-contained inline device nodes via inline `interfaces` port detection (provenance-free) and materialized stage series inputs.

## 1.0.1

- Added engineering semantics metadata and convergence progress streaming.

## 1.0.0

- Initial reference single-stage economic dispatch plugin.
