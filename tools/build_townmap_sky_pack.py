#!/usr/bin/env python3
"""Build the town map weather-sky DLC pack and add it to `manifest_400`.

Writes `datapush_dlc_townmap_sky.txt` + `<md5>.bin` into the output dir, then
rewrites `manifest_400` with every pack it already lists plus this one, under a
new `data_push_id` so devices download the change.

Usage:
    python tools/build_townmap_sky_pack.py --ipa-root <SIMS3_UNIVERSAL.app> [--data-push-id N]
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from sfp_server.cdn.converter import decode_sba_to_pil  # noqa: E402
from sfp_server.cdn.game_tweaks import _read_manifest_meta  # noqa: E402
from sfp_server.cdn.pack import (  # noqa: E402
    build_datapush_pack,
    load_existing_datapush_pack,
    parse_asset_list_bytes,
    verify_pack_file,
)
from sfp_server.cdn.sbin import build_datapush_manifest_sb  # noqa: E402
from sfp_server.cdn.townmap_sky import build_townmap_sky_assets  # noqa: E402

PACK_LIST_NAME = "datapush_dlc_townmap_sky.txt"
_DAY_SKY_SBA = "published.texture_astc/textures/95/texture_town_skydome_day.sba"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--ipa-root", type=Path, required=True, help="Extracted 5.26.1 SIMS3_UNIVERSAL.app")
    ap.add_argument(
        "--v119-cache",
        type=Path,
        default=_REPO_ROOT / "assets" / "119.0.286149 (android)" / "cache",
    )
    ap.add_argument("--output-dir", type=Path, default=_REPO_ROOT / "assets" / "fm-0036")
    ap.add_argument("--data-push-id", type=int, default=0, help="0 = current id + 1")
    args = ap.parse_args()

    out: Path = args.output_dir
    manifest_path = out / "manifest_400"
    cur_id, pack_names = _read_manifest_meta(manifest_path)
    push_id = args.data_push_id or (cur_id + 1)

    stock_model = (args.ipa_root / "published" / "models" / "townmap_skydome.m3g").read_bytes()
    day_sky = decode_sba_to_pil((args.v119_cache / _DAY_SKY_SBA).read_bytes())
    assets = build_townmap_sky_assets(stock_model, day_sky)
    print(f"[1/3] Built {len(assets)} sky assets: {[p for p, _ in assets]}")

    old_list = out / PACK_LIST_NAME
    old_bin = None
    if old_list.is_file():
        old_bin = out / parse_asset_list_bytes(old_list.read_bytes(), name=PACK_LIST_NAME).pack_filename
    al, list_txt, pack_bin = build_datapush_pack(PACK_LIST_NAME, assets, compress=True)
    new_bin = out / f"{al.md5.hex()}.bin"
    new_bin.write_bytes(pack_bin)
    old_list.write_bytes(list_txt)
    if old_bin is not None and old_bin != new_bin and old_bin.is_file():
        old_bin.unlink()
    errs = verify_pack_file(parse_asset_list_bytes(list_txt, name=PACK_LIST_NAME), new_bin)
    if errs:
        raise RuntimeError(f"{PACK_LIST_NAME} failed verification: {errs[:3]}")
    print(f"[2/3] Wrote {new_bin.name} ({len(pack_bin)} bytes), verified")

    if PACK_LIST_NAME not in pack_names:
        pack_names = [*pack_names, PACK_LIST_NAME]
    asset_lists = []
    for pname in pack_names:
        lst, _covered = load_existing_datapush_pack(out / pname, out)
        asset_lists.append(lst)
    manifest = build_datapush_manifest_sb(asset_lists, data_push_id=push_id)
    tmp = out / ".manifest_400.tmp"
    tmp.write_bytes(manifest)
    tmp.replace(manifest_path)
    print(f"[3/3] manifest_400: {len(pack_names)} packs, data_push_id {cur_id} -> {push_id}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
