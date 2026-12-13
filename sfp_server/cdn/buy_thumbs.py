"""Pictures of build-mode surfaces (floors, walls, roofs...) for the tweak's native catalog.

In the game a surface's thumbnail is just its texture (SurfaceThumbnailProvider loads it;
roofs and pool paving show one quadrant), so unlike objects there is nothing to render on
the device. The server decodes the same texture from the Android ASTC `.sba` files and
serves a small PNG, cached on disk.
"""

from __future__ import annotations

import io
import re
import threading
from pathlib import Path

from PIL import Image

from sfp_server.cdn.buy_catalog import EVENTS_LIST_NAME, _SURFACES, read_pack_entries, surface_rows
from sfp_server.cdn.converter import decode_sba_to_pil

THUMB_PX = 160
_ID_RE = re.compile(r"^[A-Za-z0-9_\-]{1,96}$")
_ROOF, _POOL_PAVING = 3, 4
_TEXTURE_ROOTS = (
    "data-rip/published.texture_astc/textures",
    "119.0.286149 (android)/cache/published.texture_astc/textures",
    "119.0.286149 (iOS)/Payload/SIMS3_UNIVERSAL.app/published.texture_astc/textures",
)


def surface_thumbnail(img: Image.Image, surface_type: int, px: int = THUMB_PX) -> Image.Image:
    """Crop like the game and fit in `px`.

    The game's crop offsets are in GL texture space (origin bottom-left): roofs use the lower-left
    quadrant (the plain tiles; the rest of the atlas is ridges and edges), pool paving the upper-left.
    """
    w, h = img.size
    if surface_type == _ROOF:
        img = img.crop((0, h // 2, w - w // 2, h))
    elif surface_type == _POOL_PAVING:
        img = img.crop((0, 0, w - w // 2, h - h // 2))
    img = img.convert("RGBA")
    img.thumbnail((px, px), Image.LANCZOS)
    return img


class SurfaceThumbs:
    def __init__(self, assets_dir: Path, cache_dir: Path) -> None:
        self._assets = assets_dir
        self._cache = cache_dir
        self._lock = threading.Lock()
        self._rows: dict[str, dict] | None = None
        self._tex: dict[str, Path] | None = None

    def _load(self) -> None:
        if self._rows is not None:
            return
        raw = read_pack_entries(self._assets / "fm-0036" / EVENTS_LIST_NAME, {_SURFACES})
        self._rows = {r["surfaceid"]: r for r in surface_rows(raw[_SURFACES])} if _SURFACES in raw else {}
        tex: dict[str, Path] = {}
        for rel in _TEXTURE_ROOTS:
            root = self._assets / rel
            if root.is_dir():
                for p in root.rglob("texture_*.sba"):
                    tex.setdefault(p.stem[len("texture_"):].lower(), p)
        self._tex = tex

    def png(self, surface_id: str) -> bytes | None:
        """PNG bytes for `surface_id`, or None when it is unknown or has no texture."""
        if not _ID_RE.match(surface_id):
            return None
        cached = self._cache / f"{surface_id}.png"
        if cached.is_file():
            return cached.read_bytes()
        with self._lock:
            self._load()
            row = (self._rows or {}).get(surface_id)
            if not row:
                return None
            name = (row.get("thumbnail_override") or row.get("texture") or "").lower()
            path = (self._tex or {}).get(name)
        if path is None:
            return None
        img = surface_thumbnail(decode_sba_to_pil(path.read_bytes()), int(row.get("type") or 0))
        buf = io.BytesIO()
        img.save(buf, "PNG", optimize=True)
        data = buf.getvalue()
        self._cache.mkdir(parents=True, exist_ok=True)
        tmp = cached.with_suffix(".tmp")
        tmp.write_bytes(data)
        tmp.replace(cached)
        return data
