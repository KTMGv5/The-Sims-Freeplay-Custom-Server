"""Tests for adaptive Classic/Modern UI detection, ES5 script compatibility, and Android VPN support."""

from __future__ import annotations

import base64
import json
import re
from pathlib import Path

from fastapi.testclient import TestClient

from sfp_server.app import create_app
from sfp_server.config import PROJECT_ROOT, ServerSettings
from sfp_server.tls.ca import CertificateAuthority
from sfp_server.ui_compat import UI_HEAD_BOOTSTRAP_SCRIPT, detect_client_profile

_UA_IOS6 = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 6_1_6 like Mac OS X) "
    "AppleWebKit/536.26 (KHTML, like Gecko) Version/6.0 Mobile/10B500 Safari/8536.25"
)
_UA_IOS8 = (
    "Mozilla/5.0 (iPad; CPU OS 8_4_1 like Mac OS X) "
    "AppleWebKit/600.1.4 (KHTML, like Gecko) Version/8.0 Mobile/12H321 Safari/600.1.4"
)
_UA_IOS17 = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_4 like Mac OS X) "
    "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.4 Mobile/15E148 Safari/604.1"
)
_UA_ANDROID5 = (
    "Mozilla/5.0 (Linux; Android 5.1.1; Nexus 7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/49.0.2623.91 Safari/537.36"
)
_UA_ANDROID14 = (
    "Mozilla/5.0 (Linux; Android 14; Pixel 8) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Mobile Safari/537.36"
)
_UA_DESKTOP = (
    "Mozilla/5.0 (X11; Linux x86_64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36"
)


def _make_cfg(tmp_path: Path) -> ServerSettings:
    return ServerSettings(
        data_dir=tmp_path / "data",
        assets_dir=tmp_path / "assets",
        certs_dir=tmp_path / "certs",
    )


def test_detect_client_profile_legacy_and_modern() -> None:
    p6 = detect_client_profile(_UA_IOS6)
    assert p6["platform"] == "ios"
    assert p6["legacy"] is True
    assert p6["html_class"] == "ui-classic plat-ios"

    p8 = detect_client_profile(_UA_IOS8)
    assert p8["platform"] == "ios" and p8["mode"] == "classic"

    p_and5 = detect_client_profile(_UA_ANDROID5)
    assert p_and5["platform"] == "android" and p_and5["mode"] == "classic"

    p_and14 = detect_client_profile(_UA_ANDROID14)
    assert p_and14["platform"] == "android" and p_and14["mode"] == "modern"

    p_ios17 = detect_client_profile(_UA_IOS17)
    assert p_ios17["platform"] == "ios" and p_ios17["mode"] == "modern"

    p_desk = detect_client_profile(_UA_DESKTOP)
    assert p_desk["platform"] == "desktop" and p_desk["mode"] == "modern"

    # Explicit overrides take precedence
    assert detect_client_profile(_UA_DESKTOP, "classic")["mode"] == "classic"
    assert detect_client_profile(_UA_IOS6, "modern")["mode"] == "modern"


def test_ui_pages_serve_es5_and_adaptive_classes(tmp_path: Path) -> None:
    cfg = _make_cfg(tmp_path)
    with TestClient(create_app(cfg)) as client:
        for route in ("/admin", "/vpn", "/tweak"):
            r_old = client.get(route, headers={"User-Agent": _UA_IOS6})
            assert r_old.status_code == 200
            assert 'class="ui-classic plat-ios"' in r_old.text

            r_and = client.get(route, headers={"User-Agent": _UA_ANDROID14})
            assert r_and.status_code == 200
            assert 'class="ui-modern plat-android"' in r_and.text

            r_ov = client.get(route + "?ui=classic", headers={"User-Agent": _UA_ANDROID14})
            assert r_ov.status_code == 200
            assert 'class="ui-classic plat-android"' in r_ov.text


def test_ui_scripts_are_strict_es5() -> None:
    admin_html = (PROJECT_ROOT / "sfp_server" / "admin" / "ui.html").read_text(encoding="utf-8")
    vpn_html = (PROJECT_ROOT / "sfp_server" / "vpn" / "portal.html").read_text(encoding="utf-8")
    sources = [
        ("admin/ui.html", "\n".join(re.findall(r"<script>([\s\S]*?)</script>", admin_html))),
        ("vpn/portal.html", "\n".join(re.findall(r"<script>([\s\S]*?)</script>", vpn_html))),
        ("UI_HEAD_BOOTSTRAP_SCRIPT", UI_HEAD_BOOTSTRAP_SCRIPT),
    ]
    forbidden = [
        (r"\basync\s+function\b", "async function"),
        (r"\bawait\b", "await"),
        (r"=>", "arrow function"),
        (r"\?\?", "nullish coalescing"),
        (r"\bconst\s+", "const declaration"),
        (r"\blet\s+", "let declaration"),
        (r"\bfetch\s*\(", "fetch() call"),
        (r"`", "template literal backtick"),
    ]
    for label, js in sources:
        assert js.strip(), f"Empty script in {label}"
        for pattern, desc in forbidden:
            m = re.search(pattern, js)
            assert m is None, f"{label} contains forbidden ES6+ syntax ({desc}): {m.group(0)!r}"


def test_android_vpn_sswan_guide_and_apk_routes(tmp_path: Path) -> None:
    cfg = _make_cfg(tmp_path)
    with TestClient(create_app(cfg)) as client:
        # Configure VPN host + test user
        upd = client.post(
            "/vpn/api/config",
            json={
                "public_host": "vpn.example.org",
                "lan_ip": "192.168.1.50",
                "dns_primary": "192.168.1.50",
                "psk": "AndroidTestPSK2026",
            },
        )
        assert upd.status_code == 200
        client.post(
            "/vpn/api/users",
            json={"username": "pixel8", "password": "PixelPass99", "label": "Pixel 8"},
        )

        # Public .sswan profile
        ss_pub = client.get("/vpn/android.sswan?user=pixel8")
        assert ss_pub.status_code == 200
        assert "application/vnd.strongswan.profile" in ss_pub.headers["content-type"]
        prof = json.loads(ss_pub.content.decode("utf-8"))
        assert prof["type"] == "ikev2-eap"
        assert prof["remote"]["addr"] == "vpn.example.org"
        assert prof["remote"]["id"] == "vpn.example.org"
        assert prof["local"]["eap_id"] == "pixel8"

        ca = CertificateAuthority(cfg.certs_dir)
        ca.ensure_ca()
        assert base64.b64decode(prof["remote"]["cert"]) == ca.ca_cert_der()

        # LAN .sswan profile
        ss_lan = client.get("/vpn/android.sswan?user=pixel8&use_lan=true")
        assert ss_lan.status_code == 200
        prof_lan = json.loads(ss_lan.content.decode("utf-8"))
        assert prof_lan["remote"]["addr"] == "192.168.1.50"

        # Android copy-paste text guide
        guide = client.get("/vpn/android-guide.txt?user=pixel8")
        assert guide.status_code == 200
        assert "IKEv2/IPSec PSK" in guide.text
        assert "L2TP/IPSec PSK" in guide.text
        assert "AndroidTestPSK2026" in guide.text
        assert "pixel8" in guide.text
        assert "PixelPass99" in guide.text

        # APK download 404 when absent -> 200 when placed + status reflects it + crash count
        assert client.get("/tweak/sfp-v119-private.apk").status_code == 404
        st_before = client.get("/admin/status").json()
        assert st_before["android_apk_ready"] is False
        assert st_before["crash_reports_count"] == 0

        apk_dir = cfg.data_dir / "android"
        apk_dir.mkdir(parents=True, exist_ok=True)
        (apk_dir / "sfp-v119-private.apk").write_bytes(b"PK\x03\x04dummy-apk")

        client.post("/private/crash-report", json={"consent": True, "device_model": "iPad3,4", "report": "SIGSEGV test"})

        apk_resp = client.get("/tweak/sfp-v119-private.apk")
        assert apk_resp.status_code == 200
        assert "application/vnd.android.package-archive" in apk_resp.headers["content-type"]

        st_after = client.get("/admin/status").json()
        assert st_after["android_apk_ready"] is True
        assert st_after["crash_reports_count"] == 1


def test_db_cascade_deletes_and_admin_cleanup_endpoint(tmp_path: Path) -> None:
    cfg = _make_cfg(tmp_path)
    app = create_app(cfg)
    with TestClient(app) as client:
        st = app.state.storage

        # 1. Active account + purchase + bonus kv + cloud save must survive cleanup
        kept = st.register_private_account(username="keepme", password="secret123", display_name="Keep Me")
        kept_acct_id = int(kept["account_id"])
        kept_mid = int(kept["member_id"])
        st.set_kv(f"cloudsave_bonus_ts:{kept_acct_id}", "1700000000")
        with st._lock, st._conn:
            st._conn.execute(
                """
                INSERT INTO store_purchases (
                    account_id, member_id, product_id, item_title,
                    points_cost, receipt_token, status, created_at, verified_at
                ) VALUES (?, ?, 'com.ea.keep', 'Kept Item', 10, 'tok-keep', 'verified', 1.0, 1.0)
                """,
                (kept_acct_id, kept_mid),
            )
            st._conn.execute(
                "INSERT INTO leaderboard_stats (member_id, stat1, stat2, stat3, updated_at) VALUES (?, 1, 2, 3, 1.0)",
                (kept_mid,),
            )

        # 2. Deleted account cascades its store_purchases & cloudsave_bonus_ts kv
        gone = st.register_private_account(username="deleteme", password="secret123", display_name="Delete Me")
        gone_acct_id = int(gone["account_id"])
        gone_mid = int(gone["member_id"])
        st.set_kv(f"cloudsave_bonus_ts:{gone_acct_id}", "1700000001")
        with st._lock, st._conn:
            st._conn.execute(
                """
                INSERT INTO store_purchases (
                    account_id, member_id, product_id, item_title,
                    points_cost, receipt_token, status, created_at, verified_at
                ) VALUES (?, ?, 'com.ea.gone', 'Gone Item', 20, 'tok-gone', 'verified', 1.0, 1.0)
                """,
                (gone_acct_id, gone_mid),
            )
        assert st.delete_private_account(gone_acct_id) is True
        with st._lock:
            assert (
                st._conn.execute(
                    "SELECT COUNT(*) FROM store_purchases WHERE account_id = ?", (gone_acct_id,)
                ).fetchone()[0]
                == 0
            )
        assert st.get_kv(f"cloudsave_bonus_ts:{gone_acct_id}") is None

        # 3. Deleted in-game message cascades its delivery receipts
        msg = st.create_in_game_message(html_body="<p>Hi</p>", title="Notice")
        msg_id = int(msg["id"])
        with st._lock, st._conn:
            st._conn.execute(
                "INSERT INTO in_game_message_deliveries (msg_id, member_id, delivered_at) VALUES (?, ?, 1.0)",
                (msg_id, kept_mid),
            )
        assert st.delete_in_game_message(msg_id) is True
        with st._lock:
            assert (
                st._conn.execute(
                    "SELECT COUNT(*) FROM in_game_message_deliveries WHERE msg_id = ?", (msg_id,)
                ).fetchone()[0]
                == 0
            )

        # 4. Seed pre-existing orphaned rows across all tables + traffic + crash report
        st.set_kv("cloudsave_bonus_ts:999999", "1700000002")
        st.set_kv("world_weather_config", '{"enabled": true}')
        with st._lock, st._conn:
            st._conn.execute(
                """
                INSERT INTO store_purchases (
                    account_id, member_id, product_id, item_title,
                    points_cost, receipt_token, status, created_at, verified_at
                ) VALUES (999999, 888888, 'com.ea.orphan', 'Orphan Item', 5, 'tok-orphan', 'verified', 1.0, 1.0)
                """
            )
            st._conn.execute(
                "INSERT INTO leaderboard_stats (member_id, stat1, stat2, stat3, updated_at) VALUES (888888, 9, 9, 9, 1.0)"
            )
            st._conn.execute(
                "INSERT INTO in_game_message_deliveries (msg_id, member_id, delivered_at) VALUES (9999, ?, 1.0)",
                (kept_mid,),
            )
            st._conn.execute(
                "INSERT INTO member_client_keys (client_key, member_id, device_info, last_seen) VALUES ('orphan-ck', 888888, '', 1.0)"
            )
        client.post("/private/crash-report", json={"consent": True, "device_model": "iPad3,4", "report": "orphan crash"})
        admin_html = client.get("/admin").text
        assert "cleanDatabase" in admin_html

        resp = client.post("/admin/db/cleanup", json={"clear_traffic": True, "clear_crashes": True})
        assert resp.status_code == 200
        body = resp.json()
        assert body["status"] == "ok"
        assert body["deleted_orphan_purchases"] == 1
        assert body["deleted_orphan_leaderboard"] == 1
        assert body["deleted_orphan_deliveries"] == 1
        assert body["deleted_orphan_client_keys"] == 1
        assert body["deleted_orphan_kv"] == 1
        assert body["deleted_crashes"] == 1
        assert body["size_after_bytes"] > 0

        # Active records and settings remain intact
        with st._lock:
            assert (
                st._conn.execute(
                    "SELECT COUNT(*) FROM private_accounts WHERE account_id = ?", (kept_acct_id,)
                ).fetchone()[0]
                == 1
            )
            assert (
                st._conn.execute(
                    "SELECT COUNT(*) FROM store_purchases WHERE account_id = ?", (kept_acct_id,)
                ).fetchone()[0]
                == 1
            )
            assert (
                st._conn.execute(
                    "SELECT COUNT(*) FROM leaderboard_stats WHERE member_id = ?", (kept_mid,)
                ).fetchone()[0]
                == 1
            )
            assert st._conn.execute("SELECT COUNT(*) FROM traffic_log").fetchone()[0] == 0
        assert st.get_kv(f"cloudsave_bonus_ts:{kept_acct_id}") == "1700000000"
        assert st.get_kv("world_weather_config") == '{"enabled": true}'
        assert client.get("/admin/status").json()["storage"]["db_size_bytes"] > 0


def test_admin_password_reset_catalog_picker_and_upgraded_ui(tmp_path: Path) -> None:
    cfg = _make_cfg(tmp_path)
    app = create_app(cfg)
    with TestClient(app) as client:
        st = app.state.storage
        acct = st.register_private_account(username="alice", password="oldpass123", display_name="Alice")
        acct_id = int(acct["account_id"])

        bad = client.post(f"/admin/accounts/{acct_id}/password", json={"password": "12"})
        assert bad.status_code == 400

        ok = client.post(f"/admin/accounts/{acct_id}/password", json={"password": "newpass999"})
        assert ok.status_code == 200
        assert ok.json()["ok"] is True

        # Old password rejected, new password succeeds via private login endpoint
        assert client.post("/private/login", json={"username": "alice", "password": "oldpass123"}).json()["ok"] is False
        assert client.post("/private/login", json={"username": "alice", "password": "newpass999"}).json()["ok"] is True

        # Catalog search reflects overrides
        assert client.post(
            "/admin/store/overrides",
            json={"product_id": "com.ea.mtx.844998", "points_cost": 42, "title": "Starter Simoleons"},
        ).status_code == 200
        cat = client.get("/admin/store/catalog?q=844998&limit=10")
        assert cat.status_code == 200
        items = cat.json()["items"]
        matched = [it for it in items if it["product_id"] == "com.ea.mtx.844998"]
        assert matched and matched[0]["overridden"] is True and matched[0]["points_cost"] == 42

        # Upgraded Admin HTML includes new interactive controls
        html = client.get("/admin").text
        for elem_id in ("user-search", "ov-catalog-q", "qg-target", "traffic-hide-noise", "cdn-ww-badge", "pw-modal", "traffic-modal"):
            assert f'id="{elem_id}"' in html


