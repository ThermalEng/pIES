"""One-way deterministic exporter from pIES `market/artifacts/ies/` to standalone `pIES-Market`.

Zero bidirectional sync: `pIES/market/artifacts/ies/` is the sole authoritative source.
Exported official plugin directories are materialized with any declared `_ies_shared/`
modules baked in (and without `official_inject.yaml`) so the standalone `pIES-Market`
repository stays 100% self-contained and preserves all community publishers untouched.
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
import tempfile
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from pies_market._common import MarketValidationError, load_strict_yaml
from pies_market._contracts import MarketError
from pies_market.build_index import build_market_index
from pies_market.check_pr import check_market_pr
from pies_market.official_suite import OFFICIAL_INJECT_FILENAME, assemble_official_plugin


def export_official_artifacts(
    market_root: str | Path,
    target_dir: str | Path,
    *,
    artifact_ids: Sequence[str] | None = None,
    verify: bool = False,
    docker_selftest: bool = False,
    docker_image: str | None = None,
) -> dict[str, Any]:
    """Export official `artifacts/ies/*` one-way into a standalone `pIES-Market` checkout."""
    src_market = Path(market_root)
    src_ies = src_market / "artifacts" / "ies"
    if not src_ies.is_dir():
        raise MarketValidationError(f"Source official artifacts directory missing: {src_ies}")

    dst_market = Path(target_dir)
    dst_ies = dst_market / "artifacts" / "ies"
    dst_ies.mkdir(parents=True, exist_ok=True)

    # Ensure standalone checkout has a minimal publishers.yaml if initializing a fresh target.
    dst_publishers = dst_market / "publishers.yaml"
    if not dst_publishers.is_file():
        src_publishers = src_market / "publishers.yaml"
        if src_publishers.is_file():
            shutil.copy2(src_publishers, dst_publishers)

    if artifact_ids is not None:
        id_dirs = [src_ies / item for item in artifact_ids]
        for id_dir in id_dirs:
            if not id_dir.is_dir():
                raise MarketValidationError(f"Requested official artifact not found: {id_dir.name!r}")
    else:
        id_dirs = sorted(p for p in src_ies.iterdir() if p.is_dir() and not p.name.startswith("."))

    def _snapshot_tree(root_dir: Path) -> dict[str, bytes]:
        files: dict[str, bytes] = {}
        for fp in sorted(root_dir.rglob("*")):
            if fp.is_symlink():
                raise MarketValidationError(f"Symlink forbidden in official artifact directory: {fp}")
            if fp.is_file():
                files[fp.relative_to(root_dir).as_posix()] = fp.read_bytes()
        return files

    def _is_delist_only_tree_change(
        stage_root: Path,
        dst_root: Path,
        stage_snap: dict[str, bytes],
        dst_snap: dict[str, bytes],
    ) -> bool:
        if set(stage_snap.keys()) != set(dst_snap.keys()) or "meta.yaml" not in stage_snap:
            return False
        if any(
            stage_snap[rel] != dst_snap[rel]
            for rel in stage_snap
            if rel != "meta.yaml"
        ):
            return False
        try:
            dst_meta = load_strict_yaml(dst_root / "meta.yaml", label=f"{dst_root}/meta.yaml")
            stage_meta = load_strict_yaml(stage_root / "meta.yaml", label=f"{stage_root}/meta.yaml")
        except MarketError:
            return False
        dst_rest = {k: v for k, v in dst_meta.items() if k != "delisted"}
        stage_rest = {k: v for k, v in stage_meta.items() if k != "delisted"}
        return (
            dst_rest == stage_rest
            and dst_meta.get("delisted") is not True
            and stage_meta.get("delisted") is True
        )

    exported: list[dict[str, Any]] = []
    unchanged_count = 0
    for id_dir in id_dirs:
        art_id = id_dir.name
        dst_id_dir = dst_ies / art_id
        dst_id_dir.mkdir(parents=True, exist_ok=True)

        ver_dirs = sorted(p for p in id_dir.iterdir() if p.is_dir() and not p.name.startswith("."))
        if not ver_dirs:
            raise MarketValidationError(f"Empty official artifact directory: {id_dir}")

        for ver_dir in ver_dirs:
            meta_path = ver_dir / "meta.yaml"
            meta = load_strict_yaml(meta_path, label=f"{art_id}/{ver_dir.name}/meta.yaml")
            kind = str(meta["kind"])
            dst_ver_dir = dst_id_dir / ver_dir.name

            with tempfile.TemporaryDirectory(prefix="pies-official-stage-") as stage_tmp:
                stage_dir = Path(stage_tmp) / ver_dir.name
                stage_dir.mkdir(parents=True, exist_ok=True)

                shutil.copy2(meta_path, stage_dir / "meta.yaml")
                for doc_name in ("README.md", "README.zh-CN.md", "CHANGELOG.md", "CHANGELOG.zh-CN.md"):
                    if (ver_dir / doc_name).is_file():
                        shutil.copy2(ver_dir / doc_name, stage_dir / doc_name)
                if (ver_dir / "assets").is_dir():
                    shutil.copytree(ver_dir / "assets", stage_dir / "assets", dirs_exist_ok=True)

                if kind == "device_model":
                    dev_yaml = ver_dir / f"{art_id}.device.yaml"
                    if not dev_yaml.is_file():
                        raise MarketValidationError(f"Missing device YAML: {dev_yaml}")
                    shutil.copy2(dev_yaml, stage_dir / dev_yaml.name)
                    if (ver_dir / "data").is_dir():
                        shutil.copytree(ver_dir / "data", stage_dir / "data", dirs_exist_ok=True)
                    entry_rec: dict[str, Any] = {
                        "id": art_id,
                        "kind": kind,
                        "revision": int(meta["revision"]),
                        "injected": False,
                    }
                else:
                    injected = (ver_dir / OFFICIAL_INJECT_FILENAME).is_file()
                    assemble_official_plugin(
                        ver_dir,
                        stage_dir / "plugin",
                        market_root=src_market,
                    )
                    entry_rec = {
                        "id": art_id,
                        "kind": kind,
                        "version": str(meta["version"]),
                        "injected": injected,
                    }

                if dst_ver_dir.exists():
                    if not dst_ver_dir.is_dir():
                        raise MarketValidationError(
                            f"Published official artifact path {art_id}/{ver_dir.name} already exists "
                            "as a non-directory and is immutable"
                        )
                    stage_snap = _snapshot_tree(stage_dir)
                    dst_snap = _snapshot_tree(dst_ver_dir)
                    if stage_snap != dst_snap:
                        if _is_delist_only_tree_change(stage_dir, dst_ver_dir, stage_snap, dst_snap):
                            shutil.copy2(stage_dir / "meta.yaml", dst_ver_dir / "meta.yaml")
                            entry_rec["unchanged"] = False
                            entry_rec["delisted_updated"] = True
                        else:
                            raise MarketValidationError(
                                f"Published official artifact version {art_id}/{ver_dir.name} already exists "
                                "with different content and is immutable; bump revision/version instead"
                            )
                    else:
                        entry_rec["unchanged"] = True
                        unchanged_count += 1
                else:
                    shutil.copytree(stage_dir, dst_ver_dir)
                    entry_rec["unchanged"] = False

                exported.append(entry_rec)

    result: dict[str, Any] = {
        "ok": True,
        "target_dir": str(dst_market),
        "exported_count": len(exported),
        "unchanged_count": unchanged_count,
        "exported": exported,
    }

    if verify:
        check_summary = check_market_pr(
            dst_market,
            docker_selftest=docker_selftest,
            docker_image=docker_image,
        )
        with tempfile.TemporaryDirectory(prefix="pies-export-dist-") as tmp_dist:
            index_doc = build_market_index(dst_market, tmp_dist)
            result["verification"] = {
                "check_pr": check_summary,
                "index_artifact_count": len(index_doc["artifacts"]),
            }

    return result


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m pies_market.export_official",
        description="Unidirectionally export pIES official artifacts into standalone pIES-Market.",
    )
    parser.add_argument("--market-root", type=Path, default=Path("."))
    parser.add_argument("--target-dir", type=Path, required=True)
    parser.add_argument("--artifacts", nargs="*", default=None)
    parser.add_argument("--verify", action="store_true")
    parser.add_argument("--docker-selftest", action="store_true")
    parser.add_argument("--docker-image", default=None)
    parser.add_argument("--json", action="store_true")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    try:
        summary = export_official_artifacts(
            args.market_root,
            args.target_dir,
            artifact_ids=args.artifacts,
            verify=args.verify or args.docker_selftest,
            docker_selftest=args.docker_selftest,
            docker_image=args.docker_image,
        )
        if args.json:
            print(json.dumps(summary, ensure_ascii=False, indent=2, sort_keys=True))
        else:
            print(
                f"EXPORTED {summary['exported_count']} official artifacts -> {summary['target_dir']}"
            )
        return 0
    except MarketError as exc:
        if args.json:
            print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False, indent=2))
        else:
            print(f"official export failed: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
