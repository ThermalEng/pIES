# Naive Carry-Forward Predictor (`ies.predictor.naive@1.0.0`)

![Overview Diagram](assets/overview.svg)

## Overview

Official deterministic baseline predictor carrying forward the last finite observed value from each historical target series into the forecast horizon (`ies.prediction-output@1.0.0`).

## Stage Contracts

- **Kind**: `predictor`
- **Consumes**: `ies.stage-input@1.0.0`
- **Produces**: `ies.prediction-output@1.0.0`
- **Capabilities**: `prediction.independent`, `prediction.any_target_type`, `prediction.requires_history`

## Configurable Parameters

No extra runtime tuning parameters required.
