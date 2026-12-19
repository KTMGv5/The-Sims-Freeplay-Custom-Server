#!/usr/bin/env python3
"""Replace placeholder files in the pushed DLC packs with EA's originals.

`convert_dlc_assets.py` fills files the newer game no longer has with stand-ins
(silent songs, empty models, blank textures). The original v5.26.1 packs contain the
real files. This finds the stand-ins in the `datapush_dlc_extra*` packs, swaps in the
originals and writes the rebuilt packs plus `manifest_400` (next `data_push_id`) to a
staging folder. The live folder is only read.

    python tools/restore_original_assets.py --asset-lists-dir <app>/dist/assets --staging-dir <dir> \
        --lzham-lib <libunlz.so>    # built from tools/lzham_shim.cpp
"""

from __future__ import annotations

import argparse
import ctypes
import hashlib
import struct
import sys
import zlib
from collections import Counter
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_REPO_ROOT))

from sfp_server.cdn.game_tweaks import _read_manifest_meta  # noqa: E402
from sfp_server.cdn.pack import (  # noqa: E402
    AssetListEntry,
    build_datapush_pack,
    decompress_fmasz3,
    load_existing_datapush_pack,
    parse_asset_list_bytes,
    parse_asset_list_file,
    verify_pack_file,
)
from sfp_server.cdn.sbin import build_datapush_manifest_sb  # noqa: E402

# `FMASZ4` + u32 dictionary size (log2) + u32 adler32 + LZHAM 1.x stream.
LZHAM_MAGIC = b"FMASZ4"
LZHAM_SUCCESS = 3
_lzham: ctypes.CDLL | None = None
EXTRA_PACKS = ("datapush_dlc_extra.txt", "datapush_dlc_extra_sku_texture_pvrtc.txt")


def decompress_fmasz4(payload: bytes, size: int) -> bytes:
    if _lzham is None:
        raise RuntimeError("this file needs --lzham-lib")
    dict_log2, adler = struct.unpack_from("<II", payload, 6)
    buf = ctypes.create_string_buffer(size + 64)
    n, got = ctypes.c_size_t(size + 64), ctypes.c_uint()
    data = payload[14:]
    status = _lzham.unlz(data, len(data), buf, ctypes.byref(n), dict_log2, ctypes.byref(got))
    raw = buf.raw[: n.value]
    if status != LZHAM_SUCCESS or zlib.adler32(raw) != adler:
        raise RuntimeError(f"LZHAM decoding failed (status {status})")
    return raw


def read_payload(pack: Path, e: AssetListEntry) -> bytes:
    with pack.open("rb") as fh:
        fh.seek(e.pack_offset + 8)
        payload = fh.read(e.compressed_size)
    if hashlib.md5(payload).hexdigest() != e.md5_hex:
        raise RuntimeError(f"{pack.name}: {e.path} does not match its checksum")
    if payload.startswith(LZHAM_MAGIC):
        raw = decompress_fmasz4(payload, e.uncompressed_size)
    else:
        raw = decompress_fmasz3(payload)
    if len(raw) != e.uncompressed_size:
        raise RuntimeError(f"{pack.name}: {e.path} unpacked to {len(raw)}, expected {e.uncompressed_size}")
    return raw


def is_readable(pack: Path, e: AssetListEntry) -> bool:
    if _lzham is not None:
        return True
    with pack.open("rb") as fh:
        fh.seek(e.pack_offset + 8)
        return fh.read(len(LZHAM_MAGIC)) != LZHAM_MAGIC


def load_stock_index(lists_dir: Path, live: Path) -> dict[str, tuple[Path, AssetListEntry]]:
    index: dict[str, tuple[Path, AssetListEntry]] = {}
    for lp in sorted(lists_dir.glob("asset_list_dlc*.txt")):
        m = parse_asset_list_file(lp)
        if (live / m.pack_filename).is_file():
            for e in m.entries:
                index[e.path] = (live / m.pack_filename, e)
    return index


def is_placeholder(e: AssetListEntry, stock: AssetListEntry, copies: int) -> bool:
    """A stand-in is far smaller than the original, or one file reused for several paths."""
    return e.uncompressed_size * 4 < stock.uncompressed_size or copies > 2


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--asset-lists-dir", type=Path, required=True)
    ap.add_argument("--live-dir", type=Path, default=_REPO_ROOT / "assets" / "fm-0036")
    ap.add_argument("--staging-dir", type=Path, required=True)
    ap.add_argument("--lzham-lib", type=Path, help="decoder for LZHAM originals; without it they stay placeholders")
    args = ap.parse_args()
    if args.lzham_lib:
        global _lzham
        _lzham = ctypes.CDLL(str(args.lzham_lib.resolve()))
        _lzham.unlz.argtypes = [
            ctypes.c_char_p, ctypes.c_size_t, ctypes.c_char_p,
            ctypes.POINTER(ctypes.c_size_t), ctypes.c_uint, ctypes.POINTER(ctypes.c_uint),
        ]
    live, out = args.live_dir, args.staging_dir
    if out.resolve() == live.resolve():
        ap.error("the staging folder must not be the live folder")
    out.mkdir(parents=True, exist_ok=True)

    stock = load_stock_index(args.asset_lists_dir, live)
    cur_id, pack_names = _read_manifest_meta(live / "manifest_400")
    lists = {n: parse_asset_list_file(live / n) for n in pack_names}
    copies = Counter(e.md5_hex for m in lists.values() for e in m.entries)

    rebuilt = {}
    for name in EXTRA_PACKS:
        m = lists[name]
        entries: list[tuple[str, bytes]] = []
        swapped, skipped = [], []
        for e in m.entries:
            hit = stock.get(e.path)
            wanted = hit is not None and is_placeholder(e, hit[1], copies[e.md5_hex])
            if wanted and not is_readable(*hit):
                skipped.append(e.path)
                wanted = False
            if wanted:
                entries.append((e.path, read_payload(*hit)))
                swapped.append(e.path)
            else:
                entries.append((e.path, read_payload(live / m.pack_filename, e)))
        for p in skipped:
            print(f"    still a placeholder (LZHAM original): {p}")
        if not swapped:
            continue
        al, list_txt, pack_bin = build_datapush_pack(name, entries, compress=True)
        pack = out / f"{al.md5.hex()}.bin"
        pack.write_bytes(pack_bin)
        (out / name).write_bytes(list_txt)
        errs = verify_pack_file(parse_asset_list_bytes(list_txt, name=name), pack)
        if errs:
            raise RuntimeError(f"{name} failed verification: {errs[:3]}")
        rebuilt[name] = al
        print(f"{name}: {len(swapped)} of {len(entries)} files replaced, {len(pack_bin) / 1e6:.1f} MB -> {pack.name}")
        for p in swapped:
            print(f"    {p}")
    if not rebuilt:
        print("Nothing replaced.")
        return 0

    asset_lists = [rebuilt.get(n) or load_existing_datapush_pack(live / n, live)[0] for n in pack_names]
    (out / "manifest_400").write_bytes(build_datapush_manifest_sb(asset_lists, data_push_id=cur_id + 1))
    print(f"manifest_400: {len(pack_names)} packs, data_push_id {cur_id} -> {cur_id + 1} (staged only)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
