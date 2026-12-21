"""Tests for the Local L2TP/IPSec VPN Portal, LAN-only access guard,
and iOS 6.1.6 / iOS 8.4.1 `.mobileconfig` profile generator."""

from __future__ import annotations

import json
import plistlib
from pathlib import Path

from fastapi.testclient import TestClient

from sfp_server.app import create_app
from sfp_server.vpn.routes import is_local_or_vpn_client
from tests.conftest import make_settings


def test_local_and_vpn_ip_guard() -> None:
    assert is_local_or_vpn_client("127.0.0.1") is True
    assert is_local_or_vpn_client("::1") is True
    assert is_local_or_vpn_client("192.168.1.50") is True
    assert is_local_or_vpn_client("10.10.20.10") is True
    assert is_local_or_vpn_client("172.16.0.5") is True
    assert is_local_or_vpn_client("::ffff:192.168.1.50") is True
    assert is_local_or_vpn_client("testclient") is True
    # Public WAN IPs must be rejected!
    assert is_local_or_vpn_client("8.8.8.8") is False
    assert is_local_or_vpn_client("1.1.1.1") is False
    assert is_local_or_vpn_client("2606:4700:4700::1111") is False
    assert is_local_or_vpn_client("not-an-ip") is False


def test_vpn_portal_config_users_and_ios_mobileconfig(tmp_path: Path) -> None:
    cfg = make_settings(tmp_path, routing_mode="multi_domain")

    with TestClient(create_app(cfg)) as client:
        # 1. Portal HTML & linked buttons from /admin and /tweak
        r_vpn = client.get("/vpn")
        assert r_vpn.status_code == 200
        assert "SFP Home VPN Portal" in r_vpn.text
        assert "/vpn/all-in-one.mobileconfig" in r_vpn.text

        assert 'href="/vpn"' in client.get("/admin").text
        assert 'href="/vpn"' in client.get("/tweak").text

        # 2. Initial status auto-initializes secure PSK, default user, and data/vpn/config.json
        st = client.get("/vpn/api/status").json()
        assert st["config"]["psk"]
        assert len(st["config"]["users"]) == 1
        cfg_file = cfg.data_dir / "vpn" / "config.json"
        assert cfg_file.is_file()
        disk_cfg = json.loads(cfg_file.read_text(encoding="utf-8"))
        assert disk_cfg["psk"] == st["config"]["psk"]

        # 3. Update public host, PSK, and LAN/DNS settings
        upd = client.post(
            "/vpn/api/config",
            json={
                "public_host": "vpn.example.org",
                "lan_ip": "192.168.1.100",
                "dns_primary": "192.168.1.100",
                "psk": "SuperSecretSFPKey2026",
            },
        )
        assert upd.status_code == 200
        assert upd.json()["config"]["public_host"] == "vpn.example.org"
        assert upd.json()["config"]["psk"] == "SuperSecretSFPKey2026"

        # Invalid public host or unsafe PSK with quotes rejected
        assert (
            client.post("/vpn/api/config", json={"psk": 'bad"quote'}).status_code == 400
        )
        assert (
            client.post("/vpn/api/config", json={"public_host": "bad host; rm -rf"}).status_code
            == 400
        )

        # 4. Add & delete VPN users
        u_res = client.post(
            "/vpn/api/users",
            json={"username": "bob", "password": "BobPass99", "label": "Bob iPad 2"},
        )
        assert u_res.status_code == 200
        names = [u["username"] for u in u_res.json()["config"]["users"]]
        assert "player1" in names and "bob" in names

        # 5. Download VPN-only iOS `.mobileconfig` and validate plist structure for iOS 6 & 8!
        prof = client.get("/vpn/profile.mobileconfig?user=bob")
        assert prof.status_code == 200
        assert prof.headers["content-type"] == "application/x-apple-aspen-config"
        pl = plistlib.loads(prof.content)
        assert pl["PayloadType"] == "Configuration"
        assert len(pl["PayloadContent"]) == 1
        vpn_p = pl["PayloadContent"][0]
        assert vpn_p["PayloadType"] == "com.apple.vpn.managed"
        assert vpn_p["VPNType"] == "L2TP"
        assert vpn_p["PPP"]["CommRemoteAddress"] == "vpn.example.org"
        assert vpn_p["PPP"]["AuthName"] == "bob"
        assert vpn_p["PPP"]["AuthPassword"] == "BobPass99"
        # Critical for iOS 6/8: IPSec.SharedSecret MUST be raw <data> (bytes), not <string>!
        assert isinstance(vpn_p["IPSec"]["SharedSecret"], bytes)
        assert vpn_p["IPSec"]["SharedSecret"] == b"SuperSecretSFPKey2026"
        assert vpn_p["IPv4"]["OverridePrimary"] == 1

        # 6. LAN-test profile uses LAN IP instead of public host
        lan_prof = plistlib.loads(
            client.get("/vpn/profile.mobileconfig?user=bob&use_lan=true").content
        )
        assert lan_prof["PayloadContent"][0]["PPP"]["CommRemoteAddress"] == "192.168.1.100"

        # 7. All-In-One profile bundles BOTH Root CA certificate AND L2TP VPN config!
        aio = client.get("/vpn/all-in-one.mobileconfig?user=bob")
        assert aio.status_code == 200
        aio_pl = plistlib.loads(aio.content)
        assert len(aio_pl["PayloadContent"]) == 2
        types = [p["PayloadType"] for p in aio_pl["PayloadContent"]]
        assert types == ["com.apple.security.root", "com.apple.vpn.managed"]
        assert isinstance(aio_pl["PayloadContent"][0]["PayloadContent"], bytes)
        assert len(aio_pl["PayloadContent"][0]["PayloadContent"]) > 200

        # 8. Delete VPN user cleanly
        assert client.delete("/vpn/api/users/bob").status_code == 200
        assert client.delete("/vpn/api/users/bob").status_code == 404
