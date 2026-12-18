"""In-game panel: change password, and the admin controls at /private/admin/*."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from sfp_server.app import create_app
from sfp_server.config import ServerSettings
from sfp_server.storage import login_prehash, redact_secret_json_fields

PUBLIC = ("8.8.8.8", 5000)
LAN = ("192.168.1.20", 5000)
HTTPS = {"X-Forwarded-Proto": "https"}


@pytest.fixture()
def app(tmp_path: Path):
    return create_app(
        ServerSettings(
            data_dir=tmp_path / "data", assets_dir=tmp_path / "assets", certs_dir=tmp_path / "certs",
            routing_mode="multi_domain",
        )
    )


def _register(c: TestClient, user: str, pw: str = "hunter22") -> tuple[int, str]:
    a = c.post("/private/register", json={"username": user, "password_prehash": login_prehash(user, pw)}).json()["account"]
    return int(a["account_id"]), a["auth_token"]


def _h(tok: str, **extra: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {tok}", **extra}


def test_change_password_rotates_the_token(app) -> None:
    with TestClient(app, client=LAN) as c:
        _, tok = _register(c, "Alice")
        body = {"current_password_prehash": login_prehash("Alice", "wrong"), "new_password_prehash": login_prehash("Alice", "newpass1")}
        assert c.post("/private/password", json=body, headers=_h(tok)).json()["error"] == "invalid"
        assert c.get("/private/me", headers=_h(tok)).status_code == 200
        body["current_password_prehash"] = login_prehash("Alice", "hunter22")
        assert c.post("/private/password", json=body).status_code == 401
        res = c.post("/private/password", json=body, headers=_h(tok)).json()
        assert res["ok"] and res["account"]["auth_token"] != tok
        assert "password_hash" not in res["account"]
        assert c.get("/private/me", headers=_h(tok)).status_code == 401
        assert c.get("/private/me", headers=_h(res["account"]["auth_token"])).status_code == 200
        login = lambda pw: c.post("/private/login", json={"username": "alice", "password_prehash": login_prehash("alice", pw)}).json()["ok"]  # noqa: E731
        assert login("newpass1") and not login("hunter22")


def test_change_password_limits(app) -> None:
    with TestClient(app, client=LAN) as c:
        _, tok = _register(c, "bob")
        bad = {"current_password_prehash": login_prehash("bob", "x"), "new_password_prehash": "not-a-hash"}
        assert c.post("/private/password", json=bad, headers=_h(tok)).json()["error"] == "bad_hash"
        bad["new_password_prehash"] = login_prehash("bob", "y")
        codes = [c.post("/private/password", json=bad, headers=_h(tok)).status_code for _ in range(11)]
        assert codes[-1] == 429
    out = redact_secret_json_fields(b'{"current_password_prehash":"aa11","new_password_prehash":"bb22"}')
    assert b"aa11" not in out and b"bb22" not in out


def test_admin_needs_role_and_https(app) -> None:
    storage = app.state.storage
    with TestClient(app, client=PUBLIC) as c:
        aid, tok = _register(c, "boss")
        _, player = _register(c, "player")
        paths = {
            "weather": {"weather": "snow"}, "rotate": {"enabled": True}, "event": {"end": True},
            "announce": {"body": "hi"}, "gift": {"simoleons": 5}, "points": {"account_id": aid, "delta": 5},
        }
        for p, b in paths.items():
            assert c.post(f"/private/admin/{p}", json=b, headers=HTTPS).status_code == 401, p
            assert c.post(f"/private/admin/{p}", json=b, headers=_h(player, **HTTPS)).status_code == 403, p
        storage.update_private_account(aid, role="dev")
        assert c.get("/private/admin/state", headers=_h(tok, **HTTPS)).status_code == 403
        storage.update_private_account(aid, role="admin")
        assert c.get("/private/admin/state", headers=_h(tok, **HTTPS)).status_code == 200
        assert c.get("/private/admin/state", headers=_h(tok)).json()["error"] == "https_required"
        # A token in the URL is not accepted here
        assert c.get(f"/private/admin/state?token={tok}", headers=HTTPS).status_code == 401
        assert c.get("/admin/accounts").status_code == 403  # the web admin stays private


def test_admin_controls(app) -> None:
    storage = app.state.storage
    with TestClient(app, client=LAN) as c:
        aid, tok = _register(c, "boss")
        pid, ptok = _register(c, "player")
        storage.update_private_account(aid, role="admin")
        post = lambda p, **b: c.post(f"/private/admin/{p}", json=b, headers=_h(tok))  # noqa: E731
        assert post("rotate", enabled=True, interval_minutes=15).json()["rotate"] == {"enabled": True, "interval_minutes": 15}
        r = post("weather", weather="stormy", time_of_day="night").json()
        assert r["world_weather"]["weather"] == "stormy" and not r["rotate"]["enabled"]
        assert c.get("/private/world").json()["world_weather"]["weather"] == "stormy"
        assert post("weather", weather="lava").status_code == 400
        assert post("weather", enabled=False).json()["world_weather"]["enabled"] is False
        assert post("event", end=True).status_code == 409
        assert post("event", template="blizzard_festival").json()["active_event"]["title"] == "Winter Blizzard Festival"
        assert post("event", end=True).json()["active_event"] is None
        before = next(p for p in c.get("/private/admin/state", headers=_h(tok)).json()["players"] if p["account_id"] == pid)
        after = next(p for p in post("points", account_id=pid, delta=75).json()["players"] if p["account_id"] == pid)
        assert after["playtime_points"] - before["playtime_points"] == 75
        assert post("points", account_id=999999, delta=1).status_code == 404
        assert post("gift").status_code == 400
        assert post("gift", simoleons=10**9).status_code == 422
        assert post("announce", body="Snow tonight!").json()["ok"]
        bodies = []
        for _ in range(4):
            ann = c.get("/private/me", headers=_h(ptok)).json().get("announcement") or {}
            bodies.append(str(ann.get("body") or ann.get("html_body") or ""))
        assert any("Snow tonight!" in b for b in bodies)


def test_https_is_recognised_behind_cloudflare_and_nginx():
    from starlette.requests import Request

    from sfp_server.private.ingame_admin import is_secure_request

    def secure(**headers: str) -> bool:
        raw = [(k.replace("_", "-").encode(), v.encode()) for k, v in headers.items()]
        return is_secure_request(Request({
            "type": "http", "method": "GET", "path": "/", "query_string": b"", "scheme": "http",
            "server": ("fp.idobyte.com", 80), "client": ("8.8.8.8", 0), "headers": raw,
        }))

    assert secure(x_forwarded_proto="http", cf_visitor='{"scheme":"https"}')
    assert not secure(x_forwarded_proto="http", cf_visitor='{"scheme":"http"}')
    assert not secure(x_forwarded_proto="http")
