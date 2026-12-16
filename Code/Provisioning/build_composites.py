"""
Assemble the models a provisioning plan routed to ``composite``, and the ones search
found no match for (#112; spec: PROVISIONING.md, "Composite"). The full run
(``provision_lab.py`` without ``--dry-run``, #113) runs this step with ``--from-search``;
this CLI runs it alone on a run folder, like ``build_assets.py`` and ``search_assets.py``.

    python "Code/Provisioning/build_composites.py" "Artifacts/Data/Provisioning/testing/<run>"
        [--only NAME ...] [--from-search] [--model KEY] [--review-model KEY]
        [--redo] [--rebuild NAME ...] [--no-review] [--save] [--library PATH]

Per asset:
1. **Plan**: one LLM call returns a part plan (``composite.CompositePlan``), checked as
   a whole (one reask for all problems).
2. **Build**: code turns the plan into ``model.glb`` and front, side, top and 3/4
   pictures (``composite.build``).
3. **Review**: a vision call judges the four pictures against the description and
   every must-be-right fact (``composite.CompositeReview``).
4. **Repair**, once: when the review fails (or the plan could not be built), the plan
   model gets its plan, the complaints and the pictures, and returns a corrected plan,
   which is built and reviewed again.
5. **Status**: ``built`` (the review passed), ``needs_review`` (it didn't, or the model
   wasn't reviewed; the files are kept for a person to decide) or ``failed`` (no plan,
   or nothing could be built), each with its reason.

Output, in the run folder:
- ``composite/<asset>/``: ``plan.json`` (the plan of the model in the folder, **editable
  by a reviewer**), ``plan_v1.json``, ``plan_v2.json`` ... (every plan tried),
  ``review_v<n>.json``, ``model.glb``, ``front.png``, ``side.png``, ``top.png``,
  ``thumbnail.png``, and ``v<n>/`` with the files of an earlier version that was built.
  The folder is built aside and swapped in whole, so a failure never leaves half of it.
- ``composite_results.json``, rewritten after every asset: status and reason, every
  call's record (tokens, cost, served models), each version's review, the triangle
  count, the bounds and the library entry.

A rerun skips assets already decided (``--redo`` plans them again). ``--rebuild NAME``
builds the edited ``plan.json`` again with no plan call, and reviews it unless
``--no-review``; it works on the named assets only. ``--save`` stores ``built`` assets
in the library (``build_assets.save``: the lab's names become aliases), including ones
an earlier run built; a ``needs_review`` asset is stored only when ``--only`` names it,
and an earlier run built it (never one built in this same run, which nobody has seen):
that records that a person accepted it.

Exit codes: 0 every asset built (or accepted by a person and saved); 1 some need review, failed or couldn't be saved; 2 bad
input or environment.
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from pydantic import ValidationError

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import build_assets  # noqa: E402
import composite  # noqa: E402
import library  # noqa: E402
import llm  # noqa: E402

RESULTS = "composite_results.json"
SEARCH_RESULTS = "search_results.json"
FOLDER = "composite"
PLAN_MODEL = "claude-sonnet-5.5"    # plans and repairs
REVIEW_MODEL = "claude-haiku-5.5"   # reviews the pictures
STATUSES = ("built", "needs_review", "failed")
# What one built version consists of (moved to v<n>/ when a later version is built).
BUILT_FILES = (library.ROLE_FILES["model"], library.ROLE_FILES["thumbnail"], *composite.VIEW_FILES.values())


def _write_json(path: Path, data) -> None:
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def _plan_json(plan: composite.CompositePlan) -> dict:
    return plan.model_dump(exclude_none=True)


def _problems(exc: Exception) -> str:
    """A validation error as the plain list of problems the validator wrote."""
    if isinstance(exc, ValidationError):
        return "; ".join(str(e.get("msg", "")).removeprefix("Value error, ") if e.get("type") == "value_error"
                         else f"{'.'.join(map(str, e.get('loc', ())))}: {e.get('msg', '')}"
                         for e in exc.errors())
    return f"{type(exc).__name__}: {exc}"


class Work:
    """One asset being built in a staging folder: the versions tried, the calls made and
    the folder's files, kept consistent (``plan.json`` is always the plan of the model in
    the folder, or the latest plan when nothing has been built)."""

    def __init__(self, asset: dict, folder: Path, rec: dict, lab: Optional[dict]):
        self.asset, self.folder, self.rec, self.lab = asset, folder, rec, lab
        self.plan: Optional[composite.CompositePlan] = None    # of the model in the folder
        self.built: Optional[dict] = None                      # that model's facts and files
        # A model an earlier run built is in the folder (a rebuild starts from a copy).
        self.has_model = (folder / BUILT_FILES[0]).exists()

    def try_build(self, plan: composite.CompositePlan, origin: str) -> Optional[dict]:
        """Record ``plan`` as the next version and build it. Returns the build's facts,
        or None when it can't be built (the version keeps the reason, and the earlier
        model stays in the folder)."""
        rec = self.rec
        number = len(rec["versions"]) + 1
        version = {"version": number, "origin": origin, "plan_hash": composite.plan_hash(plan), "built": False}
        rec["versions"].append(version)
        _write_json(self.folder / f"plan_v{number}.json", _plan_json(plan))
        staging = self.folder / ".build"
        shutil.rmtree(staging, ignore_errors=True)
        try:
            built = composite.build(plan, staging)
        except composite.BuildError as exc:
            version["build_error"] = str(exc)
        except Exception as exc:   # a builder bug fails this version, not the run
            version["build_error"] = f"{type(exc).__name__}: {exc}"
        if "build_error" in version:
            shutil.rmtree(staging, ignore_errors=True)
            if not self.has_model:   # nothing built yet: the latest plan is the one to edit
                _write_json(self.folder / "plan.json", _plan_json(plan))
            return None
        if self.has_model:   # the earlier model moves aside
            old = self.folder / f"v{rec['current_version'] or 0}"
            old.mkdir(exist_ok=True)
            for name in BUILT_FILES:
                if (self.folder / name).exists():
                    (self.folder / name).rename(old / name)
        for name in BUILT_FILES:
            (staging / name).rename(self.folder / name)
        staging.rmdir()
        _write_json(self.folder / "plan.json", _plan_json(plan))
        built["files"] = {role: self.folder / path.name for role, path in built["files"].items()}
        version.update(built=True, triangles=built["triangles"], bounds=built["bounds"],
                       detail=built["detail"], nodes=built["nodes"], notes=built["notes"])
        rec["current_version"] = number
        self.plan, self.built, self.has_model = plan, built, True
        return built

    def review(self, review_llm: llm.TrackedLLM) -> Optional[dict]:
        """The vision review of the model in the folder: its record, or None when the
        call failed."""
        facts = composite.facts_of(self.asset)
        with composite.review_scope(len(facts)):
            result, call = review_llm.call(composite.CompositeReview,
                                           composite.build_review_prompt(self.asset, self.plan, self.built))
        number = self.rec["current_version"]
        self.rec["calls"].append({"step": "review", "version": number, **call})
        if result is None:
            return None
        record = composite.review_record(result, facts)
        self.rec["versions"][number - 1]["review"] = record
        _write_json(self.folder / f"review_v{number}.json", record)
        return record

    def plan_call(self, plan_llm: llm.TrackedLLM, step: str, prompt) -> Optional[composite.CompositePlan]:
        plan, call = plan_llm.call(composite.CompositePlan, prompt)
        self.rec["calls"].append({"step": step, "version": len(self.rec["versions"]) + 1, **call})
        return plan

    def finish(self, status: str, reason: str = "") -> dict:
        """Set the record's outcome and the facts of the model in the folder."""
        rec = self.rec
        rec["status"] = status
        rec.pop("reason", None)
        if reason:
            rec["reason"] = reason
        for key in ("triangles", "bounds", "detail", "nodes", "notes", "review", "entry", "files"):
            rec.pop(key, None)
        if self.built is not None:
            current = rec["versions"][rec["current_version"] - 1]
            rec.update({k: current[k] for k in ("triangles", "bounds", "detail", "nodes", "notes")})
            review = current.get("review")
            if review:
                rec["review"] = review
            rec["entry"] = composite.library_entry(self.asset, self.plan, self.built,
                                                   review["passes"] if review else None)
            rec["files"] = {role: path.name for role, path in self.built["files"].items()}
            rec["files"]["plan"] = "plan.json"
        elif (self.folder / "plan.json").exists():
            rec["files"] = {"plan": "plan.json"}
        rec["repaired"] = any(v["origin"] == "repair" and v["built"] for v in rec["versions"])
        rec["cost_usd"] = _costs(rec["calls"])
        return rec


def _costs(calls: list[dict]) -> dict:
    out = {step: round(sum(c.get("cost_usd") or 0 for c in calls if c["step"] == step), 6)
           for step in ("plan", "review", "repair")}
    out["total"] = round(sum(out.values()), 6)
    return out


def _judge(work: Work, review_llm: Optional[llm.TrackedLLM]) -> tuple[Optional[dict], Optional[str]]:
    """(review, why there is none): review the model in the folder, if reviews are on."""
    if review_llm is None:
        return None, "not reviewed (--no-review); a person decides"
    review = work.review(review_llm)
    if review is None:
        return None, "the review call failed (" + work.rec["calls"][-1].get("error", "no reply") \
            + "); the model is kept for a person to decide"
    return review, None


def compose(work: Work, plan_llm: llm.TrackedLLM, review_llm: Optional[llm.TrackedLLM]) -> dict:
    """Plan, build, review and repair once. Returns the record with its status."""
    asset, rec = work.asset, work.rec
    plan = work.plan_call(plan_llm, "plan", composite.build_plan_prompt(asset, work.lab))
    if plan is None:
        return work.finish("failed", "the plan call failed: " + rec["calls"][-1].get("error", "no plan"))
    built = work.try_build(plan, "plan")
    review = None
    if built is not None:
        review, unreviewed = _judge(work, review_llm)
        if review is None:
            return work.finish("needs_review", unreviewed)
        if review["passes"]:
            return work.finish("built")
        problem = "the review found problems: " + "; ".join(review["problems"])
    else:
        problem = "the plan could not be built: " + rec["versions"][-1]["build_error"]

    repaired = work.plan_call(plan_llm, "repair", composite.build_repair_prompt(
        asset, plan, review=review, build_error=None if built else rec["versions"][-1]["build_error"],
        built=built, lab=work.lab))
    if repaired is None:
        why = "the repair call failed: " + rec["calls"][-1].get("error", "no plan")
        return work.finish("needs_review" if built else "failed", f"{problem}; {why}")
    rebuilt = work.try_build(repaired, "repair")
    if rebuilt is None:
        why = "the repaired plan could not be built: " + rec["versions"][-1]["build_error"]
        return work.finish("needs_review" if built else "failed",
                           f"{problem}; {why}" + ("; the first plan's model is kept" if built else ""))
    review, unreviewed = _judge(work, review_llm)
    if review is None:
        return work.finish("needs_review", unreviewed)
    if review["passes"]:
        return work.finish("built")
    return work.finish("needs_review", "still failing after the repair: " + "; ".join(review["problems"]))


def rebuild(work: Work, plan: composite.CompositePlan, review_llm: Optional[llm.TrackedLLM]) -> Optional[dict]:
    """Build a reviewer's edited plan (no plan call) and review it. None when it can't
    be built (the reason is in the record's last version)."""
    if work.try_build(plan, "edit") is None:
        return None
    review, unreviewed = _judge(work, review_llm)
    if review is None:
        return work.finish("needs_review", unreviewed)
    if review["passes"]:
        return work.finish("built")
    return work.finish("needs_review", "the review found problems: " + "; ".join(review["problems"]))


def _new_record(asset: dict) -> dict:
    return {"name": asset["name"], "kind": asset["kind"], "merged_names": asset["merged_names"],
            "source": asset["_source"], "status": "failed", "versions": [], "calls": [],
            "current_version": None}


def _load_lab(manifest: dict, run_dir: Path) -> Optional[dict]:
    """The lab the plan was made for, for the prompts' LAB block (None if it has moved)."""
    source = (manifest.get("source") or {}).get("input")
    if not source:
        return None
    for path in (Path(source), HERE.parent.parent / source, run_dir / source):
        try:
            lab = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(lab, dict) and "modules" in lab:
            return lab
    return None


def _line(rec: dict) -> str:
    name = rec["name"][:32]
    cost = (rec.get("cost_usd") or {}).get("total")
    tail = f", ${cost:.4f}" if cost else ""
    if rec.get("saved"):
        tail += f" -> library {rec['saved']['asset_id']}"
    if rec.get("save_error"):
        tail += f" (not saved: {rec['save_error']})"
    for key, what in (("redo_error", "planning it again failed"), ("rebuild_error", "the rebuild failed")):
        if rec.get(key):
            tail += f" ({what}: {rec[key]}; the earlier result is kept)"
    if rec["status"] == "built":
        return (f"  built   {name:32} {len(rec['nodes'])} part(s), {rec['triangles']} triangles"
                + (", after a repair" if rec.get("repaired") else "") + tail)
    label = {"needs_review": "REVIEW", "failed": "FAILED"}[rec["status"]]
    return f"  {label:7} {name:32} {rec.get('reason', '')}{tail}"


def main(argv: Optional[list[str]] = None, *, call_fn: Optional[llm.CallFn] = None) -> int:
    ap = argparse.ArgumentParser(description="Assemble a plan's composite-routed models from part plans.")
    ap.add_argument("run", help="a provision_lab.py run folder, or its provisioning_manifest.json")
    ap.add_argument("--only", nargs="+", metavar="NAME", help="these assets only (lab names)")
    ap.add_argument("--from-search", action="store_true",
                    help=f"also the assets {SEARCH_RESULTS} left with no match")
    ap.add_argument("--model", default=PLAN_MODEL,
                    help=f"benchmark_config.MODELS key that plans and repairs (default {PLAN_MODEL})")
    ap.add_argument("--review-model", default=REVIEW_MODEL,
                    help=f"benchmark_config.MODELS key that reviews the pictures (default {REVIEW_MODEL})")
    ap.add_argument("--redo", action="store_true", help="plan again assets already decided")
    ap.add_argument("--rebuild", nargs="+", metavar="NAME",
                    help="build these assets' edited plan.json again (no plan call); nothing else is done")
    ap.add_argument("--no-review", action="store_true",
                    help="skip the vision review; what is built is left for a person (needs_review)")
    ap.add_argument("--save", action="store_true",
                    help="store built assets in the asset library, with the lab's names as aliases; with "
                         "--only, also the named needs_review assets an earlier run built "
                         "(accepted by a person)")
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
    results_path = run_dir / RESULTS
    previous: dict[str, dict] = {}
    if results_path.is_file():
        try:
            previous = {library.name_key(a["name"]): a
                        for a in json.loads(results_path.read_text(encoding="utf-8")).get("assets", [])}
        except (OSError, ValueError, AttributeError, KeyError) as exc:
            return fail(f"cannot read {results_path}: {exc}")

    # Who is built: the composite route, search's no_match (--from-search), and whatever an
    # earlier run here already took on. Folder names are fixed over every model the plan
    # could send here, so an asset's folder never depends on the flags of one run.
    routed = build_assets.targets(manifest, route=lambda r: r == "composite")
    searched = [a for a in build_assets.targets(manifest, route=lambda r: r == "search") if a["kind"] == "model"]
    no_match: set[str] = set()
    if args.from_search:
        try:
            found = json.loads((run_dir / SEARCH_RESULTS).read_text(encoding="utf-8"))
            no_match = {library.name_key(a["name"]) for a in found.get("assets", [])
                        if a.get("status") == "no_match" and (a.get("kind") or "model") == "model"}
        except (OSError, ValueError, AttributeError, KeyError) as exc:
            return fail(f"--from-search needs {run_dir / SEARCH_RESULTS} (run search_assets.py first): {exc}")
    folders, used = {}, set()
    for a in routed + searched:
        folder = base = build_assets._folder_name(a["name"])
        n = 2
        while folder.lower() in used:
            folder, n = f"{base}_{n}", n + 1
        used.add(folder.lower())
        folders[a["name"]] = folder
    todo = [{**a, "_source": "composite_route"} for a in routed] + \
           [{**a, "_source": "search_no_match"} for a in searched
            if library.name_key(a["name"]) in no_match or library.name_key(a["name"]) in previous]
    by_key = {library.name_key(a["name"]): a for a in todo}
    for flag, names in (("--only", args.only), ("--rebuild", args.rebuild)):
        unknown = sorted({library.name_key(n) for n in names or []} - set(by_key))
        if unknown:
            return fail(f"{flag}: not a composite asset of this plan: {', '.join(unknown)}"
                        + ("" if args.from_search else " (for an asset search found no match for, add --from-search)"))
    only = {library.name_key(n) for n in args.only or []}
    rebuilds = {library.name_key(n) for n in args.rebuild or []}
    if only:
        todo = [a for a in todo if library.name_key(a["name"]) in only]
    if rebuilds:
        todo = [a for a in todo if library.name_key(a["name"]) in rebuilds]
        for a in todo:
            if not (run_dir / FOLDER / folders[a["name"]] / "plan.json").is_file():
                return fail(f"--rebuild: {a['name']} has no plan.json to rebuild (build it first)")

    def decided(a: dict) -> bool:
        return previous.get(library.name_key(a["name"]), {}).get("status") in ("built", "needs_review")

    to_plan = [] if rebuilds else [a for a in todo if args.redo or not decided(a)]
    store = None
    if args.save:
        try:
            store = library.open_store(args.library)
        except (library.LibraryError, OSError) as exc:
            return fail(f"--save needs an asset library: {exc}")
    plan_llm = review_llm = None
    wanted = ([args.model] if to_plan else []) + \
             ([args.review_model] if (to_plan or rebuilds) and not args.no_review else [])
    if call_fn is None:
        for key in dict.fromkeys(wanted):
            try:
                llm.check_environment(key)
            except KeyError as exc:
                return fail(exc.args[0])
            except SystemExit as exc:
                return fail(f"environment check failed ({exc.code})")
    if to_plan:
        plan_llm = llm.TrackedLLM(args.model, call_fn=call_fn)
    if (to_plan or rebuilds) and not args.no_review:
        review_llm = llm.TrackedLLM(args.review_model, call_fn=call_fn)
    lab = _load_lab(manifest, run_dir) if to_plan else None

    results = dict(previous)

    def write():
        recs = list(results.values())
        reviewed = [r for r in recs if any(v.get("review") for v in r.get("versions", []))]
        first = [r for r in reviewed if next(v["review"] for v in r["versions"] if v.get("review"))["passes"]]
        costs = [r.get("cost_usd") or {} for r in recs]
        record = {
            "tool": "build_composites", "manifest": manifest_path.name,
            "updated": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "builder_version": composite.VERSION,
            "plan_model": args.model, "review_model": None if args.no_review else args.review_model,
            "llm": {"plan": plan_llm.summary() if plan_llm is not None else None,
                    "review": review_llm.summary() if review_llm is not None else None},
            "library_after": store.identity() if store is not None else None,
            "counts": {s: sum(r["status"] == s for r in recs) for s in STATUSES},
            # The numbers #112 reports: how often the review passed, and what it cost.
            "summary": {
                "reviewed": len(reviewed), "passed_first_try": len(first),
                "passed_after_repair": sum(r["status"] == "built" and r.get("repaired", False) for r in reviewed),
                "cost_usd": {k: round(sum(c.get(k, 0) for c in costs), 6)
                             for k in ("plan", "review", "repair", "total")},
            },
            "assets": [{k: v for k, v in r.items() if not k.startswith("_")} for r in recs],
        }
        library.write_json_atomic(results_path, record)

    print(f"assembling {len(to_plan) + len(rebuilds & set(by_key))} of {len(todo)} composite asset(s)"
          + (f" ({sum(a['_source'] == 'search_no_match' for a in todo)} from search)" if no_match else "")
          + "...")
    problems = 0

    def process(asset: dict, key: str, final: Path, earlier: Optional[dict]) -> dict:
        """Plan or rebuild one asset in a staging folder and swap it in. When nothing new
        could be made, the earlier result and its files stay, with the error noted."""
        staged = final.parent / f".{final.name}.new"
        shutil.rmtree(staged, ignore_errors=True)
        final.parent.mkdir(parents=True, exist_ok=True)
        error_key = "rebuild_error" if key in rebuilds else "redo_error"
        try:
            if key in rebuilds:
                plan = composite.CompositePlan.model_validate_json(
                    (final / "plan.json").read_text(encoding="utf-8"))
                shutil.copytree(final, staged)   # the history comes along
                rec = {**_new_record(asset), **{k: json.loads(json.dumps(earlier[k])) for k in
                                                ("versions", "calls", "current_version") if earlier and k in earlier}}
                work = Work(asset, staged, rec, lab)
                rec = rebuild(work, plan, review_llm)
                if rec is None:   # the edited plan.json is left in place, to be fixed
                    raise composite.BuildError(work.rec["versions"][-1]["build_error"])
            else:
                staged.mkdir()
                rec = compose(Work(asset, staged, _new_record(asset), lab), plan_llm, review_llm)
                if not rec["versions"] and earlier and earlier.get("files"):
                    raise composite.BuildError(rec["reason"])   # no new plan at all
            if any(staged.iterdir()):
                build_assets.swap_in(staged, final)
            else:   # nothing to keep (the plan call failed)
                staged.rmdir()
                shutil.rmtree(final, ignore_errors=True)
        except Exception as exc:   # anything wrong fails this asset, not the run
            shutil.rmtree(staged, ignore_errors=True)
            message = str(exc) if isinstance(exc, composite.BuildError) else _problems(exc)
            if earlier:
                return {**earlier, error_key: message}
            return {**_new_record(asset), "reason": message}
        if "files" in rec:
            rec["files"] = {role: f"{FOLDER}/{final.name}/{name}" for role, name in rec["files"].items()}
        return rec

    for asset in todo:
        key = library.name_key(asset["name"])
        earlier = previous.get(key)
        fresh = key in rebuilds or asset in to_plan   # built in this run: nobody has seen it
        if fresh:
            earlier = {k: v for k, v in (earlier or {}).items() if k not in ("redo_error", "rebuild_error")}
            rec = process(asset, key, run_dir / FOLDER / folders[asset["name"]], earlier or None)
            problems += bool(rec.get("redo_error") or rec.get("rebuild_error"))
        elif store is not None and earlier and "saved" not in earlier and earlier.get("entry"):
            rec = dict(earlier)   # built by an earlier run, not saved yet
        else:
            continue
        accepted = rec["status"] == "needs_review" and key in only and rec.get("entry") and not fresh
        if store is not None and rec.get("entry") and (rec["status"] == "built" or accepted):
            rec.pop("save_error", None)   # an earlier failed save; set again if this one fails
            files = {role: run_dir / rec["files"][role] for role in ("model", "thumbnail")}
            if all(p.is_file() for p in files.values()):
                if accepted:
                    rec["entry"] = {**rec["entry"], "review": "reviewed"}
                    rec["accepted"] = True
                rec["_files"] = files
                build_assets.save(store, rec)
            else:
                rec["save_error"] = "its files are missing; build it again with --redo"
        results[key] = rec
        write()
        print(_line(rec))
    write()

    done = [results[k] for k in (library.name_key(a["name"]) for a in todo) if k in results]
    c = {s: sum(r["status"] == s for r in done) for s in STATUSES}
    repaired = sum(r["status"] == "built" and r.get("repaired", False) for r in done)
    cost = sum((r.get("cost_usd") or {}).get("total", 0) for r in done)
    accepted = sum(r["status"] == "needs_review" and bool(r.get("accepted")) and bool(r.get("saved"))
                   for r in done)   # a person accepted them and they are stored: done
    print(f"{c['built']} built" + (f" ({repaired} after a repair)" if repaired else "")
          + f", {c['needs_review']} for review" + (f" ({accepted} accepted and saved)" if accepted else "")
          + f", {c['failed']} failed"
          + (f", {len(todo) - len(done)} not built yet" if len(done) < len(todo) else "")
          + (f"; cost ${cost:.4f}" if cost else "") + f"; results: {results_path}")
    for run_llm in (plan_llm, review_llm):
        summary = run_llm.summary() if run_llm is not None else None
        if summary and summary.get("served_models"):
            llm._benchmark().warn_served_model(run_llm.model_config.model_id, summary["served_models"])
    saved_all = not any(r.get("save_error") for r in done)
    return 0 if c["built"] + accepted == len(todo) and not problems and saved_all else 1


if __name__ == "__main__":
    sys.exit(main())
