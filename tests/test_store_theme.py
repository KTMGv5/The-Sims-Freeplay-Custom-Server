from __future__ import annotations

import datetime as dt
from pathlib import Path

from fastapi.testclient import TestClient

from sfp_server.app import create_app
from sfp_server.config import ServerSettings
from sfp_server.store_theme import THEMES, theme_for_date


def test_auto_theme_follows_the_calendar() -> None:
    assert theme_for_date(dt.date(2026, 12, 13)) == "christmas"
    assert theme_for_date(dt.date(2026, 12, 31)) == "new_year"
    assert theme_for_date(dt.date(2027, 1, 1)) == "new_year"
    assert theme_for_date(dt.date(2027, 2, 14)) == "valentines"
    assert theme_for_date(dt.date(2027, 3, 17)) == "st_patricks"
    assert theme_for_date(dt.date(2027, 7, 4)) == "summer"
    assert theme_for_date(dt.date(2027, 10, 31)) == "halloween"
    assert theme_for_date(dt.date(2027, 11, 25)) == "autumn"


def test_every_theme_has_the_colors_the_tweak_reads() -> None:
    for tid, t in THEMES.items():
        for key in ("bg", "card", "border", "accent", "text"):
            v = t[key]
            assert len(v) == 7 and v[0] == "#" and int(v[1:], 16) >= 0, (tid, key)
        assert len(t["fall"]) <= 3 and all(1 <= len(g) <= 4 for g in t["fall"]), tid


def test_admin_picks_theme_and_tweak_endpoint_serves_it(tmp_path: Path) -> None:
    cfg = ServerSettings(data_dir=tmp_path / "data", assets_dir=tmp_path / "assets", certs_dir=tmp_path / "certs")
    with TestClient(create_app(cfg)) as client:
        assert client.get("/private/store-theme").json()["id"] == "default"
        r = client.post("/admin/store-theme", json={"theme": "halloween"})
        assert r.status_code == 200 and r.json()["label"] == "Halloween"
        t = client.get("/private/store-theme").json()
        assert t["id"] == "halloween" and t["bg"].startswith("#") and t["banner"]
        assert client.post("/admin/store-theme", json={"theme": "nope"}).status_code == 400
        assert client.post("/admin/store-theme", json={"theme": "auto"}).json()["choice"] == "auto"
        assert "saveStoreTheme" in client.get("/admin").text
