"""
The composite builder (#112; spec: PROVISIONING.md, "Composite"): the fallback for a
model that no library, builder or search source provides. An LLM describes the object
as a **part plan**; code turns the plan into one GLB. The LLM never writes code and
never does the 3D math.

1. **The plan** (``CompositePlan``): up to ``MAX_PARTS`` parts. Each part is one shape
   (``SHAPES``) with a bounding-box size, a color and an opacity, placed by a relation
   to another part (``RELATIONS``: "on top of the left ventricle") or as a connector
   between two parts (``bond_between``). Parts that share a ``blend_group`` melt into
   one smooth organic surface. ``cuts`` are shapes subtracted from parts (a cutaway, a
   cross-section). One validator reports every problem in one error, so one reask
   fixes them all.
2. **Placement**: parts are resolved in dependency order from the real bounding boxes
   of the parts already placed.
3. **Shapes**: ``trimesh`` meshes; a profile, outline or path is fitted to the part's
   size (the plan gives proportions, never coordinates in the final model).
4. **Blend groups**: each member's signed distance field is evaluated on a padded grid,
   the fields are joined with a smooth union, and marching cubes makes the surface. The
   surface is then split by the nearest member, so every part keeps its own color and
   its own named node.
5. **Cuts**: a boolean difference (the ``manifold`` engine) on the named parts or
   blend groups, before a group is split.
6. **Model convention**: one mesh and one material per part, each a named node;
   centered, largest side 1.0, within ``library.MAX_MODEL_TRIANGLES`` (rebuilt coarser
   when over, refused if still over); GLB, with front, side, top and 3/4 pictures from
   the shared renderer (``render.py``).
7. **Review** (``CompositeReview``): a vision model judges the pictures against the
   description and each must-be-right fact. ``build_composites.py`` runs the plan,
   review and repair calls and decides the asset's status.

Deterministic: the same plan gives byte-identical files.
"""

from __future__ import annotations

import contextvars
import hashlib
import json
import math
import re
import sys
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from pydantic import BaseModel, ConfigDict, Field, model_validator

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import library  # noqa: E402
import render  # noqa: E402
from routing import strict_schema  # noqa: E402

VERSION = 1          # bump when the same plan would give a different model
BUILDER = "composite"
MAX_PARTS = 20
MAX_CUTS = 6
MAX_POINTS = 64      # in one profile, outline or path
DEFAULT_BLEND = 0.3
VIEW_PIXELS = 512    # front, side and top pictures; the thumbnail is library.THUMBNAIL_SIDE
# Detail levels, finest first: (sphere subdivisions, sections around an axis, blend grid
# cells along the group's longest side). The first one within the triangle budget is used.
DETAIL = {"fine": (3, 48, 88), "standard": (3, 32, 64), "reduced": (2, 20, 44), "coarse": (1, 12, 30)}

SHAPES = {
    "sphere": "a ball filling size (unequal sides make it an ellipsoid)",
    "ellipsoid": "a stretched ball filling size",
    "box": "a block filling size",
    "cylinder": "upright (axis along Y); size is [width, height, depth]",
    "capsule": "an upright cylinder with rounded ends; size is [width, height, depth]",
    "cone": "upright, base down, point up; size is [width, height, depth]",
    "torus": "a ring lying flat (its hole along Y); size is [outer width, tube thickness, outer depth]",
    "revolve": "a profile spun around the vertical axis (a vase, lens, bowl, dome, disc, bell, "
               "volcano); needs profile; size is [diameter, height, diameter]",
    "extrude": "a flat outline, seen from the front, given depth (a gear, leaf, star, prism, plate, "
               "wedge); needs outline; size z is the depth",
    "sweep": "a round tube along a path (a vessel, pipe, stem, arch, strand, loop); needs path and radius",
}
RELATIONS = {
    "at": "at position (the object's own coordinates); no target",
    "on_top_of": "its bottom on the target's top, centered",
    "below": "its top against the target's bottom, centered",
    "left_of": "against the target's -X side (the viewer's left), centered",
    "right_of": "against the target's +X side (the viewer's right), centered",
    "in_front_of": "against the target's +Z side (toward the viewer), centered",
    "behind": "against the target's -Z side, centered",
    "inside": "centered in the target (smaller than it)",
    "around": "centered on the target (larger than it, enclosing it)",
    "centered_on": "centered on the target's center",
}
BOND_SHAPES = ("cylinder", "capsule", "cone")
_AXIS = {"on_top_of": (1, 1), "below": (1, -1), "right_of": (0, 1), "left_of": (0, -1),
         "in_front_of": (2, 1), "behind": (2, -1)}   # relation -> (axis, side of the target)


class BuildError(Exception):
    """The plan is valid but can't be built; the message says why."""


# ── The plan ──────────────────────────────────────────────────────────


class _Shape(BaseModel):
    """What a part and a cut share: a shape, its size and where it goes. Fields are
    lenient (all problems are reported together by ``CompositePlan._check``); the schema
    the LLM sees still marks the main ones required (``strict_schema``)."""

    name: str = Field(description="Unique, plain words for what it is, e.g. 'left ventricle'.")
    shape: str = Field("", description="One of the listed shapes.", json_schema_extra={"enum": list(SHAPES)})
    size: list[float] = Field(
        default_factory=list,
        description="Its bounding box [x, y, z] before rotation, in the object's own units (only "
                    "proportions matter).")
    relation: str = Field("", description="Where it goes; one of the listed relations.",
                          json_schema_extra={"enum": list(RELATIONS)})
    target: Optional[str] = Field(None, description="The part it is placed against. Null for 'at'.")
    position: Optional[list[float]] = Field(
        None, description="Only for 'at': its center [x, y, z]. Null means the origin.")
    offset: Optional[list[float]] = Field(
        None,
        description="A shift [x, y, z] after placing it, as fractions of the target's size (e.g. "
                    "on_top_of with [0, -0.2, 0] sinks it a fifth of the target's height into it). "
                    "Usually null.")
    rotation: Optional[list[float]] = Field(
        None, description="Degrees [x, y, z] about its own center: about X, then Y, then Z. Usually null.")
    profile: Optional[list[list[float]]] = Field(
        None,
        description="Only for revolve: [radius, height] points from one end of the axis to the other "
                    "(the right half of the silhouette). Proportions only: it is stretched to size.")
    outline: Optional[list[list[float]]] = Field(
        None,
        description="Only for extrude: the closed outline as [x, y] points in order, seen from the "
                    "front. Proportions only: it is stretched to size x and y.")
    path: Optional[list[list[float]]] = Field(
        None,
        description="Only for sweep: [x, y, z] points the tube's center line passes through. "
                    "Proportions only: it is stretched so the tube fills size.")
    radius: Optional[float] = Field(
        None, description="Only for sweep: the tube's radius, in the same units as size.")
    smooth: Optional[bool] = Field(
        None,
        description="Round the profile, outline or path into a curve through its points (a cell, a "
                    "lens, a leaf, a vessel) instead of straight segments (a gear, a prism). Null means "
                    "true for a path and false for a profile or outline.")


class CompositePart(_Shape):
    model_config = ConfigDict(json_schema_extra=strict_schema(
        {"target", "position", "offset", "rotation", "profile", "outline", "path", "radius", "smooth",
         "bond_between", "blend_group", "blend"}))

    color: list[float] = Field(default_factory=list, description="[r, g, b], each 0 to 255.")
    opacity: float = Field(1.0, description="1 is solid; below 1 is see-through (0.3 for a membrane or glass).")
    bond_between: Optional[list[str]] = Field(
        None,
        description="For a connector (a vessel, strut, stem, bond): the two parts it joins, [a, b]. It "
                    "runs from a's center to b's center; its shape must be cylinder, capsule or cone "
                    "(base at a, point at b), size x and z are its thickness, and its relation, target, "
                    "position and rotation are ignored. Otherwise null.")
    blend_group: Optional[str] = Field(
        None,
        description="Parts with the same blend group name melt into one smooth organic surface (an "
                    "organ, a cell, a blob of tissue), each keeping its own color. Otherwise null.")
    blend: Optional[float] = Field(
        None,
        description=f"Only in a blend group: how softly this part melts into the others, 0 (a sharp "
                    f"crease) to 1 (very soft). Null means {DEFAULT_BLEND}.")


class CompositeCut(_Shape):
    model_config = ConfigDict(json_schema_extra=strict_schema(
        {"target", "position", "offset", "rotation", "profile", "outline", "path", "radius", "smooth"}))

    remove_from: list[str] = Field(
        default_factory=list,
        description="The parts or blend groups it is cut out of. Empty means every part.")


class CompositePlan(BaseModel):
    model_config = ConfigDict(json_schema_extra=strict_schema({"cuts"}))

    design_notes: str = Field(
        "",
        description="First, a few sentences: the object's main structure, which parts show it, how "
                    "they sit relative to each other, and how each must-be-right fact will be visible.")
    parts: list[CompositePart] = Field(default_factory=list,
                                       description=f"1 to {MAX_PARTS} parts; the first one is the anchor.")
    cuts: list[CompositeCut] = Field(
        default_factory=list,
        description=f"Up to {MAX_CUTS} shapes subtracted from parts: an opening that shows the inside, "
                    "or a slab that removes half for a cross-section. Each must overlap what it cuts. "
                    "Empty when nothing is cut.")

    @model_validator(mode="after")
    def _check(self):
        problems = plan_problems(self)
        if problems:
            raise ValueError("Fix these problems and give the whole plan again:\n- " + "\n- ".join(problems))
        return self


def _key(name: Optional[str]) -> str:
    return " ".join(str(name or "").lower().split())


def _numbers(value, n: int) -> bool:
    return (isinstance(value, list) and len(value) == n
            and all(isinstance(v, (int, float)) and math.isfinite(v) for v in value))


def _points_problem(points, n: int, least: int, what: str) -> Optional[str]:
    if not points or len(points) < least:
        return f"needs {what} of at least {least} points"
    if len(points) > MAX_POINTS:
        return f"{what} has {len(points)} points (at most {MAX_POINTS})"
    if not all(_numbers(p, n) for p in points):
        return f"every point of {what} must be {n} numbers"
    return None


def _outline_crosses(outline) -> bool:
    try:
        from shapely.geometry import Polygon
    except ImportError:   # found again when it is built
        return False
    return not Polygon(outline).is_valid


def _profile_crosses(profile) -> bool:
    try:
        from shapely.geometry import LineString
    except ImportError:   # found again when it is built
        return False
    return not LineString([(abs(p[0]), p[1]) for p in profile]).is_simple


def _shape_problems(item: _Shape, who: str) -> list[str]:
    """Problems with one part's or cut's shape and size."""
    out = []
    if item.shape not in SHAPES:
        out.append(f"{who}: shape {item.shape!r} is not one of {', '.join(SHAPES)}")
    size_ok = _numbers(item.size, 3) and all(v > 0 for v in item.size)
    if not size_ok:
        out.append(f"{who}: size must be three positive numbers [x, y, z]")
    for name in ("position", "offset", "rotation"):
        if getattr(item, name) is not None and not _numbers(getattr(item, name), 3):
            out.append(f"{who}: {name} must be three numbers [x, y, z] or null")
    if item.shape == "revolve":
        bad = _points_problem(item.profile, 2, 3, "a profile")
        if bad:
            out.append(f"{who}: a revolve {bad}")
        else:
            radii, heights = [abs(p[0]) for p in item.profile], [p[1] for p in item.profile]
            if max(radii) <= 0 or max(heights) - min(heights) <= 0:
                out.append(f"{who}: the profile needs a radius above 0 and two different heights")
            elif _profile_crosses(item.profile):
                out.append(f"{who}: the profile crosses itself; list its points in order along the "
                           f"outer edge, from one end of the axis to the other")
    if item.shape == "extrude":
        bad = _points_problem(item.outline, 2, 3, "an outline")
        if bad:
            out.append(f"{who}: an extrude {bad}")
        else:
            pts = item.outline
            area = sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(pts, pts[1:] + pts[:1])) / 2
            if abs(area) < 1e-9:
                out.append(f"{who}: the outline encloses no area")
            elif _outline_crosses(pts):
                out.append(f"{who}: the outline crosses itself; list its points in order around the shape")
    if item.shape == "sweep":
        bad = _points_problem(item.path, 3, 2, "a path")
        if bad:
            out.append(f"{who}: a sweep {bad}")
        elif max(max(p[k] for p in item.path) - min(p[k] for p in item.path) for k in range(3)) <= 0:
            out.append(f"{who}: the path's points are all the same")
        if not isinstance(item.radius, (int, float)) or not item.radius > 0:
            out.append(f"{who}: a sweep needs a radius above 0")
        elif size_ok and 2 * item.radius >= max(item.size):
            out.append(f"{who}: the tube (radius {item.radius}) is as thick as the part's largest "
                       f"side ({max(item.size)}); use a smaller radius")
    if item.shape == "torus" and size_ok and item.size[1] >= min(item.size[0], item.size[2]):
        out.append(f"{who}: a torus's tube thickness (size y) must be smaller than its outer width and depth")
    return out


def _placement_problems(item: _Shape, who: str, part_names: dict[str, str], own_key: str) -> list[str]:
    """Problems with where one part or cut goes; its target is set to the plan's own
    spelling."""
    out = []
    if not item.relation and not item.target:
        item.relation = "at"
    if item.relation not in RELATIONS:
        out.append(f"{who}: relation {item.relation!r} is not one of {', '.join(RELATIONS)}")
    elif item.relation == "at":
        item.target = None
    else:
        t = _key(item.target)
        if not t:
            out.append(f"{who}: relation {item.relation} needs a target part")
        elif t == own_key:
            out.append(f"{who}: a part can't be placed against itself")
        elif t not in part_names:
            out.append(f"{who}: target {item.target!r} is not a part")
        else:
            item.target = part_names[t]
    return out


def plan_problems(plan: CompositePlan) -> list[str]:
    """Every problem with the plan, in plain words (empty when it is buildable as far as
    can be told without building it). Names that refer to parts are set to the plan's own
    spelling."""
    problems: list[str] = []
    if not plan.parts:
        return ["the plan has no parts"]
    if len(plan.parts) > MAX_PARTS:
        problems.append(f"the plan has {len(plan.parts)} parts (at most {MAX_PARTS}); merge or drop detail")
    if len(plan.cuts) > MAX_CUTS:
        problems.append(f"the plan has {len(plan.cuts)} cuts (at most {MAX_CUTS})")
    names: dict[str, str] = {}
    for p in plan.parts:
        k = _key(p.name)
        if not k:
            problems.append("a part has no name")
        elif k in names:
            problems.append(f"two parts are named {p.name!r}")
        else:
            names[k] = p.name
    groups: dict[str, list[str]] = {}
    for p in plan.parts:
        if p.blend_group is not None and not _key(p.blend_group):
            p.blend_group = None
        if p.blend_group:
            groups.setdefault(_key(p.blend_group), []).append(p.name)
    group_names = {}
    for p in plan.parts:   # one spelling per group
        if p.blend_group:
            p.blend_group = group_names.setdefault(_key(p.blend_group), p.blend_group)
    for g, members in groups.items():
        if len(members) < 2:
            problems.append(f"blend group {group_names[g]!r} has one part ({members[0]}); a group needs "
                            "at least two, or set its blend_group to null")
        if g in names:
            problems.append(f"blend group {group_names[g]!r} has the name of a part; name it differently")

    depends: dict[str, list[str]] = {}
    for p in plan.parts:
        who, k = f"part {p.name!r}", _key(p.name)
        problems += _shape_problems(p, who)
        if not (_numbers(p.color, 3) and all(0 <= c <= 255 for c in p.color)):
            problems.append(f"{who}: color must be [r, g, b], each 0 to 255")
        if not (isinstance(p.opacity, (int, float)) and 0 < p.opacity <= 1):
            problems.append(f"{who}: opacity must be above 0 and at most 1")
        if p.blend is not None and not 0 <= p.blend <= 1:
            problems.append(f"{who}: blend must be 0 to 1, or null")
        if p.bond_between is not None:
            ends = [_key(e) for e in p.bond_between]
            if len(ends) != 2:
                problems.append(f"{who}: bond_between must name two parts [a, b]")
                continue
            if p.shape in SHAPES and p.shape not in BOND_SHAPES:
                problems.append(f"{who}: a connector's shape must be one of {', '.join(BOND_SHAPES)}, "
                                f"not {p.shape}")
            bad = False
            for e, raw in zip(ends, p.bond_between):
                if e == k:
                    problems.append(f"{who}: a connector can't join itself")
                    bad = True
                elif e not in names:
                    problems.append(f"{who}: bond_between names {raw!r}, which is not a part")
                    bad = True
            if not bad and ends[0] == ends[1]:
                problems.append(f"{who}: bond_between names the same part twice")
                bad = True
            if not bad:
                p.bond_between = [names[e] for e in ends]
                depends[k] = ends
            p.relation, p.target = "at", None   # ignored for a connector
        else:
            before = len(problems)
            problems += _placement_problems(p, who, names, k)
            if len(problems) == before and p.target:
                depends[k] = [_key(p.target)]

    # Placement cycles: every part must be reachable from parts placed "at".
    placed = {k for k in names if k not in depends}
    left = {k: d for k, d in depends.items() if k in names}
    while True:
        ready = [k for k, d in left.items() if all(x in placed for x in d)]
        if not ready:
            break
        for k in ready:
            placed.add(k)
            del left[k]
    # Parts whose own target was already reported are not also called a cycle.
    stuck = [names[k] for k, d in left.items() if all(x in names for x in d)]
    if stuck and all(x in names for d in left.values() for x in d):
        problems.append("these parts are placed against each other in a circle, so none has a place: "
                        + ", ".join(stuck) + "; place one of them 'at' a position")

    cut_names: set[str] = set()
    for c in plan.cuts:
        who, k = f"cut {c.name!r}", _key(c.name)
        if not k:
            problems.append("a cut has no name")
        elif k in cut_names or k in names:
            problems.append(f"{who}: the name is used twice")
        cut_names.add(k)
        problems += _shape_problems(c, who)
        problems += _placement_problems(c, who, names, "")
        fixed = []
        for raw in c.remove_from:
            r = _key(raw)
            if r in names:
                fixed.append(names[r])
            elif r in group_names:
                fixed.append(group_names[r])
            else:
                problems.append(f"{who}: remove_from names {raw!r}, which is not a part or a blend group")
        c.remove_from = list(dict.fromkeys(fixed))
    return problems


def plan_hash(plan: CompositePlan) -> str:
    """A short content hash of the plan (recorded in the library entry)."""
    text = json.dumps(plan.model_dump(), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


# ── Curves and signed distance fields ─────────────────────────────────


def _dedupe(points, closed: bool = False):
    import numpy as np
    pts = [np.asarray(points[0], dtype=float)]
    for p in points[1:]:
        p = np.asarray(p, dtype=float)
        if np.linalg.norm(p - pts[-1]) > 1e-9:
            pts.append(p)
    if closed and len(pts) > 1 and np.linalg.norm(pts[0] - pts[-1]) <= 1e-9:
        pts.pop()
    return np.array(pts)


def _curve(points, per_segment: int, closed: bool = False):
    """A Catmull-Rom curve through the points (``per_segment`` steps between two points)."""
    import numpy as np
    pts = np.asarray(points, dtype=float)
    n = len(pts)
    if n < 3 or per_segment < 2:
        return pts
    out = []
    segments = n if closed else n - 1
    for i in range(segments):
        if closed:
            p0, p1, p2, p3 = pts[(i - 1) % n], pts[i], pts[(i + 1) % n], pts[(i + 2) % n]
        else:
            p0, p1, p2, p3 = pts[max(i - 1, 0)], pts[i], pts[i + 1], pts[min(i + 2, n - 1)]
        for s in range(per_segment):
            t = s / per_segment
            out.append(0.5 * (2 * p1 + (p2 - p0) * t + (2 * p0 - 5 * p1 + 4 * p2 - p3) * t * t
                              + (3 * p1 - p0 - 3 * p2 + p3) * t ** 3))
    if not closed:
        out.append(pts[-1])
    return np.array(out)


def _fit(points, sizes):
    """The points centered on their bounding box and stretched, axis by axis, to ``sizes``
    (an axis with no spread stays flat)."""
    import numpy as np
    pts = np.asarray(points, dtype=float)
    lo, hi = pts.min(axis=0), pts.max(axis=0)
    span = hi - lo
    scale = np.where(span > 1e-12, np.asarray(sizes, dtype=float) / np.where(span > 1e-12, span, 1), 0.0)
    return (pts - (lo + hi) / 2) * scale


def _sd_polygon(px, py, poly, skip_axis: bool = False):
    """Signed distance from points (px, py) to a closed 2D polygon (negative inside).
    ``skip_axis`` leaves out edges lying on x = 0 (the axis of a revolved profile, which
    is not a surface)."""
    import numpy as np
    d2 = np.full(px.shape, np.inf)
    inside = np.zeros(px.shape, dtype=bool)
    n = len(poly)
    for i in range(n):
        a, b = poly[i], poly[(i + 1) % n]
        ex, ey = b[0] - a[0], b[1] - a[1]
        ee = ex * ex + ey * ey
        if ee <= 0:
            continue
        if ey != 0:   # even-odd crossing test
            crosses = (a[1] > py) != (b[1] > py)
            inside ^= crosses & (px < a[0] + (py - a[1]) * ex / ey)
        if skip_axis and a[0] == 0 and b[0] == 0:
            continue
        t = np.clip(((px - a[0]) * ex + (py - a[1]) * ey) / ee, 0.0, 1.0)
        d2 = np.minimum(d2, (px - a[0] - ex * t) ** 2 + (py - a[1] - ey * t) ** 2)
    return np.where(inside, -1.0, 1.0) * np.sqrt(d2)


def _smooth_min(a, b, k: float):
    """A smooth union of two distance fields: the minimum, rounded over a width ``k``."""
    import numpy as np
    if k <= 0:
        return np.minimum(a, b)
    h = np.maximum(k - np.abs(a - b), 0.0) / k
    return np.minimum(a, b) - h * h * k * 0.25


# ── One placed shape ──────────────────────────────────────────────────


@dataclass
class Solid:
    """A part or cut with its geometry worked out: the shape in its own frame (centered on
    its bounding box, Y up) and where that frame sits in the object."""
    name: str
    shape: str
    size: "np.ndarray"                      # [x, y, z] before rotation
    data: dict = field(default_factory=dict)   # profile / outline / path, fitted to size
    rot: "np.ndarray" = None                # 3x3
    origin: "np.ndarray" = None             # where the shape's own center goes
    mesh: object = None                     # placed, in the object's coordinates

    def distance(self, points):
        """The signed distance from each point (N x 3, object coordinates) to the surface."""
        return _local_distance(self, (points - self.origin) @ self.rot)


def _revolved_profile(shape: str, sx: float, sy: float, item, sections: int):
    """The (radius, height) polygon a solid of revolution is spun from, closed along the
    axis, with its largest radius sx/2 and its height sy."""
    import numpy as np
    r, h = sx / 2, sy / 2
    if shape == "cylinder":
        pts = [(0, -h), (r, -h), (r, h), (0, h)]
    elif shape == "cone":
        pts = [(0, -h), (r, -h), (0, h)]
    elif shape == "capsule":
        cap = min(r, h)                      # the rounded ends' radius
        steps = max(sections // 4, 3)
        pts = [(0, -h)]
        for i in range(1, steps + 1):
            a = math.pi / 2 * i / steps
            pts.append((cap * math.sin(a) * r / cap, -h + cap - cap * math.cos(a)))
        for i in range(steps, 0, -1):
            a = math.pi / 2 * i / steps
            pts.append((cap * math.sin(a) * r / cap, h - cap + cap * math.cos(a)))
        pts.append((0, h))
    else:
        prof = _dedupe([(abs(p[0]), p[1]) for p in item.profile])
        if item.smooth:
            prof = _curve(prof, max(sections // 6, 2))
            prof[:, 0] = np.maximum(prof[:, 0], 0.0)
        lo, hi = prof.min(axis=0), prof.max(axis=0)
        prof = np.c_[prof[:, 0] * (r / hi[0]), (prof[:, 1] - (lo[1] + hi[1]) / 2) * (sy / (hi[1] - lo[1]))]
        pts = [tuple(p) for p in prof]
        if pts[0][0] > 1e-9:
            pts.insert(0, (0.0, pts[0][1]))
        if pts[-1][0] > 1e-9:
            pts.append((0.0, pts[-1][1]))
    pts = _dedupe(pts)
    pts[np.abs(pts[:, 0]) < 1e-9, 0] = 0.0
    return pts


def _shape_data(item, size, detail: str) -> dict:
    """The part's profile, outline or path fitted to its size."""
    import numpy as np
    _, sections, _ = DETAIL[detail]
    sx, sy, sz = (float(v) for v in size)
    if item.shape in ("cylinder", "cone", "capsule", "revolve"):
        return {"profile": _revolved_profile(item.shape, sx, sy, item, sections)}
    if item.shape == "extrude":
        pts = _dedupe(item.outline, closed=True)
        if item.smooth:
            pts = _curve(pts, max(sections // 6, 2), closed=True)
        return {"outline": _fit(pts, [sx, sy])}
    if item.shape == "sweep":
        radius = float(item.radius)
        pts = _dedupe(item.path)
        if item.smooth is not False:
            pts = _curve(pts, max(sections // 4, 3))
        # The tube adds up to its radius on each side of the path (nothing past a flat end),
        # so the path is fitted twice: the second time to the room the first tube left.
        box = np.array([sx, sy, sz])
        room = np.maximum(box - 2 * radius, 0.0)
        for _ in range(2):
            fitted = _dedupe(_fit(pts, room))
            if len(fitted) < 2:
                raise BuildError(f"{item.name!r}: its path has no length once fitted to its size")
            tube = _tube(fitted, radius, max(sections // 2, 8))
            over = (tube.bounds[1] - tube.bounds[0]) - (fitted.max(axis=0) - fitted.min(axis=0))
            room = np.maximum(box - over, 0.0)
        return {"path": fitted, "radius": radius}
    return {}


def _upright(mesh):
    """A mesh made around the Z axis, turned so that axis is Y (up)."""
    import numpy as np
    mesh.apply_transform(np.array([[1.0, 0, 0, 0], [0, 0, 1, 0], [0, -1, 0, 0], [0, 0, 0, 1]]))
    return mesh


def _solid_mesh(mesh, who: str):
    """A closed mesh wound outward (the renderer and the cuts both need that)."""
    mesh.merge_vertices()
    mesh.update_faces(mesh.nondegenerate_faces())
    mesh.remove_unreferenced_vertices()
    if len(mesh.faces) == 0:
        raise BuildError(f"{who} has no surface")
    if mesh.volume < 0:
        mesh.invert()
    return mesh


def _tube(path, radius: float, sections: int):
    """A capped round tube along a polyline. Where the path doubles straight back on
    itself, one tube ends and the next begins (a ring can't face both ways at once)."""
    import numpy as np
    import trimesh
    steps = np.diff(path, axis=0)
    steps /= np.linalg.norm(steps, axis=1, keepdims=True)
    turns = [i + 1 for i in range(len(steps) - 1) if float(np.dot(steps[i], steps[i + 1])) < -1 + 1e-9]
    if turns:
        ends = [0, *turns, len(path) - 1]
        return trimesh.util.concatenate([_tube(path[a:b + 1], radius, sections) for a, b in zip(ends, ends[1:])])
    n = len(path)
    tangents = np.zeros_like(path)
    tangents[1:-1] = path[2:] - path[:-2]
    tangents[0], tangents[-1] = path[1] - path[0], path[-1] - path[-2]
    tangents /= np.linalg.norm(tangents, axis=1, keepdims=True)
    ref = np.eye(3)[int(np.argmin(np.abs(tangents[0])))]   # the world axis least along the tube
    normal = np.cross(tangents[0], ref)
    normal /= np.linalg.norm(normal)
    angles = np.arange(sections) * (2 * math.pi / sections)
    rings = []
    for i in range(n):
        normal = normal - np.dot(normal, tangents[i]) * tangents[i]   # carried along, never flipped
        length = np.linalg.norm(normal)
        normal = normal / length if length > 1e-9 else np.cross(tangents[i], ref)
        binormal = np.cross(tangents[i], normal)
        rings.append(path[i] + radius * (np.outer(np.cos(angles), normal) + np.outer(np.sin(angles), binormal)))
    verts = np.vstack(rings + [path[:1], path[-1:]])
    faces = []
    for i in range(n - 1):
        for j in range(sections):
            a, b = i * sections + j, i * sections + (j + 1) % sections
            c, d = a + sections, b + sections
            faces += [(a, b, d), (a, d, c)]
    start, end = n * sections, n * sections + 1
    last = (n - 1) * sections
    for j in range(sections):
        k = (j + 1) % sections
        faces += [(start, k, j), (end, last + j, last + k)]
    return trimesh.Trimesh(vertices=verts, faces=np.array(faces), process=False)


def _local_mesh(shape: str, size, data: dict, detail: str, who: str):
    """The shape's mesh in its own frame: centered on its bounding box, Y up."""
    import trimesh
    subdivisions, sections, _ = DETAIL[detail]
    sx, sy, sz = (float(v) for v in size)
    if shape in ("sphere", "ellipsoid"):
        mesh = trimesh.creation.icosphere(subdivisions=subdivisions, radius=0.5)
        mesh.apply_scale([sx, sy, sz])
    elif shape == "box":
        mesh = trimesh.creation.box(extents=[sx, sy, sz])
    elif shape == "torus":
        tube = sy / 2
        mesh = _upright(trimesh.creation.torus(sx / 2 - tube, tube, major_sections=sections,
                                               minor_sections=max(sections // 2, 6)))
        mesh.apply_scale([1.0, 1.0, sz / sx])
    elif "profile" in data:
        mesh = _upright(trimesh.creation.revolve(data["profile"], sections=sections))
        mesh.apply_scale([1.0, 1.0, sz / sx])
    elif shape == "extrude":
        from shapely.geometry import Polygon
        try:
            mesh = trimesh.creation.extrude_polygon(Polygon(data["outline"]), sz, engine="manifold")
        except Exception as exc:
            raise BuildError(f"{who}: its outline can't be filled ({type(exc).__name__}: {exc})") from exc
        mesh.apply_translation([0, 0, -sz / 2])
    elif shape == "sweep":
        mesh = _tube(data["path"], data["radius"], max(sections // 2, 8))
    else:
        raise BuildError(f"{who}: unknown shape {shape!r}")
    mesh = _solid_mesh(mesh, who)
    lo, hi = mesh.bounds
    mesh.apply_translation(-(lo + hi) / 2)
    if shape == "sweep":
        data["shift"] = -(lo + hi) / 2   # the path follows the mesh, for its distance field
    return mesh


def _local_distance(solid: Solid, p):
    """Signed distance in the shape's own frame (exact for round and straight shapes,
    close enough for stretched ones: only the surface, where it is 0, has to be right)."""
    import numpy as np
    sx, sy, sz = (float(v) for v in solid.size)
    x, y, z = p[:, 0], p[:, 1], p[:, 2]
    shape, data = solid.shape, solid.data
    if shape in ("sphere", "ellipsoid"):
        r = np.array([sx, sy, sz]) / 2
        k0 = np.linalg.norm(p / r, axis=1)
        k1 = np.linalg.norm(p / (r * r), axis=1)
        return np.where(k1 > 1e-12, k0 * (k0 - 1.0) / np.maximum(k1, 1e-12), -float(r.min()))
    if shape == "box":
        q = np.abs(p) - np.array([sx, sy, sz]) / 2
        return np.linalg.norm(np.maximum(q, 0.0), axis=1) + np.minimum(q.max(axis=1), 0.0)
    if shape == "torus":
        tube = sy / 2
        ring = np.sqrt(x * x + (z * sx / sz) ** 2) - (sx / 2 - tube)
        return (np.sqrt(ring * ring + y * y) - tube) * min(1.0, sz / sx)
    if "profile" in data:
        rho = np.sqrt(x * x + (z * sx / sz) ** 2)
        return _sd_polygon(rho, y, data["profile"], skip_axis=True) * min(1.0, sz / sx)
    if shape == "extrude":
        d2 = _sd_polygon(x, y, data["outline"])
        dz = np.abs(z) - sz / 2
        return np.minimum(np.maximum(d2, dz), 0.0) + np.hypot(np.maximum(d2, 0.0), np.maximum(dz, 0.0))
    if shape == "sweep":
        path = data["path"] + data.get("shift", 0.0)
        best = np.full(len(p), np.inf)
        for a, b in zip(path[:-1], path[1:]):
            e = b - a
            t = np.clip(((p - a) @ e) / (e @ e), 0.0, 1.0)
            best = np.minimum(best, np.linalg.norm(p - a - np.outer(t, e), axis=1))
        return best - data["radius"]
    raise BuildError(f"{solid.name!r}: unknown shape {shape!r}")


def _rotation(degrees) -> "np.ndarray":
    """Degrees [x, y, z]: about X, then Y, then Z (the object's fixed axes)."""
    import numpy as np
    rx, ry, rz = (math.radians(float(d)) for d in degrees)
    mx = np.array([[1, 0, 0], [0, math.cos(rx), -math.sin(rx)], [0, math.sin(rx), math.cos(rx)]])
    my = np.array([[math.cos(ry), 0, math.sin(ry)], [0, 1, 0], [-math.sin(ry), 0, math.cos(ry)]])
    mz = np.array([[math.cos(rz), -math.sin(rz), 0], [math.sin(rz), math.cos(rz), 0], [0, 0, 1]])
    return mz @ my @ mx


def _place(item, placed: dict[str, Solid], detail: str, kind: str = "part") -> Solid:
    """Work out one part or cut: its mesh, turned and put where its relation says, from
    the bounding boxes of the parts already placed."""
    import numpy as np
    import trimesh
    who = f"{kind} {item.name!r}"
    size = np.array(item.size, dtype=float)
    bond = getattr(item, "bond_between", None)
    if bond:
        a, b = (placed[_key(n)].mesh.bounds.mean(axis=0) for n in bond)
        length = float(np.linalg.norm(b - a))
        if length < 1e-9:
            raise BuildError(f"{who} joins {bond[0]!r} and {bond[1]!r}, which are at the same place")
        size = np.array([size[0], length, size[2]])
        rot = trimesh.geometry.align_vectors([0.0, 1.0, 0.0], (b - a) / length)[:3, :3]
    else:
        rot = _rotation(item.rotation or (0, 0, 0))
    solid = Solid(name=item.name, shape=item.shape, size=size, rot=rot)
    solid.data = _shape_data(item, size, detail)
    mesh = _local_mesh(item.shape, size, solid.data, detail, who)
    turn = np.eye(4)
    turn[:3, :3] = rot
    mesh.apply_transform(turn)
    lo, hi = mesh.bounds
    if bond:
        origin = (a + b) / 2
    elif item.relation == "at":
        origin = np.array(item.position or (0, 0, 0), dtype=float) - (lo + hi) / 2
    else:
        tlo, thi = placed[_key(item.target)].mesh.bounds
        origin = (tlo + thi) / 2 - (lo + hi) / 2
        if item.relation in _AXIS:
            axis, side = _AXIS[item.relation]
            origin[axis] = (thi[axis] - lo[axis]) if side > 0 else (tlo[axis] - hi[axis])
        if item.offset:
            origin = origin + np.array(item.offset, dtype=float) * (thi - tlo)
    mesh.apply_translation(origin)
    solid.origin, solid.mesh = origin, mesh
    return solid


def _order(plan: CompositePlan) -> list[CompositePart]:
    """The parts in an order where each comes after the parts it is placed against
    (plan order otherwise). A valid plan has no cycles."""
    done: set[str] = set()
    out, left = [], list(plan.parts)
    while left:
        ready = [p for p in left
                 if all(_key(d) in done for d in (p.bond_between or ([p.target] if p.target else [])))]
        if not ready:
            raise BuildError("the parts are placed against each other in a circle")
        for p in ready:
            out.append(p)
            done.add(_key(p.name))
        left = [p for p in left if _key(p.name) not in done]
    return out


# ── Blend groups and cuts ─────────────────────────────────────────────


def _blend_surface(members: list[tuple[CompositePart, Solid]], cells: int, who: str):
    """One smooth surface around the group's members: their distance fields on a padded
    grid, joined largest part first with each part's own softness, then marching cubes."""
    import numpy as np
    import trimesh
    from skimage import measure
    lo = np.min([s.mesh.bounds[0] for _, s in members], axis=0)
    hi = np.max([s.mesh.bounds[1] for _, s in members], axis=0)
    cell = float((hi - lo).max()) / cells
    softness = {p.name: (DEFAULT_BLEND if p.blend is None else float(p.blend)) * float(s.size.min())
                for p, s in members}
    pad = max(softness.values()) / 4 + 2 * cell     # the padding closes the surface
    lo, hi = lo - pad, hi + pad
    counts = np.maximum(np.ceil((hi - lo) / cell).astype(int) + 1, 4)
    axes = [lo[k] + cell * np.arange(counts[k]) for k in range(3)]
    grid = np.stack(np.meshgrid(*axes, indexing="ij"), axis=-1).reshape(-1, 3)
    ordered = sorted(members, key=lambda m: -float(np.prod(m[1].size)))   # stable: plan order on ties
    total = None
    for part, solid in ordered:
        d = solid.distance(grid)
        total = d if total is None else _smooth_min(total, d, softness[part.name])
    volume = total.reshape(counts)
    if not (volume.min() < 0 < volume.max()):
        raise BuildError(f"{who} has no surface (its parts are too thin for the grid)")
    verts, faces, _, _ = measure.marching_cubes(volume, level=0.0, spacing=(cell, cell, cell))
    mesh = trimesh.Trimesh(vertices=verts + lo, faces=faces, process=False)
    return _solid_mesh(mesh, who)


def _split(mesh, members: list[tuple[CompositePart, Solid]]) -> dict[str, object]:
    """A group's surface divided among its members: each face goes to the member it is
    nearest to (deepest inside), so every part keeps its color and its own node."""
    import numpy as np
    import trimesh
    centers = mesh.triangles_center
    nearest = np.argmin(np.stack([s.distance(centers) for _, s in members]), axis=0)
    out = {}
    for i, (part, _) in enumerate(members):
        faces = mesh.faces[nearest == i]
        if len(faces):
            piece = trimesh.Trimesh(vertices=mesh.vertices, faces=faces, process=False)
            piece.remove_unreferenced_vertices()
            out[part.name] = piece
    return out


def _cut(mesh, cutter, who: str, cut_name: str):
    """``mesh`` with ``cutter`` removed, or None when nothing is left."""
    import trimesh
    for what, solid in ((who, mesh), (f"cut {cut_name!r}", cutter)):
        if not solid.is_volume:
            raise BuildError(f"cut {cut_name!r} can't be made on {who}: the surface of {what} isn't closed "
                             f"(its profile, outline or path probably crosses itself)")
    try:
        result = trimesh.boolean.difference([mesh, cutter], engine="manifold")
    except Exception as exc:
        raise BuildError(f"cut {cut_name!r} failed on {who} ({type(exc).__name__}: {exc})") from exc
    if result is None or len(result.faces) == 0:
        return None
    return result


# ── The model ─────────────────────────────────────────────────────────


def build_scene(plan: CompositePlan, detail: str = "standard"):
    """The plan as a ``trimesh.Scene`` with one named mesh per part, unscaled, and notes
    on anything a reviewer should know (a part a cut removed, a part hidden in a blend)."""
    import trimesh
    from molecule import _material
    notes: list[str] = []
    placed: dict[str, Solid] = {}
    for part in _order(plan):
        placed[_key(part.name)] = _place(part, placed, detail)
    cutters = [(c, _place(c, placed, detail, "cut")) for c in plan.cuts]

    def cutters_for(*names: str):
        keys = {_key(n) for n in names}
        return [(c, s) for c, s in cutters if not c.remove_from or keys & {_key(r) for r in c.remove_from}]

    groups: dict[str, list[tuple[CompositePart, Solid]]] = {}
    for part in plan.parts:
        if part.blend_group:
            groups.setdefault(part.blend_group, []).append((part, placed[_key(part.name)]))
    cells = DETAIL[detail][2]
    meshes: dict[str, object] = {}
    for group, members in groups.items():
        who = f"blend group {group!r}"
        surface = _blend_surface(members, cells, who)
        cut_by = cutters_for(group, *(p.name for p, _ in members))
        for c, s in cut_by:
            surface = _cut(surface, s.mesh, who, c.name)
            if surface is None:
                notes.append(f"cut {c.name!r} removed all of {who}")
                break
        if surface is None:
            continue
        if cut_by:
            # A cut leaves a few large flat triangles; in small ones, the split below can
            # follow the boundary between two parts across the cut face.
            lo, hi = surface.bounds
            verts, faces = trimesh.remesh.subdivide_to_size(surface.vertices, surface.faces,
                                                            max_edge=3 * float((hi - lo).max()) / cells)
            surface = trimesh.Trimesh(vertices=verts, faces=faces, process=False)
        pieces = _split(surface, members)
        meshes.update(pieces)
        hidden = [p.name for p, _ in members if p.name not in pieces]
        if hidden:
            notes.append(f"no surface of their own in {who} (inside it, or cut away), so not in the "
                         f"model: {', '.join(hidden)}")
    for part in plan.parts:
        if part.blend_group:
            continue
        mesh = placed[_key(part.name)].mesh
        for c, s in cutters_for(part.name):
            mesh = _cut(mesh, s.mesh, f"part {part.name!r}", c.name)
            if mesh is None:
                notes.append(f"cut {c.name!r} removed all of part {part.name!r}")
                break
        if mesh is not None:
            meshes[part.name] = mesh
    if not meshes:
        raise BuildError("nothing is left of the model after its cuts")
    scene = trimesh.Scene()
    for part in plan.parts:   # plan order, whatever order they were placed in
        mesh = meshes.get(part.name)
        if mesh is None:
            continue
        rgba = (*(int(round(c)) for c in part.color), int(round(part.opacity * 255)))
        mesh.visual = trimesh.visual.TextureVisuals(material=_material(part.name, rgba))
        scene.add_geometry(mesh, node_name=part.name, geom_name=part.name)
    return scene, notes


VIEW_FILES = {"front": "front.png", "side": "side.png", "top": "top.png"}


def build(plan: CompositePlan, out_dir: Path) -> dict:
    """Build the plan into ``out_dir``: ``model.glb``, ``front.png``, ``side.png``,
    ``top.png`` and ``thumbnail.png`` (a 3/4 view). Returns the facts about the model
    (triangles, bounds, detail level, node names, notes, files). Raises ``BuildError``."""
    from molecule import BuildError as ModelError
    from molecule import normalize
    try:
        import skimage  # noqa: F401
        import manifold3d  # noqa: F401
        import shapely  # noqa: F401
        import trimesh  # noqa: F401
    except ImportError as exc:
        raise BuildError(f"the composite builder needs {exc.name} (pip install -r requirements.txt)") from exc
    for detail in DETAIL:
        scene, notes = build_scene(plan, detail)
        try:
            bounds, triangles, _ = normalize(scene)
        except ModelError as exc:
            raise BuildError(str(exc)) from exc
        if triangles <= library.MAX_MODEL_TRIANGLES:
            break
    else:
        raise BuildError(f"the model has {triangles} triangles even at the coarsest detail, more than "
                         f"the headset budget of {library.MAX_MODEL_TRIANGLES}; use fewer or simpler parts")
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    files = {"model": out_dir / library.ROLE_FILES["model"],
             "thumbnail": out_dir / library.ROLE_FILES["thumbnail"]}
    files["model"].write_bytes(scene.export(file_type="glb"))
    render.draw(scene, files["thumbnail"], render.view_matrix("three_quarter"), library.THUMBNAIL_SIDE)
    for view, name in VIEW_FILES.items():
        files[view] = out_dir / name
        render.draw(scene, files[view], render.view_matrix(view), VIEW_PIXELS)
    return {"triangles": triangles, "bounds": bounds, "detail": detail,
            "nodes": list(scene.geometry), "notes": notes, "files": files}


def builder_note() -> str:
    """The provenance note naming the builder version that made an entry."""
    return f"built by the composite builder, version {VERSION} (#112)"


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_") or "asset"


def library_entry(asset: dict, plan: CompositePlan, built: dict, reviewed: Optional[bool]) -> dict:
    """The ``library.LibraryEntry`` fields a built composite is stored under. The id
    comes from the lab's name for the asset; the plan's hash is the record id, so an
    edited plan replaces the entry (``build_assets.save``). A name the id can't spell
    exactly (spaces, punctuation, non-ASCII letters, or too long) also gets a short hash of the name,
    so two different names never share an id."""
    info = asset.get("plan") or {}
    key = library.name_key(asset["name"])
    full = f"composite_{_slug(key)}"
    asset_id = full[:110].rstrip("_")
    if _slug(key) != key or asset_id != full:
        asset_id += "_" + hashlib.sha256(key.encode("utf-8")).hexdigest()[:8]
    review = {True: "the vision review passed", False: "the vision review did not pass",
              None: "not reviewed by the vision model"}[reviewed]
    return {
        "asset_id": asset_id,
        "kind": "model",
        "name": asset_id,
        "form": info.get("form") or None,
        "description": " ".join(str(info.get("description") or asset["name"]).split())[:600],
        "tags": sorted({w for w in re.findall(r"[a-z]{3,}", " ".join(
            [re.sub(r"(?<=[a-z])(?=[A-Z])", " ", asset["name"]), *(p.name for p in plan.parts)]).lower())}
            - {"prefab", "model"})[:30],
        "bounds": built["bounds"],
        "triangles": built["triangles"],
        "provenance": {
            "method": "composite", "source_site": "llm_ARLEM_Generation",
            "record_id": plan_hash(plan), "author": "llm_ARLEM_Generation composite builder",
            "title": asset["name"], "license": "CC0-1.0", "license_url": library.LICENSE_URLS["CC0-1.0"],
            "modifications": [f"assembled from a part plan of {len(plan.parts)} part(s)"
                              + (f" and {len(plan.cuts)} cut(s)" if plan.cuts else ""),
                              "scaled to fit a unit cube"],
            "notes": f"{builder_note()}; {review}", "builder": BUILDER, "builder_version": VERSION,
        },
    }


# ── Review ────────────────────────────────────────────────────────────

_REVIEW: contextvars.ContextVar[Optional[int]] = contextvars.ContextVar("composite_review_scope", default=None)


@contextmanager
def review_scope(facts: int):
    """Check ``CompositeReview`` responses against facts numbered 1..``facts`` while inside."""
    token = _REVIEW.set(facts)
    try:
        yield
    finally:
        _REVIEW.reset(token)


class FactVerdict(BaseModel):
    model_config = ConfigDict(json_schema_extra=strict_schema(set()))
    number: int = Field(description="The fact's number, as listed.")
    met: bool = Field(False, description="True only if the pictures clearly show it.")
    note: str = Field("", description="One sentence: what in the pictures shows it, or what is wrong.")


class CompositeReview(BaseModel):
    model_config = ConfigDict(json_schema_extra=strict_schema(set()))
    seen: str = Field("", description="First, one or two sentences: what the pictures show, as someone "
                                      "who wasn't told what the model is meant to be would describe it.")
    facts: list[FactVerdict] = Field(default_factory=list,
                                     description="One verdict per listed must-be-right fact. Empty when "
                                                 "none are listed.")
    problems: list[str] = Field(
        default_factory=list,
        description="What must change for the model to pass, each one specific and naming parts (e.g. "
                    "'the aorta should leave from the top of the left ventricle, not its side'). Empty "
                    "when it passes.")
    passes: bool = Field(False, description="True only if a student would recognize the object and every "
                                            "listed fact is met.")

    @model_validator(mode="after")
    def _check(self):
        count = _REVIEW.get()
        if count is None:
            return self
        problems, seen = [], set()
        for f in self.facts:
            if not 1 <= f.number <= count:
                problems.append(f"fact {f.number} isn't listed" + (f" (the numbers are 1 to {count})"
                                                                   if count else " (no facts are listed)"))
            elif f.number in seen:
                problems.append(f"fact {f.number} is judged more than once")
            seen.add(f.number)
            if not f.note.strip():
                problems.append(f"fact {f.number}: the note is empty")
        missing = [str(n) for n in range(1, count + 1) if n not in seen]
        if missing:
            problems.append("these facts aren't judged: " + ", ".join(missing))
        unmet = [str(f.number) for f in self.facts if not f.met and 1 <= f.number <= count]
        if self.passes and unmet:
            problems.append(f"passes can't be true while fact {', '.join(unmet)} is not met")
        self.problems = [p for p in self.problems if p.strip()]
        if not self.passes and not self.problems:
            problems.append("it doesn't pass, so list at least one problem to fix")
        if problems:
            raise ValueError("Fix these problems and give the whole review again:\n- " + "\n- ".join(problems))
        return self


def review_record(review: CompositeReview, facts: list[str]) -> dict:
    """The review as saved: each verdict with its fact's text, in the listed order."""
    by_number = {f.number: f for f in review.facts}
    return {"passes": review.passes, "seen": review.seen, "problems": list(review.problems),
            "facts": [{"fact": fact, "met": by_number[n].met, "note": by_number[n].note}
                      for n, fact in enumerate(facts, start=1) if n in by_number]}


# ── Prompts ───────────────────────────────────────────────────────────


def _listing(options: dict[str, str]) -> str:
    return "\n".join(f"- {k}: {v}" for k, v in options.items())


def facts_of(asset: dict) -> list[str]:
    return [f for f in (asset.get("plan") or {}).get("must_be_right") or [] if str(f).strip()]


def _numbered(facts: list[str]) -> str:
    return "\n".join(f"{n}. {f}" for n, f in enumerate(facts, start=1)) or "(none listed)"


def asset_text(asset: dict) -> str:
    """THE ASSET block of every composite prompt: the routing step's description and
    facts, and how the lab uses the asset (``routing.asset_block``)."""
    import audit
    import routing
    info = asset.get("plan") or {}
    try:
        fields = {k: asset[k] for k in ("name", "kind", "spellings", "use_count", "modules", "narration",
                                        "purpose", "components") if k in asset}
        request = audit.AssetRequest(**fields, uses=[audit.AssetUse(**u) for u in asset.get("uses") or []])
        uses = routing.asset_block(request)
    except (TypeError, KeyError):   # a manifest without the audit's fields
        uses = f"[model] {asset['name']}"
    merged = asset.get("merged_names") or []
    return (f"{uses}\n"
            + (f"  also named in this lab: {', '.join(merged)}\n" if merged else "")
            + f"what it should look like: {info.get('description') or '(no description; go by its name and uses)'}\n"
            f"must be right:\n{_numbered(facts_of(asset))}")


VOCABULARY = f"""SPACE
- +X is the viewer's right, +Y is up, +Z points toward the viewer: the front view looks along -Z. \
"Left" and "right" are the viewer's.
- Units are your own. Only proportions matter: the finished model is scaled to fit a unit cube.
- size is always a part's bounding box [x, y, z] before rotation.

SHAPES
{_listing(SHAPES)}
A profile, outline or path gives proportions only; it is stretched to the part's size.

PLACEMENT (relation, with target)
{_listing(RELATIONS)}
- Place the first, main part "at" the origin and the others relative to parts, so nothing floats \
apart. Parts that touch should overlap a little: use offset to sink one into another.
- A connector (bond_between [a, b]) runs from one part's center to the other's; code works out its \
position, length and rotation.

BLEND GROUPS (organic forms)
- Parts sharing a blend_group melt into one smooth surface, each keeping its color: use them for \
organs, cells, tissue, lumps, bulges and anything grown rather than made. Overlap the members.
- Parts outside a blend group keep crisp edges: use them for made objects and diagram-like parts.

CUTS (cutaways and cross-sections)
- A cut is a shape removed from the parts in remove_from (parts or blend groups; empty = every part). \
To show an inside: cut a hollow out of the outer part, then cut away the wall facing the viewer (a box \
covering the front half, +Z), and place the inner parts where they can be seen through the opening.
- Something inside an opaque part is invisible unless the part is cut open or see-through (opacity)."""


def build_plan_prompt(asset: dict, lab: Optional[dict] = None) -> str:
    import routing
    lab_block = routing.lab_summary(lab) + "\n\n" if lab else ""
    return f"""You design a simple 3D model for an augmented-reality science lab shown on a headset. No \
library had this object, so it is assembled from basic shapes: you describe the parts, and code builds \
them. Aim for a clear textbook diagram in 3D: recognizable at a glance, with the listed facts right. \
Not photorealistic.

{lab_block}THE ASSET
{routing.ASSET_CONTEXT}
{asset_text(asset)}

{VOCABULARY}

RULES
- Use as few parts as show the object clearly, at most {MAX_PARTS}. The overall silhouette matters most: \
get the main masses and their proportions right before adding detail.
- Every must-be-right fact has to be visible in the model: countable things as separate parts with \
distinct colors, positions as placed.
- Name each part for what it is (a student may be shown its name): "left ventricle", not "part 3".
- Colors as a textbook would use them, different enough to tell neighbouring parts apart.
- No text, labels, arrows or base plates unless the asset itself is one.
- The model is seen mostly from the front and from a front-right view above it; put what matters there.
"""


def build_review_prompt(asset: dict, plan: CompositePlan, built: dict) -> list:
    """Text and picture files, in order, for the vision review."""
    files = built["files"]
    notes = "".join(f"\n- {n}" for n in built.get("notes") or [])
    return [f"""You check a simple 3D model made for an augmented-reality science lab on a headset. It was \
assembled from basic shapes and is meant to be a clear textbook diagram in 3D, not a realistic model: \
simplified forms and flat colors are fine. Judge it only from the four pictures.

THE ASSET
name in the lab: {asset['name']}
what it should look like: {(asset.get('plan') or {}).get('description') or '(go by its name)'}
must be right:
{_numbered(facts_of(asset))}

THE MODEL'S PARTS (as named by its designer; the pictures decide, not the names)
{", ".join(p.name for p in plan.parts)}{chr(10) + "notes from the build:" + notes if notes else ""}

RULES
- seen: first say what the pictures show.
- Judge every listed fact once, by its number: met only if the pictures clearly show it.
- passes = true only if a student would recognize the object from these pictures and every listed fact \
is met. Don't fail it for being simplified, stylized or low in detail.
- problems: only what must change for it to pass, each one specific enough to act on (which part, \
what is wrong, what it should be). Empty when it passes.

PICTURES: front view, side view (from the model's right), top view, and a view from the front right \
above.""",
            "Front view:", files["front"], "Side view:", files["side"], "Top view:", files["top"],
            "From the front right, above:", files["thumbnail"]]


def build_repair_prompt(asset: dict, plan: CompositePlan, *, review: Optional[dict] = None,
                        build_error: Optional[str] = None, built: Optional[dict] = None,
                        lab: Optional[dict] = None) -> list:
    """The repair call: the plan that was built, what the review (or the build) found
    wrong, and the pictures when there are any."""
    if build_error:
        found = f"The plan could not be built:\n- {build_error}"
    else:
        unmet = [f"{f['fact']} ({f['note']})" for f in review["facts"] if not f["met"]]
        found = ("A reviewer looked at pictures of the built model.\n"
                 f"What the pictures show: {review['seen']}\n"
                 "Problems to fix:\n" + "\n".join(f"- {p}" for p in review["problems"])
                 + ("\nFacts not met:\n" + "\n".join(f"- {u}" for u in unmet) if unmet else ""))
    parts: list = [f"""{build_plan_prompt(asset, lab)}
YOUR EARLIER PLAN
{json.dumps(plan.model_dump(exclude_none=True), indent=1)}

WHAT WAS WRONG
{found}

Give the whole corrected plan. Change only what fixes these problems; keep every part that was right, \
with its name."""]
    if built and not build_error:
        files = built["files"]
        parts += ["The earlier plan as built. Front view:", files["front"], "Side view:", files["side"],
                  "Top view:", files["top"], "From the front right, above:", files["thumbnail"]]
    return parts
