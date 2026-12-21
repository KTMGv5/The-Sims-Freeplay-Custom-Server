"""In-memory telemetry, remote engine manipulation, live I/O tap, and JSON response rules bridge."""

from __future__ import annotations

from collections import deque
import copy
import threading
import time
from typing import Any


VALID_DEV_COMMAND_TYPES = frozenset(
    {
        "set_var",
        "reset_var",
        "reset_all_vars",
        "trigger_action",
        "refresh_snapshot",
        "set_weather",
        "clear_io",
    }
)


def _deep_merge(base: dict[str, Any], patch: dict[str, Any]) -> dict[str, Any]:
    """Recursively merge `patch` into a deep copy of `base`."""
    out = copy.deepcopy(base)
    for k, v in patch.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


class DevBridge:
    """Thread-safe ephemeral state bridging connected game clients and the Admin Dev Lab."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._devices: dict[str, dict[str, Any]] = {}
        self._io_ring: deque[dict[str, Any]] = deque(maxlen=250)
        self._seen_io_keys: set[tuple[str, float, str, str, int, int]] = set()
        self._commands: deque[dict[str, Any]] = deque(maxlen=150)
        self._next_cmd_id = 1
        self._rules: dict[int, dict[str, Any]] = {}
        self._next_rule_id = 1
        self._alias_groups: dict[str, set[str]] = {}

    def _register_aliases_locked(self, keys: list[str]) -> set[str]:
        merged = {k for k in keys if k}
        for k in list(merged):
            existing = self._alias_groups.get(k)
            if existing:
                merged.update(existing)
        for k in merged:
            self._alias_groups[k] = merged
        return merged

    def record_telemetry(self, device_key: str, payload: dict[str, Any]) -> dict[str, Any]:
        clean_key = (device_key or "").strip() or "unknown-device"
        now = time.time()
        vars_raw = list(payload.get("engine_vars") or [])[:300]
        actions_raw = list(payload.get("engine_actions") or [])[:160]
        io_raw = list(payload.get("recent_io") or [])[:80]
        diag_raw = dict(payload.get("weather_diag") or {})

        entry: dict[str, Any] = {
            "device_key": clean_key,
            "member_id": payload.get("member_id"),
            "account_id": payload.get("account_id"),
            "username": str(payload.get("username") or ""),
            "platform": str(payload.get("platform") or "iOS"),
            "model": str(payload.get("model") or ""),
            "os_version": str(payload.get("os_version") or ""),
            "tweak_version": str(payload.get("tweak_version") or ""),
            "fps": payload.get("fps"),
            "ram_mb": payload.get("ram_mb"),
            "weather_diag": diag_raw,
            "engine_vars": vars_raw,
            "engine_actions": actions_raw,
            "recent_io": io_raw,
            "last_seen": now,
        }
        with self._lock:
            self._devices[clean_key] = entry
            aliases = [clean_key]
            if entry["member_id"] is not None:
                aliases.append(str(entry["member_id"]))
                aliases.append(f"member:{entry['member_id']}")
            if entry["account_id"] is not None:
                aliases.append(f"acct:{entry['account_id']}")
            if entry["username"]:
                aliases.append(entry["username"])
            self._register_aliases_locked(aliases)
            for item in io_raw:
                if not isinstance(item, dict):
                    continue
                ts_val = float(item.get("ts") or now)
                direction = str(item.get("dir") or "")[:8]
                url = str(item.get("url") or "")[:256]
                status = int(item.get("status") or 0)
                nbytes = int(item.get("bytes") or 0)
                dedup = (clean_key, round(ts_val, 3), direction, url, status, nbytes)
                if dedup in self._seen_io_keys:
                    continue
                if len(self._seen_io_keys) > 2000:
                    self._seen_io_keys.clear()
                self._seen_io_keys.add(dedup)
                self._io_ring.append(
                    {
                        "device_key": clean_key,
                        "username": entry["username"],
                        "ts": ts_val,
                        "dir": direction,
                        "method": str(item.get("method") or "")[:12],
                        "status": status,
                        "bytes": nbytes,
                        "url": url,
                        "preview": str(item.get("preview") or "")[:512],
                    }
                )
            return copy.deepcopy(entry)

    def list_devices(self) -> list[dict[str, Any]]:
        with self._lock:
            devs = sorted(self._devices.values(), key=lambda d: float(d.get("last_seen") or 0.0), reverse=True)
            return copy.deepcopy(devs)

    def list_client_io(self, limit: int = 100) -> list[dict[str, Any]]:
        cap = max(1, min(int(limit), 250))
        with self._lock:
            items = list(self._io_ring)
        items.sort(key=lambda r: float(r.get("ts") or 0.0), reverse=True)
        return copy.deepcopy(items[:cap])

    def enqueue_command(
        self,
        *,
        target: str = "all",
        cmd_type: str,
        payload: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if cmd_type not in VALID_DEV_COMMAND_TYPES:
            raise ValueError(f"Unsupported dev command type: {cmd_type}")
        clean_target = (target or "").strip() or "all"
        with self._lock:
            cid = self._next_cmd_id
            self._next_cmd_id += 1
            cmd: dict[str, Any] = {
                "id": cid,
                "target": clean_target,
                "type": cmd_type,
                "payload": copy.deepcopy(payload or {}),
                "created_at": time.time(),
                "status": "pending",
                "_delivered_to": set(),
            }
            self._commands.append(cmd)
            return self._serialize_cmd(cmd)

    @staticmethod
    def _serialize_cmd(cmd: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": cmd["id"],
            "target": cmd["target"],
            "type": cmd["type"],
            "payload": copy.deepcopy(cmd["payload"]),
            "created_at": cmd["created_at"],
            "status": cmd["status"],
            "delivered_to": sorted(cmd["_delivered_to"]),
        }

    def pop_commands_for(self, keys: list[str] | tuple[str, ...]) -> list[dict[str, Any]]:
        clean_keys = [str(k).strip() for k in keys if str(k).strip()]
        if not clean_keys:
            return []
        consumer_id = clean_keys[0]
        out: list[dict[str, Any]] = []
        with self._lock:
            key_set = self._register_aliases_locked(clean_keys)
            for cmd in self._commands:
                tgt = cmd["target"]
                if tgt == "all":
                    if key_set & cmd["_delivered_to"]:
                        continue
                    cmd["_delivered_to"].update(key_set)
                elif tgt in key_set and cmd["status"] == "pending":
                    cmd["status"] = "delivered"
                    cmd["_delivered_to"].add(consumer_id)
                else:
                    continue
                out.append(
                    {
                        "id": cmd["id"],
                        "type": cmd["type"],
                        "payload": copy.deepcopy(cmd["payload"]),
                    }
                )
        return out

    def list_recent_commands(self, limit: int = 50) -> list[dict[str, Any]]:
        cap = max(1, min(int(limit), 150))
        with self._lock:
            items = [self._serialize_cmd(c) for c in reversed(self._commands)]
        return items[:cap]

    def add_rule(
        self,
        *,
        path_prefix: str,
        json_patch: dict[str, Any],
        enabled: bool = True,
        note: str = "",
    ) -> dict[str, Any]:
        clean_prefix = path_prefix.strip()
        if not clean_prefix.startswith("/"):
            raise ValueError("path_prefix must start with '/'")
        if not isinstance(json_patch, dict) or not json_patch:
            raise ValueError("json_patch must be a non-empty JSON object")
        with self._lock:
            rid = self._next_rule_id
            self._next_rule_id += 1
            rule = {
                "id": rid,
                "path_prefix": clean_prefix,
                "json_patch": copy.deepcopy(json_patch),
                "enabled": bool(enabled),
                "note": note.strip()[:120],
                "created_at": time.time(),
            }
            self._rules[rid] = rule
            return copy.deepcopy(rule)

    def list_rules(self) -> list[dict[str, Any]]:
        with self._lock:
            rules = sorted(self._rules.values(), key=lambda r: int(r["id"]))
            return copy.deepcopy(rules)

    def delete_rule(self, rule_id: int) -> bool:
        with self._lock:
            return self._rules.pop(int(rule_id), None) is not None

    def apply_rules(self, path: str, payload: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            matching = [
                r
                for r in sorted(self._rules.values(), key=lambda item: int(item["id"]))
                if r["enabled"] and path.startswith(r["path_prefix"])
            ]
        out = payload
        for rule in matching:
            out = _deep_merge(out, rule["json_patch"])
        return out
