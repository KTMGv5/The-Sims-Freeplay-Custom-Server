"""Clean-room Firemonkeys SBIN v3/v4 binary serializer, downgrader, and manifest builder.

Reverse-engineered from `SIMS3_UNIVERSAL` v5.26.1 (`0x46de14`, `0x857b30`, `0xd93550`,
`0xd970cc`, `0xd98c78`, `0xd95430`, `0xda2258`, `0xd9eb88`):
- File header: `b"SBIN"` + `u32 version` (`3` for v5.26.1, `4` for modern builds)
- Sequential chunks: `ENUM`, `STRU`, `FIEL`, `OHDR`, `DATA`, `CHDR`, `CDAT`,
  and optionally `BULK`, `ALGN`, `BARG`.
  Each chunk has `<4s tag><u32 size><u32 fnv1_32(payload)><payload>[0..3 zero pad to 4B]`.
- `OHDR[obj_id]` encodes `(data_offset << 3) | obj_type`
  (`0` = struct, `1` = object/table, `2` = array).
- `SBIN v4` vs `SBIN v3` bulk blobs:
  `SBIN v4` prepends a 16-byte header (`00000000 ffffffff 00000000 00000000`) to every
  uncompressed `BULK` entry in `BARG`. Stripping that 16-byte prefix, repacking `BARG`
  on 16-byte boundaries with `ALGN`, updating `BULK` `(offset, size)` entries, setting
  version to `3`, and recomputing `fnv1_32` chunk CRCs converts `SBIN v4` to `SBIN v3`.
"""

from __future__ import annotations

import ctypes
import logging
import struct
import threading
from dataclasses import dataclass
from pathlib import Path

FNV1_32_OFFSET_BASIS = 0x811C9DC5
FNV1_32_PRIME = 0x01000193
SBIN_V4_UNCOMPRESSED_BARG_PREFIX = b"\x00\x00\x00\x00\xff\xff\xff\xff\x00\x00\x00\x00\x00\x00\x00\x00"

log = logging.getLogger(__name__)

_FNV1_C_FN = None
_FNV1_C_LOCK = threading.Lock()
_FNV1_C_INIT = False


def _get_fnv1_c():
    global _FNV1_C_FN, _FNV1_C_INIT
    if _FNV1_C_INIT:
        return _FNV1_C_FN
    with _FNV1_C_LOCK:
        if not _FNV1_C_INIT:
            so_path = Path(__file__).with_name("_pvrtc.so")
            if so_path.is_file():
                try:
                    lib = ctypes.CDLL(str(so_path))
                    if hasattr(lib, "fnv1_32_buf"):
                        lib.fnv1_32_buf.argtypes = [ctypes.c_char_p, ctypes.c_size_t]
                        lib.fnv1_32_buf.restype = ctypes.c_uint32
                        _FNV1_C_FN = lib.fnv1_32_buf
                except OSError:
                    _FNV1_C_FN = None
            _FNV1_C_INIT = True
    return _FNV1_C_FN


def fnv1_32(data: bytes) -> int:
    """Compute unsigned 32-bit FNV-1 hash (multiply then XOR) used by SBIN chunks."""
    if len(data) >= 32:
        fn = _get_fnv1_c()
        if fn is not None:
            buf = data if isinstance(data, bytes) else bytes(data)
            return int(fn(buf, len(buf)))
    h = FNV1_32_OFFSET_BASIS
    for b in data:
        h = ((h * FNV1_32_PRIME) ^ b) & 0xFFFFFFFF
    return h


def _pack_chunk(tag: bytes, payload: bytes, *, pad_to_4: bool = True) -> bytes:
    assert len(tag) == 4
    header = struct.pack("<4sII", tag, len(payload), fnv1_32(payload))
    if pad_to_4:
        rem = len(payload) % 4
        if rem:
            return header + payload + (b"\x00" * (4 - rem))
    return header + payload


@dataclass(frozen=True)
class SbinChunk:
    tag: bytes
    payload: bytes
    crc: int


def parse_sbin_chunks(data: bytes) -> tuple[int, list[SbinChunk]]:
    """Parse an `SBIN` binary buffer into `(version, chunks)`."""
    if len(data) < 8 or data[:4] != b"SBIN":
        raise ValueError(f"Not an SBIN buffer (magic={data[:4]!r})")
    version = struct.unpack_from("<I", data, 4)[0]
    pos = 8
    chunks: list[SbinChunk] = []
    while pos + 12 <= len(data):
        tag = data[pos : pos + 4]
        sz, crc = struct.unpack_from("<II", data, pos + 4)
        payload = data[pos + 12 : pos + 12 + sz]
        if len(payload) != sz:
            raise ValueError(f"Truncated SBIN chunk {tag!r}: got {len(payload)} of {sz} bytes")
        chunks.append(SbinChunk(tag=tag, payload=payload, crc=crc))
        pos += 12 + ((sz + 3) & ~3)
    return version, chunks


def serialize_sbin(version: int, chunks: list[tuple[bytes, bytes]]) -> bytes:
    """Serialize `(tag, payload)` chunks into an SBIN binary with valid FNV-1 CRCs.

    Automatically computes exact `ALGN` zero-padding before `BARG` so `BARG` payload
    begins on a 16-byte file boundary (matching native Firemonkeys SBIN layout).
    """
    out = bytearray(struct.pack("<4sI", b"SBIN", version))
    for i, (tag, payload) in enumerate(chunks):
        if tag == b"ALGN":
            # Compute padding so the following BARG payload starts on a 16-byte boundary:
            # after ALGN (12 + algn_len) and BARG header (12), offset % 16 == 0.
            algn_len = (16 - ((len(out) + 24) % 16)) % 16
            out.extend(_pack_chunk(b"ALGN", b"\x00" * algn_len, pad_to_4=True))
            continue
        is_last = i == len(chunks) - 1
        # SBIN v3 EOF check allows final chunk unpadded if already 4-byte aligned,
        # and pads intermediate chunks to 4-byte boundaries.
        out.extend(_pack_chunk(tag, payload, pad_to_4=(not is_last or (len(payload) % 4 == 0))))
    return bytes(out)


def downgrade_sbin_v4_to_v3(data: bytes) -> bytes:
    """Convert an `SBIN v4` asset (e.g. animation `.sb`) into `SBIN v3` for v5.26.1.

    If `data` is already `SBIN v3`, returns it unchanged.
    """
    version, chunks = parse_sbin_chunks(data)
    if version == 3:
        return data
    if version != 4:
        raise ValueError(f"Unsupported SBIN version {version} (expected 3 or 4)")

    chunk_map = {c.tag: c.payload for c in chunks}
    has_bulk = b"BULK" in chunk_map and b"BARG" in chunk_map

    new_bulk = b""
    new_barg = b""
    if has_bulk:
        bulk_raw = chunk_map[b"BULK"]
        barg_raw = chunk_map[b"BARG"]
        bulk_entries: list[tuple[int, int]] = []
        barg_buf = bytearray()

        for off, sz in struct.iter_unpack("<II", bulk_raw):
            blob = barg_raw[off : off + sz]
            if len(blob) < 16 or blob[:16] != SBIN_V4_UNCOMPRESSED_BARG_PREFIX:
                raise ValueError(
                    f"Unexpected SBIN v4 BARG prefix at offset {off} (size={sz}, hdr={blob[:16].hex()})"
                )
            stripped = blob[16:]
            # Align each entry in BARG to 16 bytes (matching IPA SBIN v3 animations)
            rem = len(barg_buf) % 16
            if rem:
                barg_buf.extend(b"\x00" * (16 - rem))
            new_off = len(barg_buf)
            barg_buf.extend(stripped)
            bulk_entries.append((new_off, len(stripped)))

        # Pad trailing BARG length to 16-byte multiple
        rem = len(barg_buf) % 16
        if rem:
            barg_buf.extend(b"\x00" * (16 - rem))

        new_bulk = b"".join(struct.pack("<II", o, s) for o, s in bulk_entries)
        new_barg = bytes(barg_buf)

    out_chunks: list[tuple[bytes, bytes]] = []
    saw_algn = False
    for c in chunks:
        if c.tag == b"BULK" and has_bulk:
            out_chunks.append((b"BULK", new_bulk))
        elif c.tag == b"ALGN":
            saw_algn = True
            out_chunks.append((b"ALGN", b""))
        elif c.tag == b"BARG" and has_bulk:
            if not saw_algn:
                out_chunks.append((b"ALGN", b""))
            out_chunks.append((b"BARG", new_barg))
        else:
            out_chunks.append((c.tag, c.payload))

    return normalize_animation_clip_extra_v3(serialize_sbin(3, out_chunks))


def normalize_animation_clip_extra_v3(
    data: bytes,
    *,
    clip_flag_overrides: dict[str, int] | None = None,
) -> bytes:
    """Convert v119 `AnimationClipExtra` structs in an SBIN v3 animation to v5.26.1 layout.

    v119 changed `AnimationClipExtra.repositionOffsetForward`/`repositionOffsetLeft` from
    `int32` (`ftype=5`) to `float32` (`ftype=10`) and replaced `repositionOffsetAngle`
    (`int32` at +16) with `repositionOffsetAngleAtStart`/`repositionOffsetAngleAtEnd`.
    v5.26.1 reads those fields as `int32` (`0x3f800000` -> 1B tiles!) and ignores the
    renamed angle fields, causing Sims to vanish or rotate sideways. Rewriting the first
    5 `FIEL` entries and first 20 payload bytes in place preserves all `OHDR`/`BULK` offsets.
    """
    version, chunks = parse_sbin_chunks(data)
    ch = {c.tag: c.payload for c in chunks}
    if not ({b"STRU", b"FIEL", b"OHDR", b"DATA", b"CHDR", b"CDAT"} <= ch.keys()):
        return data

    chdr = bytearray(ch[b"CHDR"])
    cdat = bytearray(ch[b"CDAT"])
    strs = [
        cdat[o : o + ln].decode("utf-8", errors="replace")
        for o, ln in struct.iter_unpack("<II", chdr)
    ]
    str_to_idx = {s: i for i, s in enumerate(strs)}

    stru = bytearray(ch[b"STRU"])
    fiel = bytearray(ch[b"FIEL"])
    ohdr = list(struct.iter_unpack("<I", ch[b"OHDR"]))
    data_buf = bytearray(ch[b"DATA"])

    ex_si: int | None = None
    ex_fs = 0
    ex_fc = 0
    clip_si: int | None = None
    clip_stride = 0
    clip_flds: dict[str, tuple[int, int]] = {}
    for idx in range(len(stru) // 6):
        ni, fs, fc = struct.unpack_from("<HHH", stru, idx * 6)
        sname = strs[ni] if ni < len(strs) else ""
        if sname == "AnimationClipExtra":
            ex_si, ex_fs, ex_fc = idx, fs, fc
        elif sname == "AnimationClip":
            clip_si = idx
            clip_end = 0
            for j in range(fs, fs + fc):
                fni, ft, fo, _fe = struct.unpack_from("<HHHH", fiel, j * 8)
                clip_flds[strs[fni]] = (ft, fo)
                clip_end = max(clip_end, fo + _OT1_FIELD_SIZES.get(ft, 4))
            clip_stride = (clip_end + 3) & ~3

    if ex_si is None:
        return data

    ex_flds: dict[str, tuple[int, int, int]] = {}
    for j in range(ex_fs, ex_fs + ex_fc):
        fni, ft, fo, _fe = struct.unpack_from("<HHHH", fiel, j * 8)
        ex_flds[strs[fni]] = (j, ft, fo)

    needs_schema_fix = (
        "repositionOffsetAngleAtStart" in ex_flds
        or ex_flds.get("repositionOffsetForward", (0, 0, 0))[1] == 10
        or ex_flds.get("repositionOffsetLeft", (0, 0, 0))[1] == 10
    )

    if not needs_schema_fix and not clip_flag_overrides:
        return data

    # Build clip_extra_oid -> clip_name map if clip_flag_overrides requested
    extra_oid_to_clip: dict[int, str] = {}
    if (
        clip_flag_overrides
        and clip_si is not None
        and clip_stride
        and "name" in clip_flds
        and "extra" in clip_flds
    ):
        name_fo = clip_flds["name"][1]
        extra_fo = clip_flds["extra"][1]
        for oid, (h,) in enumerate(ohdr):
            if (h & 7) != 2:
                continue
            off = h >> 3
            nxt = (ohdr[oid + 1][0] >> 3) if oid + 1 < len(ohdr) else len(data_buf)
            if off + 8 > nxt:
                continue
            et, cnt = struct.unpack_from("<II", data_buf, off)
            if (et & 0xFFFF) == 0x0010 and (et >> 16) == clip_si and cnt > 0:
                for i in range(cnt):
                    base = off + 8 + i * clip_stride
                    if base + max(name_fo + 2, extra_fo + 4) > nxt:
                        break
                    n_idx = struct.unpack_from("<H", data_buf, base + name_fo)[0]
                    e_oid = struct.unpack_from("<I", data_buf, base + extra_fo)[0]
                    cname = strs[n_idx] if n_idx < len(strs) else ""
                    if cname in clip_flag_overrides and e_oid != 0xFFFFFFFF:
                        extra_oid_to_clip[e_oid] = cname

    changed = False

    if needs_schema_fix and ex_fc >= 5:
        def _intern(text: str) -> int:
            idx = str_to_idx.get(text)
            if idx is not None:
                return idx
            # Strip trailing 4-byte zero pad before appending to CDAT? Keep safe: append at end!
            raw_b = text.encode("utf-8")
            off = len(cdat)
            cdat.extend(raw_b)
            cdat.append(0)
            chdr.extend(struct.pack("<II", off, len(raw_b)))
            idx = len(strs)
            strs.append(text)
            str_to_idx[text] = idx
            return idx

        # Read field offsets BEFORE mutating FIEL
        fwd_ft, fwd_fo = ex_flds.get("repositionOffsetForward", (0, 10, 8))[1:]
        left_ft, left_fo = ex_flds.get("repositionOffsetLeft", (0, 10, 12))[1:]
        ang_s_info = ex_flds.get("repositionOffsetAngleAtStart")
        ang_e_info = ex_flds.get("repositionOffsetAngleAtEnd")
        ang_orig_info = ex_flds.get("repositionOffsetAngle")

        for oid, (h,) in enumerate(ohdr):
            if (h & 7) != 0:
                continue
            off = h >> 3
            nxt = (ohdr[oid + 1][0] >> 3) if oid + 1 < len(ohdr) else len(data_buf)
            if off + 22 > nxt:
                continue
            si = struct.unpack_from("<H", data_buf, off)[0]
            if si != ex_si:
                continue
            base = off + 2
            blend = struct.unpack_from("<f", data_buf, base + 0)[0]
            flags = struct.unpack_from("<I", data_buf, base + 4)[0]
            if oid in extra_oid_to_clip:
                flags |= int(clip_flag_overrides[extra_oid_to_clip[oid]])

            fwd_v = (
                struct.unpack_from("<f", data_buf, base + fwd_fo)[0]
                if fwd_ft == 10
                else float(struct.unpack_from("<i", data_buf, base + fwd_fo)[0])
            )
            left_v = (
                struct.unpack_from("<f", data_buf, base + left_fo)[0]
                if left_ft == 10
                else float(struct.unpack_from("<i", data_buf, base + left_fo)[0])
            )
            # Prefer AtEnd: v5.26.1's single repositionOffsetAngle is applied when the clip
            # finishes (rebase at clip end), matching v119's AtEnd; AtStart only covers
            # clips that rotate purely on entry.
            ang_v = 0.0
            if ang_e_info is not None and base + ang_e_info[2] + 4 <= nxt:
                v_end = struct.unpack_from("<f", data_buf, base + ang_e_info[2])[0]
                if v_end != 0.0:
                    ang_v = v_end
            if ang_v == 0.0 and ang_s_info is not None and base + ang_s_info[2] + 4 <= nxt:
                ang_v = struct.unpack_from("<f", data_buf, base + ang_s_info[2])[0]
            if ang_v == 0.0 and ang_orig_info is not None and base + ang_orig_info[2] + 4 <= nxt:
                ang_v = (
                    struct.unpack_from("<f", data_buf, base + ang_orig_info[2])[0]
                    if ang_orig_info[1] == 10
                    else float(struct.unpack_from("<i", data_buf, base + ang_orig_info[2])[0])
                )

            if any(abs(v - round(v)) > 1e-3 for v in (fwd_v, left_v, ang_v)):
                log.debug(
                    "AnimationClipExtra oid=%d lossy reposition fwd=%.3f left=%.3f angle=%.3f",
                    oid, fwd_v, left_v, ang_v,
                )
            struct.pack_into(
                "<fIiii",
                data_buf,
                base,
                blend,
                flags,
                int(round(fwd_v)),
                int(round(left_v)),
                int(round(ang_v)),
            )
            if base + 20 < nxt:
                data_buf[base + 20 : nxt] = b"\x00" * (nxt - (base + 20))
            changed = True

        # Rewrite first 5 FIEL entries for AnimationClipExtra to exact v5.26.1 schema
        v3_spec = (
            (_intern("blendTime"), 10, 0, 0),
            (_intern("flags"), 19, 4, 0),
            (_intern("repositionOffsetForward"), 5, 8, 0),
            (_intern("repositionOffsetLeft"), 5, 12, 0),
            (_intern("repositionOffsetAngle"), 5, 16, 0),
        )
        for i, (fni, ft, fo, fe) in enumerate(v3_spec):
            struct.pack_into("<HHHH", fiel, (ex_fs + i) * 8, fni, ft, fo, fe)
        struct.pack_into("<H", stru, ex_si * 6 + 4, 5)
        changed = True
    elif extra_oid_to_clip and clip_flag_overrides and "flags" in ex_flds:
        flags_fo = ex_flds["flags"][2]
        for oid, cname in extra_oid_to_clip.items():
            off = ohdr[oid][0] >> 3
            flags = struct.unpack_from("<I", data_buf, off + 2 + flags_fo)[0]
            new_flags = flags | int(clip_flag_overrides[cname])
            if new_flags != flags:
                struct.pack_into("<I", data_buf, off + 2 + flags_fo, new_flags)
                changed = True

    if not changed:
        return data

    crem = len(cdat) % 4
    if crem:
        cdat.extend(b"\x00" * (4 - crem))

    out_chunks: list[tuple[bytes, bytes]] = []
    for c in chunks:
        if c.tag == b"STRU":
            out_chunks.append((b"STRU", bytes(stru)))
        elif c.tag == b"FIEL":
            out_chunks.append((b"FIEL", bytes(fiel)))
        elif c.tag == b"DATA":
            out_chunks.append((b"DATA", bytes(data_buf)))
        elif c.tag == b"CHDR":
            out_chunks.append((b"CHDR", bytes(chdr)))
        elif c.tag == b"CDAT":
            out_chunks.append((b"CDAT", bytes(cdat)))
        elif c.tag == b"ALGN":
            out_chunks.append((b"ALGN", b""))
        else:
            out_chunks.append((c.tag, c.payload))
    return serialize_sbin(version, out_chunks)


def parse_sba_texture(data: bytes) -> tuple[str, int, int, bytes]:
    """Parse an `SBIN v4` `.sba` texture container and return `(format_name, width, height, mip0_bytes)`.

    Dynamically reads the file's own `ImageFormatType` enum table from `ENUM`/`CHDR`/`CDAT`
    so all ASTC block sizes (`ASTC_LDR_4x4` .. `ASTC_LDR_12x12`) and raw formats decode
    accurately without hardcoded enum indices.
    """
    version, chunks = parse_sbin_chunks(data)
    ch = {c.tag: c.payload for c in chunks}
    for req in (b"CHDR", b"CDAT", b"OHDR", b"DATA", b"BULK", b"BARG"):
        if req not in ch:
            raise ValueError(f"Missing required SBIN chunk {req!r} in .sba texture")

    chdr, cdat = ch[b"CHDR"], ch[b"CDAT"]
    strings = [cdat[o : o + ln].decode("utf-8", errors="replace") for o, ln in struct.iter_unpack("<II", chdr)]

    ohdr = ch[b"OHDR"]
    data_buf = ch[b"DATA"]
    enums: dict[str, list[str]] = {}
    for name_i, obj_i in struct.iter_unpack("<II", ch.get(b"ENUM", b"")):
        ename = strings[name_i]
        obj_off = struct.unpack_from("<I", ohdr, obj_i * 4)[0] >> 3
        _etype, cnt = struct.unpack_from("<II", data_buf, obj_off)
        vals = [strings[idx] for idx in struct.unpack_from(f"<{cnt}H", data_buf, obj_off + 8)]
        enums[ename] = vals

    # Locate the first Image struct (obj_type == 0, struct name == "Image")
    stru = ch[b"STRU"]
    image_struct_idx: int | None = None
    for idx in range(len(stru) // 6):
        name_i, _f_start, _f_cnt = struct.unpack_from("<HHH", stru, idx * 6)
        if strings[name_i] == "Image":
            image_struct_idx = idx
            break
    if image_struct_idx is None:
        raise ValueError("No Image struct found in .sba SBIN")

    best_mip: tuple[int, int, int, int] | None = None  # (width, height, fmt_idx, bulk_idx)
    for i in range(0, len(ohdr), 4):
        v = struct.unpack_from("<I", ohdr, i)[0]
        otype = v & 7
        off = v >> 3
        if otype != 0:
            continue
        sidx = struct.unpack_from("<H", data_buf, off)[0]
        if sidx != image_struct_idx:
            continue
        fmt_idx, bulk_idx, width, height = struct.unpack_from("<IIII", data_buf, off + 2)
        if best_mip is None or (width * height) > (best_mip[0] * best_mip[1]):
            best_mip = (width, height, fmt_idx, bulk_idx)

    if best_mip is None:
        raise ValueError("No Image mipmap objects found in .sba SBIN")

    width, height, fmt_idx, bulk_idx = best_mip
    img_formats = enums.get("ImageFormatType", [])
    fmt_name = img_formats[fmt_idx] if 0 <= fmt_idx < len(img_formats) else f"UNKNOWN_{fmt_idx}"

    bulk_off, bulk_sz = struct.unpack_from("<II", ch[b"BULK"], bulk_idx * 8)
    raw_blob = ch[b"BARG"][bulk_off : bulk_off + bulk_sz]
    if version == 4:
        if len(raw_blob) < 16 or raw_blob[:16] != SBIN_V4_UNCOMPRESSED_BARG_PREFIX:
            raise ValueError(f"Unexpected v4 BARG header in .sba: {raw_blob[:16].hex()}")
        raw_blob = raw_blob[16:]

    return fmt_name, width, height, raw_blob


def build_empty_manifest_sb() -> bytes:
    """Build a valid clean-room SBIN v3 `manifest.sb` representing `{"version": 0, "files": []}`.

    Satisfies `0x46de14` (`SBIN::LoadFromBuffer` -> root table -> `"files"` array ->
    size 0 -> status 1 SUCCESS), allowing `AppTimeLayer` (`0x3da7e8`) to pass into gameplay
    with zero remote datapush downloads required.
    """
    # String table (16 bytes = exact 4-byte alignment for SBIN::ReadChunk EOF check):
    #   index 0 = ""        (offset 0, len 0)
    #   index 1 = "version" (offset 1, len 7)
    #   index 2 = "files"   (offset 9, len 5)
    cdat = b"\x00version\x00files\x00\x00"
    chdr = struct.pack("<IIIIII", 0, 0, 1, 7, 9, 5)

    # Object 0 (DATA offset 0x00, size 28 = 0x1c bytes, type=1 table):
    #   u16 field_count=2, u16 obj_size=28
    #   Field 0: str_idx=1 ("version"), type=0x0005 (int32), val_off=12, extra=0 -> int32(0)
    #   Field 1: str_idx=2 ("files"),   type=0x000f (array), val_off=24, extra=0 -> obj_id(1)
    root_obj = struct.pack(
        "<HH HHHHI HHHHI",
        2,
        28,
        1,
        0x0005,
        12,
        0,
        0,
        2,
        0x000F,
        24,
        0,
        1,
    )
    assert len(root_obj) == 28

    # Object 1 (DATA offset 0x1c, size 8 bytes, type=2 array):
    #   u32 elem_type=0x0000000f (dynamic object/table), u32 count=0
    files_array = struct.pack("<II", 0x0000000F, 0)

    data_payload = root_obj + files_array
    ohdr = struct.pack("<II", (0 << 3) | 1, (len(root_obj) << 3) | 2)

    return b"".join(
        [
            struct.pack("<4sI", b"SBIN", 3),
            _pack_chunk(b"ENUM", b""),
            _pack_chunk(b"STRU", b""),
            _pack_chunk(b"FIEL", b""),
            _pack_chunk(b"OHDR", ohdr),
            _pack_chunk(b"DATA", data_payload),
            _pack_chunk(b"CHDR", chdr),
            _pack_chunk(b"CDAT", cdat, pad_to_4=False),
        ]
    )


@dataclass(frozen=True)
class DataPushAsset:
    path: str
    compressed_md5: bytes  # 16 raw bytes
    uncompressed_md5: bytes  # 16 raw bytes
    compressed_size: int
    uncompressed_size: int


@dataclass(frozen=True)
class DataPushAssetList:
    name: str  # e.g. "datapush_dlc_models.txt" or "datapush_dlc_sku_texture_pvrtc.txt"
    md5: bytes  # 16 raw bytes -> client fetches /fm-0036/<md5.hex()>.bin
    assets: list[DataPushAsset]


def build_datapush_manifest_sb(
    asset_lists: list[DataPushAssetList],
    *,
    data_push_id: int = 1,
    sbin_version: int = 3,
) -> bytes:
    """Build a clean-room `SBIN v3/v4` DataPush manifest (`manifest_400` or `manifest_1190`).

    Matches `SIMS3_UNIVERSAL` v5.26.1 `DataPushProcess` parser (`0x857b30..0x857f80`):
    - Root table (`obj 0`): `asset_lists` -> `obj 1`, `data_push_id` -> `int32`
    - `obj 1`: typed array of `STRU[1]` (`AssetList`: `name`, `md5`, `assets`)
    - `obj 2..2+N-1`: typed arrays of `STRU[0]` (`Asset`: `path`, `compressed_md5`,
      `uncompressed_md5`, `compressed_size`, `uncompressed_size`, `extra`)
    - All MD5 fields are stored as 16-byte raw `BULK`/`BARG` entries (no v4 prefix).
    """
    # String table builder (deduplicated, index 0 = "")
    str_to_idx: dict[str, int] = {}
    str_list: list[str] = []

    def intern(s: str) -> int:
        idx = str_to_idx.get(s)
        if idx is None:
            idx = len(str_list)
            if idx >= 0xFFFF:
                raise ValueError(f"SBIN manifest u16 string table overflow ({idx} >= 65535)")
            str_to_idx[s] = idx
            str_list.append(s)
        return idx

    # Pre-intern fixed schema strings in canonical order
    intern("")
    s_asset = intern("Asset")
    s_path = intern("path")
    s_comp_md5 = intern("compressed_md5")
    s_uncomp_md5 = intern("uncompressed_md5")
    s_comp_sz = intern("compressed_size")
    s_uncomp_sz = intern("uncompressed_size")
    s_extra = intern("extra")
    s_asset_list = intern("AssetList")
    s_name = intern("name")
    s_md5 = intern("md5")
    s_assets = intern("assets")
    s_asset_lists = intern("asset_lists")
    s_dp_id = intern("data_push_id")

    # BULK/BARG builder (each MD5 is 16 bytes in SBIN v3, or 16B prefix + 16B MD5 in SBIN v4)
    if sbin_version not in (3, 4):
        raise ValueError(f"Unsupported SBIN manifest version {sbin_version}; expected 3 or 4")
    bulk_entries: list[tuple[int, int]] = []
    barg_buf = bytearray()

    def add_md5_blob(digest: bytes) -> int:
        if len(digest) != 16:
            raise ValueError(f"Expected 16-byte raw MD5 digest, got {len(digest)} bytes")
        idx = len(bulk_entries)
        off = len(barg_buf)
        if sbin_version == 4:
            barg_buf.extend(SBIN_V4_UNCOMPRESSED_BARG_PREFIX)
        barg_buf.extend(digest)
        blob_len = len(barg_buf) - off
        bulk_entries.append((off, blob_len))
        return idx

    # STRU & FIEL (matches native datapush_manifest.sb schema)
    # field[0]: dummy null entry; Asset = fields[1:7]; AssetList = fields[7:10]
    stru_bytes = struct.pack(
        "<HHH HHH",
        s_asset,
        1,
        6,
        s_asset_list,
        7,
        3,
    )
    fiel_bytes = b"".join(
        [
            struct.pack("<HHHH", 0, 0x000F, 0, 0),
            # Asset (24 bytes per element)
            struct.pack("<HHHH", s_path, 0x000D, 0, 0),
            struct.pack("<HHHH", s_comp_md5, 0x0016, 4, 0),
            struct.pack("<HHHH", s_uncomp_md5, 0x0016, 8, 0),
            struct.pack("<HHHH", s_comp_sz, 0x0005, 12, 0),
            struct.pack("<HHHH", s_uncomp_sz, 0x0005, 16, 0),
            struct.pack("<HHHH", s_extra, 0x000F, 20, 0),
            # AssetList (12 bytes per element)
            struct.pack("<HHHH", s_name, 0x000D, 0, 0),
            struct.pack("<HHHH", s_md5, 0x0016, 4, 0),
            struct.pack("<HHHH", s_assets, 0x0011, 8, 0),
        ]
    )

    data_buf = bytearray()
    ohdr_entries: list[int] = []

    # Object 0: root dynamic table (type=1)
    root_off = len(data_buf)
    root_obj = struct.pack(
        "<HH HHHHI HHHHI",
        2,
        28,
        s_asset_lists,
        0x000F,
        12,
        0,
        1,  # obj_id = 1 (AssetList array)
        s_dp_id,
        0x0005,
        24,
        0,
        data_push_id,
    )
    data_buf.extend(root_obj)
    ohdr_entries.append((root_off << 3) | 1)

    # Object 1: array of AssetList structs (struct_idx=1, elem_type=0x00010010)
    al_off = len(data_buf)
    ohdr_entries.append((al_off << 3) | 2)
    data_buf.extend(struct.pack("<II", (1 << 16) | 0x0010, len(asset_lists)))

    # Reserve slots in AssetList array; each AssetList points to obj_id = 2 + i
    for i, al in enumerate(asset_lists):
        name_i = intern(al.name)
        md5_b = add_md5_blob(al.md5)
        assets_obj_id = 2 + i
        data_buf.extend(struct.pack("<III", name_i, md5_b, assets_obj_id))

    # Objects 2..2+N-1: arrays of Asset structs (struct_idx=0, elem_type=0x00000010)
    for al in asset_lists:
        arr_off = len(data_buf)
        ohdr_entries.append((arr_off << 3) | 2)
        data_buf.extend(struct.pack("<II", (0 << 16) | 0x0010, len(al.assets)))
        for asset in al.assets:
            path_i = intern(asset.path)
            c_md5_b = add_md5_blob(asset.compressed_md5)
            u_md5_b = add_md5_blob(asset.uncompressed_md5)
            data_buf.extend(
                struct.pack(
                    "<IIIIII",
                    path_i,
                    c_md5_b,
                    u_md5_b,
                    asset.compressed_size,
                    asset.uncompressed_size,
                    0xFFFFFFFF,  # null extra table (checked at 0x857758)
                )
            )

    # Encode CHDR + CDAT
    cdat_buf = bytearray()
    chdr_buf = bytearray()
    for s in str_list:
        raw = s.encode("utf-8")
        off = len(cdat_buf)
        cdat_buf.extend(raw)
        cdat_buf.append(0)
        chdr_buf.extend(struct.pack("<II", off, len(raw)))
    # Pad CDAT to 4-byte multiple cleanly
    rem = len(cdat_buf) % 4
    if rem:
        cdat_buf.extend(b"\x00" * (4 - rem))

    ohdr_bytes = b"".join(struct.pack("<I", v) for v in ohdr_entries)
    bulk_bytes = b"".join(struct.pack("<II", o, s) for o, s in bulk_entries)

    chunks: list[tuple[bytes, bytes]] = [
        (b"ENUM", b""),
        (b"STRU", stru_bytes),
        (b"FIEL", fiel_bytes),
        (b"OHDR", ohdr_bytes),
        (b"DATA", bytes(data_buf)),
        (b"CHDR", bytes(chdr_buf)),
        (b"CDAT", bytes(cdat_buf)),
        (b"BULK", bulk_bytes),
    ]
    if sbin_version != 4:
        chunks.append((b"ALGN", b""))
    chunks.append((b"BARG", bytes(barg_buf)))
    return serialize_sbin(sbin_version, chunks)


def _rebuild_sbin_with_patched_data(raw: bytes, new_data: bytes) -> bytes:
    """Re-serialize an SBIN file with an in-place modified `DATA` chunk and fresh FNV-1 CRCs."""
    ver, chunks = parse_sbin_chunks(raw)
    out_chunks = [(c.tag, new_data if c.tag == b"DATA" else c.payload) for c in chunks]
    return serialize_sbin(ver, out_chunks)


def shift_sbin_event_dates(
    raw: bytes,
    *,
    year_delta: int = 10,
    min_year: int = 2014,
    max_year: int = 2018,
) -> tuple[bytes, int]:
    """Shift `Date` / `DateTime` / `DateRange` struct years in an `SBIN v3` data file.

    Updates `year` fields in-place (preserving exact binary offsets and object headers)
    for both standalone `Date`/`DateTime` structs and inline `DateRange.start_time`
    structs, then recomputes `fnv1_32` chunk CRCs.
    Returns `(patched_bytes, count_of_dates_shifted)`.
    """
    _ver, chunks = parse_sbin_chunks(raw)
    ch = {c.tag: c.payload for c in chunks}
    if b"STRU" not in ch or b"OHDR" not in ch or b"DATA" not in ch:
        return raw, 0

    strs = [
        ch[b"CDAT"][o : o + ln].decode("utf-8", errors="replace")
        for o, ln in struct.iter_unpack("<II", ch[b"CHDR"])
    ]
    stru, fiel, ohdr = ch[b"STRU"], ch[b"FIEL"], ch[b"OHDR"]
    data = bytearray(ch[b"DATA"])

    structs: list[tuple[str, list[tuple[str, int, int, int]]]] = []
    for i in range(0, len(stru), 6):
        ni, fs, fc = struct.unpack_from("<HHH", stru, i)
        flds = [
            (
                strs[struct.unpack_from("<H", fiel, j * 8)[0]],
                struct.unpack_from("<H", fiel, j * 8 + 2)[0],
                struct.unpack_from("<H", fiel, j * 8 + 4)[0],
                struct.unpack_from("<H", fiel, j * 8 + 6)[0],
            )
            for j in range(fs, fs + fc)
        ]
        structs.append((strs[ni], flds))

    date_sis = {i for i, (n, _) in enumerate(structs) if n in ("Date", "DateTime")}
    daterange_sis = {i for i, (n, _) in enumerate(structs) if n == "DateRange"}
    if not date_sis and not daterange_sis:
        return raw, 0

    shifted = 0
    patched_offsets: set[int] = set()

    def try_shift_date_at(year_off: int) -> None:
        nonlocal shifted
        if year_off in patched_offsets or year_off + 12 > len(data):
            return
        y, mo, day = struct.unpack_from("<III", data, year_off)
        if min_year <= y <= max_year and 1 <= mo <= 12 and 1 <= day <= 31:
            struct.pack_into("<I", data, year_off, y + year_delta)
            patched_offsets.add(year_off)
            shifted += 1

    objs = [
        (struct.unpack_from("<I", ohdr, i * 4)[0] >> 3, struct.unpack_from("<I", ohdr, i * 4)[0] & 7)
        for i in range(len(ohdr) // 4)
    ]
    for oid, (off, ot) in enumerate(objs):
        nxt = objs[oid + 1][0] if oid + 1 < len(objs) else len(data)
        if ot == 0:
            si = struct.unpack_from("<H", data, off)[0]
            if si in date_sis:
                try_shift_date_at(off + 2)
            elif si in daterange_sis:
                try_shift_date_at(off + 2)
            else:
                # Check any inline Date/DateTime/DateRange field (ftype == 0x10)
                for _fn, ft, fo, fe in structs[si][1]:
                    if ft == 0x10 and (fe in date_sis or fe in daterange_sis):
                        try_shift_date_at(off + 2 + fo)
        elif ot == 2:
            et, cnt = struct.unpack_from("<II", data, off)
            if (et & 0xFFFF) == 0x10 and cnt > 0:
                si = et >> 16
                stride = (nxt - off - 8) // cnt
                if si in date_sis or si in daterange_sis:
                    for k in range(cnt):
                        try_shift_date_at(off + 8 + k * stride)
                else:
                    inline_offs = [
                        fo for _fn, ft, fo, fe in structs[si][1] if ft == 0x10 and (fe in date_sis or fe in daterange_sis)
                    ]
                    if inline_offs:
                        for k in range(cnt):
                            base = off + 8 + k * stride
                            for fo in inline_offs:
                                try_shift_date_at(base + fo)

    if shifted == 0:
        return raw, 0
    return _rebuild_sbin_with_patched_data(raw, bytes(data)), shifted


EXTRA_LOT_AND_HOUSE_UNLOCK_PREFIXES: tuple[str, ...] = (
    "UNLOCK_HEALTHY_LIVING_QUEST_AVAILABLE",
    "EVENT_UNLOCK_ISLAND_BRIDGE",
    "EVENT_UNLOCK_DISABLED",
    "UNLOCK_WIZARDS_HOUSE_TEMPLATE",
    "EVENT_UNLOCK_GINGERBREAD_HOUSE",
    "EVENT_UNLOCK_SPANISH_VILLA",
    "EVENT_UNLOCK_DREAMHOUSE",
    "EVENT_HAUNTED_HOUSE_UNLOCKED",
    "EVENT_UNLOCK_HOUSE_TEENIDOL_MANSION",
    "EVENT_UNLOCK_BEACHSIDE_ESCAPE",
)


def clear_sbin_unlock_symbols(
    raw: bytes,
    *,
    field_names: tuple[str, ...] = ("unlock_event", "unlock_trigger"),
    symbol_prefixes: tuple[str, ...] = (
        "UNLOCK_COM_EVENT_DAY_SPA",
        "UNLOCK_COM_EVENT_TROPICAL",
        "UNLOCK_COM_EVENT_COMMUNITY_TROPICAL",
        "UNLOCK_EVENT_ISLAND_COM_PRIZE_PACK_2",
        "UNLOCK_MAGIC_RAINFOREST_TICKET",
        "UNLOCK_COM_EVENT_THUMBELINA",
    ),
) -> tuple[bytes, int]:
    """Clear specified `0x14` Symbol unlock fields (setting them to string index 0 `""`) in-place.

    Used to lift expired 2016 Live Event gates (e.g. Day Spa & Private/Tropical Romance Island)
    in `houses.sb`, `community_events.sb`, `objects.sb`, `surfaces.sb`, `cas_economy.sb`, and
    `cas_outfits.sb` without altering binary layouts.
    Returns `(patched_bytes, count_of_fields_cleared)`.
    """
    _ver, chunks = parse_sbin_chunks(raw)
    ch = {c.tag: c.payload for c in chunks}
    if b"STRU" not in ch or b"OHDR" not in ch or b"DATA" not in ch:
        return raw, 0

    strs = [
        ch[b"CDAT"][o : o + ln].decode("utf-8", errors="replace")
        for o, ln in struct.iter_unpack("<II", ch[b"CHDR"])
    ]
    if not strs or strs[0] != "":
        raise ValueError("SBIN string table index 0 is not empty string ''")

    target_sym_idxs = {
        idx for idx, s in enumerate(strs) if any(s.startswith(pref) for pref in symbol_prefixes)
    }
    if not target_sym_idxs:
        return raw, 0

    stru, fiel, ohdr = ch[b"STRU"], ch[b"FIEL"], ch[b"OHDR"]
    data = bytearray(ch[b"DATA"])
    field_set = set(field_names)

    struct_target_offsets: dict[int, list[int]] = {}
    for si in range(len(stru) // 6):
        _ni, fs, fc = struct.unpack_from("<HHH", stru, si * 6)
        offs: list[int] = []
        for j in range(fs, fs + fc):
            fni, ft, fo, _fe = struct.unpack_from("<HHHH", fiel, j * 8)
            if ft in (0x0D, 0x14, 0x15) and strs[fni] in field_set:
                offs.append(fo)
        if offs:
            struct_target_offsets[si] = offs

    cleared = 0
    objs = [
        (struct.unpack_from("<I", ohdr, i * 4)[0] >> 3, struct.unpack_from("<I", ohdr, i * 4)[0] & 7)
        for i in range(len(ohdr) // 4)
    ]
    for oid, (off, ot) in enumerate(objs):
        nxt = objs[oid + 1][0] if oid + 1 < len(objs) else len(data)
        if ot == 0:
            si = struct.unpack_from("<H", data, off)[0]
            for fo in struct_target_offsets.get(si, ()):
                pos = off + 2 + fo
                if pos + 2 <= nxt and struct.unpack_from("<H", data, pos)[0] in target_sym_idxs:
                    struct.pack_into("<H", data, pos, 0)
                    cleared += 1
        elif ot == 2:
            et, cnt = struct.unpack_from("<II", data, off)
            if (et & 0xFFFF) == 0x10 and cnt > 0:
                si = et >> 16
                target_offs = struct_target_offsets.get(si)
                if target_offs:
                    stride = (nxt - off - 8) // cnt
                    for k in range(cnt):
                        base = off + 8 + k * stride
                        for fo in target_offs:
                            pos = base + fo
                            if pos + 2 <= nxt and struct.unpack_from("<H", data, pos)[0] in target_sym_idxs:
                                struct.pack_into("<H", data, pos, 0)
                                cleared += 1

    if cleared == 0:
        return raw, 0
    return _rebuild_sbin_with_patched_data(raw, bytes(data)), cleared


def disable_sbin_killswitches(
    raw: bytes,
    *,
    feature_prefixes: tuple[str, ...] = (
        "FEATURE_ENABLE_DRAPER",
        "FEATURE_ENABLE_EASQUARED_ADVERTISEMENT",
    ),
) -> tuple[bytes, int]:
    """Disable matching `Feature(featureid, enabled)` entries in `published/data/killswitch.sb`.

    Prevents retired EA Draper / PopCap interstitial ad popups (which render as a blank black
    overlay with a red close X when legacy ad images 404) from displaying on launch.
    Returns `(patched_bytes, count_of_features_disabled)`.
    """
    _ver, chunks = parse_sbin_chunks(raw)
    ch = {c.tag: c.payload for c in chunks}
    if b"STRU" not in ch or b"OHDR" not in ch or b"DATA" not in ch:
        return raw, 0

    strs = [
        ch[b"CDAT"][o : o + ln].decode("utf-8", errors="replace")
        for o, ln in struct.iter_unpack("<II", ch[b"CHDR"])
    ]
    target_idxs = {
        idx for idx, s in enumerate(strs) if any(s.startswith(pref) for pref in feature_prefixes)
    }
    if not target_idxs:
        return raw, 0

    stru, fiel, ohdr = ch[b"STRU"], ch[b"FIEL"], ch[b"OHDR"]
    data = bytearray(ch[b"DATA"])

    feature_layouts: dict[int, tuple[int, int]] = {}
    for si in range(len(stru) // 6):
        ni, fs, fc = struct.unpack_from("<HHH", stru, si * 6)
        if strs[ni] != "Feature":
            continue
        fid_off = en_off = None
        for j in range(fs, fs + fc):
            fni, ft, fo, _fe = struct.unpack_from("<HHHH", fiel, j * 8)
            if strs[fni] == "featureid" and ft in (0x0D, 0x14, 0x15):
                fid_off = fo
            elif strs[fni] == "enabled" and ft == 0x09:
                en_off = fo
        if fid_off is not None and en_off is not None:
            feature_layouts[si] = (fid_off, en_off)

    if not feature_layouts:
        return raw, 0

    disabled = 0
    objs = [
        (struct.unpack_from("<I", ohdr, i * 4)[0] >> 3, struct.unpack_from("<I", ohdr, i * 4)[0] & 7)
        for i in range(len(ohdr) // 4)
    ]
    for oid, (off, ot) in enumerate(objs):
        nxt = objs[oid + 1][0] if oid + 1 < len(objs) else len(data)
        if ot == 0 and off + 2 <= nxt:
            si = struct.unpack_from("<H", data, off)[0]
            layout = feature_layouts.get(si)
            if layout is not None:
                fid_off, en_off = layout
                fid_pos = off + 2 + fid_off
                en_pos = off + 2 + en_off
                if fid_pos + 2 <= nxt and en_pos + 1 <= nxt:
                    fid = struct.unpack_from("<H", data, fid_pos)[0]
                    if fid in target_idxs and data[en_pos] != 0:
                        data[en_pos] = 0
                        disabled += 1

    if disabled == 0:
        return raw, 0
    return _rebuild_sbin_with_patched_data(raw, bytes(data)), disabled


# Fixed byte sizes for SBIN dynamic dictionary (ot == 1) field types.
_OT1_FIELD_SIZES: dict[int, int] = {
    0x01: 1,
    0x03: 2,
    0x04: 2,
    0x05: 4,
    0x09: 1,
    0x0A: 4,
    0x0B: 8,
    0x0D: 2,
    0x0F: 4,
    0x11: 4,
    0x12: 4,
    0x13: 4,
    0x14: 2,
    0x15: 2,
    0x16: 4,
}


def patch_sbin_community_event_buildables(raw: bytes) -> tuple[bytes, int]:
    """Patch `ot == 1` dynamic extra dicts in `published/data/objects.sb` in-place.

    Clears `only_build_during_community_event` (`0`) and `community_event_resources` (`""`),
    and switches `construction_layout` from `_hud_construct_monument_build_ces` (which opens
    the retired live-event overlay) to `_hud_construct_building_build` so island buildables
    (Tropical Romance & Magical Rainforest) show the standard construction confirmation screen.
    Returns `(patched_bytes, count_of_entries_patched)`.
    """
    _ver, chunks = parse_sbin_chunks(raw)
    ch = {c.tag: c.payload for c in chunks}
    if b"OHDR" not in ch or b"DATA" not in ch or b"CHDR" not in ch or b"CDAT" not in ch:
        return raw, 0

    strs = [
        ch[b"CDAT"][o : o + ln].decode("utf-8", errors="replace")
        for o, ln in struct.iter_unpack("<II", ch[b"CHDR"])
    ]
    str_to_idx = {s: idx for idx, s in enumerate(strs)}
    standard_layout_idx = str_to_idx.get("_hud_construct_building_build")
    ces_layout_idx = str_to_idx.get("_hud_construct_monument_build_ces")

    ohdr = ch[b"OHDR"]
    data = bytearray(ch[b"DATA"])
    objs = [
        (struct.unpack_from("<I", ohdr, i * 4)[0] >> 3, struct.unpack_from("<I", ohdr, i * 4)[0] & 7)
        for i in range(len(ohdr) // 4)
    ]

    patched = 0
    for oid, (off, ot) in enumerate(objs):
        if ot != 1:
            continue
        nxt = objs[oid + 1][0] if oid + 1 < len(objs) else len(data)
        obj_len = nxt - off
        if obj_len < 4:
            continue
        cnt, _total_sz = struct.unpack_from("<HH", data, off)
        pos = 4
        for _ in range(cnt):
            if pos + 8 > obj_len:
                break
            k_idx, ftype, voff, _fe = struct.unpack_from("<HHHH", data, off + pos)
            val_size = _OT1_FIELD_SIZES.get(ftype, 0)
            if val_size == 0 or voff < pos + 8 or voff + val_size > obj_len:
                break
            key = strs[k_idx] if k_idx < len(strs) else ""
            val_abs = off + voff
            if key == "only_build_during_community_event" and ftype == 0x09:
                if data[val_abs] != 0:
                    data[val_abs] = 0
                    patched += 1
            elif key == "community_event_resources" and ftype in (0x0D, 0x14, 0x15):
                if struct.unpack_from("<H", data, val_abs)[0] != 0:
                    struct.pack_into("<H", data, val_abs, 0)
                    patched += 1
            elif key == "hide_while_date_locked" and ftype == 0x09:
                if data[val_abs] != 0:
                    data[val_abs] = 0
                    patched += 1
            elif key == "lock_until_date_event" and ftype in (0x0D, 0x14, 0x15):
                if struct.unpack_from("<H", data, val_abs)[0] != 0:
                    struct.pack_into("<H", data, val_abs, 0)
                    patched += 1
            elif (
                key == "construction_layout"
                and ftype in (0x0D, 0x14, 0x15)
                and ces_layout_idx is not None
                and standard_layout_idx is not None
            ):
                if struct.unpack_from("<H", data, val_abs)[0] == ces_layout_idx:
                    struct.pack_into("<H", data, val_abs, standard_layout_idx)
                    patched += 1
            pos = (voff + val_size + 1) & ~1

    if patched == 0:
        return raw, 0
    return _rebuild_sbin_with_patched_data(raw, bytes(data)), patched


def cap_sbin_object_unlock_level(
    raw: bytes,
    *,
    object_ids: tuple[str, ...] = ("OBJECT_MM_TRAINSTATION",),
    max_level: int = 5,
) -> tuple[bytes, int]:
    """Cap `ObjectEconomy.unlock_level` for specified `object_ids` in `objects_economy.sb` in-place."""
    _ver, chunks = parse_sbin_chunks(raw)
    ch = {c.tag: c.payload for c in chunks}
    if b"STRU" not in ch or b"OHDR" not in ch or b"DATA" not in ch:
        return raw, 0

    strs = [
        ch[b"CDAT"][o : o + ln].decode("utf-8", errors="replace")
        for o, ln in struct.iter_unpack("<II", ch[b"CHDR"])
    ]
    target_ids = set(object_ids)
    target_idxs = {idx for idx, s in enumerate(strs) if s in target_ids}
    if not target_idxs:
        return raw, 0

    stru, fiel, ohdr = ch[b"STRU"], ch[b"FIEL"], ch[b"OHDR"]
    data = bytearray(ch[b"DATA"])
    econ_layouts: dict[int, tuple[int, int]] = {}
    for si in range(len(stru) // 6):
        ni, fs, fc = struct.unpack_from("<HHH", stru, si * 6)
        if strs[ni] != "ObjectEconomy":
            continue
        oid_fo = lvl_fo = None
        for j in range(fs, fs + fc):
            fni, ft, fo, _fe = struct.unpack_from("<HHHH", fiel, j * 8)
            if strs[fni] == "objectid" and ft in (0x0D, 0x14, 0x15):
                oid_fo = fo
            elif strs[fni] == "unlock_level" and ft == 0x01:
                lvl_fo = fo
        if oid_fo is not None and lvl_fo is not None:
            econ_layouts[si] = (oid_fo, lvl_fo)

    if not econ_layouts:
        return raw, 0

    objs = [
        (struct.unpack_from("<I", ohdr, i * 4)[0] >> 3, struct.unpack_from("<I", ohdr, i * 4)[0] & 7)
        for i in range(len(ohdr) // 4)
    ]
    patched = 0
    for oid, (off, ot) in enumerate(objs):
        if ot != 2:
            continue
        nxt = objs[oid + 1][0] if oid + 1 < len(objs) else len(data)
        if off + 8 > nxt:
            continue
        et, cnt = struct.unpack_from("<II", data, off)
        if (et & 0xFFFF) != 0x10 or cnt == 0:
            continue
        layout = econ_layouts.get(et >> 16)
        if layout is None:
            continue
        oid_fo, lvl_fo = layout
        stride = (nxt - off - 8) // cnt
        for k in range(cnt):
            base = off + 8 + k * stride
            if base + max(oid_fo + 2, lvl_fo + 1) > nxt:
                continue
            oid_idx = struct.unpack_from("<H", data, base + oid_fo)[0]
            if oid_idx in target_idxs and data[base + lvl_fo] > max_level:
                data[base + lvl_fo] = max_level
                patched += 1

    if patched == 0:
        return raw, 0
    return _rebuild_sbin_with_patched_data(raw, bytes(data)), patched


def convert_sbin_event_buildable_costs_to_simoleons(raw: bytes) -> tuple[bytes, int]:
    """Convert `EVENT_RESOURCE_*` requirements in `published/data/buildable_lots.sb` to Simoleons.

    Each `BuildableLot` whose `requirements` array begins with `req_type == 5` and a
    `resourceid` starting with `EVENT_RESOURCE_` is updated in-place to a single
    `req_type == 1` (Simoleons) requirement costing `max(1000, town_value)` with count=1.
    Returns `(patched_bytes, count_of_lots_converted)`.
    """
    _ver, chunks = parse_sbin_chunks(raw)
    ch = {c.tag: c.payload for c in chunks}
    if b"STRU" not in ch or b"OHDR" not in ch or b"DATA" not in ch:
        return raw, 0

    strs = [
        ch[b"CDAT"][o : o + ln].decode("utf-8", errors="replace")
        for o, ln in struct.iter_unpack("<II", ch[b"CHDR"])
    ]
    stru, fiel, ohdr = ch[b"STRU"], ch[b"FIEL"], ch[b"OHDR"]
    data = bytearray(ch[b"DATA"])

    lot_layouts: dict[int, tuple[int, int]] = {}
    req_layouts: dict[int, tuple[int, int, int]] = {}
    for si in range(len(stru) // 6):
        ni, fs, fc = struct.unpack_from("<HHH", stru, si * 6)
        sname = strs[ni]
        fields = {
            strs[struct.unpack_from("<H", fiel, j * 8)[0]]: (
                struct.unpack_from("<H", fiel, j * 8 + 2)[0],
                struct.unpack_from("<H", fiel, j * 8 + 4)[0],
            )
            for j in range(fs, fs + fc)
        }
        if sname == "BuildableLot" and "requirements" in fields and "town_value" in fields:
            lot_layouts[si] = (fields["requirements"][1], fields["town_value"][1])
        elif sname == "Requirement" and {"req_type", "count", "resourceid"} <= fields.keys():
            req_layouts[si] = (fields["req_type"][1], fields["count"][1], fields["resourceid"][1])

    if not lot_layouts or not req_layouts:
        return raw, 0

    objs = [
        (struct.unpack_from("<I", ohdr, i * 4)[0] >> 3, struct.unpack_from("<I", ohdr, i * 4)[0] & 7)
        for i in range(len(ohdr) // 4)
    ]

    converted = 0
    for oid, (off, ot) in enumerate(objs):
        if ot != 0:
            continue
        nxt = objs[oid + 1][0] if oid + 1 < len(objs) else len(data)
        if off + 2 > nxt:
            continue
        si = struct.unpack_from("<H", data, off)[0]
        layout = lot_layouts.get(si)
        if layout is None:
            continue
        req_off, tv_off = layout
        if off + 2 + max(req_off, tv_off) + 4 > nxt:
            continue
        req_arr_id = struct.unpack_from("<I", data, off + 2 + req_off)[0]
        town_value = struct.unpack_from("<i", data, off + 2 + tv_off)[0]
        if req_arr_id >= len(objs):
            continue

        roff, rot = objs[req_arr_id]
        rnxt = objs[req_arr_id + 1][0] if req_arr_id + 1 < len(objs) else len(data)
        if rot != 2 or roff + 8 > rnxt:
            continue
        et, cnt = struct.unpack_from("<II", data, roff)
        if (et & 0xFFFF) != 0x10 or cnt == 0:
            continue
        rsi = et >> 16
        rlayout = req_layouts.get(rsi)
        if rlayout is None:
            continue
        rt_fo, cnt_fo, res_fo = rlayout
        r0 = roff + 8
        if r0 + max(rt_fo + 4, cnt_fo + 4, res_fo + 2) > rnxt:
            continue

        req_type = struct.unpack_from("<I", data, r0 + rt_fo)[0]
        res_idx = struct.unpack_from("<H", data, r0 + res_fo)[0]
        res_name = strs[res_idx] if res_idx < len(strs) else ""
        if req_type == 5 and res_name.startswith("EVENT_RESOURCE_"):
            simoleon_cost = max(1000, town_value)
            struct.pack_into("<I", data, roff + 4, 1)
            struct.pack_into("<I", data, r0 + rt_fo, 1)
            struct.pack_into("<i", data, r0 + cnt_fo, simoleon_cost)
            struct.pack_into("<H", data, r0 + res_fo, 0)
            converted += 1

    if converted == 0:
        return raw, 0
    return _rebuild_sbin_with_patched_data(raw, bytes(data)), converted


# Packed byte sizes per `AnimationEncodingType` enum value (verified from `0x00e529a4`).
_ANIM_ENC_PACKED_SIZES: tuple[int, ...] = (4, 8, 12, 16, 16, 4, 1)


def load_channelmap_keys(sb_bytes: bytes) -> set[tuple[str, int, int, str]]:
    """Parse an SBIN `*.channelmap.sb` and return `(target, id_hash, property, property_name)` keys."""
    _, chunks = parse_sbin_chunks(sb_bytes)
    ch = {c.tag: c.payload for c in chunks}
    if b"CHDR" not in ch or b"CDAT" not in ch or b"OHDR" not in ch or b"DATA" not in ch:
        return set()
    strs = [
        ch[b"CDAT"][o : o + ln].decode("utf-8", errors="replace")
        for o, ln in struct.iter_unpack("<II", ch[b"CHDR"])
    ]
    stru = ch.get(b"STRU", b"")
    anim_chan_si = -1
    for idx in range(len(stru) // 6):
        ni = struct.unpack_from("<H", stru, idx * 6)[0]
        if ni < len(strs) and strs[ni] == "AnimationChannel":
            anim_chan_si = idx
            break
    if anim_chan_si < 0:
        return set()

    ohdr, db = ch[b"OHDR"], ch[b"DATA"]
    keys: set[tuple[str, int, int, str]] = set()
    for (v,) in struct.iter_unpack("<I", ohdr[4:]):
        if (v & 7) != 0:
            continue
        off = v >> 3
        if off + 22 > len(db):
            continue
        if struct.unpack_from("<H", db, off)[0] != anim_chan_si:
            continue
        ti, id_hash, _enc, prop, pni = struct.unpack_from("<IIIII", db, off + 2)
        t_str = strs[ti] if ti < len(strs) else ""
        pn_str = strs[pni] if pni < len(strs) else ""
        keys.add((t_str, id_hash, prop, pn_str))
    return keys


def strip_unmapped_animation_channels(
    sb_bytes: bytes,
    valid_channels: set[tuple[str, int, int, str]],
) -> bytes:
    """Remove animation channels absent from `valid_channels`, compacting packets and snapshots.

    The v5.26.1 runtime (`0x00e60ec4`) indexes into mapped channel slots via `ldrsh` without
    guarding against `-1` unmapped slots, crashing with `SIGSEGV` when a backported v119
    animation drives v119-only bones (e.g. `J_belly`, `J_tongue_*`) or `Visibility` tracks.
    """
    ver, chunks = parse_sbin_chunks(sb_bytes)
    ch = {c.tag: c.payload for c in chunks}
    if not ({b"STRU", b"FIEL", b"OHDR", b"DATA", b"CHDR", b"CDAT", b"BULK", b"BARG"} <= ch.keys()):
        return sb_bytes

    strs = [
        ch[b"CDAT"][o : o + ln].decode("utf-8", errors="replace")
        for o, ln in struct.iter_unpack("<II", ch[b"CHDR"])
    ]
    stru, fiel, ohdr, db = ch[b"STRU"], ch[b"FIEL"], ch[b"OHDR"], ch[b"DATA"]

    # Parse InterleavedAnimationSource / NonInterleavedAnimationSource / AnimationData via STRU/FIEL
    anim_data_si = -1
    anim_struct_name = ""
    anim_fields: dict[str, int] = {}
    for si in range(len(stru) // 6):
        ni, fs, fc = struct.unpack_from("<HHH", stru, si * 6)
        if ni < len(strs) and strs[ni] in (
            "InterleavedAnimationSource",
            "NonInterleavedAnimationSource",
            "AnimationData",
        ):
            anim_data_si = si
            anim_struct_name = strs[ni]
            for j in range(fs, fs + fc):
                fni, _ft, fo, _fe = struct.unpack_from("<HHHH", fiel, j * 8)
                if fni < len(strs):
                    anim_fields[strs[fni]] = fo
            break
    if anim_data_si < 0:
        return sb_bytes

    is_non_interleaved = anim_struct_name == "NonInterleavedAnimationSource"
    if is_non_interleaved:
        if not {"keyframes", "channels"} <= anim_fields.keys():
            return sb_bytes
    elif not {"packets", "snapshots", "snapshot_count", "channels"} <= anim_fields.keys():
        return sb_bytes

    # Locate the AnimationData object (typically obj#1)
    ohdr_vals = list(struct.unpack_from(f"<{len(ohdr) // 4}I", ohdr, 0))
    anim_off = -1
    for v in ohdr_vals:
        if (v & 7) == 0:
            off = v >> 3
            if off + 2 <= len(db) and struct.unpack_from("<H", db, off)[0] == anim_data_si:
                anim_off = off
                break
    if anim_off < 0:
        return sb_bytes

    ch_oid = struct.unpack_from("<I", db, anim_off + 2 + anim_fields["channels"])[0]
    if ch_oid >= len(ohdr_vals) or (ohdr_vals[ch_oid] & 7) != 2:
        return sb_bytes

    ch_off = ohdr_vals[ch_oid] >> 3
    ch_elem_type, old_cnt = struct.unpack_from("<II", db, ch_off)
    if old_cnt == 0:
        return sb_bytes

    kept_old_ids: list[int] = []
    encs: list[int] = []
    kept_structs: list[bytes] = []
    for cid in range(old_cnt):
        rec = db[ch_off + 8 + cid * 20 : ch_off + 8 + (cid + 1) * 20]
        ti, id_hash, enc, prop, pni = struct.unpack_from("<IIIII", rec, 0)
        encs.append(enc)
        key = (
            strs[ti] if ti < len(strs) else "",
            id_hash,
            prop,
            strs[pni] if pni < len(strs) else "",
        )
        if key in valid_channels:
            kept_old_ids.append(cid)
            kept_structs.append(rec)

    if len(kept_old_ids) == old_cnt:
        return sb_bytes

    old_to_new = {old_id: new_id for new_id, old_id in enumerate(kept_old_ids)}
    new_cnt = len(kept_old_ids)

    if is_non_interleaved:
        kf_oid = struct.unpack_from("<I", db, anim_off + 2 + anim_fields["keyframes"])[0]
        if kf_oid >= len(ohdr_vals) or (ohdr_vals[kf_oid] & 7) != 2:
            return sb_bytes
        kf_off = ohdr_vals[kf_oid] >> 3
        kf_elem_type, kf_old_cnt = struct.unpack_from("<II", db, kf_off)
        if kf_old_cnt != old_cnt or (kf_elem_type & 0xFFFF) != 0x0010:
            return sb_bytes
        # Element stride from the keyframe struct's FIEL entries (12 bytes in v5.26.1/v119)
        kf_si = kf_elem_type >> 16
        if kf_si >= len(stru) // 6:
            return sb_bytes
        _kni, kf_fs, kf_fc = struct.unpack_from("<HHH", stru, kf_si * 6)
        kf_end = 0
        for j in range(kf_fs, kf_fs + kf_fc):
            _fni, kft, kfo, _kfe = struct.unpack_from("<HHHH", fiel, j * 8)
            kf_end = max(kf_end, kfo + _OT1_FIELD_SIZES.get(kft, 4))
        kf_stride = (kf_end + 3) & ~3
        if kf_stride == 0:
            return sb_bytes
        kept_kf_structs = [
            db[kf_off + 8 + cid * kf_stride : kf_off + 8 + (cid + 1) * kf_stride]
            for cid in kept_old_ids
        ]

        # Compact both arrays in descending DATA offset order so earlier offsets stay valid
        cur_db = db
        cur_ohdr = list(ohdr_vals)
        edits = sorted(
            [
                (ch_off, 8 + old_cnt * 20, struct.pack("<II", ch_elem_type, new_cnt) + b"".join(kept_structs)),
                (kf_off, 8 + kf_old_cnt * kf_stride, struct.pack("<II", kf_elem_type, new_cnt) + b"".join(kept_kf_structs)),
            ],
            key=lambda x: x[0],
            reverse=True,
        )
        for arr_off, old_len, new_payload in edits:
            following = [(v >> 3) for v in cur_ohdr if (v >> 3) > arr_off]
            old_next = min(following) if following else len(cur_db)
            pad = max(0, old_next - (arr_off + old_len))
            repl = new_payload + (b"\x00" * pad)
            delta = len(repl) - (old_next - arr_off)
            cur_db = cur_db[:arr_off] + repl + cur_db[old_next:]
            cur_ohdr = [
                (((v >> 3) + delta) << 3) | (v & 7) if (v >> 3) > arr_off else v
                for v in cur_ohdr
            ]
        new_ohdr_ni = struct.pack(f"<{len(cur_ohdr)}I", *cur_ohdr)
        out_ni: list[tuple[bytes, bytes]] = []
        for c in chunks:
            if c.tag == b"OHDR":
                out_ni.append((b"OHDR", new_ohdr_ni))
            elif c.tag == b"DATA":
                out_ni.append((b"DATA", cur_db))
            elif c.tag == b"ALGN":
                out_ni.append((b"ALGN", b""))
            else:
                out_ni.append((c.tag, c.payload))
        return serialize_sbin(ver, out_ni)

    pk_idx = struct.unpack_from("<I", db, anim_off + 2 + anim_fields["packets"])[0]
    sn_idx = struct.unpack_from("<I", db, anim_off + 2 + anim_fields["snapshots"])[0]
    sn_cnt = struct.unpack_from("<I", db, anim_off + 2 + anim_fields["snapshot_count"])[0]

    # Rebuild packets (BULK[pk_idx]) & snapshots (BULK[sn_idx])
    bulk_list = list(struct.iter_unpack("<II", ch[b"BULK"]))
    barg = ch[b"BARG"]
    pk_off, pk_sz = bulk_list[pk_idx]
    sn_off, sn_sz = bulk_list[sn_idx]
    orig_pkts = barg[pk_off : pk_off + pk_sz]
    orig_snaps = barg[sn_off : sn_off + sn_sz]

    def _enc_sz(e: int) -> int:
        return _ANIM_ENC_PACKED_SIZES[e] if 0 <= e < len(_ANIM_ENC_PACKED_SIZES) else 16

    # Initial frame block: old_cnt consecutive (4B float time + enc_size bytes)
    new_pkts = bytearray()
    init_offsets: list[int] = []
    cur = 0
    for cid in range(old_cnt):
        sz = 4 + _enc_sz(encs[cid])
        init_offsets.append(cur)
        if cid in old_to_new:
            new_pkts.extend(orig_pkts[cur : cur + sz])
        cur += sz

    # Walk packet stream up to 0xFFFF EOF sentinel
    old_to_new_pkt_off: dict[int, int] = {}
    while cur + 2 <= pk_sz:
        cid = struct.unpack_from("<H", orig_pkts, cur)[0]
        if cid == 0xFFFF:
            cur += 2
            break
        if cid >= old_cnt:
            raise ValueError(f"Invalid channel id {cid} >= {old_cnt} at packet offset 0x{cur:x}")
        pkt_sz = 6 + _enc_sz(encs[cid])
        if cur + pkt_sz > pk_sz:
            raise ValueError(f"Truncated animation packet at offset 0x{cur:x}")
        if cid in old_to_new:
            new_off = len(new_pkts)
            old_to_new_pkt_off[cur] = new_off
            new_pkts.extend(struct.pack("<H", old_to_new[cid]))
            new_pkts.extend(orig_pkts[cur + 2 : cur + pkt_sz])
        cur += pkt_sz
    if cur != pk_sz:
        raise ValueError(f"Animation packet walk ended at 0x{cur:x} != 0x{pk_sz:x}")
    new_pkts.extend(b"\xff\xff")

    # Rebuild snapshots
    if sn_cnt > 0:
        expected_sn_sz = sn_cnt * 4 + sn_cnt * old_cnt * 8
        if sn_sz != expected_sn_sz:
            raise ValueError(f"Snapshot buffer size {sn_sz} != expected {expected_sn_sz}")
        new_snaps = bytearray(orig_snaps[: sn_cnt * 4])
        for sidx in range(sn_cnt):
            base_o = sn_cnt * 4 + sidx * old_cnt * 8
            k0_offs = struct.unpack_from(f"<{old_cnt}I", orig_snaps, base_o)
            k1_offs = struct.unpack_from(f"<{old_cnt}I", orig_snaps, base_o + old_cnt * 4)
            for half in (k0_offs, k1_offs):
                mapped = [old_to_new_pkt_off[o] for o in half if o != 0 and o in old_to_new_pkt_off]
                if len(mapped) > new_cnt:
                    mapped = mapped[:new_cnt]
                mapped = ([0] * (new_cnt - len(mapped))) + mapped
                new_snaps.extend(struct.pack(f"<{new_cnt}I", *mapped))
    else:
        new_snaps = bytearray(orig_snaps)

    # Rebuild DATA & OHDR for compacted channels array
    old_arr_len = 8 + old_cnt * 20
    new_arr_len = 8 + new_cnt * 20
    # Compute byte shift to next object in DATA
    following_offs = [(v >> 3) for v in ohdr_vals if (v >> 3) > ch_off]
    old_next_off = min(following_offs) if following_offs else len(db)
    old_pad = old_next_off - (ch_off + old_arr_len)
    if old_pad < 0:
        old_pad = 0
    new_arr_bytes = struct.pack("<II", ch_elem_type, new_cnt) + b"".join(kept_structs) + (b"\x00" * old_pad)
    delta = len(new_arr_bytes) - (old_next_off - ch_off)
    new_db = db[:ch_off] + new_arr_bytes + db[old_next_off:]
    new_ohdr_vals = [
        (((v >> 3) + delta) << 3) | (v & 7) if (v >> 3) > ch_off else v
        for v in ohdr_vals
    ]
    new_ohdr = struct.pack(f"<{len(new_ohdr_vals)}I", *new_ohdr_vals)

    # Rebuild BULK & BARG (16-byte aligned entries, matching downgrade_sbin_v4_to_v3)
    new_bulk_entries: list[tuple[int, int]] = []
    new_barg = bytearray()
    for idx, (off, sz) in enumerate(bulk_list):
        rem = len(new_barg) % 16
        if rem:
            new_barg.extend(b"\x00" * (16 - rem))
        new_off = len(new_barg)
        if idx == pk_idx:
            payload = new_pkts
        elif idx == sn_idx:
            payload = new_snaps
        else:
            payload = barg[off : off + sz]
        new_barg.extend(payload)
        new_bulk_entries.append((new_off, len(payload)))
    rem = len(new_barg) % 16
    if rem:
        new_barg.extend(b"\x00" * (16 - rem))
    new_bulk = b"".join(struct.pack("<II", o, s) for o, s in new_bulk_entries)

    out_chunks: list[tuple[bytes, bytes]] = []
    for c in chunks:
        if c.tag == b"OHDR":
            out_chunks.append((b"OHDR", new_ohdr))
        elif c.tag == b"DATA":
            out_chunks.append((b"DATA", new_db))
        elif c.tag == b"BULK":
            out_chunks.append((b"BULK", new_bulk))
        elif c.tag == b"BARG":
            out_chunks.append((b"BARG", bytes(new_barg)))
        else:
            out_chunks.append((c.tag, c.payload))

    return serialize_sbin(ver, out_chunks)
