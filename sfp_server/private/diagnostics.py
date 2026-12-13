"""Diagnostics (crash + performance reports) retention and per-player deletion.

Reports are only accepted from clients that say the player agreed (Core 2.6.5+), are kept
for at most `DIAGNOSTICS_RETENTION_DAYS`, and are deleted when the player turns
diagnostics off.
"""

from __future__ import annotations

import json
import time
from pathlib import Path

DIAGNOSTICS_RETENTION_DAYS = 30
_CRASH_SUFFIXES = (".txt", ".ips", ".crash", ".log")


def _crash_report_user(path: Path) -> str:
    """The `User:` header the server writes at the top of each saved crash report."""
    try:
        with path.open("r", encoding="utf-8", errors="replace") as fh:
            for _ in range(16):
                line = fh.readline()
                if not line or line.startswith("--- REPORT ---"):
                    break
                if line.startswith("User: "):
                    return line[6:].strip()
    except OSError:
        return ""
    return ""


def delete_reports_for_user(crashes_dir: Path, perf_dir: Path, username: str) -> dict[str, int]:
    """Delete every crash report and perf log stored for `username` (case-insensitive)."""
    want = (username or "").strip().lower()
    removed = {"crash_reports": 0, "perf_logs": 0}
    if not want or want == "anonymous":
        return removed
    if crashes_dir.is_dir():
        for p in crashes_dir.iterdir():
            if p.is_file() and p.suffix in _CRASH_SUFFIXES and _crash_report_user(p).lower() == want:
                try:
                    p.unlink()
                    removed["crash_reports"] += 1
                except OSError:
                    pass
    if perf_dir.is_dir():
        for p in perf_dir.glob("*.json"):
            try:
                owner = str(json.loads(p.read_text(encoding="utf-8")).get("username") or "")
            except (OSError, ValueError):
                continue
            if owner.lower() == want:
                for q in (p, p.with_suffix(".txt")):
                    try:
                        q.unlink()
                    except OSError:
                        pass
                removed["perf_logs"] += 1
    return removed


def prune_old_reports(crashes_dir: Path, perf_dir: Path, *, days: int = DIAGNOSTICS_RETENTION_DAYS) -> int:
    """Delete crash reports and perf logs older than `days`. Returns how many files went."""
    cutoff = time.time() - max(1, int(days)) * 86400
    removed = 0
    for d, suffixes in ((crashes_dir, _CRASH_SUFFIXES), (perf_dir, (".json", ".txt"))):
        if not d.is_dir():
            continue
        for p in d.iterdir():
            try:
                if p.is_file() and p.suffix in suffixes and p.stat().st_mtime < cutoff:
                    p.unlink()
                    removed += 1
            except OSError:
                pass
    return removed
