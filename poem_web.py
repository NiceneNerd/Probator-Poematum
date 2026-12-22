#!/usr/bin/env python3
"""Local web workbench for Probator Poematum.

    python poem_web.py --root PATH [--port 8000] [--host 127.0.0.1]

Serves a single-poem workbench over the existing grading pipeline: poem with
scansion on the left, findings checklist on the right, "How it went" below,
and a Checks panel for the form, per-poem overrides, check families, ignored
rules, and ignored words. Per-poem decisions persist in a sidecar file next
to the poem: <poem stem>.grader.json. The poem file is never modified.
"""

from __future__ import annotations

import argparse
import hashlib
import html
import json
import os
import sys
import tempfile
import threading
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any
from urllib.parse import quote

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response

import forms
import grade_poem as gp
import review
import sheet

CHECK_KEYS = ("length", "meter", "rhyme", "spelling", "grammar")
SIDECAR_VERSION = 1
LANG = "en-US"
_ALLOWED_KEYS = frozenset({
    "version", "form", "overrides", "checks", "ignored_rules",
    "enabled_rules", "ignored_words", "removed",
})
_STATIC_DIR = Path(__file__).parent / "static"


# ───────────────────────────── SIDECAR ─────────────────────────────


def _default_checks() -> dict[str, bool]:
    return {key: True for key in CHECK_KEYS}


def _dedupe(items) -> list[str]:
    out: list[str] = []
    for item in items:
        if item not in out:
            out.append(item)
    return out


def _clean_overrides(overrides: Any) -> dict:
    """Drop empty sections and None values from an overrides mapping."""
    out: dict = {}
    if not isinstance(overrides, dict):
        return out
    for key, value in overrides.items():
        if isinstance(value, dict):
            cleaned = _clean_overrides(value)
            if cleaned:
                out[key] = cleaned
        elif value is not None:
            out[key] = value
    return out


def _normalized_overrides(overrides: Any) -> dict:
    """Clean overrides and turn JSON stanza size keys (strings) into ints,
    which is what the strict form loader requires."""
    cleaned = _clean_overrides(overrides)
    stanza = cleaned.get("stanza")
    if isinstance(stanza, dict):
        fixed: dict = {}
        for key, value in stanza.items():
            text = str(key).strip()
            try:
                fixed[int(text)] = value
            except (TypeError, ValueError):
                fixed[key] = value
        cleaned["stanza"] = fixed
    return cleaned


@dataclass
class Settings:
    form: str | None = None
    overrides: dict = field(default_factory=dict)
    checks: dict[str, bool] = field(default_factory=_default_checks)
    ignored_rules: list[str] = field(default_factory=list)
    enabled_rules: list[str] = field(default_factory=list)
    ignored_words: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)

    def to_doc(self) -> dict:
        """Only fields the teacher changed are stored."""
        doc: dict[str, Any] = {"version": SIDECAR_VERSION}
        if self.form:
            doc["form"] = self.form
        overrides = _clean_overrides(self.overrides)
        if overrides:
            doc["overrides"] = overrides
        if not all(self.checks.get(key, True) for key in CHECK_KEYS):
            doc["checks"] = {key: bool(self.checks.get(key, True)) for key in CHECK_KEYS}
        for key in ("ignored_rules", "enabled_rules", "ignored_words", "removed"):
            values = _dedupe(getattr(self, key))
            if values:
                doc[key] = values
        return doc


def _parse_settings(data: Any) -> Settings:
    """Validate a sidecar/settings mapping strictly. Raises ValueError."""
    if not isinstance(data, dict):
        raise ValueError("settings must be a JSON object")
    unknown = set(data) - _ALLOWED_KEYS
    if unknown:
        raise ValueError("unknown key(s): " + ", ".join(sorted(str(k) for k in unknown)))
    if "version" in data:
        ver = data["version"]
        if isinstance(ver, bool) or not isinstance(ver, int) or ver != SIDECAR_VERSION:
            raise ValueError(f"unknown version {ver!r} (expected {SIDECAR_VERSION})")
    form = data.get("form")
    if form is not None:
        if not isinstance(form, str) or not form.strip():
            raise ValueError("`form` must be a non-empty string")
    overrides = data.get("overrides")
    if overrides is None:
        overrides = {}
    elif not isinstance(overrides, dict):
        raise ValueError("`overrides` must be a JSON object")
    checks_raw = data.get("checks")
    if checks_raw is None:
        checks_raw = {}
    if not isinstance(checks_raw, dict):
        raise ValueError("`checks` must be a JSON object")
    bad_checks = set(checks_raw) - set(CHECK_KEYS)
    if bad_checks:
        raise ValueError("unknown check(s): " + ", ".join(sorted(bad_checks)))
    checks = _default_checks()
    for key, value in checks_raw.items():
        if not isinstance(value, bool):
            raise ValueError(f"`checks.{key}` must be true or false")
        checks[key] = value
    lists: dict[str, list[str]] = {}
    for key in ("ignored_rules", "enabled_rules", "ignored_words", "removed"):
        raw_list = data.get(key)
        if raw_list is None:
            raw_list = []
        if not isinstance(raw_list, list) or any(not isinstance(x, str) for x in raw_list):
            raise ValueError(f"`{key}` must be a list of strings")
        if key == "ignored_words":
            values = _dedupe(
                word for word in (
                    gp._normalize_word(w) for w in raw_list if w.strip()
                )
                if word and word not in gp.DEFAULT_IGNORE_WORDS
            )
        else:
            values = _dedupe(word.strip() for word in raw_list if word.strip())
        lists[key] = values
    return Settings(
        form=form,
        overrides=_clean_overrides(overrides),
        checks=checks,
        ignored_rules=lists["ignored_rules"],
        enabled_rules=lists["enabled_rules"],
        ignored_words=lists["ignored_words"],
        removed=lists["removed"],
    )


def sidecar_path_for(poem_path: Path) -> Path:
    return poem_path.with_name(f"{poem_path.stem}.grader.json")


def load_sidecar(path: Path) -> tuple[Settings, str | None]:
    """Return (settings, error). Error names the path; settings are defaults."""
    if not path.exists():
        return Settings(), None
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        return Settings(), f"{path}: cannot read sidecar ({exc})"
    try:
        data = json.loads(text)
    except (json.JSONDecodeError, ValueError) as exc:
        return Settings(), f"{path}: sidecar is not valid JSON ({exc})"
    if not isinstance(data, dict) or "version" not in data:
        return Settings(), f"{path}: invalid sidecar (missing version)"
    try:
        return _parse_settings(data), None
    except ValueError as exc:
        return Settings(), f"{path}: invalid sidecar ({exc})"


def write_sidecar(path: Path, settings: Settings) -> None:
    """Atomically write the sidecar: temp file in the same directory, then replace."""
    text = json.dumps(settings.to_doc(), indent=2, ensure_ascii=False) + "\n"
    fd, tmp_name = tempfile.mkstemp(
        dir=path.parent, prefix=f".{path.name}.", suffix=".tmp"
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


# ───────────────────────────── FORMS / OVERRIDES ─────────────────────────────


def _inherited_form(poem: gp.Poem) -> tuple[str, str]:
    """(spec, source) inherited from the poem or the default, never the sidecar."""
    if poem.form:
        return poem.form, "frontmatter"
    if poem.meter and "ballad" in poem.meter.lower():
        return "ballad-meter", "legacy"
    return forms.default_form_name(), "default"


def _allowed_form_specs(poem: gp.Poem) -> set[str]:
    allowed = set(forms.template_names())
    if poem.form:
        allowed.add(poem.form)
    return allowed


def _template_list() -> list[dict]:
    out: list[dict] = []
    for name in forms.template_names():
        try:
            form = forms.find_form(name)
        except forms.FormError:
            out.append({"name": name, "title": name, "description": ""})
        else:
            out.append({
                "name": name, "title": form.title, "description": form.description,
            })
    return out


def _form_fields(form: forms.Form) -> dict:
    return {
        "stanza": [
            {"size": size, "min": lo, "max": hi}
            for size, lo, hi in form.stanza_counts
        ],
        "meter": {
            "syllables": list(form.syllables),
            "slack": form.slack,
            "tolerance": form.tolerance,
            "beats": list(form.beats),
            "beat_tolerance": form.beat_tolerance,
            "iambic": form.iambic,
            "short_line": {
                "every": form.short_line_every,
                "syllables": list(form.short_line_syllables),
            },
        },
        "rhyme": {"schemes": list(form.rhyme_schemes)},
    }


def _control_fields(form: forms.Form | None, overrides: dict) -> list[str]:
    """Override control paths to show: the loaded form's fields plus any key
    present in the effective overrides, so a retained override is never hidden."""
    ov = overrides if isinstance(overrides, dict) else {}
    meter = ov.get("meter") if isinstance(ov.get("meter"), dict) else {}
    rhyme = ov.get("rhyme") if isinstance(ov.get("rhyme"), dict) else {}
    stanza = ov.get("stanza") if isinstance(ov.get("stanza"), dict) else {}
    paths: list[str] = []
    if (form is not None and form.stanza_counts) or stanza or "stanza" in ov:
        paths.append("stanza")
    if form is not None:
        if form.syllables or any(k in meter for k in ("syllables", "slack", "tolerance")):
            paths += ["meter.syllables", "meter.slack", "meter.tolerance"]
        if form.beats or any(k in meter for k in ("beats", "beat_tolerance")):
            paths += ["meter.beats", "meter.beat_tolerance"]
        if form.syllables or form.iambic or "iambic" in meter:
            paths.append("meter.iambic")
        if (form.short_line_every or form.short_line_syllables
                or "short_line" in meter):
            paths += ["meter.short_line.every", "meter.short_line.syllables"]
        if form.rhyme_schemes or "schemes" in rhyme or "rhyme" in ov:
            paths.append("rhyme.schemes")
    else:
        for key in ("syllables", "slack", "tolerance", "beats", "beat_tolerance", "iambic"):
            if key in meter:
                paths.append(f"meter.{key}")
        if "short_line" in meter:
            paths += ["meter.short_line.every", "meter.short_line.syllables"]
        if "rhyme" in ov or "schemes" in rhyme:
            paths.append("rhyme.schemes")
    return paths


def _override_sources(poem: gp.Poem, settings: Settings) -> dict:
    sources: dict[str, Any] = {}

    def mark(overrides: Any, label: str) -> None:
        if not isinstance(overrides, dict):
            return

        def walk(mapping: dict, trail: list[str]) -> None:
            for key, value in mapping.items():
                path = trail + [str(key)]
                if isinstance(value, dict):
                    walk(value, path)
                    continue
                node = sources
                for part in path[:-1]:
                    if not isinstance(node.get(part), dict):
                        node[part] = {}
                    node = node[part]
                node[path[-1]] = label

        walk(overrides, [])

    mark(poem.overrides if isinstance(poem.overrides, dict) else {}, "frontmatter")
    mark(settings.overrides, "sidecar")
    return sources


def _effective_ignore(settings: Settings) -> frozenset[str]:
    ignored = gp.DEFAULT_IGNORE_RULES | frozenset(settings.ignored_rules)
    return ignored - frozenset(settings.enabled_rules)


def _validate_settings_for_poem(poem: gp.Poem, settings: Settings) -> None:
    """Validate the form preference and effective overrides; raises FormError."""
    if settings.form is not None:
        if settings.form not in _allowed_form_specs(poem):
            raise forms.FormError(
                f"form {settings.form!r} is not allowed for this poem; choose a "
                f"template or the poem's own inherited form"
            )
        spec = settings.form
    else:
        spec, _ = _inherited_form(poem)
    fm = _normalized_overrides(
        poem.overrides if isinstance(poem.overrides, dict) else {}
    )
    effective = forms.merge_overrides(
        fm, _normalized_overrides(settings.overrides or {})
    )
    forms.find_form(spec, effective)


def _settings_payload(settings: Settings) -> dict:
    return {
        "form": settings.form,
        "overrides": _clean_overrides(settings.overrides),
        "checks": {key: bool(settings.checks.get(key, True)) for key in CHECK_KEYS},
        "ignored_rules": list(settings.ignored_rules),
        "enabled_rules": list(settings.enabled_rules),
        "ignored_words": list(settings.ignored_words),
        "removed": list(settings.removed),
    }


# ───────────────────────────── STATE PAYLOAD ─────────────────────────────


def _poem_payload(
    poem: gp.Poem,
    scansions: dict[int, Any] | None,
    line_annotations: dict[int, list[dict]],
    marks: dict[int, list[tuple[int, int, str]]],
    structure: list[dict],
) -> dict:
    stanzas: list[dict] = []
    for stanza in poem.stanzas:
        lines: list[dict] = []
        for ln in stanza:
            sc = scansions.get(ln.lineno) if scansions else None
            pieces = sheet.merged_line_pieces(ln.text, sc)
            lines.append({
                "lineno": ln.lineno,
                "stanza_line": ln.stanza_line,
                "location": f"Stanza {ln.stanza}, line {ln.stanza_line}",
                "text": ln.text,
                "pieces": [
                    {
                        "text": p.text, "style": p.style,
                        "src_start": p.src_start, "src_end": p.src_end,
                    }
                    for p in pieces
                ],
                "annotations": line_annotations.get(ln.lineno, []),
                "marks": [[a, b, sev] for a, b, sev in marks.get(ln.lineno, [])],
            })
        stanzas.append({
            "number": stanza[0].stanza if stanza else 0,
            "lines": lines,
        })
    return {"stanzas": stanzas, "structure": structure}


def _is_safe_poem_name(filename: str) -> bool:
    if not filename or filename in (".", ".."):
        return False
    if "/" in filename or "\\" in filename or "\x00" in filename:
        return False
    if Path(filename).name != filename:
        return False
    return filename.lower().endswith(".md")


def _poem_path(root: Path, filename: str) -> Path:
    """Resolve one poem file inside root; raises FileNotFoundError otherwise."""
    if not _is_safe_poem_name(filename):
        raise FileNotFoundError(filename)
    root_resolved = root.resolve()
    path = (root_resolved / filename).resolve()
    if path.parent != root_resolved or not path.is_file():
        raise FileNotFoundError(filename)
    return path


def _render_list_html(poems: list[tuple[str, str | None, str | None]]) -> str:
    items: list[str] = []
    for name, title, author in poems:
        meta_bits = [x for x in (title, author) if x]
        meta = (
            f' <span class="meta">{html.escape(" — ".join(meta_bits))}</span>'
            if meta_bits else ""
        )
        items.append(
            f'<li><a href="/poem/{quote(name)}">{html.escape(name)}</a>{meta}</li>'
        )
    body = (
        "<ul class=\"poem-list\">" + "".join(items) + "</ul>"
        if items
        else '<p class="empty">No poems found.</p>'
    )
    return (
        "<!doctype html>\n<html lang=\"en\">\n<head>\n<meta charset=\"utf-8\">\n"
        "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">\n"
        "<title>Probator Poematum</title>\n"
        "<link rel=\"stylesheet\" href=\"/static/app.css\">\n"
        "</head>\n<body class=\"list-page\">\n<main>\n<h1>Poems</h1>\n"
        f"{body}\n</main>\n</body>\n</html>\n"
    )


@dataclass
class _Entry:
    content_hash: str
    poem: gp.Poem
    plines: list | None = None
    language_loaded: bool = False
    language_collection: gp.LanguageCollection | None = None
    language_error: str | None = None
    graded: dict = field(default_factory=dict)


@dataclass
class _View:
    state: dict
    poem: gp.Poem | None = None
    form: forms.Form | None = None
    length: gp.LengthResult | None = None
    meter: list | None = None
    rhyme: list | None = None
    language: list | None = None
    kept: set | None = None
    checks: dict | None = None
    skip_reason: str = "--no-language-tool"
    notes: list[str] = field(default_factory=list)
    error_status: int | None = None
    error_detail: str | None = None


# ───────────────────────────── APP ─────────────────────────────


def create_app(root: Path | str) -> FastAPI:
    root_path = Path(root).resolve()
    app = FastAPI(title="Probator Poematum workbench")
    cache: dict[Path, _Entry] = {}
    lock = threading.Lock()

    def get_entry(path: Path) -> _Entry:
        raw = path.read_bytes()
        digest = hashlib.sha256(raw).hexdigest()
        with lock:
            entry = cache.get(path)
            if entry is None or entry.content_hash != digest:
                entry = _Entry(digest, gp.read_poem(path))
                cache[path] = entry
            return entry

    def ensure_plines(entry: _Entry) -> list:
        if entry.plines is None:
            prosodic = gp.load_prosodic()
            plines = gp.parse_prosodic(
                prosodic, [ln.text for ln in entry.poem.lines]
            )
            with lock:
                if entry.plines is None:
                    entry.plines = plines
        return entry.plines

    def ensure_language(entry: _Entry) -> None:
        if entry.language_loaded:
            return
        try:
            collection = gp.collect_language(entry.poem, LANG)
        except Exception as exc:
            with lock:
                entry.language_error = str(exc)
                entry.language_loaded = True
        else:
            with lock:
                entry.language_collection = collection
                entry.language_loaded = True

    def evaluate(filename: str) -> _View:
        path = _poem_path(root_path, filename)
        try:
            entry = get_entry(path)
        except OSError as exc:
            raise FileNotFoundError(filename) from exc
        poem = entry.poem
        sidecar = sidecar_path_for(path)
        settings, sidecar_error = load_sidecar(sidecar)
        templates = _template_list()
        inherited_spec, inherited_source = _inherited_form(poem)
        inherited_info: dict = {"spec": inherited_spec, "source": inherited_source}
        try:
            inherited_loaded = forms.find_form(inherited_spec)
        except forms.FormError:
            inherited_info.update({"name": inherited_spec, "title": inherited_spec})
        else:
            inherited_info.update({
                "name": inherited_loaded.name, "title": inherited_loaded.title,
            })

        fm_overrides = _normalized_overrides(
            poem.overrides if isinstance(poem.overrides, dict) else {}
        )
        eff_overrides = forms.merge_overrides(
            fm_overrides, _normalized_overrides(settings.overrides or {})
        )
        sources = _override_sources(poem, settings)
        effective_ignored = _effective_ignore(settings)

        def base_state(settings_obj: Settings) -> dict:
            return {
                "file": filename,
                "title": poem.title,
                "author": poem.author,
                "sidecar_path": str(sidecar),
                "sidecar_error": sidecar_error,
                "form_error": None,
                "form": None,
                "inherited_form": inherited_info,
                "templates": templates,
                "settings": _settings_payload(settings_obj),
                "checks": dict(settings_obj.checks),
                "effective": {},
                "control_fields": [],
                "poem": _poem_payload(poem, None, {}, {}, []),
                "diagnostics": [],
                "rules": [],
                "words": {
                    "extra": list(settings_obj.ignored_words),
                    "default": sorted(gp.DEFAULT_IGNORE_WORDS),
                },
                "summary": [],
                "language": {"status": "skipped", "error": None},
                "notes": list(poem.notes or []),
                "read_only": bool(sidecar_error),
            }

        if sidecar_error is not None:
            state = base_state(settings)
            state["effective"] = {
                "overrides": eff_overrides,
                "override_sources": sources,
                "ignored_rules": sorted(effective_ignored),
                "enabled_rules": list(settings.enabled_rules),
            }
            state["control_fields"] = _control_fields(None, eff_overrides)
            return _View(
                state=state, poem=poem,
                error_status=409, error_detail=sidecar_error,
            )

        if settings.form:
            spec, source = settings.form, "sidecar"
        else:
            spec, source = inherited_spec, inherited_source
        form: forms.Form | None = None
        form_error: str | None = None
        if spec not in _allowed_form_specs(poem):
            form_error = (
                f"form {spec!r} is not available for this poem; "
                f"open Checks to choose a form"
            )
        else:
            try:
                form = forms.find_form(spec, eff_overrides)
            except forms.FormError as exc:
                form_error = str(exc)
        if form is None:
            state = base_state(settings)
            state["form_error"] = form_error
            state["effective"] = {
                "overrides": eff_overrides,
                "override_sources": sources,
                "ignored_rules": sorted(effective_ignored),
                "enabled_rules": list(settings.enabled_rules),
            }
            state["control_fields"] = _control_fields(None, eff_overrides)
            return _View(
                state=state, poem=poem,
                error_status=409, error_detail=form_error,
            )

        plines = ensure_plines(entry)
        ensure_language(entry)
        language_unavailable = (
            entry.language_loaded and entry.language_collection is None
        )
        checks = dict(settings.checks)
        extra_words = frozenset(
            gp._normalize_word(word) for word in settings.ignored_words if word.strip()
        )
        graded = entry.graded.get(form)
        if graded is None:
            graded = (
                gp.grade_length(poem, form),
                gp.grade_meter(plines, poem.lines, form),
                gp.grade_rhyme(poem, plines, form),
            )
            with lock:
                entry.graded[form] = graded
        result = gp.run_grading(
            path, poem=poem, form=form, plines=plines, graded=graded,
            ignore_rules=effective_ignored, ignore_words=extra_words,
            language_collection=(
                None if language_unavailable else entry.language_collection
            ),
            skip_language=language_unavailable,
            skip_reason="LanguageTool failed; see notes",
        )
        notes = list(result.notes)
        if language_unavailable and entry.language_error is not None:
            notes.append(f"Spelling/grammar check failed: {entry.language_error}")

        def keep_family(d: gp.Diagnostic) -> bool:
            code = d.code
            if code == "length":
                return checks["length"]
            if code.startswith("meter:"):
                return checks["meter"]
            if code.startswith("rhyme:"):
                return checks["rhyme"]
            if code in ("spelling", "spelling::elision"):
                return checks["spelling"]
            if code == "grammar":
                return checks["grammar"]
            return True

        removed_ids = set(settings.removed)
        visible = [d for d in result.diagnostics if keep_family(d)]
        included = [d for d in visible if sheet.finding_id(d) not in removed_ids]
        removed_keys = {
            sheet.finding_key(d)
            for d in visible
            if sheet.finding_id(d) in removed_ids
        }

        length_eff = (
            result.length if checks["length"]
            else replace(result.length, diagnostics=[])
        )
        meter_eff = (
            result.meter if checks["meter"]
            else [replace(m, diagnostic=None) for m in result.meter]
        )
        rhyme_eff = (
            result.rhyme if checks["rhyme"]
            else [replace(q, diagnostics=[]) for q in result.rhyme]
        )
        language_all = result.language_diagnostics
        if language_all is None:
            language_eff = None
        else:
            language_eff = [
                d for d in language_all
                if not (
                    (d.code in ("spelling", "spelling::elision")
                     and not checks["spelling"])
                    or (d.code == "grammar" and not checks["grammar"])
                )
            ]
        summary = sheet.summary_rows(
            poem, length_eff, meter_eff, rhyme_eff, language_eff, form,
            removed_keys, checks=checks,
        )

        lines_by_no = {ln.lineno: ln for ln in poem.lines}
        annotations = sheet.collect_annotations(included)
        marks = sheet.collect_marks(included, lines_by_no)
        structure: list[dict] = []
        line_annotations: dict[int, list[dict]] = {}
        for ann in annotations:
            item = {
                "label": ann.label, "text": ann.text,
                "severity": ann.severity, "lineno": ann.lineno,
            }
            if ann.lineno in lines_by_no:
                line_annotations.setdefault(ann.lineno, []).append(item)
            else:
                structure.append(item)
        scansions = {
            ln.lineno: m.scansion
            for ln, m in zip(poem.lines, result.meter, strict=True)
        }

        items = review.build_items(visible, poem)
        sorted_diags = sorted(visible, key=lambda d: d.lineno)
        rule_by_key: dict[tuple, str] = {}
        for candidate in result.language_candidates or []:
            rule_by_key[sheet.finding_key(candidate.diagnostic)] = candidate.rule
        diagnostics_payload: list[dict] = []
        for d, item in zip(sorted_diags, items, strict=True):
            fid = sheet.finding_id(d)
            diagnostics_payload.append({
                "id": fid,
                "lineno": d.lineno,
                "severity": item.severity,
                "code": d.code,
                "label": item.label,
                "location": item.location,
                "message": d.message,
                "text": item.text,
                "hint": item.hint,
                "rule": rule_by_key.get(sheet.finding_key(d)),
                "included": fid not in removed_ids,
                "source": [
                    {
                        "location": src.location,
                        "text": src.text,
                        "spans": [[a, b] for a, b in src.spans],
                    }
                    for src in item.source
                ],
            })

        rule_info: dict[str, dict] = {}
        for candidate in result.language_candidates or []:
            info = rule_info.setdefault(
                candidate.rule, {"count": 0, "families": set()}
            )
            info["count"] += 1
            info["families"].add(candidate.family)
        rules_payload: list[dict] = []
        for rule in sorted(rule_info):
            info = rule_info[rule]
            families = sorted(info["families"])
            ignored = rule in effective_ignored
            rules_payload.append({
                "rule": rule,
                "count": info["count"],
                "default_ignored": rule in gp.DEFAULT_IGNORE_RULES,
                "ignored": ignored,
                "enabled": not ignored,
                "re_enabled": rule in settings.enabled_rules,
                "families": families,
                "check_off": all(not checks.get(f, True) for f in families),
            })

        if language_unavailable:
            language_payload = {
                "status": "unavailable", "error": entry.language_error,
            }
        else:
            language_payload = {"status": "ok", "error": None}

        state = base_state(settings)
        state.update({
            "form": {
                "spec": spec,
                "name": form.name,
                "title": form.title,
                "description": form.description,
                "source": source,
                "fields": _form_fields(form),
            },
            "form_error": None,
            "checks": checks,
            "effective": {
                "overrides": eff_overrides,
                "override_sources": sources,
                "ignored_rules": sorted(effective_ignored),
                "enabled_rules": list(settings.enabled_rules),
            },
            "control_fields": _control_fields(form, eff_overrides),
            "poem": _poem_payload(
                poem, scansions, line_annotations, marks, structure
            ),
            "diagnostics": diagnostics_payload,
            "rules": rules_payload,
            "summary": [
                {"label": label, "text": text} for label, text in summary
            ],
            "language": language_payload,
            "notes": notes,
        })
        return _View(
            state=state,
            poem=poem,
            form=form,
            length=length_eff,
            meter=meter_eff,
            rhyme=rhyme_eff,
            language=language_eff,
            kept={sheet.finding_key(d) for d in included},
            checks=checks,
            skip_reason=result.language_skip_reason,
            notes=notes,
        )

    # ── pages ──

    @app.get("/", response_class=HTMLResponse)
    def index() -> HTMLResponse:
        poems: list[tuple[str, str | None, str | None]] = []
        if root_path.is_dir():
            for path in sorted(root_path.iterdir(), key=lambda p: p.name.lower()):
                if not path.is_file() or path.suffix.lower() != ".md":
                    continue
                try:
                    poem = gp.read_poem(path)
                except OSError:
                    title, author = None, None
                else:
                    title, author = poem.title, poem.author
                poems.append((path.name, title, author))
        return HTMLResponse(_render_list_html(poems))

    @app.get("/poem/{filename}", response_class=HTMLResponse)
    def workbench(filename: str) -> HTMLResponse:
        try:
            _poem_path(root_path, filename)
        except (FileNotFoundError, OSError):
            return HTMLResponse(
                "<h1>Poem not found</h1><p><a href=\"/\">Back to the list</a></p>",
                status_code=404,
            )
        try:
            page = (_STATIC_DIR / "app.html").read_text(encoding="utf-8")
        except OSError:
            return HTMLResponse("<h1>Workbench files are missing</h1>", status_code=500)
        return HTMLResponse(page)

    @app.get("/static/app.js")
    def static_js() -> Response:
        return Response(
            (_STATIC_DIR / "app.js").read_text(encoding="utf-8"),
            media_type="application/javascript",
        )

    @app.get("/static/app.css")
    def static_css() -> Response:
        return Response(
            (_STATIC_DIR / "app.css").read_text(encoding="utf-8"),
            media_type="text/css",
        )

    # ── API ──

    @app.get("/api/poem/{filename}")
    def api_state(filename: str) -> JSONResponse:
        try:
            view = evaluate(filename)
        except (FileNotFoundError, OSError):
            return JSONResponse({"detail": "poem not found"}, status_code=404)
        return JSONResponse(view.state)

    @app.put("/api/poem/{filename}/settings")
    async def api_settings(filename: str, request: Request) -> JSONResponse:
        try:
            path = _poem_path(root_path, filename)
        except (FileNotFoundError, OSError):
            return JSONResponse({"detail": "poem not found"}, status_code=404)
        sidecar = sidecar_path_for(path)
        _, sidecar_error = load_sidecar(sidecar)
        if sidecar_error is not None:
            return JSONResponse(
                {
                    "detail": (
                        f"Settings are read-only until {sidecar_error} is "
                        f"repaired or removed."
                    )
                },
                status_code=409,
            )
        try:
            body = await request.json()
        except Exception:
            return JSONResponse(
                {"detail": "request body must be valid JSON"}, status_code=400
            )
        try:
            new_settings = _parse_settings(body)
        except ValueError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=400)
        try:
            poem = gp.read_poem(path)
        except OSError:
            return JSONResponse({"detail": "poem not found"}, status_code=404)
        try:
            _validate_settings_for_poem(poem, new_settings)
        except forms.FormError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=400)
        write_sidecar(sidecar, new_settings)
        try:
            view = evaluate(filename)
        except (FileNotFoundError, OSError):
            return JSONResponse({"detail": "poem not found"}, status_code=404)
        return JSONResponse(view.state)

    @app.get("/api/poem/{filename}/sheet.pdf")
    def api_sheet(filename: str, request: Request) -> Response:
        download = request.query_params.get("download", "") in ("1", "true", "yes")
        try:
            view = evaluate(filename)
        except (FileNotFoundError, OSError):
            return JSONResponse({"detail": "poem not found"}, status_code=404)
        if view.error_status is not None:
            return JSONResponse(
                {"detail": view.error_detail or "cannot make the sheet"},
                status_code=view.error_status,
            )
        try:
            path = _poem_path(root_path, filename)
            data = sheet.sheet_pdf_bytes(
                path=path,
                poem=view.poem,
                length=view.length,
                meter=view.meter,
                rhyme=view.rhyme,
                language_diagnostics=view.language,
                notes=view.notes,
                skip_reason=view.skip_reason,
                form=view.form,
                kept=view.kept,
                checks=view.checks,
            )
        except (FileNotFoundError, OSError):
            return JSONResponse({"detail": "poem not found"}, status_code=404)
        except forms.FormError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=409)
        disposition = "attachment" if download else "inline"
        stem = Path(filename).stem
        safe_stem = "".join(
            ch if (ch.isalnum() or ch in "._- ") else "_" for ch in stem
        ) or "sheet"
        headers = {
            "Content-Disposition": f'{disposition}; filename="{safe_stem}.pdf"',
            "Cache-Control": "no-store",
        }
        return Response(
            content=data, media_type="application/pdf", headers=headers
        )

    return app


# ───────────────────────────── CLI ─────────────────────────────


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description="Local browser workbench for grading poems."
    )
    ap.add_argument(
        "--root", type=Path, required=True,
        help="directory of poem .md files",
    )
    ap.add_argument(
        "--host", default="127.0.0.1",
        help="address to bind (default: 127.0.0.1)",
    )
    ap.add_argument(
        "--port", type=int, default=8000,
        help="port to listen on (default: 8000)",
    )
    args = ap.parse_args(argv)
    if not args.root.is_dir():
        print(f"error: poem root is not a directory: {args.root}", file=sys.stderr)
        return 2
    import uvicorn  # noqa: PLC0415

    uvicorn.run(create_app(args.root), host=args.host, port=args.port)
    return 0


if __name__ == "__main__":
    sys.exit(main())
