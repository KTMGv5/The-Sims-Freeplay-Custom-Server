"""Public-server protection for player accounts, plus the "update available" prompt.

- `SlidingWindowLimiter`: per-key event counter (failed logins, sign-ups per IP).
- `read_deb_version`: the Version field of a gzip-packed .deb (what build.sh produces).
- `UpdateNotifier`: remembers the tweak version each account last reported and
  hands out a one-off announcement when it is older than the served Core .deb.
"""

from __future__ import annotations

import io
import re
import tarfile
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any


class SlidingWindowLimiter:
    """At most `max_events` per key within `window_sec`."""

    def __init__(self, *, max_events: int, window_sec: float, max_keys: int = 20_000) -> None:
        self.max_events = max(1, int(max_events))
        self.window_sec = max(1.0, float(window_sec))
        self.max_keys = max(100, int(max_keys))
        self._lock = threading.Lock()
        self._events: dict[str, deque[float]] = {}

    def _prune_locked(self, key: str, now: float) -> deque[float]:
        dq = self._events.get(key)
        if dq is None:
            if len(self._events) >= self.max_keys:
                # Drop keys with no recent events first; never grow without bound
                cutoff = now - self.window_sec
                for k in [k for k, v in self._events.items() if not v or v[-1] < cutoff]:
                    del self._events[k]
                if len(self._events) >= self.max_keys:
                    self._events.pop(next(iter(self._events)))
            dq = deque()
            self._events[key] = dq
        cutoff = now - self.window_sec
        while dq and dq[0] < cutoff:
            dq.popleft()
        return dq

    def retry_after(self, key: str) -> int:
        """Seconds until `key` may try again; 0 when it is not limited."""
        now = time.time()
        with self._lock:
            dq = self._prune_locked(key or "unknown", now)
            if len(dq) >= self.max_events:
                return max(1, int(self.window_sec - (now - dq[0])) + 1)
            return 0

    def record(self, key: str) -> None:
        now = time.time()
        with self._lock:
            self._prune_locked(key or "unknown", now).append(now)

    def clear(self, key: str) -> None:
        with self._lock:
            self._events.pop(key or "unknown", None)


def client_ip(request: Any) -> str:
    client = getattr(request, "client", None)
    return str(getattr(client, "host", "") or "unknown")


def parse_version(text: str) -> tuple[int, ...] | None:
    m = re.match(r"^\s*v?(\d+(?:\.\d+){0,3})", text or "")
    if not m:
        return None
    return tuple(int(x) for x in m.group(1).split("."))


def _ar_members(raw: bytes):
    if not raw.startswith(b"!<arch>\n"):
        return
    pos = 8
    while pos + 60 <= len(raw):
        hdr = raw[pos : pos + 60]
        name = hdr[:16].decode("ascii", "replace").strip().rstrip("/")
        try:
            size = int(hdr[48:58].decode("ascii").strip())
        except ValueError:
            return
        start = pos + 60
        yield name, raw[start : start + size]
        pos = start + size + (size & 1)


def read_deb_control(raw: bytes) -> str:
    """The control file of a .deb ("" if it has none)."""
    for name, data in _ar_members(raw):
        if not name.startswith("control.tar"):
            continue
        try:
            with tarfile.open(fileobj=io.BytesIO(data), mode="r:*") as tf:
                for member in tf.getmembers():
                    if member.name.lstrip("./") == "control" and member.isfile():
                        fh = tf.extractfile(member)
                        return fh.read().decode("utf-8", "replace") if fh else ""
        except (tarfile.TarError, EOFError, OSError, ValueError):
            return ""
        return ""
    return ""


_DEB_VERSION_CACHE: dict[str, tuple[float, int, str]] = {}
_DEB_VERSION_LOCK = threading.Lock()


def read_deb_version(path: Path) -> str:
    """`Version:` from a .deb's control file ("" if missing/unreadable). Cached by mtime+size."""
    try:
        st = path.stat()
    except OSError:
        return ""
    key = str(path)
    with _DEB_VERSION_LOCK:
        hit = _DEB_VERSION_CACHE.get(key)
        if hit and hit[0] == st.st_mtime and hit[1] == st.st_size:
            return hit[2]
    version = ""
    try:
        m = re.search(r"^Version:\s*(\S+)", read_deb_control(path.read_bytes()), re.M)
        version = m.group(1) if m else ""
    except OSError:
        pass
    with _DEB_VERSION_LOCK:
        _DEB_VERSION_CACHE[key] = (st.st_mtime, st.st_size, version)
    return version


class UpdateNotifier:
    """Tracks reported tweak versions and builds the "update available" announcement."""

    def __init__(self, core_deb: Path, *, repeat_sec: float = 12 * 3600) -> None:
        self.core_deb = core_deb
        self.repeat_sec = float(repeat_sec)
        self._lock = threading.Lock()
        self._reported: dict[int, str] = {}
        self._last_shown: dict[int, float] = {}

    def latest_version(self) -> str:
        return read_deb_version(self.core_deb)

    def note_version(self, account_id: int, tweak_ver: str) -> None:
        if not tweak_ver or parse_version(tweak_ver) is None:
            return
        with self._lock:
            self._reported[int(account_id)] = tweak_ver.strip()[:32]

    def reported_version(self, account_id: int) -> str:
        with self._lock:
            return self._reported.get(int(account_id), "")

    def is_outdated(self, tweak_ver: str) -> bool:
        have = parse_version(tweak_ver)
        want = parse_version(self.latest_version())
        # Same major line only: 1.x is the iOS 5-7 legacy tweak, which can't run 2.x Core
        return bool(have and want and have[0] == want[0] and have < want)

    def announcement_for(self, account_id: int, *, setup_url: str = "") -> dict[str, Any] | None:
        """The update prompt for this account, at most once per `repeat_sec`."""
        reported = self.reported_version(account_id)
        latest = self.latest_version()
        if not reported or not self.is_outdated(reported):
            return None
        now = time.time()
        with self._lock:
            last = self._last_shown.get(int(account_id), 0.0)
            if now - last < self.repeat_sec:
                return None
            self._last_shown[int(account_id)] = now
        body = (
            f"SFP Private {latest} is out. Install the new Core and Addons"
            + (f" from {setup_url}" if setup_url else " from your server's /tweak page")
            + ", then restart the game."
        )
        # A fresh id each time so the tweak (which hides ids it has already shown) displays it
        return {"id": f"sfp-update-{latest}-{int(now)}", "title": "SFP Update Available", "body": body}
