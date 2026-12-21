# The Sims FreePlay Custom Server

A self-hosted server for **The Sims FreePlay**, with clients for jailbroken iOS (game `v5.26.1`), Android (`v119`) and current iPhones (`v119`).

It replaces the online parts of the game: cloud saves, neighbors, downloads, the store and events. There is no real money in it. You earn **Playtime Points** by playing and spend them in the game's own store.

> **No game files are included.** This repo has no EA assets, `.ipa` or `.apk` files. You bring your own copy of the game and its DLC.

**Contents:** [Clients](#clients) · [Join the public server](#join-the-public-server) · [Run your own server](#run-your-own-server) · [Connect a device](#connect-a-device) · [The SFP panel](#the-sfp-panel) · [Configuration](#configuration) · [Building](#building) · [Troubleshooting](#troubleshooting)

How it all works inside is in [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Clients

| Device | Game | How it is installed | Status |
| --- | --- | --- | --- |
| iOS 8.0+ jailbroken (`armv7`) | `5.26.1` | **Core** + **Addons** packages from Cydia | Stable (`2.7.4`) |
| iOS 5.1.1 – 7.1.2 jailbroken | `5.26.1` | One legacy package from Cydia | Working (`1.9.5`); `1.9.4` tested on an iPhone 3GS |
| Android 9+ | `119.0.286149` | Patched APK; the SFP client then updates itself | Working |
| iPhone/iPad on iOS 15+, no jailbreak | `119.0.286149` | IPA you build and sign with your own Apple ID | Working; tested on one iPhone so far |

## Join the public server

The iOS tweaks (`2.6.1+`, and the iOS 5–7 package) and the Android client use the community server `fp.idobyte.com` unless you change it. No DNS changes or certificates are needed.

- **iOS (jailbroken):** in Cydia, add the source `http://fp.idobyte.com/repo/` and install **Sims FreePlay Private Core** and **Sims FreePlay Private Addons**. Updates then show up in Cydia. The packages are also on the [releases page](https://github.com/KTMGv5/The-Sims-Freeplay-Custom-Server/releases/latest).
- **Android:** install the APK from `http://fp.idobyte.com/tweak`.

Open the game, tap the **SFP** button and create an account.

The first launch can take **10 minutes or more** while the game downloads and unpacks its content, longer on old devices. Stay on Wi-Fi and leave the game open.

## Run your own server

You need Linux and Python 3.11 or newer.

```bash
git clone https://github.com/KTMGv5/The-Sims-Freeplay-Custom-Server.git
cd The-Sims-Freeplay-Custom-Server
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
```

**Add your game files.** Put your `5.26.1` DLC (`manifest_400` and the `.bin` packs) in `assets/fm-0036/`. To change game rules from the admin page, also put the original `.sb` files in `data/base_sbins/`. `assets/`, `data/` and `certs/` are ignored by git.

**Start it.** `start.sh` uses ports 80, 443 and 53 (DNS), so it needs root. It finds your LAN address, creates a certificate authority on first run and prints the addresses to open.

```bash
sudo ./start.sh                 # run in this terminal
sudo bash install_service.sh    # or install it as a systemd service
```

| Page | Address | Who can open it |
| --- | --- | --- |
| Setup and downloads | `http://<server>/tweak` | Everyone |
| Cydia source | `http://<server>/repo/` | Everyone |
| Admin | `http://<server>/admin` | LAN and VPN only |
| VPN setup (L2TP/IPSec) | `http://<server>/vpn` | LAN and VPN only |

> **Before you put it on the internet:** the admin page has **no login by default**; only the LAN/VPN check protects it. Set `SFP_ADMIN_AUTH_ENABLED=true` in `.env`. Behind a reverse proxy, pass the real client address too, or every visitor looks local. See [Behind a reverse proxy](docs/ARCHITECTURE.md#behind-a-reverse-proxy).

## Connect a device

Replace `<server>` with your server's LAN address. The panel's Settings tab holds the server address on Android and current iPhones; on jailbroken iOS it is in the SFP panel.

### iOS, jailbroken

1. In Cydia, add `http://<server>/repo/` and install Core and Addons. On iOS 5.1.1 – 7.1.2, install the legacy package instead.
2. Open the game, tap **SFP**, set the server to `http://<server>` and sign in.

Setting the server to `http://cdn.skum.eamobile.com` selects the classic DNS mode. The device must then use your server for DNS and trust the Root CA from `http://<server>/tweak`.

### Android

1. Install `sfp-v119-private.apk` from `http://<server>/tweak`.
2. Open the game, tap **SFP**, set the server under **Settings** and sign in under **Account**.

Later client updates come from the server. The game downloads them in the background and uses them after a restart. An update that keeps failing to start is rolled back.

### iPhone or iPad on current iOS

You need a **decrypted** copy of game `119.0.286149`, unpacked so that the folder contains `Payload/`.

```bash
tweak/modern/build.sh
.venv/bin/python tools/build_modern_ipa.py /path/to/unpacked-game data/ios/SFPModern.dylib data/ios/SFP-v119.ipa
```

Install the IPA with a sideloading tool that signs it with your Apple ID. Apps signed with a free Apple ID stop opening after 7 days and have to be installed again. `--bundle-id` gives the app its own id, so it can sit beside the App Store game.

Don't share the IPA: it contains EA's game.

## The SFP panel

Tap the floating **SFP** button in the game. You can drag it out of the way.

On Android and current iPhones the panel has these tabs:

| Tab | What it does |
| --- | --- |
| Home | Points, neighbors and server weather |
| Towns | Keep copies of your town and switch between them, including your town from the old game |
| Rewards | Currency packs (Android only, `dev` and `admin` accounts) |
| Account | Sign in, create an account, change password, sign out |
| Admin | Server controls (`admin` accounts) |
| Settings | Server address, button position and, on Android, crash reports |

**Admin** can set the weather and time of day for everyone or rotate them, start and end events, send announcements, and send gifts and points. It can't change passwords, roles or saves; those stay on the admin page. An account becomes an admin when its role is set there.

**Towns** keeps up to 10 named copies. To switch:

1. If you played since your last upload, upload first: the game's Settings, then The Cloud.
2. In the Towns tab, tap **Use** next to a town. The one it replaces is kept.
3. In the game, open Settings, then The Cloud, choose **Resume Saved Game** and pick **Cloud Save**.

A town from `v5.26.1` works in `v119`, which upgrades it. The admin page can also clone a town to another player, whichever version they use. Moving a `v119` town to `v5.26.1` is only possible there and is untested.

Changing a password signs out the account's other devices.

## What the server does

- **Cloud saves** with separate slots for `v5.26.1` and `v119`, saved towns to switch between, snapshots and automatic backups.
- **Party Boat** between both game versions, so iOS and Android players can visit each other.
- **Live weather**, set by hand or rotated on a schedule. On iOS the town map sky follows it.
- **Game rules** from the admin page: action times, prices, XP, walking speed, locked lots and more.
- **Events, achievements, daily rewards** and a community page at `/community`.
- **Crash and performance reports**, only from players who agreed. They are kept for up to 30 days, and turning reports off deletes them.

## Configuration

Settings are environment variables or lines in `.env`. These are the useful ones; `sfp_server/config.py` has them all.

| Variable | Default | Meaning |
| --- | --- | --- |
| `SFP_DATABASE_URL` | empty | PostgreSQL address. Empty uses SQLite in `data/sfp_server.db` |
| `SFP_ADMIN_AUTH_ENABLED` | `false` | Require a login for the admin page |
| `SFP_PLAYTIME_POINTS_PER_MINUTE` | `10` | Points earned while playing |
| `SFP_PLAYTIME_STARTER_POINTS` | `250` | Points a new account starts with |
| `SFP_ROLLING_BACKUP_INTERVAL_HOURS` | `6` | Time between automatic backups |
| `SFP_ROLLING_BACKUP_KEEP` | `10` | Backups to keep |
| `SFP_ROLLING_BACKUP_MIRROR_DIR` | empty | Second copy of each backup, ideally on another disk |
| `SFP_DIAGNOSTICS_RETENTION_DAYS` | `30` | How long reports are kept |
| `SFP_TLS_PROFILE` | `legacy` | `legacy` allows TLS 1.0 for old iOS, `modern` needs 1.2 |

`start.sh` also reads `SFP_HTTP_PORT`, `SFP_HTTPS_PORT` and `SFP_DNS_IP`. In DNS mode game clients always use port 443, so forward it if you change the HTTPS port.

To move from SQLite to PostgreSQL, see `tools/migrate_sqlite_to_postgres.py --help`.

## Building

```bash
.venv/bin/python -m pytest -q                  # tests

bash tweak/build.sh                            # iOS Core, Addons and legacy packages
.venv/bin/python tools/build_modded_ipa.py --ipa FreePlay-5.26.1.ipa       # 5.26.1 IPA (--lite for devices with little memory)

.venv/bin/python tools/patch_android_apk.py --input-apk FreePlay-v119.apk --output-apk data/android/sfp-v119-private.apk
.venv/bin/python tools/build_android_client.py # client update only, no new APK

tweak/modern/build.sh                          # client for current iPhones
```

- The iOS builds need [Theos](https://theos.dev) in `~/theos`: the `iPhoneOS9.3` SDK for the tweaks, `iPhoneOS10.3` for the current-iPhone client.
- The Android builds need `javac`, `smali`, `baksmali` and an Android SDK (`ANDROID_HOME`). Patching an APK also needs `apktool`.

> Both Android commands write to `data/android/`, which is what a running server hands out. Building there **publishes the client to players**. Use another output path to try something first.

Other tools: `apply_game_tweaks.py` (game rules), `import_assets.py` (check DLC packs), `build_townmap_sky_pack.py` (weather skies) and `preview_staged_dlc.py` (try a DLC update on one device first). Each has `--help`.

## Troubleshooting

| Problem | Try this |
| --- | --- |
| Stuck on the first download | Wait on Wi-Fi with the game open; it can take more than 10 minutes |
| "Admin controls need an HTTPS connection" | Use the server's `https://` address, or connect from the LAN or VPN. Behind a proxy, see [this section](docs/ARCHITECTURE.md#behind-a-reverse-proxy) |
| No Admin tab | Set the account's role to `admin` on the admin page, then reopen the game |
| An old account can't sign in on Android or a current iPhone | Reset its password once on the admin page. Accounts from before `2.6.4` use an older password format |
| Signed out after a password change | Expected on every other device; sign in with the new password |

## License

See [LICENSE](LICENSE). The Sims FreePlay belongs to Electronic Arts. This project isn't affiliated with or endorsed by EA.
