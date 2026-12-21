"""Clean-room server-driven game tuning & Online Store Specials unlockers (SBIN v3).

Modifies DataPush-overridable `/published/data/*.sb` files cleanly in-place with
full `SBIN v3` chunk FNV-1 CRC recalculation and integrity validation:
  - `tweaks.sb`: baby/egg timers, XP multiplier, daily rewards, cupcake cost, move speeds, camera zoom/pitch
  - `construction_pricing.sb`: room/pool/patio/basement remodel refund percentage (up to 100%)
  - `vip.sb`: VIP points scaling for levels 1..15 (`vip_levels` inline array)
  - `dynamic_sales.sb`, `sales_modifications.sb`, `timed_events_mtx.sb`: unlocks Specials Tab Online Store bundles
"""

from __future__ import annotations

import hashlib
import json
import os
import struct
import threading
import time
from pathlib import Path
from typing import Any

from sfp_server.cdn.backport import SbinDoc
from sfp_server.cdn.homestore_opt import validate_v3_sbin_integrity
from sfp_server.cdn.pack import (
    build_datapush_pack,
    decompress_fmasz3,
    load_existing_datapush_pack,
    parse_asset_list_bytes,
    verify_pack_file,
)
from sfp_server.cdn.sbin import (
    _OT1_FIELD_SIZES,
    _rebuild_sbin_with_patched_data,
    build_datapush_manifest_sb,
    clear_sbin_unlock_symbols,
    convert_sbin_event_buildable_costs_to_simoleons,
    disable_sbin_killswitches,
    parse_sbin_chunks,
    serialize_sbin,
    shift_sbin_event_dates,
)

_TWEAKS_APPLY_LOCK = threading.Lock()

BASE_TWEAK_FILES: tuple[str, ...] = (
    "tweaks.sb",
    "construction_pricing.sb",
    "vip.sb",
    "dynamic_sales.sb",
    "sales_modifications.sb",
    "timed_events_mtx.sb",
    "killswitch.sb",
    "actions.sb",
    "buildable_lots.sb",
    "motives.sb",
    "aging.sb",
    "careers.sb",
)

CUSTOM_LOADING_TICKERS: dict[str, str] = {
    "STRING_LOADING_TICKER_01": "Welcome to The Sims FreePlay: Private Edition — no timers, no ads, full DLC.",
    "STRING_LOADING_TICKER_02": "Tap the floating SFP pill anytime for 60 FPS, live weather, and Playtime rewards.",
    "STRING_LOADING_TICKER_03": "Use the Party Boat to visit towns on both iOS v5.26.1 and Android v119 clients!",
    "STRING_LOADING_TICKER_04": "Playtime Store purchases use points earned while playing — zero real money needed.",
    "STRING_LOADING_TICKER_05": "Higher-star furniture still boosts speed even more alongside Private Edition scaling.",
    "STRING_LOADING_TICKER_06": "Remodeling refunds and VIP points can be tuned live in the /admin Private Edition studio.",
    "STRING_LOADING_TICKER_07": "AdColony, Draper, and telemetry SDKs are stripped in Private Edition for smoother FPS.",
    "STRING_LOADING_TICKER_08": "Keep Sims Inspired with cupcakes or satisfied needs for boosted XP & Simoleon payouts.",
    "STRING_LOADING_TICKER_09": "Cross-version saves keep your own town strictly separate while sharing Party Boat visits.",
    "STRING_LOADING_TICKER_10": "Switch presets (Classic, Private Edition, Sandbox, Hardcore) anytime from /admin.",
    "STRING_LOADING_TICKER_11": "Check the Online Store Specials tab for unlocked event & seasonal item bundles.",
    "STRING_LOADING_TICKER_12": "Camera zoom & pitch limits are unlocked so you can inspect every corner of your builds.",
    "STRING_LOADING_TICKER_13": "Promoted careers pay out faster to fund multi-story mansions, basements, and pools.",
    "STRING_LOADING_TICKER_14": "60 FPS adaptive unlock automatically engages on dual-core 1 GB+ devices like iPad 4.",
    "STRING_LOADING_TICKER_15": "Stuck on a DataPush prompt? Tap Fix Stuck Update in the SFP Hub pill to reset cache.",
}

STOCK_LOADING_TICKERS: dict[str, str] = {
    "STRING_LOADING_TICKER_01": "Complete tasks to earn Lifestyle Points",
    "STRING_LOADING_TICKER_02": "Keep Sims' needs satisfied to make them 'Inspired'",
    "STRING_LOADING_TICKER_03": "'Inspired' Sims earn more XP and Simoleons for completing actions",
    "STRING_LOADING_TICKER_04": "Sims earn more XP and Simoleons for actions completed at their own house",
    "STRING_LOADING_TICKER_05": "Use higher star-rated objects to complete actions faster",
    "STRING_LOADING_TICKER_06": "Dogs can dig up Simoleons and Lifestyle Points",
    "STRING_LOADING_TICKER_07": "Cats are great at finding Simoleons and Lifestyle Points",
    "STRING_LOADING_TICKER_08": "Use Lifestyle Points to instantly finish actions",
    "STRING_LOADING_TICKER_09": "Use Lifestyle Points to instantly finish construction of Houses, Workplaces and Businesses",
    "STRING_LOADING_TICKER_10": "Use Cupcakes to instantly make Sims 'Inspired'",
    "STRING_LOADING_TICKER_11": "Earn big XP bonuses for reaching relationship milestones",
    "STRING_LOADING_TICKER_12": "Careers are a great way to earn Simoleons and XP",
    "STRING_LOADING_TICKER_13": "Sims who get promoted at work earn more Simoleons and XP",
    "STRING_LOADING_TICKER_14": "Use your Inventory to move furniture between houses.",
    "STRING_LOADING_TICKER_15": "Skill up in hobbies and careers to increase your chances of winning at the Competition Center",
}

GAME_TWEAK_PRESETS: dict[str, dict[str, Any]] = {
    "classic": {
        "preset": "classic",
        "baby_time_sec": 86400,
        "egg_time_sec": 86400,
        "action_time_scale": 1.0,
        "build_time_scale": 1.0,
        "motive_decay_scale": 1.0,
        "career_income_mult": 1.0,
        "xp_multiplier": 1.0,
        "daily_reward_pct": 0.005,
        "cupcake_lp_cost": 5,
        "move_speed_multiplier": 1.0,
        "camera_unlock": False,
        "refund_percent": 50,
        "vip_points_scale": 1.0,
        "free_age_control": False,
        "debloat_ads_telemetry": True,
        "zero_lp_quick_complete": False,
        "vip_double_drops": False,
        "custom_branding": False,
        "unlock_specials_store": True,
    },
    "fast_fun": {
        "preset": "fast_fun",
        "baby_time_sec": 900,
        "egg_time_sec": 900,
        "action_time_scale": 0.35,
        "build_time_scale": 0.15,
        "motive_decay_scale": 0.35,
        "career_income_mult": 2.0,
        "xp_multiplier": 2.0,
        "daily_reward_pct": 0.02,
        "cupcake_lp_cost": 1,
        "move_speed_multiplier": 1.3,
        "camera_unlock": True,
        "refund_percent": 100,
        "vip_points_scale": 0.15,
        "free_age_control": True,
        "debloat_ads_telemetry": True,
        "zero_lp_quick_complete": False,
        "vip_double_drops": True,
        "custom_branding": True,
        "unlock_specials_store": True,
    },
    "sandbox": {
        "preset": "sandbox",
        "baby_time_sec": 60,
        "egg_time_sec": 60,
        "action_time_scale": 0.05,
        "build_time_scale": 0.02,
        "motive_decay_scale": 0.0,
        "career_income_mult": 4.0,
        "xp_multiplier": 4.0,
        "daily_reward_pct": 0.05,
        "cupcake_lp_cost": 0,
        "move_speed_multiplier": 1.6,
        "camera_unlock": True,
        "refund_percent": 100,
        "vip_points_scale": 0.05,
        "free_age_control": True,
        "debloat_ads_telemetry": True,
        "zero_lp_quick_complete": True,
        "vip_double_drops": True,
        "custom_branding": True,
        "unlock_specials_store": True,
    },
    "hardcore": {
        "preset": "hardcore",
        "baby_time_sec": 86400,
        "egg_time_sec": 86400,
        "action_time_scale": 1.0,
        "build_time_scale": 1.0,
        "motive_decay_scale": 1.0,
        "career_income_mult": 1.0,
        "xp_multiplier": 1.0,
        "daily_reward_pct": 0.005,
        "cupcake_lp_cost": 5,
        "move_speed_multiplier": 1.0,
        "camera_unlock": True,
        "refund_percent": 50,
        "vip_points_scale": 0.5,
        "free_age_control": False,
        "debloat_ads_telemetry": True,
        "zero_lp_quick_complete": False,
        "vip_double_drops": False,
        "custom_branding": True,
        "unlock_specials_store": True,
    },
}

DEFAULT_TWEAKS_CONFIG: dict[str, Any] = dict(GAME_TWEAK_PRESETS["fast_fun"])

VALID_WEATHER_MODES: tuple[str, ...] = ("auto", "sunny", "snow", "snow_xmas", "stormy")
VALID_TIME_OF_DAY_MODES: tuple[str, ...] = ("auto", "day", "night", "daynight")
DEFAULT_WORLD_WEATHER: dict[str, Any] = {
    "enabled": False,
    "weather": "sunny",
    "time_of_day": "daynight",
    "revision": 0,
    "updated_at": 0,
}


def normalize_world_weather(raw: dict[str, Any] | None, *, strict: bool = False) -> dict[str, Any]:
    """Validate and normalize a server-wide world weather state dict."""
    base = dict(DEFAULT_WORLD_WEATHER)
    if not isinstance(raw, dict):
        return base
    if "enabled" in raw and raw["enabled"] is not None:
        base["enabled"] = bool(raw["enabled"])
    if "weather" in raw and raw["weather"] is not None:
        w = str(raw["weather"]).strip().lower()
        if w not in VALID_WEATHER_MODES:
            if strict:
                raise ValueError(f"Invalid weather mode {w!r}; expected one of {VALID_WEATHER_MODES}")
        else:
            base["weather"] = w
    if "time_of_day" in raw and raw["time_of_day"] is not None:
        tod = str(raw["time_of_day"]).strip().lower()
        if tod not in VALID_TIME_OF_DAY_MODES:
            if strict:
                raise ValueError(f"Invalid time_of_day {tod!r}; expected one of {VALID_TIME_OF_DAY_MODES}")
        else:
            base["time_of_day"] = tod
    if "revision" in raw and raw["revision"] is not None:
        base["revision"] = max(0, int(raw["revision"]))
    if "updated_at" in raw and raw["updated_at"] is not None:
        base["updated_at"] = max(0, int(raw["updated_at"]))
    return base


def get_world_weather(storage: Any) -> dict[str, Any]:
    """Read current server-wide world weather settings from ServerStorage KV."""
    saved = (
        storage.get_kv("world_weather_config")
        if hasattr(storage, "get_kv")
        else storage.get_all_kv().get("world_weather_config")
    )
    if saved:
        try:
            parsed = json.loads(saved)
            if isinstance(parsed, dict):
                return normalize_world_weather(parsed)
        except (ValueError, TypeError):
            pass
    return dict(DEFAULT_WORLD_WEATHER)


def set_world_weather(storage: Any, updates: dict[str, Any]) -> dict[str, Any]:
    """Merge updates into server-wide world weather, bump revision, and persist."""
    current = get_world_weather(storage)
    merged = dict(current)
    for k in ("enabled", "weather", "time_of_day"):
        if k in updates and updates[k] is not None:
            merged[k] = updates[k]
    norm = normalize_world_weather(merged, strict=True)
    norm["revision"] = int(current.get("revision", 0)) + 1
    norm["updated_at"] = int(time.time())
    storage.set_kv("world_weather_config", json.dumps(norm))
    return norm


def normalize_tweaks_config(raw: dict[str, Any] | None) -> dict[str, Any]:
    """Clamp and normalize a game tweaks configuration dict."""
    base = dict(DEFAULT_TWEAKS_CONFIG)
    if isinstance(raw, dict):
        preset_name = str(raw.get("preset") or "").strip().lower()
        if preset_name in GAME_TWEAK_PRESETS and len(raw) == 1:
            return dict(GAME_TWEAK_PRESETS[preset_name])
        if preset_name in GAME_TWEAK_PRESETS:
            base = dict(GAME_TWEAK_PRESETS[preset_name])
        if "preset" in raw:
            base["preset"] = preset_name or "custom"
        for k, lo, hi, cast in (
            ("baby_time_sec", 30, 86400, int),
            ("egg_time_sec", 30, 86400, int),
            ("action_time_scale", 0.05, 2.0, float),
            ("build_time_scale", 0.02, 2.0, float),
            ("motive_decay_scale", 0.0, 2.0, float),
            ("career_income_mult", 0.5, 5.0, float),
            ("xp_multiplier", 0.5, 10.0, float),
            ("daily_reward_pct", 0.001, 0.25, float),
            ("cupcake_lp_cost", 0, 20, int),
            ("move_speed_multiplier", 0.5, 3.0, float),
            ("refund_percent", 10, 100, int),
            ("vip_points_scale", 0.01, 2.0, float),
        ):
            if k in raw and raw[k] is not None:
                val = cast(raw[k])
                base[k] = max(lo, min(hi, val))
        for bk in (
            "camera_unlock",
            "free_age_control",
            "debloat_ads_telemetry",
            "zero_lp_quick_complete",
            "vip_double_drops",
            "custom_branding",
            "unlock_specials_store",
        ):
            if bk in raw and raw[bk] is not None:
                base[bk] = bool(raw[bk])
    return base


def _iter_ot1_key_positions(doc: SbinDoc, oid: int = 0) -> dict[str, tuple[int, int]]:
    """Return `{key: (ftype, abs_val_offset)}` for `ot == 1` table `oid`."""
    off, ot, nxt = doc.obj_bounds(oid)
    if ot != 1 or off + 4 > nxt:
        raise ValueError(f"Object {oid} is not a valid ot==1 table")
    fc, _osz = struct.unpack_from("<HH", doc.data, off)
    pos = 4
    out: dict[str, tuple[int, int]] = {}
    for _ in range(fc):
        if off + pos + 8 > nxt:
            break
        k_idx, ft, voff, _fe = struct.unpack_from("<HHHH", doc.data, off + pos)
        sz = _OT1_FIELD_SIZES.get(ft, 4)
        if voff < pos + 8 or off + voff + sz > nxt:
            break
        key = doc.strs[k_idx] if k_idx < len(doc.strs) else ""
        if key:
            out[key] = (ft, off + voff)
        pos = (voff + sz + 1) & ~1
    return out


def patch_tweaks_sb(raw_v3: bytes, cfg: dict[str, Any]) -> tuple[bytes, dict[str, Any]]:
    """Patch `tweaks.sb` gameplay, camera, movement, and XP/reward scalars in-place."""
    c = normalize_tweaks_config(cfg)
    doc = SbinDoc(raw_v3)
    fields = _iter_ot1_key_positions(doc, 0)
    data = bytearray(doc.data)
    changed: dict[str, Any] = {}

    def _set_num(key: str, val: int | float) -> None:
        if key not in fields:
            return
        ft, abs_off = fields[key]
        if ft == 5:
            struct.pack_into("<i", data, abs_off, int(round(val)))
            changed[key] = int(round(val))
        elif ft == 9:
            data[abs_off] = 1 if int(val) else 0
            changed[key] = int(bool(val))
        elif ft == 10:
            struct.pack_into("<f", data, abs_off, float(val))
            changed[key] = round(float(val), 4)

    _set_num("BABY_BUILDING_TIME", int(c["baby_time_sec"]))
    _set_num("EGG_INCUBATION_TIME", int(c["egg_time_sec"]))
    _set_num("XP_DEFAULT_FACTOR", float(c["xp_multiplier"]))
    _set_num("PLATINUM_MOOD_ACTION_XP_MODIFIER", 1.5 * float(c["xp_multiplier"]))
    _set_num("DAILY_REWARD_PERCENTAGE", float(c["daily_reward_pct"]))
    _set_num("CUPCAKE_LIFEPOINTS_COST", int(c["cupcake_lp_cost"]))
    _set_num("VIP_PROFESSION_DOUBLE_RESOURCE_DROPS_ALWAYS", 1 if c["vip_double_drops"] else 0)
    if float(c["action_time_scale"]) < 1.0:
        _set_num(
            "INSPIRATION_SECONDS_PER_INSPIRATION_TICKET",
            max(300, int(round(86400 * float(c["action_time_scale"])))),
        )
    if c["debloat_ads_telemetry"]:
        _set_num("CLICK_TELEMETRY_TRACKING_PROBABILITY", 0.0)
        _set_num("GAME_TIME_TELEMETRY_TRACKING_PROBABILITY", 0.0)
        _set_num("TELEMETRY_CATEGORY_THRESHOLD_COUNT", 0)

    spd = float(c["move_speed_multiplier"])
    if abs(spd - 1.0) > 1e-4:
        for k in (
            "MOVE_SPEED_WALK",
            "MOVE_SPEED_RUN",
            "MOVE_SPEED_TODDLER_WALK",
            "MOVE_TEEN_SPEED_MALE_WALK",
            "MOVE_TEEN_SPEED_FEMALE_WALK",
            "MOVE_SPEED_DOG_WALK",
            "MOVE_SPEED_DOG_TROT",
            "MOVE_SPEED_CAT_WALK",
            "MOVE_SPEED_CAT_TROT",
        ):
            if k in fields and fields[k][0] == 10:
                cur = struct.unpack_from("<f", data, fields[k][1])[0]
                _set_num(k, cur * spd)

    if c["camera_unlock"]:
        _set_num("CAMERA_PITCH_MIN", -75.0)
        _set_num("CAMERA_PITCH_MAX", -5.0)
        _set_num("CAMERA_MIN_ZOOM_IPAD", 0.08)
        _set_num("CAMERA_MAX_ZOOM_IPAD", 1.25)
        _set_num("CAMERA_MIN_ZOOM_MAP_IPAD", 0.08)
        _set_num("CAMERA_MAX_ZOOM_MAP_IPAD", 0.95)
        _set_num("CAMERA_MIN_ZOOM_BUILD_MODE_IPHONE", 0.12)
        _set_num("CAMERA_MAX_ZOOM_BUILD_MODE_IPHONE", 1.15)
        _set_num("UI_SCROLL_FAST_FRICTION_MULTIPLIER", 0.55)

    out_bytes = _rebuild_sbin_with_patched_data(raw_v3, bytes(data))
    validate_v3_sbin_integrity("/published/data/tweaks.sb", out_bytes)
    return out_bytes, changed


def patch_construction_pricing_sb(raw_v3: bytes, refund_pct: int = 100) -> tuple[bytes, dict[str, int]]:
    """Patch room/pool/patio/basement remodel refund percentages in `construction_pricing.sb`."""
    pct = max(10, min(100, int(refund_pct)))
    doc = SbinDoc(raw_v3)
    fields = _iter_ot1_key_positions(doc, 0)
    data = bytearray(doc.data)
    changed: dict[str, int] = {}
    for k in (
        "room_refund_percent",
        "pool_refund_percent",
        "patio_refund_percent",
        "basement_refund_percent",
    ):
        if k in fields and fields[k][0] == 5:
            struct.pack_into("<i", data, fields[k][1], pct)
            changed[k] = pct
    out_bytes = _rebuild_sbin_with_patched_data(raw_v3, bytes(data))
    validate_v3_sbin_integrity("/published/data/construction_pricing.sb", out_bytes)
    return out_bytes, changed


def patch_vip_sb(raw_v3: bytes, points_scale: float = 0.15) -> tuple[bytes, dict[str, Any]]:
    """Scale `vip_points_required` thresholds in `vip.sb` so VIP tiers unlock with Playtime Store."""
    scale = max(0.01, min(2.0, float(points_scale)))
    doc = SbinDoc(raw_v3)
    arr_oid, _ = doc.find_root_array_oid("vip_levels")
    arr_off, arr_ot, arr_nxt = doc.obj_bounds(arr_oid)
    if arr_ot != 2:
        raise ValueError("vip_levels is not an array")
    et, cnt = struct.unpack_from("<II", doc.data, arr_off)
    si = et >> 16
    stride = (arr_nxt - (arr_off + 8)) // cnt if cnt else 36
    flds = {fn: fo for fn, _ft, fo, _fe in doc.structs[si][1]}
    lvl_fo = flds["level"]
    pts_fo = flds["vip_points_required"]

    data = bytearray(doc.data)
    scaled_rows: list[tuple[int, int]] = []
    for i in range(cnt):
        base = arr_off + 8 + i * stride
        lvl = struct.unpack_from("<i", data, base + lvl_fo)[0]
        pts = struct.unpack_from("<i", data, base + pts_fo)[0]
        if lvl > 0 and pts > 0:
            new_pts = max(1, int(round(pts * scale)))
            struct.pack_into("<i", data, base + pts_fo, new_pts)
            scaled_rows.append((lvl, new_pts))

    out_bytes = _rebuild_sbin_with_patched_data(raw_v3, bytes(data))
    validate_v3_sbin_integrity("/published/data/vip.sb", out_bytes)
    return out_bytes, {"scale": scale, "vip_levels": scaled_rows}


def patch_specials_store_sb(
    raw_v3: bytes,
    *,
    filename: str = "specials.sb",
    start_year: int = 2025,
    end_year: int = 2035,
) -> tuple[bytes, int]:
    """Activate Specials Tab Online Store bundles by keeping `DateRange` / `Date` active."""
    cur, ks_n = disable_sbin_killswitches(raw_v3)
    doc = SbinDoc(cur)
    dr_sis = {i for i, (n, _) in enumerate(doc.structs) if n == "DateRange"}
    dt_sis = {i for i, (n, _) in enumerate(doc.structs) if n in ("Date", "DateTime")}
    data = bytearray(doc.data)
    patched_dates = 0

    for oid in range(len(doc.ohdr)):
        off, ot, nxt = doc.obj_bounds(oid)
        if ot == 0 and off + 2 <= nxt and nxt <= len(data):
            si = struct.unpack_from("<H", data, off)[0]
            if si >= len(doc.structs):
                continue
            if si in dr_sis:
                # DateRange: inline DateTime start_time at +0, ptr to DateTime end_time at +20
                if off + 2 + 24 <= nxt:
                    y = struct.unpack_from("<i", data, off + 2)[0]
                    if 2010 <= y <= 2030:
                        struct.pack_into("<i", data, off + 2, start_year)
                        patched_dates += 1
                    end_oid = struct.unpack_from("<I", data, off + 2 + 20)[0]
                    if end_oid != 0xFFFFFFFF and end_oid < len(doc.ohdr):
                        eoff, eot, enxt = doc.obj_bounds(end_oid)
                        if eot == 0 and eoff + 6 <= enxt and enxt <= len(data):
                            struct.pack_into("<i", data, eoff + 2, end_year)
                            patched_dates += 1
            else:
                for fn, ft, fo, fe in doc.structs[si][1]:
                    if ft == 0x10 and fe in dr_sis and off + 2 + fo + 24 <= nxt:
                        y = struct.unpack_from("<i", data, off + 2 + fo)[0]
                        if 2010 <= y <= 2030:
                            struct.pack_into("<i", data, off + 2 + fo, start_year)
                            patched_dates += 1
                        end_oid = struct.unpack_from("<I", data, off + 2 + fo + 20)[0]
                        if end_oid != 0xFFFFFFFF and end_oid < len(doc.ohdr):
                            eoff, eot, enxt = doc.obj_bounds(end_oid)
                            if eot == 0 and eoff + 6 <= enxt and enxt <= len(data):
                                struct.pack_into("<i", data, eoff + 2, end_year)
                                patched_dates += 1
        elif ot == 2 and off + 8 <= nxt and nxt <= len(data):
            et, cnt = struct.unpack_from("<II", data, off)
            if (et & 0xFFFF) == 0x10 and cnt > 0:
                si = et >> 16
                if si < len(doc.structs):
                    stride = (nxt - (off + 8)) // cnt
                    if stride >= 24 and si in dr_sis:
                        for i in range(cnt):
                            elem_off = off + 8 + i * stride
                            if elem_off + 24 > nxt:
                                break
                            y = struct.unpack_from("<i", data, elem_off)[0]
                            if 2010 <= y <= 2030:
                                struct.pack_into("<i", data, elem_off, start_year)
                                patched_dates += 1
                            end_oid = struct.unpack_from("<I", data, elem_off + 20)[0]
                            if end_oid != 0xFFFFFFFF and end_oid < len(doc.ohdr):
                                eoff, eot, enxt = doc.obj_bounds(end_oid)
                                if eot == 0 and eoff + 6 <= enxt and enxt <= len(data):
                                    struct.pack_into("<i", data, eoff + 2, end_year)
                                    patched_dates += 1
                    elif stride > 0:
                        dr_fos = [fo for _fn, ft, fo, fe in doc.structs[si][1] if ft == 0x10 and fe in dr_sis]
                        if dr_fos:
                            for i in range(cnt):
                                elem_off = off + 8 + i * stride
                                if elem_off + stride > nxt:
                                    break
                                for fo in dr_fos:
                                    if elem_off + fo + 24 > nxt:
                                        continue
                                    y = struct.unpack_from("<i", data, elem_off + fo)[0]
                                    if 2010 <= y <= 2030:
                                        struct.pack_into("<i", data, elem_off + fo, start_year)
                                        patched_dates += 1
                                    end_oid = struct.unpack_from("<I", data, elem_off + fo + 20)[0]
                                    if end_oid != 0xFFFFFFFF and end_oid < len(doc.ohdr):
                                        eoff, eot, enxt = doc.obj_bounds(end_oid)
                                        if eot == 0 and eoff + 6 <= enxt and enxt <= len(data):
                                            struct.pack_into("<i", data, eoff + 2, end_year)
                                            patched_dates += 1

    if patched_dates > 0:
        cur = _rebuild_sbin_with_patched_data(cur, bytes(data))
    if dt_sis:
        cur, shifted_dt = shift_sbin_event_dates(cur, year_delta=10, min_year=2012, max_year=2020)
        patched_dates += shifted_dt

    validate_v3_sbin_integrity(f"/published/data/{filename}", cur)
    return cur, patched_dates + ks_n


def _struct_field_map(doc: SbinDoc, struct_name: str) -> tuple[int, dict[str, tuple[int, int]]]:
    for idx, (name, flds) in enumerate(doc.structs):
        if name == struct_name:
            return idx, {fn: (ft, fo) for fn, ft, fo, _fe in flds}
    raise ValueError(f"Missing struct {struct_name!r}")


def _rebuild_chunks_with_strings(raw_v3: bytes, strs: list[str]) -> bytes:
    """Re-serialize `SBIN v3` replacing `CHDR` and `CDAT` while leaving other chunks intact."""
    ver, chunks = parse_sbin_chunks(raw_v3)
    chdr = bytearray()
    cdat = bytearray()
    for s in strs:
        b = s.encode("utf-8")
        chdr.extend(struct.pack("<II", len(cdat), len(b)))
        cdat.extend(b)
        cdat.append(0)
    out_chunks: list[tuple[bytes, bytes]] = []
    for c in chunks:
        if c.tag == b"CHDR":
            out_chunks.append((b"CHDR", bytes(chdr)))
        elif c.tag == b"CDAT":
            out_chunks.append((b"CDAT", bytes(cdat)))
        else:
            out_chunks.append((c.tag, c.payload))
    return serialize_sbin(ver, out_chunks)


def patch_killswitch_sb(
    raw_v3: bytes,
    *,
    debloat_ads: bool = True,
    zero_lp_qc: bool = False,
) -> tuple[bytes, dict[str, int]]:
    """Disable ad/telemetry/tracking killswitches and optionally toggle zero-LP quick complete."""
    doc = SbinDoc(raw_v3)
    arr_oid, _ = doc.find_root_array_oid("killswitches")
    off, ot, nxt = doc.obj_bounds(arr_oid)
    if ot != 2:
        raise ValueError("killswitches is not an array")
    et, cnt = struct.unpack_from("<II", doc.data, off)
    if (et & 0xFFFF) not in (0x000F, 0x0011):
        raise ValueError(f"Unexpected killswitches element type 0x{et:x}")

    feat_si, fmap = _struct_field_map(doc, "Feature")
    fid_fo = fmap["featureid"][1]
    en_fo = fmap["enabled"][1]
    data = bytearray(doc.data)

    debloat_exact = {
        "FEATURE_CRASHLYTICS_LOGGING",
        "FEATURE_LIFE_ORB_PROGRESS_CAPS",
        "FEATURE_ENABLE_AGE_GATE",
        "FEATURE_ENABLE_SHARE_BUTTON",
    }
    debloat_prefixes = ("FEATURE_ENABLE_DRAPER", "FEATURE_ENABLE_EASQUARED")

    disabled_count = 0
    zero_qc_val = 1 if zero_lp_qc else 0
    for oid in struct.unpack_from(f"<{cnt}I", data, off + 8):
        o2, t2, _ = doc.obj_bounds(oid)
        if t2 != 0 or struct.unpack_from("<H", data, o2)[0] != feat_si:
            continue
        fid_idx = struct.unpack_from("<H", data, o2 + 2 + fid_fo)[0]
        fid = doc.strs[fid_idx] if fid_idx < len(doc.strs) else ""
        if debloat_ads and (fid in debloat_exact or fid.startswith(debloat_prefixes)):
            data[o2 + 2 + en_fo] = 0
            disabled_count += 1
        elif fid == "FEATURE_ZERO_LP_QC_ON_COMPLETE_ACTIONS":
            data[o2 + 2 + en_fo] = zero_qc_val

    out_bytes = _rebuild_sbin_with_patched_data(raw_v3, bytes(data))
    validate_v3_sbin_integrity("/published/data/killswitch.sb", out_bytes)
    return out_bytes, {"disabled_features": disabled_count, "zero_lp_quick_complete": zero_qc_val}


def patch_actions_sb(raw_v3: bytes, *, time_scale: float = 0.35) -> tuple[bytes, dict[str, Any]]:
    """Scale `Phase.loop_time` across all timed actions while preserving 1s/sentinel values."""
    scale = max(0.05, min(2.0, float(time_scale)))
    doc = SbinDoc(raw_v3)
    ph_si, pmap = _struct_field_map(doc, "Phase")
    lt_fo = pmap["loop_time"][1]
    data = bytearray(doc.data)
    scaled = 0

    if abs(scale - 1.0) > 1e-4:
        for oid in range(len(doc.ohdr)):
            off, ot, nxt = doc.obj_bounds(oid)
            if ot == 0 and off + 2 + lt_fo + 4 <= nxt:
                if struct.unpack_from("<H", data, off)[0] == ph_si:
                    cur = struct.unpack_from("<i", data, off + 2 + lt_fo)[0]
                    if 1 < cur < 0x00FFFFFF:
                        nxt_val = max(5, int(round(cur * scale)))
                        struct.pack_into("<i", data, off + 2 + lt_fo, nxt_val)
                        scaled += 1
            elif ot == 2 and off + 8 <= nxt:
                et, cnt = struct.unpack_from("<II", data, off)
                if (et >> 16) == ph_si and (et & 0xFFFF) == 0x10 and cnt > 0:
                    stride = (nxt - (off + 8)) // cnt
                    for i in range(cnt):
                        pos = off + 8 + i * stride + lt_fo
                        cur = struct.unpack_from("<i", data, pos)[0]
                        if 1 < cur < 0x00FFFFFF:
                            nxt_val = max(5, int(round(cur * scale)))
                            struct.pack_into("<i", data, pos, nxt_val)
                            scaled += 1

    out_bytes = _rebuild_sbin_with_patched_data(raw_v3, bytes(data)) if scaled > 0 else raw_v3
    validate_v3_sbin_integrity("/published/data/actions.sb", out_bytes)
    return out_bytes, {"scale": scale, "phases_scaled": scaled}


def patch_buildable_lots_sb(
    raw_v3: bytes,
    *,
    time_scale: float = 0.15,
    free_sim_move: bool = True,
) -> tuple[bytes, dict[str, Any]]:
    """Scale construction timers (`BuildableLot`, `Business`, `HouseData`, `SimData`) and sim move costs."""
    scale = max(0.02, min(2.0, float(time_scale)))
    doc = SbinDoc(raw_v3)
    target_times: dict[int, int] = {}
    for sname in ("BuildableLot", "Business", "HouseData", "SimData"):
        for idx, (n, flds) in enumerate(doc.structs):
            if n == sname:
                for fn, ft, fo, _fe in flds:
                    if fn == "time" and ft == 5:
                        target_times[idx] = fo

    data = bytearray(doc.data)
    scaled = 0
    if abs(scale - 1.0) > 1e-4:
        for oid in range(len(doc.ohdr)):
            off, ot, nxt = doc.obj_bounds(oid)
            if ot == 0 and off + 2 <= nxt:
                si = struct.unpack_from("<H", data, off)[0]
                if si in target_times and off + 2 + target_times[si] + 4 <= nxt:
                    pos = off + 2 + target_times[si]
                    cur = struct.unpack_from("<i", data, pos)[0]
                    if cur > 0:
                        struct.pack_into("<i", data, pos, max(10, int(round(cur * scale))))
                        scaled += 1
            elif ot == 2 and off + 8 <= nxt:
                et, cnt = struct.unpack_from("<II", data, off)
                si = et >> 16
                if si in target_times and (et & 0xFFFF) == 0x10 and cnt > 0:
                    stride = (nxt - (off + 8)) // cnt
                    tfo = target_times[si]
                    for i in range(cnt):
                        pos = off + 8 + i * stride + tfo
                        cur = struct.unpack_from("<i", data, pos)[0]
                        if cur > 0:
                            struct.pack_into("<i", data, pos, max(10, int(round(cur * scale))))
                            scaled += 1

    root_fields = _iter_ot1_key_positions(doc, 0)
    move_zeroed = 0
    if free_sim_move:
        for rk in ("sim_move_cost", "sim_group_move_cost"):
            if rk in root_fields and root_fields[rk][0] == 5:
                struct.pack_into("<i", data, root_fields[rk][1], 0)
                move_zeroed += 1

    out_bytes = _rebuild_sbin_with_patched_data(raw_v3, bytes(data)) if (scaled > 0 or move_zeroed > 0) else raw_v3
    validate_v3_sbin_integrity("/published/data/buildable_lots.sb", out_bytes)
    return out_bytes, {"scale": scale, "timers_scaled": scaled, "move_costs_zeroed": move_zeroed}


def patch_motives_sb(raw_v3: bytes, *, decay_scale: float = 0.35) -> tuple[bytes, dict[str, Any]]:
    """Scale `DecayRate.rate` in `motives.sb` (0.0 disables motive decay)."""
    scale = max(0.0, min(2.0, float(decay_scale)))
    doc = SbinDoc(raw_v3)
    dr_si, dmap = _struct_field_map(doc, "DecayRate")
    rate_fo = dmap["rate"][1]
    data = bytearray(doc.data)
    scaled = 0

    if abs(scale - 1.0) > 1e-4:
        for oid in range(len(doc.ohdr)):
            off, ot, nxt = doc.obj_bounds(oid)
            if ot == 0 and off + 2 + rate_fo + 4 <= nxt:
                if struct.unpack_from("<H", data, off)[0] == dr_si:
                    cur = struct.unpack_from("<f", data, off + 2 + rate_fo)[0]
                    struct.pack_into("<f", data, off + 2 + rate_fo, cur * scale)
                    scaled += 1
            elif ot == 2 and off + 8 <= nxt:
                et, cnt = struct.unpack_from("<II", data, off)
                if (et >> 16) == dr_si and (et & 0xFFFF) == 0x10 and cnt > 0:
                    stride = (nxt - (off + 8)) // cnt
                    for i in range(cnt):
                        pos = off + 8 + i * stride + rate_fo
                        cur = struct.unpack_from("<f", data, pos)[0]
                        struct.pack_into("<f", data, pos, cur * scale)
                        scaled += 1

    out_bytes = _rebuild_sbin_with_patched_data(raw_v3, bytes(data)) if scaled > 0 else raw_v3
    validate_v3_sbin_integrity("/published/data/motives.sb", out_bytes)
    return out_bytes, {"scale": scale, "rates_scaled": scaled}


def patch_aging_sb(raw_v3: bytes, *, free_age_control: bool = True) -> tuple[bytes, dict[str, Any]]:
    """Zero LP costs for resetting/advancing age in `aging.sb` when `free_age_control=True`."""
    doc = SbinDoc(raw_v3)
    ac_si, amap = _struct_field_map(doc, "AgeChangeCosts")
    reset_fo = amap["reset_lp"][1]
    skip_fo = amap["skip_lp"][1]
    data = bytearray(doc.data)
    rows_zeroed = 0

    if free_age_control:
        for oid in range(len(doc.ohdr)):
            off, ot, nxt = doc.obj_bounds(oid)
            if ot == 2 and off + 8 <= nxt:
                et, cnt = struct.unpack_from("<II", data, off)
                if (et >> 16) == ac_si and (et & 0xFFFF) == 0x10 and cnt > 0:
                    stride = (nxt - (off + 8)) // cnt
                    for i in range(cnt):
                        base = off + 8 + i * stride
                        struct.pack_into("<i", data, base + reset_fo, 0)
                        struct.pack_into("<i", data, base + skip_fo, 0)
                        rows_zeroed += 1

    out_bytes = _rebuild_sbin_with_patched_data(raw_v3, bytes(data)) if rows_zeroed > 0 else raw_v3
    validate_v3_sbin_integrity("/published/data/aging.sb", out_bytes)
    return out_bytes, {"free_age_control": bool(free_age_control), "rows_zeroed": rows_zeroed}


def patch_careers_sb(raw_v3: bytes, *, income_mult: float = 2.0) -> tuple[bytes, dict[str, Any]]:
    """Scale `CareerLevel.income` (`int16`) and `CareerLevel.xp` (`int32`) in `careers.sb`."""
    mult = max(0.5, min(5.0, float(income_mult)))
    doc = SbinDoc(raw_v3)
    cl_si, cmap = _struct_field_map(doc, "CareerLevel")
    inc_fo = cmap["income"][1]
    xp_fo = cmap["xp"][1]
    data = bytearray(doc.data)
    scaled = 0

    if abs(mult - 1.0) > 1e-4:
        for oid in range(len(doc.ohdr)):
            off, ot, nxt = doc.obj_bounds(oid)
            if ot == 2 and off + 8 <= nxt:
                et, cnt = struct.unpack_from("<II", data, off)
                if (et >> 16) == cl_si and (et & 0xFFFF) == 0x10 and cnt > 0:
                    stride = (nxt - (off + 8)) // cnt
                    for i in range(cnt):
                        base = off + 8 + i * stride
                        cur_inc = struct.unpack_from("<h", data, base + inc_fo)[0]
                        cur_xp = struct.unpack_from("<i", data, base + xp_fo)[0]
                        if cur_inc > 0:
                            new_inc = max(1, min(32000, int(round(cur_inc * mult))))
                            struct.pack_into("<h", data, base + inc_fo, new_inc)
                        if cur_xp > 0:
                            new_xp = max(1, min(500000, int(round(cur_xp * mult))))
                            struct.pack_into("<i", data, base + xp_fo, new_xp)
                        scaled += 1

    out_bytes = _rebuild_sbin_with_patched_data(raw_v3, bytes(data)) if scaled > 0 else raw_v3
    validate_v3_sbin_integrity("/published/data/careers.sb", out_bytes)
    return out_bytes, {"income_mult": mult, "levels_scaled": scaled}


def patch_branding_strings_sb(raw_v3: bytes, *, custom_branding: bool = True) -> tuple[bytes, int]:
    """Update `STRING_LOADING_TICKER_01..15` in `sims3_deluxe_ios.sb` without shifting `DATA`/`OHDR`."""
    doc = SbinDoc(raw_v3)
    if len(doc.ohdr) <= 2:
        raise ValueError("Expected StringPair array at oid=2 in strings SBIN")
    off, ot, nxt = doc.obj_bounds(2)
    if ot != 2:
        raise ValueError("Expected ot==2 array at oid=2 in strings SBIN")
    et, cnt = struct.unpack_from("<II", doc.data, off)
    if cnt == 0:
        return raw_v3, 0
    si = et >> 16
    stride = (nxt - (off + 8)) // cnt
    sp_map = {fn: fo for fn, _ft, fo, _fe in doc.structs[si][1]}
    sid_fo = sp_map["stringid"]
    str_fo = sp_map["string"]

    ticker_map = CUSTOM_LOADING_TICKERS if custom_branding else STOCK_LOADING_TICKERS
    ref_counts: dict[int, int] = {}
    pairs: list[tuple[int, int]] = []
    for i in range(cnt):
        base = off + 8 + i * stride
        k_idx = struct.unpack_from("<H", doc.data, base + sid_fo)[0]
        v_idx = struct.unpack_from("<H", doc.data, base + str_fo)[0]
        ref_counts[v_idx] = ref_counts.get(v_idx, 0) + 1
        pairs.append((k_idx, v_idx))

    new_strs = list(doc.strs)
    updated = 0
    for k_idx, v_idx in pairs:
        if k_idx < len(new_strs) and v_idx < len(new_strs):
            sid = new_strs[k_idx]
            if sid in ticker_map and ref_counts.get(v_idx, 0) == 1:
                new_strs[v_idx] = ticker_map[sid]
                updated += 1

    out_bytes = _rebuild_chunks_with_strings(raw_v3, new_strs)
    validate_v3_sbin_integrity("/published/strings/ENG_US/sims3_deluxe_ios.sb", out_bytes)
    return out_bytes, updated


def _unpack_pack_map(list_path: Path, output_dir: Path) -> dict[str, bytes]:
    manifest = parse_asset_list_bytes(list_path.read_bytes(), name=list_path.name)
    pack_path = output_dir / manifest.pack_filename
    out: dict[str, bytes] = {}
    with pack_path.open("rb") as fh:
        for entry in manifest.entries:
            fh.seek(entry.pack_offset + 8)
            out[entry.path] = decompress_fmasz3(fh.read(entry.compressed_size))
    return out


def _read_manifest_meta(manifest_path: Path) -> tuple[int, list[str]]:
    doc = SbinDoc(manifest_path.read_bytes())
    root_tbl = dict((k, v) for k, _, _, v in doc.read_ot1_table(0))
    cur_id = int(root_tbl.get("data_push_id", 1))
    arr_oid, _ = doc.find_root_array_oid("asset_lists")
    off, _ot, nxt = doc.obj_bounds(arr_oid)
    et, cnt = struct.unpack_from("<II", doc.data, off)
    if cnt == 0:
        return cur_id, []
    si = et >> 16
    stride = (nxt - (off + 8)) // cnt
    names = [str(doc.read_fields_at(si, off + 8 + i * stride)["name"]) for i in range(cnt)]
    return cur_id, names


def apply_game_tweaks_to_datapush(
    output_dir: Path,
    base_sbins: dict[str, bytes],
    cfg: dict[str, Any],
    *,
    data_push_id: int = 0,
) -> dict[str, Any]:
    """Patch tweaks/pricing/vip/specials SBINs into `datapush_dlc_events.txt` & bump `manifest_400`."""
    with _TWEAKS_APPLY_LOCK:
        return _apply_game_tweaks_to_datapush_unlocked(
            output_dir,
            base_sbins,
            cfg,
            data_push_id=data_push_id,
        )


def _apply_game_tweaks_to_datapush_unlocked(
    output_dir: Path,
    base_sbins: dict[str, bytes],
    cfg: dict[str, Any],
    *,
    data_push_id: int = 0,
) -> dict[str, Any]:
    norm_cfg = normalize_tweaks_config(cfg)
    manifest_path = output_dir / "manifest_400"
    if not manifest_path.is_file():
        raise FileNotFoundError(f"Missing manifest_400 in {output_dir}")

    old_push_id, list_names = _read_manifest_meta(manifest_path)
    new_push_id = data_push_id if data_push_id > 0 else (old_push_id + 1)

    events_list_path = output_dir / "datapush_dlc_events.txt"
    old_events_manifest = parse_asset_list_bytes(events_list_path.read_bytes(), name="datapush_dlc_events.txt")
    old_events_bin = (output_dir / old_events_manifest.pack_filename).resolve()

    events_map = _unpack_pack_map(events_list_path, output_dir)

    summary: dict[str, Any] = {"config": norm_cfg, "files_patched": {}}
    tweaks_bytes, ch_tweaks = patch_tweaks_sb(base_sbins["tweaks.sb"], norm_cfg)
    events_map["/published/data/tweaks.sb"] = tweaks_bytes
    summary["files_patched"]["tweaks.sb"] = ch_tweaks

    pricing_bytes, ch_pricing = patch_construction_pricing_sb(
        base_sbins["construction_pricing.sb"], refund_pct=int(norm_cfg["refund_percent"])
    )
    events_map["/published/data/construction_pricing.sb"] = pricing_bytes
    summary["files_patched"]["construction_pricing.sb"] = ch_pricing

    vip_bytes, ch_vip = patch_vip_sb(base_sbins["vip.sb"], points_scale=float(norm_cfg["vip_points_scale"]))
    events_map["/published/data/vip.sb"] = vip_bytes
    summary["files_patched"]["vip.sb"] = ch_vip

    if "killswitch.sb" in base_sbins:
        ks_bytes, ch_ks = patch_killswitch_sb(
            base_sbins["killswitch.sb"],
            debloat_ads=bool(norm_cfg["debloat_ads_telemetry"]),
            zero_lp_qc=bool(norm_cfg["zero_lp_quick_complete"]),
        )
        events_map["/published/data/killswitch.sb"] = ks_bytes
        summary["files_patched"]["killswitch.sb"] = ch_ks

    if "actions.sb" in base_sbins:
        act_bytes, ch_act = patch_actions_sb(
            base_sbins["actions.sb"], time_scale=float(norm_cfg["action_time_scale"])
        )
        act_bytes, cleared_unlocks = clear_sbin_unlock_symbols(act_bytes)
        ch_act["unlock_symbols_cleared"] = cleared_unlocks
        events_map["/published/data/actions.sb"] = act_bytes
        summary["files_patched"]["actions.sb"] = ch_act

    if "buildable_lots.sb" in base_sbins:
        bl_bytes, ch_bl = patch_buildable_lots_sb(
            base_sbins["buildable_lots.sb"],
            time_scale=float(norm_cfg["build_time_scale"]),
            free_sim_move=float(norm_cfg["build_time_scale"]) < 0.99,
        )
        bl_bytes, conv_lots = convert_sbin_event_buildable_costs_to_simoleons(bl_bytes)
        ch_bl["event_resource_lots_converted"] = conv_lots
        events_map["/published/data/buildable_lots.sb"] = bl_bytes
        summary["files_patched"]["buildable_lots.sb"] = ch_bl

    if "motives.sb" in base_sbins:
        mt_bytes, ch_mt = patch_motives_sb(
            base_sbins["motives.sb"], decay_scale=float(norm_cfg["motive_decay_scale"])
        )
        events_map["/published/data/motives.sb"] = mt_bytes
        summary["files_patched"]["motives.sb"] = ch_mt

    if "aging.sb" in base_sbins:
        ag_bytes, ch_ag = patch_aging_sb(
            base_sbins["aging.sb"], free_age_control=bool(norm_cfg["free_age_control"])
        )
        events_map["/published/data/aging.sb"] = ag_bytes
        summary["files_patched"]["aging.sb"] = ch_ag

    if "careers.sb" in base_sbins:
        car_bytes, ch_car = patch_careers_sb(
            base_sbins["careers.sb"], income_mult=float(norm_cfg["career_income_mult"])
        )
        events_map["/published/data/careers.sb"] = car_bytes
        summary["files_patched"]["careers.sb"] = ch_car

    eng_key = "/published/strings/ENG_US/sims3_deluxe_ios.sb"
    if eng_key in events_map:
        str_bytes, ch_str = patch_branding_strings_sb(
            events_map[eng_key], custom_branding=bool(norm_cfg["custom_branding"])
        )
        events_map[eng_key] = str_bytes
        summary["files_patched"]["sims3_deluxe_ios.sb"] = {"loading_tickers_updated": ch_str}

    if norm_cfg["unlock_specials_store"]:
        for fn in ("dynamic_sales.sb", "sales_modifications.sb", "timed_events_mtx.sb"):
            patched_sb, count = patch_specials_store_sb(base_sbins[fn], filename=fn)
            events_map[f"/published/data/{fn}"] = patched_sb
            summary["files_patched"][fn] = {"dates_or_ks_updated": count}
    else:
        for fn in ("dynamic_sales.sb", "sales_modifications.sb", "timed_events_mtx.sb"):
            events_map.pop(f"/published/data/{fn}", None)

    new_events_al, new_events_txt, new_events_bin = build_datapush_pack(
        "datapush_dlc_events.txt", sorted(events_map.items()), compress=True
    )
    new_events_bin_path = (output_dir / f"{new_events_al.md5.hex()}.bin").resolve()
    tmp_bin_path = output_dir / f".{new_events_al.md5.hex()}.bin.tmp"
    tmp_txt_path = output_dir / ".datapush_dlc_events.txt.tmp"
    tmp_manifest_path = output_dir / ".manifest_400.tmp"
    report_path = output_dir / "game_tweaks_report.json"
    tmp_report_path = output_dir / ".game_tweaks_report.json.tmp"

    all_asset_lists = []
    seen_events = False
    for ln in list_names:
        if ln == "datapush_dlc_events.txt":
            all_asset_lists.append(new_events_al)
            seen_events = True
        else:
            al, _cov = load_existing_datapush_pack(output_dir / ln, output_dir)
            all_asset_lists.append(al)
    if not seen_events:
        all_asset_lists.append(new_events_al)

    manifest_bytes = build_datapush_manifest_sb(all_asset_lists, data_push_id=new_push_id)

    summary.update(
        {
            "old_data_push_id": old_push_id,
            "new_data_push_id": new_push_id,
            "events_pack_filename": new_events_bin_path.name,
            "events_pack_assets": len(new_events_al.assets),
            "events_pack_bytes": len(new_events_bin),
            "manifest_400_md5": hashlib.md5(manifest_bytes).hexdigest(),
        }
    )

    try:
        tmp_bin_path.write_bytes(new_events_bin)
        errs = verify_pack_file(
            parse_asset_list_bytes(new_events_txt, name="datapush_dlc_events.txt"),
            tmp_bin_path,
        )
        if errs:
            raise RuntimeError(f"datapush_dlc_events.txt verification failed: {errs[:3]}")
        tmp_txt_path.write_bytes(new_events_txt)
        tmp_manifest_path.write_bytes(manifest_bytes)
        tmp_report_path.write_text(json.dumps(summary, indent=2), encoding="utf-8")

        os.replace(tmp_bin_path, new_events_bin_path)
        os.replace(tmp_txt_path, events_list_path)
        os.replace(tmp_manifest_path, manifest_path)
        os.replace(tmp_report_path, report_path)
    finally:
        for p in (tmp_bin_path, tmp_txt_path, tmp_manifest_path, tmp_report_path):
            if p.exists():
                try:
                    p.unlink()
                except OSError:
                    pass

    if old_events_bin != new_events_bin_path and old_events_bin.exists():
        old_events_bin.unlink()

    return summary


_V119_WEATHER_SYMBOL_MAP: dict[str, str] = {
    "sunny": "WEATHER_SUNNY",
    "stormy": "WEATHER_STORM",
    "snow_xmas": "WEATHER_SNOW_XMAS",
    "snow": "WEATHER_SNOW_STORM",
}
_V119_WEATHER_APPLY_LOCK = threading.Lock()


def patch_v119_weather_overrides_sbin(
    raw_sbin: bytes,
    *,
    weather: str,
    enabled: bool,
) -> bytes:
    """Patch v119 `weather_overrides.sb` (`SBIN v4`) so active server weather applies globally."""
    target_sym = _V119_WEATHER_SYMBOL_MAP.get(str(weather).strip().lower())
    if not enabled or not target_sym:
        return raw_sbin

    ver, chunks_list = parse_sbin_chunks(raw_sbin)
    chunks = {c.tag: c.payload for c in chunks_list}
    chdr = chunks.get(b"CHDR")
    cdat = chunks.get(b"CDAT")
    data_raw = chunks.get(b"DATA")
    if chdr is None or cdat is None or data_raw is None:
        return raw_sbin

    str_list: list[str] = []
    str_to_idx: dict[str, int] = {}
    for idx, i in enumerate(range(0, len(chdr), 8)):
        off, _ln = struct.unpack_from("<II", chdr, i)
        end = cdat.find(b"\x00", off)
        s = cdat[off : (end if end >= 0 else len(cdat))].decode("utf-8", "replace")
        str_list.append(s)
        str_to_idx.setdefault(s, idx)

    target_idx = str_to_idx.get(target_sym)
    arr_off = 48
    entry_count = 19
    if target_idx is None or len(data_raw) < arr_off + entry_count * 6:
        return raw_sbin

    data = bytearray(data_raw)
    patched = 0
    for j in range(entry_count):
        off = arr_off + j * 6
        _w, scene_idx, _ev = struct.unpack_from("<HHH", data, off)
        if scene_idx == 0:
            struct.pack_into("<HHH", data, off, target_idx, 0, 0)
            patched += 1
    if patched == 0:
        return raw_sbin

    out_chunks = [(c.tag, bytes(data) if c.tag == b"DATA" else c.payload) for c in chunks_list]
    return serialize_sbin(ver, out_chunks)


def rebuild_android_v119_weather_datapush(
    assets_dir: Path,
    base_sbins_dir: Path,
    weather_state: dict[str, Any],
) -> dict[str, Any]:
    """Generate `assets/sfp-live/manifest_1190` + `.bin` pack pushing `weather_overrides.sb` to Android v119."""
    candidates = (
        base_sbins_dir / "v119_weather_overrides.sb",
        assets_dir / "119.0.286149 (android)" / "cache" / "published" / "data" / "weather_overrides.sb",
    )
    src_path = next((p for p in candidates if p.is_file()), None)
    if src_path is None:
        return {"ready": False, "reason": "v119_weather_overrides.sb base not found"}

    with _V119_WEATHER_APPLY_LOCK:
        raw_base = src_path.read_bytes()
        enabled = bool(weather_state.get("enabled"))
        weather = str(weather_state.get("weather", "sunny"))
        patched_sbin = patch_v119_weather_overrides_sbin(raw_base, weather=weather, enabled=enabled)

        sfp_live_dir = (assets_dir / "sfp-live").resolve()
        sfp_live_dir.mkdir(parents=True, exist_ok=True)
        report_path = sfp_live_dir / ".weather_1190_report.json"
        old_bin_name = ""
        if report_path.is_file():
            try:
                old_bin_name = str(json.loads(report_path.read_text(encoding="utf-8")).get("pack_filename") or "")
            except (OSError, ValueError, TypeError):
                old_bin_name = ""

        al, txt_bytes, pack_bin = build_datapush_pack(
            "datapush_weather_1190.txt",
            [("/published/data/weather_overrides.sb", patched_sbin)],
            compress=False,
        )
        new_push_id = 119000 + max(0, int(weather_state.get("revision", 0)))
        manifest_bytes = build_datapush_manifest_sb([al], data_push_id=new_push_id, sbin_version=4)

        pack_name = f"{al.md5.hex()}.bin"
        bin_path = sfp_live_dir / pack_name
        manifest_path = sfp_live_dir / "manifest_1190"
        tmp_bin = sfp_live_dir / f".{pack_name}.tmp"
        tmp_manifest = sfp_live_dir / ".manifest_1190.tmp"
        tmp_report = sfp_live_dir / ".weather_1190_report.json.tmp"

        summary: dict[str, Any] = {
            "ready": True,
            "enabled": enabled,
            "weather": weather,
            "data_push_id": new_push_id,
            "pack_filename": pack_name,
            "pack_bytes": len(pack_bin),
            "manifest_bytes": len(manifest_bytes),
            "txt_bytes": len(txt_bytes),
        }
        try:
            tmp_bin.write_bytes(pack_bin)
            errs = verify_pack_file(
                parse_asset_list_bytes(txt_bytes, name="datapush_weather_1190.txt"),
                tmp_bin,
            )
            if errs:
                raise RuntimeError(f"Android weather pack verification failed: {errs[:2]}")
            tmp_manifest.write_bytes(manifest_bytes)
            tmp_report.write_text(json.dumps(summary, indent=2), encoding="utf-8")

            os.replace(tmp_bin, bin_path)
            os.replace(tmp_manifest, manifest_path)
            os.replace(tmp_report, report_path)
        finally:
            for p in (tmp_bin, tmp_manifest, tmp_report):
                if p.exists():
                    try:
                        p.unlink()
                    except OSError:
                        pass

        if old_bin_name and old_bin_name != pack_name:
            old_bin = sfp_live_dir / old_bin_name
            if old_bin.is_file():
                try:
                    old_bin.unlink()
                except OSError:
                    pass

        return summary
