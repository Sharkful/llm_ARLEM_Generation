"""
A small hand-built lab bundle for checking the headset importer (#105,
Quest3_CyberAR#39; the contract is Code/HEADSET_CONTRACT.md).

One module with every shape the headset builds, a built-in sphere to compare sizes with, two
provided models (one that keeps its own colors, one with a ``tint`` material), a
texture, mid-range colors, and three clips that change things. The bundle passes
``bundle.py validate --complete``. HEADSET_TEST.md, next to this file, says what
each object should look like on the headset.

    python "Code/Provisioning/library.py" seed --only 2k_moon
    python "Code/Provisioning/headset_test_bundle.py"
    python "Code/Provisioning/headset_test_bundle.py" --placeholder   # adds a missing prefab

The bundle is named ``FullTransmissionLab``: the headset's test scene opens that
folder and nothing else. Output goes to ``Artifacts/Data/Provisioning/headset_test/``
(models, textures and zips there are gitignored; asset files never go into git).
Offline apart from the library, which must hold the ``2k_moon`` texture. The clip
audio is a short beep made here, not narration.
"""

from __future__ import annotations

import argparse
import json
import math
import shutil
import struct
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
PROJECT_ROOT = HERE.parent.parent
for _p in (HERE, PROJECT_ROOT / "Code" / "Narration", PROJECT_ROOT / "Code" / "Schemas"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import bundle  # noqa: E402
import library  # noqa: E402

BUNDLE_NAME = "FullTransmissionLab"     # the folder the headset's test scene opens
DEFAULT_OUT = PROJECT_ROOT / "Artifacts" / "Data" / "Provisioning" / "headset_test"
TEXTURE = "2k_moon"
DNA_MODEL = "dnaHelix"
ARROW_MODEL = "testArrow"
MISSING_MODEL = "nobodyHasThisPrefab"

# Mid-range colors on purpose: a headset that mistook 0-255 for 0-1 shows them all
# as white or a primary color.
CORNFLOWER = [100, 149, 237, 255]
ORANGE = [255, 165, 0, 255]
SEA_GREEN = [60, 179, 113, 255]
PURPLE = [128, 0, 128, 255]
LIGHT_GRAY = [200, 200, 200, 255]
BRICK = [178, 34, 34, 255]
TEAL = [0, 150, 136, 255]
MUSTARD = [240, 200, 40, 255]
WHITE = [255, 255, 255, 255]
YELLOW = [255, 255, 0, 255]


# ── Lab ───────────────────────────────────────────────────────────────


# Text size. The moon lab, which is known to read well on the headset, writes
# fontSize 1 at scale 0.6 for its headings. The schema allows fontSize 20-80 only,
# so the same size here is fontSize 20 at scale 0.6 / 20.
FONT_SIZE = 20
HEADING_SCALE = 0.6 / FONT_SIZE
LABEL_SCALE = 0.25 / FONT_SIZE


def _text(name, text, parent=None, position=(0, 0, 0), scale=HEADING_SCALE, color=WHITE):
    obj = {"prefab": "textPrefab", "name": name, "position": list(position),
           "scale": [scale] * 3,
           "components": [{"type": "TextMeshProComponent", "text": text, "color": color,
                           "fontSize": FONT_SIZE, "wrapText": False}]}
    if parent:
        obj["parent"] = parent
    return obj


def _labelled(obj, label, below=False, child=True):
    """The object plus a text label. The label is the object's child, so it follows
    it (and tests parenting to a headset-built object); ``child=False`` places it
    on its own, for an object that is rotated."""
    offset = max(obj["scale"][1], 0.2) / 2 + 0.07   # clear of the object, which is this tall
    if below:
        offset = -offset
    name = obj["name"] + "Label"
    if not child:
        x, y, z = obj["position"]
        return [obj, _text(name, label, position=(x, y + offset, z), scale=LABEL_SCALE,
                           color=YELLOW)]
    # A child's position and scale are in the parent's units; undo the parent's
    # scale so every label is the same size and distance whatever it hangs on.
    s = obj["scale"][1]
    return [obj, _text(name, label, parent=obj["name"], position=(0, offset / s, 0),
                       scale=LABEL_SCALE / s, color=YELLOW)]


def build_lab(placeholder: bool = False) -> dict:
    """The test lab as json_lab input (validated by the caller)."""
    row1, row2, row3, size = 0.0, -0.45, -0.95, 0.2

    def shape(prefab, name, x, y, scale=size, **more):
        return {"prefab": prefab, "name": name, "position": [x, y, 1.5],
                "scale": [scale] * 3, **more}

    objects = [
        _text("sectionLabel", "Headset importer test", position=(0, 0.75, 2.5)),
        _text("taskLabel", "Clip 1: everything at rest", position=(0, 0.6, 2.5)),
        # Top row, left to right
        *_labelled(shape("spherePrimitive", "moonSphere", -0.75, row1, texture=TEXTURE),
                   "sphere + moon"),
        *_labelled(shape("tinySphere", "builtInSphere", -0.45, row1, color=LIGHT_GRAY),
                   "built-in sphere"),
        *_labelled(shape("cubePrimitive", "cube", -0.15, row1, color=CORNFLOWER), "cube"),
        *_labelled(shape("cylinderPrimitive", "cylinder", 0.15, row1, color=ORANGE), "cylinder"),
        *_labelled(shape("capsulePrimitive", "capsule", 0.45, row1, color=SEA_GREEN), "capsule"),
        *_labelled(shape("quadPrimitive", "quad", 0.75, row1, color=PURPLE), "quad"),
        # Bottom row
        *_labelled(shape("planePrimitive", "plane", -0.75, row2, color=LIGHT_GRAY,
                         eulerAngles=[-60, 0, 0]), "plane", below=True, child=False),
        *_labelled(shape(DNA_MODEL, "dna", -0.3, row2, scale=0.4), "DNA (own colors)", below=True),
        *_labelled(shape(ARROW_MODEL, "arrowA", 0.15, row2, scale=0.3, color=BRICK),
                   "arrow A", below=True),
        *_labelled(shape(ARROW_MODEL, "arrowB", 0.45, row2, scale=0.3, color=TEAL),
                   "arrow B", below=True),
    ]
    # Third row: the shapes Unity has no primitive for. The arrow is built pointing
    # +Z (away from the viewer) and the torus and grid lie flat, so each is turned
    # to be seen from the front; a turned object's label is not its child.
    objects += [
        *_labelled(shape("arrowPrimitive", "shapeArrow", -0.75, row3, color=BRICK,
                         eulerAngles=[-90, 0, 0]), "arrow shape", below=True, child=False),
        *_labelled(shape("conePrimitive", "cone", -0.45, row3, color=SEA_GREEN),
                   "cone", below=True),
        *_labelled(shape("torusPrimitive", "torus", -0.15, row3, color=ORANGE,
                         eulerAngles=[-60, 0, 0]), "torus", below=True, child=False),
        *_labelled(shape("domePrimitive", "dome", 0.15, row3, color=CORNFLOWER),
                   "dome", below=True),
        *_labelled(shape("gridPrimitive", "grid", 0.45, row3, color=WHITE,
                         eulerAngles=[-60, 0, 0]), "grid", below=True, child=False),
        *_labelled(shape("panelPrimitive", "panel", 0.75, row3, color=TEAL),
                   "panel", below=True),
    ]
    if placeholder:
        objects += _labelled(shape(MISSING_MODEL, "missing", 0.75, row2, color=ORANGE),
                             "placeholder", below=True)

    def clip(n, name, meaning, changes):
        return {"clipName": name, "audioClip": f"test_clip_{n}", "autoAdvance": False,
                "changeMeaning": meaning, "narration": meaning, "changes": changes}

    def task(text):
        return {"target": "taskLabel",
                "components": [{"type": "TextMeshProComponent", "text": text, "color": WHITE,
                                "fontSize": FONT_SIZE, "wrapText": False}]}

    clips = [
        clip(1, "At rest", "Every object as the lab first builds it.", []),
        clip(2, "Colors and a move", "The cube and arrow A change color and the moon rises.", [
            task("Clip 2: cube mustard, arrow A teal, moon up"),
            {"target": "cube", "color": MUSTARD},
            {"target": "arrowA", "color": TEAL},
            {"target": "moonSphere", "position": [-0.75, row1 + 0.12, 1.5]},
        ]),
        clip(3, "Hide and resize", "The DNA hides, the capsule grows and the quad turns orange.", [
            task("Clip 3: DNA hidden, capsule bigger, quad orange"),
            {"target": "dna", "enabled": False},
            {"target": "capsule", "scale": [0.3, 0.3, 0.3]},
            {"target": "quad", "color": ORANGE},
        ]),
    ]
    return {
        "labId": "headset_importer_test",
        "courseName": "Headset importer test",
        "objectives": ["Check that the headset shows primitives, provided models, "
                       "textures and colors as the contract says."],
        "modules": [{
            "moduleName": "Primitives and provided models",
            "description": "Every primitive, two provided models, one texture and several colors.",
            "educationalObjectives": ["See each object as HEADSET_TEST.md describes it."],
            "objects": objects,
            "clips": clips,
        }],
    }


def validated(lab: dict) -> dict:
    """The lab as json_lab v2.0 writes it (checked by the schema)."""
    from json_lab import Lab
    return Lab.model_validate(lab).model_dump(mode="json", exclude_none=True)


# ── Assets ────────────────────────────────────────────────────────────


def build_dna(out: Path) -> Path:
    import dna
    from builders import BuildRequest
    result = dna.build(BuildRequest(name=DNA_MODEL, kind="model", input="two turns"), out)
    if not result.ok:
        raise SystemExit(f"the dna builder failed: {result.reason}")
    return result.files["model"]


def build_arrow(path: Path) -> Path:
    """An upright arrow to the model convention (largest side 1, centered, +Y up).

    Three materials: ``tint`` (shaft and head; the lab's color paints it), ``collar``
    (dark gray ring at the base; must stay gray) and two small markers that show
    the axes came through unmirrored: ``front`` (green, on the model's +Z side) and
    ``left`` (white, on its +X side, which is the model's own left).
    """
    import numpy as np
    import trimesh
    from trimesh.visual.material import PBRMaterial

    def mat(name, rgb):
        return PBRMaterial(name=name, baseColorFactor=[*rgb, 1.0], metallicFactor=0.0,
                           roughnessFactor=0.6)

    def upright(mesh, y):
        # trimesh builds along +Z; the convention is +Y up
        mesh.apply_transform(trimesh.transformations.rotation_matrix(-math.pi / 2, [1, 0, 0]))
        mesh.apply_translation([0, y, 0])
        return mesh

    shaft = upright(trimesh.creation.cylinder(radius=0.06, height=0.7, sections=24), -0.15)
    head = upright(trimesh.creation.cone(radius=0.14, height=0.3, sections=24), 0.2)
    collar = upright(trimesh.creation.cylinder(radius=0.14, height=0.08, sections=24), -0.46)
    front = trimesh.creation.icosphere(subdivisions=2, radius=0.045)
    front.apply_translation([0, -0.46, 0.14])
    left = trimesh.creation.icosphere(subdivisions=2, radius=0.045)
    left.apply_translation([0.14, -0.46, 0])

    body = trimesh.util.concatenate([shaft, head])
    scene = trimesh.Scene()
    for name, mesh, rgb in (("arrow", body, (1.0, 1.0, 1.0)), ("collar", collar, (0.2, 0.2, 0.2)),
                            ("front", front, (0.1, 0.8, 0.2)), ("left", left, (1.0, 1.0, 1.0))):
        mesh.visual = trimesh.visual.TextureVisuals(
            material=mat("tint" if name == "arrow" else name, rgb))
        scene.add_geometry(mesh, node_name=name, geom_name=name)

    # Largest side exactly 1, centered on the bounding box
    low, high = scene.bounds
    scene.apply_translation(-(low + high) / 2)
    scene.apply_scale(1.0 / float(np.max(high - low)))
    path.write_bytes(scene.export(file_type="glb"))
    return path


def beep(seconds: float = 2.0) -> bytes:
    """A short tone, then silence: the headset times a clip by its audio."""
    rate = bundle.WAV_SAMPLE_RATE
    out = bytearray()
    for i in range(int(seconds * rate)):
        t = i / rate
        level = 0.25 * math.sin(2 * math.pi * 660 * t) * min(1.0, (0.2 - t) * 50) if t < 0.2 else 0.0
        out += struct.pack("<h", int(level * 32767))
    return bytes(out)


def credits_block(path_in_bundle: str, entry) -> str:
    """One CREDITS.txt block (HEADSET_CONTRACT.md, "Credits")."""
    p = entry.provenance
    url = p.license_url or library.LICENSE_URLS.get(p.license)
    return (f"{path_in_bundle}\n"
            f"  \"{p.title or entry.name}\" by {p.author or 'unknown author'}"
            f" ({p.page_url or p.source_url})\n"
            f"  License: {p.license}" + (f" ({url})" if url else "") + "\n"
            f"  Changes: {'; '.join(p.modifications) if p.modifications else 'none'}\n")


# ── Bundle ────────────────────────────────────────────────────────────


def build_bundle(out: Path, library_path=None, placeholder: bool = False) -> Path:
    try:
        store = library.open_store(library_path)
    except library.LibraryError as e:
        raise SystemExit(f"{e}\nSeed the library first: python \"Code/Provisioning/library.py\" "
                         f"seed --only {TEXTURE}")
    entry = store.find(TEXTURE)
    texture = store.path_of(entry.asset_id, "texture") if entry else None
    if texture is None or not Path(texture).is_file():
        raise SystemExit(f"the library at {store.root} has no {TEXTURE} texture file.\n"
                         f"Run: python \"Code/Provisioning/library.py\" seed --only {TEXTURE}")

    lab = validated(build_lab(placeholder))
    names = bundle.bundle_names(lab["labId"], override=BUNDLE_NAME)
    folder = out / names.folder
    if folder.exists():
        shutil.rmtree(folder)
    bundle.create_layout(out, names)
    models = folder / bundle.MODEL_DIR
    models.mkdir()

    with tempfile.TemporaryDirectory() as work:
        shutil.copyfile(build_dna(Path(work) / "dna"), models / f"{DNA_MODEL}.glb")
    build_arrow(models / f"{ARROW_MODEL}.glb")
    shutil.copyfile(texture, folder / bundle.TEXTURE_DIR / f"{TEXTURE}.jpg")
    for clip in lab["modules"][0]["clips"]:
        bundle.write_wav(folder / bundle.AUDIO_DIR / f"{clip['audioClip']}.wav", beep())
    (folder / bundle.CREDITS_FILE).write_text(
        credits_block(f"{bundle.TEXTURE_DIR}/{TEXTURE}.jpg", entry), encoding="utf-8")
    (folder / names.json_file).write_text(json.dumps(lab, indent=2) + "\n", encoding="utf-8")
    return bundle.zip_bundle(folder)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Build the headset importer's test bundle.")
    ap.add_argument("--out", default=str(DEFAULT_OUT), help="folder for the bundle and its zip")
    ap.add_argument("--library", help="asset library folder (default: as library.py)")
    ap.add_argument("--placeholder", action="store_true",
                    help=f"add an object whose prefab ({MISSING_MODEL}) nothing provides, to see "
                         "the placeholder; that bundle fails validate --complete on purpose")
    args = ap.parse_args(argv)

    zip_path = build_bundle(Path(args.out), args.library, args.placeholder)
    report = bundle.validate_bundle(zip_path, complete=not args.placeholder)
    bundle._print_report(report)
    if not report.ok:
        return 1
    print(f"\nwrote {zip_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
