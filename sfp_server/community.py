"""Cross-Platform MMO Community Engine: Live Events, Achievements, Titles & Architect Showcase."""

from __future__ import annotations

import html
import json
import logging
import os
import time
from typing import Any

from sfp_server.cdn.game_tweaks import (
    BASE_TWEAK_FILES,
    DEFAULT_TWEAKS_CONFIG,
    GAME_TWEAK_PRESETS,
    apply_game_tweaks_to_datapush,
    normalize_tweaks_config,
    rebuild_android_v119_weather_datapush,
    set_world_weather,
)
from sfp_server.config import ServerSettings
from sfp_server.storage import ServerStorage

logger = logging.getLogger("sfp.community")

EVENT_TEMPLATES: dict[str, dict[str, Any]] = {
    "blizzard_festival": {
        "title": "Winter Blizzard Festival",
        "description": "Snowy Xmas magic across SimTown with 2.0x Playtime Points!",
        "weather": "snow_xmas",
        "time_of_day": "daynight",
        "tweak_preset": "",
        "pt_multiplier": 2.0,
        "announcement": "Winter Blizzard Festival is LIVE! Earn 2x Playtime Points across town!",
        "default_duration_hours": 48.0,
    },
    "speed_build_weekend": {
        "title": "Speed Build Weekend",
        "description": "Accelerated actions & building speeds with 2.5x Playtime Points!",
        "weather": "sunny",
        "time_of_day": "day",
        "tweak_preset": "sandbox",
        "pt_multiplier": 2.5,
        "announcement": "Speed Build Weekend is LIVE! Boosted actions & builds + 2.5x Playtime Points!",
        "default_duration_hours": 48.0,
    },
    "stormy_mystery_night": {
        "title": "Midnight Storm Mystery",
        "description": "Dramatic midnight thunderstorms across SimTown + 2.0x Playtime Points!",
        "weather": "stormy",
        "time_of_day": "night",
        "tweak_preset": "",
        "pt_multiplier": 2.0,
        "announcement": "Midnight Storm Mystery is LIVE! Lightning across SimTown + 2x Playtime Points!",
        "default_duration_hours": 24.0,
    },
    "sandbox_carnival": {
        "title": "SimTown Triple Carnival",
        "description": "Festive sun-to-starlight town cycle with 3.0x Playtime Points!",
        "weather": "sunny",
        "time_of_day": "daynight",
        "tweak_preset": "fast_fun",
        "pt_multiplier": 3.0,
        "announcement": "SimTown Carnival is LIVE! Triple 3x Playtime Points for every player!",
        "default_duration_hours": 72.0,
    },
}

ACHIEVEMENT_CATALOG: tuple[dict[str, Any], ...] = (
    {
        "id": "first_login",
        "name": "SimTown Citizen",
        "title": "Settler",
        "description": "Join the Private Server community with a registered account.",
        "reward_pt": 100,
        "category": "onboarding",
    },
    {
        "id": "playtime_1h",
        "name": "Dedicated Player",
        "title": "Dedicated",
        "description": "Accumulate 1 hour (3,600s) of connected town playtime.",
        "reward_pt": 200,
        "category": "playtime",
    },
    {
        "id": "playtime_5h",
        "name": "Town Veteran",
        "title": "Veteran",
        "description": "Accumulate 5 hours of connected town playtime.",
        "reward_pt": 500,
        "category": "playtime",
    },
    {
        "id": "playtime_10h",
        "name": "SimTown Legend",
        "title": "Legend",
        "description": "Accumulate 10 hours of connected town playtime.",
        "reward_pt": 1000,
        "category": "playtime",
    },
    {
        "id": "cloud_backup",
        "name": "Cloud Keeper",
        "title": "Archivist",
        "description": "Upload your first town Cloud Save to the Private Server.",
        "reward_pt": 150,
        "category": "cloud",
    },
    {
        "id": "store_shopper",
        "name": "Playtime VIP",
        "title": "Patron",
        "description": "Unlock an item pack from the Playtime Store.",
        "reward_pt": 200,
        "category": "economy",
    },
    {
        "id": "streak_3",
        "name": "3-Day Regular",
        "title": "Regular",
        "description": "Claim your Daily Login Bonus 3 days in a row.",
        "reward_pt": 250,
        "category": "streak",
    },
    {
        "id": "streak_7",
        "name": "Weekly Champion",
        "title": "Champion",
        "description": "Reach a 7-day Daily Login Bonus streak.",
        "reward_pt": 600,
        "category": "streak",
    },
    {
        "id": "town_tycoon",
        "name": "SimTown Tycoon",
        "title": "Tycoon",
        "description": "Grow your Party Boat Town Value to 100,000+.",
        "reward_pt": 500,
        "category": "town",
    },
    {
        "id": "architect_featured",
        "name": "Master Architect",
        "title": "Architect",
        "description": "Have a submitted lot approved for the Community Architect Showcase.",
        "reward_pt": 400,
        "category": "architect",
    },
)

_ACHIEVEMENTS_BY_ID: dict[str, dict[str, Any]] = {a["id"]: a for a in ACHIEVEMENT_CATALOG}


def evaluate_achievements(storage: ServerStorage, account_id: int) -> dict[str, Any]:
    """Evaluate all achievement conditions for `account_id`, unlocking new ones idempotently."""
    from sfp_server.scheduler import get_daily_status

    metrics = storage.get_account_achievement_metrics(int(account_id))
    if metrics is None:
        return {"unlocked": [], "newly_unlocked": [], "catalog": list(ACHIEVEMENT_CATALOG), "unlocked_titles": []}

    daily = get_daily_status(storage, int(account_id))
    streak = int(daily.get("streak_days") or 0)
    play_sec = int(metrics.get("playtime_seconds") or 0)
    saves_cnt = int(metrics.get("cloud_saves_count") or 0)
    purch_cnt = int(metrics.get("purchases_count") or 0)
    town_val = int(metrics.get("town_value") or 0)
    arch_cnt = int(metrics.get("approved_architect_count") or 0)

    earned_ids = {
        "first_login": True,
        "playtime_1h": play_sec >= 3600,
        "playtime_5h": play_sec >= 18000,
        "playtime_10h": play_sec >= 36000,
        "cloud_backup": saves_cnt >= 1,
        "store_shopper": purch_cnt >= 1,
        "streak_3": streak >= 3,
        "streak_7": streak >= 7,
        "town_tycoon": town_val >= 100_000,
        "architect_featured": arch_cnt >= 1,
    }

    already = {row["achievement_id"] for row in storage.list_player_achievements(int(account_id))}
    newly_unlocked: list[dict[str, Any]] = []
    for meta in ACHIEVEMENT_CATALOG:
        aid = meta["id"]
        if earned_ids.get(aid) and aid not in already:
            ins = storage.unlock_achievement(
                account_id=int(account_id),
                achievement_id=aid,
                title=meta["title"],
                reward_pt=int(meta["reward_pt"]),
            )
            if ins is not None:
                newly_unlocked.append({**meta, "unlocked_at": ins["unlocked_at"]})

    unlocked_rows = storage.list_player_achievements(int(account_id))
    unlocked_map = {r["achievement_id"]: r for r in unlocked_rows}
    catalog_view: list[dict[str, Any]] = []
    unlocked_titles: list[str] = []
    for meta in ACHIEVEMENT_CATALOG:
        row = unlocked_map.get(meta["id"])
        is_un = row is not None
        if is_un and meta["title"] not in unlocked_titles:
            unlocked_titles.append(meta["title"])
        catalog_view.append(
            {
                **meta,
                "unlocked": is_un,
                "unlocked_at": row["unlocked_at"] if row else None,
            }
        )

    return {
        "unlocked": unlocked_rows,
        "newly_unlocked": newly_unlocked,
        "catalog": catalog_view,
        "unlocked_titles": unlocked_titles,
    }


def _event_preset(event: dict[str, Any] | None) -> str:
    preset = str((event or {}).get("tweak_preset") or "").strip().lower()
    return preset if preset in GAME_TWEAK_PRESETS else ""


def _apply_game_tweaks(cfg: ServerSettings, tweaks: dict[str, Any]) -> None:
    base_dir = cfg.data_dir / "base_sbins"
    if not all((base_dir / fn).is_file() for fn in BASE_TWEAK_FILES):
        return
    try:
        base_sbins = {fn: (base_dir / fn).read_bytes() for fn in BASE_TWEAK_FILES}
        apply_game_tweaks_to_datapush(cfg.assets_dir / "fm-0036", base_sbins, tweaks)
    except Exception as exc:
        logger.warning("Failed applying game tweaks for event: %s", exc)


def saved_tweaks_config(storage: ServerStorage) -> dict[str, Any]:
    """The game tweaks chosen in the dashboard. Event presets are applied on top and never saved here."""
    saved_json = storage.get_all_kv().get("game_tweaks_config")
    if saved_json:
        try:
            parsed = json.loads(saved_json)
            if isinstance(parsed, dict):
                return normalize_tweaks_config(parsed)
        except ValueError:
            pass
    return dict(DEFAULT_TWEAKS_CONFIG)


def _apply_event_world_effects(
    storage: ServerStorage,
    cfg: ServerSettings,
    event: dict[str, Any],
    *,
    announce: bool = True,
) -> None:
    w = str(event.get("weather") or "auto").strip().lower()
    tod = str(event.get("time_of_day") or "auto").strip().lower()
    enable_weather = not (w == "auto" and tod == "auto")
    ww_state = set_world_weather(
        storage,
        {
            "enabled": enable_weather,
            "weather": w if w in ("auto", "sunny", "snow", "snow_xmas", "stormy") else "auto",
            "time_of_day": tod if tod in ("auto", "day", "night", "daynight") else "auto",
        },
    )
    try:
        rebuild_android_v119_weather_datapush(
            cfg.assets_dir,
            cfg.data_dir / "base_sbins",
            ww_state,
        )
    except Exception as exc:
        logger.warning("Android v119 weather rebuild failed during event activation: %s", exc)

    preset = _event_preset(event)
    if preset:
        _apply_game_tweaks(cfg, GAME_TWEAK_PRESETS[preset])

    msg = str(event.get("announcement") or "").strip()
    if announce and msg:
        storage.create_in_game_message(
            title=str(event.get("title") or "Community Event"),
            html_body=f"<p>{html.escape(msg)}</p>",
            member_id=None,
        )


def activate_event(
    storage: ServerStorage,
    cfg: ServerSettings,
    event_id: int,
    *,
    announce: bool = True,
) -> dict[str, Any] | None:
    previous = storage.get_active_community_event()
    ev = storage.set_community_event_active(int(event_id), True)
    if ev is None:
        return None
    if _event_preset(previous) and not _event_preset(ev):
        _apply_game_tweaks(cfg, saved_tweaks_config(storage))
    _apply_event_world_effects(storage, cfg, ev, announce=announce)
    return ev


def end_event(
    storage: ServerStorage,
    cfg: ServerSettings,
    event_id: int,
) -> dict[str, Any] | None:
    ev = storage.set_community_event_active(int(event_id), False)
    if ev is None:
        return None
    ww_state = set_world_weather(
        storage, {"enabled": False, "weather": "auto", "time_of_day": "auto"}
    )
    try:
        rebuild_android_v119_weather_datapush(
            cfg.assets_dir, cfg.data_dir / "base_sbins", ww_state
        )
    except Exception as exc:
        logger.warning("Android v119 weather rebuild failed when an event ended: %s", exc)
    if _event_preset(ev):
        _apply_game_tweaks(cfg, saved_tweaks_config(storage))
    return ev


def get_active_pt_multiplier(storage: ServerStorage) -> float:
    ev = storage.get_active_community_event()
    if not ev:
        return 1.0
    now = time.time()
    if float(ev.get("ends_at") or 0) <= now:
        return 1.0
    return max(1.0, min(10.0, float(ev.get("pt_multiplier") or 1.0)))


def sync_active_community_events(storage: ServerStorage, cfg: ServerSettings) -> dict[str, Any] | None:
    """Start a scheduled event when it is due (replacing a running one), or end the running one on time."""
    now = time.time()
    due = storage.get_due_community_event(now)
    if due is not None:
        started = activate_event(storage, cfg, int(due["id"]))
        logger.info("Started scheduled community event: %s", due["slug"])
        return {"action": "started", "event": started}
    active_ev = storage.get_active_community_event()
    if active_ev is not None and float(active_ev["ends_at"]) <= now:
        ended = end_event(storage, cfg, int(active_ev["id"]))
        logger.info("Ended expired community event: %s", active_ev["slug"])
        return {"action": "ended", "event": ended}
    return None


def touch_architect_manifest_if_present(cfg: ServerSettings) -> None:
    manifest = (cfg.assets_dir / "sfp-live" / "manifest_architect_homes").resolve()
    if manifest.is_file():
        now = time.time()
        try:
            os.utime(manifest, (now, now))
        except OSError:
            pass


def render_community_hub_html() -> str:
    """Return strict-ES5 Material 3 Dark Community Hub portal (`/community`)."""
    return """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width,initial-scale=1" />
<title>SimTown Community Hub</title>
<style>
  * { box-sizing: border-box; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; }
  body { margin: 0; padding: 18px; background: #0c0f14; color: #f1f5f9; line-height: 1.45; }
  .wrap { max-width: 1060px; margin: 0 auto; }
  .hdr { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 12px; margin-bottom: 18px; }
  h1 { margin: 0; font-size: 22px; color: #34d399; }
  .sub { font-size: 12.5px; color: #9ba7b8; }
  .pill-btn {
    display: inline-block; padding: 8px 14px; border-radius: 20px; border: 1px solid rgba(255,255,255,0.14);
    background: #181d25; color: #f1f5f9; font-size: 12.5px; font-weight: 700; text-decoration: none; cursor: pointer;
  }
  .pill-btn.primary { background: #34d399; color: #052e1e; border-color: #34d399; }
  .hero {
    border-radius: 20px; padding: 18px 20px; margin-bottom: 18px;
    background: linear-gradient(135deg, rgba(19,53,41,0.85), rgba(19,43,61,0.85));
    border: 1px solid rgba(52,211,153,0.3);
  }
  .grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(300px, 1fr)); gap: 16px; }
  .card {
    background: #111419; border: 1px solid rgba(255,255,255,0.10); border-radius: 18px; padding: 16px; margin-bottom: 16px;
  }
  .card h2 { margin: 0 0 10px; font-size: 16px; color: #8cd4fa; }
  .badge {
    display: inline-block; padding: 2px 8px; border-radius: 10px; font-size: 11px; font-weight: 700;
    background: #133529; color: #7ee8b8; margin-left: 6px;
  }
  .badge.gold { background: #332711; color: #fde08d; }
  .row-item {
    padding: 9px 0; border-bottom: 1px solid rgba(255,255,255,0.07);
    display: flex; align-items: center; justify-content: space-between; gap: 10px;
  }
  .row-item:last-child { border-bottom: 0; }
  .muted { color: #9ba7b8; font-size: 12px; }
  input, select {
    width: 100%; height: 38px; padding: 0 11px; border-radius: 10px; border: 1px solid rgba(255,255,255,0.14);
    background: #212833; color: #f1f5f9; font-size: 13px; margin-bottom: 9px;
  }
  .toast {
    display: none; position: fixed; bottom: 18px; left: 50%; transform: translateX(-50%);
    background: #1e2430; color: #f1f5f9; padding: 10px 18px; border-radius: 22px;
    border: 1px solid #34d399; font-size: 13px; z-index: 999;
  }
</style>
</head>
<body>
<div class="wrap">
  <div class="hdr">
    <div>
      <h1>SimTown Community Hub</h1>
      <div class="sub">Cross-Platform Events, Achievements, Titles &amp; Architect Showcase (iOS &amp; Android)</div>
    </div>
    <div>
      <a class="pill-btn" href="/tweak">Device Setup</a>
      <button type="button" class="pill-btn primary" onclick="loadCommunity()">Refresh</button>
    </div>
  </div>

  <div class="hero" id="event-hero">
    <div style="font-size:11px;font-weight:700;color:#7ee8b8;letter-spacing:0.6px">LIVE SERVER EVENT</div>
    <div id="event-title" style="font-size:20px;font-weight:800;margin-top:4px">Loading active event...</div>
    <div id="event-desc" class="muted" style="margin-top:4px">Checking world status...</div>
  </div>

  <div class="grid">
    <div class="card">
      <h2>Top Towns (Party Boat Value)</h2>
      <div id="town-lb"><span class="muted">Loading leaderboard...</span></div>
    </div>

    <div class="card">
      <h2>Top Connected Players (Playtime)</h2>
      <div id="playtime-lb"><span class="muted">Loading playtime board...</span></div>
    </div>
  </div>

  <div class="grid">
    <div class="card">
      <h2>My Achievements &amp; Equipped Title</h2>
      <div id="auth-box">
        <div class="muted" style="margin-bottom:8px">Sign in with your Private Server game account to track achievements, equip a title, submit lots &amp; vote:</div>
        <input id="hub-user" placeholder="Game username" />
        <input id="hub-pass" type="password" placeholder="Password" />
        <button type="button" class="pill-btn primary" onclick="hubLogin()">Sign In</button>
      </div>
      <div id="profile-box" style="display:none">
        <div id="profile-summary" style="margin-bottom:10px;font-weight:700"></div>
        <select id="title-select"></select>
        <div style="display:flex;gap:8px;margin-bottom:12px">
          <button type="button" class="pill-btn primary" onclick="equipSelectedTitle()">Equip Title</button>
          <button type="button" class="pill-btn" onclick="hubLogout()">Sign Out</button>
        </div>
        <div id="ach-list"></div>
      </div>
    </div>

    <div class="card">
      <h2>Community Architect Showcase</h2>
      <div id="arch-list"><span class="muted">No approved showcase lots yet — submit yours below!</span></div>
      <div id="arch-submit-box" style="display:none;margin-top:14px;padding-top:12px;border-top:1px solid rgba(255,255,255,0.1)">
        <div style="font-size:13px;font-weight:700;margin-bottom:8px">Submit Your Town Lot for Showcase (+400 PT Achievement on approval)</div>
        <input id="sub-lot" placeholder="Lot Name (e.g. Cliffside Villa)" />
        <input id="sub-style" placeholder="Style Tag (modern, cozy, retro, mansion)" value="modern" />
        <input id="sub-desc" placeholder="Short description of your build" />
        <button type="button" class="pill-btn primary" onclick="submitArchitectLot()">Submit Build</button>
      </div>
    </div>
  </div>
</div>
<div class="toast" id="hub-toast"></div>
<script>
var hubToken = window.localStorage ? (localStorage.getItem("sfp_hub_token") || "") : "";

function escH(s) {
  return String(s == null ? "" : s).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
}

function showToast(msg) {
  var t = document.getElementById("hub-toast");
  t.textContent = msg;
  t.style.display = "block";
  setTimeout(function() { t.style.display = "none"; }, 2600);
}

function hubReq(method, url, body, cb) {
  var xhr = new XMLHttpRequest();
  xhr.open(method, url, true);
  xhr.setRequestHeader("Accept", "application/json");
  if (hubToken) xhr.setRequestHeader("Authorization", "Bearer " + hubToken);
  if (body) xhr.setRequestHeader("Content-Type", "application/json");
  xhr.onreadystatechange = function() {
    if (xhr.readyState !== 4) return;
    var data = null;
    try { data = JSON.parse(xhr.responseText || "{}"); } catch (e) {}
    cb(xhr.status, data);
  };
  xhr.send(body ? JSON.stringify(body) : null);
}

function loadCommunity() {
  hubReq("GET", "/private/community/overview", null, function(st, data) {
    if (st !== 200 || !data) return;
    var ev = data.active_event;
    var mult = data.pt_multiplier || 1.0;
    if (ev) {
      document.getElementById("event-title").innerHTML = escH(ev.title) + ' <span class="badge gold">' + escH(mult) + 'x PT</span>';
      document.getElementById("event-desc").textContent = (ev.description || ev.announcement || "Active Event") + " · Weather: " + (ev.weather || "auto");
    } else {
      document.getElementById("event-title").innerHTML = 'Standard SimTown Mode <span class="badge">1.0x PT</span>';
      document.getElementById("event-desc").textContent = "No special weekend festival running right now. Check back soon or ask an Admin!";
    }

    var tlb = data.town_leaderboard || [];
    var tHtml = "";
    for (var i = 0; i < tlb.length; i++) {
      var row = tlb[i];
      var ttl = row.active_title ? ('<span class="badge gold">' + escH(row.active_title) + "</span>") : "";
      tHtml += '<div class="row-item"><div><b>#' + (i + 1) + " " + escH(row.display_name) + "</b>" + ttl + '</div>'
        + '<div class="muted">' + Number(row.town_value || 0).toLocaleString() + " §</div></div>";
    }
    document.getElementById("town-lb").innerHTML = tHtml || '<span class="muted">No towns synced yet.</span>';

    var plb = data.playtime_leaderboard || [];
    var pHtml = "";
    for (var j = 0; j < plb.length; j++) {
      var pr = plb[j];
      var mins = Math.floor((pr.playtime_seconds || 0) / 60);
      var pttl = pr.active_title ? ('<span class="badge">' + escH(pr.active_title) + "</span>") : "";
      pHtml += '<div class="row-item"><div><b>#' + (j + 1) + " " + escH(pr.display_name || pr.username) + "</b>" + pttl + '</div>'
        + '<div class="muted">' + mins + "m · " + (pr.achievements_count || 0) + " ach</div></div>";
    }
    document.getElementById("playtime-lb").innerHTML = pHtml || '<span class="muted">No players registered yet.</span>';

    var arch = data.architect_homes || [];
    var aHtml = "";
    for (var k = 0; k < arch.length; k++) {
      var h = arch[k];
      var feat = (h.status === "featured") ? '<span class="badge gold">FEATURED</span>' : '<span class="badge">APPROVED</span>';
      aHtml += '<div class="row-item"><div><b>' + escH(h.lot_name) + "</b>" + feat
        + '<div class="muted">by ' + escH(h.builder_name) + " · " + escH(h.style_tag) + (h.description ? (" — " + escH(h.description)) : "") + "</div></div>"
        + '<div><button type="button" class="pill-btn" onclick="voteLot(' + h.id + ')">Vote (' + (h.votes || 0) + ")</button></div></div>";
    }
    document.getElementById("arch-list").innerHTML = aHtml || '<span class="muted">No approved showcase lots yet — sign in to submit yours!</span>';
  });
  if (hubToken) loadProfile();
}

function loadProfile() {
  hubReq("GET", "/private/achievements", null, function(st, data) {
    if (st !== 200 || !data || !data.ok) {
      hubToken = "";
      if (window.localStorage) localStorage.removeItem("sfp_hub_token");
      document.getElementById("auth-box").style.display = "block";
      document.getElementById("profile-box").style.display = "none";
      document.getElementById("arch-submit-box").style.display = "none";
      return;
    }
    document.getElementById("auth-box").style.display = "none";
    document.getElementById("profile-box").style.display = "block";
    document.getElementById("arch-submit-box").style.display = "block";

    var acct = data.account || {};
    document.getElementById("profile-summary").textContent = (acct.display_name || acct.username || "Player")
      + " (@" + (acct.username || "") + ") · " + (acct.playtime_points || 0) + " PT · Title: " + (acct.active_title || "None");

    var sel = document.getElementById("title-select");
    var opts = '<option value="">(No Title Equipped)</option>';
    var titles = data.unlocked_titles || [];
    for (var i = 0; i < titles.length; i++) {
      var t = titles[i];
      opts += '<option value="' + escH(t) + '"' + (acct.active_title === t ? " selected" : "") + ">" + escH(t) + "</option>";
    }
    sel.innerHTML = opts;

    var cat = data.catalog || [];
    var cHtml = "";
    for (var j = 0; j < cat.length; j++) {
      var a = cat[j];
      var badge = a.unlocked ? '<span class="badge">UNLOCKED +' + a.reward_pt + ' PT</span>' : '<span class="badge gold">+' + a.reward_pt + ' PT</span>';
      cHtml += '<div class="row-item"><div><b>' + escH(a.name) + "</b>" + badge + '<div class="muted">' + escH(a.description) + "</div></div>"
        + '<div class="muted">Title: ' + escH(a.title) + "</div></div>";
    }
    document.getElementById("ach-list").innerHTML = cHtml;
  });
}

function hubLogin() {
  var u = document.getElementById("hub-user").value;
  var p = document.getElementById("hub-pass").value;
  hubReq("POST", "/private/login", { username: u, password: p }, function(st, data) {
    if (st === 200 && data && data.ok && data.account) {
      hubToken = data.account.auth_token || "";
      if (window.localStorage) localStorage.setItem("sfp_hub_token", hubToken);
      showToast("Signed in as " + data.account.username);
      loadCommunity();
    } else {
      showToast((data && data.message) || "Invalid login");
    }
  });
}

function hubLogout() {
  hubToken = "";
  if (window.localStorage) localStorage.removeItem("sfp_hub_token");
  document.getElementById("auth-box").style.display = "block";
  document.getElementById("profile-box").style.display = "none";
  document.getElementById("arch-submit-box").style.display = "none";
}

function equipSelectedTitle() {
  var val = document.getElementById("title-select").value;
  hubReq("POST", "/private/achievements/title", { title: val }, function(st, data) {
    if (st === 200 && data && data.ok) {
      showToast("Equipped title: " + (val || "None"));
      loadCommunity();
    } else {
      showToast((data && data.detail) || "Could not equip title");
    }
  });
}

function submitArchitectLot() {
  var lot = document.getElementById("sub-lot").value;
  var style = document.getElementById("sub-style").value;
  var desc = document.getElementById("sub-desc").value;
  hubReq("POST", "/private/architect/submit", { lot_name: lot, style_tag: style, description: desc }, function(st, data) {
    if (st === 200 && data && data.ok) {
      document.getElementById("sub-lot").value = "";
      document.getElementById("sub-desc").value = "";
      showToast("Submitted lot for Admin review!");
      loadCommunity();
    } else {
      showToast((data && data.detail) || "Sign in first to submit");
    }
  });
}

function voteLot(id) {
  hubReq("POST", "/private/architect/" + id + "/vote", {}, function(st, data) {
    if (st === 200 && data && data.ok) {
      showToast(data.added ? "Vote recorded!" : "You already voted for this lot");
      loadCommunity();
    } else {
      showToast((data && (data.detail || data.message)) || "Sign in first to vote");
    }
  });
}

loadCommunity();
</script>
</body>
</html>"""
