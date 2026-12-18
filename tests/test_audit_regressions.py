"""Regression tests covering Phase 2-4 security, stability, alignment, and performance fixes."""

from __future__ import annotations

import asyncio
import ctypes
import io
import socket
import sqlite3
import struct
import zipfile
from pathlib import Path

import uvloop
from fastapi.testclient import TestClient
from PIL import Image

from sfp_server.app import create_app
from sfp_server.cdn.backport import SbinDoc, _read_v119_texture_overrides
from sfp_server.cdn.converter import (
    _ensure_premultiplied_rgba,
    _get_pvrtc_lib,
    convert_texturepack_v4_to_v3,
    encode_pvrtc_4bpp_level,
)
from sfp_server.cdn.sbin import (
    FNV1_32_OFFSET_BASIS,
    FNV1_32_PRIME,
    SBIN_V4_UNCOMPRESSED_BARG_PREFIX,
    fnv1_32,
    serialize_sbin,
)
from sfp_server.config import ServerSettings, strip_host_port
from sfp_server.proxy.dns import GameDnsServer
from sfp_server.proxy.gateway import _inject_forwarded_for, _is_public_passthrough_target
from sfp_server.storage import ServerStorage
from sfp_server.vpn.routes import is_local_or_vpn_client
from tools.apk_signer import ensure_signing_keypair, sign_apk_v1_v2, verify_apk_v2_signature


def _encode_strs(strs: list[str]) -> tuple[bytes, bytes]:
    cdat = bytearray()
    chdr = bytearray()
    for s in strs:
        raw = s.encode("utf-8")
        chdr.extend(struct.pack("<II", len(cdat), len(raw)))
        cdat.extend(raw)
        cdat.append(0)
    while len(cdat) % 4:
        cdat.append(0)
    return bytes(chdr), bytes(cdat)


def test_storage_wal_indexes_token_stripping_and_password_rotation(tmp_path: Path) -> None:
    db_path = tmp_path / "data" / "sfp_server.db"
    st = ServerStorage(db_path)
    try:
        conn = sqlite3.connect(str(db_path))
        try:
            mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
            assert str(mode).lower() == "wal"
            indexes = {
                row[0]
                for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='index'"
                ).fetchall()
            }
            assert "idx_cloudcell_members_device_info" in indexes
            assert "idx_adhoc_gifts_member_status" in indexes
            assert "idx_private_accounts_member_id" in indexes
            assert "idx_in_game_messages_status_member" in indexes
        finally:
            conn.close()

        acct = st.register_private_account(username="alice", password="secret123", display_name="Alice")
        orig_token = acct["auth_token"]
        assert orig_token

        # Non-login lookups must strip auth_token.
        got = st.get_private_account_by_id(acct["account_id"])
        assert got is not None and "auth_token" not in got
        assert all("auth_token" not in a for a in st.list_private_accounts())
        assert all("auth_token" not in f for f in st.list_private_friends(exclude_account_id=999999))

        # Password change must rotate auth_token and invalidate old token.
        st.update_private_account(acct["account_id"], new_password="newpassword99")
        assert st.get_private_account_by_token(orig_token) is None
        reauth = st.authenticate_private_account(username="alice", password="newpassword99")
        assert reauth is not None and reauth["auth_token"] != orig_token
    finally:
        st.close()


def test_vpn_and_admin_fail_closed_and_no_store_headers(tmp_path: Path) -> None:
    assert is_local_or_vpn_client(None) is False
    assert is_local_or_vpn_client("") is False
    assert is_local_or_vpn_client("192.168.1.50") is True
    assert is_local_or_vpn_client("127.0.0.1") is True
    assert is_local_or_vpn_client("8.8.8.8") is False

    cfg = ServerSettings(
        data_dir=tmp_path / "data",
        assets_dir=tmp_path / "assets",
        certs_dir=tmp_path / "certs",
    )
    app = create_app(cfg)

    with TestClient(app) as local_client:
        resp = local_client.get("/vpn/api/status")
        assert resp.status_code == 200
        assert "no-store" in resp.headers.get("cache-control", "").lower()

    with TestClient(app, client=("8.8.8.8", 44444)) as wan_client:
        assert wan_client.get("/vpn").status_code == 403
        assert wan_client.get("/admin").status_code == 403
        assert wan_client.get("/admin/api/overview").status_code == 403


def test_proxy_ssrf_guard_xff_sanitization_and_strip_host_port() -> None:
    assert strip_host_port("[::1]:8443") == "::1"
    assert strip_host_port("example.com:8080") == "example.com"
    assert ServerSettings().proxy_passthrough_unknown is False

    async def _run() -> None:
        assert await _is_public_passthrough_target("127.0.0.1", 443) is False
        assert await _is_public_passthrough_target("10.0.0.1", 443) is False
        assert await _is_public_passthrough_target("169.254.169.254", 80) is False
        assert await _is_public_passthrough_target("8.8.8.8", 22) is False
        assert await _is_public_passthrough_target("8.8.8.8", 443) is True

    asyncio.run(_run())

    raw_req = b"GET /test HTTP/1.1\r\nHost: 0036-connect.cloudcell.com\r\nX-Forwarded-For: 1.2.3.4\r\n\r\n"
    rewritten = _inject_forwarded_for(raw_req, "10.0.0.5")
    assert b"X-Forwarded-For: 1.2.3.4" not in rewritten
    assert b"X-Forwarded-For: 10.0.0.5\r\n" in rewritten


def test_pvrtc_non_square_rejected_and_c_helpers_parity() -> None:
    lib = _get_pvrtc_lib()
    rect = Image.new("RGBA", (16, 8), (255, 0, 0, 255))
    try:
        encode_pvrtc_4bpp_level(rect, has_alpha=False)
        raise AssertionError("Expected ValueError for non-square 16x8 PVRTC")
    except ValueError:
        pass

    out = ctypes.create_string_buffer((16 * 8) // 2)
    assert lib.encode_pvrtc_4bpp(rect.tobytes(), 16, 8, 0, out) == -1

    for sample in (b"", b"a", b"hello world" * 4, bytes(range(256))):
        py_h = FNV1_32_OFFSET_BASIS
        for b in sample:
            py_h = ((py_h * FNV1_32_PRIME) ^ b) & 0xFFFFFFFF
        assert fnv1_32(sample) == py_h
        if sample:
            assert lib.fnv1_32_buf(sample, len(sample)) == py_h

    straight = Image.frombytes(
        "RGBA",
        (2, 1),
        bytes([200, 100, 50, 128, 255, 255, 255, 0]),
    )
    pre = _ensure_premultiplied_rgba(straight)
    px = pre.tobytes()
    assert px[:4] == bytes([(200 * 128 + 127) // 255, (100 * 128 + 127) // 255, (50 * 128 + 127) // 255, 128])
    assert px[4:8] == b"\x00\x00\x00\x00"


def test_v3_texturepack_armv7_alignment_and_strict_ot1_fail_closed() -> None:
    # 1) Minimal v4 TexturePack -> v3 TexturePack ARMv7 alignment check (ot==0 off%4==2, ot in (1,2) off%4==0)
    img = Image.new("RGBA", (4, 4), (40, 80, 120, 255))
    png_buf = io.BytesIO()
    img.save(png_buf, format="PNG")
    v4_barg = SBIN_V4_UNCOMPRESSED_BARG_PREFIX + png_buf.getvalue()
    strs = [
        "", "ImageFormatType", "PNG", "TexturePack", "Version", "boxes", "Box",
        "name", "content_scale", "source_width", "source_height", "source_rect",
        "image", "dest_rect", "min_width", "min_height", "max_width", "max_height",
        "stream_texture", "patch_left", "patch_top", "patch_right", "patch_bottom",
        "mirror_x", "mirror_y", "repeat_texture", "Image", "format", "data",
        "width", "height", "Rectangle", "x", "y", "ui/test.png",
    ]
    chdr, cdat = _encode_strs(strs)
    s = {n: i for i, n in enumerate(strs)}
    stru = struct.pack("<HHH HHH HHH HHH", s["TexturePack"], 1, 2, s["Box"], 3, 19, s["Image"], 22, 4, s["Rectangle"], 26, 4)
    fiel = b"".join([
        struct.pack("<HHHH", 0, 0x000F, 0, 0),
        struct.pack("<HHHH", s["Version"], 0x0005, 0, 0),
        struct.pack("<HHHH", s["boxes"], 0x0011, 4, 0),
        struct.pack("<HHHH", s["name"], 0x000D, 0, 0),
        struct.pack("<HHHH", s["content_scale"], 0x0005, 4, 0),
        struct.pack("<HHHH", s["source_width"], 0x0005, 8, 0),
        struct.pack("<HHHH", s["source_height"], 0x0005, 12, 0),
        struct.pack("<HHHH", s["source_rect"], 0x000F, 16, 0),
        struct.pack("<HHHH", s["image"], 0x000F, 20, 0),
        struct.pack("<HHHH", s["dest_rect"], 0x000F, 24, 0),
        struct.pack("<HHHH", s["min_width"], 0x0005, 28, 0),
        struct.pack("<HHHH", s["min_height"], 0x0005, 32, 0),
        struct.pack("<HHHH", s["max_width"], 0x0005, 36, 0),
        struct.pack("<HHHH", s["max_height"], 0x0005, 40, 0),
        struct.pack("<HHHH", s["stream_texture"], 0x0009, 44, 0),
        struct.pack("<HHHH", s["patch_left"], 0x0005, 48, 0),
        struct.pack("<HHHH", s["patch_top"], 0x0005, 52, 0),
        struct.pack("<HHHH", s["patch_right"], 0x0005, 56, 0),
        struct.pack("<HHHH", s["patch_bottom"], 0x0005, 60, 0),
        struct.pack("<HHHH", s["mirror_x"], 0x0009, 64, 0),
        struct.pack("<HHHH", s["mirror_y"], 0x0009, 65, 0),
        struct.pack("<HHHH", s["repeat_texture"], 0x0009, 66, 0),
        struct.pack("<HHHH", s["format"], 0x0012, 0, 0),
        struct.pack("<HHHH", s["data"], 0x0016, 4, 0),
        struct.pack("<HHHH", s["width"], 0x0005, 8, 0),
        struct.pack("<HHHH", s["height"], 0x0005, 12, 0),
        struct.pack("<HHHH", s["x"], 0x0005, 0, 0),
        struct.pack("<HHHH", s["y"], 0x0005, 4, 0),
        struct.pack("<HHHH", s["width"], 0x0005, 8, 0),
        struct.pack("<HHHH", s["height"], 0x0005, 12, 0),
    ])
    data = bytearray()
    ohdr: list[int] = []
    ohdr.append((len(data) << 3) | 1); data.extend(b"\x00" * 16)
    ohdr.append((len(data) << 3) | 0); data.extend(struct.pack("<HII", 0, 0, 2))
    ohdr.append((len(data) << 3) | 2); data.extend(struct.pack("<III", 0x0000000F, 1, 3))
    ohdr.append((len(data) << 3) | 0)
    box = bytearray(70)
    struct.pack_into("<HIIIIIII", box, 0, 1, s["ui/test.png"], 1, 4, 4, 0xFFFFFFFF, 4, 0xFFFFFFFF)
    data.extend(box)
    ohdr.append((len(data) << 3) | 0); data.extend(struct.pack("<HIIII", 2, 0, 0, 4, 4))
    ohdr.append((len(data) << 3) | 2); data.extend(struct.pack("<IIH", 0x0000000D, 1, s["PNG"]))
    v4_raw = serialize_sbin(4, [
        (b"ENUM", struct.pack("<II", s["ImageFormatType"], 5)),
        (b"STRU", stru),
        (b"FIEL", fiel),
        (b"OHDR", b"".join(struct.pack("<I", v) for v in ohdr)),
        (b"DATA", bytes(data)),
        (b"CHDR", chdr),
        (b"CDAT", cdat),
        (b"BULK", struct.pack("<II", 0, len(v4_barg))),
        (b"BARG", v4_barg),
    ])
    v3_tp = convert_texturepack_v4_to_v3(v4_raw)
    doc = SbinDoc(v3_tp)
    for h in doc.ohdr:
        off, ot = h >> 3, h & 7
        if ot == 0:
            assert off % 4 == 2
        elif ot in (1, 2):
            assert off % 4 == 0

    # 2) Strict ot==1 unknown ftype in _read_v119_texture_overrides fails closed -> None
    strs2 = ["", "extra_unknown_key"]
    chdr2, cdat2 = _encode_strs(strs2)
    ot1_bad = struct.pack("<HH HHHH I", 1, 16, 1, 0x0077, 12, 0, 0)
    sbin_bad = serialize_sbin(4, [
        (b"OHDR", struct.pack("<I", (0 << 3) | 1)),
        (b"DATA", ot1_bad),
        (b"CHDR", chdr2),
        (b"CDAT", cdat2),
    ])
    assert _read_v119_texture_overrides(SbinDoc(sbin_bad), 0) is None


def test_apk_signer_16k_alignment_and_strict_v2_verification(tmp_path: Path) -> None:
    in_apk = tmp_path / "in.apk"
    out_apk = tmp_path / "out.apk"
    with zipfile.ZipFile(in_apk, "w") as zf:
        zf.writestr("AndroidManifest.xml", b"manifest", compress_type=zipfile.ZIP_DEFLATED)
        zf.writestr("classes.dex", b"dex\n035\x00" * 50, compress_type=zipfile.ZIP_DEFLATED)
        zf.writestr("lib/arm64-v8a/libtest.so", b"\x7fELF" + b"\x00" * 128, compress_type=zipfile.ZIP_STORED)

    key, cert = ensure_signing_keypair(tmp_path / "certs")
    sign_apk_v1_v2(in_apk, out_apk, key, cert)
    assert verify_apk_v2_signature(out_apk) is True

    raw = bytearray(out_apk.read_bytes())
    with zipfile.ZipFile(out_apk, "r") as zf:
        for zi in zf.infolist():
            if zi.filename.endswith(".so"):
                nl = int.from_bytes(raw[zi.header_offset + 26 : zi.header_offset + 28], "little")
                xl = int.from_bytes(raw[zi.header_offset + 28 : zi.header_offset + 30], "little")
                data_off = zi.header_offset + 30 + nl + xl
                assert data_off % 16384 == 0

    # Tampering signed APK content must invalidate v2 signature cleanly (False, no uncaught exception).
    tampered = tmp_path / "tampered.apk"
    raw[10] ^= 0xFF
    tampered.write_bytes(bytes(raw))
    assert verify_apk_v2_signature(tampered) is False


def test_android_smali_and_ios_tweak_hardening_markers() -> None:
    repo = Path(__file__).resolve().parent.parent
    client_smali = (
        repo / "android-tweak" / "smali" / "com" / "sfp" / "privateclient" / "SFPPrivateClient.smali"
    ).read_text(encoding="utf-8")
    assert 'invoke-static {p0, v0}, Lcom/sfp/privateclient/SFPPrivateClient;->matchesDomain' in client_smali
    assert ".field public static volatile sPendingLoginCallback:J" in client_smali
    assert ".method public static cancelPendingLogins()V" in client_smali
    panel = (
        repo / "android-tweak" / "java" / "com" / "sfp" / "privateclient" / "SFPPanel.java"
    ).read_text(encoding="utf-8")
    assert "a.isFinishing()" in panel

    hud_smali = (
        repo / "android-tweak" / "smali" / "com" / "sfp" / "privateclient" / "SFPPrivateClient$3.smali"
    ).read_text(encoding="utf-8")
    assert "Landroid/widget/TextView;->getContext()Landroid/content/Context;" in hud_smali

    store3 = (
        repo / "android-tweak" / "smali" / "com" / "ea" / "nimble" / "mtx" / "googleplay" / "SFPPlaytimeStore$3.smali"
    ).read_text(encoding="utf-8")
    assert "SFPPlaytimeStore;->sPurchaseInFlight:Z" in store3

    tweak_dir = repo / "tweak"
    ios_core_src = (tweak_dir / "SFPPrivateCore.m").read_text(encoding="utf-8")
    ios_addons_src = (tweak_dir / "SFPPrivateAddons.m").read_text(encoding="utf-8")
    ios_src = ios_core_src + "\n" + ios_addons_src
    assert "[[tx retain] autorelease]" in ios_core_src
    assert "[self setDelegate:nil]" in ios_core_src
    assert "status == 401" in ios_core_src
    assert "SFPAddonHost" in ios_core_src
    assert 'NSClassFromString(@"SFPAddonHost")' in ios_addons_src


def test_dns_server_runs_under_uvloop() -> None:
    def _build_query(qname: str, tx_id: int = 0x4242) -> bytes:
        labels = b"".join(bytes([len(p)]) + p.encode("ascii") for p in qname.split(".")) + b"\x00"
        return struct.pack("!6H", tx_id, 0x0100, 1, 0, 0, 0) + labels + struct.pack("!HH", 1, 1)

    async def _run() -> bytes:
        srv = GameDnsServer(bind_host="127.0.0.1", bind_port=0, target_ip="127.0.0.1")
        port = await srv.start()
        try:
            query = _build_query("0036-connect.cloudcell.com")
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sock.settimeout(2.0)
            try:
                await asyncio.to_thread(sock.sendto, query, ("127.0.0.1", port))
                reply, _ = await asyncio.to_thread(sock.recvfrom, 512)
                return reply
            finally:
                sock.close()
        finally:
            await srv.stop()

    reply = uvloop.run(_run())
    assert reply[:2] == b"\x42\x42"
    assert reply[-4:] == socket.inet_aton("127.0.0.1")
