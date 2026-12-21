"""Unit & integration tests for Firemonkeys DLC asset packs and CDN HTTP Range routes."""

from __future__ import annotations

import struct
from pathlib import Path

from fastapi.testclient import TestClient

from sfp_server.app import create_app
from sfp_server.cdn.pack import (
    DJB2_MOD,
    DJB2_SEED,
    asset_path_hash,
    build_pack_from_files,
    parse_asset_list_bytes,
    parse_asset_list_file,
    verify_pack_file,
)
from sfp_server.cdn.routes import _safe_join
from sfp_server.cdn.sbin import (
    build_empty_manifest_sb,
    convert_sbin_event_buildable_costs_to_simoleons,
    fnv1_32,
    parse_sbin_chunks,
    patch_sbin_community_event_buildables,
    serialize_sbin,
)
from tests.conftest import make_settings, sbin_strings


def test_djb2_asset_path_hash() -> None:
    sample = "data/textures/grass.pvr"
    expected = DJB2_SEED
    for b in sample.encode("utf-8"):
        expected = (((expected << 5) + expected) + b) & 0xFFFFFFFF
    expected %= DJB2_MOD

    assert asset_path_hash(sample) == expected
    assert asset_path_hash(sample.encode("utf-8")) == expected
    assert 0 <= expected < DJB2_MOD


def test_build_parse_and_verify_pack(tmp_path: Path) -> None:
    files = [
        ("assets/item_a.bin", b"alpha payload 12345"),
        ("assets/nested/item_b.bin", bytes(range(64))),
    ]
    list_bytes, pack_bytes = build_pack_from_files(files)

    manifest = parse_asset_list_bytes(list_bytes, name="asset_list_test.txt")
    assert len(manifest.entries) == 2
    assert manifest.total_pack_bytes == len(pack_bytes)
    assert manifest.entries[0].pack_offset == 0
    assert manifest.entries[1].pack_offset == 8 + len(files[0][1])

    list_path = tmp_path / "asset_list_test.txt"
    pack_path = tmp_path / manifest.pack_filename
    list_path.write_bytes(list_bytes)
    pack_path.write_bytes(pack_bytes)

    parsed_from_disk = parse_asset_list_file(list_path)
    assert parsed_from_disk == manifest
    assert verify_pack_file(manifest, pack_path) == []

    # Corrupt payload byte -> MD5 mismatch
    bad_payload = bytearray(pack_bytes)
    bad_payload[10] ^= 0xFF
    bad_payload_path = tmp_path / "bad_payload.bin"
    bad_payload_path.write_bytes(bad_payload)
    errs = verify_pack_file(manifest, bad_payload_path)
    assert any("md5" in e for e in errs)

    # Corrupt header hash -> hash mismatch
    bad_hash = bytearray(pack_bytes)
    bad_hash[0] ^= 0x01
    bad_hash_path = tmp_path / "bad_hash.bin"
    bad_hash_path.write_bytes(bad_hash)
    errs = verify_pack_file(manifest, bad_hash_path)
    assert any("header hash" in e for e in errs)

    # Truncated pack -> size mismatch
    trunc_path = tmp_path / "trunc.bin"
    trunc_path.write_bytes(pack_bytes[:-5])
    errs = verify_pack_file(manifest, trunc_path)
    assert any("Size mismatch" in e for e in errs)


def test_cdn_manifest_range_and_host_fallbacks(tmp_path: Path) -> None:
    cfg = make_settings(tmp_path)
    cfg.ensure_dirs()

    # Path traversal helper guard
    assert _safe_join(cfg.assets_dir / "fm-0036", "../secret.txt") is None
    assert _safe_join(cfg.assets_dir / "fm-0036", "") is None

    with TestClient(create_app(cfg)) as client:
        # Missing manifest_400 cleanly returns 404 (no datapush update)
        assert client.get("/fm-0036/manifest_400").status_code == 404

        # Populate manifest, pack, skumasset, and adc files
        manifest_file = cfg.assets_dir / "fm-0036" / "manifest_400"
        manifest_file.write_bytes(b"manifest-content-v400")

        pack_data = bytes(range(100))
        pack_file = cfg.assets_dir / "fm-0036" / "deadbeefdeadbeefdeadbeefdeadbeef.bin"
        pack_file.write_bytes(pack_data)

        skum_file = cfg.assets_dir / "skumasset" / "gameasset" / "promo.txt"
        skum_file.write_bytes(b"skum-promo")

        adc_file = cfg.assets_dir / "adc" / "campaign.json"
        adc_file.write_bytes(b'{"ok":true}')

        # Manifest 200 + If-Modified-Since -> 304
        r_man = client.get("/fm-0036/manifest_400")
        assert r_man.status_code == 200
        assert r_man.content == b"manifest-content-v400"
        last_mod = r_man.headers["last-modified"]
        r_304 = client.get("/fm-0036/manifest_400", headers={"If-Modified-Since": last_mod})
        assert r_304.status_code == 304

        # HEAD + full GET + Range requests on .bin pack
        pack_url = "/fm-0036/deadbeefdeadbeefdeadbeefdeadbeef.bin"
        r_head = client.head(pack_url)
        assert r_head.status_code == 200
        assert r_head.headers["accept-ranges"] == "bytes"
        assert r_head.headers["content-length"] == "100"
        assert r_head.content == b""

        r_part = client.get(pack_url, headers={"Range": "bytes=0-15"})
        assert r_part.status_code == 206
        assert r_part.headers["content-range"] == "bytes 0-15/100"
        assert r_part.content == pack_data[0:16]

        r_open = client.get(pack_url, headers={"Range": "bytes=90-"})
        assert r_open.status_code == 206
        assert r_open.headers["content-range"] == "bytes 90-99/100"
        assert r_open.content == pack_data[90:100]

        r_suffix = client.get(pack_url, headers={"Range": "bytes=-10"})
        assert r_suffix.status_code == 206
        assert r_suffix.headers["content-range"] == "bytes 90-99/100"
        assert r_suffix.content == pack_data[90:100]

        r_oos = client.get(pack_url, headers={"Range": "bytes=500-600"})
        assert r_oos.status_code == 416
        assert r_oos.headers["content-range"] == "bytes */100"

        r_bad = client.get(pack_url, headers={"Range": "bytes=nope"})
        assert r_bad.status_code == 416

        # Staging alias
        assert client.get(f"/stage{pack_url}").content == pack_data

        # SKUM & fallback to fm-0036
        assert client.get("/skumasset/gameasset/promo.txt").content == b"skum-promo"
        assert client.get("/skumasset/gameasset/manifest_400").content == b"manifest-content-v400"

        # ADC direct route + multi-domain Host-aware fallback
        assert client.get("/adc/campaign.json").content == b'{"ok":true}'
        r_adc_host = client.get("/campaign.json", headers={"Host": "cdn.adc.eamobile.com"})
        assert r_adc_host.status_code == 200
        assert r_adc_host.content == b'{"ok":true}'

        # Synthetic clean-room SBIN v3 simsfree/data/manifest.sb returns 200 automatically
        r_msb = client.get("/skumasset/gameasset/simsfree/data/manifest.sb")
        assert r_msb.status_code == 200
        assert r_msb.content == build_empty_manifest_sb()
        assert r_msb.content.startswith(b"SBIN\x03\x00\x00\x00")

        # Multi-chunk (>64 KiB) streaming full GET & Range 206
        large_data = bytes((i % 251) for i in range(150_000))
        large_file = cfg.assets_dir / "fm-0036" / "11112222333344445555666677778888.bin"
        large_file.write_bytes(large_data)
        large_url = "/fm-0036/11112222333344445555666677778888.bin"
        r_full = client.get(large_url)
        assert r_full.status_code == 200
        assert r_full.content == large_data
        r_slice = client.get(large_url, headers={"Range": "bytes=60000-139999"})
        assert r_slice.status_code == 206
        assert r_slice.headers["content-range"] == "bytes 60000-139999/150000"
        assert r_slice.content == large_data[60000:140000]


def test_sbin_v3_empty_manifest_structure() -> None:
    raw = build_empty_manifest_sb()
    magic, version = struct.unpack_from("<4sI", raw, 0)
    assert magic == b"SBIN"
    assert version == 3

    pos = 8
    chunks: dict[str, bytes] = {}
    while pos < len(raw):
        tag, size, expected_hash = struct.unpack_from("<4sII", raw, pos)
        payload = raw[pos + 12 : pos + 12 + size]
        assert fnv1_32(payload) == expected_hash
        chunks[tag.decode("ascii")] = payload
        pos += 12 + (size if tag == b"CDAT" else ((size + 3) & ~3))

    assert list(chunks.keys()) == ["ENUM", "STRU", "FIEL", "OHDR", "DATA", "CHDR", "CDAT"]
    ohdr = struct.unpack("<II", chunks["OHDR"])
    assert ohdr == ((0 << 3) | 1, (28 << 3) | 2)
    # Verify empty files array header: elem_type == 0x0f (dynamic table), count == 0
    assert struct.unpack_from("<II", chunks["DATA"], 28) == (0x0000000F, 0)
    assert chunks["CDAT"] == b"\x00version\x00files\x00\x00"
    assert len(chunks["CDAT"]) % 4 == 0


def test_patch_sbin_community_event_buildables_in_place() -> None:
    strs = [
        "",
        "community_event_resources",
        "only_build_during_community_event",
        "construction_layout",
        "EVENT_TROPICAL_ISLAND",
        "_hud_construct_monument_build_ces",
        "_hud_construct_building_build",
    ]
    chdr, cdat = sbin_strings(strs)

    # Synthetic ot=1 dict with 3 entries using exact SBIN v3 <HHHH header layout:
    # entry 0 @4:  (k=1 community_event_resources, ft=0x0d, voff=12, fe=0) -> u16 4 (len 2, next @14)
    # entry 1 @14: (k=2 only_build_during_community_event, ft=0x09, voff=22, fe=0) -> u8 1 + pad (next @24)
    # entry 2 @24: (k=3 construction_layout, ft=0x0d, voff=32, fe=0) -> u16 5 (next @34, pad to 36)
    dict_bytes = bytearray()
    dict_bytes.extend(struct.pack("<HH", 3, 34))
    dict_bytes.extend(struct.pack("<HHHHH", 1, 0x0D, 12, 0, 4))
    dict_bytes.extend(struct.pack("<HHHHBB", 2, 0x09, 22, 0, 1, 0))
    dict_bytes.extend(struct.pack("<HHHHH", 3, 0x0D, 32, 0, 5))
    dict_bytes.extend(b"\x00\x00")

    raw = serialize_sbin(
        3,
        [
            (b"ENUM", b""),
            (b"STRU", b""),
            (b"FIEL", b""),
            (b"OHDR", struct.pack("<I", (0 << 3) | 1)),
            (b"DATA", bytes(dict_bytes)),
            (b"CHDR", chdr),
            (b"CDAT", cdat),
        ],
    )
    patched, count = patch_sbin_community_event_buildables(raw)
    assert count == 3
    assert len(patched) == len(raw)

    _ver, chunks = parse_sbin_chunks(patched)
    ch = {c.tag: c.payload for c in chunks}
    data = ch[b"DATA"]
    assert struct.unpack_from("<H", data, 12)[0] == 0
    assert data[22] == 0
    assert struct.unpack_from("<H", data, 32)[0] == 6  # _hud_construct_building_build


def test_convert_sbin_event_buildable_costs_to_simoleons_in_place() -> None:
    strs = [
        "",
        "BuildableLot",
        "requirements",
        "town_value",
        "Requirement",
        "req_type",
        "count",
        "resourceid",
        "EVENT_RESOURCE_1",
        "EVENT_RESOURCE_2",
    ]
    chdr, cdat = sbin_strings(strs)

    stru = struct.pack("<HHH", 1, 0, 2) + struct.pack("<HHH", 4, 2, 3)
    fiel = b"".join(
        [
            struct.pack("<HHHH", 2, 0x11, 0, 0),  # BuildableLot.requirements @0
            struct.pack("<HHHH", 3, 0x05, 4, 0),  # BuildableLot.town_value @4
            struct.pack("<HHHH", 5, 0x12, 0, 0),  # Requirement.req_type @0
            struct.pack("<HHHH", 6, 0x05, 4, 0),  # Requirement.count @4
            struct.pack("<HHHH", 7, 0x14, 8, 0),  # Requirement.resourceid @8
        ]
    )

    # obj#0 (ot=0): BuildableLot referencing arr#1, town_value=25000 (len=12 padded)
    obj0 = struct.pack("<H", 0) + struct.pack("<Ii", 1, 25000) + b"\x00\x00"
    # obj#1 (ot=2): array of 2 Requirement structs (elem_type = (1<<16)|0x10)
    elem_type = (1 << 16) | 0x10
    obj1 = (
        struct.pack("<II", elem_type, 2)
        + struct.pack("<IiHH", 5, 8000, 8, 0)
        + struct.pack("<IiH", 5, 2000, 9)
    )
    data = obj0 + obj1
    ohdr = struct.pack("<II", (0 << 3) | 0, (len(obj0) << 3) | 2)

    raw = serialize_sbin(
        3,
        [
            (b"ENUM", b""),
            (b"STRU", stru),
            (b"FIEL", fiel),
            (b"OHDR", ohdr),
            (b"DATA", data),
            (b"CHDR", chdr),
            (b"CDAT", cdat),
        ],
    )
    patched, converted = convert_sbin_event_buildable_costs_to_simoleons(raw)
    assert converted == 1
    assert len(patched) == len(raw)

    _ver, chunks = parse_sbin_chunks(patched)
    ch = {c.tag: c.payload for c in chunks}
    new_data = ch[b"DATA"]
    off1 = len(obj0)
    et_after, cnt_after = struct.unpack_from("<II", new_data, off1)
    assert et_after == elem_type
    assert cnt_after == 1
    rt, amt, rid = struct.unpack_from("<IiH", new_data, off1 + 8)
    assert (rt, amt, rid) == (1, 25000, 0)

