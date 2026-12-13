"""Configuration for The Sims FreePlay v5.26.1 private server."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parent.parent


GAME_DOMAINS: tuple[str, ...] = (
    # Cloudcell (Game ID 0036)
    "0036-connect.cloudcell.com",
    "0036-connect-stage.cloudcell.com",
    "0036-lt-connect.cloudcell.com",
    "connect-dev.cloudcell.com",
    "0036-assets.cloudcell.com",
    "0036.cloudcell.com",
    # EA Nimble / Synergy
    "syn-dir.sn.eamobile.com",
    "syn-user.sn.eamobile.com",
    "syn-drm.sn.eamobile.com",
    "syn-m2u.sn.eamobile.com",
    "syn-pns.sn.eamobile.com",
    "syn-product.sn.eamobile.com",
    "syn-tracking.sn.eamobile.com",
    "syn-s2s.sn.eamobile.com",
    "geoip.sn.eamobile.com",
    "dmg.eamobile.com",
    "mayhem.eamobile.com",
    "ens.eamobile.com",
    "friends.eamobile.com",
    "avatars.eamobile.com",
    "origincasualapp.eamobile.com",
    "origincasualserver.eamobile.com",
    # Asset / DLC CDNs
    "cdn.skum.eamobile.com",
    "cdn.skumstage.eamobile.com",
    "cdn.skumdev.eamobile.com",
    "cdn.adc.eamobile.com",
    "cdn.adc-stage.eamobile.com",
    # Connectivity / telemetry / ad-interstitial probes
    "www.firemonkeys.com.au",
    "firemonkeys.com.au",
    "ping1.tnt-ea.com",
    "draper.popcap.com",
)


class ServerSettings(BaseSettings):
    """Runtime configuration, configurable via SFP_* environment variables."""

    model_config = SettingsConfigDict(
        env_prefix="SFP_",
        env_file=".env",
        extra="ignore",
    )

    # Routing mode:
    # - "multi_domain": preserve original EA/Cloudcell/SKUM hostnames (use with MITM proxy or DNS + custom CA)
    # - "single_host": rewrite Synergy serverData URLs to public_base_url (use with patched IPA)
    routing_mode: Literal["multi_domain", "single_host"] = "multi_domain"

    # Base URL advertised in Synergy serverData when routing_mode == "single_host"
    public_base_url: str = "http://127.0.0.1:8080"

    # FastAPI bind host / port
    host: str = "0.0.0.0"
    port: int = 8080

    # Multi-domain HTTPS & MITM proxy settings
    https_port: int = 8443
    proxy_port: int = 8888
    proxy_passthrough_unknown: bool = False

    # Directories (kept local; never ship copyrighted assets in repo)
    data_dir: Path = Field(default_factory=lambda: PROJECT_ROOT / "data")
    assets_dir: Path = Field(default_factory=lambda: PROJECT_ROOT / "assets")
    certs_dir: Path = Field(default_factory=lambda: PROJECT_ROOT / "certs")

    # Target game metadata (verified from v5.26.1 iOS IPA)
    game_id: int = 36
    manifest_version: int = 400  # Verified from ARM func 0x185d2c -> 0x190
    bundle_id: str = "com.ea.sims3deluxe.ipad.inc"
    app_version: str = "5.26.1"
    sell_id: str = "855090"
    product_id: str = "42702"

    # Force-update behavior for Synergy getDirectionByBundle:
    # 0 = no upgrade (bypass force-update), 1 = optional prompt, 2 = forced update
    app_upgrade_mode: int = 0

    # Cloudcell config version echoed in CC_Sync.php response (matches CC_SeedData.bin entry 1)
    cloudcell_config_version: int = 34573
    default_member_id: int = 100001

    # Server time controls (allows shifting or freezing server clock for time-gated events)
    time_offset_seconds: float = 0.0
    frozen_unix_time: float | None = None

    # Playtime Points & Private Store settings (no real money; earned solely by playing)
    playtime_points_per_minute: int = 10
    playtime_points_per_usd: int = 50
    playtime_starter_points: int = 250

    # Traffic capture for debugging live iOS device requests
    capture_traffic: bool = True
    capture_max_body_bytes: int = 65536

    # TLS compatibility profile:
    # - "legacy": allows TLS 1.0+ for iOS 5.1.1-9.x devices
    # - "modern": TLS 1.2+ only
    tls_profile: Literal["legacy", "modern"] = "legacy"

    # Production database URL (e.g. postgresql://user:pass@127.0.0.1:5432/sfp_private).
    # Empty uses local SQLite WAL at `data_dir/sfp_server.db`.
    database_url: str = ""

    # Admin Master Security & Stealth Portal Lock (set SFP_ADMIN_AUTH_ENABLED=true in .env)
    admin_auth_enabled: bool = False
    admin_portal_path: str = "/_sfp_master"
    admin_session_ttl_hours: int = 24

    # Automated rolling backups
    rolling_backup_interval_hours: int = 6
    rolling_backup_keep: int = 10
    # Optional second copy of every rolling backup, ideally on another disk (empty = off)
    rolling_backup_mirror_dir: str = ""
    rolling_backup_mirror_keep: int = 28

    # Crash/perf reports are only stored when the client says the player agreed (Core 2.6.5+)
    diagnostics_require_consent: bool = True
    diagnostics_retention_days: int = 30

    def current_server_time(self) -> float:
        """Return the effective Unix timestamp in seconds."""
        if self.frozen_unix_time is not None:
            return float(self.frozen_unix_time)
        return time.time() + self.time_offset_seconds

    @property
    def db_path(self) -> Path:
        return self.data_dir / "sfp_server.db"

    @property
    def tweak_dir(self) -> Path:
        return self.data_dir / "tweak"

    @property
    def plugins_dir(self) -> Path:
        return self.data_dir / "plugins"

    @property
    def backups_dir(self) -> Path:
        return self.data_dir / "backups"

    @property
    def crashes_dir(self) -> Path:
        return self.data_dir / "crashes"

    @property
    def perf_logs_dir(self) -> Path:
        return self.data_dir / "perf_logs"

    def ensure_dirs(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        (self.data_dir / "saves").mkdir(parents=True, exist_ok=True)
        self.tweak_dir.mkdir(parents=True, exist_ok=True)
        self.plugins_dir.mkdir(parents=True, exist_ok=True)
        self.backups_dir.mkdir(parents=True, exist_ok=True)
        self.crashes_dir.mkdir(parents=True, exist_ok=True)
        self.perf_logs_dir.mkdir(parents=True, exist_ok=True)
        self.assets_dir.mkdir(parents=True, exist_ok=True)
        (self.assets_dir / "fm-0036").mkdir(parents=True, exist_ok=True)
        (self.assets_dir / "skumasset" / "gameasset").mkdir(parents=True, exist_ok=True)
        (self.assets_dir / "adc").mkdir(parents=True, exist_ok=True)
        self.certs_dir.mkdir(parents=True, exist_ok=True)


def strip_host_port(raw_host: str) -> str:
    """Extract lowercase hostname/IP from a `Host` or `CONNECT` string, handling `[ipv6]:port`."""
    host = (raw_host or "").strip()
    if not host:
        return ""
    if host.startswith("["):
        end = host.find("]")
        if end != -1:
            return host[1:end].strip().lower()
    if host.count(":") == 1:
        return host.split(":", 1)[0].strip().lower()
    return host.lower()
