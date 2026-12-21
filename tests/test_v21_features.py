"""Tests for Private Edition v2.1.0 features (Pillars 2, 3, 5, 6)."""

from __future__ import annotations

import io
import sqlite3
import struct
import zipfile
import zlib
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from sfp_server.app import create_app
from sfp_server.cdn.sbin import serialize_sbin
from sfp_server.cloudcell.save_compat import ZBDS_MAGIC, ZBIN_MAGIC, compress_zbin, decompress_cloud_save
from sfp_server.cloudcell.save_editor import (
    create_save_snapshot,
    inspect_cloud_save,
    list_save_snapshots,
    load_save_snapshot,
    patch_cloud_save,
)
from sfp_server.config import ServerSettings
from sfp_server.scheduler import (
    advance_weather_schedule,
    claim_daily_reward,
    get_daily_status,
    set_weather_schedule,
)
from sfp_server.storage import ServerStorage
from tests.conftest import pack_ot1_table


def _build_editable_save(
    *,
    container: str = "ZBIN",
    xor_key: int = 0x13572468,
    simoleons: int = 25000,
    lp: int = 120,
    sp: int = 45,
    xp: int = 8400,
    level: int = 12,
    vip_points: int = 500,
    vip_level: int = 3,
    town_value: int = 180000,
) -> bytes:
    strings = [
        "player_data",               # 0
        "metascore",                 # 1
        "vip_status",                # 2
        "sims",                      # 3
        "houses",                    # 4
        "vip_time_investment_data",  # 5
        "money",                     # 6
        "lifeStylePoints",           # 7
        "currency3",                 # 8
        "townmapValue",              # 9
        "townmapValue_Max",          # 10
        "level",                     # 11
        "xp",                        # 12
        "unlocked_sims",             # 13
        "points",                    # 14
        "last_seen_level",           # 15
    ]
    chdr = bytearray()
    cdat = bytearray()
    for s in strings:
        b = s.encode("utf-8") + b"\x00"
        chdr.extend(struct.pack("<II", len(cdat), len(b) - 1))
        cdat.extend(b)

    def enc(v: int) -> bytes:
        return struct.pack("<I", (v & 0xFFFFFFFF) ^ xor_key)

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
        pack_ot1_table(
            [
                (0, 15, struct.pack("<I", 1)),
                (3, 15, struct.pack("<I", 4)),
                (4, 15, struct.pack("<I", 5)),
            ]
        ),
    )
    # oid 1: player_data
    add_obj(
        1,
        pack_ot1_table(
            [
                (5, 5, struct.pack("<I", xor_key)),
                (6, 5, enc(simoleons)),
                (7, 5, enc(lp)),
                (8, 5, enc(sp)),
                (9, 5, struct.pack("<i", town_value)),
                (10, 5, struct.pack("<i", town_value)),
                (1, 15, struct.pack("<I", 2)),
                (2, 15, struct.pack("<I", 3)),
            ]
        ),
    )
    # oid 2: metascore
    add_obj(
        1,
        pack_ot1_table(
            [
                (11, 5, enc(level)),
                (12, 5, enc(xp)),
                (13, 5, enc(4)),
            ]
        ),
    )
    # oid 3: vip_status
    add_obj(
        1,
        pack_ot1_table(
            [
                (14, 5, enc(vip_points)),
                (15, 5, enc(vip_level)),
            ]
        ),
    )
    # oid 4: sims array (count=2)
    add_obj(2, struct.pack("<IIII", 0x000F, 2, 0, 0))
    # oid 5: houses array (count=1)
    add_obj(2, struct.pack("<III", 0x000F, 1, 0))
    while len(data) % 4 != 0:
        data.append(0)

    ohdr_buf = struct.pack(f"<{len(ohdr)}I", *ohdr)
    sbin_ver = 4 if container == "ZBDS" else 3
    sbin = serialize_sbin(
        sbin_ver,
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
    if container == "ZBDS":
        comp = zlib.compressobj(6, zlib.DEFLATED, 31)
        gz = comp.compress(sbin) + comp.flush()
        return ZBDS_MAGIC + struct.pack("<I", len(sbin)) + gz
    return compress_zbin(sbin)


def _make_settings(tmp_path: Path) -> ServerSettings:
    assets_dir = tmp_path / "assets"
    sfp_live = assets_dir / "sfp-live"
    sfp_live.mkdir(parents=True, exist_ok=True)
    (sfp_live / "manifest_architect_homes").write_text('{"rounds": 1}', encoding="utf-8")
    (sfp_live / "architect_homes_round_1.bin").write_bytes(b"ARCHDATA" * 8)
    return ServerSettings(
        data_dir=tmp_path / "data",
        assets_dir=assets_dir,
        certs_dir=tmp_path / "certs",
    )


@pytest.mark.parametrize("container", ["ZBIN", "ZBDS"])
def test_save_editor_inspect_patch_and_snapshot_roundtrip(tmp_path: Path, container: str) -> None:
    raw = _build_editable_save(container=container, simoleons=12345, lp=77, sp=19, level=9)
    info = inspect_cloud_save(raw)
    assert info["container"] == container
    assert info["simoleons"] == 12345
    assert info["lp"] == 77
    assert info["sp"] == 19
    assert info["level"] == 9
    assert info["sim_count"] == 2
    assert info["house_count"] == 1
    assert info["xor_key_hex"] == "0x13572468"

    patched, patched_info = patch_cloud_save(
        raw,
        {
            "simoleons": 999999,
            "lp": 5000,
            "sp": 2500,
            "level": 40,
            "xp": 123456,
            "vip_points": 25000,
            "vip_level": 12,
            "town_value": 4500000,
        },
    )
    assert patched.startswith(ZBDS_MAGIC if container == "ZBDS" else ZBIN_MAGIC)
    assert len(decompress_cloud_save(patched)) > 0
    assert patched_info["simoleons"] == 999999
    assert patched_info["lp"] == 5000
    assert patched_info["sp"] == 2500
    assert patched_info["level"] == 40
    assert patched_info["vip_level"] == 12
    assert patched_info["town_value"] == 4500000

    saves_dir = tmp_path / "saves"
    snap = create_save_snapshot(saves_dir, 100001, "ios", raw, label="manual")
    listed = list_save_snapshots(saves_dir, 100001, slot_key="ios")
    assert len(listed) == 1
    assert listed[0]["filename"] == snap["filename"]
    assert load_save_snapshot(saves_dir, 100001, snap["filename"]) == raw

    with pytest.raises(ValueError):
        load_save_snapshot(saves_dir, 100001, "../escape.sav")


def test_admin_save_editor_snapshots_and_restore_routes(tmp_path: Path) -> None:
    cfg = _make_settings(tmp_path)
    app = create_app(cfg)
    with TestClient(app) as client:
        storage: ServerStorage = app.state.storage
        acct = storage.register_private_account(
            username="townbuilder",
            password="password123",
            display_name="TownBuilder",
            member_id=100001,
        )
        m = storage.get_member(int(acct["member_id"]))
        assert m is not None
        save_path = (cfg.data_dir / "saves" / "100001" / "ios.sav").resolve()
        save_path.parent.mkdir(parents=True, exist_ok=True)
        orig = _build_editable_save(container="ZBIN", simoleons=5000, lp=25, level=5)
        save_path.write_bytes(orig)
        row = storage.upsert_cloud_save(
            member_id=int(m["member_id"]),
            slot_key="ios",
            file_path=str(save_path),
            size_bytes=len(orig),
            md5_hex="abc",
            device_name="iPad 4",
            savegame_version="5.26.1",
        )
        sid = int(row["id"])

        r_list = client.get("/admin/saves?decode=true")
        assert r_list.status_code == 200
        saves = r_list.json()["saves"]
        assert len(saves) == 1
        assert saves[0]["decoded"]["simoleons"] == 5000
        assert saves[0]["member_name"] == "TownBuilder"

        r_insp = client.get(f"/admin/saves/{sid}/inspect")
        assert r_insp.status_code == 200
        assert r_insp.json()["decoded"]["lp"] == 25

        r_edit = client.post(
            f"/admin/saves/{sid}/edit",
            json={"simoleons": 777777, "lp": 888, "level": 33},
        )
        assert r_edit.status_code == 200
        edit_body = r_edit.json()
        assert edit_body["decoded"]["simoleons"] == 777777
        assert edit_body["decoded"]["lp"] == 888
        assert edit_body["decoded"]["level"] == 33
        snap_fn = edit_body["backup_snapshot"]["filename"]

        # Snapshot download works cleanly
        r_dl_snap = client.get(f"/admin/saves/{sid}/download?snapshot={snap_fn}")
        assert r_dl_snap.status_code == 200
        assert r_dl_snap.content == orig

        # Restore reverts save back to 5000 Simoleons and takes a pre_restore safety snapshot
        r_rest = client.post(f"/admin/saves/{sid}/restore", json={"filename": snap_fn})
        assert r_rest.status_code == 200
        assert r_rest.json()["decoded"]["simoleons"] == 5000
        assert len(r_rest.json()["snapshots"]) >= 2

        # Manual snapshot creation
        r_snap = client.post(f"/admin/saves/{sid}/snapshots", json={"label": "checkpoint"})
        assert r_snap.status_code == 200
        assert any(s["label"] == "checkpoint" for s in r_snap.json()["snapshots"])


def test_scheduler_daily_streaks_and_friend_gifts(tmp_path: Path) -> None:
    cfg = _make_settings(tmp_path)
    app = create_app(cfg)
    with TestClient(app) as client:
        storage: ServerStorage = app.state.storage
        acct1 = storage.register_private_account(
            username="alice", password="pass123", display_name="Alice"
        )
        acct2 = storage.register_private_account(
            username="bob", password="pass123", display_name="Bob"
        )
        tok1 = str(acct1["auth_token"])
        tok2 = str(acct2["auth_token"])

        # Verify /private/me includes daily_bonus and member_id
        me1 = client.get(f"/private/me?token={tok1}").json()
        me2 = client.get(f"/private/me?token={tok2}").json()
        assert me1["ok"] and me1["account"]["member_id"]
        assert me2["ok"] and me2["account"]["member_id"]
        assert me1["daily_bonus"]["can_claim"] is True
        mid1 = int(me1["account"]["member_id"])
        mid2 = int(me2["account"]["member_id"])

        # Daily login streak across 3 consecutive UTC days queues a Day-3 bonus gift
        day0 = 1_750_032_000.0  # exact UTC day start
        ok1, res1 = claim_daily_reward(storage, int(acct1["account_id"]), now_ts=day0)
        assert ok1 and res1["streak_day"] == 1 and res1["points_awarded"] == 150
        ok_dup, res_dup = claim_daily_reward(storage, int(acct1["account_id"]), now_ts=day0 + 3600)
        assert not ok_dup and res_dup["error"] == "already_claimed_today"

        ok2, res2 = claim_daily_reward(storage, int(acct1["account_id"]), now_ts=day0 + 86400)
        assert ok2 and res2["streak_day"] == 2
        ok3, res3 = claim_daily_reward(storage, int(acct1["account_id"]), now_ts=day0 + 2 * 86400)
        assert ok3 and res3["streak_day"] == 3 and res3["gift_queued"] is True

        alice_gifts = storage.list_adhoc_gifts(mid1)
        assert any(g["reward_spec"] == "simoleons:100000" and "Day 3" in g["title"] for g in alice_gifts)

        # HTTP endpoint /private/daily-claim works for Bob
        r_claim = client.post("/private/daily-claim", json={"token": tok2})
        assert r_claim.status_code == 200
        assert r_claim.json()["ok"] is True
        assert r_claim.json()["points_awarded"] == 150

        # Duplicate HTTP claim on same UTC day returns already_claimed_today cleanly
        r_dup = client.post("/private/daily-claim", json={"token": tok2})
        assert r_dup.status_code == 200
        assert r_dup.json()["ok"] is False
        assert r_dup.json()["error"] == "already_claimed_today"

        # Player-to-player friend gift deducts PT from Alice and queues adhoc gift for Bob
        r_gift = client.post(
            "/private/gifts/send",
            json={
                "token": tok1,
                "target_member_id": mid2,
                "pack_key": "gift_lp_50",
                "note": "Enjoy!",
            },
        )
        assert r_gift.status_code == 200
        gbody = r_gift.json()
        assert gbody["ok"] is True
        assert gbody["cost"] == 40
        bob_gifts = storage.list_adhoc_gifts(mid2)
        assert any(g["reward_spec"] == "lifepoints:50" and "Alice" in g["title"] for g in bob_gifts)

        # Weather schedule admin routes (cycle + realistic)
        r_ws = client.post(
            "/admin/weather-schedule",
            json={"enabled": True, "mode": "cycle", "interval_minutes": 30},
        )
        assert r_ws.status_code == 200
        assert r_ws.json()["schedule"]["enabled"] is True

        r_adv1 = client.post("/admin/weather-schedule/advance")
        assert r_adv1.status_code == 200
        ww1 = r_adv1.json()["world_weather"]
        r_adv2 = client.post("/admin/weather-schedule/advance")
        assert r_adv2.status_code == 200
        ww2 = r_adv2.json()["world_weather"]
        assert (ww1["weather"], ww1["time_of_day"]) != (ww2["weather"], ww2["time_of_day"])

        set_weather_schedule(storage, {"enabled": True, "mode": "realistic", "interval_minutes": 60})
        real_res = advance_weather_schedule(storage, cfg, force=True, now_ts=1_750_032_000.0)
        assert real_res is not None
        assert real_res["world_weather"]["enabled"] is True

        r_daily_admin = client.get("/admin/daily-rewards")
        assert r_daily_admin.status_code == 200
        assert len(r_daily_admin.json()["accounts"]) == 2
        assert get_daily_status(storage, int(acct2["account_id"]))["can_claim"] is False


def test_architect_homes_health_metrics_and_backup_zip(tmp_path: Path) -> None:
    cfg = _make_settings(tmp_path)
    app = create_app(cfg)
    with TestClient(app) as client:
        storage: ServerStorage = app.state.storage
        acct = storage.register_private_account(
            username="backupplayer",
            password="password123",
            display_name="BackupPlayer",
            member_id=100099,
        )
        m = storage.get_member(int(acct["member_id"]))
        assert m is not None
        save_path = (cfg.data_dir / "saves" / "100099" / "ios.sav").resolve()
        save_path.parent.mkdir(parents=True, exist_ok=True)
        save_bytes = _build_editable_save(container="ZBIN", simoleons=42000)
        save_path.write_bytes(save_bytes)
        storage.upsert_cloud_save(
            member_id=int(m["member_id"]),
            slot_key="ios",
            file_path=str(save_path),
            size_bytes=len(save_bytes),
            md5_hex="def",
        )

        r_arch = client.get("/admin/architect-homes")
        assert r_arch.status_code == 200
        arch = r_arch.json()
        assert arch["manifest_exists"] is True
        assert len(arch["rounds"]) == 1
        assert arch["rounds"][0]["filename"] == "architect_homes_round_1.bin"

        r_ref = client.post("/admin/architect-homes/refresh")
        assert r_ref.status_code == 200

        r_health = client.get("/admin/health-metrics")
        assert r_health.status_code == 200
        hm = r_health.json()
        assert hm["ok"] is True
        assert hm["members"] == 1
        assert hm["cloud_saves"] == 1

        r_head = client.head("/admin/backup/download")
        assert r_head.status_code == 200
        assert "application/zip" in r_head.headers["content-type"]

        r_zip = client.get("/admin/backup/download")
        assert r_zip.status_code == 200
        with zipfile.ZipFile(io.BytesIO(r_zip.content), "r") as zf:
            names = set(zf.namelist())
            assert "sfp_server.db" in names
            assert "saves/100099/ios.sav" in names
            db_tmp = tmp_path / "restored.db"
            db_tmp.write_bytes(zf.read("sfp_server.db"))
            conn = sqlite3.connect(str(db_tmp))
            try:
                cnt = conn.execute("SELECT COUNT(*) FROM cloudcell_members").fetchone()[0]
                assert cnt == 1
            finally:
                conn.close()
