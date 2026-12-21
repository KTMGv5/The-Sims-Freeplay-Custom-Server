"""Clean-room Cloud Save inspector, Town Editor, and Snapshot Manager (`ZBIN` / `ZBDS`).

Supports both iOS v5.26.1 (`ZBIN` + `SBIN v3`) and Android v119 (`ZBDS` + `SBIN v4`)
cloud save containers with full FNV-1 CRC recalculation and reversible atomic snapshots.
"""

from __future__ import annotations

import os
import re
import secrets
import struct
import time
import zlib
from pathlib import Path
from typing import Any

from sfp_server.cdn.sbin import _rebuild_sbin_with_patched_data, parse_sbin_chunks
from sfp_server.cloudcell.save_compat import (
    ZBDS_MAGIC,
    ZBIN_MAGIC,
    _read_ot1_fields,
    compress_zbin,
    decompress_cloud_save,
)

_SAFE_SNAPSHOT_RE = re.compile(r"^[a-zA-Z0-9._-]{1,128}\.sav$")

# Clamped editable bounds (int32-safe across both iOS 32-bit ARMv7 and Android)
SAVE_EDIT_LIMITS: dict[str, tuple[int, int]] = {
    "simoleons": (0, 999_999_999),
    "lp": (0, 9_999_999),
    "sp": (0, 9_999_999),
    "xp": (0, 500_000_000),
    "level": (1, 55),
    "vip_points": (0, 999_999),
    "vip_level": (0, 15),
    "town_value": (0, 999_999_999),
}


def detect_container(raw: bytes) -> str:
    """Return container format identifier: `'ZBIN'`, `'ZBDS'`, or `'SBIN'`."""
    if raw.startswith(ZBDS_MAGIC):
        return "ZBDS"
    if raw.startswith(ZBIN_MAGIC):
        return "ZBIN"
    if raw.startswith(b"SBIN"):
        return "SBIN"
    raise ValueError("Unsupported cloud save container header")


def compress_cloud_save(sbin_bytes: bytes, container: str, *, compresslevel: int = 6) -> bytes:
    """Wrap raw `SBIN` bytes back into `'ZBIN'`, `'ZBDS'`, or raw `'SBIN'`."""
    fmt = (container or "ZBIN").upper()
    if fmt == "ZBIN":
        return compress_zbin(sbin_bytes, compresslevel=compresslevel)
    if fmt == "ZBDS":
        comp = zlib.compressobj(compresslevel, zlib.DEFLATED, 31)
        gz = comp.compress(sbin_bytes) + comp.flush()
        return ZBDS_MAGIC + struct.pack("<I", len(sbin_bytes)) + gz
    if fmt == "SBIN":
        return sbin_bytes
    raise ValueError(f"Unsupported cloud save container {container!r}")


def _unpack_save_tables(
    sbin_bytes: bytes,
) -> tuple[
    int,
    list[str],
    list[int],
    bytearray,
    dict[str, tuple[int, int, int]],
    dict[str, tuple[int, int, int]],
    dict[str, tuple[int, int, int]],
    dict[str, tuple[int, int, int]],
]:
    ver, chunks = parse_sbin_chunks(sbin_bytes)
    cmap = {c.tag: c.payload for c in chunks}
    for req in (b"CHDR", b"CDAT", b"OHDR", b"DATA"):
        if req not in cmap:
            raise ValueError(f"Save SBIN missing {req!r} chunk")
    chdr, cdat, ohdr_b, data_b = cmap[b"CHDR"], cmap[b"CDAT"], cmap[b"OHDR"], cmap[b"DATA"]
    strs = [
        cdat[off : off + ln].decode("utf-8", "replace")
        for off, ln in struct.iter_unpack("<II", chdr)
    ]
    ohdr = list(struct.unpack_from(f"<{len(ohdr_b) // 4}I", ohdr_b, 0))
    data = bytearray(data_b)

    root = {k: (ft, off, v) for k, ft, off, v in _read_ot1_fields(data, ohdr, strs, 0)}
    pd_oid = root["player_data"][2] if "player_data" in root else -1
    if pd_oid < 0:
        raise ValueError("Save SBIN missing root.player_data table")
    pd = {k: (ft, off, v) for k, ft, off, v in _read_ot1_fields(data, ohdr, strs, pd_oid)}

    ms_oid = pd["metascore"][2] if "metascore" in pd else -1
    ms = (
        {k: (ft, off, v) for k, ft, off, v in _read_ot1_fields(data, ohdr, strs, ms_oid)}
        if ms_oid >= 0
        else {}
    )
    vs_oid = pd["vip_status"][2] if "vip_status" in pd else -1
    vs = (
        {k: (ft, off, v) for k, ft, off, v in _read_ot1_fields(data, ohdr, strs, vs_oid)}
        if vs_oid >= 0
        else {}
    )
    return ver, strs, ohdr, data, root, pd, ms, vs


def extract_save_xor_key(
    pd: dict[str, tuple[int, int, int]],
    ms: dict[str, tuple[int, int, int]],
    vs: dict[str, tuple[int, int, int]],
) -> int:
    """Extract the 32-bit XOR obfuscation key embedded in the player's save."""
    if "vip_time_investment_data" in pd:
        return int(pd["vip_time_investment_data"][2]) & 0xFFFFFFFF
    if "simoleons_monthly_card_spend" in pd:
        return int(pd["simoleons_monthly_card_spend"][2]) & 0xFFFFFFFF
    if "extra_townmap_sim_count" in ms:
        return int(ms["extra_townmap_sim_count"][2]) & 0xFFFFFFFF
    if "vip_status" in vs:
        return int(vs["vip_status"][2]) & 0xFFFFFFFF
    raise ValueError("Unable to locate save obfuscation XOR key in player_data")


def _array_len(data: bytearray, ohdr: list[int], oid: int) -> int:
    if oid < 0 or oid >= len(ohdr):
        return 0
    off = ohdr[oid] >> 3
    ot = ohdr[oid] & 7
    if ot != 2 or off + 8 > len(data):
        return 0
    _et, cnt = struct.unpack_from("<II", data, off)
    return int(cnt)


def inspect_cloud_save(raw: bytes) -> dict[str, Any]:
    """Decode currency, level/XP, VIP stats, sim/house counts, and metadata from raw `.sav` bytes."""
    container = detect_container(raw)
    sbin_bytes = decompress_cloud_save(raw)
    ver, _strs, ohdr, data, root, pd, ms, vs = _unpack_save_tables(sbin_bytes)
    xor_key = extract_save_xor_key(pd, ms, vs)

    def _dec_i32(tbl: dict[str, tuple[int, int, int]], key: str) -> int | None:
        if key not in tbl:
            return None
        raw_u32 = int(tbl[key][2]) & 0xFFFFFFFF
        signed = struct.unpack("<i", struct.pack("<I", raw_u32 ^ xor_key))[0]
        return int(signed)

    sim_count = _array_len(data, ohdr, root["sims"][2]) if "sims" in root else 0
    house_count = _array_len(data, ohdr, root["houses"][2]) if "houses" in root else 0
    unlocked_sims = _dec_i32(ms, "unlocked_sims")

    return {
        "container": container,
        "sbin_version": ver,
        "compressed_bytes": len(raw),
        "uncompressed_bytes": len(sbin_bytes),
        "object_count": len(ohdr),
        "xor_key_hex": f"0x{xor_key:08x}",
        "simoleons": _dec_i32(pd, "money") or 0,
        "lp": _dec_i32(pd, "lifeStylePoints") or 0,
        "sp": _dec_i32(pd, "currency3") or 0,
        "town_value": int(pd["townmapValue"][2]) if "townmapValue" in pd else 0,
        "level": _dec_i32(ms, "level") or 1,
        "xp": _dec_i32(ms, "xp") or 0,
        "unlocked_sims": unlocked_sims if unlocked_sims is not None else sim_count,
        "vip_points": _dec_i32(vs, "points") or 0,
        "vip_level": _dec_i32(vs, "last_seen_level") or 0,
        "sim_count": sim_count,
        "house_count": house_count,
        "townmap_sim_count": int(root["townmap_sim_count"][2]) if "townmap_sim_count" in root else sim_count,
        "last_sim_id": int(root["last_sim_id"][2]) if "last_sim_id" in root else 0,
    }


def patch_cloud_save(raw: bytes, updates: dict[str, int]) -> tuple[bytes, dict[str, Any]]:
    """Patch currency/XP/level/VIP/town-value fields in `raw` `.sav` bytes cleanly."""
    if not isinstance(updates, dict) or not updates:
        raise ValueError("updates must be a non-empty dict")

    container = detect_container(raw)
    sbin_bytes = decompress_cloud_save(raw)
    _ver, _strs, _ohdr, data, _root, pd, ms, vs = _unpack_save_tables(sbin_bytes)
    xor_key = extract_save_xor_key(pd, ms, vs)

    def _clamp(name: str, val: Any) -> int:
        lo, hi = SAVE_EDIT_LIMITS[name]
        return max(lo, min(hi, int(val)))

    def _write_xored_i32(tbl: dict[str, tuple[int, int, int]], key: str, value: int) -> None:
        if key not in tbl:
            raise ValueError(f"Save missing expected field {key!r}")
        _ft, abs_off, _cur = tbl[key]
        enc_u32 = (int(value) & 0xFFFFFFFF) ^ xor_key
        struct.pack_into("<I", data, abs_off, enc_u32)

    def _write_plain_i32(tbl: dict[str, tuple[int, int, int]], key: str, value: int) -> None:
        if key not in tbl:
            raise ValueError(f"Save missing expected field {key!r}")
        _ft, abs_off, _cur = tbl[key]
        struct.pack_into("<i", data, abs_off, int(value))

    applied: dict[str, int] = {}
    for field_name, tbl, key in (
        ("simoleons", pd, "money"),
        ("lp", pd, "lifeStylePoints"),
        ("sp", pd, "currency3"),
        ("xp", ms, "xp"),
        ("level", ms, "level"),
        ("vip_points", vs, "points"),
        ("vip_level", vs, "last_seen_level"),
    ):
        if field_name in updates and updates[field_name] is not None:
            val = _clamp(field_name, updates[field_name])
            _write_xored_i32(tbl, key, val)
            applied[field_name] = val

    if "town_value" in updates and updates["town_value"] is not None:
        tv = _clamp("town_value", updates["town_value"])
        _write_plain_i32(pd, "townmapValue", tv)
        if "townmapValue_Max" in pd and int(pd["townmapValue_Max"][2]) < tv:
            _write_plain_i32(pd, "townmapValue_Max", tv)
        applied["town_value"] = tv

    if not applied:
        raise ValueError("No supported editable save fields provided")

    patched_sbin = _rebuild_sbin_with_patched_data(sbin_bytes, bytes(data))
    out_bytes = compress_cloud_save(patched_sbin, container)
    inspected = inspect_cloud_save(out_bytes)
    inspected["applied_fields"] = applied
    return out_bytes, inspected


# ----------------------------------------------------------------------
# Reversible Save Snapshots (data/saves/<member_id>/snapshots/*.sav)
# ----------------------------------------------------------------------
def _snapshots_dir(saves_dir: Path, member_id: int) -> Path:
    root = saves_dir.resolve()
    snap_dir = (root / str(int(member_id)) / "snapshots").resolve()
    if not snap_dir.is_relative_to(root):
        raise ValueError("Invalid snapshot directory path")
    return snap_dir


def create_save_snapshot(
    saves_dir: Path,
    member_id: int,
    slot_key: str,
    raw_bytes: bytes,
    *,
    label: str = "manual",
) -> dict[str, Any]:
    """Atomically archive a timestamped snapshot copy of a cloud save."""
    clean_slot = re.sub(r"[^a-zA-Z0-9._-]", "_", (slot_key or "ios").strip())[:32] or "ios"
    clean_lbl = re.sub(r"[^a-zA-Z0-9._-]", "_", (label or "manual").strip())[:24] or "manual"
    snap_dir = _snapshots_dir(saves_dir, member_id)
    snap_dir.mkdir(parents=True, exist_ok=True)
    ts = int(time.time())
    fname = f"{clean_slot}_{ts}_{clean_lbl}_{secrets.token_hex(3)}.sav"
    dest = (snap_dir / fname).resolve()
    tmp = snap_dir / f".{fname}.{os.getpid()}.tmp"
    tmp.write_bytes(raw_bytes)
    os.replace(tmp, dest)
    return {
        "filename": fname,
        "slot_key": clean_slot,
        "label": clean_lbl,
        "size_bytes": len(raw_bytes),
        "created_at": ts,
    }


def list_save_snapshots(
    saves_dir: Path,
    member_id: int,
    *,
    slot_key: str | None = None,
) -> list[dict[str, Any]]:
    """Return newest-first snapshot metadata for `member_id`."""
    snap_dir = _snapshots_dir(saves_dir, member_id)
    if not snap_dir.is_dir():
        return []
    clean_slot = (
        re.sub(r"[^a-zA-Z0-9._-]", "_", slot_key.strip())[:32]
        if slot_key
        else None
    )
    items: list[dict[str, Any]] = []
    for p in snap_dir.iterdir():
        if not p.is_file() or not _SAFE_SNAPSHOT_RE.match(p.name):
            continue
        if clean_slot and not p.name.startswith(f"{clean_slot}_"):
            continue
        st = p.stat()
        # <slot>_<unix time>_<label>_<random>; slot and label may contain "_" themselves
        m = re.match(r"(.+?)_(\d{9,})_(.+)_[0-9a-f]{6}$", p.stem)
        items.append(
            {
                "filename": p.name,
                "slot_key": m.group(1) if m else p.stem.split("_", 1)[0],
                "created_at": int(m.group(2)) if m else int(st.st_mtime),
                "label": m.group(3) if m else "manual",
                "size_bytes": int(st.st_size),
            }
        )
    items.sort(key=lambda x: (-int(x["created_at"]), x["filename"]))
    return items


def load_save_snapshot(saves_dir: Path, member_id: int, filename: str) -> bytes:
    """Safely read raw `.sav` bytes for a named snapshot (blocks path traversal)."""
    if not filename or not _SAFE_SNAPSHOT_RE.match(filename):
        raise ValueError("Invalid snapshot filename")
    snap_dir = _snapshots_dir(saves_dir, member_id)
    target = (snap_dir / filename).resolve()
    if not target.is_relative_to(snap_dir) or not target.is_file():
        raise FileNotFoundError(f"Snapshot {filename!r} not found")
    return target.read_bytes()
