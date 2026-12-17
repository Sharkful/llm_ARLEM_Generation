"""
Search open libraries for the assets a provisioning plan routed to ``search`` (#110;
spec: PROVISIONING.md, "Search"), rank the hits, auto-pick one, and keep the ranked
top 10 for a reviewer (#116). The full run (``provision_lab.py``, #113) runs this
step; this CLI runs it alone on a run folder, like ``build_assets.py`` for builders.

    python "Code/Provisioning/search_assets.py" "Artifacts/Data/Provisioning/testing/<run>"
        [--only NAME ...] [--sources polyhaven nasa] [--model KEY] [--no-vision]
        [--redo] [--save] [--library PATH]
    python "Code/Provisioning/search_assets.py" <run> --choose NAME=RANK [--save]

Per asset:
1. **Collect** up to ``MAX_HITS`` hits across the sources (``sources.py``) for the
   plan's search keywords.
2. **Filter**, counting what is dropped and why (never hidden): a license outside the
   tier (CC0, public domain, CC-BY with an author), an unusable format, a known
   triangle count over ``SIMPLIFY_CEILING`` times the budget. A model over the budget
   but under that stays in, marked ``needs_simplifying``.
3. **Text pass**: a hit sharing no word with the asset (name, description, keywords),
   that its source didn't rank as relevant either, is an obvious mismatch; the rest
   are ordered and the best ``TOP_FOR_VISION`` kept.
4. **One vision call** (``CandidateRanking``) ranks their thumbnails against the
   plan's description and must-be-right facts: best first, fits or not, one-line reason
   each. Every shown candidate is ranked exactly once (one reask for all problems).
5. **Auto-pick** the best candidate that fits, fetch it and normalize it
   (``normalize.py``: glTF to GLB, textures within ``library.MAX_TEXTURE_SIDE``,
   centered and scaled to a unit cube); a texture becomes a JPG within that size. A
   model over the triangle budget is **simplified** (#113), and one more vision call
   (``SimplifiedCheck``) compares the source's picture with a render of the simplified
   model before it is accepted; a model that no longer looks right fails that
   candidate. If that fails, the next one that fits (up to ``FETCH_TRIES``), in rank
   order. Without pymeshlab, a best match over the budget is left
   ``needs_simplifying`` (``pending``), and a rerun with pymeshlab picks it up from the
   saved ranking with no new search. None fits: ``no_match`` (``build_composites.py
   --from-search``, #112, or a reviewer takes over). ``--no-vision`` ranks by text only
   and picks nothing (``needs_review``).

Output, in the run folder: ``search_results.json`` (rewritten after every asset: the
top 10 with thumbnails, links, licenses, authors, fits and reasons; what was dropped;
which one was chosen and by whom, ``auto`` or ``reviewer``; the cost),
``search/<asset>/NN.png`` (the thumbnails) and ``found/<asset>/`` (the chosen file and
its thumbnail). A rerun skips assets already decided (``--redo`` searches again);
``--choose NAME=RANK`` takes another candidate from the saved ranking, with no new
search or LLM call. ``--save`` stores what was found in the library with the lab's
names as aliases (``build_assets.save``).

Exit codes: 0 every asset found; 1 some not found, failed or left for review; 2 bad
input or environment.
"""

from __future__ import annotations

import argparse
import contextvars
import json
import re
import shutil
import sys
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from pydantic import BaseModel, ConfigDict, Field, model_validator

HERE = Path(__file__).resolve().parent
ENV_FILE = HERE.parent.parent / ".env"   # source keys (Poly Pizza, Smithsonian); the smoke test sets None
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import build_assets  # noqa: E402
import library  # noqa: E402
import llm  # noqa: E402
import normalize  # noqa: E402
import sources  # noqa: E402
from routing import strict_schema  # noqa: E402

RESULTS = "search_results.json"
MAX_HITS = 30          # across all sources, per asset
KEEP = 10              # ranked candidates kept for a reviewer
TOP_FOR_VISION = KEEP  # shown to the vision ranking: every ranked one is kept, so any can be picked
FETCH_TRIES = 3        # candidates that fit, tried in rank order
SOURCE_RELEVANT = 0.5  # a source's own score that keeps a hit through the text pass
# A model over the triangle budget is kept and ranked, marked as needing simplification
# (#113), unless it is over this many times the budget: then simplifying it that far
# would lose too much, and it is dropped before downloading.
SIMPLIFY_CEILING = 10


class OverBudget(sources.SourceError):
    """The model is over the triangle budget and couldn't be simplified here (#113)."""


RENDER = "simplified.png"   # beside a simplified model: what the vision check and a reviewer see

FORMATS = {"model": ("glb", "gltf"), "texture": ("jpg", "jpeg", "png")}


# ── Filter and text pass ──────────────────────────────────────────────


def queries_for(asset: dict) -> list[str]:
    plan = asset.get("plan") or {}
    q = [k.strip() for k in plan.get("search_keywords") or [] if k.strip()]
    return q or [" ".join(sorted(sources.words(asset["name"])))]


def collect(asset: dict, chosen_sources: list) -> tuple[list[sources.Candidate], dict]:
    """Hits from every source (deduplicated, at most ``MAX_HITS``), and per source the
    number of hits or the error."""
    hits: dict[str, sources.Candidate] = {}
    per_source = {}
    for src in chosen_sources:
        try:
            found = src.search(queries_for(asset), asset["kind"])
            per_source[src.name] = {"hits": len(found)}
            notes = [n for n in (getattr(src, "note", ""),
                                 "the source's listing was cut short" if getattr(src, "truncated", False) else "")
                     if n]
            if notes:
                per_source[src.name]["note"] = "; ".join(notes)
        except sources.SourceError as exc:
            per_source[src.name] = {"error": str(exc)}
            continue
        for c in found:
            hits.setdefault(c.key, c)
    ordered = sorted(hits.values(), key=lambda c: -c.source_score)[:MAX_HITS]
    return ordered, per_source


def filter_candidates(cands: list[sources.Candidate], kind: str):
    """(kept, dropped: reason -> candidate keys)."""
    kept, dropped = [], {}
    for c in cands:
        if c.license not in library.ALLOWED_LICENSES:
            why = "license"
        elif library.ALLOWED_LICENSES[c.license] and not c.author:
            why = "license_without_author"   # CC-BY needs the author to credit
        elif c.format.lower() not in FORMATS[kind]:
            why = "format"
        elif c.triangles and c.triangles > library.MAX_MODEL_TRIANGLES * SIMPLIFY_CEILING:
            why = "too_many_triangles"
        else:
            kept.append(c)
            continue
        dropped.setdefault(why, []).append(c.key)
    return kept, dropped


def text_score(asset: dict, c: sources.Candidate) -> float:
    plan = asset.get("plan") or {}
    want = sources.words(" ".join([asset["name"], plan.get("description", ""), *queries_for(asset)]))
    have = sources.words(" ".join([c.name, *c.tags, c.description]))
    return len(want & have) / max(len(want), 1)


def text_pass(asset: dict, cands: list[sources.Candidate]):
    """(kept, best first, at most ``TOP_FOR_VISION``; scores by key; dropped keys)."""
    scores = {c.key: text_score(asset, c) for c in cands}
    kept = [c for c in cands if scores[c.key] > 0 or c.source_score >= SOURCE_RELEVANT]
    dropped = [c.key for c in cands if c not in kept]
    kept.sort(key=lambda c: (-(scores[c.key] + c.source_score), c.key))
    return kept[:TOP_FOR_VISION], scores, dropped


# ── Vision ranking ────────────────────────────────────────────────────

_SCOPE: contextvars.ContextVar = contextvars.ContextVar("ranking_scope", default=None)


@contextmanager
def ranking_scope(count: int):
    """Check ``CandidateRanking`` against candidates numbered 1..count."""
    token = _SCOPE.set(count)
    try:
        yield
    finally:
        _SCOPE.reset(token)


class RankedCandidate(BaseModel):
    model_config = ConfigDict(json_schema_extra=strict_schema(set()))
    number: int = Field(description="The candidate's number, as shown.")
    fits: bool = Field(False, description="True only if it clearly shows this asset as described, "
                                          "usable in the lab as it is.")
    reason: str = Field("", description="One sentence a reviewer can check.")


class CandidateRanking(BaseModel):
    ranking: list[RankedCandidate] = Field(default_factory=list,
                                           description="Every shown candidate once, best first.")

    @model_validator(mode="after")
    def _check(self):
        count = _SCOPE.get()
        if count is None:
            return self
        problems, seen = [], set()
        for r in self.ranking:
            if not 1 <= r.number <= count:
                problems.append(f"candidate {r.number} wasn't shown (the numbers are 1 to {count})")
            elif r.number in seen:
                problems.append(f"candidate {r.number} is ranked more than once")
            seen.add(r.number)
            if not r.reason.strip():
                problems.append(f"candidate {r.number}: the reason is empty")
        missing = [str(n) for n in range(1, count + 1) if n not in seen]
        if missing:
            problems.append("these candidates aren't ranked: " + ", ".join(missing))
        if problems:
            raise ValueError("Fix these problems and rank every candidate again:\n- " + "\n- ".join(problems))
        return self


def build_ranking_prompt(asset: dict, cands: list[sources.Candidate], thumbs: dict) -> list:
    """Text and thumbnail files, in order: the asset, then each numbered candidate."""
    plan = asset.get("plan") or {}
    facts = "\n".join(f"- {f}" for f in plan.get("must_be_right") or []) or "- (none given)"
    what = "3D model" if asset["kind"] == "model" else "texture (an image wrapped onto a model)"
    parts: list = [f"""You choose a {what} for an augmented-reality science lab on a headset, from \
candidates found in free libraries. Judge each candidate by its picture and its name.

THE ASSET
name in the lab: {asset['name']}
form: {plan.get('form', '')}
what it should look like: {plan.get('description', '')}
must be right:
{facts}

RULES
- fits = true only if the candidate clearly IS this asset as described (the same object or surface, \
recognizable), usable as it is: not a different thing, not a whole scene that merely contains it, not a \
cartoon when the lab needs a realistic one (or the reverse).
- When unsure, fits = false: a reviewer can still choose it from the saved ranking.
- Rank every candidate once, best first, whether it fits or not.
- reason: one sentence a reviewer can check.

CANDIDATES ({len(cands)})"""]
    for n, c in enumerate(cands, start=1):
        tags = f"; tags: {', '.join(c.tags[:12])}" if c.tags else ""
        desc = f"; {' '.join(c.description.split())[:160]}" if c.description else ""
        parts.append(f"Candidate {n}: {c.name} (from {c.source}{tags}{desc})"
                     + ("" if c.key in thumbs else " [no picture]"))
        if c.key in thumbs:
            parts.append(thumbs[c.key])
    return parts


class SimplifiedCheck(BaseModel):
    model_config = ConfigDict(json_schema_extra=strict_schema(set()))
    still_fits: bool = Field(False, description="True only if the simplified model still clearly "
                                                "shows this asset as described, usable in the lab.")
    reason: str = Field("", description="One sentence a reviewer can check.")

    @model_validator(mode="after")
    def _check(self):
        if not self.reason.strip():
            raise ValueError("Give a reason: one sentence a reviewer can check.")
        return self


def build_simplified_prompt(asset: dict, cand: sources.Candidate, source_picture: Optional[Path],
                            render: Path, before: int, after: int) -> list:
    """The asset, the source's own picture (if any) and a render of the simplified model."""
    plan = asset.get("plan") or {}
    facts = "\n".join(f"- {f}" for f in plan.get("must_be_right") or []) or "- (none given)"
    parts: list = [f"""A 3D model for an augmented-reality science lab on a headset was found in a free \
library and had too many triangles, so it was simplified from {before} to {after} triangles. Judge \
whether the simplified model is still usable.

THE ASSET
name in the lab: {asset['name']}
form: {plan.get('form', '')}
what it should look like: {plan.get('description', '')}
must be right:
{facts}

THE MODEL: {cand.name} (from {cand.source})

RULES
- still_fits = true only if the simplified model still clearly shows this asset, with what must be \
right still visible: not melted, torn, full of holes or missing parts.
- The render is plain: each triangle is drawn in one color sampled from its texture, with simple \
lighting, so it looks flatter and blockier than the real model will. Judge the shape and the parts, \
not the rendering quality.
- When unsure, still_fits = false: a reviewer can still choose it.
- reason: one sentence a reviewer can check."""]
    if source_picture is not None and source_picture.is_file():
        parts += ["Picture 1: the library's own picture of the original model.", source_picture,
                  "Picture 2: a render of the simplified model.", render]
    else:
        parts += ["The library has no picture of the original. A render of the simplified model:", render]
    return parts


# ── Fetch the chosen candidate ────────────────────────────────────────


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_") or "asset"


def prepare(cand: sources.Candidate, asset: dict, work: Path, out: Path, thumb: Optional[Path],
            simplify: bool = False, check=None) -> dict:
    """Fetch, convert and check the candidate; write ``out/<role file>`` (and its
    thumbnail). Returns the library entry fields and files. Raises ``SourceError``.
    ``simplify`` lets a model over the triangle budget be simplified (else
    ``OverBudget``). ``check(result, staging)`` runs before the result replaces an
    earlier pick, and refuses it by raising ``SourceError``."""
    if work.exists():
        shutil.rmtree(work)
    work.mkdir(parents=True)
    main = sources.SOURCES[cand.source].fetch(cand, work)
    final, out = out, out.parent / f".{out.name}.new"   # built here; replaces final only when all passed
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    try:
        result = _prepare_files(cand, asset, main, out, thumb, simplify)
        if check is not None:
            check(result, out)
    except BaseException:
        shutil.rmtree(out, ignore_errors=True)
        raise
    build_assets.swap_in(out, final)   # the earlier pick comes back if this fails
    shutil.rmtree(work, ignore_errors=True)
    result["files"] = {role: final / p.name for role, p in result["files"].items()}
    if result.get("simplified"):
        result["simplified"]["render"] = final / RENDER
    return result


def _prepare_files(cand: sources.Candidate, asset: dict, main: Path, out: Path, thumb: Optional[Path],
                   simplify: bool = False) -> dict:
    """Convert and check ``main`` into ``out`` (prepare's staging folder)."""
    files: dict[str, Path] = {}
    entry: dict = {}
    mods = []
    simplified = None
    if asset["kind"] == "model":
        try:
            got = normalize.normalize_model(main, out, simplify=simplify, picture_name=RENDER)
        except normalize.OverBudgetError as exc:
            raise OverBudget(str(exc)) from exc
        except Exception as exc:   # an unreadable or unfixable file fails this candidate only
            msg = str(exc) if isinstance(exc, normalize.NormalizeError) else f"{type(exc).__name__}: {exc}"
            raise sources.SourceError(f"the model couldn't be used ({msg})") from exc
        files["model"] = got["files"]["model"]
        if main.suffix.lower() != ".glb":
            mods.append("converted from glTF to GLB")
        mods += got["modifications"]
        entry.update(bounds=got["bounds"], triangles=got["triangles"])
        render = got["files"]["picture"]
        if got["simplified"]:
            simplified = {"from": got["triangles_before"], "to": got["triangles"]}
        if not (thumb and thumb.is_file()):   # no picture from the source: the render is the thumbnail
            files["thumbnail"] = out / library.ROLE_FILES["thumbnail"]
            shutil.copyfile(render, files["thumbnail"])
        if not got["simplified"]:
            render.unlink(missing_ok=True)   # kept only beside a simplified model
    else:
        from PIL import Image
        try:
            with Image.open(main) as img:
                img = img.convert("RGB")
                if max(img.size) > library.MAX_TEXTURE_SIDE:
                    img.thumbnail((library.MAX_TEXTURE_SIDE, library.MAX_TEXTURE_SIDE))
                    mods.append(f"resized to at most {library.MAX_TEXTURE_SIDE} px")
                files["texture"] = out / library.ROLE_FILES["texture"]
                img.save(files["texture"], format="JPEG", quality=90)
                entry.update(pixels=list(img.size), mapping=cand.mapping or "uv")
        except OSError as exc:
            raise sources.SourceError(f"the texture couldn't be read ({exc})") from exc
        if main.suffix.lower() not in (".jpg", ".jpeg"):
            mods.append("converted to JPG")
    if thumb and thumb.is_file():
        files["thumbnail"] = out / library.ROLE_FILES["thumbnail"]
        shutil.copyfile(thumb, files["thumbnail"])
    elif asset["kind"] == "texture":
        files["thumbnail"] = out / library.ROLE_FILES["thumbnail"]
        library.make_thumbnail(files["texture"], files["thumbnail"])
    plan = asset.get("plan") or {}
    asset_id = f"{cand.source}_{_slug(cand.id)}"[:120]
    entry.update({
        "asset_id": asset_id,
        "kind": asset["kind"],
        "name": asset_id,   # unique: two sources (or two assets) can share a display name
        "form": plan.get("form") or None,
        "description": " ".join(f"{cand.name}. {cand.description}".split())[:600]
                       or cand.name,
        "tags": sorted({t.lower() for t in cand.tags})[:30],
        "provenance": {
            "method": "search", "source_site": cand.source, "page_url": cand.page_url,
            "record_id": cand.id, "author": cand.author, "title": cand.name,
            "license": cand.license, "license_url": cand.license_url,
            "modifications": mods, "notes": cand.notes or None,
        },
    })
    return {"entry": entry, "files": files, "simplified": simplified}


# ── One asset ─────────────────────────────────────────────────────────


def _rel(path: Path, run_dir: Path) -> str:
    return str(path.relative_to(run_dir)).replace("\\", "/")


def search_one(asset: dict, run_dir: Path, folder: str, chosen_sources, run_llm) -> dict:
    rec = {"name": asset["name"], "kind": asset["kind"], "merged_names": asset["merged_names"],
           "queries": queries_for(asset), "status": "no_match"}
    cands, rec["sources"] = collect(asset, chosen_sources)
    rec["hits"] = len(cands)
    kept, dropped = filter_candidates(cands, asset["kind"])
    kept, scores, mismatches = text_pass(asset, kept)
    if mismatches:
        dropped["text_mismatch"] = mismatches
    rec["dropped"] = {k: len(v) for k, v in dropped.items()}
    if not kept:
        errors = [s for s in rec["sources"].values() if "error" in s]
        if errors and len(errors) == len(rec["sources"]):
            rec.update(status="failed", reason="every source failed: "
                       + "; ".join(f"{n}: {s['error']}" for n, s in rec["sources"].items()))
        else:
            rec["reason"] = "no usable candidate in any source"
        return rec

    thumb_dir = run_dir / "search" / folder
    if thumb_dir.exists():
        shutil.rmtree(thumb_dir)
    thumb_dir.mkdir(parents=True)
    thumbs = {}
    for n, c in enumerate(kept, start=1):
        dest = thumb_dir / f"{n:02d}.png"
        if sources.fetch_thumbnail(c, dest):
            thumbs[c.key] = dest

    order = [(c, None, "") for c in kept]   # (candidate, fits, reason), best first
    if run_llm is not None:
        with ranking_scope(len(kept)):
            ranking, rec["ranking_call"] = run_llm.call(CandidateRanking,
                                                        build_ranking_prompt(asset, kept, thumbs))
        if ranking is None:
            rec.update(status="failed", reason="the ranking call failed")
            return rec
        order = [(kept[r.number - 1], r.fits, r.reason) for r in ranking.ranking]
    rec["ranked"] = [{
        "rank": i, **c.to_json(), "text_score": round(scores[c.key], 3),
        "thumbnail": _rel(thumbs[c.key], run_dir) if c.key in thumbs else None,
        "fits": fits, "reason": reason,
        "needs_simplifying": bool(c.triangles and c.triangles > library.MAX_MODEL_TRIANGLES),
    } for i, (c, fits, reason) in enumerate(order[:KEEP], start=1)]

    if run_llm is None:
        rec.update(status="needs_review", reason="ranked by text only (--no-vision); a reviewer chooses")
        return rec
    fitting = [(r, c) for r, (c, fits, _) in zip(rec["ranked"], order) if fits]
    return pick(rec, asset, run_dir, folder, fitting, run_llm)


def _simplified_check(asset: dict, cand: sources.Candidate, rank: int, picture: Optional[Path],
                      run_llm, rec: dict):
    """prepare's check: a simplified model is accepted only if one vision call says it
    still shows the asset (the source's picture beside a render of the result)."""
    def check(result: dict, staging: Path) -> None:
        simplified = result.get("simplified")
        if not simplified:
            return
        prompt = build_simplified_prompt(asset, cand, picture, staging / RENDER,
                                         simplified["from"], simplified["to"])
        verdict, call = run_llm.call(SimplifiedCheck, prompt)
        rec.setdefault("simplify_checks", []).append({"rank": rank, **call})
        if verdict is None:
            raise sources.SourceError("the vision check of the simplified model failed")
        simplified["check"] = {"by": "vision", "still_fits": verdict.still_fits, "reason": verdict.reason}
        rec["simplify_checks"][-1].update(still_fits=verdict.still_fits, reason=verdict.reason)
        if not verdict.still_fits:
            raise sources.SourceError(f"simplified from {simplified['from']} to {simplified['to']} "
                                      f"triangles, it no longer looks right: {verdict.reason}")
    return check


def _accept(rec: dict, got: dict, rank: int, by: str, run_dir: Path) -> None:
    rec.update(status="found", chosen={"rank": rank, "by": by}, entry=got["entry"],
               files={k: _rel(v, run_dir) for k, v in got["files"].items()}, _files=got["files"])
    for stale in ("pending", "reason", "simplified"):
        rec.pop(stale, None)
    if got.get("simplified"):
        s = dict(got["simplified"])
        s["render"] = _rel(s["render"], run_dir)
        s.setdefault("check", {"by": by})
        rec["simplified"] = s


def pick(rec: dict, asset: dict, run_dir: Path, folder: str, fitting: list, run_llm) -> dict:
    """Fetch the best of ``fitting`` (``(ranked row, candidate)`` pairs that fit, best
    first) that passes, up to ``FETCH_TRIES``; a model over the budget is simplified and
    re-checked. Without pymeshlab, a best match over the budget is left
    ``needs_simplifying``."""
    cannot_simplify = normalize.simplify_available()
    tries, known_over = [], []
    rec["status"] = "no_match"
    rec.pop("fetch_errors", None)
    for r, c in fitting:
        if len(tries) >= FETCH_TRIES:
            break
        # Known to be over the budget (a source's triangle count) with no way to simplify:
        # never downloaded, and never using up a try an in-budget candidate could have.
        if r["needs_simplifying"] and cannot_simplify:
            known_over.append(r["rank"])
            continue
        picture = run_dir / r["thumbnail"] if r.get("thumbnail") else None
        try:
            got = prepare(c, asset, run_dir / "search" / folder / "fetch", run_dir / "found" / folder,
                          picture, simplify=not cannot_simplify,
                          check=_simplified_check(asset, c, r["rank"], picture, run_llm, rec))
        except Exception as exc:   # anything wrong with this candidate fails it, not the run
            msg = str(exc) if isinstance(exc, sources.SourceError) else f"{type(exc).__name__}: {exc}"
            tries.append({"rank": r["rank"], "error": msg, "over_budget": isinstance(exc, OverBudget)})
            continue
        _accept(rec, got, r["rank"], "auto", run_dir)
        break
    if tries:
        rec["fetch_errors"] = tries
    if rec["status"] != "found":
        over = sorted(known_over + [t["rank"] for t in tries if t["over_budget"]])
        if over:   # kept for when pymeshlab can simplify it: the best match that fits, over the budget
            rec.update(status="needs_simplifying", pending={"rank": over[0]},
                       reason=f"the best match that fits is over the triangle budget of "
                              f"{library.MAX_MODEL_TRIANGLES}, and {cannot_simplify}; a rerun "
                              "with pymeshlab simplifies it")
        else:
            rec["reason"] = ("no candidate fits" if not fitting
                             else "every candidate that fits failed to fetch or check")
            rec["status"] = "no_match" if not tries else "failed"
    return rec


def _candidate(row: dict) -> sources.Candidate:
    return sources.Candidate(**{k: row[k] for k in sources.Candidate.__dataclass_fields__ if k in row})


def retry_pending(rec: dict, asset: dict, run_dir: Path, folder: str, run_llm) -> dict:
    """An asset left ``needs_simplifying``: pick again from its saved ranking (the
    candidates that fit, in rank order), simplifying now. No new search."""
    rec = dict(rec)
    fitting = [(r, _candidate(r)) for r in rec.get("ranked") or [] if r.get("fits")]
    return pick(rec, asset, run_dir, folder, fitting, run_llm)


def choose(rec: dict, rank: int, run_dir: Path, folder: str, asset: dict) -> dict:
    """A reviewer's choice from the saved ranking: no new search, no LLM call."""
    row = next((r for r in rec.get("ranked") or [] if r["rank"] == rank), None)
    if row is None:
        raise ValueError(f"{rec['name']} has no candidate ranked {rank}")
    thumb = run_dir / row["thumbnail"] if row.get("thumbnail") else None
    # A reviewer's choice is simplified when it needs to be, with no vision check: they chose it.
    got = prepare(_candidate(row), asset, run_dir / "search" / folder / "fetch", run_dir / "found" / folder,
                  thumb, simplify=True)
    _accept(rec, got, rank, "reviewer", run_dir)
    rec.pop("fetch_errors", None)
    return rec


# ── CLI ───────────────────────────────────────────────────────────────


def _key(a: dict) -> tuple[str, str]:
    """An asset's key: a model and a texture can share a name."""
    return a.get("kind") or "model", library.name_key(a["name"])


def _folders(assets: list[dict]) -> dict[tuple[str, str], str]:
    """A folder name per asset, unique ignoring case (as build_assets does)."""
    used, out = set(), {}
    for a in assets:
        folder = base = build_assets._folder_name(a["name"])
        n = 2
        while folder.lower() in used:
            folder, n = f"{base}_{n}", n + 1
        used.add(folder.lower())
        out[_key(a)] = folder
    return out


def _line(rec: dict) -> str:
    name = rec["name"][:32]
    if rec["status"] == "found":
        c = next(r for r in rec["ranked"] if r["rank"] == rec["chosen"]["rank"])
        saved = rec.get("saved")
        simp = rec.get("simplified")
        return (f"  found   {name:32} {c['source']}:{c['name']} (rank {c['rank']} of {len(rec['ranked'])}, "
                f"{c['license']}, by {rec['chosen']['by']}"
                + (f"; simplified {simp['from']} -> {simp['to']} triangles" if simp else "") + ")"
                + (f" -> library {saved['asset_id']}" if saved else "")
                + (f" (not saved: {rec['save_error']})" if rec.get("save_error") else ""))
    label = {"no_match": "NO MATCH", "needs_review": "REVIEW", "failed": "FAILED",
             "needs_simplifying": "SIMPLIFY"}[rec["status"]]
    return f"  {label:7} {name:32} {rec.get('hits', 0)} hit(s): {rec.get('reason', '')}"


def main(argv: Optional[list[str]] = None, *, call_fn: Optional[llm.CallFn] = None) -> int:
    ap = argparse.ArgumentParser(description="Search open libraries for a plan's search-routed assets.")
    ap.add_argument("run", help="a provision_lab.py run folder, or its provisioning_manifest.json")
    ap.add_argument("--only", nargs="+", metavar="NAME", help="these assets only (lab names)")
    ap.add_argument("--sources", nargs="+", choices=sorted(sources.SOURCES), help="these sources only")
    ap.add_argument("--model", default=llm.DEFAULT_MODEL,
                    help=f"benchmark_config.MODELS key for the vision ranking (default {llm.DEFAULT_MODEL})")
    ap.add_argument("--no-vision", action="store_true",
                    help="rank by text only and pick nothing (no API key needed)")
    ap.add_argument("--redo", action="store_true", help="search again assets already decided")
    ap.add_argument("--max-triangles", type=int, metavar="N",
                    help=f"triangle limit for this run (default library.MAX_MODEL_TRIANGLES, "
                         f"{library.MAX_MODEL_TRIANGLES}); a model over it but under "
                         f"{SIMPLIFY_CEILING}x is kept and simplified to it")
    ap.add_argument("--choose", nargs="+", metavar="NAME=RANK",
                    help="take this candidate from the saved ranking (no new search)")
    ap.add_argument("--save", action="store_true",
                    help="store what was found in the asset library, with the lab's names as aliases")
    ap.add_argument("--library", help=f"library folder (default: ${library.LIBRARY_ENV}, else "
                                      f"{library.DEFAULT_LIBRARY})")
    args = ap.parse_args(argv)

    def fail(msg: str) -> int:
        print(f"error: {msg}", file=sys.stderr)
        return 2

    path = Path(args.run)
    manifest_path = path / build_assets.MANIFEST if path.is_dir() else path
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return fail(f"cannot read {manifest_path}: {exc}")
    if not isinstance(manifest, dict) or manifest.get("tool") != "provision_lab":
        return fail(f"{manifest_path} is not a provision_lab manifest")
    run_dir = manifest_path.parent
    if args.max_triangles is not None:
        if args.max_triangles <= 0:
            return fail("--max-triangles must be positive")
        library.MAX_MODEL_TRIANGLES = args.max_triangles   # both the filter and the fetch check read it
    todo = build_assets.targets(manifest, route=lambda r: r == "search")
    folders = _folders(todo)
    by_name = {library.name_key(a["name"]) for a in todo}
    if args.only:
        unknown = {library.name_key(n) for n in args.only} - by_name
        if unknown:
            return fail(f"not routed to search in this plan: {', '.join(sorted(unknown))}")
        todo = [a for a in todo if library.name_key(a["name"]) in {library.name_key(n) for n in args.only}]

    results_path = run_dir / RESULTS
    previous = {}
    if results_path.is_file():
        try:
            previous = {_key(a): a
                        for a in json.loads(results_path.read_text(encoding="utf-8")).get("assets", [])}
        except (OSError, ValueError, AttributeError, KeyError) as exc:
            return fail(f"cannot read {results_path}: {exc}")

    choices = {}
    for c in args.choose or []:
        name, _, rank = c.rpartition("=")
        if not name or not rank.isdigit():
            return fail(f"--choose takes NAME=RANK, not {c!r}")
        keys = [k for k, rec in previous.items() if k[1] == library.name_key(name) and rec.get("ranked")]
        if not keys:
            return fail(f"{name} has no saved ranking to choose from (search it first)")
        choices.update({k: int(rank) for k in keys})

    store = None
    if args.save:
        try:
            store = library.open_store(args.library)
        except (library.LibraryError, OSError) as exc:
            return fail(f"--save needs an asset library: {exc}")

    try:   # keys for sources such as Poly Pizza live in .env, like the LLM keys
        from dotenv import load_dotenv
        if ENV_FILE is not None:
            load_dotenv(ENV_FILE)
    except ImportError:
        pass
    chosen_sources = []
    for n in args.sources or sources.SOURCES:
        why = sources.SOURCES[n].unavailable()
        if why and args.sources:
            return fail(f"source {n} can't be used: {why}")
        if why:
            print(f"note: skipping {n}: {why}")
        else:
            chosen_sources.append(sources.SOURCES[n])
    to_search = [a for a in todo if _key(a) not in choices
                 and (args.redo or previous.get(_key(a), {}).get("status")
                      in (None, "failed"))]
    # Left over the budget by an earlier run (no pymeshlab then): picked again from the
    # saved ranking, simplifying now. Needs the vision check, so not with --no-vision.
    to_retry = [a for a in todo if _key(a) not in choices and not args.redo
                and not args.no_vision and normalize.simplify_available() is None
                and previous.get(_key(a), {}).get("status") == "needs_simplifying"]
    run_llm = None
    if (to_search or to_retry) and not args.no_vision:
        if call_fn is None:
            try:
                llm.check_environment(args.model)
            except KeyError as exc:
                return fail(exc.args[0])
            except SystemExit as exc:
                return fail(f"environment check failed ({exc.code})")
        run_llm = llm.TrackedLLM(args.model, call_fn=call_fn)

    results = dict(previous)

    def write():
        record = {
            "tool": "search_assets", "manifest": manifest_path.name,
            "updated": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "sources": [s.name for s in chosen_sources],
            "vision_model": None if args.no_vision else args.model,
            "max_triangles": library.MAX_MODEL_TRIANGLES,
            "llm": run_llm.summary() if run_llm is not None else None,
            "library_after": store.identity() if store is not None else None,
            "counts": {s: sum(r["status"] == s for r in results.values())
                       for s in ("found", "needs_simplifying", "no_match", "needs_review", "failed")},
            "assets": [{k: v for k, v in r.items() if not k.startswith("_")} for r in results.values()],
        }
        library.write_json_atomic(results_path, record)

    print(f"searching {len(to_search)} of {len(todo)} asset(s) routed to search"
          + (f"; {len(to_retry)} left over the triangle budget picked again" if to_retry else "")
          + (f"; {len(choices)} chosen by a reviewer" if choices else "") + "...")
    for asset in todo:
        key = _key(asset)
        folder = folders[key]
        if key in choices:
            rec = dict(previous[key])
            rec.pop("choose_error", None)   # an earlier failed choice
            try:
                rec = choose(rec, choices[key], run_dir, folder, asset)
            except Exception as exc:   # the earlier result and its files stay as they were
                rec["choose_error"] = (str(exc) if isinstance(exc, (ValueError, sources.SourceError))
                                       else f"{type(exc).__name__}: {exc}")
                print(f"  FAILED  {asset['name'][:32]:32} choosing rank {choices[key]}: {exc}")
                results[key] = rec
                write()
                continue
        elif asset in to_search:
            rec = search_one(asset, run_dir, folder, chosen_sources, run_llm)
        elif asset in to_retry:
            rec = retry_pending(previous[key], asset, run_dir, folder, run_llm)
        elif store is not None and previous.get(key, {}).get("status") == "found" \
                and "saved" not in previous[key]:
            # found by an earlier run, not saved yet: save it from its found/ files now
            rec = dict(previous[key])
            files = {role: run_dir / path for role, path in (rec.get("files") or {}).items()}
            if files and all(p.is_file() for p in files.values()):
                rec["_files"] = files
            else:
                rec["save_error"] = "its found/ files are missing; search it again with --redo"
        else:
            continue
        if rec["status"] == "found" and store is not None and "_files" in rec:
            rec.pop("save_error", None)   # an earlier failed save; set again if this one fails
            build_assets.save(store, rec)
        results[key] = rec
        write()
        print(_line(rec))
    write()
    c = {s: sum(results[_key(a)]["status"] == s for a in todo if _key(a) in results)
         for s in ("found", "needs_simplifying", "no_match", "needs_review", "failed")}
    summary = run_llm.summary() if run_llm is not None else None
    cost = f", ranking ${summary['cost']['total_usd']:.4f}" if summary and summary.get("cost") else ""
    print(f"{c['found']} found, {c['needs_simplifying']} to simplify, {c['no_match']} no match, "
          f"{c['needs_review']} for review, "
          f"{c['failed']} failed{cost}; results: {results_path}")
    if summary and summary.get("served_models"):
        llm._benchmark().warn_served_model(run_llm.model_config.model_id, summary["served_models"])
    return 0 if c["found"] == len(todo) else 1


if __name__ == "__main__":
    sys.exit(main())
