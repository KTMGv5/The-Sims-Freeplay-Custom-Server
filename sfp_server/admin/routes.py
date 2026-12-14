"""Admin REST API and Web Dashboard for managing players, gifts, messages, saves, and server state."""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
import os
import re
import secrets
import shutil
import time
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse
from pydantic import BaseModel

from sfp_server import __version__
from sfp_server.community import (
    ACHIEVEMENT_CATALOG,
    EVENT_TEMPLATES,
    activate_event,
    end_event,
    evaluate_achievements,
    touch_architect_manifest_if_present,
)
from sfp_server.admin.auth import (
    ADMIN_SESSION_COOKIE,
    extract_admin_token_from_headers,
    get_active_portal_path,
    normalize_portal_path,
)
from sfp_server.cdn.game_tweaks import (
    BASE_TWEAK_FILES,
    DEFAULT_TWEAKS_CONFIG,
    GAME_TWEAK_PRESETS,
    _read_manifest_meta,
    apply_game_tweaks_to_datapush,
    get_world_weather,
    normalize_tweaks_config,
    rebuild_android_v119_weather_datapush,
    set_world_weather,
)
from sfp_server.config import GAME_DOMAINS, ServerSettings
from sfp_server.cloudcell.save_editor import (
    create_save_snapshot,
    inspect_cloud_save,
    list_save_snapshots,
    load_save_snapshot,
    patch_cloud_save,
)
from sfp_server.dev_bridge import VALID_DEV_COMMAND_TYPES, DevBridge
from sfp_server.private.catalog import SKU_TIERS, resolve_product
from sfp_server.scheduler import (
    SAFE_BACKUP_NAME_RE,
    advance_weather_schedule,
    create_full_backup_zip,
    get_weather_schedule,
    list_daily_rewards_overview,
    list_rolling_backups,
    scan_plugins_on_disk,
    set_weather_schedule,
    write_rolling_backup,
)
from sfp_server.storage import VALID_ACCOUNT_ROLES, ServerStorage
from sfp_server.store_theme import resolve_store_theme, set_store_theme_choice, theme_options
from sfp_server.ui_compat import apply_ui_classes
from sfp_server.vpn.routes import require_local_access

_UI_HTML_PATH = Path(__file__).resolve().parent / "ui.html"
_SAFE_SLOT_KEY_RE = re.compile(r"^[a-zA-Z0-9._-]{1,64}$")
_SAFE_CRASH_ID_RE = re.compile(r"^[a-zA-Z0-9._-]{1,128}\.txt$")
_SAFE_PERF_ID_RE = re.compile(r"^[a-zA-Z0-9._-]{4,128}$")

# Known stock v5.26.1 DLC pack metadata (MD5s of dist/assets/asset_list_*.txt)
STOCK_5261_PACKS: tuple[dict[str, Any], ...] = (
    {
        "list_name": "asset_list_dlc_postlevel10.txt",
        "pack_name": "4223f0f44d4eff6953495ea9a5adbc3a.bin",
        "files": 41,
        "approx_mb": 14.80,
        "description": "Post-Lv10 streaming & hobby thumbnails",
    },
    {
        "list_name": "asset_list_dlc_postlevel10_models.txt",
        "pack_name": "b76205d0d0a7ddc102efa354a38806aa.bin",
        "files": 2915,
        "approx_mb": 76.53,
        "description": "Post-Lv10 3D models & animations",
    },
    {
        "list_name": "asset_list_dlc_postlevel10_sku_texture_pvrtc.txt",
        "pack_name": "43317168f1fd89bdcc25f27396c08693.bin",
        "files": 3280,
        "approx_mb": 157.99,
        "description": "Post-Lv10 iOS PVRTC textures",
    },
    {
        "list_name": "asset_list_dlc_postlevel10_sound.txt",
        "pack_name": "59fbc36fc559613c8445d3cd392808dc.bin",
        "files": 19,
        "approx_mb": 5.83,
        "description": "Post-Lv10 & holiday MP3 music",
    },
    {
        "list_name": "asset_list_dlcbridging_models.txt",
        "pack_name": "634f6b0c628dcd397f9f08c91867c7ba.bin",
        "files": 3,
        "approx_mb": 0.02,
        "description": "Bridging models",
    },
    {
        "list_name": "asset_list_dlcbridging_sku_texture_pvrtc.txt",
        "pack_name": "436d0369d8451025db81be67192d891f.bin",
        "files": 24,
        "approx_mb": 2.36,
        "description": "Bridging PVRTC textures",
    },
)


class StoreThemeRequest(BaseModel):
    theme: str


class TimeControlRequest(BaseModel):
    time_offset_seconds: float | None = None
    frozen_unix_time: float | None = None
    unfreeze: bool = False


class ConfigUpdateRequest(BaseModel):
    app_upgrade_mode: int | None = None
    routing_mode: str | None = None
    public_base_url: str | None = None


class MemberUpdateRequest(BaseModel):
    display_name: str | None = None
    notes: str | None = None


class GiftCreateRequest(BaseModel):
    simoleons: int = 0
    lifepoints: int = 0
    socialpoints: int = 0
    vippoints: int = 0
    rainbowcakes: int = 0
    town_value: int = 0
    custom_spec: str = ""
    title: str = "Private Server Gift"
    message: str = "Enjoy your rewards!"


class MessageCreateRequest(BaseModel):
    member_id: int | None = None
    title: str = "Server Notice"
    body: str = ""
    html_body: str = ""


class CloneSaveRequest(BaseModel):
    target_member_id: int
    target_slot_key: str | None = None


class PrivateAccountUpdateRequest(BaseModel):
    display_name: str | None = None
    playtime_points: int | None = None
    delta_points: int | None = None
    new_password: str | None = None
    member_id: int | None = None
    role: str | None = None


class PlaytimeConfigRequest(BaseModel):
    playtime_points_per_minute: int | None = None
    playtime_points_per_usd: int | None = None
    playtime_starter_points: int | None = None


class StorePriceOverrideRequest(BaseModel):
    product_id: str
    points_cost: int
    title: str = ""
    description: str = ""


class GameTweaksUpdateRequest(BaseModel):
    preset: str | None = None
    baby_time_sec: int | None = None
    egg_time_sec: int | None = None
    action_time_scale: float | None = None
    build_time_scale: float | None = None
    motive_decay_scale: float | None = None
    career_income_mult: float | None = None
    xp_multiplier: float | None = None
    daily_reward_pct: float | None = None
    cupcake_lp_cost: int | None = None
    move_speed_multiplier: float | None = None
    camera_unlock: bool | None = None
    refund_percent: int | None = None
    vip_points_scale: float | None = None
    free_age_control: bool | None = None
    debloat_ads_telemetry: bool | None = None
    zero_lp_quick_complete: bool | None = None
    vip_double_drops: bool | None = None
    custom_branding: bool | None = None
    unlock_specials_store: bool | None = None


class WorldWeatherUpdateRequest(BaseModel):
    enabled: bool | None = None
    weather: str | None = None
    time_of_day: str | None = None


class DbCleanupRequest(BaseModel):
    clear_traffic: bool = True
    clear_crashes: bool = False


class AccountPasswordResetRequest(BaseModel):
    password: str


class AdminPasswordChangeRequest(BaseModel):
    current_password: str = ""
    new_password: str
    username: str | None = None


class AdminPortalPathRequest(BaseModel):
    portal_path: str


class PluginUpdateRequest(BaseModel):
    enabled: bool | None = None
    required_role: str | None = None
    min_role: str | None = None


class CommunityEventCreateRequest(BaseModel):
    template: str | None = None
    slug: str = ""
    title: str = ""
    description: str = ""
    weather: str = "auto"
    time_of_day: str = "auto"
    tweak_preset: str = ""
    pt_multiplier: float = 1.0
    announcement: str = ""
    duration_hours: float = 48.0
    activate_now: bool = True


class ArchitectReviewRequest(BaseModel):
    status: str | None = None
    admin_note: str | None = None


class DevCommandRequest(BaseModel):
    target: str = "all"
    type: str
    payload: dict[str, Any] = {}


class DevRuleRequest(BaseModel):
    path_prefix: str
    json_patch: dict[str, Any]
    enabled: bool = True
    note: str = ""


class SaveEditRequest(BaseModel):
    simoleons: int | None = None
    lp: int | None = None
    sp: int | None = None
    xp: int | None = None
    level: int | None = None
    vip_points: int | None = None
    vip_level: int | None = None
    town_value: int | None = None


class SaveSnapshotRequest(BaseModel):
    label: str = "manual"


class SaveRestoreRequest(BaseModel):
    filename: str


class WeatherScheduleUpdateRequest(BaseModel):
    enabled: bool | None = None
    mode: str | None = None
    interval_minutes: int | None = None
    playlist: list[dict[str, str]] | None = None


def compile_reward_spec(body: GiftCreateRequest) -> str:
    """Compile structured currency amounts + optional raw spec into the exact v5.26.1 reward string.

    Verified from `0x6c2cd8` & `0x6c1c9c` in SIMS3_UNIVERSAL v5.26.1:
    comma-separated `key:value` pairs using exact string-table keys:
    `simoleons`, `lifepoints`, `socialpoints`, `vippoints`, `rainbowcakes`,
    `town_value`, `object`, `trigger_add`, `trigger_remove`, `mtx`.
    """
    parts: list[str] = []
    field_map = (
        ("simoleons", body.simoleons),
        ("lifepoints", body.lifepoints),
        ("socialpoints", body.socialpoints),
        ("vippoints", body.vippoints),
        ("rainbowcakes", body.rainbowcakes),
        ("town_value", body.town_value),
    )
    for key, amount in field_map:
        if amount > 0:
            parts.append(f"{key}:{amount}")

    custom = body.custom_spec.strip()
    if custom:
        for token in custom.split(","):
            tok = token.strip()
            if tok:
                if ":" not in tok:
                    raise HTTPException(
                        status_code=400,
                        detail=f"Invalid custom reward token '{tok}' (expected key:value, e.g. object:my_item)",
                    )
                parts.append(tok)

    if not parts:
        raise HTTPException(
            status_code=400,
            detail="Provide at least one positive currency amount or a custom key:value reward spec.",
        )
    return ",".join(parts)


def _enrich_member(row: dict[str, Any]) -> dict[str, Any]:
    """Parse Cloudcell `device_info` pipe-delimited metadata for clean display in the Admin UI."""
    info = (row.get("device_info") or row.get("client_key") or "").strip()
    parts = info.split("|")
    parsed = {
        "bundle_id": parts[0] if len(parts) > 0 else "",
        "mac": parts[1] if len(parts) > 1 else "",
        "idfv": parts[2] if len(parts) > 2 else "",
        "platform": parts[3] if len(parts) > 3 else "",
        "model": parts[4] if len(parts) > 4 else "",
        "os_version": parts[5] if len(parts) > 5 else "",
    }
    return {**row, "parsed": parsed}


def create_admin_router(
    cfg: ServerSettings,
    storage: ServerStorage,
    dev_bridge: DevBridge | None = None,
) -> APIRouter:
    router = APIRouter(tags=["admin"], dependencies=[Depends(require_local_access)])
    bridge = dev_bridge or DevBridge()

    @router.get("/admin", response_class=HTMLResponse)
    @router.get("/admin/", response_class=HTMLResponse)
    async def admin_dashboard(request: Request, ui: str | None = None) -> HTMLResponse:
        if not _UI_HTML_PATH.is_file():
            return HTMLResponse("<h1>Admin UI missing</h1>", status_code=500)
        ua = request.headers.get("user-agent", "")
        return HTMLResponse(apply_ui_classes(_UI_HTML_PATH.read_text(encoding="utf-8"), ua, ui))

    @router.get("/admin/status")
    async def admin_status() -> dict[str, Any]:
        fm_dir = cfg.assets_dir / "fm-0036"
        packs = sorted(p.name for p in fm_dir.glob("*.bin")) if fm_dir.exists() else []
        manifests = sorted(p.name for p in fm_dir.glob("manifest_*")) if fm_dir.exists() else []
        crash_reports_count = 0
        if cfg.crashes_dir.is_dir():
            crash_reports_count = sum(
                1 for p in cfg.crashes_dir.iterdir()
                if p.is_file() and _SAFE_CRASH_ID_RE.match(p.name)
            )
        stock_status = [
            {
                **entry,
                "installed": (fm_dir / entry["pack_name"]).is_file(),
            }
            for entry in STOCK_5261_PACKS
        ]
        ipa_path = cfg.tweak_dir / "sfp-private-5261.ipa"
        lite_ipa_path = cfg.tweak_dir / "sfp-private-5261-lite.ipa"
        deb_path = cfg.tweak_dir / "sfp-private.deb"
        core_deb_path = cfg.tweak_dir / "sfp-private-core.deb"
        addons_deb_path = cfg.tweak_dir / "sfp-private-addons.deb"
        apk_path = cfg.data_dir / "android" / "sfp-v119-private.apk"
        base_dir = cfg.data_dir / "base_sbins"
        base_sbins_ready = all((base_dir / fn).is_file() for fn in BASE_TWEAK_FILES)
        manifest_push_id = None
        manifest_path = fm_dir / "manifest_400"
        if manifest_path.is_file():
            try:
                manifest_push_id, _ = _read_manifest_meta(manifest_path)
            except Exception:
                manifest_push_id = None
        sfp_live_dir = cfg.assets_dir / "sfp-live"
        sfp_live_architect_rounds = 0
        android_weather_push_id = None
        android_weather_push_ready = False
        if sfp_live_dir.is_dir():
            sfp_live_architect_rounds = sum(
                1 for p in sfp_live_dir.iterdir()
                if p.is_file() and p.name.startswith("architect_homes_round_")
            )
            m1190 = sfp_live_dir / "manifest_1190"
            if m1190.is_file():
                android_weather_push_ready = True
                rep1190 = sfp_live_dir / ".weather_1190_report.json"
                if rep1190.is_file():
                    try:
                        android_weather_push_id = json.loads(rep1190.read_text(encoding="utf-8")).get("data_push_id")
                    except (OSError, ValueError, TypeError):
                        android_weather_push_id = None
        world_weather = get_world_weather(storage)
        return {
            "status": "ok",
            "version": __version__,
            "db_backend": storage.db_backend,
            "admin_auth_enabled": cfg.admin_auth_enabled,
            "admin_portal_path": get_active_portal_path(cfg, storage) if not cfg.admin_auth_enabled else None,
            "rolling_backups_count": len(list_rolling_backups(cfg)),
            "plugins_count": len(storage.list_plugins()),
            "target_app_version": cfg.app_version,
            "target_bundle_id": cfg.bundle_id,
            "manifest_version": cfg.manifest_version,
            "manifest_data_push_id": manifest_push_id,
            "sfp_live_architect_rounds": sfp_live_architect_rounds,
            "android_weather_push_ready": android_weather_push_ready,
            "android_weather_push_id": android_weather_push_id,
            "base_sbins_ready": base_sbins_ready,
            "routing_mode": cfg.routing_mode,
            "public_base_url": cfg.public_base_url,
            "app_upgrade_mode": cfg.app_upgrade_mode,
            "server_time": cfg.current_server_time(),
            "time_offset_seconds": cfg.time_offset_seconds,
            "frozen_unix_time": cfg.frozen_unix_time,
            "playtime_points_per_minute": cfg.playtime_points_per_minute,
            "playtime_points_per_usd": cfg.playtime_points_per_usd,
            "playtime_starter_points": cfg.playtime_starter_points,
            "world_weather": world_weather,
            "tweak_deb_ready": deb_path.is_file(),
            "tweak_deb_kb": round(deb_path.stat().st_size / 1024, 1) if deb_path.is_file() else 0.0,
            "tweak_core_deb_ready": core_deb_path.is_file(),
            "tweak_core_deb_kb": round(core_deb_path.stat().st_size / 1024, 1) if core_deb_path.is_file() else 0.0,
            "tweak_addons_deb_ready": addons_deb_path.is_file(),
            "tweak_addons_deb_kb": round(addons_deb_path.stat().st_size / 1024, 1) if addons_deb_path.is_file() else 0.0,
            "modded_ipa_ready": ipa_path.is_file(),
            "modded_ipa_mb": round(ipa_path.stat().st_size / (1024 * 1024), 1) if ipa_path.is_file() else 0.0,
            "lite_ipa_ready": lite_ipa_path.is_file(),
            "lite_ipa_mb": round(lite_ipa_path.stat().st_size / (1024 * 1024), 1) if lite_ipa_path.is_file() else 0.0,
            "android_apk_ready": apk_path.is_file(),
            "android_apk_mb": round(apk_path.stat().st_size / (1024 * 1024), 1) if apk_path.is_file() else 0.0,
            "crash_reports_count": crash_reports_count,
            "assets_dir": str(cfg.assets_dir),
            "installed_packs": packs,
            "installed_manifests": manifests,
            "stock_packs": stock_status,
            "storage": storage.stats(),
            "intercepted_domains": list(GAME_DOMAINS),
        }

    @router.get("/admin/requests")
    async def admin_requests(limit: int = 50) -> dict[str, Any]:
        return {"requests": storage.recent_traffic(limit=max(1, min(limit, 500)))}

    @router.post("/admin/time")
    async def admin_set_time(body: TimeControlRequest) -> dict[str, Any]:
        if body.unfreeze:
            cfg.frozen_unix_time = None
        if body.frozen_unix_time is not None:
            if not math.isfinite(body.frozen_unix_time) or body.frozen_unix_time < 0:
                raise HTTPException(status_code=400, detail="frozen_unix_time must be a finite non-negative number")
            cfg.frozen_unix_time = body.frozen_unix_time
        if body.time_offset_seconds is not None:
            if not math.isfinite(body.time_offset_seconds):
                raise HTTPException(status_code=400, detail="time_offset_seconds must be a finite number")
            cfg.time_offset_seconds = body.time_offset_seconds
        return {
            "server_time": cfg.current_server_time(),
            "time_offset_seconds": cfg.time_offset_seconds,
            "frozen_unix_time": cfg.frozen_unix_time,
        }

    @router.post("/admin/config")
    async def admin_update_config(body: ConfigUpdateRequest) -> dict[str, Any]:
        if body.app_upgrade_mode is not None:
            if body.app_upgrade_mode not in (0, 1, 2):
                raise HTTPException(status_code=400, detail="app_upgrade_mode must be 0, 1, or 2")
            cfg.app_upgrade_mode = body.app_upgrade_mode
        if body.routing_mode is not None:
            if body.routing_mode not in ("multi_domain", "single_host"):
                raise HTTPException(status_code=400, detail="routing_mode must be multi_domain or single_host")
            cfg.routing_mode = body.routing_mode  # type: ignore[assignment]
        if body.public_base_url is not None:
            cfg.public_base_url = body.public_base_url.strip()
        return {
            "app_upgrade_mode": cfg.app_upgrade_mode,
            "routing_mode": cfg.routing_mode,
            "public_base_url": cfg.public_base_url,
        }

    # ------------------------------------------------------------------
    # Users & Devices management
    # ------------------------------------------------------------------
    @router.get("/admin/users")
    async def list_users() -> dict[str, Any]:
        members = [_enrich_member(m) for m in storage.list_members()]
        synergy = storage.list_synergy_devices()
        return {"members": members, "synergy_devices": synergy}

    @router.patch("/admin/users/{member_id}")
    async def update_user(member_id: int, body: MemberUpdateRequest) -> dict[str, Any]:
        updated = storage.update_member(
            member_id, display_name=body.display_name, notes=body.notes
        )
        if updated is None:
            raise HTTPException(status_code=404, detail=f"Member {member_id} not found")
        return {"member": _enrich_member(updated)}

    @router.delete("/admin/users/{member_id}")
    async def delete_user(member_id: int) -> dict[str, Any]:
        saves_root = (cfg.data_dir / "saves").resolve()
        member_saves = storage.list_cloud_saves(member_id=member_id)
        if not storage.delete_member(member_id):
            raise HTTPException(status_code=404, detail=f"Member {member_id} not found")
        for s in member_saves:
            try:
                p = Path(s["file_path"]).resolve()
                if p.is_relative_to(saves_root) and p.is_file():
                    p.unlink(missing_ok=True)
            except OSError:
                pass
        member_dir = (saves_root / str(member_id)).resolve()
        if member_dir.is_relative_to(saves_root) and member_dir.is_dir():
            for p in member_dir.glob("*.sav"):
                try:
                    p.unlink(missing_ok=True)
                except OSError:
                    pass
            try:
                member_dir.rmdir()
            except OSError:
                pass
        return {"deleted": True, "member_id": member_id}

    @router.delete("/admin/synergy-devices/{device_key:path}")
    async def delete_synergy_device(device_key: str) -> dict[str, Any]:
        if not storage.delete_synergy_device(device_key):
            raise HTTPException(status_code=404, detail=f"Synergy device '{device_key}' not found")
        return {"deleted": True, "device_key": device_key}

    # ------------------------------------------------------------------
    # Ad-Hoc Gifts (Simoleons, LP, SP, VIP, Rainbow Cakes, Town Value, Objects)
    # ------------------------------------------------------------------
    @router.get("/admin/gifts")
    async def list_gifts(member_id: int | None = None, limit: int = 100) -> dict[str, Any]:
        return {"gifts": storage.list_adhoc_gifts(member_id=member_id, limit=max(1, min(limit, 500)))}

    @router.post("/admin/users/{member_id}/gifts")
    async def queue_user_gift(member_id: int, body: GiftCreateRequest) -> dict[str, Any]:
        if storage.get_member(member_id) is None:
            raise HTTPException(status_code=404, detail=f"Member {member_id} not found")
        spec = compile_reward_spec(body)
        gift = storage.create_adhoc_gift(
            member_id=member_id,
            reward_spec=spec,
            title=body.title or "Private Server Gift",
            message=body.message or "Enjoy your rewards!",
        )
        return {"gift": gift}

    @router.post("/admin/gifts/broadcast")
    async def broadcast_gift(body: GiftCreateRequest) -> dict[str, Any]:
        spec = compile_reward_spec(body)
        members = storage.list_members()
        if not members:
            raise HTTPException(status_code=400, detail="No registered players to broadcast to.")
        member_ids = [int(m["member_id"]) for m in members]
        count = storage.create_adhoc_gifts_bulk(
            member_ids,
            reward_spec=spec,
            title=body.title or "Server-Wide Gift",
            message=body.message or "Enjoy your rewards!",
        )
        return {"count": count}

    @router.post("/admin/gifts/{gift_id}/requeue")
    async def requeue_gift(gift_id: int) -> dict[str, Any]:
        gift = storage.requeue_adhoc_gift(gift_id)
        if gift is None:
            raise HTTPException(status_code=404, detail=f"Gift {gift_id} not found")
        return {"gift": gift}

    @router.delete("/admin/gifts/{gift_id}")
    async def delete_gift(gift_id: int) -> dict[str, Any]:
        if not storage.delete_adhoc_gift(gift_id):
            raise HTTPException(status_code=404, detail=f"Gift {gift_id} not found")
        return {"deleted": True, "gift_id": gift_id}

    # ------------------------------------------------------------------
    # In-Game Native Announcements (delivered via /private/me & /private/heartbeat)
    # ------------------------------------------------------------------
    @router.get("/admin/messages")
    async def list_messages(limit: int = 50) -> dict[str, Any]:
        return {"messages": storage.list_in_game_messages(limit=max(1, min(limit, 200)))}

    @router.post("/admin/messages")
    async def queue_message(body: MessageCreateRequest) -> dict[str, Any]:
        msg_body = body.body.strip() or body.html_body.strip()
        if not msg_body:
            raise HTTPException(status_code=400, detail="body or html_body cannot be empty")
        if body.member_id is not None and storage.get_member(body.member_id) is None:
            raise HTTPException(status_code=404, detail=f"Member {body.member_id} not found")
        msg = storage.create_in_game_message(
            member_id=body.member_id,
            title=body.title or "Server Notice",
            html_body=msg_body,
        )
        return {"message": msg}

    @router.delete("/admin/messages/{msg_id}")
    async def delete_message(msg_id: int) -> dict[str, Any]:
        if not storage.delete_in_game_message(msg_id):
            raise HTTPException(status_code=404, detail=f"Message {msg_id} not found")
        return {"deleted": True, "msg_id": msg_id}

    # ------------------------------------------------------------------
    # Cloud Saves inspection, Town Editor, Snapshots, download, cloning, delete
    # ------------------------------------------------------------------
    def _resolve_save_file(save_id: int) -> tuple[dict[str, Any], Path, Path]:
        save = storage.get_cloud_save_by_id(save_id)
        if save is None:
            raise HTTPException(status_code=404, detail=f"Save {save_id} not found")
        saves_root = (cfg.data_dir / "saves").resolve()
        try:
            path = Path(save["file_path"]).resolve()
        except (ValueError, OSError) as exc:
            raise HTTPException(status_code=404, detail="Invalid save file path") from exc
        if not path.is_relative_to(saves_root) or not path.is_file():
            raise HTTPException(status_code=404, detail="Save file missing on disk")
        return save, saves_root, path

    @router.get("/admin/saves")
    async def list_saves(member_id: int | None = None, decode: bool = False) -> dict[str, Any]:
        saves = storage.list_cloud_saves(member_id=member_id)
        saves_root = (cfg.data_dir / "saves").resolve()
        members_by_id = {int(m["member_id"]): m for m in storage.list_members()}
        enriched: list[dict[str, Any]] = []
        for s in saves:
            row = dict(s)
            mid = int(s["member_id"])
            mem = members_by_id.get(mid)
            row["member_name"] = (mem.get("display_name") if mem else "") or f"Member #{mid}"
            try:
                row["snapshots_count"] = len(
                    list_save_snapshots(saves_root, mid, slot_key=str(s["slot_key"]))
                )
            except (ValueError, OSError):
                row["snapshots_count"] = 0
            if decode:
                try:
                    p = Path(s["file_path"]).resolve()
                    if p.is_relative_to(saves_root) and p.is_file():
                        row["decoded"] = await asyncio.to_thread(inspect_cloud_save, p.read_bytes())
                except Exception as exc:
                    row["decode_error"] = str(exc)
            enriched.append(row)
        return {"saves": enriched}

    @router.get("/admin/saves/{save_id}/inspect")
    async def inspect_save(save_id: int) -> dict[str, Any]:
        save, saves_root, path = _resolve_save_file(save_id)
        raw = await asyncio.to_thread(path.read_bytes)
        try:
            decoded = await asyncio.to_thread(inspect_cloud_save, raw)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"Cannot inspect save: {exc}") from exc
        snaps = list_save_snapshots(
            saves_root, int(save["member_id"]), slot_key=str(save["slot_key"])
        )
        return {"save": save, "decoded": decoded, "snapshots": snaps}

    @router.post("/admin/saves/{save_id}/edit")
    async def edit_save(save_id: int, body: SaveEditRequest) -> dict[str, Any]:
        save, saves_root, path = _resolve_save_file(save_id)
        updates = {
            k: v
            for k, v in body.model_dump().items()
            if v is not None
        }
        if not updates:
            raise HTTPException(status_code=400, detail="No editable fields provided")
        mid = int(save["member_id"])
        slot = str(save["slot_key"])

        def _apply_edit() -> tuple[bytes, dict[str, Any], dict[str, Any]]:
            raw = path.read_bytes()
            snap = create_save_snapshot(saves_root, mid, slot, raw, label="pre_edit")
            patched, info = patch_cloud_save(raw, updates)
            tmp = path.parent / f".{path.name}.{os.getpid()}.{secrets.token_hex(4)}.tmp"
            tmp.write_bytes(patched)
            os.replace(tmp, path)
            if slot == "v119":
                compat = path.parent / "ios_compat.sav"
                if compat.is_file():
                    compat.unlink(missing_ok=True)
            return patched, info, snap

        try:
            patched_bytes, info, snap_meta = await asyncio.to_thread(_apply_edit)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        md5_hex = hashlib.md5(patched_bytes).hexdigest()
        updated_row = storage.upsert_cloud_save(
            member_id=mid,
            slot_key=slot,
            file_path=str(path),
            size_bytes=len(patched_bytes),
            md5_hex=md5_hex,
            device_name=str(save.get("device_name") or ""),
            uploaded_header=str(save.get("uploaded_header") or ""),
            savegame_version=str(save.get("savegame_version") or ""),
        )
        snaps = list_save_snapshots(saves_root, mid, slot_key=slot)
        return {
            "ok": True,
            "save": updated_row,
            "decoded": info,
            "backup_snapshot": snap_meta,
            "snapshots": snaps,
        }

    @router.get("/admin/saves/{save_id}/snapshots")
    async def get_save_snapshots(save_id: int) -> dict[str, Any]:
        save, saves_root, _path = _resolve_save_file(save_id)
        snaps = list_save_snapshots(
            saves_root, int(save["member_id"]), slot_key=str(save["slot_key"])
        )
        return {"save_id": save_id, "snapshots": snaps}

    @router.post("/admin/saves/{save_id}/snapshots")
    async def create_snapshot_for_save(
        save_id: int,
        body: SaveSnapshotRequest | None = None,
    ) -> dict[str, Any]:
        save, saves_root, path = _resolve_save_file(save_id)
        lbl = (body.label if body else "manual") or "manual"
        snap = await asyncio.to_thread(
            create_save_snapshot,
            saves_root,
            int(save["member_id"]),
            str(save["slot_key"]),
            path.read_bytes(),
            label=lbl,
        )
        return {
            "ok": True,
            "snapshot": snap,
            "snapshots": list_save_snapshots(
                saves_root, int(save["member_id"]), slot_key=str(save["slot_key"])
            ),
        }

    @router.post("/admin/saves/{save_id}/restore")
    async def restore_save_snapshot(save_id: int, body: SaveRestoreRequest) -> dict[str, Any]:
        save, saves_root, path = _resolve_save_file(save_id)
        mid = int(save["member_id"])
        slot = str(save["slot_key"])
        try:
            snap_bytes = await asyncio.to_thread(
                load_save_snapshot, saves_root, mid, body.filename
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

        def _do_restore() -> dict[str, Any]:
            pre = create_save_snapshot(saves_root, mid, slot, path.read_bytes(), label="pre_restore")
            tmp = path.parent / f".{path.name}.{os.getpid()}.{secrets.token_hex(4)}.tmp"
            tmp.write_bytes(snap_bytes)
            os.replace(tmp, path)
            if slot == "v119":
                compat = path.parent / "ios_compat.sav"
                if compat.is_file():
                    compat.unlink(missing_ok=True)
            return pre

        pre_snap = await asyncio.to_thread(_do_restore)
        md5_hex = hashlib.md5(snap_bytes).hexdigest()
        updated_row = storage.upsert_cloud_save(
            member_id=mid,
            slot_key=slot,
            file_path=str(path),
            size_bytes=len(snap_bytes),
            md5_hex=md5_hex,
            device_name=str(save.get("device_name") or ""),
            uploaded_header=str(save.get("uploaded_header") or ""),
            savegame_version=str(save.get("savegame_version") or ""),
        )
        decoded = inspect_cloud_save(snap_bytes)
        return {
            "ok": True,
            "save": updated_row,
            "decoded": decoded,
            "pre_restore_snapshot": pre_snap,
            "snapshots": list_save_snapshots(saves_root, mid, slot_key=slot),
        }

    @router.api_route("/admin/saves/{save_id}/download", methods=["GET", "HEAD"])
    async def download_save_backup(save_id: int, snapshot: str | None = None) -> Response:
        save, saves_root, path = _resolve_save_file(save_id)
        if snapshot:
            try:
                snap_bytes = await asyncio.to_thread(
                    load_save_snapshot, saves_root, int(save["member_id"]), snapshot
                )
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            except FileNotFoundError as exc:
                raise HTTPException(status_code=404, detail=str(exc)) from exc
            return Response(
                content=snap_bytes,
                media_type="application/octet-stream",
                headers={
                    "Content-Disposition": f'attachment; filename="{snapshot}"',
                    "Content-Length": str(len(snap_bytes)),
                },
            )
        fname = f"sfp-member-{save['member_id']}-{save['slot_key']}.sav"
        return FileResponse(path=path, filename=fname, media_type="application/octet-stream")

    @router.post("/admin/saves/{save_id}/clone")
    async def clone_save(save_id: int, body: CloneSaveRequest) -> dict[str, Any]:
        src = storage.get_cloud_save_by_id(save_id)
        if src is None:
            raise HTTPException(status_code=404, detail=f"Save {save_id} not found")
        if storage.get_member(body.target_member_id) is None:
            raise HTTPException(status_code=404, detail=f"Target member {body.target_member_id} not found")
        saves_root = (cfg.data_dir / "saves").resolve()
        try:
            src_path = Path(src["file_path"]).resolve()
        except (ValueError, OSError) as exc:
            raise HTTPException(status_code=404, detail="Invalid source save path") from exc
        if not src_path.is_relative_to(saves_root) or not src_path.is_file():
            raise HTTPException(status_code=404, detail="Source save file missing on disk")

        target_slot = (body.target_slot_key or src["slot_key"]).strip() or "ios"
        if target_slot in (".", "..") or not _SAFE_SLOT_KEY_RE.match(target_slot):
            raise HTTPException(status_code=400, detail="Invalid target_slot_key")
        dest_dir = (saves_root / str(body.target_member_id)).resolve()
        dest_path = (dest_dir / f"{target_slot}.sav").resolve()
        if not dest_path.is_relative_to(saves_root):
            raise HTTPException(status_code=400, detail="Invalid target save path")
        if src_path == dest_path:
            raise HTTPException(status_code=400, detail="Source and destination save slot are identical")

        def _atomic_clone() -> int:
            dest_dir.mkdir(parents=True, exist_ok=True)
            tmp_path = dest_dir / f".{target_slot}.sav.{os.getpid()}.{secrets.token_hex(4)}.tmp"
            shutil.copyfile(src_path, tmp_path)
            os.replace(tmp_path, dest_path)
            return dest_path.stat().st_size

        dest_size = await asyncio.to_thread(_atomic_clone)
        try:
            extra_meta = json.loads(src.get("meta_json") or "{}")
            if not isinstance(extra_meta, dict):
                extra_meta = {}
        except ValueError:
            extra_meta = {}
        cloned = storage.upsert_cloud_save(
            member_id=body.target_member_id,
            slot_key=target_slot,
            file_path=str(dest_path),
            size_bytes=dest_size,
            md5_hex=src["md5_hex"],
            device_name=src["device_name"] or f"Cloned from #{src['member_id']}",
            uploaded_header=src["uploaded_header"],
            savegame_version=src["savegame_version"],
            extra_meta=extra_meta,
        )
        return {"save": cloned}

    @router.delete("/admin/saves/{save_id}")
    async def delete_save(save_id: int) -> dict[str, Any]:
        removed = storage.delete_cloud_save(save_id)
        if removed is None:
            raise HTTPException(status_code=404, detail=f"Save {save_id} not found")
        saves_root = (cfg.data_dir / "saves").resolve()
        try:
            path = Path(removed["file_path"]).resolve()
            if path.is_relative_to(saves_root) and path.is_file():
                path.unlink(missing_ok=True)
        except (ValueError, OSError):
            pass
        return {"deleted": True, "save_id": save_id}

    # ------------------------------------------------------------------
    # Private Accounts, Playtime Points & Playtime Store management
    # ------------------------------------------------------------------
    @router.get("/admin/accounts")
    async def list_private_accounts() -> dict[str, Any]:
        return {
            "accounts": storage.list_private_accounts(),
            "playtime_points_per_minute": cfg.playtime_points_per_minute,
            "playtime_points_per_usd": cfg.playtime_points_per_usd,
            "playtime_starter_points": cfg.playtime_starter_points,
        }

    @router.patch("/admin/accounts/{account_id}")
    async def update_private_account(
        account_id: int, body: PrivateAccountUpdateRequest
    ) -> dict[str, Any]:
        if body.role is not None and body.role.strip().lower() not in VALID_ACCOUNT_ROLES:
            raise HTTPException(
                status_code=400,
                detail=f"Invalid role '{body.role}'. Allowed: {', '.join(VALID_ACCOUNT_ROLES)}",
            )
        try:
            updated = storage.update_private_account(
                account_id,
                display_name=body.display_name,
                playtime_points=body.playtime_points,
                delta_points=body.delta_points,
                new_password=body.new_password,
                member_id=body.member_id,
                role=body.role,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if updated is None:
            raise HTTPException(status_code=404, detail=f"Account {account_id} not found")
        return {"account": updated}

    @router.post("/admin/accounts/{account_id}/password")
    async def reset_private_account_password(
        account_id: int, body: AccountPasswordResetRequest
    ) -> dict[str, Any]:
        try:
            updated = storage.update_private_account(account_id, new_password=body.password)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if updated is None:
            raise HTTPException(status_code=404, detail=f"Account {account_id} not found")
        return {"ok": True, "account": updated}

    @router.delete("/admin/accounts/{account_id}")
    async def delete_private_account(account_id: int) -> dict[str, Any]:
        if not storage.delete_private_account(account_id):
            raise HTTPException(status_code=404, detail=f"Account {account_id} not found")
        return {"deleted": True, "account_id": account_id}

    @router.get("/admin/store/catalog")
    async def admin_store_catalog(q: str = "", limit: int = 100) -> dict[str, Any]:
        clean_q = q.strip().lower()
        cap = max(1, min(int(limit), 500))
        overrides = {
            row["product_id"]: row for row in storage.list_store_price_overrides()
        }
        items: list[dict[str, Any]] = []
        for pid in sorted(SKU_TIERS):
            bare = pid.removeprefix("com.ea.mtx.")
            ov = overrides.get(pid) or overrides.get(bare)
            resolved = resolve_product(pid, points_per_usd=cfg.playtime_points_per_usd, override=ov)
            if ov is not None:
                resolved["overridden"] = True
            if clean_q:
                hay = f"{pid} {bare} {resolved.get('title', '')}".lower()
                if clean_q not in hay:
                    continue
            items.append(resolved)
            if len(items) >= cap:
                break
        return {"items": items, "total_catalog_skus": len(SKU_TIERS)}

    @router.post("/admin/playtime-config")
    async def update_playtime_config(body: PlaytimeConfigRequest) -> dict[str, Any]:
        if body.playtime_points_per_minute is not None:
            cfg.playtime_points_per_minute = max(0, int(body.playtime_points_per_minute))
            storage.set_kv("playtime_points_per_minute", str(cfg.playtime_points_per_minute))
        if body.playtime_points_per_usd is not None:
            cfg.playtime_points_per_usd = max(1, int(body.playtime_points_per_usd))
            storage.set_kv("playtime_points_per_usd", str(cfg.playtime_points_per_usd))
        if body.playtime_starter_points is not None:
            cfg.playtime_starter_points = max(0, int(body.playtime_starter_points))
            storage.set_kv("playtime_starter_points", str(cfg.playtime_starter_points))
        return {
            "playtime_points_per_minute": cfg.playtime_points_per_minute,
            "playtime_points_per_usd": cfg.playtime_points_per_usd,
            "playtime_starter_points": cfg.playtime_starter_points,
        }

    @router.get("/admin/leaderboard")
    async def get_leaderboard(limit: int = 100) -> dict[str, Any]:
        return {"entries": storage.list_leaderboard_enriched(limit=max(1, min(limit, 500)))}

    @router.get("/admin/store/purchases")
    async def list_store_purchases(limit: int = 100) -> dict[str, Any]:
        return {
            "purchases": storage.list_store_purchases(limit=max(1, min(limit, 500))),
            "overrides": storage.list_store_price_overrides(),
        }

    @router.post("/admin/store/overrides")
    async def set_store_override(body: StorePriceOverrideRequest) -> dict[str, Any]:
        if not body.product_id.strip():
            raise HTTPException(status_code=400, detail="product_id required")
        ov = storage.set_store_price_override(
            product_id=body.product_id,
            points_cost=body.points_cost,
            title=body.title,
            description=body.description,
        )
        return {"override": ov}

    @router.delete("/admin/store/overrides/{product_id}")
    async def delete_store_override(product_id: str) -> dict[str, Any]:
        if not storage.delete_store_price_override(product_id):
            raise HTTPException(status_code=404, detail="Override not found")
        return {"deleted": True, "product_id": product_id}

    # ------------------------------------------------------------------
    # Auto-submitted Client Crash Reports (/private/crash-report)
    # ------------------------------------------------------------------
    def _resolve_crash_path(crash_id: str) -> Path:
        if not _SAFE_CRASH_ID_RE.match(crash_id) or crash_id in (".", ".."):
            raise HTTPException(status_code=400, detail="Invalid crash report ID")
        crashes_root = cfg.crashes_dir.resolve()
        try:
            target = (crashes_root / crash_id).resolve()
        except (ValueError, OSError) as exc:
            raise HTTPException(status_code=400, detail="Invalid crash report path") from exc
        if not target.is_relative_to(crashes_root):
            raise HTTPException(status_code=400, detail="Invalid crash report path")
        if not target.is_file():
            raise HTTPException(status_code=404, detail=f"Crash report {crash_id} not found")
        return target

    @router.get("/admin/crashes")
    async def list_crash_reports(limit: int = 50) -> dict[str, Any]:
        capped = max(1, min(int(limit), 200))
        crashes_root = cfg.crashes_dir
        items: list[dict[str, Any]] = []
        total_count = 0
        if crashes_root.is_dir():
            files: list[tuple[float, Path]] = []
            for p in crashes_root.iterdir():
                if p.is_file() and _SAFE_CRASH_ID_RE.match(p.name):
                    try:
                        st = p.stat()
                        files.append((st.st_mtime, p))
                    except OSError:
                        continue
            total_count = len(files)
            files.sort(key=lambda pair: pair[0], reverse=True)
            for mtime, p in files[:capped]:
                try:
                    st = p.stat()
                    with p.open("r", encoding="utf-8", errors="replace") as fh:
                        preview_lines: list[str] = []
                        for line in fh:
                            stripped = line.rstrip("\r\n")
                            if stripped:
                                preview_lines.append(stripped)
                                if len(preview_lines) >= 8:
                                    break
                    items.append(
                        {
                            "id": p.name,
                            "size_bytes": st.st_size,
                            "modified_at": mtime,
                            "preview": "\n".join(preview_lines),
                        }
                    )
                except OSError:
                    continue
        return {"crashes": items, "total": total_count, "crashes_dir": str(crashes_root)}

    @router.api_route("/admin/crashes/{crash_id}", methods=["GET", "HEAD"])
    async def get_crash_report(request: Request, crash_id: str, download: bool = False) -> Response:
        target = _resolve_crash_path(crash_id)
        if download:
            return FileResponse(path=target, filename=crash_id, media_type="text/plain; charset=utf-8")
        content = target.read_text(encoding="utf-8", errors="replace")
        if request.method == "HEAD":
            return PlainTextResponse(
                content="",
                headers={"Content-Length": str(len(content.encode("utf-8")))},
            )
        return PlainTextResponse(content=content)

    @router.delete("/admin/crashes/{crash_id}")
    async def delete_crash_report(crash_id: str) -> dict[str, Any]:
        target = _resolve_crash_path(crash_id)
        target.unlink(missing_ok=True)
        return {"deleted": True, "id": crash_id}

    # ------------------------------------------------------------------
    # Client Performance & Lag Profiler Logs (/private/perf-log)
    # ------------------------------------------------------------------
    def _resolve_perf_id(log_id: str) -> str:
        clean = (log_id or "").strip()
        if clean.endswith(".json"):
            clean = clean[:-5]
        elif clean.endswith(".txt"):
            clean = clean[:-4]
        if not _SAFE_PERF_ID_RE.match(clean) or clean in (".", ".."):
            raise HTTPException(status_code=400, detail="Invalid perf log ID")
        perf_root = cfg.perf_logs_dir.resolve()
        target_json = (perf_root / f"{clean}.json").resolve()
        if not target_json.is_relative_to(perf_root):
            raise HTTPException(status_code=400, detail="Invalid perf log path")
        if not target_json.is_file():
            raise HTTPException(status_code=404, detail=f"Perf log {clean} not found")
        return clean

    @router.get("/admin/perf-logs")
    async def list_perf_logs(limit: int = 50) -> dict[str, Any]:
        capped = max(1, min(int(limit), 200))
        perf_root = cfg.perf_logs_dir
        items: list[dict[str, Any]] = []
        total_count = 0
        if perf_root.is_dir():
            files: list[tuple[float, Path]] = []
            for p in perf_root.iterdir():
                if p.is_file() and p.suffix == ".json" and _SAFE_PERF_ID_RE.match(p.stem):
                    try:
                        files.append((p.stat().st_mtime, p))
                    except OSError:
                        continue
            total_count = len(files)
            files.sort(key=lambda pair: pair[0], reverse=True)
            for _mt, p in files[:capped]:
                try:
                    rec = json.loads(p.read_text(encoding="utf-8", errors="replace"))
                    frames = rec.get("frames") or {}
                    mem = rec.get("memory") or {}
                    cpu = rec.get("cpu") or {}
                    diag = rec.get("diagnosis") or {}
                    stalls = rec.get("stalls") or []
                    items.append(
                        {
                            "id": rec.get("id") or p.stem,
                            "received_at": rec.get("received_at") or "",
                            "device_model": rec.get("device_model") or "unknown",
                            "ios_version": rec.get("ios_version") or "",
                            "username": rec.get("username") or "anonymous",
                            "trigger": rec.get("trigger") or "periodic",
                            "avg_fps": round(float(frames.get("avg_fps") or 0.0), 1),
                            "p95_ms": round(float(frames.get("p95_ms") or 0.0), 1),
                            "p99_ms": round(float(frames.get("p99_ms") or 0.0), 1),
                            "max_ms": round(float(frames.get("max_ms") or 0.0), 1),
                            "work_ms": round(float(frames.get("avg_work_ms") or 0.0), 1),
                            "present_ms": round(float(frames.get("avg_present_ms") or 0.0), 1),
                            "ram_mb": int(mem.get("ram_mb") or 0),
                            "cpu_pct": round(float(cpu.get("total_cpu_pct") or 0.0), 1),
                            "hitches_100ms": int(frames.get("hitches_100ms") or 0),
                            "stalls_count": len(stalls) if isinstance(stalls, list) else 0,
                            "severity": diag.get("severity") or "smooth",
                            "primary_bottleneck": diag.get("primary_bottleneck") or "SMOOTH",
                            "summary": diag.get("summary") or "",
                        }
                    )
                except Exception:
                    continue
        return {"perf_logs": items, "total": total_count, "perf_logs_dir": str(perf_root)}

    @router.api_route("/admin/perf-logs/{log_id}", methods=["GET", "HEAD"])
    async def get_perf_log(
        request: Request,
        log_id: str,
        format: str = "txt",
        download: bool = False,
    ) -> Response:
        clean = _resolve_perf_id(log_id)
        ext = "json" if format.lower() == "json" else "txt"
        target = cfg.perf_logs_dir / f"{clean}.{ext}"
        if not target.is_file():
            target = cfg.perf_logs_dir / f"{clean}.json"
            ext = "json"
        if download:
            media = "application/json; charset=utf-8" if ext == "json" else "text/plain; charset=utf-8"
            return FileResponse(path=target, filename=f"{clean}.{ext}", media_type=media)
        content = target.read_text(encoding="utf-8", errors="replace")
        if request.method == "HEAD":
            media = "application/json; charset=utf-8" if ext == "json" else "text/plain; charset=utf-8"
            return Response(content="", headers={"Content-Length": str(len(content.encode("utf-8")))}, media_type=media)
        if ext == "json":
            return JSONResponse(content=json.loads(content))
        return PlainTextResponse(content=content)

    @router.delete("/admin/perf-logs/{log_id}")
    async def delete_perf_log(log_id: str) -> dict[str, Any]:
        clean = _resolve_perf_id(log_id)
        for ext in (".json", ".txt"):
            (cfg.perf_logs_dir / f"{clean}{ext}").unlink(missing_ok=True)
        return {"deleted": True, "id": clean}

    @router.delete("/admin/perf-logs")
    async def clear_perf_logs() -> dict[str, Any]:
        removed = 0
        if cfg.perf_logs_dir.is_dir():
            for p in list(cfg.perf_logs_dir.iterdir()):
                if p.is_file() and p.suffix in (".json", ".txt"):
                    try:
                        p.unlink(missing_ok=True)
                        if p.suffix == ".json":
                            removed += 1
                    except OSError:
                        pass
        return {"deleted": removed}

    @router.get("/admin/game-tweaks")
    async def get_game_tweaks() -> dict[str, Any]:
        kv = storage.get_all_kv()
        raw_cfg: dict[str, Any] = dict(DEFAULT_TWEAKS_CONFIG)
        saved_json = kv.get("game_tweaks_config")
        if saved_json:
            try:
                parsed = json.loads(saved_json)
                if isinstance(parsed, dict):
                    raw_cfg = normalize_tweaks_config(parsed)
            except ValueError:
                pass
        base_dir = cfg.data_dir / "base_sbins"
        base_ready = all((base_dir / fn).is_file() for fn in BASE_TWEAK_FILES)
        manifest_path = cfg.assets_dir / "fm-0036" / "manifest_400"
        manifest_push_id = None
        if manifest_path.is_file():
            try:
                manifest_push_id, _ = _read_manifest_meta(manifest_path)
            except Exception:
                manifest_push_id = None
        report: dict[str, Any] | None = None
        report_path = cfg.assets_dir / "fm-0036" / "game_tweaks_report.json"
        if report_path.is_file():
            try:
                report = json.loads(report_path.read_text(encoding="utf-8"))
            except ValueError:
                report = None
        return {
            "config": raw_cfg,
            "presets": GAME_TWEAK_PRESETS,
            "base_sbins_ready": base_ready,
            "manifest_data_push_id": manifest_push_id,
            "report": report,
        }

    @router.post("/admin/game-tweaks")
    async def update_game_tweaks(body: GameTweaksUpdateRequest) -> dict[str, Any]:
        updates = body.model_dump(exclude_none=True)
        kv = storage.get_all_kv()
        current_cfg = dict(DEFAULT_TWEAKS_CONFIG)
        saved_json = kv.get("game_tweaks_config")
        if saved_json:
            try:
                parsed = json.loads(saved_json)
                if isinstance(parsed, dict):
                    current_cfg = normalize_tweaks_config(parsed)
            except ValueError:
                pass
        req_preset = str(updates.get("preset") or "").strip().lower()
        cur_preset = str(current_cfg.get("preset") or "").strip().lower()
        if req_preset in GAME_TWEAK_PRESETS and (req_preset != cur_preset or set(updates.keys()) == {"preset"}):
            base_cfg = dict(GAME_TWEAK_PRESETS[req_preset])
            merged = {**base_cfg, **updates}
            norm_cfg = normalize_tweaks_config(merged)
            preset_norm = normalize_tweaks_config(base_cfg)
            if {k: v for k, v in norm_cfg.items() if k != "preset"} != {
                k: v for k, v in preset_norm.items() if k != "preset"
            }:
                norm_cfg["preset"] = "custom"
        else:
            merged = {**current_cfg, **updates}
            norm_cfg = normalize_tweaks_config(merged)

        base_dir = cfg.data_dir / "base_sbins"
        missing = [fn for fn in BASE_TWEAK_FILES if not (base_dir / fn).is_file()]
        if missing:
            raise HTTPException(
                status_code=400,
                detail=f"Missing base_sbins files ({', '.join(missing)}); export baseline .sb files first.",
            )

        base_sbins = {fn: (base_dir / fn).read_bytes() for fn in BASE_TWEAK_FILES}
        fm_dir = cfg.assets_dir / "fm-0036"
        try:
            summary = await asyncio.to_thread(
                apply_game_tweaks_to_datapush,
                fm_dir,
                base_sbins,
                norm_cfg,
            )
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"Failed to apply game tweaks: {exc}") from exc

        storage.set_kv("game_tweaks_config", json.dumps(norm_cfg))
        return {"ok": True, **summary}

    @router.get("/admin/weather")
    async def get_admin_weather() -> dict[str, Any]:
        return get_world_weather(storage)

    @router.post("/admin/weather")
    async def update_admin_weather(body: WorldWeatherUpdateRequest) -> dict[str, Any]:
        try:
            state = set_world_weather(storage, body.model_dump(exclude_none=True))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        android_dp = rebuild_android_v119_weather_datapush(
            cfg.assets_dir,
            cfg.data_dir / "base_sbins",
            state,
        )
        return {"ok": True, **state, "android_datapush": android_dp}

    @router.get("/admin/store-theme")
    async def admin_get_store_theme() -> dict[str, Any]:
        return {"options": theme_options(), **resolve_store_theme(storage)}

    @router.post("/admin/store-theme")
    async def admin_set_store_theme(body: StoreThemeRequest) -> dict[str, Any]:
        try:
            set_store_theme_choice(storage, body.theme)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"ok": True, "options": theme_options(), **resolve_store_theme(storage)}

    @router.post("/admin/db/cleanup")
    async def admin_db_cleanup(body: DbCleanupRequest | None = None) -> dict[str, Any]:
        opts = body or DbCleanupRequest()
        result = storage.cleanup_database(clear_traffic=opts.clear_traffic)
        deleted_crashes = 0
        if opts.clear_crashes and cfg.crashes_dir.is_dir():
            for p in list(cfg.crashes_dir.iterdir()):
                if p.is_file() and _SAFE_CRASH_ID_RE.match(p.name):
                    try:
                        p.unlink(missing_ok=True)
                        deleted_crashes += 1
                    except OSError:
                        continue
        result["deleted_crashes"] = deleted_crashes
        return {"status": "ok", **result}

    # ------------------------------------------------------------------
    # Dev Lab: Live Client Telemetry, Engine Manipulation, I/O & Response Rules
    # ------------------------------------------------------------------
    @router.get("/admin/dev/devices")
    async def dev_list_devices() -> dict[str, Any]:
        return {
            "devices": bridge.list_devices(),
            "commands": bridge.list_recent_commands(limit=50),
        }

    @router.post("/admin/dev/command")
    async def dev_send_command(body: DevCommandRequest) -> dict[str, Any]:
        if body.type not in VALID_DEV_COMMAND_TYPES:
            raise HTTPException(
                status_code=400,
                detail=f"Invalid command type '{body.type}'. Must be one of: {sorted(VALID_DEV_COMMAND_TYPES)}",
            )
        cmd = bridge.enqueue_command(
            target=body.target,
            cmd_type=body.type,
            payload=body.payload,
        )
        return {"ok": True, "command": cmd}

    @router.get("/admin/dev/io")
    async def dev_get_io(limit: int = 100) -> dict[str, Any]:
        cap = max(1, min(int(limit), 250))
        return {
            "client_io": bridge.list_client_io(limit=cap),
            "server_traffic": storage.recent_traffic(limit=min(cap, 150)),
        }

    @router.get("/admin/dev/rules")
    async def dev_list_rules() -> dict[str, Any]:
        return {"rules": bridge.list_rules()}

    @router.post("/admin/dev/rules")
    async def dev_add_rule(body: DevRuleRequest) -> dict[str, Any]:
        try:
            rule = bridge.add_rule(
                path_prefix=body.path_prefix,
                json_patch=body.json_patch,
                enabled=body.enabled,
                note=body.note,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"ok": True, "rule": rule}

    @router.delete("/admin/dev/rules/{rule_id}")
    async def dev_delete_rule(rule_id: int) -> dict[str, Any]:
        if not bridge.delete_rule(rule_id):
            raise HTTPException(status_code=404, detail=f"Dev rule {rule_id} not found")
        return {"ok": True, "deleted": True, "rule_id": rule_id}

    # ------------------------------------------------------------------
    # Dynamic Weather Scheduler, Daily Login Streaks, Architect Homes,
    # Server Health Metrics & One-Click Full Backup (.zip)
    # ------------------------------------------------------------------
    @router.get("/admin/weather-schedule")
    async def admin_get_weather_schedule() -> dict[str, Any]:
        return {
            "schedule": get_weather_schedule(storage),
            "world_weather": get_world_weather(storage),
        }

    @router.post("/admin/weather-schedule")
    async def admin_set_weather_schedule(body: WeatherScheduleUpdateRequest) -> dict[str, Any]:
        updates = {k: v for k, v in body.model_dump().items() if v is not None}
        sched = set_weather_schedule(storage, updates)
        return {"ok": True, "schedule": sched, "world_weather": get_world_weather(storage)}

    @router.post("/admin/weather-schedule/advance")
    async def admin_advance_weather_schedule() -> dict[str, Any]:
        res = await asyncio.to_thread(advance_weather_schedule, storage, cfg, force=True)
        if res is None:
            raise HTTPException(status_code=500, detail="Unable to advance weather schedule")
        return {"ok": True, **res}

    @router.get("/admin/daily-rewards")
    async def admin_daily_rewards() -> dict[str, Any]:
        return list_daily_rewards_overview(storage)

    @router.get("/admin/architect-homes")
    async def admin_list_architect_homes() -> dict[str, Any]:
        sfp_live = (cfg.assets_dir / "sfp-live").resolve()
        manifest = sfp_live / "manifest_architect_homes"
        rounds: list[dict[str, Any]] = []
        if sfp_live.is_dir():
            for p in sorted(sfp_live.iterdir()):
                if p.is_file() and p.name.startswith("architect_homes_round_"):
                    st = p.stat()
                    rounds.append(
                        {
                            "filename": p.name,
                            "size_bytes": int(st.st_size),
                            "size_kb": round(st.st_size / 1024, 1),
                            "updated_at": int(st.st_mtime),
                        }
                    )
        return {
            "manifest_exists": manifest.is_file(),
            "manifest_bytes": int(manifest.stat().st_size) if manifest.is_file() else 0,
            "manifest_updated_at": int(manifest.stat().st_mtime) if manifest.is_file() else 0,
            "rounds": rounds,
        }

    @router.post("/admin/architect-homes/refresh")
    async def admin_refresh_architect_homes() -> dict[str, Any]:
        sfp_live = (cfg.assets_dir / "sfp-live").resolve()
        manifest = sfp_live / "manifest_architect_homes"
        if not manifest.is_file():
            raise HTTPException(status_code=404, detail="manifest_architect_homes not found")
        now = time.time()
        os.utime(manifest, (now, now))
        return await admin_list_architect_homes()

    @router.get("/admin/health-metrics")
    async def admin_health_metrics(request: Request) -> dict[str, Any]:
        started = float(getattr(request.app.state, "started_at", time.time()))
        uptime_sec = max(0, int(time.time() - started))
        st = storage.stats()
        recent = storage.recent_traffic(limit=200)
        err_4xx = sum(1 for r in recent if 400 <= int(r.get("status_code") or 0) < 500)
        err_5xx = sum(1 for r in recent if int(r.get("status_code") or 0) >= 500)

        rss_mb = 0.0
        try:
            statm = Path("/proc/self/statm").read_text(encoding="utf-8").split()
            if len(statm) >= 2:
                rss_mb = round((int(statm[1]) * os.sysconf("SC_PAGE_SIZE")) / (1024 * 1024), 1)
        except Exception:
            pass

        saves_root = (cfg.data_dir / "saves").resolve()
        snap_count = 0
        if saves_root.is_dir():
            for p in saves_root.glob("*/snapshots/*.sav"):
                if p.is_file():
                    snap_count += 1

        crashes_count = 0
        if cfg.crashes_dir.is_dir():
            crashes_count = sum(1 for p in cfg.crashes_dir.iterdir() if p.is_file())

        perf_logs_count = 0
        if cfg.perf_logs_dir.is_dir():
            perf_logs_count = sum(1 for p in cfg.perf_logs_dir.iterdir() if p.is_file() and p.suffix == ".json")

        return {
            "ok": True,
            "version": __version__,
            "db_backend": storage.db_backend,
            "admin_auth_enabled": cfg.admin_auth_enabled,
            "rolling_backups_count": len(list_rolling_backups(cfg)),
            "plugins_count": len(storage.list_plugins()),
            "uptime_seconds": uptime_sec,
            "rss_mb": rss_mb,
            "db_kb": round(int(st.get("db_size_bytes") or 0) / 1024, 1),
            "members": int(st.get("cloudcell_members") or 0),
            "accounts": int(st.get("private_accounts") or 0),
            "cloud_saves": int(st.get("cloud_saves") or 0),
            "snapshots": snap_count,
            "crashes": crashes_count,
            "perf_logs": perf_logs_count,
            "dev_devices": len(bridge.list_devices()),
            "recent_4xx": err_4xx,
            "recent_5xx": err_5xx,
            "weather_schedule": get_weather_schedule(storage),
        }

    # ------------------------------------------------------------------
    # Admin Master Security (Auth / Password / Stealth Portal Path)
    # ------------------------------------------------------------------
    @router.get("/admin/auth/me")
    async def admin_auth_me(request: Request) -> dict[str, Any]:
        sess = getattr(request.state, "admin_session", None)
        portal = get_active_portal_path(cfg, storage)
        if not sess:
            tok = extract_admin_token_from_headers(request.headers, request.cookies)
            sess = storage.get_admin_session(tok) if tok else None
        return {
            "authenticated": bool(sess or not cfg.admin_auth_enabled),
            "auth_enabled": cfg.admin_auth_enabled,
            "username": str(sess.get("username")) if sess else ("local-open" if not cfg.admin_auth_enabled else ""),
            "role": str(sess.get("role")) if sess else ("admin" if not cfg.admin_auth_enabled else ""),
            "portal_path": portal,
            "admin_users_count": storage.count_admin_users(),
        }

    @router.post("/admin/auth/logout")
    async def admin_auth_logout(request: Request) -> Response:
        tok = extract_admin_token_from_headers(request.headers, request.cookies)
        if tok:
            storage.revoke_admin_session(tok)
        portal = get_active_portal_path(cfg, storage)
        resp = JSONResponse({"ok": True, "portal_path": portal})
        resp.delete_cookie(key=ADMIN_SESSION_COOKIE, path="/")
        return resp

    @router.post("/admin/auth/password")
    async def admin_change_password(
        request: Request, body: AdminPasswordChangeRequest
    ) -> dict[str, Any]:
        new_pw = body.new_password or ""
        if len(new_pw) < 8:
            raise HTTPException(status_code=400, detail="New master password must be at least 8 characters.")
        sess = getattr(request.state, "admin_session", None)
        target_user = (body.username or (sess.get("username") if sess else None) or "admin").strip()
        existing_count = storage.count_admin_users()
        if cfg.admin_auth_enabled and existing_count > 0:
            if not body.current_password:
                raise HTTPException(status_code=400, detail="Current password is required.")
            verified = storage.authenticate_admin(username=target_user, password=body.current_password)
            if verified is None and sess and sess.get("username"):
                verified = storage.authenticate_admin(username=str(sess["username"]), password=body.current_password)
            if verified is None:
                raise HTTPException(status_code=403, detail="Current password is incorrect.")
        storage.ensure_admin_user(target_user, new_pw, role="admin")
        storage.set_admin_password(target_user, new_pw)
        return {"ok": True, "username": target_user}

    @router.put("/admin/auth/portal-path")
    async def admin_update_portal_path(body: AdminPortalPathRequest) -> dict[str, Any]:
        raw = (body.portal_path or "").strip()
        if not raw:
            raise HTTPException(status_code=400, detail="portal_path cannot be empty")
        try:
            normalized = normalize_portal_path(raw, fallback="")
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if not normalized:
            raise HTTPException(
                status_code=400,
                detail="Portal path must be / + 3..40 alphanumeric, dash, or underscore characters.",
            )
        storage.set_kv("admin_portal_path", normalized)
        return {"ok": True, "portal_path": normalized}

    # ------------------------------------------------------------------
    # Rolling & Full Backups (PostgreSQL 16 + SQLite)
    # ------------------------------------------------------------------
    @router.get("/admin/backups")
    async def admin_list_backups() -> dict[str, Any]:
        return {
            "backups": list_rolling_backups(cfg),
            "interval_hours": cfg.rolling_backup_interval_hours,
            "keep": cfg.rolling_backup_keep,
            "db_backend": storage.db_backend,
        }

    @router.post("/admin/backups/create")
    async def admin_create_rolling_backup() -> dict[str, Any]:
        created = await asyncio.to_thread(write_rolling_backup, storage, cfg)
        return {
            "ok": True,
            "backup": created,
            "backups": list_rolling_backups(cfg),
        }

    @router.api_route("/admin/backups/{filename}", methods=["GET", "HEAD"])
    async def admin_download_rolling_backup(filename: str) -> Response:
        if not SAFE_BACKUP_NAME_RE.match(filename):
            raise HTTPException(status_code=404, detail="Unknown backup file")
        target = (cfg.backups_dir / filename).resolve()
        try:
            target.relative_to(cfg.backups_dir.resolve())
        except ValueError as exc:
            raise HTTPException(status_code=404, detail="Invalid backup path") from exc
        if not target.is_file():
            raise HTTPException(status_code=404, detail="Backup file not found")
        return FileResponse(path=target, filename=filename, media_type="application/zip")

    @router.api_route("/admin/backup/download", methods=["GET", "HEAD"])
    async def admin_download_backup(request: Request) -> Response:
        blob = await asyncio.to_thread(create_full_backup_zip, storage, cfg)
        ts_str = time.strftime("%Y%m%d_%H%M%S", time.gmtime())
        fname = f"sfp-private-backup-{ts_str}.zip"
        return Response(
            content=b"" if request.method == "HEAD" else blob,
            media_type="application/zip",
            headers={
                "Content-Disposition": f'attachment; filename="{fname}"',
                "Content-Length": str(len(blob)),
            },
        )

    # ------------------------------------------------------------------
    # Plugin Registry (Dynamic iOS / Android Plugins)
    # ------------------------------------------------------------------
    @router.get("/admin/plugins")
    async def admin_list_plugins() -> dict[str, Any]:
        return {
            "plugins": storage.list_plugins(),
            "plugins_dir": str(cfg.plugins_dir),
        }

    @router.post("/admin/plugins/rescan")
    async def admin_rescan_plugins() -> dict[str, Any]:
        await asyncio.to_thread(scan_plugins_on_disk, storage, cfg)
        return {"ok": True, "plugins": storage.list_plugins()}

    @router.patch("/admin/plugins/{plugin_id}")
    async def admin_update_plugin(
        plugin_id: str, body: PluginUpdateRequest
    ) -> dict[str, Any]:
        req_role = body.required_role if body.required_role is not None else body.min_role
        if req_role is not None and req_role.strip().lower() not in VALID_ACCOUNT_ROLES:
            raise HTTPException(
                status_code=400,
                detail=f"Invalid required_role '{req_role}'. Allowed: {', '.join(VALID_ACCOUNT_ROLES)}",
            )
        try:
            updated = storage.update_plugin(
                plugin_id,
                enabled=body.enabled,
                required_role=req_role,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if updated is None:
            raise HTTPException(status_code=404, detail=f"Plugin '{plugin_id}' not found")
        return {"ok": True, "plugin": updated}

    # ------------------------------------------------------------------
    # Community Events, Architect Submissions & Achievements Overview
    # ------------------------------------------------------------------
    @router.get("/admin/events")
    async def admin_list_events() -> dict[str, Any]:
        return {
            "events": storage.list_community_events(),
            "active_event": storage.get_active_community_event(),
            "templates": EVENT_TEMPLATES,
        }

    @router.post("/admin/events")
    async def admin_create_event(body: CommunityEventCreateRequest) -> dict[str, Any]:
        tpl = EVENT_TEMPLATES.get((body.template or "").strip().lower())
        now = time.time()
        if tpl is not None:
            title = body.title.strip() or tpl["title"]
            slug = body.slug.strip() or f"{body.template.strip().lower()}-{int(now)}"
            desc = body.description.strip() or tpl["description"]
            weather = body.weather if body.weather != "auto" else tpl["weather"]
            tod = body.time_of_day if body.time_of_day != "auto" else tpl["time_of_day"]
            tweak_preset = body.tweak_preset or tpl["tweak_preset"]
            mult = body.pt_multiplier if body.pt_multiplier > 1.0 else tpl["pt_multiplier"]
            ann = body.announcement.strip() or tpl["announcement"]
            dur_h = max(0.5, float(body.duration_hours or tpl["default_duration_hours"]))
        else:
            title = body.title.strip()
            slug = body.slug.strip() or f"custom-{int(now)}"
            desc = body.description.strip()
            weather = body.weather
            tod = body.time_of_day
            tweak_preset = body.tweak_preset
            mult = body.pt_multiplier
            ann = body.announcement.strip()
            dur_h = max(0.5, float(body.duration_hours or 48.0))
        try:
            ev = storage.create_community_event(
                slug=slug,
                title=title,
                description=desc,
                weather=weather,
                time_of_day=tod,
                tweak_preset=tweak_preset,
                pt_multiplier=mult,
                announcement=ann,
                starts_at=now,
                ends_at=now + dur_h * 3600.0,
                active=False,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if body.activate_now:
            ev = await asyncio.to_thread(activate_event, storage, cfg, int(ev["id"])) or ev
        return {"ok": True, "event": ev}

    @router.post("/admin/events/{event_id}/activate")
    async def admin_activate_event(event_id: int) -> dict[str, Any]:
        ev = await asyncio.to_thread(activate_event, storage, cfg, event_id)
        if ev is None:
            raise HTTPException(status_code=404, detail=f"Event {event_id} not found")
        return {"ok": True, "event": ev}

    @router.post("/admin/events/{event_id}/end")
    async def admin_end_event(event_id: int) -> dict[str, Any]:
        ev = await asyncio.to_thread(end_event, storage, cfg, event_id)
        if ev is None:
            raise HTTPException(status_code=404, detail=f"Event {event_id} not found")
        return {"ok": True, "event": ev}

    @router.delete("/admin/events/{event_id}")
    async def admin_delete_event(event_id: int) -> dict[str, Any]:
        if not storage.delete_community_event(event_id):
            raise HTTPException(status_code=404, detail=f"Event {event_id} not found")
        return {"ok": True, "deleted": True, "event_id": event_id}

    @router.get("/admin/architect-submissions")
    async def admin_list_architect_submissions() -> dict[str, Any]:
        return {"submissions": storage.list_architect_submissions(limit=100)}

    @router.patch("/admin/architect-submissions/{submission_id}")
    async def admin_review_architect_submission(
        submission_id: int, body: ArchitectReviewRequest
    ) -> dict[str, Any]:
        try:
            sub = storage.update_architect_submission(
                submission_id, status=body.status, admin_note=body.admin_note
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if sub is None:
            raise HTTPException(status_code=404, detail=f"Submission {submission_id} not found")
        newly_unlocked: list[dict[str, Any]] = []
        if sub["status"] in ("approved", "featured"):
            touch_architect_manifest_if_present(cfg)
            ev_res = evaluate_achievements(storage, int(sub["account_id"]))
            newly_unlocked = ev_res.get("newly_unlocked", [])
        return {"ok": True, "submission": sub, "newly_unlocked": newly_unlocked}

    @router.delete("/admin/architect-submissions/{submission_id}")
    async def admin_delete_architect_submission(submission_id: int) -> dict[str, Any]:
        if not storage.delete_architect_submission(submission_id):
            raise HTTPException(status_code=404, detail=f"Submission {submission_id} not found")
        return {"ok": True, "deleted": True, "submission_id": submission_id}

    @router.get("/admin/achievements/overview")
    async def admin_achievements_overview() -> dict[str, Any]:
        summary = storage.list_all_achievements_summary()
        return {
            "ok": True,
            "catalog": list(ACHIEVEMENT_CATALOG),
            **summary,
        }

    return router
