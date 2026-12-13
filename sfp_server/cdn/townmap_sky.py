"""Town map weather skies for v5.26.1.

The town map has no weather system: it renders one skydome model,
`models/townmap_skydome.m3g`, textured with `texture_town_skydome_day.m3g`.
This module builds weather variants of that sky (night, storm, snow) as DLC:

- a texture per variant, colour-graded from the v119 day sky (`.sba`), and
- a model per variant: a byte copy of the 5.26.1 skydome model whose texture
  reference is renamed in place (same length, so no layout changes).

The iOS tweak swaps the model path at load time (`SFPPrivateAddons`, town map
sky hook on `0x0003a25c`) based on the server's world weather.

Variant codes are exactly 3 characters so the texture name keeps the length
of the stock `day` suffix.
"""

from __future__ import annotations

from PIL import Image, ImageChops, ImageEnhance, ImageOps

from .converter import encode_im3m3g_texture

STOCK_TEXTURE_NAME = b"texture_town_skydome_day.m3g"
MODEL_PATH = "/published/models/townmap_skydome_{code}.m3g"
TEXTURE_PATH = "/published.texture_pvrtc/textures/texture_town_skydome_{code}.m3g"
SKY_TEXTURE_DIM = 1024  # matches the stock 5.26.1 texture (PVRTC 4bpp, 1024x1024)

# code -> human label; codes must stay 3 chars (see module docstring)
SKY_VARIANTS: dict[str, str] = {
    "ngt": "night",
    "stm": "storm",
    "snw": "snow",
}


def _tint(img: Image.Image, r: float, g: float, b: float) -> Image.Image:
    red, green, blue = img.split()
    return Image.merge(
        "RGB",
        (
            red.point(lambda v: min(255, int(v * r))),
            green.point(lambda v: min(255, int(v * g))),
            blue.point(lambda v: min(255, int(v * b))),
        ),
    )


def _grade_night(rgb: Image.Image) -> Image.Image:
    out = ImageEnhance.Color(rgb).enhance(0.55)
    out = ImageEnhance.Brightness(out).enhance(0.30)
    return _tint(out, 0.75, 0.85, 1.35)


def _grade_storm(rgb: Image.Image) -> Image.Image:
    out = ImageEnhance.Color(rgb).enhance(0.25)
    out = ImageEnhance.Brightness(out).enhance(0.58)
    out = ImageEnhance.Contrast(out).enhance(0.85)
    return _tint(out, 0.92, 0.96, 1.06)


def _grade_snow(rgb: Image.Image) -> Image.Image:
    red, green, blue = rgb.split()
    # Land mask: pixels where green clearly dominates red and blue (grass, trees)
    land = ImageChops.subtract(green, ImageChops.lighter(red, blue), scale=1.0, offset=0)
    land = land.point(lambda v: 255 if v > 12 else int(v * 255 / 12))
    snow = ImageOps.grayscale(rgb).point(lambda v: min(255, 150 + int(v * 0.45))).convert("RGB")
    snow = _tint(snow, 0.97, 0.99, 1.04)
    overcast = ImageEnhance.Color(rgb).enhance(0.45)
    overcast = ImageEnhance.Brightness(overcast).enhance(1.08)
    overcast = _tint(overcast, 0.96, 0.98, 1.02)
    return Image.composite(snow, overcast, land)


_GRADERS = {"ngt": _grade_night, "stm": _grade_storm, "snw": _grade_snow}


def grade_sky(day: Image.Image, code: str) -> Image.Image:
    """Return the `code` weather variant of the day sky, keeping its alpha."""
    if code not in _GRADERS:
        raise ValueError(f"Unknown sky variant {code!r}")
    rgba = day.convert("RGBA")
    graded = _GRADERS[code](rgba.convert("RGB")).convert("RGBA")
    graded.putalpha(rgba.getchannel("A"))
    return graded


def patch_skydome_model(model: bytes, code: str) -> bytes:
    """Rename the texture reference inside the stock skydome model to the `code` variant."""
    if len(code) != 3:
        raise ValueError("Variant codes must be 3 characters")
    if model.count(STOCK_TEXTURE_NAME) != 1:
        raise ValueError("Stock skydome model does not reference texture_town_skydome_day.m3g exactly once")
    new_name = STOCK_TEXTURE_NAME.replace(b"_day.", f"_{code}.".encode())
    assert len(new_name) == len(STOCK_TEXTURE_NAME)
    return model.replace(STOCK_TEXTURE_NAME, new_name)


def build_townmap_sky_assets(stock_model: bytes, day_sky: Image.Image) -> list[tuple[str, bytes]]:
    """Build `(datapush_path, bytes)` for every variant's model and texture."""
    assets: list[tuple[str, bytes]] = []
    for code in SKY_VARIANTS:
        tex = encode_im3m3g_texture(grade_sky(day_sky, code), mode="pvrtc4", max_dim=SKY_TEXTURE_DIM)
        assets.append((TEXTURE_PATH.format(code=code), tex))
        assets.append((MODEL_PATH.format(code=code), patch_skydome_model(stock_model, code)))
    return assets
