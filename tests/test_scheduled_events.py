"""Scheduled community events, and database transactions keeping one PostgreSQL connection."""

from __future__ import annotations

import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from sfp_server import community, db_backend
from sfp_server.app import create_app
from sfp_server.community import get_active_pt_multiplier, sync_active_community_events
from sfp_server.storage import ServerStorage
from tests.conftest import make_settings


def _shift(st: ServerStorage, event_id: int, seconds: float) -> None:
    """Move an event's time window, as if that much time had passed."""
    with st._lock, st._conn:
        st._conn.execute(
            "UPDATE community_events SET starts_at = starts_at - ?, ends_at = ends_at - ? WHERE id = ?",
            (seconds, seconds, event_id),
        )


def test_scheduled_event_starts_and_ends_by_itself(tmp_path: Path) -> None:
    cfg = make_settings(tmp_path)
    app = create_app(cfg)
    with TestClient(app) as client:
        st: ServerStorage = app.state.storage
        start = time.time() + 7200
        ev = client.post(
            "/admin/events", json={"template": "blizzard_festival", "starts_at": start, "duration_hours": 3}
        ).json()["event"]
        assert ev["scheduled"] is True and ev["active"] is False
        assert ev["starts_at"] == pytest.approx(start) and ev["ends_at"] == pytest.approx(start + 3 * 3600)
        assert [e["id"] for e in client.get("/private/community/overview").json()["upcoming_events"]] == [ev["id"]]

        assert sync_active_community_events(st, cfg) is None
        assert get_active_pt_multiplier(st) == 1.0

        _shift(st, ev["id"], 7201)
        assert sync_active_community_events(st, cfg)["action"] == "started"
        assert get_active_pt_multiplier(st) == 2.0
        assert client.get("/private/world").json()["world_weather"]["weather"] == "snow_xmas"
        assert client.get("/private/community/overview").json()["upcoming_events"] == []

        _shift(st, ev["id"], 3 * 3600)
        assert sync_active_community_events(st, cfg)["action"] == "ended"
        assert client.get("/private/world").json()["world_weather"]["enabled"] is False
        assert sync_active_community_events(st, cfg) is None  # doesn't start again


def test_scheduled_event_replaces_running_one_and_ended_ones_stay_off(tmp_path: Path) -> None:
    cfg = make_settings(tmp_path)
    app = create_app(cfg)
    with TestClient(app) as client:
        st: ServerStorage = app.state.storage
        first = client.post("/admin/events", json={"title": "First"}).json()["event"]
        assert first["active"] is True
        second = client.post("/admin/events", json={"title": "Second", "starts_at": time.time() + 60}).json()["event"]
        idle = client.post("/admin/events", json={"title": "Idle", "activate_now": False}).json()["event"]
        _shift(st, second["id"], 61)
        assert sync_active_community_events(st, cfg)["event"]["id"] == second["id"]
        client.post(f"/admin/events/{second['id']}/end")
        assert sync_active_community_events(st, cfg) is None
        assert idle["scheduled"] is False and st.get_active_community_event() is None

        # An old event started again by hand gets a new time window of the same length
        _shift(st, first["id"], 30 * 86400)
        again = client.post(f"/admin/events/{first['id']}/activate").json()["event"]
        assert again["ends_at"] - time.time() == pytest.approx(48 * 3600, abs=5)
        assert sync_active_community_events(st, cfg) is None

        for bad in ({"starts_at": time.time() - 86400}, {"starts_at": time.time() + 400 * 86400}, {"duration_hours": 9999}):
            assert client.post("/admin/events", json={"title": "Bad", **bad}).status_code == 400


def test_event_game_preset_is_undone_afterwards(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    applied: list[str] = []
    monkeypatch.setattr(community, "_apply_game_tweaks", lambda _cfg, tweaks: applied.append(tweaks["preset"]))
    cfg = make_settings(tmp_path)
    app = create_app(cfg)
    with TestClient(app) as client:
        app.state.storage.set_kv("game_tweaks_config", '{"preset": "classic"}')
        ev = client.post("/admin/events", json={"title": "Sandbox", "tweak_preset": "sandbox"}).json()["event"]
        client.post(f"/admin/events/{ev['id']}/end")
        assert applied == ["sandbox", "classic"]
        ev = client.post("/admin/events", json={"title": "Sandbox 2", "tweak_preset": "sandbox"}).json()["event"]
        client.post("/admin/events", json={"title": "Plain"})
        assert applied[2:] == ["sandbox", "classic"]
        ev = client.post(f"/admin/events/{ev['id']}/activate").json()["event"]
        assert client.delete(f"/admin/events/{ev['id']}").status_code == 200
        assert applied[4:] == ["sandbox", "classic"]


class _FakePg:
    """Just enough of a psycopg connection; `fail` makes the next statement lose the connection."""

    def __init__(self) -> None:
        self.closed, self.fail, self.log = False, False, []

    def execute(self, sql: str, _params: tuple = ()) -> None:
        if self.fail:
            self.closed = True
            raise db_backend.psycopg.OperationalError("gone")
        self.log.append(sql)

    def commit(self) -> None:
        self.log.append("commit")

    def rollback(self) -> None:
        self.log.append("rollback")

    def close(self) -> None:
        self.closed = True


def test_postgres_connection_is_kept_and_only_safely_retried(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pytest.importorskip("psycopg")
    conns: list[_FakePg] = []
    monkeypatch.setattr(db_backend.DBConnection, "_connect_pg", lambda _self: conns.append(_FakePg()) or conns[-1])
    db = db_backend.DBConnection(tmp_path / "x.db", database_url="postgresql://unused")
    for _ in range(3):
        with db:
            db.execute("A")
    assert len(conns) == 1 and conns[0].log == ["A", "commit"] * 3
    with pytest.raises(ValueError), db:
        db.execute("B")
        raise ValueError
    assert conns[0].log[-2:] == ["B", "rollback"]

    conns[0].fail = True  # dropped while idle: reconnect and carry on
    with db:
        db.execute("C")
        assert len(conns) == 2
        with db:
            db.execute("D")
        db.execute("E")
        conns[1].fail = True  # dropped halfway: the caller must see it, not a half-done write
        with pytest.raises(db_backend.psycopg.OperationalError):
            db.execute("F")
        db_closed = conns[1].closed
        assert db_closed and len(conns) == 2
        conns[1].closed = False
    assert conns[1].log == ["C", "D", "commit", "E", "commit"]
