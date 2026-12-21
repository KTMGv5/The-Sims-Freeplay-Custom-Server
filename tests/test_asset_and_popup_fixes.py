"""Tests for SBIN animation channel stripping, M3G normal/merge fixes, audio/snow fallbacks, and native popups."""

from __future__ import annotations

import struct
import zlib
from pathlib import Path

from fastapi.testclient import TestClient
from PIL import Image

from sfp_server.app import create_app
from sfp_server.cdn.converter import build_empty_im4m3g, build_silent_mp3, encode_im3m3g_texture
from sfp_server.cdn.m3g import (
    _decode_index_buffer,
    _extract_skinned_mesh,
    _group_name,
    _parse_submesh,
    build_im4m3g,
    merge_m3g_character_submeshes,
    parse_im4m3g_objects,
    strip_m3g_vertex_normals,
    validate_im4m3g_references,
)
from sfp_server.cdn.sbin import (
    _ANIM_ENC_PACKED_SIZES,
    fnv1_32,
    load_channelmap_keys,
    parse_sbin_chunks,
    serialize_sbin,
    strip_unmapped_animation_channels,
)
from sfp_server.config import ServerSettings
from sfp_server.storage import ServerStorage
from tests.conftest import sbin_strings


def _build_synthetic_channelmap(keys: list[tuple[str, int, int, str]]) -> bytes:
    strs = ["", "AnimationChannel", "target", "id_hash", "encoding", "property", "property_name"]
    for t, _h, _p, pn in keys:
        if t not in strs:
            strs.append(t)
        if pn not in strs:
            strs.append(pn)
    sidx = {s: i for i, s in enumerate(strs)}
    chdr, cdat = sbin_strings(strs)

    stru = struct.pack("<HHH", sidx["AnimationChannel"], 0, 5)
    fiel = b"".join(
        struct.pack("<HHHH", sidx[name], typ, off, 0)
        for name, typ, off in (
            ("target", 13, 0),
            ("id_hash", 5, 4),
            ("encoding", 18, 8),
            ("property", 18, 12),
            ("property_name", 13, 16),
        )
    )
    ohdr = [0]
    data = bytearray(4)
    for t, h, p, pn in keys:
        while len(data) % 4:
            data.append(0)
        ohdr.append((len(data) << 3) | 0)
        data.extend(struct.pack("<HIIIII", 0, sidx[t], h, 2, p, sidx[pn]))
    return serialize_sbin(
        3,
        [
            (b"ENUM", b""),
            (b"STRU", stru),
            (b"FIEL", fiel),
            (b"OHDR", struct.pack(f"<{len(ohdr)}I", *ohdr)),
            (b"DATA", bytes(data)),
            (b"CHDR", chdr),
            (b"CDAT", cdat),
        ],
    )


def _build_synthetic_animation(channels: list[tuple[str, int, int, int, str]]) -> bytes:
    strs = [
        "",
        "AnimationChannel",
        "InterleavedAnimationSource",
        "target",
        "id_hash",
        "encoding",
        "property",
        "property_name",
        "packets",
        "snapshots",
        "snapshot_count",
        "channels",
    ]
    for t, _h, _e, _p, pn in channels:
        if t not in strs:
            strs.append(t)
        if pn not in strs:
            strs.append(pn)
    sidx = {s: i for i, s in enumerate(strs)}
    chdr, cdat = sbin_strings(strs)

    stru = struct.pack("<HHHHHH", sidx["AnimationChannel"], 0, 5, sidx["InterleavedAnimationSource"], 5, 4)
    fiel = b"".join(
        struct.pack("<HHHH", sidx[name], typ, off, 0)
        for name, typ, off in (
            ("target", 13, 0),
            ("id_hash", 5, 4),
            ("encoding", 18, 8),
            ("property", 18, 12),
            ("property_name", 13, 16),
            ("packets", 22, 0),
            ("snapshots", 22, 4),
            ("snapshot_count", 5, 8),
            ("channels", 17, 12),
        )
    )

    # Initial frame + packets for each channel + EOF sentinel
    pkts = bytearray()
    for cid, (_t, _h, enc, _p, _pn) in enumerate(channels):
        pkts.extend(struct.pack("<f", 0.0) + (b"\x01" * _ANIM_ENC_PACKED_SIZES[enc]))
    pkt_offs: list[int] = []
    for cid, (_t, _h, enc, _p, _pn) in enumerate(channels):
        pkt_offs.append(len(pkts))
        pkts.extend(struct.pack("<Hf", cid, 0.5) + (b"\x02" * _ANIM_ENC_PACKED_SIZES[enc]))
    pkts.extend(b"\xff\xff")

    # 1 snapshot: 1 timestamp float + old_cnt k0 + old_cnt k1
    snaps = bytearray(struct.pack("<f", 0.4))
    snaps.extend(struct.pack(f"<{len(channels)}I", *pkt_offs))
    snaps.extend(struct.pack(f"<{len(channels)}I", *pkt_offs))

    data = bytearray(4)
    obj1_off = len(data)
    data.extend(struct.pack("<HIIII", 1, 0, 1, 1, 2))  # InterleavedAnimationSource
    while len(data) % 4:
        data.append(0)
    obj2_off = len(data)
    data.extend(struct.pack("<II", (0 << 16) | 16, len(channels)))
    for t, h, enc, prop, pn in channels:
        data.extend(struct.pack("<IIIII", sidx[t], h, enc, prop, sidx[pn]))
    while len(data) % 4:
        data.append(0)
    obj3_off = len(data)
    data.extend(struct.pack("<II", 5, 99))

    ohdr = struct.pack("<IIII", 0, (obj1_off << 3) | 0, (obj2_off << 3) | 2, (obj3_off << 3) | 0)

    barg = bytearray(pkts)
    while len(barg) % 16:
        barg.append(0)
    sn_off = len(barg)
    barg.extend(snaps)
    while len(barg) % 16:
        barg.append(0)
    bulk = struct.pack("<IIII", 0, len(pkts), sn_off, len(snaps))

    return serialize_sbin(
        3,
        [
            (b"ENUM", b""),
            (b"STRU", stru),
            (b"FIEL", fiel),
            (b"OHDR", ohdr),
            (b"DATA", bytes(data)),
            (b"CHDR", chdr),
            (b"CDAT", cdat),
            (b"BULK", bulk),
            (b"ALGN", b""),
            (b"BARG", bytes(barg)),
        ],
    )


def _make_group(name: str, child_ids: tuple[int, ...] = ()) -> bytes:
    nb = name.encode("ascii")
    return (
        struct.pack("<IIIII", 0, fnv1_32(nb), 0, 1, 0)
        + struct.pack("<I", len(nb))
        + nb
        + b"\x00\x00\x01\x00\xff\xff\xff\xff\xff\x00"
        + struct.pack("<I", len(child_ids))
        + (struct.pack(f"<{len(child_ids)}I", *child_ids) if child_ids else b"")
    )


def _make_appearance(cm_id: int, pm_id: int) -> bytes:
    return (b"\x00" * 17) + struct.pack("<IIII", cm_id, 0, pm_id, 0) + (b"\x00" * 4)


def _make_character_m3g(
    *,
    bones: list[str],
    submeshes: dict[str, list[tuple[float, float, float, int]]],
    with_normals: bool = True,
) -> bytes:
    """Build a valid synthetic `IM4M3G` character model for testing."""
    objs: list[tuple[int, bytes]] = [(0, b"\x01\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00")]

    # Group nodes for bones (IDs 2 .. 1+len(bones))
    bone_ids: list[int] = []
    for bn in bones:
        objs.append((9, _make_group(bn)))
        bone_ids.append(len(objs))
    objs.append((9, _make_group("skel_root")))
    skel_id = len(objs)

    all_pts: list[tuple[float, float, float]] = []
    all_bi: list[int] = []
    ib_lists: list[tuple[str, list[int]]] = []
    for sname, verts in submeshes.items():
        base = len(all_pts)
        for x, y, z, bslot in verts:
            all_pts.append((x, y, z))
            all_bi.append(bslot)
        ib_lists.append((sname, list(range(base, base + len(verts)))))

    vcnt = len(all_pts)
    pos_raw = b"".join(struct.pack("<hhh", int(x * 100), int(y * 100), int(z * 100)) for x, y, z in all_pts)
    norm_raw = b"\x00\x7f\x00" * vcnt
    uv_raw = b"".join(struct.pack("<hh", 1000, 2000) for _ in all_pts)
    bi_raw = b"".join(struct.pack("<BBBB", bi, 0, 0, 0) for bi in all_bi)
    bw_raw = b"".join(struct.pack("<BBBB", 255, 0, 0, 0) for _ in all_bi)

    def _va(csz: int, ccnt: int, raw: bytes) -> int:
        objs.append((20, (b"\x00" * 16) + struct.pack("<BBBH", csz, ccnt, 0, vcnt) + raw))
        return len(objs)

    pos_id = _va(2, 3, pos_raw)
    norm_id = _va(1, 3, norm_raw) if with_normals else 0
    uv_id = _va(2, 2, uv_raw)
    bi_id = _va(1, 4, bi_raw)
    bw_id = _va(1, 4, bw_raw)

    vb = bytearray(80)
    struct.pack_into("<I", vb, 16, 0xFFFFFFFF)
    struct.pack_into("<I3ffI", vb, 20, pos_id, 0.0, 0.0, 0.0, 0.01, norm_id)
    struct.pack_into("<II3ff", vb, 48, 0xFFFFFFFF, uv_id, 0.0, 0.0, 0.0, 0.0001)
    objs.append((21, bytes(vb)))
    vb_id = len(objs)

    sub_ids: list[int] = []
    for sname, idxs in ib_lists:
        objs.append((101, (b"\x00" * 16) + struct.pack("<BI", 0x82, len(idxs)) + struct.pack(f"<{len(idxs)}H", *idxs) + struct.pack("<I", len(idxs) // 3)))
        ib_id = len(objs)
        objs.append((6, b"\x00" * 36))
        cm_id = len(objs)
        objs.append((8, b"\x00" * 22))
        pm_id = len(objs)
        objs.append((3, _make_appearance(cm_id, pm_id)))
        app_id = len(objs)
        nb = sname.encode("ascii")
        objs.append((100, (b"\x00" * 12) + struct.pack("<III", 1, 0, len(nb)) + nb + struct.pack("<II", ib_id, app_id)))
        sub_ids.append(len(objs))

    sm_payload = (
        struct.pack("<IIIIII", 0, 0, 0, 1, 0, 13)
        + b"SkinnedMesh-1"
        + b"\x00\x00\x01\x00\xff\xff\xff\xff\xff\x00"
        + struct.pack("<II", vb_id, len(sub_ids))
        + struct.pack(f"<{len(sub_ids)}I", *sub_ids)
        + struct.pack("<IIII", skel_id, bi_id, bw_id, len(bone_ids))
        + struct.pack(f"<{len(bone_ids)}I", *bone_ids)
    )
    objs.append((16, sm_payload))
    sm_id = len(objs)
    objs.append((9, _make_group("mesh_group", (sm_id,))))
    parent_gid = len(objs)
    objs.append((9, _make_group("scene_root", (parent_gid,))))
    return build_im4m3g(objs, compress=False)


def test_strip_unmapped_animation_channels_compacts_packets_and_snapshots() -> None:
    cm = _build_synthetic_channelmap([("J_head", 11, 1, ""), ("J_pelvis", 22, 0, "")])
    keys = load_channelmap_keys(cm)
    assert keys == {("J_head", 11, 1, ""), ("J_pelvis", 22, 0, "")}

    anim = _build_synthetic_animation(
        [
            ("J_head", 11, 5, 1, ""),       # mapped (kept -> cid 0)
            ("J_belly", 99, 2, 0, ""),      # unmapped (dropped)
            ("J_pelvis", 22, 2, 0, ""),     # mapped (kept -> cid 1)
        ]
    )
    stripped = strip_unmapped_animation_channels(anim, keys)
    assert stripped != anim
    assert strip_unmapped_animation_channels(stripped, keys) == stripped  # idempotent

    ver, chs = parse_sbin_chunks(stripped)
    assert ver == 3
    ch = {c.tag: c.payload for c in chs}
    ohdr, db = ch[b"OHDR"], ch[b"DATA"]
    off1 = struct.unpack_from("<I", ohdr, 4)[0] >> 3
    _, pk_i, sn_i, sn_cnt, ch_oid = struct.unpack_from("<HIIII", db, off1)
    assert sn_cnt == 1
    off_ch = struct.unpack_from("<I", ohdr, ch_oid * 4)[0] >> 3
    _, new_cnt = struct.unpack_from("<II", db, off_ch)
    assert new_cnt == 2

    # Unrelated subsequent object#3 must remain readable at its shifted OHDR offset!
    off3 = struct.unpack_from("<I", ohdr, 3 * 4)[0] >> 3
    assert struct.unpack_from("<II", db, off3) == (5, 99)

    bulk = list(struct.iter_unpack("<II", ch[b"BULK"]))
    barg = ch[b"BARG"]
    pkts = barg[bulk[pk_i][0] : bulk[pk_i][0] + bulk[pk_i][1]]
    snaps = barg[bulk[sn_i][0] : bulk[sn_i][0] + bulk[sn_i][1]]

    # Walk compacted initial block (cid0 compquat=4+4, cid1 float3=4+12 -> 24B) + 2 packets + 0xFFFF
    assert pkts[-2:] == b"\xff\xff"
    pos = (4 + 4) + (4 + 12)
    valid_offs = set()
    cids_seen = []
    for enc in (5, 2):
        valid_offs.add(pos)
        cid = struct.unpack_from("<H", pkts, pos)[0]
        cids_seen.append(cid)
        pos += 6 + _ANIM_ENC_PACKED_SIZES[enc]
    assert cids_seen == [0, 1]
    assert pos + 2 == len(pkts)

    assert len(snaps) == 4 + 2 * 2 * 4
    offs = struct.unpack_from("<4I", snaps, 4)
    assert all(o in valid_offs for o in offs)


def test_strip_m3g_normals_and_merge_character_submeshes() -> None:
    base = _make_character_m3g(
        bones=["J_pelvis", "J_head", "J_jaw"],
        submeshes={"M_teen_torso": [(0.0, 1.0, 0.0, 0), (1.0, 1.0, 0.0, 0), (0.0, 2.0, 0.0, 0)]},
        with_normals=True,
    )
    donor_heads = _make_character_m3g(
        bones=["J_head", "J_jaw"],
        submeshes={"M_female_teen_naked_head_default": [(0.0, 5.5, 0.1, 0), (0.2, 5.8, 0.1, 1), (-0.2, 5.8, 0.1, 0)]},
        with_normals=True,
    )

    stripped = strip_m3g_vertex_normals(base)
    assert validate_im4m3g_references(stripped) == []
    stripped_objs = parse_im4m3g_objects(stripped)
    for ot, od in stripped_objs:
        if ot == 21:
            pos_id = struct.unpack_from("<I", od, 20)[0]
            norm_id, col_id = struct.unpack_from("<II", od, 40)
            assert norm_id == 0
            assert col_id != 0
            assert stripped_objs[col_id - 1][0] == 20
            col_od = stripped_objs[col_id - 1][1]
            pos_vcnt = struct.unpack_from("<H", stripped_objs[pos_id - 1][1], 19)[0]
            assert col_od[16:19] == b"\x01\x04\x00"
            assert struct.unpack_from("<H", col_od, 19)[0] == pos_vcnt
            assert col_od[21 : 21 + pos_vcnt * 4] == b"\xff\xff\xff\xff" * pos_vcnt

    merged = merge_m3g_character_submeshes(
        base,
        [(donor_heads, {"M_female_teen_naked_head_default": ("USERID_SF_HEAD", None)})],
    )
    assert validate_im4m3g_references(merged) == []

    objs = parse_im4m3g_objects(merged)
    sm = _extract_skinned_mesh(objs)
    new_sm_id = sm.sm_idx + 1
    assert all(1 <= sid < new_sm_id for sid in sm.sub_ids)

    vb_od = objs[sm.vb_id - 1][1]
    norm_id, col_id = struct.unpack_from("<II", vb_od, 40)
    assert norm_id == 0  # normals cleared
    assert col_id != 0
    assert objs[col_id - 1][0] == 20
    col_od = objs[col_id - 1][1]
    assert col_od[16:19] == b"\x01\x04\x00"
    assert struct.unpack_from("<H", col_od, 19)[0] == 6
    assert col_od[21 : 21 + 6 * 4] == b"\xff\xff\xff\xff" * 6

    sub_names = [_parse_submesh(objs[sid - 1][1])[0] for sid in sm.sub_ids]
    assert sub_names == ["M_teen_torso", "USERID_SF_HEAD"]
    # Post-SkinnedMesh Groups had their child IDs shifted by +delta (4 objects inserted)
    mesh_group_od = objs[sm.sm_idx + 1][1]
    scene_root_od = objs[sm.sm_idx + 2][1]
    assert _group_name(mesh_group_od) == "mesh_group"
    assert _group_name(scene_root_od) == "scene_root"
    assert struct.unpack_from("<II", mesh_group_od, len(mesh_group_od) - 8) == (1, new_sm_id)
    assert struct.unpack_from("<II", scene_root_od, len(scene_root_od) - 8) == (1, new_sm_id + 1)

    # Head vertex bounds & bone indices valid
    vcnt = struct.unpack_from("<H", objs[struct.unpack_from("<I", vb_od, 20)[0] - 1][1], 19)[0]
    assert vcnt == 6
    for sid in sm.sub_ids:
        _, ib_id, _ = _parse_submesh(objs[sid - 1][1])
        assert max(_decode_index_buffer(objs[ib_id - 1][1])) < vcnt


def test_validate_im4m3g_rejects_orphaned_vertex_array() -> None:
    base = _make_character_m3g(
        bones=["J_pelvis"],
        submeshes={"M_teen_torso": [(0.0, 1.0, 0.0, 0), (1.0, 1.0, 0.0, 0), (0.0, 2.0, 0.0, 0)]},
        with_normals=True,
    )
    broken_objs: list[tuple[int, bytes]] = []
    for ot, od in parse_im4m3g_objects(base):
        if ot == 21:
            buf = bytearray(od)
            struct.pack_into("<I", buf, 40, 0)  # Drop normals without rebinding colors
            od = bytes(buf)
        broken_objs.append((ot, od))
    broken = build_im4m3g(broken_objs, compress=False)
    errs = validate_im4m3g_references(broken)
    assert errs
    assert any("Expected 1 root object" in err for err in errs)


def test_build_empty_im4m3g_valid_im4_layout() -> None:
    raw = build_empty_im4m3g("object_bistro_table")
    assert validate_im4m3g_references(raw) == []
    objs = parse_im4m3g_objects(raw)
    assert len(objs) == 2
    assert objs[0][0] == 0
    assert objs[1][0] == 9
    assert _group_name(objs[1][1]) == "object_bistro_table"


def test_silent_mp3_and_snow_overlay_fallback() -> None:
    mp3 = build_silent_mp3()
    assert len(mp3) == 1250 * 192
    assert mp3[:4] == b"\xff\xf3\x84\x64"
    assert mp3[21:25] == b"Info"
    assert struct.unpack_from(">II", mp3, 29) == (1250, 240000)

    try:
        from tools.convert_dlc_assets import _build_missing_texture_fallback
    except ImportError:
        _build_missing_texture_fallback = None

    if _build_missing_texture_fallback is not None:
        m3g_bytes, status = _build_missing_texture_fallback(
            "/published.texture_pvrtc/textures_overlay/snow/texture_wizard_playerhouse.m3g",
            {},
            256,
        )
        assert status == "fallback_transparent_overlay_m3g"
        expected = encode_im3m3g_texture(Image.new("RGBA", (16, 16), (0, 0, 0, 0)), mode="pvrtc4", max_dim=16)
        assert m3g_bytes == expected
        tl = struct.unpack_from("<I", m3g_bytes, 13)[0]
        sec = zlib.decompress(m3g_bytes[21 : 21 + tl - 13]) if m3g_bytes[12] == 1 else m3g_bytes[21 : 21 + tl - 13]
        pp = 0
        while pp + 5 <= len(sec):
            ot = sec[pp]
            ol = struct.unpack_from("<I", sec, pp + 1)[0]
            if ot == 10:
                assert sec[pp + 5 + ol - 128 : pp + 5 + ol] == (b"\x00" * 128)  # 0 alpha across 16x16 PVRTC4
                break
            pp += 5 + ol


def test_native_announcement_html_stripping_and_poll(tmp_path: Path) -> None:
    assert (
        ServerStorage.strip_html_to_plain("<h2>Update!</h2><p>Line 1<br>Line 2 &amp; more</p>")
        == "Update!\nLine 1\nLine 2 & more"
    )

    cfg = ServerSettings(data_dir=tmp_path / "data", assets_dir=tmp_path / "assets", certs_dir=tmp_path / "certs")
    with TestClient(create_app(cfg)) as client:
        reg1 = client.post("/private/register", json={"username": "ann_u1", "password": "pw1234"}).json()
        reg2 = client.post("/private/register", json={"username": "ann_u2", "password": "pw1234"}).json()
        tok1 = reg1["account"]["auth_token"]
        tok2 = reg2["account"]["auth_token"]

        # Broadcast message with no member_id delivers once to each account via poll or /private/me
        r = client.post("/admin/messages", json={"title": "Maintenance", "body": "<p>Fixed Wizard & Teens!</p>"})
        assert r.status_code == 200

        p1 = client.get("/private/announcements/poll", params={"token": tok1}).json()
        assert p1["announcement"]["title"] == "Maintenance"
        assert p1["announcement"]["body"] == "Fixed Wizard & Teens!"

        p1_again = client.get("/private/announcements/poll", params={"token": tok1}).json()
        assert p1_again["announcement"] is None

        me2 = client.get("/private/me", params={"token": tok2}).json()
        assert me2["announcement"]["title"] == "Maintenance"
        assert me2["announcement"]["body"] == "Fixed Wizard & Teens!"
