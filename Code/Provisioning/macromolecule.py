"""
The ``macromolecule`` builder (#114; spec: PROVISIONING.md, "Builders"): a protein, DNA,
RNA or complex from the RCSB Protein Data Bank (CC0), simplified for a headset.

1. **Find the entry.** The input is a PDB id ("4HHB"), an id with the molecule's name
   ("4HHB hemoglobin"), or a name ("DNA helicase"). An id is looked up (RCSB Data API);
   when a name comes with it, the entry's title, keywords and molecule names must mention
   it, else the id is treated as a mistake and the name is searched instead (the RCSB
   full-text search, best score first). A search records the next best entries as
   ``alternatives`` for a reviewer.
2. **Coordinates**: the entry's mmCIF file, read with gemmi; hydrogens, waters and
   alternative conformations dropped, the first model only (NMR entries have several).
   The **biological assembly** (assembly 1: the molecule as it exists in the cell, e.g.
   hemoglobin's four chains or a virus's whole capsid) is drawn when the entry defines
   one and it isn't huge, else the deposited chains.
3. **Style**, by option or chosen by size:
   - ``cartoon`` (the default): each protein chain as a thin tube through its alpha
     carbons, helices as cylinders and strands as thicker tubes ending in an arrowhead
     (from the entry's helix and sheet records; without them, helices are estimated
     from the alpha-carbon spacing); each nucleic-acid chain as a tube through its
     phosphates with one rung per nucleotide, colored by base (the key in
     ``structures.BASE_COLORS``). Chains are colored apart (one node per chain).
     Ligands (heme, metal ions, bound drugs; not waters or crystallization additives)
     are small balls and sticks colored by element.
   - ``surface``: a smooth molecular surface (atoms on a grid, a distance field, marching
     cubes), each chain's part in its color. Chosen automatically when a cartoon can't
     fit the triangle budget (a capsid, a ribosome).
   - ``ball_and_stick``: every heavy atom, for small pieces (a peptide, a short DNA
     duplex); refused when it can't fit the budget.
   - ``secondary_structure_colors``: color a cartoon by helix / strand / coil instead
     of by chain.
4. Model convention: centered, largest side 1.0, within the triangle budget (coarser
   detail when over); a thumbnail by the shared renderer.

PDB data is CC0 (RCSB usage policy). The PDB id, title, assembly and style go into the
details and the provenance. Deterministic: the same entry data gives byte-identical files.

    python "Code/Provisioning/macromolecule.py" "4HHB hemoglobin" --out <folder>
"""

from __future__ import annotations

import argparse
import gzip
import json
import re
import sys
import urllib.parse
from pathlib import Path
from typing import Optional

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import structures  # noqa: E402
from builders import BuilderInfo, BuildRequest, BuildResult  # noqa: E402
from structures import BASE_COLORS, BASE_NAMES, Parts, StructureError  # noqa: E402

# Tests point these at a mock server.
RCSB_FILES = "https://files.rcsb.org/download"
RCSB_SEARCH = "https://search.rcsb.org/rcsbsearch/v2/query"
RCSB_GRAPHQL = "https://data.rcsb.org/graphql"
RCSB_PAGE = "https://www.rcsb.org/structure/{id}"
RCSB_LICENSE_URL = "https://www.rcsb.org/pages/usage-policy"

VERSION = 1   # BuilderInfo.version: bump when the output changes
BUILDER = "macromolecule"

SEARCH_ROWS = 10
ALTERNATIVES = 4                 # next-best search hits recorded for a reviewer
MAX_ASSEMBLY_ATOMS = 1_500_000   # above it, the deposited chains are drawn instead
CARTOON_MAX_RESIDUES = 6000      # above it, a cartoon can't fit: straight to a surface
MAX_LIGAND_ATOMS = 600           # ligand atoms drawn in a cartoon (beyond: left out, noted)
CA_GAP = 4.3                     # alpha carbons further apart: a chain break
P_GAP = 8.5                      # phosphates further apart: a chain break

COIL_RADIUS = 0.45
HELIX_RADIUS = 2.6               # alpha carbons sit 2.3 A from the axis: the tube stays inside
STRAND_RADIUS = 0.95
ARROW = (1.9, 2.6)               # strand arrowhead radius, length
NUCLEIC_RADIUS = 1.0
RUNG_RADIUS = 0.7
LIGAND_BALL = 0.25               # x van der Waals radius
ION_BALL = 0.5
LIGAND_STICK = 0.18
ATOM_BALL = 0.25                 # ball and stick
ATOM_STICK = 0.15
SURFACE_RADIUS = 2.0             # angstroms around each atom (near a probe-swept surface)

# detail -> (tube sides, curve steps per residue, cylinder sides, ball subdivisions)
CARTOON_DETAIL = {"standard": (10, 4, 16, 1), "reduced": (8, 3, 12, 1), "coarse": (6, 2, 8, 0),
                  "minimal": (4, 1, 6, 0)}
BALL_DETAIL = {"standard": (1, 8), "reduced": (0, 6), "coarse": (0, 4)}
SURFACE_CELLS = (160, 128, 100, 80, 64, 48, 36)   # grid cells along the longest side

SS_COLORS = {"helix": (220, 50, 47), "strand": (255, 193, 7), "coil": (170, 170, 170)}

# Ligands never drawn: water and common crystallization additives and buffer ions.
IGNORED_LIGANDS = {
    "HOH", "DOD", "WAT", "SO4", "PO4", "GOL", "EDO", "PEG", "PGE", "PG4", "1PE", "P6G", "12P", "15P",
    "ACT", "ACY", "FMT", "CL", "NA", "K", "BR", "IOD", "DMS", "MPD", "TRS", "EPE", "MES", "BME",
    "CIT", "TLA", "NO3", "NH4", "SCN", "IMD", "BTB", "PE4", "PE8", "2PE", "MRD", "IPA", "EOH",
    "MOH", "ACN", "HEZ", "PEU", "CXS", "MLI", "FLC", "SIN", "BU3", "TAR", "UNX", "UNL",
}

OPTIONS = (
    ("surface", "a smooth molecular surface instead of a cartoon (shape and size matter more than "
                "the fold; chosen automatically for very large assemblies)"),
    ("ball_and_stick", "every atom as ball and stick (small pieces only: a peptide, a short DNA)"),
    ("secondary_structure_colors", "color the cartoon by helix, strand and coil instead of by chain"),
)

GENERIC_WORDS = {"protein", "proteins", "structure", "complex", "enzyme", "enzymes", "molecule",
                 "model", "with", "bound", "from", "human", "crystal", "domain", "the", "and",
                 "chain", "subunit", "prefab", "unit", "form", "full", "whole", "entire", "dna", "rna"}

_PDB_ID = re.compile(r"^\s*(?:pdb\s*(?:id|entry)?\s*[:#]?\s*)?([1-9][A-Za-z0-9]{3})\b(.*)$", re.I)


# ── RCSB ──────────────────────────────────────────────────────────────


def _get(url: str) -> Optional[bytes]:
    return structures.http_get(url, "Protein Data Bank")


def _json(url: str):
    body = _get(url)
    if not body:
        return None
    try:
        return json.loads(body.decode("utf-8"))
    except ValueError as exc:
        raise StructureError(f"the Protein Data Bank sent a reply that isn't JSON ({url})") from exc


def search(text: str) -> list[str]:
    """PDB ids for a full-text search, best score first."""
    query = {"query": {"type": "terminal", "service": "full_text", "parameters": {"value": text}},
             "return_type": "entry",
             "request_options": {"paginate": {"start": 0, "rows": SEARCH_ROWS},
                                 "results_content_type": ["experimental"],
                                 "sort": [{"sort_by": "score", "direction": "desc"}]}}
    reply = _json(f"{RCSB_SEARCH}?json={urllib.parse.quote(json.dumps(query, separators=(',', ':')))}")
    rows = (reply or {}).get("result_set") or []
    return [str(r["identifier"]).upper() for r in rows if isinstance(r, dict) and r.get("identifier")]


_INFO_QUERY = ("{entries(entry_ids:[%s]){rcsb_id struct{title} struct_keywords{pdbx_keywords text} "
               "exptl{method} rcsb_entry_info{deposited_atom_count deposited_polymer_monomer_count "
               "resolution_combined} polymer_entities{rcsb_polymer_entity{pdbx_description}}}}")


def entries_info(ids: list[str]) -> dict[str, dict]:
    """{id: {title, keywords, molecules, method, atoms, residues, resolution}} from the
    RCSB Data API (GraphQL, one request); ids it doesn't know are left out."""
    if not ids:
        return {}
    query = _INFO_QUERY % ",".join(json.dumps(i) for i in ids)
    reply = _json(f"{RCSB_GRAPHQL}?query={urllib.parse.quote(query)}") or {}
    out = {}
    for e in ((reply.get("data") or {}).get("entries") or []):
        if not isinstance(e, dict) or not e.get("rcsb_id"):
            continue
        info = e.get("rcsb_entry_info") or {}
        kw = e.get("struct_keywords") or {}
        res = info.get("resolution_combined") or []
        out[str(e["rcsb_id"]).upper()] = {
            "title": " ".join(str((e.get("struct") or {}).get("title") or "").split()),
            "keywords": " ".join(str(x) for x in (kw.get("pdbx_keywords"), kw.get("text")) if x),
            "molecules": [str((p.get("rcsb_polymer_entity") or {}).get("pdbx_description") or "")
                          for p in (e.get("polymer_entities") or []) if isinstance(p, dict)],
            "method": ", ".join(str(x.get("method")) for x in (e.get("exptl") or []) if isinstance(x, dict)),
            "atoms": info.get("deposited_atom_count"),
            "residues": info.get("deposited_polymer_monomer_count"),
            "resolution": res[0] if res else None,
        }
    return out


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", text.lower().replace("ae", "e").replace("oe", "e"))


def name_words(text: str) -> list[str]:
    """The words of a name worth checking an entry against (not generic ones)."""
    return [w for w in _norm(text).split() if len(w) >= 4 and w not in GENERIC_WORDS]


def mentions(info: dict, words: list[str], every: bool = False) -> bool:
    """Whether the entry's title, keywords or molecule names mention one of the words
    (``every``: all of them), or a long word's stem: "polymerase" for "polymerases"."""
    hay = _norm(" ".join([info.get("title", ""), info.get("keywords", ""), *info.get("molecules", [])]))

    def found(w):
        stem = w[:-1] if w.endswith("s") else w
        return stem in hay or (len(w) >= 8 and w[:7] in hay)
    return all(found(w) for w in words) if every else any(found(w) for w in words)


def id_words(text: str) -> list[str]:
    """The words an entry given by id must all mention: the name's distinctive words, and
    DNA / RNA when the name says which (an RNA polymerase is no DNA polymerase)."""
    return name_words(text) + [w for w in ("dna", "rna") if w in _norm(text).split()]


def _split_id(text: str) -> tuple[Optional[str], str]:
    """(PDB id or None, the rest). An id has a letter after its first digit, so
    '1000 residues' isn't one."""
    m = _PDB_ID.match(text)
    if m and re.search(r"[A-Za-z]", m.group(1)[1:]):
        return m.group(1).upper(), m.group(2)
    return None, text


def check_input(text: str) -> Optional[str]:
    """The route step's builder_input must lead with a PDB id: a name alone is a text
    search, which ranks fragments and single domains as readily as the whole molecule."""
    pdb_id, rest = _split_id(" ".join((text or "").split()))
    if not pdb_id:
        return "start with the PDB id of a well-known structure of the whole molecule, then its name " \
               "(e.g. '4HHB hemoglobin')"
    if not re.search(r"[A-Za-z]{2,}", rest):
        return f"add the molecule's name after {pdb_id}, so a wrong id can be caught"
    return None


# Titles of entries that show only part of a molecule; a name search passes over them
# when an entry of the whole molecule is among the hits.
_PARTIAL = re.compile(r"\b(domains?|fragments?|n-?terminal|c-?terminal|terminus|peptides?|"
                      r"truncat\w*|motifs?|subdomains?|segments?|linkers?)\b", re.I)


def resolve(text: str) -> dict:
    """{pdb_id, title, matched_by, alternatives, note, info} for the builder input."""
    text = " ".join((text or "").split())
    if not text:
        raise StructureError("no PDB id or molecule name was given")
    pdb_id, rest = _split_id(text)
    rest = re.sub(r"^[\s,:;()\-]+|[\s()]+$", "", rest or "")
    words = name_words(rest)
    note = None
    if pdb_id:
        info = entries_info([pdb_id]).get(pdb_id)
        checks = id_words(rest)
        if info and (not checks or mentions(info, checks, every=True)):
            return {"pdb_id": pdb_id, "title": info["title"], "matched_by": "id", "alternatives": [],
                    "note": None, "info": info}
        if not rest:
            raise StructureError(f"the Protein Data Bank has no entry {pdb_id}")
        note = (f"{pdb_id} is not in the Protein Data Bank" if not info else
                f"{pdb_id} is {info['title']!r}, which doesn't mention {rest!r}") + "; searched by name instead"
    ids = search(rest)
    if not ids:
        raise StructureError(f"the Protein Data Bank search found nothing for {rest!r}"
                             + (f" ({note})" if note else ""))
    infos = entries_info(ids)
    found = [i for i in ids if i in infos]
    if not found:
        raise StructureError(f"the Protein Data Bank has no details for the entries found for {rest!r}")
    # In score order, entries that name the molecule and show all of it first.
    ranked = sorted(found, key=lambda i: (not mentions(infos[i], words) if words else False,
                                          bool(_PARTIAL.search(infos[i]["title"]))))
    picked = ranked[0]
    if ranked[0] != found[0]:
        skipped = found[:found.index(picked)]
        why = (f"passed over {', '.join(skipped)} (a fragment or a single domain, or not naming {rest!r})")
        note = f"{note}; {why}" if note else why
    alternatives = [{"pdb_id": i, "title": infos[i]["title"]} for i in ranked[1:1 + ALTERNATIVES]]
    return {"pdb_id": picked, "title": infos[picked]["title"], "matched_by": "search",
            "alternatives": alternatives, "note": note, "info": infos[picked]}


def fetch_structure(pdb_id: str):
    """The entry's gemmi Structure (from its gzipped mmCIF)."""
    import gemmi
    body = _get(f"{RCSB_FILES}/{pdb_id}.cif.gz")
    if body is None:
        raise StructureError(f"the Protein Data Bank has no mmCIF file for {pdb_id}")
    try:
        text = gzip.decompress(body).decode("utf-8", errors="replace")
        st = gemmi.make_structure_from_block(gemmi.cif.read_string(text).sole_block())
    except Exception as exc:   # a broken file fails this asset, not the run
        raise StructureError(f"can't read {pdb_id}'s mmCIF file ({type(exc).__name__}: "
                             f"{' '.join(str(exc).split())[:200]})") from exc
    if len(st) == 0:
        raise StructureError(f"{pdb_id}'s file has no coordinates")
    return st


# ── Reading the structure ─────────────────────────────────────────────


def prepare(st, notes: list[str]) -> tuple[object, dict]:
    """The model to draw (the biological assembly when there is a usable one) and how
    it was chosen: {assembly, copies, atoms}."""
    import gemmi
    st.setup_entities()
    st.remove_hydrogens()
    st.remove_waters()
    st.remove_alternative_conformations()
    model = st[0]
    deposited = model.count_atom_sites()
    if len(st) > 1:
        notes.append(f"the entry has {len(st)} models; the first is drawn")
    how = {"assembly": None, "copies": 1, "atoms": deposited}
    if st.assemblies:
        asm = st.assemblies[0]
        present = {r.subchain for ch in model for r in ch}
        for g in asm.generators:   # waters were removed: their subchains are gone
            g.subchains = [sc for sc in g.subchains if sc in present]
        try:
            built = gemmi.make_assembly(asm, model, gemmi.HowToNameCopiedChain.Dup)
        except Exception as exc:
            notes.append(f"assembly {asm.name} couldn't be built ({type(exc).__name__}: "
                         f"{' '.join(str(exc).split())[:120]}); the deposited chains are drawn")
            return model, how
        atoms = built.count_atom_sites()
        if atoms > MAX_ASSEMBLY_ATOMS:
            notes.append(f"assembly {asm.name} has {atoms} atoms (over {MAX_ASSEMBLY_ATOMS}); the "
                         "deposited chains are drawn")
            return model, how
        if atoms:
            ops = max((len(g.operators) for g in asm.generators), default=1)
            return built, {"assembly": asm.name, "copies": ops, "atoms": atoms}
    return model, how


def polymer_kind(chain) -> Optional[str]:
    import gemmi
    poly = chain.get_polymer()
    if not len(poly):
        return None
    kind = poly.check_polymer_type()
    if kind in (gemmi.PolymerType.PeptideL, gemmi.PolymerType.PeptideD):
        return "protein"
    if kind in (gemmi.PolymerType.Dna, gemmi.PolymerType.Rna, gemmi.PolymerType.DnaRnaHybrid):
        return "rna" if kind == gemmi.PolymerType.Rna else "dna"
    return None


def secondary_structure(st) -> tuple[dict, str]:
    """{(chain, seqnum, icode): "helix" | "strand"} from the entry's records, marking the
    chain's residues from the record's first to its last (insertion codes such as 82A
    are residues of their own)."""
    ss = {}
    order: dict[str, list] = {}
    for ch in st[0]:
        order.setdefault(ch.name, []).extend((r.seqid.num, r.seqid.icode) for r in ch)

    def mark(start, end, what):
        if start.chain_name != end.chain_name:
            return
        ids = order.get(start.chain_name, [])
        a = (start.res_id.seqid.num, start.res_id.seqid.icode)
        b = (end.res_id.seqid.num, end.res_id.seqid.icode)
        if a not in ids or b not in ids:
            return
        for num, icode in ids[ids.index(a):ids.index(b) + 1]:
            ss[(start.chain_name, num, icode)] = what

    for h in st.helices:
        mark(h.start, h.end, "helix")
    for sheet in st.sheets:
        for strand in sheet.strands:
            mark(strand.start, strand.end, "strand")
    return ss, ("the entry's records" if ss else "")


def estimate_helices(cas) -> list[bool]:
    """Helix residues from alpha-carbon spacing (i to i+3 about 5.0 A, i to i+4 about
    6.2 A), for entries without helix records."""
    import numpy as np
    n = len(cas)
    out = [False] * n
    for i in range(n - 4):
        d3 = np.linalg.norm(cas[i] - cas[i + 3])
        d4 = np.linalg.norm(cas[i] - cas[i + 4])
        if 4.5 < d3 < 5.6 and 5.6 < d4 < 6.8:
            for k in range(i, i + 5):
                out[k] = True
    return out


def _pos(atom):
    import numpy as np
    return np.array([atom.pos.x, atom.pos.y, atom.pos.z])


def _segments(points, gap: float):
    """Split an ordered point list (with payloads) where consecutive points are too far apart."""
    import numpy as np
    segs, cur = [], []
    for item in points:
        if cur and np.linalg.norm(item[0] - cur[-1][0]) > gap:
            segs.append(cur)
            cur = []
        cur.append(item)
    if cur:
        segs.append(cur)
    return segs


def base_letter(name: str) -> str:
    import gemmi
    info = gemmi.find_tabulated_residue(name)
    letter = (info.one_letter_code if info else "").strip().upper()
    if not letter or letter == "?":
        letter = name.strip()[-1:].upper()
    return letter if letter in BASE_COLORS else "N"


def collect(model, st) -> dict:
    """What there is to draw: chains (kind, residues), ligands, and each chain name's
    color: proteins from ``structures.PALETTE``, nucleic acids from
    ``structures.NUCLEIC_COLORS`` (never a base color), in first-seen order."""
    chains, ligands, order, colors = [], [], {}, {}
    counts = {"protein": 0, "nucleic": 0}
    for ch in model:
        kind = polymer_kind(ch)
        if ch.name not in order:
            order[ch.name] = len(order)
        if kind and ch.name not in colors:
            group = "protein" if kind == "protein" else "nucleic"
            palette = structures.PALETTE if group == "protein" else structures.NUCLEIC_COLORS
            colors[ch.name] = palette[counts[group] % len(palette)]
            counts[group] += 1
        if kind:
            chains.append({"chain": ch, "name": ch.name, "kind": kind})
        for res in ch.get_ligands():
            if res.name.strip().upper() not in IGNORED_LIGANDS and len(res):
                ligands.append(res)
    return {"chains": chains, "ligands": ligands, "order": order, "colors": colors}


# ── Styles ────────────────────────────────────────────────────────────


def _protein_cartoon(parts: Parts, ch, color_name, color, ss_map, ss_colors, detail, estimated):
    import numpy as np
    import trimesh
    sides, steps, cyl_sides, _ = CARTOON_DETAIL[detail]
    residues = []
    for res in ch.get_polymer():
        ca = res.find_atom("CA", "*")
        if ca is not None:
            residues.append((_pos(ca), ss_map.get((ch.name, res.seqid.num, res.seqid.icode))))
    if not residues:
        return 0
    if estimated is not None and not any(s for _, s in residues):
        flags = estimate_helices([p for p, _ in residues])
        residues = [(p, "helix" if f else None) for (p, _), f in zip(residues, flags)]
        estimated.append(ch.name)

    def look(what):
        if ss_colors:
            return what, SS_COLORS[what]
        return color_name, color

    count = 0
    for seg in _segments(residues, CA_GAP):
        path = []
        i = 0
        while i < len(seg):
            what = seg[i][1]
            j = i
            while j < len(seg) and seg[j][1] == what:
                j += 1
            run = np.array([p for p, _ in seg[i:j]])
            if what == "helix" and len(run) >= 5:
                axis = np.array([run[k:k + 4].mean(axis=0) for k in range(len(run) - 3)])
                direction = axis[-1] - axis[0]
                length = np.linalg.norm(direction)
                if length > 1e-6:
                    direction /= length
                    start, end = axis[0] - direction * 1.5, axis[-1] + direction * 1.5
                    name, rgb = look("helix")
                    parts.add(name, rgb, trimesh.creation.cylinder(radius=HELIX_RADIUS, segment=[start, end],
                                                                   sections=cyl_sides))
                    parts.points.extend([start, end])
                    path.extend([start, end])
                    i = j
                    continue
            if what == "strand" and len(run) >= 2:
                name, rgb = look("strand")
                tip_dir = run[-1] - run[-2]
                if np.linalg.norm(tip_dir) > 1e-6:
                    tip_dir /= np.linalg.norm(tip_dir)
                    base = run[-1] - tip_dir * ARROW[1] * 0.6   # the arrowhead's base; its tip passes the last residue
                    body = structures.tube([*run[:-1], base], STRAND_RADIUS, sides, smooth=steps)
                    if body is not None:
                        parts.add(name, rgb, body)
                    head = trimesh.creation.cone(radius=ARROW[0], height=ARROW[1], sections=cyl_sides)
                    head.apply_transform(trimesh.geometry.align_vectors([0, 0, 1], tip_dir))
                    head.apply_translation(base)
                    parts.add(name, rgb, head)
            path.extend(run)
            parts.points.extend(run)
            i = j
        name, rgb = look("coil")
        piece = structures.tube(path, COIL_RADIUS, sides, smooth=steps)
        if piece is not None:
            parts.add(name, rgb, piece)
        count += len(seg)
    return count


def _nucleic_cartoon(parts: Parts, ch, color_name, color, detail, letters_used: set):
    import numpy as np
    sides, steps, cyl_sides, _ = CARTOON_DETAIL[detail]
    items = []
    for res in ch.get_polymer():
        anchor = res.find_atom("P", "*") or res.find_atom("C4'", "*") or res.find_atom("C3'", "*")
        if anchor is None:
            continue
        letter = base_letter(res.name)
        tip = None
        for atom_name in (("N1", "N3") if letter in ("A", "G") else ("N3", "N1")):
            a = res.find_atom(atom_name, "*")
            if a is not None:
                tip = _pos(a)
                break
        items.append((_pos(anchor), letter, tip))
    for seg in _segments(items, P_GAP):
        pts = np.array([p for p, _, _ in seg])
        piece = structures.tube(pts, NUCLEIC_RADIUS, sides, smooth=steps)
        if piece is not None:
            parts.add(color_name, color, piece)
        parts.points.extend(pts)
        for p, letter, tip in seg:
            if tip is None:
                continue
            rung = structures.stick(p, tip, RUNG_RADIUS, max(cyl_sides // 2, 4))
            if rung is not None:
                parts.add(f"base {letter}", BASE_COLORS[letter], rung)
                letters_used.add(letter)
    return len(items)


def _ligands(parts: Parts, ligands, detail: str, notes: list[str]) -> list[str]:
    import numpy as np
    sub = CARTOON_DETAIL[detail][3]
    sections = max(CARTOON_DETAIL[detail][2] // 2, 4)
    coords, symbols, groups, names = [], [], [], []
    for k, res in enumerate(ligands):
        if len(coords) + len(res) > MAX_LIGAND_ATOMS:
            notes.append(f"only the first {k} of {len(ligands)} ligands are drawn (at most "
                         f"{MAX_LIGAND_ATOMS} ligand atoms)")
            break
        for atom in res:
            coords.append(_pos(atom))
            symbols.append(atom.element.name)
            groups.append(k)
        names.append(res.name.strip())
    if not coords:
        return []
    single = {g for g in groups if groups.count(g) == 1}
    radii = []
    for sym, g in zip(symbols, groups):
        vdw = structures.element_by_symbol(sym)[1][2]
        radii.append(vdw * (ION_BALL if g in single else LIGAND_BALL))
    cov = [structures.element_by_symbol(s)[1][1] for s in symbols]
    bonds = structures.bonds_by_distance(coords, cov, groups=groups)
    structures.ball_and_stick(parts, np.array(coords), symbols, bonds, ball_radii=radii,
                              bond_radius=LIGAND_STICK, subdivisions=sub, sections=sections,
                              prefix="ligand ")
    return sorted(set(names))


def cartoon(drawn: dict, st, detail: str, ss_colors: bool, notes: list[str]):
    ss_map, source = secondary_structure(st)
    estimated: Optional[list] = [] if not ss_map else None
    parts = Parts()
    letters: set = set()
    for c in drawn["chains"]:
        name, rgb = f"chain {c['name']}", drawn["colors"][c["name"]]
        if c["kind"] == "protein":
            _protein_cartoon(parts, c["chain"], name, rgb, ss_map, ss_colors, detail, estimated)
        else:
            _nucleic_cartoon(parts, c["chain"], name, rgb, detail, letters)
    ligand_names = _ligands(parts, drawn["ligands"], detail, notes) if drawn["ligands"] else []
    if estimated:
        source = "estimated from alpha-carbon spacing (helices only)"
    return parts, {"secondary_structure": source or None, "bases": sorted(letters), "ligands": ligand_names}


def _all_atoms(drawn: dict):
    import numpy as np
    coords, symbols, chain_of = [], [], []
    for c in drawn["chains"]:
        for res in c["chain"].get_polymer():
            for atom in res:
                coords.append(_pos(atom))
                symbols.append(atom.element.name)
                chain_of.append(c["name"])
    for res in drawn["ligands"]:
        for atom in res:
            coords.append(_pos(atom))
            symbols.append(atom.element.name)
            chain_of.append(None)
    return np.array(coords).reshape(-1, 3), symbols, chain_of


def ball_and_stick(drawn: dict, detail: str):
    coords, symbols, _ = _all_atoms(drawn)
    if not len(coords):
        raise StructureError("the entry has no atoms to draw")
    sub, sections = BALL_DETAIL[detail]
    cov = [structures.element_by_symbol(s)[1][1] for s in symbols]
    radii = [structures.element_by_symbol(s)[1][2] * ATOM_BALL for s in symbols]
    parts = Parts()
    structures.ball_and_stick(parts, coords, symbols, structures.bonds_by_distance(coords, cov),
                              ball_radii=radii, bond_radius=ATOM_STICK, subdivisions=sub, sections=sections)
    return parts


def surface(drawn: dict, cells: int):
    """A molecular surface on a grid of ``cells`` along the longest side, split by the
    nearest atom's chain."""
    import numpy as np
    import trimesh
    from scipy import ndimage
    from scipy.spatial import cKDTree
    from skimage import measure
    coords, _, chain_of = _all_atoms(drawn)
    if not len(coords):
        raise StructureError("the entry has no atoms to draw")
    lo, hi = coords.min(axis=0), coords.max(axis=0)
    cell = max(float((hi - lo).max()), 1.0) / cells
    radius = max(SURFACE_RADIUS, 1.2 * cell)
    pad = radius + 3 * cell
    lo, hi = lo - pad, hi + pad
    counts = np.ceil((hi - lo) / cell).astype(int) + 1
    occupied = np.zeros(counts, dtype=bool)
    idx = np.clip(np.round((coords - lo) / cell).astype(int), 0, counts - 1)
    occupied[idx[:, 0], idx[:, 1], idx[:, 2]] = True
    field = ndimage.distance_transform_edt(~occupied) * cell - radius
    field = ndimage.gaussian_filter(field, sigma=1.0)
    if not (field.min() < 0 < field.max()):
        raise StructureError("the surface couldn't be traced")
    verts, faces, _, _ = measure.marching_cubes(field, level=0.0, spacing=(cell, cell, cell))
    mesh = trimesh.Trimesh(vertices=verts + lo, faces=faces, process=False)
    mesh.fix_normals()
    keep = [i for i, c in enumerate(chain_of) if c is not None] or list(range(len(chain_of)))
    tree = cKDTree(coords[keep])
    _, nearest = tree.query(mesh.triangles_center)
    owner = np.array([chain_of[keep[i]] or "ligands" for i in nearest])
    parts = Parts()
    order = sorted(set(owner), key=lambda n: drawn["order"].get(n, len(drawn["order"])))
    for name in order:
        piece = trimesh.Trimesh(vertices=mesh.vertices, faces=mesh.faces[owner == name], process=False)
        piece.remove_unreferenced_vertices()
        rgb = drawn["colors"].get(name, (200, 200, 200))
        parts.add(f"chain {name}" if name != "ligands" else "ligands", rgb, piece)
    parts.points.extend(coords[np.linspace(0, len(coords) - 1, min(len(coords), 4000)).astype(int)])
    return parts


# ── The builder ───────────────────────────────────────────────────────


def builder_note() -> str:
    return f"built by the macromolecule builder, version {VERSION} (#114)"


def build(request: BuildRequest, out_dir: Path) -> BuildResult:
    """The ``macromolecule`` builder: a GLB and a thumbnail in ``out_dir``."""
    try:
        import gemmi  # noqa: F401
        import trimesh  # noqa: F401
    except ImportError as exc:
        return BuildResult(False, f"the macromolecule builder needs {exc.name} "
                                  "(pip install -r requirements.txt)")
    opts = set(request.options)
    notes: list[str] = []
    try:
        found = resolve(request.input)
        if found["note"]:
            notes.append(found["note"])
        st = fetch_structure(found["pdb_id"])
        model, how = prepare(st, notes)
        drawn = collect(model, st)
        if not drawn["chains"] and not drawn["ligands"]:
            raise StructureError(f"{found['pdb_id']} has no protein or nucleic-acid chains to draw")
        residues = sum(len(c["chain"].get_polymer()) for c in drawn["chains"])
        extra: dict = {}
        if "ball_and_stick" in opts:
            style = "ball_and_stick"
            parts, detail = structures.fit_budget(lambda d: ball_and_stick(drawn, d), BALL_DETAIL,
                                                  "the ball-and-stick model")
        else:
            style = "surface" if "surface" in opts or not drawn["chains"] else "cartoon"
            if style == "cartoon" and residues > CARTOON_MAX_RESIDUES:
                style = "surface"
                notes.append(f"{residues} residues are too many for a cartoon; drawn as a surface")
            if style == "cartoon":
                last: dict = {}

                def make(d):
                    local: list[str] = []
                    p, info = cartoon(drawn, st, d, "secondary_structure_colors" in opts, local)
                    last.update(info=info, notes=local)
                    return p
                try:
                    parts, detail = structures.fit_budget(make, CARTOON_DETAIL, "the cartoon")
                    extra.update(last["info"])
                    notes.extend(last["notes"])
                except StructureError as exc:
                    if "surface" in opts:
                        raise
                    notes.append(f"{exc}; drawn as a surface")
                    style = "surface"
            if style == "surface":
                parts, cells = structures.fit_budget(lambda c: surface(drawn, c), SURFACE_CELLS, "the surface")
                detail = f"{cells} grid cells"
        built = structures.finish(parts, out_dir)
    except StructureError as exc:
        return BuildResult(False, str(exc))

    pdb_id, title, info = found["pdb_id"], found["title"], found["info"]
    chains = []
    for c in drawn["chains"]:
        if not any(x["name"] == c["name"] for x in chains):
            chains.append({"name": c["name"], "kind": c["kind"],
                           "residues": len(c["chain"].get_polymer()),
                           "color": list(drawn["colors"][c["name"]])})
    copies = sum(1 for _ in drawn["chains"])
    kinds = sorted({c["kind"] for c in chains})
    suffix = "_ss" if style == "cartoon" and "secondary_structure_colors" in opts else ""
    look = {"cartoon": "cartoon (tubes, helices as cylinders, strands as arrows"
                       + (", nucleic acids with base rungs" if {"dna", "rna"} & set(kinds) else "") + ")",
            "surface": "molecular surface", "ball_and_stick": "ball and stick"}[style]
    colored = "colored by secondary structure" if suffix else "chains colored apart"
    entry = {
        "asset_id": f"pdb_{pdb_id.lower()}_{style}{suffix}",
        "kind": "model",
        "name": f"pdb_{pdb_id.lower()}_{style}{suffix}",
        "form": "structure",
        "description": (f"{look.capitalize()} of {title.capitalize() if title.isupper() else title} "
                        f"(PDB {pdb_id}), {copies} chain(s), {colored}"
                        + (", bases A/T/G/C/U colored by a fixed key" if extra.get("bases") else "")
                        + (f", ligands {', '.join(extra['ligands'])}" if extra.get("ligands") else "")
                        + ".")[:600],
        "tags": sorted({*structures.slug(title).split("_")[:12], pdb_id.lower(), *kinds, style.replace("_", " "),
                        "macromolecule"} - {""}),
        "bounds": built["bounds"],
        "triangles": built["triangles"],
        "provenance": {
            "method": "builder", "source_site": "RCSB Protein Data Bank",
            "page_url": RCSB_PAGE.format(id=pdb_id), "source_url": f"{RCSB_FILES}/{pdb_id}.cif.gz",
            "record_id": pdb_id, "title": title, "license": "CC0-1.0", "license_url": RCSB_LICENSE_URL,
            "modifications": [f"{look}, {colored}, built from "
                              + (f"biological assembly {how['assembly']}" if how["assembly"] else
                                 "the deposited coordinates"), "scaled to fit a unit cube"],
            "notes": builder_note(), "builder": BUILDER, "builder_version": VERSION,
        },
    }
    details = {
        "pdb_id": pdb_id, "title": title, "matched_by": found["matched_by"],
        "alternatives": found["alternatives"], "method": info.get("method"),
        "resolution": info.get("resolution"), "style": style, "assembly": how["assembly"],
        "copies": how["copies"], "atoms_drawn_from": how["atoms"], "chains": chains, "chain_count": copies,
        "residues": residues, "secondary_structure": extra.get("secondary_structure"),
        "ligands": extra.get("ligands", []),
        "base_color_key": ({k: f"{BASE_NAMES[k]} rgb{BASE_COLORS[k]}" for k in extra["bases"]}
                           if extra.get("bases") else None),
        "nodes": built["nodes"], "bounds": built["bounds"], "triangles": built["triangles"],
        "detail": detail, "notes": notes, "builder_version": VERSION,
    }
    return BuildResult(True, files=built["files"], entry=entry, details=details)


INFO = BuilderInfo(
    name=BUILDER,
    kind="model",
    description="A real protein, DNA, RNA or complex from the Protein Data Bank (hemoglobin, an enzyme "
                "such as DNA polymerase or helicase, an antibody, a virus capsid, a DNA duplex), drawn "
                "as a cartoon with chains colored apart (helices as cylinders, strands as arrows, DNA "
                "with colored base rungs) or as a molecular surface. Not small molecules (molecule) or "
                "a generic idealized DNA helix (dna).",
    needs="the PDB id of a well-known structure that shows the molecule the way a textbook does (the "
          "whole molecule or its usual assembly, not one domain or a fragment), then the molecule's name "
          "(e.g. '4HHB hemoglobin', '1BNA B-DNA dodecamer'). The id is checked against the name; a wrong "
          "one falls back to a search by the name",
    options=OPTIONS,
    build=build,
    version=VERSION,
    check_input=check_input,
)


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Build one macromolecule from the Protein Data Bank (a check by eye).")
    ap.add_argument("input", help="a PDB id, an id and a name ('4HHB hemoglobin'), or a name")
    ap.add_argument("--surface", action="store_true", help="a molecular surface")
    ap.add_argument("--ball-and-stick", action="store_true", help="every atom (small pieces only)")
    ap.add_argument("--ss-colors", action="store_true", help="color by helix, strand and coil")
    ap.add_argument("--out", required=True, help="folder for model.glb and thumbnail.png")
    args = ap.parse_args(argv)
    options = tuple(o for o, on in (("surface", args.surface), ("ball_and_stick", args.ball_and_stick),
                                    ("secondary_structure_colors", args.ss_colors)) if on)
    result = build(BuildRequest(name=args.input, kind="model", input=args.input, options=options), Path(args.out))
    if not result.ok:
        print(f"can't build {args.input!r}: {result.reason}", file=sys.stderr)
        return 1
    print(json.dumps(result.details, indent=2))
    print(f"wrote {result.files['model']} and {result.files['thumbnail']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
