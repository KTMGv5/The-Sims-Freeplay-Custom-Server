# Architecture

How the server and its clients fit together. Setup and daily use are in the [README](../README.md).

## Overview

```mermaid
flowchart LR
  subgraph Clients
    old["Jailbroken iOS<br/>game 5.26.1"]
    droid["Android<br/>game 119"]
    new["Current iPhone<br/>game 119"]
  end
  old & droid & new -->|HTTP or HTTPS| app
  subgraph Server
    app["FastAPI app<br/>sfp_server/app.py"]
    app --> synergy & cloudcell & cdn & private & admin
    private --> db
    cloudcell --> db[("SQLite or<br/>PostgreSQL")]
    cloudcell --> saves["data/saves"]
    cdn --> assets["assets/"]
    admin --> assets & db
  end
```

The game was written to talk to several EA services. The server answers for all of them, and adds its own API under `/private` for accounts, points and the panel.

| Package | Replaces or provides |
| --- | --- |
| `sfp_server/synergy/` | EA Nimble: device ids, service directory, purchases, tracking |
| `sfp_server/cloudcell/` | Firemonkeys Cloudcell: sync protocol, cloud saves, neighbors, time |
| `sfp_server/cdn/` | Download servers: manifests, DLC packs, game data, asset conversion |
| `sfp_server/private/` | Accounts, points, store, panel API, package downloads, Cydia source |
| `sfp_server/admin/` | Admin page and its API |
| `sfp_server/vpn/` | L2TP/IPSec setup page for playing away from home |
| `sfp_server/proxy/`, `tls/` | DNS responder, HTTPS gateway, intercepting proxy, certificate authority |
| `scheduler.py`, `community.py` | Weather rotation, daily rewards, backups; events, achievements, showcase |
| `storage.py`, `db_backend.py` | All database access; one code path for SQLite and PostgreSQL |

`run.py` starts the app with the HTTPS gateway, DNS responder and proxy that the options ask for.

## How game traffic reaches the server

| Way | Used by | Needs on the device |
| --- | --- | --- |
| The client rewrites URLs | All current clients | Nothing but the client |
| DNS points EA's names at the server | iOS `5.26.1` in DNS mode, unmodified games | The server as DNS, and its Root CA |
| HTTP proxy | Debugging | Proxy setting and the Root CA |

With URL rewriting, a request for an EA host becomes `<server address>` plus the original path and query. The server notices that it was called by its own name and returns links on that name; otherwise it returns EA's names, which DNS mode relies on.

The public server stays reachable over plain HTTP because old iOS versions can't verify its certificate chain. Android and current iPhones upgrade it to verified HTTPS. A home server is used exactly as typed.

### Behind a reverse proxy

The server makes two decisions from the connection, so a proxy must report both correctly:

- **Client address.** `/admin` and `/vpn` answer only private addresses. Forward `X-Forwarded-For`; without it every visitor has the proxy's own address, which is private, **and the admin page is open to the internet**. Set `SFP_ADMIN_AUTH_ENABLED=true` as a second barrier.
- **HTTPS.** Changing a password and the in-game admin controls need it. It is recognised from the connection, from `X-Forwarded-Proto: https`, or from Cloudflare's `CF-Visitor` header. The last one matters when Cloudflare reaches nginx over plain HTTP, because nginx then reports `http` for everyone.

The HTTPS check keeps apps from sending credentials in the clear. It isn't proof of who is calling: a client could fake those headers, and would gain nothing, because the token and role are still checked.

## Accounts and permissions

**Passwords.** Clients don't send the typed password. They send PBKDF2-HMAC-SHA1 of it (salt `sfp-login-v1:` plus the lowercase username, 10,000 rounds, 32 bytes, hex). The server hashes that again with a random salt before storing it. The client hash works as a login secret, so it deserves HTTPS too.

Accounts from before `2.6.4` have an older record that the client hash can't be checked against. The server answers `needs_password`; the jailbroken iOS tweaks then send the password once and the record is upgraded. The Android and current-iPhone clients don't do that, so those accounts need one password reset.

**Sessions.** Signing in returns a token, which clients send as `Authorization: Bearer`. It isn't put in URLs, where it would end up in logs. Changing the password replaces it, which signs out every other device. Failed sign-ins and sign-ups are rate limited, and passwords are removed from the traffic log.

**Roles** are `player`, `dev` and `admin`, and are set only on the admin page.

| Surface | Reachable from | Protected by | Can do |
| --- | --- | --- | --- |
| `/admin` | LAN and VPN | Optional login | Everything |
| `/private/admin/*` | Internet | `admin` token and HTTPS (LAN/VPN may use HTTP) | Weather, events, announcements, gifts, points |
| Other `/private/*` | Internet | Account token where needed | The player's own account |

The in-game controls (`private/ingame_admin.py`) are kept small on purpose. They can't change passwords, roles, saves, backups or files, which limits the damage of a stolen admin session. The role is checked on every request; hiding the panel tab is only cosmetic.

## Cloud saves and neighbors

`POST /CC_Sync.php` carries Cloudcell's binary format (`cloudcell/blob.py`), with several requests in one message. `sync.py` handles each one. The important ones are `10509`, which returns an upload address, and `10508`, which returns download addresses.

- Saves are files in `data/saves/<member>/`, with their details in the database. A replaced save is kept as `.bak`.
- Game versions up to `2000` use slot `ios`, newer ones `v119`. One player can have both without either overwriting the other.
- The two versions use different save formats. When a `5.26.1` player visits a `v119` town, `save_compat.py` builds a converted copy. **The neighbor's own save is never changed.**
- `save_editor.py` inspects and edits saves for the admin page and takes a snapshot first.

**Saved towns** (`cloudcell/towns.py`, `/private/towns/*`) are extra copies in `data/saves/<member>/towns/` that the game never writes to: up to 10 named, plus the last 5 made automatically. Loading one puts it into the slot and keeps the town that was there. The admin page's clone works the same way.

- `v119` opens a `5.26.1` file as it is and upgrades the town itself. The other direction goes through `save_compat.py`. It works for neighbor visits but is untested for playing, so the panels don't offer it.
- The game reads the `x-amz-meta-db` header before it downloads a save. It contains the file's MD5, so `build_meta_db_b64` writes a new one whenever the file changed.
- The game also uploads on its own. For an hour, or until the player's device downloads the loaded town, such uploads are kept as automatic copies instead of replacing it. Neighbors download from `<slot>_visit`, which doesn't end that wait.

## Game content

The game downloads content on its own at launch. A manifest lists packs, each named after the MD5 of its file list, and carries a `data_push_id`. A higher id tells devices that something changed.

**Game rules** are binary tables (`.sb`). `cdn/game_tweaks.py` starts from the originals in `data/base_sbins/`, applies the chosen rules, recalculates the checksums, writes the results to `assets/fm-0036/` and raises `data_push_id` in `manifest_400`. Starting from the originals every time means rules don't pile up and can always be reset.

**`v119` content packs.** `v119` also downloads `/sfp/live/<md5>.bin` packs as a town needs them. The name is the MD5 of one of the game's own `dist/assets/asset_list_*.txt` files. They belong in `assets/sfp-live/`. If one is missing, the game keeps asking for it and never finishes loading.

Large folders in `assets/` and `data/ios` can be symlinks to another disk. Restart the server after changing one.

**Newer content on the old game.** `cdn/backport.py`, `converter.py` and `m3g.py` turn `v119` models, textures and text into formats that `5.26.1` can read, and skip items it can't support. `homestore_opt.py` hides repeated color variants from the store without removing them, so saves that use them still load.

**Weather.** The current weather is stored by the server and returned by `/private/world`, `/private/me` and the heartbeat. The admin page, the in-game controls and the scheduler all change the same setting. On `5.26.1` the Addons tweak applies it live. On `v119` the server publishes a small data pack that the game picks up when it next loads or checks in.

## Points and store

A signed-in client sends a heartbeat every minute and earns points for it. The game still believes it is using the App Store or Google Play: the client answers the product list from `/private/store/catalog` with prices in points, and a purchase goes to `/private/store/purchase`. The server sets prices, checks the balance and returns a receipt token. No real store is contacted.

## Clients

### iOS 5.26.1 (`tweak/`)

Cydia Substrate tweaks for `armv7`, without ARC, built by `tweak/build.sh`. Both packages share one version number.

- **Core** (`SFPPrivateCore.m`): redirection, sign-in through Game Center hooks, store, panel, fast buy catalog, full-DLC unlock, crash reporter, and disabling of dead ad and analytics SDKs. It also guards against animations from newer content that use channels this version lacks, which used to corrupt memory.
- **Addons** (`SFPPrivateAddons.m`): fixes for the train station / town map crash and the park animation crashes, plus server weather in lots and on the town map. After two quick crashes at launch it starts without any game hooks.
- **Legacy** (`legacy/`): a separate all-in-one build for iOS 5.1.1 – 7.1.2. Plain stock UI. The fast buy catalog shares its game side (`SFPBuyCatalogGame.h`) with Addons; `legacy/SFPBuyCatalogLite.h` is its simple list. Direct server mode is shared with Core (`SFPServerRedirect.h`), but it repoints the game's own imports instead of patching system functions.

Two rules keep the hooks safe. Every address is compared with the original instructions before it is patched, so another game build is left alone. And weather changes run on the game's own engine thread, because the engine crashes if its scene is touched from the UI thread.

`tools/build_modded_ipa.py` puts the tweaks inside the IPA instead. `--lite` also shrinks textures and drops languages for devices with little memory.

Packages in `data/tweak/` are served as a Cydia source at `/repo/`. Its index is rebuilt when a file changes, so copying a new package there releases it.

### Android 119 (`android-tweak/`)

```mermaid
flowchart LR
  boot["Boot loader<br/>in the APK"] -->|picks| dex["Client dex"]
  dex -->|"after 30 s running"| ok["Marked healthy"]
  dex -->|checks for a newer build| srv["/private/android/client"]
  srv -->|"download, check SHA-256"| next["next.dex"]
  next -->|next launch| boot
```

- `tools/patch_android_apk.py` makes the one-time changes to the APK: URL routing, sign-in and store bridges, network settings, the boot loader and signing.
- The client itself is a separate dex: `smali/` for the older parts and `java/` for the panel, updater and diagnostics. The APK contains one copy, and the server can deliver newer ones without a reinstall.
- `boot/` chooses which copy to load. A downloaded build that fails to reach "healthy" in two launches is marked bad, and the copy in the APK is used again.

The download's checksum comes from the same server as the file, so it catches damaged downloads, not a hostile server. Players trust the server they connect to with code as well as data.

### Current iPhones, 119 (`tweak/modern/`)

`SFPModern.m` is an `arm64` library that `tools/build_modern_ipa.py` adds to the app. Without a jailbreak, the game's signed code can't be patched while it runs, so the library only replaces Objective-C methods:

| Area | What is replaced |
| --- | --- |
| Network | `NSURLSession` and `NSURLConnection` requests to EA hosts; known ad hosts are blocked |
| Sign-in | `GKLocalPlayer` answers with the server account |
| Store | StoreKit 1 product lists, payments and receipts |
| Panel | Added on top of the game's window |

The IPA tool adds one load command in free header space, so no code moves. It drops the old signature and allows plain HTTP for home servers. It refuses an encrypted app, or one that already has the client. The source app is only read.

## Data and backups

| Path | Contents |
| --- | --- |
| `data/sfp_server.db` | SQLite database; unused when `SFP_DATABASE_URL` is set |
| `data/saves/` | Cloud saves |
| `data/backups/` | Automatic backups |
| `data/base_sbins/` | Original game tables |
| `data/tweak/`, `data/android/` | Packages handed to players |
| `data/crashes/`, `data/perf_logs/` | Reports from players who agreed |
| `certs/` | Root CA and host certificates. **Keep `ca.key` private:** devices that trust this CA accept anything it signs |
| `assets/` | Your game files |

None of these are in git.

## Tests

`.venv/bin/python -m pytest -q` runs against temporary folders and SQLite; `tests/conftest.py` keeps it away from a real database. Tests that need game files are skipped when those are missing. Set `SFP_IPA_5261_PATH` to a decrypted `5.26.1` IPA to also check the iOS hooks against the real game.

The tests cover the server, file formats and packaging. They can't show that a client works in the game, so client changes also need a run on a device or emulator. Point it at a separate test server: a client that is signed in to a live server can upload saves to it.
