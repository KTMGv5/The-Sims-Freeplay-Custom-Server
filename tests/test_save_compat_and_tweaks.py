"""Unit and integration tests for Cross-Version Save Compat, Game Tweaks, and Reward Packs."""

from __future__ import annotations

import base64
import hashlib
import re
import struct
import zlib
from pathlib import Path
from urllib.parse import urlparse

import pytest
from fastapi.testclient import TestClient

from sfp_server.app import create_app
from sfp_server.cdn.game_tweaks import (
    BASE_TWEAK_FILES,
    GAME_TWEAK_PRESETS,
    _unpack_pack_map,
    normalize_tweaks_config,
    patch_actions_sb,
    patch_aging_sb,
    patch_branding_strings_sb,
    patch_buildable_lots_sb,
    patch_careers_sb,
    patch_construction_pricing_sb,
    patch_killswitch_sb,
    patch_motives_sb,
    patch_specials_store_sb,
    patch_tweaks_sb,
    patch_vip_sb,
)
from sfp_server.cdn.homestore_opt import validate_v3_sbin_integrity
from sfp_server.cdn.sbin import parse_sbin_chunks, serialize_sbin
from sfp_server.cloudcell.blob import BinaryReader, BinaryWriter, double_box, double_unbox
from sfp_server.cloudcell.save_compat import (
    ZBIN_MAGIC,
    ZBDS_MAGIC,
    _read_ot1_fields,
    compress_zbin,
    convert_v119_save_to_v5261,
    decompress_cloud_save,
)
from sfp_server.cloudcell.sync import (
    SUBSYNC_GET_DOWNLOAD_URLS,
    SUBSYNC_GET_UPLOAD_URL,
)
from sfp_server.config import ServerSettings
from sfp_server.private.routes import PLAYTIME_REWARD_PACKS

_REPO_ROOT = Path(__file__).resolve().parent.parent
_BASE_SBINS_DIR = _REPO_ROOT / "data" / "base_sbins"


def _make_settings(tmp_path: Path, **overrides) -> ServerSettings:
    return ServerSettings(
        data_dir=tmp_path / "data",
        assets_dir=tmp_path / "assets",
        certs_dir=tmp_path / "certs",
        **overrides,
    )


def _cc_sync(
    client: TestClient,
    *,
    member_id: int,
    game_version: int,
    subsyncs: list[tuple[int, int, int, bytes]],
    client_strings: list[str],
) -> tuple[int, list[bytes]]:
    w = BinaryWriter()
    w.write_u32(31)
    w.write_u32(36)
    w.write_u32(game_version)
    w.write_u32(1)
    for s in client_strings:
        w.write_string(s)
    w.write_u32(0)
    w.write_u32(0)
    w.write_u32(member_id)
    for sid, ver, flag, payload in subsyncs:
        w.write_u32(sid)
        w.write_u32(ver)
        w.write_u32(flag)
        w.write_sub_blob(payload)

    resp = client.post("/CC_Sync.php", content=double_box(w.to_bytes(), xor_seed=0x21))
    assert resp.status_code == 200
    r = BinaryReader(double_unbox(resp.content))
    assert r.read_u32() == 1
    _cfg_ver = r.read_u32()
    out_mid = r.read_u32()
    _b1 = r.read_bool()
    _b2 = r.read_bool()
    blobs = [r.read_sub_blob() for _ in subsyncs]
    assert r.read_u32() == 0
    assert r.eof()
    return out_mid, blobs


def _pack_ot1_table(fields: list[tuple[int, int, bytes]]) -> bytes:
    """Build a valid `ot == 1` SBIN table (`(key_idx, ftype, val_bytes)`)."""
    pos = 4
    tbl = bytearray()
    for k_idx, ft, val_bytes in fields:
        voff = pos + 8
        tbl.extend(struct.pack("<HHHH", k_idx, ft, voff, 0))
        tbl.extend(val_bytes)
        if (len(val_bytes) % 2) != 0:
            tbl.append(0)
        pos = len(tbl) + 4
    return struct.pack("<HH", len(fields), pos) + bytes(tbl)


def _build_minimal_v119_zbds_save(*, version: int = 6000) -> bytes:
    """Construct a minimal valid Android v119 `ZBDS` + gzip `SBIN v4` save."""
    strings = ["version", "player_data", "player_start_version", "version_log"]
    chdr = bytearray()
    cdat = bytearray()
    for s in strings:
        b = s.encode("utf-8") + b"\x00"
        chdr.extend(struct.pack("<II", len(cdat), len(b) - 1))
        cdat.extend(b)

    # DATA layout: 4-byte header + oid0(root) + oid1(player_data) + oid2(version_log array) + oid3(vlog entry)
    data = bytearray(b"\x00\x00\x04\x00")
    ohdr: list[int] = []

    def add_obj(ot: int, body: bytes) -> None:
        while len(data) % 4 != 0:
            data.append(0)
        ohdr.append((len(data) << 3) | ot)
        data.extend(body)

    # oid 0: root
    add_obj(
        1,
        _pack_ot1_table(
            [
                (0, 5, struct.pack("<i", version)),
                (1, 15, struct.pack("<I", 1)),
                (3, 15, struct.pack("<I", 2)),
            ]
        ),
    )
    # oid 1: player_data
    add_obj(1, _pack_ot1_table([(2, 5, struct.pack("<i", version))]))
    # oid 2: version_log pointer array (et = 0x000F, count = 1, entry_oid = 3)
    add_obj(2, struct.pack("<III", 0x000F, 1, 3))
    # oid 3: version_log[0]
    add_obj(1, _pack_ot1_table([(0, 5, struct.pack("<i", version))]))
    while len(data) % 4 != 0:
        data.append(0)

    ohdr_buf = struct.pack(f"<{len(ohdr)}I", *ohdr)
    sbin_v4 = serialize_sbin(
        4,
        [
            (b"STRU", b""),
            (b"FIEL", b""),
            (b"ENUM", b""),
            (b"OHDR", ohdr_buf),
            (b"DATA", bytes(data)),
            (b"CHDR", bytes(chdr)),
            (b"CDAT", bytes(cdat)),
        ],
    )
    comp = zlib.compressobj(6, zlib.DEFLATED, 31)
    gz = comp.compress(sbin_v4) + comp.flush()
    return ZBDS_MAGIC + struct.pack("<I", len(sbin_v4)) + gz


def test_convert_v119_save_to_v5261_downgrades_versions_and_metadata() -> None:
    raw_v119 = _build_minimal_v119_zbds_save(version=6012)
    assert raw_v119.startswith(ZBDS_MAGIC)

    zbin_bytes, meta_b64 = convert_v119_save_to_v5261(
        raw_v119,
        device_name_hint="Pixel 8",
        uploaded_ts_hint=1750000000,
    )
    assert zbin_bytes.startswith(ZBIN_MAGIC)

    # Check decompressed SBIN is v3 with all version fields downgraded to 400
    sbin_v3 = decompress_cloud_save(zbin_bytes)
    ver, chunks = parse_sbin_chunks(sbin_v3)
    assert ver == 3
    ch = {c.tag: c.payload for c in chunks}
    strs = [
        ch[b"CDAT"][o : o + ln].decode("utf-8", errors="replace")
        for o, ln in struct.iter_unpack("<II", ch[b"CHDR"])
    ]
    ohdr = [v for (v,) in struct.iter_unpack("<I", ch[b"OHDR"])]

    root = dict((k, v) for k, _, _, v in _read_ot1_fields(ch[b"DATA"], ohdr, strs, 0))
    assert root["version"] == 400
    pd = dict((k, v) for k, _, _, v in _read_ot1_fields(ch[b"DATA"], ohdr, strs, 1))
    assert pd["player_start_version"] == 400
    vl = dict((k, v) for k, _, _, v in _read_ot1_fields(ch[b"DATA"], ohdr, strs, 3))
    assert vl["version"] == 400

    # Check x-amz-meta-db decodes to SBIN v3 containing content-md5 & version=400 & platform=0
    meta_sbin = base64.b64decode(meta_b64)
    m_ver, m_chunks = parse_sbin_chunks(meta_sbin)
    assert m_ver == 3
    m_ch = {c.tag: c.payload for c in m_chunks}
    m_strs = [
        m_ch[b"CDAT"][o : o + ln].decode("utf-8", errors="replace")
        for o, ln in struct.iter_unpack("<II", m_ch[b"CHDR"])
    ]
    m_ohdr = [v for (v,) in struct.iter_unpack("<I", m_ch[b"OHDR"])]
    m_fields = dict((k, v) for k, _, _, v in _read_ot1_fields(m_ch[b"DATA"], m_ohdr, m_strs, 0))
    assert m_fields["version"] == 400
    assert m_fields["platform"] == 0
    assert m_fields["uploaded"] == 1750000000
    assert "Pixel 8" in m_strs


def test_cross_version_party_boat_download_isolation_and_fallback(tmp_path: Path) -> None:
    cfg = _make_settings(tmp_path, routing_mode="multi_domain")
    ios_dev = ["com.ea.sims3deluxe.ipad.inc", "AA", "ID-IOS-1", "iOS", "iPad3,4", "8.4.1", ""]
    android_dev = ["com.ea.games.simsfreeplay_row", "BB", "ID-AND-1", "Android", "Pixel", "14", ""]
    ios_neighbor = ["com.ea.sims3deluxe.ipad.inc", "CC", "ID-IOS-2", "iOS", "iPad3,4", "8.4.1", ""]

    with TestClient(create_app(cfg)) as client:
        mid_ios, _ = _cc_sync(client, member_id=0xFFFFFFFF, game_version=1665, subsyncs=[], client_strings=ios_dev)
        mid_and, _ = _cc_sync(client, member_id=0xFFFFFFFF, game_version=6000, subsyncs=[], client_strings=android_dev)
        mid_ios_nbr, _ = _cc_sync(client, member_id=0xFFFFFFFF, game_version=1665, subsyncs=[], client_strings=ios_neighbor)

        # Android player uploads a ZBDS v119 save
        v119_save = _build_minimal_v119_zbds_save(version=6000)
        up_req = BinaryWriter()
        up_req.write_string(base64.b64encode(hashlib.md5(v119_save).digest()).decode("ascii"))
        up_req.write_string("")
        _, [up_blob] = _cc_sync(
            client,
            member_id=mid_and,
            game_version=6000,
            subsyncs=[(SUBSYNC_GET_UPLOAD_URL, 1, 0, up_req.to_bytes())],
            client_strings=android_dev,
        )
        up_url = BinaryReader(up_blob).read_string()
        assert up_url.endswith(f"/cloudsave/upload/{mid_and}/v119")
        assert client.put(urlparse(up_url).path, content=v119_save).status_code == 200

        # iOS neighbor uploads a native ZBIN v5.26.1 save
        ios_save = compress_zbin(decompress_cloud_save(_build_minimal_v119_zbds_save(version=400)))
        r_ios_put = client.put(f"/cloudsave/upload/{mid_ios_nbr}/ios", content=ios_save)
        assert r_ios_put.status_code == 200

        # 1. Own save remains strictly isolated: Android requesting own save for member with only ios save
        #    stays on `/v119` (not falling back to `ios`) -> HEAD/GET returns 404.
        own_and_req = BinaryWriter()
        own_and_req.write_u32(0)
        _, [own_and_view_blob] = _cc_sync(
            client,
            member_id=mid_ios_nbr,  # target == sender -> own save isolation
            game_version=6000,
            subsyncs=[(SUBSYNC_GET_DOWNLOAD_URLS, 1, 0, own_and_req.to_bytes())],
            client_strings=android_dev,
        )
        r_own = BinaryReader(own_and_view_blob)
        assert r_own.read_u32() == 4
        own_pairs = [(r_own.read_string(), r_own.read_string()) for _ in range(4)]
        assert own_pairs[2][0] == f"http://cdn.skum.eamobile.com/cloudsave/download/{mid_ios_nbr}/v119"
        assert client.head(urlparse(own_pairs[2][0]).path).status_code == 404

        #    And iOS requesting own save for member with only v119 save stays on `/ios` (404).
        own_ios_req = BinaryWriter()
        own_ios_req.write_u32(0)
        _, [own_ios_view_blob] = _cc_sync(
            client,
            member_id=mid_and,  # target == sender -> own save isolation
            game_version=1665,
            subsyncs=[(SUBSYNC_GET_DOWNLOAD_URLS, 1, 0, own_ios_req.to_bytes())],
            client_strings=ios_dev,
        )
        r_own_ios = BinaryReader(own_ios_view_blob)
        assert r_own_ios.read_u32() == 4
        own_ios_pairs = [(r_own_ios.read_string(), r_own_ios.read_string()) for _ in range(4)]
        assert own_ios_pairs[2][0] == f"http://cdn.skum.eamobile.com/cloudsave/download/{mid_and}/ios"
        assert client.head(urlparse(own_ios_pairs[2][0]).path).status_code == 404

        # 2. Party Boat visit: iOS player visits Android player -> serves converted `ios_compat`!
        visit_and_req = BinaryWriter()
        visit_and_req.write_u32(1)
        visit_and_req.write_u32(mid_and)
        _, [visit_blob] = _cc_sync(
            client,
            member_id=mid_ios,
            game_version=1665,
            subsyncs=[(SUBSYNC_GET_DOWNLOAD_URLS, 1, 0, visit_and_req.to_bytes())],
            client_strings=ios_dev,
        )
        vr = BinaryReader(visit_blob)
        assert vr.read_u32() == 4
        vpairs = [(vr.read_string(), vr.read_string()) for _ in range(4)]
        assert vpairs[2][0] == f"http://cdn.skum.eamobile.com/cloudsave/download/{mid_and}/ios_compat"
        dl_path = urlparse(vpairs[2][1]).path

        h_resp = client.head(dl_path)
        assert h_resp.status_code == 200
        assert "x-amz-meta-db" in h_resp.headers

        g_resp = client.get(dl_path)
        assert g_resp.status_code == 200
        assert g_resp.content.startswith(ZBIN_MAGIC)

        # 3. Party Boat visit: Android player visits iOS neighbor -> falls back to `/ios`
        visit_ios_req = BinaryWriter()
        visit_ios_req.write_u32(1)
        visit_ios_req.write_u32(mid_ios_nbr)
        _, [visit_ios_blob] = _cc_sync(
            client,
            member_id=mid_and,
            game_version=6000,
            subsyncs=[(SUBSYNC_GET_DOWNLOAD_URLS, 1, 0, visit_ios_req.to_bytes())],
            client_strings=android_dev,
        )
        vr2 = BinaryReader(visit_ios_blob)
        assert vr2.read_u32() == 4
        vpairs2 = [(vr2.read_string(), vr2.read_string()) for _ in range(4)]
        assert vpairs2[2][0] == f"http://cdn.skum.eamobile.com/cloudsave/download/{mid_ios_nbr}/ios_visit"


def test_normalize_tweaks_and_reward_packs_and_admin_api(tmp_path: Path) -> None:
    clamped = normalize_tweaks_config(
        {
            "preset": "custom",
            "baby_time_sec": 1,
            "egg_time_sec": 9999999,
            "action_time_scale": 0.001,
            "build_time_scale": 0.001,
            "motive_decay_scale": -5.0,
            "career_income_mult": 99.0,
            "xp_multiplier": 50.0,
            "refund_percent": 500,
            "vip_points_scale": 0.0001,
            "camera_unlock": False,
            "free_age_control": False,
        }
    )
    assert clamped["baby_time_sec"] == 30
    assert clamped["egg_time_sec"] == 86400
    assert clamped["action_time_scale"] == 0.05
    assert clamped["build_time_scale"] == 0.02
    assert clamped["motive_decay_scale"] == 0.0
    assert clamped["career_income_mult"] == 5.0
    assert clamped["xp_multiplier"] == 10.0
    assert clamped["refund_percent"] == 100
    assert clamped["vip_points_scale"] == 0.01
    assert clamped["camera_unlock"] is False
    assert clamped["free_age_control"] is False

    for p_name in ("classic", "fast_fun", "sandbox", "hardcore"):
        assert p_name in GAME_TWEAK_PRESETS

    # Expanded Playtime Store reward packs
    for key in (
        "simoleons_250k",
        "lp_100",
        "sp_100",
        "mega_pack",
        "simoleons_1m",
        "lp_500",
        "sp_500",
        "builder_vault",
    ):
        assert key in PLAYTIME_REWARD_PACKS

    # Admin /admin/game-tweaks GET & POST error when base_sbins missing + ES5 check on /admin
    cfg = _make_settings(tmp_path, routing_mode="multi_domain")
    with TestClient(create_app(cfg)) as client:
        r_get = client.get("/admin/game-tweaks")
        assert r_get.status_code == 200
        j = r_get.json()
        assert j["base_sbins_ready"] is False
        for p_name in ("classic", "fast_fun", "sandbox", "hardcore"):
            assert p_name in j["presets"]
        assert j["config"]["preset"] == "fast_fun"

        r_post = client.post("/admin/game-tweaks", json={"preset": "sandbox"})
        assert r_post.status_code == 400
        assert "base_sbins" in r_post.json()["detail"]

        ui_html = client.get("/admin").text
        assert "Private Edition" in ui_html
        assert "JSON.stringify(" not in re.sub(r"\s+", " ", ui_html).split("<script>")[0]
        assert "onclick='deleteSynergy" not in ui_html
        assert "onclick='viewCrash" not in ui_html
        assert "onclick='deleteStoreOverride" not in ui_html
        scripts = "\n".join(re.findall(r"<script[^>]*>(.*?)</script>", ui_html, flags=re.DOTALL))
        assert not re.search(r"\b(let|const)\s+", scripts)
        assert "=>" not in scripts
        assert "`" not in scripts


@pytest.mark.skipif(
    not all((_BASE_SBINS_DIR / fn).is_file() for fn in BASE_TWEAK_FILES),
    reason="Stock v5.26.1 base_sbins not exported in this environment",
)
def test_real_v5261_sbin_patchers_preserve_v3_integrity() -> None:
    cfg = GAME_TWEAK_PRESETS["sandbox"]

    patched_tw, ch_tw = patch_tweaks_sb((_BASE_SBINS_DIR / "tweaks.sb").read_bytes(), cfg)
    validate_v3_sbin_integrity("/published/data/tweaks.sb", patched_tw)
    assert ch_tw["BABY_BUILDING_TIME"] == 60
    assert ch_tw["XP_DEFAULT_FACTOR"] == 4.0
    assert ch_tw["CLICK_TELEMETRY_TRACKING_PROBABILITY"] == 0.0
    assert ch_tw["VIP_PROFESSION_DOUBLE_RESOURCE_DROPS_ALWAYS"] == 1

    patched_pr, ch_pr = patch_construction_pricing_sb(
        (_BASE_SBINS_DIR / "construction_pricing.sb").read_bytes(), refund_pct=100
    )
    validate_v3_sbin_integrity("/published/data/construction_pricing.sb", patched_pr)
    assert ch_pr["room_refund_percent"] == 100
    assert ch_pr["pool_refund_percent"] == 100
    assert ch_pr["patio_refund_percent"] == 100
    assert ch_pr["basement_refund_percent"] == 100

    patched_vip, ch_vip = patch_vip_sb((_BASE_SBINS_DIR / "vip.sb").read_bytes(), points_scale=0.15)
    validate_v3_sbin_integrity("/published/data/vip.sb", patched_vip)
    assert len(ch_vip["vip_levels"]) == 15

    patched_ks, ch_ks = patch_killswitch_sb((_BASE_SBINS_DIR / "killswitch.sb").read_bytes(), debloat_ads=True, zero_lp_qc=True)
    validate_v3_sbin_integrity("/published/data/killswitch.sb", patched_ks)
    assert ch_ks["disabled_features"] >= 15
    assert ch_ks["zero_lp_quick_complete"] == 1

    patched_act, ch_act = patch_actions_sb((_BASE_SBINS_DIR / "actions.sb").read_bytes(), time_scale=0.35)
    validate_v3_sbin_integrity("/published/data/actions.sb", patched_act)
    assert ch_act["phases_scaled"] > 500

    patched_bl, ch_bl = patch_buildable_lots_sb((_BASE_SBINS_DIR / "buildable_lots.sb").read_bytes(), time_scale=0.15, free_sim_move=True)
    validate_v3_sbin_integrity("/published/data/buildable_lots.sb", patched_bl)
    assert ch_bl["timers_scaled"] > 100
    assert ch_bl["move_costs_zeroed"] == 2

    patched_mt, ch_mt = patch_motives_sb((_BASE_SBINS_DIR / "motives.sb").read_bytes(), decay_scale=0.0)
    validate_v3_sbin_integrity("/published/data/motives.sb", patched_mt)
    assert ch_mt["rates_scaled"] > 50

    patched_ag, ch_ag = patch_aging_sb((_BASE_SBINS_DIR / "aging.sb").read_bytes(), free_age_control=True)
    validate_v3_sbin_integrity("/published/data/aging.sb", patched_ag)
    assert ch_ag["rows_zeroed"] > 10

    patched_car, ch_car = patch_careers_sb((_BASE_SBINS_DIR / "careers.sb").read_bytes(), income_mult=2.0)
    validate_v3_sbin_integrity("/published/data/careers.sb", patched_car)
    assert ch_car["levels_scaled"] > 50

    events_list = _REPO_ROOT / "assets" / "fm-0036" / "datapush_dlc_events.txt"
    if events_list.is_file():
        emap = _unpack_pack_map(events_list, events_list.parent)
        eng = emap.get("/published/strings/ENG_US/sims3_deluxe_ios.sb")
        if eng:
            patched_str, cnt_str = patch_branding_strings_sb(eng, custom_branding=True)
            validate_v3_sbin_integrity("/published/strings/ENG_US/sims3_deluxe_ios.sb", patched_str)
            assert cnt_str == 15

    for fn in ("dynamic_sales.sb", "sales_modifications.sb", "timed_events_mtx.sb"):
        patched_sp, count = patch_specials_store_sb((_BASE_SBINS_DIR / fn).read_bytes(), filename=fn)
        validate_v3_sbin_integrity(f"/published/data/{fn}", patched_sp)
        if fn == "dynamic_sales.sb":
            assert count > 0
        else:
            assert count >= 0


def test_world_weather_admin_and_private_endpoints(tmp_path: Path) -> None:
    cfg = _make_settings(tmp_path, routing_mode="multi_domain")
    with TestClient(create_app(cfg)) as client:
        # 1. Default weather is disabled / revision 0
        r0 = client.get("/admin/weather")
        assert r0.status_code == 200
        assert r0.json()["enabled"] is False
        assert r0.json()["revision"] == 0

        # 2. Invalid weather value rejected with 400
        r_bad = client.post("/admin/weather", json={"enabled": True, "weather": "tornado"})
        assert r_bad.status_code == 400

        # 3. Enable snow + night from admin -> bumps revision & reflects in /private/world, /private/me, /private/heartbeat
        r_set = client.post(
            "/admin/weather",
            json={"enabled": True, "weather": "snow", "time_of_day": "night"},
        )
        assert r_set.status_code == 200
        j_set = r_set.json()
        assert j_set["ok"] is True
        assert j_set["enabled"] is True
        assert j_set["weather"] == "snow"
        assert j_set["time_of_day"] == "night"
        assert j_set["revision"] == 1

        r_world = client.get("/private/world")
        assert r_world.status_code == 200
        assert r_world.json()["world_weather"]["weather"] == "snow"
        assert r_world.json()["world_weather"]["revision"] == 1

        # Register account and check /private/me and /private/heartbeat include world_weather
        reg = client.post(
            "/private/register",
            json={"username": "weatheruser", "password": "secret123"},
        ).json()
        tok = reg["account"]["auth_token"]

        me = client.get(f"/private/me?token={tok}").json()
        assert me["world_weather"]["weather"] == "snow"
        assert me["world_weather"]["time_of_day"] == "night"

        hb = client.post("/private/heartbeat", json={"token": tok, "elapsed_sec": 60}).json()
        assert hb["world_weather"]["revision"] == 1

        # Turn off server weather
        r_off = client.post("/admin/weather", json={"enabled": False})
        assert r_off.status_code == 200
        assert r_off.json()["enabled"] is False
        assert r_off.json()["revision"] == 2


def test_inject_load_dylib_and_patch_macho32() -> None:
    from tools.build_modded_ipa import (
        DEFAULT_EMBED_NAME,
        LC_CODE_SIGNATURE,
        LC_LOAD_DYLIB,
        LC_SEGMENT,
        MH_MAGIC,
        _parse_macho32,
        inject_load_dylib_and_patch_macho32,
    )

    # Construct a minimal valid 32-bit Mach-O with __TEXT segment (with 1 section at offset 1024),
    # __LINKEDIT segment, and trailing LC_CODE_SIGNATURE (at offset 960..1024 -> wait sig past section)
    hdr_space = 1024
    sec_off = 1024
    # Segment 1: __TEXT (56 + 68 = 124 bytes) with section offset = 1024
    seg_text = struct.pack(
        "<2I16s8I",
        LC_SEGMENT,
        124,
        b"__TEXT\x00".ljust(16, b"\x00"),
        0x4000,
        0x1000,
        0,
        sec_off + 256,
        7,
        5,
        1,
        0,
    ) + struct.pack(
        "<16s16s9I",
        b"__text\x00".ljust(16, b"\x00"),
        b"__TEXT\x00".ljust(16, b"\x00"),
        0x4400,
        256,
        sec_off,
        2,
        0,
        0,
        0,
        0,
        0,
    )
    sig_dataoff = sec_off + 256
    # Segment 2: __LINKEDIT (56 bytes)
    seg_le = struct.pack(
        "<2I16s8I",
        LC_SEGMENT,
        56,
        b"__LINKEDIT\x00".ljust(16, b"\x00"),
        0x5000,
        0x1000,
        sig_dataoff,
        64,
        1,
        1,
        0,
        0,
    )
    # LC_CODE_SIGNATURE (16 bytes)
    lc_sig = struct.pack("<4I", LC_CODE_SIGNATURE, 16, sig_dataoff, 64)
    cmds_blob = seg_text + seg_le + lc_sig
    mach_hdr = struct.pack("<7I", MH_MAGIC, 12, 9, 2, 3, len(cmds_blob), 0)
    raw = bytearray(hdr_space + 256 + 64)
    raw[:28] = mach_hdr
    raw[28 : 28 + len(cmds_blob)] = cmds_blob

    patched, meta = inject_load_dylib_and_patch_macho32(
        bytes(raw), DEFAULT_EMBED_NAME, patch_thumb_constants=False
    )
    assert meta["sig_stripped"] is True
    assert len(patched) == sig_dataoff
    parsed = _parse_macho32(bytearray(patched))
    assert parsed["code_sig"] is None
    assert parsed["min_sec_off"] == sec_off
    dylib_cmds = [(off, sz) for off, cmd, sz in parsed["cmds"] if cmd == LC_LOAD_DYLIB]
    assert len(dylib_cmds) == 1
    dl_off, _ = dylib_cmds[0]
    cur_ver, compat_ver = struct.unpack_from("<2I", patched, dl_off + 16)
    assert cur_ver == 0x00010803
    assert compat_ver == 0x00000000

    # Addons goes in as a second LC_LOAD_DYLIB, after Core; the same path is never added twice
    from tools.build_modded_ipa import ADDONS_EMBED_NAME

    both, _meta2 = inject_load_dylib_and_patch_macho32(patched, ADDONS_EMBED_NAME, patch_thumb_constants=False)
    names = []
    for off, cmd, sz in _parse_macho32(bytearray(both))["cmds"]:
        if cmd == LC_LOAD_DYLIB:
            str_off = struct.unpack_from("<I", both, off + 8)[0]
            names.append(bytes(both[off + str_off : off + sz]).split(b"\x00", 1)[0].decode())
    assert names == [DEFAULT_EMBED_NAME, ADDONS_EMBED_NAME]
    with pytest.raises(ValueError):
        inject_load_dylib_and_patch_macho32(both, ADDONS_EMBED_NAME, patch_thumb_constants=False)


def test_ios_tweak_native_perf_graph_and_gl_swap_hook() -> None:
    tweak_dir = Path(__file__).resolve().parent.parent / "tweak"
    api_src = (tweak_dir / "SFPAddonAPI.h").read_text(encoding="utf-8")
    theme_src = (tweak_dir / "SFPTheme.h").read_text(encoding="utf-8")
    core_src = (tweak_dir / "SFPPrivateCore.m").read_text(encoding="utf-8")
    addons_src = (tweak_dir / "SFPPrivateAddons.m").read_text(encoding="utf-8")
    tweak_src = api_src + "\n" + theme_src + "\n" + core_src + "\n" + addons_src

    assert '#ifndef SFP_TWEAK_VERSION' in api_src
    assert '#define SFP_ADDON_API_VERSION 4' in api_src
    assert "loadExternalPlugins" in core_src
    assert "SFPModCatalogViewController" in core_src
    assert '#import "SFPTheme.h"' in core_src
    assert "UIBlurEffectStyleDark" in theme_src
    assert "SFPMaterialStyleButton(" in theme_src
    assert "showSnackbarTitle:" in core_src
    assert "setHUDPillHidden:" in api_src
    # Core responsibilities stay isolated in SFPPrivateCore.m (iOS 8.0+, no iOS 6 legacy paths)
    assert "sSFPIsLegacyIOS6" not in tweak_src
    assert "sfp_applicationWillResignActive" not in tweak_src
    assert "@implementation SFPAddonHost" in core_src
    assert "Claim Daily Bonus" in core_src
    assert "setHUDPillHidden:" in core_src
    assert "SFPDisableDeadSDKs" in core_src
    assert "GADSDKCoreWebView" in core_src
    assert "sfp_AnimGetSlotBuffer" in core_src
    assert "0x00e61dd0UL" in core_src
    assert "UIApplicationDidReceiveMemoryWarningNotification" in core_src
    # Engine/GL/Weather hooks stay isolated in SFPPrivateAddons.m
    assert "@interface SFPPerfGraphView : UIView" not in core_src
    assert "sfp_GetLotWeather" not in core_src
    # Addons is only game fixes + server weather (2.6.0 slim-down)
    assert "@interface SFPPerfGraphView" not in addons_src
    assert "presentRenderbuffer" not in addons_src
    assert "0x005d57dcUL" in addons_src
    assert "0x005d56f4UL" in addons_src
    assert "0x000dc168UL" in addons_src
    assert "sSFPWeatherApplyAndReload" not in tweak_src
    # Town Map weather reload guard
    assert "sSFPWeatherNeedsLiveReload" in addons_src
    assert "sSFPSceneServedWithServerWeather" in addons_src
    assert "sfp_addons_boot_strikes" in addons_src
    for symbol in ("sfp_WeatherTeardown", "0x005d4d68UL", "sfp_DebugAddAction", "Game/Cheats/Weather/Stormy"):
        assert symbol in addons_src

    build_sh = (tweak_dir / "build.sh").read_text(encoding="utf-8")
    assert "armv7-apple-ios8.0" in build_sh
    assert "sfp-private-core.deb" in build_sh
    assert "sfp-private-addons.deb" in build_sh

    builder_src = (
        Path(__file__).resolve().parent.parent / "tools" / "build_modded_ipa.py"
    ).read_text(encoding="utf-8")
    assert "0o100644" in builder_src
    assert "0o040755" in builder_src


def test_modular_core_addons_deb_routes_and_status(tmp_path: Path) -> None:
    from fastapi.testclient import TestClient
    from sfp_server.app import create_app
    from sfp_server.config import ServerSettings

    cfg = ServerSettings(
        data_dir=tmp_path / "data",
        assets_dir=tmp_path / "assets",
        certs_dir=tmp_path / "certs",
        routing_mode="multi_domain",
    )
    cfg.tweak_dir.mkdir(parents=True, exist_ok=True)
    (cfg.tweak_dir / "sfp-private-core.deb").write_bytes(b"!<arch>\ncore-deb")
    (cfg.tweak_dir / "sfp-private-addons.deb").write_bytes(b"!<arch>\naddons-deb")
    (cfg.tweak_dir / "SFPPrivateCore.dylib").write_bytes(b"\xce\xfa\xed\xfe")
    (cfg.tweak_dir / "SFPPrivateAddons.dylib").write_bytes(b"\xce\xfa\xed\xfe")

    with TestClient(create_app(cfg)) as client:
        assert client.get("/tweak/sfp-private-core.deb").status_code == 200
        assert client.get("/tweak/sfp-private-addons.deb").status_code == 200
        assert client.get("/tweak/SFPPrivateCore.dylib").status_code == 200
        assert client.get("/tweak/SFPPrivateAddons.dylib").status_code == 200
        st = client.get("/admin/status").json()
        assert st["tweak_core_deb_ready"] is True
        assert st["tweak_addons_deb_ready"] is True
        html = client.get("/tweak").text
        assert "/tweak/sfp-private-core.deb" in html
        assert "/tweak/sfp-private-addons.deb" in html


def test_strip_im3m3g_top_mip_and_lite_ipa_routes(tmp_path: Path) -> None:
    from sfp_server.cdn.converter import IM3M3G_MAGIC
    from tools.build_modded_ipa import IM4M3G_MAGIC, strip_im3m3g_top_mip

    def make_pvrtc_m3g(magic: bytes, pre: int, w: int, h: int, fmt: int = 0x7D) -> bytes:
        mw, mh = w, h
        pix_buf = bytearray()
        while True:
            lvl_sz = (max(mw, 8) * max(mh, 8)) // 2
            pix_buf.extend(b"\x5A" * lvl_sz)
            if mw == 1 and mh == 1:
                break
            mw = max(1, mw // 2)
            mh = max(1, mh // 2)
        obj0 = struct.pack("<BI", 0, 12) + b"\x01" + b"\x00" * 11
        obj1_hdr = (b"\x00" * pre) + struct.pack("<BBIIII", fmt, 0, w, h, 0, len(pix_buf))
        obj1 = struct.pack("<BI", 10, len(obj1_hdr) + len(pix_buf)) + obj1_hdr + bytes(pix_buf)
        objs = obj0 + obj1
        total_len = 9 + len(objs) + 4
        return magic + struct.pack("<BII", 0, total_len, total_len) + objs + b"\x00\x00\x00\x00"

    raw_im3 = make_pvrtc_m3g(IM3M3G_MAGIC, 12, 256, 256)
    stripped_im3, saved_im3, levels_im3 = strip_im3m3g_top_mip(raw_im3, max_dim=128)
    assert levels_im3 == 1
    assert saved_im3 == (256 * 256) // 2
    assert stripped_im3[-4:] == b"\x00\x00\x00\x00"
    assert struct.unpack_from("<BBIIII", stripped_im3, 21 + 17 + 5 + 12)[2:4] == (128, 128)

    raw_im4 = make_pvrtc_m3g(IM4M3G_MAGIC, 16, 512, 512, fmt=0x7C)
    stripped_im4, saved_im4, levels_im4 = strip_im3m3g_top_mip(raw_im4, max_dim=128)
    assert levels_im4 == 2
    assert saved_im4 == ((512 * 512) // 2) + ((256 * 256) // 2)
    assert struct.unpack_from("<BBIIII", stripped_im4, 21 + 17 + 5 + 16)[2:4] == (128, 128)

    # Non-M3G data and already <= max_dim textures stay untouched
    assert strip_im3m3g_top_mip(b"not-m3g", max_dim=128) == (b"not-m3g", 0, 0)
    assert strip_im3m3g_top_mip(stripped_im3, max_dim=128)[1:] == (0, 0)

    cfg = _make_settings(tmp_path, routing_mode="multi_domain")
    cfg.tweak_dir.mkdir(parents=True, exist_ok=True)
    (cfg.tweak_dir / "sfp-private-5261-lite.ipa").write_bytes(b"PK\x03\x04lite-ipa-test")
    with TestClient(create_app(cfg)) as client:
        r_head = client.head("/tweak/sfp-private-5261-lite.ipa")
        assert r_head.status_code == 200
        r_get = client.get("/tweak/sfp-private-5261-lite.ipa")
        assert r_get.status_code == 200
        assert r_get.content == b"PK\x03\x04lite-ipa-test"
        r_page = client.get("/tweak")
        assert r_page.status_code == 200
        assert "/tweak/sfp-private-5261-lite.ipa" in r_page.text


def test_android_smali_no_private_static_helpers_for_inner_classes() -> None:
    smali_path = (
        Path(__file__).resolve().parent.parent
        / "android-tweak"
        / "smali"
        / "com"
        / "sfp"
        / "privateclient"
        / "SFPPrivateClient.smali"
    )
    text = smali_path.read_text(encoding="utf-8")
    assert ".method private static " not in text


def test_admin_status_and_ui_dashboard_updates(tmp_path: Path) -> None:
    cfg = _make_settings(tmp_path, routing_mode="multi_domain")
    with TestClient(create_app(cfg)) as client:
        st = client.get("/admin/status")
        assert st.status_code == 200
        body = st.json()
        for key in (
            "world_weather",
            "modded_ipa_mb",
            "lite_ipa_ready",
            "lite_ipa_mb",
            "tweak_deb_kb",
            "android_apk_mb",
            "manifest_data_push_id",
            "base_sbins_ready",
        ):
            assert key in body

        ui_resp = client.get("/admin")
        assert ui_resp.status_code == 200
        html = ui_resp.text
        assert 'href="/setup"' not in html
        assert "stat-weather" in html
        assert "dist-ipa-badge" in html
        assert "dist-lite-ipa-badge" in html
        assert "sfp-private-5261-lite.ipa" in html
        assert "Party Boat Cross-Play OK" in html

        scripts = re.findall(r"<script[^>]*>(.*?)</script>", html, flags=re.DOTALL)
        assert scripts
        js = "\n".join(scripts)
        assert not re.search(r"\b(?:const|let)\s+[A-Za-z_$]", js)
        assert "=>" not in js
        assert "`" not in js


def test_phase5_security_and_regression_guards(tmp_path: Path) -> None:
    import shutil
    from sfp_server.cdn.game_tweaks import apply_game_tweaks_to_datapush
    from sfp_server.cloudcell.save_compat import _read_ot1_fields

    # 1. save_compat _read_ot1_fields uses <HHHH field header layout cleanly
    save_compat_src = (
        Path(__file__).resolve().parent.parent / "sfp_server" / "cloudcell" / "save_compat.py"
    ).read_text(encoding="utf-8")
    assert "<HHHH" in save_compat_src
    assert _read_ot1_fields(b"\x00\x00\x00\x00", [1], ["root"], 0) == []

    # 2. HEAD routes return 200 with empty body & unauthenticated /private/* returns 401
    cfg = _make_settings(tmp_path, routing_mode="multi_domain")
    with TestClient(create_app(cfg)) as client:
        for path in (
            "/ca.crt",
            "/profile.mobileconfig",
            "/vpn/profile.mobileconfig",
            "/vpn/all-in-one.mobileconfig",
            "/vpn/android.sswan",
            "/vpn/android-guide.txt",
        ):
            r_head = client.head(path)
            assert r_head.status_code == 200, path
            assert r_head.content == b""

        assert client.get("/private/me").status_code == 401
        assert client.post("/private/heartbeat", json={}).status_code == 401

        # 3. Deleted user's username can be re-registered cleanly
        reg1 = client.post("/private/register", json={"username": "reuser01", "password": "Password1!"})
        assert reg1.status_code == 200
        j_reg1 = reg1.json()
        assert j_reg1["ok"] is True
        aid1 = j_reg1["account"]["account_id"]
        r_del = client.delete(f"/admin/accounts/{aid1}")
        assert r_del.status_code == 200
        reg2 = client.post("/private/register", json={"username": "reuser01", "password": "Password2!"})
        assert reg2.status_code == 200
        j_reg2 = reg2.json()
        assert j_reg2["ok"] is True
        assert j_reg2["account"]["account_id"] != aid1

        # 4. Synergy obtainAndVerifyIds reuses existing device/anon ID across calls
        o1 = client.get(
            "/user/api/core/obtainAndVerifyIds",
            params={"eadeviceid": "555111222", "hwId": "999888"},
        )
        assert o1.status_code == 200
        j1 = o1.json()
        o2 = client.get(
            "/user/api/core/obtainAndVerifyIds",
            params={"eadeviceid": j1["deviceId"], "hwId": "999888"},
        )
        assert o2.status_code == 200
        j2 = o2.json()
        assert j2["deviceId"] == j1["deviceId"]
        assert j2["uid"] == j1["uid"]

    # 5. Synthetic ot==2 DateRange inline array SBIN patched by patch_specials_store_sb
    strs = ["", "DateRange"]
    cdat = bytearray()
    chdr = bytearray()
    for s in strs:
        chdr.extend(struct.pack("<II", len(cdat), len(s.encode("utf-8"))))
        cdat.extend(s.encode("utf-8"))
    stru = struct.pack("<HHH", 1, 0, 0)
    fiel = b""
    dr_entry = bytearray(24)
    struct.pack_into("<i", dr_entry, 0, 2016)
    struct.pack_into("<I", dr_entry, 20, 0xFFFFFFFF)
    arr_obj = struct.pack("<II", (0 << 16) | 0x10, 1) + bytes(dr_entry)
    ohdr = struct.pack("<I", (0 << 3) | 2)
    raw_ot2 = serialize_sbin(
        3,
        [
            (b"CHDR", bytes(chdr)),
            (b"CDAT", bytes(cdat)),
            (b"STRU", stru),
            (b"FIEL", fiel),
            (b"OHDR", ohdr),
            (b"DATA", arr_obj),
        ],
    )
    patched_ot2, count_ot2 = patch_specials_store_sb(raw_ot2, filename="dynamic_sales.sb")
    assert count_ot2 >= 1
    _v, p_chunks = parse_sbin_chunks(patched_ot2)
    p_data = {c.tag: c.payload for c in p_chunks}[b"DATA"]
    assert struct.unpack_from("<i", p_data, 8)[0] == 2025

    # 6. apply_game_tweaks_to_datapush preserves unlock symbol clears & event lot conversions
    events_list = _REPO_ROOT / "assets" / "fm-0036" / "datapush_dlc_events.txt"
    if all((_BASE_SBINS_DIR / fn).is_file() for fn in BASE_TWEAK_FILES) and events_list.is_file():
        tmp_fm = tmp_path / "fm-0036"
        tmp_fm.mkdir()
        src_fm = events_list.parent
        shutil.copyfile(src_fm / "manifest_400", tmp_fm / "manifest_400")
        shutil.copyfile(events_list, tmp_fm / "datapush_dlc_events.txt")
        for p in src_fm.glob("datapush_*.txt"):
            shutil.copyfile(p, tmp_fm / p.name)
        from sfp_server.cdn.pack import parse_asset_list_bytes
        for p in tmp_fm.glob("datapush_*.txt"):
            m = parse_asset_list_bytes(p.read_bytes(), name=p.name)
            src_bin = src_fm / m.pack_filename
            if src_bin.is_file() and not (tmp_fm / m.pack_filename).exists():
                shutil.copyfile(src_bin, tmp_fm / m.pack_filename)
        base_sbins = {fn: (_BASE_SBINS_DIR / fn).read_bytes() for fn in BASE_TWEAK_FILES}
        res = apply_game_tweaks_to_datapush(tmp_fm, base_sbins, GAME_TWEAK_PRESETS["fast_fun"])
        assert res["files_patched"]["actions.sb"]["unlock_symbols_cleared"] > 0
        assert res["files_patched"]["buildable_lots.sb"]["event_resource_lots_converted"] > 0
        assert res["files_patched"]["dynamic_sales.sb"]["dates_or_ks_updated"] > 0


def test_legacy_ios5_tweak_build_and_download_route(tmp_path: Path) -> None:
    legacy_dir = _REPO_ROOT / "tweak" / "legacy"
    assert (legacy_dir / "SFPPrivateLegacy.m").is_file()
    assert (legacy_dir / "SFPPrivateLegacy.plist").is_file()
    build_legacy = (legacy_dir / "build_legacy.sh").read_text(encoding="utf-8")
    assert "-target armv7-apple-ios5.1" in build_legacy
    assert "sfp-private-ios5-7-legacy.deb" in build_legacy
    assert "firmware (>= 5.1.1)" in build_legacy
    # iOS 5 has NSObject in CoreFoundation; bound to libobjc the tweak does not load there.
    assert "from CoreFoundation" in build_legacy and "-framework CoreFoundation" in build_legacy

    tweak_dir = tmp_path / "tweak"
    tweak_dir.mkdir(parents=True, exist_ok=True)
    dummy_deb = b"!<arch>\nlegacy-deb-payload"
    (tweak_dir / "sfp-private-ios5-7-legacy.deb").write_bytes(dummy_deb)

    from fastapi.testclient import TestClient
    from sfp_server.app import create_app
    from sfp_server.config import ServerSettings

    app = create_app(
        ServerSettings(
            data_dir=tmp_path,
            tweak_dir=tweak_dir,
            assets_dir=tmp_path / "assets",
            certs_dir=tmp_path / "certs",
            db_path=tmp_path / "legacy_test.db",
        )
    )
    client = TestClient(app)

    page = client.get("/tweak/")
    assert page.status_code == 200
    assert "sfp-private-ios5-7-legacy.deb" in page.text
    assert "5.1.1" in page.text

    dl = client.get("/tweak/sfp-private-ios5-7-legacy.deb")
    assert dl.status_code == 200
    assert dl.content == dummy_deb


def test_ios_tweak_ui_avoids_offscreen_render_passes() -> None:
    """The tweak UI floats over the game's EAGL view: shadows need explicit paths and
    rounded buttons/pill must not rely on cornerRadius + masksToBounds clipping."""
    tweak_dir = Path(__file__).resolve().parent.parent / "tweak"
    theme_src = (tweak_dir / "SFPTheme.h").read_text(encoding="utf-8")
    core_src = (tweak_dir / "SFPPrivateCore.m").read_text(encoding="utf-8")
    addons_src = (tweak_dir / "SFPPrivateAddons.m").read_text(encoding="utf-8")
    plugin_srcs = [p.read_text(encoding="utf-8") for p in sorted((tweak_dir / "plugins").glob("*.m"))]

    # Shadows: one helper, always with a shadowPath
    assert "layer.shadowPath = " in theme_src
    assert "SFPMaterialSyncShadowPath(v, cornerRadius);" in theme_src
    for src in (core_src, addons_src, *plugin_srcs):
        for line in src.splitlines():
            if "SFPMaterialApplyShadow(" in line:
                assert line.count(",") >= 3, f"shadow without corner radius/path: {line.strip()}"

    # Buttons: rounded fill/border baked into cached resizable images, no clipping
    style_body = theme_src.split("static inline void SFPMaterialStyleButton(", 1)[1].split("\n}\n", 1)[0]
    assert "b.clipsToBounds = NO;" in style_body
    assert "b.clipsToBounds = YES;" not in style_body
    assert "SFPMaterialRoundedImage(normalBg, stroke, radius)" in style_body
    assert "resizableImageWithCapInsets:" in theme_src
    assert "SFPMaterialImageCache()" in theme_src

    # HUD pill: no masked gradient sublayer; pre-rendered background + shadow path
    assert "_hudPillGradient" not in core_src
    assert "SFPHUDPillApplyBackground(_hudPill);" in core_src
    assert "SFPMaterialSyncShadowPath(pill, SFP_HUD_PILL_RADIUS);" in core_src


def test_ios_crash_reports_capture_memory_and_town_map_probe() -> None:
    tweak_dir = Path(__file__).resolve().parent.parent / "tweak"
    core_src = (tweak_dir / "SFPPrivateCore.m").read_text(encoding="utf-8")
    addons_src = (tweak_dir / "SFPPrivateAddons.m").read_text(encoding="utf-8")

    # Crash handler: fault-safe memory reads, register memory + stack dumps, build stamps
    assert "vm_read_overwrite(mach_task_self()" in core_src
    assert "--- REGISTER MEMORY ---" in core_src
    assert "--- STACK (from sp) ---" in core_src
    assert "Core-Build: %s" in core_src and "Addons-Build: %s" in core_src
    assert 'dlsym(RTLD_DEFAULT, "SFPAddonsBuildVersion")' in core_src
    assert "const char SFPAddonsBuildVersion[] = SFP_ADDONS_BUILD_VERSION;" in addons_src
    # Breadcrumbs: bigger ring + repeat collapsing
    assert "#define SFP_BREADCRUMB_SLOTS 64" in core_src
    assert "sBreadcrumbRepeat" in core_src

    # Town map wrapper: verified prologue, calls the original first
    assert "#define SFP_TM_FILL_ADDR       0x005b25c0UL" in addons_src
    assert "SFPVerifyWords4(slide + SFP_TM_FILL_ADDR, 0xe92d40f0U, 0xe28d700cU, 0xe92d0d00U, 0xe24d4020U)" in addons_src
    assert "sOrigTownMapFloodFill(m, grid);" in addons_src


def test_ios_json_requests_cannot_crash_on_nan_and_attachments_exported() -> None:
    tweak_dir = Path(__file__).resolve().parent.parent / "tweak"
    core_src = (tweak_dir / "SFPPrivateCore.m").read_text(encoding="utf-8")
    addons_src = (tweak_dir / "SFPPrivateAddons.m").read_text(encoding="utf-8")

    # Every NSJSONSerialization write goes through the sanitiser inside @try
    assert core_src.count("dataWithJSONObject:") == 1
    assert "dataWithJSONObject:SFPJSONSafeObject(body)" in core_src
    assert "(isnan(d) || isinf(d)) ? (id)[NSNull null] : obj" in core_src
    assert 'SFPRecordBreadcrumbC("json_drop"' in core_src

    # Crash attachments: exported by Core, used by the park rig guard
    assert "void SFPCrashAttachSnapshot(uint32_t slot" in core_src
    assert "void SFPCrashAttachLive(uint32_t slot" in core_src
    assert "sfp_write_attachments(fd);" in core_src
    assert 'dlsym(RTLD_DEFAULT, "SFPCrashAttachSnapshot")' in addons_src


def _tm_cap_words(src: str, name: str) -> list[int]:
    import re

    block = src.split(f"static const uint32_t {name}[8] = {{", 1)[1].split("};", 1)[0]
    return [int(w, 16) for w in re.findall(r"0x([0-9a-fA-F]{8})U", block)]


def test_ios_town_map_record_cap_patch_is_guarded() -> None:
    addons_src = (Path(__file__).resolve().parent.parent / "tweak" / "SFPPrivateAddons.m").read_text(encoding="utf-8")
    orig = _tm_cap_words(addons_src, "kSFPTMCapOrig")
    patch = _tm_cap_words(addons_src, "kSFPTMCapPatch")
    assert len(orig) == len(patch) == 8
    assert patch[4] == 0xE3500023  # cmp r0, #35: one slot per word in M+0x10..M+0x98
    assert patch[5] == 0x32800001  # addlo r0, r0, #1: the counter saturates
    assert "#define SFP_TM_CAP_ADDR        0x005b2ef0UL" in addons_src
    # Patched only when every original word matches
    assert "if (!isOrig) return 0;" in addons_src
    assert "SFPPatchCodeWords(slide + SFP_TM_CAP_ADDR, kSFPTMCapOrig, kSFPTMCapPatch, 8)" in addons_src


def test_ios_town_map_record_cap_matches_real_binary() -> None:
    import os
    import struct
    import zipfile

    ipa = os.environ.get("SFP_IPA_5261_PATH")
    if not ipa or not Path(ipa).is_file():
        pytest.skip("SFP_IPA_5261_PATH not set")
    with zipfile.ZipFile(ipa) as zf:
        name = next(n for n in zf.namelist() if n.endswith(".app/SIMS3_UNIVERSAL"))
        data = zf.read(name)
    # Map the unslid VM address to a file offset via LC_SEGMENT
    ncmds = struct.unpack_from("<I", data, 16)[0]
    off, fileoff = 28, None
    for _ in range(ncmds):
        cmd, size = struct.unpack_from("<II", data, off)
        if cmd == 1:
            vmaddr, _vmsize, foff, fsize = struct.unpack_from("<IIII", data, off + 24)
            if vmaddr <= 0x5B2EF0 < vmaddr + fsize:
                fileoff = foff + 0x5B2EF0 - vmaddr
        off += size
    assert fileoff is not None
    addons_src = (Path(__file__).resolve().parent.parent / "tweak" / "SFPPrivateAddons.m").read_text(encoding="utf-8")
    assert list(struct.unpack_from("<8I", data, fileoff)) == _tm_cap_words(addons_src, "kSFPTMCapOrig")


def test_ios_town_map_cap_also_trims_sites_for_other_readers() -> None:
    """The count cap alone hangs 0x2853dc (rand loop over code bits); sites 35+ must be dropped."""
    addons_src = (Path(__file__).resolve().parent.parent / "tweak" / "SFPPrivateAddons.m").read_text(encoding="utf-8")
    # Trim runs right after the original fill, only when the cap is active
    assert "sOrigTownMapFloodFill(m, grid);\n    if (sSFPTownMapCapPatched && m) sfp_TownMapTrimSites(m);" in addons_src
    # Both per-site vectors are shrunk to the code slot count
    assert "#define SFP_TM_SITES_POS_SIZE  0x10U" in addons_src
    assert "#define SFP_TM_SITES_REC_SIZE  0x60U" in addons_src
    assert "pb + SFP_TM_CODE_SLOTS * SFP_TM_SITES_POS_SIZE" in addons_src
    assert "rb + SFP_TM_CODE_SLOTS * SFP_TM_SITES_REC_SIZE" in addons_src
    # The cap is never applied without the wrapper that trims
    assert "if (sOrigTownMapFloodFill != NULL) {\n        capRc = SFPPatchCodeWords(" in addons_src


def test_ios_rig_entry_copy_guard_resets_broken_strings_to_empty() -> None:
    addons_src = (Path(__file__).resolve().parent.parent / "tweak" / "SFPPrivateAddons.m").read_text(encoding="utf-8")
    assert "#define SFP_RIG_COPY_ADDR   0x00e59070UL" in addons_src
    assert "0xe92d0d00U, 0xed2d8b02U)) {\n        hookFn((void *)(slide + SFP_RIG_COPY_ADDR)" in addons_src
    # A string the copy would choke on ({0,S,S+1}, end < begin, shared-buffer capacity with
    # a moved end, ...) becomes the engine's own empty string {S, S, S+1}, which is never freed
    assert "BOOL emptyCap = (c == emptyBuf + 1U);" in addons_src
    assert "(b != 0 && e < b)" in addons_src
    assert "str[0] = emptyBuf;\n    str[1] = emptyBuf;\n    str[2] = emptyBuf + 1U;" in addons_src
    assert "sOrigRigEntryCopy(inst, entry);" in addons_src
    assert '"rig entry (before repair)"' in addons_src


def test_ios_skinned_mesh_guard_matches_real_binary() -> None:
    import os
    import re
    import struct
    import zipfile

    addons_src = (Path(__file__).resolve().parent.parent / "tweak" / "SFPPrivateAddons.m").read_text(encoding="utf-8")
    assert "#define SFP_SKM_DTOR_ADDR     0x00cacc74UL" in addons_src
    assert "return sOrigSkinnedMeshDtor(mesh);" in addons_src
    # A bad bone vector is detached, never written into
    assert "w[SFP_SKM_BONES_OFF / 4] = 0;\n            w[SFP_SKM_BONES_OFF / 4 + 1] = 0;" in addons_src

    ipa = os.environ.get("SFP_IPA_5261_PATH")
    if not ipa or not Path(ipa).is_file():
        pytest.skip("SFP_IPA_5261_PATH not set")
    with zipfile.ZipFile(ipa) as zf:
        name = next(n for n in zf.namelist() if n.endswith(".app/SIMS3_UNIVERSAL"))
        data = zf.read(name)
    segs = {}
    ncmds = struct.unpack_from("<I", data, 16)[0]
    off = 28
    for _ in range(ncmds):
        cmd, size = struct.unpack_from("<II", data, off)
        if cmd == 1:
            segname = data[off + 8:off + 24].rstrip(b"\0").decode()
            segs[segname] = struct.unpack_from("<IIII", data, off + 24)
        off += size

    def word(va: int) -> int:
        for vmaddr, _vs, foff, fsize in segs.values():
            if vmaddr <= va < vmaddr + fsize:
                return struct.unpack_from("<I", data, foff + va - vmaddr)[0]
        raise AssertionError(hex(va))

    m = re.search(r"SFPVerifyWords4\(slide \+ SFP_SKM_DTOR_ADDR, (0x[0-9a-f]+)U, (0x[0-9a-f]+)U, (0x[0-9a-f]+)U, (0x[0-9a-f]+)U\)", addons_src)
    assert m
    assert [word(0xCACC74 + 4 * i) for i in range(4)] == [int(g, 16) for g in m.groups()]
    # m3g::SkinnedMesh vtable: slot 1 is the deleting dtor that calls 0xcacc74
    assert word(0x124BC1C + 4) == 0xCACE00
    text, data_seg = segs["__TEXT"], segs["__DATA"]
    assert text[0] + text[1] == int(re.search(r"SFP_GAME_TEXT_END\s+(0x[0-9A-Fa-f]+)UL", addons_src).group(1), 16)
    assert data_seg[0] + data_seg[1] == int(re.search(r"SFP_GAME_DATA_END\s+(0x[0-9A-Fa-f]+)UL", addons_src).group(1), 16)


def test_backport_pulls_missing_quest_icons_from_v119_base_pack() -> None:
    tool = Path(__file__).resolve().parent.parent / "tools" / "backport_v119_to_5261.py"
    if not tool.is_file():
        pytest.skip("backport tool is local-only (gitignored)")
    src = tool.read_text(encoding="utf-8")
    assert '"published/texturepacks_universal/universal_streaming.sba"' in src
    for icon in ("wizard", "wizard_return", "cbd_train", "professions_tutorial_2"):
        assert f'"hud_icons/parallel_goal_icon_{icon}.tif"' in src


def _read_5261_words(vmaddr: int, count: int) -> list[int] | None:
    import os
    import struct
    import zipfile

    ipa = os.environ.get("SFP_IPA_5261_PATH")
    if not ipa or not Path(ipa).is_file():
        return None
    with zipfile.ZipFile(ipa) as zf:
        name = next(n for n in zf.namelist() if n.endswith(".app/SIMS3_UNIVERSAL"))
        data = zf.read(name)
    ncmds = struct.unpack_from("<I", data, 16)[0]
    off = 28
    for _ in range(ncmds):
        cmd, size = struct.unpack_from("<II", data, off)
        if cmd == 1:
            seg_vm, _vmsize, foff, fsize = struct.unpack_from("<IIII", data, off + 24)
            if seg_vm <= vmaddr < seg_vm + fsize:
                return list(struct.unpack_from(f"<{count}I", data, foff + vmaddr - seg_vm))
        off += size
    return None


def test_ios_addons_hook_prologues_match_real_binary() -> None:
    import re

    addons_src = (Path(__file__).resolve().parent.parent / "tweak" / "SFPPrivateAddons.m").read_text(encoding="utf-8")
    defines = {m.group(1): int(m.group(2), 16) for m in re.finditer(r"#define (SFP_\w+_ADDR)\s+0x([0-9a-fA-F]+)UL", addons_src)}
    addr_vars = {m.group(1): int(m.group(2), 16) for m in re.finditer(r"uintptr_t (addr\w+)\s*= slide \+ 0x([0-9a-fA-F]+)UL;", addons_src)}
    checks: list[tuple[int, list[int]]] = []
    for m in re.finditer(r"SFPVerifyWords4\(([^,]+),\s*0x(\w+)U,\s*0x(\w+)U,\s*0x(\w+)U,\s*0x(\w+)U\)", addons_src):
        target = m.group(1).strip()
        if target in addr_vars:
            addr = addr_vars[target]
        else:
            t = target.replace("slide + ", "").strip()
            addr = defines[t] if t in defines else int(t.rstrip("UL"), 16)
        checks.append((addr, [int(m.group(i), 16) for i in range(2, 6)]))
    # town map fill, rig copy, game tick, weather dtor, 2 getters, sym hash, 3 scene helpers, model loader
    assert len(checks) == 15
    assert (0x0003A25C, [0xE92D40F0, 0xE28D700C, 0xE24DD010, 0xE1A06002]) in checks
    if _read_5261_words(0x0003A25C, 1) is None:
        pytest.skip("SFP_IPA_5261_PATH not set")
    for addr, words in checks:
        assert _read_5261_words(addr, 4) == words, hex(addr)


def test_ios_town_map_sky_swap_falls_back_to_stock_sky() -> None:
    addons_src = (Path(__file__).resolve().parent.parent / "tweak" / "SFPPrivateAddons.m").read_text(encoding="utf-8")
    body = addons_src.split("static void sfp_LoadModel(", 1)[1].split("\n}\n", 1)[0]
    # Only the town map sky path is redirected, and only for an active server weather
    assert "SFPPathIsStockSky(path) ? SFPTownMapSkyCode() : NULL" in body
    assert '"models/townmap_skydome_%s.m3g"' in body
    # A missing variant model falls through to the original path
    assert "if (*out) return;" in body
    assert body.rstrip().endswith("sOrigLoadModel(out, ctx, path);")
    sky = addons_src.split("static const char *SFPTownMapSkyCode(void) {", 1)[1].split("\n}\n", 1)[0]
    assert "if (!sSFPServerWeatherActive) return NULL;" in sky
    for code in ('"stm"', '"snw"', '"ngt"'):
        assert code in sky


def test_townmap_sky_variants_and_models() -> None:
    from PIL import Image

    from sfp_server.cdn.townmap_sky import (
        SKY_VARIANTS,
        STOCK_TEXTURE_NAME,
        build_townmap_sky_assets,
        grade_sky,
        patch_skydome_model,
    )

    # Same-length rename keeps the model layout; the rest of the bytes are untouched
    model = b"IM4M3G\x00hdr../textures/" + STOCK_TEXTURE_NAME + b"\x00tail"
    for code in SKY_VARIANTS:
        out = patch_skydome_model(model, code)
        assert len(out) == len(model)
        assert f"texture_town_skydome_{code}.m3g".encode() in out
        assert out.replace(f"_{code}.".encode(), b"_day.") == model
    with pytest.raises(ValueError):
        patch_skydome_model(model + STOCK_TEXTURE_NAME, "ngt")
    with pytest.raises(ValueError):
        patch_skydome_model(model, "night")

    day = Image.new("RGBA", (64, 64), (90, 160, 230, 255))
    day.paste((60, 170, 50, 255), (0, 32, 64, 64))  # "land"
    lum = lambda im: sum(im.convert("L").getdata()) / (64 * 64)  # noqa: E731
    night, storm, snow = (grade_sky(day, c) for c in ("ngt", "stm", "snw"))
    assert night.size == day.size and night.mode == "RGBA"
    assert lum(night) < lum(day) * 0.5
    assert lum(storm) < lum(day)
    r, g, b, _a = snow.getpixel((10, 50))
    assert min(r, g, b) > 150 and abs(r - g) < 20  # green land turned white
    with pytest.raises(ValueError):
        grade_sky(day, "xxx")

    assets = dict(build_townmap_sky_assets(model, day))
    assert len(assets) == 2 * len(SKY_VARIANTS)
    for code in SKY_VARIANTS:
        assert assets[f"/published.texture_pvrtc/textures/texture_town_skydome_{code}.m3g"][:7] == b"\xabIM3M3G"
        assert assets[f"/published/models/townmap_skydome_{code}.m3g"] == patch_skydome_model(model, code)


def test_ios_direct_server_mode_defaults_to_public_server() -> None:
    import re

    root = Path(__file__).resolve().parent.parent
    core_src = (root / "tweak" / "SFPPrivateCore.m").read_text(encoding="utf-8")
    assert 'static NSString *const kSFPDefaultServerURL = @"http://fp.idobyte.com";' in core_src
    legacy_src = (root / "tweak" / "legacy" / "SFPPrivateLegacy.m").read_text(encoding="utf-8")
    assert 'static NSString *const kSFPDefaultServerURL = @"http://fp.idobyte.com";' in legacy_src
    # The redirect itself is shared by Core and the iOS 5-7 tweak
    assert '#import "SFPServerRedirect.h"' in core_src
    assert '#import "../SFPServerRedirect.h"' in legacy_src
    core_src += (root / "tweak" / "SFPServerRedirect.h").read_text(encoding="utf-8")
    # iOS 5-7: live before the game starts, follows the setting, changeable in the panel and at login
    legacy_ctor = legacy_src.split("static void SFPPrivateInitialize(void) {", 1)[1]
    assert legacy_ctor.index("SFPInstallServerRedirect(bid);") < legacy_ctor.index("SFPSwizzleInstance([SKProductsRequest class]")
    assert "SFPUpdateServerRedirect(clean);" in legacy_src
    assert '@"Use Default"' in legacy_src and '[[SFPPrivateManager shared] setServerURL:(srv ?: @"")];' in legacy_src
    assert '(pre ? @"password_prehash" : @"password")' in legacy_src

    # Every EA domain the Android client redirects is redirected on iOS too
    smali = (root / "android-tweak" / "smali" / "com" / "sfp" / "privateclient" / "SFPPrivateClient.smali").read_text(
        encoding="utf-8"
    )
    body = smali.split(".method public static isTargetEADomain(", 1)[1].split(".end method", 1)[0]
    # Domain suffixes only ("synergy" is a substring check; iOS covers syn-*.sn.eamobile.com via eamobile.com)
    android_domains = {d for d in re.findall(r'const-string v0, "([a-z0-9.-]+)"', body) if "." in d}
    ios_block = core_src.split("static const char *const kSFPEAHostSuffixes[] = {", 1)[1].split("};", 1)[0]
    ios_domains = set(re.findall(r'"([a-z0-9.-]+)"', ios_block))
    assert android_domains and android_domains <= ios_domains

    # An EA-host server URL keeps the DNS mode; the redirect is live before the game starts
    update = core_src.split("static void SFPUpdateServerRedirect(NSString *serverURL) {", 1)[1].split("\n}\n", 1)[0]
    assert "!SFPHostIsEAHost(host)" in update
    ctor = core_src.split("static void SFPPrivateCoreInitialize(void) {", 1)[1]
    assert ctor.index("SFPInstallServerRedirect();") < ctor.index("SFPSwizzleInstance([SKProductsRequest class]")
    assert "SFPUpdateServerRedirect(clean);" in core_src

    # Engine HTTP + Nimble + DNS lookups; http targets never get the engine's SSL settings
    for sym in (
        '"CFHTTPMessageCreateRequest"',
        '"CFReadStreamCreateForHTTPRequest"',
        '"CFHTTPMessageSetHeaderFieldValue"',
        '"CFReadStreamSetProperty"',
        '"CFReadStreamClose"',
        '"gethostbyname"',
        "@selector(sfp_initWithURL:cachePolicy:timeoutInterval:)",
        "@selector(sfp_setURL:)",
    ):
        assert sym in core_src, sym
    setprop = core_src.split("static Boolean sfp_CFReadStreamSetProperty(", 1)[1].split("\n}\n", 1)[0]
    assert 'if (![sSFPRedirectScheme isEqualToString:@"https"]) return true;' in setprop
    assert "CFDictionaryRemoveValue(d, sSFPKeySSLPeerName);" in setprop

    patcher = (root / "tools" / "patch_android_apk.py").read_text(encoding="utf-8")
    assert 'default="http://fp.idobyte.com",' in patcher


def test_ios_panel_has_rewards_and_account_tabs_only() -> None:
    core_src = (Path(__file__).resolve().parent.parent / "tweak" / "SFPPrivateCore.m").read_text(encoding="utf-8")
    assert 'NSArray *tabTitles = [NSArray arrayWithObjects:@"Rewards", @"Account", nil];' in core_src
    assert "Mods & Perf" not in core_src and "_modsTabView" not in core_src
    # Clearing the server field falls back to the default (public) server
    submit = core_src.split("- (void)submitAuthPath:(NSString *)path {", 1)[1].split("\n}\n", 1)[0]
    assert '[[SFPPrivateManager shared] setServerURL:(srv ?: @"")];' in submit
    assert "if (clean.length == 0) clean = kSFPDefaultServerURL;" in core_src


def test_modded_ipa_minimum_os_follows_embedded_dylibs() -> None:
    from tools.build_modded_ipa import (
        LC_VERSION_MIN_IPHONEOS,
        MH_MAGIC,
        _format_os_version,
        _parse_os_version,
        _read_min_ios_version,
    )

    lc = struct.pack("<4I", LC_VERSION_MIN_IPHONEOS, 16, (8 << 16) | (0 << 8), 0)
    raw = struct.pack("<7I", MH_MAGIC, 12, 9, 6, 1, len(lc), 0) + lc + b"\x00" * 64
    assert _read_min_ios_version(raw) == (8, 0, 0)
    assert _parse_os_version("5.1.1") == (5, 1, 1) and _parse_os_version("8.0") == (8, 0, 0)
    assert max(_parse_os_version("5.1.1"), (8, 0, 0)) == (8, 0, 0)
    assert _format_os_version((8, 0, 0)) == "8.0" and _format_os_version((5, 1, 1)) == "5.1.1"
    src = (Path(__file__).resolve().parent.parent / "tools" / "build_modded_ipa.py").read_text(encoding="utf-8")
    assert 'pl["MinimumOSVersion"] = _format_os_version(min_os)' in src
    assert 'default=_REPO_ROOT / "data" / "tweak" / "SFPPrivateCore.dylib"' in src


def test_tweak_version_constants_follow_build_sh() -> None:
    """The HUD, panel and /private/world tweak_ver all read SFP_TWEAK_VERSION: it must track build.sh VER."""
    import re

    tweak = Path(__file__).resolve().parent.parent / "tweak"
    build = (tweak / "build.sh").read_text(encoding="utf-8")
    ver = re.search(r'^VER="([^"]+)"', build, re.M).group(1)
    assert build.count('-DSFP_TWEAK_VERSION="\\"$VER\\""') == 2
    header = (tweak / "SFPAddonAPI.h").read_text(encoding="utf-8")
    assert f'#define SFP_TWEAK_VERSION "{ver}"' in header
    addons = (tweak / "SFPPrivateAddons.m").read_text(encoding="utf-8")
    assert f'#define SFP_TWEAK_VERSION "{ver}"' in addons
    assert "#define SFP_ADDONS_BUILD_VERSION SFP_TWEAK_VERSION" in addons
    core = (tweak / "SFPPrivateCore.m").read_text(encoding="utf-8")
    assert "#define SFP_CORE_BUILD_VERSION SFP_TWEAK_VERSION" in core
    assert '@"2.4.0"' not in core


def test_ios_anim_cursor_guard_matches_real_binary() -> None:
    import os
    import struct
    import zipfile

    addons_src = (Path(__file__).resolve().parent.parent / "tweak" / "SFPPrivateAddons.m").read_text(encoding="utf-8")
    assert "#define SFP_ANIM_SAMPLE_ADDR 0x00e64ec4UL" in addons_src
    assert "SFPVerifyWords4(slide + SFP_ANIM_SAMPLE_ADDR, 0xe92d40f0U, 0xe28d700cU, 0xe92d0d00U, 0xe24d4018U)" in addons_src
    assert "sOrigAnimSample(cursor);" in addons_src
    # Attachment slots are 0..3 (SFP_ATTACH_SLOTS = 4 in Core)
    assert "SFPCrashAttachSnapshot(4," not in addons_src

    ipa = os.environ.get("SFP_IPA_5261_PATH")
    if not ipa or not Path(ipa).is_file():
        pytest.skip("SFP_IPA_5261_PATH not set")
    with zipfile.ZipFile(ipa) as zf:
        name = next(n for n in zf.namelist() if n.endswith(".app/SIMS3_UNIVERSAL"))
        data = zf.read(name)
    # __TEXT maps file offset 0 at vmaddr 0x4000
    words = struct.unpack_from("<4I", data, 0x00E64EC4 - 0x4000)
    assert words == (0xE92D40F0, 0xE28D700C, 0xE92D0D00, 0xE24D4018)


def test_ios_rig_teardown_guard_matches_real_binary() -> None:
    import os
    import struct
    import zipfile

    src = (Path(__file__).resolve().parent.parent / "tweak" / "SFPPrivateAddons.m").read_text(encoding="utf-8")
    assert "#define SFP_RIG_DTOR_ADDR     0x00e62a00UL" in src
    assert "#define SFP_RIG_ENTRY_VT_SLOT 0x01210640UL" in src
    # A junk source entry is rebuilt and never copied
    assert 'if (sfp_rig_sanitize_entry((uint32_t *)entry, "copy", &flagged)) {\n        return;' in src

    ipa = os.environ.get("SFP_IPA_5261_PATH")
    if not ipa or not Path(ipa).is_file():
        pytest.skip("SFP_IPA_5261_PATH not set")
    with zipfile.ZipFile(ipa) as zf:
        name = next(n for n in zf.namelist() if n.endswith(".app/SIMS3_UNIVERSAL"))
        data = zf.read(name)
    word = lambda va: struct.unpack_from("<I", data, va - 0x4000)[0]
    assert [word(0x00E62A00 + 4 * i) for i in range(4)] == [0xE92D40F0, 0xE28D700C, 0xE1A04000, 0xE30C0C04]
    # The entry vtable slot points into __DATA,__const, and vf2 is the entry destructor 0xe57154
    vt = word(0x01210640) + 8
    assert 0x0121A480 <= vt < 0x012560BC
    assert word(vt + 8) == 0x00E57154


def test_ios_anim_reset_guard_matches_real_binary() -> None:
    import os
    import struct
    import zipfile

    src = (Path(__file__).resolve().parent.parent / "tweak" / "SFPPrivateAddons.m").read_text(encoding="utf-8")
    assert "#define SFP_ANIM_RESET_ADDR 0x00e64a84UL" in src
    assert "uint32_t want98 = data + *(const uint32_t *)(src + 0x8c);" in src
    assert "sOrigAnimReset(cursor);" in src

    ipa = os.environ.get("SFP_IPA_5261_PATH")
    if not ipa or not Path(ipa).is_file():
        pytest.skip("SFP_IPA_5261_PATH not set")
    with zipfile.ZipFile(ipa) as zf:
        name = next(n for n in zf.namelist() if n.endswith(".app/SIMS3_UNIVERSAL"))
        data = zf.read(name)
    word = lambda va: struct.unpack_from("<I", data, va - 0x4000)[0]
    assert [word(0x00E64A84 + 4 * i) for i in range(4)] == [0xE92D40F0, 0xE28D700C, 0xE92D0D00, 0xE24DD008]
    # vf5 sets +0x98 = *(+0xa0)->+0xc + *(+0x8c): ldr r1,[r5,#0xa0] / ldr r0,[r5,#0x8c] / str r0,[r5,#0x98]
    assert word(0x00E65B78) == 0xE59510A0
    assert word(0x00E65B7C) == 0xE595008C
    assert word(0x00E65B88) == 0xE5850098


def test_served_dlc_animations_use_the_5261_clip_layout() -> None:
    import struct

    from sfp_server.cdn.buy_catalog import read_pack_entries
    from sfp_server.cdn.pack import parse_asset_list_bytes
    from sfp_server.cdn.sbin import parse_sbin_chunks

    root = Path(__file__).resolve().parent.parent / "assets" / "fm-0036"
    lists = sorted(root.glob("datapush_dlc_*.txt"))
    if not lists:
        pytest.skip("DLC packs not present")
    checked = 0
    for lst in lists:
        m = parse_asset_list_bytes(lst.read_bytes(), name=lst.name)
        want = {
            e.path for e in m.entries
            if "/animations/" in e.path and e.path.endswith(".sb") and not e.path.endswith(".channelmap.sb")
        }
        if not want:
            continue
        for path, blob in read_pack_entries(lst, want).items():
            _v, chunks = parse_sbin_chunks(blob)
            ch = {c.tag: c.payload for c in chunks}
            if b"STRU" not in ch:
                continue
            strs = [bytes(ch[b"CDAT"][o:o + n]).decode("utf-8", "replace") for o, n in struct.iter_unpack("<II", ch[b"CHDR"])]
            for i in range(len(ch[b"STRU"]) // 6):
                ni, fs, fc = struct.unpack_from("<HHH", ch[b"STRU"], i * 6)
                if strs[ni] != "AnimationClipExtra":
                    continue
                fields = {
                    strs[struct.unpack_from("<HHHH", ch[b"FIEL"], j * 8)[0]]: struct.unpack_from("<HHHH", ch[b"FIEL"], j * 8)[1:3]
                    for j in range(fs, fs + fc)
                }
                # v5.26.1 reads these as int32 at +8/+12/+16; a float here is read as ~0x3f800000
                assert fields.get("repositionOffsetForward") == (5, 8), (lst.name, path)
                assert fields.get("repositionOffsetLeft") == (5, 12), (lst.name, path)
                assert fields.get("repositionOffsetAngle") == (5, 16), (lst.name, path)
                checked += 1
    assert checked >= 400
