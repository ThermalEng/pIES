# pIES Market Submission Gateway (`pies-market-gateway`)

Thin, database-free FastAPI submission gateway bridging external contributors to GitHub PRs in `ThermalEng/pIES-Market` with zero `iesplan` or private SDK dependencies.

- **Stateless auth**: Self-contained HMAC-SHA256 OTP challenges (`/v1/otp/request` -> `/v1/otp/verify`) and short-lived submission tokens (`/v1/submissions`) supporting a simple OTP send cooldown or deployment-layer rate limiting without complex sliding-window or distributed risk-control systems.
- **Zero plaintext email retention**: Emails are used only to send OTPs via SMTP and derive HMAC-SHA256 digests (`publishers.yaml`, `ies.market-submission@1.0.0`); branches, commits, PRs, and logs never contain plaintext emails.
- **Read-only preflight**: Validates `.device.yaml` and `.algorithm.zip` (`plugin.yaml` with `runtime.entrypoint` command array and `compatibility.pies` against single-source `contracts/schemas/`) strictly read-only without importing or executing untrusted plugin code.
- **Direct PR submission**: Checks that no open PR already exists for `(<id>, <version/revision>)`, creates a submission branch and opens a PR against `GITHUB_API_BASE` using a minimal-privilege token, and fails explicitly on conflict without complex idempotent PR recovery state machines.
