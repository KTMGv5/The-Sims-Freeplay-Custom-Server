"""Saved towns: keep several towns per player and switch between them, also across game versions.

The game knows one cloud save per version: slot `ios` (5.26.1, `ZBIN`) and slot `v119` (`ZBDS`).
Saved towns are extra copies the game never writes to. Loading one puts it into the slot; the player
then picks it up with the game's own "Resume Saved Game".

  * Old town -> v119: the file is used as it is. v119 reads `ZBIN` and upgrades the town itself.
  * v119 town -> 5.26.1: `save_compat.py` converts it. Items the old game doesn't have are a risk.

The game also uploads on its own. Until the device has fetched the loaded town, such an upload is
kept as a saved town instead of replacing the one that was just loaded (the "hold").
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import re
import secrets
import shutil
import threading
import time
from pathlib import Path
from typing import Any

from sfp_server.cloudcell.save_compat import ZBDS_MAGIC, build_meta_db_b64, convert_v119_save_to_v5261
from sfp_server.cloudcell.save_editor import inspect_cloud_save
from sfp_server.storage import ServerStorage

logger = logging.getLogger("sfp.towns")

GAMES = ("v119", "ios")
MAX_NAMED = 10
MAX_AUTO = 5
HOLD_SEC = 3600
_SUMMARY_KEYS = ("level", "simoleons", "lp", "sp", "vip_level", "sim_count", "house_count")
_GUARD = threading.Lock()
_LOCKS: dict[tuple[int, str], threading.RLock] = {}


class TownError(ValueError):
    """A problem the player can be told about."""


def slot_lock(member_id: int, slot_key: str) -> threading.RLock:
    with _GUARD:
        return _LOCKS.setdefault((member_id, slot_key), threading.RLock())


def game_of(raw: bytes) -> str:
    """The game version a save file was written by. The slot doesn't tell: an old town can sit in `v119`."""
    return "v119" if raw.startswith(ZBDS_MAGIC) else "ios"


def summarize(raw: bytes) -> dict[str, Any]:
    try:
        info = inspect_cloud_save(raw)
    except Exception:  # unreadable saves are still kept and can be loaded
        return {}
    return {k: info[k] for k in _SUMMARY_KEYS if k in info}


def md5_pair(raw: bytes) -> tuple[str, str]:
    """`(hex, base64)`: the ETag and Content-MD5 forms."""
    d = hashlib.md5(raw)
    return d.hexdigest(), base64.b64encode(d.digest()).decode("ascii")


def write_atomic(path: Path, raw: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / f".{path.name}.{os.getpid()}.{secrets.token_hex(4)}.tmp"
    try:
        with tmp.open("wb") as fh:
            fh.write(raw)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


class TownLibrary:
    def __init__(self, storage: ServerStorage, data_dir: Path) -> None:
        self.storage = storage
        self.root = (data_dir / "saves").resolve()

    # ---- the slot the game uses --------------------------------------------------------------

    def read_slot(self, row: dict[str, Any] | None) -> bytes | None:
        if row is None:
            return None
        path = Path(str(row["file_path"])).resolve()
        return path.read_bytes() if path.is_relative_to(self.root) and path.is_file() else None

    def install(
        self, member_id: int, slot: str, raw: bytes, *, device_name: str = "", meta: dict[str, str] | None = None,
        hold: bool = True,
    ) -> dict[str, Any]:
        """Write `raw` as the cloud save in `slot`, with metadata the game accepts.

        The game reads `x-amz-meta-db` first and ignores a save without it. It holds the file's MD5,
        so metadata from before an edit or conversion can't be reused.
        """
        md5_hex, md5_b64 = md5_pair(raw)
        meta = dict(meta or {})
        if not _meta_matches(meta, md5_b64):
            meta = {"x-amz-meta-db": build_meta_db_b64(
                md5_b64, device_name=device_name or "Saved town", game=game_of(raw))}
        path = self.root / str(int(member_id)) / f"{slot}.sav"
        with slot_lock(member_id, slot):
            if path.is_file():
                shutil.copyfile(path, path.with_suffix(".sav.bak"))
            write_atomic(path, raw)
            if slot == "v119":
                (path.parent / "ios_compat.sav").unlink(missing_ok=True)
            if hold:
                self.storage.set_kv(_hold_key(member_id, slot), str(int(time.time()) + HOLD_SEC))
            return self.storage.upsert_cloud_save(
                member_id=member_id, slot_key=slot, file_path=str(path), size_bytes=len(raw), md5_hex=md5_hex,
                device_name=device_name, uploaded_header=str(int(time.time())), extra_meta=meta,
            )

    # ---- saved towns -------------------------------------------------------------------------

    def _path(self, member_id: int, file_name: str) -> Path:
        return self.root / str(int(member_id)) / "towns" / file_name

    def keep(
        self, member_id: int, raw: bytes, name: str, *, auto: bool = False, device_name: str = "",
        meta: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        """Add a copy. The same file is never stored twice."""
        md5_hex, _ = md5_pair(raw)
        with slot_lock(member_id, "towns"):
            rows = self.storage.list_saved_towns(member_id)
            same = next((r for r in rows if r["md5_hex"] == md5_hex), None)
            if same is not None:
                return same if auto else self.rename(member_id, int(same["id"]), name)
            if not auto:
                self._check_room(rows)
            file_name = f"{int(time.time())}_{secrets.token_hex(4)}.sav"
            write_atomic(self._path(member_id, file_name), raw)
            row = self.storage.add_saved_town(
                member_id=member_id, name=name, game=game_of(raw), file_name=file_name, size_bytes=len(raw),
                md5_hex=md5_hex, auto=auto, device_name=device_name, summary=summarize(raw), meta=meta or {},
            )
            # Only automatic copies are ever removed on their own
            for old in [r for r in self.storage.list_saved_towns(member_id) if r["auto"]][MAX_AUTO:]:
                self.delete(member_id, int(old["id"]))
            return row

    @staticmethod
    def _check_room(rows: list[dict[str, Any]]) -> None:
        if sum(1 for r in rows if not r["auto"]) >= MAX_NAMED:
            raise TownError(f"You can keep {MAX_NAMED} towns. Delete one first.")

    def rename(self, member_id: int, town_id: int, name: str) -> dict[str, Any]:
        """Naming an automatic copy also makes it permanent."""
        with slot_lock(member_id, "towns"):
            row = self.storage.get_saved_town(member_id, town_id)
            if row is None:
                raise TownError("That town no longer exists.")
            if row["auto"]:
                self._check_room(self.storage.list_saved_towns(member_id))
            self.storage.update_saved_town(town_id, name=name, auto=False)
            return {**row, "name": name, "auto": 0}

    def keep_slot(self, member_id: int, slot: str, name: str, *, auto: bool = False) -> dict[str, Any] | None:
        with slot_lock(member_id, slot):
            row = self.storage.get_cloud_save(member_id, slot)
            raw = self.read_slot(row)
            if row is None or raw is None:
                return None
            return self.keep(member_id, raw, name, auto=auto, device_name=str(row.get("device_name") or ""), meta=_meta(row))

    def delete(self, member_id: int, town_id: int) -> bool:
        row = self.storage.delete_saved_town(member_id, town_id)
        if row is None:
            return False
        self._path(member_id, str(row["file_name"])).unlink(missing_ok=True)
        return True

    def load(self, member_id: int, town_id: int, slot: str) -> dict[str, Any]:
        row = self.storage.get_saved_town(member_id, town_id)
        if row is None:
            raise TownError("That town no longer exists.")
        path = self._path(member_id, str(row["file_name"]))
        if not path.is_file():
            raise TownError("That town's file is missing on the server.")
        return self.switch(member_id, slot, path.read_bytes(), device_name=str(row["name"]), meta=_meta(row))

    def switch(
        self, member_id: int, slot: str, raw: bytes, *, device_name: str = "", meta: dict[str, str] | None = None
    ) -> dict[str, Any]:
        """Put a town into `slot`, converted if needed. The town that was there is kept."""
        if slot not in GAMES:
            raise TownError("Unknown game version.")
        if slot == "ios" and game_of(raw) == "v119":
            try:
                raw, _ = convert_v119_save_to_v5261(raw)
            except Exception as exc:
                logger.warning("Town conversion failed for member %d: %s", member_id, exc)
                raise TownError("That town couldn't be converted for the old game.") from exc
            meta = None
        with slot_lock(member_id, slot):
            self.keep_slot(member_id, slot, "Before switching", auto=True)
            return self.install(member_id, slot, raw, device_name=device_name, meta=meta)

    # ---- hold --------------------------------------------------------------------------------

    def held(self, member_id: int, slot: str) -> bool:
        until = self.storage.get_kv(_hold_key(member_id, slot)) or "0"
        if not (until.isdigit() and int(until) > time.time()):
            return False
        # Deleted meanwhile: there is nothing left to protect
        return self.storage.get_cloud_save(member_id, slot) is not None

    def release(self, member_id: int, slot: str) -> None:
        if self.storage.get_kv(_hold_key(member_id, slot)) not in (None, "0"):
            self.storage.set_kv(_hold_key(member_id, slot), "0")

    # ---- for the panels ----------------------------------------------------------------------

    def overview(self, member_id: int) -> dict[str, Any]:
        current = []
        for slot in GAMES:
            row = self.storage.get_cloud_save(member_id, slot)
            raw = self.read_slot(row)
            if row is None or raw is None:
                continue
            current.append({"slot": slot, "game": game_of(raw), "device": row.get("device_name") or "",
                            "updated_at": row["updated_at"], "waiting": self.held(member_id, slot), **summarize(raw)})
        towns = []
        for r in self.storage.list_saved_towns(member_id):
            towns.append({"id": r["id"], "name": r["name"], "game": r["game"], "auto": bool(r["auto"]),
                          "created_at": r["created_at"], **_json(r["summary_json"])})
        return {"current": current, "towns": towns, "max_towns": MAX_NAMED}


def _hold_key(member_id: int, slot: str) -> str:
    return f"town_hold:{int(member_id)}:{slot}"


def _json(text: Any) -> dict[str, Any]:
    try:
        v = json.loads(text or "{}")
    except (TypeError, ValueError):
        return {}
    return v if isinstance(v, dict) else {}


def _meta(row: dict[str, Any]) -> dict[str, str]:
    return {k: v for k, v in _json(row.get("meta_json")).items() if isinstance(v, str)}


def _meta_matches(meta: dict[str, str], md5_b64: str) -> bool:
    if not meta.get("x-amz-meta-db"):
        return meta.get("x-amz-meta-content-md5") == md5_b64
    try:
        return md5_b64.encode() in base64.b64decode(meta["x-amz-meta-db"])
    except ValueError:
        return False


def clean_name(name: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[\x00-\x1f\x7f]", " ", name)).strip()[:40]
