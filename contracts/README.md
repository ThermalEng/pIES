# pIES Public Contracts (`contracts/`)

`contracts/` is the single authoritative source of public format contracts shared across:

1. **pIES Backend** (`backend/iesplan`)
2. **Market Submission Gateway** (`market_gateway/pies_market_gateway`)
3. **pIES-Market** (`market/pies_market` and the standalone `ThermalEng/pIES-Market` repository)

The standalone Market pins a full pIES commit in `contracts.ref`. Its PR and Pages
workflows check out only this directory and mount it read-only in Docker.
Update the pin when adopting contract changes. Static releases and offline
installations do not fetch contracts at runtime.

## Contents

- `contracts/schemas/` contains the public JSON Schemas and platform semantics. Import `SCHEMAS_DIR` from `contracts` to locate them.
- `contracts/diagnostics/` contains the single-source bilingual diagnostic & fix-hint message catalog (`messages-1.0.0.json`) shared by the frontend i18n layer and `/api/mcp` diagnostic renderer. Import `DIAGNOSTICS_DIR` from `contracts` to locate it.
- `contracts/public_format.py`: Zero-business-dependency public format parser and guard library (stdlib + PyYAML only):
  - Strict YAML 1.2 Core SafeLoader (`load_safe_yaml`, forbidding anchors, aliases, merge keys, duplicate keys, and multi-document streams while preserving YAML 1.2 plain scalar line folding and YAML 1.2 scalar typing).
  - Recursive finite-number guard (`check_finite_json`).
  - Safe relative POSIX path and ZIP archive entry path guards (`check_relative_path`, `check_archive_entry_name`).
  - Strict SemVer parser (`parse_semver`), safe `<svg>` sanitizer (`validate_safe_svg`), email normalizer (`normalize_email`), and submission version label helper (`submission_version_label`).

## Validation Responsibility Boundaries

| Entrypoint | Public Format Layer (`contracts/`) | Domain / Service Responsibility |
| --- | --- | --- |
| **pIES Backend** (`iesplan`) | Uses `contracts/schemas/` + `contracts/public_format.py` (via `iesplan.core.yamlmini`). | Authoritative runtime parsing, physical/equation/economics/assembly semantic validation, installation, and computation. |
| **Market Gateway** (`pies_market_gateway`) | Uses only gateway-owned protocol schemas (`publishers-1.0.0`, `market-submission-1.0.0`) + format/ZIP safety helpers in `contracts/public_format.py` (YAML 1.2 safe subset, ZIP safety, media/doc safety, ID & SemVer format). | Stateless OTP email verification, publisher namespace ownership, immutability guard, minimal routing envelope extraction, and GitHub PR creation/webhooks. Does **not** validate domain artifact schemas (`device-model` / `plugin`), unit vocabularies, bundled CSV headers, or plugin test structures so domain schema evolution never forces gateway redeployment. |
| **pIES-Market** (`pies_market` / standalone `pIES-Market`) | Synced one-way from `contracts/schemas/` + `contracts/public_format.py` with zero `iesplan` imports. | Static PR CI validation (including device equations, CSV datasets, economics, and plugin self-tests), deterministic ZIP packaging, SHA-256 checksums, and static `index.json` publishing. |
