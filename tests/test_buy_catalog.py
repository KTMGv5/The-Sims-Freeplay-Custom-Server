from __future__ import annotations

import gzip
import json
from pathlib import Path

import pytest

from sfp_server.cdn.buy_catalog import BuyCatalogCache

_CDN = Path(__file__).resolve().parent.parent / "assets" / "fm-0036"


@pytest.mark.skipif(not (_CDN / "datapush_dlc_events.txt").is_file(), reason="live DataPush pack not present")
def test_buy_catalog_has_names_and_prices_from_live_pack() -> None:
    gz, etag, count = BuyCatalogCache(_CDN).get()
    cat = json.loads(gzip.decompress(gz))
    assert count == len(cat["items"]) > 1000
    assert etag.startswith('"')
    names = {c["bit"]: c["name"] for c in cat["categories"]}
    assert names[8] == "Living" and names[9] == "Lighting" and names[5] == "Dining"
    unresolved = [k for k, v in cat["items"].items() if v["n"].startswith("STRING_")]
    assert len(unresolved) < 20
    priced = [v for v in cat["items"].values() if v.get("s") or v.get("lp") or v.get("sp")]
    assert len(priced) > count // 2


@pytest.mark.skipif(not (_CDN / "datapush_dlc_events.txt").is_file(), reason="live DataPush pack not present")
def test_buy_catalog_includes_build_mode_surfaces() -> None:
    cat = json.loads(gzip.decompress(BuyCatalogCache(_CDN).get()[0]))
    wp = cat["items"]["WALL_WALLPAPER_04"]
    assert wp == {"n": "Bamboo Wallpaper", "st": 1, "s": 100, "lvl": 17}
    assert "ABSTRACT_SURFACE_FLOOR" not in cat["items"]
    assert sum(1 for v in cat["items"].values() if "st" in v) > 1900


def test_surface_thumbnail_crops_like_the_game() -> None:
    from PIL import Image

    from sfp_server.cdn.buy_thumbs import surface_thumbnail

    img = Image.new("RGBA", (256, 256), (255, 0, 0, 255))
    img.paste((0, 0, 255, 255), (0, 128, 128, 256))   # lower-left quadrant: roof tiles
    img.paste((0, 255, 0, 255), (0, 0, 128, 128))     # upper-left quadrant: pool paving
    roof = surface_thumbnail(img, 3)
    assert roof.size == (128, 128) and roof.getpixel((64, 64)) == (0, 0, 255, 255)
    pool = surface_thumbnail(img, 4)
    assert pool.getpixel((64, 64)) == (0, 255, 0, 255)
    assert surface_thumbnail(img, 2).size == (160, 160)


@pytest.mark.skipif(
    not (_CDN.parent / "data-rip" / "published.texture_astc" / "textures" / "7" / "texture_wall_wallpaper_04.sba").is_file(),
    reason="surface textures not present",
)
def test_buy_thumb_route_serves_surface_png(tmp_path: Path) -> None:
    from fastapi.testclient import TestClient

    from sfp_server.app import create_app
    from sfp_server.config import ServerSettings

    cfg = ServerSettings(data_dir=tmp_path / "data", assets_dir=_CDN.parent, certs_dir=tmp_path / "certs")
    with TestClient(create_app(cfg)) as client:
        r = client.get("/private/buy-thumb/WALL_WALLPAPER_04.png")
        assert r.status_code == 200 and r.headers["content-type"] == "image/png"
        assert r.content.startswith(b"\x89PNG")
        assert (tmp_path / "data" / "buy_thumbs" / "WALL_WALLPAPER_04.png").is_file()
        assert client.get("/private/buy-thumb/NOT_A_SURFACE.png").status_code == 404
        assert client.get("/private/buy-thumb/a.b.png").status_code == 404


@pytest.mark.skipif(not (_CDN / "datapush_dlc_events.txt").is_file(), reason="live DataPush pack not present")
def test_buy_catalog_route_serves_gzip_and_304(tmp_path: Path) -> None:
    from fastapi.testclient import TestClient

    from sfp_server.app import create_app
    from sfp_server.config import ServerSettings

    cfg = ServerSettings(data_dir=tmp_path / "data", assets_dir=_CDN.parent, certs_dir=tmp_path / "certs")
    with TestClient(create_app(cfg)) as client:
        r = client.get("/private/buy-catalog")
        assert r.status_code == 200
        assert "Living" in r.text  # TestClient decodes gzip
        r2 = client.get("/private/buy-catalog", headers={"If-None-Match": r.headers["etag"]})
        assert r2.status_code == 304


def test_ios_buy_catalog_hook_prologues_match_real_binary() -> None:
    import os
    import re
    import struct
    import zipfile

    src = (Path(__file__).resolve().parent.parent / "tweak" / "SFPBuyCatalogGame.h").read_text(encoding="utf-8")
    defines = {m.group(1): int(m.group(2), 16) for m in re.finditer(r"#define (SFP_(?:BUY|THUMB)_\w+_ADDR)\s+0x([0-9a-fA-F]+)UL", src)}
    checks = [
        (defines[m.group(1)], [int(m.group(i), 16) for i in range(2, 6)])
        for m in re.finditer(r"SFPVerifyWords4\(slide \+ (SFP_(?:BUY|THUMB)_\w+_ADDR),\s*0x(\w+)U,\s*0x(\w+)U,\s*0x(\w+)U,\s*0x(\w+)U\)", src)
    ]
    assert len(checks) == 29   # 21 catalog + 2 iPhone refresh + 6 thumbnail
    assert defines["SFP_THUMB_RTT_END_ADDR"] == 0x286F00
    # The buy populate (not the inventory one at 0x4ac368) is hooked, and the stock populate
    # always runs; the enumerator hook only empties the card vector it returns.
    assert defines["SFP_BUY_POPULATE_ADDR"] == 0x4AA678
    assert defines["SFP_BUY_ENUM_ADDR"] == 0x4AB720
    assert "sOrigBuyPopulate(list, mask, flag);" in src
    assert "out[1] = out[0];" in src
    addons_src = (Path(__file__).resolve().parent.parent / "tweak" / "SFPPrivateAddons.m").read_text(encoding="utf-8")
    assert '#import "SFPBuyCatalog.h"' in addons_src
    assert "SFPBuyCatalogTick();\n    if (sOrigGameTick) sOrigGameTick(appEngine);" in addons_src

    # iPhone: the stock refresh would throw the player out of the category after each placement.
    assert defines["SFP_BUY_PHONE_REFRESH_ADDR"] == 0x494480
    # iOS 5-7 uses the same game side with its own plain list, and has no perf graph or Dev Lab.
    legacy = Path(__file__).resolve().parent.parent / "tweak" / "legacy"
    legacy_src = (legacy / "SFPPrivateLegacy.m").read_text(encoding="utf-8")
    lite_src = (legacy / "SFPBuyCatalogLite.h").read_text(encoding="utf-8")
    assert '#import "SFPBuyCatalogLite.h"' in legacy_src
    assert "SFPInstallBuyCatalogHooks(slide, hookFn)" in legacy_src
    assert "SFPBuyCatalogTick();\n    if (sOrigGameTick) {" in legacy_src
    assert '#import "../SFPBuyCatalogGame.h"' in lite_src
    for gone in ("UICollectionViewCell", "CAGradientLayer", "SFPPerfGraphView", "SFPDevLabViewController"):
        assert gone not in legacy_src and gone not in lite_src

    ipa = os.environ.get("SFP_IPA_5261_PATH")
    if not ipa or not Path(ipa).is_file():
        pytest.skip("SFP_IPA_5261_PATH not set")
    with zipfile.ZipFile(ipa) as zf:
        name = next(n for n in zf.namelist() if n.endswith(".app/SIMS3_UNIVERSAL"))
        data = zf.read(name)
    segs = []
    ncmds = struct.unpack_from("<I", data, 16)[0]
    off = 28
    for _ in range(ncmds):
        cmd, size = struct.unpack_from("<II", data, off)
        if cmd == 1:
            segs.append(struct.unpack_from("<IIII", data, off + 24))
        off += size
    for addr, words in checks:
        seg = next(s for s in segs if s[0] <= addr < s[0] + s[3])
        assert list(struct.unpack_from("<4I", data, seg[2] + addr - seg[0])) == words, hex(addr)


_THUMB_PACK = (
    _CDN.parent / "119.0.286149 (android)" / "cache" / "published" / "texturepacks_thumbnails" / "objects_buildmode.sb"
)


@pytest.mark.skipif(not _THUMB_PACK.is_file(), reason="thumbnail texture packs not present")
def test_object_icons_come_from_texture_packs_right_side_up(tmp_path: Path) -> None:
    from PIL import Image
    import io

    from sfp_server.cdn.buy_thumbs import ObjectIcons, SurfaceThumbs

    icons = ObjectIcons(_CDN.parent)
    ids = icons.object_ids()
    # These never render on the device (the game shows the prebuilt icon instead).
    assert {"OBJECT_DUCK_POND", "OBJECT_LAMP_BAMBOO", "OBJECT_CHRISTMAS_NORTH_POLE"} <= ids
    assert "OBJECT_BED_CHEAP" not in ids
    png = SurfaceThumbs(_CDN.parent, tmp_path, icons=icons).png("OBJECT_DUCK_POND")
    img = Image.open(io.BytesIO(png)).convert("RGBA")
    assert img.size == (85, 85)
    # The trimmed sprite is 85x65: the empty rows are restored, and the pond is not upside down
    # (its water sits in the middle rows, with transparent margin top and bottom).
    assert img.getpixel((42, 1))[3] == 0 and img.getpixel((42, 42))[3] > 0
    cat = json.loads(gzip.decompress(BuyCatalogCache(_CDN, icon_ids=icons.object_ids).get()[0]))
    assert cat["items"]["OBJECT_DUCK_POND"].get("ic") == 1
    assert "ic" not in cat["items"]["OBJECT_BED_CHEAP"]


def test_placeholder_names_become_readable() -> None:
    from sfp_server.cdn.buy_catalog import display_name

    strings = {"S_GOOD": "Achey Breaky Bed", "S_FIX": "*FIXME* string_x"}
    assert display_name("OBJECT_BED_CHEAP", "S_GOOD", strings) == "Achey Breaky Bed"
    assert display_name("WALL_INTERIOR_TILE_META_05", "S_FIX", strings) == "Olive Faded Stucco Interior"
    assert display_name("OBJECT_SHOWGROUNDS_TRICKS_AREA", "STRING_MISSING", strings) == "Showgrounds Tricks Area"
    assert display_name("OBJECT_X_Y", "S_FIX", strings) == "X Y"


@pytest.mark.skipif(not (_CDN / "datapush_dlc_models.txt").is_file(), reason="DLC model pack not present")
def test_server_draws_objects_the_game_cannot(tmp_path: Path) -> None:
    import io

    from PIL import Image

    from sfp_server.cdn.buy_thumbs import ObjectIcons, SurfaceThumbs

    icons = ObjectIcons(_CDN.parent)
    thumbs = SurfaceThumbs(_CDN.parent, tmp_path, icons=icons)
    for tid in ("OBJECT_OWL_ON_PERCH", "OBJECT_GUITAR", "OBJECT_AUTONOMOUS_TEDDYBEAR"):
        data = thumbs.png(tid)
        assert data and data.startswith(b"\x89PNG"), tid
        img = Image.open(io.BytesIO(data)).convert("RGBA")
        opaque = sum(1 for a in img.getchannel("A").getdata() if a > 0)
        assert img.size == (160, 160) and 0.1 < opaque / (160 * 160) < 0.95, (tid, opaque)
