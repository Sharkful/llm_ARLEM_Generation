# Model and texture provisioning: goals spec

Status: **agreed** (#104, milestone "3D Model and Texture Provisioning", parent
#103). It decides what the provisioning tool produces and how. Built so far: the
asset library (#107, `library.py`, `seed_assets.json`) and the plan (#106: the
audit, describe and route, `provision_lab.py --dry-run`; #108: the reuse judge), the
molecule builder (#111), search (#110), the composite builder (#112) and the structure
builders (#114: `macromolecule`, `dna`, `crystal`), with `smoke_test.py`.
The issues that build the rest are listed at the end.

## Why

Generated labs ask for 3D models and textures that don't exist. In the 104 wave-2
json_lab outputs (`lab_metrics.analyze_assets`):

- A median lab invents **9 prefabs** (max 31) and **1 texture**.
- Across all labs there are **590 distinct prefab names** and **336 distinct texture
  names**, many of them near-duplicates (`dnaHelixPrefab`, `dnaDoubleHelixPrefab`,
  `dnaLadderPrefab`).
- The headset loads prefabs **by name** from what is built into the app, and loads
  textures (JPG) from the lab resources zip. Anything else is missing, so most
  generated labs can't show their own content.

The lab gives little context per asset: the prefab name, the object name, scale,
color, texture and whatever the narration says. Hierarchical runs also give each
object a `purpose`.

## Goals

1. **Provide every asset a finished lab references** that the headset doesn't
   already have: models and textures.
2. **Prefer, in order:** reuse what we have → build it exactly when its form allows
   → find it in a free, openly licensed library → assemble it from simple shapes →
   leave it for a reviewer. Each step is tried only if the previous one gave nothing
   usable.
3. **Work for STEM topics we haven't seen** (next section). Our five lab topics are
   the development set, not the design basis.
4. **Never ship an asset without a known license and size.** Every asset records
   where it came from, who made it, its license and what we changed.
5. **Leave room for a reviewer.** Automatic runs choose for themselves, but keep
   enough (ranked search candidates, reasons) for a person to change the choice
   later without searching again.
6. **Headset-ready output.** Files go into the lab resources zip (#92) next to the
   narration audio, and the bundled copy of the lab points at them.
7. **Grow a library.** Every accepted asset is kept and reused by later labs.
8. **Usable as paper data.** Each run records routes, decisions, costs and times
   per asset, in the spirit of the benchmark metrics files.

Non-goals for now: AI text-to-3D generation (deferred, #119), image-generated
textures (#118), a review UI (#116), changing lab generation (#117), animation and
rigging, ARLEM specs, and audio (narration covers that).

## Designing for topics we haven't seen

- **Routes are chosen by the asset's form, not its subject.** The question is "is
  this a surface on a simple shape, a diagram element, a UI element, a structure
  that exists in a public scientific database, or a recognizable object?", never
  "is this astronomy or biology?"
- **The fallback always ends somewhere.** Search and the shape assembler work for
  any subject. Specialised builders only improve results where they apply; nothing
  depends on them.
- **Builders are plug-ins that describe themselves** (§ Builders). Routing offers
  the LLM the current list by those descriptions, so adding a builder needs no
  routing change.
- **Builders are general by data source**: all of PubChem, all of the Protein Data
  Bank, all of the Crystallography Open Database. No builder is written for one lab
  topic ("VSEPR", "DNA replication").
- **Generality is measured**: a fixed, held-out set of asset requests from STEM
  fields outside our labs is run whenever routing or a builder changes (#115).

A rough keyword split of the 590 wave-2 prefab names into forms, as a sanity check
of the route list (a heuristic, not a measurement):

| Form | Distinct names | Examples |
|---|---|---|
| Lines, arrows, rings, grids, markers, planes | 175 | `arrowPrefab`, `orbitRingPrefab`, `groundPlanePrefab` |
| Molecular and macromolecular structures | 213 | `sf4Prefab`, `dnaHelixPrefab`, `helicasePrefab` |
| UI panels, boards, sliders | 71 | `summaryPanelPrefab`, `sliderPrefab` |
| Anatomy and other organic forms | 50 | `heartPrefab`, `redBloodCellPrefab` |
| Physical objects | 14 | `cannonPrefab`, `projectileBallPrefab` |
| Textured spheres (planets, stars) | 11 | `earthPrefab`, `jupiterPrefab` |
| Other | 54 | `gravityMeterPrefab`, `orderTogglePrefab` |

Textures split into real surfaces (`2k_jupiter`), generic materials
(`cannon_metal_texture`) and diagram textures with content
(`sf4_lewis_structure_texture`). The moon lab's `2k_earth_daymap`, `2k_moon` and
`2k_sun` are Solar System Scope file names, and models already invent `2k_jupiter`,
`2k_mars` and `2k_saturn` in the same pattern.

## Input

- **A complete json_lab `Lab` file:** a one-shot output (`*_json_lab_L3_*`,
  `*_L4_*`, either multi-module structure) or a hierarchical run's assembled lab. It
  must validate as `Code/Schemas/json_lab.Lab`.
- **Optional context:** the paired `*_metrics.json`. For a hierarchical run its
  `registry` gives each invented asset's `purpose`, which goes into the asset
  description.
- **Not supported:** L1 `LabOutline`, module-only `DemoModule` outputs and ARLEM
  specs. The tool exits with a clear message.
- **What counts as an asset:** every distinct `SceneObject.prefab` and
  `SceneObject.texture` value, compared ignoring case and surrounding spaces, in
  initial objects. `demoPrefab` (system) and the moon-lab built-ins are already
  available and are never provided.

## Routes

Each asset gets one **route** from the describe-and-route step (#106). If a route
gives nothing usable, the asset falls through to the next applicable one:

```
reuse ─► builder | shape | ui ─► search ─► composite ─► needs review
component | impossible ─► flagged for a reviewer (nothing is provided)
```

| Route | For | How | Issue |
|---|---|---|---|
| `reuse` | Anything already in the library | Name or alias hit, else shortlist + LLM judge | #108 |
| `shape` | Diagram elements (arrows, rings, lines, grids, planes, domes, markers, blocks) and surfaces on a simple shape (planets and moons, but also coins, dishes, maps, screens) | A simple shape colored and scaled by the lab, optionally with an image from the library or a texture search (§ Simple shapes). Real places are never faked | #109 |
| `ui` | Panels, boards, readouts, controls | A panel shape + `textPrefab` children (§ UI-like prefabs) | #109 |
| `builder:<name>` | A structure a registered builder can make from data | The builder (§ Builders) | #111, #114 |
| `search` | Recognizable objects: anatomy, instruments, animals, vehicles | Free libraries, ranked top 10, auto-pick (§ Search) | #110 |
| `composite` | Anything describable as simple parts, organic forms, cutaways and cross-sections included | LLM part plan, code assembles, vision review, one repair (§ Composite) | #112 |
| `component` | Behaviour the lab named as an asset: something that changes, grows, moves or reacts (a trail drawn as an object moves, a launch-dependent trajectory, a live graph) | Not provided; flagged for a reviewer, who can have it made a component (§ Behaviour named as an asset) | #116 |
| `impossible` | Nothing can be made from what the lab gives | Not provided; flagged for a reviewer | #116 |
| `needs_review` | Nothing above worked | A placeholder ships; a person decides | #116 |

Search falls through to `composite`; `composite` falls through to `needs_review`.
A builder, or a `shape` whose image can't be found, falls through to `search`.

**Needs review vs failure.** "Needs review" means the tool did its job but an asset
has no acceptable result: it ships as a **placeholder** (a neutral gray headset cube
named for the asset) so the lab still loads, and is listed in the manifest. Failure
means the run itself broke (bad input, an error that stops the run).

## Steps per lab

1. **Audit** (no LLM): list each asset with its context: object names using it,
   module, scale, color, texture pairing, parent, `TextMeshProComponent` text,
   narration lines mentioning the object, and `purpose` if known.
2. **Describe and route** (one LLM call per lab, #106): per asset, a plain
   description, what must be right ("four chambers visible", "standard atom
   colors"), search keywords, its form, its route, and merges of duplicates within
   the lab (`dnaHelixPrefab` and `dnaDoubleHelixPrefab` → one asset).
3. **Reuse** (#108).
4. **Provide** by the route, falling through as above.
5. **Check**: render a thumbnail. Built and assembled assets get a vision review
   against the description and one repair attempt (#112).
6. **Normalize** every model (§ Model convention).
7. **Accept** into the library (license and size required).
8. **Rewrite and bundle** (§ Output).

The manifest is rewritten after every asset, so a run can resume (§ CLI).

## Describe and route (#106, built)

`audit.py` lists the assets (step 1), with up to 8 uses each (all are counted), up
to 3 narration sentences that mention the object or asset by its name's words
(`dnaHelix` → "dna helix"), text shown on the object (also text added by clip
changes), the behaviour components on each object (also added by clip changes;
`pointerReceiver (draggable)`, `simpleOrbit`, a new script by name) with a count
over all the asset's objects, and the hierarchical `purpose`. The components were
added after the first live reuse runs: without them the judge couldn't tell a marker
from a sphere students drag (`electronDomainPrefab`, 4 of 10 objects draggable). On all 104 wave-2 labs it finds exactly
the invented assets `lab_metrics.analyze_assets` counts.

Each asset is then looked up in the library by name or alias (`find`; a different
kind or a non-reusable entry such as `demoPrefab` doesn't count). When the default
location holds no library, the seed list's built-ins are used, so the headset's own
assets are never planned. A library that exists but can't be read, or a path chosen by
`--library` or `$ARLEM_ASSET_LIBRARY` with no library, stops the run (exit 2) with the
real error. Only what the library doesn't have goes to the LLM; when that is nothing, no
call is made and no API key is needed.

`routing.py` makes the one call per lab (`LabAssetPlan`): for each asset a
description, `must_be_right` facts, 2 to 6 search keywords, a form, a route, a
one-sentence reason, and `same_as` for two names of one object. The prompt lists the
lab (id, course, objectives, modules), each asset's context, and the forms and
routes with their descriptions; registered builders (`builders.registry()`, § Builders)
are offered as `builder:<name>` routes by their own descriptions, needs and options.
A builder route also gives `builder_input` (what the builder needs, e.g. the compound's
name) and `builder_options` (only options that builder declares, e.g. `lone_pairs`);
a builder route without an input, or with an unknown option, is reasked.
A `shape` route also gives `shape` (one of the headset's shapes or the thin ring,
§ Simple shapes; listed in the prompt with what each is at scale 1), and a `ui` route
may give `implied_behaviour`: what the asset's name or use implies students do with it
(drag a slider, press a button), or null when it only shows information. Both are
optional in the tool schema; a shape route without a listed shape is reasked.

| Kind | Forms | Routes |
|---|---|---|
| model | `diagram_element`, `ui`, `text`, `textured_primitive`, `effect`, `structure`, `organism`, `object`, `other` | `shape`, `ui`, `search`, `composite`, `builder:<name>`, `component`, `impossible` |
| texture | `real_surface`, `material`, `diagram`, `dynamic`, `other` | `search`, `draw` (drawn by code), `generate` (image model, #118), `component`, `impossible` |

`shape` replaced the earlier `kit` and `textured_primitive` routes (one mechanism: a
simple shape with a color or an image). Assets routed to `component` or `impossible`
get the status `flagged` and are listed in the manifest's `review_items` (name, kind,
route, reason, description, objects); nothing is provided for them. An asset merged
(`same_as`) into a flagged asset is flagged too, with its `same_as` and the target's
route and reason (`review_route`, `review_reason`), so its objects reach the reviewer
with the reason that actually flagged them.

**Implied behaviour (#109).** A `ui` asset is provided either way (a panel with text),
so it stays `planned`. But when its plan gives `implied_behaviour` and some of its
objects carry no behaviour component (the audit's `bare_objects`: every object of the
asset, not only the 8 kept uses), `review_items` gets an entry with `"route": "ui"`,
`"gap": "implied_behaviour"`, the reason and those objects, and the asset record a
`behaviour_gap`. An asset merged into such a `ui` asset is checked the same way.

The response is checked under `routing_scope` (a ContextVar, like
`asset_plan_validation`): every listed asset planned exactly once. An asset is a kind
and a name, because a lab can use one name for a model and a texture (two assets).
Each needs a form and route allowed for its kind, a non-empty description and reason,
2 to 6 search keywords, and `same_as` pointing at another listed asset of the same
kind that isn't itself merged. Only `name` is a required field; everything else is
checked in the one validator, so all problems (a wrong kind and a missing asset alike)
come back in one error and instructor reasks once. Names and `same_as` are returned in
the lab's own spelling.

The call goes through `create_instructor_client` and `benchmark.guarded_create` (the
provider guards inside the transient retry; shared with the hierarchical pipeline),
tracked by `InstructorTracker`; the routing record counts `transient_retries` and
`reask_restarts`. The default model is Claude Haiku 5.5 (`--model`).
`routing.check_environment` stops before any call if the SDK or API key is missing.

## Behaviour named as an asset (known break)

Generated labs sometimes name **behaviour** as a prefab: a trail that grows as Mars
moves, a trajectory that depends on how a ball is launched, a slider. These are not
fixed shapes, so no model, search or assembly can provide them; on the headset they
are components (for example Unity's line and trail renderers, or a new component).
This is a general problem of the generated lab, not of one asset type, so it gets a
general answer rather than a special route for each case:

- **Now (#106):** the classifier can route an asset to `component` (it is behaviour)
  or `impossible` (nothing can be made from what the lab gives). Both are flagged for
  a reviewer in `review_items`, with the reason, and nothing is provided for them.
- **The same holds for implied behaviour (#109):** a UI-like object keeps every
  component the lab gives it, and when its name implies behaviour the lab never gave
  it (a `controlPanelPrefab` with "sliders" and no components), that gap is flagged
  the same way.
- **Planned, not built:** the reviewer tool (#116) shows flagged assets so a person
  can move each to a component (an existing one, or a `NewComponent` request), drop
  it, or overrule the flag. Feeding these cases back into lab generation, so labs
  stop naming behaviour as prefabs, belongs with library-aware generation (#117).
  How the move to a component works is still open.

## Simple shapes (#109, built)

The headset builds **sphere, cube, plane, quad, cylinder, capsule, arrow, cone,
torus, dome, grid and panel** itself and applies the lab's `scale` and `color`; no
file is shipped for these. The lab names one `<shape>Primitive` (`spherePrimitive`,
`arrowPrimitive`, ...), and each fits a 1 m cube at scale 1. The one shape still
provided as a model in the library is a **thin ring** (an orbit line): the headset's
torus has a thick tube that scaling can't thin. A shape can also carry an image (a
planet map on a sphere). The names, sizes and directions are in
`Code/HEADSET_CONTRACT.md` (#105), which decides.

`shapes.py` holds both groups:

- **Headset shapes** (`shapes.HEADSET_PRIMITIVES`, which `routing.HEADSET_PRIMITIVES`
  and `reuse.SHAPES` follow): the twelve above. `shapes.PRIMITIVE_PREFABS` names them
  `<shape>Primitive`; the smoke test keeps it equal to `bundle.PRIMITIVES`. The route
  prompt lists each with what it is at scale 1.
- **The thin ring** (`shapes.PROVIDED`: `ring`, library id `shape_ring`, prefab
  `ringShape`, shipped as `Models/ringShape.glb`): a torus with a 0.012 tube lying
  flat in the XZ plane, 1 across. Built by code (numpy; exported with `trimesh`) in
  the model convention, closed, with one white material named `tint`, which the
  headset paints with the lab's `color`. The same parameters give the same bytes.
  `python "Code/Provisioning/shapes.py" list` shows every shape; `shapes.py build ring
  --out <folder>` builds it to check by eye.
- **In the seed list.** The ring is a `seed_assets.json` entry with
  `"build": {"builder": "shape", "shape": "ring", "params": {...}}` instead of a
  download. `library.py seed` builds it (model and thumbnail), stores it CC0-1.0 with
  provenance `method: builder`, `builder: shape`, the builder version and the
  parameters as `record_id`, and rebuilds it only when its parameters or
  `shapes.VERSION` changed or its files are missing or damaged. So a lab name aliased
  to it (`orbitRingPrefab` → `shape_ring`) is found by name with no call, and the
  reuse judge can reuse it like any other model entry.
- **The planet set** is the 15 Solar System Scope maps already in the seed list (§
  Library), each with a thumbnail: a planet is a headset sphere with its map
  (`textured_shape`, § Reuse), so no planet model is stored.
- **With an image.** A shape routed with the form `textured_primitive` needs an
  image. If the lab gave the object a `texture`, that texture is its own asset and is
  provided as one (library, or texture search). If not, the rewrite lists the asset in
  `images_pending` with its search keywords and leaves the plain shape; searching
  that image is wired in with the full run (#113). Real places are never faked.
- **Directions are the headset's, not the lab's.** The lab wrote its rotation for a
  prefab it invented, so nothing says which way that prefab pointed. The rewrite
  keeps the lab's `eulerAngles` as they are; the headset's arrow points +Z at no
  rotation. Whether generated arrows then point the right way is for headset testing
  (and for library-aware generation, #117, to tell the model).

`rewrite_lab.py` (§ Rewriting shapes and UI-like objects) applies this to a lab.

**Colliders:** a behaviour that needs a collider (for example `pointerReceiver`)
sets one up when it is added, on the headset. A primitive uses its own mesh; a more
complicated model uses a sphere scaled to roughly the model's size (#105).

## Model convention

Written down in `Code/HEADSET_CONTRACT.md` (#105), which `bundle.py validate` checks.
In short:

- **GLB** (glTF 2.0 binary), textures embedded.
- +Y up, +Z forward, meters, pivot at the center of the bounding box.
- Scaled so the largest dimension is **1.0**, so the lab's `scale` behaves as it
  does on the built-in sphere (1 m across).
- Budgets for Quest 3: at most 50,000 triangles per model, 300,000 across the
  provided models in one module, and 2048 px per texture. Larger models are
  decimated; if that fails, the next candidate is used.
- No required extension beyond `KHR_materials_unlit`, `KHR_texture_transform` and
  `KHR_mesh_quantization` (no Draco, meshopt or KTX2).
- Materials: glTF PBR metallic-roughness, one material per colored part. The lab's
  `color` paints only materials named `tint`; others keep their colors, so a shape
  meant to take the lab's color (#109) has one `tint` material.

Textures are written as **JPG** (the headset loads JPG today), 2048 px or less on
the long side, sRGB.

Built with `trimesh` and `pygltflib` in Python. Blender is optional, only as a
converter for formats those can't read (e.g. FBX); no route requires it.

## Asset library (#107, built)

One shared library, separate from runs, that grows with every accepted asset
(`Code/Provisioning/library.py`).

**Storage: a local folder for now.** Assets build up in that folder over time. Later
the library may move to an API or web server; everything else talks to it through
one small interface (`AssetStore`: identity, entries, get, find, put, add_alias,
path_of, validate), so a server-backed store can replace `LocalFolderStore` without
changing the rest of the tool.

**Location: outside git.** Chosen by `--library`, else `$ARLEM_ASSET_LIBRARY`, else
`Artifacts/Assets/Library/` (gitignored):

```
<library>/
  library.json              the index: library id, revision, one entry per asset
  <asset_id>/model.glb      or texture.jpg
  <asset_id>/thumbnail.png
```

**Results differ between environments.** Because asset files are not in git, each
machine's library holds whatever was seeded and provided there. The same lab can
therefore reuse an asset on one machine and search or build it on another. To keep
this visible:

- Every library has a random `library_id`, a `revision` that goes up on every write,
  and a `content_hash` over its entries (file checksums included, download dates
  left out). Every provisioning run records these in its manifest. Two runs used the
  same library contents exactly when `library_id` and `content_hash` match; two
  libraries seeded from the same list on different machines share a `content_hash`.
- `library.py info` prints them; every library command prints them in its header.
- Tests never use a real library: the smoke test builds a throwaway one from a test
  seed list served by a mock server.
- To reproduce a result elsewhere, start from the seed list (below) and compare the
  recorded identity.

**Entry:** `asset_id` (snake_case), kind (`model` / `texture`), `name` (the name labs
use and the file stem it ships under), `builtin`, `reusable` (false for system
objects such as `demoPrefab`), form, `mapping` (textures: equirectangular, tileable
or uv), description, tags, **aliases** (other lab names matched to it), files (role,
name, sha256, bytes), bounds and triangle count (models), pixel size (textures),
review status (`builtin` / `auto` / `reviewed`), and provenance: method, source
site, download URL, page URL, record id, author, title, license, license URL,
changes made, notes, date obtained.

**Acceptance rules** (`put` refuses an entry that breaks them, and leaves the
library as it was):

- a license in the policy, and for CC-BY an author, a title and a source URL;
- a known size: bounds (three positive numbers) and triangles (positive) for a
  model, pixels (two positive numbers) for a texture; malformed sizes can't even be
  set on an entry;
- files that match their checksums, textures that are JPEG, models that are GLB,
  each stored under its role's fixed name (`model.glb`, `texture.jpg`,
  `thumbnail.png`), so a new file of one role can never overwrite another's;
- no name or alias already used by another entry (compared ignoring case), and no
  blank alias.

**License policy (decided):** CC0, public domain and CC-BY. Never NC, ND,
share-alike, "all rights reserved" or unknown. `credit_line()` gives the credits-file
line for each CC-BY asset. Hits outside the policy are counted and reported, never
silently dropped.

**Built-ins:** the moon-lab prefabs `textPrefab`, `demoPrefab`, `clickableSphere`,
`SunPrefab`, `tinySphere`, `moveableSphere` and `robotIdle`, and textures
`2k_earth_daymap`, `2k_moon`, `2k_sun` and `balldimpled`, are `builtin` entries:
matched and reused, never shipped. Their descriptions are written from the moon lab
and should be checked against the Unity prefabs. `2k_earth_daymap`, `2k_moon` and
`2k_sun` are Solar System Scope maps, so the library also keeps their files, in case
the headset needs them in the zip (#105). A built-in is recorded even when its file
can't be downloaded (it is on the headset either way), and reported as `partial`: it
keeps its current file if that file is intact (a failed download never deletes a
good file) and drops only a missing or damaged one.

**Seed list (in git):** `Code/Provisioning/seed_assets.json` holds metadata only:
the built-ins, plus the assets we explicitly keep with their download URL, license,
author and sha256. Today that is the 15 real Solar System Scope 2k maps (CC-BY 4.0,
"based on NASA elevation and imagery data"): Sun, Mercury, Venus surface and
atmosphere, Earth day, night and clouds, Moon, Mars, Jupiter, Saturn, Uranus,
Neptune, stars, and stars with the Milky Way. Its `_fictional` dwarf-planet maps,
the PNG ring map and the TIF normal and specular maps are left out. The thin
ring is in it too, with its build parameters instead of a download
(§ Simple shapes). Seeding:

- downloads only what is missing or doesn't match its pin, and checks the file on
  disk, not just the index;
- refuses a download whose checksum changed at the source, and, before downloading
  it, an unpinned one unless `--pin` is given; `--pin` records a checksum only once
  the asset is accepted, saves it to the seed list straight away (so a killed run
  keeps the pins it got), and never overwrites an existing pin; if the seed list
  can't be written, the asset is still reported as added, with the pin problem, and
  the run exits 1;
- treats a download that stops short of its `Content-Length` as a dropped
  connection, never as a complete file;
- retries transient failures with the shared policy in
  `Code/Benchmark/transient_policy.py` (the attempts, back-off and HTTP statuses
  LLM calls and narration use): those HTTP statuses, timeouts, refused, reset or
  cut-off connections, a temporary DNS failure, a proxy answering 429/5xx. A host
  that doesn't exist, a proxy refusing the host (e.g. 403), a certificate that fails
  verification and other 4xx fail at once. On Windows and macOS certificates are checked
  by the operating system's own verifier (`truststore`), which fetches a root or
  intermediate certificate the machine hasn't cached; Python's own fails there for some
  sites (the PDB) that a browser opens. Verification is never turned off;
- never stops for one entry: any failure fails only that entry, with its reason. An
  entry refused because another run wrote to the library meanwhile is retried once
  against the current library.

**Aliases** make reuse cheap: each time a lab name is matched to an entry, the name
is added, so the next lab with that name hits it with no LLM call. Aliases are
learned from accepted matches (#108), not written by hand for our five lab topics.

**Writers:** every write holds an OS lock on `library.lock` (`flock`, or `msvcrt`
on Windows) from its check to its finish; another writer waits up to 30 s. The
operating system releases the lock if a run dies, so there is never a stale lock to
clear. Under the lock, a write is
refused (`ConcurrentWriteError`) if `library.json` changed since that store read it,
so two runs can never silently overwrite each other. The refused store then holds the
current index, so the caller can look again and retry. `library.json` is written
atomically and readable by everyone (0644).

```
python "Code/Provisioning/library.py" seed     [--library PATH] [--only ID ...] [--pin]
python "Code/Provisioning/library.py" validate [--library PATH] [--json]
python "Code/Provisioning/library.py" info     [--library PATH]
python "Code/Provisioning/library.py" list     [--library PATH] [--kind model|texture] [--json]
python "Code/Provisioning/library.py" find     NAME [--library PATH]
```

Exit codes: 0 ok; 1 validation errors, or seed entries that failed or are `partial`;
2 bad input (no library, unreadable seed list, unknown `--only` id). `validate` never
creates a library, and `seed` checks its arguments before creating one.

## Reuse (#108, built)

`reuse.py`, run by `provision_lab.py` between the library lookup and describe and
route, so only what the library lacks is planned:

1. **Name or alias hit**, ignoring case: `available`, no call.
2. **Shortlist** of reusable entries (system objects such as `demoPrefab` left out):
   the whole library while it has at most 200; above that, for each asset the 20
   entries that share the most words with it (its name, objects and narration against
   the entry's name, tags, aliases and description). An embedding shortlist can
   replace the word match once libraries are that big.
3. **One LLM judge per lab** (`ReusePlan`, all unmatched assets at once). Per asset:
   - `reuse`: a library entry of the same kind *is* this asset; the lab's `color` and
     `scale` adapt it (`adapt` says how). A model may also take a library texture
     (`texture_id`), e.g. a built-in sphere with a planet map.
   - `textured_shape`: a model that is one of the shapes the headset builds itself
     (`routing.HEADSET_PRIMITIVES`, § Simple shapes) with a library texture on it: a
     planet map on a sphere. The thin ring is a library entry (#109), so the judge
     takes it with `reuse`, like any other model.
   - `none`: nothing in the library is this asset (related is not enough: a heart is
     not a lung, an Earth map is not a Mars map). It goes on to describe and route,
     and its reason stays in the manifest for a reviewer.

   Describe and route also lists the reused assets, each with what it was matched to
   and its first objects (not to plan them), so a duplicate the judge left for
   planning can be `same_as` one of them when it is the very same object (`H2OPrefab`
   same as a reused `waterModelPrefab`; Saturn is not Jupiter). It then follows that
   library match: `reused`, with the target's decision, `same_as`, routing's reason
   and the judge's own verdict on it (`judge`), no plan of its own, and counted once
   (in neither `by_reuse` nor `by_form`). Behaviour or impossible merged that way is
   still flagged for a reviewer.

   The prompt lists the lab, the shortlisted entries (id, kind, built-in, name,
   description, mapping, tags) and each asset's context, and says to choose `none`
   when unsure: a wrong reuse shows the wrong thing in the lab. A plain shape stands
   in only for something generic (a marker, a ball, an atom drawn as a colored ball);
   a specific real object with its own look (Mars) gets an entry that is that object,
   its library texture on a sphere, or `none` so it gets the right look (a red sphere
   for Mars was the first live run's mistake). The response is
   checked under `reuse_scope` (every listed asset decided once via the same
   `match_listed` check routing uses; ids that were offered, with the right kind; a
   shape the headset makes). All problems come back in one error; the tool schema
   stays strict while validation is lenient.
4. **Aliases.** A `reuse` of a single entry (no `texture_id`) that is **not built-in**
   is proposed as an alias of that entry and listed in the manifest. Built-ins are
   generic moon-lab prefabs (spheres, the text label) that stand in for many different
   things, so a lab's name for its stand-in is not a name of the entry: the first live
   run (2026-11-16, seed built-ins only) proposed `marsPrefab`, `jupiterPrefab` and
   `saturnPrefab` → `tiny_sphere`, which would have kept every later Mars a plain sphere,
   with no call, even after a Mars map was added. `--save-aliases` saves them to the
   library, so the next lab with that name is found by name with no call; a write
   another run raced is retried once. Saving is opt-in, because a wrong alias would
   silently apply to every later lab: it changes the library (its revision and content
   hash, recorded as `library_after`). Combined decisions (a model plus a texture, or
   a textured shape) are never saved; the judge decides them again each run.

Both LLM steps share one tracked client (`llm.TrackedLLM`); each records its own calls,
tokens, cost, retries, time and served models, and the manifest's `llm` holds the
tracker summary for the whole run. A failed judge call fails the run (exit 1) before
anything is routed.

## Search (#110, first sources built)

**Sources** (`sources.py`, one adapter each, all returning the same `Candidate`):

| Source | Content | License | Access | State |
|---|---|---|---|---|
| Poly Haven | Props, furniture, nature; PBR textures | CC0 | Public API, no key | **built** |
| NASA 3D Resources | Spacecraft, planets, moons | No copyright (NASA media guidelines) | GitHub repository | **built** |
| Smithsonian Open Access | Scanned objects and specimens | CC0 per item | API (api.data.gov key) | **built** |
| Poly Pizza | Low-poly models | CC0 or CC-BY per model | API, free key | **built** |
| ambientCG | PBR materials | CC0 | API, no key | **built** |

Terms checked before building:

- **Poly Haven** (Public-API ToS): free for any use, no key; every call must carry a
  User-Agent naming the software (`library.USER_AGENT`); live API content shown to
  people must credit Poly Haven (stored CC0 assets need no credit). `/search` ranks
  assets for a query (falling back to word matching over `/assets` if it fails);
  models come as glTF with buffers and textures (`include`) and are converted to GLB.
- **NASA 3D Resources** (README): "free and without copyright"; the NASA media
  guidelines apply (no endorsement, no insignia), recorded as a note. One folder per
  model under `3D Models/` with a `.glb` and usually a picture; the tree is listed once
  per process through the GitHub API and matched by words. A Git LFS pointer is
  fetched again from GitHub's LFS media host.

- **ambientCG** (license page, read 2026-11-19): every asset CC0 1.0; credit not
  required but appreciated, so its suggested credit line is kept as a note.
  `/api/v3/assets?type=material&q=...` (keywords combine with AND, so each query
  alone, then single words if nothing matched); only materials with a `color` map;
  downloads are zips per resolution, of which the 2K JPG (else 1K) is fetched and only
  the color map read out of it (nothing is extracted; 4K and 8K zips, 128 MB and up,
  are never fetched).

- **Poly Pizza** (API v1.1 spec, read 2026-11-19): a free key from
  poly.pizza/settings/api, kept secret (`POLY_PIZZA_API_KEY` in `.env`), sent in an
  `x-auth-token` header to the API and to `static.poly.pizza` where the files are, and
  to no other host. CC-BY use requires attribution by law: the reply's attribution
  line is kept as the note, with author, title and page in the provenance (the
  library refuses CC-BY without them). `/search/{keyword}` gives a GLB, a triangle
  count (checked against the budget before downloading) and the licence (`CC0 1.0`,
  `CC-BY 3.0`; anything else is dropped). Without a key the source is skipped with a
  note; naming it with `--sources` is then an error.

- **Smithsonian Open Access** (API docs and a sample reply, 2026-11-23): an api.data.gov
  key (`SMITHSONIAN_API_KEY` in `.env`) in the `api_key` query parameter, only to
  `api.si.edu`, removed from every recorded error. Only media whose own
  `usage.access` is `CC0` are used. Each record's `online_media.media` entries of type
  `3d_voyager` list resources by format (GLB, glTF/OBJ zips, usdz), Draco compression,
  size and a resolution tag in the file name (`-150k-4096`); the smallest uncompressed
  GLB is used (trimesh can't read Draco), and the triangle count read from the file
  name marks big scans for simplifying before downloading. Three query forms are tried
  in order, and the first that finds a 3D model is kept for the run (recorded in the
  source's note): the filter inside the query (`(heart) AND online_media_type:"3D
  Models"`, fielded queries being documented), the `fqs` filter parameter, then no
  filter (50 rows; the sample's record has a 3D model but is indexed only as "Images").
  The first live run (2026-11-23, heart lab, phrases with the `fqs` filter only) found
  nothing, which led to the word fallback and the fielded form.

**Scans are big.** The sample's GLBs are 100k and 150k triangles with 4096 px
textures, 3x the proposed budget (#105). They are kept and ranked, marked for
simplifying; the best match is simplified (`normalize.py`, below) and looked at again
before it is used. Without pymeshlab the asset is `needs_simplifying` until a rerun has it.
`search_assets.py --max-triangles N` overrides the budget for a run (recorded).

To evaluate before adding: **Objaverse** (about 800,000 Sketchfab-derived objects
with captions; per-object license) and **Sketchfab** (needs a user login; owner
changed in August 2026). NIH 3D has no documented API and is a manual source.

**Candidate record:** source, record id, kind, name, page URL, thumbnail URL, license
(and its URL), author, format, triangle count and file size if known, tags,
description, the source's own relevance score, notes.

**Ranking** (`search_assets.py`):

1. Up to 30 hits per asset across sources, from the plan's search keywords.
2. Drop hits outside the license policy (CC-BY also needs an author to credit), in
   formats we can't read, or with a known triangle count over 10x the budget
   (`SIMPLIFY_CEILING`), counted per reason. A model over the budget but under that
   is kept and marked for simplifying (step 5).
3. A text pass drops obvious mismatches: a hit sharing no word with the asset that
   its source didn't rank as relevant either; the best 10 go on (all of them are kept, so any can be picked).
4. **One vision call ranks their thumbnails** (`CandidateRanking`, through
   `llm.TrackedLLM`, which sends image files as `instructor.Image`s for every
   provider) against the description and must-be-right facts: every candidate once,
   best first, fits or not, a one-line reason. When unsure, it doesn't fit.
5. Auto-pick: the best candidate that fits is fetched, converted (glTF to GLB; a
   texture to JPG within 2048 px) and normalized (`normalize.py`: simplified if over
   the triangle budget, textures within 2048 px, centered and scaled to a unit cube,
   checked with the headset validator's GLB reader); if that fails, the next one that
   fits (up to 3). **A simplified model is looked at again**: one vision call
   (`SimplifiedCheck`) sees the source's picture and a render of the simplified model
   (`simplified.png`, kept beside it) with the description and must-be-right facts, and
   says whether it still fits; if not, that candidate fails. The record keeps
   `simplified` (`from`, `to`, `render`, `check`) and `simplify_checks`. Without pymeshlab,
   fits already known to be over the budget are never downloaded and use no try, and a
   best fit that is only over the budget is `needs_simplifying` (kept as `pending`); a
   rerun with pymeshlab installed picks again from the saved ranking (no new search) and
   simplifies it. A reviewer's `--choose` of an over-budget candidate is simplified with
   no vision check (`check.by` `reviewer`). Any error in one candidate fails
   that candidate only. The chosen files are built in a staging folder and replace
   `found/<asset>/` only once every check passed, so a failed `--choose` keeps the
   earlier pick and its files. None fits: `no_match` (composite, #112, or a reviewer); all that fit fail:
   `failed`.

Sources that match words literally (Poly Pizza, the Smithsonian; ambientCG already)
try the plan's keyword phrases first, then each meaningful word alone ("human heart
anatomy" -> "heart"), never generic words such as "model" or "anatomy" by themselves
(`sources.query_terms`, `GENERIC_WORDS`).
   `--no-vision` ranks by text and picks nothing (`needs_review`).

`search_results.json` in the run folder keeps, per asset, the **ranked top 10** with
thumbnails (`search/<asset>/NN.png`), links, licenses, authors, fits and reasons,
what was dropped and why, each source's hit count or error, and who chose (`auto` /
`reviewer`). The chosen file and its thumbnail go to `found/<asset>/`. A rerun
searches only undecided assets (`--redo` all); `--choose NAME=RANK` applies a
reviewer's choice from the saved ranking with no new search or call (#116 adds a
tool for it); `--save` stores the found asset in the library with search provenance
and the lab's names as aliases, including assets an earlier run found and didn't save.
A Smithsonian query form that is refused (a 4xx such as 400) falls through to the next,
keeping any hits it found first; a network failure or a 5xx is raised at once. The form
that worked is tried first for later assets, then the others when it finds nothing.
The earlier pick is moved aside before the new one is put in place and comes back if
anything fails (e.g. a file open in a viewer on Windows).

## Builders (#111, #114 built)

A builder is a plug-in that turns data into a model (`builders.py`). Its contract:

- `BuilderInfo`: `name`, a **plain-words description** of what it can make, what it
  `needs` (the route step's `builder_input`) and its `options` (each with a
  description; the route step may ask for them in `builder_options`), e.g. "any small
  molecule, given its name or formula". The route step sees these descriptions, not
  code. Builders register in `builders.registry()` (loaded lazily, so routing works
  without a builder's dependencies installed).
- `build(request, out_dir) → BuildResult`: a GLB and a thumbnail in `out_dir`, the
  library entry to store them under (provenance: data source, record id, license),
  and builder details for the manifest; or `ok=False` with a reason, which sends the
  asset on to `search`.
- Deterministic for the same input and data (byte-identical files).

**`molecule` (#111, `molecule.py`).** Any small molecule, from PubChem (PUG REST, no
key; public domain):

1. Look the compound up by name, else by formula (`SF6`).
2. Coordinates, best first: PubChem's 3D conformer; an **idealized VSEPR geometry**
   for a molecule with one central atom bonded to all the others (electron domains =
   bonded atoms + lone pairs at the ideal positions; lone pairs take a trigonal
   bipyramid's equatorial positions and an octahedron's axial ones first; bond
   lengths from covalent radii, shortened for double and triple bonds), from the 2D
   record, because PubChem has no 3D record for hypervalent molecules (XeF4, PF5,
   SF6), which are what VSEPR labs show; RDKit embedding, if installed; a single atom
   as one ball; else "can't build". PubChem bond types other than single, double and
   triple (quadruple, dative, complex, unknown) are drawn as one stick and reported in
   the details, with no lone pairs on their atoms; an idealized geometry refuses them;
   ionic bonds aren't drawn. PubChem replies are cached for the process.
3. Ball and stick: Jmol CPK colors, balls a fifth of the van der Waals radius, bonds
   split into halves colored by their atoms, double and triple bonds as two or three
   sticks, one material per element.
4. Option `lone_pairs`: each central atom's lone pairs ((valence electrons − bond
   orders − charge) / 2; terminal atoms are skipped, as VSEPR drawings do) as
   translucent lobes, along the free domain positions (ideal, or found by repulsion
   from the real bonds).
5. Model convention: centered, largest side 1.0, at most `library.MAX_MODEL_TRIANGLES`
   (50,000; the library warns above it): an over-budget model is rebuilt with coarser
   balls and sticks, and refused if still over. A thumbnail drawn with matplotlib in a
   3/4 view of the molecule's main axes (always a right-handed frame, so a chiral
   molecule is never shown mirrored), turned only when atoms or lobes would overlap.
6. The builder's `version` goes into the entry's provenance note.

**Structure builders (#114).** Three more builders on the same contract, sharing
`structures.py` (one material and node per chain, element or base; the detail levels
tried finest first until the model fits the triangle budget; the model convention and
thumbnail as for molecules). Files are read with **gemmi** (pip, MPL-2.0; reads PDB
mmCIF with its assemblies, helices and sheets, and small-molecule CIF with its symmetry).

- **`macromolecule`** (`macromolecule.py`): a protein, DNA, RNA or complex from the RCSB
  Protein Data Bank (CC0).
  - *Finding the entry.* The input is a PDB id, an id with the molecule's name ("4HHB
    hemoglobin"), or a name. An id is looked up (Data API, GraphQL); every distinctive word
    of a name given with it, and DNA or RNA when named, must appear in the entry's title,
    keywords or molecule names (spelling variants such as
    haemoglobin are folded), else the id is treated as a mistake and the name is searched
    (full-text search). Of the ten best-scored hits, the first that names the molecule and
    whose title doesn't show only part of it (a domain, fragment, terminus, peptide...) is
    taken, with a note naming those passed over; the next four are recorded as
    `alternatives` for a reviewer. A name alone is a weak query (the first live check took
    an N-terminal domain for "DNA helicase"), so the route step must lead with an id:
    `BuilderInfo.check_input` refuses a `builder:macromolecule` input without one, or
    without the name after it, in the routing reask.
  - *Coordinates.* The gzipped mmCIF; hydrogens, waters and alternative conformations
    dropped; the first model. The **biological assembly** (assembly 1) is drawn when the
    entry defines one, up to 1.5 million atoms, else the deposited chains.
  - *Cartoon* (the default): protein chains as a thin tube through the alpha carbons,
    helices as cylinders, strands as thicker tubes ending in an arrowhead (from the
    entry's helix and sheet records; without them, helices estimated from the
    alpha-carbon spacing). Nucleic-acid chains as a tube through the phosphates, one rung
    per nucleotide colored by base. Ligands (not waters or common crystallization
    additives) as small balls and sticks by element. Protein chains take a colorblind-safe
    palette, nucleic-acid chains purple, gray, brown and slate (never a base color).
  - *Options:* `surface` (a molecular surface: atoms on a grid, a distance field,
    marching cubes, split by chain; chosen automatically when a cartoon can't fit the
    budget, e.g. a virus capsid), `ball_and_stick` (every heavy atom, for small pieces),
    `secondary_structure_colors` (helix / strand / coil instead of by chain).
- **`dna`** (`dna.py`): an idealized B-DNA double helix computed from its dimensions
  (10.5 base pairs per turn, 3.4 angstrom rise, 2 nm wide, the strands 155 degrees apart so
  the major and minor grooves differ; right-handed), for labs that want the textbook shape
  rather than one real structure. Input: how many base pairs or turns (default 21, two
  turns) and an optional first-strand sequence in capitals. Backbones purple and gray,
  base-pair rungs split in two halves colored by base. Options: `ladder` (untwisted, flat),
  `single_strand`. No data source: the entry is the project's own (CC0-1.0).
- **`crystal`** (`crystal.py`): a crystal's unit cell, or a 2 x 2 x 2 block (`block`), from the
  Crystallography Open Database (CC0).
  - *Where.* COD's main site, then its Granada mirror (qiserver.ugr.es) when the main site
    fails (a timeout, a 5xx, a refusal, or a reply that isn't JSON or a CIF, such as an
    error page sent as 200; a 404 is an answer). The host that answered is
    asked first for the rest of the run, and the CIF's URL is the entry's `source_url`.
  - *Finding the entry.* The input is a COD id, a mineral or compound name, a formula, or a
    name with a formula ("halite NaCl"). A name is searched as text and must be the entry's
    mineral, common or chemical name; a formula must match its composition. If no entry has
    the name, the formula is searched instead (with a note). An id given with a formula
    (else a name) must match the CIF's atoms (else its names), or the name and formula are
    searched instead, with a note. Retracted entries are never drawn. Among the matches: not
    retracted, the most common space group (a mineral's usual form is its most studied
    one), no disorder, the lowest R factor, the lowest id; the next four recorded as
    `alternatives`.
  - *Atoms.* The symmetry operations fill the cell; sites within 0.5 angstrom are merged;
    atoms on a face, edge or corner are repeated on the opposite one, so the cell is drawn
    complete (halite: 27 ions).
  - *Model.* Ball and stick colored by element, balls sized by ionic radius when the ion's
    charge is known (from the file, or the common charges when they balance: NaCl, MgO,
    SiO2), else by covalent radius; sticks under 1.15 x the sum of covalent radii; thin
    cell edges. `space_filling`: the balls scaled so the closest neighbours just touch, no
    sticks; a crystal of metals only is always drawn this way.

The PDB and COD searches are only as good as the names given; the route step is asked for
a well-known id with the name (PDB, required) or a mineral name with the formula (COD), and every
choice is recorded with its alternatives for the reviewer (#116).

**`build_assets.py`** builds everything a dry-run plan routed to a builder until the
full run (#113) does: files in `<run>/built/<asset>/`, results in
`<run>/build_results.json` (an asset's earlier files are removed before it is rebuilt,
so a failed rebuild leaves none), and with `--save` the library entry (the lab's names,
and the names merged into it, become aliases; an entry already there gains them, and
is replaced, keeping its aliases, when an older version of the same builder made it),
so the next dry run finds them by name.

First builders:

| Builder | Data | Output | Issue |
|---|---|---|---|
| `molecule` | PubChem 3D coordinates (public domain; PUG REST, no key); idealized VSEPR geometry for one-center molecules; RDKit as an optional fallback | Ball and stick, standard CPK colors and radii, bond orders; lone pairs as translucent lobes when asked | #111 (built) |
| `macromolecule` | RCSB Protein Data Bank (CC0), biological assembly | Cartoon (tubes, helix cylinders, strand arrows; DNA and RNA with base rungs colored by a recorded key; ligands by element), chains colored apart; a molecular surface for very large assemblies; ball and stick for small pieces | #114 (built) |
| `dna` | Computed: idealized B-DNA dimensions | Double helix, flat ladder or single strand; backbones colored apart, bases by the same key | #114 (built) |
| `crystal` | Crystallography Open Database (CC0) | Unit cell or 2 x 2 x 2 block, ball and stick (ionic radii where charges are known) or touching spheres, cell edges | #114 (built) |

## Composite (#112, built)

The fallback for a model no library, builder or search source provides (the idea kept
from JW's pipeline, rewritten): an LLM describes the object as a **part plan**, code
builds it, a vision model reviews pictures of it, and one repair round follows a failed
review. The target is textbook-diagram quality: recognizable, with the must-be-right
facts correct, not photorealistic. The LLM never writes code and never does the 3D math.
`composite.py` holds the plan, the geometry and the prompts; `build_composites.py` is
the CLI; `render.py` is the renderer shared with the molecule builder.

**The part plan** (`CompositePlan`, one call per asset): `design_notes` first, then up
to 20 `parts` and up to 6 `cuts`.

| Field | Meaning |
|---|---|
| `name` | Unique, plain words ("left ventricle"); becomes the GLB node and material name |
| `shape` | `sphere`, `ellipsoid`, `box`, `cylinder`, `capsule`, `cone`, `torus`, `revolve`, `extrude`, `sweep` |
| `size` | The part's bounding box `[x, y, z]` before rotation, in the object's own units (only proportions matter) |
| `color`, `opacity` | `[r, g, b]` 0-255; opacity below 1 is see-through (a `BLEND` material) |
| `relation`, `target` | `at` (with `position`), or against another part: `on_top_of`, `below`, `left_of`, `right_of`, `in_front_of`, `behind`, `inside`, `around`, `centered_on` |
| `offset` | A shift after placing, as fractions of the target's size (sink one part into another) |
| `rotation` | Degrees `[x, y, z]` about the part's own center: about X, then Y, then Z |
| `bond_between` | `[a, b]` for a connector (vessel, strut, stem): a cylinder, capsule or cone from a's center to b's; code works out position, length and rotation |
| `profile` | For `revolve`: `[radius, height]` points spun around the vertical axis (a lens, vase, disc, volcano) |
| `outline` | For `extrude`: `[x, y]` points of a closed outline seen from the front; `size` z is the depth (a gear, leaf, prism) |
| `path`, `radius` | For `sweep`: the center line of a round tube (a vessel, strand, arch) |
| `smooth` | Round the profile, outline or path into a curve through its points (default: a path yes, the others no) |
| `blend_group`, `blend` | Parts sharing a group melt into one smooth organic surface; `blend` (0 to 1) is how softly this part melts in |

A cut has the same shape and placement fields plus `remove_from` (parts or blend
groups; empty means every part): a hollow, an opening, or a slab that removes half for
a cross-section. Axes: +X is the viewer's right, +Y up, +Z toward the viewer. A
profile, outline or path gives proportions only and is stretched to the part's `size`;
a torus's tube thickness is its `size` y. (Changed from the first sketch of this
section: no `depth` or `inner_radius` fields, since `size` already gives both.)

The schema is flat (optional fields per shape, plain `str` fields with enums, no
discriminated unions or free-key dicts) and strict for the LLM, while fields validate
leniently so **one validator reports every problem in one error** (one reask): unique
names; targets, connectors and cuts naming existing parts or groups; no placement
cycle; the parameters each shape needs (a profile of 3 points, a path of 2, an outline
that encloses an area and doesn't cross itself, a tube thinner than its part); sizes,
colors and opacity in range; blend groups of at least two parts; the part and cut
limits. Names are matched ignoring case and spacing.

**Geometry.**

1. Parts are placed in dependency order from the real bounding boxes of the parts
   already placed (a rotated part's box is the rotated one).
2. Shapes are `trimesh` meshes, closed and wound outward; a tube is swept along a
   Catmull-Rom curve with flat capped ends.
3. **Blend groups**: each member's signed distance field (written here in numpy, no
   extra package) is evaluated on a padded grid, joined by a smooth union (largest
   part first, each with its own softness), and turned into a surface by marching
   cubes (`scikit-image`). The surface is then **split by the nearest member**, so
   every part keeps its own color and node inside one organic form.
4. **Cuts**: a boolean difference (`manifold3d`) on the named parts, and on a blend
   group before it is split (naming one member cuts its whole group).
5. One mesh and one material per part, each a named node; centered and scaled to a
   unit cube; the first detail level (of four) within `library.MAX_MODEL_TRIANGLES` is
   used, and a model still over at the coarsest is refused.
6. `model.glb`, plus `front.png`, `side.png`, `top.png` (512 px) and a 3/4
   `thumbnail.png` (256 px) from `render.py`: matplotlib, painter's order, every view a
   rotation (never mirrored). The same plan gives byte-identical files. Models are
   flat-shaded (no vertex normals), like the molecule builder's.

A part with no surface of its own (inside a blend group, or removed by a cut) has no
node; the build notes say so, and the reviewer model is told.

**Review and repair.** The review (`CompositeReview`) gets the four pictures, the
description, the numbered must-be-right facts and the part names, and returns what the
pictures show, a verdict per fact (`met`, `note`), specific `problems` and `passes`.
Checked in one error: every listed fact judged exactly once, no pass with an unmet
fact, no fail without a problem. On a failed review (or a plan that can't be built),
the plan model gets its plan, the complaints and the pictures **once** and returns a
corrected plan, which is built and reviewed again.

| Status | Meaning |
|---|---|
| `built` | The review passed (first try, or after the repair: `repaired`) |
| `needs_review` | Built, but the review still fails after the repair, the review call failed, or it wasn't reviewed (`--no-review`); the files, pictures and complaints are kept for a person |
| `failed` | No plan (the call failed or stayed invalid after reasks), or nothing could be built |

**CLI.**

```
python "Code/Provisioning/build_composites.py" <run folder>
    [--only NAME ...] [--from-search] [--model KEY] [--review-model KEY]
    [--redo] [--rebuild NAME ...] [--no-review] [--save] [--library PATH]
```

- Targets: assets routed `composite`; with `--from-search`, also the models
  `search_results.json` left `no_match` (later runs remember them). The full run (#113)
  will chain search into this.
- Models: Claude Sonnet 5.5 plans and repairs, Claude Haiku 5.5 reviews (`--model`,
  `--review-model`); each through its own `llm.TrackedLLM`.
- `composite/<asset>/`: `plan.json` (the plan of the model in the folder, **editable**),
  `plan_v<n>.json` (every plan tried), `review_v<n>.json`, the model and pictures, and
  `v<n>/` with an earlier built version's files. The folder is built aside and swapped
  in whole.
- `composite_results.json`, rewritten after every asset: status and reason, each
  version (origin `plan` / `repair` / `edit`, build error or triangles, bounds, detail,
  nodes, notes, review), every call's record, cost by step, the library entry, and a
  `summary` (reviewed, passed first try, passed after repair, cost).
- A rerun skips decided assets and retries failed ones; `--redo` plans again from
  scratch. A redo that gets no new plan keeps the earlier result (`redo_error`).
- `--rebuild NAME` builds the edited `plan.json` as the next version with **no plan
  call** and reviews it (no repair); nothing else is processed. An edit with problems,
  or one that can't be built, changes nothing (`rebuild_error` lists every problem).
- `--save` stores `built` models (also from earlier runs) with
  `provenance.method = "composite"`, `builder = "composite"`, `builder_version`, the
  plan's hash as `record_id`, and the lab's names as aliases. A `needs_review` model is
  stored only when `--only` names it and an earlier run built it: a person accepted it, so its entry is marked
  `reviewed`. An entry is replaced when an older builder version made it or it came
  from a different plan (an edited one), never when it is newer, and a reviewed one
  only by another accepted build.
- License: project-made models are stored as **CC0-1.0**, authored by this project's
  composite builder. *An assumption until the owner confirms it.*
- Exit codes: **0** every asset built (or accepted by a person and saved); **1** some need review, failed or couldn't be
  saved; **2** bad input or environment.

## UI-like prefabs (#109, built)

The headset has no panel prefab. A UI-like object (`summaryPanelPrefab`,
`historyPanelPrefab`, `sliderPrefab`) is replaced in the bundled lab by:

- a **panel** object (a flat rounded board, or the headset's cube or quad), sized
  from the original `scale` and colored from its `color`, keeping **every component**
  the lab gives the original object (so a clickable tile stays clickable), and
- one or more `textPrefab` children with `TextMeshProComponent` text, written by
  an LLM from the module's narration and the object's role.

Clip deltas that changed the original object are moved to the panel. Interaction
comes from components, not from prefab names, so nothing the lab specified is lost.
When the name implies behaviour the lab never gave the object (a `controlPanelPrefab`
or `sliderPrefab` with no components), the gap is flagged for a reviewer in
`review_items` (§ Behaviour named as an asset). This mapping is a first try, judged
in headset testing.

How `rewrite_lab.py` does it:

- **The panel keeps the object's name**, position, rotation, scale, color, parent and
  every non-text component, so clip changes still reach it without being touched.
  Only its `prefab` changes. `--panel auto` (default) picks the shape from the lab's
  scale: when the scale is itself a board, bar or slab (smallest side at most half the
  largest, e.g. `[0.6, 0.4, 0.02]`), a headset `cube` takes exactly that size; a
  roughly uniform scale says nothing about the board, so the headset's `panel`
  (`panelPrimitive`: rounded corners, 0.02 thick, front facing -Z) gives it one.
  `--panel cube|panel|quad` forces one.
- **Text the lab wrote is kept exactly.** A `TextMeshProComponent` on the object moves,
  unchanged, to a `textPrefab` child (`<name>Text`); text a clip change puts on the
  object moves to a change on that child (a change with nothing else left is
  dropped). An object whose text only arrives in a later clip gets an empty label
  until then.
- **One LLM call per lab** (`PanelTexts`, through `llm.TrackedLLM`; default Claude
  Haiku 5.5, `--model`) writes a title (at most 60 characters) and a body (at most
  320) for the panels with no text at all, from the lab's objectives, the module, its
  narration, the plan's description and implied behaviour, the object's components
  and the panel's size. Checked under `panel_text_scope` (every listed panel once,
  the lengths; one error for all problems). `--no-llm`, or a failed call (exit 1),
  gives such a panel its object name as a title, and the results say so
  (`text_source`: `lab`, `clips`, `llm` or `name`).
- **Layout, by code.** Text sits 5 mm off the panel's -Z face (its front in the
  contract: z = -0.01 on `panelPrimitive` before the lab's scale), or on top, turned to lie flat (`eulerAngles [90, 0,
  0]`), when the lab laid the panel flat (thinnest in Y). A title takes the top 28 % of
  the text area and the body the rest; lines are wrapped by code at the largest line
  height that fits (8 % margins, an average glyph 0.55 line heights wide), and a text
  that can't fit above 3.5 % of the panel's height is marked `overflow`. A child
  inherits its parent's scale, so the child's scale divides it out (the text keeps
  its shape on a non-uniform panel) and sets the size: font size 30 with "72 pt is 1
  m tall" from the schema, which the moon lab's own labels contradict (the contract's
  open point 4), so the size is the least certain part. Text is near-black on a light panel and white on a dark
  one (colors written 0 to 1 are read as such; the text's own color is written
  0-255). All of this is a first try: the text's pivot and its real size are to be
  judged on the headset.
- **Implied behaviour.** An object whose asset has `implied_behaviour` and that
  carries no behaviour component is listed in the results' `review_items`, as the dry
  run's manifest lists it per asset.

## Rewriting shapes and UI-like objects (#109, built)

`rewrite_lab.py` is the stepping stone for the bundled lab's shape and UI objects
until the full run (#113) rewrites everything:

```
python "Code/Provisioning/rewrite_lab.py" "Artifacts/Data/Provisioning/testing/<run>"
    [--no-llm] [--model KEY] [--panel auto|cube|panel|quad] [--lab PATH]
    [--library PATH] [--no-preview]
```

It reads a dry-run manifest (status `planned`) and the lab it names, and writes a
copy; the original is never edited. Per asset, by its status in the plan:

| In the plan | The object's `prefab` / `texture` becomes |
|---|---|
| `available` (name or alias hit) | the library entry's name (`orbitMarkerPrefab` → `ringShape`, the ring model) |
| `reused`: `reuse` | the entry's name, and the library texture's name if one was chosen |
| `reused`: `textured_shape` | the primitive's prefab and the library texture's name |
| `planned`, route `shape` | the shape's prefab (`arrowPrimitive`, ...; `ringShape` for the ring); scale, color, texture and components stay |
| `planned`, route `ui` | a panel plus text children (§ UI-like prefabs) |
| `merged` | whatever its `same_as` target becomes |
| anything else (`search`, `composite`, a builder, flagged) | left as it is, and counted (#113) |

Output in the run folder: `rewritten/<lab file name>` (the lab),
`rewrite_results.json` (per asset what its objects became; per panel its shape, text,
text source and line heights; `review_items`; `images_pending`; the text call's
record with cost; the shape names used; the checks) and `preview/ui_panels.png`
(every panel drawn flat with its text, to review without a headset). Two checks must
pass or nothing is written (exit 1): the copy validates as a json_lab `Lab`, and no
component was lost or invented other than the text this step wrote, with every
non-text component still on its object. Exit codes: 0 rewritten; 1 the text call
failed or a check failed; 2 bad input.

With a plan made by rule (names that say panel, arrow, ring and so on), all 104 full
wave-2 labs rewrite into valid labs with every component kept (147 panels, 444 shape
objects); the smoke test repeats this. A live plan and a look on the headset or at
the preview are still owed. The rewritten lab is not a bundle yet: copying
`Models/ringShape.glb` and the textures in, the credits file and converting 0-1
colors (`bundle.normalize_colors`) come with the full run (#113).

## Output

### Working folder

`Artifacts/Data/Provisioning/[<run group>/]<run name>/`, never pooled with
`Benchmark/`:

```
provisioning_manifest.json     the run record and one record per asset
assets/<asset_id>/             files this run made or fetched, before acceptance
candidates/<asset_id>/         thumbnails of ranked search candidates
<Name>Lab/                     the bundle folder (Models/, Textures/, credits, lab JSON)
<Name>Lab.zip
```

Model files, textures and zips are gitignored, as narration's audio is. The
manifest is tracked like narration's.

### Bundled lab

A copy of the input lab. The original is never edited. In the copy:

- `prefab` values for provided models name their file in `Models/`; reused
  built-ins keep their name.
- `texture` values name their file in `Textures/`.
- UI-like objects are rewritten as above.
- The result must validate as a json_lab `Lab`.

- Colors are 0-255 (`bundle.normalize_colors()` converts 0-1 colors).

The headset looks a `prefab` up in `Models/<prefab>.glb`, then the primitive
names, then its built-in prefabs, else shows a gray placeholder cube
(`Code/HEADSET_CONTRACT.md`, #105).

### Resources zip

The zip from #92 gains:

- `Models/<name>.glb`, one per provided model used by the lab
- `Textures/<name>.jpg`, one per provided texture
- `CREDITS.txt` at the bundle root listing every CC-BY asset (title, author,
  source URL, license, changes made), in the format in `Code/HEADSET_CONTRACT.md`

`bundle.py validate --complete` checks that every `prefab` that is neither a
built-in nor a primitive, and every `texture`, in the bundled lab has its file
(#105); every texture ships, the moon-lab maps included. Narration and provisioning can run in
either order on the same bundle.

### `provisioning_manifest.json`

**Run record:**

| Group | Fields |
|---|---|
| Source | input path; `labId`; source model and level; `lab_name` (from the paired metrics file, if any) |
| Settings | LLM model(s) per step; library identity (`store`, `location`, `library_id`, `revision`, `content_hash`, `entries`) at the start and end of the run; license policy; sources used |
| Counts | assets by route; reused, built, found, assembled, placeholders; aliases added |
| Totals | LLM cost; wall time; transient retries; download size |
| Provenance | tool git commit; package versions; timestamps; `runs` list (one entry per run of the folder) |
| Status | `complete`, `needs_review` (placeholders shipped), `incomplete` (some assets failed; resume it), `failed` (stopped early) or `invalid` (the zip failed validation) |

**Per asset:** lab name(s) and merged duplicates; context; description; form;
route and every fallback taken, with reasons; the reuse shortlist and verdict;
ranked candidates (search); builder input and record id; vision review verdict and
repair; the accepted library entry; license and provenance; cost and time; status
(`reused`, `built`, `found`, `assembled`, `placeholder`, `failed`); and a **source
hash** of the request and settings, so `--resume` skips assets whose inputs are
unchanged.

### Paper metrics

From the manifest: share of assets per route, reuse rate (and how it grows as the
library grows), auto-pick acceptance in review, cost and time per lab and per asset,
and placeholder rate, reported per source model and level, and for the held-out set
per field (#115).

## Normalize (#113, `normalize.py`)

Every model the headset gets passes one step, whatever made it: read with trimesh,
**simplified** if over the triangle budget (pymeshlab's quadric edge collapse; a
textured mesh uses the texture-aware variant, so texture coordinates are kept; vertex
and face colors are kept; a mesh used by several nodes counts once per node and stays
shared), textures shrunk to 2048 px and opaque ones stored as JPEG, centered and scaled
to a unit cube, written as a GLB and checked with `bundle.inspect_glb` (the headset
validator's reader: no problems, within the budget, no texture lost), plus a picture.
Simplifying aims 3% under the budget, from the original each time, in up to three
passes: keeping hole edges, letting them move (scans with many holes stop short
otherwise), then aiming lower by what the second pass missed. It never goes over: what
can't reach the budget is an error. Each step is a line in the provenance's
`modifications` ("simplified from 94722 to 29095 triangles with pymeshlab (...)").
Deterministic for the same input. Search uses it now; builders and composites already
build within the budget, and the full run applies it to every model it bundles.

pymeshlab has wheels for Windows, macOS and Linux; on Linux it also needs
`libopengl0` and `libglu1-mesa`. Without it, models within the budget are still
normalized and models over it are reported, never shipped over.

`python "Code/Provisioning/normalize.py" <model> --out <folder> [--max-triangles N]`
normalizes one model to check by eye.

## Provisioning CLI (#106, #108, #113 built)

```
python "Code/Provisioning/provision_lab.py" <lab_output.json> --dry-run [--no-llm]
    [--no-reuse] [--save-aliases]
    [--model KEY] [--library PATH] [--metrics PATH] [--run-group NAME]
```

The plan (#106, #108), `--dry-run`:

- `--dry-run` audits the lab, looks every asset up in the library by name or alias,
  asks the reuse judge about the rest, makes the describe-and-route call for what is
  left, prints the plan and saves `provisioning_manifest.json` in
  `Artifacts/Data/Provisioning/[<run group>/]<lab>_<timestamp>/` (a second run in the
  same second gets its own folder). It downloads and builds nothing.
- `--no-llm` stops after the audit and the library lookup: no API key needed.
- `--no-reuse` skips the reuse judge: everything without a name hit is routed.
- `--save-aliases` saves the judge's single-entry matches (not built-ins) as library aliases (needs
  the judge and a library).
- `--model` picks the model for both LLM steps (default Claude Haiku 5.5).
- `--metrics` names the lab's metrics file (it must be a JSON object); by default the
  paired `*_metrics.json` is used (beside the output, else in the sibling `Metrics/`;
  an unreadable candidate is skipped and noted), for the source model, level and
  hierarchical purposes.
- Exit codes: **0** planned (or audited with `--no-llm`); **1** the reuse judge or
  the describe-and-route call failed (recorded in the manifest); **2** bad input or
  environment (not a lab, bad run group, a metrics file that isn't a JSON object, a
  library that can't be read or a `--library` or `$ARLEM_ASSET_LIBRARY` path with
  none, `--save-aliases` without the judge or a library, unknown model, missing SDK
  or API key).
- The plan manifest records: `status` (`planned`, `audited`, `failed`); the source
  (input, `labId`, metrics file and any skipped ones, source model, level, lab name,
  whether hierarchical); the library identity (or a note that there is none); the
  `reuse` record and the `routing` record (each: model, model id, provider,
  reasoning effort, `tool_choice`, and for that step's calls only: calls, prompt and
  completion tokens, seconds, transient retries, reask restarts, served models, cost,
  any error; reuse also the
  shortlist size); `aliases` (`saved`, the proposals and whether each was saved, and
  `library_after` when saved; an alias already on its entry, e.g. saved by another
  run meanwhile, counts as saved with `already`, as nothing was written); `llm`, the tracker summary for the whole run; the
  routes offered; counts by status, reuse decision, route (each asset that would be
  provided or reviewed once; merged ones follow their target) and form;
  `review_items`; and per asset its spellings, uses, component counts, narration,
  purpose, the judge's `none` and its reason when it decided one, `status`
  (`available` with the library entry and whether it matched by name or alias,
  `reused` with the judge's decision (or, merged into a reused asset, that asset's
  decision and `same_as`), `planned`, `merged` into another, `flagged` for
  a reviewer with its `review_route` and `review_reason`, or `unplanned`) and the
  plan.

### The full run (#113, built)

```
python "Code/Provisioning/provision_lab.py" <lab_output.json>
    [--model KEY] [--library PATH] [--run-group NAME] [--save]
    [--bundle FOLDER | --narrate PROVIDER] [--bundle-name NAME] [--panel auto|cube|panel|quad]
    [--no-reuse] [--save-aliases]
python "Code/Provisioning/provision_lab.py" --resume <run folder>
```

Without `--dry-run`, the plan above is followed by each step on the same run folder,
run as its own CLI would (their output is printed under a heading per step):

1. **build** (`build_assets.py`): the builder routes. A rerun keeps what an earlier
   run built from the same input, options and builder version (`--redo` on the
   stepping-stone CLI builds again).
2. **search** (`search_assets.py`): the search routes, simplifying the best match
   over the budget (`normalize.py`); a rerun searches only what is undecided.
3. **assemble** (`build_composites.py --from-search`): the composite routes and the
   models search found no match for.
4. **rewrite and bundle** (`package.py`): per asset what it became, from the steps'
   results files; a copy of the lab rewritten by `rewrite_lab.rewrite_run` with the
   made and found files as `provided` (they ship under the lab's own name when it is a
   valid file name; merged names follow their target; panel text an earlier run of
   the folder wrote is reused); 0-1 colors converted; then `<Name>Lab/` in the run
   folder with `Models/<prefab>.glb` (every model the lab names that the headset
   doesn't build: provided, or a non-built-in library entry such as the thin ring),
   `Textures/<texture>.jpg` (every texture the lab names, the moon-lab maps
   included), `CREDITS.txt` (one block per shipped file with a library record) and
   the lab JSON; zipped and validated. A name nothing provides stays as the lab wrote
   it: the headset shows a gray cube, and it is the only kind of file allowed to be
   missing (matched by kind and name). The lab is rewritten into `<run>/bundle_lab/`
   and checked there first: until it passes, the bundle folder and its zip are left
   as they were (and so is the manifest's bundle record). A model and a texture with
   the same name are separate results in every step.
   A bundle made without narration (no `--bundle`) has no audio, so each clip's
   `audioClip` is removed from its lab, as narration does for a clip it can't narrate
   (recorded as `audio_removed`); narrate first and use `--bundle` for a lab with audio.

What each asset became (`run.assets[].status`): `library`, `shape`, `ui`, `built`,
`found`, `assembled` (done); `needs_review` (a composite shipped although its review
failed); `failed`, `not_run`, `needs_simplifying` (a resume may still provide it);
`no_match`, `unsupported` (texture `draw` / `generate`: #118), `flagged`,
`unplanned` (placeholders, for a reviewer). Merged assets end as their target.

Run status (`run.status`, beside the plan's `status`, which stays `planned`):
`complete`; `needs_review` (placeholders or an unreviewed model shipped); `incomplete`
(something a resume may still provide, or the panel text call failed); `invalid` (the
rewritten lab failed its checks, the bundle failed validation, or it lacks a file
the run thought it shipped); `failed` (stopped early). The manifest's `run` part
also records the settings, each step's exit code, the bundle (folder, zip, shipped
files with their source and license, placeholders, renames, credits, colors
converted, the validation report), the rewrite, counts, LLM cost per step (the plan's
cost plus every run's own spend, summed over resumes) and one entry per run of the
folder (`runs`, each with its exit codes and spend). A step that stops on an
unexpected error counts as failed (exit 1): the run goes on and is recorded.

- `--save` stores what was built, found and assembled in the library (each step's
  `--save`).
- `--narrate PROVIDER` (`gemini` or `openai`) narrates the lab first, with
  `narrate_lab.py`'s defaults, into `<run>/narration/`, then adds the models to that
  bundle: one zip with audio and models. The voice key is checked before any paid
  call; `--resume` resumes the narration too (no clip is voiced again); a narration
  that doesn't finish leaves the run `incomplete` (exit 1). Its spend is recorded as
  `narration` beside the LLM costs.
- `--bundle FOLDER` adds to an existing bundle folder, e.g. one narration made: its
  lab JSON (with narration's clip names) is the lab rewritten, kept the first time in
  `<run>/bundle_source/` (with the bundle's own `CREDITS.txt`, kept ahead of the
  run's blocks) so a rerun rewrites the same source. Only files an earlier run of the
  same run folder shipped are removed; what narration or another tool put there stays.
  The zip is written beside that folder.
- `--resume` reruns a folder with its saved settings; each step skips what it
  decided before (no LLM call for it), so it retries only what failed or is left.
- Exit codes: **0** complete; **1** incomplete, invalid or failed (resume it);
  **2** bad input or environment (also a step stopping on it); **3** needs review.
- One asset failing is recorded and the run continues. A source's errors only
  affect that source's candidates.

The smoke test (Part 13) runs it offline end to end. A live run on a wave-2 lab per
topic and on held-out labs (#115), and a look on the headset, are still owed.

## Engineering rules (from the repo, not from JW's code)

- **LLM calls** go through `benchmark.create_instructor_client` plus
  `provider_create_kwargs` and are tracked with `InstructorTracker`, like every LLM
  entry point (CLAUDE.md). No retry loop around instructor.
- **Retries:** transient errors only (429 / 5xx / connection), as in
  `benchmark._transient_retryer()`, counted separately; this applies to source APIs
  and downloads too. Authentication and configuration errors fail at once.
- **Pricing** in `Code/Benchmark/tracking/pricing.py`; cost from reported usage,
  including reasks.
- **Environment check** before any call, in the style of
  `benchmark.require_environment()`: SDKs installed, API keys set for the chosen
  LLM and keyed sources.
- **Dependencies** in the root `requirements.txt` (`trimesh`, `pygltflib`, `Pillow`;
  `manifold3d`, `scikit-image` and `shapely` for the composite builder; `rdkit` optional), keys in the root `.env`. No separate environment.
- **Downloads** are untrusted: each goes into its own new folder, archive paths are
  checked so nothing writes outside it, file types are checked before parsing, and
  nothing downloaded is executed.
- **Offline smoke test** (`smoke_test.py`) with a fake LLM and mock source servers,
  in the style of `Code/Hierarchical/smoke_test.py` and `Code/Narration/smoke_test.py`.
- **Atomic writes** for the manifest and `library.json`.

## Decisions (owner, 2026-11-03)

1. Prefabs load by name from what is built in. Provided models need a new headset
   importer and a `Models/` folder in the zip. Textures load today; all are JPG
   celestial maps.
2. The moon-lab built-ins are the prefabs the moon lab uses (listed above); their
   source files exist in the Unity project.
3. CC-BY is acceptable, with a credits file.
4. Model and texture files stay outside git, except what we explicitly include
   (the seed list).
5. No hosted AI 3D generation for now; judge the other routes first.
6. UI-like prefabs map to panels plus text prefabs, then are judged in testing.

## Open questions (settled in the listed issue)

- The headset contract (`Code/HEADSET_CONTRACT.md`, #105) now follows the importer in
  Quest3_CyberAR#40. Still to do: see it on a headset and measure the budgets on the
  device. Decided 2026-12-15: arrow, cone, dome, grid and panel are named as headset
  shapes, not shipped as models; only the thin ring stays a provided model (the
  contract's "What this means for the simple shapes").
- How a flagged behaviour is moved to a component (#116).
- Default LLM model per step (#106), chosen from the current roster and recorded.

## Review of JW's `asset_pipeline/`

Branch `jw-expermiments`, commit ff8f529. A separate sub-project (about 10,000
lines of Python plus a Flask app) that turns **a typed sentence** ("a small gray
moon, 15 cm across") into a scaled, cataloged GLB:

1. An LLM parses the sentence into an `AssetSpec`.
2. A word-overlap matcher checks the catalog; otherwise an LLM classifies the object
   as `composite`, `parametric`, `imported` or `unclear`.
3. Composite: the LLM lists 2 to 12 primitive parts; Blender bakes them into one GLB.
4. Parametric: the LLM writes OpenSCAD, compiled with a repair loop and a check of
   the size it claimed.
5. Imported: search Poly Haven, NASA 3D Resources and Thingiverse; an LLM checks
   relevance by name, then by thumbnail; only a confident Poly Haven hit downloads
   without a person.
6. Blender normalizes every mesh (pivot, scale, decimation, UV unwrap).
7. Materials and a texture registry; real surfaces are never faked.
8. A vision LLM reviews a render and repairs it.
9. Validation, thumbnails, a build report, and a copy into a three.js viewer.

286 of its 287 unit tests pass offline on Linux; the one failure is a path-escape
test written with Windows separators. Its library holds 22 assets and 11 planet
textures, mostly test items.

**It never reads a lab** (JW's separate `asset_audit.py` reads one, but isn't
connected), and **it has no path to the headset** (output goes to the three.js
viewer). Reviewed against the goals above:

| Piece | Verdict | Why |
|---|---|---|
| Ladder: catalog → build → search → flag | **Keep idea** | Matches goal 2. Ours routes by form first and ships a placeholder instead of stopping. |
| Typed-sentence input (`spec`, `resolve-scene`) | **Drop** | Goal 1: the input is a lab. |
| Catalog matcher (word overlap + `difflib`, stopword lists) | **Drop** | **Reproduced:** it splits words only on non-letters, so camelCase lab names are one token. Against an entry tagged `dna`, `double`, `helix`, `dnaHelixPrefab` scores 0.16 and `dnaDoubleHelixPrefab` 0.23, far below its 0.85 match threshold. `dna ladder` scores 0.49, enough to be called a "variant" of the double helix. Its stopword lists were patched after each false match. Replaced by aliases, a shortlist and an LLM judge. |
| LLM geometry classifier | **Keep idea, rewrite** | One call per asset, subject-agnostic categories. Ours is one call per lab, routes by form, and lists registered builders. |
| Composite part plan with `bond_between` | **Keep idea, rewrite** | The best idea in the branch: the LLM decides what connects, code does the 3D math. Ours builds with `trimesh`, not Blender. |
| OpenSCAD parametric route | **Drop as default** | CSG output carries no per-part color, few of our assets are mechanical, and it needs a binary. Could return as a builder. |
| Blender for normalizing and baking | **Drop as default** | A hard dependency for most routes. `trimesh` / `pygltflib` cover building, normalizing and GLB export; Blender stays an optional converter. |
| Poly Haven and NASA 3D Resources clients | **Keep idea, rewrite** | Right sources (CC0 and public domain, no key). Ours share one candidate record and keep 30 hits, not 5. |
| Thingiverse | **Drop** | STL only (no color), mixed licenses, needs a token, mostly 3D-printing parts. |
| License tiers and allowlist; hidden hits counted | **Keep idea** | Our policy is fixed: CC0, public domain, CC-BY. |
| Provenance record and "no license, no size, no entry" | **Keep** | Goal 4. Ours adds the bundle credits file. |
| Two-pass relevance review (name, then thumbnail) | **Keep idea, extend** | Ours ranks the whole shortlist in one vision call and keeps the top 10, instead of a yes/no per candidate. |
| Auto-adopt only for Poly Haven | **Rewrite** | Ours auto-picks rank 1 from any source within the license policy if the vision ranking passed it; the top 10 stay available for review. |
| Vision review of built assets with repair | **Keep idea** | Catches broken builds (sticks that miss atoms). |
| Texture registry, download once and reuse | **Keep idea** | Folded into the one library. |
| Procedural noise textures (numpy) | **Drop** | Real surfaces come from maps, generic materials from ambientCG / Poly Haven. |
| Planet maps in `intake/` (Solar System Scope, CC-BY 4.0) | **Reuse as data, re-downloaded** | Their names match what our models invent. Fetched again from the source with licenses checked, not copied from the branch. |
| `llm/client_factory.py` with `tenacity` around instructor | **Drop** | **Reproduced:** `classifier._call_with_usage` retries every exception, including a 401 bad-key error (5 attempts before failing), and each attempt allows instructor 3 reasks, so up to 15 requests. It bypasses `create_instructor_client` and the Anthropic `tool_choice` guard. |
| `LLMCallEntry` cost logging | **Drop** | **Found:** `cost_usd` is never set anywhere (always 0.0), and usage is read only from the final response, so reasks go uncounted. We use `tracking/`. |
| "Needs review" result separate from failure | **Keep idea** | Ours is a status plus exit code 3, with a placeholder so the lab still loads. |
| Build report | **Keep idea, merge** | Into `provisioning_manifest.json`, rewritten after every asset. |
| Flask review app (Library / Create / Worklist) | **Defer** | The review data is kept now; a review tool comes later (#116), using this app as a reference. |
| Previews via Playwright + three.js | **Keep idea, rewrite** | Thumbnails are needed for review and vision checks; ours renders offline where possible. |
| `sync` into the viewer's assets folder | **Drop** | Our output is the resources zip. |
| Separate `requirements.txt`, `.env` and test tree | **Drop** | Use the repo's own. |
| Library contents (snowman, stool, armchair...) | **Drop** | Test items. |
| `datetime.utcnow()` | **Drop** | Deprecated; use timezone-aware times. |

Nothing from `asset_pipeline/` is copied. The ideas marked "keep" are reimplemented
to this spec.

## Sources researched (2026-11)

Model and texture libraries: Poly Haven, NASA 3D Resources, Smithsonian Open
Access, Poly Pizza, Sketchfab (download API needs a user login), Objaverse /
Objaverse++ / Cap3D, NIH 3D, ambientCG, NASA/USGS planetary maps, Solar System
Scope (CC-BY 4.0). Structure data: PubChem, RCSB PDB, Crystallography Open Database.
Generation (deferred): Meshy, Tripo, Rodin, Hunyuan3D (hosted, roughly $0.20 to
$1.50 per model in 2026, terms vary by plan) and TRELLIS.2 (MIT, open weights).
Code-CAD (not planned): OpenSCAD, CadQuery, build123d, Blender `bpy`; AutoCAD is
commercial and Windows-only with no good headless path. Verify terms, prices and
APIs before building against any of them.

## Issues

| Issue | Scope |
|---|---|
| #104 | This spec |
| #105 | Headset contract: `Models/`, naming, convention, budgets, credits, `bundle.py` |
| #106 | Audit, describe and route; `--dry-run` |
| #107 | Asset library, seed list, built-ins, planet maps |
| #108 | Reuse matcher |
| #109 | Simple shapes (the headset's shapes + the thin ring, with images), UI mapping, `rewrite_lab.py` |
| #110 | Search, ranked top 10, auto-pick |
| #111 | Builder interface; `molecule` builder |
| #112 | Composite builder with vision review |
| #113 | Normalize, rewrite, bundle, resume, smoke test |
| #114 | `macromolecule`, `dna` and `crystal` builders |
| #115 | Held-out generality check |
| #116 | Later: reviewer tool |
| #117 | Later: library-aware lab generation |
| #118 | Later: texture generation and diagram textures |
| #119 | Later: AI 3D generation |
