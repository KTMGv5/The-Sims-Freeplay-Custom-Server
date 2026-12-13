"""Tests for automatic tweak crash report submission and admin management routes."""

from __future__ import annotations

from pathlib import Path
import time

from fastapi.testclient import TestClient

from sfp_server.app import create_app
from sfp_server.config import ServerSettings


def _make_cfg(tmp_path: Path) -> ServerSettings:
    return ServerSettings(
        data_dir=tmp_path / "data",
        assets_dir=tmp_path / "assets",
        certs_dir=tmp_path / "certs",
    )


def test_crash_report_upload_dedup_auth_and_limits(tmp_path: Path) -> None:
    cfg = _make_cfg(tmp_path)
    with TestClient(create_app(cfg)) as client:
        assert cfg.crashes_dir.is_dir()

        # Empty report rejected
        empty_resp = client.post("/private/crash-report", json={"consent": True, "report": "   \n  "})
        assert empty_resp.status_code == 400

        # Anonymous pre-login crash report succeeds
        sample_report = (
            "SFPPrivate Crash Report\n"
            "Tweak: 1.2.8\n"
            "Exception-Type: SIGBUS (sig=10)\n"
            "#0 0x0008d1e4 SIMS3_UNIVERSAL + 0x0008d1e4\n"
        )
        r1 = client.post(
            "/private/crash-report",
            json={"consent": True, 
                "source": "signal",
                "filename": "crash_1234_sig10.txt",
                "device_model": "iPad3,4",
                "ios_version": "8.4.1",
                "tweak_version": "1.2.8",
                "app_version": "5.26.1",
                "signal": "SIGBUS (sig=10)",
                "crashed_at": "1796417000",
                "report": sample_report,
            },
        )
        assert r1.status_code == 200
        d1 = r1.json()
        assert d1["ok"] is True
        assert d1["duplicate"] is False
        crash_id = d1["id"]
        saved_path = cfg.crashes_dir / crash_id
        assert saved_path.is_file()
        saved_text = saved_path.read_text(encoding="utf-8")
        assert "Device: iPad3,4" in saved_text
        assert "User: anonymous" in saved_text
        assert "--- REPORT ---" in saved_text
        assert "SIMS3_UNIVERSAL + 0x0008d1e4" in saved_text

        # Duplicate report does not create a second file
        r_dup = client.post(
            "/private/crash-report",
            json={"consent": True, "device_model": "iPad3,4", "report": sample_report},
        )
        assert r_dup.status_code == 200
        assert r_dup.json() == {"ok": True, "duplicate": True, "id": crash_id}
        assert len(list(cfg.crashes_dir.glob("*.txt"))) == 1

        # Authenticated crash report attaches account username & member_id
        reg = client.post("/private/register", json={"username": "crasher1", "password": "pw1234"}).json()
        tok = reg["account"]["auth_token"]
        mid = reg["account"]["member_id"]

        r_auth = client.post(
            "/private/crash-report",
            headers={"Authorization": f"Bearer {tok}"},
            json={"consent": True, 
                "source": "exception",
                "device_model": "iPhone2,1",
                "ios_version": "6.1.6",
                "report": "Exception-Type: NSException (NSRangeException)\n",
            },
        )
        assert r_auth.status_code == 200
        d_auth = r_auth.json()
        assert d_auth["ok"] is True
        assert d_auth["duplicate"] is False
        auth_text = (cfg.crashes_dir / d_auth["id"]).read_text(encoding="utf-8")
        assert "User: crasher1" in auth_text
        assert f"Member-ID: {mid}" in auth_text

        # Oversized report (> 1 MiB) is truncated safely and saved
        big_report = "X" * 1_100_000
        r_big = client.post(
            "/private/crash-report",
            json={"consent": True, "source": "apple_ips", "device_model": "iPad3,4", "report": big_report},
        )
        assert r_big.status_code == 200
        d_big = r_big.json()
        assert d_big["ok"] is True
        big_saved = (cfg.crashes_dir / d_big["id"]).read_text(encoding="utf-8")
        assert big_saved.endswith("[truncated]\n\n")
        assert "X" * 100 in big_saved


def test_admin_crashes_list_get_download_and_delete(tmp_path: Path) -> None:
    cfg = _make_cfg(tmp_path)
    with TestClient(create_app(cfg)) as client:
        r1 = client.post(
            "/private/crash-report",
            json={"consent": True, "device_model": "iPhone2,1", "report": "First crash\nLine 2\n"},
        ).json()
        time.sleep(0.02)
        r2 = client.post(
            "/private/crash-report",
            json={"consent": True, "device_model": "iPad3,4", "report": "Second crash\nLine 2\n"},
        ).json()

        listed = client.get("/admin/crashes").json()
        ids = [c["id"] for c in listed["crashes"]]
        assert ids == [r2["id"], r1["id"]]
        assert "Second crash" in client.get(f"/admin/crashes/{r2['id']}").text

        dl = client.get(f"/admin/crashes/{r1['id']}", params={"download": 1})
        assert dl.status_code == 200
        assert f'filename="{r1["id"]}"' in dl.headers.get("content-disposition", "")
        assert "First crash" in dl.text

        # Invalid & missing IDs
        assert client.get("/admin/crashes/..%2Fsecret.txt").status_code in (400, 404)
        assert client.get("/admin/crashes/bad$name.txt").status_code == 400
        assert client.get("/admin/crashes/nonexistent_crash.txt").status_code == 404

        # Delete
        del_resp = client.delete(f"/admin/crashes/{r1['id']}")
        assert del_resp.status_code == 200
        assert del_resp.json() == {"deleted": True, "id": r1["id"]}
        assert not (cfg.crashes_dir / r1["id"]).exists()
        assert client.get(f"/admin/crashes/{r1['id']}").status_code == 404
