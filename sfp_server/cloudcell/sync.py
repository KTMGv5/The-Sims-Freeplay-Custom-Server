"""Cloudcell /CC_Sync.php protocol parser and SubSync dispatcher.

Request & response wire layouts verified from `CC_SyncManager_Class`
(`0xc3f0ac`, `0xc3f298`, `0xc3f49c`, `0xc3f978`) in SIMS3_UNIVERSAL v5.26.1.
"""

from __future__ import annotations

import base64
import logging
import re
from dataclasses import dataclass, field

from sfp_server.cloudcell.blob import (
    BinaryBlobError,
    BinaryReader,
    BinaryWriter,
    double_box,
    double_unbox,
    unbox_data,
)
from sfp_server.config import ServerSettings
from sfp_server.storage import ServerStorage, extract_playtime_receipt_token

logger = logging.getLogger("sfp.cloudcell")

# Verified SubSync numeric IDs from cc_automagic_const.js & QueueSubSync xrefs
SUBSYNC_ACHIEVEMENT_REFRESH = 2
SUBSYNC_TEXT_REFRESH = 11
SUBSYNC_FILE_REFRESH = 13
SUBSYNC_ONLINE_CHECK = 25
SUBSYNC_MEMBER_FACEBOOK = 26
SUBSYNC_MEMBER_TWITTER = 32
SUBSYNC_MEMBER_GAME_SAVE_LIST = 47
SUBSYNC_IN_GAME_MESSAGE = 64  # 0x40 (CC_MessageManager; 3 strings if non-empty, verified at 0xc22d04 & 0xc21ab4)
SUBSYNC_CLOUDCELL_BLOB_64 = SUBSYNC_IN_GAME_MESSAGE  # backwards-compatible alias
SUBSYNC_TELEMETRY_68 = 68
SUBSYNC_MEMBER_IS_VALID = 69
SUBSYNC_SOCIAL_MEDIA_POST = 75
SUBSYNC_SOCIAL_MEDIA_CHECK = 76
SUBSYNC_CLIENT_VERSION_80 = 80
SUBSYNC_STORE_RECEIPT = 89
SUBSYNC_STORE_REFRESH = 10450
SUBSYNC_FETCH_STORE_GIFTS = 10460  # 0x28dc (GiftManager::FetchStoreGifts)
SUBSYNC_FETCH_ADHOC_GIFTS = 10480  # 0x28f0 (GiftManager::FetchAdHocGifts)
SUBSYNC_ACK_ADHOC_GIFTS = 10481  # 0x28f1 (GiftManager::AckAdHocGifts)
SUBSYNC_BULK_REQUEST = 10499  # 0x2903 (im::app::cloudcell::BulkRequest — Party Boat leaderboards & friends)
SUBSYNC_GET_TIME = 10503  # 0x2907 (im::app::cloudcell::SubSyncGetTime)
SUBSYNC_GET_DOWNLOAD_URLS = 10508  # 0x290c (im::app::cloudcell::SubSyncGetDownloadUrls)
VISIT_SUFFIX = "_visit"  # slot name in the address a neighbor downloads from
SUBSYNC_GET_UPLOAD_URL = 10509  # 0x290d (im::app::cloudcell::SubSyncGetUploadUrl)
SUBSYNC_GAME_CONFIG = 10631  # 0x2987 (CC_GameConfigManager_Class)
SUBSYNC_CLOUDCELL_ID = 10641  # 0x2991 (Cloudcell member token -> u32 map, verified at 0xc21f30)
SUBSYNC_EVENT_COUNTERS = 10663  # 0x29a7 (all_event_counters)
SUBSYNC_PURCHASE_LOG = 10704  # 0x29d0 (post-purchase transaction receipt telemetry)
SUBSYNC_10769 = 10769  # 0x2a11 (v119 empty string vector -> u32(0))

_SAFE_SLOT_RE = re.compile(r"[^a-zA-Z0-9._-]")


def _cloud_save_slot_for_version(game_version: int) -> str:
    """Isolate Cloud Save slots between v5.26.1 (`<= 2000` -> `ios`) and v119+ (`v119`)."""
    return "ios" if game_version <= 2000 else "v119"

SUBSYNC_NAMES: dict[int, str] = {
    SUBSYNC_ACHIEVEMENT_REFRESH: "ACHIEVEMENT_REFRESH",
    SUBSYNC_TEXT_REFRESH: "TEXT_REFRESH",
    SUBSYNC_FILE_REFRESH: "FILE_REFRESH",
    22: "CLOUDCELL_22",
    SUBSYNC_ONLINE_CHECK: "ONLINE_CHECK",
    SUBSYNC_MEMBER_FACEBOOK: "MEMBER_FACEBOOK",
    SUBSYNC_MEMBER_TWITTER: "MEMBER_TWITTER",
    SUBSYNC_MEMBER_GAME_SAVE_LIST: "MEMBER_GAME_SAVE_LIST",
    SUBSYNC_IN_GAME_MESSAGE: "IN_GAME_MESSAGE",
    SUBSYNC_TELEMETRY_68: "TELEMETRY_68",
    SUBSYNC_MEMBER_IS_VALID: "MEMBER_IS_VALID",
    SUBSYNC_SOCIAL_MEDIA_POST: "SOCIAL_MEDIA_POST",
    SUBSYNC_SOCIAL_MEDIA_CHECK: "SOCIAL_MEDIA_CHECK",
    SUBSYNC_CLIENT_VERSION_80: "CLIENT_VERSION_80",
    82: "CLOUDCELL_82",
    SUBSYNC_STORE_RECEIPT: "STORE_RECEIPT",
    10443: "CLOUDCELL_10443",
    SUBSYNC_STORE_REFRESH: "STORE_REFRESH",
    SUBSYNC_FETCH_STORE_GIFTS: "FETCH_STORE_GIFTS",
    SUBSYNC_FETCH_ADHOC_GIFTS: "FETCH_ADHOC_GIFTS",
    SUBSYNC_ACK_ADHOC_GIFTS: "ACK_ADHOC_GIFTS",
    SUBSYNC_BULK_REQUEST: "BULK_REQUEST",
    SUBSYNC_GET_TIME: "SubSyncGetTime",
    SUBSYNC_GET_DOWNLOAD_URLS: "SubSyncGetDownloadUrls",
    SUBSYNC_GET_UPLOAD_URL: "SubSyncGetUploadUrl",
    10556: "CLOUDCELL_10556",
    SUBSYNC_GAME_CONFIG: "GAME_CONFIG_REFRESH",
    SUBSYNC_CLOUDCELL_ID: "CLOUDCELL_MEMBER_TOKEN",
    10660: "CLOUDCELL_10660",
    10661: "CLOUDCELL_10661",
    10662: "CLOUDCELL_10662",
    SUBSYNC_EVENT_COUNTERS: "EVENT_COUNTERS",
    10704: "CLOUDCELL_10704",
    SUBSYNC_10769: "CLOUDCELL_10769",
}


@dataclass
class AuthRecord:
    auth_type: int
    fields: list[str]


@dataclass
class SubSyncRequest:
    subsync_type: int
    version: int
    flag: int
    payload: bytes

    @property
    def name(self) -> str:
        return SUBSYNC_NAMES.get(self.subsync_type, f"UNKNOWN_{self.subsync_type}")


@dataclass
class SyncRequest:
    protocol_version: int
    game_id: int
    game_version: int
    text_version: int
    client_strings: list[str]
    reserved_zero: int
    auth_records: list[AuthRecord]
    member_id: int
    subsyncs: list[SubSyncRequest] = field(default_factory=list)


def decode_sync_request(raw_body: bytes) -> SyncRequest:
    """Unbox and parse a `POST /CC_Sync.php` request body."""
    # Production client double-boxes (XOR -> ZLIB); also tolerate single-boxed payloads in tests.
    outer_plain, _ = unbox_data(raw_body)
    try:
        plain, _ = unbox_data(outer_plain)
    except BinaryBlobError:
        plain = outer_plain

    r = BinaryReader(plain)
    protocol_version = r.read_u32()
    game_id = r.read_u32()
    game_version = r.read_u32()
    text_version = r.read_u32()

    if protocol_version >= 40:
        bundle_id = r.read_string()
        dev_id_count = r.read_u32()
        dev_parts: list[str] = []
        for _ in range(dev_id_count):
            dev_type = r.read_u32()
            dev_val = r.read_string()
            if dev_val:
                dev_parts.append(f"{dev_type}:{dev_val}")
        platform_name = r.read_string()
        client_strings = [bundle_id, *dev_parts, platform_name]
        reserved_zero = 0

        auth_count = r.read_u32()
        auth_records = []
        for _ in range(auth_count):
            auth_type = r.read_u32()
            fields = [r.read_string(), r.read_string()]
            auth_records.append(AuthRecord(auth_type=auth_type, fields=fields))
        _ea_token = r.read_string()
        member_id = 0
    else:
        # Exact 7 header strings packed in CC_SyncManager (0xc3f164 .. 0xc3f212)
        client_strings = [r.read_string() for _ in range(7)]
        reserved_zero = r.read_u32()

        # Auth block (0xc3f298 .. 0xc3f3ec)
        auth_count = r.read_u32()
        auth_records = []
        for _ in range(auth_count):
            auth_type = r.read_u32()
            fields = [r.read_string() for _ in range(4)]
            auth_records.append(AuthRecord(auth_type=auth_type, fields=fields))
        member_id = r.read_u32()

    # Queued subsync entries (0xc3f5bc .. 0xc3f630)
    subsyncs: list[SubSyncRequest] = []
    while r.remaining >= 16:
        subsync_type = r.read_u32()
        version = r.read_u32()
        flag = r.read_u32()
        payload_len = r.read_u32()
        payload = r.read_bytes(payload_len)
        subsyncs.append(
            SubSyncRequest(
                subsync_type=subsync_type,
                version=version,
                flag=flag,
                payload=payload,
            )
        )

    return SyncRequest(
        protocol_version=protocol_version,
        game_id=game_id,
        game_version=game_version,
        text_version=text_version,
        client_strings=client_strings,
        reserved_zero=reserved_zero,
        auth_records=auth_records,
        member_id=member_id,
        subsyncs=subsyncs,
    )


def build_sync_response(
    *,
    member_id: int,
    config_version: int,
    subsync_blobs: list[bytes],
    success: int = 1,
    bool_flag_1: bool = False,
    bool_flag_2: bool = False,
    disabled_subsyncs: list[int] | None = None,
    xor_seed: int | None = None,
    protocol_version: int = 31,
) -> bytes:
    """Encode and double-box a `CC_Sync.php` response body (v31 @ 0xc3f978, v40+ @ 0x1fcfbd4)."""
    w = BinaryWriter()
    w.write_u32(success)
    w.write_u32(config_version)
    if protocol_version >= 40:
        # AuthManager::UnpackSyncAuthResponse reads 24 bytes: u64 member_id, u64 reserved, u32 reserved, bool flag
        w.write_u64(member_id)
        w.write_u64(0)
        w.write_u32(0)
        w.write_bool(bool_flag_1)
    else:
        w.write_u32(member_id)
        w.write_bool(bool_flag_1)
        w.write_bool(bool_flag_2)

    for sub_blob in subsync_blobs:
        w.write_sub_blob(sub_blob)

    disabled = disabled_subsyncs or []
    w.write_u32(len(disabled))
    for sub_id in disabled:
        w.write_u32(sub_id)

    return double_box(w.to_bytes(), xor_seed=xor_seed)


class CloudcellSyncHandler:
    """Dispatches decoded Cloudcell SubSync requests to clean-room handlers."""

    def __init__(self, settings: ServerSettings, storage: ServerStorage) -> None:
        self.settings = settings
        self.storage = storage

    def handle_sync(
        self,
        raw_body: bytes,
        *,
        request_base_url: str | None = None,
    ) -> tuple[bytes, SyncRequest, int]:
        req = decode_sync_request(raw_body)
        client_key = "|".join(s for s in req.client_strings if s) or f"g{req.game_id}"

        # If the client logged into our Private Server Login (GKLocalPlayer / Android hook),
        # its player ID (`G:sfp_<account_id>` or `sfp_<account_id>`) appears in auth_records.
        # Map the session to that Private Account's linked Cloudcell member_id so
        # Cloud Saves and Gifts roam seamlessly across all of the player's devices.
        account_member_id: int | None = None
        linked_account_id: int | None = None
        for rec in req.auth_records:
            for field_val in rec.fields:
                if field_val.startswith("G:sfp_") or field_val.startswith("sfp_"):
                    acct = self.storage.get_private_account_by_gc_id(field_val)
                    if acct is not None:
                        linked_account_id = int(acct["account_id"])
                        if acct.get("member_id"):
                            account_member_id = int(acct["member_id"])
                        break
            if linked_account_id is not None:
                break

        if linked_account_id is not None and account_member_id is None:
            # Never inherit another player's member_id from req.member_id or client_key;
            # let get_or_create_member_id allocate a fresh member ID if needed.
            effective_requested = 0xFFFFFFFF
        else:
            effective_requested = account_member_id if account_member_id is not None else req.member_id
        member_id = self.storage.get_or_create_member_id(
            requested_member_id=effective_requested,
            client_key=(
                f"private_account:{linked_account_id}:{client_key}"
                if (linked_account_id is not None and account_member_id is None)
                else client_key
            ),
            device_info=client_key[:256],
            default_member_id=self.settings.default_member_id,
        )
        if linked_account_id is not None:
            if account_member_id is None:
                self.storage.link_private_account_member(linked_account_id, member_id)
            self.storage.bind_client_key_to_member(client_key, member_id)

        batch_subsync_ids = {sub.subsync_type for sub in req.subsyncs}
        responses: list[bytes] = []
        for sub in req.subsyncs:
            resp_blob = self._dispatch_subsync(
                sub,
                member_id=member_id,
                batch_subsync_ids=batch_subsync_ids,
                game_version=req.game_version,
                protocol_version=req.protocol_version,
                request_base_url=request_base_url,
            )
            responses.append(resp_blob)

        wire = build_sync_response(
            member_id=member_id,
            config_version=self.settings.cloudcell_config_version,
            subsync_blobs=responses,
            protocol_version=req.protocol_version,
        )
        return wire, req, member_id

    def _dispatch_subsync(
        self,
        sub: SubSyncRequest,
        *,
        member_id: int,
        batch_subsync_ids: set[int] | None = None,
        game_version: int = 1665,
        protocol_version: int = 31,
        request_base_url: str | None = None,
    ) -> bytes:
        sid = sub.subsync_type
        w = BinaryWriter()

        # 1. SubSyncGetTime (10503 / 0x2907): <u32 0><u32 unix_timestamp_sec>
        if sid == SUBSYNC_GET_TIME:
            now_sec = int(self.settings.current_server_time())
            w.write_u32(0)
            w.write_u32(now_sec)
            logger.info("SubSyncGetTime -> ts=%d", now_sec)
            return w.to_bytes()

        # 2. GameConfigManager (10631 / 0x2987): count=0 keeps seed config from CC_SeedData.bin
        if sid == SUBSYNC_GAME_CONFIG:
            w.write_u32(0)
            return w.to_bytes()

        # 3. FileManager (13): count=0 keeps bundled seed files
        if sid == SUBSYNC_FILE_REFRESH:
            w.write_u32(0)
            return w.to_bytes()

        # 4. TextManager (11): count=0 keeps bundled localized text
        if sid == SUBSYNC_TEXT_REFRESH:
            w.write_u32(0)
            return w.to_bytes()

        # 5. AchievementManager (2): empty blob keeps seed achievements
        if sid == SUBSYNC_ACHIEVEMENT_REFRESH:
            return b""

        # 6. Store refresh (10450): empty blob keeps seed store catalog
        if sid == SUBSYNC_STORE_REFRESH:
            return b""

        # 6b. Store receipt verification (89 / 0x59 — ConfirmReceiptWithCloudcell):
        # Request (0xc3be88..0xc3bf00): u32 store_type, str s1, str s2, str s3, u32 n, u32 sandbox
        # Response (0xc3bf88..0xc3d130):
        #   bool conn_fail (0=OK), bool server_ok (1=OK), u32 receipt_id (MUST be >0!),
        #   bool is_valid (1), bool extra_flag (0)
        if sid == SUBSYNC_STORE_RECEIPT:
            tokens_to_check: list[str] = []
            req_product_id: str | None = None
            if sub.payload:
                try:
                    pr = BinaryReader(sub.payload)
                    _store_type = pr.read_u32() if pr.remaining >= 4 else 0
                    for idx in range(3):
                        if pr.remaining >= 4:
                            val = pr.read_string()
                            if idx == 0 and val:
                                req_product_id = val
                            if val:
                                tokens_to_check.append(val)
                except BinaryBlobError as exc:
                    logger.warning("Failed decoding SubSync 89 (STORE_RECEIPT): %s", exc)

            matched_tx: dict | None = None
            for cand in tokens_to_check:
                tok = extract_playtime_receipt_token(cand)
                if tok:
                    matched_tx = self.storage.verify_store_receipt(
                        tok, product_id=req_product_id, member_id=member_id
                    )
                    if matched_tx is not None:
                        break

            if matched_tx is not None:
                tx_id = int(matched_tx["id"])
                w.write_bool(False)  # conn_fail = False
                w.write_bool(True)  # server_ok = True
                w.write_u32(tx_id)  # non-zero receipt_id -> success=1 at 0xc3d0fc
                w.write_bool(True)  # valid
                w.write_bool(False)  # sandbox = False
                logger.info(
                    "StoreReceipt (89) VERIFIED member=%d tx_id=%d product=%s cost=%d PT",
                    member_id,
                    tx_id,
                    matched_tx["product_id"],
                    matched_tx["points_cost"],
                )
            else:
                logger.warning(
                    "StoreReceipt (89) REJECTED member=%d (no matching private-store receipt token)",
                    member_id,
                )
                w.write_bool(False)  # conn_fail = False
                w.write_bool(False)  # server_ok = False -> reject
            return w.to_bytes()

        # 7. Online check (25) & Member validation (69): boolean true (1)
        if sid in (SUBSYNC_ONLINE_CHECK, SUBSYNC_MEMBER_IS_VALID):
            w.write_bool(True)
            return w.to_bytes()

        # 8. In-game HTML message/news (64 / 0x40):
        # Legacy CC_WebBrowser HTML popup is disabled — announcements now pop natively
        # inside iOS (SFPPrivate.dylib) and Android (SFPPrivateClient) via /private/me & /private/heartbeat.
        if sid == SUBSYNC_IN_GAME_MESSAGE:
            return b""

        # 9a. GiftManager::FetchStoreGifts (10460): count=0 store gifts
        if sid == SUBSYNC_FETCH_STORE_GIFTS:
            w.write_u32(0)
            return w.to_bytes()

        # 9b. GiftManager::FetchAdHocGifts (10480 / 0x28f0):
        # Verified at 0xc87b52..0xc87c96 & 0x6c2cd8..0x6c1c9c (v5.26.1) + 0x1ff7f90..0x1ff8490 (v119):
        # Req:  <u32 filter_gift_type> (0 = general CloudcellGiftManager, 2 = Offerwall gifts)
        # Resp: <u32 count> + count * (u32 gift_id, u32 gift_type, str reward_spec, str title, str message)
        if sid == SUBSYNC_FETCH_ADHOC_GIFTS:
            req_gift_type = 0
            if sub.payload and len(sub.payload) >= 4:
                try:
                    req_gift_type = BinaryReader(sub.payload).read_u32()
                except BinaryBlobError:
                    req_gift_type = 0
            gifts = self.storage.fetch_and_mark_pending_gifts(
                member_id,
                gift_type=(req_gift_type if req_gift_type > 0 else None),
            )
            w.write_u32(len(gifts))
            for g in gifts:
                w.write_u32(int(g["id"]))
                w.write_u32(int(g["gift_type"]))
                w.write_string(str(g["reward_spec"]))
                w.write_string(str(g["title"]))
                w.write_string(str(g["message"]))
            if gifts:
                logger.info(
                    "FetchAdHocGifts (10480) member=%d req_type=%d -> delivered %d gift(s): %s",
                    member_id,
                    req_gift_type,
                    len(gifts),
                    [(g["id"], g["reward_spec"]) for g in gifts],
                )
            return w.to_bytes()

        # 9c. GiftManager::AckAdHocGifts (10481 / 0x28f1):
        # Verified at 0xc87eb6..0xc87f02:
        # <u32 count> + count * (u32 gift_id, str reward_spec, u32 accepted_bool)
        if sid == SUBSYNC_ACK_ADHOC_GIFTS:
            acked_ids: list[int] = []
            if sub.payload:
                try:
                    pr = BinaryReader(sub.payload)
                    count = pr.read_u32()
                    for _ in range(min(count, 256)):
                        gid = pr.read_u32()
                        _spec = pr.read_string()
                        accepted = pr.read_u32()
                        if accepted:
                            acked_ids.append(gid)
                except BinaryBlobError as exc:
                    logger.warning("Failed decoding AckAdHocGifts (10481) payload: %s", exc)
            if acked_ids:
                self.storage.acknowledge_adhoc_gifts(member_id, acked_ids)
                logger.info("AckAdHocGifts (10481) member=%d -> claimed %s", member_id, acked_ids)
            return b""

        # 9d. Cloud Save: SubSyncGetUploadUrl (10509 / 0x290d)
        # Verified at 0x607bd8 (req: str content_md5_b64, str x_amz_meta_db_b64)
        # & 0x607c40 (resp: str upload_url).
        # Version-isolated (`ios` for <= 2000 / v5.26.1, `v119` for > 2000) so newer saves
        # cannot accidentally overwrite or downgrade-corrupt legacy iOS towns.
        if sid == SUBSYNC_GET_UPLOAD_URL:
            slot_key = _cloud_save_slot_for_version(game_version)
            if request_base_url:
                base = request_base_url.rstrip("/")
            elif self.settings.routing_mode == "single_host":
                base = self.settings.public_base_url.rstrip("/")
            else:
                base = "http://cdn.skum.eamobile.com"
            upload_url = f"{base}/cloudsave/upload/{member_id}/{slot_key}"
            w.write_string(upload_url)
            logger.info("SubSyncGetUploadUrl (10509) member=%d ver=%d -> %s", member_id, game_version, upload_url)
            return w.to_bytes()

        # 9e. Cloud Save: SubSyncGetDownloadUrls (10508 / 0x290c)
        # Verified from ARM disassembly at 0x606814 (req: u32 has_target, [u32 target_id]),
        # 0x6068c4 (resp: u32 count, count * (str head_url, str get_url)),
        # 0x610f50 (SavegameHelper::OnGetDownloadUrls indexes vector[2].first unconditionally!),
        # 0x6116cc (loops legacy platforms 0..1 via vector[p].first), and
        # 0x611dd4 (GetDownloadUrlForPlatform returns vector[p].second for HTTP GET).
        #
        # Always return 4 platform slots (0..3) so vector[2] is always in bounds:
        #   - Slot 2 (unified cross-platform save): points to the target member's latest
        #     version-compatible save (or slot -> 404 when none exists yet).
        #   - Slots 0, 1, 3 (legacy platform fallbacks): point to non-existent legacy slots
        #     (404 -> valid=false, zero error popups and no duplicate entries).
        if sid == SUBSYNC_GET_DOWNLOAD_URLS:
            target_member_id = member_id
            invalid_target = False
            if len(sub.payload) >= 4:
                try:
                    pr = BinaryReader(sub.payload)
                    has_target = pr.read_u32()
                    if has_target:
                        if pr.remaining >= 4:
                            tid = pr.read_u32()
                            if 0 < tid < 0x7FFFFFFF:
                                target_member_id = tid
                            else:
                                invalid_target = True
                        else:
                            invalid_target = True
                except BinaryBlobError:
                    pass
            slot_key = _cloud_save_slot_for_version(game_version)
            if invalid_target:
                target_member_id = 0
                saves = []
                active_slot = slot_key
            else:
                saves = self.storage.list_cloud_saves(member_id=target_member_id, slot_key=slot_key)
                active_slot = str(saves[0]["slot_key"]) if saves else slot_key
                # Cross-version Party Boat neighbor visits (never used for own save to protect main town!)
                if not saves and target_member_id != member_id:
                    if game_version <= 2000:
                        v119_saves = self.storage.list_cloud_saves(member_id=target_member_id, slot_key="v119")
                        if v119_saves:
                            active_slot = "ios_compat"
                            saves = v119_saves
                    else:
                        ios_saves = self.storage.list_cloud_saves(member_id=target_member_id, slot_key="ios")
                        if ios_saves:
                            active_slot = "ios"
                            saves = ios_saves
            # A visit must not look like the owner fetching the town they just switched to
            if target_member_id != member_id and active_slot in ("ios", "v119"):
                active_slot += VISIT_SUFFIX
            if request_base_url:
                base = request_base_url.rstrip("/")
            elif self.settings.routing_mode == "single_host":
                base = self.settings.public_base_url.rstrip("/")
            else:
                base = "http://cdn.skum.eamobile.com"
            w.write_u32(4)
            for platform_idx in range(4):
                slot = active_slot if platform_idx == 2 else f"legacy_p{platform_idx}"
                url = f"{base}/cloudsave/download/{target_member_id}/{slot}"
                w.write_string(url)  # first: HEAD metadata check URL
                w.write_string(url)  # second: GET savegame download URL
            logger.info(
                "SubSyncGetDownloadUrls (10508) member=%d target=%d ver=%d -> slot=%s (has_save=%s)",
                member_id,
                target_member_id,
                game_version,
                active_slot,
                bool(saves),
            )
            return w.to_bytes()

        # 9f. Party Boat BulkRequest (10499 / 0x2903 — im::app::cloudcell::BulkRequest)
        # Verified at 0x4e21e0 (Serialize), 0x4e229c (Deserialize), 0x4e24bc (sub-blob reader):
        #   Req:  u32 count, count * (u32 item_len, bytes[item_len] starting with str class_name)
        #   Resp: u32 outer_err (0=OK), count * (u32 sub_err (0=OK), u32 sub_blob_len, bytes)
        if sid == SUBSYNC_BULK_REQUEST:
            sub_responses: list[bytes] = []
            handled_names: list[str] = []
            decode_ok = True
            if sub.payload and len(sub.payload) < 4:
                decode_ok = False
            elif sub.payload and len(sub.payload) >= 4:
                try:
                    pr = BinaryReader(sub.payload)
                    count = pr.read_u32()
                    if count > 64:
                        raise BinaryBlobError(f"BulkRequest count {count} > 64")
                    for _ in range(count):
                        if pr.remaining < 4:
                            raise BinaryBlobError("Truncated BulkRequest item length")
                        item_len = pr.read_u32()
                        item_bytes = pr.read_bytes(item_len)
                        ir = BinaryReader(item_bytes)
                        cls_name = ir.read_string() if ir.remaining >= 4 else ""
                        handled_names.append(cls_name or "?")
                        sub_w = BinaryWriter()

                        if cls_name == "SFP_UpdateLeaderboardStat_Class":
                            s1 = ir.read_u32() if ir.remaining >= 4 else 0
                            s2 = ir.read_u32() if ir.remaining >= 4 else 0
                            s3 = ir.read_u32() if ir.remaining >= 4 else 0
                            self.storage.upsert_leaderboard_stat(member_id, s1, s2, s3)
                        elif cls_name == "SFP_GetFriendsLeaderboard_Class":
                            offset = ir.read_u32() if ir.remaining >= 4 else 0
                            limit = ir.read_u32() if ir.remaining >= 4 else 100
                            rows = self.storage.list_leaderboard_stats(offset=offset, limit=limit)
                            sub_w.write_u32(len(rows))
                            for row in rows:
                                sub_w.write_u32(int(row["member_id"]) & 0xFFFFFFFF)
                                sub_w.write_u32(int(row["stat1"]) & 0xFFFFFFFF)
                                sub_w.write_u32(int(row["stat2"]) & 0xFFFFFFFF)
                                sub_w.write_u32(int(row["stat3"]) & 0xFFFFFFFF)
                        elif cls_name in (
                            "SFP_LookUpFriendsByGameCenterId_Class",
                            "SFP_LookUpFriendsByFacebookId_Class",
                            "SFP_LookUpFriendsByGooglePlusId_Class",
                            "SFP_LookUpFriendsByXboxLiveId_Class",
                        ):
                            n_ids = ir.read_u32()
                            if n_ids > 500:
                                raise BinaryBlobError(f"LookUpFriends n_ids {n_ids} > 500")
                            fids = [ir.read_string().strip() for _j in range(n_ids)]
                            parsed_aids: list[int] = []
                            for fid in fids:
                                suf = fid[6:] if fid.startswith("G:sfp_") else (fid[4:] if fid.startswith("sfp_") else "")
                                if suf.isascii() and suf.isdigit():
                                    aid = int(suf)
                                    if 0 < aid < (1 << 63):
                                        parsed_aids.append(aid)
                            aid_to_mid = self.storage.lookup_private_accounts_by_ids(parsed_aids)
                            for fid in fids:
                                suf = fid[6:] if fid.startswith("G:sfp_") else (fid[4:] if fid.startswith("sfp_") else "")
                                mid_raw = (
                                    aid_to_mid.get(int(suf), 0)
                                    if (suf.isascii() and suf.isdigit() and int(suf) < (1 << 63))
                                    else 0
                                )
                                mid_val = mid_raw if 0 < mid_raw < 0x7FFFFFFF else 0
                                sub_w.write_u32(mid_val)
                        else:
                            logger.warning("BulkRequest (10499) unknown sub-request class=%s", cls_name)

                        sub_responses.append(sub_w.to_bytes())
                    logger.info(
                        "BulkRequest (10499) member=%d handled=%s",
                        member_id,
                        ",".join(handled_names),
                    )
                except BinaryBlobError as exc:
                    logger.warning("Failed decoding BulkRequest (10499): %s", exc)
                    decode_ok = False

            if not decode_ok:
                w.write_u32(1)  # outer_err = 1 (error; avoid truncated partial responses with outer_err=0)
                return w.to_bytes()
            w.write_u32(0)  # outer_err = 0 (OK)
            for blob in sub_responses:
                w.write_u32(0)  # sub_err = 0 (OK)
                w.write_u32(len(blob))
                w.write_bytes(blob)
            return w.to_bytes()

        # 10. Telemetry upload (68): v40+ expects u32(1) ack to clear queued telemetry events
        if sid == SUBSYNC_TELEMETRY_68 and protocol_version >= 40:
            w.write_u32(1)
            return w.to_bytes()

        # 10b. Cloudcell member token (10641), legacy telemetry (68), client version report (80),
        #      event counters (10663), and post-purchase receipt log (10704)
        if sid in (
            SUBSYNC_CLOUDCELL_ID,
            SUBSYNC_TELEMETRY_68,
            SUBSYNC_CLIENT_VERSION_80,
            SUBSYNC_EVENT_COUNTERS,
            SUBSYNC_PURCHASE_LOG,
        ):
            return b""

        # 11. Game save list (47) and v119 string vector query (10769): empty list (count=0)
        if sid in (SUBSYNC_MEMBER_GAME_SAVE_LIST, SUBSYNC_10769):
            w.write_u32(0)
            return w.to_bytes()

        # Unhandled SubSync: log full hex for live capture analysis & return empty blob
        # (Cloudcell callbacks all check blob.GetDataSize() > 0 before unpacking)
        logger.warning(
            "Unhandled SubSync id=%d (%s) ver=%d flag=%d len=%d payload=%s",
            sid,
            sub.name,
            sub.version,
            sub.flag,
            len(sub.payload),
            sub.payload[:128].hex(),
        )
        return b""
