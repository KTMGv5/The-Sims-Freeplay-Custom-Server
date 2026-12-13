"""Tests for the Always-On iOS Performance Profiler, lag analyzer, routes, and Admin UI."""

from __future__ import annotations

import pathlib

from fastapi.testclient import TestClient

from sfp_server.app import create_app
from sfp_server.config import ServerSettings
from sfp_server.perf_analyzer import analyze_perf_log, format_perf_report_text

_REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent


def test_analyze_perf_log_classifications() -> None:
    smooth = analyze_perf_log({
        "frames": {"count": 1200, "avg_fps": 30.0, "p95_ms": 34.0, "max_ms": 40.0, "avg_work_ms": 10.0, "avg_present_ms": 12.0, "hitches_100ms": 0},
        "gl": {"avg_draw_calls": 180, "peak_tex_uploads_per_frame": 2, "tex_upload_kb_per_sec": 64},
        "memory": {"ram_mb": 190, "phys_mem_mb": 1024, "host_free_mb": 220, "memory_warnings": 0},
        "cpu": {"main_thread_cpu_pct": 35.0, "threads": []},
        "config": {"fps_60": False, "render_scale_downscaled": False, "turbo_mode": False, "vram_saver": False},
        "stalls": [],
    })
    assert smooth["severity"] == "smooth"
    assert smooth["primary_bottleneck"] == "SMOOTH"

    gpu = analyze_perf_log({
        "frames": {"count": 600, "avg_fps": 17.5, "p95_ms": 88.0, "max_ms": 120.0, "avg_work_ms": 11.0, "avg_present_ms": 46.0, "hitches_100ms": 6},
        "gl": {"avg_draw_calls": 220, "peak_tex_uploads_per_frame": 3, "tex_upload_kb_per_sec": 128},
        "memory": {"ram_mb": 210, "phys_mem_mb": 1024, "host_free_mb": 180, "memory_warnings": 0},
        "cpu": {"main_thread_cpu_pct": 40.0, "threads": []},
        "config": {"fps_60": True, "render_scale_downscaled": False, "turbo_mode": False, "vram_saver": False},
        "stalls": [],
    })
    assert gpu["severity"] == "heavy_lag"
    assert gpu["primary_bottleneck"] == "GPU_FILL_RATE"
    assert any("Render Scale" in r for r in gpu["recommendations"])

    cpu_dom = analyze_perf_log({
        "frames": {"count": 400, "avg_fps": 22.0, "p95_ms": 58.0, "max_ms": 95.0, "avg_work_ms": 34.0, "avg_present_ms": 9.0, "hitches_100ms": 1},
        "gl": {"avg_draw_calls": 200, "peak_tex_uploads_per_frame": 1, "tex_upload_kb_per_sec": 10},
        "memory": {"ram_mb": 180, "phys_mem_mb": 1024, "host_free_mb": 150, "memory_warnings": 0},
        "cpu": {"main_thread_cpu_pct": 88.0, "threads": []},
        "config": {"fps_60": True},
        "stalls": [],
    })
    assert cpu_dom["primary_bottleneck"] == "CPU_MAIN_THREAD"

    tex = analyze_perf_log({
        "frames": {"count": 400, "avg_fps": 28.0, "p95_ms": 46.0, "max_ms": 140.0, "avg_work_ms": 14.0, "avg_present_ms": 10.0, "hitches_100ms": 2},
        "gl": {"avg_draw_calls": 180, "peak_tex_uploads_per_frame": 28, "tex_upload_kb_per_sec": 4500.0},
        "memory": {"ram_mb": 220, "phys_mem_mb": 1024, "host_free_mb": 140, "memory_warnings": 0},
        "cpu": {"main_thread_cpu_pct": 42.0, "threads": []},
        "config": {"vram_saver": False},
        "stalls": [],
    })
    assert tex["primary_bottleneck"] == "TEXTURE_STUTTER"

    draws = analyze_perf_log({
        "frames": {"count": 400, "avg_fps": 28.0, "p95_ms": 46.0, "max_ms": 90.0, "avg_work_ms": 16.0, "avg_present_ms": 10.0, "hitches_100ms": 1},
        "gl": {"avg_draw_calls": 650.0, "peak_tex_uploads_per_frame": 1, "tex_upload_kb_per_sec": 12.0},
        "memory": {"ram_mb": 180, "phys_mem_mb": 1024, "host_free_mb": 180, "memory_warnings": 0},
        "cpu": {"main_thread_cpu_pct": 45.0, "threads": []},
        "config": {},
        "stalls": [],
    })
    assert draws["primary_bottleneck"] == "DRAW_CALLS"

    mem = analyze_perf_log({
        "frames": {"count": 400, "avg_fps": 25.0, "p95_ms": 50.0, "max_ms": 110.0, "avg_work_ms": 15.0, "avg_present_ms": 12.0, "hitches_100ms": 2},
        "gl": {"avg_draw_calls": 190.0, "peak_tex_uploads_per_frame": 2, "tex_upload_kb_per_sec": 50.0},
        "memory": {"ram_mb": 340, "phys_mem_mb": 512, "host_free_mb": 18, "memory_warnings": 2},
        "cpu": {"main_thread_cpu_pct": 38.0, "threads": []},
        "config": {"vram_saver": False},
        "stalls": [],
    })
    assert mem["primary_bottleneck"] == "MEMORY_PRESSURE"

    stall = analyze_perf_log({
        "frames": {"count": 300, "avg_fps": 21.0, "p95_ms": 110.0, "max_ms": 840.0, "avg_work_ms": 12.0, "avg_present_ms": 12.0, "hitches_100ms": 3},
        "gl": {"avg_draw_calls": 150.0, "peak_tex_uploads_per_frame": 2, "tex_upload_kb_per_sec": 40.0},
        "memory": {"ram_mb": 200, "phys_mem_mb": 1024, "host_free_mb": 200, "memory_warnings": 0},
        "cpu": {"main_thread_cpu_pct": 50.0, "threads": []},
        "config": {},
        "stalls": [{"offset_sec": 12.4, "duration_ms": 820.0, "module": "SIMS3_UNIVERSAL", "symbol": "LoadTexture", "unslid_pc": "0x00412340", "unslid_lr": "0x00412100"}],
    })
    assert stall["severity"] == "freezing"
    assert stall["primary_bottleneck"] == "MAIN_THREAD_STALL"
    assert any("0x00412340" in f or "LoadTexture" in f for f in stall["findings"])

    txt = format_perf_report_text({
        "id": "test_1",
        "received_at": "2026-12-10T00:00:00Z",
        "trigger": "manual",
        "window_sec": 45.0,
        "device_model": "iPad3,4",
        "ios_version": "10.3.3",
        "frames": {"count": 300, "avg_fps": 21.0, "min_ms": 16.0, "p50_ms": 33.0, "p95_ms": 110.0, "p99_ms": 400.0, "max_ms": 840.0, "avg_work_ms": 12.0, "avg_present_ms": 12.0, "hitches_100ms": 3, "buckets": {"<17": 10}},
        "gl": {"avg_draw_calls": 150.0, "peak_draw_calls_per_frame": 290, "total_draw_calls": 45000, "total_tex_uploads": 12, "peak_tex_uploads_per_frame": 2, "tex_upload_kb_per_sec": 40.0, "total_tex_upload_kb": 1800},
        "memory": {"ram_mb": 200, "peak_ram_mb": 220, "virtual_mb": 700, "host_free_mb": 200, "phys_mem_mb": 1024, "memory_warnings": 0},
        "cpu": {"total_cpu_pct": 65.0, "main_thread_cpu_pct": 50.0, "thread_count": 12, "threads": [{"name": "com.apple.main-thread", "is_main": True, "cpu_pct": 50.0}]},
        "config": {"fps_60": False, "render_scale": -1, "turbo_mode": False, "vram_saver": False},
        "hitches": [{"offset_sec": 12.4, "dt_ms": 840.0, "work_ms": 800.0, "present_ms": 40.0, "draws": 210, "tex_ops": 1, "tex_kb": 256, "ram_mb": 205}],
        "stalls": [{"offset_sec": 12.4, "duration_ms": 820.0, "module": "SIMS3_UNIVERSAL", "symbol": "LoadTexture", "unslid_pc": "0x00412340", "unslid_lr": "0x00412100"}],
        "diagnosis": stall,
    })
    assert "MAIN_THREAD_STALL" in txt
    assert "0x00412340" in txt
    assert "com.apple.main-thread" in txt


def test_http_perf_log_roundtrip(tmp_path: pathlib.Path) -> None:
    cfg = ServerSettings(
        data_dir=tmp_path,
        assets_dir=_REPO_ROOT / "assets",
        certs_dir=tmp_path / "certs",
        db_path=tmp_path / "perf_test.db",
        admin_auth_enabled=False,
    )
    app = create_app(cfg)
    client = TestClient(app)

    res = client.post("/private/perf-log", json={"consent": True, 
        "trigger": "manual",
        "device_model": "iPad3,4",
        "ios_version": "10.3.3",
        "tweak_version": "2.4.0",
        "window_sec": 30.0,
        "frames": {"count": 500, "avg_fps": 18.0, "p50_ms": 34.0, "p95_ms": 90.0, "p99_ms": 140.0, "max_ms": 180.0, "avg_work_ms": 12.0, "avg_present_ms": 43.0, "hitches_100ms": 6},
        "gl": {"avg_draw_calls": 240, "peak_tex_uploads_per_frame": 3, "tex_upload_kb_per_sec": 120.0},
        "memory": {"ram_mb": 260, "phys_mem_mb": 1024, "host_free_mb": 120, "memory_warnings": 0},
        "cpu": {"total_cpu_pct": 55.0, "main_thread_cpu_pct": 38.0, "thread_count": 10, "threads": []},
        "config": {"fps_60": True, "render_scale_downscaled": False, "turbo_mode": False, "vram_saver": False},
        "hitches": [],
        "stalls": [],
    })
    assert res.status_code == 200
    body = res.json()
    assert body["ok"] is True
    log_id = body["id"]
    assert body["diagnosis"]["primary_bottleneck"] == "GPU_FILL_RATE"

    lst = client.get("/admin/perf-logs")
    assert lst.status_code == 200
    ldata = lst.json()
    assert ldata["total"] == 1
    assert ldata["perf_logs"][0]["id"] == log_id

    txt_r = client.get(f"/admin/perf-logs/{log_id}?format=txt")
    assert txt_r.status_code == 200
    assert "GPU_FILL_RATE" in txt_r.text

    json_r = client.get(f"/admin/perf-logs/{log_id}?format=json")
    assert json_r.status_code == 200
    assert json_r.json()["id"] == log_id

    del_one = client.delete(f"/admin/perf-logs/{log_id}")
    assert del_one.status_code == 200
    assert del_one.json()["deleted"] is True

    assert client.get("/admin/perf-logs").json()["total"] == 0

    client.post("/private/perf-log", json={"consent": True, "trigger": "periodic", "frames": {"count": 100, "avg_fps": 30.0}})
    del_all = client.delete("/admin/perf-logs")
    assert del_all.status_code == 200
    assert del_all.json()["deleted"] == 1


def test_run_loop_stall_and_split_reporting() -> None:
    rl_stall = analyze_perf_log({
        "frames": {"count": 400, "avg_fps": 19.0, "p95_ms": 95.0, "max_ms": 2510.0, "avg_work_ms": 14.0, "avg_present_ms": 1.5, "avg_sleep_ms": 12.0, "hitches_100ms": 4},
        "gl": {"avg_draw_calls": 200.0, "peak_tex_uploads_per_frame": 535, "tex_upload_kb_per_sec": 120.0, "tex2d_uploads": 10, "tex2d_kb": 512, "tex2d_null_allocs": 3, "comp_tex_uploads": 20, "comp_tex_kb": 2048},
        "memory": {"ram_mb": 200, "phys_mem_mb": 987, "host_free_mb": 180, "memory_warnings": 0},
        "cpu": {"main_thread_cpu_pct": 4.0, "threads": [{"name": "Run Loop - Version: 5.26.1 (H23959)", "is_main": False, "cpu_pct": 80.0}]},
        "config": {},
        "stalls": [{"thread": "run_loop", "offset_sec": 4.5, "duration_ms": 2510.0, "module": "libsystem_platform.dylib", "lr_module": "SIMS3_UNIVERSAL", "symbol": "_platform_strcmp", "unslid_pc": "0x00001708", "unslid_lr": "0x00d96610"}],
    })
    assert rl_stall["severity"] == "freezing"
    assert rl_stall["primary_bottleneck"] == "RUN_LOOP_STALL"
    assert any("Game Run Loop stalled" in f and "0x00d96610" in f for f in rl_stall["findings"])

    # Run Loop should NOT be misclassified as AUDIO_BG_THREAD even when stalls are empty
    rl_cpu = analyze_perf_log({
        "frames": {"count": 400, "avg_fps": 22.0, "p95_ms": 58.0, "max_ms": 180.0, "avg_work_ms": 19.0, "avg_present_ms": 1.5, "hitches_100ms": 4},
        "gl": {"avg_draw_calls": 210.0, "peak_tex_uploads_per_frame": 3, "tex_upload_kb_per_sec": 80.0},
        "memory": {"ram_mb": 200, "phys_mem_mb": 987, "host_free_mb": 180, "memory_warnings": 0},
        "cpu": {"main_thread_cpu_pct": 3.5, "threads": [{"name": "Run Loop - Version: 5.26.1 (H23959)", "is_main": False, "cpu_pct": 85.0}]},
        "config": {},
        "stalls": [],
    })
    assert rl_cpu["primary_bottleneck"] != "AUDIO_BG_THREAD"
    assert rl_cpu["primary_bottleneck"] == "CPU_RUN_LOOP"

    txt = format_perf_report_text({
        "id": "rl_1",
        "received_at": "2026-12-10T02:00:00Z",
        "trigger": "spike",
        "window_sec": 20.0,
        "device_model": "iPad3,4",
        "ios_version": "8.4.1",
        "frames": {"count": 400, "avg_fps": 28.0, "min_ms": 31.0, "p50_ms": 33.3, "p95_ms": 50.0, "p99_ms": 120.0, "max_ms": 2200.0, "avg_work_ms": 12.0, "avg_present_ms": 1.5, "avg_sleep_ms": 18.0, "hitches_100ms": 2, "buckets": {}},
        "gl": {"avg_draw_calls": 200.0, "peak_draw_calls_per_frame": 280, "total_draw_calls": 80000, "total_tex_uploads": 30, "peak_tex_uploads_per_frame": 12, "tex_upload_kb_per_sec": 128.0, "total_tex_upload_kb": 2560, "tex2d_uploads": 10, "tex2d_kb": 512, "tex2d_null_allocs": 3, "comp_tex_uploads": 20, "comp_tex_kb": 2048},
        "memory": {"ram_mb": 200, "peak_ram_mb": 210, "virtual_mb": 700, "host_free_mb": 180, "phys_mem_mb": 987, "memory_warnings": 0},
        "cpu": {"total_cpu_pct": 85.0, "main_thread_cpu_pct": 4.0, "thread_count": 12, "threads": []},
        "config": {},
        "optimizer": {"sbin_cache_hits": 4200, "sbin_cache_misses": 150, "widget_fast_skips": 900, "thumb_flush_deferred": 4},
        "hitches": [{"offset_sec": 4.5, "dt_ms": 226.0, "work_ms": 200.0, "present_ms": 2.0, "draws": 210, "tex_ops": 12, "tex_kb": 600, "tex2d_ops": 4, "tex2d_kb": 256, "comp_tex_ops": 8, "comp_tex_kb": 344, "max_tex_dim": 512, "ram_mb": 202}],
        "stalls": [{"thread": "run_loop", "offset_sec": 4.5, "duration_ms": 2510.0, "module": "libsystem_platform.dylib", "lr_module": "SIMS3_UNIVERSAL", "symbol": "_platform_strcmp", "unslid_pc": "0x00001708", "unslid_lr": "0x00d96610"}],
        "diagnosis": rl_stall,
    })
    assert "Pacer Sleep=18.0ms" in txt
    assert "glTexImage2D=10 (512 KB) (null_allocs=3)" in txt
    assert "Compressed=20 (2048 KB)" in txt
    assert "=== ENGINE OPTIMIZER ===" in txt
    assert "SBIN Cache: hits=4200 misses=150" in txt
    assert "Widget Fast-Skips: 900" in txt
    assert "Thumb Sync-Flush Deferred: 4" in txt
    assert "[2d=4(256KB) comp=8(344KB) max=512px]" in txt
    assert "thread=run_loop" in txt
    assert "lr=SIMS3_UNIVERSAL+0x00d96610" in txt



def test_http_perf_log_accepts_trace_only_upload(tmp_path: pathlib.Path) -> None:
    """The Addons buy-catalog trace reuses /private/perf-log with only a few fields."""
    cfg = ServerSettings(data_dir=tmp_path / "data", assets_dir=tmp_path / "assets", certs_dir=tmp_path / "certs")
    client = TestClient(create_app(cfg))
    res = client.post("/private/perf-log", json={
        "trigger": "buycat_trace", "tweak_version": "2.6.11", "ios_version": "8.4.1", "consent": True,
        "trace": ["  0.000 populate list=0x1 gen=1", "  0.016 tick vis=0 gen=1 chain=1229ae8/1/0"],
    })
    assert res.status_code == 200 and res.json()["ok"] is True
    saved = list(cfg.perf_logs_dir.glob("*.json"))
    assert len(saved) == 1 and "populate list=0x1" in saved[0].read_text()
