"""Firemonkeys DLC asset list parser and `.bin` asset pack builder/verifier.

Exact wire format reverse-engineered from `SIMS3_UNIVERSAL` v5.26.1:
- Pack URL (`0x8193a4`, `0x82cd80`, `0x82ce2c`):
  `http://cdn.skum.eamobile.com/fm-0036/<md5_of_asset_list_txt>.bin`
- Per-entry framing inside `<md5>.bin` (`0x81addc..0x81aea4`, `0xd03660`):
  - `u32 path_hash`: `djb2(asset_path_bytes) % 0x106D643D` (seed=5381)
  - `u32 compressed_size`: byte length of payload that follows
  - `bytes[compressed_size]`: raw asset bytes OR `FMASZ2`/`FMASZ3`/`FMASZ4` stream
  - Client verifies MD5 of the payload matches column 2 of `asset_list_*.txt`,
    and uncompressed size matches column 4 (`0x81b420`).
"""

from __future__ import annotations

import concurrent.futures
import hashlib
import os
import struct
import zlib
from dataclasses import dataclass
from pathlib import Path

from sfp_server.cdn.sbin import DataPushAsset, DataPushAssetList

DJB2_SEED = 5381
DJB2_MOD = 0x106D643D  # 275,604,541 (verified at 0x81ae7c..0x81ae84)
FMASZ3_MAGIC = b"FMASZ3"


def asset_path_hash(path: str | bytes) -> int:
    """Compute the exact 32-bit asset header hash verified at 0x81ae58 & 0xd03660."""
    raw = path.encode("utf-8") if isinstance(path, str) else path
    h = DJB2_SEED
    for b in raw:
        h = (((h << 5) + h) + b) & 0xFFFFFFFF
    return h % DJB2_MOD


@dataclass(frozen=True)
class AssetListEntry:
    path: str
    md5_hex: str
    compressed_size: int
    uncompressed_size: int
    pack_offset: int  # Offset of the 8-byte header inside <pack_md5>.bin

    @property
    def pack_span_size(self) -> int:
        return 8 + self.compressed_size

    @property
    def path_hash(self) -> int:
        return asset_path_hash(self.path)


@dataclass(frozen=True)
class AssetListManifest:
    name: str
    pack_md5: str
    entries: list[AssetListEntry]

    @property
    def pack_filename(self) -> str:
        return f"{self.pack_md5}.bin"

    @property
    def total_pack_bytes(self) -> int:
        return sum(e.pack_span_size for e in self.entries)


def parse_asset_list_bytes(raw_bytes: bytes, *, name: str = "asset_list.txt") -> AssetListManifest:
    """Parse a tab-delimited `asset_list_*.txt` file and compute its pack layout."""
    pack_md5 = hashlib.md5(raw_bytes).hexdigest()
    entries: list[AssetListEntry] = []
    offset = 0

    for line_no, raw_line in enumerate(raw_bytes.decode("utf-8", errors="replace").splitlines(), 1):
        line = raw_line.strip()
        if not line:
            continue
        parts = line.split("\t")
        if len(parts) < 4:
            raise ValueError(f"{name}:{line_no}: expected 4 tab-separated columns, got {len(parts)}")
        rel_path, md5_hex, comp_s, uncomp_s = parts[0], parts[1].lower(), parts[2], parts[3]
        comp_size = int(comp_s)
        uncomp_size = int(uncomp_s)
        if not (0 <= comp_size <= 0xFFFFFFFF) or not (0 <= uncomp_size <= 0xFFFFFFFF):
            raise ValueError(f"{name}:{line_no}: out-of-range size ({comp_size}, {uncomp_size})")
        entries.append(
            AssetListEntry(
                path=rel_path,
                md5_hex=md5_hex,
                compressed_size=comp_size,
                uncompressed_size=uncomp_size,
                pack_offset=offset,
            )
        )
        offset += 8 + comp_size

    return AssetListManifest(name=name, pack_md5=pack_md5, entries=entries)


def parse_asset_list_file(path: Path) -> AssetListManifest:
    return parse_asset_list_bytes(path.read_bytes(), name=path.name)


def pack_entry_bytes(asset_path: str, payload: bytes) -> bytes:
    """Build one 8-byte-framed entry for a Firemonkeys `.bin` DLC pack."""
    header = struct.pack("<II", asset_path_hash(asset_path), len(payload))
    return header + payload


def build_pack_from_files(
    entries: list[tuple[str, bytes]],
) -> tuple[bytes, bytes]:
    """Build both a matching `(asset_list_txt_bytes, pack_bin_bytes)` pair from raw files.

    Stores payloads uncompressed (which `InstallAssetPack` at `0x81b310` copies raw
    whenever the payload does not begin with `FMASZ`).
    """
    list_lines: list[str] = []
    pack_buf = bytearray()
    for rel_path, payload in entries:
        md5_hex = hashlib.md5(payload).hexdigest()
        size = len(payload)
        list_lines.append(f"{rel_path}\t{md5_hex}\t{size}\t{size}")
        pack_buf.extend(pack_entry_bytes(rel_path, payload))

    list_bytes = ("\n".join(list_lines) + ("\n" if list_lines else "")).encode("utf-8")
    return list_bytes, bytes(pack_buf)


def compress_fmasz3(raw: bytes, *, compresslevel: int = 6) -> bytes:
    """Wrap raw asset bytes in Firemonkeys `FMASZ3` (6-byte magic + gzip stream)."""
    comp = zlib.compressobj(compresslevel, zlib.DEFLATED, 31)
    return FMASZ3_MAGIC + comp.compress(raw) + comp.flush()


def decompress_fmasz3(payload: bytes) -> bytes:
    """Decompress a `FMASZ3` payload back to raw asset bytes (or return raw if uncompressed)."""
    if payload.startswith(FMASZ3_MAGIC):
        return zlib.decompress(payload[6:], 31)
    return payload


def _prepare_datapush_item(item: tuple[str, bytes, bool, int]) -> tuple[str, bytes, bytes, bytes, int]:
    rel_path, raw_bytes, compress, compresslevel = item
    uncomp_size = len(raw_bytes)
    uncomp_md5 = hashlib.md5(raw_bytes).digest()

    payload = raw_bytes
    comp_md5 = uncomp_md5
    if compress and not rel_path.lower().endswith(".bar") and uncomp_size >= 128:
        z = compress_fmasz3(raw_bytes, compresslevel=compresslevel)
        if len(z) < uncomp_size:
            payload = z
            comp_md5 = hashlib.md5(payload).digest()

    return rel_path, payload, comp_md5, uncomp_md5, uncomp_size


def build_datapush_pack(
    list_name: str,
    entries: list[tuple[str, bytes]],
    *,
    compress: bool = True,
    compresslevel: int = 6,
) -> tuple[DataPushAssetList, bytes, bytes]:
    """Build a DataPush `(DataPushAssetList, asset_list_txt_bytes, pack_bin_bytes)` triple."""
    tasks = [(rel_path, raw_bytes, compress, compresslevel) for rel_path, raw_bytes in entries]
    if compress and len(tasks) >= 16:
        max_workers = min(8, os.cpu_count() or 4)
        with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as pool:
            prepared = list(pool.map(_prepare_datapush_item, tasks))
    else:
        prepared = [_prepare_datapush_item(t) for t in tasks]

    assets: list[DataPushAsset] = []
    list_lines: list[str] = []
    pack_buf = bytearray()

    for rel_path, payload, comp_md5, uncomp_md5, uncomp_size in prepared:
        comp_size = len(payload)
        assets.append(
            DataPushAsset(
                path=rel_path,
                compressed_md5=comp_md5,
                uncompressed_md5=uncomp_md5,
                compressed_size=comp_size,
                uncompressed_size=uncomp_size,
            )
        )
        list_lines.append(f"{rel_path}\t{comp_md5.hex()}\t{comp_size}\t{uncomp_size}")
        pack_buf.extend(pack_entry_bytes(rel_path, payload))

    list_bytes = ("\n".join(list_lines) + ("\n" if list_lines else "")).encode("utf-8")
    pack_md5 = hashlib.md5(list_bytes).digest()
    asset_list = DataPushAssetList(name=list_name, md5=pack_md5, assets=assets)
    return asset_list, list_bytes, bytes(pack_buf)


def verify_pack_file(manifest: AssetListManifest, pack_path: Path) -> list[str]:
    """Verify every entry's 8-byte header, size, and payload MD5 in a `.bin` pack."""
    errors: list[str] = []
    if not pack_path.exists():
        return [f"Pack file does not exist: {pack_path}"]

    actual_size = pack_path.stat().st_size
    if actual_size != manifest.total_pack_bytes:
        errors.append(
            f"Size mismatch for {pack_path.name}: got {actual_size}, expected {manifest.total_pack_bytes}"
        )

    cur_pos = 0
    buf_chunk = 262144
    with pack_path.open("rb") as fh:
        for entry in manifest.entries:
            if cur_pos != entry.pack_offset:
                fh.seek(entry.pack_offset)
                cur_pos = entry.pack_offset
            hdr = fh.read(8)
            cur_pos += len(hdr)
            if len(hdr) < 8:
                errors.append(f"{entry.path}: truncated header at offset {entry.pack_offset}")
                break
            got_hash, got_len = struct.unpack("<II", hdr)
            if got_hash != entry.path_hash:
                errors.append(
                    f"{entry.path}: header hash 0x{got_hash:08x} != expected 0x{entry.path_hash:08x}"
                )
            if got_len != entry.compressed_size:
                errors.append(
                    f"{entry.path}: header size {got_len} != expected {entry.compressed_size}"
                )
            rem = entry.compressed_size
            md5 = hashlib.md5()
            truncated = False
            while rem > 0:
                chunk = fh.read(min(buf_chunk, rem))
                if not chunk:
                    truncated = True
                    break
                md5.update(chunk)
                cur_pos += len(chunk)
                rem -= len(chunk)
            if truncated:
                errors.append(f"{entry.path}: truncated payload ({entry.compressed_size - rem}/{entry.compressed_size})")
                break
            got_md5 = md5.hexdigest()
            if got_md5 != entry.md5_hex:
                errors.append(f"{entry.path}: md5 {got_md5} != expected {entry.md5_hex}")
    return errors


def load_existing_datapush_pack(list_path: Path, output_dir: Path) -> tuple[DataPushAssetList, set[str]]:
    """Reconstruct a `DataPushAssetList` from an existing `<list>.txt` + `<md5>.bin` without re-packing."""
    list_bytes = list_path.read_bytes()
    manifest = parse_asset_list_bytes(list_bytes, name=list_path.name)
    pack_path = output_dir / manifest.pack_filename
    if not pack_path.is_file():
        raise FileNotFoundError(f"Expected existing pack {pack_path} for {list_path.name}")

    assets: list[DataPushAsset] = []
    covered: set[str] = set()
    with pack_path.open("rb") as fh:
        for entry in manifest.entries:
            fh.seek(entry.pack_offset + 8)
            comp_payload = fh.read(entry.compressed_size)
            raw_payload = decompress_fmasz3(comp_payload)
            assets.append(
                DataPushAsset(
                    path=entry.path,
                    compressed_md5=bytes.fromhex(entry.md5_hex),
                    uncompressed_md5=hashlib.md5(raw_payload).digest(),
                    compressed_size=entry.compressed_size,
                    uncompressed_size=entry.uncompressed_size,
                )
            )
            covered.add(entry.path)
    return DataPushAssetList(name=list_path.name, md5=bytes.fromhex(manifest.pack_md5), assets=assets), covered
