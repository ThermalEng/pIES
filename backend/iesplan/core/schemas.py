"""Single-source contract JSON Schema resolver (`contracts/schemas/`)."""

from __future__ import annotations

import json
import os
import re
from functools import lru_cache
from pathlib import Path
from typing import Any

_SUMMARY_LINK_RE = re.compile(r"^\s*-\s*\[([^\]]+)\]\(([^)]+\.md)\)\s*$")
_ALLOWED_MANUAL_LOCALES = frozenset({"zh-CN", "en-US"})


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


def list_contract_schemas() -> list[str]:
    """List sorted public contract JSON filenames under `contracts/schemas/`."""
    return sorted(p.name for p in contracts_schemas_dir().glob("*.json") if p.is_file())


def manual_docs_dir() -> Path | None:
    """Locate the published `manual/` directory if packaged or mounted."""
    candidates: list[Path] = []
    if env_dir := os.environ.get("IESPLAN_MANUAL_DIR"):
        candidates.append(Path(env_dir))
    if repo_root := os.environ.get("PIES_REPO_ROOT"):
        candidates.append(Path(repo_root) / "manual")
    here = Path(__file__).resolve()
    for parent in here.parents:
        candidate = parent / "manual"
        if candidate not in candidates:
            candidates.append(candidate)
    candidates.extend([Path("/app/manual"), Path("/manual")])
    for path in candidates:
        if path.is_dir() and (path / "SUMMARY.md").is_file():
            return path
    return None


def _doc_id_from_rel_path(rel_path: str) -> str:
    if rel_path.endswith("README.md"):
        return rel_path.split("/")[0]
    return Path(rel_path).stem


def list_manual_docs(locale: str = "zh-CN") -> list[dict[str, str]]:
    """Return allowlisted Help Center chapter metadata parsed from `SUMMARY.<locale>.md`."""
    if locale not in _ALLOWED_MANUAL_LOCALES:
        raise ValueError(f"Unsupported manual locale: {locale}")
    root = manual_docs_dir()
    if root is None:
        return []
    summary = root / f"SUMMARY.{locale}.md"
    if not summary.is_file():
        return []
    docs: list[dict[str, str]] = []
    for raw_line in summary.read_text(encoding="utf-8").splitlines():
        m = _SUMMARY_LINK_RE.match(raw_line)
        if not m:
            continue
        title = m.group(1).strip()
        rel_path = m.group(2).strip()
        target = (root / rel_path).resolve()
        try:
            target.relative_to(root.resolve())
        except ValueError:
            continue
        if not target.is_file():
            continue
        docs.append(
            {
                "id": _doc_id_from_rel_path(rel_path),
                "title": title,
                "path": rel_path,
                "locale": locale,
            }
        )
    return docs


def read_manual_doc(doc_id: str, locale: str = "zh-CN") -> dict[str, Any]:
    """Read a published Help Center chapter strictly by allowlisted SUMMARY chapter id."""
    docs = list_manual_docs(locale)
    entry = next((item for item in docs if item["id"] == doc_id), None)
    if entry is None:
        raise FileNotFoundError(f"Help document not found: {locale}/{doc_id}")
    root = manual_docs_dir()
    assert root is not None
    content = (root / entry["path"]).read_text(encoding="utf-8")
    return {**entry, "content": content}
