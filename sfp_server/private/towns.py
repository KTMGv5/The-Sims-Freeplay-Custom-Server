"""Saved towns for the in-game panel (`/private/towns/*`). A player only ever reaches their own towns."""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Callable, Literal

from fastapi import APIRouter, Header, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from sfp_server.cloudcell.towns import TownError, TownLibrary, clean_name
from sfp_server.config import ServerSettings
from sfp_server.storage import ServerStorage

logger = logging.getLogger("sfp.private.towns")

Game = Literal["v119", "ios"]
_GAME_NAMES = {"v119": "current game", "ios": "old game"}


class KeepTownRequest(BaseModel):
    slot: Game = "v119"
    name: str = Field(default="", max_length=80)


class LoadTownRequest(BaseModel):
    slot: Game = "v119"
    town_id: int | None = None
    from_slot: Game | None = None  # instead of town_id: the player's town in the other game version


class RenameTownRequest(BaseModel):
    town_id: int
    name: str = Field(max_length=80)


class DeleteTownRequest(BaseModel):
    town_id: int


def create_towns_router(cfg: ServerSettings, storage: ServerStorage, extract_token: Callable[..., str]) -> APIRouter:
    router = APIRouter(prefix="/private/towns", tags=["private-towns"])
    towns = TownLibrary(storage, cfg.data_dir)

    async def _run(
        request: Request, authorization: str | None, what: str, work: Callable[[int], str]
    ) -> dict[str, Any] | Response:
        acct = storage.get_private_account_by_token(extract_token(authorization=authorization))
        if acct is None:
            return JSONResponse(status_code=401, content={"ok": False, "error": "not_authenticated", "message": "Sign in first."})
        member_id = int(acct.get("member_id") or 0)
        if member_id <= 0:
            return {"ok": False, "error": "no_town", "message": "Open the game once while signed in, then try again."}
        request.state.capture_note = f"Towns {what} user={acct['username']} member={member_id}"
        try:
            message = await asyncio.to_thread(work, member_id)
        except TownError as exc:
            return {"ok": False, "error": "town_error", "message": str(exc)}
        if what != "list":
            logger.info("Towns %s: user=%s member=%d", what, acct["username"], member_id)
        return {"ok": True, "message": message, **await asyncio.to_thread(towns.overview, member_id)}

    @router.get("", response_model=None)
    async def list_towns(request: Request, authorization: str | None = Header(default=None)) -> dict[str, Any] | Response:
        return await _run(request, authorization, "list", lambda _mid: "")

    @router.post("/keep", response_model=None)
    async def keep_town(
        body: KeepTownRequest, request: Request, authorization: str | None = Header(default=None)
    ) -> dict[str, Any] | Response:
        def work(mid: int) -> str:
            name = clean_name(body.name) or "My town"
            if towns.keep_slot(mid, body.slot, name) is None:
                raise TownError("Nothing to keep yet. Upload your town in the game first: Settings, then The Cloud.")
            return f"Kept as \u201c{name}\u201d."

        return await _run(request, authorization, "keep", work)

    @router.post("/load", response_model=None)
    async def load_town(
        body: LoadTownRequest, request: Request, authorization: str | None = Header(default=None)
    ) -> dict[str, Any] | Response:
        def work(mid: int) -> str:
            if body.from_slot is not None and body.from_slot != body.slot:
                row = storage.get_cloud_save(mid, body.from_slot)
                raw = towns.read_slot(row)
                if raw is None:
                    raise TownError(f"You have no town in the {_GAME_NAMES[body.from_slot]}.")
                towns.switch(mid, body.slot, raw, device_name=str((row or {}).get("device_name") or ""))
            elif body.town_id is not None:
                towns.load(mid, body.town_id, body.slot)
            else:
                raise TownError("Choose a town first.")
            return "Ready. In the game, open Settings, then The Cloud, choose Resume Saved Game, and pick Cloud Save."

        return await _run(request, authorization, "load", work)

    @router.post("/rename", response_model=None)
    async def rename_town(
        body: RenameTownRequest, request: Request, authorization: str | None = Header(default=None)
    ) -> dict[str, Any] | Response:
        def work(mid: int) -> str:
            name = clean_name(body.name)
            if not name:
                raise TownError("Type a name first.")
            towns.rename(mid, body.town_id, name)
            return f"Named \u201c{name}\u201d."

        return await _run(request, authorization, "rename", work)

    @router.post("/delete", response_model=None)
    async def delete_town(
        body: DeleteTownRequest, request: Request, authorization: str | None = Header(default=None)
    ) -> dict[str, Any] | Response:
        def work(mid: int) -> str:
            if not towns.delete(mid, body.town_id):
                raise TownError("That town no longer exists.")
            return "Deleted."

        return await _run(request, authorization, "delete", work)

    return router
