"""
Narrate a finished lab (#93): one WAV per narrated clip, written to a working
folder and bundled into the lab resources zip (bundle.py, #92).

    python "Code/Narration/narrate_lab.py" <lab_output.json> --provider {openai,gemini}
        [--voice NAME] [--spoken-form {none,rules,llm}] [--glossary FILE] [--topic NAME]
        [--bundle-name NAME] [--run-group NAME] [--overwrite] [--dry-run] [--text-only]
    python "Code/Narration/narrate_lab.py" --resume <run folder> [--overwrite]

Spec: NARRATION.md. In short:
- The input is a complete json_lab ``Lab`` (one-shot or hierarchical output). It is
  never modified; renames and drops apply to the bundled copy only.
- Each clip with narration becomes ``Audios/<audioClip>.wav``. A missing name is
  generated from the clip's ``clipName`` (prefixed ``m{module:02d}_`` only when that
  clipName repeats in the lab or is another clip's audio name), unsafe names are
  sanitized, clashing ones suffixed, and a name on a clip with no narration is
  dropped. Every change is recorded.
- One request per clip, one voice and one style for the lab (the frozen defaults in
  tts.py). A clip longer than the provider's limit fails; it is never split.
- The manifest is rewritten after every clip. ``--resume`` reruns only clips whose
  audio is missing or whose inputs changed (source hash); ``--overwrite`` redoes all.
- The zip is built and validated only when every narrated clip has audio.

Output: Artifacts/Data/Narration/[<run group>/]<input stem>_<provider>_<mode>_<timestamp>/
(mode: none, rules, or llm-<model>)
Exit codes: 0 complete and valid; 1 incomplete or invalid (resume it); 2 bad input or
environment.
"""

from __future__ import annotations

import argparse
import copy
import hashlib
import importlib.metadata
import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
PROJECT_ROOT = HERE.parent.parent
for _p in (HERE, PROJECT_ROOT, PROJECT_ROOT / "Code" / "Schemas", PROJECT_ROOT / "Code" / "Benchmark"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import bundle  # noqa: E402
import spoken_form  # noqa: E402
import spoken_rules  # noqa: E402
import tts  # noqa: E402

NARRATION_ROOT = PROJECT_ROOT / "Artifacts" / "Data" / "Narration"
MANIFEST = "narration_manifest.json"
MANIFEST_SCHEMA = "narration_manifest/1"
AUDIO_FORMAT = {"format": "wav", "sample_rate": bundle.WAV_SAMPLE_RATE,
                "sample_width_bits": 8 * bundle.WAV_SAMPLE_WIDTH, "channels": bundle.WAV_CHANNELS}
SPOKEN_FORM_MODES = spoken_form.MODES
# The default spoken form (#94 measurement): deterministic, free, and the same text on
# every run. --spoken-form llm is the opt-in for topics the glossary does not cover.
DEFAULT_SPOKEN_FORM = "rules"
FATAL_STATUS = {401, 402, 403, 404}  # key, billing, permission, unknown model: every clip would fail
MAX_SERVER_WAIT = 60.0      # seconds: the longest wait a provider's "retry after" is honored for
RATE_LIMITED_IN_A_ROW = 3   # clips that fail on rate limits alone, in a row, before the run stops
SHORT_TEXT, LONG_TEXT = 20, 1500  # characters; per-clip warnings only

_AUDIO_EXT = re.compile(r"\.(wav|mp3|ogg|m4a|aac|flac|opus)$", re.IGNORECASE)
_UNSAFE = re.compile(r"[^A-Za-z0-9_-]+")


class InputError(Exception):
    """Bad input or environment: exit 2 with the message."""


# ── Planning: which clips get audio, under which names ───────────────


@dataclass
class ClipPlan:
    module: int                 # 1-based
    clip: int                   # 1-based within the module
    clip_name: str
    original_name: str | None   # audioClip as written in the input
    name: str | None            # audio file stem in the bundle (None: no audio)
    name_change: str | None     # None | generated | sanitized | deduplicated | dropped
    display_text: str | None    # Clip.narration as written
    action: str                 # narrate | shared | dropped | silent


def _safe(text: str) -> str:
    """A file-safe version of a name: no audio extension, no spaces, and only
    letters, digits, '_' and '-'."""
    return _UNSAFE.sub("_", _AUDIO_EXT.sub("", text.strip())).strip("_")


def plan_clips(lab: dict) -> list[ClipPlan]:
    """Decide every clip's audio name, in module then clip order (NARRATION.md,
    "Clip handling"). The first clip to use a name keeps it."""
    plans: list[ClipPlan] = []
    # Names are compared ignoring case: on Windows and macOS "Intro.wav" and
    # "intro.wav" are one file. Keyed by casefold -> (the name as first used, narration).
    taken: dict[str, tuple[str, str]] = {}
    clip_name_counts = Counter(
        _safe(str(clip.get("clipName") or f"clip{c}")).casefold()
        for module in lab["modules"] for c, clip in enumerate(module["clips"], 1))
    explicit_names = {
        _safe(clip["audioClip"]).casefold() for module in lab["modules"] for clip in module["clips"]
        if isinstance(clip.get("audioClip"), str) and clip["audioClip"].strip()}

    def unique(base: str) -> str:
        n = 2
        while f"{base}_{n}".casefold() in taken:
            n += 1
        return f"{base}_{n}"

    for m, module in enumerate(lab["modules"], 1):
        for c, clip in enumerate(module["clips"], 1):
            clip_name = str(clip.get("clipName") or f"clip{c}")
            raw = clip.get("audioClip")
            raw = raw if isinstance(raw, str) and raw != "" else None
            text = clip.get("narration")
            has_text = isinstance(text, str) and text.strip() != ""

            if not has_text:
                plans.append(ClipPlan(m, c, clip_name, raw, None,
                                      "dropped" if raw else None,
                                      text if isinstance(text, str) else None,
                                      "dropped" if raw else "silent"))
                continue

            change = None
            name = _safe(raw) if raw else ""
            if raw and name != raw:
                change = "sanitized"
            if not name:
                # The clipName alone when it names one clip in the lab and isn't another
                # clip's audio name; otherwise prefixed with the module.
                base = _safe(clip_name) or f"clip{c}"
                plain = (clip_name_counts[base.casefold()] == 1
                         and base.casefold() not in explicit_names)
                name = base if plain else f"m{m:02d}_{base}"
                change = "generated"
            action = "narrate"
            if name.casefold() in taken:
                first_name, first_text = taken[name.casefold()]
                if first_text == text:
                    action = "shared"          # same words, same file, under its exact name
                    if name != first_name:
                        name, change = first_name, "deduplicated"
                else:
                    name, change = unique(name), "deduplicated"
            if action == "narrate":
                taken[name.casefold()] = (name, text)
            plans.append(ClipPlan(m, c, clip_name, raw, name, change, text, action))
    return plans


def bundled_lab(lab: dict, plans: list[ClipPlan]) -> dict:
    """The lab as it goes into the zip: renamed audioClips set, dropped ones removed,
    and colors written 0-1 converted to the 0-255 the headset contract asks for."""
    out = copy.deepcopy(lab)
    bundle.normalize_colors(out)
    for p in plans:
        clip = out["modules"][p.module - 1]["clips"][p.clip - 1]
        if p.name_change == "dropped":
            clip.pop("audioClip", None)
        elif p.name is not None and p.name != p.original_name:
            clip["audioClip"] = p.name
    return out


# The spoken-form pass (spoken_form.py) decides each clip's spoken text up front.


def source_hash(text: str, provider: str, model: str, voice: str, style: str) -> str:
    payload = {"text": text, "provider": provider, "model": model, "voice": voice,
               "style": style, **AUDIO_FORMAT}
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


# ── Input, environment, provenance ────────────────────────────────────


def load_lab(path: Path) -> dict:
    try:
        lab = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise InputError(f"cannot read {path}: {exc}")
    if not isinstance(lab, dict) or "modules" not in lab:
        raise InputError(
            f"{path.name} is not a full json_lab Lab (no 'modules'). L1 outlines, "
            "module-only outputs and ARLEM specs aren't supported."
        )
    from json_lab import Lab
    try:
        Lab.model_validate(lab)
    except Exception as exc:  # pydantic.ValidationError
        raise InputError(f"{path.name} is not a valid json_lab Lab: "
                         + " ".join(str(exc).splitlines()[:3]))
    return lab


def paired_metrics(path: Path) -> dict | None:
    """The benchmark/hierarchical metrics record for an ``*_output.json``, if any:
    beside it, or in the sibling Metrics/ folder."""
    if not path.name.endswith("_output.json"):
        return None
    name = path.name[: -len("_output.json")] + "_metrics.json"
    for cand in (path.with_name(name), path.parent.parent / "Metrics" / name):
        if cand.is_file():
            try:
                return {"_path": cand, **json.loads(cand.read_text(encoding="utf-8"))}
            except (OSError, ValueError):
                return None
    return None


def check_environment(spec: tts.ProviderSpec) -> str:
    """The API key, after checking the SDK and key exist (InputError otherwise)."""
    try:
        found = importlib.util.find_spec(spec.sdk_module) is not None
    except ModuleNotFoundError:
        found = False
    problem = tts.sdk_problem(spec) if found else (
        f"Python package '{spec.sdk_package}' is not installed ({spec.name} needs it). "
        "Activate the project venv and run: pip install -r requirements.txt")
    if problem:
        raise InputError(problem)
    for var in spec.api_key_env:
        if os.environ.get(var):
            return os.environ[var]
    raise InputError(f"no API key for {spec.name}: set {' or '.join(spec.api_key_env)} in .env")


_LLM_KEY_ENV = {"openai": ("OPENAI_API_KEY",), "anthropic": ("ANTHROPIC_API_KEY",),
                "google": ("GEMINI_API_KEY", "GOOGLE_API_KEY")}


def check_spoken_form_environment(model_key: str) -> None:
    """The spoken-form model's SDK (via the benchmark's check) and API key."""
    from benchmark import check_environment as benchmark_check
    from benchmark_config import MODELS as REGISTRY
    mc = REGISTRY[model_key]
    errors, _ = benchmark_check([mc])
    if errors:
        raise InputError("; ".join(errors) + " (needed for --spoken-form llm). "
                         "Activate the project venv and run: pip install -r requirements.txt")
    names = _LLM_KEY_ENV.get(mc.provider.value, ())
    if names and not any(os.environ.get(v) for v in names):
        raise InputError(f"no API key for the spoken-form model {model_key}: "
                         f"set {' or '.join(names)} in .env")


def _rel(path: Path) -> str:
    try:
        return path.resolve().relative_to(PROJECT_ROOT).as_posix()
    except ValueError:
        return str(path.resolve())


def _abs(path: str | Path) -> Path:
    """A path as given on the command line, or relative to the project (from a manifest)."""
    p = Path(path)
    return p if p.is_absolute() or p.exists() else PROJECT_ROOT / p


def provenance() -> dict:
    def git(*args):
        try:
            return subprocess.run(["git", "-C", str(PROJECT_ROOT), *args], capture_output=True,
                                  text=True, timeout=10).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            return None
    packages = {}
    for pkg in ("openai", "google-genai"):
        try:
            packages[pkg] = importlib.metadata.version(pkg)
        except importlib.metadata.PackageNotFoundError:
            packages[pkg] = None
    # Changes to tracked files only: local untracked files don't change what ran.
    status = git("status", "--porcelain", "--untracked-files=no")
    return {"git_commit": git("rev-parse", "HEAD") or None,
            "git_dirty": bool(status) if status is not None else None,
            "packages": packages, "python": sys.version.split()[0]}


def write_json_atomic(path: Path, data) -> None:
    fd, tmp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
            f.write("\n")
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# ── The run ───────────────────────────────────────────────────────────


@dataclass
class Settings:
    input_path: Path
    provider: str
    voice: str
    style: str
    spoken_form: str
    topic: str | None
    bundle_name: str | None
    spoken_form_model: str | None = None   # registry key, for --spoken-form llm
    glossary: list[str] | None = None      # extra glossary files, for --spoken-form rules


def _bundle_names(lab: dict, settings: Settings) -> bundle.BundleNames:
    try:
        return bundle.bundle_names(lab.get("labId", ""), settings.bundle_name)
    except ValueError as exc:
        raise InputError(f"{exc} (--bundle-name NAME)") from exc


def _served_ok(served: str | None, model: str) -> bool:
    return served is None or served == model or served.startswith(model + "-")


_STATUS_REASONS = {
    400: "the provider rejected the request as invalid",
    401: "the API key was rejected",
    402: "billing: prepaid credits are used up or payment is required",
    403: "permission denied for this key or model",
    404: "the model or endpoint was not found",
    408: "the provider timed out waiting for the request",
    429: "rate limit or quota reached: too many requests for now",
    500: "the provider had an internal error",
    502: "a gateway between us and the provider failed",
    503: "the provider was temporarily unavailable",
    504: "the provider took too long to answer",
    529: "the provider was overloaded",
}
_NAME_REASONS = (
    ("Timeout", "the request timed out"),
    ("RemoteProtocol", "the provider closed the connection mid-response"),
    ("Connect", "could not connect to the provider"),
)


def rate_limit_info(exc: BaseException) -> dict | None:
    """What a 429 says, if the error is one: ``kind`` is ``daily_quota`` (a per-day
    quota is used up), ``billing`` (no credit or quota left on the account) or
    ``rate_limit`` (too many requests for now); also the quota ids, the quota's limit
    and the wait the provider asks for, in seconds. Reads Gemini's error body
    (google.rpc QuotaFailure and RetryInfo) and OpenAI's body and retry-after header."""
    from benchmark import exception_chain, status_of
    for e in exception_chain(exc):
        if status_of(e) != 429:
            continue
        info = {"kind": "rate_limit", "quotas": [], "limit": None, "retry_after": None}
        body = getattr(e, "details", None) or getattr(e, "body", None)
        err = body.get("error", body) if isinstance(body, dict) else {}
        err = err if isinstance(err, dict) else {}
        for d in err.get("details") or []:
            if not isinstance(d, dict):
                continue
            kind = str(d.get("@type", ""))
            if kind.endswith("QuotaFailure"):
                for v in d.get("violations") or []:
                    if isinstance(v, dict) and v.get("quotaId"):
                        info["quotas"].append(str(v["quotaId"]))
                        info["limit"] = info["limit"] or v.get("quotaValue")
            elif kind.endswith("RetryInfo"):
                m = re.fullmatch(r"\s*(\d+(?:\.\d+)?)s\s*", str(d.get("retryDelay", "")))
                if m:
                    info["retry_after"] = float(m.group(1))
        if "insufficient_quota" in (str(err.get("code")), str(err.get("type"))):
            info["kind"] = "billing"
        elif any("PerDay" in q for q in info["quotas"]):
            info["kind"] = "daily_quota"
        headers = getattr(getattr(e, "response", None), "headers", None) or {}
        for name, scale in (("retry-after-ms", 0.001), ("retry-after", 1.0)):
            try:
                if info["retry_after"] is None and headers.get(name) is not None:
                    info["retry_after"] = float(headers.get(name)) * scale
            except (TypeError, ValueError):
                pass
        return info
    return None


def describe_error(exc: BaseException) -> dict:
    """An error as recorded in the manifest: HTTP status (if any), exception type, a
    short human-readable reason, and the message, trimmed."""
    from benchmark import exception_chain, status_of
    chain = list(exception_chain(exc))
    status = next((s for e in chain if (s := status_of(e)) is not None), None)
    if isinstance(exc, tts.TTSFormatError):
        reason = "the provider's audio was not in the format we asked for"
    elif isinstance(exc, tts.TTSNoAudio):
        reason = "the provider returned no audio for this clip"
    elif isinstance(exc, tts.TTSTimeout):
        reason = "no complete reply within the per-request time limit, so it was abandoned"
    elif (rl := rate_limit_info(exc)) and rl["kind"] != "rate_limit":
        quota = f" ({', '.join(rl['quotas'])}" + (f", limit {rl['limit']}" if rl["limit"] else "") + ")"
        reason = ("the daily request quota for this model is used up" + quota
                  + "; resume after it resets") if rl["kind"] == "daily_quota" else (
                  "billing: the account has no quota or credit left; check the plan and billing")
    elif status in _STATUS_REASONS:
        reason = _STATUS_REASONS[status]
        if rl and rl["retry_after"] is not None:
            reason += f"; the provider asked to wait {rl['retry_after']:g} s"
    else:
        reason = next((r for e in chain for key, r in _NAME_REASONS if key in type(e).__name__),
                      "unexpected error")
    if status is not None:
        reason += f" (HTTP {status})"
    return {"status": status, "type": type(exc).__name__, "reason": reason,
            "detail": " ".join(str(exc).split())[:300]}


def server_wait(exc: BaseException | None) -> float | None:
    """The wait a rate-limited provider asked for, capped at ``MAX_SERVER_WAIT``."""
    rl = rate_limit_info(exc) if exc is not None else None
    if rl and rl["retry_after"] is not None:
        return min(max(rl["retry_after"], 0.0), MAX_SERVER_WAIT)
    return None


def _retryer():
    """``benchmark._transient_retryer()``'s policy (same attempts and back-off), also
    retrying a request abandoned at the time limit (``tts.TTSTimeout``) and a reply
    with no audio (``tts.TTSNoAudio``). A rate limit waits as long as the provider
    asks (capped); a used-up daily quota or balance is not retried (see ``_is_fatal``)."""
    import benchmark
    import tenacity
    backoff = (benchmark._TRANSIENT_WAIT if benchmark._TRANSIENT_WAIT is not None
               else benchmark.transient_policy.default_wait())

    def wait(state):
        asked = server_wait(state.outcome.exception() if state.outcome else None)
        return asked if asked is not None else backoff(state)
    return tenacity.Retrying(
        retry=tenacity.retry_if_exception(
            lambda e: not _is_fatal(e) and (isinstance(e, (tts.TTSTimeout, tts.TTSNoAudio))
                                            or benchmark._is_transient_api_error(e))),
        stop=tenacity.stop_after_attempt(benchmark._TRANSIENT_ATTEMPTS),
        wait=wait,
        reraise=True,
    )


def _is_fatal(exc: BaseException) -> bool:
    """Every other clip would fail the same way: stop the run."""
    from benchmark import exception_chain, status_of
    rl = rate_limit_info(exc)
    return (isinstance(exc, tts.TTSFormatError)
            or any(status_of(e) in FATAL_STATUS for e in exception_chain(exc))
            or bool(rl and rl["kind"] in ("daily_quota", "billing")))


# One record per request sent, in every run (manifest "calls"): what each attempt
# cost, including the ones that failed or were thrown away.
CALL_KEYS = ("run", "step", "clip", "attempt", "kind", "status", "error_type", "error_reason",
             "error", "input_tokens", "output_tokens", "cost_usd", "seconds", "served_model",
             "request_id", "started_at")


def _call(**fields) -> dict:
    return {k: fields.get(k) for k in CALL_KEYS}


def _legacy_calls(old: dict) -> list[dict]:
    """Calls rebuilt from a manifest written before the call log existed: one per
    clip that had audio, plus the spoken-form total. Failed attempts weren't kept."""
    note = "rebuilt from a manifest without a call log; failed attempts unknown"
    out = [_call(run=0, step="tts", clip=c["audio_name"], attempt=1, kind="first",
                 status="ok", error=note, input_tokens=c.get("input_tokens"),
                 output_tokens=c.get("output_tokens"), cost_usd=c.get("cost_usd"),
                 seconds=c.get("wall_seconds"), served_model=c.get("served_model"),
                 request_id=c.get("request_id"), started_at=c.get("generated_at"))
           for c in old.get("clips", []) if c.get("status") in ("generated", "skipped")]
    sf = old.get("spoken_form") or {}
    if sf.get("cost_usd_all_runs") or sf.get("calls"):
        out.append(_call(run=0, step="spoken_form", attempt=1, kind="first",
                         status="error" if sf.get("error") else "ok", error=note,
                         input_tokens=sf.get("input_tokens"), output_tokens=sf.get("output_tokens"),
                         cost_usd=sf.get("cost_usd_all_runs", sf.get("cost_usd"))))
    return out


def _clip_warnings(text: str) -> list[str]:
    if len(text) < SHORT_TEXT:
        return [f"very short narration ({len(text)} characters)"]
    if len(text) > LONG_TEXT:
        return [f"very long narration ({len(text)} characters)"]
    return []


def run(settings: Settings, run_dir: Path, *, overwrite: bool = False, provider=None,
        api_key: str | None = None, spoken_call=None, log=print, text_only: bool = False) -> int:
    """Narrate ``settings.input_path`` into ``run_dir``. ``provider`` (anything with
    ``synthesize(text) -> tts.Synthesis``) and ``spoken_call`` (see
    ``spoken_form.run_pass``) replace the real clients in tests. ``text_only`` runs
    the spoken-form pass and records each clip's spoken text, with no audio and no
    zip; a later run of the same folder narrates it, reusing the spoken forms."""
    from tracking.metrics import TokenUsage
    from tracking.pricing import PricingCalculator

    spec = tts.PROVIDERS[settings.provider]
    lab = load_lab(settings.input_path)
    plans = plan_clips(lab)
    names = _bundle_names(lab, settings)
    metrics = paired_metrics(settings.input_path) or {}
    topic = settings.topic or metrics.get("lab_name")

    run_dir.mkdir(parents=True, exist_ok=True)
    folder = bundle.create_layout(run_dir, names)
    audio_dir = folder / bundle.AUDIO_DIR
    manifest_path = run_dir / MANIFEST
    previous = {}
    old = None
    if manifest_path.is_file():
        old = json.loads(manifest_path.read_text(encoding="utf-8"))
        previous = {c["audio_name"]: c for c in old.get("clips", [])
                    if c.get("audio_name") and c.get("status") in ("generated", "skipped")}

    write_json_atomic(folder / names.json_file, bundled_lab(lab, plans))
    calls: list[dict] = (old.get("calls") if "calls" in old else _legacy_calls(old)) if old else []

    if provider is None and not text_only:
        provider = tts.make_provider(settings.provider, settings.voice, settings.style,
                                     api_key=api_key)
    pricing = PricingCalculator(model=spec.model)

    def tts_cost(input_tokens, output_tokens):
        if input_tokens is None or output_tokens is None:
            return None
        return pricing.calculate_cost(TokenUsage(
            prompt_tokens=input_tokens, completion_tokens=output_tokens,
            total_tokens=input_tokens + output_tokens))

    started = _now()
    manifest = {
        "schema": MANIFEST_SCHEMA,
        "status": "running",
        "source": {
            "input_path": _rel(settings.input_path),
            "labId": lab.get("labId"),
            "source_model": metrics.get("model"),
            "level": metrics.get("level"),
            "structure": metrics.get("structure"),
            "lab_name": metrics.get("lab_name"),
            "metrics_file": _rel(metrics["_path"]) if metrics.get("_path") else None,
            "topic": topic,
        },
        "bundle": {"folder": names.folder, "zip_file": names.zip_file,
                   "json_file": names.json_file, "bundle_name_override": settings.bundle_name,
                   "validation": None},
        "voice_service": {"provider": spec.name, "model": spec.model, "served_models": [],
                          "voice": settings.voice, "style_instruction": settings.style,
                          "request_time_limit_seconds": getattr(provider, "time_limit", None),
                          **AUDIO_FORMAT},
        "counts": {},
        "totals": {},
        "runs": (old or {}).get("runs", []) + [{"started_at": started, "finished_at": None,
                                                "overwrite": overwrite, "text_only": text_only,
                                                "spoken_form_seconds": None}],
        "provenance": provenance(),
        "warnings": [],
        "clips": [],
        "calls": calls,
    }
    run_no = len(manifest["runs"])

    model_key = settings.spoken_form_model if settings.spoken_form == "llm" else None
    narrated = [(p.name, p.display_text) for p in plans if p.action == "narrate"]
    t_sf = time.monotonic()
    try:
        spoken, sf = spoken_form.run_pass(settings.spoken_form, model_key, lab, topic, narrated,
                                          run_dir, write_json_atomic, call_fn=spoken_call, log=log,
                                          glossary_files=[_abs(p) for p in settings.glossary or []])
    except spoken_rules.GlossaryError as exc:
        raise InputError(str(exc)) from exc
    # Wall time of the pass this run (the LLM call, or applying the rules; ~0 when cached).
    manifest["runs"][-1]["spoken_form_seconds"] = round(time.monotonic() - t_sf, 3)
    calls += [_call(run=run_no, step="spoken_form", **a) for a in sf.attempts]
    manifest["spoken_form"] = {
        "mode": settings.spoken_form, "model": sf.model, "model_id": sf.model_id,
        "reasoning_effort": sf.reasoning_effort,
        "prompt_version": spoken_form.PROMPT_VERSION if settings.spoken_form == "llm" else None,
        "glossary_version": sf.glossary_version, "glossary_files": sf.glossary_files,
        "glossary_extra": list(settings.glossary or []), "unresolved_terms": sf.unresolved,
        "served_models": sf.served_models, "calls": sf.calls,
        "clips_sent": sf.clips_sent, "clips_cached": sf.clips_cached,
        "input_tokens": sf.input_tokens, "output_tokens": sf.output_tokens,
        "cost_usd": sf.cost_usd,
        "retries": sf.retries,
        "transient_retries": sf.transient_retries, "error": sf.error,
        "cache_file": spoken_form.CACHE_FILE if settings.spoken_form == "llm" else None,
    }

    records: list[dict] = []
    fatal = False
    rate_limited = 0   # clips in a row whose last error was a rate limit

    def save():
        # Clips not reached yet keep their previous record, so a run that is killed
        # part-way doesn't lose the fingerprints of audio already on disk.
        manifest["clips"] = records + [dict(previous[p.name]) if p.name in previous
                                       else _plan_record(p) for p in plans[len(records):]]
        _fill_counts(manifest)
        write_json_atomic(manifest_path, manifest)

    for p in plans:
        rec = _plan_record(p)
        records.append(rec)
        if p.action != "narrate":
            if p.action == "shared":
                rec["status"] = "shared"
            save()
            continue
        sp = spoken[p.name]
        text = sp.spoken_text
        h = source_hash(text, spec.name, spec.model, settings.voice, settings.style)
        rec.update(spoken_text=text, characters=len(text), source_hash=h,
                   warnings=_clip_warnings(text),
                   spoken_form={"source": sp.source, "flags": sp.flags, "changes": sp.changes})
        wav = audio_dir / f"{p.name}.wav"
        prev = previous.get(p.name)

        if not overwrite and prev and prev.get("source_hash") == h and wav.is_file():
            rec.update({k: prev.get(k) for k in ("audio_seconds", "input_tokens", "output_tokens",
                                                  "cost_usd", "wall_seconds", "served_model",
                                                  "request_id", "first_audio_seconds",
                                                  "max_gap_seconds", "transient_retries",
                                                  "transient_errors", "generated_at")})
            rec["transient_errors"] = rec["transient_errors"] or []
            rec["status"] = "skipped"
            log(f"  skip  {p.name} (unchanged)")
        elif text_only:
            rec["status"] = "text_only"
        elif fatal:
            rec.update(status="failed", error="not attempted: the run stopped on an earlier error")
        elif len(text) > spec.max_chars:
            rec.update(status="failed",
                       error=f"{len(text)} characters is over the {spec.name} limit of "
                             f"{spec.max_chars}; clips are never split")
            log(f"  FAIL  {p.name}: too long ({len(text)} characters)")
        else:
            retryer = _retryer()
            errors: list[BaseException] = []   # every failed attempt, in order

            def attempt(text=text, errors=errors, name=p.name):
                n = len(errors) + 1           # every earlier attempt failed
                record = dict(run=run_no, step="tts", clip=name, attempt=n,
                              kind="first" if n == 1 else "retry", started_at=_now())
                t = time.monotonic()
                syn = None
                try:
                    syn = provider.synthesize(text)
                    if not syn.pcm:
                        raise tts.TTSNoAudio("the reply had no audio")
                except Exception as exc:
                    errors.append(exc)
                    why = describe_error(exc)
                    # Usage when the reply came back without audio (still billed).
                    u = getattr(exc, "usage", None) or (
                        {"input_tokens": syn.input_tokens, "output_tokens": syn.output_tokens,
                         "request_id": syn.request_id, "served_model": syn.served_model}
                        if syn else {})
                    cost = tts_cost(u.get("input_tokens"), u.get("output_tokens"))
                    if cost is None and why["status"] is not None:
                        cost = 0.0            # an HTTP error reply isn't billed
                    calls.append(_call(**record, status="error", error_type=why["type"],
                                       error_reason=why["reason"], error=why["detail"],
                                       input_tokens=u.get("input_tokens"),
                                       output_tokens=u.get("output_tokens"), cost_usd=cost,
                                       seconds=round(time.monotonic() - t, 3),
                                       served_model=u.get("served_model"),
                                       request_id=u.get("request_id")))
                    raise
                calls.append(_call(**record, status="ok", input_tokens=syn.input_tokens,
                                   output_tokens=syn.output_tokens,
                                   cost_usd=tts_cost(syn.input_tokens, syn.output_tokens),
                                   seconds=round(time.monotonic() - t, 3),
                                   served_model=syn.served_model, request_id=syn.request_id))
                return syn

            t0 = time.monotonic()
            try:
                syn = retryer(attempt)
                bundle.write_wav(wav, syn.pcm)
                cost = tts_cost(syn.input_tokens, syn.output_tokens)
                rate_limited = 0
                rec.update(status="generated", audio_seconds=round(syn.seconds, 3),
                           input_tokens=syn.input_tokens, output_tokens=syn.output_tokens,
                           cost_usd=cost, served_model=syn.served_model,
                           request_id=syn.request_id,
                           first_audio_seconds=syn.first_audio_seconds,
                           max_gap_seconds=syn.max_gap_seconds, generated_at=_now())
                if cost is None:
                    rec["warnings"].append("the provider reported no token usage, so no cost")
                log(f"  ok    {p.name} ({syn.seconds:.1f} s audio"
                    + (f", ${cost:.4f}" if cost is not None else "") + ")")
            except Exception as exc:  # noqa: BLE001 - recorded per clip, run continues
                why = describe_error(exc)
                rec.update(status="failed", error=f"{type(exc).__name__}: {exc}",
                           error_reason=why["reason"])
                log(f"  FAIL  {p.name}: {why['reason']} - {why['detail'][:160]}")
                rate_limited = rate_limited + 1 if rate_limit_info(exc) else 0
                if _is_fatal(exc):
                    fatal = True
                    manifest["warnings"].append(
                        f"stopped at {p.name}: {why['reason']}; every other clip would fail "
                        "the same way")
                elif rate_limited >= RATE_LIMITED_IN_A_ROW:
                    fatal = True
                    manifest["warnings"].append(
                        f"stopped at {p.name}: {rate_limited} clips in a row failed on rate "
                        "limits even after waiting; the quota may be used up. Resume later")
            rec["wall_seconds"] = round(time.monotonic() - t0, 3)
            # Retried attempts: all failed ones, except the last when the clip failed.
            retried = errors if rec["status"] == "generated" else errors[:-1]
            rec["transient_retries"] = len(retried)
            rec["transient_errors"] = [describe_error(e) for e in retried]
            for e in rec["transient_errors"]:
                log(f"        retried {p.name}: {e['reason']}")
        save()

    served = sorted({r["served_model"] for r in records if r.get("served_model")})
    manifest["voice_service"]["served_models"] = served
    for s in served:
        if not _served_ok(s, spec.model):
            manifest["warnings"].append(f"served by {s}, not the requested {spec.model}")

    failed = [r for r in records if r["status"] == "failed"]
    if text_only and not any(r["status"] == "text_only" for r in records) and old \
            and old.get("status") == "complete" and (run_dir / names.zip_file).is_file():
        # Every clip's audio is still current: the folder stays complete, zip and all.
        manifest["status"] = "complete"
        manifest["bundle"]["validation"] = (old.get("bundle") or {}).get("validation")
        log("\nText only: no spoken text changed; the narrated folder is still complete.")
    elif text_only:
        manifest["status"] = "text_only"
        # Some spoken text changed, so a zip from an earlier run is out of date.
        (run_dir / names.zip_file).unlink(missing_ok=True)
        log(f"\nText only: spoken text recorded, no audio. Narrate this folder with:\n"
            f'  python "Code/Narration/narrate_lab.py" --resume "{_rel(run_dir)}"')
    elif failed:
        manifest["status"] = "failed" if fatal else "incomplete"
        # A zip from an earlier run no longer matches the folder: don't leave it to ship.
        (run_dir / names.zip_file).unlink(missing_ok=True)
        log(f"\n{len(failed)} clip(s) failed; no zip built. Fix the cause, then rerun with:\n"
            f'  python "Code/Narration/narrate_lab.py" --resume "{_rel(run_dir)}"')
    else:
        # Audio this tool wrote for names the lab no longer uses (e.g. an edited input).
        planned = {p.name for p in plans if p.name}
        for f in sorted(audio_dir.glob("*.wav")):
            if f.stem not in planned:
                f.unlink()
                manifest["warnings"].append(f"removed {f.name}: no clip uses it any more")
        zip_path = bundle.zip_bundle(folder)
        report = bundle.validate_bundle(zip_path)
        manifest["bundle"]["validation"] = {"ok": report.ok, "errors": report.errors,
                                            "warnings": report.warnings}
        manifest["status"] = "complete" if report.ok else "invalid"
        log(f"\n{'OK  ' if report.ok else 'FAIL'} {_rel(zip_path)}")
        for e in report.errors:
            log(f"  error:   {e}")
        for w in report.warnings:
            log(f"  warning: {w}")
    manifest["runs"][-1]["finished_at"] = _now()
    save()
    for w in manifest["warnings"]:
        log(f"  WARNING: {w}")
    t = manifest["totals"]
    unknown = (f", {t['calls_cost_unknown']} with unknown cost"
               if t.get("calls_cost_unknown") else "")
    log(f"{manifest['counts'].get('with_audio', 0)} clips with audio, "
        f"{t.get('audio_seconds', 0):.0f} s; spent ${t.get('total_cost_usd', 0):.4f} on "
        f"{t.get('calls', 0)} requests, {t.get('calls_failed', 0)} failed{unknown} "
        f"(this run ${t.get('this_run_cost_usd', 0):.4f}); manifest: {_rel(manifest_path)}")
    return 0 if manifest["status"] in ("complete", "text_only") else 1


def _plan_record(p: ClipPlan) -> dict:
    return {
        "module": p.module, "clip": p.clip, "clip_name": p.clip_name,
        "audio_name": p.name, "original_audio_name": p.original_name,
        "name_change": p.name_change, "display_text": p.display_text,
        "spoken_text": None, "characters": None,
        "status": {"silent": "silent", "dropped": "dropped"}.get(p.action, "pending"),
        "audio_seconds": None, "input_tokens": None, "output_tokens": None,
        "cost_usd": None, "wall_seconds": None, "served_model": None,
        "request_id": None, "first_audio_seconds": None, "max_gap_seconds": None,
        "transient_retries": None, "transient_errors": [],
        "calls": 0, "calls_failed": 0, "spend_usd": 0.0,
        "generated_at": None, "source_hash": None,
        "error": None, "error_reason": None, "warnings": [], "spoken_form": None,
    }


def _fill_counts(manifest: dict) -> None:
    clips = manifest["clips"]
    by = {s: sum(c["status"] == s for c in clips)
          for s in ("generated", "skipped", "shared", "failed", "silent", "dropped", "pending",
                    "text_only")}
    changes = {k: sum(c["name_change"] == k for c in clips)
               for k in ("generated", "sanitized", "deduplicated", "dropped")}
    audio = [c for c in clips if c["status"] in ("generated", "skipped")]
    total = lambda rows, k: sum(c.get(k) or 0 for c in rows)  # noqa: E731  (unrounded)
    calls = manifest.get("calls") or []
    this_run = len(manifest.get("runs") or [])
    by_clip: dict[str, list[dict]] = {}
    for call in calls:
        if call["step"] == "tts":
            by_clip.setdefault(call["clip"], []).append(call)
    for c in clips:   # every request for this clip's audio name, in every run
        mine = by_clip.get(c["audio_name"], []) if c["status"] != "shared" else []
        c.update(calls=len(mine), calls_failed=sum(x["status"] != "ok" for x in mine),
                 spend_usd=total(mine, "cost_usd"))
    manifest["counts"] = {**by, "clips": len(clips),
                          "with_audio": by["generated"] + by["skipped"] + by["shared"],
                          "names": changes}
    manifest["totals"] = {
        "characters": sum(c.get("characters") or 0 for c in audio),
        "audio_seconds": round(total(audio, "audio_seconds"), 3),
        "input_tokens": sum(c.get("input_tokens") or 0 for c in audio),
        "output_tokens": sum(c.get("output_tokens") or 0 for c in audio),
        "wall_seconds": round(total(audio, "wall_seconds"), 3),
        "transient_retries": sum(c.get("transient_retries") or 0 for c in clips),
        # Money spent: every request in every run, failed and replaced ones included.
        "total_cost_usd": total(calls, "cost_usd"),
        "tts_cost_usd": total([x for x in calls if x["step"] == "tts"], "cost_usd"),
        "spoken_form_cost_usd": total([x for x in calls if x["step"] == "spoken_form"], "cost_usd"),
        "this_run_cost_usd": total([x for x in calls if x["run"] == this_run], "cost_usd"),
        # What the audio in the bundle cost when it was made (a clean run's cost).
        "kept_audio_cost_usd": total(audio, "cost_usd"),
        "calls": len(calls),
        "calls_failed": sum(x["status"] != "ok" for x in calls),
        "calls_cost_unknown": sum(x["cost_usd"] is None for x in calls),
    }
    manifest["counts"]["spoken_form_flagged"] = sum(
        1 for c in clips if (c.get("spoken_form") or {}).get("flags"))


# ── CLI ───────────────────────────────────────────────────────────────


def _dry_run(settings: Settings) -> int:
    spec = tts.PROVIDERS[settings.provider]
    lab = load_lab(settings.input_path)
    plans = plan_clips(lab)
    names = _bundle_names(lab, settings)
    narrate = [p for p in plans if p.action == "narrate"]
    chars = sum(len(p.display_text.strip()) for p in narrate)
    too_long = [p.name for p in narrate if len(p.display_text.strip()) > spec.max_chars]
    print(f"{names.zip_file}: {len(plans)} clips, {len(narrate)} to narrate with "
          f"{spec.model} / {settings.voice}")
    for p in plans:
        change = f"  [{p.name_change}]" if p.name_change else ""
        print(f"  m{p.module:02d} {p.clip_name:<12} {p.action:<8} {p.name or '-'}{change}")
    if settings.spoken_form == "llm":
        print(f"Spoken form: llm with {settings.spoken_form_model} (not run in a dry run; "
              "counts below are for the narration as written).")
    elif settings.spoken_form == "rules":
        topic = settings.topic or (paired_metrics(settings.input_path) or {}).get("lab_name")
        try:
            g = spoken_rules.load_glossary(topic, [_abs(p) for p in settings.glossary or []])
        except spoken_rules.GlossaryError as exc:
            raise InputError(str(exc)) from exc
        ctx = spoken_rules.LabContext.from_lab(lab, topic)
        results = [spoken_rules.apply_rules(p.display_text, g, ctx) for p in narrate]
        terms = sorted({t for r in results for t in r.unresolved})
        print(f"Spoken form: rules, glossary {g.version} ({', '.join(g.files)}): "
              f"{sum(1 for r in results if r.changes)} clips changed, "
              f"{sum(1 for r in results if r.flags)} flagged" + (f": {terms}" if terms else "")
              + '. See them with: python "Code/Narration/spoken_rules.py" preview <lab>')
    print(f"{chars} characters, roughly {chars / 15 / 60:.1f} min of audio. No requests sent.")
    if too_long:
        print(f"Over the {spec.max_chars}-character limit (would fail): {too_long}")
    return 0


def main(argv: list[str] | None = None, *, run_dir: Path | None = None, provider=None) -> int:
    """The CLI. ``run_dir`` replaces the new run folder's default place (provisioning's
    full run narrates into its own folder); ``provider`` replaces the real voice client
    (tests), so no key is needed."""
    ap = argparse.ArgumentParser(description="Narrate a finished lab into its resources zip (#93).")
    ap.add_argument("lab", nargs="?", type=Path, help="a json_lab *_output.json")
    ap.add_argument("--provider", choices=sorted(tts.PROVIDERS))
    ap.add_argument("--voice", help="override the provider's frozen default voice")
    ap.add_argument("--spoken-form", choices=SPOKEN_FORM_MODES,
                    help=f"text sent to the voice service (default {DEFAULT_SPOKEN_FORM}): none "
                         "(as written), rules (glossary and notation rules, no LLM) or llm (one "
                         "cheap-model call per lab); both flag what they change beyond notation, "
                         "never reject")
    ap.add_argument("--glossary", action="append",
                    help="an extra glossary file for --spoken-form rules (repeatable); a run "
                         "folder's glossary.yaml is also used, and is how to add terms on --resume")
    ap.add_argument("--spoken-form-model", choices=spoken_form.MODELS,
                    help=f"model for --spoken-form llm (default {spoken_form.DEFAULT_MODEL})")
    ap.add_argument("--topic", help="lab YAML topic name (default: from the paired metrics file)")
    ap.add_argument("--bundle-name", help="zip/folder name, e.g. to match the server's lab id")
    ap.add_argument("--run-group", help="Artifacts/Data/Narration/<run group>/")
    ap.add_argument("--resume", type=Path, help="an existing run folder to finish or redo")
    ap.add_argument("--overwrite", action="store_true", help="regenerate every clip")
    ap.add_argument("--dry-run", action="store_true", help="show the plan; send nothing")
    ap.add_argument("--text-only", action="store_true",
                    help="run the spoken-form pass and record each clip's spoken text, with no "
                         "audio (no voice-service key needed); --resume the folder to narrate it")
    args = ap.parse_args(argv)

    from dotenv import load_dotenv
    load_dotenv(PROJECT_ROOT / ".env")
    try:
        if args.resume:
            given = [f"--{k.replace('_', '-')}" for k in
                     ("lab", "provider", "voice", "topic", "bundle_name", "run_group",
                      "spoken_form_model", "glossary")
                     if getattr(args, k)]
            if given or args.spoken_form or args.dry_run:
                raise InputError(f"--resume takes its settings from the manifest; drop "
                                 f"{', '.join(given) or '--spoken-form/--dry-run'}")
            run_dir = args.resume
            path = run_dir / MANIFEST
            if not path.is_file():
                raise InputError(f"no {MANIFEST} in {run_dir}")
            m = json.loads(path.read_text(encoding="utf-8"))
            settings = Settings(
                input_path=PROJECT_ROOT / m["source"]["input_path"],
                provider=m["voice_service"]["provider"], voice=m["voice_service"]["voice"],
                style=m["voice_service"]["style_instruction"], spoken_form=m["spoken_form"]["mode"],
                topic=m["source"].get("topic"),
                bundle_name=m["bundle"].get("bundle_name_override"),
                spoken_form_model=m["spoken_form"].get("model"),
                glossary=m["spoken_form"].get("glossary_extra") or None)
        else:
            if not args.lab or not args.provider:
                raise InputError("give a lab file and --provider (or --resume <run folder>)")
            args.spoken_form = args.spoken_form or DEFAULT_SPOKEN_FORM
            spec = tts.PROVIDERS[args.provider]
            settings = Settings(input_path=args.lab, provider=args.provider,
                                voice=args.voice or spec.voice, style=tts.STYLE_INSTRUCTION,
                                spoken_form=args.spoken_form, topic=args.topic,
                                bundle_name=args.bundle_name,
                                spoken_form_model=(args.spoken_form_model or spoken_form.DEFAULT_MODEL)
                                if args.spoken_form == "llm" else None)
            if args.spoken_form_model and args.spoken_form != "llm":
                raise InputError("--spoken-form-model only applies with --spoken-form llm")
            if args.glossary and args.spoken_form != "rules":
                raise InputError("--glossary only applies with --spoken-form rules")
            for f in args.glossary or []:
                if not Path(f).is_file():
                    raise InputError(f"no glossary file {f}")
            settings.glossary = [_rel(Path(f)) for f in args.glossary or []] or None
            if args.dry_run:
                return _dry_run(settings)
            stem = args.lab.name.removesuffix(".json").removesuffix("_output")
            stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            base = NARRATION_ROOT / args.run_group if args.run_group else NARRATION_ROOT
            mode = (f"llm-{settings.spoken_form_model}" if settings.spoken_form == "llm"
                    else settings.spoken_form)
            run_dir = Path(run_dir) if run_dir is not None else base / f"{stem}_{args.provider}_{mode}_{stamp}"
        api_key = None if args.text_only or provider is not None else \
            check_environment(tts.PROVIDERS[settings.provider])
        if settings.spoken_form == "llm":
            check_spoken_form_environment(settings.spoken_form_model)
        load_lab(settings.input_path)  # fail before creating a run folder
        if settings.spoken_form == "rules":
            topic = settings.topic or (paired_metrics(settings.input_path) or {}).get("lab_name")
            try:
                spoken_rules.load_glossary(topic, [_abs(p) for p in settings.glossary or []])
            except spoken_rules.GlossaryError as exc:
                raise InputError(str(exc)) from exc
        print(f"{'Spoken text for' if args.text_only else 'Narrating'} "
              f"{_rel(settings.input_path)} -> {_rel(run_dir)}")
        return run(settings, run_dir, overwrite=args.overwrite, api_key=api_key,
                   text_only=args.text_only, provider=provider)
    except InputError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
