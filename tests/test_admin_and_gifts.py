"""End-to-end tests for Admin Dashboard, User Editing, Ad-Hoc Gifts (10480/10481),
In-Game HTML Popups (64), and Cloud Saves (10508/10509 + PUT/GET/Clone)."""

from __future__ import annotations

import base64
import hashlib
from pathlib import Path
from urllib.parse import urlparse

from fastapi.testclient import TestClient

from sfp_server.app import create_app
from sfp_server.cloudcell.blob import BinaryReader, BinaryWriter
from sfp_server.cloudcell.sync import (
    SUBSYNC_ACK_ADHOC_GIFTS,
    SUBSYNC_CLOUDCELL_ID,
    SUBSYNC_FETCH_ADHOC_GIFTS,
    SUBSYNC_FILE_REFRESH,
    SUBSYNC_GET_DOWNLOAD_URLS,
    SUBSYNC_GET_UPLOAD_URL,
    SUBSYNC_IN_GAME_MESSAGE,
)
from tests.conftest import cc_sync, make_settings


def test_admin_ui_users_gifts_and_messages(tmp_path: Path) -> None:
    cfg = make_settings(tmp_path, routing_mode="multi_domain")
    ipad_strings = [
        "com.ea.sims3deluxe.ipad.inc",
        "02:00:00:00:00:01",
        "IDFV-IPAD-4",
        "iOS",
        "iPad3,4",
        "8.4.1",
        "",
    ]
    iphone_strings = [
        "com.ea.sims3deluxe.ipad.inc",
        "02:00:00:00:00:02",
        "IDFV-IPHONE-3GS",
        "iOS",
        "iPhone2,1",
        "6.1.6",
        "",
    ]

    with TestClient(create_app(cfg)) as client:
        # 1. Admin UI page loads cleanly
        ui_resp = client.get("/admin")
        assert ui_resp.status_code == 200
        assert "Sims FreePlay v5.26.1 Private Server" in ui_resp.text

        # 2. Register two devices via Cloudcell
        mid1, _ = cc_sync(
            client,
            member_id=0xFFFFFFFF,
            subsyncs=[(SUBSYNC_FETCH_ADHOC_GIFTS, 5610, 0, b"\x00\x00\x00\x00")],
            client_strings=ipad_strings,
        )
        mid2, _ = cc_sync(
            client,
            member_id=0xFFFFFFFF,
            subsyncs=[(SUBSYNC_FETCH_ADHOC_GIFTS, 5610, 0, b"\x00\x00\x00\x00")],
            client_strings=iphone_strings,
        )
        assert mid1 == 100001 and mid2 == 100002

        # 3. Edit Player #100001 nickname & notes via Admin API
        r_upd = client.patch(
            f"/admin/users/{mid1}",
            json={"display_name": "Alice's iPad 4", "notes": "Main town"},
        )
        assert r_upd.status_code == 200
        assert r_upd.json()["member"]["display_name"] == "Alice's iPad 4"
        assert r_upd.json()["member"]["parsed"]["model"] == "iPad3,4"
        assert r_upd.json()["member"]["parsed"]["os_version"] == "8.4.1"

        users = client.get("/admin/users").json()["members"]
        assert len(users) == 2

        # 4. Queue an Ad-Hoc Gift for Player #100001
        r_gift = client.post(
            f"/admin/users/{mid1}/gifts",
            json={
                "simoleons": 50000,
                "lifepoints": 100,
                "socialpoints": 50,
                "vippoints": 2500,
                "title": "Welcome Gift",
                "message": "Enjoy your starter rewards!",
            },
        )
        assert r_gift.status_code == 200
        gift = r_gift.json()["gift"]
        gift_id = gift["id"]
        assert gift["reward_spec"] == "simoleons:50000,lifepoints:100,socialpoints:50,vippoints:2500"
        assert gift["status"] == "pending"

        # 5. Player #100001 syncs FetchAdHocGifts (10480) -> receives exact binary gift payload
        _, [blob_10480] = cc_sync(
            client,
            member_id=mid1,
            subsyncs=[(SUBSYNC_FETCH_ADHOC_GIFTS, 5610, 0, b"\x00\x00\x00\x00")],
            client_strings=ipad_strings,
        )
        gr = BinaryReader(blob_10480)
        assert gr.read_u32() == 1
        assert gr.read_u32() == gift_id
        assert gr.read_u32() == 1
        assert gr.read_string() == "simoleons:50000,lifepoints:100,socialpoints:50,vippoints:2500"
        assert gr.read_string() == "Welcome Gift"
        assert gr.read_string() == "Enjoy your starter rewards!"
        assert gr.eof()

        # Subsequent 10480 does NOT double-deliver
        _, [blob_empty] = cc_sync(
            client,
            member_id=mid1,
            subsyncs=[(SUBSYNC_FETCH_ADHOC_GIFTS, 5610, 0, b"\x00\x00\x00\x00")],
            client_strings=ipad_strings,
        )
        assert BinaryReader(blob_empty).read_u32() == 0

        # 6. Client sends AckAdHocGifts (10481) -> gift transitions delivered -> claimed
        ack = BinaryWriter()
        ack.write_u32(1)
        ack.write_u32(gift_id)
        ack.write_string("simoleons:50000,lifepoints:100,socialpoints:50,vippoints:2500")
        ack.write_u32(1)  # accepted = true
        cc_sync(
            client,
            member_id=mid1,
            subsyncs=[(SUBSYNC_ACK_ADHOC_GIFTS, 1, 0, ack.to_bytes())],
            client_strings=ipad_strings,
        )
        gifts_after = client.get("/admin/gifts", params={"member_id": mid1}).json()["gifts"]
        assert gifts_after[0]["status"] == "claimed"

        # 7. Broadcast gift hits both members
        r_bcast = client.post(
            "/admin/gifts/broadcast",
            json={"rainbowcakes": 5, "title": "Party", "message": "Free cakes!"},
        )
        assert r_bcast.status_code == 200
        assert r_bcast.json()["count"] == 2

        # 8. Legacy SubSync 64 HTML WebView popup is disabled (returns b"");
        # announcements deliver natively via /private/me and /private/heartbeat.
        r_msg = client.post(
            "/admin/messages",
            json={"member_id": mid2, "title": "Hello", "html_body": "<h1>Hi 3GS!</h1>"},
        )
        assert r_msg.status_code == 200

        _, [token_blob] = cc_sync(
            client,
            member_id=mid2,
            subsyncs=[(SUBSYNC_CLOUDCELL_ID, 5557, 0, b"")],
            client_strings=iphone_strings,
        )
        assert token_blob == b""

        _, [msg_blob] = cc_sync(
            client,
            member_id=mid2,
            subsyncs=[(SUBSYNC_IN_GAME_MESSAGE, 969, 0, b"")],
            client_strings=iphone_strings,
        )
        assert msg_blob == b""

        reg = client.post(
            "/private/register",
            json={"username": "p3gs", "password": "secret123", "member_id": mid2},
        ).json()
        tok = reg["account"]["auth_token"]
        me = client.get("/private/me", params={"token": tok}).json()
        assert me["announcement"]["title"] == "Hello"
        assert me["announcement"]["body"] == "Hi 3GS!"
        me2 = client.get("/private/me", params={"token": tok}).json()
        assert "announcement" not in me2


def test_cloud_save_upload_download_and_clone_between_devices(tmp_path: Path) -> None:
    cfg = make_settings(tmp_path, routing_mode="multi_domain")
    dev1 = ["com.ea.sims3deluxe.ipad.inc", "AA", "ID1", "iOS", "iPad3,4", "8.4.1", ""]
    dev2 = ["com.ea.sims3deluxe.ipad.inc", "BB", "ID2", "iOS", "iPhone2,1", "6.1.6", ""]

    with TestClient(create_app(cfg)) as client:
        mid1, _ = cc_sync(client, member_id=0xFFFFFFFF, subsyncs=[], client_strings=dev1)
        mid2, _ = cc_sync(client, member_id=0xFFFFFFFF, subsyncs=[], client_strings=dev2)

        # 1. Request upload URL via SubSync 10509 (client sends Base64 MD5 + meta_db)
        save_payload = b"SIMS-FREEPLAY-SAVE-PAYLOAD-TEST-DATA" * 64
        expected_md5 = hashlib.md5(save_payload).hexdigest()
        expected_md5_b64 = base64.b64encode(hashlib.md5(save_payload).digest()).decode("ascii")

        req_up = BinaryWriter()
        req_up.write_string(expected_md5_b64)
        req_up.write_string("U0JJTg==")
        _, [up_blob] = cc_sync(
            client,
            member_id=mid1,
            subsyncs=[(SUBSYNC_GET_UPLOAD_URL, 1, 0, req_up.to_bytes())],
            client_strings=dev1,
        )
        upload_url = BinaryReader(up_blob).read_string()
        assert upload_url == f"http://cdn.skum.eamobile.com/cloudsave/upload/{mid1}/ios"

        # 2. Client PUTs save payload with S3 metadata headers
        up_path = urlparse(upload_url).path
        r_put = client.put(
            up_path,
            content=save_payload,
            headers={
                "x-amz-meta-device-name": "Alice iPad 4",
                "x-amz-meta-savegame-version-number": "5261",
                "x-amz-meta-uploaded": "1482000000",
            },
        )
        assert r_put.status_code == 200
        assert r_put.headers["etag"] == f'"{expected_md5}"'

        # 3. Request download URLs via SubSync 10508 -> always 4 platform (head_url, get_url) pairs;
        # index 2 is the unified cross-platform save slot, indices 0/1/3 return 404 (empty).
        req_dl = BinaryWriter()
        req_dl.write_u32(0)  # self
        _, [dl_blob] = cc_sync(
            client,
            member_id=mid1,
            subsyncs=[(SUBSYNC_GET_DOWNLOAD_URLS, 1, 0, req_dl.to_bytes())],
            client_strings=dev1,
        )
        dr = BinaryReader(dl_blob)
        assert dr.read_u32() == 4
        pairs = [(dr.read_string(), dr.read_string()) for _ in range(4)]
        assert dr.eof()
        head_url, download_url = pairs[2]
        assert head_url == f"http://cdn.skum.eamobile.com/cloudsave/download/{mid1}/ios"
        assert download_url == head_url
        assert client.head(urlparse(pairs[0][0]).path).status_code == 404
        assert client.head(urlparse(pairs[1][0]).path).status_code == 404

        # 4. Client HEAD + GET save payload and metadata headers
        dl_path = urlparse(download_url).path
        r_head = client.head(dl_path)
        assert r_head.status_code == 200
        assert r_head.headers["x-amz-meta-device-name"] == "Alice iPad 4"
        assert r_head.headers["x-amz-meta-savegame-version-number"] == "5261"
        assert r_head.headers["x-amz-meta-content-md5"] == expected_md5_b64

        r_get = client.get(dl_path)
        assert r_get.status_code == 200
        assert r_get.content == save_payload

        # 5. Admin clones save from Device 1 (#100001) to Device 2 (#100002)
        saves = client.get("/admin/saves").json()["saves"]
        assert len(saves) == 1
        save_id = saves[0]["id"]

        r_clone = client.post(
            f"/admin/saves/{save_id}/clone",
            json={"target_member_id": mid2},
        )
        assert r_clone.status_code == 200

        # Device 2 now gets its own download URL at platform index 2 via SubSync 10508
        _, [dl_blob_2] = cc_sync(
            client,
            member_id=mid2,
            subsyncs=[(SUBSYNC_GET_DOWNLOAD_URLS, 1, 0, req_dl.to_bytes())],
            client_strings=dev2,
        )
        dr2 = BinaryReader(dl_blob_2)
        assert dr2.read_u32() == 4
        pairs2 = [(dr2.read_string(), dr2.read_string()) for _ in range(4)]
        assert dr2.eof()
        dl_url_2 = pairs2[2][1]
        assert client.get(urlparse(dl_url_2).path).content == save_payload

        # Admin backup download works too
        r_bak = client.get(f"/admin/saves/{save_id}/download")
        assert r_bak.status_code == 200
        assert r_bak.content == save_payload

        # 6. Native v5.26.1 upload with x-amz-meta-db echoes x-amz-meta-db verbatim
        # without injecting a conflicting hex x-amz-meta-content-md5 header
        fake_sbin = base64.b64encode(b"SBIN\x03\x00\x00\x00device-name\x00iPad 4\x00").decode("ascii")
        r_put_db = client.put(
            f"/cloudsave/upload/{mid1}/ios",
            content=save_payload,
            headers={"x-amz-meta-db": fake_sbin},
        )
        assert r_put_db.status_code == 200
        r_head_db = client.head(f"/cloudsave/download/{mid1}/ios")
        assert r_head_db.status_code == 200
        assert r_head_db.headers["x-amz-meta-db"] == fake_sbin
        assert "x-amz-meta-content-md5" not in r_head_db.headers
        assert r_head_db.headers["content-md5"] == expected_md5_b64


def test_in_game_message_skips_subsync_64_and_delivers_natively(tmp_path: Path) -> None:
    cfg = make_settings(tmp_path, routing_mode="multi_domain")
    dev = ["com.ea.sims3deluxe.ipad.inc", "CC", "ID-MSG", "iOS", "iPad3,4", "8.4.1", ""]

    with TestClient(create_app(cfg)) as client:
        mid, _ = cc_sync(client, member_id=0xFFFFFFFF, subsyncs=[], client_strings=dev)
        reg = client.post(
            "/private/register",
            json={"username": "ipaduser", "password": "secret123", "member_id": mid},
        ).json()
        tok = reg["account"]["auth_token"]

        r_queue = client.post(
            "/admin/messages",
            json={"member_id": mid, "title": "Welcome", "body": "Hello\nNeighbor"},
        )
        assert r_queue.status_code == 200

        # Legacy SubSync 64 never pops HTML WebView regardless of batch type.
        _, game_blobs = cc_sync(
            client,
            member_id=mid,
            subsyncs=[
                (SUBSYNC_FILE_REFRESH, 1, 0, b""),
                (SUBSYNC_IN_GAME_MESSAGE, 1, 0, b""),
            ],
            client_strings=dev,
        )
        assert game_blobs[1] == b""

        # Heartbeat delivers the queued native announcement once.
        hb1 = client.post("/private/heartbeat", json={"token": tok, "elapsed_sec": 60}).json()
        assert hb1["ok"] is True
        assert hb1["announcement"]["title"] == "Welcome"
        assert hb1["announcement"]["body"] == "Hello\nNeighbor"

        hb2 = client.post("/private/heartbeat", json={"token": tok, "elapsed_sec": 60}).json()
        assert "announcement" not in hb2
