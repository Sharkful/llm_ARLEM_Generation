"""
Normalize a model for the headset (#113; spec: PROVISIONING.md, "Normalize";
contract: Code/HEADSET_CONTRACT.md, "Provided models"): the simplify step.

    python "Code/Provisioning/normalize.py" <model file> --out <folder> [--max-triangles N]

``normalize_model(src, out_dir)`` reads a model (GLB, glTF, OBJ, STL, PLY: whatever
trimesh reads) and writes ``out_dir/model.glb`` and ``out_dir/thumbnail.png``:

1. **Simplify** when it is over the triangle budget (``library.MAX_MODEL_TRIANGLES``,
   every node that uses a mesh counted, as ``bundle.inspect_glb`` counts). Each mesh is
   simplified to its share of the budget with pymeshlab's quadric edge collapse: the
   texture-keeping filter for a mesh with texture coordinates (they are passed per
   triangle corner, so seams survive), the plain one otherwise (vertex and face colors
   are carried through). Up to three passes, each from the original meshes: aiming
   just under the budget with the edges of open holes kept in place; the same aim with
   them free to move (a scan full of holes stops short otherwise); then an aim
   corrected by how far the second pass landed over. Still over: it gives up and says
   why.
2. **Textures**: any image over ``library.MAX_TEXTURE_SIDE`` is shrunk to it, and an
   image whose alpha isn't used is stored as JPEG (one with real transparency stays
   PNG). Each image is handled once, however many materials share it.
3. **Center and scale**: the bounding box's center goes to the origin and its largest
   side to 1.0.
4. **Check** the written GLB with the headset validator's reader
   (``bundle.inspect_glb``): readable, self-contained, within the budgets, and still
   textured if the source was.
5. **Picture**: a 3/4 view with each triangle in its texture's color at its center (or
   its vertex colors, or its material color), for a person or a vision model to judge
   whether the simplified model still looks right.

pymeshlab needs the system OpenGL libraries on Linux (``libopengl0``, ``libglu1-mesa``);
Windows and macOS wheels include them. It is imported only when a model needs
simplifying, so everything else works without it.

The same file gives the same output on the same machine and package versions.
Raises ``NormalizeError`` with a readable reason when the model can't be made to fit.
"""

from __future__ import annotations

import argparse
import io
import json
import sys
from pathlib import Path
from typing import Optional

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import library  # noqa: E402

VERSION = 1
FIRST_PASS = 0.97      # aim this far under the budget: decimation lands near, not on, its target
MIN_FACES = 12         # a mesh this small is left alone
JPEG_QUALITY = 90
IMAGE_SLOTS = ("baseColorTexture", "emissiveTexture", "normalTexture", "occlusionTexture",
               "metallicRoughnessTexture", "image")


class NormalizeError(Exception):
    """The model can't be read or made to fit; the message says why."""


class OverBudgetError(NormalizeError):
    """Over the triangle budget, and simplifying wasn't allowed (or isn't installed)."""


def simplify_available() -> Optional[str]:
    """None when pymeshlab can be used, else why not."""
    try:
        import pymeshlab  # noqa: F401
    except ImportError as exc:
        return f"pymeshlab isn't installed ({exc})"
    except OSError as exc:   # a missing system library on Linux
        return f"pymeshlab can't load ({exc}); on Linux install libopengl0 and libglu1-mesa"
    return None


def _bundle():
    """The headset validator (Code/Narration/bundle.py), for its GLB reader."""
    narration = str(HERE.parent / "Narration")
    if narration not in sys.path:
        sys.path.insert(0, narration)
    import bundle
    return bundle


# ── Reading ───────────────────────────────────────────────────────────


def load(src: Path):
    import trimesh
    try:
        scene = trimesh.load(src, force="scene")
    except Exception as exc:
        raise NormalizeError(f"the model couldn't be read ({type(exc).__name__}: {exc})") from exc
    if not scene.geometry:
        raise NormalizeError("the model has no meshes")
    return scene


def uses(scene) -> dict[str, int]:
    """How many nodes draw each mesh (a mesh used twice is drawn, and counted, twice)."""
    counts = {name: 0 for name in scene.geometry}
    for node in scene.graph.nodes_geometry:
        name = scene.graph[node][1]
        if name in counts:
            counts[name] += 1
    return counts


def triangle_count(scene) -> int:
    """Triangles drawn, every node that uses a mesh counted (as ``bundle.inspect_glb``)."""
    n = uses(scene)
    return int(sum(len(getattr(g, "faces", ())) * n[name] for name, g in scene.geometry.items()))


def _kind(geom) -> str:
    """How a mesh is colored: 'texture' (texture coordinates per vertex), 'vertex' or
    'face' (colors), or 'plain' (a material color only)."""
    vis = geom.visual
    if getattr(vis, "kind", None) == "texture" and getattr(vis, "uv", None) is not None \
            and len(vis.uv) == len(geom.vertices):
        return "texture"
    if getattr(vis, "kind", None) in ("vertex", "face"):
        return vis.kind
    return "plain"


def is_textured(scene) -> bool:
    return any(_kind(g) == "texture" for g in scene.geometry.values() if hasattr(g, "faces"))


# ── Simplifying ───────────────────────────────────────────────────────


def _pymeshlab():
    try:
        import pymeshlab
    except ImportError as exc:
        raise NormalizeError("simplifying needs pymeshlab (pip install -r requirements.txt)") from exc
    return pymeshlab


def _load_textured(ms, verts, faces, corner_uv) -> None:
    """Load a mesh with texture coordinates per triangle corner into ``ms``. The
    texture-keeping filter needs every face tied to a texture, which pymeshlab's array
    API can't do, so the mesh goes through an OBJ file with a 1-pixel stand-in texture
    (the real image stays with the trimesh material)."""
    import tempfile
    import numpy as np
    with tempfile.TemporaryDirectory(prefix="arlem_simplify_") as tmp:
        tmp = Path(tmp)
        (tmp / "stand_in.png").write_bytes(_ONE_PIXEL_PNG)
        (tmp / "mesh.mtl").write_text("newmtl m\nKd 1 1 1\nmap_Kd stand_in.png\n", encoding="ascii")
        n = len(faces)
        corners = np.arange(1, 3 * n + 1).reshape(-1, 3)
        idx = np.asarray(faces, dtype=np.int64) + 1
        with open(tmp / "mesh.obj", "w", encoding="ascii") as f:
            f.write("mtllib mesh.mtl\n")
            f.write("".join("v %.9g %.9g %.9g\n" % tuple(v) for v in verts))
            f.write("".join("vt %.9g %.9g\n" % tuple(t) for t in corner_uv))
            f.write("usemtl m\n")
            f.write("".join("f %d/%d %d/%d %d/%d\n" % (a, ta, b, tb, c, tc)
                            for (a, b, c), (ta, tb, tc) in zip(idx.tolist(), corners.tolist())))
        ms.load_new_mesh(str(tmp / "mesh.obj"))


# A 1 x 1 white PNG.
_ONE_PIXEL_PNG = bytes.fromhex(
    "89504e470d0a1a0a0000000d4948445200000001000000010802000000907753de"
    "0000000c49444154789c63f8ffff3f0005fe02fe0def46b80000000049454e44ae426082")


def simplify_mesh(geom, target: int, keep_borders: bool = True):
    """One mesh simplified to about ``target`` triangles, keeping its texture
    coordinates, vertex or face colors and material. ``keep_borders`` keeps the edges
    of open holes in place (the texture filter only), which can stop it short of
    ``target`` on a scan full of holes."""
    import numpy as np
    import trimesh
    pml = _pymeshlab()
    kind = _kind(geom)
    faces = np.asarray(geom.faces, dtype=np.int32)
    data = {"vertex_matrix": np.asarray(geom.vertices, dtype=np.float64), "face_matrix": faces}
    if kind == "texture":
        data["w_tex_coords_matrix"] = np.asarray(geom.visual.uv, dtype=np.float64)[faces].reshape(-1, 2)
    elif kind == "vertex":
        data["v_color_matrix"] = np.asarray(geom.visual.vertex_colors, dtype=np.float64) / 255.0
    elif kind == "face":
        data["f_color_matrix"] = np.asarray(geom.visual.face_colors, dtype=np.float64) / 255.0
    ms = pml.MeshSet()
    if kind == "texture":
        _load_textured(ms, data["vertex_matrix"], faces, data["w_tex_coords_matrix"])
    else:
        ms.add_mesh(pml.Mesh(**data))
    common = dict(targetfacenum=int(target), qualitythr=0.3, optimalplacement=True,
                  preservenormal=True, planarquadric=True)
    try:
        if kind == "texture":
            ms.apply_filter("meshing_decimation_quadric_edge_collapse_with_texture",
                            extratcoordw=1.0, preserveboundary=keep_borders, boundaryweight=1.0,
                            **common)
        else:
            ms.apply_filter("meshing_decimation_quadric_edge_collapse", preservetopology=False,
                            autoclean=True, **common)
    except pml.PyMeshLabException as exc:
        raise NormalizeError(f"pymeshlab couldn't simplify a mesh ({exc})") from exc
    out = ms.current_mesh()
    verts, tris = out.vertex_matrix(), out.face_matrix()
    if kind == "texture":
        # Corners carry their own texture coordinates; weld only corners that agree on both.
        corners = verts[tris].reshape(-1, 3)
        visual = trimesh.visual.TextureVisuals(uv=out.wedge_tex_coord_matrix(), material=geom.visual.material)
        mesh = trimesh.Trimesh(corners, np.arange(len(corners)).reshape(-1, 3), visual=visual, process=False)
        mesh.merge_vertices(merge_tex=False, merge_norm=True)
        return mesh
    if kind == "vertex":
        colors = np.clip(np.round(out.vertex_color_matrix() * 255), 0, 255).astype(np.uint8)
        return trimesh.Trimesh(verts, tris, vertex_colors=colors, process=False)
    if kind == "face":
        colors = np.clip(np.round(out.face_color_matrix() * 255), 0, 255).astype(np.uint8)
        return trimesh.Trimesh(verts, tris, face_colors=colors, process=False)
    material = getattr(geom.visual, "material", None)
    visual = trimesh.visual.TextureVisuals(material=material) if material is not None else None
    return trimesh.Trimesh(verts, tris, visual=visual, process=False)


def simplify_scene(scene, budget: int):
    """A copy of ``scene`` within ``budget`` triangles, and the notes on how.
    Raises ``NormalizeError`` when three passes can't get it there."""
    before = triangle_count(scene)
    if before <= budget:
        return scene, []
    n = uses(scene)
    ratio = FIRST_PASS * budget / before
    passes = (("keeping the edges of holes", True, 1.0),
              ("letting the edges of holes move", False, 1.0),
              ("letting the edges of holes move, aiming lower", False, None))
    after = before
    for number, (how, keep_borders, scale) in enumerate(passes, start=1):
        if scale is None:   # correct the aim by how far the last pass landed over
            scale = FIRST_PASS * budget / after
        out = scene.copy()
        for name, geom in scene.geometry.items():
            if not hasattr(geom, "faces") or len(geom.faces) <= MIN_FACES or not n[name]:
                continue
            target = max(MIN_FACES // 3, int(len(geom.faces) * ratio * scale))
            if target < len(geom.faces):
                out.geometry[name] = simplify_mesh(geom, target, keep_borders)
        out._cache.clear()
        after = triangle_count(out)
        if after <= budget:
            what = ("quadric edge collapse keeping texture coordinates" if is_textured(scene)
                    else "quadric edge collapse")
            return out, [f"simplified from {before} to {after} triangles with pymeshlab ({what}; "
                         f"pass {number}, {how})"]
    raise NormalizeError(f"simplifying left {after} triangles, over the budget of {budget}, "
                         f"after {len(passes)} passes (from {before})")


# ── Textures ──────────────────────────────────────────────────────────


def _alpha_used(img) -> bool:
    if img.mode not in ("RGBA", "LA", "PA") and not (img.mode == "P" and "transparency" in img.info):
        return False
    return img.convert("RGBA").getchannel("A").getextrema()[0] < 255


def fit_textures(scene, max_side: int) -> list[str]:
    """Shrink images over ``max_side`` and store opaque ones as JPEG, in place."""
    from PIL import Image
    done: dict[int, object] = {}
    resized = jpeg = 0
    for geom in scene.geometry.values():
        mat = getattr(getattr(geom, "visual", None), "material", None)
        if mat is None:
            continue
        for slot in IMAGE_SLOTS:
            img = getattr(mat, slot, None)
            if img is None or not hasattr(img, "size"):
                continue
            if id(img) not in done:
                new = img
                if max(img.size) > max_side:
                    new = img.copy()
                    new.thumbnail((max_side, max_side), Image.LANCZOS)
                    resized += 1
                if (new is not img or img.format != "JPEG") and not _alpha_used(new):
                    buf = io.BytesIO()
                    new.convert("RGB").save(buf, format="JPEG", quality=JPEG_QUALITY)
                    buf.seek(0)
                    new = Image.open(buf)
                    new.load()
                    jpeg += img.format != "JPEG"
                done[id(img)] = new
            if done[id(img)] is not img:
                setattr(mat, slot, done[id(img)])
    notes = []
    if resized:
        notes.append(f"resized {resized} texture(s) to at most {max_side} px")
    if jpeg:
        notes.append(f"stored {jpeg} opaque texture(s) as JPEG")
    return notes


# ── The whole step ────────────────────────────────────────────────────


def center_and_scale(scene):
    import trimesh
    lo, hi = scene.bounds
    size = float((hi - lo).max())
    if size <= 0:
        raise NormalizeError("the model has no size")
    scene.apply_transform(trimesh.transformations.scale_matrix(1.0 / size)
                          @ trimesh.transformations.translation_matrix(-(lo + hi) / 2))
    lo, hi = scene.bounds
    return [round(float(x), 6) for x in (hi - lo)]


def normalize_model(src: Path, out_dir: Path, *, max_triangles: Optional[int] = None,
                    max_side: Optional[int] = None, picture: bool = True, simplify: bool = True,
                    picture_name: Optional[str] = None) -> dict:
    """Simplify (if needed), fit textures, center and scale ``src``; write
    ``out_dir/model.glb`` and a picture (``thumbnail.png``, or ``picture_name``).
    Returns ``triangles``, ``triangles_before``, ``simplified``, ``bounds``,
    ``modifications`` and ``files`` (roles ``model`` and ``picture``). With
    ``simplify=False`` a model over the budget raises ``OverBudgetError``."""
    budget = max_triangles or library.MAX_MODEL_TRIANGLES
    side = max_side or library.MAX_TEXTURE_SIDE
    scene = load(Path(src))
    textured = is_textured(scene)
    before = triangle_count(scene)
    if before > budget:
        why = "simplifying wasn't asked for" if not simplify else simplify_available()
        if why:
            raise OverBudgetError(f"the model has {before} triangles, more than the budget of "
                                  f"{budget}, and {why}")
    scene, mods = simplify_scene(scene, budget)
    mods += fit_textures(scene, side)
    bounds = center_and_scale(scene)
    mods.append("centered and scaled to fit a unit cube")

    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    model = out_dir / library.ROLE_FILES["model"]
    data = scene.export(file_type="glb")
    info, problems = _bundle().inspect_glb(data)
    if info is None or problems:
        raise NormalizeError("the written GLB fails the headset's checks: " + "; ".join(problems))
    if info["triangles"] > budget:
        raise NormalizeError(f"the written GLB has {info['triangles']} triangles, over {budget}")
    if textured and not info["images"]:
        raise NormalizeError("the model lost its texture on the way")
    model.write_bytes(data)
    files = {"model": model}
    if picture:
        files["picture"] = out_dir / (picture_name or library.ROLE_FILES["thumbnail"])
        draw_picture(scene, files["picture"])
    return {"triangles": info["triangles"], "triangles_before": before, "simplified": before > budget,
            "bounds": bounds, "modifications": mods, "files": files, "normalize_version": VERSION}


def draw_picture(scene, dest: Path, view: str = "three_quarter") -> None:
    """A 3/4 view, transforms applied, each triangle in its own color (``render.draw``)."""
    import trimesh
    import render
    flat = trimesh.Scene([m for m in scene.dump() if hasattr(m, "faces") and len(m.faces)])
    render.draw(flat, dest, render.view_matrix(view))


# ── CLI ───────────────────────────────────────────────────────────────


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Simplify, fit textures, center and scale a model (#113).")
    ap.add_argument("model", type=Path)
    ap.add_argument("--out", type=Path, required=True, help="folder for model.glb and thumbnail.png")
    ap.add_argument("--max-triangles", type=int, help=f"default {library.MAX_MODEL_TRIANGLES}")
    args = ap.parse_args(argv)
    if not args.model.is_file():
        print(f"error: {args.model} not found", file=sys.stderr)
        return 2
    try:
        result = normalize_model(args.model, args.out, max_triangles=args.max_triangles)
    except NormalizeError as exc:
        print(f"can't normalize {args.model.name}: {exc}", file=sys.stderr)
        return 1
    files = result.pop("files")
    print(json.dumps(result, indent=2))
    print("wrote " + " and ".join(str(p) for p in files.values()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
