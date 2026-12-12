# Seasonal Joint Multi-Target Predictor (`ies.predictor.seasonal_joint@1.0.1`)

![Overview Diagram](assets/overview.svg)

## Overview

Deterministic seasonal moving-average predictor combining same-phase historical cycle means with recent trailing trends (`season_length`, `seasonal_weight`, `smoothing_window`) across multi-target batches.

## Stage Contracts

- **Kind**: `predictor`
- **Consumes**: `ies.stage-input@1.0.0`
- **Produces**: `ies.prediction-output@1.0.0`
- **Capabilities**: —

## Configurable Parameters

| Key | Type | Default |
|---|---|---|
| `season_length` | `integer` | `24` |
| `seasonal_weight` | `number` | `0.7` |
| `smoothing_window` | `integer` | `3` |
