"""Seasonal look for the tweak's fast buy catalog (colors, banner, falling decorations).

The admin picks a theme (or "auto", which follows the calendar); the tweak reads
`/private/store-theme` each time the buy catalog opens. Only the catalog strip changes:
nothing in the game's data or the player's save.
"""

from __future__ import annotations

import datetime as _dt
import json
from typing import Any

from sfp_server.storage import ServerStorage

_KV_KEY = "store_theme"

# Colors are "#rrggbb". `fall` is up to three short glyphs the strip lets drift down
# (emoji from Unicode 6, which every supported iOS version draws).
THEMES: dict[str, dict[str, Any]] = {
    "default": {
        "label": "Default",
        "bg": "#33a3cc", "card": "#ffffff", "border": "#ccdbeb", "accent": "#1a8033", "text": "#21334d",
        "banner": "", "fall": [],
    },
    "christmas": {
        "label": "Christmas",
        "bg": "#b3202a", "card": "#fffaf2", "border": "#2e7d32", "accent": "#1b5e20", "text": "#4a1015",
        "banner": "Merry Christmas!", "fall": ["❄", "❅", "\U0001F384"],
    },
    "winter": {
        "label": "Winter",
        "bg": "#4f86c6", "card": "#f4f9ff", "border": "#b8d4f0", "accent": "#1f5f9e", "text": "#1d3557",
        "banner": "Winter Wonderland", "fall": ["❄", "❅", "❆"],
    },
    "new_year": {
        "label": "New Year's",
        "bg": "#1c1c3a", "card": "#fdf8e8", "border": "#d4af37", "accent": "#a07c10", "text": "#1c1c3a",
        "banner": "Happy New Year!", "fall": ["✨", "\U0001F389", "\U0001F386"],
    },
    "valentines": {
        "label": "Valentine's Day",
        "bg": "#e05a8a", "card": "#fff5f8", "border": "#f4a6c0", "accent": "#b0245a", "text": "#5a1030",
        "banner": "Happy Valentine's Day", "fall": ["❤", "\U0001F495", "\U0001F339"],
    },
    "st_patricks": {
        "label": "St. Patrick's Day",
        "bg": "#2e8b3d", "card": "#f5fff5", "border": "#9ed99e", "accent": "#1b6b28", "text": "#123d18",
        "banner": "Happy St. Patrick's Day", "fall": ["\U0001F340"],
    },
    "easter": {
        "label": "Easter / Spring",
        "bg": "#a98ee0", "card": "#fffdf2", "border": "#f7d774", "accent": "#7a52c7", "text": "#3d2a66",
        "banner": "Happy Spring!", "fall": ["\U0001F338", "\U0001F430", "\U0001F337"],
    },
    "summer": {
        "label": "Summer",
        "bg": "#f2a33a", "card": "#fffdf5", "border": "#4fc3d9", "accent": "#0b7d93", "text": "#5a3300",
        "banner": "Summer Fun!", "fall": ["☀", "\U0001F334", "\U0001F30A"],
    },
    "halloween": {
        "label": "Halloween",
        "bg": "#2b1a3d", "card": "#fff4e6", "border": "#ff8c1a", "accent": "#c45f00", "text": "#2b1a3d",
        "banner": "Happy Halloween!", "fall": ["\U0001F383", "\U0001F47B"],
    },
    "autumn": {
        "label": "Autumn / Thanksgiving",
        "bg": "#a0522d", "card": "#fff8ef", "border": "#e0a060", "accent": "#8b3a0e", "text": "#4a2410",
        "banner": "Happy Autumn!", "fall": ["\U0001F342", "\U0001F341"],
    },
}
CHOICES = ["auto", *THEMES.keys()]


def theme_for_date(day: _dt.date) -> str:
    """The theme "auto" picks on a given day."""
    m, d = day.month, day.day
    if (m == 12 and d >= 30) or (m == 1 and d <= 2):
        return "new_year"
    if m == 12:
        return "christmas"
    if m == 1 or (m == 2 and d < 7):
        return "winter"
    if m == 2 and d <= 15:
        return "valentines"
    if m == 3 and 10 <= d <= 18:
        return "st_patricks"
    if m in (3, 4) or (m == 5 and d <= 15):
        return "easter"
    if m in (6, 7, 8):
        return "summer"
    if m == 10:
        return "halloween"
    if m in (9, 11):
        return "autumn"
    return "default"


def get_store_theme_choice(storage: ServerStorage) -> str:
    raw = storage.get_kv(_KV_KEY)
    if raw:
        try:
            choice = str(json.loads(raw).get("theme") or "default")
        except (ValueError, AttributeError):
            choice = "default"
        if choice in CHOICES:
            return choice
    return "default"


def set_store_theme_choice(storage: ServerStorage, choice: str) -> str:
    choice = (choice or "").strip().lower()
    if choice not in CHOICES:
        raise ValueError(f"unknown theme {choice!r}; choose one of {', '.join(CHOICES)}")
    storage.set_kv(_KV_KEY, json.dumps({"theme": choice}))
    return choice


def resolve_store_theme(storage: ServerStorage, today: _dt.date | None = None) -> dict[str, Any]:
    """What the tweak draws: `{"choice", "id", ...colors, "banner", "fall"}`."""
    choice = get_store_theme_choice(storage)
    tid = theme_for_date(today or _dt.date.today()) if choice == "auto" else choice
    return {"choice": choice, "id": tid, **THEMES[tid]}


def theme_options() -> list[dict[str, str]]:
    return [{"id": "auto", "label": "Auto (follows the calendar)"}] + [
        {"id": k, "label": v["label"]} for k, v in THEMES.items()
    ]
