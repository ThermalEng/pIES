# Validation and Tasks

## Run Project Validation

1. Open **Validation** in the workbench.
2. Click **Run validation**. The system runs a full preflight check covering model topology, device-bound economics (`existing`/`new` rules and `tax_category` references), dataset and price bindings, regional finance configuration, planning constraints, and calculation configuration.

Validation outcomes are **Passed**, **Warnings**, or **Blocked**. When blocking issues exist, task submission is disabled. Passing validation confirms inputs are complete and structurally valid; whether a feasible or optimal solution exists mathematically is still determined by the solver during execution (unconnected connectable ports enter the equations as zero-flow closed boundaries).

## Submit Calculation Task and Confirm Evaluation Parameters

After confirming **Calc Config** is saved, open **Tasks** and click **Submit task**:

1. **Select task type**: Calculation / Optimization.
2. **Enter evaluation confirmation parameters** (all required with no defaults; edits autosave to the draft while composing):
   - **Construction period (`K`)** and **Operating years (`N`)**: Construction period is a non-negative integer; operating years are inherited directly from the immutable project baseline (read-only at task submission). Total evaluation years `E = K + N` are derived automatically.
   - **Discount rate**: Decimal value within `0..1` (e.g., `0.08`).
   - **Construction payment ratios**: JSON array such as `[{"t": 0, "ratio": 1}]`, where `t` is the integer year offset from construction start (`0..K`) and ratios sum exactly to `1`.
   - *(Note: Routine O&M, throughput-based variable maintenance, and scheduled periodic overhauls/replacements such as year-10/20 cell swaps now live in each `new` device's `economics.maintenance[]` in [System Modeling](system-modeling.md#2-new-devices-asset_origin-new) rather than as a separate task-submission maintenance list.)*
3. **Select evaluation comparison basis (visual `absolute` vs `difference` selection)**:
   - The form provides a visual switch between **Absolute evaluation (`absolute`)** and **Difference comparison (`difference`)**:
     - **Absolute (`absolute`, default)**: Evaluates the candidate scheme's own standalone after-tax cash flows.
     - **Difference (`difference`)**: Designed for retrofit or replacement studies comparing a candidate against a baseline. Switching to **Difference** reveals a **completed baseline task dropdown selector** (auto-populating a sealed `task_result` reference) plus required comparability confirmation fields (**Service basis** `service_basis` and **Confirmed differences** `differences`). Each side is taxed independently under its own frozen tax rules before taking `CF_candidate - CF_baseline`, without re-taxing the difference stream.
   - **Advanced comparison document (JSON, optional)**: To use `reference` mode (attaching frozen baseline constants for formulas or budget constraints) or manually declared (`declared`) baseline cash flows, edit the comparison JSON directly (see [Evaluation Scope and Frozen Baseline](../../developer-guide/en-US/contracts.md#evaluation-scope-and-frozen-baseline)):

```json
{
  "mode": "difference",
  "baseline": {
    "kind": "declared",
    "currency": "CNY",
    "evaluation_years": 2,
    "annual_net_flows": ["-100", "60", "60"],
    "facts": {}
  },
  "facts": {},
  "comparability": {
    "service_basis": "Same service demand and economic scope",
    "differences": "Confirmed differences of this alternative"
  }
}
```

4. Review the configuration revision summary and click **Submit task**. Upon submission, the system freezes the current draft, dataset versions, configuration revisions, and confirmed evaluation into an immutable snapshot; later draft edits do not alter submitted tasks.

## Observing Progress, Status, and Runtime Resources

Click any row in **Task list** to inspect its stage, attempt count, snapshot reference, and **Runtime resources (latest stage observation)**:

- **Progress and spinner**: Running tasks show a rotating indicator and unify to `100%` upon normal completion; failed, timed-out, or cancelled tasks retain the last stage percentage where they stopped.
- **Runtime resources**: Displays the Worker container's shared memory hard limit, swap limit, and container-lifetime memory peak for operational troubleshooting (these values reflect container-shared observations, not dedicated per-task reservations).
- **Load snapshot to workspace**: Clicking a row in the task list only inspects its details and frozen inputs without overwriting your current working draft. To resume tuning from a historical task, click **Load snapshot to workspace** in the task detail header to restore its frozen model topology, device parameters, dataset references and economics, finance/planning/calculation configurations, and evaluation inputs verbatim into the workspace.
- **Technical status vs. business outcome (unidirectional pipeline)**: Calculation tasks consume frozen deterministic dataset versions and execute a single-pass pipeline (bundle generation & solve or unified `algorithm` → bounded subprocess restoration of engineering solution → `0..N` parallel `evaluators[]`; data synthesis and extrapolation happen upstream in Data Management via data generators). Once core solving succeeds, top-level task outcome reflects only the core solve; isolated evaluator failures are recorded explicitly **without invalidating the sealed engineering solution** (non-feasible core solves skip post-solve evaluators).

## Cancelling, Retrying, and Failure Troubleshooting

- **Cancel task**: Click **Cancel task** on a queued or running task. The task transitions through **Cancelling** and stops the backend process before entering **Cancelled**.
- **Task retry vs. single-evaluator retry**: If a task failed due to invalid inputs, infeasibility, or insufficient capacity, fix the root cause and submit a new task. Use **Retry task** only when a transient interruption occurred on unchanged inputs (reusing the original snapshot and stage checkpoints). When the core solve succeeded but individual parallel evaluators failed, click **Retry Evaluator** on the failed evaluator card in **Results** to spawn an independent `evaluator_retry` child task reusing the sealed engineering solution without re-solving or displacing newer tasks' latest pointers. If `Resource exhausted` is reported, ask an administrator to adjust container memory limits before retrying.

Next: [Results and Exports](results-and-exports.md).
