"""Clean-room tests for v119 iOS decrypted IPA exports (audio, CAS .bar, objects1, house catalog, HTTP routes)."""

from __future__ import annotations

import json
import os
import pathlib
import zipfile

import pytest
from fastapi.testclient import TestClient

from sfp_server.app import create_app
from sfp_server.cdn.backport import (
    SbinDoc,
    _collect_inline_struct_field,
    merge_ambient_sounds_v3,
    merge_cas_economy_v3,
    select_compatible_v119_cas,
    select_compatible_v119_objects,
)
from sfp_server.cdn.converter import (
    IM3M3G_MAGIC,
    convert_v119_cas_bar_to_5261,
    pack_arc0_bar,
    unpack_arc0_bar,
)
from sfp_server.cdn.homestore_opt import validate_v3_sbin_integrity
from sfp_server.cdn.pack import parse_asset_list_bytes, verify_pack_file
from sfp_server.cdn.v119_catalog import load_v119_export_catalog, parse_v119_house_templates
from sfp_server.config import ServerSettings

_REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
_V119_IOS_APP = _REPO_ROOT / "assets" / "119.0.286149 (iOS)" / "Payload" / "SIMS3_UNIVERSAL.app"
_V119_ANDROID_CACHE = _REPO_ROOT / "assets" / "119.0.286149 (android)" / "cache"
_IPA_5261_ENV = os.environ.get("SFP_IPA_5261_PATH", "").strip()
_IPA_5261 = pathlib.Path(_IPA_5261_ENV) if _IPA_5261_ENV else pathlib.Path("__missing_5261_ipa__")
_FM_DIR = _REPO_ROOT / "assets" / "fm-0036"


def test_arc0_bar_synthetic_roundtrip() -> None:
    entries = [
        ("test_alpha.m3g", IM3M3G_MAGIC + b"\x00\x01\x02\x03\x04"),
        ("test_beta.txt", b"hello_arc0"),
    ]
    packed = pack_arc0_bar(entries)
    assert packed[:4] == b"ARC0"
    assert unpack_arc0_bar(packed) == entries


@pytest.mark.skipif(not _V119_IOS_APP.is_dir(), reason="v119 iOS IPA not extracted")
def test_v119_cas_bar_real_conversion() -> None:
    sample_bar = _V119_IOS_APP / "published.texture_astc" / "textures_cas" / "paintover_sf_torso_egyptian.bar"
    assert sample_bar.is_file()
    conv_bytes, names = convert_v119_cas_bar_to_5261(sample_bar.read_bytes(), max_dim=128)
    assert names
    assert all(n.endswith(".m3g") for n in names)
    unpacked = unpack_arc0_bar(conv_bytes)
    assert len(unpacked) == len(names)
    assert all(payload.startswith(IM3M3G_MAGIC) for _n, payload in unpacked)


@pytest.mark.skipif(not (_V119_IOS_APP.is_dir() and _IPA_5261.is_file()), reason="Real 5.26.1 / v119 assets unavailable")
def test_merge_ambient_sounds_and_cas_real() -> None:
    with zipfile.ZipFile(_IPA_5261) as zf:
        amb_base = zf.read("Payload/SIMS3_UNIVERSAL.app/published/data/ambient_sounds.sb")
        cas_base = zf.read("Payload/SIMS3_UNIVERSAL.app/published/data/cas_economy.sb")
        existing_bars = {n.rsplit("/", 1)[-1] for n in zf.namelist() if n.lower().endswith(".bar")}

    amb_v119 = (_V119_IOS_APP / "published" / "data" / "ambient_sounds.sb").read_bytes()
    merged_amb, added_amb = merge_ambient_sounds_v3(amb_base, amb_v119)
    assert added_amb >= 1
    assert validate_v3_sbin_integrity("ambient_sounds.sb", merged_amb)["strings"] < 1000

    cas_v119 = (_V119_IOS_APP / "published" / "data" / "cas_economy.sb").read_bytes()
    rows, bars, _stats = select_compatible_v119_cas(
        ipa_cas_econ_v3=cas_base,
        v119_cas_econ_v4=cas_v119,
        v119_cas_bar_dir=_V119_IOS_APP / "published.texture_astc" / "textures_cas",
        existing_bar_names=existing_bars,
        max_items=50,
    )
    assert len(rows) > 0 and len(bars) > 0
    assert all(r["unlock_event"] == "" and r["texture"].endswith(".m3g") for r in rows)
    merged_cas, added_cas = merge_cas_economy_v3(cas_base, rows)
    assert added_cas == len(rows)
    assert validate_v3_sbin_integrity("cas_economy.sb", merged_cas)["strings"] < 60000


@pytest.mark.skipif(not _V119_IOS_APP.is_dir(), reason="v119 iOS IPA not extracted")
def test_parse_v119_house_templates_real() -> None:
    ht = _V119_IOS_APP / "published" / "data" / "house_templates" / "house_templates.sb"
    res = parse_v119_house_templates(ht.read_bytes(), {"OBJECT_STARTPOS_ATHOME", "OBJECT_TOWN"}, top_n=10)
    assert res["total_templates"] >= 900
    assert len(res["top_templates"]) == 10


@pytest.mark.skipif(
    not (_FM_DIR / "v119_ios_export_catalog.json").is_file(),
    reason="Live FM-0036 assets not present",
)
def test_live_fm0036_packs_and_catalog() -> None:
    cat = load_v119_export_catalog(_FM_DIR)
    assert cat["audio"]["new_music_tracks"] >= 39
    assert cat["catalog"]["cas_items_added"] > 0
    assert cat["architect_houses"]["total_templates"] >= 900

    for list_name in (
        "datapush_dlc_v119_audio.txt",
        "datapush_dlc_v119_cas_sku_texture_pvrtc.txt",
        "datapush_dlc_v119_p3_models.txt",
        "datapush_dlc_v119_p3_sku_texture_pvrtc.txt",
        "datapush_dlc_events.txt",
    ):
        txt_p = _FM_DIR / list_name
        assert txt_p.is_file(), f"Missing {txt_p}"
        m = parse_asset_list_bytes(txt_p.read_bytes(), name=list_name)
        errs = verify_pack_file(m, _FM_DIR / m.pack_filename)
        assert errs == [], f"Errors in {list_name}: {errs}"


@pytest.mark.skipif(
    not (_V119_IOS_APP.is_dir() and _V119_ANDROID_CACHE.is_dir() and _IPA_5261.is_file()),
    reason="Real 5.26.1 / v119 assets unavailable",
)
def test_select_compatible_objects_with_objects1(tmp_path: pathlib.Path) -> None:
    with zipfile.ZipFile(_IPA_5261) as zf:
        for rel in (
            "published/data/objects.sb",
            "published/data/actions.sb",
        ):
            dst = tmp_path / "ipa" / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_bytes(zf.read(f"Payload/SIMS3_UNIVERSAL.app/{rel}"))
        ipa_obj_bytes = (tmp_path / "ipa" / "published/data/objects.sb").read_bytes()
        ipa_act_bytes = (tmp_path / "ipa" / "published/data/actions.sb").read_bytes()

    v119_obj1 = _V119_IOS_APP / "published" / "data" / "objects1.sb"
    assert v119_obj1.is_file()
    rows, econ, _mdls, _tex, _strs, _stats = select_compatible_v119_objects(
        ipa_objects_v3=ipa_obj_bytes,
        v119_objects_v4=(_V119_IOS_APP / "published" / "data" / "objects.sb").read_bytes(),
        v119_objects_economy_v4=(_V119_IOS_APP / "published" / "data" / "objects_economy.sb").read_bytes(),
        ipa_actions_v3=ipa_act_bytes,
        v119_cache_root=_V119_ANDROID_CACHE,
        ipa_root=tmp_path / "ipa",
        v119_strings={},
        covered_paths=set(),
        max_objects=50,
        v119_objects1_v4=v119_obj1.read_bytes(),
        v119_ios_root=_V119_IOS_APP,
    )
    assert len(rows) > 0 and len(econ) == len(rows)

    # Backported fields stay inside what v5.26.1 understands
    ipa_doc = SbinDoc(ipa_obj_bytes)
    valid_types = _collect_inline_struct_field(ipa_doc, "InterestPoint", "type")
    n_pd = len(ipa_doc.enums.get("PostureDirection", []))
    for row in rows:
        assert 0 <= row["footprint_width"] <= 255 and 0 <= row["footprint_height"] <= 255
        assert row["occupied_count"] >= 0
        for ip in row["interest_points"]:
            assert ip["type"] in valid_types
            assert 0 <= ip["posture_direction"] < max(n_pd, 1)


def test_http_soundpacks_range_and_v119_exports(tmp_path: pathlib.Path) -> None:
    music_src = _REPO_ROOT / "data" / "plugins" / "music"
    (tmp_path / "plugins").mkdir(parents=True, exist_ok=True)
    if music_src.is_dir() and any(music_src.glob("*.mp3")):
        (tmp_path / "plugins" / "music").symlink_to(music_src)
        min_tracks = 39
    else:
        music_dir = tmp_path / "plugins" / "music"
        music_dir.mkdir(parents=True, exist_ok=True)
        (music_dir / "sample_track.mp3").write_bytes(b"ID3\x03\x00" + (b"\x00" * 2048))
        min_tracks = 1

    if (_FM_DIR / "v119_ios_export_catalog.json").is_file():
        assets_dir = _REPO_ROOT / "assets"
    else:
        assets_dir = tmp_path / "assets"
        fm_dir = assets_dir / "fm-0036"
        fm_dir.mkdir(parents=True, exist_ok=True)
        (fm_dir / "v119_ios_export_catalog.json").write_text(
            json.dumps({"ok": True, "audio": {"new_music_tracks": 39}}) + "\n",
            encoding="utf-8",
        )

    cfg = ServerSettings(
        data_dir=tmp_path,
        assets_dir=assets_dir,
        certs_dir=tmp_path / "certs",
        db_path=tmp_path / "test.db",
    )
    app = create_app(cfg)
    client = TestClient(app)

    r_sp = client.get("/private/soundpacks")
    assert r_sp.status_code == 200
    sp_data = r_sp.json()
    assert sp_data["ok"] is True
    assert sp_data["count"] >= min_tracks
    track0 = sp_data["tracks"][0]
    assert "stream_url" in track0

    r_range = client.get(track0["stream_url"], headers={"Range": "bytes=0-1023"})
    assert r_range.status_code == 206
    assert len(r_range.content) == 1024
    assert r_range.headers.get("accept-ranges") == "bytes"
    assert r_range.headers.get("content-range", "").startswith("bytes 0-1023/")

    r_exp = client.get("/private/v119/exports")
    assert r_exp.status_code == 200
    exp = r_exp.json()
    assert exp["ok"] is True
    assert exp["audio"]["new_music_tracks"] >= 39
