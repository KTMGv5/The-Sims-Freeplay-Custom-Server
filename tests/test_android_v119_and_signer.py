"""Tests for v119.0.286149 Cloud Save isolation, direct-host URLs, CDN routes, smali, & APK v1/v2 signer."""

from __future__ import annotations

import base64
import hashlib
import subprocess
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from sfp_server.app import create_app
from sfp_server.cloudcell.blob import BinaryReader, BinaryWriter, double_box, double_unbox
from sfp_server.cloudcell.sync import (
    SUBSYNC_BULK_REQUEST,
    SUBSYNC_GET_DOWNLOAD_URLS,
    SUBSYNC_GET_UPLOAD_URL,
)
from tools.apk_signer import (
    ensure_signing_keypair,
    sign_apk_v1_v2,
    verify_apk_v2_signature,
)
from tests.conftest import cc_sync, make_settings

_ANDROID_DEVICE = ["com.ea.games.simsfreeplay_na", "AA", "ID-AND", "Android", "Pixel", "14", ""]


def test_cloud_save_version_isolation_and_direct_host_urls(tmp_path: Path) -> None:
    cfg = make_settings(tmp_path, routing_mode="multi_domain")

    with TestClient(create_app(cfg)) as client:
        # Register a private account so Android & iOS share the same Cloudcell member_id
        r_reg = client.post(
            "/private/register",
            json={"username": "playerone", "password": "secret-password-123"},
        )
        assert r_reg.status_code == 200
        gc_id = r_reg.json()["account"]["gc_player_id"]  # "G:sfp_1"

        # 1. Legacy v5.26.1 (ver=1665) over multi_domain Host -> uses "ios" slot & cdn.skum.eamobile.com
        req_up = BinaryWriter()
        req_up.write_string("AAAA")
        req_up.write_string("U0JJTg==")
        mid_ios, [up_ios] = cc_sync(
            client,
            client_strings=_ANDROID_DEVICE,
            member_id=0xFFFFFFFF,
            game_version=1665,
            subsyncs=[(SUBSYNC_GET_UPLOAD_URL, 1, 0, req_up.to_bytes())],
            auth_records=[(1, [gc_id, "", "", ""])],
            headers={"Host": "0036-connect.cloudcell.com"},
        )
        url_ios = BinaryReader(up_ios).read_string()
        assert url_ios == f"http://cdn.skum.eamobile.com/cloudsave/upload/{mid_ios}/ios"
        assert client.put(
            f"/cloudsave/upload/{mid_ios}/ios",
            content=b"SAVE_V5261_TOWN",
        ).status_code == 200

        # 2. Modern v119 (ver=11900) connecting directly via LAN IP Host -> uses "v119" slot & LAN Host
        mid_119, [up_119] = cc_sync(
            client,
            client_strings=_ANDROID_DEVICE,
            member_id=0xFFFFFFFF,
            game_version=11900,
            subsyncs=[(SUBSYNC_GET_UPLOAD_URL, 1, 0, req_up.to_bytes())],
            auth_records=[(2, [gc_id.removeprefix("G:"), "", "", ""])],
            headers={"Host": "198.51.100.42:8080"},
        )
        assert mid_119 == mid_ios  # same player account
        url_119 = BinaryReader(up_119).read_string()
        assert url_119 == f"http://198.51.100.42:8080/cloudsave/upload/{mid_119}/v119"
        assert client.put(
            f"/cloudsave/upload/{mid_119}/v119",
            content=b"SAVE_V119_TOWN",
        ).status_code == 200

        # 3. Downloading from v5.26.1 NEVER sees the v119 save, and v119 sees its own v119 save
        req_dl = BinaryWriter()
        req_dl.write_u32(0)
        _, [dl_ios] = cc_sync(
            client,
            client_strings=_ANDROID_DEVICE,
            member_id=mid_ios,
            game_version=1665,
            subsyncs=[(SUBSYNC_GET_DOWNLOAD_URLS, 1, 0, req_dl.to_bytes())],
            headers={"Host": "0036-connect.cloudcell.com"},
        )
        r_ios = BinaryReader(dl_ios)
        assert r_ios.read_u32() == 4
        ios_pairs = [(r_ios.read_string(), r_ios.read_string()) for _ in range(4)]
        assert ios_pairs[2][1] == f"http://cdn.skum.eamobile.com/cloudsave/download/{mid_ios}/ios"

        _, [dl_119] = cc_sync(
            client,
            client_strings=_ANDROID_DEVICE,
            member_id=mid_119,
            game_version=11900,
            subsyncs=[(SUBSYNC_GET_DOWNLOAD_URLS, 1, 0, req_dl.to_bytes())],
            headers={"Host": "198.51.100.42:8080"},
        )
        r_119 = BinaryReader(dl_119)
        assert r_119.read_u32() == 4
        v119_pairs = [(r_119.read_string(), r_119.read_string()) for _ in range(4)]
        assert v119_pairs[2][1] == f"http://198.51.100.42:8080/cloudsave/download/{mid_119}/v119"

        # Verify BulkRequest friend lookup works with GooglePlay lookup class too
        sub_req = BinaryWriter()
        sub_req.write_string("SFP_LookUpFriendsByGooglePlusId_Class")
        sub_req.write_u32(1)
        sub_req.write_string(gc_id)
        sub_bytes = sub_req.to_bytes()
        bulk = BinaryWriter()
        bulk.write_u32(1)
        bulk.write_u32(len(sub_bytes))
        bulk.write_bytes(sub_bytes)
        _, [bulk_resp] = cc_sync(
            client,
            client_strings=_ANDROID_DEVICE,
            member_id=mid_119,
            game_version=11900,
            subsyncs=[(SUBSYNC_BULK_REQUEST, 1, 0, bulk.to_bytes())],
        )
        br = BinaryReader(bulk_resp)
        assert br.read_u32() == 0
        assert br.read_u32() == 0
        blob = br.read_sub_blob()
        assert int.from_bytes(blob, "little") == mid_119


def test_sfp_live_cdn_routes_and_glu_stub(tmp_path: Path) -> None:
    cfg = make_settings(tmp_path, routing_mode="multi_domain")
    cfg.ensure_dirs()
    live_file = cfg.assets_dir / "sfp-live" / "updates" / "datapush_manifest.sb"
    live_file.parent.mkdir(parents=True, exist_ok=True)
    live_file.write_bytes(b"SBIN\x04\x00\x00\x00testpayload")

    with TestClient(create_app(cfg)) as client:
        assert client.get("/sfp/live/updates/missing.sb").status_code == 404
        r = client.get("/sfp/live/updates/datapush_manifest.sb", headers={"Range": "bytes=0-7"})
        assert r.status_code == 206
        assert r.content == b"SBIN\x04\x00\x00\x00"

        r_glu = client.post("/v1/ping", headers={"Host": "prd1.gevs.glulive.com"})
        assert r_glu.status_code == 200
        assert r_glu.json() == {}

        # Missing APK cleanly returns 404 until patched APK exists
        assert client.get("/android/sfp-private.apk").status_code == 404


def test_android_smali_assembles_and_apk_signer_roundtrip(tmp_path: Path) -> None:
    repo_root = Path(__file__).resolve().parent.parent
    smali_dir = repo_root / "android-tweak" / "smali"
    out_dex = tmp_path / "classes_test.dex"
    proc = subprocess.run(
        ["smali", "assemble", str(smali_dir), "-o", str(out_dex)],
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, f"smali assemble failed:\n{proc.stderr}"
    assert out_dex.stat().st_size > 1000

    in_apk = tmp_path / "unsigned.apk"
    out_apk = tmp_path / "signed.apk"
    with zipfile.ZipFile(in_apk, "w") as zf:
        zf.writestr("AndroidManifest.xml", b"manifest-xml", compress_type=zipfile.ZIP_DEFLATED)
        zf.writestr("classes.dex", out_dex.read_bytes(), compress_type=zipfile.ZIP_DEFLATED)
        zf.writestr("resources.arsc", b"ARSC1234", compress_type=zipfile.ZIP_STORED)
        zf.writestr("lib/arm64-v8a/libapprunner.so", b"\x7fELF" + b"\x00" * 64, compress_type=zipfile.ZIP_STORED)

    key, cert = ensure_signing_keypair(tmp_path / "certs")
    sign_apk_v1_v2(in_apk, out_apk, key, cert)
    assert verify_apk_v2_signature(out_apk)

    raw = out_apk.read_bytes()
    with zipfile.ZipFile(out_apk, "r") as zf:
        assert "META-INF/CERT.RSA" in zf.namelist()
        for zi in zf.infolist():
            if zi.compress_type == zipfile.ZIP_STORED:
                nl = int.from_bytes(raw[zi.header_offset + 26 : zi.header_offset + 28], "little")
                xl = int.from_bytes(raw[zi.header_offset + 28 : zi.header_offset + 30], "little")
                data_off = zi.header_offset + 30 + nl + xl
                if zi.filename.endswith(".so"):
                    assert data_off % 4096 == 0
                elif zi.filename == "resources.arsc":
                    assert data_off % 4 == 0


def test_patch_network_security_enables_cleartext_in_manifest(tmp_path: Path) -> None:
    from tools.patch_android_apk import _patch_network_security

    stage_dir = tmp_path / "apk_stage"
    smali_cc = stage_dir / "smali" / "com" / "firemonkeys" / "cloudcellapi"
    smali_im = stage_dir / "smali" / "com" / "ea" / "ironmonkey"
    smali_cc.mkdir(parents=True)
    smali_im.mkdir(parents=True)

    dummy_tm = (
        ".class public Lcom/example/TM;\n"
        ".super Ljava/lang/Object;\n"
        ".method public checkServerTrusted([Ljava/security/cert/X509Certificate;Ljava/lang/String;)V\n"
        "    .locals 1\n"
        "    new-instance v0, Ljava/security/cert/CertificateException;\n"
        "    throw v0\n"
        ".end method\n"
    )
    (smali_cc / "CloudcellTrustManager.smali").write_text(dummy_tm, encoding="utf-8")
    (smali_im / "BasicTrustManager.smali").write_text(dummy_tm, encoding="utf-8")

    manifest = stage_dir / "AndroidManifest.xml"
    manifest.write_text(
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<manifest package="com.ea.games.simsfreeplay_na" xmlns:android="http://schemas.android.com/apk/res/android">\n'
        '    <application\n'
        '        android:name="com.ea.games.simsfreeplay.SimsFreeApplication"\n'
        '        android:usesCleartextTraffic="false">\n'
        '    </application>\n'
        '</manifest>\n',
        encoding="utf-8",
    )

    _patch_network_security(stage_dir)

    patched = manifest.read_text(encoding="utf-8")
    assert 'android:usesCleartextTraffic="true"' in patched
    assert 'android:usesCleartextTraffic="false"' not in patched
    assert 'android:networkSecurityConfig="@xml/network_security_config"' in patched
    assert 'android.permission.ACCESS_LOCAL_NETWORK' in patched
    assert (stage_dir / "res" / "xml" / "network_security_config.xml").is_file()


def test_cloudcell_proto40_and_android_synergy_endpoints(tmp_path: Path) -> None:
    cfg = make_settings(tmp_path, routing_mode="multi_domain")

    with TestClient(create_app(cfg)) as client:
        assert client.head("/cc_status").status_code == 200
        assert client.get("/cc_status").text == "OK"

        # Register private account to test sfp_ auth linking under proto 40
        r_reg = client.post(
            "/private/register",
            json={"username": "androiduser", "password": "secret-password-123"},
        )
        assert r_reg.status_code == 200
        gc_id = r_reg.json()["account"]["gc_player_id"]  # "G:sfp_1"

        # Build protocol_version=40 CC_Sync request with SubSyncGetTime (10503)
        w = BinaryWriter()
        w.write_u32(40)
        w.write_u32(36)
        w.write_u32(2190)
        w.write_u32(0)
        w.write_string("com.ea.games.simsfreeplay_na")
        w.write_u32(2)
        w.write_u32(1)
        w.write_string("android-id-1234")
        w.write_u32(3)
        w.write_string("00000000-0000-0000-0000-000000000001")
        w.write_string("Android")
        # 2 two-field auth records
        w.write_u32(2)
        w.write_u32(5)
        w.write_string(gc_id)
        w.write_string("androiduser")
        w.write_u32(3)
        w.write_string("")
        w.write_string("")
        w.write_string("")  # ea_token
        # SubSyncGetTime (10503), ver=3, flag=0, payload=4 zero bytes
        w.write_u32(10503)
        w.write_u32(3)
        w.write_u32(0)
        w.write_sub_blob(b"\x00\x00\x00\x00")
        # TELEMETRY_68 (68), ver=0, flag=0, payload=dummy bytes
        w.write_u32(68)
        w.write_u32(0)
        w.write_u32(0)
        w.write_sub_blob(b"\x01\x00\x00\x00")

        sync_resp = client.post(
            "/CC_Sync.php",
            content=double_box(w.to_bytes(), xor_seed=0x21),
            headers={"Host": "198.51.100.42:8080"},
        )
        assert sync_resp.status_code == 200
        sr = BinaryReader(double_unbox(sync_resp.content))
        assert sr.read_u32() == 1
        _cfg_ver = sr.read_u32()
        assigned_mid = sr.read_u64()
        assert assigned_mid >= 100001
        assert sr.read_u64() == 0
        assert sr.read_u32() == 0
        assert sr.read_bool() is False
        time_blob = sr.read_sub_blob()
        tr = BinaryReader(time_blob)
        assert tr.read_u32() == 0
        assert tr.read_u32() > 1_600_000_000
        telem_blob = sr.read_sub_blob()
        assert BinaryReader(telem_blob).read_u32() == 1
        assert sr.read_u32() == 0  # disabled_subsyncs count
        assert sr.eof()

        # Also verify non-empty ea_token in proto 40 request parses cleanly
        w2 = BinaryWriter()
        w2.write_u32(40)
        w2.write_u32(36)
        w2.write_u32(2190)
        w2.write_u32(0)
        w2.write_string("com.ea.games.simsfreeplay_na")
        w2.write_u32(0)
        w2.write_string("Android")
        w2.write_u32(0)
        w2.write_string("ea-jwt-token-xyz")
        w2.write_u32(10503)
        w2.write_u32(3)
        w2.write_u32(0)
        w2.write_sub_blob(b"\x00\x00\x00\x00")
        sync_resp2 = client.post(
            "/CC_Sync.php",
            content=double_box(w2.to_bytes(), xor_seed=0x22),
            headers={"Host": "198.51.100.42:8080"},
        )
        assert sync_resp2.status_code == 200
        sr2 = BinaryReader(double_unbox(sync_resp2.content))
        assert sr2.read_u32() == 1
        sr2.read_u32()
        assert sr2.read_u64() >= 100001
        assert sr2.read_u64() == 0
        assert sr2.read_u32() == 0
        assert sr2.read_bool() is False
        assert len(sr2.read_sub_blob()) == 8
        assert sr2.read_u32() == 0
        assert sr2.eof()

        # Android Synergy / Nimble routes with direct-host serverData
        dir_resp = client.get(
            "/director/api/android/getDirectionByPackage?packageId=com.ea.games.simsfreeplay_na",
            headers={"Host": "198.51.100.42"},
        )
        assert dir_resp.status_code == 200
        dir_json = dir_resp.json()
        assert dir_json["resultCode"] == 0
        smap = {row["key"]: row["value"] for row in dir_json["serverData"]}
        assert smap["synergy.director"] == "http://198.51.100.42"
        assert smap["synergy.user"] == "http://198.51.100.42"

        assert client.get("/user/api/android/getDeviceID").json()["resultCode"] == 0
        assert client.get("/user/api/android/validateDeviceID").json()["resultCode"] == 0
        assert client.get("/user/api/android/getAnonUid").json()["resultCode"] == 0
        assert client.get("/drm/api/core/getNonce").json()["resultCode"] == 0
        assert client.get("/drm/api/core/getPurchasedItems").json()["resultCode"] == 0
        assert client.post("/drm/api/android/verifyAndRecordPurchase", json={}).json()["resultCode"] == 0
        assert client.post("/pns/api/android/registerDevice", json={}).json()["resultCode"] == 0


def test_device_member_binding_cloudsave_bonus_and_v119_mtx_skus(tmp_path: Path) -> None:
    cfg = make_settings(tmp_path, routing_mode="multi_domain", playtime_starter_points=100)
    mtx_sb = cfg.assets_dir / "v119_test" / "cache" / "published" / "data" / "mtx.sb"
    mtx_sb.parent.mkdir(parents=True, exist_ok=True)
    mtx_sb.write_bytes(b"SBIN\x04\x00\x00\x00\x00com.ea.mtx.500099901\x00com.ea.mtx.500099902\x00")

    def _p40_sync(
        client: TestClient,
        *,
        gc_id: str | None = None,
        subsyncs: list[tuple[int, int, int, bytes]],
    ) -> tuple[int, list[bytes]]:
        w = BinaryWriter()
        w.write_u32(40)
        w.write_u32(36)
        w.write_u32(2190)
        w.write_u32(0)
        w.write_string("com.ea.games.simsfreeplay_na")
        w.write_u32(1)
        w.write_u32(1)
        w.write_string("dev-persist-001")
        w.write_string("Android")
        if gc_id:
            w.write_u32(1)
            w.write_u32(6)
            w.write_string("sampleplayer")
            w.write_string(gc_id)
        else:
            w.write_u32(0)
        w.write_string("")
        for sid, ver, flg, pay in subsyncs:
            w.write_u32(sid)
            w.write_u32(ver)
            w.write_u32(flg)
            w.write_sub_blob(pay)
        resp = client.post("/CC_Sync.php", content=double_box(w.to_bytes(), xor_seed=0x23))
        assert resp.status_code == 200
        sr = BinaryReader(double_unbox(resp.content))
        assert sr.read_u32() == 1
        sr.read_u32()
        mid = sr.read_u64()
        sr.read_u64()
        sr.read_u32()
        sr.read_bool()
        blobs = [sr.read_sub_blob() for _ in subsyncs]
        assert sr.read_u32() == 0
        assert sr.eof()
        return mid, blobs

    with TestClient(create_app(cfg)) as client:
        # 1. Dynamic v119 mtx.sb SKU discovery
        cat = client.get("/product/api/core/getAvailableItems")
        assert cat.status_code == 200
        sell_ids = {row["sellId"] for row in cat.json()["productData"]}
        assert "500099901" in sell_ids
        assert "500099902" in sell_ids

        # 2. Anon boot allocates an anon member_id first
        anon_mid, _ = _p40_sync(client, gc_id=None, subsyncs=[(10503, 3, 0, b"\x00\x00\x00\x00")])

        # 3. User registers & signs in; next authenticated sync binds device client_key -> acct member_id
        r_reg = client.post(
            "/private/register",
            json={"username": "sampleplayer", "password": "secret-password-123"},
        )
        assert r_reg.status_code == 200
        acct = r_reg.json()["account"]
        tok = acct["auth_token"]
        acct_mid = int(acct["member_id"])
        assert acct_mid != anon_mid

        linked_mid, _ = _p40_sync(
            client,
            gc_id=acct["gc_player_id"],
            subsyncs=[(10503, 3, 0, b"\x00\x00\x00\x00")],
        )
        assert linked_mid == acct_mid

        # 4. Promote account to dev (regular player gets 403), redeem reward, then send an UNAUTHENTICATED sync
        #    from the same device: must stay on acct_mid AND deliver the queued adhoc gift!
        r_denied = client.post(
            "/private/redeem-reward",
            json={"token": tok, "reward_key": "simoleons_250k"},
        )
        assert r_denied.status_code == 403
        assert client.patch(f"/admin/accounts/{acct['account_id']}", json={"role": "dev"}).status_code == 200

        r_red = client.post(
            "/private/redeem-reward",
            json={"token": tok, "reward_key": "simoleons_250k"},
        )
        assert r_red.status_code == 200 and r_red.json()["ok"] is True

        req_gifts = BinaryWriter()
        req_gifts.write_u32(0)
        mid_after, [gifts_blob] = _p40_sync(
            client,
            gc_id=None,
            subsyncs=[(10480, 1, 0, req_gifts.to_bytes())],
        )
        assert mid_after == acct_mid
        gr = BinaryReader(gifts_blob)
        assert gr.read_u32() == 1  # ok
        assert gr.read_u32() == 1  # 1 pending gift delivered

        # 5. Cloud Save upload bonus awards +25 PT once, then enforces cooldown
        r_up1 = client.put(f"/cloudsave/upload/{acct_mid}/v119", content=b"SAVE_1")
        assert r_up1.status_code == 200
        me1 = client.get(f"/private/me?token={tok}").json()["account"]["playtime_points"]
        assert me1 == 100 - 50 + 25  # 75 PT

        r_up2 = client.put(f"/cloudsave/upload/{acct_mid}/v119", content=b"SAVE_2")
        assert r_up2.status_code == 200
        me2 = client.get(f"/private/me?token={tok}").json()["account"]["playtime_points"]
        assert me2 == 75  # cooldown enforced


def test_android_store_skus_and_offerwall_gift_filter(tmp_path: Path) -> None:
    cfg = make_settings(tmp_path, routing_mode="multi_domain", playtime_starter_points=300)
    mtx_sb = cfg.assets_dir / "v119_gp" / "cache" / "published" / "data" / "mtx.sb"
    mtx_sb.parent.mkdir(parents=True, exist_ok=True)
    mtx_sb.write_bytes(b"SBIN\x04\x00\x00\x00\x00com.ea.mtx.500088801\x00862680\x00862681\x00")

    def _p40_batch(client: TestClient, gc_id: str, subsyncs: list[tuple[int, int, int, bytes]]) -> list[bytes]:
        w = BinaryWriter()
        w.write_u32(40)
        w.write_u32(36)
        w.write_u32(2190)
        w.write_u32(0)
        w.write_string("com.ea.games.simsfreeplay_na")
        w.write_u32(1)
        w.write_u32(1)
        w.write_string("dev-gp-001")
        w.write_string("Android")
        w.write_u32(1)
        w.write_u32(6)
        w.write_string("gpplayer")
        w.write_string(gc_id)
        w.write_string("")
        for sid, ver, flg, pay in subsyncs:
            w.write_u32(sid)
            w.write_u32(ver)
            w.write_u32(flg)
            w.write_sub_blob(pay)
        resp = client.post("/CC_Sync.php", content=double_box(w.to_bytes(), xor_seed=0x24))
        assert resp.status_code == 200
        sr = BinaryReader(double_unbox(resp.content))
        assert sr.read_u32() == 1
        sr.read_u32()
        sr.read_u64()
        sr.read_u64()
        sr.read_u32()
        sr.read_bool()
        blobs = [sr.read_sub_blob() for _ in subsyncs]
        assert sr.read_u32() == 0
        assert sr.eof()
        return blobs

    with TestClient(create_app(cfg)) as client:
        # 1. Both iOS and Android getAvailableItems must include `"free"` boolean;
        #    Android (`?includeOfferType=true`) must also include bare numeric SKUs from mtx.sb.
        ios_cat = client.get("/product/api/core/getAvailableItems").json()["productData"]
        assert all(isinstance(row.get("free"), bool) for row in ios_cat)

        gp_cat = client.get("/product/api/core/getAvailableItems?includeOfferType=true&apiVer=1.0.0").json()[
            "productData"
        ]
        assert all(isinstance(row.get("free"), bool) for row in gp_cat)
        gp_ids = {row["sellId"] for row in gp_cat}
        assert "862680" in gp_ids
        assert "862681" in gp_ids

        # 2. Register account and catalog + purchase bare numeric Android SKU
        reg = client.post(
            "/private/register",
            json={"username": "gpplayer", "password": "secret-password-123"},
        ).json()["account"]
        tok = reg["auth_token"]

        sc = client.post("/private/store/catalog", json={"token": tok, "product_ids": ["862680"]}).json()
        assert sc["ok"] is True
        assert sc["products"][0]["product_id"] == "862680"
        assert sc["products"][0]["points_cost"] > 0

        sp = client.post("/private/store/purchase", json={"token": tok, "product_id": "862680"}).json()
        assert sp["ok"] is True
        assert sp["product_id"] == "862680"

        # 3. Promote to dev, queue a gift_type=1 Playtime reward, then send v119 batch [10480(u32(2) offerwall), 10480(u32(0) general)].
        #    Offerwall must get 0 gifts and NOT steal the pending reward before General runs!
        assert client.patch(f"/admin/accounts/{reg['account_id']}", json={"role": "dev"}).status_code == 200
        red = client.post("/private/redeem-reward", json={"token": tok, "reward_key": "simoleons_250k"}).json()
        assert red["ok"] is True

        offerwall_req = BinaryWriter()
        offerwall_req.write_u32(2)
        general_req = BinaryWriter()
        general_req.write_u32(0)

        blob_offerwall, blob_general = _p40_batch(
            client,
            reg["gc_player_id"],
            [
                (10480, 5610, 0, offerwall_req.to_bytes()),
                (10480, 5610, 0, general_req.to_bytes()),
            ],
        )
        r_offer = BinaryReader(blob_offerwall)
        assert r_offer.read_u32() == 0  # 0 gifts matching Offerwall gift_type=2
        assert r_offer.eof()

        r_gen = BinaryReader(blob_general)
        assert r_gen.read_u32() == 1  # 1 pending Playtime reward preserved for general fetch
        assert r_gen.read_u32() > 0  # gift_id
        assert r_gen.read_u32() == 1  # gift_type
        assert "simoleons:" in r_gen.read_string()

        # 4. v119 SubSync 10769 returns u32(0) empty string vector
        [blob_10769] = _p40_batch(
            client,
            reg["gc_player_id"],
            [(10769, 8000, 0, b"")],
        )
        r_10769 = BinaryReader(blob_10769)
        assert r_10769.read_u32() == 0
        assert r_10769.eof()


def test_android_google_play_login_callback_not_cancelled_and_head_headers(tmp_path: Path) -> None:
    repo_root = Path(__file__).resolve().parent.parent
    client_smali = (repo_root / "android-tweak" / "smali" / "com" / "sfp" / "privateclient" / "SFPPrivateClient.smali").read_text(encoding="utf-8")
    cb_smali = (repo_root / "android-tweak" / "smali" / "com" / "sfp" / "privateclient" / "SFPPrivateClient$7.smali").read_text(encoding="utf-8")

    def _method_body(src: str, header: str) -> str:
        start = src.index(header)
        end = src.index(".end method", start)
        return src[start:end]

    handle_login_body = _method_body(
        client_smali,
        ".method public static handleLogin(Lcom/firemonkeys/cloudcellapi/GooglePlayWorker;JZ)V",
    )
    logged_in_branch = handle_login_body[: handle_login_body.index("\n    :cond_not_logged_in")]
    assert "const/4 v6, 0x0" in logged_in_branch
    assert "const/4 v6, 0x1" not in logged_in_branch

    notify_body = _method_body(client_smali, ".method public static notifyPendingLoginSuccess()V")
    gp_pending_branch = notify_body[: notify_body.index("\n    :cond_chk_acct")]
    assert "const/4 v6, 0x0" in gp_pending_branch
    assert "const/4 v6, 0x1" not in gp_pending_branch

    run_body = _method_body(cb_smali, ".method public run()V")
    mode0_branch = run_body[: run_body.index("\n    :cond_chk1")]
    assert "cmp-long" in mode0_branch
    assert "sSessionChanged:Z" in mode0_branch
    assert "GooglePlayWorker;->c(" in mode0_branch

    cfg = make_settings(tmp_path, routing_mode="multi_domain")
    with TestClient(create_app(cfg)) as client:
        reg = client.post(
            "/private/register",
            json={"username": "headcheck", "password": "secret-password-123"},
        ).json()["account"]
        tok = reg["auth_token"]
        mid = client.get(f"/private/me?token={tok}").json()["account"]["member_id"]

        payload = b"SFP_V119_TEST_SAVE"
        expected_md5_hex = hashlib.md5(payload).hexdigest()
        expected_md5_b64 = base64.b64encode(hashlib.md5(payload).digest()).decode("ascii")
        fake_meta_db = base64.b64encode(b"SBIN\x04TESTMETA").decode("ascii")

        r_up = client.put(
            f"/cloudsave/upload/{mid}/v119",
            content=payload,
            headers={"x-amz-meta-db": fake_meta_db},
        )
        assert r_up.status_code == 200

        r_head_ok = client.head(f"/cloudsave/download/{mid}/v119")
        assert r_head_ok.status_code == 200
        assert r_head_ok.content == b""
        assert r_head_ok.headers["x-amz-meta-db"] == fake_meta_db
        assert r_head_ok.headers["content-length"] == str(len(payload))
        assert r_head_ok.headers["etag"] == f'"{expected_md5_hex}"'
        assert r_head_ok.headers["content-md5"] == expected_md5_b64

        r_head_miss = client.head(f"/cloudsave/download/{mid}/legacy_p0")
        assert r_head_miss.status_code == 404
        assert r_head_miss.content == b""


def test_patch_disable_ads_and_blocked_ad_hosts(tmp_path: Path) -> None:
    from tools.patch_android_apk import _patch_disable_ads

    repo_root = Path(__file__).resolve().parent.parent
    client_smali = (
        repo_root / "android-tweak" / "smali" / "com" / "sfp" / "privateclient" / "SFPPrivateClient.smali"
    ).read_text(encoding="utf-8")
    assert ".method public static isBlockedAdHost(Ljava/lang/String;)Z" in client_smali
    for host in ("doubleclick.net", "googlesyndication.com", "ironsrc.com", "applovin.com", "anzu.io"):
        assert f'const-string v0, "{host}"' in client_smali
    rewrite_start = client_smali.index(".method public static rewriteUrl(Ljava/lang/String;)Ljava/lang/String;")
    rewrite_end = client_smali.index(".end method", rewrite_start)
    rewrite_body = client_smali[rewrite_start:rewrite_end]
    assert "isBlockedAdHost(Ljava/lang/String;)Z" in rewrite_body
    assert "http://127.0.0.1:1/blocked-ad" in rewrite_body

    gluads_dir = tmp_path / "smali_classes5" / "csdk" / "gluads"
    gluads_dir.mkdir(parents=True)
    bridge = gluads_dir / "GluAdsNativeBridge.smali"
    bridge.write_text(
        ".class public Lcsdk/gluads/GluAdsNativeBridge;\n"
        ".method public createGluAds(Ljava/lang/String;Ljava/util/Map;)Lcsdk/gluads/IAdvertising;\n"
        "    .registers 5\n"
        "    const/4 v0, 0x0\n"
        "    return-object v0\n"
        ".end method\n",
        encoding="utf-8",
    )
    factory = gluads_dir / "GluAdsFactory.smali"
    factory.write_text(
        ".class public Lcsdk/gluads/GluAdsFactory;\n"
        ".method public createAdvertising(Ljava/util/concurrent/Callable;Ljava/lang/String;Ljava/util/Map;)Lcsdk/gluads/IAdvertising;\n"
        "    .registers 5\n"
        "    const/4 v0, 0x0\n"
        "    return-object v0\n"
        ".end method\n",
        encoding="utf-8",
    )
    anzu = gluads_dir / "EAAnzu.smali"
    anzu.write_text(
        ".class public Lcsdk/gluads/EAAnzu;\n"
        ".method public static createNativeAdManager(Ljava/util/concurrent/Callable;Ljava/util/Map;Z)Lcsdk/gluads/IAdvertising;\n"
        "    .registers 5\n"
        "    const/4 v0, 0x0\n"
        "    return-object v0\n"
        ".end method\n"
        ".method public static createAnzu(Ljava/util/concurrent/Callable;Ljava/util/Map;Lcsdk/gluads/CustomSettings;ZLcsdk/gluads/PrivacyStatus;Lcsdk/gluads/impl/AdvertisingImpl;)Ljava/util/concurrent/Future;\n"
        "    .registers 8\n"
        "    const/4 v0, 0x0\n"
        "    return-object v0\n"
        ".end method\n"
        ".method public static destroyAnzu()V\n"
        "    .registers 1\n"
        "    return-void\n"
        ".end method\n",
        encoding="utf-8",
    )

    _patch_disable_ads(tmp_path)
    assert "DummyAdvertising;-><init>()V" in bridge.read_text(encoding="utf-8")
    assert "DummyAdvertising;-><init>()V" in factory.read_text(encoding="utf-8")
    anzu_patched = anzu.read_text(encoding="utf-8")
    assert "DummyAdvertising;-><init>()V" in anzu_patched
    assert "GluAdsFactory;->disabledFuture()Ljava/util/concurrent/Future;" in anzu_patched


def test_http_json_initializes_buffered_reader_before_assigning_try_register() -> None:
    """Prevent ART VerifyError (`type Conflict`) on uninitialized BufferedReader in httpJson."""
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
    start = text.index(".method public static httpJson(")
    end = text.index(".end method", start)
    http_json = text[start:end]

    assert "new-instance v9," not in http_json
    assert "new-instance v3, Ljava/io/BufferedReader;" in http_json
    assert "invoke-direct {v3, v4}, Ljava/io/BufferedReader;-><init>(Ljava/io/Reader;)V" in http_json
    assert "move-object v9, v3" in http_json
    assert http_json.index("invoke-direct {v3, v4}, Ljava/io/BufferedReader;-><init>(Ljava/io/Reader;)V") < http_json.index(
        "move-object v9, v3"
    )


def test_build_datapush_manifest_sb_v4_format() -> None:
    """SBIN v4 DataPush manifest writes 32-byte BARG entries with uncompressed prefix and no empty ALGN."""
    from sfp_server.cdn.sbin import (
        SBIN_V4_UNCOMPRESSED_BARG_PREFIX,
        DataPushAssetList,
        build_datapush_manifest_sb,
        parse_sbin_chunks,
    )

    md5_bytes = bytes.fromhex("0123456789abcdef0123456789abcdef")
    raw = build_datapush_manifest_sb(
        [DataPushAssetList(name="datapush_weather.txt", md5=md5_bytes, assets=[])],
        data_push_id=119057,
        sbin_version=4,
    )
    version, chunks = parse_sbin_chunks(raw)
    assert version == 4
    tags = [c.tag for c in chunks]
    assert b"ALGN" not in tags
    barg = next(c for c in chunks if c.tag == b"BARG")
    assert len(barg.payload) == 32
    assert barg.payload[:16] == SBIN_V4_UNCOMPRESSED_BARG_PREFIX
    assert barg.payload[16:32] == md5_bytes


def test_patch_and_rebuild_v119_weather_datapush(tmp_path: Path) -> None:
    """v119 weather DataPush rebuilds manifest_1190 + .bin without clobbering Architect Homes."""
    import json

    from sfp_server.cdn.game_tweaks import patch_v119_weather_overrides_sbin, rebuild_android_v119_weather_datapush
    from sfp_server.cdn.sbin import parse_sbin_chunks

    base_sbins_dir = Path(__file__).resolve().parent.parent / "data" / "base_sbins"
    base_sbin = base_sbins_dir / "v119_weather_overrides.sb"
    if not base_sbin.is_file():
        pytest.skip("data/base_sbins/v119_weather_overrides.sb not present")

    patched_storm = patch_v119_weather_overrides_sbin(base_sbin.read_bytes(), weather="stormy", enabled=True)
    patched_ver, _ = parse_sbin_chunks(patched_storm)
    assert patched_ver == 4
    assert b"WEATHER_STORM" in patched_storm

    assets_dir = tmp_path / "assets"
    live_dir = assets_dir / "sfp-live"
    live_dir.mkdir(parents=True)
    arch_file = live_dir / "architect_homes_round_1190_test"
    arch_file.write_bytes(b"keep-architect")

    first = rebuild_android_v119_weather_datapush(
        assets_dir,
        base_sbins_dir,
        {"enabled": True, "weather": "snow_xmas", "time_of_day": "daynight", "revision": 57},
    )
    assert first["ready"] is True
    assert first["data_push_id"] == 119057
    first_bin = live_dir / first["pack_filename"]
    assert first_bin.is_file()
    assert (live_dir / "manifest_1190").is_file()

    # Switching weather removes stale previous weather .bin and preserves Architect Homes
    second = rebuild_android_v119_weather_datapush(
        assets_dir,
        base_sbins_dir,
        {"enabled": True, "weather": "stormy", "time_of_day": "daynight", "revision": 58},
    )
    assert second["ready"] is True
    assert second["data_push_id"] == 119058
    assert second["pack_filename"] != first["pack_filename"]
    assert not first_bin.exists()
    assert (live_dir / second["pack_filename"]).is_file()
    assert arch_file.read_bytes() == b"keep-architect"
    rep = json.loads((live_dir / ".weather_1190_report.json").read_text(encoding="utf-8"))
    assert rep["weather"] == "stormy"


def test_patch_http_stacks_hooks_download_service(tmp_path: Path) -> None:
    """_patch_http_stacks rewrites DownloadService URLs via SFPPrivateClient.rewriteUrl."""
    from tools.patch_android_apk import _patch_http_stacks

    smali_root = tmp_path / "smali"
    cc = smali_root / "com" / "firemonkeys" / "cloudcellapi" / "HttpThread.smali"
    im = smali_root / "com" / "ea" / "ironmonkey" / "HttpThread.smali"
    nb = smali_root / "com" / "ea" / "nimble" / "NetworkConnection.smali"
    dl = smali_root / "com" / "ea" / "games" / "simsfreeplay" / "DownloadService.smali"
    for p in (cc, im, nb, dl):
        p.parent.mkdir(parents=True, exist_ok=True)

    cc.write_text("    iget-object v7, p0, Lcom/firemonkeys/cloudcellapi/HttpThread;->m_url:Ljava/lang/String;\n", encoding="utf-8")
    im.write_text("    iget-object v7, p0, Lcom/ea/ironmonkey/HttpThread;->m_URL:Ljava/lang/String;\n", encoding="utf-8")
    nb.write_text("    invoke-virtual {v1}, Ljava/net/URL;->openConnection()Ljava/net/URLConnection;\n", encoding="utf-8")
    dl.write_text("    iput-object p2, v0, Lcom/ea/games/simsfreeplay/DownloadService$e;->c:Ljava/lang/String;\n", encoding="utf-8")

    _patch_http_stacks(tmp_path)

    dl_patched = dl.read_text(encoding="utf-8")
    assert "invoke-static {p2}, Lcom/sfp/privateclient/SFPPrivateClient;->rewriteUrl(Ljava/lang/String;)Ljava/lang/String;" in dl_patched
    assert "move-result-object p2" in dl_patched


