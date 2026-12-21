"""Local VPN Portal backend for The Sims FreePlay v5.26.1 Private Server.

Manages a native L2TP/IPSec VPN (strongSwan + xl2tpd) compatible with built-in
iOS Settings on iOS 6.1.6 (iPhone 3GS), iOS 8.4.1 (iPad 2/4), macOS, and Windows:
- Persists VPN config (public endpoint, PSK, client subnet, DNS, users) in the server database
- Mirrors config to `data/vpn/config.json` (0600) for `vpn/setup_vpn.sh`
- Generates one-tap Apple `.mobileconfig` VPN and All-In-One (VPN + Root CA) profiles
- Reports live strongSwan/xl2tpd service status and active `ppp*` connected clients
- Applies config & restarts VPN daemons directly from the portal when running as root
"""

from __future__ import annotations

import asyncio
import base64
import ipaddress
import json
import logging
import os
import re
import secrets
import shutil
import socket
import subprocess
import tempfile
import threading
import urllib.request
import uuid
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape as xml_escape

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse
from pydantic import BaseModel

from sfp_server.config import PROJECT_ROOT, ServerSettings
from sfp_server.storage import ServerStorage
from sfp_server.tls.ca import CertificateAuthority
from sfp_server.ui_compat import apply_ui_classes

logger = logging.getLogger("sfp.vpn")

_VPN_KV_KEY = "vpn_config_json"
_USER_RE = re.compile(r"^[A-Za-z0-9._-]{2,32}$")
_HOST_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9.-]{0,126}[A-Za-z0-9])?(?::\d{1,5})?$")
_SAFE_SECRET_RE = re.compile(r"^[^\x00\r\n\"'\\]{4,64}$")
_VPN_CFG_LOCK = threading.Lock()


def detect_lan_ip() -> str:
    """Detect this host's primary private LAN IPv4 address."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("1.1.1.1", 80))
            ip = s.getsockname()[0]
            if ip and not ip.startswith("127."):
                return ip
    except OSError:
        pass
    return "192.168.1.100"


def detect_default_iface() -> str:
    """Detect the default outbound network interface (e.g. eth0)."""
    try:
        out = subprocess.check_output(
            ["ip", "-4", "route", "show", "default"],
            text=True,
            stderr=subprocess.DEVNULL,
            timeout=2,
        )
        m = re.search(r"\bdev\s+(\S+)", out)
        if m:
            return m.group(1)
    except Exception:
        pass
    return "eth0"


def is_local_or_vpn_client(client_host: str | None) -> bool:
    """Allow loopback, RFC1918 LAN, link-local, and VPN subnet clients; block public WAN."""
    if not client_host:
        return False
    raw = client_host.strip()
    if raw in ("testclient", "localhost"):
        return True
    try:
        ip = ipaddress.ip_address(raw)
        if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
            ip = ip.ipv4_mapped
        return bool(ip.is_private or ip.is_loopback or ip.is_link_local)
    except ValueError:
        return False


def require_local_access(request: Request) -> None:
    """Guard sensitive local portals (/vpn, /admin) against accidental public WAN exposure."""
    host = request.client.host if request.client else None
    if not is_local_or_vpn_client(host):
        logger.warning("Blocked non-LAN access to %s from %s", request.url.path, host)
        raise HTTPException(
            status_code=403,
            detail="This portal is restricted to local LAN and VPN connections only.",
        )


def _new_psk() -> str:
    return secrets.token_urlsafe(18).replace("-", "a").replace("_", "b")[:22]


def _default_vpn_config() -> dict[str, Any]:
    lan_ip = detect_lan_ip()
    return {
        "public_host": "",
        "lan_ip": lan_ip,
        "wan_iface": detect_default_iface(),
        "vpn_subnet": "10.10.20.0/24",
        "vpn_local_ip": "10.10.20.1",
        "vpn_pool_start": "10.10.20.10",
        "vpn_pool_end": "10.10.20.200",
        "dns_primary": lan_ip,
        "dns_secondary": "1.1.1.1",
        "psk": _new_psk(),
        "users": [
            {
                "username": "player1",
                "password": secrets.token_urlsafe(10).replace("-", "x").replace("_", "y")[:12],
                "label": "Main iPad / iPhone",
            }
        ],
    }


_EXPECTED_VPN_KEYS = (
    "public_host",
    "lan_ip",
    "wan_iface",
    "vpn_subnet",
    "vpn_local_ip",
    "vpn_pool_start",
    "vpn_pool_end",
    "dns_primary",
    "dns_secondary",
    "psk",
    "users",
)


def load_vpn_config(cfg: ServerSettings, storage: ServerStorage) -> dict[str, Any]:
    """Load persisted VPN config from the database (initializing secure defaults once)."""
    raw = storage.get_kv(_VPN_KV_KEY)
    if raw:
        try:
            data = json.loads(raw)
            if isinstance(data, dict) and data.get("psk"):
                # Lazily compute defaults only if any field is missing (avoids running ip/route subprocesses).
                if any(k not in data for k in _EXPECTED_VPN_KEYS) or not isinstance(
                    data.get("users"), list
                ):
                    defaults = _default_vpn_config()
                    for k, v in defaults.items():
                        data.setdefault(k, v)
                    if not isinstance(data.get("users"), list):
                        data["users"] = defaults["users"]
                return data
        except Exception:
            pass
    fresh = _default_vpn_config()
    save_vpn_config(cfg, storage, fresh)
    return fresh


def save_vpn_config(
    cfg: ServerSettings, storage: ServerStorage, data: dict[str, Any]
) -> dict[str, Any]:
    """Persist VPN config to the database and mirror to data/vpn/config.json (atomic chmod 600)."""
    payload = json.dumps(data, indent=2)
    storage.set_kv(_VPN_KV_KEY, payload)
    vpn_dir = cfg.data_dir / "vpn"
    vpn_dir.mkdir(parents=True, exist_ok=True)
    json_path = vpn_dir / "config.json"
    fd, tmp_name = tempfile.mkstemp(prefix=".config.", suffix=".tmp", dir=str(vpn_dir))
    try:
        os.chmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(payload + "\n")
        os.replace(tmp_name, json_path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
    return data


def _service_state(names: tuple[str, ...]) -> dict[str, Any]:
    for name in names:
        try:
            r = subprocess.run(
                ["systemctl", "is-active", name],
                capture_output=True,
                text=True,
                timeout=2,
            )
            state = (r.stdout or r.stderr or "").strip() or "unknown"
            if state in ("active", "activating", "reloading"):
                return {"service": name, "active": True, "state": state}
            if state in ("inactive", "failed", "deactivating"):
                return {"service": name, "active": False, "state": state}
        except Exception:
            pass
    return {"service": names[0], "active": False, "state": "not-installed"}


def get_vpn_runtime_status(cfg: ServerSettings) -> dict[str, Any]:
    """Inspect host strongSwan/xl2tpd install status, systemd state, and live ppp* tunnels."""
    ipsec_bin = shutil.which("ipsec") or shutil.which("swanctl")
    xl2tpd_bin = shutil.which("xl2tpd")
    ipsec_svc = _service_state(("strongswan-starter", "strongswan", "ipsec"))
    l2tp_svc = _service_state(("xl2tpd",))

    # Active PPP VPN clients (ppp0, ppp1, ...)
    active_clients: list[dict[str, str]] = []
    try:
        out = subprocess.check_output(
            ["ip", "-o", "-4", "addr", "show"],
            text=True,
            stderr=subprocess.DEVNULL,
            timeout=2,
        )
        for line in out.splitlines():
            # Example: 4: ppp0    inet 10.10.20.1 peer 10.10.20.10/32 scope global ppp0
            m = re.search(r"^\d+:\s+(ppp\d+)\s+inet\s+([0-9.]+)\s+peer\s+([0-9.]+)", line)
            if m:
                active_clients.append(
                    {
                        "interface": m.group(1),
                        "local_ip": m.group(2),
                        "client_ip": m.group(3),
                    }
                )
    except Exception:
        pass

    # Active IKEv2 VPN clients from swanctl / ipsec statusall
    seen_ike_ips = {c["client_ip"] for c in active_clients}
    if shutil.which("swanctl"):
        try:
            sas = subprocess.check_output(
                ["swanctl", "--list-sas"],
                text=True,
                stderr=subprocess.DEVNULL,
                timeout=2,
            )
            cur_local = ""
            for line in sas.splitlines():
                m_loc = re.search(r"local\s+'([^']+)'\s+@\s+([0-9.]+)", line)
                if m_loc:
                    cur_local = m_loc.group(2)
                m_vip = re.search(r"remote-vips:\s*([0-9.]+)", line)
                if m_vip:
                    vip = m_vip.group(1)
                    if vip not in seen_ike_ips:
                        seen_ike_ips.add(vip)
                        active_clients.append(
                            {
                                "interface": "ikev2",
                                "local_ip": cur_local or "vpn",
                                "client_ip": vip,
                            }
                        )
        except Exception:
            pass
    elif shutil.which("ipsec"):
        try:
            st_out = subprocess.check_output(
                ["ipsec", "statusall"],
                text=True,
                stderr=subprocess.DEVNULL,
                timeout=2,
            )
            for line in st_out.splitlines():
                if "ESTABLISHED" in line and "===" in line:
                    ips = re.findall(r"\b(\d+\.\d+\.\d+\.\d+)\b", line)
                    if len(ips) >= 2 and ips[-1] not in seen_ike_ips:
                        seen_ike_ips.add(ips[-1])
                        active_clients.append(
                            {
                                "interface": "ikev2",
                                "local_ip": ips[0],
                                "client_ip": ips[-1],
                            }
                        )
        except Exception:
            pass

    ip_forward = False
    try:
        ip_forward = Path("/proc/sys/net/ipv4/ip_forward").read_text().strip() == "1"
    except OSError:
        pass

    installed = bool(ipsec_bin and xl2tpd_bin)
    running = bool(ipsec_svc["active"] and l2tp_svc["active"])
    return {
        "installed": installed,
        "running": running,
        "running_as_root": os.geteuid() == 0,
        "ip_forward": ip_forward,
        "ikev2_supported": True,
        "android_apk_ready": (cfg.data_dir / "android" / "sfp-v119-private.apk").is_file(),
        "ipsec": ipsec_svc,
        "xl2tpd": l2tp_svc,
        "active_clients": active_clients,
        "setup_script": str(PROJECT_ROOT / "vpn" / "setup_vpn.sh"),
        "config_file": str(cfg.data_dir / "vpn" / "config.json"),
    }


def _build_l2tp_payload_xml(
    *,
    server_host: str,
    psk: str,
    username: str,
    password: str,
    profile_name: str = "Sims FreePlay VPN",
) -> str:
    host_only = server_host.strip().split(":", 1)[0]
    psk_b64 = base64.b64encode(psk.encode("utf-8")).decode("ascii")
    payload_uuid = str(uuid.uuid5(uuid.NAMESPACE_DNS, f"sfp.vpn.l2tp.{host_only}.{username}")).upper()
    return f"""    <dict>
      <key>PayloadDescription</key>
      <string>L2TP/IPSec VPN to your Sims FreePlay Private Server</string>
      <key>PayloadDisplayName</key>
      <string>{xml_escape(profile_name)}</string>
      <key>PayloadIdentifier</key>
      <string>com.sfp.private.vpn.l2tp.{xml_escape(username)}</string>
      <key>PayloadType</key>
      <string>com.apple.vpn.managed</string>
      <key>PayloadUUID</key>
      <string>{payload_uuid}</string>
      <key>PayloadVersion</key>
      <integer>1</integer>
      <key>UserDefinedName</key>
      <string>{xml_escape(profile_name)}</string>
      <key>VPNType</key>
      <string>L2TP</string>
      <key>OverridePrimary</key>
      <integer>1</integer>
      <key>IPv4</key>
      <dict>
        <key>OverridePrimary</key>
        <integer>1</integer>
      </dict>
      <key>PPP</key>
      <dict>
        <key>AuthName</key>
        <string>{xml_escape(username)}</string>
        <key>AuthPassword</key>
        <string>{xml_escape(password)}</string>
        <key>CommRemoteAddress</key>
        <string>{xml_escape(host_only)}</string>
        <key>TokenCard</key>
        <false/>
      </dict>
      <key>IPSec</key>
      <dict>
        <key>AuthenticationMethod</key>
        <string>SharedSecret</string>
        <key>SharedSecret</key>
        <data>{psk_b64}</data>
      </dict>
    </dict>"""


def build_ios_vpn_mobileconfig(
    *,
    server_host: str,
    psk: str,
    username: str,
    password: str,
    ca_cert_der: bytes | None = None,
) -> bytes:
    """Build an iOS 6.0+ / macOS `.mobileconfig` for L2TP/IPSec (+ optional Root CA)."""
    payloads: list[str] = []
    if ca_cert_der:
        cert_b64 = base64.b64encode(ca_cert_der).decode("ascii")
        ca_uuid = str(uuid.uuid5(uuid.NAMESPACE_DNS, "sfp.private.root.ca")).upper()
        payloads.append(
            f"""    <dict>
      <key>PayloadCertificateFileName</key>
      <string>sfp-private-ca.cer</string>
      <key>PayloadContent</key>
      <data>{cert_b64}</data>
      <key>PayloadDescription</key>
      <string>Private Server Root CA for The Sims FreePlay v5.26.1</string>
      <key>PayloadDisplayName</key>
      <string>Sims FreePlay v5.26.1 Private CA</string>
      <key>PayloadIdentifier</key>
      <string>com.sfp.private.ca.root</string>
      <key>PayloadType</key>
      <string>com.apple.security.root</string>
      <key>PayloadUUID</key>
      <string>{ca_uuid}</string>
      <key>PayloadVersion</key>
      <integer>1</integer>
    </dict>"""
        )

    payloads.append(
        _build_l2tp_payload_xml(
            server_host=server_host,
            psk=psk,
            username=username,
            password=password,
            profile_name=f"Sims FreePlay VPN ({username})",
        )
    )
    top_uuid = str(
        uuid.uuid5(
            uuid.NAMESPACE_DNS,
            f"sfp.vpn.profile.{server_host}.{username}.{'all' if ca_cert_der else 'vpn'}",
        )
    ).upper()
    disp = (
        f"Sims FreePlay All-In-One (VPN + CA · {username})"
        if ca_cert_der
        else f"Sims FreePlay Home VPN ({username})"
    )
    content_xml = "\n".join(payloads)
    xml = f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>PayloadContent</key>
  <array>
{content_xml}
  </array>
  <key>PayloadDescription</key>
  <string>Connects your iOS device to your home Sims FreePlay v5.26.1 Private Server from anywhere.</string>
  <key>PayloadDisplayName</key>
  <string>{xml_escape(disp)}</string>
  <key>PayloadIdentifier</key>
  <string>com.sfp.private.vpn.profile.{xml_escape(username)}</string>
  <key>PayloadOrganization</key>
  <string>SFP Private Server</string>
  <key>PayloadRemovalDisallowed</key>
  <false/>
  <key>PayloadType</key>
  <string>Configuration</string>
  <key>PayloadUUID</key>
  <string>{top_uuid}</string>
  <key>PayloadVersion</key>
  <integer>1</integer>
</dict>
</plist>
"""
    return xml.encode("utf-8")


def build_android_sswan_profile(
    *,
    server_host: str,
    username: str,
    ca_cert_der: bytes,
    remote_id: str | None = None,
) -> bytes:
    """Build a strongSwan Android `.sswan` one-tap JSON profile (`ikev2-eap`)."""
    host_only = server_host.strip().split(":", 1)[0]
    id_only = (remote_id.strip().split(":", 1)[0] if remote_id else "") or host_only
    prof_uuid = str(uuid.uuid5(uuid.NAMESPACE_DNS, f"sfp.vpn.sswan.{host_only}.{username}"))
    payload = {
        "uuid": prof_uuid,
        "name": f"Sims FreePlay VPN ({username})",
        "type": "ikev2-eap",
        "remote": {
            "addr": host_only,
            "id": id_only,
            "cert": base64.b64encode(ca_cert_der).decode("ascii"),
        },
        "local": {
            "eap_id": username,
        },
        "mtu": 1280,
    }
    return (json.dumps(payload, indent=2) + "\n").encode("utf-8")


def build_android_vpn_guide_text(
    *,
    server_host: str,
    psk: str,
    username: str,
    password: str,
    dns_primary: str,
) -> str:
    """Render a plain-text copy-pasteable Android VPN setup sheet."""
    host_only = server_host.strip().split(":", 1)[0]
    return "\n".join(
        [
            "=== Sims FreePlay Private Server — Android VPN Setup ===",
            "",
            "--- Method 1: Android 12–16+ Built-in VPN (Zero Extra Apps) ---",
            "Settings -> Network & internet -> VPN -> +",
            "  Name             : Sims FreePlay Home VPN",
            "  Type             : IKEv2/IPSec PSK",
            f"  Server address   : {host_only}",
            f"  IPSec identifier : {host_only}",
            f"  IPSec pre-shared : {psk}",
            f"  DNS server       : {dns_primary} (if shown in Advanced)",
            "",
            "--- Method 2: strongSwan App (.sswan One-Tap, Android 5–16+) ---",
            "Download sfp-vpn.sswan from the VPN Portal and open it with strongSwan VPN Client:",
            f"  Server           : {host_only}",
            f"  Username         : {username}",
            f"  Password         : {password}",
            "",
            "--- Method 3: Legacy Android 4–11 Built-in VPN ---",
            "Settings -> More / Wireless & networks -> VPN -> +",
            "  Type             : L2TP/IPSec PSK",
            f"  Server address   : {host_only}",
            f"  IPSec pre-shared : {psk}",
            f"  Username         : {username}",
            f"  Password         : {password}",
            "",
        ]
    )


class VpnConfigUpdateRequest(BaseModel):
    public_host: str | None = None
    lan_ip: str | None = None
    dns_primary: str | None = None
    dns_secondary: str | None = None
    psk: str | None = None
    regenerate_psk: bool = False


class VpnUserCreateRequest(BaseModel):
    username: str
    password: str
    label: str = ""


def create_vpn_router(
    cfg: ServerSettings, storage: ServerStorage, ca: CertificateAuthority
) -> APIRouter:
    router = APIRouter(tags=["vpn"], dependencies=[Depends(require_local_access)])
    portal_html_path = Path(__file__).with_name("portal.html")
    portal_cache: tuple[int, int, str] | None = None

    def _read_portal_html() -> str:
        nonlocal portal_cache
        try:
            st = portal_html_path.stat()
        except OSError as exc:
            raise HTTPException(status_code=500, detail="VPN portal UI missing") from exc
        if portal_cache is not None and portal_cache[0] == st.st_mtime_ns and portal_cache[1] == st.st_size:
            return portal_cache[2]
        content = portal_html_path.read_text(encoding="utf-8")
        portal_cache = (st.st_mtime_ns, st.st_size, content)
        return content

    @router.get("/vpn", response_class=HTMLResponse)
    @router.get("/vpn/", response_class=HTMLResponse)
    async def vpn_portal_page(request: Request, ui: str | None = None) -> HTMLResponse:
        ua = request.headers.get("user-agent", "")
        return HTMLResponse(content=apply_ui_classes(_read_portal_html(), ua, ui))

    @router.get("/vpn/api/status")
    async def vpn_status() -> Response:
        def _load_status() -> tuple[dict[str, Any], dict[str, Any]]:
            with _VPN_CFG_LOCK:
                vcfg = load_vpn_config(cfg, storage)
            runtime = get_vpn_runtime_status(cfg)
            return vcfg, runtime

        vcfg, runtime = await asyncio.to_thread(_load_status)
        return JSONResponse(
            content={"config": vcfg, "runtime": runtime},
            headers={"Cache-Control": "no-store"},
        )

    @router.post("/vpn/api/config")
    async def vpn_update_config(body: VpnConfigUpdateRequest) -> dict[str, Any]:
        if body.public_host is not None:
            h = body.public_host.strip()
            if h and not _HOST_RE.match(h):
                raise HTTPException(status_code=400, detail="Invalid public IP or hostname.")
        for value, label in (
            (body.lan_ip, "LAN IPv4 address"),
            (body.dns_primary, "Primary DNS IP"),
            (body.dns_secondary, "Secondary DNS IP"),
        ):
            if value is not None and value.strip():
                try:
                    ipaddress.IPv4Address(value.strip())
                except ValueError as exc:
                    raise HTTPException(status_code=400, detail=f"Invalid {label}.") from exc
        if not body.regenerate_psk and body.psk is not None and body.psk.strip():
            if not _SAFE_SECRET_RE.match(body.psk.strip()):
                raise HTTPException(
                    status_code=400,
                    detail="PSK must be 4-64 chars without quotes, backslashes, or newlines.",
                )

        def _apply() -> dict[str, Any]:
            with _VPN_CFG_LOCK:
                vcfg = load_vpn_config(cfg, storage)
                if body.public_host is not None:
                    vcfg["public_host"] = body.public_host.strip()
                if body.lan_ip is not None and body.lan_ip.strip():
                    vcfg["lan_ip"] = body.lan_ip.strip()
                if body.dns_primary is not None and body.dns_primary.strip():
                    vcfg["dns_primary"] = body.dns_primary.strip()
                if body.dns_secondary is not None and body.dns_secondary.strip():
                    vcfg["dns_secondary"] = body.dns_secondary.strip()
                if body.regenerate_psk:
                    vcfg["psk"] = _new_psk()
                elif body.psk is not None and body.psk.strip():
                    vcfg["psk"] = body.psk.strip()
                save_vpn_config(cfg, storage, vcfg)
                return vcfg

        vcfg = await asyncio.to_thread(_apply)
        return {"ok": True, "config": vcfg}

    @router.post("/vpn/api/users")
    async def vpn_upsert_user(body: VpnUserCreateRequest) -> dict[str, Any]:
        uname = body.username.strip()
        pw = body.password.strip()
        if not _USER_RE.match(uname):
            raise HTTPException(
                status_code=400,
                detail="VPN username must be 2-32 chars (letters, digits, ., _, -).",
            )
        if not _SAFE_SECRET_RE.match(pw):
            raise HTTPException(
                status_code=400,
                detail="VPN password must be 4-64 chars without quotes or backslashes.",
            )

        def _upsert() -> dict[str, Any]:
            with _VPN_CFG_LOCK:
                vcfg = load_vpn_config(cfg, storage)
                users: list[dict[str, str]] = [
                    u for u in vcfg.get("users", []) if u.get("username", "").lower() != uname.lower()
                ]
                users.append(
                    {
                        "username": uname,
                        "password": pw,
                        "label": (body.label or "").strip()[:48],
                    }
                )
                vcfg["users"] = users
                save_vpn_config(cfg, storage, vcfg)
                return vcfg

        vcfg = await asyncio.to_thread(_upsert)
        return {"ok": True, "config": vcfg}

    @router.delete("/vpn/api/users/{username}")
    async def vpn_delete_user(username: str) -> dict[str, Any]:
        def _delete() -> dict[str, Any] | None:
            with _VPN_CFG_LOCK:
                vcfg = load_vpn_config(cfg, storage)
                before = len(vcfg.get("users", []))
                vcfg["users"] = [
                    u for u in vcfg.get("users", []) if u.get("username", "").lower() != username.lower()
                ]
                if len(vcfg["users"]) == before:
                    return None
                save_vpn_config(cfg, storage, vcfg)
                return vcfg

        vcfg = await asyncio.to_thread(_delete)
        if vcfg is None:
            raise HTTPException(status_code=404, detail=f"VPN user '{username}' not found.")
        return {"ok": True, "config": vcfg}

    @router.post("/vpn/api/detect-public-ip")
    async def vpn_detect_public_ip() -> dict[str, Any]:
        def _detect() -> str | None:
            for url in ("https://api.ipify.org", "https://ifconfig.me/ip", "https://icanhazip.com"):
                try:
                    req = urllib.request.Request(url, headers={"User-Agent": "sfp-vpn-portal/1.0"})
                    with urllib.request.urlopen(req, timeout=4) as resp:
                        candidate = resp.read().decode("utf-8", errors="ignore").strip()
                        ipaddress.IPv4Address(candidate)
                        with _VPN_CFG_LOCK:
                            vcfg = load_vpn_config(cfg, storage)
                            vcfg["public_host"] = candidate
                            save_vpn_config(cfg, storage, vcfg)
                        return candidate
                except Exception:
                    continue
            return None

        candidate = await asyncio.to_thread(_detect)
        if not candidate:
            raise HTTPException(status_code=502, detail="Could not detect public IPv4 automatically.")
        return {"ok": True, "public_host": candidate}

    @router.post("/vpn/api/apply")
    async def vpn_apply_host_config() -> dict[str, Any]:
        """Apply saved VPN config to strongSwan & xl2tpd when the server runs as root."""
        script = PROJECT_ROOT / "vpn" / "setup_vpn.sh"
        if not script.is_file():
            raise HTTPException(status_code=500, detail="vpn/setup_vpn.sh not found.")
        if os.geteuid() != 0:
            raise HTTPException(
                status_code=403,
                detail="Server is not running as root. Run `sudo ./vpn/setup_vpn.sh` in terminal (or start server with `sudo ./start.sh`).",
            )

        def _sync_apply() -> tuple[subprocess.CompletedProcess[str], dict[str, Any]]:
            with _VPN_CFG_LOCK:
                vcfg = load_vpn_config(cfg, storage)
                save_vpn_config(cfg, storage, vcfg)  # Ensure data/vpn/config.json is fresh
            proc = subprocess.run(
                ["bash", str(script), "--apply-only"],
                capture_output=True,
                text=True,
                timeout=30,
            )
            return proc, get_vpn_runtime_status(cfg)

        try:
            proc, runtime = await asyncio.to_thread(_sync_apply)
        except subprocess.TimeoutExpired as exc:
            raise HTTPException(status_code=504, detail="VPN setup script timed out.") from exc
        except OSError as exc:
            raise HTTPException(status_code=500, detail=f"Failed running VPN setup script: {exc}") from exc

        if proc.returncode != 0:
            err_msg = (proc.stderr or proc.stdout or "Failed applying VPN config").strip()
            raise HTTPException(status_code=500, detail=err_msg[-600:])
        return {
            "ok": True,
            "output": proc.stdout[-1000:],
            "runtime": runtime,
        }

    def _resolve_profile_user(vcfg: dict[str, Any], user_param: str | None) -> dict[str, str]:
        users = vcfg.get("users") or []
        if not users:
            raise HTTPException(status_code=400, detail="Add at least one VPN user first.")
        if user_param:
            for u in users:
                if u.get("username", "").lower() == user_param.strip().lower():
                    return u
            raise HTTPException(status_code=404, detail=f"VPN user '{user_param}' not found.")
        return users[0]

    def _profile_context(
        user_param: str | None, use_lan: bool
    ) -> tuple[dict[str, Any], dict[str, str], str, str]:
        """Return `(vpn_config, vpn_user, target_host, remote_id)` for a profile download."""
        with _VPN_CFG_LOCK:
            vcfg = load_vpn_config(cfg, storage)
        u = _resolve_profile_user(vcfg, user_param)
        remote_id = vcfg.get("public_host") or vcfg.get("lan_ip") or detect_lan_ip()
        return vcfg, u, vcfg["lan_ip"] if use_lan else remote_id, remote_id

    def _attachment(
        request: Request, data: bytes, *, prefix: str, username: str, ext: str, media_type: str
    ) -> Response:
        safe_user = re.sub(r"[^A-Za-z0-9._-]", "_", username)
        return Response(
            content=b"" if request.method == "HEAD" else data,
            media_type=media_type,
            headers={
                "Content-Disposition": f'attachment; filename="{prefix}-{safe_user}.{ext}"',
                "Cache-Control": "no-store",
                "Content-Length": str(len(data)),
            },
        )

    @router.api_route("/vpn/profile.mobileconfig", methods=["GET", "HEAD"])
    async def download_vpn_profile(
        request: Request, user: str | None = None, use_lan: bool = False
    ) -> Response:
        vcfg, u, target_host, _ = _profile_context(user, use_lan)
        data = build_ios_vpn_mobileconfig(
            server_host=target_host,
            psk=vcfg["psk"],
            username=u["username"],
            password=u["password"],
            ca_cert_der=None,
        )
        return _attachment(
            request,
            data,
            prefix="sfp-vpn",
            username=u["username"],
            ext="mobileconfig",
            media_type="application/x-apple-aspen-config",
        )

    @router.api_route("/vpn/all-in-one.mobileconfig", methods=["GET", "HEAD"])
    async def download_all_in_one_profile(
        request: Request, user: str | None = None, use_lan: bool = False
    ) -> Response:
        vcfg, u, target_host, _ = _profile_context(user, use_lan)
        await asyncio.to_thread(ca.ensure_ca)
        data = build_ios_vpn_mobileconfig(
            server_host=target_host,
            psk=vcfg["psk"],
            username=u["username"],
            password=u["password"],
            ca_cert_der=ca.ca_cert_der(),
        )
        return _attachment(
            request,
            data,
            prefix="sfp-all-in-one",
            username=u["username"],
            ext="mobileconfig",
            media_type="application/x-apple-aspen-config",
        )

    @router.api_route("/vpn/android.sswan", methods=["GET", "HEAD"])
    async def download_android_sswan_profile(
        request: Request, user: str | None = None, use_lan: bool = False
    ) -> Response:
        _vcfg, u, target_host, remote_id = _profile_context(user, use_lan)
        await asyncio.to_thread(ca.ensure_ca)
        data = build_android_sswan_profile(
            server_host=target_host,
            username=u["username"],
            ca_cert_der=ca.ca_cert_der(),
            remote_id=remote_id,
        )
        return _attachment(
            request,
            data,
            prefix="sfp-vpn",
            username=u["username"],
            ext="sswan",
            media_type="application/vnd.strongswan.profile",
        )

    @router.api_route("/vpn/android-guide.txt", methods=["GET", "HEAD"])
    async def download_android_vpn_guide(
        request: Request, user: str | None = None, use_lan: bool = False
    ) -> Response:
        vcfg, u, target_host, _ = _profile_context(user, use_lan)
        text = build_android_vpn_guide_text(
            server_host=target_host,
            psk=vcfg["psk"],
            username=u["username"],
            password=u["password"],
            dns_primary=vcfg.get("dns_primary") or vcfg.get("lan_ip") or detect_lan_ip(),
        )
        raw = text.encode("utf-8")
        return PlainTextResponse(
            content="" if request.method == "HEAD" else text,
            headers={"Cache-Control": "no-store", "Content-Length": str(len(raw))},
        )

    return router
