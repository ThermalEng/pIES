"""Official plugin assembly (`official_inject.yaml`) and offline suite builder.

Zero backend dependencies: operates purely on `market/` artifacts and `contracts/schemas/`.
Provides a single deterministic assembly path shared by:
- `pies_market.check_pr` (static validation + `--network=none` Docker self-test)
- `pies_market.build_index` (deterministic `dist/artifacts/*.algorithm.zip`)
- `pies_market.export_official` (one-way export into standalone `pIES-Market`)
- `backend/Dockerfile` offline `/app/official-suite/` bundle build
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import tempfile
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from pies_market._common import MarketValidationError, load_strict_yaml
from pies_market._contracts import (
    MarketError,
    check_relative_path,
    collect_dir_docs_and_media,
    default_media_caption,
    pack_device_package,
    pack_plugin_package,
    parse_semver,
    validate_plugin_package,
    write_json_file,
)
from pies_market.device_validate import validate_device_model_file

OFFICIAL_INJECT_FILENAME = "official_inject.yaml"
OFFICIAL_INJECT_SCHEMA = "ies.official-inject"
OFFICIAL_INJECT_VERSION = "1.0.0"

OFFICIAL_STAGE_PLUGIN_IDS: tuple[str, ...] = (
    "ies.data_generator.sample_load",
    "ies.data_generator.tou_tariff",
    "ies.data_generator.monthly_tou",
    "ies.data_generator.naive",
    "ies.data_generator.seasonal_joint",
    "ies.data_generator.resample",
    "ies.data_generator.formula",
    "ies.data_generator.park_coldstart_load",
    "ies.data_generator.tmy_renewable_pu",
    "ies.generator.milp",
    "ies.solver.highs",
    "ies.evaluator.finance",
    "ies.evaluator.carbon",
    "ies.evaluator.reliability",
    "ies.evaluator.financial_sensitivity",
    "ies.evaluator.multi_tenant_ledger",
    "ies.evaluator.incremental_finance",
)

OFFICIAL_DEVICE_MODEL_IDS: tuple[str, ...] = (
    "ies.device.battery",
    "ies.device.cooling_load",
    "ies.device.electric_chiller",
    "ies.device.electric_load",
    "ies.device.gas_boiler",
    "ies.device.grid_connection",
    "ies.device.heat_load",
    "ies.device.heat_pump",
    "ies.device.power_curve",
    "ies.device.pv",
    "ies.device.transport_pipe",
)

OFFICIAL_SUITE_MANIFEST_SCHEMA = "ies.official-suite"
OFFICIAL_SUITE_MANIFEST_VERSION = "1.0.0"

_INJECT_ALLOWED_KEYS = frozenset(
    {"schema", "schema_version", "target_package", "source_root", "modules"}
)
_COPY_IGNORE_DIRS = frozenset({"__pycache__", ".git", ".pytest_cache"})
_COPY_IGNORE_SUFFIXES = frozenset({".pyc", ".pyo"})


def _validate_inject_spec(spec_path: Path, market_root: Path) -> dict[str, Any]:
    raw = load_strict_yaml(spec_path, label=OFFICIAL_INJECT_FILENAME)
    missing = sorted(_INJECT_ALLOWED_KEYS - set(raw))
    extra = sorted(set(raw) - _INJECT_ALLOWED_KEYS)
    if missing or extra:
        raise MarketValidationError(
            f"Invalid keys in {spec_path}: missing={missing!r}, extra={extra!r}"
        )
    if raw["schema"] != OFFICIAL_INJECT_SCHEMA or raw["schema_version"] != OFFICIAL_INJECT_VERSION:
        raise MarketValidationError(
            f"Invalid schema header in {spec_path}: {raw['schema']!r}@{raw['schema_version']!r}"
        )

    target_pkg = check_relative_path(raw["target_package"], "official_inject.target_package")
    if "/" in target_pkg or not target_pkg.isidentifier():
        raise MarketValidationError(
            f"official_inject.target_package must be a valid single Python package name: {target_pkg!r}"
        )

    source_root_rel = check_relative_path(raw["source_root"], "official_inject.source_root")
    market_resolved = market_root.resolve()
    source_root = (market_resolved / source_root_rel).resolve()
    if not source_root.is_relative_to(market_resolved) or not source_root.is_dir():
        raise MarketValidationError(
            f"official_inject.source_root does not exist inside market root: {source_root_rel!r}"
        )

    raw_modules = raw["modules"]
    if not isinstance(raw_modules, list) or not raw_modules:
        raise MarketValidationError(f"official_inject.modules must be a non-empty list in {spec_path}")
    modules: list[str] = []
    seen: set[str] = set()
    for item in raw_modules:
        rel_mod = check_relative_path(item, "official_inject.modules[]")
        if rel_mod in seen:
            raise MarketValidationError(f"Duplicate module in {spec_path}: {rel_mod!r}")
        src_file = (source_root / rel_mod).resolve()
        if not src_file.is_relative_to(source_root) or not src_file.is_file() or src_file.is_symlink():
            raise MarketValidationError(
                f"official_inject module missing or invalid: {source_root_rel}/{rel_mod}"
            )
        seen.add(rel_mod)
        modules.append(rel_mod)

    return {
        "target_package": target_pkg,
        "source_root": source_root,
        "modules": tuple(modules),
    }


def _copy_clean_tree(src: Path, dst: Path) -> None:
    dst.mkdir(parents=True, exist_ok=True)
    for dirpath, dirnames, filenames in os.walk(src, topdown=True, followlinks=False):
        cur = Path(dirpath)
        rel = cur.relative_to(src)
        kept: list[str] = []
        for dname in sorted(dirnames):
            if dname in _COPY_IGNORE_DIRS:
                continue
            if (cur / dname).is_symlink():
                raise MarketValidationError(f"Symlink directory forbidden in plugin source: {cur / dname}")
            kept.append(dname)
            (dst / rel / dname).mkdir(parents=True, exist_ok=True)
        dirnames[:] = kept
        for fname in sorted(filenames):
            src_file = cur / fname
            if src_file.suffix.lower() in _COPY_IGNORE_SUFFIXES:
                continue
            if src_file.is_symlink():
                raise MarketValidationError(f"Symlink file forbidden in plugin source: {src_file}")
            out_file = dst / rel / fname
            out_file.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src_file, out_file)


def has_official_inject(artifact_dir: Path) -> bool:
    """Return True when ``artifact_dir`` declares an ``official_inject.yaml`` spec."""
    return (artifact_dir / OFFICIAL_INJECT_FILENAME).is_file()


def assemble_official_plugin(
    artifact_dir: str | Path,
    dest_dir: str | Path,
    *,
    market_root: str | Path,
) -> Path:
    """Materialize a self-contained plugin directory by copying `plugin/` and injecting shared modules."""
    ver_dir = Path(artifact_dir)
    plugin_src = ver_dir / "plugin"
    if not plugin_src.is_dir():
        raise MarketValidationError(f"Official plugin directory missing plugin/: {ver_dir}")

    target = Path(dest_dir)
    if target.exists():
        shutil.rmtree(target)
    _copy_clean_tree(plugin_src, target)

    inject_file = ver_dir / OFFICIAL_INJECT_FILENAME
    if inject_file.is_file():
        spec = _validate_inject_spec(inject_file, Path(market_root))
        pkg_dir = target / spec["target_package"]
        if pkg_dir.exists():
            raise MarketValidationError(
                f"Plugin source must not commit duplicate {spec['target_package']!r} directory: {ver_dir}"
            )
        pkg_dir.mkdir(parents=True, exist_ok=True)
        source_root: Path = spec["source_root"]
        for rel_mod in spec["modules"]:
            dest_mod = pkg_dir / rel_mod
            dest_mod.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source_root / rel_mod, dest_mod)
    return target


def build_official_suite_bundle(
    market_root: str | Path,
    out_dir: str | Path,
    *,
    artifact_ids: Sequence[str] | None = None,
) -> dict[str, Any]:
    """Pack selected official `market/artifacts/ies/` artifacts into an offline cold-start bundle."""
    root = Path(market_root)
    ies_root = root / "artifacts" / "ies"
    if not ies_root.is_dir():
        raise MarketValidationError(f"Official artifacts directory missing: {ies_root}")

    default_ids = OFFICIAL_STAGE_PLUGIN_IDS + OFFICIAL_DEVICE_MODEL_IDS
    selected_ids = tuple(artifact_ids) if artifact_ids is not None else default_ids
    output_root = Path(out_dir)
    output_root.mkdir(parents=True, exist_ok=True)
    for child in output_root.iterdir():
        if child.is_dir() and not child.is_symlink():
            shutil.rmtree(child)
        else:
            child.unlink()

    entries: list[dict[str, Any]] = []

    def _copy_suite_docs_and_media(
        stable_id: str,
        primary_dir: Path,
        *,
        fallback_dir: Path | None = None,
    ) -> tuple[dict[str, str], list[dict[str, Any]]]:
        docs_map, media_paths = collect_dir_docs_and_media(primary_dir, fallback_dir=fallback_dir)
        docs_out: dict[str, str] = {}
        media_out: list[dict[str, Any]] = []
        base_rel = Path("docs") / stable_id
        for key, src_doc in docs_map.items():
            rel_doc = (base_rel / src_doc.name).as_posix()
            dst_doc = output_root / rel_doc
            dst_doc.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src_doc, dst_doc)
            docs_out[key] = rel_doc
        for sub_rel, abs_path, media_type in media_paths:
            rel_media = (base_rel / "assets" / sub_rel).as_posix()
            dst_media = output_root / rel_media
            dst_media.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(abs_path, dst_media)
            media_out.append(
                {
                    "path": f"assets/{sub_rel}",
                    "file": rel_media,
                    "media_type": media_type,
                    "caption": default_media_caption(sub_rel),
                }
            )
        return docs_out, media_out

    for stable_id in selected_ids:
        id_dir = ies_root / stable_id
        if not id_dir.is_dir():
            raise MarketValidationError(f"Official suite artifact not found: {stable_id!r}")
        ver_dirs = sorted(p for p in id_dir.iterdir() if p.is_dir() and not p.name.startswith("."))
        if not ver_dirs:
            raise MarketValidationError(f"Official suite artifact {stable_id!r} has no release dir")
        def _release_sort_key(p: Path) -> tuple[int, tuple[int, ...]]:
            name = p.name
            if name.startswith("r") and name[1:].isdigit():
                return (0, (int(name[1:]),))
            return (1, parse_semver(name))
        ver_dir = max(ver_dirs, key=_release_sort_key)
        meta = load_strict_yaml(ver_dir / "meta.yaml", label=f"{stable_id}/meta.yaml")
        kind = str(meta["kind"])

        if kind == "device_model":
            rev = int(meta["revision"])
            src_yaml = ver_dir / f"{stable_id}.device.yaml"
            validate_device_model_file(src_yaml, allow_user_namespace=False)
            rel_file = f"{stable_id}-r{rev}.device.zip"
            pack_device_package(
                ver_dir,
                device_id=stable_id,
                output_path=output_root / rel_file,
            )
            docs_out, media_out = _copy_suite_docs_and_media(stable_id, ver_dir)
            entry_doc: dict[str, Any] = {
                "id": stable_id,
                "kind": kind,
                "revision": rev,
                "file": rel_file,
            }
            raw_compat = meta.get("compatibility")
            if isinstance(raw_compat, dict) and isinstance(raw_compat.get("pies"), str):
                entry_doc["compatibility"] = {"pies": raw_compat["pies"]}
            if docs_out:
                entry_doc["docs"] = docs_out
            if media_out:
                entry_doc["media"] = media_out
            entries.append(entry_doc)
        else:
            version = str(meta["version"])
            rel_file = f"{stable_id}-{version}.algorithm.zip"
            dest_zip = output_root / rel_file
            with tempfile.TemporaryDirectory(prefix="pies-suite-asm-") as tmp:
                assembled = assemble_official_plugin(
                    ver_dir,
                    Path(tmp) / "plugin",
                    market_root=root,
                )
                validate_plugin_package(
                    assembled,
                    run_tests=False,
                    require_market_fields=True,
                )
                pack_plugin_package(
                    assembled,
                    output_path=dest_zip,
                    run_validate=False,
                    require_market_fields=True,
                )
            docs_out, media_out = _copy_suite_docs_and_media(
                stable_id, ver_dir / "plugin", fallback_dir=ver_dir
            )
            entry_doc = {
                "id": stable_id,
                "kind": kind,
                "version": version,
                "file": rel_file,
            }
            raw_compat = meta.get("compatibility")
            if isinstance(raw_compat, dict) and isinstance(raw_compat.get("pies"), str):
                entry_doc["compatibility"] = {"pies": raw_compat["pies"]}
            if docs_out:
                entry_doc["docs"] = docs_out
            if media_out:
                entry_doc["media"] = media_out
            entries.append(entry_doc)

    manifest: dict[str, Any] = {
        "schema": OFFICIAL_SUITE_MANIFEST_SCHEMA,
        "schema_version": OFFICIAL_SUITE_MANIFEST_VERSION,
        "artifacts": entries,
    }
    write_json_file(output_root / "manifest.json", manifest)
    return manifest


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m pies_market.official_suite",
        description="Build offline official-suite artifact bundle for pIES cold-start.",
    )
    parser.add_argument("--market-root", type=Path, default=Path("."))
    parser.add_argument("--out-dir", type=Path, required=True)
    parser.add_argument("--artifacts", nargs="*", default=None)
    parser.add_argument("--json", action="store_true")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    try:
        manifest = build_official_suite_bundle(
            args.market_root,
            args.out_dir,
            artifact_ids=args.artifacts,
        )
        if args.json:
            print(json.dumps({"ok": True, **manifest}, ensure_ascii=False, indent=2))
        else:
            print(f"BUILT official-suite ({len(manifest['artifacts'])} artifacts) -> {args.out_dir}")
        return 0
    except MarketError as exc:
        if args.json:
            print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False, indent=2))
        else:
            print(f"official_suite build failed: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
