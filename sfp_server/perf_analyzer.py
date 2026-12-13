"""Server-side Performance & Lag Log storage, human formatting, and root-cause analyzer."""

from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import secrets
import threading
from typing import Any

_PERF_WRITE_LOCK = threading.Lock()
_MAX_PERF_LOG_PAIRS = 200


def _f(d: dict[str, Any] | None, key: str, default: float = 0.0) -> float:
    if not isinstance(d, dict):
        return default
    v = d.get(key, default)
    try:
        return float(v if v is not None else default)
    except (TypeError, ValueError):
        return default


def _i(d: dict[str, Any] | None, key: str, default: int = 0) -> int:
    if not isinstance(d, dict):
        return default
    v = d.get(key, default)
    try:
        return int(float(v if v is not None else default))
    except (TypeError, ValueError):
        return default


def analyze_perf_log(payload: dict[str, Any]) -> dict[str, Any]:
    """Classify frame/GL/CPU/RAM/stall telemetry into root-cause findings & recommendations."""
    frames = payload.get("frames") if isinstance(payload.get("frames"), dict) else {}
    gl = payload.get("gl") if isinstance(payload.get("gl"), dict) else {}
    mem = payload.get("memory") if isinstance(payload.get("memory"), dict) else {}
    cpu = payload.get("cpu") if isinstance(payload.get("cpu"), dict) else {}
    cfg = payload.get("config") if isinstance(payload.get("config"), dict) else {}
    stalls = payload.get("stalls") if isinstance(payload.get("stalls"), list) else []
    threads = cpu.get("threads") if isinstance(cpu.get("threads"), list) else []

    avg_fps = _f(frames, "avg_fps")
    p95_ms = _f(frames, "p95_ms")
    max_ms = _f(frames, "max_ms")
    work_ms = _f(frames, "avg_work_ms")
    present_ms = _f(frames, "avg_present_ms")
    hitches_100 = _i(frames, "hitches_100ms")

    avg_draws = _f(gl, "avg_draw_calls")
    peak_tex = _i(gl, "peak_tex_uploads_per_frame")
    tex_kb_sec = _f(gl, "tex_upload_kb_per_sec")

    ram_mb = _i(mem, "ram_mb")
    phys_mb = _i(mem, "phys_mem_mb")
    host_free_mb = _i(mem, "host_free_mb")
    mem_warns = _i(mem, "memory_warnings")

    main_cpu = _f(cpu, "main_thread_cpu_pct")

    scores: dict[str, float] = {}
    findings: list[str] = []
    recs: list[str] = []

    sig_stalls = [s for s in stalls if isinstance(s, dict) and _f(s, "duration_ms") >= 350.0]
    # "render" (2.6.5+ profiler) and "run_loop" (older tweaks) both name the game's Run Loop thread
    rl_stalls = [s for s in sig_stalls if str(s.get("thread") or "main").lower() in ("run_loop", "render")]
    main_stalls = [s for s in sig_stalls if str(s.get("thread") or "main").lower() not in ("run_loop", "render")]
    worst_rl = max((_f(s, "duration_ms") for s in rl_stalls), default=0.0)
    worst_main = max((_f(s, "duration_ms") for s in main_stalls), default=0.0)
    worst_stall = max(worst_rl, worst_main)

    if rl_stalls and worst_rl >= worst_main:
        scores["RUN_LOOP_STALL"] = 100.0 + worst_rl / 50.0
        for s in rl_stalls[:5]:
            findings.append(
                f"Game Run Loop stalled {round(_f(s, 'duration_ms'))}ms in {s.get('module') or '?'} "
                f"({s.get('symbol') or s.get('unslid_pc') or '?'} | LR {s.get('unslid_lr') or '?'})"
            )
        recs.append("Inspect stalled Game Run Loop module/symbol & unslid PC/LR above to pinpoint blocking asset/sync call")
    elif main_stalls:
        scores["MAIN_THREAD_STALL"] = 100.0 + worst_main / 50.0
        for s in main_stalls[:5]:
            findings.append(
                f"Main thread stalled {round(_f(s, 'duration_ms'))}ms in {s.get('module') or '?'} "
                f"({s.get('symbol') or s.get('unslid_pc') or '?'} | LR {s.get('unslid_lr') or '?'})"
            )
        recs.append("Inspect stalled module/symbol & unslid PC/LR above (check if tweak hook or engine load blocked main queue)")

    if (present_ms >= 18.0 and present_ms > work_ms * 1.25) or (0 < avg_fps < 24.0 and present_ms >= 15.0):
        scores["GPU_FILL_RATE"] = 60.0 + present_ms
        findings.append(f"GPU fragment/present time dominates frame budget (present={present_ms:.1f}ms vs CPU work={work_ms:.1f}ms)")
        if "render_scale_downscaled" in cfg and not cfg.get("render_scale_downscaled"):
            recs.append("Enable Render Scale: 1.5x or 1.0x in SFP Addons to cut Retina pixel fill cost")
        if "turbo_mode" in cfg and not cfg.get("turbo_mode"):
            recs.append("Enable Turbo Mode (RGB565 framebuffer) in SFP Addons")
        if cfg.get("fps_60"):
            recs.append("Switch 60 FPS -> 30 FPS mode for steadier frame pacing")

    run_loop_cpu = max(
        (_f(t, "cpu_pct") for t in threads if isinstance(t, dict) and "run loop" in str(t.get("name") or "").lower()),
        default=0.0,
    )

    if work_ms >= 22.0 or main_cpu >= 75.0:
        scores["CPU_MAIN_THREAD"] = 55.0 + work_ms
        findings.append(f"High main-thread CPU work per frame (work={work_ms:.1f}ms, main_cpu={main_cpu:.1f}%)")
        if cfg.get("fps_60"):
            recs.append("Disable 60 FPS unlock on dual-core ARMv7 if simulation CPU exceeds 22ms/frame")
        recs.append("Check heavy scene item count / active weather particles or custom mods")
    elif run_loop_cpu >= 75.0 and (work_ms >= 18.0 or hitches_100 >= 3):
        scores["CPU_RUN_LOOP"] = 55.0 + max(work_ms, run_loop_cpu / 3.0)
        findings.append(f"Game Run Loop CPU saturated ({run_loop_cpu:.1f}% CPU, work={work_ms:.1f}ms, hitches={hitches_100})")
        recs.append("Check synchronous asset decompression, thumbnail rendering, or heavy lot updates on Run Loop thread")

    if peak_tex >= 15 or tex_kb_sec >= 2048.0:
        scores["TEXTURE_STUTTER"] = min(95.0, 50.0 + peak_tex / 8.0)
        findings.append(f"Texture upload bursts (peak={peak_tex} textures/frame, rate={tex_kb_sec:.0f} KB/s)")
        if "vram_saver" in cfg and not cfg.get("vram_saver"):
            recs.append("Enable VRAM Saver: ON in SFP Addons to drop largest mip levels")

    if avg_draws >= 400.0:
        scores["DRAW_CALLS"] = 45.0 + avg_draws / 20.0
        findings.append(f"High OpenGL ES draw call submission ({avg_draws:.0f} draws/frame)")
        recs.append("Reduce Core/Renderer/Merge Primitives Limit or scene density if lot has 400+ draw calls")

    if mem_warns > 0 or (phys_mb > 0 and ram_mb >= phys_mb * 0.45) or (0 < host_free_mb < 40):
        scores["MEMORY_PRESSURE"] = 70.0 if mem_warns > 0 else 48.0
        findings.append(
            f"Memory pressure detected (app={ram_mb} MB / phys={phys_mb} MB, host_free={host_free_mb} MB, warnings={mem_warns})"
        )
        if "vram_saver" in cfg and not cfg.get("vram_saver"):
            recs.append("Enable VRAM Saver: ON & keep Render Scale at 1.0x/1.5x to prevent iOS jetsam/paging stutters")

    bg_hot = [
        t for t in threads
        if isinstance(t, dict)
        and not t.get("is_main")
        and "run loop" not in str(t.get("name") or "").lower()
        and _f(t, "cpu_pct") >= 40.0
    ]
    if bg_hot:
        top_bg = max(bg_hot, key=lambda t: _f(t, "cpu_pct"))
        scores["AUDIO_BG_THREAD"] = 44.0 + _f(top_bg, "cpu_pct")
        findings.append(f"Hot background thread {top_bg.get('name') or top_bg.get('id')} using {_f(top_bg, 'cpu_pct'):.1f}% CPU")
        recs.append("Check background FMOD/audio streaming or asset decompression thread contention")

    primary = max(scores, key=lambda k: scores[k]) if scores else "SMOOTH"

    if worst_stall >= 700.0 or max_ms >= 500.0 or (0 < avg_fps < 12.0 and _i(frames, "count") > 0):
        severity = "freezing"
    elif (0 < avg_fps < 20.0) or p95_ms >= 80.0 or hitches_100 >= 5 or sig_stalls:
        severity = "heavy_lag"
    elif (0 < avg_fps < 27.0) or p95_ms >= 45.0 or hitches_100 >= 1:
        severity = "mild_lag"
    else:
        severity = "smooth"

    if not findings:
        findings.append(f"Smooth frame pacing ({avg_fps:.1f} FPS, p95={p95_ms:.1f}ms, max={max_ms:.1f}ms, 0 stalls)")
    if not recs:
        recs.append("No lag bottlenecks detected; current settings look healthy.")

    summary = f"{primary}: {findings[0]}"
    return {
        "severity": severity,
        "primary_bottleneck": primary,
        "summary": summary,
        "findings": findings,
        "recommendations": list(dict.fromkeys(recs)),
    }


def format_perf_report_text(record: dict[str, Any]) -> str:
    """Format a saved perf log JSON record into a clean readable diagnostic `.txt` report."""
    diag = record.get("diagnosis") if isinstance(record.get("diagnosis"), dict) else {}
    frames = record.get("frames") if isinstance(record.get("frames"), dict) else {}
    gl = record.get("gl") if isinstance(record.get("gl"), dict) else {}
    mem = record.get("memory") if isinstance(record.get("memory"), dict) else {}
    cpu = record.get("cpu") if isinstance(record.get("cpu"), dict) else {}
    cfg = record.get("config") if isinstance(record.get("config"), dict) else {}
    buckets = frames.get("buckets") if isinstance(frames.get("buckets"), dict) else {}
    hitches = record.get("hitches") if isinstance(record.get("hitches"), list) else []
    stalls = record.get("stalls") if isinstance(record.get("stalls"), list) else []
    threads = cpu.get("threads") if isinstance(cpu.get("threads"), list) else []
    plugins = record.get("plugins") if isinstance(record.get("plugins"), list) else []

    lines = [
        f"ID: {record.get('id', '')}",
        f"Received-At: {record.get('received_at', '')}",
        f"Trigger: {record.get('trigger', 'periodic')}  Window: {_f(record, 'window_sec'):.1f}s",
        f"Device: {record.get('device_model', 'unknown')}  iOS: {record.get('ios_version', '?')}  User: {record.get('username', 'anonymous')} (Member {record.get('member_id', '-')})",
        f"Tweak: {record.get('tweak_version', '?')}  App: {record.get('app_version', '?')}",
        "",
        "=== AUTO-DIAGNOSIS ===",
        f"Severity: {str(diag.get('severity', 'unknown')).upper()}  Bottleneck: {diag.get('primary_bottleneck', 'UNKNOWN')}",
        f"Summary: {diag.get('summary', '')}",
        "Findings:",
    ]
    for f in diag.get("findings") or []:
        lines.append(f"  - {f}")
    lines.append("Recommendations:")
    for r in diag.get("recommendations") or []:
        lines.append(f"  * {r}")

    sleep_part = f"  Pacer Sleep={_f(frames, 'avg_sleep_ms'):.1f}ms" if "avg_sleep_ms" in frames else ""
    tex_split_lines: list[str] = []
    if "tex2d_uploads" in gl or "comp_tex_uploads" in gl:
        null_part = f" (null_allocs={_i(gl, 'tex2d_null_allocs')})" if "tex2d_null_allocs" in gl else ""
        tex_split_lines.append(
            f"Split: glTexImage2D={_i(gl, 'tex2d_uploads')} ({_i(gl, 'tex2d_kb')} KB){null_part}  "
            f"Compressed={_i(gl, 'comp_tex_uploads')} ({_i(gl, 'comp_tex_kb')} KB)"
        )

    lines.extend([
        "",
        "=== FRAME TIMING ===",
        f"Frames: {_i(frames, 'count')}  Avg FPS: {_f(frames, 'avg_fps'):.1f}  Min: {_f(frames, 'min_ms'):.1f}ms  P50: {_f(frames, 'p50_ms'):.1f}ms  P95: {_f(frames, 'p95_ms'):.1f}ms  P99: {_f(frames, 'p99_ms'):.1f}ms  Max: {_f(frames, 'max_ms'):.1f}ms",
        f"Budget Split: CPU Work={_f(frames, 'avg_work_ms'):.1f}ms  GPU Present={_f(frames, 'avg_present_ms'):.1f}ms{sleep_part}  Hitches(>100ms)={_i(frames, 'hitches_100ms')}",
        "Histogram (ms): " + ", ".join(f"{k}={buckets.get(k, 0)}" for k in ("<17", "17-34", "34-50", "50-100", "100-250", "250-500", ">500")),
        "",
        "=== OPENGL ES & TEXTURES ===",
        f"Draw Calls/Frame: avg={_f(gl, 'avg_draw_calls'):.1f}  peak={_i(gl, 'peak_draw_calls_per_frame')}  total={_i(gl, 'total_draw_calls')}",
        f"Texture Uploads: ops={_i(gl, 'total_tex_uploads')}  peak/frame={_i(gl, 'peak_tex_uploads_per_frame')}  rate={_f(gl, 'tex_upload_kb_per_sec'):.1f} KB/s  total={_i(gl, 'total_tex_upload_kb')} KB",
        *tex_split_lines,
        "",
        "=== MEMORY & CPU ===",
        f"RAM: app={_i(mem, 'ram_mb')} MB (peak={_i(mem, 'peak_ram_mb')} MB"
        + (f", virt={_i(mem, 'virtual_mb')} MB" if _i(mem, 'virtual_mb') else "")
        + f")  Host Free={_i(mem, 'host_free_mb')} MB"
        + (f"  Phys={_i(mem, 'phys_mem_mb')} MB" if _i(mem, 'phys_mem_mb') else "")
        + f"  Warnings={_i(mem, 'memory_warnings')}",
        f"CPU: total={_f(cpu, 'total_cpu_pct'):.1f}%  main_thread={_f(cpu, 'main_thread_cpu_pct'):.1f}%  threads={_i(cpu, 'thread_count')}",
    ])
    if threads:
        lines.append("Top Threads:")
        for t in threads[:8]:
            if isinstance(t, dict):
                lines.append(f"  - {t.get('name') or t.get('id')} {'[MAIN]' if t.get('is_main') else ''}: {_f(t, 'cpu_pct'):.1f}% cpu")

    if cfg:
        lines.extend([
            "",
            "=== ACTIVE CONFIG & PLUGINS ===",
            f"60FPS={cfg.get('fps_60')}  RenderScale={cfg.get('render_scale')} (downscaled={cfg.get('render_scale_downscaled')})  Turbo={cfg.get('turbo_mode')}  VRAMSaver={cfg.get('vram_saver')}  PerfGraph={cfg.get('perf_graph')}  Bridge={cfg.get('engine_bridge')}",
        ])
    if plugins:
        lines.append("Plugins: " + ", ".join(str(p) for p in plugins))

    opt = record.get("optimizer") if isinstance(record.get("optimizer"), dict) else None
    if opt:
        lines.extend([
            "",
            "=== ENGINE OPTIMIZER ===",
            f"SBIN Cache: hits={_i(opt, 'sbin_cache_hits')} misses={_i(opt, 'sbin_cache_misses')}  "
            f"Widget Fast-Skips: {_i(opt, 'widget_fast_skips')}  Thumb Sync-Flush Deferred: {_i(opt, 'thumb_flush_deferred')}",
        ])

    if hitches:
        lines.append("")
        lines.append(f"=== WORST HITCHES ({len(hitches)}) ===")
        for h in hitches:
            if isinstance(h, dict):
                split_tag = ""
                if _i(h, "tex2d_ops") or _i(h, "comp_tex_ops") or _i(h, "max_tex_dim"):
                    split_tag = (
                        f" [2d={_i(h, 'tex2d_ops')}({_i(h, 'tex2d_kb')}KB) "
                        f"comp={_i(h, 'comp_tex_ops')}({_i(h, 'comp_tex_kb')}KB) "
                        f"max={_i(h, 'max_tex_dim')}px]"
                    )
                lines.append(
                    f"  t+{_f(h, 'offset_sec'):.1f}s  dt={_f(h, 'dt_ms'):.1f}ms (work={_f(h, 'work_ms'):.1f}ms, present={_f(h, 'present_ms'):.1f}ms)  "
                    f"draws={_i(h, 'draws')}  tex={_i(h, 'tex_ops')} ({_i(h, 'tex_kb')}KB){split_tag}"
                    + (f"  ram={_i(h, 'ram_mb')}MB" if _i(h, 'ram_mb') else "")
                )

    if stalls:
        lines.append("")
        lines.append(f"=== THREAD STALLS ({len(stalls)}) ===")
        for s in stalls:
            if isinstance(s, dict):
                pc_mod = s.get("module") or "?"
                lr_mod = s.get("lr_module")
                lr_val = s.get("unslid_lr") or "?"
                lr_str = f"{lr_mod}+{lr_val}" if lr_mod and lr_mod != pc_mod else lr_val
                lines.append(
                    f"  t+{_f(s, 'offset_sec'):.1f}s  thread={s.get('thread') or 'main'}  stall={_f(s, 'duration_ms'):.0f}ms  "
                    f"mod={pc_mod}  sym={s.get('symbol') or '?'}  pc={s.get('unslid_pc') or '?'}  lr={lr_str}"
                )

    samples = record.get("samples") if isinstance(record.get("samples"), dict) else {}
    total = int(_f(samples, "total"))
    if total > 0:
        in_game = int(_f(samples, "in_game"))
        lines.append("")
        lines.append(
            f"=== WHERE THE {str(samples.get('thread') or 'render').upper()} THREAD SPENDS TIME "
            f"({total} samples @ {int(_f(samples, 'hz'))} Hz, {100.0 * in_game / total:.0f}% in game code) ==="
        )
        for row in (samples.get("top_game_pcs") or [])[:20]:
            if isinstance(row, dict):
                n = int(_f(row, "n"))
                lines.append(f"  {100.0 * n / total:5.1f}%  {n:6d}  SIMS3_UNIVERSAL+{row.get('pc') or '?'}")
        mods = samples.get("other_modules") if isinstance(samples.get("other_modules"), dict) else {}
        for name, n in sorted(mods.items(), key=lambda kv: -int(kv[1] or 0))[:8]:
            lines.append(f"  {100.0 * int(n or 0) / total:5.1f}%  {int(n or 0):6d}  {name}")

    return "\n".join(lines) + "\n"


def save_perf_log(
    perf_dir: Path,
    payload: dict[str, Any],
    *,
    username: str = "anonymous",
    member_id: str = "",
) -> dict[str, Any]:
    """Analyze and atomically persist a perf log as `<id>.json` and `<id>.txt`."""
    now_utc = datetime.now(timezone.utc)
    ts_slug = now_utc.strftime("%Y%m%d_%H%M%S")
    raw_dev = str(payload.get("device_model") or "unknown")
    safe_dev = re.sub(r"[^a-zA-Z0-9._-]+", "_", raw_dev).strip("_")[:24] or "unknown"
    raw_trig = str(payload.get("trigger") or "periodic")
    safe_trig = re.sub(r"[^a-zA-Z0-9_-]+", "_", raw_trig).strip("_")[:16] or "periodic"
    log_id = f"{ts_slug}_{safe_dev}_{safe_trig}_{secrets.token_hex(4)}"

    record = dict(payload)
    record["id"] = log_id
    record["received_at"] = now_utc.isoformat()
    record["username"] = username or "anonymous"
    record["member_id"] = member_id or ""
    record["diagnosis"] = analyze_perf_log(record)

    txt_report = format_perf_report_text(record)
    json_bytes = (json.dumps(record, indent=2) + "\n").encode("utf-8")
    txt_bytes = txt_report.encode("utf-8", errors="replace")

    with _PERF_WRITE_LOCK:
        perf_dir.mkdir(parents=True, exist_ok=True)
        for ext, data in ((".json", json_bytes), (".txt", txt_bytes)):
            dest = perf_dir / f"{log_id}{ext}"
            tmp = perf_dir / f".{log_id}.{os.getpid()}.{secrets.token_hex(3)}{ext}.tmp"
            try:
                tmp.write_bytes(data)
                os.replace(tmp, dest)
            except Exception:
                tmp.unlink(missing_ok=True)
                raise

        all_json = sorted(
            (p for p in perf_dir.iterdir() if p.is_file() and p.suffix == ".json"),
            key=lambda p: p.stat().st_mtime,
        )
        while len(all_json) > _MAX_PERF_LOG_PAIRS:
            oldest = all_json.pop(0)
            oldest.unlink(missing_ok=True)
            (perf_dir / f"{oldest.stem}.txt").unlink(missing_ok=True)

    return record
