"""Buy-mode catalog data for the native (UICollectionView) store in the iOS tweak.

The tweak enumerates which objects the game shows in a category (order, locks and
inventory counts come from the game itself). This module supplies what is easier to
read from the data files than from game memory: each object's English name and its
base prices, keyed by `typeid`.

Source: the live `datapush_dlc_events.txt` pack (objects.sb, objects_economy.sb and the
ENG_US string table), so it always matches what the game has loaded.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import threading
from pathlib import Path
from typing import Any, Callable

from sfp_server.cdn.backport import SbinDoc, english_strings_from_sbin
from sfp_server.cdn.pack import decompress_fmasz3, parse_asset_list_bytes

EVENTS_LIST_NAME = "datapush_dlc_events.txt"
_OBJECTS = "/published/data/objects.sb"
_ECONOMY = "/published/data/objects_economy.sb"
_STRINGS = "/published/strings/ENG_US/sims3_deluxe_ios.sb"
_SURFACES = "/published/data/surfaces.sb"
_SOURCES = {_OBJECTS, _ECONOMY, _STRINGS, _SURFACES}
EXCLUDE_FROM_HOME_STORE_MASK = 1 << 27


def read_pack_entries(list_path: Path, wanted: set[str]) -> dict[str, bytes]:
    """Return the decompressed bytes of the `wanted` paths from one DataPush pack."""
    manifest = parse_asset_list_bytes(list_path.read_bytes(), name=list_path.name)
    pack_path = list_path.parent / manifest.pack_filename
    out: dict[str, bytes] = {}
    with pack_path.open("rb") as fh:
        for entry in manifest.entries:
            if entry.path in wanted:
                fh.seek(entry.pack_offset + 8)
                out[entry.path] = decompress_fmasz3(fh.read(entry.compressed_size))
    return out


def surface_rows(surfaces_sb: bytes) -> list[dict[str, Any]]:
    """Non-abstract rows of surfaces.sb (floors, walls, roofs, pool, guard rails...)."""
    rows = SbinDoc(surfaces_sb).read_inline_array("surfaces")
    return [r for r in rows if r.get("surfaceid") and not r.get("abstract")]


def build_buy_catalog(
    objects_sb: bytes, economy_sb: bytes, strings_sb: bytes, surfaces_sb: bytes | None = None
) -> dict[str, Any]:
    """Build `{"items": {id: {...}}, "categories": [...]}` for store objects and build-mode surfaces.

    Objects are keyed by `typeid`, surfaces by `surfaceid` (the id prefixes do not overlap).
    """
    strings = english_strings_from_sbin(strings_sb)
    eco = {r["objectid"]: r for r in SbinDoc(economy_sb).read_inline_array("objects_economy")}

    doc = SbinDoc(objects_sb)
    si = doc.struct_idx_by_name["ObjectType"]
    arr_oid, _ = doc.find_root_array_oid("object_types")
    items: dict[str, dict[str, Any]] = {}
    for oid in doc.read_obj_ref_array_oids(arr_oid):
        off, _ot, _nxt = doc.obj_bounds(oid)
        r = doc.read_fields_at(si, off + 2)
        tid = r["typeid"]
        if not tid or r["abstract"] or (r["flags"] & EXCLUDE_FROM_HOME_STORE_MASK):
            continue
        if not (r["buy_category"] or r["buy_category_ext"]):
            continue
        e = eco.get(tid, {})
        key = r["description"]
        item: dict[str, Any] = {"n": strings.get(key) or key or tid}
        for src, dst in (("simoleons", "s"), ("lp", "lp"), ("sp", "sp"), ("unlock_level", "lvl")):
            v = int(e.get(src, 0) or 0)
            if v:
                item[dst] = v
        items[tid] = item

    for r in surface_rows(surfaces_sb) if surfaces_sb else []:
        sid = r["surfaceid"]
        if sid in items:
            continue
        key = r.get("description") or ""
        item = {"n": strings.get(key) or key or sid, "st": int(r.get("type") or 0)}
        for src, dst in (("buy_price_simoleons", "s"), ("buy_price_lsp", "lp"), ("unlock_level", "lvl")):
            v = int(r.get(src, 0) or 0)
            if v:
                item[dst] = v
        items[sid] = item

    enum = doc.enums.get("BuyCategory") or []
    return {
        "version": 1,
        "categories": [{"bit": i, "name": n} for i, n in enumerate(enum)],
        "items": items,
    }


class BuyCatalogCache:
    """Builds the catalog once per DataPush pack revision; serves gzip bytes + ETag."""

    def __init__(self, cdn_dir: Path, icon_ids: Callable[[], set[str]] | None = None) -> None:
        self._list_path = cdn_dir / EVENTS_LIST_NAME
        self._icon_ids = icon_ids
        self._lock = threading.Lock()
        self._key: tuple[int, int] | None = None
        self._gz = b""
        self._etag = ""
        self._count = 0

    def get(self) -> tuple[bytes, str, int]:
        st = self._list_path.stat()
        key = (st.st_mtime_ns, st.st_size)
        with self._lock:
            if key != self._key:
                raw = read_pack_entries(self._list_path, _SOURCES)
                missing = {_OBJECTS, _ECONOMY, _STRINGS} - raw.keys()
                if missing:
                    raise FileNotFoundError(f"buy catalog sources missing from pack: {sorted(missing)}")
                cat = build_buy_catalog(raw[_OBJECTS], raw[_ECONOMY], raw[_STRINGS], raw.get(_SURFACES))
                # Objects the game shows a prebuilt icon for: the tweak fetches /private/buy-thumb.
                for tid in self._icon_ids() if self._icon_ids else ():
                    if tid in cat["items"]:
                        cat["items"][tid]["ic"] = 1
                body = json.dumps(cat, separators=(",", ":"), ensure_ascii=False).encode()
                self._gz = gzip.compress(body, compresslevel=9, mtime=0)
                self._etag = '"' + hashlib.sha1(body).hexdigest()[:16] + '"'
                self._count = len(cat["items"])
                self._key = key
            return self._gz, self._etag, self._count
