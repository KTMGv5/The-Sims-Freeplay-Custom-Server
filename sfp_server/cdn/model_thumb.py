"""Software-rendered store pictures for objects the game cannot draw an icon for.

A few store objects have neither a prebuilt icon sprite nor a model the game's thumbnail
renderer manages to load (e.g. the Imperial Barn Owl). This draws the object's IM4M3G
model (meshes and skinned meshes in their rest pose, node transforms applied) with its
texture, from the usual three-quarter store angle, using a z-buffered rasterizer in plain
Python (models are a few thousand triangles at most).
"""

from __future__ import annotations

import math
import struct
from typing import Callable

from PIL import Image

from sfp_server.cdn.m3g import (
    _decode_index_buffer,
    _parse_submesh,
    _skip_im4_node,
    _skip_im4_object3d,
    parse_im4m3g_objects,
)

Mat = list[float]   # row-major 4x4
_GROUP, _MESH, _SKINNED = 9, 14, 16
_APPEARANCE, _IMAGE2D, _TEXTURE2D = 3, 10, 17
_SKIP_SUBMESH_WORDS = ("open", "shadow", "ghost")


def _ident() -> Mat:
    return [1.0, 0, 0, 0, 0, 1.0, 0, 0, 0, 0, 1.0, 0, 0, 0, 0, 1.0]


def _mul(a: Mat, b: Mat) -> Mat:
    return [sum(a[r * 4 + k] * b[k * 4 + c] for k in range(4)) for r in range(4) for c in range(4)]


def _apply(m: Mat, p: tuple[float, float, float]) -> tuple[float, float, float]:
    x, y, z = p
    return (
        m[0] * x + m[1] * y + m[2] * z + m[3],
        m[4] * x + m[5] * y + m[6] * z + m[7],
        m[8] * x + m[9] * y + m[10] * z + m[11],
    )


def _node_transform(od: bytes) -> tuple[Mat, int]:
    """Local matrix (T * R * S * G) of a Node payload and the offset after the Node fields."""
    pos, _ = _skip_im4_object3d(od)
    m = _ident()
    has_ct = od[pos]
    if has_ct:
        tx, ty, tz, sx, sy, sz, ang, ax, ay, az = struct.unpack_from("<10f", od, pos + 1)
        t = [1.0, 0, 0, tx, 0, 1.0, 0, ty, 0, 0, 1.0, tz, 0, 0, 0, 1.0]
        n = math.sqrt(ax * ax + ay * ay + az * az)
        r = _ident()
        if n > 1e-9 and abs(ang) > 1e-9:
            ax, ay, az = ax / n, ay / n, az / n
            c, s = math.cos(math.radians(ang)), math.sin(math.radians(ang))
            k = 1 - c
            r = [ax * ax * k + c, ax * ay * k - az * s, ax * az * k + ay * s, 0,
                 ay * ax * k + az * s, ay * ay * k + c, ay * az * k - ax * s, 0,
                 az * ax * k - ay * s, az * ay * k + ax * s, az * az * k + c, 0,
                 0, 0, 0, 1.0]
        sc = [sx, 0, 0, 0, 0, sy, 0, 0, 0, 0, sz, 0, 0, 0, 0, 1.0]
        m = _mul(_mul(t, r), sc)
    gpos = pos + 1 + (40 if has_ct else 0)
    if od[gpos]:
        m = _mul(m, list(struct.unpack_from("<16f", od, gpos + 1)))
    end, _ = _skip_im4_node(od, pos)
    return m, end


def _vertex_array(od: bytes, bias: tuple[float, float, float], scale: float, comps: int) -> list[tuple[float, ...]]:
    size, cnt, vcnt = od[16], od[17], struct.unpack_from("<H", od, 19)[0]
    fmt = {1: "b", 2: "h"}.get(size)
    if fmt is None or cnt < comps:
        raise ValueError(f"unsupported vertex array ({size}, {cnt})")
    vals = struct.unpack_from(f"<{vcnt * cnt}{fmt}", od, 21)
    return [tuple(bias[i] + vals[v * cnt + i] * scale for i in range(comps)) for v in range(vcnt)]


class _Model:
    def __init__(self, data: bytes) -> None:
        self.objs = parse_im4m3g_objects(data)

    def obj(self, oid: int) -> tuple[int, bytes]:
        return self.objs[oid - 1]

    def texture_name(self, app_id: int) -> str:
        t, od = self.obj(app_id)
        if t != _APPEARANCE:
            return ""
        pos, _ = _skip_im4_object3d(od)
        pos += 1 + 16   # layer, compositing, fog, polygon mode, material
        cnt = struct.unpack_from("<I", od, pos)[0]
        if cnt < 1:
            return ""
        tex_t, tex_od = self.obj(struct.unpack_from("<I", od, pos + 4)[0])
        if tex_t != _TEXTURE2D:
            return ""
        tpos, _ = _skip_im4_object3d(tex_od)
        tpos += 1 + (40 if tex_od[tpos] else 0)
        tpos += 1 + (64 if tex_od[tpos] else 0)
        img_t, img_od = self.obj(struct.unpack_from("<I", tex_od, tpos)[0])
        if img_t != _IMAGE2D:
            return ""
        raw = img_od.split(b"\x00")
        for part in raw:
            if part.endswith(b".m3g") and b"texture" in part:
                return part.decode("ascii", "replace").rsplit("/", 1)[-1][:-4]
        return ""

    def triangles(self, skinned_only: bool = False) -> list[tuple[tuple, tuple, str]]:
        """[(three world positions, three uvs, texture name)] for every drawable submesh."""
        children: dict[int, list[int]] = {}
        locals_: dict[int, Mat] = {}
        node_end: dict[int, int] = {}
        for oid, (t, od) in enumerate(self.objs, 1):
            if t not in (_GROUP, _MESH, _SKINNED):
                continue
            m, end = _node_transform(od)
            locals_[oid], node_end[oid] = m, end
            if t == _GROUP and end + 4 <= len(od):
                n = struct.unpack_from("<I", od, end)[0]
                children[oid] = list(struct.unpack_from(f"<{n}I", od, end + 4))
        parent = {c: p for p, cs in children.items() for c in cs}
        world: dict[int, Mat] = {}

        def world_of(oid: int) -> Mat:
            if oid not in world:
                p = parent.get(oid)
                world[oid] = _mul(world_of(p), locals_[oid]) if p else locals_[oid]
            return world[oid]

        out: list[tuple[tuple, tuple, str]] = []
        for oid, (t, od) in enumerate(self.objs, 1):
            if t not in (_MESH, _SKINNED) or (skinned_only and t != _SKINNED):
                continue
            end = node_end[oid]
            vb_id, sub_cnt = struct.unpack_from("<II", od, end)
            subs = struct.unpack_from(f"<{sub_cnt}I", od, end + 8)
            vb = self.obj(vb_id)[1]
            pos_va, uv_va = struct.unpack_from("<I", vb, 20)[0], struct.unpack_from("<I", vb, 52)[0]
            pb, ps = struct.unpack_from("<3f", vb, 24), struct.unpack_from("<f", vb, 36)[0]
            ub, us = struct.unpack_from("<3f", vb, 56), struct.unpack_from("<f", vb, 68)[0]
            if not pos_va or not uv_va:
                continue
            pts = _vertex_array(self.obj(pos_va)[1], pb, ps, 3)
            uvs = _vertex_array(self.obj(uv_va)[1], ub, us, 2)
            wm = world_of(oid)
            wpts = [_apply(wm, p) for p in pts]
            for sid in subs:
                name, ib, app = _parse_submesh(self.obj(sid)[1])
                tex = self.texture_name(app)
                if any(w in name.lower() for w in _SKIP_SUBMESH_WORDS) or not tex or "shadow" in tex:
                    continue
                idx = _decode_index_buffer(self.obj(ib)[1])
                for k in range(0, len(idx) - 2, 3):
                    a, b, c = idx[k], idx[k + 1], idx[k + 2]
                    if max(a, b, c) < len(wpts):
                        out.append(((wpts[a], wpts[b], wpts[c]), (uvs[a], uvs[b], uvs[c]), tex))
        return out


def render_model_thumbnail(
    model: bytes,
    texture: Callable[[str], Image.Image | None],
    size: int = 160,
    yaw: float = -35.0,
    pitch: float = 30.0,
    skinned_only: bool = False,
) -> Image.Image | None:
    """RGBA picture of the model, or None when it has nothing drawable.

    `skinned_only` draws just the animated part (e.g. the owl without its perch: the bird only
    reaches the perch through its idle animation, which is not applied here).
    """
    tris = _Model(model).triangles(skinned_only)
    if not tris:
        return None
    cy, sy = math.cos(math.radians(yaw)), math.sin(math.radians(yaw))
    cp, sp = math.cos(math.radians(pitch)), math.sin(math.radians(pitch))

    def view(p: tuple[float, float, float]) -> tuple[float, float, float]:
        x, y, z = p
        x, z = x * cy + z * sy, -x * sy + z * cy            # turn around the vertical axis
        y, z = y * cp - z * sp, y * sp + z * cp             # tip the top toward the camera
        return x, y, z

    vt = [tuple(view(p) for p in ps) for ps, _, _ in tris]
    xs = [p[0] for t in vt for p in t]
    ys = [p[1] for t in vt for p in t]
    span = max(max(xs) - min(xs), max(ys) - min(ys)) or 1.0
    ss = size * 2                                            # draw at 2x, then downsample
    k = ss * 0.88 / span
    ox = ss / 2 - (max(xs) + min(xs)) / 2 * k
    oy = ss / 2 + (max(ys) + min(ys)) / 2 * k
    texs: dict[str, tuple[Image.Image, int, int, object] | None] = {}
    color = [0] * (ss * ss)
    alpha = bytearray(ss * ss)
    depth = [-1e30] * (ss * ss)
    for (_, uv, tex), v in zip(tris, vt):
        if tex not in texs:
            img = texture(tex)
            texs[tex] = (img, img.width, img.height, img.load()) if img is not None else None
        tinfo = texs[tex]
        sx = [p[0] * k + ox for p in v]
        sy_ = [oy - p[1] * k for p in v]
        area = (sx[1] - sx[0]) * (sy_[2] - sy_[0]) - (sx[2] - sx[0]) * (sy_[1] - sy_[0])
        if abs(area) < 1e-6:
            continue
        x0, x1 = max(0, int(min(sx))), min(ss - 1, int(max(sx)) + 1)
        y0, y1 = max(0, int(min(sy_))), min(ss - 1, int(max(sy_)) + 1)
        for py in range(y0, y1 + 1):
            fy = py + 0.5
            for px in range(x0, x1 + 1):
                fx = px + 0.5
                w0 = ((sx[1] - fx) * (sy_[2] - fy) - (sx[2] - fx) * (sy_[1] - fy)) / area
                w1 = ((sx[2] - fx) * (sy_[0] - fy) - (sx[0] - fx) * (sy_[2] - fy)) / area
                w2 = 1.0 - w0 - w1
                if w0 < 0 or w1 < 0 or w2 < 0:
                    continue
                z = w0 * v[0][2] + w1 * v[1][2] + w2 * v[2][2]
                i = py * ss + px
                if z <= depth[i]:
                    continue
                if tinfo is None:
                    rgba = (180, 180, 180, 255)
                else:
                    img, tw, th, pix = tinfo
                    u = w0 * uv[0][0] + w1 * uv[1][0] + w2 * uv[2][0]
                    t = w0 * uv[0][1] + w1 * uv[1][1] + w2 * uv[2][1]
                    rgba = pix[int((u % 1.0) * tw) % tw, int((t % 1.0) * th) % th]
                    if len(rgba) == 4 and rgba[3] < 128:
                        continue
                depth[i] = z
                color[i] = rgba[0] << 16 | rgba[1] << 8 | rgba[2]
                alpha[i] = 255
    out = Image.new("RGBA", (ss, ss))
    out.putdata([((c >> 16) & 255, (c >> 8) & 255, c & 255, a) for c, a in zip(color, alpha)])
    return out.resize((size, size), Image.LANCZOS)
