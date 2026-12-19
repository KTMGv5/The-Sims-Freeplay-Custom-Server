"""Cross-version Cloud Save compatibility helpers (Android v119 ZBDS <-> iOS v5.26.1 ZBIN).

Allows iOS v5.26.1 players to visit Android v119+ neighbors via Party Boat
(`SubSync 10508`) without ever altering the neighbor's native `v119.sav`.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import secrets
import struct
import threading
import time
import zlib
from pathlib import Path
from typing import Any

from sfp_server.cdn.sbin import (
    _OT1_FIELD_SIZES,
    _rebuild_sbin_with_patched_data,
    downgrade_sbin_v4_to_v3,
    parse_sbin_chunks,
    serialize_sbin,
)

ZBIN_MAGIC = b"ZBIN"
ZBDS_MAGIC = b"ZBDS"

# Extended ot==1 field byte sizes (includes 0x17 long string / save-specific tags)
_SAVE_OT1_SIZES: dict[int, int] = {
    **_OT1_FIELD_SIZES,
    2: 1,
    6: 4,
    7: 8,
    8: 8,
    12: 8,
    14: 4,
    16: 4,
    18: 4,
    21: 2,
    22: 4,
    23: 2,
}


_MAX_DECOMPRESSED_SAVE_BYTES = 64 * 1024 * 1024
_COMPAT_LOCKS_GUARD = threading.Lock()
_COMPAT_MEMBER_LOCKS: dict[int, threading.Lock] = {}


def _compat_lock_for_member(member_id: int) -> threading.Lock:
    with _COMPAT_LOCKS_GUARD:
        lock = _COMPAT_MEMBER_LOCKS.get(member_id)
        if lock is None:
            lock = threading.Lock()
            _COMPAT_MEMBER_LOCKS[member_id] = lock
        return lock


def decompress_cloud_save(raw: bytes) -> bytes:
    """Decompress an iOS (`ZBIN`) or Android (`ZBDS`) cloud save into raw `SBIN` bytes."""
    if raw.startswith(ZBDS_MAGIC) and len(raw) > 8:
        gz = raw[8:]
    elif raw.startswith(ZBIN_MAGIC) and len(raw) > 4:
        gz = raw[4:]
    else:
        gz = raw

    if gz.startswith(b"\x1f\x8b"):
        dec = zlib.decompressobj(31)
        out = dec.decompress(gz, _MAX_DECOMPRESSED_SAVE_BYTES)
        if dec.unconsumed_tail or not dec.eof:
            raise ValueError(
                f"Compressed cloud save exceeds {_MAX_DECOMPRESSED_SAVE_BYTES} bytes or is truncated"
            )
        return out
    if gz[:4] == b"SBIN":
        if len(gz) > _MAX_DECOMPRESSED_SAVE_BYTES:
            raise ValueError("Uncompressed cloud save exceeds max allowed size")
        return gz
    raise ValueError("Unsupported cloud save container header")


def compress_zbin(sbin_bytes: bytes, *, compresslevel: int = 6) -> bytes:
    """Wrap raw `SBIN` bytes in iOS `ZBIN` + gzip framing."""
    comp = zlib.compressobj(compresslevel, zlib.DEFLATED, 31)
    return ZBIN_MAGIC + comp.compress(sbin_bytes) + comp.flush()


def _read_ot1_fields(
    data: bytes | bytearray, ohdr: list[int], strs: list[str], oid: int
) -> list[tuple[str, int, int, int]]:
    """Return `(key, ftype, abs_val_off, int_or_raw_val)` for an `ot == 1` table."""
    if oid < 0 or oid >= len(ohdr):
        return []
    off = ohdr[oid] >> 3
    ot = ohdr[oid] & 7
    if ot != 1 or off + 4 > len(data):
        return []
    fc, osz = struct.unpack_from("<HH", data, off)
    nxt = min(len(data), off + osz) if osz >= 4 else len(data)
    pos = 4
    out: list[tuple[str, int, int, int]] = []
    for _ in range(fc):
        if off + pos + 8 > nxt:
            break
        k_idx, ft, voff, _fe = struct.unpack_from("<HHHH", data, off + pos)
        sz = _SAVE_OT1_SIZES.get(ft, 4)
        if voff < pos + 8 or off + voff + sz > nxt:
            break
        key = strs[k_idx] if k_idx < len(strs) else ""
        abs_off = off + voff
        if ft == 5:
            val = struct.unpack_from("<i", data, abs_off)[0]
        elif sz == 2:
            val = struct.unpack_from("<H", data, abs_off)[0]
        elif sz == 1:
            val = data[abs_off]
        elif sz == 8:
            val = struct.unpack_from("<q", data, abs_off)[0]
        else:
            val = struct.unpack_from("<I", data, abs_off)[0]
        out.append((key, ft, abs_off, val))
        pos = (voff + sz + 1) & ~1
    return out


def build_meta_db_b64(
    content_md5_b64: str,
    device_name: str = "Android",
    uploaded_ts: int | None = None,
    *,
    game: str = "ios",
    version: int | None = None,
    platform: int = 0,
) -> str:
    """Build the `x-amz-meta-db` header as `game` ("ios": 5.26.1, "v119") writes it itself.

    `platform` is 0 for iOS and 1 for Android.
    """
    modern = game == "v119"
    strs = ["", "content-md5", content_md5_b64, "device-name",
            (device_name or "Android").encode("utf-8", "replace")[:48].decode("utf-8", "ignore").strip() or "Android",
            "uploaded", "version", "platform", "tiny-build"]
    cdat, chdr = bytearray(), bytearray()
    for s in strs:
        raw = s.encode("utf-8")
        chdr += struct.pack("<II", len(cdat), len(raw))
        cdat += raw + b"\x00"
    ts = int(uploaded_ts if uploaded_ts is not None else time.time())
    fields: list[tuple[int, int, bytes]] = [
        (1, 0x17, struct.pack("<H", 2)),
        (3, 0x17 if modern else 0x0D, struct.pack("<H", 4)),
        (5, 0x05, struct.pack("<i", ts & 0x7FFFFFFF)),
        (6, 0x05, struct.pack("<i", version or (1190 if modern else 400))),
        (7, 0x05, struct.pack("<i", platform)),
        (8, 0x09, b"\x00"),
    ]
    tbl = bytearray()
    for key, ftype, val in fields:
        tbl += struct.pack("<HHHH", key, ftype, len(tbl) + 12, 0) + val
    data = b"\x00\x00\x04\x00" + struct.pack("<HH", len(fields), len(tbl) + 4) + bytes(tbl)
    data += b"\x00" * (-len(data) % 8)
    out = serialize_sbin(4 if modern else 3, [
        (b"STRU", b""), (b"FIEL", b""), (b"ENUM", b""), (b"OHDR", struct.pack("<I", (4 << 3) | 1)),
        (b"DATA", data), (b"CHDR", bytes(chdr)), (b"CDAT", bytes(cdat)),
    ])
    return base64.b64encode(out + b"\x00" * (-len(out) % 4)).decode("ascii")


def _extract_device_info_from_meta(orig_meta_db_b64: str | None) -> tuple[str, int | None]:
    if not orig_meta_db_b64:
        return "Android", None
    try:
        raw = base64.b64decode(orig_meta_db_b64)
        _ver, chunks = parse_sbin_chunks(raw)
        ch = {c.tag: c.payload for c in chunks}
        strs = [
            ch[b"CDAT"][o : o + ln].decode("utf-8", errors="replace")
            for o, ln in struct.iter_unpack("<II", ch[b"CHDR"])
        ]
        ohdr = [val for (val,) in struct.iter_unpack("<I", ch[b"OHDR"])]
        dev_name = "Android"
        uploaded_ts: int | None = None
        if ohdr:
            for k, ft, _abs_off, val in _read_ot1_fields(ch[b"DATA"], ohdr, strs, 0):
                if k == "device-name" and ft in (0x0D, 0x17) and 0 <= val < len(strs) and strs[val]:
                    dev_name = strs[val]
                elif k == "uploaded" and ft == 5 and val > 0:
                    uploaded_ts = int(val)
        return dev_name, uploaded_ts
    except Exception:
        return "Android", None


def convert_v119_save_to_v5261(
    raw_save: bytes,
    orig_meta_db_b64: str | None = None,
    *,
    device_name_hint: str = "",
    uploaded_ts_hint: int | None = None,
    target_version: int = 400,
) -> tuple[bytes, str]:
    """Convert an Android v119 `ZBDS` (`SBIN v4`) cloud save into iOS v5.26.1 `ZBIN` (`SBIN v3`)."""
    sbin_raw = decompress_cloud_save(raw_save)
    v3_sbin = downgrade_sbin_v4_to_v3(sbin_raw)

    ver, chunks = parse_sbin_chunks(v3_sbin)
    if ver != 3:
        raise ValueError(f"Expected SBIN v3 after downgrade, got v{ver}")
    ch = {c.tag: c.payload for c in chunks}
    strs = [
        ch[b"CDAT"][o : o + ln].decode("utf-8", errors="replace")
        for o, ln in struct.iter_unpack("<II", ch[b"CHDR"])
    ]
    ohdr = [val for (val,) in struct.iter_unpack("<I", ch[b"OHDR"])]
    data = bytearray(ch[b"DATA"])

    if not ohdr:
        raise ValueError("Missing SBIN root object header in converted save")

    root_fields = _read_ot1_fields(data, ohdr, strs, 0)
    for k, ft, abs_off, val in root_fields:
        if k == "version" and ft == 5 and val > target_version:
            struct.pack_into("<i", data, abs_off, target_version)
        elif k == "player_data" and ft in (15, 17) and 0 < val < len(ohdr):
            for pk, pft, p_off, pval in _read_ot1_fields(data, ohdr, strs, val):
                if pk == "player_start_version" and pft == 5 and pval > target_version:
                    struct.pack_into("<i", data, p_off, target_version)
        elif k == "version_log" and ft in (15, 17) and 0 < val < len(ohdr):
            v_off = ohdr[val] >> 3
            v_ot = ohdr[val] & 7
            if v_ot == 2 and v_off + 8 <= len(data):
                et, cnt = struct.unpack_from("<II", data, v_off)
                if (et & 0xFFFF) in (0x000F, 0x0011) and v_off + 8 + cnt * 4 <= len(data):
                    for entry_oid in struct.unpack_from(f"<{cnt}I", data, v_off + 8):
                        if 0 < entry_oid < len(ohdr):
                            for ek, eft, e_off, eval_i in _read_ot1_fields(data, ohdr, strs, entry_oid):
                                if ek == "version" and eft == 5 and eval_i > target_version:
                                    struct.pack_into("<i", data, e_off, target_version)

    patched_v3 = _rebuild_sbin_with_patched_data(v3_sbin, bytes(data))
    zbin_bytes = compress_zbin(patched_v3)
    md5_b64 = base64.b64encode(hashlib.md5(zbin_bytes).digest()).decode("ascii")

    dev_from_meta, ts_from_meta = _extract_device_info_from_meta(orig_meta_db_b64)
    final_dev = (device_name_hint or dev_from_meta or "Android").strip()
    meta_db_b64 = build_meta_db_b64(
        content_md5_b64=md5_b64,
        device_name=final_dev,
        uploaded_ts=uploaded_ts_hint or ts_from_meta,
        version=target_version,
    )
    return zbin_bytes, meta_db_b64


def _read_or_build_ios_compat_save_locked(
    saves_root: Path,
    member_id: int,
    v119_save_row: dict[str, Any],
    *,
    load_bytes: bool,
) -> tuple[Path, bytes, int, str, str, str]:
    resolved_root = saves_root.resolve()
    save_dir = (resolved_root / str(member_id)).resolve()
    compat_path = save_dir / "ios_compat.sav"
    meta_cache_path = save_dir / "ios_compat.meta.json"
    src_md5 = str(v119_save_row.get("md5_hex") or "").strip()

    if src_md5 and compat_path.is_file() and meta_cache_path.is_file():
        try:
            cached = json.loads(meta_cache_path.read_text(encoding="utf-8"))
            if cached.get("source_md5") == src_md5 and cached.get("x-amz-meta-db"):
                body = compat_path.read_bytes() if load_bytes else b""
                size_val = len(body) if load_bytes else compat_path.stat().st_size
                return (
                    compat_path,
                    body,
                    size_val,
                    str(cached["md5_hex"]),
                    str(cached["md5_b64"]),
                    str(cached["x-amz-meta-db"]),
                )
        except Exception:
            pass

    src_path = Path(str(v119_save_row["file_path"])).resolve()
    if not src_path.is_relative_to(resolved_root) or not src_path.is_file():
        raise FileNotFoundError(f"Source v119 save missing: {src_path}")

    orig_meta_b64 = ""
    try:
        parsed = json.loads(v119_save_row.get("meta_json") or "{}")
        if isinstance(parsed, dict):
            orig_meta_b64 = str(parsed.get("x-amz-meta-db") or "")
    except Exception:
        pass

    ts_raw = v119_save_row.get("uploaded_header")
    ts_hint = (
        int(ts_raw)
        if isinstance(ts_raw, str) and ts_raw.isascii() and ts_raw.isdigit()
        else int(time.time())
    )
    zbin_bytes, meta_db_b64 = convert_v119_save_to_v5261(
        src_path.read_bytes(),
        orig_meta_db_b64=orig_meta_b64,
        device_name_hint=str(v119_save_row.get("device_name") or ""),
        uploaded_ts_hint=ts_hint,
    )

    digest = hashlib.md5(zbin_bytes)
    md5_hex = digest.hexdigest()
    md5_b64 = base64.b64encode(digest.digest()).decode("ascii")

    save_dir.mkdir(parents=True, exist_ok=True)
    tmp_sav = save_dir / f".ios_compat.{os.getpid()}.{secrets.token_hex(4)}.tmp"
    tmp_meta = save_dir / f".ios_compat.meta.{os.getpid()}.{secrets.token_hex(4)}.tmp"
    meta_obj = {
        "source_md5": src_md5,
        "md5_hex": md5_hex,
        "md5_b64": md5_b64,
        "x-amz-meta-db": meta_db_b64,
    }
    try:
        tmp_sav.write_bytes(zbin_bytes)
        os.replace(tmp_sav, compat_path)
        tmp_meta.write_text(json.dumps(meta_obj), encoding="utf-8")
        os.replace(tmp_meta, meta_cache_path)
    finally:
        for t in (tmp_sav, tmp_meta):
            if t.exists():
                try:
                    t.unlink(missing_ok=True)
                except OSError:
                    pass

    return compat_path, (zbin_bytes if load_bytes else b""), len(zbin_bytes), md5_hex, md5_b64, meta_db_b64


def read_or_build_ios_compat_save(
    saves_root: Path,
    member_id: int,
    v119_save_row: dict[str, Any],
    *,
    load_bytes: bool = True,
) -> tuple[bytes, int, str, str, str]:
    """Thread-safe atomic cache lookup/build returning `(bytes, size, md5_hex, md5_b64, meta_db)`."""
    with _compat_lock_for_member(member_id):
        _p, body, sz, md5_hex, md5_b64, meta_db = _read_or_build_ios_compat_save_locked(
            saves_root, member_id, v119_save_row, load_bytes=load_bytes
        )
        return body, sz, md5_hex, md5_b64, meta_db


def get_or_build_ios_compat_save(
    saves_root: Path,
    member_id: int,
    v119_save_row: dict[str, Any],
) -> tuple[Path, str, str, str]:
    """Return `(compat_sav_path, md5_hex, md5_b64, x_amz_meta_db_b64)` cached for `v119_save_row`."""
    with _compat_lock_for_member(member_id):
        compat_path, _body, _sz, md5_hex, md5_b64, meta_db_b64 = _read_or_build_ios_compat_save_locked(
            saves_root, member_id, v119_save_row, load_bytes=False
        )
        return compat_path, md5_hex, md5_b64, meta_db_b64
