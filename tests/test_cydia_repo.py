"""The /repo/ Cydia source built from the tweak debs, and the Update links that open it."""

from __future__ import annotations

import bz2
import gzip
import hashlib
import io
import tarfile
from pathlib import Path

from fastapi.testclient import TestClient

from sfp_server.app import create_app
from sfp_server.config import ServerSettings
from sfp_server.private.cydia_repo import cydia_share_url, repo_url_for_host

REPO = Path(__file__).resolve().parent.parent


def _cfg(tmp_path: Path) -> ServerSettings:
    return ServerSettings(
        data_dir=tmp_path / "data",
        assets_dir=tmp_path / "assets",
        certs_dir=tmp_path / "certs",
        routing_mode="multi_domain",
    )


def _write_deb(path: Path, package: str, version: str, extra: str = "") -> bytes:
    ctl = f"Package: {package}\nName: Test\nVersion: {version}\nArchitecture: iphoneos-arm\n{extra}".encode()
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        ti = tarfile.TarInfo("./control")
        ti.size = len(ctl)
        tf.addfile(ti, io.BytesIO(ctl))
    out = bytearray(b"!<arch>\n")
    for name, data in [(b"debian-binary", b"2.0\n"), (b"control.tar.gz", buf.getvalue()), (b"data.tar.gz", b"")]:
        out += name.ljust(16) + b"0".ljust(12) + b"0".ljust(6) + b"0".ljust(6) + b"100644".ljust(8)
        out += str(len(data)).encode().ljust(10) + b"`\n" + data
        if len(data) & 1:
            out += b"\n"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(bytes(out))
    return bytes(out)


def _parse(text: str) -> dict[str, dict[str, str]]:
    out = {}
    for stanza in text.strip().split("\n\n"):
        fields = dict(line.split(": ", 1) for line in stanza.splitlines())
        out[fields["Package"]] = fields
    return out


def test_repo_lists_core_addons_and_legacy(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    core = _write_deb(cfg.tweak_dir / "sfp-private-core.deb", "com.sfp.private.core", "2.6.13",
                      "Depends: mobilesubstrate, firmware (>= 8.0)\n")
    _write_deb(cfg.tweak_dir / "sfp-private-addons.deb", "com.sfp.private.addons", "2.6.13")
    _write_deb(cfg.tweak_dir / "sfp-private-ios5-7-legacy.deb", "com.sfp.private.legacy", "1.9.1")
    _write_deb(cfg.tweak_dir / "sfp-private.deb", "com.sfp.private.core", "2.6.13")  # compat copy: not listed
    with TestClient(create_app(cfg)) as client:
        # APT on a flat repo asks for ./Release and ./Packages.bz2
        rel = client.get("/repo/./Release")
        assert rel.status_code == 200 and "Architectures: iphoneos-arm" in rel.text
        plain = client.get("/repo/Packages").text
        pk = _parse(plain)
        assert set(pk) == {"com.sfp.private.core", "com.sfp.private.addons", "com.sfp.private.legacy"}
        c = pk["com.sfp.private.core"]
        assert c["Version"] == "2.6.13" and c["Depends"] == "mobilesubstrate, firmware (>= 8.0)"
        assert c["Filename"] == "debs/sfp-private-core.deb"
        assert c["Size"] == str(len(core)) and c["MD5sum"] == hashlib.md5(core).hexdigest()
        assert bz2.decompress(client.get("/repo/./Packages.bz2").content).decode() == plain
        assert gzip.decompress(client.get("/repo/Packages.gz").content).decode() == plain
        dl = client.get("/repo/./debs/sfp-private-core.deb")
        assert dl.status_code == 200 and dl.content == core
        assert "no-cache" in dl.headers["cache-control"]
        assert client.get("/repo/debs/sfp-private.deb").status_code == 404
        assert client.get("/repo/debs/../sfp_server.db").status_code == 404
        assert client.get("/repo/").status_code == 200

        # A new build in data/tweak shows up without a restart
        _write_deb(cfg.tweak_dir / "sfp-private-core.deb", "com.sfp.private.core", "2.6.14")
        assert _parse(client.get("/repo/Packages").text)["com.sfp.private.core"]["Version"] == "2.6.14"


def test_repo_url_keeps_the_port_and_rejects_junk_hosts() -> None:
    assert repo_url_for_host("192.168.1.5:8080", "fp.idobyte.com") == "http://192.168.1.5:8080/repo/"
    assert repo_url_for_host("evil.com/x?y", "fp.idobyte.com") == "http://fp.idobyte.com/repo/"
    assert cydia_share_url("http://fp.idobyte.com/repo/") == (
        "cydia://url/https://cydia.saurik.com/api/share#?source=http://fp.idobyte.com/repo/"
        "&package=com.sfp.private.core"
    )


def test_core_has_an_update_via_cydia_button() -> None:
    src = (REPO / "tweak" / "SFPPrivateCore.m").read_text()
    assert "Update via Cydia" in src and "cydia.saurik.com/api/share" in src
    assert '@"open_url"' in src  # announcements can carry the Cydia link


def test_repo_serves_a_logo(tmp_path: Path) -> None:
    with TestClient(create_app(_cfg(tmp_path))) as client:
        r = client.get("/repo/./CydiaIcon.png")
        assert r.status_code == 200 and r.headers["content-type"] == "image/png"
        assert r.content.startswith(b"\x89PNG\r\n\x1a\n")


def test_cydia_is_a_second_address_for_the_repo(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    core = _write_deb(cfg.tweak_dir / "sfp-private-core.deb", "com.sfp.private.core", "2.6.13")
    with TestClient(create_app(cfg)) as client:
        assert "/repo/" in client.get("/cydia").text
        for path in ("Packages", "./Packages.gz", "./Packages.bz2", "CydiaIcon.png"):
            r = client.get(f"/cydia/{path}")
            assert r.status_code == 200 and r.content == client.get(f"/repo/{path}").content
        assert client.get("/cydia/debs/sfp-private-core.deb").content == core
        assert client.get("/cydia/../secrets").status_code == 404
