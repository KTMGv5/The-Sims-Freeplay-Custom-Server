"""Tests for save-safe Home Store catalog curation & SBIN v3 in-place patching."""

from __future__ import annotations

import struct


from sfp_server.cdn.backport import SbinDoc, merge_objects_v3, merge_surfaces_v3
from sfp_server.cdn.homestore_opt import (
    EXCLUDE_FROM_HOME_STORE_MASK,
    curate_backported_objects_v3,
    curate_backported_surfaces_v3,
    normalize_style_stem,
    validate_v3_sbin_integrity,
)
from sfp_server.cdn.sbin import _pack_chunk


def _make_aligned_sbin_v3(
    strs: list[str],
    structs: list[tuple[str, list[tuple[str, int, int, int]]]],
    enums: dict[str, list[str]],
    objs: list[tuple[int, bytes]],
) -> bytes:
    """Build a minimal valid ARMv7-aligned SBIN v3 blob for unit tests."""
    # Intern strings cleanly
    str_list = list(strs)
    str_map = {s: i for i, s in enumerate(str_list)}

    def intern(s: str) -> int:
        if s not in str_map:
            str_map[s] = len(str_list)
            str_list.append(s)
        return str_map[s]

    # Allocate enum arrays first so ENUM chunk can reference their OIDs
    all_objs = list(objs)
    enum_pairs: list[tuple[int, int]] = []
    for ename, vals in enums.items():
        e_oid = len(all_objs)
        payload = struct.pack("<II", 0x000D, len(vals)) + struct.pack(
            f"<{len(vals)}H", *(intern(v) for v in vals)
        )
        all_objs.append((2, payload))
        enum_pairs.append((intern(ename), e_oid))

    stru_buf = bytearray()
    fiel_buf = bytearray()
    fiel_idx = 0
    for sname, flds in structs:
        stru_buf.extend(struct.pack("<HHH", intern(sname), fiel_idx, len(flds)))
        for fn, ft, fo, fe in flds:
            fiel_buf.extend(struct.pack("<HHHH", intern(fn), ft, fo, fe))
            fiel_idx += 1

    enum_buf = bytearray()
    for ni, oid in enum_pairs:
        enum_buf.extend(struct.pack("<II", ni, oid))

    data_buf = bytearray()
    ohdr_vals: list[int] = []
    for ot, payload in all_objs:
        if ot == 0:
            while (len(data_buf) % 4) != 2:
                data_buf.append(0)
        else:
            while (len(data_buf) % 4) != 0:
                data_buf.append(0)
        ohdr_vals.append((len(data_buf) << 3) | (ot & 7))
        data_buf.extend(payload)
    while (len(data_buf) % 4) != 0:
        data_buf.append(0)

    ohdr_buf = struct.pack(f"<{len(ohdr_vals)}I", *ohdr_vals)

    cdat = bytearray()
    chdr = bytearray()
    for s in str_list:
        raw = s.encode("utf-8") + b"\x00"
        chdr.extend(struct.pack("<II", len(cdat), len(raw) - 1))
        cdat.extend(raw)

    chunks = [
        _pack_chunk(b"STRU", bytes(stru_buf)),
        _pack_chunk(b"FIEL", bytes(fiel_buf)),
        _pack_chunk(b"ENUM", bytes(enum_buf)),
        _pack_chunk(b"OHDR", ohdr_buf),
        _pack_chunk(b"DATA", bytes(data_buf)),
        _pack_chunk(b"CHDR", bytes(chdr)),
        _pack_chunk(b"CDAT", bytes(cdat)),
    ]
    return b"SBIN" + struct.pack("<I", 3) + b"".join(chunks)


def _build_stock_surfaces_v3(count: int = 2) -> bytes:
    flds = [
        ("surfaceid", 20, 0, 0),
        ("type", 18, 4, 0),
        ("super", 20, 8, 0),
        ("description", 20, 10, 0),
        ("texture", 13, 12, 0),
        ("unlock_level", 1, 14, 0),
        ("unlock_event", 20, 16, 0),
        ("thumbnail_override", 13, 18, 0),
        ("model", 13, 20, 0),
        ("buy_price_simoleons", 3, 22, 0),
        ("buy_price_lsp", 3, 24, 0),
        ("abstract", 9, 26, 0),
        ("vertical_tiling", 20, 28, 0),
        ("top_floor", 9, 30, 0),
        ("width", 5, 32, 0),
        ("sort_key", 5, 36, 0),
    ]
    strs = ["", "surfaces"] + [f"WALL_STOCK_{i}" for i in range(count)] + ["tex.m3g"]
    # obj[0] points to obj[1] ("surfaces")
    obj0 = struct.pack("<HH HHHH", 1, 16, 1, 0x0011, 12, 0) + struct.pack("<I", 1)
    rows = bytearray()
    for i in range(count):
        row = bytearray(40)
        struct.pack_into("<H", row, 0, 2 + i)
        struct.pack_into("<I", row, 4, 1)  # WallInterior
        struct.pack_into("<H", row, 12, len(strs) - 1)
        row[26] = 0
        struct.pack_into("<i", row, 36, i)
        rows.extend(row)
    arr_payload = struct.pack("<II", 0x00000010, count) + bytes(rows)
    return _make_aligned_sbin_v3(
        strs,
        [("Surface", flds)],
        {"SurfaceType": ["WallExterior", "WallInterior", "Floor"]},
        [(1, obj0), (2, arr_payload)],
    )


def _build_stock_objects_v3(count: int = 2) -> bytes:
    obj_flds = [
        ("typeid", 20, 0, 0),
        ("supertype", 20, 2, 0),
        ("sort_key", 5, 4, 0),
        ("description", 20, 8, 0),
        ("description_long", 20, 10, 0),
        ("action_icon_path", 13, 12, 0),
        ("inventory_icon_path", 13, 14, 0),
        ("special_icon_path", 13, 16, 0),
        ("buy_category", 19, 20, 0),
        ("buy_category_ext", 19, 24, 1),
        ("sell_category", 19, 28, 0),
        ("sell_category_ext", 19, 32, 1),
        ("occupied_count", 5, 36, 0),
        ("footprint_width", 1, 40, 0),
        ("footprint_height", 1, 41, 0),
        ("footprint_flags", 19, 44, 2),
        ("mesh", 13, 48, 0),
        ("locator", 20, 50, 0),
        ("flags", 19, 52, 3),
        ("build_flags", 19, 56, 4),
        ("interest_points", 17, 60, 0),
        ("interest_point_groups", 17, 64, 0),
        ("actions", 17, 68, 0),
        ("abstract", 9, 72, 0),
        ("extra", 15, 76, 0),
        ("random_interest_points", 9, 80, 0),
        ("motive_adjust_modifier", 10, 84, 0),
        ("unlock_event", 20, 88, 0),
        ("cas_mesh_group", 13, 90, 0),
        ("components", 15, 92, 0),
        ("thumbnail", 15, 96, 0),
        ("interest_point_repositions", 17, 100, 0),
    ]
    thumb_flds = [
        ("yaw", 10, 0, 0),
        ("pitch", 10, 4, 0),
        ("fov", 10, 8, 0),
        ("anim", 13, 12, 0),
        ("root_node", 13, 14, 0),
        ("distance", 10, 16, 0),
    ]
    flags_enum = [f"Flag{i}" for i in range(27)] + ["ExcludeFromHomeStore"]
    enums = {
        "BuyCategory": ["Disabled", "Living", "Dining"],
        "BuyCategoryExt": ["None"],
        "FootprintFlags": ["None"],
        "ObjectFlags": flags_enum,
        "BuildFlags": ["None"],
    }
    strs = ["", "object_types"] + [f"OBJECT_STOCK_{i}" for i in range(count)] + ["mesh.m3g"]
    # obj[0] points to obj[1] ("object_types") array containing OIDs [2..2+count-1]
    obj0 = struct.pack("<HH HHHH", 1, 16, 1, 0x0011, 12, 0) + struct.pack("<I", 1)
    ref_oids = [2 + i for i in range(count)]
    arr_payload = struct.pack("<II", 0x00000011, count) + struct.pack(f"<{count}I", *ref_oids)
    objs: list[tuple[int, bytes]] = [(1, obj0), (2, arr_payload)]
    for i in range(count):
        body = bytearray(104)
        struct.pack_into("<H", body, 0, 2 + i)
        struct.pack_into("<I", body, 20, 1 << 1)  # Living
        struct.pack_into("<H", body, 48, len(strs) - 1)
        struct.pack_into("<I", body, 52, 0)
        struct.pack_into("<I", body, 76, 0xFFFFFFFF)
        struct.pack_into("<I", body, 92, 0xFFFFFFFF)
        struct.pack_into("<I", body, 96, 0xFFFFFFFF)
        objs.append((0, struct.pack("<H", 0) + bytes(body)))
    return _make_aligned_sbin_v3(strs, [("ObjectType", obj_flds), ("Thumbnail", thumb_flds)], enums, objs)


def test_normalize_style_stem_groups_recolors() -> None:
    s1 = normalize_style_stem("OBJECT_SOFA_SCANDI_WHITE_01")
    s2 = normalize_style_stem("OBJECT_SOFA_SCANDI_BLUE_02")
    s3 = normalize_style_stem("WALL_SCANDI_PANEL_PINE_03")
    s4 = normalize_style_stem("WALL_SCANDI_PANEL_GREY_04")
    assert s1 == s2 == "SOFA_SCANDI"
    assert s3 == s4 == "SCANDI_PANEL"
    assert normalize_style_stem("couch_loft_dark_02.m3g") == normalize_style_stem("couch_loft_white_01.m3g")


def test_curate_backported_surfaces_preserves_rows_and_stock() -> None:
    stock = _build_stock_surfaces_v3(count=2)
    extra = [
        {
            "surfaceid": f"WALL_SCANDI_{c}_{n}",
            "type": 1,  # WallInterior
            "super": "",
            "description": f"STR_{c}_{n}",
            "texture": "t.m3g",
            "unlock_level": 1,
            "unlock_event": "",
            "thumbnail_override": "",
            "model": "",
            "buy_price_simoleons": 100,
            "buy_price_lsp": 0,
            "abstract": 0,
            "vertical_tiling": "",
            "width": 0,
            "sort_key": 10 + i,
        }
        for i, (c, n) in enumerate([("WHITE", "01"), ("BLACK", "02"), ("BLUE", "03"), ("GREEN", "04"), ("RED", "05")])
    ]
    patched, added = merge_surfaces_v3(stock, extra)
    assert added == 5

    curated, report = curate_backported_surfaces_v3(patched, stock, max_per_stem=2)
    assert report["stock_rows"] == 2
    assert report["total_rows"] == 7
    assert report["backported_visible"] == 2
    assert report["backported_hidden"] == 3

    validate_v3_sbin_integrity("surfaces.sb", curated)
    rows = SbinDoc(curated).read_inline_array("surfaces")
    assert len(rows) == 7
    assert all(r["abstract"] == 0 for r in rows[:2])
    assert sum(1 for r in rows[2:] if r["abstract"] == 0) == 2
    assert sum(1 for r in rows[2:] if r["abstract"] == 1) == 3

    # Idempotent re-run produces identical visible/hidden counts
    curated2, report2 = curate_backported_surfaces_v3(curated, stock, max_per_stem=2)
    assert report2["backported_visible"] == 2
    assert curated2 == curated


def test_curate_backported_objects_sets_exclude_bit_in_place() -> None:
    stock = _build_stock_objects_v3(count=2)
    extra = [
        {
            "typeid": f"OBJECT_CHAIR_LOFT_{c}",
            "supertype": "",
            "sort_key": 10 + i,
            "description": "",
            "description_long": "",
            "action_icon_path": "",
            "inventory_icon_path": "",
            "special_icon_path": "",
            "buy_category": 1 << 1,  # Living
            "buy_category_ext": 0,
            "sell_category": 0,
            "sell_category_ext": 0,
            "occupied_count": 1,
            "footprint_width": 1,
            "footprint_height": 1,
            "footprint_flags": 0,
            "mesh": f"chair_loft_{c}.m3g",
            "locator": "",
            "flags": 0,
            "build_flags": 0,
            "random_interest_points": 0,
            "motive_adjust_modifier": 1.0,
            "cas_mesh_group": "",
            "thumbnail": None,
            "texture_overrides": [],
        }
        for i, c in enumerate(["WHITE", "BLACK", "RED", "BLUE", "GREEN"])
    ]
    patched, added = merge_objects_v3(stock, extra)
    assert added == 5

    curated, report = curate_backported_objects_v3(patched, stock, max_per_stem=2, max_visible_per_cat=50)
    assert report["stock_rows"] == 2
    assert report["total_rows"] == 7
    assert report["backported_visible"] == 2
    assert report["backported_hidden"] == 3

    validate_v3_sbin_integrity("objects.sb", curated)
    doc = SbinDoc(curated)
    arr_oid, _ = doc.find_root_array_oid("object_types")
    oids = doc.read_obj_ref_array_oids(arr_oid)
    assert len(oids) == 7
    records = [doc.read_struct_at(doc.obj_bounds(o)[0])[1] for o in oids]
    assert all((r["flags"] & EXCLUDE_FROM_HOME_STORE_MASK) == 0 for r in records[:2])
    assert sum(1 for r in records[2:] if (r["flags"] & EXCLUDE_FROM_HOME_STORE_MASK) == 0) == 2
    assert sum(1 for r in records[2:] if (r["flags"] & EXCLUDE_FROM_HOME_STORE_MASK) != 0) == 3

    curated2, _ = curate_backported_objects_v3(curated, stock, max_per_stem=2, max_visible_per_cat=50)
    assert curated2 == curated
