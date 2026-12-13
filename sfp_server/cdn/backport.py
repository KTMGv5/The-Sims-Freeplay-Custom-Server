"""Clean-room v119.0.286149 -> v5.26.1 iOS content backport engine.

Reads Firemonkeys `SBIN v4` game databases, `IM4M3G` models, `.sba` ASTC textures,
and English localization strings from a modern v119 asset cache, filters to items
100% compatible with v5.26.1 (`supertype` anchored in native IPA v5.26.1, no v119-only
components/extras/actions, all meshes and textures resolvable on disk), remaps enum
bitmasks by member name, and appends them cleanly into `SBIN v3` databases with strict
ARMv7 alignment and FNV-1 chunk CRCs.
"""

from __future__ import annotations

import re
import struct
import zlib
from collections import Counter
from pathlib import Path
from typing import Any

from sfp_server.cdn.sbin import _OT1_FIELD_SIZES, parse_sbin_chunks, serialize_sbin

_M3G_MAGIC = (b"\xabIM4M3G\xbb\r\n\x1a\n", b"\xabIM3M3G\xbb\r\n\x1a\n")
_TEX_REF_RE = re.compile(rb"[A-Za-z0-9_./-]{3,}\.(?:m3g|sba)")

MAX_U16_STRINGS = 65000

_OBJECT_CATEGORY_PRIORITY: tuple[str, ...] = (
    "Living",
    "Bedroom",
    "Dining",
    "Kitchen",
    "Bathroom",
    "Lighting",
    "Decorations",
    "OutdoorFurniture",
    "OutdoorDecorations",
    "OutdoorGarden",
    "Electronics",
    "Window",
    "Door",
    "ChildInfant",
    "ChildToddler",
    "ChildTween",
    "ChildTeen",
    "Stairs",
    "Benchtop",
    "Pool",
    "PetsBuildMode",
)

SAFE_STRIP_V119_EXTRA_KEYS: frozenset[str] = frozenset(
    {
        "texture_overrides",
        "ignore_overriding_appearances",
        "shared_anim_file",
        "height",
        "preserve_anim_offsets",
        "position",
        "use_fluff_nodes",
        "always_show_star_rating",
        "particle_fx_scale",
        "toothbrush_placeable",
        "ignore_busy_sim_on_tile",
        "use_occupied_interest_point_tile_check",
        "context_menu_selection_sounds",
        "door_opening_offset",
        "door_opening_size",
        "prevent_sim_stacking",
        "ghost_tiles",
        "use_reverse_ip_facing_for_chair_reposition",
        "blocked_eating_tiles",
        "thumbnail_custom_nodes",
        "no_footprint_tiles",
        "required_chair_type",
        "ignore_ambient_tint_while_on",
        "allow_actions_through_doorway",
        "inherit_interest_point_groups",
        "soundID",
        "show_alert_badging_when_new",
        "nighttime_animations",
        "is_stackable",
        "can_be_placed_under_roof",
        "allow_placement_on_wall",
        "allow_placement_on_balcony",
        "allow_placement_on_patio",
        "allow_placement_on_roof",
        "disable_wall_cutaway",
        "use_wall_cutaway",
        "light_color",
        "light_intensity",
        "emissive_color",
    }
)

_SURFACE_TYPE_PRIORITY: tuple[str, ...] = (
    "WallInterior",
    "Floor",
    "WallExterior",
    "PatioPaving",
    "Roof",
    "PoolInterior",
    "PoolPaving",
    "GuardRail",
)


class SbinDoc:
    """Parsed read-only view of an `SBIN` v3 or v4 binary."""

    def __init__(self, raw: bytes) -> None:
        self.version, chunks = parse_sbin_chunks(raw)
        ch = {c.tag: c.payload for c in chunks}
        for req in (b"OHDR", b"DATA", b"CHDR", b"CDAT"):
            if req not in ch:
                raise ValueError(f"Missing required SBIN chunk {req!r}")
        self.chunks = chunks
        self.chunk_map = ch
        self.strs: list[str] = [
            ch[b"CDAT"][o : o + ln].decode("utf-8", errors="replace")
            for o, ln in struct.iter_unpack("<II", ch[b"CHDR"])
        ]
        self.str_to_idx: dict[str, int] = {s: i for i, s in enumerate(self.strs)}
        self.ohdr: list[int] = [
            val for (val,) in struct.iter_unpack("<I", ch[b"OHDR"])
        ]
        self.data: bytes = ch[b"DATA"]

        stru = ch.get(b"STRU", b"")
        fiel = ch.get(b"FIEL", b"")
        self.structs: list[tuple[str, list[tuple[str, int, int, int]]]] = []
        for i in range(0, len(stru), 6):
            ni, fs, fc = struct.unpack_from("<HHH", stru, i)
            flds = []
            for j in range(fs, fs + fc):
                fni, ft, fo, fe = struct.unpack_from("<HHHH", fiel, j * 8)
                flds.append((self.strs[fni], ft, fo, fe))
            self.structs.append((self.strs[ni], flds))
        self.struct_idx_by_name: dict[str, int] = {
            name: idx for idx, (name, _) in enumerate(self.structs)
        }

        self.enums: dict[str, list[str]] = {}
        self.enum_name_to_idx: dict[str, dict[str, int]] = {}
        for ni, oid in struct.iter_unpack("<II", ch.get(b"ENUM", b"")):
            ename = self.strs[ni]
            off = self.ohdr[oid] >> 3
            _et, cnt = struct.unpack_from("<II", self.data, off)
            vals = [
                self.strs[idx]
                for idx in struct.unpack_from(f"<{cnt}H", self.data, off + 8)
            ]
            self.enums[ename] = vals
            self.enum_name_to_idx[ename] = {v: i for i, v in enumerate(vals)}

    def obj_bounds(self, oid: int) -> tuple[int, int, int]:
        """Return `(offset, obj_type, next_offset)` for `oid`."""
        h = self.ohdr[oid]
        off = h >> 3
        ot = h & 7
        nxt = (self.ohdr[oid + 1] >> 3) if oid + 1 < len(self.ohdr) else len(self.data)
        return off, ot, nxt

    def read_ot1_table(self, oid: int, *, strict: bool = False) -> list[tuple[str, int, int, Any]]:
        """Read an `ot == 1` dynamic dictionary as `(key, ftype, fextra, value)` entries."""
        off, ot, nxt = self.obj_bounds(oid)
        if ot != 1 or off + 4 > nxt:
            raise ValueError(f"Object {oid} is not a valid ot==1 table (ot={ot})")
        fc, _osz = struct.unpack_from("<HH", self.data, off)
        pos = 4
        entries: list[tuple[str, int, int, Any]] = []
        obj_len = nxt - off
        for _ in range(fc):
            if pos + 8 > obj_len:
                if strict:
                    raise ValueError(f"Truncated ot==1 field header in object {oid} at pos={pos}")
                break
            k_idx, ftype, voff, fextra = struct.unpack_from("<HHHH", self.data, off + pos)
            val_size = _OT1_FIELD_SIZES.get(ftype, 0)
            if val_size == 0 or voff < pos + 8 or off + voff + val_size > nxt:
                if strict:
                    raise ValueError(
                        f"Unsupported or out-of-bounds ot==1 field ftype=0x{ftype:02x} in object {oid}"
                    )
                break
            key = self.strs[k_idx] if k_idx < len(self.strs) else ""
            val_abs = off + voff
            if ftype in (0x0D, 0x14, 0x15):
                idx = struct.unpack_from("<H", self.data, val_abs)[0]
                val: Any = self.strs[idx] if idx < len(self.strs) else ""
            elif ftype in (0x01, 0x09):
                val = self.data[val_abs]
            elif ftype in (0x03, 0x04):
                val = struct.unpack_from("<H", self.data, val_abs)[0]
            elif ftype == 0x0A:
                val = struct.unpack_from("<f", self.data, val_abs)[0]
            elif ftype == 0x05:
                val = struct.unpack_from("<i", self.data, val_abs)[0]
            elif ftype == 0x0B:
                val = struct.unpack_from("<q", self.data, val_abs)[0]
            else:
                val = struct.unpack_from("<I", self.data, val_abs)[0]
            entries.append((key, ftype, fextra, val))
            pos = (voff + val_size + 1) & ~1
        return entries

    def find_root_array_oid(self, key_name: str) -> tuple[int, int]:
        """Return `(array_oid, voff_in_obj0)` for `key_name` inside root table `obj[0]`."""
        off, ot, nxt = self.obj_bounds(0)
        if ot != 1:
            raise ValueError("Root obj[0] is not a dynamic table")
        fc, _osz = struct.unpack_from("<HH", self.data, off)
        pos = 4
        obj_len = nxt - off
        for _ in range(fc):
            if pos + 8 > obj_len:
                break
            k_idx, ftype, voff, _fe = struct.unpack_from("<HHHH", self.data, off + pos)
            val_size = _OT1_FIELD_SIZES.get(ftype, 0)
            if val_size == 0 or voff + val_size > obj_len:
                break
            key = self.strs[k_idx] if k_idx < len(self.strs) else ""
            if key == key_name:
                return struct.unpack_from("<I", self.data, off + voff)[0], voff
            pos = (voff + val_size + 1) & ~1
        raise KeyError(f"Root array key {key_name!r} not found in obj[0]")

    def read_struct_at(self, off: int) -> tuple[str, dict[str, Any]]:
        """Read an `ot == 0` struct starting at `off` (`u16 struct_idx` + fields)."""
        si = struct.unpack_from("<H", self.data, off)[0]
        return self.structs[si][0], self.read_fields_at(si, off + 2)

    def read_fields_at(self, struct_idx: int, base: int) -> dict[str, Any]:
        """Decode struct fields of `structs[struct_idx]` whose payload starts at `base`."""
        _sname, flds = self.structs[struct_idx]
        rec: dict[str, Any] = {}
        for fn, ft, fo, _fe in flds:
            pos = base + fo
            if ft in (0x0D, 0x14, 0x15):
                idx = struct.unpack_from("<H", self.data, pos)[0]
                rec[fn] = self.strs[idx] if idx < len(self.strs) else ""
            elif ft in (0x03, 0x04):
                rec[fn] = struct.unpack_from("<H", self.data, pos)[0]
            elif ft in (0x01, 0x09):
                rec[fn] = self.data[pos]
            elif ft == 0x0A:
                rec[fn] = struct.unpack_from("<f", self.data, pos)[0]
            elif ft == 0x05:
                rec[fn] = struct.unpack_from("<i", self.data, pos)[0]
            elif ft == 0x0B:
                rec[fn] = struct.unpack_from("<q", self.data, pos)[0]
            elif ft in (0x0F, 0x11, 0x12, 0x13, 0x16):
                rec[fn] = struct.unpack_from("<I", self.data, pos)[0]
        return rec

    def read_inline_array(self, root_key: str) -> list[dict[str, Any]]:
        """Read a typed inline struct array referenced by `root_key` in `obj[0]`."""
        arr_oid, _voff = self.find_root_array_oid(root_key)
        off, ot, nxt = self.obj_bounds(arr_oid)
        if ot != 2:
            raise ValueError(f"Expected array for {root_key!r}, got ot={ot}")
        et, cnt = struct.unpack_from("<II", self.data, off)
        if (et & 0xFFFF) != 0x0010:
            raise ValueError(f"Expected inline struct array for {root_key!r}, got et=0x{et:x}")
        if cnt == 0:
            return []
        si = et >> 16
        stride = (nxt - (off + 8)) // cnt
        return [self.read_fields_at(si, off + 8 + i * stride) for i in range(cnt)]

    def read_obj_ref_array_oids(self, oid: int) -> list[int]:
        """Read element OIDs of an `ot == 2` object/struct/table reference array."""
        off, ot, nxt = self.obj_bounds(oid)
        if ot != 2 or off + 8 > nxt:
            return []
        et, cnt = struct.unpack_from("<II", self.data, off)
        if (et & 0xFFFF) not in (0x000F, 0x0011):
            return []
        if off + 8 + cnt * 4 > nxt:
            return []
        return list(struct.unpack_from(f"<{cnt}I", self.data, off + 8))

    def read_string_index_array(self, oid: int) -> list[str]:
        """Read string list of an `ot == 2` string array (`0x000d`/`0x0014`)."""
        off, ot, nxt = self.obj_bounds(oid)
        if ot != 2 or off + 8 > nxt:
            return []
        et, cnt = struct.unpack_from("<II", self.data, off)
        if (et & 0xFFFF) not in (0x000D, 0x0014) or off + 8 + cnt * 2 > nxt:
            return []
        return [
            self.strs[idx] if idx < len(self.strs) else ""
            for idx in struct.unpack_from(f"<{cnt}H", self.data, off + 8)
        ]


def _struct_stride(doc: SbinDoc, struct_idx: int) -> tuple[int, int]:
    """Return `(max_end, stride)` for an inline struct array element of `structs[struct_idx]`.

    `stride` is the 4-byte aligned element size; `max_end` is the last byte actually
    covered by a field (the final element in DATA may omit trailing alignment padding).
    """
    flds = doc.structs[struct_idx][1]
    if not flds:
        return 0, 0
    max_end = max(fo + _OT1_FIELD_SIZES.get(ft, 4) for _fn, ft, fo, _fe in flds)
    return max_end, (max_end + 3) & ~3


def _collect_inline_struct_field(doc: SbinDoc, struct_name: str, field: str) -> set[str]:
    """Collect every value of `struct_name.field` across all inline struct arrays in `doc`."""
    out: set[str] = set()
    si = doc.struct_idx_by_name.get(struct_name)
    if si is None or field not in {fn for fn, _ft, _fo, _fe in doc.structs[si][1]}:
        return out
    max_end, stride = _struct_stride(doc, si)
    if stride == 0:
        return out
    for oid in range(len(doc.ohdr)):
        off, ot, nxt = doc.obj_bounds(oid)
        if ot != 2 or off + 8 > nxt:
            continue
        et, cnt = struct.unpack_from("<II", doc.data, off)
        if (et & 0xFFFF) != 0x0010 or (et >> 16) != si:
            continue
        for i in range(cnt):
            base = off + 8 + i * stride
            if base + max_end > nxt:
                break
            out.add(str(doc.read_fields_at(si, base).get(field, "")))
    return out


# InterestPoint fields written by `merge_objects_v3` (v5.26.1 layout, 24-byte stride).
_IP_REQUIRED_FIELDS = frozenset(
    {"x", "y", "floor", "facing", "posture_direction", "type", "actor", "extra"}
)


def remap_enum_bitmask(
    mask: int,
    src_names: list[str],
    dst_name_to_idx: dict[str, int],
) -> int:
    """Remap an enum bitmask bit-by-bit by symbolic member name from `src` to `dst`."""
    if not mask:
        return 0
    out = 0
    for bit_idx, name in enumerate(src_names):
        if mask & (1 << bit_idx):
            dst_bit = dst_name_to_idx.get(name)
            if dst_bit is not None:
                out |= 1 << dst_bit
    return out


def extract_m3g_texture_refs(m3g_bytes: bytes) -> list[str]:
    """Return unique texture basenames (`*.m3g` / `*.sba`) referenced inside an M3G file."""
    if not m3g_bytes.startswith(_M3G_MAGIC):
        return []
    pos = 12
    refs: list[str] = []
    seen: set[str] = set()
    while pos + 9 <= len(m3g_bytes):
        comp, tot_sz, _uncomp_sz = struct.unpack_from("<BII", m3g_bytes, pos)
        if tot_sz < 13 or pos + tot_sz > len(m3g_bytes):
            break
        section = m3g_bytes[pos + 9 : pos + tot_sz - 4]
        if comp == 1:
            try:
                section = zlib.decompress(section)
            except zlib.error:
                pos += tot_sz
                continue
        for match in _TEX_REF_RE.findall(section):
            bname = match.decode("ascii", errors="ignore").rsplit("/", 1)[-1]
            low = bname.lower()
            if low and low not in seen:
                seen.add(low)
                refs.append(bname)
        pos += tot_sz
    return refs


class _SbinV3AppendBuilder:
    """Append-only mutator for `SBIN v3` keeping existing IDs, offsets, and schemas intact."""

    def __init__(self, doc: SbinDoc) -> None:
        if doc.version != 3:
            raise ValueError(f"Expected SBIN v3 base, got v{doc.version}")
        self.doc = doc
        self.strs = list(doc.strs)
        self.str_to_idx = dict(doc.str_to_idx)
        self.ohdr = list(doc.ohdr)
        self.data = bytearray(doc.data)

    def intern(self, text: str) -> int:
        idx = self.str_to_idx.get(text)
        if idx is not None:
            return idx
        idx = len(self.strs)
        if idx >= MAX_U16_STRINGS:
            raise ValueError(
                f"SBIN u16 string limit exceeded ({idx} >= {MAX_U16_STRINGS})"
            )
        self.str_to_idx[text] = idx
        self.strs.append(text)
        return idx

    def _pad_for_obj_type(self, ot: int) -> int:
        """Pad `self.data` so `ot==0` starts at `off%4==2` and `ot in (1,2)` at `off%4==0`."""
        target_rem = 2 if ot == 0 else 0
        rem = len(self.data) % 4
        pad = (target_rem - rem) % 4
        if pad:
            self.data.extend(b"\x00" * pad)
        return len(self.data)

    def append_object(self, ot: int, payload: bytes) -> int:
        """Append an object of type `ot` with ARMv7 alignment and return its new `oid`."""
        off = self._pad_for_obj_type(ot)
        self.data.extend(payload)
        oid = len(self.ohdr)
        self.ohdr.append((off << 3) | ot)
        return oid

    def patch_root_array_oid(self, root_voff: int, new_arr_oid: int) -> None:
        r0_off = self.ohdr[0] >> 3
        struct.pack_into("<I", self.data, r0_off + root_voff, new_arr_oid)

    def serialize(self) -> bytes:
        rem = len(self.data) % 4
        if rem:
            self.data.extend(b"\x00" * (4 - rem))

        cdat_buf = bytearray()
        chdr_buf = bytearray()
        for s in self.strs:
            raw = s.encode("utf-8")
            off = len(cdat_buf)
            cdat_buf.extend(raw)
            cdat_buf.append(0)
            chdr_buf.extend(struct.pack("<II", off, len(raw)))
        crem = len(cdat_buf) % 4
        if crem:
            cdat_buf.extend(b"\x00" * (4 - crem))

        ohdr_bytes = b"".join(struct.pack("<I", val) for val in self.ohdr)
        out_chunks: list[tuple[bytes, bytes]] = []
        for chunk in self.doc.chunks:
            if chunk.tag == b"OHDR":
                out_chunks.append((b"OHDR", ohdr_bytes))
            elif chunk.tag == b"DATA":
                out_chunks.append((b"DATA", bytes(self.data)))
            elif chunk.tag == b"CHDR":
                out_chunks.append((b"CHDR", bytes(chdr_buf)))
            elif chunk.tag == b"CDAT":
                out_chunks.append((b"CDAT", bytes(cdat_buf)))
            else:
                out_chunks.append((chunk.tag, chunk.payload))
        return serialize_sbin(3, out_chunks)


def merge_surfaces_v3(
    base_v3_bytes: bytes,
    new_surfaces: list[dict[str, Any]],
) -> tuple[bytes, int]:
    """Append new `Surface` rows into a `v3` `surfaces.sb`, returning `(bytes, added_count)`."""
    if not new_surfaces:
        return base_v3_bytes, 0
    doc = SbinDoc(base_v3_bytes)
    builder = _SbinV3AppendBuilder(doc)
    old_oid, root_voff = doc.find_root_array_oid("surfaces")
    old_off, old_ot, old_nxt = doc.obj_bounds(old_oid)
    if old_ot != 2:
        raise ValueError("surfaces root entry is not an array")
    et, old_cnt = struct.unpack_from("<II", doc.data, old_off)
    si = et >> 16
    stride = (old_nxt - (old_off + 8)) // old_cnt if old_cnt else 40
    if stride != 40:
        raise ValueError(f"Expected 40-byte Surface stride, got {stride}")

    existing_ids = {r["surfaceid"] for r in doc.read_inline_array("surfaces")}
    filtered = [s for s in new_surfaces if s["surfaceid"] not in existing_ids]
    if not filtered:
        return base_v3_bytes, 0

    flds = {fn: (ft, fo) for fn, ft, fo, _fe in doc.structs[si][1]}
    new_elems = bytearray()
    for s in filtered:
        row = bytearray(stride)
        struct.pack_into("<H", row, flds["surfaceid"][1], builder.intern(str(s["surfaceid"])))
        struct.pack_into("<I", row, flds["type"][1], int(s["type"]))
        struct.pack_into("<H", row, flds["super"][1], builder.intern(str(s.get("super", ""))))
        struct.pack_into("<H", row, flds["description"][1], builder.intern(str(s.get("description", ""))))
        struct.pack_into("<H", row, flds["texture"][1], builder.intern(str(s["texture"])))
        row[flds["unlock_level"][1]] = max(0, min(255, int(s.get("unlock_level", 0))))
        struct.pack_into("<H", row, flds["unlock_event"][1], builder.intern(str(s.get("unlock_event", ""))))
        struct.pack_into("<H", row, flds["thumbnail_override"][1], builder.intern(str(s.get("thumbnail_override", ""))))
        struct.pack_into("<H", row, flds["model"][1], builder.intern(str(s.get("model", ""))))
        struct.pack_into("<H", row, flds["buy_price_simoleons"][1], max(0, min(0xFFFF, int(s.get("buy_price_simoleons", 0)))))
        struct.pack_into("<H", row, flds["buy_price_lsp"][1], max(0, min(0xFFFF, int(s.get("buy_price_lsp", 0)))))
        row[flds["abstract"][1]] = 1 if s.get("abstract") else 0
        struct.pack_into("<H", row, flds["vertical_tiling"][1], builder.intern(str(s.get("vertical_tiling", ""))))
        if "top_floor" in flds:
            row[flds["top_floor"][1]] = 0
        struct.pack_into("<i", row, flds["width"][1], int(s.get("width", 0)))
        struct.pack_into("<i", row, flds["sort_key"][1], int(s.get("sort_key", 0)))
        new_elems.extend(row)

    old_elems = doc.data[old_off + 8 : old_off + 8 + old_cnt * stride]
    new_arr = struct.pack("<II", et, old_cnt + len(filtered)) + old_elems + bytes(new_elems)
    new_arr_oid = builder.append_object(2, new_arr)
    builder.patch_root_array_oid(root_voff, new_arr_oid)
    return builder.serialize(), len(filtered)


def merge_objects_economy_v3(
    base_v3_bytes: bytes,
    new_econ: list[dict[str, Any]],
) -> tuple[bytes, int]:
    """Append new `ObjectEconomy` rows into a `v3` `objects_economy.sb`."""
    if not new_econ:
        return base_v3_bytes, 0
    doc = SbinDoc(base_v3_bytes)
    builder = _SbinV3AppendBuilder(doc)
    old_oid, root_voff = doc.find_root_array_oid("objects_economy")
    old_off, old_ot, old_nxt = doc.obj_bounds(old_oid)
    if old_ot != 2:
        raise ValueError("objects_economy root entry is not an array")
    et, old_cnt = struct.unpack_from("<II", doc.data, old_off)
    si = et >> 16
    stride = (old_nxt - (old_off + 8)) // old_cnt if old_cnt else 20
    if stride != 20:
        raise ValueError(f"Expected 20-byte ObjectEconomy stride, got {stride}")

    existing_ids = {r["objectid"] for r in doc.read_inline_array("objects_economy")}
    filtered = [r for r in new_econ if r["objectid"] not in existing_ids]
    if not filtered:
        return base_v3_bytes, 0

    flds = {fn: (ft, fo) for fn, ft, fo, _fe in doc.structs[si][1]}
    new_elems = bytearray()
    for r in filtered:
        row = bytearray(stride)
        struct.pack_into("<H", row, flds["objectid"][1], builder.intern(str(r["objectid"])))
        struct.pack_into("<i", row, flds["simoleons"][1], int(r.get("simoleons", 0)))
        struct.pack_into("<i", row, flds["lp"][1], int(r.get("lp", 0)))
        struct.pack_into("<i", row, flds["sp"][1], int(r.get("sp", 0)))
        row[flds["unlock_level"][1]] = max(0, min(255, int(r.get("unlock_level", 0))))
        row[flds["quality"][1]] = max(0, min(255, int(r.get("quality", 1))))
        new_elems.extend(row)

    old_elems = doc.data[old_off + 8 : old_off + 8 + old_cnt * stride]
    new_arr = struct.pack("<II", et, old_cnt + len(filtered)) + old_elems + bytes(new_elems)
    new_arr_oid = builder.append_object(2, new_arr)
    builder.patch_root_array_oid(root_voff, new_arr_oid)
    return builder.serialize(), len(filtered)


def merge_objects_v3(
    base_v3_bytes: bytes,
    new_objects: list[dict[str, Any]],
) -> tuple[bytes, int]:
    """Append new `ObjectType` (with `Thumbnail` and optional `texture_overrides`) to `objects.sb`."""
    if not new_objects:
        return base_v3_bytes, 0
    doc = SbinDoc(base_v3_bytes)
    builder = _SbinV3AppendBuilder(doc)

    obj_type_si = doc.struct_idx_by_name["ObjectType"]
    thumb_si = doc.struct_idx_by_name["Thumbnail"]
    ip_si = doc.struct_idx_by_name.get("InterestPoint")
    obj_flds = {fn: (ft, fo) for fn, ft, fo, _fe in doc.structs[obj_type_si][1]}
    thumb_flds = {fn: (ft, fo) for fn, ft, fo, _fe in doc.structs[thumb_si][1]}
    ip_flds = (
        {fn: (ft, fo) for fn, ft, fo, _fe in doc.structs[ip_si][1]}
        if ip_si is not None
        else {}
    )

    old_arr_oid, root_voff = doc.find_root_array_oid("object_types")
    existing_oids = doc.read_obj_ref_array_oids(old_arr_oid)
    existing_ids: set[str] = set()
    for oid in existing_oids:
        off, _ot, _nxt = doc.obj_bounds(oid)
        rec = doc.read_fields_at(obj_type_si, off + 2)
        existing_ids.add(rec["typeid"])

    filtered = [o for o in new_objects if o["typeid"] not in existing_ids]
    if not filtered:
        return base_v3_bytes, 0

    k_tex_ov = builder.intern("texture_overrides")
    k_tex_ov_id = builder.intern("texture_override_id")
    k_tex_name = builder.intern("texture_name")

    added_oids: list[int] = []
    for obj in filtered:
        # 1. Optional Thumbnail struct (ot == 0)
        thumb_oid = 0xFFFFFFFF
        th = obj.get("thumbnail")
        if isinstance(th, dict):
            th_body = bytearray(20)
            struct.pack_into("<f", th_body, thumb_flds["yaw"][1], float(th.get("yaw", 0.0)))
            struct.pack_into("<f", th_body, thumb_flds["pitch"][1], float(th.get("pitch", 0.0)))
            struct.pack_into("<f", th_body, thumb_flds["fov"][1], float(th.get("fov", 45.0)))
            struct.pack_into("<H", th_body, thumb_flds["anim"][1], builder.intern(str(th.get("anim", ""))))
            struct.pack_into("<H", th_body, thumb_flds["root_node"][1], builder.intern(str(th.get("root_node", ""))))
            struct.pack_into("<f", th_body, thumb_flds["distance"][1], float(th.get("distance", 1.0)))
            thumb_oid = builder.append_object(0, struct.pack("<H", thumb_si) + bytes(th_body))

        # 2. Optional extra texture_overrides table (ot == 1 -> ot == 2 -> ot == 1 entries)
        extra_oid = 0xFFFFFFFF
        tex_ovs = obj.get("texture_overrides") or []
        if tex_ovs:
            entry_oids: list[int] = []
            for ov_id, tex_name in tex_ovs:
                # 24-byte table matching native IPA layout: fo0=12 (u16), fo1=22 (u16)
                entry_bytes = struct.pack(
                    "<HH HHHHH HHHHH",
                    2,
                    24,
                    k_tex_ov_id,
                    0x000D,
                    12,
                    0,
                    builder.intern(str(ov_id)),
                    k_tex_name,
                    0x000D,
                    22,
                    0,
                    builder.intern(str(tex_name)),
                )
                entry_oids.append(builder.append_object(1, entry_bytes))
            ov_arr_bytes = struct.pack("<II", 0x0000000F, len(entry_oids)) + b"".join(
                struct.pack("<I", eid) for eid in entry_oids
            )
            ov_arr_oid = builder.append_object(2, ov_arr_bytes)
            extra_tbl_bytes = struct.pack("<HH HHHHI", 1, 16, k_tex_ov, 0x000F, 12, 0, ov_arr_oid)
            extra_oid = builder.append_object(1, extra_tbl_bytes)

        # 2b. Optional InterestPoint inline struct array (ot == 2, 24-byte stride in v5.26.1)
        ip_oid = 0xFFFFFFFF
        ip_list = obj.get("interest_points") or []
        if ip_list and ip_si is not None and _IP_REQUIRED_FIELDS <= ip_flds.keys():
            _ip_end, ip_stride = _struct_stride(doc, ip_si)
            ip_elems = bytearray()
            for ip in ip_list:
                row = bytearray(ip_stride)
                row[ip_flds["x"][1]] = int(ip.get("x", 0)) & 0xFF
                row[ip_flds["y"][1]] = int(ip.get("y", 0)) & 0xFF
                row[ip_flds["floor"][1]] = int(ip.get("floor", 0)) & 0xFF
                struct.pack_into("<H", row, ip_flds["facing"][1], int(ip.get("facing", 0)) & 0xFFFF)
                struct.pack_into("<I", row, ip_flds["posture_direction"][1], int(ip.get("posture_direction", 0)) & 0xFFFFFFFF)
                struct.pack_into("<H", row, ip_flds["type"][1], builder.intern(str(ip.get("type", ""))))
                struct.pack_into("<I", row, ip_flds["actor"][1], int(ip.get("actor", 0)) & 0xFFFFFFFF)
                struct.pack_into("<I", row, ip_flds["extra"][1], 0xFFFFFFFF)
                ip_elems.extend(row)
            ip_arr_bytes = struct.pack("<II", (ip_si << 16) | 0x0010, len(ip_list)) + bytes(ip_elems)
            ip_oid = builder.append_object(2, ip_arr_bytes)

        # 3. ObjectType struct (ot == 0, 2B struct_idx + 104B body = 106 bytes)
        body = bytearray(104)
        for fn in (
            "typeid",
            "supertype",
            "description",
            "description_long",
            "action_icon_path",
            "inventory_icon_path",
            "special_icon_path",
            "mesh",
            "locator",
            "unlock_event",
            "cas_mesh_group",
        ):
            if fn in obj_flds:
                struct.pack_into("<H", body, obj_flds[fn][1], builder.intern(str(obj.get(fn, ""))))

        for fn in ("sort_key", "occupied_count"):
            if fn in obj_flds:
                struct.pack_into("<i", body, obj_flds[fn][1], int(obj.get(fn, 0)))

        for fn in (
            "buy_category",
            "buy_category_ext",
            "sell_category",
            "sell_category_ext",
            "footprint_flags",
            "flags",
            "build_flags",
        ):
            if fn in obj_flds:
                struct.pack_into("<I", body, obj_flds[fn][1], int(obj.get(fn, 0)) & 0xFFFFFFFF)

        for fn in ("footprint_width", "footprint_height", "abstract", "random_interest_points"):
            if fn in obj_flds:
                body[obj_flds[fn][1]] = int(obj.get(fn, 0)) & 0xFF

        if "motive_adjust_modifier" in obj_flds:
            struct.pack_into(
                "<f",
                body,
                obj_flds["motive_adjust_modifier"][1],
                float(obj.get("motive_adjust_modifier", 1.0)),
            )

        for ref_fn, ref_val in (
            ("interest_points", ip_oid),
            ("interest_point_groups", 0xFFFFFFFF),
            ("actions", 0xFFFFFFFF),
            ("extra", extra_oid),
            ("components", 0xFFFFFFFF),
            ("thumbnail", thumb_oid),
            ("interest_point_repositions", 0xFFFFFFFF),
        ):
            if ref_fn in obj_flds:
                struct.pack_into("<I", body, obj_flds[ref_fn][1], ref_val)

        new_oid = builder.append_object(0, struct.pack("<H", obj_type_si) + bytes(body))
        added_oids.append(new_oid)

    all_oids = existing_oids + added_oids
    new_arr_bytes = struct.pack("<II", 0x0000000F, len(all_oids)) + b"".join(
        struct.pack("<I", oid) for oid in all_oids
    )
    new_arr_oid = builder.append_object(2, new_arr_bytes)
    builder.patch_root_array_oid(root_voff, new_arr_oid)
    return builder.serialize(), len(filtered)


def merge_strings_v3(
    base_v3_bytes: bytes,
    new_pairs: list[tuple[str, str]],
) -> tuple[bytes, int]:
    """Append `(stringid, text)` entries into a `v3` `sims3_deluxe_ios.sb` string table."""
    if not new_pairs:
        return base_v3_bytes, 0
    doc = SbinDoc(base_v3_bytes)
    builder = _SbinV3AppendBuilder(doc)

    # Read StringTable obj -> stringpairs array oid (last object in IPA sims3_deluxe_ios.sb)
    root_tbl_oid, _ = doc.find_root_array_oid("stringdata")
    tbl_off, tbl_ot, _ = doc.obj_bounds(root_tbl_oid)
    if tbl_ot != 0:
        raise ValueError("Expected StringTable struct in strings SBIN")
    _sname, tbl_fields = doc.read_struct_at(tbl_off)
    pairs_oid = int(tbl_fields["stringpairs"])
    arr_off, arr_ot, arr_nxt = doc.obj_bounds(pairs_oid)
    if arr_ot != 2:
        raise ValueError("Expected array for stringpairs")
    et, old_cnt = struct.unpack_from("<II", doc.data, arr_off)
    si = et >> 16
    stride = (arr_nxt - (arr_off + 8)) // old_cnt if old_cnt else 8
    if stride != 8:
        raise ValueError(f"Expected 8-byte StringPair stride, got {stride}")

    flds = {fn: fo for fn, _ft, fo, _fe in doc.structs[si][1]}
    existing_keys = {
        doc.strs[struct.unpack_from("<H", doc.data, arr_off + 8 + i * stride + flds["stringid"])[0]]
        for i in range(old_cnt)
    }

    deduped: list[tuple[str, str]] = []
    seen_new: set[str] = set()
    for sid, text in new_pairs:
        if not sid or not text or sid in existing_keys or sid in seen_new:
            continue
        seen_new.add(sid)
        deduped.append((sid, text))
    if not deduped:
        return base_v3_bytes, 0

    new_elems = bytearray()
    for sid, text in deduped:
        row = bytearray(stride)
        struct.pack_into("<H", row, flds["stringid"], builder.intern(sid))
        struct.pack_into("<H", row, flds["string"], builder.intern(text))
        struct.pack_into("<i", row, flds["halversion"], -1)
        new_elems.extend(row)

    if pairs_oid == len(builder.ohdr) - 1:
        # Extend the final array object cleanly in place when it sits at the end of DATA
        struct.pack_into("<I", builder.data, arr_off + 4, old_cnt + len(deduped))
        tail_end = arr_off + 8 + old_cnt * stride
        del builder.data[tail_end:]
        builder.data.extend(new_elems)
    else:
        old_elems = doc.data[arr_off + 8 : arr_off + 8 + old_cnt * stride]
        new_arr = struct.pack("<II", et, old_cnt + len(deduped)) + old_elems + bytes(new_elems)
        new_arr_oid = builder.append_object(2, new_arr)
        sp_fo = next(fo for fn, _ft, fo, _fe in doc.structs[struct.unpack_from("<H", doc.data, tbl_off)[0]][1] if fn == "stringpairs")
        struct.pack_into("<I", builder.data, tbl_off + 2 + sp_fo, new_arr_oid)

    return builder.serialize(), len(deduped)


def merge_ambient_sounds_v3(
    base_v3_bytes: bytes,
    v119_v4_bytes: bytes,
) -> tuple[bytes, int]:
    """Append compatible v119 `AmbientSound` entries into `v3` `ambient_sounds.sb`."""
    d3 = SbinDoc(base_v3_bytes)
    d4 = SbinDoc(v119_v4_bytes)
    if d3.version != 3:
        raise ValueError(f"Expected SBIN v3 base ambient_sounds.sb, got v{d3.version}")

    si3 = d3.struct_idx_by_name["AmbientSound"]
    si4 = d4.struct_idx_by_name["AmbientSound"]
    flds3 = {fn: (ft, fo) for fn, ft, fo, _fe in d3.structs[si3][1]}
    body_size = max(fo + 2 for _ft, fo in flds3.values())

    arr3_oid, root_voff = d3.find_root_array_oid("ambientsounds")
    arr4_oid, _ = d4.find_root_array_oid("ambientsounds")
    existing_oids = d3.read_obj_ref_array_oids(arr3_oid)
    v4_oids = d4.read_obj_ref_array_oids(arr4_oid)

    existing_keys: set[tuple[str, str]] = set()
    valid_locs: set[str] = set()
    valid_weathers: set[str] = set()
    for oid in existing_oids:
        off, _ot, _nxt = d3.obj_bounds(oid)
        rec = d3.read_fields_at(si3, off + 2)
        existing_keys.add((str(rec.get("soundid", "")), str(rec.get("location", ""))))
        if rec.get("location"):
            valid_locs.add(str(rec["location"]))
        if rec.get("weather"):
            valid_weathers.add(str(rec["weather"]))

    to_add: list[dict[str, Any]] = []
    seen_new: set[tuple[str, str]] = set()
    for oid in v4_oids:
        off, _ot, _nxt = d4.obj_bounds(oid)
        rec = d4.read_fields_at(si4, off + 2)
        sid = str(rec.get("soundid", ""))
        loc = str(rec.get("location", ""))
        weather = str(rec.get("weather", ""))
        if not sid or not loc or loc not in valid_locs:
            continue
        if weather and valid_weathers and weather not in valid_weathers:
            continue
        key = (sid, loc)
        if key in existing_keys or key in seen_new:
            continue
        seen_new.add(key)
        to_add.append(rec)

    if not to_add:
        return base_v3_bytes, 0

    builder = _SbinV3AppendBuilder(d3)
    added_oids: list[int] = []
    for rec in to_add:
        body = bytearray(body_size)
        for str_fn in ("soundid", "location", "weather"):
            if str_fn in flds3:
                struct.pack_into("<H", body, flds3[str_fn][1], builder.intern(str(rec.get(str_fn, ""))))
        for u16_fn in ("start_time", "end_time", "frequency_min_time", "frequency_max_time", "sims_min", "sims_max"):
            if u16_fn in flds3:
                val = max(0, min(0xFFFF, int(rec.get(u16_fn, 0))))
                struct.pack_into("<H", body, flds3[u16_fn][1], val)
        new_oid = builder.append_object(0, struct.pack("<H", si3) + bytes(body))
        added_oids.append(new_oid)

    all_oids = existing_oids + added_oids
    new_arr = struct.pack("<II", 0x0000000F, len(all_oids)) + b"".join(
        struct.pack("<I", oid) for oid in all_oids
    )
    new_arr_oid = builder.append_object(2, new_arr)
    builder.patch_root_array_oid(root_voff, new_arr_oid)
    return builder.serialize(), len(added_oids)


def select_compatible_v119_cas(
    *,
    ipa_cas_econ_v3: bytes,
    v119_cas_econ_v4: bytes,
    v119_cas_bar_dir: Path,
    existing_bar_names: set[str] | None = None,
    max_items: int = 1000,
) -> tuple[list[dict[str, Any]], dict[str, Path], dict[str, int]]:
    """Select compatible v119 CAS items whose meshes exist in 5.26.1 and whose `.bar` files exist on disk."""
    c3 = SbinDoc(ipa_cas_econ_v3)
    c4 = SbinDoc(v119_cas_econ_v4)
    rows3 = c3.read_inline_array("cas_economy")
    rows4 = c4.read_inline_array("cas_economy")

    valid_basemodels = {str(r["basemodel"]) for r in rows3 if r.get("basemodel")}
    valid_parttypes = {str(r["parttype"]) for r in rows3 if r.get("parttype")}
    valid_meshes = {str(r["mesh_user_id"]) for r in rows3}
    valid_thumbs = {str(r["thumb_id"]) for r in rows3 if r.get("thumb_id")}
    valid_shops = {str(r["shop_id"]) for r in rows3 if r.get("shop_id")}
    existing_keys = {
        (str(r["basemodel"]), str(r["parttype"]), str(r["itemname"]), str(r["color"]))
        for r in rows3
    }
    used_bars = {b.lower() for b in (existing_bar_names or set())}

    tags4 = c4.enums.get("CASTags", []) or c4.enums.get("Tags", [])
    tags3_map = c3.enum_name_to_idx.get("CASTags") or c3.enum_name_to_idx.get("Tags") or {}
    props4 = c4.enums.get("CASProperties", []) or c4.enums.get("Properties", [])
    props3_map = c3.enum_name_to_idx.get("CASProperties") or c3.enum_name_to_idx.get("Properties") or {}

    if not tags4 or not tags3_map or not props4 or not props3_map:
        for e_name, vals in c4.enums.items():
            if e_name in c3.enum_name_to_idx:
                if "tag" in e_name.lower() and not tags4:
                    tags4, tags3_map = vals, c3.enum_name_to_idx[e_name]
                elif "prop" in e_name.lower() and not props4:
                    props4, props3_map = vals, c3.enum_name_to_idx[e_name]

    selected: list[dict[str, Any]] = []
    needed_bars: dict[str, Path] = {}
    stats: Counter[str] = Counter()
    seen_new: set[tuple[str, str, str, str]] = set()

    for r in rows4:
        if len(selected) >= max_items:
            break
        bm = str(r.get("basemodel", ""))
        pt = str(r.get("parttype", ""))
        item = str(r.get("itemname", ""))
        col = str(r.get("color", ""))
        key = (bm, pt, item, col)
        if key in existing_keys or key in seen_new:
            continue
        if bm not in valid_basemodels or pt not in valid_parttypes:
            continue
        mesh = str(r.get("mesh_user_id", ""))
        thumb = str(r.get("thumb_id", ""))
        if mesh not in valid_meshes or thumb not in valid_thumbs:
            continue
        tex = str(r.get("texture", ""))
        if "!" not in tex:
            continue
        bar_path_str, inner_name = tex.split("!", 1)
        bar_name = Path(bar_path_str).name
        if not bar_name or bar_name.lower() in used_bars:
            continue
        src_bar = v119_cas_bar_dir / bar_name
        if not src_bar.is_file():
            continue

        inner_m3g = re.sub(r"\.sba$", ".m3g", inner_name, flags=re.IGNORECASE)
        sim_p = int(r.get("simoleons", 0) or 0)
        lp_p = int(r.get("lp", 0) or 0)
        sp_p = int(r.get("sp", 0) or 0)
        if sim_p <= 0 and (lp_p > 0 or sp_p > 0):
            sim_p = max(250, min(50000, max(lp_p, sp_p) * 250))
            lp_p = 0
            sp_p = 0

        shop1 = str(r.get("shop_id", ""))
        shop2 = str(r.get("additional_shop_id", ""))
        seen_new.add(key)
        needed_bars[f"/published.texture_pvrtc/textures_cas/{bar_name}"] = src_bar
        stats[pt] += 1
        selected.append(
            {
                "basemodel": bm,
                "parttype": pt,
                "itemname": item,
                "color": col,
                "simoleons": sim_p,
                "lp": lp_p,
                "sp": sp_p,
                "mesh_user_id": mesh,
                "texture": f"{bar_name}!{inner_m3g}",
                "thumb_id": thumb,
                "tags": remap_enum_bitmask(int(r.get("tags", 0)), tags4, tags3_map) if tags4 else 0,
                "properties": remap_enum_bitmask(int(r.get("properties", 0)), props4, props3_map) if props4 else 0,
                "unlock_event": "",
                "unlock_level": min(20, max(0, int(r.get("unlock_level", 0) or 0))),
                "shop_id": shop1 if shop1 in valid_shops else "",
                "additional_shop_id": shop2 if shop2 in valid_shops else "",
            }
        )

    return selected, needed_bars, dict(stats)


def merge_cas_economy_v3(
    base_v3_bytes: bytes,
    new_rows: list[dict[str, Any]],
) -> tuple[bytes, int]:
    """Append compatible v119 `CASEconomy` rows into `v3` `cas_economy.sb`."""
    if not new_rows:
        return base_v3_bytes, 0
    doc = SbinDoc(base_v3_bytes)
    builder = _SbinV3AppendBuilder(doc)
    old_oid, root_voff = doc.find_root_array_oid("cas_economy")
    old_off, old_ot, old_nxt = doc.obj_bounds(old_oid)
    if old_ot != 2:
        raise ValueError("cas_economy root entry is not an array")
    et, old_cnt = struct.unpack_from("<II", doc.data, old_off)
    si = et >> 16
    stride = (old_nxt - (old_off + 8)) // old_cnt if old_cnt else 48
    if stride != 48:
        raise ValueError(f"Expected 48-byte CASEconomy stride, got {stride}")

    existing_keys = {
        (str(r["basemodel"]), str(r["parttype"]), str(r["itemname"]), str(r["color"]))
        for r in doc.read_inline_array("cas_economy")
    }
    filtered = [
        r
        for r in new_rows
        if (str(r["basemodel"]), str(r["parttype"]), str(r["itemname"]), str(r["color"])) not in existing_keys
    ]
    if not filtered:
        return base_v3_bytes, 0

    flds = {fn: (ft, fo) for fn, ft, fo, _fe in doc.structs[si][1]}
    new_elems = bytearray()
    for r in filtered:
        row = bytearray(stride)
        for sfn in ("basemodel", "parttype", "itemname", "color", "mesh_user_id", "texture", "thumb_id", "unlock_event", "shop_id", "additional_shop_id"):
            if sfn in flds:
                struct.pack_into("<H", row, flds[sfn][1], builder.intern(str(r.get(sfn, ""))))
        for ifn in ("simoleons", "lp", "sp", "unlock_level"):
            if ifn in flds:
                struct.pack_into("<i", row, flds[ifn][1], int(r.get(ifn, 0)))
        for ufn in ("tags", "properties"):
            if ufn in flds:
                struct.pack_into("<I", row, flds[ufn][1], int(r.get(ufn, 0)) & 0xFFFFFFFF)
        new_elems.extend(row)

    old_elems = doc.data[old_off + 8 : old_off + 8 + old_cnt * stride]
    new_arr = struct.pack("<II", et, old_cnt + len(filtered)) + old_elems + bytes(new_elems)
    new_arr_oid = builder.append_object(2, new_arr)
    builder.patch_root_array_oid(root_voff, new_arr_oid)
    return builder.serialize(), len(filtered)


def english_strings_from_sbin(data: bytes, out: dict[str, str] | None = None) -> dict[str, str]:
    """Return `{stringid: text}` from one `StringTable` SBIN (first occurrence wins)."""
    out = {} if out is None else out
    doc = SbinDoc(data)
    if "StringPair" not in doc.struct_idx_by_name or "StringTable" not in doc.struct_idx_by_name:
        return out
    try:
        root_tbl_oid, _ = doc.find_root_array_oid("stringdata")
    except KeyError:
        return out
    tbl_off, tbl_ot, _ = doc.obj_bounds(root_tbl_oid)
    if tbl_ot != 0:
        return out
    _sn, tbl_fields = doc.read_struct_at(tbl_off)
    pairs_oid = int(tbl_fields.get("stringpairs", 0xFFFFFFFF))
    if pairs_oid >= len(doc.ohdr):
        return out
    off, ot, nxt = doc.obj_bounds(pairs_oid)
    if ot != 2:
        return out
    et, cnt = struct.unpack_from("<II", doc.data, off)
    si = et >> 16
    if cnt == 0:
        return out
    stride = (nxt - (off + 8)) // cnt
    flds = {fn: fo for fn, _ft, fo, _fe in doc.structs[si][1]}
    sid_fo = flds.get("stringid")
    txt_fo = flds.get("string")
    if sid_fo is None or txt_fo is None:
        return out
    for i in range(cnt):
        base = off + 8 + i * stride
        sid = doc.strs[struct.unpack_from("<H", doc.data, base + sid_fo)[0]]
        txt = doc.strs[struct.unpack_from("<H", doc.data, base + txt_fo)[0]]
        if sid and txt and sid not in out:
            out[sid] = txt
    return out


def load_v119_english_strings(v119_strings_dir: Path) -> dict[str, str]:
    """Load English `{stringid: text}` mappings from all v119 `ENG_US/*.sb` string files."""
    out: dict[str, str] = {}
    if not v119_strings_dir.is_dir():
        return out
    for sb_path in sorted(v119_strings_dir.glob("*.sb")):
        if sb_path.name == "hdr.sb":
            continue
        english_strings_from_sbin(sb_path.read_bytes(), out)
    return out


def _index_files_ci(root: Path) -> dict[str, Path]:
    idx: dict[str, Path] = {}
    if not root.is_dir():
        return idx
    for p in root.rglob("*"):
        if p.is_file():
            key = p.name.lower()
            prev = idx.get(key)
            if prev is None or len(p.parts) < len(prev.parts):
                idx[key] = p
    return idx


def _resolve_surface_tex_path(tex_name: str, v119_tex_idx: dict[str, Path], ipa_tex_idx: dict[str, Path]) -> tuple[str, Path | None, str | None]:
    """Return `(ipa_tex_field, sba_source_path, target_m3g_name)` for a v119 surface texture."""
    low = tex_name.lower()
    for prefix_cand in (f"texture_{low}", low):
        if f"{prefix_cand}.m3g" in ipa_tex_idx:
            return tex_name, None, None
        sba = v119_tex_idx.get(f"{prefix_cand}.sba")
        if sba is not None:
            return tex_name, sba, f"{prefix_cand}.m3g"
    return tex_name, None, None


def _round_robin_pick(
    candidates_by_bucket: dict[str, list[Any]],
    bucket_order: tuple[str, ...],
    limit: int,
) -> list[Any]:
    picked: list[Any] = []
    buckets = [b for b in bucket_order if candidates_by_bucket.get(b)]
    for b in sorted(candidates_by_bucket):
        if b not in buckets and candidates_by_bucket[b]:
            buckets.append(b)
    offsets = {b: 0 for b in buckets}
    while len(picked) < limit:
        progressed = False
        for b in buckets:
            lst = candidates_by_bucket[b]
            idx = offsets[b]
            if idx < len(lst):
                picked.append(lst[idx])
                offsets[b] = idx + 1
                progressed = True
                if len(picked) >= limit:
                    break
        if not progressed:
            break
    return picked


def _pick_with_pins(
    candidates_by_bucket: dict[str, list[Any]],
    bucket_order: tuple[str, ...],
    limit: int,
    pinned_ids: set[str] | None,
    id_fn: Any,
) -> list[Any]:
    """Select pinned items first (preserving order), then fill up to `limit` round-robin."""
    if not pinned_ids or limit <= 0:
        return _round_robin_pick(candidates_by_bucket, bucket_order, limit)

    pinned: list[Any] = []
    rest_by_bucket: dict[str, list[Any]] = {}
    for bucket, lst in candidates_by_bucket.items():
        rest: list[Any] = []
        for item in lst:
            if id_fn(item) in pinned_ids and len(pinned) < limit:
                pinned.append(item)
            else:
                rest.append(item)
        if rest:
            rest_by_bucket[bucket] = rest
    rem = max(0, limit - len(pinned))
    return pinned + _round_robin_pick(rest_by_bucket, bucket_order, rem)


def select_compatible_v119_surfaces(
    *,
    ipa_surfaces_v3: bytes,
    v119_surfaces_v4: bytes,
    v119_cache_root: Path,
    ipa_root: Path,
    v119_strings: dict[str, str],
    covered_paths: set[str],
    max_surfaces: int = 400,
    pinned_ids: set[str] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Path], dict[str, Path], list[tuple[str, str]], dict[str, int]]:
    """Select curated v119 surfaces safe for v5.26.1 with resolvable textures/models."""
    covered_low = {p.lower() for p in covered_paths}
    s3_doc = SbinDoc(ipa_surfaces_v3)
    s4_doc = SbinDoc(v119_surfaces_v4)
    v3_rows = s3_doc.read_inline_array("surfaces")
    v4_rows = s4_doc.read_inline_array("surfaces")
    v3_ids = {r["surfaceid"] for r in v3_rows}
    max_sort = max((int(r.get("sort_key", 0)) for r in v3_rows), default=0)

    v119_tex_idx = _index_files_ci(v119_cache_root / "published.texture_astc" / "textures")
    ipa_tex_idx = _index_files_ci(ipa_root / "published.texture_pvrtc" / "textures")
    v119_model_idx = _index_files_ci(v119_cache_root / "published" / "models")
    ipa_model_idx = _index_files_ci(ipa_root / "published" / "models")

    st4_names = s4_doc.enums.get("SurfaceType", [])
    st3_map = s3_doc.enum_name_to_idx.get("SurfaceType", {})

    by_type: dict[str, list[tuple[dict[str, Any], dict[str, Path], dict[str, Path], str]]] = {}
    for row in v4_rows:
        sid = row["surfaceid"]
        if sid in v3_ids or row.get("abstract") or row.get("add_to_dev_blacklist"):
            continue
        if row.get("overlay_texture"):
            continue
        sup = row.get("super", "")
        if sup and sup not in v3_ids:
            continue
        t_idx = int(row["type"])
        t_name = st4_names[t_idx] if 0 <= t_idx < len(st4_names) else ""
        if t_name not in st3_map or t_name == "Reserved":
            continue
        tex_raw = row.get("texture", "")
        if not tex_raw:
            continue
        _tfield, sba_path, m3g_name = _resolve_surface_tex_path(tex_raw, v119_tex_idx, ipa_tex_idx)
        if sba_path is None and f"{tex_raw.lower()}.m3g" not in ipa_tex_idx and f"texture_{tex_raw.lower()}.m3g" not in ipa_tex_idx:
            continue

        tex_deps: dict[str, Path] = {}
        if sba_path is not None and m3g_name is not None:
            dp_tex = f"/published.texture_pvrtc/textures/{m3g_name}".lower()
            if dp_tex not in covered_low:
                tex_deps[f"/published.texture_pvrtc/textures/{m3g_name}"] = sba_path

        mdl = row.get("model", "")
        mdl_deps: dict[str, Path] = {}
        if mdl:
            mlow = mdl.lower()
            mname = mdl if mlow.endswith(".m3g") else f"{mdl}.m3g"
            if mname.lower() not in ipa_model_idx:
                msrc = v119_model_idx.get(mname.lower())
                if msrc is None:
                    continue
                if f"/published/models/{mname.lower()}" not in covered_low:
                    mdl_deps[f"/published/models/{mname}"] = msrc
                ok_refs = True
                for xref in extract_m3g_texture_refs(msrc.read_bytes()):
                    xlow = xref.lower()
                    if xlow in ipa_tex_idx or f"/published.texture_pvrtc/textures/{xlow}" in covered_low:
                        continue
                    xsba = v119_tex_idx.get(xlow.removesuffix(".m3g") + ".sba")
                    if xsba is None:
                        ok_refs = False
                        break
                    tex_deps[f"/published.texture_pvrtc/textures/{xref}"] = xsba
                if not ok_refs:
                    continue

        sim_price = int(row.get("buy_price_simoleons", 0))
        lsp_price = int(row.get("buy_price_lsp", 0))
        if sim_price == 0 and lsp_price > 0:
            sim_price = max(250, min(5000, lsp_price * 250))
            lsp_price = 0
        elif sim_price == 0:
            sim_price = 250

        desc = str(row.get("description", "")) or f"STRING_{sid}"
        norm_row = {
            "surfaceid": sid,
            "type": st3_map[t_name],
            "super": sup,
            "description": desc,
            "texture": tex_raw,
            "unlock_level": min(5, int(row.get("unlock_level", 0))),
            "unlock_event": "",
            "thumbnail_override": "",
            "model": mdl,
            "buy_price_simoleons": sim_price,
            "buy_price_lsp": lsp_price,
            "abstract": 0,
            "vertical_tiling": row.get("vertical_tiling", ""),
            "top_floor": 0,
            "width": int(row.get("width", 0)),
            "sort_key": max_sort + len(by_type.get(t_name, [])) + 1,
        }
        by_type.setdefault(t_name, []).append((norm_row, mdl_deps, tex_deps, t_name))

    chosen = _pick_with_pins(
        by_type,
        _SURFACE_TYPE_PRIORITY,
        max_surfaces,
        pinned_ids,
        lambda entry: entry[0]["surfaceid"],
    )
    selected_rows: list[dict[str, Any]] = []
    needed_models: dict[str, Path] = {}
    needed_tex_sba: dict[str, Path] = {}
    str_pairs: list[tuple[str, str]] = []
    stats: Counter[str] = Counter()

    for idx, (row, mdl_deps, tex_deps, t_name) in enumerate(chosen, start=1):
        row["sort_key"] = max_sort + idx
        selected_rows.append(row)
        needed_models.update(mdl_deps)
        needed_tex_sba.update(tex_deps)
        stats[t_name] += 1
        desc = row.get("description", "")
        if desc in v119_strings:
            str_pairs.append((desc, v119_strings[desc]))
        elif desc:
            raw_id = row["surfaceid"]
            for pref in (
                "WALL_EXTERIOR_",
                "WALL_",
                "FLOOR_",
                "ROOF_TYPE_",
                "ROOF_",
                "PATIO_PAVING_",
                "PATIO_",
                "POOL_WALL_",
                "POOL_FLOOR_",
                "POOL_",
                "GUARDRAIL_",
            ):
                if raw_id.startswith(pref):
                    raw_id = raw_id[len(pref):]
                    break
            words = [w for w in raw_id.split("_") if w]
            if words:
                str_pairs.append((desc, " ".join(w.title() for w in words)))

    return selected_rows, needed_models, needed_tex_sba, str_pairs, dict(stats)


def _read_v119_object_map(doc: SbinDoc) -> dict[str, dict[str, Any]]:
    arr_oid, _ = doc.find_root_array_oid("object_types")
    obj_si = doc.struct_idx_by_name["ObjectType"]
    out: dict[str, dict[str, Any]] = {}
    for oid in doc.read_obj_ref_array_oids(arr_oid):
        off, _ot, _nxt = doc.obj_bounds(oid)
        rec = doc.read_fields_at(obj_si, off + 2)
        out[rec["typeid"]] = rec
    return out


def _read_v119_texture_overrides(
    doc: SbinDoc,
    extra_oid: int,
) -> list[tuple[str, str]] | None:
    """Return `[(override_id, tex_name), ...]` if `extra_oid` only uses safe strippable keys."""
    if extra_oid == 0xFFFFFFFF:
        return []
    _off, ot, _nxt = doc.obj_bounds(extra_oid)
    if ot != 1:
        return None
    try:
        tbl = doc.read_ot1_table(extra_oid, strict=True)
    except ValueError:
        return None
    tov_oid: int | None = None
    for k, _ft, _fe, val in tbl:
        if k not in SAFE_STRIP_V119_EXTRA_KEYS:
            return None
        if k == "texture_overrides":
            tov_oid = int(val)
    if tov_oid is None:
        return []
    ov_list: list[tuple[str, str]] = []
    for item_oid in doc.read_obj_ref_array_oids(tov_oid):
        _ioff, iot, _inxt = doc.obj_bounds(item_oid)
        if iot != 1:
            return None
        try:
            sub = {k: v for k, _ft, _fe, v in doc.read_ot1_table(item_oid, strict=True)}
        except ValueError:
            return None
        ov_id = str(sub.get("texture_override_id", ""))
        tex_name = str(sub.get("texture_name", ""))
        if not ov_id or not tex_name:
            return None
        ov_list.append((ov_id, tex_name))
    return ov_list


def _read_v119_interest_points(
    doc: SbinDoc,
    ip_oid: int,
    pd3_map: dict[str, int],
    af3_map: dict[str, int],
    valid_ip_types: set[str],
) -> list[dict[str, Any]]:
    """Decode a v119 inline `InterestPoint` struct array into v5.26.1-compatible dicts."""
    if ip_oid == 0xFFFFFFFF or ip_oid >= len(doc.ohdr):
        return []
    off, ot, nxt = doc.obj_bounds(ip_oid)
    if ot != 2 or off + 8 > nxt:
        return []
    et, cnt = struct.unpack_from("<II", doc.data, off)
    if (et & 0xFFFF) != 0x0010 or cnt == 0:
        return []
    si = et >> 16
    if si >= len(doc.structs) or doc.structs[si][0] != "InterestPoint":
        return []
    # 28-byte stride in v119, 24 bytes in v5.26.1.
    max_end, stride = _struct_stride(doc, si)
    if stride == 0:
        return []
    pd_names = doc.enums.get("PostureDirection", [])
    af_names = doc.enums.get("ActorFlag", [])
    out: list[dict[str, Any]] = []
    for i in range(cnt):
        base = off + 8 + i * stride
        if base + max_end > nxt:
            break
        rec = doc.read_fields_at(si, base)
        raw_type = str(rec.get("type", ""))
        if raw_type not in valid_ip_types:
            # Unknown v119-only IP type: drop it rather than emit an untyped IP that
            # v5.26.1 could pick via `random_interest_points`.
            continue
        raw_pd = int(rec.get("posture_direction", 0))
        if 0 <= raw_pd < len(pd_names) and pd_names[raw_pd] in pd3_map:
            dst_pd = pd3_map[pd_names[raw_pd]]
        else:
            # Never reuse the raw index: it may name an unrelated v5.26.1 posture.
            dst_pd = 0
        raw_actor = int(rec.get("actor", 0))
        dst_actor = remap_enum_bitmask(raw_actor, af_names, af3_map) if raw_actor and af_names else 0
        out.append(
            {
                "x": int(rec.get("x", 0)) & 0xFF,
                "y": int(rec.get("y", 0)) & 0xFF,
                "floor": int(rec.get("floor", 0)) & 0xFF,
                "facing": int(rec.get("facing", 0)) & 0xFFFF,
                "posture_direction": dst_pd,
                "type": raw_type,
                "actor": dst_actor,
            }
        )
    return out


def _chain_footprint_byte(chain: list[tuple[dict[str, Any], SbinDoc]], fn: str) -> int:
    """Return the first concrete footprint byte (1..254) along a v119 chain, or 255 to inherit.

    255 is v5.26.1's own "inherit from supertype" sentinel: 3,066 of the IPA's objects.sb
    ObjectTypes store 255/255 and resolve their footprint via their supertype.
    """
    for node, _ndoc in chain:
        v = int(node.get(fn, 255)) & 0xFF
        if v not in (0, 255):
            return v
    return 255


def _select_chain_interest_points(
    chain: list[tuple[dict[str, Any], SbinDoc]],
    *,
    ipa_anc: str,
    ipa_action_ids: set[str],
    pd3_map: dict[str, int],
    af3_map: dict[str, int],
    valid_ip_types: set[str],
) -> list[dict[str, Any]]:
    """Return the nearest v119 InterestPoint array along `chain`, or `[]` to inherit from IPA.

    Keeps Sims interacting at the right tile & facing (toddler pools, benches, sofas, beds).
    Guard: if an OBJECT_ABSTRACT_TOWEL descendant declares v119-only actions (e.g.
    ACTION_WATER_PLAY_*), its IPs serve those actions, so inherit OBJECT_ABSTRACT_TOWEL's
    sunbathing IPs (which include OBJECT_EVENT_EXIT) instead.
    """
    if ipa_anc == "OBJECT_ABSTRACT_TOWEL":
        for node, ndoc in chain:
            aoid = node.get("actions", 0xFFFFFFFF)
            if aoid != 0xFFFFFFFF:
                node_acts = ndoc.read_string_index_array(aoid)
                if node_acts and any(a not in ipa_action_ids for a in node_acts):
                    return []
    for node, ndoc in chain:
        ips = _read_v119_interest_points(
            ndoc,
            int(node.get("interest_points", 0xFFFFFFFF)),
            pd3_map,
            af3_map,
            valid_ip_types,
        )
        if ips:
            return ips
    return []


def select_compatible_v119_objects(
    *,
    ipa_objects_v3: bytes,
    v119_objects_v4: bytes,
    v119_objects_economy_v4: bytes,
    ipa_actions_v3: bytes,
    v119_cache_root: Path,
    ipa_root: Path,
    v119_strings: dict[str, str],
    covered_paths: set[str],
    max_objects: int = 400,
    pinned_ids: set[str] | None = None,
    v119_objects1_v4: bytes | None = None,
    v119_ios_root: Path | None = None,
) -> tuple[
    list[dict[str, Any]],
    list[dict[str, Any]],
    dict[str, Path],
    dict[str, Path],
    list[tuple[str, str]],
    dict[str, int],
]:
    """Select curated v119 objects inheriting IPA supertypes with verified meshes/textures."""
    covered_low = {p.lower() for p in covered_paths}
    o3_doc = SbinDoc(ipa_objects_v3)
    o4_doc = SbinDoc(v119_objects_v4)
    o4b_doc = SbinDoc(v119_objects1_v4) if v119_objects1_v4 else None
    oe4_doc = SbinDoc(v119_objects_economy_v4)
    a3_doc = SbinDoc(ipa_actions_v3)

    o3_map = _read_v119_object_map(o3_doc)
    o4_nodes: dict[str, tuple[dict[str, Any], SbinDoc]] = {
        tid: (rec, o4_doc) for tid, rec in _read_v119_object_map(o4_doc).items()
    }
    if o4b_doc is not None:
        for tid, rec in _read_v119_object_map(o4b_doc).items():
            o4_nodes.setdefault(tid, (rec, o4b_doc))

    oe4_map = {r["objectid"]: r for r in oe4_doc.read_inline_array("objects_economy")}
    ipa_action_ids = _collect_inline_struct_field(a3_doc, "Action", "actionid")
    ipa_action_ids.discard("")

    v119_models = _index_files_ci(v119_cache_root / "published" / "models")
    v119_tex = _index_files_ci(v119_cache_root / "published.texture_astc" / "textures")
    if v119_ios_root is not None:
        for k, v in _index_files_ci(v119_ios_root / "published" / "models").items():
            v119_models.setdefault(k, v)
        for k, v in _index_files_ci(v119_ios_root / "published.texture_astc" / "textures").items():
            v119_tex.setdefault(k, v)
    ipa_models = _index_files_ci(ipa_root / "published" / "models")
    ipa_tex = _index_files_ci(ipa_root / "published.texture_pvrtc" / "textures")

    bc3_map = o3_doc.enum_name_to_idx["BuyCategory"]
    bce3_map = o3_doc.enum_name_to_idx["BuyCategoryExt"]
    fp3_map = o3_doc.enum_name_to_idx["FootprintFlags"]
    of3_map = o3_doc.enum_name_to_idx["ObjectFlags"]
    bf3_map = o3_doc.enum_name_to_idx["BuildFlags"]
    pd3_map = o3_doc.enum_name_to_idx.get("PostureDirection", {})
    af3_map = o3_doc.enum_name_to_idx.get("ActorFlag", {})
    disabled_bit3 = bc3_map.get("Disabled", 0)

    # Collect all InterestPoint.type strings actually recognized by v5.26.1
    valid_ip_types = _collect_inline_struct_field(o3_doc, "InterestPoint", "type")

    def resolve_tex_dep(tex_m3g_name: str, out_tex: dict[str, Path]) -> bool:
        low = tex_m3g_name.lower()
        if not low.endswith(".m3g"):
            low = low + ".m3g"
            tex_m3g_name = tex_m3g_name + ".m3g"
        if low in ipa_tex or f"/published.texture_pvrtc/textures/{low}" in covered_low:
            return True
        sba = v119_tex.get(low[:-4] + ".sba")
        if sba is None:
            return False
        out_tex[f"/published.texture_pvrtc/textures/{tex_m3g_name}"] = sba
        return True

    m3g_refs_cache: dict[Path, list[str]] = {}
    by_cat: dict[str, list[tuple[dict[str, Any], dict[str, Any], dict[str, Path], dict[str, Path]]]] = {}

    for tid, (rec, rec_doc) in o4_nodes.items():
        if tid in o3_map or rec.get("abstract") or rec.get("add_to_dev_blacklist"):
            continue
        econ = oe4_map.get(tid)
        if econ is None:
            continue
        mesh = rec.get("mesh", "")
        if not mesh or not mesh.lower().endswith(".m3g"):
            continue

        # Walk v119 supertype chain across objects.sb / objects1.sb until anchored in IPA v5.26.1
        cur = tid
        chain: list[tuple[dict[str, Any], SbinDoc]] = []
        seen: set[str] = set()
        ipa_anc: str | None = None
        while cur and cur not in seen:
            seen.add(cur)
            if cur in o3_map:
                ipa_anc = cur
                break
            pair = o4_nodes.get(cur)
            if pair is None:
                break
            chain.append(pair)
            cur = pair[0].get("supertype", "")
        if not ipa_anc or not chain:
            continue

        unsafe = False
        chain_tex_ovs: list[tuple[str, str]] = []
        seen_ov_ids: set[str] = set()
        for node, ndoc in chain:
            cid = node.get("components", 0xFFFFFFFF)
            if cid != 0xFFFFFFFF and ndoc.read_obj_ref_array_oids(cid):
                unsafe = True
                break
            for ip_f in ("interest_points", "interest_point_groups", "interest_point_repositions"):
                foid = node.get(ip_f, 0xFFFFFFFF)
                if foid != 0xFFFFFFFF and (ndoc.read_obj_ref_array_oids(foid) or ndoc.read_string_index_array(foid)):
                    unsafe = True
                    break
            if unsafe:
                break
            ovs = _read_v119_texture_overrides(ndoc, node.get("extra", 0xFFFFFFFF))
            if ovs is None:
                unsafe = True
                break
            for ov_id, tex_name in ovs:
                if ov_id not in seen_ov_ids:
                    seen_ov_ids.add(ov_id)
                    chain_tex_ovs.append((ov_id, tex_name))
        if unsafe:
            continue

        chain_ips = _select_chain_interest_points(
            chain,
            ipa_anc=ipa_anc,
            ipa_action_ids=ipa_action_ids,
            pd3_map=pd3_map,
            af3_map=af3_map,
            valid_ip_types=valid_ip_types,
        )

        def _first_str(fn: str) -> str:
            for node, _ndoc in chain:
                v = str(node.get(fn, ""))
                if v:
                    return v
            return ""

        buy_cat = 0
        for node, ndoc in chain:
            m = remap_enum_bitmask(int(node.get("buy_category", 0)), ndoc.enums["BuyCategory"], bc3_map)
            if m:
                buy_cat = m
                break
        if buy_cat == 0:
            buy_cat = int(o3_map[ipa_anc].get("buy_category", 0))
        non_disabled_mask = buy_cat & ~(1 << disabled_bit3)
        if not non_disabled_mask:
            continue
        primary_cat = ""
        for cname, cbit in bc3_map.items():
            if cname != "Disabled" and (non_disabled_mask & (1 << cbit)):
                primary_cat = cname
                break
        if not primary_cat:
            continue

        buy_cat_ext = 0
        for node, ndoc in chain:
            m = remap_enum_bitmask(int(node.get("buy_category_ext", 0)), ndoc.enums["BuyCategoryExt"], bce3_map)
            if m:
                buy_cat_ext = m
                break
        sell_cat = 0
        for node, ndoc in chain:
            m = remap_enum_bitmask(int(node.get("sell_category", 0)), ndoc.enums["BuyCategory"], bc3_map)
            if m:
                sell_cat = m
                break
        sell_cat_ext = 0
        for node, ndoc in chain:
            m = remap_enum_bitmask(int(node.get("sell_category_ext", 0)), ndoc.enums["BuyCategoryExt"], bce3_map)
            if m:
                sell_cat_ext = m
                break

        def _first_enum_remapped(fn: str, enum_name: str, dst_map: dict[str, int]) -> int:
            for node, ndoc in chain:
                v = int(node.get(fn, 0))
                if v:
                    return remap_enum_bitmask(v, ndoc.enums[enum_name], dst_map)
            return 0

        fp_flags = _first_enum_remapped("footprint_flags", "FootprintFlags", fp3_map)
        obj_flags = _first_enum_remapped("flags", "ObjectFlags", of3_map)
        bld_flags = _first_enum_remapped("build_flags", "BuildFlags", bf3_map)

        m_low = mesh.lower()
        need_models: dict[str, Path] = {}
        need_tex: dict[str, Path] = {}
        m_src: Path | None = None
        if m_low in ipa_models:
            m_src = ipa_models[m_low]
        elif m_low in v119_models:
            m_src = v119_models[m_low]
            if f"/published/models/{m_low}" not in covered_low:
                need_models[f"/published/models/{mesh}"] = m_src
        else:
            continue

        refs = m3g_refs_cache.get(m_src)
        if refs is None:
            refs = extract_m3g_texture_refs(m_src.read_bytes())
            m3g_refs_cache[m_src] = refs
        if any(not resolve_tex_dep(ref, need_tex) for ref in refs):
            continue
        if any(not resolve_tex_dep(ov_tex, need_tex) for _ov_id, ov_tex in chain_tex_ovs):
            continue

        thumb_dict: dict[str, Any] | None = None
        for node, ndoc in chain:
            th_oid = int(node.get("thumbnail", 0xFFFFFFFF))
            if th_oid != 0xFFFFFFFF:
                th_off, th_ot, _ = ndoc.obj_bounds(th_oid)
                if th_ot == 0:
                    _sn, th_fields = ndoc.read_struct_at(th_off)
                    thumb_dict = {
                        "yaw": float(th_fields.get("yaw", 0.0)),
                        "pitch": float(th_fields.get("pitch", 0.0)),
                        "fov": float(th_fields.get("fov", 45.0)),
                        "anim": str(th_fields.get("anim", "")),
                        "root_node": str(th_fields.get("root_node", "")),
                        "distance": float(th_fields.get("distance", 1.0)),
                    }
                    break

        sim_p = int(econ.get("simoleons", 0))
        lp_p = int(econ.get("lp", 0))
        sp_p = int(econ.get("sp", 0))
        if sim_p <= 0 and lp_p <= 0 and sp_p <= 0:
            sim_p = 500
        elif sim_p <= 0 and (lp_p > 0 or sp_p > 0):
            sim_p = max(500, min(100000, max(lp_p, sp_p) * 500))
            lp_p = 0
            sp_p = 0

        raw_desc = str(rec.get("description", ""))
        if not raw_desc or raw_desc == "typeid":
            desc = f"STRING_{tid}"
        else:
            desc = raw_desc

        raw_long = str(rec.get("description_long", ""))
        if raw_long == "typeid":
            cand_long = f"STRING_{tid}_DESC"
            desc_long = cand_long if cand_long in v119_strings else ""
        else:
            desc_long = raw_long if raw_long in v119_strings else ""

        obj_out = {
            "typeid": tid,
            "supertype": ipa_anc,
            "sort_key": int(rec.get("sort_key", 0)),
            "description": desc,
            "description_long": desc_long,
            "action_icon_path": "",
            "inventory_icon_path": "",
            "special_icon_path": "",
            "buy_category": non_disabled_mask,
            "buy_category_ext": buy_cat_ext,
            "sell_category": sell_cat,
            "sell_category_ext": sell_cat_ext,
            # Not inherited in v5.26.1 (children of multi-seat parents mostly store 1, and 0
            # marks non-occupiable decor), so take the leaf's own value verbatim.
            "occupied_count": int(rec.get("occupied_count", 1)),
            "footprint_width": _chain_footprint_byte(chain, "footprint_width"),
            "footprint_height": _chain_footprint_byte(chain, "footprint_height"),
            "footprint_flags": fp_flags,
            "mesh": mesh,
            "locator": _first_str("locator"),
            "flags": obj_flags,
            "build_flags": bld_flags,
            "abstract": 0,
            "random_interest_points": int(rec.get("random_interest_points", 0)),
            "motive_adjust_modifier": float(rec.get("motive_adjust_modifier", 1.0)),
            "unlock_event": "",
            "cas_mesh_group": str(rec.get("cas_mesh_group", "")),
            "thumbnail": thumb_dict,
            "texture_overrides": chain_tex_ovs,
            "interest_points": chain_ips,
        }
        econ_out = {
            "objectid": tid,
            "simoleons": sim_p,
            "lp": lp_p,
            "sp": sp_p,
            "unlock_level": min(5, int(econ.get("unlock_level", 0))),
            "quality": max(1, min(3, int(econ.get("quality", 1)))),
        }
        by_cat.setdefault(primary_cat, []).append((obj_out, econ_out, need_models, need_tex))
        _ = rec_doc

    chosen = _pick_with_pins(
        by_cat,
        _OBJECT_CATEGORY_PRIORITY,
        max_objects,
        pinned_ids,
        lambda entry: entry[0]["typeid"],
    )
    selected_objs: list[dict[str, Any]] = []
    selected_econ: list[dict[str, Any]] = []
    all_models: dict[str, Path] = {}
    all_tex: dict[str, Path] = {}
    str_pairs: list[tuple[str, str]] = []
    stats: Counter[str] = Counter()

    for obj_out, econ_out, m_map, t_map in chosen:
        selected_objs.append(obj_out)
        selected_econ.append(econ_out)
        all_models.update(m_map)
        all_tex.update(t_map)
        for cname, cbit in bc3_map.items():
            if cname != "Disabled" and (obj_out["buy_category"] & (1 << cbit)):
                stats[cname] += 1
                break
        for idx, skey in enumerate((obj_out["description"], obj_out["description_long"])):
            if not skey:
                continue
            if skey in v119_strings:
                str_pairs.append((skey, v119_strings[skey]))
            elif idx == 0:
                # Synthesize clean readable title if English localization key is absent
                words = [w for w in obj_out["typeid"].removeprefix("OBJECT_").split("_") if w]
                if words:
                    str_pairs.append((skey, " ".join(w.title() for w in words)))

    return selected_objs, selected_econ, all_models, all_tex, str_pairs, dict(stats)
