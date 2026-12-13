"""Client-side login hashing, public-server rate limits, log redaction and the update prompt."""

from __future__ import annotations

import hashlib
import io
import subprocess
import tarfile
import time
from pathlib import Path

from fastapi.testclient import TestClient

from sfp_server.app import create_app
from sfp_server.config import ServerSettings
from sfp_server.private.guard import SlidingWindowLimiter, UpdateNotifier, parse_version, read_deb_version
from sfp_server.storage import login_prehash, redact_secret_json_fields

REPO = Path(__file__).resolve().parent.parent


def _cfg(tmp_path: Path) -> ServerSettings:
    return ServerSettings(
        data_dir=tmp_path / "data",
        assets_dir=tmp_path / "assets",
        certs_dir=tmp_path / "certs",
        routing_mode="multi_domain",
    )


def _write_deb(path: Path, version: str) -> None:
    """Minimal ar-format .deb with a gzip control archive (what build.sh's dpkg-deb -Zgzip makes)."""
    ctl = f"Package: com.sfp.private.core\nVersion: {version}\nArchitecture: iphoneos-arm\n".encode()
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        ti = tarfile.TarInfo("./control")
        ti.size = len(ctl)
        tf.addfile(ti, io.BytesIO(ctl))
    members = [(b"debian-binary", b"2.0\n"), (b"control.tar.gz", buf.getvalue()), (b"data.tar.gz", b"")]
    out = bytearray(b"!<arch>\n")
    for name, data in members:
        out += name.ljust(16) + b"0".ljust(12) + b"0".ljust(6) + b"0".ljust(6) + b"100644".ljust(8)
        out += str(len(data)).encode().ljust(10) + b"`\n" + data + (b"\n" if len(data) & 1 else b"")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(bytes(out))


def test_login_prehash_matches_spec() -> None:
    expected = hashlib.pbkdf2_hmac("sha1", b"secret123", b"sfp-login-v1:alice", 10_000, 32).hex()
    assert login_prehash("  Alice ", "secret123") == expected
    assert len(expected) == 64


def test_prehash_matches_an_independent_pbkdf2(tmp_path: Path) -> None:
    """Cross-check with OpenSSL's PBKDF2 (a different implementation, like CommonCrypto on iOS)."""
    try:
        out = subprocess.run(
            ["openssl", "kdf", "-keylen", "32", "-kdfopt", "digest:SHA1", "-kdfopt", "pass:secret123",
             "-kdfopt", "salt:sfp-login-v1:alice", "-kdfopt", "iter:10000", "PBKDF2"],
            capture_output=True, text=True, check=True,
        ).stdout
    except (OSError, subprocess.CalledProcessError):
        import pytest

        pytest.skip("openssl kdf not available")
    assert out.strip().replace(":", "").lower() == login_prehash("Alice", "secret123")


def test_hashed_login_register_and_legacy_upgrade(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    app = create_app(cfg)
    with TestClient(app) as client:
        storage = app.state.storage if hasattr(app.state, "storage") else None
        # New account created by a 2.6.4 client: the password never reaches the server
        pre = login_prehash("Bob", "hunter22")
        r = client.post("/private/register", json={"username": "Bob", "password_prehash": pre}).json()
        assert r["ok"] is True
        assert client.post("/private/login", json={"username": "bob", "password_prehash": pre}).json()["ok"] is True
        # Old clients (typed password) still work on the same account
        assert client.post("/private/login", json={"username": "Bob", "password": "hunter22"}).json()["ok"] is True
        bad = client.post("/private/login", json={"username": "Bob", "password_prehash": login_prehash("Bob", "nope")})
        assert bad.json()["ok"] is False and "code" not in bad.json()

        # Legacy account (created by an old client before v2 records existed)
        if storage is None:
            from sfp_server.storage import ServerStorage

            storage = ServerStorage(cfg.db_path)
        salt = "00" * 16
        legacy_hash = storage._hash_password("oldpass1", salt)
        r = client.post("/private/register", json={"username": "Carol", "password": "temp-pass"}).json()
        with storage._lock, storage._conn:
            storage._conn.execute(
                "UPDATE private_accounts SET password_salt = ?, password_hash = ? WHERE username_lower = 'carol'",
                (salt, legacy_hash),
            )
        pre_c = login_prehash("Carol", "oldpass1")
        first = client.post("/private/login", json={"username": "Carol", "password_prehash": pre_c}).json()
        assert first == {"ok": False, "code": "needs_password", "error": "Password upgrade needed."}
        # The one-time typed-password login upgrades the record; hashed logins work afterwards
        assert client.post("/private/login", json={"username": "Carol", "password": "oldpass1"}).json()["ok"] is True
        with storage._lock:
            stored = storage._conn.execute(
                "SELECT password_hash FROM private_accounts WHERE username_lower = 'carol'"
            ).fetchone()[0]
        assert stored.startswith("v2$")
        assert client.post("/private/login", json={"username": "Carol", "password_prehash": pre_c}).json()["ok"] is True
        # A wrong typed password never upgrades anything
        assert client.post("/private/login", json={"username": "Carol", "password": "wrong"}).json()["ok"] is False


def test_failed_logins_and_signups_are_rate_limited(tmp_path: Path) -> None:
    with TestClient(create_app(_cfg(tmp_path))) as client:
        assert client.post("/private/register", json={"username": "Dave", "password": "right-pass"}).json()["ok"]
        for _ in range(10):
            assert client.post("/private/login", json={"username": "Dave", "password": "wrong"}).status_code == 200
        blocked = client.post("/private/login", json={"username": "Dave", "password": "right-pass"})
        assert blocked.status_code == 429 and blocked.json()["ok"] is False
        assert "Too many failed sign-ins" in blocked.json()["error"]
        assert int(blocked.headers["Retry-After"]) > 0

        for i in range(4):  # Dave was the first of 5 sign-ups allowed per hour
            assert client.post("/private/register", json={"username": f"user{i}", "password": "pass1234"}).json()["ok"]
        r = client.post("/private/register", json={"username": "user9", "password": "pass1234"})
        assert r.status_code == 429 and "Too many new accounts" in r.json()["error"]


def test_sliding_window_limiter_expires() -> None:
    lim = SlidingWindowLimiter(max_events=2, window_sec=1.0)
    lim.record("a")
    lim.record("a")
    assert lim.retry_after("a") > 0 and lim.retry_after("b") == 0
    time.sleep(1.05)
    assert lim.retry_after("a") == 0


def test_passwords_are_never_written_to_the_traffic_log(tmp_path: Path) -> None:
    assert redact_secret_json_fields(b'{"username":"a","password":"hun\\"ter2","x":1}') == (
        b'{"username":"a","password":"REDACTED","x":1}'
    )
    assert redact_secret_json_fields(b'{"password_prehash":"abc') == b'{"password_prehash":"REDACTED'
    app = create_app(_cfg(tmp_path))
    with TestClient(app) as client:
        client.post("/private/register", json={"username": "Erin", "password": "TopSecret99"})
        client.post("/private/login", json={"username": "Erin", "password": "TopSecret99"})
        from sfp_server.storage import ServerStorage

        storage = app.state.storage if hasattr(app.state, "storage") else ServerStorage(_cfg(tmp_path).db_path)
        rows = storage.recent_traffic(limit=50)
    hexes = " ".join(str(r.get("req_hex") or "") for r in rows)
    assert rows and b"TopSecret99".hex() not in hexes
    assert b"REDACTED".hex() in hexes


def test_update_prompt_for_outdated_2x_tweaks(tmp_path: Path) -> None:
    deb = tmp_path / "data" / "tweak" / "sfp-private-core.deb"
    _write_deb(deb, "2.6.4")
    assert read_deb_version(deb) == "2.6.4"
    assert parse_version("2.4.0") == (2, 4, 0) and parse_version("junk") is None

    n = UpdateNotifier(deb, repeat_sec=3600)
    assert n.is_outdated("2.4.0") and n.is_outdated("2.6.3")
    assert not n.is_outdated("2.6.4") and not n.is_outdated("2.7.0")
    assert not n.is_outdated("1.9.1")  # iOS 5-7 legacy line: Core 2.x can't run there
    assert n.announcement_for(7) is None  # nothing reported yet
    n.note_version(7, "2.4.0")
    ann = n.announcement_for(7, setup_url="http://fp.idobyte.com/tweak")
    assert ann and ann["title"] == "SFP Update Available" and "2.6.4" in ann["body"]
    assert "http://fp.idobyte.com/tweak" in ann["body"]
    assert n.announcement_for(7) is None  # at most once per repeat window

    # End to end: /private/world records the version, /private/me carries the prompt
    with TestClient(create_app(_cfg(tmp_path))) as client:
        tok = client.post("/private/register", json={"username": "Finn", "password": "pass1234"}).json()["account"][
            "auth_token"
        ]
        hdr = {"Authorization": f"Bearer {tok}", "Host": "fp.idobyte.com"}
        me = client.get("/private/me", headers=hdr).json()
        assert "announcement" not in me
        client.get("/private/world?device_id=x&model=iPad3,4&tweak_ver=2.4.0", headers=hdr)
        me = client.get("/private/me", headers=hdr).json()
        assert me["announcement"]["title"] == "SFP Update Available"
        assert "http://fp.idobyte.com/tweak" in me["announcement"]["body"]
        assert "announcement" not in client.get("/private/me", headers=hdr).json()


def test_core_sends_only_the_login_hash() -> None:
    src = (REPO / "tweak" / "SFPPrivateCore.m").read_text(encoding="utf-8")
    assert "#import <CommonCrypto/CommonKeyDerivation.h>" in src
    assert '@"sfp-login-v1:"' in src
    assert "kCCPRFHmacAlgSHA1, 10000, dk, sizeof(dk)" in src
    assert "[self sendAuthPath:path user:u password:p hashed:YES];" in src
    # The typed password is only sent as the one-time upgrade after "needs_password"
    assert '[SFPJsonStr(json, @"code", @"") isEqualToString:@"needs_password"]' in src
    assert "[self sendAuthPath:path user:u password:p hashed:NO];" in src


def test_rolling_backups_are_mirrored_and_pruned(tmp_path: Path) -> None:
    from sfp_server.scheduler import write_rolling_backup
    from sfp_server.storage import ServerStorage

    mirror = tmp_path / "other-disk" / "sfp-backups"
    cfg = _cfg(tmp_path)
    cfg.rolling_backup_mirror_dir = str(mirror)
    cfg.rolling_backup_mirror_keep = 2
    cfg.ensure_dirs()
    storage = ServerStorage(cfg.db_path)
    for i in range(3):
        (mirror).mkdir(parents=True, exist_ok=True)
        (mirror / f"sfp-auto-2020010{i}_000000.zip").write_bytes(b"old")
    info = write_rolling_backup(storage, cfg)
    assert info["mirrored_to"] == str(mirror / info["filename"])
    kept = sorted(p.name for p in mirror.iterdir())
    assert len(kept) == 2 and info["filename"] in kept
    assert (mirror / info["filename"]).read_bytes() == (cfg.backups_dir / info["filename"]).read_bytes()
    # Off by default
    cfg.rolling_backup_mirror_dir = ""
    assert write_rolling_backup(storage, cfg)["mirrored_to"] == ""
