"""Android client: login hash, runtime-loaded client dex served by the server, opt-in crash reports."""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from sfp_server.app import create_app
from sfp_server.config import ServerSettings
from sfp_server.storage import login_prehash

REPO = Path(__file__).resolve().parent.parent
CLIENT = REPO / "android-tweak" / "smali" / "com" / "sfp" / "privateclient"


def _cfg(tmp_path: Path) -> ServerSettings:
    return ServerSettings(
        data_dir=tmp_path / "data",
        assets_dir=tmp_path / "assets",
        certs_dir=tmp_path / "certs",
        routing_mode="multi_domain",
    )


@pytest.mark.skipif(shutil.which("javac") is None or shutil.which("java") is None, reason="needs a JDK")
def test_java_login_hash_matches_the_server(tmp_path: Path) -> None:
    src = REPO / "android-tweak" / "java" / "com" / "sfp" / "privateclient" / "SFPLoginHash.java"
    main = tmp_path / "Main.java"
    main.write_text(
        "public class Main { public static void main(String[] a) {"
        " for (int i = 0; i + 1 < a.length; i += 2)"
        " System.out.println(com.sfp.privateclient.SFPLoginHash.prehash(a[i], a[i + 1])); } }"
    )
    subprocess.run(["javac", "-d", str(tmp_path), str(src), str(main)], check=True)
    cases = [("Ty", "hunter2"), ("  MixedCase ", "pässwörd ✓"), ("bob", "")]
    out = subprocess.run(
        ["java", "-cp", str(tmp_path), "Main"] + [x for c in cases for x in c],
        check=True, capture_output=True, text=True,
    ).stdout.split()
    assert out == [login_prehash(u, p) for u, p in cases]


def test_login_sends_only_the_hash() -> None:
    smali = (CLIENT / "SFPPrivateClient$4.smali").read_text()
    assert '"password_prehash"' in smali and 'SFPLoginHash;->prehash' in smali
    assert 'const-string v3, "password"\n' not in smali


def test_token_goes_in_the_header_not_the_url() -> None:
    # URLs end up in the server's access log
    for f in (REPO / "android-tweak").rglob("*"):
        if f.suffix in (".smali", ".java"):
            txt = f.read_text(encoding="utf-8")
            assert "?token=" not in txt and "&token=" not in txt, f.name
    client = (CLIENT / "SFPPrivateClient.smali").read_text()
    http = client[client.index(".method public static httpJson("):]
    http = http[: http.index(".end method")]
    assert '"Authorization"' in http and '"Bearer "' in http


def test_client_requests_check_the_public_servers_certificate() -> None:
    client = (CLIENT / "SFPPrivateClient.smali").read_text()
    http = client[client.index(".method public static httpJson("):]
    http = http[: http.index(".end method")]
    assert http.index("->secureBase") < http.index("->openConnection") < http.index("->strictTls") < http.index('"Authorization"')
    tls = client[client.index(".method public static installTrustAllSsl("):]
    assert tls.index("->captureTlsDefaults") < tls.index("->setDefaultHostnameVerifier")
    for f in ("SFPUpdater.java", "SFPClientBridge.java"):
        src = (REPO / "android-tweak/java/com/sfp/privateclient" / f).read_text()
        assert src.count("strictTls(c)") == src.count(".openConnection()")


def test_crash_reports_need_consent() -> None:
    up = (CLIENT / "SFPCrashReporter$1.smali").read_text()
    gate = up.index("SFPDiagnostics;->isEnabled")
    assert gate < up.index('"/private/crash-report"')
    assert '"consent"' in up
    client = (CLIENT / "SFPPrivateClient.smali").read_text()
    assert "SFPDiagnostics;->maybeAsk" in client
    panel = (REPO / "android-tweak/java/com/sfp/privateclient/SFPPanel.java").read_text()
    assert "SFPDiagnostics.addPanelSection" in panel and "SFPPanel;->show" in client
    assert "SFPUpdater;->onResume" in client


def test_server_serves_the_android_client(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    with TestClient(create_app(cfg)) as client:
        assert client.get("/private/android/client").json()["ok"] is False
        assert client.get("/private/android/client.dex").status_code == 404

        dex = cfg.data_dir / "android" / "sfp-client.dex"
        dex.parent.mkdir(parents=True, exist_ok=True)
        dex.write_bytes(b"dex\n035\x00" + b"x" * 100)
        dex.with_suffix(".json").write_text(json.dumps({"build": 1797540000, "build_label": "20261217-2100"}))
        info = client.get("/private/android/client").json()
        assert info == {
            "ok": True,
            "build": 1797540000,
            "build_label": "20261217-2100",
            "sha256": hashlib.sha256(dex.read_bytes()).hexdigest(),
            "size": dex.stat().st_size,
            "url": "/private/android/client.dex",
        }
        got = client.get(info["url"])
        assert got.status_code == 200 and got.content == dex.read_bytes()

        # A rebuilt dex is picked up without a restart
        dex.write_bytes(b"dex\n035\x00" + b"y" * 120)
        assert client.get("/private/android/client").json()["size"] == dex.stat().st_size


def test_patcher_swaps_the_component_factory_and_min_sdk(tmp_path: Path) -> None:
    from tools.patch_android_apk import _raise_min_sdk, _use_sfp_component_factory

    (tmp_path / "AndroidManifest.xml").write_text(
        '<manifest><application android:name="com.ea.games.simsfreeplay.SimsFreeApplication" '
        'android:appComponentFactory="androidx.core.app.CoreComponentFactory"></application></manifest>'
    )
    (tmp_path / "apktool.yml").write_text("sdkInfo:\n  minSdkVersion: '24'\n  targetSdkVersion: '37'\n")
    _use_sfp_component_factory(tmp_path)
    _raise_min_sdk(tmp_path, 28)
    man = (tmp_path / "AndroidManifest.xml").read_text()
    assert 'android:appComponentFactory="com.sfp.boot.SFPComponentFactory"' in man
    assert "CoreComponentFactory" not in man
    yml = (tmp_path / "apktool.yml").read_text()
    assert "minSdkVersion: '28'" in yml and "targetSdkVersion: '37'" in yml


def _sdk_ready() -> bool:
    try:
        from tools.build_android_client import _android_jar, _d8

        _android_jar(), _d8()
    except Exception:
        return False
    return all(shutil.which(t) for t in ("javac", "smali", "baksmali"))


@pytest.mark.skipif(not _sdk_ready(), reason="needs javac, smali, baksmali and an Android SDK with d8")
def test_client_dex_and_boot_build(tmp_path: Path) -> None:
    from tools.build_android_client import build_boot_smali, build_client_dex

    info = build_client_dex(tmp_path / "client.dex", server_url="http://fp.idobyte.com", build=1797540000)
    data = (tmp_path / "client.dex").read_bytes()
    assert data.startswith(b"dex\n") and info["sha256"] == hashlib.sha256(data).hexdigest()
    assert info["build_label"] == "20261217-2040"
    for cls in (b"Lcom/sfp/privateclient/SFPPrivateClient;", b"Lcom/sfp/privateclient/SFPUpdater;",
                b"Lcom/sfp/privateclient/SFPLoginHash;", b"Lcom/ea/nimble/mtx/googleplay/SFPPlaytimeStore;"):
        assert cls in data
    assert b"Lcom/sfp/boot/SFPBootState;" in data  # referenced, not defined: it ships in base.apk
    assert b"http://fp.idobyte.com" in data and b"http://127.0.0.1:80" not in data

    boot = build_boot_smali(tmp_path / "boot")
    names = {p.name for p in boot.rglob("*.smali")}
    assert {"SFPComponentFactory.smali", "SFPBootState.smali"} <= names
    assert not any("CoreComponentFactory" in n for n in names)  # the stub stays out of the APK
