# Technical Architecture Overview

This document explains how requests, assets, saves, weather broadcasts, and client hooks flow across the iOS `v5.26.1` and Android `v119` ecosystems.

---

## 1. Request & Routing Pipeline

1. **Client Name Resolution / Proxy:** Devices route EA, Cloudcell, PopCap, and Firemonkeys domains (`GAME_DOMAINS` in `sfp_server/config.py`) to the server host via WireGuard VPN (`/vpn`), local DNS (`sfp_server/proxy/dns.py`), or on-device tweak/APK URL rewriting.
2. **HTTP & TLS Termination (`run.py`, `sfp_server/tls/`):** Binds ports `80` (HTTP) and `443` (HTTPS using a local Root CA + SAN certificates stored under `certs/`).
3. **Host-Aware FastAPI Routing (`sfp_server/app.py`):** Routes incoming requests across specialized routers:
   - `sfp_server/synergy/`: Synergy device bootstrap, anonymous auth, entitlements, and server clock (`/admin/time` supports time travel / freezing).
   - `sfp_server/cloudcell/`: SubSync `10508` / `10509` save upload, save download, profile sync, and Party Boat neighbor discovery.
   - `sfp_server/cdn/`: Serves DataPush manifests (`manifest_400`), `.bin` DLC packs, `.sb` game data tables, and backported `v119` assets.
   - `sfp_server/private/`: Private Edition accounts (`/private/login`, `/private/register`, `/private/me`), 60s playtime heartbeats, reward redemptions, `/private/world` weather feed, crash uploads (`/private/crash-report`), and client package downloads (`/tweak/*`).
   - `sfp_server/admin/`: Local-network-restricted Admin Dashboard (`/admin`, strict ES5 JS for legacy iOS Safari compatibility).

---

## 2. DataPush & 12-SBIN Patching Pipeline (`sfp_server/cdn/game_tweaks.py`)

Stock `v5.26.1` game rules, pricing, timers, XP curves, and quests live inside 12 binary `.sb` files (checksummed in `assets/fm-0036/manifest_400`).

- Pristine stock files live in `data/base_sbins/`.
- Whenever tweaks or presets are applied in Admin or via `tools/apply_game_tweaks.py`, the server:
  1. Clones clean base SBINs from `data/base_sbins/`.
  2. Applies rule transforms (`actions_1s`, `free_build_upgrades`, `free_store_starter`, `vip_infinite_town`, `no_energy_drain`, `move_speed_multiplier`, `unlock_lots_quests`, `build_event_booster`).
  3. Writes updated SBINs into `assets/fm-0036/`, recalculates MD5 hashes + file sizes, and increments `data_push_id` in `manifest_400` so connected clients pull the new gameplay rules cleanly on next launch.

---

## 3. Cross-Version Party Boat (`sfp_server/cloudcell/save_compat.py`)

Android `v119` (`savegame_version` `119*`) and iOS `v5.26.1` normally fail to visit one another's Party Boat neighbors due to schema & SubSync wrapper differences.

- `save_compat.py` detects newer save envelopes (`v119`) and normalizes neighbor-visit payloads while preserving raw backups in SQLite (`sfp_server/storage.py`), allowing both platforms to visit each other's towns.
- The Admin Saves view marks `v119` uploads with the **Party Boat Cross-Play OK** badge.

---

## 4. iOS Native Tweak & Modded IPA (`tweak/SFPPrivate.m`, `tools/build_modded_ipa.py`)

- **Universal Classic iOS Support (`armv7`, iOS `5.1.1+`):**
  - Compiled without ARC (`-fno-objc-arc`) and linked with `-target armv7-apple-ios5.1`, `-compatibility_version 1.0.0`, and `-current_version 1.8.3`.
  - Uses `NSURLConnection` + `@synchronized` + `dlsym()` runtime resolution (no `CFNetwork` eager link, no `libarclite`, no 64-bit integer div/mod helpers that break iOS 5/6 `libSystem`), configures a lean `NSURLCache` lazily on first foreground + `UIApplicationDidReceiveMemoryWarningNotification` purge, and neutralizes dead third-party ad/analytics/crash SDKs (`AdColony`, `Crashlytics`, `Supersonic`, `FBAppEvents`, `GAD*`, `Flurry`).
- **EAGLContext 30/60 FPS Pacer, Turbo Mode, GL Resolution Scaler & Live Performance Graph (`v1.8.3`, `SFPPerfGraphView`):**
  - Retail `SIMS3_UNIVERSAL` uses `im::ThreadedRunLoop` rather than `CADisplayLink` and strips debug bitmap font assets.
  - `SFPPrivate.dylib` hooks `-[EAGLContext presentRenderbuffer:]` (plus `CADisplayLink` fallbacks), swizzles `CAEAGLLayer` (`setDrawableProperties:` -> `RetainedBacking=NO` & `RGB565` in Turbo, `setContentsScale:`) + `UIView setContentScaleFactor:` on iOS 7+ (`!sSFPIsLegacyIOS6`, scoped strictly to `CAEAGLLayer`-backed GL views) to cut fragment fill-rate on Retina GPUs, and enforces a monotonic `CACurrentMediaTime()` + `usleep` 31.0 ms frame pacer when `60 FPS: OFF`.
  - Deep Firemonkeys engine hooks (`sfp_DebugAddBool`/`Int`/`Float` + Thread-4 `sfp_GameRunLoopTick`) enable `Turbo Mode` (forcing `Enable VBO`/`Enable IBO`, `Disable Fog`, 2-bone skinning cap, higher `Merge Mesh Primitive Limit`, and positive `LOD Bias Offset`).
  - `SFPPerfGraphView` renders a pass-through CoreGraphics sparkline HUD showing live FPS, average/peak frame time (`ms`), `TURBO` indicator, and resident RAM (`TASK_BASIC_INFO`), with zero timer overhead when `Perf Graph: OFF`.
- **Animation Channel Slot Bounds Guard (`0x00e61dd0`):**
  - Stock `v5.26.1` `0x00e64fe8` (`ldrsh r1, [r2], 2`) passes `-1` (`0xFFFFFFFF`) into `0x00e61dd0` when playing backported `v119` animations with unmapped character/prop channels, reading `[slotsBegin - 4]` and overwriting adjacent heap allocations with interpolated quaternions (`0x3f800000`).
  - `sfp_AnimGetSlotBuffer` hooks `0x00e61dd0` and redirects any negative, zero-capacity, or out-of-bounds slot index to a 64-byte, 16-byte-aligned scratch buffer (`sSFPDummyAnimSlot`), preventing heap corruption completely.
- **Thread-Safe Engine & Server-Wide Weather Dispatch:**
  - `SIMS3_UNIVERSAL` registers time-of-day (`Day`, `Night`, `DayNight`) and weather (`Sunny`, `Snow`, `SnowXmas`, `Stormy`) functors into `sSFPWeatherActions[0..6]`.
  - To avoid thread-affinity crashes in Firemonkeys' C++ scene graph, `SFPPrivate.dylib` never triggers weather functors from UI/Main Thread callbacks. Instead, `_weatherTimer` (30s) + foreground + `/private/heartbeat` update barrier-ordered desire/revision flags, and `sfp_GameRunLoopTick` (hooked at `0x000237f0` on the engine's Thread 4 run loop) executes the C++ weather slot safely—including restoring `DayNight` + `Sunny` once when server weather is turned off. A `WeatherSystem` destructor guard (`sfp_WeatherTeardown` at `0x005d4d68`) clears cached functor slots on scene teardown so stale pointers are never invoked.
- **Standalone Modded IPA & Stripped Lite IPA (`tools/build_modded_ipa.py`):**
  - Injects `LC_LOAD_DYLIB` (`compat_version=0.0.0`, `current_version=1.8.3`) for `@executable_path/Frameworks/SFPPrivate.dylib`, patches static `ThumbnailCache` constants `(1, 0, 2, 12)`, strips App Store DRM metadata & `embedded.mobileprovision`, adjusts `__LINKEDIT` shift cleanly, updates `Info.plist` (`SFPPrivateLite=True` in `--lite`), stamps explicit world-readable UNIX modes (`0o100644`/`0o100755`), and pseudo-signs both Mach-O binaries with `ldid` while preserving entitlements.
  - `--lite` mode additionally drops non-English `published/strings/` + `.lproj` localizations and losslessly strips top PVRTC4 mip-0 levels from `IM3M3G`/`IM4M3G` `textures/*.m3g` and LZMA `ARC0` `textures_cas/*.bar` archives (`128px` textures, `512px` town/house maps) to slash RAM, VRAM, and NAND storage on 256–512 MB devices.

---

## 5. Android `v119` Client (`android-tweak/smali/`, `tools/patch_android_apk.py`)

- `tools/patch_android_apk.py` decompiles `classes*.dex`, injects `com.sfp.privateclient.*` into `smali_classes7`, trusts the local server CA, rewrites EA/Cloudcell/Nimble URL routers to the custom server, disables third-party ad SDKs, bridges Google Play / Facebook / Cloudcell callbacks to SFP Private Accounts, zipaligns, and signs with APK Signature Scheme v1 + v2 (`tools/apk_signer.py`).
- `SFPPrivateClient.smali` provides the floating HUD pill, Private Account login, Party Boat friend sync, expanded Playtime Rewards (`simoleons_250k`, `lp_100`, `sp_100`, `mega_pack`, `simoleons_1m`, `lp_500`, `builder_vault`), `Reset Pill Pos`, and read-only `world_weather` status from `/private/world` and `/private/me`. All static UI/network helpers are declared `public static` so inner runnable/listener classes (`$1`..`$10`) pass strict Android 14–17 ART access verification without `acc$000` synthetic bridges.
- `SFPCrashReporter.smali` chains `Thread.UncaughtExceptionHandler`, persists unhandled Java tracebacks to `filesDir/sfp_crash_pending.txt`, and uploads them on next startup to `POST /private/crash-report`.
