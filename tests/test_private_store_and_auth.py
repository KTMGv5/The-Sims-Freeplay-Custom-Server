"""End-to-end tests for Private Server Accounts, Playtime Points, Playtime Store,
Cloudcell SubSync 89 receipt verification, and Game Center playerID account roaming."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from sfp_server.app import create_app
from sfp_server.cloudcell.blob import BinaryReader, BinaryWriter, double_box, double_unbox
from sfp_server.cloudcell.sync import (
    SUBSYNC_BULK_REQUEST,
    SUBSYNC_FETCH_ADHOC_GIFTS,
    SUBSYNC_GET_UPLOAD_URL,
    SUBSYNC_STORE_RECEIPT,
)
from sfp_server.config import ServerSettings


def _cc_sync_with_auth(
    client: TestClient,
    *,
    member_id: int,
    auth_records: list[tuple[int, list[str]]],
    subsyncs: list[tuple[int, int, int, bytes]],
    client_strings: list[str],
) -> tuple[int, list[bytes]]:
    w = BinaryWriter()
    w.write_u32(31)
    w.write_u32(36)
    w.write_u32(1665)
    w.write_u32(1)
    for s in client_strings:
        w.write_string(s)
    w.write_u32(0)
    w.write_u32(len(auth_records))
    for atype, fields in auth_records:
        w.write_u32(atype)
        for f in fields:
            w.write_string(f)
    w.write_u32(member_id)
    for sid, ver, flag, payload in subsyncs:
        w.write_u32(sid)
        w.write_u32(ver)
        w.write_u32(flag)
        w.write_sub_blob(payload)

    resp = client.post("/CC_Sync.php", content=double_box(w.to_bytes(), xor_seed=0x33))
    assert resp.status_code == 200
    r = BinaryReader(double_unbox(resp.content))
    assert r.read_u32() == 1
    _cfg = r.read_u32()
    out_mid = r.read_u32()
    _b1 = r.read_bool()
    _b2 = r.read_bool()
    blobs = [r.read_sub_blob() for _ in subsyncs]
    assert r.read_u32() == 0
    assert r.eof()
    return out_mid, blobs


def test_private_accounts_playtime_store_and_subsync_89(tmp_path: Path) -> None:
    cfg = ServerSettings(
        data_dir=tmp_path / "data",
        assets_dir=tmp_path / "assets",
        certs_dir=tmp_path / "certs",
        routing_mode="multi_domain",
        playtime_points_per_minute=10,
        playtime_points_per_usd=50,
        playtime_starter_points=250,
    )

    with TestClient(create_app(cfg)) as client:
        # 1. Register two private accounts (simulating two players / devices)
        r1 = client.post(
            "/private/register",
            json={"username": "AliceMain", "password": "secret123", "display_name": "Alice's Town"},
        ).json()
        assert r1["ok"] is True
        acct1 = r1["account"]
        tok1 = acct1["auth_token"]
        gc1 = acct1["gc_player_id"]
        assert gc1.startswith("G:sfp_")
        assert acct1["playtime_points"] == 250

        r2 = client.post(
            "/private/register",
            json={"username": "Guest3GS", "password": "secret456", "display_name": "3GS Neighbor"},
        ).json()
        assert r2["ok"] is True
        gc2 = r2["account"]["gc_player_id"]

        # Duplicate username rejected cleanly
        r_dup = client.post(
            "/private/register",
            json={"username": "alicemain", "password": "otherpassword"},
        ).json()
        assert r_dup["ok"] is False

        # Login verifies password
        assert client.post("/private/login", json={"username": "AliceMain", "password": "wrong"}).json()["ok"] is False
        r_login = client.post("/private/login", json={"username": "alicemain", "password": "secret123"}).json()
        assert r_login["ok"] is True
        assert r_login["account"]["gc_player_id"] == gc1

        # 2. Friends list for Party Boat includes the other private account
        fr = client.get("/private/friends", params={"token": tok1}).json()
        assert fr["ok"] is True
        assert [f["gc_player_id"] for f in fr["friends"]] == [gc2]

        # 3. Playtime heartbeat credits seconds & Playtime Points
        hb = client.post("/private/heartbeat", json={"token": tok1, "elapsed_sec": 60}).json()
        assert hb["ok"] is True
        assert hb["earned_seconds"] == 60
        assert hb["earned_points"] == 10
        assert hb["playtime_points"] == 260

        # 4. Store catalog returns Playtime Point pricing for requested SKUs
        cat = client.post(
            "/private/store/catalog",
            json={
                "token": tok1,
                "product_ids": ["com.ea.mtx.844998", "com.ea.mtx.845009"],
            },
        ).json()
        assert cat["ok"] is True
        assert cat["currency"] == "PT"
        assert cat["balance"] == 260
        by_sku = {p["product_id"]: p for p in cat["products"]}
        assert by_sku["com.ea.mtx.844998"]["points_cost"] == 250  # $4.99 * 50 -> 250 PT
        assert by_sku["com.ea.mtx.845009"]["points_cost"] == 5000  # $99.99 * 50 -> 5000 PT

        # 5. Attempting to buy 5000 PT item with 260 PT returns insufficient_points
        fail_buy = client.post(
            "/private/store/purchase",
            json={"token": tok1, "product_id": "com.ea.mtx.845009"},
        ).json()
        assert fail_buy["ok"] is False
        assert fail_buy["error"] == "insufficient_points"
        assert fail_buy["required"] == 5000
        assert fail_buy["balance"] == 260

        # 6. Buying 250 PT Simoleons Pack 1 succeeds and issues private receipt token
        ok_buy = client.post(
            "/private/store/purchase",
            json={"token": tok1, "product_id": "com.ea.mtx.844998"},
        ).json()
        assert ok_buy["ok"] is True
        assert ok_buy["cost"] == 250
        assert ok_buy["balance"] == 10
        tx_id = ok_buy["tx_id"]
        receipt_b64 = ok_buy["receipt_b64"]

        # 7. Cloudcell SubSync 89 (ConfirmReceiptWithCloudcell) verifies our private receipt!
        req89 = BinaryWriter()
        req89.write_u32(1)  # Apple store
        req89.write_string("com.ea.mtx.844998")
        req89.write_string(f"sfp-tx-{tx_id}")
        req89.write_string(receipt_b64)
        req89.write_u32(0)
        req89.write_u32(0)

        ipad_strings = ["com.ea.sims3deluxe.ipad.inc", "AA:BB", "IDFV-1", "iOS", "iPad3,4", "8.4.1", ""]
        out_mid, [blob89] = _cc_sync_with_auth(
            client,
            member_id=0xFFFFFFFF,
            auth_records=[(3, [gc1, "Alice's Town", "", ""])],
            subsyncs=[(SUBSYNC_STORE_RECEIPT, 6459, 0, req89.to_bytes())],
            client_strings=ipad_strings,
        )
        assert out_mid == acct1["member_id"]
        rr = BinaryReader(blob89)
        assert rr.read_bool() is False  # conn_fail = False
        assert rr.read_bool() is True   # server_ok = True
        assert rr.read_u32() == tx_id   # non-zero receipt_id -> success=1
        assert rr.read_bool() is True   # valid
        assert rr.read_bool() is False  # sandbox
        assert rr.eof()

        # Forged receipt is cleanly rejected
        forged = BinaryWriter()
        forged.write_u32(1)
        forged.write_string("com.ea.mtx.844998")
        forged.write_string("fake-tx")
        forged.write_string("not-a-valid-receipt")
        forged.write_u32(0)
        forged.write_u32(0)
        _, [blob_bad] = _cc_sync_with_auth(
            client,
            member_id=out_mid,
            auth_records=[(3, [gc1, "Alice's Town", "", ""])],
            subsyncs=[(SUBSYNC_STORE_RECEIPT, 6459, 0, forged.to_bytes())],
            client_strings=ipad_strings,
        )
        br = BinaryReader(blob_bad)
        assert br.read_bool() is False
        assert br.read_bool() is False
        assert br.eof()

        # 8. Second device logging into the SAME Private Account (gc1) maps to the SAME member_id!
        iphone_strings = ["com.ea.sims3deluxe.ipad.inc", "CC:DD", "IDFV-2", "iOS", "iPhone2,1", "6.1.6", ""]
        up_req = BinaryWriter()
        up_req.write_string("ios")
        up_req.write_string("savegame.sav")
        roamed_mid, [up_blob] = _cc_sync_with_auth(
            client,
            member_id=0xFFFFFFFF,
            auth_records=[(3, [gc1, "Alice's Town", "", ""])],
            subsyncs=[(SUBSYNC_GET_UPLOAD_URL, 1, 0, up_req.to_bytes())],
            client_strings=iphone_strings,
        )
        assert roamed_mid == acct1["member_id"]
        assert f"/cloudsave/upload/{acct1['member_id']}/ios" in BinaryReader(up_blob).read_string()

        # 9. Admin endpoints for Private Accounts & Playtime Economy
        adj = client.patch(f"/admin/accounts/{acct1['account_id']}", json={"delta_points": 500}).json()
        assert adj["account"]["playtime_points"] == 510

        ov = client.post(
            "/admin/store/overrides",
            json={"product_id": "com.ea.mtx.845009", "points_cost": 0, "title": "Free Mega Pack"},
        ).json()
        assert ov["override"]["points_cost"] == 0

        cat2 = client.post(
            "/private/store/catalog",
            json={"token": tok1, "product_ids": ["com.ea.mtx.845009"]},
        ).json()
        assert cat2["products"][0]["points_cost"] == 0
        assert cat2["products"][0]["price_label"] == "FREE"

        # 10. Tweak artifact download routes
        assert client.get("/tweak/sfp-private.deb").status_code == 404
        cfg.tweak_dir.mkdir(parents=True, exist_ok=True)
        (cfg.tweak_dir / "sfp-private.deb").write_bytes(b"!<arch>\nfake-deb")
        (cfg.tweak_dir / "SFPPrivate.dylib").write_bytes(b"\xce\xfa\xed\xfe")
        (cfg.tweak_dir / "SFPPrivate.plist").write_text("<?xml version='1.0'?><plist/>", encoding="utf-8")

        assert client.get("/tweak/sfp-private.deb").status_code == 200
        assert client.get("/tweak/SFPPrivate.dylib").status_code == 200
        assert client.get("/tweak/SFPPrivate.plist").status_code == 200
        assert client.get("/tweak/not-allowed.bin").status_code == 404
        assert client.get("/admin/status").json()["tweak_deb_ready"] is True

        # 11. Synergy getAvailableItems returns full Playtime Store catalog & DRM verifies receipts
        avail = client.get("/product/api/core/getAvailableItems").json()
        assert avail["resultCode"] == 0
        assert len(avail["productData"]) >= 423
        sample_item = next(it for it in avail["productData"] if it["sellId"] == "844998")
        assert sample_item["title"] == "Simoleons Pack 1"
        assert sample_item["consumable"] is True

        drm_ok = client.post(
            "/drm/api/iphone/verifyAndRecordPurchase",
            json={"receipt": ok_buy["receipt_b64"], "itemSellId": "844998", "transactionId": "1-sfp-tx-1"},
        ).json()
        assert drm_ok["resultCode"] == 0 and drm_ok["verified"] is True

        # iOS 6.1.6 Nimble fallback sends [NSData description] angle-bracketed hex!
        tok_hex = ok_buy["receipt_token"].encode("utf-8").hex()
        ios6_nsdata_desc = "<" + " ".join(tok_hex[i : i + 8] for i in range(0, len(tok_hex), 8)) + ">"
        drm_ios6 = client.post(
            "/drm/api/iphone/verifyAndRecordPurchase",
            json={"receipt": ios6_nsdata_desc, "itemSellId": "844998", "transactionId": "1-sfp-tx-1"},
        ).json()
        assert drm_ios6["resultCode"] == 0 and drm_ios6["verified"] is True

        # Cloudcell SubSync 89 also accepts iOS 6 [NSData description] hex receipts
        req89_ios6 = BinaryWriter()
        req89_ios6.write_u32(1)
        req89_ios6.write_string("com.ea.mtx.844998")
        req89_ios6.write_string(f"sfp-tx-{tx_id}")
        req89_ios6.write_string(ios6_nsdata_desc)
        req89_ios6.write_u32(0)
        req89_ios6.write_u32(0)
        _, [blob89_ios6] = _cc_sync_with_auth(
            client,
            member_id=out_mid,
            auth_records=[(3, [gc1, "Alice's Town", "", ""])],
            subsyncs=[(SUBSYNC_STORE_RECEIPT, 6459, 0, req89_ios6.to_bytes())],
            client_strings=iphone_strings,
        )
        rr6 = BinaryReader(blob89_ios6)
        assert rr6.read_bool() is False and rr6.read_bool() is True and rr6.read_u32() == tx_id

        drm_bad = client.post(
            "/drm/api/iphone/verifyAndRecordPurchase",
            json={"receipt": "ZmFrZS1yZWNlaXB0", "itemSellId": "844998"},
        ).json()
        assert drm_bad["resultCode"] == -1 and drm_bad["verified"] is False

        # 12. Party Boat SubSync 10499 (BulkRequest): exact live iPad leaderboard payload + friend lookup
        live_boat_payload = bytes.fromhex(
            "020000002f0000001f0000005346505f5570646174654c6561646572626f617264537461745f436c617373"
            "ee75000002000000050000002b0000001f0000005346505f476574467269656e64734c6561646572626f61"
            "72645f436c6173730000000088130000"
        )
        boat_mid, [boat_resp] = _cc_sync_with_auth(
            client,
            member_id=acct1["member_id"],
            auth_records=[(3, [gc1, "Alice's Town", "", ""])],
            subsyncs=[(SUBSYNC_BULK_REQUEST, 168, 0, live_boat_payload)],
            client_strings=ipad_strings,
        )
        assert boat_mid == acct1["member_id"]
        br = BinaryReader(boat_resp)
        assert br.read_u32() == 0  # outer_err = 0
        # Sub-response 0: UpdateLeaderboardStat -> empty blob
        assert br.read_u32() == 0
        assert br.read_u32() == 0
        # Sub-response 1: GetFriendsLeaderboard -> count=1, (member_id, 30190, 2, 5)
        assert br.read_u32() == 0
        lb_blob = br.read_bytes(br.read_u32())
        lr = BinaryReader(lb_blob)
        assert lr.read_u32() == 1
        assert lr.read_u32() == acct1["member_id"]
        assert lr.read_u32() == 30190
        assert lr.read_u32() == 2
        assert lr.read_u32() == 5

        # Friend lookup via BulkRequest (SFP_LookUpFriendsByGameCenterId_Class)
        acct2 = r2["account"]
        lu_item = BinaryWriter()
        lu_item.write_string("SFP_LookUpFriendsByGameCenterId_Class")
        lu_item.write_u32(2)
        lu_item.write_string(acct2["gc_player_id"])
        lu_item.write_string("G:unknown")
        lu_bytes = lu_item.to_bytes()
        lu_bulk = BinaryWriter()
        lu_bulk.write_u32(1)
        lu_bulk.write_u32(len(lu_bytes))
        lu_bulk.write_bytes(lu_bytes)
        _, [lu_resp] = _cc_sync_with_auth(
            client,
            member_id=acct1["member_id"],
            auth_records=[(3, [gc1, "Alice's Town", "", ""])],
            subsyncs=[(SUBSYNC_BULK_REQUEST, 168, 0, lu_bulk.to_bytes())],
            client_strings=ipad_strings,
        )
        lur = BinaryReader(lu_resp)
        assert lur.read_u32() == 0
        assert lur.read_u32() == 0
        lu_sub = BinaryReader(lur.read_bytes(lur.read_u32()))
        assert lu_sub.read_u32() == acct2["member_id"]
        assert lu_sub.read_u32() == 0

        # 13. Redeem Playtime Points requires dev/admin role (player gets 403 dev_role_required)
        red_denied = client.post(
            "/private/redeem-reward",
            json={"token": tok1, "reward_key": "mega_pack"},
        )
        assert red_denied.status_code == 403
        assert red_denied.json()["error"] == "dev_role_required"

        # Promote Alice to dev via Admin API, then redeem Instant Simoleons/LP Ad-Hoc Gift
        prom = client.patch(
            f"/admin/accounts/{acct1['account_id']}",
            json={"role": "dev"},
        )
        assert prom.status_code == 200 and prom.json()["account"]["role"] == "dev"

        red = client.post(
            "/private/redeem-reward",
            json={"token": tok1, "reward_key": "mega_pack"},
        ).json()
        assert red["ok"] is True
        assert red["cost"] == 150
        assert red["balance"] == 360  # 510 - 150
        _, [gift_blob] = _cc_sync_with_auth(
            client,
            member_id=acct1["member_id"],
            auth_records=[(3, [gc1, "Alice's Town", "", ""])],
            subsyncs=[(SUBSYNC_FETCH_ADHOC_GIFTS, 1, 0, b"")],
            client_strings=ipad_strings,
        )
        gr = BinaryReader(gift_blob)
        assert gr.read_u32() == 1
        assert gr.read_u32() == red["gift_id"]
        assert gr.read_u32() == 1
        assert gr.read_string() == "simoleons:1000000,lifepoints:500,socialpoints:500"

        # Verify /private/redeem-reward purchase is marked verified, /tweak setup page & /admin/leaderboard work
        purchases = client.get("/admin/store/purchases").json()["purchases"]
        red_row = next(p for p in purchases if p["product_id"] == "sfp.reward.mega_pack")
        assert red_row["status"] == "verified"

        lb = client.get("/admin/leaderboard").json()["entries"]
        assert len(lb) == 1
        assert lb[0]["member_id"] == acct1["member_id"]
        assert lb[0]["town_value"] == 30190
        assert lb[0]["username"] == "AliceMain"

        setup_html = client.get("/tweak")
        assert setup_html.status_code == 200
        assert "/tweak/sfp-private-core.deb" in setup_html.text
        assert "/profile.mobileconfig" in setup_html.text
        assert client.get("/install").status_code == 200

        # 14. Playtime Economy rates persist across server restarts
        pt_upd = client.post(
            "/admin/playtime-config",
            json={"playtime_points_per_minute": 25, "playtime_points_per_usd": 75, "playtime_starter_points": 500},
        ).json()
        assert pt_upd["playtime_points_per_usd"] == 75

        # 15. Linked device re-syncing with member_id=0xFFFFFFFF reattaches to its
        # existing linked Private Account member_id instead of spawning a duplicate row
        resync_mid, _ = _cc_sync_with_auth(
            client,
            member_id=0xFFFFFFFF,
            auth_records=[],
            subsyncs=[],
            client_strings=ipad_strings,
        )
        assert resync_mid == acct1["member_id"]

    # Recreate fresh app against the same data_dir and verify rates persisted from SQLite server_kv
    cfg_restart = ServerSettings(
        data_dir=tmp_path / "data",
        assets_dir=tmp_path / "assets",
        certs_dir=tmp_path / "certs",
        routing_mode="multi_domain",
    )
    with TestClient(create_app(cfg_restart)) as client2:
        st2 = client2.get("/admin/status").json()
        assert st2["playtime_points_per_minute"] == 25
        assert st2["playtime_points_per_usd"] == 75
        assert st2["playtime_starter_points"] == 500
