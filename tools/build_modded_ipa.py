#!/usr/bin/env python3
"""Build & jailbreak-sign a standalone modded IPA (`sfp-private-5261.ipa`) from the stock v5.26.1 IPA.

Embeds `@executable_path/Frameworks/SFPPrivate.dylib` (Core) and, by default,
`@executable_path/Frameworks/SFPPrivateAddons.dylib` (Addons) into `SIMS3_UNIVERSAL` via
`LC_LOAD_DYLIB`, applies verified static `ThumbnailCache` engine constants `(1, 0, 2, 12)`,
strips App Store `SC_Info`/`_CodeSignature`, updates `Info.plist`, and pseudo-signs the binaries
with `ldid` + preserved entitlements for jailbroken devices (AppSync Unified).

`MinimumOSVersion` is raised to the newest `LC_VERSION_MIN_IPHONEOS` of the embedded dylibs
(Core/Addons 2.x need iOS 8.0), so older devices refuse the install instead of crashing.
Hooks need Cydia Substrate on the device, as with the .deb tweaks.
"""

from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor
import os
from pathlib import Path
import plistlib
import shutil
import struct
import subprocess
import sys
import tempfile
import zipfile
import zlib

_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from sfp_server.cdn.converter import IM3M3G_MAGIC, build_arc0_bar, parse_arc0_bar

_THEOS_TOOLCHAIN = Path.home() / "theos" / "toolchain" / "linux" / "iphone"
_TOOLCHAIN_BIN = Path(os.environ.get("SFP_TOOLCHAIN_BIN", str(_THEOS_TOOLCHAIN / "bin")))
_TOOLCHAIN_ENV = {
    **os.environ,
    "LD_LIBRARY_PATH": (
        f"{_THEOS_TOOLCHAIN / 'compat_lib'}:{_THEOS_TOOLCHAIN / 'lib'}:"
        + os.environ.get("LD_LIBRARY_PATH", "")
    ).rstrip(":"),
}

MH_MAGIC = 0xFEEDFACE
LC_SEGMENT = 0x1
LC_LOAD_DYLIB = 0xC
LC_ID_DYLIB = 0xD
LC_CODE_SIGNATURE = 0x1D
LC_VERSION_MIN_IPHONEOS = 0x25

DEFAULT_EMBED_NAME = "@executable_path/Frameworks/SFPPrivate.dylib"
ADDONS_EMBED_NAME = "@executable_path/Frameworks/SFPPrivateAddons.dylib"
_APP_DIR = "Payload/SIMS3_UNIVERSAL.app/"
DEFAULT_DYLIB_CURRENT_VERSION = 0x00010803


IM4M3G_MAGIC = b"\xabIM4M3G\xbb\x0d\x0a\x1a\x0a"


def strip_im3m3g_top_mip(data: bytes, max_dim: int = 128) -> tuple[bytes, int, int]:
    """Losslessly drop top PVRTC4 mip-0 levels from an IM3M3G/IM4M3G texture down to `max_dim`.

    Returns `(possibly_stripped_bytes, bytes_saved, levels_dropped)`.
    Leaves non-IM3/IM4M3G, non-PVRTC4, paletted, non-power-of-two, or malformed data untouched.
    """
    if max_dim <= 0 or len(data) < 60:
        return data, 0, 0

    magic = data[:12]
    if magic == IM3M3G_MAGIC:
        pre = 12
    elif magic == IM4M3G_MAGIC:
        pre = 16
    else:
        return data, 0, 0

    comp, total_len, unc_len = struct.unpack_from("<BII", data, 12)
    if comp != 0 or total_len != unc_len or total_len < 13 or 12 + total_len != len(data):
        return data, 0, 0

    objs = data[21:-4]
    trailer = data[-4:]

    if len(objs) < 10:
        return data, 0, 0
    # Object headers are 5 bytes (<BI: otype, olen): Obj 0 (header), then Obj 1 (Image2D)
    o0_type, o0_len = struct.unpack_from("<BI", objs, 0)
    pos = 5 + o0_len
    if o0_type != 0 or pos + 5 > len(objs):
        return data, 0, 0

    o1_type, o1_len = struct.unpack_from("<BI", objs, pos)
    pos2 = pos + 5 + o1_len
    hdr_len = pre + 18
    if o1_type != 10 or o1_len < hdr_len or pos2 > len(objs):
        return data, 0, 0

    ob = objs[pos + 5 : pos2]
    fmt, is_pal, w, h, pal_len, pix_len = struct.unpack_from("<BBIIII", ob, pre)
    # PVRTC4 RGB (0x7C) / PVRTC4 RGBA (0x7D) without palette
    if fmt not in (0x7C, 0x7D) or is_pal != 0 or pal_len != 0:
        return data, 0, 0
    if w <= 0 or h <= 0 or (w & (w - 1)) != 0 or (h & (h - 1)) != 0:
        return data, 0, 0
    if hdr_len + pix_len != len(ob):
        return data, 0, 0

    # Verify full mip chain matches pix_len exactly before discarding any top mip
    mw, mh = w, h
    expected = 0
    while True:
        expected += (max(mw, 8) * max(mh, 8)) // 2
        if mw == 1 and mh == 1:
            break
        mw = max(1, mw // 2)
        mh = max(1, mh // 2)
    if expected != pix_len:
        return data, 0, 0

    pix_off = 0
    levels = 0
    new_w, new_h = w, h
    while max(new_w, new_h) > max_dim and new_w >= 16 and new_h >= 16:
        pix_off += (max(new_w, 8) * max(new_h, 8)) // 2
        new_w //= 2
        new_h //= 2
        levels += 1

    if levels == 0 or pix_off <= 0 or pix_off >= pix_len:
        return data, 0, 0

    new_pix = ob[hdr_len + pix_off :]
    new_ob = ob[:pre] + struct.pack("<BBIIII", fmt, 0, new_w, new_h, 0, len(new_pix)) + new_pix
    new_o1 = struct.pack("<BI", 10, len(new_ob)) + new_ob
    new_objs = objs[:pos] + new_o1 + objs[pos2:]
    new_total = 9 + len(new_objs) + 4
    out = magic + struct.pack("<BII", 0, new_total, new_total) + new_objs + trailer
    return out, max(0, len(data) - len(out)), levels


def _strip_cas_bar_worker(task: tuple[str, bytes, int]) -> tuple[str, bytes, int, int]:
    """ProcessPoolExecutor worker: strip top PVRTC4 mips inside an ARC0 CAS `.bar` archive."""
    fn, raw_bar, max_dim = task
    try:
        entries = parse_arc0_bar(raw_bar)
    except Exception:
        return fn, raw_bar, 0, 0

    changed = 0
    new_entries: list[tuple[str, bytes]] = []
    for name, payload in entries:
        stripped, _saved, levels = strip_im3m3g_top_mip(payload, max_dim=max_dim)
        if levels > 0:
            changed += 1
            new_entries.append((name, stripped))
        else:
            new_entries.append((name, payload))

    if changed == 0:
        return fn, raw_bar, 0, 0

    rebuilt = build_arc0_bar(new_entries, preset=6)
    if len(rebuilt) >= len(raw_bar):
        return fn, raw_bar, 0, 0
    return fn, rebuilt, len(raw_bar) - len(rebuilt), changed


def _read_dylib_current_version(raw: bytes, default: int = DEFAULT_DYLIB_CURRENT_VERSION) -> int:
    try:
        info = _parse_macho32(bytearray(raw))
    except ValueError:
        return default
    for off, cmd, cmdsize in info["cmds"]:
        if cmd == LC_ID_DYLIB and cmdsize >= 24:
            _str_off, _ts, cur_ver, _compat = struct.unpack_from("<4I", raw, off + 8)
            if cur_ver:
                return cur_ver
    return default

def _read_min_ios_version(raw: bytes) -> tuple[int, int, int] | None:
    """`LC_VERSION_MIN_IPHONEOS` of a 32-bit Mach-O as (major, minor, patch), if present."""
    try:
        info = _parse_macho32(bytearray(raw))
    except ValueError:
        return None
    for off, cmd, cmdsize in info["cmds"]:
        if cmd == LC_VERSION_MIN_IPHONEOS and cmdsize >= 16:
            ver = struct.unpack_from("<I", raw, off + 8)[0]
            return (ver >> 16, (ver >> 8) & 0xFF, ver & 0xFF)
    return None


def _parse_os_version(text: str) -> tuple[int, int, int]:
    parts = [int(x) for x in (str(text).split(".") + ["0", "0"])[:3] if x.isdigit() or x == "0"]
    while len(parts) < 3:
        parts.append(0)
    return (parts[0], parts[1], parts[2])


def _format_os_version(v: tuple[int, int, int]) -> str:
    return f"{v[0]}.{v[1]}" + (f".{v[2]}" if v[2] else "")


_FALLBACK_ENTITLEMENTS_XML = """<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
\t<key>application-identifier</key>
\t<string>5EZWG7R3SH.com.ea.sims3deluxe.ipad.inc</string>
\t<key>aps-environment</key>
\t<string>production</string>
\t<key>com.apple.developer.team-identifier</key>
\t<string>7TY2SGRF49</string>
\t<key>keychain-access-groups</key>
\t<array>
\t\t<string>5EZWG7R3SH.*</string>
\t</array>
</dict>
</plist>
"""


def _parse_macho32(buf: bytearray) -> dict:
    if len(buf) < 28:
        raise ValueError("Mach-O buffer too small")
    magic, cputype, cpusubtype, filetype, ncmds, sizeofcmds, flags = struct.unpack_from("<7I", buf, 0)
    if magic != MH_MAGIC:
        raise ValueError(f"Expected 32-bit Mach-O MH_MAGIC (0x{MH_MAGIC:x}), got 0x{magic:x}")

    pos = 28
    cmds: list[tuple[int, int, int]] = []
    min_sec_off = len(buf)
    text_vm = None
    text_foff = 0
    linkedit_off = None
    code_sig = None

    for _ in range(ncmds):
        if pos + 8 > len(buf):
            raise ValueError("Truncated Mach-O load command")
        cmd, cmdsize = struct.unpack_from("<2I", buf, pos)
        if cmdsize < 8 or pos + cmdsize > len(buf):
            raise ValueError(f"Invalid load command size {cmdsize} at 0x{pos:x}")
        cmds.append((pos, cmd, cmdsize))
        if cmd == LC_SEGMENT and cmdsize >= 56:
            segname = bytes(buf[pos + 8 : pos + 24]).split(b"\x00", 1)[0]
            vmaddr, vmsize, fileoff, filesize, _mx, _in, nsects, _fl = struct.unpack_from("<8I", buf, pos + 24)
            if segname == b"__TEXT":
                text_vm = vmaddr
                text_foff = fileoff
            elif segname == b"__LINKEDIT":
                linkedit_off = pos
            for s in range(nsects):
                sec_off = pos + 56 + s * 68
                if sec_off + 68 <= pos + cmdsize:
                    sec_fileoff = struct.unpack_from("<I", buf, sec_off + 40)[0]
                    if sec_fileoff > 0:
                        min_sec_off = min(min_sec_off, sec_fileoff)
        elif cmd == LC_CODE_SIGNATURE and cmdsize >= 16:
            dataoff, datasize = struct.unpack_from("<2I", buf, pos + 8)
            code_sig = (pos, cmdsize, dataoff, datasize)
        pos += cmdsize

    return {
        "ncmds": ncmds,
        "sizeofcmds": sizeofcmds,
        "cmds": cmds,
        "min_sec_off": min_sec_off,
        "text_vm": text_vm,
        "text_foff": text_foff,
        "linkedit_off": linkedit_off,
        "code_sig": code_sig,
    }


def inject_load_dylib_and_patch_macho32(
    raw: bytes,
    dylib_path: str = DEFAULT_EMBED_NAME,
    *,
    patch_thumb_constants: bool = True,
    dylib_current_version: int = DEFAULT_DYLIB_CURRENT_VERSION,
) -> tuple[bytes, dict]:
    """Strip existing `LC_CODE_SIGNATURE`, inject `LC_LOAD_DYLIB`, and apply static patches."""
    buf = bytearray(raw)
    info = _parse_macho32(buf)

    # Check if dylib already present
    for off, cmd, cmdsize in info["cmds"]:
        if cmd == LC_LOAD_DYLIB and cmdsize >= 24:
            str_off = struct.unpack_from("<I", buf, off + 8)[0]
            existing = bytes(buf[off + str_off : off + cmdsize]).split(b"\x00", 1)[0].decode("utf-8", "ignore")
            if existing == dylib_path:
                raise ValueError(f"Binary already links {dylib_path}")

    # 1. Strip LC_CODE_SIGNATURE if present so ldid -S can write a clean signature
    sig_stripped = False
    if info["code_sig"] is not None:
        sig_off, sig_cmdsz, sig_dataoff, sig_datasize = info["code_sig"]
        cmd_end = 28 + info["sizeofcmds"]
        tail_len = cmd_end - (sig_off + sig_cmdsz)
        if tail_len > 0:
            buf[sig_off : sig_off + tail_len] = buf[sig_off + sig_cmdsz : cmd_end]
        buf[cmd_end - sig_cmdsz : cmd_end] = b"\x00" * sig_cmdsz
        info["ncmds"] -= 1
        info["sizeofcmds"] -= sig_cmdsz
        struct.pack_into("<2I", buf, 16, info["ncmds"], info["sizeofcmds"])

        linkedit_off = info["linkedit_off"]
        if linkedit_off is not None and sig_off < linkedit_off:
            linkedit_off -= sig_cmdsz
        if linkedit_off is not None:
            le_vm, le_vmsz, le_foff, le_fsz = struct.unpack_from("<4I", buf, linkedit_off + 24)
            if le_foff < sig_dataoff <= le_foff + le_fsz:
                new_fsz = sig_dataoff - le_foff
                new_vmsz = max(0x1000, (new_fsz + 0xFFF) & ~0xFFF)
                struct.pack_into("<I", buf, linkedit_off + 28, new_vmsz)
                struct.pack_into("<I", buf, linkedit_off + 36, new_fsz)
        if sig_dataoff > 28 + info["sizeofcmds"] and sig_dataoff <= len(buf) and sig_dataoff + sig_datasize >= len(buf):
            del buf[sig_dataoff:]
        sig_stripped = True

    # 2. Append LC_LOAD_DYLIB command in header zero-padding
    name_bytes = dylib_path.encode("utf-8") + b"\x00"
    padded_name_len = (len(name_bytes) + 3) & ~3
    lc_cmdsize = 24 + padded_name_len
    insert_off = 28 + info["sizeofcmds"]
    if insert_off + lc_cmdsize > info["min_sec_off"]:
        raise ValueError(
            f"Not enough Mach-O header headroom: need {insert_off + lc_cmdsize}, min_sec_off={info['min_sec_off']}"
        )

    lc_bytes = struct.pack(
        "<6I",
        LC_LOAD_DYLIB,
        lc_cmdsize,
        24,                      # name offset
        2,                       # timestamp
        dylib_current_version,   # matches dylib LC_ID_DYLIB current_version
        0x00000000,              # compat_version 0.0.0 (accepts any dylib build)
    ) + name_bytes.ljust(padded_name_len, b"\x00")
    buf[insert_off : insert_off + lc_cmdsize] = lc_bytes
    info["ncmds"] += 1
    info["sizeofcmds"] += lc_cmdsize
    struct.pack_into("<2I", buf, 16, info["ncmds"], info["sizeofcmds"])

    # 3. Static ThumbnailCache engine budget patch (VM 0x00762150: maxRender 1->2, maxEvict 4->12)
    thumb_patched = False
    if patch_thumb_constants and info["text_vm"] is not None:
        foff = info["text_foff"] + (0x00762150 - info["text_vm"])
        if 0 <= foff and foff + 16 <= len(buf):
            vals = struct.unpack_from("<4I", buf, foff)
            if vals == (1, 0, 1, 4):
                struct.pack_into("<4I", buf, foff, 1, 0, 2, 12)
                thumb_patched = True

    return bytes(buf), {
        "sig_stripped": sig_stripped,
        "thumb_consts_patched": thumb_patched,
        "ncmds": info["ncmds"],
        "sizeofcmds": info["sizeofcmds"],
    }


def _find_tool(name: str) -> str:
    cand = _TOOLCHAIN_BIN / name
    if cand.is_file():
        return str(cand)
    found = shutil.which(name)
    if found:
        return found
    raise FileNotFoundError(f"Required signing tool not found: {name}")


def _should_drop_lite_entry(
    fn: str,
    *,
    strip_non_english: bool,
    strip_retina_ui: bool,
) -> bool:
    if strip_non_english:
        if "/published/strings/" in fn:
            rel = fn.split("/published/strings/", 1)[1]
            if rel and not rel.startswith("ENG_US/"):
                return True
        if ".lproj/" in fn:
            base = fn.split(".lproj/", 1)[0].rsplit("/", 1)[-1]
            if base not in ("en", "English", "Base"):
                return True
    if strip_retina_ui and "@2x" in fn:
        return True
    return False


def build_modded_ipa(
    stock_ipa: Path,
    dylib_path: Path,
    output_ipa: Path,
    *,
    addons_path: Path | None = None,
    lite: bool = False,
    strip_non_english: bool | None = None,
    strip_retina_ui: bool = False,
    tex_max_dim: int | None = None,
    map_max_dim: int | None = None,
    compress_level: int | None = None,
) -> dict:
    """Create a ready-to-install jailbreak-signed modded IPA from `stock_ipa` + `dylib_path`."""
    if not stock_ipa.is_file():
        raise FileNotFoundError(f"Stock IPA not found: {stock_ipa}")
    if not dylib_path.is_file():
        raise FileNotFoundError(f"Dylib not found: {dylib_path}")
    if addons_path is not None and not addons_path.is_file():
        raise FileNotFoundError(f"Addons dylib not found: {addons_path}")

    if strip_non_english is None:
        strip_non_english = lite
    if tex_max_dim is None:
        tex_max_dim = 128 if lite else 0
    if map_max_dim is None:
        map_max_dim = 512 if lite else 0
    if compress_level is None:
        compress_level = 9 if lite else 6

    ldid_bin = _find_tool("ldid")
    install_name_bin = _find_tool("install_name_tool")

    with tempfile.TemporaryDirectory(prefix="sfp_ipa_") as tmp_str:
        tmp = Path(tmp_str)
        stock_bin_path = tmp / "SIMS3_UNIVERSAL.orig"
        mod_bin_path = tmp / "SIMS3_UNIVERSAL"
        mod_dylib_path = tmp / "SFPPrivate.dylib"
        mod_addons_path = tmp / "SFPPrivateAddons.dylib"
        ent_path = tmp / "entitlements.xml"

        with zipfile.ZipFile(stock_ipa, "r") as zin:
            stock_bin_raw = zin.read("Payload/SIMS3_UNIVERSAL.app/SIMS3_UNIVERSAL")
            stock_plist_raw = zin.read("Payload/SIMS3_UNIVERSAL.app/Info.plist")

        stock_bin_path.write_bytes(stock_bin_raw)

        # Extract original entitlements via ldid -e (fall back to stock XML if needed)
        ent_res = subprocess.run([ldid_bin, "-e", str(stock_bin_path)], env=_TOOLCHAIN_ENV, capture_output=True)
        ent_xml = ent_res.stdout.decode("utf-8", "ignore").strip()
        if "<plist" not in ent_xml:
            ent_xml = _FALLBACK_ENTITLEMENTS_XML
        ent_path.write_text(ent_xml + "\n", encoding="utf-8")

        # Prepare embedded dylib with @executable_path/Frameworks/SFPPrivate.dylib install ID & ldid signature
        shutil.copy2(dylib_path, mod_dylib_path)
        subprocess.run(
            [install_name_bin, "-id", DEFAULT_EMBED_NAME, str(mod_dylib_path)],
            env=_TOOLCHAIN_ENV,
            check=True,
        )
        subprocess.run([ldid_bin, "-S", str(mod_dylib_path)], env=_TOOLCHAIN_ENV, check=True)
        if addons_path is not None:
            shutil.copy2(addons_path, mod_addons_path)
            subprocess.run(
                [install_name_bin, "-id", ADDONS_EMBED_NAME, str(mod_addons_path)],
                env=_TOOLCHAIN_ENV,
                check=True,
            )
            subprocess.run([ldid_bin, "-S", str(mod_addons_path)], env=_TOOLCHAIN_ENV, check=True)

        # Inject LC_LOAD_DYLIB (Core, then Addons) + static engine patches, then re-sign
        dylib_ver = _read_dylib_current_version(mod_dylib_path.read_bytes())
        patched_bin_raw, macho_meta = inject_load_dylib_and_patch_macho32(
            stock_bin_raw,
            DEFAULT_EMBED_NAME,
            dylib_current_version=dylib_ver,
        )
        if addons_path is not None:
            patched_bin_raw, addons_meta = inject_load_dylib_and_patch_macho32(
                patched_bin_raw,
                ADDONS_EMBED_NAME,
                patch_thumb_constants=False,
                dylib_current_version=_read_dylib_current_version(mod_addons_path.read_bytes()),
            )
            macho_meta = {**macho_meta, "ncmds": addons_meta["ncmds"], "sizeofcmds": addons_meta["sizeofcmds"]}
        mod_bin_path.write_bytes(patched_bin_raw)
        subprocess.run([ldid_bin, f"-S{ent_path}", str(mod_bin_path)], env=_TOOLCHAIN_ENV, check=True)

        # Verify Info.plist updates
        pl = plistlib.loads(stock_plist_raw)
        pl["EnableDLC"] = "YES"
        pl["CFBundleDisplayName"] = "Sims Private"
        pl["SFPPrivateEdition"] = True
        # Never advertise an older iOS than the embedded dylibs support
        min_os = _parse_os_version(pl.get("MinimumOSVersion") or "0")
        embedded = [mod_dylib_path] + ([mod_addons_path] if addons_path is not None else [])
        for dy in embedded:
            v = _read_min_ios_version(dy.read_bytes())
            if v and v > min_os:
                min_os = v
        pl["MinimumOSVersion"] = _format_os_version(min_os)
        if lite:
            pl["SFPPrivateLite"] = True
        mod_plist_raw = plistlib.dumps(pl, fmt=plistlib.FMT_XML)

        output_ipa.parent.mkdir(parents=True, exist_ok=True)
        tmp_ipa = tmp / "out.ipa"
        skipped = 0
        copied = 0
        dropped_lite = 0
        dropped_lite_raw_bytes = 0
        stripped_m3g_files = 0
        stripped_m3g_raw_bytes = 0
        stripped_cas_bars = 0
        stripped_cas_raw_bytes = 0
        bin_dt = (2026, 1, 1, 0, 0, 0)

        with zipfile.ZipFile(stock_ipa, "r") as zin:
            items = zin.infolist()
            cas_results: dict[str, bytes] = {}
            if tex_max_dim > 0:
                cas_tasks = [
                    (item.filename, zin.read(item.filename), tex_max_dim)
                    for item in items
                    if "/published.texture_pvrtc/textures_cas/" in item.filename
                    and item.filename.endswith(".bar")
                ]
                if cas_tasks:
                    workers = min(os.cpu_count() or 2, 8)
                    with ProcessPoolExecutor(max_workers=workers) as pool:
                        for fn, new_bar, saved_b, changed_n in pool.map(_strip_cas_bar_worker, cas_tasks):
                            cas_results[fn] = new_bar
                            if changed_n > 0 and saved_b > 0:
                                stripped_cas_bars += 1
                                stripped_cas_raw_bytes += saved_b

            with zipfile.ZipFile(
                tmp_ipa, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=compress_level
            ) as zout:
                for item in items:
                    fn = item.filename
                    if (
                        "/_CodeSignature/" in fn
                        or "/SC_Info/" in fn
                        or fn.endswith("/CodeResources")
                        or fn.endswith("/embedded.mobileprovision")
                    ):
                        skipped += 1
                        continue
                    if fn == "Payload/SIMS3_UNIVERSAL.app/SIMS3_UNIVERSAL":
                        bin_dt = item.date_time
                        continue
                    if fn in (
                        "Payload/SIMS3_UNIVERSAL.app/Info.plist",
                        "Payload/SIMS3_UNIVERSAL.app/Frameworks/SFPPrivate.dylib",
                        "Payload/SIMS3_UNIVERSAL.app/Frameworks/SFPPrivateAddons.dylib",
                    ):
                        continue
                    if _should_drop_lite_entry(
                        fn,
                        strip_non_english=strip_non_english,
                        strip_retina_ui=strip_retina_ui,
                    ):
                        dropped_lite += 1
                        dropped_lite_raw_bytes += item.file_size
                        continue

                    data = cas_results.get(fn)
                    if data is None:
                        data = zin.read(fn)
                        if tex_max_dim > 0 and "/published.texture_pvrtc/textures/" in fn and fn.endswith(".m3g"):
                            base_name = fn.rsplit("/", 1)[-1].lower()
                            is_map_tile = any(
                                kw in base_name for kw in ("town_opaque", "housemap", "townmap", "map_")
                            )
                            lim = map_max_dim if (is_map_tile and map_max_dim > 0) else tex_max_dim
                            new_data, saved_b, levels = strip_im3m3g_top_mip(data, max_dim=lim)
                            if levels > 0 and saved_b > 0:
                                data = new_data
                                stripped_m3g_files += 1
                                stripped_m3g_raw_bytes += saved_b

                    zi = zipfile.ZipInfo(fn, date_time=item.date_time)
                    if fn.endswith("/"):
                        zi.external_attr = 0o040755 << 16
                    else:
                        perm_bits = (item.external_attr >> 16) & 0o777
                        mode = 0o100755 if (perm_bits & 0o111) else 0o100644
                        zi.external_attr = mode << 16
                    if lite:
                        zi.compress_type = zipfile.ZIP_DEFLATED if len(data) > 0 else zipfile.ZIP_STORED
                    else:
                        zi.compress_type = zipfile.ZIP_STORED if item.compress_type == zipfile.ZIP_STORED else zipfile.ZIP_DEFLATED
                    zout.writestr(zi, data)
                    copied += 1

                zi_plist = zipfile.ZipInfo("Payload/SIMS3_UNIVERSAL.app/Info.plist", date_time=bin_dt)
                zi_plist.external_attr = 0o100644 << 16
                zi_plist.compress_type = zipfile.ZIP_DEFLATED
                zout.writestr(zi_plist, mod_plist_raw)

                zi_bin = zipfile.ZipInfo("Payload/SIMS3_UNIVERSAL.app/SIMS3_UNIVERSAL", date_time=bin_dt)
                zi_bin.external_attr = 0o100755 << 16
                zi_bin.compress_type = zipfile.ZIP_DEFLATED
                zout.writestr(zi_bin, mod_bin_path.read_bytes())

                zi_dy = zipfile.ZipInfo("Payload/SIMS3_UNIVERSAL.app/Frameworks/SFPPrivate.dylib", date_time=bin_dt)
                zi_dy.external_attr = 0o100755 << 16
                zi_dy.compress_type = zipfile.ZIP_DEFLATED
                zout.writestr(zi_dy, mod_dylib_path.read_bytes())

                if addons_path is not None:
                    zi_ad = zipfile.ZipInfo(_APP_DIR + "Frameworks/SFPPrivateAddons.dylib", date_time=bin_dt)
                    zi_ad.external_attr = 0o100755 << 16
                    zi_ad.compress_type = zipfile.ZIP_DEFLATED
                    zout.writestr(zi_ad, mod_addons_path.read_bytes())

        shutil.move(str(tmp_ipa), str(output_ipa))
        return {
            "output_ipa": str(output_ipa),
            "lite": bool(lite),
            "addons_embedded": addons_path is not None,
            "minimum_os": pl["MinimumOSVersion"],
            "size_bytes": output_ipa.stat().st_size,
            "copied_entries": copied,
            "stripped_sig_entries": skipped,
            "dropped_lite_entries": dropped_lite,
            "dropped_lite_raw_bytes": dropped_lite_raw_bytes,
            "stripped_m3g_files": stripped_m3g_files,
            "stripped_m3g_raw_bytes": stripped_m3g_raw_bytes,
            "stripped_cas_bars": stripped_cas_bars,
            "stripped_cas_raw_bytes": stripped_cas_raw_bytes,
            "macho": macho_meta,
        }


def main() -> int:
    parser = argparse.ArgumentParser(description="Build standalone modded & ldid-signed v5.26.1 Private Edition IPA.")
    parser.add_argument("--ipa", type=Path, required=True, help="Path to stock decrypted v5.26.1 IPA")
    parser.add_argument("--dylib", type=Path, default=_REPO_ROOT / "data" / "tweak" / "SFPPrivateCore.dylib",
                        help="Core dylib to embed (default: data/tweak/SFPPrivateCore.dylib)")
    parser.add_argument("--addons", type=Path, default=_REPO_ROOT / "data" / "tweak" / "SFPPrivateAddons.dylib",
                        help="Addons dylib to embed next to Core (default: data/tweak/SFPPrivateAddons.dylib)")
    parser.add_argument("--no-addons", action="store_true", help="Embed Core only")
    parser.add_argument("--output", type=Path, default=None, help="Output IPA path (auto-selects lite vs standard if omitted)")
    parser.add_argument("--lite", action="store_true", help="Build ultra-lightweight Lite IPA (English-only + mip-0 texture stripping)")
    parser.add_argument("--tex-max-dim", type=int, default=None, help="Max texture dimension before stripping top PVRTC4 mips (default 128 in --lite)")
    parser.add_argument("--map-max-dim", type=int, default=None, help="Max town map texture dimension in --lite (default 256)")
    parser.add_argument("--strip-retina-ui", action="store_true", help="Also drop @2x UI resources when building a Lite IPA")
    parser.add_argument("--compress-level", type=int, default=None, help="ZIP DEFLATE compression level (0-9)")
    args = parser.parse_args()

    out_path = args.output
    if out_path is None:
        fname = "sfp-private-5261-lite.ipa" if args.lite else "sfp-private-5261.ipa"
        out_path = _REPO_ROOT / "data" / "tweak" / fname

    res = build_modded_ipa(
        args.ipa,
        args.dylib,
        out_path,
        addons_path=None if args.no_addons else args.addons,
        lite=args.lite,
        strip_retina_ui=args.strip_retina_ui,
        tex_max_dim=args.tex_max_dim,
        map_max_dim=args.map_max_dim,
        compress_level=args.compress_level,
    )
    print(res)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
