"""
Mesh helpers shared by the structure builders (#114): ``macromolecule`` (proteins and
nucleic acids from the Protein Data Bank), ``dna`` (idealized B-DNA) and ``crystal``
(crystal structures from the Crystallography Open Database).

A builder collects its geometry in a ``Parts`` (one named material per part: a chain, an
element, a base), then ``finish()`` turns it into the model convention (PROVISIONING.md):
one scene node and material per part, centered, largest side 1.0, a GLB and a thumbnail
drawn by the shared renderer (``render.py``). Each builder tries its detail levels from
finest to coarsest until the model fits ``library.MAX_MODEL_TRIANGLES``.

Everything here is deterministic: the same input gives byte-identical files.
"""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path
from typing import Optional

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import library  # noqa: E402
from molecule import DEFAULT_ELEMENT, ELEMENTS, _material  # noqa: E402
from render import draw_thumbnail  # noqa: E402

# Chains, strands and molecules colored apart: a fixed, colorblind-friendly order
# (Okabe-Ito, then Tol's muted set), so chain A is always the same color.
PALETTE = [
    (0, 114, 178), (230, 159, 0), (0, 158, 115), (204, 121, 167), (86, 180, 233),
    (213, 94, 0), (240, 228, 66), (136, 34, 85), (68, 170, 153), (153, 153, 51),
    (170, 68, 153), (51, 34, 136),
]

# Nucleic-acid backbones: purple, gray, brown, slate; never close to a base color.
NUCLEIC_COLORS = [(117, 112, 179), (150, 150, 150), (140, 86, 75), (82, 102, 128)]

# Nucleotide bases, the same key in every model, recorded in each model's details.
BASE_COLORS = {"A": (46, 160, 67), "T": (215, 48, 39), "U": (244, 109, 67),
               "G": (255, 191, 0), "C": (49, 130, 189), "N": (150, 150, 150)}
BASE_NAMES = {"A": "adenine", "T": "thymine", "U": "uracil", "G": "guanine", "C": "cytosine",
              "N": "other base"}


class StructureError(Exception):
    """The structure can't be built; the message says why (it goes to the manifest)."""


def element_by_symbol(symbol: str):
    """(atomic number, (symbol, covalent radius, vdW radius, CPK color, valence)) for an
    element symbol, the "unknown" entry when the table doesn't have it."""
    key = symbol.strip().capitalize()
    for z, info in ELEMENTS.items():
        if info[0] == key:
            return z, info
    return 0, (key or DEFAULT_ELEMENT[0], *DEFAULT_ELEMENT[1:])


_CACHE: dict[str, Optional[bytes]] = {}


def http_get(url: str, source: str) -> Optional[bytes]:
    """GET ``url`` through the library's download (shared retry policy, size limit,
    network-failure classification). None on 404; b"" for an empty reply (the PDB
    search answers 204 when nothing matches). Cached for the process (404s included;
    failures aren't). ``source`` names the database in the error message."""
    if url not in _CACHE:
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / "reply"
            try:
                library.download(url, dest)
            except library.DownloadError as exc:
                if exc.status == 404:
                    _CACHE[url] = None
                    return None
                raise StructureError(f"the {source} request failed: {exc}") from exc
            _CACHE[url] = dest.read_bytes() if dest.exists() else b""
    return _CACHE[url]


class Parts:
    """Meshes collected by material name, in first-seen order (the node order)."""

    def __init__(self):
        self.meshes: dict[str, list] = {}
        self.colors: dict[str, tuple] = {}
        self.points: list = []     # where things are, to choose the thumbnail's view

    def add(self, name: str, rgba, mesh) -> None:
        if len(rgba) == 3:
            rgba = (*rgba, 255)
        self.meshes.setdefault(name, []).append(mesh)
        self.colors.setdefault(name, tuple(int(c) for c in rgba))

    def triangles(self) -> int:
        return int(sum(len(m.faces) for ms in self.meshes.values() for m in ms))

    def scene(self):
        import trimesh
        scene = trimesh.Scene()
        for name, meshes in self.meshes.items():
            mesh = trimesh.util.concatenate(meshes) if len(meshes) > 1 else meshes[0].copy()
            mesh.visual = trimesh.visual.TextureVisuals(material=_material(name, self.colors[name]))
            scene.add_geometry(mesh, node_name=name, geom_name=name)
        return scene


def ball(center, radius: float, subdivisions: int):
    import trimesh
    mesh = trimesh.creation.icosphere(subdivisions=subdivisions, radius=radius)
    mesh.apply_translation(center)
    return mesh


def stick(a, b, radius: float, sections: int):
    import numpy as np
    import trimesh
    a, b = np.asarray(a, dtype=float), np.asarray(b, dtype=float)
    if np.linalg.norm(b - a) < 1e-9:
        return None
    return trimesh.creation.cylinder(radius=radius, segment=[a, b], sections=sections)


def tube(points, radius: float, sections: int, smooth: int = 1):
    """A capped round tube through the points, smoothed by a Catmull-Rom curve with
    ``smooth`` steps between two points (1: straight segments)."""
    import numpy as np
    from composite import _curve, _dedupe, _tube
    pts = _dedupe(np.asarray(points, dtype=float))
    if len(pts) < 2:
        return None
    if smooth > 1 and len(pts) >= 3:
        pts = _dedupe(_curve(pts, smooth))
    return _tube(pts, radius, sections)


def bonds_by_distance(coords, radii, tolerance: float = 0.4, factor: float = 1.0, groups=None):
    """Pairs (i, j) closer than ``factor`` x the sum of their covalent radii plus
    ``tolerance`` angstroms. With ``groups``, only pairs in the same group (or that a
    caller allows) are kept: ``groups[i] == groups[j]``."""
    import numpy as np
    from scipy.spatial import cKDTree
    coords = np.asarray(coords, dtype=float)
    if len(coords) < 2:
        return []
    radii = np.asarray(radii, dtype=float)
    reach = float(radii.max()) * 2 * factor + tolerance
    pairs = []
    for i, j in sorted(cKDTree(coords).query_pairs(reach)):
        if groups is not None and groups[i] != groups[j]:
            continue
        if np.linalg.norm(coords[i] - coords[j]) <= factor * (radii[i] + radii[j]) + tolerance:
            pairs.append((i, j))
    return pairs


def ball_and_stick(parts: Parts, coords, symbols, bonds, *, ball_radii, bond_radius: float,
                   subdivisions: int, sections: int, prefix: str = "", colors=None) -> None:
    """Balls colored by element (or by ``colors[i]``) and sticks split in two halves
    colored by their atoms, into ``parts`` (one material per element: "<prefix>C")."""
    import numpy as np
    coords = np.asarray(coords, dtype=float)

    def look(i):
        if colors is not None:
            return colors[i]
        sym = symbols[i]
        return f"{prefix}{sym}", element_by_symbol(sym)[1][3]
    for i, c in enumerate(coords):
        name, rgb = look(i)
        parts.add(name, rgb, ball(c, ball_radii[i], subdivisions))
        parts.points.append(c)
    for a, b in bonds:
        mid = (coords[a] + coords[b]) / 2
        for atom in (a, b):
            piece = stick(coords[atom], mid, bond_radius, sections)
            if piece is not None:
                name, rgb = look(atom)
                parts.add(name, rgb, piece)


def finish(parts: Parts, out_dir: Path, *, max_points: int = 4000) -> dict:
    """Scale the parts to the model convention and write ``model.glb`` and
    ``thumbnail.png`` into ``out_dir``. Returns {bounds, triangles, files, nodes}."""
    import numpy as np
    from molecule import BuildError, normalize
    if not parts.meshes:
        raise StructureError("there is nothing to draw")
    scene = parts.scene()
    try:
        bounds, triangles, matrix = normalize(scene)
    except BuildError as exc:
        raise StructureError(str(exc)) from exc
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    model, thumb = out_dir / library.ROLE_FILES["model"], out_dir / library.ROLE_FILES["thumbnail"]
    model.write_bytes(scene.export(file_type="glb"))
    points = None
    if parts.points:
        pts = np.asarray(parts.points, dtype=float)
        if len(pts) > max_points:   # an even subsample: the view only needs the spread
            pts = pts[np.linspace(0, len(pts) - 1, max_points).astype(int)]
        points = (np.c_[pts, np.ones(len(pts))] @ matrix.T)[:, :3]
    draw_thumbnail(scene, thumb, points)
    return {"bounds": bounds, "triangles": triangles, "nodes": list(parts.meshes),
            "files": {"model": model, "thumbnail": thumb}}


def fit_budget(make, levels, what: str):
    """``make(level) -> Parts`` for each detail level, finest first, until one fits the
    triangle budget. Returns (parts, level); raises when even the coarsest is over."""
    triangles = 0
    for level in levels:
        parts = make(level)
        triangles = parts.triangles()
        if triangles <= library.MAX_MODEL_TRIANGLES:
            return parts, level
    raise StructureError(f"{what} has {triangles} triangles even at the coarsest detail, more "
                         f"than the headset budget of {library.MAX_MODEL_TRIANGLES}")


def slug(text: str, default: str = "structure") -> str:
    import re
    return re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_") or default

