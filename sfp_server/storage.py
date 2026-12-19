"""Database persistence for Synergy IDs, Cloudcell members, Admin Master Auth, and Plugins."""

from __future__ import annotations

import base64
from collections import deque
import hashlib
import hmac
import html as _html
import json
import logging
import re
import secrets
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

from sfp_server.db_backend import DBConnection

logger = logging.getLogger("sfp.storage")

_TOKEN_QS_RE = re.compile(r"(^|&)(token|auth_token)=([^&]*)", re.IGNORECASE)
VALID_ACCOUNT_ROLES: tuple[str, ...] = ("player", "dev", "admin")
_PBKDF2_ROUNDS_ADMIN = 260_000

# Client-side login hashing (Core 2.6.4+). The client sends this instead of the typed password,
# so the password itself never crosses the network (the public server is plain http).
# PBKDF2-HMAC-SHA1 so every client can compute it: iOS CommonCrypto and any Android version.
LOGIN_PREHASH_SALT_PREFIX = "sfp-login-v1:"
LOGIN_PREHASH_ROUNDS = 10_000
_LOGIN_PREHASH_RE = re.compile(r"^[0-9a-f]{64}$")
_STORED_V2_PREFIX = "v2$"


def login_prehash(username: str, password: str) -> str:
    """The hash a 2.6.4+ client sends in place of the password (64 lowercase hex chars)."""
    salt = (LOGIN_PREHASH_SALT_PREFIX + (username or "").strip().lower()).encode("utf-8")
    return hashlib.pbkdf2_hmac("sha1", (password or "").encode("utf-8"), salt, LOGIN_PREHASH_ROUNDS, 32).hex()


def is_login_prehash(value: str) -> bool:
    return bool(_LOGIN_PREHASH_RE.match(value or ""))


_SECRET_JSON_FIELD_RE = re.compile(
    rb'("(?:(?:new_|current_|old_)?password(?:_prehash)?)"\s*:\s*")((?:[^"\\]|\\.)*)("?)',
    re.IGNORECASE,
)


def redact_secret_json_fields(body: bytes) -> bytes:
    """Blank password fields in a (possibly truncated) JSON request body before it is logged."""
    if not body or b"assword" not in body:
        return body
    return _SECRET_JSON_FIELD_RE.sub(lambda m: m.group(1) + b"REDACTED" + m.group(3), body)


def hash_password_b64(password: str) -> str:
    """Hash a password using PBKDF2-HMAC-SHA256 with URL-safe base64 salt + digest."""
    if not password or len(password) < 4:
        raise ValueError("Password must be at least 4 characters.")
    salt = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, _PBKDF2_ROUNDS_ADMIN)
    b64_salt = base64.urlsafe_b64encode(salt).decode("ascii")
    b64_dk = base64.urlsafe_b64encode(dk).decode("ascii")
    return f"pbkdf2_sha256${_PBKDF2_ROUNDS_ADMIN}${b64_salt}${b64_dk}"


def verify_password_b64(password: str, stored: str) -> bool:
    """Verify a password against a `pbkdf2_sha256$<rounds>$<b64_salt>$<b64_digest>` string."""
    try:
        scheme, rounds_str, b64_salt, b64_dk = (stored or "").split("$", 3)
        if scheme != "pbkdf2_sha256":
            return False
        rounds = int(rounds_str)
        if rounds < 10_000:
            return False
        salt = base64.urlsafe_b64decode(b64_salt.encode("ascii"))
        expected = base64.urlsafe_b64decode(b64_dk.encode("ascii"))
    except (ValueError, TypeError):
        return False
    actual = hashlib.pbkdf2_hmac("sha256", (password or "").encode("utf-8"), salt, rounds)
    return hmac.compare_digest(expected, actual)


def _redact_query_tokens(query: str) -> str:
    """Mask bearer tokens inside query strings before persisting traffic logs."""
    if not query or "token=" not in query.lower():
        return query
    return _TOKEN_QS_RE.sub(lambda m: f"{m.group(1)}{m.group(2)}=REDACTED", query)


def extract_playtime_receipt_token(raw: str) -> str | None:
    """Extract a ``sfp-pt-<hex>`` Playtime Store receipt token from any iOS encoding.

    Handles:
    - Plain UTF-8 token (``sfp-pt-...``)
    - iOS 6 ``[NSData description]`` hex format (``<7366702d 70742d...>``) and raw hex
    - Base64-encoded receipt data (iOS 7+/8 ``[NSBundle appStoreReceiptURL]``)
    """
    text = (raw or "").strip()
    if not text:
        return None

    m = re.search(r"sfp-pt-[0-9a-fA-F]+", text)
    if m:
        return m.group(0)

    # iOS 6 Nimble fallback formats `[SKPaymentTransaction transactionReceipt]` via
    # `[NSData description]` -> "<7366702d 70742d39 ...>"
    hex_clean = re.sub(r"[\s<>]", "", text)
    if len(hex_clean) >= 14 and len(hex_clean) % 2 == 0 and re.fullmatch(r"[0-9a-fA-F]+", hex_clean):
        try:
            decoded_hex = bytes.fromhex(hex_clean).decode("utf-8", errors="ignore")
            m = re.search(r"sfp-pt-[0-9a-fA-F]+", decoded_hex)
            if m:
                return m.group(0)
        except ValueError:
            pass

    # Base64-encoded receipt payload (iOS 7+/8)
    try:
        dec_b64 = base64.b64decode(text, validate=False).decode("utf-8", errors="ignore")
        m = re.search(r"sfp-pt-[0-9a-fA-F]+", dec_b64)
        if m:
            return m.group(0)
    except Exception:
        pass

    return None


class ServerStorage:
    """Thread-safe PostgreSQL 16 + SQLite 3 storage backend."""

    _TRAFFIC_MAX_ROWS = 10_000
    _TRAFFIC_KEEP_ROWS = 5_000

    def __init__(self, db_path: Path, *, database_url: str = "") -> None:
        self.db_path = db_path
        self.database_url = (database_url or "").strip()
        self._lock = threading.Lock()
        self._conn = DBConnection(self.db_path, database_url=self.database_url)
        self.db_backend: str = self._conn.backend
        self._traffic_queue: deque[tuple[Any, ...]] = deque(maxlen=10_000)
        self._traffic_lock = threading.Lock()
        self._traffic_wake = threading.Event()
        self._stop_event = threading.Event()
        self._closed = False
        self._init_schema()
        self._flush_count = 0
        self._traffic_thread = threading.Thread(
            target=self._traffic_flush_loop,
            name="sfp-traffic-flush",
            daemon=True,
        )
        self._traffic_thread.start()

    def export_backup(self, dest_dir: Path) -> str:
        """Create a consistent database backup (`sfp_server.db` or `sfp_private.sql`)."""
        self.flush_traffic_log(force=True)
        return self._conn.export_backup(dest_dir)

    def _init_schema(self) -> None:
        with self._lock:
            self._conn.execute_ddl(
                """
                CREATE TABLE IF NOT EXISTS synergy_devices (
                    device_key TEXT PRIMARY KEY,
                    ea_device_id TEXT NOT NULL,
                    ea_hardware_id TEXT NOT NULL,
                    anon_uid TEXT NOT NULL,
                    anon_user_token TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    last_seen REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS cloudcell_members (
                    member_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    client_key TEXT UNIQUE NOT NULL,
                    device_info TEXT,
                    display_name TEXT DEFAULT '',
                    notes TEXT DEFAULT '',
                    created_at REAL NOT NULL,
                    last_seen REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS adhoc_gifts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    member_id INTEGER NOT NULL,
                    gift_type INTEGER NOT NULL DEFAULT 1,
                    reward_spec TEXT NOT NULL,
                    title TEXT NOT NULL DEFAULT '',
                    message TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'pending',
                    created_at REAL NOT NULL,
                    delivered_at REAL,
                    claimed_at REAL
                );

                CREATE TABLE IF NOT EXISTS in_game_messages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    member_id INTEGER,
                    title TEXT NOT NULL DEFAULT '',
                    msg_token TEXT NOT NULL DEFAULT '',
                    html_body TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'pending',
                    created_at REAL NOT NULL,
                    delivered_at REAL
                );

                CREATE TABLE IF NOT EXISTS cloud_saves (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    member_id INTEGER NOT NULL,
                    slot_key TEXT NOT NULL,
                    file_path TEXT NOT NULL,
                    size_bytes INTEGER NOT NULL,
                    md5_hex TEXT NOT NULL,
                    device_name TEXT NOT NULL DEFAULT '',
                    uploaded_header TEXT NOT NULL DEFAULT '',
                    savegame_version TEXT NOT NULL DEFAULT '',
                    meta_json TEXT NOT NULL DEFAULT '{}',
                    updated_at REAL NOT NULL,
                    UNIQUE(member_id, slot_key)
                );

                CREATE TABLE IF NOT EXISTS saved_towns (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    member_id INTEGER NOT NULL,
                    name TEXT NOT NULL,
                    game TEXT NOT NULL,
                    file_name TEXT NOT NULL,
                    size_bytes INTEGER NOT NULL,
                    md5_hex TEXT NOT NULL,
                    auto INTEGER NOT NULL DEFAULT 0,
                    device_name TEXT NOT NULL DEFAULT '',
                    summary_json TEXT NOT NULL DEFAULT '{}',
                    meta_json TEXT NOT NULL DEFAULT '{}',
                    created_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_saved_towns_member ON saved_towns(member_id);

                CREATE TABLE IF NOT EXISTS private_accounts (
                    account_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    username TEXT NOT NULL,
                    username_lower TEXT UNIQUE NOT NULL,
                    display_name TEXT NOT NULL DEFAULT '',
                    password_salt TEXT NOT NULL,
                    password_hash TEXT NOT NULL,
                    auth_token TEXT UNIQUE NOT NULL,
                    member_id INTEGER,
                    playtime_seconds INTEGER NOT NULL DEFAULT 0,
                    playtime_points INTEGER NOT NULL DEFAULT 250,
                    role TEXT NOT NULL DEFAULT 'player',
                    last_heartbeat_at REAL,
                    created_at REAL NOT NULL,
                    last_login_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS admin_users (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    username TEXT NOT NULL,
                    username_lower TEXT UNIQUE NOT NULL,
                    password_hash TEXT NOT NULL,
                    role TEXT NOT NULL DEFAULT 'admin',
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS admin_sessions (
                    token_hash TEXT PRIMARY KEY,
                    admin_username TEXT NOT NULL,
                    role TEXT NOT NULL DEFAULT 'admin',
                    ip_addr TEXT NOT NULL DEFAULT '',
                    user_agent TEXT NOT NULL DEFAULT '',
                    created_at REAL NOT NULL,
                    expires_at REAL NOT NULL,
                    last_seen REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS plugins (
                    plugin_id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    version TEXT NOT NULL DEFAULT '1.0.0',
                    platform TEXT NOT NULL DEFAULT 'ios',
                    required_role TEXT NOT NULL DEFAULT 'player',
                    filename TEXT NOT NULL DEFAULT '',
                    description TEXT NOT NULL DEFAULT '',
                    enabled INTEGER NOT NULL DEFAULT 1,
                    sha256 TEXT NOT NULL DEFAULT '',
                    size_bytes INTEGER NOT NULL DEFAULT 0,
                    updated_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS store_purchases (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    account_id INTEGER,
                    member_id INTEGER,
                    product_id TEXT NOT NULL,
                    item_title TEXT NOT NULL DEFAULT '',
                    points_cost INTEGER NOT NULL DEFAULT 0,
                    receipt_token TEXT UNIQUE NOT NULL,
                    status TEXT NOT NULL DEFAULT 'purchased',
                    created_at REAL NOT NULL,
                    verified_at REAL
                );

                CREATE TABLE IF NOT EXISTS store_price_overrides (
                    product_id TEXT PRIMARY KEY,
                    points_cost INTEGER NOT NULL,
                    title TEXT NOT NULL DEFAULT '',
                    description TEXT NOT NULL DEFAULT '',
                    updated_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS traffic_log (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts REAL NOT NULL,
                    method TEXT NOT NULL,
                    host TEXT NOT NULL,
                    path TEXT NOT NULL,
                    query TEXT NOT NULL,
                    status_code INTEGER NOT NULL,
                    req_size INTEGER NOT NULL,
                    resp_size INTEGER NOT NULL,
                    note TEXT,
                    req_hex TEXT
                );

                CREATE TABLE IF NOT EXISTS leaderboard_stats (
                    member_id INTEGER PRIMARY KEY,
                    stat1 INTEGER NOT NULL DEFAULT 0,
                    stat2 INTEGER NOT NULL DEFAULT 0,
                    stat3 INTEGER NOT NULL DEFAULT 0,
                    updated_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS server_kv (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS in_game_message_deliveries (
                    msg_id INTEGER NOT NULL,
                    member_id INTEGER NOT NULL,
                    delivered_at REAL NOT NULL,
                    PRIMARY KEY (msg_id, member_id)
                );

                CREATE TABLE IF NOT EXISTS member_client_keys (
                    client_key TEXT PRIMARY KEY,
                    member_id INTEGER NOT NULL,
                    device_info TEXT NOT NULL DEFAULT '',
                    last_seen REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS community_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    slug TEXT UNIQUE NOT NULL,
                    title TEXT NOT NULL,
                    description TEXT NOT NULL DEFAULT '',
                    weather TEXT NOT NULL DEFAULT 'auto',
                    time_of_day TEXT NOT NULL DEFAULT 'auto',
                    tweak_preset TEXT NOT NULL DEFAULT '',
                    pt_multiplier REAL NOT NULL DEFAULT 1.0,
                    announcement TEXT NOT NULL DEFAULT '',
                    starts_at REAL NOT NULL,
                    ends_at REAL NOT NULL,
                    active INTEGER NOT NULL DEFAULT 0,
                    created_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS player_achievements (
                    account_id INTEGER NOT NULL,
                    achievement_id TEXT NOT NULL,
                    title TEXT NOT NULL,
                    reward_pt INTEGER NOT NULL DEFAULT 0,
                    unlocked_at REAL NOT NULL,
                    PRIMARY KEY (account_id, achievement_id)
                );

                CREATE TABLE IF NOT EXISTS architect_submissions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    account_id INTEGER NOT NULL,
                    member_id INTEGER,
                    builder_name TEXT NOT NULL,
                    lot_name TEXT NOT NULL,
                    description TEXT NOT NULL DEFAULT '',
                    style_tag TEXT NOT NULL DEFAULT 'modern',
                    save_slot_key TEXT NOT NULL DEFAULT '',
                    votes INTEGER NOT NULL DEFAULT 0,
                    status TEXT NOT NULL DEFAULT 'pending',
                    admin_note TEXT NOT NULL DEFAULT '',
                    created_at REAL NOT NULL,
                    reviewed_at REAL
                );

                CREATE TABLE IF NOT EXISTS architect_votes (
                    submission_id INTEGER NOT NULL,
                    account_id INTEGER NOT NULL,
                    created_at REAL NOT NULL,
                    PRIMARY KEY (submission_id, account_id)
                );

                CREATE INDEX IF NOT EXISTS idx_adhoc_gifts_member_status
                    ON adhoc_gifts(member_id, status);
                CREATE INDEX IF NOT EXISTS idx_in_game_messages_status_member
                    ON in_game_messages(status, member_id);
                CREATE INDEX IF NOT EXISTS idx_cloudcell_members_device_info
                    ON cloudcell_members(device_info);
                CREATE INDEX IF NOT EXISTS idx_synergy_devices_ea_device_id
                    ON synergy_devices(ea_device_id);
                CREATE INDEX IF NOT EXISTS idx_synergy_devices_hw_seen
                    ON synergy_devices(ea_hardware_id, last_seen);
                CREATE INDEX IF NOT EXISTS idx_private_accounts_member_id
                    ON private_accounts(member_id);
                CREATE INDEX IF NOT EXISTS idx_store_purchases_account_id
                    ON store_purchases(account_id);
                CREATE INDEX IF NOT EXISTS idx_leaderboard_stats_rank
                    ON leaderboard_stats(stat1 DESC, member_id ASC);
                CREATE INDEX IF NOT EXISTS idx_traffic_log_ts
                    ON traffic_log(ts DESC);
                CREATE INDEX IF NOT EXISTS idx_member_client_keys_member
                    ON member_client_keys(member_id);
                """
            )
            with self._conn:
                self._conn.execute(
                    """
                    INSERT INTO member_client_keys (client_key, member_id, device_info, last_seen)
                    SELECT client_key, member_id, COALESCE(device_info, ''), last_seen
                    FROM cloudcell_members
                    WHERE client_key != '' AND member_id > 0 AND member_id < 2147483647
                    ON CONFLICT DO NOTHING
                    """
                )
                # Safe migrations for pre-existing databases
                self._conn.add_column_if_missing("cloudcell_members", "display_name", "TEXT DEFAULT ''")
                self._conn.add_column_if_missing("cloudcell_members", "notes", "TEXT DEFAULT ''")
                self._conn.add_column_if_missing("private_accounts", "role", "TEXT NOT NULL DEFAULT 'player'")
                self._conn.add_column_if_missing("private_accounts", "active_title", "TEXT NOT NULL DEFAULT ''")
                # Ensure no two private_accounts share the same member_id before adding unique partial index
                dup_rows = self._conn.execute(
                    """
                    SELECT account_id FROM private_accounts
                    WHERE member_id IS NOT NULL AND account_id NOT IN (
                        SELECT MIN(account_id) FROM private_accounts
                        WHERE member_id IS NOT NULL GROUP BY member_id
                    )
                    """
                ).fetchall()
                for dr in dup_rows:
                    self._conn.execute(
                        "UPDATE private_accounts SET member_id = NULL WHERE account_id = ?",
                        (int(dr["account_id"]),),
                    )
                self._conn.execute(
                    "CREATE UNIQUE INDEX IF NOT EXISTS idx_private_accounts_member_id_uniq "
                    "ON private_accounts(member_id) WHERE member_id IS NOT NULL"
                )
                # Remove any bogus sentinel / overflow (>= 2^31-1) member IDs and repair private_accounts links
                self._conn.execute("DELETE FROM cloudcell_members WHERE member_id >= 2147483647")
                broken_accts = self._conn.execute(
                    "SELECT account_id, username, display_name FROM private_accounts WHERE member_id IS NULL OR member_id >= 2147483647"
                ).fetchall()
                if broken_accts:
                    now = time.time()
                    for ba in broken_accts:
                        fixed_mid = self._allocate_next_member_id_locked(100001)
                        user_lower = str(ba["username"]).lower()
                        self._conn.execute(
                            """
                            INSERT INTO cloudcell_members
                                (member_id, client_key, device_info, display_name, notes, created_at, last_seen)
                            VALUES (?, ?, ?, ?, ?, ?, ?)
                            """,
                            (
                                fixed_mid,
                                f"private_account:{fixed_mid}:{user_lower}",
                                f"private_account|{ba['username']}",
                                ba["display_name"] or ba["username"],
                                "Linked to Private Server Account",
                                now,
                                now,
                            ),
                        )
                        self._conn.execute(
                            "UPDATE private_accounts SET member_id = ? WHERE account_id = ?",
                            (fixed_mid, int(ba["account_id"])),
                        )
                        self._conn.execute(
                            "UPDATE cloudcell_members SET display_name = ? WHERE member_id = ? AND (display_name IS NULL OR display_name = '')",
                            (ba["display_name"] or ba["username"], fixed_mid),
                        )
                if self._conn.backend == "sqlite":
                    cur = self._conn.execute(
                        "SELECT COALESCE(MAX(member_id), 100000) AS mx FROM cloudcell_members WHERE member_id < 2147483647"
                    )
                    max_id = int(cur.fetchone()["mx"] or 100000)
                    self._conn.execute("DELETE FROM sqlite_sequence WHERE name = 'cloudcell_members'")
                    self._conn.execute(
                        "INSERT INTO sqlite_sequence(name, seq) VALUES ('cloudcell_members', ?)",
                        (max(100000, max_id),),
                    )
                    acct_cur = self._conn.execute(
                        "SELECT COALESCE(MAX(account_id), 200000) AS mx FROM private_accounts"
                    )
                    max_acct = int(acct_cur.fetchone()["mx"] or 200000)
                    self._conn.execute("DELETE FROM sqlite_sequence WHERE name = 'private_accounts'")
                    self._conn.execute(
                        "INSERT INTO sqlite_sequence(name, seq) VALUES ('private_accounts', ?)",
                        (max(200000, max_acct),),
                    )
                # Mark direct Playtime reward redemptions as verified so history badges stay green
                self._conn.execute(
                    """
                    UPDATE store_purchases
                    SET status = 'verified', verified_at = COALESCE(verified_at, created_at)
                    WHERE product_id LIKE 'sfp.reward.%' AND status = 'purchased'
                    """
                )
            if self._conn.backend == "postgresql":
                self._conn.sync_sequences(
                    [
                        ("cloudcell_members", "member_id"),
                        ("adhoc_gifts", "id"),
                        ("in_game_messages", "id"),
                        ("cloud_saves", "id"),
                        ("saved_towns", "id"),
                        ("private_accounts", "account_id"),
                        ("store_purchases", "id"),
                        ("traffic_log", "id"),
                        ("admin_users", "id"),
                        ("community_events", "id"),
                        ("architect_submissions", "id"),
                    ]
                )
            row_cnt = int(self._conn.execute("SELECT COUNT(*) AS cnt FROM traffic_log").fetchone()["cnt"])
            if row_cnt > self._TRAFFIC_MAX_ROWS:
                self._prune_traffic_locked()

    def _prune_traffic_locked(self) -> None:
        """Retain the newest `_TRAFFIC_KEEP_ROWS` rows in `traffic_log` (caller holds `_lock`)."""
        with self._conn:
            self._conn.execute(
                """
                DELETE FROM traffic_log
                WHERE id NOT IN (
                    SELECT id FROM traffic_log ORDER BY id DESC LIMIT ?
                )
                """,
                (self._TRAFFIC_KEEP_ROWS,),
            )

    def _traffic_flush_loop(self) -> None:
        while not self._stop_event.is_set() and not self._closed:
            self._traffic_wake.wait(timeout=0.25)
            self._traffic_wake.clear()
            try:
                self.flush_traffic_log()
            except Exception:
                logger.exception("Traffic flush failed")

    def flush_traffic_log(self, *, force: bool = False) -> None:
        """Flush queued traffic rows into storage in one batch transaction."""
        with self._traffic_lock:
            if not self._traffic_queue:
                return
            batch = list(self._traffic_queue)
            self._traffic_queue.clear()
        with self._lock:
            if self._closed and not force:
                return
            with self._conn:
                self._conn.executemany(
                    """
                    INSERT INTO traffic_log
                        (ts, method, host, path, query, status_code, req_size, resp_size, note, req_hex)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    batch,
                )
            self._flush_count += 1
            if self._flush_count % 200 == 0:
                cnt = int(self._conn.execute("SELECT COUNT(*) AS cnt FROM traffic_log").fetchone()["cnt"])
                if cnt > self._TRAFFIC_MAX_ROWS:
                    self._prune_traffic_locked()

    def close(self) -> None:
        self._stop_event.set()
        self._traffic_wake.set()
        if hasattr(self, "_traffic_thread") and self._traffic_thread.is_alive():
            self._traffic_thread.join(timeout=2.0)
        self.flush_traffic_log(force=True)
        with self._lock:
            if not self._closed:
                self._closed = True
                self._conn.close()

    # ------------------------------------------------------------------
    # Synergy identity management
    # ------------------------------------------------------------------
    def get_or_create_synergy_device(
        self,
        device_key: str,
        preferred_device_id: str | None = None,
        preferred_uid: str | None = None,
        preferred_hw_id: str | None = None,
    ) -> dict[str, str]:
        now = time.time()
        norm_key = (device_key or "default-ios-device").strip()
        with self._lock, self._conn:
            row = self._conn.execute(
                "SELECT * FROM synergy_devices WHERE device_key = ?", (norm_key,)
            ).fetchone()
            if row is not None:
                self._conn.execute(
                    "UPDATE synergy_devices SET last_seen = ? WHERE device_key = ?",
                    (now, norm_key),
                )
                return {
                    "device_key": row["device_key"],
                    "ea_device_id": row["ea_device_id"],
                    "ea_hardware_id": row["ea_hardware_id"],
                    "anon_uid": row["anon_uid"],
                    "anon_user_token": row["anon_user_token"],
                }

            ea_device_id = preferred_device_id or f"sfp-{secrets.token_hex(12)}"
            # Nimble calls [hwId stringValue] and [uid stringValue], so both must be numeric > 0
            clean_hw = (preferred_hw_id or "").strip()
            valid_hw = clean_hw.isascii() and clean_hw.isdigit() and 0 < int(clean_hw) < 2**63
            ea_hardware_id = (
                clean_hw if valid_hw else str(100_000_000 + secrets.randbelow(899_999_999))
            )
            clean_uid = (preferred_uid or "").strip()
            valid_uid = clean_uid.isascii() and clean_uid.isdigit() and 0 < int(clean_uid) < 2**63
            anon_uid = clean_uid if valid_uid else str(10_000_000_000 + secrets.randbelow(89_999_999_999))
            anon_user_token = f"sfptok_{secrets.token_hex(16)}"
            self._conn.execute(
                """
                INSERT INTO synergy_devices
                    (device_key, ea_device_id, ea_hardware_id, anon_uid, anon_user_token, created_at, last_seen)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (norm_key, ea_device_id, ea_hardware_id, anon_uid, anon_user_token, now, now),
            )
            return {
                "device_key": norm_key,
                "ea_device_id": ea_device_id,
                "ea_hardware_id": ea_hardware_id,
                "anon_uid": anon_uid,
                "anon_user_token": anon_user_token,
            }

    def find_synergy_device_by_id(self, ea_device_id: str) -> dict[str, str] | None:
        clean_id = (ea_device_id or "").strip()
        if not clean_id:
            return None
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM synergy_devices WHERE ea_device_id = ?", (clean_id,)
            ).fetchone()
            if row is None:
                return None
            return {
                "device_key": row["device_key"],
                "ea_device_id": row["ea_device_id"],
                "ea_hardware_id": row["ea_hardware_id"],
                "anon_uid": row["anon_uid"],
                "anon_user_token": row["anon_user_token"],
            }

    def find_synergy_device_by_hw_id(self, ea_hardware_id: str) -> dict[str, str] | None:
        clean_hw = (ea_hardware_id or "").strip()
        if not clean_hw:
            return None
        now = time.time()
        with self._lock, self._conn:
            row = self._conn.execute(
                "SELECT * FROM synergy_devices WHERE ea_hardware_id = ? ORDER BY last_seen DESC LIMIT 1",
                (clean_hw,),
            ).fetchone()
            if row is None:
                return None
            self._conn.execute(
                "UPDATE synergy_devices SET last_seen = ? WHERE device_key = ?",
                (now, row["device_key"]),
            )
            return {
                "device_key": row["device_key"],
                "ea_device_id": row["ea_device_id"],
                "ea_hardware_id": row["ea_hardware_id"],
                "anon_uid": row["anon_uid"],
                "anon_user_token": row["anon_user_token"],
            }

    # ------------------------------------------------------------------
    # Cloudcell member management
    # ------------------------------------------------------------------
    def _allocate_next_member_id_locked(self, default_member_id: int = 100001) -> int:
        """Allocate a strictly increasing positive 31-bit `member_id` (caller holds `_lock`)."""
        cur_mx = self._conn.execute(
            "SELECT COALESCE(MAX(member_id), ?) AS mx FROM cloudcell_members WHERE member_id < 2147483647",
            (default_member_id - 1,),
        ).fetchone()["mx"]
        kv_row = self._conn.execute(
            "SELECT value FROM server_kv WHERE key = 'next_member_id_seq'"
        ).fetchone()
        kv_raw = str(kv_row["value"]) if kv_row is not None else ""
        kv_val = int(kv_raw) if (kv_raw.isascii() and kv_raw.isdigit() and int(kv_raw) < 0x7FFFFFFF) else 0
        next_id = max(default_member_id, int(cur_mx or 0) + 1, kv_val + 1)
        self._conn.execute(
            """
            INSERT INTO server_kv (key, value) VALUES ('next_member_id_seq', ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value
            """,
            (str(next_id),),
        )
        return next_id

    def get_or_create_member_id(
        self,
        requested_member_id: int,
        client_key: str,
        device_info: str = "",
        default_member_id: int = 100001,
    ) -> int:
        now = time.time()
        # Cloudcell sends 0 or 0xFFFFFFFF (-1) when no member_id has been assigned yet
        valid_requested = 0 < requested_member_id < 0x7FFFFFFF
        clean_dev = device_info.strip()
        with self._lock, self._conn:
            if valid_requested:
                row = self._conn.execute(
                    "SELECT member_id FROM cloudcell_members WHERE member_id = ?",
                    (requested_member_id,),
                ).fetchone()
                if row is not None:
                    self._conn.execute(
                        """
                        UPDATE cloudcell_members
                        SET last_seen = ?, device_info = CASE WHEN ? != '' THEN ? ELSE device_info END
                        WHERE member_id = ?
                        """,
                        (now, clean_dev, clean_dev, requested_member_id),
                    )
                    return int(row["member_id"])
                # Honor existing client-supplied member_id if not yet registered
                norm_req_key = f"mid:{requested_member_id}:{(client_key or '').strip()}"
                self._conn.execute(
                    """
                    INSERT INTO cloudcell_members
                        (member_id, client_key, device_info, created_at, last_seen)
                    VALUES (?, ?, ?, ?, ?)
                    ON CONFLICT DO NOTHING
                    """,
                    (requested_member_id, norm_req_key, clean_dev, now, now),
                )
                return requested_member_id

            norm_key = client_key.strip() or f"anon:{secrets.token_hex(8)}"
            ck_row = self._conn.execute(
                "SELECT member_id FROM member_client_keys WHERE client_key = ?", (norm_key,)
            ).fetchone()
            if ck_row is not None:
                mid = int(ck_row["member_id"])
                self._conn.execute(
                    "UPDATE member_client_keys SET last_seen = ?, device_info = CASE WHEN ? != '' THEN ? ELSE device_info END WHERE client_key = ?",
                    (now, clean_dev, clean_dev, norm_key),
                )
                self._conn.execute(
                    "UPDATE cloudcell_members SET last_seen = ? WHERE member_id = ?",
                    (now, mid),
                )
                return mid

            row = self._conn.execute(
                "SELECT member_id FROM cloudcell_members WHERE client_key = ?", (norm_key,)
            ).fetchone()
            if row is None and clean_dev:
                # Also match by device_info (preferring rows already linked to a Private Account)
                row = self._conn.execute(
                    """
                    SELECT member_id FROM cloudcell_members
                    WHERE device_info = ?
                    ORDER BY CASE WHEN client_key LIKE 'private_account:%' THEN 0 ELSE 1 END,
                             member_id ASC
                    LIMIT 1
                    """,
                    (clean_dev,),
                ).fetchone()
            if row is not None:
                mid = int(row["member_id"])
                self._conn.execute(
                    """
                    UPDATE cloudcell_members
                    SET last_seen = ?, device_info = CASE WHEN ? != '' THEN ? ELSE device_info END
                    WHERE member_id = ?
                    """,
                    (now, clean_dev, clean_dev, mid),
                )
                self._conn.execute(
                    """
                    INSERT INTO member_client_keys (client_key, member_id, device_info, last_seen)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT DO NOTHING
                    """,
                    (norm_key, mid, clean_dev, now),
                )
                return mid

            next_id = self._allocate_next_member_id_locked(default_member_id)
            self._conn.execute(
                """
                INSERT INTO cloudcell_members (member_id, client_key, device_info, created_at, last_seen)
                VALUES (?, ?, ?, ?, ?)
                """,
                (next_id, norm_key, clean_dev, now, now),
            )
            self._conn.execute(
                """
                INSERT INTO member_client_keys (client_key, member_id, device_info, last_seen)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(client_key) DO UPDATE SET
                    member_id = excluded.member_id,
                    device_info = excluded.device_info,
                    last_seen = excluded.last_seen
                """,
                (norm_key, next_id, clean_dev, now),
            )
            return next_id

    def bind_client_key_to_member(self, client_key: str, member_id: int) -> None:
        """Bind `client_key` to `member_id` (supporting multi-device iOS/Android coexistence)."""
        norm_key = (client_key or "").strip()
        if not norm_key or member_id <= 0 or member_id >= 0x7FFFFFFF:
            return
        now = time.time()
        dev_info = norm_key[:256]
        with self._lock, self._conn:
            existing = self._conn.execute(
                "SELECT member_id, client_key FROM cloudcell_members WHERE member_id = ?",
                (member_id,),
            ).fetchone()
            if existing is None:
                conflict = self._conn.execute(
                    "SELECT member_id FROM cloudcell_members WHERE client_key = ?",
                    (norm_key,),
                ).fetchone()
                if conflict is not None and int(conflict["member_id"]) != member_id:
                    old_mid = int(conflict["member_id"])
                    self._conn.execute(
                        "UPDATE cloudcell_members SET client_key = ? WHERE member_id = ?",
                        (f"reassigned:{old_mid}:{norm_key}", old_mid),
                    )
                self._conn.execute(
                    """
                    INSERT INTO cloudcell_members (member_id, client_key, device_info, created_at, last_seen)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (member_id, norm_key, dev_info, now, now),
                )
            else:
                self._conn.execute(
                    """
                    UPDATE cloudcell_members
                    SET last_seen = ?,
                        device_info = CASE WHEN COALESCE(device_info, '') = '' THEN ? ELSE device_info END
                    WHERE member_id = ?
                    """,
                    (now, dev_info, member_id),
                )
            # Keep every authenticated device's client_key mapped to `member_id` in `member_client_keys`
            self._conn.execute(
                """
                INSERT INTO member_client_keys (client_key, member_id, device_info, last_seen)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(client_key) DO UPDATE SET
                    member_id = excluded.member_id,
                    device_info = excluded.device_info,
                    last_seen = excluded.last_seen
                """,
                (norm_key, member_id, dev_info, now),
            )

    def award_cloud_save_bonus(
        self,
        member_id: int,
        *,
        bonus_points: int = 25,
        cooldown_sec: int = 3600,
    ) -> dict[str, Any] | None:
        """Award Playtime Points when uploading a Cloud Save (rate-limited by cooldown_sec)."""
        if member_id <= 0 or member_id >= 0x7FFFFFFF:
            return None
        now = time.time()
        with self._lock, self._conn:
            acct = self._conn.execute(
                "SELECT account_id, username, playtime_points FROM private_accounts WHERE member_id = ?",
                (member_id,),
            ).fetchone()
            if acct is None:
                return None
            account_id = int(acct["account_id"])
            current_pts = int(acct["playtime_points"])
            kv_key = f"cloudsave_bonus_ts:{account_id}"
            kv_row = self._conn.execute(
                "SELECT value FROM server_kv WHERE key = ?",
                (kv_key,),
            ).fetchone()
            if kv_row is not None and cooldown_sec > 0:
                try:
                    last_ts = float(kv_row["value"])
                    if now - last_ts < cooldown_sec:
                        return {
                            "awarded": False,
                            "points": 0,
                            "balance": current_pts,
                            "username": acct["username"],
                        }
                except ValueError:
                    pass
            new_balance = current_pts + max(0, int(bonus_points))
            self._conn.execute(
                "UPDATE private_accounts SET playtime_points = ? WHERE account_id = ?",
                (new_balance, account_id),
            )
            self._conn.execute(
                """
                INSERT INTO server_kv (key, value) VALUES (?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value
                """,
                (kv_key, str(now)),
            )
            return {
                "awarded": True,
                "points": max(0, int(bonus_points)),
                "balance": new_balance,
                "username": acct["username"],
            }

    def list_members(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT m.*,
                       COALESCE(g.pending_gifts, 0) AS pending_gifts,
                       COALESCE(g.total_gifts, 0) AS total_gifts,
                       COALESCE(s.save_count, 0) AS save_count
                FROM cloudcell_members m
                LEFT JOIN (
                    SELECT member_id,
                           SUM(CASE WHEN status = 'pending' THEN 1 ELSE 0 END) AS pending_gifts,
                           COUNT(*) AS total_gifts
                    FROM adhoc_gifts
                    GROUP BY member_id
                ) g ON g.member_id = m.member_id
                LEFT JOIN (
                    SELECT member_id, COUNT(*) AS save_count
                    FROM cloud_saves
                    GROUP BY member_id
                ) s ON s.member_id = m.member_id
                ORDER BY m.last_seen DESC
                """
            ).fetchall()
            return [dict(r) for r in rows]

    def get_member(self, member_id: int) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM cloudcell_members WHERE member_id = ?", (member_id,)
            ).fetchone()
            return dict(row) if row is not None else None

    def update_member(
        self, member_id: int, *, display_name: str | None = None, notes: str | None = None
    ) -> dict[str, Any] | None:
        with self._lock, self._conn:
            row = self._conn.execute(
                "SELECT * FROM cloudcell_members WHERE member_id = ?", (member_id,)
            ).fetchone()
            if row is None:
                return None
            new_name = row["display_name"] if display_name is None else display_name.strip()
            new_notes = row["notes"] if notes is None else notes.strip()
            self._conn.execute(
                "UPDATE cloudcell_members SET display_name = ?, notes = ? WHERE member_id = ?",
                (new_name, new_notes, member_id),
            )
            updated = self._conn.execute(
                "SELECT * FROM cloudcell_members WHERE member_id = ?", (member_id,)
            ).fetchone()
            return dict(updated) if updated is not None else None

    def delete_member(self, member_id: int) -> bool:
        with self._lock, self._conn:
            cur = self._conn.execute(
                "DELETE FROM cloudcell_members WHERE member_id = ?", (member_id,)
            )
            self._conn.execute("DELETE FROM adhoc_gifts WHERE member_id = ?", (member_id,))
            self._conn.execute("DELETE FROM in_game_messages WHERE member_id = ?", (member_id,))
            self._conn.execute("DELETE FROM in_game_message_deliveries WHERE member_id = ?", (member_id,))
            self._conn.execute("DELETE FROM member_client_keys WHERE member_id = ?", (member_id,))
            self._conn.execute("DELETE FROM cloud_saves WHERE member_id = ?", (member_id,))
            self._conn.execute("DELETE FROM saved_towns WHERE member_id = ?", (member_id,))
            self._conn.execute("DELETE FROM leaderboard_stats WHERE member_id = ?", (member_id,))
            self._conn.execute(
                "UPDATE private_accounts SET member_id = NULL WHERE member_id = ?", (member_id,)
            )
            return cur.rowcount > 0

    def list_synergy_devices(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM synergy_devices ORDER BY last_seen DESC"
            ).fetchall()
            return [dict(r) for r in rows]

    def delete_synergy_device(self, device_key: str) -> bool:
        with self._lock, self._conn:
            cur = self._conn.execute(
                "DELETE FROM synergy_devices WHERE device_key = ?", (device_key,)
            )
            return cur.rowcount > 0

    # ------------------------------------------------------------------
    # Ad-Hoc Gifts (SubSync 10480 FetchAdHocGifts / 10481 AckAdHocGifts)
    # ------------------------------------------------------------------
    def create_adhoc_gift(
        self,
        *,
        member_id: int,
        reward_spec: str,
        title: str = "Private Server Gift",
        message: str = "Enjoy your rewards!",
        gift_type: int = 1,
    ) -> dict[str, Any]:
        now = time.time()
        with self._lock, self._conn:
            row = self._conn.execute(
                """
                INSERT INTO adhoc_gifts
                    (member_id, gift_type, reward_spec, title, message, status, created_at)
                VALUES (?, ?, ?, ?, ?, 'pending', ?)
                RETURNING *
                """,
                (member_id, gift_type, reward_spec.strip(), title.strip(), message.strip(), now),
            ).fetchone()
            return dict(row)

    def create_adhoc_gifts_bulk(
        self,
        member_ids: list[int],
        *,
        reward_spec: str,
        title: str = "Private Server Gift",
        message: str = "Enjoy your rewards!",
        gift_type: int = 1,
    ) -> int:
        if not member_ids:
            return 0
        now = time.time()
        clean_spec = reward_spec.strip()
        clean_title = title.strip()
        clean_msg = message.strip()
        with self._lock, self._conn:
            self._conn.executemany(
                """
                INSERT INTO adhoc_gifts
                    (member_id, gift_type, reward_spec, title, message, status, created_at)
                VALUES (?, ?, ?, ?, ?, 'pending', ?)
                """,
                [(int(mid), gift_type, clean_spec, clean_title, clean_msg, now) for mid in member_ids],
            )
            return len(member_ids)

    def fetch_and_mark_pending_gifts(
        self,
        member_id: int,
        *,
        gift_type: int | None = None,
        retry_unacked_after_sec: float = 120.0,
    ) -> list[dict[str, Any]]:
        """Atomically fetch pending (or stale unacked) Ad-Hoc gifts for `member_id` and mark delivered."""
        now = time.time()
        stale_cutoff = now - max(1.0, float(retry_unacked_after_sec))
        with self._lock, self._conn:
            if gift_type is not None and gift_type > 0:
                rows = self._conn.execute(
                    """
                    SELECT * FROM adhoc_gifts
                    WHERE member_id = ?
                      AND gift_type = ?
                      AND (status = 'pending' OR (status = 'delivered' AND delivered_at IS NOT NULL AND delivered_at < ?))
                    ORDER BY id ASC
                    """,
                    (member_id, gift_type, stale_cutoff),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    """
                    SELECT * FROM adhoc_gifts
                    WHERE member_id = ?
                      AND (status = 'pending' OR (status = 'delivered' AND delivered_at IS NOT NULL AND delivered_at < ?))
                    ORDER BY id ASC
                    """,
                    (member_id, stale_cutoff),
                ).fetchall()
            if rows:
                ids = [int(r["id"]) for r in rows]
                placeholders = ",".join("?" for _ in ids)
                self._conn.execute(
                    f"UPDATE adhoc_gifts SET status = 'delivered', delivered_at = ? WHERE id IN ({placeholders})",
                    [now, *ids],
                )
            return [dict(r) for r in rows]

    def acknowledge_adhoc_gifts(self, member_id: int, gift_ids: list[int]) -> int:
        if not gift_ids:
            return 0
        now = time.time()
        with self._lock, self._conn:
            placeholders = ",".join("?" for _ in gift_ids)
            cur = self._conn.execute(
                f"UPDATE adhoc_gifts SET status = 'claimed', claimed_at = ? "
                f"WHERE member_id = ? AND id IN ({placeholders})",
                [now, member_id, *gift_ids],
            )
            return cur.rowcount

    def list_adhoc_gifts(self, member_id: int | None = None, limit: int = 100) -> list[dict[str, Any]]:
        with self._lock:
            if member_id is not None:
                rows = self._conn.execute(
                    "SELECT * FROM adhoc_gifts WHERE member_id = ? ORDER BY id DESC LIMIT ?",
                    (member_id, limit),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM adhoc_gifts ORDER BY id DESC LIMIT ?", (limit,)
                ).fetchall()
            return [dict(r) for r in rows]

    def requeue_adhoc_gift(self, gift_id: int) -> dict[str, Any] | None:
        with self._lock, self._conn:
            cur = self._conn.execute(
                "UPDATE adhoc_gifts SET status = 'pending', delivered_at = NULL, claimed_at = NULL WHERE id = ?",
                (gift_id,),
            )
            if cur.rowcount == 0:
                return None
            row = self._conn.execute("SELECT * FROM adhoc_gifts WHERE id = ?", (gift_id,)).fetchone()
            return dict(row) if row else None

    def delete_adhoc_gift(self, gift_id: int) -> bool:
        with self._lock, self._conn:
            cur = self._conn.execute("DELETE FROM adhoc_gifts WHERE id = ?", (gift_id,))
            return cur.rowcount > 0

    # ------------------------------------------------------------------
    # In-Game HTML Announcements (SubSync 10641)
    # ------------------------------------------------------------------
    def create_in_game_message(
        self,
        *,
        html_body: str,
        title: str = "Server Notice",
        member_id: int | None = None,
        msg_token: str = "",
    ) -> dict[str, Any]:
        now = time.time()
        token = msg_token.strip() or f"msg-{int(now)}-{secrets.token_hex(3)}"
        with self._lock, self._conn:
            row = self._conn.execute(
                """
                INSERT INTO in_game_messages
                    (member_id, title, msg_token, html_body, status, created_at)
                VALUES (?, ?, ?, ?, 'pending', ?)
                RETURNING *
                """,
                (member_id, title.strip(), token, html_body, now),
            ).fetchone()
            return dict(row)

    def pop_pending_in_game_message(self, member_id: int) -> dict[str, Any] | None:
        now = time.time()
        with self._lock, self._conn:
            row = self._conn.execute(
                """
                SELECT m.* FROM in_game_messages m
                WHERE (
                    m.member_id = ? AND m.status = 'pending'
                ) OR (
                    m.member_id IS NULL
                    AND m.status = 'pending'
                    AND NOT EXISTS (
                        SELECT 1 FROM in_game_message_deliveries d
                        WHERE d.msg_id = m.id AND d.member_id = ?
                    )
                )
                ORDER BY CASE WHEN m.member_id = ? THEN 0 ELSE 1 END, m.id ASC
                LIMIT 1
                """,
                (member_id, member_id, member_id),
            ).fetchone()
            if row is None:
                return None
            if row["member_id"] is not None:
                self._conn.execute(
                    "UPDATE in_game_messages SET status = 'delivered', delivered_at = ? WHERE id = ?",
                    (now, row["id"]),
                )
            else:
                self._conn.execute(
                    "INSERT INTO in_game_message_deliveries (msg_id, member_id, delivered_at) VALUES (?, ?, ?) ON CONFLICT DO NOTHING",
                    (int(row["id"]), int(member_id), now),
                )
            return dict(row)

    def list_in_game_messages(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM in_game_messages ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
            return [dict(r) for r in rows]

    @staticmethod
    def strip_html_to_plain(text: str) -> str:
        """Convert optional legacy HTML announcement bodies cleanly into readable plain text."""
        raw = str(text or "")
        if not raw.strip():
            return ""
        s = re.sub(r"(?i)<br\s*/?>", "\n", raw)
        s = re.sub(r"(?i)</(?:p|div|h[1-6]|li|tr)>", "\n", s)
        s = re.sub(r"<[^>]+>", "", s)
        s = _html.unescape(s)
        s = re.sub(r"\n{3,}", "\n\n", s)
        return s.strip()

    def pop_pending_announcement_for_account(
        self,
        account_id: int,
        member_id: int | None = None,
    ) -> dict[str, Any] | None:
        """Atomically pop one pending announcement for a private account for native popup display."""
        now = time.time()
        mid = int(member_id) if (member_id is not None and int(member_id) > 0) else None
        delivery_key = mid if mid is not None else -int(account_id)
        with self._lock, self._conn:
            if mid is not None:
                row = self._conn.execute(
                    """
                    SELECT m.* FROM in_game_messages m
                    WHERE (
                        m.member_id = ? AND m.status = 'pending'
                    ) OR (
                        m.member_id IS NULL
                        AND m.status = 'pending'
                        AND NOT EXISTS (
                            SELECT 1 FROM in_game_message_deliveries d
                            WHERE d.msg_id = m.id AND d.member_id = ?
                        )
                    )
                    ORDER BY CASE WHEN m.member_id = ? THEN 0 ELSE 1 END, m.id ASC
                    LIMIT 1
                    """,
                    (mid, delivery_key, mid),
                ).fetchone()
            else:
                row = self._conn.execute(
                    """
                    SELECT m.* FROM in_game_messages m
                    WHERE m.member_id IS NULL
                      AND m.status = 'pending'
                      AND NOT EXISTS (
                          SELECT 1 FROM in_game_message_deliveries d
                          WHERE d.msg_id = m.id AND d.member_id = ?
                      )
                    ORDER BY m.id ASC
                    LIMIT 1
                    """,
                    (delivery_key,),
                ).fetchone()
            if row is None:
                return None
            if row["member_id"] is not None:
                self._conn.execute(
                    "UPDATE in_game_messages SET status = 'delivered', delivered_at = ? WHERE id = ?",
                    (now, row["id"]),
                )
            else:
                self._conn.execute(
                    "INSERT INTO in_game_message_deliveries (msg_id, member_id, delivered_at) VALUES (?, ?, ?) ON CONFLICT DO NOTHING",
                    (int(row["id"]), delivery_key, now),
                )
            return {
                "id": int(row["id"]),
                "title": str(row["title"] or "Server Notice"),
                "body": self.strip_html_to_plain(str(row["html_body"] or "")),
                "created_at": float(row["created_at"]),
            }

    def delete_in_game_message(self, msg_id: int) -> bool:
        with self._lock, self._conn:
            self._conn.execute(
                "DELETE FROM in_game_message_deliveries WHERE msg_id = ?", (msg_id,)
            )
            cur = self._conn.execute("DELETE FROM in_game_messages WHERE id = ?", (msg_id,))
            return cur.rowcount > 0

    # ------------------------------------------------------------------
    # Cloud Saves (SubSync 10508 GetDownloadUrls / 10509 GetUploadUrl)
    # ------------------------------------------------------------------
    def upsert_cloud_save(
        self,
        *,
        member_id: int,
        slot_key: str,
        file_path: str,
        size_bytes: int,
        md5_hex: str,
        device_name: str = "",
        uploaded_header: str = "",
        savegame_version: str = "",
        extra_meta: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        now = time.time()
        meta_json = json.dumps(extra_meta or {}, sort_keys=True)
        with self._lock, self._conn:
            self._conn.execute(
                """
                INSERT INTO cloud_saves
                    (member_id, slot_key, file_path, size_bytes, md5_hex,
                     device_name, uploaded_header, savegame_version, meta_json, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(member_id, slot_key) DO UPDATE SET
                    file_path = excluded.file_path,
                    size_bytes = excluded.size_bytes,
                    md5_hex = excluded.md5_hex,
                    device_name = excluded.device_name,
                    uploaded_header = excluded.uploaded_header,
                    savegame_version = excluded.savegame_version,
                    meta_json = excluded.meta_json,
                    updated_at = excluded.updated_at
                """,
                (
                    member_id,
                    slot_key,
                    file_path,
                    size_bytes,
                    md5_hex,
                    device_name,
                    uploaded_header,
                    savegame_version,
                    meta_json,
                    now,
                ),
            )
            row = self._conn.execute(
                "SELECT * FROM cloud_saves WHERE member_id = ? AND slot_key = ?",
                (member_id, slot_key),
            ).fetchone()
            return dict(row)

    def get_cloud_save(self, member_id: int, slot_key: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM cloud_saves WHERE member_id = ? AND slot_key = ?",
                (member_id, slot_key),
            ).fetchone()
            return dict(row) if row is not None else None

    def get_cloud_save_by_id(self, save_id: int) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM cloud_saves WHERE id = ?", (save_id,)
            ).fetchone()
            return dict(row) if row is not None else None

    def list_cloud_saves(
        self,
        member_id: int | None = None,
        slot_key: str | None = None,
    ) -> list[dict[str, Any]]:
        with self._lock:
            if member_id is not None and slot_key is not None:
                rows = self._conn.execute(
                    "SELECT * FROM cloud_saves WHERE member_id = ? AND slot_key = ? ORDER BY updated_at DESC",
                    (member_id, slot_key),
                ).fetchall()
            elif member_id is not None:
                rows = self._conn.execute(
                    "SELECT * FROM cloud_saves WHERE member_id = ? ORDER BY updated_at DESC",
                    (member_id,),
                ).fetchall()
            elif slot_key is not None:
                rows = self._conn.execute(
                    "SELECT * FROM cloud_saves WHERE slot_key = ? ORDER BY updated_at DESC",
                    (slot_key,),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM cloud_saves ORDER BY updated_at DESC"
                ).fetchall()
            return [dict(r) for r in rows]

    def delete_cloud_save(self, save_id: int) -> dict[str, Any] | None:
        with self._lock, self._conn:
            row = self._conn.execute(
                "SELECT * FROM cloud_saves WHERE id = ?", (save_id,)
            ).fetchone()
            if row is None:
                return None
            self._conn.execute("DELETE FROM cloud_saves WHERE id = ?", (save_id,))
            return dict(row)

    # Saved towns (cloudcell/towns.py). Every lookup needs the owner's member id.
    def add_saved_town(
        self, *, member_id: int, name: str, game: str, file_name: str, size_bytes: int, md5_hex: str,
        auto: bool, device_name: str, summary: dict[str, Any], meta: dict[str, str],
    ) -> dict[str, Any]:
        with self._lock, self._conn:
            self._conn.execute(
                """
                INSERT INTO saved_towns (member_id, name, game, file_name, size_bytes, md5_hex, auto,
                                         device_name, summary_json, meta_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (member_id, name, game, file_name, size_bytes, md5_hex, int(auto), device_name,
                 json.dumps(summary), json.dumps(meta), time.time()),
            )
            row = self._conn.execute(
                "SELECT * FROM saved_towns WHERE member_id = ? AND file_name = ?", (member_id, file_name)
            ).fetchone()
            return dict(row)

    def list_saved_towns(self, member_id: int) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM saved_towns WHERE member_id = ? ORDER BY created_at DESC, id DESC", (member_id,)
            ).fetchall()
            return [dict(r) for r in rows]

    def get_saved_town(self, member_id: int, town_id: int) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM saved_towns WHERE id = ? AND member_id = ?", (town_id, member_id)
            ).fetchone()
            return dict(row) if row is not None else None

    def update_saved_town(self, town_id: int, *, name: str, auto: bool) -> None:
        with self._lock, self._conn:
            self._conn.execute("UPDATE saved_towns SET name = ?, auto = ? WHERE id = ?", (name, int(auto), town_id))

    def delete_saved_town(self, member_id: int, town_id: int) -> dict[str, Any] | None:
        with self._lock, self._conn:
            row = self._conn.execute(
                "SELECT * FROM saved_towns WHERE id = ? AND member_id = ?", (town_id, member_id)
            ).fetchone()
            if row is None:
                return None
            self._conn.execute("DELETE FROM saved_towns WHERE id = ?", (town_id,))
            return dict(row)

    # ------------------------------------------------------------------
    # Private Server Accounts, Playtime Points & Playtime Store
    # ------------------------------------------------------------------
    @staticmethod
    def _hash_password(password: str, salt_hex: str) -> str:
        dk = hashlib.pbkdf2_hmac(
            "sha256",
            password.encode("utf-8"),
            bytes.fromhex(salt_hex),
            100_000,
        )
        return dk.hex()

    @classmethod
    def _stored_password_hash(cls, username: str, *, password: str = "", prehash: str = "", salt_hex: str) -> str:
        """`v2$` record: the server's PBKDF2 over the client login prehash."""
        pre = prehash if prehash else login_prehash(username, password)
        return _STORED_V2_PREFIX + cls._hash_password(pre, salt_hex)

    @classmethod
    def _check_private_password(cls, row: Any, *, password: str = "", prehash: str = "") -> str:
        """Check a login against a private_accounts row.

        Returns "ok", "invalid", "upgrade" (legacy record matched the typed password:
        re-store it as v2) or "needs_password" (legacy record, only a prehash was sent).
        """
        stored = str(row["password_hash"] or "")
        salt = str(row["password_salt"] or "")
        if stored.startswith(_STORED_V2_PREFIX):
            pre = prehash if prehash else (login_prehash(str(row["username"]), password) if password else "")
            if not pre:
                return "invalid"
            actual = cls._hash_password(pre, salt)
            return "ok" if hmac.compare_digest(stored[len(_STORED_V2_PREFIX):], actual) else "invalid"
        if password:
            return "upgrade" if hmac.compare_digest(stored, cls._hash_password(password, salt)) else "invalid"
        return "needs_password" if prehash else "invalid"

    @staticmethod
    def _public_account(
        row: sqlite3.Row | dict[str, Any], *, include_token: bool = False
    ) -> dict[str, Any]:
        d = dict(row)
        d.pop("password_salt", None)
        d.pop("password_hash", None)
        if not include_token:
            d.pop("auth_token", None)
        raw_role = str(d.get("role") or "player").strip().lower()
        role = raw_role if raw_role in VALID_ACCOUNT_ROLES else "player"
        d["role"] = role
        d["is_dev"] = role in ("dev", "admin")
        d["is_admin"] = role == "admin"
        d["active_title"] = str(d.get("active_title") or "")
        d["gc_player_id"] = f"G:sfp_{d['account_id']}"
        return d

    def register_private_account(
        self,
        *,
        username: str,
        password: str = "",
        password_prehash: str = "",
        display_name: str = "",
        starter_points: int = 250,
        member_id: int | None = None,
        role: str = "player",
    ) -> dict[str, Any]:
        clean_role = (role or "player").strip().lower()
        if clean_role not in VALID_ACCOUNT_ROLES:
            raise ValueError(f"role must be one of {VALID_ACCOUNT_ROLES}")
        clean_user = username.strip()
        if len(clean_user) < 2 or len(clean_user) > 32:
            raise ValueError("Username must be 2-32 characters.")
        prehash = (password_prehash or "").strip().lower()
        if prehash:
            if not is_login_prehash(prehash):
                raise ValueError("Invalid password hash.")
        elif len(password) < 4:
            raise ValueError("Password must be at least 4 characters.")
        user_lower = clean_user.lower()
        disp = (display_name or clean_user).strip()[:40] or clean_user
        salt = secrets.token_hex(16)
        pw_hash = self._stored_password_hash(clean_user, password=password, prehash=prehash, salt_hex=salt)
        token = f"sfpa_{secrets.token_hex(24)}"
        now = time.time()

        with self._lock, self._conn:
            exists = self._conn.execute(
                "SELECT account_id FROM private_accounts WHERE username_lower = ?",
                (user_lower,),
            ).fetchone()
            if exists is not None:
                raise ValueError(f"Username '{clean_user}' is already taken.")

            # Only accept an explicit member_id if not already owned by another account
            linked_mid: int | None = None
            if member_id is not None and 0 < member_id < 2147483647:
                owner = self._conn.execute(
                    "SELECT account_id FROM private_accounts WHERE member_id = ?",
                    (int(member_id),),
                ).fetchone()
                if owner is not None:
                    raise ValueError(f"member_id {member_id} is already linked to another account.")
                linked_mid = int(member_id)
                existing_member = self._conn.execute(
                    "SELECT member_id FROM cloudcell_members WHERE member_id = ?",
                    (linked_mid,),
                ).fetchone()
                if existing_member is None:
                    ckey = f"private_account:{linked_mid}:{user_lower}"
                    self._conn.execute(
                        "UPDATE cloudcell_members SET client_key = 'stale:' || member_id || ':' || ? WHERE client_key = ?",
                        (user_lower, ckey),
                    )
                    self._conn.execute(
                        """
                        INSERT INTO cloudcell_members
                            (member_id, client_key, device_info, display_name, notes, created_at, last_seen)
                        VALUES (?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            linked_mid,
                            ckey,
                            f"private_account|{clean_user}",
                            disp,
                            "Linked to Private Server Account",
                            now,
                            now,
                        ),
                    )
            else:
                linked_mid = self._allocate_next_member_id_locked(100001)
                ckey = f"private_account:{linked_mid}:{user_lower}"
                self._conn.execute(
                    """
                    INSERT INTO cloudcell_members
                        (member_id, client_key, device_info, display_name, notes, created_at, last_seen)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        linked_mid,
                        ckey,
                        f"private_account|{clean_user}",
                        disp,
                        "Linked to Private Server Account",
                        now,
                        now,
                    ),
                )

            row = self._conn.execute(
                """
                INSERT INTO private_accounts (
                    username, username_lower, display_name,
                    password_salt, password_hash, auth_token,
                    member_id, playtime_seconds, playtime_points, role,
                    last_heartbeat_at, created_at, last_login_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?, ?, NULL, ?, ?)
                RETURNING *
                """,
                (
                    clean_user,
                    user_lower,
                    disp,
                    salt,
                    pw_hash,
                    token,
                    linked_mid,
                    max(0, int(starter_points)),
                    clean_role,
                    now,
                    now,
                ),
            ).fetchone()
            return self._public_account(row, include_token=True)

    def authenticate_private_account(
        self, *, username: str, password: str = "", password_prehash: str = ""
    ) -> dict[str, Any] | None:
        acct, _status = self.authenticate_private_account_ex(
            username=username, password=password, password_prehash=password_prehash
        )
        return acct

    def authenticate_private_account_ex(
        self, *, username: str, password: str = "", password_prehash: str = ""
    ) -> tuple[dict[str, Any] | None, str]:
        """Log in with the typed password (old clients) or the login prehash (2.6.4+).

        Returns (account, "ok") or (None, "invalid" | "needs_password"). A legacy record
        verified by the typed password is upgraded to v2, so prehash logins work after it.
        """
        user_lower = username.strip().lower()
        prehash = (password_prehash or "").strip().lower()
        if prehash and not is_login_prehash(prehash):
            prehash = ""
        if not user_lower or not (password or prehash):
            return None, "invalid"
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM private_accounts WHERE username_lower = ?",
                (user_lower,),
            ).fetchone()
        if row is None:
            return None, "invalid"
        # Compute 100k-round PBKDF2 outside self._lock so concurrent game requests aren't stalled
        status = self._check_private_password(row, password=password, prehash=prehash)
        if status not in ("ok", "upgrade"):
            return None, status
        new_hash = ""
        if status == "upgrade":
            new_hash = self._stored_password_hash(
                str(row["username"]), password=password, salt_hex=str(row["password_salt"])
            )
        now = time.time()
        acct_id = int(row["account_id"])
        with self._lock, self._conn:
            self._conn.execute(
                "UPDATE private_accounts SET last_login_at = ? WHERE account_id = ?",
                (now, acct_id),
            )
            if new_hash:
                self._conn.execute(
                    "UPDATE private_accounts SET password_hash = ? WHERE account_id = ?",
                    (new_hash, acct_id),
                )
            updated = self._conn.execute(
                "SELECT * FROM private_accounts WHERE account_id = ?",
                (acct_id,),
            ).fetchone()
            return (self._public_account(updated, include_token=True), "ok") if updated else (None, "invalid")

    def change_private_password(
        self, account_id: int, *, current_prehash: str, new_prehash: str
    ) -> tuple[dict[str, Any] | None, str]:
        """Change a password after checking the current one; replaces the session token.

        Returns (account with its new token, "ok") or (None, "invalid" | "needs_password" | "bad_hash").
        """
        current = (current_prehash or "").strip().lower()
        new = (new_prehash or "").strip().lower()
        if not is_login_prehash(current) or not is_login_prehash(new):
            return None, "bad_hash"
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM private_accounts WHERE account_id = ?", (int(account_id),)
            ).fetchone()
        if row is None:
            return None, "invalid"
        status = self._check_private_password(row, prehash=current)
        if status != "ok":
            return None, status
        salt = secrets.token_hex(16)
        pw_hash = self._stored_password_hash(str(row["username"]), prehash=new, salt_hex=salt)
        with self._lock, self._conn:
            # Only if nobody changed it in the meantime
            updated = self._conn.execute(
                """
                UPDATE private_accounts SET password_salt = ?, password_hash = ?, auth_token = ?
                WHERE account_id = ? AND password_hash = ?
                RETURNING *
                """,
                (salt, pw_hash, f"sfpa_{secrets.token_hex(24)}", int(account_id), row["password_hash"]),
            ).fetchone()
        return (self._public_account(updated, include_token=True), "ok") if updated else (None, "invalid")

    def get_private_account_by_token(self, token: str) -> dict[str, Any] | None:
        clean = (token or "").strip()
        if not clean:
            return None
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM private_accounts WHERE auth_token = ?", (clean,)
            ).fetchone()
            return self._public_account(row) if row is not None else None

    def get_private_account_by_id(self, account_id: int) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM private_accounts WHERE account_id = ?", (account_id,)
            ).fetchone()
            return self._public_account(row) if row is not None else None

    def get_private_account_by_gc_id(self, gc_player_id: str) -> dict[str, Any] | None:
        clean = (gc_player_id or "").strip()
        if clean.startswith("G:sfp_"):
            suffix = clean[6:]
        elif clean.startswith("sfp_"):
            suffix = clean[4:]
        else:
            return None
        if not (suffix.isascii() and suffix.isdigit()):
            return None
        aid = int(suffix)
        if aid <= 0 or aid >= (1 << 63):
            return None
        return self.get_private_account_by_id(aid)

    def link_private_account_member(self, account_id: int, member_id: int) -> None:
        if member_id <= 0 or member_id >= 2147483647:
            raise ValueError("member_id must be between 1 and 2147483646.")
        with self._lock, self._conn:
            owner = self._conn.execute(
                "SELECT account_id FROM private_accounts WHERE member_id = ? AND account_id != ?",
                (member_id, account_id),
            ).fetchone()
            if owner is not None:
                raise ValueError(f"member_id {member_id} is already linked to another account.")
            self._conn.execute(
                "UPDATE private_accounts SET member_id = ? WHERE account_id = ?",
                (member_id, account_id),
            )

    def list_private_accounts(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM private_accounts ORDER BY account_id ASC"
            ).fetchall()
            return [self._public_account(r) for r in rows]

    def list_private_friends(self, exclude_account_id: int) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT account_id, username, display_name, member_id, playtime_seconds, playtime_points
                FROM private_accounts
                WHERE account_id != ?
                ORDER BY account_id ASC
                """,
                (exclude_account_id,),
            ).fetchall()
            return [
                {
                    "account_id": int(r["account_id"]),
                    "gc_player_id": f"G:sfp_{r['account_id']}",
                    "username": r["username"],
                    "display_name": r["display_name"] or r["username"],
                    "member_id": r["member_id"],
                }
                for r in rows
            ]

    def lookup_private_accounts_by_ids(self, account_ids: list[int]) -> dict[int, int]:
        """Batch-map `account_id -> member_id` in one query for `SUBSYNC_BULK_REQUEST`."""
        clean_ids = sorted({int(aid) for aid in account_ids if 0 < int(aid) < (1 << 63)})
        if not clean_ids:
            return {}
        out: dict[int, int] = {}
        with self._lock:
            for i in range(0, len(clean_ids), 500):
                chunk = clean_ids[i : i + 500]
                placeholders = ",".join("?" for _ in chunk)
                rows = self._conn.execute(
                    f"SELECT account_id, member_id FROM private_accounts WHERE account_id IN ({placeholders})",
                    chunk,
                ).fetchall()
                for r in rows:
                    if r["member_id"] is not None:
                        out[int(r["account_id"])] = int(r["member_id"])
        return out

    def update_private_account(
        self,
        account_id: int,
        *,
        display_name: str | None = None,
        playtime_points: int | None = None,
        delta_points: int | None = None,
        new_password: str | None = None,
        member_id: int | None = None,
        role: str | None = None,
    ) -> dict[str, Any] | None:
        if member_id is not None and not (0 < int(member_id) < 2147483647):
            raise ValueError("member_id must be between 1 and 2147483646.")
        if new_password is not None and len(new_password) < 4:
            raise ValueError("new_password must be at least 4 characters.")
        clean_role: str | None = None
        if role is not None:
            clean_role = role.strip().lower()
            if clean_role not in VALID_ACCOUNT_ROLES:
                raise ValueError(f"role must be one of {VALID_ACCOUNT_ROLES}")

        new_salt: str | None = None
        new_pw_hash: str | None = None
        new_token: str | None = None
        if new_password is not None:
            with self._lock:
                urow = self._conn.execute(
                    "SELECT username FROM private_accounts WHERE account_id = ?", (account_id,)
                ).fetchone()
            new_salt = secrets.token_hex(16)
            new_pw_hash = self._stored_password_hash(
                str(urow["username"]) if urow is not None else "", password=new_password, salt_hex=new_salt
            )
            new_token = f"sfpa_{secrets.token_hex(24)}"

        with self._lock, self._conn:
            row = self._conn.execute(
                "SELECT * FROM private_accounts WHERE account_id = ?", (account_id,)
            ).fetchone()
            if row is None:
                return None
            new_disp = row["display_name"] if display_name is None else display_name.strip()[:40]
            new_pts = int(row["playtime_points"])
            if playtime_points is not None:
                new_pts = max(0, int(playtime_points))
            elif delta_points is not None:
                new_pts = max(0, new_pts + int(delta_points))
            new_mid = row["member_id"] if member_id is None else int(member_id)
            if member_id is not None:
                owner = self._conn.execute(
                    "SELECT account_id FROM private_accounts WHERE member_id = ? AND account_id != ?",
                    (new_mid, account_id),
                ).fetchone()
                if owner is not None:
                    raise ValueError(f"member_id {new_mid} is already linked to another account.")
            salt = new_salt if new_salt is not None else row["password_salt"]
            pw_hash = new_pw_hash if new_pw_hash is not None else row["password_hash"]
            token = new_token if new_token is not None else row["auth_token"]
            new_role = clean_role if clean_role is not None else str(row["role"] or "player")
            self._conn.execute(
                """
                UPDATE private_accounts
                SET display_name = ?, playtime_points = ?, member_id = ?,
                    password_salt = ?, password_hash = ?, auth_token = ?, role = ?
                WHERE account_id = ?
                """,
                (new_disp, new_pts, new_mid, salt, pw_hash, token, new_role, account_id),
            )
            updated = self._conn.execute(
                "SELECT * FROM private_accounts WHERE account_id = ?", (account_id,)
            ).fetchone()
            return self._public_account(updated)

    def delete_private_account(self, account_id: int) -> bool:
        with self._lock, self._conn:
            row = self._conn.execute(
                "SELECT username_lower, member_id FROM private_accounts WHERE account_id = ?",
                (account_id,),
            ).fetchone()
            if row is not None:
                user_lower = str(row["username_lower"])
                self._conn.execute(
                    "UPDATE cloudcell_members SET client_key = 'deleted:' || member_id || ':' || ? WHERE client_key = ?",
                    (user_lower, f"private_account:{user_lower}"),
                )
            self._conn.execute(
                "DELETE FROM store_purchases WHERE account_id = ?", (account_id,)
            )
            self._conn.execute(
                "DELETE FROM server_kv WHERE key = ?", (f"cloudsave_bonus_ts:{account_id}",)
            )
            cur = self._conn.execute(
                "DELETE FROM private_accounts WHERE account_id = ?", (account_id,)
            )
            return cur.rowcount > 0

    def record_playtime_heartbeat(
        self,
        account_id: int,
        *,
        elapsed_seconds: int = 60,
        points_per_minute: int = 10,
    ) -> dict[str, Any] | None:
        """Credit active playtime and earn Playtime Points (clamped safely against abuse/sleep)."""
        now = time.time()
        with self._lock, self._conn:
            row = self._conn.execute(
                "SELECT * FROM private_accounts WHERE account_id = ?", (account_id,)
            ).fetchone()
            if row is None:
                return None
            if int(elapsed_seconds) <= 0:
                return {
                    **self._public_account(row),
                    "earned_seconds": 0,
                    "earned_points": 0,
                }
            last_hb = row["last_heartbeat_at"]
            # Cap credited delta cleanly: 5..120s per heartbeat, no additive farming window
            if last_hb is not None:
                wall_delta = max(0.0, now - float(last_hb))
                if wall_delta < 5.0:
                    return {
                        **self._public_account(row),
                        "earned_seconds": 0,
                        "earned_points": 0,
                    }
                credited_sec = int(min(int(elapsed_seconds), wall_delta, 120.0))
            else:
                credited_sec = int(min(int(elapsed_seconds), 60))

            old_total = int(row["playtime_seconds"])
            new_total = old_total + credited_sec
            # Award fractional minutes accurately using integer bucket boundaries
            old_pts_earned = (old_total * max(0, int(points_per_minute))) // 60
            new_pts_earned = (new_total * max(0, int(points_per_minute))) // 60
            earned_pts = max(0, new_pts_earned - old_pts_earned)
            new_balance = int(row["playtime_points"]) + earned_pts

            self._conn.execute(
                """
                UPDATE private_accounts
                SET playtime_seconds = ?, playtime_points = ?, last_heartbeat_at = ?
                WHERE account_id = ?
                """,
                (new_total, new_balance, now, account_id),
            )
            updated = self._conn.execute(
                "SELECT * FROM private_accounts WHERE account_id = ?", (account_id,)
            ).fetchone()
            return {
                **self._public_account(updated),
                "earned_seconds": credited_sec,
                "earned_points": earned_pts,
            }

    # --- Playtime Store price overrides & purchases ---
    def get_store_price_override(self, product_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM store_price_overrides WHERE product_id = ?", (product_id,)
            ).fetchone()
            return dict(row) if row is not None else None

    def lookup_store_override(self, product_id: str) -> dict[str, Any] | None:
        """Look up a price override matching either `pid`, `com.ea.mtx.<pid>`, or bare numeric suffix."""
        pid = (product_id or "").strip()
        if not pid:
            return None
        bare = pid.removeprefix("com.ea.mtx.")
        candidates = []
        for c in (pid, f"com.ea.mtx.{bare}", bare):
            if c and c not in candidates:
                candidates.append(c)
        with self._lock:
            placeholders = ",".join("?" for _ in candidates)
            rows = self._conn.execute(
                f"SELECT * FROM store_price_overrides WHERE product_id IN ({placeholders})",
                candidates,
            ).fetchall()
        by_id = {str(r["product_id"]): dict(r) for r in rows}
        for c in candidates:
            if c in by_id:
                return by_id[c]
        return None

    def list_store_price_overrides(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM store_price_overrides ORDER BY product_id ASC"
            ).fetchall()
            return [dict(r) for r in rows]

    def set_store_price_override(
        self,
        *,
        product_id: str,
        points_cost: int,
        title: str = "",
        description: str = "",
    ) -> dict[str, Any]:
        now = time.time()
        with self._lock, self._conn:
            self._conn.execute(
                """
                INSERT INTO store_price_overrides (product_id, points_cost, title, description, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(product_id) DO UPDATE SET
                    points_cost = excluded.points_cost,
                    title = excluded.title,
                    description = excluded.description,
                    updated_at = excluded.updated_at
                """,
                (product_id.strip(), max(0, int(points_cost)), title.strip(), description.strip(), now),
            )
            row = self._conn.execute(
                "SELECT * FROM store_price_overrides WHERE product_id = ?",
                (product_id.strip(),),
            ).fetchone()
            return dict(row)

    def delete_store_price_override(self, product_id: str) -> bool:
        with self._lock, self._conn:
            cur = self._conn.execute(
                "DELETE FROM store_price_overrides WHERE product_id = ?", (product_id,)
            )
            return cur.rowcount > 0

    def purchase_store_item(
        self,
        *,
        account_id: int,
        product_id: str,
        points_cost: int,
        item_title: str = "",
        member_id: int | None = None,
        auto_verify: bool = False,
    ) -> tuple[bool, dict[str, Any]]:
        cost = max(0, int(points_cost))
        now = time.time()
        with self._lock, self._conn:
            acct = self._conn.execute(
                "SELECT * FROM private_accounts WHERE account_id = ?", (account_id,)
            ).fetchone()
            if acct is None:
                return False, {"error": "account_not_found"}
            balance = int(acct["playtime_points"])
            if balance < cost:
                return False, {
                    "error": "insufficient_points",
                    "balance": balance,
                    "required": cost,
                    "missing": cost - balance,
                }
            new_balance = balance - cost
            receipt_token = f"sfp-pt-{secrets.token_hex(12)}"
            eff_member_id = member_id if member_id is not None else acct["member_id"]
            self._conn.execute(
                "UPDATE private_accounts SET playtime_points = ? WHERE account_id = ?",
                (new_balance, account_id),
            )
            status = "verified" if auto_verify else "purchased"
            verified_at = now if auto_verify else None
            tx_row = self._conn.execute(
                """
                INSERT INTO store_purchases (
                    account_id, member_id, product_id, item_title,
                    points_cost, receipt_token, status, created_at, verified_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                RETURNING id
                """,
                (
                    account_id,
                    eff_member_id,
                    product_id,
                    item_title or product_id,
                    cost,
                    receipt_token,
                    status,
                    now,
                    verified_at,
                ),
            ).fetchone()
            tx_id = int(tx_row["id"])
            return True, {
                "tx_id": tx_id,
                "receipt_token": receipt_token,
                "product_id": product_id,
                "item_title": item_title or product_id,
                "cost": cost,
                "balance": new_balance,
            }

    def redeem_reward_pack(
        self,
        *,
        account_id: int,
        member_id: int,
        product_id: str,
        points_cost: int,
        item_title: str,
        gift_title: str,
        reward_spec: str,
        message: str,
    ) -> tuple[bool, dict[str, Any]]:
        """Atomically deduct points, record verified purchase, and queue Ad-Hoc reward gift."""
        cost = max(0, int(points_cost))
        now = time.time()
        with self._lock, self._conn:
            acct = self._conn.execute(
                "SELECT * FROM private_accounts WHERE account_id = ?", (account_id,)
            ).fetchone()
            if acct is None:
                return False, {"error": "account_not_found"}
            balance = int(acct["playtime_points"])
            if balance < cost:
                return False, {
                    "error": "insufficient_points",
                    "balance": balance,
                    "required": cost,
                    "missing": cost - balance,
                }
            new_balance = balance - cost
            receipt_token = f"sfp-pt-{secrets.token_hex(12)}"
            self._conn.execute(
                "UPDATE private_accounts SET playtime_points = ? WHERE account_id = ?",
                (new_balance, account_id),
            )
            p_row = self._conn.execute(
                """
                INSERT INTO store_purchases (
                    account_id, member_id, product_id, item_title,
                    points_cost, receipt_token, status, created_at, verified_at
                ) VALUES (?, ?, ?, ?, ?, ?, 'verified', ?, ?)
                RETURNING id
                """,
                (
                    account_id,
                    member_id,
                    product_id,
                    item_title or product_id,
                    cost,
                    receipt_token,
                    now,
                    now,
                ),
            ).fetchone()
            g_row = self._conn.execute(
                """
                INSERT INTO adhoc_gifts
                    (member_id, gift_type, reward_spec, title, message, status, created_at)
                VALUES (?, 1, ?, ?, ?, 'pending', ?)
                RETURNING id
                """,
                (member_id, reward_spec.strip(), gift_title.strip(), message.strip(), now),
            ).fetchone()
            return True, {
                "tx_id": int(p_row["id"]),
                "gift_id": int(g_row["id"]),
                "receipt_token": receipt_token,
                "product_id": product_id,
                "item_title": item_title or product_id,
                "cost": cost,
                "balance": new_balance,
            }

    def adjust_playtime_points(self, account_id: int, delta: int) -> dict[str, Any] | None:
        """Atomically credit or debit Playtime Points for `account_id`."""
        with self._lock, self._conn:
            acct = self._conn.execute(
                "SELECT account_id, member_id, playtime_points, username, display_name FROM private_accounts WHERE account_id = ?",
                (int(account_id),),
            ).fetchone()
            if acct is None:
                return None
            cur_pts = int(acct["playtime_points"])
            new_pts = max(0, cur_pts + int(delta))
            self._conn.execute(
                "UPDATE private_accounts SET playtime_points = ? WHERE account_id = ?",
                (new_pts, int(account_id)),
            )
            return {
                "account_id": int(acct["account_id"]),
                "member_id": acct["member_id"],
                "username": acct["username"],
                "display_name": acct["display_name"],
                "previous_balance": cur_pts,
                "delta": int(delta),
                "balance": new_pts,
            }

    def send_player_gift(
        self,
        *,
        sender_account_id: int,
        target_member_id: int,
        points_cost: int,
        reward_spec: str,
        gift_title: str,
        message: str,
    ) -> tuple[bool, dict[str, Any]]:
        """Atomically spend Playtime Points to queue an Ad-Hoc gift to another player's member_id."""
        cost = max(0, int(points_cost))
        now = time.time()
        with self._lock, self._conn:
            acct = self._conn.execute(
                "SELECT * FROM private_accounts WHERE account_id = ?", (int(sender_account_id),)
            ).fetchone()
            if acct is None:
                return False, {"error": "account_not_found"}
            balance = int(acct["playtime_points"])
            if balance < cost:
                return False, {
                    "error": "insufficient_points",
                    "balance": balance,
                    "required": cost,
                    "missing": cost - balance,
                }
            target_mem = self._conn.execute(
                "SELECT member_id, display_name FROM cloudcell_members WHERE member_id = ?",
                (int(target_member_id),),
            ).fetchone()
            if target_mem is None:
                return False, {"error": "recipient_not_found"}
            new_balance = balance - cost
            self._conn.execute(
                "UPDATE private_accounts SET playtime_points = ? WHERE account_id = ?",
                (new_balance, int(sender_account_id)),
            )
            g_row = self._conn.execute(
                """
                INSERT INTO adhoc_gifts
                    (member_id, gift_type, reward_spec, title, message, status, created_at)
                VALUES (?, 1, ?, ?, ?, 'pending', ?)
                RETURNING id
                """,
                (
                    int(target_member_id),
                    reward_spec.strip(),
                    gift_title.strip(),
                    message.strip(),
                    now,
                ),
            ).fetchone()
            return True, {
                "gift_id": int(g_row["id"]),
                "target_member_id": int(target_member_id),
                "target_name": str(target_mem["display_name"] or target_member_id),
                "cost": cost,
                "balance": new_balance,
            }

    def verify_store_receipt(
        self,
        receipt_token: str,
        *,
        product_id: str | None = None,
        member_id: int | None = None,
    ) -> dict[str, Any] | None:
        clean = (receipt_token or "").strip()
        if not clean:
            return None
        now = time.time()
        with self._lock, self._conn:
            row = self._conn.execute(
                "SELECT * FROM store_purchases WHERE receipt_token = ?", (clean,)
            ).fetchone()
            if row is None:
                return None
            if product_id:
                req_bare = product_id.strip().removeprefix("com.ea.mtx.")
                row_bare = str(row["product_id"]).strip().removeprefix("com.ea.mtx.")
                if req_bare != row_bare:
                    return None
            if member_id is not None and 0 < int(member_id) < 2147483647:
                if row["member_id"] is not None and int(row["member_id"]) != int(member_id):
                    return None
            if row["status"] != "verified":
                self._conn.execute(
                    "UPDATE store_purchases SET status = 'verified', verified_at = ? WHERE id = ?",
                    (now, int(row["id"])),
                )
                row = self._conn.execute(
                    "SELECT * FROM store_purchases WHERE id = ?", (int(row["id"]),)
                ).fetchone()
            return dict(row)

    def list_store_purchases(self, limit: int = 100) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT p.*, a.username, a.display_name
                FROM store_purchases p
                LEFT JOIN private_accounts a ON a.account_id = p.account_id
                ORDER BY p.id DESC LIMIT ?
                """,
                (limit,),
            ).fetchall()
            return [dict(r) for r in rows]

    # ------------------------------------------------------------------
    # Party Boat leaderboards (SubSync 10499 BulkRequest)
    # ------------------------------------------------------------------
    def upsert_leaderboard_stat(
        self, member_id: int, stat1: int, stat2: int, stat3: int
    ) -> None:
        now = time.time()
        with self._lock, self._conn:
            self._conn.execute(
                """
                INSERT INTO leaderboard_stats (member_id, stat1, stat2, stat3, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(member_id) DO UPDATE SET
                    stat1 = excluded.stat1,
                    stat2 = excluded.stat2,
                    stat3 = excluded.stat3,
                    updated_at = excluded.updated_at
                """,
                (int(member_id), int(stat1), int(stat2), int(stat3), now),
            )

    def list_leaderboard_stats(
        self, offset: int = 0, limit: int = 100
    ) -> list[dict[str, Any]]:
        safe_offset = max(0, int(offset))
        safe_limit = max(1, min(500, int(limit)))
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT member_id, stat1, stat2, stat3, updated_at
                FROM leaderboard_stats
                WHERE member_id > 0 AND member_id < 2147483647
                ORDER BY stat1 DESC, member_id ASC
                LIMIT ? OFFSET ?
                """,
                (safe_limit, safe_offset),
            ).fetchall()
            return [dict(r) for r in rows]

    def list_leaderboard_enriched(self, limit: int = 100) -> list[dict[str, Any]]:
        safe_limit = max(1, min(500, int(limit)))
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT
                    l.member_id,
                    l.stat1 AS town_value,
                    l.stat2,
                    l.stat3,
                    l.updated_at,
                    COALESCE(a.username, '') AS username,
                    COALESCE(a.active_title, '') AS active_title,
                    COALESCE(NULLIF(a.display_name, ''), NULLIF(m.display_name, ''), 'Town #' || l.member_id) AS display_name
                FROM leaderboard_stats l
                LEFT JOIN cloudcell_members m ON m.member_id = l.member_id
                LEFT JOIN private_accounts a ON a.member_id = l.member_id
                WHERE l.member_id > 0 AND l.member_id < 2147483647
                ORDER BY l.stat1 DESC, l.member_id ASC
                LIMIT ?
                """,
                (safe_limit,),
            ).fetchall()
            return [dict(r) for r in rows]

    # ------------------------------------------------------------------
    # Persistent key-value server settings (e.g. Playtime Economy rates)
    # ------------------------------------------------------------------
    def get_kv(self, key: str) -> str | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT value FROM server_kv WHERE key = ?", (str(key),)
            ).fetchone()
            return str(row["value"]) if row is not None else None

    def get_all_kv(self) -> dict[str, str]:
        with self._lock:
            rows = self._conn.execute("SELECT key, value FROM server_kv").fetchall()
            return {str(r["key"]): str(r["value"]) for r in rows}

    def set_kv(self, key: str, value: str) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                """
                INSERT INTO server_kv (key, value) VALUES (?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value
                """,
                (str(key), str(value)),
            )

    # ------------------------------------------------------------------
    # Traffic capture (async batched + auto-pruned + token-redacted)
    # ------------------------------------------------------------------
    def log_traffic(
        self,
        *,
        method: str,
        host: str,
        path: str,
        query: str,
        status_code: int,
        req_size: int,
        resp_size: int,
        note: str = "",
        req_preview: bytes = b"",
    ) -> None:
        if self._closed:
            return
        entry = (
            time.time(),
            method,
            host,
            path,
            _redact_query_tokens(query),
            status_code,
            req_size,
            resp_size,
            note,
            redact_secret_json_fields(req_preview[:512]).hex() if req_preview else "",
        )
        should_wake = False
        with self._traffic_lock:
            self._traffic_queue.append(entry)
            if len(self._traffic_queue) >= 32:
                should_wake = True
        if should_wake:
            self._traffic_wake.set()

    def recent_traffic(self, limit: int = 50) -> list[dict[str, Any]]:
        self.flush_traffic_log()
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM traffic_log ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
            return [dict(r) for r in rows]

    def _db_files_size_bytes(self) -> int:
        return self._conn.db_size_bytes()

    def stats(self) -> dict[str, int]:
        self.flush_traffic_log()
        with self._lock:
            devices = self._conn.execute("SELECT COUNT(*) AS cnt FROM synergy_devices").fetchone()["cnt"]
            members = self._conn.execute("SELECT COUNT(*) AS cnt FROM cloudcell_members").fetchone()["cnt"]
            requests = self._conn.execute("SELECT COUNT(*) AS cnt FROM traffic_log").fetchone()["cnt"]
            pending_gifts = self._conn.execute(
                "SELECT COUNT(*) AS cnt FROM adhoc_gifts WHERE status = 'pending'"
            ).fetchone()["cnt"]
            saves = self._conn.execute("SELECT COUNT(*) AS cnt FROM cloud_saves").fetchone()["cnt"]
            accounts = self._conn.execute("SELECT COUNT(*) AS cnt FROM private_accounts").fetchone()["cnt"]
            purchases = self._conn.execute("SELECT COUNT(*) AS cnt FROM store_purchases").fetchone()["cnt"]
            return {
                "synergy_devices": int(devices),
                "cloudcell_members": int(members),
                "logged_requests": int(requests),
                "pending_gifts": int(pending_gifts),
                "cloud_saves": int(saves),
                "private_accounts": int(accounts),
                "store_purchases": int(purchases),
                "db_size_bytes": self._db_files_size_bytes(),
            }

    def cleanup_database(self, *, clear_traffic: bool = True) -> dict[str, int]:
        """Prune orphaned relational rows, optionally clear traffic_log, and VACUUM/checkpoint."""
        self.flush_traffic_log(force=True)
        size_before = self._db_files_size_bytes()
        with self._lock:
            with self._conn:
                del_purchases = int(
                    self._conn.execute(
                        "DELETE FROM store_purchases WHERE account_id NOT IN (SELECT account_id FROM private_accounts)"
                    ).rowcount
                )
                del_leaderboard = int(
                    self._conn.execute(
                        "DELETE FROM leaderboard_stats WHERE member_id NOT IN (SELECT member_id FROM cloudcell_members)"
                    ).rowcount
                )
                del_deliveries = int(
                    self._conn.execute(
                        "DELETE FROM in_game_message_deliveries "
                        "WHERE msg_id NOT IN (SELECT id FROM in_game_messages) "
                        "   OR member_id NOT IN (SELECT member_id FROM cloudcell_members)"
                    ).rowcount
                )
                del_client_keys = int(
                    self._conn.execute(
                        "DELETE FROM member_client_keys WHERE member_id NOT IN (SELECT member_id FROM cloudcell_members)"
                    ).rowcount
                )
                del_kv = int(
                    self._conn.execute(
                        "DELETE FROM server_kv "
                        "WHERE key LIKE 'cloudsave_bonus_ts:%' "
                        "  AND SUBSTR(key, 20) NOT IN (SELECT CAST(account_id AS TEXT) FROM private_accounts)"
                    ).rowcount
                )
                del_traffic = 0
                if clear_traffic:
                    del_traffic = int(self._conn.execute("DELETE FROM traffic_log").rowcount)

            self._conn.vacuum()

        size_after = self._db_files_size_bytes()
        return {
            "deleted_traffic_rows": del_traffic,
            "deleted_orphan_purchases": del_purchases,
            "deleted_orphan_leaderboard": del_leaderboard,
            "deleted_orphan_deliveries": del_deliveries,
            "deleted_orphan_client_keys": del_client_keys,
            "deleted_orphan_kv": del_kv,
            "size_before_bytes": size_before,
            "size_after_bytes": size_after,
        }

    # ------------------------------------------------------------------
    # Admin Master Users & Sessions (PBKDF2-HMAC-SHA256 Base64 + Tokens)
    # ------------------------------------------------------------------
    @staticmethod
    def _hash_session_token(raw_token: str) -> str:
        return hashlib.sha256((raw_token or "").encode("utf-8")).hexdigest()

    def count_admin_users(self) -> int:
        with self._lock:
            row = self._conn.execute("SELECT COUNT(*) AS cnt FROM admin_users").fetchone()
            return int(row["cnt"]) if row else 0

    def ensure_admin_user(self, username: str, password: str, *, role: str = "admin") -> dict[str, Any]:
        """Create a dedicated Admin Master user if missing; returns sanitized user dict."""
        clean = username.strip()
        if len(clean) < 2 or len(clean) > 32:
            raise ValueError("Admin username must be 2-32 characters.")
        low = clean.lower()
        now = time.time()
        with self._lock, self._conn:
            existing = self._conn.execute(
                "SELECT id, username, role, created_at, updated_at FROM admin_users WHERE username_lower = ?",
                (low,),
            ).fetchone()
            if existing is not None:
                return dict(existing)
            pw_hash = hash_password_b64(password)
            row = self._conn.execute(
                """
                INSERT INTO admin_users (username, username_lower, password_hash, role, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                RETURNING id, username, role, created_at, updated_at
                """,
                (clean, low, pw_hash, role.strip().lower() or "admin", now, now),
            ).fetchone()
            return dict(row)

    def set_admin_password(self, username: str, new_password: str) -> bool:
        low = (username or "").strip().lower()
        if not low:
            return False
        pw_hash = hash_password_b64(new_password)
        now = time.time()
        with self._lock, self._conn:
            cur = self._conn.execute(
                "UPDATE admin_users SET password_hash = ?, updated_at = ? WHERE username_lower = ?",
                (pw_hash, now, low),
            )
            if cur.rowcount > 0:
                self._conn.execute(
                    "DELETE FROM admin_sessions WHERE LOWER(admin_username) = ?",
                    (low,),
                )
                return True
            row = self._conn.execute(
                "SELECT username, role FROM admin_users ORDER BY id ASC LIMIT 1"
            ).fetchone()
            if row is not None and low == "admin":
                return False
            # Also support creating the master user on first password set
            clean = username.strip() or "admin"
            self._conn.execute(
                """
                INSERT INTO admin_users (username, username_lower, password_hash, role, created_at, updated_at)
                VALUES (?, ?, ?, 'admin', ?, ?)
                """,
                (clean, low, pw_hash, now, now),
            )
            return True

    def authenticate_admin(self, *, username: str, password: str) -> dict[str, Any] | None:
        """Authenticate against `admin_users` or `private_accounts` with `role='admin'`."""
        low = (username or "").strip().lower()
        if not low or not password:
            return None
        with self._lock:
            adm = self._conn.execute(
                "SELECT id, username, password_hash, role FROM admin_users WHERE username_lower = ?",
                (low,),
            ).fetchone()
            priv = None
            if adm is None:
                priv = self._conn.execute(
                    "SELECT account_id, username, password_salt, password_hash, role "
                    "FROM private_accounts WHERE username_lower = ? AND role = 'admin'",
                    (low,),
                ).fetchone()
        if adm is not None:
            if not verify_password_b64(password, str(adm["password_hash"])):
                return None
            return {
                "username": str(adm["username"]),
                "role": str(adm["role"] or "admin"),
                "source": "admin_users",
            }
        if priv is not None:
            if self._check_private_password(priv, password=password) not in ("ok", "upgrade"):
                return None
            return {
                "username": str(priv["username"]),
                "role": "admin",
                "source": "private_accounts",
            }
        return None

    def create_admin_session(
        self,
        *,
        username: str,
        role: str = "admin",
        ip_addr: str = "",
        user_agent: str = "",
        ttl_hours: int = 24,
    ) -> dict[str, Any]:
        raw_token = f"sfpadm_{secrets.token_urlsafe(32)}"
        token_hash = self._hash_session_token(raw_token)
        now = time.time()
        expires_at = now + max(1, int(ttl_hours)) * 3600.0
        with self._lock, self._conn:
            self._conn.execute("DELETE FROM admin_sessions WHERE expires_at <= ?", (now,))
            self._conn.execute(
                """
                INSERT INTO admin_sessions
                    (token_hash, admin_username, role, ip_addr, user_agent, created_at, expires_at, last_seen)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (token_hash, username, role, ip_addr[:64], user_agent[:180], now, expires_at, now),
            )
        return {
            "token": raw_token,
            "username": username,
            "role": role,
            "expires_at": expires_at,
        }

    def get_admin_session(self, raw_token: str) -> dict[str, Any] | None:
        if not raw_token:
            return None
        token_hash = self._hash_session_token(raw_token)
        now = time.time()
        with self._lock:
            row = self._conn.execute(
                "SELECT admin_username, role, ip_addr, created_at, expires_at, last_seen "
                "FROM admin_sessions WHERE token_hash = ? AND expires_at > ?",
                (token_hash, now),
            ).fetchone()
            if row is None:
                return None
            # Verify promoted private_account still holds admin role if it isn't in admin_users
            uname_low = str(row["admin_username"]).strip().lower()
            adm = self._conn.execute(
                "SELECT id FROM admin_users WHERE username_lower = ?", (uname_low,)
            ).fetchone()
            if adm is None:
                priv = self._conn.execute(
                    "SELECT role FROM private_accounts WHERE username_lower = ?", (uname_low,)
                ).fetchone()
                if priv is None or str(priv["role"] or "").lower() != "admin":
                    with self._conn:
                        self._conn.execute(
                            "DELETE FROM admin_sessions WHERE token_hash = ?", (token_hash,)
                        )
                    return None
            return {
                "username": str(row["admin_username"]),
                "role": str(row["role"]),
                "ip_addr": str(row["ip_addr"]),
                "created_at": float(row["created_at"]),
                "expires_at": float(row["expires_at"]),
            }

    def revoke_admin_session(self, raw_token: str) -> None:
        if not raw_token:
            return
        token_hash = self._hash_session_token(raw_token)
        with self._lock, self._conn:
            self._conn.execute("DELETE FROM admin_sessions WHERE token_hash = ?", (token_hash,))

    # ------------------------------------------------------------------
    # Plugin Registry (iOS & Android Modular Extensions)
    # ------------------------------------------------------------------
    def upsert_plugin(
        self,
        *,
        plugin_id: str,
        name: str,
        version: str = "1.0.0",
        platform: str = "ios",
        required_role: str = "player",
        filename: str = "",
        description: str = "",
        enabled: bool | None = None,
        sha256: str = "",
        size_bytes: int = 0,
    ) -> dict[str, Any]:
        clean_id = plugin_id.strip()[:80]
        if not clean_id:
            raise ValueError("plugin_id is required")
        clean_role = (required_role or "player").strip().lower()
        if clean_role not in VALID_ACCOUNT_ROLES:
            clean_role = "player"
        now = time.time()
        with self._lock, self._conn:
            existing = self._conn.execute(
                "SELECT enabled FROM plugins WHERE plugin_id = ?", (clean_id,)
            ).fetchone()
            eff_enabled = int(bool(enabled)) if enabled is not None else (int(existing["enabled"]) if existing else 1)
            row = self._conn.execute(
                """
                INSERT INTO plugins (
                    plugin_id, name, version, platform, required_role,
                    filename, description, enabled, sha256, size_bytes, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(plugin_id) DO UPDATE SET
                    name = excluded.name,
                    version = excluded.version,
                    platform = excluded.platform,
                    required_role = CASE WHEN ? != '' THEN excluded.required_role ELSE plugins.required_role END,
                    filename = excluded.filename,
                    description = excluded.description,
                    enabled = excluded.enabled,
                    sha256 = excluded.sha256,
                    size_bytes = excluded.size_bytes,
                    updated_at = excluded.updated_at
                RETURNING *
                """,
                (
                    clean_id,
                    name.strip()[:80] or clean_id,
                    version.strip()[:24] or "1.0.0",
                    platform.strip().lower()[:16] or "ios",
                    clean_role,
                    filename.strip()[:128],
                    description.strip()[:280],
                    eff_enabled,
                    sha256.strip()[:64],
                    max(0, int(size_bytes)),
                    now,
                    required_role.strip() if existing is None else "",
                ),
            ).fetchone()
            return dict(row)

    def update_plugin(
        self,
        plugin_id: str,
        *,
        enabled: bool | None = None,
        required_role: str | None = None,
    ) -> dict[str, Any] | None:
        clean_role: str | None = None
        if required_role is not None:
            clean_role = required_role.strip().lower()
            if clean_role not in VALID_ACCOUNT_ROLES:
                raise ValueError(f"required_role must be one of {VALID_ACCOUNT_ROLES}")
        now = time.time()
        with self._lock, self._conn:
            row = self._conn.execute(
                "SELECT * FROM plugins WHERE plugin_id = ?", (plugin_id,)
            ).fetchone()
            if row is None:
                return None
            new_en = int(bool(enabled)) if enabled is not None else int(row["enabled"])
            new_role = clean_role if clean_role is not None else str(row["required_role"] or "player")
            updated = self._conn.execute(
                """
                UPDATE plugins SET enabled = ?, required_role = ?, updated_at = ?
                WHERE plugin_id = ?
                RETURNING *
                """,
                (new_en, new_role, now, plugin_id),
            ).fetchone()
            return dict(updated)

    def list_plugins(
        self, *, platform: str | None = None, enabled_only: bool = False
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if platform:
            clauses.append("platform = ?")
            params.append(platform.strip().lower())
        if enabled_only:
            clauses.append("enabled = 1")
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        with self._lock:
            rows = self._conn.execute(
                f"SELECT * FROM plugins {where} ORDER BY platform ASC, name ASC",
                params,
            ).fetchall()
            out: list[dict[str, Any]] = []
            for r in rows:
                d = dict(r)
                d["enabled"] = bool(d.get("enabled"))
                out.append(d)
            return out

    def delete_plugin(self, plugin_id: str) -> bool:
        with self._lock, self._conn:
            cur = self._conn.execute("DELETE FROM plugins WHERE plugin_id = ?", (plugin_id,))
            return cur.rowcount > 0

    # ------------------------------------------------------------------
    # Community Events, Achievements, Titles & Architect Submissions
    # ------------------------------------------------------------------
    @staticmethod
    def _event_row_to_dict(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
        d = dict(row)
        d["active"] = bool(d.get("active"))
        d["pt_multiplier"] = float(d.get("pt_multiplier") or 1.0)
        return d

    def create_community_event(
        self,
        *,
        slug: str,
        title: str,
        description: str = "",
        weather: str = "auto",
        time_of_day: str = "auto",
        tweak_preset: str = "",
        pt_multiplier: float = 1.0,
        announcement: str = "",
        starts_at: float | None = None,
        ends_at: float | None = None,
        active: bool = False,
    ) -> dict[str, Any]:
        now = time.time()
        clean_slug = re.sub(r"[^a-zA-Z0-9_-]", "-", (slug or "").strip()).strip("-")[:64]
        if not clean_slug:
            clean_slug = f"event-{int(now)}-{secrets.token_hex(2)}"
        clean_title = (title or "").strip()[:80]
        if not clean_title:
            raise ValueError("title is required")
        mult = max(1.0, min(10.0, float(pt_multiplier or 1.0)))
        s_at = float(starts_at if starts_at is not None else now)
        e_at = float(ends_at if ends_at is not None else (s_at + 48 * 3600.0))
        with self._lock, self._conn:
            if active:
                self._conn.execute("UPDATE community_events SET active = 0 WHERE active = 1")
            row = self._conn.execute(
                """
                INSERT INTO community_events (
                    slug, title, description, weather, time_of_day, tweak_preset,
                    pt_multiplier, announcement, starts_at, ends_at, active, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(slug) DO UPDATE SET
                    title = excluded.title,
                    description = excluded.description,
                    weather = excluded.weather,
                    time_of_day = excluded.time_of_day,
                    tweak_preset = excluded.tweak_preset,
                    pt_multiplier = excluded.pt_multiplier,
                    announcement = excluded.announcement,
                    starts_at = excluded.starts_at,
                    ends_at = excluded.ends_at,
                    active = excluded.active
                RETURNING *
                """,
                (
                    clean_slug,
                    clean_title,
                    (description or "").strip()[:300],
                    (weather or "auto").strip().lower(),
                    (time_of_day or "auto").strip().lower(),
                    (tweak_preset or "").strip().lower(),
                    mult,
                    (announcement or "").strip()[:400],
                    s_at,
                    e_at,
                    1 if active else 0,
                    now,
                ),
            ).fetchone()
            return self._event_row_to_dict(row)

    def list_community_events(self, *, limit: int = 50) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM community_events ORDER BY active DESC, starts_at DESC, id DESC LIMIT ?",
                (max(1, min(int(limit), 200)),),
            ).fetchall()
            return [self._event_row_to_dict(r) for r in rows]

    def get_active_community_event(self) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM community_events WHERE active = 1 ORDER BY id DESC LIMIT 1"
            ).fetchone()
            return self._event_row_to_dict(row) if row is not None else None

    def set_community_event_active(self, event_id: int, active: bool) -> dict[str, Any] | None:
        with self._lock, self._conn:
            if active:
                self._conn.execute("UPDATE community_events SET active = 0 WHERE active = 1")
            row = self._conn.execute(
                "UPDATE community_events SET active = ? WHERE id = ? RETURNING *",
                (1 if active else 0, int(event_id)),
            ).fetchone()
            return self._event_row_to_dict(row) if row is not None else None

    def delete_community_event(self, event_id: int) -> bool:
        with self._lock, self._conn:
            cur = self._conn.execute("DELETE FROM community_events WHERE id = ?", (int(event_id),))
            return cur.rowcount > 0

    def unlock_achievement(
        self,
        *,
        account_id: int,
        achievement_id: str,
        title: str,
        reward_pt: int = 0,
    ) -> dict[str, Any] | None:
        """Unlock `achievement_id` once per account and credit `reward_pt` if newly unlocked."""
        now = time.time()
        pts = max(0, int(reward_pt))
        with self._lock, self._conn:
            acct_row = self._conn.execute(
                "SELECT account_id FROM private_accounts WHERE account_id = ?",
                (int(account_id),),
            ).fetchone()
            if acct_row is None:
                return None
            ins = self._conn.execute(
                """
                INSERT INTO player_achievements (account_id, achievement_id, title, reward_pt, unlocked_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(account_id, achievement_id) DO NOTHING
                RETURNING *
                """,
                (int(account_id), achievement_id, title, pts, now),
            ).fetchone()
            if ins is None:
                return None
            if pts > 0:
                self._conn.execute(
                    "UPDATE private_accounts SET playtime_points = playtime_points + ? WHERE account_id = ?",
                    (pts, int(account_id)),
                )
            return dict(ins)

    def list_player_achievements(self, account_id: int) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM player_achievements WHERE account_id = ? ORDER BY unlocked_at ASC",
                (int(account_id),),
            ).fetchall()
            return [dict(r) for r in rows]

    def list_all_achievements_summary(self) -> dict[str, Any]:
        with self._lock:
            counts_rows = self._conn.execute(
                "SELECT achievement_id, COUNT(*) AS cnt FROM player_achievements GROUP BY achievement_id"
            ).fetchall()
            recent_rows = self._conn.execute(
                """
                SELECT pa.account_id, pa.achievement_id, pa.title, pa.reward_pt, pa.unlocked_at,
                       a.username, a.display_name
                FROM player_achievements pa
                JOIN private_accounts a ON a.account_id = pa.account_id
                ORDER BY pa.unlocked_at DESC LIMIT 30
                """
            ).fetchall()
            return {
                "counts": {str(r["achievement_id"]): int(r["cnt"]) for r in counts_rows},
                "recent": [dict(r) for r in recent_rows],
            }

    def set_account_active_title(self, account_id: int, title: str) -> dict[str, Any] | None:
        clean = (title or "").strip()[:48]
        with self._lock, self._conn:
            row = self._conn.execute(
                "UPDATE private_accounts SET active_title = ? WHERE account_id = ? RETURNING *",
                (clean, int(account_id)),
            ).fetchone()
            return self._public_account(row) if row is not None else None

    def get_account_achievement_metrics(self, account_id: int) -> dict[str, Any] | None:
        with self._lock:
            acct = self._conn.execute(
                "SELECT account_id, member_id, playtime_seconds FROM private_accounts WHERE account_id = ?",
                (int(account_id),),
            ).fetchone()
            if acct is None:
                return None
            mid = acct["member_id"]
            saves_cnt = 0
            town_val = 0
            if mid is not None:
                sr = self._conn.execute(
                    "SELECT COUNT(*) AS cnt FROM cloud_saves WHERE member_id = ?",
                    (int(mid),),
                ).fetchone()
                saves_cnt = int(sr["cnt"]) if sr else 0
                lb = self._conn.execute(
                    "SELECT stat1 FROM leaderboard_stats WHERE member_id = ?",
                    (int(mid),),
                ).fetchone()
                town_val = int(lb["stat1"]) if lb else 0
            pr = self._conn.execute(
                "SELECT COUNT(*) AS cnt FROM store_purchases WHERE account_id = ? AND product_id NOT LIKE 'sfp.reward.%'",
                (int(account_id),),
            ).fetchone()
            arch = self._conn.execute(
                "SELECT COUNT(*) AS cnt FROM architect_submissions WHERE account_id = ? AND status IN ('approved', 'featured')",
                (int(account_id),),
            ).fetchone()
            return {
                "account_id": int(acct["account_id"]),
                "member_id": int(mid) if mid is not None else None,
                "playtime_seconds": int(acct["playtime_seconds"] or 0),
                "cloud_saves_count": saves_cnt,
                "purchases_count": int(pr["cnt"]) if pr else 0,
                "town_value": town_val,
                "approved_architect_count": int(arch["cnt"]) if arch else 0,
            }

    def list_playtime_leaderboard(self, *, limit: int = 20) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT a.account_id, a.username, a.display_name, a.member_id,
                       a.playtime_seconds, a.playtime_points, a.active_title, a.role,
                       COALESCE((SELECT COUNT(*) FROM player_achievements pa WHERE pa.account_id = a.account_id), 0) AS achievements_count
                FROM private_accounts a
                ORDER BY a.playtime_seconds DESC, a.playtime_points DESC, a.account_id ASC
                LIMIT ?
                """,
                (max(1, min(int(limit), 100)),),
            ).fetchall()
            out: list[dict[str, Any]] = []
            for r in rows:
                d = dict(r)
                d["gc_player_id"] = f"G:sfp_{d['account_id']}"
                d["achievements_count"] = int(d.get("achievements_count") or 0)
                out.append(d)
            return out

    def create_architect_submission(
        self,
        *,
        account_id: int,
        member_id: int | None,
        builder_name: str,
        lot_name: str,
        description: str = "",
        style_tag: str = "modern",
        save_slot_key: str = "",
    ) -> dict[str, Any]:
        clean_lot = (lot_name or "").strip()[:80]
        if not clean_lot:
            raise ValueError("lot_name is required")
        clean_builder = (builder_name or "").strip()[:48] or "Builder"
        clean_style = re.sub(r"[^a-zA-Z0-9_-]", "", (style_tag or "modern").strip().lower())[:24] or "modern"
        now = time.time()
        with self._lock, self._conn:
            row = self._conn.execute(
                """
                INSERT INTO architect_submissions (
                    account_id, member_id, builder_name, lot_name, description,
                    style_tag, save_slot_key, votes, status, admin_note, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, 0, 'pending', '', ?)
                RETURNING *
                """,
                (
                    int(account_id),
                    int(member_id) if member_id is not None else None,
                    clean_builder,
                    clean_lot,
                    (description or "").strip()[:300],
                    clean_style,
                    (save_slot_key or "").strip()[:64],
                    now,
                ),
            ).fetchone()
            return dict(row)

    def list_architect_submissions(
        self,
        *,
        statuses: tuple[str, ...] | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        with self._lock:
            if statuses:
                placeholders = ", ".join(["?"] * len(statuses))
                rows = self._conn.execute(
                    f"""
                    SELECT s.*, a.username, a.active_title
                    FROM architect_submissions s
                    LEFT JOIN private_accounts a ON a.account_id = s.account_id
                    WHERE s.status IN ({placeholders})
                    ORDER BY CASE WHEN s.status = 'featured' THEN 0 ELSE 1 END,
                             s.votes DESC, s.created_at DESC
                    LIMIT ?
                    """,
                    (*statuses, max(1, min(int(limit), 200))),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    """
                    SELECT s.*, a.username, a.active_title
                    FROM architect_submissions s
                    LEFT JOIN private_accounts a ON a.account_id = s.account_id
                    ORDER BY CASE WHEN s.status = 'pending' THEN 0 WHEN s.status = 'featured' THEN 1 ELSE 2 END,
                             s.created_at DESC
                    LIMIT ?
                    """,
                    (max(1, min(int(limit), 200)),),
                ).fetchall()
            return [dict(r) for r in rows]

    def update_architect_submission(
        self,
        submission_id: int,
        *,
        status: str | None = None,
        admin_note: str | None = None,
    ) -> dict[str, Any] | None:
        valid = ("pending", "approved", "featured", "rejected")
        clean_status = status.strip().lower() if status is not None else None
        if clean_status is not None and clean_status not in valid:
            raise ValueError(f"status must be one of {valid}")
        now = time.time()
        with self._lock, self._conn:
            cur = self._conn.execute(
                "SELECT * FROM architect_submissions WHERE id = ?",
                (int(submission_id),),
            ).fetchone()
            if cur is None:
                return None
            new_status = clean_status if clean_status is not None else str(cur["status"])
            new_note = (admin_note.strip()[:200] if admin_note is not None else str(cur["admin_note"] or ""))
            row = self._conn.execute(
                """
                UPDATE architect_submissions
                SET status = ?, admin_note = ?, reviewed_at = ?
                WHERE id = ?
                RETURNING *
                """,
                (new_status, new_note, now, int(submission_id)),
            ).fetchone()
            return dict(row) if row is not None else None

    def delete_architect_submission(self, submission_id: int) -> bool:
        with self._lock, self._conn:
            self._conn.execute(
                "DELETE FROM architect_votes WHERE submission_id = ?",
                (int(submission_id),),
            )
            cur = self._conn.execute(
                "DELETE FROM architect_submissions WHERE id = ?",
                (int(submission_id),),
            )
            return cur.rowcount > 0

    def vote_architect_submission(
        self, submission_id: int, account_id: int
    ) -> tuple[bool, int | None]:
        """Cast one vote per account on an approved/featured Architect submission."""
        now = time.time()
        with self._lock, self._conn:
            sub = self._conn.execute(
                "SELECT id, status, votes FROM architect_submissions WHERE id = ?",
                (int(submission_id),),
            ).fetchone()
            if sub is None or str(sub["status"]) not in ("approved", "featured"):
                return False, None
            ins = self._conn.execute(
                """
                INSERT INTO architect_votes (submission_id, account_id, created_at)
                VALUES (?, ?, ?)
                ON CONFLICT(submission_id, account_id) DO NOTHING
                RETURNING submission_id
                """,
                (int(submission_id), int(account_id), now),
            ).fetchone()
            if ins is None:
                return False, int(sub["votes"] or 0)
            upd = self._conn.execute(
                "UPDATE architect_submissions SET votes = votes + 1 WHERE id = ? RETURNING votes",
                (int(submission_id),),
            ).fetchone()
            return True, int(upd["votes"]) if upd is not None else int(sub["votes"] or 0) + 1
