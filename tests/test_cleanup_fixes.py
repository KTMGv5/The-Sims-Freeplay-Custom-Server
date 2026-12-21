"""Bugs found during the December 2026 cleanup."""

from __future__ import annotations

import time
from pathlib import Path

from sfp_server.cdn.game_tweaks import _read_manifest_meta
from sfp_server.cdn.sbin import build_datapush_manifest_sb
from sfp_server.cloudcell.save_editor import create_save_snapshot, list_save_snapshots
from sfp_server.community import evaluate_achievements
from sfp_server.scheduler import claim_daily_reward
from sfp_server.storage import ServerStorage
from tools.migrate_sqlite_to_postgres import MIGRATION_TABLES


def test_daily_streak_unlocks_achievement(tmp_path: Path) -> None:
    st = ServerStorage(tmp_path / "s.db")
    try:
        acct = st.register_private_account(username="streaker", password="secret123", display_name="S")
        aid = int(acct["account_id"])
        now = time.time()
        for back in (2, 1, 0):
            unlocked = {a["id"] for a in evaluate_achievements(st, aid)["catalog"] if a.get("unlocked")}
            assert "streak_3" not in unlocked
            assert claim_daily_reward(st, aid, now_ts=now - back * 86400)[0]
        unlocked = {a["id"] for a in evaluate_achievements(st, aid)["catalog"] if a.get("unlocked")}
        assert "streak_3" in unlocked and "streak_7" not in unlocked
    finally:
        st.close()


def test_deleting_an_account_renames_its_member_key(tmp_path: Path) -> None:
    st = ServerStorage(tmp_path / "s.db")
    try:
        acct = st.register_private_account(username="Gone", password="secret123", display_name="G")
        assert st.delete_private_account(int(acct["account_id"]))
        keys = [r["client_key"] for r in st._conn.execute("SELECT client_key FROM cloudcell_members").fetchall()]
        assert keys == [f"deleted:{acct['member_id']}:gone"]
    finally:
        st.close()


def test_snapshot_labels_keep_underscores(tmp_path: Path) -> None:
    create_save_snapshot(tmp_path, 100001, "ios_compat", b"x", label="pre_edit")
    (item,) = list_save_snapshots(tmp_path, 100001)
    assert (item["slot_key"], item["label"]) == ("ios_compat", "pre_edit")


def test_manifest_without_asset_lists(tmp_path: Path) -> None:
    p = tmp_path / "manifest_400"
    p.write_bytes(build_datapush_manifest_sb([]))
    assert _read_manifest_meta(p)[1] == []


def test_migration_covers_every_table(tmp_path: Path) -> None:
    st = ServerStorage(tmp_path / "s.db")
    try:
        rows = st._conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'").fetchall()
        assert {r["name"] for r in rows} == {t for t, _ in MIGRATION_TABLES}
    finally:
        st.close()
