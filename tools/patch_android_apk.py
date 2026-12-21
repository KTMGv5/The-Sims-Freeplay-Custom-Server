#!/usr/bin/env python3
"""Custom Android APK patcher for The Sims FreePlay v119.0.286149 (Private Server).

Produces a standalone signed APK (`data/android/sfp-v119-private.apk`) with:
  1. Runtime URL rewriting across Cloudcell (`HttpThread`), IronMonkey (`HttpThread`),
     and EA Nimble (`NetworkConnection`) to point to the user's Private Server URL.
  2. In-game floating `SFP` HUD pill & Control Panel dialog (`Server IP Changer`,
     `Sign In / Register / Sign Out`, `Redeem Playtime Key`, `Add Party Boat Friend`).
  3. Full `GooglePlayWorker` replacement for Cloud Save + Party Boat friends without GMS.
  4. Cleartext HTTP & custom/user CA support in `network_security_config.xml` and trust managers.
  5. 4-byte / 16384-byte zipalign + APK Signature Scheme v1 & v2 signing (`tools/apk_signer.py`).
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from tools.build_android_client import MIN_API, build_boot_smali, build_client_dex
from tools.apk_signer import (
    ensure_signing_keypair,
    sign_apk_v1_v2,
    verify_apk_v2_signature,
)

_NETWORK_SECURITY_XML = """<?xml version="1.0" encoding="utf-8"?>
<network-security-config>
    <base-config cleartextTrafficPermitted="true">
        <trust-anchors>
            <certificates src="system" />
            <certificates src="user" />
        </trust-anchors>
    </base-config>
</network-security-config>
"""

_DEX_DIR_RE = re.compile(r"^smali(?:_classes(\d+))?$")


def _find_smali_file(stage_dir: Path, rel_path: str) -> Path:
    """Locate `rel_path` (e.g. `com/ea/ironmonkey/HttpThread.smali`) across `smali*` folders."""
    for d in sorted(stage_dir.iterdir()):
        if d.is_dir() and _DEX_DIR_RE.match(d.name):
            cand = d / rel_path
            if cand.is_file():
                return cand
    raise FileNotFoundError(f"Could not find {rel_path} in any smali* directory under {stage_dir}")


def _next_smali_classes_dir(stage_dir: Path) -> Path:
    max_idx = 1
    for d in stage_dir.iterdir():
        if not d.is_dir():
            continue
        m = _DEX_DIR_RE.match(d.name)
        if m:
            idx = int(m.group(1) or 1)
            if idx > max_idx:
                max_idx = idx
    return stage_dir / f"smali_classes{max_idx + 1}"


def _replace_smali_method(text: str, signature_prefix: str, replacement_block: str) -> str:
    """Replace an entire `.method <signature_prefix>... .end method` block cleanly."""
    lines = text.splitlines(keepends=True)
    out: list[str] = []
    i = 0
    replaced = 0
    while i < len(lines):
        if lines[i].lstrip().startswith(f".method {signature_prefix}"):
            while i < len(lines) and not lines[i].lstrip().startswith(".end method"):
                i += 1
            if i < len(lines):
                i += 1  # consume .end method
            out.append(replacement_block.rstrip("\n") + "\n")
            replaced += 1
            continue
        out.append(lines[i])
        i += 1
    if replaced != 1:
        raise RuntimeError(f"Expected 1 match for '.method {signature_prefix}', found {replaced}")
    return "".join(out)


def _patch_network_security(stage_dir: Path) -> None:
    cfg_path = stage_dir / "res" / "xml" / "network_security_config.xml"
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    cfg_path.write_text(_NETWORK_SECURITY_XML, encoding="utf-8")

    manifest_path = stage_dir / "AndroidManifest.xml"
    if manifest_path.is_file():
        manifest_txt = manifest_path.read_text(encoding="utf-8")
        app_match = re.search(r"<application\b[^>]*>", manifest_txt, flags=re.DOTALL)
        if app_match:
            app_tag = app_match.group(0)
            if "android:usesCleartextTraffic=" in app_tag:
                new_tag = re.sub(
                    r'android:usesCleartextTraffic="[^"]*"',
                    'android:usesCleartextTraffic="true"',
                    app_tag,
                )
            else:
                new_tag = app_tag.replace(
                    "<application",
                    '<application\n        android:usesCleartextTraffic="true"',
                    1,
                )
            if "android:networkSecurityConfig=" in new_tag:
                new_tag = re.sub(
                    r'android:networkSecurityConfig="[^"]*"',
                    'android:networkSecurityConfig="@xml/network_security_config"',
                    new_tag,
                )
            else:
                new_tag = new_tag.replace(
                    "<application",
                    '<application\n        android:networkSecurityConfig="@xml/network_security_config"',
                    1,
                )
            if new_tag != app_tag:
                manifest_txt = manifest_txt.replace(app_tag, new_tag, 1)
        if "android.permission.ACCESS_LOCAL_NETWORK" not in manifest_txt:
            manifest_txt = manifest_txt.replace(
                "<application",
                '<uses-permission\n        android:name="android.permission.ACCESS_LOCAL_NETWORK" />\n    <application',
                1,
            )
        manifest_path.write_text(manifest_txt, encoding="utf-8")

    # Neutralize Java X509TrustManager pin/time checks in both Cloudcell and IronMonkey
    for rel in (
        "com/firemonkeys/cloudcellapi/CloudcellTrustManager.smali",
        "com/ea/ironmonkey/BasicTrustManager.smali",
    ):
        p = _find_smali_file(stage_dir, rel)
        txt = p.read_text(encoding="utf-8")
        stub = (
            ".method public checkServerTrusted([Ljava/security/cert/X509Certificate;Ljava/lang/String;)V\n"
            "    .locals 0\n\n"
            "    return-void\n"
            ".end method"
        )
        txt = _replace_smali_method(
            txt,
            "public checkServerTrusted([Ljava/security/cert/X509Certificate;Ljava/lang/String;)V",
            stub,
        )
        p.write_text(txt, encoding="utf-8")


def _patch_http_stacks(stage_dir: Path) -> None:
    # 1. Cloudcell HttpThread (game Cloudcell/DataPush/CloudSave)
    cc_http = _find_smali_file(stage_dir, "com/firemonkeys/cloudcellapi/HttpThread.smali")
    txt = cc_http.read_text(encoding="utf-8")
    target = "iget-object v7, p0, Lcom/firemonkeys/cloudcellapi/HttpThread;->m_url:Ljava/lang/String;"
    if target not in txt:
        raise RuntimeError("Missing m_url load in cloudcellapi/HttpThread.smali")
    txt = txt.replace(
        target,
        target
        + "\n\n    invoke-static {v7}, Lcom/sfp/privateclient/SFPPrivateClient;->rewriteUrl(Ljava/lang/String;)Ljava/lang/String;"
        + "\n\n    move-result-object v7",
        1,
    )
    cc_http.write_text(txt, encoding="utf-8")

    # 2. IronMonkey HttpThread
    im_http = _find_smali_file(stage_dir, "com/ea/ironmonkey/HttpThread.smali")
    txt = im_http.read_text(encoding="utf-8")
    target = "iget-object v7, p0, Lcom/ea/ironmonkey/HttpThread;->m_URL:Ljava/lang/String;"
    if target not in txt:
        raise RuntimeError("Missing m_URL load in ironmonkey/HttpThread.smali")
    txt = txt.replace(
        target,
        target
        + "\n\n    invoke-static {v7}, Lcom/sfp/privateclient/SFPPrivateClient;->rewriteUrl(Ljava/lang/String;)Ljava/lang/String;"
        + "\n\n    move-result-object v7",
        1,
    )
    im_http.write_text(txt, encoding="utf-8")

    # 3. EA Nimble NetworkConnection (Synergy catalog/director/tracking)
    nimble_conn = _find_smali_file(stage_dir, "com/ea/nimble/NetworkConnection.smali")
    txt = nimble_conn.read_text(encoding="utf-8")
    target = "    invoke-virtual {v1}, Ljava/net/URL;->openConnection()Ljava/net/URLConnection;"
    if target not in txt:
        raise RuntimeError("Missing openConnection in nimble/NetworkConnection.smali")
    txt = txt.replace(
        target,
        "    invoke-static {v1}, Lcom/sfp/privateclient/SFPPrivateClient;->rewriteURLObj(Ljava/net/URL;)Ljava/net/URL;\n\n    move-result-object v1\n\n"
        + target,
        1,
    )
    nimble_conn.write_text(txt, encoding="utf-8")

    # 4. Sims FreePlay DownloadService (DataPush manifests, .bin packs, patches, Architect Homes)
    download_svc = _find_smali_file(stage_dir, "com/ea/games/simsfreeplay/DownloadService.smali")
    txt = download_svc.read_text(encoding="utf-8")
    dl_target = "    iput-object p2, v0, Lcom/ea/games/simsfreeplay/DownloadService$e;->c:Ljava/lang/String;"
    if txt.count(dl_target) != 1:
        raise RuntimeError(
            f"Expected single DownloadService enqueue URL assignment, found {txt.count(dl_target)}"
        )
    txt = txt.replace(
        dl_target,
        "    invoke-static {p2}, Lcom/sfp/privateclient/SFPPrivateClient;->rewriteUrl(Ljava/lang/String;)Ljava/lang/String;\n\n    move-result-object p2\n\n"
        + dl_target,
        1,
    )
    download_svc.write_text(txt, encoding="utf-8")


def _patch_google_play_worker(stage_dir: Path) -> None:
    gpw = _find_smali_file(stage_dir, "com/firemonkeys/cloudcellapi/GooglePlayWorker.smali")
    txt = gpw.read_text(encoding="utf-8")

    replacements = [
        (
            "private InitializeClient(Ljava/lang/String;Z)V",
            ".method private InitializeClient(Ljava/lang/String;Z)V\n"
            "    .locals 1\n\n"
            "    const/4 v0, 0x1\n"
            "    sput-boolean v0, Lcom/firemonkeys/cloudcellapi/GooglePlayWorker;->m_bIsInitialPhaseComplete:Z\n"
            "    return-void\n"
            ".end method",
        ),
        (
            "private static Connect()V",
            ".method private static Connect()V\n"
            "    .locals 1\n\n"
            "    const/4 v0, 0x1\n"
            "    sput-boolean v0, Lcom/firemonkeys/cloudcellapi/GooglePlayWorker;->m_bIsInitialPhaseComplete:Z\n"
            "    return-void\n"
            ".end method",
        ),
        (
            "public static onStart()V",
            ".method public static onStart()V\n"
            "    .locals 1\n\n"
            "    const/4 v0, 0x1\n"
            "    sput-boolean v0, Lcom/firemonkeys/cloudcellapi/GooglePlayWorker;->m_bAlreadyStarted:Z\n"
            "    sput-boolean v0, Lcom/firemonkeys/cloudcellapi/GooglePlayWorker;->m_bIsInitialPhaseComplete:Z\n"
            "    return-void\n"
            ".end method",
        ),
        (
            "public GetGooglePlayId()Ljava/lang/String;",
            ".method public GetGooglePlayId()Ljava/lang/String;\n"
            "    .locals 1\n\n"
            "    invoke-static {}, Lcom/sfp/privateclient/SFPPrivateClient;->getPlayerId()Ljava/lang/String;\n"
            "    move-result-object v0\n"
            "    return-object v0\n"
            ".end method",
        ),
        (
            "public GetGooglePlayName()Ljava/lang/String;",
            ".method public GetGooglePlayName()Ljava/lang/String;\n"
            "    .locals 1\n\n"
            "    invoke-static {}, Lcom/sfp/privateclient/SFPPrivateClient;->getDisplayName()Ljava/lang/String;\n"
            "    move-result-object v0\n"
            "    return-object v0\n"
            ".end method",
        ),
        (
            "public GetLoginInProgress()Z",
            ".method public GetLoginInProgress()Z\n"
            "    .locals 1\n\n"
            "    const/4 v0, 0x0\n"
            "    return v0\n"
            ".end method",
        ),
        (
            "public GetSessionChanged()Z",
            ".method public GetSessionChanged()Z\n"
            "    .locals 1\n\n"
            "    invoke-static {}, Lcom/sfp/privateclient/SFPPrivateClient;->consumeSessionChanged()Z\n"
            "    move-result v0\n"
            "    return v0\n"
            ".end method",
        ),
        (
            "public GetSessionValid()Z",
            ".method public GetSessionValid()Z\n"
            "    .locals 1\n\n"
            "    invoke-static {}, Lcom/sfp/privateclient/SFPPrivateClient;->isLoggedIn()Z\n"
            "    move-result v0\n"
            "    return v0\n"
            ".end method",
        ),
        (
            "public IsInitialPhaseComplete()Z",
            ".method public IsInitialPhaseComplete()Z\n"
            "    .locals 1\n\n"
            "    const/4 v0, 0x1\n"
            "    return v0\n"
            ".end method",
        ),
        (
            "public IsNativeAppInstalled()Z",
            ".method public IsNativeAppInstalled()Z\n"
            "    .locals 1\n\n"
            "    const/4 v0, 0x1\n"
            "    return v0\n"
            ".end method",
        ),
        (
            "public Login(JZ)V",
            ".method public Login(JZ)V\n"
            "    .locals 0\n\n"
            "    invoke-static {p0, p1, p2, p3}, Lcom/sfp/privateclient/SFPPrivateClient;->handleLogin(Lcom/firemonkeys/cloudcellapi/GooglePlayWorker;JZ)V\n"
            "    return-void\n"
            ".end method",
        ),
        (
            "public LoadFriendVector(J)V",
            ".method public LoadFriendVector(J)V\n"
            "    .locals 0\n\n"
            "    invoke-static {p0, p1, p2}, Lcom/sfp/privateclient/SFPPrivateClient;->handleLoadFriends(Lcom/firemonkeys/cloudcellapi/GooglePlayWorker;J)V\n"
            "    return-void\n"
            ".end method",
        ),
        (
            "public LoadFriendVectorConnected(J)V",
            ".method public LoadFriendVectorConnected(J)V\n"
            "    .locals 0\n\n"
            "    invoke-static {p0, p1, p2}, Lcom/sfp/privateclient/SFPPrivateClient;->handleLoadFriends(Lcom/firemonkeys/cloudcellapi/GooglePlayWorker;J)V\n"
            "    return-void\n"
            ".end method",
        ),
        (
            "public LoadProfile(Ljava/lang/String;J)V",
            ".method public LoadProfile(Ljava/lang/String;J)V\n"
            "    .locals 0\n\n"
            "    invoke-static {p0, p1, p2, p3}, Lcom/sfp/privateclient/SFPPrivateClient;->handleLoadProfile(Lcom/firemonkeys/cloudcellapi/GooglePlayWorker;Ljava/lang/String;J)V\n"
            "    return-void\n"
            ".end method",
        ),
        (
            "public Logout(J)V",
            ".method public Logout(J)V\n"
            "    .locals 0\n\n"
            "    invoke-static {p0, p1, p2}, Lcom/sfp/privateclient/SFPPrivateClient;->handleLogout(Lcom/firemonkeys/cloudcellapi/GooglePlayWorker;J)V\n"
            "    return-void\n"
            ".end method",
        ),
    ]
    for sig, body in replacements:
        txt = _replace_smali_method(txt, sig, body)

    # Append public bridge helpers so SFPPrivateClient can trigger private native callbacks cleanly
    txt = txt.rstrip() + (
        "\n\n.method public sfpInvokeLoadFriendVector(Z[Ljava/lang/String;[Ljava/lang/String;J)V\n"
        "    .locals 0\n\n"
        "    invoke-direct/range {p0 .. p5}, Lcom/firemonkeys/cloudcellapi/GooglePlayWorker;->LoadFriendVectorCallback(Z[Ljava/lang/String;[Ljava/lang/String;J)V\n"
        "    return-void\n"
        ".end method\n\n"
        ".method public sfpInvokeLogout(J)V\n"
        "    .locals 0\n\n"
        "    invoke-direct {p0, p1, p2}, Lcom/firemonkeys/cloudcellapi/GooglePlayWorker;->LogoutCallback(J)V\n"
        "    return-void\n"
        ".end method\n"
    )
    gpw.write_text(txt, encoding="utf-8")


def _patch_android_account_manager(stage_dir: Path) -> None:
    """Bridge Cloudcell AndroidAccountManager login checks to SFPPrivateClient."""
    aam = _find_smali_file(stage_dir, "com/firemonkeys/cloudcellapi/AndroidAccountManager.smali")
    txt = aam.read_text(encoding="utf-8")

    replacements = [
        (
            "public IsLoggedIn()Z",
            ".method public IsLoggedIn()Z\n"
            "    .locals 1\n\n"
            "    invoke-static {}, Lcom/sfp/privateclient/SFPPrivateClient;->isLoggedIn()Z\n"
            "    move-result v0\n"
            "    return v0\n"
            ".end method",
        ),
        (
            "public Login()V",
            ".method public Login()V\n"
            "    .locals 5\n\n"
            "    move-object v0, p0\n"
            "    iget-wide v1, p0, Lcom/firemonkeys/cloudcellapi/AndroidAccountManager;->m_loginCompleteCallback:J\n"
            "    iget-wide v3, p0, Lcom/firemonkeys/cloudcellapi/AndroidAccountManager;->m_userObject:J\n"
            "    invoke-static/range {v0 .. v4}, Lcom/sfp/privateclient/SFPPrivateClient;->handleAndroidAccountLogin(Lcom/firemonkeys/cloudcellapi/AndroidAccountManager;JJ)V\n"
            "    return-void\n"
            ".end method",
        ),
    ]
    for sig, body in replacements:
        txt = _replace_smali_method(txt, sig, body)

    txt = txt.rstrip() + (
        "\n\n.method public sfpInvokeLoginComplete(ZJJ)V\n"
        "    .locals 0\n\n"
        "    invoke-static {p1, p2, p3, p4, p5}, Lcom/firemonkeys/cloudcellapi/AndroidAccountManager;->e(ZJJ)V\n"
        "    return-void\n"
        ".end method\n"
    )
    aam.write_text(txt, encoding="utf-8")


def _patch_facebook_worker(stage_dir: Path) -> None:
    """Bridge Cloudcell FacebookWorker social/cloud-save flows to SFPPrivateClient."""
    fbw = _find_smali_file(stage_dir, "com/firemonkeys/cloudcellapi/FacebookWorker.smali")
    txt = fbw.read_text(encoding="utf-8")

    replacements = [
        (
            "public Constructor(Ljava/lang/String;)V",
            ".method public Constructor(Ljava/lang/String;)V\n"
            "    .locals 0\n\n"
            "    return-void\n"
            ".end method",
        ),
        (
            "public GetAccessToken()Ljava/lang/String;",
            ".method public GetAccessToken()Ljava/lang/String;\n"
            "    .locals 1\n\n"
            "    invoke-static {}, Lcom/sfp/privateclient/SFPPrivateClient;->getAuthToken()Ljava/lang/String;\n"
            "    move-result-object v0\n"
            "    return-object v0\n"
            ".end method",
        ),
        (
            "public GetSessionValid()Z",
            ".method public GetSessionValid()Z\n"
            "    .locals 1\n\n"
            "    invoke-static {}, Lcom/sfp/privateclient/SFPPrivateClient;->isLoggedIn()Z\n"
            "    move-result v0\n"
            "    return v0\n"
            ".end method",
        ),
        (
            "public IsNativeAppInstalled()Z",
            ".method public IsNativeAppInstalled()Z\n"
            "    .locals 1\n\n"
            "    const/4 v0, 0x1\n"
            "    return v0\n"
            ".end method",
        ),
        (
            "public Login([Ljava/lang/String;ZJJ)V",
            ".method public Login([Ljava/lang/String;ZJJ)V\n"
            "    .locals 6\n\n"
            "    move-object v0, p0\n"
            "    move v1, p2\n"
            "    move-wide v2, p3\n"
            "    move-wide v4, p5\n"
            "    invoke-static/range {v0 .. v5}, Lcom/sfp/privateclient/SFPPrivateClient;->handleFacebookLogin(Lcom/firemonkeys/cloudcellapi/FacebookWorker;ZJJ)V\n"
            "    return-void\n"
            ".end method",
        ),
        (
            "public RefreshLogin(JJ)V",
            ".method public RefreshLogin(JJ)V\n"
            "    .locals 5\n\n"
            "    move-object v0, p0\n"
            "    move-wide v1, p1\n"
            "    move-wide v3, p3\n"
            "    invoke-static/range {v0 .. v4}, Lcom/sfp/privateclient/SFPPrivateClient;->handleFacebookRefresh(Lcom/firemonkeys/cloudcellapi/FacebookWorker;JJ)V\n"
            "    return-void\n"
            ".end method",
        ),
        (
            "public Logout(JJ)V",
            ".method public Logout(JJ)V\n"
            "    .locals 5\n\n"
            "    move-object v0, p0\n"
            "    move-wide v1, p1\n"
            "    move-wide v3, p3\n"
            "    invoke-static/range {v0 .. v4}, Lcom/sfp/privateclient/SFPPrivateClient;->handleFacebookLogout(Lcom/firemonkeys/cloudcellapi/FacebookWorker;JJ)V\n"
            "    return-void\n"
            ".end method",
        ),
        (
            "public LoadFriendVector(JJ)V",
            ".method public LoadFriendVector(JJ)V\n"
            "    .locals 5\n\n"
            "    move-object v0, p0\n"
            "    move-wide v1, p1\n"
            "    move-wide v3, p3\n"
            "    invoke-static/range {v0 .. v4}, Lcom/sfp/privateclient/SFPPrivateClient;->handleFacebookLoadFriends(Lcom/firemonkeys/cloudcellapi/FacebookWorker;JJ)V\n"
            "    return-void\n"
            ".end method",
        ),
        (
            "public PermissionCheck([Ljava/lang/String;JJ)V",
            ".method public PermissionCheck([Ljava/lang/String;JJ)V\n"
            "    .locals 5\n\n"
            "    move-object v0, p0\n"
            "    move-wide v1, p2\n"
            "    move-wide v3, p4\n"
            "    invoke-static/range {v0 .. v4}, Lcom/sfp/privateclient/SFPPrivateClient;->handleFacebookPermissionCheck(Lcom/firemonkeys/cloudcellapi/FacebookWorker;JJ)V\n"
            "    return-void\n"
            ".end method",
        ),
        (
            "public PermissionGrant([Ljava/lang/String;JJ)V",
            ".method public PermissionGrant([Ljava/lang/String;JJ)V\n"
            "    .locals 5\n\n"
            "    move-object v0, p0\n"
            "    move-wide v1, p2\n"
            "    move-wide v3, p4\n"
            "    invoke-static/range {v0 .. v4}, Lcom/sfp/privateclient/SFPPrivateClient;->handleFacebookPermissionGrant(Lcom/firemonkeys/cloudcellapi/FacebookWorker;JJ)V\n"
            "    return-void\n"
            ".end method",
        ),
        (
            "public LoadAvatarUrl(JJLjava/lang/String;Z)V",
            ".method public LoadAvatarUrl(JJLjava/lang/String;Z)V\n"
            "    .locals 5\n\n"
            "    move-object v0, p0\n"
            "    move-wide v1, p1\n"
            "    move-wide v3, p3\n"
            "    invoke-static/range {v0 .. v4}, Lcom/sfp/privateclient/SFPPrivateClient;->handleFacebookLoadAvatarUrl(Lcom/firemonkeys/cloudcellapi/FacebookWorker;JJ)V\n"
            "    return-void\n"
            ".end method",
        ),
    ]
    for sig, body in replacements:
        txt = _replace_smali_method(txt, sig, body)

    txt = txt.rstrip() + (
        "\n\n.method public sfpInvokeLogin(Ljava/lang/String;Ljava/lang/String;Ljava/lang/String;Ljava/lang/String;Ljava/lang/String;JJ)V\n"
        "    .locals 0\n\n"
        "    invoke-direct/range {p0 .. p9}, Lcom/firemonkeys/cloudcellapi/FacebookWorker;->LoginCallback(Ljava/lang/String;Ljava/lang/String;Ljava/lang/String;Ljava/lang/String;Ljava/lang/String;JJ)V\n"
        "    return-void\n"
        ".end method\n\n"
        ".method public sfpInvokeLoadFriendVector(Z[Ljava/lang/String;[Ljava/lang/String;JJ)V\n"
        "    .locals 0\n\n"
        "    invoke-direct/range {p0 .. p7}, Lcom/firemonkeys/cloudcellapi/FacebookWorker;->LoadFriendVectorCallback(Z[Ljava/lang/String;[Ljava/lang/String;JJ)V\n"
        "    return-void\n"
        ".end method\n\n"
        ".method public sfpInvokeLogout(JJ)V\n"
        "    .locals 0\n\n"
        "    invoke-direct/range {p0 .. p4}, Lcom/firemonkeys/cloudcellapi/FacebookWorker;->LogoutCallback(JJ)V\n"
        "    return-void\n"
        ".end method\n\n"
        ".method public sfpInvokeRefreshLogin(ZJJ)V\n"
        "    .locals 0\n\n"
        "    invoke-direct/range {p0 .. p5}, Lcom/firemonkeys/cloudcellapi/FacebookWorker;->RefreshLoginCallback(ZJJ)V\n"
        "    return-void\n"
        ".end method\n\n"
        ".method public sfpInvokePermissionCheck(ZJJ)V\n"
        "    .locals 0\n\n"
        "    invoke-direct/range {p0 .. p5}, Lcom/firemonkeys/cloudcellapi/FacebookWorker;->PermissionCheckCallback(ZJJ)V\n"
        "    return-void\n"
        ".end method\n\n"
        ".method public sfpInvokePermissionGrant(ZJJ)V\n"
        "    .locals 0\n\n"
        "    invoke-direct/range {p0 .. p5}, Lcom/firemonkeys/cloudcellapi/FacebookWorker;->PermissionGrantCallback(ZJJ)V\n"
        "    return-void\n"
        ".end method\n\n"
        ".method public sfpInvokeLoadAvatarUrl(ZLjava/lang/String;JJ)V\n"
        "    .locals 0\n\n"
        "    invoke-direct/range {p0 .. p6}, Lcom/firemonkeys/cloudcellapi/FacebookWorker;->LoadAvatarUrlCallback(ZLjava/lang/String;JJ)V\n"
        "    return-void\n"
        ".end method\n"
    )
    fbw.write_text(txt, encoding="utf-8")


def _patch_game_activity(stage_dir: Path) -> None:
    ga = _find_smali_file(stage_dir, "com/ea/games/simsfreeplay/GameActivity.smali")
    txt = ga.read_text(encoding="utf-8")

    create_anchor = "    invoke-super {p0, p1}, Lcom/ea/ironmonkey/GameActivity;->onCreate(Landroid/os/Bundle;)V"
    if create_anchor not in txt:
        raise RuntimeError("Missing onCreate invoke-super in GameActivity.smali")
    txt = txt.replace(
        create_anchor,
        create_anchor
        + "\n\n    invoke-static {p0}, Lcom/sfp/privateclient/SFPPrivateClient;->onActivityCreate(Landroid/app/Activity;)V",
        1,
    )

    resume_anchor = "    invoke-super {p0}, Lcom/ea/ironmonkey/GameActivity;->onResume()V"
    if resume_anchor not in txt:
        raise RuntimeError("Missing onResume invoke-super in GameActivity.smali")
    txt = txt.replace(
        resume_anchor,
        resume_anchor
        + "\n\n    invoke-static {p0}, Lcom/sfp/privateclient/SFPPrivateClient;->onActivityResume(Landroid/app/Activity;)V",
        1,
    )

    pause_anchor = "    invoke-super {p0}, Lcom/ea/ironmonkey/GameActivity;->onPause()V"
    if pause_anchor not in txt:
        raise RuntimeError("Missing onPause invoke-super in GameActivity.smali")
    txt = txt.replace(
        pause_anchor,
        pause_anchor
        + "\n\n    invoke-static {p0}, Lcom/sfp/privateclient/SFPPrivateClient;->onActivityPause(Landroid/app/Activity;)V",
        1,
    )
    ga.write_text(txt, encoding="utf-8")


_AD_PROVIDER_PREFIXES = (
    "com.facebook.ads.",
    "com.applovin.",
    "io.bidmachine.",
    "com.google.android.gms.ads.",
    "com.vungle.",
    "com.ironsource.",
    "com.mbridge.",
    "com.unity3d.ads.",
    "com.chartboost.",
    "com.inmobi.",
    "com.fyber.",
    "com.bytedance.sdk.openadsdk.",
)


def _disable_manifest_ad_providers(stage_dir: Path) -> None:
    manifest_path = stage_dir / "AndroidManifest.xml"
    if not manifest_path.is_file():
        return
    txt = manifest_path.read_text(encoding="utf-8")

    def _patch_provider(match: re.Match[str]) -> str:
        tag = match.group(0)
        name_m = re.search(r'android:name="([^"]+)"', tag)
        if not name_m or not name_m.group(1).startswith(_AD_PROVIDER_PREFIXES):
            return tag
        if "android:enabled=" in tag:
            return re.sub(r'android:enabled="[^"]*"', 'android:enabled="false"', tag)
        return tag.replace("<provider", '<provider\n            android:enabled="false"', 1)

    updated = re.sub(
        r"<provider\b[^>]*>",
        _patch_provider,
        txt,
    )
    if updated != txt:
        manifest_path.write_text(updated, encoding="utf-8")


def _patch_disable_ads(stage_dir: Path) -> None:
    """Stub GluAds & EAAnzu ad mediation so rewarded/interstitial/native ads never load or appear."""
    bridge_path = _find_smali_file(stage_dir, "csdk/gluads/GluAdsNativeBridge.smali")
    bridge_txt = _replace_smali_method(
        bridge_path.read_text(encoding="utf-8"),
        "public createGluAds(Ljava/lang/String;Ljava/util/Map;)Lcsdk/gluads/IAdvertising;",
        ".method public createGluAds(Ljava/lang/String;Ljava/util/Map;)Lcsdk/gluads/IAdvertising;\n"
        "    .registers 4\n\n"
        "    new-instance v0, Lcsdk/gluads/impl/DummyAdvertising;\n"
        "    invoke-direct {v0}, Lcsdk/gluads/impl/DummyAdvertising;-><init>()V\n"
        "    iput-object v0, p0, Lcsdk/gluads/GluAdsNativeBridge;->mAdvertising:Lcsdk/gluads/IAdvertising;\n"
        "    return-object v0\n"
        ".end method",
    )
    bridge_path.write_text(bridge_txt, encoding="utf-8")

    factory_path = _find_smali_file(stage_dir, "csdk/gluads/GluAdsFactory.smali")
    factory_txt = _replace_smali_method(
        factory_path.read_text(encoding="utf-8"),
        "public createAdvertising(Ljava/util/concurrent/Callable;Ljava/lang/String;Ljava/util/Map;)Lcsdk/gluads/IAdvertising;",
        ".method public createAdvertising(Ljava/util/concurrent/Callable;Ljava/lang/String;Ljava/util/Map;)Lcsdk/gluads/IAdvertising;\n"
        "    .registers 5\n\n"
        "    new-instance v0, Lcsdk/gluads/impl/DummyAdvertising;\n"
        "    invoke-direct {v0}, Lcsdk/gluads/impl/DummyAdvertising;-><init>()V\n"
        "    return-object v0\n"
        ".end method",
    )
    factory_path.write_text(factory_txt, encoding="utf-8")

    anzu_path = _find_smali_file(stage_dir, "csdk/gluads/EAAnzu.smali")
    anzu_txt = anzu_path.read_text(encoding="utf-8")
    anzu_txt = _replace_smali_method(
        anzu_txt,
        "public static createNativeAdManager(Ljava/util/concurrent/Callable;Ljava/util/Map;Z)Lcsdk/gluads/IAdvertising;",
        ".method public static createNativeAdManager(Ljava/util/concurrent/Callable;Ljava/util/Map;Z)Lcsdk/gluads/IAdvertising;\n"
        "    .registers 4\n\n"
        "    new-instance v0, Lcsdk/gluads/impl/DummyAdvertising;\n"
        "    invoke-direct {v0}, Lcsdk/gluads/impl/DummyAdvertising;-><init>()V\n"
        "    return-object v0\n"
        ".end method",
    )
    anzu_txt = _replace_smali_method(
        anzu_txt,
        "public static createAnzu(Ljava/util/concurrent/Callable;Ljava/util/Map;Lcsdk/gluads/CustomSettings;ZLcsdk/gluads/PrivacyStatus;Lcsdk/gluads/impl/AdvertisingImpl;)Ljava/util/concurrent/Future;",
        ".method public static createAnzu(Ljava/util/concurrent/Callable;Ljava/util/Map;Lcsdk/gluads/CustomSettings;ZLcsdk/gluads/PrivacyStatus;Lcsdk/gluads/impl/AdvertisingImpl;)Ljava/util/concurrent/Future;\n"
        "    .registers 7\n\n"
        "    invoke-static {}, Lcsdk/gluads/GluAdsFactory;->disabledFuture()Ljava/util/concurrent/Future;\n"
        "    move-result-object v0\n"
        "    return-object v0\n"
        ".end method",
    )
    anzu_txt = _replace_smali_method(
        anzu_txt,
        "public static destroyAnzu()V",
        ".method public static destroyAnzu()V\n"
        "    .registers 0\n\n"
        "    return-void\n"
        ".end method",
    )
    anzu_path.write_text(anzu_txt, encoding="utf-8")
    _disable_manifest_ad_providers(stage_dir)


def _patch_google_play_mtx(stage_dir: Path) -> None:
    """Redirect Nimble GooglePlay MTX catalog pricing and purchases to SFPPlaytimeStore."""
    gp = _find_smali_file(stage_dir, "com/ea/nimble/mtx/googleplay/GooglePlay.smali")
    txt = gp.read_text(encoding="utf-8")

    replacements = [
        (
            "public refreshAvailableCatalogItems()V",
            ".method public refreshAvailableCatalogItems()V\n"
            "    .locals 0\n\n"
            "    invoke-virtual {p0}, Lcom/ea/nimble/mtx/googleplay/GooglePlay;->networkCallGetAvailableItems()V\n"
            "    return-void\n"
            ".end method",
        ),
        (
            "private getGooglePlayPricingForPendingCatalogItems(Ljava/util/List;Lcom/ea/nimble/mtx/googleplay/GooglePlay$CatalogItemCallback;)V",
            ".method private getGooglePlayPricingForPendingCatalogItems(Ljava/util/List;Lcom/ea/nimble/mtx/googleplay/GooglePlay$CatalogItemCallback;)V\n"
            "    .locals 0\n\n"
            "    invoke-static {p1, p2}, Lcom/ea/nimble/mtx/googleplay/SFPPlaytimeStore;->priceCatalogItems(Ljava/util/List;Lcom/ea/nimble/mtx/googleplay/GooglePlay$CatalogItemCallback;)V\n"
            "    return-void\n"
            ".end method",
        ),
        (
            "public purchaseItem(Ljava/lang/String;Lcom/ea/nimble/mtx/INimbleMTX$PurchaseTransactionCallback;Ljava/lang/String;)Lcom/ea/nimble/Error;",
            ".method public purchaseItem(Ljava/lang/String;Lcom/ea/nimble/mtx/INimbleMTX$PurchaseTransactionCallback;Ljava/lang/String;)Lcom/ea/nimble/Error;\n"
            "    .locals 1\n\n"
            "    invoke-static {p0, p1, p2, p3}, Lcom/ea/nimble/mtx/googleplay/SFPPlaytimeStore;->purchaseItem(Lcom/ea/nimble/mtx/googleplay/GooglePlay;Ljava/lang/String;Lcom/ea/nimble/mtx/INimbleMTX$PurchaseTransactionCallback;Ljava/lang/String;)Lcom/ea/nimble/Error;\n"
            "    move-result-object v0\n"
            "    return-object v0\n"
            ".end method",
        ),
        (
            "public itemGranted(Ljava/lang/String;Lcom/ea/nimble/mtx/NimbleCatalogItem$ItemType;Lcom/ea/nimble/mtx/INimbleMTX$ItemGrantedCallback;)Lcom/ea/nimble/Error;",
            ".method public itemGranted(Ljava/lang/String;Lcom/ea/nimble/mtx/NimbleCatalogItem$ItemType;Lcom/ea/nimble/mtx/INimbleMTX$ItemGrantedCallback;)Lcom/ea/nimble/Error;\n"
            "    .locals 1\n\n"
            "    invoke-static {p0, p1, p2, p3}, Lcom/ea/nimble/mtx/googleplay/SFPPlaytimeStore;->itemGranted(Lcom/ea/nimble/mtx/googleplay/GooglePlay;Ljava/lang/String;Lcom/ea/nimble/mtx/NimbleCatalogItem$ItemType;Lcom/ea/nimble/mtx/INimbleMTX$ItemGrantedCallback;)Lcom/ea/nimble/Error;\n"
            "    move-result-object v0\n"
            "    return-object v0\n"
            ".end method",
        ),
        (
            "public finalizeTransaction(Ljava/lang/String;Lcom/ea/nimble/mtx/INimbleMTX$FinalizeTransactionCallback;)Lcom/ea/nimble/Error;",
            ".method public finalizeTransaction(Ljava/lang/String;Lcom/ea/nimble/mtx/INimbleMTX$FinalizeTransactionCallback;)Lcom/ea/nimble/Error;\n"
            "    .locals 1\n\n"
            "    invoke-static {p0, p1, p2}, Lcom/ea/nimble/mtx/googleplay/SFPPlaytimeStore;->finalizeTransaction(Lcom/ea/nimble/mtx/googleplay/GooglePlay;Ljava/lang/String;Lcom/ea/nimble/mtx/INimbleMTX$FinalizeTransactionCallback;)Lcom/ea/nimble/Error;\n"
            "    move-result-object v0\n"
            "    return-object v0\n"
            ".end method",
        ),
        (
            "public restorePurchasedTransactions()V",
            ".method public restorePurchasedTransactions()V\n"
            "    .locals 1\n\n"
            "    new-instance v0, Ljava/util/ArrayList;\n"
            "    invoke-direct {v0}, Ljava/util/ArrayList;-><init>()V\n"
            "    invoke-direct {p0, v0}, Lcom/ea/nimble/mtx/googleplay/GooglePlay;->onRestoreComplete(Ljava/util/List;)V\n"
            "    return-void\n"
            ".end method",
        ),
    ]
    for sig, body in replacements:
        txt = _replace_smali_method(txt, sig, body)
    gp.write_text(txt, encoding="utf-8")


def _inject_boot_and_client(stage_dir: Path, server_url: str) -> tuple[Path, dict]:
    """Boot loader into the APK's code; the SFP client as assets/sfp/client.dex.

    The client is not compiled into the APK: com.sfp.boot.SFPComponentFactory (the app's
    AppComponentFactory) loads either this bundled copy or a newer one downloaded from the
    server, so client updates need no reinstall (tools/build_android_client.py).
    """
    boot_dir = _next_smali_classes_dir(stage_dir)
    build_boot_smali(boot_dir)
    info = build_client_dex(stage_dir / "assets" / "sfp" / "client.dex", server_url=server_url)
    _use_sfp_component_factory(stage_dir)
    _raise_min_sdk(stage_dir, MIN_API)
    return boot_dir, info


_FACTORY_ATTR_RE = re.compile(r'android:appComponentFactory="[^"]*"')


def _use_sfp_component_factory(stage_dir: Path) -> None:
    manifest_path = stage_dir / "AndroidManifest.xml"
    txt = manifest_path.read_text(encoding="utf-8")
    m = re.search(r"<application\b[^>]*>", txt, re.S)
    if m is None:
        raise RuntimeError("No <application> tag in AndroidManifest.xml")
    tag = m.group(0)
    if "androidx.core.app.CoreComponentFactory" not in tag and _FACTORY_ATTR_RE.search(tag):
        # SFPComponentFactory extends CoreComponentFactory; any other factory would be lost
        raise RuntimeError(f"Unexpected appComponentFactory in manifest: {_FACTORY_ATTR_RE.search(tag).group(0)}")
    new_attr = 'android:appComponentFactory="com.sfp.boot.SFPComponentFactory"'
    new_tag = _FACTORY_ATTR_RE.sub(new_attr, tag) if _FACTORY_ATTR_RE.search(tag) else tag.replace(
        "<application", f"<application {new_attr}", 1
    )
    manifest_path.write_text(txt.replace(tag, new_tag, 1), encoding="utf-8")


def _raise_min_sdk(stage_dir: Path, min_api: int) -> None:
    """AppComponentFactory.instantiateClassLoader needs API 28; refuse to install below it."""
    def _bump(m: re.Match[str]) -> str:
        return m.group(1) + str(max(int(m.group(2)), min_api)) + m.group(3)

    yml = stage_dir / "apktool.yml"
    if yml.is_file():
        txt = yml.read_text(encoding="utf-8")
        yml.write_text(re.sub(r"(minSdkVersion:\s*['\"]?)(\d+)(['\"]?)", _bump, txt), encoding="utf-8")
    js = stage_dir / "apktool.json"
    if js.is_file():
        meta = json.loads(js.read_text(encoding="utf-8"))
        sdk = meta.get("sdkInfo") or {}
        if "minSdkVersion" in sdk:
            sdk["minSdkVersion"] = str(max(int(sdk["minSdkVersion"]), min_api))
            js.write_text(json.dumps(meta, indent=2), encoding="utf-8")
    manifest_path = stage_dir / "AndroidManifest.xml"
    txt = manifest_path.read_text(encoding="utf-8")
    manifest_path.write_text(re.sub(r'(android:minSdkVersion=")(\d+)(")', _bump, txt), encoding="utf-8")


def _ensure_apktool_yml(stage_dir: Path) -> None:
    """Synthesize `apktool.yml` from `apktool.json` when decompiled by Apktool M / APKEditor."""
    yml_path = stage_dir / "apktool.yml"
    json_path = stage_dir / "apktool.json"
    if yml_path.is_file() or not json_path.is_file():
        return

    meta = json.loads(json_path.read_text(encoding="utf-8"))
    pkg_info = meta.get("PackageInfo") or {}
    ver_info = meta.get("VersionInfo") or {}
    fw_info = meta.get("UsesFramework") or {"ids": [1]}
    sdk_info = meta.get("sdkInfo") or {}

    def _yaml_scalar(val: object) -> str:
        if val is None:
            return "null"
        if isinstance(val, bool):
            return "true" if val else "false"
        s = str(val)
        return json.dumps(s)

    lines = [
        "!!brut.androlib.meta.MetaInfo",
        f"apkFileName: {_yaml_scalar(meta.get('apkFileName', 'app.apk'))}",
        f"compressionType: {_yaml_scalar(bool(meta.get('compressionType', False)))}",
        "doNotCompress:",
    ]
    for item in meta.get("doNotCompress") or []:
        lines.append(f"- {_yaml_scalar(item)}")
    lines.append(f"isFrameworkApk: {_yaml_scalar(bool(meta.get('isFrameworkApk', False)))}")
    lines.append("packageInfo:")
    lines.append(f"  forcedPackageId: {_yaml_scalar(pkg_info.get('forcedPackageId', '127'))}")
    lines.append(f"  renameManifestPackage: {_yaml_scalar(pkg_info.get('renameManifestPackage'))}")
    if sdk_info:
        lines.append("sdkInfo:")
        for k, v in sdk_info.items():
            lines.append(f"  {k}: {_yaml_scalar(v)}")
    lines.append(f"sharedLibrary: {_yaml_scalar(bool(meta.get('sharedLibrary', False)))}")
    lines.append(f"sparseResources: {_yaml_scalar(bool(meta.get('sparseResources', False)))}")
    unknown = meta.get("unknownFiles") or {}
    if unknown:
        lines.append("unknownFiles:")
        for k, v in unknown.items():
            lines.append(f"  {_yaml_scalar(k)}: {_yaml_scalar(v)}")
    lines.append("usesFramework:")
    lines.append("  ids:")
    for fid in fw_info.get("ids") or [1]:
        lines.append(f"  - {int(fid)}")
    if fw_info.get("tag") is not None:
        lines.append(f"  tag: {_yaml_scalar(fw_info.get('tag'))}")
    lines.append(f"version: {_yaml_scalar(meta.get('version', '2.7.0'))}")
    lines.append("versionInfo:")
    lines.append(f"  versionCode: {_yaml_scalar(ver_info.get('versionCode', '1'))}")
    lines.append(f"  versionName: {_yaml_scalar(ver_info.get('versionName', '1.0'))}")
    yml_path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _sanitize_apktool_m_artifacts(stage_dir: Path) -> None:
    """Clean Apktool-M `.dex*` markers and rename `$`-prefixed drawable resources for aapt2."""
    for d in stage_dir.iterdir():
        if d.is_dir() and _DEX_DIR_RE.match(d.name):
            for marker in d.glob(".dex*"):
                if marker.is_file():
                    marker.unlink()

    res_dir = stage_dir / "res"
    if not res_dir.is_dir():
        return

    renames: list[tuple[str, str]] = []
    for p in sorted(res_dir.rglob("$*")):
        if not p.is_file():
            continue
        old_stem = p.stem
        new_stem = "sfp_d_" + old_stem.lstrip("$")
        target = p.with_name(new_stem + p.suffix)
        p.rename(target)
        renames.append((old_stem, new_stem))

    if not renames:
        return

    # Replace longest names first to avoid partial prefix collisions.
    renames.sort(key=lambda pair: len(pair[0]), reverse=True)
    for xml_path in res_dir.rglob("*.xml"):
        txt = xml_path.read_text(encoding="utf-8", errors="replace")
        updated = txt
        for old_stem, new_stem in renames:
            updated = updated.replace(f"/{old_stem}", f"/{new_stem}")
            updated = updated.replace(f'"{old_stem}"', f'"{new_stem}"')
        if updated != txt:
            xml_path.write_text(updated, encoding="utf-8")


def patch_android_source(
    *,
    source_dir: Path,
    output_apk: Path,
    server_url: str,
    certs_dir: Path,
) -> Path:
    """Copy decompiled `source_dir`, apply all SFP Private Server hooks, build, and sign v1+v2."""
    with tempfile.TemporaryDirectory(prefix="sfp_apk_patch_") as tmp:
        tmp_path = Path(tmp)
        stage_dir = tmp_path / "stage"
        shutil.copytree(source_dir, stage_dir, symlinks=False)
        _ensure_apktool_yml(stage_dir)
        _sanitize_apktool_m_artifacts(stage_dir)

        boot_dir, client_info = _inject_boot_and_client(stage_dir, server_url)
        print(
            f"[1/5] Boot loader in {boot_dir.name}; client build {client_info['build_label']} "
            f"bundled as assets/sfp/client.dex (default server={server_url})"
        )

        _patch_network_security(stage_dir)
        print("[2/5] Patched network_security_config.xml + Java TrustManagers")

        _patch_http_stacks(stage_dir)
        print("[3/5] Hooked Cloudcell, IronMonkey, and Nimble HTTP URL routers")

        _patch_google_play_worker(stage_dir)
        _patch_android_account_manager(stage_dir)
        _patch_facebook_worker(stage_dir)
        _patch_google_play_mtx(stage_dir)
        _patch_game_activity(stage_dir)
        _patch_disable_ads(stage_dir)
        print("[4/5] Bridged GooglePlayWorker, AndroidAccountManager, FacebookWorker, GooglePlay MTX, GameActivity HUD & Ad Blocker")

        unsigned_apk = tmp_path / "unsigned.apk"
        proc = subprocess.run(
            ["apktool", "b", "--use-aapt2", str(stage_dir), "-o", str(unsigned_apk)],
            capture_output=True,
            text=True,
        )
        if proc.returncode != 0:
            proc2 = subprocess.run(
                ["apktool", "b", str(stage_dir), "-o", str(unsigned_apk)],
                capture_output=True,
                text=True,
            )
            if proc2.returncode != 0:
                raise RuntimeError(
                    f"apktool b --use-aapt2 failed (code {proc.returncode}):\n{proc.stderr}\n"
                    f"apktool b failed (code {proc2.returncode}):\n{proc2.stderr}"
                )

        key, cert = ensure_signing_keypair(certs_dir)
        sign_apk_v1_v2(unsigned_apk, output_apk, key, cert)
        # The server hands out the same client build, so a fresh install doesn't download it again
        served = output_apk.parent / "sfp-client.dex"
        shutil.copyfile(stage_dir / "assets" / "sfp" / "client.dex", served)
        served.with_suffix(".json").write_text(json.dumps(client_info, indent=2) + "\n", encoding="utf-8")
        if not verify_apk_v2_signature(output_apk):
            raise RuntimeError("APK v2 signature self-verification failed")
        print(
            f"[5/5] Zipaligned & signed APK (v1 + v2): {output_apk} "
            f"({output_apk.stat().st_size / (1024 * 1024):.1f} MiB)"
        )
    return output_apk


def main() -> int:
    parser = argparse.ArgumentParser(description="Patch Sims FreePlay Android APK for SFP Private Server.")
    src_group = parser.add_mutually_exclusive_group(required=True)
    src_group.add_argument("--source-dir", type=Path, help="Existing apktool-decompiled APK directory")
    src_group.add_argument("--input-apk", type=Path, help="Input APK to decompile with apktool d")
    parser.add_argument(
        "--output-apk",
        type=Path,
        default=_REPO_ROOT / "data" / "android" / "sfp-v119-private.apk",
        help="Output signed APK path (default: data/android/sfp-v119-private.apk)",
    )
    parser.add_argument(
        "--server-url",
        default="http://fp.idobyte.com",
        help="Default Private Server URL baked into the APK (editable live in-app via HUD pill; "
        "default: the public community server)",
    )
    parser.add_argument(
        "--certs-dir",
        type=Path,
        default=_REPO_ROOT / "certs",
        help="Directory holding android_signing.key / android_signing.crt",
    )
    args = parser.parse_args()

    if args.input_apk is not None:
        with tempfile.TemporaryDirectory(prefix="sfp_apk_dec_") as tmp:
            dec_dir = Path(tmp) / "decoded"
            subprocess.run(
                ["apktool", "d", "-f", str(args.input_apk), "-o", str(dec_dir)],
                check=True,
            )
            patch_android_source(
                source_dir=dec_dir,
                output_apk=args.output_apk,
                server_url=args.server_url,
                certs_dir=args.certs_dir,
            )
    else:
        patch_android_source(
            source_dir=args.source_dir,
            output_apk=args.output_apk,
            server_url=args.server_url,
            certs_dir=args.certs_dir,
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
