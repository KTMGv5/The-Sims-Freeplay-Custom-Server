"""EA Nimble / Synergy API endpoints for The Sims FreePlay v5.26.1.

Verified from `SynergyEnvironmentUpdater` (`0xc16000..0xc18800`) and
`SynergyEnvironment` (`0xc046c0`) in SIMS3_UNIVERSAL v5.26.1:
- `getDirectionByBundle`: returns `resultCode: 0`, `appUpgrade: 0` (bypasses
  force-update), and `serverData` as a JSON array of `{"key": ..., "value": ...}`.
- `getDeviceID` / `validateDeviceID`: returns `deviceId`.
- `obtainAndVerifyIds`: returns `uid`, `anonUsrTok`, `deviceId`.
- `getAnonUid`: returns `uid`.
- `rest/agerequirements/ip`: returns `ageRequirement`.
"""

from __future__ import annotations

from functools import lru_cache
import json
from pathlib import Path
import re
import secrets
from urllib.parse import parse_qs, urlparse

from fastapi import APIRouter, Request

from sfp_server.cloudcell.routes import _direct_request_base_url
from sfp_server.config import ServerSettings
from sfp_server.private.catalog import SKU_TIERS, resolve_product
from sfp_server.storage import ServerStorage, extract_playtime_receipt_token


_EXTRA_MTX_SKU_RE = re.compile(rb"com\.ea\.mtx\.[0-9A-Za-z_.-]+")
_ANDROID_GP_SKU_RE = re.compile(rb"(?<=\x00)(\d{5,9})(?=\x00)")


@lru_cache(maxsize=8)
def _scan_mtx_skus_cached(
    mtx_entries: tuple[tuple[str, int], ...]
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Single-pass scan of unpacked `mtx.sb` files keyed by `(path, mtime_ns)`."""
    extra_found: set[str] = set()
    gp_found: set[str] = set()
    for p_str, _mtime_ns in mtx_entries:
        try:
            raw = Path(p_str).read_bytes()
        except OSError:
            continue
        for match in _EXTRA_MTX_SKU_RE.findall(raw):
            sku = match.decode("ascii", errors="ignore")
            if sku:
                extra_found.add(sku)
        for match in _ANDROID_GP_SKU_RE.findall(raw):
            sku = match.decode("ascii", errors="ignore")
            if sku:
                gp_found.add(sku)
    return tuple(sorted(extra_found)), tuple(sorted(gp_found))


def _scan_mtx_skus(assets_dir_str: str) -> tuple[tuple[str, ...], tuple[str, ...]]:
    assets_dir = Path(assets_dir_str)
    if not assets_dir.is_dir():
        return (), ()
    entries: list[tuple[str, int]] = []
    for mtx_sb in sorted(assets_dir.glob("*/cache/published/data/mtx.sb")):
        try:
            entries.append((str(mtx_sb), mtx_sb.stat().st_mtime_ns))
        except OSError:
            continue
    if not entries:
        return (), ()
    return _scan_mtx_skus_cached(tuple(entries))


def _load_extra_mtx_skus(assets_dir_str: str) -> tuple[str, ...]:
    return _scan_mtx_skus(assets_dir_str)[0]


def _load_android_gp_skus(assets_dir_str: str) -> tuple[str, ...]:
    return _scan_mtx_skus(assets_dir_str)[1]


def _build_server_data(
    settings: ServerSettings,
    *,
    direct_base: str | None = None,
) -> list[dict[str, str]]:
    """Build the Nimble `serverData` array of `{key, value}` pairs."""
    if direct_base or settings.routing_mode == "single_host":
        base = (direct_base or settings.public_base_url).rstrip("/")
        parsed = urlparse(base)
        host_only = parsed.netloc or "127.0.0.1:8080"
        mapping = {
            "synergy.director": base,
            "synergy.user": base,
            "synergy.drm": base,
            "synergy.m2u": base,
            "synergy.pns": base,
            "synergy.product": base,
            "synergy.tracking": base,
            "synergy.s2s": base,
            "geoip.url": base,
            "akamai.url": f"{base}/skumasset/gameasset/",
            "dmg.url": base,
            "mayhem.url": base,
            "ens.url": base,
            "friends.url": base,
            "avatars.url": base,
            "origincasualapp.url": base,
            "origincasualserver.url": base,
            "eadp.friends.host": host_only,
        }
    else:
        mapping = {
            "synergy.director": "https://syn-dir.sn.eamobile.com",
            "synergy.user": "https://syn-user.sn.eamobile.com",
            "synergy.drm": "https://syn-drm.sn.eamobile.com",
            "synergy.m2u": "https://syn-m2u.sn.eamobile.com",
            "synergy.pns": "https://syn-pns.sn.eamobile.com",
            "synergy.product": "https://syn-product.sn.eamobile.com",
            "synergy.tracking": "https://syn-tracking.sn.eamobile.com",
            "synergy.s2s": "https://syn-s2s.sn.eamobile.com",
            "geoip.url": "https://geoip.sn.eamobile.com",
            "akamai.url": "http://cdn.skum.eamobile.com/skumasset/gameasset/",
            "dmg.url": "https://dmg.eamobile.com",
            "mayhem.url": "https://mayhem.eamobile.com",
            "ens.url": "https://ens.eamobile.com",
            "friends.url": "https://friends.eamobile.com",
            "avatars.url": "https://avatars.eamobile.com",
            "origincasualapp.url": "https://origincasualapp.eamobile.com",
            "origincasualserver.url": "https://origincasualserver.eamobile.com",
            "eadp.friends.host": "friends.eamobile.com",
        }
    return [{"key": k, "value": v} for k, v in mapping.items()]


def _client_ip(request: Request) -> str:
    peer = request.client.host if request.client else ""
    if peer in ("127.0.0.1", "::1", "::ffff:127.0.0.1", "testclient"):
        xff = request.headers.get("x-forwarded-for", "").strip()
        if xff:
            first = xff.split(",", 1)[0].strip()
            if first:
                return first
    return peer or "local"


def _extract_device_key(request: Request) -> str:
    q = request.query_params
    for param in ("vendorID", "idfv", "eadeviceid", "deviceId", "macHash", "hwId", "uid"):
        val = (q.get(param) or "").strip()
        if not val:
            continue
        if param in ("hwId", "uid") and _clean_positive_numeric_id(val) is None:
            continue
        return f"{param}:{val}"
    dev_str = q.get("deviceString")
    ip = _client_ip(request)
    if dev_str:
        # Include client IP so two devices of the same hardware model do not collide on first boot
        return f"deviceString:{dev_str}@{ip}"
    return f"ip:{ip}"


def _to_int_id(value: str | int, fallback: int = 100001) -> int:
    """Convert stored ID to a positive <=63-bit integer for Nimble JSON `-stringValue`."""
    if isinstance(value, int):
        return value if 0 < value < 2**63 else fallback
    s = str(value).strip()
    if s.isascii() and s.isdigit():
        num = int(s)
        return num if 0 < num < 2**63 else fallback
    # Deterministic positive 31-bit fallback for legacy non-numeric DB rows
    acc = 0
    for ch in s.encode("utf-8"):
        acc = (acc * 131 + ch) & 0x7FFFFFFF
    return acc or fallback


def _clean_positive_numeric_id(raw: str | None) -> str | None:
    s = (raw or "").strip()
    if s.isascii() and s.isdigit() and 0 < int(s) < 2**63:
        return s
    return None


def create_synergy_router(settings: ServerSettings, storage: ServerStorage) -> APIRouter:
    router = APIRouter(tags=["synergy"])

    @router.get("/director/api/iphone/getDirectionByBundle")
    @router.get("/director/api/android/getDirectionByPackage")
    async def get_direction_by_bundle(request: Request) -> dict:
        requested_hw = _clean_positive_numeric_id(request.query_params.get("hwId"))
        existing = storage.find_synergy_device_by_hw_id(requested_hw) if requested_hw else None
        if existing is not None:
            dev = existing
        else:
            device_key = _extract_device_key(request)
            dev = storage.get_or_create_synergy_device(
                device_key,
                preferred_hw_id=requested_hw or None,
            )
        bundle_id = (
            request.query_params.get("bundleId")
            or request.query_params.get("packageId")
            or settings.bundle_id
        )
        direct_base = _direct_request_base_url(request)
        hw_id_int = _to_int_id(dev["ea_hardware_id"], fallback=100001)
        request.state.capture_note = (
            f"Synergy getDirection bundle={bundle_id} "
            f"hwId={hw_id_int} upgrade={settings.app_upgrade_mode} mode={settings.routing_mode}"
        )
        return {
            "resultCode": 0,
            "message": "OK",
            "appUpgrade": int(settings.app_upgrade_mode),
            "sellId": _to_int_id(settings.sell_id, fallback=855090),
            "productId": _to_int_id(settings.product_id, fallback=42702),
            "hwId": hw_id_int,
            "clientId": "simsfree-ios-private",
            "clientSecret": "simsfree-local-secret",
            "mdmAppKey": "simsfree",
            "telemetryFreq": 300,
            "serverData": _build_server_data(settings, direct_base=direct_base),
        }

    @router.get("/user/api/iphone/getDeviceID")
    @router.get("/user/api/android/getDeviceID")
    async def get_device_id(request: Request) -> dict:
        device_key = _extract_device_key(request)
        dev = storage.get_or_create_synergy_device(device_key)
        request.state.capture_note = f"Synergy getDeviceID -> {dev['ea_device_id']}"
        return {
            "resultCode": 0,
            "deviceId": dev["ea_device_id"],
        }

    @router.get("/user/api/iphone/validateDeviceID")
    @router.get("/user/api/android/validateDeviceID")
    async def validate_device_id(request: Request) -> dict:
        requested = (
            request.query_params.get("eadeviceid")
            or request.query_params.get("deviceId")
            or ""
        ).strip()
        if requested:
            existing = storage.find_synergy_device_by_id(requested)
            if existing is not None:
                device_id = existing["ea_device_id"]
            else:
                dev = storage.get_or_create_synergy_device(
                    _extract_device_key(request), preferred_device_id=requested
                )
                device_id = dev["ea_device_id"]
        else:
            dev = storage.get_or_create_synergy_device(_extract_device_key(request))
            device_id = dev["ea_device_id"]
        request.state.capture_note = f"Synergy validateDeviceID -> {device_id}"
        return {
            "resultCode": 0,
            "deviceId": device_id,
        }

    @router.api_route("/user/api/core/obtainAndVerifyIds", methods=["GET", "POST"])
    async def obtain_and_verify_ids(request: Request) -> dict:
        q = request.query_params
        body_params: dict[str, str] = {}
        if request.method == "POST":
            raw_body = await request.body()
            if raw_body:
                ct = (request.headers.get("content-type") or "").lower()
                if "json" in ct or raw_body.lstrip().startswith(b"{"):
                    try:
                        parsed = json.loads(raw_body.decode("utf-8", errors="ignore"))
                        if isinstance(parsed, dict):
                            body_params = {str(k): str(v) for k, v in parsed.items() if v is not None}
                    except Exception:
                        pass
                else:
                    try:
                        qs = parse_qs(raw_body.decode("utf-8", errors="ignore"), keep_blank_values=False)
                        body_params = {k: vals[0] for k, vals in qs.items() if vals}
                    except Exception:
                        pass

        def _param(*names: str) -> str:
            for name in names:
                v = (q.get(name) or body_params.get(name) or "").strip()
                if v:
                    return v
            return ""

        req_dev_id = _param("eadeviceid", "deviceId")
        req_hw_id = _clean_positive_numeric_id(_param("hwId"))
        req_uid = _clean_positive_numeric_id(_param("uid"))

        dev = None
        if req_dev_id:
            dev = storage.find_synergy_device_by_id(req_dev_id)
        if dev is None and req_hw_id:
            dev = storage.find_synergy_device_by_hw_id(req_hw_id)
        if dev is None:
            dev = storage.get_or_create_synergy_device(
                _extract_device_key(request),
                preferred_device_id=req_dev_id or None,
                preferred_uid=req_uid,
                preferred_hw_id=req_hw_id,
            )
        uid_int = _to_int_id(dev["anon_uid"], fallback=10000000001)
        request.state.capture_note = f"Synergy obtainAndVerifyIds -> uid={uid_int} dev={dev['ea_device_id']}"
        return {
            "resultCode": 0,
            "uid": uid_int,
            "anonUsrTok": dev["anon_user_token"],
            "deviceId": dev["ea_device_id"],
        }

    @router.get("/user/api/iphone/getAnonUid")
    @router.get("/user/api/android/getAnonUid")
    async def get_anon_uid(request: Request) -> dict:
        q = request.query_params
        ea_dev_id = (q.get("eadeviceid") or "").strip()
        existing = storage.find_synergy_device_by_id(ea_dev_id) if ea_dev_id else None
        dev = existing or storage.get_or_create_synergy_device(_extract_device_key(request))
        uid_int = _to_int_id(dev["anon_uid"], fallback=10000000001)
        request.state.capture_note = f"Synergy getAnonUid -> uid={uid_int}"
        return {
            "resultCode": 0,
            "uid": uid_int,
        }

    @router.get("/rest/agerequirements/ip")
    async def age_requirements(request: Request) -> dict:
        request.state.capture_note = "Synergy ageRequirements -> 13"
        return {
            "resultCode": 0,
            "ageRequirement": 13,
            "minLegalRegAge": 13,
            "countryCode": "US",
            "agerequirements": {
                "minLegalRegAge": 13,
                "countryCode": "US",
            },
        }

    @router.post("/tracking/api/core/logEvent")
    @router.post("/s2s/api/core/postEvents")
    async def accept_telemetry(request: Request) -> dict:
        request.state.capture_note = f"Synergy telemetry {request.url.path}"
        return {"resultCode": 0}

    @router.get("/product/api/core/getAvailableItems")
    async def get_available_items(request: Request) -> dict:
        # Verified from NimbleMTXCatalogSynergy (iOS) & SynergyCatalog.smali (Android v119):
        # - iOS (`StoreKit`): `m_itemSkuPrefix = "com.ea.mtx."`, prepends it to `sellId`.
        # - Android (`GooglePlay`): `m_itemSkuPrefix = ""`, uses `sellId` verbatim (bare numeric SKUs)
        #   and calls `((Boolean) map.get("free")).booleanValue()`, so `"free"` must be a JSON bool.
        overrides = {
            row["product_id"]: row for row in storage.list_store_price_overrides()
        }
        is_android = (
            (request.query_params.get("includeOfferType") or "").strip().lower() == "true"
            or "android" in (request.headers.get("user-agent") or "").lower()
        )
        assets_root = str(settings.assets_dir.resolve())
        extra_mtx = _load_extra_mtx_skus(assets_root)

        def _item(sell_id_str: str, sku: str, override: dict | None) -> dict:
            item = resolve_product(
                sku,
                points_per_usd=settings.playtime_points_per_usd,
                override=override,
            )
            return {
                "sellId": sell_id_str,
                "title": item["title"],
                "desc": item["description"],
                "consumable": True,
                "free": int(item["points_cost"]) == 0,
                "offerType": "",
                "packUrl": "",
            }

        prefix = "com.ea.mtx."
        # Dicts keep the order and drop duplicates
        if is_android:
            custom_ids = [pid for pid in overrides if not pid.startswith(prefix)]
            ios_ids = [
                sku[len(prefix):]
                for sku in (*SKU_TIERS, *extra_mtx, *overrides)
                if sku.startswith(prefix)
            ]
            raw_ids = (*_load_android_gp_skus(assets_root), *custom_ids, *ios_ids)
            all_ids = dict.fromkeys(clean for raw in raw_ids if (clean := raw.strip()))
            product_data = [
                _item(sid, sid, overrides.get(sid) or overrides.get(f"{prefix}{sid}"))
                for sid in all_ids
            ]
        else:
            all_skus = dict.fromkeys(
                sku for sku in (*SKU_TIERS, *overrides, *extra_mtx) if sku.startswith(prefix)
            )
            product_data = [
                _item(sku[len(prefix):], sku, overrides.get(sku) or overrides.get(sku[len(prefix):]))
                for sku in all_skus
            ]

        request.state.capture_note = (
            f"Synergy getAvailableItems ({'android' if is_android else 'ios'}) count={len(product_data)}"
        )
        return {
            "resultCode": 0,
            "sellId": _to_int_id(settings.sell_id, fallback=855090),
            "productData": product_data,
            "items": product_data,
        }

    @router.get("/product/api/core/getMTXGameCategories")
    async def get_mtx_categories(request: Request) -> dict:
        request.state.capture_note = "Synergy getMTXGameCategories"
        return {
            "resultCode": 0,
            "gameCategoryData": [],
            "categories": [],
        }

    @router.get("/product/api/core/getDownloadItemUrl")
    async def get_download_item_url(request: Request) -> dict:
        request.state.capture_note = "Synergy getDownloadItemUrl"
        return {"resultCode": 0, "url": ""}

    @router.get("/drm/api/core/getNonce")
    async def get_drm_nonce(request: Request) -> dict:
        request.state.capture_note = "Synergy drm getNonce"
        return {"resultCode": 0, "nonce": secrets.token_hex(16)}

    @router.get("/drm/api/core/getPurchasedItems")
    async def get_drm_purchased_items(request: Request) -> dict:
        request.state.capture_note = "Synergy drm getPurchasedItems"
        return {"resultCode": 0, "purchasedItems": [], "items": []}

    @router.post("/drm/api/iphone/verifyAndRecordPurchase")
    @router.post("/drm/api/android/verifyAndRecordPurchase")
    async def verify_purchase(request: Request) -> dict:
        try:
            body = await request.json()
            if not isinstance(body, dict):
                body = {}
        except Exception:
            body = {}

        receipt_raw = str(body.get("receipt") or "").strip()
        if receipt_raw:
            matched_tx = None
            tok = extract_playtime_receipt_token(receipt_raw)
            req_sku = str(body.get("itemSellId") or body.get("productId") or "").strip() or None
            if tok:
                matched_tx = storage.verify_store_receipt(tok, product_id=req_sku)
            if matched_tx is None:
                request.state.capture_note = "Synergy DRM verify REJECTED (invalid Playtime receipt)"
                return {
                    "resultCode": -1,
                    "message": "Invalid or unverified Playtime Store receipt.",
                    "verified": False,
                }
            request.state.capture_note = (
                f"Synergy DRM VERIFIED tx={matched_tx['id']} sku={matched_tx['product_id']}"
            )
            return {
                "resultCode": 0,
                "message": "OK",
                "verified": True,
                "transactionId": str(body.get("transactionId") or f"1-sfp-tx-{matched_tx['id']}"),
            }

        request.state.capture_note = "Synergy verifyAndRecordPurchase"
        return {"resultCode": 0, "message": "OK", "verified": True}

    @router.post("/m2u/api/core/registerDevice")
    @router.post("/pns/api/iphone/registerDevice")
    @router.post("/pns/api/android/registerDevice")
    async def register_push(request: Request) -> dict:
        request.state.capture_note = f"Synergy push {request.url.path}"
        return {"resultCode": 0}

    # EA Notification Service (ens.eamobile.com) push / event registration routes
    @router.api_route("/games/{game_id}/devices", methods=["POST", "PUT", "DELETE", "GET"])
    @router.api_route("/games/{game_id}/events", methods=["POST", "GET"])
    @router.api_route("/games/{game_id}/users/{user_id}/inapp", methods=["POST", "GET"])
    async def ens_stub(request: Request, game_id: str, user_id: str | None = None) -> dict:
        request.state.capture_note = f"ENS {request.method} {request.url.path}"
        return {"resultCode": 0, "status": "ok"}

    return router
