"""Admin controls for the in-game panel (`/private/admin/*`).

The web admin (`/admin`) only answers on the LAN and VPN. These routes are public, so they are a
small set that can't touch passwords, roles, saves or server files, and every request needs:
  * the session token of an account whose role is `admin`, in the Authorization header, and
  * HTTPS, unless the client is on the LAN/VPN (the token must not cross the internet in clear).
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Callable

from fastapi import APIRouter, Header, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from sfp_server.cdn.game_tweaks import (
    VALID_TIME_OF_DAY_MODES,
    VALID_WEATHER_MODES,
    get_world_weather,
    rebuild_android_v119_weather_datapush,
    set_world_weather,
)
from sfp_server.community import EVENT_TEMPLATES, activate_event, end_event
from sfp_server.config import ServerSettings
from sfp_server.private.guard import client_ip
from sfp_server.scheduler import advance_weather_schedule, get_weather_schedule, set_weather_schedule
from sfp_server.storage import ServerStorage
from sfp_server.vpn.routes import is_local_or_vpn_client

logger = logging.getLogger("sfp.private.admin")

_ONLINE_WINDOW_SEC = 180.0


class IngameWeatherRequest(BaseModel):
    enabled: bool = True
    weather: str = "auto"
    time_of_day: str = "auto"


class IngameRotateRequest(BaseModel):
    enabled: bool | None = None
    interval_minutes: int | None = Field(default=None, ge=1, le=1440)
    skip: bool = False


class IngameEventRequest(BaseModel):
    template: str = ""
    duration_hours: float | None = Field(default=None, ge=0.5, le=336)
    end: bool = False


class IngameAnnounceRequest(BaseModel):
    title: str = Field(default="Server Announcement", max_length=80)
    body: str = Field(min_length=1, max_length=500)


class IngameGiftRequest(BaseModel):
    account_id: int | None = None  # None: every registered town
    simoleons: int = Field(default=0, ge=0, le=10_000_000)
    lifepoints: int = Field(default=0, ge=0, le=10_000)
    socialpoints: int = Field(default=0, ge=0, le=10_000)
    message: str = Field(default="Enjoy your rewards!", max_length=200)


class IngamePointsRequest(BaseModel):
    account_id: int
    delta: int = Field(ge=-100_000, le=100_000)


def _pretty(weather: str, time_of_day: str) -> str:
    w = {"snow_xmas": "Xmas snow", "auto": "automatic weather"}.get(weather, weather)
    return f"{w}, " + {"daynight": "day and night", "auto": "automatic time"}.get(time_of_day, time_of_day)


def _err(status: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(status_code=status, content={"ok": False, "error": code, "message": message})


def is_secure_request(request: Request) -> bool:
    """Did the player's own connection use HTTPS (or stay on the LAN/VPN)?

    This keeps clients from sending credentials in the clear; it grants nothing by itself.
    """
    if is_local_or_vpn_client(client_ip(request)):
        return True
    proto = request.headers.get("x-forwarded-proto", "").split(",")[0].strip().lower()
    if proto == "https" or request.url.scheme == "https":
        return True
    # Cloudflare tunnel -> nginx is plain http, so nginx reports "http"; Cloudflare's header has the player's scheme
    return '"scheme":"https"' in request.headers.get("cf-visitor", "").replace(" ", "").lower()


def create_ingame_admin_router(
    cfg: ServerSettings,
    storage: ServerStorage,
    extract_token: Callable[..., str],
) -> APIRouter:
    router = APIRouter(prefix="/private/admin", tags=["private-admin"])

    def _admin(request: Request, authorization: str | None) -> dict[str, Any] | JSONResponse:
        if not is_secure_request(request):
            return _err(403, "https_required", "Admin controls need an HTTPS connection.")
        acct = storage.get_private_account_by_token(extract_token(authorization=authorization))
        if acct is None:
            return _err(401, "not_authenticated", "Sign in first.")
        if str(acct.get("role") or "") != "admin":
            return _err(403, "admin_role_required", "This account is not a server admin.")
        return acct

    def _log(request: Request, acct: dict[str, Any], what: str) -> None:
        request.state.capture_note = f"In-game ADMIN user={acct['username']} {what}"
        logger.info("In-game admin %s: %s", acct["username"], what)

    def _state() -> dict[str, Any]:
        now = time.time()
        sched = get_weather_schedule(storage)
        players = [
            {
                "account_id": int(a["account_id"]),
                "username": a["username"],
                "display_name": a.get("display_name") or a["username"],
                "playtime_points": int(a.get("playtime_points") or 0),
                "role": a["role"],
                "has_town": bool(a.get("member_id")),
                "online": now - float(a.get("last_heartbeat_at") or 0) < _ONLINE_WINDOW_SEC,
            }
            for a in storage.list_private_accounts()
        ]
        players.sort(key=lambda p: (not p["online"], p["username"].lower()))
        return {
            "ok": True,
            "world_weather": get_world_weather(storage),
            "weather_modes": list(VALID_WEATHER_MODES),
            "time_modes": list(VALID_TIME_OF_DAY_MODES),
            "rotate": {
                "enabled": bool(sched["enabled"]) and sched["mode"] != "manual",
                "interval_minutes": sched["interval_minutes"],
            },
            "active_event": storage.get_active_community_event(),
            "event_templates": [
                {
                    "id": k,
                    "title": v["title"],
                    "pt_multiplier": v["pt_multiplier"],
                    "hours": v["default_duration_hours"],
                }
                for k, v in EVENT_TEMPLATES.items()
            ],
            "players": players,
            "online": sum(1 for p in players if p["online"]),
        }

    @router.get("/state", response_model=None)
    async def admin_state(
        request: Request, authorization: str | None = Header(default=None)
    ) -> dict[str, Any] | Response:
        acct = _admin(request, authorization)
        return acct if isinstance(acct, JSONResponse) else _state()

    @router.post("/weather", response_model=None)
    async def admin_weather(
        body: IngameWeatherRequest, request: Request, authorization: str | None = Header(default=None)
    ) -> dict[str, Any] | Response:
        acct = _admin(request, authorization)
        if isinstance(acct, JSONResponse):
            return acct
        try:
            state = set_world_weather(storage, body.model_dump())
        except ValueError as exc:
            return _err(400, "bad_weather", str(exc))
        # Otherwise the next rotation would replace the choice
        set_weather_schedule(storage, {"enabled": False})
        await asyncio.to_thread(
            rebuild_android_v119_weather_datapush, cfg.assets_dir, cfg.data_dir / "base_sbins", state
        )
        _log(request, acct, f"weather enabled={state['enabled']} {state['weather']}/{state['time_of_day']}")
        msg = "Weather set: " + _pretty(state["weather"], state["time_of_day"]) if state["enabled"] else "Server weather off"
        return {**_state(), "message": msg}

    @router.post("/rotate", response_model=None)
    async def admin_rotate(
        body: IngameRotateRequest, request: Request, authorization: str | None = Header(default=None)
    ) -> dict[str, Any] | Response:
        acct = _admin(request, authorization)
        if isinstance(acct, JSONResponse):
            return acct
        updates: dict[str, Any] = {}
        if body.enabled is not None:
            updates["enabled"] = body.enabled
            if body.enabled and get_weather_schedule(storage)["mode"] == "manual":
                updates["mode"] = "cycle"
        if body.interval_minutes is not None:
            updates["interval_minutes"] = body.interval_minutes
        if updates:
            set_weather_schedule(storage, updates)
        if body.skip:
            await asyncio.to_thread(advance_weather_schedule, storage, cfg, force=True)
        _log(request, acct, f"weather rotation {updates or ''} skip={body.skip}")
        st = _state()
        ww = st["world_weather"]
        msg = "Now " + _pretty(ww["weather"], ww["time_of_day"]) if body.skip else (
            f"Auto-rotate on, every {st['rotate']['interval_minutes']} min" if st["rotate"]["enabled"] else "Auto-rotate off"
        )
        return {**st, "message": msg}

    @router.post("/event", response_model=None)
    async def admin_event(
        body: IngameEventRequest, request: Request, authorization: str | None = Header(default=None)
    ) -> dict[str, Any] | Response:
        acct = _admin(request, authorization)
        if isinstance(acct, JSONResponse):
            return acct
        if body.end:
            cur = storage.get_active_community_event()
            if cur is None:
                return _err(409, "no_event", "No event is running.")
            await asyncio.to_thread(end_event, storage, cfg, int(cur["id"]))
            _log(request, acct, f"ended event {cur['slug']}")
            return {**_state(), "message": f"Ended {cur['title']}"}
        key = body.template.strip().lower()
        tpl = EVENT_TEMPLATES.get(key)
        if tpl is None:
            return _err(400, "unknown_event", "Unknown event.")
        now = time.time()
        hours = body.duration_hours or float(tpl["default_duration_hours"])
        ev = storage.create_community_event(
            slug=f"{key}-{int(now)}",
            title=tpl["title"],
            description=tpl["description"],
            weather=tpl["weather"],
            time_of_day=tpl["time_of_day"],
            tweak_preset=tpl["tweak_preset"],
            pt_multiplier=tpl["pt_multiplier"],
            announcement=tpl["announcement"],
            starts_at=now,
            ends_at=now + hours * 3600.0,
            active=False,
        )
        await asyncio.to_thread(activate_event, storage, cfg, int(ev["id"]))
        _log(request, acct, f"started event {key} for {hours:g}h")
        return {**_state(), "message": f"{tpl['title']} is live"}

    @router.post("/announce", response_model=None)
    async def admin_announce(
        body: IngameAnnounceRequest, request: Request, authorization: str | None = Header(default=None)
    ) -> dict[str, Any] | Response:
        acct = _admin(request, authorization)
        if isinstance(acct, JSONResponse):
            return acct
        text = body.body.strip()
        if not text:
            return _err(400, "empty", "Type a message first.")
        storage.create_in_game_message(
            member_id=None, title=body.title.strip() or "Server Announcement", html_body=text
        )
        _log(request, acct, f"announcement ({len(text)} chars)")
        return {"ok": True, "message": "Announcement sent to everyone"}

    @router.post("/gift", response_model=None)
    async def admin_gift(
        body: IngameGiftRequest, request: Request, authorization: str | None = Header(default=None)
    ) -> dict[str, Any] | Response:
        acct = _admin(request, authorization)
        if isinstance(acct, JSONResponse):
            return acct
        spec = ",".join(
            f"{k}:{v}"
            for k, v in (
                ("simoleons", body.simoleons),
                ("lifepoints", body.lifepoints),
                ("socialpoints", body.socialpoints),
            )
            if v > 0
        )
        if not spec:
            return _err(400, "empty", "Choose an amount first.")
        if body.account_id is None:
            ids = [int(m["member_id"]) for m in storage.list_members()]
            who = "everyone"
        else:
            target = next(
                (a for a in storage.list_private_accounts() if int(a["account_id"]) == body.account_id), None
            )
            if target is None:
                return _err(404, "no_account", "That player was not found.")
            if not target.get("member_id"):
                return _err(409, "no_town", "That player has no linked town yet.")
            ids, who = [int(target["member_id"])], f"@{target['username']}"
        if not ids:
            return _err(409, "no_players", "No towns to send to.")
        count = storage.create_adhoc_gifts_bulk(
            ids, reward_spec=spec, title="Server Gift", message=body.message.strip() or "Enjoy your rewards!"
        )
        _log(request, acct, f"gift {spec} to {who} ({count})")
        return {"ok": True, "count": count, "message": f"Gift sent to {who}"}

    @router.post("/points", response_model=None)
    async def admin_points(
        body: IngamePointsRequest, request: Request, authorization: str | None = Header(default=None)
    ) -> dict[str, Any] | Response:
        acct = _admin(request, authorization)
        if isinstance(acct, JSONResponse):
            return acct
        updated = storage.update_private_account(body.account_id, delta_points=body.delta)
        if updated is None:
            return _err(404, "no_account", "That player was not found.")
        _log(request, acct, f"points {body.delta:+d} to {updated['username']}")
        return {**_state(), "message": f"@{updated['username']} now has {updated['playtime_points']} PT"}

    return router
