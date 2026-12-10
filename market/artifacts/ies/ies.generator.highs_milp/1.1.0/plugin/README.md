# `ies.generator.highs_milp@1.1.0`

Official deterministic HiGHS MILP Solver Bundle generator plugin for pIES.
Compiles validated assembly, device math contributions, materialized sequences,
effective finance configuration, calculation configuration, and evaluation inputs
into an `ies.solver-bundle.mps@1.0.0` directory (`/work/out/bundle/`).

VAT paid/credit and income profit/loss splits use sign elimination when possible,
finite-bound Big-M otherwise, or standard two-member MPS SOS1 when a required
upper bound is absent. Planning capacity and power limits are never invented.
SOS1 constraints remain part of the original model with acceleration disabled.
