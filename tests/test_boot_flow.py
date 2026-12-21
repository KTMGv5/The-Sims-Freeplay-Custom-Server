"""End-to-end tests simulating The Sims FreePlay v5.26.1 iOS boot sequence."""

from __future__ import annotations

import plistlib
import time
from pathlib import Path

import pytest
from cryptography import x509
from fastapi.testclient import TestClient

from sfp_server.app import create_app
from sfp_server.cloudcell.blob import BinaryReader, BinaryWriter, double_box, double_unbox
from sfp_server.cloudcell.sync import (
    SUBSYNC_ACHIEVEMENT_REFRESH,
    SUBSYNC_CLIENT_VERSION_80,
    SUBSYNC_CLOUDCELL_BLOB_64,
    SUBSYNC_CLOUDCELL_ID,
    SUBSYNC_EVENT_COUNTERS,
    SUBSYNC_FETCH_ADHOC_GIFTS,
    SUBSYNC_FETCH_STORE_GIFTS,
    SUBSYNC_FILE_REFRESH,
    SUBSYNC_GAME_CONFIG,
    SUBSYNC_GET_TIME,
    SUBSYNC_MEMBER_GAME_SAVE_LIST,
    SUBSYNC_MEMBER_IS_VALID,
    SUBSYNC_ONLINE_CHECK,
    SUBSYNC_STORE_REFRESH,
    SUBSYNC_TELEMETRY_68,
    SUBSYNC_TEXT_REFRESH,
)
from tests.conftest import make_settings


def _build_client_sync_request(
    *,
    member_id: int,
    subsyncs: list[tuple[int, int, int, bytes]],
    client_strings: list[str] | None = None,
) -> bytes:
    """Build a byte-accurate v5.26.1 CC_Sync.php client request payload."""
    w = BinaryWriter()
    w.write_u32(31)  # Cloudcell protocol version
    w.write_u32(36)  # Game ID (0036)
    w.write_u32(5261)  # Game version
    w.write_u32(1)  # Text version

    strings = client_strings or [
        "iPad4,1",
        "9.3.5",
        "5.26.1",
        "en",
        "US",
        "com.ea.sims3deluxe.ipad.inc",
        "test-device-hash",
    ]
    assert len(strings) == 7
    for s in strings:
        w.write_string(s)

    w.write_u32(0)  # reserved zero

    # Auth block (1 record with 4 strings)
    w.write_u32(1)
    w.write_u32(1)
    for field in ("auth-id", "auth-token", "auth-name", ""):
        w.write_string(field)

    w.write_u32(member_id)

    for sid, ver, flag, payload in subsyncs:
        w.write_u32(sid)
        w.write_u32(ver)
        w.write_u32(flag)
        w.write_sub_blob(payload)

    return double_box(w.to_bytes(), xor_seed=0x42)


def test_full_ios_5261_boot_multi_domain(tmp_path: Path) -> None:
    cfg = make_settings(tmp_path, routing_mode="multi_domain")
    with TestClient(create_app(cfg)) as client:
        # 1. Synergy Director (force-update bypass + serverData array)
        r = client.get(
            "/director/api/iphone/getDirectionByBundle",
            params={"bundleId": "com.ea.sims3deluxe.ipad.inc", "idfv": "TEST-IDFV-1"},
        )
        assert r.status_code == 200
        body = r.json()
        assert body["resultCode"] == 0
        assert body["appUpgrade"] == 0
        # Nimble calls ObjC -stringValue on sellId, productId, hwId, and uid (must be JSON ints)
        assert body["sellId"] == 855090 and isinstance(body["sellId"], int)
        assert body["productId"] == 42702 and isinstance(body["productId"], int)
        assert isinstance(body["hwId"], int) and body["hwId"] > 0
        assert isinstance(body["serverData"], list)
        assert len(body["serverData"]) == 18
        sd = {item["key"]: item["value"] for item in body["serverData"]}
        assert sd["synergy.director"] == "https://syn-dir.sn.eamobile.com"
        assert sd["akamai.url"] == "http://cdn.skum.eamobile.com/skumasset/gameasset/"
        assert sd["eadp.friends.host"] == "friends.eamobile.com"

        # 2. Synergy device & anonymous UID lifecycle (persisted in SQLite)
        r_dev = client.get("/user/api/iphone/getDeviceID", params={"idfv": "TEST-IDFV-1"})
        assert r_dev.status_code == 200
        device_id = r_dev.json()["deviceId"]
        assert device_id

        r_val = client.get("/user/api/iphone/validateDeviceID", params={"eadeviceid": device_id})
        assert r_val.status_code == 200
        assert r_val.json()["deviceId"] == device_id

        r_ids = client.get("/user/api/core/obtainAndVerifyIds", params={"idfv": "TEST-IDFV-1"})
        assert r_ids.status_code == 200
        ids_body = r_ids.json()
        assert ids_body["deviceId"] == device_id
        assert ids_body["uid"]
        assert ids_body["anonUsrTok"]

        r_uid = client.get("/user/api/iphone/getAnonUid", params={"eadeviceid": device_id})
        assert r_uid.status_code == 200
        assert isinstance(r_uid.json()["uid"], int)
        assert r_uid.json()["uid"] == ids_body["uid"]

        # 3. GeoIP age requirements + telemetry + store/push stubs
        assert client.get("/rest/agerequirements/ip").json()["ageRequirement"] == 13
        assert client.post("/tracking/api/core/logEvent", json={"events": []}).json()["resultCode"] == 0
        assert client.post("/s2s/api/core/postEvents", json={"events": []}).json()["resultCode"] == 0
        assert client.get("/product/api/core/getAvailableItems").json()["resultCode"] == 0
        assert client.post("/drm/api/iphone/verifyAndRecordPurchase", json={}).json()["verified"] is True
        assert client.post("/m2u/api/core/registerDevice", json={}).json()["resultCode"] == 0
        assert client.post("/games/42702/devices", json={"userAlias": "123"}).json()["resultCode"] == 0

        # 4. Connectivity probes
        gif_resp = client.get("/_.gif")
        assert gif_resp.status_code == 200
        assert gif_resp.headers["content-type"].startswith("image/gif")
        assert gif_resp.content.startswith(b"GIF89a")

        ping_resp = client.get("/", headers={"Host": "ping1.tnt-ea.com"})
        assert ping_resp.status_code == 200
        assert ping_resp.content == b"OK"

        # 5. Server time sync (/time + X-Request-Start) and admin clock controls
        now = time.time()
        t_resp = client.post("/time")
        assert t_resp.status_code == 200
        ts = float(t_resp.headers["X-Request-Start"])
        assert abs(ts - now) < 10.0

        assert client.post("/admin/time", json={"frozen_unix_time": 1700000000.0}).status_code == 200
        assert float(client.post("/time").headers["X-Request-Start"]) == pytest.approx(1700000000.0)

        assert (
            client.post("/admin/time", json={"unfreeze": True, "time_offset_seconds": 3600.0}).status_code
            == 200
        )
        shifted = float(client.post("/time").headers["X-Request-Start"])
        assert abs(shifted - (time.time() + 3600.0)) < 10.0

        # Freeze to deterministic timestamp for SubSyncGetTime verification
        client.post("/admin/time", json={"frozen_unix_time": 1700000123.0})

        # 6. Cloudcell POST /CC_Sync.php with sentinel member_id 0xFFFFFFFF (-1) + all supported SubSyncs
        queued = [
            (SUBSYNC_GET_TIME, 3, 0, b""),
            (SUBSYNC_GAME_CONFIG, 1, 0, b""),
            (SUBSYNC_FILE_REFRESH, 1, 0, b""),
            (SUBSYNC_TEXT_REFRESH, 1, 0, b""),
            (SUBSYNC_ONLINE_CHECK, 1, 0, b""),
            (SUBSYNC_MEMBER_IS_VALID, 1, 0, b""),
            (SUBSYNC_CLOUDCELL_ID, 1, 0, b""),
            (SUBSYNC_ACHIEVEMENT_REFRESH, 1, 0, b""),
            (SUBSYNC_STORE_REFRESH, 1, 0, b""),
            (SUBSYNC_MEMBER_GAME_SAVE_LIST, 1, 0, b""),
            (SUBSYNC_CLOUDCELL_BLOB_64, 1, 0, b""),
            (SUBSYNC_FETCH_STORE_GIFTS, 2711, 0, b""),
            (SUBSYNC_FETCH_ADHOC_GIFTS, 5610, 0, b"\x00\x00\x00\x00"),
            (SUBSYNC_TELEMETRY_68, 3281, 0, b""),
            (SUBSYNC_CLIENT_VERSION_80, 1079, 0, b""),
            (SUBSYNC_EVENT_COUNTERS, 5646, 0, b""),
            (99999, 1, 0, b"\xde\xad\xbe\xef"),
        ]
        sync_req = _build_client_sync_request(member_id=0xFFFFFFFF, subsyncs=queued)
        sync_resp = client.post("/CC_Sync.php", content=sync_req)
        assert sync_resp.status_code == 200
        assert "x-request-start" in sync_resp.headers

        plain = double_unbox(sync_resp.content)
        reader = BinaryReader(plain)
        assert reader.read_u32() == 1  # success
        assert reader.read_u32() == 34573  # cloudcell_config_version
        member_id = reader.read_u32()
        assert member_id == 100001
        assert reader.read_bool() is False
        assert reader.read_bool() is False

        blobs = [reader.read_sub_blob() for _ in queued]
        assert reader.read_u32() == 0  # disabled_subsyncs count
        assert reader.eof()

        # Verify each SubSync payload matches SIMS3_UNIVERSAL unpack expectations
        r_time = BinaryReader(blobs[0])
        assert r_time.read_u32() == 0
        assert r_time.read_u32() == 1700000123
        assert r_time.eof()

        for idx in (1, 2, 3, 9, 11, 12):  # GameConfig, File, Text, SaveList, StoreGifts, AdHocGifts
            assert BinaryReader(blobs[idx]).read_u32() == 0

        for idx in (4, 5):  # OnlineCheck, MemberIsValid
            assert BinaryReader(blobs[idx]).read_bool() is True

        for idx in (6, 7, 8, 10, 13, 14, 15, 16):  # InGameMsg, Ach, Store, 64, 68, 80, 10663, Unknown
            assert blobs[idx] == b""

        # Subsequent sync preserves member_id
        sync_req_2 = _build_client_sync_request(
            member_id=member_id, subsyncs=[(SUBSYNC_GET_TIME, 3, 0, b"")]
        )
        sync_resp_2 = client.post("/CC_Sync.php", content=sync_req_2)
        assert sync_resp_2.status_code == 200
        r2 = BinaryReader(double_unbox(sync_resp_2.content))
        assert r2.read_u32() == 1
        assert r2.read_u32() == 34573
        assert r2.read_u32() == member_id

        # Malformed Cloudcell body returns 400
        assert client.post("/CC_Sync.php", content=b"not-a-blob").status_code == 400

        # 7. Admin inspection, runtime config toggle, CA cert & iOS profile
        status = client.get("/admin/status").json()
        assert status["status"] == "ok"
        assert status["manifest_version"] == 400
        assert status["storage"]["synergy_devices"] == 1
        assert status["storage"]["cloudcell_members"] == 1

        reqs = client.get("/admin/requests", params={"limit": 50}).json()["requests"]
        paths = {item["path"] for item in reqs}
        assert "/director/api/iphone/getDirectionByBundle" in paths
        assert "/CC_Sync.php" in paths

        assert client.post("/admin/config", json={"app_upgrade_mode": 2}).status_code == 200
        r_upd = client.get("/director/api/iphone/getDirectionByBundle")
        assert r_upd.json()["appUpgrade"] == 2

        ca_resp = client.get("/ca.crt")
        assert ca_resp.status_code == 200
        ca_cert = x509.load_der_x509_certificate(ca_resp.content)
        assert ca_cert.extensions.get_extension_for_class(x509.BasicConstraints).value.ca is True

        prof_resp = client.get("/profile.mobileconfig")
        assert prof_resp.status_code == 200
        plist = plistlib.loads(prof_resp.content)
        assert plist["PayloadType"] == "Configuration"
        assert plist["PayloadContent"][0]["PayloadType"] == "com.apple.security.root"
        assert plist["PayloadContent"][0]["PayloadContent"] == ca_resp.content

        # 8. Draper ad server is intercepted on root and subpaths (GET & POST)
        for method, path in (
            ("GET", "/"),
            ("POST", "/"),
            ("GET", "/v1/campaigns"),
            ("POST", "/v1/campaigns"),
        ):
            r_draper = client.request(method, path, headers={"Host": "draper.popcap.com"})
            assert r_draper.status_code == 200
            assert r_draper.json() == {"ads": [], "campaigns": []}


def test_single_host_mode_rewrites_server_data(tmp_path: Path) -> None:
    cfg = make_settings(
        tmp_path,
        routing_mode="single_host",
        public_base_url="http://192.168.1.50:8080/",
    )
    with TestClient(create_app(cfg)) as client:
        r = client.get("/director/api/iphone/getDirectionByBundle")
        assert r.status_code == 200
        sd = {item["key"]: item["value"] for item in r.json()["serverData"]}
        assert sd["synergy.director"] == "http://192.168.1.50:8080"
        assert sd["synergy.user"] == "http://192.168.1.50:8080"
        assert sd["akamai.url"] == "http://192.168.1.50:8080/skumasset/gameasset/"
        assert sd["eadp.friends.host"] == "192.168.1.50:8080"


def test_multi_device_synergy_and_cloudcell_isolation(tmp_path: Path) -> None:
    cfg = make_settings(tmp_path, routing_mode="multi_domain")
    with TestClient(create_app(cfg)) as client:
        # Two identical hardware models on different LAN IPs get distinct hwIds
        r_a1 = client.get(
            "/director/api/iphone/getDirectionByBundle",
            params={"deviceString": "iPad3,4", "bundleId": "com.ea.sims3deluxe.ipad.inc"},
            headers={"X-Forwarded-For": "192.168.1.50"},
        )
        r_b1 = client.get(
            "/director/api/iphone/getDirectionByBundle",
            params={"deviceString": "iPad3,4", "bundleId": "com.ea.sims3deluxe.ipad.inc"},
            headers={"X-Forwarded-For": "192.168.1.51"},
        )
        assert r_a1.status_code == 200 and r_b1.status_code == 200
        hw_a = r_a1.json()["hwId"]
        hw_b = r_b1.json()["hwId"]
        assert hw_a != hw_b

        # Returning with hwId preserves exact same hwId and does not churn rows in SQLite
        r_a2 = client.get(
            "/director/api/iphone/getDirectionByBundle",
            params={"deviceString": "iPad3,4", "hwId": str(hw_a)},
            headers={"X-Forwarded-For": "192.168.1.50"},
        )
        assert r_a2.json()["hwId"] == hw_a
        assert client.get("/admin/status").json()["storage"]["synergy_devices"] == 2

        # Cloudcell assigns distinct member_ids to each device simultaneously
        req_a = _build_client_sync_request(
            member_id=0xFFFFFFFF,
            subsyncs=[(SUBSYNC_GET_TIME, 3, 0, b"")],
            client_strings=["com.ea.sims3deluxe.ipad.inc", "AA:BB", "IDFV-A", "iOS", "iPad3,4", "8.4.1", ""],
        )
        req_b = _build_client_sync_request(
            member_id=0xFFFFFFFF,
            subsyncs=[(SUBSYNC_GET_TIME, 3, 0, b"")],
            client_strings=["com.ea.sims3deluxe.ipad.inc", "CC:DD", "IDFV-B", "iOS", "iPhone2,1", "6.1.6", ""],
        )
        resp_a = BinaryReader(double_unbox(client.post("/CC_Sync.php", content=req_a).content))
        resp_b = BinaryReader(double_unbox(client.post("/CC_Sync.php", content=req_b).content))
        assert resp_a.read_u32() == 1 and resp_a.read_u32() == 34573
        mid_a = resp_a.read_u32()
        assert resp_b.read_u32() == 1 and resp_b.read_u32() == 34573
        mid_b = resp_b.read_u32()
        assert mid_a == 100001
        assert mid_b == 100002
