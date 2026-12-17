"""
Offline smoke test for provisioning: no API keys, no network, no paid calls.

    python "Code/Provisioning/smoke_test.py"

Part 1 (the committed seed list, #107): it parses, every download is https and
pinned, ids and names are unique, built-ins match the moon-lab sets in
``lab_metrics`` and ``Code/Hierarchical/registry.py``, and its licenses are allowed.

Part 2 (the asset library, #107), against a local mock download server and a
throwaway library (never the real one):
- seeding: built-ins, pinning, a transient 503 retried, a 404 not retried, a
  non-JPEG rejected and never pinned, disallowed and uncredited licenses refused,
  a cut-off download retried and then failed alone, an unexpected error failing only
  its entry, a killed run keeping the pins it got, an unpinned file never
  downloaded, an entry retried after another run wrote meanwhile, a pin that can't
  be saved reported, and a built-in whose download fails keeping an intact file and
  dropping a damaged one
- network failures: proxy refusals, unknown hosts and bad certificates fail at once;
  temporary failures are retried; no benchmark or instructor import
- reruns download nothing; a damaged local file is re-downloaded; a changed
  source file is refused; ``--pin`` never overwrites an existing pin
- two libraries seeded from one list share a content hash, not a library id
- lookups by name and alias ignore case; alias clashes are refused
- a write is refused when another process wrote in between, and nothing is lost;
  two simultaneous writers never both succeed; a held lock makes a writer give up;
  a run that dies holding the lock doesn't block the next
- ``put`` refuses an entry without a license or size and leaves the library as it was
- the validator catches missing, altered and wrong-format files, duplicate names,
  blank aliases and unlisted files; sizes must be real sizes; files of two roles
  can't collide; library.json is 0644
- credit lines, the GLB check, library path resolution and the CLI exit codes

Parts 3 and 4: the audit, describe and route, the reuse judge and the CLI, with a fake
LLM. Part 5: the same CLI on the real client (create_instructor_client, guarded_create,
the tracker) against a local mock Anthropic server: per-step calls, tokens, cost and
served models. Part 6: the molecule builder (#111) against a mock PubChem server
(3D records, idealized VSEPR geometry, lone pairs, formula lookup, failures), the
builder route in describe and route, and ``build_assets.py`` (build, save, alias).

Part 7: search (#110) against mock Poly Haven, GitHub, NASA, ambientCG, Poly Pizza and
Smithsonian servers with a fake
vision ranker: collecting, the license / format / budget filters, the text pass, the
ranking checks, auto-pick, glTF to GLB, texture resizing, a Git LFS pointer, no match,
text-only ranking, a reviewer's choice, resume, a model over budget, and --save.

Part 8: the composite builder (#112) with a fake plan and review LLM: the plan's checks
(every problem in one error), every shape and relation, connectors, blend groups, cuts,
the triangle budget, byte-identical output, one named GLB node per part, the review's
checks, and ``build_composites.py`` (review pass, repair, needs_review, a plan that
can't be built, rerun, --redo, --rebuild from an edited plan, --from-search, --save with
versioning, exit codes), then the real client against a mock Anthropic server.

Part 9: the structure builders (#114) against a mock Protein Data Bank and COD: an id
checked against its entry's names, a mistaken id searched by name, the biological
assembly, cartoon / surface / ball and stick / secondary-structure colors, nodes per
chain, base and ligand element, estimated helices, the cartoon-to-surface fallback; the
idealized DNA (base pairs and sequence from the input, right-handed, ladder, single
strand) through ``build_assets.py --save``; crystals (the entry choice, 27 ions in
halite, ionic radii, a block, space filling, a metal, diamond's bonds, a formula
fallback); byte-identical output throughout.

Part 11: simple shapes and UI mapping (#109): the shape names equal the headset
contract's (``bundle.PRIMITIVES``), the thin ring (model convention, a ``tint`` material,
closed, byte-identical) and its seed entry, seeding that builds and rebuilds it, the
shape and implied-behaviour fields in describe and route, the gap in ``review_items``,
and ``rewrite_lab.py`` with a fake text writer (headset shapes and the ring by name,
library and alias hits, a textured shape, the panel keeping its name, scale, color and
components, text children, clip text moved, a panel lying flat, --no-llm, a failed call,
exit codes), then every wave-2 lab with a rule-made plan.

Part 12: normalizing models (#113): instanced meshes counting twice, a model within the
budget (texture resized to 2048 px and stored as JPEG, material name kept, unit cube, a
valid GLB, byte-identical), over the budget without simplifying, and with pymeshlab a
textured model and a vertex-colored, instanced one simplified within the budget, keeping
texture coordinates, material, colors and instancing. Part 7 also covers search's
simplify step: a model left over the budget simplified on a rerun, the vision check that
accepts or refuses it, and a reviewer's --choose.

Part 13: the full run (#113), offline: one ``provision_lab.py`` command plans (fake
LLM), builds (dna), searches (a fake source and ranker), assembles (a fake part plan
and review, also what search found no match for), rewrites (shape, panel, provided
models, 0-1 colors) and bundles (Models/, Textures/, CREDITS.txt, the zip, validated;
placeholders the only missing files); exit 3 for needs review; ``--resume`` redoes
nothing decided (no call, builds kept) and builds what failed; ``--bundle`` adds to a
narration bundle keeping its clip names and audio; ``--save``; bad input.

Requires the project venv (pydantic, Pillow; Part 5 also anthropic and instructor;
Parts 6 and 7 trimesh and matplotlib; Part 8 also manifold3d, scikit-image and shapely;
Part 9 also gemmi; Part 12 pymeshlab, skipped with a note without it).
Exit code 1 on any failure.
"""

from __future__ import annotations

import contextlib
import copy
import http.server
import io
import json
import os
import re
import shutil
import socket
import ssl
import subprocess
import sys
from collections import Counter
import tempfile
import threading
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(ROOT / "Code" / "Benchmark"))

import library as lib  # noqa: E402

FAILURES: list[str] = []


def check(cond: bool, what: str) -> None:
    print(f"  {'ok  ' if cond else 'FAIL'} {what}")
    if not cond:
        FAILURES.append(what)


def jpeg_bytes(w: int = 64, h: int = 32, color=(200, 80, 40)) -> bytes:
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (w, h), color).save(buf, format="JPEG")
    return buf.getvalue()


def png_bytes() -> bytes:
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (8, 8), (0, 0, 255)).save(buf, format="PNG")
    return buf.getvalue()


# ── Mock download server ──────────────────────────────────────────────


class Server:
    def __init__(self):
        self.files: dict[str, bytes] = {}
        self.fail_once: dict[str, int] = {}  # path -> status returned on the first request
        self.cut_off: set[str] = set()  # paths whose reply stops short of its Content-Length
        self.hits: dict[str, int] = {}
        server = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                server.hits[self.path] = server.hits.get(self.path, 0) + 1
                if self.path in server.fail_once:
                    self.send_response(server.fail_once.pop(self.path))
                    self.end_headers()
                    return
                body = server.files.get(self.path)
                if body is None:
                    self.send_response(404)
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header("Content-Type", "image/jpeg")
                promised = len(body) + (1000 if self.path in server.cut_off else 0)
                self.send_header("Content-Length", str(promised))
                self.end_headers()
                self.wfile.write(body)  # then the connection closes (HTTP/1.0)

        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.base = f"http://127.0.0.1:{self.httpd.server_port}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def url(self, path: str) -> str:
        return self.base + path

    def close(self):
        self.httpd.shutdown()


# ── Part 1 ────────────────────────────────────────────────────────────


def part1() -> None:
    print("Part 1: the committed seed list")
    seed = lib.load_seed()
    check(seed.version == 1, "seed list parses (version 1)")
    downloads = [e for e in seed.entries if e.download]
    check(all(e.download.url.startswith("https://") for e in downloads), "every download is https")
    check(all(e.download.sha256 and e.download.bytes for e in downloads),
          f"every download is pinned ({len(downloads)} downloads)")
    names = [lib.name_key(e.name) for e in seed.entries]
    check(len(names) == len(set(names)), "names are unique ignoring case")
    check(all(lib.ASSET_ID.match(e.asset_id) for e in seed.entries), "asset ids are well formed")
    check(all(e.provenance is None or e.provenance.license in lib.ALLOWED_LICENSES
              for e in seed.entries), "every license is allowed")
    check(all(e.download is None or e.provenance is not None for e in seed.entries),
          "every download has provenance")

    from lab_metrics import KNOWN_PREFABS, KNOWN_TEXTURES
    builtin_models = {lib.name_key(e.name) for e in seed.entries if e.builtin and e.kind == "model"}
    builtin_textures = {lib.name_key(e.name) for e in seed.entries if e.builtin and e.kind == "texture"}
    check(builtin_models == KNOWN_PREFABS, "built-in models == lab_metrics.KNOWN_PREFABS")
    check(builtin_textures == KNOWN_TEXTURES, "built-in textures == lab_metrics.KNOWN_TEXTURES")
    sys.path.insert(0, str(ROOT / "Code" / "Narration"))
    import bundle as headset_bundle
    check(headset_bundle.BUILTIN_PREFABS == KNOWN_PREFABS
          and set(headset_bundle.BUILTIN_SPELLING) == set(headset_bundle.BUILTIN_PREFABS)
          and headset_bundle.MAX_MODEL_TRIANGLES == lib.MAX_MODEL_TRIANGLES
          and headset_bundle.MAX_TEXTURE_SIDE == lib.MAX_TEXTURE_SIDE,
          "the bundle validator's built-ins and budgets match the library's (#105)")
    registry_src = (ROOT / "Code" / "Hierarchical" / "registry.py").read_text(encoding="utf-8")
    exact = {e.name for e in seed.entries if e.builtin}
    check(all(f'"{n}"' in registry_src for n in exact - {"demoPrefab"}),
          "built-in names are spelled as in Code/Hierarchical/registry.py")
    demo = next(e for e in seed.entries if e.name == "demoPrefab")
    check(not demo.reusable, "demoPrefab is not reusable")
    check(not any(e.name.endswith("_fictional") for e in seed.entries),
          "no fictional dwarf-planet maps")


# ── Part 2 ────────────────────────────────────────────────────────────


def seed_doc(srv: Server) -> dict:
    prov = {"source_site": "example.org", "page_url": "https://example.org/a", "author": "A. Author",
            "title": "Test map", "license": "CC-BY-4.0"}

    def tex(asset_id, path, **extra):
        e = {"asset_id": asset_id, "kind": "texture", "name": asset_id, "mapping": "equirectangular",
             "description": f"test texture {asset_id}",
             "download": {"url": srv.url(path)},
             "provenance": dict(prov)}
        e.update(extra)
        return e

    no_author = tex("no_author", "/b.jpg")
    no_author["provenance"].pop("author")
    nc = tex("nc_map", "/b.jpg")
    nc["provenance"]["license"] = "CC-BY-NC-4.0"
    return {"version": 1, "entries": [
        {"asset_id": "box_builtin", "kind": "model", "name": "boxPrefab", "builtin": True,
         "description": "a built-in box", "form": "primitive"},
        tex("sky_builtin", "/missing_builtin.jpg", builtin=True),
        tex("map_a", "/a.jpg"),
        tex("cut_off", "/short.jpg"),
        tex("flaky", "/flaky.jpg"),
        tex("missing", "/missing.jpg"),
        tex("not_jpeg", "/png.jpg"),
        nc,
        no_author,
    ]}


def run_seed(store, seed_path, **kw):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        rep = lib.seed_library(store, seed_path, **kw)
    return {r.asset_id: r for r in rep.results}, rep


def part2(tmp: Path) -> None:
    print("Part 2: the asset library")
    import tenacity
    lib.TRANSIENT_WAIT = tenacity.wait_none()  # the shared retry policy, no real back-off
    attempts = lib._policy().ATTEMPTS
    srv = Server()
    try:
        srv.files = {"/a.jpg": jpeg_bytes(), "/b.jpg": jpeg_bytes(color=(5, 6, 7)),
                     "/flaky.jpg": jpeg_bytes(color=(1, 2, 3)), "/png.jpg": png_bytes(),
                     "/short.jpg": jpeg_bytes(color=(7, 7, 7))}
        srv.cut_off = {"/short.jpg"}
        seed_path = tmp / "seed.json"
        lib.write_json_atomic(seed_path, seed_doc(srv))

        # Seeding
        store = lib.LocalFolderStore(tmp / "libA", create=True)
        check(store.identity()["revision"] == 0 and store.entries() == [], "a new library is empty")
        res, rep = run_seed(store, seed_path)
        check(res["map_a"].status == "failed" and "not pinned" in res["map_a"].detail,
              "an unpinned download is refused without --pin")
        check(store.get("map_a") is None and srv.hits.get("/a.jpg", 0) == 0,
              "...before downloading anything, and nothing is added")
        check(res["box_builtin"].status == "added", "a built-in without a file is added")
        srv.fail_once = {"/flaky.jpg": 503}
        res, rep = run_seed(store, seed_path, pin=True)
        check(res["box_builtin"].status == "unchanged", "...and is unchanged on the next run")
        check(res["map_a"].status == "added", "a pinned download is added")
        check(res["flaky"].status == "added" and res["flaky"].retries == 1,
              "a 503 is retried once and then succeeds")
        check(res["missing"].status == "failed" and "404" in res["missing"].detail
              and srv.hits.get("/missing.jpg") == 1, "a 404 fails without retrying")
        check(res["not_jpeg"].status == "failed" and "not JPEG" in res["not_jpeg"].detail,
              "a PNG served as .jpg is refused")
        check(res["nc_map"].status == "failed" and "not allowed" in res["nc_map"].detail,
              "a CC-BY-NC license is refused")
        check(res["no_author"].status == "failed" and "needs credit" in res["no_author"].detail,
              "a CC-BY asset without an author is refused")
        check(res["cut_off"].status == "failed" and "IncompleteRead" in res["cut_off"].detail
              and res["cut_off"].retries == attempts - 1,
              "a cut-off download is retried as transient, then fails only its own entry")
        check(res["flaky"].status == "added", "...and the entries after it still run")
        sky = store.get("sky_builtin")
        check(res["sky_builtin"].status == "partial" and sky is not None and sky.builtin
              and sky.files == [] and sky.pixels is None,
              "a built-in whose download fails is still recorded, without its file")
        check(any(r.asset_id == "sky_builtin" for r in rep.failed), "...and is reported as needing attention")
        if os.name != "nt":
            check((tmp / "libA" / "library.json").stat().st_mode & 0o777 == 0o644,
                  "library.json is readable by everyone (0644)")
        pinned = {e["asset_id"]: e["download"].get("sha256")
                  for e in json.loads(seed_path.read_text(encoding="utf-8"))["entries"] if "download" in e}
        check(bool(pinned["map_a"]) and bool(pinned["flaky"]), "accepted downloads are pinned")
        check(not pinned["not_jpeg"] and not pinned["nc_map"] and not pinned["missing"],
              "refused downloads are never pinned")
        a = store.get("map_a")
        check(a.pixels == [64, 32] and a.file("thumbnail") is not None, "pixels and thumbnail recorded")
        check(a.provenance.license_url == lib.LICENSE_URLS["CC-BY-4.0"]
              and a.provenance.source_url == srv.url("/a.jpg"), "provenance filled in")
        check((tmp / "libA" / "map_a" / "texture.jpg").is_file(), "files land in <library>/<asset_id>/")
        check([p for p in store.validate() if p.level == "error"] == [], "the library validates")

        # Reruns
        hits = srv.hits.get("/a.jpg", 0)
        rev = store.identity()["revision"]
        res, _ = run_seed(store, seed_path)
        check(res["map_a"].status == "unchanged" and srv.hits.get("/a.jpg", 0) == hits,
              "a rerun downloads nothing and changes nothing")
        check(store.identity()["revision"] == rev, "...and the revision stays the same")
        (tmp / "libA" / "map_a" / "texture.jpg").write_bytes(b"damaged")
        check(any("checksum" in p.message for p in store.validate()), "validate catches an altered file")
        res, _ = run_seed(store, seed_path)
        check(res["map_a"].status == "updated" and srv.hits.get("/a.jpg") == hits + 1,
              "a damaged local file is downloaded again")
        check([p for p in store.validate() if p.level == "error"] == [], "...and the library validates again")
        srv.files["/a.jpg"] = jpeg_bytes(color=(9, 9, 9))
        (tmp / "libA" / "map_a" / "texture.jpg").unlink()
        res, _ = run_seed(store, seed_path, pin=True)
        check(res["map_a"].status == "failed" and "source file changed" in res["map_a"].detail,
              "a changed source file is refused, even with --pin")
        check(next(e for e in json.loads(seed_path.read_text(encoding="utf-8"))["entries"]
                   if e["asset_id"] == "map_a")["download"]["sha256"] == pinned["map_a"],
              "...and its pin is kept")
        srv.files["/a.jpg"] = jpeg_bytes()
        run_seed(store, seed_path)

        # Identity across libraries
        other = lib.LocalFolderStore(tmp / "libB", create=True)
        run_seed(other, seed_path)
        ia, ib = store.identity(), other.identity()
        check(ia["content_hash"] == ib["content_hash"], "two libraries from one seed list share a content hash")
        check(ia["library_id"] != ib["library_id"], "...but not a library id")

        # Lookups and aliases
        check(store.find("  MAP_A ") is not None, "find ignores case and spaces")
        store.add_alias("map_a", "jupiterTexture")
        check(store.find("JUPITERTEXTURE").asset_id == "map_a", "an alias is found ignoring case")
        check(ia["content_hash"] != store.identity()["content_hash"], "an alias changes the content hash")
        try:
            store.add_alias("flaky", "jupitertexture")
            check(False, "an alias already used elsewhere is refused")
        except lib.LibraryError:
            check(True, "an alias already used elsewhere is refused")

        # One entry failing for an unexpected reason, or the run being killed, loses nothing
        doc = json.loads(seed_path.read_text(encoding="utf-8"))
        doc["entries"] = [dict(e, asset_id=f"extra_{i}", name=f"extra_{i}",
                               download={"url": srv.url(f"/extra_{i}.jpg")})
                          for i, e in enumerate(doc["entries"][2:5])]
        for i in range(3):
            srv.files[f"/extra_{i}.jpg"] = jpeg_bytes(color=(i, 40, 80))
        extra_seed = tmp / "extra_seed.json"
        lib.write_json_atomic(extra_seed, doc)
        real_thumbnail = lib.make_thumbnail
        calls = []

        def flaky_thumbnail(src, dest):
            calls.append(src)
            if len(calls) == 2:
                raise OSError("No space left on device")
            if len(calls) == 3:
                raise KeyboardInterrupt
            real_thumbnail(src, dest)

        lib.make_thumbnail = flaky_thumbnail
        try:
            run_seed(store, extra_seed, pin=True)
            check(False, "a killed seed run stops")
        except KeyboardInterrupt:
            check(True, "a killed seed run stops")
        finally:
            lib.make_thumbnail = real_thumbnail
        pins = [e["download"].get("sha256") for e in json.loads(extra_seed.read_text(encoding="utf-8"))["entries"]]
        check(bool(pins[0]) and not pins[1] and not pins[2],
              "pins of entries accepted before the run was killed are already saved")
        store = lib.LocalFolderStore(tmp / "libA")
        res, _ = run_seed(store, extra_seed, pin=True)
        check(res["extra_0"].status == "unchanged" and res["extra_1"].status == "added"
              and res["extra_2"].status == "added", "...and a rerun picks up where it stopped")
        lib.make_thumbnail = lambda src, dest: (_ for _ in ()).throw(OSError("No space left on device"))
        try:
            doc["entries"] = [dict(doc["entries"][0], asset_id="extra_3", name="extra_3",
                                   download={"url": srv.url("/extra_0.jpg")})]
            lib.write_json_atomic(extra_seed, doc)
            res, _ = run_seed(store, extra_seed, pin=True)
        finally:
            lib.make_thumbnail = real_thumbnail
        check(res["extra_3"].status == "failed" and "OSError" in res["extra_3"].detail,
              "an unexpected error fails only its own entry, with its type named")

        # Another run writing during a seed: the refused entry is retried and succeeds
        doc["entries"] = [dict(doc["entries"][0], asset_id="extra_4", name="extra_4",
                               download={"url": srv.url("/extra_0.jpg")})]
        lib.write_json_atomic(extra_seed, doc)
        other = lib.LocalFolderStore(tmp / "libA")
        store = lib.LocalFolderStore(tmp / "libA")
        logged = []

        def meddle(msg):
            logged.append(msg)
            if len(logged) == 1:
                other.add_alias("map_a", "addedMeanwhile")

        rep4 = lib.seed_library(store, extra_seed, pin=True, log=meddle)
        r4 = rep4.results[0]
        fresh = lib.LocalFolderStore(tmp / "libA")
        check(r4.status == "added" and fresh.get("extra_4") is not None
              and fresh.find("addedMeanwhile") is not None,
              "an entry refused because another run wrote meanwhile is retried, keeping both")

        # A pin that can't be saved is reported, not hidden behind 'failed'
        doc["entries"] = [dict(doc["entries"][0], asset_id="extra_5", name="extra_5",
                               download={"url": srv.url("/extra_0.jpg")})]
        lib.write_json_atomic(extra_seed, doc)
        real_write = lib.write_json_atomic

        def no_seed_write(path, data):
            if Path(path) == extra_seed:
                raise PermissionError(13, "Permission denied", str(path))
            real_write(path, data)

        lib.write_json_atomic = no_seed_write
        try:
            rep5 = lib.seed_library(lib.LocalFolderStore(tmp / "libA"), extra_seed, pin=True,
                                    log=lambda m: None)
        finally:
            lib.write_json_atomic = real_write
        r5 = rep5.results[0]
        check(r5.status == "added" and "pin was not saved" in r5.detail
              and r5 in rep5.failed and lib.LocalFolderStore(tmp / "libA").get("extra_5") is not None,
              "a pin that can't be saved: the asset is reported as added, and as needing attention")

        # A built-in whose new download fails keeps a good file, and drops only a bad one
        srv.files["/moon.jpg"] = jpeg_bytes(color=(90, 90, 90))
        moon = {"asset_id": "moon_builtin", "kind": "texture", "name": "moonBuiltin", "builtin": True,
                "mapping": "equirectangular", "description": "a built-in moon",
                "download": {"url": srv.url("/moon.jpg")},
                "provenance": {"page_url": "https://example.org/m", "author": "A", "title": "Moon",
                               "license": "CC-BY-4.0"}}
        moon_seed = tmp / "moon_seed.json"
        lib.write_json_atomic(moon_seed, {"version": 1, "entries": [moon]})
        store = lib.LocalFolderStore(tmp / "libA")
        res, _ = run_seed(store, moon_seed, pin=True)
        good = store.get("moon_builtin").file("texture").sha256
        repinned = json.loads(moon_seed.read_text(encoding="utf-8"))
        repinned["entries"][0]["download"]["sha256"] = "0" * 64  # pin updated upstream
        lib.write_json_atomic(moon_seed, repinned)
        del srv.files["/moon.jpg"]  # ...and the new file can't be fetched here
        res, _ = run_seed(store, moon_seed)
        m = store.get("moon_builtin")
        check(res["moon_builtin"].status == "partial" and "kept its current file" in res["moon_builtin"].detail
              and m.file("texture") is not None and m.file("texture").sha256 == good
              and store.path_of("moon_builtin", "texture").is_file(),
              "a built-in whose new download fails keeps its intact file")
        store.path_of("moon_builtin", "texture").write_bytes(b"damaged")
        res, _ = run_seed(store, moon_seed)
        m = store.get("moon_builtin")
        check(res["moon_builtin"].status == "partial" and m.file("texture") is None and m.pixels is None
              and m.file("thumbnail") is not None,
              "...but drops a damaged one (keeping its intact thumbnail)")
        check(not [p for p in store.validate() if p.level == "error"], "...and the library validates")

        # Network failures: permanent ones fail at once, transient ones are retried
        def classify(reason):
            return lib._network_failure("u", lib.urllib.error.URLError(reason))

        e = classify(OSError("Tunnel connection failed: 403 Forbidden"))
        check(e.status == 403 and not e.transient and e.status not in lib._policy().STATUS,
              "a proxy refusing the host (403) is permanent")
        check(classify(OSError("Tunnel connection failed: 503 Service Unavailable")).status
              in lib._policy().STATUS, "a proxy answering 503 is transient")
        check(not classify(socket.gaierror(socket.EAI_NONAME, "Name or service not known")).transient,
              "a host that doesn't exist is permanent")
        check(classify(socket.gaierror(socket.EAI_AGAIN, "Temporary failure")).transient,
              "a temporary DNS failure is transient")
        check(not classify(ssl.SSLCertVerificationError("certificate verify failed")).transient,
              "a certificate that fails verification is permanent")
        check(classify(ConnectionRefusedError(111, "refused")).transient
              and classify(TimeoutError("timed out")).transient, "refused and timed-out connections are transient")
        check(not classify("unknown url type: ftp").transient, "an unsupported URL is permanent")
        real_fetch, tries = lib._fetch_once, []

        def refused(url, dest, headers=None):
            tries.append(url)
            raise classify(OSError("Tunnel connection failed: 403 Forbidden"))

        lib._fetch_once = refused
        try:
            lib.download("https://blocked.example/x.jpg", tmp / "x.jpg")
            check(False, "a proxy refusal is tried once")
        except lib.DownloadError:
            check(len(tries) == 1, "a proxy refusal is tried once, not retried")
        finally:
            lib._fetch_once = real_fetch

        # Concurrent writers
        s1 = lib.LocalFolderStore(tmp / "libA")
        s2 = lib.LocalFolderStore(tmp / "libA")
        s1.add_alias("flaky", "flakyOne")
        try:
            s2.add_alias("flaky", "flakyTwo")
            check(False, "a write after another process's write is refused")
        except lib.ConcurrentWriteError:
            check(True, "a write after another process's write is refused")
        check("flakyTwo" not in s2.get("flaky").aliases, "...the refused change is not kept in memory")
        s2.add_alias("flaky", "flakyTwo")
        check({"flakyOne", "flakyTwo"} <= set(lib.LocalFolderStore(tmp / "libA").get("flaky").aliases),
              "...and a retry keeps both writers' changes")

        # put refusals leave the library as it was
        store = lib.LocalFolderStore(tmp / "libA")
        rev = store.identity()["revision"]
        bad = lib.LibraryEntry(asset_id="no_license", kind="texture", name="noLicense",
                               description="x", mapping="uv")
        img = tmp / "t.jpg"
        img.write_bytes(jpeg_bytes())
        for what, entry in [("no provenance", bad),
                            ("no pixels", bad.model_copy(update={"provenance": lib.Provenance(license="CC0-1.0")}))]:
            try:
                store.put(entry, {"texture": img})
                check(False, f"put refuses a texture with {what}")
            except lib.LibraryError:
                check(True, f"put refuses a texture with {what}")
        check(store.identity()["revision"] == rev and not (tmp / "libA" / "no_license").exists()
              and not [p for p in (tmp / "libA").iterdir() if p.name.startswith(".")],
              "...and leaves no entry, folder or staging files")
        good = bad.model_copy(update={"provenance": lib.Provenance(license="CC0-1.0"), "pixels": [64, 32]})
        store.put(good, {"texture": img})
        check(store.get("no_license").file("texture").sha256 == lib.sha256_of(img), "put accepts a valid texture")
        try:
            store.put(good.model_copy(update={"asset_id": "dup_name"}), {"texture": img})
            check(False, "put refuses a name another entry already uses")
        except lib.LibraryError:
            check(True, "put refuses a name another entry already uses")

        # Two writers at the same moment: one succeeds, the other is refused, nothing is lost
        s3 = lib.LocalFolderStore(tmp / "libA")
        s4 = lib.LocalFolderStore(tmp / "libA")
        barrier = threading.Barrier(2)
        outcome = {}

        def writer(st, aid):
            e = good.model_copy(update={"asset_id": aid, "name": aid})
            barrier.wait()
            try:
                st.put(e, {"texture": img})
                outcome[aid] = "ok"
            except lib.ConcurrentWriteError:
                outcome[aid] = "refused"

        threads = [threading.Thread(target=writer, args=(st, aid))
                   for st, aid in ((s3, "race_one"), (s4, "race_two"))]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        fresh = lib.LocalFolderStore(tmp / "libA")
        winner = next((a for a, o in outcome.items() if o == "ok"), None)
        loser = next((a for a, o in outcome.items() if o == "refused"), None)
        check(winner is not None and loser is not None and fresh.get(winner) is not None
              and fresh.get(loser) is None and not (tmp / "libA" / loser).exists(),
              "two simultaneous writers: one is recorded, the other refused, none silently lost")
        lock = tmp / "libA" / lib.LOCK_NAME
        with open(lock, "a+b") as f:
            check(lib._try_lock(f), "the lock is released after writing")
            lib._unlock(f)

        # The lock: a writer waits for another run's lock, then gives up
        store = lib.LocalFolderStore(tmp / "libA")
        saved_timeout, lib.LOCK_TIMEOUT = lib.LOCK_TIMEOUT, 0.2
        with open(lock, "a+b") as held:
            lib._try_lock(held)
            try:
                store.add_alias("map_a", "lockedAlias")
                check(False, "a writer gives up on a lock held by another run")
            except lib.LibraryError as exc:
                check("another run is writing" in str(exc),
                      "a writer gives up on a lock held by another run")
            finally:
                lib.LOCK_TIMEOUT = saved_timeout
                lib._unlock(held)
        # A run that dies holding the lock: the OS releases it, nothing to clean up
        code = ("import os, sys; sys.path.insert(0, sys.argv[1]); import library as lib; "
                "f = open(sys.argv[2], 'a+b'); assert lib._try_lock(f); os._exit(0)")
        died = subprocess.run([sys.executable, "-c", code, str(HERE), str(lock)], timeout=60)
        store.add_alias("map_a", "afterCrashAlias")
        check(died.returncode == 0 and store.find("afterCrashAlias") is not None,
              "a lock held by a run that died is released by the OS")
        probe = subprocess.run(
            [sys.executable, "-c", "import sys; sys.path.insert(0, sys.argv[1]); import library as lib; "
             "lib._policy(); print('benchmark' in sys.modules, 'instructor' in sys.modules)", str(HERE)],
            capture_output=True, text=True, timeout=60)
        check(probe.stdout.strip() == "False False",
              "downloads use the shared retry policy without importing benchmark or instructor")

        # Sizes must be real sizes; aliases can't be blank; files can't collide
        for what, kw in [("one-number bounds", {"bounds": [0.4]}), ("a zero bound", {"bounds": [1, 0, 1]}),
                         ("negative triangles", {"triangles": -5}), ("zero pixels", {"pixels": [0, 0]}),
                         ("one-number pixels", {"pixels": [64]})]:
            try:
                lib.LibraryEntry(asset_id="sz", kind="model", name="sz", description="x", **kw)
                check(False, f"an entry with {what} is refused")
            except lib.ValidationError:
                check(True, f"an entry with {what} is refused")
        try:
            store.get("map_a").pixels = [64]
            check(False, "assigning a bad size is refused too")
        except lib.ValidationError:
            check(True, "assigning a bad size is refused too")
        store = lib.LocalFolderStore(tmp / "libA")
        try:
            store.add_alias("map_a", "   ")
            check(False, "a blank alias is refused")
        except lib.LibraryError:
            check(True, "a blank alias is refused")
        check(any("alias is empty" in p.message for p in lib.check_entry(
            store.get("map_a").model_copy(update={"aliases": [" "]}))), "check_entry flags a blank alias")
        before = store.get("flaky").file("texture").sha256
        odd = tmp / "odd"
        odd.mkdir()
        shutil.copyfile(tmp / "libA" / "flaky" / "thumbnail.png", odd / "texture.jpg")
        store.put(store.get("flaky"), {"thumbnail": odd / "texture.jpg"})
        f = store.get("flaky")
        check(f.file("texture").sha256 == before and f.file("thumbnail").path == "thumbnail.png"
              and [x.path for x in f.files] == ["texture.jpg", "thumbnail.png"],
              "a new thumbnail named texture.jpg is stored as thumbnail.png, the texture untouched")
        try:
            store.put(store.get("flaky"), {"preview": img})
            check(False, "an unknown file role is refused")
        except lib.LibraryError:
            check(True, "an unknown file role is refused")

        # Models: the GLB check
        glb = tmp / "model.glb"
        glb.write_bytes(b"glTF" + (2).to_bytes(4, "little") + (12).to_bytes(4, "little"))
        model = lib.LibraryEntry(asset_id="cube", kind="model", name="cubeModel", description="a cube",
                                 bounds=[1, 1, 1], triangles=12, provenance=lib.Provenance(license="CC0-1.0", method="kit"))
        store.put(model, {"model": glb})
        check(store.path_of("cube", "model").is_file(), "a GLB model is accepted")
        notglb = tmp / "fake.glb"
        notglb.write_bytes(b"not a model at all")
        try:
            store.put(model.model_copy(update={"asset_id": "cube2", "name": "cube2"}), {"model": notglb})
            check(False, "a model that isn't a GLB is refused")
        except lib.LibraryError:
            check(True, "a model that isn't a GLB is refused")
        try:
            store.put(model.model_copy(update={"asset_id": "cube3", "name": "cube3", "bounds": None}),
                      {"model": glb})
            check(False, "a model without a known size is refused")
        except lib.LibraryError:
            check(True, "a model without a known size is refused")

        # Validator on hand-made problems
        index = copy.deepcopy(store.index)
        twin = index.entries[0].model_copy(update={"asset_id": "zz_twin"})
        index.entries.append(twin)
        check(any("already used" in p.message for p in lib.check_index(index)),
              "check_index catches a duplicate name")
        (tmp / "libA" / "map_a" / "stray.txt").write_text("x")
        (tmp / "libA" / "orphan").mkdir()
        msgs = [p.message for p in store.validate()]
        check(any("unlisted file stray.txt" in m for m in msgs), "validate warns about an unlisted file")
        check(any("orphan/ has no library entry" in m for m in msgs), "validate warns about an orphan folder")
        shutil.copyfile(tmp / "libA" / "map_a" / "thumbnail.png", tmp / "libA" / "map_a" / "texture.jpg")
        e = store.get("map_a")
        e.files = [f.model_copy(update={"sha256": lib.sha256_of(tmp / "libA" / "map_a" / f.path),
                                        "bytes": (tmp / "libA" / "map_a" / f.path).stat().st_size})
                   for f in e.files]
        check(any("not JPEG" in p.message for p in lib.check_entry(e, tmp / "libA" / "map_a")),
              "validate catches a texture that isn't JPEG")
        (tmp / "libA" / "map_a" / "stray.txt").unlink()
        (tmp / "libA" / "orphan").rmdir()

        # Credits
        line = lib.credit_line(store.get("flaky"))
        check(line == '"Test map" by A. Author, https://example.org/a, CC-BY-4.0 '
                      '(https://creativecommons.org/licenses/by/4.0/), Changes: none.',
              "a CC-BY asset gets a complete credit line")
        check(lib.credit_line(store.get("no_license")) is None, "a CC0 asset needs no credit line")

        # Paths and the CLI
        os.environ[lib.LIBRARY_ENV] = str(tmp / "libB")
        check(lib.resolve_library_path() == (tmp / "libB").resolve(), f"${lib.LIBRARY_ENV} picks the library")
        check(lib.resolve_library_path(tmp / "libA") == (tmp / "libA").resolve(), "--library wins over the variable")
        del os.environ[lib.LIBRARY_ENV]
        check(lib.resolve_library_path() == lib.DEFAULT_LIBRARY, "the default is Artifacts/Assets/Library")

        def cli(*args):
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                return lib.main(list(args))

        check(cli("validate", "--library", str(tmp / "nothing")) == 2, "CLI: no library -> exit 2")
        check(not (tmp / "nothing").exists(), "CLI: validate never creates a library")
        check(cli("validate", "--library", str(tmp / "libB")) == 0, "CLI: a clean library -> exit 0")
        check(cli("info", "--library", str(tmp / "libB")) == 0, "CLI: info -> exit 0")
        check(cli("find", "missingName", "--library", str(tmp / "libB")) == 1, "CLI: an unknown name -> exit 1")
        (tmp / "libB" / "map_a" / "texture.jpg").write_bytes(b"x")
        check(cli("validate", "--library", str(tmp / "libB")) == 1, "CLI: a damaged library -> exit 1")
        check(cli("seed", "--library", str(tmp / "libC"), "--seed-file", str(seed_path)) == 1,
              "CLI: seed with failing entries -> exit 1")
        check(cli("seed", "--library", str(tmp / "libD"), "--seed-file", str(seed_path),
                  "--only", "map_a", "flaky", "box_builtin") == 0, "CLI: seed --only -> exit 0")
        check(cli("seed", "--library", str(tmp / "libE"), "--seed-file", str(seed_path),
                  "--only", "unknown_id") == 2, "CLI: seed --only with an unknown id -> exit 2")
        check(cli("seed", "--library", str(tmp / "libF"), "--seed-file", str(tmp / "nope.json")) == 2,
              "CLI: an unreadable seed list -> exit 2")
        check(not (tmp / "libE").exists() and not (tmp / "libF").exists(),
              "CLI: a seed that fails its argument checks creates no library")
    finally:
        srv.close()


# ── Part 3 ────────────────────────────────────────────────────────────


def tiny_lab() -> dict:
    """A small valid lab touching every audit case."""
    obj = lambda **kw: {"position": [0, 0, 0], "scale": [1, 1, 1], **kw}  # noqa: E731
    return {
        "labId": "tiny_lab", "courseName": "Test", "objectives": ["see things"],
        "modules": [
            {"moduleName": "One", "description": "first", "educationalObjectives": ["a"],
             "objects": [
                 obj(prefab="dnaHelixPrefab", name="dnaHelix", color=[1, 0, 0, 1]),
                 obj(prefab="DNAHELIXPREFAB", name="dnaHelix2"),
                 obj(prefab="moveableSphere", name="ball", texture="2k_mars"),
                 obj(prefab="summaryPanelPrefab", name="summaryPanel",
                     components=[{"type": "TextMeshProComponent", "text": "Key ideas"}]),
                 obj(prefab="textPrefab", name="title",
                     components=[{"type": "TextMeshProComponent", "text": "Hello"}]),
             ],
             "clips": [
                 {"clipName": "c1", "autoAdvance": False, "changeMeaning": "Introduces the helix and the summary panel.",
                  "narration": "Here is the DNA helix. It twists. The summary panel lists ideas.",
                  "changes": [{"target": "summaryPanel",
                               "components": [{"type": "TextMeshProComponent", "text": "Updated"}]}]},
             ]},
            {"moduleName": "Two", "description": "second", "educationalObjectives": ["b"],
             "objects": [obj(prefab="dnaDoubleHelixPrefab", name="helixAgain",
                             texture="heart_muscle_texture")],
             "clips": [{"clipName": "c2", "autoAdvance": False, "changeMeaning": "Shows the helix again in the second module.",
                        "narration": "Nothing relevant."}]},
        ],
    }


def fake_router(behaviour: dict):
    """A call_fn for both LLM steps, answering whatever the prompt lists (validated under
    the step's scope, as instructor would). The reuse judge decides "none" unless
    ``behaviour["reuse"][name]`` says otherwise; describe and route plans "search" unless
    ``behaviour[name]`` overrides fields. ``behaviour["raise"]`` makes the step named in
    ``behaviour["raise_in"]`` ("reuse" or "route", default both) fail."""

    def call(response_model, messages, max_retries):
        prompt = messages[0]["content"]
        listed = re.findall(r"^\[(model|texture)\] (\S+)$", prompt, flags=re.M)
        step = "reuse" if response_model.__name__ == "ReusePlan" else "route"
        if behaviour.get("raise") and behaviour.get("raise_in", step) == step:
            raise RuntimeError(behaviour["raise"])
        if step == "reuse":
            behaviour["reuse_calls"] = behaviour.get("reuse_calls", 0) + 1
            behaviour["reuse_prompt"] = prompt
            decisions = []
            for kind, name in listed:
                d = {"name": name, "kind": kind, "decision": "none", "reason": "test"}
                d.update(behaviour.get("reuse", {}).get(name, {}))
                decisions.append(d)
            return response_model.model_validate({"decisions": decisions})
        behaviour.setdefault("calls", 0)
        behaviour["calls"] += 1
        behaviour["prompt"] = prompt
        assets = []
        for kind, name in listed:
            a = {"name": name.upper() if behaviour.get("shout") else name, "kind": kind,
                 "description": f"a {name}", "search_keywords": [name, f"{name} model"],
                 "form": "object" if kind == "model" else "real_surface",
                 "route": "search", "reason": "test"}
            a.update(behaviour.get(name, {}))
            assets.append(a)
        return response_model.model_validate({"assets": assets})

    return call


def part3(tmp: Path) -> None:
    print("Part 3: audit, describe and route, provision_lab.py --dry-run (#106)")
    import audit
    import builders
    import provision_lab
    import routing
    from lab_metrics import analyze_assets, KNOWN_PREFABS, KNOWN_TEXTURES

    # The audit agrees with lab_metrics on every wave-2 lab
    labs = mismatches = 0
    for f in sorted((ROOT / "Artifacts" / "Data" / "Benchmark" / "Outputs").glob("*json_lab*_output.json")):
        lab = json.loads(f.read_text(encoding="utf-8"))
        if "modules" not in lab:
            continue
        labs += 1
        reqs = audit.audit_lab(audit.load_lab(f))
        a = analyze_assets(lab)
        novel_p = {r.key for r in reqs if r.kind == "model" and r.key not in KNOWN_PREFABS}
        novel_t = {r.key for r in reqs if r.kind == "texture" and r.key not in KNOWN_TEXTURES}
        if novel_p != {x.lower() for x in a["novel_prefab_names"]} or \
                novel_t != {x.lower() for x in a["novel_texture_names"]}:
            mismatches += 1
    check(labs >= 100 and mismatches == 0,
          f"the audit finds the same invented assets as lab_metrics in all {labs} wave-2 labs")

    # The audit on a small lab
    lab = tiny_lab()
    lab_path = tmp / "tiny_lab_output.json"
    lab_path.write_text(json.dumps(lab), encoding="utf-8")
    reqs = {(r.kind, r.key): r for r in audit.audit_lab(audit.load_lab(lab_path), {"dnahelixprefab": "shows DNA"})}
    helix = reqs[("model", "dnahelixprefab")]
    check(helix.spellings == ["dnaHelixPrefab", "DNAHELIXPREFAB"] and helix.use_count == 2,
          "names are grouped ignoring case, keeping each spelling")
    check(("model", "demoprefab") not in reqs, "demoPrefab (the module's system object) is not an asset")
    check(helix.narration == ["Here is the DNA helix."], "narration lines that mention the object are kept")
    check(helix.purpose == "shows DNA", "a hierarchical purpose is attached")
    panel = reqs[("model", "summarypanelprefab")]
    check(panel.uses[0].text == ["Key ideas", "Updated"], "text on the object, also from clip changes, is kept")
    mars = reqs[("texture", "2k_mars")]
    check(mars.uses[0].paired_with == "moveableSphere", "a texture records the model it is on")
    check(audit.name_words("dnaHelixPrefab") == "dna helix"
          and audit.name_words("heart_cutaway_texture") == "heart cutaway", "name words for narration matching")
    check(audit.purposes_from_metrics({"registry": {"invented_prefabs": {"heartPrefab": {"module": 1, "purpose": "pumps"}},
                                                     "invented_textures": {}}}) == {"heartprefab": "pumps"},
          "purposes come from a hierarchical metrics registry")
    for bad, what in [({"objects": []}, "a module-only output"), ([1, 2], "not an object")]:
        p = tmp / "bad.json"
        p.write_text(json.dumps(bad))
        try:
            audit.load_lab(p)
            check(False, f"{what} is refused")
        except audit.InputError:
            check(True, f"{what} is refused")

    # The plan's checks
    asked = [helix, reqs[("model", "dnadoublehelixprefab")], mars]
    good = {"assets": [
        {"name": "dnahelixprefab", "kind": "model", "description": "a helix", "search_keywords": ["dna", "double helix"],
         "form": "structure", "route": "composite", "reason": "r"},
        {"name": "dnaDoubleHelixPrefab", "kind": "model", "description": "a helix", "search_keywords": ["dna", "double helix"],
         "form": "structure", "route": "composite", "reason": "r", "same_as": "DNAHELIXPREFAB"},
        {"name": "2k_mars", "kind": "texture", "description": "mars", "search_keywords": ["mars map", "mars texture"],
         "form": "real_surface", "route": "search", "reason": "r"}]}
    with routing.routing_scope(asked):
        plan = routing.LabAssetPlan.model_validate(good)
    check(plan.assets[0].name == "dnaHelixPrefab" and plan.assets[1].same_as == "dnaHelixPrefab",
          "names and same_as come back in the lab's own spelling")
    broken = copy.deepcopy(good)
    broken["assets"][0]["route"] = "draw"                      # a texture route on a model
    broken["assets"][1]["same_as"] = "dnaDoubleHelixPrefab"    # itself
    broken["assets"][2]["kind"] = "model"                      # wrong kind
    broken["assets"].append(dict(good["assets"][0], name="ghostPrefab"))
    try:
        with routing.routing_scope(asked):
            routing.LabAssetPlan.model_validate(broken)
        check(False, "a bad plan is refused")
    except lib.ValidationError as exc:
        msg = str(exc)
        check(all(s in msg for s in ("route 'draw'", "same_as can't name the asset itself",
                                     "listed as a texture, not a model", "'ghostPrefab' is not one of the listed")),
              "every problem in a plan is reported in one error (one reask)")
    lenient = copy.deepcopy(good)
    lenient["assets"][0]["kind"] = "prefab"            # a field error...
    del lenient["assets"][0]["search_keywords"]
    lenient["assets"] = lenient["assets"][:2]          # ...and a missing asset
    try:
        with routing.routing_scope(asked):
            routing.LabAssetPlan.model_validate(lenient)
        check(False, "field problems and plan problems are refused")
    except lib.ValidationError as exc:
        msg = str(exc)
        check("not a prefab asset" in msg and "missing: 2k_mars" in msg and "1 validation error" in msg,
              "a bad field and a missing asset come back in the same single error")
    for n, ok in ((1, False), (2, True), (6, True), (7, False)):
        few = copy.deepcopy(good)
        few["assets"][2]["search_keywords"] = [f"k{i}" for i in range(n)]
        try:
            with routing.routing_scope(asked):
                routing.LabAssetPlan.model_validate(few)
            accepted = True
        except lib.ValidationError:
            accepted = False
        check(accepted == ok, f"{n} search keyword(s) {'accepted' if ok else 'refused'} (2 to 6)")
    twin = audit.AssetRequest(name="earth", kind="texture")
    twin_model = audit.AssetRequest(name="Earth", kind="model")
    with routing.routing_scope([twin_model, twin]):
        both = routing.LabAssetPlan.model_validate({"assets": [
            {"name": "earth", "kind": "model", "description": "a globe", "search_keywords": ["earth", "globe"],
             "form": "textured_primitive", "route": "shape", "shape": "sphere", "reason": "r"},
            {"name": "earth", "kind": "texture", "description": "a map", "search_keywords": ["earth", "map"],
             "form": "real_surface", "route": "search", "reason": "r"}]})
    check([(a.kind, a.name) for a in both.assets] == [("model", "Earth"), ("texture", "earth")],
          "a model and a texture with the same name are two assets, each planned once")
    try:
        with routing.routing_scope(asked):
            routing.LabAssetPlan.model_validate({"assets": good["assets"][:2]})
        check(False, "a plan missing an asset is refused")
    except lib.ValidationError as exc:
        check("missing: 2k_mars" in str(exc), "a plan missing an asset is refused, naming it")
    chain = copy.deepcopy(good)
    chain["assets"][0]["same_as"] = "dnaDoubleHelixPrefab"
    try:
        with routing.routing_scope(asked):
            routing.LabAssetPlan.model_validate(chain)
        check(False, "merges into a merged asset are refused")
    except Exception as exc:
        check("itself merged" in str(exc), "merges into a merged asset are refused")
    check(routing.LabAssetPlan.model_validate(broken) is not None, "outside a scope nothing is checked")
    info = builders.register(builders.BuilderInfo("testmol", "model", "any molecule", "its name"))
    try:
        check("builder:testmol" in routing.routes_for("model") and "builder:testmol" not in routing.routes_for("texture")
              and "builder:testmol" in routing.build_prompt(lab, asked),
              "a registered builder becomes a route, offered by its description")
    finally:
        builders.REGISTRY.remove(info)

    # The CLI, with a library holding the built-ins (seeded without network) and 2k_mars
    p3lib = lib.LocalFolderStore(tmp / "libP3", create=True)
    no_download = {e.asset_id for e in lib.load_seed().entries if e.builtin and not e.download}
    run_seed(p3lib, lib.SEED_FILE, only=no_download)
    jpg = tmp / "mars.jpg"
    jpg.write_bytes(jpeg_bytes())
    p3lib.put(lib.LibraryEntry(asset_id="2k_mars", kind="texture", name="2k_mars", mapping="equirectangular",
                               description="Mars", pixels=[64, 32],
                               provenance=lib.Provenance(license="CC0-1.0")), {"texture": jpg})
    out = tmp / "prov_out"

    def run(*args, call_fn=None):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            code = provision_lab.main(list(args), call_fn=call_fn, output_root=out)
        return code, buf.getvalue()

    def last_manifest():
        return json.loads(max(out.rglob("provisioning_manifest.json"), key=os.path.getmtime).read_text(encoding="utf-8"))

    check(run(str(lab_path), "--no-llm")[0] == 2, "CLI: --no-llm without --dry-run -> exit 2 (it plans nothing)")
    check(run(str(lab_path), "--dry-run", "--run-group", "bad name")[0] == 2, "CLI: a bad run group -> exit 2")
    check(run(str(tmp / "bad.json"), "--dry-run", "--no-llm")[0] == 2, "CLI: not a lab -> exit 2")
    saved_default, lib.DEFAULT_LIBRARY = lib.DEFAULT_LIBRARY, tmp / "no_library"  # empty default
    try:
        code, text = run(str(lab_path), "--dry-run", "--no-llm")
    finally:
        lib.DEFAULT_LIBRARY = saved_default
    m = last_manifest()
    by = {a["name"]: a for a in m["assets"]}
    check(code == 0 and m["status"] == "audited" and "no asset library" in text
          and by["moveableSphere"]["status"] == "available" and by["textPrefab"]["library"]["builtin"]
          and by["dnaHelixPrefab"]["status"] == "unplanned",
          "CLI --no-llm: without a library, the seed list's built-ins are known; the rest is unplanned")
    behaviour = {"dnaDoubleHelixPrefab": {"same_as": "dnaHelixPrefab"},
                 "summaryPanelPrefab": {"route": "ui", "form": "ui"},
                 "heart_muscle_texture": {"route": "generate", "form": "material"},
                 "dnaHelixPrefab": {"route": "component", "form": "effect",
                                    "reason": "it grows as the strands separate"}}
    code, text = run(str(lab_path), "--dry-run", "--library", str(tmp / "libP3"),
                     call_fn=fake_router(behaviour))
    m = last_manifest()
    by = {a["name"]: a for a in m["assets"]}
    check(code == 0 and m["status"] == "planned" and behaviour["calls"] == 1
          and behaviour["reuse_calls"] == 1, "CLI: one reuse call and one routing call plan the lab")
    check("[model] moveableSphere" not in behaviour["prompt"] and "[model] dnaHelixPrefab" in behaviour["prompt"]
          and "[texture] 2k_mars" not in behaviour["prompt"],
          "assets the library has (by name) are not sent to the LLM")
    check(by["2k_mars"]["status"] == "available" and not by["2k_mars"]["library"]["builtin"],
          "a library texture is available")
    check(by["dnaDoubleHelixPrefab"]["plan"]["same_as"] == "dnaHelixPrefab" and by["summaryPanelPrefab"]["plan"]["route"] == "ui"
          and m["counts"]["by_route"] == {"component": 1, "generate": 1, "ui": 1},
          "planned, merged and per-route counts are recorded")
    check(by["dnaHelixPrefab"]["status"] == "flagged"
          and m["review_items"][0] == {"name": "dnaHelixPrefab", "kind": "model", "route": "component",
                                       "reason": "it grows as the strands separate", "description": "a dnaHelixPrefab",
                                       "objects": ["dnaHelix", "dnaHelix2"]}
          and "2 for a reviewer (2 behaviour or impossible, 0 with implied" in text,
          "behaviour routed to 'component' is flagged for a reviewer, with its objects and reason")
    check(by["dnaDoubleHelixPrefab"]["status"] == "flagged"
          and m["review_items"][1]["same_as"] == "dnaHelixPrefab"
          and m["review_items"][1]["reason"] == "it grows as the strands separate"
          and m["review_items"][1]["objects"] == ["helixAgain"] and m["review_items"][1]["route"] == "component",
          "an asset merged into a flagged one is flagged too, so its objects reach the reviewer")
    check(m["routing"]["reask_restarts"] == 0 and m["routing"]["transient_retries"] == 0,
          "the routing record carries transient retries and reask restarts")
    check({"shape", "component", "impossible"} <= set(routing.routes_for("model"))
          and {"component", "impossible"} <= set(routing.routes_for("texture"))
          and not {"kit", "textured_primitive"} & set(routing.routes_for("model")),
          "routes: one 'shape' route (kit and textured_primitive merged), and the review routes")
    check(m["library"]["library_id"] == lib.LocalFolderStore(tmp / "libP3").identity()["library_id"]
          and m["source"]["labId"] == "tiny_lab" and m["provenance"]["git_commit"],
          "the manifest records the library identity, the source and provenance")
    lib.LocalFolderStore(tmp / "libP3").add_alias("2k_mars", "heart_muscle_texture")
    run(str(lab_path), "--dry-run", "--library", str(tmp / "libP3"), call_fn=fake_router({}))
    a = {x["name"]: x for x in last_manifest()["assets"]}["heart_muscle_texture"]
    check(a["status"] == "available" and a["library"]["matched"] == "alias", "an alias hit is available")
    code, _ = run(str(lab_path), "--dry-run", "--library", str(tmp / "libB"), "--no-reuse",
                  call_fn=fake_router({"raise": "the provider is down"}))
    m = last_manifest()
    check(code == 1 and m["status"] == "failed" and "provider is down" in m["routing"]["error"],
          "CLI: a failed call -> exit 1, recorded in the manifest")
    run(str(lab_path), "--dry-run", "--no-llm", "--library", str(tmp / "libB"))
    run(str(lab_path), "--dry-run", "--no-llm", "--library", str(tmp / "libB"))
    check(len(list(out.rglob("provisioning_manifest.json"))) == 6, "two runs in the same second get separate folders")
    # Libraries that can't be used are errors, not "no library"
    code, text = run(str(lab_path), "--dry-run", "--no-llm", "--library", str(tmp / "typo_library"))
    check(code == 2 and "no asset library there" in text, "CLI: a --library path with no library -> exit 2")
    broken_lib = tmp / "broken_library"
    broken_lib.mkdir()
    (broken_lib / lib.INDEX_NAME).write_text('{"schema_version": 99}', encoding="utf-8")
    code, text = run(str(lab_path), "--dry-run", "--no-llm", "--library", str(broken_lib))
    check(code == 2 and "not a valid library index" in text, "CLI: a broken library -> exit 2 with the real error")
    os.environ[lib.LIBRARY_ENV] = str(broken_lib)
    try:
        code, text = run(str(lab_path), "--dry-run", "--no-llm")
    finally:
        del os.environ[lib.LIBRARY_ENV]
    check(code == 2, "CLI: a broken library at the default location is an error too")
    os.environ[lib.LIBRARY_ENV] = str(tmp / "typo_library")
    try:
        code, text = run(str(lab_path), "--dry-run", "--no-llm")
    finally:
        del os.environ[lib.LIBRARY_ENV]
    check(code == 2 and f"${lib.LIBRARY_ENV}=" in text and "no asset library there" in text,
          f"CLI: ${lib.LIBRARY_ENV} pointing at a folder with no library -> exit 2")

    # Metrics files
    (tmp / "list.json").write_text("[1, 2]", encoding="utf-8")
    code, text = run(str(lab_path), "--dry-run", "--no-llm", "--library", str(tmp / "libP3"),
                     "--metrics", str(tmp / "list.json"))
    check(code == 2 and "not a metrics record" in text, "CLI: --metrics that isn't a JSON object -> exit 2")
    pair = tmp / "pair" / "Outputs"
    pair.mkdir(parents=True)
    (tmp / "pair" / "Metrics").mkdir()
    paired_lab = pair / "x_json_lab_L4_1_output.json"
    paired_lab.write_text(json.dumps(lab), encoding="utf-8")
    (pair / "x_json_lab_L4_1_metrics.json").write_text("{truncated", encoding="utf-8")
    (tmp / "pair" / "Metrics" / "x_json_lab_L4_1_metrics.json").write_text(
        json.dumps({"model": "m1", "level": "L4", "registry": {"invented_prefabs": {
            "summaryPanelPrefab": {"module": 1, "purpose": "recap"}}}}), encoding="utf-8")
    problems: list = []
    found = audit.paired_metrics(paired_lab, problems)
    check(found is not None and found["model"] == "m1" and len(problems) == 1 and "skipped" in problems[0],
          "an unreadable metrics file beside the output is skipped, and the one in Metrics/ is used")
    code, text = run(str(paired_lab), "--dry-run", "--no-llm", "--library", str(tmp / "libP3"))
    m = last_manifest()
    check(code == 0 and m["source"]["level"] == "L4" and m["source"]["metrics_problems"]
          and "skipped" in text, "CLI: the skipped metrics file is noted and recorded")

    import llm
    llm._benchmark()  # loads .env, as a real run would
    saved = {k: os.environ.pop(k) for ks in llm.API_KEY_ENV.values() for k in ks if k in os.environ}
    saved_default, lib.DEFAULT_LIBRARY = lib.DEFAULT_LIBRARY, tmp / "no_library"
    try:
        code, text = run(str(lab_path), "--dry-run", "--library", str(tmp / "libB"))
        check(code == 2 and "no API key" in text, "CLI: no API key -> exit 2, before any call")
        code, text = run(str(lab_path), "--dry-run", "--model", "no-such-model")
        check(code == 2 and "unknown model" in text, "CLI: an unknown model -> exit 2")
        only_builtins = tiny_lab()
        for module in only_builtins["modules"]:
            for o in module["objects"]:
                o["prefab"] = "tinySphere"
                o.pop("texture", None)
        nothing = tmp / "only_builtins_output.json"
        nothing.write_text(json.dumps(only_builtins), encoding="utf-8")
        code, text = run(str(nothing), "--dry-run", "--library", str(tmp / "libP3"))
        m = last_manifest()
        check(code == 0 and m["status"] == "planned" and m["routing"]["calls"] == 0,
              "CLI: a lab whose assets are all in the library needs no API key and makes no call")
        code, text = run(str(nothing), "--dry-run", "--library", str(tmp / "libP3"), "--model", "no-such-model")
        check(code == 2 and "unknown model" in text,
              "CLI: an unknown model -> exit 2, even when nothing needs planning")
    finally:
        os.environ.update(saved)
        lib.DEFAULT_LIBRARY = saved_default


# ── Part 4 ────────────────────────────────────────────────────────────


def part4(tmp: Path) -> None:
    print("Part 4: the reuse judge (#108)")
    import audit
    import provision_lab
    import reuse
    import routing

    lab = tiny_lab()
    lab_path = tmp / "tiny_lab_output.json"   # written by Part 3
    reqs = {(r.kind, r.key): r for r in audit.audit_lab(audit.load_lab(lab_path))}
    helix, panel = reqs[("model", "dnahelixprefab")], reqs[("model", "summarypanelprefab")]
    muscle = reqs[("texture", "heart_muscle_texture")]
    store = lib.LocalFolderStore(tmp / "libP3")
    pool = reuse.candidates(store.entries())
    check(all(e.reusable for e in pool) and not any(e.name == "demoPrefab" for e in pool),
          "candidates leave out system objects (demoPrefab)")

    # The judge's checks
    asked = [helix, panel, muscle]
    good = {"decisions": [
        {"name": "dnaHelixPrefab", "kind": "model", "decision": "textured_shape", "shape": "sphere",
         "texture_id": "2k_mars", "reason": "r"},
        {"name": "SUMMARYPANELPREFAB", "kind": "model", "decision": "reuse", "asset_id": "text_prefab",
         "adapt": "", "reason": "r"},
        {"name": "heart_muscle_texture", "kind": "texture", "decision": "none", "asset_id": "2k_mars",
         "reason": "r"}]}
    with reuse.reuse_scope(asked, pool):
        plan = reuse.ReusePlan.model_validate(good)
    by = {d.name: d for d in plan.decisions}
    check(by["summaryPanelPrefab"].asset_id == "text_prefab" and by["heart_muscle_texture"].asset_id == "",
          "decisions come back in the lab's spelling; 'none' clears ids")
    bad = copy.deepcopy(good)
    bad["decisions"][0].update(shape="pyramid")                       # not a shape
    bad["decisions"][1].update(asset_id="2k_mars")                    # a texture for a model
    bad["decisions"][2].update(decision="textured_shape", shape="sphere", texture_id="2k_mars")  # texture
    bad["decisions"].append({"name": "ghostPrefab", "kind": "model", "decision": "none", "reason": "r"})
    try:
        with reuse.reuse_scope(asked, pool):
            reuse.ReusePlan.model_validate(bad)
        check(False, "a bad reuse plan is refused")
    except lib.ValidationError as exc:
        msg = str(exc)
        check(all(x in msg for x in ("shape 'pyramid'", "'2k_mars' is a texture, not a model",
                                     "textured_shape is for models", "'ghostPrefab' is not one of")),
              "every problem in a reuse plan is reported in one error (one reask)")
    for change, what in [({"decision": "reuse", "asset_id": "no_such_id"}, "not a library id"),
                         ({"decision": "reuse", "asset_id": ""}, "needs the asset_id"),
                         ({"decision": "textured_shape", "shape": "sphere", "texture_id": ""}, "needs the texture_id"),
                         ({"decision": "reuse", "asset_id": "tiny_sphere", "texture_id": "text_prefab"},
                          "is a model, not a texture"),
                         ({"decision": "maybe"}, "is not one of reuse")]:
        one = copy.deepcopy(good)
        one["decisions"][0] = {"name": "dnaHelixPrefab", "kind": "model", "reason": "r", **change}
        try:
            with reuse.reuse_scope(asked, pool):
                reuse.ReusePlan.model_validate(one)
            check(False, f"refused: {what}")
        except lib.ValidationError as exc:
            check(what in str(exc), f"refused: {what}")
    texture_reuse = copy.deepcopy(good)
    texture_reuse["decisions"][2] = {"name": "heart_muscle_texture", "kind": "texture", "decision": "reuse",
                                     "asset_id": "2k_mars", "texture_id": "2k_mars", "reason": "r"}
    try:
        with reuse.reuse_scope(asked, pool):
            reuse.ReusePlan.model_validate(texture_reuse)
        check(False, "a reused texture can't take a texture_id")
    except lib.ValidationError as exc:
        check("only a reused model can take a texture_id" in str(exc), "a reused texture can't take a texture_id")
    schema = reuse.ReusePlan.model_json_schema()["$defs"]["ReuseDecision"]
    check(schema["required"] == ["name", "kind", "decision", "reason"]
          and "default" not in schema["properties"]["decision"],
          "the reuse tool schema stays strict while validation is lenient")

    # Shortlisting a big library
    many = [lib.LibraryEntry(asset_id=f"filler_{i}", kind="model", name=f"filler{i}", description="unrelated thing",
                             builtin=True) for i in range(30)]
    target = lib.LibraryEntry(asset_id="dna_double_helix", kind="model", name="dnaDoubleHelix",
                              description="a DNA double helix", tags=["dna", "helix"], builtin=True)
    saved_limit, saved_size = reuse.SHORTLIST_LIMIT, reuse.SHORTLIST_SIZE
    reuse.SHORTLIST_LIMIT, reuse.SHORTLIST_SIZE = 10, 3
    try:
        short = reuse.shortlist([helix], many + [target])
    finally:
        reuse.SHORTLIST_LIMIT, reuse.SHORTLIST_SIZE = saved_limit, saved_size
    check(len(short) == 3 and target in short, "a big library is shortlisted to each asset's best word matches")
    check(len(reuse.shortlist([helix], many)) == 30, "a small library is sent whole")
    # What students do with an asset's objects reaches both judges
    check(audit._behaviours([{"componentType": "pointerReceiver", "draggable": True},
                             {"type": "SimpleOrbitComponent"}, {"componentType": "newscript", "scriptName": "Spin"},
                             {"componentType": "textMeshPro", "text": "x"}])
          == ["pointerReceiver (draggable)", "simpleOrbit", "Spin"],
          "object components are named (saved or schema form, new scripts by name, draggable marked), text left out")
    ball_lab = {"modules": [{"moduleName": "M", "objects": [
        {"name": "marker", "prefab": "domainPrefab"},
        {"name": "dragMe", "prefab": "domainPrefab",
         "components": [{"componentType": "pointerReceiver", "draggable": True}]},
        {"name": "later", "prefab": "domainPrefab"}],
        "clips": [{"narration": "", "changes": [
            {"target": "later", "components": [{"componentType": "simpleOrbit"}]},
            {"target": "dragMe", "components": [{"componentType": "pointerReceiver", "draggable": False}]}]}]}]}
    dom = audit.audit_lab(ball_lab)[0]
    block = routing.asset_block(dom)
    check(dom.components == {"pointerReceiver (draggable)": 1, "simpleOrbit": 1}
          and dom.uses[1].components == ["pointerReceiver (draggable)"]
          and "components on its objects: pointerReceiver (draggable) on 1 of 3, simpleOrbit on 1 of 3" in block
          and 'object "dragMe" in module 1 "M", components pointerReceiver (draggable)' in block,
          "the asset block shows each object's components and a count over all its objects (clip changes too)")
    check(dom.uses[1].components == ["pointerReceiver (draggable)"],
          "an object draggable in any clip counts as draggable once (a change turning drag off isn't a second entry)")
    check(reuse.SHAPES == routing.HEADSET_PRIMITIVES and len(reuse.SHAPES) == 12
          and "torus" in reuse.SHAPES and "ring" not in reuse.SHAPES,
          "a textured shape is one the headset builds itself (the contract's twelve; not the ring model)")
    prompt = reuse.build_prompt(lab, asked, pool)
    check("- 2k_mars [texture] 2k_mars:" in prompt and "[model] dnaHelixPrefab" in prompt
          and "text_prefab [model, built-in]" in prompt, "the prompt lists library entries and the assets")

    # The CLI
    out = tmp / "prov_out4"

    def run(*args, call_fn=None):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            code = provision_lab.main(list(args), call_fn=call_fn, output_root=out)
        return code, buf.getvalue()

    def last_manifest():
        return json.loads(max(out.rglob("provisioning_manifest.json"), key=os.path.getmtime)
                          .read_text(encoding="utf-8"))

    glb = tmp / "board.glb"
    glb.write_bytes(b"glTF" + (2).to_bytes(4, "little") + (12).to_bytes(4, "little"))
    lib.LocalFolderStore(tmp / "libP3").put(lib.LibraryEntry(
        asset_id="summary_board", kind="model", name="summaryBoard", description="a board listing key ideas",
        bounds=[1, 0.6, 0.05], triangles=12, provenance=lib.Provenance(license="CC0-1.0", method="kit")),
        {"model": glb})
    builtin_reuse = reuse.ReusePlan(decisions=[reuse.ReuseDecision(
        name="marsPrefab", kind="model", decision="reuse", asset_id="tiny_sphere", reason="a red ball")])
    check(provision_lab.alias_proposals(builtin_reuse, lib.LocalFolderStore(tmp / "libP3").entries()) == [],
          "a reuse of a built-in (a stand-in) is not proposed as an alias")
    behaviour = {"reuse": {"summaryPanelPrefab": {"decision": "reuse", "asset_id": "summary_board",
                                                  "reason": "a panel of text is the summary board"},
                           "dnaHelixPrefab": {"decision": "textured_shape", "shape": "sphere",
                                              "texture_id": "2k_mars", "reason": "test"}}}
    code, text = run(str(lab_path), "--dry-run", "--library", str(tmp / "libP3"), call_fn=fake_router(behaviour))
    m = last_manifest()
    by = {a["name"]: a for a in m["assets"]}
    check(code == 0 and behaviour["reuse_calls"] == 1 and behaviour["calls"] == 1,
          "CLI: one reuse call, then one routing call")
    check("[model] moveableSphere" not in behaviour["reuse_prompt"]
          and "[model] summaryPanelPrefab" in behaviour["reuse_prompt"],
          "assets found by name are not sent to the reuse judge")
    check("[model] summaryPanelPrefab" not in behaviour["prompt"] and "[model] dnaHelixPrefab" not in behaviour["prompt"]
          and "[model] dnaDoubleHelixPrefab" in behaviour["prompt"],
          "reused assets are not sent to describe and route")
    check(by["summaryPanelPrefab"]["status"] == "reused" and by["summaryPanelPrefab"]["reuse"] ==
          {"decision": "reuse", "asset_id": "summary_board", "reason": "a panel of text is the summary board"}
          and by["dnaHelixPrefab"]["reuse"]["texture_id"] == "2k_mars"
          and m["counts"]["by_reuse"] == {"reuse": 1, "textured_shape": 1},
          "reused assets and their decisions are recorded")
    check(m["aliases"] == {"saved": False, "proposed": [{"name": "summaryPanelPrefab", "asset_id": "summary_board"}]}
          and "1 proposed" in text and m["reuse"]["shortlist"] > 0 and "reuse: claude-haiku-5.5" in text,
          "a single-entry reuse is proposed as an alias, not saved by default")
    check(by["dnaDoubleHelixPrefab"]["reuse"] == {"decision": "none", "reason": "test"}
          and by["dnaDoubleHelixPrefab"]["status"] == "planned",
          "the judge's 'none' and its reason are kept for a reviewer")
    check(by["dnaHelixPrefab"]["components"] == {} and "components" in by["summaryPanelPrefab"],
          "the manifest records each asset's component counts")
    merge = {"reuse": {"dnaHelixPrefab": behaviour["reuse"]["dnaHelixPrefab"]},
             "dnaDoubleHelixPrefab": {"same_as": "dnaHelixPrefab"}}
    code, text = run(str(lab_path), "--dry-run", "--library", str(tmp / "libP3"), call_fn=fake_router(merge))
    m = last_manifest()
    twin = {a["name"]: a for a in m["assets"]}["dnaDoubleHelixPrefab"]
    check(code == 0 and "ALREADY IN THE LIBRARY" in merge["prompt"] and "- dnaHelixPrefab (model)" in merge["prompt"]
          and twin["status"] == "reused" and twin["reuse"]["same_as"] == "dnaHelixPrefab"
          and twin["reuse"]["texture_id"] == "2k_mars" and "(same as dnaHelixPrefab)" in text,
          "a duplicate of a reused asset can be same_as it, and follows the library match")
    check("- dnaHelixPrefab (model): matched to sphere + 2k_mars; objects \"dnaHelix\", \"dnaHelix2\"" in merge["prompt"]
          and "Saturn is not Jupiter" in merge["prompt"],
          "describe and route sees what each reused asset was matched to, and its objects")
    check("plan" not in twin and twin["reuse"]["judge"] == {"decision": "none", "reason": "test"}
          and twin["reuse"]["routing_reason"] == "test"
          and m["counts"]["by_reuse"] == {"textured_shape": 1} and m["counts"]["by_form"] == {"object": 1},  # only the one planned asset
          "a duplicate following a reused asset has no plan to provide, keeps the judge's own verdict, "
          "and is counted once")
    flag = {"reuse": {"dnaHelixPrefab": behaviour["reuse"]["dnaHelixPrefab"]},
            "dnaDoubleHelixPrefab": {"same_as": "dnaHelixPrefab", "route": "component", "form": "effect"}}
    run(str(lab_path), "--dry-run", "--library", str(tmp / "libP3"), call_fn=fake_router(flag))
    m = last_manifest()
    twin = {a["name"]: a for a in m["assets"]}["dnaDoubleHelixPrefab"]
    check(twin["status"] == "flagged" and [i["name"] for i in m["review_items"]] == ["dnaDoubleHelixPrefab"],
          "behaviour merged into a reused asset is still flagged for a reviewer")
    try:
        with routing.routing_scope([reqs[("model", "dnadoublehelixprefab")]]):
            routing.LabAssetPlan.model_validate({"assets": [{
                "name": "dnaDoubleHelixPrefab", "kind": "model", "description": "d", "search_keywords": ["a", "b"],
                "form": "object", "route": "search", "reason": "r", "same_as": "dnaHelixPrefab"}]})
        check(False, "same_as a reused asset is refused when it isn't passed as reused")
    except lib.ValidationError as exc:
        check("not a listed or reused model" in str(exc),
              "same_as a reused asset is refused when it isn't passed as reused")
    rev = lib.LocalFolderStore(tmp / "libP3").identity()["revision"]
    code, text = run(str(lab_path), "--dry-run", "--library", str(tmp / "libP3"), "--save-aliases",
                     call_fn=fake_router(dict(behaviour)))
    m = last_manifest()
    store = lib.LocalFolderStore(tmp / "libP3")
    check(code == 0 and m["aliases"]["saved"] and m["aliases"]["proposed"][0]["saved"]
          and store.find("summaryPanelPrefab").asset_id == "summary_board"
          and store.identity()["revision"] == rev + 1 and m["aliases"]["library_after"]["revision"] == rev + 1,
          "--save-aliases saves the match as an alias and records the library after")
    again_saved = provision_lab.save_aliases(store, [{"name": "summaryPanelPrefab", "asset_id": "summary_board"}])
    check(again_saved == [{"name": "summaryPanelPrefab", "asset_id": "summary_board", "saved": True,
                           "already": True}]
          and store.identity()["revision"] == rev + 1,
          "an alias already there (another run saved it) counts as saved, with no write")
    again = {"reuse": {"dnaHelixPrefab": behaviour["reuse"]["dnaHelixPrefab"]}}
    code, text = run(str(lab_path), "--dry-run", "--library", str(tmp / "libP3"), call_fn=fake_router(again))
    a = {x["name"]: x for x in last_manifest()["assets"]}["summaryPanelPrefab"]
    check(code == 0 and a["status"] == "available" and a["library"]["matched"] == "alias"
          and "summaryPanelPrefab" not in again["reuse_prompt"],
          "on the next run the saved alias is found by name, with no judge call for it")
    nr = {}
    run(str(lab_path), "--dry-run", "--library", str(tmp / "libP3"), "--no-reuse", call_fn=fake_router(nr))
    check("reuse_calls" not in nr and nr["calls"] == 1 and last_manifest()["reuse"] is None,
          "--no-reuse skips the judge")
    code, text = run(str(lab_path), "--dry-run", "--no-llm", "--save-aliases", "--library", str(tmp / "libP3"))
    check(code == 2 and "needs the reuse judge" in text, "--save-aliases without the judge -> exit 2")
    saved_default, lib.DEFAULT_LIBRARY = lib.DEFAULT_LIBRARY, tmp / "no_library"
    try:
        code, text = run(str(lab_path), "--dry-run", "--save-aliases", call_fn=fake_router({}))
    finally:
        lib.DEFAULT_LIBRARY = saved_default
    check(code == 2 and "needs an asset library" in text, "--save-aliases without a library -> exit 2")
    down = {"raise": "the provider is down", "raise_in": "reuse"}
    code, text = run(str(lab_path), "--dry-run", "--library", str(tmp / "libP3"), call_fn=fake_router(down))
    m = last_manifest()
    check(code == 1 and m["status"] == "failed" and "provider is down" in m["reuse"]["error"]
          and m["routing"] is None and "calls" not in down and "the reuse judge failed" in text,
          "a failed reuse call -> exit 1, and nothing is routed")


# ── Part 5 ────────────────────────────────────────────────────────────


def part5(tmp: Path) -> None:
    print("Part 5: the real client path (mock Anthropic server)")
    try:
        import anthropic  # noqa: F401
        import instructor  # noqa: F401
    except ImportError:
        check(False, "Part 5 needs the project venv (anthropic, instructor)")
        return
    import provision_lab
    import reuse
    import routing

    answer = fake_router({"reuse": {"dnaHelixPrefab": {"decision": "textured_shape", "shape": "sphere",
                                                       "texture_id": "2k_mars", "reason": "test"}}})
    sent: list[dict] = []

    class MockAnthropic(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            sent.append(body)
            tool = body["tools"][0]["name"]
            content = body["messages"][0]["content"]
            prompt = content if isinstance(content, str) else "".join(b.get("text", "") for b in content)
            model = reuse.ReusePlan if tool == "ReusePlan" else routing.LabAssetPlan
            data = answer(model, [{"role": "user", "content": prompt}], 1).model_dump()
            payload = json.dumps({
                "id": "msg_mock", "type": "message", "role": "assistant",
                # the reuse step is "served" by another model, to tell the steps apart
                "model": body["model"] + ("-other" if tool == "ReusePlan" else ""),
                "content": [{"type": "tool_use", "id": "toolu_mock", "name": tool, "input": data}],
                "stop_reason": "tool_use", "stop_sequence": None,
                "usage": {"input_tokens": 1000, "output_tokens": 200}}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

    srv = http.server.HTTPServer(("127.0.0.1", 0), MockAnthropic)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    saved = {k: os.environ.get(k) for k in ("ANTHROPIC_BASE_URL", "ANTHROPIC_API_KEY")}
    os.environ["ANTHROPIC_BASE_URL"] = f"http://127.0.0.1:{srv.server_port}"
    os.environ["ANTHROPIC_API_KEY"] = "test"
    out = tmp / "prov_out5"
    buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            code = provision_lab.main([str(tmp / "tiny_lab_output.json"), "--dry-run", "--library",
                                       str(tmp / "libP3"), "--model", "claude-haiku-5.5"], output_root=out)
    finally:
        srv.shutdown()
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
    m = json.loads(next(out.rglob("provisioning_manifest.json")).read_text(encoding="utf-8"))
    model_id = sent[0]["model"] if sent else ""
    check(code == 0 and [b["tools"][0]["name"] for b in sent] == ["ReusePlan", "LabAssetPlan"]
          and sent[0].get("tool_choice") == {"type": "auto", "disable_parallel_tool_use": True},
          "CLI on the real client: one reuse request, then one routing request, with the Anthropic guard")
    r, t = m["reuse"], m["routing"]
    check(r["calls"] == 1 and t["calls"] == 1 and r["prompt_tokens"] == t["prompt_tokens"] == 1000
          and r["completion_tokens"] == t["completion_tokens"] == 200,
          "each step records only its own calls and tokens")
    check(r["cost_usd"] > 0 and abs(r["cost_usd"] + t["cost_usd"] - m["llm"]["cost"]["total_usd"]) < 1e-6
          and m["llm"]["total_calls"] == 2,
          "the steps' costs add up to the run's tracker total")
    check(r["served_models"] == [model_id + "-other"] and t["served_models"] == [model_id],
          "each step records the models that served its own calls")


# ── Part 6 ────────────────────────────────────────────────────────────


def pc_record(elements, bonds, coords=None, charges=None) -> dict:
    """A PubChem PUG REST record (the fields the builder reads)."""
    aids = list(range(1, len(elements) + 1))
    comp = {"atoms": {"aid": aids, "element": elements},
            "bonds": {"aid1": [a + 1 for a, _, _ in bonds], "aid2": [b + 1 for _, b, _ in bonds],
                      "order": [o for _, _, o in bonds]}}
    if charges:
        comp["atoms"]["charge"] = [{"aid": a + 1, "value": v} for a, v in charges]
    if coords:
        comp["coords"] = [{"type": [2, 5, 255], "aid": aids, "conformers": [
            {"x": [c[0] for c in coords], "y": [c[1] for c in coords], "z": [c[2] for c in coords]}]}]
    return {"PC_Compounds": [comp]}


def part6(tmp: Path) -> None:
    print("Part 6: the molecule builder (#111), against a mock PubChem")
    try:
        import numpy as np
        import trimesh
    except ImportError:
        check(False, "Part 6 needs the project venv (trimesh)")
        return
    import audit
    import build_assets
    import builders
    import molecule as M
    import provision_lab
    import routing
    from urllib.parse import quote

    srv = Server()
    saved = (M.PUBCHEM, M.USE_RDKIT)
    M.PUBCHEM, M.USE_RDKIT = srv.base + "/rest/pug", False

    def serve(name, cid, title, formula, rec3d=None, rec2d=None, by_formula=None):
        js = lambda d: json.dumps(d).encode()  # noqa: E731
        key = f"/rest/pug/compound/fastformula/{by_formula}/cids/JSON" if by_formula \
            else f"/rest/pug/compound/name/{quote(name, safe='')}/cids/JSON"
        srv.files[key] = js({"IdentifierList": {"CID": [cid]}})
        srv.files[f"/rest/pug/compound/cid/{cid}/property/Title,MolecularFormula/JSON"] = js(
            {"PropertyTable": {"Properties": [{"CID": cid, "Title": title, "MolecularFormula": formula}]}})
        if rec3d:
            srv.files[f"/rest/pug/compound/cid/{cid}/record/JSON?record_type=3d"] = js(rec3d)
        srv.files[f"/rest/pug/compound/cid/{cid}/record/JSON?record_type=2d"] = js(rec2d or rec3d)

    t = 1.09 / 3 ** 0.5
    four = [(0, 1, 1), (0, 2, 1), (0, 3, 1), (0, 4, 1)]
    serve("methane", 297, "Methane", "CH4",
          rec3d=pc_record([6, 1, 1, 1, 1], four, [(0, 0, 0), (t, t, t), (t, -t, -t), (-t, t, -t), (-t, -t, t)]))
    serve("water", 962, "Water", "H2O",
          rec3d=pc_record([8, 1, 1], [(0, 1, 1), (0, 2, 1)], [(0, 0, 0), (0.757, 0.586, 0), (-0.757, 0.586, 0)]))
    serve("xenon tetrafluoride", 123324, "Xenon tetrafluoride", "F4Xe", rec2d=pc_record([54, 9, 9, 9, 9], four))
    serve("carbon dioxide", 280, "Carbon Dioxide", "CO2", rec2d=pc_record([6, 8, 8], [(0, 1, 2), (0, 2, 2)]))
    serve("ammonium", 223, "Ammonium", "H4N+", rec2d=pc_record([7, 1, 1, 1, 1], four, charges=[(0, 1)]))
    serve("SF6", 17358, "Sulfur Hexafluoride", "F6S", by_formula="SF6",
          rec2d=pc_record([16, 9, 9, 9, 9, 9, 9], [(0, k, 1) for k in range(1, 7)]))
    serve("argon", 23968, "Argon", "Ar", rec2d=pc_record([18], []))
    serve("boron tetrafluoride test", 9001, "Test dative", "BF4", rec2d=pc_record(
        [5, 9, 9, 9, 9], [(0, 1, 1), (0, 2, 1), (0, 3, 1), (0, 4, 5)]))
    serve("ammonia borane", 6328, "Ammonia borane", "BH6N", rec3d=pc_record(
        [5, 7, 1, 1, 1, 1, 1, 1], [(1, 0, 5), (0, 2, 1), (0, 3, 1), (0, 4, 1), (1, 5, 1), (1, 6, 1), (1, 7, 1)],
        [(0, 0, 0), (0, 0, 1.6), (1.1, 0, -0.4), (-0.55, 0.95, -0.4), (-0.55, -0.95, -0.4),
         (0.95, 0, 2.0), (-0.48, 0.82, 2.0), (-0.48, -0.82, 2.0)]))
    serve("ethane", 6324, "Ethane", "C2H6", rec2d=pc_record(
        [6, 6, 1, 1, 1, 1, 1, 1], [(0, 1, 1), (0, 2, 1), (0, 3, 1), (0, 4, 1), (1, 5, 1), (1, 6, 1), (1, 7, 1)]))

    def build(name, *options, folder=None):
        req = builders.BuildRequest(name=name, kind="model", input=name, options=tuple(options))
        return M.build(req, tmp / "mol" / (folder or name.replace(" ", "_")))

    def angle(u, v):
        u, v = np.asarray(u, float), np.asarray(v, float)
        return float(np.degrees(np.arccos(np.clip(np.dot(u, v) / np.linalg.norm(u) / np.linalg.norm(v), -1, 1))))

    try:
        srv.fail_once["/rest/pug/compound/name/methane/cids/JSON"] = 503
        r = build("methane")
        check(r.ok and r.details["geometry"] == "pubchem_3d" and r.details["shape"] == "tetrahedral"
              and r.details["cid"] == 297 and srv.hits["/rest/pug/compound/name/methane/cids/JSON"] == 2,
              "methane builds from PubChem's 3D record (a 503 from PubChem is retried)")
        glb = trimesh.load(r.files["model"], file_type="glb")
        colors = {n: tuple(int(x) for x in g.visual.material.baseColorFactor[:3]) for n, g in glb.geometry.items()}
        check(colors == {"C": (144, 144, 144), "H": (255, 255, 255)}
              and abs(max(glb.extents) - 1.0) < 1e-6 and np.allclose(glb.bounds.mean(axis=0), 0, atol=1e-6)
              and sum(len(g.faces) for g in glb.geometry.values()) == r.details["triangles"],
              "the GLB has one CPK-colored material per element, fits a unit cube and is centered")
        again = build("methane", folder="methane_again")
        check(again.files["model"].read_bytes() == r.files["model"].read_bytes()
              and again.files["thumbnail"].read_bytes() == r.files["thumbnail"].read_bytes(),
              "the same PubChem data gives byte-identical files")
        check(srv.hits["/rest/pug/compound/name/methane/cids/JSON"] == 2,
              "PubChem replies are cached: building methane again asks nothing")
        rng = np.random.default_rng(7)
        clouds = [rng.normal(size=(9, 3)) * [3, 2, 1] for _ in range(20)]
        check(all(np.linalg.det(M.main_axes(c)) > 0 and np.linalg.det(M.main_axes(c * [-1, 1, 1])) > 0
                  for c in clouds),
              "the thumbnail's view frame is always right-handed (never a mirror image)")
        standard = r.details["triangles"]
        saved_budget = lib.MAX_MODEL_TRIANGLES
        try:
            lib.MAX_MODEL_TRIANGLES = standard - 1
            small = build("methane", folder="methane_small")
            lib.MAX_MODEL_TRIANGLES = 10
            none = build("methane", folder="methane_none")
        finally:
            lib.MAX_MODEL_TRIANGLES = saved_budget
        check(small.ok and small.details["detail"] == "reduced" and small.details["triangles"] < standard
              and not none.ok and "even at reduced detail" in none.reason
              and r.details["detail"] == "standard",
              "over the triangle budget: rebuilt coarser, refused if still over")
        mol_lib = lib.LocalFolderStore(tmp / "libMol", create=True)
        mol_lib.put(lib.LibraryEntry(**r.entry), r.files)
        stored = mol_lib.get("pubchem_297")
        check(stored.provenance.license == "public-domain" and stored.provenance.record_id == "297"
              and stored.name == "methane_molecule" and not [p for p in lib.check_index(mol_lib.index, mol_lib.root)
                                                              if p.level == "error"],
              "the result is a valid library entry with PubChem provenance and a thumbnail")

        r = build("xenon tetrafluoride", "lone_pairs")
        mol, has_3d = M.fetch(123324)
        pairs, shape = M.idealize(mol)
        xe, fs = np.asarray(mol.coords[0]), [np.asarray(c) for c in mol.coords[1:]]
        angles = sorted(round(angle(a - xe, b - xe)) for i, a in enumerate(fs) for b in fs[i + 1:])
        normal = max((np.cross(fs[0] - xe, f - xe) for f in fs[1:]), key=np.linalg.norm)
        check(r.ok and not has_3d and r.details["geometry"] == "idealized_vsepr" and shape == "square planar"
              and angles == [90, 90, 90, 90, 180, 180] and r.details["lone_pairs"] == {"Xe1": 2}
              and all(abs(abs(np.dot(d, normal / np.linalg.norm(normal))) - 1) < 1e-9 for d in pairs[0]),
              "XeF4 (no 3D record) gets an idealized square-planar geometry, its two lone pairs on the axis")
        glb = trimesh.load(r.files["model"], file_type="glb")
        check("lone_pair" in glb.geometry and glb.geometry["lone_pair"].visual.material.alphaMode == "BLEND",
              "lone pairs are translucent lobes")

        r = build("water", "lone_pairs")
        mol, _ = M.fetch(962)
        o = np.asarray(mol.coords[0])
        bonds = [np.asarray(c) - o for c in mol.coords[1:]]
        lps = M.free_directions(bonds, 2)
        check(r.ok and r.details["shape"] == "bent" and r.details["lone_pairs"] == {"O1": 2}
              and 95 < angle(*lps) < 135 and all(np.dot(d, sum(bonds)) < 0 for d in lps),
              "water's two lone pairs point away from its hydrogens, roughly tetrahedrally")
        check(not build("water", folder="water_plain").details["lone_pairs_drawn"],
              "lone pairs are drawn only when asked")

        r = build("carbon dioxide", "lone_pairs")
        check(r.ok and r.details["shape"] == "linear" and r.details["bond_orders"] == [2, 2]
              and r.details["lone_pairs"] == {},
              "CO2: linear, double bonds, and no lobes on the terminal oxygens")
        r = build("ammonium", "lone_pairs")
        check(r.ok and r.details["shape"] == "tetrahedral" and r.details["lone_pairs"] == {},
              "a charge counts toward lone pairs (NH4+ has none)")
        r = build("SF6")
        check(r.ok and r.details["matched_by"] == "formula" and r.details["shape"] == "octahedral",
              "a formula is looked up when no compound has that name")
        r = build("ethane")
        check(not r.ok and "more than one central atom" in r.reason and not (tmp / "mol" / "ethane").exists(),
              "no 3D record, several centers and no RDKit -> can't build, with the reason, and no files")
        try:
            import rdkit  # noqa: F401
            have_rdkit = True
        except ImportError:
            have_rdkit = False
        if have_rdkit:
            M.USE_RDKIT = True
            try:
                r = build("ethane", folder="ethane_rdkit")
                mol, _ = M.fetch(6324)
                M._rdkit_coords(mol)
                cc = float(np.linalg.norm(np.subtract(mol.coords[0], mol.coords[1])))
            finally:
                M.USE_RDKIT = False
            check(r.ok and r.details["geometry"] == "rdkit" and 1.45 < cc < 1.6,
                  "with RDKit installed, a multi-center molecule with no 3D record is embedded (C-C ~1.53 A)")
        else:
            print("  skip RDKit isn't installed: its fallback wasn't exercised")
        r = build("argon")
        check(r.ok and r.details["geometry"] == "single_atom" and r.details["atoms"] == 1,
              "a single atom is one ball")
        r = build("boron tetrafluoride test")
        check(not r.ok and "dative bonds" in r.reason and "the RDKit fallback is turned off" in r.reason,
              "an idealized geometry refuses a dative bond, and the reason says why RDKit didn't help")
        if have_rdkit:
            M.USE_RDKIT = True
            try:
                r = build("boron tetrafluoride test", folder="bf4_rdkit")
            finally:
                M.USE_RDKIT = False
            check(not r.ok and "RDKit couldn't embed it" in r.reason and "isn't installed" not in r.reason,
                  "an RDKit failure is reported as one, not as RDKit missing")
        octahedron = np.array([[1, 0, 0], [-1, 0, 0], [0, 1, 0], [0, -1, 0], [0, 0, 1], [0, 0, -1]], float)
        tetra = np.array([[1, 1, 1], [1, -1, -1], [-1, 1, -1], [-1, -1, 1]], float)
        line = np.array([[0, 0, 0], [0, 0, 1.2], [0, 0, -1.2]], float)
        check(np.allclose(np.abs(M.main_axes(octahedron)), np.eye(3))
              and np.allclose(np.abs(M.main_axes(tetra)), np.eye(3))
              and np.allclose(np.abs(M.main_axes(line)[0]), [0, 0, 1])
              and np.allclose(np.abs(M.main_axes(line)[1:]), np.eye(3)[:2]),
              "equal spreads take the world axes, so every machine picks the same thumbnail view")
        r = build("ammonia borane", "lone_pairs")
        check(r.ok and r.details["unusual_bonds"] == ["dative"] and r.details["lone_pairs"] == {}
              and r.details["bond_orders"] == [1] * 7,
              "a dative bond (3D record) is one stick, reported, and its atoms get no lone pairs")
        r = build("unobtainium")
        check(not r.ok and "no compound named" in r.reason, "an unknown compound -> can't build")

        # The builder route
        mol_route = routing.routes_for("model").get("builder:molecule", "")
        check("PubChem" in mol_route and "Options: lone_pairs" in mol_route
              and "builder:molecule" not in routing.routes_for("texture") and builders.get("builder:molecule"),
              "the molecule builder is offered as a model route, with its options")
        lab = tiny_lab()
        lab_path = tmp / "tiny_lab_output.json"
        reqs = {(r.kind, r.key): r for r in audit.audit_lab(audit.load_lab(lab_path))}
        helix = reqs[("model", "dnahelixprefab")]
        base = {"name": "dnaHelixPrefab", "kind": "model", "description": "d", "search_keywords": ["a", "b"],
                "form": "structure", "route": "builder:molecule", "reason": "r"}
        try:
            with routing.routing_scope([helix]):
                routing.LabAssetPlan.model_validate({"assets": [{**base, "builder_options": ["wireframe"]}]})
            check(False, "a builder route without its input, or with an unknown option, is refused")
        except lib.ValidationError as exc:
            check("needs builder_input" in str(exc) and "no option 'wireframe'" in str(exc),
                  "a builder route without its input, or with an unknown option, is refused")
        with routing.routing_scope([helix]):
            plain = routing.LabAssetPlan.model_validate({"assets": [{
                **base, "route": "search", "form": "object", "builder_input": "x", "builder_options": ["y"]}]})
        check(plain.assets[0].builder_input is None and plain.assets[0].builder_options == [],
              "builder fields are dropped from a route that isn't a builder")

        # build_assets.py: plan -> build -> save -> found by name next time
        out = tmp / "prov_out6"
        library_path = str(tmp / "libMol")

        def run(mod, *args, call_fn=None):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
                if mod is provision_lab:
                    code = mod.main(list(args), call_fn=call_fn, output_root=out)
                else:
                    code = mod.main(list(args))
            return code, buf.getvalue()

        plan = {"dnaHelixPrefab": {"route": "builder:molecule", "form": "structure", "builder_input": "methane",
                                   "builder_options": ["lone_pairs"]},
                "dnaDoubleHelixPrefab": {"same_as": "dnaHelixPrefab"},
                "summaryPanelPrefab": {"route": "builder:molecule", "form": "structure",
                                       "builder_input": "unobtainium"}}
        code, text = run(provision_lab, str(lab_path), "--dry-run", "--no-reuse", "--library", library_path,
                         call_fn=fake_router(plan))
        run_dir = max(out.glob("*"), key=os.path.getmtime)
        check(code == 0 and "builder:molecule" in text and "'methane' [lone_pairs]" in text,
              "a dry run routes an asset to the builder and prints its input and options")
        code, text = run(build_assets, str(run_dir), "--only", "nothere")
        check(code == 2, "build_assets: --only with an asset not routed to a builder -> exit 2")
        code, text = run(build_assets, str(run_dir), "--save", "--library", library_path)
        res = json.loads((run_dir / "build_results.json").read_text(encoding="utf-8"))
        by = {a["name"]: a for a in res["assets"]}
        check(code == 1 and res["counts"] == {"assets": 2, "built": 1, "failed": 1, "saved": 1}
              and (run_dir / "built" / "dnaHelixPrefab" / "model.glb").is_file()
              and by["dnaHelixPrefab"]["files"]["model"] == "built/dnaHelixPrefab/model.glb"
              and "FAILED" in text and "no compound named" in by["summaryPanelPrefab"]["reason"],
              "build_assets builds what the plan routed to a builder, records failures, exit 1 if any")
        entry = lib.LocalFolderStore(tmp / "libMol").get("pubchem_297")
        check(by["dnaHelixPrefab"]["saved"] == {"asset_id": "pubchem_297", "added": False, "replaced": False,
                                                "aliases": ["dnaHelixPrefab", "dnaDoubleHelixPrefab"]}
              and {"dnaHelixPrefab", "dnaDoubleHelixPrefab"} <= set(entry.aliases),
              "--save adds the lab's names (and the merged one) as aliases of the entry already there")
        store6 = lib.LocalFolderStore(tmp / "libMol")
        def set_entry(**fields):
            st = lib.LocalFolderStore(tmp / "libMol")
            e = st.get("pubchem_297")
            prov = {k: v for k, v in fields.items() if k in ("builder", "builder_version", "notes")}
            rest = {k: v for k, v in fields.items() if k not in prov}
            st.put(e.model_copy(update={"provenance": e.provenance.model_copy(update=prov), **rest}))

        def save_again():
            code, _ = run(build_assets, str(run_dir), "--save", "--library", library_path, "--only", "dnaHelixPrefab")
            res = json.loads((run_dir / "build_results.json").read_text(encoding="utf-8"))
            return code, res["assets"][0], lib.LocalFolderStore(tmp / "libMol").get("pubchem_297")

        set_entry(builder_version=1, name="methane_old_name")
        code, a, entry = save_again()
        check(code == 0 and a["saved"]["replaced"] and entry.provenance.builder_version == M.VERSION
              and entry.provenance.builder == "molecule" and entry.name == "methane_molecule"
              and {"dnaHelixPrefab", "dnaDoubleHelixPrefab", "methane_old_name"} <= set(entry.aliases),
              "an entry made by an older builder version is replaced, keeping its aliases and old name")
        set_entry(builder=None, builder_version=None)
        code, a, entry = save_again()
        check(a["saved"]["replaced"] and entry.provenance.builder_version == M.VERSION,
              "an entry saved before versions were recorded counts as older")
        set_entry(builder_version=M.VERSION + 1)
        code, a, entry = save_again()
        check(not a["saved"]["replaced"] and entry.provenance.builder_version == M.VERSION + 1
              and "a newer builder version" in " ".join(a["save_notes"]),
              "an entry from a newer builder version is kept, with a note")
        set_entry(builder_version=1, review="reviewed")
        code, a, entry = save_again()
        check(not a["saved"]["replaced"] and entry.review == "reviewed" and entry.provenance.builder_version == 1
              and "a reviewer reviewed it" in " ".join(a["save_notes"]),
              "a reviewed entry is never replaced, with a note")
        set_entry(builder_version=M.VERSION, review="auto")
        code, a, entry = save_again()
        check(not a["saved"]["replaced"] and "save_notes" not in a,
              "an entry from this builder version just gains aliases, silently")
        twin_manifest = tmp / "twins" / MANIFEST_NAME
        twin_manifest.parent.mkdir()
        twin_plan = {"route": "builder:molecule", "builder_input": "methane", "builder_options": []}
        twin_manifest.write_text(json.dumps({"tool": "provision_lab", "assets": [
            {"name": n, "kind": "model", "status": "planned", "plan": twin_plan}
            for n in ("CO2 Prefab", "co2_prefab")]}), encoding="utf-8")
        code, _ = run(build_assets, str(twin_manifest.parent))
        twins = json.loads((twin_manifest.parent / "build_results.json").read_text(encoding="utf-8"))
        check(code == 0 and [a["files"]["model"] for a in twins["assets"]]
              == ["built/CO2_Prefab/model.glb", "built/co2_prefab_2/model.glb"]
              and all((twin_manifest.parent / a["files"]["model"]).is_file() for a in twins["assets"]),
              "two names that make the same folder (ignoring case) get folders of their own")
        stale_dir = run_dir / "built" / "summaryPanelPrefab"
        stale_dir.mkdir(parents=True, exist_ok=True)
        (stale_dir / "model.glb").write_bytes(b"old")
        failed = build_assets.build_one({"name": "summaryPanelPrefab", "kind": "model", "merged_names": [],
                                         "plan": {"route": "builder:molecule", "builder_input": "unobtainium"}},
                                        run_dir / "built")
        check(not failed["ok"] and not stale_dir.exists(),
              "a failed rebuild leaves no earlier files behind")
        saved_defaults = builders.DEFAULT_BUILDERS
        builders._defaults_loaded, builders.DEFAULT_BUILDERS = False, ("no_such_builder_module",)
        try:
            builders.registry()
            check(False, "a default builder that fails to import is retried on the next call")
        except ImportError:
            builders.DEFAULT_BUILDERS = saved_defaults
            check(builders.get("molecule") is not None and builders._defaults_loaded,
                  "a default builder that fails to import is retried on the next call")
        finally:
            builders.DEFAULT_BUILDERS = saved_defaults
        code, text = run(provision_lab, str(lab_path), "--dry-run", "--no-reuse", "--library", library_path,
                         call_fn=fake_router({}))
        m = json.loads(next(max(out.glob("*"), key=os.path.getmtime).glob(MANIFEST_NAME)).read_text(encoding="utf-8"))
        a = {x["name"]: x for x in m["assets"]}
        check(a["dnaHelixPrefab"]["status"] == "available" and a["dnaHelixPrefab"]["library"]["asset_id"]
              == "pubchem_297" and a["dnaDoubleHelixPrefab"]["status"] == "available",
              "the next dry run finds the built molecule by the lab's names")
    finally:
        srv.close()
        M.PUBCHEM, M.USE_RDKIT = saved


MANIFEST_NAME = "provisioning_manifest.json"


# ── Part 7 ────────────────────────────────────────────────────────────


class Routes:
    """A mock HTTP server answering by path and query: ``routes[(path, frozenset(query))]``
    or ``routes[path]`` (any query) -> (status, bytes)."""

    def __init__(self):
        self.routes: dict = {}
        self.hits: list[str] = []
        self.headers: list[tuple[str, dict]] = []   # (path, request headers)
        outer = self
        from urllib.parse import parse_qsl, urlsplit

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                outer.hits.append(self.path)
                outer.headers.append((self.path, {k.lower(): v for k, v in self.headers.items()}))
                u = urlsplit(self.path)
                from urllib.parse import unquote
                path = unquote(u.path)
                q = frozenset(parse_qsl(u.query))
                hit = outer.routes.get((path, q), outer.routes.get(path))
                status, body = hit if hit else (404, b"{}")
                self.send_response(status)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.base = f"http://127.0.0.1:{self.httpd.server_port}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def json(self, path, data, query=None, status=200):
        key = (path, frozenset(query.items())) if query is not None else path
        self.routes[key] = (status, json.dumps(data).encode())

    def file(self, path, body, status=200):
        self.routes[path] = (status, body)

    def close(self):
        self.httpd.shutdown()


def part7(tmp: Path) -> None:
    print("Part 7: search (#110), against mock Poly Haven, GitHub, NASA, ambientCG, Poly Pizza, Smithsonian")
    try:
        import trimesh
    except ImportError:
        check(False, "Part 7 needs the project venv (trimesh)")
        return
    import search_assets as S
    import sources as src

    srv = Routes()
    saved = (src.POLYHAVEN_API, src.GITHUB_API, src.GITHUB_RAW, src.GITHUB_MEDIA, src.AMBIENTCG_API,
             src.POLYPIZZA_API, src.POLYPIZZA_HOSTS, src.SMITHSONIAN_API, lib.MAX_MODEL_TRIANGLES)
    S.ENV_FILE = None   # the user's .env keys would turn on Poly Pizza and the Smithsonian
    saved_key = os.environ.pop(src.POLYPIZZA_KEY_ENV, None)
    saved_si_key = os.environ.pop(src.SMITHSONIAN_KEY_ENV, None)
    src.SMITHSONIAN_API = srv.base + "/si"
    src.POLYHAVEN_API, src.GITHUB_API = srv.base + "/ph", srv.base + "/gh"
    src.AMBIENTCG_API = srv.base + "/acg"
    src.POLYPIZZA_API, src.POLYPIZZA_HOSTS = srv.base + "/pp", ("127.0.0.1",)
    src.GITHUB_RAW, src.GITHUB_MEDIA = srv.base + "/raw", srv.base + "/media"
    src.SOURCES["polyhaven"].__init__()
    src.SOURCES["nasa"].__init__()

    def glb(extents, triangles_x=1):
        mesh = trimesh.creation.box(extents=extents)
        if triangles_x > 1:
            mesh = trimesh.creation.icosphere(subdivisions=triangles_x)
        return trimesh.Scene(mesh).export(file_type="glb")

    # Poly Haven: two models and two textures
    heart = trimesh.Scene(trimesh.creation.icosphere(subdivisions=2, radius=3.0))
    gltf = heart.export(file_type="gltf")   # model.gltf + gltf_buffer_*.bin
    for name, body in gltf.items():
        srv.file(f"/cdn/human_heart/{name}", body)
    srv.json("/ph/assets", {
        "human_heart": {"name": "Human Heart", "tags": ["anatomy", "heart", "organ"], "categories": ["props"],
                        "authors": {"Jane Doe": "All"}, "thumbnail_url": srv.base + "/thumb/human_heart.png"},
        "heart_shaped_box": {"name": "Heart Shaped Box", "tags": ["box", "valentine"], "authors": {"A": "All"},
                             "thumbnail_url": srv.base + "/thumb/heart_shaped_box.png"},
        "office_chair": {"name": "Office Chair", "tags": ["chair", "furniture"], "authors": {"B": "All"},
                         "thumbnail_url": srv.base + "/thumb/office_chair.png"}},
        query={"type": "models", "t": "models"})
    srv.json("/ph/assets", {
        "red_brick": {"name": "Red Brick Wall", "tags": ["brick", "wall", "red"], "authors": {"C": "All"},
                      "thumbnail_url": srv.base + "/thumb/red_brick.png"}},
        query={"type": "textures", "t": "textures"})
    srv.json("/ph/search", {"results": [{"slug": "human_heart", "score": 0.91},
                                        {"slug": "heart_shaped_box", "score": 0.62},
                                        {"slug": "office_chair", "score": 0.2}], "total": 3},
             query={"q": "human heart anatomy", "t": "models", "limit": "15"})
    srv.json("/ph/files/human_heart", {"gltf": {"1k": {"gltf": {
        "url": srv.base + "/cdn/human_heart/model.gltf",
        "include": {n: {"url": srv.base + f"/cdn/human_heart/{n}"} for n in gltf if n != "model.gltf"}}}}})
    srv.file("/cdn/box.glb", glb([1, 1, 1]))
    srv.json("/ph/files/heart_shaped_box", {"gltf": {"1k": {"gltf": {"url": srv.base + "/cdn/box.glb",
                                                                    "include": {}}}}})
    srv.file("/cdn/brick.jpg", jpeg_bytes(3000, 1500, (180, 40, 30)))
    srv.json("/ph/files/red_brick", {"Diffuse": {"4k": {"jpg": {"url": srv.base + "/cdn/brick.jpg"}}},
                                     "nor_gl": {"4k": {"jpg": {"url": srv.base + "/cdn/none.jpg"}}}})
    for slug in ("human_heart", "heart_shaped_box", "office_chair", "red_brick"):
        srv.file(f"/thumb/{slug}.png", png_bytes())
    # NASA: the tree, a GLB stored with Git LFS, and its picture
    srv.json("/gh/repos/nasa/NASA-3D-Resources/git/trees/master", {"tree": [
        {"path": "3D Models/Saturn V/Saturn V.glb", "type": "blob", "size": 2000},
        {"path": "3D Models/Saturn V/Saturn V.png", "type": "blob"},
        {"path": "3D Models/Mars Rover/rover.obj", "type": "blob"},
        {"path": "README.md", "type": "blob"}], "truncated": False}, query={"recursive": "1"})
    srv.file("/raw/nasa/NASA-3D-Resources/master/3D Models/Saturn V/Saturn V.glb",
             b"version https://git-lfs.github.com/spec/v1\noid sha256:abc\nsize 2000\n")
    srv.file("/media/nasa/NASA-3D-Resources/master/3D Models/Saturn V/Saturn V.glb", glb([0.4, 0.4, 4.0]))
    srv.file("/raw/nasa/NASA-3D-Resources/master/3D Models/Saturn V/Saturn V.png", png_bytes())

    # ambientCG: the reply shape of /api/v3/assets (2026-11-19), and a zip of maps
    import zipfile as _zip
    buf = io.BytesIO()
    with _zip.ZipFile(buf, "w") as z:
        z.writestr("Bricks090_2K-JPG_NormalGL.jpg", jpeg_bytes(64, 64, (128, 128, 255)))
        z.writestr("Bricks090_2K-JPG_Color.jpg", jpeg_bytes(96, 48, (170, 60, 40)))
        z.writestr("../evil_Color.txt", b"not read")
    srv.file("/acg/get", buf.getvalue())
    srv.file("/thumb/Bricks090.png", png_bytes())
    srv.json("/acg/assets", {"totalResults": 2, "nextPageHttp": None, "assets": [
        {"id": "Bricks090", "title": "Bricks 090", "tags": ["brick", "red", "wall"],
         "url": "https://ambientcg.com/a/Bricks090",
         "downloads": [{"attributes": "1K-JPG", "extension": "zip", "url": srv.base + "/acg/get?file=x1", "size": 9},
                       {"attributes": "2K-JPG", "extension": "zip", "url": srv.base + "/acg/get?file=x2", "size": 34},
                       {"attributes": "8K-PNG", "extension": "zip", "url": srv.base + "/acg/huge", "size": 10 ** 9}],
         "thumbnails": {"64-PNG": "x", "256-PNG": srv.base + "/thumb/Bricks090.png"},
         "maps": ["color", "displacement", "normal", "roughness"], "dimensions": {"width": 280, "height": 280}},
        {"id": "BrickDecal001", "title": "Brick Decal", "tags": ["brick"], "url": "u",
         "downloads": [{"attributes": "1K-PNG", "extension": "zip", "url": "u", "size": 1}],
         "thumbnails": {}, "maps": ["opacity"]}]})

    # Poly Pizza: the /search/{keyword} reply shape of the v1.1 spec
    srv.file("/static/heart.glb", glb([1, 2, 1]))
    srv.file("/static/heart.webp", png_bytes())
    pp_model = lambda **kw: {"ID": "x", "Title": "t", "Attribution": "a", "Thumbnail": srv.base + "/static/heart.webp",  # noqa: E731
                             "Download": srv.base + "/static/heart.glb", "Tri Count": 900,
                             "Creator": {"Username": "drx", "DPURL": ""}, "Category": "Objects",
                             "Tags": ["heart"], "Licence": "CC-BY 3.0", "Animated": False, **kw}
    srv.json("/pp/search/heart", {"total": 3, "results": [
        pp_model(ID="H1", Title="Anatomical Heart", Tags=["heart", "anatomy", "organ"],
                 Attribution='"Anatomical Heart" by drx, https://poly.pizza/m/H1. Licence at https://creativecommons.org/licenses/by/3.0'),
        pp_model(ID="H2", Title="Heart Emoji", Licence="CC0 1.0", **{"Tri Count": 10 ** 6}),
        pp_model(ID="H3", Title="Heart Pillow", Licence="CC-BY-NC 4.0")]})

    # Smithsonian: the /search reply shape (2026-11-23 sample): 3d_voyager media with resources
    def si_media(vid, files, access="CC0"):
        return {"id": f"3d_package:{vid}", "type": "3d_voyager", "voyagerId": f"3d_package:{vid}",
                "usage": {"access": access, "text": "Thanks to a sponsor."},
                "thumbnail": srv.base + f"/3d/{vid}/thumb.jpg",
                "resources": [{"url": srv.base + f"/3d/{vid}/{name}", "filename": name, "category": "Low Resolution",
                               "attributes": [{"MODEL_FILE_TYPE": kind, "DRACO_COMPRESSED": draco}, {"FILE_SIZE": size}]}
                              for name, kind, draco, size in files]}
    def si_row(title, media):
        return {"id": "ld1-" + title, "title": title, "unitCode": "NMNH", "type": "edanmdm",
                "content": {"freetext": {"notes": [{"label": "Description", "content": f"A scan of a {title}."}]},
                            "indexedStructured": {"topic": ["Anatomy"], "object_type": ["specimen"],
                                                  "online_media_type": ["Images"]},
                            "descriptiveNonRepeating": {"record_link": f"https://collections.si.edu/{title}",
                                                        "data_source": "NMNH - Anthropology",
                                                        "online_media": {"media": [
                                                            {"type": "Images", "usage": {"access": "CC0"}}, media]}}}}
    srv.json("/si/search", {"status": 200, "response": {"rowCount": 3, "rows": [
        si_row("Heart Specimen", si_media("big", [("heart-150k-4096-gltf_std.zip", "GLTF", False, 6),
                                                  ("heart-100k-2048_std_draco.glb", "GLB", True, 1),
                                                  ("heart-150k-4096_std.glb", "GLB", False, 8)])),
        si_row("Human Heart Model", si_media("small", [("model-40k-2048_std.glb", "GLB", False, 3),
                                                       ("model-40k-2048_std_draco.glb", "GLB", True, 1)])),
        si_row("Ritual ewer (<em>gong</em>) &amp; heart", si_media("ewer", [("e-10k-1024_std.glb", "GLB", False, 1)])),
        si_row("Heart Drawing", si_media("nc", [("d-10k-1024_std.glb", "GLB", False, 1)],
                                         access="Usage conditions apply"))]}})
    srv.file("/3d/small/model-40k-2048_std.glb", glb([1, 1, 2]))
    for vid in ("big", "small", "nc", "ewer"):
        srv.file(f"/3d/{vid}/thumb.jpg", jpeg_bytes(32, 32))
    srv.routes["/si-broken/search"] = (500, b"{}")

    # A plan with four search assets (one merged duplicate)
    run_dir = tmp / "search_run"
    run_dir.mkdir()
    def planned(name, kind, keywords, description, form="object", status="planned", same_as=None):
        plan = {"route": "search", "form": form, "description": description, "search_keywords": keywords,
                "must_be_right": ["four chambers"] if name == "heartPrefab" else []}
        if same_as:
            plan["same_as"] = same_as
        return {"name": name, "kind": kind, "status": status, "plan": plan}
    (run_dir / MANIFEST_NAME).write_text(json.dumps({"tool": "provision_lab", "assets": [
        planned("heartPrefab", "model", ["human heart anatomy"], "A human heart seen from the front", "organism"),
        planned("heartModel2", "model", ["heart"], "same", status="merged", same_as="heartPrefab"),
        planned("brickTexture", "texture", ["red brick"], "A red brick wall surface", "real_surface"),
        planned("rocketPrefab", "model", ["saturn v rocket"], "The Saturn V rocket"),
        planned("unicornPrefab", "model", ["unicorn"], "A unicorn")]}), encoding="utf-8")

    fits = {"Human Heart", "Red Brick Wall", "Saturn V", "Bricks 090", "Anatomical Heart", "Human Heart Model",
            "Heart Specimen"}
    seen = {"calls": 0, "prompts": []}

    def ranker(response_model, messages, max_retries):
        seen["calls"] += 1
        content = messages[0]["content"]
        if response_model is S.SimplifiedCheck:   # the look at a simplified model (#113)
            seen.setdefault("checks", []).append(content)
            return response_model.model_validate({"still_fits": seen.get("still_fits", True),
                                                  "reason": "the shape survived" if seen.get("still_fits", True)
                                                  else "it melted"})
        seen["prompts"].append(content)
        names = [re.match(r"Candidate (\d+): (.+?) \(from", c).groups() for c in content
                 if isinstance(c, str) and c.startswith("Candidate ")]
        order = sorted(names, key=lambda x: (x[1] not in fits, int(x[0])))
        return response_model.model_validate({"ranking": [
            {"number": int(n), "fits": nm in fits, "reason": "test"} for n, nm in order]})

    def run(*args, call_fn=ranker):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            code = S.main([str(run_dir), *args], call_fn=call_fn)
        res = json.loads((run_dir / "search_results.json").read_text(encoding="utf-8"))
        return code, buf.getvalue(), {a["name"]: a for a in res["assets"]}, res

    try:
        # filters and ranking checks (units)
        c = lambda **kw: src.Candidate(**{"source": "x", "id": "i", "kind": "model", "name": "n",  # noqa: E731
                                          "page_url": "u", "thumbnail_url": None, "license": "CC0-1.0",
                                          "format": "glb", **kw})
        kept, dropped = S.filter_candidates([c(id="a"), c(id="b", license="CC-BY-NC-4.0"),
                                             c(id="c", license="CC-BY-4.0"), c(id="d", format="fbx"),
                                             c(id="e", triangles=10 ** 6)], "model")
        kept, dropped = S.filter_candidates([c(id="a"), c(id="b", license="CC-BY-NC-4.0"),
                                             c(id="c", license="CC-BY-4.0"), c(id="d", format="fbx"),
                                             c(id="e", triangles=10 ** 6), c(id="f", triangles=120_000)], "model")
        check([k.id for k in kept] == ["a", "f"] and dropped == {"license": ["x:b"], "license_without_author": ["x:c"],
                                                                  "format": ["x:d"], "too_many_triangles": ["x:e"]},
              "dropped and counted: license, format, and over 10x the triangle budget; a model a few times over is kept")
        check(src.query_terms(["human heart anatomy", "red blood cell"])
              == (["human heart anatomy", "red blood cell"], ["blood", "heart", "cell", "red"]),
              "literal-match sources try the phrases, then each meaningful word alone (not 'human', 'anatomy')")
        try:
            with S.ranking_scope(3):
                S.CandidateRanking.model_validate({"ranking": [{"number": 1, "fits": True, "reason": "r"},
                                                               {"number": 1, "fits": False, "reason": ""},
                                                               {"number": 7, "fits": False, "reason": "r"}]})
            check(False, "a bad ranking is refused with every problem at once")
        except lib.ValidationError as exc:
            m = str(exc)
            check(all(x in m for x in ("ranked more than once", "wasn't shown", "reason is empty",
                                       "aren't ranked: 2, 3")),
                  "a bad ranking is refused with every problem at once")

        code, text, by, res = run()
        h = by["heartPrefab"]
        check(code == 1 and h["status"] == "found" and h["chosen"] == {"rank": 1, "by": "auto"}
              and h["ranked"][0]["name"] == "Human Heart" and h["ranked"][0]["license"] == "CC0-1.0"
              and h["ranked"][0]["author"] == "Jane Doe" and h["ranked"][1]["fits"] is False
              and h["dropped"] == {"text_mismatch": 1} and h["merged_names"] == ["heartModel2"],
              "the heart: collected, the mismatch dropped, ranked by the vision call, rank 1 auto-picked")
        prompt = seen["prompts"][0]
        check(sum(isinstance(p, Path) for p in prompt) == 2 and "four chambers" in prompt[0]
              and all(p.suffix == ".png" and p.is_file() for p in prompt if isinstance(p, Path)),
              "the ranking call sees the description, the must-be-right facts and each thumbnail")
        model = trimesh.load(run_dir / h["files"]["model"], force="scene")
        check(abs(max(model.extents) - 1.0) < 1e-6 and (run_dir / h["files"]["thumbnail"]).is_file()
              and "converted from glTF to GLB" in h["entry"]["provenance"]["modifications"]
              and h["entry"]["provenance"]["license"] == "CC0-1.0" and h["entry"]["triangles"] == 320,
              "the chosen glTF (with its buffers) is converted to a centered unit-cube GLB, provenance kept")
        b, r = by["brickTexture"], by["rocketPrefab"]
        check(b["status"] == "found" and b["entry"]["pixels"] == [2048, 1024] and b["entry"]["mapping"] == "tileable",
              "a texture: its color map, resized to 2048 px, as JPG")
        check(r["status"] == "found" and r["ranked"][0]["source"] == "nasa"
              and r["entry"]["provenance"]["license"] == "public-domain"
              and trimesh.load(run_dir / r["files"]["model"], force="scene").extents.max() > 0.99,
              "a NASA model stored with Git LFS is fetched from the LFS media host")
        u = by["unicornPrefab"]
        check(u["status"] == "no_match" and "no usable candidate" in u["reason"] and "_files" not in u
              and "  NO MATCH unicornPrefab" in text and res["counts"]["found"] == 3,
              "nothing found -> no match, left for the composite builder or a reviewer")

        calls = seen["calls"]
        code, text, by, res = run()
        check(seen["calls"] == calls and "searching 0 of 4" in text and by["heartPrefab"]["status"] == "found",
              "a rerun searches only what isn't decided (resume), with no ranking calls for the rest")
        code, text, by, res = run("--only", "heartPrefab", "--redo", "--no-vision", call_fn=None)
        h = by["heartPrefab"]
        check(h["status"] == "needs_review" and "chosen" not in h and h["ranked"][0]["fits"] is None
              and by["brickTexture"]["status"] == "found",
              "--no-vision ranks by text, picks nothing and leaves it for a reviewer")
        code, text, by, res = run("--choose", "heartPrefab=2", call_fn=None)
        h = by["heartPrefab"]
        check(h["status"] == "found" and h["chosen"] == {"rank": 2, "by": "reviewer"}
              and h["entry"]["provenance"]["record_id"] == h["ranked"][1]["id"] and seen["calls"] == calls,
              "--choose takes a candidate from the saved ranking, with no new search or call")
        code, text, _, _ = run("--choose", "nothing=1", call_fn=None)
        check(code == 2, "--choose for an asset with no saved ranking -> exit 2")
        kept_glb = run_dir / h["files"]["model"]
        before = kept_glb.read_bytes()
        import normalize as norm
        real_available = norm.simplify_available
        no_pymeshlab = lambda: "pymeshlab isn't installed (a test)"  # noqa: E731
        lib.MAX_MODEL_TRIANGLES = 100   # the 320-triangle heart (rank 1) now fails its check
        norm.simplify_available = no_pymeshlab   # ...as it can't be simplified on this machine
        try:
            code, text, by, res = run("--choose", "heartPrefab=1", call_fn=None)
        finally:
            lib.MAX_MODEL_TRIANGLES = saved[-1]
            norm.simplify_available = real_available
        h = by["heartPrefab"]
        check(h["status"] == "found" and h["chosen"]["by"] == "reviewer" and "choose_error" in h
              and kept_glb.is_file() and kept_glb.read_bytes() == before
              and not list((run_dir / "found").glob(".*.new")),
              "a failed --choose keeps the earlier pick and its files (built in a staging folder)")
        import pathlib
        real_rename = pathlib.Path.rename

        def locked(self, target):
            if pathlib.Path(target).name.endswith(".old"):
                raise PermissionError("model.glb is open in another program")
            return real_rename(self, target)
        pathlib.Path.rename = locked
        try:
            code, text, by, res = run("--choose", "heartPrefab=1", call_fn=None)
        finally:
            pathlib.Path.rename = real_rename
        h = by["heartPrefab"]
        check("PermissionError" in h["choose_error"] and kept_glb.read_bytes() == before
              and all((run_dir / f).is_file() for f in h["files"].values())
              and not list((run_dir / "found").glob(".*")),
              "an earlier pick that can't be moved aside (a file open) stays whole; nothing half-swapped")
        code, text, by, res = run("--choose", "heartPrefab=2", call_fn=None)
        check(by["heartPrefab"]["status"] == "found" and "choose_error" not in by["heartPrefab"],
              "a later successful --choose drops the earlier choose_error")
        later = lib.LocalFolderStore(tmp / "libLater", create=True)
        code, text, by, res = run("--save", "--library", str(tmp / "libLater"), call_fn=None)
        later = lib.LocalFolderStore(tmp / "libLater")
        check("searching 0 of" in text and by["heartPrefab"]["saved"]["added"]
              and by["brickTexture"]["saved"]["added"] and len(later.entries()) == 3
              and {"heartPrefab", "heartModel2"} <= set(later.get(by["heartPrefab"]["saved"]["asset_id"]).aliases),
              "--save on a later run stores what earlier runs found (from found/), with no new search")
        rev = lib.LocalFolderStore(tmp / "libLater").identity()["revision"]
        code, text, by, res = run("--save", "--library", str(tmp / "libLater"), call_fn=None)
        check(lib.LocalFolderStore(tmp / "libLater").identity()["revision"] == rev and "  found" not in text,
              "saving again writes nothing for what was already saved")

        saved_budget = lib.MAX_MODEL_TRIANGLES
        lib.MAX_MODEL_TRIANGLES = 100
        norm.simplify_available = no_pymeshlab
        try:
            code, text, by, res = run("--only", "heartPrefab", "--redo")
        finally:
            lib.MAX_MODEL_TRIANGLES = saved_budget
            norm.simplify_available = real_available
        h = by["heartPrefab"]
        check(h["status"] == "needs_simplifying" and h["pending"] == {"rank": 1} and h["fetch_errors"][0]["over_budget"]
              and "a rerun with pymeshlab" in h["reason"] and "SIMPLIFY" in text,
              "without pymeshlab, the best match over the triangle budget is kept for simplifying, not failed")

        # The simplify step (#113): pymeshlab installed, the same 100-triangle budget.
        found_glb = run_dir / "found" / "heartPrefab" / lib.ROLE_FILES["model"]
        calls, hits = seen["calls"], len(srv.hits)
        lib.MAX_MODEL_TRIANGLES = 100
        try:
            code, text, by, res = run("--only", "heartPrefab")
        finally:
            lib.MAX_MODEL_TRIANGLES = saved_budget
        h = by["heartPrefab"]
        mods = h.get("entry", {}).get("provenance", {}).get("modifications", [])
        check(h["status"] == "found" and h["chosen"] == {"rank": 1, "by": "auto"}
              and h["simplified"]["from"] == 320 and h["simplified"]["to"] <= 100
              and h["entry"]["triangles"] == h["simplified"]["to"]
              and h["simplified"]["check"] == {"by": "vision", "still_fits": True, "reason": "the shape survived"}
              and (run_dir / h["simplified"]["render"]).is_file()
              and any(m.startswith("simplified from 320 to") for m in mods)
              and "picked again" in text and "simplified 320 ->" in text
              and seen["calls"] == calls + 1 and "pending" not in h and "fetch_errors" not in h
              and not any("/ph/search" in x or "/ph/assets" in x for x in srv.hits[hits:]),
              "a rerun simplifies what was left over the budget, from the saved ranking: one vision check, no search")
        prompt = seen["checks"][-1]
        check(any(isinstance(x, str) and "from 320 to" in x and "must be right" in x for x in prompt)
              and sum(isinstance(x, Path) for x in prompt) == 2,
              "the check sees the asset, the triangle counts, the source's picture and the render")
        glb_info = __import__("bundle").inspect_glb(found_glb.read_bytes())
        check(glb_info[0]["triangles"] <= 100 and not glb_info[1],
              "the simplified GLB passes the headset validator's reader, within the budget")
        before = found_glb.read_bytes()
        seen["still_fits"] = False
        lib.MAX_MODEL_TRIANGLES = 100
        try:
            code, text, by, res = run("--only", "heartPrefab", "--redo")
        finally:
            lib.MAX_MODEL_TRIANGLES = saved_budget
            seen["still_fits"] = True
        h = by["heartPrefab"]
        check(h["status"] == "failed" and found_glb.read_bytes() == before
              and all("no longer looks right: it melted" in t["error"] for t in h["fetch_errors"])
              and len(h["simplify_checks"]) == len(h["fetch_errors"])
              and not any(c["still_fits"] for c in h["simplify_checks"]),
              "a simplified model the check refuses fails that candidate; the earlier files stay")
        calls = seen["calls"]
        lib.MAX_MODEL_TRIANGLES = 100
        try:
            code, text, by, res = run("--choose", "heartPrefab=1", call_fn=None)
        finally:
            lib.MAX_MODEL_TRIANGLES = saved_budget
        h = by["heartPrefab"]
        check(h["status"] == "found" and h["simplified"]["check"] == {"by": "reviewer"}
              and h["simplified"]["to"] <= 100 and seen["calls"] == calls,
              "a reviewer's --choose of a model over the budget is simplified, with no vision check")

        acg = src.SOURCES["ambientcg"].search(["red brick"], "texture")
        check([c.id for c in acg] == ["Bricks090"] and acg[0].format == "jpg" and acg[0].mapping == "tileable"
              and "Created using Bricks 090 from ambientCG.com" in acg[0].notes
              and src.SOURCES["ambientcg"].search(["red brick"], "model") == [],
              "ambientCG: materials with a color map, the 2K JPG zip, its credit line; textures only")
        code, text, by, res = run("--only", "brickTexture", "--redo", "--sources", "ambientcg")
        b = by["brickTexture"]
        check(b["status"] == "found" and b["ranked"][0]["source"] == "ambientcg" and b["entry"]["pixels"] == [96, 48]
              and b["entry"]["mapping"] == "tileable" and not (run_dir / "evil_Color.txt").exists()
              and "/acg/huge" not in " ".join(srv.hits) and "/acg/get?file=x2" in srv.hits,
              "ambientCG: only the color map is read out of the 2K zip (nothing extracted, no 8K download)")

        code, text, _, _ = run("--only", "heartPrefab", "--redo", "--sources", "polypizza")
        check(code == 2 and "POLY_PIZZA_API_KEY" in text, "Poly Pizza named without a key -> exit 2")
        code, text, _, _ = run("--only", "heartPrefab", "--redo", "--no-vision", call_fn=None)
        check("note: skipping polypizza: no API key" in text, "by default, Poly Pizza without a key is skipped with a note")
        os.environ[src.POLYPIZZA_KEY_ENV] = "test-key"
        check(src.SOURCES["polypizza"].headers_for("https://evil.example/x.glb") == {}
              and src.SOURCES["polypizza"].headers_for(srv.base + "/pp/x") == {"x-auth-token": "test-key"},
              "the Poly Pizza key goes only to Poly Pizza's own hosts")
        srv.headers.clear()
        code, text, by, res = run("--only", "heartPrefab", "--redo", "--sources", "polypizza")
        h = by["heartPrefab"]
        sent = {path.split("?")[0]: hd.get("x-auth-token") for path, hd in srv.headers}
        prov = h["entry"]["provenance"] if "entry" in h else {}
        check(h["status"] == "found" and h["dropped"] == {"license": 1, "too_many_triangles": 1}
              and prov.get("license") == "CC-BY-3.0" and prov.get("author") == "drx"
              and prov.get("title") == "Anatomical Heart" and "Licence at" in (prov.get("notes") or "")
              and sent.get("/pp/search/heart") == "test-key" and sent.get("/static/heart.glb") == "test-key"
              and sent.get("/static/heart.webp") == "test-key",
              "Poly Pizza: found by the word 'heart' after the phrase found nothing; CC-BY credited, NC and "
              "far-over-budget hits dropped, the key sent")
        os.environ.pop(src.POLYPIZZA_KEY_ENV, None)

        os.environ[src.SMITHSONIAN_KEY_ENV] = "si-secret-key"
        si = {c.name: c for c in src.SOURCES["smithsonian"].search(["human heart anatomy"], "model")}
        check(si["Heart Specimen"].triangles == 150000 and si["Heart Specimen"].download_url.endswith("_std.glb")
              and si["Human Heart Model"].download_url.endswith("model-40k-2048_std.glb")
              and si["Heart Drawing"].license == "Usage conditions apply"
              and "Ritual ewer (gong) & heart" in si
              and si["Human Heart Model"].page_url.endswith("Human Heart Model") and "3d_package:small" in si["Human Heart Model"].id,
              "Smithsonian: 3d_voyager media, the smallest uncompressed GLB, its triangle count from the file name")
        srv.headers.clear()
        code, text, by, res = run("--only", "heartPrefab", "--redo", "--sources", "smithsonian")
        h = by["heartPrefab"]
        paths = [p for p, _ in srv.headers]
        q_sent = [p for p in paths if p.startswith("/si/search")]
        from urllib.parse import parse_qs, urlsplit
        first_q = parse_qs(urlsplit(q_sent[0]).query)["q"][0] if q_sent else ""
        specimen = next((r for r in h["ranked"] if r["name"] == "Heart Specimen"), {})
        check(h["status"] == "found" and h["ranked"][0]["name"] == "Human Heart Model"
              and h["dropped"] == {"license": 1} and specimen.get("needs_simplifying") is True
              and first_q == '(human heart anatomy) AND online_media_type:"3D Models"'
              and not any("heart-150k" in p for p in paths)
              and "query form: fielded" in h["sources"]["smithsonian"]["note"]
              and h["entry"]["provenance"]["license"] == "CC0-1.0"
              and all("api_key=si-secret-key" in p for p in paths if p.startswith("/si/"))
              and not any("si-secret-key" in p for p in paths if not p.startswith("/si/")),
              "Smithsonian: the 3D filter inside the query, CC0 only, a 150k scan that fits kept and marked "
              "for simplifying but never downloaded, the in-budget fit found, the key only on the API")
        code, text, by, res = run("--only", "heartPrefab", "--redo", "--sources", "smithsonian",
                                  "--max-triangles", "200000")
        h = by["heartPrefab"]
        check(h["dropped"] == {"license": 1} and res["max_triangles"] == 200000
              and any(r["name"] == "Heart Specimen" and not r["needs_simplifying"] for r in h["ranked"]),
              "--max-triangles raises the limit for a run (recorded), keeping big scans")
        lib.MAX_MODEL_TRIANGLES = saved[-1]
        src.SMITHSONIAN_API = srv.base + "/si-broken"
        try:
            src.SOURCES["smithsonian"].search(["heart"], "model")
            check(False, "a failed Smithsonian request never shows the key")
        except src.SourceError as exc:
            check("si-secret-key" not in str(exc) and "***" in str(exc) and not isinstance(exc, src.QueryRefused),
                  "a failed Smithsonian request never shows the key; a 500 is not a refused query")
        srv.routes["/si-400/search"] = (400, b"{}")
        src.SMITHSONIAN_API = srv.base + "/si-400"
        try:
            src.SOURCES["smithsonian"]._search("heart", 1, "fielded")
            check(False, "a 400 from the Smithsonian is a refused query")
        except src.QueryRefused:
            check(True, "a 400 from the Smithsonian is a refused query")
        src.SMITHSONIAN_API = srv.base + "/si"
        os.environ.pop(src.SMITHSONIAN_KEY_ENV, None)

        real_prepare = S.prepare

        def boom(*a, **k):
            raise RuntimeError("an unexpected bug")
        S.prepare = boom
        try:
            code, text, by, res = run("--only", "brickTexture", "--redo")
        finally:
            S.prepare = real_prepare
        b = by["brickTexture"]
        check(code == 1 and b["status"] == "failed" and "RuntimeError: an unexpected bug" in b["fetch_errors"][0]["error"],
              "an unexpected error in one candidate fails that candidate, not the run")
        si_src = src.SOURCES["smithsonian"]
        real_search, real_form = si_src._search, si_src._form
        os.environ[src.SMITHSONIAN_KEY_ENV] = "si-secret-key"
        row = si_row("Human Heart Model", si_media("small", [("model-40k-2048_std.glb", "GLB", False, 3)]))

        calls = []

        def fake(behaviour):
            def _search(q, rows, form):
                calls.append((form, q))
                return behaviour(q, form)
            return _search

        def raise_(exc):
            raise exc

        def run_si(behaviour, form=None):
            calls.clear()
            si_src._search, si_src._form = fake(behaviour), form
            try:
                return si_src.search(["human heart anatomy"], "model"), None
            except src.SourceError as exc:
                return None, exc
        try:
            got, _ = run_si(lambda q, form: raise_(src.QueryRefused("HTTP 400")) if form == "fielded" else [row])
            check(got and si_src._form == "fqs" and "refused: fielded" in si_src.note,
                  "a query form the Smithsonian refuses (4xx) falls through to the next")
            got, err = run_si(lambda q, form: raise_(src.QueryRefused("HTTP 400")))
            check(got is None and "every query form failed" in str(err), "every form refused -> an error")
            got, err = run_si(lambda q, form: raise_(src.SourceError("HTTP 503 after retries")))
            check(got is None and len(calls) == 1 and "503" in str(err),
                  "a network failure or 5xx is raised at once, not tried on every form")
            got, _ = run_si(lambda q, form: [] if form == "fielded" else ([row] if form == "plain" else []),
                            form="fielded")
            check(got and si_src._form == "plain" and [f for f, _ in calls][0] == "fielded",
                  "the remembered form goes first, and the others are tried when it finds nothing")
            got, _ = run_si(lambda q, form: [row] if q == "human heart anatomy" else raise_(src.QueryRefused("400")))
            check(got and si_src._form == "fielded" and {f for f, _ in calls} == {"fielded"},
                  "hits a form found before a refusal are kept, and that form is remembered")
        finally:
            si_src._search, si_src._form = real_search, real_form
            os.environ.pop(src.SMITHSONIAN_KEY_ENV, None)
        pick = src.Smithsonian._glb({"resources": [
            {"url": "u/full_std.glb", "filename": "full_std.glb", "attributes": [{"MODEL_FILE_TYPE": "GLB"}]},
            {"url": "u/low-40k-2048_std.glb", "filename": "low-40k-2048_std.glb",
             "attributes": [{"MODEL_FILE_TYPE": "GLB"}, {"FILE_SIZE": 900}]}]})
        check(pick["url"] == "u/low-40k-2048_std.glb", "a GLB with a known size beats one with none")

        class Noted(src.Source):
            name, kinds, note, truncated = "noted", ("model",), "form x", True

            def search(self, queries, kind, limit=src.PER_SOURCE):
                return []
        _, per = S.collect({"name": "a", "kind": "model", "plan": {}}, [Noted()])
        check(per["noted"]["note"] == "form x; the source's listing was cut short",
              "a source's note and the cut-short note are both kept")

        store = lib.LocalFolderStore(tmp / "libSearch", create=True)
        code, text, by, res = run("--only", "heartPrefab", "--redo", "--save", "--library", str(tmp / "libSearch"))
        h = by["heartPrefab"]
        entry = lib.LocalFolderStore(tmp / "libSearch").get("polyhaven_human_heart")
        check(h["saved"]["asset_id"] == "polyhaven_human_heart" and entry is not None
              and {"heartPrefab", "heartModel2"} <= set(entry.aliases)
              and entry.provenance.method == "search" and entry.provenance.page_url.endswith("/a/human_heart")
              and res["library_after"]["entries"] == 1 and not [p for p in lib.check_index(store.index, store.root)
                                                                if p.level == "error"],
              "--save stores the found model with search provenance and the lab's names as aliases")
    finally:
        srv.close()
        S.ENV_FILE = S.HERE.parent.parent / ".env"
        (src.POLYHAVEN_API, src.GITHUB_API, src.GITHUB_RAW, src.GITHUB_MEDIA, src.AMBIENTCG_API,
         src.POLYPIZZA_API, src.POLYPIZZA_HOSTS, src.SMITHSONIAN_API, lib.MAX_MODEL_TRIANGLES) = saved
        for env, value in ((src.POLYPIZZA_KEY_ENV, saved_key), (src.SMITHSONIAN_KEY_ENV, saved_si_key)):
            os.environ.pop(env, None)
            if value is not None:
                os.environ[env] = value
        src.SOURCES["polyhaven"].__init__()
        src.SOURCES["nasa"].__init__()


# ── Part 8 ────────────────────────────────────────────────────────────


def part8(tmp: Path) -> None:
    print("Part 8: the composite builder (#112), with a fake plan and review LLM")
    try:
        import manifold3d  # noqa: F401
        import numpy as np
        import shapely  # noqa: F401
        import skimage  # noqa: F401
        import trimesh
    except ImportError as exc:
        check(False, f"Part 8 needs the project venv ({exc.name})")
        return
    import math

    import build_assets
    import build_composites as BC
    import composite as C
    import render
    import routing
    from pydantic import ValidationError

    def part(name, shape="box", size=(1, 1, 1), **kw):
        return {"name": name, "shape": shape, "size": list(size), "relation": "at", "color": [200, 60, 60], **kw}

    def problems_of(model, raw):
        try:
            model.model_validate(raw)
        except ValidationError as exc:
            return str(exc)
        return ""

    # ── the plan's checks: every problem in one error
    bad = {"design_notes": "", "parts": [
        part("a", relation="on_top_of", target="b"),
        part("b", relation="on_top_of", target="a"),
        part("A"),
        part("c", shape="pyramid"),
        part("d", size=[1, 0, 1]),
        part("e", relation="next_to", target="a"),
        part("f", relation="inside", target="nothing"),
        part("g", relation="inside", target="g"),
        part("h", color=[300, 0, 0], opacity=0),
        part("i", shape="revolve", profile=[[0, 0], [1, 1]]),
        part("j", shape="extrude", outline=[[0, 0], [2, 2], [2, 0], [0, 1]]),
        part("k", shape="sweep", path=[[0, 0, 0]], radius=0),
        part("l", shape="torus", size=[1, 1, 1]),
        part("m", shape="box", bond_between=["a", "m"]),
        part("n", shape="cylinder", bond_between=["a", "zz"]),
        part("o", blend_group="alone"),
        part("p", blend_group="a"), part("q", blend_group="a", blend=3),
        part("r", shape="extrude", outline=[[0, 0], [1, 1], [2, 2]]),
        part("s", shape="sweep", path=[[0, 0, 0], [1, 0, 0]], radius=2),
        part("t", relation="left_of")],
        "cuts": [{"name": "a", "shape": "box", "size": [1, 1, 1], "relation": "at", "remove_from": ["nope"]},
                 {"name": "x", "shape": "box", "size": [1], "relation": "inside", "target": "x"}]}
    text = problems_of(C.CompositePlan, bad)
    wanted = ["two parts are named 'A'", "shape 'pyramid' is not one of", "part 'd': size must be three positive",
              "relation 'next_to' is not one of", "target 'nothing' is not a part", "can't be placed against itself",
              "color must be [r, g, b]", "opacity must be above 0", "a revolve needs a profile of at least 3 points",
              "the outline crosses itself", "a sweep needs a path of at least 2 points", "a sweep needs a radius above 0",
              "a torus's tube thickness", "a connector's shape must be one of", "a connector can't join itself",
              "bond_between names 'zz'", "blend group 'alone' has one part", "has the name of a part",
              "blend must be 0 to 1", "the outline encloses no area", "is as thick as the part's largest side",
              "relation left_of needs a target part", "in a circle", "cut 'a': the name is used twice",
              "remove_from names 'nope'", "cut 'x': size must be three positive", "cut 'x': target 'x' is not a part"]
    missing = [w for w in wanted if w not in text]
    check(not missing and text.count("validation error") == 1,
          f"a plan's problems all come back in one error ({len(wanted)} kinds)"
          + (f"; missing: {missing}" if missing else ""))
    many = {"parts": [part(f"p{i}") for i in range(C.MAX_PARTS + 1)],
            "cuts": [{"name": f"c{i}", "shape": "box", "size": [1, 1, 1], "relation": "at"}
                     for i in range(C.MAX_CUTS + 1)]}
    text = problems_of(C.CompositePlan, many)
    check(f"at most {C.MAX_PARTS}" in text and f"at most {C.MAX_CUTS}" in text and "no parts" in
          problems_of(C.CompositePlan, {"parts": []}), "too many parts or cuts, and no parts, are refused")
    schema = C.CompositePlan.model_json_schema()
    part_schema = schema["$defs"]["CompositePart"]
    check(set(part_schema["required"]) == {"name", "shape", "size", "relation", "color", "opacity"}
          and part_schema["properties"]["shape"]["enum"] == list(C.SHAPES)
          and "discriminator" not in json.dumps(schema) and "additionalProperties" not in json.dumps(schema)
          and "const" not in json.dumps(schema) and list(schema["properties"])[0] == "design_notes",
          "the tool schema is strict and flat: required fields, enums, no discriminator or free-key dict")
    fixed = C.CompositePlan.model_validate({"parts": [part("Left Ventricle"), part(
        "aorta", relation="ON_TOP_OF".lower(), target=" left  ventricle "),
        part("x", blend_group="Heart"), part("y", blend_group="heart", relation="inside", target="x")],
        "cuts": [{"name": "c", "shape": "box", "size": [1, 1, 1], "relation": "inside", "target": "AORTA",
                  "remove_from": ["HEART", "aorta"]}]})
    check(fixed.parts[1].target == "Left Ventricle" and fixed.parts[3].blend_group == "Heart"
          and fixed.cuts[0].target == "aorta" and fixed.cuts[0].remove_from == ["Heart", "aorta"],
          "names are matched ignoring case and spacing and set to the plan's own spelling")

    # ── geometry: every shape, every relation, a connector, a blend group, a cut
    gear = [[math.cos(i * math.pi / 8) * (1 if i % 2 else .7), math.sin(i * math.pi / 8) * (1 if i % 2 else .7)]
            for i in range(16)]
    shapes = C.CompositePlan.model_validate({"design_notes": "one of each", "parts": [
        part("base", "box", (3, .2, 2), color=[120, 120, 120]),
        part("ball", "sphere", (.5, .5, .5), relation="on_top_of", target="base"),
        part("egg", "ellipsoid", (.4, .7, .4), relation="right_of", target="ball"),
        part("can", "cylinder", (.4, .6, .4), relation="left_of", target="ball"),
        part("pill", "capsule", (.3, .8, .3), relation="in_front_of", target="ball", rotation=[0, 0, 30]),
        part("hat", "cone", (.5, .6, .5), relation="on_top_of", target="can"),
        part("ring", "torus", (.9, .15, .9), relation="around", target="ball"),
        part("vase", "revolve", (.5, .8, .5), relation="behind", target="ball", smooth=True,
             profile=[[.2, 0], [.5, .3], [.25, .7], [.35, 1]]),
        part("gear", "extrude", (.6, .6, .15), relation="below", target="base", outline=gear),
        part("arch", "sweep", (1.2, .8, .16), relation="centered_on", target="ball", radius=.08,
             path=[[0, 0, 0], [0, 1, 0], [.5, 1.4, 0], [1, 1, 0], [1, 0, 0]]),
        part("pip", "sphere", (.1, .1, .1), relation="inside", target="ball", offset=[.5, 0, 0]),
        part("strut", "cylinder", (.06, 1, .06), bond_between=["hat", "egg"]),
        part("shell", "sphere", (.8, .8, .8), relation="at", position=[2, 2, 2], opacity=.3)]})
    scene, notes = C.build_scene(shapes, "reduced")
    box = {n: g.bounds for n, g in scene.geometry.items()}
    mid = {n: b.mean(axis=0) for n, b in box.items()}
    near = lambda a, b: bool(np.allclose(a, b, atol=1e-6))  # noqa: E731
    check(list(scene.geometry) == [p.name for p in shapes.parts] and not notes
          and all(g.is_watertight and g.volume > 0 for g in scene.geometry.values()),
          "every shape builds into a closed mesh wound outward, one named mesh per part, in plan order")
    check(near(box["ball"][0][1], box["base"][1][1]) and near(mid["ball"][[0, 2]], mid["base"][[0, 2]])
          and near(box["egg"][0][0], box["ball"][1][0]) and near(box["can"][1][0], box["ball"][0][0])
          and near(box["pill"][0][2], box["ball"][1][2]) and near(box["vase"][1][2], box["ball"][0][2])
          and near(box["gear"][1][1], box["base"][0][1]) and near(mid["ring"], mid["ball"])
          and near(mid["arch"], mid["ball"]) and near(mid["shell"], [2, 2, 2])
          and near(mid["pip"], mid["ball"] + [.25, 0, 0]),
          "each relation places a part against its target's real bounding box; offset is a fraction of it")
    sizes = {n: b[1] - b[0] for n, b in box.items()}
    fills = lambda n, tol: bool(np.allclose(sizes[n], next(p.size for p in shapes.parts if p.name == n),  # noqa: E731
                                            rtol=tol, atol=1e-6))
    check(all(fills(n, 1e-6) for n in ("base", "ball", "egg", "can", "hat", "vase", "gear", "shell"))
          and fills("ring", .06) and fills("arch", .06) and sizes["pill"][0] > .3,
          "a part fills its size (profile, outline and path are stretched to it); rotation turns it")
    strut = scene.geometry["strut"]
    ends = strut.vertices[[np.argmin(strut.vertices @ (mid["egg"] - mid["hat"])),
                           np.argmax(strut.vertices @ (mid["egg"] - mid["hat"]))]]
    check(np.linalg.norm(ends[0] - mid["hat"]) < .05 and np.linalg.norm(ends[1] - mid["egg"]) < .05,
          "a connector runs from one part's center to the other's")

    blob_parts = [part("big", "ellipsoid", (1, 1.3, 1), blend_group="body", color=[190, 40, 40]),
                  part("small", "ellipsoid", (.7, .7, .7), blend_group="body", relation="right_of", target="big",
                       offset=[-.3, 0, 0], color=[60, 80, 190]),
                  part("tube", "sweep", (.3, .9, .3), radius=.1, blend_group="body", blend=.1,
                       relation="on_top_of", target="big", offset=[0, -.2, 0], path=[[0, 0, 0], [0, 1, 0]]),
                  part("seed", "sphere", (.2, .2, .2), blend_group="body", relation="inside", target="big"),
                  part("pin", "cylinder", (.1, .5, .1), relation="on_top_of", target="small", color=[0, 0, 0])]
    blob = C.CompositePlan.model_validate({"parts": blob_parts})
    scene, notes = C.build_scene(blob, "reduced")
    def joined(sc):   # the group's pieces as one plain mesh (shared vertices merged)
        return trimesh.util.concatenate([trimesh.Trimesh(sc.geometry[n].vertices, sc.geometry[n].faces)
                                         for n in ("big", "small", "tube")])
    whole = joined(scene)
    whole.merge_vertices()
    check(list(scene.geometry) == ["big", "small", "tube", "pin"] and whole.is_watertight
          and not any(g.is_watertight for n, g in scene.geometry.items() if n != "pin")
          and "seed" in " ".join(notes)
          and tuple(scene.geometry["small"].visual.material.baseColorFactor[:3]) == (60, 80, 190),
          "a blend group is one closed surface, split so each part keeps its color and node; a part "
          "hidden inside it is noted")
    plain = sum(trimesh.creation.icosphere(subdivisions=3, radius=.5).apply_scale(s).volume
                for s in ([1, 1.3, 1], [.7, .7, .7]))
    check(whole.volume > .8 * plain, "the blended surface encloses its parts")
    cut_plan = C.CompositePlan.model_validate({"parts": blob_parts[:3] + [
        part("core", "sphere", (.3, .3, .3), relation="inside", target="big", color=[255, 255, 0]),
        part("gone", "box", (.1, .1, .1), relation="at", position=[0, 0, .6])],
        "cuts": [{"name": "hollow", "shape": "ellipsoid", "size": [.7, 1, .7], "relation": "inside",
                  "target": "big", "remove_from": ["big"]},
                 {"name": "front half", "shape": "box", "size": [4, 4, 2], "relation": "at",
                  "position": [0, 0, 1.01], "remove_from": []}]})
    scene, notes = C.build_scene(cut_plan, "reduced")
    cut_whole = joined(scene)
    cut_whole.merge_vertices()
    check(cut_whole.bounds[1][2] <= .011 and scene.geometry["core"].bounds[1][2] <= .011
          and cut_whole.volume < .45 * whole.volume and "gone" not in scene.geometry
          and any("removed all of part 'gone'" in n for n in notes),
          "cuts hollow out a blend group (named by one member) and slice every part; a part cut away "
          "entirely is noted")

    out = tmp / "composite_units"
    built = C.build(shapes, out / "a")
    again = C.build(shapes, out / "b")
    same = all((out / "a" / f).read_bytes() == (out / "b" / f).read_bytes()
               for f in ("model.glb", "front.png", "side.png", "top.png", "thumbnail.png"))
    loaded = trimesh.load(out / "a" / "model.glb", force="scene")
    from PIL import Image
    check(same and sorted(loaded.graph.nodes_geometry) == sorted(p.name for p in shapes.parts)
          and max(built["bounds"]) == 1.0 and built["triangles"] <= lib.MAX_MODEL_TRIANGLES
          and built["nodes"] == [p.name for p in shapes.parts] and again["detail"] == built["detail"]
          and Image.open(out / "a" / "front.png").size == (C.VIEW_PIXELS, C.VIEW_PIXELS)
          and Image.open(out / "a" / "thumbnail.png").size == (lib.THUMBNAIL_SIDE, lib.THUMBNAIL_SIDE),
          "the same plan gives byte-identical files; the GLB has one named node per part, in a unit cube")
    alpha = [m for m in json.loads(loaded.export(file_type="gltf")["model.gltf"])["materials"]
             if m.get("alphaMode") == "BLEND"]
    check([m["name"] for m in alpha] == ["shell"], "a see-through part gets a BLEND material; the others are opaque")
    check(all(abs(np.linalg.det(render.view_matrix(v)) - 1) < 1e-9 for v in render.VIEW_NAMES)
          and near(render.view_matrix("front"), np.eye(3))
          and render.view_matrix("side")[2].tolist() == [1, 0, 0]
          and render.view_matrix("top")[2].tolist() == [0, 1, 0],
          "the named views are rotations (never mirrored): front, side from +X, top from +Y")
    saved_budget = lib.MAX_MODEL_TRIANGLES
    try:
        lib.MAX_MODEL_TRIANGLES = built["triangles"] - 1
        coarser = C.build(shapes, out / "c")
        lib.MAX_MODEL_TRIANGLES = 50
        try:
            C.build(shapes, out / "d")
            refused = ""
        except C.BuildError as exc:
            refused = str(exc)
    finally:
        lib.MAX_MODEL_TRIANGLES = saved_budget
    check(coarser["detail"] != built["detail"] and coarser["triangles"] < built["triangles"]
          and "more than the headset budget" in refused,
          "a model over the triangle budget is rebuilt coarser, and refused if still over")

    # ── the review's checks
    with C.review_scope(2):
        text = problems_of(C.CompositeReview, {"seen": "x", "passes": True, "problems": [], "facts": [
            {"number": 1, "met": False, "note": "no"}, {"number": 1, "met": True, "note": "yes"},
            {"number": 5, "met": True, "note": ""}]})
        ok = C.CompositeReview.model_validate({"seen": "x", "passes": True, "problems": [" "], "facts": [
            {"number": 2, "met": True, "note": "yes"}, {"number": 1, "met": True, "note": "yes"}]})
        silent = problems_of(C.CompositeReview, {"seen": "x", "passes": False, "problems": [], "facts": [
            {"number": 2, "met": True, "note": "yes"}, {"number": 1, "met": True, "note": "yes"}]})
    check(all(w in text for w in ("fact 5 isn't listed", "fact 1 is judged more than once", "fact 5: the note is empty",
                                  "these facts aren't judged: 2", "passes can't be true while fact 1 is not met"))
          and text.count("validation error") == 1 and "list at least one problem" in silent
          and C.review_record(ok, ["first", "second"])["facts"]
          == [{"fact": "first", "met": True, "note": "yes"}, {"fact": "second", "met": True, "note": "yes"}],
          "a review judges every listed fact exactly once; all its problems come back in one error")
    check("cut open" in routing.MODEL_ROUTES["composite"] and "organic" in routing.MODEL_ROUTES["composite"],
          "the composite route is offered for organic forms, cutaways and cross-sections")

    # ── the CLI
    run_dir = tmp / "composite_run"
    run_dir.mkdir()
    lab_path = tmp / "composite_lab.json"
    lab_path.write_text(json.dumps(tiny_lab()), encoding="utf-8")

    def planned(name, route="composite", kind="model", facts=(), status="planned", same_as=None, **extra):
        plan = {"route": route, "form": "object", "description": f"A {name} for the lab",
                "search_keywords": [name], "must_be_right": list(facts)}
        if same_as:
            plan["same_as"] = same_as
        return {"name": name, "kind": kind, "status": status, "plan": plan, **extra}
    audited = {"spellings": ["widgetPrefab"], "use_count": 1, "modules": [1], "narration": ["See the widget."],
               "purpose": None, "components": {}, "uses": [{"module": 1, "module_name": "Intro", "object": "Widget",
                                                            "scale": [1, 1, 1], "color": [1, 0, 0, 1]}]}
    (run_dir / MANIFEST_NAME).write_text(json.dumps({
        "tool": "provision_lab", "source": {"input": str(lab_path)}, "assets": [
            planned("widgetPrefab", facts=["three balls", "a red base"], **audited),
            planned("widgetCopy", status="merged", same_as="widgetPrefab"),
            planned("gearPrefab"),
            planned("blobPrefab", facts=["it is hollow"]),
            planned("heartPrefab", route="search", facts=["four chambers"]),
            planned("rocketPrefab", route="search"),
            planned("brickTexture", route="search", kind="texture"),
            planned("arrowPrefab", route="shape")]}), encoding="utf-8")
    (run_dir / "search_results.json").write_text(json.dumps({"tool": "search_assets", "assets": [
        {"name": "heartPrefab", "kind": "model", "status": "no_match"},
        {"name": "rocketPrefab", "kind": "model", "status": "found"},
        {"name": "brickTexture", "kind": "texture", "status": "no_match"}]}), encoding="utf-8")

    good = {"design_notes": "a base and balls", "parts": [
        part("base", "box", (2, .3, 1)), part("ball one", "sphere", (.5, .5, .5), relation="on_top_of", target="base")]}
    better = {"design_notes": "fixed", "parts": good["parts"] + [
        part("ball two", "sphere", (.4, .4, .4), relation="right_of", target="ball one", color=[0, 200, 0])]}
    unbuildable = {"design_notes": "cut to nothing", "parts": [part("only")],
                   "cuts": [{"name": "all", "shape": "box", "size": [3, 3, 3], "relation": "centered_on",
                             "target": "only", "remove_from": []}]}
    script: dict = {}     # asset -> {"plans": [...], "reviews": [...]}: answers in order, the last repeated
    seen = {"plan": 0, "review": 0, "prompts": []}
    facts_by_name = {"widgetPrefab": 2, "blobPrefab": 1, "heartPrefab": 1}

    def take(name, what):
        answers = script[name][what]
        return answers.pop(0) if len(answers) > 1 else answers[0]

    def fake(response_model, messages, max_retries):
        content = messages[0]["content"]
        text = content if isinstance(content, str) else "\n".join(c for c in content if isinstance(c, str))
        seen["prompts"].append(content)
        if response_model is C.CompositePlan:
            seen["plan"] += 1
            answer = take(re.search(r"\[model\] (\w+)", text).group(1), "plans")
            if isinstance(answer, Exception):
                raise answer
            return response_model.model_validate(answer)
        seen["review"] += 1
        name = re.search(r"name in the lab: (\w+)", text).group(1)
        passes = take(name, "reviews")
        if isinstance(passes, Exception):
            raise passes
        return response_model.model_validate({
            "seen": "some shapes", "passes": passes, "problems": [] if passes else ["add a second ball"],
            "facts": [{"number": n, "met": passes, "note": "checked"}
                      for n in range(1, facts_by_name.get(name, 0) + 1)]})

    def run(*args, call_fn=fake):
        before = dict(seen, prompts=None)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            code = BC.main([str(run_dir), *args], call_fn=call_fn)
        try:
            res = json.loads((run_dir / "composite_results.json").read_text(encoding="utf-8"))
        except OSError:
            res = {"assets": []}
        calls = (seen["plan"] - before["plan"], seen["review"] - before["review"])
        return code, buf.getvalue(), {a["name"]: a for a in res["assets"]}, res, calls

    folder = run_dir / "composite"
    script.update(widgetPrefab={"plans": [good], "reviews": [True]},
                  gearPrefab={"plans": [good, better], "reviews": [False, True]},
                  blobPrefab={"plans": [RuntimeError("the provider is down")], "reviews": [True]},
                  heartPrefab={"plans": [good, better], "reviews": [False]})
    code, text, by, res, calls = run()
    w, g, b = by["widgetPrefab"], by["gearPrefab"], by["blobPrefab"]
    check(code == 1 and set(by) == {"widgetPrefab", "gearPrefab", "blobPrefab"} and calls == (4, 3)
          and w["status"] == "built" and not w["repaired"] and w["merged_names"] == ["widgetCopy"]
          and [v["origin"] for v in w["versions"]] == ["plan"] and w["review"]["passes"]
          and [f["fact"] for f in w["review"]["facts"]] == ["three balls", "a red base"]
          and w["files"] == {r: f"composite/widgetPrefab/{n}" for r, n in (
              ("model", "model.glb"), ("thumbnail", "thumbnail.png"), ("front", "front.png"),
              ("side", "side.png"), ("top", "top.png"), ("plan", "plan.json"))}
          and all((run_dir / f).is_file() for f in w["files"].values())
          and w["nodes"] == ["base", "ball one"] and w["source"] == "composite_route",
          "a plan is built and reviewed: built, with its files, nodes and the verdict per fact")
    check(g["status"] == "built" and g["repaired"] and [v["origin"] for v in g["versions"]] == ["plan", "repair"]
          and [c["step"] for c in g["calls"]] == ["plan", "review", "repair", "review"]
          and not g["versions"][0]["review"]["passes"] and g["versions"][1]["review"]["passes"]
          and g["nodes"] == ["base", "ball one", "ball two"] and g["current_version"] == 2
          and json.loads((folder / "gearPrefab" / "plan.json").read_text())["design_notes"] == "fixed"
          and (folder / "gearPrefab" / "plan_v1.json").is_file() and (folder / "gearPrefab" / "plan_v2.json").is_file()
          and (folder / "gearPrefab" / "review_v1.json").is_file() and (folder / "gearPrefab" / "v1" / "model.glb").is_file()
          and not list(folder.glob(".*")),
          "a failed review is repaired once: the corrected plan is built and reviewed; the first version is kept")
    repair_prompt = next(p for p in seen["prompts"] if isinstance(p, list) and "YOUR EARLIER PLAN" in p[0])
    review_prompt = next(p for p in seen["prompts"] if isinstance(p, list) and "name in the lab: widgetPrefab" in p[0])
    plan_prompt = next(p for p in seen["prompts"] if isinstance(p, str) and "[model] widgetPrefab" in p)
    check("add a second ball" in repair_prompt[0] and sum(isinstance(x, Path) for x in repair_prompt) == 4
          and [x.name for x in review_prompt if isinstance(x, Path)] == ["front.png", "side.png", "top.png", "thumbnail.png"]
          and "1. three balls" in review_prompt[0] and "base, ball one" in review_prompt[0]
          and "1. three balls" in plan_prompt and 'object "Widget" in module 1' in plan_prompt
          and "also named in this lab: widgetCopy" in plan_prompt and "course:" in plan_prompt
          and all(s in plan_prompt for s in C.SHAPES) and all(r in plan_prompt for r in C.RELATIONS),
          "the prompts carry the lab, the asset's uses and facts, the vocabulary, the complaints and the pictures")
    check(b["status"] == "failed" and "the plan call failed" in b["reason"] and "provider is down" in b["reason"]
          and not (folder / "blobPrefab").exists() and "FAILED" in text
          and res["counts"] == {"built": 2, "needs_review": 0, "failed": 1}
          and res["summary"]["reviewed"] == 2 and res["summary"]["passed_first_try"] == 1
          and res["summary"]["passed_after_repair"] == 1,
          "a failed plan call fails its asset only; the results count first-try and repaired passes")

    script["blobPrefab"] = {"plans": [unbuildable, good], "reviews": [True]}
    code, text, by, res, calls = run("--from-search")
    b, h = by["blobPrefab"], by["heartPrefab"]
    check(code == 1 and calls == (4, 3) and set(by) == {"widgetPrefab", "gearPrefab", "blobPrefab", "heartPrefab"}
          and b["status"] == "built" and b["repaired"] and "nothing is left" in b["versions"][0]["build_error"]
          and [c["step"] for c in b["calls"]] == ["plan", "repair", "review"] and b["current_version"] == 2
          and not (folder / "blobPrefab" / "v1").exists(),
          "a rerun plans only what is undecided; a plan that can't be built is repaired from the build error")
    blob_repair = next(p for p in seen["prompts"] if isinstance(p, list) and "could not be built" in p[0])
    check(len(blob_repair) == 1 and "nothing is left of the model" in blob_repair[0],
          "a repair after a build error has no pictures, only the reason")
    check(h["status"] == "needs_review" and h["source"] == "search_no_match" and "still failing after the repair" in h["reason"]
          and len(h["versions"]) == 2 and not h["review"]["passes"] and h["entry"]["asset_id"] == "composite_heartprefab"
          and (folder / "heartPrefab" / "model.glb").is_file() and "rocketPrefab" not in by and "brickTexture" not in by,
          "--from-search takes the models search found no match for; still failing after the repair is needs_review")
    code, text, by, res, calls = run()
    check(code == 1 and calls == (0, 0) and by["heartPrefab"]["status"] == "needs_review"
          and "0 of 4" in text, "a rerun skips decided assets (and remembers the ones taken from search)")

    # --redo that gets no new plan keeps the earlier result
    stamp = (folder / "widgetPrefab" / "model.glb").read_bytes()
    script["widgetPrefab"] = {"plans": [RuntimeError("down again")], "reviews": [True]}
    code, text, by, res, calls = run("--redo", "--only", "widgetPrefab")
    check(code == 1 and by["widgetPrefab"]["status"] == "built" and "down again" in by["widgetPrefab"]["redo_error"]
          and (folder / "widgetPrefab" / "model.glb").read_bytes() == stamp and "the earlier result is kept" in text,
          "--redo that gets no plan keeps the earlier model and notes the error")
    script["widgetPrefab"] = {"plans": [better], "reviews": [True]}
    code, text, by, res, calls = run("--redo", "--only", "widgetPrefab")
    check(code == 0 and calls == (1, 1) and "redo_error" not in by["widgetPrefab"]
          and by["widgetPrefab"]["nodes"] == ["base", "ball one", "ball two"] and len(by["widgetPrefab"]["versions"]) == 1,
          "--redo plans an asset again from scratch; --only limits the run and its exit code")

    # --rebuild from an edited plan.json: no plan call
    plan_file = folder / "heartPrefab" / "plan.json"
    edited = json.loads(plan_file.read_text())
    edited["parts"].append(part("ball three", "sphere", (.3, .3, .3), relation="on_top_of", target="ball one"))
    plan_file.write_text(json.dumps(edited), encoding="utf-8")
    script["heartPrefab"]["reviews"] = [True]
    code, text, by, res, calls = run("--rebuild", "heartPrefab")
    h = by["heartPrefab"]
    check(code == 0 and calls == (0, 1) and h["status"] == "built" and h["nodes"][-1] == "ball three"
          and [v["origin"] for v in h["versions"]] == ["plan", "repair", "edit"] and h["current_version"] == 3
          and (folder / "heartPrefab" / "plan_v3.json").is_file() and (folder / "heartPrefab" / "v2" / "front.png").is_file()
          and (folder / "heartPrefab" / "v1" / "front.png").is_file() and len(h["calls"]) == 5
          and by["widgetPrefab"]["nodes"] == ["base", "ball one", "ball two"],
          "--rebuild builds the edited plan.json with no plan call, reviews it, and keeps the history")
    stamp = (folder / "heartPrefab" / "model.glb").read_bytes()
    edited["parts"][0]["shape"] = "pyramid"
    edited["parts"][1]["target"] = "nothing"
    plan_file.write_text(json.dumps(edited), encoding="utf-8")
    code, text, by, res, calls = run("--rebuild", "heartPrefab")
    h = by["heartPrefab"]
    check(code == 1 and calls == (0, 0) and h["status"] == "built" and "pyramid" in h["rebuild_error"]
          and "target 'nothing'" in h["rebuild_error"] and (folder / "heartPrefab" / "model.glb").read_bytes() == stamp
          and json.loads(plan_file.read_text())["parts"][0]["shape"] == "pyramid" and len(h["versions"]) == 3,
          "an edited plan with problems changes nothing: every problem is reported, the edit stays to be fixed")
    edited["parts"][0]["shape"], edited["parts"][1]["target"] = "box", "base"
    edited["cuts"] = unbuildable["cuts"][:1]
    edited["cuts"][0]["target"] = "base"
    plan_file.write_text(json.dumps(edited), encoding="utf-8")
    code, text, by, res, calls = run("--rebuild", "heartPrefab")
    check(code == 1 and "nothing is left" in by["heartPrefab"]["rebuild_error"]
          and (folder / "heartPrefab" / "model.glb").read_bytes() == stamp and not list(folder.glob(".*")),
          "an edited plan that can't be built keeps the earlier model")
    del edited["cuts"]
    edited["parts"][0]["color"] = [10, 20, 30]
    plan_file.write_text(json.dumps(edited), encoding="utf-8")
    code, text, by, res, calls = run("--rebuild", "heartPrefab", "--no-review")
    h = by["heartPrefab"]
    check(code == 1 and calls == (0, 0) and h["status"] == "needs_review" and "--no-review" in h["reason"]
          and "review" not in h and "rebuild_error" not in h and len(h["versions"]) == 4
          and "not reviewed" in h["entry"]["provenance"]["notes"],
          "--no-review builds without a review call and leaves the model for a person")

    # --save: versioning by builder version and by plan
    library_path = str(tmp / "libComposite")
    lib.open_store(library_path, create=True)
    code, text, by, res, calls = run("--save", "--library", library_path)
    store = lambda: lib.LocalFolderStore(Path(library_path))  # noqa: E731
    entry = store().get("composite_widgetprefab")
    check(code == 1 and calls == (0, 0) and by["widgetPrefab"]["saved"]["added"]
          and by["widgetPrefab"]["saved"]["aliases"] == ["widgetPrefab", "widgetCopy"]
          and entry.provenance.method == "composite" and entry.provenance.builder == "composite"
          and entry.provenance.builder_version == C.VERSION and entry.provenance.license == "CC0-1.0"
          and entry.triangles == by["widgetPrefab"]["triangles"] and entry.file("thumbnail") is not None
          and store().find("widgetCopy").asset_id == "composite_widgetprefab"
          and "saved" in by["gearPrefab"] and "saved" in by["blobPrefab"] and "saved" not in by["heartPrefab"]
          and store().get("composite_heartprefab") is None and not [x for x in store().validate() if x.level == "error"],
          "--save stores built models (also from earlier runs) with composite provenance and the lab's "
          "names as aliases; a needs_review model is not stored")
    code, text, by, res, calls = run("--save", "--library", library_path, "--only", "heartPrefab")
    entry = store().get("composite_heartprefab")
    check(code == 0 and by["heartPrefab"]["accepted"] and entry is not None and entry.review == "reviewed"
          and by["heartPrefab"]["status"] == "needs_review" and "1 accepted and saved" in text,
          "--save --only stores a needs_review model a person accepts, marked reviewed, and exits 0")
    ids = [C.library_entry({"name": n}, C.CompositePlan.model_validate(good), {"bounds": [1, 1, 1], "triangles": 12},
                           None)["asset_id"] for n in ("CO2 Prefab", "co2_prefab", "心臓", "肺", "heartPrefab",
                                                       "a" * 130 + "x", "a" * 130 + "y")]
    tube = C._tube(np.array([[0, 0, 0], [1, 0, 0], [0, 0, 0]], dtype=float), .05, 24)   # there and back
    check(abs(float(tube.volume) - 2 * math.pi * .05 ** 2) < 0.0005 and tube.is_watertight,
          "a sweep path that doubles straight back keeps its full thickness on every segment")
    check(len(set(ids)) == 7 and max(map(len, ids)) <= 120 and ids[1] == "composite_co2_prefab" and ids[4] == "composite_heartprefab",
          "names that differ only in punctuation, or have no ASCII letters, get different library ids")

    def resave(name="widgetPrefab"):
        for a in (by := json.loads((run_dir / "composite_results.json").read_text()))["assets"]:
            if a["name"] == name:
                a.pop("saved", None)
        (run_dir / "composite_results.json").write_text(json.dumps(by), encoding="utf-8")
        code, _, by, _, _ = run("--save", "--library", library_path, "--only", name)
        return by[name], store().get(f"composite_{name.lower()}")

    a, entry = resave()
    check(not a["saved"]["replaced"] and "save_notes" not in a, "the same plan and builder version: nothing is replaced")
    script["widgetPrefab"] = {"plans": [good], "reviews": [True]}
    run("--redo", "--only", "widgetPrefab", "--save", "--library", library_path)
    a = json.loads((run_dir / "composite_results.json").read_text())["assets"]
    a = next(x for x in a if x["name"] == "widgetPrefab")
    entry = store().get("composite_widgetprefab")
    check(a["saved"]["replaced"] and entry.provenance.record_id == a["entry"]["provenance"]["record_id"]
          and entry.triangles == a["triangles"] and "widgetCopy" in entry.aliases,
          "a model from a different plan replaces the entry, keeping its aliases")
    saved_version = C.VERSION
    try:
        C.VERSION = saved_version + 1
        a, entry = resave()
        check(not a["saved"]["replaced"] and entry.provenance.builder_version == saved_version,
              "an entry is saved as it was built: a version bump alone replaces nothing until it is rebuilt")
        code, text, by, res, calls = run("--rebuild", "widgetPrefab", "--save", "--library", library_path)
        entry = store().get("composite_widgetprefab")
        check(by["widgetPrefab"]["saved"]["replaced"] and entry.provenance.builder_version == saved_version + 1,
              "an entry an older composite builder version made is replaced")
        C.VERSION = saved_version
        code, text, by, res, calls = run("--rebuild", "widgetPrefab", "--save", "--library", library_path)
        entry = store().get("composite_widgetprefab")
        check(not by["widgetPrefab"]["saved"]["replaced"] and entry.provenance.builder_version == saved_version + 1
              and "a newer builder version" in " ".join(by["widgetPrefab"]["save_notes"]),
              "an entry from a newer composite builder version is kept, with a note")
    finally:
        C.VERSION = saved_version
    st = store()
    e = st.get("composite_gearprefab")
    st.put(e.model_copy(update={"review": "reviewed"}))
    script["gearPrefab"] = {"plans": [good], "reviews": [True]}
    code, text, by, res, calls = run("--redo", "--only", "gearPrefab", "--save", "--library", library_path)
    check(not by["gearPrefab"]["saved"]["replaced"] and "a reviewer reviewed it" in " ".join(by["gearPrefab"]["save_notes"])
          and "from a different plan" in " ".join(by["gearPrefab"]["save_notes"]),
          "a reviewed composite entry is not replaced by an unreviewed build")
    old, new = st.get("composite_gearprefab"), lib.LibraryEntry(**by["gearPrefab"]["entry"])
    molecule_like = new.model_copy(update={"provenance": new.provenance.model_copy(update={"method": "builder"})})
    check(build_assets._keep_reason(old, molecule_like) == "it wasn't made by a builder"
          and "composite builder" in build_assets._keep_reason(molecule_like, new),
          "a composite never replaces a builder's entry, nor a builder a composite's")

    # exit codes for bad input
    def code_of(*args, call_fn=fake):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            return BC.main(list(args), call_fn=call_fn), buf.getvalue()
    bare = tmp / "composite_bare"
    bare.mkdir()
    (bare / MANIFEST_NAME).write_text(json.dumps({"tool": "provision_lab", "assets": [
        planned("lensPrefab"), planned("heartPrefab", route="search")]}), encoding="utf-8")
    results = [code_of(str(tmp / "nowhere")), code_of(str(bare), "--only", "nothing"),
               code_of(str(bare), "--from-search"), code_of(str(bare), "--rebuild", "lensPrefab"),
               code_of(str(bare), "--only", "heartPrefab"),
               code_of(str(bare), "--save", "--library", str(tmp / "no_library")),
               code_of(str(bare), "--model", "no-such-model", call_fn=None)]
    check([c for c, _ in results] == [2] * 7 and "cannot read" in results[0][1]
          and "not a composite asset" in results[1][1] and "run search_assets.py first" in results[2][1]
          and "no plan.json to rebuild" in results[3][1] and "add --from-search" in results[4][1]
          and "unknown model" in results[6][1] and not (bare / "composite_results.json").exists(),
          "bad input exits 2 before anything is built: no manifest, unknown names, no search results, "
          "no plan to rebuild, no library, unknown model")
    script["lensPrefab"] = {"plans": [good], "reviews": [RuntimeError("vision is down")]}
    code, text = code_of(str(bare))
    lens = json.loads((bare / "composite_results.json").read_text())["assets"][0]
    check(code == 1 and lens["status"] == "needs_review" and "the review call failed" in lens["reason"]
          and "vision is down" in lens["reason"] and (bare / "composite" / "lensPrefab" / "model.glb").is_file()
          and "[model] lensPrefab" in seen["prompts"][-2] and "LAB\n" not in seen["prompts"][-2],
          "a failed review call leaves the built model for a person; a plan without the audit's fields "
          "or the lab file still gets a prompt")
    script["lensPrefab"] = {"plans": [good], "reviews": [True]}
    code, text = code_of(str(bare), "--redo", "--no-review")
    lens = json.loads((bare / "composite_results.json").read_text())
    check(code == 1 and lens["assets"][0]["status"] == "needs_review" and lens["review_model"] is None
          and [c["step"] for c in lens["assets"][0]["calls"]] == ["plan"],
          "--no-review makes no review call")
    code, text = code_of(str(bare), "--redo")
    check(code == 0 and "1 built" in text, "exit 0 when every composite asset is built")

    # ── the real client (create_instructor_client, guarded_create, two trackers), mock Anthropic
    try:
        import anthropic  # noqa: F401
        import instructor  # noqa: F401
    except ImportError:
        check(False, "Part 8's client check needs the project venv (anthropic, instructor)")
        return
    sent: list[dict] = []
    wrong = {"design_notes": "", "parts": [part("base", "pyramid"), part("ball", relation="inside", target="moon")]}

    class MockAnthropic(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            sent.append(body)
            tool = body["tools"][0]["name"]
            if tool == "CompositePlan":   # the first plan has two problems; the reask fixes both
                data = wrong if sum(b["tools"][0]["name"] == tool for b in sent) == 1 else good
            else:
                data = {"seen": "a base and a ball", "passes": True, "problems": [], "facts": []}
            payload = json.dumps({
                "id": "msg_mock", "type": "message", "role": "assistant", "model": body["model"],
                "content": [{"type": "tool_use", "id": f"toolu_{len(sent)}", "name": tool, "input": data}],
                "stop_reason": "tool_use", "stop_sequence": None,
                "usage": {"input_tokens": 2000, "output_tokens": 500}}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

    srv = http.server.HTTPServer(("127.0.0.1", 0), MockAnthropic)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    saved = {k: os.environ.get(k) for k in ("ANTHROPIC_BASE_URL", "ANTHROPIC_API_KEY")}
    os.environ["ANTHROPIC_BASE_URL"] = f"http://127.0.0.1:{srv.server_port}"
    os.environ["ANTHROPIC_API_KEY"] = "test"
    try:
        code, text = code_of(str(bare), "--redo", call_fn=None)
    finally:
        srv.shutdown()
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
    res = json.loads((bare / "composite_results.json").read_text())
    lens = res["assets"][0]
    tools = [b["tools"][0]["name"] for b in sent]
    reask = json.dumps(sent[1]["messages"]) if len(sent) > 1 else ""
    images = [b for b in sent[-1]["messages"][0]["content"] if isinstance(b, dict) and b.get("type") == "image"] \
        if sent else []
    check(code == 0 and tools == ["CompositePlan", "CompositePlan", "CompositeReview"]
          and all(b.get("tool_choice") == {"type": "auto", "disable_parallel_tool_use": True} for b in sent)
          and "pyramid" in reask and "target 'moon' is not a part" in reask
          and sent[0]["model"] != sent[-1]["model"] and len(images) == 4
          and all(i["source"]["media_type"] == "image/png" for i in images),
          "on the real client: the plan model is reasked once for all problems, the review model gets "
          "the four pictures, both with the Anthropic guard")
    plan_call, review_call = lens["calls"]
    check(lens["status"] == "built" and plan_call["calls"] == 1 and plan_call["prompt_tokens"] == 4000
          and plan_call["completion_tokens"] == 1000 and review_call["images"] == 4
          and plan_call["cost_usd"] > review_call["cost_usd"] > 0
          and abs(lens["cost_usd"]["total"] - plan_call["cost_usd"] - review_call["cost_usd"]) < 1e-6
          and res["summary"]["cost_usd"]["plan"] == plan_call["cost_usd"]
          and plan_call["served_models"] == [sent[0]["model"]] and res["llm"]["plan"]["total_calls"] == 1
          and f"cost ${lens['cost_usd']['total']:.4f}" in text,
          "each call's tokens, cost and served model are recorded, per step and in total")


# ── Part 9 ────────────────────────────────────────────────────────────


def pdb_entry(records: bool = True, assembly: bool = True) -> bytes:
    """A small gzipped mmCIF entry made with gemmi: a protein chain (a 12-residue helix,
    a 6-residue strand, coil), two DNA strands, a heme-like ligand, a zinc ion, a water
    and a sulfate (both never drawn), optionally the helix and sheet records and a
    two-copy biological assembly."""
    import gzip
    import math

    import gemmi
    lines = []
    serial = [1]

    def atom(name, res, chain, seq, xyz, el, het=False):
        rec = "HETATM" if het else "ATOM  "
        nm = f" {name:<3}" if len(name) < 4 else name
        lines.append(f"{rec}{serial[0]:5d} {nm} {res:>3} {chain}{seq:4d}    "
                     f"{xyz[0]:8.3f}{xyz[1]:8.3f}{xyz[2]:8.3f}  1.00  0.00          {el:>2}")
        serial[0] += 1
    if records:
        lines.append("HELIX    1   1 ALA A    1  ALA A   12  1                                  12")
        lines.append("SHEET    1   A 1 VAL A  17  VAL A  22  0")
    for i in range(12):   # an ideal alpha helix: 2.3 A radius, 100 degrees and 1.5 A per residue
        a = math.radians(100 * i)
        atom("CA", "ALA", "A", i + 1, (2.3 * math.cos(a), 2.3 * math.sin(a), 1.5 * i), "C")
    for i in range(12, 16):
        atom("CA", "GLY", "A", i + 1, (3 + 3.0 * (i - 11), 0, 18), "C")
    for i in range(16, 22):
        atom("CA", "VAL", "A", i + 1, (15 + 3.3 * (i - 15), 0.9 * (-1) ** i, 18), "C")
    for i in range(22, 30):
        atom("CA", "SER", "A", i + 1, (35, 3.0 * (i - 21), 18), "C")
    for strand, chain in ((0, "B"), (1, "C")):
        for i, b in enumerate("ATGCAT"):
            ang = math.radians(34.3 * i + 155 * strand)
            res = "D" + b
            atom("P", res, chain, i + 1, (40 + 9 * math.cos(ang), 9 * math.sin(ang), 3.4 * i), "P")
            atom("C4'", res, chain, i + 1, (40 + 7 * math.cos(ang), 7 * math.sin(ang), 3.4 * i), "C")
            atom("N1" if b in "AG" else "N3", res, chain, i + 1,
                 (40 + 2 * math.cos(ang), 2 * math.sin(ang), 3.4 * i), "N")
    for name, el, xyz in (("FE", "FE", (0, 0, 9)), ("NA", "N", (2, 0, 9)), ("NB", "N", (-2, 0, 9)),
                          ("NC", "N", (0, 2, 9)), ("ND", "N", (0, -2, 9)), ("C1", "C", (3.2, 0.5, 9))):
        atom(name, "HEM", "A", 100, xyz, el, True)
    atom("ZN", " ZN", "A", 101, (10, 10, 10), "ZN", True)
    atom("O", "HOH", "A", 102, (12, 10, 10), "O", True)
    atom("S", "SO4", "A", 103, (12, 12, 10), "S", True)
    lines.append("END")
    st = gemmi.read_pdb_string("\n".join(lines) + "\n")
    st.setup_entities()
    if assembly:
        asm, gen = gemmi.Assembly("1"), gemmi.Assembly.Gen()
        gen.subchains = sorted({r.subchain for ch in st[0] for r in ch})   # waters included, as RCSB lists them
        for name, mat, vec in (("1", [[1, 0, 0], [0, 1, 0], [0, 0, 1]], [0, 0, 0]),
                               ("2", [[-1, 0, 0], [0, -1, 0], [0, 0, 1]], [0, -40, 0])):
            op = gemmi.Assembly.Operator()
            op.name = name
            t = gemmi.Transform()
            t.mat.fromlist(mat)
            t.vec.fromlist(vec)
            op.transform = t
            gen.operators.append(op)
        asm.generators.append(gen)
        st.assemblies.append(asm)
    return gzip.compress(st.make_mmcif_document().as_string().encode(), mtime=0)


def small_cif(name: str, a: float, sg: str, sites, charges: bool = False) -> bytes:
    rows = "\n".join(f"{label} {el}{q if charges else ''} {x} {y} {z}" for label, el, q, x, y, z in sites)
    return (f"data_{name}\n_cell_length_a {a}\n_cell_length_b {a}\n_cell_length_c {a}\n"
            f"_cell_angle_alpha 90\n_cell_angle_beta 90\n_cell_angle_gamma 90\n"
            f"_symmetry_space_group_name_H-M '{sg}'\nloop_\n_atom_site_label\n_atom_site_type_symbol\n"
            f"_atom_site_fract_x\n_atom_site_fract_y\n_atom_site_fract_z\n{rows}\n").encode()


def part9(tmp: Path) -> None:
    print("Part 9: the macromolecule, dna and crystal builders (#114), against a mock PDB and COD")
    try:
        import gemmi  # noqa: F401
        import numpy as np
        import scipy  # noqa: F401
        import skimage  # noqa: F401
        import trimesh
    except ImportError as exc:
        check(False, f"Part 9 needs the project venv ({exc.name})")
        return
    import build_assets
    import builders
    import crystal as X
    import dna as D
    import macromolecule as MM
    import routing
    import structures

    srv = Routes()
    saved = (MM.RCSB_FILES, MM.RCSB_SEARCH, MM.RCSB_GRAPHQL, list(X.COD_HOSTS), MM.CARTOON_MAX_RESIDUES)
    MM.RCSB_FILES, MM.RCSB_SEARCH, MM.RCSB_GRAPHQL = srv.base + "/download", srv.base + "/search", srv.base + "/graphql"
    X.COD_HOSTS[:] = [srv.base + "/cod"]
    X._ANSWERED.clear()
    structures._CACHE.clear()

    def info_entry(pdb_id, title, molecules=(), keywords=""):
        return {"rcsb_id": pdb_id, "struct": {"title": title}, "struct_keywords": {"pdbx_keywords": keywords},
                "exptl": [{"method": "X-RAY DIFFRACTION"}],
                "rcsb_entry_info": {"deposited_atom_count": 80, "resolution_combined": [1.8]},
                "polymer_entities": [{"rcsb_polymer_entity": {"pdbx_description": m}} for m in molecules]}

    def serve_info(ids, entries):
        query = MM._INFO_QUERY % ",".join(json.dumps(i) for i in ids)
        srv.json("/graphql", {"data": {"entries": entries}}, query={"query": query})

    def serve_search(text, ids, status=200):
        q = {"query": {"type": "terminal", "service": "full_text", "parameters": {"value": text}},
             "return_type": "entry",
             "request_options": {"paginate": {"start": 0, "rows": MM.SEARCH_ROWS},
                                 "results_content_type": ["experimental"],
                                 "sort": [{"sort_by": "score", "direction": "desc"}]}}
        key = ("/search", frozenset({("json", json.dumps(q, separators=(",", ":")))}))
        body = json.dumps({"result_set": [{"identifier": i, "score": 1.0 - k / 10} for k, i in enumerate(ids)]})
        srv.routes[key] = (status, b"" if status == 204 else body.encode())

    hb = info_entry("9HBB", "TEST DEOXYHAEMOGLOBIN WITH DNA", ["Hemoglobin alpha"], "OXYGEN TRANSPORT")
    serve_info(["9HBB"], [hb])
    serve_info(["9ZZZ"], [])
    serve_info(["9LIG"], [info_entry("9LIG", "DNA LIGASE FROM A TEST", ["DNA ligase"])])
    serve_info(["9LIG", "9ALT", "9HBB"], [info_entry("9LIG", "DNA LIGASE FROM A TEST", ["DNA ligase"]),
                                         info_entry("9ALT", "ANOTHER LIGASE"), hb])
    serve_search("DNA ligase", ["9LIG", "9ALT", "9HBB"])
    serve_search("unobtainium", [], status=204)
    serve_info(["9NOR"], [info_entry("9NOR", "TEST WITHOUT RECORDS", ["Hemoglobin"])])
    srv.file("/download/9HBB.cif.gz", pdb_entry())
    srv.file("/download/9LIG.cif.gz", pdb_entry(assembly=False))
    srv.file("/download/9NOR.cif.gz", pdb_entry(records=False, assembly=False))

    def req(text, *options):
        return builders.BuildRequest(name="asset", kind="model", input=text, options=tuple(options))

    def entry_problems(entry):   # the entry alone: its files are checked when the library stores them
        return [p.message for p in lib.check_entry(lib.LibraryEntry(**entry)) if "file" not in p.message]

    def nodes_of(path):
        scene = trimesh.load(path, force="scene")
        return set(scene.graph.nodes_geometry)

    try:
        # ── macromolecule ──
        check({b.name for b in builders.registry()} >= {"molecule", "macromolecule", "dna", "crystal"}
              and {"builder:macromolecule", "builder:dna", "builder:crystal"} <= set(routing.routes_for("model")),
              "the three builders are registered and offered as routes")
        check(MM.check_input("DNA helicase") and MM.check_input("4HHB") and MM.check_input("1000 residues ligase")
              and MM.check_input("4HHB hemoglobin") is None and MM.check_input("pdb 1bna B-DNA") is None,
              "a macromolecule input must lead with a PDB id and name the molecule")
        import audit
        p9_lab = tmp / "p9_lab_output.json"
        p9_lab.write_text(json.dumps(tiny_lab()))
        helix_req = {(q.kind, q.key): q for q in audit.audit_lab(audit.load_lab(p9_lab))}[("model", "dnahelixprefab")]
        mm_base = {"name": "dnaHelixPrefab", "kind": "model", "description": "d", "search_keywords": ["a", "b"],
                   "form": "structure", "route": "builder:macromolecule", "reason": "r"}
        try:
            with routing.routing_scope([helix_req]):
                routing.LabAssetPlan.model_validate({"assets": [{**mm_base, "builder_input": "DNA helicase"}]})
            check(False, "routing refuses a macromolecule input with no PDB id (one reask)")
        except lib.ValidationError as exc:
            check("start with the PDB id" in str(exc), "routing refuses a macromolecule input with no PDB id (one reask)")
        with routing.routing_scope([helix_req]):
            ok_plan = routing.LabAssetPlan.model_validate({"assets": [{**mm_base, "builder_input": "4ESV DnaB helicase"}]})
        check(ok_plan.assets[0].builder_input == "4ESV DnaB helicase", "...and accepts an id with the name")
        serve_search("DNA helicase", ["9DOM", "9OFF", "9HEL", "9RNG"])
        serve_info(["9DOM", "9OFF", "9HEL", "9RNG"], [
            info_entry("9DOM", "N-TERMINAL DOMAIN OF DNAB HELICASE", ["Replicative DNA helicase"]),
            info_entry("9OFF", "A KINASE IN COMPLEX", ["Kinase"]),
            info_entry("9HEL", "HEXAMERIC DNA HELICASE BOUND TO DNA", ["Replicative DNA helicase"]),
            info_entry("9RNG", "ANOTHER HELICASE RING", ["Helicase"])])
        found = MM.resolve("DNA helicase")
        check(found["pdb_id"] == "9HEL" and [a["pdb_id"] for a in found["alternatives"]] == ["9RNG", "9DOM", "9OFF"]
              and "passed over 9DOM, 9OFF" in (found["note"] or ""),
              "a name search passes over a single domain and an entry not naming the molecule, saying so")
        r = MM.build(req("9HBB hemoglobin"), tmp / "mm" / "cartoon")
        d = r.details if r.ok else {}
        check(r.ok and d["style"] == "cartoon" and d["assembly"] == "1" and d["copies"] == 2
              and d["matched_by"] == "id" and d["ligands"] == ["HEM", "ZN"]
              and d["secondary_structure"] == "the entry's records" and d["chain_count"] == 6,
              f"an id with a matching name: the two-copy assembly as a cartoon, ligands but no water or "
              f"sulfate, helices from the records ({r.reason or ''})")
        check(r.ok and {"chain A", "chain B", "chain C", "base A", "base T", "base G", "base C", "ligand Fe",
                        "ligand Zn"} <= nodes_of(r.files["model"])
              and set(d["base_color_key"]) == {"A", "T", "G", "C"},
              "one GLB node per chain, per base and per ligand element; the base key recorded")
        check(r.ok and d["chains"][1]["color"] == list(structures.NUCLEIC_COLORS[0])
              and d["chains"][0]["color"] == list(structures.PALETTE[0]),
              "protein chains from the palette, DNA strands from the nucleic-acid colors")
        e = lib.LibraryEntry(**r.entry) if r.ok else None
        check(e is not None and e.asset_id == "pdb_9hbb_cartoon" and e.provenance.license == "CC0-1.0"
              and e.provenance.record_id == "9HBB" and max(e.bounds) == 1.0
              and e.triangles <= lib.MAX_MODEL_TRIANGLES and not entry_problems(r.entry),
              "a valid CC0 library entry, unit-cube scaled, within the budget")
        again = MM.build(req("9HBB hemoglobin"), tmp / "mm" / "cartoon2")
        check(again.ok and (tmp / "mm" / "cartoon" / "model.glb").read_bytes()
              == (tmp / "mm" / "cartoon2" / "model.glb").read_bytes(), "byte-identical for the same entry")
        r = MM.build(req("9HBB", "secondary_structure_colors"), tmp / "mm" / "ss")
        check(r.ok and {"helix", "strand", "coil"} <= nodes_of(r.files["model"])
              and r.entry["asset_id"] == "pdb_9hbb_cartoon_ss",
              "secondary_structure_colors: helix, strand and coil nodes")
        r = MM.build(req("9HBB", "surface"), tmp / "mm" / "surface")
        check(r.ok and r.details["style"] == "surface" and {"chain A", "chain B", "chain C"} <= nodes_of(r.files["model"])
              and r.details["triangles"] <= lib.MAX_MODEL_TRIANGLES,
              "surface: one node per chain, within the budget")
        r = MM.build(req("9HBB", "ball_and_stick"), tmp / "mm" / "bas")
        check(r.ok and r.details["style"] == "ball_and_stick" and {"C", "P", "N"} <= nodes_of(r.files["model"]),
              "ball_and_stick: one node per element")
        r = MM.build(req("9ZZZ insulin"), tmp / "mm" / "none")
        check(not r.ok and "found nothing for 'insulin'" in r.reason and "9ZZZ is not in the Protein Data Bank"
              in r.reason, "an unknown id with a name falls back to a search; nothing found fails, saying why")
        r = MM.build(req("9ZZZ"), tmp / "mm" / "none")
        check(not r.ok and "no entry 9ZZZ" in r.reason, "an unknown id alone fails")
        r = MM.build(req("9HBB DNA ligase"), tmp / "mm" / "mismatch")
        check(r.ok and r.details["pdb_id"] == "9LIG" and r.details["matched_by"] == "search"
              and "doesn't mention 'DNA ligase'" in " ".join(r.details["notes"])
              and [a["pdb_id"] for a in r.details["alternatives"]] == ["9ALT", "9HBB"]
              and r.details["assembly"] is None,
              "an id whose entry doesn't mention the name is searched instead; alternatives recorded; "
              "no assembly: the deposited chains")
        r = MM.build(req("unobtainium"), tmp / "mm" / "nothing")
        check(not r.ok and "found nothing" in r.reason, "a search with no hits (204) fails, saying why")
        r = MM.build(req("9NOR"), tmp / "mm" / "norecords")
        check(r.ok and "estimated" in (r.details["secondary_structure"] or ""),
              "without helix records, helices are estimated from the alpha-carbon spacing")
        MM.CARTOON_MAX_RESIDUES = 10
        r = MM.build(req("9HBB"), tmp / "mm" / "big")
        check(r.ok and r.details["style"] == "surface" and "too many for a cartoon" in " ".join(r.details["notes"]),
              "too many residues for a cartoon: a surface, with a note")
        MM.CARTOON_MAX_RESIDUES = saved[4]
        hb_info = MM.entries_info(["9HBB"])["9HBB"]
        check(MM.resolve("pdb: 9HBB hemoglobin")["pdb_id"] == "9HBB" and MM.mentions(hb_info, ["hemoglobin"])
              and not MM.mentions(hb_info, ["insulin"]), "id forms and name checks (haemoglobin = hemoglobin)")
        rnap = {"title": "RNA POLYMERASE II ELONGATION COMPLEX", "keywords": "", "molecules": ["RNA polymerase"]}
        e3 = {"title": "E3 UBIQUITIN LIGASE", "keywords": "LIGASE", "molecules": ["Ubiquitin ligase"]}
        taq = {"title": "STRUCTURE OF TAQ DNA POLYMERASE", "keywords": "", "molecules": []}
        check(MM.id_words("Taq DNA polymerase") == ["polymerase", "dna"]
              and not MM.mentions(rnap, MM.id_words("Taq DNA polymerase"), every=True)
              and not MM.mentions(e3, MM.id_words("human DNA ligase I"), every=True)
              and MM.mentions(taq, MM.id_words("Taq DNA polymerase"), every=True),
              "an id must match every distinctive word of the name, DNA or RNA included")
        line = lambda rec, n, icode: ("ATOM  " + f"{rec:5d}" + "  CA  ALA A" + f"{n:4d}" + icode  # noqa: E731
                                      + "   " + f"{float(rec):8.3f}{0.0:8.3f}{0.0:8.3f}" + "  1.00  0.00           C")
        pdb = ("SHEET    1   A 1 ALA A  80  ALA A  82  0\n"
               + "\n".join(line(k + 1, n, ic) for k, (n, ic) in enumerate(
                   [(80, " "), (81, " "), (82, " "), (82, "A"), (82, "B"), (83, " ")])) + "\nEND\n")
        ss_map, _ = MM.secondary_structure(gemmi.read_pdb_string(pdb))
        check(ss_map.get(("A", 82, " ")) == "strand" and ("A", 82, "A") not in ss_map and ("A", 82, "B") not in ss_map,
              "secondary structure keeps insertion codes apart: a strand ending at 82 doesn't take 82A, 82B")

        # ── dna ──
        cases = {"12 base pairs": 12, "two turns": 21, "1.5 turns": 16, "ATGCGT": 6, "DNA double helix": 21,
                 "a 30-bp ATGC": 30}
        got = {k: D.parse_input(k)[0] for k in cases}
        check(got == cases, f"base pairs from the input ({got})")
        check(D.parse_input("ATGCGT")[1] == "ATGCGT" and D.parse_input("a 10 bp ATGC")[1] == "ATGCATGCAT"
              and D.parse_input("DNA double helix")[1].startswith(D.DEFAULT_SEQUENCE[:21])
              and D.parse_input("12 bp atgc")[1] == D.DEFAULT_SEQUENCE[:12],
              "the sequence is read in capitals only ('DNA' isn't one) and repeated")
        n, _, notes = D.parse_input("500 bp")
        check(n == D.MAX_PAIRS and any("drawn with" in x for x in notes), "too many base pairs: capped, with a note")
        r = D.build(req("12 base pairs ATGCGTAC"), tmp / "dna" / "helix")
        check(r.ok and {"strand 1 backbone", "strand 2 backbone", "base A", "base T", "base G", "base C"}
              <= nodes_of(r.files["model"]) and r.details["form"] == "double_helix"
              and not entry_problems(r.entry), "a double helix: two backbones, four bases")
        s1, _ = D.backbone_points(12, True)
        turn = sum(np.cross(s1[i], s1[i + 1])[1] for i in range(11))
        check(turn > 0, "the helix is right-handed (counterclockwise seen from above while rising)")
        r2 = D.build(req("12 base pairs ATGCGTAC"), tmp / "dna" / "helix2")
        check(r2.ok and r.files["model"].read_bytes() == r2.files["model"].read_bytes(), "byte-identical")
        r = D.build(req("12 base pairs", "ladder"), tmp / "dna" / "ladder")
        lo, hi = trimesh.load(r.files["model"], force="scene").bounds if r.ok else (np.zeros(3), np.zeros(3))
        check(r.ok and r.details["form"] == "double_ladder" and (hi - lo)[2] < 0.15,
              "ladder: flat (one rung thick)")
        r = D.build(req("8 bp", "single_strand"), tmp / "dna" / "single")
        check(r.ok and "strand 2 backbone" not in nodes_of(r.files["model"]) and r.details["form"] == "single_strand_helix",
              "single_strand: one backbone and its bases")

        # build_assets with a dna-routed asset, saved twice: the second save just keeps it
        run_dir = tmp / "dna_run"
        run_dir.mkdir()
        (run_dir / MANIFEST_NAME).write_text(json.dumps({"tool": "provision_lab", "assets": [
            {"name": "dnaHelixPrefab", "kind": "model", "status": "planned",
             "plan": {"route": "builder:dna", "builder_input": "two turns", "builder_options": []}}]}),
            encoding="utf-8")
        library_path = str(tmp / "lib9")

        def run_build(*extra):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
                code = build_assets.main([str(run_dir), *extra])
            return code, json.loads((run_dir / "build_results.json").read_text(encoding="utf-8"))
        lib.open_store(library_path, create=True)
        code, res = run_build("--save", "--library", library_path)
        a = res["assets"][0]
        check(code == 0 and a["ok"] and a["saved"]["added"] and a["details"]["base_pairs"] == 21,
              f"build_assets builds and saves a dna-routed asset ({a.get('reason') or a.get('save_error') or ''})")
        code, res = run_build("--save", "--library", library_path)
        a = res["assets"][0]
        check(code == 0 and not a["saved"]["added"] and not a["saved"]["replaced"],
              "saving the same builder version again keeps the entry")

        # ── crystal ──
        nacl = small_cif("halite", 5.6402, "F m -3 m", [("Na1", "Na", "", 0, 0, 0), ("Cl1", "Cl", "", 0.5, 0.5, 0.5)])
        srv.file("/cod/1000041.cif", nacl)
        srv.file("/cod/1000099.cif", small_cif("halite", 5.64, "F m -3 m", [("Na1", "Na", "1+", 0, 0, 0),
                                                                          ("Cl1", "Cl", "1-", 0.5, 0.5, 0.5)], True))
        srv.file("/cod/9008468.cif", small_cif("copper", 3.615, "F m -3 m", [("Cu1", "Cu", "", 0, 0, 0)]))
        srv.file("/cod/9008564.cif", small_cif("diamond", 3.567, "F d -3 m :1", [("C1", "C", "", 0, 0, 0)]))
        halite = [{"file": "1000041", "formula": "- Cl Na -", "mineral": "Halite", "sg": "F m -3 m", "Rall": "0.03"},
                  {"file": "1000042", "formula": "- Cl Na -", "mineral": "Halite", "sg": "F m -3 m", "Rall": "0.05"},
                  {"file": "1000001", "formula": "- Cl Na -", "mineral": "Halite", "sg": "P m -3 m", "Rall": "0.01"},
                  {"file": "1000002", "formula": "- Cl Na -", "mineral": "Halite", "sg": "F m -3 m",
                   "status": "retracted"},
                  {"file": "1000003", "formula": "- Br Na -", "mineral": "Halite-like", "sg": "F m -3 m"},
                  {"file": "1000004", "formula": "- Cl Na -", "mineral": "Halite", "sg": "F m -3 m",
                   "flags": "has coordinates,has disorder", "Rall": "0.001"},
                  {"file": "1000005", "formula": "- Cl Na -", "chemname": "Sodium chloride", "sg": "F m -3 m"}]
        srv.json("/cod/result", halite, query={"text": "halite", "format": "json"})
        srv.json("/cod/result", halite[:2], query={"formula": "Cl Na", "format": "json"})
        srv.json("/cod/result", [], query={"text": "table salt", "format": "json"})
        srv.json("/cod/result", [{"file": "9008468", "formula": "- Cu -", "mineral": "Copper", "sg": "F m -3 m"}],
                 query={"formula": "Cu", "format": "json"})
        srv.json("/cod/result", [{"file": "9008564", "formula": "- C -", "mineral": "Diamond", "sg": "F d -3 m"}],
                 query={"text": "diamond", "format": "json"})
        check(X.reduced(X.parse_formula("SiO2")) == X.reduced(X.parse_formula("- O2 Si -"))
              == X.reduced(X.parse_formula("Si3O6")) and X.hill({"Na": 1, "Cl": 1}) == "Cl Na"
              and X.hill({"H": 4, "C": 1, "O": 1}) == "C H4 O" and X.parse_formula("Quartz") is None,
              "formulas compare by composition; Hill order with spaces, as COD writes it")
        check(X.parse_input("halite NaCl") == {"cod_id": None, "name": "halite", "formula": {"Na": 1.0, "Cl": 1.0},
                                               "rest": "halite NaCl"}
              and X.parse_input("COD 9008564")["cod_id"] == "9008564", "inputs: a name and formula, a COD id")
        r = X.build(req("halite NaCl"), tmp / "cr" / "nacl")
        d = r.details if r.ok else {}
        check(r.ok and d["cod_id"] == "1000041" and d["atoms_drawn"] == 27 and d["bonds"] == 54
              and d["radii"] == "ionic" and any("common ones were assumed" in x for x in d["notes"])
              and [a["cod_id"] for a in d["alternatives"]] == ["1000042", "1000004", "1000001"],
              f"halite: named so (not 'sodium chloride'), not retracted, the most common space group, no "
              f"disorder, lowest R; 27 ions and 54 bonds; ionic radii inferred; alternatives recorded "
              f"({r.reason or [a['cod_id'] for a in d.get('alternatives', [])]})")
        check(r.ok and {"Na", "Cl", "cell edges"} == nodes_of(r.files["model"])
              and not entry_problems(r.entry), "one node per element plus the cell edges; a valid entry")
        balls = {}
        if r.ok:
            parts, _ = X.build_parts(X.fetch("1000041")[0], X.cell_sites(X.fetch("1000041")[0]), 1, False, "standard",
                                     {"Na": 1, "Cl": -1})
            for name in ("Na", "Cl"):   # the balls: as wide as they are long (not the sticks)
                spans = [np.ptp(m.vertices, axis=0) for m in parts.meshes[name]]
                balls[name] = max(float(sp[0]) for sp in spans if np.ptp(sp) < 1e-6 * max(sp.max(), 1))
        check(balls and balls["Na"] < balls["Cl"], "Na+ balls are smaller than Cl- balls")
        r = X.build(req("halite NaCl", "block"), tmp / "cr" / "block")
        check(r.ok and r.details["atoms_drawn"] == 125 and r.details["form"] == "block", "block: 2 x 2 x 2 cells, 125 ions")
        r = X.build(req("halite NaCl", "space_filling"), tmp / "cr" / "sf")
        check(r.ok and r.details["bonds"] == 0 and r.details["style"] == "space_filling", "space_filling: no sticks")
        r = X.build(req("table salt NaCl"), tmp / "cr" / "salt")
        check(r.ok and r.details["matched_by"] == "formula" and any("no entry is named" in x for x in r.details["notes"]),
              "a name COD doesn't know falls back to the formula, with a note")
        r = X.build(req("Cu"), tmp / "cr" / "cu")
        check(r.ok and r.details["style"] == "space_filling" and r.details["atoms_drawn"] == 14
              and "only metal atoms" in " ".join(r.details["notes"]), "a metal: 14 touching spheres (fcc)")
        r = X.build(req("diamond C"), tmp / "cr" / "diamond")
        check(r.ok and r.details["atoms_drawn"] == 18 and r.details["bonds"] == 16 and r.details["radii"] == "covalent",
              f"diamond: 18 atoms, 16 covalent bonds ({r.reason or (r.details['atoms_drawn'], r.details['bonds'])})")
        r = X.build(req("COD 1000099"), tmp / "cr" / "byid")
        check(r.ok and r.details["matched_by"] == "id" and r.details["radii"] == "ionic" and not r.details["notes"]
              and r.details["formula"] == "Cl Na", "a COD id; charges from the file; the formula, not the cell's contents")
        r = X.build(req("COD 1000041 halite NaCl"), tmp / "cr" / "idok")
        check(r.ok and r.details["cod_id"] == "1000041" and r.details["matched_by"] == "id"
              and not any("was given" in x for x in r.details["notes"]), "a COD id with its own name and formula is kept")
        r = X.build(req("COD 1000099 diamond C"), tmp / "cr" / "idwrong")
        check(r.ok and r.details["cod_id"] == "9008564" and r.details["matched_by"] == "name and formula"
              and any("COD 1000099 was given, but its atoms are Cl Na" in x for x in r.details["notes"]),
              "a COD id that isn't the named crystal is replaced by a search, with a note")
        srv.json("/cod/result", [{"file": "1000002", "formula": "- Cl Na -", "mineral": "Oldite", "sg": "F m -3 m",
                                  "status": "retracted"}], query={"text": "oldite", "format": "json"})
        r = X.build(req("oldite"), tmp / "cr" / "retracted")
        check(not r.ok and "is retracted" in r.reason, "only retracted entries match: fails, never drawn")
        r = X.build(req("unobtainium"), tmp / "cr" / "none")
        check(not r.ok and "no entry named 'unobtainium'" in r.reason, "an unknown name fails, saying why")
        r1 = X.build(req("halite NaCl"), tmp / "cr" / "again")
        check(r1.ok and r1.files["model"].read_bytes() == (tmp / "cr" / "nacl" / "model.glb").read_bytes(),
              "byte-identical")
        srv.file("/codmain/result", b"refused", status=403)   # a refusal is never retried: fast
        X.COD_HOSTS[:] = [srv.base + "/codmain", srv.base + "/cod"]
        X._ANSWERED.clear()
        structures._CACHE.clear()
        r = X.build(req("halite NaCl"), tmp / "cr" / "mirror")
        asked_main = sum(h.startswith("/codmain/") for h in srv.hits)
        r2 = X.build(req("COD 1000099"), tmp / "cr" / "mirror2")
        check(r.ok and r2.ok and r.details["cif_url"].startswith(srv.base + "/cod/")
              and r.entry["provenance"]["source_url"] == r.details["cif_url"]
              and asked_main == 1 and sum(h.startswith("/codmain/") for h in srv.hits) == 1,
              "the main COD host failing: the mirror answers, is recorded, and is asked first after that")
        srv.file("/codmain/result", b"<html>Unable to connect to the database: Too many connections</html>")
        srv.file("/codmain/1000099.cif", b"<html>Too many connections</html>")
        X.COD_HOSTS[:] = [srv.base + "/codmain", srv.base + "/cod"]
        for text in ("halite NaCl", "COD 1000099"):
            X._ANSWERED.clear()
            structures._CACHE.clear()
            r = X.build(req(text), tmp / "cr" / f"page_{text[:3]}")
            check(r.ok and r.details["cif_url"].startswith(srv.base + "/cod/"),
                  f"an error page sent with 200 by the main COD host: the mirror answers ({text})")
        srv.file("/cod/result", b"down", status=403)
        X.COD_HOSTS[:] = [srv.base + "/codmain", srv.base + "/cod"]
        X._ANSWERED.clear()
        structures._CACHE.clear()
        r = X.build(req("quartz SiO2"), tmp / "cr" / "nohost")
        check(not r.ok and "no Crystallography Open Database host answered" in r.reason
              and "/codmain/" in r.reason and "/cod/" in r.reason, "every COD host failing: both errors in the reason")
    finally:
        srv.close()
        (MM.RCSB_FILES, MM.RCSB_SEARCH, MM.RCSB_GRAPHQL, X.COD_HOSTS[:], MM.CARTOON_MAX_RESIDUES) = saved
        structures._CACHE.clear()


# ── Part 10 ───────────────────────────────────────────────────────────


def part10(tmp: Path) -> None:
    """The headset importer's test bundle (headset_test_bundle.py, #105)."""
    print("\nPart 10: the headset test bundle")
    import bundle as headset_bundle
    import headset_test_bundle as htb

    lab = htb.validated(htb.build_lab())
    objects = lab["modules"][0]["objects"]
    prefabs = {o["prefab"] for o in objects}
    check(set(headset_bundle.PRIMITIVES) <= prefabs,
          "the test lab is valid json_lab and uses every shape name the headset builds")
    check(len(headset_bundle.PRIMITIVES) == 12
          and {"arrowPrimitive", "torusPrimitive", "panelPrimitive"} <= set(headset_bundle.PRIMITIVES),
          "the validator knows the headset's twelve shapes")
    colors = [o["color"] for o in objects if o.get("color")]
    check(any(any(0 < v < 255 for v in c[:3]) for c in colors)
          and not any(headset_bundle.unit_range_color(c) for c in colors),
          "its colors are 0-255 and include mid-range channels")
    names = [o["name"] for o in objects]
    check(len(names) == len(set(names))
          and all(c["target"] in names for clip in lab["modules"][0]["clips"] for c in clip["changes"]),
          "object names are unique and every clip change targets one")

    store = lib.LocalFolderStore(tmp / "libP10", create=True)
    jpg = tmp / "moon.jpg"
    jpg.write_bytes(jpeg_bytes())
    store.put(lib.LibraryEntry(
        asset_id="2k_moon", kind="texture", name="2k_moon", mapping="equirectangular",
        description="Moon", pixels=[64, 32],
        provenance=lib.Provenance(license="CC-BY-4.0", author="Solar System Scope", title="Moon",
                                  source_url="https://example.invalid/moon.jpg")), {"texture": jpg})
    zip_path = htb.build_bundle(tmp / "htb", store.root)
    report = headset_bundle.validate_bundle(zip_path, complete=True)
    check(zip_path.name == "FullTransmissionLab.zip" and report.ok and not report.missing
          and not report.warnings,
          "the bundle is named for the headset's test scene and passes validate --complete cleanly")
    folder = zip_path.with_suffix("")
    info, errors = headset_bundle.inspect_glb((folder / "Models" / "testArrow.glb").read_bytes())
    check(not errors and headset_bundle.TINT_MATERIAL in info["materials"]
          and {"collar", "front", "left"} <= set(info["materials"]),
          "the arrow model has a tint material and three that must keep their colors")
    credits = (folder / "CREDITS.txt").read_text(encoding="utf-8")
    check(credits.startswith("Textures/2k_moon.jpg\n") and "Solar System Scope" in credits
          and "License: CC-BY-4.0" in credits, "the CC-BY texture is credited")
    report = headset_bundle.validate_bundle(htb.build_bundle(tmp / "htb_ph", store.root, placeholder=True))
    check(report.ok and any(htb.MISSING_MODEL in m for m in report.missing),
          "--placeholder adds a prefab nothing provides (missing, by design)")


# ── Part 11 ───────────────────────────────────────────────────────────


def shape_lab() -> dict:
    """A small valid lab with simple shapes and UI-like objects."""
    obj = lambda **kw: {"position": [0, 1, 0], "scale": [1, 1, 1], **kw}  # noqa: E731
    receiver = {"componentType": "pointerReceiver", "draggable": True}
    return {
        "labId": "shape_lab", "courseName": "Test", "objectives": ["see how launch angle sets the range"],
        "modules": [
            {"moduleName": "Launch", "description": "launching a ball", "educationalObjectives": ["a"],
             "objects": [
                 obj(prefab="vectorArrowPrefab", name="velocityArrow", scale=[0.05, 0.4, 0.05],
                     color=[255, 0, 0, 255], components=[{"componentType": "simpleRotation", "rotationTime": 8}]),
                 obj(prefab="VectorArrowPrefab", name="forceArrow"),
                 obj(prefab="groundPlanePrefab", name="ground", texture="grass_texture"),
                 obj(prefab="marsPrefab", name="mars"),
                 obj(prefab="jupiterPrefab", name="jupiter"),
                 obj(prefab="orbitMarkerPrefab", name="orbit"),
                 obj(prefab="heartPrefab", name="heart"),
                 obj(prefab="summaryPanelPrefab", name="summary", scale=[0.6, 0.4, 0.02], color=[20, 30, 60, 255],
                     components=[{"componentType": "textMeshPro", "text": "Key ideas\\nRange"}, receiver]),
                 obj(prefab="historyPanelPrefab", name="history"),
                 obj(prefab="controlPanelPrefab", name="controls", scale=[0.5, 0.02, 0.3], color=[0.9, 0.9, 0.9, 1]),
                 obj(prefab="controlPanelPrefab", name="controlsDragged", components=[receiver]),
                 obj(prefab="sliderPrefab", name="angleSlider", scale=[0.4, 0.05, 0.05]),
                 obj(prefab="textPrefab", name="summaryText",
                     components=[{"componentType": "textMeshPro", "text": "Hello"}]),
             ],
             "clips": [
                 {"clipName": "c1", "autoAdvance": False, "changeMeaning": "Introduces the launcher and its controls.",
                  "narration": "Set the launch angle with the slider. The summary lists the key ideas.",
                  "changes": [
                      {"target": "summary", "color": [0, 0, 0, 255],
                       "components": [{"componentType": "textMeshPro", "text": "Updated"}]},
                      {"target": "history", "components": [{"componentType": "textMeshPro", "text": "Trial 1"}]},
                      {"target": "angleSlider", "position": [0, 2, 0]}]},
             ]},
        ],
    }


def part11(tmp: Path) -> None:
    print("\nPart 11: simple shapes and UI mapping (#109)")
    import numpy as np
    import trimesh

    import audit
    import bundle as headset_bundle
    import provision_lab
    import rewrite_lab
    import routing
    import shapes
    sys.path.insert(0, str(ROOT / "Code" / "Schemas"))
    from json_lab import Lab

    # The shapes and the committed seed list
    seed = {e.asset_id: e for e in lib.load_seed().entries if e.build}
    check(set(seed) == {s.asset_id for s in shapes.PROVIDED.values()}
          and all(seed[s.asset_id].name == s.name and seed[s.asset_id].build.shape == s.shape
                  and seed[s.asset_id].description == s.description
                  and shapes.resolve_params(s.shape, seed[s.asset_id].build.params) == s.params
                  for s in shapes.PROVIDED.values()),
          "the seed list holds the one provided shape, the thin ring, with its build parameters")
    check(set(shapes.PROVIDED) == {"ring"} and shapes.HEADSET_PRIMITIVES == routing.HEADSET_PRIMITIVES
          and tuple(shapes.PRIMITIVE_PREFABS.values()) == headset_bundle.PRIMITIVES
          and shapes.prefab_for("arrow") == "arrowPrimitive" and shapes.prefab_for("ring") == "ringShape"
          and headset_bundle.SAFE_NAME.match("ringShape")
          and rewrite_lab.PANELS["panel"][2] == 0.02,
          "the headset's twelve shapes are named as the headset contract names them; only the "
          "thin ring is a model")
    ok = True
    for name in shapes.PROVIDED:
        a, b = shapes.build(name, None, tmp / "shapes" / name), None
        first = a["files"]["model"].read_bytes()
        b = shapes.build(name, None, tmp / "shapes" / f"{name}_again")
        m = trimesh.load(a["files"]["model"], force="mesh")
        merged = m.copy()
        merged.merge_vertices()
        ok = ok and (first == b["files"]["model"].read_bytes() and lib._is_glb(a["files"]["model"])
                     and abs(float(np.max(m.extents)) - 1.0) < 1e-4
                     and np.allclose((m.bounds[0] + m.bounds[1]) / 2, 0, atol=1e-4)
                     and merged.is_watertight and merged.volume > 0
                     and a["entry"]["triangles"] == len(m.faces) <= lib.MAX_MODEL_TRIANGLES
                     and lib._image_facts(a["files"]["thumbnail"])[0] == "PNG"
                     and headset_bundle.inspect_glb(first) == (
                         {"triangles": len(m.faces), "materials": [headset_bundle.TINT_MATERIAL], "images": []}, [])
                     and not [p for p in lib.check_entry(lib.LibraryEntry(**a["entry"]))
                              if p.level == "error" and "no model file" not in p.message])
    check(ok, "the ring: a GLB in the model convention (unit cube, centered), closed, faces outward, one "
              "material named tint, a thumbnail, byte-identical")
    problems = []
    for shape, params in (("pyramid", None), ("arrow", None), ("ring", {"length": 2}),
                          ("ring", {"tube_radius": -1}), ("ring", {"sections": 2})):
        try:
            shapes.mesh(shape, params)
        except shapes.ShapeError as exc:
            problems.append(str(exc))
    check(len(problems) == 5, "an unknown shape, a headset shape, an unknown or bad parameter: ShapeError")

    # Seeding builds them
    seed_path = tmp / "shape_seed.json"
    doc = {"version": 1, "entries": [e.model_dump(exclude_none=True) for e in seed.values()]}
    seed_path.write_text(json.dumps(doc), encoding="utf-8")
    store = lib.LocalFolderStore(tmp / "libShapes", create=True)
    r1 = lib.seed_library(store, seed_path, log=lambda *_: None)
    errors = [p for p in store.validate()]
    check([r.status for r in r1.results] == ["added"] and not errors
          and all(store.get(i).file("thumbnail") and store.get(i).provenance.builder == "shape"
                  for i in seed),
          "seed builds the ring into the library, with a thumbnail, no problems")
    before = store.identity()
    r2 = lib.seed_library(store, seed_path, log=lambda *_: None)
    check({r.status for r in r2.results} == {"unchanged"} and store.identity() == before,
          "seeding again: unchanged (nothing rebuilt)")
    doc["entries"][0]["build"]["params"]["tube_radius"] = 0.02
    seed_path.write_text(json.dumps(doc), encoding="utf-8")
    old_sha = store.get("shape_ring").file("model").sha256
    r3 = lib.seed_library(store, seed_path, log=lambda *_: None)
    check([r.status for r in r3.results].count("updated") == 1
          and store.get("shape_ring").file("model").sha256 != old_sha,
          "a changed build parameter rebuilds the shape")
    store.path_of("shape_ring", "model").write_bytes(b"damaged")
    r4 = lib.seed_library(lib.LocalFolderStore(tmp / "libShapes"), seed_path, log=lambda *_: None)
    check(next(r for r in r4.results if r.asset_id == "shape_ring").status == "updated"
          and not lib.LocalFolderStore(tmp / "libShapes").validate(), "a damaged file is rebuilt")
    doc["entries"][0]["build"]["params"]["wobble"] = 1
    doc["entries"].append({**doc["entries"][0], "asset_id": "both", "name": "both",
                           "download": {"url": "https://example.org/x.glb"}})
    bad_seed = tmp / "shape_seed_bad.json"
    bad_seed.write_text(json.dumps(doc), encoding="utf-8")
    try:
        lib.load_seed(bad_seed)
        refused = False
    except lib.LibraryError:
        refused = True
    doc["entries"].pop()
    bad_seed.write_text(json.dumps(doc), encoding="utf-8")
    r5 = lib.seed_library(lib.LocalFolderStore(tmp / "libShapes"), bad_seed, log=lambda *_: None)
    check(refused and [r.status for r in r5.results].count("failed") == 1
          and "wobble" in next(r for r in r5.results if r.status == "failed").detail,
          "a built entry with a download is refused; an unknown parameter fails only its shape")

    # Describe and route: the shape and the implied behaviour
    lab = shape_lab()
    Lab.model_validate(lab)
    lab_path = tmp / "shape_lab_output.json"
    lab_path.write_text(json.dumps(lab), encoding="utf-8")
    reqs = audit.audit_lab(lab)
    by = {r.name: r for r in reqs}
    check(by["controlPanelPrefab"].bare_objects == ["controls"] and by["summaryPanelPrefab"].bare_objects == []
          and by["vectorArrowPrefab"].bare_objects == ["forceArrow"],
          "audit: the objects of an asset that carry no behaviour component")
    asked = [by["vectorArrowPrefab"], by["controlPanelPrefab"]]

    def planned(name, **kw):
        return {"name": name, "kind": "model", "description": "d", "search_keywords": ["a", "b"],
                "form": "diagram_element", "route": "shape", "reason": "r", **kw}
    with routing.routing_scope(asked):
        try:
            routing.LabAssetPlan.model_validate({"assets": [
                planned("vectorArrowPrefab"), planned("controlPanelPrefab", shape="pyramid")]})
            text = ""
        except Exception as exc:
            text = str(exc)
        plan = routing.LabAssetPlan.model_validate({"assets": [
            planned("vectorArrowPrefab", shape="arrow", implied_behaviour="point it"),
            planned("controlPanelPrefab", route="ui", form="ui", shape="cube", implied_behaviour=" drag sliders ")]})
    got = {a.name: a for a in plan.assets}
    check(text.count("route shape needs shape") == 2 and "torus" in text and "ring" in text,
          "routing: a shape route without one of the listed shapes -> one error naming them")
    check(got["vectorArrowPrefab"].shape == "arrow" and got["vectorArrowPrefab"].implied_behaviour is None
          and got["controlPanelPrefab"].shape is None and got["controlPanelPrefab"].implied_behaviour == "drag sliders",
          "routing: shape only on the shape route, implied_behaviour only on the ui route")
    prompt = routing.build_prompt(lab, asked)
    schema = routing.PlannedAsset.model_json_schema()
    check("SHAPES" in prompt and "- arrow:" in prompt and "- cube:" in prompt and "implied_behaviour" in prompt
          and "shape" not in schema["required"] and "implied_behaviour" not in schema["required"],
          "the prompt lists every shape; both new fields are optional in the tool schema")

    # A dry run, then the rewrite. The library: the shapes, an alias and two textures.
    jpg = tmp / "shape_tex.jpg"
    jpg.write_bytes(jpeg_bytes())
    store = lib.LocalFolderStore(tmp / "libShapes")
    for tex in ("2k_jupiter", "2k_mars"):
        store.put(lib.LibraryEntry(asset_id=tex, kind="texture", name=tex, mapping="equirectangular",
                                   description=tex, pixels=[64, 32],
                                   provenance=lib.Provenance(license="CC0-1.0")), {"texture": jpg})
    store.put(lib.LibraryEntry(asset_id="text_prefab", kind="model", name="textPrefab", builtin=True,
                               description="text", review="builtin"))
    store.add_alias("shape_ring", "orbitMarkerPrefab")
    libdir = str(tmp / "libShapes")
    out = tmp / "shape_out"
    router = fake_router({
        "reuse": {"jupiterPrefab": {"decision": "textured_shape", "shape": "sphere", "texture_id": "2k_jupiter"}},
        "vectorArrowPrefab": {"route": "shape", "form": "diagram_element", "shape": "arrow"},
        "groundPlanePrefab": {"route": "shape", "form": "diagram_element", "shape": "plane"},
        "marsPrefab": {"route": "shape", "form": "textured_primitive", "shape": "sphere",
                       "search_keywords": ["mars texture map", "mars surface"]},
        "summaryPanelPrefab": {"route": "ui", "form": "ui"},
        "historyPanelPrefab": {"route": "ui", "form": "ui", "same_as": "summaryPanelPrefab"},
        "controlPanelPrefab": {"route": "ui", "form": "ui", "implied_behaviour": "drag sliders to set the launch"},
        "sliderPrefab": {"route": "ui", "form": "ui", "implied_behaviour": "drag it to set the angle"}})

    def dry_run():
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            code = provision_lab.main([str(lab_path), "--dry-run", "--library", libdir],
                                      call_fn=router, output_root=out)
        folder = max(out.rglob("provisioning_manifest.json"), key=os.path.getmtime).parent
        return code, buf.getvalue(), folder

    code, text, run_dir = dry_run()
    manifest = json.loads((run_dir / "provisioning_manifest.json").read_text(encoding="utf-8"))
    gaps = {i["name"]: i for i in manifest["review_items"]}
    recs = {a["name"]: a for a in manifest["assets"]}
    check(code == 0 and set(gaps) == {"controlPanelPrefab", "sliderPrefab"}
          and gaps["controlPanelPrefab"]["objects"] == ["controls"]
          and gaps["controlPanelPrefab"]["gap"] == "implied_behaviour" and gaps["sliderPrefab"]["route"] == "ui"
          and recs["controlPanelPrefab"]["status"] == "planned"
          and recs["controlPanelPrefab"]["behaviour_gap"]["objects"] == ["controls"]
          and "2 with implied behaviour" in text,
          "dry run: implied behaviour with no component is in review_items; the asset is still planned")
    check(recs["orbitMarkerPrefab"]["status"] == "available" and recs["orbitMarkerPrefab"]["library"]["matched"] == "alias"
          and recs["vectorArrowPrefab"]["plan"]["shape"] == "arrow" and "arrow:" in text,
          "dry run: a lab name aliased to a provided shape is available; the plan records each shape")

    def writer(response_model, messages, max_retries):
        ids = re.findall(r"^PANEL (\S+)$", messages[0]["content"], flags=re.M)
        writer.prompt, writer.ids = messages[0]["content"], ids
        if writer.fail:
            raise RuntimeError("no service")
        return response_model.model_validate({"panels": [
            {"id": i.upper(), "title": "" if "lider" in i else "Controls",
             "body": "Launch angle" if "lider" in i else "Set the launch angle.\nThen press launch."}
            for i in ids]})
    writer.fail = False

    def rewrite_run(*args, call_fn=writer, folder=None):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            code = rewrite_lab.main([str(folder or run_dir), "--library", libdir, *args], call_fn=call_fn)
        return code, buf.getvalue()

    code, text = rewrite_run()
    res = json.loads((run_dir / "rewrite_results.json").read_text(encoding="utf-8"))
    new = json.loads((run_dir / "rewritten" / lab_path.name).read_text(encoding="utf-8"))
    Lab.model_validate(new)
    objs = {o["name"]: o for o in new["modules"][0]["objects"]}
    check(code == 0 and res["status"] == "rewritten" and res["checks"]["valid_lab"] and res["checks"]["components_kept"]
          and json.loads(lab_path.read_text(encoding="utf-8")) == lab,
          "rewrite: a valid Lab with every component kept; the original is untouched")
    check(objs["velocityArrow"]["prefab"] == "arrowPrimitive" and objs["forceArrow"]["prefab"] == "arrowPrimitive"
          and objs["velocityArrow"]["scale"] == [0.05, 0.4, 0.05] and objs["velocityArrow"]["color"] == [255, 0, 0, 255]
          and objs["velocityArrow"]["components"] == lab["modules"][0]["objects"][0]["components"]
          and objs["ground"]["prefab"] == "planePrimitive" and objs["ground"]["texture"] == "grass_texture"
          and objs["orbit"]["prefab"] == "ringShape" and objs["heart"]["prefab"] == "heartPrefab"
          and all(o["prefab"] in headset_bundle.PRIMITIVES for n, o in objs.items()
                  if n in ("velocityArrow", "ground", "mars", "jupiter", "summary", "history", "controls")),
          "shapes: a headset shape by the contract's name, scale, color and components kept; an alias "
          "hit names its entry (the ring model); other routes are left alone")
    check(objs["jupiter"]["prefab"] == "spherePrimitive" and objs["jupiter"]["texture"] == "2k_jupiter"
          and objs["mars"]["prefab"] == "spherePrimitive" and "texture" not in objs["mars"]
          and [i["name"] for i in res["images_pending"]] == ["marsPrefab"]
          and res["images_pending"][0]["search_keywords"] == ["mars texture map", "mars surface"]
          and res["counts"]["objects_left_for_other_routes"] == {"search": 1},
          "a textured shape takes its library texture; a shape still needing an image is listed, not faked")
    summary, kids = objs["summary"], [o for o in new["modules"][0]["objects"] if o.get("parent") == "summary"]
    check(summary["prefab"] == "cubePrimitive" and summary["scale"] == [0.6, 0.4, 0.02]
          and summary["color"] == [20, 30, 60, 255] and summary["components"] == [{"componentType": "pointerReceiver", "draggable": True}]
          and len(kids) == 1 and kids[0]["prefab"] == "textPrefab" and kids[0]["name"] == "summaryText2"
          and kids[0]["components"] == [{"componentType": "textMeshPro", "text": "Key ideas\\nRange"}]
          and kids[0]["position"][2] < -0.5 and "summary" not in writer.ids,
          "ui: the panel keeps its name, scale, color and components; the lab's own text moves, "
          "unchanged, to a textPrefab child in front (a name already taken is not reused)")
    sx, sy, sz = kids[0]["scale"]
    check(abs(sx * 0.6 - sy * 0.4) < 1e-3 and abs(sx * 0.6 - sz * 0.02) < 1e-3 and sy * 0.4 * 30 / 72 * 2 * 1.25 <= 0.4,
          "the child's scale undoes the panel's, and its two lines fit the panel")
    changes = new["modules"][0]["clips"][0]["changes"]
    check(changes[0] == {"target": "summary", "color": [0, 0, 0, 255]}
          and changes[1] == {"target": "summaryText2", "components": [{"componentType": "textMeshPro", "text": "Updated"}]}
          and changes[2] == {"target": "historyText", "components": [{"componentType": "textMeshPro", "text": "Trial 1"}]}
          and changes[3] == {"target": "angleSlider", "position": [0, 2, 0]} and len(changes) == 4,
          "clip changes stay on the panel; their text goes to the child (an emptied change is dropped)")
    history = next(p for p in res["panels"] if p["object"] == "history")
    check(history["text_source"] == "clips" and objs["historyText"]["components"][0]["text"] == ""
          and objs["history"]["prefab"] == "panelPrimitive" and history["panel"] == "panel"
          and abs(objs["historyText"]["position"][2] + 0.015) < 1e-6,
          "a panel merged into another is mapped too; text a later clip writes starts empty; a uniform "
          "scale takes the headset's panel, its text just in front of z = -0.01")
    flat, flat_kids = objs["controls"], [o for o in new["modules"][0]["objects"] if o.get("parent") == "controls"]
    check(set(writer.ids) == {"m1/controls", "m1/controlsDragged", "m1/angleSlider"}
          and [k["name"] for k in flat_kids] == ["controlsTitle", "controlsText"]
          and all(k["eulerAngles"] == [90, 0, 0] and k["position"][1] > 0.5 for k in flat_kids)
          and flat_kids[0]["position"][2] > flat_kids[1]["position"][2]
          and flat_kids[0]["components"][0]["color"] == [20, 20, 20, 255]
          and "\n" in flat_kids[1]["components"][0]["text"]
          and [o["components"][0]["text"] for o in new["modules"][0]["objects"] if o.get("parent") == "angleSlider"]
          == ["Launch angle"] and "drag it to set the angle" in writer.prompt,
          "one text call for the panels with no text: a title and a body, dark on a light panel (0-1 "
          "colors read); a panel lying flat carries them on top")
    check(objs["controlsDragged"]["components"] == [{"componentType": "pointerReceiver", "draggable": True}]
          and sorted(i["object"] for i in res["review_items"]) == ["angleSlider", "controls"]
          and all(i["gap"] == "implied_behaviour" for i in res["review_items"])
          and res["counts"]["by_text_source"] == {"clips": 1, "lab": 1, "llm": 3}
          and res["counts"]["text_overflow"] == 0 and res["settings"]["primitive_prefabs"]["cube"] == "cubePrimitive"
          and lib._image_facts(run_dir / "preview" / "ui_panels.png")[0] == "PNG",
          "results: implied-behaviour gaps per object in review_items, counts, the primitive names used, "
          "and a preview sheet")

    code, text = rewrite_run("--no-llm", "--panel", "cube", "--no-preview", call_fn=None)
    res2 = json.loads((run_dir / "rewrite_results.json").read_text(encoding="utf-8"))
    new2 = json.loads((run_dir / "rewritten" / lab_path.name).read_text(encoding="utf-8"))
    names = {o["name"]: o for o in new2["modules"][0]["objects"]}
    check(code == 0 and res2["text"] is None and res2["counts"]["by_text_source"] == {"clips": 1, "lab": 1, "name": 3}
          and names["angleSliderTitle"]["components"][0]["text"] == "Angle Slider"
          and names["history"]["prefab"] == "cubePrimitive" and res2["checks"]["valid_lab"],
          "--no-llm: no call, a panel with no text gets its name; --panel cube")
    writer.fail = True
    code, text = rewrite_run()
    res3 = json.loads((run_dir / "rewrite_results.json").read_text(encoding="utf-8"))
    check(code == 1 and "no service" in res3["text"]["error"] and res3["status"] == "rewritten"
          and res3["counts"]["by_text_source"].get("name") == 3 and "the panel text call failed" in text,
          "a failed text call: exit 1, the lab still rewritten with names as titles")
    writer.fail = False
    with rewrite_lab.panel_text_scope(["m1/a", "m1/b"]):
        try:
            rewrite_lab.PanelTexts.model_validate({"panels": [
                {"id": "m1/a", "title": "x" * 80, "body": ""}, {"id": "m1/a", "title": "t", "body": ""},
                {"id": "m9/z", "title": "t", "body": ""}]})
            text = ""
        except Exception as exc:
            text = str(exc)
    check(all(w in text for w in ("at most 60", "more than once", "not one of the listed", "missing: m1/b")),
          "panel text: every problem in one error")

    other = tmp / "shape_other"
    other.mkdir()
    (other / "provisioning_manifest.json").write_text(json.dumps({**manifest, "status": "audited"}), encoding="utf-8")
    code_audited = rewrite_run(folder=other)[0]
    (other / "provisioning_manifest.json").write_text(json.dumps(
        {**manifest, "source": {**manifest["source"], "labId": "another"}}), encoding="utf-8")
    code_lab = rewrite_run(folder=other)[0]
    check(rewrite_run(folder=tmp / "nowhere")[0] == 2 and code_audited == 2 and code_lab == 2
          and rewrite_run("--model", "no-such-model", call_fn=None)[0] == 2
          and not (other / "rewrite_results.json").exists(),
          "CLI: no manifest, a plan that isn't planned, another lab, an unknown model -> exit 2")

    # Review fixes: clip text sizes its label, sideways boards, mirrored panels, clip-added components
    long_text = "x" * 120
    fix_lab = {"labId": "fix", "modules": [{"moduleName": "m", "objects": [
        {"prefab": "infoBoardPrefab", "name": "late", "scale": [1.2, 0.6, 0.05]},
        {"prefab": "infoBoardPrefab", "name": "sideways", "scale": [0.05, 1, 1.5]},
        {"prefab": "infoBoardPrefab", "name": "mirrored", "scale": [-1, 0.5, 0.05]}],
        "clips": [{"clipName": "c", "changes": [
            {"target": "late", "components": [{"componentType": "textMeshPro", "text": long_text, "fontSize": 40},
                                              {"componentType": "pointerReceiver"}]}]}]}]}
    fix_dec = {("model", "infoboardprefab"): {"how": "ui", "description": "a board", "implied_behaviour": "press it"}}
    fixed, fix_rec = rewrite_lab.rewrite(fix_lab, fix_dec, {}, no_text=True)
    kids = {o["parent"]: o for o in fixed["modules"][0]["objects"] if o.get("parent")}
    late_width = kids["late"]["scale"][0] * 1.2 * (40 / 72) * rewrite_lab.CHAR_WIDTH * len(long_text)
    check(late_width <= 1.2 and fixed["modules"][0]["clips"][0]["changes"][-1]["target"] == kids["late"]["name"],
          "rewrite: a label a later clip fills is sized for that clip's text")
    check(rewrite_lab.text_face([0.05, 1, 1.5], "cube") == "side" and kids["sideways"]["eulerAngles"] == [0, 90, 0]
          and kids["sideways"]["position"][0] < -0.5
          and rewrite_lab.face_size([0.05, 1, 1.5], "cube") == (1.5, 1.0),
          "rewrite: a board thin in X carries its text on its wide -X face")
    check(kids["mirrored"]["scale"][0] < 0 < kids["mirrored"]["scale"][1],
          "rewrite: text under a mirrored panel is not mirrored with it")
    check({i["object"] for i in fix_rec["review_items"]} == {"sideways", "mirrored"},
          "rewrite: a component a later clip adds is not an implied-behaviour gap")
    old_dir = tmp / "old_plan"
    old_dir.mkdir()
    (old_dir / "provisioning_manifest.json").write_text(json.dumps({
        "tool": "provision_lab", "status": "planned", "source": {"input": "x.json", "labId": "x"},
        "assets": [{"name": "orbitPrefab", "kind": "model", "status": "planned", "plan": {"route": "shape"}}]}))
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()) as err:
        code = rewrite_lab.main([str(old_dir), "--no-llm"])
    check(code == 2 and "without saying which shape" in err.getvalue(),
          "CLI: a plan from before #109 (a shape route with no shape) -> exit 2, redo the dry run")
    wrong = lib.SeedEntry(asset_id="shape_ring", kind="model", name="thinRing", description="d",
                          build=lib.SeedBuild(shape="ring"))
    res_wrong = lib._seed_built(lib.LocalFolderStore(tmp / "wrong_name_lib", create=True), wrong, lambda *_: None)
    check(res_wrong.status == "failed" and "shapes.py calls it" in res_wrong.detail,
          "seed: a built entry named differently from shapes.py is refused")

    # Every wave-2 lab, with a plan made by rule (names that say panel, arrow, ring, ...)
    ui_words = re.compile(r"panel|board|slider|button|card|readout|label|menu|legend")
    shape_words = (("arrow", "arrow"), ("vector", "arrow"), ("ring", "ring"), ("orbit", "ring"),
                   ("plane", "plane"), ("ground", "plane"), ("platform", "cube"), ("grid", "grid"),
                   ("cone", "cone"), ("dome", "dome"), ("block", "cube"))
    labs = bad = panels = shaped = 0
    for f in sorted((ROOT / "Artifacts" / "Data" / "Benchmark" / "Outputs").glob("*json_lab*_output.json")):
        try:
            wave = audit.load_lab(f)
        except audit.InputError:
            continue   # an L1 outline
        assets = []
        for r in audit.audit_lab(wave):
            rec = {"name": r.name, "kind": r.kind, "status": "planned",
                   "plan": {"route": "search", "form": "object", "description": "d"}}
            n = r.name.lower()
            if r.kind == "model" and n == "textprefab":
                continue
            if r.kind == "model" and ui_words.search(n):
                rec["plan"] = {"route": "ui", "form": "ui", "description": "a panel", "implied_behaviour": "use it"}
            elif r.kind == "model" and any(w in n for w, _ in shape_words):
                rec["plan"] = {"route": "shape", "form": "diagram_element", "description": "d",
                               "shape": next(s for w, s in shape_words if w in n)}
            assets.append(rec)
        decisions, _ = rewrite_lab.asset_decisions({"assets": assets}, {})
        done, record = rewrite_lab.rewrite(wave, decisions, {}, no_text=True)
        result = rewrite_lab.check(wave, done, record)
        labs += 1
        bad += bool(result["problems"])
        panels += len(record["panels"])
        shaped += sum(len(a["objects"]) for a in record["assets"] if a["how"] == "shape")
    check(labs > 100 and bad == 0 and panels > 100 and shaped > 100,
          f"all {labs} wave-2 labs rewrite into valid Labs with every component kept "
          f"({panels} panels, {shaped} shape objects, by a rule-made plan)")


def part12(tmp: Path) -> None:
    """The normalize step (#113): simplify (pymeshlab), textures, unit cube, GLB."""
    print("\nPart 12: normalizing models (#113)")
    import numpy as np
    import trimesh
    from PIL import Image
    import normalize as norm
    sys.path.insert(0, str(ROOT / "Code" / "Narration"))
    import bundle
    why = norm.simplify_available()
    if why:
        print(f"  skip {why}: simplifying wasn't exercised")
    folder = tmp / "normalize"
    folder.mkdir()

    # A textured sphere: 4096 px texture, a named material, ~20k triangles.
    sphere = trimesh.creation.uv_sphere(radius=2.0, count=[100, 100])
    v = sphere.vertices / 2.0
    uv = np.column_stack([0.5 + np.arctan2(v[:, 1], v[:, 0]) / (2 * np.pi),
                          0.5 + np.arcsin(np.clip(v[:, 2], -1, 1)) / np.pi])
    grid = (np.indices((64, 64)).sum(axis=0) % 2 * 200 + 30).astype("uint8")
    img = Image.fromarray(np.stack([grid, grid // 2, 255 - grid], -1)).resize((4096, 4096), Image.NEAREST)
    mat = trimesh.visual.material.PBRMaterial(name="skin", baseColorTexture=img)
    sphere.visual = trimesh.visual.TextureVisuals(uv=uv, material=mat)
    src = folder / "textured.glb"
    trimesh.Scene(sphere).export(src)
    before = norm.triangle_count(norm.load(src))
    # Two copies of one vertex-colored mesh (instancing counts twice).
    ico = trimesh.creation.icosphere(subdivisions=5)
    ico.visual.vertex_colors = np.column_stack([(ico.vertices[:, :3] * 127 + 128).astype("uint8"),
                                                np.full(len(ico.vertices), 255, "uint8")])
    scene = trimesh.Scene()
    scene.add_geometry(ico, node_name="a", geom_name="ico")
    scene.graph.update(frame_from=scene.graph.base_frame, frame_to="b", geometry="ico",
                       matrix=trimesh.transformations.translation_matrix([3, 0, 0]))
    inst = folder / "instanced.glb"
    scene.export(inst)
    check(norm.uses(norm.load(inst)) == {"ico": 2} and norm.triangle_count(norm.load(inst)) == 2 * len(ico.faces),
          "a mesh used by two nodes counts twice toward the budget")

    out = folder / "small"
    got = norm.normalize_model(src, out, max_triangles=before + 10, max_side=2048)
    info, problems = bundle.inspect_glb((out / "model.glb").read_bytes())
    check(not got["simplified"] and got["triangles"] == before and max(got["bounds"]) == 1.0
          and any("2048" in m for m in got["modifications"]) and not problems
          and (out / "thumbnail.png").is_file(),
          "a model within the budget is not simplified; its 4096 px texture is resized to 2048, unit cube, valid GLB")
    glb = trimesh.load(out / "model.glb", force="scene")
    tex = [g.visual.material for g in glb.geometry.values()][0]
    check(tex.name == "skin" and tex.baseColorTexture.size == (2048, 2048)
          and tex.baseColorTexture.format == "JPEG",
          "the material keeps its name; an opaque texture is stored as JPEG")
    check(norm.normalize_model(src, folder / "again", max_triangles=before + 10, max_side=2048)["triangles"] == before
          and (folder / "again" / "model.glb").read_bytes() == (out / "model.glb").read_bytes(),
          "byte-identical for the same input")

    try:
        norm.normalize_model(src, folder / "refused", max_triangles=1000, simplify=False)
        refused = None
    except norm.OverBudgetError as exc:
        refused = str(exc)
    check(refused and str(before) in refused and not (folder / "refused" / "model.glb").exists(),
          "over the budget without simplifying -> OverBudgetError, nothing written")
    if why:
        return
    budget = 3000
    out = folder / "simplified"
    got = norm.normalize_model(src, out, max_triangles=budget, max_side=2048)
    glb = trimesh.load(out / "model.glb", force="scene")
    geom = list(glb.geometry.values())[0]
    info, problems = bundle.inspect_glb((out / "model.glb").read_bytes())
    check(got["simplified"] and got["triangles_before"] == before and budget * 0.5 < got["triangles"] <= budget
          and info["triangles"] == got["triangles"] and not problems
          and any(m.startswith(f"simplified from {before} to") and "texture coordinates" in m
                  for m in got["modifications"]),
          f"a textured model is simplified with its texture coordinates ({before} -> {got['triangles']})")
    check(isinstance(geom.visual, trimesh.visual.TextureVisuals) and geom.visual.uv is not None
          and geom.visual.material.name == "skin" and len(geom.visual.uv) == len(geom.vertices)
          and 0 <= geom.visual.uv.min() and geom.visual.uv.max() <= 1,
          "...and keeps its texture, material name and a texture coordinate per vertex")
    out = folder / "colors"
    got = norm.normalize_model(inst, out, max_triangles=4000)
    glb = trimesh.load(out / "model.glb", force="scene")
    geom = list(glb.geometry.values())[0]
    cols = geom.visual.vertex_colors[:, :3].astype(float)
    check(got["simplified"] and got["triangles"] <= 4000 and norm.uses(glb) == {next(iter(glb.geometry)): 2}
          and cols.std() > 20 and len(np.unique(cols, axis=0)) > 50,
          "vertex colors survive simplifying, and both nodes still share one mesh")


def part13(tmp: Path) -> None:
    """The full run (#113): plan, build, search, assemble, rewrite and bundle, offline."""
    print("\nPart 13: the full run (#113): plan, build, search, assemble, rewrite, bundle")
    import trimesh
    import build_assets
    import build_composites
    import composite as C
    import package
    import provision_lab
    import rewrite_lab
    import search_assets as S
    import sources as src
    sys.path.append(str(ROOT / "Code" / "Narration"))
    import bundle

    base = tmp / "full"
    base.mkdir()
    store = lib.LocalFolderStore(base / "library", create=True)
    img = base / "mars.jpg"
    img.write_bytes(jpeg_bytes())
    store.put(lib.LibraryEntry(asset_id="mars_map", kind="texture", name="2k_mars", description="Mars",
                               mapping="equirectangular", pixels=[64, 32],
                               provenance=lib.Provenance(license="CC-BY-4.0", author="Solar System Scope",
                                                         title="2k_mars", source_url="https://example.org/m.jpg")),
              {"texture": img})
    store.put(lib.LibraryEntry(asset_id="moveable_sphere", kind="model", name="moveableSphere", builtin=True,
                               review="builtin", description="a sphere students drag"))
    heart_glb = base / "heart_source.glb"
    trimesh.Scene(trimesh.creation.icosphere(subdivisions=2)).export(heart_glb)

    class FakeSource(src.Source):
        name, kinds = "fake", ("model",)

        def search(self, queries, kind, limit=src.PER_SOURCE):
            if not any("heart" in q.lower() for q in queries):
                return []
            return [src.Candidate(source="fake", id="h1", kind="model", name="Heart Model",
                                  page_url="https://example.org/heart", thumbnail_url=None,
                                  license="CC-BY-4.0", author="Tester", format="glb", triangles=320)]

        def fetch(self, cand, dest_dir):
            dest_dir.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(heart_glb, dest_dir / "heart.glb")
            return dest_dir / "heart.glb"

    obj = lambda **kw: {"position": [0, 0, 0], "scale": [0.3, 0.3, 0.3], **kw}  # noqa: E731
    lab = {
        "labId": "full_run_lab", "courseName": "Test", "objectives": ["see things"],
        "modules": [{
            "moduleName": "One", "description": "first", "educationalObjectives": ["a"],
            "objects": [
                obj(prefab="dnaHelixPrefab", name="helix", color=[0.5, 0.2, 0.9, 1]),
                obj(prefab="bigArrowPrefab", name="pointer"),
                obj(prefab="infoPanelPrefab", name="info", scale=[1, 0.6, 0.02],
                    components=[{"type": "TextMeshProComponent", "text": "Key ideas"}]),
                obj(prefab="heartPrefab", name="heart"),
                obj(prefab="gizmoPrefab", name="gizmo"),
                obj(prefab="valvePrefab", name="valve"),
                obj(prefab="moveableSphere", name="mars", texture="2k_mars"),
                obj(prefab="moveableSphere", name="wall", texture="brickWall"),
                obj(prefab="spinnerPrefab", name="spinner"),
            ],
            "clips": [{"clipName": "c1", "audioClip": "c1_voice", "autoAdvance": False,
                       "changeMeaning": "Shows every object of the lab at once.",
                       "narration": "Here is the helix, the heart, its valve and a gizmo."}]}],
    }
    lab_path = base / "full_run_lab_output.json"
    lab_path.write_text(json.dumps(lab), encoding="utf-8")

    routes = fake_router({
        "dnaHelixPrefab": {"route": "builder:dna", "form": "structure", "builder_input": "two turns",
                           "builder_options": []},
        "bigArrowPrefab": {"route": "shape", "form": "diagram_element", "shape": "arrow"},
        "infoPanelPrefab": {"route": "ui", "form": "ui"},
        "heartPrefab": {"route": "search", "form": "organism", "search_keywords": ["human heart", "heart"]},
        "gizmoPrefab": {"route": "composite", "form": "object", "must_be_right": ["two parts"]},
        "valvePrefab": {"route": "search", "form": "organism", "search_keywords": ["mitral valve", "valve"],
                        "must_be_right": ["a ring with flaps"]},
        "brickWall": {"route": "draw", "form": "diagram"},
        "spinnerPrefab": {"route": "component", "form": "other"},
    })
    plan = {"design_notes": "two boxes", "parts": [
        {"name": "base", "shape": "box", "size": [1, 0.3, 1], "relation": "at", "color": [120, 120, 120]},
        {"name": "top", "shape": "sphere", "size": [0.5, 0.5, 0.5], "relation": "on_top_of", "target": "base",
         "color": [200, 60, 60]}]}
    seen = {"calls": Counter(), "valve_passes": False}

    def fake(response_model, messages, max_retries):
        name = response_model.__name__
        seen["calls"][name] += 1
        if name in ("ReusePlan", "LabAssetPlan"):
            return routes(response_model, messages, max_retries)
        content = messages[0]["content"]
        text = content if isinstance(content, str) else "\n".join(c for c in content if isinstance(c, str))
        if response_model is S.CandidateRanking:
            nums = re.findall(r"Candidate (\d+): (.+?) \(from", text)
            return response_model.model_validate({"ranking": [
                {"number": int(n), "fits": "Heart" in nm, "reason": "test"} for n, nm in nums]})
        if response_model is C.CompositePlan:
            return response_model.model_validate(plan)
        if response_model is C.CompositeReview:
            asset = re.search(r"name in the lab: (\w+)", text).group(1)
            ok = asset != "valvePrefab" or seen["valve_passes"]
            return response_model.model_validate({
                "seen": "two shapes", "passes": ok, "problems": [] if ok else ["no flaps"],
                "facts": [{"number": 1, "met": ok, "note": "checked"}]})
        raise AssertionError(f"unexpected call for {name}")

    saved_sources = dict(src.SOURCES)
    saved_env_file = S.ENV_FILE
    src.SOURCES.clear()
    src.SOURCES["fake"] = FakeSource()
    S.ENV_FILE = None

    def run(*args):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            code = provision_lab.main(list(args), call_fn=fake, output_root=base / "out")
        return code, buf.getvalue()

    try:
        code, text = run(str(lab_path), "--library", str(base / "library"), "--run-group", "t")
        runs = sorted((base / "out" / "t").iterdir())
        run_dir = runs[-1]
        m = json.loads((run_dir / provision_lab.MANIFEST).read_text(encoding="utf-8"))
        r = m.get("run") or {}
        by = {a["name"]: a for a in r.get("assets") or []}
        st = {n: a["status"] for n, a in by.items()}
        check(code == 3 and r.get("status") == "needs_review" and m["status"] == "planned"
              and st == {"dnaHelixPrefab": "built", "bigArrowPrefab": "shape", "infoPanelPrefab": "ui",
                         "heartPrefab": "found", "gizmoPrefab": "assembled", "valvePrefab": "needs_review",
                         "moveableSphere": "library", "2k_mars": "library", "brickWall": "unsupported",
                         "spinnerPrefab": "flagged"},
              f"one command plans, builds, searches, assembles and bundles; exit 3, needs review ({st}, exit {code})")
        check(by["valvePrefab"]["route"] == "search, then composite" and "the composite's review" in
              by["valvePrefab"]["reason"] and "#118" in by["brickWall"]["reason"],
              "what search found no match for is assembled; reasons for a reviewer are kept")
        b = r.get("bundle") or {}
        zip_path = ROOT / b["zip"] if not Path(b.get("zip", "")).is_absolute() else Path(b["zip"])
        report = bundle.validate_bundle(zip_path)
        folder = zip_path.with_suffix("")
        shipped = sorted(x["file"] for x in b.get("shipped") or [])
        check(zip_path.name == "FullRunLab.zip" and report.ok and b["validation"]["ok"]
              and shipped == ["Models/dnaHelixPrefab.glb", "Models/gizmoPrefab.glb", "Models/heartPrefab.glb",
                              "Models/valvePrefab.glb", "Textures/2k_mars.jpg"]
              and sorted(x["name"] for x in b["missing"]) == ["brickWall", "spinnerPrefab"]
              and sorted(report.missing) == sorted(b["validation"]["missing"]) and len(report.missing) == 2
              and not report.complete,
              "the zip: a model per provided asset, the library texture; the placeholders are the only things missing")
        check(sorted((x["kind"], x["name"]) for x in report.missing_refs)
              == [("model", "spinnerPrefab"), ("texture", "brickWall")]
              and b["validation"]["missing_unexpected"] == [],
              "missing files are matched to the placeholders by kind and name, not by their text")
        out = json.loads(next(p for p in folder.glob("*.json")).read_text(encoding="utf-8"))
        objs = {o["name"]: o for o in out["modules"][0]["objects"]}
        check(objs["pointer"]["prefab"] == "arrowPrimitive" and objs["info"]["prefab"] in ("cubePrimitive", "panelPrimitive")
              and any(o.get("parent") == "info" for o in objs.values())
              and objs["helix"]["color"] == [128, 51, 230, 255] and b["colors_converted"] == 1
              and objs["heart"]["prefab"] == "heartPrefab" and objs["wall"]["texture"] == "brickWall",
              "the bundled lab: shapes and panels rewritten, provided models under their lab names, 0-1 colors converted")
        check("audioClip" not in out["modules"][0]["clips"][0] and b["audio_removed"] == ["c1_voice"]
              and "1 clip audio name(s) removed" in text,
              "a bundle without narration drops its clips' audio names (as narration does), so it validates")
        credits = (folder / bundle.CREDITS_FILE).read_text(encoding="utf-8")
        check("Textures/2k_mars.jpg" in credits and "Solar System Scope" in credits
              and "Models/heartPrefab.glb" in credits and "Tester" in credits and "CC-BY-4.0" in credits
              and b["credits"] == 5,
              "CREDITS.txt lists every shipped file, the CC-BY ones with their author")
        check(m["run"]["llm_cost_usd"].keys() >= {"plan", "search", "composite", "rewrite"}
              and len(m["run"]["runs"]) == 1 and m["run"]["settings"]["library"] == str(base / "library"),
              "the manifest records the settings, each step's exit code, costs and one entry per run")

        # --resume: nothing decided is redone; a review that now passes is not asked again either.
        seen["calls"].clear()
        built_before = (run_dir / "built").stat().st_mtime_ns
        code, text = run("--resume", str(run_dir))
        m2 = json.loads((run_dir / provision_lab.MANIFEST).read_text(encoding="utf-8"))
        check(code == 3 and not seen["calls"] and len(m2["run"]["runs"]) == 2
              and "kept" in text and (run_dir / "built").stat().st_mtime_ns == built_before
              and {a["name"]: a["status"] for a in m2["run"]["assets"]} == st,
              f"--resume redoes nothing already decided: no LLM call, builds kept ({dict(seen['calls'])})")
        code2, _ = run("--resume", str(run_dir), "--save")
        check(code2 == 2, "--resume takes only the run folder")
        check(not any(m2["run"]["runs"][1]["llm_cost_usd"].values())
              and provision_lab._total_cost({"llm": None, "run": {"runs": [
                  {"llm_cost_usd": {"composite": 0.4}}, {"llm_cost_usd": {"composite": 0.05, "search": 0.01}}]}})
              == {"plan": 0.0, "search": 0.01, "composite": 0.45, "rewrite": 0.0},
              f"each run records only its own spend; the run's cost is the sum over every run "
              f"({m2['run']['runs'][1].get('llm_cost_usd')})")

        # A rewrite that fails its checks leaves the earlier bundle (folder, zip, record) as it was.
        zip_before = zip_path.read_bytes()
        saved_check = rewrite_lab.check
        rewrite_lab.check = lambda *a, **k: {**saved_check(*a, **k), "problems": ["a test problem"]}
        try:
            code, _ = run("--resume", str(run_dir))
        finally:
            rewrite_lab.check = saved_check
        mf = json.loads((run_dir / provision_lab.MANIFEST).read_text(encoding="utf-8"))
        check(code == 1 and mf["run"]["status"] == "invalid" and zip_path.read_bytes() == zip_before
              and (folder / "Models" / "heartPrefab.glb").is_file()
              and mf["run"]["bundle"]["zip"] == b["zip"],
              "a failed rewrite leaves the earlier bundle and its zip as they were, and keeps its record")

        # A step that stops on an unexpected error is recorded; the run is never left "running".
        saved_build = build_assets.main
        build_assets.main = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("a test crash"))
        try:
            code, text = run("--resume", str(run_dir))
        finally:
            build_assets.main = saved_build
        mf = json.loads((run_dir / provision_lab.MANIFEST).read_text(encoding="utf-8"))
        check(mf["run"]["steps"].get("build") == 1 and mf["run"]["status"] != "running"
              and "a test crash" in text and code in (1, 3),
              f"a step that crashes is recorded as failed and the run goes on (exit {code})")

        # A model and a texture with the same name are two results, each read as its own.
        twin = base / "twin"
        (twin / "found" / "heart").mkdir(parents=True)
        (twin / "found" / "heart_2").mkdir(parents=True)
        (twin / "found" / "heart" / "model.glb").write_bytes(b"glb")
        (twin / "found" / "heart_2" / "texture.jpg").write_bytes(b"jpg")
        (twin / package.SEARCH_RESULTS).write_text(json.dumps({"assets": [
            {"name": "heart", "kind": "model", "status": "found", "files": {"model": "found/heart/model.glb"}},
            {"name": "heart", "kind": "texture", "status": "found", "files": {"texture": "found/heart_2/texture.jpg"}}]}),
            encoding="utf-8")
        tw = package.outcomes(twin, {"assets": [
            {"name": "heart", "kind": k, "status": "planned", "plan": {"route": "search"}} for k in ("model", "texture")]})
        check(tw[("model", "heart")]["status"] == tw[("texture", "heart")]["status"] == "found"
              and tw[("texture", "heart")]["file"].name == "texture.jpg",
              "a model and a texture with the same name are each read from their own search record")

        # A build that failed is retried on resume: the run is incomplete until then.
        res = json.loads((run_dir / "build_results.json").read_text(encoding="utf-8"))
        res["assets"][0].update(ok=False, reason="network down (a test)")
        (run_dir / "build_results.json").write_text(json.dumps(res), encoding="utf-8")
        failed_view = package.outcomes(run_dir, m2)
        check(failed_view[("model", "dnahelixprefab")]["status"] == "failed",
              "a failed build is recorded as failed")
        code, text = run("--resume", str(run_dir))
        m3 = json.loads((run_dir / provision_lab.MANIFEST).read_text(encoding="utf-8"))
        check(code == 3 and {a["name"]: a["status"] for a in m3["run"]["assets"]}["dnaHelixPrefab"] == "built"
              and "built   dnaHelixPrefab" in text,
              "a resume builds what failed before")

        # --bundle: add to an existing bundle (narration's), rewriting its lab JSON.
        narrated = base / "narrated"
        names = bundle.bundle_names(lab["labId"])
        bundle.create_layout(narrated, names)
        nar_lab = json.loads(json.dumps(lab))
        nar_lab["modules"][0]["clips"][0]["audioClip"] = "c1_spoken"
        (narrated / names.folder / names.json_file).write_text(json.dumps(nar_lab), encoding="utf-8")
        bundle.write_wav(narrated / names.folder / "Audios" / "c1_spoken.wav", b"\0\0" * 2400)
        (narrated / names.folder / "Models").mkdir()   # files another tool put there stay
        shutil.copyfile(folder / "Models" / "heartPrefab.glb", narrated / names.folder / "Models" / "otherTool.glb")
        (narrated / names.folder / bundle.CREDITS_FILE).write_text("Audios/\n  Voice: a test voice\n",
                                                                   encoding="utf-8")
        code, text = run(str(lab_path), "--library", str(base / "library"), "--run-group", "t",
                         "--bundle", str(narrated / names.folder))
        run_b = sorted((base / "out" / "t").iterdir())[-1]
        mb = json.loads((run_b / provision_lab.MANIFEST).read_text(encoding="utf-8"))
        nb = json.loads((narrated / names.folder / names.json_file).read_text(encoding="utf-8"))
        report = bundle.validate_bundle(narrated / names.zip_file)
        check(code == 3 and (narrated / names.zip_file).is_file() and report.ok
              and nb["modules"][0]["clips"][0]["audioClip"] == "c1_spoken"
              and (narrated / names.folder / "Models" / "heartPrefab.glb").is_file()
              and (run_b / package.BUNDLE_SOURCE / names.json_file).is_file()
              and mb["run"]["bundle"]["added_to_existing"],
              "--bundle adds the models to narration's bundle, keeping its clip names and audio")
        code, _ = run("--resume", str(run_b))
        nb2 = json.loads((narrated / names.folder / names.json_file).read_text(encoding="utf-8"))
        check(code == 3 and nb2 == nb, "...and a resume rewrites the same source, giving the same lab")
        nar_credits = (narrated / names.folder / bundle.CREDITS_FILE).read_text(encoding="utf-8")
        check((narrated / names.folder / "Models" / "otherTool.glb").is_file()
              and nar_credits.count("a test voice") == 1 and "Models/heartPrefab.glb" in nar_credits,
              "...files another tool put in the bundle stay, and its own credits are kept once")
        saved_check = rewrite_lab.check
        rewrite_lab.check = lambda *a, **k: {**saved_check(*a, **k), "problems": ["a test problem"]}
        try:
            code, _ = run("--resume", str(run_b))
        finally:
            rewrite_lab.check = saved_check
        check(code == 1 and json.loads((narrated / names.folder / names.json_file).read_text(encoding="utf-8")) == nb
              and (narrated / names.zip_file).is_file(),
              "...a failed rewrite leaves narration's lab JSON and zip as they were")

        # --narrate: narration first, into the run folder, then the models go into its bundle.
        import tts as voice

        class FakeVoice:
            def __init__(self):
                self.calls = []

            def synthesize(self, text):
                self.calls.append(text)
                return voice.Synthesis(b"\0\0" * 4800, 10, 100, "gpt-4o-mini-tts-2025-12-15")

        fv = FakeVoice()

        def run_narrated(*args):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
                code = provision_lab.main(list(args), call_fn=fake, output_root=base / "out", tts_provider=fv)
            return code, buf.getvalue()

        code, text = run_narrated(str(lab_path), "--library", str(base / "library"), "--run-group", "tn",
                                  "--narrate", "openai", "--bundle-name", "FullTransmissionLab")
        run_n = sorted((base / "out" / "tn").iterdir())[-1]
        mn = json.loads((run_n / provision_lab.MANIFEST).read_text(encoding="utf-8"))
        nfolder = run_n / provision_lab.NARRATION / "FullTransmissionLab"
        nzip = run_n / provision_lab.NARRATION / "FullTransmissionLab.zip"
        njson = sorted(nfolder.glob("*.json"))
        nlab = json.loads(njson[0].read_text(encoding="utf-8")) if len(njson) == 1 else {"modules": [{"clips": [{}]}]}
        nreport = bundle.validate_bundle(nzip) if nzip.is_file() else None
        check(code == 3 and len(fv.calls) == 1 and nreport is not None and nreport.ok
              and (nfolder / "Audios" / "c1_voice.wav").is_file() and (nfolder / "Models" / "heartPrefab.glb").is_file()
              and nlab["modules"][0]["clips"][0].get("audioClip") == "c1_voice"
              and mn["run"]["steps"].get("narration") == 0 and "narration" in mn["run"]["llm_cost_usd"]
              and not mn["run"]["bundle"].get("audio_removed"),
              f"--narrate narrates first, then the models go into its bundle: audio and models in one zip (exit {code})")
        code, _ = run_narrated("--resume", str(run_n))
        check(code == 3 and len(fv.calls) == 1 and bundle.validate_bundle(nzip).ok,
              "...a resume narrates nothing again and bundles the same")
        check([run_narrated(str(lab_path), "--narrate", "openai", "--bundle", str(nfolder))[0],
               run_narrated(str(lab_path), "--narrate", "nobody")[0],
               run_narrated(str(lab_path), "--narrate", "openai", "--dry-run")[0]] == [2, 2, 2],
              "--narrate with --bundle, an unknown voice service, or --dry-run exits 2")

        # Everything provided: exit 0.
        seen["valve_passes"] = True
        code, text = run(str(lab_path), "--library", str(base / "library"), "--run-group", "t2", "--save")
        mc = json.loads((sorted((base / "out" / "t2").iterdir())[-1] / provision_lab.MANIFEST)
                        .read_text(encoding="utf-8"))
        check(code == 3 and mc["run"]["status"] == "needs_review"
              and {a["name"] for a in mc["run"]["assets"] if a["status"] not in package.DONE}
              == {"brickWall", "spinnerPrefab"}
              and lib.LocalFolderStore(base / "library").find("heartPrefab") is not None
              and lib.LocalFolderStore(base / "library").find("dnaHelixPrefab") is not None,
              "--save stores what was built, found and assembled; only the placeholders still need review")

        # Bad input.
        bad = [run(str(lab_path), "--no-llm")[0], run(str(lab_path), "--dry-run", "--save")[0],
               run("--resume", str(base / "nowhere"))[0], run(str(lab_path), "--bundle", str(base / "nowhere"))[0]]
        dry, _ = run(str(lab_path), "--dry-run", "--library", str(base / "library"), "--run-group", "t3")
        dry_dir = sorted((base / "out" / "t3").iterdir())[-1]
        bad.append(run("--resume", str(dry_dir))[0])
        check(bad == [2, 2, 2, 2, 2] and dry == 0,
              "bad input exits 2: --no-llm without --dry-run, --save with it, no run folder, no bundle folder, "
              "resuming a dry run")
    finally:
        src.SOURCES.clear()
        src.SOURCES.update(saved_sources)
        S.ENV_FILE = saved_env_file


def main() -> int:
    saved_env = os.environ.pop(lib.LIBRARY_ENV, None)
    tmp = Path(tempfile.mkdtemp(prefix="provisioning_smoke_"))
    try:
        part1()
        part2(tmp)
        part3(tmp)
        part4(tmp)
        part5(tmp)
        part6(tmp)
        part7(tmp)
        part8(tmp)
        part9(tmp)
        part10(tmp)
        part11(tmp)
        part12(tmp)
        part13(tmp)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
        if saved_env is not None:
            os.environ[lib.LIBRARY_ENV] = saved_env
    print(f"\n{'FAILED: ' + str(len(FAILURES)) if FAILURES else 'all checks passed'}")
    return 1 if FAILURES else 0


if __name__ == "__main__":
    sys.exit(main())
