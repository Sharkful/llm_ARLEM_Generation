"""
The shared renderer for provisioning (#111, #112): small pictures of a model, to check
it by eye and to show a vision model. No GPU and no extra package: each mesh's triangles
are drawn with matplotlib, flat-shaded in the material's color, back to front (painter's
order), with back faces of opaque meshes dropped by their winding.

- ``draw(scene, dest, view)``: one picture from a 3x3 view matrix (rows: screen right,
  screen up, toward the viewer). Every view here is a rotation, never a reflection, so
  nothing is ever shown mirrored.
- ``VIEWS``: named views in the model convention (+X right, +Y up, +Z toward the
  viewer): ``front``, ``side`` (from the right), ``top`` (from above, front at the
  bottom) and ``three_quarter``.
- ``draw_thumbnail(scene, dest, points)``: a 3/4 view of the model's own main axes
  (``main_axes``), for models with no meaningful up, such as molecules.

The same scene gives the same picture on every machine.
"""

from __future__ import annotations

import math
from pathlib import Path

LIGHT = (0.4, 0.6, 1.0)   # toward the light, in view space (up and to the right of the viewer)


def _unit(v):
    import numpy as np
    v = np.asarray(v, dtype=float)
    return v / np.linalg.norm(v)


def main_axes(points):
    """The points' main axes as rows (largest spread first), each with a fixed sign,
    forming a right-handed frame: a left-handed one would show the mirror image (the
    other enantiomer of a chiral molecule) and turn every triangle inside out."""
    import numpy as np
    pts = np.asarray(points, dtype=float)
    pts = pts - pts.mean(axis=0)
    vals, vecs = np.linalg.eigh(pts.T @ pts)       # ascending spread
    vals, axes = vals[::-1], vecs[:, ::-1].T.copy()  # rows: largest, middle, smallest
    # Equal spreads (a tetrahedron, an octahedron, around a linear molecule's axis) leave
    # the axes free within their subspace, and LAPACK builds pick them differently; there
    # the world axes, projected into the subspace, choose them, so every machine draws
    # the same view.
    tol = 1e-6 * max(float(vals[0]), 1e-12)
    k = 0
    while k < 3:
        j = k
        while j + 1 < 3 and abs(vals[j + 1] - vals[k]) <= tol:
            j += 1
        if j > k:
            basis = axes[k:j + 1]
            chosen = []
            for w in np.eye(3):
                v = basis.T @ (basis @ w)          # the world axis projected into the subspace
                for c in chosen:
                    v = v - np.dot(v, c) * c
                if np.linalg.norm(v) > 1e-6 and len(chosen) < j - k + 1:
                    chosen.append(v / np.linalg.norm(v))
            axes[k:j + 1] = chosen
        k = j + 1
    for k in range(2):                              # a fixed sign for the first two
        if axes[k][np.argmax(np.abs(axes[k]))] < 0:
            axes[k] = -axes[k]
    axes[2] = np.cross(axes[0], axes[1])            # right-handed, never a reflection
    return axes


def rotation(rot_y: float, rot_x: float):
    import numpy as np
    ry = np.array([[math.cos(rot_y), 0, math.sin(rot_y)], [0, 1, 0], [-math.sin(rot_y), 0, math.cos(rot_y)]])
    rx = np.array([[1, 0, 0], [0, math.cos(rot_x), -math.sin(rot_x)], [0, math.sin(rot_x), math.cos(rot_x)]])
    return rx @ ry


def draw_thumbnail(scene, dest: Path, points=None) -> None:
    """A small render to check the model by eye: each mesh's triangles, flat-shaded
    in its material color, back to front (painter's order). The view is a 3/4 view of
    the model's own main axes (largest spread across, smallest toward the viewer). With
    ``points`` (atom and lone-pair centers), it keeps that view unless two points come
    close on screen (one hides another; a tetrahedron's main axes are arbitrary): then
    it takes the nearest turn, from a fixed set, that keeps them reasonably apart."""
    import numpy as np

    axes = main_axes(np.vstack([g.vertices for g in scene.geometry.values()]))
    default = (30, -35)
    turns = sorted({(y, x) for x in (-20, -35, -50) for y in range(0, 360, 15)} | {default},
                   key=lambda t: (abs(t[1] - default[1]) / 15 + min(abs(t[0] - default[0]),
                                                                   360 - abs(t[0] - default[0])) / 15, t))
    views = [rotation(math.radians(y), math.radians(x)) @ axes for y, x in turns]
    view = views[0]
    if points is not None and len(points) >= 2:
        pts2 = np.asarray(points, dtype=float)
        upper = np.triu_indices(len(pts2), k=1)

        def spread(v):   # the closest two points on screen (rounded: no float-noise picks)
            flat = (pts2 @ v.T)[:, :2]
            gaps = np.linalg.norm(flat[:, None, :] - flat[None, :, :], axis=-1)[upper]
            return round(float(gaps.min()), 4)
        scores = [spread(v) for v in views]
        enough = 0.6 * max(scores)
        view = next(v for v, sc in zip(views, scores) if sc >= enough)
    draw(scene, dest, view)


def face_colors(geom):
    """Each triangle's RGBA (0-1): its texture's color at the triangle's center times the
    material color, else its vertex colors (averaged) or face color, else the material
    color. A mesh with one material color gives exactly that color on every triangle."""
    import numpy as np
    vis = geom.visual
    n = len(geom.faces)
    kind = getattr(vis, "kind", None)
    if kind == "vertex":
        return np.asarray(vis.vertex_colors, dtype=float)[geom.faces].mean(axis=1) / 255.0
    if kind == "face":
        return np.asarray(vis.face_colors, dtype=float)[:n] / 255.0
    mat = getattr(vis, "material", None)
    factor = getattr(mat, "baseColorFactor", None)
    if factor is None:
        factor = getattr(mat, "diffuse", None)
    # trimesh keeps material colors as 0-255 integers
    base = np.asarray(factor, dtype=float) / 255.0 if factor is not None else np.ones(4)
    img = getattr(mat, "baseColorTexture", None) or getattr(mat, "image", None)
    uv = getattr(vis, "uv", None)
    if img is not None and uv is not None and len(uv) == len(geom.vertices):
        pixels = np.asarray(img.convert("RGBA"), dtype=float) / 255.0
        h, w = pixels.shape[:2]
        center = np.asarray(uv, dtype=float)[geom.faces].mean(axis=1) % 1.0
        x = np.clip((center[:, 0] * w).astype(int), 0, w - 1)
        y = np.clip(((1.0 - center[:, 1]) * h).astype(int), 0, h - 1)
        return pixels[y, x] * base
    return np.tile(base, (n, 1))

def draw(scene, dest: Path, view, pixels: int = 256) -> None:
    """One ``pixels`` x ``pixels`` PNG of the scene from ``view`` (a 3x3 rotation; rows:
    screen right, screen up, toward the viewer), on white, framed on what is drawn."""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import numpy as np
    from matplotlib.collections import PolyCollection

    view = np.asarray(view, dtype=float)
    light = _unit(LIGHT)
    polys, faces_rgba, depth = [], [], []
    for geom in scene.geometry.values():
        rgba = face_colors(geom)
        verts = geom.vertices @ view.T
        tris = verts[geom.faces]
        normals = np.cross(tris[:, 1] - tris[:, 0], tris[:, 2] - tris[:, 0])
        norms = np.linalg.norm(normals, axis=1, keepdims=True)
        normals = normals / np.where(norms > 0, norms, 1)
        keep = (normals[:, 2] > 0) | (rgba[:, 3] < 1)   # back faces show only through see-through ones
        shade = 0.35 + 0.65 * np.clip(normals @ light, 0, 1)
        for tri, s, c in zip(tris[keep], shade[keep], rgba[keep]):
            polys.append(tri[:, :2])
            faces_rgba.append((*(c[:3] * s), c[3]))
            depth.append(tri[:, 2].mean())
    order = np.argsort(depth)
    fig = plt.figure(figsize=(pixels / 100, pixels / 100), dpi=100)
    ax = fig.add_axes([0, 0, 1, 1])
    ax.add_collection(PolyCollection([polys[k] for k in order], facecolors=[faces_rgba[k] for k in order],
                                     edgecolors="none", antialiased=False))
    flat = np.vstack(polys) if polys else np.zeros((1, 2))
    center = (flat.min(axis=0) + flat.max(axis=0)) / 2
    half = max(float(np.max(flat.max(axis=0) - flat.min(axis=0))) / 2, 1e-6) * 1.08
    ax.set_xlim(center[0] - half, center[0] + half)
    ax.set_ylim(center[1] - half, center[1] + half)
    ax.set_aspect("equal")
    ax.axis("off")
    fig.patch.set_facecolor("white")
    fig.savefig(dest, format="png", facecolor="white")
    plt.close(fig)


def _views() -> dict:
    import numpy as np
    return {
        "front": np.eye(3),
        "side": np.array([[0.0, 0, -1], [0, 1, 0], [1, 0, 0]]),    # from +X (the model's right)
        "top": np.array([[1.0, 0, 0], [0, 0, -1], [0, 1, 0]]),     # from +Y, the front at the bottom
        "three_quarter": rotation(math.radians(-30), math.radians(25)),   # from the front right, above
    }


VIEW_NAMES = ("front", "side", "top", "three_quarter")


def view_matrix(name: str):
    """The view matrix of a named view (``VIEW_NAMES``)."""
    return _views()[name]
