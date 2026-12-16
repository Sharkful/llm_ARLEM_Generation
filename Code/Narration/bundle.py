"""
Lab resources zip: naming, layout, zipping and validation (#92).

The headset downloads ``<lab id>.zip``, unpacks it into ``lab_resources/`` and
opens ``lab_resources/<lab id>/``, taking the first ``.json`` it finds there. So
the zip's single top-level folder must have the zip's own name:

    <Name>Lab.zip
      <Name>Lab/
        Audios/<audioClip>.wav     24 kHz, 16-bit PCM, mono; one per narrated clip
        Models/<prefab>.glb        optional; provided models (#105)
        Textures/<texture>.jpg     JPEG, 2048 px or less
        Videos/
        CREDITS.txt                optional; credits for CC-BY assets (#105)
        <Lab_Name>.json            the lab, json_lab v2.0 format

Code/HEADSET_CONTRACT.md is the contract (what the headset loads and how);
NARRATION.md ("Resources zip") has the rules behind the audio checks.

    python "Code/Narration/bundle.py" names    <lab.json> [--bundle-name NAME]
    python "Code/Narration/bundle.py" zip      <bundle folder> [--out ZIP]
    python "Code/Narration/bundle.py" validate <zip or bundle folder> [...]

``validate`` exits with code 1 if any bundle has errors.
"""

from __future__ import annotations

import argparse
import base64
import io
import json
import os
import re
import struct
import sys
import tempfile
import wave
import zipfile
import zlib
from dataclasses import dataclass, field
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
_SCHEMAS = PROJECT_ROOT / "Code" / "Schemas"

AUDIO_DIR = "Audios"
TEXTURE_DIR = "Textures"
VIDEO_DIR = "Videos"
SUBDIRS = (AUDIO_DIR, TEXTURE_DIR, VIDEO_DIR)
MODEL_DIR = "Models"           # optional: only bundles with provided models have it
CREDITS_FILE = "CREDITS.txt"   # optional; not .json, since the headset opens the first .json

# Headset contract (#105, Code/HEADSET_CONTRACT.md).
# The moon-lab prefabs built into the app, compared ignoring case (Unity's
# Resources.Load does); kept equal to lab_metrics.KNOWN_PREFABS by the
# provisioning smoke test. demoPrefab is the module's own system object.
# BUILTIN_SPELLING is how the app spells them. Whether the headset loads one written
# in another case has not been checked on a device, so a lab that does gets a warning.
BUILTIN_SPELLING = {s.lower(): s for s in (
    "SunPrefab", "moveableSphere", "clickableSphere", "tinySphere", "textPrefab",
    "robotIdle", "demoPrefab")}
BUILTIN_PREFABS = frozenset(BUILTIN_SPELLING)
# In the app's Resources/Prefabs/ but not for labs: the headset's own nav button,
# which it places itself in every module, and the empty container it builds shapes
# and models in. They load, so they are not "missing"; a lab that names one gets a
# warning.
HEADSET_ONLY_PREFABS = frozenset({"demobuttonprefab", "labobject"})
# The empty container the headset builds shapes and models in: a lab that names it
# gets an object with nothing to see, so it counts as missing.
HEADSET_CONTAINER = "labobject"
# The shapes the headset builds itself (its LabShapes): no file is shipped. Each fits
# a 1 m cube at scale 1. The headset matches these ignoring case; a bundle writes
# them exactly.
PRIMITIVES = ("spherePrimitive", "cubePrimitive", "planePrimitive",
              "quadPrimitive", "cylinderPrimitive", "capsulePrimitive",
              "arrowPrimitive", "conePrimitive", "torusPrimitive",
              "domePrimitive", "gridPrimitive", "panelPrimitive")
MAX_MODEL_TRIANGLES = 50_000      # per model file (= library.MAX_MODEL_TRIANGLES)
MAX_MODULE_TRIANGLES = 300_000    # provided models in one module, every object counted
MAX_TEXTURE_SIDE = 2048           # px, textures and images inside a GLB
# glTF extensions a GLB may *require*: what glTFast reads without extra packages.
ALLOWED_REQUIRED_EXTENSIONS = frozenset({"KHR_materials_unlit", "KHR_texture_transform",
                                         "KHR_mesh_quantization"})
TINT_MATERIAL = "tint"            # the material a lab's color paints; others keep theirs

# The one audio format the bundle carries. Both cloud providers return this
# natively, so nothing is resampled or lossy-encoded.
WAV_SAMPLE_RATE = 24_000
WAV_SAMPLE_WIDTH = 2  # bytes, i.e. 16-bit
WAV_CHANNELS = 1

SAFE_NAME = re.compile(r"^[A-Za-z0-9_-]+$")
# A fixed timestamp keeps zips byte-identical when their contents are.
_ZIP_DATE = (1980, 1, 1, 0, 0, 0)


# ── Names ─────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class BundleNames:
    folder: str      # zip stem and its top-level folder, e.g. "DnaStructureReplicationLab"
    json_file: str   # e.g. "Dna_Structure_Replication.json"

    @property
    def zip_file(self) -> str:
        return f"{self.folder}.zip"


def _name_words(text: str) -> list[str]:
    """Words of a labId, split on any non-alphanumeric run, minus standalone
    'lab' words (so a labId like 'vsepr_theory_lab' doesn't become 'LabLab')."""
    words = [w for w in re.split(r"[^A-Za-z0-9]+", text or "") if w]
    return [w for w in words if w.lower() != "lab"]


def _cap(word: str) -> str:
    # Capitalize the first letter only, so acronyms like 'GP1' or 'AR' survive.
    return word[:1].upper() + word[1:]


def bundle_names(lab_id: str, override: str | None = None) -> BundleNames:
    """Zip/folder and JSON names for a lab.

    Derived from ``labId``: 'dna_structure_replication' gives
    ``DnaStructureReplicationLab`` and ``Dna_Structure_Replication.json``.
    ``override`` replaces the folder (and zip) name, e.g. to match the id a lab
    has on the server; the JSON name still comes from ``labId`` when it can,
    since the headset opens whichever ``.json`` it finds.
    """
    words = _name_words(lab_id)
    if override is not None:
        if not SAFE_NAME.match(override):
            raise ValueError(
                f"bundle name {override!r} must use only letters, digits, '_' and '-'"
            )
        folder = override
    elif words:
        folder = "".join(_cap(w) for w in words) + "Lab"
    else:
        raise ValueError(
            f"labId {lab_id!r} has no usable words for a bundle name; pass a bundle name"
        )
    if not words:
        words = _name_words(re.sub(r"Lab$", "", folder)) or [folder]
    return BundleNames(folder=folder, json_file="_".join(_cap(w) for w in words) + ".json")


# ── Lab references ────────────────────────────────────────────────────


def _audio_entries(lab) -> tuple[list[str], list[str]]:
    """One walk over the lab's modules and clips, giving

    - every ``Clip.audioClip`` in module and clip order, exactly as written: the
      headset looks up that raw string, so names are not trimmed, and ``None``
      and ``""`` mean no audio
    - the shape problems that stop a clip's audio from being checked, one
      message each (wrong-typed modules, clips or ``audioClip``)
    """
    if not isinstance(lab, dict):
        return [], [f"the lab JSON is a {type(lab).__name__}, not an object"]
    modules = lab.get("modules")
    if not isinstance(modules, list):
        return [], [f"'modules' is a {type(modules).__name__}, not a list"]
    refs: list[str] = []
    problems: list[str] = []
    for m, module in enumerate(modules, 1):
        if not isinstance(module, dict):
            problems.append(f"module {m} is a {type(module).__name__}, not an object")
            continue
        clips = module.get("clips")
        if not isinstance(clips, list):
            problems.append(f"module {m} 'clips' is a {type(clips).__name__}, not a list")
            continue
        for c, clip in enumerate(clips, 1):
            if not isinstance(clip, dict):
                problems.append(f"module {m} clip {c} is a {type(clip).__name__}, not an object")
                continue
            name = clip.get("audioClip")
            if isinstance(name, str):
                if name != "":
                    refs.append(name)
            elif name is not None:
                problems.append(f"module {m} clip {c} audioClip is a "
                                f"{type(name).__name__}, not a string")
    return refs, problems


def audio_clip_refs(lab) -> list[str]:
    """Every ``Clip.audioClip`` in the lab, exactly as written (see ``_audio_entries``)."""
    return _audio_entries(lab)[0]


def audio_clip_problems(lab) -> list[str]:
    """Shape problems that stop clips' audio from being checked (see ``_audio_entries``)."""
    return _audio_entries(lab)[1]


def sound_effect_refs(lab: dict) -> list[str]:
    """``CheckAngleComponent.audioClipSuccess`` values: sound effects, not narration."""
    found: list[str] = []

    def walk(obj):
        if isinstance(obj, dict):
            value = obj.get("audioClipSuccess")
            if isinstance(value, str) and value != "":
                found.append(value)
            for v in obj.values():
                walk(v)
        elif isinstance(obj, list):
            for v in obj:
                walk(v)

    walk(lab)
    return found


def asset_refs(lab) -> tuple[dict[str, list[str]], dict[str, list[str]]]:
    """``(prefabs, textures)``: every ``SceneObject.prefab`` and ``.texture`` value,
    exactly as written, each with the ``(module, object name)`` uses in order.
    Clip changes can't set either, so module objects are the only place."""
    prefabs: dict[str, list[tuple[int, str]]] = {}
    textures: dict[str, list[tuple[int, str]]] = {}
    modules = lab.get("modules") if isinstance(lab, dict) else None
    for m, module in enumerate(modules if isinstance(modules, list) else [], 1):
        objects = module.get("objects") if isinstance(module, dict) else None
        for obj in objects if isinstance(objects, list) else []:
            if not isinstance(obj, dict):
                continue
            name = obj.get("name") if isinstance(obj.get("name"), str) else "?"
            for key, found in (("prefab", prefabs), ("texture", textures)):
                value = obj.get(key)
                if isinstance(value, str) and value != "":
                    found.setdefault(value, []).append((m, name))
    return prefabs, textures


def provided_prefab(name: str) -> bool:
    """True when a ``prefab`` value has to come from ``Models/``: not a built-in
    (ignoring case, as Unity's Resources.Load does), not the headset's own nav
    button and not a primitive."""
    return (name.lower() not in BUILTIN_PREFABS and name.lower() not in HEADSET_ONLY_PREFABS
            and name not in PRIMITIVES)


def _colors(lab):
    """Every ``color`` / ``childColor`` list in the lab, wherever it appears."""
    if isinstance(lab, dict):
        for key, value in lab.items():
            if key in ("color", "childColor") and isinstance(value, list):
                yield value
            else:
                yield from _colors(value)
    elif isinstance(lab, list):
        for value in lab:
            yield from _colors(value)


def unit_range_color(color) -> bool:
    """A color written on a 0-1 scale instead of the schema's 0-255: four numbers,
    none above 1. Read as 0-255 that would be black and all but invisible (alpha
    at most 1 of 255), which nobody means, so this reading is never ambiguous in
    practice."""
    return (len(color) == 4
            and all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in color)
            and all(0 <= v <= 1 for v in color))


def normalize_colors(lab) -> int:
    """Rewrite 0-1 colors (``unit_range_color``) to 0-255 in place, rounding to
    whole numbers. Returns how many changed. For the bundled copy of a lab only."""
    changed = 0
    for color in _colors(lab):
        if unit_range_color(color):
            color[:] = [round(v * 255) for v in color]
            changed += 1
    return changed


def image_size(data: bytes) -> tuple[str, int, int] | None:
    """``(kind, width, height)`` of a PNG or JPEG from its header, else None."""
    if data[:8] == b"\x89PNG\r\n\x1a\n" and len(data) >= 24:
        w, h = struct.unpack(">II", data[16:24])
        return "png", w, h
    if data[:2] != b"\xff\xd8":
        return None
    i = 2
    while i + 4 <= len(data):
        if data[i] != 0xFF:
            return None
        marker = data[i + 1]
        if marker == 0xFF:          # fill byte
            i += 1
            continue
        i += 2
        if marker == 0x01 or 0xD0 <= marker <= 0xD8:   # markers with no length
            continue
        (seg,) = struct.unpack(">H", data[i:i + 2])
        if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7,
                      0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF) and i + 7 <= len(data):
            h, w = struct.unpack(">HH", data[i + 3:i + 7])
            return "jpeg", w, h
        i += seg
    return None


def inspect_glb(data: bytes) -> tuple[dict | None, list[str]]:
    """Read a GLB's header, JSON and embedded images, without third-party code.

    Returns ``(info, problems)``. ``info`` has ``triangles`` (every mesh counted
    once per node that uses it), ``materials`` (names) and ``images``
    (``(kind, width, height)``); it is None when the file can't be read at all.
    Problems: not a glTF 2.0 binary, a required extension glTFast can't read
    without extra packages, a file it points to outside itself, an image that
    isn't PNG or JPEG or is over ``MAX_TEXTURE_SIDE``.
    """
    if len(data) < 20 or data[:4] != b"glTF":
        return None, ["not a GLB (glTF binary) file"]
    version, length = struct.unpack("<II", data[4:12])
    if version != 2:
        return None, [f"is glTF version {version}, not 2"]
    if length > len(data):
        return None, [f"is cut short ({len(data)} of {length} bytes)"]
    chunks: dict[int, bytes] = {}
    i = 12
    while i + 8 <= length:
        size, kind = struct.unpack("<II", data[i:i + 8])
        chunks.setdefault(kind, data[i + 8:i + 8 + size])
        i += 8 + size + (-size % 4)
    try:
        doc = json.loads(chunks[0x4E4F534A])
        if not isinstance(doc, dict):
            raise ValueError("not an object")
    except (KeyError, ValueError, UnicodeDecodeError) as exc:
        return None, [f"has no readable glTF JSON ({_describe(exc)})"]
    binary = chunks.get(0x004E4942, b"")
    problems: list[str] = []

    def items(key):
        value = doc.get(key)
        return value if isinstance(value, list) else []

    required = {e for e in items("extensionsRequired") if isinstance(e, str)}
    for ext in sorted(required - ALLOWED_REQUIRED_EXTENSIONS):
        problems.append(f"requires the glTF extension {ext}, which the headset can't read")
    for b, buffer in enumerate(items("buffers")):
        if isinstance(buffer, dict) and "uri" in buffer:
            problems.append(f"buffer {b} points to a file outside the GLB")
    accessors, views = items("accessors"), items("bufferViews")

    def count(index):
        # Only a real index: -1 would silently read the last accessor
        if isinstance(index, bool) or not isinstance(index, int) or not 0 <= index < len(accessors):
            return 0
        try:
            return int(accessors[index]["count"])
        except (KeyError, TypeError, ValueError):
            return 0

    mesh_triangles = []
    for mesh in items("meshes"):
        total = 0
        prims = mesh.get("primitives") if isinstance(mesh, dict) else None
        for prim in prims if isinstance(prims, list) else []:
            if not isinstance(prim, dict):
                continue
            attributes = prim.get("attributes")
            n = count(prim["indices"]) if "indices" in prim else count(
                attributes.get("POSITION") if isinstance(attributes, dict) else None)
            mode = prim.get("mode", 4)
            total += n // 3 if mode == 4 else max(n - 2, 0) if mode in (5, 6) else 0
        mesh_triangles.append(total)
    uses = [0] * len(mesh_triangles)
    for node in items("nodes"):
        mesh = node.get("mesh") if isinstance(node, dict) else None
        if isinstance(mesh, int) and 0 <= mesh < len(uses):
            uses[mesh] += 1
    triangles = sum(t * max(u, 1) for t, u in zip(mesh_triangles, uses))

    images = []
    for n, image in enumerate(items("images")):
        if not isinstance(image, dict):
            continue
        raw = None
        uri = image.get("uri")
        if isinstance(uri, str):
            if not uri.startswith("data:"):
                problems.append(f"image {n} points to a file outside the GLB ({uri})")
                continue
            try:
                raw = base64.b64decode(uri.split(",", 1)[1])
            except (IndexError, ValueError):
                raw = None
        else:
            try:
                view = views[image["bufferView"]]
                start = int(view.get("byteOffset", 0))
                raw = binary[start:start + int(view["byteLength"])]
            except (AttributeError, IndexError, KeyError, TypeError, ValueError):
                raw = None
        size = image_size(raw) if raw else None
        if size is None:
            problems.append(f"image {n} is not a readable PNG or JPEG")
            continue
        images.append(size)
        if max(size[1], size[2]) > MAX_TEXTURE_SIDE:
            problems.append(f"image {n} is {size[1]}x{size[2]}, over {MAX_TEXTURE_SIDE} px")
    materials = [m.get("name") for m in items("materials") if isinstance(m, dict)]
    return {"triangles": triangles, "materials": materials, "images": images}, problems


# ── Building ──────────────────────────────────────────────────────────


def create_layout(parent: Path, names: BundleNames) -> Path:
    """Create ``<parent>/<folder>/{Audios,Textures,Videos}`` and return the folder."""
    folder = Path(parent) / names.folder
    for sub in SUBDIRS:
        (folder / sub).mkdir(parents=True, exist_ok=True)
    return folder


def write_wav(path: Path, pcm: bytes) -> None:
    """Write 16-bit mono 24 kHz PCM samples as a WAV file."""
    with wave.open(str(path), "wb") as w:
        w.setnchannels(WAV_CHANNELS)
        w.setsampwidth(WAV_SAMPLE_WIDTH)
        w.setframerate(WAV_SAMPLE_RATE)
        w.writeframes(pcm)


def zip_bundle(folder: Path, zip_path: Path | None = None) -> Path:
    """Zip a bundle folder as ``<folder name>.zip``, its contents under one
    top-level folder of the same name.

    Entries are sorted and carry a fixed timestamp, so the same contents always
    give the same bytes. Every directory gets its own entry, so empty
    ``Textures/`` and ``Videos/`` survive. The zip is written to a temp file and
    moved into place, so a crash never leaves a half-written zip. The finished
    zip is readable by everyone (0644), so a web server can serve it.
    """
    # abspath, not resolve(): '.' and '..' still give the folder's real name, and
    # a symlinked folder keeps the link's name (the name the headset needs).
    folder = Path(os.path.abspath(folder))
    if not folder.is_dir():
        raise FileNotFoundError(f"bundle folder not found: {folder}")
    zip_path = Path(os.path.abspath(zip_path)) if zip_path else folder.parent / f"{folder.name}.zip"
    if zip_path.stem != folder.name:
        raise ValueError(
            f"zip name {zip_path.name!r} must match its folder {folder.name!r}; "
            "the headset opens the folder named after the zip"
        )

    paths = sorted(folder.rglob("*"), key=lambda p: p.relative_to(folder).as_posix())
    fd, tmp = tempfile.mkstemp(dir=zip_path.parent, suffix=".zip.tmp")
    os.close(fd)
    try:
        with zipfile.ZipFile(tmp, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr(_dir_info(folder.name + "/"), b"")
            for p in paths:
                arc = f"{folder.name}/{p.relative_to(folder).as_posix()}"
                if p.is_dir():
                    zf.writestr(_dir_info(arc + "/"), b"")
                else:
                    info = zipfile.ZipInfo(arc, date_time=_ZIP_DATE)
                    info.compress_type = zipfile.ZIP_DEFLATED
                    info.external_attr = 0o644 << 16
                    zf.writestr(info, p.read_bytes())
        os.chmod(tmp, 0o644)  # mkstemp creates the file owner-only (0600)
        os.replace(tmp, zip_path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return zip_path


def _dir_info(name: str) -> zipfile.ZipInfo:
    info = zipfile.ZipInfo(name, date_time=_ZIP_DATE)
    info.external_attr = (0o40755 << 16) | 0x10  # directory, for unzip tools and Windows
    return info


# ── Validation ────────────────────────────────────────────────────────


@dataclass
class Report:
    path: str
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    # Models and textures the lab names that the bundle doesn't carry. The headset
    # shows a placeholder for them, so they are not errors unless a complete
    # bundle is required (provisioning's final check, ``validate --complete``).
    missing: list[str] = field(default_factory=list)
    # The same, as {"kind": "model" | "texture", "name"}, one per ``missing`` line.
    missing_refs: list[dict] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors

    @property
    def complete(self) -> bool:
        return not self.errors and not self.missing


def _listing(path: Path) -> tuple[set[str], set[str], dict]:
    """(dirs, files, reader) for a zip or a folder, as '/'-separated paths
    relative to where the zip would be unpacked. ``reader[name]()`` gives bytes."""
    dirs: set[str] = set()
    files: set[str] = set()
    reader: dict = {}
    if path.is_dir():
        base = path.parent
        dirs.add(path.name)
        for p in path.rglob("*"):
            rel = p.relative_to(base).as_posix()
            if p.is_dir():
                dirs.add(rel)
            else:
                files.add(rel)
                reader[rel] = p.read_bytes
    else:
        # Bundles are a few MB, so read entries up front and close the zip.
        with zipfile.ZipFile(path) as zf:
            for info in zf.infolist():
                name = info.filename.rstrip("/")
                if not name:
                    continue
                if info.is_dir():
                    dirs.add(name)
                else:
                    files.add(name)
                    reader[name] = (lambda data=zf.read(info.filename): data)
    # Parent folders are implied by the paths under them.
    for name in list(files) + list(dirs):
        parts = name.split("/")
        for i in range(1, len(parts)):
            dirs.add("/".join(parts[:i]))
    return dirs, files, reader


def _describe(exc: BaseException) -> str:
    """An exception's message, or its type name when it has none."""
    return str(exc) or type(exc).__name__


def _check_wav(data: bytes) -> str | None:
    try:
        with wave.open(io.BytesIO(data), "rb") as w:
            fmt = (w.getnchannels(), w.getsampwidth(), w.getframerate(), w.getcomptype())
            frames = w.getnframes()
    except (wave.Error, EOFError) as exc:
        return f"not a readable PCM WAV ({exc})"
    want = (WAV_CHANNELS, WAV_SAMPLE_WIDTH, WAV_SAMPLE_RATE, "NONE")
    if fmt != want:
        ch, width, rate, comp = fmt
        return (f"is {rate} Hz, {8 * width}-bit, {ch} channel(s), compression {comp}; "
                f"expected {WAV_SAMPLE_RATE} Hz, 16-bit, mono PCM")
    if frames == 0:
        return "has no audio"
    return None


def _uses(found: list[tuple[int, str]]) -> str:
    shown = ", ".join(f"{name!r} (module {m})" for m, name in found[:3])
    return shown + (f" and {len(found) - 3} more" if len(found) > 3 else "")


def _check_assets(lab, json_name: str, models: dict[str, dict], textures: set[str],
                  report: Report) -> None:
    """The lab's prefab, texture and color values against the bundle's files."""
    warn = report.warnings.append
    prefabs, texture_refs = asset_refs(lab)

    def miss(kind: str, name: str, message: str) -> None:
        report.missing.append(message)
        report.missing_refs.append({"kind": "model" if kind == "prefab" else kind, "name": name})
    lower_models = {s.lower(): s for s in models}
    lower_textures = {s.lower(): s for s in textures}
    lower_primitives = {p.lower(): p for p in PRIMITIVES}

    def absent(kind, name, lower, folder, ext, found):
        if not SAFE_NAME.match(name):
            return miss(kind, name, f"{kind} {name!r} is not a safe file name (letters, digits, '_' "
                        f"and '-' only; no extension), used by {_uses(found)}")
        hint = (f"; {folder}/{lower[name.lower()]}.{ext} differs only in case"
                if name.lower() in lower else "")
        miss(kind, name, f"{kind} {name!r} has no {folder}/{name}.{ext}{hint}, used by {_uses(found)}")

    for name, found in prefabs.items():
        if name.lower() in lower_primitives and name not in PRIMITIVES:
            miss("prefab", name, f"prefab {name!r} must be written {lower_primitives[name.lower()]!r} "
                 f"(a shape's name is exact), used by {_uses(found)}")
        elif name.lower() == HEADSET_CONTAINER and name not in models:
            miss("prefab", name, f"prefab {name!r} is the headset's own empty container (it builds shapes "
                 f"and models in it), so the object would show nothing; used by {_uses(found)}")
        elif name.lower() in HEADSET_ONLY_PREFABS and name not in models:
            warn(f"prefab {name!r} is the headset's own nav button, which it adds to "
                 f"every module itself; used by {_uses(found)}")
        elif (name.lower() in BUILTIN_SPELLING and name != BUILTIN_SPELLING[name.lower()]
              and name not in models):
            warn(f"prefab {name!r} is spelled {BUILTIN_SPELLING[name.lower()]!r} in the app; "
                 f"whether the headset loads another case is not checked, used by {_uses(found)}")
        elif provided_prefab(name) and name not in models:
            absent("prefab", name, lower_models, MODEL_DIR, "glb", found)
    for name, found in texture_refs.items():
        if name not in textures:
            absent("texture", name, lower_textures, TEXTURE_DIR, "jpg", found)
    for stem in sorted(set(models) - set(prefabs)):
        warn(f"{MODEL_DIR}/{stem}.glb is not used by any object")
    for stem in sorted(textures - set(texture_refs)):
        warn(f"{TEXTURE_DIR}/{stem}.jpg is not used by any object")

    # Budget per module (each object counted), and colors or textures with nothing
    # to paint: on the object itself or in a clip change that targets it.
    modules = lab.get("modules") if isinstance(lab, dict) else None
    for m, module in enumerate(modules if isinstance(modules, list) else [], 1):
        objects = module.get("objects") if isinstance(module, dict) else None
        total = 0
        untintable: dict[str, str] = {}   # object name -> its model, when it has no tint material
        for obj in objects if isinstance(objects, list) else []:
            prefab = obj.get("prefab") if isinstance(obj, dict) else None
            info = models.get(prefab) if isinstance(prefab, str) else None
            if info is None:
                continue
            total += info["triangles"]
            # The headset compares the material's name ignoring case
            if any(isinstance(n, str) and n.lower() == TINT_MATERIAL for n in info["materials"]):
                continue
            if isinstance(obj.get("name"), str):
                untintable[obj["name"]] = prefab
            for key in ("color", "texture"):
                if obj.get(key) is not None:
                    warn(f"object {obj.get('name')!r} (module {m}) sets a {key}, but "
                         f"{MODEL_DIR}/{prefab}.glb has no {TINT_MATERIAL!r} material "
                         "for it to paint")
        clips = module.get("clips") if isinstance(module, dict) else None
        for c, clip in enumerate(clips if isinstance(clips, list) else [], 1):
            changes = clip.get("changes") if isinstance(clip, dict) else None
            for change in changes if isinstance(changes, list) else []:
                target = change.get("target") if isinstance(change, dict) else None
                if not isinstance(target, str) or target not in untintable:
                    continue
                if change.get("color") is not None:   # a clip change can't set a texture
                    warn(f"clip {c} (module {m}) sets a color on {target!r}, but "
                         f"{MODEL_DIR}/{untintable[target]}.glb has no {TINT_MATERIAL!r} "
                         "material for it to paint")
        if total > MAX_MODULE_TRIANGLES:
            warn(f"module {m} shows {total} triangles of provided models, "
                 f"over {MAX_MODULE_TRIANGLES}")

    unit = [c for c in _colors(lab) if unit_range_color(c)]
    if unit:
        warn(f"{json_name}: {len(unit)} color(s) are on a 0-1 scale, e.g. {unit[0]}; "
             "the headset guesses 0-1 only when no value is above 1, so a bundle "
             "carries 0-255 (bundle.normalize_colors converts them)")


def validate_bundle(path: Path | str, complete: bool = False) -> Report:
    """Check a resources zip (or the folder it is built from) against the layout.

    Errors: a damaged zip, a wrong top-level folder, missing subfolders, not
    exactly one lab JSON, a JSON that isn't a valid json_lab ``Lab`` (or whose
    modules/clips have the wrong shape), stray files, files in Audios/ that
    aren't flat lowercase ``.wav``, a WAV in the wrong format, and a clip
    ``audioClip`` (exactly as written) with no matching ``Audios/<name>.wav``.
    Warnings: audio files no clip refers to, and sound effects
    (``audioClipSuccess``) with no file in Audios/.

    Provided assets (#105, Code/HEADSET_CONTRACT.md): ``Models/`` holds flat,
    lowercase ``.glb`` files that are readable glTF 2.0 binaries within the
    budgets; ``Textures/`` flat, lowercase ``.jpg`` JPEGs of 2048 px or less;
    ``CREDITS.txt`` is UTF-8 text. A ``prefab`` that isn't a built-in or a
    primitive with no ``Models/<prefab>.glb``, and a ``texture`` with no
    ``Textures/<texture>.jpg``, go in ``Report.missing`` (errors when
    ``complete``). Warnings: model or texture files the lab doesn't use, a
    module whose provided models are over ``MAX_MODULE_TRIANGLES``, a model
    whose ``color`` has no ``tint`` material to paint, and 0-1 colors.
    """
    report = Report(str(path))
    # abspath, not resolve(): '.' and '..' still give the real name, and a
    # symlinked zip or folder is checked by the link's name, not its target's.
    path = Path(os.path.abspath(path))
    err, warn = report.errors.append, report.warnings.append

    if not path.exists():
        err("path does not exist")
        return report
    if path.is_file() and not zipfile.is_zipfile(path):
        err("not a zip file")
        return report

    try:
        dirs, files, reader = _listing(path)
    except (zipfile.BadZipFile, zlib.error, EOFError, OSError,
            NotImplementedError, RuntimeError) as exc:
        # NotImplementedError: unsupported compression method; RuntimeError:
        # an encrypted entry. Either way the headset can't unpack it.
        what = "zip is damaged" if path.is_file() else "cannot read the bundle folder"
        err(f"{what} ({_describe(exc)})")
        return report

    def read(name: str) -> bytes | None:
        """An entry's bytes, or None after recording why it couldn't be read
        (folder files are read lazily, so e.g. a broken symlink fails here)."""
        try:
            return reader[name]()
        except OSError as exc:
            err(f"{name} cannot be read ({_describe(exc)})")
            return None
    tops = {n.split("/")[0] for n in dirs | files}
    if len(tops) != 1:
        err(f"needs exactly one top-level folder, found {sorted(tops) or 'none'}")
        return report
    root = tops.pop()
    if root in files:
        err(f"top-level entry {root!r} is a file, not a folder")
        return report
    if path.is_file() and root != path.stem:
        err(f"top-level folder {root!r} must match the zip name {path.stem!r}")

    for sub in SUBDIRS:
        if f"{root}/{sub}" not in dirs:
            err(f"missing folder {root}/{sub}/")

    # Directly inside the root: the one lab JSON and nothing else.
    top_files = sorted(f for f in files if f.count("/") == 1)
    # Exactly '.json': the headset looks for that extension on a case-sensitive filesystem.
    jsons = [f for f in top_files if f.endswith(".json")]
    for f in top_files:
        if f in jsons:
            continue
        if f == f"{root}/{CREDITS_FILE}":
            data = read(f)
            if data is not None:
                try:
                    data.decode("utf-8")
                except UnicodeDecodeError:
                    err(f"{f} is not UTF-8 text")
            continue
        if f.lower().endswith(".json"):
            err(f"unexpected file {f} (the lab JSON's extension must be lowercase .json)")
        else:
            err(f"unexpected file {f} (only the lab JSON belongs at the top)")
    extra_dirs = sorted(d for d in dirs if d.count("/") == 1
                        and d.split("/")[1] not in SUBDIRS + (MODEL_DIR,))
    for d in extra_dirs:
        err(f"unexpected folder {d}/")
    if len(jsons) != 1:
        err(f"needs exactly one lab JSON in {root}/, found {len(jsons)}")

    # Audios/: flat, .wav only, the right format.
    audio_prefix = f"{root}/{AUDIO_DIR}/"
    wav_names: set[str] = set()
    for f in sorted(files):
        if not f.startswith(audio_prefix):
            continue
        rel = f[len(audio_prefix):]
        stem, dot, ext = rel.rpartition(".")
        if "/" in rel:
            err(f"{f}: Audios/ must be flat (no subfolders)")
        elif ext != "wav" or not dot:
            # Exactly '.wav': the headset's filesystem is case-sensitive.
            err(f"{f}: Audios/ holds only .wav files (lowercase extension)")
        elif not SAFE_NAME.match(stem):
            err(f"{f}: file name must use only letters, digits, '_' and '-'")
        else:
            wav_names.add(stem)
            data = read(f)
            problem = _check_wav(data) if data is not None else None
            if problem:
                err(f"{f} {problem}")
    for d in sorted(dirs):
        if d.startswith(audio_prefix):
            err(f"{d}/: Audios/ must be flat (no subfolders)")

    # Models/ and Textures/: flat, one lowercase extension each, readable, in budget.
    models: dict[str, dict] = {}     # file stem -> inspect_glb info
    textures: set[str] = set()
    for folder, ext, kept in ((MODEL_DIR, "glb", models), (TEXTURE_DIR, "jpg", textures)):
        prefix = f"{root}/{folder}/"
        for d in sorted(dirs):
            if d.startswith(prefix):
                err(f"{d}/: {folder}/ must be flat (no subfolders)")
        seen: dict[str, str] = {}     # file name ignoring case -> the first file with it
        for f in sorted(files):
            if not f.startswith(prefix) or "/" in f[len(prefix):]:
                continue
            first = seen.setdefault(f.lower(), f)
            if first != f:
                # The headset matches Models/ names ignoring case and loads only one;
                # on Windows the two overwrite each other when the zip is unpacked.
                err(f"{f} and {first} differ only in case")
                continue
            stem, dot, got = f[len(prefix):].rpartition(".")
            if not dot or got != ext:
                err(f"{f}: {folder}/ holds only .{ext} files (lowercase extension)")
                continue
            if not SAFE_NAME.match(stem):
                err(f"{f}: file name must use only letters, digits, '_' and '-'")
                continue
            data = read(f)
            if data is None:
                continue
            if folder == MODEL_DIR:
                info, problems = inspect_glb(data)
                for problem in problems:
                    err(f"{f} {problem}")
                if info is None:
                    continue
                if info["triangles"] > MAX_MODEL_TRIANGLES:
                    err(f"{f} has {info['triangles']} triangles, over {MAX_MODEL_TRIANGLES}")
                kept[stem] = info
            else:
                size = image_size(data)
                if size is None or size[0] != "jpeg":
                    err(f"{f} is not a JPEG")
                    continue
                if max(size[1], size[2]) > MAX_TEXTURE_SIDE:
                    err(f"{f} is {size[1]}x{size[2]}, over {MAX_TEXTURE_SIDE} px")
                kept.add(stem)

    if len(jsons) != 1:
        return report
    raw = read(jsons[0])
    if raw is None:
        return report
    try:
        lab = json.loads(raw)
    except (ValueError, UnicodeDecodeError) as exc:
        err(f"{jsons[0]} is not valid JSON ({exc})")
        return report
    try:
        if str(_SCHEMAS) not in sys.path:
            sys.path.insert(0, str(_SCHEMAS))
        from json_lab import Lab
        Lab.model_validate(lab)
    except ImportError as exc:
        err(f"cannot load the json_lab schema to check {jsons[0]} ({exc})")
    except Exception as exc:  # pydantic.ValidationError, kept generic for one line
        first = str(exc).splitlines()
        err(f"{jsons[0]} is not a valid json_lab Lab: " + " ".join(first[:3]))

    refs, problems = _audio_entries(lab)
    for problem in problems:
        err(f"{jsons[0]}: {problem}")
    for name in dict.fromkeys(refs):
        if not SAFE_NAME.match(name):
            err(f"clip audioClip {name!r} is not a safe file name "
                "(letters, digits, '_' and '-' only; no spaces or extension)")
        elif name not in wav_names:
            err(f"clip audioClip {name!r} has no {AUDIO_DIR}/{name}.wav")
    _check_assets(lab, jsons[0], models, textures, report)
    if complete:
        report.errors.extend(f"missing: {m}" for m in report.missing)

    effects = sound_effect_refs(lab)
    for name in sorted(wav_names - set(refs) - set(effects)):
        warn(f"{AUDIO_DIR}/{name}.wav is not used by any clip")
    for name in dict.fromkeys(effects):
        if name not in wav_names:
            warn(f"sound effect audioClipSuccess {name!r} has no {AUDIO_DIR}/{name}.wav "
                 "(sound effects are outside narration)")
    return report


# ── CLI ───────────────────────────────────────────────────────────────


def _print_report(r: Report) -> None:
    print(f"{'OK  ' if r.ok else 'FAIL'} {r.path}")
    for e in r.errors:
        print(f"  error:   {e}")
    for w in r.warnings:
        print(f"  warning: {w}")
    if r.missing and not any(e.startswith("missing: ") for e in r.errors):
        print(f"  {len(r.missing)} model(s)/texture(s) not in the bundle "
              "(the headset shows a placeholder; --complete makes these errors):")
        for m in r.missing:
            print(f"  missing: {m}")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Lab resources zip: names, zipping, validation (#92).")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_names = sub.add_parser("names", help="print the bundle names for a lab file")
    p_names.add_argument("lab", type=Path)
    p_names.add_argument("--bundle-name", help="folder/zip name to use instead of the derived one")

    p_zip = sub.add_parser("zip", help="zip a bundle folder as <folder>.zip")
    p_zip.add_argument("folder", type=Path)
    p_zip.add_argument("--out", type=Path, help="zip path (its name must match the folder)")

    p_val = sub.add_parser("validate", help="check zips or bundle folders against the layout")
    p_val.add_argument("paths", type=Path, nargs="+")
    p_val.add_argument("--complete", action="store_true",
                       help="every model and texture the lab names must be in the bundle")

    args = ap.parse_args(argv)
    try:
        if args.cmd == "names":
            lab = json.loads(args.lab.read_text(encoding="utf-8"))
            names = bundle_names(lab.get("labId", ""), args.bundle_name)
            print(f"zip:    {names.zip_file}\nfolder: {names.folder}/\njson:   {names.json_file}")
            return 0
        if args.cmd == "zip":
            print(zip_bundle(args.folder, args.out))
            return 0
    except (ValueError, FileNotFoundError, json.JSONDecodeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    reports = [validate_bundle(p, complete=args.complete) for p in args.paths]
    for r in reports:
        _print_report(r)
    return 0 if all(r.ok for r in reports) else 1


if __name__ == "__main__":
    sys.exit(main())
