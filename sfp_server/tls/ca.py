"""Self-signed Root CA, dynamic per-host leaf certs, and iOS profile generator.

Verified from `CC_AppleHttpRequestWorker_Class` (`0xc697a0`) in SIMS3_UNIVERSAL:
Cloudcell does NOT use certificate pinning; it calls `SecTrustEvaluate` and
accepts any certificate chain trusted by the iOS Trust Store.
"""

from __future__ import annotations

import base64
from collections import OrderedDict
from collections.abc import Callable
import datetime as dt
import ipaddress
import os
import re
import ssl
import threading
import uuid
from pathlib import Path
from xml.sax.saxutils import escape as xml_escape

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from sfp_server.config import strip_host_port

_SAFE_HOST_RE = re.compile(r"[^a-zA-Z0-9._-]")


def _atomic_write_bytes(path: Path, data: bytes, mode: int = 0o644) -> None:
    """Write `data` to `path` via temp file + atomic `os.replace` with exact file permissions."""
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    try:
        try:
            view = memoryview(data)
            written = 0
            while written < len(data):
                written += os.write(fd, view[written:])
        finally:
            os.close(fd)
        os.replace(tmp, path)
    except BaseException:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise


class CertificateAuthority:
    """Manages a persistent local Root CA and dynamically signed leaf certificates."""

    _MAX_SSL_CTX_CACHE = 128

    def __init__(self, certs_dir: Path, *, ca_common_name: str = "Sims FreePlay 5.26.1 Private CA") -> None:
        self.certs_dir = certs_dir
        self.hosts_dir = certs_dir / "hosts"
        self.ca_cert_path = certs_dir / "ca.crt"
        self.ca_key_path = certs_dir / "ca.key"
        self.ca_common_name = ca_common_name
        self._lock = threading.Lock()
        self._ca_cert: x509.Certificate | None = None
        self._ca_key: rsa.RSAPrivateKey | None = None
        self._ca_der_cache: bytes | None = None
        self._ssl_ctx_cache: OrderedDict[tuple[str, str], tuple[ssl.SSLContext, dt.datetime]] = OrderedDict()
        self._ctx_to_host: dict[ssl.SSLContext, str] = {}

    def ensure_ca(self) -> tuple[Path, Path]:
        """Load existing Root CA from disk or generate a new RSA-2048 Root CA."""
        with self._lock:
            if self._ca_cert is not None and self._ca_key is not None:
                return self.ca_cert_path, self.ca_key_path

            self.certs_dir.mkdir(parents=True, exist_ok=True)
            self.hosts_dir.mkdir(parents=True, exist_ok=True)

            if self.ca_cert_path.is_file() and self.ca_key_path.is_file():
                self._ca_cert = x509.load_pem_x509_certificate(self.ca_cert_path.read_bytes())
                loaded_key = serialization.load_pem_private_key(
                    self.ca_key_path.read_bytes(), password=None
                )
                assert isinstance(loaded_key, rsa.RSAPrivateKey)
                self._ca_key = loaded_key
                return self.ca_cert_path, self.ca_key_path

            key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
            now = dt.datetime.now(dt.timezone.utc)
            subject = issuer = x509.Name(
                [
                    x509.NameAttribute(NameOID.ORGANIZATION_NAME, "Sims FreePlay Private Server"),
                    x509.NameAttribute(NameOID.COMMON_NAME, self.ca_common_name),
                ]
            )
            cert = (
                x509.CertificateBuilder()
                .subject_name(subject)
                .issuer_name(issuer)
                .public_key(key.public_key())
                .serial_number(x509.random_serial_number())
                .not_valid_before(now - dt.timedelta(days=1))
                .not_valid_after(now + dt.timedelta(days=3650))
                .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
                .add_extension(
                    x509.KeyUsage(
                        digital_signature=True,
                        content_commitment=False,
                        key_encipherment=False,
                        data_encipherment=False,
                        key_agreement=False,
                        key_cert_sign=True,
                        crl_sign=True,
                        encipher_only=False,
                        decipher_only=False,
                    ),
                    critical=True,
                )
                .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
                .sign(private_key=key, algorithm=hashes.SHA256())
            )

            _atomic_write_bytes(
                self.ca_key_path,
                key.private_bytes(
                    encoding=serialization.Encoding.PEM,
                    format=serialization.PrivateFormat.TraditionalOpenSSL,
                    encryption_algorithm=serialization.NoEncryption(),
                ),
                mode=0o600,
            )
            _atomic_write_bytes(
                self.ca_cert_path, cert.public_bytes(serialization.Encoding.PEM), mode=0o644
            )
            self._ca_cert = cert
            self._ca_key = key
            self._ca_der_cache = None
            return self.ca_cert_path, self.ca_key_path

    def ca_cert_der(self) -> bytes:
        self.ensure_ca()
        assert self._ca_cert is not None
        if self._ca_der_cache is None:
            self._ca_der_cache = self._ca_cert.public_bytes(serialization.Encoding.DER)
        return self._ca_der_cache

    def ca_fingerprint_sha256(self) -> str:
        self.ensure_ca()
        assert self._ca_cert is not None
        return self._ca_cert.fingerprint(hashes.SHA256()).hex(":").upper()

    def _existing_leaf_valid(self, cert_path: Path, key_path: Path) -> bool:
        if not (cert_path.is_file() and key_path.is_file()):
            return False
        assert self._ca_cert is not None
        try:
            leaf = x509.load_pem_x509_certificate(cert_path.read_bytes())
            if leaf.issuer != self._ca_cert.subject:
                return False
            leaf.verify_directly_issued_by(self._ca_cert)
            return leaf.not_valid_after_utc > dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=7)
        except Exception:
            return False

    def ensure_leaf_cert(self, hostname: str) -> tuple[Path, Path]:
        """Return `(cert_path, key_path)` for `hostname`, minting if needed.

        Leaf validity is 397 days so it satisfies both legacy iOS 5-12 and iOS 13+ ATS rules.
        """
        self.ensure_ca()
        clean_host = strip_host_port(hostname) or "localhost"
        safe_name = _SAFE_HOST_RE.sub("_", clean_host)
        cert_path = self.hosts_dir / f"{safe_name}.crt"
        key_path = self.hosts_dir / f"{safe_name}.key"

        with self._lock:
            if self._existing_leaf_valid(cert_path, key_path):
                return cert_path, key_path

            assert self._ca_cert is not None and self._ca_key is not None
            leaf_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
            now = dt.datetime.now(dt.timezone.utc)
            subject = x509.Name(
                [
                    x509.NameAttribute(NameOID.ORGANIZATION_NAME, "Sims FreePlay Private Server"),
                    x509.NameAttribute(NameOID.COMMON_NAME, clean_host[:64]),
                ]
            )

            san_entries: list[x509.GeneralName] = []
            try:
                ip_obj = ipaddress.ip_address(clean_host)
                san_entries.append(x509.IPAddress(ip_obj))
            except ValueError:
                san_entries.append(x509.DNSName(clean_host))

            cert = (
                x509.CertificateBuilder()
                .subject_name(subject)
                .issuer_name(self._ca_cert.subject)
                .public_key(leaf_key.public_key())
                .serial_number(x509.random_serial_number())
                .not_valid_before(now - dt.timedelta(days=1))
                .not_valid_after(now + dt.timedelta(days=397))
                .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
                .add_extension(
                    x509.KeyUsage(
                        digital_signature=True,
                        content_commitment=False,
                        key_encipherment=True,
                        data_encipherment=False,
                        key_agreement=False,
                        key_cert_sign=False,
                        crl_sign=False,
                        encipher_only=False,
                        decipher_only=False,
                    ),
                    critical=True,
                )
                .add_extension(
                    x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]),
                    critical=False,
                )
                .add_extension(x509.SubjectAlternativeName(san_entries), critical=False)
                .add_extension(
                    x509.AuthorityKeyIdentifier.from_issuer_public_key(self._ca_key.public_key()),
                    critical=False,
                )
                .sign(private_key=self._ca_key, algorithm=hashes.SHA256())
            )

            _atomic_write_bytes(
                key_path,
                leaf_key.private_bytes(
                    encoding=serialization.Encoding.PEM,
                    format=serialization.PrivateFormat.TraditionalOpenSSL,
                    encryption_algorithm=serialization.NoEncryption(),
                ),
                mode=0o600,
            )
            # Bundle leaf + CA cert so iOS builds the chain cleanly
            chain_pem = cert.public_bytes(serialization.Encoding.PEM) + self._ca_cert.public_bytes(
                serialization.Encoding.PEM
            )
            _atomic_write_bytes(cert_path, chain_pem, mode=0o644)
            return cert_path, key_path

    def ssl_context_for_host(self, hostname: str, *, tls_profile: str = "legacy") -> ssl.SSLContext:
        """Build or retrieve an LRU-cached server SSLContext for `hostname`."""
        clean_host = strip_host_port(hostname) or "localhost"
        cache_key = (clean_host, tls_profile)
        now_limit = dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=7)
        with self._lock:
            entry = self._ssl_ctx_cache.get(cache_key)
            if entry is not None:
                cached_ctx, exp_utc = entry
                if exp_utc > now_limit:
                    self._ssl_ctx_cache.move_to_end(cache_key)
                    return cached_ctx
                self._ssl_ctx_cache.pop(cache_key, None)
                self._ctx_to_host.pop(cached_ctx, None)

        cert_path, key_path = self.ensure_leaf_cert(clean_host)
        try:
            exp_utc = x509.load_pem_x509_certificate(cert_path.read_bytes()).not_valid_after_utc
        except Exception:
            exp_utc = dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=397)
        ctx = _create_server_ssl_context(cert_path, key_path, tls_profile=tls_profile)
        with self._lock:
            existing = self._ssl_ctx_cache.get(cache_key)
            if existing is not None and existing[1] > now_limit:
                self._ssl_ctx_cache.move_to_end(cache_key)
                return existing[0]
            self._ssl_ctx_cache[cache_key] = (ctx, exp_utc)
            self._ctx_to_host[ctx] = clean_host
            while len(self._ssl_ctx_cache) > self._MAX_SSL_CTX_CACHE:
                _old_key, (old_ctx, _old_exp) = self._ssl_ctx_cache.popitem(last=False)
                self._ctx_to_host.pop(old_ctx, None)
        return ctx

    def hostname_for_context(self, ctx: ssl.SSLContext | None) -> str | None:
        """Return the hostname associated with an SSLContext minted by this CA."""
        if ctx is None:
            return None
        with self._lock:
            return self._ctx_to_host.get(ctx)

    def build_sni_ssl_context(
        self,
        default_host: str = "0036-connect.cloudcell.com",
        *,
        tls_profile: str = "legacy",
        allowed_host_fn: Callable[[str], bool] | None = None,
    ) -> ssl.SSLContext:
        """Create an SNI-capable SSLContext that mints per-domain certs on the fly."""
        cert_path, key_path = self.ensure_leaf_cert(default_host)
        ctx = _create_server_ssl_context(cert_path, key_path, tls_profile=tls_profile)
        with self._lock:
            self._ctx_to_host[ctx] = default_host

        def _on_servername(ssl_sock: ssl.SSLObject, server_name: str | None, _orig_ctx: ssl.SSLContext):
            try:
                if server_name:
                    if allowed_host_fn is not None and not allowed_host_fn(server_name):
                        return None
                    ssl_sock.context = self.ssl_context_for_host(server_name, tls_profile=tls_profile)
                return None
            except Exception:
                return ssl.ALERT_DESCRIPTION_UNRECOGNIZED_NAME

        ctx.sni_callback = _on_servername
        return ctx


def _create_server_ssl_context(
    cert_path: Path, key_path: Path, *, tls_profile: str = "legacy"
) -> ssl.SSLContext:
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    if tls_profile == "legacy":
        # Allow older iOS (5.1.1-9.x) TLS handshakes where host OpenSSL permits them
        try:
            ctx.minimum_version = ssl.TLSVersion.TLSv1
        except (ValueError, AttributeError):
            ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        try:
            ctx.set_ciphers("DEFAULT:@SECLEVEL=0")
        except ssl.SSLError:
            try:
                ctx.set_ciphers("DEFAULT")
            except ssl.SSLError:
                pass
    else:
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.load_cert_chain(certfile=str(cert_path), keyfile=str(key_path))
    return ctx


def build_ios_mobileconfig(
    *,
    ca_der: bytes,
    display_name: str = "Sims FreePlay 5.26.1 Private Server CA",
    identifier: str = "local.sfp5261.private.ca",
) -> bytes:
    """Generate an Apple `.mobileconfig` configuration profile installing the Root CA."""
    b64_cert = base64.b64encode(ca_der).decode("ascii")
    # Wrap base64 at 64 chars for clean XML plist readability
    wrapped = "\n".join(b64_cert[i : i + 64] for i in range(0, len(b64_cert), 64))
    outer_uuid = str(uuid.uuid5(uuid.NAMESPACE_DNS, identifier)).upper()
    inner_uuid = str(uuid.uuid5(uuid.NAMESPACE_DNS, f"{identifier}.root")).upper()
    safe_name = xml_escape(display_name)
    safe_id = xml_escape(identifier)

    xml = f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>PayloadContent</key>
    <array>
        <dict>
            <key>PayloadCertificateFileName</key>
            <string>SimsFreePlay-Private-CA.cer</string>
            <key>PayloadContent</key>
            <data>
{wrapped}
            </data>
            <key>PayloadDescription</key>
            <string>Root CA certificate for local The Sims FreePlay v5.26.1 private server</string>
            <key>PayloadDisplayName</key>
            <string>{safe_name}</string>
            <key>PayloadIdentifier</key>
            <string>{safe_id}.root</string>
            <key>PayloadType</key>
            <string>com.apple.security.root</string>
            <key>PayloadUUID</key>
            <string>{inner_uuid}</string>
            <key>PayloadVersion</key>
            <integer>1</integer>
        </dict>
    </array>
    <key>PayloadDescription</key>
    <string>Installs the local Root CA so The Sims FreePlay v5.26.1 trusts the private server over HTTPS.</string>
    <key>PayloadDisplayName</key>
    <string>{safe_name}</string>
    <key>PayloadIdentifier</key>
    <string>{safe_id}</string>
    <key>PayloadOrganization</key>
    <string>Sims FreePlay Private Server</string>
    <key>PayloadRemovalDisallowed</key>
    <false/>
    <key>PayloadType</key>
    <string>Configuration</string>
    <key>PayloadUUID</key>
    <string>{outer_uuid}</string>
    <key>PayloadVersion</key>
    <integer>1</integer>
</dict>
</plist>
"""
    return xml.encode("utf-8")
