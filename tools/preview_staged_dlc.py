#!/usr/bin/env python3
"""Let one test device try a staged DLC update before players get it.

Serves DLC files from the staging folder first, then the live folder, and passes every
other request to the real server, so the device keeps its normal account and town. Set
the test device's server address to this computer's LAN address and port.

    python tools/preview_staged_dlc.py --staging-dir <dir> --base-url http://192.168.1.10:8097
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from urllib.parse import urlsplit

import httpx
import uvicorn
from fastapi import FastAPI, Request, Response

_REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_REPO_ROOT))

from sfp_server.cdn.routes import _safe_join, _serve_file_with_range  # noqa: E402

DLC_PREFIXES = ("/fm-0036/", "/stage/fm-0036/", "/skumasset/gameasset/")
DROP = {"host", "connection", "keep-alive", "transfer-encoding", "content-length", "content-encoding", "accept-encoding"}


def create_app(staging: Path, live: Path, upstream: str, base_url: str) -> FastAPI:
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    client = httpx.AsyncClient(base_url=upstream, timeout=60, follow_redirects=False)
    up_host = urlsplit(upstream).netloc.encode()
    base = base_url.rstrip("/").encode()

    @app.api_route("/{path:path}", methods=["GET", "HEAD", "POST", "PUT", "DELETE", "PATCH", "OPTIONS"])
    async def handle(request: Request, path: str) -> Response:
        full = "/" + path
        for prefix in DLC_PREFIXES:
            if full.startswith(prefix) and request.method in ("GET", "HEAD"):
                for root in (staging, live):
                    f = _safe_join(root, full[len(prefix):])
                    if f is not None and f.is_file():
                        return _serve_file_with_range(request, f, cache_control="no-cache")
        headers = [(k, v) for k, v in request.headers.items() if k.lower() not in DROP]
        raw_target = request.scope["raw_path"].decode("latin-1")
        if request.url.query:
            raw_target += "?" + request.url.query
        r = await client.request(
            request.method, raw_target, headers=[*headers, ("accept-encoding", "identity")], content=await request.body()
        )
        body = r.content
        if r.headers.get("content-type", "").startswith(("application/json", "text/")):
            # Keep the device on the preview when the server names its own address.
            for scheme in (b"http://", b"https://"):
                body = body.replace(scheme + up_host, base)
        out = Response(content=body, status_code=r.status_code)
        if request.method != "HEAD":
            out.headers["content-length"] = str(len(body))
        elif "content-length" in r.headers:
            out.headers["content-length"] = r.headers["content-length"]
        for k, v in r.headers.multi_items():
            if k.lower() not in DROP:
                out.headers.append(k, v)
        return out

    return app


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--staging-dir", type=Path, required=True)
    ap.add_argument("--live-dir", type=Path, default=_REPO_ROOT / "assets" / "fm-0036")
    ap.add_argument("--upstream", default="http://fp.idobyte.com")
    ap.add_argument("--base-url", required=True, help="address the test device uses, with the port")
    ap.add_argument("--bind", default=None, help="default: the host in --base-url")
    args = ap.parse_args()
    u = urlsplit(args.base_url)
    uvicorn.run(create_app(args.staging_dir, args.live_dir, args.upstream, args.base_url), host=args.bind or u.hostname, port=u.port or 80)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
