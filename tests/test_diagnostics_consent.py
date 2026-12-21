"""Opt-in diagnostics: consent gate, opt-out deletion, 30-day retention, and the Core client."""

from __future__ import annotations

import os
import re
import time
from pathlib import Path

from fastapi.testclient import TestClient

from sfp_server.app import create_app
from sfp_server.config import ServerSettings
from sfp_server.private.diagnostics import delete_reports_for_user, prune_old_reports

REPO = Path(__file__).resolve().parent.parent


def _cfg(tmp_path: Path) -> ServerSettings:
    return ServerSettings(
        data_dir=tmp_path / "data",
        assets_dir=tmp_path / "assets",
        certs_dir=tmp_path / "certs",
        routing_mode="multi_domain",
    )


def _files(d: Path) -> list[Path]:
    return sorted(p for p in d.iterdir() if p.is_file()) if d.is_dir() else []


def test_reports_without_consent_are_discarded(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    with TestClient(create_app(cfg)) as client:
        r = client.post("/private/crash-report", json={"device_model": "iPad2,4", "report": "SIGSEGV"}).json()
        assert r == {"ok": True, "duplicate": False, "discarded": "no_consent"}
        r = client.post("/private/perf-log", json={"trigger": "periodic", "frames": {"count": 100}}).json()
        assert r == {"ok": True, "discarded": "no_consent"}
        assert _files(cfg.crashes_dir) == [] and _files(cfg.perf_logs_dir) == []
        # With consent they are stored
        assert client.post(
            "/private/crash-report", json={"consent": True, "device_model": "iPad2,4", "report": "SIGSEGV"}
        ).json()["ok"]
        assert len(_files(cfg.crashes_dir)) == 1


def test_opting_out_deletes_only_that_players_reports(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    app = create_app(cfg)
    with TestClient(app) as client:
        toks = {}
        for u in ("Gina", "Hal"):
            toks[u] = client.post("/private/register", json={"username": u, "password": "pass1234"}).json()["account"][
                "auth_token"
            ]
        for u, tok in toks.items():
            h = {"Authorization": f"Bearer {tok}"}
            client.post("/private/crash-report", headers=h, json={"consent": True, "report": f"crash from {u}"})
            client.post(
                "/private/perf-log",
                headers=h,
                json={"consent": True, "trigger": "periodic", "device_model": "iPad2,4", "frames": {"count": 50}},
            )
        assert len(_files(cfg.crashes_dir)) == 2 and len(_files(cfg.perf_logs_dir)) == 4

        assert client.post("/private/diagnostics/consent", json={"enabled": False}).status_code == 401
        r = client.post(
            "/private/diagnostics/consent",
            headers={"Authorization": f"Bearer {toks['Gina']}"},
            json={"enabled": False, "tweak_version": "2.6.5"},
        ).json()
        assert r == {"ok": True, "enabled": False, "deleted": {"crash_reports": 1, "perf_logs": 1}}
        left = [p.read_text() for p in _files(cfg.crashes_dir)]
        assert len(left) == 1 and "User: Hal" in left[0]
        assert len(_files(cfg.perf_logs_dir)) == 2

        r = client.post(
            "/private/diagnostics/consent",
            headers={"Authorization": f"Bearer {toks['Hal']}"},
            json={"enabled": True, "tweak_version": "2.6.5"},
        ).json()
        assert r["ok"] and r["enabled"] is True and r["deleted"] == {"crash_reports": 0, "perf_logs": 0}
        acct_id = client.get("/private/me", headers={"Authorization": f"Bearer {toks['Hal']}"}).json()["account"][
            "account_id"
        ]
        stored = app.state.storage.get_kv(f"diagnostics_consent:{acct_id}")
        assert stored and '"enabled": true' in stored and '"tweak_version": "2.6.5"' in stored


def test_reports_older_than_30_days_are_pruned(tmp_path: Path) -> None:
    crashes, perf = tmp_path / "crashes", tmp_path / "perf"
    crashes.mkdir()
    perf.mkdir()
    old = time.time() - 31 * 86400
    for p in (crashes / "a.txt", perf / "b.json", perf / "b.txt"):
        p.write_text("x")
        os.utime(p, (old, old))
    (crashes / "new.txt").write_text("x")
    assert prune_old_reports(crashes, perf, days=30) == 3
    assert [p.name for p in _files(crashes)] == ["new.txt"] and _files(perf) == []
    # Anonymous reports are never matched by an opt-out
    assert delete_reports_for_user(crashes, perf, "anonymous") == {"crash_reports": 0, "perf_logs": 0}


def test_core_diagnostics_are_opt_in() -> None:
    core = (REPO / "tweak" / "SFPPrivateCore.m").read_text(encoding="utf-8")
    # Off until the player chooses: boolForKey of a missing key is NO
    assert "return [[NSUserDefaults standardUserDefaults] boolForKey:kSFPPrefDiagnosticsConsent];" in core
    assert "if (![self diagnosticsEnabled]) return; // reports stay on the device" in core
    assert '[NSNumber numberWithBool:YES], @"consent",' in core
    assert '[payload setObject:[NSNumber numberWithBool:YES] forKey:@"consent"];' in core
    assert "SFPProfilerSetEnabled(on, (SFPProfHookFn)SFPResolveMSHookFunction());" in core
    assert '@"/private/diagnostics/consent"' in core
    assert '@"Help fix crashes and lag?"' in core and 'up to 30 days' in core
    assert "[_diagSwitch addTarget:self action:@selector(onDiagSwitch:)" in core
    assert '#import "SFPProfiler.h"' in core


def test_legacy_crash_reports_are_opt_in() -> None:
    src = (REPO / "tweak" / "legacy" / "SFPPrivateLegacy.m").read_text(encoding="utf-8")
    assert '@"sfp_diagnostics_consent"' in src  # same setting as the iOS 8+ tweak
    assert "return [[NSUserDefaults standardUserDefaults] boolForKey:kSFPPrefDiagnosticsConsent];" in src
    assert "if (sSFPCrashUploadInFlight || sSFPCrashUploadDone || ![self diagnosticsEnabled]) return;" in src
    assert "if ([self diagnosticsEnabled]) [self uploadPendingCrashReports];" in src
    assert '[NSNumber numberWithBool:YES], @"consent",' in src
    assert '@"/private/diagnostics/consent"' in src and "up to 30 days" in src
    assert "case SFPRowDiag:" in src


def test_profiler_avoids_unexported_libc_calls() -> None:
    """The armv7 libSystem stub in this SDK lacks memcpy/memset/strncmp: linking fails if used."""
    src = (REPO / "tweak" / "SFPProfiler.h").read_text(encoding="utf-8")
    code = re.sub(r"/\*.*?\*/", "", src, flags=re.S)
    code = re.sub(r"//[^\n]*", "", code)
    for fn in ("memcpy(", "memset(", "strncmp(", "strncpy("):
        assert fn not in code, fn
    assert "static NSDictionary *SFPProfilerTakeWindow(BOOL force)" in src
    assert "#define SFP_PROF_SAMPLE_US  10000" in src
