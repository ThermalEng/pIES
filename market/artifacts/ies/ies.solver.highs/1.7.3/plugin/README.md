# `ies.solver.highs@1.7.3`

Official HiGHS 1.7.2 MILP/LP solver plugin for pIES with bundled `on_demand_mutex`
acceleration and streaming 0-based `ies.primal-solution@1.0.0` output.

Supports standard two-member MPS SOS1 through exact zero-bound branching, including
unbounded members and acceleration `off`. It keeps the original column order and
accepts ordinary SOS1 MPS files without a pIES-specific comment.

Large structured models first try a restricted LP incumbent, restore all temporary
bounds and integrality, and continue searching the full domain. Very large LP
roots use PDLP; incomplete iterates cannot become feasible solutions or bounds.
Only a verified original-model incumbent is retained at the time limit, with
uncertified global bounds and gaps left empty.

The stage enforces its solver subprocess's wall-clock budget, including native
preprocessing. Candidates replace complete files before publication. At this
internal algorithm deadline the last complete verified candidate is returned as
`feasible/time_limit`; without one, the result is `not_solved/time_limit`.
Output conversion follows the solve budget. Nonzero child exits remain failures;
external cancellation, container timeout, and OOM retain framework failure rules.
