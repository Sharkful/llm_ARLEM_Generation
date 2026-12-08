"""
The ``dna`` builder (#114; spec: PROVISIONING.md, "Builders"): an idealized DNA double
helix (or ladder, or a single strand) computed from B-DNA's dimensions, for labs that
want the textbook shape rather than one real structure (the ``macromolecule`` builder
draws real ones from the Protein Data Bank).

1. **Input**: how many base pairs ("12 base pairs", "21 bp", "two turns"; default 21,
   two turns) and, optionally, the sequence of the first strand ("ATGCGTAC"); a shorter
   sequence repeats, a missing one is a fixed mixed sequence. The second strand is the
   complement, running the other way.
2. **B-DNA dimensions**: 10.5 base pairs per turn (34.3 degrees each), 3.4 angstrom
   rise, backbones on a 20 angstrom wide helix, the two strands 155 degrees apart around
   the axis, so the minor and major grooves differ, as in real B-DNA. Right-handed.
3. **Model**: each strand's sugar-phosphate backbone is a smooth tube, the two strands
   colored apart (purple and gray, never a base color); each base pair is a rung split in two halves
   with a small gap between, each half colored by its base with the key in
   ``structures.BASE_COLORS`` (A green, T red, G yellow, C blue), which is recorded in
   the details. One node and material per backbone and per base.
4. Options: ``ladder`` (the same strands untwisted into a flat ladder) and
   ``single_strand`` (one strand with its bases).
5. Model convention: centered, largest side 1.0, within the triangle budget (coarser
   tubes when over, refused if still over); a thumbnail by the shared renderer.

No data source and no network: the model is computed, so the library entry is the
project's own (CC0-1.0). Deterministic: the same input gives byte-identical files.

    python "Code/Provisioning/dna.py" "12 base pairs ATGCGTAC" --ladder --out <folder>
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import sys
from pathlib import Path
from typing import Optional

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import library  # noqa: E402
import structures  # noqa: E402
from builders import BuilderInfo, BuildRequest, BuildResult  # noqa: E402
from structures import BASE_COLORS, BASE_NAMES, Parts, StructureError  # noqa: E402

VERSION = 1   # BuilderInfo.version: bump when the output changes
BUILDER = "dna"

RISE = 3.4                       # angstroms per base pair
PAIRS_PER_TURN = 10.5
TWIST = 360.0 / PAIRS_PER_TURN   # degrees per base pair
BACKBONE_RADIUS = 8.9            # axis to the phosphate backbone (2 nm wide with the tube)
STRAND_OFFSET = 155.0            # degrees around the axis from strand 1 to strand 2 (minor groove)
TUBE_RADIUS = 1.1
RUNG_RADIUS = 0.75
PAIR_GAP = 0.8                   # between the two halves of a base pair
DEFAULT_PAIRS = 21
MAX_PAIRS = 200
STRAND_COLORS = structures.NUCLEIC_COLORS[:2]   # purple, gray: never a base color
DEFAULT_SEQUENCE = "ATGCGTACCATGGACTTAGCA"
COMPLEMENT = {"A": "T", "T": "A", "G": "C", "C": "G"}
# detail -> (backbone tube sides, rung sides, curve steps between base pairs)
DETAIL = {"standard": (16, 12, 6), "reduced": (10, 8, 4), "coarse": (6, 6, 2)}

OPTIONS = (("ladder", "untwisted into a flat ladder (for base-pairing and complementary-strand "
                      "explanations)"),
           ("single_strand", "one strand with its bases (a template or a newly made strand)"))

_WORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "half": 0.5}


def parse_input(text: str) -> tuple[int, str, list[str]]:
    """(base pairs, strand-1 sequence, notes) from text like "12 bp ATGC" or "two turns"."""
    text = " ".join((text or "").split())
    notes = []
    pairs = None
    m = re.search(r"(\d+)\s*-?\s*(?:bp\b|base[- ]?pairs?|nucleotides?|rungs?)", text, re.I)
    if m:
        pairs = int(m.group(1))
    else:
        m = re.search(r"(\d+(?:\.\d+)?|one|two|three|four|five|half)\s*(?:a\s+)?(?:full\s+|complete\s+)?"
                      r"(?:helical\s+)?turns?\b", text, re.I)
        if m:
            word = m.group(1).lower()
            turns = _WORDS.get(word) or float(word)
            pairs = max(1, round(turns * PAIRS_PER_TURN))
    seqs = [t for t in re.findall(r"\b[ACGT]{4,}\b", text)]   # upper case only: not "DNA"
    sequence = seqs[0] if seqs else ""
    if pairs is None:
        pairs = len(sequence) or DEFAULT_PAIRS
    if pairs < 1:
        raise StructureError("a DNA model needs at least one base pair")
    if pairs > MAX_PAIRS:
        notes.append(f"{pairs} base pairs asked; drawn with {MAX_PAIRS}, the most this builder makes")
        pairs = MAX_PAIRS
    if not sequence:
        sequence = DEFAULT_SEQUENCE
        notes.append("no sequence given; a fixed mixed sequence was used")
    full = (sequence * (pairs // len(sequence) + 1))[:pairs]
    if len(sequence) not in (pairs,) and seqs:
        notes.append(f"the {len(sequence)}-base sequence was {'repeated' if len(sequence) < pairs else 'cut'} "
                     f"to {pairs} base pairs")
    return pairs, full, notes


def backbone_points(pairs: int, twisted: bool):
    """The two strands' backbone points (one per base pair), in angstroms, +Y up."""
    import numpy as np
    s1, s2 = [], []
    for i in range(pairs):
        y = i * RISE
        if not twisted:
            s1.append((-BACKBONE_RADIUS, y, 0.0))
            s2.append((BACKBONE_RADIUS, y, 0.0))
            continue
        # right-handed: the angle grows with height, counterclockwise seen from above (+Y)
        a1 = math.radians(i * TWIST)
        a2 = a1 + math.radians(STRAND_OFFSET)
        s1.append((BACKBONE_RADIUS * math.cos(a1), y, -BACKBONE_RADIUS * math.sin(a1)))
        s2.append((BACKBONE_RADIUS * math.cos(a2), y, -BACKBONE_RADIUS * math.sin(a2)))
    return np.array(s1), np.array(s2)


def build_parts(pairs: int, sequence: str, twisted: bool, single: bool, detail: str) -> Parts:
    import numpy as np
    tube_sides, rung_sides, steps = DETAIL[detail]
    s1, s2 = backbone_points(pairs, twisted)
    parts = Parts()
    strands = [("strand 1 backbone", s1)] + ([] if single else [("strand 2 backbone", s2)])
    for k, (name, pts) in enumerate(strands):
        if len(pts) == 1:   # one base pair: a short piece of backbone along the axis direction
            pts = np.array([pts[0] - (0, RISE / 2, 0), pts[0] + (0, RISE / 2, 0)])
        mesh = structures.tube(pts, TUBE_RADIUS, tube_sides, smooth=steps if twisted else 1)
        parts.add(name, STRAND_COLORS[k], mesh)
        parts.points.extend(pts)
    for i, base in enumerate(sequence):
        partner = COMPLEMENT[base]
        a, b = s1[i], s2[i]
        mid = (a + b) / 2
        half_gap = (b - a) / np.linalg.norm(b - a) * (PAIR_GAP / 2)
        halves = [(base, a, mid - half_gap)]
        if not single:
            halves.append((partner, b, mid + half_gap))
        for letter, start, end in halves:
            piece = structures.stick(start, end, RUNG_RADIUS, rung_sides)
            if piece is not None:
                parts.add(f"base {letter}", BASE_COLORS[letter], piece)
    return parts


def builder_note() -> str:
    return f"built by the dna builder, version {VERSION} (#114)"


def build(request: BuildRequest, out_dir: Path) -> BuildResult:
    """The ``dna`` builder: an idealized B-DNA GLB and a thumbnail in ``out_dir``."""
    try:
        import trimesh  # noqa: F401
    except ImportError:
        return BuildResult(False, "the dna builder needs trimesh (pip install -r requirements.txt)")
    twisted, single = "ladder" not in request.options, "single_strand" in request.options
    form = ("single_strand" if single else "double") + ("_helix" if twisted else "_ladder")
    try:
        pairs, sequence, notes = parse_input(request.input)
        parts, detail = structures.fit_budget(
            lambda d: build_parts(pairs, sequence, twisted, single, d), DETAIL, "the DNA model")
        built = structures.finish(parts, out_dir)
    except StructureError as exc:
        return BuildResult(False, str(exc))

    key = {letter: f"{BASE_NAMES[letter]} rgb{BASE_COLORS[letter]}" for letter in "ATGC"}
    seq_hash = hashlib.sha256(sequence.encode()).hexdigest()[:8]
    look = {"double_helix": "right-handed double helix", "double_ladder": "untwisted double-stranded ladder",
            "single_strand_helix": "single strand, helical", "single_strand_ladder": "single strand, straight"}[form]
    asset_id = f"dna_{structures.slug(form)}_{pairs}bp_{seq_hash}"
    entry = {
        "asset_id": asset_id,
        "kind": "model",
        "name": asset_id,
        "form": "structure",
        "description": f"Idealized B-DNA, {pairs} base pairs, {look}: backbones as tubes (purple, gray), "
                       f"base pairs as rungs colored by base (A green, T red, G yellow, C blue). "
                       f"Strand 1: {sequence[:60]}{'...' if len(sequence) > 60 else ''}.",
        "tags": sorted({"dna", "single strand" if single else "double strand", "helix" if twisted else "ladder",
                        "b-dna", "base pairs", "nucleotides"}),
        "bounds": built["bounds"],
        "triangles": built["triangles"],
        "provenance": {
            "method": "builder", "source_site": "llm_ARLEM_Generation",
            "record_id": f"B-DNA {form} {pairs} bp {sequence}",
            "author": "llm_ARLEM_Generation dna builder", "title": f"Idealized B-DNA, {pairs} bp",
            "license": "CC0-1.0", "license_url": library.LICENSE_URLS["CC0-1.0"],
            "modifications": [f"computed from B-DNA dimensions ({PAIRS_PER_TURN} bp per turn, {RISE} A rise, "
                              f"2 nm wide), {look}", "scaled to fit a unit cube"],
            "notes": builder_note(), "builder": BUILDER, "builder_version": VERSION,
        },
    }
    details = {
        "form": form, "base_pairs": pairs, "sequence": sequence, "turns": round(pairs / PAIRS_PER_TURN, 2),
        "base_color_key": key, "strand_colors": {"strand 1": STRAND_COLORS[0], "strand 2": STRAND_COLORS[1]},
        "nodes": built["nodes"], "bounds": built["bounds"], "triangles": built["triangles"],
        "detail": detail, "notes": notes, "builder_version": VERSION,
    }
    return BuildResult(True, files=built["files"], entry=entry, details=details)


INFO = BuilderInfo(
    name=BUILDER,
    kind="model",
    description="An idealized DNA double helix, ladder or single strand with B-DNA's real dimensions "
                "(10.5 base pairs per turn, 2 nm wide, major and minor grooves): backbones colored "
                "apart, base pairs colored by base (A, T, G, C). For a generic textbook DNA model; a "
                "real structure with proteins on it is macromolecule.",
    needs="how many base pairs or turns (e.g. '12 base pairs', 'two turns'), and the first strand's "
          "sequence in capital letters if the lab gives one (e.g. 'ATGCGT')",
    options=OPTIONS,
    build=build,
    version=VERSION,
)


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Build one idealized DNA model (a check by eye).")
    ap.add_argument("input", nargs="?", default="", help="e.g. '12 base pairs ATGCGTAC' or 'two turns'")
    ap.add_argument("--ladder", action="store_true", help="untwisted, as a flat ladder")
    ap.add_argument("--single-strand", action="store_true", help="one strand only")
    ap.add_argument("--out", required=True, help="folder for model.glb and thumbnail.png")
    args = ap.parse_args(argv)
    options = tuple(o for o, on in (("ladder", args.ladder), ("single_strand", args.single_strand)) if on)
    result = build(BuildRequest(name="dna", kind="model", input=args.input, options=options), Path(args.out))
    if not result.ok:
        print(f"can't build it: {result.reason}", file=sys.stderr)
        return 1
    print(json.dumps(result.details, indent=2))
    print(f"wrote {result.files['model']} and {result.files['thumbnail']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
