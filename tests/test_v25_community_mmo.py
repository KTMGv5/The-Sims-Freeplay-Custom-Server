"""v2.5.0 tests: Live Community Events, Auto-Evaluated Achievements & Titles, Architect Showcase & PG16 parity."""

from __future__ import annotations

from pathlib import Path
import secrets
import time
from urllib.parse import quote_plus

from fastapi.testclient import TestClient
import pytest

from sfp_server.app import create_app
from sfp_server.community import ACHIEVEMENT_CATALOG, evaluate_achievements, sync_active_community_events
from sfp_server.scheduler import claim_daily_reward
from sfp_server.storage import ServerStorage
from tests.conftest import make_settings


def test_community_events_multiplier_weather_and_expiry(tmp_path: Path) -> None:
    cfg = make_settings(
        tmp_path,
        routing_mode="multi_domain",
        playtime_points_per_minute=10,
        playtime_starter_points=100,
    )
    app = create_app(cfg)
    with TestClient(app) as client:
        st: ServerStorage = app.state.storage
        reg = client.post(
            "/private/register",
            json={"username": "evplayer", "password": "secret-password-123"},
        ).json()["account"]
        tok = reg["auth_token"]

        # 1. Standard heartbeat earns 1.0x (10 PT / 60s)
        hb1 = client.post("/private/heartbeat", json={"token": tok, "elapsed_sec": 60}).json()
        assert hb1["pt_multiplier"] == 1.0
        assert hb1["earned_points"] == 10
        assert hb1["playtime_points"] == 110

        # 2. Launch template event (Winter Blizzard Festival: snow_xmas + 2.0x PT)
        ev_resp = client.post(
            "/admin/events",
            json={"template": "blizzard_festival", "activate_now": True},
        )
        assert ev_resp.status_code == 200
        ev = ev_resp.json()["event"]
        assert ev["active"] is True
        assert ev["pt_multiplier"] == 2.0

        # World weather & broadcast announcement synced automatically
        w = client.get("/private/world").json()
        assert w["world_weather"]["enabled"] is True
        assert w["world_weather"]["weather"] == "snow_xmas"

        # 3. Backdate last_heartbeat_at so second heartbeat earns full 60s at 2.0x event rate (20 PT)
        with st._lock, st._conn:
            st._conn.execute("UPDATE private_accounts SET last_heartbeat_at = ? WHERE account_id = ?", (time.time() - 120, int(reg["account_id"])))
        hb2 = client.post("/private/heartbeat", json={"token": tok, "elapsed_sec": 60}).json()
        assert hb2["pt_multiplier"] == 2.0
        assert hb2["points_per_minute"] == 20
        assert hb2["earned_points"] == 20
        assert hb2["playtime_points"] == 130
        assert hb2["active_event"]["title"] == "Winter Blizzard Festival"

        # 4. Ending event restores 1.0x rate and turns off server weather override
        assert client.post(f"/admin/events/{ev['id']}/end").status_code == 200
        with st._lock, st._conn:
            st._conn.execute("UPDATE private_accounts SET last_heartbeat_at = ? WHERE account_id = ?", (time.time() - 120, int(reg["account_id"])))
        hb3 = client.post("/private/heartbeat", json={"token": tok, "elapsed_sec": 60}).json()
        assert hb3["pt_multiplier"] == 1.0
        assert hb3["earned_points"] == 10
        assert client.get("/private/world").json()["world_weather"]["enabled"] is False

        # 5. Expired event auto-ends via sync_active_community_events
        expired = st.create_community_event(
            slug="past-fest",
            title="Past Festival",
            weather="stormy",
            pt_multiplier=3.0,
            starts_at=time.time() - 7200,
            ends_at=time.time() - 60,
            active=True,
        )
        sync_res = sync_active_community_events(st, cfg)
        assert sync_res is not None and sync_res["action"] == "ended"
        assert st.get_active_community_event() is None
        assert client.delete(f"/admin/events/{expired['id']}").status_code == 200


def test_achievements_titles_architect_showcase_and_stealth_hub(tmp_path: Path) -> None:
    cfg = make_settings(
        tmp_path,
        routing_mode="multi_domain",
        playtime_starter_points=250,
        admin_auth_enabled=True,
        admin_portal_path="/_sfp_master",
    )
    app = create_app(cfg)
    with TestClient(app) as client:
        st: ServerStorage = app.state.storage
        st.ensure_admin_user("admin", "MasterPass!23", role="admin")

        # 1. Public /community returns 200, contains zero /admin links, and /tweak links /community
        comm_html = client.get("/community").text
        assert "SimTown Community Hub" in comm_html
        assert "/admin" not in comm_html
        assert 'href="/community"' in client.get("/tweak").text

        # 2. Register two accounts: builder + voter
        b_acct = client.post(
            "/private/register",
            json={"username": "builder", "password": "secret-password-123"},
        ).json()["account"]
        b_tok = b_acct["auth_token"]
        b_id = int(b_acct["account_id"])
        b_mid = int(b_acct["member_id"])

        v_acct = client.post(
            "/private/register",
            json={"username": "voter", "password": "secret-password-123"},
        ).json()["account"]
        v_tok = v_acct["auth_token"]

        # 3. Record cloud save, daily claim, and town value >= 100k, then evaluate achievements
        st.upsert_cloud_save(member_id=b_mid, slot_key="slot1", file_path="/tmp/s.sav", size_bytes=10, md5_hex="abc")
        st.upsert_leaderboard_stat(b_mid, 150000, 1, 1)
        claim_daily_reward(st, b_id)

        ach1 = client.get(f"/private/achievements?token={b_tok}").json()
        assert ach1["ok"] is True
        unlocked_ids = {a["achievement_id"] for a in ach1["unlocked"]}
        assert {"first_login", "cloud_backup", "town_tycoon"} <= unlocked_ids
        assert "Tycoon" in ach1["unlocked_titles"]
        pts_after_ach1 = int(ach1["account"]["playtime_points"])
        # Evaluating a second time must NOT double-credit achievement points
        ach2 = client.get(f"/private/achievements?token={b_tok}").json()
        assert ach2["newly_unlocked"] == []
        assert int(ach2["account"]["playtime_points"]) == pts_after_ach1

        # 4. Equip unlocked title vs unearned title
        assert client.post(
            "/private/achievements/title",
            json={"token": b_tok, "title": "Legend"},
        ).status_code == 400
        eq = client.post(
            "/private/achievements/title",
            json={"token": b_tok, "title": "Tycoon"},
        )
        assert eq.status_code == 200 and eq.json()["account"]["active_title"] == "Tycoon"

        # 5. Architect lot submission -> admin approval unlocks architect_featured (+400 PT) -> 1 vote per account
        sub = client.post(
            "/private/architect/submit",
            json={"token": b_tok, "lot_name": "Cliffside Villa", "style_tag": "modern", "description": "Ocean view"},
        ).json()["submission"]
        assert sub["status"] == "pending"

        # Pending lots cannot be voted on yet
        assert client.post(f"/private/architect/{sub['id']}/vote", json={"token": v_tok}).status_code == 404

        # Log into Master gate to moderate
        assert client.post("/_sfp_master/login", json={"username": "admin", "password": "MasterPass!23"}).status_code == 200
        rev = client.patch(
            f"/admin/architect-submissions/{sub['id']}",
            json={"status": "featured", "admin_note": "Awesome build!"},
        ).json()
        assert rev["submission"]["status"] == "featured"
        assert any(a["id"] == "architect_featured" for a in rev["newly_unlocked"])

        # Voter votes once (added=True, votes=1), second vote from same voter is idempotent (added=False, votes=1)
        v1 = client.post(f"/private/architect/{sub['id']}/vote", json={"token": v_tok}).json()
        assert v1 == {"ok": True, "added": True, "votes": 1}
        v2 = client.post(f"/private/architect/{sub['id']}/vote", json={"token": v_tok}).json()
        assert v2 == {"ok": True, "added": False, "votes": 1}

        # Community overview shows featured build, equipped title, and leaderboard
        ov = client.get("/private/community/overview").json()
        assert ov["architect_homes"][0]["votes"] == 1
        assert any(r.get("active_title") == "Tycoon" for r in ov["town_leaderboard"])
        assert len(client.get("/admin/achievements/overview").json()["catalog"]) == len(ACHIEVEMENT_CATALOG)


def test_postgresql16_community_schema_parity() -> None:
    env_file = Path(__file__).resolve().parent.parent / ".env"
    pg_url = ""
    if env_file.is_file():
        for line in env_file.read_text(encoding="utf-8").splitlines():
            if line.strip().startswith("SFP_DATABASE_URL="):
                pg_url = line.split("=", 1)[1].strip().strip('"').strip("'")
                break
    if not pg_url:
        pytest.skip("SFP_DATABASE_URL not configured in .env")

    import psycopg

    schema_name = f"sfp_comm_{secrets.token_hex(4)}"
    sep = "&" if "?" in pg_url else "?"
    opts = quote_plus(f"-csearch_path={schema_name}")
    scoped_url = f"{pg_url}{sep}options={opts}"

    with psycopg.connect(pg_url, autocommit=True) as admin_conn:
        admin_conn.execute(f"CREATE SCHEMA {schema_name}")

    try:
        st = ServerStorage(Path("/tmp/unused_pg_comm.db"), database_url=scoped_url)
        try:
            acct = st.register_private_account(username="pgbuilder", password="secret-pg-password", display_name="PG Builder")
            aid = int(acct["account_id"])
            ev = st.create_community_event(slug="pg-fest", title="PG Fest", pt_multiplier=2.5, active=True)
            assert st.get_active_community_event()["id"] == ev["id"]

            sub = st.create_architect_submission(account_id=aid, member_id=acct["member_id"], builder_name="PG Builder", lot_name="PG Manor")
            st.update_architect_submission(int(sub["id"]), status="featured")
            added, votes = st.vote_architect_submission(int(sub["id"]), aid)
            assert added is True and votes == 1

            ev_res = evaluate_achievements(st, aid)
            assert any(a["achievement_id"] == "architect_featured" for a in ev_res["unlocked"])
            st.set_account_active_title(aid, "Architect")
            assert st.get_private_account_by_token(acct["auth_token"])["active_title"] == "Architect"
        finally:
            st.close()
    finally:
        with psycopg.connect(pg_url, autocommit=True) as admin_conn:
            admin_conn.execute(f"DROP SCHEMA IF EXISTS {schema_name} CASCADE")
