"""Pure-Python asyncio MITM HTTP/HTTPS proxy and direct SNI HTTPS gateway.

Provides two zero-dependency routing options for unpatched iOS IPAs:
1. `MitmProxyServer` (default port 8888):
   Configure iOS Wi-Fi Settings -> HTTP Proxy -> Manual -> `<server_ip>:8888`.
   Intercepts HTTP and HTTPS (`CONNECT`) requests for all Sims FreePlay 5.26.1
   domains, terminates TLS with the local CA, and forwards them to the FastAPI
   backend (`127.0.0.1:<backend_port>`).
2. `SniHttpsGateway` (default port 8443 or 443):
   For DNS or `/etc/hosts` redirection on jailbroken iOS devices. Uses TLS SNI
   to mint per-domain certificates dynamically and forwards decrypted HTTP/1.1
   traffic to the local FastAPI backend.
"""

from __future__ import annotations

import asyncio
import ipaddress
import logging
import socket
from urllib.parse import urlsplit

from sfp_server.config import GAME_DOMAINS, strip_host_port
from sfp_server.tls.ca import CertificateAuthority

logger = logging.getLogger("sfp.proxy")

INTERCEPTED_SUFFIXES: tuple[str, ...] = (
    ".cloudcell.com",
    ".eamobile.com",
    ".firemonkeys.com.au",
    ".tnt-ea.com",
    ".popcap.com",
    ".glulive.com",
    ".ea-mct-live.com",
)
INTERCEPTED_EXACT: frozenset[str] = frozenset(d.lower() for d in GAME_DOMAINS) | frozenset(
    {"firemonkeys.akamaized.net"}
)


def is_game_domain(host: str) -> bool:
    clean = strip_host_port(host)
    if clean in INTERCEPTED_EXACT:
        return True
    return any(clean.endswith(sfx) for sfx in INTERCEPTED_SUFFIXES)


def _is_game_or_ip(host: str) -> bool:
    clean = strip_host_port(host)
    if is_game_domain(clean):
        return True
    try:
        ipaddress.ip_address(clean)
        return True
    except ValueError:
        return False


async def _is_public_passthrough_target(host: str, port: int) -> bool:
    """Allow direct passthrough only to public HTTP/HTTPS targets (blocks internal SSRF)."""
    if port not in (80, 443):
        return False
    clean = strip_host_port(host)
    if not clean:
        return False
    try:
        ip_obj = ipaddress.ip_address(clean)
        return bool(ip_obj.is_global)
    except ValueError:
        pass
    loop = asyncio.get_running_loop()
    try:
        infos = await asyncio.wait_for(
            loop.getaddrinfo(clean, port, type=socket.SOCK_STREAM),
            timeout=5.0,
        )
    except (OSError, asyncio.TimeoutError):
        return False
    if not infos:
        return False
    for _fam, _type, _proto, _canon, sockaddr in infos:
        try:
            ip_obj = ipaddress.ip_address(sockaddr[0].split("%", 1)[0])
        except ValueError:
            return False
        if not ip_obj.is_global:
            return False
    return True


async def _close_writer(writer: asyncio.StreamWriter) -> None:
    try:
        if not writer.is_closing():
            writer.close()
        await asyncio.wait_for(writer.wait_closed(), timeout=2.0)
    except Exception:
        pass


def _peer_ip(writer: asyncio.StreamWriter) -> str:
    peer = writer.get_extra_info("peername")
    return str(peer[0]) if isinstance(peer, tuple) and peer else ""


async def _send_error(writer: asyncio.StreamWriter, status: str, body: str) -> None:
    """Send a small `Connection: close` error response, ignoring a client that is already gone."""
    try:
        writer.write(
            f"HTTP/1.1 {status}\r\nContent-Length: {len(body)}\r\nConnection: close\r\n\r\n{body}".encode("ascii")
        )
        await writer.drain()
    except OSError:
        pass


async def _pipe(
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
    *,
    idle_timeout: float = 120.0,
) -> None:
    try:
        while True:
            chunk = await asyncio.wait_for(reader.read(65536), timeout=idle_timeout)
            if not chunk:
                try:
                    if not writer.is_closing():
                        if writer.can_write_eof():
                            writer.write_eof()
                        else:
                            # SSL transports do not support half-close write_eof; close to send close_notify
                            writer.close()
                except (OSError, RuntimeError):
                    pass
                break
            writer.write(chunk)
            await writer.drain()
    except (ConnectionError, asyncio.CancelledError, asyncio.TimeoutError, OSError):
        pass


async def _relay_until_response_done(
    client_reader: asyncio.StreamReader,
    client_writer: asyncio.StreamWriter,
    up_reader: asyncio.StreamReader,
    up_writer: asyncio.StreamWriter,
) -> None:
    t1 = asyncio.create_task(_pipe(client_reader, up_writer))
    t2 = asyncio.create_task(_pipe(up_reader, client_writer))
    try:
        # Wait for the upstream->client pipe (`t2`) to complete; once upstream closes its
        # response after `Connection: close`, any lingering client->upstream reader can stop.
        done, pending = await asyncio.wait({t1, t2}, return_when=asyncio.FIRST_COMPLETED)
        if t1 in done and t2 in pending:
            await t2
    finally:
        for t in (t1, t2):
            if not t.done():
                t.cancel()
        await asyncio.gather(t1, t2, return_exceptions=True)


def _inject_forwarded_for(chunk: bytes, client_ip: str) -> bytes:
    """Inject `X-Forwarded-For` and `Connection: close` into the first HTTP/1.1 request head."""
    if b"\r\n\r\n" not in chunk:
        return chunk
    head, rest = chunk.split(b"\r\n\r\n", 1)
    lines = head.split(b"\r\n")
    if not lines or b"HTTP/" not in lines[0]:
        return chunk
    filtered = [
        line
        for line in lines[1:]
        if not line.lower().startswith(b"connection:")
        and not line.lower().startswith(b"x-forwarded-for:")
    ]
    if client_ip:
        filtered.append(f"X-Forwarded-For: {client_ip}".encode("latin-1"))
    filtered.append(b"Connection: close")
    return b"\r\n".join([lines[0], *filtered]) + b"\r\n\r\n" + rest


async def _forward_http_to_backend(
    client_reader: asyncio.StreamReader,
    client_writer: asyncio.StreamWriter,
    backend_host: str,
    backend_port: int,
    *,
    first_request_head: bytes,
    default_host_header: str,
    client_ip: str,
) -> None:
    """Forward one HTTP/1.1 request (raw or already TLS-terminated) to the local FastAPI backend."""
    up_writer: asyncio.StreamWriter | None = None
    try:
        try:
            up_reader, up_writer = await asyncio.wait_for(
                asyncio.open_connection(backend_host, backend_port), timeout=10.0
            )
        except (OSError, asyncio.TimeoutError) as exc:
            logger.error("Failed connecting to backend %s:%d: %s", backend_host, backend_port, exc)
            await _send_error(client_writer, "502 Bad Gateway", "Bad Gateway")
            return

        up_writer.write(
            _rewrite_proxy_request_head(first_request_head, default_host_header, client_ip=client_ip)
        )
        await up_writer.drain()
        await _relay_until_response_done(client_reader, client_writer, up_reader, up_writer)
    finally:
        if up_writer is not None:
            await _close_writer(up_writer)
        await _close_writer(client_writer)


def _rewrite_proxy_request_head(
    raw_head: bytes,
    default_host: str = "",
    *,
    client_ip: str = "",
) -> bytes:
    """Convert absolute-form request lines (`GET http://host/path HTTP/1.1`) to origin-form.

    Also forces `Connection: close` and replaces any client-supplied `X-Forwarded-For`.
    """
    # Preserve the trailing blank line separator (\r\n\r\n)
    if raw_head.endswith(b"\r\n\r\n"):
        header_block = raw_head[:-4]
        suffix = b"\r\n\r\n"
    else:
        header_block = raw_head
        suffix = b""

    lines = header_block.split(b"\r\n")
    parts = lines[0].split(b" ")
    host_from_uri = ""
    if len(parts) >= 3 and (parts[1].startswith(b"http://") or parts[1].startswith(b"https://")):
        try:
            parsed = urlsplit(parts[1].decode("latin-1"))
        except ValueError:
            parsed = None
        if parsed is not None:
            host_from_uri = parsed.netloc
            origin_path = parsed.path or "/"
            if parsed.query:
                origin_path = f"{origin_path}?{parsed.query}"
            parts[1] = origin_path.encode("latin-1")
            lines[0] = b" ".join(parts)

    has_host = any(line.lower().startswith(b"host:") for line in lines[1:])
    filtered = [
        line
        for line in lines[1:]
        if not line.lower().startswith(b"proxy-connection:")
        and not line.lower().startswith(b"connection:")
        and not line.lower().startswith(b"x-forwarded-for:")
    ]
    if not has_host and (host_from_uri or default_host):
        filtered.insert(0, f"Host: {host_from_uri or default_host}".encode("latin-1"))
    if client_ip:
        filtered.append(f"X-Forwarded-For: {client_ip}".encode("latin-1"))
    filtered.append(b"Connection: close")

    return b"\r\n".join([lines[0], *filtered]) + suffix


class MitmProxyServer:
    """Asyncio HTTP/HTTPS forward proxy intercepting game domains into the FastAPI backend."""

    def __init__(
        self,
        *,
        bind_host: str,
        bind_port: int,
        backend_host: str,
        backend_port: int,
        ca: CertificateAuthority,
        tls_profile: str = "legacy",
        passthrough_unknown: bool = False,
    ) -> None:
        self.bind_host = bind_host
        self.bind_port = bind_port
        self.backend_host = backend_host
        self.backend_port = backend_port
        self.ca = ca
        self.tls_profile = tls_profile
        self.passthrough_unknown = passthrough_unknown
        self._server: asyncio.AbstractServer | None = None

    async def start(self) -> int:
        self.ca.ensure_ca()
        self._server = await asyncio.start_server(
            self._handle_client, host=self.bind_host, port=self.bind_port
        )
        sock = self._server.sockets[0]
        actual_port = int(sock.getsockname()[1])
        logger.info(
            "MITM Proxy listening on %s:%d -> backend %s:%d (passthrough_unknown=%s)",
            self.bind_host,
            actual_port,
            self.backend_host,
            self.backend_port,
            self.passthrough_unknown,
        )
        return actual_port

    async def stop(self) -> None:
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()
            self._server = None

    async def _handle_client(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        try:
            raw_head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=15.0)
        except (asyncio.IncompleteReadError, asyncio.TimeoutError, ConnectionError, OSError, asyncio.LimitOverrunError):
            await _close_writer(writer)
            return

        first_line = raw_head.split(b"\r\n", 1)[0].decode("latin-1", errors="replace")
        parts = first_line.split(" ")
        if len(parts) < 3:
            await _close_writer(writer)
            return

        method, target = parts[0].upper(), parts[1]
        if method == "CONNECT":
            await self._handle_connect(target, reader, writer)
            return

        # Plain HTTP request through proxy
        try:
            parsed = urlsplit(target)
            target_port = parsed.port or 80
        except ValueError:
            await _send_error(writer, "400 Bad Request", "Bad Request")
            await _close_writer(writer)
            return

        host = (parsed.hostname or "").lower()
        if not host:
            for line in raw_head.split(b"\r\n")[1:]:
                if line.lower().startswith(b"host:"):
                    host = strip_host_port(line.split(b":", 1)[1].decode("latin-1"))
                    break

        client_ip = _peer_ip(writer)
        if is_game_domain(host) or target.startswith("/"):
            logger.info("PROXY HTTP INTERCEPT %s %s (host=%s, client=%s)", method, target, host, client_ip)
            await _forward_http_to_backend(
                reader,
                writer,
                self.backend_host,
                self.backend_port,
                first_request_head=raw_head,
                default_host_header=parsed.netloc or host,
                client_ip=client_ip,
            )
            return

        if not self.passthrough_unknown or not await _is_public_passthrough_target(host, target_port):
            logger.debug("PROXY HTTP BLOCKED non-game host=%s", host)
            await _send_error(writer, "403 Forbidden", "Blocked non-game domain")
            await _close_writer(writer)
            return

        # Optional direct HTTP passthrough for public non-game domains
        logger.info("PROXY HTTP PASSTHROUGH %s %s (host=%s)", method, target, host)
        up_w: asyncio.StreamWriter | None = None
        try:
            try:
                up_r, up_w = await asyncio.wait_for(asyncio.open_connection(host, target_port), timeout=10.0)
            except (OSError, asyncio.TimeoutError):
                await _send_error(writer, "502 Bad Gateway", "Bad Gateway")
                return
            try:
                up_w.write(_rewrite_proxy_request_head(raw_head, parsed.netloc))
                await up_w.drain()
            except OSError:
                return
            await _relay_until_response_done(reader, writer, up_r, up_w)
        finally:
            if up_w is not None:
                await _close_writer(up_w)
            await _close_writer(writer)

    async def _handle_connect(
        self, target: str, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        if target.startswith("["):
            host = strip_host_port(target)
            after = target[target.find("]") + 1 :]
            port = 443
            if after.startswith(":"):
                try:
                    port = int(after[1:])
                except ValueError:
                    port = 443
        elif ":" in target:
            host, port_s = target.rsplit(":", 1)
            host = strip_host_port(host)
            try:
                port = int(port_s)
            except ValueError:
                port = 443
        else:
            host, port = strip_host_port(target), 443

        if is_game_domain(host):
            client_ip = _peer_ip(writer)
            logger.info("PROXY HTTPS MITM %s:%d (client=%s)", host, port, client_ip)
            try:
                ssl_ctx = await asyncio.to_thread(
                    self.ca.ssl_context_for_host, host, tls_profile=self.tls_profile
                )
                writer.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
                await writer.drain()
                await writer.start_tls(ssl_ctx)
            except Exception as exc:
                logger.warning("TLS handshake failed for %s (client=%s): %s", host, client_ip, exc)
                await _close_writer(writer)
                return
            try:
                first_head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=15.0)
            except asyncio.IncompleteReadError as exc:
                if not exc.partial:
                    logger.warning(
                        "PROXY HTTPS CLOSED (0 HTTP bytes) for %s from %s — "
                        "install and trust /profile.mobileconfig on this device",
                        host,
                        client_ip,
                    )
                await _close_writer(writer)
                return
            except (asyncio.TimeoutError, ConnectionError, OSError, asyncio.LimitOverrunError):
                await _close_writer(writer)
                return
            await _forward_http_to_backend(
                reader,
                writer,
                self.backend_host,
                self.backend_port,
                first_request_head=first_head,
                default_host_header=host,
                client_ip=client_ip,
            )
            return

        if not self.passthrough_unknown or not await _is_public_passthrough_target(host, port):
            logger.debug("PROXY CONNECT BLOCKED non-game host=%s:%d", host, port)
            await _send_error(writer, "403 Forbidden", "Blocked non-game domain")
            await _close_writer(writer)
            return

        logger.info("PROXY CONNECT PASSTHROUGH %s:%d", host, port)
        up_w: asyncio.StreamWriter | None = None
        try:
            try:
                up_r, up_w = await asyncio.wait_for(asyncio.open_connection(host, port), timeout=10.0)
            except (OSError, asyncio.TimeoutError):
                await _send_error(writer, "502 Bad Gateway", "Bad Gateway")
                return
            writer.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            await writer.drain()
            await asyncio.gather(_pipe(reader, up_w), _pipe(up_r, writer), return_exceptions=True)
        finally:
            if up_w is not None:
                await _close_writer(up_w)
            await _close_writer(writer)


class SniHttpsGateway:
    """Direct HTTPS server with SNI cert minting (for DNS / hosts redirection mode)."""

    def __init__(
        self,
        *,
        bind_host: str,
        bind_port: int,
        backend_host: str,
        backend_port: int,
        ca: CertificateAuthority,
        tls_profile: str = "legacy",
    ) -> None:
        self.bind_host = bind_host
        self.bind_port = bind_port
        self.backend_host = backend_host
        self.backend_port = backend_port
        self.ca = ca
        self.tls_profile = tls_profile
        self._server: asyncio.AbstractServer | None = None

    async def start(self) -> int:
        ssl_ctx = self.ca.build_sni_ssl_context(
            tls_profile=self.tls_profile,
            allowed_host_fn=_is_game_or_ip,
        )
        self._server = await asyncio.start_server(
            self._handle_client,
            host=self.bind_host,
            port=self.bind_port,
            ssl=ssl_ctx,
        )
        sock = self._server.sockets[0]
        actual_port = int(sock.getsockname()[1])
        logger.info(
            "SNI HTTPS Gateway listening on %s:%d -> backend %s:%d",
            self.bind_host,
            actual_port,
            self.backend_host,
            self.backend_port,
        )
        return actual_port

    async def stop(self) -> None:
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()
            self._server = None

    async def _handle_client(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        ssl_obj = writer.get_extra_info("ssl_object")
        peer = writer.get_extra_info("peername")
        client_ip = _peer_ip(writer)
        tls_ver = ssl_obj.version() if ssl_obj is not None else "unknown"
        sni_host = self.ca.hostname_for_context(ssl_obj.context if ssl_obj is not None else None) or "unknown"
        logger.info("SNI HTTPS ACCEPT from %s (sni=%s, %s)", peer, sni_host, tls_ver)
        try:
            first_head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=15.0)
        except asyncio.IncompleteReadError as exc:
            if not exc.partial:
                logger.warning(
                    "SNI HTTPS CLOSED (0 HTTP bytes) from %s (sni=%s, %s) — "
                    "client likely rejected CA certificate; install/trust /profile.mobileconfig on this device",
                    peer,
                    sni_host,
                    tls_ver,
                )
            await _close_writer(writer)
            return
        except (asyncio.TimeoutError, ConnectionError, OSError, asyncio.LimitOverrunError):
            await _close_writer(writer)
            return
        await _forward_http_to_backend(
            reader,
            writer,
            self.backend_host,
            self.backend_port,
            first_request_head=first_head,
            default_host_header="" if sni_host == "unknown" else sni_host,
            client_ip=client_ip,
        )
