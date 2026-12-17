"""
Package a provisioned lab (#113; spec: PROVISIONING.md, "Output"): the last step of
``provision_lab.py``'s full run. It reads what each step left in the run folder
(``build_results.json``, ``search_results.json``, ``composite_results.json``), works
out per asset what it became, rewrites a copy of the lab (``rewrite_lab.rewrite_run``,
with the made and found files as ``provided``), and writes the resources bundle:

    <Name>Lab/
        Models/<prefab>.glb       every model the lab names that the headset doesn't build
        Textures/<texture>.jpg    every texture the lab names (the moon-lab maps included)
        CREDITS.txt               one block per shipped file (HEADSET_CONTRACT.md, "Credits")
        <Lab_Name>.json           the rewritten lab, 0-1 colors converted to 0-255
    <Name>Lab.zip

then checks the zip with ``bundle.validate_bundle(..., complete=True)``. A model or
texture nothing could provide is left as the lab names it (the headset shows a gray
placeholder cube) and listed for a reviewer.

With ``bundle_dir`` (``provision_lab.py --bundle``) the files go into an existing
bundle folder, e.g. one narration made: its lab JSON (with narration's clip names) is
the lab that is rewritten. A copy of it is kept in the run folder the first time, so a
rerun rewrites the same source, never its own output.
"""

from __future__ import annotations

import json
import re
import shutil
import sys
from collections import Counter
from pathlib import Path
from typing import Optional

HERE = Path(__file__).resolve().parent
PROJECT_ROOT = HERE.parent.parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import library  # noqa: E402
import rewrite_lab  # noqa: E402
from library import name_key  # noqa: E402

BUILD_RESULTS = "build_results.json"
SEARCH_RESULTS = "search_results.json"
COMPOSITE_RESULTS = "composite_results.json"
BUNDLE_SOURCE = "bundle_source"
STAGED = "bundle_lab"   # the rewritten lab, checked here before it goes into the bundle   # the --bundle folder's lab JSON as it was before the first run

# What became of an asset (``status`` in the run record).
PROVIDED = ("built", "found", "assembled")        # a file this run made or found, shipped
REVIEW_SHIPPED = ("needs_review",)                # a model shipped that a person should look at
DONE = ("library", "shape", "ui", *PROVIDED)
RETRY = ("failed", "not_run", "needs_simplifying")    # a rerun (--resume) may still provide it
PLACEHOLDER = ("no_match", "unsupported", "flagged", "unplanned")  # nothing automatic is left


def _bundle():
    narration = str(PROJECT_ROOT / "Code" / "Narration")
    if narration not in sys.path:
        sys.path.append(narration)
    import bundle
    return bundle


def _read(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _by_name(results: dict) -> dict[tuple[str, str], dict]:
    """(kind, name key) -> record: a model and a texture can share a name."""
    out = {}
    for rec in results.get("assets") or []:
        if isinstance(rec, dict) and rec.get("name"):
            out.setdefault((rec.get("kind") or "model", name_key(rec["name"])), rec)
    return out


def credits_block(path_in_bundle: str, entry) -> str:
    """One CREDITS.txt block (HEADSET_CONTRACT.md, "Credits")."""
    p = entry.provenance
    url = p.license_url or library.LICENSE_URLS.get(p.license)
    return (f"{path_in_bundle}\n"
            f"  \"{p.title or entry.name}\" by {p.author or 'unknown author'}"
            f" ({p.page_url or p.source_url})\n"
            f"  License: {p.license}" + (f" ({url})" if url else "") + "\n"
            f"  Changes: {'; '.join(p.modifications) if p.modifications else 'none'}\n")


# ── What each asset became ────────────────────────────────────────────


def outcomes(run_dir: Path, manifest: dict) -> dict[tuple[str, str], dict]:
    """(kind, name key) -> ``{"name", "kind", "route", "status", "reason"?, "file"?,
    "entry"?}`` for every asset the plan lists, from the steps' results files. ``file``
    is the model or texture to ship (a path in the run folder); merged assets follow
    their target."""
    built = _by_name(_read(run_dir / BUILD_RESULTS))
    found = _by_name(_read(run_dir / SEARCH_RESULTS))
    assembled = _by_name(_read(run_dir / COMPOSITE_RESULTS))
    assets = manifest.get("assets") or []
    out: dict[tuple[str, str], dict] = {}

    def provided(rec: dict, status: str, role: str) -> dict:
        files = rec.get("files") or {}
        path = run_dir / files[role] if files.get(role) else None
        if path is None or not path.is_file():
            return {"status": "failed", "reason": f"its {role} file is missing from the run folder "
                                                  f"({files.get(role) or 'not recorded'})"}
        return {"status": status, "file": path, "entry": rec.get("entry")}

    def composite(key: tuple[str, str], fallback: dict) -> dict:
        rec = assembled.get(key)
        if rec is None:
            return fallback
        if rec.get("status") in ("built", "needs_review"):
            got = provided(rec, "assembled" if rec["status"] == "built" else "needs_review", "model")
            if rec["status"] == "needs_review" and got["status"] == "needs_review":
                got["reason"] = "the composite's review didn't pass: a person should look at it"
            return got
        return {"status": "failed", "reason": rec.get("reason") or rec.get("error")
                or "the composite couldn't be built"}

    for a in assets:
        kind, key, plan = a["kind"], name_key(a["name"]), a.get("plan") or {}
        route, status = plan.get("route"), a.get("status")
        rec: dict = {"name": a["name"], "kind": kind, "route": route}
        if status in ("available", "reused"):
            rec.update(status="library", route="library")
        elif status == "flagged":
            rec.update(status="flagged", route=a.get("review_route") or route,
                       reason=a.get("review_reason") or "flagged for a reviewer by the plan")
        elif status == "merged":
            rec.update(status="merged", same_as=plan.get("same_as"))
        elif status != "planned":
            rec.update(status="unplanned", reason=f"the plan's status for it is {status!r}")
        elif route in ("shape", "ui"):
            rec["status"] = route
        elif str(route).startswith("builder:"):
            b = built.get((kind, key))
            if b is None:
                rec.update(status="not_run", reason="the builder step has no record of it")
            elif b.get("ok"):
                rec.update(provided(b, "built", "model"))
            else:
                rec.update(status="failed", reason=b.get("reason") or "the builder failed")
        elif route == "search":
            s = found.get((kind, key))
            if s is None:
                rec.update(status="not_run", reason="the search step has no record of it")
            elif s.get("status") == "found":
                rec.update(provided(s, "found", kind))
            elif s.get("status") == "no_match" and kind == "model":
                rec.update(composite((kind, key), {"status": "no_match",
                                           "reason": s.get("reason") or "no source had a match"}))
                if rec["status"] in ("assembled", "needs_review"):
                    rec["route"] = "search, then composite"
            elif s.get("status") == "needs_simplifying":
                rec.update(status="needs_simplifying", reason=s.get("reason"))
            else:
                rec.update(status="no_match" if s.get("status") == "no_match" else "failed",
                           reason=s.get("reason") or s.get("status"))
        elif route == "composite":
            rec.update(composite((kind, key), {"status": "not_run",
                                       "reason": "the composite step has no record of it"}))
        else:
            rec.update(status="unsupported",
                       reason=f"nothing provides the {route!r} route yet: the headset shows a "
                              f"placeholder" + (" (texture drawing and generation: #118)"
                                                if route in ("draw", "generate") else ""))
        out[(kind, key)] = rec
    for rec in out.values():   # merged assets end as their target did
        if rec["status"] == "merged":
            target = out.get((rec["kind"], name_key(rec.get("same_as") or "")))
            if target is not None:
                rec.update({k: v for k, v in target.items() if k not in ("name", "kind")},
                           same_as=target["name"])
            else:
                rec.update(status="unplanned", reason=f"merged into {rec.get('same_as')!r}, "
                                                      f"which the plan doesn't list")
    return out


def safe_name(name: str) -> str:
    """A file stem the headset accepts (letters, digits, '_' and '-')."""
    return re.sub(r"[^A-Za-z0-9_-]+", "_", name).strip("_") or "asset"


def provided_names(found: dict[tuple[str, str], dict]) -> dict[tuple[str, str], dict]:
    """The ``provided`` map for ``rewrite_lab.asset_decisions``: (kind, name key) ->
    ``{"prefab" or "texture": the name it ships as, "route"}``. A model ships under the
    lab's own name when the headset accepts it as a file name and nothing else is
    called that; else a cleaned, numbered one (the lab is rewritten to match)."""
    bundle = _bundle()
    taken = {"model": {p.lower() for p in bundle.PRIMITIVES} | set(bundle.BUILTIN_PREFABS),
             "texture": set()}
    out = {}
    for (kind, key), rec in sorted(found.items(), key=lambda kv: kv[1]["name"]):
        if rec["status"] not in PROVIDED + REVIEW_SHIPPED or rec.get("same_as"):
            continue
        base = name = safe_name(rec["name"])
        n = 2
        while name.lower() in taken[kind]:
            name, n = f"{base}_{n}", n + 1
        taken[kind].add(name.lower())
        out[(kind, key)] = {"prefab" if kind == "model" else "texture": name, "route": rec["route"]}
    for (kind, key), rec in found.items():   # merged ones ship as their target
        if rec.get("same_as") and rec["status"] in PROVIDED + REVIEW_SHIPPED:
            target = out.get((kind, name_key(rec["same_as"])))
            if target is not None:
                out[(kind, key)] = target
    return out


# ── The bundle ────────────────────────────────────────────────────────


def _library_file(store, name: str, kind: str):
    """(entry, its file) for a library entry of this kind with this name or alias."""
    if store is None:
        return None, None
    k = name_key(name)
    for e in store.entries():
        if e.kind == kind and not e.builtin and k in {name_key(n) for n in e.names()}:
            path = store.path_of(e.asset_id, kind)
            return e, (Path(path) if path and Path(path).is_file() else None)
    for e in store.entries():   # a built-in texture (the moon-lab maps) ships too
        if e.kind == kind and kind == "texture" and k in {name_key(n) for n in e.names()}:
            path = store.path_of(e.asset_id, kind)
            return e, (Path(path) if path and Path(path).is_file() else None)
    return None, None


def ship(lab: dict, folder: Path, found: dict[tuple[str, str], dict],
         names: dict[tuple[str, str], dict], store, *, previous: Optional[list[str]] = None,
         base_credits: str = "") -> dict:
    """Copy every model and texture the (rewritten) ``lab`` names into ``folder``'s
    ``Models/`` and ``Textures/`` and write ``CREDITS.txt``. Names the headset can't
    take as file names are cleaned in ``lab`` (in place) first. Returns the record:
    shipped files with their source, and what nothing could provide. ``previous``: the
    files an earlier run of this folder shipped (``Models/...``, ``Textures/...``), the
    only ones removed first; ``base_credits``: the bundle's own credits, kept first."""
    bundle = _bundle()
    files_by_name: dict[tuple[str, str], tuple[Path, Optional[dict]]] = {}
    for (kind, key), d in names.items():
        rec = found[(kind, key)]
        ship_as = d.get("prefab") or d.get("texture")
        files_by_name.setdefault((kind, ship_as.lower()), (rec["file"], rec.get("entry")))

    prefabs, textures = bundle.asset_refs(lab)
    renames: dict[tuple[str, str], str] = {}
    shipped, missing, credits = [], [], []
    models_dir, textures_dir = folder / bundle.MODEL_DIR, folder / bundle.TEXTURE_DIR
    for rel in previous or []:   # never a file this run didn't put there
        parts = Path(rel).parts
        if len(parts) == 2 and parts[0] in (bundle.MODEL_DIR, bundle.TEXTURE_DIR) and ".." not in parts:
            (folder / rel).unlink(missing_ok=True)
    textures_dir.mkdir(parents=True, exist_ok=True)
    taken: dict[str, dict[str, str]] = {"model": {}, "texture": {}}   # stem -> the lab name it ships
    for kind, refs in (("model", prefabs), ("texture", textures)):
        for name in sorted(refs):
            if kind == "model" and not bundle.provided_prefab(name):
                continue
            src = files_by_name.get((kind, name.lower()))
            entry = None
            if src is not None:
                path, entry_dict = src
                entry = library.LibraryEntry(**entry_dict) if entry_dict else None
            else:
                entry, path = _library_file(store, name, kind)
            if path is None:
                missing.append({"kind": kind, "name": name, "objects": [o for _, o in refs[name]]})
                continue
            stem = base = name if bundle.SAFE_NAME.match(name) else safe_name(name)
            n = 2
            while taken[kind].get(stem.lower(), name) != name:   # two names, one file name
                stem, n = f"{base}_{n}", n + 1
            if stem != name:
                renames[(kind, name)] = stem
            sub, ext = (models_dir, ".glb") if kind == "model" else (textures_dir, ".jpg")
            sub.mkdir(parents=True, exist_ok=True)
            dest = sub / f"{stem}{ext}"
            shutil.copyfile(path, dest)
            taken[kind][stem.lower()] = name
            where = f"{sub.name}/{dest.name}"
            shipped.append({"kind": kind, "name": stem, "file": where, "from": _source(path),
                            "asset_id": entry.asset_id if entry else None,
                            "license": entry.provenance.license if entry and entry.provenance else None})
            if entry is not None and entry.provenance is not None:
                credits.append(credits_block(where, entry))
    if renames:
        for module in lab.get("modules") or []:
            for obj in module.get("objects") or []:
                for kind, field in (("model", "prefab"), ("texture", "texture")):
                    if (kind, obj.get(field)) in renames:
                        obj[field] = renames[(kind, obj[field])]
    credits_path = folder / bundle.CREDITS_FILE
    if base_credits.strip():
        credits = [base_credits.rstrip("\n") + "\n"] + credits
    if credits:
        credits_path.write_text("\n".join(credits), encoding="utf-8")
    else:
        credits_path.unlink(missing_ok=True)
    return {"shipped": shipped, "missing": missing,
            "renamed": [{"kind": k, "from": a, "to": b} for (k, a), b in renames.items()],
            "credits": len(credits)}


def _source(path: Path) -> str:
    try:
        return Path(path).resolve().relative_to(PROJECT_ROOT).as_posix()
    except ValueError:
        return str(path)


def bundle_folder(run_dir: Path, lab: dict, bundle_dir: Optional[Path],
                  bundle_name: Optional[str] = None) -> tuple[Path, str, dict]:
    """(the bundle folder, its lab JSON's file name, the lab to rewrite). Without
    ``bundle_dir`` ``<run>/<Name>Lab/`` (made anew by ``prepare_folder``); with one, that
    folder, whose lab JSON (kept the first time in ``<run>/bundle_source/``, with its
    CREDITS.txt) is rewritten. Changes nothing in the bundle. Raises ValueError."""
    bundle = _bundle()
    if bundle_dir is None:
        names = bundle.bundle_names(lab.get("labId") or "", bundle_name)
        return run_dir / names.folder, names.json_file, lab
    folder = Path(bundle_dir)
    if not folder.is_dir():
        raise ValueError(f"--bundle {folder}: no such folder")
    saved = sorted((run_dir / BUNDLE_SOURCE).glob("*.json"))
    if saved:
        source = saved[0]
    else:
        found = sorted(folder.glob("*.json"))
        if len(found) != 1:
            raise ValueError(f"--bundle {folder}: expected exactly one lab .json in it, found {len(found)}")
        (run_dir / BUNDLE_SOURCE).mkdir(parents=True, exist_ok=True)
        source = run_dir / BUNDLE_SOURCE / found[0].name
        if (folder / bundle.CREDITS_FILE).is_file():   # the bundle's own credits, kept
            shutil.copyfile(folder / bundle.CREDITS_FILE, run_dir / BUNDLE_SOURCE / bundle.CREDITS_FILE)
        shutil.copyfile(found[0], source)
    their = json.loads(source.read_text(encoding="utf-8"))
    if their.get("labId") != lab.get("labId"):
        raise ValueError(f"--bundle {folder}: its lab is {their.get('labId')!r}, but the plan is for "
                         f"{lab.get('labId')!r}")
    return folder, source.name, their


def drop_missing_audio(lab: dict, folder: Path) -> list[str]:
    """Remove each clip's ``audioClip`` with no ``Audios/<name>.wav`` in the bundle, as
    narration does for a clip it can't narrate (NARRATION.md), so the headset never asks
    for a missing file. Only for a bundle without narration (no ``--bundle``). Returns
    the names removed."""
    bundle = _bundle()
    have = {f.stem for f in (folder / bundle.AUDIO_DIR).glob("*.wav")}
    dropped = []
    for module in lab.get("modules") or []:
        for clip in (module.get("clips") or []) if isinstance(module, dict) else []:
            name = clip.get("audioClip") if isinstance(clip, dict) else None
            if isinstance(name, str) and name and name not in have:
                dropped.append(name)
                del clip["audioClip"]
    return dropped


def prepare_folder(run_dir: Path, folder: Path, manifest: dict, *, fresh: bool) -> tuple[list[str], str]:
    """Ready the bundle folder once the rewrite has passed: (the files an earlier run
    shipped into it, the credits it had of its own). A fresh bundle is made anew; an
    existing one keeps everything but what earlier runs of this folder shipped. Its old
    zip goes first, so a run that stops half way never leaves one that looks current."""
    bundle = _bundle()
    (folder.parent / f"{folder.name}.zip").unlink(missing_ok=True)
    if fresh:
        if folder.exists():
            shutil.rmtree(folder)
        for sub in bundle.SUBDIRS:
            (folder / sub).mkdir(parents=True, exist_ok=True)
        return [], ""
    for sub in bundle.SUBDIRS:
        (folder / sub).mkdir(exist_ok=True)
    earlier = ((manifest.get("run") or {}).get("bundle") or {}).get("shipped") or []
    own = run_dir / BUNDLE_SOURCE / bundle.CREDITS_FILE
    return ([s["file"] for s in earlier if isinstance(s, dict) and s.get("file")],
            own.read_text(encoding="utf-8") if own.is_file() else "")


def finish(run_dir: Path, manifest: dict, lab: dict, lab_path: Path, *, store, names: dict,
           identity: dict, bundle_dir: Optional[Path] = None, bundle_name: Optional[str] = None,
           model: str, panel: str = "auto", call_fn=None) -> dict:
    """Rewrite, ship, zip and validate. Returns the run record's ``assets``,
    ``bundle``, ``rewrite`` and ``status`` parts."""
    bundle = _bundle()
    found = outcomes(run_dir, manifest)
    ship_names = provided_names(found)
    folder, json_name, source_lab = bundle_folder(run_dir, lab, bundle_dir, bundle_name)
    staged = run_dir / STAGED / json_name   # checked here first: a failed rewrite leaves the bundle as it was
    out_json = folder / json_name
    code, results = rewrite_lab.rewrite_run(
        run_dir, "provisioning_manifest.json", manifest, source_lab, lab_path, names, identity,
        model=model, panel=panel, call_fn=call_fn, provided=ship_names, out_path=staged,
        reuse_texts=True)
    text_error = (results.get("text") or {}).get("error")
    record: dict = {"rewrite": {"exit": code, "results": rewrite_lab.RESULTS,
                                "status": results.get("status"), "text_error": text_error,
                                "text_cost_usd": ((results.get("llm") or {}).get("cost") or {}).get("total_usd")}}
    if code == 2 or results.get("status") != "rewritten" or not staged.is_file():
        record["status"], record["reason"] = (
            ("failed", "the panel text needs a model or key it can't use") if code == 2 else
            ("invalid", "the rewritten lab failed its checks (rewrite_results.json)"))
        record["assets"] = _asset_list(found, ship_names, None)
        return record
    new = json.loads(staged.read_text(encoding="utf-8"))
    colors = bundle.normalize_colors(new)
    previous, base_credits = prepare_folder(run_dir, folder, manifest, fresh=bundle_dir is None)
    shipped = ship(new, folder, found, ship_names, store, previous=previous, base_credits=base_credits)
    audio_removed = drop_missing_audio(new, folder) if bundle_dir is None else []
    library.write_json_atomic(out_json, new)
    zip_path = bundle.zip_bundle(folder)
    # Every error but a missing file; then the missing files must be exactly the
    # placeholders (what --complete would refuse, and the headset shows as a gray cube).
    report = bundle.validate_bundle(zip_path)
    expected = {(m["kind"], m["name"].lower()) for m in shipped["missing"]}
    unexpected = [line for line, ref in zip(report.missing, report.missing_refs)
                  if (ref["kind"], ref["name"].lower()) not in expected]
    record["bundle"] = {
        "folder": _source(folder), "zip": _source(zip_path), "lab_json": json_name,
        "added_to_existing": bundle_dir is not None, "colors_converted": colors,
        "audio_removed": audio_removed,
        **shipped,
        "validation": {"ok": report.ok, "complete": report.complete, "errors": report.errors,
                       "warnings": report.warnings, "missing": report.missing,
                       "missing_unexpected": unexpected},
    }
    record["assets"] = _asset_list(found, ship_names, shipped)
    statuses = Counter(a["status"] for a in record["assets"])
    if not report.ok or unexpected:
        record["status"] = "invalid"
        record["reason"] = "the bundle failed validation" if not report.ok else \
            "the bundle lacks files the run thought it shipped"
    elif any(statuses[s] for s in RETRY) or text_error:
        record["status"] = "incomplete"
        if text_error:
            record["reason"] = "the panel text call failed: panels show their names (resume to retry)"
    elif any(statuses[s] for s in PLACEHOLDER + REVIEW_SHIPPED) or shipped["missing"]:
        record["status"] = "needs_review"
    else:
        record["status"] = "complete"
    record["counts"] = dict(sorted(statuses.items()))
    return record


def _asset_list(found: dict, ship_names: dict, shipped: Optional[dict]) -> list[dict]:
    files = {(s["kind"], s["name"].lower()): s["file"] for s in (shipped or {}).get("shipped", [])}
    out = []
    for (kind, key), rec in found.items():
        item = {k: v for k, v in rec.items() if k not in ("file", "entry")}
        if rec.get("file"):
            item["source_file"] = _source(rec["file"])
        d = ship_names.get((kind, key))
        if d:
            item["ships_as"] = d.get("prefab") or d.get("texture")
            item["bundle_file"] = files.get((kind, item["ships_as"].lower()))
        out.append(item)
    return out
