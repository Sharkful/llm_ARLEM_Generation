"""
The ``crystal`` builder (#114; spec: PROVISIONING.md, "Builders"): a crystal's unit cell,
or a small block of cells, from the Crystallography Open Database (COD; its data are
dedicated to the public domain).

1. **Find the entry.** The input is a COD id ("9008566"), a mineral or compound name
   ("halite", "sodium chloride", "quartz"), a formula ("NaCl", "SiO2"), or a name with a
   formula ("quartz SiO2"). A name is searched as text and must be the entry's mineral,
   common or chemical name; a formula must match the entry's composition (in any
   multiple). Among the entries that match, the most common space group wins (the usual
   form of a mineral is the most studied one), then an entry without disorder, then the
   lowest R factor, then the lowest id. The next best are recorded as ``alternatives``.
2. **Atoms**: the entry's CIF, read with gemmi; its symmetry operations fill the cell,
   atoms within 0.5 angstrom of each other are merged (keeping the higher occupancy),
   and atoms on a cell face, edge or corner are repeated on the opposite one, so the cell
   is drawn complete, as textbooks draw it.
3. **Model**:
   - ball and stick (the default): balls sized by ionic radius when the CIF gives the
     ion's charge (Na+ smaller than Cl-), else by covalent radius; sticks between atoms
     closer than 1.15 x the sum of their covalent radii; colored by element (CPK);
   - ``space_filling``: the same balls scaled so the closest neighbours just touch, no
     sticks (how ions pack); a crystal of metals only is always drawn this way;
   - ``block``: 2 x 2 x 2 cells instead of one;
   - the cell edges as thin gray lines.
   One node and material per element, plus "cell edges".
4. Model convention: centered, largest side 1.0, within the triangle budget (coarser
   balls when over, refused if still over); a thumbnail by the shared renderer.

The COD id, formula, space group, cell and choice go into the details and the
provenance. Deterministic: the same entry data gives byte-identical files.

    python "Code/Provisioning/crystal.py" "halite NaCl" --out <folder>
"""

from __future__ import annotations

import argparse
import itertools
import json
import math
import re
import sys
import urllib.parse
from collections import Counter
from math import gcd
from pathlib import Path
from typing import Optional

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import structures  # noqa: E402
from builders import BuilderInfo, BuildRequest, BuildResult  # noqa: E402
from structures import Parts, StructureError  # noqa: E402

# COD's main site, then its Granada mirror (the same database and pages). A host that
# fails (a timeout, a 5xx, a refusal) is passed over for the next; the one that last
# answered is asked first for the rest of the run. Tests point these at a mock server.
COD_HOSTS = ["https://www.crystallography.net/cod", "https://qiserver.ugr.es/cod"]
COD_SEARCH = "result"
COD_CIF = "{id}.cif"
COD_PAGE = "https://www.crystallography.net/cod/{id}.html"
COD_LICENSE_URL = "https://www.crystallography.net/cod/"

VERSION = 1   # BuilderInfo.version: bump when the output changes
BUILDER = "crystal"

ALTERNATIVES = 4
MERGE = 0.5            # angstroms: sites closer than this are one atom
EDGE = 0.02            # fractional: a site this close to a cell face is repeated on the opposite one
BOND_FACTOR = 1.15
BALL = 0.35            # ball and stick: x the atom's radius
STICK = 0.14           # angstroms
EDGE_RADIUS = 0.012    # x the shortest cell side (thinner than a stick, so bonds on an edge show)
EDGE_COLOR = (110, 110, 110)
MAX_ATOMS = 4000
# detail -> (ball subdivisions, stick and edge sides)
DETAIL = {"standard": (2, 12), "reduced": (1, 8), "coarse": (0, 6)}

# Shannon ionic radii (6-coordinate, angstroms) for common ions: (symbol, charge) -> radius.
IONIC_RADII = {
    ("Li", 1): 0.76, ("Na", 1): 1.02, ("K", 1): 1.38, ("Rb", 1): 1.52, ("Cs", 1): 1.67, ("Ag", 1): 1.15,
    ("Mg", 2): 0.72, ("Ca", 2): 1.00, ("Sr", 2): 1.18, ("Ba", 2): 1.35, ("Zn", 2): 0.74, ("Fe", 2): 0.78,
    ("Cu", 2): 0.73, ("Mn", 2): 0.83, ("Ni", 2): 0.69, ("Co", 2): 0.745, ("Pb", 2): 1.19, ("Cd", 2): 0.95,
    ("Fe", 3): 0.645, ("Al", 3): 0.535, ("Cr", 3): 0.615, ("Ti", 4): 0.605, ("Si", 4): 0.40, ("Sn", 4): 0.69,
    ("F", -1): 1.33, ("Cl", -1): 1.81, ("Br", -1): 1.96, ("I", -1): 2.20, ("O", -2): 1.40, ("S", -2): 1.84,
}

OPTIONS = (
    ("block", "a 2 x 2 x 2 block of unit cells instead of one cell (to show the repeating lattice)"),
    ("space_filling", "atoms as touching spheres, no bonds (how ions or atoms pack)"),
)

_COD_ID = re.compile(r"^\s*(?:cod\s*(?:id|entry)?\s*[:#]?\s*)?(\d{7})\b(.*)$", re.I)
_FORMULA_TOKEN = re.compile(r"^(?:[A-Z][a-z]?\d*(?:\.\d+)?)+$")
_ELEMENT_COUNT = re.compile(r"([A-Z][a-z]?)(\d*(?:\.\d+)?)")


# Common oxidation states, to treat a salt or oxide whose CIF gives no charges as ions
# (only when they balance: NaCl, MgO, CaF2, Al2O3, SiO2; not CaCO3).
COMMON_CHARGES = {"Li": 1, "Na": 1, "K": 1, "Rb": 1, "Cs": 1, "Ag": 1, "Mg": 2, "Ca": 2, "Sr": 2, "Ba": 2,
                  "Zn": 2, "Cd": 2, "Al": 3, "Si": 4, "Ti": 4, "F": -1, "Cl": -1, "Br": -1, "I": -1,
                  "O": -2, "S": -2}


# ── Finding the entry ─────────────────────────────────────────────────


_ANSWERED: list[str] = []   # the host that last answered, asked first


def _get(path: str, valid=None, what: str = "") -> tuple[Optional[bytes], str]:
    """``path`` from the first COD host that answers: (body, the URL it came from). A 404
    is an answer (no such entry), not a reason to ask the mirror; a reply ``valid(body)``
    refuses (an error page sent as 200, e.g. "Too many connections") is a host failing."""
    hosts = [h for h in _ANSWERED if h in COD_HOSTS] + [h for h in COD_HOSTS if h not in _ANSWERED]
    errors = []
    for host in hosts:
        url = f"{host}/{path}"
        try:
            body = structures.http_get(url, "Crystallography Open Database")
        except StructureError as exc:
            errors.append(str(exc))
            continue
        if body and valid is not None and not valid(body):
            errors.append(f"the Crystallography Open Database sent a reply that isn't {what} ({url})")
            continue
        _ANSWERED[:] = [host]
        return body, url
    raise StructureError("; ".join(errors) if len(errors) == 1 else
                         "no Crystallography Open Database host answered: " + "; ".join(errors))


def parse_formula(text: str) -> Optional[dict[str, float]]:
    """{element: count} for "SiO2" or COD's "- O2 Si -"; None when it isn't a formula
    of known element symbols."""
    import gemmi
    text = text.replace("-", " ").strip()
    if not text:
        return None
    out: dict[str, float] = {}
    for token in text.split():
        if not _FORMULA_TOKEN.match(token):
            return None
        for sym, count in _ELEMENT_COUNT.findall(token):
            if gemmi.Element(sym).atomic_number == 0:
                return None
            out[sym] = out.get(sym, 0) + (float(count) if count else 1.0)
    return out or None


def reduced(comp: dict[str, float]) -> tuple:
    """The composition with counts divided by their greatest common divisor, as a sorted
    tuple: SiO2, Si3O6 and "O2 Si" compare equal."""
    if any(abs(v - round(v)) > 1e-6 for v in comp.values()):
        total = sum(comp.values())
        return tuple(sorted((k, round(v / total, 4)) for k, v in comp.items()))
    ints = {k: int(round(v)) for k, v in comp.items()}
    g = 0
    for v in ints.values():
        g = gcd(g, v)
    return tuple(sorted((k, v // max(g, 1)) for k, v in ints.items()))


def hill(comp: dict[str, float]) -> str:
    """The Hill-order formula with spaces, as COD writes it ("Cl Na", "O2 Si")."""
    keys = sorted(comp, key=lambda k: (k != "C", k != "H", k) if "C" in comp else (0, 0, k))
    return " ".join(f"{k}{'' if comp[k] == 1 else (int(comp[k]) if comp[k] == int(comp[k]) else comp[k])}"
                    for k in keys)


def parse_input(text: str) -> dict:
    """{cod_id, name, formula} from the builder input."""
    text = " ".join((text or "").split())
    if not text:
        raise StructureError("no crystal name, formula or COD id was given")
    m = _COD_ID.match(text)
    cod_id, rest = (m.group(1), m.group(2).strip()) if m else (None, text)
    words, formula = [], None
    for token in re.split(r"[\s,;()]+", rest):
        if not token:
            continue
        comp = parse_formula(token) if _FORMULA_TOKEN.match(token) else None
        if comp is not None and formula is None and token != "I":   # "I" is more often a word
            formula = comp
        else:
            words.append(token)
    name = " ".join(words).strip()
    return {"cod_id": cod_id, "name": name, "formula": formula, "rest": rest}


def _norm(text: str) -> str:
    return " ".join(re.sub(r"[^a-z0-9]+", " ", str(text or "").lower()).split())


def _is_json(body: bytes) -> bool:
    try:
        json.loads(body.decode("utf-8"))
        return True
    except ValueError:
        return False


def _rows(params: dict) -> list[dict]:
    body, _ = _get(f"{COD_SEARCH}?{urllib.parse.urlencode({**params, 'format': 'json'})}", _is_json, "JSON")
    if not body:
        return []
    rows = json.loads(body.decode("utf-8"))
    if isinstance(rows, dict):   # some replies wrap the list
        rows = rows.get("results") or rows.get("data") or []
    return [r for r in rows if isinstance(r, dict) and str(r.get("file") or "").isdigit()]


def _names(row: dict) -> list[str]:
    return [_norm(row.get(k)) for k in ("mineral", "commonname", "chemname") if row.get(k)]


def _r_factor(row: dict) -> float:
    for key in ("Rall", "Robs", "Rref"):
        try:
            return float(row[key])
        except (KeyError, TypeError, ValueError):
            continue
    return math.inf


def _disordered(row: dict) -> bool:
    return "disorder" in str(row.get("flags") or "").lower()


def choose(rows: list[dict]) -> tuple[dict, list[dict]]:
    """The entry to draw and the next best: the most common space group, then no
    disorder, the lowest R factor, the lowest id."""
    groups = Counter(str(r.get("sg") or "").strip() for r in rows)
    ranked = sorted(rows, key=lambda r: (-groups[str(r.get("sg") or "").strip()], _disordered(r),
                                         _r_factor(r), int(r["file"])))
    return ranked[0], ranked[1:1 + ALTERNATIVES]


def _summary(row: dict) -> dict:
    return {"cod_id": str(row["file"]), "formula": " ".join(str(row.get("formula") or "").replace("-", " ").split()),
            "name": row.get("mineral") or row.get("commonname") or row.get("chemname"),
            "space_group": row.get("sg")}


def find(text: str) -> dict:
    """{cod_id, row, matched_by, alternatives, candidates} for the builder input."""
    q = parse_input(text)
    if q["cod_id"]:
        return {"cod_id": q["cod_id"], "row": {}, "matched_by": "id", "note": None, "alternatives": [],
                "candidates": 1, "query": q if (q["name"] or q["formula"]) else None}
    name, formula = q["name"], q["formula"]
    if name:
        rows = _rows({"text": name})
        key = _norm(name)
        rows = [r for r in rows if any(key == n or key in n.split(" ") or n.startswith(key + " ") or
                                       (len(key) > 5 and key in n) for n in _names(r))]
        matched_by = "name"
        if formula:
            want = reduced(formula)
            rows = [r for r in rows if (f := parse_formula(str(r.get("formula") or ""))) and reduced(f) == want]
            matched_by = "name and formula"
        if not rows and not formula:
            raise StructureError(f"the Crystallography Open Database has no entry named {name!r}")
    if formula and (not name or not rows):
        note = f"no entry is named {name!r}; found by its formula" if name else None
        rows = _rows({"formula": hill(formula)})
        want = reduced(formula)
        rows = [r for r in rows if (f := parse_formula(str(r.get("formula") or ""))) and reduced(f) == want]
        matched_by = "formula"
        if not rows:
            raise StructureError(f"the Crystallography Open Database has no entry with the formula {hill(formula)}"
                                 + (f" (nor one named {name!r})" if name else ""))
    elif not name:
        raise StructureError(f"{text!r} is not a crystal name, formula or COD id")
    else:
        note = None
    live = [r for r in rows if str(r.get("status") or "").lower() not in ("retracted", "withdrawn")]
    if not live:
        raise StructureError(f"every Crystallography Open Database entry found for {text!r} is retracted")
    rows = live
    best, rest = choose(rows)
    return {"cod_id": str(best["file"]), "row": best, "matched_by": matched_by, "note": note,
            "alternatives": [_summary(r) for r in rest], "candidates": len(rows)}


def fetch(cod_id: str):
    """The entry's gemmi SmallStructure, the URL its CIF came from, and its names
    (mineral, common, systematic)."""
    import gemmi
    body, url = _get(COD_CIF.format(id=cod_id), lambda b: b"data_" in b, "a CIF file")
    if body is None:
        raise StructureError(f"the Crystallography Open Database has no entry {cod_id}")
    try:
        doc = gemmi.cif.read_string(body.decode("utf-8", errors="replace"))
        ss = gemmi.make_small_structure_from_block(doc[0])
        names = [gemmi.cif.as_string(v) for v in (doc[0].find_value(t) for t in (
            "_chemical_name_mineral", "_chemical_name_common", "_chemical_name_systematic")) if v]
    except Exception as exc:   # a broken file fails this asset, not the run
        raise StructureError(f"can't read COD {cod_id}'s CIF file ({type(exc).__name__}: "
                             f"{' '.join(str(exc).split())[:200]})") from exc
    if not ss.sites:
        raise StructureError(f"COD {cod_id}'s file has no atom sites")
    return ss, url, names


def id_mismatch(ss, names: list[str], query: dict) -> Optional[str]:
    """Why an entry given by id isn't the crystal named with it (its formula, else its
    name), or None."""
    if query["formula"]:
        comp = Counter(s.element.name for _, s in cell_sites(ss))
        if reduced({k: float(v) for k, v in comp.items()}) != reduced(query["formula"]):
            return f"its atoms are {hill(dict(reduced(comp)))}, not {hill(query['formula'])}"
    elif query["name"] and names:
        key = _norm(query["name"])
        if not any(key in _norm(n) for n in names):
            return f"it is {names[0]!r}, not {query['name']!r}"
    return None


def locate(text: str, notes: list[str]):
    """(found, structure, CIF URL): ``find`` and ``fetch``, with an id that isn't the named
    crystal replaced by a search for the name or formula given with it (noted)."""
    found = find(text)
    ss, url, names = fetch(found["cod_id"])
    query = found.get("query")
    if query and (why := id_mismatch(ss, names, query)):
        found = find(query["rest"])
        found["note"] = "; ".join(x for x in (f"COD {query['cod_id']} was given, but {why}; searched instead",
                                              found["note"]) if x)
        ss, url, _ = fetch(found["cod_id"])
    if found["note"]:
        notes.append(found["note"])
    return found, ss, url


# ── Atoms in the drawn cells ──────────────────────────────────────────


def cell_sites(ss) -> list:
    """Every atom in one unit cell (fractional coordinates in [0, 1)), merged where two
    sites are within ``MERGE`` angstroms (the higher occupancy wins)."""
    import numpy as np
    orth = _orth(ss)
    sites = sorted(ss.get_all_unit_cell_sites(), key=lambda s: -s.occ)
    kept: list = []
    for s in sites:
        f = np.array([s.fract.x, s.fract.y, s.fract.z]) % 1.0
        f[f > 1.0 - EDGE] -= 1.0   # on the far face: kept at the near one, repeated below
        too_close = False
        for k in kept:
            d = (f - k[0] + 0.5) % 1.0 - 0.5   # nearest image
            if np.linalg.norm(orth @ d) < MERGE:
                too_close = True
                break
        if not too_close:
            kept.append((f, s))
    return kept


def _orth(ss):
    """The cell's fractional-to-cartesian matrix."""
    import numpy as np
    return np.array(ss.cell.orth.mat.tolist(), dtype=float)


def infer_charges(symbols) -> Optional[dict[str, int]]:
    """Common charges for each element when the CIF gives none and they balance over
    the cell, else None."""
    if not all(s in COMMON_CHARGES for s in symbols):
        return None
    counts = Counter(symbols)
    if sum(COMMON_CHARGES[s] * c for s, c in counts.items()) != 0 or len(counts) < 2:
        return None
    return {s: COMMON_CHARGES[s] for s in counts}


def atoms_in_block(ss, sites, n: int, charge_of: Optional[dict] = None):
    """(cartesian coordinates, element symbols, charges) of the atoms in an n x n x n block
    of cells, with atoms on its faces, edges and corners repeated on the opposite ones."""
    import numpy as np
    orth = _orth(ss)
    coords, symbols, charges = [], [], []
    for f, s in sites:
        for shift in itertools.product(range(n + 1), repeat=3):
            g = f + np.array(shift)
            if np.all(g <= n + EDGE) and np.all(g >= -EDGE):
                if any(sh == n and abs(f[k]) > EDGE for k, sh in enumerate(shift)):
                    continue
                coords.append(orth @ g)
                symbols.append(s.element.name)
                charges.append(int(s.charge) or (charge_of or {}).get(s.element.name, 0))
    return np.array(coords).reshape(-1, 3), symbols, charges


def atom_radius(symbol: str, charge: int) -> tuple[float, str]:
    """(radius, "ionic" or "covalent") for an atom."""
    import gemmi
    if charge and (symbol, charge) in IONIC_RADII:
        return IONIC_RADII[(symbol, charge)], "ionic"
    z, info = structures.element_by_symbol(symbol)
    return (info[1] if z else float(gemmi.Element(symbol).covalent_r) or 1.5), "covalent"


def metals_only(symbols) -> bool:
    import gemmi
    return all(gemmi.Element(s).is_metal for s in symbols)


def cell_edges(ss, n: int):
    """The segments of the n x n x n block's cell grid."""
    import numpy as np
    orth = _orth(ss)
    segs = []
    for axis in range(3):
        others = [k for k in range(3) if k != axis]
        for i, j in itertools.product(range(n + 1), repeat=2):
            a, b = np.zeros(3), np.zeros(3)
            a[others[0]] = b[others[0]] = i
            a[others[1]] = b[others[1]] = j
            b[axis] = n
            segs.append((orth @ a, orth @ b))
    return segs


def build_parts(ss, sites, n: int, space_filling: bool, detail: str,
                charge_of: Optional[dict] = None) -> tuple[Parts, dict]:
    import numpy as np
    sub, sides = DETAIL[detail]
    coords, symbols, charges = atoms_in_block(ss, sites, n, charge_of)
    if not len(coords):
        raise StructureError("no atoms fall inside the cell")
    if len(coords) > MAX_ATOMS:
        raise StructureError(f"{len(coords)} atoms are too many to draw (at most {MAX_ATOMS})")
    base, kinds = zip(*(atom_radius(s, q) for s, q in zip(symbols, charges)))
    base = np.array(base)
    cov = [atom_radius(s, 0)[0] for s in symbols]
    parts = Parts()
    if space_filling:
        scale = 1.0
        if len(coords) > 1:
            from scipy.spatial import cKDTree
            pairs = np.array(sorted(cKDTree(coords).query_pairs(float(base.max()) * 4)))
            if len(pairs):
                d = np.linalg.norm(coords[pairs[:, 0]] - coords[pairs[:, 1]], axis=1)
                ratio = d / (base[pairs[:, 0]] + base[pairs[:, 1]])
                ratio = ratio[d > MERGE]
                if len(ratio):
                    scale = float(ratio.min())
        radii, bonds = base * scale, []
    else:
        radii = base * BALL
        bonds = structures.bonds_by_distance(coords, cov, tolerance=0.0, factor=BOND_FACTOR)
    structures.ball_and_stick(parts, coords, symbols, bonds, ball_radii=radii, bond_radius=STICK,
                              subdivisions=sub, sections=sides)
    shortest = min(ss.cell.a, ss.cell.b, ss.cell.c)
    for a, b in cell_edges(ss, n):
        piece = structures.stick(a, b, EDGE_RADIUS * shortest, sides)
        if piece is not None:
            parts.add("cell edges", EDGE_COLOR, piece)
    return parts, {"atoms": len(coords), "bonds": len(bonds),
                   "radii": "ionic" if "ionic" in kinds and all(k == "ionic" for k in kinds) else
                            ("ionic where the charge is known, else covalent" if "ionic" in kinds else "covalent")}


# ── The builder ───────────────────────────────────────────────────────


def builder_note() -> str:
    return f"built by the crystal builder, version {VERSION} (#114)"


def build(request: BuildRequest, out_dir: Path) -> BuildResult:
    """The ``crystal`` builder: a GLB and a thumbnail in ``out_dir``."""
    try:
        import gemmi  # noqa: F401
        import trimesh  # noqa: F401
    except ImportError as exc:
        return BuildResult(False, f"the crystal builder needs {exc.name} (pip install -r requirements.txt)")
    n = 2 if "block" in request.options else 1
    notes: list[str] = []
    try:
        found, ss, cif_url = locate(request.input, notes)
        sites = cell_sites(ss)
        symbols = [s.element.name for _, s in sites]
        charge_of = None
        if not any(s.charge for _, s in sites):
            charge_of = infer_charges(symbols)
            if charge_of:
                notes.append("the file gives no charges; common ones were assumed for the ball sizes ("
                             + ", ".join(f"{k}{v:+d}" for k, v in sorted(charge_of.items())) + ")")
        space_filling = "space_filling" in request.options
        if not space_filling and metals_only(symbols):
            space_filling = True
            notes.append("only metal atoms: drawn as touching spheres")
        last: dict = {}

        def make(detail):
            parts, info = build_parts(ss, sites, n, space_filling, detail, charge_of)
            last.update(info)
            return parts
        parts, detail = structures.fit_budget(make, DETAIL, "the crystal model")
        built = structures.finish(parts, out_dir)
    except StructureError as exc:
        return BuildResult(False, str(exc))

    cod_id, row = found["cod_id"], found["row"]
    comp = Counter(symbols)
    formula = " ".join(str(row.get("formula") or "").replace("-", " ").split()) or \
        hill(dict(reduced({k: float(v) for k, v in comp.items()})))
    title = (row.get("mineral") or row.get("commonname") or row.get("chemname")
             or ss.name or f"COD {cod_id}")
    title = " ".join(str(title).split())
    sg = (ss.spacegroup.hm if ss.spacegroup else None) or row.get("sg") or ss.spacegroup_hm
    cell = {k: round(float(getattr(ss.cell, k)), 4) for k in ("a", "b", "c", "alpha", "beta", "gamma")}
    form = "block" if n == 2 else "unit_cell"
    style = "space_filling" if space_filling else "ball_and_stick"
    look = ("2 x 2 x 2 block of unit cells" if n == 2 else "unit cell") + \
        (", atoms as touching spheres" if space_filling else ", ball and stick") + ", CPK colors, cell edges"
    asset_id = f"cod_{cod_id}_{form}" + ("_space_filling" if space_filling else "")
    entry = {
        "asset_id": asset_id,
        "kind": "model",
        "name": asset_id,
        "form": "structure",
        "description": f"Crystal structure of {title} ({formula}, space group {sg}): {look}. COD {cod_id}."[:600],
        "tags": sorted({*structures.slug(title).split("_"), *(s.lower() for s in comp), "crystal", "lattice",
                        "unit cell", style.replace("_", " ")} - {""}),
        "bounds": built["bounds"],
        "triangles": built["triangles"],
        "provenance": {
            "method": "builder", "source_site": "Crystallography Open Database",
            "page_url": COD_PAGE.format(id=cod_id), "source_url": cif_url,
            "record_id": cod_id, "title": title, "license": "CC0-1.0", "license_url": COD_LICENSE_URL,
            "modifications": [f"{look}, built from the CIF's symmetry-expanded sites",
                              "scaled to fit a unit cube"],
            "notes": builder_note(), "builder": BUILDER, "builder_version": VERSION,
        },
    }
    details = {
        "cod_id": cod_id, "cif_url": cif_url, "title": title, "formula": formula, "space_group": sg,
        "cell": cell,
        "matched_by": found["matched_by"], "candidates": found["candidates"],
        "alternatives": found["alternatives"], "form": form, "style": style,
        "sites_in_cell": len(sites), "atoms_drawn": last.get("atoms"), "bonds": last.get("bonds"),
        "radii": last.get("radii"), "nodes": built["nodes"], "bounds": built["bounds"],
        "triangles": built["triangles"], "detail": detail, "notes": notes, "builder_version": VERSION,
    }
    return BuildResult(True, files=built["files"], entry=entry, details=details)


INFO = BuilderInfo(
    name=BUILDER,
    kind="model",
    description="A crystal's unit cell or a small block of cells from the Crystallography Open Database: "
                "minerals, salts, metals and other crystalline solids (halite / table salt, quartz, "
                "diamond, graphite, ice, copper), atoms colored by element, with the cell edges. Not "
                "single molecules (molecule) or proteins (macromolecule).",
    needs="the mineral or compound name and its formula (e.g. 'halite NaCl', 'quartz SiO2', 'diamond C'), "
          "or a COD id",
    options=OPTIONS,
    build=build,
    version=VERSION,
)


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Build one crystal from the Crystallography Open Database "
                                             "(a check by eye).")
    ap.add_argument("input", help="a name and formula ('halite NaCl'), a formula, or a COD id")
    ap.add_argument("--block", action="store_true", help="2 x 2 x 2 cells")
    ap.add_argument("--space-filling", action="store_true", help="touching spheres, no bonds")
    ap.add_argument("--out", required=True, help="folder for model.glb and thumbnail.png")
    args = ap.parse_args(argv)
    options = tuple(o for o, on in (("block", args.block), ("space_filling", args.space_filling)) if on)
    result = build(BuildRequest(name=args.input, kind="model", input=args.input, options=options), Path(args.out))
    if not result.ok:
        print(f"can't build {args.input!r}: {result.reason}", file=sys.stderr)
        return 1
    print(json.dumps(result.details, indent=2))
    print(f"wrote {result.files['model']} and {result.files['thumbnail']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
