"""Stealth Admin Master Authentication, Rate Limiting & Login Portal."""

from __future__ import annotations

from collections import deque
import html
import json
import re
import threading
import time
from typing import Any
from urllib.parse import parse_qs

from fastapi import Response
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from sfp_server.config import ServerSettings
from sfp_server.storage import ServerStorage

ADMIN_SESSION_COOKIE = "sfp_admin_session"
_PORTAL_PATH_RE = re.compile(r"^/[a-zA-Z0-9_-]{3,40}$")
_RESERVED_PREFIXES = (
    "/admin",
    "/vpn",
    "/private",
    "/tweak",
    "/install",
    "/ca.crt",
    "/profile.mobileconfig",
    "/cdn",
    "/sfp",
    "/android",
    "/CC_",
    "/director",
    "/user",
    "/time",
)


def normalize_portal_path(raw: str | None, fallback: str = "/_sfp_master") -> str:
    val = "/" + (raw or "").strip().strip("/")
    if not _PORTAL_PATH_RE.match(val):
        return fallback
    low = val.lower()
    if any(low == p or low.startswith(p + "/") for p in _RESERVED_PREFIXES):
        raise ValueError(f"Portal path '{val}' conflicts with a reserved server route.")
    return val


def get_active_portal_path(cfg: ServerSettings, storage: ServerStorage) -> str:
    try:
        kv = storage.get_kv("admin_portal_path")
    except Exception:
        kv = None
    if kv:
        try:
            return normalize_portal_path(kv, fallback=cfg.admin_portal_path)
        except ValueError:
            pass
    try:
        return normalize_portal_path(cfg.admin_portal_path, fallback="/_sfp_master")
    except ValueError:
        return "/_sfp_master"


class AdminLoginRateLimiter:
    """Sliding-window per-IP login throttle (`max_failures` within `window_sec`)."""

    def __init__(self, *, max_failures: int = 5, window_sec: float = 300.0) -> None:
        self.max_failures = max(1, int(max_failures))
        self.window_sec = max(10.0, float(window_sec))
        self._lock = threading.Lock()
        self._failures: dict[str, deque[float]] = {}

    def _prune_locked(self, ip: str, now: float) -> deque[float]:
        dq = self._failures.get(ip)
        if dq is None:
            dq = deque()
            self._failures[ip] = dq
        cutoff = now - self.window_sec
        while dq and dq[0] < cutoff:
            dq.popleft()
        return dq

    def is_blocked(self, ip: str) -> tuple[bool, int]:
        now = time.time()
        with self._lock:
            dq = self._prune_locked(ip or "unknown", now)
            if len(dq) >= self.max_failures:
                retry = max(1, int(self.window_sec - (now - dq[0])))
                return True, retry
            return False, 0

    def record_failure(self, ip: str) -> None:
        now = time.time()
        with self._lock:
            dq = self._prune_locked(ip or "unknown", now)
            dq.append(now)

    def clear(self, ip: str) -> None:
        with self._lock:
            self._failures.pop(ip or "unknown", None)


def extract_admin_token_from_headers(headers: Any, cookies: dict[str, str] | None = None) -> str:
    """Read session token from `sfp_admin_session` cookie or `X-SFP-Admin-Token` header."""
    if cookies and ADMIN_SESSION_COOKIE in cookies:
        tok = str(cookies.get(ADMIN_SESSION_COOKIE) or "").strip()
        if tok:
            return tok
    raw_hdr = ""
    if hasattr(headers, "get"):
        raw_hdr = str(headers.get("x-sfp-admin-token") or headers.get("X-SFP-Admin-Token") or "").strip()
        if raw_hdr:
            return raw_hdr
        cookie_hdr = str(headers.get("cookie") or headers.get("Cookie") or "")
        for part in cookie_hdr.split(";"):
            k, _, v = part.strip().partition("=")
            if k.strip() == ADMIN_SESSION_COOKIE and v.strip():
                return v.strip()
    return ""


def render_admin_login_html(portal_path: str) -> str:
    """Return strict-ES5 Material 3 Dark Admin Master login HTML."""
    esc_portal = html.escape(portal_path, quote=True)
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width,initial-scale=1" />
<title>Master Access</title>
<style>
  * {{ box-sizing: border-box; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; }}
  body {{
    margin: 0; min-height: 100vh; display: flex; align-items: center; justify-content: center; padding: 20px;
    background: radial-gradient(circle at 20% 20%, rgba(52,211,153,0.14), transparent 45%), #0c0f14;
    color: #f1f5f9;
  }}
  .sheet {{
    width: 100%; max-width: 400px; background: #111419; border-radius: 24px;
    border: 1px solid rgba(255,255,255,0.12); box-shadow: 0 24px 56px rgba(0,0,0,0.65); overflow: hidden;
  }}
  .head {{
    padding: 22px 24px 18px;
    background: linear-gradient(135deg, rgba(19,53,41,0.65), rgba(17,20,25,0.0));
    border-bottom: 1px solid rgba(255,255,255,0.08); display: flex; align-items: center; gap: 14px;
  }}
  .badge {{
    width: 42px; height: 42px; border-radius: 13px; background: #34d399; color: #052e1e;
    font-weight: 800; font-size: 13px; display: flex; align-items: center; justify-content: center; flex-shrink: 0;
  }}
  h1 {{ margin: 0; font-size: 18px; color: #f1f5f9; }}
  .sub {{ font-size: 12px; color: #9ba7b8; margin-top: 2px; }}
  .body {{ padding: 20px 24px 24px; }}
  label {{ display: block; font-size: 11px; font-weight: 700; color: #9ba7b8; margin-bottom: 6px; text-transform: uppercase; letter-spacing: 0.4px; }}
  input {{
    width: 100%; height: 42px; padding: 0 13px; border-radius: 12px; border: 1px solid rgba(255,255,255,0.12);
    background: #212833; color: #f1f5f9; font-size: 14px; margin-bottom: 14px; outline: none;
  }}
  input:focus {{ border-color: #34d399; }}
  .btn {{
    width: 100%; height: 44px; border: 0; border-radius: 22px; background: #34d399; color: #052e1e;
    font-size: 14px; font-weight: 700; cursor: pointer; margin-top: 4px;
  }}
  .btn:hover {{ background: #4adeaa; }}
  .err {{
    display: none; margin-bottom: 12px; padding: 9px 12px; border-radius: 10px;
    background: #3b1a1f; color: #fca5a5; border: 1px solid rgba(252,165,165,0.28); font-size: 12px; text-align: center;
  }}
  .foot {{ text-align: center; font-size: 11px; color: #8c9bb0; margin-top: 14px; }}
</style>
</head>
<body>
  <div class="sheet">
    <div class="head">
      <div class="badge">M3</div>
      <div>
        <h1>Admin Master Gate</h1>
        <div class="sub">Authorized LAN / VPN Administrators Only</div>
      </div>
    </div>
    <div class="body">
      <div class="err" id="login-err"></div>
      <form id="master-form" onsubmit="return submitMasterLogin(event)">
        <label for="adm-user">Username</label>
        <input id="adm-user" name="username" autocomplete="username" value="admin" required />
        <label for="adm-pass">Master Password</label>
        <input id="adm-pass" name="password" type="password" autocomplete="current-password" placeholder="Enter master password..." required />
        <button class="btn" type="submit" id="login-btn">Unlock Control Center</button>
      </form>
      <div class="foot">Protected by PBKDF2-SHA256 + Session Token</div>
    </div>
  </div>
<script>
function submitMasterLogin(ev) {{
  if (ev && ev.preventDefault) ev.preventDefault();
  var u = document.getElementById("adm-user").value;
  var p = document.getElementById("adm-pass").value;
  var errEl = document.getElementById("login-err");
  var btn = document.getElementById("login-btn");
  errEl.style.display = "none";
  btn.disabled = true;
  btn.textContent = "Verifying...";
  var xhr = new XMLHttpRequest();
  xhr.open("POST", "{esc_portal}/login", true);
  xhr.setRequestHeader("Content-Type", "application/json");
  xhr.onreadystatechange = function() {{
    if (xhr.readyState !== 4) return;
    btn.disabled = false;
    btn.textContent = "Unlock Control Center";
    var data = null;
    try {{ data = JSON.parse(xhr.responseText || "{{}}"); }} catch (e) {{}}
    if (xhr.status >= 200 && xhr.status < 300 && data && data.ok) {{
      window.location.href = "/admin";
      return;
    }}
    errEl.textContent = (data && data.detail) ? data.detail : "Invalid username or password.";
    errEl.style.display = "block";
  }};
  xhr.send(JSON.stringify({{ username: u, password: p }}));
  return false;
}}
</script>
</body>
</html>"""


def handle_stealth_portal_request(
    cfg: ServerSettings,
    storage: ServerStorage,
    rate_limiter: AdminLoginRateLimiter,
    *,
    method: str,
    path: str,
    portal_path: str,
    body_bytes: bytes = b"",
    client_ip: str | None = None,
    user_agent: str = "",
    is_https: bool = False,
    existing_session: dict[str, Any] | None = None,
) -> Response:
    """Serve the stealth Admin Master gate HTML and login POST handler."""
    m = (method or "GET").upper()
    norm_path = path.rstrip("/") or "/"
    norm_portal = portal_path.rstrip("/") or "/"

    if norm_path == norm_portal and m in ("GET", "HEAD"):
        if not cfg.admin_auth_enabled or existing_session is not None:
            return RedirectResponse(url="/admin", status_code=302)
        if m == "HEAD":
            return Response(status_code=200, content=b"", media_type="text/html")
        return HTMLResponse(content=render_admin_login_html(norm_portal))

    if norm_path == f"{norm_portal}/login" and m == "POST":
        ip_key = str(client_ip or "unknown")
        blocked, retry_after = rate_limiter.is_blocked(ip_key)
        if blocked:
            return JSONResponse(
                status_code=429,
                content={"ok": False, "detail": f"Too many failed attempts. Retry in {retry_after}s."},
                headers={"Retry-After": str(retry_after)},
            )
        username = ""
        password = ""
        if body_bytes:
            raw_text = body_bytes.decode("utf-8", errors="replace").strip()
            if raw_text.startswith("{"):
                try:
                    parsed = json.loads(raw_text)
                    if isinstance(parsed, dict):
                        username = str(parsed.get("username") or "").strip()
                        password = str(parsed.get("password") or "")
                except json.JSONDecodeError:
                    pass
            else:
                qs = parse_qs(raw_text, keep_blank_values=True)
                username = str((qs.get("username") or [""])[0]).strip()
                password = str((qs.get("password") or [""])[0])

        auth = storage.authenticate_admin(username=username, password=password)
        if auth is None:
            rate_limiter.record_failure(ip_key)
            return JSONResponse(
                status_code=401,
                content={"ok": False, "detail": "Invalid username or password."},
            )

        rate_limiter.clear(ip_key)
        ttl_hours = max(1, int(cfg.admin_session_ttl_hours))
        ttl_sec = ttl_hours * 3600
        sess = storage.create_admin_session(
            username=str(auth["username"]),
            role=str(auth["role"]),
            ip_addr=ip_key,
            user_agent=user_agent,
            ttl_hours=ttl_hours,
        )
        resp = JSONResponse(
            status_code=200,
            content={"ok": True, "username": auth["username"], "role": auth["role"], "token": sess["token"]},
        )
        resp.set_cookie(
            key=ADMIN_SESSION_COOKIE,
            value=str(sess["token"]),
            max_age=ttl_sec,
            path="/",
            httponly=True,
            samesite="lax",
            secure=bool(is_https),
        )
        return resp

    return Response(content="Not Found", status_code=404, media_type="text/plain")
