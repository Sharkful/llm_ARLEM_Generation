"""
Simple shapes (#109; spec: PROVISIONING.md, "Simple shapes"; the names, sizes and
directions are decided in Code/HEADSET_CONTRACT.md, #105).

Two groups, both colored and scaled by the lab:

- **Headset shapes** (``HEADSET_PRIMITIVES``): sphere, cube, plane, quad, cylinder,
  capsule, arrow, cone, torus, dome, grid and panel are built by the headset itself.
  No file is shipped; the bundled lab names one ``<shape>Primitive``
  (``PRIMITIVE_PREFABS``, the same names as ``bundle.PRIMITIVES``).
- **Provided shapes** (``PROVIDED``): only the thin **ring** (an orbit line). The
  headset's torus has a tube 0.2 m thick that scaling can't thin, so the ring is
  built here, by code, from the parameters in the seed list (``seed_assets.json``,
  ``build``), stored in the asset library and shipped as ``Models/ringShape.glb``.
  ``library.py seed`` builds it.

A provided shape follows the model convention: GLB, +Y up, centered on its bounding
box, largest side 1.0, and one material named ``tint``, which the headset paints
with the lab's color. The same parameters give the same bytes.

    python "Code/Provisioning/shapes.py" list
    python "Code/Provisioning/shapes.py" build ring --out <folder> [--param tube_radius=0.02]
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import library  # noqa: E402

BUILDER = "shape"
VERSION = 1   # bump when a shape's output changes: seeding then rebuilds it

# The shapes the headset builds itself (HEADSET_CONTRACT.md, "How a lab names a model").
HEADSET_PRIMITIVES = ("sphere", "cube", "plane", "quad", "cylinder", "capsule",
                      "arrow", "cone", "torus", "dome", "grid", "panel")
# How the bundled lab names one in ``prefab``; the smoke test keeps this equal to
# ``bundle.PRIMITIVES``.
PRIMITIVE_PREFABS = {p: f"{p}Primitive" for p in HEADSET_PRIMITIVES}
# What each is at scale [1, 1, 1], for whoever picks one (from the contract's table).
PRIMITIVE_NOTES = {
    "sphere": "a ball, 1 across; a map on it wraps like a planet",
    "cube": "a box, 1 x 1 x 1 (scale it into a block, bar, wall or platform)",
    "plane": "a flat horizontal square, 1 x 1, facing up (a floor or ground)",
    "quad": "a flat upright square, 1 x 1, one-sided (a screen or picture)",
    "cylinder": "a round column, 1 across and 1 tall, upright (scale it flat for a coin or dish)",
    "capsule": "a rod with round ends, 0.5 across and 1 tall, upright",
    "arrow": "a straight arrow, 1 long (a vector, a force, a direction, an axis)",
    "cone": "a cone, base 1 across and 1 tall, point up (a beam, a pointer, a field of view)",
    "torus": "a thick ring or donut, 1 across, lying flat; too thick for an orbit line (that is ring)",
    "dome": "a half sphere, 1 across and 0.5 tall, flat base down (a sky dome, a cap, a hill)",
    "grid": "a flat 10 x 10 grid of lines, 1 x 1 (graph paper, a coordinate plane, a reference floor)",
    "panel": "a flat upright board with rounded corners, 1 x 1 and thin (a panel, a card, a sign)",
}
PANEL_DEPTH = 0.02              # the headset panel's thickness at scale 1; its front faces -Z
TINT_MATERIAL = "tint"          # the material the headset paints with the lab's color
COLOR = (255, 255, 255, 255)    # white: the lab's color is the shape's color


class ShapeError(Exception):
    """The shape can't be built (unknown shape or a bad parameter)."""


@dataclass(frozen=True)
class ProvidedShape:
    shape: str              # the name routing uses
    asset_id: str           # library id
    name: str               # the prefab name a bundled lab uses (its file stem in Models/)
    summary: str            # for the route prompt
    description: str        # for the library entry
    tags: tuple[str, ...]
    params: dict = field(default_factory=dict)   # defaults; each is a number


PROVIDED: dict[str, ProvidedShape] = {s.shape: s for s in (
    ProvidedShape(
        "ring", "shape_ring", "ringShape",
        "a thin ring, 1 across, lying flat (an orbit, a circular path, a loop drawn as a line)",
        "Thin ring (a torus with a fine tube) lying flat in the XZ plane, 1 across, around the Y "
        "axis. For orbits, circular paths, loops and halos drawn as a line; the headset's own "
        "torus is too thick for these.",
        ("ring", "orbit", "circle", "loop", "path", "halo"),
        {"tube_radius": 0.012, "sections": 96, "tube_sections": 12}),
)}

SHAPES = (*HEADSET_PRIMITIVES, *PROVIDED)   # every shape a lab object can become


def prefab_for(shape: str) -> str:
    """The ``prefab`` value a bundled lab uses for a shape."""
    if shape in PRIMITIVE_PREFABS:
        return PRIMITIVE_PREFABS[shape]
    if shape in PROVIDED:
        return PROVIDED[shape].name
    raise ShapeError(f"unknown shape {shape!r} (shapes: {', '.join(SHAPES)})")


def shape_notes() -> dict[str, str]:
    """shape -> one line, for prompts."""
    return {**PRIMITIVE_NOTES, **{s.shape: s.summary for s in PROVIDED.values()}}


def resolve_params(shape: str, params: Optional[dict] = None) -> dict:
    """The shape's defaults with ``params`` over them (ShapeError on an unknown shape,
    an unknown parameter or a value that isn't a positive number)."""
    if shape not in PROVIDED:
        raise ShapeError(f"no provided shape {shape!r} (provided: {', '.join(PROVIDED)})")
    out = dict(PROVIDED[shape].params)
    for k, v in (params or {}).items():
        if k not in out:
            raise ShapeError(f"{shape} has no parameter {k!r} (its parameters: {', '.join(out)})")
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not v > 0 or not math.isfinite(v):
            raise ShapeError(f"{shape}: {k} must be a positive number, not {v!r}")
        out[k] = int(v) if isinstance(out[k], int) else float(v)
    return out


def record_id(shape: str, params: Optional[dict] = None) -> str:
    """What identifies a built shape: its name and resolved parameters."""
    return f"{shape} {json.dumps(resolve_params(shape, params), sort_keys=True)}"


# ── Meshes ────────────────────────────────────────────────────────────


def _ring(p):
    import numpy as np
    tube = p["tube_radius"]
    if not tube < 0.25:
        raise ShapeError("ring: tube_radius must be under 0.25")
    major, n, m = 0.5 - tube, p["sections"], p["tube_sections"]
    verts, faces = [], []
    for i in range(n):
        a = 2 * math.pi * i / n
        for j in range(m):
            b = 2 * math.pi * j / m
            r = major + tube * math.cos(b)
            verts.append((r * math.cos(a), tube * math.sin(b), r * math.sin(a)))
    for i in range(n):
        for j in range(m):
            a, b = i * m + j, i * m + (j + 1) % m
            c, d = ((i + 1) % n) * m + j, ((i + 1) % n) * m + (j + 1) % m
            faces += [(a, b, c), (b, d, c)]
    return np.asarray(verts, dtype=float), np.asarray(faces, dtype=np.int64)


_MAKERS = {"ring": _ring}


def mesh(shape: str, params: Optional[dict] = None):
    """The shape as a ``trimesh.Trimesh`` in the model convention (centered, largest
    side 1.0, faces wound outward)."""
    import numpy as np
    import trimesh
    p = resolve_params(shape, params)
    for k in ("sections", "tube_sections"):
        if k in p and p[k] < 3:
            raise ShapeError(f"{shape}: {k} is too small")
    verts, faces = _MAKERS[shape](p)
    lo, hi = verts.min(axis=0), verts.max(axis=0)
    size = float(np.max(hi - lo))
    if size <= 0:
        raise ShapeError(f"{shape}: the shape has no size")
    verts = (verts - (lo + hi) / 2) / size
    out = trimesh.Trimesh(vertices=np.round(verts, 6), faces=faces, process=False)
    if len(out.faces) > library.MAX_MODEL_TRIANGLES:
        raise ShapeError(f"{shape}: {len(out.faces)} triangles, more than the headset budget of "
                         f"{library.MAX_MODEL_TRIANGLES}")
    return out


def entry_for(shape: str, params: Optional[dict] = None) -> dict:
    """The ``library.LibraryEntry`` fields of a provided shape, without its size (the
    build adds ``bounds`` and ``triangles``)."""
    info = PROVIDED[shape] if shape in PROVIDED else None
    p = resolve_params(shape, params)
    return {
        "asset_id": info.asset_id, "kind": "model", "name": info.name, "form": "shape",
        "description": info.description, "tags": list(info.tags),
        "provenance": {
            "method": "builder", "source_site": "llm_ARLEM_Generation",
            "record_id": record_id(shape, p),
            "author": "llm_ARLEM_Generation shape builder", "title": f"{shape.replace('_', ' ')} shape",
            "license": "CC0-1.0", "license_url": library.LICENSE_URLS["CC0-1.0"],
            "modifications": ["computed from its parameters", "scaled to fit a unit cube"],
            "notes": f"built by the shape builder, version {VERSION} (#109)",
            "builder": BUILDER, "builder_version": VERSION,
        },
    }


def build(shape: str, params: Optional[dict], out_dir: Path) -> dict:
    """Write ``model.glb`` and ``thumbnail.png`` for a provided shape into ``out_dir``.
    Returns {files, entry, details}; raises ShapeError."""
    try:
        import trimesh
        from trimesh.visual.material import PBRMaterial
    except ImportError as exc:
        raise ShapeError("building shapes needs trimesh (pip install -r requirements.txt)") from exc
    import render
    m = mesh(shape, params)
    m.visual = trimesh.visual.TextureVisuals(material=PBRMaterial(
        name=TINT_MATERIAL, baseColorFactor=list(COLOR), metallicFactor=0.0, roughnessFactor=0.6,
        alphaMode="OPAQUE", doubleSided=False))
    scene = trimesh.Scene()
    scene.add_geometry(m, node_name=shape, geom_name=shape)
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    model = out_dir / library.ROLE_FILES["model"]
    thumb = out_dir / library.ROLE_FILES["thumbnail"]
    model.write_bytes(scene.export(file_type="glb"))
    # Drawn in light gray: a white shape on the thumbnail's white ground can't be seen.
    m.visual.material.baseColorFactor = [150, 170, 200, 255]
    render.draw(scene, thumb, render.view_matrix("three_quarter"))
    lo, hi = m.bounds
    bounds = [max(round(float(x), 6), 1e-6) for x in (hi - lo)]
    entry = {**entry_for(shape, params), "bounds": bounds, "triangles": int(len(m.faces))}
    details = {"shape": shape, "params": resolve_params(shape, params), "bounds": bounds,
               "triangles": int(len(m.faces)), "watertight": bool(m.is_watertight),
               "builder_version": VERSION}
    return {"files": {"model": model, "thumbnail": thumb}, "entry": entry, "details": details}


# ── CLI ───────────────────────────────────────────────────────────────


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="The simple shapes: list them, or build one to check by eye.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list", help="every shape and the prefab name a bundled lab uses for it")
    b = sub.add_parser("build", help="build one provided shape")
    b.add_argument("shape", choices=list(PROVIDED))
    b.add_argument("--param", action="append", default=[], metavar="NAME=VALUE")
    b.add_argument("--out", required=True, help="folder for model.glb and thumbnail.png")
    args = ap.parse_args(argv)
    if args.cmd == "list":
        for name, note in PRIMITIVE_NOTES.items():
            print(f"  {name:9} {PRIMITIVE_PREFABS[name]:18} headset   {note}")
        for s in PROVIDED.values():
            print(f"  {s.shape:9} {s.name:18} provided  {s.summary}")
        return 0
    params = {}
    for item in args.param:
        k, sep, v = item.partition("=")
        try:
            params[k] = float(v)
        except ValueError:
            sep = ""
        if not sep:
            print(f"error: --param takes NAME=NUMBER, not {item!r}", file=sys.stderr)
            return 2
    try:
        built = build(args.shape, params, Path(args.out))
    except ShapeError as exc:
        print(f"can't build it: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(built["details"], indent=2))
    print(f"wrote {built['files']['model']} and {built['files']['thumbnail']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
