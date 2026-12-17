# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

This project generates structured JSON specifications for Augmented Reality Lab (ARLEM) educational experiences using LLMs (OpenAI, Google Gemini, Anthropic Claude). It uses Pydantic v2 models and the `instructor` library to produce validated, structured output from LLMs.

## Environment Setup

```bash
# Windows
./setup_windows.ps1

# macOS/Linux
chmod +x setup_unix.sh && ./setup_unix.sh
```

Manual setup:
```bash
python -m venv .venv
source .venv/bin/activate   # or .\.venv\Scripts\Activate.ps1 on Windows
pip install -r requirements.txt
```

API keys go in `.env` (git-ignored):
```
OPENAI_API_KEY=...
GEMINI_API_KEY=...
ANTHROPIC_API_KEY=...
POLY_PIZZA_API_KEY=...    # optional: provisioning search (Code/Provisioning/sources.py)
SMITHSONIAN_API_KEY=...   # optional: provisioning search (an api.data.gov key)
```

## Running Scripts

```bash
# Data conversion (legacy JSON → v2.0 schema)
python "Code/Data Processing/convert_lab_json.py"

# Run Jupyter notebooks
jupyter notebook "Code/Examples/ARLEM_Test.ipynb"

# Benchmark with a free-form topic (legacy path, single prompt template)
python "Code/Benchmark/benchmark.py" --model gpt-5.4-mini
python "Code/Benchmark/benchmark.py" --model gpt-5.4-mini claude-haiku-4.5 gemini-3.5-flash \
    --topic "Human Heart Anatomy"

# Benchmark with a YAML lab description at a specificity level (L1, L3, L4; L2 retired).
# --lab only discovers top-level YAMLs; Example/phases_of_the_moon_lab.yaml is not runnable.
python "Code/Benchmark/benchmark.py" --model claude-haiku-4.5 --lab apparent_retrograde_motion --level L3
python "Code/Benchmark/benchmark.py" --model gpt-5.4-mini --lab vsepr_molecular_geometry --level L4

# Switch output structure for L3-L4 (L1 ignores this)
#   single-module           - one DemoModule, many clips
#   multi-module (default)  - Lab with one DemoModule per scene
#   module-only             - bare DemoModule, no Lab wrapper
python "Code/Benchmark/benchmark.py" --model gpt-5.4-mini --lab apparent_retrograde_motion \
    --level L3 --structure multi-module

# Benchmark ARLEM specs via the YAML path (L3, L4; L1 returns LabOutline for every spec)
python "Code/Benchmark/benchmark.py" --model claude-haiku-4.5 --lab apparent_retrograde_motion --level L3 --spec arlem

# Sweep multiple output formats together (--spec takes 1, 2, or all 3 formats)
python "Code/Benchmark/benchmark.py" --model gpt-5.4-mini --lab apparent_retrograde_motion --level L3 \
    --spec json_lab arlem arlem_simple

# Run a pre-defined suite (quick = current small tier, full = current roster,
# wave2 = the paper's frozen roster)
python "Code/Benchmark/benchmark.py" --suite quick
python "Code/Benchmark/benchmark.py" --suite full
python "Code/Benchmark/benchmark.py" --suite wave2

# List registered models / available lab YAMLs
python "Code/Benchmark/benchmark.py" --list-models
python "Code/Benchmark/benchmark.py" --list-labs
```

Hierarchical generation (one module at a time: plan → asset plan → module; json_lab only):

```bash
# --run-group NAME -> Artifacts/Data/Hierarchical/NAME/ (keeps test and data-collection runs apart)
python "Code/Hierarchical/generate_hierarchical.py" --model gpt-5.4-mini --lab apparent_retrograde_motion --level L4 --run-group testing
python "Code/Hierarchical/generate_hierarchical.py" --resume "Artifacts/Data/Hierarchical/testing/Runs/<run name>"
python "Code/Hierarchical/smoke_test.py"   # offline check, no API keys (fake LLM + mock OpenAI/Anthropic)
```

Narration (finished lab -> one WAV per clip -> lab resources zip; json_lab only):

```bash
# --dry-run prints the clip plan and sends nothing; --run-group NAME -> Artifacts/Data/Narration/NAME/
python "Code/Narration/narrate_lab.py" "Artifacts/Data/Benchmark/Outputs/<run>_output.json" --provider gemini --dry-run
python "Code/Narration/narrate_lab.py" "Artifacts/Data/Benchmark/Outputs/<run>_output.json" --provider openai --run-group testing
python "Code/Narration/narrate_lab.py" "Artifacts/Data/Benchmark/Outputs/<run>_output.json" --provider gemini --spoken-form llm
python "Code/Narration/narrate_lab.py" "Artifacts/Data/Benchmark/Outputs/<run>_output.json" --provider gemini --spoken-form rules
python "Code/Narration/spoken_rules.py" preview "Artifacts/Data/Benchmark/Outputs/<run>_output.json"   # rules before/after
python "Code/Narration/spoken_rules.py" terms "Artifacts/Data/Benchmark/Outputs"   # terms the glossary doesn't cover
python "Code/Narration/narrate_lab.py" "<lab>_output.json" --provider gemini --spoken-form llm --text-only   # spoken text only, no audio; --resume narrates it
python "Code/Narration/compare_runs.py" "Artifacts/Data/Narration/<run group>"   # modes side by side: cost, time, changed clips
python "Code/Narration/narrate_lab.py" --resume "Artifacts/Data/Narration/testing/<run name>"
python "Code/Narration/bundle.py" validate "<Name>Lab.zip"   # --complete: every model/texture the lab names must be in it
python "Code/Narration/smoke_test.py"   # offline check, no API keys (fake TTS + mock OpenAI/Gemini)
```

Provisioning (models and textures for labs: the asset library, the plan, simple shapes and UI mapping, the molecule, structure and composite builders, search and simplifying, and the full run that bundles it all, #106-#114):

```bash
# The full run: plan, build, search (simplifying), assemble, rewrite a copy of the lab and bundle it:
# <run>/<Name>Lab/ (Models/, Textures/, CREDITS.txt, lab JSON) + <Name>Lab.zip, validated. Exit 0 complete,
# 1 incomplete/invalid (resume it), 2 bad input, 3 needs review (placeholders shipped). --save stores what it made.
python "Code/Provisioning/provision_lab.py" "Artifacts/Data/Benchmark/Outputs/<run>_output.json" --run-group testing
python "Code/Provisioning/provision_lab.py" "<lab>_output.json" --bundle "Artifacts/Data/Narration/testing/<run>/<Name>Lab"   # add to narration's bundle
python "Code/Provisioning/provision_lab.py" "<lab>_output.json" --narrate gemini --run-group testing   # narrate first (<run>/narration/), one zip with audio and models
python "Code/Provisioning/provision_lab.py" --resume "Artifacts/Data/Provisioning/testing/<run>"
# --dry-run: audit + library lookup + reuse judge + describe and route (two LLM calls); builds nothing.
# --no-llm stops after the audit (no key); --no-reuse skips the judge; --save-aliases saves its matches.
# Output: Artifacts/Data/Provisioning/[<run group>/]<lab>_<ts>/
python "Code/Provisioning/provision_lab.py" "Artifacts/Data/Benchmark/Outputs/<run>_output.json" --dry-run
python "Code/Provisioning/provision_lab.py" "Artifacts/Data/Benchmark/Outputs/<run>_output.json" --dry-run --no-llm
# Build what a dry run routed to a builder (molecules from PubChem): <run>/built/, build_results.json;
# --save stores them in the library with the lab's names as aliases.
python "Code/Provisioning/build_assets.py" "Artifacts/Data/Provisioning/testing/<run>" --save
python "Code/Provisioning/molecule.py" "xenon tetrafluoride" --lone-pairs --out <folder>   # one molecule, to check by eye
python "Code/Provisioning/macromolecule.py" "4HHB hemoglobin" --out <folder>   # a PDB entry (--surface, --ss-colors)
python "Code/Provisioning/dna.py" "12 base pairs ATGCGTAC" --out <folder>      # idealized B-DNA (--ladder, --single-strand)
python "Code/Provisioning/crystal.py" "halite NaCl" --out <folder>             # a COD crystal (--block, --space-filling)
# Search what a dry run routed to search (Poly Haven, NASA 3D, ambientCG, Poly Pizza, Smithsonian): rank by one vision call per asset,
# auto-pick, keep the top 10 (search_results.json); --no-vision (no key), --choose NAME=RANK, --save.
python "Code/Provisioning/search_assets.py" "Artifacts/Data/Provisioning/testing/<run>"
python "Code/Provisioning/search_assets.py" "Artifacts/Data/Provisioning/testing/<run>" --choose heartPrefab=2 --save
python "Code/Provisioning/normalize.py" <model.glb> --out <folder>   # simplify/normalize one model to check by eye (#113)
# Assemble what a dry run routed to composite (and, with --from-search, what search found no match for):
# an LLM part plan, built by code, reviewed by a vision call, repaired once (composite_results.json,
# composite/<asset>/). --rebuild NAME builds an edited plan.json with no plan call; --no-review; --redo; --save.
python "Code/Provisioning/build_composites.py" "Artifacts/Data/Provisioning/testing/<run>" --from-search
python "Code/Provisioning/build_composites.py" "Artifacts/Data/Provisioning/testing/<run>" --rebuild heartPrefab --save
# Rewrite what a dry run routed to shape or ui (and what the library has) into a copy of the lab:
# <run>/rewritten/<lab>.json, rewrite_results.json, preview/ui_panels.png. One LLM call writes the text of
# panels that have none; --no-llm uses their names (no key); --panel auto|cube|panel|quad.
python "Code/Provisioning/rewrite_lab.py" "Artifacts/Data/Provisioning/testing/<run>"
python "Code/Provisioning/shapes.py" list                          # every shape and its prefab name
python "Code/Provisioning/shapes.py" build ring --out <folder>     # the one provided shape (a thin ring), to check by eye
```

Asset library:

```bash
# Library folder: --library PATH, else $ARLEM_ASSET_LIBRARY, else Artifacts/Assets/Library/ (gitignored)
python "Code/Provisioning/library.py" seed       # build/update from seed_assets.json (downloads, checks sha256; builds the thin ring)
python "Code/Provisioning/library.py" validate   # every entry and file; exit 1 on errors
python "Code/Provisioning/library.py" info       # library_id / revision / content_hash: record these when comparing machines
python "Code/Provisioning/library.py" find 2k_jupiter
python "Code/Provisioning/headset_test_bundle.py"   # test bundle for the headset importer (HEADSET_TEST.md); --placeholder
python "Code/Provisioning/smoke_test.py"         # offline check, no network (mock download server, throwaway library)
```

Analysis and reporting (reads saved run artifacts, no LLM calls):

```bash
# Notebook/HTML reports -> Artifacts/Data/Benchmark/Reports/
python "Code/Analysis/reports/build_statistics_report.py" --since 00000000 --label all
python "Code/Analysis/reports/build_summary_report.py"    --since 00000000 --label all

# Publication figures -> Artifacts/Paper/figures/ (+ tables/)
python "Code/Analysis/figures/cost_figures.py"
python "Code/Analysis/figures/timing_figures.py"
python "Code/Analysis/figures/cost_by_model_figures.py"

# Re-cost a run table against current tracking/pricing.py rates
python "Code/Analysis/reprice_runs.py"     "Artifacts/Data/Benchmark/Reports/benchmark_runs_wave2.csv" --dry-run

# Render any figure script against a repriced table, as _repriced siblings
CSV="Artifacts/Data/Benchmark/Reports/benchmark_runs_wave2_repriced.csv"
python "Code/Analysis/figures/cost_figures.py" --runs-csv "$CSV" --suffix _repriced
```

There is no test runner or linter configured. Validation is done via Pydantic model instantiation and Jupyter notebooks.

## Architecture

### Data Flow

```
Original moon lab reference data:
  Artifacts/Data/Original Moon Lab/Raw/       ← raw Unity transmission JSON
  Artifacts/Data/Original Moon Lab/Processed/ ← manually optimized versions

Benchmark runs:
  Artifacts/Lab Descriptions/*.yaml   ← topic source-of-truth (six fields)
  → prompt_builder.py (loads YAML, builds L1/L3/L4 prompt + picks response model)
  → benchmark_config.py (model registry + legacy prompt templates + BenchmarkRunConfig)
  → benchmark.py (runner + client factory)
  → instructor + tracking/ (token/retry tracking)
  → Lab / DemoModule / LabOutline generation
  → lab_metrics.py (structural analysis)
  → Artifacts/Data/OneShot/[<run group>/] (output + metrics JSON, prompts/)
    (Artifacts/Data/Benchmark/ is the frozen wave-2 sweep and is never written)
  → Artifacts/Data/Errors/   ← instructor error logs (gitignored)

Hierarchical runs (Code/Hierarchical/, json_lab only):
  Lab YAML → plan (LabPlan) → per module: ModuleAssetPlan → PlannedDemoModule
  → Lab assembled in code → Artifacts/Data/Hierarchical/[<run group>/]{Runs,Outputs,Metrics}/

Analysis (everything below reads run artifacts; nothing here calls an LLM):
  Artifacts/Data/Benchmark/Metrics/ + Outputs/
  → Code/Analysis/benchmark_dataframe.py  (load_runs → one tidy row per run)
  → Code/Analysis/reports/   → Artifacts/Data/Benchmark/Reports/ (ipynb, html, csv)
  → Code/Analysis/figures/   → Artifacts/Paper/figures/ (pdf, png)
                             → Artifacts/Paper/tables/  (tex)
```

**Committed run data**: `Artifacts/Data/Benchmark/` holds only the wave 2 sweep
(2026-07-10, 385 runs, one provenance-stamped stack), which is the paper's dataset.
`Artifacts/Data/Benchmark_formative_202606-07/` is the frozen earlier archive;
never pool the two. `suite_results_*.json` is gitignored, so in a clone failed
runs survive only in the `Reports/` CSVs. `README.md` is the data guide. New
one-shot runs (any roster, `--suite wave2` included) go to
`Artifacts/Data/OneShot/[<run group>/]` (`benchmark.py --run-group NAME`), so they
are never pooled with the paper's data; `load_runs()` still reads `Benchmark/` (#79).

**Reports/ vs Paper/**: `Artifacts/Data/Benchmark/Reports/` is the exploration
layer (notebooks, HTML, CSV). `Artifacts/Paper/` is the publication layer —
everything the LaTeX document `\includegraphics`es or `\input`s, figures and
tables alike, hand-authored and generated together.

### Key Models

**`Code/Schemas/json_lab.py`** — Lab JSON models (Claude/OpenAI):
- `Lab` → `DemoModule` → `Clip` → `SceneObject` → components
- Components are a plain (smart) `Union` resolved on the LLM-facing `type` Literal (no `discriminator=`, which Gemini rejects); the headset-facing `componentType` is hidden from the schema and auto-filled
- `ObjectChange` uses sparse delta format (only changed fields per clip)
- `NewComponent.inputs` (optional, #74): structured inspector fields `{name, type, description, value}` (`ComponentInput` / `NewComponentInput`; `name` normalized to camelCase, `type` free text). It defaults to `None`, so outputs without it (wave 2 included) dump unchanged, but it **changes the one-shot tool schema**: future one-shot runs aren't comparable with wave 2 on this field
- `component_entry_checks()` (opt-in ContextVar scope): each component entry is validated against the one class its `type` tag names, so a bad entry gives one error line instead of every union member's failure. Only the hierarchical module step enters it; one-shot reask text is unchanged
- `DemoModule` is also a valid top-level response model (used by the
  `--structure module-only` mode of the prompt builder)

**`Code/Schemas/lab_outline.py`** — Minimal response model for L1 outline prompts:
- `LabOutline` → `OutlineScene` (scene_name, brief_purpose, key_visuals, student_actions)
- No discriminated unions or prefab refs — works on every provider including Gemini
- Intentionally permissive; will be refined as L1 failure modes surface

**`Code/Schemas/module_asset_plan.py`** — `ModuleAssetPlan`, the hierarchical pipeline's per-module plan:
- `design_notes` first, objects (with `purpose`), `new_components` (each new single-purpose component declared **once**: PascalCase `name`, `behavior_description`, `why_existing_insufficient`, required `inputs`; #77), components (attachments only: `object_name`, free-form `component_type`, `rationale`), interactions (`{object_name, action, effect}`), `clip_beats`
- One validator reports **all** problems in a single error (one reask): components/interactions must name a planned object, no duplicate object names or object/component pairs, no duplicate declarations or input names; under an `asset_plan_validation(catalog, allow_new=..., min_objects=..., min_clip_beats=...)` ContextVar scope, `component_type` must be in the catalog or in `new_components`, a declaration must not duplicate the catalog, `--no-new-components` means `new_components` is empty, and per-module minimums apply (instructor's `context=` is avoided because it Jinja-renders messages). A declared but unattached new component is a soft metric (`plan_adherence.unattached_new_components`), not a reask

**`Code/Schemas/arlem_full.py`** — Full ARLEM specification:
- `ARLEMScenario` contains a `Workplace` (static environment) + `Activity` (logic/workflow)
- Cross-validation: `ARLEMScenario.validate_activity_flows()` checks activity actions against workplace resources
- `things` / `places` are plain `List[Tangible]` (`Person` subclasses `Tangible`); no discriminated unions

**`Code/Schemas/arlem_simplified.py`** — Reduced ARLEM subset, same `ARLEMScenario` shape (`--spec arlem_simple`)

### Benchmark System (`Code/Benchmark/`)

Generation only — this is the one layer that calls an LLM. Post-run analysis
lives in `Code/Analysis/` (below) and never imports the other way around.

**`benchmark.py`** — CLI runner. Creates instructor clients per provider, wraps them with `InstructorTracker`, generates a lab, analyzes output, saves results. Supports two prompt-construction paths:
- Legacy: `--topic "..."` uses the templates in `benchmark_config.py`
- YAML-driven: `--lab <topic_name> --level {L1,L3,L4}` delegates to `prompt_builder.build_prompt()` and also picks the response model

**`benchmark_config.py`** — Model registry (`MODELS` dict), legacy prompt templates, `BenchmarkRunConfig` dataclass. Add new models here. The registry holds two rosters: `CURRENT_MODELS` (issue #72, 2026-10: GPT-6.1 Sol / GPT-6 Luna, Claude Opus / Sonnet / Haiku 5.5, Gemini 4 Argon / 3.8 Flash / 3.5 Flash-Lite), which the suites and tier flags use, and the frozen `WAVE2_MODELS` (the paper's 11 models, `--suite wave2`). Wave-2 entries stay registered with unchanged display names, which the figures key on. `BenchmarkRunConfig` carries optional `lab_name`, `level`, and `structure` fields for the YAML-driven path; when both `lab_name` and `level` are set, the benchmark runner bypasses `get_prompt()` and calls `build_prompt()` instead. Defaults: `min_objects=4`, `min_clips=5`.

**`prompt_builder.py`** — Loads a `<topic>_lab.yaml` from `Artifacts/Lab Descriptions/` into a `LabDescription` dataclass (plain dataclass, not Pydantic — input layer doesn't cross a system boundary). Strips `*` authoring flags and `[REVIEW: ...]` markers silently at load time. `build_prompt(lab, level, spec_type, structure=..., min_objects=..., min_clips=..., min_things=..., min_places=..., min_actions=...)` returns `(prompt_string, response_model_class)`. Levels:
- **L1** — field/course/description → `LabOutline` (rough outline; not a full spec)
- **L3** — L1 input + `learning_objectives` → full spec
- **L4** — L3 + `detailed_script` → full spec

**L2 retired (issue #31):** L2 was "full spec from the L1 input (no learning objectives)." Its structural metrics tracked L3 (same input + objectives) too closely to justify the run budget, so it was dropped. The gap at L2 is intentional — level numbers encode *input specificity*, not a contiguous ordinal (L4 = has the detailed script). Renumbering to a contiguous L1/L2/L3 is deferred to a possible later migration to avoid breaking comparability with the formative-run artifacts.

`--structure` (json_lab L3–L4 only) selects the output shape: `multi-module` (default, one DemoModule per scene), `single-module` (one DemoModule, many clips), or `module-only` (bare `DemoModule`, no `Lab` wrapper). For **ARLEM** (`arlem` / `arlem_simple`) at L3–L4, `build_prompt` returns an `ARLEMScenario` and ignores `--structure` (ARLEM has a single output shape). L1 returns the spec-agnostic `LabOutline` for every spec.

Prompts are deduped: one file per `(lab, level, spec, structure)` tuple under the output folder's `prompts/` (`Artifacts/Data/Benchmark/prompts/` for wave 2). Every metrics record carries `lab_name`, `level`, `structure`, and `prompt_file` for traceability. Pass `--no-save-prompts` for large sweeps or `--overwrite-prompts` after a wrapper-template tweak.

**`lab_metrics.py`** — Post-generation structural analysis:
- `analyze_json_lab()` — counts objects, clips, components, text labels, object changes, prefab diversity. Shaped for the full `Lab` schema; reports zeros for `LabOutline` outputs (L1 runs)
- `analyze_assets()` — counts **novel assets** the model invented (prefabs/textures not in the moon-lab library, deduped per lab — what we'd have to author) plus audio volume. Holds the known-asset lists (`KNOWN_TEXTURES`/`KNOWN_PREFABS`), kept in sync with the `SceneObject.prefab`/`.texture` descriptions in `json_lab.py`; returns `novel_prefab_names`/`novel_texture_names` for qualitative review. Not stored in metrics files — computed at dataframe-load time from saved outputs. See `Code/Analysis/reports/STATISTICS_REPORT.md`
- `analyze_arlem()` — counts things, places, actions, activates/deactivates, triggers, POIs

**`tracking/`** — Token/retry tracking module (copied from `feature/instructor-tracking`):
- `InstructorTracker` / `TrackedClient` — wraps instructor clients, hooks into completion events
- `PricingCalculator` / `DEFAULT_PRICING` — cost calculation; update `tracking/pricing.py` when adding new models. Entries can carry `cached_input` / `cache_write` rates (current roster only, issue #72), and cost bills uncached input, cache reads and cache writes each at its own rate. `TokenUsage.prompt_tokens` is all input on every provider (Anthropic's separately reported cache reads/writes are folded in); `cached_tokens` and `cache_write_tokens` are parts of it
- `BenchmarkExporter` — export to JSON, CSV, or Markdown
- **Served model**: each attempt records the model id the response reports (`served_model_of`: Gemini `model_version`, OpenAI/Anthropic `model`); `summary()` and both run records carry `served_models`, and both CLIs (and the gate probe) warn when it isn't the requested id or a dated snapshot of it. Google serves `gemini-3.5-flash` with `gemini-3.6-flash` since 2026-10-08; cost is still priced as the requested id

New benchmark outputs go to `Artifacts/Data/OneShot/[<run group>/]` (the wave-2 runs in `Artifacts/Data/Benchmark/` use the same layout):
- `{model}_{spec}[_{level}]_{timestamp}_output.json` — the generated Lab / DemoModule / LabOutline / ARLEM JSON (`{level}` is present on the YAML-driven L1/L3/L4 path)
- `{model}_{spec}[_{level}]_{timestamp}_metrics.json` — full tracking record (includes `prompt_file` reference for YAML-driven runs)
- `suite_results_{timestamp}.json` — combined results across all suite runs
- `prompts/{lab}_{level}_{spec}[_{structure}].txt` — assembled user prompt, written once per unique tuple

`probes/` holds one-shot provider/schema diagnostics (`probe_gemini_unions.py`,
`probe_unified_schema.py`, `probe_arlem_unified.py`) and the instructor-upgrade
gates (`probe_tool_schemas.py`, `probe_retry_gates.py`; see LLM Integration). They
are not part of the pipeline — they exist to re-test a provider quirk on demand.

### Hierarchical Generation (`Code/Hierarchical/`)

Second generation entry point (json_lab only). Builds a lab one module at a time
instead of in one `Lab` call; see `HIERARCHICAL.md`.

- **`pipeline.py`** — `HierarchicalPipeline`: plan (`LabPlan` = `LabOutline` + scene
  cap, default 8) → per scene a `ModuleAssetPlan` → a `PlannedDemoModule` (DemoModule
  + a check that every `NewComponent` was planned or is in the catalog and uses only
  its declared input names) → `Lab`
  assembled in code. Each step has its own retry budget, is regenerated alone on
  terminal failure (`step_attempts`; 401/403/404/auth/config errors fail at once),
  is saved to `Runs/<run>/`, and can be resumed; the metrics file is rewritten after
  every step. Accepted steps get new-component names/descriptions/input definitions
  normalized to one canonical form, keeping each instance's input values (logged as
  `normalizations`). Imports the client factory and `guarded_create` (provider kwargs inside
  the transient retryer, with transient-retry and reask-restart counts) from `benchmark.py`,
  so the Gemini and Anthropic guards apply.
- **`registry.py`** — component catalog (built-ins with full field descriptions,
  derived from the json_lab classes, plus NewComponents from accepted modules),
  invented prefabs/textures with their planned purpose, and per-module summaries
  with a `covered:` line, carried forward into later prompts so they get reused.
- **`review.py`** — `Checkpoint` (with `feedback_history`, and `last_error` /
  `rejected_output` when an edit failed validation), `Approve` / `Revise(feedback)` /
  `Replace(output)`, `Reviewer` protocol, `AutoApproveReviewer` (default).
  Human-in-the-loop and LLM self-critique reviewers (#69) plug in here.
- **`prompts.py`** — templates for the plan, asset-plan and module steps. Every
  prompt opens with the same lab-description + approved-plan block (the asset-plan
  and module builders take `shared_opening` and append their task) so providers
  with prefix caching bill it at the cached rate. For Anthropic the pipeline marks the
  end of that opening (`prompts.shared_opening`) as a `cache_control` breakpoint on
  asset-plan and module requests (#73); the cache is shared per step type, because
  each step type sends its own tool and its own system tool line, and both come
  before the messages in the cached prefix.
- **`generate_hierarchical.py`** — CLI (`--run-group`, per-step retry budgets,
  `--min-objects`/`--min-clips` **per module**, `--max-scenes`, `--no-save`,
  `--resume`). **`smoke_test.py`** — offline test (fake LLM + mock OpenAI and
  Anthropic servers).

Outputs go to `Artifacts/Data/Hierarchical/[<run group>/]` and are never pooled with
`Benchmark/`. Metrics keep the benchmark record's keys (`load_runs()` reads them),
plus `status`, `steps[]`, `totals`, `normalizations`, `plan_adherence` (incl. soft
metrics), `review_log`, `registry`. `retries` is the true reask count (requests − 1
per instructor call; API errors end the call, transient re-sends are counted in
`transient_retries`) since the #71 fix; files recorded before it (wave 2
included) count each failed parse twice, so use `parse_errors` for those. Since the
same fix the error counters (`completion_errors` / `api_errors`) also count failures
instructor fires no hook for (max_tokens truncation, a non-retryable parse failure);
earlier records counted those as 0. Per-module
minimums make these labs deliberately bigger than one-shot runs (lab-wide minimums).

**Script names are PascalCase.** `json_lab.NewComponent.scriptName` normalizes to
PascalCase (`to_pascal_case` in `_schema_helpers.py`) instead of retrying, and
`ModuleAssetPlan` does the same for new component names; compare names with
`module_asset_plan.component_key()`. This also changes future one-shot runs' tool
schema text and output casing (wave 2 is unaffected).

### Narration (`Code/Narration/`, milestone "Narration Generation", #90)

`NARRATION.md` (#91) is the spec: turn a finished lab's existing `Clip.narration` into
one audio file per clip, named `<audioClip>`, and bundle it into the lab resources zip.
Output goes to `Artifacts/Data/Narration/` (`.wav` files and zips are gitignored; the
manifests and the bundled lab JSON are tracked). JW's `narration_generator/` (branch
`jw-expermiments`) was reviewed in the spec, not reused.

- **`bundle.py`** (#92): the resources zip. `<Name>Lab.zip` holds one folder `<Name>Lab/`
  (the headset opens the folder named after the zip) with `Audios/<audioClip>.wav`
  (24 kHz, 16-bit PCM, mono), `Textures/`, `Videos/` and `<Lab_Name>.json` (v2.0 as is).
  Names come from `labId` (`bundle_names()`; `--bundle-name` overrides). It also builds
  reproducible zips (`zip_bundle()`) and validates zips or folders
  (`validate_bundle()`, `bundle.py validate`).
- **`Code/HEADSET_CONTRACT.md`** (#105): what the zip carries for the headset, shared with
  provisioning. `Models/<prefab>.glb` (glTF 2.0, self-contained, no Draco/meshopt/KTX2,
  +Y up, centered, largest side 1, at most 50,000 triangles, 300,000 per module), primitive
  names (`cubePrimitive` etc., exact case; no file), `Textures/<texture>.jpg` (every texture,
  JPEG, at most 2048 px), `CREDITS.txt`, colors 0-255 (`normalize_colors()`; 24 wave-2 labs
  write 0-1), and the lab's `color` painting only materials named `tint`. `validate` checks
  it with stdlib header parsing (`inspect_glb()`, `image_size()`); models and textures the
  lab names but the bundle lacks go in `Report.missing`, errors only with `complete=True` /
  `--complete`, so narration-only bundles still pass. It follows the headset importer
  in Quest3_CyberAR#40 (twelve shape names in `bundle.PRIMITIVES`, each fitting a 1 m cube;
  the headset also reads 0-1 colors; `pointerReceiver` maps to the XR Interaction Toolkit),
  except the `tint` rule, which the headset takes from here (one commit on Quest3_CyberAR
  branch `claude/vibrant-brown-lbjvh3`). Cited against that branch; **nothing seen on a
  headset yet**. Also open: budgets measured on a device, what a click does, text size. For
  #109 this means arrow, cone, dome, grid and panel are named as headset shapes, and
  only the thin ring is still a provided model (the contract has the table).
  `demoButtonPrefab` (the headset's nav button) is warned when a lab names it;
  `labObject` (its empty container) counts as missing; a built-in not in the app's spelling
  (`BUILTIN_SPELLING`) is warned. Narration's bundled copy gets `normalize_colors()`.
- **`Code/Provisioning/headset_test_bundle.py`** + **`HEADSET_TEST.md`**: a hand-built bundle
  (`FullTransmissionLab.zip`, the only folder the headset's test scene opens) with every
  shape the headset builds, two provided models (one with a `tint` material), a texture and mid-range
  colors, and what each should look like on the headset. Needs `2k_moon` in the library.
- **`narrate_lab.py`** (#93): the CLI. It plans clip names (generated from `clipName`,
  prefixed `m{module:02d}_` only when it repeats; sanitized, deduplicated, shared,
  dropped; compared ignoring case; applied to the bundled copy only), synthesizes one
  request per clip, and rewrites `narration_manifest.json` after every clip. `--resume`
  skips clips whose source hash matches, also after a stop-the-run error or a crash
  (unreached clips keep their previous records). It zips and validates only when every clip has audio.
  `--text-only` runs just the spoken-form pass (no audio, no voice key); resuming that folder
  narrates it with the cached spoken text. Run folders are named `<stem>_<provider>_<mode>_<stamp>`.
  **`compare_runs.py`** tabulates runs of the same labs by spoken-form mode (cost, time, changed
  and flagged clips) and lists the clips whose spoken text differs, to listen to. The manifest's `calls` list logs every
  request in every run (TTS attempts and retries, spoken-form first attempt, reasks and re-sends)
  with its own cost; `totals.total_cost_usd` is that spend, all of it, beside
  `kept_audio_cost_usd` (what the bundled audio cost). An HTTP error reply costs $0; a request
  with no reply and no usage is `null` (`calls_cost_unknown`), never guessed. Transient
  errors, and requests abandoned at the 90 s per-request limit, are retried with
  `benchmark._transient_retryer()`'s policy and recorded per clip with a readable reason
  (`transient_errors`); 401/402/403/404 and unusable audio stop the run. A 429 is read
  (`rate_limit_info`): a used-up daily quota (Gemini `...PerDay...` QuotaFailure) or balance
  (OpenAI `insufficient_quota`) stops the run; a rate limit waits the provider's RetryInfo /
  retry-after (capped at 60 s); 3 clips in a row failing on rate limits stop the run.
  Cost comes from reported tokens via `tracking/pricing.py` (TTS entries are from
  secondary sources; checking them against billing is #101).
- **`spoken_form.py`** (#94): the text each clip sends to the voice service
  (`--spoken-form {none,rules,llm}`; default `rules`, chosen in the #94 measurement:
  free, deterministic, and every mode agreed on the notation that mattered). LLM mode is one
  call per lab to a cheap registry model (`--spoken-form-model`, default
  `claude-haiku-5.5`, the measurement's pick) through `create_instructor_client` +
  `provider_create_kwargs`, with the `LabSpokenForms` response matched back by audio
  name. `check_spoken()` compares the spoken text with the narration word by word in
  code and **flags, never rejects**: a flagged clip is narrated with the model's text,
  and a missing or empty clip, or a failed call, falls back to the narration (re-sent on
  the next run). The call uses low reasoning effort, tags are matched after trimming
  brackets, spaces and case, and a failed call's tokens are still recorded. Results are
  cached in the run folder's `spoken_forms.json`, so reruns don't re-bill audio; a
  reviewer can edit `spoken_text` there and `--resume` redoes only that clip.
- **`spoken_rules.py`** + **`glossary/`** (#94, rules mode): no LLM. General notation rules
  (formulas by element-symbol parsing, number + unit, degrees, decimals "104 point 5", ranges,
  Greek, operators, letter chains and sequences); digits otherwise stay. Ambiguous notation
  (`5'`: prime / feet / arcminutes) is decided by clue words found anywhere in the lab
  (`senses`), strong local patterns first; what can't be decided (an unknown acronym, a prime
  with no clues, a symbol with no rule) is left as written and flagged. Glossary layers, last
  wins: `glossary/shared.yaml` (pronunciation only) → `glossary/topics/<topic>.yaml` →
  `--glossary FILE` → the run folder's `glossary.yaml` (also on `--resume`). The manifest records
  `glossary_version` (content hash), the layers and `unresolved_terms`. `preview` and `terms`
  subcommands review it without any request. The glossary was reviewed (2026-11-05).
- **`tts.py`**: the providers and the frozen paper defaults (`PROVIDERS`,
  `STYLE_INSTRUCTION`).
  - OpenAI `gpt-4o-mini-tts-2025-12-15`/`marin`: PCM over SSE, because only the
    `speech.audio.done` event reports usage.
  - Gemini `gemini-3.8-flash-tts`/`Charon`: style in `Part.speech_metadata.style`, which only
    the `v1beta` API has, so the client asks for it (google-genai 3.0 made `v1` the default);
    raw PCM or WAV accepted, never resampled. Needs `google-genai>=2.25.0` (pinned as a
    floor in `requirements.txt`, because instructor's extra allows >=1.5.0); the CLI
    checks it. `openai` is pinned below 3: openai 3 uses httpx2 and refuses the
    `httpx.Timeout` this client and `benchmark.py`'s GPT clients pass (moving it means the
    #44 gates, like instructor).
  - The SDK clients never retry. Every request has a 90 s limit (`REQUEST_TIME_LIMIT`,
    raising `TTSTimeout`): a hard watchdog for OpenAI's streamed reply; for Gemini's
    one-piece reply, the SDK timeout (per wait, not a strict total) plus a server
    deadline. A reply with no audio raises `TTSNoAudio` (retried; fails only its clip).
    Clips record `first_audio_seconds` (and OpenAI `max_gap_seconds`).
- **`smoke_test.py`**: offline (`python "Code/Narration/smoke_test.py"`; parts 2 and 3
  need the venv). Covers the bundle (all wave-2 labs), the CLI with a fake TTS, and the
  real clients against mock OpenAI and Gemini servers.

### Provisioning (`Code/Provisioning/`, milestone "3D Model and Texture Provisioning", #103)

`PROVISIONING.md` (#104) is the spec: provide every model and texture a finished lab
references that the headset doesn't have (reuse → build → search → assemble → needs
review), routed by the asset's form, not the lab's subject, and bundle them into the lab
resources zip. JW's `asset_pipeline/` (branch `jw-expermiments`) was reviewed in the spec,
not reused. Built so far:

- **`library.py`** (#107): the asset library. A **local folder for now** (`LocalFolderStore`
  behind the `AssetStore` interface, so a server can replace it later); `--library`, else
  `$ARLEM_ASSET_LIBRARY`, else `Artifacts/Assets/Library/` (gitignored). Asset files never
  go into git. **Results therefore differ between machines**: every library has a
  `library_id`, a `revision` and a `content_hash` (download dates excluded, so two libraries
  seeded from one list match), which runs must record. `put` refuses an entry without an
  allowed license (CC0, public domain, CC-BY with author/title/source), a known size, or
  matching files (JPEG textures, GLB models; stored as `model.glb` / `texture.jpg` /
  `thumbnail.png`). Every write holds an OS lock on `library.lock` (released by the OS if
  a run dies) and is refused if `library.json` changed since that store read it (the
  store then reloads, so retry; `seed` retries once itself). Names and aliases are
  compared ignoring case. Downloads use the shared retry policy
  (`Code/Benchmark/transient_policy.py`, without importing `benchmark`); a proxy refusal,
  an unknown host or a bad certificate fails at once. On Windows and macOS certificates are
  checked by the OS's own verifier (`truststore`), which fetches roots Python's doesn't have
  (the PDB failed without it); never turned off.
- **`seed_assets.json`**: what git tracks instead of assets. The moon-lab built-ins
  (descriptions only; matched, never shipped; kept equal to `lab_metrics.KNOWN_PREFABS` /
  `KNOWN_TEXTURES` by the smoke test) and the 15 real Solar System Scope 2k maps (CC-BY
  4.0) with pinned sha256. `seed --pin` records a missing checksum only once the asset is
  accepted (saved right away); a checksum that changed at the source is always refused.
  An unpinned download is refused before downloading. One entry failing never stops a
  seed run; a built-in whose file can't be downloaded is still recorded (`partial`),
  keeping its current file if intact. The one provided shape, the thin ring (#109), is an entry with a
  `build` (shape and parameters) instead of a download: seeding builds it and rebuilds
  it only when its parameters or `shapes.VERSION` changed or its files are damaged.
- **`shapes.py`** (#109): the simple shapes. `HEADSET_PRIMITIVES` (the twelve shapes the headset builds,
  `Code/HEADSET_CONTRACT.md`: sphere, cube, plane, quad, cylinder, capsule, arrow, cone, torus,
  dome, grid, panel; no file; `routing.HEADSET_PRIMITIVES` and `reuse.SHAPES` follow it) and
  `PROVIDED` (only the thin `ring`, an orbit line the headset's thick torus can't draw: built by
  code in the model convention, one material named `tint` so the lab's color paints it,
  byte-identical, shipped as `Models/ringShape.glb`). `prefab_for(shape)` names them in a lab:
  `<shape>Primitive` (`PRIMITIVE_PREFABS`, kept equal to `bundle.PRIMITIVES` by the smoke test) or
  `ringShape`.
- **`rewrite_lab.py`** (#109): reads a dry-run manifest and writes a copy of the lab
  (`<run>/rewritten/`, `rewrite_results.json`, `preview/ui_panels.png`). `shape`-routed objects
  name their shape; objects whose asset the library has (name, alias, reuse judge, a texture on a
  headset shape) name the entry; a `ui`-routed object becomes a panel that keeps its name, scale,
  color and every non-text component (so clip changes still reach it; a headset `cube` when the
  lab's scale is already a board, else `panelPrimitive`), with `textPrefab` children
  for its text: the lab's own text moved unchanged (clip-change text moves to the child), else
  one LLM call per lab (`PanelTexts`, `llm.TrackedLLM`), else the object's name (`--no-llm` or a
  failed call). Layout is by code (wrap, line height, a child scale that undoes the panel's; the
  -Z face, the top of a panel lying flat, or the -X face of a board thin in X; a label a later clip fills is sized for that text) and is a first try for headset testing (text size
  is the contract's open point). Nothing is
  written unless the copy is a valid `Lab` with no component lost. Other routes' objects are
  left as they are by this CLI; the full run passes what it made and found (`rewrite_run(provided=...)`); a textured shape with no texture is listed in `images_pending`.
- **`audit.py`** (#106): every `prefab` / `texture` a lab references (grouped ignoring case;
  `demoPrefab` excluded; clip changes can't set either), with uses, text on the object and its
  behaviour components (both also from clip changes, by `target`), narration sentences that mention it, the hierarchical
  `purpose`, and `bare_objects` (its objects with no behaviour component). Matches `lab_metrics.analyze_assets` on all wave-2 labs.
- **`routing.py`** (#106): one LLM call per lab (`LabAssetPlan`) for the assets the library
  doesn't have: description, `must_be_right`, search keywords, **form** and **route** (chosen
  by form, never by subject; model routes `shape` / `ui` / `search` / `composite` /
  `builder:<name>`, texture routes `search` / `draw` / `generate`, plus `component` and
  `impossible` for behaviour named as an asset: those are `flagged` for a reviewer in the
  manifest's `review_items`, never provided), `same_as` merges. Checked under a `routing_scope` ContextVar (one error for all problems → one
  reask). Same client/guards/tracker as every entry point; default model Claude Haiku 5.5.
  A builder route also carries `builder_input` and `builder_options` (checked against the builder);
  a `shape` route carries `shape` (one of `shapes.SHAPES`, reasked if missing) and a `ui` route may
  carry `implied_behaviour`. A `ui` asset with implied behaviour whose objects have no component
  stays `planned` but is listed in `review_items` with `"gap": "implied_behaviour"` (#109).
  **`builders.py`**: the builder plug-in interface (`BuilderInfo` with description, needs,
  options and `build(request, out_dir) -> BuildResult`) and `registry()`, loaded lazily.
- **`molecule.py`** (#111): the `molecule` builder. PubChem (name, else formula) → its 3D
  conformer, else an idealized VSEPR geometry for one-center molecules (PubChem has no 3D for
  XeF4, PF5, SF6), else RDKit if installed → ball-and-stick GLB with `trimesh` (CPK colors, one
  material per element, multiple bonds, optional translucent lone-pair lobes on central atoms),
  unit-cube scaled and within `library.MAX_MODEL_TRIANGLES` (coarser if over, refused if still
  over), plus a matplotlib thumbnail (right-handed view, never mirrored). Deterministic;
  provenance records the CID, `builder` and `builder_version` (`--save` replaces only an entry
  an older version of the same builder made, never a newer or reviewed one).
- **`macromolecule.py`**, **`dna.py`**, **`crystal.py`** + **`structures.py`** (#114): three more
  builders, read with `gemmi`. `macromolecule`: an RCSB PDB entry (id, id + name checked against
  the entry's title and molecule names, or a full-text search that passes over fragments and
  single domains, with the next four as `alternatives`; routing must give an id and name,
  checked by `BuilderInfo.check_input` in the one reask), its biological assembly 1, drawn as a cartoon (alpha-carbon tube, helix
  cylinders, strand arrows from the helix/sheet records or estimated; nucleic acids as a phosphate
  tube with base rungs; ligands by element; chains colored apart), or a molecular surface (grid,
  distance field, marching cubes; automatic when a cartoon can't fit), or ball and stick.
  `dna`: idealized B-DNA (10.5 bp/turn, 3.4 A rise, 2 nm, grooves; helix, `ladder`,
  `single_strand`), CC0 project-made. `crystal`: a COD entry (id, name, formula, or name +
  formula; an id is checked against a formula or name given with it; never a retracted entry;
  the most common space group, no disorder, lowest R), symmetry-expanded, the cell
  drawn complete (or a 2x2x2 `block`), ball and stick with ionic radii where charges are known
  (or inferred when the common charges balance), or `space_filling` (always for metals), with
  cell edges. Bases use one recorded color key (`structures.BASE_COLORS`); nucleic-acid chains
  never take a base color. Network access goes through `structures.http_get` (the library's
  download policy, cached per process). COD is asked at its main site, then its Granada mirror
  (`crystal.COD_HOSTS`; the one that answered goes first; the CIF's URL is the `source_url`).
- **`sources.py`** + **`search_assets.py`** (#110): search for `search`-routed assets. Sources so
  far: Poly Haven (CC0; `/search`, glTF converted to GLB; a User-Agent naming the software is
  required), NASA 3D Resources (GitHub tree, `.glb`, Git LFS pointers followed), ambientCG
  (CC0 textures; the color map read out of the 2K JPG zip) and Poly Pizza (CC0 / CC-BY GLBs with
  triangle counts; `POLY_PIZZA_API_KEY` sent only to its hosts, skipped without a key; the CC-BY
  attribution line kept) and the Smithsonian (CC0 `3d_voyager` media, the smallest uncompressed
  GLB, its triangle count from the file name; `SMITHSONIAN_API_KEY` only to `api.si.edu` and
  redacted from errors; three query forms, the 3D filter inside the query first). Literal-match
  sources try phrases, then single meaningful words. Models over the triangle budget but under
  10x are kept and marked; the best match over budget is simplified (`normalize.py`) and looked at
  again by one vision call (`SimplifiedCheck`, source picture vs `simplified.png`), which can refuse it;
  without pymeshlab it stays `needs_simplifying` and a rerun picks it from the saved ranking;
  `--max-triangles` overrides the budget for a run. Per asset: up to 30 hits, dropped by
  license / format / budget (counted), a text pass, then one vision call (`CandidateRanking`; images
  through `llm.TrackedLLM`) ranks the thumbnails; the best that fits is fetched, unit-cube scaled and
  budget-checked, else `no_match`. `search_results.json` keeps the ranked top 10 and who chose
  (`auto` / `reviewer`); `--choose NAME=RANK` re-picks with no new search; `--save` stores it.
  **`build_assets.py`**: builds a dry-run manifest's builder-routed assets into `<run>/built/`
  and `build_results.json`; `--save` stores them in the library with the lab's names as aliases.
  It also holds what the stepping-stone CLIs share: `targets()`, `save()` (an entry is replaced
  only when an older builder version made it, or, for a composite, a different plan) and
  `swap_in()` (a finished folder replaces the earlier one, which comes back on failure).
- **`composite.py`** + **`build_composites.py`** (#112): the assemble step, for models no
  library, builder or search source has. One LLM call per asset returns a `CompositePlan`: up to
  20 parts (sphere, ellipsoid, box, cylinder, capsule, cone, torus, `revolve` of a profile,
  `extrude` of an outline, `sweep` of a tube along a path), each with a bounding-box size, color
  and opacity, placed by a relation to another part or as a connector (`bond_between`); parts in
  a `blend_group` melt into one organic surface (numpy distance fields, smooth union, marching
  cubes, then split by nearest member so each part keeps its color and node); `cuts` subtract
  shapes (cutaways, cross-sections; `manifold3d`). Flat strict schema, one validator, one reask.
  Code builds the GLB (one named node and material per part, unit cube, triangle budget by
  detail level, byte-identical for the same plan) and front / side / top / 3/4 pictures. A vision
  call (`CompositeReview`: a verdict per must-be-right fact) reviews them; one repair call
  follows a failed review or an unbuildable plan. Status `built` / `needs_review` / `failed`.
  Defaults: Claude Sonnet 5.5 plans and repairs, Claude Haiku 5.5 reviews, each its own
  `TrackedLLM`. `composite/<asset>/plan.json` is editable (`--rebuild`, no plan call); a redo or
  rebuild that fails keeps the earlier result. `--save` uses `method="composite"`,
  `builder_version` and the plan hash as `record_id`; a `needs_review` model is saved only when
  `--only` names it and an earlier run built it (marked reviewed). Project-made models are stored as CC0-1.0 (an assumption
  the owner still has to confirm).
- **`normalize.py`** (#113): one step for every model the headset gets: simplify if over the
  triangle budget (pymeshlab quadric edge collapse, keeping texture coordinates, vertex/face colors
  and shared meshes; up to three passes from the original, never over), textures within 2048 px
  (opaque ones as JPEG), unit cube, GLB checked with `bundle.inspect_glb`, a picture; each step a
  provenance `modifications` line. pymeshlab is in `requirements.txt` (Linux also needs
  `libopengl0` and `libglu1-mesa`); without it, models over budget are reported, never shipped.
- **`render.py`**: the shared matplotlib renderer (painter's order, right-handed views, never
  mirrored): `draw()` with the named views `front` / `side` / `top` / `three_quarter` (per-face
  colors from a texture, vertex or face colors, or the material), and the molecule builder's
  `draw_thumbnail()` / `main_axes()`.
- **`reuse.py`** (#108): the reuse judge, run before routing on assets with no name or alias
  hit. One LLM call per lab (`ReusePlan`) over a shortlist of reusable entries (whole library
  up to 200, else per-asset word matches): `reuse` an entry of the same kind (a model may add
  a library `texture_id`), `textured_shape` (a headset shape plus a library texture, e.g. a
  planet), or `none`. Checked under `reuse_scope` with routing's `match_listed`; strict tool
  schema, lenient validation. Single-entry reuses of non-built-in entries are proposed as aliases; `--save-aliases`
  writes them (opt-in: a wrong alias applies to every later lab).
- **`llm.py`**: `TrackedLLM`, a tracked client for one model (`create_instructor_client` +
  `benchmark.guarded_create`). A dry run shares one between the reuse judge and routing; search
  makes its own for the vision ranker, and a composite run makes two (plan and repair; review),
  so its cost is the sum of both. Per-step records (calls, tokens, cost, retries, served models)
  plus a whole-client tracker summary.
- **`provision_lab.py`** (#106, #108, #113): the CLI. `--dry-run` plans; without it the **full run**
  follows the plan with each step on the same run folder, as its own CLI would (build, search,
  assemble `--from-search`; their stdout under a heading each), then **`package.py`**: per asset
  what it became, from the steps' results files (`library`/`shape`/`ui`/`built`/`found`/`assembled`
  done; `needs_review` a composite shipped unreviewed; `failed`/`not_run`/`needs_simplifying` retry;
  `no_match`/`unsupported` (texture draw/generate)/`flagged`/`unplanned` placeholders), the lab
  rewritten by `rewrite_lab.rewrite_run` with the provided files (shipped under the lab's own
  names), 0-1 colors converted, `<Name>Lab/` with `Models/`, `Textures/` (moon maps included),
  `CREDITS.txt` and the JSON, zipped and validated (only placeholders may be missing). The
  manifest's `run` part holds run status (`complete` / `needs_review` / `incomplete` / `invalid` /
  `failed`; the plan's `status` stays `planned`), settings, step exit codes, the bundle record,
  cost per step and `runs`. `--resume` reruns with the saved settings (each step skips what it
  decided: `build_assets` keeps same-input same-version builds); `--bundle FOLDER` adds to an
  existing bundle (narration's; its JSON, kept in `<run>/bundle_source/`, is what is rewritten);
  `--save` stores results in the library. With no library at the
  default location it falls back to the seed list's built-ins; a broken library, or a
  `--library` / `$ARLEM_ASSET_LIBRARY` path with none, is an error. Assets are keyed by kind and name (a model and a
  texture can share a name). No call and no key when the library has everything. Writes
  `provisioning_manifest.json` (library identity, routing record with cost, served models,
  transient retries and reask restarts, per-asset status and plan; anything merged into a
  flagged asset is flagged too).
- **`smoke_test.py`**: offline (mock download server, throwaway library, fake LLM, the full run end to end, the
  real client against a mock Anthropic server, the molecule builder against a mock
  PubChem, the structure builders against a mock PDB and COD, search against mock Poly Haven / GitHub / NASA servers with a fake vision
  ranker, the composite builder with a fake plan and review LLM plus the real client
  against a mock Anthropic server, and the shapes, their seeding and the lab rewrite with a fake
  text writer, on every wave-2 lab, and normalizing (simplify with textures, colors and instancing;
  search's simplify step and its vision check); never the real library).



Everything downstream of a run. Reads `Metrics/` + `Outputs/`; never calls an LLM.

**`benchmark_dataframe.py`** — the shared loader. `load_runs()` flattens every
`*_metrics.json` into one tidy DataFrame (one row per run) and re-reads each paired
`Outputs/*_output.json` for novel-asset counts. It reaches back into
`Code/Benchmark/` for `benchmark_config.MODELS` and `lab_metrics.analyze_assets`
via a `sys.path` insert. Code/Analysis never imports the other way round; the other
packages that import from `Code/Benchmark/` are Narration (`benchmark`'s retry policy and
error helpers), Hierarchical (client factory, `guarded_create`) and Provisioning
(`transient_policy.py` for downloads; the client factory and `guarded_create`, through
`llm.TrackedLLM`, for the reuse judge and describe and route).

**`reprice_runs.py`** — re-costs a run CSV against current `tracking/pricing.py`
rates, written as a `_repriced` sibling so originals stay put.
**`quarantine_infra_failures.py`** — moves infra-caused failures out of the
live run set.

**`reports/`** — `build_statistics_report.py` (structural + cost/token/time
aggregates) and `build_summary_report.py` (which models/levels generated at all).
Both emit `.ipynb` + `.html` (+ `.csv`) into `Artifacts/Data/Benchmark/Reports/`.
See `STATISTICS_REPORT.md` / `SUMMARY_REPORT.md` alongside them.

**`figures/`** — publication assets, written to `Artifacts/Paper/`:
- `figure_style.py` — shared design tokens, `set_style()` rcParams, and the two
  custom marks (`rounded_bar`, `draw_provider_brackets`). Change the palette or
  `MODEL_ORDER` here and every figure moves together
- `cost_figures.py` — `wave2_tokens_cost_{mean,total}`: stacked tokens-over-cost panels
- `timing_figures.py` — the four `wave2_time_*` / `wave2_latency_*` figures, plus
  `generation_time_tables.tex`
- `structure_figures.py` — `wave2_json_lab_size`, `wave2_authoring_burden`,
  `wave2_arlem_validity`, `wave2_specificity_elasticity`, `wave2_arlem_floor`
  (what the generated labs contain), plus `structure_tables.tex`
- `cost_by_model_figures.py` — `cost_tokens_by_model{,_L1}`: per-model means over
  the L3/L4 base slice and the L1 slice

All four figure scripts take `--runs-csv` / `--suffix` so a repriced table can be
rendered as `_repriced` siblings without disturbing the originals.

### Data Processing Transformations (`Code/Data Processing/`)

The conversion scripts apply these transformations to raw lab JSON:
1. `ActivityModules`: `string[]` → `object[]` with `moduleType` discriminator
2. Unity structs (position, eulerAngles, scale, color) → compact arrays
3. TextMeshPro parsed into typed component objects
4. `componentsToAdd` strings → typed objects with `componentType`
5. Nav buttons (`brb*` prefixed objects) stripped entirely
6. `objectChanges` → sparse delta (only changed fields)

### LLM Integration

Uses the `instructor` library to enforce Pydantic schemas on LLM responses:
```python
import instructor
client = instructor.from_provider("anthropic/claude-opus-4-6")
result = client.create(
    response_model=Lab,
    messages=[...],
    max_tokens=8192,  # required for Anthropic
)
```

Use `instructor.from_provider("provider/model-id")` — this is the unified API. Anthropic always requires `max_tokens`. For Anthropic runs the benchmark sends `tool_choice={"type": "auto", "disable_parallel_tool_use": True}` plus a system line asking for exactly one call to the response model's tool (`provider_create_kwargs`). `disable_parallel_tool_use` is the #44 guard: a parallel tool call always fails parsing under instructor (Haiku 4.5 retry-death). The choice is `auto`, not forced, because Claude Sonnet 5.5, Opus 5.5 and Fable 5.1 return 400 for a forced `tool_choice` (issue #70; Claude Haiku 5.5 accepts it, but forcing skips its thinking); a plain-text reply is reasked by instructor and costs one attempt. instructor only sets `tool_choice` when the caller hasn't, so ours always wins. Wave 2 ran with the forced choice on instructor 1.15.4; metrics records carry `tool_choice`, and Anthropic runs since #70 are never pooled with wave 2.

**Reasoning effort and reasks (issue #72).** Every current-roster model pins reasoning effort to `medium` (`ModelConfig.reasoning_effort`, recorded as `reasoning_effort`; wave-2 models keep the provider default, `None`): Anthropic `output_config.effort`, Gemini `thinking_config.thinking_level`, OpenAI `reasoning.effort`. GPT-6 (`responses_api=True`) runs on the **Responses API** (`decode_mode` `responses_tools`), because since GPT-5.4 Chat Completions rejects function tools whenever reasoning is on. Reasks keep the model's reasoning on every provider: instructor resends Claude's thinking blocks (with signatures) and Gemini's content (with thought signatures), and `benchmark._patch_openai_responses()` makes the OpenAI Responses reask do the same, stateless (`store=False`, `include=["reasoning.encrypted_content"]`): previous output items (encrypted reasoning + function call) plus a `function_call_output` carrying the validation error. The same patch drops instructor's strict `text.format` (redundant with the forced tool). It is applied lazily by `create_instructor_client` like the Gemini patch, so the same new-entry-point rule applies.

**Gemini limitation (resolved for all specs)**: Gemini's function-calling schema validator rejects discriminated unions (`oneOf` + `discriminator`) and `const` tags. This is now resolved on the models themselves for **every** spec — `json_lab.py`, `arlem_full.py`, and `arlem_simplified.py` all inherit `ConstToEnumSchemaMixin` (`const`→`enum`, shared from `Code/Schemas/_schema_helpers.py`) and carry no field-level discriminated unions, so one provider-agnostic schema per spec runs on every provider via the free-decode `GENAI_TOOLS` path. All Gemini twins (`json_lab_gemini.py`, `arlem_full_gemini.py`, `arlem_simplified_gemini.py`) were retired (issues #26, #29), along with the constrained `GENAI_STRUCTURED_OUTPUTS` path and its response-schema-token estimation. `decode_mode_for()` in `benchmark.py` is the single source of truth for the per-run decode mode (recorded as `decode_mode` in metrics). Shared schema helpers (`ConstToEnumSchemaMixin`, `clamp_number`, `_coerce_number_list`) live in `_schema_helpers.py`.

**Gemini retryability caveat (issue #44)**: the schema story above is resolved, but Gemini *retry* fairness is not intrinsic — it depends on the instructor pin (`requirements.txt`: 1.17.0 since issue #70; wave 2 ran on 1.15.4) plus a monkeypatch. `benchmark.py::_patch_genai_parallel_call_retry()` (applied lazily inside `create_instructor_client`, guarded by `try/except ImportError` so it degrades on other instructor versions) re-raises instructor's `parse_genai_tools` `AssertionError` as a retryable `ResponseParsingError`, restoring retryability for the *text + single-functionCall* response shape only. True ≥2-functionCall responses still hard-fail on reask (upstream bug). Since 1.15.4 instructor no longer blind-retries transient API errors or `max_tokens` truncation; the benchmark restores a bounded, transient-only retry around `create()` (`_transient_retryer`, 429/5xx/529/connection, issue #54; its attempts, statuses and back-off live in `transient_policy.py`, shared with narration and provisioning) counted separately in `transient_retries` (the only transport retry: `create_instructor_client` builds the OpenAI and Anthropic SDK clients with `max_retries=0`), while truncation stays a hard fail (review F9). Its predicate (`_is_transient_api_error`) walks the exception's cause chain, because instructor 1.17 raises API errors wrapped in `InstructorRetryException`; each re-send is a separate tracked call with a fresh parse-retry budget (a 5xx on a reask restarts the call; hierarchical steps count those re-sends as `reask_restarts`, the field to filter on when comparing self-correction across providers). Any new entry point must build its client through `create_instructor_client` (which applies the patch) *and* the Anthropic `tool_choice` guard (`provider_create_kwargs`), or it reintroduces the Gemini/Anthropic retry-death — the standalone `generate_lab.py` entry point was removed for exactly this reason rather than re-guarded (issue #55). Moving the pin means re-clearing the #44 gates: `Code/Benchmark/probes/probe_tool_schemas.py` (offline; diffs the tool schemas every provider receives between two pins) and `probe_retry_gates.py` (live; a deliberately rejected attempt 1 must be reasked successfully on each model). Both generation CLIs (`benchmark.py` and `generate_hierarchical.py`), and both probes, call `benchmark.require_environment()` before any run: it exits with a fix-it message if a requested model's provider SDK is missing and warns if instructor isn't the `requirements.txt` pin (both usually mean the project venv isn't active).

## Code Patterns

- **Polymorphic models**: Give each member a single-value `Literal` tag and combine them in a *plain* `Union` (no `Field(discriminator=...)`, which Gemini rejects). Inherit `ConstToEnumSchemaMixin` so the tag emits as `enum`, not `const`. New component types define both the `type` and `componentType` literals and join the `Component` union.
- **Sparse deltas**: `ObjectChange` only serializes fields with non-None values — use `model_dump(exclude_none=True)` when serializing.
- **Vec3 / Color4**: These are `Annotated` list types (not custom classes) — `list[float]` with length constraints.
