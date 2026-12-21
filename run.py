#!/usr/bin/env python3
"""CLI entrypoint for The Sims FreePlay v5.26.1 Private Server."""

from __future__ import annotations

import argparse
import asyncio
import logging
from pathlib import Path

import uvicorn

from sfp_server.app import create_app
from sfp_server.cdn.pack import parse_asset_list_file, verify_pack_file
from sfp_server.config import GAME_DOMAINS, ServerSettings
from sfp_server.proxy.dns import GameDnsServer
from sfp_server.proxy.gateway import MitmProxyServer, SniHttpsGateway
from sfp_server.tls.ca import CertificateAuthority, build_ios_mobileconfig


def _configure_logging(verbose: bool) -> None:
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )


async def _run_serve(args: argparse.Namespace) -> None:
    enable_proxy = (
        args.with_proxy
        if args.with_proxy is not None
        else (args.mode == "multi_domain")
    )
    enable_https = (
        args.with_https
        if args.with_https is not None
        else (args.mode == "multi_domain")
    )
    passthrough_unknown = bool(args.passthrough and not args.block_unknown)

    settings = ServerSettings(
        routing_mode=args.mode,
        public_base_url=args.public_url,
        host=args.host,
        port=args.port,
        https_port=args.https_port,
        proxy_port=args.proxy_port,
        proxy_passthrough_unknown=passthrough_unknown,
        tls_profile=args.tls_profile,
        app_upgrade_mode=args.app_upgrade,
        frozen_unix_time=args.frozen_time,
    )
    if args.assets_dir:
        settings.assets_dir = Path(args.assets_dir).resolve()
    if args.certs_dir:
        settings.certs_dir = Path(args.certs_dir).resolve()

    app = create_app(settings)
    ca: CertificateAuthority = app.state.ca
    backend_connect_host = "127.0.0.1" if settings.host in ("0.0.0.0", "::") else settings.host

    uv_config = uvicorn.Config(
        app=app,
        host=settings.host,
        port=settings.port,
        log_level="debug" if args.verbose else "info",
        forwarded_allow_ips=backend_connect_host,
    )
    uv_server = uvicorn.Server(uv_config)

    proxy_srv: MitmProxyServer | None = None
    https_srv: SniHttpsGateway | None = None
    dns_srv: GameDnsServer | None = None
    uvicorn_started = False

    try:
        if enable_proxy:
            proxy_srv = MitmProxyServer(
                bind_host=settings.host,
                bind_port=settings.proxy_port,
                backend_host=backend_connect_host,
                backend_port=settings.port,
                ca=ca,
                tls_profile=settings.tls_profile,
                passthrough_unknown=settings.proxy_passthrough_unknown,
            )
            await proxy_srv.start()

        if enable_https:
            https_srv = SniHttpsGateway(
                bind_host=settings.host,
                bind_port=settings.https_port,
                backend_host=backend_connect_host,
                backend_port=settings.port,
                ca=ca,
                tls_profile=settings.tls_profile,
            )
            await https_srv.start()

        if args.with_dns:
            dns_target_ip = args.dns_ip
            if not dns_target_ip:
                raise SystemExit("Error: --with-dns requires --dns-ip <your-lan-ip> (e.g. 192.168.1.100)")
            dns_bind_host = args.dns_host or dns_target_ip
            dns_srv = GameDnsServer(
                bind_host=dns_bind_host,
                bind_port=args.dns_port,
                target_ip=dns_target_ip,
                upstream_host=args.dns_upstream,
            )
            await dns_srv.start()

        logging.getLogger("sfp.cli").info(
            "Listeners active -> HTTP :%d | MITM Proxy :%s (passthrough=%s) | SNI HTTPS :%s | DNS :%s",
            settings.port,
            settings.proxy_port if enable_proxy else "OFF",
            settings.proxy_passthrough_unknown,
            settings.https_port if enable_https else "OFF",
            f"{args.dns_host or args.dns_ip}:{args.dns_port}" if dns_srv else "OFF",
        )

        uvicorn_started = True
        await uv_server.serve()
    finally:
        if proxy_srv is not None:
            await proxy_srv.stop()
        if https_srv is not None:
            await https_srv.stop()
        if dns_srv is not None:
            await dns_srv.stop()
        if not uvicorn_started and getattr(app.state, "storage", None) is not None:
            app.state.storage.close()


def _run_init_ca(args: argparse.Namespace) -> None:
    settings = ServerSettings()
    if args.certs_dir:
        settings.certs_dir = Path(args.certs_dir).resolve()
    settings.ensure_dirs()
    ca = CertificateAuthority(settings.certs_dir)
    cert_path, key_path = ca.ensure_ca()

    profile_path = settings.certs_dir / "SimsFreePlay-Private-CA.mobileconfig"
    profile_path.write_bytes(build_ios_mobileconfig(ca_der=ca.ca_cert_der()))

    if args.pre_mint:
        for domain in GAME_DOMAINS:
            ca.ensure_leaf_cert(domain)

    print(f"Root CA certificate : {cert_path}")
    print(f"Root CA private key : {key_path}")
    print(f"iOS profile         : {profile_path}")
    print(f"SHA-256 fingerprint : {ca.ca_fingerprint_sha256()}")
    print("\nTo trust on iOS:")
    print("  1. Open http://<your-lan-ip>:8080/profile.mobileconfig in Safari on your iOS device.")
    print("  2. Install the profile under Settings -> General -> Profile / VPN & Device Management.")
    print("  3. On iOS 10.3+, enable full trust under Settings -> General -> About -> Certificate Trust Settings.")


# Known v5.26.1 iOS DLC pack metadata (MD5s of the IPA's dist/assets/asset_list_*.txt files)
KNOWN_5261_PACKS: tuple[tuple[str, str, int, int], ...] = (
    ("asset_list_dlc_postlevel10.txt", "4223f0f44d4eff6953495ea9a5adbc3a.bin", 41, 15_519_027),
    ("asset_list_dlc_postlevel10_models.txt", "b76205d0d0a7ddc102efa354a38806aa.bin", 2915, 80_247_521),
    (
        "asset_list_dlc_postlevel10_sku_texture_pvrtc.txt",
        "43317168f1fd89bdcc25f27396c08693.bin",
        3280,
        165_664_522,
    ),
    ("asset_list_dlc_postlevel10_sound.txt", "59fbc36fc559613c8445d3cd392808dc.bin", 19, 6_113_199),
    ("asset_list_dlcbridging_models.txt", "634f6b0c628dcd397f9f08c91867c7ba.bin", 3, 25_110),
    (
        "asset_list_dlcbridging_sku_texture_pvrtc.txt",
        "436d0369d8451025db81be67192d891f.bin",
        24,
        2_474_639,
    ),
)


def _run_check_assets(args: argparse.Namespace) -> None:
    settings = ServerSettings()
    assets_dir = Path(args.assets_dir).resolve() if args.assets_dir else settings.assets_dir
    fm_dir = assets_dir / "fm-0036"
    list_dir = Path(args.lists_dir).resolve() if args.lists_dir else fm_dir

    list_files = sorted(list_dir.glob("asset_list_*.txt"))
    if not list_files:
        print(f"Expected v5.26.1 DLC packs in {fm_dir}:\n")
        present_cnt = 0
        for list_name, pack_name, file_count, approx_bytes in KNOWN_5261_PACKS:
            pack_path = fm_dir / pack_name
            if pack_path.is_file():
                present_cnt += 1
                actual_mb = pack_path.stat().st_size / (1024 * 1024)
                status = f"PRESENT ({actual_mb:.2f} MiB)"
            else:
                status = "MISSING"
            print(
                f"  {list_name:50s} -> {pack_name} "
                f"({file_count:4d} files, ~{approx_bytes / (1024*1024):6.2f} MiB) [{status}]"
            )
        extra_bins = sorted(
            p.name for p in fm_dir.glob("*.bin") if p.name not in {x[1] for x in KNOWN_5261_PACKS}
        )
        if extra_bins:
            print(f"\nAdditional custom/repacked .bin files in {fm_dir}: {', '.join(extra_bins)}")
        print(f"\nSummary: {present_cnt}/{len(KNOWN_5261_PACKS)} stock v5.26.1 packs installed.")
        print(
            "Tip: pass --lists-dir /path/to/extracted/Payload/SIMS3_UNIVERSAL.app/dist/assets "
            "for full entry-by-entry MD5 verification."
        )
        return

    for lf in list_files:
        manifest = parse_asset_list_file(lf)
        pack_path = fm_dir / manifest.pack_filename
        status = "PRESENT" if pack_path.is_file() else "MISSING"
        print(
            f"{lf.name:50s} -> {manifest.pack_filename} "
            f"({len(manifest.entries):4d} files, {manifest.total_pack_bytes / (1024*1024):6.2f} MiB) [{status}]"
        )
        if pack_path.is_file():
            errs = verify_pack_file(manifest, pack_path)
            if errs:
                print(f"  ERRORS ({len(errs)}): {errs[:3]}")
            else:
                print("  VERIFIED OK")


def main() -> None:
    parser = argparse.ArgumentParser(description="The Sims FreePlay v5.26.1 (iOS) Private Server")
    parser.add_argument("-v", "--verbose", action="store_true", help="Enable debug logging")
    sub = parser.add_subparsers(dest="command", required=True)

    p_serve = sub.add_parser("serve", help="Run the private server (with optional MITM proxy / SNI HTTPS)")
    p_serve.add_argument("--mode", choices=("multi_domain", "single_host"), default="multi_domain")
    p_serve.add_argument("--public-url", default="http://127.0.0.1:8080", help="Base URL for single_host mode")
    p_serve.add_argument("--host", default="0.0.0.0")
    p_serve.add_argument("--port", type=int, default=8080, help="HTTP / FastAPI port")
    p_serve.add_argument("--with-proxy", dest="with_proxy", action="store_true", default=None, help="Enable HTTP/HTTPS MITM proxy (default ON in multi_domain mode)")
    p_serve.add_argument("--no-proxy", dest="with_proxy", action="store_false", help="Disable HTTP/HTTPS MITM proxy")
    p_serve.add_argument("--proxy-port", type=int, default=8888, help="MITM proxy port")
    p_serve.add_argument("--passthrough", action="store_true", help="Pass through public HTTP/HTTPS non-game domains in MITM proxy (default OFF)")
    p_serve.add_argument("--block-unknown", action="store_true", help="Explicitly block non-game domains with 403 in MITM proxy")
    p_serve.add_argument("--with-https", dest="with_https", action="store_true", default=None, help="Enable direct multi-domain SNI HTTPS server (default ON in multi_domain mode)")
    p_serve.add_argument("--no-https", dest="with_https", action="store_false", help="Disable direct multi-domain SNI HTTPS server")
    p_serve.add_argument("--https-port", type=int, default=8443, help="SNI HTTPS port (use 443 with DNS/hosts)")
    p_serve.add_argument("--with-dns", action="store_true", help="Start built-in DNS responder for game domains (routes Cloudcell CFReadStream + Synergy)")
    p_serve.add_argument("--dns-ip", default=None, help="LAN IP returned for game domains in --with-dns mode (e.g. 192.168.1.100)")
    p_serve.add_argument("--dns-host", default=None, help="Bind IP for DNS server (defaults to --dns-ip to avoid systemd-resolved on 127.0.0.53)")
    p_serve.add_argument("--dns-port", type=int, default=53, help="UDP DNS port (default 53)")
    p_serve.add_argument("--dns-upstream", default="1.1.1.1", help="Upstream DNS resolver for non-game domains")
    p_serve.add_argument("--tls-profile", choices=("legacy", "modern"), default="legacy")
    p_serve.add_argument("--app-upgrade", type=int, choices=(0, 1, 2), default=0, help="0=no update, 1=optional, 2=forced")
    p_serve.add_argument("--frozen-time", type=float, default=None, help="Optional fixed Unix timestamp (e.g. 1482000000 for Dec 2016)")
    p_serve.add_argument("--assets-dir", default=None)
    p_serve.add_argument("--certs-dir", default=None)

    p_ca = sub.add_parser("init-ca", help="Generate Root CA, iOS .mobileconfig, and optional host certs")
    p_ca.add_argument("--certs-dir", default=None)
    p_ca.add_argument("--pre-mint", action="store_true", help="Pre-generate leaf certs for all game domains")

    p_assets = sub.add_parser("check-assets", help="Inspect expected <md5>.bin DLC pack names and verify installed packs")
    p_assets.add_argument("--assets-dir", default=None)
    p_assets.add_argument("--lists-dir", default=None, help="Directory containing asset_list_*.txt files from your IPA")

    p_hosts = sub.add_parser("print-hosts", help="Print /etc/hosts entries mapping all game domains to your LAN IP")
    p_hosts.add_argument("--ip", required=True, help="LAN IP of this server (e.g. 192.168.1.100)")

    args = parser.parse_args()
    _configure_logging(args.verbose)

    if args.command == "serve":
        try:
            import uvloop

            uvloop.run(_run_serve(args))
        except ImportError:
            asyncio.run(_run_serve(args))
    elif args.command == "init-ca":
        _run_init_ca(args)
    elif args.command == "check-assets":
        _run_check_assets(args)
    elif args.command == "print-hosts":
        print("# The Sims FreePlay v5.26.1 Private Server")
        for domain in GAME_DOMAINS:
            print(f"{args.ip}\t{domain}")


if __name__ == "__main__":
    main()
