# Third-Party Open-Source Licenses / 第三方开源组件许可声明

*Project: pIES (`https://github.com/ThermalEng/pIES`) · Version Baseline: `v2.0.0` · Project License: [MPL-2.0](LICENSE)*

**pIES** itself is licensed under the **[Mozilla Public License 2.0 (MPL-2.0)](LICENSE)** (see also [NOTICE](NOTICE) and [TRADEMARKS.md](TRADEMARKS.md)).

This document audits the direct runtime, build-time, plugin-runtime, and container-service third-party components declared in pIES repository manifests (`backend/pyproject.toml`, `job_runner/pyproject.toml`, `market_gateway/pyproject.toml`, `market/pyproject.toml`, `docker/Dockerfile.plugin-base`, `frontend/package.json`, `frontend/tests/e2e/package.json`, `docker-compose.yml`, and service Dockerfiles). Each third-party component remains governed by its own respective copyright notice and license.

pIES 本身基于 **[Mozilla Public License 2.0 (MPL-2.0)](LICENSE)** 开源发布。本文档基于仓库内各模块清单文件，逐项列明 pIES 直接依赖的第三方开源软件包与基础容器组件及其实际许可证。各第三方组件均保留其原有版权声明与独立许可条款。

> **Compliance Notes / 合规说明**
> - **`psycopg` / `psycopg-binary` (`LGPL-3.0-only`)**: Installed and imported as an unmodified external Python library for PostgreSQL connectivity; users may replace or upgrade the library independently under LGPL-3.0 terms.
> - **`Redis` (`redis:7-alpine`, Redis 7.4.x — `RSALv2 / SSPLv1`)**: Invoked solely as an unmodified external container service over the Redis network protocol for rebuildable transient state; not modified, embedded, or redistributed inside pIES source code.
> - **Transitive dependencies & image contents / 传递依赖与镜像内容**: Python transitive dependencies are installed into the Python runtime images from upstream registries and retain their package metadata inside those images. Frontend npm dependencies (`node_modules`) are installed only during the `node:20-alpine` build stage; the final `nginx:1.27-alpine` runtime image ships only the compiled static `dist/` assets together with pIES legal files (`LICENSE`, `NOTICE`, `TRADEMARKS.md`), without `node_modules`.

---

## 1. Python Backend & Platform Services

Audited from `backend/pyproject.toml`, `job_runner/pyproject.toml`, `market_gateway/pyproject.toml`, and `market/pyproject.toml`.

| Package | Declared Spec | Modules | License (SPDX) | Upstream |
| :--- | :--- | :--- | :--- | :--- |
| `fastapi` | `>=0.115` | `backend`, `job_runner`, `market_gateway` | `MIT` | https://github.com/fastapi/fastapi |
| `uvicorn` | `>=0.30` / `>=0.32` | `backend`, `job_runner`, `market_gateway` | `BSD-3-Clause` | https://github.com/Kludex/uvicorn |
| `sqlalchemy` | `>=2.0` | `backend` | `MIT` | https://www.sqlalchemy.org/ |
| `psycopg` / `psycopg-binary` | `>=3.2` | `backend` | `LGPL-3.0-only` | https://www.psycopg.org/ |
| `pydantic` | `>=2.8` | `backend`, `job_runner` | `MIT` | https://github.com/pydantic/pydantic |
| `pydantic-settings` | `>=2.4` | `backend`, `job_runner` | `MIT` | https://github.com/pydantic/pydantic-settings |
| `redis` (redis-py) | `>=5.0` | `backend` | `MIT` | https://github.com/redis/redis-py |
| `numpy` | `>=1.26` | `backend` | `BSD-3-Clause` *(with bundled `0BSD`/`MIT`/`Zlib`/`CC0-1.0` components)* | https://numpy.org/ |
| `scipy` | `>=1.13` | `backend` | `BSD-3-Clause` | https://scipy.org/ |
| `openpyxl` | `>=3.1` | `backend` | `MIT` | https://openpyxl.readthedocs.io/ |
| `ijson` | `>=3.3,<4` | `backend` | `BSD-3-Clause AND ISC` | https://github.com/ICRAR/ijson |
| `python-multipart` | `>=0.0.9` / `>=0.0.12` | `backend`, `market_gateway` | `Apache-2.0` | https://github.com/Kludex/python-multipart |
| `passlib` | `>=1.7.4` | `backend` | `BSD-3-Clause` | https://pypi.org/project/passlib/ |
| `bcrypt` (via `passlib[bcrypt]`) | extra | `backend` | `Apache-2.0` | https://github.com/pyca/bcrypt |
| `itsdangerous` | `>=2.2` | `backend` | `BSD-3-Clause` | https://itsdangerous.palletsprojects.com/ |
| `email-validator` | `>=2.2` | `backend` | `Unlicense` | https://github.com/JoshData/python-email-validator |
| `httpx` | `>=0.27` | `backend`, `market_gateway` | `BSD-3-Clause` | https://github.com/encode/httpx |
| `authlib` | `>=1.3` | `backend` | `BSD-3-Clause` | https://docs.authlib.org/ |
| `jsonschema` | `>=4.0` / `>=4.20` / `>=4.22` | `backend`, `market`, `market_gateway` | `MIT` | https://github.com/python-jsonschema/jsonschema |
| `PyYAML` | `>=6.0` | `backend`, `market`, `market_gateway` | `MIT` | https://pyyaml.org/ |
| `docker` (Docker SDK for Python) | `>=7` | `job_runner` | `Apache-2.0` | https://github.com/docker/docker-py |

---

## 2. Algorithm Plugin Base Runtime & Official Solver

Audited from `docker/Dockerfile.plugin-base` (`pies-plugin-base`) and `market/artifacts/ies/ies.solver.highs/`.

| Package | Declared Spec | Role | License (SPDX) | Upstream |
| :--- | :--- | :--- | :--- | :--- |
| `highspy` (HiGHS) | `==1.16.1` | Official LP/MILP optimization solver | `MIT` | https://github.com/ERGO-Code/HiGHS |
| `highspy-extras` | `==1.16.1` | Additional HiGHS solver libraries | `Apache-2.0 AND BSD-3-Clause` | https://github.com/ERGO-Code/HiGHS |
| `numpy` | `>=1.26` | Numerical array computation | `BSD-3-Clause` *(with bundled `0BSD`/`MIT`/`Zlib`/`CC0-1.0` components)* | https://numpy.org/ |
| `PyYAML` | `>=6.0` | YAML parsing & serialization | `MIT` | https://pyyaml.org/ |

---

## 3. Web Frontend (`frontend/package.json`)

Audited from `frontend/package.json` and `frontend/package-lock.json`.

### Runtime Dependencies

| Package | Declared Spec | Lockfile Version | License (SPDX) | Upstream |
| :--- | :--- | :--- | :--- | :--- |
| `react` | `^18.3.1` | `18.3.1` | `MIT` | https://react.dev/ |
| `react-dom` | `^18.3.1` | `18.3.1` | `MIT` | https://react.dev/ |
| `react-router-dom` | `^6.26.0` | `6.30.4` | `MIT` | https://reactrouter.com/ |
| `@xyflow/react` | `^12.3.0` | `12.11.3` | `MIT` | https://reactflow.dev/ |
| `yaml` | `2.8.1` | `2.8.1` | `ISC` | https://eemeli.org/yaml/ |

### Build & Type Tooling (`devDependencies`)

| Package | Declared Spec | Lockfile Version | License (SPDX) | Upstream |
| :--- | :--- | :--- | :--- | :--- |
| `vite` | `^5.4.0` | `5.4.21` | `MIT` | https://vite.dev/ |
| `@vitejs/plugin-react` | `^4.3.1` | `4.7.0` | `MIT` | https://github.com/vitejs/vite-plugin-react |
| `typescript` | `^5.5.4` | `5.9.3` | `Apache-2.0` | https://www.typescriptlang.org/ |
| `@types/react` | `^18.3.3` | `18.3.31` | `MIT` | https://github.com/DefinitelyTyped/DefinitelyTyped |
| `@types/react-dom` | `^18.3.0` | `18.3.7` | `MIT` | https://github.com/DefinitelyTyped/DefinitelyTyped |

---

## 4. Container Runtime Services & Base Images

Audited from `docker-compose.yml`, `backend/Dockerfile`, `frontend/Dockerfile`, `job_runner/Dockerfile`, `market_gateway/Dockerfile`, and `docker/Dockerfile.plugin-base`.

| Component | Image / System Package | Role | License | Upstream |
| :--- | :--- | :--- | :--- | :--- |
| PostgreSQL | `postgres:16-alpine` & `libpq5` | Primary transactional database & client library | `PostgreSQL License` | https://www.postgresql.org/ |
| Redis | `redis:7-alpine` (Redis 7.4.x) | Rebuildable runtime cache & ephemeral state | `RSALv2 / SSPLv1` | https://redis.io/ |
| Nginx | `nginx:1.27-alpine` | Static frontend hosting & API reverse proxy | `BSD-2-Clause` | https://nginx.org/ |
| Python | `python:3.12-slim` | Python runtime on Debian slim base | `PSF-2.0` *(plus Debian base packages under their respective licenses)* | https://www.python.org/ |
| Node.js | `node:20-alpine` | Frontend build stage only (not shipped in runtime image) | `MIT` | https://nodejs.org/ |

---

## 5. Build, Development & Verification Tooling (Non-Runtime)

Audited from `[build-system]` and `[project.optional-dependencies.dev]` in `backend/pyproject.toml`, `job_runner/pyproject.toml`, `market/pyproject.toml`, and `market_gateway/pyproject.toml`, plus `frontend/tests/e2e/package.json`.

| Package | Declared Spec | Role | License (SPDX) | Upstream |
| :--- | :--- | :--- | :--- | :--- |
| `setuptools` | `>=77` | Python PEP 517 build backend (`[build-system]`) | `MIT` | https://github.com/pypa/setuptools |
| `pytest` | `>=8.2` | Python test framework | `MIT` | https://docs.pytest.org/ |
| `pytest-asyncio` | `>=0.23` | Async pytest plugin | `Apache-2.0` | https://github.com/pytest-dev/pytest-asyncio |
| `ruff` | `>=0.5` | Python linter | `MIT` | https://docs.astral.sh/ruff/ |
| `@playwright/test` | `1.54.2` | End-to-end browser test runner | `Apache-2.0` | https://playwright.dev/ |

---

## 6. Brand Assets & Fonts / 品牌图形与字体说明

- All official brand SVG graphics under `frontend/src/assets/brand/` (`favicon.svg`, `logo-mark-color.svg`, `logo-mark-white.svg`, `logo-mark-mono.svg`, `logo-lockup.svg`) are original geometric works authored by pIES Contributors (see [TRADEMARKS.md](TRADEMARKS.md)).
- The web UI CSS (`frontend/src/styles.css`) references standard system/installed font stacks (`Inter`, `Noto Sans SC`, `system-ui`, etc.) and does not bundle proprietary third-party font binaries in the repository.
