"""Single-source contract JSON Schema resolver (`contracts/schemas/`)."""

from __future__ import annotations

import json
import os
from functools import lru_cache
from pathlib import Path
from typing import Any


def contracts_schemas_dir() -> Path:
    """Locate the single-source `contracts/schemas/` directory."""
    candidates: list[Path] = []
    if env_dir := os.environ.get("IESPLAN_CONTRACTS_SCHEMA_DIR"):
        candidates.append(Path(env_dir))
    if repo_root := os.environ.get("PIES_REPO_ROOT"):
        candidates.append(Path(repo_root) / "contracts" / "schemas")
    here = Path(__file__).resolve()
    # Installed in container: /app/contracts/schemas
    # Source checkout: <repo_root>/contracts/schemas (parents[3] from backend/iesplan/core/schemas.py)
    for parent in here.parents:
        candidate = parent / "contracts" / "schemas"
        if candidate not in candidates:
            candidates.append(candidate)
    candidates.append(Path("/app/contracts/schemas"))
    for path in candidates:
        if path.is_dir():
            return path
    raise FileNotFoundError(
        "Unable to locate single-source contracts/schemas directory "
        f"(checked: {[str(p) for p in candidates]})"
    )


def contract_schema_path(filename: str) -> Path:
    path = contracts_schemas_dir() / filename
    if not path.is_file():
        raise FileNotFoundError(f"Contract schema missing: {path}")
    return path


@lru_cache(maxsize=32)
def load_contract_schema(filename: str) -> dict[str, Any]:
    return json.loads(contract_schema_path(filename).read_text(encoding="utf-8"))


def load_platform_semantics() -> dict[str, Any]:
    """Load single-source platform engineering parameter semantics."""
    return load_contract_schema("platform-semantics-1.0.0.json")
