"""
Rewrite a lab's simple-shape and UI-like objects (#109; spec: PROVISIONING.md,
"Simple shapes" and "UI-like prefabs"). The full run (``provision_lab.py``, #113)
calls ``rewrite_run`` with the models and textures it made and found; this CLI reads
a ``provision_lab.py --dry-run`` manifest and writes a **copy** of the lab in which

- an object whose model the plan routed to ``shape`` names a headset primitive
  shape (``arrowPrimitive``, ...: ``shapes.PRIMITIVE_PREFABS``, the names in
  Code/HEADSET_CONTRACT.md) or the provided thin ring (``ringShape``), keeping its
  scale, color, texture and components;
- an object whose model or texture the library has (by name, alias or the reuse
  judge, a texture on a headset shape included) names the library entry;
- a UI-like object (route ``ui``) becomes a **panel** with the same name, scale,
  color and every component the lab gave it, plus ``textPrefab`` children that carry
  its text. Text the lab wrote (on the object or in clip changes) is kept and moved
  to the children; where there is none, one LLM call per lab writes it from the
  module's narration.

The original lab is never edited. The copy must validate as a json_lab ``Lab``.

    python "Code/Provisioning/rewrite_lab.py" "Artifacts/Data/Provisioning/testing/<run>"
        [--no-llm] [--model KEY] [--panel auto|cube|panel|quad] [--lab PATH]
        [--library PATH] [--no-preview]

- ``<run>/rewritten/<lab file name>``: the rewritten lab.
- ``<run>/rewrite_results.json``: per asset what its objects became, per UI object
  the panel and its text, ``review_items`` (implied behaviour the lab gave no
  component for), shapes still waiting for an image, the LLM record and the checks.
- ``<run>/preview/ui_panels.png``: every panel drawn flat with its text, to review
  without a headset.

``--no-llm`` writes no text (no key needed): a panel with no text of its own gets its
name as a title. Exit codes: 0 rewritten; 1 the text call failed (the lab is still
rewritten, with names as titles) or the result is not a valid Lab; 2 bad input.
"""

from __future__ import annotations

import argparse
import contextvars
import copy
import json
import math
import re
import sys
import textwrap
from collections import Counter
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from pydantic import BaseModel, ConfigDict, Field, model_validator

HERE = Path(__file__).resolve().parent
PROJECT_ROOT = HERE.parent.parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import audit  # noqa: E402
import library  # noqa: E402
import llm  # noqa: E402
import routing  # noqa: E402
import shapes  # noqa: E402
from library import name_key  # noqa: E402

MANIFEST = "provisioning_manifest.json"
RESULTS = "rewrite_results.json"
TEXT_PREFAB = "textPrefab"

# The panel a UI-like object becomes: (shape, size at scale 1 as [x, y, z]).
PANELS = {"cube": (1.0, 1.0, 1.0), "panel": (1.0, 1.0, shapes.PANEL_DEPTH), "quad": (1.0, 1.0, 0.0)}
PANEL_CHOICES = ("auto", *PANELS)
# Text layout, a first try to be judged on the headset. The size follows the schema ("72pt
# font is 1m tall"); the moon lab's own labels contradict it, and the contract leaves text
# size open until it is seen on the device (HEADSET_CONTRACT.md, "Still open", 4).
FONT_SIZE = 30                 # the schema's default; the child's scale sets the real size
POINTS_PER_METER = 72.0
CHAR_WIDTH = 0.55              # average glyph width, in line heights
LINE_SPACING = 1.25            # line pitch, in line heights
MARGIN = 0.08                  # of the panel's width and height, each side
TEXT_GAP = 0.005               # meters between the panel's face and its text
MAX_LINE_SHARE = 0.5           # a line is at most this share of the panel's height
MIN_LINE_SHARE = 0.035         # ...and at least this (smaller is unreadable: it overflows instead)
TITLE_SHARE = 0.28             # of the text area, when a panel has a title and a body
MAX_TITLE, MAX_BODY = 60, 320  # characters the text call may write


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _rel(path: Path) -> str:
    try:
        return Path(path).resolve().relative_to(PROJECT_ROOT).as_posix()
    except ValueError:
        return str(Path(path).resolve())


def _r(x: float) -> float:
    return round(float(x), 4)


# ── What each asset becomes ───────────────────────────────────────────


def asset_decisions(manifest: dict, names: dict[str, str],
                    provided: Optional[dict] = None) -> tuple[dict, list[str]]:
    """(kind, name key) -> what the plan says its objects become, from a dry-run
    manifest. ``names``: library asset_id -> the name a lab uses for it. A decision is
    ``{"how", "prefab"?, "texture"?, ...}`` with ``how`` one of ``library`` (the entry's
    name), ``shape``, ``ui``, ``provided`` (a file the full run made or found for it:
    ``provided`` maps (kind, name key) to ``{"prefab" or "texture": the name it ships
    as, "route": ...}``) or ``left`` (nothing provides it). Also the problems found (an
    entry the library no longer has)."""
    provided = provided or {}
    problems: list[str] = []
    assets = manifest.get("assets") or []
    by_key = {(a["kind"], name_key(a["name"])): a for a in assets}

    def entry_name(asset_id: str, asset: dict) -> Optional[str]:
        if asset_id in names:
            return names[asset_id]
        problems.append(f"{asset['name']}: library entry {asset_id!r} is not in this library")
        return None

    def decide(a: dict, seen: frozenset = frozenset()) -> dict:
        status, plan = a.get("status"), a.get("plan") or {}
        if status == "available":
            name = entry_name(a["library"]["asset_id"], a)
            if name is None:
                return {"how": "left", "route": "library"}
            return {"how": "library", "matched": a["library"].get("matched", "name"),
                    "asset_id": a["library"]["asset_id"],
                    "prefab" if a["kind"] == "model" else "texture": name}
        if status == "reused":
            u = a["reuse"]
            out = {"how": "library", "matched": u.get("decision", "reuse")}
            if u.get("decision") == "textured_shape":
                out["prefab"] = shapes.prefab_for(u["shape"])
                out["shape"] = u["shape"]
            elif u.get("asset_id"):
                name = entry_name(u["asset_id"], a)
                if name is None:
                    return {"how": "left", "route": "library"}
                out["asset_id"] = u["asset_id"]
                out["prefab" if a["kind"] == "model" else "texture"] = name
            if u.get("texture_id"):
                tex = entry_name(u["texture_id"], a)
                if tex is not None:
                    out["texture"], out["texture_id"] = tex, u["texture_id"]
            return out
        if status == "merged":
            key = (a["kind"], name_key(plan.get("same_as") or ""))
            target = by_key.get(key)
            if target is None or key in seen:
                return {"how": "left", "route": plan.get("route")}
            return {**decide(target, seen | {key}), "same_as": target["name"]}
        if status == "planned" and plan.get("route") == "shape" and plan.get("shape") in shapes.SHAPES:
            return {"how": "shape", "shape": plan["shape"], "prefab": shapes.prefab_for(plan["shape"]),
                    "wants_image": plan.get("form") == "textured_primitive",
                    "search_keywords": plan.get("search_keywords") or []}
        if status == "planned" and plan.get("route") == "ui":
            return {"how": "ui", "description": plan.get("description", ""),
                    "implied_behaviour": plan.get("implied_behaviour")}
        if (a["kind"], name_key(a["name"])) in provided:
            return {"how": "provided", **provided[(a["kind"], name_key(a["name"]))]}
        return {"how": "left", "route": plan.get("route") if status in ("planned", "flagged") else status}

    return {key: decide(a) for key, a in by_key.items()}, problems


# ── The text call ─────────────────────────────────────────────────────

_SCOPE: contextvars.ContextVar = contextvars.ContextVar("panel_text_scope", default=None)


@contextmanager
def panel_text_scope(ids: list[str]):
    """Check ``PanelTexts`` responses against these panel ids while inside."""
    token = _SCOPE.set({i.lower(): i for i in ids})
    try:
        yield
    finally:
        _SCOPE.reset(token)


class PanelText(BaseModel):
    # Lenient fields, checked in PanelTexts._check (all problems in one error); the
    # schema the LLM sees stays strict (routing.strict_schema).
    model_config = ConfigDict(json_schema_extra=routing.strict_schema(set()))

    id: str = Field(description="The panel's id, exactly as listed (e.g. 'm2/summaryPanel').")
    title: str = Field("", description=f"A short heading, at most {MAX_TITLE} characters; empty when "
                                       "the panel needs none (a button or slider label goes in body).")
    body: str = Field("", description=f"What the panel shows, at most {MAX_BODY} characters: plain "
                                      "text, short lines, a line break between items. Empty when the "
                                      "title says it all.")


class PanelTexts(BaseModel):
    panels: list[PanelText] = Field(default_factory=list, description="One entry per listed panel.")

    @model_validator(mode="after")
    def _check(self):
        listed = _SCOPE.get()
        if listed is None:
            return self
        problems, seen = [], set()
        for p in self.panels:
            k = p.id.strip().lower()
            if k not in listed:
                problems.append(f"{p.id!r} is not one of the listed panels")
                continue
            if k in seen:
                problems.append(f"{listed[k]!r} is written more than once")
                continue
            seen.add(k)
            p.id = listed[k]
            p.title, p.body = " ".join(p.title.split()), "\n".join(
                " ".join(line.split()) for line in p.body.splitlines() if line.strip())
            if not p.title and not p.body:
                problems.append(f"{p.id!r}: give a title, a body or both")
            if len(p.title) > MAX_TITLE:
                problems.append(f"{p.id!r}: the title has {len(p.title)} characters (at most {MAX_TITLE})")
            if len(p.body) > MAX_BODY:
                problems.append(f"{p.id!r}: the body has {len(p.body)} characters (at most {MAX_BODY})")
        missing = [name for k, name in listed.items() if k not in seen]
        if missing:
            problems.append("these listed panels are missing: " + ", ".join(missing))
        if problems:
            raise ValueError("Fix these problems and write every listed panel again:\n- "
                             + "\n- ".join(problems))
        return self


def _clip_text(text: str, limit: int = 400) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def text_prompt(lab: dict, panels: list[dict]) -> str:
    """``panels``: the UI objects that have no text of their own (``_ui_objects``)."""
    blocks = []
    for m_index in sorted({p["module"] for p in panels}):
        module = lab["modules"][m_index - 1]
        lines = [f"MODULE {m_index}: {module.get('moduleName', '')}",
                 f"about: {_clip_text(module.get('description', ''))}"]
        for clip in module.get("clips") or []:
            if clip.get("narration"):
                lines.append(f'narration ({clip.get("clipName", "")}): "{_clip_text(clip["narration"])}"')
        for p in (p for p in panels if p["module"] == m_index):
            obj = p["object"]
            w, h = p["size"]
            lines.append(f"PANEL {p['id']}")
            lines.append(f"  object \"{obj['name']}\", made as {obj.get('prefab')}: {p['description']}")
            lines.append(f"  about {w:.2f} m wide and {h:.2f} m high")
            if p["behaviours"]:
                lines.append(f"  components: {', '.join(p['behaviours'])}")
            if p.get("implied_behaviour"):
                lines.append(f"  students: {p['implied_behaviour']}")
            for meaning in p["changes"][:3]:
                lines.append(f"  a later clip changes it: {_clip_text(meaning, 200)}")
        blocks.append("\n".join(lines))
    return f"""You write the text shown on flat panels in an augmented-reality science lab on a headset. \
The lab was generated with panel objects (boards, readouts, controls) but no text for them. For each panel \
listed below, write what it shows when its module starts.

{routing.lab_summary(lab)}

{(chr(10) * 2).join(blocks)}

RULES
- Write every listed panel exactly once, with its id exactly as listed.
- Use only what the lab says: its objectives, the module and its narration. Don't add facts, numbers or \
steps the lab doesn't give.
- title: a short heading (at most {MAX_TITLE} characters), or empty. body: what the panel shows (at most \
{MAX_BODY} characters), in short lines with a line break between items, or empty.
- A control (a slider, a button, a dial) gets a short label of what it sets or does in body, and no title.
- A small panel gets few words: it must be readable at the size given.
- Plain text only: no markup, no bullets characters other than "-", no emoji.
"""


def write_texts(run_llm, lab: dict, panels: list[dict]) -> tuple[dict[str, PanelText], dict]:
    """(panel id -> its text, the call's record). No call with nothing to write."""
    if not panels:
        return {}, {**run_llm.describe(), "calls": 0}
    with panel_text_scope([p["id"] for p in panels]):
        result, record = run_llm.call(PanelTexts, text_prompt(lab, panels))
    return ({p.id: p for p in result.panels} if result is not None else {}), record


# ── Layout ────────────────────────────────────────────────────────────


def _size(scale) -> list[float]:
    return [max(abs(float(v)), 1e-3) for v in (scale or [1, 1, 1])][:3]


def _signed(scale) -> list[float]:
    """``_size`` with the lab's signs: a child's scale and position divide by these, so
    text under a mirrored panel (a negative scale) is not mirrored with it."""
    return [-m if float(v) < 0 else m for v, m in zip((scale or [1, 1, 1])[:3], _size(scale))]


def choose_panel(scale, choice: str = "auto") -> str:
    """The panel shape for a UI object. ``auto``: when the lab's scale is itself a
    board, bar or slab (clearly not uniform), a headset cube takes exactly that size;
    a roughly uniform scale says nothing about the board, so the headset's panel
    (thin, rounded corners, front facing -Z) gives it one."""
    if choice != "auto":
        return choice
    s = _size(scale)
    return "panel" if min(s) / max(s) > 0.5 else "cube"


def text_face(scale, panel: str) -> str:
    """Which face of the panel carries the text: ``front`` (-Z, facing a student who
    looks along +Z), ``top`` when the lab laid the panel flat (thinnest in Y), or
    ``side`` (-X) when the board stands facing sideways (thinnest in X)."""
    sx, sy, sz = (a * b for a, b in zip(_size(scale), PANELS[panel]))
    if sy < 0.5 * sz and sy <= sx:   # a tie (a rail along Z) goes to the long top face
        return "top"
    if sx < 0.5 * sz and sx < sy:
        return "side"
    return "front"


def face_size(scale, panel: str) -> tuple[float, float]:
    """(width, height) in meters of the face that carries the text."""
    s, dims = _size(scale), PANELS[panel]
    across, up = {"top": (0, 2), "side": (2, 1), "front": (0, 1)}[text_face(scale, panel)]
    return s[across] * dims[across], s[up] * dims[up]


def _wrap(text: str, width_chars: int) -> list[str]:
    out: list[str] = []
    for line in text.splitlines() or [""]:
        out += textwrap.wrap(line, width=max(width_chars, 4), break_long_words=True) or [""]
    return out


def fit_block(text: str, width: float, height: float, rewrap: bool) -> dict:
    """Fit ``text`` into ``width`` x ``height`` meters: the largest line height (up to
    ``MAX_LINE_SHARE`` of the height) at which its lines fit, wrapped by us when
    ``rewrap`` (the lab's own text keeps its line breaks). Returns {lines, line_height,
    overflow}."""
    top = max(height * MAX_LINE_SHARE, 1e-4)
    floor = max(height * MIN_LINE_SHARE, 1e-4) if rewrap else 1e-4
    # The lab's own text is measured, never changed (some labs write a line break as
    # the two characters "\\n", which TextMeshPro reads as one).
    own_lines = text.replace("\\n", "\n").splitlines() or [""]
    h = top
    while True:
        lines = _wrap(text, int(width / (CHAR_WIDTH * h))) if rewrap else own_lines
        longest = max((len(x) for x in lines), default=1) or 1
        fits = len(lines) * h * LINE_SPACING <= height * 1.0001 and longest * CHAR_WIDTH * h <= width * 1.0001
        if fits or h <= floor:
            return {"lines": lines, "line_height": h, "overflow": not fits}
        h = max(h * 0.92, floor)


def layout(blocks: list[dict], scale, panel: str) -> list[dict]:
    """Place text blocks (top to bottom) on a panel. Each block: {text, share, rewrap,
    measure?}. ``measure``: (text, font size, wrapText) triples a later clip puts on this child; the
    child is sized so the one needing the smallest scale still fits.
    Returns per block {text, position, scale, eulerAngles?, line_height, overflow}: the
    child object's local transform under the panel. The child's scale undoes the
    panel's (a child inherits it), so the text keeps its shape."""
    s, g = _size(scale), _signed(scale)
    dims = PANELS[panel]
    face = text_face(scale, panel)
    out_axis = {"top": 1, "side": 0, "front": 2}[face]
    width, height = face_size(scale, panel)
    area_w, area_h = width * (1 - 2 * MARGIN), height * (1 - 2 * MARGIN)
    total = sum(b["share"] for b in blocks) or 1.0
    placed, cursor = [], area_h / 2
    for b in blocks:
        region = area_h * b["share"] / total
        font = b.get("font_size") or FONT_SIZE
        # Text the lab marked wrapText is measured wrapped (never rewritten: see "text" below).
        fit = fit_block(b["text"], area_w, region, b["rewrap"] or bool(b.get("wrap")))
        # The scale at which this font size gives that line height (72 pt is 1 m at scale 1).
        world = fit["line_height"] / (font / POINTS_PER_METER)
        if not b["text"].strip() and b.get("measure"):
            world = None   # an empty label: only what the clips put on it sets its size
        for later, later_font, later_wrap in b.get("measure") or []:
            later_fit = fit_block(later, area_w, region, bool(later_wrap))
            later_world = later_fit["line_height"] / ((later_font or font) / POINTS_PER_METER)
            if world is None or later_world < world:
                world = later_world
                fit = {**later_fit, "line_height": later_world * font / POINTS_PER_METER}
        center = cursor - region / 2
        cursor -= region
        # Signed, so under a panel mirrored along this axis the text stays on the same world face.
        out_local = math.copysign(dims[out_axis] / 2 + TEXT_GAP / s[out_axis], g[out_axis])
        if face == "top":   # lying flat: the text faces up, its top away from the student
            position = [0.0, out_local, center / g[2]]
            child_scale = [world / g[0], world / g[2], world / g[1]]
            euler = [90, 0, 0]
        elif face == "side":   # standing sideways: the text on the -X face, facing -X
            position = [-out_local, center / g[1], 0.0]
            child_scale = [world / g[2], world / g[1], world / g[0]]
            euler = [0, 90, 0]
        else:
            position = [0.0, center / g[1], -out_local]
            child_scale = [world / g[0], world / g[1], world / g[2]]
            euler = None
        placed.append({"text": "\n".join(fit["lines"]) if b["rewrap"] else b["text"], "position": [_r(v) for v in position],
                       "scale": [_r(v) for v in child_scale], "eulerAngles": euler,
                       "line_height": _r(fit["line_height"]), "overflow": fit["overflow"],
                       "face": face, "offset": _r(center), "panel_size": [_r(width), _r(height)]})
    return placed


def text_color(panel_color) -> list[int]:
    """Black on a light panel, white on a dark one (the lab's colors are 0-255, though
    some labs write 0-1)."""
    if not panel_color:
        return [20, 20, 20, 255]
    rgb = [float(v) for v in panel_color[:3]]
    if max(rgb) <= 1.0:
        rgb = [v * 255 for v in rgb]
    luminance = 0.2126 * rgb[0] + 0.7152 * rgb[1] + 0.0722 * rgb[2]
    return [20, 20, 20, 255] if luminance > 140 else [255, 255, 255, 255]


# ── The rewrite ───────────────────────────────────────────────────────


def _text_component(text: str, color, font_size: int = FONT_SIZE) -> dict:
    return {"componentType": "textMeshPro", "text": text, "color": color, "fontSize": font_size,
            "wrapText": False}


def _ui_objects(lab: dict, decisions: dict, panel_choice: str) -> list[dict]:
    """Every UI-like object, with what the text call and the layout need."""
    out = []
    for m_index, module in enumerate(lab.get("modules", []), start=1):
        clip_text: dict[str, list[dict]] = {}
        clip_behaviour: dict[str, list[str]] = {}
        meanings: dict[str, list[str]] = {}
        for clip in module.get("clips") or []:
            for ch in clip.get("changes") or []:
                target = ch.get("target", "")
                clip_text.setdefault(target, []).extend(
                    c for c in ch.get("components") or [] if audit._is_text(c))
                clip_behaviour.setdefault(target, []).extend(audit._behaviours(ch.get("components")))
                meanings.setdefault(target, []).append(clip.get("changeMeaning", ""))
        for obj in module.get("objects", []):
            d = decisions.get(("model", name_key(obj.get("prefab") or "")))
            if d is None or d["how"] != "ui":
                continue
            own = [c for c in obj.get("components") or [] if audit._is_text(c)]
            panel = choose_panel(obj.get("scale"), panel_choice)
            size = face_size(obj.get("scale"), panel)
            own_behaviours = audit._behaviours(obj.get("components"))
            out.append({"id": f"m{m_index}/{obj.get('name', '')}", "module": m_index, "object": obj,
                        "panel": panel, "size": size, "own_text": own,
                        "clip_text": clip_text.get(obj.get("name", ""), []),
                        "behaviours": own_behaviours,
                        # as the audit counts them: a later clip can add the component
                        "all_behaviours": audit._merge_behaviours(
                            own_behaviours + clip_behaviour.get(obj.get("name", ""), [])),
                        "changes": [m for m in meanings.get(obj.get("name", ""), []) if m],
                        "description": d.get("description", ""),
                        "implied_behaviour": d.get("implied_behaviour")})
    return out


def _free_name(base: str, taken: set[str]) -> str:
    name, n = base, 2
    while name in taken:
        name, n = f"{base}{n}", n + 1
    taken.add(name)
    return name


def rewrite(lab: dict, decisions: dict, texts: dict[str, PanelText], *, panel_choice: str = "auto",
            no_text: bool = False) -> tuple[dict, dict]:
    """(the rewritten copy, a record of what changed). ``texts``: panel id -> the text
    the call wrote. ``no_text``: there was no text call, so a panel with no text of
    its own gets its name as a title."""
    new = copy.deepcopy(lab)
    ui = {u["id"]: u for u in _ui_objects(new, decisions, panel_choice)}
    per_asset: dict[tuple, dict] = {}
    panels, review, pending_images, left = [], [], {}, Counter()

    def count(kind: str, name: str, d: dict, obj_name: str, **fields) -> None:
        rec = per_asset.setdefault((kind, name_key(name)), {
            "name": name, "kind": kind, "how": d["how"], "objects": [],
            **{k: d[k] for k in ("matched", "asset_id", "shape", "same_as", "texture_id", "route")
               if d.get(k)}})
        rec.update(fields)
        rec["objects"].append(obj_name)

    for m_index, module in enumerate(new.get("modules", []), start=1):
        taken = {o.get("name", "") for o in module.get("objects", [])}
        objects, moved_text = [], {}   # moved_text: panel name -> the child that takes its clip text
        for obj in module.get("objects", []):
            objects.append(obj)
            prefab, texture = obj.get("prefab") or "", obj.get("texture") or ""
            d_tex = decisions.get(("texture", name_key(texture))) if texture.strip() else None
            if d_tex is not None and d_tex.get("texture") and d_tex["how"] != "left":
                obj["texture"] = d_tex["texture"]
                count("texture", texture, d_tex, obj.get("name", ""), to_texture=d_tex["texture"])
            d = decisions.get(("model", name_key(prefab)))
            if d is None:
                continue
            if d["how"] == "left":
                left[d.get("route") or "unplanned"] += 1
                continue
            if d["how"] in ("library", "shape", "provided"):
                fields = {}
                if d.get("prefab"):
                    obj["prefab"] = fields["to_prefab"] = d["prefab"]
                if d.get("texture"):
                    obj["texture"] = fields["to_texture"] = d["texture"]
                count("model", prefab, d, obj.get("name", ""), **fields)
                if d["how"] == "shape" and d.get("wants_image") and not obj.get("texture"):
                    pending_images.setdefault(name_key(prefab), {
                        "name": prefab, "shape": d["shape"], "search_keywords": d["search_keywords"],
                        "objects": []})["objects"].append(obj.get("name", ""))
                continue
            # A UI-like object: a panel that keeps the name (so clip changes still reach
            # it), the scale, the color and every component but its text.
            u = ui[f"m{m_index}/{obj.get('name', '')}"]
            panel = u["panel"]
            obj["prefab"] = shapes.prefab_for(panel)
            kept = [c for c in obj.get("components") or [] if not audit._is_text(c)]
            if kept:
                obj["components"] = kept
            else:
                obj.pop("components", None)
            written = texts.get(u["id"])
            blocks, source = [], "none"
            if u["own_text"]:
                source = "lab"
                blocks = [{"text": c.get("text", ""), "share": 1.0, "rewrap": False, "component": c,
                           "wrap": c.get("wrapText"),
                           "font_size": c.get("fontSize") or FONT_SIZE, "suffix": "Text"}
                          for c in u["own_text"]]
            elif u["clip_text"]:
                source = "clips"   # the lab writes it in a later clip: an empty label until then
                blocks = [{"text": "", "share": 1.0, "rewrap": False, "suffix": "Text"}]
            elif written is not None:
                source = "llm"
                if written.title:
                    blocks.append({"text": written.title, "share": TITLE_SHARE if written.body else 1.0,
                                   "rewrap": True, "suffix": "Title"})
                if written.body:
                    blocks.append({"text": written.body, "share": 1 - TITLE_SHARE if written.title else 1.0,
                                   "rewrap": True, "suffix": "Text"})
            else:
                source = "name"
                title = audit.name_words(obj.get("name", "")) or audit.name_words(prefab)
                blocks = [{"text": title.title(), "share": 1.0, "rewrap": True, "suffix": "Title"}]
            if blocks and u["clip_text"]:
                # Clip text goes to the last child: size it for the text it will carry.
                blocks[-1]["measure"] = [(c.get("text") or "", c.get("fontSize"), c.get("wrapText")) for c in u["clip_text"]
                                         if (c.get("text") or "").strip()]
            children = []
            for b, spot in zip(blocks, layout(blocks, obj.get("scale"), panel)):
                comp = b.get("component")
                if comp is None:   # the lab's own text component is kept exactly as it is
                    comp = _text_component(spot["text"], text_color(obj.get("color")))
                child = {"prefab": TEXT_PREFAB, "name": _free_name(f"{obj.get('name', '')}{b['suffix']}", taken),
                         "parent": obj.get("name", ""), "position": spot["position"]}
                if spot["eulerAngles"]:
                    child["eulerAngles"] = spot["eulerAngles"]
                child.update(scale=spot["scale"], components=[comp])
                objects.append(child)
                children.append({"name": child["name"], "text": comp.get("text", ""),
                                 "line_height_m": spot["line_height"], "overflow": spot["overflow"],
                                 "offset_m": spot["offset"]})
            if children:
                # Text a later clip puts on the object goes to its body (the last child).
                moved_text[obj.get("name", "")] = children[-1]["name"]
            spot_face = text_face(obj.get("scale"), panel)
            panels.append({"id": u["id"], "module": m_index, "object": obj.get("name", ""),
                           "from_prefab": prefab, "panel": panel, "to_prefab": obj["prefab"],
                           "size_m": [_r(v) for v in u["size"]], "text_face": spot_face,
                           "text_source": source, "texts": children, "components_kept": u["behaviours"],
                           "color": obj.get("color")})
            count("model", prefab, d, obj.get("name", ""), to_prefab=None)
            if d.get("implied_behaviour") and not u["all_behaviours"]:
                review.append({"name": prefab, "kind": "model", "route": "ui", "gap": "implied_behaviour",
                               "module": m_index, "object": obj.get("name", ""),
                               "reason": f"its name implies behaviour ({d['implied_behaviour']}), but the "
                                         f"lab gives this object no component in any clip; the panel is provided "
                                         f"without it"})
        module["objects"] = objects
        # Clip changes: the panel keeps its name, so they still reach it; only text
        # components move, to the panel's text child.
        for clip in module.get("clips") or []:
            changes = []
            for ch in clip.get("changes") or []:
                changes.append(ch)
                child = moved_text.get(ch.get("target", ""))
                text = [c for c in ch.get("components") or [] if audit._is_text(c)]
                if child is None or not text:
                    continue
                rest = [c for c in ch["components"] if not audit._is_text(c)]
                if rest:
                    ch["components"] = rest
                else:
                    ch.pop("components")
                    if set(ch) <= {"target"}:
                        changes.pop()   # nothing left for the panel in this clip
                changes.append({"target": child, "components": text})
            if clip.get("changes") is not None:
                clip["changes"] = changes
    for p in panels:   # ui assets record their panel shapes, not one prefab
        rec = per_asset[("model", name_key(p["from_prefab"]))]
        rec["to_prefab"] = sorted({q["to_prefab"] for q in panels
                                   if name_key(q["from_prefab"]) == name_key(p["from_prefab"])})
    record = {"assets": list(per_asset.values()), "panels": panels, "review_items": review,
              "images_pending": list(pending_images.values()), "left_for_other_routes": dict(left),
              "no_text_call": no_text}
    return new, record


def component_census(lab: dict) -> Counter:
    """(module, kind of component) -> how many, over objects and clip changes: the
    rewrite must not lose or invent any (text moves between objects of one module)."""
    out: Counter = Counter()
    for m_index, module in enumerate(lab.get("modules", []), start=1):
        holders = list(module.get("objects", []))
        for clip in module.get("clips") or []:
            holders += clip.get("changes") or []
        for h in holders:
            for c in h.get("components") or []:
                out[(m_index, json.dumps(c, sort_keys=True))] += 1
    return out


def check(original: dict, new: dict, record: dict) -> dict:
    """{valid_lab, components_kept, problems} for a rewritten lab: it must be a valid
    Lab, with no component lost or invented (other than the text this step wrote) and
    every non-text component still on its object."""
    problems, valid = [], True
    schemas = str(audit.SCHEMAS_DIR)
    if schemas not in sys.path:
        sys.path.append(schemas)
    from json_lab import Lab
    try:
        Lab.model_validate(new)
    except Exception as exc:  # pydantic.ValidationError
        valid = False
        problems.append("the rewritten lab is not a valid json_lab Lab: " + " ".join(str(exc).split())[:600])
    before, after = component_census(original), component_census(new)
    written = sum(len(p["texts"]) for p in record["panels"] if p["text_source"] != "lab")
    lost, extra = before - after, sum((after - before).values()) - written
    n = len(problems)
    if lost:
        problems.append(f"{sum(lost.values())} component(s) of the lab are missing from the rewrite")
    if extra:
        problems.append(f"{extra} component(s) appeared that the lab didn't have")
    for m_old, m_new in zip(original.get("modules", []), new.get("modules", [])):
        new_by_name = {o.get("name"): o for o in m_new.get("objects", [])}
        for o in m_old.get("objects", []):
            keep = [c for c in o.get("components") or [] if not audit._is_text(c)]
            have = [c for c in (new_by_name.get(o.get("name")) or {}).get("components") or []]
            if any(c not in have for c in keep):
                problems.append(f"object {o.get('name')!r} lost a component")
    return {"valid_lab": valid, "components_kept": len(problems) == n, "problems": problems}


# ── Preview ───────────────────────────────────────────────────────────


def draw_preview(record: dict, dest: Path) -> bool:
    """Every panel drawn flat with its text, on one sheet. False when matplotlib is
    missing or there is nothing to draw."""
    panels = record["panels"]
    if not panels:
        return False
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        from matplotlib.patches import FancyBboxPatch, Rectangle
    except ImportError:
        return False
    cols = min(4, len(panels))
    rows = -(-len(panels) // cols)
    cell = 3.2
    fig, axes = plt.subplots(rows, cols, figsize=(cols * cell, rows * cell), squeeze=False)
    for ax in axes.flat:
        ax.axis("off")
    for ax, p in zip(axes.flat, panels):
        w, h = p["size_m"]
        half = max(w, h) / 2 * 1.15
        ax.set_xlim(-half, half)
        ax.set_ylim(-half, half)
        ax.set_aspect("equal")
        color = p.get("color")
        rgb = [float(v) for v in (color or [200, 200, 200, 255])[:3]]
        if max(rgb) > 1.0:
            rgb = [v / 255 for v in rgb]
        ink = [v / 255 for v in text_color(color)[:3]]
        if p["panel"] == "panel":
            r = 0.08 * min(w, h)
            patch = FancyBboxPatch((-w / 2 + r, -h / 2 + r), w - 2 * r, h - 2 * r,
                                   boxstyle=f"round,pad={r}", facecolor=rgb, edgecolor="0.4")
        else:
            patch = Rectangle((-w / 2, -h / 2), w, h, facecolor=rgb, edgecolor="0.4")
        ax.add_patch(patch)
        points_per_unit = cell * 72 * 0.86 / (2 * half)   # the axes fill most of the cell
        for t in p["texts"]:
            ax.text(0, t["offset_m"], t["text"], ha="center", va="center", color=ink,
                    fontsize=max(t["line_height_m"] * points_per_unit * 0.8, 1.0),
                    linespacing=LINE_SPACING / 1.2, family="DejaVu Sans")
        ax.set_title(f"{p['id']}\n{p['from_prefab']} -> {p['to_prefab']} ({p['text_source']} text, "
                     f"{p['text_face']})", fontsize=7)
    dest.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(dest, dpi=110, facecolor="white")
    plt.close(fig)
    return True


# ── CLI ───────────────────────────────────────────────────────────────


def _cached_texts(results_path: Path, lab: dict, need_text: list[dict]) -> Optional[dict]:
    """The panel text an earlier rewrite of this run folder wrote, when it covers every
    panel that needs text now, for the same lab; else None (ask again)."""
    if not need_text:
        return None
    try:
        earlier = json.loads(results_path.read_text(encoding="utf-8"))
        stored = earlier.get("texts") or {}
        if (earlier.get("source") or {}).get("labId") != lab.get("labId"):
            return None
        out = {u["id"]: PanelText.model_validate(stored[u["id"]]) for u in need_text}
    except (OSError, ValueError, KeyError, AttributeError, TypeError):
        return None
    return out


def library_names(library_path: Optional[str]) -> tuple[dict[str, str], dict]:
    """(asset_id -> the name labs use, the library's identity): the library, or, with
    none at the default location, the seed list."""
    import provision_lab
    known = provision_lab.Known(library_path)
    names = {e.asset_id: e.name for e in known.entries()}
    if known.store is None:   # no library: the seed list still names what it would hold
        names = {e.asset_id: e.name for e in library.load_seed().entries}
    return names, known.identity


def main(argv: Optional[list[str]] = None, *, call_fn: Optional[llm.CallFn] = None) -> int:
    ap = argparse.ArgumentParser(description="Rewrite a lab's simple-shape and UI-like objects "
                                             "from a provisioning plan.")
    ap.add_argument("run", help="a provision_lab.py run folder, or its provisioning_manifest.json")
    ap.add_argument("--lab", help="the lab to rewrite (default: the manifest's input)")
    ap.add_argument("--no-llm", action="store_true",
                    help="write no panel text (no API key needed): a panel with none gets its name")
    ap.add_argument("--model", default=llm.DEFAULT_MODEL,
                    help=f"benchmark_config.MODELS key for the panel text (default {llm.DEFAULT_MODEL})")
    ap.add_argument("--panel", choices=PANEL_CHOICES, default="auto",
                    help="the shape a UI-like object becomes (default auto: a cube when the lab's "
                         "scale is already a board, else the headset's panel)")
    ap.add_argument("--library", help=f"library folder (default: ${library.LIBRARY_ENV}, else "
                                      f"{_rel(library.DEFAULT_LIBRARY)})")
    ap.add_argument("--no-preview", action="store_true", help="don't draw preview/ui_panels.png")
    args = ap.parse_args(argv)

    def fail(msg: str) -> int:
        print(f"error: {msg}", file=sys.stderr)
        return 2

    path = Path(args.run)
    manifest_path = path / MANIFEST if path.is_dir() else path
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return fail(f"cannot read {manifest_path}: {exc}")
    if not isinstance(manifest, dict) or manifest.get("tool") != "provision_lab":
        return fail(f"{manifest_path} is not a provision_lab manifest")
    if manifest.get("status") != "planned":
        return fail(f"the plan's status is {manifest.get('status')!r}, not 'planned': run "
                    f"provision_lab.py --dry-run (without --no-llm) first")
    no_shape = [a["name"] for a in manifest.get("assets") or []
                if a.get("status") == "planned" and (a.get("plan") or {}).get("route") == "shape"
                and (a.get("plan") or {}).get("shape") not in shapes.SHAPES]
    if no_shape:
        return fail(f"the plan routes {len(no_shape)} asset(s) to shape without saying which shape "
                    f"({', '.join(no_shape[:5])}{', ...' if len(no_shape) > 5 else ''}): it was made "
                    f"before #109, so run provision_lab.py --dry-run again")
    run_dir = manifest_path.parent
    source = args.lab or (manifest.get("source") or {}).get("input")
    if not source:
        return fail("the manifest names no input lab; give it with --lab")
    lab_path = Path(source) if Path(source).is_absolute() or args.lab else PROJECT_ROOT / source
    if lab_path.resolve() == (run_dir / "rewritten" / lab_path.name).resolve():
        return fail(f"{lab_path} is where this run writes its copy: give the original lab")
    try:
        lab = audit.load_lab(lab_path)
        names, identity = library_names(args.library)
    except (audit.InputError, library.LibraryError, OSError) as exc:
        return fail(str(exc))
    if lab.get("labId") != (manifest.get("source") or {}).get("labId"):
        return fail(f"{lab_path.name} is lab {lab.get('labId')!r}, but the plan is for "
                    f"{(manifest.get('source') or {}).get('labId')!r}")

    code, _ = rewrite_run(run_dir, manifest_path.name, manifest, lab, lab_path, names, identity,
                          no_llm=args.no_llm, model=args.model, panel=args.panel,
                          preview=not args.no_preview, call_fn=call_fn)
    return code


def rewrite_run(run_dir: Path, manifest_name: str, manifest: dict, lab: dict, lab_path: Path,
                names: dict[str, str], identity: dict, *, no_llm: bool = False,
                model: str = llm.DEFAULT_MODEL, panel: str = "auto", preview: bool = True,
                call_fn: Optional[llm.CallFn] = None, provided: Optional[dict] = None,
                out_path: Optional[Path] = None, quiet: bool = False,
                reuse_texts: bool = False) -> tuple[int, dict]:
    """Rewrite ``lab`` from the plan and write ``rewrite_results.json`` (and the copy,
    to ``out_path``, default ``<run>/rewritten/<lab file name>``). The full run (#113)
    passes ``provided`` (what it made or found), its own ``out_path`` and
    ``reuse_texts``: panel text an earlier run of the folder wrote for the same panels
    is reused, not asked for again.
    Returns (exit code, results); exit 2 when the environment check fails."""
    say = (lambda *a, **k: None) if quiet else print
    decisions, problems = asset_decisions(manifest, names, provided)
    for p in problems:
        say(f"note: {p}")
    need_text = [u for u in _ui_objects(lab, decisions, panel)
                 if not u["own_text"] and not u["clip_text"]]
    texts, text_record, llm_summary = {}, None, None
    cached = _cached_texts(run_dir / RESULTS, lab, need_text) if reuse_texts else None
    if cached is not None:
        texts, text_record = cached, {"cached": True, "calls": 0,
                                      "note": "the text an earlier run of this folder wrote"}
    elif not no_llm:
        try:
            if call_fn is None and need_text:
                llm.check_environment(model)
            elif call_fn is None:
                llm.model_config_for(model)
        except KeyError as exc:
            print(f"error: {exc.args[0]}", file=sys.stderr)
            return 2, {}
        except SystemExit as exc:
            print(f"error: environment check failed ({exc.code})", file=sys.stderr)
            return 2, {}
        if need_text:
            say(f"writing the text of {len(need_text)} panel(s) with {model}...")
            run_llm = llm.TrackedLLM(model, call_fn=call_fn)
            texts, text_record = write_texts(run_llm, lab, need_text)
            llm_summary = run_llm.summary()
            if llm_summary and llm_summary.get("served_models"):
                llm._benchmark().warn_served_model(run_llm.model_config.model_id,
                                                   llm_summary["served_models"])

    new, record = rewrite(lab, decisions, texts, panel_choice=panel,
                          no_text=(no_llm and cached is None) or bool(text_record and text_record.get("error")))
    checks = check(lab, new, record)
    check_problems = checks["problems"]
    out_path = Path(out_path) if out_path else run_dir / "rewritten" / lab_path.name
    out_path.parent.mkdir(parents=True, exist_ok=True)
    if not check_problems:
        library.write_json_atomic(out_path, new)
    else:   # an earlier run's copy must not pass for this one's
        out_path.unlink(missing_ok=True)
    picture = None
    if preview and draw_preview(record, run_dir / "preview" / "ui_panels.png"):
        picture = "preview/ui_panels.png"

    by_how = Counter(a["how"] for a in record["assets"])
    results = {
        "tool": "rewrite_lab",
        "manifest": manifest_name,
        "status": "failed" if check_problems else "rewritten",
        "source": {"input": _rel(lab_path), "labId": lab.get("labId")},
        "output": None if check_problems else _rel(out_path),
        "preview": picture,
        "settings": {"panel": panel, "no_llm": no_llm,
                     "primitive_prefabs": shapes.PRIMITIVE_PREFABS,
                     "provided_shapes": {s.shape: s.name for s in shapes.PROVIDED.values()},
                     "shape_builder_version": shapes.VERSION},
        "library": identity,
        "text": text_record,
        "texts": {i: t.model_dump() for i, t in texts.items()},
        "llm": llm_summary,
        "counts": {
            "assets_rewritten": len(record["assets"]),
            "by_how": dict(sorted(by_how.items())),
            "objects_rewritten": sum(len(a["objects"]) for a in record["assets"] if a["kind"] == "model"),
            "panels": len(record["panels"]),
            "text_children": sum(len(p["texts"]) for p in record["panels"]),
            "by_text_source": dict(sorted(Counter(p["text_source"] for p in record["panels"]).items())),
            "text_overflow": sum(any(t["overflow"] for t in p["texts"]) for p in record["panels"]),
            "review_items": len(record["review_items"]),
            "images_pending": len(record["images_pending"]),
            "objects_left_for_other_routes": record["left_for_other_routes"],
        },
        "checks": {**checks, "problems": check_problems + problems},
        "review_items": record["review_items"],
        "images_pending": record["images_pending"],
        "assets": record["assets"],
        "panels": [{k: v for k, v in p.items() if k != "color"} for p in record["panels"]],
        "created": _now(),
    }
    library.write_json_atomic(run_dir / RESULTS, results)

    for a in record["assets"]:
        to = a.get("to_prefab") or a.get("to_texture") or ""
        to = ", ".join(to) if isinstance(to, list) else to
        say(f"  {a['kind']:7} {a['name'][:32]:32} {a['how']:8} -> {to} ({len(a['objects'])} object(s))")
    c = results["counts"]
    say(f"{c['objects_rewritten']} object(s) rewritten; {c['panels']} panel(s) with "
          f"{c['text_children']} text label(s)"
          + (f", {c['text_overflow']} where the text doesn't fit" if c["text_overflow"] else ""))
    if record["review_items"]:
        say(f"{len(record['review_items'])} object(s) for a reviewer: implied behaviour the lab gave "
              f"no component (review_items)")
    if record["images_pending"]:
        say(f"{len(record['images_pending'])} shape(s) still need an image (a texture search): "
              + ", ".join(i["name"] for i in record["images_pending"]))
    if record["left_for_other_routes"]:
        say("left for other routes: " + ", ".join(f"{n} {r}" for r, n in record["left_for_other_routes"].items()))
    for p in check_problems:
        print(f"error: {p}", file=sys.stderr)
    if text_record and text_record.get("error"):
        print(f"error: the panel text call failed: {text_record['error']}", file=sys.stderr)
    say(f"results: {_rel(run_dir / RESULTS)}" + (f"; lab: {_rel(out_path)}" if not check_problems else "")
          + (f"; preview: {_rel(run_dir / picture)}" if picture else ""))
    return (1 if check_problems or (text_record and text_record.get("error")) else 0), results


if __name__ == "__main__":
    sys.exit(main())
