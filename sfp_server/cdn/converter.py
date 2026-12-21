"""Clean-room asset format converters for The Sims FreePlay v5.26.1 (iOS).

Supports:
- Decoding Firemonkeys `.sba` (`SBIN v4` ASTC / ETC / raw) textures into Pillow RGBA images.
- Encoding Pillow RGBA images into native v5.26.1 `IM3M3G` `Image2D` `.m3g` textures with
  full mipmap chains using verified `Image2D::set` (`0xc9bba4`) & GL (`0xd47100`) formats:
  - `"pvrtc4"` (0.5 bytes/px — native iOS PowerVR SGX hardware compression, identical to IPA):
    - `0x7c` (`PVRTC 4bpp RGB`) for opaque square power-of-two textures (`>= 8x8`)
    - `0x7d` (`PVRTC 4bpp RGBA`) for alpha square power-of-two textures (`>= 8x8`)
    - Automatically falls back to `0x63`/`0x64` (`RGB888`/`RGBA8888`) for tiny (`< 8x8`) or
      non-square textures (iOS PowerVR SGX requires square PoT for PVRTC).
  - `"rgb24_rgba32"` (3–4 bytes/px — raw uncompressed fallback):
    - `0x63` (`RGB888`) for opaque textures
    - `0x64` (`RGBA8888`) for alpha textures
  - Note: Formats `0x65` (`RGB565`), `0x66` (`RGBA5551`), and `0x67` (`RGBA4444`) are NOT
    safe in v5.26.1 standalone `.m3g` files (`0xc9bba4` dereferences NULL `mip[0]` at
    `0xc9c608` for `0x65`, and skips pixel upload at `0xc9c910` for `0x66`/`0x67`).
- Reading and writing Firemonkeys `ARC0` (`.bar`) LZMA texture archives (4-byte aligned
  directory & payloads), converting inner `*.sba` textures to `*.m3g`.
"""

from __future__ import annotations

import ctypes
import io
import lzma
import os
import re
import struct
import subprocess
import threading
from pathlib import Path
from typing import Literal

from PIL import Image

from sfp_server.cdn.sbin import (
    _OT1_FIELD_SIZES,
    SBIN_V4_UNCOMPRESSED_BARG_PREFIX,
    _chunk_strings,
    _pack_strings,
    parse_sba_texture,
    parse_sbin_chunks,
    serialize_sbin,
)

IM3M3G_MAGIC = b"\xabIM3M3G\xbb\r\n\x1a\n"
IM4M3G_MAGIC = b"\xabIM4M3G\xbb\r\n\x1a\n"
ARC0_MAGIC = b"ARC0"

# Verified M3G Image2D format codes in SIMS3_UNIVERSAL v5.26.1 (0xc9bba4, 0xc9d2e4, 0xd47100)
M3G_FMT_RGB888 = 0x63
M3G_FMT_RGBA8888 = 0x64
M3G_FMT_PVRTC_RGB4 = 0x7C
M3G_FMT_PVRTC_RGBA4 = 0x7D

_ASTC_RE = re.compile(r"^ASTC_LDR_(\d+)x(\d+)$")

TextureMode = Literal["pvrtc4", "rgb24_rgba32", "compact16"]

_PVRTC_LIB: ctypes.CDLL | None = None
_PVRTC_LOCK = threading.Lock()


def _get_pvrtc_lib() -> ctypes.CDLL:
    """Load (or atomically compile on demand) the clean-room C PVRTC1 / asset helper library."""
    global _PVRTC_LIB
    if _PVRTC_LIB is not None:
        return _PVRTC_LIB
    with _PVRTC_LOCK:
        if _PVRTC_LIB is not None:
            return _PVRTC_LIB
        here = Path(__file__).resolve().parent
        so_path = here / "_pvrtc.so"
        c_path = here / "_pvrtc.c"
        if not so_path.is_file() or (
            c_path.is_file() and c_path.stat().st_mtime > so_path.stat().st_mtime
        ):
            tmp_so = here / f"_pvrtc.{os.getpid()}.{threading.get_ident()}.tmp.so"
            try:
                try:
                    subprocess.run(
                        [
                            "gcc",
                            "-O3",
                            "-march=native",
                            "-shared",
                            "-fPIC",
                            "-o",
                            str(tmp_so),
                            str(c_path),
                            "-lm",
                        ],
                        check=True,
                    )
                except subprocess.CalledProcessError:
                    subprocess.run(
                        ["gcc", "-O3", "-shared", "-fPIC", "-o", str(tmp_so), str(c_path), "-lm"],
                        check=True,
                    )
                os.replace(tmp_so, so_path)
            finally:
                try:
                    if tmp_so.exists():
                        tmp_so.unlink()
                except OSError:
                    pass
        lib = ctypes.CDLL(str(so_path))
        lib.encode_pvrtc_4bpp.argtypes = [
            ctypes.c_char_p,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_char_p,
        ]
        lib.encode_pvrtc_4bpp.restype = ctypes.c_int
        if hasattr(lib, "fnv1_32_buf"):
            lib.fnv1_32_buf.argtypes = [ctypes.c_char_p, ctypes.c_size_t]
            lib.fnv1_32_buf.restype = ctypes.c_uint32
        if hasattr(lib, "premultiply_rgba_buf"):
            lib.premultiply_rgba_buf.argtypes = [
                ctypes.c_char_p,
                ctypes.c_char_p,
                ctypes.c_size_t,
            ]
            lib.premultiply_rgba_buf.restype = None
        _PVRTC_LIB = lib
        return lib


def encode_pvrtc_4bpp_level(img: Image.Image, *, has_alpha: bool) -> bytes:
    """Encode a single square power-of-two (`>= 8x8`) RGBA image into PVRTC1 4bpp bytes."""
    rgba_img = img.convert("RGBA")
    w, h = rgba_img.size
    if w < 8 or w != h or (w & (w - 1)) != 0:
        raise ValueError(f"PVRTC 4bpp requires square power-of-two dimensions >= 8x8, got {w}x{h}")
    lib = _get_pvrtc_lib()
    out = ctypes.create_string_buffer((w * h) // 2)
    rc = lib.encode_pvrtc_4bpp(rgba_img.tobytes(), w, h, 1 if has_alpha else 0, out)
    if rc != 0:
        raise RuntimeError(f"encode_pvrtc_4bpp failed (rc={rc}) for {w}x{h}")
    return out.raw


def _is_pvrtc_compatible(w: int, h: int) -> bool:
    """Apple iOS PowerVR SGX requires PVRTC textures to be square power-of-two >= 8x8."""
    return w >= 8 and w == h and (w & (w - 1)) == 0


def decode_sba_to_pil(sba_bytes: bytes) -> Image.Image:
    """Decode a Firemonkeys `.sba` (`SBIN v4`) texture into a Pillow `RGBA` image."""
    fmt_name, width, height, raw = parse_sba_texture(sba_bytes)
    if width <= 0 or height <= 0:
        raise ValueError(f"Invalid .sba dimensions: {width}x{height}")

    m = _ASTC_RE.match(fmt_name)
    if m:
        import texture2ddecoder

        bw, bh = int(m.group(1)), int(m.group(2))
        # texture2ddecoder outputs BGRA bytes in top-down order (verified against IPA RGB888/PVRTC)
        bgra = texture2ddecoder.decode_astc(raw, width, height, bw, bh)
        return Image.frombytes("RGBA", (width, height), bgra, "raw", "BGRA")

    if fmt_name == "RGBA":
        return Image.frombytes("RGBA", (width, height), raw[: width * height * 4])
    if fmt_name == "RGB":
        return Image.frombytes("RGB", (width, height), raw[: width * height * 3]).convert("RGBA")
    if fmt_name in ("PNG", "JPEG"):
        return Image.open(io.BytesIO(raw)).convert("RGBA")
    if fmt_name in ("ETC_RGB", "ETC2_RGB", "ETC2_RGBA", "ETC2_RGB_A1"):
        import texture2ddecoder

        if fmt_name == "ETC_RGB":
            bgra = texture2ddecoder.decode_etc1(raw, width, height)
        elif fmt_name == "ETC2_RGB":
            bgra = texture2ddecoder.decode_etc2(raw, width, height)
        elif fmt_name == "ETC2_RGB_A1":
            bgra = texture2ddecoder.decode_etc2a1(raw, width, height)
        else:
            bgra = texture2ddecoder.decode_etc2a8(raw, width, height)
        return Image.frombytes("RGBA", (width, height), bgra, "raw", "BGRA")

    raise ValueError(f"Unsupported .sba ImageFormatType: {fmt_name}")


def _classify_alpha(img: Image.Image) -> Literal["opaque", "binary", "smooth"]:
    """Inspect the alpha channel of an RGBA image to pick the optimal pixel format."""
    alpha_band = img.getchannel("A")
    if alpha_band.getextrema()[0] == 255:
        return "opaque"
    # Check whether every pixel is strictly 0 or 255 (1-bit cutout alpha)
    alpha_bytes = alpha_band.tobytes()
    # Treat near-0 (<= 8) and near-255 (>= 247) as binary cutout only if no mid-tones exist
    for a in set(alpha_bytes):
        if 8 < a < 247:
            return "smooth"
    return "binary"


def _pack_mip_pixels(img: Image.Image, fmt: int) -> bytes:
    """Pack a single RGBA mipmap level into the target M3G Image2D pixel byte stream."""
    if fmt == M3G_FMT_RGB888:
        return img.convert("RGB").tobytes()
    if fmt == M3G_FMT_RGBA8888:
        return img.tobytes()
    raise ValueError(f"Unsupported M3G target format: 0x{fmt:02x}")


def _choose_m3g_format(img: Image.Image, mode: TextureMode) -> int:
    alpha_kind = _classify_alpha(img)
    w, h = img.size
    if mode in ("pvrtc4", "compact16"):
        if _is_pvrtc_compatible(w, h):
            return M3G_FMT_PVRTC_RGB4 if alpha_kind == "opaque" else M3G_FMT_PVRTC_RGBA4
        # Fallback for non-square or < 8x8 textures (never emit broken 0x65/0x66/0x67)
        return M3G_FMT_RGB888 if alpha_kind == "opaque" else M3G_FMT_RGBA8888
    if mode == "rgb24_rgba32":
        return M3G_FMT_RGB888 if alpha_kind == "opaque" else M3G_FMT_RGBA8888
    raise ValueError(f"Unsupported texture encoding mode: {mode!r}")


def encode_im3m3g_texture(
    rgba_img: Image.Image,
    *,
    mode: TextureMode = "pvrtc4",
    max_dim: int = 256,
) -> bytes:
    """Encode a Pillow RGBA image into a v5.26.1-compatible `IM3M3G` `Image2D` `.m3g` file.

    Generates a full mipmap chain down to `1x1` matching `SIMS3_UNIVERSAL` `0xc9bba4` &
    `0xc9d2e4`:
    - For `0x7c`/`0x7d` (PVRTC 4bpp), each mip level >= 8x8 is encoded at native size and
      the trailing `4x4`, `2x2`, `1x1` levels each store a 32-byte `8x8` PVRTC block,
      matching native IPA `published.texture_pvrtc/*.m3g` byte counts exactly
      (e.g. `128x128` -> `11008` bytes, `256x256` -> `43776` bytes).
    - For `0x63`/`0x64` (`RGB888`/`RGBA8888`), concatenates uncompressed mip levels to `1x1`.
    """
    img = rgba_img.convert("RGBA")
    w, h = img.size

    # Respect VRAM budget by downscaling oversized textures while keeping power-of-two ratio
    if max_dim > 0 and max(w, h) > max_dim:
        while max(w, h) > max_dim and (w > 1 or h > 1):
            w = max(1, w >> 1)
            h = max(1, h >> 1)
        img = img.resize((w, h), Image.Resampling.LANCZOS)

    fmt = _choose_m3g_format(img, mode)

    # Build full mipmap pyramid down to 1x1
    mip_buf = bytearray()
    mw, mh = w, h
    cur = img
    if fmt in (M3G_FMT_PVRTC_RGB4, M3G_FMT_PVRTC_RGBA4):
        has_alpha = fmt == M3G_FMT_PVRTC_RGBA4
        last_8x8_block = b""
        while True:
            if mw >= 8 and mh >= 8:
                blk = encode_pvrtc_4bpp_level(cur, has_alpha=has_alpha)
                mip_buf.extend(blk)
                if mw == 8 and mh == 8:
                    last_8x8_block = blk
            else:
                # 4x4, 2x2, 1x1 mips: PowerVR SGX minimum PVRTC block size is 8x8 (32 bytes).
                # SIMS3_UNIVERSAL 0xc9be70 reuses the 8x8 block for <=8 mips while keeping
                # the full 32-byte-per-level tail matching native IPA byte counts.
                if last_8x8_block:
                    mip_buf.extend(last_8x8_block)
                else:
                    mip_buf.extend(
                        encode_pvrtc_4bpp_level(cur.resize((8, 8), Image.Resampling.BILINEAR), has_alpha=has_alpha)
                    )
            if mw == 1 and mh == 1:
                break
            mw = max(1, mw >> 1)
            mh = max(1, mh >> 1)
            if mw >= 8 and mh >= 8:
                cur = img.resize((mw, mh), Image.Resampling.LANCZOS)
    else:
        while True:
            mip_buf.extend(_pack_mip_pixels(cur, fmt))
            if mw == 1 and mh == 1:
                break
            mw = max(1, mw >> 1)
            mh = max(1, mh >> 1)
            cur = img.resize((mw, mh), Image.Resampling.LANCZOS)

    pix_bytes = bytes(mip_buf)
    pix_len = len(pix_bytes)

    # Obj 0: M3G Header (12 bytes)
    obj0 = struct.pack("<BI", 0, 12) + b"\x01\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00"
    # Obj 1: Image2D (30-byte header + concatenated mipmap pixels)
    obj1_hdr = (
        b"\x00" * 12
        + struct.pack("<BBIIII", fmt, 0, w, h, 0, pix_len)
    )
    obj1 = struct.pack("<BI", 10, 30 + pix_len) + obj1_hdr + pix_bytes

    # Section 0: comp=0, total_len = unc_len = 9 + len(objs) + 4, trailer = u32(0)
    sec_len = 9 + len(obj0) + len(obj1) + 4
    sec_hdr = struct.pack("<BII", 0, sec_len, sec_len)
    return IM3M3G_MAGIC + sec_hdr + obj0 + obj1 + b"\x00\x00\x00\x00"


def convert_sba_to_m3g(
    sba_bytes: bytes,
    *,
    mode: TextureMode = "pvrtc4",
    max_dim: int = 256,
) -> bytes:
    """Convert a modern `.sba` ASTC/SBIN texture directly to a v5.26.1 `IM3M3G` `.m3g` texture."""
    img = decode_sba_to_pil(sba_bytes)
    return encode_im3m3g_texture(img, mode=mode, max_dim=max_dim)


def parse_arc0_bar(bar_bytes: bytes) -> list[tuple[str, bytes]]:
    """Decompress and unpack a Firemonkeys `ARC0` (`.bar`) LZMA archive."""
    if len(bar_bytes) < 17 or bar_bytes[:4] != ARC0_MAGIC:
        raise ValueError(f"Not an ARC0 .bar archive (magic={bar_bytes[:4]!r})")
    _comp_sz, raw_sz = struct.unpack_from("<II", bar_bytes, 4)
    # Reconstruct standard LZMA-alone header (5-byte props + u64 uncompressed_size + stream)
    lzma_alone = bar_bytes[12:17] + struct.pack("<Q", raw_sz) + bar_bytes[17:]
    raw = lzma.decompress(lzma_alone, format=lzma.FORMAT_ALONE)

    file_count = struct.unpack_from("<I", raw, 0)[0]
    entries: list[tuple[str, bytes]] = []
    pos = 4
    for _ in range(file_count):
        off, sz = struct.unpack_from("<II", raw, pos)
        name_len = raw[pos + 8]
        name = raw[pos + 9 : pos + 9 + name_len].decode("utf-8", errors="replace")
        entries.append((name, raw[off : off + sz]))
        pos = (pos + 9 + name_len + 3) & ~3
    return entries


def build_arc0_bar(entries: list[tuple[str, bytes]], *, preset: int = 3) -> bytes:
    """Pack `(filename, data)` entries into a 4-byte-aligned Firemonkeys `ARC0` LZMA `.bar`."""
    # Compute directory size first (4-byte file count + 4-byte-aligned dir entries)
    dir_size = 4
    encoded_names: list[bytes] = []
    for name, _payload in entries:
        nb = name.encode("utf-8")
        if len(nb) > 255:
            raise ValueError(f"ARC0 entry name too long ({len(nb)} > 255): {name}")
        encoded_names.append(nb)
        dir_size = (dir_size + 9 + len(nb) + 3) & ~3

    # Build directory and 4-byte-aligned payloads
    dir_buf = bytearray(struct.pack("<I", len(entries)))
    data_buf = bytearray()
    cur_off = dir_size

    for nb, (_name, payload) in zip(encoded_names, entries):
        dir_buf.extend(struct.pack("<IIB", cur_off, len(payload), len(nb)))
        dir_buf.extend(nb)
        rem = len(dir_buf) % 4
        if rem:
            dir_buf.extend(b"\x00" * (4 - rem))

        data_buf.extend(payload)
        drem = len(payload) % 4
        if drem:
            data_buf.extend(b"\x00" * (4 - drem))
        cur_off = dir_size + len(data_buf)

    raw_blob = bytes(dir_buf) + bytes(data_buf)
    # Compress using standard LZMA-alone, then strip the 8-byte uncompressed size field (bytes 5..13)
    lzma_alone = lzma.compress(raw_blob, format=lzma.FORMAT_ALONE, preset=preset)
    arc_lzma = lzma_alone[:5] + lzma_alone[13:]
    return ARC0_MAGIC + struct.pack("<II", len(arc_lzma), len(raw_blob)) + arc_lzma


def convert_bar_astc_to_m3g(
    bar_bytes: bytes,
    *,
    mode: TextureMode = "pvrtc4",
    max_dim: int = 256,
    lzma_preset: int = 3,
) -> bytes:
    """Convert all inner `*.sba` ASTC textures in an `ARC0` `.bar` archive into `*.m3g` textures."""
    in_entries = parse_arc0_bar(bar_bytes)
    out_entries: list[tuple[str, bytes]] = []
    for name, payload in in_entries:
        if name.lower().endswith(".sba"):
            m3g_name = name[:-4] + ".m3g"
            m3g_bytes = convert_sba_to_m3g(payload, mode=mode, max_dim=max_dim)
            out_entries.append((m3g_name, m3g_bytes))
        else:
            out_entries.append((name, payload))
    return build_arc0_bar(out_entries, preset=lzma_preset)


def lz4_decompress_block(src: bytes, *, uncompressed_size: int | None = None) -> bytes:
    """Decompress a raw LZ4 block (used by Firemonkeys `LZ4_Indexed8` sprite sheets)."""
    if uncompressed_size is not None and uncompressed_size > 0:
        try:
            import lz4.block as _lz4_block

            return _lz4_block.decompress(src, uncompressed_size=uncompressed_size)
        except Exception:
            pass
    out = bytearray()
    pos = 0
    n = len(src)
    while pos < n:
        token = src[pos]
        pos += 1
        lit_len = token >> 4
        if lit_len == 15:
            while pos < n:
                b = src[pos]
                pos += 1
                lit_len += b
                if b != 255:
                    break
        out.extend(src[pos : pos + lit_len])
        pos += lit_len
        if pos >= n or pos + 2 > n:
            break
        off = struct.unpack_from("<H", src, pos)[0]
        pos += 2
        if off == 0:
            break
        match_len = (token & 0x0F) + 4
        if (token & 0x0F) == 15:
            while pos < n:
                b = src[pos]
                pos += 1
                match_len += b
                if b != 255:
                    break
        start = len(out) - off
        if start < 0:
            raise ValueError(f"Invalid LZ4 back-reference offset {off} at out_len={len(out)}")
        if off >= match_len:
            out.extend(out[start : start + match_len])
        else:
            for i in range(match_len):
                out.append(out[start + i])
    return bytes(out)


def decode_lz4_indexed8_to_pil(blob: bytes, width: int, height: int) -> Image.Image:
    """Decode a Firemonkeys `LZ4_Indexed8` sprite/atlas blob into a premultiplied Pillow RGBA image."""
    max_uncomp = 1 + 1024 + max(0, width) * max(0, height)
    dec = lz4_decompress_block(blob, uncompressed_size=max_uncomp)
    if not dec:
        raise ValueError(f"Empty LZ4_Indexed8 stream ({width}x{height})")
    n_colors = dec[0] or 256
    pal_bytes = n_colors * 4
    expected = 1 + pal_bytes + width * height
    if len(dec) < expected:
        raise ValueError(
            f"LZ4_Indexed8 decompressed {len(dec)} bytes < expected {expected} ({width}x{height}, pal={n_colors})"
        )
    indices = dec[1 + pal_bytes : 1 + pal_bytes + width * height]
    pal = dec[1 : 1 + pal_bytes]
    if n_colors < 256:
        pal = pal + b"\x00" * ((256 - n_colors) * 4)
    p_img = Image.frombytes("P", (width, height), indices)
    p_img.putpalette(pal, rawmode="RGBA")
    return p_img.convert("RGBA")


def _ensure_premultiplied_rgba(img: Image.Image) -> Image.Image:
    """Return an `"RGBA"` copy with premultiplied RGB (`r, g, b <= a`).

    Avoids double-premultiplying already-premultiplied images (e.g. `LZ4_Indexed8`
    decodes): only full premultiplication runs when any semi-transparent pixel has
    straight-alpha RGB exceeding alpha (`max(r, g, b) > a + 2`).
    """
    rgba = img.convert("RGBA")
    raw = rgba.tobytes()
    npixels = rgba.width * rgba.height
    if npixels == 0:
        return rgba
    try:
        lib = _get_pvrtc_lib()
        if hasattr(lib, "premultiply_rgba_buf"):
            dst = ctypes.create_string_buffer(len(raw))
            lib.premultiply_rgba_buf(raw, dst, npixels)
            return Image.frombytes("RGBA", rgba.size, dst.raw)
    except Exception:
        pass

    buf = bytearray(raw)
    needs_premul = False
    for i in range(0, len(buf), 4):
        a = buf[i + 3]
        if 0 < a < 255 and (buf[i] > a + 2 or buf[i + 1] > a + 2 or buf[i + 2] > a + 2):
            needs_premul = True
            break

    if needs_premul:
        for i in range(0, len(buf), 4):
            a = buf[i + 3]
            if a == 0:
                buf[i] = buf[i + 1] = buf[i + 2] = 0
            elif a < 255:
                buf[i] = (buf[i] * a + 127) // 255
                buf[i + 1] = (buf[i + 1] * a + 127) // 255
                buf[i + 2] = (buf[i + 2] * a + 127) // 255
    else:
        for i in range(0, len(buf), 4):
            a = buf[i + 3]
            if a == 0:
                buf[i] = buf[i + 1] = buf[i + 2] = 0
            elif a < 255:
                if buf[i] > a:
                    buf[i] = a
                if buf[i + 1] > a:
                    buf[i + 1] = a
                if buf[i + 2] > a:
                    buf[i + 2] = a

    return Image.frombytes("RGBA", rgba.size, bytes(buf))


def _encode_pil_png(img: Image.Image) -> bytes:
    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=False)
    return buf.getvalue()


def convert_texturepack_v4_to_v3(
    data: bytes,
    *,
    allowed_names: set[str] | None = None,
    name_remap: dict[str, str] | None = None,
    extra_sprites: list[tuple[str, Image.Image]] | None = None,
) -> bytes:
    """Convert an `SBIN v4` TexturePack (`Box`/`Image`/`TexturePack`) to `SBIN v3` (`images` list).

    Supports both:
    - Single-sprite `LZ4_Indexed8` / `PNG` entries (e.g. `universal_dlc_streaming.sba`),
      transferred directly without re-encoding.
    - Shared-atlas `LZ4_Indexed8` sheets (e.g. `unlocks_hobby_*.sb`), decoding the atlas
      once, cropping each `Box` by `dest_rect`, adding a 2px transparent margin, and
      storing each sprite as a native v3 `Png` (`compression_format = 1`).
    - Optional `name_remap` (`{lower_src_name: target_name}`) and `extra_sprites`
      (`[(sprite_name, pil_rgba_image)]`) appended as native v3 `Png` entries.
    """
    ver, chunks = parse_sbin_chunks(data)
    if ver == 3:
        return data

    ch = {c.tag: c.payload for c in chunks}
    strs = _chunk_strings(ch)
    ohdr = ch[b"OHDR"]
    data_buf = ch[b"DATA"]
    bulk_buf = ch[b"BULK"]
    barg_buf = ch[b"BARG"]

    enums: dict[str, list[str]] = {}
    for name_i, obj_i in struct.iter_unpack("<II", ch.get(b"ENUM", b"")):
        o = struct.unpack_from("<I", ohdr, obj_i * 4)[0] >> 3
        _et, cnt = struct.unpack_from("<II", data_buf, o)
        enums[strs[name_i]] = [strs[idx] for idx in struct.unpack_from(f"<{cnt}H", data_buf, o + 8)]
    img_fmts = enums.get("ImageFormatType", [])

    stru = ch[b"STRU"]
    snames = [strs[struct.unpack_from("<H", stru, i)[0]] for i in range(0, len(stru), 6)]
    img_si = snames.index("Image") if "Image" in snames else -1

    # obj[2] is TexturePack.boxes array (find dynamically from obj[1] TexturePack struct)
    off1 = struct.unpack_from("<I", ohdr, 1 * 4)[0] >> 3
    _tp_si, _tp_ver, boxes_oid = struct.unpack_from("<HII", data_buf, off1)
    boxes_off = struct.unpack_from("<I", ohdr, boxes_oid * 4)[0] >> 3
    _et, box_cnt = struct.unpack_from("<II", data_buf, boxes_off)
    box_ids = struct.unpack_from(f"<{box_cnt}I", data_buf, boxes_off + 8)

    def read_rect(rid: int) -> tuple[int, int, int, int] | None:
        if rid == 0xFFFFFFFF:
            return None
        ro = struct.unpack_from("<I", ohdr, rid * 4)[0] >> 3
        return struct.unpack_from("<IIII", data_buf, ro + 2)

    def read_v4_bulk(bidx: int) -> bytes:
        bo, bs = struct.unpack_from("<II", bulk_buf, bidx * 8)
        raw = barg_buf[bo : bo + bs]
        if len(raw) < 16 or raw[:16] != SBIN_V4_UNCOMPRESSED_BARG_PREFIX:
            raise ValueError(
                f"Unexpected SBIN v4 BARG prefix in TexturePack bulk[{bidx}] (size={bs}, hdr={raw[:16].hex()})"
            )
        return raw[16:]

    # Cache decoded atlas images by bulk_idx so each sheet is decompressed once
    atlas_cache: dict[int, Image.Image] = {}

    # Extracted v3 Image entries:
    # (name, cscale, sw, sh, (rx, ry, rw, rh), margin, premul, cfmt, (pl, pt, pr, pb), mx, my, blob)
    v3_images: list[tuple] = []

    for bid in box_ids:
        boff = struct.unpack_from("<I", ohdr, bid * 4)[0] >> 3
        # Box struct (68 bytes after u16 struct_idx):
        # name(0), content_scale(4), sw(8), sh(12), srect(16), image(20), drect(24),
        # min_w(28), min_h(32), max_w(36), max_h(40), stream(44),
        # pl(48), pt(52), pr(56), pb(60), mx(64), my(65), rep(66)
        (
            _bsi,
            name_i,
            cscale,
            sw,
            sh,
            srect_id,
            img_id,
            drect_id,
        ) = struct.unpack_from("<HIIIIIII", data_buf, boff)
        pl, pt, pr, pb = struct.unpack_from("<IIII", data_buf, boff + 2 + 48)
        mx = data_buf[boff + 2 + 64]
        my = data_buf[boff + 2 + 65]

        name = strs[name_i]
        low_name = name.lower()
        if allowed_names is not None and low_name not in allowed_names:
            continue
        if img_id == 0xFFFFFFFF:
            continue
        out_name = name_remap.get(low_name, name) if name_remap else name

        ioff = struct.unpack_from("<I", ohdr, img_id * 4)[0] >> 3
        if struct.unpack_from("<H", data_buf, ioff)[0] != img_si:
            continue  # Skip VectorGraphic (SVG) entries unsupported by v5.26.1
        _isi, fmt_i, bidx, iw, ih = struct.unpack_from("<HIIII", data_buf, ioff)
        fmt_name = img_fmts[fmt_i] if 0 <= fmt_i < len(img_fmts) else ""

        srect = read_rect(srect_id) or (0, 0, sw, sh)
        drect = read_rect(drect_id) or (0, 0, iw, ih)
        dx, dy, dw, dh = drect

        is_full_image = (dx == 0 and dy == 0 and dw == iw and dh == ih)
        if is_full_image and fmt_name == "LZ4_Indexed8":
            blob = read_v4_bulk(bidx)
            v3_images.append(
                (out_name, min(255, max(1, cscale)), sw, sh, srect, 0, 1, 3, (pl, pt, pr, pb), mx, my, blob)
            )
        elif is_full_image and fmt_name in ("PNG", "JPEG"):
            blob = read_v4_bulk(bidx)
            cfmt = 1 if fmt_name == "PNG" else 2
            if fmt_name == "PNG":
                orig_rgba = Image.open(io.BytesIO(blob)).convert("RGBA")
                premul_rgba = _ensure_premultiplied_rgba(orig_rgba)
                if premul_rgba.tobytes() != orig_rgba.tobytes():
                    blob = _encode_pil_png(premul_rgba)
            v3_images.append(
                (out_name, min(255, max(1, cscale)), sw, sh, srect, 0, 1, cfmt, (pl, pt, pr, pb), mx, my, blob)
            )
        elif fmt_name == "LZ4_Indexed8":
            atlas = atlas_cache.get(bidx)
            if atlas is None:
                atlas = decode_lz4_indexed8_to_pil(read_v4_bulk(bidx), iw, ih)
                atlas_cache[bidx] = atlas
            crop = atlas.crop((dx, dy, dx + dw, dy + dh))
            # Pad with 2px transparent margin matching IPA v3 TexturePack layout
            margin = 2
            padded = Image.new("RGBA", (dw + margin * 2, dh + margin * 2), (0, 0, 0, 0))
            padded.paste(crop, (margin, margin))
            png_blob = _encode_pil_png(padded)
            v3_images.append(
                (out_name, min(255, max(1, cscale)), sw, sh, srect, margin, 1, 1, (pl, pt, pr, pb), mx, my, png_blob)
            )
        elif fmt_name in ("PNG", "JPEG"):
            atlas = atlas_cache.get(bidx)
            if atlas is None:
                atlas = Image.open(io.BytesIO(read_v4_bulk(bidx))).convert("RGBA")
                atlas_cache[bidx] = atlas
            crop = _ensure_premultiplied_rgba(atlas.crop((dx, dy, dx + dw, dy + dh)))
            margin = 2
            padded = Image.new("RGBA", (dw + margin * 2, dh + margin * 2), (0, 0, 0, 0))
            padded.paste(crop, (margin, margin))
            png_blob = _encode_pil_png(padded)
            v3_images.append(
                (out_name, min(255, max(1, cscale)), sw, sh, srect, margin, 1, 1, (pl, pt, pr, pb), mx, my, png_blob)
            )

    if extra_sprites:
        existing_low = {entry[0].lower() for entry in v3_images}
        for sp_name, pil_img in extra_sprites:
            if not sp_name or sp_name.lower() in existing_low:
                continue
            existing_low.add(sp_name.lower())
            rgba = _ensure_premultiplied_rgba(pil_img)
            sw, sh = rgba.size
            margin = 2
            padded = Image.new("RGBA", (sw + margin * 2, sh + margin * 2), (0, 0, 0, 0))
            padded.paste(rgba, (margin, margin))
            png_blob = _encode_pil_png(padded)
            v3_images.append(
                (sp_name, 1, sw, sh, (0, 0, sw, sh), margin, 1, 1, (0, 0, 0, 0), 0, 0, png_blob)
            )

    # Serialize exact IPA SBIN v3 TexturePack layout (matching unlocks_hobby_fashion.sb & universal_streaming.sb)
    str_to_idx: dict[str, int] = {}
    str_list: list[str] = []

    def intern(s: str) -> int:
        idx = str_to_idx.get(s)
        if idx is None:
            idx = len(str_list)
            if idx >= 0xFFFF:
                raise ValueError(f"SBIN TexturePack u16 string table overflow ({idx} >= 65535)")
            str_to_idx[s] = idx
            str_list.append(s)
        return idx

    intern("")
    s_cf = intern("CompressionFormat")
    s_image = intern("Image")
    s_name = intern("name")
    s_cscale = intern("content_scale")
    s_sw = intern("source_width")
    s_sh = intern("source_height")
    s_srect = intern("source_rect")
    s_margin = intern("margin")
    s_premul = intern("is_alpha_premultiplied")
    s_cfmt = intern("compression_format")
    s_pl = intern("patch_left")
    s_pt = intern("patch_top")
    s_pr = intern("patch_right")
    s_pb = intern("patch_bottom")
    s_mx = intern("mirror_x")
    s_my = intern("mirror_y")
    s_data = intern("data")
    s_rect = intern("Rectangle")
    s_x = intern("x")
    s_y = intern("y")
    s_w = intern("width")
    s_h = intern("height")
    s_images = intern("images")

    # Pre-intern sprite names, then enum values at the end (matches IPA ordering)
    name_indices = [intern(entry[0]) for entry in v3_images]
    e_lz4 = intern("Lz4")
    e_png = intern("Png")
    e_jpg = intern("Jpeg")
    e_idx8 = intern("Indexed8")

    # STRU & FIEL (100% identical to IPA unlocks_hobby_fashion.sb)
    stru_bytes = struct.pack("<HHH HHH", s_image, 1, 15, s_rect, 16, 4)
    fiel_bytes = b"".join(
        [
            struct.pack("<HHHH", 0, 0x000F, 0, 0),
            # STRU[0] Image (40 bytes)
            struct.pack("<HHHH", s_name, 0x000D, 0, 0),
            struct.pack("<HHHH", s_cscale, 0x0001, 2, 0),
            struct.pack("<HHHH", s_sw, 0x0004, 4, 0),
            struct.pack("<HHHH", s_sh, 0x0004, 6, 0),
            struct.pack("<HHHH", s_srect, 0x0010, 8, 1),
            struct.pack("<HHHH", s_margin, 0x0001, 16, 0),
            struct.pack("<HHHH", s_premul, 0x0009, 17, 0),
            struct.pack("<HHHH", s_cfmt, 0x0012, 20, 0),
            struct.pack("<HHHH", s_pl, 0x0004, 24, 0),
            struct.pack("<HHHH", s_pt, 0x0004, 26, 0),
            struct.pack("<HHHH", s_pr, 0x0004, 28, 0),
            struct.pack("<HHHH", s_pb, 0x0004, 30, 0),
            struct.pack("<HHHH", s_mx, 0x0009, 32, 0),
            struct.pack("<HHHH", s_my, 0x0009, 33, 0),
            struct.pack("<HHHH", s_data, 0x0016, 36, 0),
            # STRU[1] Rectangle (8 bytes)
            struct.pack("<HHHH", s_x, 0x0004, 0, 0),
            struct.pack("<HHHH", s_y, 0x0004, 2, 0),
            struct.pack("<HHHH", s_w, 0x0004, 4, 0),
            struct.pack("<HHHH", s_h, 0x0004, 6, 0),
        ]
    )

    out_data = bytearray()
    out_ohdr: list[int] = []
    out_bulk: list[tuple[int, int]] = []
    out_barg = bytearray()

    # obj[0]: root table {"images": obj[1]} (16 bytes)
    out_ohdr.append((0 << 3) | 1)
    out_data.extend(struct.pack("<HH HHHHI", 1, 16, s_images, 0x0011, 12, 0, 1))

    # obj[1]: array of obj_ids [2 .. 2+N-1]
    out_ohdr.append((len(out_data) << 3) | 2)
    out_data.extend(struct.pack("<II", 0x0000000F, len(v3_images)))
    for idx in range(len(v3_images)):
        out_data.extend(struct.pack("<I", 2 + idx))

    # Pad so ot == 0 Image structs start at off % 4 == 2 (base = off + 2 is 4-byte aligned on ARMv7)
    rem_img = len(out_data) % 4
    pad_img = (2 - rem_img) % 4
    if pad_img:
        out_data.extend(b"\x00" * pad_img)

    # obj[2 .. 2+N-1]: Image structs (each 2 + 40 + 2 pad = 44 bytes)
    for idx, (entry, ni) in enumerate(zip(v3_images, name_indices)):
        _name, cscale, sw, sh, (rx, ry, rw, rh), margin, premul, cfmt, (pl, pt, pr, pb), mx, my, blob = entry
        rem = len(out_barg) % 16
        if rem:
            out_barg.extend(b"\x00" * (16 - rem))
        boff = len(out_barg)
        out_barg.extend(blob)
        out_bulk.append((boff, len(blob)))

        out_ohdr.append((len(out_data) << 3) | 0)
        out_data.extend(
            struct.pack(
                "<HHBBHHHHHHBBHIHHHHBBHI",
                0,  # struct_idx = 0 (Image)
                ni,
                cscale & 0xFF,
                0,
                sw & 0xFFFF,
                sh & 0xFFFF,
                rx & 0xFFFF,
                ry & 0xFFFF,
                rw & 0xFFFF,
                rh & 0xFFFF,
                margin & 0xFF,
                premul & 0xFF,
                0,
                cfmt,
                pl & 0xFFFF,
                pt & 0xFFFF,
                pr & 0xFFFF,
                pb & 0xFFFF,
                mx & 0xFF,
                my & 0xFF,
                0,
                idx,  # bulk_idx
            )
        )
        out_data.extend(b"\x00\x00")  # pad 42 -> 44 bytes (preserving off % 4 == 2 stride)

    # Pad trailing BARG to 16 bytes
    rem = len(out_barg) % 16
    if rem:
        out_barg.extend(b"\x00" * (16 - rem))

    # Align ot == 2 enum array to 4-byte boundary on ARMv7
    rem_arr = len(out_data) % 4
    if rem_arr:
        out_data.extend(b"\x00" * (4 - rem_arr))

    # Final obj: CompressionFormat enum values array
    enum_oid = len(out_ohdr)
    out_ohdr.append((len(out_data) << 3) | 2)
    out_data.extend(struct.pack("<IIHHHH", 0x0000000D, 4, e_lz4, e_png, e_jpg, e_idx8))

    enum_bytes = struct.pack("<II", s_cf, enum_oid)

    chdr_bytes, cdat_bytes = _pack_strings(str_list)
    ohdr_bytes = b"".join(struct.pack("<I", v) for v in out_ohdr)
    bulk_bytes = b"".join(struct.pack("<II", o, s) for o, s in out_bulk)

    return serialize_sbin(
        3,
        [
            (b"ENUM", enum_bytes),
            (b"STRU", stru_bytes),
            (b"FIEL", fiel_bytes),
            (b"OHDR", ohdr_bytes),
            (b"DATA", bytes(out_data)),
            (b"CHDR", chdr_bytes),
            (b"CDAT", cdat_bytes),
            (b"BULK", bulk_bytes),
            (b"ALGN", b""),
            (b"BARG", bytes(out_barg)),
        ],
    )


def extract_v3_texturepack_sprite(tp_v3_bytes: bytes, sprite_name: str) -> Image.Image | None:
    """Decode a single named sprite from an `SBIN v3` TexturePack into an unpadded RGBA Pillow image."""
    ver, chunks = parse_sbin_chunks(tp_v3_bytes)
    if ver != 3:
        raise ValueError(f"Expected SBIN v3 TexturePack, got v{ver}")
    ch = {c.tag: c.payload for c in chunks}
    strs = _chunk_strings(ch)
    ohdr, data_buf, bulk_buf, barg_buf = ch[b"OHDR"], ch[b"DATA"], ch[b"BULK"], ch[b"BARG"]
    obj0_off = struct.unpack_from("<I", ohdr, 0)[0] >> 3
    fc = struct.unpack_from("<H", data_buf, obj0_off)[0]
    imgs_oid = 1
    pos0 = obj0_off + 4
    for _ in range(fc):
        k_idx, ft, voff, _fe = struct.unpack_from("<HHHH", data_buf, pos0)
        val_sz = _OT1_FIELD_SIZES.get(ft, 0)
        if val_sz == 0:
            break
        if strs[k_idx] == "images":
            imgs_oid = struct.unpack_from("<I", data_buf, obj0_off + voff)[0]
            break
        pos0 = obj0_off + ((voff + val_sz + 1) & ~1)
    arr_off = struct.unpack_from("<I", ohdr, imgs_oid * 4)[0] >> 3
    _et, cnt = struct.unpack_from("<II", data_buf, arr_off)
    img_oids = struct.unpack_from(f"<{cnt}I", data_buf, arr_off + 8)
    target = sprite_name.lower()

    for oid in img_oids:
        off = struct.unpack_from("<I", ohdr, oid * 4)[0] >> 3
        (_si, ni, _cs, _p1, sw, sh, _rx, _ry, rw, rh, margin, _pm, _p2, cfmt, _pl, _pt, _pr, _pb, _mx, _my, _p3, bidx) = struct.unpack_from(
            "<HHBBHHHHHHBBHIHHHHBBHI", data_buf, off
        )
        if strs[ni].lower() != target:
            continue
        bo, bs = struct.unpack_from("<II", bulk_buf, bidx * 8)
        blob = barg_buf[bo : bo + bs]
        if cfmt in (1, 2):
            img = Image.open(io.BytesIO(blob)).convert("RGBA")
        elif cfmt == 3:
            img = decode_lz4_indexed8_to_pil(blob, rw + margin * 2, rh + margin * 2)
        else:
            return None
        if margin and img.width >= rw + margin * 2 and img.height >= rh + margin * 2:
            img = img.crop((margin, margin, margin + rw, margin + rh))
        if (img.width, img.height) != (sw, sh) and sw > 0 and sh > 0:
            img = img.resize((sw, sh), Image.Resampling.LANCZOS)
        return img
    return None


def extract_v4_texturepack_sprites(tp_v4_bytes: bytes, wanted_names: set[str]) -> dict[str, Image.Image]:
    """Extract requested `wanted_names` (lowercase) from an `SBIN v4` TexturePack into RGBA Pillow images."""
    ver, chunks = parse_sbin_chunks(tp_v4_bytes)
    if ver != 4:
        raise ValueError(f"Expected SBIN v4 TexturePack, got v{ver}")
    ch = {c.tag: c.payload for c in chunks}
    strs = _chunk_strings(ch)
    ohdr, data_buf, bulk_buf, barg_buf = ch[b"OHDR"], ch[b"DATA"], ch[b"BULK"], ch[b"BARG"]
    enums: dict[str, list[str]] = {}
    for name_i, obj_i in struct.iter_unpack("<II", ch.get(b"ENUM", b"")):
        o = struct.unpack_from("<I", ohdr, obj_i * 4)[0] >> 3
        _et, cnt = struct.unpack_from("<II", data_buf, o)
        enums[strs[name_i]] = [strs[idx] for idx in struct.unpack_from(f"<{cnt}H", data_buf, o + 8)]
    img_fmts = enums.get("ImageFormatType", [])
    stru = ch[b"STRU"]
    snames = [strs[struct.unpack_from("<H", stru, i)[0]] for i in range(0, len(stru), 6)]
    img_si = snames.index("Image") if "Image" in snames else -1

    off1 = struct.unpack_from("<I", ohdr, 1 * 4)[0] >> 3
    _tp_si, _tp_ver, boxes_oid = struct.unpack_from("<HII", data_buf, off1)
    boxes_off = struct.unpack_from("<I", ohdr, boxes_oid * 4)[0] >> 3
    _et, box_cnt = struct.unpack_from("<II", data_buf, boxes_off)
    box_ids = struct.unpack_from(f"<{box_cnt}I", data_buf, boxes_off + 8)

    wanted_low = {w.lower() for w in wanted_names}
    atlas_cache: dict[int, Image.Image] = {}
    out: dict[str, Image.Image] = {}

    for bid in box_ids:
        boff = struct.unpack_from("<I", ohdr, bid * 4)[0] >> 3
        _bsi, ni, _cs, sw, sh, _sr, img_id, dr_id = struct.unpack_from("<HIIIIIII", data_buf, boff)
        low = strs[ni].lower()
        if low not in wanted_low or img_id == 0xFFFFFFFF:
            continue
        ioff = struct.unpack_from("<I", ohdr, img_id * 4)[0] >> 3
        if struct.unpack_from("<H", data_buf, ioff)[0] != img_si:
            continue
        _isi, fmt_i, bidx, iw, ih = struct.unpack_from("<HIIII", data_buf, ioff)
        fmt_name = img_fmts[fmt_i] if 0 <= fmt_i < len(img_fmts) else ""
        if dr_id == 0xFFFFFFFF:
            dx, dy, dw, dh = 0, 0, iw, ih
        else:
            dro = struct.unpack_from("<I", ohdr, dr_id * 4)[0] >> 3
            dx, dy, dw, dh = struct.unpack_from("<IIII", data_buf, dro + 2)

        bo, bs = struct.unpack_from("<II", bulk_buf, bidx * 8)
        raw_blob = barg_buf[bo : bo + bs]
        if len(raw_blob) >= 16 and raw_blob[:16] == SBIN_V4_UNCOMPRESSED_BARG_PREFIX:
            raw_blob = raw_blob[16:]

        atlas = atlas_cache.get(bidx)
        if atlas is None:
            if fmt_name == "RGBA" and len(raw_blob) >= iw * ih * 4:
                atlas = Image.frombytes("RGBA", (iw, ih), raw_blob[: iw * ih * 4])
            elif fmt_name == "LZ4_Indexed8":
                atlas = decode_lz4_indexed8_to_pil(raw_blob, iw, ih)
            elif fmt_name in ("PNG", "JPEG"):
                atlas = Image.open(io.BytesIO(raw_blob)).convert("RGBA")
            else:
                continue
            atlas_cache[bidx] = atlas

        crop = atlas.crop((dx, dy, dx + dw, dy + dh))
        if (crop.width, crop.height) != (sw, sh) and sw > 0 and sh > 0:
            crop = crop.resize((sw, sh), Image.Resampling.LANCZOS)
        out[low] = crop

    return out


def build_silent_mp3(frames: int = 1250) -> bytes:
    """Build a valid clean-room silent MPEG-2 Layer 3 (64 kbps, 24 kHz, Joint Stereo) MP3.

    Matches the exact MPEG-2 Layer 3 frame format used by v5.26.1's bundled iOS audio
    tracks (`0xFF 0xF3 0x84 0x64`, 192 bytes/frame) with a LAME/Xing `Info` CBR header
    in frame 0 and 1250 frames (~30 seconds) so iOS `AudioQueueOfflineRender` and
    `FMOD::Stream` decode and loop cleanly without SIGBUS on short stubs.
    """
    hdr = b"\xff\xf3\x84\x64"
    frame_size = 192
    n_frames = max(16, int(frames))
    total_bytes = n_frames * frame_size

    # Frame 0: 4B MPEG header + 17B stereo side-info (all zeros for MPEG-2) -> "Info" tag at offset 21
    frame0 = bytearray(frame_size)
    frame0[0:4] = hdr
    # Xing/LAME CBR "Info" tag: 'Info' + flags (0x00000003 = Frames | Bytes) + frame_count + byte_count
    frame0[21:25] = b"Info"
    struct.pack_into(">III", frame0, 25, 0x00000003, n_frames, total_bytes)

    silent_frame = hdr + (b"\x00" * (frame_size - 4))
    return bytes(frame0) + silent_frame * (n_frames - 1)


def unpack_arc0_bar(raw: bytes) -> list[tuple[str, bytes]]:
    """Unpack an `ARC0` LZMA `.bar` archive (5.26.1 or v119) into `(name, payload)` tuples."""
    if len(raw) < 17 or raw[:4] != ARC0_MAGIC:
        raise ValueError(f"Invalid ARC0 .bar header: {raw[:8]!r}")
    _comp_sz, uncomp_sz = struct.unpack_from("<II", raw, 4)
    props = raw[12:17]
    dec = lzma.decompress(props + struct.pack("<Q", uncomp_sz) + raw[17:], format=lzma.FORMAT_ALONE)
    if len(dec) < 4:
        raise ValueError("Truncated decompressed ARC0 .bar buffer")
    cnt = struct.unpack_from("<I", dec, 0)[0]
    pos = 4
    entries: list[tuple[str, bytes]] = []
    for _ in range(cnt):
        if pos + 9 > len(dec):
            raise ValueError("Truncated ARC0 directory table")
        off, sz = struct.unpack_from("<II", dec, pos)
        nlen = dec[pos + 8]
        if pos + 9 + nlen > len(dec):
            raise ValueError("Truncated ARC0 entry filename")
        name = dec[pos + 9 : pos + 9 + nlen].decode("ascii", errors="strict")
        pos = (pos + 9 + nlen + 3) & ~3
        if off + sz > len(dec):
            raise ValueError(f"Out-of-bounds ARC0 entry {name!r}: off={off} sz={sz} len={len(dec)}")
        entries.append((name, dec[off : off + sz]))
    return entries


def pack_arc0_bar(entries: list[tuple[str, bytes]]) -> bytes:
    """Pack `(name, payload)` tuples into an LZMA `ARC0` `.bar` container with 4-byte alignment."""
    dir_len = 4
    encoded: list[tuple[bytes, bytes]] = []
    for name, payload in entries:
        nb = name.encode("ascii")
        if len(nb) > 255:
            raise ValueError(f"ARC0 filename exceeds 255 bytes: {name!r}")
        encoded.append((nb, payload))
        dir_len += (9 + len(nb) + 3) & ~3

    cur_off = (dir_len + 3) & ~3
    dir_buf = bytearray(cur_off)
    struct.pack_into("<I", dir_buf, 0, len(encoded))

    pos = 4
    payload_buf = bytearray()
    for nb, payload in encoded:
        aligned_off = cur_off + len(payload_buf)
        struct.pack_into("<II", dir_buf, pos, aligned_off, len(payload))
        dir_buf[pos + 8] = len(nb)
        dir_buf[pos + 9 : pos + 9 + len(nb)] = nb
        pos = (pos + 9 + len(nb) + 3) & ~3
        payload_buf.extend(payload)
        rem = len(payload_buf) % 4
        if rem:
            payload_buf.extend(b"\x00" * (4 - rem))

    uncomp = bytes(dir_buf) + bytes(payload_buf)
    alone = lzma.compress(uncomp, format=lzma.FORMAT_ALONE)
    props = alone[:5]
    stream = alone[13:]
    return ARC0_MAGIC + struct.pack("<II", len(props) + len(stream), len(uncomp)) + props + stream


def convert_v119_cas_bar_to_5261(bar_bytes: bytes, *, max_dim: int = 256) -> tuple[bytes, set[str]]:
    """Convert a v119 ASTC `ARC0` `.bar` file into a 5.26.1 PVRTC4 `ARC0` `.bar` archive."""
    entries = unpack_arc0_bar(bar_bytes)
    out_entries: list[tuple[str, bytes]] = []
    out_names: set[str] = set()
    for name, payload in entries:
        if name.lower().endswith(".sba") and payload.startswith(b"SBIN"):
            m3g_name = name[:-4] + ".m3g"
            m3g_bytes = convert_sba_to_m3g(payload, mode="pvrtc4", max_dim=max_dim)
            out_entries.append((m3g_name, m3g_bytes))
            out_names.add(m3g_name.lower())
        else:
            out_entries.append((name, payload))
            out_names.add(name.lower())
    return pack_arc0_bar(out_entries), out_names


def build_empty_im4m3g(node_name: str = "placeholder") -> bytes:
    """Build a minimal valid clean-room `IM4M3G` scene containing an empty `Group` node."""
    obj0 = struct.pack("<BI", 0, 12) + b"\x01\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00"
    name_b = node_name.encode("ascii", errors="ignore") + b"\x00"
    # Group (type 9): Object3D (userID=0, im4_extra=0, animTracks=0, userParams=1),
    # Transformable (hasCT=0, hasGT=0), Node (rendering=1, picking=0, alpha=255, scope=-1, align=0),
    # Group (childCount=0).
    param_val = struct.pack("<II", 0, len(name_b)) + name_b
    group_body = (
        struct.pack("<IIII", 0, 0, 0, 1)
        + param_val
        + b"\x00"  # hasComponentTransform=0
        + b"\x00"  # hasGeneralTransform=0
        + b"\x01\x00\xff"  # rendering=1, picking=0, alphaFactor=255
        + b"\xff\xff\xff\xff"  # scope=-1
        + b"\x00"  # hasAlignment=0
        + b"\x00\x00\x00\x00"  # childCount=0
    )
    obj1 = struct.pack("<BI", 9, len(group_body)) + group_body
    sec_len = 9 + len(obj0) + len(obj1) + 4
    sec_hdr = struct.pack("<BII", 0, sec_len, sec_len)
    return IM4M3G_MAGIC + sec_hdr + obj0 + obj1 + b"\x00\x00\x00\x00"
