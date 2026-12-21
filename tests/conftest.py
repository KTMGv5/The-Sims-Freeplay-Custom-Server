"""Shared test helpers, and a fixture that keeps tests on SQLite with an open admin page even when `.env` exists."""

from __future__ import annotations

import os
import struct
import zipfile
from functools import lru_cache
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from sfp_server.cloudcell.blob import BinaryReader, BinaryWriter, double_box, double_unbox
from sfp_server.config import ServerSettings


@pytest.fixture(autouse=True)
def _isolate_env_for_tests(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SFP_DATABASE_URL", "")
    monkeypatch.setenv("SFP_ADMIN_AUTH_ENABLED", "false")
    monkeypatch.setenv("SFP_ADMIN_PORTAL_PATH", "/_sfp_master")


def make_settings(tmp_path: Path, **overrides) -> ServerSettings:
    return ServerSettings(
        data_dir=tmp_path / "data",
        assets_dir=tmp_path / "assets",
        certs_dir=tmp_path / "certs",
        **overrides,
    )


def cc_sync(
    client: TestClient,
    *,
    member_id: int,
    subsyncs: list[tuple[int, int, int, bytes]],
    client_strings: list[str],
    game_version: int = 1665,
    auth_records: list[tuple[int, list[str]]] | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, list[bytes]]:
    """POST a protocol-31 /CC_Sync.php request; returns the member id and one reply blob per subsync."""
    w = BinaryWriter()
    w.write_u32(31)
    w.write_u32(36)
    w.write_u32(game_version)
    w.write_u32(1)
    for s in client_strings:
        w.write_string(s)
    w.write_u32(0)
    w.write_u32(len(auth_records or []))
    for atype, fields in auth_records or []:
        w.write_u32(atype)
        for f in fields:
            w.write_string(f)
    w.write_u32(member_id)
    for sid, ver, flag, payload in subsyncs:
        w.write_u32(sid)
        w.write_u32(ver)
        w.write_u32(flag)
        w.write_sub_blob(payload)

    resp = client.post("/CC_Sync.php", content=double_box(w.to_bytes(), xor_seed=0x21), headers=headers)
    assert resp.status_code == 200
    r = BinaryReader(double_unbox(resp.content))
    assert r.read_u32() == 1
    r.read_u32()  # config version
    out_mid = r.read_u32()
    r.read_bool()
    r.read_bool()
    blobs = [r.read_sub_blob() for _ in subsyncs]
    assert r.read_u32() == 0
    assert r.eof()
    return out_mid, blobs


def sbin_strings(strings: list[str]) -> tuple[bytes, bytes]:
    """The CHDR and CDAT chunks of an SBIN string table."""
    chdr = bytearray()
    cdat = bytearray()
    for s in strings:
        raw = s.encode("utf-8")
        chdr.extend(struct.pack("<II", len(cdat), len(raw)))
        cdat.extend(raw + b"\x00")
    while len(cdat) % 4:
        cdat.append(0)
    return bytes(chdr), bytes(cdat)


def pack_ot1_table(fields: list[tuple[int, int, bytes]]) -> bytes:
    """Build a valid `ot == 1` SBIN table (`(key_idx, ftype, val_bytes)`)."""
    pos = 4
    tbl = bytearray()
    for k_idx, ft, val_bytes in fields:
        voff = pos + 8
        tbl.extend(struct.pack("<HHHH", k_idx, ft, voff, 0))
        tbl.extend(val_bytes)
        if (len(val_bytes) % 2) != 0:
            tbl.append(0)
        pos = len(tbl) + 4
    return struct.pack("<HH", len(fields), pos) + bytes(tbl)


@lru_cache(maxsize=1)
def game_segments(ipa: str) -> tuple[bytes, dict[str, tuple[int, int, int, int]]]:
    """The 5.26.1 executable in `ipa` and its segments: name -> (vmaddr, vmsize, fileoff, filesize)."""
    with zipfile.ZipFile(ipa) as zf:
        data = zf.read(next(n for n in zf.namelist() if n.endswith(".app/SIMS3_UNIVERSAL")))
    segs = {}
    off = 28
    for _ in range(struct.unpack_from("<I", data, 16)[0]):
        cmd, size = struct.unpack_from("<II", data, off)
        if cmd == 1:  # LC_SEGMENT
            segs[data[off + 8:off + 24].rstrip(b"\0").decode()] = struct.unpack_from("<IIII", data, off + 24)
        off += size
    return data, segs


def game_ipa_or_skip() -> str:
    ipa = os.environ.get("SFP_IPA_5261_PATH")
    if not ipa or not Path(ipa).is_file():
        pytest.skip("SFP_IPA_5261_PATH not set")
    return ipa


def game_words(vmaddr: int, count: int = 4) -> list[int]:
    """Words at an unslid address of the real 5.26.1 executable; skips the test without SFP_IPA_5261_PATH."""
    data, segs = game_segments(game_ipa_or_skip())
    for seg_vm, _vmsize, fileoff, filesize in segs.values():
        if seg_vm <= vmaddr < seg_vm + filesize:
            return list(struct.unpack_from(f"<{count}I", data, fileoff + vmaddr - seg_vm))
    raise AssertionError(f"{vmaddr:#x} is not in the executable")
