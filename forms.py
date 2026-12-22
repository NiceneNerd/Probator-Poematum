"""Form definitions: the per-assignment rules for stanza shape, meter, and rhyme.

A form is a small YAML file in form_templates/ (or anywhere on disk, passed by
path). load_form validates it strictly so a typo in the file is an error, not a
silently ignored default.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

FORM_DIR = Path(__file__).parent / "form_templates"

_TOP_KEYS = frozenset({"name", "title", "description", "stanza", "meter", "rhyme"})
_METER_KEYS = frozenset({
    "syllables", "slack", "tolerance", "beats", "beat_tolerance", "iambic",
    "advice", "short_line",
})
_SHORT_LINE_KEYS = frozenset({"every", "syllables"})
_RHYME_KEYS = frozenset({"schemes"})
_SCHEME_LETTERS = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZ")
_NUMBER_WORDS = {
    2: "two", 3: "three", 4: "four", 5: "five", 6: "six",
    7: "seven", 8: "eight", 9: "nine", 10: "ten", 11: "eleven", 12: "twelve",
}


class FormError(ValueError):
    """A form file is missing, malformed, or does not fit the schema."""


@dataclass(frozen=True)
class Form:
    name: str
    title: str
    description: str = ""
    stanza_counts: tuple[tuple[int, int, int], ...] = ()
    syllables: tuple[int, ...] = ()
    slack: int = 0
    tolerance: int = 0
    beats: tuple[int, ...] = ()
    beat_tolerance: int = 0
    iambic: bool = False
    advice: str = ""
    short_line_every: int = 0
    short_line_syllables: tuple[int, ...] = ()
    rhyme_schemes: tuple[str, ...] = ()

    def syllable_target(self, stanza_line: int) -> int | None:
        if not self.syllables:
            return None
        return self.syllables[(stanza_line - 1) % len(self.syllables)]

    def beat_target(self, stanza_line: int) -> int | None:
        if not self.beats:
            return None
        return self.beats[(stanza_line - 1) % len(self.beats)]

    def stanza_count_range(self, lines: int) -> tuple[int, int] | None:
        """(min, max) stanza count allowed for this stanza length; None when the
        form does not allow that length at all. (0, 0) means any count."""
        for size, lo, hi in self.stanza_counts:
            if size == lines:
                return lo, hi
        return None

    def short_line_ok(self, stanza_line: int, counts: list[int]) -> bool:
        if self.short_line_every <= 0:
            return False
        if stanza_line % self.short_line_every != 0:
            return False
        return any(c in self.short_line_syllables for c in counts)

    @property
    def rhyme_block_size(self) -> int:
        return len(self.rhyme_schemes[0]) if self.rhyme_schemes else 0


def _int(value: Any, path: Path, key: str, *, minimum: int = 0) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise FormError(f"{path}: `{key}` must be an integer of at least {minimum}")
    return value


def _int_list(value: Any, path: Path, key: str, *, minimum: int = 1) -> tuple[int, ...]:
    if value is None:
        return ()
    if not isinstance(value, (list, tuple)):
        raise FormError(f"{path}: `{key}` must be a list of integers")
    for item in value:
        if isinstance(item, bool) or not isinstance(item, int) or item < minimum:
            raise FormError(f"{path}: `{key}` must be a list of integers of at least {minimum}")
    return tuple(value)


def _check_keys(mapping: dict, allowed: frozenset[str], path: Path, section: str) -> None:
    unknown = set(mapping) - allowed
    if unknown:
        names = ", ".join(sorted(str(k) for k in unknown))
        where = section or "top level"
        raise FormError(f"{path}: unknown key(s) in {where}: {names}")


def _build_form(path: Path, raw: dict) -> Form:
    _check_keys(raw, _TOP_KEYS, path, "")
    for key in ("name", "title", "description"):
        value = raw.get(key)
        if value is not None and not isinstance(value, str):
            raise FormError(f"{path}: `{key}` must be a string")
    name = raw.get("name") or path.stem
    title = raw.get("title") or name
    description = raw.get("description") or ""

    stanza_raw = raw.get("stanza")
    if stanza_raw is None:
        stanza_raw = {}
    if not isinstance(stanza_raw, dict):
        raise FormError(f"{path}: `stanza` must be a mapping of stanza length to count")
    stanza_counts: list[tuple[int, int, int]] = []
    for size, rng in stanza_raw.items():
        if isinstance(size, bool) or not isinstance(size, int) or size <= 0:
            raise FormError(f"{path}: stanza length {size!r} must be a positive integer")
        if rng is None:
            lo = hi = 0
        elif isinstance(rng, int) and not isinstance(rng, bool):
            lo = hi = rng
        elif (
            isinstance(rng, (list, tuple))
            and len(rng) == 2
            and all(isinstance(x, int) and not isinstance(x, bool) for x in rng)
            and 0 <= rng[0] <= rng[1]
        ):
            lo, hi = rng
        else:
            raise FormError(
                f"{path}: stanza count for {size}-line stanzas must be [min, max], "
                f"an integer, or null"
            )
        stanza_counts.append((size, lo, hi))
    stanza_counts.sort()

    meter_raw = raw.get("meter")
    if meter_raw is None:
        meter_raw = {}
    if not isinstance(meter_raw, dict):
        raise FormError(f"{path}: `meter` must be a mapping")
    _check_keys(meter_raw, _METER_KEYS, path, "meter")
    syllables = _int_list(meter_raw.get("syllables"), path, "meter.syllables")
    slack = _int(meter_raw.get("slack", 0), path, "meter.slack")
    tolerance = _int(meter_raw.get("tolerance", 0), path, "meter.tolerance")
    beats = _int_list(meter_raw.get("beats"), path, "meter.beats")
    beat_tolerance = _int(meter_raw.get("beat_tolerance", 0), path, "meter.beat_tolerance")
    iambic_raw = meter_raw.get("iambic", False)
    if not isinstance(iambic_raw, bool):
        raise FormError(f"{path}: `meter.iambic` must be true or false")
    iambic = iambic_raw
    advice = str(meter_raw.get("advice") or "")
    if not advice:
        advice = f"{title.lower()} uses iambs: da-DUM."

    short_line = meter_raw.get("short_line")
    if short_line is None:
        short_line = {}
    if not isinstance(short_line, dict):
        raise FormError(f"{path}: `meter.short_line` must be a mapping")
    _check_keys(short_line, _SHORT_LINE_KEYS, path, "meter.short_line")
    short_line_every = _int(short_line.get("every", 0), path, "meter.short_line.every")
    short_line_syllables = _int_list(
        short_line.get("syllables"), path, "meter.short_line.syllables"
    )

    rhyme_raw = raw.get("rhyme")
    if rhyme_raw is None:
        rhyme_raw = {}
    if not isinstance(rhyme_raw, dict):
        raise FormError(f"{path}: `rhyme` must be a mapping")
    _check_keys(rhyme_raw, _RHYME_KEYS, path, "rhyme")
    if "schemes" in rhyme_raw and rhyme_raw["schemes"] is not None:
        schemes_raw = rhyme_raw["schemes"]
    else:
        schemes_raw = []
    if not isinstance(schemes_raw, (list, tuple)):
        raise FormError(f"{path}: `rhyme.schemes` must be a list of strings")
    schemes: list[str] = []
    for scheme in schemes_raw:
        if not isinstance(scheme, str):
            raise FormError(f"{path}: `rhyme.schemes` must be a list of strings")
        norm = scheme.replace(" ", "").upper()
        if len(norm) < 2 or any(c not in _SCHEME_LETTERS for c in norm):
            raise FormError(
                f"{path}: rhyme scheme {scheme!r} must use letters A-Z and have at "
                f"least two lines"
            )
        schemes.append(norm)
    if len({len(s) for s in schemes}) > 1:
        raise FormError(f"{path}: `rhyme.schemes` must all be the same length")

    block_size = len(schemes[0]) if schemes else 0
    if block_size:
        for size, _, _ in stanza_counts:
            if size % block_size != 0:
                raise FormError(
                    f"{path}: stanza length {size} is not a multiple of the "
                    f"rhyme scheme length {block_size} (check `stanza` and "
                    f"`rhyme.schemes`)"
                )

    return Form(
        name=name,
        title=title,
        description=description,
        stanza_counts=tuple(stanza_counts),
        syllables=syllables,
        slack=slack,
        tolerance=tolerance,
        beats=beats,
        beat_tolerance=beat_tolerance,
        iambic=iambic,
        advice=advice,
        short_line_every=short_line_every,
        short_line_syllables=short_line_syllables,
        rhyme_schemes=tuple(schemes),
    )


def merge_overrides(raw: dict, overrides: dict) -> dict:
    """Return a copy of `raw` with `overrides` merged one level inside each section."""
    merged = copy.deepcopy(raw)
    for key, value in (overrides or {}).items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = {**merged[key], **copy.deepcopy(value)}
        else:
            merged[key] = copy.deepcopy(value)
    return merged


def load_form(path: Path, overrides: dict | None = None) -> Form:
    path = Path(path)
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise FormError(f"{path}: cannot read form file: {exc}") from exc
    try:
        raw = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise FormError(f"{path}: form is not valid YAML ({exc})") from exc
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise FormError(f"{path}: form must be a YAML mapping")
    if overrides:
        raw = merge_overrides(raw, overrides)
    return _build_form(path, raw)


def template_names() -> list[str]:
    if not FORM_DIR.is_dir():
        return []
    return sorted(p.stem for p in FORM_DIR.glob("*.yaml"))


def default_form_name() -> str:
    return "common-meter"


def find_form(spec: str, overrides: dict | None = None) -> Form:
    text = str(spec)
    if text.endswith((".yaml", ".yml")):
        path = Path(text)
        if not path.is_file():
            raise FormError(f"form file not found: {text}")
        return load_form(path, overrides)
    path = FORM_DIR / f"{text}.yaml"
    if not path.is_file():
        names = ", ".join(template_names()) or "none"
        raise FormError(f"unknown form {text!r}; available forms: {names}")
    return load_form(path, overrides)


def resolve_form(
    cli_spec: str | None,
    poem_form: str | None,
    poem_meter: str | None,
    overrides: dict | None = None,
) -> Form:
    spec = cli_spec or poem_form
    if spec:
        return find_form(spec, overrides)
    if poem_meter and "ballad" in poem_meter.lower():
        return find_form("ballad-meter", overrides)
    return find_form(default_form_name(), overrides)


def size_word(size: int, digits: bool = False) -> str:
    if digits or size not in _NUMBER_WORDS:
        return str(size)
    return _NUMBER_WORDS[size]


def stanza_requirement_text(form: Form, digits: bool = False) -> str:
    parts: list[str] = []
    for size, lo, hi in form.stanza_counts:
        label = size_word(size, digits)
        if lo == hi == 0:
            parts.append(f"{label}-line stanzas")
        elif lo == hi:
            noun = "stanza" if lo == 1 else "stanzas"
            parts.append(f"{lo} {label}-line {noun}")
        else:
            parts.append(f"{lo}–{hi} {label}-line stanzas")
    return " or ".join(parts) if parts else "stanzas"


def rhyme_scheme_pairs(
    schemes: tuple[str, ...],
) -> tuple[tuple[tuple[int, int], str], ...]:
    """Pairs of line positions in a rhyme block that share a letter in at least
    one scheme, classified required (shared in every scheme) or advisory (shared
    in some schemes only)."""
    if not schemes:
        return ()
    seen: dict[tuple[int, int], set[str]] = {}
    for scheme in schemes:
        groups: dict[str, list[int]] = {}
        for i, letter in enumerate(scheme):
            groups.setdefault(letter, []).append(i)
        for idxs in groups.values():
            if len(idxs) > 1:
                first = idxs[0]
                for other in idxs[1:]:
                    seen.setdefault((first, other), set()).add(scheme)
    pairs: list[tuple[tuple[int, int], str]] = []
    for pair in sorted(seen):
        kind = "required" if len(seen[pair]) == len(schemes) else "advisory"
        pairs.append((pair, kind))
    return tuple(pairs)


def advisory_scheme_names(
    schemes: tuple[str, ...], i: int, j: int
) -> tuple[str, str]:
    """(free_scheme, strict_scheme): the first scheme whose letters at i and j
    differ, and the first whose letters match."""
    free = strict = ""
    for scheme in schemes:
        if not free and scheme[i] != scheme[j]:
            free = scheme
        if not strict and scheme[i] == scheme[j]:
            strict = scheme
    return free, strict
