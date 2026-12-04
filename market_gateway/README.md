# pIES Market Submission Gateway (`pies-market-gateway`)

Thin, database-free FastAPI submission and notification gateway bridging external contributors to GitHub PRs in `ThermalEng/pIES-Market` with zero `iesplan` or private SDK dependencies.

- **Stateless auth with explicit public email consent**: Self-contained HMAC-SHA256 OTP challenges (`/v1/otp/request` requiring `public_email_consent: true` -> `/v1/otp/verify`) and short-lived submission tokens (`/v1/submissions`) bound to normalized maintainer emails.
- **Namespace-level public maintainer contact**: First-time submissions register `<publisher>` in `publishers.yaml` with the verified maintainer email (enforcing a single open registration PR per unregistered namespace). Subsequent submissions and same-version PR updates always follow live `main` `publishers.yaml` authority.
- **Read-only preflight**: Validates `.device.yaml` and `.algorithm.zip` (`plugin.yaml` with `runtime.entrypoint` command array and `compatibility.pies` against single-source `contracts/schemas/`) strictly read-only without importing or executing untrusted plugin code.
- **Same-version PR updates & immutability**: Rejects overwriting exact versions already merged to `main` (`409`); updates existing Open PRs in place via non-force-push commit while cleaning stale files in the version directory (`200`, `updated: true`); creates fresh branches for resubmissions after Closed unmerged PRs (`201`, `updated: false`).
- **GitHub Webhook notifications (`POST /v1/webhooks/github`)**: Verifies `X-Hub-Signature-256` with dedicated `GITHUB_WEBHOOK_SECRET` and sends SMTP notifications for CI failure diagnostics (ignoring cancelled, closed, and stale-SHA runs), PR merged, and PR closed without merge.
