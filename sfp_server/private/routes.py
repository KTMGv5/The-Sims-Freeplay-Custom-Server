"""Private Server Login, Friends (Party Boat), Playtime Heartbeat, Playtime Store, and Tweak download routes."""

from __future__ import annotations

import asyncio
import base64
from datetime import datetime, timezone
import hashlib
import json
import html
import logging
import os
from pathlib import Path
import re
import secrets
import threading
import time
from typing import Any

from fastapi import APIRouter, Header, HTTPException, Request, Response
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from pydantic import BaseModel, ConfigDict

from sfp_server.store_theme import resolve_store_theme
from sfp_server.cdn.buy_catalog import BuyCatalogCache
from sfp_server.cdn.buy_thumbs import ObjectIcons, SurfaceThumbs
from sfp_server.cdn.game_tweaks import get_world_weather
from sfp_server.cdn.v119_catalog import load_v119_export_catalog
from sfp_server.community import (
    evaluate_achievements,
    get_active_pt_multiplier,
    render_community_hub_html,
)
from sfp_server.config import ServerSettings, strip_host_port
from sfp_server.dev_bridge import DevBridge
from sfp_server.perf_analyzer import save_perf_log
from sfp_server.private.catalog import resolve_product
from sfp_server.private.cydia_repo import REPO_ICON, CydiaRepo, cydia_share_url, repo_url_for_host
from sfp_server.private.diagnostics import delete_reports_for_user, prune_old_reports
from sfp_server.private.guard import SlidingWindowLimiter, UpdateNotifier, client_ip
from sfp_server.private.ingame_admin import create_ingame_admin_router, is_secure_request
from sfp_server.private.towns import create_towns_router
from sfp_server.scheduler import claim_daily_reward, get_daily_status
from sfp_server.storage import ServerStorage
from sfp_server.ui_compat import UI_HEAD_BOOTSTRAP_SCRIPT, apply_ui_classes

logger = logging.getLogger("sfp.private")
_CRASH_WRITE_LOCK = threading.Lock()
_MAX_CRASH_FILES = 200


class RegisterRequest(BaseModel):
    username: str
    # Old clients send the typed password; Core 2.6.4+ sends only password_prehash
    password: str = ""
    password_prehash: str = ""
    display_name: str = ""
    member_id: int | None = None


class LoginRequest(BaseModel):
    username: str
    password: str = ""
    password_prehash: str = ""


class HeartbeatRequest(BaseModel):
    token: str = ""
    elapsed_sec: int = 60


class StoreCatalogRequest(BaseModel):
    token: str = ""
    product_ids: list[str] = []


class StorePurchaseRequest(BaseModel):
    token: str = ""
    product_id: str
    member_id: int | None = None


class RedeemRewardRequest(BaseModel):
    token: str = ""
    reward_key: str


class DailyClaimRequest(BaseModel):
    token: str = ""


class SendFriendGiftRequest(BaseModel):
    token: str = ""
    target_member_id: int | None = None
    target_username: str = ""
    pack_key: str = "gift_simoleons_100k"
    note: str = ""


FRIEND_GIFT_PACKS: dict[str, dict[str, Any]] = {
    "gift_simoleons_100k": {
        "title": "Friend Gift: +100,000 Simoleons",
        "cost": 40,
        "reward_spec": "simoleons:100000",
    },
    "gift_lp_50": {
        "title": "Friend Gift: +50 Life Points",
        "cost": 40,
        "reward_spec": "lifepoints:50",
    },
    "gift_sp_50": {
        "title": "Friend Gift: +50 Social Points",
        "cost": 40,
        "reward_spec": "socialpoints:50",
    },
}


class CrashReportRequest(BaseModel):
    token: str = ""
    source: str = "signal"
    filename: str = ""
    device_model: str = ""
    ios_version: str = ""
    tweak_version: str = ""
    app_version: str = ""
    signal: str = ""
    crashed_at: str = ""
    report: str
    consent: bool = False


class PerfLogRequest(BaseModel):
    model_config = ConfigDict(extra="allow")

    token: str = ""
    trigger: str = "periodic"
    device_model: str = ""
    ios_version: str = ""
    tweak_version: str = ""
    app_version: str = ""
    window_sec: float = 0.0
    frames: dict[str, Any] = {}
    gl: dict[str, Any] = {}
    memory: dict[str, Any] = {}
    cpu: dict[str, Any] = {}
    config: dict[str, Any] = {}
    hitches: list[dict[str, Any]] = []
    stalls: list[dict[str, Any]] = []
    plugins: list[str] = []
    consent: bool = False


class ChangePasswordRequest(BaseModel):
    # Login prehashes (storage.login_prehash), never the typed passwords
    current_password_prehash: str
    new_password_prehash: str


class DiagnosticsConsentRequest(BaseModel):
    token: str = ""
    enabled: bool
    tweak_version: str = ""


class EquipTitleRequest(BaseModel):
    token: str = ""
    title: str = ""


class ArchitectSubmitRequest(BaseModel):
    token: str = ""
    lot_name: str
    description: str = ""
    style_tag: str = "modern"
    save_slot_key: str = ""


class ArchitectVoteRequest(BaseModel):
    token: str = ""


class DevTelemetryRequest(BaseModel):
    token: str = ""
    device_id: str = ""
    member_id: int | None = None
    account_id: int | None = None
    username: str = ""
    platform: str = "iOS"
    model: str = ""
    os_version: str = ""
    tweak_version: str = ""
    fps: float | None = None
    ram_mb: float | None = None
    weather_diag: dict[str, Any] = {}
    engine_vars: list[dict[str, Any]] = []
    engine_actions: list[str] = []
    recent_io: list[dict[str, Any]] = []


PLAYTIME_REWARD_PACKS: dict[str, dict[str, Any]] = {
    "simoleons_250k": {
        "title": "+250,000 Simoleons",
        "cost": 50,
        "reward_spec": "simoleons:250000",
        "message": "Redeemed +250,000 Simoleons with Playtime Points!",
    },
    "lp_100": {
        "title": "+100 Life Points (LP)",
        "cost": 50,
        "reward_spec": "lifepoints:100",
        "message": "Redeemed +100 Life Points with Playtime Points!",
    },
    "sp_100": {
        "title": "+100 Social Points (SP)",
        "cost": 50,
        "reward_spec": "socialpoints:100",
        "message": "Redeemed +100 Social Points with Playtime Points!",
    },
    "mega_pack": {
        "title": "Mega Pack (1M Simoleons + 500 LP + 500 SP)",
        "cost": 150,
        "reward_spec": "simoleons:1000000,lifepoints:500,socialpoints:500",
        "message": "Redeemed Mega Currency Pack with Playtime Points!",
    },
    "simoleons_1m": {
        "title": "+1,000,000 Simoleons",
        "cost": 120,
        "reward_spec": "simoleons:1000000",
        "message": "Redeemed +1,000,000 Simoleons with Playtime Points!",
    },
    "lp_500": {
        "title": "+500 Life Points (LP)",
        "cost": 150,
        "reward_spec": "lifepoints:500",
        "message": "Redeemed +500 Life Points with Playtime Points!",
    },
    "sp_500": {
        "title": "+500 Social Points (SP)",
        "cost": 150,
        "reward_spec": "socialpoints:500",
        "message": "Redeemed +500 Social Points with Playtime Points!",
    },
    "builder_vault": {
        "title": "Builder Vault (5M Simoleons + 1,000 LP + 1,000 SP + 500 VIP + 25 Cakes)",
        "cost": 250,
        "reward_spec": "simoleons:5000000,lifepoints:1000,socialpoints:1000,vippoints:500,rainbowcakes:25",
        "message": "Redeemed Builder Vault with Playtime Points!",
    },
}


def _extract_token(
    explicit_token: str = "",
    query_token: str = "",
    authorization: str | None = None,
) -> str:
    clean_explicit = (explicit_token or "").strip()
    if clean_explicit:
        return clean_explicit
    clean_query = (query_token or "").strip()
    if clean_query:
        return clean_query
    if authorization:
        parts = authorization.strip().split(" ", 1)
        if len(parts) == 2 and parts[0].lower() == "bearer":
            return parts[1].strip()
        return authorization.strip()
    return ""


_ROLE_RANK: dict[str, int] = {"player": 0, "dev": 1, "admin": 2}
_SAFE_PLUGIN_FILE_RE = re.compile(r"^[a-zA-Z0-9._-]{1,128}\.(deb|dylib|apk)$")


def _account_role(acct: dict[str, Any] | None) -> str:
    if not acct:
        return "player"
    raw = str(acct.get("role") or "player").strip().lower()
    return raw if raw in _ROLE_RANK else "player"


def _has_min_role(acct: dict[str, Any] | None, required: str) -> bool:
    return _ROLE_RANK.get(_account_role(acct), 0) >= _ROLE_RANK.get(required.strip().lower(), 0)


def _unauth_response(message: str | None = None) -> JSONResponse:
    payload: dict[str, Any] = {"ok": False, "error": "not_authenticated"}
    if message:
        payload["message"] = message
    return JSONResponse(status_code=401, content=payload)


def _dev_required_response(message: str = "Developer or Admin role required.") -> JSONResponse:
    return JSONResponse(
        status_code=403,
        content={"ok": False, "error": "dev_role_required", "message": message},
    )


# Public community server the clients connect to by default (tweak/SFPPrivateCore.m,
# tools/patch_android_apk.py)
PUBLIC_SERVER_URL = "http://fp.idobyte.com"
PUBLIC_SERVER_HOST = PUBLIC_SERVER_URL.split("://", 1)[1]


def create_private_router(
    cfg: ServerSettings,
    storage: ServerStorage,
    dev_bridge: DevBridge | None = None,
) -> APIRouter:
    router = APIRouter(tags=["private"])
    router.include_router(create_ingame_admin_router(cfg, storage, _extract_token))
    router.include_router(create_towns_router(cfg, storage, _extract_token))
    bridge = dev_bridge or DevBridge()
    # Public-server protection: failed logins and new accounts per client IP
    login_failures = SlidingWindowLimiter(max_events=10, window_sec=15 * 60)
    signups = SlidingWindowLimiter(max_events=5, window_sec=60 * 60)
    updates = UpdateNotifier(cfg.tweak_dir / "sfp-private-core.deb")
    cydia = CydiaRepo(cfg.tweak_dir)
    object_icons = ObjectIcons(cfg.assets_dir)
    buy_catalog = BuyCatalogCache(cfg.assets_dir / "fm-0036", icon_ids=object_icons.object_ids)
    surface_thumbs = SurfaceThumbs(cfg.assets_dir, cfg.data_dir / "buy_thumbs", icons=object_icons)

    def _rate_limited(retry: int, what: str) -> JSONResponse:
        mins = max(1, (retry + 59) // 60)
        return JSONResponse(
            status_code=429,
            content={"ok": False, "error": f"Too many {what}. Try again in {mins} min."},
            headers={"Retry-After": str(retry)},
        )

    def _update_announcement(acct: dict[str, Any], request: Request) -> dict[str, Any] | None:
        host = strip_host_port(request.headers.get("host", "")) or PUBLIC_SERVER_HOST
        ann = updates.announcement_for(int(acct["account_id"]), setup_url=f"http://{host}/tweak")
        if ann is not None:
            repo = repo_url_for_host(request.headers.get("host", ""), PUBLIC_SERVER_HOST)
            ann["body"] += f" Or add {repo} in Cydia once and get updates there."
            ann["open_url"] = cydia_share_url(repo)
            ann["open_label"] = "Update"
        return ann

    def _keys_for_account(acct: dict[str, Any] | None, *, device_id: str = "", member_id: str = "") -> list[str]:
        keys: list[str] = []
        if device_id.strip():
            keys.append(device_id.strip())
        if member_id.strip():
            keys.append(member_id.strip())
            keys.append(f"member:{member_id.strip()}")
        if acct is not None:
            if acct.get("member_id") is not None:
                keys.append(str(acct["member_id"]))
                keys.append(f"member:{acct['member_id']}")
            if acct.get("account_id") is not None:
                keys.append(f"acct:{acct['account_id']}")
            if acct.get("username"):
                keys.append(str(acct["username"]))
        return keys

    # ------------------------------------------------------------------
    # Private Server Accounts (replaces Apple Game Center via SFPPrivate.dylib)
    # ------------------------------------------------------------------
    @router.post("/private/register", response_model=None)
    async def private_register(body: RegisterRequest, request: Request) -> dict[str, Any] | Response:
        ip = client_ip(request)
        retry = signups.retry_after(ip)
        if retry:
            request.state.capture_note = f"Private REGISTER RATE-LIMITED ip={ip}"
            return _rate_limited(retry, "new accounts from your network")
        try:
            acct = await asyncio.to_thread(
                storage.register_private_account,
                username=body.username,
                password=body.password,
                password_prehash=body.password_prehash,
                display_name=body.display_name,
                starter_points=cfg.playtime_starter_points,
                member_id=body.member_id,
            )
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}
        signups.record(ip)
        request.state.capture_note = (
            f"Private REGISTER user={acct['username']} gc={acct['gc_player_id']} mid={acct['member_id']}"
        )
        logger.info("Private account registered: %s (%s)", acct["username"], acct["gc_player_id"])
        return {
            "ok": True,
            "account": acct,
            "points_per_minute": cfg.playtime_points_per_minute,
        }

    @router.post("/private/login", response_model=None)
    async def private_login(body: LoginRequest, request: Request) -> dict[str, Any] | Response:
        ip = client_ip(request)
        retry = login_failures.retry_after(ip)
        if retry:
            request.state.capture_note = f"Private LOGIN RATE-LIMITED user={body.username} ip={ip}"
            return _rate_limited(retry, "failed sign-ins")
        acct, status = await asyncio.to_thread(
            storage.authenticate_private_account_ex,
            username=body.username,
            password=body.password,
            password_prehash=body.password_prehash,
        )
        if acct is None and status == "needs_password":
            # Account still has a pre-2.6.4 password record: the client sends the
            # password once, the server re-stores it, and later logins are hashed.
            request.state.capture_note = f"Private LOGIN needs one-time upgrade user={body.username}"
            return {"ok": False, "code": "needs_password", "error": "Password upgrade needed."}
        if acct is None:
            login_failures.record(ip)
            request.state.capture_note = f"Private LOGIN FAILED user={body.username}"
            return {"ok": False, "error": "Invalid username or password."}
        request.state.capture_note = (
            f"Private LOGIN user={acct['username']} gc={acct['gc_player_id']} pt={acct['playtime_points']}"
        )
        logger.info("Private login: %s (%s, %d PT)", acct["username"], acct["gc_player_id"], acct["playtime_points"])
        return {
            "ok": True,
            "account": acct,
            "points_per_minute": cfg.playtime_points_per_minute,
        }

    @router.post("/private/password", response_model=None)
    async def private_change_password(
        body: ChangePasswordRequest,
        request: Request,
        authorization: str | None = Header(default=None),
    ) -> dict[str, Any] | Response:
        """Change the signed-in account's password. Signs out its other devices."""
        if not is_secure_request(request):
            return JSONResponse(
                status_code=403,
                content={"ok": False, "error": "https_required", "message": "Changing the password needs HTTPS."},
            )
        acct = storage.get_private_account_by_token(_extract_token(authorization=authorization))
        if acct is None:
            return _unauth_response("Sign in first.")
        key = f"pw:{acct['account_id']}"
        retry = login_failures.retry_after(key)
        if retry:
            return _rate_limited(retry, "wrong passwords")
        updated, status = await asyncio.to_thread(
            storage.change_private_password,
            int(acct["account_id"]),
            current_prehash=body.current_password_prehash,
            new_prehash=body.new_password_prehash,
        )
        request.state.capture_note = f"Private PASSWORD user={acct['username']} {status}"
        if updated is None:
            if status == "invalid":
                login_failures.record(key)
            message = {
                "invalid": "Current password is wrong.",
                "needs_password": "This older account needs its password reset by the server admin once.",
            }.get(status, "The new password was not accepted.")
            return {"ok": False, "error": status, "message": message}
        login_failures.clear(key)
        logger.info("Private password changed: %s", acct["username"])
        return {"ok": True, "account": updated, "message": "Password changed. Other devices were signed out."}

    @router.get("/private/me", response_model=None)
    async def private_me(
        request: Request,
        token: str = "",
        authorization: str | None = Header(default=None),
    ) -> dict[str, Any] | Response:
        tok = _extract_token(query_token=token, authorization=authorization)
        acct = storage.get_private_account_by_token(tok)
        if acct is None:
            return _unauth_response()
        friends = storage.list_private_friends(exclude_account_id=int(acct["account_id"]))
        ann = storage.pop_pending_announcement_for_account(
            int(acct["account_id"]), acct.get("member_id")
        )
        request.state.capture_note = (
            f"Private ME user={acct['username']} pt={acct['playtime_points']} friends={len(friends)}"
            + (f" ann={ann['id']}" if ann else "")
        )
        role = _account_role(acct)
        is_dev = role in ("dev", "admin")
        dev_cmds = bridge.pop_commands_for(_keys_for_account(acct)) if is_dev else []
        active_ev = storage.get_active_community_event()
        pt_mult = get_active_pt_multiplier(storage)
        effective_ppm = max(1, int(round(cfg.playtime_points_per_minute * pt_mult)))
        resp: dict[str, Any] = {
            "ok": True,
            "account": acct,
            "role": role,
            "is_dev": is_dev,
            "is_admin": role == "admin",
            "friends": friends,
            "points_per_minute": effective_ppm,
            "pt_multiplier": pt_mult,
            "active_event": active_ev,
            "world_weather": get_world_weather(storage),
            "daily_bonus": get_daily_status(storage, int(acct["account_id"])),
            "achievements": storage.list_player_achievements(int(acct["account_id"])),
            "dev_commands": dev_cmds,
        }
        if ann is None:
            ann = _update_announcement(acct, request)
        if ann is not None:
            resp["announcement"] = ann
        return bridge.apply_rules("/private/me", resp)

    @router.get("/private/friends")
    async def private_friends(
        request: Request,
        token: str = "",
        authorization: str | None = Header(default=None),
    ) -> dict[str, Any]:
        tok = _extract_token(query_token=token, authorization=authorization)
        acct = storage.get_private_account_by_token(tok)
        if acct is None:
            # Also allow fetching public friend directory cleanly if token omitted
            all_accts = storage.list_private_accounts()
            friends = [
                {
                    "account_id": int(a["account_id"]),
                    "gc_player_id": a["gc_player_id"],
                    "username": a["username"],
                    "display_name": a["display_name"] or a["username"],
                    "member_id": a["member_id"],
                }
                for a in all_accts
            ]
        else:
            friends = storage.list_private_friends(exclude_account_id=int(acct["account_id"]))
        request.state.capture_note = f"Private FRIENDS count={len(friends)}"
        return {"ok": True, "friends": friends}

    # ------------------------------------------------------------------
    # Playtime Heartbeat (awards Playtime Points while playing in town)
    # ------------------------------------------------------------------
    @router.post("/private/heartbeat", response_model=None)
    async def private_heartbeat(
        body: HeartbeatRequest,
        request: Request,
        authorization: str | None = Header(default=None),
    ) -> dict[str, Any] | Response:
        tok = _extract_token(explicit_token=body.token, authorization=authorization)
        acct = storage.get_private_account_by_token(tok)
        if acct is None:
            return _unauth_response()
        pt_mult = get_active_pt_multiplier(storage)
        effective_ppm = max(1, int(round(cfg.playtime_points_per_minute * pt_mult)))
        res = storage.record_playtime_heartbeat(
            int(acct["account_id"]),
            elapsed_seconds=body.elapsed_sec,
            points_per_minute=effective_ppm,
        )
        if res is None:
            return _unauth_response()
        ann = storage.pop_pending_announcement_for_account(
            int(acct["account_id"]), acct.get("member_id")
        )
        request.state.capture_note = (
            f"Playtime HB user={res['username']} +{res['earned_seconds']}s +{res['earned_points']}PT -> {res['playtime_points']}PT"
            + (f" ann={ann['id']}" if ann else "")
        )
        role = _account_role(acct)
        is_dev = role in ("dev", "admin")
        dev_cmds = bridge.pop_commands_for(_keys_for_account(acct)) if is_dev else []
        resp: dict[str, Any] = {
            "ok": True,
            "role": role,
            "is_dev": is_dev,
            "is_admin": role == "admin",
            "playtime_seconds": res["playtime_seconds"],
            "playtime_points": res["playtime_points"],
            "earned_seconds": res["earned_seconds"],
            "earned_points": res["earned_points"],
            "points_per_minute": effective_ppm,
            "pt_multiplier": pt_mult,
            "active_event": storage.get_active_community_event(),
            "world_weather": get_world_weather(storage),
            "daily_bonus": get_daily_status(storage, int(acct["account_id"])),
            "dev_commands": dev_cmds,
        }
        if ann is None:
            ann = _update_announcement(acct, request)
        if ann is not None:
            resp["announcement"] = ann
        return bridge.apply_rules("/private/heartbeat", resp)

    @router.get("/private/world")
    async def private_world_state(
        request: Request,
        device_id: str = "",
        member_id: str = "",
        tweak_ver: str = "",
        model: str = "",
        authorization: str | None = Header(default=None),
    ) -> dict[str, Any]:
        if tweak_ver and authorization:
            world_acct = storage.get_private_account_by_token(_extract_token(authorization=authorization))
            if world_acct is not None:
                updates.note_version(int(world_acct["account_id"]), tweak_ver)
        ww = get_world_weather(storage)
        cmds = bridge.pop_commands_for(_keys_for_account(None, device_id=device_id, member_id=member_id))
        request.state.capture_note = (
            f"Private WORLD enabled={ww['enabled']} weather={ww['weather']} tod={ww['time_of_day']} rev={ww['revision']}"
            + (f" cmds={len(cmds)}" if cmds else "")
        )
        return bridge.apply_rules(
            "/private/world",
            {"ok": True, "world_weather": ww, "dev_commands": cmds},
        )

    @router.post("/private/dev/telemetry", response_model=None)
    async def private_dev_telemetry(
        body: DevTelemetryRequest,
        request: Request,
        authorization: str | None = Header(default=None),
    ) -> dict[str, Any] | Response:
        tok = _extract_token(explicit_token=body.token, authorization=authorization)
        acct = storage.get_private_account_by_token(tok) if tok else None
        if acct is None:
            return _unauth_response("Sign in with a Dev or Admin account to use Dev Lab telemetry.")
        if not _has_min_role(acct, "dev"):
            return _dev_required_response("Dev Lab telemetry requires Developer or Admin role.")
        payload = body.model_dump()
        if acct is not None:
            payload["account_id"] = payload.get("account_id") or int(acct["account_id"])
            payload["member_id"] = payload.get("member_id") or acct.get("member_id")
            payload["username"] = payload.get("username") or str(acct["username"])
        dev_key = (
            body.device_id.strip()
            or (f"member:{payload['member_id']}" if payload.get("member_id") else "")
            or (f"acct:{payload['account_id']}" if payload.get("account_id") else "")
            or (f"{body.model or 'ios'}-{body.username or 'anon'}")
        )
        recorded = bridge.record_telemetry(dev_key, payload)
        cmds = bridge.pop_commands_for(
            _keys_for_account(
                acct,
                device_id=dev_key,
                member_id=str(payload.get("member_id") or ""),
            )
        )
        request.state.capture_note = (
            f"Dev TELEMETRY dev={dev_key} ver={body.tweak_version or '?'} "
            f"vars={len(recorded['engine_vars'])} acts={len(recorded['engine_actions'])} io={len(recorded['recent_io'])}"
        )
        return {"ok": True, "device_key": dev_key, "dev_commands": cmds}

    @router.get("/private/announcements/poll", response_model=None)
    async def private_announcements_poll(
        request: Request,
        token: str = "",
        authorization: str | None = Header(default=None),
    ) -> dict[str, Any] | Response:
        tok = _extract_token(query_token=token, authorization=authorization)
        acct = storage.get_private_account_by_token(tok)
        if acct is None:
            return _unauth_response()
        ann = storage.pop_pending_announcement_for_account(
            int(acct["account_id"]), acct.get("member_id")
        )
        request.state.capture_note = (
            f"Private POLL user={acct['username']}" + (f" ann={ann['id']}" if ann else "")
        )
        return {"ok": True, "announcement": ann, "world_weather": get_world_weather(storage)}

    # ------------------------------------------------------------------
    # Playtime Store (replaces Apple StoreKit SKProductsRequest & SKPaymentQueue)
    # ------------------------------------------------------------------
    @router.get("/private/buy-catalog", response_model=None)
    async def private_buy_catalog(
        request: Request,
        if_none_match: str | None = Header(default=None),
    ) -> Response:
        """Names and base prices for the tweak's native buy catalog (gzip JSON, ETag)."""
        try:
            gz, etag, count = await asyncio.to_thread(buy_catalog.get)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=503, detail="buy catalog unavailable") from exc
        request.state.capture_note = f"Buy catalog items={count}"
        headers = {"ETag": etag, "Cache-Control": "no-cache"}
        if if_none_match and etag in if_none_match:
            return Response(status_code=304, headers=headers)
        headers["Content-Encoding"] = "gzip"
        return Response(content=gz, media_type="application/json", headers=headers)

    @router.get("/private/store-theme")
    async def private_store_theme(request: Request) -> dict[str, Any]:
        """Seasonal look for the native buy catalog, picked in /admin."""
        theme = resolve_store_theme(storage)
        request.state.capture_note = f"Store theme {theme['id']}"
        return theme

    @router.get("/private/buy-thumb/{surface_id}.png", response_model=None)
    async def private_buy_thumb(surface_id: str, request: Request) -> Response:
        """Picture for the native catalog: a surface's texture, or an object's prebuilt icon."""
        try:
            data = await asyncio.to_thread(surface_thumbs.png, surface_id)
        except (FileNotFoundError, ValueError) as exc:
            raise HTTPException(status_code=404, detail="no picture") from exc
        if data is None:
            raise HTTPException(status_code=404, detail="no picture")
        request.state.capture_note = f"Buy thumb {surface_id}"
        return Response(content=data, media_type="image/png", headers={"Cache-Control": "max-age=604800"})

    @router.post("/private/store/catalog")
    async def private_store_catalog(
        body: StoreCatalogRequest,
        request: Request,
        authorization: str | None = Header(default=None),
    ) -> dict[str, Any]:
        tok = _extract_token(explicit_token=body.token, authorization=authorization)
        acct = storage.get_private_account_by_token(tok) if tok else None
        overrides = {
            row["product_id"]: row for row in storage.list_store_price_overrides()
        }

        def _ov_for(pid: str) -> dict[str, Any] | None:
            bare = pid.removeprefix("com.ea.mtx.")
            return (
                overrides.get(pid)
                or overrides.get(f"com.ea.mtx.{bare}")
                or overrides.get(bare)
            )

        products = [
            resolve_product(
                pid.strip(),
                points_per_usd=cfg.playtime_points_per_usd,
                override=_ov_for(pid.strip()),
            )
            for pid in body.product_ids[:2000]
            if pid and pid.strip()
        ]
        request.state.capture_note = f"Playtime Store CATALOG count={len(products)}"
        return bridge.apply_rules(
            "/private/store/catalog",
            {
                "ok": True,
                "currency": "PT",
                "balance": int(acct["playtime_points"]) if acct else 0,
                "points_per_minute": cfg.playtime_points_per_minute,
                "products": products,
            },
        )

    @router.post("/private/store/purchase", response_model=None)
    async def private_store_purchase(
        body: StorePurchaseRequest,
        request: Request,
        authorization: str | None = Header(default=None),
    ) -> dict[str, Any] | Response:
        clean_pid = body.product_id.strip()
        if not clean_pid:
            raise HTTPException(status_code=400, detail="product_id cannot be empty")
        tok = _extract_token(explicit_token=body.token, authorization=authorization)
        acct = storage.get_private_account_by_token(tok)
        if acct is None:
            request.state.capture_note = f"Playtime Store PURCHASE denied (not logged in) {clean_pid}"
            return _unauth_response("Please sign into your Private Server account first.")
        override = storage.lookup_store_override(clean_pid)
        item = resolve_product(
            clean_pid,
            points_per_usd=cfg.playtime_points_per_usd,
            override=override,
        )
        eff_mid = int(acct["member_id"]) if acct.get("member_id") else None
        ok, res = storage.purchase_store_item(
            account_id=int(acct["account_id"]),
            product_id=clean_pid,
            points_cost=int(item["points_cost"]),
            item_title=str(item["title"]),
            member_id=eff_mid,
        )
        if not ok:
            request.state.capture_note = (
                f"Playtime Store INSUFFICIENT user={acct['username']} {clean_pid} "
                f"need={res.get('required')} have={res.get('balance')}"
            )
            return {
                "ok": False,
                **res,
                "title": item["title"],
                "points_per_minute": cfg.playtime_points_per_minute,
            }

        receipt_token = str(res["receipt_token"])
        receipt_b64 = base64.b64encode(receipt_token.encode("utf-8")).decode("ascii")
        request.state.capture_note = (
            f"Playtime Store PURCHASED user={acct['username']} {clean_pid} "
            f"-{res['cost']}PT -> {res['balance']}PT tx={res['tx_id']}"
        )
        logger.info(
            "Playtime Store purchase: user=%s sku=%s cost=%d PT remaining=%d PT tx=%d",
            acct["username"],
            clean_pid,
            res["cost"],
            res["balance"],
            res["tx_id"],
        )
        return {
            "ok": True,
            "tx_id": res["tx_id"],
            "receipt_token": receipt_token,
            "receipt_b64": receipt_b64,
            "product_id": clean_pid,
            "title": item["title"],
            "cost": res["cost"],
            "balance": res["balance"],
        }

    @router.post("/private/redeem-reward", response_model=None)
    async def private_redeem_reward(
        body: RedeemRewardRequest,
        request: Request,
        authorization: str | None = Header(default=None),
    ) -> dict[str, Any] | Response:
        tok = _extract_token(explicit_token=body.token, authorization=authorization)
        acct = storage.get_private_account_by_token(tok)
        if acct is None:
            return _unauth_response("Please sign into your Private Server account first.")
        if not _has_min_role(acct, "dev"):
            return _dev_required_response("Playtime PT gift packs require a Developer or Admin account.")
        clean_key = body.reward_key.strip()
        pack = PLAYTIME_REWARD_PACKS.get(clean_key)
        if pack is None:
            return {
                "ok": False,
                "error": "unknown_reward",
                "message": f"Unknown reward pack '{clean_key}'.",
            }
        mid = acct.get("member_id")
        if not mid or int(mid) <= 0 or int(mid) >= 2147483647:
            return {
                "ok": False,
                "error": "no_linked_member",
                "message": "Your account has no linked town member ID yet.",
            }
        ok, res = storage.redeem_reward_pack(
            account_id=int(acct["account_id"]),
            member_id=int(mid),
            product_id=f"sfp.reward.{clean_key}",
            points_cost=int(pack["cost"]),
            item_title=str(pack["title"]),
            gift_title=str(pack["title"]),
            reward_spec=str(pack["reward_spec"]),
            message=str(pack["message"]),
        )
        if not ok:
            return {
                "ok": False,
                **res,
                "title": pack["title"],
                "points_per_minute": cfg.playtime_points_per_minute,
            }
        request.state.capture_note = (
            f"Playtime REDEEM user={acct['username']} {clean_key} "
            f"-{res['cost']}PT -> {res['balance']}PT gift=#{res['gift_id']} mid={mid}"
        )
        logger.info(
            "Playtime reward redeemed: user=%s pack=%s (-%d PT -> %d PT) queued gift #%d for member=%d",
            acct["username"],
            clean_key,
            res["cost"],
            res["balance"],
            res["gift_id"],
            mid,
        )
        return {
            "ok": True,
            "reward_key": clean_key,
            "title": pack["title"],
            "cost": res["cost"],
            "balance": res["balance"],
            "gift_id": res["gift_id"],
            "member_id": int(mid),
        }

    @router.post("/private/daily-claim", response_model=None)
    async def private_daily_claim(
        body: DailyClaimRequest,
        request: Request,
        authorization: str | None = Header(default=None),
    ) -> dict[str, Any] | Response:
        tok = _extract_token(explicit_token=body.token, authorization=authorization)
        acct = storage.get_private_account_by_token(tok)
        if acct is None:
            return _unauth_response("Please sign into your Private Server account first.")
        ok, res = claim_daily_reward(storage, int(acct["account_id"]))
        if not ok:
            return {"ok": False, **res}
        request.state.capture_note = (
            f"Daily CLAIM user={acct['username']} day={res['streak_day']} "
            f"+{res['points_awarded']}PT -> {res['balance']}PT"
        )
        return res

    @router.post("/private/gifts/send", response_model=None)
    async def private_send_friend_gift(
        body: SendFriendGiftRequest,
        request: Request,
        authorization: str | None = Header(default=None),
    ) -> dict[str, Any] | Response:
        tok = _extract_token(explicit_token=body.token, authorization=authorization)
        acct = storage.get_private_account_by_token(tok)
        if acct is None:
            return _unauth_response("Please sign into your Private Server account first.")
        pack = FRIEND_GIFT_PACKS.get((body.pack_key or "").strip())
        if pack is None:
            return {"ok": False, "error": "unknown_pack", "message": "Unknown friend gift pack."}
        target_mid = body.target_member_id
        if target_mid is None and body.target_username.strip():
            needle = body.target_username.strip().lower()
            for a in storage.list_private_accounts():
                if str(a.get("username") or "").lower() == needle and a.get("member_id"):
                    target_mid = int(a["member_id"])
                    break
        if target_mid is None or int(target_mid) <= 0:
            return {"ok": False, "error": "recipient_not_found", "message": "Recipient town member not found."}
        sender_name = str(acct.get("display_name") or acct.get("username") or "A Neighbor")
        clean_note = (body.note or "").strip()[:120]
        msg = f"From {sender_name}: {clean_note}" if clean_note else f"Gift sent by {sender_name}!"
        ok, res = storage.send_player_gift(
            sender_account_id=int(acct["account_id"]),
            target_member_id=int(target_mid),
            points_cost=int(pack["cost"]),
            reward_spec=str(pack["reward_spec"]),
            gift_title=f"Gift from {sender_name}",
            message=msg,
        )
        if not ok:
            return {"ok": False, **res}
        request.state.capture_note = (
            f"Friend GIFT {acct['username']} -> #{target_mid} ({body.pack_key}) -{res['cost']}PT"
        )
        return {"ok": True, **res}

    # ------------------------------------------------------------------
    # Tweak & Device Setup Portal (/tweak, /install) & Artifact Downloads
    # ------------------------------------------------------------------
    @router.api_route("/tweak", methods=["GET", "HEAD"], response_model=None)
    @router.api_route("/tweak/", methods=["GET", "HEAD"], response_model=None)
    @router.api_route("/install", methods=["GET", "HEAD"], response_model=None)
    async def tweak_setup_page(request: Request, ui: str | None = None) -> Response:
        core_deb_ready = False
        core_deb_kb = 0.0
        for cand in ("sfp-private-core.deb", "sfp-private.deb"):
            try:
                st = (cfg.tweak_dir / cand).stat()
                core_deb_ready = True
                core_deb_kb = round(st.st_size / 1024, 1)
                break
            except OSError:
                pass
        addons_deb_ready = False
        addons_deb_kb = 0.0
        try:
            ast = (cfg.tweak_dir / "sfp-private-addons.deb").stat()
            addons_deb_ready = True
            addons_deb_kb = round(ast.st_size / 1024, 1)
        except OSError:
            pass
        apk_ready = False
        apk_mb = 0.0
        try:
            apk_st = (cfg.data_dir / "android" / "sfp-v119-private.apk").stat()
            apk_ready = True
            apk_mb = round(apk_st.st_size / (1024 * 1024), 1)
        except OSError:
            pass
        host_only = strip_host_port(request.headers.get("host") or "") or "your-server-ip"
        safe_host_html = html.escape(host_only, quote=True)
        repo_url = repo_url_for_host(request.headers.get("host", ""), PUBLIC_SERVER_HOST)
        safe_repo_html = html.escape(repo_url, quote=True)
        cydia_btn = (
            f'<a class="btn primary" href="{html.escape(cydia_share_url(repo_url), quote=True)}">Add to Cydia (auto updates)</a>'
            if core_deb_ready
            else ""
        )
        core_deb_btn = (
            f'<a class="btn primary" href="/tweak/sfp-private-core.deb">1. Install Core (.deb · {core_deb_kb} KB)</a>'
            if core_deb_ready
            else '<div class="warn">Core Tweak .deb not built yet — run <code>bash tweak/build.sh</code> on the server.</div>'
        )
        addons_deb_btn = (
            f'<a class="btn green" href="/tweak/sfp-private-addons.deb">2. Install Addons (.deb · {addons_deb_kb} KB)</a>'
            if addons_deb_ready
            else '<div class="warn">Addons .deb not built yet — run <code>bash tweak/build.sh</code> on the server.</div>'
        )
        legacy_deb_ready = False
        legacy_deb_kb = 0.0
        try:
            lst = (cfg.tweak_dir / "sfp-private-ios5-7-legacy.deb").stat()
            legacy_deb_ready = True
            legacy_deb_kb = round(lst.st_size / 1024, 1)
        except OSError:
            pass
        legacy_deb_btn = (
            f'<a class="btn slate" href="/tweak/sfp-private-ios5-7-legacy.deb">Legacy All-in-One Tweak (.deb · {legacy_deb_kb} KB · iOS 5.1.1–7.1.2)</a>'
            if legacy_deb_ready
            else '<div class="warn">Legacy iOS 5–7 .deb not built yet — run <code>bash tweak/legacy/build_legacy.sh</code>.</div>'
        )
        ipa_ready = False
        ipa_mb = 0.0
        try:
            ipa_st = (cfg.tweak_dir / "sfp-private-5261.ipa").stat()
            ipa_ready = True
            ipa_mb = round(ipa_st.st_size / (1024 * 1024), 1)
        except OSError:
            pass
        lite_ipa_ready = False
        lite_ipa_mb = 0.0
        try:
            lite_st = (cfg.tweak_dir / "sfp-private-5261-lite.ipa").stat()
            lite_ipa_ready = True
            lite_ipa_mb = round(lite_st.st_size / (1024 * 1024), 1)
        except OSError:
            pass
        lite_ipa_btn = (
            f'<a class="btn slate" href="/tweak/sfp-private-5261-lite.ipa">Lite Modded IPA ({lite_ipa_mb} MB · low-memory devices)</a>'
            if lite_ipa_ready
            else ""
        )
        ipa_btn = (
            f'<a class="btn slate" href="/tweak/sfp-private-5261.ipa">Full Modded IPA ({ipa_mb} MB)</a>'
            if ipa_ready
            else ""
        )
        ipa_btns = f"{lite_ipa_btn}\n        {ipa_btn}" if lite_ipa_btn else ipa_btn
        ipa_section_html = (
            '<p style="margin:10px 0 8px;font-size:12px;color:#cbd5e1"><b>Or, instead of the two tweaks:</b> '
            "a modded game with Core + Addons built in (iOS 8.0+, install with AppSync Unified via Filza). "
            "Don't install it together with the tweaks above.</p>\n        "
            + ipa_btns
            if ipa_btns.strip()
            else ""
        )
        if host_only.lower() == PUBLIC_SERVER_HOST:
            own_server_html = (
                '<p>Host one yourself with the free server software on '
                '<a href="https://github.com/KTMGv5/The-Sims-Freeplay-Custom-Server" style="color:#7dd3fc">GitHub</a>, '
                "then set the server URL in the <b>SFP</b> pill to your server's address.</p>"
            )
        else:
            own_server_html = (
                f'<p>Set the server URL in the <b>SFP</b> pill to <code>http://{safe_host_html}</code> (this server). '
                "The tweaks and the APK then talk to it directly.</p>\n      "
                f"<p>The older iOS builds instead need <b>Settings &rarr; Wi-Fi &rarr; (i) &rarr; DNS</b> set to "
                f"<code>{safe_host_html}</code> plus the certificate below (on 2.6.1+ the same DNS setup is used "
                "when the server URL is <code>http://cdn.skum.eamobile.com</code>).</p>\n      "
                '<div class="row">\n'
                '        <a class="btn slate half" href="/profile.mobileconfig">iOS Certificate Profile</a>\n'
                '        <a class="btn slate half r" href="/ca.crt">Raw ca.crt</a>\n'
                "      </div>\n"
                '      <a class="btn slate" href="/vpn">Home VPN Portal</a>'
            )
        admin_dash_btn = (
            ""
            if cfg.admin_auth_enabled
            else '    <a class="btn slate" href="/admin">Open Server Admin Dashboard</a>\n'
        )
        apk_btn = (
            f'<a class="btn green" href="/tweak/sfp-v119-private.apk">Download Android APK ({apk_mb} MB)</a>'
            if apk_ready
            else '<div class="warn">Android APK not placed in <code>data/android/sfp-v119-private.apk</code> yet.</div>'
        )
        page_html = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, maximum-scale=1">
<title>Sims FreePlay v5.26.1 Private Server Setup</title>
{UI_HEAD_BOOTSTRAP_SCRIPT}
<style>
  * {{ box-sizing: border-box; }}
  body {{ margin:0; padding:16px; background:#0f172a; color:#f1f5f9; font-family:-apple-system,Helvetica,Arial,sans-serif; font-size:14px; line-height:1.45; }}
  .card {{ max-width:520px; margin:0 auto; background:#1e293b; border:1px solid #334155; border-radius:14px; padding:18px; }}
  h1 {{ margin:0 0 4px; font-size:20px; color:#38bdf8; text-align:center; }}
  p.sub {{ margin:0 0 14px; font-size:12.5px; color:#94a3b8; text-align:center; }}
  .top-bar {{ overflow:hidden; margin-bottom:12px; text-align:center; }}
  .plat-tabs {{ text-align:center; margin-bottom:14px; border-bottom:1px solid #334155; padding-bottom:10px; }}
  .plat-tab {{ display:inline-block; padding:8px 14px; margin:2px 4px; border-radius:8px; border:1px solid #334155; background:#0f172a; color:#cbd5e1; font-size:13px; font-weight:bold; cursor:pointer; }}
  .plat-tab.active {{ background:#0284c7; border-color:#38bdf8; color:#fff; }}
  .plat-pane {{ display:none; }}
  .plat-pane.active {{ display:block; }}
  .step {{ background:#0f172a; border:1px solid #334155; border-radius:10px; padding:12px 14px; margin-bottom:12px; }}
  .step h2 {{ margin:0 0 6px; font-size:14px; color:#fbbf24; }}
  .step p {{ margin:0 0 10px; font-size:12.5px; color:#cbd5e1; line-height:1.4; }}
  a.btn, button.btn {{ display:block; width:100%; text-align:center; text-decoration:none; padding:11px 14px; border-radius:9px; font-weight:bold; font-size:14px; color:#fff; margin-bottom:8px; border:1px solid #475569; background:#334155; cursor:pointer; }}
  a.primary {{ background:#0284c7; border-color:#38bdf8; }}
  a.green {{ background:#15803d; border-color:#22c55e; }}
  a.slate, button.slate {{ background:#334155; font-size:13px; padding:9px 12px; }}
  .row {{ overflow:hidden; }}
  .half {{ width:48.5% !important; float:left; box-sizing:border-box; }}
  .half.r {{ float:right; }}
  .warn {{ background:#7f1d1d; color:#fecaca; padding:10px; border-radius:8px; font-size:13px; margin-bottom:8px; }}
  code {{ background:#020617; padding:2px 5px; border-radius:4px; font-size:12px; color:#7dd3fc; }}
  .foot {{ text-align:center; font-size:11.5px; color:#64748b; margin-top:12px; }}
  .ui-modern body {{ background: radial-gradient(circle at top center, #0c2340 0%, #090e1a 50%, #050811 100%); }}
  .ui-modern .card {{ background: rgba(30, 41, 59, 0.92); box-shadow: 0 20px 44px rgba(0, 0, 0, 0.45); }}
</style>
</head>
<body>
  <div class="card">
    <h1>Sims FreePlay Private Server</h1>
    <p class="sub">iOS 5.26.1 &amp; Android v119 · Public server <code>{PUBLIC_SERVER_HOST}</code></p>

    <div class="top-bar">
      <button type="button" class="btn slate" id="ui-mode-toggle" onclick="sfpToggleUiMode()" style="display:inline-block;width:auto;padding:5px 12px;font-size:12px;margin:0">Classic UI</button>
    </div>

    <div class="plat-tabs">
      <button type="button" class="plat-tab" id="tab-btn-android" onclick="pickSetupPlat('android')">Android Device</button>
      <button type="button" class="plat-tab" id="tab-btn-ios" onclick="pickSetupPlat('ios')">iPhone / iPad (iOS)</button>
    </div>

    <!-- ANDROID SETUP PANE -->
    <div class="plat-pane" id="setup-android">
      <div class="step">
        <h2>1. Install the APK</h2>
        <p>Ad-free v119 with the Playtime Store. It connects to the public server <code>{PUBLIC_SERVER_URL}</code> by itself: no VPN, DNS change or certificate needed.</p>
        {apk_btn}
      </div>

      <div class="step">
        <h2>2. Sign In</h2>
        <p>Open the game, tap the floating <b>SFP</b> pill and create an account. First launch downloads the updates, which can take 10+ minutes; keep the game open on Wi-Fi.</p>
      </div>
    </div>

    <!-- iOS SETUP PANE -->
    <div class="plat-pane" id="setup-ios">
      <div class="step">
        <h2>1. Install the Tweaks (iOS 8.0+, Jailbroken)</h2>
        <p>Tap each one in Safari &rarr; <b>Open in Filza</b> (or <b>iFile</b>) &rarr; <b>Install</b>, Core first. They connect to the public server <code>{PUBLIC_SERVER_URL}</code> by themselves: no DNS change or certificate needed.</p>
        {cydia_btn}
        <p style="font-size:11.5px;color:#94a3b8;margin:0 0 8px">Easiest: add the repo <code>{safe_repo_html}</code> in Cydia and install <b>Sims FreePlay Private Core</b> and <b>Addons</b>. New versions then show up under Cydia's <b>Changes</b> tab, or tap <b>Update via Cydia</b> in the SFP pill. Or install the files by hand:</p>
        {core_deb_btn}
        {addons_deb_btn}
        <p style="font-size:11.5px;color:#94a3b8;margin:0"><b>Core:</b> accounts, cloud saves, neighbors, Playtime Store. <b>Addons:</b> train station &amp; park crash fixes, server weather (also on the town map).</p>
        <p style="font-size:11.5px;color:#94a3b8;margin:6px 0 0"><b>Privacy:</b> crash and lag reports are off unless you agree in game. If you do, they are linked to your account, kept up to 30 days and used only to fix bugs. Turning them off in SFP &gt; Account deletes what was sent. Passwords are never sent; the game sends a hash instead.</p>
        {ipa_section_html}
      </div>

      <div class="step">
        <h2>2. Sign In</h2>
        <p>Launch the game, tap the floating <b>SFP</b> pill &rarr; <b>Account</b> &rarr; <b>Log In / Switch</b> and create an account. Leave the server URL empty for the public server. First launch downloads the updates, which can take 10+ minutes; keep the game open on Wi-Fi.</p>
      </div>

      <div class="step">
        <h2>Older Devices (iOS 5.1.1 – 7.1.2)</h2>
        <p>The legacy tweak only supports the home-server setup below (DNS + certificate), not the public server.</p>
        {legacy_deb_btn}
      </div>
    </div>

    <div class="step">
      <h2>Your Own Server</h2>
      {own_server_html}
    </div>

{admin_dash_btn}    <a class="btn primary" href="/community">Open Community Hub &amp; Leaderboards</a>
    <div class="foot">Playtime rate: +{cfg.playtime_points_per_minute} PT/min · Starter: {cfg.playtime_starter_points} PT</div>
  </div>
<script>
function pickSetupPlat(p) {{
  var isAnd = (p === "android");
  document.getElementById("tab-btn-android").className = "plat-tab" + (isAnd ? " active" : "");
  document.getElementById("tab-btn-ios").className = "plat-tab" + (isAnd ? "" : " active");
  document.getElementById("setup-android").className = "plat-pane" + (isAnd ? " active" : "");
  document.getElementById("setup-ios").className = "plat-pane" + (isAnd ? "" : " active");
}}
(function() {{
  if (window.sfpSyncUiToggleButton) window.sfpSyncUiToggleButton();
  var plat = document.documentElement.getAttribute("data-platform") || "desktop";
  var h = (window.location.hash || "").toLowerCase();
  pickSetupPlat((plat === "android" || h === "#android") ? "android" : "ios");
}})();
</script>
</body>
</html>"""
        ua = request.headers.get("user-agent", "")
        rendered = apply_ui_classes(page_html, ua, ui)
        if request.method == "HEAD":
            return Response(
                status_code=200,
                content=b"",
                media_type="text/html",
                headers={"Content-Length": str(len(rendered.encode("utf-8")))},
            )
        return HTMLResponse(content=rendered)

    @router.get("/private/plugins")
    async def list_private_plugins(
        platform: str = "ios",
        token: str | None = None,
        authorization: str | None = Header(default=None),
    ) -> dict[str, Any]:
        tok = _extract_token(explicit_token=token, authorization=authorization)
        acct = storage.get_private_account_by_token(tok) if tok else None
        role = _account_role(acct)
        plat = (platform or "ios").strip().lower()
        rows = storage.list_plugins(platform=plat or None, enabled_only=True)
        out: list[dict[str, Any]] = []
        for p in rows:
            req_role = str(p.get("required_role") or "player")
            fname = str(p.get("filename") or "")
            dl_url = f"/tweak/{fname}" if fname == "sfp-private-addons.deb" else (f"/tweak/plugins/{fname}" if fname else "")
            out.append(
                {
                    "plugin_id": p["plugin_id"],
                    "name": p["name"],
                    "version": p["version"],
                    "platform": p["platform"],
                    "filename": fname,
                    "required_role": req_role,
                    "allowed": _has_min_role(acct, req_role),
                    "description": p.get("description") or "",
                    "sha256": p.get("sha256") or "",
                    "size_bytes": int(p.get("size_bytes") or 0),
                    "download_url": dl_url,
                }
            )
        return {"ok": True, "role": role, "plugins": out}

    # ------------------------------------------------------------------
    # Community Hub (/community), Events, Achievements & Architect Showcase
    # ------------------------------------------------------------------
    @router.api_route("/community", methods=["GET", "HEAD"], response_model=None)
    async def community_hub_page(request: Request) -> Response:
        html_str = render_community_hub_html(auth_enabled=cfg.admin_auth_enabled)
        if request.method == "HEAD":
            return Response(
                status_code=200,
                content=b"",
                media_type="text/html",
                headers={"Content-Length": str(len(html_str.encode("utf-8")))},
            )
        return HTMLResponse(content=html_str)

    @router.get("/private/community/overview")
    async def private_community_overview() -> dict[str, Any]:
        active_ev = storage.get_active_community_event()
        now = time.time() if "time" in globals() else __import__("time").time()
        all_evs = storage.list_community_events(limit=20)
        upcoming = [e for e in all_evs if not e.get("active") and float(e.get("ends_at") or 0) > now]
        return {
            "ok": True,
            "active_event": active_ev,
            "upcoming_events": upcoming,
            "pt_multiplier": get_active_pt_multiplier(storage),
            "town_leaderboard": storage.list_leaderboard_enriched(limit=20),
            "playtime_leaderboard": storage.list_playtime_leaderboard(limit=20),
            "architect_homes": storage.list_architect_submissions(
                statuses=("approved", "featured"), limit=30
            ),
        }

    @router.get("/private/achievements", response_model=None)
    async def private_achievements(
        token: str = "",
        authorization: str | None = Header(default=None),
    ) -> dict[str, Any] | Response:
        tok = _extract_token(query_token=token, authorization=authorization)
        acct = storage.get_private_account_by_token(tok)
        if acct is None:
            return _unauth_response()
        ev_res = evaluate_achievements(storage, int(acct["account_id"]))
        fresh_acct = storage.get_private_account_by_token(tok) or acct
        return {
            "ok": True,
            "account": fresh_acct,
            **ev_res,
        }

    @router.post("/private/achievements/title", response_model=None)
    async def private_equip_title(
        body: EquipTitleRequest,
        authorization: str | None = Header(default=None),
    ) -> dict[str, Any] | Response:
        tok = _extract_token(explicit_token=body.token, authorization=authorization)
        acct = storage.get_private_account_by_token(tok)
        if acct is None:
            return _unauth_response()
        ev_res = evaluate_achievements(storage, int(acct["account_id"]))
        desired = (body.title or "").strip()
        if desired and desired not in ev_res["unlocked_titles"]:
            raise HTTPException(
                status_code=400,
                detail=f"Title '{desired}' is not unlocked yet.",
            )
        updated = storage.set_account_active_title(int(acct["account_id"]), desired)
        return {"ok": True, "account": updated}

    @router.post("/private/architect/submit", response_model=None)
    async def private_architect_submit(
        body: ArchitectSubmitRequest,
        request: Request,
        authorization: str | None = Header(default=None),
    ) -> dict[str, Any] | Response:
        tok = _extract_token(explicit_token=body.token, authorization=authorization)
        acct = storage.get_private_account_by_token(tok)
        if acct is None:
            return _unauth_response()
        try:
            sub = storage.create_architect_submission(
                account_id=int(acct["account_id"]),
                member_id=acct.get("member_id"),
                builder_name=str(acct.get("display_name") or acct.get("username") or "Builder"),
                lot_name=body.lot_name,
                description=body.description,
                style_tag=body.style_tag,
                save_slot_key=body.save_slot_key,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        request.state.capture_note = f"Architect SUBMIT user={acct['username']} lot={sub['lot_name']}"
        return {"ok": True, "submission": sub}

    @router.post("/private/architect/{submission_id}/vote", response_model=None)
    async def private_architect_vote(
        submission_id: int,
        body: ArchitectVoteRequest,
        authorization: str | None = Header(default=None),
    ) -> dict[str, Any] | Response:
        tok = _extract_token(explicit_token=body.token, authorization=authorization)
        acct = storage.get_private_account_by_token(tok)
        if acct is None:
            return _unauth_response()
        added, total_votes = storage.vote_architect_submission(submission_id, int(acct["account_id"]))
        if total_votes is None:
            raise HTTPException(status_code=404, detail="Showcase lot not found or not yet approved")
        return {"ok": True, "added": added, "votes": total_votes}

    @router.get("/private/v119/exports")
    async def get_v119_exports() -> dict[str, Any]:
        return load_v119_export_catalog(cfg.assets_dir / "fm-0036")

    # ------------------------------------------------------------------
    # Android client updates: data/android/sfp-client.dex (tools/build_android_client.py)
    # ------------------------------------------------------------------
    android_client_dex = cfg.data_dir / "android" / "sfp-client.dex"
    _android_client_cache: dict[str, Any] = {}

    def _android_client_info() -> dict[str, Any] | None:
        try:
            st = android_client_dex.stat()
            meta = json.loads(android_client_dex.with_suffix(".json").read_text(encoding="utf-8"))
            build = int(meta.get("build") or 0)
        except (OSError, ValueError, TypeError, AttributeError):
            return None
        key = (st.st_mtime_ns, st.st_size, build)
        if _android_client_cache.get("key") != key:
            sha = hashlib.sha256(android_client_dex.read_bytes()).hexdigest()
            _android_client_cache.update(
                key=key,
                info={
                    "build": build,
                    "build_label": str(meta.get("build_label") or ""),
                    "sha256": sha,
                    "size": st.st_size,
                    "url": "/private/android/client.dex",
                },
            )
        return dict(_android_client_cache["info"])

    @router.get("/private/android/client")
    async def android_client_manifest() -> dict[str, Any]:
        info = await asyncio.to_thread(_android_client_info)
        if info is None:
            return {"ok": False, "error": "No Android client build on this server."}
        return {"ok": True, **info}

    @router.api_route("/private/android/client.dex", methods=["GET", "HEAD"], response_model=None)
    async def android_client_dex_download() -> Response:
        if not android_client_dex.is_file():
            raise HTTPException(status_code=404, detail="No Android client build on this server.")
        return FileResponse(
            path=android_client_dex,
            media_type="application/octet-stream",
            headers={"Cache-Control": "no-cache, max-age=0"},
        )

    # ------------------------------------------------------------------
    # Cydia repo (/repo/): Core, Addons and Legacy debs from data/tweak
    # ------------------------------------------------------------------
    _REPO_NO_CACHE = {"Cache-Control": "no-cache, max-age=0"}

    # /cydia is a second address for people who guess it; /repo/ is the one we hand out.
    @router.api_route("/cydia", methods=["GET", "HEAD"], response_model=None)
    @router.api_route("/repo", methods=["GET", "HEAD"], response_model=None)
    async def cydia_repo_index(request: Request) -> Response:
        repo_url = repo_url_for_host(request.headers.get("host", ""), PUBLIC_SERVER_HOST)
        share = html.escape(cydia_share_url(repo_url), quote=True)
        body = (
            '<!DOCTYPE html><html><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width, initial-scale=1">'
            "<title>SFP Cydia Repo</title></head>"
            '<body style="font-family:-apple-system,Helvetica,sans-serif;background:#0f172a;color:#e2e8f0;padding:18px">'
            "<h2>SFP Custom Server Repo</h2>"
            f"<p>Add this source in Cydia: <code>{html.escape(repo_url)}</code></p>"
            f'<p><a style="color:#7dd3fc" href="{share}">Open in Cydia</a></p>'
            "</body></html>"
        )
        return HTMLResponse(body, headers=_REPO_NO_CACHE)

    @router.api_route("/cydia/{repo_path:path}", methods=["GET", "HEAD"], response_model=None)
    @router.api_route("/repo/{repo_path:path}", methods=["GET", "HEAD"], response_model=None)
    async def cydia_repo_file(request: Request, repo_path: str) -> Response:
        # APT asks for ./Release and ./Packages.bz2 on a flat repo; drop the "." segments.
        parts = [p for p in repo_path.split("/") if p not in ("", ".")]
        if any(p == ".." for p in parts):
            raise HTTPException(status_code=404, detail="Not found")
        rel = "/".join(parts)
        if rel == "":
            return await cydia_repo_index(request)
        if rel == "Release":
            return Response(cydia.release(), media_type="text/plain", headers=_REPO_NO_CACHE)
        if rel == "Packages":
            return Response(cydia.packages(), media_type="text/plain", headers=_REPO_NO_CACHE)
        if rel == "Packages.gz":
            return Response(cydia.packages_gz(), media_type="application/gzip", headers=_REPO_NO_CACHE)
        if rel == "Packages.bz2":
            return Response(cydia.packages_bz2(), media_type="application/x-bzip2", headers=_REPO_NO_CACHE)
        if rel == "CydiaIcon.png":
            return FileResponse(REPO_ICON, media_type="image/png", headers={"Cache-Control": "public, max-age=3600"})
        if len(parts) == 2 and parts[0] == "debs":
            target = cydia.deb_path(parts[1])
            if target is not None:
                return FileResponse(
                    path=target,
                    filename=parts[1],
                    media_type="application/vnd.debian.binary-package",
                    headers=_REPO_NO_CACHE,
                )
        raise HTTPException(status_code=404, detail="Not found")

    _PLUGIN_FILE_RE = re.compile(r"^[a-zA-Z0-9._-]+\.(deb|dylib|plist)$")

    @router.api_route("/tweak/plugins/{filename}", methods=["GET", "HEAD"])
    async def download_plugin_artifact(filename: str) -> Response:
        if not _PLUGIN_FILE_RE.match(filename) or ".." in filename:
            raise HTTPException(status_code=404, detail="Unknown plugin file")
        registered = {str(p.get("filename") or ""): p for p in storage.list_plugins()}
        reg_entry = registered.get(filename)
        if reg_entry is not None and not reg_entry.get("enabled", True):
            raise HTTPException(status_code=404, detail="Plugin is disabled")
        target = cfg.plugins_dir / filename
        if not target.is_file():
            raise HTTPException(status_code=404, detail=f"Plugin artifact {filename} not found")
        if filename.endswith(".deb"):
            media = "application/vnd.debian.binary-package"
        elif filename.endswith(".plist"):
            media = "application/xml"
        else:
            media = "application/octet-stream"
        return FileResponse(path=target, filename=filename, media_type=media)

    @router.api_route("/tweak/{filename}", methods=["GET", "HEAD"])
    async def download_tweak_artifact(filename: str) -> Response:
        allowed = {
            "sfp-private.deb": "application/vnd.debian.binary-package",
            "sfp-private-core.deb": "application/vnd.debian.binary-package",
            "sfp-private-addons.deb": "application/vnd.debian.binary-package",
            "sfp-private-ios5-7-legacy.deb": "application/vnd.debian.binary-package",
            "SFPPrivate.dylib": "application/octet-stream",
            "SFPPrivate.plist": "application/xml",
            "SFPPrivateCore.dylib": "application/octet-stream",
            "SFPPrivateCore.plist": "application/xml",
            "SFPPrivateAddons.dylib": "application/octet-stream",
            "SFPPrivateAddons.plist": "application/xml",
            "SFPPrivateLegacy.dylib": "application/octet-stream",
            "SFPPrivateLegacy.plist": "application/xml",
            "sfp-private-5261.ipa": "application/octet-stream",
            "sfp-private-5261-lite.ipa": "application/octet-stream",
            "sfp-v119-private.apk": "application/vnd.android.package-archive",
        }
        if filename not in allowed:
            raise HTTPException(status_code=404, detail="Unknown tweak file")
        target = (
            (cfg.data_dir / "android" / filename)
            if filename.endswith(".apk")
            else (cfg.tweak_dir / filename)
        )
        if not target.is_file():
            detail = (
                f"{filename} is not placed in data/android/ yet."
                if filename.endswith(".apk")
                else f"{filename} has not been built yet. Run tweak/build.sh first."
            )
            raise HTTPException(status_code=404, detail=detail)
        return FileResponse(path=target, filename=filename, media_type=allowed[filename])

    @router.post("/private/crash-report")
    async def private_crash_report(
        body: CrashReportRequest,
        request: Request,
        authorization: str | None = Header(default=None),
    ) -> dict[str, Any]:
        if cfg.diagnostics_require_consent and not body.consent:
            # Sent by a build that never asked the player: not stored. "ok" so old
            # clients delete their local copy instead of retrying forever.
            request.state.capture_note = "Crash report discarded (no consent)"
            return {"ok": True, "duplicate": False, "discarded": "no_consent"}
        report_text = body.report.strip()
        if not report_text:
            raise HTTPException(status_code=400, detail="report cannot be empty")
        if len(report_text) > 1_048_576:
            report_text = report_text[:1_048_576] + "\n[truncated]\n"

        tok = _extract_token(explicit_token=body.token, authorization=authorization)
        acct = storage.get_private_account_by_token(tok) if tok else None
        username = str(acct["username"]) if acct else "anonymous"
        member_id = str(acct.get("member_id") or "") if acct else ""

        report_hash = hashlib.sha256(report_text.encode("utf-8", errors="replace")).hexdigest()[:12]

        def _sanitize_slug(raw: str, default: str) -> str:
            cleaned = re.sub(r"[^a-zA-Z0-9._-]+", "_", raw).strip("_")[:32]
            return cleaned or default

        def _clean_header_val(raw: str | None, default: str = "") -> str:
            val = re.sub(r"[\r\n\x00]+", " ", (raw or "").strip())[:128]
            return val or default

        safe_device = _sanitize_slug(body.device_model, "unknown")
        safe_source = _sanitize_slug(body.source, "signal")
        now_utc = datetime.now(timezone.utc)
        ts_utc = now_utc.strftime("%Y%m%d_%H%M%S")
        fname = f"{ts_utc}_{safe_device}_{safe_source}_{report_hash}.txt"
        dest_path = cfg.crashes_dir / fname

        header_lines = [
            f"Received-At: {now_utc.isoformat()}",
            f"Device: {_clean_header_val(body.device_model, 'unknown')}",
            f"iOS: {_clean_header_val(body.ios_version)}",
            f"Tweak: {_clean_header_val(body.tweak_version)}",
            f"App: {_clean_header_val(body.app_version)}",
            f"Source: {_clean_header_val(body.source, 'signal')}",
            f"Signal: {_clean_header_val(body.signal)}",
            f"Original-Filename: {_clean_header_val(body.filename)}",
            f"User: {_clean_header_val(username, 'anonymous')}",
            f"Member-ID: {_clean_header_val(member_id)}",
            f"Crashed-At: {_clean_header_val(body.crashed_at)}",
            f"SHA256: {report_hash}",
            "",
            "--- REPORT ---",
            report_text,
            "",
        ]
        payload_bytes = "\n".join(header_lines).encode("utf-8", errors="replace")

        def _write_atomic() -> tuple[bool, str, int]:
            with _CRASH_WRITE_LOCK:
                cfg.crashes_dir.mkdir(parents=True, exist_ok=True)
                existing = list(cfg.crashes_dir.glob(f"*_{report_hash}.txt"))
                if existing:
                    return True, existing[0].name, existing[0].stat().st_size
                tmp_path = cfg.crashes_dir / f".{fname}.{os.getpid()}.{secrets.token_hex(4)}.tmp"
                try:
                    tmp_path.write_bytes(payload_bytes)
                    os.replace(tmp_path, dest_path)
                except Exception:
                    try:
                        tmp_path.unlink(missing_ok=True)
                    except OSError:
                        pass
                    raise
                all_crashes = sorted(
                    (p for p in cfg.crashes_dir.iterdir() if p.is_file() and p.suffix in (".txt", ".ips", ".crash", ".log")),
                    key=lambda p: p.stat().st_mtime,
                )
                while len(all_crashes) > _MAX_CRASH_FILES:
                    oldest = all_crashes.pop(0)
                    try:
                        oldest.unlink(missing_ok=True)
                    except OSError:
                        pass
                return False, fname, len(payload_bytes)

        is_dup, saved_name, size_bytes = await asyncio.to_thread(_write_atomic)
        await asyncio.to_thread(
            prune_old_reports, cfg.crashes_dir, cfg.perf_logs_dir, days=cfg.diagnostics_retention_days
        )
        if is_dup:
            return {"ok": True, "duplicate": True, "id": saved_name}
        request.state.capture_note = f"Crash report saved: {saved_name}"
        logger.warning(
            "Crash report saved: id=%s device=%s ios=%s source=%s signal=%s bytes=%d",
            saved_name,
            safe_device,
            _clean_header_val(body.ios_version, "?"),
            safe_source,
            _clean_header_val(body.signal, "-"),
            size_bytes,
        )
        return {"ok": True, "duplicate": False, "id": saved_name, "size_bytes": size_bytes}

    @router.post("/private/diagnostics/consent", response_model=None)
    async def private_diagnostics_consent(
        body: DiagnosticsConsentRequest,
        request: Request,
        authorization: str | None = Header(default=None),
    ) -> dict[str, Any] | Response:
        """Record the player's choice; turning diagnostics off deletes their stored reports."""
        tok = _extract_token(explicit_token=body.token, authorization=authorization)
        acct = storage.get_private_account_by_token(tok)
        if acct is None:
            return _unauth_response()
        import json as _json

        record = {
            "enabled": bool(body.enabled),
            "at": int(time.time()),
            "tweak_version": (body.tweak_version or "")[:32],
        }
        storage.set_kv(f"diagnostics_consent:{int(acct['account_id'])}", _json.dumps(record))
        removed = {"crash_reports": 0, "perf_logs": 0}
        if not body.enabled:
            removed = await asyncio.to_thread(
                delete_reports_for_user, cfg.crashes_dir, cfg.perf_logs_dir, str(acct["username"])
            )
        request.state.capture_note = (
            f"Diagnostics consent user={acct['username']} enabled={record['enabled']}"
            + (f" deleted={removed['crash_reports']}c/{removed['perf_logs']}p" if not body.enabled else "")
        )
        return {"ok": True, "enabled": record["enabled"], "deleted": removed}

    @router.post("/private/perf-log")
    async def private_perf_log(
        body: PerfLogRequest,
        request: Request,
        authorization: str | None = Header(default=None),
    ) -> dict[str, Any]:
        if cfg.diagnostics_require_consent and not body.consent:
            request.state.capture_note = "Perf log discarded (no consent)"
            return {"ok": True, "discarded": "no_consent"}
        payload = body.model_dump()
        tok = _extract_token(explicit_token=body.token, authorization=authorization)
        acct = storage.get_private_account_by_token(tok) if tok else None
        username = str(acct["username"]) if acct else "anonymous"
        member_id = str(acct.get("member_id") or "") if acct else ""
        payload.pop("token", None)
        await asyncio.to_thread(
            prune_old_reports, cfg.crashes_dir, cfg.perf_logs_dir, days=cfg.diagnostics_retention_days
        )

        record = await asyncio.to_thread(
            save_perf_log,
            cfg.perf_logs_dir,
            payload,
            username=username,
            member_id=member_id,
        )
        diag = record.get("diagnosis") or {}
        frames = record.get("frames") or {}
        request.state.capture_note = (
            f"Perf log saved: {record['id']} "
            f"[{diag.get('severity', '?')}/{diag.get('primary_bottleneck', '?')} "
            f"fps={frames.get('avg_fps', 0)}]"
        )
        logger.info(
            "Perf log %s: dev=%s user=%s fps=%s p95=%sms bot=%s",
            record["id"],
            record.get("device_model") or "?",
            username,
            frames.get("avg_fps", 0),
            frames.get("p95_ms", 0),
            diag.get("primary_bottleneck", "?"),
        )
        return {"ok": True, "id": record["id"], "diagnosis": diag}

    return router
