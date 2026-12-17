# Sims FreePlay Custom Server (iOS v5.26.1 & Android v119)

A self-hosted custom server, modular iOS `8.0+` tweak suite, and Android `v119` client mod for **The Sims FreePlay**.

> **Note:** No copyrighted EA game files, `.ipa`s, `.apk`s, or assets are included in this repo—you bring your own game copy and local DLC files.

---

## Supported Clients

| Platform | Game Version | Setup Method | Server Download Path |
| --- | --- | --- | --- |
| **iOS 8.0+** (`armv7`) | `5.26.1` | Modular Cydia Tweaks (**Core** + **Addons**) | `/tweak/sfp-private-core.deb` + `/tweak/sfp-private-addons.deb` |
| **iOS 5.1.1 – 7.1.2 *(Experimental)*** (`armv7`) | `5.26.1` | Legacy All-in-One Cydia Tweak (no Core/Addons split) | `/tweak/sfp-private-ios5-7-legacy.deb` |
| **iOS 5.1.1 – 9.x** (`armv7`) | `5.26.1` | Standalone Modded IPA (AppSync — no `.deb` needed) | `/tweak/sfp-private-5261.ipa` or `/tweak/sfp-private-5261-lite.ipa` |
| **Android** (ARM/ARM64) | `119.0.286149` | Patched Signed APK (`sfp-v119-private.apk`) | `/tweak/sfp-v119-private.apk` |

---

## Quick Start (4 Steps)

### 1. Install Dependencies

```bash
git clone https://github.com/KTMGv5/The-Sims-Freeplay-Custom-Server.git
cd The-Sims-Freeplay-Custom-Server
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

### 2. Start the Server

```bash
sudo ./start.sh
```

- Uses SQLite (`data/sfp_server.db`) out of the box—no external database required.
- Optional PostgreSQL support: set `SFP_DATABASE_URL` or migrate an existing SQLite DB with `tools/migrate_sqlite_to_postgres.py`.
- Custom ports: `SFP_HTTP_PORT=8080 SFP_HTTPS_PORT=8443 sudo -E ./start.sh`. Game clients always connect on `443`, so forward `443` to your HTTPS port if you change it.
- Want it to run 24/7 on Linux? Install the `systemd` service: `sudo bash install_service.sh`.

### 3. Add Your Own Game DLC Files

Place your `5.26.1` DLC files (`manifest_400` and `.bin` packs) into `assets/fm-0036/`, and keep your base `.sb` files in `data/base_sbins/` if you want to use **Private Edition Studio** tweaks in `/admin`.

> **Patience on first launch:** Depending on how many update/DLC packs and custom assets you import, the game can take **10+ minutes** on first launch (or after a large DataPush update) to finish downloading, verifying, and unpacking everything—especially on older iOS hardware. Leave the app open on Wi-Fi until the progress finishes.

### Just Want to Play? Join the Public Server

The iOS tweaks (`2.6.1+`) and the Android APK connect to the public community server **`http://fp.idobyte.com`** out of the box, with no DNS changes and no certificate to install:

- **iOS (`8.0+`, Jailbroken):** install `sfp-private-core.deb` and `sfp-private-addons.deb` (from the [latest release](https://github.com/KTMGv5/The-Sims-Freeplay-Custom-Server/releases/latest) or `http://fp.idobyte.com/tweak`), launch the game, tap the **SFP** pill and create an account.
- **Android (`v119`):** install `sfp-v119-private.apk` from `http://fp.idobyte.com/tweak`, open the game and sign in from the **SFP** pill.

To use your own server instead, open the **SFP** pill and set the server URL to your server's address (e.g. `http://192.168.1.10`). Both clients then send all of the game's EA traffic straight to that address. On iOS, setting the URL to `http://cdn.skum.eamobile.com` switches back to the classic DNS mode (LAN DNS + Root CA, step 4 below); upgrades keep whatever URL was already saved.

### 4. Connect Your Phone or Tablet

Replace `<YOUR_LAN_IP>` with your computer's local IP address (printed when `start.sh` launches):

- **iOS (`8.0+`, Jailbroken):**
  1. Visit `http://<YOUR_LAN_IP>/tweak` in Safari and install + trust the **Root CA Certificate**.
  2. Install **Core** (`sfp-private-core.deb`) and **Addons** (`sfp-private-addons.deb`), or install a standalone modded `.ipa` via Filza/AppSync.
  3. Launch the game, tap the floating **SFP** pill, and sign in or create an account. *(Allow 10+ minutes if syncing full DLC/update packs for the first time.)*
- **iOS (`5.1.1 – 7.1.2`, Experimental):**
  1. Visit `http://<YOUR_LAN_IP>/tweak` in Safari and install the **Root CA Certificate**.
  2. Install **`sfp-private-ios5-7-legacy.deb`** (all-in-one legacy build for iPhone 3GS/4/4S & iPad 1/2/3) or use the **Stripped Lite IPA** instead of the iOS `8.0+` Core/Addons packages.
- **Android (`v119.0.286149`):**
  1. Install `sfp-v119-private.apk` from `http://<YOUR_LAN_IP>/tweak`.
  2. Open the game, tap the **SFP** pill, set your server URL to `http://<YOUR_LAN_IP>`, tap **Save & Test**, and sign in. *(Allow 10+ minutes if importing/downloading full update packs.)*
  3. The SFP client updates itself from the server (`data/android/sfp-client.dex`); restart the game when it says an update was downloaded. A build that keeps failing to start is rolled back automatically. Android 9+ only.

### Web Portals

- **Setup & Downloads:** `http://<YOUR_LAN_IP>/tweak`
- **Admin Dashboard:** `http://<YOUR_LAN_IP>/admin` *(LAN-only, protected by Admin Master login)*
- **WireGuard VPN Portal:** `http://<YOUR_LAN_IP>/vpn` *(connect from outside your home network)*

---

## Key Features

- **Cloud Saves & Cross-Version Party Boat:** Back up saves per slot and visit neighbor towns seamlessly between iOS `v5.26.1` and Android `v119`.
- **Private Edition Studio:** Toggle 12-SBIN gameplay rules (1s actions, free build, free store, XP/town multipliers, walk speed, unlocked lots) from `/admin`.
- **Live Server Weather & Time:** Broadcast Sunny, Snow, Christmas Snow, Storm, Day, or Night to all connected players. On iOS the town map sky follows it too (night, storm and snow skies, built by `tools/build_townmap_sky_pack.py`).
- **Playtime Rewards & Free Store:** Earn Playtime Points automatically while playing and redeem currency/bundles in the in-game SFP Hub.
- **Modular iOS Tweaks (`v2.6.14`):**
  - `SFPPrivateCore.dylib`: Accounts, RBAC, Cloud Saves, Party Boat, Free Store, Mod Catalog, Plugin Loader, Crash Reporter.
  - `SFPPrivateAddons.dylib`: essential game fixes only: the train station / town map crash fix, the park animation crash guard, server world weather in lots, and weather skies on the town map. It enters safe mode (no game hooks) after two quick launch crashes in a row.
  - The 2.4 optional plugins (`FreeCam`, `Atmosphere`, `BuildQoL`, `QuickTown`, `SoundPack`) were removed in 2.6.0; the new Addons package conflicts with them, so Cydia removes them on upgrade.
- **Built-in Diagnostics:** Automatic crash log uploads and frame/GL/CPU lag analyzer in `/admin`.

---

## Included Tools & Common Commands

```bash
# Run the test suite
.venv/bin/pytest -q

# Rebuild iOS .dylibs and .debs (requires Theos + iPhoneOS SDK)
bash tweak/build.sh

# Rebuild only the experimental iOS 5.1.1–7.1.2 legacy .deb
bash tweak/legacy/build_legacy.sh

# Build a standalone modded iOS IPA (add --lite for stripped low-RAM build)
.venv/bin/python tools/build_modded_ipa.py --ipa /path/to/FreePlay-v5.26.1.ipa

# Patch & sign an Android v119 APK with the SFP client (needs an Android SDK with d8: ANDROID_HOME)
.venv/bin/python tools/patch_android_apk.py --input-apk /path/to/FreePlay-v119.apk --output-apk data/android/sfp-v119-private.apk

# Ship an Android client update without a new APK: installed games download it on next launch
.venv/bin/python tools/build_android_client.py

# Apply or reset SBIN gameplay tweaks from CLI
.venv/bin/python tools/apply_game_tweaks.py --help

# Inspect/verify local DLC asset packs
.venv/bin/python tools/import_assets.py --help

# Migrate SQLite data/sfp_server.db -> PostgreSQL
.venv/bin/python tools/migrate_sqlite_to_postgres.py --help
```

See [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) for server internals and technical details.
