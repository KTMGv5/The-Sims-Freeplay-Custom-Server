"""Plugin registry after the 2.6.0 slim-down: Addons only, generic drop-ins, retired plugins pruned."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from sfp_server.app import create_app
from sfp_server.config import ServerSettings
from sfp_server.scheduler import scan_plugins_on_disk

_RETIRED = ("quicktown", "freecam", "atmosphere", "buildqol", "soundpack")


def test_plugin_registry_is_addons_plus_drop_ins_and_prunes_retired(tmp_path: Path) -> None:
    cfg = ServerSettings(
        data_dir=tmp_path / "data",
        assets_dir=tmp_path / "assets",
        certs_dir=tmp_path / "certs",
        routing_mode="multi_domain",
    )
    cfg.ensure_dirs()
    (cfg.tweak_dir / "sfp-private-addons.deb").write_bytes(b"!<arch>\naddons")
    # A database from an older server still lists the retired 2.4 plugin suite
    for name in _RETIRED:
        (cfg.plugins_dir / f"sfp-plugin-{name}.deb").write_bytes(b"!<arch>\nold")
    (cfg.plugins_dir / "my-mod.deb").write_bytes(b"!<arch>\nmine")

    app = create_app(cfg)
    with TestClient(app) as client:
        ids = {p["plugin_id"] for p in client.get("/admin/plugins").json()["plugins"]}
        assert {"com.sfp.plugin.addons", "com.sfp.plugin.my-mod"} <= ids
        assert {f"com.sfp.plugin.{n}" for n in _RETIRED} <= ids

        for name in _RETIRED:
            (cfg.plugins_dir / f"sfp-plugin-{name}.deb").unlink()
        scan_plugins_on_disk(app.state.storage, cfg)
        ids = {p["plugin_id"] for p in client.get("/admin/plugins").json()["plugins"]}
        assert ids == {"com.sfp.plugin.addons", "com.sfp.plugin.my-mod"}

        addons = next(p for p in client.get("/admin/plugins").json()["plugins"] if p["plugin_id"] == "com.sfp.plugin.addons")
        assert "weather" in addons["description"]
        r = client.get("/tweak/plugins/my-mod.deb")
        assert r.status_code == 200 and r.content == b"!<arch>\nmine"
        assert client.get("/tweak/plugins/sfp-plugin-freecam.deb").status_code == 404
        # The music/jukebox endpoints went with the SoundPack plugin
        assert client.get("/private/soundpacks").status_code == 404
        assert client.get("/tweak/plugins/music/LoFi_Town.mp3").status_code == 404


def test_ios_tweak_is_core_plus_slim_addons_only() -> None:
    tweak_dir = Path(__file__).resolve().parent.parent / "tweak"
    addons_src = (tweak_dir / "SFPPrivateAddons.m").read_text(encoding="utf-8")
    build_sh = (tweak_dir / "build.sh").read_text(encoding="utf-8")

    assert not (tweak_dir / "plugins").exists()
    assert "build_dynamic_plugin" not in build_sh
    assert "PLUGINS_OUT_DIR" not in build_sh
    # Cydia removes the old plugins when the new Addons is installed
    assert "Conflicts: " + ", ".join(f"com.sfp.plugin.{n}" for n in _RETIRED) in build_sh

    # Only the essentials: no FPS pacer, GL scaler, perf graph, profiler, dev lab, I/O tap
    for gone in (
        "CADisplayLink",
        "presentRenderbuffer",
        "SFPPerfGraphView",
        "thread_get_state",
        "SFPDevLabViewController",
        "CFReadStream",
        "registerEngineBridgeWithSetter:",
        "registerNetworkTap",
        "SFPTheme.h",
    ):
        assert gone not in addons_src, gone
    for kept in (
        "sfp_TownMapFloodFill",
        "sfp_RigEntryCopy",
        "sfp_GetLotWeather",
        "registerWorldPayloadHandler:",
        "kSFPPrefBootStrikes",
        "sfp_LoadModel",
    ):
        assert kept in addons_src, kept


def test_setup_page_points_players_at_the_public_server(tmp_path: Path) -> None:
    cfg = ServerSettings(
        data_dir=tmp_path / "data",
        assets_dir=tmp_path / "assets",
        certs_dir=tmp_path / "certs",
        routing_mode="multi_domain",
    )
    cfg.ensure_dirs()
    (cfg.tweak_dir / "sfp-private-core.deb").write_bytes(b"!<arch>\ncore")
    (cfg.tweak_dir / "sfp-private-addons.deb").write_bytes(b"!<arch>\naddons")
    app = create_app(cfg)
    with TestClient(app) as client:
        public = client.get("/tweak", headers={"host": "fp.idobyte.com"}).text
        lan = client.get("/tweak", headers={"host": "192.168.2.120"}).text
    for page in (public, lan):
        assert "http://fp.idobyte.com" in page
        assert "/tweak/sfp-private-core.deb" in page and "/tweak/sfp-private-addons.deb" in page
        # Retired content: plugin list, 60 FPS / Dev Lab blurbs, raw dylib links
        for gone in ("Optional Dynamic Plugins", "60 FPS", "Dev Lab", "SFPPrivateAddons.dylib", "Point Wi-Fi DNS"):
            assert gone not in page, gone
    # Own-server hint: this server's address on the LAN, GitHub on the public host
    assert "<code>http://192.168.2.120</code>" in lan
    assert "<code>http://fp.idobyte.com</code> (this server)" not in public
    assert "github.com/KTMGv5/The-Sims-Freeplay-Private-Server" in public
    # Certificate / VPN links only make sense on the home network
    assert 'href="/vpn"' in lan and 'href="/profile.mobileconfig"' in lan
    assert 'href="/vpn"' not in public and 'href="/profile.mobileconfig"' not in public
