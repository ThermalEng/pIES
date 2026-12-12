"""Deterministic static market index and artifact distribution builder."""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sys
import tempfile
import zipfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pies_market._common import MarketValidationError
from pies_market._contracts import (
    MARKET_INDEX_SCHEMA,
    MARKET_INDEX_VERSION,
    MarketError,
    default_media_caption,
    pack_device_package,
    pack_plugin_package,
    validate_doc_bytes,
    validate_media_entry,
    write_json_file,
)
from pies_market.check_pr import _load_and_check_publishers, scan_and_validate_artifacts
from pies_market.official_suite import assemble_official_plugin, has_official_inject


def _extract_file_from_zip(archive: Path, names: tuple[str, ...], dest: Path) -> bool:
    with zipfile.ZipFile(archive, "r") as zf:
        existing = set(zf.namelist())
        for candidate in names:
            if candidate in existing:
                raw = zf.read(candidate)
                validate_doc_bytes(raw, label=candidate)
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(raw)
                return True
    return False


def _emit_entry_docs_and_media(
    entry: Any,
    *,
    output_root: Path,
    ver_tag: str,
    item: dict[str, Any],
) -> None:
    doc_fields = (
        ("readme_url", entry.readme_path, ("README.md", "readme.md"), "README.md"),
        ("readme_zh_url", entry.readme_zh_path, ("README.zh-CN.md",), "README.zh-CN.md"),
        ("changelog_url", entry.changelog_path, ("CHANGELOG.md",), "CHANGELOG.md"),
        ("changelog_zh_url", entry.changelog_zh_path, ("CHANGELOG.zh-CN.md",), "CHANGELOG.zh-CN.md"),
    )
    for url_key, src_path, zip_candidates, out_suffix in doc_fields:
        rel_doc = f"artifacts/{entry.id}-{ver_tag}.{out_suffix}"
        if src_path is not None and src_path.is_file():
            shutil.copy2(src_path, output_root / rel_doc)
            item[url_key] = rel_doc
        elif entry.kind != "device_model" and entry.source_path.is_file() and _extract_file_from_zip(
            entry.source_path, zip_candidates, output_root / rel_doc
        ):
            item[url_key] = rel_doc

    media_list: list[dict[str, Any]] = []
    if entry.media_paths:
        for sub_rel, abs_path, media_type in entry.media_paths:
            rel_media = f"artifacts/{entry.id}-{ver_tag}.assets/{sub_rel}"
            dest_media = output_root / rel_media
            dest_media.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(abs_path, dest_media)
            media_list.append(
                {
                    "url": rel_media,
                    "media_type": media_type,
                    "caption": default_media_caption(sub_rel),
                }
            )
    elif entry.kind != "device_model" and entry.source_path.is_file():
        with zipfile.ZipFile(entry.source_path, "r") as zf:
            for member in sorted(zf.namelist()):
                if member.startswith("assets/") and not member.endswith("/"):
                    raw = zf.read(member)
                    sub_rel, media_type = validate_media_entry(member, raw)
                    rel_media = f"artifacts/{entry.id}-{ver_tag}.assets/{sub_rel}"
                    dest_media = output_root / rel_media
                    dest_media.parent.mkdir(parents=True, exist_ok=True)
                    dest_media.write_bytes(raw)
                    media_list.append(
                        {
                            "url": rel_media,
                            "media_type": media_type,
                            "caption": default_media_caption(sub_rel),
                        }
                    )
    if media_list:
        item["media"] = media_list


def build_market_index(
    market_root: str | Path,
    out_dir: str | Path,
    *,
    generated_at: str | None = None,
) -> dict[str, Any]:
    """Validate market artifacts, emit deterministic `dist/` packages, `index.json`, and `site/`."""
    root = Path(market_root)
    if not root.is_dir():
        raise MarketValidationError(f"Market root does not exist: {root}")
    publishers_doc = _load_and_check_publishers(root)
    entries = scan_and_validate_artifacts(root, publishers_doc=publishers_doc)

    output_root = Path(out_dir)
    output_root.mkdir(parents=True, exist_ok=True)
    for child in output_root.iterdir():
        if child.is_dir() and not child.is_symlink():
            shutil.rmtree(child)
        else:
            child.unlink()

    site_src = root / "site"
    if site_src.is_dir():
        shutil.copytree(site_src, output_root, dirs_exist_ok=True)

    artifacts_out = output_root / "artifacts"
    artifacts_out.mkdir(parents=True, exist_ok=True)

    active_entries = sorted(
        (entry for entry in entries if not entry.delisted),
        key=lambda e: (e.id, e.kind, e.revision or 0, e.version or ""),
    )

    index_artifacts: list[dict[str, Any]] = []
    publishers_map = publishers_doc.get("publishers") or {}
    for entry in active_entries:
        pub_entry = publishers_map.get(entry.publisher)
        raw_email = pub_entry.get("email") if isinstance(pub_entry, dict) else None
        maintainer_email = (
            raw_email.strip().lower()
            if isinstance(raw_email, str) and raw_email.strip()
            else None
        )
        if entry.kind == "device_model":
            assert entry.revision is not None
            rel_pkg = f"artifacts/{entry.id}-r{entry.revision}.device.zip"
            dest_pkg = output_root / rel_pkg
            packed = pack_device_package(
                entry.artifact_dir,
                device_id=entry.id,
                output_path=dest_pkg,
            )

            item: dict[str, Any] = {
                "id": entry.id,
                "kind": entry.kind,
                "revision": entry.revision,
                "name": dict(entry.name),
                "description": entry.description,
                "publisher": entry.publisher,
                "license": entry.license,
                "compatibility": dict(entry.compatibility),
                "url": rel_pkg,
                "sha256": packed["sha256"],
                "size_bytes": packed["size_bytes"],
            }
            if entry.device_summary is not None:
                item["device_summary"] = dict(entry.device_summary)
            if maintainer_email:
                item["maintainer_email"] = maintainer_email
            _emit_entry_docs_and_media(
                entry,
                output_root=output_root,
                ver_tag=f"r{entry.revision}",
                item=item,
            )
            index_artifacts.append(item)
        else:
            assert entry.version is not None
            rel_pkg = f"artifacts/{entry.id}-{entry.version}.algorithm.zip"
            dest_pkg = output_root / rel_pkg
            if entry.source_path.is_dir():
                if has_official_inject(entry.artifact_dir):
                    with tempfile.TemporaryDirectory(prefix="pies-mkt-pack-") as tmp_pack:
                        assembled = assemble_official_plugin(
                            entry.artifact_dir, Path(tmp_pack) / "plugin", market_root=root
                        )
                        packed = pack_plugin_package(
                            assembled,
                            output_path=dest_pkg,
                            run_validate=False,
                            require_market_fields=True,
                        )
                else:
                    packed = pack_plugin_package(
                        entry.source_path,
                        output_path=dest_pkg,
                        run_validate=False,
                        require_market_fields=True,
                    )
                digest = packed["sha256"]
                size_bytes = packed["size_bytes"]
            else:
                raw_bytes = entry.source_path.read_bytes()
                dest_pkg.write_bytes(raw_bytes)
                digest = hashlib.sha256(raw_bytes).hexdigest()
                size_bytes = len(raw_bytes)

            item = {
                "id": entry.id,
                "kind": entry.kind,
                "version": entry.version,
                "name": dict(entry.name),
                "description": entry.description,
                "publisher": entry.publisher,
                "license": entry.license,
                "compatibility": dict(entry.compatibility),
                "consumes": list(entry.consumes),
                "produces": list(entry.produces),
                "url": rel_pkg,
                "sha256": digest,
                "size_bytes": size_bytes,
            }
            if maintainer_email:
                item["maintainer_email"] = maintainer_email
            _emit_entry_docs_and_media(
                entry,
                output_root=output_root,
                ver_tag=entry.version,
                item=item,
            )
            index_artifacts.append(item)

    timestamp = (
        generated_at
        if generated_at is not None
        else datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    )
    index_payload = {
        "schema": MARKET_INDEX_SCHEMA,
        "schema_version": MARKET_INDEX_VERSION,
        "generated_at": timestamp,
        "artifacts": index_artifacts,
    }
    write_json_file(output_root / "index.json", index_payload)
    return index_payload


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m pies_market.build_index",
        description="Build deterministic static index.json and dist/ artifacts for pIES Market.",
    )
    parser.add_argument("--market-root", type=Path, default=Path("."))
    parser.add_argument("--out-dir", type=Path, default=Path("dist"))
    parser.add_argument("--generated-at", default=None)
    parser.add_argument("--json", action="store_true")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    try:
        index_doc = build_market_index(
            args.market_root,
            args.out_dir,
            generated_at=args.generated_at,
        )
        if args.json:
            print(
                json.dumps(
                    {
                        "ok": True,
                        "out_dir": str(args.out_dir),
                        "generated_at": index_doc["generated_at"],
                        "artifact_count": len(index_doc["artifacts"]),
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
        else:
            print(
                f"BUILT {args.out_dir}/index.json "
                f"(artifacts={len(index_doc['artifacts'])}, generated_at={index_doc['generated_at']})"
            )
        return 0
    except MarketError as exc:
        if args.json:
            print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False, indent=2))
        else:
            print(f"market build failed: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
