#!/usr/bin/env python3
"""Add the SFP client to a decrypted v119 app and pack an IPA that is ready to be signed.

    tools/build_modern_ipa.py "assets/119.0.286149 (iOS)" data/ios/SFPModern.dylib data/ios/SFP-v119.ipa

The source app is only read. The result has no valid signature: sign it with your own Apple ID when
installing it (Sideloadly, AltStore, ...). It contains EA's game, so never publish it.
"""
from __future__ import annotations

import argparse
import plistlib
import struct
import sys
import zipfile
from pathlib import Path

DYLIB = "@executable_path/Frameworks/SFPModern.dylib"
MH_MAGIC_64 = 0xFEEDFACF
LC_SEGMENT_64, LC_LOAD_DYLIB, LC_CODE_SIGNATURE, LC_ENCRYPTION_INFO_64 = 0x19, 0xC, 0x1D, 0x2C
# Tied to EA's signature or the App Store copy
DROP = ("_CodeSignature/", "SC_Info/", "embedded.mobileprovision", "PlugIns/", "Extensions/", "Watch/")


def add_load_command(data: bytes, dylib: str = DYLIB) -> bytes:
    """Insert LC_LOAD_DYLIB into the free space after the load commands of a thin arm64 Mach-O."""
    if len(data) < 32 or struct.unpack_from("<I", data)[0] != MH_MAGIC_64:
        raise ValueError("not a thin 64-bit Mach-O")
    ncmds, size = struct.unpack_from("<II", data, 16)
    first = len(data)
    off = 32
    for _ in range(ncmds):
        cmd, n = struct.unpack_from("<II", data, off)
        if cmd == LC_ENCRYPTION_INFO_64 and struct.unpack_from("<I", data, off + 16)[0]:
            raise ValueError("the app is still encrypted; a decrypted copy is needed")
        if cmd == LC_LOAD_DYLIB:
            start = off + struct.unpack_from("<I", data, off + 8)[0]
            if data[start:off + n].split(b"\0")[0] == dylib.encode():
                raise ValueError("the client is already in this app")
        if cmd == LC_SEGMENT_64:
            for i in range(struct.unpack_from("<I", data, off + 64)[0]):
                at = struct.unpack_from("<I", data, off + 72 + 80 * i + 48)[0]
                if at:
                    first = min(first, at)
        off += n
    if off != 32 + size:
        raise ValueError("load commands are damaged")
    name = dylib.encode() + b"\0"
    total = (24 + len(name) + 7) & ~7
    if off + total > first or any(data[off:off + total]):
        raise ValueError("no room for another load command")
    cmd = struct.pack("<IIIIII", LC_LOAD_DYLIB, total, 24, 2, 0x10000, 0x10000) + name
    out = bytearray(data)
    out[off:off + total] = cmd.ljust(total, b"\0")
    struct.pack_into("<II", out, 16, ncmds + 1, size + total)
    return bytes(out)


def patch_info(raw: bytes, bundle_id: str | None, name: str | None) -> bytes:
    info = plistlib.loads(raw)
    # Home servers are plain http, often a bare IP address
    info["NSAppTransportSecurity"] = {"NSAllowsArbitraryLoads": True}
    info["NSLocalNetworkUsageDescription"] = "Needed to play on a server in your home network."
    if bundle_id:
        info["CFBundleIdentifier"] = bundle_id
    if name:
        info["CFBundleDisplayName"] = name
    return plistlib.dumps(info, fmt=plistlib.FMT_BINARY)


def build(source: Path, dylib: Path, out: Path, bundle_id: str | None, name: str | None) -> None:
    apps = list((source / "Payload").glob("*.app"))
    if len(apps) != 1:
        raise ValueError(f"expected one app in {source / 'Payload'}")
    app = apps[0]
    info = (app / "Info.plist").read_bytes()
    exe = plistlib.loads(info)["CFBundleExecutable"]
    changed = {"Info.plist": patch_info(info, bundle_id, name), exe: add_load_command((app / exe).read_bytes())}
    out.parent.mkdir(parents=True, exist_ok=True)
    part = out.with_name(out.name + ".part")
    try:
        with zipfile.ZipFile(part, "w", zipfile.ZIP_DEFLATED, compresslevel=1) as z:
            root = f"Payload/{app.name}/"
            for f in sorted(app.rglob("*")):
                rel = f.relative_to(app).as_posix()
                if not f.is_file() or rel.startswith(DROP):
                    continue
                item = zipfile.ZipInfo.from_file(f, root + rel)
                binary = rel == exe or rel.endswith(".dylib") or (f.parent.suffix == ".framework" and f.name == f.parent.stem)
                item.external_attr = (0o100755 if binary else 0o100644) << 16
                # The game's assets are packed already; compressing 2.7 GB again only costs minutes
                item.compress_type = zipfile.ZIP_DEFLATED if binary else zipfile.ZIP_STORED
                with z.open(item, "w", force_zip64=True) as dst:
                    if rel in changed:
                        dst.write(changed[rel])
                    else:
                        with f.open("rb") as src:
                            while chunk := src.read(1 << 20):
                                dst.write(chunk)
            item = zipfile.ZipInfo(root + "Frameworks/SFPModern.dylib", (2026, 1, 1, 0, 0, 0))
            item.external_attr = 0o100755 << 16
            item.compress_type = zipfile.ZIP_DEFLATED
            z.writestr(item, dylib.read_bytes())
        part.replace(out)
    finally:
        part.unlink(missing_ok=True)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("source", type=Path, help="folder that contains Payload/")
    ap.add_argument("dylib", type=Path)
    ap.add_argument("out", type=Path)
    ap.add_argument("--bundle-id", help="change the bundle id (installs beside the App Store game)")
    ap.add_argument("--name", help="change the name under the icon")
    a = ap.parse_args()
    try:
        build(a.source, a.dylib, a.out, a.bundle_id, a.name)
    except (OSError, ValueError, KeyError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    print(f"{a.out} ({a.out.stat().st_size / 1e6:.0f} MB, unsigned)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
