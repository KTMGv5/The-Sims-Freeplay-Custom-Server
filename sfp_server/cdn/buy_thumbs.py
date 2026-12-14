"""Pictures the device cannot render, for the tweak's native buy catalog.

* Build-mode surfaces (floors, walls, roofs...): in the game a surface's thumbnail is just its
  texture (SurfaceThumbnailProvider loads it; roofs and pool paving show one quadrant). The
  server decodes the same texture from the Android ASTC `.sba` files.
* Objects with an `inventory_icon_path`: the game shows that prebuilt icon (a sprite in a
  `texturepacks_*` atlas) instead of rendering the model, so the render capture never fires.
* Objects with neither (and whose model the game fails to draw, e.g. the Imperial Barn Owl):
  the server draws the model itself (`model_thumb`).

Both are served as small PNGs and cached on disk.
"""

from __future__ import annotations

import io
import re
import struct
import threading
from pathlib import Path

from PIL import Image

from sfp_server.cdn.backport import SbinDoc, parse_sbin_chunks
from sfp_server.cdn.buy_catalog import EVENTS_LIST_NAME, _OBJECTS, _SURFACES, read_pack_entries, surface_rows
from sfp_server.cdn.model_thumb import render_model_thumbnail
from sfp_server.cdn.pack import parse_asset_list_bytes
from sfp_server.cdn.converter import (
    SBIN_V4_UNCOMPRESSED_BARG_PREFIX,
    decode_lz4_indexed8_to_pil,
    decode_sba_to_pil,
)

THUMB_PX = 160
_ID_RE = re.compile(r"^[A-Za-z0-9_\-]{1,96}$")
_ROOF, _POOL_PAVING = 3, 4
_PACK_ROOTS = (
    "data-rip/published",
    "119.0.286149 (android)/cache/published",
    "119.0.286149 (iOS)/Payload/SIMS3_UNIVERSAL.app/published",
)
_PACK_DIRS = ("texturepacks_thumbnails", "texturepacks_ui", "texturepacks_universal")
_MAX_PACK_BYTES = 20_000_000
# Per-object camera for model renders (default: three-quarter view of the whole model).
_MODEL_RENDER_OPTS: dict[str, dict] = {
    "OBJECT_OWL_ON_PERCH": {"skinned_only": True, "yaw": 25.0, "pitch": 15.0},
    # A CAS character (cas_livingteddybear.sb) with no `mesh` of its own: same bear as the toy.
    "OBJECT_AUTONOMOUS_TEDDYBEAR": {"mesh": "object_teddybear.m3g", "yaw": 20.0, "pitch": 15.0},
}
_MODEL_ROOTS = ("data-rip/published/models", "119.0.286149 (android)/cache/published/models")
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


class _TexturePack:
    """Box lookup in one `SBIN v4` TexturePack; atlases decoded on demand."""

    def __init__(self, raw: bytes) -> None:
        ver, chunks = parse_sbin_chunks(raw)
        if ver != 4:
            raise ValueError("not a v4 texture pack")
        ch = {c.tag: c.payload for c in chunks}
        self.strs = [ch[b"CDAT"][o : o + n].decode("utf-8", "replace") for o, n in struct.iter_unpack("<II", ch[b"CHDR"])]
        self.ohdr, self.data, self.bulk, self.barg = ch[b"OHDR"], ch[b"DATA"], ch[b"BULK"], ch[b"BARG"]
        fmts: list[str] = []
        for ni, oi in struct.iter_unpack("<II", ch.get(b"ENUM", b"")):
            if self.strs[ni] == "ImageFormatType":
                o = self._off(oi)
                _t, cnt = struct.unpack_from("<II", self.data, o)
                fmts = [self.strs[i] for i in struct.unpack_from(f"<{cnt}H", self.data, o + 8)]
        self.fmts = fmts
        _si, _v, boxes = struct.unpack_from("<HII", self.data, self._off(1))
        bo = self._off(boxes)
        _t, cnt = struct.unpack_from("<II", self.data, bo)
        self.boxes: dict[str, int] = {}
        for bid in struct.unpack_from(f"<{cnt}I", self.data, bo + 8):
            ni = struct.unpack_from("<I", self.data, self._off(bid) + 2)[0]
            self.boxes.setdefault(self.strs[ni].lower(), bid)
        self._atlases: dict[int, Image.Image] = {}

    def _off(self, oid: int) -> int:
        return struct.unpack_from("<I", self.ohdr, oid * 4)[0] >> 3

    def _rect(self, oid: int) -> tuple[int, int, int, int] | None:
        return None if oid == 0xFFFFFFFF else struct.unpack_from("<IIII", self.data, self._off(oid) + 2)

    def sprite(self, name: str) -> Image.Image | None:
        bid = self.boxes.get(name.lower())
        if bid is None:
            return None
        _si, _n, _cs, sw, sh, src_id, img_id, dst_id = struct.unpack_from("<HIIIIIII", self.data, self._off(bid))
        if img_id == 0xFFFFFFFF:
            return None
        _isi, fmt_i, bidx, iw, ih = struct.unpack_from("<HIIII", self.data, self._off(img_id))
        atlas = self._atlases.get(bidx)
        if atlas is None:
            bo, bs = struct.unpack_from("<II", self.bulk, bidx * 8)
            blob = self.barg[bo : bo + bs]
            if blob[:16] == SBIN_V4_UNCOMPRESSED_BARG_PREFIX:
                blob = blob[16:]
            fmt = self.fmts[fmt_i] if 0 <= fmt_i < len(self.fmts) else ""
            if fmt == "LZ4_Indexed8":
                atlas = decode_lz4_indexed8_to_pil(blob, iw, ih)
            elif fmt == "RGBA" and len(blob) >= iw * ih * 4:
                atlas = Image.frombytes("RGBA", (iw, ih), blob[: iw * ih * 4])
            elif fmt in ("PNG", "JPEG"):
                atlas = Image.open(io.BytesIO(blob)).convert("RGBA")
            else:
                return None
            # Rects are in GL texture space (origin bottom-left).
            atlas = atlas.transpose(Image.FLIP_TOP_BOTTOM)
            self._atlases[bidx] = atlas
        dst = self._rect(dst_id) or (0, 0, atlas.width, atlas.height)
        dx, dy, dw, dh = dst
        piece = atlas.crop((dx, dy, dx + dw, dy + dh))
        src = self._rect(src_id)
        if not src or sw <= 0 or sh <= 0:
            return piece
        sx, sy, _w, _h = src
        canvas = Image.new("RGBA", (sw, sh), (0, 0, 0, 0))
        canvas.paste(piece, (sx, sh - sy - dh))   # trimmed piece back into the full icon
        return canvas


class ObjectIcons:
    """Prebuilt object icons (`inventory_icon_path`) found in the game's texture packs."""

    def __init__(self, assets_dir: Path) -> None:
        self._assets = assets_dir
        self._lock = threading.Lock()
        self._where: dict[str, Path] | None = None
        self._icons: dict[str, str] | None = None   # typeid -> icon path (lowercase)
        self._meshes: dict[str, str] = {}             # typeid -> model file name
        self._packs: dict[Path, _TexturePack] = {}

    def _index(self) -> None:
        if self._where is not None:
            return
        where: dict[str, Path] = {}
        for root in _PACK_ROOTS:
            for sub in _PACK_DIRS:
                d = self._assets / root / sub
                if not d.is_dir():
                    continue
                for p in sorted(d.glob("*.sb")):
                    if p.stat().st_size > _MAX_PACK_BYTES:
                        continue
                    try:
                        names = _TexturePack(p.read_bytes()).boxes
                    except (ValueError, KeyError, struct.error):
                        continue
                    for n in names:
                        where.setdefault(n, p)
        icons: dict[str, str] = {}
        raw = read_pack_entries(self._assets / "fm-0036" / EVENTS_LIST_NAME, {_OBJECTS})
        if _OBJECTS in raw:
            doc = SbinDoc(raw[_OBJECTS])
            si = doc.struct_idx_by_name["ObjectType"]
            arr, _ = doc.find_root_array_oid("object_types")
            for oid in doc.read_obj_ref_array_oids(arr):
                off, _ot, _nxt = doc.obj_bounds(oid)
                r = doc.read_fields_at(si, off + 2)
                path = (r.get("inventory_icon_path") or "").lower()
                if r.get("typeid") and path in where:
                    icons[r["typeid"]] = path
                if r.get("typeid") and (r.get("mesh") or "").endswith(".m3g"):
                    self._meshes[r["typeid"]] = r["mesh"]
        self._where, self._icons = where, icons

    def object_ids(self) -> set[str]:
        with self._lock:
            self._index()
            return set(self._icons or {})

    def mesh(self, typeid: str) -> str:
        with self._lock:
            self._index()
            return self._meshes.get(typeid, "")

    def image(self, typeid: str) -> Image.Image | None:
        with self._lock:
            self._index()
            path = (self._icons or {}).get(typeid)
            if not path:
                return None
            pack_path = (self._where or {})[path]
            pack = self._packs.get(pack_path)
            if pack is None:
                pack = self._packs[pack_path] = _TexturePack(pack_path.read_bytes())
            return pack.sprite(path)


class SurfaceThumbs:
    def __init__(self, assets_dir: Path, cache_dir: Path, icons: ObjectIcons | None = None) -> None:
        self._assets = assets_dir
        self._icons = icons
        self._cache = cache_dir
        self._lock = threading.Lock()
        self._rows: dict[str, dict] | None = None
        self._tex: dict[str, Path] | None = None
        self._models: dict[str, tuple[Path, str]] | None = None   # file name -> (DataPush list, pack path)
        self._no_model: set[str] = set()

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
            name = (row.get("thumbnail_override") or row.get("texture") or "").lower() if row else ""
            path = (self._tex or {}).get(name)
        if row and path is not None:
            img = surface_thumbnail(decode_sba_to_pil(path.read_bytes()), int(row.get("type") or 0))
        else:
            icon = self._icons.image(surface_id) if self._icons else None
            if icon is not None:
                img = icon.convert("RGBA")
                img.thumbnail((THUMB_PX, THUMB_PX), Image.LANCZOS)
            else:
                img = self._render_model(surface_id)
                if img is None:
                    return None
        buf = io.BytesIO()
        img.save(buf, "PNG", optimize=True)
        data = buf.getvalue()
        self._cache.mkdir(parents=True, exist_ok=True)
        tmp = cached.with_suffix(".tmp")
        tmp.write_bytes(data)
        tmp.replace(cached)
        return data

    def _model_bytes(self, name: str) -> bytes | None:
        """The 5.26.1 DataPush copy of a model file, else an extracted v119 copy."""
        if self._models is None:
            models: dict[str, tuple[Path, str]] = {}
            for lst in sorted((self._assets / "fm-0036").glob("*.txt")):
                try:
                    manifest = parse_asset_list_bytes(lst.read_bytes(), name=lst.name)
                except (ValueError, struct.error):
                    continue
                for e in manifest.entries:
                    if e.path.startswith("/published/models/") and e.path.endswith(".m3g"):
                        models.setdefault(e.path.rsplit("/", 1)[-1], (lst, e.path))
            self._models = models
        hit = self._models.get(name)
        if hit is not None:
            data = read_pack_entries(hit[0], {hit[1]}).get(hit[1])
            if data:
                return data
        for rel in _MODEL_ROOTS:
            root = self._assets / rel
            if root.is_dir():
                for p in root.rglob(name):
                    return p.read_bytes()
        return None

    def _render_model(self, typeid: str) -> Image.Image | None:
        if not typeid.startswith("OBJECT_") or not self._icons or typeid in self._no_model:
            return None
        opts = dict(_MODEL_RENDER_OPTS.get(typeid, {}))
        mesh = opts.pop("mesh", "") or self._icons.mesh(typeid)
        with self._lock:
            self._load()
            data = self._model_bytes(mesh) if mesh else None
        tex = self._tex or {}

        def texture(name: str) -> Image.Image | None:
            path = tex.get(name.lower().removeprefix("texture_"))
            return decode_sba_to_pil(path.read_bytes()).convert("RGBA") if path else None

        img = None
        if data:
            try:
                img = render_model_thumbnail(data, texture, THUMB_PX, **opts)
            except (ValueError, struct.error, IndexError, KeyError):
                img = None
        if img is None:
            self._no_model.add(typeid)
        return img
