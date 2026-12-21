"""Unified FastAPI application for The Sims FreePlay v5.26.1 private server.

Supports both:
- `multi_domain` mode: preserves original EA/Cloudcell/SKUM/ADC hostnames
  (via the bundled MITM proxy or DNS/hosts + SNI HTTPS server).
- `single_host` mode: serves all Cloudcell, Synergy, Time, and CDN endpoints
  from a single host/port for patched IPAs.
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import html
import logging
import time

from fastapi import FastAPI, Request, Response
from fastapi.responses import FileResponse
from starlette.datastructures import Headers

from sfp_server import __version__
from sfp_server.admin.auth import (
    AdminLoginRateLimiter,
    extract_admin_token_from_headers,
    get_active_portal_path,
    handle_stealth_portal_request,
)
from sfp_server.admin.routes import create_admin_router
from sfp_server.cdn.routes import _safe_join, _serve_file_with_range, create_cdn_router
from sfp_server.cloudcell.routes import create_cloudcell_router
from sfp_server.cloudcell.sync import CloudcellSyncHandler
from sfp_server.config import ServerSettings, strip_host_port
from sfp_server.dev_bridge import DevBridge
from sfp_server.private.routes import create_private_router
from sfp_server.scheduler import (
    run_rolling_backup_loop,
    run_weather_scheduler_loop,
    scan_plugins_on_disk,
)
from sfp_server.storage import ServerStorage
from sfp_server.synergy.routes import create_synergy_router
from sfp_server.tls.ca import CertificateAuthority, build_ios_mobileconfig
from sfp_server.vpn.routes import create_vpn_router, is_local_or_vpn_client

logger = logging.getLogger("sfp.app")


class _TimeAndCaptureMiddleware:
    """Pure-ASGI middleware: enforces local portal access, injects X-Request-Start, captures previews zero-copy."""

    def __init__(
        self,
        app,
        cfg: ServerSettings,
        storage: ServerStorage,
        rate_limiter: AdminLoginRateLimiter | None = None,
    ) -> None:
        self.app = app
        self.cfg = cfg
        self.storage = storage
        self.rate_limiter = rate_limiter or AdminLoginRateLimiter()

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        path: str = scope.get("path", "")
        portal_path = get_active_portal_path(self.cfg, self.storage)
        is_stealth_portal = path == portal_path or path.startswith(portal_path + "/")
        is_admin_path = path == "/admin" or path.startswith("/admin/")
        is_internal_portal = is_admin_path or path.startswith("/vpn") or is_stealth_portal
        headers = Headers(scope=scope)
        if is_internal_portal:
            client = scope.get("client")
            client_ip = client[0] if client else None
            if not is_local_or_vpn_client(client_ip):
                resp = Response(
                    content='{"detail":"Restricted to local LAN and VPN connections only."}',
                    status_code=403,
                    media_type="application/json",
                )
                await resp(scope, receive, send)
                return
            if is_stealth_portal:
                tok = extract_admin_token_from_headers(headers)
                existing_sess = self.storage.get_admin_session(tok) if tok else None
                body_bytes = b""
                if scope.get("method", "GET").upper() == "POST":
                    chunks: list[bytes] = []
                    total = 0
                    while True:
                        msg = await receive()
                        if msg.get("type") == "http.request":
                            chunk = msg.get("body", b"")
                            if chunk and total < 4096:
                                take = chunk[: 4096 - total]
                                chunks.append(take)
                                total += len(take)
                            if not msg.get("more_body", False):
                                break
                        else:
                            break
                    body_bytes = b"".join(chunks)
                scheme = str(scope.get("scheme") or "http").lower()
                is_https = scheme == "https" or headers.get("x-forwarded-proto", "").lower() == "https"
                resp = handle_stealth_portal_request(
                    self.cfg,
                    self.storage,
                    self.rate_limiter,
                    method=str(scope.get("method") or "GET"),
                    path=path,
                    portal_path=portal_path,
                    body_bytes=body_bytes,
                    client_ip=client_ip,
                    user_agent=headers.get("user-agent", ""),
                    is_https=is_https,
                    existing_session=existing_sess,
                )
                await resp(scope, receive, send)
                return
            if self.cfg.admin_auth_enabled and is_admin_path:
                tok = extract_admin_token_from_headers(headers)
                sess = self.storage.get_admin_session(tok)
                if sess is None:
                    resp = Response(
                        content="Not Found",
                        status_code=404,
                        media_type="text/plain",
                    )
                    await resp(scope, receive, send)
                    return
                scope.setdefault("state", {})["admin_session"] = sess

        state = scope.setdefault("state", {})
        capture = self.cfg.capture_traffic and not is_internal_portal
        preview_limit = min(512, max(0, int(self.cfg.capture_max_body_bytes)))
        preview_chunks: list[bytes] = []
        preview_len = 0
        total_req_size = 0

        if capture:
            async def wrapped_receive():
                nonlocal preview_len, total_req_size
                msg = await receive()
                if msg.get("type") == "http.request":
                    body = msg.get("body", b"")
                    total_req_size += len(body)
                    if preview_len < preview_limit and body:
                        take = body[: preview_limit - preview_len]
                        preview_chunks.append(take)
                        preview_len += len(take)
                return msg
        else:
            wrapped_receive = receive

        status_code = 500
        resp_size = 0
        body_bytes_seen = 0
        has_cl = False

        async def wrapped_send(message) -> None:
            nonlocal status_code, resp_size, body_bytes_seen, has_cl
            mtype = message.get("type")
            if mtype == "http.response.start":
                status_code = int(message.get("status", 200))
                raw_hdrs = list(message.get("headers") or [])
                has_xrs = False
                for k, v in raw_hdrs:
                    kl = k.lower()
                    if kl == b"x-request-start":
                        has_xrs = True
                    elif kl == b"content-length":
                        try:
                            resp_size = int(v.decode("ascii"))
                            has_cl = True
                        except (ValueError, UnicodeDecodeError):
                            pass
                if not has_xrs:
                    raw_hdrs.append(
                        (b"x-request-start", f"{self.cfg.current_server_time():.6f}".encode("ascii"))
                    )
                message = {**message, "headers": raw_hdrs}
            elif mtype == "http.response.body":
                body_bytes_seen += len(message.get("body", b""))
            await send(message)

        try:
            await self.app(scope, wrapped_receive, wrapped_send)
        finally:
            if capture:
                req_preview = b"".join(preview_chunks)
                raw_qs = scope.get("query_string", b"")
                query = raw_qs.decode("latin-1") if isinstance(raw_qs, (bytes, bytearray)) else str(raw_qs)
                self.storage.log_traffic(
                    method=scope.get("method", "GET"),
                    host=headers.get("host", ""),
                    path=path,
                    query=query,
                    status_code=status_code,
                    req_size=total_req_size,
                    resp_size=(resp_size if has_cl else body_bytes_seen),
                    note=str(state.get("capture_note", "")),
                    req_preview=req_preview,
                )


def create_app(settings: ServerSettings | None = None) -> FastAPI:
    cfg = settings or ServerSettings()
    cfg.ensure_dirs()
    storage = ServerStorage(cfg.db_path, database_url=cfg.database_url)
    # Restore any Playtime Economy overrides saved via the Admin Panel
    saved_kv = storage.get_all_kv()
    for field_name, min_val in (
        ("playtime_points_per_minute", 0),
        ("playtime_points_per_usd", 1),
        ("playtime_starter_points", 0),
    ):
        if field_name in saved_kv:
            try:
                setattr(cfg, field_name, max(min_val, int(saved_kv[field_name])))
            except ValueError:
                pass
    sync_handler = CloudcellSyncHandler(cfg, storage)
    ca = CertificateAuthority(cfg.certs_dir)
    dev_bridge = DevBridge()

    scan_plugins_on_disk(storage, cfg)
    scheduler_stop = asyncio.Event()

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        _app.state.started_at = time.time()
        scheduler_task = asyncio.create_task(
            run_weather_scheduler_loop(storage, cfg, scheduler_stop)
        )
        backup_task = asyncio.create_task(
            run_rolling_backup_loop(storage, cfg, scheduler_stop)
        )
        logger.info(
            "Sims FreePlay v%s private server starting (db=%s, mode=%s, manifest=%d, assets=%s)",
            cfg.app_version,
            storage.db_backend,
            cfg.routing_mode,
            cfg.manifest_version,
            cfg.assets_dir,
        )
        try:
            yield
        finally:
            scheduler_stop.set()
            for task in (scheduler_task, backup_task):
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
            storage.close()

    app = FastAPI(
        title="The Sims FreePlay v5.26.1 Private Server",
        version=__version__,
        lifespan=lifespan,
    )
    admin_rate_limiter = AdminLoginRateLimiter()
    app.state.settings = cfg
    app.state.storage = storage
    app.state.ca = ca
    app.state.dev_bridge = dev_bridge
    app.state.admin_rate_limiter = admin_rate_limiter

    # Middleware: pure-ASGI X-Request-Start + access guard + zero-copy traffic capture
    app.add_middleware(
        _TimeAndCaptureMiddleware,
        cfg=cfg,
        storage=storage,
        rate_limiter=admin_rate_limiter,
    )

    # Mount protocol, VPN portal & admin routers
    app.include_router(create_cloudcell_router(sync_handler))
    app.include_router(create_synergy_router(cfg, storage))
    app.include_router(create_cdn_router(cfg))
    app.include_router(create_private_router(cfg, storage, dev_bridge=dev_bridge))
    app.include_router(create_admin_router(cfg, storage, dev_bridge=dev_bridge))
    app.include_router(create_vpn_router(cfg, storage, ca))

    # ------------------------------------------------------------------
    # iOS Root CA & Profile download endpoints (installable directly in Safari)
    # ------------------------------------------------------------------
    @app.api_route("/ca.crt", methods=["GET", "HEAD"], tags=["tls"])
    async def download_ca_cert(request: Request) -> Response:
        await asyncio.to_thread(ca.ensure_ca)
        der = ca.ca_cert_der()
        return Response(
            content=b"" if request.method == "HEAD" else der,
            media_type="application/x-x509-ca-cert",
            headers={
                "Content-Length": str(len(der)),
                "Content-Disposition": 'attachment; filename="SimsFreePlay-Private-CA.crt"',
            },
        )

    @app.api_route("/profile.mobileconfig", methods=["GET", "HEAD"], tags=["tls"])
    async def download_ios_profile(request: Request) -> Response:
        await asyncio.to_thread(ca.ensure_ca)
        xml_bytes = build_ios_mobileconfig(
            ca_der=ca.ca_cert_der(),
            display_name="Sims FreePlay 5.26.1 Private Server CA",
        )
        return Response(
            content=b"" if request.method == "HEAD" else xml_bytes,
            media_type="application/x-apple-aspen-config",
            headers={
                "Content-Length": str(len(xml_bytes)),
                "Content-Disposition": 'attachment; filename="SimsFreePlay-Private-CA.mobileconfig"',
            },
        )

    # ------------------------------------------------------------------
    # Root & Host-aware CDN fallback (e.g. ping1.tnt-ea.com, cdn.adc.eamobile.com)
    # ------------------------------------------------------------------
    @app.api_route("/", methods=["GET", "HEAD", "POST"])
    async def root_handler(request: Request) -> Response:
        host = strip_host_port(request.headers.get("host", ""))
        if "draper." in host or host.endswith(".popcap.com"):
            request.state.capture_note = f"Draper ad server blocked ({request.method} /)"
            return Response(
                status_code=200,
                content=b"" if request.method == "HEAD" else b'{"ads":[],"campaigns":[]}',
                media_type="application/json",
            )
        if "ping" in host or "tnt-ea" in host or "firemonkeys" in host:
            return Response(status_code=200, content=b"" if request.method == "HEAD" else b"OK")
        if request.method == "HEAD":
            return Response(status_code=200)
        if request.method == "POST":
            return Response(status_code=405, content=b"Method Not Allowed")
        if cfg.admin_auth_enabled:
            payload_json = (
                f'{{"service":"sims-freeplay-5261-private-server","mode":"{cfg.routing_mode}",'
                f'"ca_cert":"/ca.crt","ios_profile":"/profile.mobileconfig"}}'
            )
        else:
            payload_json = (
                f'{{"service":"sims-freeplay-5261-private-server","mode":"{cfg.routing_mode}",'
                f'"ca_cert":"/ca.crt","ios_profile":"/profile.mobileconfig",'
                f'"admin_ui":"/admin","admin_status":"/admin/status"}}'
            )
        return Response(
            status_code=200,
            media_type="application/json",
            content=payload_json.encode("utf-8"),
        )

    @app.api_route("/android/sfp-private.apk", methods=["GET", "HEAD"], tags=["android"])
    async def download_android_apk(request: Request) -> Response:
        apk_path = cfg.data_dir / "android" / "sfp-v119-private.apk"
        if not apk_path.is_file():
            return Response(
                status_code=404,
                content=b"" if request.method == "HEAD" else b"Patched Android APK not built yet",
            )
        return FileResponse(
            apk_path,
            media_type="application/vnd.android.package-archive",
            filename="sfp-v119-private.apk",
        )

    @app.api_route("/{fallback_path:path}", methods=["GET", "HEAD", "POST"])
    async def host_aware_asset_fallback(request: Request, fallback_path: str) -> Response:
        host = strip_host_port(request.headers.get("host", ""))
        # Modern Glu/EA telemetry & identity endpoints (v119+)
        if host.endswith(".glulive.com") or host.endswith(".ea-mct-live.com"):
            request.state.capture_note = f"Glu/EA stub ({request.method} /{fallback_path})"
            return Response(
                status_code=200,
                content=b"" if request.method == "HEAD" else b"{}",
                media_type="application/json",
            )
        # Block PopCap/EA Draper interstitial ad servers so retired VIP upsell popups never appear
        if "draper." in host or host.endswith(".popcap.com"):
            request.state.capture_note = f"Draper ad server blocked ({request.method} /{fallback_path})"
            return Response(
                status_code=200,
                content=b"" if request.method == "HEAD" else b'{"ads":[],"campaigns":[]}',
                media_type="application/json",
            )

        # Host-based routing for ADC / Cloudcell Assets CDN in multi-domain mode
        if "adc" in host or "assets.cloudcell" in host:
            for sub in ("adc", "fm-0036"):
                target = _safe_join(cfg.assets_dir / sub, fallback_path)
                if target is not None and target.is_file():
                    request.state.capture_note = f"CDN host={host} HIT {fallback_path}"
                    return _serve_file_with_range(request, target)
            request.state.capture_note = f"CDN host={host} MISS {fallback_path}"
            return Response(status_code=404, content=b"" if request.method == "HEAD" else b"Not Found")

        if "ping" in host or "tnt-ea" in host:
            return Response(status_code=200, content=b"" if request.method == "HEAD" else b"OK")

        if host.startswith("help.firemonkeys."):
            player_id = request.query_params.get("player_id", "unknown")
            safe_pid = html.escape(player_id, quote=True)
            request.state.capture_note = f"Help page player_id={player_id}"
            footer_line = (
                "<p>Private Server connection active.</p>"
                if cfg.admin_auth_enabled
                else "<p>Use your server's <code>/admin</code> dashboard to manage players, gifts, and saves.</p>"
            )
            help_html = (
                "<!doctype html><html><body style='font-family:-apple-system,sans-serif;padding:24px;'>"
                "<h2>The Sims FreePlay v5.26.1 Private Server</h2>"
                f"<p>Connected locally as Cloudcell Player <b>#{safe_pid}</b>.</p>"
                f"{footer_line}"
                "</body></html>"
            )
            return Response(
                status_code=200,
                content=b"" if request.method == "HEAD" else help_html.encode("utf-8"),
                media_type="text/html",
            )

        request.state.capture_note = f"UNHANDLED {request.method} host={host} path=/{fallback_path}"
        return Response(status_code=404, content=b"" if request.method == "HEAD" else b"Not Found")

    return app
