#!/usr/bin/env python3
"""Idempotent live migration tool: SQLite (data/sfp_server.db) -> PostgreSQL 16."""

from __future__ import annotations

import argparse
from pathlib import Path
import secrets
import sqlite3
import sys
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from sfp_server.storage import ServerStorage

MIGRATION_TABLES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("synergy_devices", ("device_key",)),
    ("cloudcell_members", ("member_id",)),
    ("adhoc_gifts", ("id",)),
    ("in_game_messages", ("id",)),
    ("cloud_saves", ("id",)),
    ("saved_towns", ("id",)),
    ("private_accounts", ("account_id",)),
    ("admin_users", ("id",)),
    ("admin_sessions", ("token_hash",)),
    ("plugins", ("plugin_id",)),
    ("store_purchases", ("id",)),
    ("store_price_overrides", ("product_id",)),
    ("traffic_log", ("id",)),
    ("leaderboard_stats", ("member_id",)),
    ("server_kv", ("key",)),
    ("in_game_message_deliveries", ("msg_id", "member_id")),
    ("member_client_keys", ("client_key",)),
    ("community_events", ("id",)),
    ("player_achievements", ("account_id", "achievement_id")),
    ("architect_submissions", ("id",)),
    ("architect_votes", ("submission_id", "account_id")),
)


def _normalize_val(v: Any) -> Any:
    if isinstance(v, memoryview):
        return bytes(v)
    if isinstance(v, str) and "\x00" in v:
        # PostgreSQL TEXT columns reject NUL bytes
        return v.replace("\x00", "")
    return v


def migrate_sqlite_to_postgres(
    sqlite_path: Path,
    pg_url: str,
    *,
    promote_admins: tuple[str, ...] = (),
    master_username: str = "admin",
    master_password: str | None = None,
) -> dict[str, Any]:
    if not sqlite_path.is_file():
        raise FileNotFoundError(f"SQLite database not found: {sqlite_path}")
    if not pg_url.strip().lower().startswith("postgres"):
        raise ValueError("pg_url must be a postgresql:// connection string")

    pg_storage = ServerStorage(sqlite_path, database_url=pg_url)
    src = sqlite3.connect(f"file:{sqlite_path}?mode=ro", uri=True, timeout=30.0)
    src.row_factory = sqlite3.Row

    counts: dict[str, tuple[int, int]] = {}
    try:
        src_tables = {
            str(r["name"])
            for r in src.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }

        with pg_storage._lock, pg_storage._conn:
            for tbl, conflict_cols in MIGRATION_TABLES:
                if tbl not in src_tables:
                    pg_cnt = int(
                        pg_storage._conn.execute(
                            f"SELECT COUNT(*) AS c FROM {tbl}"
                        ).fetchone()["c"]
                    )
                    counts[tbl] = (0, pg_cnt)
                    continue

                src_cols = [
                    str(r["name"])
                    for r in src.execute(f"PRAGMA table_info({tbl})").fetchall()
                ]
                pg_cols = pg_storage._conn.table_columns(tbl)
                cols = [c for c in src_cols if c in pg_cols]
                rows = src.execute(
                    f"SELECT {', '.join(cols)} FROM {tbl}"
                ).fetchall()
                src_cnt = len(rows)

                if src_cnt > 0:
                    col_list = ", ".join(cols)
                    placeholders = ", ".join(["?"] * len(cols))
                    conflict_target = ", ".join(conflict_cols)
                    sql = (
                        f"INSERT INTO {tbl} ({col_list}) VALUES ({placeholders}) "
                        f"ON CONFLICT ({conflict_target}) DO NOTHING"
                    )
                    batch = [tuple(_normalize_val(r[c]) for c in cols) for r in rows]
                    pg_storage._conn.executemany(sql, batch)

                pg_cnt = int(
                    pg_storage._conn.execute(
                        f"SELECT COUNT(*) AS c FROM {tbl}"
                    ).fetchone()["c"]
                )
                counts[tbl] = (src_cnt, pg_cnt)
                if pg_cnt < src_cnt:
                    raise RuntimeError(
                        f"Row count mismatch for {tbl}: sqlite={src_cnt} > postgres={pg_cnt}"
                    )

        with pg_storage._lock:
            pg_storage._conn.sync_sequences((
                ("cloudcell_members", "member_id"),
                ("adhoc_gifts", "id"),
                ("in_game_messages", "id"),
                ("cloud_saves", "id"),
                ("saved_towns", "id"),
                ("private_accounts", "account_id"),
                ("admin_users", "id"),
                ("store_purchases", "id"),
                ("traffic_log", "id"),
                ("community_events", "id"),
                ("architect_submissions", "id"),
            ))

        # Promote specified private accounts to 'admin' role (leave others untouched / default 'player')
        promoted: list[str] = []
        accts_by_lower = {
            str(a.get("username") or "").strip().lower(): a
            for a in pg_storage.list_private_accounts()
        }
        for uname in promote_admins:
            clean = uname.strip().lower()
            if not clean:
                continue
            acct = accts_by_lower.get(clean)
            if acct is not None:
                pg_storage.update_private_account(int(acct["account_id"]), role="admin")
                promoted.append(clean)

        created_pw = ""
        if master_username:
            pw_to_set = master_password or secrets.token_urlsafe(18)
            existing_cnt = pg_storage.count_admin_users()
            if existing_cnt == 0:
                pg_storage.ensure_admin_user(master_username, pw_to_set, role="admin")
                created_pw = pw_to_set
            elif master_password:
                pg_storage.ensure_admin_user(master_username, pw_to_set, role="admin")
                pg_storage.set_admin_password(master_username, master_password)
                created_pw = master_password

        return {
            "counts": counts,
            "promoted_admins": promoted,
            "master_username": master_username,
            "master_password": created_pw,
        }
    finally:
        src.close()
        pg_storage.close()


def _read_database_url_from_env_file(path: Path) -> str:
    if not path.is_file():
        return ""
    for line in path.read_text(encoding="utf-8").splitlines():
        s = line.strip()
        if not s or s.startswith("#") or "=" not in s:
            continue
        k, _, v = s.partition("=")
        if k.strip() == "SFP_DATABASE_URL":
            return v.strip().strip('"').strip("'")
    return ""


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--sqlite-path", type=Path, default=REPO_ROOT / "data" / "sfp_server.db")
    ap.add_argument("--pg-url", default="")
    ap.add_argument("--promote-admin", action="append", default=[], help="Private account to make an admin (repeatable)")
    ap.add_argument("--master-user", default="admin")
    ap.add_argument("--master-password", default="")
    ap.add_argument("--write-creds-file", type=Path, default=REPO_ROOT / ".admin_master_credentials.txt")
    args = ap.parse_args()

    pg_url = (
        args.pg_url.strip()
        or _read_database_url_from_env_file(REPO_ROOT / ".env")
        or _read_database_url_from_env_file(REPO_ROOT / ".env.pending")
    )
    if not pg_url:
        print("ERROR: No PostgreSQL URL supplied and none found in .env / .env.pending", file=sys.stderr)
        return 1

    res = migrate_sqlite_to_postgres(
        args.sqlite_path,
        pg_url,
        promote_admins=tuple(args.promote_admin),
        master_username=args.master_user,
        master_password=(args.master_password or None),
    )

    print("=== SQLite -> PostgreSQL 16 Migration Parity ===")
    for tbl, (sc, pc) in res["counts"].items():
        status = "OK" if pc >= sc else "FAIL"
        print(f"  {tbl:30s} sqlite={sc:6d}  postgres={pc:6d}  [{status}]")
    print(f"Promoted admin accounts: {res['promoted_admins']}")
    if res["master_password"]:
        args.write_creds_file.write_text(
            f"Admin Master Credentials\nUsername: {res['master_username']}\nPassword: {res['master_password']}\n",
            encoding="utf-8",
        )
        args.write_creds_file.chmod(0o600)
        print(f"Master user '{res['master_username']}' configured (saved to {args.write_creds_file.name}).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
