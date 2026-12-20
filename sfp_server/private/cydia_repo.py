"""A flat Cydia/APT repo built from the tweak debs in data/tweak.

Members add `http://<server>/repo/` to Cydia once; after that Cydia lists new Core, Addons
and Legacy builds as ordinary upgrades. The index is rebuilt whenever a deb's mtime or
size changes, so copying a fresh build into data/tweak is all a release needs.

Plain http on purpose: iOS 5-10 cannot verify the Let's Encrypt chain Cloudflare serves.
"""

from __future__ import annotations

import bz2
import email.utils
import gzip
import hashlib
import io
import re
import tarfile
import threading
from pathlib import Path
from urllib.parse import quote

from .guard import _ar_members

# Served as debs/<name>; sfp-private.deb is a compat copy of Core and is left out so the
# repo never lists com.sfp.private.core twice.
REPO_DEBS = ("sfp-private-core.deb", "sfp-private-addons.deb", "sfp-private-ios5-7-legacy.deb")

# The logo Cydia shows in its source list.
REPO_ICON = Path(__file__).resolve().parent / "static" / "CydiaIcon.png"

CORE_PACKAGE = "com.sfp.private.core"
LEGACY_PACKAGE = "com.sfp.private.legacy"

_HOST_RE = re.compile(r"^[A-Za-z0-9.\-]+(:\d{1,5})?$|^\[[0-9A-Fa-f:.]+\](:\d{1,5})?$")


def read_deb_control(raw: bytes) -> str:
    """The control file of a .deb ("" if it has none)."""
    for name, data in _ar_members(raw) or ():
        if not name.startswith("control.tar"):
            continue
        try:
            with tarfile.open(fileobj=io.BytesIO(data), mode="r:*") as tf:
                for member in tf.getmembers():
                    if member.name.lstrip("./") == "control" and member.isfile():
                        fh = tf.extractfile(member)
                        return fh.read().decode("utf-8", "replace") if fh else ""
        except (tarfile.TarError, EOFError, OSError, ValueError):
            return ""
        return ""
    return ""


def repo_url_for_host(host_header: str, fallback_host: str) -> str:
    """`http://<host[:port]>/repo/` for the Host the client used (the port matters on LAN)."""
    host = (host_header or "").strip()
    if not _HOST_RE.match(host):
        host = fallback_host
    return f"http://{host}/repo/"


def cydia_share_url(repo_url: str, package: str = CORE_PACKAGE) -> str:
    """Opens Cydia, offers to add the repo if missing, then shows the package."""
    return (
        "cydia://url/https://cydia.saurik.com/api/share#?source="
        + quote(repo_url, safe=":/")
        + "&package="
        + quote(package, safe=".")
    )


class CydiaRepo:
    def __init__(self, tweak_dir: Path) -> None:
        self.tweak_dir = tweak_dir
        self._lock = threading.Lock()
        self._key: tuple = ()
        self._packages = b""

    def deb_path(self, filename: str) -> Path | None:
        if filename not in REPO_DEBS:
            return None
        p = self.tweak_dir / filename
        return p if p.is_file() else None

    def _stamp(self) -> tuple:
        out = []
        for name in REPO_DEBS:
            try:
                st = (self.tweak_dir / name).stat()
                out.append((name, st.st_mtime_ns, st.st_size))
            except OSError:
                out.append((name, 0, -1))
        return tuple(out)

    def packages(self) -> bytes:
        """The `Packages` index (uncompressed)."""
        key = self._stamp()
        with self._lock:
            if key == self._key:
                return self._packages
        stanzas: list[str] = []
        for name in REPO_DEBS:
            try:
                raw = (self.tweak_dir / name).read_bytes()
            except OSError:
                continue
            control = read_deb_control(raw).strip()
            if not control or not re.search(r"^Package:", control, re.M):
                continue
            # Folded continuation lines stay with their field; drop fields we recompute.
            lines = [
                ln for ln in control.splitlines()
                if not re.match(r"^(Filename|Size|MD5sum|SHA1|SHA256):", ln)
            ]
            lines += [
                f"Filename: debs/{name}",
                f"Size: {len(raw)}",
                f"MD5sum: {hashlib.md5(raw).hexdigest()}",
                f"SHA1: {hashlib.sha1(raw).hexdigest()}",
                f"SHA256: {hashlib.sha256(raw).hexdigest()}",
            ]
            stanzas.append("\n".join(lines) + "\n")
        data = "\n".join(stanzas).encode("utf-8")
        with self._lock:
            self._key = key
            self._packages = data
        return data

    def packages_gz(self) -> bytes:
        return gzip.compress(self.packages(), mtime=0)

    def packages_bz2(self) -> bytes:
        return bz2.compress(self.packages())

    def release(self) -> bytes:
        """`Release` with a Date and the index checksums (newer APT clients warn without them)."""
        files = {"Packages": self.packages(), "Packages.gz": self.packages_gz(), "Packages.bz2": self.packages_bz2()}
        lines = [
            "Origin: SFP Custom Server",
            "Label: SFP Custom Server",
            "Suite: stable",
            "Version: 1.0",
            "Codename: sfp",
            "Date: " + email.utils.formatdate(usegmt=True),
            "Architectures: iphoneos-arm",
            "Components: main",
            "Description: Tweaks for The Sims FreePlay Custom Server",
        ]
        for algo, field in (("md5", "MD5Sum"), ("sha256", "SHA256")):
            lines.append(f"{field}:")
            for name, data in files.items():
                lines.append(f" {hashlib.new(algo, data).hexdigest()} {len(data)} {name}")
        return ("\n".join(lines) + "\n").encode()
