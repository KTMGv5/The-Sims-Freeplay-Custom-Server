"""Dynamic World Weather Scheduler & Daily Login Streak Rewards."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import hashlib
import json
import logging
import os
from pathlib import Path
import re
import tempfile
import time
from typing import Any
import zipfile

from sfp_server.cdn.game_tweaks import (
    VALID_TIME_OF_DAY_MODES,
    VALID_WEATHER_MODES,
    get_world_weather,
    rebuild_android_v119_weather_datapush,
    set_world_weather,
)
from sfp_server.config import ServerSettings
from sfp_server.storage import ServerStorage

logger = logging.getLogger("sfp.scheduler")

VALID_SCHEDULE_MODES: tuple[str, ...] = ("manual", "cycle", "realistic")

DEFAULT_WEATHER_PLAYLIST: list[dict[str, str]] = [
    {"weather": "sunny", "time_of_day": "day"},
    {"weather": "sunny", "time_of_day": "night"},
    {"weather": "stormy", "time_of_day": "daynight"},
    {"weather": "snow_xmas", "time_of_day": "daynight"},
]

DEFAULT_WEATHER_SCHEDULE: dict[str, Any] = {
    "enabled": False,
    "mode": "manual",
    "interval_minutes": 30,
    "playlist": list(DEFAULT_WEATHER_PLAYLIST),
    "current_index": 0,
    "last_rotated_at": 0,
}

# 7-day escalating daily login bonus table (PT + optional in-game Ad-Hoc gift)
DAILY_REWARD_SCHEDULE: list[dict[str, Any]] = [
    {"day": 1, "points": 150, "reward_spec": "", "title": "Day 1 Bonus", "gift_label": "+150 PT"},
    {"day": 2, "points": 250, "reward_spec": "", "title": "Day 2 Streak", "gift_label": "+250 PT"},
    {"day": 3, "points": 400, "reward_spec": "simoleons:100000", "title": "Day 3 Streak", "gift_label": "+400 PT + 100K §"},
    {"day": 4, "points": 500, "reward_spec": "lifepoints:50", "title": "Day 4 Streak", "gift_label": "+500 PT + 50 LP"},
    {"day": 5, "points": 650, "reward_spec": "socialpoints:50", "title": "Day 5 Streak", "gift_label": "+650 PT + 50 SP"},
    {"day": 6, "points": 800, "reward_spec": "simoleons:250000,lifepoints:100", "title": "Day 6 Streak", "gift_label": "+800 PT + 250K § + 100 LP"},
    {"day": 7, "points": 1200, "reward_spec": "simoleons:500000,lifepoints:200,socialpoints:200", "title": "Day 7 Grand Streak!", "gift_label": "+1200 PT + Mega Gift"},
]


def _normalize_playlist(raw_list: Any) -> list[dict[str, str]]:
    if not isinstance(raw_list, list) or not raw_list:
        return [dict(x) for x in DEFAULT_WEATHER_PLAYLIST]
    out: list[dict[str, str]] = []
    for item in raw_list[:16]:
        if not isinstance(item, dict):
            continue
        w = str(item.get("weather") or "sunny").strip().lower()
        t = str(item.get("time_of_day") or "daynight").strip().lower()
        if w in VALID_WEATHER_MODES and t in VALID_TIME_OF_DAY_MODES:
            out.append({"weather": w, "time_of_day": t})
    return out or [dict(x) for x in DEFAULT_WEATHER_PLAYLIST]


def normalize_weather_schedule(raw: dict[str, Any] | None) -> dict[str, Any]:
    """Validate and normalize the persisted auto-weather schedule dict."""
    base = {
        "enabled": False,
        "mode": "manual",
        "interval_minutes": 30,
        "playlist": [dict(x) for x in DEFAULT_WEATHER_PLAYLIST],
        "current_index": 0,
        "last_rotated_at": 0,
    }
    if not isinstance(raw, dict):
        return base
    if "enabled" in raw and raw["enabled"] is not None:
        base["enabled"] = bool(raw["enabled"])
    if "mode" in raw and raw["mode"] is not None:
        m = str(raw["mode"]).strip().lower()
        if m in VALID_SCHEDULE_MODES:
            base["mode"] = m
    if "interval_minutes" in raw and raw["interval_minutes"] is not None:
        base["interval_minutes"] = max(1, min(1440, int(raw["interval_minutes"])))
    if "playlist" in raw and raw["playlist"] is not None:
        base["playlist"] = _normalize_playlist(raw["playlist"])
    if "current_index" in raw and raw["current_index"] is not None:
        base["current_index"] = max(0, int(raw["current_index"])) % len(base["playlist"])
    if "last_rotated_at" in raw and raw["last_rotated_at"] is not None:
        base["last_rotated_at"] = max(0, int(raw["last_rotated_at"]))
    return base


def get_weather_schedule(storage: ServerStorage) -> dict[str, Any]:
    """Read current auto-weather schedule configuration from `server_kv`."""
    saved = storage.get_kv("weather_schedule_config")
    if saved:
        try:
            parsed = json.loads(saved)
            if isinstance(parsed, dict):
                return normalize_weather_schedule(parsed)
        except (ValueError, TypeError):
            pass
    return normalize_weather_schedule(None)


def set_weather_schedule(storage: ServerStorage, updates: dict[str, Any]) -> dict[str, Any]:
    """Merge updates into weather schedule config and persist in `server_kv`."""
    current = get_weather_schedule(storage)
    merged = dict(current)
    for k in ("enabled", "mode", "interval_minutes", "playlist", "current_index", "last_rotated_at"):
        if k in updates and updates[k] is not None:
            merged[k] = updates[k]
    norm = normalize_weather_schedule(merged)
    storage.set_kv("weather_schedule_config", json.dumps(norm))
    return norm


def _realistic_slot_for_time(now_ts: float) -> dict[str, str]:
    """Pick weather/time-of-day naturally from UTC/local hour and month."""
    dt = datetime.fromtimestamp(now_ts)
    hour = dt.hour
    tod = "day" if 6 <= hour < 19 else "night"
    # Winter months favor occasional snow; afternoon buckets rotate storm/sunny
    if dt.month in (12, 1, 2):
        weather = "snow_xmas" if (hour % 3 == 0 or dt.month == 12) else ("snow" if hour % 2 == 0 else "sunny")
    elif hour in (15, 16, 21, 22):
        weather = "stormy"
    else:
        weather = "sunny"
    return {"weather": weather, "time_of_day": tod}


def advance_weather_schedule(
    storage: ServerStorage,
    cfg: ServerSettings,
    *,
    force: bool = False,
    now_ts: float | None = None,
) -> dict[str, Any] | None:
    """Advance weather according to schedule if due (or `force=True`)."""
    sched = get_weather_schedule(storage)
    mode = sched["mode"]
    if not force:
        if not sched["enabled"] or mode == "manual":
            return None
        now = float(now_ts if now_ts is not None else time.time())
        interval_sec = int(sched["interval_minutes"]) * 60
        last_rot = int(sched.get("last_rotated_at") or 0)
        if last_rot > 0 and (now - last_rot) < interval_sec:
            return None
    else:
        now = float(now_ts if now_ts is not None else time.time())

    if mode == "realistic":
        slot = _realistic_slot_for_time(now)
        next_idx = sched["current_index"]
    else:
        playlist = sched["playlist"]
        next_idx = (int(sched["current_index"]) + 1) % len(playlist)
        slot = playlist[next_idx]

    updated_ww = set_world_weather(
        storage,
        {
            "enabled": True,
            "weather": slot["weather"],
            "time_of_day": slot["time_of_day"],
        },
    )
    android_summary = rebuild_android_v119_weather_datapush(
        cfg.assets_dir,
        cfg.data_dir / "base_sbins",
        updated_ww,
    )
    updated_sched = set_weather_schedule(
        storage,
        {
            "current_index": next_idx,
            "last_rotated_at": int(now),
        },
    )
    return {
        "world_weather": updated_ww,
        "schedule": updated_sched,
        "android_v119_weather": android_summary,
    }


async def run_weather_scheduler_loop(
    storage: ServerStorage,
    cfg: ServerSettings,
    stop_event: asyncio.Event,
    *,
    poll_interval_sec: float = 15.0,
) -> None:
    """Background asyncio task rotating world weather and syncing community events when due."""
    from sfp_server.community import sync_active_community_events

    while not stop_event.is_set():
        try:
            res = await asyncio.to_thread(advance_weather_schedule, storage, cfg)
            if res is not None:
                ww = res["world_weather"]
                logger.info(
                    "Auto-rotated world weather -> %s / %s (rev=%s)",
                    ww.get("weather"),
                    ww.get("time_of_day"),
                    ww.get("revision"),
                )
        except Exception as exc:
            logger.warning("Weather scheduler loop tick failed: %s", exc)
        try:
            await asyncio.to_thread(sync_active_community_events, storage, cfg)
        except Exception as exc:
            logger.warning("Community event scheduler tick failed: %s", exc)
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=poll_interval_sec)
        except asyncio.TimeoutError:
            continue


# ----------------------------------------------------------------------
# Daily Login Streak Rewards
# ----------------------------------------------------------------------
def _utc_day_str(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d")


def _yesterday_utc_str(ts: float) -> str:
    dt = datetime.fromtimestamp(ts, tz=timezone.utc) - timedelta(days=1)
    return dt.strftime("%Y-%m-%d")


def _daily_kv_key(account_id: int) -> str:
    return f"daily_streak_acct_{int(account_id)}"


def get_daily_status(
    storage: ServerStorage,
    account_id: int,
    *,
    now_ts: float | None = None,
) -> dict[str, Any]:
    """Return current streak state and next claimable Daily Bonus reward."""
    now = float(now_ts if now_ts is not None else time.time())
    today = _utc_day_str(now)
    yesterday = _yesterday_utc_str(now)

    raw = storage.get_kv(_daily_kv_key(account_id))
    streak = 0
    last_claim_day = ""
    total_claims = 0
    if raw:
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                streak = max(0, int(parsed.get("streak_days") or 0))
                last_claim_day = str(parsed.get("last_claim_day") or "")
                total_claims = max(0, int(parsed.get("total_claims") or 0))
        except (ValueError, TypeError):
            pass

    already_claimed_today = (last_claim_day == today)
    effective_streak = streak if last_claim_day in (today, yesterday) else 0
    next_day = (effective_streak % 7) + 1 if not already_claimed_today else ((effective_streak - 1) % 7) + 1
    reward = dict(DAILY_REWARD_SCHEDULE[next_day - 1])

    return {
        "account_id": int(account_id),
        "streak_days": effective_streak,
        "next_day": next_day,
        "can_claim": not already_claimed_today,
        "last_claim_day": last_claim_day,
        "today_utc": today,
        "total_claims": total_claims,
        "next_reward": reward,
        "schedule": DAILY_REWARD_SCHEDULE,
    }


def claim_daily_reward(
    storage: ServerStorage,
    account_id: int,
    *,
    now_ts: float | None = None,
) -> tuple[bool, dict[str, Any]]:
    """Claim today's Daily Login Streak Bonus (1x per UTC day), crediting PT + optional Ad-Hoc gift."""
    now = float(now_ts if now_ts is not None else time.time())
    status = get_daily_status(storage, account_id, now_ts=now)
    if not status["can_claim"]:
        return False, {
            "error": "already_claimed_today",
            "message": "Today's Daily Bonus was already claimed. Come back tomorrow UTC!",
            **status,
        }

    next_day = int(status["next_day"])
    reward = dict(DAILY_REWARD_SCHEDULE[next_day - 1])
    points = int(reward["points"])

    adj = storage.adjust_playtime_points(account_id, points)
    if adj is None:
        return False, {"error": "account_not_found", "message": "Account not found."}

    gift_queued = False
    gift_id = None
    spec = str(reward.get("reward_spec") or "").strip()
    if spec and adj.get("member_id") is not None:
        gift = storage.create_adhoc_gift(
            member_id=int(adj["member_id"]),
            reward_spec=spec,
            title=str(reward["title"]),
            message=f"Daily Login Day {next_day} bonus (+{points} PT + in-game reward)!",
        )
        gift_queued = True
        gift_id = int(gift["id"])

    new_streak = int(status["streak_days"]) + 1
    new_total = int(status["total_claims"]) + 1
    today = status["today_utc"]
    storage.set_kv(
        _daily_kv_key(account_id),
        json.dumps(
            {
                "streak_days": new_streak,
                "last_claim_day": today,
                "total_claims": new_total,
                "updated_at": int(now),
            }
        ),
    )

    msg = f"Day {next_day} Daily Bonus: +{points} PT"
    if gift_queued:
        msg += " + in-game gift queued!"

    return True, {
        "ok": True,
        "streak_day": next_day,
        "streak_days": new_streak,
        "points_awarded": points,
        "gift_queued": gift_queued,
        "gift_id": gift_id,
        "reward_spec": spec,
        "balance": adj["balance"],
        "message": msg,
        "daily_bonus": get_daily_status(storage, account_id, now_ts=now),
    }


def list_daily_rewards_overview(storage: ServerStorage, *, now_ts: float | None = None) -> dict[str, Any]:
    """Summarize daily reward streaks across all private accounts for `/admin/daily-rewards`."""
    now = float(now_ts if now_ts is not None else time.time())
    rows = []
    for acct in storage.list_private_accounts():
        st = get_daily_status(storage, int(acct["account_id"]), now_ts=now)
        rows.append(
            {
                "account_id": int(acct["account_id"]),
                "username": acct["username"],
                "display_name": acct["display_name"],
                "member_id": acct["member_id"],
                "streak_days": st["streak_days"],
                "can_claim": st["can_claim"],
                "last_claim_day": st["last_claim_day"],
                "total_claims": st["total_claims"],
                "next_day": st["next_day"],
            }
        )
    return {
        "today_utc": _utc_day_str(now),
        "schedule": DAILY_REWARD_SCHEDULE,
        "accounts": rows,
        "world_weather": get_world_weather(storage),
        "weather_schedule": get_weather_schedule(storage),
    }


# ----------------------------------------------------------------------
# Automated Rolling Backups (PostgreSQL SQL dump / SQLite + Cloud Saves)
# ----------------------------------------------------------------------
SAFE_BACKUP_NAME_RE = re.compile(r"^sfp-auto-[0-9_]{15}\.zip$")


def create_full_backup_zip(storage: ServerStorage, cfg: ServerSettings) -> bytes:
    """Build an atomic `.zip` containing a consistent DB snapshot and all cloud saves."""
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp = Path(tmpdir)
        db_filename = storage.export_backup(tmp)
        db_artifact = tmp / db_filename

        zip_path = tmp / "sfp_backup.zip"
        with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.write(db_artifact, arcname=db_filename)
            saves_root = (cfg.data_dir / "saves").resolve()
            if saves_root.is_dir():
                for p in sorted(saves_root.rglob("*")):
                    if p.is_file():
                        rel = p.relative_to(cfg.data_dir)
                        zf.write(p, arcname=str(rel))
        return zip_path.read_bytes()


def list_rolling_backups(cfg: ServerSettings) -> list[dict[str, Any]]:
    bdir = cfg.backups_dir.resolve()
    if not bdir.is_dir():
        return []
    out: list[dict[str, Any]] = []
    for p in sorted(bdir.iterdir(), reverse=True):
        if not p.is_file() or not SAFE_BACKUP_NAME_RE.match(p.name):
            continue
        st = p.stat()
        out.append(
            {
                "filename": p.name,
                "size_bytes": int(st.st_size),
                "size_kb": round(st.st_size / 1024, 1),
                "created_at": int(st.st_mtime),
            }
        )
    return out


def _mirror_rolling_backup(cfg: ServerSettings, src: Path) -> str:
    """Copy a finished backup to `rolling_backup_mirror_dir` and prune it. Never raises."""
    raw_dir = (cfg.rolling_backup_mirror_dir or "").strip()
    if not raw_dir:
        return ""
    try:
        mdir = Path(raw_dir).expanduser()
        mdir.mkdir(parents=True, exist_ok=True)
        if mdir.resolve() == cfg.backups_dir.resolve():
            return ""
        tmp = mdir / f".{src.name}.{os.getpid()}.tmp"
        tmp.write_bytes(src.read_bytes())
        os.replace(tmp, mdir / src.name)
        keep = max(1, int(cfg.rolling_backup_mirror_keep))
        existing = [
            p for p in sorted(mdir.iterdir(), reverse=True)
            if p.is_file() and SAFE_BACKUP_NAME_RE.match(p.name)
        ]
        for stale in existing[keep:]:
            try:
                stale.unlink()
            except OSError:
                pass
        return str(mdir / src.name)
    except OSError as exc:
        logger.warning("Backup mirror to %s failed: %s", raw_dir, exc)
        return ""


def write_rolling_backup(storage: ServerStorage, cfg: ServerSettings) -> dict[str, Any]:
    """Create a timestamped backup `.zip` in `data/backups/` and prune older ones."""
    cfg.backups_dir.mkdir(parents=True, exist_ok=True)
    blob = create_full_backup_zip(storage, cfg)
    ts_str = time.strftime("%Y%m%d_%H%M%S", time.gmtime())
    fname = f"sfp-auto-{ts_str}.zip"
    dest = (cfg.backups_dir / fname).resolve()
    tmp = cfg.backups_dir / f".{fname}.{os.getpid()}.tmp"
    tmp.write_bytes(blob)
    os.replace(tmp, dest)
    storage.set_kv("last_rolling_backup_at", str(int(time.time())))

    keep = max(1, int(cfg.rolling_backup_keep))
    existing = [
        p for p in sorted(cfg.backups_dir.iterdir(), reverse=True)
        if p.is_file() and SAFE_BACKUP_NAME_RE.match(p.name)
    ]
    for stale in existing[keep:]:
        try:
            stale.unlink()
        except OSError:
            pass

    mirror = _mirror_rolling_backup(cfg, dest)

    st = dest.stat()
    return {
        "mirrored_to": mirror,
        "filename": fname,
        "size_bytes": int(st.st_size),
        "size_kb": round(st.st_size / 1024, 1),
        "created_at": int(st.st_mtime),
    }


async def run_rolling_backup_loop(
    storage: ServerStorage,
    cfg: ServerSettings,
    stop_event: asyncio.Event,
    *,
    poll_interval_sec: float = 300.0,
) -> None:
    """Background asyncio task periodically writing rolling `.zip` backups."""
    interval_sec = max(300.0, float(cfg.rolling_backup_interval_hours) * 3600.0)
    while not stop_event.is_set():
        try:
            last_raw = storage.get_kv("last_rolling_backup_at")
            last_ts = float(last_raw) if last_raw else 0.0
            if time.time() - last_ts >= interval_sec:
                res = await asyncio.to_thread(write_rolling_backup, storage, cfg)
                logger.info(
                    "Created rolling backup %s (%.1f KiB)",
                    res["filename"],
                    res["size_kb"],
                )
        except Exception as exc:
            logger.warning("Rolling backup loop failed: %s", exc)
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=poll_interval_sec)
        except asyncio.TimeoutError:
            continue


# ----------------------------------------------------------------------
# Plugin Registry Scanner (`data/tweak` + `data/plugins`)
# ----------------------------------------------------------------------
def _file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def scan_plugins_on_disk(storage: ServerStorage, cfg: ServerSettings) -> list[dict[str, Any]]:
    """Sync known modular iOS/Android packages from `data/tweak` & `data/plugins` into DB."""
    from sfp_server import __version__

    # Built-in modular Addons pack in data/tweak
    addons_deb = cfg.tweak_dir / "sfp-private-addons.deb"
    if addons_deb.is_file():
        storage.upsert_plugin(
            plugin_id="com.sfp.plugin.addons",
            name="Private Edition Addons",
            version=__version__,
            platform="ios",
            required_role="player",
            filename="sfp-private-addons.deb",
            description="Game fixes (train station / town map and park crashes) plus server world weather, including weather skies on the town map.",
            sha256=_file_sha256(addons_deb),
            size_bytes=addons_deb.stat().st_size,
        )

    # Any other package dropped into data/plugins/ is registered generically.
    # Entries whose file is gone (e.g. the retired 2.4 plugin suite) are pruned.
    present: set[str] = {"sfp-private-addons.deb"} if addons_deb.is_file() else set()
    pdir = cfg.plugins_dir
    if pdir.is_dir():
        for p in sorted(pdir.iterdir()):
            if not p.is_file() or p.suffix.lower() not in (".deb", ".apk"):
                continue
            present.add(p.name)
            stem = re.sub(r"[^a-zA-Z0-9._-]", "_", p.stem)
            stem = stem[len("sfp-plugin-"):] if stem.lower().startswith("sfp-plugin-") else stem
            plat = "android" if p.suffix.lower() == ".apk" else "ios"
            meta = {
                "plugin_id": f"com.sfp.plugin.{stem.lower()}",
                "name": stem.replace("-", " ").replace("_", " ").title(),
                "platform": plat,
                "required_role": "player",
                "description": f"Dynamic modular plugin ({p.name}).",
            }
            storage.upsert_plugin(
                plugin_id=meta["plugin_id"],
                name=meta["name"],
                version=__version__,
                platform=meta["platform"],
                required_role=meta["required_role"],
                filename=p.name,
                description=meta["description"],
                sha256=_file_sha256(p),
                size_bytes=p.stat().st_size,
            )

    for row in storage.list_plugins():
        if str(row.get("filename") or "") not in present:
            storage.delete_plugin(str(row["plugin_id"]))

    return storage.list_plugins()
