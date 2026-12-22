#!/usr/bin/env python3
"""Grade a poem assignment: length, meter, rhyme, spelling, grammar.

    python grade_poem.py poem.txt [--form SPEC] [--list-forms] [--lang en-US]
                                  [--ignore-rule RULE ...] [--ignore-word WORD ...]
                                  [--no-language-tool] [--json PATH]
                                  [--sheet PATH [--review]] [-o PATH]

Grading uses a form: a small YAML file with the stanza shape, the meter targets,
and the rhyme schemes. `--form sonnet` picks a template from form_templates/,
`--form path/to/file.yaml` uses any file, and a poem's frontmatter may name a
form (`form: sonnet`) and override a few fields (`overrides:`). With no form
named, the poem's legacy `meter:` field is honoured and otherwise common meter
is used. `--list-forms` shows the templates.

Checks:
  * length    the stanza shape and count the form asks for
  * meter     the form's syllable targets (with its slack and tolerance) or
              strong-beat targets for accentual verse; stress mismatches are
              warnings only
  * rhyme     the rhyme schemes the form accepts, checked in blocks
  * language  spelling and grammar via a local LanguageTool server; missing
              end-of-line punctuation and capitalized line starts are allowed

--sheet writes a student-facing PDF: each poem line is merged with its scansion
(stressed syllables bold, feet divided by |) and plain-language notes sit under
the lines, with a summary at the end.

Requires: prosodic, language-tool-python, PyYAML, espeak-ng (for Prosodic),
Java 17+ (for LanguageTool).
"""

from __future__ import annotations

import argparse
import bisect
import json
import re
import sys
import warnings
from collections import Counter
from dataclasses import asdict, dataclass, replace
from functools import cache
from pathlib import Path
from typing import Literal

import forms

# ───────────────────────────── CONFIG ─────────────────────────────

_MARKDOWN_HEADER_RE = re.compile(r"^#{1,6}\s")
_ITALIC_NOTE_RE = re.compile(r"^\*[^*].*\*$")
_WORD_RE = re.compile(r"[^\W\d_]+(?:['’][^\W\d_]+)*")

# LanguageTool rule IDs ignored by default (whitespace / typographic noise)
DEFAULT_IGNORE_RULES = frozenset({
    "EN_COMPOUNDS",
    "WHITESPACE_RULE",
    "SENTENCE_WHITESPACE",
    "COMMA_PARENTHESIS_WHITESPACE",
    "DOUBLE_PUNCTUATION",
    "EN_QUOTES",
    "DASH_RULE",
    # style rules that do not fit poem assignments
    "ENGLISH_WORD_REPEAT_BEGINNING_RULE",
})

# Words LanguageTool flags that are expected in this corpus (names and archaic forms)
DEFAULT_IGNORE_WORDS = frozenset({
    # biblical names
    "bildad",
    "eliphaz",
    "zophar",
    "elihu",
    "naamathite",
    # archaic / literary forms
    "judgement",
    "blest",
    "maketh",
    "rebuketh",
    "layeth",
    "thinkest",
    "knowest",
    # classical names and literary forms from the class corpus
    "scrooge",
    "erst",
    "agonistes",
    "dalila",
    "demodokos",
    "hephaistos",
    "telemachos",
    "antinoös",
    "xenios",
    "ut-napishtim",
    "napishtim",
})

# Words absent from Prosodic's bundled dictionary whose generated pronunciations
# were reviewed and accepted, so they do not trigger guessed-pronunciation warnings.
# Elided forms stay here only: LanguageTool still reports them as poetic elisions.
REVIEWED_PRONUNCIATIONS = frozenset({
    "wouldst",
    "thyself",
    "knowest",
    "thinkest",
    "layeth",
    "rebuketh",
    "maketh",
    "beseech",
    "morn",
    "bildad",
    "eliphaz",
    "zophar",
    "naamathite",
    "sheol",
    "redeemer",
    "chastisement",
    "suff'rings",
    "send'st",
    "giv'st",
    "dissolv'd",
    "surcharg'd",
})

# LanguageTool categories that make a non-spelling match an error rather than a warning
ERROR_CATEGORIES = frozenset({"GRAMMAR", "TYPOS", "CONFUSED_WORDS"})
ERROR_RULES = frozenset({"ENGLISH_WORD_REPEAT_RULE"})

# ───────────────────────────── MODEL ─────────────────────────────


@dataclass(frozen=True)
class Span:
    lineno: int
    start: int  # 0-based column offset within the line
    end: int  # exclusive
    label: str = ""
    primary: bool = True


@dataclass(frozen=True)
class Diagnostic:
    severity: Literal["error", "warning"]
    code: str  # e.g. "meter:near-miss", "rhyme:incorrect", "spelling", "grammar"
    message: str  # headline
    friendly: str = ""  # plain-language version for the student sheet
    spans: tuple[Span, ...] = ()
    notes: tuple[str, ...] = ()
    helps: tuple[str, ...] = ()
    lineno: int = 0  # primary line in the source file; 0 = whole poem
    stanza: int | None = None
    stanza_line: int | None = None


def _quote(word: str) -> str:
    return f"\u201c{word}\u201d"


@dataclass(frozen=True)
class PoemLine:
    lineno: int
    text: str
    stanza: int  # 1-based stanza/block number
    stanza_line: int  # 1-based line position within the stanza


@dataclass
class Poem:
    path: Path
    stanzas: list[list[PoemLine]]
    title: str | None = None
    author: str | None = None
    notes: list[str] | None = None
    meter: str | None = None
    form: str | None = None
    overrides: dict | None = None

    @property
    def lines(self) -> list[PoemLine]:
        return [ln for st in self.stanzas for ln in st]


def stanza_note(line: PoemLine) -> str:
    return f"stanza {line.stanza}, line {line.stanza_line}"


def whole_line_span(line: PoemLine, label: str = "") -> Span:
    return Span(line.lineno, 0, len(line.text), label)


# ───────────────────────────── READING ─────────────────────────────


def read_poem(path: Path) -> Poem:
    raw_lines = path.read_text(encoding="utf-8-sig").splitlines()
    notes: list[str] = []
    title = author = meter = form = None
    overrides = None
    start = 0

    if raw_lines and raw_lines[0].strip() == "---":
        end = next(
            (i for i in range(1, len(raw_lines)) if raw_lines[i].strip() in ("---", "...")),
            None,
        )
        if end is not None:
            block = "\n".join(raw_lines[1:end])
            start = end + 1
            if block.strip():
                try:
                    import yaml  # noqa: PLC0415

                    data = yaml.safe_load(block)
                except Exception as exc:  # malformed YAML is skipped, not fatal
                    notes.append(f"Frontmatter is not valid YAML ({exc.__class__.__name__}); skipped.")
                else:
                    if isinstance(data, dict):
                        if data.get("title") not in (None, ""):
                            title = str(data["title"])
                        if data.get("author") not in (None, ""):
                            author = str(data["author"])
                        if data.get("meter") not in (None, ""):
                            meter = str(data["meter"])
                        if data.get("form") not in (None, ""):
                            form = str(data["form"])
                        if data.get("overrides") not in (None, ""):
                            if isinstance(data["overrides"], dict):
                                overrides = data["overrides"]
                            else:
                                notes.append(
                                    "Frontmatter overrides is not a YAML mapping; skipped."
                                )
                    elif data is not None:
                        notes.append("Frontmatter is not a YAML mapping; skipped.")

    blocks: list[list[tuple[int, str]]] = []
    cur: list[tuple[int, str]] = []
    for i in range(start, len(raw_lines)):
        text = raw_lines[i].strip()
        if not text:
            if cur:
                blocks.append(cur)
                cur = []
        elif _MARKDOWN_HEADER_RE.match(text):
            continue  # Markdown headers are not poem content
        elif _ITALIC_NOTE_RE.match(text):
            continue  # Italicized editorial notes are not poem content
        else:
            cur.append((i + 1, text))
    if cur:
        blocks.append(cur)

    stanzas = [
        [PoemLine(no, text, bi, pi) for pi, (no, text) in enumerate(block, start=1)]
        for bi, block in enumerate(blocks, start=1)
    ]
    return Poem(path, stanzas, title, author, notes, meter, form, overrides)


# ───────────────────────────── LENGTH ─────────────────────────────


@dataclass
class LengthResult:
    passed: bool
    summary: str
    diagnostics: list[Diagnostic]


def _plural(n: int, singular: str, plural: str | None = None) -> str:
    return singular if n == 1 else (plural or singular + "s")


def _join_or(items: list[str]) -> str:
    if len(items) <= 1:
        return "".join(items)
    if len(items) == 2:
        return f"{items[0]} or {items[1]}"
    return ", ".join(items[:-1]) + ", or " + items[-1]


def grade_length(poem: Poem, form: forms.Form) -> LengthResult:
    blocks = poem.stanzas
    if not blocks:
        diag = Diagnostic(
            "error", "length", "no stanzas found",
            "No poem text was found; separate each stanza with a blank line.",
            lineno=0,
            helps=("add poem stanzas separated by blank lines",),
        )
        return LengthResult(False, "FAIL — no stanzas found", [diag])

    allowed_sizes = [size for size, _, _ in form.stanza_counts]
    allowed_text = forms.stanza_requirement_text(form)
    allowed_digits = forms.stanza_requirement_text(form, digits=True)
    size_digits = _join_or([str(size) for size in allowed_sizes])
    size_words = _join_or([forms.size_word(size) for size in allowed_sizes])

    diagnostics: list[Diagnostic] = []
    for st in blocks:
        if form.stanza_count_range(len(st)) is None:
            first = st[0]
            diagnostics.append(Diagnostic(
                "error", "length",
                f"stanza has {len(st)} lines; expected {size_digits}",
                f"Stanza {first.stanza} has {len(st)} lines; this form asks for {size_words}.",
                spans=(whole_line_span(first, f"stanza has {len(st)} lines"),),
                notes=(stanza_note(first),),
                helps=(f"use {allowed_text}",),
                lineno=first.lineno, stanza=first.stanza, stanza_line=first.stanza_line,
            ))

    valid = [st for st in blocks if form.stanza_count_range(len(st)) is not None]
    sizes = Counter(len(st) for st in valid)
    passed = not diagnostics and bool(valid)

    if valid and len(sizes) > 1:
        passed = False
        shape = ", ".join(
            f"{sizes[s]} {_plural(sizes[s], f'{s}-line stanza')}" for s in sorted(sizes)
        )
        mixed_sizes = _join_or([f"{s}-line" for s in sorted(sizes)])
        mixed_help = _join_or([
            f"all {s}-line stanzas" + (f" ({lo}–{hi})" if lo != hi or lo else "")
            for s, lo, hi in form.stanza_counts
        ])
        diagnostics.append(Diagnostic(
            "error", "length",
            f"mixed stanza lengths ({shape})",
            f"The poem mixes {mixed_sizes} stanzas ({shape}); use one shape throughout.",
            notes=(f"found {shape}",),
            helps=(f"use {mixed_help}",),
            lineno=0,
        ))
    elif len(sizes) == 1:
        size, count = next(iter(sizes.items()))
        rng = form.stanza_count_range(size)
        if rng is not None:
            lo, hi = rng
            if (lo, hi) != (0, 0) and not lo <= count <= hi:
                passed = False
                expected = f"{lo}–{hi}" if lo != hi else str(lo)
                asks = f"{lo} to {hi}" if lo != hi else str(lo)
                diagnostics.append(Diagnostic(
                    "error", "length",
                    f"found {count} {_plural(count, f'{size}-line stanza')}; expected {expected}",
                    f"The poem has {count} {size}-line "
                    f"{_plural(count, 'stanza')}; the assignment asks for {asks}.",
                    helps=(f"use {allowed_text}",),
                    lineno=0,
                ))

    total = Counter(len(st) for st in blocks)
    shape = ", ".join(
        f"{total[s]} {_plural(total[s], f'{s}-line stanza')}" for s in sorted(total)
    )
    if passed:
        size = next(iter(sizes))
        summary = f"PASS — {total[size]} {_plural(total[size], f'{size}-line stanza')}"
    else:
        summary = f"FAIL — found {shape}; expected {allowed_digits}"
    return LengthResult(passed, summary, diagnostics)


# ───────────────────────────── PROSODIC ─────────────────────────────


def load_prosodic():
    warnings.filterwarnings("ignore")
    import prosodic  # noqa: PLC0415

    try:
        from logmap import logmap  # noqa: PLC0415

        logmap.disable()  # Prosodic logs parser warnings (e.g. over-long lines) through logmap
    except Exception:
        pass
    return prosodic


@cache
def dictionary_keys() -> frozenset[str]:
    """Word keys in Prosodic's bundled English dictionary (the TTS cache is excluded:
    guessed pronunciations get cached and relabelled 'dict' on the next run)."""
    import prosodic  # noqa: PLC0415

    try:
        from prosodic.langs.langs import Language  # noqa: PLC0415

        path = Language("en").path_token2ipa
    except Exception:
        path = Path(prosodic.__file__).parent / "langs" / "english" / "english.tsv"
    try:
        with open(path, encoding="utf-8") as f:
            return frozenset(ln.split("\t", 1)[0].lower() for ln in f if "\t" in ln)
    except OSError:
        return frozenset()


_EDGE_PUNCT = "\"'“”‘’()[]{}.,;:!?—–-…"


def word_key(raw: str) -> str:
    return raw.strip().strip(_EDGE_PUNCT).lower().replace("’", "'")


def is_known_word(word: str) -> bool:
    keys = dictionary_keys()
    if not keys:  # private API unavailable: don't claim every word is guessed
        return True
    w = word_key(word)
    return (
        not w
        or w in keys
        or w.rstrip("'") in keys
        or w in REVIEWED_PRONUNCIATIONS
        or w.removesuffix("'s") in REVIEWED_PRONUNCIATIONS
    )


@dataclass(frozen=True)
class ScansionSyllable:
    text: str
    stressed: bool
    word: int  # syllables sharing a word number belong to the same word
    start: int = -1  # 0-based character offsets in the poem line
    end: int = -1


@dataclass(frozen=True)
class ScansionFoot:
    label: str
    syllables: tuple[ScansionSyllable, ...]


@dataclass(frozen=True)
class Scansion:
    feet: tuple[ScansionFoot, ...]


@dataclass
class MeterLine:
    verdict: str  # ok | ambiguous | near-miss | incorrect | stress
    diagnostic: Diagnostic | None = None
    scansion: Scansion | None = None


def segment_feet(flags: list[bool]) -> list[tuple[str, tuple[int, ...]]]:
    """Greedily split syllables into feet from stress flags (True = stressed)."""
    feet: list[tuple[str, tuple[int, ...]]] = []
    i = 0
    n = len(flags)
    while i < n:
        if i + 2 < n and not flags[i] and not flags[i + 1] and flags[i + 2]:
            label, size = "anapest", 3
        elif i + 1 < n and not flags[i] and flags[i + 1]:
            label, size = "iamb", 2
        elif i + 2 < n and flags[i] and not flags[i + 1] and not flags[i + 2]:
            label, size = "dactyl", 3
        elif i + 1 < n and flags[i] and not flags[i + 1]:
            label, size = "trochee", 2
        elif i + 1 < n and flags[i] and flags[i + 1]:
            label, size = "spondee", 2
        elif i + 1 < n:
            label, size = "pyrrhic", 2
        else:
            label, size = "bare", 1
        feet.append((label, tuple(range(i, i + size))))
        i += size
    return feet


def _token_spans(line_text: str, tokens: list) -> list[tuple[int, int] | None]:
    """Locate each word token in the poem line. Edge quotes/apostrophes can sit
    in the token without belonging to the line's word regex (e.g. `'Tis`,
    `callin'`), so matches are allowed to extend slightly beyond the word."""
    if not line_text:
        return [None] * len(tokens)
    norm_line = line_text.lower().replace("’", "'")
    words = list(_WORD_RE.finditer(line_text))
    spans: list[tuple[int, int] | None] = []
    word_idx = 0
    cursor = 0
    for wt in tokens:
        joined = "".join(s.txt for s in wt.wordform.syllables)
        norm_joined = joined.lower().replace("’", "'")
        span: tuple[int, int] | None = None
        if norm_joined and word_idx < len(words):
            m = words[word_idx]
            start = max(cursor, m.start() - 2)
            end = min(len(norm_line), m.end() + 2)
            local = norm_line[start:end]
            p = local.find(norm_joined)
            while p != -1:
                abs_p = start + p
                if abs_p <= m.start() and abs_p + len(norm_joined) >= m.end():
                    span = (abs_p, abs_p + len(norm_joined))
                    break
                p = local.find(norm_joined, p + 1)
            if span is not None:
                word_idx += 1
                cursor = max(cursor, span[1])
                spans.append(span)
                continue
        if norm_joined:
            p = norm_line.find(norm_joined, cursor)
            if p != -1:
                span = (p, p + len(norm_joined))
                cursor = span[1]
                while word_idx < len(words) and words[word_idx].end() <= span[1]:
                    word_idx += 1
        if span is None and word_idx < len(words):
            m = words[word_idx]
            span = (m.start(), m.end())
            word_idx += 1
            cursor = max(cursor, m.end())
        spans.append(span)
    return spans


def scansion_of(pline, line_text: str = "") -> Scansion | None:
    """Own scansion: word-level Prosodic stresses, segmented greedily into feet.
    Syllables carry character offsets into the poem line for the merged sheet."""
    if pline is None:
        return None
    tokens = [
        wt for wt in pline.wordtokens
        if not wt.is_punc and wt.has_wordform and wt.wordform is not None
    ]
    tokens = [wt for wt in tokens if wt.wordform.syllables]
    if not tokens:
        return None
    spans = _token_spans(line_text, tokens) if line_text else [None] * len(tokens)
    syllables: list[ScansionSyllable] = []
    for word_i, (wt, span) in enumerate(zip(tokens, spans, strict=True)):
        cursor = span[0] if span is not None else -1
        for s in wt.wordform.syllables:
            if not s.txt:
                continue
            start = cursor
            end = cursor + len(s.txt) if cursor >= 0 else -1
            if span is not None:
                end = min(end, span[1])
                cursor = end
            syllables.append(ScansionSyllable(
                s.txt,
                s.stress in ("P", "S"),
                word_i,
                start,
                end,
            ))
    if not syllables:
        return None
    feet = tuple(
        ScansionFoot(label, tuple(syllables[i] for i in indices))
        for label, indices in segment_feet([s.stressed for s in syllables])
    )
    return Scansion(feet)


def stressed_syllable_count(scansion: Scansion | None) -> int:
    """Strong beats in a line: syllables whose own word stress is primary or secondary."""
    if scansion is None:
        return 0
    return sum(1 for foot in scansion.feet for syl in foot.syllables if syl.stressed)


def scansion_text(scansion: Scansion | None) -> str:
    if scansion is None:
        return ""
    feet = []
    for foot in scansion.feet:
        parts = [
            syl.text.upper() if syl.stressed else syl.text.lower()
            for syl in foot.syllables
            if syl.text
        ]
        if parts:
            feet.append(" ".join(parts))
    return " | ".join(feet)


def parse_prosodic(prosodic, texts: list[str]) -> list:
    """Parse lines with Prosodic, falling back to one Text per line if line counts drift."""
    if not texts:
        return []
    try:
        text = prosodic.Text("\n".join(texts))
        text.parse()
        plines = list(text.lines)
        if len(plines) == len(texts):
            return plines
    except Exception:
        pass
    out: list = [None] * len(texts)
    for i, txt in enumerate(texts):
        try:
            one = prosodic.Text(txt)
            one.parse()
            lines = list(one.lines)
            if lines:
                out[i] = lines[0]
        except Exception:
            out[i] = None
    return out


def syllable_profile(line) -> tuple[list[int], list[str], list[tuple[str, list[int]]]]:
    """All syllable totals reachable through pronunciation variants, guessed words, and
    the words whose variant count differs."""
    counts = {0}
    guessed: list[str] = []
    varying: list[tuple[str, list[int]]] = []
    for wt in line.wordtokens:
        if wt.is_punc or not wt.has_wordform:
            continue
        forms = wt.wordforms
        if not forms:
            continue
        wcounts = sorted({f.num_sylls for f in forms})
        if len(wcounts) > 1:
            varying.append((word_key(forms[0].txt), wcounts))
        counts = {a + b for a in counts for b in wcounts}
        word = word_key(forms[0].txt)
        if word and not is_known_word(word) and word not in guessed:
            guessed.append(word)
    return sorted(counts), guessed, varying


def _stress_label(scansion: Scansion) -> str:
    counts = Counter(foot.label for foot in scansion.feet)
    candidates = [
        (counts[label], label)
        for label in ("trochee", "dactyl", "anapest")
        if counts[label]
    ]
    if not candidates:
        return "non-iambic"
    best = max(count for count, _ in candidates)
    top = [label for count, label in candidates if count == best]
    if len(top) != 1:
        return "non-iambic"
    return {
        "trochee": "trochaic",
        "dactyl": "dactylic",
        "anapest": "anapestic",
    }[top[0]]


def _stress_warning(scansion: Scansion | None) -> str | None:
    """Return the line's stress label when its own word stresses clash with the meter."""
    if scansion is None:
        return None
    counts = Counter(foot.label for foot in scansion.feet)
    reversed_feet = counts["trochee"]
    non_iambic = counts["trochee"] + counts["dactyl"] + counts["anapest"]
    if reversed_feet >= 2 or non_iambic > counts["iamb"]:
        return _stress_label(scansion)
    return None


def judge_meter_line(
    pline,
    poem_line: PoemLine,
    target: int | None,
    *,
    form: forms.Form,
) -> MeterLine:
    sc = scansion_of(pline, poem_line.text)

    def make(
        verdict: str,
        code: str,
        severity: str,
        message: str,
        label: str,
        *,
        friendly: str,
        notes: tuple[str, ...] = (),
        helps: tuple[str, ...] = (),
    ) -> MeterLine:
        diag = Diagnostic(
            severity, code, message,
            friendly=friendly,
            spans=(whole_line_span(poem_line, label),),
            notes=(stanza_note(poem_line), *notes),
            helps=helps,
            lineno=poem_line.lineno,
            stanza=poem_line.stanza,
            stanza_line=poem_line.stanza_line,
        )
        return MeterLine(verdict, diag, sc)

    if pline is None:
        return make(
            "incorrect", "meter:incorrect", "error",
            "line could not be parsed", "could not parse line",
            friendly="This line could not be scanned.",
        )

    counts, guessed, varying = syllable_profile(pline)
    bp = pline.best_parse
    if bp is None:
        note = f"syllables: {'/'.join(map(str, counts))}"
        if target is not None:
            note += f"; expected {target}"
        return make(
            "incorrect", "meter:incorrect", "error",
            "line could not be parsed", "could not parse line",
            friendly="This line could not be scanned; it may be too long or too irregular.",
            notes=(note,),
        )
    scansion_help = (
        (f"scansion: {scansion_text(sc)}",)
        if sc is not None and scansion_text(sc) else ()
    )

    def beat_mismatch() -> MeterLine | None:
        beat_target = form.beat_target(poem_line.stanza_line)
        if beat_target is None:
            return None
        count = stressed_syllable_count(sc)
        if abs(count - beat_target) <= form.beat_tolerance:
            return None
        label = f"{count} strong beats; expected {beat_target}"
        return make(
            "near-miss", "meter:beats", "warning",
            label, label,
            friendly=f"This line has {count} strong beats; the form asks for "
                     f"{beat_target} here.",
            notes=(f"beats: {count}",),
            helps=scansion_help,
        )

    beat_result = beat_mismatch()
    if target is None:
        return beat_result or MeterLine("ok", None, sc)

    def attach_beat(result: MeterLine) -> MeterLine:
        """Keep the beat mismatch visible when the syllable check also found something."""
        if beat_result is None or result.diagnostic is None:
            return result
        beat_target = form.beat_target(poem_line.stanza_line)
        count = stressed_syllable_count(sc)
        note = f"also {count} strong beats; expected {beat_target}"
        diag = replace(result.diagnostic, notes=(*result.diagnostic.notes, note))
        return MeterLine(result.verdict, diag, result.scansion)

    if target in counts:
        if len(counts) > 1:
            detail = "; ".join(
                f"`{w}` ({'/'.join(map(str, cs))} syllables)" for w, cs in varying
            )
            readings = "; ".join(
                f"{_quote(w)} can be read with {' or '.join(map(str, cs))} syllables"
                for w, cs in varying
            )
            return attach_beat(make(
                "ambiguous", "meter:ambiguous", "warning",
                "syllable count is uncertain",
                f"{'/'.join(map(str, counts))} syllables; target {target}",
                friendly=f"The syllable count depends on pronunciation: {readings}; "
                         f"the meter expects {target} on this line.",
                notes=(f"alternative pronunciations: {detail}",),
                helps=scansion_help,
            ))
        if guessed:
            names = ", ".join(f"`{w}`" for w in guessed)
            quoted = ", ".join(_quote(w) for w in guessed)
            return attach_beat(make(
                "ambiguous", "meter:ambiguous", "warning",
                "pronunciation depends on an estimated word",
                f"{target} syllables; pronunciation guessed",
                friendly=f"The scanner had to estimate the pronunciation of {quoted}; "
                         f"check that this line really has {target} syllables.",
                notes=(f"guessed words: {names} (not in Prosodic's dictionary)",),
                helps=scansion_help,
            ))

        stress_label = _stress_warning(sc) if form.iambic else None
        if stress_label is not None:
            labels = [ft.label for ft in sc.feet]
            notes = (
                f"{target} syllables",
                "feet: " + " | ".join(labels),
            )
            return attach_beat(make(
                "stress", "meter:stress", "warning",
                "unexpected metrical pattern",
                f"reads as {stress_label}",
                friendly=f"The stresses don't seem to match the meter (this line reads naturally as "
                         f"{stress_label}); {form.advice}",
                notes=notes,
                helps=scansion_help,
            ))
        if beat_result is not None:
            return beat_result
        return MeterLine("ok", None, sc)

    nearest = min(counts, key=lambda c: (abs(c - target), c))
    off = abs(nearest - target)
    if form.short_line_ok(poem_line.stanza_line, counts):
        return beat_result or MeterLine("ok", None, sc)
    if off <= form.slack:
        return beat_result or MeterLine("ok", None, sc)
    counts_str = "/".join(map(str, counts))
    label = f"{counts_str} syllables; expected {target}"
    notes = (f"off by {off}; target is {target} syllables for this line position",)
    if off <= form.slack + form.tolerance:
        return attach_beat(make(
            "near-miss", "meter:near-miss", "warning",
            "syllable count is off", label,
            friendly=f"This line has {counts_str} syllables; the meter wants {target} here.",
            notes=notes, helps=scansion_help,
        ))
    return attach_beat(make(
        "incorrect", "meter:incorrect", "error",
        "line does not fit the meter", label,
        friendly=f"This line has {counts_str} syllables; the meter wants {target} here "
                 f"(off by {off}).",
        notes=notes, helps=scansion_help,
    ))


def grade_meter(
    prosodic_lines: list,
    poem_lines: list[PoemLine],
    form: forms.Form,
) -> list[MeterLine]:
    results: list[MeterLine] = []
    for pline, poem_line in zip(prosodic_lines, poem_lines, strict=True):
        target = form.syllable_target(poem_line.stanza_line)
        results.append(judge_meter_line(pline, poem_line, target, form=form))
    return results


# ── rhyme ──

# Prosodic's own WordForm.rime leaves part of a consonant-cluster onset in the rime
# ("street" -> "tiːt", "way" -> "weɪ"), which turns perfect rhymes like
# street/sweet and way/day into misses or slants. Rime extraction below starts at the
# vowel of the last stressed syllable instead; only the IPA transcriptions come from
# Prosodic.
VOWELS = frozenset("aeiouæɑɒɔəɛɜɝɚɐɪʊʌøœɨʉɯɤɘɵ")
_REDUCED_VOWELS = frozenset("əɐ")
# Prosodic's dictionary spells affricates as ligatures (ʧ, ʤ) while the espeak
# pronunciations guessed for words outside the dictionary spell them as digraphs
# (tʃ, dʒ). Without folding them, "speech" (ʧ) and a guessed "beseech" (tʃ) end
# on different codas and a perfect rhyme is reported as assonance.
_STRIP = str.maketrans(
    {c: None for c in "'ˈ`ˌːˑ\u0329\u032f\u0361‿."}
    | {"ɹ": "r", "ɡ": "g", "ɫ": "l"}
    | {"ʧ": "tʃ", "ʤ": "dʒ", "ʦ": "ts", "ʣ": "dz", "ʨ": "tɕ", "ʥ": "dʑ"}
)


def _syllable_vowel(ipa: str) -> str:
    """The vowel letter of a syllable's IPA, or "" when there is none."""
    for ch in ipa.translate(_STRIP):
        if ch in VOWELS:
            return ch
    return ""


def rime_of(syllables: list[str]) -> str:
    """The rhyme part of a word: from its last prominent full vowel to the end.

    Prosodic marks a reduced prefix as primary-stressed in some entries
    ("upright" -> "'ə + `praɪt"), which would start the rime a syllable too
    early and invent a second rhyme. A primary stress on a reduced vowel
    therefore defers to the last later full-vowel syllable; secondary stress
    is only used when there is no primary stress at all."""
    primary = [i for i, s in enumerate(syllables) if s and s[0] in "'ˈ"]
    start = None
    for i in reversed(primary):
        if _syllable_vowel(syllables[i]) not in _REDUCED_VOWELS:
            start = i
            break
    if start is None and primary:
        later = [
            i for i in range(primary[-1] + 1, len(syllables))
            if syllables[i]
            and syllables[i][0] in "'ˈ`ˌ"
            and _syllable_vowel(syllables[i]) not in _REDUCED_VOWELS
        ]
        start = later[-1] if later else primary[-1]
    if start is None:
        secondary = [i for i, s in enumerate(syllables) if s and s[0] in "`ˌ"]
        start = secondary[-1] if secondary else max(len(syllables) - 1, 0)
    tail = "".join(syllables[start:]).translate(_STRIP)
    k = next((j for j, c in enumerate(tail) if c in VOWELS), None)
    return tail[k:] if k is not None else tail


def split_rime(rime: str) -> tuple[str, str]:
    i = 0
    while i < len(rime) and rime[i] in VOWELS:
        i += 1
    return rime[:i], rime[i:]


def classify_rimes(a: str, b: str) -> tuple[str | None, str]:
    """Perfect = identical rime; near = same coda with another vowel (slant) or
    same vowel with another coda (assonance)."""
    if not a or not b:
        return None, ""
    if a == b:
        return "perfect", ""
    na, ca = split_rime(a)
    nb, cb = split_rime(b)
    if not na or not nb:
        return None, ""
    if na == nb:
        return "assonance", "same vowel sound, different final consonants"
    if ca and ca == cb:
        return "slant", "same final consonants, different vowel sound"
    return None, ""


@dataclass(frozen=True)
class Ending:
    word: str
    rimes: tuple[str, ...]
    guessed: bool


def ending_of(pline) -> Ending | None:
    if pline is None:
        return None
    toks = [t for t in pline.wordtokens if not t.is_punc and t.has_wordform]
    if not toks:
        return None
    tok = toks[-1]
    word = word_key(tok.txt)
    rimes: list[str] = []
    for form in tok.wordforms:
        rime = rime_of([s.ipa for s in form.syllables])
        if rime and rime not in rimes:
            rimes.append(rime)
    guessed = bool(word) and not is_known_word(word)
    return Ending(word, tuple(rimes), guessed)


@dataclass
class PairResult:
    verdict: str  # ok | ambiguous | near-miss | incorrect
    kind: str = ""  # none | missing | identical | guessed | variants | slant | assonance | no_pronunciation
    message: str = ""


def judge_rhyme_pair(
    a: Ending | None,
    b: Ending | None,
    required: bool,
    *,
    schemes: tuple[str, ...] = (),
    positions: tuple[int, int] = (0, 0),
) -> PairResult:
    free_scheme = strict_scheme = ""
    if not required and schemes:
        free_scheme, strict_scheme = forms.advisory_scheme_names(
            schemes, positions[0], positions[1]
        )
    if a is None or b is None:
        if required:
            return PairResult("incorrect", "missing", "line has no final word to rhyme")
        return PairResult("ok")
    if not a.rimes or not b.rimes:
        return PairResult(
            "ambiguous", "no_pronunciation",
            f"no pronunciation available for `{a.word}` / `{b.word}`",
        )
    if a.word and a.word == b.word:
        if required:
            return PairResult(
                "near-miss", "identical",
                f"same end word `{a.word}` repeated (identical rhyme)",
            )
        if free_scheme:
            note = f"the rhyme group reads as {free_scheme}"
        else:
            note = "quatrain reads as ABCB"
        return PairResult(
            "ambiguous", "identical",
            f"same end word `{a.word}` repeated; {note}",
        )
    combos = [
        classify_rimes(ra, rb) for ra in a.rimes for rb in b.rimes
    ]
    kinds = {kind for kind, _ in combos}
    guessed = [e.word for e in (a, b) if e.guessed]
    if guessed:
        names = " and ".join(f"`{w}`" for w in guessed)
        return PairResult(
            "ambiguous", "guessed",
            f"pronunciation guessed for {names} (not in Prosodic's dictionary)",
        )
    if len(kinds) > 1:
        labels = ", ".join(sorted(kind or "no rhyme" for kind in kinds))
        if "perfect" in kinds:
            # one reading rhymes exactly and another does not
            return PairResult(
                "ambiguous", "mixed",
                f"pronunciation variants disagree for `{a.word}` / `{b.word}`: "
                f"one reading rhymes exactly, the other does not ({labels})",
            )
        return PairResult(
            "ambiguous", "variants",
            f"pronunciation variants give different readings ({labels}) for "
            f"`{a.word}` / `{b.word}`",
        )
    kind, why = combos[0]
    if kind == "perfect":
        return PairResult("ok")
    if kind in ("slant", "assonance"):
        if required:
            return PairResult(
                "near-miss", kind, f"`{a.word}` / `{b.word}`: {kind} rhyme ({why})"
            )
        if free_scheme and strict_scheme:
            note = f"the rhyme group may be {strict_scheme} or {free_scheme}"
        else:
            note = "quatrain may be ABAB or ABCB"
        return PairResult(
            "ambiguous", kind,
            f"`{a.word}` / `{b.word}`: {kind} rhyme ({why}); {note}",
        )
    if required:
        return PairResult("incorrect", "none", f"`{a.word}` / `{b.word}` do not rhyme")
    return PairResult("ok")


@dataclass
class RhymeGroup:
    verdict: str  # ok | ambiguous | near-miss | incorrect
    diagnostics: list[Diagnostic]


_PRIMARY_LABELS = {
    "missing": "no final word",
    "no_pronunciation": "no pronunciation",
    "identical": "identical rhyme",
    "guessed": "pronunciation guessed",
    "variants": "variants disagree",
    "mixed": "rhyme depends on pronunciation",
    "slant": "slant rhyme",
    "assonance": "assonance rhyme",
}


def end_word_span(text: str) -> tuple[int, int]:
    matches = list(_WORD_RE.finditer(text))
    if not matches:
        return 0, max(len(text), 1)
    m = matches[-1]
    return m.start(), m.end()


def _join_quoted(words: list[str]) -> str:
    quoted = [_quote(w) for w in words]
    if len(quoted) <= 1:
        return "".join(quoted)
    return ", ".join(quoted[:-1]) + " and " + quoted[-1]


def _varying_phrase(early_end: Ending | None, later_end: Ending | None) -> str:
    """Name the end words whose rhyme changes with the reading."""
    varying = [
        e.word for e in (early_end, later_end)
        if e and e.word and len(e.rimes) > 1
    ]
    if len(varying) == 2:
        return f"both end words {_join_quoted(varying)}"
    if len(varying) == 1:
        return f"the end word {_quote(varying[0])}"
    return "the end words"


def _rhyme_friendly(
    earlier: PoemLine,
    later: PoemLine,
    early_end: Ending | None,
    later_end: Ending | None,
    required: bool,
    result: PairResult,
    free_scheme: str = "",
    strict_scheme: str = "",
) -> str:
    a, b = earlier.stanza_line, later.stanza_line
    wa = early_end.word if early_end and early_end.word else None
    wb = later_end.word if later_end and later_end.word else None
    qa = _quote(wa) if wa else "the first end word"
    qb = _quote(wb) if wb else "the second end word"
    kind = result.kind
    if kind == "none" and wa and wb:
        return f"Lines {a} and {b} of this stanza should rhyme; {qa} and {qb} do not."
    if kind == "missing":
        missing, partner = (b, a) if later_end is None else (a, b)
        return f"Line {missing} has no final word to rhyme with line {partner}."
    if kind == "no_pronunciation":
        return (f"The rhyme between lines {a} and {b} could not be checked; "
                f"the pronunciation is unavailable.")
    if kind == "identical" and wa:
        if required:
            return (f"Lines {a} and {b} end on the same word {_quote(wa)}; they should really have two "
                    f"different words that rhyme.")
        return (f"Lines {a} and {b} end on the same word {_quote(wa)}; that is fine for "
                f"{free_scheme}. Change one end word only if you want proper "
                f"{strict_scheme}.")
    if kind in ("assonance", "slant") and wa and wb:
        what = ("only share the vowel sound (assonance), not the consonants after it"
                if kind == "assonance"
                else "only share the final consonants (slant rhyme), not the vowel sound")
        if required:
            return (f"Lines {a} and {b} of this stanza should rhyme exactly; "
                    f"{qa} and {qb} {what}.")
        return (f"Lines {a} and {b} may stay unrhymed ({free_scheme}) or rhyme exactly "
                f"({strict_scheme}); {qa} and {qb} {what}.")
    if kind == "guessed":
        names = _join_quoted(
            [e.word for e in (early_end, later_end) if e and e.word and e.guessed]
        ) or "an end word"
        if required:
            return (f"The pronunciation of {names} is not in the dictionary, so the rhyme "
                    f"between lines {a} and {b} is a guess; check it by ear.")
        return (f"The pronunciation of {names} is not in the dictionary, so whether lines "
                f"{a} and {b} rhyme is a guess; leaving them unrhymed ({free_scheme}) "
                f"is fine.")
    if kind == "mixed" and wa and wb:
        varies = _varying_phrase(early_end, later_end)
        if required:
            return (f"Lines {a} and {b} rhyme exactly under one reading of {varies}, "
                    f"but not under the other; check which reading you meant.")
        return (f"Lines {a} and {b} rhyme exactly under one reading of {varies} and "
                f"not under the other; if you meant {free_scheme}, leave them unrhymed.")
    if kind == "variants" and wa and wb:
        varies = _varying_phrase(early_end, later_end)
        if required:
            return (f"Lines {a} and {b} do not rhyme exactly under any reading of "
                    f"{varies}; check it by ear.")
        return (f"Lines {a} and {b} do not rhyme exactly under any reading of "
                f"{varies}; {free_scheme} is fine either way.")
    return result.message or "The end rhyme needs checking."


def _pair_diagnostic(
    q: list[PoemLine],
    ends: list[Ending | None],
    earlier_idx: int,
    later_idx: int,
    required: bool,
    result: PairResult,
    form: forms.Form,
) -> Diagnostic:
    earlier = q[earlier_idx]
    later = q[later_idx]
    early_end = ends[earlier_idx]
    free_scheme = strict_scheme = ""
    if not required:
        free_scheme, strict_scheme = forms.advisory_scheme_names(
            form.rhyme_schemes, earlier_idx, later_idx
        )
    if result.kind == "none" and early_end and early_end.word:
        primary_label = f"does not rhyme with `{early_end.word}`"
    else:
        primary_label = _PRIMARY_LABELS.get(result.kind, result.kind or "rhyme problem")

    es, ee = end_word_span(earlier.text)
    ls, le = end_word_span(later.text)
    spans = (
        Span(earlier.lineno, es, ee,
             "no final word" if early_end is None else "first rhyme word",
             primary=False),
        Span(later.lineno, ls, le, primary_label, primary=True),
    )

    notes: list[str] = [stanza_note(later)]
    if result.kind in ("slant", "assonance", "identical", "guessed", "variants",
                       "mixed", "no_pronunciation"):
        notes.append(result.message)

    if required:
        code = f"rhyme:{result.verdict}"
        severity = "error" if result.verdict == "incorrect" else "warning"
        if result.verdict == "incorrect":
            headline = "required end rhyme does not match"
            help_text = f"lines {earlier.lineno} and {later.lineno} must rhyme"
        elif result.verdict == "near-miss":
            headline = "required end rhyme is not exact"
            help_text = f"lines {earlier.lineno} and {later.lineno} must rhyme perfectly"
        else:
            headline = "required end rhyme is ambiguous"
            help_text = (
                f"lines {earlier.lineno} and {later.lineno} must rhyme; "
                f"check the end-word pronunciation"
            )
    else:
        code = "rhyme:ambiguous"
        severity = "warning"
        headline = "optional end rhyme may be intended"
        help_text = (
            f"lines {earlier.lineno} and {later.lineno} may stay unrhymed "
            f"({free_scheme}) or rhyme exactly ({strict_scheme})"
        )

    return Diagnostic(
        severity, code, headline,
        friendly=_rhyme_friendly(
            earlier, later, early_end, ends[later_idx], required, result,
            free_scheme, strict_scheme,
        ),
        spans=spans,
        notes=tuple(notes),
        helps=(help_text,),
        lineno=later.lineno,
        stanza=later.stanza,
        stanza_line=later.stanza_line,
    )


def grade_rhyme(
    poem: Poem,
    prosodic_lines: list,
    form: forms.Form,
) -> list[RhymeGroup]:
    pline_by_lineno = {ln.lineno: pl for ln, pl in zip(poem.lines, prosodic_lines, strict=True)}
    results: list[RhymeGroup] = []
    block_size = form.rhyme_block_size
    if block_size <= 0:
        return results
    pairs = forms.rhyme_scheme_pairs(form.rhyme_schemes)
    if not pairs:
        return results

    for stanza in poem.stanzas:
        if form.stanza_count_range(len(stanza)) is None:
            continue  # a length the form does not allow; the length check reports it
        for start_idx in range(0, len(stanza) - block_size + 1, block_size):
            block = stanza[start_idx:start_idx + block_size]
            ends = [ending_of(pline_by_lineno[ln.lineno]) for ln in block]
            diagnostics: list[Diagnostic] = []
            verdicts: list[tuple[str, str]] = []
            # required pairs first, then advisory, matching the report's order
            for (i, j), kind in sorted(
                pairs, key=lambda pk: (pk[1] != "required", pk[0])
            ):
                is_required = kind == "required"
                result = judge_rhyme_pair(
                    ends[i], ends[j], required=is_required,
                    schemes=form.rhyme_schemes, positions=(i, j),
                )
                verdicts.append((kind, result.verdict))
                if result.verdict != "ok":
                    diagnostics.append(
                        _pair_diagnostic(block, ends, i, j, is_required, result, form)
                    )

            if any(kind == "required" and verdict == "incorrect"
                   for kind, verdict in verdicts):
                verdict = "incorrect"
            elif any(v == "near-miss" for _, v in verdicts):
                verdict = "near-miss"
            elif any(v == "ambiguous" for _, v in verdicts):
                verdict = "ambiguous"
            else:
                verdict = "ok"
            results.append(RhymeGroup(verdict, diagnostics))

    return results


# ───────────────────────────── LANGUAGETOOL ─────────────────────────────

_CLOSING = "\"'”’)]}"


@dataclass(frozen=True)
class LineSpan:
    line: PoemLine
    start: int  # global offsets in the joined text
    end: int
    first_start: int  # first-word offsets relative to line start
    first_end: int


@dataclass(frozen=True)
class RawMatch:
    match: object
    span: LineSpan
    off_in_line: int
    length: int
    overlaps_initial: bool


def join_for_language(poem: Poem) -> tuple[str, list[LineSpan]]:
    parts: list[str] = []
    spans: list[LineSpan] = []
    pos = 0
    for bi, stanza in enumerate(poem.stanzas):
        for si, ln in enumerate(stanza):
            start = pos
            parts.append(ln.text)
            pos += len(ln.text)
            end = pos
            m = _WORD_RE.search(ln.text)
            fs, fe = (m.start(), m.end()) if m else (0, 0)
            spans.append(LineSpan(ln, start, end, fs, fe))
            if si < len(stanza) - 1:
                sep = " "  # single space: missing end-of-line punctuation is invisible
            elif bi < len(poem.stanzas) - 1:
                sep = "\n\n"  # stanza breaks stay paragraph breaks
            else:
                sep = ""
            parts.append(sep)
            pos += len(sep)
    return "".join(parts), spans


def _line_allows_lowercase(stanza: list[PoemLine], pos: int) -> bool:
    if pos == 0:
        return True
    prev = stanza[pos - 1].text.rstrip().rstrip(_CLOSING).rstrip()
    return not prev.endswith((".", "?", "!"))


def lowercase_line_starts(poem: Poem, text: str, spans: list[LineSpan]) -> str:
    chars = list(text)
    span_iter = iter(spans)
    for stanza in poem.stanzas:
        for pos, _ln in enumerate(stanza):
            sp = next(span_iter)
            if sp.first_end <= sp.first_start or not _line_allows_lowercase(stanza, pos):
                continue
            word = text[sp.start + sp.first_start: sp.start + sp.first_end]
            if word == "I" or word.startswith(("I'", "I’")):
                continue
            lowered = word.lower()
            if len(lowered) != len(word):
                continue
            chars[sp.start + sp.first_start: sp.start + sp.first_end] = list(lowered)
    return "".join(chars)


def _is_spelling_rule(rule_id: str) -> bool:
    return "SPELL" in rule_id or rule_id.startswith(("MORFOLOGIK", "HUNSPELL"))


def _word_containing(line: str, off: int, length: int) -> tuple[int, int, str] | None:
    for m in _WORD_RE.finditer(line):
        if m.start() <= off and off + length <= m.end():
            return m.start(), m.end(), m.group()
    return None


def _elision_word(line: str, off: int, length: int) -> tuple[int, int, str] | None:
    """Return the whole word when the match is a fragment beside an intra-word apostrophe
    (LanguageTool splits `suff'rings` -> flags `suff`), with at least two letters on the
    far side of that apostrophe. One-letter possessive suffixes don't qualify."""
    info = _word_containing(line, off, length)
    if info is None:
        return None
    ws, we, word = info
    if "'" not in word and "’" not in word:
        return None
    rel_off = off - ws
    for i, ch in enumerate(word):
        if ch not in "'’":
            continue
        if rel_off + length <= i:  # match sits left of this apostrophe
            side = word[i + 1:]
        elif rel_off >= i + 1:  # match sits right of this apostrophe
            side = word[:i]
        else:
            continue
        letters = [c for c in side if c.isalpha()]
        if len(letters) >= 2:
            return ws, we, word
        # A single letter can be an elision (Heav'n, o'er) but not the
        # possessive suffix -'s (Recieved's is a misspelled possessive).
        if len(letters) == 1 and letters[0].lower() != "s":
            return ws, we, word
    return None


def _normalize_word(word: str) -> str:
    return word.strip().lower().replace("’", "'")


def _is_ignored_word(
    line: str, off: int, length: int, ignore_words: frozenset[str]
) -> bool:
    if not ignore_words:
        return False
    candidates = {_normalize_word(line[off:off + length])}
    info = _word_containing(line, off, length)
    if info is not None:
        whole = _normalize_word(info[2])
        candidates.add(whole)
        if whole.endswith("'s"):
            candidates.add(whole[:-2])
    return any(c in ignore_words for c in candidates)


# Words ending in -s that are not plural nouns.
_NON_PLURAL_S = frozenset({
    "as", "besides", "does", "goes", "has", "his", "is", "its", "ours",
    "says", "theirs", "this", "thus", "towards", "unless", "us", "was",
    "whereas", "yes", "yours", "hers", "always", "perhaps", "across",
    "nowadays", "sometimes", "afterwards", "upwards", "downwards",
    "backwards", "forwards", "sideways",
})

# Words that should not be treated as the noun after a possessive candidate.
_W2_FUNCTION_WORDS = frozenset({
    "a", "an", "the", "and", "or", "but", "nor", "for", "yet", "so",
    "of", "to", "in", "on", "at", "by", "with", "from", "into", "onto",
    "upon", "over", "under", "above", "below", "between", "among",
    "through", "against", "around", "about", "before", "after", "during",
    "without", "within", "along", "beyond", "behind", "near", "past",
    "if", "than", "then", "that", "these", "those", "who", "whom",
    "whose", "which", "what", "when", "where", "why", "how", "all",
    "some", "any", "each", "every", "both", "more", "most", "very",
    "too", "also", "just", "only", "up", "down", "out", "off", "again",
    "once", "o", "oh", "ah", "lo", "ere", "till", "until", "though",
    "although", "while", "whence", "whither", "whether",
})

_W2_COMMON_VERBS = frozenset({
    "am", "are", "is", "was", "were", "be", "been", "being", "have",
    "has", "had", "do", "does", "did", "will", "would", "shall",
    "should", "can", "could", "may", "might", "must", "i", "you", "he",
    "she", "it", "we", "they", "my", "your", "his", "her", "its",
    "our", "their", "me", "him", "us", "them", "sing", "sings", "dance",
    "dances", "shine", "shines", "fall", "falls", "rise", "rises", "flow",
    "flows", "bloom", "blooms", "grow", "grows", "fly", "flies", "run",
    "runs", "leap", "leaps", "weep", "weeps", "sleep", "sleeps", "wake",
    "wakes", "make", "makes", "take", "takes", "give", "gives", "live",
    "lives", "love", "loves", "die", "dies", "see", "sees", "hear",
    "hears", "know", "knows", "think", "thinks", "come", "comes", "go",
    "goes", "stand", "stands", "lie", "lies", "rest", "rests", "turn",
    "turns", "move", "moves", "breathe", "breathes", "speak", "speaks",
    "call", "calls", "cry", "cries", "laugh", "laughs", "smile", "smiles",
    "look", "looks", "watch", "watches", "wait", "waits", "play", "plays",
    "work", "works", "keep", "keeps", "hold", "holds", "bring", "brings",
    "bear", "bears", "wear", "wears", "walk", "walks", "roam", "roams",
    "wander", "wanders", "drift", "drifts", "blow", "blows", "stream",
    "streams", "glow", "glows", "gleam", "gleams", "sparkle", "sparkles",
    "whisper", "whispers", "murmur", "murmurs", "echo", "echoes", "sweep",
    "sweeps", "roll", "rolls", "break", "breaks", "shake", "shakes",
    "tremble", "trembles", "seem", "seems", "stir", "stirs", "soar",
    "soars", "sail", "sails", "climb", "climbs", "fade", "fades", "wane",
    "wanes", "end", "ends", "begin", "begins", "remain", "remains",
    "stay", "stays", "pass", "passes", "spread", "spreads", "bend",
    "bends", "lift", "lifts", "drop", "drops", "hang", "hangs", "burn",
    "burns",
})

_W2_PREDICATE_WORDS = frozenset({
    "bright", "dark", "cold", "warm", "soft", "sweet", "fair", "high",
    "low", "deep", "wide", "pale", "still", "quiet", "loud", "clear",
    "pure", "true", "wild", "free", "mild", "dim", "faint", "dead",
    "lone", "holy", "heavy", "first", "last",
})

# Common poem nouns. Both sides of a missing-possessive pair must be known nouns:
# a plural noun followed by a singular noun. This keeps ordinary plural subjects
# and verbs ("heavens declare", "birds nest") from being flagged.
_POSSESSIVE_NOUNS = frozenset({
    "heaven", "earth", "world", "space", "sea", "ocean", "sky", "star",
    "sun", "moon", "cloud", "wind", "storm", "rain", "snow", "dew", "frost",
    "fire", "flame", "ember", "light", "shadow", "shade", "night", "day",
    "morning", "evening", "dawn", "dusk", "time", "year", "age", "season",
    "winter", "spring", "summer", "autumn", "hour", "moment", "heart", "soul",
    "mind", "spirit", "hand", "eye", "foot", "head", "face", "brow", "lip",
    "tongue", "voice", "word", "song", "name", "breath", "tear", "blood",
    "bone", "flesh", "body", "life", "death", "grave", "tomb", "joy",
    "sorrow", "grief", "pain", "fear", "hope", "love", "peace", "rest",
    "dream", "truth", "grace", "mercy", "glory", "power", "strength",
    "wisdom", "wrath", "sin", "way", "path", "road", "gate", "door",
    "house", "home", "land", "city", "nation", "kingdom", "throne", "crown",
    "king", "lord", "god", "man", "woman", "child", "children", "son",
    "daughter", "mother", "father", "brother", "sister", "friend", "lover",
    "enemy", "servant", "master", "shepherd", "lamb", "sheep", "bird", "eagle",
    "dove", "raven", "beast", "horse", "lion", "wolf", "fish", "tree", "leaf",
    "root", "branch", "seed", "fruit", "flower", "rose", "lily", "vine",
    "garden", "field", "hill", "mountain", "rock", "stone", "river", "stream",
    "brook", "fountain", "well", "valley", "desert", "island", "shore", "sand",
    "dust", "clay", "gold", "silver", "iron", "bread", "wine", "cup", "oil",
    "altar", "temple", "angel", "saint", "sinner", "prophet", "priest", "wing",
    "feather", "nest", "book", "page", "story", "end", "sword", "shield",
    "staff", "robe", "pillar", "tower", "wall",
})

# Determiners after the second word suggest it is a verb with an object
# ("stars light the sky"), not the head of a possessive phrase.
_W2_DETERMINERS = frozenset({
    "a", "an", "the", "this", "that", "these", "those", "my", "your",
    "his", "her", "its", "our", "their", "thy", "thine",
})

# A preposition right after the second word often marks a verb phrase
# ("birds nest in trees").
_W2_VERB_FOLLOWERS = frozenset({
    "in", "on", "at", "to", "with", "from", "into", "onto", "upon", "over",
    "under", "by", "for", "through", "against", "among", "between",
})

_POSSESSIVE_RULE = "POSSESSIVE_APOSTROPHE"


def _singular_candidates(word: str) -> list[str]:
    w = word.lower()
    out: list[str] = []
    if w.endswith("ies") and len(w) > 3:
        out.append(w[:-3] + "y")
    if w.endswith("es"):
        out.append(w[:-2])
    if w.endswith("s"):
        out.append(w[:-1])
    return out


def _looks_like_missing_possessive(w1: str, w2: str) -> bool:
    a, b = w1.lower(), w2.lower()
    if len(a) < 4 or not a.endswith("s"):
        return False
    if a in _NON_PLURAL_S or a in _W2_COMMON_VERBS:
        return False
    if a.endswith(("ss", "us", "is", "ous", "ness", "less", "ics")):
        return False
    singulars = _singular_candidates(w1)
    if not any(c in _POSSESSIVE_NOUNS for c in singulars):
        return False
    if not any(is_known_word(c) for c in singulars):
        return False
    if b not in _POSSESSIVE_NOUNS:
        return False
    if b in _W2_FUNCTION_WORDS or b in _W2_COMMON_VERBS:
        return False
    if b in _W2_PREDICATE_WORDS or b.endswith(("ing", "ly", "ed")):
        return False
    return True


def _possessive_diagnostics(poem: Poem) -> list[Diagnostic]:
    """Warn about plural-looking words before a noun (e.g. `heavens space`),
    which probably need an apostrophe (`heaven's` or `heavens'`)."""
    out: list[Diagnostic] = []
    for stanza in poem.stanzas:
        for ln in stanza:
            words = list(_WORD_RE.finditer(ln.text))
            for i, (first, second) in enumerate(zip(words, words[1:])):
                w1, w2 = first.group(), second.group()
                if not (w1.isalpha() and w2.isalpha()):
                    continue
                if ln.text[first.end():second.start()].strip():
                    continue
                if not _looks_like_missing_possessive(w1, w2):
                    continue
                after = words[i + 2].group().lower() if i + 2 < len(words) else ""
                if after in _W2_DETERMINERS or after in _W2_VERB_FOLLOWERS:
                    continue
                singular_possessive = f"{w1[:-1]}'s"
                plural_possessive = f"{w1}'"
                out.append(Diagnostic(
                    "warning", "grammar",
                    f"possible missing apostrophe in `{w1}`",
                    friendly=(
                        f"Possible missing apostrophe: {_quote(w1 + ' ' + w2)} "
                        f"may need {_quote(singular_possessive)} "
                        f"or {_quote(plural_possessive)}."
                    ),
                    spans=(Span(ln.lineno, first.start(), first.end(),
                                "possible missing apostrophe", primary=True),),
                    notes=(stanza_note(ln), _POSSESSIVE_RULE),
                    helps=(
                        f"add an apostrophe: `{singular_possessive}` "
                        f"or `{plural_possessive}`",
                    ),
                    lineno=ln.lineno, stanza=ln.stanza, stanza_line=ln.stanza_line,
                ))
    return out


def _format_choices(items: list[str]) -> str:
    quoted = [f"`{item}`" for item in items[:3]]
    if len(quoted) == 1:
        return quoted[0]
    if len(quoted) == 2:
        return f"{quoted[0]} or {quoted[1]}"
    return f"{', '.join(quoted[:-1])}, or {quoted[-1]}"


def _raw_matches(tool, text: str, spans: list[LineSpan]) -> dict[tuple, RawMatch]:
    starts = [sp.start for sp in spans]
    out: dict[tuple, RawMatch] = {}
    for m in tool.check(text):
        idx = bisect.bisect_right(starts, m.offset) - 1
        if idx < 0:
            continue
        sp = spans[idx]
        if m.offset >= sp.end:  # match begins in a separator between lines
            continue
        off = m.offset - sp.start
        length = m.error_length
        key = (sp.line.lineno, m.rule_id, off, length)
        overlaps = (
            sp.first_end > sp.first_start
            and off < sp.first_end
            and off + length > sp.first_start
        )
        out[key] = RawMatch(m, sp, off, length, overlaps)
    return out


@dataclass(frozen=True)
class LanguageCollection:
    """Raw LanguageTool matches from both joined-text passes (all rules)."""

    pass1: dict[tuple, RawMatch]
    pass2: dict[tuple, RawMatch]


@dataclass(frozen=True)
class LanguageCandidate:
    """One language finding before ignore-rule and check-family filtering."""

    rule: str
    family: str  # "spelling" | "grammar"
    diagnostic: Diagnostic


def collect_language(poem: Poem, lang: str = "en-US") -> LanguageCollection:
    """Run LanguageTool once on the poem and return the raw collection."""
    import language_tool_python as lt  # noqa: PLC0415

    text, spans = join_for_language(poem)
    if not text.strip():
        return LanguageCollection({}, {})
    lowered = lowercase_line_starts(poem, text, spans)
    with lt.LanguageTool(lang) as tool:
        pass1 = _raw_matches(tool, text, spans)
        pass2 = _raw_matches(tool, lowered, spans)
    return LanguageCollection(pass1, pass2)


def derive_language_candidates(
    poem: Poem,
    collection: LanguageCollection,
    ignore_words: frozenset[str] = frozenset(),
) -> list[LanguageCandidate]:
    """Build rule-tagged candidates from a raw collection for the current
    ignored words, with no ignore rules applied."""
    ignored_words = frozenset(
        _normalize_word(w) for w in (DEFAULT_IGNORE_WORDS | set(ignore_words)) if w.strip()
    )
    candidates: list[LanguageCandidate] = []
    emitted: set[tuple] = set()

    def add(diag: Diagnostic, rule: str, family: str) -> None:
        span = diag.spans[0] if diag.spans else None
        key = (
            diag.code, diag.lineno,
            span.start if span else -1, span.end if span else -1,
        )
        if key in emitted:
            return
        emitted.add(key)
        candidates.append(LanguageCandidate(rule, family, diag))

    for key, raw in collection.pass1.items():
        # A match touching a line-initial word is kept only when both passes see it.
        if raw.overlaps_initial and key not in collection.pass2:
            continue
        m = raw.match
        ln = raw.span.line
        off = raw.off_in_line
        if off >= len(ln.text):
            continue
        length = max(1, min(raw.length, len(ln.text) - off))
        if _is_ignored_word(ln.text, off, length, ignored_words):
            continue
        matched = ln.text[off:off + length]
        rule = m.rule_id
        span = Span(ln.lineno, off, off + length, primary=True)

        if _is_spelling_rule(rule):
            elision = _elision_word(ln.text, off, length)
            if elision is not None:
                ws, we, word = elision
                add(Diagnostic(
                    "warning", "spelling::elision",
                    f"elided form `{word}`",
                    friendly=f"{_quote(word)} is a poetic elision (dropped letters marked by "
                             f"the apostrophe), not a misspelling.",
                    spans=(Span(ln.lineno, ws, we, "poetic elision", primary=True),),
                    notes=(
                        stanza_note(ln),
                        rule,
                        "treated as a poetic elision; not counted as a spelling error",
                    ),
                    lineno=ln.lineno, stanza=ln.stanza, stanza_line=ln.stanza_line,
                ), rule, "spelling")
                continue
            span = Span(ln.lineno, off, off + length, "misspelled word", primary=True)
            helps = (
                (f"did you mean {_format_choices(list(m.replacements))}?",)
                if m.replacements else ()
            )
            add(Diagnostic(
                "error", "spelling",
                f"possible misspelling of `{matched}`",
                friendly=f"Possible misspelling: {_quote(matched)}.",
                spans=(span,),
                notes=(stanza_note(ln), rule),
                helps=helps,
                lineno=ln.lineno, stanza=ln.stanza, stanza_line=ln.stanza_line,
            ), rule, "spelling")
            continue

        severity = (
            "error"
            if m.category in ERROR_CATEGORIES or rule in ERROR_RULES
            else "warning"
        )
        helps = (
            (f"suggested fix: {_format_choices(list(m.replacements))}",)
            if m.replacements else ()
        )
        add(Diagnostic(
            severity, "grammar",
            m.message.strip(),
            spans=(span,),
            notes=(stanza_note(ln), rule),
            helps=helps,
            lineno=ln.lineno, stanza=ln.stanza, stanza_line=ln.stanza_line,
        ), rule, "grammar")

    for diag in _possessive_diagnostics(poem):
        span = diag.spans[0]
        ln = next(
            line for line in poem.lines if line.lineno == diag.lineno
        )
        if _is_ignored_word(ln.text, span.start, span.end - span.start, ignored_words):
            continue
        add(diag, _POSSESSIVE_RULE, "grammar")
    return candidates


def filter_language_candidates(
    candidates: list[LanguageCandidate],
    ignore: frozenset[str],
    *,
    spelling: bool = True,
    grammar: bool = True,
) -> list[Diagnostic]:
    out: list[Diagnostic] = []
    for candidate in candidates:
        if candidate.rule in ignore:
            continue
        if candidate.family == "spelling" and not spelling:
            continue
        if candidate.family == "grammar" and not grammar:
            continue
        out.append(candidate.diagnostic)
    return out


def check_language(
    poem: Poem,
    lang: str,
    ignore: frozenset[str],
    ignore_words: frozenset[str] = frozenset(),
) -> list[Diagnostic]:
    collection = collect_language(poem, lang)
    candidates = derive_language_candidates(poem, collection, ignore_words)
    return filter_language_candidates(candidates, ignore)


# ───────────────────────────── REPORT ─────────────────────────────


def _tally_line(counts: Counter, total: int, units: str, extra: str = "") -> str:
    partial = counts["ambiguous"] + counts["near-miss"]
    text = (
        f"{total} {units} — {counts['ok']} ok, {partial} partial "
        f"({counts['ambiguous']} ambiguous, {counts['near-miss']} near-miss), "
        f"{counts['incorrect']} complete"
    )
    return text + (f", {extra}" if extra else "")


def build_summary(
    length: LengthResult,
    meter: list[MeterLine],
    rhyme: list[RhymeGroup],
    language_diagnostics: list[Diagnostic] | None,
    language_skip_reason: str = "--no-language-tool",
    form: forms.Form | None = None,
) -> tuple[dict, list[str]]:
    if form is None:
        form = forms.find_form(forms.default_form_name())
    mcounts = Counter(m.verdict for m in meter)
    rcounts = Counter(q.verdict for q in rhyme)
    meter_summary = _tally_line(
        mcounts, len(meter), _plural(len(meter), "line"),
        f"{mcounts['stress']} stress {_plural(mcounts['stress'], 'warning')}"
        if mcounts["stress"] else "",
    )
    rhyme_summary = _tally_line(rcounts, len(rhyme), _plural(len(rhyme), "rhyme group"))
    summary = {
        "form": {"name": form.name, "title": form.title},
        "length": {"passed": length.passed, "summary": length.summary},
        "meter": {
            "lines": len(meter),
            "ok": mcounts["ok"],
            "ambiguous": mcounts["ambiguous"],
            "near_miss": mcounts["near-miss"],
            "incorrect": mcounts["incorrect"],
            "stress_warnings": mcounts["stress"],
        },
        "rhyme": {
            "groups": len(rhyme),
            "ok": rcounts["ok"],
            "ambiguous": rcounts["ambiguous"],
            "near_miss": rcounts["near-miss"],
            "incorrect": rcounts["incorrect"],
        },
    }
    lines = [
        f"form: {form.name} — {form.title}",
        f"length: {length.summary}",
        f"meter ({form.name}): {meter_summary}",
        f"rhyme: {rhyme_summary}",
    ]
    if language_diagnostics is None:
        lines.append(f"spelling: skipped ({language_skip_reason})")
        lines.append(f"grammar: skipped ({language_skip_reason})")
        summary["spelling"] = {"skipped": True}
        summary["grammar"] = {"skipped": True}
    else:
        spelling = [d for d in language_diagnostics if d.code == "spelling"]
        elisions = [d for d in language_diagnostics if d.code == "spelling::elision"]
        grammar = [d for d in language_diagnostics if d.code == "grammar"]
        gerr = sum(d.severity == "error" for d in grammar)
        gwarn = sum(d.severity == "warning" for d in grammar)
        spell_text = f"spelling: {len(spelling)} {_plural(len(spelling), 'error')}"
        if elisions:
            spell_text += f", {len(elisions)} elision {_plural(len(elisions), 'warning')}"
        lines.append(spell_text)
        lines.append(
            f"grammar: {gerr} {_plural(gerr, 'error')}, "
            f"{gwarn} {_plural(gwarn, 'warning')}"
        )
        summary["spelling"] = {"errors": len(spelling), "elision_warnings": len(elisions)}
        summary["grammar"] = {"errors": gerr, "warnings": gwarn}
    return summary, lines


def _render_diagnostic(
    d: Diagnostic,
    path: Path,
    width: int,
    pad: str,
    line_texts: dict[int, str],
) -> list[str]:
    out = [f"{d.severity}[{d.code}]: {d.message}"]
    groups: dict[int, list[Span]] = {}
    for sp in d.spans:
        groups.setdefault(sp.lineno, []).append(sp)

    if groups:
        primary = next((sp for sp in d.spans if sp.primary), d.spans[0])
        if len(groups) == 1:
            text = line_texts.get(primary.lineno, "")
            whole_line = primary.start <= 0 and primary.end >= len(text) and len(text) > 0
            arrow = f"  --> {path}:{primary.lineno}"
            if not whole_line:
                arrow += f":{primary.start + 1}"
        else:
            arrow = f"  --> {path}:{primary.lineno}"
        out.append(arrow)
        out.append(f"{pad}|")
        for lineno in sorted(groups):
            text = line_texts.get(lineno, "")
            out.append(f"{lineno:>{width}} | {text}")
            for sp in sorted(groups[lineno], key=lambda s: s.start):
                if text:
                    s = max(0, min(sp.start, len(text) - 1))
                    e = max(s + 1, min(sp.end, len(text)))
                else:
                    s, e = 0, 1
                ch = "^" if sp.primary else "-"
                label = f" {sp.label}" if sp.label else ""
                out.append(f"{pad}| {' ' * s}{ch * (e - s)}{label}")
            out.append(f"{pad}|")

    for note in d.notes:
        out.append(f"{pad}= note: {note}")
    for help_ in d.helps:
        out.append(f"{pad}= help: {help_}")
    return out


def render_report(
    path: Path,
    poem: Poem,
    diagnostics: list[Diagnostic],
    detail_lines: list[str],
    notes: list[str],
) -> str:
    line_texts = {ln.lineno: ln.text for ln in poem.lines}
    ordered = sorted(diagnostics, key=lambda d: d.lineno)
    max_lineno = max((sp.lineno for d in ordered for sp in d.spans), default=0)
    width = max(2, len(str(max_lineno))) if max_lineno else 2
    pad = " " * (width + 1)

    out: list[str] = []
    for d in ordered:
        out.extend(_render_diagnostic(d, path, width, pad, line_texts))
        out.append("")

    for note in notes:
        out.append(f"note: {note}")
    if notes:
        out.append("")

    errors = sum(d.severity == "error" for d in ordered)
    warnings_count = sum(d.severity == "warning" for d in ordered)
    total = len(ordered)
    if total == 0:
        out.append("no problems found")
    else:
        head = "error" if errors else "warning"
        out.append(
            f"{head}: {total} {_plural(total, 'problem')} found "
            f"({errors} {_plural(errors, 'error')}, "
            f"{warnings_count} {_plural(warnings_count, 'warning')})"
        )
    meta = str(path)
    if poem.title or poem.author:
        meta += " — " + " — ".join(x for x in (poem.title, poem.author) if x)
    out.append(f"{pad}= file: {meta}")
    for detail in detail_lines:
        out.append(f"{pad}= {detail}")
    out.append("")
    return "\n".join(out)


def build_json(
    path: Path,
    poem: Poem,
    summary: dict,
    diagnostics: list[Diagnostic],
    notes: list[str],
) -> dict:
    return {
        "file": str(path),
        "title": poem.title,
        "author": poem.author,
        "notes": notes,
        "summary": summary,
        "diagnostics": [
            asdict(d) for d in sorted(diagnostics, key=lambda d: d.lineno)
        ],
    }


# ───────────────────────────── ORCHESTRATION ─────────────────────────────


@dataclass
class GradingResult:
    """Everything one grading run produced, shared by the CLI and the web UI."""

    path: Path
    poem: Poem
    form: forms.Form
    length: LengthResult
    plines: list
    meter: list[MeterLine]
    rhyme: list[RhymeGroup]
    diagnostics: list[Diagnostic]
    language_candidates: list[LanguageCandidate] | None
    language_diagnostics: list[Diagnostic] | None
    language_skip_reason: str
    notes: list[str]
    summary: dict
    detail_lines: list[str]
    exit_code: int = 0


def run_grading(
    path: Path,
    *,
    form: forms.Form | None = None,
    form_spec: str | None = None,
    lang: str = "en-US",
    ignore_rules: frozenset[str] = DEFAULT_IGNORE_RULES,
    ignore_words: frozenset[str] = frozenset(),
    skip_language: bool = False,
    skip_reason: str = "--no-language-tool",
    poem: Poem | None = None,
    plines: list | None = None,
    language_collection: LanguageCollection | None = None,
    graded: tuple[LengthResult, list[MeterLine], list[RhymeGroup]] | None = None,
) -> GradingResult:
    """Run the full grading sequence: read the poem, resolve the form, grade
    length/meter/rhyme, check language, and build the summary.

    Raises OSError when the poem cannot be read and forms.FormError when the
    form or an override is invalid. ``plines`` and ``language_collection`` let
    callers inject cached work so only the needed stages re-run."""
    if poem is None:
        poem = read_poem(path)
    if form is None:
        form = forms.resolve_form(form_spec, poem.form, poem.meter, poem.overrides)

    if graded is not None:
        length, meter, rhyme = graded
    else:
        length = grade_length(poem, form)
        if plines is None:
            prosodic = load_prosodic()
            plines = parse_prosodic(prosodic, [ln.text for ln in poem.lines])
        meter = grade_meter(plines, poem.lines, form)
        rhyme = grade_rhyme(poem, plines, form)
    if plines is None:
        plines = []

    notes = list(poem.notes or [])
    diagnostics: list[Diagnostic] = list(length.diagnostics)
    diagnostics += [m.diagnostic for m in meter if m.diagnostic]
    diagnostics += [d for q in rhyme for d in q.diagnostics]

    language_candidates: list[LanguageCandidate] | None = None
    language_diagnostics: list[Diagnostic] | None = None
    language_skip_reason = skip_reason
    exit_code = 0
    if not skip_language:
        try:
            collection = language_collection
            if collection is None:
                collection = collect_language(poem, lang)
        except Exception as exc:
            notes.append(f"Spelling/grammar check failed: {exc}")
            language_skip_reason = "LanguageTool failed; see notes"
            exit_code = 1
        else:
            language_candidates = derive_language_candidates(
                poem, collection, ignore_words
            )
            language_diagnostics = filter_language_candidates(
                language_candidates, ignore_rules
            )
            diagnostics += language_diagnostics

    summary, detail_lines = build_summary(
        length, meter, rhyme, language_diagnostics, language_skip_reason, form
    )
    return GradingResult(
        path=path, poem=poem, form=form, length=length, plines=plines,
        meter=meter, rhyme=rhyme, diagnostics=diagnostics,
        language_candidates=language_candidates,
        language_diagnostics=language_diagnostics,
        language_skip_reason=language_skip_reason, notes=notes,
        summary=summary, detail_lines=detail_lines, exit_code=exit_code,
    )


# ───────────────────────────── MAIN ─────────────────────────────


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description="Grading aid for poems against an editable assignment form.",
        epilog=(
            "Grading uses a form: a YAML file for the stanza shape, meter "
            "targets, and rhyme schemes.\n"
            "--form NAME picks a template from form_templates/; --form PATH "
            "uses any YAML file; --list-forms shows the templates. A poem's "
            "frontmatter may name a form and override a few fields.\n\n"
            "Default ignored LanguageTool rules: "
            + ", ".join(sorted(DEFAULT_IGNORE_RULES))
            + "\nDefault ignored words: "
            + ", ".join(sorted(DEFAULT_IGNORE_WORDS))
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    ap.add_argument("poem", type=Path, nargs="?", help="path to the poem text file")
    ap.add_argument(
        "--list-forms", action="store_true",
        help="list the built-in form templates and exit",
    )
    ap.add_argument("--lang", default="en-US", help="LanguageTool language (default: en-US)")
    ap.add_argument(
        "--form", metavar="SPEC", default=None,
        help="form to grade against: a template name (see --list-forms) or a "
             "path to a YAML file",
    )
    ap.add_argument(
        "--ignore-rule", action="append", default=[], metavar="RULE",
        help="extra LanguageTool rule ID to ignore (repeatable)",
    )
    ap.add_argument(
        "--ignore-word", action="append", default=[], metavar="WORD",
        help="extra word to ignore in spelling/grammar checks (repeatable); "
             "also covers possessives like WORD's",
    )
    ap.add_argument(
        "--no-language-tool", action="store_true",
        help="skip spelling and grammar checking",
    )
    ap.add_argument(
        "--json", type=Path, metavar="PATH",
        help="also write diagnostics and summary as JSON",
    )
    ap.add_argument(
        "--sheet", type=Path, metavar="PATH",
        help="also write a student-facing feedback sheet as a PDF",
    )
    ap.add_argument(
        "--review", action="store_true",
        help="open a terminal screen to choose which findings the sheet "
             "includes (needs --sheet)",
    )
    ap.add_argument("-o", "--output", type=Path, help="also write the report to this file")
    args = ap.parse_args(argv)

    if args.list_forms:
        for name in forms.template_names():
            form = forms.find_form(name)
            print(f"{form.name}: {form.title}")
        return 0

    if args.poem is None:
        ap.error("the following arguments are required: poem")

    if args.review and not args.sheet:
        print("error: --review requires --sheet PATH", file=sys.stderr)
        return 2

    try:
        result = run_grading(
            args.poem,
            form_spec=args.form,
            lang=args.lang,
            ignore_rules=DEFAULT_IGNORE_RULES | frozenset(args.ignore_rule),
            ignore_words=frozenset(
                _normalize_word(w) for w in args.ignore_word if w.strip()
            ),
            skip_language=args.no_language_tool,
        )
    except OSError as exc:
        print(f"error: cannot read {args.poem}: {exc}", file=sys.stderr)
        return 2
    except forms.FormError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    poem = result.poem
    form = result.form
    diagnostics = result.diagnostics
    notes = result.notes
    report = render_report(
        args.poem, poem, diagnostics, result.detail_lines, notes
    )
    sys.stdout.write(report)

    if args.output:
        args.output.write_text(report, encoding="utf-8")
    if args.json:
        data = build_json(args.poem, poem, result.summary, diagnostics, notes)
        args.json.write_text(
            json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
    if args.sheet:
        kept: set[tuple] | None = None
        if args.review and diagnostics:
            if not (sys.stdin.isatty() and sys.stdout.isatty()):
                print(
                    "error: --review needs an interactive terminal "
                    "(stdin and stdout must be a TTY)",
                    file=sys.stderr,
                )
                return 2
            from review import build_items, run_review  # noqa: PLC0415

            kept = run_review(build_items(diagnostics, poem))
            if kept is None:
                return result.exit_code
        from sheet import write_sheet  # noqa: PLC0415

        write_sheet(
            args.sheet,
            path=args.poem,
            poem=poem,
            length=result.length,
            meter=result.meter,
            rhyme=result.rhyme,
            language_diagnostics=result.language_diagnostics,
            notes=notes,
            skip_reason=result.language_skip_reason,
            form=form,
            kept=kept,
        )
    return result.exit_code


if __name__ == "__main__":
    sys.exit(main())
