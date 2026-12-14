#!/usr/bin/env python3
"""Convert v119 animation clip layouts in every DataPush pack to the v5.26.1 layout.

v119 stores `AnimationClipExtra.repositionOffsetForward/Left` as floats and splits
`repositionOffsetAngle`; v5.26.1 reads them as int32 (1.0f -> 0x3f800000). The
backport normalized `datapush_dlc_models.txt` only, so the horse animations in
`datapush_dlc_extra.txt` reached devices unconverted (2.6.12 park crashes).

For each pack in `manifest_400` this rewrites any animation `normalize_animation_clip_extra_v3`
changes, repacks it, and republishes `manifest_400` under a new `data_push_id` so
devices download the fixed pack. Packs with nothing to fix are left untouched.

    python tools/normalize_dlc_animations.py [--output-dir assets/fm-0036] [--dry-run]
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_REPO_ROOT))

from sfp_server.cdn.game_tweaks import _read_manifest_meta  # noqa: E402
from sfp_server.cdn.pack import (  # noqa: E402
    build_datapush_pack,
    decompress_fmasz3,
    load_existing_datapush_pack,
    parse_asset_list_bytes,
    verify_pack_file,
)
from sfp_server.cdn.sbin import build_datapush_manifest_sb, normalize_animation_clip_extra_v3  # noqa: E402


def is_animation_clip_file(path: str) -> bool:
    return "/animations/" in path and path.endswith(".sb") and not path.endswith(".channelmap.sb")


def normalize_pack(list_path: Path, out: Path, *, dry_run: bool) -> list[str]:
    """Normalize one pack in place; returns the paths that changed."""
    manifest = parse_asset_list_bytes(list_path.read_bytes(), name=list_path.name)
    if not any(is_animation_clip_file(e.path) for e in manifest.entries):
        return []
    old_bin = out / manifest.pack_filename
    entries: list[tuple[str, bytes]] = []
    changed: list[str] = []
    with old_bin.open("rb") as fh:
        for e in manifest.entries:
            fh.seek(e.pack_offset + 8)
            raw = decompress_fmasz3(fh.read(e.compressed_size))
            if is_animation_clip_file(e.path):
                fixed = normalize_animation_clip_extra_v3(raw)
                if fixed != raw:
                    raw = fixed
                    changed.append(e.path)
            entries.append((e.path, raw))
    if not changed or dry_run:
        return changed
    al, list_txt, pack_bin = build_datapush_pack(list_path.name, entries, compress=True)
    new_bin = out / f"{al.md5.hex()}.bin"
    new_bin.write_bytes(pack_bin)
    errs = verify_pack_file(parse_asset_list_bytes(list_txt, name=list_path.name), new_bin)
    if errs:
        new_bin.unlink()
        raise RuntimeError(f"{list_path.name} failed verification: {errs[:3]}")
    list_path.write_bytes(list_txt)
    if old_bin != new_bin and old_bin.is_file():
        old_bin.unlink()
    return changed


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--output-dir", type=Path, default=_REPO_ROOT / "assets" / "fm-0036")
    ap.add_argument("--data-push-id", type=int, default=0, help="0 = current id + 1")
    ap.add_argument("--dry-run", action="store_true", help="only report what would change")
    args = ap.parse_args()

    out: Path = args.output_dir
    manifest_path = out / "manifest_400"
    cur_id, pack_names = _read_manifest_meta(manifest_path)

    total = 0
    for pname in pack_names:
        changed = normalize_pack(out / pname, out, dry_run=args.dry_run)
        if changed:
            total += len(changed)
            print(f"{pname}: {len(changed)} animation(s) {'need' if args.dry_run else 'converted'}")
            for p in changed:
                print(f"    {p}")
    if not total:
        print("All DLC animations already use the v5.26.1 layout.")
        return 0
    if args.dry_run:
        return 0

    push_id = args.data_push_id or (cur_id + 1)
    asset_lists = [load_existing_datapush_pack(out / pname, out)[0] for pname in pack_names]
    manifest = build_datapush_manifest_sb(asset_lists, data_push_id=push_id)
    tmp = out / ".manifest_400.tmp"
    tmp.write_bytes(manifest)
    tmp.replace(manifest_path)
    print(f"manifest_400: {len(pack_names)} packs, data_push_id {cur_id} -> {push_id}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
