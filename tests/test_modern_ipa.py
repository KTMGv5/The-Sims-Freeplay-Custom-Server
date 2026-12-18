"""The v119 iPhone package: load command insertion and IPA packing."""
import plistlib
import struct
import sys
import zipfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
import build_modern_ipa as ipa  # noqa: E402


def macho(crypt: int = 0, text_at: int = 0x400) -> bytes:
    seg = struct.pack("<II16sQQQQIIII", 0x19, 72 + 80, b"__TEXT", 0, 0x1000, 0, 0x1000, 5, 5, 1, 0)
    seg += struct.pack("<16s16sQQIIIIIIII", b"__text", b"__TEXT", text_at, 16, text_at, 2, 0, 0, 0, 0, 0, 0)
    enc = struct.pack("<IIIIII", 0x2C, 24, 0, 0, crypt, 0)
    cmds = seg + enc
    head = struct.pack("<IIIIIIII", 0xFEEDFACF, 0x0100000C, 0, 2, 2, len(cmds), 0, 0)
    return (head + cmds).ljust(text_at, b"\0") + b"\x1f\x20\x03\xd5" * 4


def test_load_command_is_added_without_moving_code():
    raw = macho()
    out = ipa.add_load_command(raw)
    assert len(out) == len(raw) and out[0x400:] == raw[0x400:]
    n, size = struct.unpack_from("<II", out, 16)
    n0, size0 = struct.unpack_from("<II", raw, 16)
    assert n == n0 + 1 and (size - size0) % 8 == 0
    assert ipa.DYLIB.encode() in out[32 + size0:32 + size]
    with pytest.raises(ValueError, match="already"):
        ipa.add_load_command(out)


def test_encrypted_full_or_foreign_binaries_are_refused():
    with pytest.raises(ValueError, match="encrypted"):
        ipa.add_load_command(macho(crypt=1))
    with pytest.raises(ValueError, match="no room"):
        ipa.add_load_command(macho(text_at=32 + 152 + 24 + 8))
    with pytest.raises(ValueError, match="Mach-O"):
        ipa.add_load_command(b"MZ" + bytes(100))


def test_ipa_has_client_and_no_old_signature(tmp_path):
    app = tmp_path / "src" / "Payload" / "Game.app"
    (app / "_CodeSignature").mkdir(parents=True)
    (app / "_CodeSignature" / "CodeResources").write_text("old")
    (app / "embedded.mobileprovision").write_text("old")
    (app / "data.sb").write_bytes(b"asset")
    (app / "Game").write_bytes(macho())
    (app / "Info.plist").write_bytes(plistlib.dumps({"CFBundleExecutable": "Game", "CFBundleIdentifier": "a.b"}))
    lib = tmp_path / "c.dylib"
    lib.write_bytes(b"lib")
    out = tmp_path / "o.ipa"
    ipa.build(tmp_path / "src", lib, out, "x.y", None)
    with zipfile.ZipFile(out) as z:
        root = "Payload/Game.app/"
        assert sorted(z.namelist()) == sorted(root + n for n in ("data.sb", "Game", "Info.plist", "Frameworks/SFPModern.dylib"))
        info = plistlib.loads(z.read(root + "Info.plist"))
        assert info["CFBundleIdentifier"] == "x.y" and info["NSAppTransportSecurity"]["NSAllowsArbitraryLoads"]
        assert z.getinfo(root + "Game").external_attr >> 16 == 0o100755
    assert (app / "Game").read_bytes() == macho()
